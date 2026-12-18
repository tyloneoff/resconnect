from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from fractal_remnawave_bot.support_bot.config import SupportBotSettings


class SupportRelayAPIError(RuntimeError):
    """The RES Connect support relay API is unavailable or rejected a request."""


class SupportRelayAPIRejected(SupportRelayAPIError):
    """The API returned a definitive HTTP rejection; no write was accepted."""


class SupportRelayRouteNotFound(SupportRelayAPIError):
    """No user route exists for the replied-to support group message."""


@dataclass(frozen=True, slots=True)
class SupportRelayBindingResult:
    group_chat_id: int
    group_message_id: int
    user_chat_id: int
    user_message_id: int
    created: bool


@dataclass(frozen=True, slots=True)
class SupportRelayDeliveryClaim:
    claimed: bool
    status: str
    lease_token: str | None
    delivered_message_id: int | None


class SupportRelayAPIClient:
    def __init__(self, settings: SupportBotSettings) -> None:
        self.base_url = settings.api_url
        self.timeout = settings.api_timeout
        self.bot_service_secret = settings.bot_service_secret

    async def bind(
        self,
        *,
        group_chat_id: int,
        group_message_id: int,
        user_chat_id: int,
        user_message_id: int,
    ) -> SupportRelayBindingResult:
        payload = await self._request(
            "POST",
            "/api/v1/internal/support-relay/bindings",
            json={
                "group_chat_id": group_chat_id,
                "group_message_id": group_message_id,
                "user_chat_id": user_chat_id,
                "user_message_id": user_message_id,
            },
        )
        try:
            result = SupportRelayBindingResult(
                group_chat_id=int(payload["group_chat_id"]),
                group_message_id=int(payload["group_message_id"]),
                user_chat_id=int(payload["user_chat_id"]),
                user_message_id=int(payload["user_message_id"]),
                created=payload["created"],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise SupportRelayAPIError("Support relay API returned an invalid binding.") from error
        if (
            result.group_chat_id >= 0
            or result.group_message_id <= 0
            or result.user_chat_id <= 0
            or result.user_message_id <= 0
            or not isinstance(result.created, bool)
        ):
            raise SupportRelayAPIError("Support relay API returned an invalid binding.")
        return result

    async def resolve(self, *, group_chat_id: int, group_message_id: int) -> int:
        payload = await self._request(
            "GET",
            "/api/v1/internal/support-relay/bindings/resolve",
            params={
                "group_chat_id": group_chat_id,
                "group_message_id": group_message_id,
            },
            not_found_error=SupportRelayRouteNotFound,
        )
        try:
            user_chat_id = int(payload["user_chat_id"])
        except (KeyError, TypeError, ValueError) as error:
            raise SupportRelayAPIError("Support relay API returned an invalid route.") from error
        if user_chat_id <= 0:
            raise SupportRelayAPIError("Support relay API returned an invalid route.")
        return user_chat_id

    async def claim_delivery(
        self,
        *,
        group_chat_id: int,
        group_message_id: int,
    ) -> SupportRelayDeliveryClaim:
        payload = await self._request(
            "POST",
            "/api/v1/internal/support-relay/deliveries/claim",
            json={
                "group_chat_id": group_chat_id,
                "group_message_id": group_message_id,
            },
        )
        try:
            delivered_message_id = payload.get("delivered_message_id")
            result = SupportRelayDeliveryClaim(
                claimed=payload["claimed"],
                status=str(payload["status"]),
                lease_token=payload.get("lease_token"),
                delivered_message_id=(
                    int(delivered_message_id)
                    if delivered_message_id is not None
                    else None
                ),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise SupportRelayAPIError("Support relay API returned an invalid delivery claim.") from error
        if (
            not isinstance(result.claimed, bool)
            or result.status not in {"PROCESSING", "UNKNOWN", "DELIVERED"}
            or (result.claimed and not isinstance(result.lease_token, str))
            or (not result.claimed and result.lease_token is not None)
            or (result.status == "DELIVERED" and not result.delivered_message_id)
        ):
            raise SupportRelayAPIError("Support relay API returned an invalid delivery claim.")
        return result

    async def mark_delivery(
        self,
        *,
        group_chat_id: int,
        group_message_id: int,
        lease_token: str,
        delivered_message_id: int,
    ) -> None:
        await self._request(
            "POST",
            "/api/v1/internal/support-relay/deliveries/mark-delivered",
            json={
                "group_chat_id": group_chat_id,
                "group_message_id": group_message_id,
                "lease_token": lease_token,
                "delivered_message_id": delivered_message_id,
            },
        )

    async def release_delivery(
        self,
        *,
        group_chat_id: int,
        group_message_id: int,
        lease_token: str,
    ) -> None:
        await self._request(
            "POST",
            "/api/v1/internal/support-relay/deliveries/release",
            json={
                "group_chat_id": group_chat_id,
                "group_message_id": group_message_id,
                "lease_token": lease_token,
            },
        )

    async def prune(self, retention_days: int) -> int:
        payload = await self._request(
            "DELETE",
            "/api/v1/internal/support-relay/bindings",
            params={"retention_days": retention_days},
        )
        try:
            return int(payload["deleted"])
        except (KeyError, TypeError, ValueError) as error:
            raise SupportRelayAPIError("Support relay API returned an invalid prune result.") from error

    async def _request(
        self,
        method: str,
        path: str,
        *,
        not_found_error: type[SupportRelayAPIError] | None = None,
        **kwargs: Any,
    ) -> Any:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.request(
                    method,
                    path,
                    headers={"X-Bot-Secret": self.bot_service_secret},
                    **kwargs,
                )
        except httpx.HTTPError as error:
            raise SupportRelayAPIError("RES Connect support relay API is unavailable.") from error

        if response.status_code == 404 and not_found_error is not None:
            raise not_found_error("Support relay route was not found.")
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            if (
                400 <= response.status_code < 500
                and response.status_code not in {408, 425, 429}
            ):
                raise SupportRelayAPIRejected(
                    "RES Connect support relay API rejected the request with "
                    f"HTTP {response.status_code}.",
                ) from error
            # A timeout/rate-limit/5xx response can be produced after a write
            # committed but before its response completed. Treat it as
            # ambiguous so idempotent callers retry and preserve their copy.
            raise SupportRelayAPIError(
                "RES Connect support relay API returned an ambiguous "
                f"HTTP {response.status_code} response.",
            ) from error
        try:
            return response.json()
        except ValueError as error:
            # A successful write may already be committed even if its response
            # body was truncated. Callers must treat this outcome as ambiguous.
            raise SupportRelayAPIError(
                "RES Connect support relay API returned an invalid response.",
            ) from error
