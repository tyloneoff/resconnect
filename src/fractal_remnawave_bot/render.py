from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from zoneinfo import ZoneInfo

from fractal_remnawave_bot.domain import SubscriptionProfile, SubscriptionStatus

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


def format_bytes(value: int | None) -> str:
    if value is None:
        return "безлимит"
    if value < 0:
        value = 0

    units = ["Б", "КБ", "МБ", "ГБ", "ТБ"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "Б":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}".replace(".0", "")
        size /= 1024
    return f"{int(value)} Б"


def format_datetime_msk(value: datetime | None) -> str:
    if value is None:
        return "не ограничен"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(MOSCOW_TZ).strftime("%d.%m.%Y, %H:%M (МСК)")


def _status_label(status: SubscriptionStatus) -> str:
    labels = {
        SubscriptionStatus.ACTIVE: "активна",
        SubscriptionStatus.EXPIRED: "истекла",
        SubscriptionStatus.DISABLED: "отключена",
        SubscriptionStatus.NOT_FOUND: "не найдена",
    }
    return labels[status]


def render_welcome(service_name: str) -> str:
    name = escape(service_name)
    return (
        f"<b>{name}</b>\n"
        "🚀 Управление подпиской и устройствами доступно прямо в боте.\n\n"
        "Тарифы и оплата также доступны на сайте RES Connect."
    )


def render_trial_offer() -> str:
    return (
        "<b>🎁 Попробуйте RES Connect бесплатно</b>\n\n"
        "Активируйте пробную подписку на <b>1 день</b>, чтобы проверить "
        "подключение на своих устройствах. Отсчёт 24 часов начнётся только "
        "после активации.\n\n"
        "Пробный период доступен один раз для вашего Telegram-аккаунта."
    )


def render_trial_activated(data: dict) -> str:
    expires_at = _parse_api_datetime(data.get("expires_at"))
    expiry_text = (
        format_datetime_msk(expires_at)
        if expires_at is not None
        else "срок уточняется"
    )
    return (
        "<b>✅ Пробный период активирован</b>\n\n"
        "Доступ RES Connect уже готов.\n"
        f"Действует до: <b>{expiry_text}</b>.\n\n"
        "Откройте личный кабинет, чтобы посмотреть подписку и подключить устройство."
    )


def render_cabinet(profile: SubscriptionProfile) -> str:
    traffic_limit = format_bytes(profile.traffic_limit_bytes)
    used = format_bytes(profile.used_bytes)
    device_limit = profile.device_limit if profile.device_limit is not None else "без лимита"
    username = f"@{profile.username}" if profile.username else "не указан"

    return (
        "<b>👤 Профиль</b>\n"
        f"Имя: <b>{escape(profile.name)}</b>\n"
        f"Telegram ID: <code>{profile.telegram_id}</code>\n"
        f"Username: {escape(username)}\n"
        f"Баланс: <b>{profile.balance_rub} ₽</b>\n\n"
        "<b>🔑 Ваша подписка</b>\n"
        f"<code>{escape(profile.subscription_url)}</code>\n\n"
        "<b>📦 Информация о тарифе</b>\n"
        f"Тариф: <b>{escape(profile.plan_name)}</b>\n"
        f"Статус: <b>{_status_label(profile.status)}</b>\n"
        f"Трафик: <b>{used} / {traffic_limit}</b>\n"
        f"Привязанных устройств: <b>{profile.connected_devices} / {device_limit}</b>\n\n"
        f"<b>🗓 Срок действия</b>: {format_datetime_msk(profile.expires_at)}\n\n"
        "Продление сейчас выполняется вручную через администратора или в панели."
    )


def render_connect(profile: SubscriptionProfile) -> str:
    return (
        "<b>📲 Подключение устройства</b>\n\n"
        "1. Установи клиент под свою платформу.\n"
        "2. Импортируй ссылку подписки.\n"
        "3. Обнови список серверов и подключись.\n\n"
        "Твоя ссылка:\n"
        f"<code>{escape(profile.subscription_url)}</code>"
    )


def render_instructions() -> str:
    return (
        "<b>📘 Инструкции</b>\n\n"
        "Android: v2rayNG, Hiddify или Nekobox.\n"
        "iOS/macOS: Streisand, FoXray или Hiddify.\n"
        "Windows: Hiddify, Nekoray или v2rayN.\n\n"
        "В клиенте выбери импорт из URL и вставь ссылку подписки из личного кабинета."
    )


def render_about(service_name: str) -> str:
    return (
        f"<b>{escape(service_name)}</b>\n\n"
        "Сервис защищённого сетевого подключения для личных устройств.\n"
        "Бот показывает состояние подписки, тарифы и помогает быстро найти инструкции или поддержку."
    )


def render_not_linked(telegram_id: int) -> str:
    return (
        "<b>Аккаунт пока не привязан</b>\n\n"
        "Для личного кабинета нужен существующий пользователь Remnawave, "
        "связанный с вашим Telegram ID.\n\n"
        "Отправьте администратору этот ID:\n"
        f"<code>{telegram_id}</code>"
    )


def render_renew_notice(admin_contact_url: str | None) -> str:
    text = (
        "<b>🔄 Продление подписки</b>\n\n"
        "Выберите срок и оплатите подписку на сайте RES Connect. "
        "После подтверждения платежа срок обновится автоматически."
    )
    if admin_contact_url:
        text += "\n\nЕсли платёж уже списан, но срок не изменился, напишите в поддержку."
    return text


def render_res_subscription(data: dict) -> str:
    tariff = data.get("tariff") or {}
    expires = _parse_api_datetime(data.get("expires_at"))
    days_left = _days_left(expires)
    status = {
        "ACTIVE": "🟢 Активна",
        "TRIAL": "🟣 Пробный период",
        "EXPIRED": "🔴 Истекла",
        "SUSPENDED": "🟠 Приостановлена",
        "CANCELED": "⚪ Отменена",
    }.get(str(data.get("status", "")).upper(), "⚪ Не активна")
    expiry_text = format_datetime_msk(expires) if expires else "не задан"
    remaining = (
        f"\nОсталось: <b>{days_left} {_day_word(days_left)}</b>"
        if days_left is not None
        else ""
    )
    return (
        "<b>🔐 Моя подписка RES Connect</b>\n\n"
        f"Статус: <b>{status}</b>\n"
        f"Тариф: <b>{escape(str(tariff.get('name', 'Не выбран')))}</b>\n"
        f"Действует до: <b>{expiry_text}</b>{remaining}\n\n"
        f"Устройства: <b>{data.get('devices_count', 0)} из {data.get('device_limit', 0)}</b>\n"
        f"Трафик: <b>{format_bytes(data.get('used_traffic_bytes', 0))}</b>\n\n"
        "Используйте кнопки ниже, чтобы открыть кабинет, продлить доступ или посмотреть статистику."
    )


def _parse_api_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _days_left(value: datetime | None) -> int | None:
    if value is None:
        return None
    seconds = (value.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    return max(0, int((seconds + 86399) // 86400))


def _day_word(value: int) -> str:
    if value % 10 == 1 and value % 100 != 11:
        return "день"
    if value % 10 in {2, 3, 4} and value % 100 not in {12, 13, 14}:
        return "дня"
    return "дней"


def render_res_tariffs(items: list[dict]) -> str:
    lines = ["<b>Тарифы RES Connect</b>", "", "В каждый тариф включено 2 устройства.", ""]
    for item in items:
        lines.append(f"<b>{escape(item['name'])}</b> — {item['price']:.0f} ₽")
        lines.append(f"{escape(item['description'])} · {item['device_limit']} устройства")
        lines.append("")
    extra_device_price = items[0].get("extra_device_price", 49) if items else 49
    lines.append(f"Дополнительное устройство — <b>{float(extra_device_price):.0f} ₽</b>.")
    return "\n".join(lines)


def render_res_devices(items: list[dict]) -> str:
    if not items:
        return "<b>Мои устройства</b>\n\nПодключённых устройств пока нет."
    lines = ["<b>Мои устройства</b>", ""]
    for item in items:
        lines.append(f"<b>{escape(item['display_name'])}</b>")
        lines.append(f"{escape(str(item.get('app_name') or 'Приложение'))} · {escape(item['device_os'])}")
        lines.append("")
    return "\n".join(lines)


def render_res_stats(data: dict) -> str:
    return (
        "<b>Статистика</b>\n\n"
        f"Использовано трафика: <b>{format_bytes(data.get('used_traffic_bytes', 0))}</b>\n"
        f"Подключено устройств: <b>{data.get('devices_count', 0)}</b>\n"
        f"Лимит устройств: <b>{data.get('device_limit', 0)}</b>\n"
        f"Последняя активность: {escape(str(data.get('last_activity', 'нет данных')))}"
    )
