from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts.bedolaga_cabinet_runtime import CommercialPolicyError
from scripts.bedolaga_native_payment_overlay import (
    CONTROL_AMOUNT_KOPEKS,
    CONTROL_METHOD,
    CONTROL_STATE_KEY,
    ControlPaymentBlocked,
    ControlPaymentConfigurationError,
    ControlPaymentRetryable,
    NativeControlOverlay,
    ProviderCreateResult,
    PurchaseContext,
    TERMINAL_BLOCKED,
    TERMINAL_CHARGEBACK,
    TERMINAL_DELIVERED,
    _panel_settings,
    validate_cart,
    validate_payment_canary_config,
    validate_purchase_context,
)


PROTECTED_UUID = "11111111-1111-4111-8111-111111111111"
COMMERCIAL_UUID = "22222222-2222-4222-8222-222222222222"
NOW = datetime(2026, 7, 22, 18, 0, tzinfo=UTC)


def async_test(function):
    def run_test(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))

    return run_test


def config_values() -> dict[str, str]:
    return {
        "PAYMENT_CANARY_MODE": "platega-direct-3d",
        "PLATEGA_ENABLED": "true",
        "PLATEGA_ACTIVE_METHODS": "2",
        "PLATEGA_CURRENCY": "RUB",
        "PLATEGA_BASE_URL": "https://app.platega.io",
        "PLATEGA_API_VERSION": "v1",
        "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
        "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
        "PLATEGA_MIN_AMOUNT_KOPEKS": "5900",
        "PLATEGA_MAX_AMOUNT_KOPEKS": "5900",
        "AUTO_PURCHASE_AFTER_TOPUP_ENABLED": "false",
        "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
        "REMNAWAVE_CANARY_MODE": "create-only",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "PAYMENT_CANARY_TARIFF_ID": "1",
        "PAYMENT_CANARY_PERIOD_DAYS": "3",
        "CANARY_TELEGRAM_IDS": "123456789",
        "REMNAWAVE_PROTECTED_SQUAD_UUID": PROTECTED_UUID,
        "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS": COMMERCIAL_UUID,
        "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
        "REMNAWAVE_API_KEY": "r" * 48,
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET": "o" * 64,
        "PLATEGA_MERCHANT_ID": "merchant-control",
        "PLATEGA_SECRET": "p" * 48,
    }


def guard_values(values: dict[str, str]) -> dict[str, str]:
    guard = dict(values)
    for key in (
        "PLATEGA_MERCHANT_ID",
        "PLATEGA_SECRET",
        "REMNAWAVE_API_KEY",
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET",
    ):
        guard.pop(key, None)
        guard[f"{key}_SHA256"] = hashlib.sha256(values[key].encode()).hexdigest()
    return guard


def test_panel_settings_builds_runtime_settings_with_empty_control_allowlist() -> None:
    config = validate_payment_canary_config(config_values())

    settings = _panel_settings(config)

    assert settings.control_telegram_ids == ()
    assert settings.remnawave_base_url == "https://admin.vpn.example.com"


def purchase_context(**overrides: object) -> PurchaseContext:
    values: dict[str, object] = {
        "user_id": 7,
        "telegram_id": 123456789,
        "user_status": "active",
        "balance_kopeks": 0,
        "remnawave_uuid": None,
        "existing_subscription_count": 0,
        "restriction_subscription": False,
        "tariff_id": 1,
        "tariff_active": True,
        "tariff_period_price": 5900,
        "tariff_device_limit": 2,
        "tariff_traffic_limit_gb": 0,
        "tariff_squads": (COMMERCIAL_UUID,),
    }
    values.update(overrides)
    return PurchaseContext(**values)  # type: ignore[arg-type]


def saved_cart(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "cart_mode": "tariff_purchase",
        "tariff_id": 1,
        "period_days": 3,
        "total_price": 5900,
        "user_id": 7,
        "saved_cart": True,
        "missing_amount": 5900,
        "return_to_cart": True,
        "description": "control",
        "traffic_limit_gb": 0,
        "device_limit": 2,
        "allowed_squads": [COMMERCIAL_UUID],
        "discount_percent": 0,
        "subscription_id": None,
    }
    values.update(overrides)
    return values


def test_config_is_exact_and_guard_bound() -> None:
    values = config_values()
    guard = guard_values(values)
    config = validate_payment_canary_config(values, guard)
    assert config.telegram_id == 123456789
    assert config.commercial_squad_uuids == (COMMERCIAL_UUID,)

    unsafe = dict(values)
    unsafe["AUTO_PURCHASE_AFTER_TOPUP_ENABLED"] = "true"
    with pytest.raises(ControlPaymentConfigurationError, match="AUTO_PURCHASE"):
        validate_payment_canary_config(unsafe)

    guard["PLATEGA_MERCHANT_ID_SHA256"] = "0" * 64
    with pytest.raises(ControlPaymentConfigurationError, match="signed guard"):
        validate_payment_canary_config(values, guard)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"existing_subscription_count": 1}, "existing local"),
        ({"remnawave_uuid": "old"}, "existing local"),
        ({"telegram_id": 99}, "approved active canary"),
        ({"balance_kopeks": 1}, "zero-balance"),
        ({"tariff_period_price": 23900}, "tariff contract"),
        ({"tariff_squads": (PROTECTED_UUID,)}, "tariff contract"),
    ],
)
def test_context_blocks_existing_or_mismatched_identity(
    overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ControlPaymentBlocked, match=message):
        validate_purchase_context(purchase_context(**overrides), validate_payment_canary_config(config_values()))


@pytest.mark.parametrize(
    ("cart", "ttl", "message"),
    [
        (None, 60, "no fresh"),
        (saved_cart(), 0, "no fresh"),
        (saved_cart(total_price=23900), 60, "cart total"),
        (saved_cart(period_days=30), 60, "cart period"),
        (saved_cart(subscription_id=5), 60, "new-subscription"),
        (saved_cart(allowed_squads=[PROTECTED_UUID]), 60, "cart squads"),
        (saved_cart(attacker_field=True), 60, "unsupported fields"),
    ],
)
def test_cart_is_fail_closed(
    cart: dict[str, object] | None, ttl: int, message: str
) -> None:
    with pytest.raises(ControlPaymentBlocked, match=message):
        validate_cart(
            cart,
            ttl,
            purchase_context(),
            validate_payment_canary_config(config_values()),
        )


class FakeCartStore:
    def __init__(self, cart: dict[str, object] | None = None, ttl: int = 900) -> None:
        self.cart = cart if cart is not None else saved_cart()
        self.ttl = ttl
        self.deleted = False

    async def load(self, user_id: int):
        return self.cart, self.ttl

    async def delete(self, user_id: int) -> bool:
        self.deleted = True
        return True


class FakeStore:
    def __init__(self, context: PurchaseContext | None = None, events: list[str] | None = None) -> None:
        self.context = context or purchase_context()
        self.events = events
        self.payment = SimpleNamespace(
            id=41,
            user_id=7,
            amount_kopeks=5900,
            payment_method_code=2,
            currency="RUB",
            platega_transaction_id=None,
            correlation_id="abc123",
            payload="platega:abc123",
            metadata_json={},
            transaction_id=None,
            status="PENDING",
            is_paid=False,
        )
        self.rollbacks = 0
        self.deliveries = 0

    async def purchase_context(self, db, user_id: int, *, lock: bool):
        return self.context

    async def reserve_payment(self, db, *, user_id: int, description: str, envelope):
        if self.events is not None:
            self.events.append("reserve")
        self.payment.metadata_json = {
            "control_intent": dict(envelope),
            CONTROL_STATE_KEY: {"state": "CREATING"},
        }
        return self.payment

    async def attach_provider_response(self, db, payment, response, *, ambiguous: bool):
        if ambiguous:
            payment.status = "CREATE_UNKNOWN"
            payment.metadata_json[CONTROL_STATE_KEY] = {"state": "CREATE_UNKNOWN"}
            return payment
        payment.platega_transaction_id = response.transaction_id
        payment.status = response.status
        payment.metadata_json[CONTROL_STATE_KEY] = {"state": response.status}
        return payment

    async def find_and_lock_payment(self, db, transaction_id: str, payload_token: str):
        if transaction_id != self.payment.platega_transaction_id or payload_token != self.payment.payload:
            return None
        return self.payment

    async def commit_payment_state(
        self, db, payment, *, status: str, callback, control_state: str, paid: bool
    ) -> None:
        payment.status = status
        payment.is_paid = paid
        metadata = dict(payment.metadata_json)
        metadata[CONTROL_STATE_KEY] = {"state": control_state}
        payment.metadata_json = metadata

    async def deliver(self, db, payment, context, panel_user, callback) -> None:
        self.deliveries += 1
        payment.transaction_id = 99
        payment.status = "CONFIRMED"
        payment.is_paid = True
        metadata = dict(payment.metadata_json)
        metadata[CONTROL_STATE_KEY] = {
            "state": TERMINAL_DELIVERED,
            "balance_credited": False,
        }
        payment.metadata_json = metadata

    async def rollback(self, db) -> None:
        self.rollbacks += 1


class FakePanel:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    async def create_new_commercial_user(self, checkout):
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(
            uuid="33333333-3333-4333-8333-333333333333",
            subscription_url="https://sub.vpn.example.com/control",
        )


class FakeProvider:
    def __init__(self) -> None:
        self.status = "CONFIRMED"
        self.amount = 59

    async def get_transaction(self, transaction_id: str):
        return {
            "id": transaction_id,
            "status": self.status,
            "payload": "platega:abc123",
            "paymentDetails": {"amount": self.amount, "currency": "RUB"},
        }


class FakeCreator:
    def __init__(self, events: list[str] | None = None, *, fail: bool = False) -> None:
        self.calls = 0
        self.events = events
        self.fail = fail

    async def create(self, *, correlation_payload: str, description: str):
        self.calls += 1
        if self.events is not None:
            self.events.append("provider")
        if self.fail:
            raise ControlPaymentRetryable("unknown")
        return ProviderCreateResult(
            transaction_id="provider-1",
            redirect_url="https://pay.example/control",
            status="PENDING",
            expires_at=NOW + timedelta(minutes=15),
            raw={"id": "provider-1", "status": "PENDING"},
        )


async def prepared_overlay(
    *, clock=lambda: NOW, context: PurchaseContext | None = None, panel: FakePanel | None = None
):
    store = FakeStore(context)
    cart = FakeCartStore()
    panel = panel or FakePanel()
    creator = FakeCreator()
    overlay = NativeControlOverlay(
        validate_payment_canary_config(config_values()),
        store,
        cart,
        panel,  # type: ignore[arg-type]
        creator,
        clock=clock,
    )
    result = await overlay.create_payment(
        object(),
        user_id=7,
        amount_kopeks=CONTROL_AMOUNT_KOPEKS,
        payment_method_code=CONTROL_METHOD,
        description="control",
        language="ru",
    )
    assert result is not None
    return overlay, store, cart, panel, creator


@async_test
async def test_create_binds_cart_before_returning_payment_url() -> None:
    overlay, store, _, _, creator = await prepared_overlay()
    assert creator.calls == 1
    assert store.payment.metadata_json["control_intent"]["cart"]["amount_kopeks"] == 5900
    assert (
        await overlay.create_payment(
            object(),
            user_id=7,
            amount_kopeks=23900,
            payment_method_code=2,
        )
        is None
    )
    assert creator.calls == 1


@async_test
async def test_local_correlation_is_reserved_before_the_only_provider_post() -> None:
    events: list[str] = []
    store = FakeStore(events=events)
    creator = FakeCreator(events)
    overlay = NativeControlOverlay(
        validate_payment_canary_config(config_values()),
        store,
        FakeCartStore(),
        FakePanel(),  # type: ignore[arg-type]
        creator,
        clock=lambda: NOW,
    )
    result = await overlay.create_payment(
        object(),
        user_id=7,
        amount_kopeks=5900,
        payment_method_code=2,
        description="control",
    )
    assert result is not None
    assert events == ["reserve", "provider"]
    assert creator.calls == 1

    unknown_store = FakeStore()
    unknown_creator = FakeCreator(fail=True)
    unknown_overlay = NativeControlOverlay(
        validate_payment_canary_config(config_values()),
        unknown_store,
        FakeCartStore(),
        FakePanel(),  # type: ignore[arg-type]
        unknown_creator,
        clock=lambda: NOW,
    )
    assert (
        await unknown_overlay.create_payment(
            object(),
            user_id=7,
            amount_kopeks=5900,
            payment_method_code=2,
            description="control",
        )
        is None
    )
    assert unknown_creator.calls == 1
    assert unknown_store.payment.status == "CREATE_UNKNOWN"


@async_test
async def test_confirmed_callback_delivers_once_without_balance_credit() -> None:
    overlay, store, cart, panel, _ = await prepared_overlay()
    provider = FakeProvider()
    service = SimpleNamespace(platega_service=provider)
    callback = {"id": "provider-1", "status": "CONFIRMED", "payload": "platega:abc123"}

    assert await overlay.process_callback(service, object(), callback) is True
    assert store.deliveries == 1
    assert panel.calls == 1
    assert cart.deleted is True
    assert store.payment.metadata_json[CONTROL_STATE_KEY] == {
        "state": TERMINAL_DELIVERED,
        "balance_credited": False,
    }

    assert await overlay.process_callback(service, object(), callback) is True
    assert store.deliveries == 1
    assert panel.calls == 1


@async_test
async def test_provider_mismatch_never_fulfills() -> None:
    overlay, store, _, panel, _ = await prepared_overlay()
    provider = FakeProvider()
    provider.amount = 239
    callback = {"id": "provider-1", "status": "CONFIRMED", "payload": "platega:abc123"}
    assert await overlay.process_callback(SimpleNamespace(platega_service=provider), object(), callback) is False
    assert store.deliveries == 0
    assert panel.calls == 0
    assert store.rollbacks == 1


@async_test
async def test_stale_cart_or_protected_panel_identity_is_quarantined() -> None:
    later = NOW + timedelta(minutes=31)
    overlay, store, _, panel, _ = await prepared_overlay(clock=lambda: NOW)
    overlay.clock = lambda: later
    provider = FakeProvider()
    callback = {"id": "provider-1", "status": "CONFIRMED", "payload": "platega:abc123"}
    assert await overlay.process_callback(SimpleNamespace(platega_service=provider), object(), callback) is True
    assert store.payment.status == TERMINAL_BLOCKED
    assert store.deliveries == 0
    assert panel.calls == 0

    protected_panel = FakePanel(CommercialPolicyError("protected old-users identity"))
    overlay2, store2, _, _, _ = await prepared_overlay(panel=protected_panel)
    assert await overlay2.process_callback(SimpleNamespace(platega_service=provider), object(), callback) is True
    assert store2.payment.status == TERMINAL_BLOCKED
    assert store2.deliveries == 0


@async_test
async def test_chargeback_quarantines_and_late_confirmation_cannot_reopen() -> None:
    overlay, store, _, panel, _ = await prepared_overlay()
    provider = FakeProvider()
    provider.status = TERMINAL_CHARGEBACK
    chargeback = {"id": "provider-1", "status": TERMINAL_CHARGEBACK, "payload": "platega:abc123"}
    assert await overlay.process_callback(SimpleNamespace(platega_service=provider), object(), chargeback) is True
    assert store.payment.status == TERMINAL_CHARGEBACK
    assert store.deliveries == 0

    provider.status = "CONFIRMED"
    confirmed = {"id": "provider-1", "status": "CONFIRMED", "payload": "platega:abc123"}
    assert await overlay.process_callback(SimpleNamespace(platega_service=provider), object(), confirmed) is True
    assert store.payment.status == TERMINAL_CHARGEBACK
    assert store.deliveries == 0
    assert panel.calls == 0
