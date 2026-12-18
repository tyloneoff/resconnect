from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest


NOW = datetime(2026, 7, 22, 12, 0, tzinfo=UTC)
TRANSFER_ID = "754145aa-9d41-48f3-8ca8-72e2fe57d1ec"
GIB = 1024**3
SOURCE_HEAD = "0c1f7a2e9d44"
TARGET_HEAD = "0098"
SOURCE_BINDING = "1" * 64
TARGET_BINDING = "2" * 64
TRIAL_SQUAD_UUID = "30000000-0000-4000-8000-000000000001"


@pytest.fixture(scope="module")
def transfer_module():
    try:
        return importlib.import_module("scripts.bedolaga_state_transfer")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_state_transfer must implement the guarded state transfer",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc


def source_rows() -> dict[str, Any]:
    users = []
    for index in range(7):
        users.append(
            {
                "id": f"00000000-0000-4000-8000-{index + 1:012d}",
                "telegram_id": 800_000_001 + index,
                "status": "ACTIVE",
                "segment": "COMMERCIAL",
                "created_at": NOW - timedelta(days=30 - index),
            }
        )

    subscription_owner = users[3]
    return {
        "database_name": "res_connect",
        "database_binding_sha256": SOURCE_BINDING,
        "alembic_versions": [SOURCE_HEAD],
        "users_total": 7,
        "telegram_users_total": 7,
        "payments_total": 0,
        "users": users,
        "subscriptions": [
            {
                "id": "10000000-0000-4000-8000-000000000001",
                "user_id": subscription_owner["id"],
                "status": "TRIAL",
                "starts_at": NOW - timedelta(days=1),
                "expires_at": NOW + timedelta(days=2),
                "device_limit": 2,
                "traffic_limit_bytes": 20 * GIB,
                "used_traffic_bytes": GIB // 8,
                "tariff_id": 1,
            }
        ],
        "mappings": [
            {
                "user_id": subscription_owner["id"],
                "remnawave_user_uuid": "20000000-0000-4000-8000-000000000001",
                "segment": "COMMERCIAL",
                "management_mode": "managed",
            }
        ],
    }


def panel_user(rows: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = rows or source_rows()
    subscription = rows["subscriptions"][0]
    owner = next(user for user in rows["users"] if user["id"] == subscription["user_id"])
    return {
        "response": {
            "uuid": rows["mappings"][0]["remnawave_user_uuid"],
            "shortUuid": "Abc12345",
            "status": "ACTIVE",
            "telegramId": owner["telegram_id"],
            "trafficLimitBytes": subscription["traffic_limit_bytes"],
            "expireAt": (subscription["expires_at"] + timedelta(seconds=30))
            .isoformat()
            .replace("+00:00", "Z"),
            "subscriptionUrl": "https://sub.vpn.example.com/Abc12345",
            "hwidDeviceLimit": subscription["device_limit"],
            "activeInternalSquads": [{"uuid": TRIAL_SQUAD_UUID, "name": "trial"}],
            "userTraffic": {
                "usedTrafficBytes": subscription["used_traffic_bytes"],
                "lifetimeUsedTrafficBytes": subscription["used_traffic_bytes"],
            },
            "happ": {"cryptoLink": "happ://crypt5/safe-encrypted-payload"},
        }
    }


def expired_source_and_panel() -> tuple[dict[str, Any], dict[str, Any]]:
    rows = source_rows()
    subscription = rows["subscriptions"][0]
    subscription["starts_at"] = NOW - timedelta(days=14)
    subscription["expires_at"] = NOW - timedelta(days=7)
    subscription["traffic_limit_bytes"] = 0
    subscription["used_traffic_bytes"] = 101_406_118
    panel = panel_user(rows)
    panel["response"]["status"] = "EXPIRED"
    panel["response"].pop("happ")
    return rows, panel


def panel_bytes(value: dict[str, Any] | None = None) -> bytes:
    return (json.dumps(value or panel_user(), separators=(",", ":")) + "\n").encode()


def panel_validation_kwargs(value: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = panel_bytes(value)
    return {
        "panel_user": value or panel_user(),
        "panel_user_bytes": raw,
        "expected_panel_user_sha256": hashlib.sha256(raw).hexdigest(),
        "expected_squad_uuid": TRIAL_SQUAD_UUID,
    }


def panel_fetch_evidence(module, raw: bytes, fetched_at: datetime = NOW):
    evidence = {
        "schema_version": 1,
        "kind": "res-connect-remnawave-panel-get",
        "method": "GET",
        "fetched_at": fetched_at.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        "panel_user_sha256": hashlib.sha256(raw).hexdigest(),
        "response_size_bytes": len(raw),
    }
    evidence_bytes = module.canonical_json_bytes(evidence)
    return evidence, evidence_bytes


def build_transfer(module, rows: dict[str, Any] | None = None):
    panel_kwargs = panel_validation_kwargs()
    snapshot = module.build_snapshot(
        rows or source_rows(),
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **panel_kwargs,
    )
    snapshot_bytes = module.canonical_json_bytes(snapshot)
    guard = module.build_guard(snapshot, snapshot_bytes)
    return snapshot, snapshot_bytes, guard


def validate_transfer(module, snapshot, snapshot_bytes, guard):
    return module.validate_transfer(
        snapshot,
        snapshot_bytes,
        guard,
        expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
        confirmed_transfer_id=TRANSFER_ID,
        validated_at=NOW,
        **panel_validation_kwargs(),
    )


def error_code(exc_info: pytest.ExceptionInfo[BaseException]) -> str:
    return str(getattr(exc_info.value, "code", ""))


def test_panel_fetch_evidence_is_hash_bound_and_recent(transfer_module) -> None:
    raw = panel_bytes()
    evidence, evidence_bytes = panel_fetch_evidence(transfer_module, raw)

    validated = transfer_module.validate_panel_fetch_evidence(
        evidence,
        evidence_bytes,
        raw,
        expected_evidence_sha256=hashlib.sha256(evidence_bytes).hexdigest(),
        expected_panel_user_sha256=hashlib.sha256(raw).hexdigest(),
        observed_at=NOW + timedelta(minutes=4),
        max_age_seconds=5 * 60,
    )

    assert validated["panel_user_sha256"] == hashlib.sha256(raw).hexdigest()
    assert validated["fetched_at"] == "2026-07-22T12:00:00.000000Z"


def test_panel_fetch_evidence_rejects_stale_capture(transfer_module) -> None:
    raw = panel_bytes()
    evidence, evidence_bytes = panel_fetch_evidence(transfer_module, raw)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_panel_fetch_evidence(
            evidence,
            evidence_bytes,
            raw,
            expected_evidence_sha256=hashlib.sha256(evidence_bytes).hexdigest(),
            expected_panel_user_sha256=hashlib.sha256(raw).hexdigest(),
            observed_at=NOW + timedelta(minutes=5, seconds=1),
            max_age_seconds=5 * 60,
        )

    assert error_code(exc_info) == "panel-fetch-freshness"


def test_panel_fetch_evidence_rejects_body_or_sidecar_substitution(
    transfer_module,
) -> None:
    raw = panel_bytes()
    evidence, evidence_bytes = panel_fetch_evidence(transfer_module, raw)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_panel_fetch_evidence(
            evidence,
            evidence_bytes,
            raw + b" ",
            expected_evidence_sha256=hashlib.sha256(evidence_bytes).hexdigest(),
            expected_panel_user_sha256=hashlib.sha256(raw).hexdigest(),
            observed_at=NOW,
            max_age_seconds=5 * 60,
        )

    assert error_code(exc_info) == "panel-fetch-evidence"


def test_valid_source_builds_strict_v1_snapshot_and_guard(transfer_module) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)

    assert snapshot["schema_version"] == 1
    assert snapshot["kind"] == "res-connect-bedolaga-state"
    assert snapshot["transfer_id"] == TRANSFER_ID
    assert snapshot["source"]["counts"] == {
        "mappings": 1,
        "payments": 0,
        "subscriptions": 1,
        "telegram_users": 7,
        "users": 7,
    }
    assert len(snapshot["users"]) == 7
    assert [user["bedolaga_user_id"] for user in snapshot["users"]] == list(
        range(1, 8)
    )
    assert len(snapshot["subscriptions"]) == 1
    subscription = snapshot["subscriptions"][0]
    assert subscription["bedolaga_subscription_id"] == 1
    assert subscription["source_status"] == "TRIAL"
    assert subscription["panel_status"] == "ACTIVE"
    assert subscription["bedolaga_status"] == "active"
    assert subscription["is_trial"] is True
    assert subscription["traffic_limit_gib"] == 20
    assert subscription["traffic_limit_bytes"] == 20 * GIB
    assert subscription["used_traffic_bytes"] == GIB // 8
    assert subscription["source_used_traffic_bytes"] == GIB // 8
    assert subscription["remnawave_user_uuid"] == (
        "20000000-0000-4000-8000-000000000001"
    )
    assert subscription["remnawave_short_uuid"] == "Abc12345"
    assert subscription["subscription_url"] == "https://sub.vpn.example.com/Abc12345"
    assert subscription["subscription_crypto_link"].startswith("happ://crypt5/")
    assert subscription["connected_squads"] == [TRIAL_SQUAD_UUID]
    assert subscription["source_expires_at"] == "2026-07-24T12:00:00.000000Z"
    assert subscription["expires_at"] == "2026-07-24T12:00:30.000000Z"
    assert snapshot["panel"]["artifact_sha256"] == hashlib.sha256(
        panel_bytes()
    ).hexdigest()
    assert guard["panel_user_sha256"] == snapshot["panel"]["artifact_sha256"]
    assert guard["snapshot_sha256"] == hashlib.sha256(snapshot_bytes).hexdigest()
    assert guard["snapshot_size_bytes"] == len(snapshot_bytes)

    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    assert validated["transfer_id"] == TRANSFER_ID


def test_snapshot_is_canonical_utf8_json(transfer_module) -> None:
    snapshot, snapshot_bytes, _ = build_transfer(transfer_module)

    assert snapshot_bytes.endswith(b"\n")
    assert snapshot_bytes == (
        json.dumps(
            snapshot,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("users_total", 6, "source-counts"),
        ("telegram_users_total", 6, "source-counts"),
        ("payments_total", 1, "source-payments"),
    ],
)
def test_source_counts_and_payments_fail_closed(
    transfer_module, field: str, value: int, code: str
) -> None:
    rows = source_rows()
    rows[field] = value

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == code


@pytest.mark.parametrize(
    ("collection", "mutation", "code"),
    [
        ("users", "pop", "source-counts"),
        ("users", "append", "source-counts"),
        ("subscriptions", "pop", "source-counts"),
        ("subscriptions", "append", "source-counts"),
        ("mappings", "pop", "source-counts"),
        ("mappings", "append", "source-counts"),
    ],
)
def test_exactly_seven_users_one_subscription_one_mapping_are_required(
    transfer_module, collection: str, mutation: str, code: str
) -> None:
    rows = source_rows()
    items = rows[collection]
    if mutation == "pop":
        items.pop()
    else:
        items.append(deepcopy(items[0]))

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == code


def test_fractional_gib_limit_is_rejected_without_rounding(transfer_module) -> None:
    rows = source_rows()
    rows["subscriptions"][0]["traffic_limit_bytes"] = 20 * GIB + 1

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == "fractional-gib"


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("status", "ACTIVE", "trial-state"),
        ("device_limit", 0, "subscription-limit"),
        ("traffic_limit_bytes", -1, "subscription-limit"),
        ("used_traffic_bytes", -1, "subscription-limit"),
    ],
)
def test_subscription_state_and_limits_are_strict(
    transfer_module, field: str, value: Any, code: str
) -> None:
    rows = source_rows()
    rows["subscriptions"][0][field] = value

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == code


def test_subscription_owner_and_mapping_must_match(transfer_module) -> None:
    rows = source_rows()
    rows["mappings"][0]["user_id"] = rows["users"][0]["id"]

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == "mapping-mismatch"


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        (("users", 0, "id"), "not-a-uuid", "source-identity"),
        (("users", 0, "telegram_id"), 0, "source-identity"),
        (
            ("mappings", 0, "remnawave_user_uuid"),
            "not-a-uuid",
            "mapping-mismatch",
        ),
    ],
)
def test_ids_and_uuids_are_validated_exactly(
    transfer_module, path: tuple[Any, ...], value: Any, code: str
) -> None:
    rows = source_rows()
    target: Any = rows
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == code


def test_duplicate_telegram_id_is_rejected(transfer_module) -> None:
    rows = source_rows()
    rows["users"][1]["telegram_id"] = rows["users"][0]["telegram_id"]

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == "source-identity"


@pytest.mark.parametrize("bad_head", ("", "deadbeef", TARGET_HEAD))
def test_source_alembic_mismatch_is_rejected(
    transfer_module, bad_head: str
) -> None:
    rows = source_rows()
    rows["alembic_versions"] = [bad_head]

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == "source-alembic"


def test_multiple_source_alembic_rows_are_rejected(transfer_module) -> None:
    rows = source_rows()
    rows["alembic_versions"] = [SOURCE_HEAD, SOURCE_HEAD]

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    assert error_code(exc_info) == "source-alembic"


@pytest.mark.parametrize(
    "tamper",
    (
        "snapshot-bytes",
        "guard-hash",
        "expected-hash",
        "transfer-id",
        "guard-transfer-id",
    ),
)
def test_sha_binding_and_transfer_confirmation_fail_closed(
    transfer_module, tamper: str
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    expected_hash = hashlib.sha256(snapshot_bytes).hexdigest()
    confirmed_id = TRANSFER_ID
    if tamper == "snapshot-bytes":
        snapshot_bytes += b" "
    elif tamper == "guard-hash":
        guard["snapshot_sha256"] = "3" * 64
    elif tamper == "expected-hash":
        expected_hash = "4" * 64
    elif tamper == "transfer-id":
        confirmed_id = "3f97631c-cb88-4d5f-a998-a81bad2df59f"
    else:
        guard["transfer_id"] = "3f97631c-cb88-4d5f-a998-a81bad2df59f"

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=expected_hash,
            confirmed_transfer_id=confirmed_id,
            validated_at=NOW,
            **panel_validation_kwargs(),
        )

    assert error_code(exc_info) in {"snapshot-binding", "transfer-confirmation"}


def test_noncanonical_snapshot_bytes_are_rejected_even_if_rehashed(
    transfer_module,
) -> None:
    snapshot, _, guard = build_transfer(transfer_module)
    pretty_bytes = (json.dumps(snapshot, indent=2) + "\n").encode()
    pretty_hash = hashlib.sha256(pretty_bytes).hexdigest()
    guard["snapshot_sha256"] = pretty_hash
    guard["snapshot_size_bytes"] = len(pretty_bytes)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            pretty_bytes,
            guard,
            expected_snapshot_sha256=pretty_hash,
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW,
            **panel_validation_kwargs(),
        )

    assert error_code(exc_info) == "snapshot-canonical"


@pytest.mark.parametrize(
    ("document", "key"),
    (("snapshot", "unexpected"), ("guard", "unexpected")),
)
def test_snapshot_and_guard_reject_unknown_fields(
    transfer_module, document: str, key: str
) -> None:
    snapshot, _, guard = build_transfer(transfer_module)
    if document == "snapshot":
        snapshot[key] = True
    else:
        guard[key] = True
    snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
    if document == "snapshot":
        guard = transfer_module.build_guard(snapshot, snapshot_bytes)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW,
            **panel_validation_kwargs(),
        )

    assert error_code(exc_info) == "schema-v1"


@pytest.mark.parametrize(
    ("document", "mutation"),
    (
        ("snapshot", ("schema_version", 1.0)),
        ("snapshot-count", ("users", 7.0)),
        ("guard", ("schema_version", True)),
        ("guard", ("snapshot_size_bytes", 1.0)),
        ("guard-count", ("payments", 0.0)),
    ),
)
def test_schema_v1_rejects_json_number_type_confusion(
    transfer_module, document: str, mutation: tuple[str, Any]
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    key, value = mutation
    if document == "snapshot":
        snapshot[key] = value
        snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
        guard = transfer_module.build_guard(snapshot, snapshot_bytes)
    elif document == "snapshot-count":
        snapshot["source"]["counts"][key] = value
        snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
        guard = transfer_module.build_guard(snapshot, snapshot_bytes)
    elif document == "guard":
        guard[key] = value
    else:
        guard["expected_counts"][key] = value

    with pytest.raises(transfer_module.TransferError):
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW,
            **panel_validation_kwargs(),
        )


def test_target_payload_preserves_exact_identity_and_state(transfer_module) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)

    users, subscriptions = transfer_module.target_insert_payload(validated)

    assert len(users) == 7
    assert [row["id"] for row in users] == list(range(1, 8))
    assert [row["telegram_id"] for row in users] == sorted(
        row["telegram_id"] for row in source_rows()["users"]
    )
    assert all(row["auth_type"] == "telegram" for row in users)
    assert all(row["status"] == "active" for row in users)
    assert all(row["username"] is None for row in users)
    assert all(row["first_name"] is None for row in users)
    assert all(row["last_name"] is None for row in users)
    assert len(subscriptions) == 1
    subscription = subscriptions[0]
    source_subscription = source_rows()["subscriptions"][0]
    assert subscription["id"] == 1
    assert subscription["status"] == "active"
    assert subscription["is_trial"] is True
    assert subscription["start_date"] == source_subscription["starts_at"]
    panel_expiry = datetime.fromisoformat(
        panel_user()["response"]["expireAt"].replace("Z", "+00:00")
    )
    # The panel controls real access. Its exact expiry is authoritative after
    # the exporter has proved it is within 60 seconds of the RES audit value.
    assert subscription["end_date"] == panel_expiry
    assert abs(
        (subscription["end_date"] - source_subscription["expires_at"]).total_seconds()
    ) <= 60
    assert subscription["device_limit"] == source_subscription["device_limit"]
    assert subscription["traffic_limit_gb"] * GIB == source_subscription[
        "traffic_limit_bytes"
    ]
    assert int(subscription["traffic_used_gb"] * GIB) == source_subscription[
        "used_traffic_bytes"
    ]
    assert subscription["remnawave_uuid"] == (
        "20000000-0000-4000-8000-000000000001"
    )
    assert subscription["remnawave_short_uuid"] == "Abc12345"
    assert subscription["subscription_url"] == "https://sub.vpn.example.com/Abc12345"
    assert subscription["subscription_crypto_link"].startswith("happ://crypt5/")
    assert subscription["connected_squads"] == [TRIAL_SQUAD_UUID]
    owner = next(row for row in users if row["id"] == subscription["user_id"])
    assert owner["remnawave_uuid"] == subscription["remnawave_uuid"]


def test_imported_non_owner_is_safe_for_local_only_canary_identity(
    transfer_module,
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    users, subscriptions = transfer_module.target_insert_payload(validated)

    assert len(users) == 7
    assert len(subscriptions) == 1
    owner_id = subscriptions[0]["user_id"]
    non_owners = [row for row in users if row["id"] != owner_id]
    assert len(non_owners) == 6
    assert all(row["remnawave_uuid"] is None for row in non_owners)
    assert all(
        not any(subscription["user_id"] == row["id"] for subscription in subscriptions)
        for row in non_owners
    )


def target_inspection(**overrides: Any) -> dict[str, Any]:
    inspection = {
        "database_name": "bedolaga_canary",
        "database_binding_sha256": TARGET_BINDING,
        "alembic_versions": [TARGET_HEAD],
        "table_counts": {
            "users": 0,
            "subscriptions": 0,
            "transactions": 0,
            "platega_payments": 0,
        },
        "required_columns_ok": True,
    }
    inspection.update(overrides)
    return inspection


def test_fresh_dedicated_target_preflight_passes(transfer_module) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)

    transfer_module.validate_target_preflight(target_inspection(), validated)


def test_target_schema_preflight_covers_functional_connect_fields(
    transfer_module,
) -> None:
    required = transfer_module.TARGET_REQUIRED_COLUMNS

    assert {
        "subscription_url",
        "subscription_crypto_link",
        "connected_squads",
        "remnawave_short_uuid",
        "remnawave_uuid",
    }.issubset(required["subscriptions"])
    assert {
        "remnawave_uuid",
        "lifetime_used_traffic_bytes",
        "notification_settings",
    }.issubset(required["users"])


@pytest.mark.parametrize(
    ("field_path", "value", "code"),
    (
        (("uuid",), "40000000-0000-4000-8000-000000000001", "panel-identity"),
        (("telegramId",), 999_999_999, "panel-identity"),
        (("status",), "DISABLED", "panel-state"),
        (("status",), [], "panel-state"),
        (("expireAt",), "2026-07-22T12:02:00Z", "panel-expiry"),
        (("trafficLimitBytes",), 19 * GIB, "panel-traffic"),
        (("hwidDeviceLimit",), 3, "panel-device"),
        (("activeInternalSquads", 0, "uuid"), "50000000-0000-4000-8000-000000000001", "panel-squad"),
        (("shortUuid",), "", "panel-links"),
        (("subscriptionUrl",), "http://sub.vpn.example.com/Abc12345", "panel-links"),
        (("happ", "cryptoLink"), "", "panel-links"),
    ),
)
def test_panel_get_artifact_must_match_source_and_be_functional(
    transfer_module, field_path: tuple[Any, ...], value: Any, code: str
) -> None:
    panel = panel_user()
    target: Any = panel["response"]
    for key in field_path[:-1]:
        target = target[key]
    target[field_path[-1]] = value
    kwargs = panel_validation_kwargs(panel)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            source_rows(),
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **kwargs,
        )

    assert error_code(exc_info) == code


def test_expired_historical_trial_is_preserved_without_resurrection(
    transfer_module,
) -> None:
    rows, panel = expired_source_and_panel()
    panel_kwargs = panel_validation_kwargs(panel)
    snapshot = transfer_module.build_snapshot(
        rows,
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **panel_kwargs,
    )
    snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
    guard = transfer_module.build_guard(snapshot, snapshot_bytes)
    validated = transfer_module.validate_transfer(
        snapshot,
        snapshot_bytes,
        guard,
        expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
        confirmed_transfer_id=TRANSFER_ID,
        validated_at=NOW,
        **panel_kwargs,
    )

    subscription = validated["subscriptions"][0]
    assert subscription["panel_status"] == "EXPIRED"
    assert subscription["bedolaga_status"] == "expired"
    assert subscription["is_trial"] is True
    assert subscription["traffic_limit_bytes"] == 0
    assert subscription["used_traffic_bytes"] == 101_406_118
    assert subscription["lifetime_used_traffic_bytes"] == 101_406_118
    assert subscription["subscription_crypto_link"] is None
    assert datetime.fromisoformat(
        subscription["expires_at"].replace("Z", "+00:00")
    ) < NOW

    users, subscriptions = transfer_module.target_insert_payload(validated)
    target_subscription = subscriptions[0]
    assert target_subscription["status"] == "expired"
    assert target_subscription["is_trial"] is True
    assert target_subscription["subscription_crypto_link"] is None
    assert target_subscription["end_date"] < NOW
    assert int(target_subscription["traffic_used_gb"] * GIB) == 101_406_118
    owner = next(row for row in users if row["id"] == target_subscription["user_id"])
    assert owner["lifetime_used_traffic_bytes"] == 101_406_118


def test_legacy_null_unlimited_traffic_is_canonicalized_when_panel_confirms_zero(
    transfer_module,
) -> None:
    rows, panel = expired_source_and_panel()
    rows["subscriptions"][0]["traffic_limit_bytes"] = None

    snapshot = transfer_module.build_snapshot(
        rows,
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **panel_validation_kwargs(panel),
    )

    assert rows["subscriptions"][0]["traffic_limit_bytes"] is None
    assert snapshot["subscriptions"][0]["traffic_limit_bytes"] == 0
    assert snapshot["subscriptions"][0]["traffic_limit_gib"] == 0


def test_legacy_null_unlimited_traffic_rejects_nonzero_panel_limit(
    transfer_module,
) -> None:
    rows, panel = expired_source_and_panel()
    rows["subscriptions"][0]["traffic_limit_bytes"] = None
    panel["response"]["trafficLimitBytes"] = 20 * GIB

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            rows,
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **panel_validation_kwargs(panel),
        )

    assert error_code(exc_info) == "panel-traffic"


@pytest.mark.parametrize(
    ("panel_status", "expiry", "code"),
    (
        ("ACTIVE", NOW - timedelta(days=1), "panel-state"),
        ("EXPIRED", NOW + timedelta(days=1), "panel-state"),
    ),
)
def test_panel_status_and_expiry_must_be_coherent(
    transfer_module, panel_status: str, expiry: datetime, code: str
) -> None:
    rows = source_rows()
    rows["subscriptions"][0]["expires_at"] = expiry
    panel = panel_user(rows)
    panel["response"]["status"] = panel_status
    if panel_status == "EXPIRED":
        panel["response"].pop("happ")

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            rows,
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **panel_validation_kwargs(panel),
        )

    assert error_code(exc_info) == code


def test_import_rejects_a_snapshot_after_the_freshness_window(
    transfer_module,
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW + timedelta(seconds=901),
            **panel_validation_kwargs(),
        )

    assert error_code(exc_info) == "snapshot-freshness"


def test_active_snapshot_cannot_be_imported_after_its_panel_expiry(
    transfer_module,
) -> None:
    rows = source_rows()
    rows["subscriptions"][0]["expires_at"] = NOW + timedelta(minutes=2)
    panel = panel_user(rows)
    panel_kwargs = panel_validation_kwargs(panel)
    snapshot = transfer_module.build_snapshot(
        rows,
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **panel_kwargs,
    )
    snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
    guard = transfer_module.build_guard(snapshot, snapshot_bytes)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW + timedelta(minutes=3),
            **panel_kwargs,
        )

    assert error_code(exc_info) == "snapshot-state"


def test_expired_trial_rejects_a_present_unsafe_crypto_link(transfer_module) -> None:
    rows, panel = expired_source_and_panel()
    panel["response"]["subscriptionCryptoLink"] = "javascript:alert(1)"

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            rows,
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **panel_validation_kwargs(panel),
        )

    assert error_code(exc_info) == "panel-links"


def test_panel_artifact_requires_independently_approved_sha256(transfer_module) -> None:
    kwargs = panel_validation_kwargs()
    kwargs["expected_panel_user_sha256"] = "f" * 64

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            source_rows(),
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **kwargs,
        )

    assert error_code(exc_info) == "panel-binding"


def test_panel_object_must_be_the_object_covered_by_raw_artifact_hash(
    transfer_module,
) -> None:
    kwargs = panel_validation_kwargs()
    kwargs["panel_user"] = deepcopy(kwargs["panel_user"])
    kwargs["panel_user"]["response"]["subscriptionUrl"] += "-unhashed"

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            source_rows(),
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **kwargs,
        )

    assert error_code(exc_info) == "panel-binding"


def test_panel_top_level_crypto_link_is_supported(transfer_module) -> None:
    panel = panel_user()
    crypto_link = panel["response"].pop("happ")["cryptoLink"]
    panel["response"]["subscriptionCryptoLink"] = crypto_link
    kwargs = panel_validation_kwargs(panel)

    snapshot = transfer_module.build_snapshot(
        source_rows(),
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **kwargs,
    )

    assert snapshot["subscriptions"][0]["subscription_crypto_link"] == crypto_link


def test_conflicting_panel_crypto_links_are_rejected(transfer_module) -> None:
    panel = panel_user()
    panel["response"]["subscriptionCryptoLink"] = "happ://crypt5/different"
    kwargs = panel_validation_kwargs(panel)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.build_snapshot(
            source_rows(),
            exported_at=NOW,
            transfer_id=TRANSFER_ID,
            target_database_name="bedolaga_canary",
            **kwargs,
        )

    assert error_code(exc_info) == "panel-links"


def test_import_revalidates_panel_artifact_against_snapshot(transfer_module) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    changed_panel = panel_user()
    changed_panel["response"]["subscriptionUrl"] += "-different"
    kwargs = panel_validation_kwargs(changed_panel)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_transfer(
            snapshot,
            snapshot_bytes,
            guard,
            expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
            confirmed_transfer_id=TRANSFER_ID,
            validated_at=NOW,
            **kwargs,
        )

    assert error_code(exc_info) == "panel-binding"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"database_name": "res_connect"}, "shared-database"),
        ({"database_binding_sha256": SOURCE_BINDING}, "shared-database"),
        ({"alembic_versions": ["0097"]}, "target-alembic"),
        ({"alembic_versions": [TARGET_HEAD, TARGET_HEAD]}, "target-alembic"),
        ({"table_counts": {"users": 1}}, "target-not-fresh"),
        ({"table_counts": {"transactions": 1}}, "target-not-fresh"),
        ({"required_columns_ok": False}, "target-schema"),
    ],
)
def test_target_preflight_rejects_shared_stale_or_nonfresh_database(
    transfer_module, overrides: dict[str, Any], code: str
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.validate_target_preflight(
            target_inspection(**overrides), validated
        )

    assert error_code(exc_info) == code


class FakeTarget:
    def __init__(self, *, fail_after_insert: bool = False) -> None:
        self.events: list[str] = []
        self.fail_after_insert = fail_after_insert
        self.users: list[dict[str, Any]] = []
        self.subscriptions: list[dict[str, Any]] = []

    @asynccontextmanager
    async def transaction(self):
        self.events.append("begin-serializable")
        try:
            yield self
        except Exception:
            self.events.append("rollback")
            raise
        else:
            self.events.append("commit")

    async def acquire_cutover_lock(self) -> None:
        self.events.append("advisory-lock")

    async def inspect_preflight(self) -> dict[str, Any]:
        self.events.append("inspect-before")
        return target_inspection()

    async def insert_users(self, rows: list[dict[str, Any]]) -> None:
        self.events.append("insert-users")
        self.users = deepcopy(rows)

    async def insert_subscriptions(self, rows: list[dict[str, Any]]) -> None:
        self.events.append("insert-subscriptions")
        self.subscriptions = deepcopy(rows)

    async def synchronize_sequences(self) -> None:
        self.events.append("sync-sequences")

    async def verify_import(
        self,
        expected_users: list[dict[str, Any]],
        expected_subscriptions: list[dict[str, Any]],
    ) -> None:
        self.events.append("verify-before-commit")
        if self.fail_after_insert:
            raise RuntimeError("simulated verification mismatch")
        assert self.users == expected_users
        assert self.subscriptions == expected_subscriptions


def test_import_runs_in_one_transaction_and_verifies_before_commit(
    transfer_module,
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    target = FakeTarget()

    asyncio.run(
        transfer_module.run_import_transaction(
            target,
            validated,
            panel_fetched_at=NOW,
            clock=lambda: NOW,
        )
    )

    assert target.events == [
        "begin-serializable",
        "advisory-lock",
        "inspect-before",
        "insert-users",
        "insert-subscriptions",
        "sync-sequences",
        "verify-before-commit",
        "commit",
    ]


def test_post_insert_mismatch_rolls_back_the_entire_import(transfer_module) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    target = FakeTarget(fail_after_insert=True)

    with pytest.raises(RuntimeError, match="simulated verification mismatch"):
        asyncio.run(
            transfer_module.run_import_transaction(
                target,
                validated,
                panel_fetched_at=NOW,
                clock=lambda: NOW,
            )
        )

    assert target.events[-2:] == ["verify-before-commit", "rollback"]
    assert "commit" not in target.events


def test_active_trial_expiring_mid_import_rolls_back_before_commit(
    transfer_module,
) -> None:
    rows = source_rows()
    rows["subscriptions"][0]["expires_at"] = NOW + timedelta(minutes=2)
    panel = panel_user(rows)
    panel_kwargs = panel_validation_kwargs(panel)
    snapshot = transfer_module.build_snapshot(
        rows,
        exported_at=NOW,
        transfer_id=TRANSFER_ID,
        target_database_name="bedolaga_canary",
        **panel_kwargs,
    )
    snapshot_bytes = transfer_module.canonical_json_bytes(snapshot)
    guard = transfer_module.build_guard(snapshot, snapshot_bytes)
    validated = transfer_module.validate_transfer(
        snapshot,
        snapshot_bytes,
        guard,
        expected_snapshot_sha256=hashlib.sha256(snapshot_bytes).hexdigest(),
        confirmed_transfer_id=TRANSFER_ID,
        validated_at=NOW,
        **panel_kwargs,
    )
    target = FakeTarget()
    times = iter((NOW, NOW + timedelta(minutes=3)))

    with pytest.raises(transfer_module.TransferError) as exc_info:
        asyncio.run(
            transfer_module.run_import_transaction(
                target,
                validated,
                panel_fetched_at=NOW,
                clock=lambda: next(times),
            )
        )

    assert error_code(exc_info) == "snapshot-state"
    assert target.events[-2:] == ["verify-before-commit", "rollback"]
    assert "commit" not in target.events


def test_panel_capture_expiring_while_waiting_for_lock_rolls_back_before_insert(
    transfer_module,
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    target = FakeTarget()

    with pytest.raises(transfer_module.TransferError) as exc_info:
        asyncio.run(
            transfer_module.run_import_transaction(
                target,
                validated,
                panel_fetched_at=NOW - timedelta(minutes=4),
                clock=lambda: NOW + timedelta(minutes=11, seconds=1),
            )
        )

    assert error_code(exc_info) == "panel-fetch-freshness"
    assert target.events == [
        "begin-serializable",
        "advisory-lock",
        "inspect-before",
        "rollback",
    ]


def test_panel_capture_expiring_during_import_rolls_back_before_commit(
    transfer_module,
) -> None:
    snapshot, snapshot_bytes, guard = build_transfer(transfer_module)
    validated = validate_transfer(transfer_module, snapshot, snapshot_bytes, guard)
    target = FakeTarget()
    times = iter(
        (
            NOW + timedelta(minutes=10),
            NOW + timedelta(minutes=11, seconds=1),
        )
    )

    with pytest.raises(transfer_module.TransferError) as exc_info:
        asyncio.run(
            transfer_module.run_import_transaction(
                target,
                validated,
                panel_fetched_at=NOW - timedelta(minutes=4),
                clock=lambda: next(times),
            )
        )

    assert error_code(exc_info) == "panel-fetch-freshness"
    assert target.events[-2:] == ["verify-before-commit", "rollback"]
    assert "commit" not in target.events


def test_strict_json_loader_rejects_duplicate_keys(transfer_module) -> None:
    duplicate = b'{"schema_version":1,"schema_version":1}\n'

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.strict_json_loads(duplicate, document_name="snapshot")

    assert error_code(exc_info) == "invalid-json"


def test_source_and_target_transactions_pin_the_public_schema() -> None:
    repository = Path(__file__).resolve().parents[1]
    source = (repository / "scripts" / "bedolaga_state_transfer.py").read_text(
        encoding="utf-8"
    )

    assert source.count('text("SET LOCAL search_path TO public")') == 2


def test_vendor_tree_is_exact_pinned_v3651(transfer_module) -> None:
    repository = Path(__file__).resolve().parents[1]
    vendor_root = (
        repository
        / "infra"
        / "bedolaga"
        / "vendor"
        / "remnawave-bedolaga-telegram-bot"
    )

    result = transfer_module.inspect_vendor_tree(vendor_root)

    assert result == {
        "version": "3.65.1",
        "alembic_head": TARGET_HEAD,
        "commit": "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a",
    }


def test_target_trial_encoding_matches_upstream_crud() -> None:
    repository = Path(__file__).resolve().parents[1]
    crud_source = (
        repository
        / "infra"
        / "bedolaga"
        / "vendor"
        / "remnawave-bedolaga-telegram-bot"
        / "app"
        / "database"
        / "crud"
        / "subscription.py"
    ).read_text(encoding="utf-8")
    trial_function = crud_source.split("async def create_trial_subscription", 1)[1].split(
        "async def _revive_paid_subscription", 1
    )[0]

    assert "status=SubscriptionStatus.ACTIVE.value" in trial_function
    assert "is_trial=True" in trial_function


def test_public_errors_never_contain_pii_or_database_secrets(transfer_module) -> None:
    pii = "800000001"
    secret = "postgresql://user:super-secret@example/res_connect"
    rows = source_rows()
    rows["users"][0]["telegram_id"] = 0

    with pytest.raises(transfer_module.TransferError) as exc_info:
        build_transfer(transfer_module, rows)

    rendered = f"{exc_info.value.code}:{exc_info.value.public_message}"
    assert pii not in rendered
    assert secret not in rendered


def test_atomic_writer_refuses_to_overwrite_existing_artifact(
    transfer_module, tmp_path: Path
) -> None:
    path = tmp_path / "snapshot.json"
    transfer_module.write_private_new_file(path, b"first\n")

    with pytest.raises(transfer_module.TransferError) as exc_info:
        transfer_module.write_private_new_file(path, b"second\n")

    assert path.read_bytes() == b"first\n"
    assert error_code(exc_info) == "artifact-exists"
