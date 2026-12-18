from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

import httpx
import pytest

from fractal_remnawave_bot.api_client import RESConnectAPIClient, RESConnectAPIError
from fractal_remnawave_bot.config import Settings


def test_register_bot_start_uses_internal_secret_and_saves_access_token(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []
    client_options: list[dict[str, Any]] = []

    class FakeAsyncClient:
        def __init__(self, **options: Any) -> None:
            client_options.append(options)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any):
            requests.append((method, path, headers, kwargs["json"]))
            return _Response(200, {
                "access_token": "bot-start-token",
                "trial": {"state": "AVAILABLE", "offer_available": True},
            })

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )

    result = asyncio.run(client.register_bot_start(123456789, "Trial User"))

    assert result["trial"]["offer_available"] is True
    assert client._tokens[123456789] == "bot-start-token"
    assert client_options == [{
        "base_url": "http://api.test",
        "timeout": 8.0,
        "trust_env": False,
    }]
    assert requests == [(
        "POST",
        "/api/v1/internal/bot-start",
        {"X-Bot-Secret": "bot-service-secret"},
        {"telegram_id": 123456789, "display_name": "Trial User"},
    )]


def test_trial_methods_use_authenticated_user_endpoints(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] = []

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any):
            requests.append((method, path, headers, kwargs.get("json")))
            return _Response(200, {"state": "AVAILABLE"})

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )
    client._tokens[123456789] = "trial-token"

    asyncio.run(client.trial_status(123456789))
    asyncio.run(client.claim_trial(123456789))
    asyncio.run(client.dismiss_trial(123456789))

    authorization = {"Authorization": "Bearer trial-token"}
    assert requests == [
        ("GET", "/api/v1/me/trial", authorization, None),
        ("POST", "/api/v1/me/trial/claim", authorization, {}),
        ("POST", "/api/v1/me/trial/dismiss", authorization, None),
    ]


def test_api_client_preserves_non_auth_http_status(monkeypatch) -> None:
    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, *_args: Any, **_kwargs: Any):
            return _Response(409, {"detail": "blocked"})

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )
    client._tokens[123456789] = "trial-token"

    with pytest.raises(RESConnectAPIError) as caught:
        asyncio.run(client.claim_trial(123456789))

    assert caught.value.status_code == 409


def test_subscription_reauthenticates_once_after_stale_bot_session(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str]]] = []
    responses = deque([
        _Response(401, {"detail": "Authentication required"}),
        _Response(200, {"access_token": "fresh-token"}),
        _Response(200, {"status": "ACTIVE"}),
    ])

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **_: Any):
            requests.append((method, path, headers))
            return responses.popleft()

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )
    client._tokens[123456789] = "stale-token"

    result = asyncio.run(client.subscription(123456789))

    assert result == {"status": "ACTIVE"}
    assert requests == [
        ("GET", "/api/v1/me/subscription", {"Authorization": "Bearer stale-token"}),
        ("POST", "/api/v1/auth/telegram", {"X-Bot-Secret": "bot-service-secret"}),
        ("GET", "/api/v1/me/subscription", {"Authorization": "Bearer fresh-token"}),
    ]


def test_browser_login_approval_uses_the_internal_bot_secret(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any):
            requests.append((method, path, headers, kwargs["json"]))
            return _Response(200, {"status": "approved"})

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )

    result = asyncio.run(
        client.approve_browser_login("A" * 24, 123456789, "Browser User")
    )

    assert result == {"status": "approved"}
    assert requests == [(
        "POST",
        "/api/v1/auth/telegram/approve",
        {"X-Bot-Secret": "bot-service-secret"},
        {
            "request_id": "A" * 24,
            "telegram_id": 123456789,
            "display_name": "Browser User",
        },
    )]


def test_manual_link_uses_the_internal_bot_secret(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any):
            requests.append((method, path, headers, kwargs["json"]))
            return _Response(200, {"status": "linked", "username": "manual-user"})

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )

    result = asyncio.run(client.link_manual_subscription(710001, 710002, "short-uuid"))

    assert result == {"status": "linked", "username": "manual-user"}
    assert requests == [(
        "POST",
        "/api/v1/internal/manual-links",
        {"X-Bot-Secret": "bot-service-secret"},
        {
            "actor_telegram_id": 710001,
            "target_telegram_id": 710002,
            "identifier": "short-uuid",
        },
    )]


def test_support_lookup_uses_the_internal_bot_secret(monkeypatch) -> None:
    requests: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []

    class FakeAsyncClient:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def request(self, method: str, path: str, *, headers: dict[str, str], **kwargs: Any):
            requests.append((method, path, headers, kwargs["json"]))
            return _Response(200, {"support_reference": "RES-ABCDEFGH2345"})

    monkeypatch.setattr(
        "fractal_remnawave_bot.api_client.httpx.AsyncClient",
        FakeAsyncClient,
    )
    client = RESConnectAPIClient(
        Settings(
            bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
            res_connect_api_url="http://api.test",
            backend_bot_secret="bot-service-secret",
        )
    )

    result = asyncio.run(client.lookup_support_reference(710001, "RES-ABCDEFGH2345"))

    assert result == {"support_reference": "RES-ABCDEFGH2345"}
    assert requests == [(
        "POST",
        "/api/v1/internal/support-references/lookup",
        {"X-Bot-Secret": "bot-service-secret"},
        {
            "actor_telegram_id": 710001,
            "support_reference": "RES-ABCDEFGH2345",
        },
    )]


class _Response:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://api.test")
            raise httpx.HTTPStatusError("request failed", request=request, response=httpx.Response(self.status_code))
