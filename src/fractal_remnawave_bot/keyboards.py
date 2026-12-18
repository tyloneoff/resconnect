from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from fractal_remnawave_bot.domain import SubscriptionProfile


PRIVACY_POLICY_URL = "https://vpn.example.com/legal/privacy"
SUPPORT_URL = "https://t.me/example_support_bot"
USER_AGREEMENT_URL = "https://vpn.example.com/legal/terms"
DEFAULT_PUBLIC_SITE_URL = "https://vpn.example.com"


class Callback:
    HOME = "home"
    CABINET = "cabinet"
    CONNECT = "connect"
    REFRESH = "refresh"
    RENEW = "renew"
    INSTRUCTIONS = "instructions"
    ABOUT = "about"
    SUBSCRIPTION = "res_subscription"
    TARIFFS = "res_tariffs"
    DEVICES = "res_devices"
    STATS = "res_stats"
    ACCEPT_TERMS = "legal_terms"
    ACCEPT_PERSONAL_DATA = "legal_personal_data"
    TRIAL_CLAIM = "trial_claim"
    TRIAL_LATER = "trial_later"


def public_site_url(mini_app_url: str | None, path: str) -> str:
    """Build a root-relative RES Connect URL from an optional Mini App route."""
    candidate = urlsplit((mini_app_url or DEFAULT_PUBLIC_SITE_URL).strip())
    if (
        candidate.scheme != "https"
        or not candidate.netloc
        or candidate.username is not None
        or candidate.password is not None
    ):
        candidate = urlsplit(DEFAULT_PUBLIC_SITE_URL)
    origin = urlunsplit((candidate.scheme, candidate.netloc, "", "", "")).rstrip("/")
    return f"{origin}/{path.lstrip('/')}"


def main_menu(
    mini_app_url: str | None = None,
    support_url: str | None = None,
    *,
    trial_available: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if mini_app_url:
        builder.add(InlineKeyboardButton(text="🚀 Открыть «RES Connect»", web_app=WebAppInfo(url=mini_app_url), style="success"))
    if trial_available:
        builder.add(InlineKeyboardButton(
            text="🎁 Активировать пробный день",
            callback_data=Callback.TRIAL_CLAIM,
            style="success",
        ))
    builder.add(InlineKeyboardButton(text="💳 Моя подписка", callback_data=Callback.SUBSCRIPTION, style="primary"))
    builder.button(text="💰 Тарифы и цены", callback_data=Callback.TARIFFS)
    if mini_app_url:
        builder.add(InlineKeyboardButton(
            text="⚡ Купить или продлить",
            web_app=WebAppInfo(
                url=public_site_url(mini_app_url, "/buy/res-connect")
            ),
            style="success",
        ))
    builder.button(text="📊 Статистика", callback_data=Callback.STATS)
    builder.button(text="📱 Устройства", callback_data=Callback.DEVICES)
    builder.add(InlineKeyboardButton(text="🆘 Помощь новым пользователям", url=public_site_url(mini_app_url, "/help")))
    builder.add(InlineKeyboardButton(text="💬 Поддержка", url=support_url or SUPPORT_URL))
    builder.add(InlineKeyboardButton(text="📄 Пользовательское соглашение", url=USER_AGREEMENT_URL))
    builder.add(InlineKeyboardButton(text="🔐 Политика конфиденциальности", url=PRIVACY_POLICY_URL))
    builder.adjust(1, 2, 2, 2, 2)
    return builder.as_markup()


def consent_menu(terms_accepted: bool = False, personal_data_accepted: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📄 Пользовательское соглашение", url=USER_AGREEMENT_URL)
    builder.button(text="🔐 Политика конфиденциальности", url=PRIVACY_POLICY_URL)
    builder.button(text=("✅ Соглашение принято" if terms_accepted else "Принять соглашение"), callback_data=Callback.ACCEPT_TERMS)
    builder.button(text=("✅ Согласие дано" if personal_data_accepted else "Согласие на обработку данных"), callback_data=Callback.ACCEPT_PERSONAL_DATA)
    builder.adjust(1)
    return builder.as_markup()


def trial_offer_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(InlineKeyboardButton(
        text="🎁 Получить 1 день бесплатно",
        callback_data=Callback.TRIAL_CLAIM,
        style="success",
    ))
    builder.button(
        text="Не сейчас",
        callback_data=Callback.TRIAL_LATER,
    )
    builder.adjust(1)
    return builder.as_markup()


def cabinet_menu(profile: SubscriptionProfile, admin_contact_url: str | None, mini_app_url: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if mini_app_url:
        builder.add(InlineKeyboardButton(text="🌐 Открыть сайт", web_app=WebAppInfo(url=mini_app_url)))
    builder.button(text="📲 Подключить устройство", callback_data=Callback.CONNECT)
    builder.button(text="🔄 Обновить", callback_data=Callback.REFRESH)
    builder.button(text="📘 Инструкции", callback_data=Callback.INSTRUCTIONS)
    builder.button(text="💬 О сервисе", callback_data=Callback.ABOUT)
    builder.button(text="🔁 Продлить подписку", callback_data=Callback.RENEW)
    if profile.subscription_url:
        builder.add(InlineKeyboardButton(text="🔗 Открыть подписку", url=profile.subscription_url))
    builder.add(InlineKeyboardButton(text="💬 Поддержка", url=admin_contact_url or SUPPORT_URL))
    builder.button(text="🏠 В главное меню", callback_data=Callback.HOME)
    builder.adjust(1)
    return builder.as_markup()


def back_to_cabinet_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👤 Личный кабинет", callback_data=Callback.CABINET)
    builder.button(text="🏠 В главное меню", callback_data=Callback.HOME)
    builder.adjust(1)
    return builder.as_markup()


def not_linked_menu(admin_contact_url: str | None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(InlineKeyboardButton(text="💬 Поддержка", url=admin_contact_url or SUPPORT_URL))
    builder.button(text="📘 Инструкции", callback_data=Callback.INSTRUCTIONS)
    builder.button(text="💬 О сервисе", callback_data=Callback.ABOUT)
    builder.button(text="🏠 В главное меню", callback_data=Callback.HOME)
    builder.adjust(1)
    return builder.as_markup()


def renew_menu(admin_contact_url: str | None, mini_app_url: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if mini_app_url:
        checkout_url = public_site_url(mini_app_url, "/buy/res-connect")
        builder.add(InlineKeyboardButton(text="⚡ Купить или продлить", web_app=WebAppInfo(url=checkout_url), style="success"))
    builder.add(InlineKeyboardButton(text="💬 Написать в поддержку", url=admin_contact_url or SUPPORT_URL))
    builder.button(text="👤 Личный кабинет", callback_data=Callback.CABINET)
    builder.button(text="🏠 В главное меню", callback_data=Callback.HOME)
    builder.adjust(1)
    return builder.as_markup()


def notification_menu(
    event_type: str,
    mini_app_url: str | None,
    support_url: str | None,
) -> InlineKeyboardMarkup | None:
    if not mini_app_url:
        return None
    builder = InlineKeyboardBuilder()
    if event_type in {"subscription.expiring", "subscription.expired"}:
        builder.add(InlineKeyboardButton(
            text="⚡ Продлить подписку",
            web_app=WebAppInfo(url=public_site_url(mini_app_url, "/buy/res-connect")),
            style="success",
        ))
    elif event_type in {
        "payment.confirmed",
        "payment.device_addon.confirmed",
        "subscription.activated",
        "trial.activated",
    }:
        builder.add(InlineKeyboardButton(
            text="🔐 Посмотреть подписку",
            web_app=WebAppInfo(url=public_site_url(mini_app_url, "/cabinet")),
            style="primary",
        ))
    else:
        return None
    builder.add(InlineKeyboardButton(text="💬 Поддержка", url=support_url or SUPPORT_URL))
    builder.adjust(1)
    return builder.as_markup()
