from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence
from uuid import UUID


PINNED_BEDOLAGA_NAME = "remnawave-bedolaga-telegram-bot"
PINNED_BEDOLAGA_REPOSITORY = (
    "https://github.com/BEDOLAGA-DEV/remnawave-bedolaga-telegram-bot.git"
)
PINNED_BEDOLAGA_TAG = "v3.65.1"
PINNED_BEDOLAGA_COMMIT = "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a"
PINNED_BEDOLAGA_LICENSE = (
    "MIT License with Commons Clause License Condition v1.0"
)
MAX_EVIDENCE_AGE = timedelta(minutes=5)
MAX_CANARY_IDENTITIES = 5
REMNAWAVE_EMPTY_VALUES = (
    "REMNAWAVE_API_URL",
    "REMNAWAVE_API_KEY",
    "REMNAWAVE_SECRET_KEY",
    "REMNAWAVE_USERNAME",
    "REMNAWAVE_PASSWORD",
    "REMNAWAVE_CADDY_TOKEN",
)
EMPTY_RUNTIME_OVERRIDES = (
    "DATABASE_URL",
    "TELEGRAM_API_URL",
    "PROXY_URL",
    "NALOGO_PROXY_URL",
)

REQUIRED_VALUES = {
    "BEDOLAGA_SOURCE_COMMIT": PINNED_BEDOLAGA_COMMIT,
    "VCS_REF": PINNED_BEDOLAGA_COMMIT,
    "BOT_RUN_MODE": "polling",
    "CANARY_MODE": "true",
    "ADMIN_IDS": "",
    "DATABASE_MODE": "postgresql",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "bedolaga_canary",
    "POSTGRES_USER": "bedolaga_canary",
    "REDIS_URL": "redis://redis:6379/0",
    "MAINTENANCE_MODE": "true",
    "MAINTENANCE_MONITORING_ENABLED": "false",
    "TRIAL_DISABLED_FOR": "all",
    "TRIAL_DURATION_DAYS": "0",
    "TRIAL_TRAFFIC_LIMIT_GB": "0",
    "TRIAL_DEVICE_LIMIT": "0",
    "REMNAWAVE_USER_DELETE_MODE": "disable",
}

RISKY_FALSE_FLAGS = (
    "REMNAWAVE_AUTO_SYNC_ENABLED",
    "REMNAWAVE_WEBHOOK_ENABLED",
    "WEBHOOK_NOTIFY_USER_ENABLED",
    "WEB_API_ENABLED",
    "USER_ACTION_LOG_ENABLED",
    "MENU_LAYOUT_ENABLED",
    "CABINET_ENABLED",
    "CABINET_EMAIL_AUTH_ENABLED",
    "CABINET_EMAIL_VERIFICATION_ENABLED",
    "SUPPORT_TICKET_SLA_ENABLED",
    "TARIFF_SWITCH_UPGRADE_ENABLED",
    "TARIFF_SWITCH_DOWNGRADE_ENABLED",
    "DEVICES_SELECTION_ENABLED",
    "SUBSCRIPTION_REVOKE_ENABLED",
    "DAILY_SUBSCRIPTIONS_ENABLED",
    "TELEGRAM_STARS_ENABLED",
    "PLATEGA_ENABLED",
    "TRIBUTE_ENABLED",
    "YOOKASSA_ENABLED",
    "YOOKASSA_SBP_ENABLED",
    "YOOKASSA_RECURRENT_ENABLED",
    "NALOGO_ENABLED",
    "CRYPTOBOT_ENABLED",
    "HELEKET_ENABLED",
    "MULENPAY_ENABLED",
    "PAL24_ENABLED",
    "WATA_ENABLED",
    "CLOUDPAYMENTS_ENABLED",
    "FREEKASSA_ENABLED",
    "KASSA_AI_ENABLED",
    "RIOPAY_ENABLED",
    "SEVERPAY_ENABLED",
    "APPLE_IAP_ENABLED",
    "PAYPEAR_ENABLED",
    "ROLLYPAY_ENABLED",
    "OVERPAY_ENABLED",
    "AURAPAY_ENABLED",
    "ANTILOPAY_ENABLED",
    "JUPITER_ENABLED",
    "DONUT_ENABLED",
    "CISPAY_ENABLED",
    "LAVA_ENABLED",
    "ETOPLATEZHI_ENABLED",
    "SIMPLE_SUBSCRIPTION_ENABLED",
    "TRAFFIC_TOPUP_ENABLED",
    "SUPPORT_TOPUP_ENABLED",
    "REFERRAL_PROGRAM_ENABLED",
    "REFERRAL_NOTIFICATIONS_ENABLED",
    "AUTO_PURCHASE_AFTER_TOPUP_ENABLED",
    "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED",
    "TRIAL_PAYMENT_ENABLED",
    "ENABLE_AUTOPAY",
    "ENABLE_NOTIFICATIONS",
    "ADMIN_NOTIFICATIONS_ENABLED",
    "ADMIN_REPORTS_ENABLED",
    "TRAFFIC_FAST_CHECK_ENABLED",
    "TRAFFIC_DAILY_CHECK_ENABLED",
    "BLACKLIST_CHECK_ENABLED",
    "BACKUP_AUTO_ENABLED",
    "BACKUP_SEND_ENABLED",
    "VERSION_CHECK_ENABLED",
    "CHANNEL_IS_REQUIRED_SUB",
    "DISPOSABLE_EMAIL_CHECK_ENABLED",
    "HAPP_CRYPTOLINK_API_FALLBACK_ENABLED",
    "YANDEX_OFFLINE_CONV_ENABLED",
    "S2S_POSTBACK_ENABLED",
    "BAN_SYSTEM_ENABLED",
)

REQUIRED_EVIDENCE_CHECKS = (
    "legacy_site_bot_stopped",
    "telegram_webhook_absent",
    "telegram_pending_updates_empty",
    "all_other_consumers_distinct",
    "bedolaga_database_migration_ready",
    "canary_identities_verified",
    "remnawave_write_boundary_enforced",
)

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
BOT_TOKEN_PATTERN = re.compile(
    r"^(?P<bot_id>[1-9][0-9]{4,}):(?P<secret>[A-Za-z0-9_-]{20,})$"
)
PLACEHOLDER_MARKERS = ("replace-with", "example", "your_", "change-me")


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def parse_json_object(path: Path) -> tuple[dict[str, object], bytes]:
    raw = path.read_bytes()
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("JSON root must be an object")
    return parsed, raw


def parse_canary_ids(value: str) -> tuple[int, ...]:
    if not value or value.strip() != value or " " in value:
        raise ValueError("CANARY_TELEGRAM_IDS is not canonical")
    parts = value.split(",")
    if not parts or len(parts) > MAX_CANARY_IDENTITIES:
        raise ValueError("CANARY_TELEGRAM_IDS has an invalid size")
    if any(not part.isdecimal() or part.startswith("0") for part in parts):
        raise ValueError("CANARY_TELEGRAM_IDS must contain positive integers")
    parsed = tuple(int(part) for part in parts)
    if any(identity <= 0 for identity in parsed):
        raise ValueError("CANARY_TELEGRAM_IDS must contain positive integers")
    if tuple(sorted(set(parsed))) != parsed:
        raise ValueError("CANARY_TELEGRAM_IDS must be sorted and unique")
    if ",".join(str(identity) for identity in parsed) != value:
        raise ValueError("CANARY_TELEGRAM_IDS is not canonical")
    return parsed


def _is_sha256(value: str) -> bool:
    return SHA256_PATTERN.fullmatch(value) is not None


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left, right)


def _is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return not value or any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _valid_uuid4(value: str) -> bool:
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return parsed.version == 4 and str(parsed) == value.lower()


def _parse_observed_at(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _validate_source_lock(
    source_lock: dict[str, object],
    source_lock_bytes: bytes,
    guard_values: dict[str, str],
) -> list[str]:
    errors: list[str] = []
    expected_hash = guard_values.get("CANARY_SOURCE_LOCK_SHA256", "").lower()
    if not _is_sha256(expected_hash):
        errors.append("CANARY_SOURCE_LOCK_SHA256 must be a lowercase SHA-256 fingerprint")
    elif not _same(hashlib.sha256(source_lock_bytes).hexdigest(), expected_hash):
        errors.append("source lock fingerprint does not match the canary guard")

    if source_lock.get("schema_version") != 1:
        errors.append("source lock schema_version must be 1")
    sources = source_lock.get("sources")
    if not isinstance(sources, list):
        return [*errors, "source lock sources must be an array"]

    matching = [
        source
        for source in sources
        if isinstance(source, dict) and source.get("name") == PINNED_BEDOLAGA_NAME
    ]
    if len(matching) != 1:
        errors.append("source lock must contain exactly one pinned Bedolaga source")
        return errors

    expected = {
        "name": PINNED_BEDOLAGA_NAME,
        "directory": "vendor/remnawave-bedolaga-telegram-bot",
        "repository": PINNED_BEDOLAGA_REPOSITORY,
        "tag": PINNED_BEDOLAGA_TAG,
        "commit": PINNED_BEDOLAGA_COMMIT,
        "license": PINNED_BEDOLAGA_LICENSE,
    }
    if matching[0] != expected:
        errors.append("source lock Bedolaga record does not match the reviewed pinned source")
    return errors


def _validate_evidence_checks(evidence: dict[str, object]) -> list[str]:
    errors: list[str] = []
    checks = evidence.get("checks")
    if not isinstance(checks, list):
        return ["evidence checks must be a list"]

    seen: dict[str, int] = {}
    statuses: dict[str, object] = {}
    for check in checks:
        if not isinstance(check, dict):
            errors.append("evidence contains a malformed check")
            continue
        name = check.get("name")
        if not isinstance(name, str) or not name:
            errors.append("evidence contains a check without a name")
            continue
        seen[name] = seen.get(name, 0) + 1
        statuses[name] = check.get("status")

    required = set(REQUIRED_EVIDENCE_CHECKS)
    for name in sorted(set(seen) - required):
        errors.append(f"unexpected evidence check: {name}")
    for name in REQUIRED_EVIDENCE_CHECKS:
        count = seen.get(name, 0)
        if count == 0:
            errors.append(f"evidence check {name} is required and must be passed")
        elif count > 1:
            errors.append(f"evidence check {name} is duplicated")
        if count and statuses.get(name) != "passed":
            errors.append(f"evidence check {name} must be passed")
    return errors


def validate_canary(
    values: dict[str, str],
    guard_values: dict[str, str],
    evidence: dict[str, object],
    evidence_bytes: bytes,
    source_lock: dict[str, object],
    source_lock_bytes: bytes,
    now: datetime,
) -> list[str]:
    """Validate a tightly scoped production-token Bedolaga canary."""

    errors: list[str] = []
    for key, expected in REQUIRED_VALUES.items():
        actual = values.get(key, "")
        if actual.lower() != expected.lower():
            errors.append(f"{key} must be {expected!r} for canary mode")
    for flag in RISKY_FALSE_FLAGS:
        if values.get(flag, "").lower() != "false":
            errors.append(f"{flag} must be 'false' for canary mode")
    for field in EMPTY_RUNTIME_OVERRIDES:
        if values.get(field, ""):
            errors.append(f"{field} must be empty for canary mode")

    if _is_placeholder(values.get("POSTGRES_PASSWORD", "")):
        errors.append("POSTGRES_PASSWORD is missing or contains a placeholder")
    try:
        inactive_months = int(values.get("INACTIVE_USER_DELETE_MONTHS", "0"))
    except ValueError:
        inactive_months = 0
    if inactive_months < 120:
        errors.append("INACTIVE_USER_DELETE_MONTHS must be at least 120")

    canary_ids: tuple[int, ...] = ()
    canary_ids_raw = values.get("CANARY_TELEGRAM_IDS", "")
    try:
        canary_ids = parse_canary_ids(canary_ids_raw)
    except ValueError:
        errors.append(
            "CANARY_TELEGRAM_IDS must be a sorted, unique, non-empty canonical allowlist"
        )

    canary_id = guard_values.get("CANARY_ID", "")
    bot_id = guard_values.get("CANARY_BOT_TELEGRAM_ID", "")
    token_hash = guard_values.get("CANARY_BOT_TOKEN_SHA256", "").lower()
    production_token_hash = guard_values.get(
        "PRODUCTION_BOT_TOKEN_SHA256", ""
    ).lower()
    ids_hash = guard_values.get("CANARY_TELEGRAM_IDS_SHA256", "").lower()
    evidence_hash = guard_values.get("CANARY_EVIDENCE_SHA256", "").lower()

    if not _valid_uuid4(canary_id):
        errors.append("CANARY_ID must be a canonical UUID4")
    if not bot_id.isdecimal() or bot_id.startswith("0"):
        errors.append("CANARY_BOT_TELEGRAM_ID must be a positive numeric bot ID")
    for name, value in (
        ("CANARY_BOT_TOKEN_SHA256", token_hash),
        ("PRODUCTION_BOT_TOKEN_SHA256", production_token_hash),
        ("CANARY_TELEGRAM_IDS_SHA256", ids_hash),
        ("CANARY_EVIDENCE_SHA256", evidence_hash),
    ):
        if not _is_sha256(value):
            errors.append(f"{name} must be a lowercase SHA-256 fingerprint")

    if _is_sha256(token_hash) and _is_sha256(production_token_hash):
        if not _same(token_hash, production_token_hash):
            errors.append("canary and production bot fingerprints must match")

    if canary_ids:
        actual_ids_hash = hashlib.sha256(canary_ids_raw.encode()).hexdigest()
        if _is_sha256(ids_hash) and not _same(actual_ids_hash, ids_hash):
            errors.append("CANARY_TELEGRAM_IDS allowlist does not match the canary guard")

    expected_confirmation = (
        f"I_CONFIRM_BEDOLAGA_CANARY_{canary_id}_{bot_id}_{ids_hash}"
    )
    if guard_values.get("CANARY_CONFIRMATION", "") != expected_confirmation:
        errors.append("CANARY_CONFIRMATION must exactly bind the canary identity and allowlist")

    token = values.get("BOT_TOKEN", "")
    token_match = BOT_TOKEN_PATTERN.fullmatch(token)
    if token_match is None:
        errors.append("BOT_TOKEN must have the expected Telegram token format")
    else:
        if bot_id.isdecimal() and token_match.group("bot_id") != bot_id:
            errors.append("BOT_TOKEN numeric ID does not match the canary bot ID")
        actual_token_hash = hashlib.sha256(token.encode()).hexdigest()
        if _is_sha256(token_hash) and not _same(actual_token_hash, token_hash):
            errors.append("BOT_TOKEN does not match the approved production fingerprint")

    remnawave_mode = values.get("REMNAWAVE_CANARY_MODE", "")
    remnawave_auth = values.get("REMNAWAVE_AUTH_TYPE", "")
    if remnawave_mode != "disabled":
        errors.append("REMNAWAVE_CANARY_MODE must be 'disabled' for the local-only canary")
    for field in REMNAWAVE_EMPTY_VALUES:
        if values.get(field, ""):
            errors.append(f"disabled Remnawave mode requires {field} to be empty")
    if remnawave_auth != "api_key":
        errors.append("disabled Remnawave mode requires the inert api_key auth selector")

    errors.extend(_validate_source_lock(source_lock, source_lock_bytes, guard_values))

    actual_evidence_hash = hashlib.sha256(evidence_bytes).hexdigest()
    if _is_sha256(evidence_hash) and not _same(actual_evidence_hash, evidence_hash):
        errors.append("canary evidence fingerprint does not match the guard")
    if evidence.get("schema_version") != 1:
        errors.append("evidence schema_version must be 1")
    if evidence.get("canary_id") != canary_id:
        errors.append("evidence canary ID does not match the guard")
    if evidence.get("bot_telegram_id") != bot_id:
        errors.append("evidence bot Telegram ID does not match the guard")
    if evidence.get("bot_token_sha256") != token_hash:
        errors.append("evidence bot token fingerprint does not match the guard")
    source_hash = guard_values.get("CANARY_SOURCE_LOCK_SHA256", "").lower()
    if evidence.get("source_lock_sha256") != source_hash:
        errors.append("evidence source lock fingerprint does not match the guard")
    if evidence.get("canary_telegram_ids") != list(canary_ids):
        errors.append("evidence canary identity allowlist does not match configuration")
    if evidence.get("remnawave_mode") != remnawave_mode:
        errors.append("evidence Remnawave mode does not match configuration")

    if now.tzinfo is None:
        errors.append("validator clock must be timezone-aware")
    else:
        observed_at = _parse_observed_at(evidence.get("observed_at"))
        if observed_at is None:
            errors.append("evidence observed_at must be an ISO-8601 UTC timestamp")
        else:
            age = now.astimezone(UTC) - observed_at
            if age < timedelta(0):
                errors.append("evidence timestamp is in the future")
            elif age > MAX_EVIDENCE_AGE:
                errors.append("evidence is stale; collect a fresh production state check")
    errors.extend(_validate_evidence_checks(evidence))
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a fail-closed Bedolaga production-token canary"
    )
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--guard-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--source-lock", type=Path, required=True)
    parser.add_argument("--mode", choices=("production-canary",), required=True)
    args = parser.parse_args(argv)

    try:
        evidence, evidence_bytes = parse_json_object(args.evidence_file)
        source_lock, source_lock_bytes = parse_json_object(args.source_lock)
        errors = validate_canary(
            parse_env(args.env_file),
            parse_env(args.guard_file),
            evidence,
            evidence_bytes,
            source_lock,
            source_lock_bytes,
            datetime.now(UTC),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        errors = ["canary configuration, guard, evidence, or source lock is unreadable"]

    if errors:
        print("Bedolaga canary preflight refused to start:")
        for error in errors:
            print(f"- {error}")
        return 1
    print("Bedolaga production-token canary preflight passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
