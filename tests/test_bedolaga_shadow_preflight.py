import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.bedolaga_shadow_preflight import validate_shadow_env


def safe_env() -> dict[str, str]:
    values = {
        "WEB_API_ALLOWED_ORIGINS": "https://shadow.res-connect.invalid",
        "INACTIVE_USER_DELETE_MONTHS": "1200",
        "REMNAWAVE_API_URL": "https://staging-panel.example",
        "BOT_TOKEN": "123456789:test_token_for_shadow_only_abcdefghijklmnopqrstuvwxyz",
        "POSTGRES_PASSWORD": "a-strong-shadow-password",
        "REMNAWAVE_API_KEY": "a-staging-scoped-key",
        "WEB_API_DEFAULT_TOKEN": "x" * 32,
    }
    values.update(
        {
            "BOT_RUN_MODE": "polling",
            "DATABASE_MODE": "postgresql",
            "REMNAWAVE_USER_DELETE_MODE": "disable",
            "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
            "REMNAWAVE_WEBHOOK_ENABLED": "false",
            "PLATEGA_ENABLED": "false",
            "SIMPLE_SUBSCRIPTION_ENABLED": "false",
            "TRAFFIC_TOPUP_ENABLED": "false",
            "SUPPORT_TOPUP_ENABLED": "false",
            "REFERRAL_PROGRAM_ENABLED": "false",
            "REFERRAL_PARTNER_SECTION_VISIBLE": "false",
            "AUTO_PURCHASE_AFTER_TOPUP_ENABLED": "false",
            "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
            "TRIAL_PAYMENT_ENABLED": "false",
            "CHANNEL_IS_REQUIRED_SUB": "false",
            "ENABLE_NOTIFICATIONS": "false",
            "MAINTENANCE_MODE": "true",
            "WEB_API_ENABLED": "true",
            "WEB_API_DOCS_ENABLED": "false",
            "CABINET_ENABLED": "false",
            "CABINET_EMAIL_AUTH_ENABLED": "false",
            "CABINET_EMAIL_VERIFICATION_ENABLED": "false",
        }
    )
    return values


def safe_guard(values: dict[str, str]) -> dict[str, str]:
    token = values["BOT_TOKEN"]
    return {
        "SHADOW_BOT_TELEGRAM_ID": token.split(":", 1)[0],
        "SHADOW_BOT_TOKEN_SHA256": hashlib.sha256(token.encode()).hexdigest(),
        "FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256": hashlib.sha256(
            b"987654321:production_token_not_used_by_shadow_abcdefghijklmnopqrstuvwxyz"
        ).hexdigest(),
        "SHADOW_BOT_IDENTITY_CONFIRMATION": "I_CONFIRM_DEDICATED_TEST_BOT_123456789",
    }


def test_safe_shadow_env_passes() -> None:
    values = safe_env()
    assert validate_shadow_env(values, safe_guard(values)) == []


def test_production_panel_and_mutating_flags_fail() -> None:
    values = safe_env()
    values["REMNAWAVE_API_URL"] = "https://admin.vpn.example.com"
    values["REMNAWAVE_AUTO_SYNC_ENABLED"] = "true"

    errors = validate_shadow_env(values, safe_guard(values))

    assert any("production Remnawave" in error for error in errors)
    assert any("REMNAWAVE_AUTO_SYNC_ENABLED" in error for error in errors)


def test_wildcard_origin_and_placeholders_fail() -> None:
    values = safe_env()
    values["WEB_API_ALLOWED_ORIGINS"] = "*"
    values["BOT_TOKEN"] = "replace-with-token"

    errors = validate_shadow_env(values, safe_guard(values))

    assert any("non-wildcard" in error for error in errors)
    assert any("BOT_TOKEN" in error for error in errors)


def test_production_bot_token_is_rejected_without_disclosing_it() -> None:
    values = safe_env()
    guard = safe_guard(values)
    guard["FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256"] = hashlib.sha256(
        values["BOT_TOKEN"].encode()
    ).hexdigest()

    errors = validate_shadow_env(values, guard)

    assert any("forbidden production bot fingerprint" in error for error in errors)
    assert values["BOT_TOKEN"] not in "\n".join(errors)
    assert guard["FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256"] not in "\n".join(errors)


def test_wrong_test_bot_fingerprint_and_id_are_rejected() -> None:
    values = safe_env()
    guard = safe_guard(values)
    guard["SHADOW_BOT_TELEGRAM_ID"] = "111111111"
    guard["SHADOW_BOT_TOKEN_SHA256"] = "0" * 64

    errors = validate_shadow_env(values, guard)

    assert any("numeric bot ID does not match" in error for error in errors)
    assert any("does not match SHADOW_BOT_TOKEN_SHA256" in error for error in errors)
    assert any("explicitly confirm" in error for error in errors)


def test_missing_identity_guard_is_rejected() -> None:
    errors = validate_shadow_env(safe_env(), {})

    assert any("SHADOW_BOT_TELEGRAM_ID" in error for error in errors)
    assert any("SHADOW_BOT_TOKEN_SHA256" in error for error in errors)
    assert any("FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256" in error for error in errors)
    assert any("SHADOW_BOT_IDENTITY_CONFIRMATION" in error for error in errors)


def test_shadow_compose_requires_preflight_before_persistent_services() -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker Compose CLI is not installed")

    repository = Path(__file__).resolve().parents[1]
    try:
        result = subprocess.run(
            [
                docker,
                "compose",
                "-f",
                "infra/bedolaga/docker-compose.shadow.yml",
                "config",
                "--no-interpolate",
                "--format",
                "json",
            ],
            cwd=repository,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        pytest.skip(f"Docker Compose CLI cannot be invoked in this environment: {exc}")
    assert result.returncode == 0, result.stderr

    services = json.loads(result.stdout)["services"]
    preflight = services["preflight"]
    assert preflight["network_mode"] == "none"
    assert preflight["read_only"] is True
    assert "env_file" not in preflight

    for service_name in ("postgres", "redis", "bot"):
        assert (
            services[service_name]["depends_on"]["preflight"]["condition"]
            == "service_completed_successfully"
        )

    mounts = {mount["target"]: mount for mount in preflight["volumes"]}
    assert mounts["/config/.env.shadow"]["read_only"] is True
    assert mounts["/guard/.env.shadow.guard"]["read_only"] is True
    assert mounts["/config/.env.shadow"]["bind"]["create_host_path"] is False
    assert mounts["/guard/.env.shadow.guard"]["bind"]["create_host_path"] is False
