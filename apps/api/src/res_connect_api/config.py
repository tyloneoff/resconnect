from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "RES Connect API"
    app_env: Literal["development", "production", "test"] = "development"
    demo_mode: bool = True
    database_url: str = "sqlite:///./res_connect.db"
    admin_secret: str = "local-admin-only"
    session_secret: str = "local-session-secret-change-me"
    checkout_auth_secret: str = "local-checkout-auth-secret-change-me"
    bot_token: str | None = None
    bot_service_secret: str = "local-bot-service-secret"
    payment_event_secret: str = "local-payment-event-secret"
    trials_enabled: bool = False
    trial_fulfillment_secret: str = "local-trial-fulfillment-secret"
    trial_fulfillment_url: str = (
        "http://res-connect-trial-api:8080/internal/res-connect/trials/fulfill"
    )
    trial_duration_hours: int = 24
    trial_default_device_limit: int = 2
    trial_fulfillment_timeout_seconds: float = 20.0
    promo_code_secret: str = "local-promo-code-secret-change-me"
    promo_redeem_max_attempts_per_15m: int = 10
    telegram_auth_max_age_seconds: int = 86400
    telegram_browser_login_ttl_seconds: int = 300
    bot_username: str = "example_vpn_bot"
    telegram_oidc_enabled: bool = False
    telegram_oidc_client_id: str | None = None
    telegram_oidc_client_secret: str | None = None
    telegram_oidc_redirect_uri: str = "https://vpn.example.com/api/v1/auth/telegram/oidc/callback"
    telegram_oidc_return_url: str = "https://vpn.example.com/cabinet"
    telegram_oidc_start_max_requests_per_15m: int = 6
    telegram_oidc_max_starts_per_15m: int = 250
    remnawave_mode: Literal["mock", "read_only", "production"] = "mock"
    remnawave_write_enabled: bool = False
    manual_link_write_enabled: bool = False
    manual_link_admin_telegram_ids: str = ""
    commercial_provisioning_enabled: bool = False
    remnawave_commercial_squad_uuids: str = ""
    remnawave_trial_squad_uuid: str = ""
    commercial_trial_days: int = 3
    commercial_default_device_limit: int = 2
    remnawave_base_url: str | None = None
    remnawave_token: str | None = None
    remnawave_timeout_seconds: float = 15.0
    subscription_public_base_url: str = "https://demo.vpn.example.com"
    payment_provider: Literal["mock"] = "mock"
    payments_enabled: bool = False
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    terms_version: str = "2026-07-22"
    privacy_version: str = "2026-07-22"
    personal_data_consent_version: str = "2026-07-17"
    email_otp_ttl_seconds: int = 600
    email_otp_max_attempts: int = 5
    email_otp_max_requests_per_15m: int = 3
    notification_claim_lease_seconds: int = 60
    notification_max_attempts: int = 8

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [value.strip() for value in self.cors_origins.split(",") if value.strip()]

    @property
    def remnawave_commercial_squad_uuid_list(self) -> list[str]:
        return [value.strip() for value in self.remnawave_commercial_squad_uuids.split(",") if value.strip()]

    @property
    def manual_link_admin_telegram_id_set(self) -> frozenset[int]:
        values: set[int] = set()
        for value in self.manual_link_admin_telegram_ids.split(","):
            value = value.strip()
            if not value:
                continue
            try:
                telegram_id = int(value)
            except ValueError:
                continue
            if telegram_id > 0:
                values.add(telegram_id)
        return frozenset(values)

    @property
    def telegram_oidc_configured(self) -> bool:
        return bool(
            (self.telegram_oidc_client_id or "").strip()
            and (self.telegram_oidc_client_secret or "").strip()
        )

    def validate_runtime(self) -> None:
        if self.app_env != "production":
            return
        errors: list[str] = []
        if self.demo_mode:
            errors.append("DEMO_MODE must be false")
        if self.admin_secret == "local-admin-only" or len(self.admin_secret) < 24:
            errors.append("ADMIN_SECRET must be a strong production value")
        if self.session_secret == "local-session-secret-change-me" or len(self.session_secret) < 32:
            errors.append("SESSION_SECRET must be at least 32 characters")
        if self.checkout_auth_secret == "local-checkout-auth-secret-change-me" or len(self.checkout_auth_secret) < 48:
            errors.append("CHECKOUT_AUTH_SECRET must be at least 48 characters")
        if not self.bot_token:
            errors.append("BOT_TOKEN is required")
        if not self.bot_username or len(self.bot_username) > 32:
            errors.append("BOT_USERNAME is invalid")
        if self.bot_service_secret == "local-bot-service-secret" or len(self.bot_service_secret) < 24:
            errors.append("BOT_SERVICE_SECRET must be a strong production value")
        oidc_client_id = (self.telegram_oidc_client_id or "").strip()
        oidc_client_secret = (self.telegram_oidc_client_secret or "").strip()
        if self.telegram_oidc_enabled and not self.telegram_oidc_configured:
            errors.append(
                "TELEGRAM_OIDC_CLIENT_ID and TELEGRAM_OIDC_CLIENT_SECRET "
                "are required when OIDC is enabled"
            )
        if self.telegram_oidc_enabled:
            redirect = urlparse(self.telegram_oidc_redirect_uri)
            return_url = urlparse(self.telegram_oidc_return_url)
            allowed_hosts = {"vpn.example.com"}
            if redirect.scheme != "https" or redirect.hostname not in allowed_hosts:
                errors.append(
                    "TELEGRAM_OIDC_REDIRECT_URI must use the public RES Connect HTTPS domain"
                )
            if return_url.scheme != "https" or return_url.hostname not in allowed_hosts:
                errors.append(
                    "TELEGRAM_OIDC_RETURN_URL must use the public RES Connect HTTPS domain"
                )
            if len(oidc_client_secret) < 24:
                errors.append("TELEGRAM_OIDC_CLIENT_SECRET must be a strong BotFather secret")
            if self.telegram_oidc_start_max_requests_per_15m < 1:
                errors.append("TELEGRAM_OIDC_START_MAX_REQUESTS_PER_15M must be positive")
            if self.telegram_oidc_max_starts_per_15m < 1:
                errors.append("TELEGRAM_OIDC_MAX_STARTS_PER_15M must be positive")
        if self.payment_event_secret == "local-payment-event-secret" or len(self.payment_event_secret) < 48:
            errors.append("PAYMENT_EVENT_SECRET must be at least 48 characters")
        if self.trials_enabled:
            expected_fulfillment_url = (
                "http://res-connect-trial-api:8080/internal/res-connect/trials/fulfill"
            )
            if self.trial_fulfillment_url != expected_fulfillment_url:
                errors.append("TRIAL_FULFILLMENT_URL must use the dedicated internal trial endpoint")
            if (
                self.trial_fulfillment_secret == "local-trial-fulfillment-secret"
                or len(self.trial_fulfillment_secret) < 48
                or self.trial_fulfillment_secret
                in {
                    self.session_secret,
                    self.checkout_auth_secret,
                    self.payment_event_secret,
                    self.promo_code_secret,
                }
            ):
                errors.append(
                    "TRIAL_FULFILLMENT_SECRET must be a separate stable secret of at least 48 characters"
                )
            if self.trial_duration_hours != 24:
                errors.append("TRIAL_DURATION_HOURS must be 24")
            if self.trial_default_device_limit != 2:
                errors.append("TRIAL_DEFAULT_DEVICE_LIMIT must be 2")
            if not 2 <= self.trial_fulfillment_timeout_seconds <= 30:
                errors.append("TRIAL_FULFILLMENT_TIMEOUT_SECONDS must be between 2 and 30")
            if (
                self.promo_code_secret == "local-promo-code-secret-change-me"
                or len(self.promo_code_secret) < 48
                or self.promo_code_secret == self.session_secret
            ):
                errors.append("PROMO_CODE_SECRET must be a separate stable secret of at least 48 characters")
            if not 1 <= self.promo_redeem_max_attempts_per_15m <= 100:
                errors.append("PROMO_REDEEM_MAX_ATTEMPTS_PER_15M must be between 1 and 100")
        if self.remnawave_mode == "production" and not (self.remnawave_base_url and self.remnawave_token):
            errors.append("Remnawave credentials are required for production mode")
        if self.remnawave_write_enabled and self.remnawave_mode != "production":
            errors.append("REMNAWAVE_MODE must be production when writes are enabled")
        if self.manual_link_write_enabled and self.remnawave_mode != "production":
            errors.append("REMNAWAVE_MODE must be production when manual links are enabled")
        if self.manual_link_write_enabled and not self.manual_link_admin_telegram_id_set:
            errors.append("MANUAL_LINK_ADMIN_TELEGRAM_IDS must list at least one admin when manual links are enabled")
        if self.commercial_provisioning_enabled and not self.remnawave_write_enabled:
            errors.append("REMNAWAVE_WRITE_ENABLED must be true when commercial provisioning is enabled")
        if self.commercial_provisioning_enabled and not (self.remnawave_commercial_squad_uuid_list or self.remnawave_trial_squad_uuid):
            errors.append("At least one Remnawave commercial or trial squad is required when provisioning is enabled")
        if self.payments_enabled:
            errors.append("Payments must remain disabled until the Bedolaga checkout cutover is approved")
        if errors:
            raise ValueError("Invalid production configuration: " + "; ".join(errors))


@lru_cache
def get_settings() -> Settings:
    return Settings()
