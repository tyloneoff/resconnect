from __future__ import annotations

import argparse
import hashlib
import hmac
import re
from pathlib import Path
from urllib.parse import urlparse


REQUIRED_VALUES = {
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

PLACEHOLDER_MARKERS = ("replace-with", "example", "your_")
PRODUCTION_REMNAWAVE_HOSTS = {"admin.vpn.example.com", "legacy-admin.vpn.example.com"}
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
BOT_TOKEN_PATTERN = re.compile(r"^(?P<bot_id>[1-9][0-9]{4,}):(?P<secret>[A-Za-z0-9_-]{20,})$")
IDENTITY_CONFIRMATION_PREFIX = "I_CONFIRM_DEDICATED_TEST_BOT_"


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def validate_bot_identity(values: dict[str, str], guard_values: dict[str, str]) -> list[str]:
    errors: list[str] = []
    token = values.get("BOT_TOKEN", "")
    token_match = BOT_TOKEN_PATTERN.fullmatch(token)
    shadow_bot_id = guard_values.get("SHADOW_BOT_TELEGRAM_ID", "")
    expected_hash = guard_values.get("SHADOW_BOT_TOKEN_SHA256", "").lower()
    forbidden_hash = guard_values.get("FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256", "").lower()
    confirmation = guard_values.get("SHADOW_BOT_IDENTITY_CONFIRMATION", "")

    if not shadow_bot_id.isdecimal() or shadow_bot_id.startswith("0"):
        errors.append("SHADOW_BOT_TELEGRAM_ID must be the dedicated test bot's numeric ID")

    if not SHA256_PATTERN.fullmatch(expected_hash):
        errors.append("SHADOW_BOT_TOKEN_SHA256 must be a lowercase SHA-256 fingerprint")

    if not SHA256_PATTERN.fullmatch(forbidden_hash):
        errors.append(
            "FORBIDDEN_PRODUCTION_BOT_TOKEN_SHA256 must be a lowercase SHA-256 fingerprint"
        )

    expected_confirmation = f"{IDENTITY_CONFIRMATION_PREFIX}{shadow_bot_id}"
    if confirmation != expected_confirmation:
        errors.append("SHADOW_BOT_IDENTITY_CONFIRMATION must explicitly confirm the test bot ID")

    if token_match is None:
        errors.append("BOT_TOKEN must have the expected Telegram bot token format")
        return errors

    if shadow_bot_id.isdecimal() and token_match.group("bot_id") != shadow_bot_id:
        errors.append("BOT_TOKEN numeric bot ID does not match SHADOW_BOT_TELEGRAM_ID")

    actual_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if SHA256_PATTERN.fullmatch(expected_hash) and not hmac.compare_digest(actual_hash, expected_hash):
        errors.append("BOT_TOKEN does not match SHADOW_BOT_TOKEN_SHA256")

    if SHA256_PATTERN.fullmatch(forbidden_hash) and hmac.compare_digest(actual_hash, forbidden_hash):
        errors.append("BOT_TOKEN matches the forbidden production bot fingerprint")

    if (
        SHA256_PATTERN.fullmatch(expected_hash)
        and SHA256_PATTERN.fullmatch(forbidden_hash)
        and hmac.compare_digest(expected_hash, forbidden_hash)
    ):
        errors.append("test and forbidden production bot fingerprints must differ")

    return errors


def validate_shadow_env(values: dict[str, str], guard_values: dict[str, str]) -> list[str]:
    errors: list[str] = []

    for key, expected in REQUIRED_VALUES.items():
        actual = values.get(key, "").lower()
        if actual != expected:
            errors.append(f"{key} must be {expected!r}, got {values.get(key)!r}")

    origins = values.get("WEB_API_ALLOWED_ORIGINS", "").strip()
    if not origins or origins == "*":
        errors.append("WEB_API_ALLOWED_ORIGINS must be an explicit non-wildcard origin")

    try:
        inactive_months = int(values.get("INACTIVE_USER_DELETE_MONTHS", "0"))
    except ValueError:
        inactive_months = 0
    if inactive_months < 120:
        errors.append("INACTIVE_USER_DELETE_MONTHS must be at least 120 in shadow mode")

    remnawave_url = values.get("REMNAWAVE_API_URL", "")
    remnawave_host = (urlparse(remnawave_url).hostname or "").lower()
    if remnawave_host in PRODUCTION_REMNAWAVE_HOSTS:
        errors.append("shadow mode must not target a production Remnawave host")

    for secret_name in ("BOT_TOKEN", "POSTGRES_PASSWORD", "REMNAWAVE_API_KEY", "WEB_API_DEFAULT_TOKEN"):
        value = values.get(secret_name, "")
        if not value or any(marker in value.lower() for marker in PLACEHOLDER_MARKERS):
            errors.append(f"{secret_name} is missing or still contains a placeholder")

    if values.get("WEB_API_DEFAULT_TOKEN", "") and len(values["WEB_API_DEFAULT_TOKEN"]) < 32:
        errors.append("WEB_API_DEFAULT_TOKEN must contain at least 32 characters")

    errors.extend(validate_bot_identity(values, guard_values))

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a Bedolaga shadow-mode env file")
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--guard-file", type=Path, required=True)
    args = parser.parse_args()

    errors = validate_shadow_env(parse_env(args.env_file), parse_env(args.guard_file))
    if errors:
        print("Bedolaga shadow preflight failed:")
        for error in errors:
            print(f"- {error}")
        return 1

    print(
        "Bedolaga shadow preflight passed; this validates shadow isolation only, "
        "not a production cutover."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
