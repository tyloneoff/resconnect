from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

import pytest


ValidateCanary = Callable[
    [
        dict[str, str],
        dict[str, str],
        dict[str, object],
        bytes,
        dict[str, object],
        bytes,
        datetime,
    ],
    list[str],
]

NOW = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)
CANARY_ID = "f2d47d94-78a8-4ff3-afb9-5f58e46a7774"
BOT_ID = "987654321"
BOT_TOKEN = f"{BOT_ID}:production_token_for_canary_control_abcdefghijk"
CANARY_TELEGRAM_IDS = "111111111,222222222"
PRODUCTION_REMNAWAVE_KEY = "production-remnawave-key-never-given-to-the-bot"
PROXY_TOKEN = "canary-get-only-proxy-token-abcdefghijkl"
PINNED_COMMIT = "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a"


@pytest.fixture(scope="module")
def validate_canary() -> ValidateCanary:
    try:
        module = importlib.import_module("scripts.bedolaga_canary_preflight")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_canary_preflight must implement the canary guard",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc
    validator = getattr(module, "validate_canary", None)
    if not callable(validator):
        pytest.fail("validate_canary is required", pytrace=False)
    return validator


def source_lock() -> tuple[dict[str, object], bytes]:
    lock: dict[str, object] = {
        "schema_version": 1,
        "sources": [
            {
                "name": "remnawave-bedolaga-telegram-bot",
                "directory": "vendor/remnawave-bedolaga-telegram-bot",
                "repository": "https://github.com/BEDOLAGA-DEV/remnawave-bedolaga-telegram-bot.git",
                "tag": "v3.65.1",
                "commit": PINNED_COMMIT,
                "license": "MIT License with Commons Clause License Condition v1.0",
            },
            {
                "name": "bedolaga-cabinet",
                "directory": "vendor/bedolaga-cabinet",
                "repository": "https://github.com/BEDOLAGA-DEV/bedolaga-cabinet.git",
                "tag": "v1.62.0",
                "commit": "37713d07cffe02c65ae265afdb1091466247cbbf",
                "license": "AGPL-3.0",
            },
        ],
    }
    raw = (json.dumps(lock, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return lock, raw


def safe_env(*, remnawave_mode: str = "disabled") -> dict[str, str]:
    values = {
        "BEDOLAGA_SOURCE_COMMIT": PINNED_COMMIT,
        "VCS_REF": PINNED_COMMIT,
        "BOT_TOKEN": BOT_TOKEN,
        "BOT_RUN_MODE": "polling",
        "CANARY_MODE": "true",
        "CANARY_TELEGRAM_IDS": CANARY_TELEGRAM_IDS,
        "ADMIN_IDS": "",
        "DATABASE_MODE": "postgresql",
        "DATABASE_URL": "",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "bedolaga_canary",
        "POSTGRES_USER": "bedolaga_canary",
        "POSTGRES_PASSWORD": "dedicated-canary-postgres-password",
        "REDIS_URL": "redis://redis:6379/0",
        "MAINTENANCE_MODE": "true",
        "MAINTENANCE_MONITORING_ENABLED": "false",
        "REMNAWAVE_CANARY_MODE": remnawave_mode,
        "REMNAWAVE_USER_DELETE_MODE": "disable",
        "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
        "REMNAWAVE_WEBHOOK_ENABLED": "false",
        "WEBHOOK_NOTIFY_USER_ENABLED": "false",
        "INACTIVE_USER_DELETE_MONTHS": "1200",
        "WEB_API_ENABLED": "false",
        "USER_ACTION_LOG_ENABLED": "false",
        "MENU_LAYOUT_ENABLED": "false",
        "CABINET_ENABLED": "false",
        "CABINET_EMAIL_AUTH_ENABLED": "false",
        "CABINET_EMAIL_VERIFICATION_ENABLED": "false",
        "SUPPORT_TICKET_SLA_ENABLED": "false",
        "TARIFF_SWITCH_UPGRADE_ENABLED": "false",
        "TARIFF_SWITCH_DOWNGRADE_ENABLED": "false",
        "DEVICES_SELECTION_ENABLED": "false",
        "SUBSCRIPTION_REVOKE_ENABLED": "false",
        "DAILY_SUBSCRIPTIONS_ENABLED": "false",
        "TELEGRAM_STARS_ENABLED": "false",
        "PLATEGA_ENABLED": "false",
        "TRIBUTE_ENABLED": "false",
        "YOOKASSA_ENABLED": "false",
        "YOOKASSA_SBP_ENABLED": "false",
        "YOOKASSA_RECURRENT_ENABLED": "false",
        "NALOGO_ENABLED": "false",
        "CRYPTOBOT_ENABLED": "false",
        "HELEKET_ENABLED": "false",
        "MULENPAY_ENABLED": "false",
        "PAL24_ENABLED": "false",
        "WATA_ENABLED": "false",
        "CLOUDPAYMENTS_ENABLED": "false",
        "FREEKASSA_ENABLED": "false",
        "KASSA_AI_ENABLED": "false",
        "RIOPAY_ENABLED": "false",
        "SEVERPAY_ENABLED": "false",
        "APPLE_IAP_ENABLED": "false",
        "PAYPEAR_ENABLED": "false",
        "ROLLYPAY_ENABLED": "false",
        "OVERPAY_ENABLED": "false",
        "AURAPAY_ENABLED": "false",
        "ANTILOPAY_ENABLED": "false",
        "JUPITER_ENABLED": "false",
        "DONUT_ENABLED": "false",
        "CISPAY_ENABLED": "false",
        "LAVA_ENABLED": "false",
        "ETOPLATEZHI_ENABLED": "false",
        "SIMPLE_SUBSCRIPTION_ENABLED": "false",
        "TRAFFIC_TOPUP_ENABLED": "false",
        "SUPPORT_TOPUP_ENABLED": "false",
        "REFERRAL_PROGRAM_ENABLED": "false",
        "REFERRAL_NOTIFICATIONS_ENABLED": "false",
        "AUTO_PURCHASE_AFTER_TOPUP_ENABLED": "false",
        "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
        "TRIAL_PAYMENT_ENABLED": "false",
        "TRIAL_DISABLED_FOR": "all",
        "TRIAL_DURATION_DAYS": "0",
        "TRIAL_TRAFFIC_LIMIT_GB": "0",
        "TRIAL_DEVICE_LIMIT": "0",
        "ENABLE_AUTOPAY": "false",
        "ENABLE_NOTIFICATIONS": "false",
        "ADMIN_NOTIFICATIONS_ENABLED": "false",
        "ADMIN_REPORTS_ENABLED": "false",
        "TRAFFIC_FAST_CHECK_ENABLED": "false",
        "TRAFFIC_DAILY_CHECK_ENABLED": "false",
        "BLACKLIST_CHECK_ENABLED": "false",
        "BACKUP_AUTO_ENABLED": "false",
        "BACKUP_SEND_ENABLED": "false",
        "VERSION_CHECK_ENABLED": "false",
        "CHANNEL_IS_REQUIRED_SUB": "false",
        "DISPOSABLE_EMAIL_CHECK_ENABLED": "false",
        "HAPP_CRYPTOLINK_API_FALLBACK_ENABLED": "false",
        "YANDEX_OFFLINE_CONV_ENABLED": "false",
        "S2S_POSTBACK_ENABLED": "false",
        "BAN_SYSTEM_ENABLED": "false",
        "TELEGRAM_API_URL": "",
        "PROXY_URL": "",
        "NALOGO_PROXY_URL": "",
    }
    if remnawave_mode == "disabled":
        values.update(
            {
                "REMNAWAVE_API_URL": "",
                "REMNAWAVE_API_KEY": "",
                "REMNAWAVE_AUTH_TYPE": "api_key",
            }
        )
    else:
        values.update(
            {
                "REMNAWAVE_API_URL": "http://remnawave-get-only:8080",
                "REMNAWAVE_API_KEY": PROXY_TOKEN,
                "REMNAWAVE_AUTH_TYPE": "api_key",
            }
        )
    return values


def safe_guard(lock_bytes: bytes) -> dict[str, str]:
    ids_hash = hashlib.sha256(CANARY_TELEGRAM_IDS.encode()).hexdigest()
    token_hash = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()
    return {
        "CANARY_ID": CANARY_ID,
        "CANARY_BOT_TELEGRAM_ID": BOT_ID,
        "CANARY_BOT_TOKEN_SHA256": token_hash,
        "PRODUCTION_BOT_TOKEN_SHA256": token_hash,
        "CANARY_TELEGRAM_IDS_SHA256": ids_hash,
        "CANARY_SOURCE_LOCK_SHA256": hashlib.sha256(lock_bytes).hexdigest(),
        "CANARY_CONFIRMATION": (
            f"I_CONFIRM_BEDOLAGA_CANARY_{CANARY_ID}_{BOT_ID}_{ids_hash}"
        ),
        "CANARY_EVIDENCE_SHA256": "0" * 64,
    }


def safe_evidence(*, remnawave_mode: str = "disabled") -> dict[str, object]:
    _, lock_bytes = source_lock()
    return {
        "schema_version": 1,
        "canary_id": CANARY_ID,
        "bot_telegram_id": BOT_ID,
        "bot_token_sha256": hashlib.sha256(BOT_TOKEN.encode()).hexdigest(),
        "source_lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "canary_telegram_ids": [111111111, 222222222],
        "remnawave_mode": remnawave_mode,
        "observed_at": NOW.isoformat(),
        "checks": [
            {"name": "legacy_site_bot_stopped", "status": "passed"},
            {"name": "telegram_webhook_absent", "status": "passed"},
            {"name": "telegram_pending_updates_empty", "status": "passed"},
            {"name": "all_other_consumers_distinct", "status": "passed"},
            {"name": "bedolaga_database_migration_ready", "status": "passed"},
            {"name": "canary_identities_verified", "status": "passed"},
            {"name": "remnawave_write_boundary_enforced", "status": "passed"},
        ],
    }


def bind_evidence(guard: dict[str, str], evidence: dict[str, object]) -> bytes:
    raw = (json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n").encode()
    guard["CANARY_EVIDENCE_SHA256"] = hashlib.sha256(raw).hexdigest()
    return raw


def safe_inputs(
    *, remnawave_mode: str = "disabled"
) -> tuple[
    dict[str, str],
    dict[str, str],
    dict[str, object],
    bytes,
    dict[str, object],
    bytes,
]:
    lock, lock_bytes = source_lock()
    env = safe_env(remnawave_mode=remnawave_mode)
    guard = safe_guard(lock_bytes)
    evidence = safe_evidence(remnawave_mode=remnawave_mode)
    evidence_bytes = bind_evidence(guard, evidence)
    return env, guard, evidence, evidence_bytes, lock, lock_bytes


def error_text(errors: list[str]) -> str:
    return "\n".join(errors).lower()


def test_safe_local_only_canary_mode_passes(validate_canary: ValidateCanary) -> None:
    inputs = safe_inputs(remnawave_mode="disabled")
    assert validate_canary(*inputs, NOW) == []


@pytest.mark.parametrize(
    "bad_ids",
    (
        "",
        "111111111,111111111",
        "222222222,111111111",
        "111111111, 222222222",
        "0",
        "-1",
        "not-a-number",
    ),
)
def test_canary_ids_must_be_unique_positive_canonical_values(
    validate_canary: ValidateCanary, bad_ids: str
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env["CANARY_TELEGRAM_IDS"] = bad_ids

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "canary_telegram_ids" in error_text(errors)


def test_allowlist_is_bound_to_guard_and_evidence(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env["CANARY_TELEGRAM_IDS"] = "111111111,333333333"

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "allowlist" in error_text(errors)


@pytest.mark.parametrize(
    ("field", "unsafe_value"),
    (
        ("ADMIN_IDS", "111111111"),
        ("TRIAL_DISABLED_FOR", "none"),
        ("TRIAL_DURATION_DAYS", "3"),
        ("TRIAL_TRAFFIC_LIMIT_GB", "10"),
        ("TRIAL_DEVICE_LIMIT", "2"),
    ),
)
def test_admin_access_and_trial_creation_are_fail_closed(
    validate_canary: ValidateCanary, field: str, unsafe_value: str
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env[field] = unsafe_value

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert field.lower() in error_text(errors)


@pytest.mark.parametrize(
    "field",
    ("DATABASE_URL", "TELEGRAM_API_URL", "PROXY_URL", "NALOGO_PROXY_URL"),
)
def test_runtime_endpoint_and_database_overrides_must_be_empty(
    validate_canary: ValidateCanary, field: str
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env[field] = "https://attacker-or-legacy.example"

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert field.lower() in error_text(errors)


def test_production_remnawave_key_is_rejected_from_bot_environment(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env["REMNAWAVE_API_KEY"] = PRODUCTION_REMNAWAVE_KEY

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "disabled" in error_text(errors)


def test_get_only_proxy_mode_is_refused_for_the_local_only_canary(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs(
        remnawave_mode="get-only-proxy"
    )

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "disabled" in error_text(errors)


@pytest.mark.parametrize(
    "field",
    (
        "REMNAWAVE_API_URL",
        "REMNAWAVE_API_KEY",
        "REMNAWAVE_SECRET_KEY",
        "REMNAWAVE_USERNAME",
        "REMNAWAVE_PASSWORD",
        "REMNAWAVE_CADDY_TOKEN",
    ),
)
def test_disabled_remnawave_mode_requires_no_credentials_or_endpoint(
    validate_canary: ValidateCanary, field: str
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env[field] = "must-not-be-present"

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "disabled" in error_text(errors)


@pytest.mark.parametrize(
    "flag",
    (
        "MAINTENANCE_MONITORING_ENABLED",
        "REMNAWAVE_AUTO_SYNC_ENABLED",
        "REMNAWAVE_WEBHOOK_ENABLED",
        "PLATEGA_ENABLED",
        "WEB_API_ENABLED",
        "ENABLE_NOTIFICATIONS",
        "BACKUP_AUTO_ENABLED",
        "USER_ACTION_LOG_ENABLED",
        "MENU_LAYOUT_ENABLED",
    ),
)
def test_background_and_external_writers_must_remain_disabled(
    validate_canary: ValidateCanary, flag: str
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env[flag] = "true"

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert flag.lower() in error_text(errors)


def test_evidence_must_be_fresh_and_hash_bound(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, _, lock, lock_bytes = safe_inputs()
    evidence["observed_at"] = (NOW - timedelta(minutes=5, microseconds=1)).isoformat()
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "stale" in error_text(errors)

    evidence["observed_at"] = NOW.isoformat()
    evidence_bytes = bind_evidence(guard, evidence) + b" "
    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )
    assert "fingerprint" in error_text(errors)


@pytest.mark.parametrize(
    "check_name",
    (
        "legacy_site_bot_stopped",
        "telegram_webhook_absent",
        "telegram_pending_updates_empty",
        "all_other_consumers_distinct",
        "bedolaga_database_migration_ready",
        "canary_identities_verified",
        "remnawave_write_boundary_enforced",
    ),
)
def test_every_operational_evidence_check_is_mandatory(
    validate_canary: ValidateCanary, check_name: str
) -> None:
    env, guard, evidence, _, lock, lock_bytes = safe_inputs()
    checks = evidence["checks"]
    assert isinstance(checks, list)
    evidence["checks"] = [
        check for check in checks if isinstance(check, dict) and check.get("name") != check_name
    ]
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert check_name in error_text(errors)


def test_source_lock_is_hash_bound_and_requires_exact_bot_pin(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    sources = lock["sources"]
    assert isinstance(sources, list) and isinstance(sources[0], dict)
    sources[0]["commit"] = "0" * 40
    tampered_lock_bytes = (
        json.dumps(lock, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()

    errors = validate_canary(
        env,
        guard,
        evidence,
        evidence_bytes,
        lock,
        tampered_lock_bytes,
        NOW,
    )

    assert errors
    rendered = error_text(errors)
    assert "source lock" in rendered
    assert "pinned" in rendered


def test_source_commit_must_match_lock_and_image_metadata(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs()
    env["VCS_REF"] = "0" * 40

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    assert "vcs_ref" in error_text(errors)


def test_errors_do_not_disclose_credentials(
    validate_canary: ValidateCanary,
) -> None:
    env, guard, evidence, evidence_bytes, lock, lock_bytes = safe_inputs(
        remnawave_mode="get-only-proxy"
    )
    env["BOT_TOKEN"] = f"{BOT_ID}:different_secret_that_must_not_be_logged_abcdefgh"
    env["REMNAWAVE_API_KEY"] = PRODUCTION_REMNAWAVE_KEY

    errors = validate_canary(
        env, guard, evidence, evidence_bytes, lock, lock_bytes, NOW
    )

    assert errors
    rendered = "\n".join(errors)
    forbidden = {
        BOT_TOKEN,
        env["BOT_TOKEN"],
        PRODUCTION_REMNAWAVE_KEY,
        PROXY_TOKEN,
        guard["CANARY_BOT_TOKEN_SHA256"],
    }
    assert all(value not in rendered for value in forbidden)


def test_canary_compose_runs_revalidation_on_every_bot_start() -> None:
    root = Path(__file__).resolve().parents[1]
    path = root / "infra" / "bedolaga" / "docker-compose.canary.yml"
    assert path.is_file(), "dedicated canary compose overlay is required"
    source = path.read_text(encoding="utf-8")

    assert re.search(r"(?m)^name:\s*res-connect-bedolaga-canary\s*$", source)
    assert "bedolaga_canary_entrypoint.py" in source
    assert "bedolaga_canary_launcher.py" in source
    assert "bedolaga_canary_migrate.py" in source
    assert "image: res-connect-bedolaga:v3.65.1" in source
    assert "context: ./vendor/remnawave-bedolaga-telegram-bot" in source
    assert "BEDOLAGA_SOURCE_DIR" not in source
    assert "source-lock.json" in source
    assert "evidence.json" in source
    assert "main.py" not in source
    assert "res_connect_pg" not in source
    assert "ports:" not in source
    assert 'restart: "no"' in source

    docker = shutil.which("docker")
    if docker is None:
        return
    try:
        result = subprocess.run(
            [
                docker,
                "compose",
                "-f",
                str(path),
                "config",
                "--no-interpolate",
                "--format",
                "json",
            ],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    preflight = config["services"]["preflight"]
    bot = config["services"]["bot"]
    assert preflight["user"] == "1000:1000"
    assert preflight["read_only"] is True
    assert preflight["network_mode"] == "none"
    launch = " ".join(
        str(part)
        for field in (bot.get("entrypoint", []), bot.get("command", []))
        for part in (field if isinstance(field, list) else [field])
    )
    assert "bedolaga_canary_entrypoint.py" in launch
    assert "bedolaga_canary_launcher.py" in launch
    assert "main.py" not in launch
    assert bot["restart"] == "no"
    assert bot["image"] == "res-connect-bedolaga:v3.65.1"
    for field in (
        "DATABASE_URL",
        "TELEGRAM_API_URL",
        "PROXY_URL",
        "NALOGO_PROXY_URL",
        "REMNAWAVE_API_URL",
        "REMNAWAVE_API_KEY",
        "REMNAWAVE_SECRET_KEY",
        "REMNAWAVE_USERNAME",
        "REMNAWAVE_PASSWORD",
        "REMNAWAVE_CADDY_TOKEN",
        "ADMIN_IDS",
    ):
        assert bot["environment"][field] == ""
    assert bot["environment"]["USER_ACTION_LOG_ENABLED"] == "false"
    assert bot["environment"]["MENU_LAYOUT_ENABLED"] == "false"
    mounts = {mount["target"]: mount for mount in bot["volumes"]}
    for target in (
        "/canary/.env.canary.guard",
        "/canary/evidence.json",
        "/canary/source-lock.json",
        "/canary/bedolaga_canary_preflight.py",
        "/canary/bedolaga_canary_entrypoint.py",
        "/canary/bedolaga_canary_launcher.py",
    ):
        assert mounts[target]["read_only"] is True
        assert mounts[target]["bind"]["create_host_path"] is False


def test_canary_compose_has_no_remnawave_network_path() -> None:
    root = Path(__file__).resolve().parents[1]
    compose = (root / "infra" / "bedolaga" / "docker-compose.canary.yml").read_text(
        encoding="utf-8"
    )
    assert "remnawave-get-only" not in compose
    assert not (root / "infra" / "bedolaga" / "Caddyfile.remnawave-get-only").exists()
    assert not (root / "infra" / "bedolaga" / ".env.canary.proxy.example").exists()


def test_entrypoint_validates_before_exec() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "scripts" / "bedolaga_canary_entrypoint.py").read_text(
        encoding="utf-8"
    )
    validation_call = source.index("errors = validate_canary(")
    refusal = source.index("if errors:")
    process_exec = source.index("os.execvp(")
    assert validation_call < refusal < process_exec
    assert "datetime.now(UTC)" in source
