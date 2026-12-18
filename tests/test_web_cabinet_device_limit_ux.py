from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_device_limit_cta_only_appears_after_a_finite_limit_is_reached() -> None:
    dashboard = read("apps/web/components/cabinet-dashboard.tsx")

    assert "return value <= 0 ? null : Math.floor(value);" in dashboard
    assert "const limitReached = deviceLimit !== null && devices.length >= deviceLimit;" in dashboard
    assert '{limitReached ? (' in dashboard
    assert 'canBuyDeviceAddons ? <Link href="/buy/res-connect?product=device">' in dashboard
    assert "Лимит устройств достигнут" in dashboard
    assert "Добавить за 49 ₽" in dashboard
    assert ') : (\n        <div className="cabinetDeviceLinks">' in dashboard
    assert 'href={subscription.subscription_url}' in dashboard
    assert 'href="/help#connection"' in dashboard
    assert "Подключить новое устройство" in dashboard


def test_unlimited_device_limit_and_expired_paid_subscription_are_not_misclassified() -> None:
    dashboard = read("apps/web/components/cabinet-dashboard.tsx")

    assert 'limit === null ? "∞" : limit' in dashboard
    assert 'if (limit === null) return "без ограничения подключений";' in dashboard
    assert "const paidSubscriptionActive = isPaidSubscriptionActive(subscription);" in dashboard
    assert 'subscription.access_type !== "PAID"' in dashboard
    assert '(subscription.status || "").trim().toUpperCase() !== "ACTIVE"' in dashboard
    assert "if (!subscription.expires_at) return true;" in dashboard


def test_device_addon_cta_requires_checkout_owned_live_subscription() -> None:
    dashboard = read("apps/web/components/cabinet-dashboard.tsx")

    assert "&& session.checkoutAuthorized" in dashboard
    assert "&& Boolean(session.checkoutToken)" in dashboard
    assert '&& subscription.source === "remnawave"' in dashboard
    assert "&& hasFutureSubscriptionExpiry(subscription)" in dashboard
    assert "if (!subscription.expires_at) return false;" in dashboard
    assert "return Number.isFinite(expiresAt) && expiresAt > Date.now();" in dashboard
    assert "&& trial?.can_claim" in dashboard
    assert "&& isPaidSubscriptionActive(subscription)" in dashboard
