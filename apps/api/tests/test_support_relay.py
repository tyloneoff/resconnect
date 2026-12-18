from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from res_connect_api.database import Base, SessionLocal, engine
from res_connect_api.main import app
from res_connect_api.models import SupportRelayBinding, SupportRelayDelivery, now_utc


ENDPOINT = "/api/v1/internal/support-relay/bindings"
DELIVERY_ENDPOINT = "/api/v1/internal/support-relay/deliveries"
SECRET = {"X-Bot-Secret": "local-bot-service-secret"}


@pytest.fixture(autouse=True)
def clean_support_relay_bindings():
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        session.execute(delete(SupportRelayDelivery))
        session.execute(delete(SupportRelayBinding))
        session.commit()
    yield
    with SessionLocal() as session:
        session.execute(delete(SupportRelayDelivery))
        session.execute(delete(SupportRelayBinding))
        session.commit()


def binding_payload(
    *,
    group_chat_id: int = -1001234567890,
    group_message_id: int = 321,
    user_chat_id: int = 987654321,
    user_message_id: int = 123,
) -> dict[str, int]:
    return {
        "group_chat_id": group_chat_id,
        "group_message_id": group_message_id,
        "user_chat_id": user_chat_id,
        "user_message_id": user_message_id,
    }


def test_support_relay_upsert_is_authenticated_idempotent_and_exact() -> None:
    payload = binding_payload()
    with TestClient(app) as client:
        assert client.post(ENDPOINT, json=payload).status_code == 401
        assert client.post(
            ENDPOINT,
            headers={"X-Bot-Secret": "wrong"},
            json=payload,
        ).status_code == 401

        first = client.post(ENDPOINT, headers=SECRET, json=payload)
        replay = client.post(ENDPOINT, headers=SECRET, json=payload)
        conflict = client.post(
            ENDPOINT,
            headers=SECRET,
            json={**payload, "user_chat_id": 111222333},
        )
        resolved = client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={
                "group_chat_id": payload["group_chat_id"],
                "group_message_id": payload["group_message_id"],
            },
        )
        wrong_group = client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={
                "group_chat_id": -1001234567891,
                "group_message_id": payload["group_message_id"],
            },
        )

    assert first.status_code == replay.status_code == resolved.status_code == 200
    assert first.json()["created"] is True
    assert replay.json()["created"] is False
    assert first.json()["id"] == replay.json()["id"]
    assert resolved.json()["user_chat_id"] == payload["user_chat_id"]
    assert resolved.json()["user_message_id"] == payload["user_message_id"]
    assert conflict.status_code == 409
    assert wrong_group.status_code == 404


def test_support_relay_upsert_uses_source_message_as_idempotency_key() -> None:
    payload = binding_payload()
    retry_with_another_copy = {
        **payload,
        "group_message_id": payload["group_message_id"] + 1,
    }
    with TestClient(app) as client:
        first = client.post(ENDPOINT, headers=SECRET, json=payload)
        replay = client.post(ENDPOINT, headers=SECRET, json=retry_with_another_copy)

    assert first.status_code == replay.status_code == 200
    assert replay.json()["created"] is False
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["group_message_id"] == payload["group_message_id"]
    with SessionLocal() as session:
        assert len(session.scalars(select(SupportRelayBinding)).all()) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("group_chat_id", 1),
        ("group_chat_id", 0),
        ("group_message_id", 0),
        ("user_chat_id", 0),
        ("user_message_id", -1),
    ],
)
def test_support_relay_upsert_rejects_invalid_telegram_ids(field: str, value: int) -> None:
    with TestClient(app) as client:
        response = client.post(
            ENDPOINT,
            headers=SECRET,
            json={**binding_payload(), field: value},
        )

    assert response.status_code == 422


def test_support_relay_resolve_requires_secret_and_valid_ids() -> None:
    with TestClient(app) as client:
        assert client.get(
            f"{ENDPOINT}/resolve",
            params={"group_chat_id": -1001, "group_message_id": 1},
        ).status_code == 401
        assert client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={"group_chat_id": 1001, "group_message_id": 1},
        ).status_code == 422
        assert client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={"group_chat_id": -1001, "group_message_id": 0},
        ).status_code == 422


def test_support_relay_delivery_claim_and_mark_prevent_duplicate_delivery() -> None:
    claim_payload = {
        "group_chat_id": -1001234567890,
        "group_message_id": 801,
        "lease_seconds": 120,
    }
    with TestClient(app) as client:
        assert client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            json=claim_payload,
        ).status_code == 401

        first = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        concurrent_retry = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        assert first.status_code == concurrent_retry.status_code == 200
        lease_token = first.json()["lease_token"]
        assert first.json()["claimed"] is True
        assert len(lease_token) == 32
        assert concurrent_retry.json()["claimed"] is False
        assert concurrent_retry.json()["status"] == "PROCESSING"
        assert concurrent_retry.json()["lease_token"] is None

        mark_payload = {
            "group_chat_id": claim_payload["group_chat_id"],
            "group_message_id": claim_payload["group_message_id"],
            "lease_token": lease_token,
            "delivered_message_id": 991,
        }
        assert client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            json=mark_payload,
        ).status_code == 401
        marked = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json=mark_payload,
        )
        repeated_mark = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json=mark_payload,
        )
        duplicate_claim = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        conflicting_receipt = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json={**mark_payload, "delivered_message_id": 992},
        )

    assert marked.status_code == repeated_mark.status_code == duplicate_claim.status_code == 200
    assert marked.json()["marked"] is True
    assert marked.json()["status"] == "DELIVERED"
    assert marked.json()["delivered_message_id"] == 991
    assert repeated_mark.json()["marked"] is False
    assert duplicate_claim.json()["claimed"] is False
    assert duplicate_claim.json()["status"] == "DELIVERED"
    assert duplicate_claim.json()["lease_token"] is None
    assert conflicting_receipt.status_code == 409


def test_support_relay_delivery_release_allows_safe_retry() -> None:
    claim_payload = {
        "group_chat_id": -1001234567890,
        "group_message_id": 802,
    }
    with TestClient(app) as client:
        first = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        old_token = first.json()["lease_token"]
        released = client.post(
            f"{DELIVERY_ENDPOINT}/release",
            headers=SECRET,
            json={**claim_payload, "lease_token": old_token},
        )
        retry = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        new_token = retry.json()["lease_token"]
        stale_mark = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json={
                **claim_payload,
                "lease_token": old_token,
                "delivered_message_id": 993,
            },
        )
        marked = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json={
                **claim_payload,
                "lease_token": new_token,
                "delivered_message_id": 993,
            },
        )

    assert first.status_code == released.status_code == retry.status_code == marked.status_code == 200
    assert released.json()["released"] is True
    assert released.json()["lease_token"] is None
    assert retry.json()["claimed"] is True
    assert new_token != old_token
    assert stale_mark.status_code == 409


def test_support_relay_delivery_expired_lease_freezes_ambiguous_retry() -> None:
    claim_payload = {
        "group_chat_id": -1001234567890,
        "group_message_id": 803,
    }
    with TestClient(app) as client:
        first = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        old_token = first.json()["lease_token"]
        with SessionLocal() as session:
            row = session.scalar(
                select(SupportRelayDelivery).where(
                    SupportRelayDelivery.group_chat_id == claim_payload["group_chat_id"],
                    SupportRelayDelivery.group_message_id == claim_payload["group_message_id"],
                )
            )
            assert row is not None
            row.lease_until = now_utc() - timedelta(seconds=1)
            session.commit()

        unknown = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        repeated_claim = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=claim_payload,
        )
        late_receipt = client.post(
            f"{DELIVERY_ENDPOINT}/mark-delivered",
            headers=SECRET,
            json={
                **claim_payload,
                "lease_token": old_token,
                "delivered_message_id": 994,
            },
        )

    assert unknown.status_code == repeated_claim.status_code == late_receipt.status_code == 200
    assert unknown.json()["claimed"] is False
    assert unknown.json()["status"] == "UNKNOWN"
    assert unknown.json()["lease_token"] is None
    assert repeated_claim.json()["claimed"] is False
    assert repeated_claim.json()["status"] == "UNKNOWN"
    assert late_receipt.json()["marked"] is True
    assert late_receipt.json()["status"] == "DELIVERED"


@pytest.mark.parametrize(
    "payload",
    [
        {"group_chat_id": 1001, "group_message_id": 1},
        {"group_chat_id": -1001, "group_message_id": 0},
        {"group_chat_id": -1001, "group_message_id": 1, "lease_seconds": 14},
        {"group_chat_id": -1001, "group_message_id": 1, "lease_seconds": 301},
    ],
)
def test_support_relay_delivery_claim_validates_input(payload: dict[str, int]) -> None:
    with TestClient(app) as client:
        response = client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=payload,
        )

    assert response.status_code == 422


def test_support_relay_prune_deletes_only_expired_bindings() -> None:
    old = binding_payload(group_message_id=401, user_message_id=201)
    fresh = binding_payload(group_message_id=402, user_message_id=202)
    with TestClient(app) as client:
        assert client.post(ENDPOINT, headers=SECRET, json=old).status_code == 200
        assert client.post(ENDPOINT, headers=SECRET, json=fresh).status_code == 200

        with SessionLocal() as session:
            old_row = session.scalar(
                select(SupportRelayBinding).where(
                    SupportRelayBinding.group_chat_id == old["group_chat_id"],
                    SupportRelayBinding.group_message_id == old["group_message_id"],
                )
            )
            assert old_row is not None
            old_row.created_at = now_utc() - timedelta(days=31)
            session.commit()

        assert client.delete(ENDPOINT, params={"retention_days": 30}).status_code == 401
        pruned = client.delete(
            ENDPOINT,
            headers=SECRET,
            params={"retention_days": 30},
        )
        old_resolved = client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={
                "group_chat_id": old["group_chat_id"],
                "group_message_id": old["group_message_id"],
            },
        )
        fresh_resolved = client.get(
            f"{ENDPOINT}/resolve",
            headers=SECRET,
            params={
                "group_chat_id": fresh["group_chat_id"],
                "group_message_id": fresh["group_message_id"],
            },
        )

    assert pruned.status_code == 200
    assert pruned.json() == {
        "deleted": 1,
        "deleted_deliveries": 0,
        "retention_days": 30,
    }
    assert old_resolved.status_code == 404
    assert fresh_resolved.status_code == 200


def test_support_relay_prune_deletes_expired_delivery_receipts() -> None:
    old = {"group_chat_id": -1001234567890, "group_message_id": 901}
    fresh = {"group_chat_id": -1001234567890, "group_message_id": 902}
    with TestClient(app) as client:
        assert client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=old,
        ).status_code == 200
        assert client.post(
            f"{DELIVERY_ENDPOINT}/claim",
            headers=SECRET,
            json=fresh,
        ).status_code == 200

        with SessionLocal() as session:
            old_row = session.scalar(
                select(SupportRelayDelivery).where(
                    SupportRelayDelivery.group_chat_id == old["group_chat_id"],
                    SupportRelayDelivery.group_message_id == old["group_message_id"],
                )
            )
            assert old_row is not None
            old_row.created_at = now_utc() - timedelta(days=31)
            session.commit()

        pruned = client.delete(
            ENDPOINT,
            headers=SECRET,
            params={"retention_days": 30},
        )

    assert pruned.status_code == 200
    assert pruned.json() == {
        "deleted": 0,
        "deleted_deliveries": 1,
        "retention_days": 30,
    }
    with SessionLocal() as session:
        remaining = session.scalars(select(SupportRelayDelivery)).all()
        assert [(row.group_chat_id, row.group_message_id) for row in remaining] == [
            (fresh["group_chat_id"], fresh["group_message_id"]),
        ]


@pytest.mark.parametrize("retention_days", [0, 366])
def test_support_relay_prune_validates_retention_days(retention_days: int) -> None:
    with TestClient(app) as client:
        response = client.delete(
            ENDPOINT,
            headers=SECRET,
            params={"retention_days": retention_days},
        )

    assert response.status_code == 422


def test_support_relay_schema_stores_only_routing_metadata() -> None:
    assert set(SupportRelayBinding.__table__.columns.keys()) == {
        "id",
        "group_chat_id",
        "group_message_id",
        "user_chat_id",
        "user_message_id",
        "created_at",
    }
    assert set(SupportRelayDelivery.__table__.columns.keys()) == {
        "id",
        "group_chat_id",
        "group_message_id",
        "status",
        "lease_token",
        "lease_until",
        "delivered_message_id",
        "created_at",
        "delivered_at",
    }
