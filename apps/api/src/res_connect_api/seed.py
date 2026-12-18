from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ClientApp, Tariff, VerificationStatus


TARIFFS = [
    ("start", "3 дня", "Короткий период, чтобы познакомиться с сервисом", 3, 59, 2, 49),
    ("plus", "1 месяц", "Основной тариф для регулярного использования", 30, 239, 2, 49),
    ("family", "3 месяца", "Выгодный вариант без частого продления", 90, 679, 2, 49),
]

CLIENTS = [
    ("happ", "Happ", ["ios", "android", "windows", "macos"], True),
    ("v2raytun", "v2RayTun", ["ios", "android"], True),
    ("clash-mi", "Clash Mi", ["ios"], True),
    ("karing", "Karing", ["ios", "android", "windows", "macos"], True),
    ("shadowrocket", "Shadowrocket", ["ios"], False),
    ("flclashx", "FlClashX", ["android", "windows", "macos"], True),
    ("koala-clash", "Koala Clash", ["windows", "macos"], True),
    ("prizrak-box", "Prizrak-Box", ["windows", "macos"], True),
]


def seed_defaults(session: Session) -> None:
    for code, name, description, duration, price, devices, extra_device_price in TARIFFS:
        tariff = session.scalar(select(Tariff).where(Tariff.code == code))
        if tariff is None:
            tariff = Tariff(code=code, currency="RUB")
            session.add(tariff)
        tariff.name = name
        tariff.description = description
        tariff.duration_days = duration
        tariff.price = price
        tariff.device_limit = devices
        tariff.extra_device_price = extra_device_price
        tariff.is_active = True
    if session.scalar(select(ClientApp.id).limit(1)) is None:
        for code, name, platforms, enabled_default in CLIENTS:
            session.add(ClientApp(
                code=code,
                name=name,
                platforms=platforms,
                hwid_supported=True,
                hwid_enabled_by_default=enabled_default,
                verification_status=VerificationStatus.VERIFIED.value,
                minimum_version=None,
                installation_url=None,
                is_enabled=True,
            ))
    session.commit()
