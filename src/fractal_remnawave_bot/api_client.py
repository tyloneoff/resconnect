from __future__ import annotations

from typing import Any

import httpx

from .config import Settings


class RESConnectAPIError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RESConnectAPIClient:
    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.res_connect_api_url
        self.timeout = settings.res_connect_api_timeout
        self.bot_service_secret = settings.backend_bot_secret
        self._tokens: dict[int, str] = {}

    async def auth(self, telegram_id: int, display_name: str) -> dict[str, Any]:
        payload = await self._request("POST", "/api/v1/auth/telegram", headers={"X-Bot-Secret": self.bot_service_secret}, json={"telegram_id": telegram_id, "display_name": display_name})
        token = payload.get("access_token")
        if token:
            self._tokens[telegram_id] = token
        return payload

    async def register_bot_start(
        self,
        telegram_id: int,
        display_name: str,
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/api/v1/internal/bot-start",
            headers={"X-Bot-Secret": self.bot_service_secret},
            json={
                "telegram_id": telegram_id,
                "display_name": display_name,
            },
        )
        token = payload.get("access_token")
        if token:
            self._tokens[telegram_id] = token
        return payload

    async def subscription(self, telegram_id: int) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/me/subscription", telegram_id=telegram_id)

    async def tariffs(self, telegram_id: int) -> list[dict[str, Any]]:
        return await self._request("GET", "/api/v1/tariffs", telegram_id=telegram_id)

    async def devices(self, telegram_id: int) -> list[dict[str, Any]]:
        return await self._request("GET", "/api/v1/me/devices", telegram_id=telegram_id)

    async def consents(self, telegram_id: int) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/me/consents", telegram_id=telegram_id)

    async def accept_consent(self, telegram_id: int, document_type: str, version: str) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/me/consents", telegram_id=telegram_id, json={"document_type": document_type, "document_version": version, "source": "telegram_bot"})

    async def trial_status(self, telegram_id: int) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/api/v1/me/trial",
            telegram_id=telegram_id,
        )

    async def claim_trial(self, telegram_id: int) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/me/trial/claim",
            telegram_id=telegram_id,
            json={},
        )

    async def dismiss_trial(self, telegram_id: int) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/me/trial/dismiss",
            telegram_id=telegram_id,
        )

    async def approve_browser_login(self, request_id: str, telegram_id: int, display_name: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/auth/telegram/approve",
            headers={"X-Bot-Secret": self.bot_service_secret},
            json={
                "request_id": request_id,
                "telegram_id": telegram_id,
                "display_name": display_name,
            },
        )

    async def link_manual_subscription(
        self,
        actor_telegram_id: int,
        target_telegram_id: int,
        identifier: str,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/internal/manual-links",
            headers={"X-Bot-Secret": self.bot_service_secret},
            json={
                "actor_telegram_id": actor_telegram_id,
                "target_telegram_id": target_telegram_id,
                "identifier": identifier,
            },
        )

    async def lookup_support_reference(
        self,
        actor_telegram_id: int,
        support_reference: str,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/internal/support-references/lookup",
            headers={"X-Bot-Secret": self.bot_service_secret},
            json={
                "actor_telegram_id": actor_telegram_id,
                "support_reference": support_reference,
            },
        )

    async def sweep_notifications(self) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/internal/notifications/sweep", headers={"X-Bot-Secret": self.bot_service_secret})

    async def claim_notifications(self, worker_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return await self._request("POST", "/api/v1/internal/notifications/claim", headers={"X-Bot-Secret": self.bot_service_secret}, json={"worker_id": worker_id, "limit": limit})

    async def acknowledge_notification(self, notification_id: str, worker_id: str, outcome: str, *, error: str | None = None, retry_after_seconds: int | None = None) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/v1/internal/notifications/{notification_id}/ack",
            headers={"X-Bot-Secret": self.bot_service_secret},
            json={"worker_id": worker_id, "outcome": outcome, "error": error, "retry_after_seconds": retry_after_seconds},
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        telegram_id: int | None = None,
        retry_after_reauth: bool = True,
        **kwargs: Any,
    ) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        if telegram_id is not None:
            token = self._tokens.get(telegram_id)
            if token:
                headers["Authorization"] = f"Bearer {token}"
            else:
                headers["X-Telegram-Id"] = str(telegram_id)
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,
            ) as client:
                response = await client.request(method, path, headers=headers, **kwargs)
                if (
                    response.status_code == 401
                    and telegram_id is not None
                    and retry_after_reauth
                ):
                    # The bot's in-memory session can become stale after an
                    # API restart or key rotation. Reissue it through the
                    # server-to-server bot secret, then retry this one safe
                    # request once instead of making a user press /start.
                    self._tokens.pop(telegram_id, None)
                    await self.auth(telegram_id, "Пользователь")
                    return await self._request(
                        method,
                        path,
                        telegram_id=telegram_id,
                        retry_after_reauth=False,
                        headers=kwargs.pop("headers", None) or {},
                        **kwargs,
                    )
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as error:
            raise RESConnectAPIError(
                "RES Connect API rejected the request",
                status_code=error.response.status_code,
            ) from error
        except (httpx.RequestError, ValueError) as error:
            raise RESConnectAPIError("RES Connect API is unavailable") from error
