from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import MenuButtonWebApp, WebAppInfo

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.api_client import RESConnectAPIClient
from fractal_remnawave_bot.handlers import build_router
from fractal_remnawave_bot.notification_worker import run_notification_worker


async def run() -> None:
    settings = Settings.from_env()
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=settings.bot_parse_mode),
    )
    dispatcher = Dispatcher()
    api = RESConnectAPIClient(settings)
    dispatcher.include_router(build_router(settings, api))
    if settings.mini_app_url:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="RES Connect",
                web_app=WebAppInfo(url=settings.mini_app_url),
            )
        )
    notification_task = asyncio.create_task(run_notification_worker(bot, api, settings), name="notification-worker")
    try:
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        notification_task.cancel()
        await asyncio.gather(notification_task, return_exceptions=True)
