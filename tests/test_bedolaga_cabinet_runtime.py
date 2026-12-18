from __future__ import annotations

import ast
import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import inspect
import json
from pathlib import Path
import secrets
from typing import Any

import pytest
import httpx
from fastapi.testclient import TestClient

from scripts.bedolaga_cabinet_runtime import (
    CAPACITY_RESERVING_STATUSES,
    CHARGEBACK_STATUS,
    CHECKOUT_SCHEMA_CONTRACT_SHA256,
    CHECKOUT_SCHEMA_VERSION,
    TRIAL_SCHEMA_CONTRACT_SHA256,
    TRIAL_SCHEMA_VERSION,
    CommercialCreateConflict,
    CommercialPanelUnavailable,
    CommercialPolicyError,
    CreatedPanelUser,
    DeviceAddonInProgress,
    CheckoutNotFound,
    CheckoutAuthorizationRejected,
    CheckoutAuthorizationUsed,
    CheckoutRecord,
    CheckoutRequest,
    CheckoutService,
    ConfigurationError,
    HttpCheckoutAuthorizer,
    ProviderCreateOutcomeUnknown,
    ProviderCreateRejected,
    ProviderError,
    ProviderPayment,
    PostgresCheckoutRepository,
    RepositoryError,
    PlategaClient,
    RemnawaveCreateOnlyClient,
    RuntimeSettings,
    TrialAlreadyClaimed,
    TrialFulfillmentRecord,
    TrialFulfillmentRequest,
    _safe_provider_error_detail,
    _ensure_device_capacity_available,
    _telegram_id_from_checkout_token,
    create_app,
    create_trial_app,
)
from scripts.bedolaga_cabinet_entrypoint import validate_process_environment


PROJECT_ROOT = Path(__file__).resolve().parents[1]
COMMERCIAL_SQUAD = "11111111-1111-4111-8111-111111111111"
PROTECTED_SQUAD = "22222222-2222-4222-8222-222222222222"
TRIAL_SQUAD = "77777777-7777-4777-8777-777777777777"


def runtime_env() -> dict[str, str]:
    return {
        "CABINET_PUBLIC_ENABLED": "true",
        "CABINET_ORIGIN": "https://vpn.example.com",
        "CABINET_CHECKOUT_SLUG": "res-connect",
        "WEB_API_ENABLED": "false",
        "WEB_API_DOCS_ENABLED": "false",
        "PLATEGA_ENABLED": "true",
        "PLATEGA_BASE_URL": "https://app.platega.io",
        "PLATEGA_API_VERSION": "v1",
        "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
        "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
        "PLATEGA_WEBHOOK_PATH": "/platega-webhook",
        "PLATEGA_ACTIVE_METHODS": "2,11,13",
        "PLATEGA_CURRENCY": "RUB",
        "PLATEGA_MIN_AMOUNT_KOPEKS": "100",
        "PLATEGA_MAX_AMOUNT_KOPEKS": "100000000",
        "PLATEGA_MERCHANT_ID": "merchant-production",
        "PLATEGA_SECRET": "p" * 64,
        "BOT_TOKEN": "",
        "TELEGRAM_API_URL": "",
        "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
        "REMNAWAVE_API_KEY": "r" * 64,
        "REMNAWAVE_AUTH_TYPE": "api_key",
        "REMNAWAVE_PROTECTED_SQUAD_NAME": "old-users",
        "REMNAWAVE_PROTECTED_SQUAD_UUID": PROTECTED_SQUAD,
        "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS": COMMERCIAL_SQUAD,
        "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
        "REMNAWAVE_USER_DELETE_MODE": "disable",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET": "o" * 64,
        "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
        "WEBHOOK_NOTIFY_USER_ENABLED": "false",
        "USER_ACTION_LOG_ENABLED": "false",
        "MENU_LAYOUT_ENABLED": "false",
        "CHECKOUT_STABLE_USER_SECRET": "s" * 64,
        "CHECKOUT_TOKEN_HASH_SECRET": "t" * 64,
        "CHECKOUT_AUTH_SECRET": "a" * 64,
        "TRIAL_FULFILLMENT_SECRET": "f" * 64,
        "TRIALS_ENABLED": "false",
        "CHECKOUT_CONTROL_TELEGRAM_IDS": "",
        "RES_CONNECT_EVENT_URL": "http://res-connect-api:8000/api/v1/internal/payment-events",
        "RES_CONNECT_EVENT_SECRET": "e" * 64,
        "CHECKOUT_MAX_EXTRA_DEVICES": "8",
        "DEVICE_ADDONS_ENABLED": "true",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "bedolaga_production",
        "POSTGRES_USER": "bedolaga_production",
        "POSTGRES_PASSWORD": "d" * 64,
    }


def trial_runtime_env() -> dict[str, str]:
    return {
        "RES_CONNECT_RUNTIME_MODE": "trial_only",
        "CABINET_PUBLIC_ENABLED": "false",
        "CABINET_ORIGIN": "https://vpn.example.com",
        "WEB_API_ENABLED": "false",
        "WEB_API_DOCS_ENABLED": "false",
        "PLATEGA_ENABLED": "false",
        "DEVICE_ADDONS_ENABLED": "false",
        "PLATEGA_MERCHANT_ID": "",
        "PLATEGA_SECRET": "",
        "BOT_TOKEN": "",
        "TELEGRAM_API_URL": "",
        "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
        "REMNAWAVE_API_KEY": "r" * 64,
        "REMNAWAVE_AUTH_TYPE": "api_key",
        "REMNAWAVE_PROTECTED_SQUAD_NAME": "old-users",
        "REMNAWAVE_PROTECTED_SQUAD_UUID": PROTECTED_SQUAD,
        "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS": COMMERCIAL_SQUAD,
        "REMNAWAVE_TRIAL_SQUAD_UUID": TRIAL_SQUAD,
        "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET": "o" * 64,
        "REMNAWAVE_USER_DELETE_MODE": "disable",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "TRIALS_ENABLED": "true",
        "TRIAL_FULFILLMENT_SECRET": "f" * 64,
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "bedolaga_production",
        "POSTGRES_USER": "res_connect_trial_runtime",
        "POSTGRES_PASSWORD": "d" * 64,
    }


class FakeLockedCheckout:
    def __init__(self, repository: "FakeRepository", record: CheckoutRecord) -> None:
        self.repository = repository
        self.record = record

    def _save(self, record: CheckoutRecord) -> None:
        self.record = record
        self.repository.records[record.purchase_id] = record

    async def attach_provider_transaction(self, transaction_id: str) -> None:
        if self.record.provider_transaction_id not in (None, transaction_id):
            raise CheckoutNotFound("transaction mismatch")
        self._save(replace(self.record, provider_transaction_id=transaction_id))

    async def mark_provider_status(self, provider_status: str, callback_digest: str) -> None:
        del callback_digest
        purchase_status = provider_status if provider_status in {"FAILED", "CANCELED", "EXPIRED"} else "PENDING"
        self._save(
            replace(
                self.record,
                status=purchase_status,
                provider_status=provider_status,
                callback_count=self.record.callback_count + 1,
            )
        )

    async def mark_delivered(
        self,
        *,
        provider_status: str,
        callback_digest: str,
        panel_uuid: str,
        subscription_url: str,
    ) -> None:
        del callback_digest
        self._save(
            replace(
                self.record,
                status="DELIVERED",
                provider_status=provider_status,
                panel_uuid=panel_uuid,
                subscription_url=subscription_url,
                delivered_at=self.record.delivered_at or datetime.now(UTC),
                fulfillment_count=max(1, self.record.fulfillment_count),
                callback_count=self.record.callback_count + 1,
                entitlement_generation_state="APPLIED",
            )
        )

    async def mark_chargeback(self, callback_digest: str) -> None:
        del callback_digest
        self._save(
            replace(
                self.record,
                status="CHARGEBACKED",
                provider_status=CHARGEBACK_STATUS,
                chargeback_at=self.record.chargeback_at or datetime.now(UTC),
                callback_count=self.record.callback_count + 1,
                entitlement_generation_state="REVOKED",
            )
        )

    async def mark_fulfillment_blocked(self, callback_digest: str) -> None:
        del callback_digest
        self._save(
            replace(
                self.record,
                status="FULFILLMENT_BLOCKED",
                provider_status="CONFIRMED",
                callback_count=self.record.callback_count + 1,
                entitlement_generation_state="REVOKED",
            )
        )

    async def prepare_entitlement_target(
        self,
        action: str,
        effective_at: datetime,
        expiry: datetime | None,
        device_limit: int,
        status_value: str,
        marker: str,
    ) -> None:
        if any(
            item.purchase_id != self.record.purchase_id
            and item.telegram_id == self.record.telegram_id
            and item.entitlement_generation_state == "APPLYING"
            for item in self.repository.records.values()
        ):
            raise RepositoryError("another entitlement generation is unresolved")
        self._save(replace(
            self.record,
            entitlement_effective_at=self.record.entitlement_effective_at or effective_at,
            entitlement_target_expiry=expiry,
            entitlement_target_device_limit=device_limit,
            entitlement_target_status=status_value,
            entitlement_target_marker=marker,
            entitlement_generation_state="APPLYING",
            entitlement_generation_action=action,
        ))


class FakeRepository:
    def __init__(self) -> None:
        self.records: dict[str, CheckoutRecord] = {}
        self.trials: dict[str, TrialFulfillmentRecord] = {}
        self.identity_locks: list[int] = []
        self.identity_lock_depth = 0

    async def create_checkout(self, record: CheckoutRecord) -> None:
        same_identity = [
            current
            for current in self.records.values()
            if current.telegram_id == record.telegram_id
        ]
        delivered_subscriptions = sorted(
            (
                current
                for current in same_identity
                if current.purchase_kind == "SUBSCRIPTION"
                and current.status == "DELIVERED"
            ),
            key=lambda current: (
                current.entitlement_effective_at
                or current.delivered_at
                or datetime.min.replace(tzinfo=UTC),
                current.purchase_id,
            ),
        )
        _ensure_device_capacity_available(
            record,
            has_delivered_subscription=bool(delivered_subscriptions),
            has_reserved_subscription=any(
                current.purchase_kind == "SUBSCRIPTION"
                and current.status in CAPACITY_RESERVING_STATUSES
                for current in same_identity
            ),
            delivered_subscription_extra=(
                delivered_subscriptions[-1].extra_devices
                if delivered_subscriptions
                else 0
            ),
            reserved_subscription_extra=max(
                (
                    current.extra_devices
                    for current in same_identity
                    if current.purchase_kind == "SUBSCRIPTION"
                    and current.status in CAPACITY_RESERVING_STATUSES
                ),
                default=0,
            ),
            delivered_and_reserved_addons=sum(
                current.extra_devices
                for current in same_identity
                if current.purchase_kind == "DEVICE_ADDON"
                and (
                    current.status == "DELIVERED"
                    or current.status in CAPACITY_RESERVING_STATUSES
                )
            ),
        )
        if record.purchase_kind == "DEVICE_ADDON" and any(
            current.purchase_kind == "DEVICE_ADDON"
            and current.telegram_id == record.telegram_id
            and current.status
            in {"CREATING", "PENDING", "INPROGRESS", "CONFIRMED", "FULFILLMENT_BLOCKED"}
            for current in self.records.values()
        ):
            raise DeviceAddonInProgress("device add-on already pending")
        if any(
            current.checkout_authorization_hash == record.checkout_authorization_hash
            for current in self.records.values()
        ):
            raise CheckoutAuthorizationUsed("checkout authorization was already consumed")
        self.records[record.purchase_id] = record

    async def attach_provider_payment(
        self,
        purchase_id: str,
        transaction_id: str,
        provider_status: str,
    ) -> None:
        current = self.records[purchase_id]
        if current.provider_transaction_id not in (None, transaction_id):
            raise RuntimeError("provider payment could not be attached")
        self.records[purchase_id] = replace(
            current,
            status="PENDING" if current.status == "CREATING" else current.status,
            provider_transaction_id=transaction_id,
            provider_status=(
                provider_status
                if current.provider_status in (None, "CREATING")
                else current.provider_status
            ),
        )

    async def mark_provider_create_failed(self, purchase_id: str) -> None:
        self.records[purchase_id] = replace(self.records[purchase_id], status="CREATE_FAILED")

    async def get_by_token_hash(self, token_hash: str) -> CheckoutRecord | None:
        return next((record for record in self.records.values() if record.token_hash == token_hash), None)

    @asynccontextmanager
    async def lock_for_callback(self, transaction_id: str, correlation_payload: str):
        matches = [
            record
            for record in self.records.values()
            if record.correlation_payload == correlation_payload
            and record.provider_transaction_id in (None, transaction_id)
        ]
        if len(matches) != 1:
            raise CheckoutNotFound("not found")
        record = matches[0]
        same_identity = [
            item for item in self.records.values()
            if item.telegram_id == record.telegram_id
        ]
        record = replace(
            record,
            entitlement_rows=tuple(
                (
                    item.purchase_id,
                    item.purchase_kind,
                    item.period_days,
                    item.extra_devices,
                    item.entitlement_effective_at or item.delivered_at or datetime.now(UTC),
                )
                for item in same_identity
                if item.purchase_id != record.purchase_id and item.status == "DELIVERED"
            ),
        )
        yield FakeLockedCheckout(self, record)

    async def healthcheck(self) -> bool:
        return True

    @asynccontextmanager
    async def lock_identity(self, telegram_id: int):
        assert telegram_id > 0
        self.identity_locks.append(telegram_id)
        self.identity_lock_depth += 1
        try:
            yield
        finally:
            self.identity_lock_depth -= 1

    async def reserve_trial(
        self,
        request: TrialFulfillmentRequest,
    ) -> TrialFulfillmentRecord:
        by_claim = self.trials.get(request.claim_id)
        by_telegram = next(
            (
                record
                for record in self.trials.values()
                if record.telegram_id == request.telegram_id
            ),
            None,
        )
        existing = by_claim or by_telegram
        if existing is not None:
            if (
                existing.claim_id != request.claim_id
                or existing.telegram_id != request.telegram_id
                or existing.source != request.source
                or existing.duration_hours != request.duration_hours
                or existing.device_limit != request.device_limit
            ):
                raise TrialAlreadyClaimed("Telegram account already used a trial")
            return existing
        record = TrialFulfillmentRecord(
            claim_id=request.claim_id,
            telegram_id=request.telegram_id,
            source=request.source,
            duration_hours=request.duration_hours,
            device_limit=request.device_limit,
            status="PENDING",
            provisional_expires_at=datetime.now(UTC) + timedelta(hours=request.duration_hours),
            expires_at=None,
        )
        self.trials[record.claim_id] = record
        return record

    async def ensure_trial_activation_expiry(
        self,
        claim_id: str,
    ) -> TrialFulfillmentRecord:
        current = self.trials[claim_id]
        if current.status not in {"PENDING", "DELIVERED"}:
            raise RepositoryError("trial activation expiry could not be persisted")
        if current.expires_at is None:
            current = replace(
                current,
                expires_at=datetime.now(UTC) + timedelta(hours=current.duration_hours),
            )
            self.trials[claim_id] = current
        return current

    async def mark_trial_delivered(
        self,
        claim_id: str,
        *,
        panel_uuid: str,
        subscription_url: str,
    ) -> TrialFulfillmentRecord:
        delivered = replace(
            self.trials[claim_id],
            status="DELIVERED",
            panel_uuid=panel_uuid,
            subscription_url=subscription_url,
        )
        self.trials[claim_id] = delivered
        return delivered

    async def mark_trial_blocked(self, claim_id: str) -> None:
        self.trials[claim_id] = replace(self.trials[claim_id], status="BLOCKED")


class CallbackBeforeAttachRepository(FakeRepository):
    def __init__(self) -> None:
        super().__init__()
        self.before_attach = None

    async def attach_provider_payment(
        self,
        purchase_id: str,
        transaction_id: str,
        provider_status: str,
    ) -> None:
        if self.before_attach is not None:
            callback = self.before_attach
            self.before_attach = None
            await callback(purchase_id, transaction_id)
        await super().attach_provider_payment(
            purchase_id,
            transaction_id,
            provider_status,
        )


class FakeProvider:
    def __init__(self) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.transactions: dict[str, dict[str, Any]] = {}
        self.get_calls = 0
        self.fail_get = False

    async def create_payment(self, **kwargs: Any) -> ProviderPayment:
        self.create_calls.append(dict(kwargs))
        transaction_id = f"provider-{len(self.create_calls)}"
        self.transactions[transaction_id] = {
            "id": transaction_id,
            "status": "PENDING",
            "payload": kwargs["correlation_payload"],
            "paymentDetails": {
                "amount": kwargs["amount_kopeks"] / 100,
                "currency": "RUB",
            },
            "metadata": {"userId": kwargs["stable_user_id"]},
        }
        return ProviderPayment(
            transaction_id=transaction_id,
            redirect_url="https://app.platega.io/pay/safe",
        )

    async def get_transaction(self, transaction_id: str) -> dict[str, Any]:
        self.get_calls += 1
        if self.fail_get:
            raise ProviderError("verification unavailable")
        return dict(self.transactions[transaction_id])


class FakePanel:
    def __init__(
        self,
        *,
        blocked: bool = False,
        unavailable: bool = False,
        identity_repository: FakeRepository | None = None,
    ) -> None:
        self.blocked = blocked
        self.unavailable = unavailable
        self.identity_repository = identity_repository
        self.create_calls: list[CheckoutRecord] = []
        self.revoke_calls: list[CheckoutRecord] = []
        self.trial_create_calls: list[TrialFulfillmentRecord] = []
        self.device_eligibility_calls: list[tuple[int, int]] = []
        self.device_increase_calls: list[CheckoutRecord] = []
        self.device_revoke_calls: list[CheckoutRecord] = []
        self.entitlement_apply_calls: list[CheckoutRecord] = []

    async def create_new_commercial_user(self, checkout: CheckoutRecord) -> CreatedPanelUser:
        self.create_calls.append(checkout)
        if self.unavailable:
            raise CommercialPanelUnavailable("temporary panel outage")
        if self.blocked:
            raise CommercialPolicyError("old-users boundary")
        return CreatedPanelUser(
            uuid="33333333-3333-4333-8333-333333333333",
            subscription_url="https://admin.vpn.example.com/sub/safe",
        )

    async def revoke_commercial_user(self, checkout: CheckoutRecord) -> None:
        self.revoke_calls.append(checkout)
        if self.unavailable:
            raise CommercialPanelUnavailable("temporary panel outage")
        if self.blocked:
            raise CommercialPolicyError("old-users boundary")

    async def create_new_trial_user(
        self,
        trial: TrialFulfillmentRecord,
    ) -> CreatedPanelUser:
        if self.identity_repository is not None:
            assert self.identity_repository.identity_lock_depth > 0
        self.trial_create_calls.append(trial)
        if self.unavailable:
            raise CommercialPanelUnavailable("temporary panel outage")
        if self.blocked:
            raise CommercialPolicyError("old-users boundary")
        return CreatedPanelUser(
            uuid="88888888-8888-4888-8888-888888888888",
            subscription_url="https://admin.vpn.example.com/sub/trial",
            expires_at=trial.expires_at or trial.provisional_expires_at,
        )

    def entitlement_target(
        self,
        checkout: CheckoutRecord,
        *,
        include_current: bool,
    ) -> tuple[datetime | None, int, str, str]:
        return RemnawaveCreateOnlyClient(
            RuntimeSettings.from_mapping(runtime_env())
        ).entitlement_target(checkout, include_current=include_current)

    async def apply_entitlement_target(
        self,
        checkout: CheckoutRecord,
    ) -> CreatedPanelUser | None:
        if self.identity_repository is not None:
            assert self.identity_repository.identity_lock_depth > 0
        self.entitlement_apply_calls.append(checkout)
        if self.unavailable:
            raise CommercialPanelUnavailable("temporary panel outage")
        if self.blocked:
            raise CommercialPolicyError("entitlement is not eligible")
        if checkout.entitlement_target_status == "DISABLED":
            if checkout.purchase_kind == "DEVICE_ADDON":
                # A device slot is durable even if the paid term expired or
                # its base order was reversed while Platega was processing the
                # add-on. Persist its absolute limit now; a later paid renewal
                # will reactivate the surviving ledger layer.
                self.device_increase_calls.append(checkout)
                return CreatedPanelUser(
                    uuid="33333333-3333-4333-8333-333333333333",
                    subscription_url="https://admin.vpn.example.com/sub/safe",
                    expires_at=checkout.entitlement_target_expiry,
                )
            self.revoke_calls.append(checkout)
            return None
        if checkout.purchase_kind == "DEVICE_ADDON":
            self.device_increase_calls.append(checkout)
        else:
            self.create_calls.append(checkout)
        return CreatedPanelUser(
            uuid="33333333-3333-4333-8333-333333333333",
            subscription_url="https://admin.vpn.example.com/sub/safe",
            expires_at=checkout.entitlement_target_expiry,
        )

    async def finalize_trial_expiry(
        self,
        trial: TrialFulfillmentRecord,
        observed: CreatedPanelUser,
    ) -> CreatedPanelUser:
        assert trial.expires_at is not None
        return replace(observed, expires_at=trial.expires_at)

    async def ensure_device_limit_upgrade_eligible(
        self,
        telegram_id: int,
        additional_devices: int,
    ) -> None:
        self.device_eligibility_calls.append((telegram_id, additional_devices))
        if self.unavailable:
            raise CommercialPanelUnavailable("temporary panel outage")
        if self.blocked:
            raise CommercialPolicyError("device upgrade is not eligible")


def without_event_delivery(target: Any) -> Any:
    service = getattr(getattr(target, "state", None), "checkout_service", target)

    async def accept_event(_checkout: CheckoutRecord, _event_type: str):
        return None

    class AcceptCheckoutAuthorizer:
        async def authorize(self, token: str) -> int:
            try:
                return _telegram_id_from_checkout_token(
                    token,
                    service.settings.checkout_auth_secret,
                )
            except ValueError as exc:
                raise CheckoutAuthorizationRejected("invalid checkout token") from exc

    service._publish_payment_event = accept_event
    service.checkout_authorizer = AcceptCheckoutAuthorizer()
    return target


@pytest.fixture
def runtime():
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(identity_repository=repository)
    app = without_event_delivery(create_app(settings, repository, provider, panel))
    return TestClient(app), repository, provider, panel, settings


@pytest.fixture
def trial_runtime():
    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(identity_repository=repository)
    app = create_trial_app(settings, repository, panel)
    return TestClient(app), repository, provider, panel, settings


def control_runtime(allowed_ids: str = "123456789"):
    environment = runtime_env()
    environment["CHECKOUT_CONTROL_TELEGRAM_IDS"] = allowed_ids
    settings = RuntimeSettings.from_mapping(environment)
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(identity_repository=repository)
    app = without_event_delivery(create_app(settings, repository, provider, panel))
    return TestClient(app), repository, provider, panel, settings


def checkout_token(settings: RuntimeSettings, telegram_id: int = 123456789) -> str:
    payload = json.dumps(
        {
            "aud": "res-connect-checkout",
            "tg": telegram_id,
            "jti": secrets.token_urlsafe(18),
            "exp": 4_102_444_800,
        },
        separators=(",", ":"),
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(settings.checkout_auth_secret.encode(), encoded, hashlib.sha256).digest()
    return f"{encoded.decode()}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def purchase(client: TestClient, **overrides: Any) -> dict[str, str]:
    body: dict[str, Any] = {
        "tariff_id": 1,
        "period_days": 30,
        "checkout_token": checkout_token(client.app.state.settings),
        "payment_method": "platega_2",
        "is_gift": False,
        "extra_devices": 1,
        "language": "ru",
    }
    body.update(overrides)
    response = client.post("/cabinet/landing/res-connect/purchase", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def device_addon_purchase(client: TestClient, **overrides: Any) -> dict[str, str]:
    body: dict[str, Any] = {
        "checkout_token": checkout_token(client.app.state.settings),
        "payment_method": "platega_2",
        "additional_devices": 2,
    }
    body.update(overrides)
    response = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json=body,
    )
    assert response.status_code == 200, response.text
    return response.json()


def callback_payload(repository: FakeRepository, provider: FakeProvider, status_value: str) -> dict[str, str]:
    record = next(iter(repository.records.values()))
    transaction_id = record.provider_transaction_id
    assert transaction_id is not None
    provider.transactions[transaction_id]["status"] = status_value
    return {
        "id": transaction_id,
        "status": status_value,
        "payload": record.correlation_payload,
    }


def auth_headers(settings: RuntimeSettings) -> dict[str, str]:
    return {
        "X-MerchantId": settings.platega_merchant_id,
        "X-Secret": settings.platega_secret,
    }


def test_route_allowlist_contains_no_admin_activation_or_generic_api(runtime) -> None:
    client, _, _, _, _ = runtime
    public_routes = {
        (route.path, frozenset(route.methods or set()))
        for route in client.app.routes
        if not route.path.startswith("/internal/")
    }
    assert public_routes == {
        ("/health", frozenset({"GET"})),
        ("/cabinet/landing/res-connect", frozenset({"GET"})),
        ("/cabinet/landing/res-connect/purchase", frozenset({"POST"})),
        ("/cabinet/landing/res-connect/device-addons/purchase", frozenset({"POST"})),
        ("/cabinet/landing/purchase/{purchase_token}", frozenset({"GET"})),
        ("/cabinet/landing/purchase/{purchase_token}/reconcile", frozenset({"POST"})),
        ("/platega-webhook", frozenset({"GET"})),
        ("/platega-webhook", frozenset({"POST"})),
    }
    internal_routes = {
        (route.path, frozenset(route.methods or set()))
        for route in client.app.routes
        if route.path.startswith("/internal/")
    }
    assert internal_routes == set()
    assert client.post("/internal/res-connect/trials/fulfill", json={}).status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.post("/cabinet/landing/activate/token").status_code == 404
    assert client.get("/cabinet/admin/remnawave/users").status_code == 404


def test_device_addon_kill_switch_removes_route_before_any_side_effect() -> None:
    environment = runtime_env()
    environment["DEVICE_ADDONS_ENABLED"] = "false"
    settings = RuntimeSettings.from_mapping(environment)
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(identity_repository=repository)
    app = without_event_delivery(create_app(settings, repository, provider, panel))

    with TestClient(app) as client:
        response = client.post(
            "/cabinet/landing/res-connect/device-addons/purchase",
            json={
                "checkout_token": checkout_token(settings),
                "payment_method": "platega_2",
                "additional_devices": 1,
            },
        )

    assert response.status_code == 404
    assert repository.records == {}
    assert provider.create_calls == []
    assert panel.device_eligibility_calls == []


def test_trial_runtime_has_only_private_fulfillment_and_health_routes(
    trial_runtime,
) -> None:
    client, _, _, _, _ = trial_runtime
    routes = {
        (route.path, frozenset(route.methods or set()))
        for route in client.app.routes
    }
    assert routes == {
        ("/health", frozenset({"GET"})),
        ("/ready", frozenset({"GET"})),
        ("/internal/res-connect/trials/fulfill", frozenset({"POST"})),
    }
    assert not hasattr(client.app.state, "checkout_service")
    assert client.post("/internal/res-connect/trials/fulfill", json={}).status_code == 401
    assert client.post("/cabinet/landing/res-connect/purchase", json={}).status_code == 404
    assert client.post("/platega-webhook", json={}).status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_trial_runtime_rejects_auth_and_body_errors_before_side_effects(
    trial_runtime,
) -> None:
    client, repository, _, panel, settings = trial_runtime
    wrong_secret = client.post(
        "/internal/res-connect/trials/fulfill",
        headers={"X-Trial-Fulfillment-Secret": "x" * 64},
        json=trial_claim(),
    )
    invalid = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json={},
    )
    oversized = client.post(
        "/internal/res-connect/trials/fulfill",
        headers={
            **trial_headers(settings),
            "content-type": "application/json",
        },
        content=b"{" + b"x" * (4 * 1024) + b"}",
    )

    assert wrong_secret.status_code == 401
    assert invalid.status_code == 422
    assert oversized.status_code == 413
    assert repository.trials == {}
    assert panel.trial_create_calls == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("CABINET_PUBLIC_ENABLED", "true"),
        ("PLATEGA_ENABLED", "true"),
        ("PLATEGA_SECRET", "p" * 64),
        ("CHECKOUT_AUTH_SECRET", "a" * 64),
        ("TRIALS_ENABLED", "false"),
        ("TRIAL_FULFILLMENT_SECRET", "r" * 64),
        ("REMNAWAVE_TRIAL_SQUAD_UUID", PROTECTED_SQUAD),
        ("REMNAWAVE_TRIAL_SQUAD_UUID", COMMERCIAL_SQUAD),
    ],
)
def test_trial_runtime_configuration_fails_closed(key: str, value: str) -> None:
    environment = trial_runtime_env()
    environment[key] = value

    with pytest.raises(ConfigurationError):
        RuntimeSettings.from_mapping(environment)


def test_control_telegram_ids_parse_as_a_strict_positive_canonical_list() -> None:
    environment = runtime_env()
    environment["CHECKOUT_CONTROL_TELEGRAM_IDS"] = "123456789,987654321"
    settings = RuntimeSettings.from_mapping(environment)
    assert settings.control_telegram_ids == (123456789, 987654321)

    environment["CHECKOUT_CONTROL_TELEGRAM_IDS"] = ""
    assert RuntimeSettings.from_mapping(environment).control_telegram_ids == ()


@pytest.mark.parametrize(
    "raw_value",
    (
        "0",
        "-1",
        "+1",
        "01",
        "1,",
        ",1",
        "1,,2",
        "1, 2",
        " 1",
        "1,1",
        "9223372036854775808",
    ),
)
def test_control_telegram_ids_reject_noncanonical_or_duplicate_values(
    raw_value: str,
) -> None:
    environment = runtime_env()
    environment["CHECKOUT_CONTROL_TELEGRAM_IDS"] = raw_value
    with pytest.raises(ConfigurationError, match="CHECKOUT_CONTROL_TELEGRAM_IDS"):
        RuntimeSettings.from_mapping(environment)


def test_control_ids_block_missing_and_other_subscription_buyers_before_db_or_provider() -> None:
    client, repository, provider, _, settings = control_runtime()
    endpoint = "/cabinet/landing/res-connect/purchase"
    body = {
        "tariff_id": 1,
        "period_days": 30,
        "payment_method": "platega_2",
        "is_gift": False,
        "extra_devices": 1,
    }

    missing = client.post(endpoint, json=body)
    assert missing.status_code == 422
    denied = client.post(
        endpoint,
        json={**body, "checkout_token": checkout_token(settings, 987654321)},
    )
    assert denied.status_code == 403
    assert repository.records == {}
    assert provider.create_calls == []

    allowed = client.post(
        endpoint,
        json={**body, "checkout_token": checkout_token(settings, 123456789)},
    )
    assert allowed.status_code == 200, allowed.text
    assert len(repository.records) == 1
    assert len(provider.create_calls) == 1


def test_control_ids_block_missing_and_other_addon_buyers_before_side_effects() -> None:
    client, repository, provider, panel, settings = control_runtime()
    endpoint = "/cabinet/landing/res-connect/device-addons/purchase"
    body = {
        "payment_method": "platega_2",
        "additional_devices": 2,
    }

    missing = client.post(endpoint, json=body)
    assert missing.status_code == 422
    denied = client.post(
        endpoint,
        json={**body, "checkout_token": checkout_token(settings, 987654321)},
    )
    assert denied.status_code == 403
    assert panel.device_eligibility_calls == []
    assert repository.records == {}
    assert provider.create_calls == []

    confirm_latest_subscription((client, repository, provider, panel, settings))
    allowed = client.post(
        endpoint,
        json={**body, "checkout_token": checkout_token(settings, 123456789)},
    )
    assert allowed.status_code == 200, allowed.text
    assert panel.device_eligibility_calls == [(123456789, 2)]
    assert len(repository.records) == 2
    assert len(provider.create_calls) == 2


def callback_for(
    record: CheckoutRecord,
    provider: FakeProvider,
    status_value: str,
) -> dict[str, str]:
    transaction_id = record.provider_transaction_id
    assert transaction_id is not None
    provider.transactions[transaction_id]["status"] = status_value
    return {
        "id": transaction_id,
        "status": status_value,
        "payload": record.correlation_payload,
    }


def confirm_latest_subscription(runtime) -> CheckoutRecord:
    client, repository, provider, _, settings = runtime
    before = set(repository.records)
    purchase(client, extra_devices=0)
    purchase_id = next(iter(set(repository.records) - before)
                       )
    record = repository.records[purchase_id]
    response = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(record, provider, "CONFIRMED"),
    )
    assert response.status_code == 200, response.text
    return repository.records[purchase_id]


def trial_headers(settings: RuntimeSettings) -> dict[str, str]:
    return {
        "X-Trial-Fulfillment-Secret": settings.trial_fulfillment_secret,
    }


def trial_claim(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "claim_id": "99999999-9999-4999-8999-999999999999",
        "telegram_id": 123456789,
        "source": "ONBOARDING",
        "duration_hours": 24,
        "device_limit": 2,
    }
    body.update(overrides)
    return body


def test_internal_trial_fulfillment_is_exactly_idempotent(trial_runtime) -> None:
    client, repository, _, panel, settings = trial_runtime
    body = trial_claim()

    first = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )
    replay = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )

    assert first.status_code == replay.status_code == 200
    assert replay.json() == first.json()
    assert first.json()["state"] == "ACTIVE"
    assert first.json()["claim_id"] == body["claim_id"]
    assert first.json()["telegram_id"] == body["telegram_id"]
    assert first.json()["remnawave_user_uuid"] == "88888888-8888-4888-8888-888888888888"
    assert datetime.fromisoformat(first.json()["expires_at"]) > datetime.now(UTC)
    assert len(panel.trial_create_calls) == 1
    assert repository.identity_locks == [body["telegram_id"]]
    assert repository.trials[body["claim_id"]].status == "DELIVERED"


def test_trial_term_starts_after_retryable_pre_create_outage(trial_runtime) -> None:
    client, repository, _, panel, settings = trial_runtime
    body = trial_claim()
    panel.unavailable = True

    unavailable = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )
    assert unavailable.status_code == 503
    reserved = repository.trials[body["claim_id"]]
    assert reserved.expires_at is None

    # Simulate a long queue/outage without sleeping.  The provisional create
    # timestamp may be old, but it must not become the user's activation term.
    repository.trials[body["claim_id"]] = replace(
        reserved,
        provisional_expires_at=datetime.now(UTC) - timedelta(days=2),
    )
    panel.unavailable = False
    activated = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )

    assert activated.status_code == 200
    expiry = datetime.fromisoformat(activated.json()["expires_at"])
    assert expiry >= datetime.now(UTC) + timedelta(hours=23, minutes=59)


def test_real_trial_create_stays_disabled_until_ledger_expiry_exists() -> None:
    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    trial = TrialFulfillmentRecord(
        claim_id="99999999-9999-4999-8999-999999999999",
        telegram_id=123456789,
        source="ONBOARDING",
        duration_hours=24,
        device_limit=2,
        status="PENDING",
        provisional_expires_at=datetime.now(UTC) + timedelta(hours=24),
        expires_at=None,
    )

    class InitialTrialClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.remote: dict[str, Any] | None = None

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path.startswith("/api/users/by-telegram-id/"):
                return {"response": [dict(self.remote)]} if self.remote else None
            if path.startswith("/api/users/by-username/"):
                return {"response": dict(self.remote)} if self.remote else None
            raise AssertionError(path)

        async def _post_new_user(self, body: dict[str, Any]):
            self.remote = {
                **body,
                "uuid": "88888888-8888-4888-8888-888888888888",
                "activeInternalSquads": [
                    {"uuid": TRIAL_SQUAD, "name": "trial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/trial",
            }
            return {"response": dict(self.remote)}

    client = InitialTrialClient()
    created = asyncio.run(client.create_new_trial_user(trial))

    assert created.expires_at == trial.provisional_expires_at
    assert client.remote is not None
    assert client.remote["status"] == "DISABLED"
    assert client.remote["expireAt"] == trial.provisional_expires_at.isoformat()

    replay = asyncio.run(client.create_new_trial_user(trial))
    assert replay.uuid == created.uuid
    assert replay.adopted_after_ambiguous_create is True

    # An ACTIVE user is valid only after the ledger has persisted the exact
    # activation expiry. The provisional expiry must never grant access.
    client.remote["status"] = "ACTIVE"
    with pytest.raises(CommercialPolicyError, match="activation state"):
        asyncio.run(client.create_new_trial_user(trial))


def test_expired_checkout_owned_user_is_adopted_disabled_then_activated_in_place() -> None:
    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    provisional = datetime.now(UTC) + timedelta(hours=24)
    activation = datetime.now(UTC) + timedelta(hours=24, minutes=1)
    trial = TrialFulfillmentRecord(
        claim_id="99999999-9999-4999-8999-999999999999",
        telegram_id=123456789,
        source="PROMO",
        duration_hours=72,
        device_limit=4,
        status="PENDING",
        provisional_expires_at=provisional,
        expires_at=None,
    )

    class ExpiredPaidAdoptionClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "88888888-8888-4888-8888-888888888888",
                "username": "rc_existing_paid_user",
                "description": "res-connect-entitlements:" + "a" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "DISABLED",
                "expireAt": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
                "hwidDeviceLimit": 5,
                "activeInternalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/existing",
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path.startswith("/api/users/by-telegram-id/"):
                return {"response": [dict(self.remote)]}
            if path == "/api/users/88888888-8888-4888-8888-888888888888":
                return {"response": dict(self.remote)}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            self.remote.update(body)
            return {"response": dict(self.remote)}

    client = ExpiredPaidAdoptionClient()

    onboarding = replace(trial, source="ONBOARDING")
    with pytest.raises(CommercialPolicyError, match="promo trial"):
        asyncio.run(client.create_new_trial_user(onboarding))
    assert client.patches == []

    # A pre-fix adoption may already have replaced the paid marker before an
    # ambiguous response left the claim pending. The paid identity can even
    # retain an rt_ username after an earlier trial-to-paid conversion, so the
    # post-fix onboarding marker generation must reject this legacy v1 state.
    legacy_message = (
        f"v1:{onboarding.claim_id}:telegram:{onboarding.telegram_id}"
    ).encode()
    legacy_digest = hmac.new(
        settings.ownership_secret.encode(),
        legacy_message,
        hashlib.sha256,
    ).hexdigest()
    client.remote.update({
        "username": f"rt_{onboarding.claim_id.replace('-', '')}",
        "description": f"res-connect-trial:{legacy_digest}",
        "status": "DISABLED",
        "expireAt": onboarding.provisional_expires_at.isoformat(),
        "hwidDeviceLimit": onboarding.device_limit,
        "activeInternalSquads": [
            {"uuid": TRIAL_SQUAD, "name": "trial"}
        ],
    })
    with pytest.raises(CommercialPolicyError, match="promo trial"):
        asyncio.run(client.create_new_trial_user(onboarding))
    assert client.patches == []

    # A current-generation marker is reconcilable only under the deterministic
    # onboarding username. This is independent defense against an exact-marker
    # identity mismatch.
    client.remote.update({
        "username": "rc_existing_paid_user",
        "description": client._trial_ownership_marker(onboarding),
    })
    with pytest.raises(CommercialPolicyError, match="deterministic username"):
        asyncio.run(client.create_new_trial_user(onboarding))
    assert client.patches == []

    client = ExpiredPaidAdoptionClient()
    adopted = asyncio.run(client.create_new_trial_user(trial))

    assert adopted.uuid == client.remote["uuid"]
    assert adopted.adopted_after_ambiguous_create is True
    assert client.remote["username"] == "rc_existing_paid_user"
    assert client.remote["status"] == "DISABLED"
    assert client.remote["expireAt"] == provisional.isoformat()
    assert client.remote["description"] == client._trial_ownership_marker(trial)
    assert client.remote["activeInternalSquads"] == [TRIAL_SQUAD]
    assert client.remote["hwidDeviceLimit"] == 4
    assert len(client.patches) == 1

    replay = asyncio.run(client.create_new_trial_user(trial))
    assert replay.uuid == adopted.uuid
    assert replay.adopted_after_ambiguous_create is True
    assert len(client.patches) == 1

    persisted = replace(trial, expires_at=activation)
    finalized = asyncio.run(client.finalize_trial_expiry(persisted, replay))
    assert finalized.uuid == adopted.uuid
    assert finalized.expires_at == activation
    assert client.remote["username"] == "rc_existing_paid_user"
    assert client.remote["status"] == "ACTIVE"
    assert client.remote["expireAt"] == activation.isoformat()
    assert client.patches[-1] == {
        "username": "rc_existing_paid_user",
        "expireAt": activation.isoformat(),
        "status": "ACTIVE",
    }


@pytest.mark.parametrize(
    ("remote_overrides", "multiple"),
    [
        ({"status": "ACTIVE"}, False),
        ({"status": "DISABLED", "expireAt": "2030-01-01T00:00:00+00:00"}, False),
        ({"description": "Managed by RES Connect"}, False),
        ({"description": "res-connect-trial:" + "b" * 64}, False),
        ({"tag": "legacy"}, False),
        ({"telegramId": 987654321}, False),
        (
            {
                "activeInternalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                ]
            },
            False,
        ),
        ({}, True),
    ],
)
def test_expired_paid_trial_adoption_rejects_unproven_accounts(
    remote_overrides: dict[str, Any],
    multiple: bool,
) -> None:
    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    trial = TrialFulfillmentRecord(
        claim_id="99999999-9999-4999-8999-999999999999",
        telegram_id=123456789,
        source="PROMO",
        duration_hours=72,
        device_limit=2,
        status="PENDING",
        provisional_expires_at=datetime.now(UTC) + timedelta(hours=72),
        expires_at=None,
    )

    class RejectedAdoptionClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "88888888-8888-4888-8888-888888888888",
                "username": "rc_existing_paid_user",
                "description": "res-connect-checkout:" + "a" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "EXPIRED",
                "expireAt": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
                "hwidDeviceLimit": 2,
                "activeInternalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/existing",
                **remote_overrides,
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path.startswith("/api/users/by-telegram-id/"):
                matches = [dict(self.remote)]
                if multiple:
                    matches.append({**self.remote, "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"})
                return {"response": matches}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            raise AssertionError("an unproven account must never be patched")

    client = RejectedAdoptionClient()
    with pytest.raises(CommercialPolicyError):
        asyncio.run(client.create_new_trial_user(trial))
    assert client.patches == []


def test_old_paid_chargeback_preserves_a_newer_exact_trial_entitlement() -> None:
    environment = runtime_env()
    environment["REMNAWAVE_TRIAL_SQUAD_UUID"] = TRIAL_SQUAD
    settings = RuntimeSettings.from_mapping(environment)

    class TrialPreservingClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "88888888-8888-4888-8888-888888888888",
                "username": "rc_existing_paid_user",
                "description": "res-connect-trial:" + "a" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "ACTIVE",
                "expireAt": (datetime.now(UTC) + timedelta(hours=72)).isoformat(),
                "hwidDeviceLimit": 2,
                "activeInternalSquads": [
                    {"uuid": TRIAL_SQUAD, "name": "trial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/existing",
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path == "/api/users/by-telegram-id/123456789":
                return {"response": [dict(self.remote)]}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            raise AssertionError("an older paid chargeback must not patch the trial")

    client = TrialPreservingClient()
    marker = client._entitlement_marker(
        (),
        expiry=None,
        device_limit=2,
        status_value="DISABLED",
    )
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="CONFIRMED",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
        entitlement_target_expiry=None,
        entitlement_target_device_limit=2,
        entitlement_target_status="DISABLED",
        entitlement_target_marker=marker,
        entitlement_generation_state="APPLYING",
        entitlement_generation_action="CHARGEBACK",
    )

    preserved = asyncio.run(client.apply_entitlement_target(checkout))
    assert preserved is not None
    assert preserved.uuid == client.remote["uuid"]
    assert client.patches == []
    assert client.remote["description"] == "res-connect-trial:" + "a" * 64
    assert client.remote["status"] == "ACTIVE"


@pytest.mark.parametrize(
    "remote_overrides",
    [
        {"tag": "legacy"},
        {"telegramId": 987654321},
        {"status": "EXPIRED"},
        {"description": "res-connect-checkout:" + "b" * 64},
        {
            "activeInternalSquads": [
                {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
            ]
        },
        {
            "activeInternalSquads": [
                {"uuid": TRIAL_SQUAD, "name": "trial"},
                {"uuid": PROTECTED_SQUAD, "name": "old-users"},
            ]
        },
    ],
)
def test_old_paid_chargeback_fails_closed_for_an_unproven_trial(
    remote_overrides: dict[str, Any],
) -> None:
    environment = runtime_env()
    environment["REMNAWAVE_TRIAL_SQUAD_UUID"] = TRIAL_SQUAD
    settings = RuntimeSettings.from_mapping(environment)

    class UnprovenTrialClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "88888888-8888-4888-8888-888888888888",
                "username": "rc_existing_paid_user",
                "description": "res-connect-trial:" + "a" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "ACTIVE",
                "expireAt": (datetime.now(UTC) + timedelta(hours=72)).isoformat(),
                "hwidDeviceLimit": 2,
                "activeInternalSquads": [
                    {"uuid": TRIAL_SQUAD, "name": "trial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/existing",
                **remote_overrides,
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path == "/api/users/by-telegram-id/123456789":
                return {"response": [dict(self.remote)]}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            raise AssertionError("an unproven trial must not be patched")

    client = UnprovenTrialClient()
    marker = client._entitlement_marker(
        (),
        expiry=None,
        device_limit=2,
        status_value="DISABLED",
    )
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="CONFIRMED",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
        entitlement_target_device_limit=2,
        entitlement_target_status="DISABLED",
        entitlement_target_marker=marker,
        entitlement_generation_state="APPLYING",
        entitlement_generation_action="CHARGEBACK",
    )

    with pytest.raises(CommercialPolicyError):
        asyncio.run(client.apply_entitlement_target(checkout))
    assert client.patches == []


def test_trial_db_failure_leaves_remote_disabled_and_retry_grants_at_most_one_day() -> None:
    class FailFirstExpiryRepository(FakeRepository):
        def __init__(self) -> None:
            super().__init__()
            self.fail_expiry_once = True

        async def ensure_trial_activation_expiry(
            self,
            claim_id: str,
        ) -> TrialFulfillmentRecord:
            if self.fail_expiry_once:
                self.fail_expiry_once = False
                raise RepositoryError("temporary ledger write failure")
            return await super().ensure_trial_activation_expiry(claim_id)

    class DisabledUntilPersistedPanel(FakePanel):
        def __init__(self) -> None:
            super().__init__()
            self.remote_status: str | None = None
            self.remote_expiry: datetime | None = None
            self.activated_at: datetime | None = None

        async def create_new_trial_user(
            self,
            trial: TrialFulfillmentRecord,
        ) -> CreatedPanelUser:
            if self.remote_status is None:
                self.remote_status = "DISABLED"
                self.remote_expiry = trial.provisional_expires_at
            assert self.remote_status in {"DISABLED", "ACTIVE"}
            assert self.remote_expiry is not None
            return CreatedPanelUser(
                uuid="88888888-8888-4888-8888-888888888888",
                subscription_url="https://admin.vpn.example.com/sub/trial",
                expires_at=self.remote_expiry,
                adopted_after_ambiguous_create=True,
            )

        async def finalize_trial_expiry(
            self,
            trial: TrialFulfillmentRecord,
            observed: CreatedPanelUser,
        ) -> CreatedPanelUser:
            assert self.remote_status == "DISABLED"
            assert trial.expires_at is not None
            self.activated_at = datetime.now(UTC)
            self.remote_status = "ACTIVE"
            self.remote_expiry = trial.expires_at
            return replace(observed, expires_at=trial.expires_at)

    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    repository = FailFirstExpiryRepository()
    panel = DisabledUntilPersistedPanel()
    client = TestClient(create_trial_app(settings, repository, panel))
    body = trial_claim()

    failed = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )
    assert failed.status_code == 503
    assert panel.remote_status == "DISABLED"
    assert repository.trials[body["claim_id"]].expires_at is None

    # Model a much later retry without sleeping. The disabled provisional user
    # consumed no access, and activation still receives one fixed 24-hour term.
    pending = repository.trials[body["claim_id"]]
    old_provisional = datetime.now(UTC) - timedelta(days=2)
    repository.trials[body["claim_id"]] = replace(
        pending,
        provisional_expires_at=old_provisional,
    )
    panel.remote_expiry = old_provisional

    delivered = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )

    assert delivered.status_code == 200
    assert panel.remote_status == "ACTIVE"
    assert panel.activated_at is not None
    assert panel.remote_expiry is not None
    active_term = panel.remote_expiry - panel.activated_at
    assert timedelta(hours=23, minutes=59) <= active_term <= timedelta(hours=24)


def test_ambiguous_trial_create_and_expiry_patch_reuse_one_persisted_expiry() -> None:
    class AmbiguousTrialPanel(FakePanel):
        def __init__(self) -> None:
            super().__init__()
            self.remote_expiry: datetime | None = None
            self.create_attempts = 0
            self.finalize_attempts = 0
            self.remote_status = "DISABLED"

        async def create_new_trial_user(
            self,
            trial: TrialFulfillmentRecord,
        ) -> CreatedPanelUser:
            self.create_attempts += 1
            if self.remote_expiry is None:
                self.remote_expiry = trial.provisional_expires_at
                self.remote_status = "DISABLED"
                raise CommercialPanelUnavailable("ambiguous create response")
            return CreatedPanelUser(
                uuid="88888888-8888-4888-8888-888888888888",
                subscription_url="https://admin.vpn.example.com/sub/trial",
                expires_at=self.remote_expiry,
                adopted_after_ambiguous_create=True,
            )

        async def finalize_trial_expiry(
            self,
            trial: TrialFulfillmentRecord,
            observed: CreatedPanelUser,
        ) -> CreatedPanelUser:
            self.finalize_attempts += 1
            assert trial.expires_at is not None
            self.remote_expiry = trial.expires_at
            self.remote_status = "ACTIVE"
            if self.finalize_attempts == 1:
                raise CommercialPanelUnavailable("ambiguous expiry patch response")
            return replace(observed, expires_at=self.remote_expiry)

    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    repository = FakeRepository()
    panel = AmbiguousTrialPanel()
    client = TestClient(create_trial_app(settings, repository, panel))
    body = trial_claim()

    assert client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    ).status_code == 503
    assert repository.trials[body["claim_id"]].expires_at is None

    assert client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    ).status_code == 503
    fixed_expiry = repository.trials[body["claim_id"]].expires_at
    assert fixed_expiry is not None

    delivered = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=body,
    )
    assert delivered.status_code == 200
    assert datetime.fromisoformat(delivered.json()["expires_at"]) == fixed_expiry
    assert panel.remote_expiry == fixed_expiry
    assert panel.remote_status == "ACTIVE"
    assert panel.create_attempts == 3
    assert panel.finalize_attempts == 2


def test_real_trial_finalizer_reactivates_disabled_user_with_exact_activation_expiry() -> None:
    settings = RuntimeSettings.from_mapping(trial_runtime_env())
    provisional = datetime.now(UTC) - timedelta(days=1)
    activation = datetime.now(UTC) + timedelta(hours=24)
    trial = TrialFulfillmentRecord(
        claim_id="99999999-9999-4999-8999-999999999999",
        telegram_id=123456789,
        source="ONBOARDING",
        duration_hours=24,
        device_limit=2,
        status="PENDING",
        provisional_expires_at=provisional,
        expires_at=activation,
    )

    class ExpiredTrialClient(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "88888888-8888-4888-8888-888888888888",
                "username": "rt_99999999999949998999999999999999",
                "description": self._trial_ownership_marker(trial),
                "tag": "RES_CONNECT", "telegramId": 123456789,
                "status": "DISABLED", "expireAt": activation.isoformat(),
                "hwidDeviceLimit": 2,
                "activeInternalSquads": [{"uuid": TRIAL_SQUAD, "name": "trial"}],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/trial",
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path == "/api/users/88888888-8888-4888-8888-888888888888":
                return {"response": dict(self.remote)}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body)); self.remote.update(body)
            return {"response": dict(self.remote)}

    client = ExpiredTrialClient()
    observed = CreatedPanelUser(
        uuid="88888888-8888-4888-8888-888888888888",
        subscription_url="https://admin.vpn.example.com/sub/trial",
        expires_at=activation,
        adopted_after_ambiguous_create=True,
    )
    finalized = asyncio.run(client.finalize_trial_expiry(trial, observed))
    assert finalized.expires_at == activation
    assert client.remote["status"] == "ACTIVE"
    assert client.patches[0] == {
        "username": "rt_99999999999949998999999999999999",
        "expireAt": activation.isoformat(),
        "status": "ACTIVE",
    }


def test_internal_trial_is_once_per_telegram_and_disabled_by_default(
    trial_runtime,
    runtime,
) -> None:
    client, _, _, panel, settings = trial_runtime
    first = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=trial_claim(),
    )
    duplicate = client.post(
        "/internal/res-connect/trials/fulfill",
        headers=trial_headers(settings),
        json=trial_claim(claim_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
    )

    assert first.status_code == 200
    assert duplicate.status_code == 409
    assert len(panel.trial_create_calls) == 1

    disabled_client, disabled_repository, _, disabled_panel, _ = runtime
    disabled = disabled_client.post(
        "/internal/res-connect/trials/fulfill",
        json=trial_claim(),
    )
    assert disabled.status_code == 404
    assert disabled_repository.trials == {}
    assert disabled_panel.trial_create_calls == []


def test_exact_prices_devices_and_extra_device_contract(runtime) -> None:
    client, _, _, _, _ = runtime
    response = client.get("/cabinet/landing/res-connect")
    assert response.status_code == 200
    tariff = response.json()["tariffs"][0]
    assert {period["days"]: period["price_kopeks"] for period in tariff["periods"]} == {
        3: 5_900,
        30: 23_900,
        90: 67_900,
    }
    assert tariff["device_limit"] == 2
    assert tariff["extra_device_price_kopeks"] == 4_900


def test_create_sends_stable_opaque_metadata_user_id_and_exact_amount(runtime) -> None:
    client, repository, provider, _, settings = runtime
    first = purchase(client)
    first_record = next(iter(repository.records.values()))
    confirmed = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(first_record, provider, "CONFIRMED"),
    )
    assert confirmed.status_code == 200
    second = purchase(client)
    assert first["payment_url"].startswith("https://")
    assert second["payment_url"].startswith("https://")
    assert len(provider.create_calls) == 2
    first_call, second_call = provider.create_calls
    assert first_call["amount_kopeks"] == 23_900 + 4_900
    assert first_call["stable_user_id"] == second_call["stable_user_id"]
    assert first_call["stable_user_id"].startswith("rc_")
    assert "buyer" not in first_call["stable_user_id"].lower()
    assert first_call["return_url"] == "https://vpn.example.com/payment/success"


def test_only_one_subscription_create_can_be_inflight_per_telegram(runtime) -> None:
    client, repository, provider, _, settings = runtime
    purchase(client, extra_devices=0)

    second = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 0,
            "language": "ru",
        },
    )

    assert second.status_code == 409
    assert "незавершённая оплата подписки" in second.json()["detail"]
    assert len(repository.records) == 1
    assert len(provider.create_calls) == 1


def test_ambiguous_subscription_create_stays_reserved_and_blocks_retry(runtime) -> None:
    client, repository, _, _, settings = runtime

    class AmbiguousProvider(FakeProvider):
        async def create_payment(self, **kwargs: Any) -> ProviderPayment:
            self.create_calls.append(dict(kwargs))
            raise ProviderCreateOutcomeUnknown("provider outcome is unknown")

    provider = AmbiguousProvider()
    client.app.state.checkout_service.provider = provider
    body = {
        "tariff_id": 1,
        "period_days": 30,
        "checkout_token": checkout_token(settings),
        "payment_method": "platega_2",
        "is_gift": False,
        "extra_devices": 0,
        "language": "ru",
    }

    first = client.post("/cabinet/landing/res-connect/purchase", json=body)
    retry = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={**body, "checkout_token": checkout_token(settings)},
    )

    assert first.status_code == 503
    assert "Do not retry" in first.json()["detail"]
    assert retry.status_code == 409
    assert "незавершённая оплата подписки" in retry.json()["detail"]
    record = next(iter(repository.records.values()))
    assert record.status == "CREATING"
    assert record.provider_transaction_id is None
    assert len(provider.create_calls) == 1


def test_device_addon_without_delivered_base_ledger_never_reaches_platega(
    runtime,
) -> None:
    client, repository, provider, panel, settings = runtime

    response = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )

    assert response.status_code == 409
    assert "базовую подписку" in response.json()["detail"]
    assert panel.device_eligibility_calls == [(123456789, 1)]
    assert repository.records == {}
    assert provider.create_calls == []


def test_device_addon_route_has_a_distinct_strict_request_and_price(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    confirm_latest_subscription(runtime)

    result = device_addon_purchase(client, additional_devices=3)

    assert result["payment_url"].startswith("https://")
    record = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )
    assert record.purchase_kind == "DEVICE_ADDON"
    assert record.period_days == 0
    assert record.extra_devices == 3
    assert record.amount_kopeks == 3 * 4_900
    assert provider.create_calls[-1]["amount_kopeks"] == 3 * 4_900
    assert panel.device_eligibility_calls == [(123456789, 3)]

    invalid_shape = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
            "extra_devices": 1,
        },
    )
    assert invalid_shape.status_code == 422
    assert len(repository.records) == 2
    assert len(provider.create_calls) == 2
    assert panel.device_eligibility_calls == [(123456789, 3)]


def test_only_one_device_addon_can_be_inflight_per_telegram_identity(runtime) -> None:
    client, repository, provider, _, settings = runtime
    confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)

    second = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )

    assert second.status_code == 409
    assert "незавершённая доплата" in second.json()["detail"]
    assert len(repository.records) == 2
    assert len(provider.create_calls) == 2


def test_ambiguous_device_addon_create_keeps_reservation_until_callback(runtime) -> None:
    client, repository, original_provider, panel, settings = runtime
    confirm_latest_subscription(runtime)

    class AmbiguousProvider(FakeProvider):
        async def create_payment(self, **kwargs: Any) -> ProviderPayment:
            self.create_calls.append(dict(kwargs))
            raise ProviderCreateOutcomeUnknown("provider accepted outcome is unknown")

    provider = AmbiguousProvider()
    client.app.state.checkout_service.provider = provider
    first = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )

    assert first.status_code == 503
    addon = next(
        record
        for record in repository.records.values()
        if record.purchase_kind == "DEVICE_ADDON"
    )
    assert addon.status == "CREATING"
    assert addon.provider_transaction_id is None

    retry = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )
    assert retry.status_code == 409
    assert "незавершённая доплата" in retry.json()["detail"]
    assert len(provider.create_calls) == 1

    # If Platega accepted the timed-out POST, its authenticated callback can
    # still attach the provider-generated ID through the committed random
    # correlation payload and deliver the reserved entitlement exactly once.
    provider.transactions["provider-ambiguous"] = {
        "id": "provider-ambiguous",
        "status": "CONFIRMED",
        "payload": addon.correlation_payload,
        "paymentDetails": {"amount": 49, "currency": "RUB"},
        "metadata": {"userId": addon.stable_user_id},
    }
    confirmed = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json={
            "id": "provider-ambiguous",
            "status": "CONFIRMED",
            "payload": addon.correlation_payload,
        },
    )
    assert confirmed.status_code == 200
    final = repository.records[addon.purchase_id]
    assert final.status == "DELIVERED"
    assert final.provider_transaction_id == "provider-ambiguous"
    assert final.fulfillment_count == 1
    assert len(panel.entitlement_apply_calls) >= 2
    assert len(original_provider.create_calls) == 1


def test_definitive_device_addon_create_rejection_releases_reservation(runtime) -> None:
    client, repository, _, _, settings = runtime
    confirm_latest_subscription(runtime)

    class RejectedProvider(FakeProvider):
        async def create_payment(self, **kwargs: Any) -> ProviderPayment:
            self.create_calls.append(dict(kwargs))
            raise ProviderCreateRejected("invalid provider request")

    provider = RejectedProvider()
    client.app.state.checkout_service.provider = provider
    response = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )

    assert response.status_code == 502
    addon = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )
    assert addon.status == "CREATE_FAILED"
    assert len(provider.create_calls) == 1


@pytest.mark.parametrize("first_purchase", ["subscription", "addon"])
def test_cross_kind_capacity_is_reserved_before_a_second_provider_charge(
    runtime,
    first_purchase: str,
) -> None:
    client, repository, provider, _, settings = runtime
    confirm_latest_subscription(runtime)

    if first_purchase == "subscription":
        purchase(client, extra_devices=8)
        rejected = client.post(
            "/cabinet/landing/res-connect/device-addons/purchase",
            json={
                "checkout_token": checkout_token(settings),
                "payment_method": "platega_2",
                "additional_devices": 1,
            },
        )
    else:
        device_addon_purchase(client, additional_devices=8)
        rejected = client.post(
            "/cabinet/landing/res-connect/purchase",
            json={
                "tariff_id": 1,
                "period_days": 30,
                "checkout_token": checkout_token(settings),
                "payment_method": "platega_2",
                "is_gift": False,
                "extra_devices": 1,
                "language": "ru",
            },
        )

    assert rejected.status_code == 409
    assert "конфликтует" in rejected.json()["detail"]
    # Base delivery plus the first reservation are the only provider calls and
    # durable rows. The rejected checkout never reaches Platega.
    assert len(provider.create_calls) == 2
    assert len(repository.records) == 2


def test_delivered_addon_blocks_an_over_capacity_renewal_before_payment(runtime) -> None:
    client, repository, provider, _, settings = runtime
    confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)
    addon = next(
        record
        for record in repository.records.values()
        if record.purchase_kind == "DEVICE_ADDON"
    )
    delivered = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(addon, provider, "CONFIRMED"),
    )
    assert delivered.status_code == 200
    calls_before = len(provider.create_calls)
    rows_before = len(repository.records)

    rejected = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 8,
            "language": "ru",
        },
    )

    assert rejected.status_code == 409
    assert "конфликтует" in rejected.json()["detail"]
    assert len(provider.create_calls) == calls_before
    assert len(repository.records) == rows_before


def test_postgres_capacity_check_and_insert_share_the_identity_transaction_lock() -> None:
    source = inspect.getsource(PostgresCheckoutRepository.create_checkout)

    transaction = source.index("async with self.engine.begin()")
    identity_lock = source.index("pg_advisory_xact_lock")
    capacity_read = source.index("WITH latest_delivered_subscription")
    capacity_check = source.index("_ensure_device_capacity_available")
    reservation_insert = source.index("INSERT INTO res_connect_checkout_purchases")

    assert transaction < identity_lock < capacity_read < capacity_check < reservation_insert
    for reserving_status in CAPACITY_RESERVING_STATUSES:
        assert f"'{reserving_status}'" in source


def test_shared_remnawave_identity_lock_is_bounded_and_normalizes_db_errors() -> None:
    source = inspect.getsource(PostgresCheckoutRepository.lock_identity)

    assert "SET LOCAL lock_timeout = '15s'" in source
    assert "pg_advisory_xact_lock" in source
    assert "except SQLAlchemyError" in source
    assert "RepositoryError" in source


def test_device_addon_auth_and_eligibility_fail_before_payment_or_checkout(runtime) -> None:
    client, repository, provider, panel, _ = runtime
    invalid_auth = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": "x" * 41,
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )
    assert invalid_auth.status_code == 401
    assert repository.records == {}
    assert provider.create_calls == []
    assert panel.device_eligibility_calls == []

    panel.blocked = True
    blocked = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(client.app.state.settings),
            "payment_method": "platega_2",
            "additional_devices": 2,
        },
    )
    assert blocked.status_code == 409
    assert repository.records == {}
    assert provider.create_calls == []
    assert panel.device_eligibility_calls == [(123456789, 2)]


def test_device_addon_eligibility_read_outage_is_retryable_before_payment(runtime) -> None:
    client, repository, provider, panel, _ = runtime
    panel.unavailable = True

    response = client.post(
        "/cabinet/landing/res-connect/device-addons/purchase",
        json={
            "checkout_token": checkout_token(client.app.state.settings),
            "payment_method": "platega_2",
            "additional_devices": 1,
        },
    )

    assert response.status_code == 503
    assert repository.records == {}
    assert provider.create_calls == []
    assert panel.device_eligibility_calls == [(123456789, 1)]


def test_checkout_authorization_token_can_create_only_one_payment(runtime) -> None:
    client, repository, provider, _, settings = runtime
    token = checkout_token(settings)
    body = {
        "tariff_id": 1,
        "period_days": 30,
        "checkout_token": token,
        "payment_method": "platega_2",
        "is_gift": False,
        "extra_devices": 0,
    }

    first = client.post("/cabinet/landing/res-connect/purchase", json=body)
    replay = client.post("/cabinet/landing/res-connect/purchase", json=body)

    assert first.status_code == 200
    assert replay.status_code == 409
    assert len(repository.records) == 1
    assert len(provider.create_calls) == 1


def test_revoked_checkout_token_is_rejected_before_provider_or_database() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel()

    def reject_revoked(request: httpx.Request) -> httpx.Response:
        assert request.url == (
            "http://res-connect-api:8000/api/v1/internal/checkout-token/introspect"
        )
        assert request.headers["X-Checkout-Auth-Secret"] == settings.checkout_auth_secret
        return httpx.Response(
            401,
            json={"detail": "Checkout authorization is no longer active"},
        )

    authorizer = HttpCheckoutAuthorizer(
        settings,
        transport=httpx.MockTransport(reject_revoked),
    )
    client = TestClient(
        create_app(
            settings,
            repository,
            provider,
            panel,
            checkout_authorizer=authorizer,
        )
    )
    response = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 0,
        },
    )

    assert response.status_code == 401
    assert repository.records == {}
    assert provider.create_calls == []


def test_active_checkout_introspection_preserves_payment_creation() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel()
    token = checkout_token(settings, telegram_id=123456789)

    def accept_active(request: httpx.Request) -> httpx.Response:
        assert request.url == (
            "http://res-connect-api:8000/api/v1/internal/checkout-token/introspect"
        )
        assert request.headers["X-Checkout-Auth-Secret"] == settings.checkout_auth_secret
        assert json.loads(request.content) == {"checkout_token": token}
        return httpx.Response(200, json={"active": True, "telegram_id": 123456789})

    client = TestClient(
        create_app(
            settings,
            repository,
            provider,
            panel,
            checkout_authorizer=HttpCheckoutAuthorizer(
                settings,
                transport=httpx.MockTransport(accept_active),
            ),
        )
    )
    response = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": token,
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 0,
        },
    )

    assert response.status_code == 200
    assert len(repository.records) == 1
    assert len(provider.create_calls) == 1


def test_purchase_body_and_unused_gift_fields_are_bounded_before_provider(runtime) -> None:
    client, _, provider, _, _ = runtime
    oversized = client.post(
        "/cabinet/landing/res-connect/purchase",
        content=b"{" + b"x" * (16 * 1024) + b"}",
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413

    invalid_gift_field = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": checkout_token(client.app.state.settings),
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 0,
            "gift_message": "x" * 501,
        },
    )
    assert invalid_gift_field.status_code == 422
    assert provider.create_calls == []


def test_callback_auth_is_checked_before_provider_or_database(runtime) -> None:
    client, repository, provider, panel, _ = runtime
    purchase(client)
    payload = callback_payload(repository, provider, "CONFIRMED")

    response = client.post("/platega-webhook", json=payload)

    assert response.status_code == 401
    assert provider.get_calls == 0
    assert panel.create_calls == []


def test_confirmed_callback_replay_fulfils_exactly_once(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    result = purchase(client)
    payload = callback_payload(repository, provider, "CONFIRMED")

    first = client.post("/platega-webhook", headers=auth_headers(settings), json=payload)
    second = client.post("/platega-webhook", headers=auth_headers(settings), json=payload)

    assert first.status_code == second.status_code == 200
    assert len(panel.create_calls) == 1
    assert repository.identity_locks == [123456789]
    record = next(iter(repository.records.values()))
    assert record.status == "DELIVERED"
    assert record.fulfillment_count == 1
    assert record.callback_count == 2
    public = client.get(f"/cabinet/landing/purchase/{result['purchase_token']}")
    assert public.status_code == 200
    assert public.headers["cache-control"] == "no-store"
    assert public.headers["referrer-policy"] == "no-referrer"
    assert public.json()["status"] == "delivered"
    assert public.json()["subscription_url"].startswith("https://")
    assert public.json()["contact_value"] is None


def test_device_addon_callback_auth_reconcile_and_replay_are_safe(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    confirm_latest_subscription(runtime)
    result = device_addon_purchase(client, additional_devices=2)
    record = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )
    transaction_id = record.provider_transaction_id
    assert transaction_id is not None
    reads_before = provider.get_calls
    applies_before = len(panel.entitlement_apply_calls)

    unauthenticated = client.post(
        "/platega-webhook",
        json={
            "id": transaction_id,
            "status": "CONFIRMED",
            "payload": record.correlation_payload,
        },
    )
    assert unauthenticated.status_code == 401
    assert provider.get_calls == reads_before
    assert len(panel.entitlement_apply_calls) == applies_before

    pending = client.post(
        f"/cabinet/landing/purchase/{result['purchase_token']}/reconcile"
    )
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"
    assert len(panel.entitlement_apply_calls) == applies_before

    provider.transactions[transaction_id]["status"] = "CONFIRMED"
    confirmed = client.post(
        f"/cabinet/landing/purchase/{result['purchase_token']}/reconcile"
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "delivered"
    assert confirmed.json()["purchase_kind"] == "DEVICE_ADDON"
    assert confirmed.json()["additional_devices"] == 2
    assert confirmed.json()["subscription_url"] is None
    assert len(panel.entitlement_apply_calls) == applies_before + 1
    assert len(panel.create_calls) == 1

    replay_payload = {
        "id": transaction_id,
        "status": "CONFIRMED",
        "payload": record.correlation_payload,
    }
    replay = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=replay_payload,
    )
    assert replay.status_code == 200
    assert len(panel.entitlement_apply_calls) == applies_before + 1
    final = repository.records[record.purchase_id]
    assert final.purchase_kind == "DEVICE_ADDON"
    assert final.status == "DELIVERED"
    assert final.fulfillment_count == 1


def test_device_addon_callback_uses_distinct_events_and_chargeback_branch(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    confirm_latest_subscription(runtime)
    events: list[str] = []

    async def capture_event(_checkout: CheckoutRecord, event_type: str):
        events.append(event_type)
        return None

    client.app.state.checkout_service._publish_payment_event = capture_event
    device_addon_purchase(client, additional_devices=1)
    addon = next(item for item in repository.records.values() if item.purchase_kind == "DEVICE_ADDON")
    confirmed = callback_for(addon, provider, "CONFIRMED")
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=confirmed,
    ).status_code == 200

    chargeback = callback_for(addon, provider, "CHARGEBACKED")
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=chargeback,
    ).status_code == 200

    assert "payment.device_addon.confirmed" in events
    assert "payment.device_addon.chargeback" in events
    assert "payment.confirmed" not in events
    assert "payment.chargeback" not in events
    assert len(panel.entitlement_apply_calls) == 3
    assert len(panel.device_increase_calls) == 2
    assert len(panel.device_revoke_calls) == 0
    assert len(panel.create_calls) == 1
    assert panel.revoke_calls == []


def test_device_addon_confirm_after_natural_expiry_is_durable_and_replay_safe(
    runtime,
) -> None:
    client, repository, provider, panel, settings = runtime
    base = confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)
    addon = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )
    expired_effective_at = datetime.now(UTC) - timedelta(days=31)
    repository.records[base.purchase_id] = replace(
        repository.records[base.purchase_id],
        entitlement_effective_at=expired_effective_at,
    )
    payload = callback_for(addon, provider, "CONFIRMED")
    applies_before = len(panel.entitlement_apply_calls)

    confirmed = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )
    replay = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )

    assert confirmed.status_code == replay.status_code == 200
    delivered = repository.records[addon.purchase_id]
    assert delivered.status == "DELIVERED"
    assert delivered.entitlement_target_status == "DISABLED"
    assert delivered.entitlement_target_device_limit == 3
    assert delivered.entitlement_target_expiry == (
        expired_effective_at + timedelta(days=30)
    )
    assert delivered.fulfillment_count == 1
    assert len(panel.entitlement_apply_calls) == applies_before + 1


def test_addon_survives_base_chargeback_before_confirm_and_next_renewal(
    runtime,
) -> None:
    client, repository, provider, panel, settings = runtime
    base = confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)
    addon = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )

    reversed_base = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(base, provider, "CHARGEBACKED"),
    )
    addon_payload = callback_for(addon, provider, "CONFIRMED")
    confirmed_addon = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=addon_payload,
    )
    applies_after_confirm = len(panel.entitlement_apply_calls)
    replay = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=addon_payload,
    )

    assert reversed_base.status_code == 200
    assert confirmed_addon.status_code == replay.status_code == 200
    durable_addon = repository.records[addon.purchase_id]
    assert durable_addon.status == "DELIVERED"
    assert durable_addon.entitlement_target_status == "DISABLED"
    assert durable_addon.entitlement_target_expiry is None
    assert durable_addon.entitlement_target_device_limit == 3
    assert durable_addon.fulfillment_count == 1
    assert len(panel.entitlement_apply_calls) == applies_after_confirm

    renewal = confirm_latest_subscription(runtime)

    assert renewal.entitlement_target_status == "ACTIVE"
    assert renewal.entitlement_target_device_limit == 3
    assert addon.purchase_id in {row[0] for row in renewal.entitlement_rows}


@pytest.mark.parametrize(
    ("base_age_days", "expected_addon_target_status"),
    [(31, "DISABLED"), (1, "ACTIVE")],
)
def test_delayed_addon_preserves_newer_trial_and_renewal_retains_slot(
    base_age_days: int,
    expected_addon_target_status: str,
) -> None:
    environment = runtime_env()
    environment["REMNAWAVE_TRIAL_SQUAD_UUID"] = TRIAL_SQUAD
    settings = RuntimeSettings.from_mapping(environment)
    repository = FakeRepository()
    provider = FakeProvider()

    class TrialRacePanel(RemnawaveCreateOnlyClient):
        def __init__(self) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote: dict[str, Any] = {}

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path == "/api/users/by-telegram-id/123456789":
                return {"response": [dict(self.remote)]}
            if path == "/api/users/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa":
                return {"response": dict(self.remote)}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            self.remote.update(body)
            return {"response": dict(self.remote)}

        async def _post_new_user(self, body: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError(f"the existing trial must be converted in place: {body}")

    panel = TrialRacePanel()
    now = datetime.now(UTC)
    base_id = "44444444-4444-4444-8444-444444444444"
    initial_effective_at = now
    initial_expiry = initial_effective_at + timedelta(days=30)
    initial_marker = panel._entitlement_marker(
        (base_id,),
        expiry=initial_expiry,
        device_limit=2,
        status_value="ACTIVE",
    )
    base = CheckoutRecord(
        purchase_id=base_id,
        payment_id="33333333-3333-4333-8333-333333333333",
        token_hash="b" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="DELIVERED",
        correlation_payload="res-connect:44444444-4444-4444-8444-444444444444",
        purchase_kind="SUBSCRIPTION",
        provider_transaction_id="provider-base",
        provider_status="CONFIRMED",
        panel_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        subscription_url="https://admin.vpn.example.com/sub/existing",
        delivered_at=now,
        fulfillment_count=1,
        entitlement_effective_at=initial_effective_at,
        entitlement_target_expiry=initial_expiry,
        entitlement_target_device_limit=2,
        entitlement_target_status="ACTIVE",
        entitlement_target_marker=initial_marker,
        entitlement_generation_state="APPLIED",
    )
    repository.records[base.purchase_id] = base
    panel.remote = {
        "uuid": base.panel_uuid,
        "username": "rc_existing_paid_user",
        "description": initial_marker,
        "tag": "RES_CONNECT",
        "telegramId": 123456789,
        "status": "ACTIVE",
        "expireAt": initial_expiry.isoformat(),
        "hwidDeviceLimit": 2,
        "activeInternalSquads": [
            {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
        ],
        "subscriptionUrl": base.subscription_url,
    }
    runtime = (
        TestClient(
            without_event_delivery(
                create_app(settings, repository, provider, panel)
            )
        ),
        repository,
        provider,
        panel,
        settings,
    )
    client = runtime[0]
    device_addon_purchase(client, additional_devices=1)
    addon = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON"
    )

    # Platega is still processing while the paid term moves in time and a
    # newer promo trial becomes the exact live Remnawave entitlement.
    repository.records[base.purchase_id] = replace(
        repository.records[base.purchase_id],
        entitlement_effective_at=now - timedelta(days=base_age_days),
    )
    panel.remote.update(
        status="ACTIVE",
        expireAt=(now + timedelta(days=3)).isoformat(),
        hwidDeviceLimit=2,
        description="res-connect-trial:" + "a" * 64,
        activeInternalSquads=[{"uuid": TRIAL_SQUAD, "name": "trial"}],
    )
    trial_snapshot = dict(panel.remote)
    payload = callback_for(addon, provider, "CONFIRMED")
    confirmed = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )
    replay = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )

    assert confirmed.status_code == replay.status_code == 200
    durable_addon = repository.records[addon.purchase_id]
    assert durable_addon.status == "DELIVERED"
    assert durable_addon.entitlement_target_status == expected_addon_target_status
    assert durable_addon.entitlement_target_device_limit == 3
    assert durable_addon.fulfillment_count == 1
    assert panel.remote == trial_snapshot
    assert panel.patches == []

    renewal = confirm_latest_subscription(runtime)

    assert renewal.entitlement_target_status == "ACTIVE"
    assert renewal.entitlement_target_device_limit == 3
    assert panel.remote["status"] == "ACTIVE"
    assert panel.remote["hwidDeviceLimit"] == 3
    assert panel.remote["activeInternalSquads"] == [COMMERCIAL_SQUAD]
    assert len(panel.patches) == 1


@pytest.mark.parametrize(
    ("panel_failure", "expected_status", "expected_record_status"),
    [
        ("unavailable", 503, "PENDING"),
        ("blocked", 409, "FULFILLMENT_BLOCKED"),
    ],
)
def test_device_addon_callback_distinguishes_retryable_and_policy_failures(
    runtime,
    panel_failure: str,
    expected_status: int,
    expected_record_status: str,
) -> None:
    client, repository, provider, panel, settings = runtime
    confirm_latest_subscription(runtime)
    device_addon_purchase(client)
    addon = next(item for item in repository.records.values() if item.purchase_kind == "DEVICE_ADDON")
    payload = callback_for(addon, provider, "CONFIRMED")
    setattr(panel, panel_failure, True)

    response = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )

    assert response.status_code == expected_status
    record = repository.records[addon.purchase_id]
    assert record.status == expected_record_status
    assert record.fulfillment_count == 0
    assert len(panel.entitlement_apply_calls) == 2
    assert len(panel.create_calls) == 1


def test_entitlement_ledger_recomputes_each_surviving_subscription_order(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    first = confirm_latest_subscription(runtime)
    first_effective = first.entitlement_effective_at
    assert first_effective is not None

    second = confirm_latest_subscription(runtime)
    second_effective = second.entitlement_effective_at
    assert second_effective is not None
    combined_marker = second.entitlement_target_marker

    removed_latest = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(second, provider, "CHARGEBACKED"),
    )
    assert removed_latest.status_code == 200
    second_reversal = repository.records[second.purchase_id]
    assert second_reversal.entitlement_target_expiry == first_effective + timedelta(days=30)
    assert second_reversal.entitlement_target_marker != combined_marker
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(first, provider, "CHARGEBACKED"),
    ).status_code == 200

    # A fresh pair exercises the inverse order: removing old A must recompute
    # B from B's payment time, not preserve the previous A+B remote expiry.
    third = confirm_latest_subscription(runtime)
    fourth = confirm_latest_subscription(runtime)
    fourth_effective = fourth.entitlement_effective_at
    assert fourth_effective is not None
    removed_old = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(third, provider, "CHARGEBACKED"),
    )
    assert removed_old.status_code == 200
    old_reversal = repository.records[third.purchase_id]
    surviving = [
        row for row in old_reversal.entitlement_rows
        if row[0] == fourth.purchase_id
    ]
    assert surviving
    assert old_reversal.entitlement_target_status == "ACTIVE"
    assert old_reversal.entitlement_target_expiry == fourth_effective + timedelta(days=30)
    assert old_reversal.entitlement_target_device_limit == 2
    assert len(panel.entitlement_apply_calls) == 7


def test_base_chargeback_after_addon_disables_and_replay_cannot_clobber(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    base = confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)
    addon = next(item for item in repository.records.values() if item.purchase_kind == "DEVICE_ADDON")
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(addon, provider, "CONFIRMED"),
    ).status_code == 200

    chargeback = callback_for(base, provider, "CHARGEBACKED")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=chargeback
    ).status_code == 200
    reversed_base = repository.records[base.purchase_id]
    assert reversed_base.entitlement_target_status == "DISABLED"
    calls_after_reversal = len(panel.entitlement_apply_calls)
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=chargeback
    ).status_code == 200
    assert len(panel.entitlement_apply_calls) == calls_after_reversal


def test_old_addon_chargeback_preserves_newer_addon_entitlement(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    base = confirm_latest_subscription(runtime)
    device_addon_purchase(client, additional_devices=1)
    first_addon = next(item for item in repository.records.values() if item.purchase_kind == "DEVICE_ADDON")
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(first_addon, provider, "CONFIRMED"),
    ).status_code == 200

    device_addon_purchase(client, additional_devices=2)
    second_addon = next(
        item for item in repository.records.values()
        if item.purchase_kind == "DEVICE_ADDON" and item.purchase_id != first_addon.purchase_id
    )
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(second_addon, provider, "CONFIRMED"),
    ).status_code == 200
    marker_with_both = repository.records[second_addon.purchase_id].entitlement_target_marker

    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(first_addon, provider, "CHARGEBACKED"),
    ).status_code == 200
    reversal = repository.records[first_addon.purchase_id]
    assert reversal.entitlement_target_device_limit == 4
    assert reversal.entitlement_target_status == "ACTIVE"
    assert reversal.entitlement_target_marker != marker_with_both
    assert {row[0] for row in reversal.entitlement_rows} == {
        base.purchase_id,
        second_addon.purchase_id,
    }


def test_ambiguous_generation_blocks_later_provider_create_and_reuses_target(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    first = confirm_latest_subscription(runtime)
    panel.unavailable = True
    purchase(client, extra_devices=0)
    pending = next(
        item for item in repository.records.values()
        if item.purchase_id != first.purchase_id and item.status == "PENDING"
    )
    first_try = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(pending, provider, "CONFIRMED"),
    )
    assert first_try.status_code == 503
    persisted = repository.records[pending.purchase_id]
    assert persisted.entitlement_generation_state == "APPLYING"
    marker = persisted.entitlement_target_marker
    expiry = persisted.entitlement_target_expiry

    provider_calls_before = len(provider.create_calls)
    rows_before = len(repository.records)
    blocked = client.post(
        "/cabinet/landing/res-connect/purchase",
        json={
            "tariff_id": 1,
            "period_days": 30,
            "checkout_token": checkout_token(settings),
            "payment_method": "platega_2",
            "is_gift": False,
            "extra_devices": 0,
            "language": "ru",
        },
    )
    assert blocked.status_code == 409
    assert "незавершённая оплата подписки" in blocked.json()["detail"]
    assert len(provider.create_calls) == provider_calls_before
    assert len(repository.records) == rows_before

    panel.unavailable = False
    retry = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(persisted, provider, "CONFIRMED"),
    )
    assert retry.status_code == 200
    delivered = repository.records[pending.purchase_id]
    assert delivered.entitlement_target_marker == marker
    assert delivered.entitlement_target_expiry == expiry


def test_pending_generation_action_is_reconciled_before_opposite_callback(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    base = confirm_latest_subscription(runtime)
    panel.unavailable = True
    pending_chargeback = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(base, provider, "CHARGEBACKED"),
    )
    assert pending_chargeback.status_code == 503
    assert repository.records[base.purchase_id].entitlement_generation_action == "CHARGEBACK"

    panel.unavailable = False
    opposite = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(base, provider, "CONFIRMED"),
    )
    assert opposite.status_code == 503
    assert opposite.json()["reason"] == "previous_entitlement_generation_reconciled"
    assert repository.records[base.purchase_id].status == "CHARGEBACKED"


def test_pending_confirm_is_finalized_before_new_chargeback_generation(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    panel.unavailable = True
    purchase(client, extra_devices=0)
    pending = next(iter(repository.records.values()))
    assert client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(pending, provider, "CONFIRMED"),
    ).status_code == 503
    persisted = repository.records[pending.purchase_id]
    assert persisted.entitlement_generation_action == "CONFIRM"

    panel.unavailable = False
    first_chargeback = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(persisted, provider, "CHARGEBACKED"),
    )
    assert first_chargeback.status_code == 503
    assert first_chargeback.json()["reason"] == "previous_entitlement_generation_reconciled"
    assert repository.records[pending.purchase_id].status == "DELIVERED"

    final_chargeback = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=callback_for(repository.records[pending.purchase_id], provider, "CHARGEBACKED"),
    )
    assert final_chargeback.status_code == 200
    final = repository.records[pending.purchase_id]
    assert final.status == "CHARGEBACKED"
    assert final.entitlement_target_status == "DISABLED"


def test_callback_accepts_commission_adjusted_amount_and_reconcile_is_a_safe_fallback(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    result = purchase(client, period_days=3, extra_devices=0)
    record = next(iter(repository.records.values()))
    provider.transactions[record.provider_transaction_id]["status"] = "CONFIRMED"

    # Depending on the configured fee split, Platega's callback total can be
    # above or below the merchant order total. The provider read and random
    # correlation bind it to the exact server-created checkout instead.
    payload = callback_payload(repository, provider, "CONFIRMED")
    payload["amount"] = "54.87"
    payload["currency"] = "RUB"
    callback = client.post("/platega-webhook", headers=auth_headers(settings), json=payload)
    assert callback.status_code == 200
    assert len(panel.create_calls) == 1

    # A new purchase can self-reconcile after a delayed/missing webhook, but
    # only through its random browser purchase token.
    next_result = purchase(client, period_days=3, extra_devices=0)
    next_record = repository.records[next(iter({
        key for key, value in repository.records.items()
        if value.token_hash != record.token_hash
    }))]
    assert next_record.provider_transaction_id is not None
    provider.transactions[next_record.provider_transaction_id]["status"] = "CONFIRMED"
    reconciled = client.post(
        f"/cabinet/landing/purchase/{next_result['purchase_token']}/reconcile"
    )
    assert reconciled.status_code == 200
    assert reconciled.json()["status"] == "delivered"
    assert len(panel.create_calls) == 2


def test_callback_before_provider_attach_is_reconciled_without_downgrade() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = CallbackBeforeAttachRepository()
    provider = FakeProvider()
    panel = FakePanel()
    service = without_event_delivery(CheckoutService(settings, repository, provider, panel))

    async def exercise() -> None:
        async def callback_before_attach(
            purchase_id: str,
            transaction_id: str,
        ) -> None:
            record = repository.records[purchase_id]
            provider.transactions[transaction_id]["status"] = "CONFIRMED"
            result = await service.process_callback(
                {
                    "id": transaction_id,
                    "status": "CONFIRMED",
                    "payload": record.correlation_payload,
                }
            )
            assert result.status_code == 200

        repository.before_attach = callback_before_attach
        await service.create_purchase(
            CheckoutRequest(
                tariff_id=1,
                period_days=30,
                checkout_token=checkout_token(settings),
                payment_method="platega_2",
                is_gift=False,
                extra_devices=0,
            )
        )

    asyncio.run(exercise())
    record = next(iter(repository.records.values()))
    assert record.status == "DELIVERED"
    assert record.provider_transaction_id == "provider-1"
    assert record.fulfillment_count == 1
    assert len(panel.create_calls) == 1


def test_unverified_pre_attach_callback_cannot_poison_transaction_binding() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel()
    service = without_event_delivery(CheckoutService(settings, repository, provider, panel))
    record = CheckoutRecord(
        purchase_id="88888888-8888-4888-8888-888888888888",
        payment_id="99999999-9999-4999-8999-999999999999",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="email",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="CREATING",
        correlation_payload="res-connect:88888888-8888-4888-8888-888888888888",
    )

    async def exercise() -> None:
        await repository.create_checkout(record)
        provider.fail_get = True
        unverified = await service.process_callback(
            {
                "id": "unverified-transaction",
                "status": "CHARGEBACKED",
                "payload": record.correlation_payload,
            }
        )
        assert unverified.status_code == 503
        assert repository.records[record.purchase_id].provider_transaction_id is None
        assert repository.records[record.purchase_id].status == "CREATING"

        provider.fail_get = False
        provider.transactions["provider-real"] = {
            "id": "provider-real",
            "status": "CONFIRMED",
            "payload": record.correlation_payload,
            "paymentDetails": {"amount": 239, "currency": "RUB"},
            "metadata": {"userId": record.stable_user_id},
        }
        verified = await service.process_callback(
            {
                "id": "provider-real",
                "status": "CONFIRMED",
                "payload": record.correlation_payload,
            }
        )
        assert verified.status_code == 200

    asyncio.run(exercise())
    final = repository.records[record.purchase_id]
    assert final.provider_transaction_id == "provider-real"
    assert final.status == "DELIVERED"
    assert final.fulfillment_count == 1


def test_chargeback_is_terminal_idempotent_and_revokes_current_entitlement(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    result = purchase(client)
    confirmed = callback_payload(repository, provider, "CONFIRMED")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=confirmed
    ).status_code == 200

    chargeback = callback_payload(repository, provider, "CHARGEBACKED")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=chargeback
    ).status_code == 200
    first_chargeback_at = next(iter(repository.records.values())).chargeback_at
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=chargeback
    ).status_code == 200

    late_confirmation = callback_payload(repository, provider, "CONFIRMED")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=late_confirmation
    ).status_code == 200
    record = next(iter(repository.records.values()))
    assert record.status == "CHARGEBACKED"
    assert record.chargeback_at == first_chargeback_at
    assert record.fulfillment_count == 1
    assert len(panel.create_calls) == 1
    assert len(panel.revoke_calls) >= 1
    public = client.get(f"/cabinet/landing/purchase/{result['purchase_token']}")
    assert public.json()["status"] == "failed"
    assert public.json()["subscription_url"] is None


def test_authenticated_chargeback_quarantines_when_provider_read_is_unavailable(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    result = purchase(client)
    provider.fail_get = True
    chargeback = callback_payload(repository, provider, "CHARGEBACKED")

    response = client.post(
        "/platega-webhook", headers=auth_headers(settings), json=chargeback
    )

    assert response.status_code == 200
    record = next(iter(repository.records.values()))
    assert record.status == "CHARGEBACKED"
    assert record.fulfillment_count == 0
    assert panel.create_calls == []
    public = client.get(f"/cabinet/landing/purchase/{result['purchase_token']}")
    assert public.json()["status"] == "failed"


def test_platega_transport_failure_is_normalized_for_fail_closed_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailingClient:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> None:
            del args

        async def get(self, url: str, **kwargs: Any):
            del kwargs
            raise httpx.RequestError("timeout", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
    provider = PlategaClient(RuntimeSettings.from_mapping(runtime_env()))

    async def exercise() -> None:
        with pytest.raises(ProviderError, match="unavailable"):
            await provider.get_transaction("provider-1")

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status_code", "body", "expected_error"),
    [
        (400, {"message": "invalid request"}, ProviderCreateRejected),
        (500, {"message": "edge failure"}, ProviderCreateOutcomeUnknown),
        (200, {"status": "PENDING"}, ProviderCreateOutcomeUnknown),
    ],
)
def test_platega_create_distinguishes_rejection_from_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    body: dict[str, Any],
    expected_error: type[ProviderError],
) -> None:
    class ResponseClient:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any) -> None:
            del args

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            return httpx.Response(
                status_code,
                json=body,
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", ResponseClient)
    provider = PlategaClient(RuntimeSettings.from_mapping(runtime_env()))

    async def exercise() -> None:
        with pytest.raises(expected_error):
            await provider.create_payment(
                amount_kopeks=4_900,
                payment_method=2,
                correlation_payload=(
                    "res-connect:99999999-9999-4999-8999-999999999999"
                ),
                stable_user_id="rc_" + "s" * 43,
                return_url="https://vpn.example.com/payment/success",
                failed_url="https://vpn.example.com/payment/failed",
            )

    asyncio.run(exercise())


def test_provider_error_detail_does_not_log_echoed_request_data() -> None:
    response = httpx.Response(
        400,
        json={
            "code": "VALIDATION_ERROR",
            "message": "payment method is unavailable",
            "payload": "res-connect:private-correlation",
            "secret": "must-not-be-logged",
        },
    )

    detail = _safe_provider_error_detail(response)

    assert "VALIDATION_ERROR" in detail
    assert "payment method is unavailable" in detail
    assert "private-correlation" not in detail
    assert "must-not-be-logged" not in detail


def test_out_of_order_pending_cannot_downgrade_delivered_checkout(runtime) -> None:
    client, repository, provider, panel, settings = runtime
    purchase(client)
    confirmed = callback_payload(repository, provider, "CONFIRMED")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=confirmed
    ).status_code == 200

    pending = callback_payload(repository, provider, "PENDING")
    assert client.post(
        "/platega-webhook", headers=auth_headers(settings), json=pending
    ).status_code == 200

    record = next(iter(repository.records.values()))
    assert record.status == "DELIVERED"
    assert record.fulfillment_count == 1
    assert len(panel.create_calls) == 1


def test_commercial_policy_failure_never_records_fulfillment() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(blocked=True)
    client = TestClient(without_event_delivery(create_app(settings, repository, provider, panel)))
    purchase(client)
    payload = callback_payload(repository, provider, "CONFIRMED")

    response = client.post("/platega-webhook", headers=auth_headers(settings), json=payload)

    assert response.status_code == 409
    record = next(iter(repository.records.values()))
    assert record.status == "FULFILLMENT_BLOCKED"
    assert record.fulfillment_count == 0
    assert record.panel_uuid is None


def test_transient_or_ambiguous_panel_failure_stays_retryable() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    repository = FakeRepository()
    provider = FakeProvider()
    panel = FakePanel(unavailable=True)
    client = TestClient(without_event_delivery(create_app(settings, repository, provider, panel)))
    purchase(client)
    payload = callback_payload(repository, provider, "CONFIRMED")

    first = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )
    assert first.status_code == 503
    record = next(iter(repository.records.values()))
    assert record.status == "PENDING"
    assert record.fulfillment_count == 0

    panel.unavailable = False
    second = client.post(
        "/platega-webhook",
        headers=auth_headers(settings),
        json=payload,
    )
    assert second.status_code == 200
    record = next(iter(repository.records.values()))
    assert record.status == "DELIVERED"
    assert record.fulfillment_count == 1


class ExistingOldUserClient(RemnawaveCreateOnlyClient):
    def __init__(self, settings: RuntimeSettings) -> None:
        super().__init__(settings)
        self.post_calls = 0

    async def _get_json(self, path: str, *, allow_not_found: bool = False):
        del allow_not_found
        if path == "/api/internal-squads":
            return {
                "response": {
                    "internalSquads": [
                        {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                        {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    ]
                }
            }
        return {
            "response": {
                "uuid": "44444444-4444-4444-8444-444444444444",
                "username": path.rsplit("/", 1)[-1],
                "description": "not-owned-by-checkout",
                "tag": "legacy",
                "activeInternalSquads": [
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/legacy",
            }
        }

    async def _post_new_user(self, body: dict[str, Any]):
        del body
        self.post_calls += 1
        raise AssertionError("old-users collision must fail before POST")


def test_actual_create_only_sink_rejects_existing_old_users_before_write() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    client = ExistingOldUserClient(settings)
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="email",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="PENDING",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
    )

    async def exercise() -> None:
        with pytest.raises(CommercialPolicyError, match="protected old-users"):
            await client.create_new_commercial_user(checkout)

    asyncio.run(exercise())
    assert client.post_calls == 0


def test_create_only_sink_rejects_changed_old_users_uuid_before_write() -> None:
    settings = RuntimeSettings.from_mapping(runtime_env())
    client = ExistingOldUserClient(settings)
    original_get = client._get_json

    async def changed_inventory(path: str, *, allow_not_found: bool = False):
        if path == "/api/internal-squads":
            return {
                "response": {
                    "internalSquads": [
                        {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                        {
                            "uuid": "77777777-7777-4777-8777-777777777777",
                            "name": "old-users",
                        },
                    ]
                }
            }
        return await original_get(path, allow_not_found=allow_not_found)

    client._get_json = changed_inventory  # type: ignore[method-assign]
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="email",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="PENDING",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
    )

    async def exercise() -> None:
        with pytest.raises(CommercialPolicyError, match="protection marker"):
            await client.create_new_commercial_user(checkout)

    asyncio.run(exercise())
    assert client.post_calls == 0


def test_create_conflict_reconciles_only_the_exact_owned_user() -> None:
    class ConflictThenOwnedClient(RemnawaveCreateOnlyClient):
        def __init__(self, settings: RuntimeSettings) -> None:
            super().__init__(settings)
            self.created_body: dict[str, Any] | None = None

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {
                    "response": {
                        "internalSquads": [
                            {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                            {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                        ]
                    }
                }
            if self.created_body is None:
                return None
            return {
                "response": {
                    **self.created_body,
                    "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "activeInternalSquads": [
                        {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
                    ],
                    "subscriptionUrl": "https://admin.vpn.example.com/sub/owned",
                }
            }

        async def _post_new_user(self, body: dict[str, Any]):
            self.created_body = dict(body)
            raise CommercialCreateConflict("duplicate")

    settings = RuntimeSettings.from_mapping(runtime_env())
    client = ConflictThenOwnedClient(settings)
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="email",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="PENDING",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
    )

    created = asyncio.run(client.create_new_commercial_user(checkout))
    assert created.adopted_after_ambiguous_create is True
    assert created.uuid == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def test_checkout_owned_telegram_user_is_renewed_once_without_a_duplicate() -> None:
    class RenewalClient(RemnawaveCreateOnlyClient):
        def __init__(self, settings: RuntimeSettings) -> None:
            super().__init__(settings)
            self.renewals: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "username": "rc_previous_purchase",
                "description": "res-connect-checkout:" + "b" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "ACTIVE",
                "expireAt": "2030-01-01T00:00:00+00:00",
                "hwidDeviceLimit": 5,
                "activeInternalSquads": [{"uuid": COMMERCIAL_SQUAD, "name": "commercial"}],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/owned",
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                ]}}
            if path == "/api/users/by-telegram-id/123456789":
                return {"response": [dict(self.remote)]}
            if path == "/api/users/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa":
                return {"response": dict(self.remote)}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.renewals.append(dict(body))
            self.remote.update(body)
            return {"response": dict(self.remote)}

        async def _post_new_user(self, body: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError(f"renewal must not create a duplicate: {body}")

    settings = RuntimeSettings.from_mapping(runtime_env())
    client = RenewalClient(settings)
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=1,
        amount_kopeks=28_800,
        status="PENDING",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
    )

    first = asyncio.run(client.create_new_commercial_user(checkout))
    second = asyncio.run(client.create_new_commercial_user(checkout))

    assert first.uuid == second.uuid == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert len(client.renewals) == 1
    renewal = client.renewals[0]
    assert renewal["username"] == "rc_previous_purchase"
    assert "uuid" not in renewal
    assert "id" not in renewal
    assert renewal["hwidDeviceLimit"] == 5
    assert renewal["status"] == "ACTIVE"
    assert renewal["description"] == client._ownership_marker(checkout)
    assert "extendDays" not in renewal
    assert datetime.fromisoformat(renewal["expireAt"]) == datetime(2030, 1, 31, tzinfo=UTC)


def test_owned_trial_conversion_updates_by_verified_username_only() -> None:
    class TrialConversionClient(RemnawaveCreateOnlyClient):
        def __init__(self, settings: RuntimeSettings) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote = {
                "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "username": "rt_existing_trial",
                "description": "res-connect-trial:" + "b" * 64,
                "tag": "RES_CONNECT",
                "telegramId": 123456789,
                "status": "ACTIVE",
                "expireAt": "2030-01-01T00:00:00+00:00",
                "hwidDeviceLimit": 2,
                "activeInternalSquads": [
                    {"uuid": TRIAL_SQUAD, "name": "trial"}
                ],
                "subscriptionUrl": "https://admin.vpn.example.com/sub/trial",
            }

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            if path == "/api/internal-squads":
                return {"response": {"internalSquads": [
                    {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                    {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    {"uuid": TRIAL_SQUAD, "name": "trial"},
                ]}}
            if path == "/api/users/by-telegram-id/123456789":
                return {"response": [dict(self.remote)]}
            if path == "/api/users/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa":
                return {"response": dict(self.remote)}
            raise AssertionError(path)

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            self.remote.update(body)
            return {"response": dict(self.remote)}

        async def _post_new_user(self, body: dict[str, Any]) -> dict[str, Any]:
            raise AssertionError(f"trial conversion must not create a duplicate: {body}")

    environment = runtime_env()
    environment["REMNAWAVE_TRIAL_SQUAD_UUID"] = TRIAL_SQUAD
    client = TrialConversionClient(RuntimeSettings.from_mapping(environment))
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="PENDING",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
    )

    first = asyncio.run(client.create_new_commercial_user(checkout))
    replay = asyncio.run(client.create_new_commercial_user(checkout))

    assert first.uuid == replay.uuid == client.remote["uuid"]
    assert len(client.patches) == 1
    patch = client.patches[0]
    assert patch["username"] == "rt_existing_trial"
    assert "uuid" not in patch
    assert "id" not in patch
    assert patch["hwidDeviceLimit"] == 2
    assert patch["activeInternalSquads"] == [COMMERCIAL_SQUAD]


def test_commercial_chargeback_updates_by_fresh_verified_username_only() -> None:
    class ChargebackClient(RemnawaveCreateOnlyClient):
        def __init__(self, settings: RuntimeSettings) -> None:
            super().__init__(settings)
            self.patches: list[dict[str, Any]] = []
            self.remote: dict[str, Any] = {}

        async def _get_json(self, path: str, *, allow_not_found: bool = False):
            del allow_not_found
            assert path == "/api/users/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            return {"response": dict(self.remote)}

        async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
            self.patches.append(dict(body))
            self.remote.update(body)
            return {"response": dict(self.remote)}

    client = ChargebackClient(RuntimeSettings.from_mapping(runtime_env()))
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=30,
        extra_devices=0,
        amount_kopeks=23_900,
        status="DELIVERED",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
        panel_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        subscription_url="https://admin.vpn.example.com/sub/owned",
    )
    client.remote = {
        "uuid": checkout.panel_uuid,
        "username": "rc_paid_subscription",
        "description": client._ownership_marker(checkout),
        "tag": "RES_CONNECT",
        "telegramId": checkout.telegram_id,
    }

    asyncio.run(client.revoke_commercial_user(checkout))

    assert client.patches == [
        {
            "username": "rc_paid_subscription",
            "status": "DISABLED",
            "description": client._ownership_marker(checkout),
        }
    ]
    assert "uuid" not in client.patches[0]
    assert "id" not in client.patches[0]


class DeviceAddonOwnedUserClient(RemnawaveCreateOnlyClient):
    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        remote_overrides: dict[str, Any] | None = None,
        no_matches: bool = False,
        multiple_matches: bool = False,
    ) -> None:
        super().__init__(settings)
        self.no_matches = no_matches
        self.multiple_matches = multiple_matches
        self.patches: list[dict[str, Any]] = []
        self.remote: dict[str, Any] = {
            "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "username": "rc_previous_purchase",
            "description": "res-connect-checkout:" + "b" * 64,
            "tag": "RES_CONNECT",
            "telegramId": 123456789,
            "status": "ACTIVE",
            "expireAt": "2030-01-01T00:00:00+00:00",
            "hwidDeviceLimit": 5,
            "activeInternalSquads": [
                {"uuid": COMMERCIAL_SQUAD, "name": "commercial"}
            ],
            "subscriptionUrl": "https://admin.vpn.example.com/sub/owned",
        }
        if remote_overrides:
            self.remote.update(remote_overrides)

    async def _get_json(self, path: str, *, allow_not_found: bool = False):
        del allow_not_found
        if path == "/api/internal-squads":
            return {
                "response": {
                    "internalSquads": [
                        {"uuid": COMMERCIAL_SQUAD, "name": "commercial"},
                        {"uuid": PROTECTED_SQUAD, "name": "old-users"},
                    ]
                }
            }
        if path == "/api/users/by-telegram-id/123456789":
            matches = [] if self.no_matches else [dict(self.remote)]
            if self.multiple_matches:
                matches.append(
                    {
                        **self.remote,
                        "uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    }
                )
            return {"response": matches}
        if path == "/api/users/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa":
            return {"response": dict(self.remote)}
        raise AssertionError(path)

    async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
        self.patches.append(dict(body))
        self.remote.update(body)
        return {"response": dict(self.remote)}


def test_device_addon_applies_one_absolute_remnawave_limit_idempotently() -> None:
    client = DeviceAddonOwnedUserClient(RuntimeSettings.from_mapping(runtime_env()))
    base_expiry = datetime(2030, 1, 1, tzinfo=UTC)
    base_effective_at = base_expiry - timedelta(days=30)
    checkout = CheckoutRecord(
        purchase_id="55555555-5555-4555-8555-555555555555",
        payment_id="66666666-6666-4666-8666-666666666666",
        token_hash="h" * 43,
        stable_user_id="rc_" + "s" * 43,
        contact_type="telegram",
        contact_hash="c" * 43,
        telegram_id=123456789,
        period_days=0,
        extra_devices=1,
        amount_kopeks=4_900,
        status="CONFIRMED",
        correlation_payload="res-connect:55555555-5555-4555-8555-555555555555",
        purchase_kind="DEVICE_ADDON",
        entitlement_effective_at=datetime.now(UTC),
        entitlement_rows=(
            (
                "44444444-4444-4444-8444-444444444444",
                "SUBSCRIPTION",
                30,
                3,
                base_effective_at,
            ),
        ),
    )
    expiry, limit, status_value, marker = client.entitlement_target(
        checkout,
        include_current=True,
    )
    prepared = replace(
        checkout,
        entitlement_target_expiry=expiry,
        entitlement_target_device_limit=limit,
        entitlement_target_status=status_value,
        entitlement_target_marker=marker,
        entitlement_generation_state="APPLYING",
        entitlement_generation_action="CONFIRM",
    )

    first = asyncio.run(client.apply_entitlement_target(prepared))
    replay = asyncio.run(client.apply_entitlement_target(prepared))

    assert first is not None and replay is not None
    assert first.uuid == replay.uuid == client.remote["uuid"]
    assert limit == 6
    assert client.remote["hwidDeviceLimit"] == 6
    assert client.remote["expireAt"] == base_expiry.isoformat()
    assert len(client.patches) == 2
    assert {patch["hwidDeviceLimit"] for patch in client.patches} == {6}
    assert {patch["description"] for patch in client.patches} == {marker}


@pytest.mark.parametrize(
    ("remote_overrides", "no_matches", "multiple_matches", "additional_devices"),
    [
        ({}, True, False, 1),
        ({}, False, True, 1),
        ({"status": "DISABLED"}, False, False, 1),
        ({"expireAt": "2020-01-01T00:00:00+00:00"}, False, False, 1),
        ({"activeInternalSquads": []}, False, False, 1),
        ({"tag": "legacy"}, False, False, 1),
        ({"username": ""}, False, False, 1),
        ({"username": 123}, False, False, 1),
        ({"description": "not-owned-by-checkout"}, False, False, 1),
        ({"hwidDeviceLimit": 9}, False, False, 2),
    ],
)
def test_device_addon_requires_one_active_owned_commercial_subscription(
    remote_overrides: dict[str, Any],
    no_matches: bool,
    multiple_matches: bool,
    additional_devices: int,
) -> None:
    client = DeviceAddonOwnedUserClient(
        RuntimeSettings.from_mapping(runtime_env()),
        remote_overrides=remote_overrides,
        no_matches=no_matches,
        multiple_matches=multiple_matches,
    )

    async def exercise() -> None:
        with pytest.raises(CommercialPolicyError):
            await client.ensure_device_limit_upgrade_eligible(
                123456789,
                additional_devices,
            )

    asyncio.run(exercise())
    assert client.patches == []


def test_runtime_import_graph_has_no_upstream_bot_admin_or_background_startup() -> None:
    source_path = PROJECT_ROOT / "scripts" / "bedolaga_cabinet_runtime.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert not any(name == "main" or name.startswith("app.") for name in imports)
    assert "BackgroundTasks" not in source
    assert "create_task(" not in source
    assert "start_polling" not in source
    assert "include_router" not in source
    public_methods = set(RemnawaveCreateOnlyClient.__dict__)
    assert not {"update_user", "delete_user", "disable_user", "revoke_user"} & public_methods


def test_checkout_schema_enforces_one_payment_and_one_fulfillment() -> None:
    schema = (
        PROJECT_ROOT / "infra" / "bedolaga" / "cabinet-checkout-schema.sql"
    ).read_text(encoding="utf-8")
    assert "token_hash text NOT NULL UNIQUE" in schema
    assert "purchase_id uuid NOT NULL UNIQUE" in schema
    assert "correlation_payload text NOT NULL UNIQUE" in schema
    assert "provider_transaction_id text NULL UNIQUE" in schema
    assert "res_connect_device_addon_inflight_uidx" in schema
    assert "purchase_kind = 'DEVICE_ADDON'" in schema
    assert "fulfillment_count BETWEEN 0 AND 1" in schema
    assert "ON DELETE RESTRICT" in schema
    assert "ON DELETE CASCADE" not in schema
    trial_upgrade = schema.index("-- Upgrade the pre-activation schema in place.")
    drop_expiry_not_null = schema.index(
        "ALTER COLUMN expires_at DROP NOT NULL;",
        trial_upgrade,
    )
    clear_pending_expiry = schema.index("SET expires_at = NULL", trial_upgrade)
    assert drop_expiry_not_null < clear_pending_expiry


def test_checkout_schema_contract_marker_is_last_and_matches_runtime() -> None:
    schema = (
        PROJECT_ROOT / "infra" / "bedolaga" / "cabinet-checkout-schema.sql"
    ).read_text(encoding="utf-8")
    begin_sentinel = "-- BEGIN RES CONNECT CABINET CHECKOUT CONTRACT"
    end_sentinel = "-- END RES CONNECT CABINET CHECKOUT CONTRACT"
    contract = schema.split(begin_sentinel, 1)[1].split(end_sentinel, 1)[0].strip()

    assert hashlib.sha256(contract.encode("utf-8")).hexdigest() == (
        CHECKOUT_SCHEMA_CONTRACT_SHA256
    )
    marker_insert = schema.index("INSERT INTO res_connect_checkout_schema_contract")
    assert marker_insert > schema.index(end_sentinel)
    assert schema.index("COMMIT;", marker_insert) > marker_insert
    assert f"    {CHECKOUT_SCHEMA_VERSION}," in schema[marker_insert:]
    assert f"    '{CHECKOUT_SCHEMA_CONTRACT_SHA256}'," in schema[marker_insert:]


def test_trial_schema_contract_marker_is_last_and_matches_runtime() -> None:
    schema = (
        PROJECT_ROOT / "infra" / "bedolaga" / "trial-fulfillment-schema.sql"
    ).read_text(encoding="utf-8")
    begin_sentinel = "-- BEGIN RES CONNECT TRIAL FULFILLMENT CONTRACT"
    end_sentinel = "-- END RES CONNECT TRIAL FULFILLMENT CONTRACT"
    contract = schema.split(begin_sentinel, 1)[1].split(end_sentinel, 1)[0].strip()

    assert hashlib.sha256(contract.encode("utf-8")).hexdigest() == (
        TRIAL_SCHEMA_CONTRACT_SHA256
    )
    marker_insert = schema.index("INSERT INTO res_connect_trial_schema_contract")
    assert marker_insert > schema.index(end_sentinel)
    assert schema.index("COMMIT;", marker_insert) > marker_insert
    assert f"    {TRIAL_SCHEMA_VERSION}," in schema[marker_insert:]
    assert f"    '{TRIAL_SCHEMA_CONTRACT_SHA256}'," in schema[marker_insert:]
    assert "trial fulfillment ledger Telegram/source uniqueness is missing" in schema
    assert "GRANT SELECT, INSERT, UPDATE ON res_connect_trial_fulfillments" in schema
    assert "REVOKE ALL PRIVILEGES ON res_connect_checkout_purchases" in schema


def test_trial_compose_uses_only_pinned_images_and_no_host_runtime_mount() -> None:
    compose = (
        PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.trials.yml"
    ).read_text(encoding="utf-8")
    dockerfile = (
        PROJECT_ROOT / "infra" / "bedolaga" / "Dockerfile.trial-runtime"
    ).read_text(encoding="utf-8")

    assert "TRIAL_RUNTIME_IMAGE_ID" in compose
    assert "TRIAL_POSTGRES_IMAGE_ID" in compose
    assert compose.count("pull_policy: never") == 2
    assert "../../scripts/bedolaga_cabinet_runtime.py" not in compose
    assert "env_file:" not in compose
    assert "POSTGRES_USER: res_connect_trial_runtime" in compose
    assert "CABINET_RUNTIME_BASE_IMAGE_REF" in dockerfile
    assert "CABINET_RUNTIME_BASE_IMAGE_ID" not in dockerfile
    assert "COPY scripts/bedolaga_cabinet_runtime.py" in dockerfile

    attributes = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in attributes.splitlines()
    trial_schema_launcher = (
        PROJECT_ROOT / "infra" / "bedolaga" / "apply-trial-schema.sh"
    ).read_bytes()
    assert b"\r\n" not in trial_schema_launcher


class SchemaHealthResult:
    def __init__(self, value: bool) -> None:
        self.value = value

    def scalar_one(self) -> bool:
        return self.value


class SchemaHealthConnection:
    def __init__(self, value: bool | BaseException) -> None:
        self.value = value
        self.statement = ""
        self.parameters: dict[str, Any] | None = None

    async def __aenter__(self) -> "SchemaHealthConnection":
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    async def execute(self, statement: Any, parameters: dict[str, Any]) -> SchemaHealthResult:
        self.statement = str(statement)
        self.parameters = parameters
        if isinstance(self.value, BaseException):
            raise self.value
        return SchemaHealthResult(self.value)


class SchemaHealthEngine:
    def __init__(self, value: bool | BaseException) -> None:
        self.connection = SchemaHealthConnection(value)

    def connect(self) -> SchemaHealthConnection:
        return self.connection


@pytest.mark.parametrize(
    ("database_value", "expected"),
    [(True, True), (False, False), (RuntimeError("missing marker"), False)],
)
def test_postgres_healthcheck_requires_exact_schema_contract(
    database_value: bool | BaseException,
    expected: bool,
) -> None:
    engine = SchemaHealthEngine(database_value)
    repository = PostgresCheckoutRepository(engine)  # type: ignore[arg-type]

    assert asyncio.run(repository.healthcheck()) is expected
    assert "res_connect_checkout_schema_contract" in engine.connection.statement
    assert "to_regclass" not in engine.connection.statement
    assert engine.connection.parameters == {
        "schema_version": CHECKOUT_SCHEMA_VERSION,
        "contract_sha256": CHECKOUT_SCHEMA_CONTRACT_SHA256,
    }


def test_trial_postgres_healthcheck_requires_exact_trial_schema_contract() -> None:
    engine = SchemaHealthEngine(True)
    repository = PostgresCheckoutRepository(  # type: ignore[arg-type]
        engine,
        trial_schema_only=True,
    )

    assert asyncio.run(repository.healthcheck()) is True
    assert "res_connect_trial_schema_contract" in engine.connection.statement
    assert "res_connect_checkout_schema_contract" not in engine.connection.statement
    assert engine.connection.parameters == {
        "schema_version": TRIAL_SCHEMA_VERSION,
        "contract_sha256": TRIAL_SCHEMA_CONTRACT_SHA256,
    }


def test_runtime_startup_fails_closed_without_exact_schema_contract() -> None:
    class UnhealthyRepository(FakeRepository):
        async def healthcheck(self) -> bool:
            return False

    settings = RuntimeSettings.from_mapping(runtime_env())
    app = create_app(settings, UnhealthyRepository(), FakeProvider(), FakePanel())

    with pytest.raises(RuntimeError, match="schema contract is unavailable"):
        with TestClient(app):
            pass


def test_runtime_settings_fail_closed_on_telegram_or_unprotected_panel_config() -> None:
    unsafe_bot = runtime_env()
    unsafe_bot["BOT_TOKEN"] = "telegram-production-token"
    with pytest.raises(Exception, match="BOT_TOKEN"):
        RuntimeSettings.from_mapping(unsafe_bot)

    missing_squads = runtime_env()
    missing_squads["REMNAWAVE_COMMERCIAL_SQUAD_UUIDS"] = ""
    with pytest.raises(Exception, match="COMMERCIAL_SQUAD"):
        RuntimeSettings.from_mapping(missing_squads)

    overlapping_squads = runtime_env()
    overlapping_squads["REMNAWAVE_PROTECTED_SQUAD_UUID"] = COMMERCIAL_SQUAD
    with pytest.raises(Exception, match="protected old-users"):
        RuntimeSettings.from_mapping(overlapping_squads)

    invalid_device_addon_flag = runtime_env()
    invalid_device_addon_flag["DEVICE_ADDONS_ENABLED"] = "yes"
    with pytest.raises(ConfigurationError, match="DEVICE_ADDONS_ENABLED"):
        RuntimeSettings.from_mapping(invalid_device_addon_flag)


def test_entrypoint_rejects_process_env_override_after_file_gate(tmp_path: Path) -> None:
    file_values = runtime_env()
    env_file = tmp_path / ".env.cabinet"
    env_file.write_text(
        "\n".join(f"{key}={value}" for key, value in file_values.items()) + "\n",
        encoding="utf-8",
    )
    validate_process_environment(env_file, file_values)

    overridden = dict(file_values)
    overridden["PLATEGA_SECRET"] = "x" * 64
    with pytest.raises(ValueError, match="differs from the gated env file"):
        validate_process_environment(env_file, overridden)
