from __future__ import annotations

import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from fractal_remnawave_bot.config import ConfigError, _load_dotenv


def _optional_int(value: str | None, *, name: str) -> int | None:
    if value is None or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError as error:
        raise ConfigError(f"{name} must be an integer.") from error


def _float_value(value: str | None, *, name: str, default: float) -> float:
    try:
        return float(value) if value is not None and value.strip() else default
    except ValueError as error:
        raise ConfigError(f"{name} must be a number.") from error


def _int_value(value: str | None, *, name: str, default: int) -> int:
    try:
        return int(value) if value is not None and value.strip() else default
    except ValueError as error:
        raise ConfigError(f"{name} must be an integer.") from error


@dataclass(frozen=True)
class SupportBotSettings:
    bot_token: str
    group_id: int | None
    expected_username: str = "example_support_bot"
    api_url: str = "http://127.0.0.1:8000"
    api_timeout: float = 8.0
    bot_service_secret: str = "local-bot-service-secret"
    relay_retention_days: int = 90
    parse_mode: str = "HTML"

    @classmethod
    def from_env(
        cls,
        env_file: str | Path = ".env",
        *,
        require_bot_token: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> "SupportBotSettings":
        if env is None:
            _load_dotenv(Path(env_file))
            env = os.environ

        expected_username = env.get(
            "SUPPORT_BOT_USERNAME",
            "example_support_bot",
        ).strip().lstrip("@")
        settings = cls(
            bot_token=env.get("SUPPORT_BOT_TOKEN", "").strip(),
            group_id=_optional_int(env.get("SUPPORT_GROUP_ID"), name="SUPPORT_GROUP_ID"),
            expected_username=expected_username,
            api_url=env.get("RES_CONNECT_API_URL", "http://127.0.0.1:8000").strip().rstrip("/"),
            api_timeout=_float_value(
                env.get("RES_CONNECT_API_TIMEOUT"),
                name="RES_CONNECT_API_TIMEOUT",
                default=8.0,
            ),
            bot_service_secret=env.get(
                "BOT_SERVICE_SECRET",
                "local-bot-service-secret",
            ).strip(),
            relay_retention_days=_int_value(
                env.get("SUPPORT_RELAY_RETENTION_DAYS"),
                name="SUPPORT_RELAY_RETENTION_DAYS",
                default=90,
            ),
            parse_mode=env.get("SUPPORT_BOT_PARSE_MODE", "HTML").strip() or "HTML",
        )
        settings.validate(require_bot_token=require_bot_token)
        return settings

    def validate(self, *, require_bot_token: bool = True) -> None:
        if require_bot_token and not self.bot_token:
            raise ConfigError("SUPPORT_BOT_TOKEN is required.")
        if not self.expected_username or not self.expected_username.lower().endswith("bot"):
            raise ConfigError("SUPPORT_BOT_USERNAME must be a Telegram bot username.")
        if self.group_id is not None and self.group_id >= 0:
            raise ConfigError("SUPPORT_GROUP_ID must be a negative Telegram group ID.")
        parsed_api_url = urlsplit(self.api_url)
        if parsed_api_url.scheme not in {"http", "https"} or not parsed_api_url.netloc:
            raise ConfigError("RES_CONNECT_API_URL must be an absolute HTTP(S) URL.")
        if not isfinite(self.api_timeout) or self.api_timeout <= 0:
            raise ConfigError("RES_CONNECT_API_TIMEOUT must be positive and finite.")
        if not self.bot_service_secret:
            raise ConfigError("BOT_SERVICE_SECRET is required for the support relay.")
        if not 1 <= self.relay_retention_days <= 365:
            raise ConfigError("SUPPORT_RELAY_RETENTION_DAYS must be between 1 and 365.")
