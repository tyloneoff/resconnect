from __future__ import annotations

from fastapi.testclient import TestClient

from res_connect_api import main as main_module
from res_connect_api.database import SessionLocal
from res_connect_api.gateways import HttpRemnawaveGateway
from res_connect_api.main import app
from res_connect_api.models import User, UserSegment


class RecordingDeviceGateway:
    user_uuid = "11111111-1111-4111-8111-111111111111"

    def __init__(self, telegram_id: int) -> None:
        self.telegram_id = telegram_id
        self.devices = [
            {
                "hwid": "phone:one",
                "deviceModel": "Pixel",
                "platform": "Android",
                "appName": "Happ",
            },
            {
                "hwid": "laptop+two",
                "deviceModel": "ThinkPad",
                "platform": "Windows",
                "appName": "Happ",
            },
        ]
        self.deleted: list[tuple[str, str]] = []

    def get_users_by_telegram_id(self, telegram_id: int) -> list[dict]:
        if telegram_id != self.telegram_id:
            return []
        return [{"uuid": self.user_uuid, "telegramId": telegram_id}]

    def get_user_devices(self, user_uuid: str) -> list[dict]:
        assert user_uuid == self.user_uuid
        return list(self.devices)

    def delete_user_device(self, user_uuid: str, hwid: str) -> list[dict]:
        assert user_uuid == self.user_uuid
        self.deleted.append((user_uuid, hwid))
        self.devices = [device for device in self.devices if device["hwid"] != hwid]
        return list(self.devices)


class LiveCheckoutSubscriptionGateway:
    user_uuid = "33333333-3333-4333-8333-333333333333"

    def __init__(self, telegram_id: int) -> None:
        self.telegram_id = telegram_id
        self.device_limit = 2

    def get_users_by_telegram_id(self, telegram_id: int) -> list[dict]:
        if telegram_id != self.telegram_id:
            return []
        return [
            {
                "uuid": self.user_uuid,
                "telegramId": telegram_id,
                "status": "ACTIVE",
                "expireAt": "2030-01-01T00:00:00Z",
                "hwidDeviceLimit": self.device_limit,
                "description": "res-connect-entitlements:" + "a" * 64,
                "subscriptionUrl": "https://admin.vpn.example.com/sub/checkout-owned",
            }
        ]

    def get_user_devices(self, user_uuid: str) -> list[dict]:
        assert user_uuid == self.user_uuid
        return []


def test_device_delete_updates_remnawave_and_returns_authoritative_count(monkeypatch) -> None:
    telegram_id = 720001
    gateway = RecordingDeviceGateway(telegram_id)
    monkeypatch.setattr(main_module.settings, "remnawave_mode", "production")
    monkeypatch.setattr(main_module, "HttpRemnawaveGateway", lambda _settings: gateway)

    with TestClient(app) as client:
        response = client.delete(
            "/api/v1/me/devices/phone%3Aone",
            headers={"X-Telegram-Id": str(telegram_id)},
        )
        missing = client.delete(
            "/api/v1/me/devices/phone%3Aone",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 200
    assert response.json()["devices_count"] == 1
    assert [device["id"] for device in response.json()["devices"]] == ["laptop+two"]
    assert gateway.deleted == [(gateway.user_uuid, "phone:one")]
    assert missing.status_code == 404


def test_checkout_owned_cabinet_reads_updated_device_limit_live_from_remnawave(
    monkeypatch,
) -> None:
    telegram_id = 720003
    gateway = LiveCheckoutSubscriptionGateway(telegram_id)
    monkeypatch.setattr(main_module.settings, "remnawave_mode", "production")
    monkeypatch.setattr(main_module, "HttpRemnawaveGateway", lambda _settings: gateway)

    with TestClient(app) as client:
        before = client.get(
            "/api/v1/me/subscription",
            headers={"X-Telegram-Id": str(telegram_id)},
        )
        gateway.device_limit = 4
        after = client.get(
            "/api/v1/me/subscription",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert before.status_code == after.status_code == 200
    assert before.json()["device_limit"] == 2
    assert after.json()["device_limit"] == 4
    assert after.json()["source"] == "remnawave"
    assert after.json()["access_type"] == "PAID"


def test_legacy_device_delete_fails_closed(monkeypatch) -> None:
    telegram_id = 720002
    with SessionLocal() as session:
        user = User(
            telegram_id=telegram_id,
            display_name="Protected legacy user",
            segment=UserSegment.LEGACY.value,
        )
        session.add(user)
        session.commit()

    monkeypatch.setattr(main_module.settings, "remnawave_mode", "production")
    with TestClient(app) as client:
        response = client.delete(
            "/api/v1/me/devices/device-one",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 403


def test_remnawave_device_delete_uses_current_openapi_contract(monkeypatch) -> None:
    gateway = HttpRemnawaveGateway(main_module.settings)
    observed: list[tuple[str, str, dict]] = []

    def record_write(method: str, path: str, **_kwargs: object) -> dict:
        observed.append((method, path, _kwargs["json"]))
        return {"response": {"total": 0, "devices": []}}

    monkeypatch.setattr(gateway, "_write", record_write)
    gateway.delete_user_device("user/id", "device?one")

    assert observed == [
        (
            "POST",
            "/hwid/devices/delete",
            {"userUuid": "user/id", "hwid": "device?one"},
        )
    ]
