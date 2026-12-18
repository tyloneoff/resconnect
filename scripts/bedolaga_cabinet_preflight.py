from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit


MAX_CONTROL_PAYMENT_AGE = timedelta(hours=24)
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
RUNTIME_IMAGE_ID_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
RUNTIME_VOLUME_NAME_PATTERN = re.compile(
    r"^res-connect-bedolaga-cabinet-runtime-v2-"
    r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{7,40}$"
)
PLACEHOLDER_MARKERS = (
    "replace-with",
    "change-me",
    "example",
    "placeholder",
    "your_",
)
RUNTIME_POLICY_FILENAMES = {
    "Dockerfile.cabinet-gate",
    "Dockerfile.cabinet-source-offer",
    "bedolaga_build_source_offer.py",
    "bedolaga_cabinet_entrypoint.py",
    "bedolaga_cabinet_preflight.py",
    "bedolaga_cabinet_runtime.py",
    "bedolaga_verify_source_lock.py",
    "cabinet-checkout-schema.sql",
    "docker-compose.cabinet.bootstrap.yml",
    "docker-compose.cabinet.yml",
    "root-Caddyfile",
    "root-docker-compose.yml",
    "source-lock.json",
}
SEALED_RUNTIME_MANIFEST = ".res-connect-activation-seal.json"

EXACT_VALUES = {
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
    # The downstream launcher constructs a narrow FastAPI app itself. Enabling
    # upstream WEB_API_ENABLED would mount the full administrative API, including
    # Remnawave mutation routes that are outside the checkout boundary.
    "WEB_API_ENABLED": "false",
    "WEB_API_HOST": "0.0.0.0",
    "WEB_API_PORT": "8080",
    "WEB_API_ALLOWED_ORIGINS": "https://vpn.example.com",
    "WEB_API_DOCS_ENABLED": "false",
    "PLATEGA_ENABLED": "true",
    "PLATEGA_BASE_URL": "https://app.platega.io",
    "PLATEGA_API_VERSION": "v1",
    "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
    "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
    "PLATEGA_WEBHOOK_PATH": "/platega-webhook",
    "PLATEGA_ACTIVE_METHODS": "2,11,13",
    "PLATEGA_CURRENCY": "RUB",
    "PLATEGA_MIN_AMOUNT_KOPEKS": "100",
    "PLATEGA_MAX_AMOUNT_KOPEKS": "100000000",
    # The checkout process is deliberately unable to create a Telegram client.
    # BOT_USERNAME is display-only; the raw production token does not belong in
    # this service's environment.
    "BOT_TOKEN": "",
    "BOT_USERNAME": "example_vpn_bot",
    "ADMIN_IDS": "",
    "ADMIN_NOTIFICATIONS_ENABLED": "false",
    "BOT_RUN_MODE": "polling",
    "TELEGRAM_API_URL": "",
    "PROXY_URL": "",
    "NALOGO_PROXY_URL": "",
    "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
    "REMNAWAVE_AUTH_TYPE": "api_key",
    "REMNAWAVE_PROTECTED_SQUAD_NAME": "old-users",
    "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
    "REMNAWAVE_USER_DELETE_MODE": "disable",
    "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
    "REMNAWAVE_WEBHOOK_ENABLED": "false",
    "DATABASE_MODE": "postgresql",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "bedolaga_production",
    "POSTGRES_USER": "bedolaga_production",
    "CABINET_POSTGRES_VOLUME_NAME": (
        "res-connect-checkout-bootstrap_checkout_bootstrap_postgres"
    ),
    "REDIS_URL": "redis://redis:6379/0",
    # Multi-tariff mode creates a new panel identity for a new subscription
    # instead of the legacy single-user lookup-by-email/update path. This flag
    # is necessary but not sufficient: a reviewed create-only sink policy is
    # still required and is bound into the evidence below.
    "MULTI_TARIFF_ENABLED": "true",
    "RESET_DEVICES_ON_RENEWAL": "false",
    "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
    "WEBHOOK_NOTIFY_USER_ENABLED": "false",
    "USER_ACTION_LOG_ENABLED": "false",
    "MENU_LAYOUT_ENABLED": "false",
    "CHECKOUT_MAX_EXTRA_DEVICES": "8",
    "DEVICE_ADDONS_ENABLED": "false",
    # A candidate-only allowlist is cleared before the public reviewed runtime
    # starts. The candidate collection procedure is documented separately.
    "CHECKOUT_CONTROL_TELEGRAM_IDS": "",
    # Trial provisioning requires its own later real-world evidence exercise.
    "TRIALS_ENABLED": "false",
}

SECRET_MIN_LENGTHS = {
    "POSTGRES_PASSWORD": 32,
    "REMNAWAVE_API_KEY": 32,
    "CABINET_JWT_SECRET": 48,
    "PLATEGA_MERCHANT_ID": 8,
    "PLATEGA_SECRET": 32,
    "CHECKOUT_STABLE_USER_SECRET": 48,
    "CHECKOUT_TOKEN_HASH_SECRET": 48,
    "CHECKOUT_AUTH_SECRET": 48,
    "RES_CONNECT_EVENT_SECRET": 48,
    "REMNAWAVE_CREATE_OWNERSHIP_SECRET": 48,
}

EVIDENCE_KEYS = {
    "schema_version",
    "provider",
    "status",
    "observed_at",
    "transaction_reference_hmac_sha256",
    "amount_kopeks",
    "currency",
    "checkout_slug",
    "cabinet_origin",
    "return_url",
    "failed_url",
    "webhook_status",
    "source_offer_status",
    "source_offer_sha256",
    "source_offer_size_bytes",
    "source_offer_commit",
    "source_offer_license",
    "source_offer_notice_present",
    "runtime_image_id",
    "period_days",
    "dns",
    "tariff_contract",
    "callback_idempotency",
    "provider_contract",
    "commercial_policy",
    "payment_exercise",
    "exercise_side_effects",
}

DNS_EVIDENCE_KEYS = {"hostname", "status", "a_records"}
TARIFF_EVIDENCE_KEYS = {
    "landing_active",
    "tariff_count",
    "period_prices_kopeks",
    "device_limit",
    "extra_device_price_kopeks",
    "currency",
    "payment_method",
}
CALLBACK_EVIDENCE_KEYS = {
    "authenticated",
    "delivery_attempts",
    "successful_responses",
    "provider_payment_rows",
    "guest_purchase_rows",
    "fulfillment_count",
}
PROVIDER_CONTRACT_EVIDENCE_KEYS = {
    "request_auth_headers_verified",
    "callback_auth_headers_verified",
    "callback_url",
    "trusted_tls_certificate",
    "metadata_user_id",
    "chargeback_status",
}
COMMERCIAL_POLICY_EVIDENCE_KEYS = {
    "status",
    "mode",
    "protected_marker",
    "protected_squad_uuid",
    "artifact_sha256",
    "allowed_remnawave_sinks",
}
PAYMENT_EXERCISE_EVIDENCE_KEYS = {
    "commitment_scheme",
    "base_reference_hmac_sha256",
    "renewal_reference_hmac_sha256",
    "device_addon_reference_hmac_sha256",
    "base_amount_kopeks",
    "renewal_amount_kopeks",
    "device_addon_amount_kopeks",
    "base_period_days",
    "renewal_period_days",
    "device_addon_count",
    "base_confirmed",
    "base_replay_idempotent",
    "renewal_confirmed",
    "renewal_replay_idempotent",
    "device_addon_confirmed",
    "device_addon_replay_idempotent",
    "device_addon_chargeback_confirmed",
    "renewal_chargeback_confirmed",
    "base_chargeback_confirmed",
    "protected_user_unchanged",
    "protected_snapshot_before_sha256",
    "protected_snapshot_after_sha256",
    "protected_user_targeted_mutation_calls",
    "final_applying_rows",
    "final_chargeback_rows",
}
EXERCISE_SIDE_EFFECT_EVIDENCE_KEYS = {
    "telegram_api_calls",
    "background_tasks_started",
    "provider_payment_rows",
    "guest_purchase_rows",
    "remnawave_post_user_calls",
    "remnawave_patch_user_calls",
    "remnawave_delete_user_calls",
}

ALLOWED_REMNAWAVE_SINKS = [
    "POST /api/users:create-owned-commercial",
    "POST /api/users:create-owned-trial-when-separately-enabled",
    "PATCH /api/users:renew-owned-entitlement",
    "PATCH /api/users:set-owned-device-limit",
    "PATCH /api/users:disable-owned-entitlement",
]


def parse_env_bytes(environment_bytes: bytes) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in environment_bytes.decode("utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in values:
            raise ValueError("env file contains an empty or duplicate key")
        values[key] = value.strip().strip('"').strip("'")
    return values


def parse_env(path: Path) -> dict[str, str]:
    return parse_env_bytes(path.read_bytes())


def parse_evidence(path: Path) -> tuple[dict[str, object], bytes]:
    evidence_bytes = path.read_bytes()
    parsed: Any = json.loads(evidence_bytes.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("control-payment evidence root must be an object")
    return parsed, evidence_bytes


def load_runtime_policy_files(paths: Sequence[Path | str]) -> dict[str, bytes]:
    """Load each approved overlay file exactly once.

    The returned bytes are used both for the evidence digest and for the sealed
    runtime snapshot.  Reusing one in-memory copy closes the check/use race that
    would exist if the gate hashed a bind mount and the API later executed it.
    """

    by_name: dict[str, Path] = {}
    for raw_path in paths:
        raw_value = os.fspath(raw_path)
        if "=" in raw_value:
            name, raw_value = raw_value.split("=", 1)
            if not name or not raw_value:
                raise ValueError("runtime policy alias must be NAME=PATH")
        else:
            name = Path(raw_value).name
        path = Path(raw_value)
        if name in by_name:
            raise ValueError("runtime policy contains a duplicate filename")
        if name not in RUNTIME_POLICY_FILENAMES:
            raise ValueError("runtime policy contains an unexpected file")
        if path.is_symlink() or not path.is_file():
            raise OSError("runtime policy files must be regular files")
        by_name[name] = path
    if set(by_name) != RUNTIME_POLICY_FILENAMES:
        raise ValueError("runtime policy file set is incomplete")

    contents: dict[str, bytes] = {}
    for name, path in by_name.items():
        content = path.read_bytes()
        if not content:
            raise ValueError("runtime policy files must not be empty")
        contents[name] = content
    return contents


def build_runtime_policy_artifact_from_contents(contents: Mapping[str, bytes]) -> bytes:
    if set(contents) != RUNTIME_POLICY_FILENAMES:
        raise ValueError("runtime policy file set is incomplete")

    entries: list[dict[str, object]] = []
    for name in sorted(contents):
        content = contents[name]
        if not content:
            raise ValueError("runtime policy files must not be empty")
        entries.append(
            {
                "name": name,
                "sha256": hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }
        )
    return (
        json.dumps(
            {"schema_version": 1, "files": entries},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def build_runtime_policy_artifact(paths: Sequence[Path | str]) -> bytes:
    """Build the canonical hash input for every security-relevant overlay file."""

    return build_runtime_policy_artifact_from_contents(load_runtime_policy_files(paths))


def _activation_seal_bytes(
    contents: Mapping[str, bytes],
    evidence_bytes: bytes,
    environment_bytes: bytes,
) -> bytes:
    policy_artifact = build_runtime_policy_artifact_from_contents(contents)
    return (
        json.dumps(
            {
                "schema_version": 2,
                "evidence_sha256": hashlib.sha256(evidence_bytes).hexdigest(),
                "environment_sha256": hashlib.sha256(environment_bytes).hexdigest(),
                "runtime_policy_sha256": hashlib.sha256(policy_artifact).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def write_verified_runtime(
    output_dir: Path,
    contents: Mapping[str, bytes],
    evidence_bytes: bytes,
    environment_bytes: bytes,
) -> None:
    """Seal the already-verified bytes for API/schema consumers.

    ``output_dir`` is a dedicated named volume.  It may contain only the exact
    policy set, which also prevents Python startup hooks such as
    ``sitecustomize.py`` from being smuggled into the API's import path.
    """

    if set(contents) != RUNTIME_POLICY_FILENAMES:
        raise ValueError("verified runtime file set is incomplete")
    if output_dir.is_symlink() or not output_dir.is_dir():
        raise OSError("verified runtime output must be an existing directory")

    # Activation is create-once. A later gate invocation may verify this seal,
    # but it may never silently replace it with a different policy/evidence
    # pair. A new release therefore needs a new empty runtime volume.
    if any(output_dir.iterdir()):
        raise ValueError("verified runtime output must be empty for activation")
    output_dir.chmod(0o700)

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    sealed_contents = dict(contents)
    sealed_contents[SEALED_RUNTIME_MANIFEST] = _activation_seal_bytes(
        contents,
        evidence_bytes,
        environment_bytes,
    )
    for name in sorted(sealed_contents):
        target = output_dir / name
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
            0o600,
        )
        try:
            with os.fdopen(descriptor, "wb", closefd=True) as output:
                output.write(sealed_contents[name])
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
        target.chmod(0o444)

    # Re-read the sealed files before publishing a successful gate exit.
    verify_verified_runtime(output_dir, contents, evidence_bytes, environment_bytes)
    output_dir.chmod(0o555)


def verify_verified_runtime(
    output_dir: Path,
    contents: Mapping[str, bytes],
    evidence_bytes: bytes,
    environment_bytes: bytes,
) -> None:
    if set(contents) != RUNTIME_POLICY_FILENAMES:
        raise ValueError("verified runtime file set is incomplete")
    if output_dir.is_symlink() or not output_dir.is_dir():
        raise OSError("verified runtime output must be an existing directory")
    entries = list(output_dir.iterdir())
    expected_names = RUNTIME_POLICY_FILENAMES | {SEALED_RUNTIME_MANIFEST}
    if {entry.name for entry in entries} != expected_names:
        raise ValueError("verified runtime output has an unexpected file set")
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        raise OSError("verified runtime targets must be regular files")
    sealed = load_runtime_policy_files(
        tuple(entry for entry in entries if entry.name in RUNTIME_POLICY_FILENAMES)
    )
    for name, expected in contents.items():
        if not hmac.compare_digest(sealed[name], expected):
            raise OSError("verified runtime snapshot differs from gated bytes")
    actual_manifest = (output_dir / SEALED_RUNTIME_MANIFEST).read_bytes()
    expected_manifest = _activation_seal_bytes(
        contents,
        evidence_bytes,
        environment_bytes,
    )
    if not hmac.compare_digest(actual_manifest, expected_manifest):
        raise OSError("verified runtime activation seal differs from gated evidence")


def _is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return not value or any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _parse_timestamp(value: object) -> datetime | None:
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


def _is_exact_https_url(value: str, expected: str) -> bool:
    if value != expected:
        return False
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
        and parsed.port is None
        and not parsed.query
        and not parsed.fragment
    )


def _require_exact_object_keys(
    errors: list[str],
    value: object,
    *,
    field: str,
    expected_keys: set[str],
) -> dict[str, object] | None:
    if not isinstance(value, dict):
        errors.append(f"control-payment evidence {field} must be an object")
        return None
    actual_keys = set(value)
    if actual_keys != expected_keys:
        missing = sorted(expected_keys - actual_keys)
        unknown = sorted(actual_keys - expected_keys)
        if missing:
            errors.append(
                f"control-payment evidence {field} is missing: " + ", ".join(missing)
            )
        if unknown:
            errors.append(
                f"control-payment evidence {field} has unknown fields: "
                + ", ".join(unknown)
            )
        return None
    return value


def validate_cabinet_stack(
    values: dict[str, str],
    evidence: dict[str, object],
    evidence_bytes: bytes,
    now: datetime,
    runtime_policy_bytes: bytes | None = None,
    source_offer_sha256: str | None = None,
    source_offer_size_bytes: int | None = None,
    *,
    allow_expired_evidence: bool = False,
) -> list[str]:
    """Validate the public Cabinet/Platega gate without logging secrets."""

    errors: list[str] = []
    now_utc = now.astimezone(UTC)

    for key, expected in EXACT_VALUES.items():
        actual = values.get(key, "")
        if actual != expected:
            errors.append(f"{key} must be {expected!r} for the public Cabinet contract")

    for key in (
        "CABINET_ORIGIN",
        "CABINET_SOURCE_OFFER_URL",
        "CABINET_URL",
        "CABINET_ALLOWED_ORIGINS",
        "WEB_API_ALLOWED_ORIGINS",
        "PLATEGA_BASE_URL",
        "PLATEGA_RETURN_URL",
        "PLATEGA_FAILED_URL",
        "REMNAWAVE_API_URL",
    ):
        expected = EXACT_VALUES[key]
        if values.get(key) and not _is_exact_https_url(values[key], expected):
            if not any(error.startswith(key) for error in errors):
                errors.append(f"{key} must be the exact approved HTTPS URL")

    runtime_image_id = values.get("CABINET_RUNTIME_IMAGE_ID", "")
    if RUNTIME_IMAGE_ID_PATTERN.fullmatch(runtime_image_id) is None:
        errors.append(
            "CABINET_RUNTIME_IMAGE_ID must be an immutable lowercase sha256 image ID"
        )

    runtime_volume_name = values.get("CABINET_VERIFIED_RUNTIME_VOLUME_NAME", "")
    if RUNTIME_VOLUME_NAME_PATTERN.fullmatch(runtime_volume_name) is None:
        errors.append(
            "CABINET_VERIFIED_RUNTIME_VOLUME_NAME must be a release-unique v2 UTC/commit name"
        )

    for key, minimum_length in SECRET_MIN_LENGTHS.items():
        value = values.get(key, "")
        if _is_placeholder(value) or len(value) < minimum_length:
            errors.append(
                f"{key} must be configured with a non-placeholder value of at least "
                f"{minimum_length} characters"
            )

    squad_values = [
        value.strip().lower()
        for value in values.get("REMNAWAVE_COMMERCIAL_SQUAD_UUIDS", "").split(",")
        if value.strip()
    ]
    if not squad_values or len(squad_values) != len(set(squad_values)):
        errors.append(
            "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS must contain one or more unique UUIDs"
        )
    else:
        for value in squad_values:
            try:
                parsed_uuid = uuid.UUID(value)
            except ValueError:
                errors.append(
                    "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS must contain canonical lowercase UUIDs"
                )
                break
            if str(parsed_uuid) != value:
                errors.append(
                    "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS must contain canonical lowercase UUIDs"
                )
                break

    protected_squad_uuid = values.get("REMNAWAVE_PROTECTED_SQUAD_UUID", "").lower()
    try:
        parsed_protected_uuid = uuid.UUID(protected_squad_uuid)
    except ValueError:
        errors.append(
            "REMNAWAVE_PROTECTED_SQUAD_UUID must be one canonical lowercase UUID"
        )
    else:
        if str(parsed_protected_uuid) != protected_squad_uuid:
            errors.append(
                "REMNAWAVE_PROTECTED_SQUAD_UUID must be one canonical lowercase UUID"
            )
        elif protected_squad_uuid in squad_values:
            errors.append(
                "REMNAWAVE_PROTECTED_SQUAD_UUID cannot be a commercial checkout squad"
            )

    evidence_hash = values.get("CONTROL_PAYMENT_EVIDENCE_SHA256", "").lower()
    if SHA256_PATTERN.fullmatch(evidence_hash) is None:
        errors.append(
            "CONTROL_PAYMENT_EVIDENCE_SHA256 must be a lowercase SHA-256 fingerprint"
        )
    else:
        actual_hash = hashlib.sha256(evidence_bytes).hexdigest()
        if not hmac.compare_digest(evidence_hash, actual_hash):
            errors.append("control-payment evidence fingerprint does not match")

    keys = set(evidence)
    if keys != EVIDENCE_KEYS:
        missing = sorted(EVIDENCE_KEYS - keys)
        unknown = sorted(keys - EVIDENCE_KEYS)
        if missing:
            errors.append("control-payment evidence is missing: " + ", ".join(missing))
        if unknown:
            errors.append("control-payment evidence has unknown fields: " + ", ".join(unknown))

    expected_evidence = {
        "schema_version": 2,
        "provider": "platega",
        "status": "paid",
        "currency": "RUB",
        "checkout_slug": "res-connect",
        "cabinet_origin": "https://vpn.example.com",
        "return_url": "https://vpn.example.com/payment/success",
        "failed_url": "https://vpn.example.com/payment/failed",
        "webhook_status": "processed",
        "source_offer_status": "verified",
        "source_offer_commit": "37713d07cffe02c65ae265afdb1091466247cbbf",
        "source_offer_license": "AGPL-3.0",
        "source_offer_notice_present": True,
        "runtime_image_id": runtime_image_id,
        "period_days": 3,
    }
    for key, expected in expected_evidence.items():
        if evidence.get(key) != expected:
            errors.append(
                f"control-payment evidence {key} must be {expected!r}"
            )

    observed_at = _parse_timestamp(evidence.get("observed_at"))
    if observed_at is None:
        errors.append("control-payment evidence observed_at must be timezone-aware ISO-8601")
    else:
        age = now_utc - observed_at
        if age < timedelta(0):
            errors.append("control-payment evidence observed_at cannot be in the future")
        elif age > MAX_CONTROL_PAYMENT_AGE and not allow_expired_evidence:
            errors.append("control-payment evidence must be no more than 24 hours old")

    transaction_hash = evidence.get("transaction_reference_hmac_sha256")
    if not isinstance(transaction_hash, str) or SHA256_PATTERN.fullmatch(
        transaction_hash
    ) is None:
        errors.append(
            "control-payment evidence transaction_reference_hmac_sha256 must be a lowercase HMAC-SHA-256 commitment"
        )

    evidence_source_hash = evidence.get("source_offer_sha256")
    if (
        not isinstance(evidence_source_hash, str)
        or SHA256_PATTERN.fullmatch(evidence_source_hash) is None
    ):
        errors.append(
            "control-payment evidence source_offer_sha256 must be a lowercase SHA-256"
        )
    elif source_offer_sha256 is None or not hmac.compare_digest(
        evidence_source_hash,
        source_offer_sha256,
    ):
        errors.append(
            "control-payment evidence source_offer_sha256 does not match the deterministic locked-source build"
        )
    if (
        not isinstance(evidence.get("source_offer_size_bytes"), int)
        or isinstance(evidence.get("source_offer_size_bytes"), bool)
        or evidence.get("source_offer_size_bytes") != source_offer_size_bytes
    ):
        errors.append(
            "control-payment evidence source_offer_size_bytes does not match the deterministic locked-source build"
        )

    amount = evidence.get("amount_kopeks")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount != 5900:
        errors.append(
            "control-payment evidence amount_kopeks must equal the 3-day control price (5900)"
        )

    dns = _require_exact_object_keys(
        errors,
        evidence.get("dns"),
        field="dns",
        expected_keys=DNS_EVIDENCE_KEYS,
    )
    if dns is not None:
        if dns.get("hostname") != "vpn.example.com":
            errors.append(
                "control-payment evidence dns hostname must be 'vpn.example.com'"
            )
        if dns.get("status") != "resolved":
            errors.append("control-payment evidence dns status must be 'resolved'")
        if dns.get("a_records") != ["192.0.2.10"]:
            errors.append(
                "control-payment evidence dns a_records must match the approved Cabinet host"
            )

    tariff = _require_exact_object_keys(
        errors,
        evidence.get("tariff_contract"),
        field="tariff_contract",
        expected_keys=TARIFF_EVIDENCE_KEYS,
    )
    if tariff is not None:
        expected_tariff = {
            "landing_active": True,
            "tariff_count": 1,
            "period_prices_kopeks": {"3": 5900, "30": 23900, "90": 67900},
            "device_limit": 2,
            "extra_device_price_kopeks": 4900,
            "currency": "RUB",
            "payment_method": "platega",
        }
        if tariff != expected_tariff:
            errors.append(
                "control-payment evidence tariff_contract must match the approved "
                "3/30/90-day prices and device contract"
            )

    callback = _require_exact_object_keys(
        errors,
        evidence.get("callback_idempotency"),
        field="callback_idempotency",
        expected_keys=CALLBACK_EVIDENCE_KEYS,
    )
    if callback is not None:
        if callback.get("authenticated") is not True:
            errors.append(
                "control-payment evidence callback_idempotency authenticated must be true"
            )
        delivery_attempts = callback.get("delivery_attempts")
        if (
            not isinstance(delivery_attempts, int)
            or isinstance(delivery_attempts, bool)
            or delivery_attempts < 2
        ):
            errors.append(
                "control-payment evidence callback_idempotency delivery_attempts must be at least 2"
            )
        expected_singletons = {
            "successful_responses": 2,
            "provider_payment_rows": 1,
            "guest_purchase_rows": 1,
            "fulfillment_count": 1,
        }
        for key, expected in expected_singletons.items():
            if callback.get(key) != expected:
                errors.append(
                    f"control-payment evidence callback_idempotency {key} must be {expected}"
                )

    provider_contract = _require_exact_object_keys(
        errors,
        evidence.get("provider_contract"),
        field="provider_contract",
        expected_keys=PROVIDER_CONTRACT_EVIDENCE_KEYS,
    )
    if provider_contract is not None:
        expected_provider_contract = {
            "request_auth_headers_verified": ["X-MerchantId", "X-Secret"],
            "callback_auth_headers_verified": ["X-MerchantId", "X-Secret"],
            "callback_url": "https://vpn.example.com/platega-webhook",
            "trusted_tls_certificate": True,
            # Use a stable opaque customer identifier, not an email address or
            # Telegram id, so Platega antifraud can correlate the payer without
            # receiving unnecessary personal data.
            "metadata_user_id": "sent-stable-opaque",
            "chargeback_status": "handled",
        }
        if provider_contract != expected_provider_contract:
            errors.append(
                "control-payment evidence provider_contract must prove the current "
                "Platega auth, HTTPS/TLS, metadata.userId, and CHARGEBACKED contract"
            )

    policy = _require_exact_object_keys(
        errors,
        evidence.get("commercial_policy"),
        field="commercial_policy",
        expected_keys=COMMERCIAL_POLICY_EVIDENCE_KEYS,
    )
    if policy is not None:
        expected_policy = {
            "status": "verified",
            "mode": "bounded-owned-entitlement-ledger",
            "protected_marker": "old-users",
            "protected_squad_uuid": protected_squad_uuid,
            "allowed_remnawave_sinks": ALLOWED_REMNAWAVE_SINKS,
        }
        for key, expected in expected_policy.items():
            if policy.get(key) != expected:
                errors.append(
                    f"control-payment evidence commercial_policy {key} must be {expected!r}"
                )
        artifact_hash = policy.get("artifact_sha256")
        if not isinstance(artifact_hash, str) or SHA256_PATTERN.fullmatch(
            artifact_hash
        ) is None:
            errors.append(
                "control-payment evidence commercial_policy artifact_sha256 must be a lowercase SHA-256"
            )
        elif runtime_policy_bytes is None or len(runtime_policy_bytes) < 128:
            errors.append(
                "the complete runtime commercial policy artifact must be supplied to the gate"
            )
        else:
            actual_policy_hash = hashlib.sha256(runtime_policy_bytes).hexdigest()
            if not hmac.compare_digest(artifact_hash, actual_policy_hash):
                errors.append(
                    "control-payment evidence commercial_policy artifact_sha256 does not match the runtime"
                )

    payment_exercise = _require_exact_object_keys(
        errors,
        evidence.get("payment_exercise"),
        field="payment_exercise",
        expected_keys=PAYMENT_EXERCISE_EVIDENCE_KEYS,
    )
    if payment_exercise is not None:
        if payment_exercise.get("commitment_scheme") != (
            "HMAC-SHA-256 with offline reviewer key and "
            "res-connect-cabinet-evidence-v2 domain prefix"
        ):
            errors.append(
                "control-payment evidence payment_exercise commitment_scheme is invalid"
            )
        reference_keys = (
            "base_reference_hmac_sha256",
            "renewal_reference_hmac_sha256",
            "device_addon_reference_hmac_sha256",
        )
        commitments = [payment_exercise.get(key) for key in reference_keys]
        if any(
            not isinstance(value, str) or SHA256_PATTERN.fullmatch(value) is None
            for value in commitments
        ) or len(set(commitments)) != len(commitments):
            errors.append(
                "control-payment evidence payment_exercise reference commitments must be unique lowercase HMAC-SHA-256 values"
            )
        elif not hmac.compare_digest(str(transaction_hash), str(commitments[0])):
            errors.append(
                "control-payment evidence transaction commitment must equal the base payment commitment"
            )
        expected_payment_shape = {
            "base_amount_kopeks": 5900,
            "renewal_amount_kopeks": 5900,
            "device_addon_amount_kopeks": 4900,
            "base_period_days": 3,
            "renewal_period_days": 3,
            "device_addon_count": 1,
        }
        for key, expected in expected_payment_shape.items():
            if payment_exercise.get(key) != expected:
                errors.append(
                    f"control-payment evidence payment_exercise {key} must be {expected}"
                )
        required_true = (
            "base_confirmed",
            "base_replay_idempotent",
            "renewal_confirmed",
            "renewal_replay_idempotent",
            "device_addon_confirmed",
            "device_addon_replay_idempotent",
            "device_addon_chargeback_confirmed",
            "renewal_chargeback_confirmed",
            "base_chargeback_confirmed",
            "protected_user_unchanged",
        )
        for key in required_true:
            if payment_exercise.get(key) is not True:
                errors.append(
                    f"control-payment evidence payment_exercise {key} must be true"
                )
        required_counts = {
            "protected_user_targeted_mutation_calls": 0,
            "final_applying_rows": 0,
            "final_chargeback_rows": 3,
        }
        for key, expected in required_counts.items():
            if payment_exercise.get(key) != expected:
                errors.append(
                    f"control-payment evidence payment_exercise {key} must be {expected}"
                )
        before_snapshot = payment_exercise.get("protected_snapshot_before_sha256")
        after_snapshot = payment_exercise.get("protected_snapshot_after_sha256")
        if (
            not isinstance(before_snapshot, str)
            or SHA256_PATTERN.fullmatch(before_snapshot) is None
            or not isinstance(after_snapshot, str)
            or SHA256_PATTERN.fullmatch(after_snapshot) is None
            or not hmac.compare_digest(before_snapshot, after_snapshot)
        ):
            errors.append(
                "control-payment evidence protected snapshots must be equal lowercase SHA-256 values"
            )

    side_effects = _require_exact_object_keys(
        errors,
        evidence.get("exercise_side_effects"),
        field="exercise_side_effects",
        expected_keys=EXERCISE_SIDE_EFFECT_EVIDENCE_KEYS,
    )
    if side_effects is not None:
        expected_side_effects = {
            "telegram_api_calls": 0,
            "background_tasks_started": 0,
            "provider_payment_rows": 3,
            "guest_purchase_rows": 3,
            "remnawave_post_user_calls": 1,
            "remnawave_patch_user_calls": 5,
            "remnawave_delete_user_calls": 0,
        }
        if side_effects != expected_side_effects:
            errors.append(
                "control-payment evidence exercise_side_effects must prove the exact "
                "three-payment bounded owned-user write trace and no DELETE calls"
            )

    return errors


def blocked_runtime_main(_argv: Sequence[str] | None = None) -> int:
    print(
        "BLOCKED: the legacy upstream Cabinet entrypoint is permanently disabled. "
        "Use bedolaga_cabinet_entrypoint.py only after the evidence and runtime-policy "
        "gates pass."
    )
    return 78


def _verify_sources(lock_path: Path) -> list[str]:
    try:
        from scripts.bedolaga_verify_source_lock import verify_source_lock
    except ModuleNotFoundError:
        from bedolaga_verify_source_lock import verify_source_lock
    return verify_source_lock(lock_path)


def _build_source_offer_fingerprint(lock_path: Path) -> tuple[str, int]:
    """Rebuild the public AGPL archive from the already-verified checkout."""

    try:
        from scripts.bedolaga_build_source_offer import build_source_offer
    except ModuleNotFoundError:
        from bedolaga_build_source_offer import build_source_offer

    parsed = json.loads(lock_path.read_text(encoding="utf-8"))
    sources = parsed.get("sources") if isinstance(parsed, dict) else None
    if not isinstance(sources, list):
        raise ValueError("source lock sources are invalid")
    cabinet_sources = [
        source
        for source in sources
        if isinstance(source, dict) and source.get("name") == "bedolaga-cabinet"
    ]
    if len(cabinet_sources) != 1:
        raise ValueError("source lock must contain exactly one Cabinet source")
    directory = cabinet_sources[0].get("directory")
    if not isinstance(directory, str) or not directory:
        raise ValueError("Cabinet source directory is invalid")
    relative = Path(directory)
    base = lock_path.parent.resolve()
    source = (base / relative).resolve()
    if relative.is_absolute() or relative.drive or not source.is_relative_to(base):
        raise ValueError("Cabinet source directory escapes the source root")

    with tempfile.TemporaryDirectory(prefix="cabinet-source-offer-") as temporary:
        output = Path(temporary) / "source-offer.tar.gz"
        build_source_offer(source, output)
        offer_bytes = output.read_bytes()
    return hashlib.sha256(offer_bytes).hexdigest(), len(offer_bytes)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail-closed gate for the RES Connect Cabinet/Platega scaffold."
    )
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--evidence-file", type=Path)
    parser.add_argument("--source-lock", type=Path)
    parser.add_argument("--runtime-policy", type=Path, action="append")
    parser.add_argument("--verified-runtime-dir", type=Path)
    parser.add_argument("--verify-sealed-runtime", action="store_true")
    parser.add_argument(
        "--activate-or-verify-sealed-runtime",
        action="store_true",
        help=(
            "activate an empty seal with fresh evidence, otherwise verify the "
            "existing exact seal and permit its expired activation evidence"
        ),
    )
    parser.add_argument("--blocked-runtime", action="store_true")
    args = parser.parse_args(argv)

    if args.blocked_runtime:
        return blocked_runtime_main([])

    if args.verify_sealed_runtime and args.activate_or_verify_sealed_runtime:
        parser.error(
            "--verify-sealed-runtime and --activate-or-verify-sealed-runtime "
            "are mutually exclusive"
        )

    if (
        not args.env_file
        or not args.evidence_file
        or not args.source_lock
        or not args.runtime_policy
        or not args.verified_runtime_dir
    ):
        parser.error(
            "--env-file, --evidence-file, --source-lock, --runtime-policy and "
            "--verified-runtime-dir are required"
        )

    errors: list[str] = []
    try:
        environment_bytes = args.env_file.read_bytes()
        values = parse_env_bytes(environment_bytes)
        evidence, evidence_bytes = parse_evidence(args.evidence_file)
        runtime_policy_files = load_runtime_policy_files(args.runtime_policy)
        runtime_policy_bytes = build_runtime_policy_artifact_from_contents(
            runtime_policy_files
        )
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: Cabinet gate inputs are unreadable: {type(exc).__name__}")
        return 1

    verify_existing_seal = args.verify_sealed_runtime
    if args.activate_or_verify_sealed_runtime:
        try:
            verify_existing_seal = any(args.verified_runtime_dir.iterdir())
        except OSError as exc:
            print(f"ERROR: verified runtime volume is unreadable: {type(exc).__name__}")
            return 1

    if verify_existing_seal:
        # Only an exact immutable activation seal may use old evidence on a
        # normal service restart. An empty/different seal fails before the age
        # exception is considered.
        try:
            verify_verified_runtime(
                args.verified_runtime_dir,
                runtime_policy_files,
                evidence_bytes,
                environment_bytes,
            )
        except (OSError, ValueError) as exc:
            print(
                "ERROR: verified runtime activation seal could not be verified: "
                f"{type(exc).__name__}"
            )
            return 1

    try:
        mounted_source_lock = args.source_lock.read_bytes()
    except OSError as exc:
        print(f"ERROR: source lock is unreadable: {type(exc).__name__}")
        return 1
    if not hmac.compare_digest(
        runtime_policy_files["source-lock.json"],
        mounted_source_lock,
    ):
        errors.append("mounted source lock differs from the reviewed runtime policy")
    errors.extend(_verify_sources(args.source_lock))
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    try:
        source_offer_sha256, source_offer_size_bytes = _build_source_offer_fingerprint(
            args.source_lock
        )
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        print(
            "ERROR: deterministic Cabinet source offer could not be rebuilt: "
            f"{type(exc).__name__}"
        )
        return 1

    errors.extend(
        validate_cabinet_stack(
            values,
            evidence,
            evidence_bytes,
            datetime.now(UTC),
            runtime_policy_bytes,
            source_offer_sha256,
            source_offer_size_bytes,
            allow_expired_evidence=verify_existing_seal,
        )
    )
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    try:
        if not verify_existing_seal:
            write_verified_runtime(
                args.verified_runtime_dir,
                runtime_policy_files,
                evidence_bytes,
                environment_bytes,
            )
    except (OSError, ValueError) as exc:
        print(f"ERROR: verified runtime snapshot could not be sealed: {type(exc).__name__}")
        return 1

    print(
        "Cabinet configuration, control-payment evidence, runtime policy and pinned "
        "sources verified for the narrow downstream checkout launcher."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
