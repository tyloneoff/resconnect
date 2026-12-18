from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote
from uuid import UUID

import httpx

from .config import Settings


class ReadOnlyOperationError(RuntimeError):
    pass


class RemnawaveGateway(Protocol):
    def list_users(self) -> list[dict[str, Any]]: ...
    def get_user(self, user_uuid: str) -> dict[str, Any]: ...
    def get_users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]: ...
    def resolve_user(self, identifier: str) -> dict[str, Any]: ...
    def link_user_telegram_id(self, user_uuid: str, telegram_id: int) -> dict[str, Any]: ...
    def create_user(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    def extend_user(self, user_uuid: str, days: int) -> dict[str, Any]: ...
    def disable_user(self, user_uuid: str) -> None: ...
    def get_subscription(self, user_uuid: str) -> dict[str, Any]: ...
    def get_user_devices(self, user_uuid: str) -> list[dict[str, Any]]: ...
    def delete_user_device(self, user_uuid: str, hwid: str) -> list[dict[str, Any]]: ...
    def delete_all_user_devices(self, user_uuid: str) -> list[dict[str, Any]]: ...
    def get_user_bandwidth(self, user_uuid: str) -> dict[str, int]: ...
    def get_user_bandwidth_series(self, user_uuid: str, start: str, end: str) -> dict[str, Any]: ...
    def get_user_request_history(self, user_uuid: str) -> list[dict[str, Any]]: ...
    def update_user_email(self, user_uuid: str, email: str) -> None: ...


@dataclass
class MockRemnawaveGateway:
    users: list[dict[str, Any]] | None = None

    def list_users(self) -> list[dict[str, Any]]:
        return list(self.users or [])

    def get_user(self, user_uuid: str) -> dict[str, Any]:
        return next((u for u in self.list_users() if str(u.get("uuid")) == user_uuid), {})

    def get_users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        return [user for user in self.list_users() if user.get("telegramId") == telegram_id]

    def resolve_user(self, identifier: str) -> dict[str, Any]:
        needle = identifier.strip()
        return next(
            (
                user
                for user in self.list_users()
                if needle in {
                    str(user.get("uuid") or ""),
                    str(user.get("shortUuid") or ""),
                    str(user.get("username") or ""),
                }
            ),
            {},
        )

    def link_user_telegram_id(self, user_uuid: str, telegram_id: int) -> dict[str, Any]:
        users = self.users or []
        for index, user in enumerate(users):
            if str(user.get("uuid") or "") == user_uuid:
                updated = {**user, "telegramId": telegram_id}
                users[index] = updated
                self.users = users
                return updated
        return {}

    def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"uuid": "mock-commercial-user", **payload}

    def extend_user(self, user_uuid: str, days: int) -> dict[str, Any]:
        return {"uuid": user_uuid, "extendedDays": days}

    def disable_user(self, user_uuid: str) -> None:
        return None

    def get_subscription(self, user_uuid: str) -> dict[str, Any]:
        return {"status": "ACTIVE", "userUuid": user_uuid}

    def get_user_devices(self, user_uuid: str) -> list[dict[str, Any]]:
        return []

    def delete_user_device(self, user_uuid: str, hwid: str) -> list[dict[str, Any]]:
        return []

    def delete_all_user_devices(self, user_uuid: str) -> list[dict[str, Any]]:
        return []

    def get_user_bandwidth(self, user_uuid: str) -> dict[str, int]:
        return {"used": 0}

    def get_user_bandwidth_series(self, user_uuid: str, start: str, end: str) -> dict[str, Any]:
        return {"categories": [], "sparklineData": [], "topNodes": [], "series": []}

    def get_user_request_history(self, user_uuid: str) -> list[dict[str, Any]]:
        return []

    def update_user_email(self, user_uuid: str, email: str) -> None:
        return None


class HttpRemnawaveGateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _write(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if self.settings.remnawave_mode != "production" or not self.settings.remnawave_write_enabled:
            raise ReadOnlyOperationError("Remnawave write operations are disabled.")
        return self._request(method, path, **kwargs)

    def _manual_link_write(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if self.settings.remnawave_mode != "production" or not self.settings.manual_link_write_enabled:
            raise ReadOnlyOperationError("Manual Remnawave linking is disabled.")
        return self._request(method, path, **kwargs)

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.settings.remnawave_base_url or not self.settings.remnawave_token:
            raise RuntimeError("Remnawave credentials are not configured.")
        headers = {"Authorization": f"Bearer {self.settings.remnawave_token}"}
        with httpx.Client(
            base_url=self.settings.remnawave_base_url.rstrip("/") + "/api",
            headers=headers,
            timeout=self.settings.remnawave_timeout_seconds,
        ) as client:
            response = client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json() if response.content else {}

    @staticmethod
    def _devices_from_payload(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            return []
        response = payload.get("response", payload)
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            devices = response.get("devices", [])
            return devices if isinstance(devices, list) else []
        return []

    def list_users(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/users")
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            return []
        response = payload.get("response", payload)
        if isinstance(response, list):
            return response
        if isinstance(response, dict):
            users = response.get("users", [])
            return users if isinstance(users, list) else []
        return []

    def get_user(self, user_uuid: str) -> dict[str, Any]:
        payload = self._request("GET", f"/users/{user_uuid}")
        if not isinstance(payload, dict):
            return {}
        response = payload.get("response", payload)
        return response if isinstance(response, dict) else {}

    def get_users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/users/by-telegram-id/{telegram_id}")
        if not isinstance(payload, dict):
            return []
        response = payload.get("response", payload)
        return response if isinstance(response, list) else []

    def resolve_user(self, identifier: str) -> dict[str, Any]:
        value = identifier.strip()
        if not value:
            return {}
        paths: list[str] = []
        try:
            UUID(value)
        except ValueError:
            pass
        else:
            paths.append(f"/users/{quote(value, safe='')}")
        paths.extend(
            [
                f"/users/by-short-uuid/{quote(value, safe='')}",
                f"/users/by-username/{quote(value, safe='')}",
            ]
        )
        for path in paths:
            try:
                payload = self._request("GET", path)
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    continue
                raise
            if not isinstance(payload, dict):
                continue
            response = payload.get("response", payload)
            if isinstance(response, dict) and str(response.get("uuid") or "").strip():
                return response
        return {}

    def link_user_telegram_id(self, user_uuid: str, telegram_id: int) -> dict[str, Any]:
        payload = self._manual_link_write(
            "PATCH",
            "/users",
            json={"uuid": user_uuid, "telegramId": telegram_id},
        )
        response = payload.get("response", payload) if isinstance(payload, dict) else {}
        return response if isinstance(response, dict) else {}

    def create_user(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self._write("POST", "/users", json=payload)
        response = result.get("response", result) if isinstance(result, dict) else {}
        return response if isinstance(response, dict) else {}

    def extend_user(self, user_uuid: str, days: int) -> dict[str, Any]:
        return self._write("PATCH", "/users", json={"uuid": user_uuid, "extendDays": days})

    def disable_user(self, user_uuid: str) -> None:
        self._write("POST", f"/users/{user_uuid}/disable")

    def get_subscription(self, user_uuid: str) -> dict[str, Any]:
        return self._request("GET", f"/users/{user_uuid}")

    def get_user_devices(self, user_uuid: str) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/hwid/devices/{quote(user_uuid, safe='')}")
        return self._devices_from_payload(payload)

    def delete_user_device(self, user_uuid: str, hwid: str) -> list[dict[str, Any]]:
        payload = self._write(
            "POST",
            "/hwid/devices/delete",
            json={"userUuid": user_uuid, "hwid": hwid},
        )
        return self._devices_from_payload(payload)

    def delete_all_user_devices(self, user_uuid: str) -> list[dict[str, Any]]:
        payload = self._write(
            "POST",
            "/hwid/devices/delete-all",
            json={"userUuid": user_uuid},
        )
        return self._devices_from_payload(payload)

    def get_user_bandwidth(self, user_uuid: str) -> dict[str, int]:
        return self._request("GET", f"/users/{user_uuid}")

    def get_user_bandwidth_series(self, user_uuid: str, start: str, end: str) -> dict[str, Any]:
        payload = self._request("GET", f"/bandwidth-stats/users/{user_uuid}", params={"start": start, "end": end, "topNodesLimit": 4})
        if not isinstance(payload, dict):
            return {}
        response = payload.get("response", payload)
        return response if isinstance(response, dict) else {}

    def get_user_request_history(self, user_uuid: str) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/users/{user_uuid}/subscription-request-history")
        if not isinstance(payload, dict):
            return []
        response = payload.get("response", payload)
        if not isinstance(response, dict):
            return []
        records = response.get("records", [])
        return records if isinstance(records, list) else []

    def update_user_email(self, user_uuid: str, email: str) -> None:
        self._write("POST", "/users/bulk/update", json={"uuids": [user_uuid], "fields": {"email": email}})
