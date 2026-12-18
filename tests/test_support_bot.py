import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.enums import ContentType

from fractal_remnawave_bot.config import ConfigError
from fractal_remnawave_bot.support_bot.api_client import (
    SupportRelayBindingResult,
    SupportRelayDeliveryClaim,
    SupportRelayAPIClient,
    SupportRelayAPIError,
    SupportRelayAPIRejected,
    SupportRelayRouteNotFound,
)
from fractal_remnawave_bot.support_bot.app import prune_periodically
from fractal_remnawave_bot.support_bot.config import SupportBotSettings
from fractal_remnawave_bot.support_bot.relay import SupportRelay
from fractal_remnawave_bot.support_bot.throttle import PerUserThrottle


GROUP_ID = -1001234567890
USER_ID = 710001


def _binding_result(
    *,
    group_message_id: int = 601,
    user_message_id: int = 41,
    created: bool = True,
) -> SupportRelayBindingResult:
    return SupportRelayBindingResult(
        group_chat_id=GROUP_ID,
        group_message_id=group_message_id,
        user_chat_id=USER_ID,
        user_message_id=user_message_id,
        created=created,
    )


def _delivery_claim(
    *,
    claimed: bool = True,
    status: str = "PROCESSING",
    lease_token: str | None = "lease-token-123456789012345678901234",
    delivered_message_id: int | None = None,
) -> SupportRelayDeliveryClaim:
    return SupportRelayDeliveryClaim(
        claimed=claimed,
        status=status,
        lease_token=lease_token if claimed else None,
        delivered_message_id=delivered_message_id,
    )


def _settings(group_id: int | None = GROUP_ID) -> SupportBotSettings:
    return SupportBotSettings(
        bot_token="support-token",
        group_id=group_id,
        expected_username="example_support_bot",
        bot_service_secret="test-service-secret",
    )


def _message(
    *,
    chat_id: int = USER_ID,
    message_id: int = 41,
    content_type: ContentType = ContentType.TEXT,
    reply_to_message=None,
    from_user=None,
    sender_chat=None,
):
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=501)),
        delete_message=AsyncMock(),
    )
    user = from_user or SimpleNamespace(
        id=USER_ID,
        username="client_name",
        full_name="Client <Name>",
        is_bot=False,
    )
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        message_id=message_id,
        content_type=content_type,
        reply_to_message=reply_to_message,
        from_user=user,
        sender_chat=sender_chat,
        bot=bot,
        answer=AsyncMock(),
        reply=AsyncMock(),
        copy_to=AsyncMock(return_value=SimpleNamespace(message_id=601)),
        react=AsyncMock(),
    )


def test_support_settings_use_a_distinct_token_and_optional_bootstrap_group() -> None:
    settings = SupportBotSettings.from_env(
        env={
            "BOT_TOKEN": "main-bot-token",
            "SUPPORT_BOT_TOKEN": "support-bot-token",
            "BOT_SERVICE_SECRET": "service-secret",
        },
    )

    assert settings.bot_token == "support-bot-token"
    assert settings.group_id is None
    assert settings.expected_username == "example_support_bot"


@pytest.mark.parametrize(
    ("status_code", "expected_type"),
    [
        (400, SupportRelayAPIRejected),
        (409, SupportRelayAPIRejected),
        (408, SupportRelayAPIError),
        (429, SupportRelayAPIError),
        (500, SupportRelayAPIError),
    ],
)
def test_api_client_only_treats_definitive_4xx_as_rejected(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected_type: type[SupportRelayAPIError],
) -> None:
    response = httpx.Response(
        status_code,
        request=httpx.Request("POST", "http://api.test/api/v1/internal/support-relay/bindings"),
        json={"detail": "test"},
    )

    class FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def request(self, *_args, **_kwargs):
            return response

    monkeypatch.setattr(
        "fractal_remnawave_bot.support_bot.api_client.httpx.AsyncClient",
        lambda **_kwargs: FakeAsyncClient(),
    )
    client = SupportRelayAPIClient(_settings())

    with pytest.raises(SupportRelayAPIError) as caught:
        asyncio.run(
            client.bind(
                group_chat_id=GROUP_ID,
                group_message_id=601,
                user_chat_id=USER_ID,
                user_message_id=41,
            ),
        )

    assert type(caught.value) is expected_type


@pytest.mark.parametrize("group_id", ["123", "0", "not-a-number"])
def test_support_settings_reject_invalid_group_ids(group_id: str) -> None:
    with pytest.raises(ConfigError):
        SupportBotSettings.from_env(
            env={
                "SUPPORT_BOT_TOKEN": "support-bot-token",
                "SUPPORT_GROUP_ID": group_id,
                "BOT_SERVICE_SECRET": "service-secret",
            },
        )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RES_CONNECT_API_TIMEOUT", "not-a-number"),
        ("RES_CONNECT_API_TIMEOUT", "inf"),
        ("RES_CONNECT_API_TIMEOUT", "nan"),
        ("SUPPORT_RELAY_RETENTION_DAYS", "not-a-number"),
        ("SUPPORT_RELAY_RETENTION_DAYS", "0"),
        ("SUPPORT_RELAY_RETENTION_DAYS", "366"),
    ],
)
def test_support_settings_reject_invalid_runtime_limits(name: str, value: str) -> None:
    with pytest.raises(ConfigError):
        SupportBotSettings.from_env(
            env={
                "SUPPORT_BOT_TOKEN": "support-bot-token",
                "BOT_SERVICE_SECRET": "service-secret",
                name: value,
            },
        )


def test_router_can_be_built_for_bootstrap_and_configured_modes() -> None:
    for group_id in (None, GROUP_ID):
        relay = SupportRelay(_settings(group_id), SimpleNamespace())
        assert relay.build_router().name == "res-connect-support-relay"


def test_periodic_prune_continues_after_a_transient_api_failure() -> None:
    class PruneAPI:
        def __init__(self) -> None:
            self.calls = 0
            self.completed = asyncio.Event()

        async def prune(self, retention_days: int) -> int:
            assert retention_days == 90
            self.calls += 1
            if self.calls == 1:
                raise SupportRelayAPIError("offline")
            self.completed.set()
            return 0

    async def scenario() -> int:
        api = PruneAPI()
        task = asyncio.create_task(
            prune_periodically(api, 90, interval_seconds=0.001),
        )
        await asyncio.wait_for(api.completed.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return api.calls

    assert asyncio.run(scenario()) >= 2


def test_start_message_is_informational_and_never_relayed() -> None:
    api = SimpleNamespace(bind=AsyncMock(), resolve=AsyncMock())
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.start(message))

    message.answer.assert_awaited_once()
    message.copy_to.assert_not_awaited()
    api.bind.assert_not_awaited()


def test_private_message_is_copied_and_bound_before_success_confirmation() -> None:
    api = SimpleNamespace(bind=AsyncMock(return_value=_binding_result()), resolve=AsyncMock())
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    header = message.bot.send_message.await_args.args[1]
    assert "Client &lt;Name&gt;" in header
    assert "@client_name" in header
    assert "support-бота" in header
    message.copy_to.assert_awaited_once()
    assert message.copy_to.await_args.args == (GROUP_ID,)
    api.bind.assert_awaited_once_with(
        group_chat_id=GROUP_ID,
        group_message_id=601,
        user_chat_id=USER_ID,
        user_message_id=41,
    )
    assert "Сообщение передано" in message.answer.await_args.args[0]


def test_missing_group_fails_closed_without_copying_user_message() -> None:
    api = SimpleNamespace(bind=AsyncMock(), resolve=AsyncMock())
    relay = SupportRelay(_settings(None), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    message.copy_to.assert_not_awaited()
    api.bind.assert_not_awaited()
    assert "настраивается" in message.answer.await_args.args[0]


def test_private_message_rate_limit_stops_group_and_database_flood() -> None:
    api = SimpleNamespace(bind=AsyncMock(return_value=_binding_result()), resolve=AsyncMock())
    relay = SupportRelay(
        _settings(),
        api,
        user_throttle=PerUserThrottle(burst=1, window_seconds=30),
    )
    first = _message(message_id=41)
    denied = _message(message_id=42)

    asyncio.run(relay.relay_user_message(first))
    asyncio.run(relay.relay_user_message(denied))

    first.copy_to.assert_awaited_once()
    denied.copy_to.assert_not_awaited()
    assert api.bind.await_count == 1
    assert "Слишком много сообщений" in denied.answer.await_args.args[0]


def test_global_rate_limit_protects_group_across_different_users() -> None:
    api = SimpleNamespace(bind=AsyncMock(return_value=_binding_result()), resolve=AsyncMock())
    relay = SupportRelay(
        _settings(),
        api,
        global_throttle=PerUserThrottle(burst=1, window_seconds=60, max_users=1),
    )
    first = _message(message_id=41)
    second_user = SimpleNamespace(
        id=USER_ID + 1,
        username="second_client",
        full_name="Second Client",
        is_bot=False,
    )
    denied = _message(
        chat_id=USER_ID + 1,
        message_id=42,
        from_user=second_user,
    )

    asyncio.run(relay.relay_user_message(first))
    asyncio.run(relay.relay_user_message(denied))

    first.copy_to.assert_awaited_once()
    denied.copy_to.assert_not_awaited()
    assert api.bind.await_count == 1
    assert "получает много сообщений" in denied.answer.await_args.args[0]


def test_binding_failure_deletes_orphans_and_does_not_claim_success() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(side_effect=SupportRelayAPIRejected("rejected")),
        resolve=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    assert message.bot.delete_message.await_count == 2
    assert "Не удалось передать" in message.answer.await_args.args[0]
    assert all(
        "Сообщение передано" not in call.args[0]
        for call in message.answer.await_args_list
    )


def test_lost_bind_response_is_reconciled_without_deleting_group_copy() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(
            side_effect=[
                SupportRelayAPIError("response lost"),
                _binding_result(),
            ],
        ),
        resolve=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    assert api.bind.await_count == 2
    message.bot.delete_message.assert_not_awaited()
    assert "Сообщение передано" in message.answer.await_args.args[0]


def test_ambiguous_bind_failure_keeps_only_operator_visible_copy() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(side_effect=SupportRelayAPIError("offline")),
        resolve=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    assert api.bind.await_count == 3
    message.bot.delete_message.assert_not_awaited()
    assert "подтверждение маршрута не получено" in message.answer.await_args.args[0]


def test_replayed_user_message_removes_duplicate_group_copy() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(
            return_value=_binding_result(group_message_id=599, created=False),
        ),
        resolve=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message()

    asyncio.run(relay.relay_user_message(message))

    assert message.bot.delete_message.await_count == 2
    assert "уже было передано" in message.answer.await_args.args[0]
    assert all(
        call.args[0] != "✅ Сообщение передано. Ответ придёт в этот чат."
        for call in message.answer.await_args_list
    )


def test_operator_reply_is_copied_to_mapped_user_without_operator_identity() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(return_value=USER_ID),
        claim_delivery=AsyncMock(return_value=_delivery_claim()),
        mark_delivery=AsyncMock(),
        release_delivery=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    replied = SimpleNamespace(
        message_id=601,
        from_user=SimpleNamespace(is_bot=True),
    )
    operator = SimpleNamespace(
        id=9001,
        username="private_operator",
        full_name="Private Operator",
        is_bot=False,
    )
    message = _message(
        chat_id=GROUP_ID,
        message_id=700,
        reply_to_message=replied,
        from_user=operator,
    )

    asyncio.run(relay.relay_operator_reply(message))

    api.resolve.assert_awaited_once_with(
        group_chat_id=GROUP_ID,
        group_message_id=601,
    )
    message.copy_to.assert_awaited_once_with(USER_ID)
    assert "private_operator" not in repr(message.copy_to.await_args)
    assert "Private Operator" not in repr(message.copy_to.await_args)
    api.mark_delivery.assert_awaited_once_with(
        group_chat_id=GROUP_ID,
        group_message_id=700,
        lease_token="lease-token-123456789012345678901234",
        delivered_message_id=601,
    )
    message.react.assert_awaited_once()


def test_replayed_operator_update_does_not_duplicate_a_delivered_reply() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(return_value=USER_ID),
        claim_delivery=AsyncMock(
            return_value=_delivery_claim(
                claimed=False,
                status="DELIVERED",
                lease_token=None,
                delivered_message_id=880,
            ),
        ),
        mark_delivery=AsyncMock(),
        release_delivery=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message(
        chat_id=GROUP_ID,
        message_id=700,
        reply_to_message=SimpleNamespace(
            message_id=601,
            from_user=SimpleNamespace(is_bot=True),
        ),
    )

    asyncio.run(relay.relay_operator_reply(message))

    message.copy_to.assert_not_awaited()
    api.mark_delivery.assert_not_awaited()
    message.react.assert_awaited_once()


def test_ambiguous_operator_delivery_is_frozen_instead_of_duplicated() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(return_value=USER_ID),
        claim_delivery=AsyncMock(
            return_value=_delivery_claim(
                claimed=False,
                status="UNKNOWN",
                lease_token=None,
            ),
        ),
        mark_delivery=AsyncMock(),
        release_delivery=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message(
        chat_id=GROUP_ID,
        message_id=700,
        reply_to_message=SimpleNamespace(
            message_id=601,
            from_user=SimpleNamespace(is_bot=True),
        ),
    )

    asyncio.run(relay.relay_operator_reply(message))

    message.copy_to.assert_not_awaited()
    api.mark_delivery.assert_not_awaited()
    assert "Автоматический повтор заблокирован" in message.reply.await_args.args[0]


def test_confirmed_operator_copy_failure_releases_delivery_claim() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(return_value=USER_ID),
        claim_delivery=AsyncMock(return_value=_delivery_claim()),
        mark_delivery=AsyncMock(),
        release_delivery=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message(
        chat_id=GROUP_ID,
        message_id=700,
        reply_to_message=SimpleNamespace(
            message_id=601,
            from_user=SimpleNamespace(is_bot=True),
        ),
    )
    message.copy_to.side_effect = TypeError("unsupported")

    asyncio.run(relay.relay_operator_reply(message))

    api.release_delivery.assert_awaited_once_with(
        group_chat_id=GROUP_ID,
        group_message_id=700,
        lease_token="lease-token-123456789012345678901234",
    )
    api.mark_delivery.assert_not_awaited()
    assert "не удалось скопировать" in message.reply.await_args.args[0]


def test_receipt_failure_never_tells_operator_to_resend_delivered_reply() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(return_value=USER_ID),
        claim_delivery=AsyncMock(return_value=_delivery_claim()),
        mark_delivery=AsyncMock(side_effect=SupportRelayAPIError("offline")),
        release_delivery=AsyncMock(),
    )
    relay = SupportRelay(_settings(), api)
    message = _message(
        chat_id=GROUP_ID,
        message_id=700,
        reply_to_message=SimpleNamespace(
            message_id=601,
            from_user=SimpleNamespace(is_bot=True),
        ),
    )

    asyncio.run(relay.relay_operator_reply(message))

    message.copy_to.assert_awaited_once_with(USER_ID)
    api.release_delivery.assert_not_awaited()
    assert "Не отправляйте его повторно" in message.reply.await_args.args[0]


def test_other_group_and_unmapped_reply_never_deliver_to_a_user() -> None:
    api = SimpleNamespace(
        bind=AsyncMock(),
        resolve=AsyncMock(side_effect=SupportRelayRouteNotFound("missing")),
    )
    relay = SupportRelay(_settings(), api)
    replied = SimpleNamespace(
        message_id=601,
        from_user=SimpleNamespace(is_bot=True),
    )
    other_group_message = _message(chat_id=-100999, reply_to_message=replied)
    configured_group_message = _message(chat_id=GROUP_ID, reply_to_message=replied)

    asyncio.run(relay.relay_operator_reply(other_group_message))
    asyncio.run(relay.relay_operator_reply(configured_group_message))

    other_group_message.copy_to.assert_not_awaited()
    configured_group_message.copy_to.assert_not_awaited()
    assert "Маршрут обращения не найден" in configured_group_message.reply.await_args.args[0]


def test_operator_contact_is_blocked_to_reduce_accidental_identity_disclosure() -> None:
    api = SimpleNamespace(bind=AsyncMock(), resolve=AsyncMock(return_value=USER_ID))
    relay = SupportRelay(_settings(), api)
    replied = SimpleNamespace(
        message_id=601,
        from_user=SimpleNamespace(is_bot=True),
    )
    message = _message(
        chat_id=GROUP_ID,
        reply_to_message=replied,
        content_type=ContentType.CONTACT,
    )

    asyncio.run(relay.relay_operator_reply(message))

    api.resolve.assert_not_awaited()
    message.copy_to.assert_not_awaited()
    assert "может раскрыть лишние данные" in message.reply.await_args.args[0]
