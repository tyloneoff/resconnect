from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    DISABLED = "disabled"
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class TelegramActor:
    id: int
    full_name: str
    username: str | None = None


@dataclass(frozen=True)
class SubscriptionProfile:
    telegram_id: int
    name: str
    username: str | None
    short_uuid: str
    subscription_url: str
    status: SubscriptionStatus
    plan_name: str
    used_bytes: int
    traffic_limit_bytes: int | None
    connected_devices: int
    device_limit: int | None
    expires_at: datetime | None
    balance_rub: int = 0
    uuid: str | None = None

    @property
    def has_unlimited_traffic(self) -> bool:
        return self.traffic_limit_bytes in (None, 0)
