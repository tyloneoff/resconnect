from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def read(relative_path: str) -> str:
    return (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")


def test_device_addon_web_flag_is_fail_closed() -> None:
    public_config = read("apps/web/lib/public-config.ts")
    checkout = read("apps/web/components/res-connect-checkout.tsx")
    dashboard = read("apps/web/components/cabinet-dashboard.tsx")
    payment_success = read("apps/web/components/payment-success.tsx")

    assert 'process.env.NEXT_PUBLIC_DEVICE_ADDONS_ENABLED === "true"' in public_config
    assert 'DEVICE_ADDONS_ENABLED && product === "device"' in checkout
    assert 'const isDeviceAddon = DEVICE_ADDONS_ENABLED && purchaseMode === "device"' in checkout
    assert 'DEVICE_ADDONS_ENABLED\n                && session.user.segment' in dashboard
    assert "&& session.checkoutAuthorized" in dashboard
    assert "&& Boolean(session.checkoutToken)" in dashboard
    assert '&& subscription.source === "remnawave"' in dashboard
    assert 'DEVICE_ADDONS_ENABLED && state.kind === "failed"' in payment_success
    assert "&& hasFutureSubscriptionExpiry(subscription)" in dashboard


def test_device_addon_web_flag_defaults_to_false_in_build_configuration() -> None:
    dockerfile = read("apps/web/Dockerfile")
    compose = read("docker-compose.yml")

    assert dockerfile.count("ARG NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=false") == 2
    assert dockerfile.count("NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=${NEXT_PUBLIC_DEVICE_ADDONS_ENABLED}") == 2
    assert "NEXT_PUBLIC_DEVICE_ADDONS_ENABLED: ${NEXT_PUBLIC_DEVICE_ADDONS_ENABLED:-false}" in compose
    assert "NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=false" in read(".env.example")
    assert "NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=false" in read(".env.production.example")


def test_unknown_create_outcome_warns_against_retry_without_reflecting_detail() -> None:
    checkout = read("apps/web/components/res-connect-checkout.tsx")

    assert "PAYMENT_RECONCILIATION_DETAILS.has(detail)" in checkout
    assert "Статус платежа уточняется. Не создавайте повторную оплату." in checkout
    assert 'const detail = await checkoutResponseDetail(response, "");' in checkout
    assert "throw new DeviceAddonRequestError(detail" not in checkout
    assert "throw new PaymentReconciliationError(PAYMENT_RECONCILIATION_MESSAGE)" in checkout
    assert "У вас уже есть незавершённая оплата подписки." in checkout


def test_device_addon_success_copy_remains_true_if_subscription_expires_during_payment() -> None:
    payment_success = read("apps/web/components/payment-success.tsx")

    assert "Лимит устройств сохранён" in payment_success
    assert "Если подписка успела истечь, он станет доступен после продления." in payment_success
    assert "Дополнительные устройства уже доступны." not in payment_success
