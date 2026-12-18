from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select

from scripts.bedolaga_cabinet_runtime import (
    CheckoutRecord,
    CommercialPanelUnavailable,
    CommercialPolicyError,
    RemnawaveCreateOnlyClient,
    RuntimeSettings,
    _provider_amount_kopeks,
)


CONTROL_AMOUNT_KOPEKS = 5_900
CONTROL_PERIOD_DAYS = 3
CONTROL_TARIFF_ID = 1
CONTROL_METHOD = 2
CONTROL_DEVICE_LIMIT = 2
CONTROL_CART_MAX_AGE = timedelta(minutes=30)
CONTROL_STATE_KEY = "res_connect_control"
TERMINAL_CHARGEBACK = "CHARGEBACKED"
TERMINAL_BLOCKED = "FULFILLMENT_BLOCKED"
TERMINAL_DELIVERED = "DELIVERED"
FAILED_STATUSES = frozenset({"FAILED", "CANCELED", "EXPIRED"})
PENDING_STATUSES = frozenset({"PENDING", "INPROGRESS"})


class ControlPaymentConfigurationError(RuntimeError):
    pass


class ControlPaymentBlocked(RuntimeError):
    """A non-retryable policy refusal at the paid-order boundary."""


class ControlPaymentRetryable(RuntimeError):
    """A transient failure for which Platega should retry the callback."""


@dataclass(frozen=True)
class ControlConfig:
    telegram_id: int
    commercial_squad_uuids: tuple[str, ...]
    protected_squad_uuid: str
    ownership_secret: str
    remnawave_url: str
    remnawave_api_key: str
    platega_merchant_id: str
    platega_secret: str
    platega_base_url: str
    platega_api_version: str
    platega_return_url: str
    platega_failed_url: str


@dataclass(frozen=True)
class PurchaseContext:
    user_id: int
    telegram_id: int | None
    user_status: str
    balance_kopeks: int
    remnawave_uuid: str | None
    existing_subscription_count: int
    restriction_subscription: bool
    tariff_id: int
    tariff_active: bool
    tariff_period_price: int | None
    tariff_device_limit: int
    tariff_traffic_limit_gb: int
    tariff_squads: tuple[str, ...]


@dataclass(frozen=True)
class CartSnapshot:
    user_id: int
    tariff_id: int
    period_days: int
    amount_kopeks: int
    device_limit: int
    traffic_limit_gb: int
    squads: tuple[str, ...]
    redis_ttl_seconds: int


class CartStore(Protocol):
    async def load(self, user_id: int) -> tuple[Mapping[str, Any] | None, int]: ...

    async def delete(self, user_id: int) -> bool: ...


class LocalStore(Protocol):
    async def purchase_context(self, db: Any, user_id: int, *, lock: bool) -> PurchaseContext: ...

    async def reserve_payment(
        self,
        db: Any,
        *,
        user_id: int,
        description: str,
        envelope: Mapping[str, Any],
    ) -> Any: ...

    async def attach_provider_response(
        self,
        db: Any,
        payment: Any,
        response: "ProviderCreateResult | None",
        *,
        ambiguous: bool,
    ) -> Any | None: ...

    async def find_and_lock_payment(
        self, db: Any, transaction_id: str, payload_token: str
    ) -> Any | None: ...

    async def commit_payment_state(
        self,
        db: Any,
        payment: Any,
        *,
        status: str,
        callback: Mapping[str, Any],
        control_state: str,
        paid: bool,
    ) -> None: ...

    async def deliver(
        self,
        db: Any,
        payment: Any,
        context: PurchaseContext,
        panel_user: Any,
        callback: Mapping[str, Any],
    ) -> None: ...

    async def rollback(self, db: Any) -> None: ...

    async def payment_status(self, db: Any, payment_id: int) -> dict[str, Any] | None: ...


@dataclass(frozen=True)
class ProviderCreateResult:
    transaction_id: str
    redirect_url: str
    status: str
    expires_at: datetime | None
    raw: Mapping[str, Any]


class PaymentCreator(Protocol):
    async def create(
        self,
        *,
        correlation_payload: str,
        description: str,
    ) -> ProviderCreateResult: ...


def _canonical_uuid(value: str, key: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise ControlPaymentConfigurationError(f"{key} must be a UUID") from exc
    canonical = str(parsed)
    if value != canonical:
        raise ControlPaymentConfigurationError(f"{key} must use canonical lowercase UUID form")
    return canonical


def _uuid_list(raw: str, key: str) -> tuple[str, ...]:
    values = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not values or len(values) != len(set(values)):
        raise ControlPaymentConfigurationError(f"{key} must contain unique UUIDs")
    return tuple(_canonical_uuid(value, key) for value in values)


def validate_payment_canary_config(
    values: Mapping[str, str], guard_values: Mapping[str, str] | None = None
) -> ControlConfig:
    exact = {
        "PAYMENT_CANARY_MODE": "platega-direct-3d",
        "PLATEGA_ENABLED": "true",
        "PLATEGA_ACTIVE_METHODS": "2",
        "PLATEGA_CURRENCY": "RUB",
        "PLATEGA_BASE_URL": "https://app.platega.io",
        "PLATEGA_API_VERSION": "v1",
        "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
        "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
        "PLATEGA_MIN_AMOUNT_KOPEKS": str(CONTROL_AMOUNT_KOPEKS),
        "PLATEGA_MAX_AMOUNT_KOPEKS": str(CONTROL_AMOUNT_KOPEKS),
        "AUTO_PURCHASE_AFTER_TOPUP_ENABLED": "false",
        "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
        "REMNAWAVE_CANARY_MODE": "create-only",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "PAYMENT_CANARY_TARIFF_ID": str(CONTROL_TARIFF_ID),
        "PAYMENT_CANARY_PERIOD_DAYS": str(CONTROL_PERIOD_DAYS),
    }
    for key, expected in exact.items():
        if values.get(key, "") != expected:
            raise ControlPaymentConfigurationError(f"{key} must be {expected!r}")

    ids = tuple(part for part in values.get("CANARY_TELEGRAM_IDS", "").split(",") if part)
    if len(ids) != 1 or not ids[0].isdigit() or int(ids[0]) <= 0:
        raise ControlPaymentConfigurationError("CANARY_TELEGRAM_IDS must contain exactly one numeric ID")

    protected = _canonical_uuid(
        values.get("REMNAWAVE_PROTECTED_SQUAD_UUID", ""),
        "REMNAWAVE_PROTECTED_SQUAD_UUID",
    )
    commercial = _uuid_list(
        values.get("REMNAWAVE_COMMERCIAL_SQUAD_UUIDS", ""),
        "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS",
    )
    if protected in commercial:
        raise ControlPaymentConfigurationError("protected squad cannot be commercial")

    remnawave_url = values.get("REMNAWAVE_API_URL", "").rstrip("/")
    parsed_remnawave = urlsplit(remnawave_url)
    if (
        remnawave_url != "https://admin.vpn.example.com"
        or parsed_remnawave.username is not None
        or parsed_remnawave.password is not None
        or parsed_remnawave.port is not None
        or parsed_remnawave.query
        or parsed_remnawave.fragment
    ):
        raise ControlPaymentConfigurationError("REMNAWAVE_API_URL must be the approved HTTPS origin")

    secret_minima = {
        "REMNAWAVE_API_KEY": 32,
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET": 48,
        "PLATEGA_MERCHANT_ID": 8,
        "PLATEGA_SECRET": 32,
    }
    for key, minimum in secret_minima.items():
        value = values.get(key, "")
        if len(value) < minimum or "replace-with" in value.lower():
            raise ControlPaymentConfigurationError(f"{key} is missing or is a placeholder")

    if guard_values is not None:
        guarded_keys = set(exact) | {
            "CANARY_TELEGRAM_IDS",
            "REMNAWAVE_API_URL",
            "REMNAWAVE_PROTECTED_SQUAD_UUID",
            "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS",
        }
        for key in guarded_keys:
            if not hmac.compare_digest(values.get(key, ""), guard_values.get(key, "")):
                raise ControlPaymentConfigurationError(f"{key} differs from the signed guard")
        fingerprinted = (
            "PLATEGA_MERCHANT_ID",
            "PLATEGA_SECRET",
            "REMNAWAVE_API_KEY",
            "REMNAWAVE_CREATE_OWNERSHIP_SECRET",
        )
        for key in fingerprinted:
            observed = guard_values.get(f"{key}_SHA256", "")
            expected = hashlib.sha256(values[key].encode()).hexdigest()
            if len(observed) != 64 or not hmac.compare_digest(observed, expected):
                raise ControlPaymentConfigurationError(f"{key} fingerprint differs from the signed guard")

    return ControlConfig(
        telegram_id=int(ids[0]),
        commercial_squad_uuids=commercial,
        protected_squad_uuid=protected,
        ownership_secret=values["REMNAWAVE_CREATE_OWNERSHIP_SECRET"],
        remnawave_url=remnawave_url,
        remnawave_api_key=values["REMNAWAVE_API_KEY"],
        platega_merchant_id=values["PLATEGA_MERCHANT_ID"],
        platega_secret=values["PLATEGA_SECRET"],
        platega_base_url=values["PLATEGA_BASE_URL"],
        platega_api_version=values["PLATEGA_API_VERSION"],
        platega_return_url=values["PLATEGA_RETURN_URL"],
        platega_failed_url=values["PLATEGA_FAILED_URL"],
    )


def _exact_int(value: object, expected: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value != expected:
        raise ControlPaymentBlocked(f"{label} does not match the control purchase")
    return value


def validate_purchase_context(context: PurchaseContext, config: ControlConfig) -> None:
    if context.telegram_id != config.telegram_id or context.user_status != "active":
        raise ControlPaymentBlocked("the local user is not the approved active canary")
    if context.user_id <= 0 or context.balance_kopeks != 0:
        raise ControlPaymentBlocked("the control purchase requires a zero-balance local user")
    if context.remnawave_uuid or context.existing_subscription_count != 0:
        raise ControlPaymentBlocked("an existing local or Remnawave subscription identity was found")
    if context.restriction_subscription:
        raise ControlPaymentBlocked("the local user is restricted from subscription purchases")
    if (
        context.tariff_id != CONTROL_TARIFF_ID
        or not context.tariff_active
        or context.tariff_period_price != CONTROL_AMOUNT_KOPEKS
        or context.tariff_device_limit != CONTROL_DEVICE_LIMIT
        or context.tariff_squads != config.commercial_squad_uuids
    ):
        raise ControlPaymentBlocked("the tariff contract does not match the control purchase")


def validate_cart(
    cart: Mapping[str, Any] | None,
    ttl_seconds: int,
    context: PurchaseContext,
    config: ControlConfig,
) -> CartSnapshot:
    if cart is None or ttl_seconds <= 0:
        raise ControlPaymentBlocked("no fresh saved cart exists")
    if set(cart) - {
        "cart_mode",
        "tariff_id",
        "period_days",
        "total_price",
        "user_id",
        "saved_cart",
        "missing_amount",
        "return_to_cart",
        "description",
        "traffic_limit_gb",
        "device_limit",
        "allowed_squads",
        "discount_percent",
        "subscription_id",
    }:
        raise ControlPaymentBlocked("the saved cart contains unsupported fields")
    if (
        cart.get("cart_mode") != "tariff_purchase"
        or cart.get("saved_cart") is not True
        or cart.get("return_to_cart") is not True
        or cart.get("subscription_id") is not None
        or cart.get("discount_percent", 0) != 0
    ):
        raise ControlPaymentBlocked("the saved cart is not an exact new-subscription cart")
    user_id = _exact_int(cart.get("user_id"), context.user_id, "cart user")
    tariff_id = _exact_int(cart.get("tariff_id"), CONTROL_TARIFF_ID, "cart tariff")
    period_days = _exact_int(cart.get("period_days"), CONTROL_PERIOD_DAYS, "cart period")
    amount = _exact_int(cart.get("total_price"), CONTROL_AMOUNT_KOPEKS, "cart total")
    _exact_int(cart.get("missing_amount"), CONTROL_AMOUNT_KOPEKS, "cart missing amount")
    device_limit = _exact_int(cart.get("device_limit"), CONTROL_DEVICE_LIMIT, "cart device limit")
    traffic = _exact_int(
        cart.get("traffic_limit_gb"), context.tariff_traffic_limit_gb, "cart traffic limit"
    )
    squads_raw = cart.get("allowed_squads")
    if not isinstance(squads_raw, list) or any(not isinstance(item, str) for item in squads_raw):
        raise ControlPaymentBlocked("cart squads are invalid")
    squads = tuple(squads_raw)
    if squads != config.commercial_squad_uuids:
        raise ControlPaymentBlocked("cart squads do not match the commercial boundary")
    return CartSnapshot(
        user_id=user_id,
        tariff_id=tariff_id,
        period_days=period_days,
        amount_kopeks=amount,
        device_limit=device_limit,
        traffic_limit_gb=traffic,
        squads=squads,
        redis_ttl_seconds=ttl_seconds,
    )


def _snapshot_payload(snapshot: CartSnapshot) -> dict[str, Any]:
    return {
        "user_id": snapshot.user_id,
        "tariff_id": snapshot.tariff_id,
        "period_days": snapshot.period_days,
        "amount_kopeks": snapshot.amount_kopeks,
        "device_limit": snapshot.device_limit,
        "traffic_limit_gb": snapshot.traffic_limit_gb,
        "squads": list(snapshot.squads),
    }


def _sign_intent(config: ControlConfig, snapshot: CartSnapshot, created_at: datetime) -> dict[str, Any]:
    body = {"v": 1, "created_at": created_at.isoformat(), "cart": _snapshot_payload(snapshot)}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    body["signature"] = hmac.new(config.ownership_secret.encode(), canonical, hashlib.sha256).hexdigest()
    return body


def _verify_intent(
    config: ControlConfig,
    envelope: object,
    snapshot: CartSnapshot,
    now: datetime,
) -> None:
    if not isinstance(envelope, dict) or set(envelope) != {"v", "created_at", "cart", "signature"}:
        raise ControlPaymentBlocked("the payment has no bound control-cart intent")
    unsigned = {key: envelope[key] for key in ("v", "created_at", "cart")}
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    expected = hmac.new(config.ownership_secret.encode(), canonical, hashlib.sha256).hexdigest()
    signature = envelope.get("signature")
    if not isinstance(signature, str) or not hmac.compare_digest(signature, expected):
        raise ControlPaymentBlocked("the payment cart binding is invalid")
    try:
        created_at = datetime.fromisoformat(str(envelope["created_at"]))
    except ValueError as exc:
        raise ControlPaymentBlocked("the payment cart binding timestamp is invalid") from exc
    if created_at.tzinfo is None or now < created_at or now - created_at > CONTROL_CART_MAX_AGE:
        raise ControlPaymentBlocked("the saved payment cart is no longer fresh")
    if envelope["v"] != 1 or envelope["cart"] != _snapshot_payload(snapshot):
        raise ControlPaymentBlocked("the live saved cart differs from the payment-bound cart")


def _remote_body(remote: Mapping[str, Any]) -> Mapping[str, Any]:
    nested = remote.get("response")
    return nested if isinstance(nested, dict) else remote


def verify_remote_payment(
    remote: Mapping[str, Any],
    payment: Any,
    callback_status: str,
    callback_transaction_id: str,
) -> None:
    body = _remote_body(remote)
    transaction_id = str(body.get("id") or body.get("transactionId") or "")
    expected_id = str(payment.platega_transaction_id or callback_transaction_id)
    if (
        not transaction_id
        or not hmac.compare_digest(transaction_id, callback_transaction_id)
        or not hmac.compare_digest(transaction_id, expected_id)
    ):
        raise ControlPaymentBlocked("the provider transaction ID does not match")
    if not hmac.compare_digest(str(body.get("status") or "").upper(), callback_status):
        raise ControlPaymentBlocked("the provider status does not match the callback")
    if not hmac.compare_digest(str(body.get("payload") or ""), str(payment.payload or "")):
        raise ControlPaymentBlocked("the provider payload does not match")
    if _provider_amount_kopeks(body) != CONTROL_AMOUNT_KOPEKS:
        raise ControlPaymentBlocked("the provider amount or currency does not match")


def _panel_settings(config: ControlConfig) -> RuntimeSettings:
    return RuntimeSettings(
        database_url="",
        cabinet_origin="",
        platega_base_url="https://app.platega.io",
        platega_merchant_id=config.platega_merchant_id,
        platega_secret=config.platega_secret,
        platega_return_url="",
        platega_failed_url="",
        remnawave_base_url=config.remnawave_url,
        remnawave_api_key=config.remnawave_api_key,
        protected_squad_uuid=config.protected_squad_uuid,
        commercial_squad_uuids=config.commercial_squad_uuids,
        commercial_tag="res-connect",
        stable_user_secret=config.ownership_secret,
        token_hash_secret=config.ownership_secret,
        ownership_secret=config.ownership_secret,
        checkout_auth_secret=config.ownership_secret,
        event_url="",
        event_secret=config.ownership_secret,
        control_telegram_ids=(),
        trials_enabled=False,
        trial_squad_uuid=None,
    )


class OneShotPlategaCreator:
    """A create client with exactly one POST and no implicit retry.

    The correlation row is committed by ``LocalStore.reserve_payment`` before
    this client is called. A timeout is therefore reconcilable only by the
    provider callback/status endpoint and must never trigger a second POST.
    """

    def __init__(self, config: ControlConfig) -> None:
        self.config = config

    async def create(
        self,
        *,
        correlation_payload: str,
        description: str,
    ) -> ProviderCreateResult:
        endpoint = (
            "/v2/transaction/process"
            if self.config.platega_api_version == "v2"
            else "/transaction/process"
        )
        body = {
            "paymentMethod": CONTROL_METHOD,
            "paymentDetails": {"amount": 59, "currency": "RUB"},
            "description": description.encode("utf-8")[:64].decode("utf-8", errors="ignore"),
            "return": self.config.platega_return_url,
            "failedUrl": self.config.platega_failed_url,
            "payload": correlation_payload,
        }
        headers = {
            "X-MerchantId": self.config.platega_merchant_id,
            "X-Secret": self.config.platega_secret,
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=10.0),
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.post(
                    f"{self.config.platega_base_url}{endpoint}",
                    headers=headers,
                    json=body,
                )
        except httpx.RequestError as exc:
            raise ControlPaymentRetryable("Platega create outcome is unknown") from exc
        if response.status_code >= 400:
            # A non-2xx response is still treated as ambiguous: a proxy or
            # provider edge can fail after the transaction was accepted.
            raise ControlPaymentRetryable("Platega create outcome is unknown")
        try:
            raw = response.json()
        except ValueError as exc:
            raise ControlPaymentRetryable("Platega create response is invalid") from exc
        if not isinstance(raw, dict):
            raise ControlPaymentRetryable("Platega create response is invalid")
        transaction_id = str(raw.get("transactionId") or raw.get("id") or "").strip()
        redirect_url = str(raw.get("redirect") or raw.get("url") or "").strip()
        parsed_redirect = urlsplit(redirect_url)
        if (
            not transaction_id
            or parsed_redirect.scheme != "https"
            or parsed_redirect.hostname is None
            or parsed_redirect.username is not None
            or parsed_redirect.password is not None
        ):
            raise ControlPaymentRetryable("Platega create response is incomplete")
        expires_at = None
        expires_in = raw.get("expiresIn")
        if isinstance(expires_in, str):
            try:
                hours, minutes, seconds = (int(part) for part in expires_in.split(":", 2))
                expires_at = datetime.now(UTC) + timedelta(
                    hours=hours, minutes=minutes, seconds=seconds
                )
            except (TypeError, ValueError):
                expires_at = None
        return ProviderCreateResult(
            transaction_id=transaction_id,
            redirect_url=redirect_url,
            status=str(raw.get("status") or "PENDING").upper(),
            expires_at=expires_at,
            raw=raw,
        )


class NativeControlOverlay:
    def __init__(
        self,
        config: ControlConfig,
        store: LocalStore,
        cart_store: CartStore,
        panel: RemnawaveCreateOnlyClient,
        creator: PaymentCreator,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self.store = store
        self.cart_store = cart_store
        self.panel = panel
        self.creator = creator
        self.clock = clock

    async def create_payment(
        self,
        db: Any,
        **kwargs: Any,
    ) -> dict[str, Any] | None:
        if (
            kwargs.get("amount_kopeks") != CONTROL_AMOUNT_KOPEKS
            or kwargs.get("payment_method_code") != CONTROL_METHOD
            or not isinstance(kwargs.get("user_id"), int)
        ):
            return None
        user_id = kwargs["user_id"]
        context = await self.store.purchase_context(db, user_id, lock=False)
        validate_purchase_context(context, self.config)
        raw_cart, ttl = await self.cart_store.load(user_id)
        snapshot = validate_cart(raw_cart, ttl, context, self.config)
        envelope = _sign_intent(self.config, snapshot, self.clock())
        payment = await self.store.reserve_payment(
            db,
            user_id=user_id,
            description=str(kwargs.get("description") or "RES Connect: 3 дня"),
            envelope=envelope,
        )
        try:
            provider_result = await self.creator.create(
                correlation_payload=str(payment.payload),
                description=str(kwargs.get("description") or "RES Connect: 3 дня"),
            )
        except ControlPaymentRetryable:
            await self.store.attach_provider_response(
                db,
                payment,
                None,
                ambiguous=True,
            )
            return None
        payment = await self.store.attach_provider_response(
            db,
            payment,
            provider_result,
            ambiguous=False,
        )
        if payment is None:
            await self.store.rollback(db)
            return None
        return {
            "local_payment_id": payment.id,
            "transaction_id": provider_result.transaction_id,
            "redirect_url": provider_result.redirect_url,
            "status": provider_result.status,
            "expires_at": provider_result.expires_at,
            "correlation_id": payment.correlation_id,
            "payload": payment.payload,
        }

    async def process_callback(self, service: Any, db: Any, payload: Mapping[str, Any]) -> bool:
        transaction_id = str(payload.get("id") or payload.get("transactionId") or "").strip()
        payload_token = str(payload.get("payload") or "").strip()
        callback_status = str(payload.get("status") or "").strip().upper()
        if not transaction_id or not payload_token or not callback_status:
            return False
        payment = await self.store.find_and_lock_payment(db, transaction_id, payload_token)
        if payment is None:
            return False
        metadata = dict(payment.metadata_json or {})
        state = metadata.get(CONTROL_STATE_KEY, {}).get("state") if isinstance(metadata.get(CONTROL_STATE_KEY), dict) else None
        if payment.status == TERMINAL_CHARGEBACK or state == TERMINAL_CHARGEBACK:
            return True

        provider = getattr(service, "platega_service", None)
        remote = None
        if provider is not None:
            try:
                remote = await provider.get_transaction(transaction_id)
            except Exception:
                remote = None

        if callback_status == TERMINAL_CHARGEBACK:
            if isinstance(remote, dict):
                try:
                    verify_remote_payment(remote, payment, callback_status, transaction_id)
                except ControlPaymentBlocked:
                    await self.store.rollback(db)
                    return False
                if payment.platega_transaction_id is None:
                    payment.platega_transaction_id = transaction_id
                    await db.flush()
            elif payment.platega_transaction_id != transaction_id:
                await self.store.rollback(db)
                return False
            await self.store.commit_payment_state(
                db,
                payment,
                status=TERMINAL_CHARGEBACK,
                callback=payload,
                control_state=TERMINAL_CHARGEBACK,
                paid=False,
            )
            return True
        if not isinstance(remote, dict):
            await self.store.rollback(db)
            return False
        try:
            verify_remote_payment(remote, payment, callback_status, transaction_id)
        except ControlPaymentBlocked:
            await self.store.rollback(db)
            return False

        # A callback can race the create response or reconcile an ambiguous
        # timeout. Bind the provider ID only after the provider GET proves the
        # pre-committed correlation payload and exact amount.
        if payment.platega_transaction_id is None:
            payment.platega_transaction_id = transaction_id
            await db.flush()

        if callback_status in FAILED_STATUSES | PENDING_STATUSES:
            await self.store.commit_payment_state(
                db,
                payment,
                status=callback_status,
                callback=payload,
                control_state=callback_status,
                paid=False,
            )
            return True
        if callback_status != "CONFIRMED":
            await self.store.rollback(db)
            return False
        if state == TERMINAL_DELIVERED and payment.transaction_id:
            return True

        try:
            context = await self.store.purchase_context(db, payment.user_id, lock=True)
            validate_purchase_context(context, self.config)
            raw_cart, ttl = await self.cart_store.load(payment.user_id)
            snapshot = validate_cart(raw_cart, ttl, context, self.config)
            _verify_intent(self.config, metadata.get("control_intent"), snapshot, self.clock())
            purchase_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"res-connect:platega:{payment.correlation_id}")
            checkout = CheckoutRecord(
                purchase_id=str(purchase_uuid),
                payment_id=str(payment.id),
                token_hash="native-control",
                stable_user_id=f"telegram:{self.config.telegram_id}",
                contact_type="telegram",
                contact_hash="native-control",
                period_days=CONTROL_PERIOD_DAYS,
                extra_devices=0,
                amount_kopeks=CONTROL_AMOUNT_KOPEKS,
                status="CONFIRMED",
                correlation_payload=str(payment.payload),
                provider_transaction_id=transaction_id,
                provider_status="CONFIRMED",
            )
            panel_user = await self.panel.create_new_commercial_user(checkout)
            await self.store.deliver(db, payment, context, panel_user, payload)
        except CommercialPanelUnavailable:
            await self.store.rollback(db)
            return False
        except (CommercialPolicyError, ControlPaymentBlocked):
            await self.store.commit_payment_state(
                db,
                payment,
                status=TERMINAL_BLOCKED,
                callback=payload,
                control_state=TERMINAL_BLOCKED,
                paid=False,
            )
            return True
        await self.cart_store.delete(payment.user_id)
        return True


class VendorCartStore:
    async def load(self, user_id: int) -> tuple[Mapping[str, Any] | None, int]:
        from app.services.user_cart_service import user_cart_service

        client = user_cart_service._get_redis_client()
        if client is None:
            return None, -2
        key = f"user_cart:{user_id}"
        try:
            async with client.pipeline(transaction=True) as pipeline:
                pipeline.get(key)
                pipeline.ttl(key)
                raw, ttl = await pipeline.execute()
            if not raw:
                return None, int(ttl)
            decoded = json.loads(raw)
            return (decoded if isinstance(decoded, dict) else None), int(ttl)
        except Exception:
            return None, -2

    async def delete(self, user_id: int) -> bool:
        from app.services.user_cart_service import user_cart_service

        return await user_cart_service.delete_user_cart(user_id)


class VendorLocalStore:
    async def purchase_context(self, db: Any, user_id: int, *, lock: bool) -> PurchaseContext:
        from app.database.models import Subscription, Tariff, User

        user_query = select(User).where(User.id == user_id)
        if lock:
            user_query = user_query.with_for_update().execution_options(populate_existing=True)
        user = (await db.execute(user_query)).scalar_one_or_none()
        tariff = (await db.execute(select(Tariff).where(Tariff.id == CONTROL_TARIFF_ID))).scalar_one_or_none()
        if user is None or tariff is None:
            raise ControlPaymentBlocked("the canary user or control tariff is absent")
        count = (
            await db.execute(select(func.count()).select_from(Subscription).where(Subscription.user_id == user_id))
        ).scalar_one()
        prices = tariff.period_prices if isinstance(tariff.period_prices, dict) else {}
        price = prices.get(str(CONTROL_PERIOD_DAYS), prices.get(CONTROL_PERIOD_DAYS))
        squads = tuple(tariff.allowed_squads) if isinstance(tariff.allowed_squads, list) else ()
        return PurchaseContext(
            user_id=user.id,
            telegram_id=user.telegram_id,
            user_status=user.status,
            balance_kopeks=user.balance_kopeks or 0,
            remnawave_uuid=user.remnawave_uuid,
            existing_subscription_count=int(count),
            restriction_subscription=bool(user.restriction_subscription),
            tariff_id=tariff.id,
            tariff_active=bool(tariff.is_active),
            tariff_period_price=price if isinstance(price, int) else None,
            tariff_device_limit=tariff.device_limit,
            tariff_traffic_limit_gb=tariff.traffic_limit_gb,
            tariff_squads=squads,
        )

    async def reserve_payment(
        self,
        db: Any,
        *,
        user_id: int,
        description: str,
        envelope: Mapping[str, Any],
    ) -> Any:
        from app.database.models import PlategaPayment

        existing = (
            await db.execute(
                select(PlategaPayment)
                .where(PlategaPayment.user_id == user_id)
                .order_by(PlategaPayment.id.desc())
                .limit(20)
            )
        ).scalars().all()
        for prior in existing:
            metadata = prior.metadata_json if isinstance(prior.metadata_json, dict) else {}
            control = metadata.get(CONTROL_STATE_KEY)
            state = control.get("state") if isinstance(control, dict) else None
            if state in {"CREATING", "CREATE_UNKNOWN", "PENDING", "INPROGRESS"}:
                raise ControlPaymentBlocked("an unresolved control payment already exists")

        correlation_id = uuid.uuid4().hex
        payment = PlategaPayment(
            user_id=user_id,
            platega_transaction_id=None,
            correlation_id=correlation_id,
            amount_kopeks=CONTROL_AMOUNT_KOPEKS,
            currency="RUB",
            description=description,
            payment_method_code=CONTROL_METHOD,
            status="CREATING",
            is_paid=False,
            return_url="https://vpn.example.com/payment/success",
            failed_url="https://vpn.example.com/payment/failed",
            payload=f"platega:{correlation_id}",
            metadata_json={
                "control_intent": dict(envelope),
                CONTROL_STATE_KEY: {"state": "CREATING"},
            },
        )
        db.add(payment)
        await db.commit()
        await db.refresh(payment)
        return payment

    async def attach_provider_response(
        self,
        db: Any,
        payment: Any,
        response: ProviderCreateResult | None,
        *,
        ambiguous: bool,
    ) -> Any | None:
        from app.database.crud.platega import get_platega_payment_by_id_for_update

        locked = await get_platega_payment_by_id_for_update(db, payment.id)
        if locked is None:
            return None
        metadata = dict(locked.metadata_json or {})
        if ambiguous:
            metadata[CONTROL_STATE_KEY] = {
                "state": "CREATE_UNKNOWN",
                "at": datetime.now(UTC).isoformat(),
            }
            locked.status = "CREATE_UNKNOWN"
            locked.metadata_json = metadata
            locked.updated_at = datetime.now(UTC)
            await db.commit()
            return locked
        if response is None:
            return None
        if locked.platega_transaction_id not in (None, response.transaction_id):
            return None
        locked.platega_transaction_id = response.transaction_id
        locked.redirect_url = response.redirect_url
        locked.status = response.status
        locked.expires_at = response.expires_at
        metadata["raw_response"] = dict(response.raw)
        metadata[CONTROL_STATE_KEY] = {"state": response.status}
        locked.metadata_json = metadata
        locked.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(locked)
        return locked

    async def find_and_lock_payment(self, db: Any, transaction_id: str, payload_token: str) -> Any | None:
        from app.database.crud.platega import (
            get_platega_payment_by_correlation_id,
            get_platega_payment_by_id_for_update,
            get_platega_payment_by_transaction_id,
        )

        payment = await get_platega_payment_by_transaction_id(db, transaction_id)
        if payment is None and payload_token.startswith("platega:"):
            payment = await get_platega_payment_by_correlation_id(db, payload_token.removeprefix("platega:"))
        if payment is None:
            return None
        locked = await get_platega_payment_by_id_for_update(db, payment.id)
        if locked is None:
            return None
        if locked.platega_transaction_id not in (None, transaction_id) or locked.payload != payload_token:
            return None
        if locked.amount_kopeks != CONTROL_AMOUNT_KOPEKS or locked.payment_method_code != CONTROL_METHOD:
            return None
        return locked

    async def commit_payment_state(
        self,
        db: Any,
        payment: Any,
        *,
        status: str,
        callback: Mapping[str, Any],
        control_state: str,
        paid: bool,
    ) -> None:
        metadata = dict(payment.metadata_json or {})
        metadata[CONTROL_STATE_KEY] = {
            "state": control_state,
            "at": datetime.now(UTC).isoformat(),
        }
        payment.metadata_json = metadata
        payment.callback_payload = dict(callback)
        payment.status = status
        payment.is_paid = paid
        payment.updated_at = datetime.now(UTC)
        await db.commit()

    async def deliver(
        self,
        db: Any,
        payment: Any,
        context: PurchaseContext,
        panel_user: Any,
        callback: Mapping[str, Any],
    ) -> None:
        from app.database.models import PaymentMethod, Subscription, Transaction, TransactionType, User

        user = (
            await db.execute(
                select(User)
                .where(User.id == context.user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if user is None or user.remnawave_uuid:
            raise ControlPaymentBlocked("the local user changed before delivery")
        subscription_count = (
            await db.execute(select(func.count()).select_from(Subscription).where(Subscription.user_id == user.id))
        ).scalar_one()
        if subscription_count:
            raise ControlPaymentBlocked("a local subscription appeared before delivery")
        existing_transaction = (
            await db.execute(
                select(Transaction).where(
                    Transaction.external_id == payment.platega_transaction_id,
                    Transaction.payment_method == PaymentMethod.PLATEGA.value,
                )
            )
        ).scalar_one_or_none()
        if existing_transaction is not None:
            raise ControlPaymentBlocked("a conflicting local payment transaction already exists")

        now = datetime.now(UTC)
        short_id = hashlib.sha256(panel_user.uuid.encode()).hexdigest()[:12]
        subscription = Subscription(
            user_id=user.id,
            status="active",
            is_trial=False,
            start_date=now,
            end_date=now + timedelta(days=CONTROL_PERIOD_DAYS),
            traffic_limit_gb=context.tariff_traffic_limit_gb,
            traffic_used_gb=0.0,
            subscription_url=panel_user.subscription_url,
            subscription_crypto_link=None,
            device_limit=CONTROL_DEVICE_LIMIT,
            connected_squads=list(self._commercial_squads),
            remnawave_uuid=panel_user.uuid,
            remnawave_short_uuid=None,
            remnawave_short_id=short_id,
            tariff_id=CONTROL_TARIFF_ID,
        )
        transaction = Transaction(
            user_id=user.id,
            type=TransactionType.SUBSCRIPTION_PAYMENT.value,
            amount_kopeks=CONTROL_AMOUNT_KOPEKS,
            description="RES Connect: 3 дня, прямой контрольный платёж Platega",
            payment_method=PaymentMethod.PLATEGA.value,
            external_id=payment.platega_transaction_id,
            is_completed=True,
            completed_at=now,
        )
        db.add(subscription)
        db.add(transaction)
        await db.flush()
        user.remnawave_uuid = panel_user.uuid
        user.has_had_paid_subscription = True
        payment.transaction_id = transaction.id
        payment.status = "CONFIRMED"
        payment.is_paid = True
        payment.paid_at = now
        payment.callback_payload = dict(callback)
        metadata = dict(payment.metadata_json or {})
        metadata[CONTROL_STATE_KEY] = {
            "state": TERMINAL_DELIVERED,
            "at": now.isoformat(),
            "subscription_id": subscription.id,
            "remnawave_uuid": panel_user.uuid,
            "balance_credited": False,
        }
        payment.metadata_json = metadata
        payment.updated_at = now
        await db.commit()

    def __init__(self, commercial_squads: tuple[str, ...]) -> None:
        self._commercial_squads = commercial_squads

    async def rollback(self, db: Any) -> None:
        await db.rollback()

    async def payment_status(self, db: Any, payment_id: int) -> dict[str, Any] | None:
        from app.database.crud.platega import get_platega_payment_by_id

        payment = await get_platega_payment_by_id(db, payment_id)
        if payment is None:
            return None
        metadata = payment.metadata_json if isinstance(payment.metadata_json, dict) else {}
        if "control_intent" not in metadata or CONTROL_STATE_KEY not in metadata:
            return None
        # Deliberately do not poll-and-finalize here. The upstream status method
        # can invoke its balance-crediting finalizer; this control path accepts
        # state transitions only through the authenticated webhook overlay.
        return {
            "payment": payment,
            "status": payment.status,
            "is_paid": payment.is_paid,
            "remote": None,
        }


def install_native_platega_control_overlay(
    payment_service_class: type[Any] | None = None,
    *,
    values: Mapping[str, str] | None = None,
    guard_values: Mapping[str, str] | None = None,
    store: LocalStore | None = None,
    cart_store: CartStore | None = None,
    panel: RemnawaveCreateOnlyClient | None = None,
    creator: PaymentCreator | None = None,
) -> NativeControlOverlay:
    config = validate_payment_canary_config(values or os.environ, guard_values)
    if payment_service_class is None:
        from app.services.payment_service import PaymentService

        payment_service_class = PaymentService
    if getattr(payment_service_class, "_res_connect_native_control_installed", False):
        raise ControlPaymentConfigurationError("native control-payment overlay is already installed")

    overlay = NativeControlOverlay(
        config,
        store or VendorLocalStore(config.commercial_squad_uuids),
        cart_store or VendorCartStore(),
        panel or RemnawaveCreateOnlyClient(_panel_settings(config)),
        creator or OneShotPlategaCreator(config),
    )

    async def create_platega_payment(self: Any, db: Any, **kwargs: Any) -> dict[str, Any] | None:
        try:
            return await overlay.create_payment(db, **kwargs)
        except (ControlPaymentBlocked, ControlPaymentConfigurationError):
            return None

    async def process_platega_webhook(self: Any, db: Any, payload: dict[str, Any]) -> bool:
        return await overlay.process_callback(self, db, payload)

    async def get_platega_payment_status(
        self: Any, db: Any, local_payment_id: int
    ) -> dict[str, Any] | None:
        return await overlay.store.payment_status(db, local_payment_id)

    payment_service_class.create_platega_payment = create_platega_payment
    payment_service_class.process_platega_webhook = process_platega_webhook
    payment_service_class.get_platega_payment_status = get_platega_payment_status
    payment_service_class._res_connect_native_control_installed = True
    return overlay
