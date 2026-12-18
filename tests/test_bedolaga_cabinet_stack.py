from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

import pytest

from scripts.bedolaga_cabinet_preflight import (
    COMMERCIAL_POLICY_EVIDENCE_KEYS,
    EVIDENCE_KEYS,
    EXERCISE_SIDE_EFFECT_EVIDENCE_KEYS,
    PAYMENT_EXERCISE_EVIDENCE_KEYS,
    SEALED_RUNTIME_MANIFEST,
    build_runtime_policy_artifact,
    load_runtime_policy_files,
    verify_verified_runtime,
    write_verified_runtime,
)
from scripts.bedolaga_build_source_offer import build_source_offer
from scripts.bedolaga_cabinet_runtime import RuntimeSettings


ValidateCabinet = Callable[
    [dict[str, str], dict[str, object], bytes, datetime],
    list[str],
]

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 7, 22, 18, 0, 0, tzinfo=UTC)
TRANSACTION_FINGERPRINT = hashlib.sha256(
    b"platega-control-transaction-reference"
).hexdigest()
RUNTIME_POLICY_PATHS = (
    PROJECT_ROOT / "infra" / "bedolaga" / "Dockerfile.cabinet-gate",
    PROJECT_ROOT / "infra" / "bedolaga" / "Dockerfile.cabinet-source-offer",
    PROJECT_ROOT / "scripts" / "bedolaga_build_source_offer.py",
    PROJECT_ROOT / "scripts" / "bedolaga_cabinet_entrypoint.py",
    PROJECT_ROOT / "scripts" / "bedolaga_cabinet_preflight.py",
    PROJECT_ROOT / "scripts" / "bedolaga_cabinet_runtime.py",
    PROJECT_ROOT / "scripts" / "bedolaga_verify_source_lock.py",
    PROJECT_ROOT / "infra" / "bedolaga" / "cabinet-checkout-schema.sql",
    PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.cabinet.bootstrap.yml",
    PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.cabinet.yml",
    f"root-Caddyfile={PROJECT_ROOT / 'infra' / 'Caddyfile'}",
    f"root-docker-compose.yml={PROJECT_ROOT / 'docker-compose.yml'}",
    PROJECT_ROOT / "infra" / "bedolaga" / "source-lock.json",
)
RUNTIME_POLICY_BYTES = build_runtime_policy_artifact(RUNTIME_POLICY_PATHS)
RUNTIME_POLICY_SHA256 = hashlib.sha256(RUNTIME_POLICY_BYTES).hexdigest()
with tempfile.TemporaryDirectory(prefix="cabinet-source-offer-test-") as temporary:
    _source_offer_path = Path(temporary) / "source.tar.gz"
    build_source_offer(
        PROJECT_ROOT / "infra" / "bedolaga" / "vendor" / "bedolaga-cabinet",
        _source_offer_path,
    )
    _source_offer_bytes = _source_offer_path.read_bytes()
SOURCE_OFFER_SHA256 = hashlib.sha256(_source_offer_bytes).hexdigest()
SOURCE_OFFER_SIZE_BYTES = len(_source_offer_bytes)


@pytest.fixture(scope="module")
def cabinet_module():
    try:
        return importlib.import_module("scripts.bedolaga_cabinet_preflight")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_cabinet_preflight must implement the public gate",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc


@pytest.fixture(scope="module")
def validate_cabinet(cabinet_module) -> ValidateCabinet:
    validator = getattr(cabinet_module, "validate_cabinet_stack", None)
    if not callable(validator):
        pytest.fail(
            "scripts.bedolaga_cabinet_preflight.validate_cabinet_stack is required",
            pytrace=False,
        )
    return lambda values, evidence, evidence_bytes, now: validator(
        values,
        evidence,
        evidence_bytes,
        now,
        RUNTIME_POLICY_BYTES,
        SOURCE_OFFER_SHA256,
        SOURCE_OFFER_SIZE_BYTES,
    )


def safe_env() -> dict[str, str]:
    return {
        "CABINET_PUBLIC_ENABLED": "true",
        "CABINET_ORIGIN": "https://vpn.example.com",
        "CABINET_CHECKOUT_SLUG": "res-connect",
        "CABINET_SOURCE_OFFER_URL": (
            "https://vpn.example.com/source/bedolaga-cabinet-v1.62.0.tar.gz"
        ),
        "CABINET_ENABLED": "true",
        "CABINET_URL": "https://vpn.example.com",
        "CABINET_ALLOWED_ORIGINS": "https://vpn.example.com",
        "CABINET_EMAIL_AUTH_ENABLED": "false",
        "CABINET_EMAIL_VERIFICATION_ENABLED": "false",
        "CABINET_JWT_SECRET": "j" * 64,
        "WEB_API_ENABLED": "false",
        "WEB_API_HOST": "0.0.0.0",
        "WEB_API_PORT": "8080",
        "WEB_API_ALLOWED_ORIGINS": "https://vpn.example.com",
        "WEB_API_DOCS_ENABLED": "false",
        "PLATEGA_ENABLED": "true",
        "PLATEGA_MERCHANT_ID": "merchant-control-production",
        "PLATEGA_SECRET": "p" * 48,
        "PLATEGA_BASE_URL": "https://app.platega.io",
        "PLATEGA_API_VERSION": "v1",
        "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
        "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
        "PLATEGA_WEBHOOK_PATH": "/platega-webhook",
        "PLATEGA_ACTIVE_METHODS": "2,11,13",
        "PLATEGA_CURRENCY": "RUB",
        "PLATEGA_MIN_AMOUNT_KOPEKS": "100",
        "PLATEGA_MAX_AMOUNT_KOPEKS": "100000000",
        "BOT_TOKEN": "",
        "BOT_USERNAME": "example_vpn_bot",
        "ADMIN_IDS": "",
        "ADMIN_NOTIFICATIONS_ENABLED": "false",
        "BOT_RUN_MODE": "polling",
        "TELEGRAM_API_URL": "",
        "PROXY_URL": "",
        "NALOGO_PROXY_URL": "",
        "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
        "REMNAWAVE_API_KEY": "r" * 48,
        "REMNAWAVE_AUTH_TYPE": "api_key",
        "REMNAWAVE_PROTECTED_SQUAD_NAME": "old-users",
        "REMNAWAVE_PROTECTED_SQUAD_UUID": "22222222-2222-4222-8222-222222222222",
        "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS": "11111111-1111-4111-8111-111111111111",
        "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
        "REMNAWAVE_CREATE_OWNERSHIP_SECRET": "o" * 64,
        "REMNAWAVE_USER_DELETE_MODE": "disable",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "DATABASE_MODE": "postgresql",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "bedolaga_production",
        "POSTGRES_USER": "bedolaga_production",
        "POSTGRES_PASSWORD": "d" * 48,
        "CABINET_POSTGRES_VOLUME_NAME": (
            "res-connect-checkout-bootstrap_checkout_bootstrap_postgres"
        ),
        "CABINET_VERIFIED_RUNTIME_VOLUME_NAME": (
            "res-connect-bedolaga-cabinet-runtime-v2-20260722T180000Z-d1c6657"
        ),
        "CABINET_RUNTIME_IMAGE_ID": "sha256:" + "a" * 64,
        "REDIS_URL": "redis://redis:6379/0",
        "MULTI_TARIFF_ENABLED": "true",
        "RESET_DEVICES_ON_RENEWAL": "false",
        "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
        "WEBHOOK_NOTIFY_USER_ENABLED": "false",
        "USER_ACTION_LOG_ENABLED": "false",
        "MENU_LAYOUT_ENABLED": "false",
        "CHECKOUT_STABLE_USER_SECRET": "s" * 64,
        "CHECKOUT_TOKEN_HASH_SECRET": "t" * 64,
        "CHECKOUT_AUTH_SECRET": "a" * 64,
        "CHECKOUT_MAX_EXTRA_DEVICES": "8",
        "DEVICE_ADDONS_ENABLED": "false",
        "CHECKOUT_CONTROL_TELEGRAM_IDS": "",
        "RES_CONNECT_EVENT_URL": (
            "http://res-connect-api:8000/api/v1/internal/payment-events"
        ),
        "RES_CONNECT_EVENT_SECRET": "e" * 64,
        "TRIALS_ENABLED": "false",
        "REMNAWAVE_TRIAL_SQUAD_UUID": "",
        "CONTROL_PAYMENT_EVIDENCE_SHA256": "",
    }


def safe_evidence() -> dict[str, object]:
    return {
        "schema_version": 2,
        "provider": "platega",
        "status": "paid",
        "observed_at": (NOW - timedelta(hours=23, minutes=59)).isoformat().replace(
            "+00:00", "Z"
        ),
        "transaction_reference_hmac_sha256": TRANSACTION_FINGERPRINT,
        "amount_kopeks": 5900,
        "period_days": 3,
        "currency": "RUB",
        "checkout_slug": "res-connect",
        "cabinet_origin": "https://vpn.example.com",
        "return_url": "https://vpn.example.com/payment/success",
        "failed_url": "https://vpn.example.com/payment/failed",
        "webhook_status": "processed",
        "source_offer_status": "verified",
        "source_offer_sha256": SOURCE_OFFER_SHA256,
        "source_offer_size_bytes": SOURCE_OFFER_SIZE_BYTES,
        "source_offer_commit": "37713d07cffe02c65ae265afdb1091466247cbbf",
        "source_offer_license": "AGPL-3.0",
        "source_offer_notice_present": True,
        "runtime_image_id": "sha256:" + "a" * 64,
        "dns": {
            "hostname": "vpn.example.com",
            "status": "resolved",
            "a_records": ["192.0.2.10"],
        },
        "tariff_contract": {
            "landing_active": True,
            "tariff_count": 1,
            "period_prices_kopeks": {"3": 5900, "30": 23900, "90": 67900},
            "device_limit": 2,
            "extra_device_price_kopeks": 4900,
            "currency": "RUB",
            "payment_method": "platega",
        },
        "callback_idempotency": {
            "authenticated": True,
            "delivery_attempts": 2,
            "successful_responses": 2,
            "provider_payment_rows": 1,
            "guest_purchase_rows": 1,
            "fulfillment_count": 1,
        },
        "provider_contract": {
            "request_auth_headers_verified": ["X-MerchantId", "X-Secret"],
            "callback_auth_headers_verified": ["X-MerchantId", "X-Secret"],
            "callback_url": "https://vpn.example.com/platega-webhook",
            "trusted_tls_certificate": True,
            "metadata_user_id": "sent-stable-opaque",
            "chargeback_status": "handled",
        },
        "commercial_policy": {
            "status": "verified",
            "mode": "bounded-owned-entitlement-ledger",
            "protected_marker": "old-users",
            "protected_squad_uuid": "22222222-2222-4222-8222-222222222222",
            "artifact_sha256": RUNTIME_POLICY_SHA256,
            "allowed_remnawave_sinks": [
                "POST /api/users:create-owned-commercial",
                "POST /api/users:create-owned-trial-when-separately-enabled",
                "PATCH /api/users:renew-owned-entitlement",
                "PATCH /api/users:set-owned-device-limit",
                "PATCH /api/users:disable-owned-entitlement",
            ],
        },
        "payment_exercise": {
            "commitment_scheme": (
                "HMAC-SHA-256 with offline reviewer key and "
                "res-connect-cabinet-evidence-v2 domain prefix"
            ),
            "base_reference_hmac_sha256": TRANSACTION_FINGERPRINT,
            "renewal_reference_hmac_sha256": "2" * 64,
            "device_addon_reference_hmac_sha256": "3" * 64,
            "base_amount_kopeks": 5900,
            "renewal_amount_kopeks": 5900,
            "device_addon_amount_kopeks": 4900,
            "base_period_days": 3,
            "renewal_period_days": 3,
            "device_addon_count": 1,
            "base_confirmed": True,
            "base_replay_idempotent": True,
            "renewal_confirmed": True,
            "renewal_replay_idempotent": True,
            "device_addon_confirmed": True,
            "device_addon_replay_idempotent": True,
            "device_addon_chargeback_confirmed": True,
            "renewal_chargeback_confirmed": True,
            "base_chargeback_confirmed": True,
            "protected_user_unchanged": True,
            "protected_snapshot_before_sha256": "4" * 64,
            "protected_snapshot_after_sha256": "4" * 64,
            "protected_user_targeted_mutation_calls": 0,
            "final_applying_rows": 0,
            "final_chargeback_rows": 3,
        },
        "exercise_side_effects": {
            "telegram_api_calls": 0,
            "background_tasks_started": 0,
            "provider_payment_rows": 3,
            "guest_purchase_rows": 3,
            "remnawave_post_user_calls": 1,
            "remnawave_patch_user_calls": 5,
            "remnawave_delete_user_calls": 0,
        },
    }


def safe_inputs() -> tuple[dict[str, str], dict[str, object], bytes]:
    env = safe_env()
    evidence = safe_evidence()
    evidence_bytes = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    env["CONTROL_PAYMENT_EVIDENCE_SHA256"] = hashlib.sha256(
        evidence_bytes
    ).hexdigest()
    return env, evidence, evidence_bytes


def error_text(errors: list[str]) -> str:
    return "\n".join(errors).lower()


def test_valid_completed_control_payment_passes(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()

    assert validate_cabinet(env, evidence, evidence_bytes, NOW) == []


def test_control_payment_template_has_the_exact_v2_fail_closed_shape() -> None:
    template = json.loads(
        (PROJECT_ROOT / "infra" / "bedolaga" / "control-payment.example.json")
        .read_text(encoding="utf-8")
    )

    assert set(template) == EVIDENCE_KEYS
    assert set(template["commercial_policy"]) == COMMERCIAL_POLICY_EVIDENCE_KEYS
    assert set(template["payment_exercise"]) == PAYMENT_EXERCISE_EVIDENCE_KEYS
    assert set(template["exercise_side_effects"]) == (
        EXERCISE_SIDE_EFFECT_EVIDENCE_KEYS
    )
    assert template["schema_version"] == 2
    assert template["status"] == "not-run"


def test_gate_and_runtime_accept_the_same_exact_same_domain_contract(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()

    assert validate_cabinet(env, evidence, evidence_bytes, NOW) == []
    settings = RuntimeSettings.from_mapping(env)

    assert settings.cabinet_origin == "https://vpn.example.com"
    assert settings.commercial_tag == "RES_CONNECT"


def test_public_stack_is_disabled_without_paid_control_evidence(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()
    env["CABINET_PUBLIC_ENABLED"] = "false"
    evidence["status"] = "pending"

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert "public_enabled" in error_text(errors)
    assert "paid" in error_text(errors)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("CABINET_CHECKOUT_SLUG", "another-product"),
        ("CABINET_ORIGIN", "https://cabinet.vpn.example.com"),
        (
            "CABINET_SOURCE_OFFER_URL",
            "https://cabinet.vpn.example.com/source/bedolaga-cabinet-v1.62.0.tar.gz",
        ),
        ("PLATEGA_RETURN_URL", "https://attacker.example/payment/success"),
        ("PLATEGA_FAILED_URL", "http://vpn.example.com/payment/failed"),
        ("PLATEGA_WEBHOOK_PATH", "/api/platega-webhook"),
        ("CABINET_ALLOWED_ORIGINS", "*"),
        ("WEB_API_DOCS_ENABLED", "true"),
        ("CABINET_EMAIL_AUTH_ENABLED", "true"),
        ("REMNAWAVE_AUTO_SYNC_ENABLED", "true"),
        ("WEB_API_ENABLED", "true"),
        ("BOT_TOKEN", "987654321:must_not_be_present_in_cabinet_runtime"),
        ("MULTI_TARIFF_ENABLED", "false"),
        ("RESET_DEVICES_ON_RENEWAL", "true"),
        ("REMNAWAVE_COMMERCIAL_TAG", "res-connect"),
        ("CABINET_POSTGRES_VOLUME_NAME", "silent-new-checkout-volume"),
        ("CABINET_RUNTIME_IMAGE_ID", "res-connect-cabinet:latest"),
        (
            "CABINET_VERIFIED_RUNTIME_VOLUME_NAME",
            "res-connect-bedolaga-cabinet-runtime-v2",
        ),
    ],
)
def test_exact_public_contract_is_enforced(
    validate_cabinet: ValidateCabinet,
    key: str,
    value: str,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()
    env[key] = value

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert key.lower() in error_text(errors)


def test_placeholders_and_short_secrets_fail_without_disclosure(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()
    env["PLATEGA_SECRET"] = "replace-with-real-secret"
    env["CABINET_JWT_SECRET"] = "short"

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert "platega_secret" in error_text(errors)
    assert "cabinet_jwt_secret" in error_text(errors)
    assert env["PLATEGA_SECRET"] not in "\n".join(errors)


@pytest.mark.parametrize(
    ("key", "unsafe_value"),
    [
        ("CHECKOUT_AUTH_SECRET", "short-checkout-auth-secret"),
        ("RES_CONNECT_EVENT_SECRET", "replace-with-real-secret"),
    ],
)
def test_internal_auth_secrets_are_strong_and_never_disclosed(
    validate_cabinet: ValidateCabinet,
    key: str,
    unsafe_value: str,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()
    env[key] = unsafe_value

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert key.lower() in error_text(errors)
    assert unsafe_value not in "\n".join(errors)


def test_evidence_is_hash_bound_fresh_and_contains_no_raw_reference(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, evidence_bytes = safe_inputs()
    env["CONTROL_PAYMENT_EVIDENCE_SHA256"] = "0" * 64
    evidence["observed_at"] = (NOW - timedelta(days=1, seconds=1)).isoformat()
    evidence["transaction_reference_hmac_sha256"] = "raw-provider-reference"

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert "fingerprint" in error_text(errors)
    assert "24 hours" in error_text(errors)
    assert "transaction_reference_hmac_sha256" in error_text(errors)


def test_runtime_policy_bundle_is_complete_and_order_independent() -> None:
    assert build_runtime_policy_artifact(RUNTIME_POLICY_PATHS) == (
        build_runtime_policy_artifact(tuple(reversed(RUNTIME_POLICY_PATHS)))
    )
    with pytest.raises(ValueError, match="incomplete"):
        build_runtime_policy_artifact(RUNTIME_POLICY_PATHS[:-1])


def test_gate_seals_the_exact_verified_bytes_and_rejects_extra_startup_hooks(
    tmp_path: Path,
) -> None:
    contents = load_runtime_policy_files(RUNTIME_POLICY_PATHS)
    sealed = tmp_path / "verified"
    sealed.mkdir()

    _, _, evidence_bytes = safe_inputs()
    environment_bytes = b"CABINET_ENVIRONMENT=test-v1\n"
    write_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)
    verify_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)
    assert {path.name for path in sealed.iterdir()} == (
        set(contents) | {SEALED_RUNTIME_MANIFEST}
    )

    sealed.chmod(0o700)
    with pytest.raises(ValueError, match="empty for activation"):
        write_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)

    (sealed / "sitecustomize.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected file set"):
        verify_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)


def test_fresh_activation_seal_allows_exact_restart_days_later_but_not_changes(
    tmp_path: Path,
    cabinet_module,
) -> None:
    contents = load_runtime_policy_files(RUNTIME_POLICY_PATHS)
    sealed = tmp_path / "verified"
    sealed.mkdir()
    env, evidence, evidence_bytes = safe_inputs()
    environment_bytes = b"CABINET_ENVIRONMENT=test-v1\n"

    assert cabinet_module.validate_cabinet_stack(
        env,
        evidence,
        evidence_bytes,
        NOW,
        RUNTIME_POLICY_BYTES,
        SOURCE_OFFER_SHA256,
        SOURCE_OFFER_SIZE_BYTES,
    ) == []
    write_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)
    verify_verified_runtime(sealed, contents, evidence_bytes, environment_bytes)

    assert "24 hours" in error_text(
        cabinet_module.validate_cabinet_stack(
            env,
            evidence,
            evidence_bytes,
            NOW + timedelta(days=7),
            RUNTIME_POLICY_BYTES,
            SOURCE_OFFER_SHA256,
            SOURCE_OFFER_SIZE_BYTES,
        )
    )
    assert cabinet_module.validate_cabinet_stack(
        env,
        evidence,
        evidence_bytes,
        NOW + timedelta(days=7),
        RUNTIME_POLICY_BYTES,
        SOURCE_OFFER_SHA256,
        SOURCE_OFFER_SIZE_BYTES,
        allow_expired_evidence=True,
    ) == []

    changed_contents = dict(contents)
    changed_contents["bedolaga_cabinet_runtime.py"] += b"\n# changed\n"
    with pytest.raises(OSError, match="differs from gated bytes"):
        verify_verified_runtime(
            sealed,
            changed_contents,
            evidence_bytes,
            environment_bytes,
        )
    changed_evidence = evidence_bytes + b"\n"
    with pytest.raises(OSError, match="activation seal differs"):
        verify_verified_runtime(
            sealed,
            contents,
            changed_evidence,
            environment_bytes,
        )
    with pytest.raises(OSError, match="activation seal differs"):
        verify_verified_runtime(
            sealed,
            contents,
            evidence_bytes,
            environment_bytes + b"PLATEGA_MERCHANT_ID=changed\n",
        )


@pytest.mark.parametrize(
    ("section", "key", "value", "expected_error"),
    [
        ("dns", "a_records", [], "approved cabinet host"),
        ("dns", "hostname", "cabinet.vpn.example.com", "dns hostname"),
        ("tariff_contract", "device_limit", 1, "device contract"),
        ("callback_idempotency", "fulfillment_count", 2, "fulfillment_count"),
        ("provider_contract", "metadata_user_id", "not-sent", "platega auth"),
        ("provider_contract", "chargeback_status", "ignored", "platega auth"),
        (
            "provider_contract",
            "callback_url",
            "https://cabinet.vpn.example.com/platega-webhook",
            "platega auth",
        ),
        ("commercial_policy", "protected_marker", "legacy", "protected_marker"),
        (
            "commercial_policy",
            "artifact_sha256",
            "b" * 64,
            "does not match the runtime",
        ),
        ("payment_exercise", "renewal_confirmed", False, "must be true"),
        (
            "payment_exercise",
            "device_addon_replay_idempotent",
            False,
            "must be true",
        ),
        (
            "payment_exercise",
            "device_addon_chargeback_confirmed",
            False,
            "must be true",
        ),
        (
            "payment_exercise",
            "base_chargeback_confirmed",
            False,
            "must be true",
        ),
        (
            "payment_exercise",
            "protected_user_unchanged",
            False,
            "must be true",
        ),
        ("exercise_side_effects", "remnawave_patch_user_calls", 4, "bounded"),
        ("exercise_side_effects", "telegram_api_calls", 1, "bounded"),
    ],
)
def test_activation_evidence_closes_each_external_and_legacy_gate(
    validate_cabinet: ValidateCabinet,
    section: str,
    key: str,
    value: object,
    expected_error: str,
) -> None:
    env, evidence, _ = safe_inputs()
    nested = evidence[section]
    assert isinstance(nested, dict)
    nested[key] = value
    evidence_bytes = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    env["CONTROL_PAYMENT_EVIDENCE_SHA256"] = hashlib.sha256(evidence_bytes).hexdigest()

    errors = validate_cabinet(env, evidence, evidence_bytes, NOW)

    assert expected_error in error_text(errors)


def test_activation_evidence_rejects_missing_exercise_and_wrong_source_bytes(
    validate_cabinet: ValidateCabinet,
) -> None:
    env, evidence, _ = safe_inputs()
    exercise = evidence["payment_exercise"]
    assert isinstance(exercise, dict)
    del exercise["renewal_replay_idempotent"]
    evidence["source_offer_sha256"] = "f" * 64
    evidence_bytes = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    env["CONTROL_PAYMENT_EVIDENCE_SHA256"] = hashlib.sha256(evidence_bytes).hexdigest()

    errors = error_text(validate_cabinet(env, evidence, evidence_bytes, NOW))

    assert "payment_exercise is missing: renewal_replay_idempotent" in errors
    assert "deterministic locked-source build" in errors


def test_legacy_runtime_blocker_never_launches_upstream(cabinet_module, capsys) -> None:
    blocker = getattr(cabinet_module, "blocked_runtime_main", None)
    assert callable(blocker)

    assert blocker([]) == 78
    output = capsys.readouterr().out.lower()
    assert "legacy upstream" in output
    assert "entrypoint" in output


def test_runtime_blocker_is_bound_to_the_reviewed_upstream_call_chain() -> None:
    vendor = (
        PROJECT_ROOT
        / "infra"
        / "bedolaga"
        / "vendor"
        / "remnawave-bedolaga-telegram-bot"
    )

    main_source = (vendor / "main.py").read_text(encoding="utf-8")
    assert "bot, dp = await setup_bot()" in main_source
    assert "create_unified_app(" in main_source
    assert "dp.start_polling(bot" in main_source
    assert "monitoring_service.start_monitoring()" in main_source

    cabinet_router = (vendor / "app" / "cabinet" / "routes" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert "from .admin_remnawave import router as admin_remnawave_router" in cabinet_router
    assert "router.include_router(admin_remnawave_router)" in cabinet_router

    guest_purchase = (
        vendor / "app" / "services" / "guest_purchase_service.py"
    ).read_text(encoding="utf-8")
    assert "select(User).where(User.email == contact_value)" in guest_purchase
    assert "subscription_service.create_remnawave_user(db, subscription)" in guest_purchase

    subscription_service = (
        vendor / "app" / "services" / "subscription_service.py"
    ).read_text(encoding="utf-8")
    assert "api.get_user_by_telegram_id(user.telegram_id)" in subscription_service
    assert "api.get_user_by_email(user.email)" in subscription_service
    assert "api.update_user(uuid=remnawave_user.uuid" in subscription_service
    assert "old-users" not in subscription_service


def test_upstream_platega_contract_gaps_are_not_used_by_narrow_runtime() -> None:
    vendor = (
        PROJECT_ROOT
        / "infra"
        / "bedolaga"
        / "vendor"
        / "remnawave-bedolaga-telegram-bot"
    )
    client_source = (vendor / "app" / "services" / "platega_service.py").read_text(
        encoding="utf-8"
    )
    payment_source = (
        vendor / "app" / "services" / "payment" / "platega.py"
    ).read_text(encoding="utf-8")
    webhook_source = (
        vendor / "app" / "webserver" / "payments.py"
    ).read_text(encoding="utf-8")

    assert "'X-MerchantId': self.merchant_id or ''" in client_source
    assert "'X-Secret': self.secret or ''" in client_source
    assert "'metadata'" not in client_source
    assert "_FAILED_STATUSES = {'FAILED', 'CANCELED', 'EXPIRED'}" in payment_source
    assert "CHARGEBACKED" not in payment_source
    assert "try_fulfill_guest_purchase(" in payment_source
    assert "request.headers.get('X-MerchantId'" in webhook_source
    assert "request.headers.get('X-Secret'" in webhook_source


def test_source_offer_archive_contains_source_and_license(tmp_path: Path) -> None:
    try:
        module = importlib.import_module("scripts.bedolaga_build_source_offer")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_build_source_offer must build the AGPL source offer",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc

    source = tmp_path / "cabinet"
    source.mkdir()
    (source / "LICENSE").write_text("AGPL test license\n", encoding="utf-8")
    (source / "package.json").write_text('{"name":"cabinet"}\n', encoding="utf-8")
    (source / ".env.example").write_text("PUBLIC_CONFIG=template\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("secret remote metadata", encoding="utf-8")
    (source / ".env").write_text("SECRET=must-not-ship\n", encoding="utf-8")
    (source / ".env.production").write_text(
        "SECRET=must-not-ship-either\n", encoding="utf-8"
    )
    output = tmp_path / "offer-one.tar.gz"
    second_output = tmp_path / "different-name.tar.gz"

    module.build_source_offer(source, output)
    module.build_source_offer(source, second_output)

    assert output.read_bytes() == second_output.read_bytes()

    with tarfile.open(output, "r:gz") as archive:
        names = set(archive.getnames())
        assert "bedolaga-cabinet/LICENSE" in names
        assert "bedolaga-cabinet/package.json" in names
        assert "bedolaga-cabinet/.env.example" in names
        assert "bedolaga-cabinet/SOURCE-OFFER.txt" in names
        assert not any("/.git/" in name for name in names)
        assert "bedolaga-cabinet/.env" not in names
        assert "bedolaga-cabinet/.env.production" not in names
        for member in archive.getmembers():
            assert not member.pax_headers
            assert member.uid == member.gid == 0
            assert member.mtime == 0
            assert member.mode in {0o644, 0o755}

    root_dockerignore = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "!infra/bedolaga/vendor/bedolaga-cabinet/.env.example" in root_dockerignore


def test_caddy_exposes_only_same_domain_narrow_checkout_and_source_offer() -> None:
    reference = (
        PROJECT_ROOT / "infra" / "bedolaga" / "Caddyfile.cabinet.example"
    ).read_text(encoding="utf-8")
    active = (PROJECT_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")

    for caddy in (reference, active):
        assert "vpn.example.com {" in caddy
        assert "/source/bedolaga-cabinet-v1.62.0.tar.gz" in caddy
        assert "reverse_proxy bedolaga-cabinet-source:8080" in caddy
        assert "reverse_proxy bedolaga-cabinet-api:8080" in caddy
        assert "reverse_proxy bedolaga-api:8080" not in caddy
        assert "reverse_proxy bedolaga-cabinet:80" not in caddy
        assert "uri strip_prefix /api" not in caddy

    assert "@checkoutApi path /cabinet/landing/res-connect " in active
    assert "/cabinet/landing/res-connect/device-addons/purchase" not in active
    assert "handle /api/*" in active
    assert "reverse_proxy api:8000" in active


def test_bootstrap_checkout_has_graceful_stop_and_health_gate() -> None:
    compose = (
        PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.cabinet.bootstrap.yml"
    ).read_text(encoding="utf-8")

    assert "stop_grace_period: 60s" in compose
    assert "http://127.0.0.1:8080/health" in compose


def test_compose_is_profile_disabled_and_has_no_public_ports() -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker Compose CLI is not installed")

    env = dict(**__import__("os").environ)
    env["BEDOLAGA_CABINET_ENV_FILE"] = ".env.cabinet.example"
    env["BEDOLAGA_CABINET_EVIDENCE_FILE"] = "control-payment.example.json"
    try:
        result = subprocess.run(
            [
                docker,
                "compose",
                "--env-file",
                "infra/bedolaga/.env.cabinet.example",
                "-f",
                "infra/bedolaga/docker-compose.cabinet.yml",
                "--profile",
                "reviewed-cabinet",
                "config",
                "--format",
                "json",
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        pytest.skip(f"Docker Compose CLI cannot be invoked in this environment: {exc}")
    assert result.returncode == 0, result.stderr

    config = json.loads(result.stdout)
    services = config["services"]
    for service in services.values():
        assert "reviewed-cabinet" in service.get("profiles", [])
        assert not service.get("ports")

    assert services["bedolaga-api"]["entrypoint"] == [
        "python",
        "/verified/bedolaga_cabinet_entrypoint.py",
    ]
    api_command = services["bedolaga-api"]["command"]
    policy_paths = {
        api_command[index + 1]
        for index, value in enumerate(api_command[:-1])
        if value == "--runtime-policy"
    }
    assert policy_paths == {
        "/verified/bedolaga_cabinet_entrypoint.py",
        "/verified/bedolaga_cabinet_preflight.py",
        "/verified/bedolaga_cabinet_runtime.py",
        "/verified/bedolaga_verify_source_lock.py",
        "/verified/bedolaga_build_source_offer.py",
        "/verified/cabinet-checkout-schema.sql",
        "/verified/docker-compose.cabinet.bootstrap.yml",
        "/verified/docker-compose.cabinet.yml",
        "/verified/Dockerfile.cabinet-gate",
        "/verified/Dockerfile.cabinet-source-offer",
        "/verified/root-Caddyfile",
        "/verified/root-docker-compose.yml",
        "/verified/source-lock.json",
    }
    gate_command = services["gate"]["command"]
    gate_policy_paths = {
        gate_command[index + 1]
        for index, value in enumerate(gate_command[:-1])
        if value == "--runtime-policy"
    }
    assert gate_policy_paths == {
        "/candidate/bedolaga_cabinet_entrypoint.py",
        "/candidate/bedolaga_cabinet_preflight.py",
        "/candidate/bedolaga_cabinet_runtime.py",
        "/candidate/bedolaga_verify_source_lock.py",
        "/candidate/bedolaga_build_source_offer.py",
        "/candidate/cabinet-checkout-schema.sql",
        "/candidate/docker-compose.cabinet.bootstrap.yml",
        "/candidate/docker-compose.cabinet.yml",
        "/candidate/Dockerfile.cabinet-gate",
        "/candidate/Dockerfile.cabinet-source-offer",
        "/candidate/root-Caddyfile",
        "/candidate/root-docker-compose.yml",
        "/candidate/source-lock.json",
    }
    assert not any(
        mount.get("target", "").startswith(("/candidate", "/gate-bin"))
        for mount in services["gate"]["volumes"]
    )
    api_mounts = services["bedolaga-api"]["volumes"]
    assert any(
        mount.get("type") == "volume"
        and mount.get("target") == "/verified"
        and mount.get("read_only") is True
        for mount in api_mounts
    )
    assert not any(
        mount.get("target", "").startswith(("/stack", "/policy"))
        for mount in api_mounts
    )
    assert services["cabinet-schema"]["command"][-1].endswith(
        "/verified/cabinet-checkout-schema.sql"
    )
    assert "redis" not in services
    assert "--activate-or-verify-sealed-runtime" in gate_command
    assert services["gate"]["restart"] == "no"
    assert services["cabinet-schema"]["restart"] == "no"
    assert services["postgres"]["restart"] == "unless-stopped"
    assert services["bedolaga-api"]["restart"] == "unless-stopped"
    assert "bedolaga-cabinet" not in services
    assert config["networks"]["backend"]["internal"] is True
    assert "edge" not in config["networks"]
    assert "bedolaga-cabinet-source" not in services
    assert "source-offer" not in config["networks"]
    checkout_volume = config["volumes"]["cabinet_postgres"]
    assert checkout_volume["external"] is True
    assert checkout_volume["name"] == (
        "res-connect-checkout-bootstrap_checkout_bootstrap_postgres"
    )
    runtime_volume = config["volumes"]["cabinet_verified_runtime"]
    assert runtime_volume["external"] is True
    assert runtime_volume["name"] == (
        "res-connect-bedolaga-cabinet-runtime-v2-20260822T000000Z-d1c6657"
    )
    assert services["bedolaga-api"]["image"] == "sha256:" + "0" * 64
    assert services["bedolaga-api"]["pull_policy"] == "never"

    root_result = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            ".env.production.example",
            "-f",
            "docker-compose.yml",
            "config",
            "--format",
            "json",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert root_result.returncode == 0, root_result.stderr
    root_config = json.loads(root_result.stdout)
    assert (
        root_config["networks"]["source-offer"]["name"]
        == "res-connect-source-offer"
    )
    assert root_config["networks"]["source-offer"]["internal"] is True
    assert "source-offer" in root_config["services"]["caddy"]["networks"]
    source_service = root_config["services"]["bedolaga-cabinet-source"]
    assert "source-offer" in source_service["networks"]
    assert not source_service.get("ports")
    assert source_service["expose"] == ["8080"]
    assert source_service["user"] == "65534:65534"
    assert source_service["read_only"] is True
    assert source_service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in source_service["security_opt"]
    assert "127.0.0.1:8080" in " ".join(
        source_service["healthcheck"]["test"]
    )
    assert "HEAD" in " ".join(source_service["healthcheck"]["test"])
    assert root_config["services"]["caddy"]["depends_on"][
        "bedolaga-cabinet-source"
    ]["condition"] == "service_healthy"
    assert all(
        "source-offer" not in service.get("networks", {})
        for name, service in root_config["services"].items()
        if name not in {"caddy", "bedolaga-cabinet-source"}
    )
