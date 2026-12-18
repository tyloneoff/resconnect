from __future__ import annotations

import asyncio
import logging
from html import escape
from math import ceil

from aiogram import F, Router
from aiogram.enums import ChatType, ContentType
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ReactionTypeEmoji, ReplyParameters

from fractal_remnawave_bot.support_bot.api_client import (
    SupportRelayAPIClient,
    SupportRelayAPIError,
    SupportRelayAPIRejected,
    SupportRelayBindingResult,
    SupportRelayRouteNotFound,
)
from fractal_remnawave_bot.support_bot.config import SupportBotSettings
from fractal_remnawave_bot.support_bot.throttle import PerUserThrottle


logger = logging.getLogger(__name__)

GROUP_CHAT_TYPES = {ChatType.GROUP, ChatType.SUPERGROUP}
SAFE_OPERATOR_CONTENT_TYPES = {
    ContentType.TEXT,
    ContentType.PHOTO,
    ContentType.VIDEO,
    ContentType.ANIMATION,
    ContentType.AUDIO,
    ContentType.DOCUMENT,
    ContentType.VOICE,
    ContentType.VIDEO_NOTE,
    ContentType.STICKER,
}


class SupportRelay:
    def __init__(
        self,
        settings: SupportBotSettings,
        api: SupportRelayAPIClient,
        *,
        user_throttle: PerUserThrottle | None = None,
        global_throttle: PerUserThrottle | None = None,
        notice_throttle: PerUserThrottle | None = None,
    ) -> None:
        self.settings = settings
        self.api = api
        self.user_throttle = user_throttle or PerUserThrottle()
        self.global_throttle = global_throttle or PerUserThrottle(
            burst=10,
            window_seconds=60,
            max_users=1,
        )
        self.notice_throttle = notice_throttle or PerUserThrottle(
            burst=1,
            window_seconds=5,
        )

    def build_router(self) -> Router:
        router = Router(name="res-connect-support-relay")
        router.message.register(
            self.show_chat_id,
            Command("chatid"),
            F.chat.type.in_(GROUP_CHAT_TYPES),
        )
        router.message.register(
            self.start,
            CommandStart(),
            F.chat.type == ChatType.PRIVATE,
        )
        router.message.register(
            self.help,
            Command("help"),
            F.chat.type == ChatType.PRIVATE,
        )
        router.message.register(
            self.relay_operator_reply,
            F.chat.type.in_(GROUP_CHAT_TYPES),
        )
        router.message.register(
            self.relay_user_message,
            F.chat.type == ChatType.PRIVATE,
        )
        return router

    async def show_chat_id(self, message: Message) -> None:
        await message.answer(
            "ID этой группы: "
            f"<code>{message.chat.id}</code>\n\n"
            "Укажите его в <code>SUPPORT_GROUP_ID</code> и перезапустите "
            "сервис <code>support-bot</code>.",
        )

    async def start(self, message: Message) -> None:
        await message.answer(
            "<b>Поддержка RES Connect</b>\n\n"
            "Опишите проблему и при необходимости приложите скриншот, документ "
            "или голосовое сообщение. Ответ сотрудника придёт в этот чат от имени бота.\n\n"
            "Не отправляйте пароли, коды подтверждения и полную ссылку подписки.",
        )

    async def help(self, message: Message) -> None:
        await self.start(message)

    async def relay_user_message(self, message: Message) -> None:
        group_id = self.settings.group_id
        if group_id is None:
            await message.answer(
                "Поддержка ещё настраивается. Пожалуйста, попробуйте немного позже.",
            )
            return
        if message.from_user is None or message.from_user.is_bot:
            return

        user = message.from_user
        throttle_decision = await self.user_throttle.check(user.id)
        if not throttle_decision.allowed:
            notice_decision = await self.notice_throttle.check(user.id)
            if notice_decision.allowed:
                await message.answer(
                    "Слишком много сообщений подряд. "
                    f"Повторите отправку примерно через {max(1, ceil(throttle_decision.retry_after))} сек.",
                )
            return

        global_decision = await self.global_throttle.check(1)
        if not global_decision.allowed:
            notice_decision = await self.notice_throttle.check(user.id)
            if notice_decision.allowed:
                await message.answer(
                    "Поддержка сейчас получает много сообщений. "
                    f"Повторите отправку примерно через {max(1, ceil(global_decision.retry_after))} сек.",
                )
            return

        username = f"@{escape(user.username)}" if user.username else "не указан"
        header = None
        copied_message_id = None
        try:
            header = await message.bot.send_message(
                group_id,
                "📩 <b>Новое сообщение в поддержку</b>\n"
                f"Клиент: {escape(user.full_name)}\n"
                f"Username: {username}\n"
                f"Telegram ID: <code>{user.id}</code>\n\n"
                "Ответьте <b>на следующее сообщение</b>. Клиент увидит ответ "
                "только от имени support-бота.",
            )
            copied = await message.copy_to(
                group_id,
                reply_parameters=ReplyParameters(
                    message_id=header.message_id,
                    allow_sending_without_reply=True,
                ),
            )
            copied_message_id = copied.message_id
            binding = await self._bind_with_retry(
                group_chat_id=group_id,
                group_message_id=copied.message_id,
                user_chat_id=message.chat.id,
                user_message_id=message.message_id,
            )
            if (
                binding.group_chat_id != group_id
                or binding.user_chat_id != message.chat.id
                or binding.user_message_id != message.message_id
            ):
                raise SupportRelayAPIRejected("Support relay API returned a mismatched binding.")
            if binding.group_message_id != copied.message_id:
                # Telegram replayed a source update that was already persisted.
                # Keep the first canonical group copy and remove this duplicate.
                await self._delete_orphaned_messages(
                    message,
                    group_id,
                    header,
                    copied_message_id,
                )
                await message.answer("✅ Это сообщение уже было передано в поддержку.")
                return
        except (TelegramBadRequest, TypeError):
            await self._delete_orphaned_messages(message, group_id, header, copied_message_id)
            await message.answer(
                "Не удалось передать этот тип сообщения. Отправьте текст, фото, "
                "видео, документ или голосовое сообщение.",
            )
            return
        except TelegramRetryAfter as error:
            await self._delete_orphaned_messages(message, group_id, header, copied_message_id)
            await message.answer(
                f"Слишком много обращений. Повторите отправку через {error.retry_after} сек.",
            )
            return
        except (TelegramForbiddenError, SupportRelayAPIRejected):
            logger.exception("Could not persist an incoming support relay message")
            await self._delete_orphaned_messages(message, group_id, header, copied_message_id)
            await message.answer(
                "Не удалось передать сообщение в поддержку. Попробуйте ещё раз через минуту.",
            )
            return
        except SupportRelayAPIError:
            # The API may have committed the binding before its HTTP response
            # was lost. Keep the canonical group copy so a retry can reconcile
            # against the source-message idempotency key instead of hiding the
            # only operator-visible copy forever.
            logger.exception("Incoming support relay binding has an ambiguous outcome")
            await message.answer(
                "Сообщение скопировано в поддержку, но подтверждение маршрута не получено. "
                "Не отправляйте его сразу повторно; если ответа не будет, повторите через минуту.",
            )
            return
        except TelegramAPIError:
            logger.exception("Telegram failed while relaying an incoming support message")
            await self._delete_orphaned_messages(message, group_id, header, copied_message_id)
            await message.answer(
                "Не удалось передать сообщение в поддержку. Попробуйте ещё раз через минуту.",
            )
            return

        await message.answer("✅ Сообщение передано. Ответ придёт в этот чат.")

    async def relay_operator_reply(self, message: Message) -> None:
        group_id = self.settings.group_id
        if group_id is None or message.chat.id != group_id:
            return
        if message.from_user and message.from_user.is_bot and message.sender_chat is None:
            return
        if message.reply_to_message is None:
            return
        if message.content_type not in SAFE_OPERATOR_CONTENT_TYPES:
            await message.reply(
                "Этот тип сообщения не отправлен: он может раскрыть лишние данные. "
                "Используйте текст, фото, видео, документ или голосовое сообщение.",
            )
            return

        replied_message_id = message.reply_to_message.message_id
        try:
            user_chat_id = await self.api.resolve(
                group_chat_id=group_id,
                group_message_id=replied_message_id,
            )
        except SupportRelayRouteNotFound:
            if message.reply_to_message.from_user and message.reply_to_message.from_user.is_bot:
                await message.reply(
                    "Маршрут обращения не найден. Ответьте на скопированное сообщение "
                    "клиента, а не на служебную карточку.",
                )
            return
        except SupportRelayAPIError:
            logger.exception("Could not resolve a support relay route")
            await message.reply(
                "Не удалось определить адресата. Ответ не отправлен; попробуйте позже.",
            )
            return

        try:
            delivery_claim = await self.api.claim_delivery(
                group_chat_id=group_id,
                group_message_id=message.message_id,
            )
        except SupportRelayAPIError:
            logger.exception("Could not claim a support reply delivery")
            await message.reply(
                "Не удалось безопасно начать доставку ответа. Ответ не отправлен; попробуйте позже.",
            )
            return

        if not delivery_claim.claimed:
            if delivery_claim.status == "DELIVERED":
                await self._acknowledge_delivery(message)
            elif delivery_claim.status == "UNKNOWN":
                await message.reply(
                    "Статус прежней доставки не удалось подтвердить. Автоматический повтор заблокирован, чтобы не отправить ответ дважды.",
                )
            return

        lease_token = delivery_claim.lease_token
        if lease_token is None:
            logger.error("Claimed support delivery has no lease token")
            return

        try:
            delivered = await message.copy_to(user_chat_id)
        except TelegramForbiddenError:
            await self._release_delivery_claim(message, group_id, lease_token)
            await message.reply(
                "Ответ не доставлен: пользователь заблокировал бота или удалил чат.",
            )
            return
        except TelegramRetryAfter as error:
            await self._release_delivery_claim(message, group_id, lease_token)
            await message.reply(
                f"Telegram ограничил отправку. Повторите через {error.retry_after} сек.",
            )
            return
        except (TelegramBadRequest, TypeError):
            await self._release_delivery_claim(message, group_id, lease_token)
            await message.reply(
                "Этот ответ не удалось скопировать. Отправьте текст или обычный файл.",
            )
            return
        except TelegramAPIError:
            logger.exception("Telegram failed while delivering a support reply")
            await message.reply(
                "Статус доставки Telegram не подтверждён. Не дублируйте этот ответ; после истечения защиты бот заблокирует автоматический повтор.",
            )
            return

        try:
            await self.api.mark_delivery(
                group_chat_id=group_id,
                group_message_id=message.message_id,
                lease_token=lease_token,
                delivered_message_id=delivered.message_id,
            )
        except SupportRelayAPIError:
            # Telegram already accepted the reply. Do not release the lease or
            # tell the operator to resend: that could expose the user to a
            # duplicate after an uncertain receipt failure.
            logger.exception("Delivered a support reply but could not persist its receipt")
            await message.reply(
                "Ответ доставлен, но подтверждение не сохранилось. Не отправляйте его повторно; проверьте логи API.",
            )
            return

        await self._acknowledge_delivery(message)

    @staticmethod
    async def _acknowledge_delivery(message: Message) -> None:
        try:
            await message.react([ReactionTypeEmoji(emoji="👍")])
        except TelegramAPIError:
            # The reply has already been delivered; a missing acknowledgement
            # must not make an operator resend it and create a duplicate.
            pass

    async def _release_delivery_claim(
        self,
        message: Message,
        group_id: int,
        lease_token: str,
    ) -> None:
        try:
            await self.api.release_delivery(
                group_chat_id=group_id,
                group_message_id=message.message_id,
                lease_token=lease_token,
            )
        except SupportRelayAPIError:
            logger.exception("Could not release a failed support delivery claim")

    async def _bind_with_retry(self, **kwargs: int) -> SupportRelayBindingResult:
        last_error: SupportRelayAPIError | None = None
        for delay in (0.0, 0.2, 0.8):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self.api.bind(**kwargs)
            except SupportRelayAPIRejected:
                raise
            except SupportRelayAPIError as error:
                last_error = error
        if last_error is None:  # pragma: no cover - the retry tuple is never empty
            raise SupportRelayAPIError("Support relay binding failed without an error.")
        raise last_error

    @staticmethod
    async def _delete_orphaned_messages(
        source_message: Message,
        group_id: int,
        header: Message | None,
        copied_message_id: int | None,
    ) -> None:
        for message_id in (
            copied_message_id,
            header.message_id if header is not None else None,
        ):
            if message_id is None:
                continue
            try:
                await source_message.bot.delete_message(group_id, message_id)
            except TelegramAPIError:
                pass
