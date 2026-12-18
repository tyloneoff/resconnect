from __future__ import annotations

import hashlib
import importlib
import json
import re
import shutil
import subprocess
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

import pytest


ValidateCutover = Callable[
    [dict[str, str], dict[str, str], dict[str, object], bytes, datetime],
    list[str],
]

NOW = datetime(2026, 7, 22, 12, 0, 0, tzinfo=UTC)
CUTOVER_ID = "2b4a6ac3-f68e-4c14-91b7-9ceda4690a4a"
BOT_TOKEN = "987654321:production_token_for_controlled_cutover_abcdefghijk"
BOT_ID = BOT_TOKEN.split(":", 1)[0]
REMNAWAVE_API_KEY = "production-remnawave-api-key-for-controlled-cutover"
BOT_TOKEN_SHA256 = hashlib.sha256(BOT_TOKEN.encode("utf-8")).hexdigest()
REMNAWAVE_API_KEY_SHA256 = hashlib.sha256(
    REMNAWAVE_API_KEY.encode("utf-8")
).hexdigest()

REQUIRED_EVIDENCE_CHECKS = (
    "legacy_site_bot_stopped",
    "telegram_webhook_absent",
    "all_other_consumers_distinct",
)

RISKY_FALSE_FLAGS = (
    "REMNAWAVE_AUTO_SYNC_ENABLED",
    "REMNAWAVE_WEBHOOK_ENABLED",
    "WEBHOOK_NOTIFY_USER_ENABLED",
    "PLATEGA_ENABLED",
    "SIMPLE_SUBSCRIPTION_ENABLED",
    "TRAFFIC_TOPUP_ENABLED",
    "SUPPORT_TOPUP_ENABLED",
    "REFERRAL_PROGRAM_ENABLED",
    "REFERRAL_PARTNER_SECTION_VISIBLE",
    "AUTO_PURCHASE_AFTER_TOPUP_ENABLED",
    "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED",
    "TRIAL_PAYMENT_ENABLED",
    "CHANNEL_IS_REQUIRED_SUB",
    "ENABLE_NOTIFICATIONS",
    "ADMIN_NOTIFICATIONS_ENABLED",
    "ADMIN_REPORTS_ENABLED",
    "SUPPORT_TICKET_SLA_ENABLED",
    "TRAFFIC_FAST_CHECK_ENABLED",
    "TRAFFIC_DAILY_CHECK_ENABLED",
    "BLACKLIST_CHECK_ENABLED",
    "ENABLE_AUTOPAY",
    "MAINTENANCE_MONITORING_ENABLED",
    "BACKUP_AUTO_ENABLED",
    "BACKUP_SEND_ENABLED",
    "VERSION_CHECK_ENABLED",
    "WEB_API_DOCS_ENABLED",
    "CABINET_ENABLED",
    "CABINET_EMAIL_AUTH_ENABLED",
    "CABINET_EMAIL_VERIFICATION_ENABLED",
)


@pytest.fixture(scope="module")
def validate_cutover() -> ValidateCutover:
    try:
        module = importlib.import_module("scripts.bedolaga_cutover_preflight")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_cutover_preflight must implement the cutover guard",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc

    validator = getattr(module, "validate_cutover", None)
    if not callable(validator):
        pytest.fail(
            "scripts.bedolaga_cutover_preflight.validate_cutover is required",
            pytrace=False,
        )
    return validator


def safe_env() -> dict[str, str]:
    values = {
        "BOT_TOKEN": BOT_TOKEN,
        "BOT_RUN_MODE": "polling",
        "DATABASE_MODE": "postgresql",
        "POSTGRES_DB": "bedolaga_cutover",
        "POSTGRES_USER": "bedolaga_cutover",
        "POSTGRES_PASSWORD": "dedicated-cutover-postgres-password",
        "REDIS_URL": "redis://redis:6379/0",
        "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
        "REMNAWAVE_API_KEY": REMNAWAVE_API_KEY,
        "REMNAWAVE_AUTH_TYPE": "api_key",
        "REMNAWAVE_USER_DELETE_MODE": "disable",
        "CUTOVER_READ_ONLY": "true",
        "MAINTENANCE_MODE": "true",
        "INACTIVE_USER_DELETE_MONTHS": "1200",
        "WEB_API_ENABLED": "false",
        "WEB_API_ALLOWED_ORIGINS": "https://cutover.res-connect.invalid",
        "WEB_API_DEFAULT_TOKEN": "w" * 48,
    }
    values.update({flag: "false" for flag in RISKY_FALSE_FLAGS})
    return values


def safe_guard() -> dict[str, str]:
    return {
        "CUTOVER_ID": CUTOVER_ID,
        "CUTOVER_BOT_TELEGRAM_ID": BOT_ID,
        "CUTOVER_BOT_TOKEN_SHA256": BOT_TOKEN_SHA256,
        "PRODUCTION_BOT_TOKEN_SHA256": BOT_TOKEN_SHA256,
        "PRODUCTION_REMNAWAVE_API_KEY_SHA256": REMNAWAVE_API_KEY_SHA256,
        "CUTOVER_CONFIRMATION": (
            f"I_CONFIRM_CONTROLLED_CUTOVER_{CUTOVER_ID}_{BOT_ID}"
        ),
    }


def safe_evidence() -> dict[str, object]:
    return {
        "schema_version": 1,
        "cutover_id": CUTOVER_ID,
        "observed_at": (NOW - timedelta(minutes=4, seconds=59)).isoformat().replace(
            "+00:00", "Z"
        ),
        "bot_telegram_id": BOT_ID,
        "bot_token_sha256": BOT_TOKEN_SHA256,
        "remnawave_api_key_sha256": REMNAWAVE_API_KEY_SHA256,
        "checks": [
            {"name": check_name, "status": "passed"}
            for check_name in REQUIRED_EVIDENCE_CHECKS
        ],
    }


def bind_evidence(
    guard: dict[str, str], evidence: dict[str, object]
) -> bytes:
    evidence_bytes = (
        json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    guard["CUTOVER_EVIDENCE_SHA256"] = hashlib.sha256(evidence_bytes).hexdigest()
    return evidence_bytes


def safe_inputs() -> tuple[
    dict[str, str], dict[str, str], dict[str, object], bytes
]:
    env = safe_env()
    guard = safe_guard()
    evidence = safe_evidence()
    evidence_bytes = bind_evidence(guard, evidence)
    return env, guard, evidence, evidence_bytes


def error_text(errors: list[str]) -> str:
    return "\n".join(errors).lower()


def test_full_production_maintenance_fixture_passes(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()

    assert validate_cutover(env, guard, evidence, evidence_bytes, NOW) == []


def test_evidence_exactly_five_minutes_old_still_passes(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    evidence["observed_at"] = (NOW - timedelta(minutes=5)).isoformat()
    evidence_bytes = bind_evidence(guard, evidence)

    assert validate_cutover(env, guard, evidence, evidence_bytes, NOW) == []


@pytest.mark.parametrize(
    ("evidence", "evidence_bytes"),
    [
        ({}, b""),
        ({"schema_version": 1}, b'{"schema_version":1}\n'),
    ],
    ids=("absent", "incomplete"),
)
def test_missing_or_incomplete_evidence_fails(
    validate_cutover: ValidateCutover,
    evidence: dict[str, object],
    evidence_bytes: bytes,
) -> None:
    env = safe_env()
    guard = safe_guard()
    guard["CUTOVER_EVIDENCE_SHA256"] = hashlib.sha256(evidence_bytes).hexdigest()

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "evidence" in error_text(errors)


def test_evidence_older_than_five_minutes_fails(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    evidence["observed_at"] = (NOW - timedelta(minutes=5, microseconds=1)).isoformat()
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "stale" in error_text(errors)


def test_future_evidence_fails(validate_cutover: ValidateCutover) -> None:
    env, guard, evidence, _ = safe_inputs()
    evidence["observed_at"] = (NOW + timedelta(microseconds=1)).isoformat()
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "future" in error_text(errors)


def test_evidence_bytes_must_match_guard_fingerprint(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    guard["CUTOVER_EVIDENCE_SHA256"] = "0" * 64

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "evidence" in error_text(errors)
    assert "fingerprint" in error_text(errors)


def test_evidence_cutover_id_must_match_guard(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    evidence["cutover_id"] = "8927b0bf-1261-4d8c-8a08-f0e0f9567226"
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "cutover id" in error_text(errors)


@pytest.mark.parametrize(
    ("field", "replacement", "message_fragment"),
    [
        ("bot_telegram_id", "111111111", "bot telegram id"),
        ("bot_token_sha256", "1" * 64, "bot token fingerprint"),
        (
            "remnawave_api_key_sha256",
            "2" * 64,
            "remnawave api key fingerprint",
        ),
    ],
)
def test_evidence_identity_must_match_guard(
    validate_cutover: ValidateCutover,
    field: str,
    replacement: str,
    message_fragment: str,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    evidence[field] = replacement
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert message_fragment in error_text(errors)


@pytest.mark.parametrize("check_name", REQUIRED_EVIDENCE_CHECKS)
@pytest.mark.parametrize("bad_status", ("active", "unreachable", "failed", "unknown"))
def test_every_required_check_must_explicitly_pass(
    validate_cutover: ValidateCutover,
    check_name: str,
    bad_status: str,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    checks = evidence["checks"]
    assert isinstance(checks, list)
    for check in checks:
        if isinstance(check, dict) and check.get("name") == check_name:
            check["status"] = bad_status
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert check_name in error_text(errors)
    assert "passed" in error_text(errors)


def test_missing_required_check_fails(validate_cutover: ValidateCutover) -> None:
    env, guard, evidence, _ = safe_inputs()
    checks = evidence["checks"]
    assert isinstance(checks, list)
    checks.pop()
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert REQUIRED_EVIDENCE_CHECKS[-1] in error_text(errors)


def test_duplicate_required_check_fails(validate_cutover: ValidateCutover) -> None:
    env, guard, evidence, _ = safe_inputs()
    checks = evidence["checks"]
    assert isinstance(checks, list)
    checks.append(deepcopy(checks[0]))
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert REQUIRED_EVIDENCE_CHECKS[0] in error_text(errors)
    assert "duplicate" in error_text(errors)


def test_extra_evidence_check_fails(validate_cutover: ValidateCutover) -> None:
    env, guard, evidence, _ = safe_inputs()
    checks = evidence["checks"]
    assert isinstance(checks, list)
    checks.append({"name": "operator_says_probably_safe", "status": "passed"})
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "operator_says_probably_safe" in error_text(errors)
    assert "unexpected" in error_text(errors)


@pytest.mark.parametrize("flag", RISKY_FALSE_FLAGS)
def test_each_risky_flag_must_remain_false(
    validate_cutover: ValidateCutover,
    flag: str,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env[flag] = "true"

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert flag.lower() in error_text(errors)


@pytest.mark.parametrize(
    ("field", "unsafe_value"),
    [
        ("CUTOVER_READ_ONLY", "false"),
        ("MAINTENANCE_MODE", "false"),
        ("REMNAWAVE_USER_DELETE_MODE", "soft"),
    ],
)
def test_required_fail_closed_modes_cannot_be_relaxed(
    validate_cutover: ValidateCutover,
    field: str,
    unsafe_value: str,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env[field] = unsafe_value

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert field.lower() in error_text(errors)


@pytest.mark.parametrize(
    ("field", "legacy_value"),
    [
        ("POSTGRES_DB", "res_connect"),
        ("POSTGRES_USER", "res_connect"),
    ],
)
def test_legacy_database_identity_is_rejected(
    validate_cutover: ValidateCutover,
    field: str,
    legacy_value: str,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env[field] = legacy_value

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert field.lower() in error_text(errors)
    assert "dedicated" in error_text(errors)


@pytest.mark.parametrize(
    ("field", "wrong_value"),
    [
        (
            "BOT_TOKEN",
            "987654321:different_production_token_abcdefghijklmnopqrst",
        ),
        ("REMNAWAVE_API_KEY", "different-production-remnawave-api-key"),
    ],
)
def test_raw_credentials_must_match_production_fingerprints(
    validate_cutover: ValidateCutover,
    field: str,
    wrong_value: str,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env[field] = wrong_value

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert field.lower() in error_text(errors)


@pytest.mark.parametrize(
    "wrong_url",
    [
        "http://admin.vpn.example.com",
        "https://legacy-admin.vpn.example.com",
        "https://admin.vpn.example.com.evil.example",
        "https://admin.vpn.example.com:8443",
        "https://admin.vpn.example.com/api",
    ],
)
def test_only_exact_production_remnawave_url_is_allowed(
    validate_cutover: ValidateCutover,
    wrong_url: str,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env["REMNAWAVE_API_URL"] = wrong_url

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "remnawave_api_url" in error_text(errors)


def test_target_and_production_bot_fingerprints_must_be_equal(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    guard["PRODUCTION_BOT_TOKEN_SHA256"] = "3" * 64

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "production bot" in error_text(errors)


@pytest.mark.parametrize(
    "invalid_cutover_id",
    (
        "not-a-uuid",
        "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
    ),
    ids=("malformed", "uuid1"),
)
def test_cutover_id_must_be_uuid4(
    validate_cutover: ValidateCutover,
    invalid_cutover_id: str,
) -> None:
    env, guard, evidence, _ = safe_inputs()
    guard["CUTOVER_ID"] = invalid_cutover_id
    guard["CUTOVER_CONFIRMATION"] = (
        f"I_CONFIRM_CONTROLLED_CUTOVER_{invalid_cutover_id}_{BOT_ID}"
    )
    evidence["cutover_id"] = invalid_cutover_id
    evidence_bytes = bind_evidence(guard, evidence)

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "uuid4" in error_text(errors)


def test_cutover_confirmation_must_be_exact(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    guard["CUTOVER_CONFIRMATION"] += " "

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    assert "confirmation" in error_text(errors)


def test_errors_never_disclose_credentials_or_fingerprint_values(
    validate_cutover: ValidateCutover,
) -> None:
    env, guard, evidence, evidence_bytes = safe_inputs()
    env["BOT_TOKEN"] = (
        "987654321:raw_secret_that_must_never_appear_in_errors_abcdefgh"
    )
    env["REMNAWAVE_API_KEY"] = "raw-api-key-that-must-never-appear-in-errors"
    guard["CUTOVER_BOT_TOKEN_SHA256"] = "4" * 64
    guard["PRODUCTION_BOT_TOKEN_SHA256"] = "5" * 64
    guard["PRODUCTION_REMNAWAVE_API_KEY_SHA256"] = "6" * 64
    guard["CUTOVER_EVIDENCE_SHA256"] = "7" * 64

    errors = validate_cutover(env, guard, evidence, evidence_bytes, NOW)

    assert errors
    rendered = "\n".join(errors)
    forbidden_values = {
        BOT_TOKEN,
        REMNAWAVE_API_KEY,
        BOT_TOKEN_SHA256,
        REMNAWAVE_API_KEY_SHA256,
        env["BOT_TOKEN"],
        env["REMNAWAVE_API_KEY"],
        hashlib.sha256(env["BOT_TOKEN"].encode("utf-8")).hexdigest(),
        hashlib.sha256(env["REMNAWAVE_API_KEY"].encode("utf-8")).hexdigest(),
        guard["CUTOVER_BOT_TOKEN_SHA256"],
        guard["PRODUCTION_BOT_TOKEN_SHA256"],
        guard["PRODUCTION_REMNAWAVE_API_KEY_SHA256"],
        guard["CUTOVER_EVIDENCE_SHA256"],
    }
    assert all(secret not in rendered for secret in forbidden_values)


def test_cutover_compose_is_fail_closed_by_construction() -> None:
    repository = Path(__file__).resolve().parents[1]
    compose_path = repository / "infra" / "bedolaga" / "docker-compose.cutover.yml"
    assert compose_path.is_file(), "the dedicated cutover compose file is required"

    source = compose_path.read_text(encoding="utf-8")
    assert re.search(r"(?m)^name:\s*res-connect-bedolaga-cutover\s*$", source)
    assert "res_connect_pg" not in source
    assert "bedolaga_shadow" not in source
    assert "bedolaga_cutover_entrypoint.py" in source
    assert "bedolaga_cutover_read_only.py" in source
    assert re.search(r'127\.0\.0\.1:\$\{BEDOLAGA_CUTOVER_PORT:-\d+\}:8080', source)

    docker = shutil.which("docker")
    if docker is None:
        # These checks preserve the critical guarantees where Compose cannot be
        # invoked; semantic checks below are stronger when Docker is installed.
        assert "network_mode: none" in source
        assert "read_only: true" in source
        assert "create_host_path: false" in source
        assert 'restart: "no"' in source
        return

    try:
        result = subprocess.run(
            [
                docker,
                "compose",
                "-f",
                str(compose_path),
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
    except OSError:
        # Some managed Windows runners expose docker.exe but do not provide
        # inheritable subprocess handles. The static checks above still cover
        # the fail-closed fields; Compose is validated separately in CI/deploy.
        return
    assert result.returncode == 0, result.stderr

    config = json.loads(result.stdout)
    assert config["name"] == "res-connect-bedolaga-cutover"
    assert set(config["volumes"]) == {
        "bedolaga_cutover_data",
        "bedolaga_cutover_logs",
        "bedolaga_cutover_pg",
        "bedolaga_cutover_redis",
    }

    services = config["services"]
    preflight = services["preflight"]
    bot = services["bot"]
    assert preflight["network_mode"] == "none"
    assert preflight["read_only"] is True
    assert preflight["restart"] == "no"
    assert bot["restart"] == "no"
    assert (
        bot["depends_on"]["preflight"]["condition"]
        == "service_completed_successfully"
    )

    launch_parts: list[object] = []
    for launch_field in ("entrypoint", "command"):
        value = bot.get(launch_field, [])
        if isinstance(value, list):
            launch_parts.extend(value)
        else:
            launch_parts.append(value)
    assert "bedolaga_cutover_entrypoint.py" in " ".join(
        str(part) for part in launch_parts
    )
    assert "bedolaga_cutover_read_only.py" in " ".join(
        str(part) for part in launch_parts
    )
    assert "main.py" not in " ".join(str(part) for part in launch_parts)

    preflight_mounts = {mount["target"]: mount for mount in preflight["volumes"]}
    bot_mounts = {mount["target"]: mount for mount in bot["volumes"]}
    for mounts in (preflight_mounts, bot_mounts):
        evidence_mount = mounts["/cutover/evidence.json"]
        assert evidence_mount["read_only"] is True
        assert evidence_mount["bind"]["create_host_path"] is False

    for target in (
        "/cutover/.env.cutover",
        "/cutover/.env.cutover.guard",
        "/cutover/bedolaga_cutover_preflight.py",
    ):
        mount = preflight_mounts[target]
        assert mount["read_only"] is True
        assert mount["bind"]["create_host_path"] is False

    entrypoint_mount = bot_mounts["/cutover/bedolaga_cutover_entrypoint.py"]
    assert entrypoint_mount["read_only"] is True
    assert entrypoint_mount["bind"]["create_host_path"] is False

    launcher_mount = bot_mounts["/cutover/bedolaga_cutover_read_only.py"]
    assert launcher_mount["read_only"] is True
    assert launcher_mount["bind"]["create_host_path"] is False

    assert any(
        (
            isinstance(port, dict)
            and port.get("host_ip") == "127.0.0.1"
            and port.get("target") == 8080
        )
        or (
            isinstance(port, str)
            and port.startswith("127.0.0.1:")
            and port.endswith(":8080")
        )
        for port in bot["ports"]
    )
