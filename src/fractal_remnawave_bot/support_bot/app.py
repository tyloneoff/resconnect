from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType

from fractal_remnawave_bot.config import ConfigError
from fractal_remnawave_bot.support_bot.api_client import (
    SupportRelayAPIClient,
    SupportRelayAPIError,
)
from fractal_remnawave_bot.support_bot.config import SupportBotSettings
from fractal_remnawave_bot.support_bot.relay import SupportRelay


logger = logging.getLogger(__name__)
PRUNE_INTERVAL_SECONDS = 6 * 60 * 60


async def prune_periodically(
    api: SupportRelayAPIClient,
    retention_days: int,
    *,
    interval_seconds: float = PRUNE_INTERVAL_SECONDS,
) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            deleted = await api.prune(retention_days)
        except SupportRelayAPIError:
            logger.exception("Could not prune expired support relay routes")
        else:
            logger.info("Pruned %s expired support relay routes", deleted)


async def run() -> None:
    settings = SupportBotSettings.from_env()
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=settings.parse_mode),
    )
    prune_task: asyncio.Task[None] | None = None
    try:
        identity = await bot.get_me()
        if not identity.username or identity.username.casefold() != settings.expected_username.casefold():
            raise ConfigError(
                "SUPPORT_BOT_TOKEN belongs to "
                f"@{identity.username or 'unknown'}, expected @{settings.expected_username}.",
            )

        if settings.group_id is not None:
            support_chat = await bot.get_chat(settings.group_id)
            if support_chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
                raise ConfigError("SUPPORT_GROUP_ID must identify a Telegram group or supergroup.")
        else:
            logger.warning(
                "SUPPORT_GROUP_ID is empty; relay is disabled until /chatid is used in the support group",
            )

        api = SupportRelayAPIClient(settings)
        await api.prune(settings.relay_retention_days)
        prune_task = asyncio.create_task(
            prune_periodically(api, settings.relay_retention_days),
            name="support-relay-prune",
        )

        dispatcher = Dispatcher()
        dispatcher.include_router(SupportRelay(settings, api).build_router())
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
            close_bot_session=False,
        )
    finally:
        if prune_task is not None:
            prune_task.cancel()
            with suppress(asyncio.CancelledError):
                await prune_task
        await bot.session.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
