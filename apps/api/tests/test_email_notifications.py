from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from res_connect_api import main as main_module
from res_connect_api.database import SessionLocal
from res_connect_api.main import app
from res_connect_api.models import ClientApp, EmailLoginChallenge, NotificationOutbox, User, UserSegment, VerificationStatus, now_utc


def test_email_can_be_verified_for_a_managed_profile():
    with TestClient(app) as client:
        headers = {"X-Telegram-Id": "880001"}
        started = client.post("/api/v1/me/email/start", headers=headers, json={"email": "User@Example.com"})
        assert started.status_code == 200
        challenge = started.json()
        verified = client.post(
            "/api/v1/me/email/verify",
            headers=headers,
            json={"request_id": challenge["request_id"], "code": challenge["demo_code"]},
        )
        assert verified.status_code == 200
        assert verified.json()["email"] == "user@example.com"


def test_legacy_email_update_is_rejected_before_consuming_challenge():
    headers = {"X-Telegram-Id": "880005"}
    with TestClient(app) as client:
        started = client.post("/api/v1/me/email/start", headers=headers, json={"email": "legacy@example.com"})
        assert started.status_code == 200
        challenge = started.json()

        with SessionLocal() as session:
            user = session.scalar(select(User).where(User.telegram_id == 880005))
            assert user is not None
            user.segment = UserSegment.LEGACY.value
            session.commit()

        rejected = client.post(
            "/api/v1/me/email/verify",
            headers=headers,
            json={"request_id": challenge["request_id"], "code": challenge["demo_code"]},
        )
        assert rejected.status_code == 403

        with SessionLocal() as session:
            user = session.scalar(select(User).where(User.telegram_id == 880005))
            saved_challenge = session.get(EmailLoginChallenge, challenge["request_id"])
            assert user is not None and user.email is None
            assert saved_challenge is not None
            assert saved_challenge.consumed_at is None
        assert saved_challenge.attempts == 0


def test_checkout_owned_profile_email_is_synced_to_remnawave(monkeypatch):
    synced: list[tuple[str, str]] = []

    class RecordingGateway:
        def update_user_email(self, user_uuid: str, email: str) -> None:
            synced.append((user_uuid, email))

    monkeypatch.setattr(main_module.settings, "remnawave_write_enabled", True)
    monkeypatch.setattr(
        main_module,
        "remnawave_user_for",
        lambda _session, _user: {
            "uuid": "checkout-owned-uuid",
            "telegramId": 880008,
            "tag": "RES_CONNECT",
            "description": "res-connect-checkout:" + "a" * 64,
        },
    )
    monkeypatch.setattr(main_module, "HttpRemnawaveGateway", lambda _settings: RecordingGateway())

    with TestClient(app) as client:
        headers = {"X-Telegram-Id": "880008"}
        started = client.post("/api/v1/me/email/start", headers=headers, json={"email": "sync@example.com"})
        assert started.status_code == 200
        verified = client.post(
            "/api/v1/me/email/verify",
            headers=headers,
            json={"request_id": started.json()["request_id"], "code": started.json()["demo_code"]},
        )

    assert verified.status_code == 200
    assert synced == [("checkout-owned-uuid", "sync@example.com")]


def test_all_writer_ownership_markers_allow_email_sync(monkeypatch):
    telegram_id = 880009
    remote = {
        "uuid": "writer-owned-uuid",
        "telegramId": telegram_id,
        "tag": "RES_CONNECT",
        "description": "",
    }
    monkeypatch.setattr(main_module, "remnawave_user_for", lambda *_args: remote)
    with TestClient(app):
        with SessionLocal() as session:
            user = User(telegram_id=telegram_id, display_name="Writer marker user")
            session.add(user)
            session.commit()
            user_id = user.id

        with SessionLocal() as session:
            user = session.get(User, user_id)
            assert user is not None
            for marker in ("checkout", "addon", "addon-revoked", "entitlements", "trial"):
                remote["description"] = f"res-connect-{marker}:" + "a" * 64
                assert main_module.remnawave_email_sync_uuid(session, user) == "writer-owned-uuid"
            remote["description"] = "Managed by RES Connect"
            assert main_module.remnawave_email_sync_uuid(session, user) is None


def test_profile_email_codes_are_redacted_after_ack_and_expiry():
    secret = {"X-Bot-Secret": "local-bot-service-secret"}
    with TestClient(app) as client:
        sent_start = client.post(
            "/api/v1/me/email/start",
            headers={"X-Telegram-Id": "880006"},
            json={"email": "redacted-sent@example.com"},
        ).json()
        claimed = client.post(
            "/api/v1/internal/notifications/claim",
            headers=secret,
            json={"worker_id": "redaction-worker", "limit": 100},
        ).json()
        sent_row = next(row for row in claimed if row["recipient"] == "redacted-sent@example.com")
        assert sent_start["demo_code"] in sent_row["body"]
        assert client.post(
            f"/api/v1/internal/notifications/{sent_row['id']}/ack",
            headers=secret,
            json={"worker_id": "redaction-worker", "outcome": "SENT"},
        ).status_code == 200

        expired_start = client.post(
            "/api/v1/me/email/start",
            headers={"X-Telegram-Id": "880007"},
            json={"email": "redacted-expired@example.com"},
        ).json()
        with SessionLocal() as session:
            expired_row = session.scalar(
                select(NotificationOutbox).where(NotificationOutbox.recipient == "redacted-expired@example.com")
            )
            assert expired_row is not None
            expired_row.expires_at = now_utc() - timedelta(seconds=1)
            expired_id = expired_row.id
            session.commit()

        client.post(
            "/api/v1/internal/notifications/claim",
            headers=secret,
            json={"worker_id": "expiry-worker", "limit": 100},
        )

        with SessionLocal() as session:
            sent_saved = session.get(NotificationOutbox, sent_row["id"])
            expired_saved = session.get(NotificationOutbox, expired_id)
            assert sent_saved is not None and sent_start["demo_code"] not in sent_saved.body
            assert sent_saved.body == "[redacted verification code]"
            assert expired_saved is not None and expired_start["demo_code"] not in expired_saved.body
            assert expired_saved.body == "[redacted expired verification code]"


def test_notification_claim_and_ack_is_leased_and_idempotent():
    secret = {"X-Bot-Secret": "local-bot-service-secret"}
    with TestClient(app) as client:
        client.post("/api/v1/payments/mock/success", headers={"X-Telegram-Id": "880002"}, json={"tariff_code": "plus", "provider_transaction_id": "notification-payment"})
        claimed = client.post("/api/v1/internal/notifications/claim", headers=secret, json={"worker_id": "test-worker", "limit": 100})
        assert claimed.status_code == 200
        payment_rows = [row for row in claimed.json() if row["recipient"] == "880002" and "Оплата подтверждена" in row["body"]]
        assert len(payment_rows) == 1
        notification_id = payment_rows[0]["id"]
        ack = client.post(f"/api/v1/internal/notifications/{notification_id}/ack", headers=secret, json={"worker_id": "test-worker", "outcome": "SENT"})
        assert ack.json()["status"] == "SENT"
        assert client.post(f"/api/v1/internal/notifications/{notification_id}/ack", headers=secret, json={"worker_id": "test-worker", "outcome": "SENT"}).status_code == 409


def test_non_hwid_apps_are_hidden_for_every_user():
    with TestClient(app) as client:
        with SessionLocal() as session:
            session.add(ClientApp(code="legacy-no-hwid", name="Legacy client", platforms=["ios"], hwid_supported=False, hwid_enabled_by_default=False, verification_status=VerificationStatus.VERIFIED.value, is_enabled=True))
            legacy = User(telegram_id=880003, display_name="Legacy", segment=UserSegment.LEGACY.value)
            session.add(legacy)
            session.commit()

        commercial = client.get("/api/v1/client-apps?platform=ios", headers={"X-Telegram-Id": "880004"}).json()
        legacy_apps = client.get("/api/v1/client-apps?platform=ios", headers={"X-Telegram-Id": "880003"}).json()
        assert "legacy-no-hwid" not in {row["code"] for row in commercial}
        assert "legacy-no-hwid" not in {row["code"] for row in legacy_apps}
        assert next(row for row in commercial if row["code"] == "happ")["recommended"] is True

def test_email_verification_locks_the_challenge_and_rejects_replay(monkeypatch):
    get = Session.get
    locked_challenges = []

    def record_challenge_lock(session, entity, ident, **kwargs):
        if entity is EmailLoginChallenge:
            locked_challenges.append(kwargs.get("with_for_update"))
        return get(session, entity, ident, **kwargs)

    monkeypatch.setattr(Session, "get", record_challenge_lock)
    headers = {"X-Telegram-Id": "880010"}
    email = {"email": "challenge-lock@example.com"}
    with TestClient(app) as client:
        started = client.post("/api/v1/me/email/start", headers=headers, json=email).json()
        link = {"request_id": started["request_id"], "code": started["demo_code"]}
        assert client.post("/api/v1/me/email/verify", headers=headers, json=link).status_code == 200
        assert client.post("/api/v1/me/email/verify", headers=headers, json=link).status_code == 400

        started = client.post("/api/v1/auth/email/start", json=email).json()
        login = {"request_id": started["request_id"], "code": started["demo_code"]}
        assert client.post("/api/v1/auth/email/verify", json=login).status_code == 200
        assert client.post("/api/v1/auth/email/verify", json=login).status_code == 400

    assert locked_challenges == [True, True, True, True]
