from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote
from uuid import UUID
from uuid import uuid5, NAMESPACE_URL

import httpx

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.domain import (
    SubscriptionProfile,
    SubscriptionStatus,
    TelegramActor,
)


class UserNotFound(RuntimeError):
    """Raised when a Telegram user is not linked to Remnawave."""


class RemnawaveAPIError(RuntimeError):
    """Raised when Remnawave API cannot serve the request."""


class RemnawaveGateway(Protocol):
    async def get_profile(self, actor: TelegramActor) -> SubscriptionProfile:
        """Return the VPN profile for a Telegram user."""

    async def link_telegram_id(self, identifier: str, telegram_id: int) -> SubscriptionProfile:
        """Attach Telegram ID to an existing Remnawave user."""


def build_gateway(settings: Settings) -> RemnawaveGateway:
    if settings.mock_mode:
        return MockRemnawaveGateway(settings)
    return HTTPRemnawaveGateway(settings)


class MockRemnawaveGateway:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def get_profile(self, actor: TelegramActor) -> SubscriptionProfile:
        seed = uuid5(NAMESPACE_URL, f"fractal:{actor.id}")
        short_uuid = seed.hex[:8]
        return SubscriptionProfile(
            telegram_id=actor.id,
            name=actor.full_name or "Fractal User",
            username=actor.username,
            short_uuid=short_uuid,
            uuid=str(seed),
            subscription_url=_subscription_url(self._settings.subscription_base_url, short_uuid),
            status=SubscriptionStatus.ACTIVE,
            plan_name="Демо Relocate",
            used_bytes=2_147_483_648,
            traffic_limit_bytes=10_737_418_240,
            connected_devices=1,
            device_limit=5,
            expires_at=datetime.now(tz=UTC) + timedelta(days=7, hours=3),
            balance_rub=0,
        )

    async def link_telegram_id(self, identifier: str, telegram_id: int) -> SubscriptionProfile:
        actor = TelegramActor(id=telegram_id, full_name="Linked demo user")
        return await self.get_profile(actor)


class HTTPRemnawaveGateway:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def get_profile(self, actor: TelegramActor) -> SubscriptionProfile:
        response = await self._get(f"/users/by-telegram-id/{actor.id}")
        raw_user = _extract_user(response)
        if raw_user is None:
            raise UserNotFound(f"Telegram user {actor.id} is not linked to Remnawave.")

        short_uuid = _pick_str(raw_user, "shortUuid", "short_uuid", "shortUUID")
        if not short_uuid:
            raise UserNotFound(f"Remnawave user for Telegram {actor.id} has no shortUuid.")

        expires_at = _parse_datetime(_pick(raw_user, "expireAt", "expiresAt", "expire_at", "expires_at"))
        traffic_limit = _pick_int(raw_user, "trafficLimitBytes", "traffic_limit_bytes", "trafficLimit")
        used_bytes = (
            _pick_int(raw_user, "usedTrafficBytes", "used_traffic_bytes", "usedTraffic")
            or _pick_nested_int(raw_user, ("userTraffic", "user_traffic"), "usedTrafficBytes", "used_traffic_bytes")
            or 0
        )
        connected_devices = _pick_int(raw_user, "activeDevices", "connectedDevices", "hwidCount") or 0
        device_limit = _pick_int(raw_user, "deviceLimit", "hwidDeviceLimit", "device_limit")

        return SubscriptionProfile(
            telegram_id=actor.id,
            name=_pick_str(raw_user, "username", "name", "email") or actor.full_name or "VPN user",
            username=actor.username,
            short_uuid=short_uuid,
            uuid=_pick_str(raw_user, "uuid", "id"),
            subscription_url=_pick_str(raw_user, "subscriptionUrl", "subscription_url", "subUrl")
            or _subscription_url(self._settings.subscription_base_url, short_uuid),
            status=_status(raw_user, expires_at),
            plan_name=_pick_str(raw_user, "tag", "tariff", "plan", "planName") or "Основной",
            used_bytes=used_bytes,
            traffic_limit_bytes=traffic_limit,
            connected_devices=connected_devices,
            device_limit=device_limit,
            expires_at=expires_at,
            balance_rub=0,
        )

    async def link_telegram_id(self, identifier: str, telegram_id: int) -> SubscriptionProfile:
        raw_user = await self._find_existing_user(identifier)
        uuid = _pick_str(raw_user, "uuid", "id")
        if not uuid:
            raise UserNotFound(f"Remnawave user {identifier} has no UUID.")

        updated = await self._patch("/users", {"uuid": uuid, "telegramId": telegram_id})
        raw_updated_user = _extract_user(updated) or raw_user
        actor = TelegramActor(
            id=telegram_id,
            full_name=_pick_str(raw_updated_user, "username", "name", "email") or "VPN user",
        )
        return self._profile_from_user(actor, raw_updated_user)

    async def _find_existing_user(self, identifier: str) -> Mapping[str, Any]:
        identifier = identifier.strip()
        if not identifier:
            raise UserNotFound("Empty Remnawave user identifier.")

        candidates: list[str] = []
        try:
            UUID(identifier)
        except ValueError:
            pass
        else:
            candidates.append(f"/users/{quote(identifier, safe='')}")

        if identifier.isdigit():
            candidates.append(f"/users/by-id/{quote(identifier, safe='')}")

        candidates.extend(
            [
                f"/users/by-short-uuid/{quote(identifier, safe='')}",
                f"/users/by-username/{quote(identifier, safe='')}",
            ]
        )

        for path in candidates:
            try:
                raw_user = _extract_user(await self._get(path))
            except UserNotFound:
                continue
            if raw_user is not None:
                return raw_user

        raise UserNotFound(f"Remnawave user {identifier} was not found.")

    def _profile_from_user(
        self,
        actor: TelegramActor,
        raw_user: Mapping[str, Any],
    ) -> SubscriptionProfile:
        short_uuid = _pick_str(raw_user, "shortUuid", "short_uuid", "shortUUID")
        if not short_uuid:
            raise UserNotFound(f"Remnawave user for Telegram {actor.id} has no shortUuid.")

        expires_at = _parse_datetime(_pick(raw_user, "expireAt", "expiresAt", "expire_at", "expires_at"))
        traffic_limit = _pick_int(raw_user, "trafficLimitBytes", "traffic_limit_bytes", "trafficLimit")
        used_bytes = (
            _pick_int(raw_user, "usedTrafficBytes", "used_traffic_bytes", "usedTraffic")
            or _pick_nested_int(raw_user, ("userTraffic", "user_traffic"), "usedTrafficBytes", "used_traffic_bytes")
            or 0
        )
        connected_devices = _pick_int(raw_user, "activeDevices", "connectedDevices", "hwidCount") or 0
        device_limit = _pick_int(raw_user, "deviceLimit", "hwidDeviceLimit", "device_limit")

        return SubscriptionProfile(
            telegram_id=actor.id,
            name=_pick_str(raw_user, "username", "name", "email") or actor.full_name or "VPN user",
            username=actor.username,
            short_uuid=short_uuid,
            uuid=_pick_str(raw_user, "uuid", "id"),
            subscription_url=_pick_str(raw_user, "subscriptionUrl", "subscription_url", "subUrl")
            or _subscription_url(self._settings.subscription_base_url, short_uuid),
            status=_status(raw_user, expires_at),
            plan_name=_pick_str(raw_user, "tag", "tariff", "plan", "planName") or "Основной",
            used_bytes=used_bytes,
            traffic_limit_bytes=traffic_limit,
            connected_devices=connected_devices,
            device_limit=device_limit,
            expires_at=expires_at,
            balance_rub=0,
        )

    async def _get(self, path: str) -> Any:
        async with httpx.AsyncClient(
            base_url=_api_base_url(self._settings.remnawave_base_url),
            headers=_headers(self._settings),
            verify=not self._settings.remnawave_ssl_ignore,
            timeout=15,
        ) as client:
            response = await client.get(path)
            if response.status_code == 404:
                raise UserNotFound("Remnawave user was not found.")
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                raise RemnawaveAPIError(f"Remnawave API returned {response.status_code}") from error
            return response.json()

    async def _patch(self, path: str, body: Mapping[str, Any]) -> Any:
        async with httpx.AsyncClient(
            base_url=_api_base_url(self._settings.remnawave_base_url),
            headers=_headers(self._settings),
            verify=not self._settings.remnawave_ssl_ignore,
            timeout=15,
        ) as client:
            response = await client.patch(path, json=body)
            if response.status_code == 404:
                raise UserNotFound("Remnawave user was not found.")
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as error:
                raise RemnawaveAPIError(f"Remnawave API returned {response.status_code}") from error
            return response.json()


def _subscription_url(base_url: str | None, short_uuid: str) -> str:
    base = (base_url or "https://subs.fractal.example").rstrip("/")
    if base.endswith("/sub"):
        return f"{base}/{short_uuid}"
    return f"{base}/sub/{short_uuid}"


def _api_base_url(base_url: str | None) -> str:
    if not base_url:
        raise ValueError("REMNAWAVE_BASE_URL is required.")
    base = base_url.rstrip("/")
    if not base.endswith("/api"):
        base = f"{base}/api"
    return base


def _headers(settings: Settings) -> dict[str, str]:
    token = settings.remnawave_token or ""
    headers = {
        "Authorization": token if token.startswith("Bearer ") else f"Bearer {token}",
    }
    if settings.caddy_token:
        headers["X-Api-Key"] = settings.caddy_token
    if settings.remnawave_base_url and settings.remnawave_base_url.startswith("http://"):
        headers["x-forwarded-proto"] = "https"
        headers["x-forwarded-for"] = "127.0.0.1"
    return headers


def _extract_user(response: Any) -> Mapping[str, Any] | None:
    data = _to_plain(response)
    if isinstance(data, list):
        return _first_mapping(data)
    if not isinstance(data, Mapping):
        return None

    for key in ("user", "users", "response", "data", "items"):
        value = data.get(key)
        if isinstance(value, Mapping):
            return value
        if isinstance(value, list):
            found = _first_mapping(value)
            if found is not None:
                return found

    if _pick(data, "shortUuid", "short_uuid", "uuid", "username"):
        return data
    return None


def _first_mapping(values: list[Any]) -> Mapping[str, Any] | None:
    for value in values:
        plain = _to_plain(value)
        if isinstance(plain, Mapping):
            return plain
    return None


def _to_plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _to_plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_to_plain(item) for item in value]
    if is_dataclass(value):
        return _to_plain(asdict(value))
    if hasattr(value, "model_dump"):
        return value.model_dump(by_alias=True)
    if hasattr(value, "dict"):
        return value.dict()
    if hasattr(value, "__dict__"):
        return {
            key: _to_plain(item)
            for key, item in vars(value).items()
            if not key.startswith("_")
        }
    return value


def _pick(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def _pick_str(data: Mapping[str, Any], *keys: str) -> str | None:
    value = _pick(data, *keys)
    if value in (None, ""):
        return None
    return str(value)


def _pick_int(data: Mapping[str, Any], *keys: str) -> int | None:
    value = _pick(data, *keys)
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _pick_nested_int(
    data: Mapping[str, Any],
    container_keys: tuple[str, ...],
    *keys: str,
) -> int | None:
    for container_key in container_keys:
        nested = data.get(container_key)
        if isinstance(nested, Mapping):
            value = _pick_int(nested, *keys)
            if value is not None:
                return value
    return None


def _parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        return datetime.fromtimestamp(timestamp, tz=UTC)
    if isinstance(value, str):
        normalized = value.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed
    return None


def _status(raw_user: Mapping[str, Any], expires_at: datetime | None) -> SubscriptionStatus:
    disabled = _pick(raw_user, "isDisabled", "disabled", "is_disabled")
    if disabled is True or str(disabled).lower() == "true":
        return SubscriptionStatus.DISABLED

    raw_status = _pick_str(raw_user, "status")
    if raw_status:
        lowered = raw_status.lower()
        if lowered in {status.value for status in SubscriptionStatus}:
            return SubscriptionStatus(lowered)

    if expires_at and expires_at < datetime.now(tz=UTC):
        return SubscriptionStatus.EXPIRED
    return SubscriptionStatus.ACTIVE
