from fastapi.testclient import TestClient
from sqlalchemy import select

from res_connect_api import main as main_module
from res_connect_api.database import SessionLocal
from res_connect_api.main import app, authenticated_session_payload, remnawave_user_for
from res_connect_api.models import ConsentGrant, RemnawaveUserMapping, User, UserSegment


class RecordingManualGateway:
    def __init__(self) -> None:
        self.remote = {
            "uuid": "11111111-1111-4111-8111-111111111111",
            "shortUuid": "manual-one",
            "username": "manual_grant",
            "telegramId": None,
            "expireAt": "2030-01-01T00:00:00Z",
            "trafficLimitBytes": 123456,
            "activeInternalSquads": [{"uuid": "squad-1", "name": "friends"}],
        }
        self.link_calls: list[tuple[str, int]] = []

    def resolve_user(self, identifier: str) -> dict:
        if identifier in {self.remote["uuid"], self.remote["shortUuid"], self.remote["username"]}:
            return dict(self.remote)
        return {}

    def link_user_telegram_id(self, user_uuid: str, telegram_id: int) -> dict:
        self.link_calls.append((user_uuid, telegram_id))
        self.remote["telegramId"] = telegram_id
        return dict(self.remote)


def test_manual_link_requires_its_explicit_feature_flag():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/internal/manual-links",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json={
                "actor_telegram_id": 710001,
                "target_telegram_id": 710002,
                "identifier": "manual-one",
            },
        )

    assert response.status_code == 503


def test_manual_link_is_admin_only_idempotent_and_preserves_entitlement(monkeypatch):
    gateway = RecordingManualGateway()
    monkeypatch.setattr(main_module.settings, "manual_link_write_enabled", True)
    monkeypatch.setattr(main_module.settings, "manual_link_admin_telegram_ids", "710001")
    monkeypatch.setattr(main_module.settings, "remnawave_mode", "production")
    monkeypatch.setattr(main_module, "HttpRemnawaveGateway", lambda _settings: gateway)
    payload = {
        "actor_telegram_id": 710001,
        "target_telegram_id": 710002,
        "identifier": "manual-one",
    }

    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/internal/manual-links",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json={**payload, "actor_telegram_id": 710003},
        )
        first = client.post(
            "/api/v1/internal/manual-links",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json=payload,
        )
        second = client.post(
            "/api/v1/internal/manual-links",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json=payload,
        )

    assert denied.status_code == 403
    assert first.status_code == second.status_code == 200
    assert gateway.link_calls == [(gateway.remote["uuid"], 710002)]
    assert gateway.remote["expireAt"] == "2030-01-01T00:00:00Z"
    assert gateway.remote["trafficLimitBytes"] == 123456
    assert gateway.remote["activeInternalSquads"] == [{"uuid": "squad-1", "name": "friends"}]

    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == 710002))
        mapping = session.scalar(
            select(RemnawaveUserMapping).where(
                RemnawaveUserMapping.remnawave_user_uuid == gateway.remote["uuid"]
            )
        )
        assert user is not None and user.segment == UserSegment.PRIVILEGED.value
        assert mapping is not None and mapping.user_id == user.id
        assert mapping.management_mode == "manual"


def test_manual_subscription_keeps_cabinet_access_but_blocks_checkout():
    with SessionLocal() as session:
        user = User(
            telegram_id=710004,
            display_name="Manual user",
            segment=UserSegment.PRIVILEGED.value,
        )
        session.add(user)
        session.flush()
        session.add(
            RemnawaveUserMapping(
                user_id=user.id,
                remnawave_user_uuid="manual-session-user",
                remnawave_username="manual-session",
                segment=UserSegment.PRIVILEGED.value,
                management_mode="manual",
            )
        )
        session.add_all(
            ConsentGrant(user_id=user.id, document_type=document_type, document_version=document_version)
            for document_type, document_version in {
                "terms": main_module.settings.terms_version,
                "privacy": main_module.settings.privacy_version,
                "personal_data": main_module.settings.personal_data_consent_version,
            }.items()
        )
        session.commit()
        session.refresh(user)

        payload = authenticated_session_payload(session, user)

    assert payload["cabinet_authorized"] is True
    assert payload["checkout_authorized"] is False
    assert payload["checkout_block_reason"] == "manual_subscription"


def test_profile_lookup_uses_the_targeted_telegram_endpoint(monkeypatch):
    class TargetedGateway:
        def list_users(self):
            raise AssertionError("paginated list lookup must not be used")

        def get_users_by_telegram_id(self, telegram_id: int):
            assert telegram_id == 710005
            return [{"uuid": "targeted-user", "telegramId": telegram_id}]

    monkeypatch.setattr(main_module, "HttpRemnawaveGateway", lambda _settings: TargetedGateway())
    monkeypatch.setattr(main_module.settings, "remnawave_mode", "read_only")
    with SessionLocal() as session:
        user = User(telegram_id=710005, display_name="Targeted lookup")
        session.add(user)
        session.commit()
        assert remnawave_user_for(session, user) == {"uuid": "targeted-user", "telegramId": 710005}
