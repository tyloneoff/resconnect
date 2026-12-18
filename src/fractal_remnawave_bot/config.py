from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class ConfigError(RuntimeError):
    """Raised when required runtime configuration is missing."""


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        os.environ.setdefault(key, value)


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _empty_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _int_set(value: str | None) -> frozenset[int]:
    if not value:
        return frozenset()

    ids: set[int] = set()
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            ids.add(int(item))
        except ValueError as error:
            raise ConfigError(f"Invalid Telegram admin ID: {item}") from error
    return frozenset(ids)


@dataclass(frozen=True)
class Settings:
    bot_token: str
    service_name: str = "Fractal VPN"
    bot_parse_mode: str = "HTML"
    mock_mode: bool = True
    remnawave_base_url: str | None = None
    remnawave_token: str | None = None
    caddy_token: str | None = None
    subscription_public_base_url: str | None = None
    admin_contact_url: str | None = None
    admin_telegram_ids: frozenset[int] = frozenset()
    welcome_image_url: str | None = None
    cabinet_image_url: str | None = None
    remnawave_ssl_ignore: bool = False
    res_connect_api_url: str = "http://127.0.0.1:8000"
    res_connect_api_timeout: float = 8.0
    backend_bot_secret: str = "local-bot-service-secret"
    mini_app_url: str | None = None
    notification_poll_seconds: float = 5.0
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    smtp_use_tls: bool = True
    resend_api_key: str | None = None

    @classmethod
    def from_env(
        cls,
        env_file: str | Path = ".env",
        *,
        require_bot_token: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> "Settings":
        if env is None:
            _load_dotenv(Path(env_file))
            env = os.environ

        settings = cls(
            bot_token=env.get("BOT_TOKEN", "").strip(),
            service_name=env.get("SERVICE_NAME", "Fractal VPN").strip() or "Fractal VPN",
            bot_parse_mode=env.get("BOT_PARSE_MODE", "HTML").strip() or "HTML",
            mock_mode=_bool(env.get("BOT_MOCK_MODE"), default=True),
            remnawave_base_url=_empty_to_none(env.get("REMNAWAVE_BASE_URL")),
            remnawave_token=_empty_to_none(env.get("REMNAWAVE_TOKEN")),
            caddy_token=_empty_to_none(env.get("CADDY_TOKEN_AUTH")),
            subscription_public_base_url=_empty_to_none(env.get("SUBSCRIPTION_PUBLIC_BASE_URL")),
            admin_contact_url=_empty_to_none(env.get("ADMIN_CONTACT_URL")),
            admin_telegram_ids=_int_set(env.get("ADMIN_TELEGRAM_IDS")),
            welcome_image_url=_empty_to_none(env.get("WELCOME_IMAGE_URL")),
            cabinet_image_url=_empty_to_none(env.get("CABINET_IMAGE_URL")),
            remnawave_ssl_ignore=_bool(env.get("REMNAWAVE_SSL_IGNORE"), default=False),
            res_connect_api_url=env.get("RES_CONNECT_API_URL", "http://127.0.0.1:8000").rstrip("/"),
            res_connect_api_timeout=float(env.get("RES_CONNECT_API_TIMEOUT", "8")),
            backend_bot_secret=env.get("BOT_SERVICE_SECRET", "local-bot-service-secret"),
            mini_app_url=_empty_to_none(env.get("MINI_APP_URL")),
            notification_poll_seconds=float(env.get("NOTIFICATION_POLL_SECONDS", "5")),
            smtp_host=_empty_to_none(env.get("SMTP_HOST")),
            smtp_port=int(env.get("SMTP_PORT", "587")),
            smtp_username=_empty_to_none(env.get("SMTP_USERNAME")),
            smtp_password=_empty_to_none(env.get("SMTP_PASSWORD")),
            smtp_from_email=_empty_to_none(env.get("SMTP_FROM_EMAIL")),
            smtp_use_tls=_bool(env.get("SMTP_USE_TLS"), default=True),
            resend_api_key=(
                _empty_to_none(env.get("RESEND_API_KEY"))
                or (
                    _empty_to_none(env.get("SMTP_PASSWORD"))
                    if env.get("SMTP_HOST", "").strip().lower() == "smtp.resend.com"
                    else None
                )
            ),
        )
        settings.validate(require_bot_token=require_bot_token)
        return settings

    def validate(self, *, require_bot_token: bool = True) -> None:
        if require_bot_token and not self.bot_token:
            raise ConfigError("BOT_TOKEN is required.")
        if self.mini_app_url and not self.mini_app_url.startswith("https://"):
            raise ConfigError("MINI_APP_URL must use HTTPS for Telegram Mini Apps.")

    @property
    def subscription_base_url(self) -> str | None:
        return self.subscription_public_base_url or self.remnawave_base_url

    def is_admin(self, telegram_id: int) -> bool:
        return telegram_id in self.admin_telegram_ids
