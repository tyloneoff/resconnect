from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import importlib.util
import json
import os
import re
import sys
import tomllib
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import UUID, uuid4


SNAPSHOT_SCHEMA_VERSION = 1
SNAPSHOT_KIND = "res-connect-bedolaga-state"
GUARD_KIND = "res-connect-bedolaga-state-guard"
EXPECTED_SOURCE_DATABASE = "res_connect"
EXPECTED_TARGET_DATABASE = "bedolaga_canary"
EXPECTED_SOURCE_ALEMBIC_HEAD = "0c1f7a2e9d44"
EXPECTED_TARGET_ALEMBIC_HEAD = "0098"
EXPECTED_BEDOLAGA_VERSION = "3.65.1"
EXPECTED_BEDOLAGA_TAG = "v3.65.1"
EXPECTED_BEDOLAGA_COMMIT = "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a"
EXPECTED_MODELS_NORMALIZED_SHA256 = (
    "6efb7ce0d773686a4df3bb114a137ba99b840fb8d1c3872c75df29a98bd991c9"
)
EXPECTED_USERS = 7
EXPECTED_SUBSCRIPTIONS = 1
EXPECTED_MAPPINGS = 1
EXPECTED_PAYMENTS = 0
GIB = 1024**3
MAX_TELEGRAM_ID = 2**63 - 1
MAX_EXACT_FLOAT_INTEGER = 2**53
MAX_PANEL_ARTIFACT_BYTES = 1024 * 1024
MAX_SNAPSHOT_AGE_SECONDS = 15 * 60
MAX_PANEL_FETCH_EXPORT_AGE_SECONDS = 5 * 60
MAX_PANEL_FETCH_IMPORT_AGE_SECONDS = 15 * 60
MAX_CLOCK_SKEW_SECONDS = 60
IMPORT_LOCK_NAME = "res-connect-bedolaga-state-v1"
PANEL_FETCH_EVIDENCE_SCHEMA_VERSION = 1
PANEL_FETCH_EVIDENCE_KIND = "res-connect-remnawave-panel-get"

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
IDENTIFIER_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

SNAPSHOT_KEYS = {
    "schema_version",
    "kind",
    "transfer_id",
    "exported_at",
    "source",
    "target",
    "panel",
    "users",
    "subscriptions",
}
SOURCE_KEYS = {
    "database_name",
    "database_binding_sha256",
    "alembic_head",
    "counts",
}
SOURCE_COUNT_KEYS = {
    "users",
    "telegram_users",
    "subscriptions",
    "mappings",
    "payments",
}
TARGET_KEYS = {"database_name", "alembic_head", "bedolaga_version"}
PANEL_KEYS = {"artifact_sha256", "expected_squad_uuid"}
USER_KEYS = {
    "source_user_uuid",
    "bedolaga_user_id",
    "telegram_id",
    "source_status",
    "source_segment",
    "created_at",
}
SUBSCRIPTION_KEYS = {
    "source_subscription_uuid",
    "bedolaga_subscription_id",
    "source_user_uuid",
    "bedolaga_user_id",
    "source_status",
    "panel_status",
    "bedolaga_status",
    "is_trial",
    "starts_at",
    "source_expires_at",
    "expires_at",
    "device_limit",
    "traffic_limit_bytes",
    "traffic_limit_gib",
    "used_traffic_bytes",
    "source_used_traffic_bytes",
    "lifetime_used_traffic_bytes",
    "source_tariff_id",
    "remnawave_user_uuid",
    "remnawave_short_uuid",
    "remnawave_short_id",
    "subscription_url",
    "subscription_crypto_link",
    "connected_squads",
}
GUARD_KEYS = {
    "schema_version",
    "kind",
    "transfer_id",
    "snapshot_sha256",
    "snapshot_size_bytes",
    "source_database_binding_sha256",
    "source_alembic_head",
    "target_database_name",
    "target_alembic_head",
    "bedolaga_version",
    "panel_user_sha256",
    "expected_squad_uuid",
    "expected_counts",
}
PANEL_FETCH_EVIDENCE_KEYS = {
    "schema_version",
    "kind",
    "method",
    "fetched_at",
    "panel_user_sha256",
    "response_size_bytes",
}


class TransferError(RuntimeError):
    """A fail-closed error with a deliberately non-sensitive public message."""

    def __init__(self, code: str, public_message: str) -> None:
        self.code = code
        self.public_message = public_message
        super().__init__(public_message)


class ImportTarget(Protocol):
    @asynccontextmanager
    async def transaction(self) -> AsyncIterator["ImportTarget"]: ...

    async def acquire_cutover_lock(self) -> None: ...

    async def inspect_preflight(self) -> dict[str, Any]: ...

    async def insert_users(self, rows: list[dict[str, Any]]) -> None: ...

    async def insert_subscriptions(self, rows: list[dict[str, Any]]) -> None: ...

    async def synchronize_sequences(self) -> None: ...

    async def verify_import(
        self,
        expected_users: list[dict[str, Any]],
        expected_subscriptions: list[dict[str, Any]],
    ) -> None: ...


def canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and SHA256_PATTERN.fullmatch(value) is not None


def _canonical_uuid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None
    canonical = str(parsed)
    return canonical if value == canonical else None


def _canonical_uuid4(value: object) -> str | None:
    canonical = _canonical_uuid(value)
    if canonical is None:
        return None
    return canonical if UUID(canonical).version == 4 else None


def _aware_utc(value: object, *, code: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise TransferError(code, "A required timestamp is not timezone-aware.")
    return value.astimezone(UTC)


def _parse_timestamp(value: object, *, code: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise TransferError(code, "A required timestamp is invalid.")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise TransferError(code, "A required timestamp is invalid.") from exc
    if parsed.tzinfo is None:
        raise TransferError(code, "A required timestamp is not timezone-aware.")
    return parsed.astimezone(UTC)


def _format_timestamp(value: object, *, code: str) -> str:
    return (
        _aware_utc(value, code=code)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _positive_int(value: object, *, maximum: int | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return False
    return maximum is None or value <= maximum


def _nonnegative_int(value: object, *, maximum: int | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return False
    return maximum is None or value <= maximum


def _exact_int(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _require_exact_keys(
    value: object,
    expected: set[str],
    *,
    code: str = "schema-v1",
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != expected:
        raise TransferError(code, "The state-transfer document does not match schema v1.")
    return value


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TransferError("invalid-json", "A state-transfer document contains duplicate keys.")
        result[key] = value
    return result


def strict_json_loads(data: bytes, *, document_name: str) -> dict[str, Any]:
    try:
        parsed = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(
                ValueError("non-finite JSON number")
            ),
        )
    except TransferError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise TransferError(
            "invalid-json",
            f"The {document_name} document is not strict UTF-8 JSON.",
        ) from exc
    if not isinstance(parsed, dict):
        raise TransferError(
            "invalid-json", f"The {document_name} document root must be an object."
        )
    return parsed


def validate_panel_fetch_evidence(
    evidence: Mapping[str, Any],
    evidence_bytes: bytes,
    panel_user_bytes: bytes,
    *,
    expected_evidence_sha256: str,
    expected_panel_user_sha256: str,
    observed_at: datetime,
    max_age_seconds: int,
) -> dict[str, str]:
    """Bind a raw panel GET to a recent, immutable capture sidecar."""

    _require_exact_keys(
        evidence,
        PANEL_FETCH_EVIDENCE_KEYS,
        code="panel-fetch-evidence",
    )
    if canonical_json_bytes(evidence) != evidence_bytes:
        raise TransferError(
            "panel-fetch-evidence",
            "The panel fetch evidence is not canonical JSON.",
        )

    actual_evidence_sha256 = _sha256(evidence_bytes)
    actual_panel_sha256 = _sha256(panel_user_bytes)
    if (
        not _is_sha256(expected_evidence_sha256)
        or actual_evidence_sha256 != expected_evidence_sha256
        or not _is_sha256(expected_panel_user_sha256)
        or actual_panel_sha256 != expected_panel_user_sha256
        or evidence.get("panel_user_sha256") != actual_panel_sha256
    ):
        raise TransferError(
            "panel-fetch-evidence",
            "The panel GET body or its capture evidence does not match the approved SHA-256.",
        )

    if (
        evidence.get("schema_version") != PANEL_FETCH_EVIDENCE_SCHEMA_VERSION
        or evidence.get("kind") != PANEL_FETCH_EVIDENCE_KIND
        or evidence.get("method") != "GET"
        or evidence.get("response_size_bytes") != len(panel_user_bytes)
        or not panel_user_bytes
        or len(panel_user_bytes) > MAX_PANEL_ARTIFACT_BYTES
        or isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, int)
        or max_age_seconds <= 0
    ):
        raise TransferError(
            "panel-fetch-evidence",
            "The panel fetch evidence contract is invalid.",
        )

    fetched_at = _parse_timestamp(
        evidence.get("fetched_at"), code="panel-fetch-evidence"
    )
    _validate_panel_fetch_freshness(
        fetched_at,
        observed_at,
        max_age_seconds=max_age_seconds,
    )
    return {
        "evidence_sha256": actual_evidence_sha256,
        "fetched_at": _format_timestamp(fetched_at, code="panel-fetch-evidence"),
        "panel_user_sha256": actual_panel_sha256,
    }


def _validate_panel_fetch_freshness(
    fetched_at: datetime,
    observed_at: datetime,
    *,
    max_age_seconds: int,
) -> None:
    current_time = _aware_utc(observed_at, code="panel-fetch-evidence")
    capture_time = _aware_utc(fetched_at, code="panel-fetch-evidence")
    age_seconds = (current_time - capture_time).total_seconds()
    if age_seconds < -MAX_CLOCK_SKEW_SECONDS or age_seconds > max_age_seconds:
        raise TransferError(
            "panel-fetch-freshness",
            "The panel GET artifact is outside the approved freshness window.",
        )


def _canonicalize_legacy_unlimited_traffic(
    source: Mapping[str, Any],
) -> Mapping[str, Any]:
    subscriptions = source.get("subscriptions")
    if not isinstance(subscriptions, list) or len(subscriptions) != 1:
        return source
    subscription = subscriptions[0]
    if (
        not isinstance(subscription, Mapping)
        or subscription.get("traffic_limit_bytes") is not None
    ):
        return source

    # RES Connect treats both None and 0 as unlimited traffic, while
    # Remnawave and Bedolaga use the canonical integer 0. The signed panel
    # artifact must still independently report 0, so finite limits fail closed.
    normalized = deepcopy(dict(source))
    normalized_subscriptions = deepcopy(subscriptions)
    normalized_subscription = dict(normalized_subscriptions[0])
    normalized_subscription["traffic_limit_bytes"] = 0
    normalized_subscriptions[0] = normalized_subscription
    normalized["subscriptions"] = normalized_subscriptions
    return normalized


def _validate_source_rows(source: Mapping[str, Any]) -> None:
    if source.get("database_name") != EXPECTED_SOURCE_DATABASE:
        raise TransferError(
            "shared-database", "The export source is not the approved RES Connect database."
        )
    if not _is_sha256(source.get("database_binding_sha256")):
        raise TransferError("source-database", "The source database binding is invalid.")
    if source.get("alembic_versions") != [EXPECTED_SOURCE_ALEMBIC_HEAD]:
        raise TransferError(
            "source-alembic", "The RES Connect database migration head is not approved."
        )

    if source.get("payments_total") != EXPECTED_PAYMENTS:
        raise TransferError(
            "source-payments", "The RES Connect source must contain exactly zero payments."
        )

    users = source.get("users")
    subscriptions = source.get("subscriptions")
    mappings = source.get("mappings")
    exact_counts = (
        source.get("users_total") == EXPECTED_USERS
        and source.get("telegram_users_total") == EXPECTED_USERS
        and isinstance(users, list)
        and len(users) == EXPECTED_USERS
        and isinstance(subscriptions, list)
        and len(subscriptions) == EXPECTED_SUBSCRIPTIONS
        and isinstance(mappings, list)
        and len(mappings) == EXPECTED_MAPPINGS
    )
    if not exact_counts:
        raise TransferError(
            "source-counts",
            "The source must contain exactly seven Telegram users, one subscription, and one mapping.",
        )

    source_user_ids: set[str] = set()
    telegram_ids: set[int] = set()
    for user in users:
        if not isinstance(user, Mapping):
            raise TransferError("source-identity", "A source user identity is invalid.")
        source_id = _canonical_uuid(user.get("id"))
        telegram_id = user.get("telegram_id")
        if (
            source_id is None
            or source_id in source_user_ids
            or not _positive_int(telegram_id, maximum=MAX_TELEGRAM_ID)
            or telegram_id in telegram_ids
            or user.get("status") != "ACTIVE"
            or user.get("segment") != "COMMERCIAL"
        ):
            raise TransferError("source-identity", "A source user identity is invalid.")
        _aware_utc(user.get("created_at"), code="source-identity")
        source_user_ids.add(source_id)
        telegram_ids.add(telegram_id)

    subscription = subscriptions[0]
    if not isinstance(subscription, Mapping):
        raise TransferError("trial-state", "The source trial state is invalid.")
    subscription_id = _canonical_uuid(subscription.get("id"))
    owner_id = _canonical_uuid(subscription.get("user_id"))
    if subscription_id is None or owner_id not in source_user_ids:
        raise TransferError("source-identity", "The source subscription identity is invalid.")
    if subscription.get("status") != "TRIAL":
        raise TransferError("trial-state", "The only source subscription must remain a trial.")

    starts_at = _aware_utc(subscription.get("starts_at"), code="trial-state")
    expires_at = _aware_utc(subscription.get("expires_at"), code="trial-state")
    if starts_at > expires_at:
        raise TransferError("trial-state", "The source trial time range is invalid.")

    device_limit = subscription.get("device_limit")
    traffic_limit_bytes = subscription.get("traffic_limit_bytes")
    used_traffic_bytes = subscription.get("used_traffic_bytes")
    if (
        not _positive_int(device_limit)
        or not _nonnegative_int(traffic_limit_bytes, maximum=2**63 - 1)
        or not _nonnegative_int(used_traffic_bytes, maximum=2**63 - 1)
    ):
        raise TransferError("subscription-limit", "A source subscription limit is invalid.")
    if traffic_limit_bytes % GIB:
        raise TransferError(
            "fractional-gib",
            "The byte traffic limit is not an exact whole GiB value; rounding is forbidden.",
        )
    used_gib = used_traffic_bytes / GIB
    if used_traffic_bytes > MAX_EXACT_FLOAT_INTEGER or int(used_gib * GIB) != used_traffic_bytes:
        raise TransferError(
            "subscription-limit",
            "The used-traffic value cannot be represented exactly by the Bedolaga schema.",
        )

    mapping = mappings[0]
    if not isinstance(mapping, Mapping):
        raise TransferError("mapping-mismatch", "The Remnawave mapping is invalid.")
    if (
        _canonical_uuid(mapping.get("user_id")) != owner_id
        or _canonical_uuid(mapping.get("remnawave_user_uuid")) is None
        or mapping.get("segment") != "COMMERCIAL"
        or mapping.get("management_mode") != "managed"
    ):
        raise TransferError(
            "mapping-mismatch",
            "The sole managed Remnawave mapping must belong to the trial owner.",
        )


def _unwrap_panel_user(panel_document: Mapping[str, Any]) -> Mapping[str, Any]:
    candidate: object = panel_document.get("response", panel_document)
    if not isinstance(candidate, Mapping):
        raise TransferError(
            "panel-json", "The GET-only Remnawave artifact does not contain one user object."
        )
    return candidate


def _safe_subscription_url(value: object, *, short_uuid: str) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or short_uuid not in value
    ):
        return None
    return value


def _safe_crypto_link(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    parsed = urlparse(value)
    if (
        parsed.scheme not in {"happ", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    if parsed.scheme == "happ" and parsed.hostname not in {"crypt4", "crypt5"}:
        return None
    return value


def _panel_squad_uuids(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    normalized: list[str] = []
    for item in value:
        raw_uuid: object
        if isinstance(item, Mapping):
            raw_uuid = item.get("uuid")
        else:
            raw_uuid = item
        squad_uuid = _canonical_uuid(raw_uuid)
        if squad_uuid is None or squad_uuid in normalized:
            return None
        normalized.append(squad_uuid)
    return normalized


def _normalize_panel_user(
    source: Mapping[str, Any],
    panel_document: Mapping[str, Any],
    panel_user_bytes: bytes,
    *,
    expected_panel_user_sha256: str,
    expected_squad_uuid: str,
    observed_at: datetime,
) -> dict[str, Any]:
    if (
        type(panel_user_bytes) is not bytes
        or not panel_user_bytes
        or len(panel_user_bytes) > MAX_PANEL_ARTIFACT_BYTES
    ):
        raise TransferError(
            "panel-json", "The GET-only Remnawave artifact has an invalid size."
        )
    actual_hash = _sha256(panel_user_bytes)
    if (
        not _is_sha256(expected_panel_user_sha256)
        or actual_hash != expected_panel_user_sha256
    ):
        raise TransferError(
            "panel-binding",
            "The Remnawave GET artifact does not match the independently approved SHA-256.",
        )
    bound_panel_document = strict_json_loads(
        panel_user_bytes, document_name="panel user"
    )
    try:
        supplied_panel_bytes = canonical_json_bytes(panel_document)
    except (TypeError, ValueError) as exc:
        raise TransferError(
            "panel-json", "The GET-only Remnawave artifact is not strict JSON."
        ) from exc
    if canonical_json_bytes(bound_panel_document) != supplied_panel_bytes:
        raise TransferError(
            "panel-binding",
            "The parsed Remnawave user does not match the independently hashed artifact.",
        )
    approved_squad_uuid = _canonical_uuid(expected_squad_uuid)
    if approved_squad_uuid is None:
        raise TransferError("panel-squad", "The approved trial squad UUID is invalid.")

    panel_user = _unwrap_panel_user(bound_panel_document)
    subscription = source["subscriptions"][0]
    mapping = source["mappings"][0]
    owner = next(
        user for user in source["users"] if user["id"] == subscription["user_id"]
    )
    if (
        _canonical_uuid(panel_user.get("uuid")) != mapping["remnawave_user_uuid"]
        or panel_user.get("telegramId") != owner["telegram_id"]
    ):
        raise TransferError(
            "panel-identity", "The Remnawave GET user does not match the trial owner."
        )
    panel_status = panel_user.get("status")
    if not isinstance(panel_status, str) or panel_status not in {"ACTIVE", "EXPIRED"}:
        raise TransferError(
            "panel-state", "The Remnawave user state is not approved for transfer."
        )

    try:
        panel_expiry = _parse_timestamp(panel_user.get("expireAt"), code="panel-expiry")
    except TransferError as exc:
        raise TransferError("panel-expiry", "The Remnawave expiry is invalid.") from exc
    source_expiry = _aware_utc(subscription["expires_at"], code="trial-state")
    observation_time = _aware_utc(observed_at, code="transfer-time")
    if abs((panel_expiry - source_expiry).total_seconds()) > 60:
        raise TransferError(
            "panel-expiry",
            "The Remnawave and RES Connect trial expiries differ by over 60 seconds.",
        )
    panel_is_expired = panel_expiry <= observation_time
    source_is_expired = source_expiry <= observation_time
    if (
        (panel_status == "EXPIRED") != panel_is_expired
        or panel_is_expired != source_is_expired
    ):
        raise TransferError(
            "panel-state",
            "The Remnawave status and the audited trial expiry are inconsistent.",
        )

    traffic_limit = panel_user.get("trafficLimitBytes")
    traffic_data = panel_user.get("userTraffic")
    if (
        not _nonnegative_int(traffic_limit, maximum=2**63 - 1)
        or traffic_limit != subscription["traffic_limit_bytes"]
        or not isinstance(traffic_data, Mapping)
    ):
        raise TransferError(
            "panel-traffic", "The Remnawave traffic limit does not match RES Connect."
        )
    used_traffic = traffic_data.get("usedTrafficBytes")
    lifetime_traffic = traffic_data.get("lifetimeUsedTrafficBytes")
    if (
        not _nonnegative_int(used_traffic, maximum=MAX_EXACT_FLOAT_INTEGER)
        or not _nonnegative_int(lifetime_traffic, maximum=2**63 - 1)
        or used_traffic < subscription["used_traffic_bytes"]
        or lifetime_traffic < used_traffic
        or int((used_traffic / GIB) * GIB) != used_traffic
    ):
        raise TransferError(
            "panel-traffic", "The Remnawave used-traffic counters are invalid or stale."
        )
    if panel_user.get("hwidDeviceLimit") != subscription["device_limit"]:
        raise TransferError(
            "panel-device", "The Remnawave device limit does not match RES Connect."
        )

    squads = _panel_squad_uuids(panel_user.get("activeInternalSquads"))
    if squads != [approved_squad_uuid]:
        raise TransferError(
            "panel-squad", "The Remnawave user is not assigned only to the approved trial squad."
        )

    short_uuid = panel_user.get("shortUuid")
    if (
        not isinstance(short_uuid, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{6,64}", short_uuid) is None
    ):
        raise TransferError("panel-links", "The Remnawave short UUID is invalid.")
    subscription_url = _safe_subscription_url(
        panel_user.get("subscriptionUrl"), short_uuid=short_uuid
    )
    happ = panel_user.get("happ")
    crypto_candidates = [panel_user.get("subscriptionCryptoLink")]
    if isinstance(happ, Mapping):
        crypto_candidates.extend((happ.get("cryptoLink"), happ.get("crypto_link")))
    crypto_values = [value for value in crypto_candidates if value not in (None, "")]
    safe_crypto_values = [_safe_crypto_link(value) for value in crypto_values]
    crypto_candidates_are_valid = bool(safe_crypto_values) and all(
        value is not None for value in safe_crypto_values
    ) and len(set(safe_crypto_values)) == 1
    crypto_link = safe_crypto_values[0] if crypto_candidates_are_valid else None
    crypto_is_valid = crypto_link is not None or (
        panel_status == "EXPIRED" and not crypto_values
    )
    if subscription_url is None or not crypto_is_valid:
        raise TransferError(
            "panel-links", "The Remnawave subscription or crypto link is absent or unsafe."
        )

    return {
        "artifact_sha256": actual_hash,
        "expected_squad_uuid": approved_squad_uuid,
        "status": panel_status,
        "expires_at": panel_expiry,
        "used_traffic_bytes": used_traffic,
        "lifetime_used_traffic_bytes": lifetime_traffic,
        "remnawave_short_uuid": short_uuid,
        "subscription_url": subscription_url,
        "subscription_crypto_link": crypto_link,
        "connected_squads": squads,
    }


def build_snapshot(
    source: Mapping[str, Any],
    *,
    panel_user: Mapping[str, Any],
    panel_user_bytes: bytes,
    expected_panel_user_sha256: str,
    expected_squad_uuid: str,
    exported_at: datetime,
    transfer_id: str,
    target_database_name: str,
) -> dict[str, Any]:
    """Build the minimal, deterministic v1 transfer snapshot.

    Telegram IDs and UUIDs are required identities, but optional profile PII
    (names, usernames, email) is deliberately not selected or serialized.
    """

    source = _canonicalize_legacy_unlimited_traffic(source)
    _validate_source_rows(source)
    exported_at_utc = _aware_utc(exported_at, code="transfer-time")
    panel = _normalize_panel_user(
        source,
        panel_user,
        panel_user_bytes,
        expected_panel_user_sha256=expected_panel_user_sha256,
        expected_squad_uuid=expected_squad_uuid,
        observed_at=exported_at_utc,
    )
    if _canonical_uuid4(transfer_id) is None:
        raise TransferError("transfer-id", "The transfer ID must be a canonical UUID4.")
    if target_database_name != EXPECTED_TARGET_DATABASE:
        raise TransferError(
            "shared-database", "The target must use the dedicated Bedolaga database."
        )
    exported_at_text = _format_timestamp(exported_at_utc, code="transfer-time")

    raw_users = sorted(source["users"], key=lambda item: item["telegram_id"])
    users: list[dict[str, Any]] = []
    target_id_by_source: dict[str, int] = {}
    for target_id, raw_user in enumerate(raw_users, start=1):
        source_id = str(raw_user["id"])
        target_id_by_source[source_id] = target_id
        users.append(
            {
                "source_user_uuid": source_id,
                "bedolaga_user_id": target_id,
                "telegram_id": raw_user["telegram_id"],
                "source_status": "ACTIVE",
                "source_segment": "COMMERCIAL",
                "created_at": _format_timestamp(
                    raw_user["created_at"], code="source-identity"
                ),
            }
        )

    raw_subscription = source["subscriptions"][0]
    raw_mapping = source["mappings"][0]
    source_subscription_id = str(raw_subscription["id"])
    owner_source_id = str(raw_subscription["user_id"])
    traffic_limit_bytes = raw_subscription["traffic_limit_bytes"]
    short_id = hashlib.sha256(source_subscription_id.encode("ascii")).hexdigest()[:12]
    subscriptions = [
        {
            "source_subscription_uuid": source_subscription_id,
            "bedolaga_subscription_id": 1,
            "source_user_uuid": owner_source_id,
            "bedolaga_user_id": target_id_by_source[owner_source_id],
            "source_status": "TRIAL",
            "panel_status": panel["status"],
            # Upstream represents trial provenance independently through
            # is_trial. Preserve the panel's real access state so an expired
            # historical trial can never be resurrected during migration.
            "bedolaga_status": panel["status"].lower(),
            "is_trial": True,
            "starts_at": _format_timestamp(
                raw_subscription["starts_at"], code="trial-state"
            ),
            "source_expires_at": _format_timestamp(
                raw_subscription["expires_at"], code="trial-state"
            ),
            "expires_at": _format_timestamp(panel["expires_at"], code="panel-expiry"),
            "device_limit": raw_subscription["device_limit"],
            "traffic_limit_bytes": traffic_limit_bytes,
            "traffic_limit_gib": traffic_limit_bytes // GIB,
            "used_traffic_bytes": panel["used_traffic_bytes"],
            "source_used_traffic_bytes": raw_subscription["used_traffic_bytes"],
            "lifetime_used_traffic_bytes": panel["lifetime_used_traffic_bytes"],
            "source_tariff_id": raw_subscription.get("tariff_id"),
            "remnawave_user_uuid": raw_mapping["remnawave_user_uuid"],
            "remnawave_short_uuid": panel["remnawave_short_uuid"],
            "remnawave_short_id": short_id,
            "subscription_url": panel["subscription_url"],
            "subscription_crypto_link": panel["subscription_crypto_link"],
            "connected_squads": panel["connected_squads"],
        }
    ]

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "kind": SNAPSHOT_KIND,
        "transfer_id": transfer_id,
        "exported_at": exported_at_text,
        "source": {
            "database_name": EXPECTED_SOURCE_DATABASE,
            "database_binding_sha256": source["database_binding_sha256"],
            "alembic_head": EXPECTED_SOURCE_ALEMBIC_HEAD,
            "counts": {
                "users": EXPECTED_USERS,
                "telegram_users": EXPECTED_USERS,
                "subscriptions": EXPECTED_SUBSCRIPTIONS,
                "mappings": EXPECTED_MAPPINGS,
                "payments": EXPECTED_PAYMENTS,
            },
        },
        "target": {
            "database_name": target_database_name,
            "alembic_head": EXPECTED_TARGET_ALEMBIC_HEAD,
            "bedolaga_version": EXPECTED_BEDOLAGA_VERSION,
        },
        "panel": {
            "artifact_sha256": panel["artifact_sha256"],
            "expected_squad_uuid": panel["expected_squad_uuid"],
        },
        "users": users,
        "subscriptions": subscriptions,
    }


def build_guard(snapshot: Mapping[str, Any], snapshot_bytes: bytes) -> dict[str, Any]:
    source = snapshot.get("source")
    target = snapshot.get("target")
    panel = snapshot.get("panel")
    if (
        not isinstance(source, Mapping)
        or not isinstance(target, Mapping)
        or not isinstance(panel, Mapping)
    ):
        raise TransferError("schema-v1", "The snapshot cannot be guarded safely.")
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "kind": GUARD_KIND,
        "transfer_id": snapshot.get("transfer_id"),
        "snapshot_sha256": _sha256(snapshot_bytes),
        "snapshot_size_bytes": len(snapshot_bytes),
        "source_database_binding_sha256": source.get("database_binding_sha256"),
        "source_alembic_head": source.get("alembic_head"),
        "target_database_name": target.get("database_name"),
        "target_alembic_head": target.get("alembic_head"),
        "bedolaga_version": target.get("bedolaga_version"),
        "panel_user_sha256": panel.get("artifact_sha256"),
        "expected_squad_uuid": panel.get("expected_squad_uuid"),
        "expected_counts": deepcopy(source.get("counts")),
    }


def _validate_panel_against_snapshot(
    snapshot: Mapping[str, Any],
    panel_document: Mapping[str, Any],
    panel_user_bytes: bytes,
    *,
    expected_panel_user_sha256: str,
    expected_squad_uuid: str,
) -> None:
    subscription = snapshot["subscriptions"][0]
    synthetic_source = {
        "users": [
            {
                "id": user["source_user_uuid"],
                "telegram_id": user["telegram_id"],
            }
            for user in snapshot["users"]
        ],
        "subscriptions": [
            {
                "id": subscription["source_subscription_uuid"],
                "user_id": subscription["source_user_uuid"],
                "expires_at": _parse_timestamp(
                    subscription["source_expires_at"], code="schema-v1"
                ),
                "traffic_limit_bytes": subscription["traffic_limit_bytes"],
                "used_traffic_bytes": subscription["source_used_traffic_bytes"],
                "device_limit": subscription["device_limit"],
            }
        ],
        "mappings": [
            {
                "remnawave_user_uuid": subscription["remnawave_user_uuid"],
            }
        ],
    }
    normalized = _normalize_panel_user(
        synthetic_source,
        panel_document,
        panel_user_bytes,
        expected_panel_user_sha256=expected_panel_user_sha256,
        expected_squad_uuid=expected_squad_uuid,
        observed_at=_parse_timestamp(snapshot["exported_at"], code="schema-v1"),
    )
    panel_metadata = snapshot["panel"]
    if (
        normalized["artifact_sha256"] != panel_metadata["artifact_sha256"]
        or normalized["expected_squad_uuid"]
        != panel_metadata["expected_squad_uuid"]
        or normalized["status"] != subscription["panel_status"]
        or _format_timestamp(normalized["expires_at"], code="panel-expiry")
        != subscription["expires_at"]
        or normalized["used_traffic_bytes"] != subscription["used_traffic_bytes"]
        or normalized["lifetime_used_traffic_bytes"]
        != subscription["lifetime_used_traffic_bytes"]
        or normalized["remnawave_short_uuid"]
        != subscription["remnawave_short_uuid"]
        or normalized["subscription_url"] != subscription["subscription_url"]
        or normalized["subscription_crypto_link"]
        != subscription["subscription_crypto_link"]
        or normalized["connected_squads"] != subscription["connected_squads"]
    ):
        raise TransferError(
            "panel-binding", "The Remnawave GET artifact does not match the guarded snapshot."
        )


def _validate_snapshot_schema(snapshot: Mapping[str, Any]) -> None:
    _require_exact_keys(snapshot, SNAPSHOT_KEYS)
    source = _require_exact_keys(snapshot["source"], SOURCE_KEYS)
    target = _require_exact_keys(snapshot["target"], TARGET_KEYS)
    panel = _require_exact_keys(snapshot["panel"], PANEL_KEYS)
    counts = _require_exact_keys(source["counts"], SOURCE_COUNT_KEYS)

    if (
        not _exact_int(snapshot["schema_version"], SNAPSHOT_SCHEMA_VERSION)
        or snapshot["kind"] != SNAPSHOT_KIND
        or _canonical_uuid4(snapshot["transfer_id"]) is None
        or source["database_name"] != EXPECTED_SOURCE_DATABASE
        or not _is_sha256(source["database_binding_sha256"])
        or source["alembic_head"] != EXPECTED_SOURCE_ALEMBIC_HEAD
        or target
        != {
            "database_name": EXPECTED_TARGET_DATABASE,
            "alembic_head": EXPECTED_TARGET_ALEMBIC_HEAD,
            "bedolaga_version": EXPECTED_BEDOLAGA_VERSION,
        }
        or not _is_sha256(panel["artifact_sha256"])
        or _canonical_uuid(panel["expected_squad_uuid"]) is None
        or counts
        != {
            "users": EXPECTED_USERS,
            "telegram_users": EXPECTED_USERS,
            "subscriptions": EXPECTED_SUBSCRIPTIONS,
            "mappings": EXPECTED_MAPPINGS,
            "payments": EXPECTED_PAYMENTS,
        }
    ):
        raise TransferError("schema-v1", "The snapshot does not match the approved v1 contract.")
    if any(type(value) is not int for value in counts.values()):
        raise TransferError("schema-v1", "Snapshot counts must be JSON integers.")
    exported_at = _parse_timestamp(snapshot["exported_at"], code="schema-v1")

    users = snapshot["users"]
    subscriptions = snapshot["subscriptions"]
    if (
        not isinstance(users, list)
        or len(users) != EXPECTED_USERS
        or not isinstance(subscriptions, list)
        or len(subscriptions) != EXPECTED_SUBSCRIPTIONS
    ):
        raise TransferError("schema-v1", "The snapshot record counts are invalid.")

    source_ids: set[str] = set()
    telegram_ids: list[int] = []
    for expected_target_id, user_value in enumerate(users, start=1):
        user = _require_exact_keys(user_value, USER_KEYS)
        source_id = _canonical_uuid(user["source_user_uuid"])
        telegram_id = user["telegram_id"]
        if (
            source_id is None
            or source_id in source_ids
            or user["bedolaga_user_id"] != expected_target_id
            or not _positive_int(telegram_id, maximum=MAX_TELEGRAM_ID)
            or telegram_id in telegram_ids
            or user["source_status"] != "ACTIVE"
            or user["source_segment"] != "COMMERCIAL"
        ):
            raise TransferError("schema-v1", "A snapshot user identity is invalid.")
        _parse_timestamp(user["created_at"], code="schema-v1")
        source_ids.add(source_id)
        telegram_ids.append(telegram_id)
    if telegram_ids != sorted(telegram_ids):
        raise TransferError("schema-v1", "Snapshot user ordering is not deterministic.")

    subscription = _require_exact_keys(subscriptions[0], SUBSCRIPTION_KEYS)
    owner_source_id = _canonical_uuid(subscription["source_user_uuid"])
    owner = next(
        (user for user in users if user["source_user_uuid"] == owner_source_id), None
    )
    if (
        _canonical_uuid(subscription["source_subscription_uuid"]) is None
        or subscription["bedolaga_subscription_id"] != 1
        or owner is None
        or subscription["bedolaga_user_id"] != owner["bedolaga_user_id"]
        or subscription["source_status"] != "TRIAL"
        or not isinstance(subscription["panel_status"], str)
        or subscription["panel_status"] not in {"ACTIVE", "EXPIRED"}
        or subscription["bedolaga_status"]
        != subscription["panel_status"].lower()
        or subscription["is_trial"] is not True
        or _canonical_uuid(subscription["remnawave_user_uuid"]) is None
        or not isinstance(subscription["remnawave_short_id"], str)
        or re.fullmatch(r"[0-9a-f]{12}", subscription["remnawave_short_id"])
        is None
    ):
        raise TransferError("schema-v1", "The snapshot trial identity is invalid.")

    starts_at = _parse_timestamp(subscription["starts_at"], code="schema-v1")
    source_expires_at = _parse_timestamp(
        subscription["source_expires_at"], code="schema-v1"
    )
    expires_at = _parse_timestamp(subscription["expires_at"], code="schema-v1")
    if (
        starts_at > source_expires_at
        or starts_at > expires_at
        or abs((expires_at - source_expires_at).total_seconds()) > 60
        or (subscription["panel_status"] == "EXPIRED")
        != (expires_at <= exported_at)
        or (expires_at <= exported_at) != (source_expires_at <= exported_at)
    ):
        raise TransferError("schema-v1", "The snapshot trial time range is invalid.")

    limit_bytes = subscription["traffic_limit_bytes"]
    limit_gib = subscription["traffic_limit_gib"]
    used_bytes = subscription["used_traffic_bytes"]
    source_used_bytes = subscription["source_used_traffic_bytes"]
    lifetime_used_bytes = subscription["lifetime_used_traffic_bytes"]
    short_uuid = subscription["remnawave_short_uuid"]
    connected_squads = subscription["connected_squads"]
    crypto_link = subscription["subscription_crypto_link"]
    if (
        not _positive_int(subscription["device_limit"])
        or not _nonnegative_int(limit_bytes, maximum=2**63 - 1)
        or not _nonnegative_int(limit_gib)
        or limit_bytes != limit_gib * GIB
        or not _nonnegative_int(used_bytes, maximum=MAX_EXACT_FLOAT_INTEGER)
        or not _nonnegative_int(source_used_bytes, maximum=MAX_EXACT_FLOAT_INTEGER)
        or not _nonnegative_int(lifetime_used_bytes, maximum=2**63 - 1)
        or used_bytes < source_used_bytes
        or lifetime_used_bytes < used_bytes
        or int((used_bytes / GIB) * GIB) != used_bytes
        or (
            subscription["source_tariff_id"] is not None
            and not _positive_int(subscription["source_tariff_id"])
        )
    ):
        raise TransferError("schema-v1", "The snapshot trial limits are invalid.")
    if (
        not isinstance(short_uuid, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{6,64}", short_uuid) is None
        or _safe_subscription_url(
            subscription["subscription_url"], short_uuid=short_uuid
        )
        != subscription["subscription_url"]
        or not (
            (
                isinstance(crypto_link, str)
                and _safe_crypto_link(crypto_link) == crypto_link
            )
            or (crypto_link is None and subscription["panel_status"] == "EXPIRED")
        )
        or connected_squads != [panel["expected_squad_uuid"]]
    ):
        raise TransferError("schema-v1", "The snapshot panel links or squad are invalid.")


def _validate_snapshot_at(snapshot: Mapping[str, Any], observed_at: datetime) -> None:
    """Reject stale/replayed snapshots and state that changed before commit."""

    current_time = _aware_utc(observed_at, code="snapshot-freshness")
    exported_at = _parse_timestamp(snapshot["exported_at"], code="schema-v1")
    age_seconds = (current_time - exported_at).total_seconds()
    if (
        age_seconds < -MAX_CLOCK_SKEW_SECONDS
        or age_seconds > MAX_SNAPSHOT_AGE_SECONDS
    ):
        raise TransferError(
            "snapshot-freshness",
            "The guarded snapshot is outside the approved import-time window.",
        )

    subscription = snapshot["subscriptions"][0]
    expires_at = _parse_timestamp(subscription["expires_at"], code="schema-v1")
    expected_expired = subscription["panel_status"] == "EXPIRED"
    if expected_expired != (expires_at <= current_time):
        raise TransferError(
            "snapshot-state",
            "The guarded trial state changed before the import could commit.",
        )


def validate_transfer(
    snapshot: Mapping[str, Any],
    snapshot_bytes: bytes,
    guard: Mapping[str, Any],
    *,
    panel_user: Mapping[str, Any],
    panel_user_bytes: bytes,
    expected_panel_user_sha256: str,
    expected_squad_uuid: str,
    expected_snapshot_sha256: str,
    confirmed_transfer_id: str,
    validated_at: datetime,
) -> dict[str, Any]:
    _validate_snapshot_schema(snapshot)
    _require_exact_keys(guard, GUARD_KEYS)
    actual_hash = _sha256(snapshot_bytes)
    if (
        not _is_sha256(expected_snapshot_sha256)
        or guard["snapshot_sha256"] != actual_hash
        or expected_snapshot_sha256 != actual_hash
        or guard["snapshot_size_bytes"] != len(snapshot_bytes)
    ):
        raise TransferError(
            "snapshot-binding", "The snapshot does not match the independently approved SHA-256."
        )
    if canonical_json_bytes(snapshot) != snapshot_bytes:
        raise TransferError(
            "snapshot-canonical", "The snapshot bytes are not canonical schema-v1 JSON."
        )
    if (
        confirmed_transfer_id != snapshot["transfer_id"]
        or guard["transfer_id"] != snapshot["transfer_id"]
    ):
        raise TransferError(
            "transfer-confirmation", "The confirmed transfer ID does not match the snapshot."
        )

    source = snapshot["source"]
    target = snapshot["target"]
    panel = snapshot["panel"]
    guard_counts = _require_exact_keys(guard["expected_counts"], SOURCE_COUNT_KEYS)
    if (
        not _exact_int(guard["schema_version"], SNAPSHOT_SCHEMA_VERSION)
        or guard["kind"] != GUARD_KIND
        or _canonical_uuid4(guard["transfer_id"]) is None
        or not _is_sha256(guard["snapshot_sha256"])
        or type(guard["snapshot_size_bytes"]) is not int
        or guard["snapshot_size_bytes"] <= 0
        or any(type(value) is not int for value in guard_counts.values())
        or guard["source_database_binding_sha256"]
        != source["database_binding_sha256"]
        or guard["source_alembic_head"] != source["alembic_head"]
        or guard["target_database_name"] != target["database_name"]
        or guard["target_alembic_head"] != target["alembic_head"]
        or guard["bedolaga_version"] != target["bedolaga_version"]
        or guard["panel_user_sha256"] != panel["artifact_sha256"]
        or guard["expected_squad_uuid"] != panel["expected_squad_uuid"]
        or guard_counts != source["counts"]
    ):
        raise TransferError("snapshot-binding", "The guard does not match the snapshot metadata.")
    _validate_panel_against_snapshot(
        snapshot,
        panel_user,
        panel_user_bytes,
        expected_panel_user_sha256=expected_panel_user_sha256,
        expected_squad_uuid=expected_squad_uuid,
    )
    _validate_snapshot_at(snapshot, validated_at)
    return deepcopy(dict(snapshot))


def target_insert_payload(
    validated_snapshot: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    subscription = validated_snapshot["subscriptions"][0]
    owner_target_id = subscription["bedolaga_user_id"]
    remnawave_uuid = subscription["remnawave_user_uuid"]
    used_bytes = subscription["used_traffic_bytes"]
    users: list[dict[str, Any]] = []
    for user in validated_snapshot["users"]:
        created_at = _parse_timestamp(user["created_at"], code="schema-v1")
        is_owner = user["bedolaga_user_id"] == owner_target_id
        users.append(
            {
                "id": user["bedolaga_user_id"],
                "telegram_id": user["telegram_id"],
                "auth_type": "telegram",
                "username": None,
                "first_name": None,
                "last_name": None,
                "status": "active",
                "language": "ru",
                "balance_kopeks": 0,
                "used_promocodes": 0,
                "has_had_paid_subscription": False,
                "created_at": created_at,
                "updated_at": created_at,
                "last_activity": created_at,
                "remnawave_uuid": remnawave_uuid if is_owner else None,
                "lifetime_used_traffic_bytes": (
                    subscription["lifetime_used_traffic_bytes"] if is_owner else 0
                ),
                "notification_settings": {},
                "has_made_first_topup": False,
                "partner_status": "none",
            }
        )

    starts_at = _parse_timestamp(subscription["starts_at"], code="schema-v1")
    subscriptions = [
        {
            "id": subscription["bedolaga_subscription_id"],
            "user_id": owner_target_id,
            "status": subscription["bedolaga_status"],
            "is_trial": True,
            "start_date": starts_at,
            "end_date": _parse_timestamp(subscription["expires_at"], code="schema-v1"),
            "traffic_limit_gb": subscription["traffic_limit_gib"],
            "traffic_used_gb": used_bytes / GIB,
            "purchased_traffic_gb": 0,
            "subscription_url": subscription["subscription_url"],
            "subscription_crypto_link": subscription["subscription_crypto_link"],
            "device_limit": subscription["device_limit"],
            "modem_enabled": False,
            "connected_squads": subscription["connected_squads"],
            "autopay_enabled": False,
            "autopay_days_before": 3,
            "autopay_period_days": None,
            "created_at": starts_at,
            "updated_at": starts_at,
            "remnawave_short_uuid": subscription["remnawave_short_uuid"],
            "remnawave_uuid": remnawave_uuid,
            "remnawave_short_id": subscription["remnawave_short_id"],
            "tariff_id": None,
            "is_daily_paused": False,
        }
    ]
    return users, subscriptions


def validate_target_preflight(
    inspection: Mapping[str, Any], validated_snapshot: Mapping[str, Any]
) -> None:
    source = validated_snapshot["source"]
    target = validated_snapshot["target"]
    target_database_name = inspection.get("database_name")
    target_binding = inspection.get("database_binding_sha256")
    if (
        target_database_name == source["database_name"]
        or target_database_name != target["database_name"]
        or target_binding == source["database_binding_sha256"]
    ):
        raise TransferError(
            "shared-database",
            "The target is the RES Connect source or is not the dedicated Bedolaga database.",
        )
    if not _is_sha256(target_binding):
        raise TransferError("target-schema", "The target database binding is invalid.")
    if inspection.get("alembic_versions") != [EXPECTED_TARGET_ALEMBIC_HEAD]:
        raise TransferError(
            "target-alembic", "The Bedolaga target is not at the exact approved Alembic head."
        )
    if inspection.get("required_columns_ok") is not True:
        raise TransferError(
            "target-schema", "The Bedolaga target schema is not compatible with v3.65.1."
        )
    counts = inspection.get("table_counts")
    if (
        not isinstance(counts, Mapping)
        or not {"users", "subscriptions", "transactions"}.issubset(counts)
        or any(
            isinstance(value, bool) or not isinstance(value, int) or value != 0
            for value in counts.values()
        )
    ):
        raise TransferError(
            "target-not-fresh", "The Bedolaga database contains application data."
        )


async def run_import_transaction(
    target: ImportTarget,
    validated_snapshot: Mapping[str, Any],
    *,
    panel_fetched_at: datetime,
    clock: Callable[[], datetime] | None = None,
) -> None:
    current_time = clock or (lambda: datetime.now(UTC))
    users, subscriptions = target_insert_payload(validated_snapshot)
    async with target.transaction():
        await target.acquire_cutover_lock()
        inspection = await target.inspect_preflight()
        validate_target_preflight(inspection, validated_snapshot)
        post_lock_time = current_time()
        _validate_snapshot_at(validated_snapshot, post_lock_time)
        _validate_panel_fetch_freshness(
            panel_fetched_at,
            post_lock_time,
            max_age_seconds=MAX_PANEL_FETCH_IMPORT_AGE_SECONDS,
        )
        await target.insert_users(users)
        await target.insert_subscriptions(subscriptions)
        await target.synchronize_sequences()
        await target.verify_import(users, subscriptions)
        # This is the final application-level check before the context manager
        # commits. An ACTIVE trial that expired during DB work rolls back.
        precommit_time = current_time()
        _validate_snapshot_at(validated_snapshot, precommit_time)
        _validate_panel_fetch_freshness(
            panel_fetched_at,
            precommit_time,
            max_age_seconds=MAX_PANEL_FETCH_IMPORT_AGE_SECONDS,
        )


def _migration_heads(versions_directory: Path) -> list[str]:
    revisions: set[str] = set()
    ancestors: set[str] = set()
    try:
        paths = sorted(versions_directory.glob("*.py"))
    except OSError as exc:
        raise TransferError("vendor-pin", "The pinned Bedolaga migrations cannot be read.") from exc
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, SyntaxError) as exc:
            raise TransferError("vendor-pin", "The pinned Bedolaga migrations cannot be read.") from exc
        values: dict[str, Any] = {}
        for node in tree.body:
            target: ast.expr | None = None
            value_node: ast.expr | None = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value_node = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign):
                target, value_node = node.target, node.value
            if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"} and value_node is not None:
                try:
                    values[target.id] = ast.literal_eval(value_node)
                except (ValueError, TypeError):
                    pass
        revision = values.get("revision")
        if isinstance(revision, str):
            revisions.add(revision)
        down_revision = values.get("down_revision")
        if isinstance(down_revision, str):
            ancestors.add(down_revision)
        elif isinstance(down_revision, (tuple, list)):
            ancestors.update(item for item in down_revision if isinstance(item, str))
    return sorted(revisions - ancestors)


def _normalized_text_sha256(path: Path) -> str:
    try:
        text_value = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise TransferError("vendor-pin", "A pinned Bedolaga source file cannot be read.") from exc
    return _sha256(text_value.replace("\r\n", "\n").encode("utf-8"))


def inspect_vendor_tree(vendor_root: Path) -> dict[str, str]:
    """Verify the model/migration contract used by the importer without modifying vendor."""

    try:
        metadata = tomllib.loads((vendor_root / "pyproject.toml").read_text(encoding="utf-8"))
        version = metadata["project"]["version"]
        source_lock = json.loads(
            (vendor_root.parents[1] / "source-lock.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, KeyError, TypeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise TransferError("vendor-pin", "The pinned Bedolaga source metadata is invalid.") from exc

    source_entry = next(
        (
            item
            for item in source_lock.get("sources", [])
            if isinstance(item, Mapping)
            and item.get("name") == "remnawave-bedolaga-telegram-bot"
        ),
        None,
    )
    heads = _migration_heads(vendor_root / "migrations" / "alembic" / "versions")
    model_hash = _normalized_text_sha256(vendor_root / "app" / "database" / "models.py")
    if (
        version != EXPECTED_BEDOLAGA_VERSION
        or heads != [EXPECTED_TARGET_ALEMBIC_HEAD]
        or not isinstance(source_entry, Mapping)
        or source_entry.get("tag") != EXPECTED_BEDOLAGA_TAG
        or source_entry.get("commit") != EXPECTED_BEDOLAGA_COMMIT
        or model_hash != EXPECTED_MODELS_NORMALIZED_SHA256
    ):
        raise TransferError(
            "vendor-pin", "The Bedolaga source is not the exact approved v3.65.1 model contract."
        )
    return {
        "version": version,
        "alembic_head": heads[0],
        "commit": source_entry["commit"],
    }


def write_private_new_file(path: Path, data: bytes) -> None:
    if not path.parent.is_dir():
        raise TransferError("artifact-directory", "The artifact directory does not exist.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise TransferError(
            "artifact-exists", "A transfer artifact already exists; overwriting is forbidden."
        ) from exc
    except OSError as exc:
        raise TransferError("artifact-write", "A transfer artifact could not be created safely.") from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            path.chmod(0o600)
        except OSError:
            # Windows ACLs are enforced by the deployment directory; O_EXCL still
            # prevents accidental replacement. POSIX environments get mode 0600.
            if os.name != "nt":
                raise
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _dsn_from_environment(variable_name: str) -> str:
    if ENV_NAME_PATTERN.fullmatch(variable_name) is None:
        raise TransferError("dsn-env", "The database URL environment variable name is invalid.")
    value = os.environ.get(variable_name, "")
    if not value:
        raise TransferError("dsn-env", "The required database URL environment variable is absent.")
    return value


def _asyncpg_url(raw_url: str, *, expected_database: str) -> str:
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(raw_url)
    except Exception as exc:
        raise TransferError("database-url", "A database URL is invalid.") from exc
    if parsed.get_backend_name() != "postgresql" or parsed.database != expected_database:
        raise TransferError(
            "shared-database", "The database URL does not name the approved dedicated database."
        )
    return parsed.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False)


def _database_binding(identity: Mapping[str, Any]) -> str:
    safe_identity = {
        "database_name": identity.get("database_name"),
        "database_oid": identity.get("database_oid"),
        "server_address": identity.get("server_address"),
        "server_port": identity.get("server_port"),
    }
    return _sha256(canonical_json_bytes(safe_identity))


async def _read_database_identity(connection: Any) -> dict[str, Any]:
    from sqlalchemy import text

    result = await connection.execute(
        text(
            """
            SELECT current_database() AS database_name,
                   (SELECT oid::bigint FROM pg_database WHERE datname = current_database()) AS database_oid,
                   COALESCE(inet_server_addr()::text, 'local-socket') AS server_address,
                   inet_server_port() AS server_port
            """
        )
    )
    row = dict(result.mappings().one())
    row["database_binding_sha256"] = _database_binding(row)
    return row


async def _read_alembic_versions(connection: Any) -> list[str]:
    from sqlalchemy import text

    try:
        result = await connection.execute(
            text("SELECT version_num FROM alembic_version ORDER BY version_num")
        )
    except Exception as exc:
        raise TransferError("database-alembic", "The database Alembic state cannot be verified.") from exc
    return [str(row[0]) for row in result.all()]


async def _required_columns_present(
    connection: Any, required: Mapping[str, Mapping[str, set[str]]]
) -> bool:
    from sqlalchemy import bindparam, text

    statement = text(
        """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name IN :table_names
        """
    ).bindparams(bindparam("table_names", expanding=True))
    result = await connection.execute(statement, {"table_names": list(required)})
    observed: dict[str, dict[str, str]] = {}
    for row in result.mappings():
        observed.setdefault(str(row["table_name"]), {})[str(row["column_name"])] = str(
            row["data_type"]
        )
    for table_name, columns in required.items():
        for column_name, accepted_types in columns.items():
            if observed.get(table_name, {}).get(column_name) not in accepted_types:
                return False
    return True


async def _public_table_counts(connection: Any) -> dict[str, int]:
    from sqlalchemy import text

    result = await connection.execute(
        text(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname = 'public' AND tablename <> 'alembic_version'
            ORDER BY tablename
            """
        )
    )
    table_names = [str(row[0]) for row in result.all()]
    if not table_names or any(IDENTIFIER_PATTERN.fullmatch(name) is None for name in table_names):
        raise TransferError("target-schema", "The target application table set is invalid.")
    counts: dict[str, int] = {}
    for table_name in table_names:
        count_result = await connection.execute(text(f'SELECT count(*) FROM "{table_name}"'))
        counts[table_name] = int(count_result.scalar_one())
    return counts


SOURCE_REQUIRED_COLUMNS = {
    "users": {
        "id": {"character varying"},
        "telegram_id": {"bigint"},
        "status": {"character varying"},
        "segment": {"character varying"},
        "created_at": {"timestamp with time zone"},
    },
    "subscriptions": {
        "id": {"character varying"},
        "user_id": {"character varying"},
        "status": {"character varying"},
        "starts_at": {"timestamp with time zone"},
        "expires_at": {"timestamp with time zone"},
        "device_limit": {"integer"},
        "traffic_limit_bytes": {"bigint"},
        "used_traffic_bytes": {"bigint"},
    },
    "remnawave_user_mappings": {
        "user_id": {"character varying"},
        "remnawave_user_uuid": {"character varying"},
        "management_mode": {"character varying"},
    },
    "payments": {"id": {"character varying"}},
}

TARGET_REQUIRED_COLUMNS = {
    "users": {
        "id": {"integer"},
        "telegram_id": {"bigint"},
        "status": {"character varying"},
        "remnawave_uuid": {"character varying"},
        "lifetime_used_traffic_bytes": {"bigint"},
        "notification_settings": {"jsonb"},
    },
    "subscriptions": {
        "id": {"integer"},
        "user_id": {"integer"},
        "status": {"character varying"},
        "is_trial": {"boolean"},
        "start_date": {"timestamp with time zone"},
        "end_date": {"timestamp with time zone"},
        "traffic_limit_gb": {"integer"},
        "traffic_used_gb": {"double precision"},
        "device_limit": {"integer"},
        "subscription_url": {"character varying"},
        "subscription_crypto_link": {"character varying"},
        "connected_squads": {"json"},
        "remnawave_uuid": {"character varying"},
        "remnawave_short_uuid": {"character varying"},
        "remnawave_short_id": {"character varying"},
    },
    "transactions": {"id": {"integer"}},
}


async def read_source_state(database_url: str) -> dict[str, Any]:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(
        _asyncpg_url(database_url, expected_database=EXPECTED_SOURCE_DATABASE),
        pool_pre_ping=True,
        connect_args={"server_settings": {"application_name": "res_connect_state_export"}},
    )
    try:
        async with engine.connect() as connection:
            async with connection.begin():
                await connection.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                )
                await connection.execute(text("SET LOCAL search_path TO public"))
                identity = await _read_database_identity(connection)
                if identity["database_name"] != EXPECTED_SOURCE_DATABASE:
                    raise TransferError(
                        "shared-database", "The export connection is not the RES Connect database."
                    )
                heads = await _read_alembic_versions(connection)
                if not await _required_columns_present(connection, SOURCE_REQUIRED_COLUMNS):
                    raise TransferError(
                        "source-schema", "The RES Connect source schema is not compatible."
                    )
                counts_result = await connection.execute(
                    text(
                        """
                        SELECT (SELECT count(*) FROM users) AS users_total,
                               (SELECT count(*) FROM users WHERE telegram_id IS NOT NULL) AS telegram_users_total,
                               (SELECT count(*) FROM payments) AS payments_total
                        """
                    )
                )
                counts = dict(counts_result.mappings().one())
                users_result = await connection.execute(
                    text(
                        """
                        SELECT id, telegram_id, status, segment, created_at
                        FROM users
                        WHERE telegram_id IS NOT NULL
                        ORDER BY telegram_id
                        """
                    )
                )
                subscriptions_result = await connection.execute(
                    text(
                        """
                        SELECT id, user_id, status, starts_at, expires_at, device_limit,
                               traffic_limit_bytes, used_traffic_bytes, tariff_id
                        FROM subscriptions
                        ORDER BY id
                        """
                    )
                )
                mappings_result = await connection.execute(
                    text(
                        """
                        SELECT user_id, remnawave_user_uuid, segment, management_mode
                        FROM remnawave_user_mappings
                        ORDER BY id
                        """
                    )
                )
                return {
                    "database_name": identity["database_name"],
                    "database_binding_sha256": identity["database_binding_sha256"],
                    "alembic_versions": heads,
                    "users_total": int(counts["users_total"]),
                    "telegram_users_total": int(counts["telegram_users_total"]),
                    "payments_total": int(counts["payments_total"]),
                    "users": [dict(row) for row in users_result.mappings().all()],
                    "subscriptions": [
                        dict(row) for row in subscriptions_result.mappings().all()
                    ],
                    "mappings": [dict(row) for row in mappings_result.mappings().all()],
                }
    finally:
        await engine.dispose()


def _load_vendor_models(vendor_root: Path) -> ModuleType:
    module_path = vendor_root / "app" / "database" / "models.py"
    module_name = "_res_connect_pinned_bedolaga_models_v3651"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise TransferError("vendor-pin", "The pinned Bedolaga model module cannot be loaded.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise TransferError("vendor-pin", "The pinned Bedolaga model module cannot be loaded.") from exc
    return module


class SqlAlchemyImportTarget:
    def __init__(self, database_url: str, vendor_root: Path) -> None:
        from sqlalchemy.ext.asyncio import create_async_engine

        models = _load_vendor_models(vendor_root)
        self._user_table = models.User.__table__
        self._subscription_table = models.Subscription.__table__
        self._engine = create_async_engine(
            _asyncpg_url(database_url, expected_database=EXPECTED_TARGET_DATABASE),
            pool_pre_ping=True,
            connect_args={"server_settings": {"application_name": "res_connect_state_import"}},
        )
        self._connection: Any | None = None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator["SqlAlchemyImportTarget"]:
        if self._connection is not None:
            raise TransferError("target-transaction", "A target transaction is already active.")
        async with self._engine.connect() as connection:
            async with connection.begin():
                from sqlalchemy import text

                await connection.execute(text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"))
                await connection.execute(text("SET LOCAL search_path TO public"))
                self._connection = connection
                try:
                    yield self
                finally:
                    self._connection = None

    def _active_connection(self) -> Any:
        if self._connection is None:
            raise TransferError("target-transaction", "The target transaction is not active.")
        return self._connection

    async def acquire_cutover_lock(self) -> None:
        from sqlalchemy import text

        await self._active_connection().execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_name))"),
            {"lock_name": IMPORT_LOCK_NAME},
        )

    async def inspect_preflight(self) -> dict[str, Any]:
        connection = self._active_connection()
        identity = await _read_database_identity(connection)
        return {
            "database_name": identity["database_name"],
            "database_binding_sha256": identity["database_binding_sha256"],
            "alembic_versions": await _read_alembic_versions(connection),
            "table_counts": await _public_table_counts(connection),
            "required_columns_ok": await _required_columns_present(
                connection, TARGET_REQUIRED_COLUMNS
            ),
        }

    async def insert_users(self, rows: list[dict[str, Any]]) -> None:
        await self._active_connection().execute(self._user_table.insert(), rows)

    async def insert_subscriptions(self, rows: list[dict[str, Any]]) -> None:
        await self._active_connection().execute(self._subscription_table.insert(), rows)

    async def synchronize_sequences(self) -> None:
        from sqlalchemy import text

        connection = self._active_connection()
        await connection.execute(
            text(
                "SELECT setval(pg_get_serial_sequence('users', 'id'), "
                "(SELECT max(id) FROM users), true)"
            )
        )
        await connection.execute(
            text(
                "SELECT setval(pg_get_serial_sequence('subscriptions', 'id'), "
                "(SELECT max(id) FROM subscriptions), true)"
            )
        )

    async def verify_import(
        self,
        expected_users: list[dict[str, Any]],
        expected_subscriptions: list[dict[str, Any]],
    ) -> None:
        from sqlalchemy import text

        connection = self._active_connection()
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        counts = await _public_table_counts(connection)
        nonzero = {name: count for name, count in counts.items() if count}
        if nonzero != {"subscriptions": 1, "users": 7}:
            raise TransferError(
                "post-import-mismatch", "Unexpected rows appeared during the Bedolaga import."
            )

        users_result = await connection.execute(
            text(
                """
                SELECT id, telegram_id, auth_type, username, first_name, last_name,
                       status, language, balance_kopeks, used_promocodes,
                       has_had_paid_subscription, created_at, updated_at,
                       last_activity, remnawave_uuid, lifetime_used_traffic_bytes,
                       has_made_first_topup, partner_status
                FROM users ORDER BY id
                """
            )
        )
        observed_users = [dict(row) for row in users_result.mappings().all()]
        comparable_user_keys = set(observed_users[0]) if observed_users else set()
        expected_user_projection = [
            {key: row[key] for key in comparable_user_keys} for row in expected_users
        ]
        if observed_users != expected_user_projection:
            raise TransferError(
                "post-import-mismatch", "The imported Bedolaga user identities do not match."
            )

        subscriptions_result = await connection.execute(
            text(
                """
                SELECT id, user_id, status, is_trial, start_date, end_date,
                       traffic_limit_gb, traffic_used_gb, purchased_traffic_gb,
                       subscription_url, subscription_crypto_link,
                       device_limit, modem_enabled, connected_squads,
                       autopay_enabled, remnawave_short_uuid, remnawave_uuid,
                       remnawave_short_id, tariff_id, is_daily_paused
                FROM subscriptions ORDER BY id
                """
            )
        )
        observed_subscriptions = [
            dict(row) for row in subscriptions_result.mappings().all()
        ]
        comparable_subscription_keys = (
            set(observed_subscriptions[0]) if observed_subscriptions else set()
        )
        expected_subscription_projection = [
            {key: row[key] for key in comparable_subscription_keys}
            for row in expected_subscriptions
        ]
        if observed_subscriptions != expected_subscription_projection:
            raise TransferError(
                "post-import-mismatch", "The imported Bedolaga trial state does not match."
            )

    async def dispose(self) -> None:
        await self._engine.dispose()


def _default_vendor_root() -> Path:
    return (
        Path(__file__).resolve().parents[1]
        / "infra"
        / "bedolaga"
        / "vendor"
        / "remnawave-bedolaga-telegram-bot"
    )


def _read_transfer_files(snapshot_path: Path, guard_path: Path) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
    try:
        snapshot_bytes = snapshot_path.read_bytes()
        guard_bytes = guard_path.read_bytes()
    except OSError as exc:
        raise TransferError("artifact-read", "The transfer artifacts cannot be read safely.") from exc
    return (
        strict_json_loads(snapshot_bytes, document_name="snapshot"),
        snapshot_bytes,
        strict_json_loads(guard_bytes, document_name="guard"),
    )


def _read_panel_user_file(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TransferError(
            "panel-json", "The GET-only Remnawave artifact cannot be read safely."
        ) from exc
    if not data or len(data) > MAX_PANEL_ARTIFACT_BYTES:
        raise TransferError(
            "panel-json", "The GET-only Remnawave artifact has an invalid size."
        )
    return strict_json_loads(data, document_name="panel user"), data


def _read_panel_fetch_evidence(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TransferError(
            "panel-fetch-evidence",
            "The panel fetch evidence cannot be read safely.",
        ) from exc
    if not data or len(data) > 16 * 1024:
        raise TransferError(
            "panel-fetch-evidence",
            "The panel fetch evidence has an invalid size.",
        )
    return strict_json_loads(data, document_name="panel fetch evidence"), data


async def _export_command(args: argparse.Namespace) -> tuple[str, str]:
    inspect_vendor_tree(args.vendor_root)
    if args.snapshot.resolve() == args.guard.resolve():
        raise TransferError("artifact-path", "Snapshot and guard paths must be different.")
    if args.snapshot.exists() or args.guard.exists():
        raise TransferError(
            "artifact-exists", "A transfer artifact already exists; overwriting is forbidden."
        )
    panel_user, panel_user_bytes = _read_panel_user_file(args.panel_user_json)
    panel_evidence, panel_evidence_bytes = _read_panel_fetch_evidence(
        args.panel_fetch_evidence
    )
    source = await read_source_state(_dsn_from_environment(args.source_dsn_env))
    exported_at = datetime.now(UTC)
    validate_panel_fetch_evidence(
        panel_evidence,
        panel_evidence_bytes,
        panel_user_bytes,
        expected_evidence_sha256=args.expected_panel_fetch_evidence_sha256,
        expected_panel_user_sha256=args.expected_panel_user_sha256,
        observed_at=exported_at,
        max_age_seconds=MAX_PANEL_FETCH_EXPORT_AGE_SECONDS,
    )
    transfer_id = args.transfer_id or str(uuid4())
    snapshot = build_snapshot(
        source,
        panel_user=panel_user,
        panel_user_bytes=panel_user_bytes,
        expected_panel_user_sha256=args.expected_panel_user_sha256,
        expected_squad_uuid=args.expected_squad_uuid,
        exported_at=exported_at,
        transfer_id=transfer_id,
        target_database_name=EXPECTED_TARGET_DATABASE,
    )
    snapshot_bytes = canonical_json_bytes(snapshot)
    guard = build_guard(snapshot, snapshot_bytes)
    write_private_new_file(args.snapshot, snapshot_bytes)
    write_private_new_file(args.guard, canonical_json_bytes(guard))
    return transfer_id, guard["snapshot_sha256"]


async def _import_command(args: argparse.Namespace) -> tuple[str, str]:
    inspect_vendor_tree(args.vendor_root)
    snapshot, snapshot_bytes, guard = _read_transfer_files(args.snapshot, args.guard)
    panel_user, panel_user_bytes = _read_panel_user_file(args.panel_user_json)
    panel_evidence, panel_evidence_bytes = _read_panel_fetch_evidence(
        args.panel_fetch_evidence
    )
    validated_at = datetime.now(UTC)
    panel_capture = validate_panel_fetch_evidence(
        panel_evidence,
        panel_evidence_bytes,
        panel_user_bytes,
        expected_evidence_sha256=args.expected_panel_fetch_evidence_sha256,
        expected_panel_user_sha256=args.expected_panel_user_sha256,
        observed_at=validated_at,
        max_age_seconds=MAX_PANEL_FETCH_IMPORT_AGE_SECONDS,
    )
    validated = validate_transfer(
        snapshot,
        snapshot_bytes,
        guard,
        panel_user=panel_user,
        panel_user_bytes=panel_user_bytes,
        expected_panel_user_sha256=args.expected_panel_user_sha256,
        expected_squad_uuid=args.expected_squad_uuid,
        expected_snapshot_sha256=args.expected_snapshot_sha256,
        confirmed_transfer_id=args.confirm_transfer_id,
        validated_at=validated_at,
    )
    target = SqlAlchemyImportTarget(
        _dsn_from_environment(args.target_dsn_env), args.vendor_root
    )
    try:
        await run_import_transaction(
            target,
            validated,
            panel_fetched_at=_parse_timestamp(
                panel_capture["fetched_at"], code="panel-fetch-evidence"
            ),
        )
    finally:
        await target.dispose()
    return validated["transfer_id"], _sha256(snapshot_bytes)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fail-closed one-shot RES Connect to Bedolaga v3.65.1 state transfer"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    export_parser = subparsers.add_parser(
        "export", help="export the exact seven-user/one-trial source snapshot"
    )
    export_parser.add_argument(
        "--source-dsn-env", default="RES_CONNECT_DATABASE_URL"
    )
    export_parser.add_argument("--snapshot", type=Path, required=True)
    export_parser.add_argument("--guard", type=Path, required=True)
    export_parser.add_argument("--panel-user-json", type=Path, required=True)
    export_parser.add_argument("--panel-fetch-evidence", type=Path, required=True)
    export_parser.add_argument(
        "--expected-panel-fetch-evidence-sha256", required=True
    )
    export_parser.add_argument("--expected-panel-user-sha256", required=True)
    export_parser.add_argument("--expected-squad-uuid", required=True)
    export_parser.add_argument("--transfer-id", default=None)
    export_parser.add_argument("--vendor-root", type=Path, default=_default_vendor_root())

    import_parser = subparsers.add_parser(
        "import", help="atomically import into a fresh migrated Bedolaga database"
    )
    import_parser.add_argument(
        "--target-dsn-env", default="BEDOLAGA_DATABASE_URL"
    )
    import_parser.add_argument("--snapshot", type=Path, required=True)
    import_parser.add_argument("--guard", type=Path, required=True)
    import_parser.add_argument("--panel-user-json", type=Path, required=True)
    import_parser.add_argument("--panel-fetch-evidence", type=Path, required=True)
    import_parser.add_argument(
        "--expected-panel-fetch-evidence-sha256", required=True
    )
    import_parser.add_argument("--expected-panel-user-sha256", required=True)
    import_parser.add_argument("--expected-squad-uuid", required=True)
    import_parser.add_argument("--expected-snapshot-sha256", required=True)
    import_parser.add_argument("--confirm-transfer-id", required=True)
    import_parser.add_argument("--vendor-root", type=Path, default=_default_vendor_root())
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "export":
            transfer_id, digest = asyncio.run(_export_command(args))
            print(
                "State export passed: users=7 subscriptions=1 payments=0 "
                f"transfer_id={transfer_id} snapshot_sha256={digest}"
            )
        else:
            transfer_id, digest = asyncio.run(_import_command(args))
            print(
                "State import passed: users=7 subscriptions=1 payments=0 "
                f"transfer_id={transfer_id} snapshot_sha256={digest}"
            )
        return 0
    except TransferError as exc:
        print(f"State transfer failed [{exc.code}]: {exc.public_message}", file=sys.stderr)
        return 1
    except Exception:
        # Database driver errors can embed SQL parameters or connection URLs.
        # Never stringify an unexpected exception in the operator-facing output.
        print(
            "State transfer failed [internal]: the operation was rolled back safely; inspect protected logs.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
