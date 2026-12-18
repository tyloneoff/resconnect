from __future__ import annotations

from html import escape
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.api_client import RESConnectAPIClient, RESConnectAPIError
from fractal_remnawave_bot.keyboards import (
    Callback,
    back_to_cabinet_menu,
    main_menu as build_main_menu,
    consent_menu,
    renew_menu,
    trial_offer_menu,
)
from fractal_remnawave_bot.render import (
    render_about,
    render_instructions,
    render_renew_notice,
    render_trial_activated,
    render_trial_offer,
    render_welcome,
    render_res_subscription,
    render_res_tariffs,
    render_res_devices,
    render_res_stats,
)

WEB_AUTH_REQUEST_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
SUPPORT_REFERENCE_PATTERN = re.compile(r"^RES-[A-Z2-7]{12}$")


def _onboarding_trial_action_available(trial: dict) -> bool:
    return bool(
        trial.get("can_claim")
        and str(trial.get("source") or "").upper() == "ONBOARDING"
        and str(trial.get("state") or "").upper() in {"AVAILABLE", "PROVISIONING"}
    )


def build_router(settings: Settings, api: RESConnectAPIClient) -> Router:
    router = Router(name="fractal-remnawave")

    def main_menu(
        mini_app_url: str | None = None,
        *,
        trial_available: bool = False,
    ):
        return build_main_menu(
            mini_app_url,
            settings.admin_contact_url,
            trial_available=trial_available,
        )

    async def show_trial_offer_or_welcome(callback: CallbackQuery) -> None:
        try:
            trial = await api.trial_status(callback.from_user.id)
        except RESConnectAPIError:
            trial = {}
        if trial.get("offer_available"):
            await _edit_or_answer(
                callback,
                render_trial_offer(),
                reply_markup=trial_offer_menu(),
                settings=settings,
            )
            return
        await _edit_or_answer(
            callback,
            render_welcome(settings.service_name),
            reply_markup=main_menu(
                settings.mini_app_url,
                trial_available=_onboarding_trial_action_available(trial),
            ),
            settings=settings,
        )

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        trial_available = False
        parts = (message.text or "").split(maxsplit=1)
        start_parameter = parts[1].strip() if len(parts) == 2 else ""
        if start_parameter.startswith("webauth_") and message.from_user:
            request_id = start_parameter.removeprefix("webauth_")
            if not WEB_AUTH_REQUEST_PATTERN.fullmatch(request_id):
                await message.answer("❌ Ссылка входа повреждена. Вернитесь на сайт и попробуйте снова.")
                return
            try:
                # A deep-link /start is still the user's first bot start.  Use
                # the same durable registration path as a plain /start so the
                # one-time trial offer is created without changing the browser
                # approval flow (the endpoint also returns/stores an access
                # token).
                await api.register_bot_start(
                    message.from_user.id,
                    message.from_user.full_name,
                )
            except RESConnectAPIError:
                await message.answer("❌ Не удалось связаться с RES Connect. Попробуйте ещё раз через минуту.")
                return
            await message.answer(
                "🔐 <b>Подтвердите вход в личный кабинет</b>\n\n"
                "Если вы открыли вход на сайте RES Connect — нажмите «Да, войти». "
                "Если нет — отклоните запрос.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[
                        InlineKeyboardButton(
                            text="✅ Да, войти",
                            callback_data=f"webauth_confirm:{request_id}",
                        ),
                        InlineKeyboardButton(
                            text="❌ Нет",
                            callback_data="webauth_deny",
                        ),
                    ]]
                ),
            )
            return
        if api and message.from_user:
            try:
                await api.register_bot_start(
                    message.from_user.id,
                    message.from_user.full_name,
                )
                consent = await api.consents(message.from_user.id)
                if not consent.get("complete"):
                    await message.answer(
                        "<b>Перед использованием «RES Connect»</b>\n\nОзнакомьтесь с пользовательским соглашением и политикой конфиденциальности. Отдельно подтвердите соглашение и согласие на обработку персональных данных. Без этого функции сервиса останутся недоступны.",
                        reply_markup=consent_menu("terms" not in consent.get("missing", []), "personal_data" not in consent.get("missing", [])),
                        parse_mode=settings.bot_parse_mode,
                    )
                    return
                # The live status also sees subscriptions created by the
                # checkout runtime, while the bot-start response is local to
                # this API database.
                trial = await api.trial_status(message.from_user.id)
                if trial.get("offer_available"):
                    await message.answer(
                        render_trial_offer(),
                        reply_markup=trial_offer_menu(),
                        parse_mode=settings.bot_parse_mode,
                    )
                    return
                trial_available = _onboarding_trial_action_available(trial)
            except RESConnectAPIError:
                pass
        await _answer(
            message,
            render_welcome(settings.service_name),
            reply_markup=main_menu(
                settings.mini_app_url,
                trial_available=trial_available,
            ),
            photo=settings.welcome_image_url,
            settings=settings,
        )

    @router.message(Command("link"))
    async def link(message: Message) -> None:
        actor = message.from_user
        if actor is None or not settings.is_admin(actor.id):
            await message.answer("⛔ Команда доступна только администраторам.")
            return
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) != 3:
            await message.answer(
                "Использование: <code>/link TELEGRAM_ID UUID_ИЛИ_SHORT_UUID_ИЛИ_USERNAME</code>",
                parse_mode=settings.bot_parse_mode,
            )
            return
        try:
            target_telegram_id = int(parts[1])
        except ValueError:
            await message.answer("Telegram ID должен быть положительным числом.")
            return
        if target_telegram_id <= 0:
            await message.answer("Telegram ID должен быть положительным числом.")
            return
        try:
            result = await api.link_manual_subscription(actor.id, target_telegram_id, parts[2])
        except RESConnectAPIError:
            await message.answer(
                "❌ Не удалось привязать подписку. Проверьте ID, идентификатор пользователя и включение ручных привязок на сервере."
            )
            return
        username = escape(str(result.get("username") or result.get("remnawave_user_uuid") or "пользователь"))
        await message.answer(
            f"✅ Подписка <code>{username}</code> привязана к Telegram ID <code>{target_telegram_id}</code>. "
            "Тариф, срок, трафик и ноды в Remnawave не изменялись.",
            parse_mode=settings.bot_parse_mode,
        )

    @router.message(Command("case"))
    async def support_case(message: Message) -> None:
        actor = message.from_user
        if actor is None or not settings.is_admin(actor.id):
            await message.answer("⛔ Команда доступна только администраторам.")
            return
        parts = (message.text or "").split(maxsplit=1)
        support_reference = parts[1].strip().upper() if len(parts) == 2 else ""
        if not SUPPORT_REFERENCE_PATTERN.fullmatch(support_reference):
            await message.answer(
                "Использование: <code>/case RES-XXXXXXXXXXXX</code>",
                parse_mode=settings.bot_parse_mode,
            )
            return
        try:
            result = await api.lookup_support_reference(actor.id, support_reference)
        except RESConnectAPIError:
            await message.answer(
                "❌ Обращение не найдено или сервис временно недоступен. Проверьте номер и попробуйте ещё раз."
            )
            return

        user = result.get("user") or {}
        payment_event = result.get("payment_event") or {}
        remnawave = result.get("remnawave") or {}
        remnawave_line = "не найден автоматически"
        if remnawave.get("found"):
            remnawave_line = (
                f"<code>{escape(str(remnawave.get('username') or 'без username'))}</code>\n"
                f"UUID: <code>{escape(str(remnawave.get('uuid') or '—'))}</code>\n"
                f"Статус: <code>{escape(str(remnawave.get('status') or '—'))}</code>\n"
                f"Истекает: <code>{escape(str(remnawave.get('expires_at') or '—'))}</code>\n"
                f"Лимит устройств: <code>{escape(str(remnawave.get('device_limit') if remnawave.get('device_limit') is not None else '—'))}</code>"
            )
        await message.answer(
            f"🔎 <b>{escape(str(result.get('support_reference') or support_reference))}</b>\n\n"
            f"Telegram ID: <code>{escape(str(user.get('telegram_id') or '—'))}</code>\n"
            f"Пользователь: {escape(str(user.get('display_name') or '—'))}\n"
            f"Локальный статус: <code>{escape(str(user.get('status') or '—'))}</code> / "
            f"<code>{escape(str(user.get('segment') or '—'))}</code>\n"
            f"Событие: <code>{escape(str(payment_event.get('type') or '—'))}</code>\n\n"
            f"<b>Remnawave</b>\n{remnawave_line}",
            parse_mode=settings.bot_parse_mode,
        )

    @router.callback_query(F.data.in_({Callback.ACCEPT_TERMS, Callback.ACCEPT_PERSONAL_DATA}))
    async def accept_legal(callback: CallbackQuery) -> None:
        if not api:
            await callback.answer("Backend временно недоступен", show_alert=True)
            return
        try:
            consent = await api.consents(callback.from_user.id)
            kind = "terms" if callback.data == Callback.ACCEPT_TERMS else "personal_data"
            consent = await api.accept_consent(callback.from_user.id, kind, consent["required"][kind])
            if kind == "terms" and "privacy" in consent.get("missing", []):
                consent = await api.accept_consent(callback.from_user.id, "privacy", consent["required"]["privacy"])
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        if consent.get("complete"):
            await show_trial_offer_or_welcome(callback)
            return
        await _edit_or_answer(callback, "Осталось подтвердить второй обязательный пункт.", reply_markup=consent_menu("terms" not in consent.get("missing", []), "personal_data" not in consent.get("missing", [])), settings=settings)

    @router.callback_query(F.data == Callback.TRIAL_CLAIM)
    async def claim_trial(callback: CallbackQuery) -> None:
        try:
            trial = await api.claim_trial(callback.from_user.id)
        except RESConnectAPIError as error:
            if error.status_code == 409:
                await _edit_or_answer(
                    callback,
                    "<b>Пробный период недоступен</b>\n\n"
                    "Этот Telegram-аккаунт уже использовал пробный доступ или имеет другую подписку.",
                    reply_markup=main_menu(settings.mini_app_url),
                    settings=settings,
                )
                return
            await callback.answer(
                "Не удалось активировать пробный период. Попробуйте ещё раз чуть позже.",
                show_alert=True,
            )
            return
        if not trial.get("expires_at"):
            await callback.answer(
                "Пробный период сейчас недоступен.",
                show_alert=True,
            )
            return
        await _edit_or_answer(
            callback,
            render_trial_activated(trial),
            reply_markup=main_menu(settings.mini_app_url),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.TRIAL_LATER)
    async def dismiss_trial(callback: CallbackQuery) -> None:
        try:
            trial = await api.dismiss_trial(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(
            callback,
            render_welcome(settings.service_name),
            reply_markup=main_menu(
                settings.mini_app_url,
                trial_available=_onboarding_trial_action_available(trial),
            ),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.HOME)
    async def home(callback: CallbackQuery) -> None:
        try:
            trial = await api.trial_status(callback.from_user.id)
        except RESConnectAPIError:
            trial = {}
        await _edit_or_answer(
            callback,
            render_welcome(settings.service_name),
            reply_markup=main_menu(
                settings.mini_app_url,
                trial_available=_onboarding_trial_action_available(trial),
            ),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.SUBSCRIPTION)
    async def res_subscription(callback: CallbackQuery) -> None:
        if not api:
            await callback.answer("Backend пока не подключён", show_alert=True)
            return
        try:
            data = await api.subscription(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(callback, render_res_subscription(data), reply_markup=main_menu(settings.mini_app_url), settings=settings)

    @router.callback_query(F.data == Callback.TARIFFS)
    async def res_tariffs(callback: CallbackQuery) -> None:
        if not api:
            await callback.answer("Backend пока не подключён", show_alert=True)
            return
        try:
            data = await api.tariffs(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(callback, render_res_tariffs(data), reply_markup=main_menu(settings.mini_app_url), settings=settings)

    @router.callback_query(F.data == Callback.DEVICES)
    async def res_devices(callback: CallbackQuery) -> None:
        if not api:
            await callback.answer("Backend пока не подключён", show_alert=True)
            return
        try:
            data = await api.devices(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(callback, render_res_devices(data), reply_markup=main_menu(settings.mini_app_url), settings=settings)

    @router.callback_query(F.data == Callback.STATS)
    async def res_stats(callback: CallbackQuery) -> None:
        if not api:
            await callback.answer("Backend пока не подключён", show_alert=True)
            return
        try:
            data = await api.subscription(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(callback, render_res_stats(data), reply_markup=main_menu(settings.mini_app_url), settings=settings)

    @router.callback_query(F.data.in_({Callback.CABINET, Callback.REFRESH}))
    async def cabinet(callback: CallbackQuery) -> None:
        try:
            data = await api.subscription(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(
            callback,
            render_res_subscription(data),
            reply_markup=main_menu(settings.mini_app_url),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.CONNECT)
    async def connect(callback: CallbackQuery) -> None:
        try:
            data = await api.subscription(callback.from_user.id)
        except RESConnectAPIError:
            await callback.answer("RES Connect временно недоступен", show_alert=True)
            return
        await _edit_or_answer(
            callback,
            render_res_subscription(data),
            reply_markup=main_menu(settings.mini_app_url),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.INSTRUCTIONS)
    async def instructions(callback: CallbackQuery) -> None:
        await _edit_or_answer(
            callback,
            render_instructions(),
            reply_markup=back_to_cabinet_menu(),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.ABOUT)
    async def about(callback: CallbackQuery) -> None:
        await _edit_or_answer(
            callback,
            render_about(settings.service_name),
            reply_markup=back_to_cabinet_menu(),
            settings=settings,
        )

    @router.callback_query(F.data == Callback.RENEW)
    async def renew(callback: CallbackQuery) -> None:
        await _edit_or_answer(
            callback,
            render_renew_notice(settings.admin_contact_url),
            reply_markup=renew_menu(settings.admin_contact_url, settings.mini_app_url),
            settings=settings,
        )

    @router.callback_query(F.data.startswith("webauth_confirm:"))
    async def confirm_browser_login(callback: CallbackQuery) -> None:
        request_id = (callback.data or "").split(":", 1)[-1]
        if not WEB_AUTH_REQUEST_PATTERN.fullmatch(request_id):
            await callback.answer("Ссылка входа повреждена.", show_alert=True)
            return
        try:
            await api.approve_browser_login(
                request_id,
                callback.from_user.id,
                callback.from_user.full_name,
            )
        except RESConnectAPIError:
            await callback.answer("Ссылка истекла. Вернитесь на сайт и попробуйте снова.", show_alert=True)
            return
        await callback.answer("Вход подтверждён")
        if callback.message:
            await callback.message.edit_text(
                "✅ <b>Вход подтверждён</b>\n\nВернитесь в браузер — кабинет откроется автоматически."
            )

    @router.callback_query(F.data == "webauth_deny")
    async def deny_browser_login(callback: CallbackQuery) -> None:
        await callback.answer("Вход отменён")
        if callback.message:
            await callback.message.edit_text("❌ Вход в личный кабинет отменён.")

    return router


async def _answer(
    message: Message,
    text: str,
    *,
    reply_markup,
    settings: Settings,
    photo: str | None = None,
) -> None:
    if photo:
        await message.answer_photo(
            photo=photo,
            caption=text,
            reply_markup=reply_markup,
            parse_mode=settings.bot_parse_mode,
        )
        return
    await message.answer(text, reply_markup=reply_markup, parse_mode=settings.bot_parse_mode)


async def _edit_or_answer(
    callback: CallbackQuery,
    text: str,
    *,
    reply_markup,
    settings: Settings,
) -> None:
    if callback.message is None:
        await callback.answer("Сообщение недоступно, нажми /start.", show_alert=True)
        return

    try:
        if callback.message.photo:
            await callback.message.edit_caption(
                caption=text,
                reply_markup=reply_markup,
                parse_mode=settings.bot_parse_mode,
            )
        else:
            await callback.message.edit_text(
                text,
                reply_markup=reply_markup,
                parse_mode=settings.bot_parse_mode,
            )
    except TelegramBadRequest:
        await callback.message.answer(
            text,
            reply_markup=reply_markup,
            parse_mode=settings.bot_parse_mode,
        )
    await callback.answer()
