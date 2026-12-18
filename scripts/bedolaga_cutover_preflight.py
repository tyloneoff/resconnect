from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID


EXPECTED_REMNAWAVE_URL = "https://admin.vpn.example.com"
MAX_EVIDENCE_AGE = timedelta(minutes=5)

REQUIRED_VALUES = {
    "BOT_RUN_MODE": "polling",
    "DATABASE_MODE": "postgresql",
    "POSTGRES_DB": "bedolaga_cutover",
    "POSTGRES_USER": "bedolaga_cutover",
    "REDIS_URL": "redis://redis:6379/0",
    "REMNAWAVE_API_URL": EXPECTED_REMNAWAVE_URL,
    "REMNAWAVE_AUTH_TYPE": "api_key",
    "REMNAWAVE_USER_DELETE_MODE": "disable",
    "CUTOVER_READ_ONLY": "true",
    "MAINTENANCE_MODE": "true",
    "WEB_API_ENABLED": "false",
}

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

REQUIRED_EVIDENCE_CHECKS = (
    "legacy_site_bot_stopped",
    "telegram_webhook_absent",
    "all_other_consumers_distinct",
)

PLACEHOLDER_MARKERS = ("replace-with", "example", "your_", "change-me")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
BOT_TOKEN_PATTERN = re.compile(
    r"^(?P<bot_id>[1-9][0-9]{4,}):(?P<secret>[A-Za-z0-9_-]{20,})$"
)


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def parse_evidence(path: Path) -> tuple[dict[str, object], bytes]:
    evidence_bytes = path.read_bytes()
    parsed = json.loads(evidence_bytes.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("evidence root must be an object")
    return parsed, evidence_bytes


def _is_sha256(value: str) -> bool:
    return SHA256_PATTERN.fullmatch(value) is not None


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


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left, right)


def validate_cutover(
    values: dict[str, str],
    guard_values: dict[str, str],
    evidence: dict[str, object],
    evidence_bytes: bytes,
    now: datetime,
) -> list[str]:
    """Validate the production maintenance cutover without exposing secrets."""

    errors: list[str] = []

    for key, expected in REQUIRED_VALUES.items():
        actual = values.get(key, "")
        if key == "REMNAWAVE_API_URL":
            if actual != expected:
                errors.append("REMNAWAVE_API_URL must be the exact approved production URL")
        elif actual.lower() != expected.lower():
            errors.append(f"{key} must be {expected!r} for maintenance cutover")

    for flag in RISKY_FALSE_FLAGS:
        if values.get(flag, "").lower() != "false":
            errors.append(f"{flag} must be 'false' for maintenance cutover")

    if values.get("POSTGRES_DB") == "res_connect":
        errors.append("POSTGRES_DB must use the dedicated Bedolaga cutover database")
    if values.get("POSTGRES_USER") == "res_connect":
        errors.append("POSTGRES_USER must use the dedicated Bedolaga cutover identity")

    for secret_name in (
        "BOT_TOKEN",
        "POSTGRES_PASSWORD",
        "REMNAWAVE_API_KEY",
        "WEB_API_DEFAULT_TOKEN",
    ):
        if _is_placeholder(values.get(secret_name, "")):
            errors.append(f"{secret_name} is missing or contains a placeholder")

    if values.get("WEB_API_DEFAULT_TOKEN", "") and len(
        values["WEB_API_DEFAULT_TOKEN"]
    ) < 32:
        errors.append("WEB_API_DEFAULT_TOKEN must contain at least 32 characters")

    origins = values.get("WEB_API_ALLOWED_ORIGINS", "").strip()
    if not origins or origins == "*" or not origins.startswith("https://"):
        errors.append("WEB_API_ALLOWED_ORIGINS must be an explicit HTTPS origin")

    try:
        inactive_months = int(values.get("INACTIVE_USER_DELETE_MONTHS", "0"))
    except ValueError:
        inactive_months = 0
    if inactive_months < 120:
        errors.append("INACTIVE_USER_DELETE_MONTHS must be at least 120")

    parsed_url = urlparse(values.get("REMNAWAVE_API_URL", ""))
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "admin.vpn.example.com"
        or parsed_url.port is not None
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.path not in ("",)
        or parsed_url.query
        or parsed_url.fragment
    ):
        if not any(error.startswith("REMNAWAVE_API_URL") for error in errors):
            errors.append("REMNAWAVE_API_URL must be the exact approved production URL")

    cutover_id = guard_values.get("CUTOVER_ID", "")
    bot_id = guard_values.get("CUTOVER_BOT_TELEGRAM_ID", "")
    target_bot_hash = guard_values.get("CUTOVER_BOT_TOKEN_SHA256", "").lower()
    production_bot_hash = guard_values.get(
        "PRODUCTION_BOT_TOKEN_SHA256", ""
    ).lower()
    remnawave_key_hash = guard_values.get(
        "PRODUCTION_REMNAWAVE_API_KEY_SHA256", ""
    ).lower()
    evidence_hash = guard_values.get("CUTOVER_EVIDENCE_SHA256", "").lower()

    if not _valid_uuid4(cutover_id):
        errors.append("CUTOVER_ID must be a canonical UUID4")
    if not bot_id.isdecimal() or bot_id.startswith("0"):
        errors.append("CUTOVER_BOT_TELEGRAM_ID must be a numeric Telegram bot ID")

    fingerprints = {
        "CUTOVER_BOT_TOKEN_SHA256": target_bot_hash,
        "PRODUCTION_BOT_TOKEN_SHA256": production_bot_hash,
        "PRODUCTION_REMNAWAVE_API_KEY_SHA256": remnawave_key_hash,
        "CUTOVER_EVIDENCE_SHA256": evidence_hash,
    }
    for name, fingerprint in fingerprints.items():
        if not _is_sha256(fingerprint):
            errors.append(f"{name} must be a lowercase SHA-256 fingerprint")

    if _is_sha256(target_bot_hash) and _is_sha256(production_bot_hash):
        if not _same(target_bot_hash, production_bot_hash):
            errors.append("target and production bot fingerprints must match")

    expected_confirmation = f"I_CONFIRM_CONTROLLED_CUTOVER_{cutover_id}_{bot_id}"
    if guard_values.get("CUTOVER_CONFIRMATION", "") != expected_confirmation:
        errors.append("CUTOVER_CONFIRMATION must exactly confirm the cutover and bot ID")

    token = values.get("BOT_TOKEN", "")
    token_match = BOT_TOKEN_PATTERN.fullmatch(token)
    if token_match is None:
        errors.append("BOT_TOKEN must have the expected Telegram bot token format")
    else:
        if bot_id.isdecimal() and token_match.group("bot_id") != bot_id:
            errors.append("BOT_TOKEN numeric ID does not match CUTOVER_BOT_TELEGRAM_ID")
        actual_bot_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if _is_sha256(target_bot_hash) and not _same(actual_bot_hash, target_bot_hash):
            errors.append("BOT_TOKEN does not match the approved production fingerprint")

    api_key = values.get("REMNAWAVE_API_KEY", "")
    if api_key:
        actual_key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        if _is_sha256(remnawave_key_hash) and not _same(
            actual_key_hash, remnawave_key_hash
        ):
            errors.append("REMNAWAVE_API_KEY does not match the approved production fingerprint")

    actual_evidence_hash = hashlib.sha256(evidence_bytes).hexdigest()
    if _is_sha256(evidence_hash) and not _same(actual_evidence_hash, evidence_hash):
        errors.append("cutover evidence fingerprint does not match the guard")

    if evidence.get("schema_version") != 1:
        errors.append("evidence schema_version must be 1")
    if evidence.get("cutover_id") != cutover_id:
        errors.append("evidence cutover ID does not match the guard")
    if evidence.get("bot_telegram_id") != bot_id:
        errors.append("evidence bot Telegram ID does not match the guard")
    if evidence.get("bot_token_sha256") != target_bot_hash:
        errors.append("evidence bot token fingerprint does not match the guard")
    if evidence.get("remnawave_api_key_sha256") != remnawave_key_hash:
        errors.append("evidence Remnawave API key fingerprint does not match the guard")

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
                errors.append("evidence is stale; generate a fresh consumer-state check")

    checks = evidence.get("checks")
    seen: dict[str, int] = {}
    statuses: dict[str, object] = {}
    if not isinstance(checks, list):
        errors.append("evidence checks must be a list")
    else:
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

        required_set = set(REQUIRED_EVIDENCE_CHECKS)
        for name in sorted(set(seen) - required_set):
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate a fail-closed Bedolaga maintenance cutover"
    )
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--guard-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--mode", choices=("maintenance-cutover",), required=True)
    args = parser.parse_args()

    try:
        evidence, evidence_bytes = parse_evidence(args.evidence_file)
        errors = validate_cutover(
            parse_env(args.env_file),
            parse_env(args.guard_file),
            evidence,
            evidence_bytes,
            datetime.now(UTC),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        errors = ["cutover configuration or evidence could not be read safely"]

    if errors:
        print("Bedolaga maintenance cutover preflight failed:")
        for error in errors:
            print(f"- {error}")
        return 1

    print("Bedolaga maintenance cutover preflight passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
