from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from scripts import bedolaga_canary_launcher as launcher


TOKEN = "987654321:production_token_for_canary_control_abcdefghijk"


class FakeResponse:
    def __init__(self, result: dict[str, object], status: int = 200) -> None:
        self.status = status
        self._payload = json.dumps({"ok": status == 200, "result": result}).encode()

    def read(self, _limit: int) -> bytes:
        return self._payload


def test_only_read_only_telegram_probe_methods_are_allowed(monkeypatch) -> None:
    connection = MagicMock()
    connection.getresponse.return_value = FakeResponse({"id": 987654321})
    monkeypatch.setattr(
        launcher.http.client, "HTTPSConnection", lambda *_args, **_kwargs: connection
    )

    launcher.telegram_read(TOKEN, "getMe")

    connection.request.assert_called_once()
    assert connection.request.call_args.args[0] == "GET"


@pytest.mark.parametrize(
    "method", ("getUpdates", "deleteWebhook", "setWebhook", "sendMessage")
)
def test_probe_rejects_mutating_or_consuming_methods_before_http(
    monkeypatch, method: str
) -> None:
    connection_factory = MagicMock()
    monkeypatch.setattr(launcher.http.client, "HTTPSConnection", connection_factory)

    with pytest.raises(ValueError, match="not allowed"):
        launcher.telegram_read(TOKEN, method)

    connection_factory.assert_not_called()


@pytest.mark.parametrize(
    ("webhook", "pending", "error"),
    (
        ("https://unexpected.example/webhook", 0, "webhook"),
        ("", 1, "pending"),
        ("", True, "pending"),
    ),
)
def test_live_probe_fails_closed_for_webhook_or_backlog(
    monkeypatch, webhook: str, pending: object, error: str
) -> None:
    def fake_read(_token: str, method: str) -> dict[str, object]:
        if method == "getMe":
            return {"id": 987654321, "username": "example_vpn_bot"}
        return {"url": webhook, "pending_update_count": pending}

    monkeypatch.setattr(launcher, "telegram_read", fake_read)

    with pytest.raises(RuntimeError, match=error):
        launcher.verify_telegram_state(TOKEN, "987654321")


def test_parse_canary_ids_accepts_only_canonical_nonempty_allowlist() -> None:
    assert launcher.parse_canary_ids("111111111,222222222") == (
        111111111,
        222222222,
    )
    for value in ("", "2,1", "1,1", "1, 2", "0", "abc"):
        with pytest.raises(ValueError):
            launcher.parse_canary_ids(value)


def test_database_identity_assertion_requires_the_exact_allowlist(monkeypatch) -> None:
    async def scenario() -> None:
        load_ids = AsyncMock(
            return_value=((111111111, None, 0), (222222222, None, 0))
        )
        monkeypatch.setattr(launcher, "_load_canary_user_state", load_ids)
        await launcher._assert_canary_users_exist((111111111, 222222222))
        load_ids.assert_awaited_once_with((111111111, 222222222))

        load_ids.return_value = ((111111111, None, 0),)
        with pytest.raises(RuntimeError, match="database"):
            await launcher._assert_canary_users_exist((111111111, 222222222))

        load_ids.return_value = ((111111111, "panel-uuid", 0), (222222222, None, 0))
        with pytest.raises(RuntimeError, match="Remnawave"):
            await launcher._assert_canary_users_exist((111111111, 222222222))

        load_ids.return_value = ((111111111, None, 1), (222222222, None, 0))
        with pytest.raises(RuntimeError, match="subscription"):
            await launcher._assert_canary_users_exist((111111111, 222222222))

    asyncio.run(scenario())


class FakeMessage:
    def __init__(self, user_id: int | None, text: str | None = "/start") -> None:
        self.from_user = (
            None if user_id is None else SimpleNamespace(id=user_id, is_bot=False)
        )
        self.text = text
        self.chat = SimpleNamespace(id=123456789)
        self.answer = AsyncMock()


class FakeCallback:
    def __init__(self, user_id: int | None, data: str | None = "back_to_menu") -> None:
        self.from_user = (
            None if user_id is None else SimpleNamespace(id=user_id, is_bot=False)
        )
        self.data = data
        self.answer = AsyncMock()


def test_canary_update_passes_to_upstream_handler() -> None:
    asyncio.run(_canary_update_passes_to_upstream_handler())


async def _canary_update_passes_to_upstream_handler() -> None:
    gate = launcher.CanaryUpdateGate((111111111,))
    handler = AsyncMock(return_value="handled")
    message = FakeMessage(111111111)
    update = SimpleNamespace(message=message, callback_query=None)

    result = await gate(handler, update, {})

    assert result == "handled"
    handler.assert_awaited_once_with(update, {})
    message.answer.assert_not_awaited()


@pytest.mark.parametrize(
    "text", ("/start payload", "/admin", "hello", None)
)
def test_all_canary_messages_pass_to_upstream(
    text: str | None,
) -> None:
    async def scenario() -> None:
        gate = launcher.CanaryUpdateGate((111111111,))
        handler = AsyncMock(return_value="handled")
        message = FakeMessage(111111111, text)
        update = SimpleNamespace(message=message, callback_query=None)
        bot = SimpleNamespace(send_message=AsyncMock())

        assert await gate(handler, update, {"bot": bot}) == "handled"
        handler.assert_awaited_once_with(update, {"bot": bot})
        bot.send_message.assert_not_awaited()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "data",
    (
        "menu_info",
        "menu_rules:2",
        "menu_faq_page:7:2",
        "menu_privacy_policy",
        "menu_public_offer:3",
        "info_page:4:1",
        "noop",
        None,
        "back_to_menu",
        "menu_subscription",
        "subscription_connect",
        "subscription_connect:42",
        "open_subscription_link:42",
        "admin_panel",
        "subscription_purchase",
        "subscription_connect_delete",
        "subscription_connect:abc",
        "open_subscription_link:1:delete",
        "trial_activate",
        "language_select:en",
    ),
)
def test_all_canary_callbacks_pass_to_upstream(data: str | None) -> None:
    async def scenario() -> None:
        gate = launcher.CanaryUpdateGate((111111111,))
        handler = AsyncMock(return_value="handled")
        callback = FakeCallback(111111111, data)
        update = SimpleNamespace(message=None, callback_query=callback)

        assert await gate(handler, update, {}) == "handled"
        handler.assert_awaited_once_with(update, {})
        callback.answer.assert_not_awaited()

    asyncio.run(scenario())


def test_non_canary_message_gets_maintenance_reply_without_upstream_call() -> None:
    asyncio.run(_non_canary_message_gets_maintenance_reply_without_upstream_call())


async def _non_canary_message_gets_maintenance_reply_without_upstream_call() -> None:
    gate = launcher.CanaryUpdateGate((111111111,))
    handler = AsyncMock()
    message = FakeMessage(999999999)
    update = SimpleNamespace(message=message, callback_query=None)
    bot = SimpleNamespace(send_message=AsyncMock())

    assert await gate(handler, update, {"bot": bot}) is None

    handler.assert_not_awaited()
    message.answer.assert_not_awaited()
    bot.send_message.assert_awaited_once_with(
        chat_id=123456789, text=launcher.NON_CANARY_MESSAGE
    )


def test_non_canary_callback_gets_alert_without_upstream_call() -> None:
    asyncio.run(_non_canary_callback_gets_alert_without_upstream_call())


async def _non_canary_callback_gets_alert_without_upstream_call() -> None:
    gate = launcher.CanaryUpdateGate((111111111,))
    handler = AsyncMock()
    callback = FakeCallback(999999999)
    update = SimpleNamespace(message=None, callback_query=callback)

    assert await gate(handler, update, {}) is None

    handler.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        launcher.NON_CANARY_MESSAGE, show_alert=True
    )


def test_unknown_or_senderless_update_is_dropped_before_upstream() -> None:
    asyncio.run(_unknown_or_senderless_update_is_dropped_before_upstream())


async def _unknown_or_senderless_update_is_dropped_before_upstream() -> None:
    gate = launcher.CanaryUpdateGate((111111111,))
    handler = AsyncMock()

    assert await gate(handler, SimpleNamespace(), {}) is None
    assert (
        await gate(
            handler,
            SimpleNamespace(message=FakeMessage(None), callback_query=None),
            {},
        )
        is None
    )

    handler.assert_not_awaited()


class FakeMiddlewareManager:
    def __init__(self) -> None:
        self.existing = object()
        self._middlewares: list[object] = [self.existing]

    def __call__(self, middleware: object) -> None:
        self._middlewares.append(middleware)


class FakeObserver:
    def __init__(self) -> None:
        self.outer_middleware = FakeMiddlewareManager()


class FakeStorage:
    def __init__(self) -> None:
        self.close = AsyncMock()


class FakeDispatcher:
    def __init__(self) -> None:
        self.update = FakeObserver()
        self.storage = FakeStorage()
        self.start_polling = AsyncMock()


class FakeBot:
    def __init__(self, pending: int = 0) -> None:
        self.pending = pending
        self.get_webhook_info = AsyncMock(
            return_value=SimpleNamespace(url="", pending_update_count=pending)
        )
        self.session = SimpleNamespace(close=AsyncMock())


def _platega_module_graph(
    *,
    routes: list[object] | None = None,
    web_api_enabled: bool = False,
) -> tuple[dict[str, object], SimpleNamespace, MagicMock, MagicMock, list[object]]:
    configured_routes = routes or [
        SimpleNamespace(path="/platega-webhook", methods={"GET"}),
        SimpleNamespace(path="/platega-webhook", methods={"POST"}),
    ]
    router = SimpleNamespace(routes=configured_routes)
    payment_service = object()
    payment_service_factory = MagicMock(return_value=payment_service)
    create_payment_router = MagicMock(return_value=router)
    server = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    server_factory = MagicMock(return_value=server)
    apps: list[object] = []

    class FakeFastAPI:
        def __init__(self, **kwargs: object) -> None:
            self.docs_url = kwargs.get("docs_url")
            self.redoc_url = kwargs.get("redoc_url")
            self.openapi_url = kwargs.get("openapi_url")
            self.kwargs = kwargs
            self.included: list[object] = []
            apps.append(self)

        def include_router(self, included_router: object) -> None:
            self.included.append(included_router)

    settings = SimpleNamespace(
        WEB_API_ENABLED=web_api_enabled,
        WEB_API_PORT=8080,
        PLATEGA_WEBHOOK_PATH="/platega-webhook",
        is_platega_enabled=MagicMock(return_value=True),
    )
    modules: dict[str, object] = {
        "app.config": SimpleNamespace(settings=settings),
        "fastapi": SimpleNamespace(FastAPI=FakeFastAPI),
        "app.services.payment_service": SimpleNamespace(
            PaymentService=payment_service_factory
        ),
        "app.webserver.payments": SimpleNamespace(
            create_payment_router=create_payment_router
        ),
        "app.webapi.server": SimpleNamespace(WebAPIServer=server_factory),
    }
    return modules, server, payment_service_factory, server_factory, apps


def test_payment_only_webhook_server_has_exact_route_surface(monkeypatch) -> None:
    async def scenario() -> None:
        modules, server, payment_factory, server_factory, apps = (
            _platega_module_graph()
        )
        monkeypatch.setattr(
            launcher.importlib, "import_module", lambda name: modules[name]
        )
        bot = object()

        result = await launcher._start_platega_webhook_server(bot)

        assert result is server
        payment_factory.assert_called_once_with(bot)
        server_factory.assert_called_once_with(app=apps[0])
        assert apps[0].included == [
            modules["app.webserver.payments"].create_payment_router.return_value
        ]
        assert apps[0].docs_url is None
        assert apps[0].redoc_url is None
        assert apps[0].openapi_url is None
        server.start.assert_awaited_once_with()
        server.stop.assert_not_awaited()

    asyncio.run(scenario())


def test_payment_only_webhook_server_rejects_any_extra_route(monkeypatch) -> None:
    async def scenario() -> None:
        modules, server, _payment_factory, server_factory, _apps = (
            _platega_module_graph(
                routes=[
                    SimpleNamespace(path="/platega-webhook", methods={"GET"}),
                    SimpleNamespace(path="/platega-webhook", methods={"POST"}),
                    SimpleNamespace(path="/health", methods={"GET"}),
                ]
            )
        )
        monkeypatch.setattr(
            launcher.importlib, "import_module", lambda name: modules[name]
        )

        with pytest.raises(RuntimeError, match="outside"):
            await launcher._start_platega_webhook_server(object())

        server_factory.assert_not_called()
        server.start.assert_not_awaited()

    asyncio.run(scenario())


def test_payment_only_webhook_server_rejects_duplicate_route(monkeypatch) -> None:
    async def scenario() -> None:
        modules, server, _payment_factory, server_factory, _apps = (
            _platega_module_graph(
                routes=[
                    SimpleNamespace(path="/platega-webhook", methods={"GET"}),
                    SimpleNamespace(path="/platega-webhook", methods={"GET"}),
                    SimpleNamespace(path="/platega-webhook", methods={"POST"}),
                ]
            )
        )
        monkeypatch.setattr(
            launcher.importlib, "import_module", lambda name: modules[name]
        )

        with pytest.raises(RuntimeError, match="duplicate"):
            await launcher._start_platega_webhook_server(object())

        server_factory.assert_not_called()
        server.start.assert_not_awaited()

    asyncio.run(scenario())


def test_payment_only_webhook_server_requires_web_api_disabled(monkeypatch) -> None:
    async def scenario() -> None:
        modules, server, _payment_factory, server_factory, _apps = (
            _platega_module_graph(web_api_enabled=True)
        )
        imported: list[str] = []

        def fake_import(name: str) -> object:
            imported.append(name)
            return modules[name]

        monkeypatch.setattr(launcher.importlib, "import_module", fake_import)

        with pytest.raises(RuntimeError, match="WEB_API_ENABLED"):
            await launcher._start_platega_webhook_server(object())

        assert imported == ["app.config"]
        server_factory.assert_not_called()
        server.start.assert_not_awaited()

    asyncio.run(scenario())


def test_payment_only_webhook_server_stops_after_start_failure(monkeypatch) -> None:
    async def scenario() -> None:
        modules, server, _payment_factory, _server_factory, _apps = (
            _platega_module_graph()
        )
        server.start.side_effect = RuntimeError("bind failed")
        monkeypatch.setattr(
            launcher.importlib, "import_module", lambda name: modules[name]
        )

        with pytest.raises(RuntimeError, match="bind failed"):
            await launcher._start_platega_webhook_server(object())

        server.stop.assert_awaited_once_with()

    asyncio.run(scenario())


def test_platega_webhook_activation_is_explicit_and_keeps_web_api_off() -> None:
    assert launcher._platega_webhook_requested({}) is False
    assert (
        launcher._platega_webhook_requested(
            {"PLATEGA_ENABLED": "true", "WEB_API_ENABLED": "false"}
        )
        is True
    )
    with pytest.raises(RuntimeError, match="canonical"):
        launcher._platega_webhook_requested({"PLATEGA_ENABLED": "True"})
    with pytest.raises(RuntimeError, match="WEB_API_ENABLED"):
        launcher._platega_webhook_requested(
            {"PLATEGA_ENABLED": "true", "WEB_API_ENABLED": "true"}
        )


def test_runtime_uses_only_setup_bot_and_sequential_allowlisted_polling(
    monkeypatch, tmp_path: Path
) -> None:
    asyncio.run(
        _runtime_uses_only_setup_bot_and_sequential_allowlisted_polling(
            monkeypatch, tmp_path
        )
    )


async def _runtime_uses_only_setup_bot_and_sequential_allowlisted_polling(
    monkeypatch, tmp_path: Path
) -> None:
    queue_original_start = AsyncMock()
    maintenance_original_start = AsyncMock()
    maintenance_original_set_bot = MagicMock()
    queue = SimpleNamespace(start=queue_original_start, _task=None)
    maintenance = SimpleNamespace(
        start_monitoring=maintenance_original_start,
        set_bot=maintenance_original_set_bot,
        _bot=None,
        _check_task=None,
    )
    bot = FakeBot()
    dispatcher = FakeDispatcher()
    auth_module = SimpleNamespace(
        asyncio=SimpleNamespace(create_task=MagicMock()),
        _refresh_remnawave_description=AsyncMock(),
    )

    async def setup_bot() -> tuple[FakeBot, FakeDispatcher]:
        # Simulate the known v3.65.1 setup_bot retry-queue side effect. The
        # launcher must replace this method before setup executes.
        maintenance.set_bot(bot)
        await queue.start()
        return bot, dispatcher

    modules = {
        "app.services.remnawave_retry_queue": SimpleNamespace(
            remnawave_retry_queue=queue
        ),
        "app.services.maintenance_service": SimpleNamespace(
            maintenance_service=maintenance
        ),
        "app.middlewares.auth": auth_module,
        "app.bot": SimpleNamespace(setup_bot=setup_bot),
        "app.utils.cache": SimpleNamespace(cache=SimpleNamespace(close=AsyncMock())),
    }
    imported: list[str] = []

    def fake_import(name: str):
        imported.append(name)
        if name == "main":
            raise AssertionError("main must never be imported")
        return modules[name]

    monkeypatch.setattr(launcher.importlib, "import_module", fake_import)
    monkeypatch.setattr(
        launcher,
        "verify_telegram_state",
        lambda _token, _bot_id: {"id": 987654321},
    )
    monkeypatch.setattr(launcher, "READY_FILE", tmp_path / "ready")
    webhook_server = SimpleNamespace(stop=AsyncMock())

    async def start_webhook(started_bot: object) -> object:
        assert started_bot is bot
        assert not (tmp_path / "ready").exists()
        return webhook_server

    start_webhook_mock = AsyncMock(side_effect=start_webhook)
    monkeypatch.setattr(
        launcher, "_start_platega_webhook_server", start_webhook_mock
    )

    async def start_polling(*_args: object, **_kwargs: object) -> None:
        assert (tmp_path / "ready").is_file()

    dispatcher.start_polling.side_effect = start_polling
    load_ids = AsyncMock(
        return_value=((111111111, None, 0), (222222222, None, 0))
    )
    monkeypatch.setattr(launcher, "_load_canary_user_state", load_ids)

    await launcher.run_canary(
        {
            "BOT_TOKEN": TOKEN,
            "CANARY_TELEGRAM_IDS": "111111111,222222222",
            "PLATEGA_ENABLED": "true",
            "WEB_API_ENABLED": "false",
        },
        {"CANARY_BOT_TELEGRAM_ID": "987654321"},
    )

    assert "main" not in imported
    assert imported.count("app.bot") == 1
    assert imported.index("app.middlewares.auth") < imported.index("app.bot")
    load_ids.assert_awaited_once_with((111111111, 222222222))
    queue_original_start.assert_not_awaited()
    maintenance_original_start.assert_not_awaited()
    maintenance_original_set_bot.assert_not_called()
    assert maintenance._bot is bot
    assert maintenance.is_maintenance_active() is False
    registered = dispatcher.update.outer_middleware._middlewares
    assert len(registered) == 2
    gate = registered[0]
    assert isinstance(gate, launcher.CanaryUpdateGate)
    assert gate.canary_ids == frozenset({111111111, 222222222})
    assert registered[1] is dispatcher.update.outer_middleware.existing
    start_webhook_mock.assert_awaited_once_with(bot)
    dispatcher.start_polling.assert_awaited_once()
    args = dispatcher.start_polling.await_args.args
    kwargs = dispatcher.start_polling.await_args.kwargs
    assert args == (bot,)
    assert kwargs["allowed_updates"] == ["message", "callback_query"]
    assert kwargs["handle_as_tasks"] is False
    assert kwargs["tasks_concurrency_limit"] == 1
    assert "skip_updates" not in kwargs
    assert (tmp_path / "ready").is_file()
    webhook_server.stop.assert_awaited_once_with()


def test_second_live_backlog_check_refuses_polling(
    monkeypatch, tmp_path: Path
) -> None:
    asyncio.run(_second_live_backlog_check_refuses_polling(monkeypatch, tmp_path))


async def _second_live_backlog_check_refuses_polling(
    monkeypatch, tmp_path: Path
) -> None:
    queue = SimpleNamespace(start=AsyncMock(), _task=None)
    maintenance = SimpleNamespace(
        start_monitoring=AsyncMock(), set_bot=MagicMock(), _bot=None, _check_task=None
    )
    bot = FakeBot(pending=1)
    dispatcher = FakeDispatcher()
    auth_module = SimpleNamespace(
        asyncio=SimpleNamespace(create_task=MagicMock()),
        _refresh_remnawave_description=AsyncMock(),
    )

    async def setup_bot() -> tuple[FakeBot, FakeDispatcher]:
        return bot, dispatcher

    modules = {
        "app.services.remnawave_retry_queue": SimpleNamespace(
            remnawave_retry_queue=queue
        ),
        "app.services.maintenance_service": SimpleNamespace(
            maintenance_service=maintenance
        ),
        "app.middlewares.auth": auth_module,
        "app.bot": SimpleNamespace(setup_bot=setup_bot),
        "app.utils.cache": SimpleNamespace(cache=SimpleNamespace(close=AsyncMock())),
    }
    monkeypatch.setattr(
        launcher.importlib, "import_module", lambda name: modules[name]
    )
    monkeypatch.setattr(
        launcher,
        "verify_telegram_state",
        lambda _token, _bot_id: {"id": 987654321},
    )
    monkeypatch.setattr(launcher, "READY_FILE", tmp_path / "ready")
    webhook_server = SimpleNamespace(stop=AsyncMock())
    start_webhook = AsyncMock(return_value=webhook_server)
    monkeypatch.setattr(
        launcher, "_start_platega_webhook_server", start_webhook
    )
    monkeypatch.setattr(
        launcher,
        "_load_canary_user_state",
        AsyncMock(return_value=((111111111, None, 0),)),
    )

    with pytest.raises(RuntimeError, match="pending"):
        await launcher.run_canary(
            {
                "BOT_TOKEN": TOKEN,
                "CANARY_TELEGRAM_IDS": "111111111",
                "PLATEGA_ENABLED": "true",
                "WEB_API_ENABLED": "false",
            },
            {"CANARY_BOT_TELEGRAM_ID": "987654321"},
        )

    start_webhook.assert_awaited_once_with(bot)
    webhook_server.stop.assert_awaited_once_with()
    dispatcher.start_polling.assert_not_awaited()
    assert not (tmp_path / "ready").exists()


def test_missing_canary_identity_in_imported_database_refuses_polling(
    monkeypatch, tmp_path: Path
) -> None:
    asyncio.run(_missing_canary_identity_refuses_polling(monkeypatch, tmp_path))


async def _missing_canary_identity_refuses_polling(
    monkeypatch, tmp_path: Path
) -> None:
    queue = SimpleNamespace(start=AsyncMock(), _task=None)
    maintenance = SimpleNamespace(
        start_monitoring=AsyncMock(), set_bot=MagicMock(), _bot=None, _check_task=None
    )
    bot = FakeBot()
    dispatcher = FakeDispatcher()
    modules = {
        "app.services.remnawave_retry_queue": SimpleNamespace(
            remnawave_retry_queue=queue
        ),
        "app.services.maintenance_service": SimpleNamespace(
            maintenance_service=maintenance
        ),
        "app.middlewares.auth": SimpleNamespace(
            asyncio=SimpleNamespace(create_task=MagicMock()),
            _refresh_remnawave_description=AsyncMock(),
        ),
        "app.bot": SimpleNamespace(setup_bot=AsyncMock(return_value=(bot, dispatcher))),
        "app.utils.cache": SimpleNamespace(cache=SimpleNamespace(close=AsyncMock())),
    }
    monkeypatch.setattr(launcher.importlib, "import_module", lambda name: modules[name])
    monkeypatch.setattr(
        launcher,
        "verify_telegram_state",
        lambda _token, _bot_id: {"id": 987654321},
    )
    monkeypatch.setattr(launcher, "READY_FILE", tmp_path / "ready")
    monkeypatch.setattr(
        launcher,
        "_load_canary_user_state",
        AsyncMock(return_value=((111111111, None, 0),)),
    )

    with pytest.raises(RuntimeError, match="database"):
        await launcher.run_canary(
            {
                "BOT_TOKEN": TOKEN,
                "CANARY_TELEGRAM_IDS": "111111111,222222222",
            },
            {"CANARY_BOT_TELEGRAM_ID": "987654321"},
        )

    dispatcher.start_polling.assert_not_awaited()
    assert not (tmp_path / "ready").exists()


def test_auth_profile_refresh_sink_is_closed_without_task_or_external_call(
    monkeypatch,
) -> None:
    external_update = AsyncMock()

    async def original_refresh(*_args: object, **_kwargs: object) -> None:
        await external_update()

    original_create_task = MagicMock()
    auth_module = SimpleNamespace(
        asyncio=SimpleNamespace(create_task=original_create_task),
        _refresh_remnawave_description=original_refresh,
    )
    modules = {
        "app.services.remnawave_retry_queue": SimpleNamespace(
            remnawave_retry_queue=SimpleNamespace(start=AsyncMock())
        ),
        "app.services.maintenance_service": SimpleNamespace(
            maintenance_service=SimpleNamespace(start_monitoring=AsyncMock())
        ),
        "app.middlewares.auth": auth_module,
    }
    monkeypatch.setattr(launcher.importlib, "import_module", lambda name: modules[name])

    launcher._install_setup_safety_stubs()

    # Model AuthMiddleware's exact profile_updated + remnawave_uuid sink.
    profile_updated = True
    remnawave_uuid = "11111111-1111-4111-8111-111111111111"
    if profile_updated and remnawave_uuid:
        refresh = auth_module._refresh_remnawave_description(
            remnawave_uuid, "updated profile", 111111111
        )
        result = auth_module.asyncio.create_task(refresh)

    assert result is None
    original_create_task.assert_not_called()
    external_update.assert_not_awaited()


def test_launcher_source_has_no_upstream_main_or_scheduler_entrypoints() -> None:
    source = inspect.getsource(launcher)
    assert "main.main" not in source
    assert 'import_module("main")' not in source
    assert "create_unified_app" not in source
    assert "start_monitoring()" not in source
    assert "process_pending()" not in source
    assert "delete_webhook" not in source.lower()
    assert "set_webhook" not in source.lower()
    assert launcher.ALLOWED_UPDATE_TYPES == ("message", "callback_query")


def test_launcher_cli_hides_unexpected_runtime_errors(monkeypatch, capsys) -> None:
    async def fail_sensitively(*_args: object, **_kwargs: object) -> None:
        raise Exception("postgresql://user:secret@legacy-db/res_connect")

    monkeypatch.setattr(launcher, "run_canary", fail_sensitively)
    monkeypatch.setattr(launcher, "parse_env", lambda _path: {})
    monkeypatch.setattr(
        launcher.argparse.ArgumentParser,
        "parse_args",
        lambda _self: SimpleNamespace(guard_file=Path("guard")),
    )

    assert launcher.main() == 1
    output = capsys.readouterr().out
    assert "refused to start safely" in output
    assert "stage=" in output
    assert "secret" not in output


def test_any_observed_background_task_fails_closed() -> None:
    running_task = MagicMock()
    running_task.done.return_value = False
    with pytest.raises(RuntimeError, match="retry queue"):
        launcher._assert_no_background_tasks(
            SimpleNamespace(_task=running_task), SimpleNamespace(_check_task=None)
        )
    with pytest.raises(RuntimeError, match="maintenance"):
        launcher._assert_no_background_tasks(
            SimpleNamespace(_task=None), SimpleNamespace(_check_task=running_task)
        )
