from __future__ import annotations

import argparse
import asyncio
import http.client
import importlib
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

try:
    from .bedolaga_canary_preflight import parse_canary_ids, parse_env
except ImportError:  # pragma: no cover - direct container script execution
    from bedolaga_canary_preflight import parse_canary_ids, parse_env


ALLOWED_UPDATE_TYPES: Final = ("message", "callback_query")
ALLOWED_TELEGRAM_READS: Final = frozenset(("getMe", "getWebhookInfo"))
PLATEGA_WEBHOOK_PATH: Final = "/platega-webhook"
PLATEGA_WEBHOOK_ROUTES: Final = frozenset(
    (("GET", PLATEGA_WEBHOOK_PATH), ("POST", PLATEGA_WEBHOOK_PATH))
)
NON_CANARY_MESSAGE: Final = (
    "Сервис обновляется. Пожалуйста, попробуйте снова немного позже."
)
READY_FILE = Path("/tmp/res-connect-bedolaga-canary-ready")
_STARTUP_STAGE: str = "not-started"


def _set_startup_stage(stage: str) -> None:
    global _STARTUP_STAGE
    _STARTUP_STAGE = stage


def telegram_read(token: str, method: str) -> dict[str, object]:
    """Perform one explicitly allowlisted Telegram Bot API state read."""

    if method not in ALLOWED_TELEGRAM_READS:
        raise ValueError("Telegram method is not allowed during canary startup")
    connection = http.client.HTTPSConnection("api.telegram.org", timeout=10)
    try:
        connection.request("GET", f"/bot{token}/{method}")
        response = connection.getresponse()
        body = response.read(64 * 1024)
    finally:
        connection.close()
    if response.status != 200:
        raise RuntimeError("Telegram state probe failed")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Telegram state probe returned invalid data") from exc
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise RuntimeError("Telegram state probe was rejected")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("Telegram state probe returned an invalid result")
    return result


def _validate_webhook_state(info: object) -> None:
    if isinstance(info, dict):
        url = info.get("url")
        pending = info.get("pending_update_count")
    else:
        url = getattr(info, "url", None)
        pending = getattr(info, "pending_update_count", None)
    if url != "":
        raise RuntimeError("Telegram webhook must be absent before canary polling")
    if isinstance(pending, bool) or not isinstance(pending, int) or pending != 0:
        raise RuntimeError("Telegram pending_update_count must be exactly zero")


def verify_telegram_state(token: str, expected_bot_id: str) -> dict[str, object]:
    identity = telegram_read(token, "getMe")
    if str(identity.get("id", "")) != expected_bot_id:
        raise RuntimeError("Telegram bot identity does not match the canary guard")
    webhook = telegram_read(token, "getWebhookInfo")
    _validate_webhook_state(webhook)
    return identity


class CanaryUpdateGate:
    """Block every non-canary update before Bedolaga's Auth middleware."""

    def __init__(self, canary_ids: tuple[int, ...]) -> None:
        if not canary_ids:
            raise ValueError("canary allowlist must not be empty")
        self.canary_ids = frozenset(canary_ids)

    async def __call__(
        self,
        handler: Callable[[object, dict[str, Any]], Awaitable[Any]],
        event: object,
        data: dict[str, Any],
    ) -> Any:
        message = getattr(event, "message", None)
        callback = getattr(event, "callback_query", None)
        telegram_event = message if message is not None else callback
        user = getattr(telegram_event, "from_user", None)
        user_id = getattr(user, "id", None)

        is_canary = isinstance(user_id, int) and user_id in self.canary_ids
        # The raw gate remains the security boundary: every update from outside
        # the explicit allowlist is rejected before Bedolaga middleware. The
        # approved canary identity may exercise the complete user interface.
        if is_canary and (message is not None or callback is not None):
            return await handler(event, data)

        response = NON_CANARY_MESSAGE

        if message is not None and user is not None:
            bot = data.get("bot")
            chat = getattr(message, "chat", None)
            chat_id = getattr(chat, "id", None)
            send_message = getattr(bot, "send_message", None)
            if callable(send_message) and isinstance(chat_id, int):
                # Bypass Bedolaga's global Message.answer photo patch. The
                # maintenance response remains one direct Telegram call with
                # no application middleware, DB, cache, or Remnawave access.
                await send_message(chat_id=chat_id, text=response)
        elif callback is not None and user is not None:
            await callback.answer(response, show_alert=True)
        return None


async def _disabled_background_start(*_args: object, **_kwargs: object) -> None:
    return None


def _install_setup_safety_stubs() -> tuple[object, object]:
    retry_module = importlib.import_module("app.services.remnawave_retry_queue")
    maintenance_module = importlib.import_module("app.services.maintenance_service")
    auth_module = importlib.import_module("app.middlewares.auth")
    retry_queue = retry_module.remnawave_retry_queue
    maintenance_service = maintenance_module.maintenance_service

    # setup_bot() in the reviewed v3.65.1 source starts the retry queue itself.
    # Keep these stubs installed for the process lifetime so neither that call
    # nor a later handler can create either background loop.
    retry_queue.start = _disabled_background_start
    maintenance_service.start_monitoring = _disabled_background_start
    # Maintenance stays enabled in configuration so the fail-closed preflight
    # remains valid. Inside this process it must not block the allowlisted user;
    # non-canary updates are already stopped by the first raw Update gate.
    maintenance_service.is_maintenance_active = lambda: False

    # MaintenanceService.set_bot() creates an untracked asyncio task whenever
    # MAINTENANCE_MODE=true. Keep only the required in-memory bot reference;
    # the first raw Update gate owns the maintenance response for non-canaries.
    def set_bot_without_background_task(bot: object) -> None:
        maintenance_service._bot = bot

    maintenance_service.set_bot = set_bot_without_background_task

    # AuthMiddleware updates imported Telegram profile fields and otherwise
    # schedules a Remnawave UPDATE whenever an existing user has a panel UUID.
    # Replace that sink before app.bot imports/registers the middleware. Its
    # module-local asyncio proxy closes only our known no-op coroutine and never
    # creates a Task; any new Auth task path fails closed.
    async def disabled_remnawave_description_refresh(
        *_args: object, **_kwargs: object
    ) -> None:
        return None

    disabled_code = disabled_remnawave_description_refresh.__code__
    real_asyncio = auth_module.asyncio

    class AuthAsyncioProxy:
        def __getattr__(self, name: str) -> object:
            return getattr(real_asyncio, name)

        @staticmethod
        def create_task(awaitable: object, *_args: object, **_kwargs: object) -> None:
            coroutine_code = getattr(awaitable, "cr_code", None)
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            if coroutine_code is not disabled_code:
                raise RuntimeError("Auth middleware attempted an unexpected task")
            return None

    auth_module._refresh_remnawave_description = (
        disabled_remnawave_description_refresh
    )
    auth_module.asyncio = AuthAsyncioProxy()
    return retry_queue, maintenance_service


async def _load_canary_user_state(
    canary_ids: tuple[int, ...],
) -> tuple[tuple[int, str | None, int], ...]:
    """Read identity, panel binding, and subscription count without a commit."""

    database_module = importlib.import_module("app.database.database")
    models_module = importlib.import_module("app.database.models")
    sqlalchemy_module = importlib.import_module("sqlalchemy")
    statement = (
        sqlalchemy_module.select(
            models_module.User.telegram_id,
            models_module.User.remnawave_uuid,
            sqlalchemy_module.func.count(models_module.Subscription.id),
        )
        .outerjoin(
            models_module.Subscription,
            models_module.Subscription.user_id == models_module.User.id,
        )
        .where(
            models_module.User.telegram_id.in_(canary_ids),
            models_module.User.status == "active",
            models_module.User.auth_type == "telegram",
        )
        .group_by(models_module.User.telegram_id, models_module.User.remnawave_uuid)
    )
    async with database_module.AsyncSessionLocal() as session:
        result = await session.execute(statement)
        rows = result.all()
    normalized: list[tuple[int, str | None, int]] = []
    for telegram_id, remnawave_uuid, subscription_count in rows:
        if (
            isinstance(telegram_id, bool)
            or not isinstance(telegram_id, int)
            or (remnawave_uuid is not None and not isinstance(remnawave_uuid, str))
            or isinstance(subscription_count, bool)
            or not isinstance(subscription_count, int)
        ):
            raise RuntimeError("canary database identity query returned invalid data")
        normalized.append((telegram_id, remnawave_uuid, subscription_count))
    return tuple(sorted(normalized))


async def _assert_canary_users_exist(canary_ids: tuple[int, ...]) -> None:
    loaded = await _load_canary_user_state(canary_ids)
    if tuple(row[0] for row in loaded) != canary_ids:
        raise RuntimeError("every canary identity must already exist exactly in the database")
    if any(row[1] is not None for row in loaded):
        raise RuntimeError("canary identities must have no Remnawave UUID")
    if any(row[2] != 0 for row in loaded):
        raise RuntimeError("canary identities must own zero subscriptions")


@contextmanager
def _refuse_setup_tasks():
    original_create_task = asyncio.create_task
    attempted: list[str] = []

    def refuse(coroutine: object, *_args: object, **_kwargs: object):
        attempted.append(type(coroutine).__name__)
        close = getattr(coroutine, "close", None)
        if callable(close):
            close()
        raise RuntimeError("setup attempted to create a background task")

    asyncio.create_task = refuse  # type: ignore[assignment]
    try:
        yield
    finally:
        asyncio.create_task = original_create_task
    if attempted:
        raise RuntimeError("setup attempted to create a background task")


def _assert_no_background_tasks(retry_queue: object, maintenance_service: object) -> None:
    retry_task = getattr(retry_queue, "_task", None)
    maintenance_task = getattr(maintenance_service, "_check_task", None)
    if retry_task is not None and not retry_task.done():
        raise RuntimeError("Remnawave retry queue unexpectedly started")
    if maintenance_task is not None and not maintenance_task.done():
        raise RuntimeError("maintenance monitoring unexpectedly started")


def _install_first_update_gate(dispatcher: object, gate: CanaryUpdateGate) -> None:
    """Prepend the gate to aiogram 3.29.1's raw Update middleware chain."""

    update_observer = getattr(dispatcher, "update", None)
    manager = getattr(update_observer, "outer_middleware", None)
    middlewares = getattr(manager, "_middlewares", None)
    if not isinstance(middlewares, list):
        raise RuntimeError("raw Update middleware order cannot be enforced")
    middlewares.insert(0, gate)
    if middlewares[0] is not gate:
        raise RuntimeError("canary gate is not the first Update middleware")


def _http_route_set(router: object) -> frozenset[tuple[str, str]]:
    """Return the exact HTTP method/path surface exposed by one router."""

    routes = getattr(router, "routes", None)
    if not isinstance(routes, list):
        raise RuntimeError("payment router routes cannot be inspected")

    found: set[tuple[str, str]] = set()
    for route in routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if not isinstance(path, str) or not isinstance(
            methods, (set, frozenset, list, tuple)
        ):
            raise RuntimeError("payment router contains an unsupported route")
        for method in methods:
            if not isinstance(method, str):
                raise RuntimeError("payment router contains an invalid HTTP method")
            route_key = (method.upper(), path)
            if route_key in found:
                raise RuntimeError("payment router contains a duplicate route")
            found.add(route_key)
    return frozenset(found)


def _platega_webhook_requested(values: Mapping[str, str]) -> bool:
    value = values.get("PLATEGA_ENABLED", "false")
    if value not in {"true", "false"}:
        raise RuntimeError("PLATEGA_ENABLED must be canonical true or false")
    if value == "true" and values.get("WEB_API_ENABLED", "false") != "false":
        raise RuntimeError("WEB_API_ENABLED must remain false in the canary")
    return value == "true"


async def _start_platega_webhook_server(bot: object) -> object:
    """Start a payment-only FastAPI server using the reviewed vendor router."""

    config_module = importlib.import_module("app.config")
    settings = config_module.settings
    if getattr(settings, "WEB_API_ENABLED", None) is not False:
        raise RuntimeError("WEB_API_ENABLED must remain false in the canary")
    if getattr(settings, "PLATEGA_WEBHOOK_PATH", None) != PLATEGA_WEBHOOK_PATH:
        raise RuntimeError("Platega webhook path is not the reviewed path")
    if getattr(settings, "WEB_API_PORT", None) != 8080:
        raise RuntimeError("Platega webhook server must listen on port 8080")
    is_platega_enabled = getattr(settings, "is_platega_enabled", None)
    if not callable(is_platega_enabled) or is_platega_enabled() is not True:
        raise RuntimeError("Platega is not fully configured")

    fastapi_module = importlib.import_module("fastapi")
    payment_service_module = importlib.import_module("app.services.payment_service")
    payments_module = importlib.import_module("app.webserver.payments")

    payment_service = payment_service_module.PaymentService(bot)
    payment_router = payments_module.create_payment_router(bot, payment_service)
    if payment_router is None:
        raise RuntimeError("Platega payment router was not created")
    if _http_route_set(payment_router) != PLATEGA_WEBHOOK_ROUTES:
        raise RuntimeError("payment router exposes routes outside the Platega webhook")

    app = fastapi_module.FastAPI(
        title="RES Connect Platega canary webhook",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(payment_router)
    if any(
        getattr(app, attribute, None) is not None
        for attribute in ("docs_url", "redoc_url", "openapi_url")
    ):
        raise RuntimeError("Platega webhook application exposed documentation")

    server_module = importlib.import_module("app.webapi.server")
    server = server_module.WebAPIServer(app=app)
    try:
        await server.start()
    except BaseException:
        try:
            await server.stop()
        except Exception:
            pass
        raise
    return server


async def _close_failed_setup(bot: object | None, dispatcher: object | None) -> None:
    if dispatcher is not None:
        storage = getattr(dispatcher, "storage", None)
        close = getattr(storage, "close", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass
    if bot is not None:
        session = getattr(bot, "session", None)
        close = getattr(session, "close", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass
    try:
        cache_module = importlib.import_module("app.utils.cache")
        await cache_module.cache.close()
    except Exception:
        pass


async def run_canary(
    values: Mapping[str, str], guard_values: Mapping[str, str]
) -> None:
    """Start only Bedolaga setup plus sequential, update-gated polling."""

    token = values.get("BOT_TOKEN", "")
    bot_id = guard_values.get("CANARY_BOT_TELEGRAM_ID", "")
    canary_ids = parse_canary_ids(values.get("CANARY_TELEGRAM_IDS", ""))
    if not token or not bot_id:
        raise RuntimeError("canary identity configuration is incomplete")

    READY_FILE.unlink(missing_ok=True)

    # First check occurs before importing the Bedolaga application and before
    # opening its database or Redis connections.
    _set_startup_stage("telegram-precheck")
    verify_telegram_state(token, bot_id)

    _set_startup_stage("safety-stubs")
    retry_queue, maintenance_service = _install_setup_safety_stubs()
    _set_startup_stage("app-import")
    app_bot = importlib.import_module("app.bot")
    bot: object | None = None
    dispatcher: object | None = None
    webhook_server: object | None = None
    polling_started = False
    try:
        _set_startup_stage("setup-bot")
        with _refuse_setup_tasks():
            bot, dispatcher = await app_bot.setup_bot()
        _set_startup_stage("background-task-check")
        _assert_no_background_tasks(retry_queue, maintenance_service)

        # Auth permits /start registration. Prove the imported account rows
        # exist first so the canary can never create a fresh user accidentally.
        _set_startup_stage("database-identity")
        await _assert_canary_users_exist(canary_ids)

        # The raw Update observer is outside all message/callback middleware
        # registered by setup_bot(), including AuthMiddleware and its DB/RW path.
        _set_startup_stage("update-gate")
        _install_first_update_gate(dispatcher, CanaryUpdateGate(canary_ids))

        # Keep WEB_API_ENABLED=false: its vendor path exposes the complete
        # administrative API. When a future, separately gated Platega canary is
        # requested, host only the reviewed payment router on a blank FastAPI
        # application. The current production-canary preflight still requires
        # PLATEGA_ENABLED=false, so this dormant path cannot activate payment.
        if _platega_webhook_requested(values):
            _set_startup_stage("platega-webhook")
            webhook_server = await _start_platega_webhook_server(bot)

        # setup_bot() can take time. Recheck immediately before the first
        # getUpdates request so stale startup evidence cannot hide a backlog.
        _set_startup_stage("telegram-prepoll")
        _validate_webhook_state(await bot.get_webhook_info())

        _set_startup_stage("ready-file")
        READY_FILE.write_text("ready\n", encoding="ascii")
        polling_started = True
        _set_startup_stage("polling")
        await dispatcher.start_polling(
            bot,
            allowed_updates=list(ALLOWED_UPDATE_TYPES),
            handle_as_tasks=False,
            tasks_concurrency_limit=1,
            close_bot_session=True,
        )
    except BaseException:
        READY_FILE.unlink(missing_ok=True)
        if webhook_server is not None:
            try:
                await webhook_server.stop()
            except Exception:
                pass
            webhook_server = None
        if not polling_started:
            await _close_failed_setup(bot, dispatcher)
        raise
    finally:
        if webhook_server is not None:
            try:
                await webhook_server.stop()
            except Exception:
                READY_FILE.unlink(missing_ok=True)
                raise


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the downstream RES Connect Bedolaga canary launcher"
    )
    parser.add_argument("--guard-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        asyncio.run(run_canary(dict(os.environ), parse_env(args.guard_file)))
    except Exception:
        print(
            "Bedolaga canary launcher refused to start safely "
            f"(stage={_STARTUP_STAGE})."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
