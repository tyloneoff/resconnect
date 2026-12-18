from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, AsyncIterator, Mapping, Protocol
from urllib.parse import quote, quote_plus, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine


logger = logging.getLogger(__name__)


def _provider_amount_kopeks(body: Mapping[str, Any]) -> int | None:
    """Read an exact RUB amount from a verified Platega transaction response."""

    details = body.get("paymentDetails")
    if not isinstance(details, Mapping) or details.get("currency") != "RUB":
        return None
    amount = details.get("amount")
    if isinstance(amount, bool):
        return None
    try:
        kopeks = Decimal(str(amount)) * 100
    except (InvalidOperation, ValueError):
        return None
    if not kopeks.is_finite() or kopeks != kopeks.to_integral_value():
        return None
    parsed = int(kopeks)
    return parsed if parsed > 0 else None


# This module is the complete public checkout policy artifact.  It deliberately
# does not import upstream ``main``, ``app.bot``, ``app.webapi`` or
# ``app.cabinet.routes``.  The activation gate binds a reviewed SHA-256 of this
# file before the ASGI process is allowed to start.

PERIOD_PRICES_KOPEKS = {3: 5_900, 30: 23_900, 90: 67_900}
INCLUDED_DEVICE_LIMIT = 2
EXTRA_DEVICE_PRICE_KOPEKS = 4_900
MAX_EXTRA_DEVICES = 8
PURCHASE_TOKEN_TTL = timedelta(hours=24)
CALLBACK_BODY_LIMIT = 32 * 1024
CHECKOUT_BODY_LIMIT = 16 * 1024
TRIAL_BODY_LIMIT = 4 * 1024
DEVICE_ADDON_BODY_LIMIT = 4 * 1024
PROTECTED_SQUAD_NAME = "old-users"
CHECKOUT_SLUG = "res-connect"
TARIFF_ID = 1
CHECKOUT_SCHEMA_VERSION = 2
CHECKOUT_SCHEMA_CONTRACT_SHA256 = (
    "f13fcc53e27fe462273f7238f7e2b984b929e624cbe49869c49e91a9ffc0e778"
)
TRIAL_SCHEMA_VERSION = 2
TRIAL_SCHEMA_CONTRACT_SHA256 = (
    "0679ba0a64858dadbd90b914b111a847a1b969cd5f70b0d7a8a32484465a02c8"
)
SUBSCRIPTION_PURCHASE = "SUBSCRIPTION"
DEVICE_ADDON_PURCHASE = "DEVICE_ADDON"
ALLOWED_PLATEGA_METHODS = (2, 11, 13)
PLATEGA_METHOD_NAMES = {
    2: "СБП (QR)",
    11: "Карты (RUB)",
    12: "Международные карты",
    13: "Криптовалюта",
}
SUCCESS_STATUS = "CONFIRMED"
FAILED_STATUSES = frozenset({"FAILED", "CANCELED", "EXPIRED"})
CHARGEBACK_STATUS = "CHARGEBACKED"
KNOWN_PROVIDER_STATUSES = FAILED_STATUSES | {
    SUCCESS_STATUS,
    CHARGEBACK_STATUS,
    "PENDING",
    "INPROGRESS",
}
CAPACITY_RESERVING_STATUSES = frozenset(
    {"CREATING", "PENDING", "INPROGRESS", "CONFIRMED", "FULFILLMENT_BLOCKED"}
)
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{40,128}$")
CHECKOUT_AUTH_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,512}\.[A-Za-z0-9_-]{20,128}$")
PROVIDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
CORRELATION_PATTERN = re.compile(
    r"^res-connect:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
TELEGRAM_PATTERN = re.compile(r"^@[A-Za-z0-9_]{3,32}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
SAFE_TAG_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
OWNERSHIP_MARKER_PATTERN = re.compile(
    r"^res-connect-(?:checkout|trial|addon|addon-revoked|entitlements):[0-9a-f]{64}$"
)
EXPIRED_PAID_OWNERSHIP_MARKER_PATTERN = re.compile(
    r"^res-connect-(?:checkout|addon|addon-revoked|entitlements):[0-9a-f]{64}$"
)
TRIAL_OWNERSHIP_MARKER_PATTERN = re.compile(r"^res-connect-trial:[0-9a-f]{64}$")
ENTITLEMENT_MARKER_PATTERN = re.compile(r"^res-connect-entitlements:[0-9a-f]{64}$")
PLACEHOLDER_MARKERS = ("replace-with", "change-me", "placeholder", "example")


class ConfigurationError(RuntimeError):
    pass


class ProviderError(RuntimeError):
    pass


class ProviderCreateRejected(ProviderError):
    """Platega definitively rejected a create request before issuing a payment."""


class ProviderCreateOutcomeUnknown(ProviderError):
    """A create may have reached Platega, so the local reservation must remain."""


class RepositoryError(RuntimeError):
    pass


def _safe_provider_error_detail(response: httpx.Response) -> str:
    """Return only provider diagnostics that are safe to put into server logs."""
    try:
        payload = response.json()
    except ValueError:
        return "non-json response"
    if not isinstance(payload, Mapping):
        return f"unexpected {type(payload).__name__} response"

    # Do not log whole provider bodies: they might include echoed request data.
    # These fields are the standard error envelope and contain just the reason.
    allowed = {
        key: payload[key]
        for key in ("code", "message", "error", "detail", "title")
        if key in payload
        and (
            isinstance(payload[key], (str, int, float, bool))
            or payload[key] is None
        )
    }
    if not allowed:
        return "json response without a safe error summary"
    return json.dumps(allowed, ensure_ascii=True, separators=(",", ":"))[:1_000]


class CheckoutNotFound(RepositoryError):
    pass


class CheckoutAuthorizationUsed(RepositoryError):
    pass


class SubscriptionPurchaseInProgress(RepositoryError):
    """One Telegram identity already has an unresolved base checkout."""


class DeviceAddonInProgress(RepositoryError):
    pass


class DeviceAddonBaseMissing(RepositoryError):
    """A device slot cannot be sold without one delivered base entitlement."""


class DeviceCapacityExceeded(RepositoryError):
    """The account's delivered and payable purchases would exceed its device cap."""


class CheckoutAuthorizationRejected(RuntimeError):
    pass


class CheckoutAuthorizationUnavailable(RuntimeError):
    pass


class TrialAlreadyClaimed(RepositoryError):
    pass


class CommercialPolicyError(RuntimeError):
    """A create was refused because the protected-user boundary was unproven."""


class CommercialPanelUnavailable(RuntimeError):
    """A retryable panel failure where no policy conclusion can be made."""


class CommercialCreateConflict(CommercialPanelUnavailable):
    """A retryable create conflict that must be reconciled by owned username."""


class RequestBodyTooLarge(ValueError):
    pass


class InvalidContentLength(ValueError):
    pass


def _db_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:  # pragma: no cover - IDs are generated or panel-validated
        raise RepositoryError("invalid UUID at the database boundary") from exc


def _exact_https_url(value: str, expected: str) -> bool:
    if value != expected:
        return False
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
        and parsed.port is None
        and not parsed.query
        and not parsed.fragment
    )


def _secret(mapping: Mapping[str, str], key: str, minimum: int) -> str:
    value = mapping.get(key, "")
    lowered = value.lower()
    if len(value) < minimum or any(marker in lowered for marker in PLACEHOLDER_MARKERS):
        raise ConfigurationError(f"{key} must be a non-placeholder secret of at least {minimum} characters")
    return value


def _parse_uuid_list(raw: str, key: str) -> tuple[str, ...]:
    values = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
    if not values or len(values) != len(set(values)):
        raise ConfigurationError(f"{key} must contain one or more unique UUIDs")
    for value in values:
        try:
            parsed = uuid.UUID(value)
        except ValueError as exc:
            raise ConfigurationError(f"{key} must contain only UUIDs") from exc
        if str(parsed) != value:
            raise ConfigurationError(f"{key} UUIDs must use canonical lowercase form")
    return values


def _parse_positive_int_list(raw: str, key: str) -> tuple[int, ...]:
    if raw == "":
        return ()
    parts = raw.split(",")
    if any(re.fullmatch(r"[1-9][0-9]*", part) is None for part in parts):
        raise ConfigurationError(
            f"{key} must be empty or contain canonical positive integers separated by commas"
        )
    values = tuple(int(part) for part in parts)
    if len(values) != len(set(values)):
        raise ConfigurationError(f"{key} must not contain duplicate IDs")
    if any(value > 9_223_372_036_854_775_807 for value in values):
        raise ConfigurationError(f"{key} IDs must fit in a signed 64-bit integer")
    return values


@dataclass(frozen=True)
class RuntimeSettings:
    database_url: str
    cabinet_origin: str
    platega_base_url: str
    platega_merchant_id: str
    platega_secret: str
    platega_return_url: str
    platega_failed_url: str
    remnawave_base_url: str
    remnawave_api_key: str
    protected_squad_uuid: str
    commercial_squad_uuids: tuple[str, ...]
    commercial_tag: str
    stable_user_secret: str
    token_hash_secret: str
    ownership_secret: str
    checkout_auth_secret: str
    event_url: str
    event_secret: str
    control_telegram_ids: tuple[int, ...] = ()
    runtime_mode: str = "payments"
    payments_enabled: bool = True
    device_addons_enabled: bool = False
    trial_fulfillment_secret: str = ""
    trials_enabled: bool = False
    trial_squad_uuid: str | None = None

    @classmethod
    def _from_trial_only_mapping(
        cls,
        mapping: Mapping[str, str],
    ) -> "RuntimeSettings":
        exact_values = {
            "CABINET_PUBLIC_ENABLED": "false",
            "CABINET_ORIGIN": "https://vpn.example.com",
            "WEB_API_ENABLED": "false",
            "WEB_API_DOCS_ENABLED": "false",
            "PLATEGA_ENABLED": "false",
            "DEVICE_ADDONS_ENABLED": "false",
            "BOT_TOKEN": "",
            "TELEGRAM_API_URL": "",
            "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
            "REMNAWAVE_AUTH_TYPE": "api_key",
            "REMNAWAVE_PROTECTED_SQUAD_NAME": PROTECTED_SQUAD_NAME,
            "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
            "REMNAWAVE_USER_DELETE_MODE": "disable",
            "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
            "REMNAWAVE_WEBHOOK_ENABLED": "false",
            "TRIALS_ENABLED": "true",
            "POSTGRES_HOST": "postgres",
            "POSTGRES_PORT": "5432",
            "POSTGRES_DB": "bedolaga_production",
            "POSTGRES_USER": "res_connect_trial_runtime",
        }
        for key, expected in exact_values.items():
            if mapping.get(key, "") != expected:
                raise ConfigurationError(f"{key} must be {expected!r} in trial-only mode")

        for key in (
            "PLATEGA_MERCHANT_ID",
            "PLATEGA_SECRET",
            "CHECKOUT_STABLE_USER_SECRET",
            "CHECKOUT_TOKEN_HASH_SECRET",
            "CHECKOUT_AUTH_SECRET",
            "CHECKOUT_CONTROL_TELEGRAM_IDS",
            "RES_CONNECT_EVENT_URL",
            "RES_CONNECT_EVENT_SECRET",
            "CABINET_JWT_SECRET",
        ):
            if mapping.get(key, "").strip():
                raise ConfigurationError(f"{key} must be absent in trial-only mode")

        if not _exact_https_url(
            mapping["REMNAWAVE_API_URL"],
            exact_values["REMNAWAVE_API_URL"],
        ):
            raise ConfigurationError(
                "REMNAWAVE_API_URL must be the exact approved HTTPS URL"
            )

        remnawave_api_key = _secret(mapping, "REMNAWAVE_API_KEY", 32)
        ownership_secret = _secret(
            mapping,
            "REMNAWAVE_CREATE_OWNERSHIP_SECRET",
            48,
        )
        trial_fulfillment_secret = _secret(
            mapping,
            "TRIAL_FULFILLMENT_SECRET",
            48,
        )
        if trial_fulfillment_secret in {remnawave_api_key, ownership_secret}:
            raise ConfigurationError(
                "TRIAL_FULFILLMENT_SECRET must not reuse a Remnawave credential"
            )

        commercial_squads = _parse_uuid_list(
            mapping.get("REMNAWAVE_COMMERCIAL_SQUAD_UUIDS", ""),
            "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS",
        )
        protected_squads = _parse_uuid_list(
            mapping.get("REMNAWAVE_PROTECTED_SQUAD_UUID", ""),
            "REMNAWAVE_PROTECTED_SQUAD_UUID",
        )
        trial_squads = _parse_uuid_list(
            mapping.get("REMNAWAVE_TRIAL_SQUAD_UUID", ""),
            "REMNAWAVE_TRIAL_SQUAD_UUID",
        )
        if len(protected_squads) != 1:
            raise ConfigurationError(
                "REMNAWAVE_PROTECTED_SQUAD_UUID must contain exactly one UUID"
            )
        if len(trial_squads) != 1:
            raise ConfigurationError(
                "REMNAWAVE_TRIAL_SQUAD_UUID must contain exactly one UUID"
            )
        protected_squad_uuid = protected_squads[0]
        trial_squad_uuid = trial_squads[0]
        if protected_squad_uuid in commercial_squads:
            raise ConfigurationError(
                "the protected old-users squad cannot be a commercial squad"
            )
        if trial_squad_uuid == protected_squad_uuid:
            raise ConfigurationError(
                "the protected old-users squad cannot be the trial squad"
            )
        if trial_squad_uuid in commercial_squads:
            raise ConfigurationError(
                "the trial squad must be separate from commercial squads"
            )

        commercial_tag = mapping["REMNAWAVE_COMMERCIAL_TAG"]
        if SAFE_TAG_PATTERN.fullmatch(commercial_tag) is None:
            raise ConfigurationError("REMNAWAVE_COMMERCIAL_TAG is invalid")
        if mapping.get("CHECKOUT_DATABASE_URL", ""):
            raise ConfigurationError("CHECKOUT_DATABASE_URL overrides are forbidden")
        password = mapping.get("POSTGRES_PASSWORD", "")
        if len(password) < 32:
            raise ConfigurationError(
                "POSTGRES_PASSWORD must contain at least 32 characters"
            )
        database_url = (
            "postgresql+asyncpg://"
            "res_connect_trial_runtime:"
            f"{quote_plus(password)}@postgres:5432/bedolaga_production"
        )

        return cls(
            database_url=database_url,
            cabinet_origin=mapping["CABINET_ORIGIN"],
            platega_base_url="",
            platega_merchant_id="",
            platega_secret="",
            platega_return_url="",
            platega_failed_url="",
            remnawave_base_url=mapping["REMNAWAVE_API_URL"],
            remnawave_api_key=remnawave_api_key,
            protected_squad_uuid=protected_squad_uuid,
            commercial_squad_uuids=commercial_squads,
            commercial_tag=commercial_tag,
            stable_user_secret="",
            token_hash_secret="",
            ownership_secret=ownership_secret,
            checkout_auth_secret="",
            event_url="",
            event_secret="",
            runtime_mode="trial_only",
            payments_enabled=False,
            device_addons_enabled=False,
            trial_fulfillment_secret=trial_fulfillment_secret,
            trials_enabled=True,
            trial_squad_uuid=trial_squad_uuid,
        )

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, str]) -> "RuntimeSettings":
        runtime_mode = mapping.get("RES_CONNECT_RUNTIME_MODE", "payments").strip()
        if runtime_mode == "trial_only":
            return cls._from_trial_only_mapping(mapping)
        if runtime_mode != "payments":
            raise ConfigurationError(
                "RES_CONNECT_RUNTIME_MODE must be 'payments' or 'trial_only'"
            )
        exact_values = {
            "CABINET_PUBLIC_ENABLED": "true",
            "CABINET_ORIGIN": "https://vpn.example.com",
            "CABINET_CHECKOUT_SLUG": CHECKOUT_SLUG,
            "WEB_API_ENABLED": "false",
            "WEB_API_DOCS_ENABLED": "false",
            "PLATEGA_ENABLED": "true",
            "PLATEGA_BASE_URL": "https://app.platega.io",
            "PLATEGA_API_VERSION": "v1",
            "PLATEGA_RETURN_URL": "https://vpn.example.com/payment/success",
            "PLATEGA_FAILED_URL": "https://vpn.example.com/payment/failed",
            "PLATEGA_WEBHOOK_PATH": "/platega-webhook",
            "PLATEGA_ACTIVE_METHODS": "2,11,13",
            "PLATEGA_CURRENCY": "RUB",
            "PLATEGA_MIN_AMOUNT_KOPEKS": "100",
            "PLATEGA_MAX_AMOUNT_KOPEKS": "100000000",
            "BOT_TOKEN": "",
            "TELEGRAM_API_URL": "",
            "REMNAWAVE_API_URL": "https://admin.vpn.example.com",
            "REMNAWAVE_AUTH_TYPE": "api_key",
            "REMNAWAVE_PROTECTED_SQUAD_NAME": PROTECTED_SQUAD_NAME,
            "REMNAWAVE_COMMERCIAL_TAG": "RES_CONNECT",
            "REMNAWAVE_USER_DELETE_MODE": "disable",
            "REMNAWAVE_AUTO_SYNC_ENABLED": "false",
            "REMNAWAVE_WEBHOOK_ENABLED": "false",
            "PAYMENT_VERIFICATION_AUTO_CHECK_ENABLED": "false",
            "WEBHOOK_NOTIFY_USER_ENABLED": "false",
            "USER_ACTION_LOG_ENABLED": "false",
            "MENU_LAYOUT_ENABLED": "false",
            "CHECKOUT_MAX_EXTRA_DEVICES": str(MAX_EXTRA_DEVICES),
            "RES_CONNECT_EVENT_URL": "http://res-connect-api:8000/api/v1/internal/payment-events",
            "TRIALS_ENABLED": "false",
            "POSTGRES_HOST": "postgres",
            "POSTGRES_PORT": "5432",
            "POSTGRES_DB": "bedolaga_production",
            "POSTGRES_USER": "bedolaga_production",
        }
        for key, expected in exact_values.items():
            if mapping.get(key, "") != expected:
                raise ConfigurationError(f"{key} must be {expected!r}")

        for key in (
            "CABINET_ORIGIN",
            "PLATEGA_BASE_URL",
            "PLATEGA_RETURN_URL",
            "PLATEGA_FAILED_URL",
            "REMNAWAVE_API_URL",
        ):
            if not _exact_https_url(mapping[key], exact_values[key]):
                raise ConfigurationError(f"{key} must be the exact approved HTTPS URL")

        merchant_id = _secret(mapping, "PLATEGA_MERCHANT_ID", 8)
        platega_secret = _secret(mapping, "PLATEGA_SECRET", 32)
        remnawave_api_key = _secret(mapping, "REMNAWAVE_API_KEY", 32)
        stable_user_secret = _secret(mapping, "CHECKOUT_STABLE_USER_SECRET", 48)
        token_hash_secret = _secret(mapping, "CHECKOUT_TOKEN_HASH_SECRET", 48)
        ownership_secret = _secret(mapping, "REMNAWAVE_CREATE_OWNERSHIP_SECRET", 48)
        checkout_auth_secret = _secret(mapping, "CHECKOUT_AUTH_SECRET", 48)
        event_secret = _secret(mapping, "RES_CONNECT_EVENT_SECRET", 48)
        control_telegram_ids = _parse_positive_int_list(
            mapping.get("CHECKOUT_CONTROL_TELEGRAM_IDS", ""),
            "CHECKOUT_CONTROL_TELEGRAM_IDS",
        )
        device_addons_value = mapping.get(
            "DEVICE_ADDONS_ENABLED",
            "false",
        ).strip().lower()
        if device_addons_value not in {"true", "false"}:
            raise ConfigurationError(
                "DEVICE_ADDONS_ENABLED must be 'true' or 'false'"
            )
        device_addons_enabled = device_addons_value == "true"
        commercial_squads = _parse_uuid_list(
            mapping.get("REMNAWAVE_COMMERCIAL_SQUAD_UUIDS", ""),
            "REMNAWAVE_COMMERCIAL_SQUAD_UUIDS",
        )
        protected_squads = _parse_uuid_list(
            mapping.get("REMNAWAVE_PROTECTED_SQUAD_UUID", ""),
            "REMNAWAVE_PROTECTED_SQUAD_UUID",
        )
        if len(protected_squads) != 1:
            raise ConfigurationError(
                "REMNAWAVE_PROTECTED_SQUAD_UUID must contain exactly one UUID"
            )
        protected_squad_uuid = protected_squads[0]
        if protected_squad_uuid in commercial_squads:
            raise ConfigurationError(
                "the protected old-users squad cannot be a commercial squad"
            )
        trial_squad_uuid: str | None = None
        raw_trial_squad = mapping.get("REMNAWAVE_TRIAL_SQUAD_UUID", "").strip()
        if raw_trial_squad:
            trial_squads = _parse_uuid_list(
                raw_trial_squad,
                "REMNAWAVE_TRIAL_SQUAD_UUID",
            )
            if len(trial_squads) != 1:
                raise ConfigurationError(
                    "REMNAWAVE_TRIAL_SQUAD_UUID must contain exactly one UUID"
                )
            trial_squad_uuid = trial_squads[0]
            if trial_squad_uuid == protected_squad_uuid:
                raise ConfigurationError(
                    "the protected old-users squad cannot be the trial squad"
                )
            if trial_squad_uuid in commercial_squads:
                raise ConfigurationError(
                    "the trial squad must be separate from commercial squads"
                )
        commercial_tag = mapping.get("REMNAWAVE_COMMERCIAL_TAG", "")
        if SAFE_TAG_PATTERN.fullmatch(commercial_tag) is None:
            raise ConfigurationError("REMNAWAVE_COMMERCIAL_TAG is invalid")

        if mapping.get("CHECKOUT_DATABASE_URL", ""):
            raise ConfigurationError("CHECKOUT_DATABASE_URL overrides are forbidden")
        host = mapping["POSTGRES_HOST"]
        port = mapping["POSTGRES_PORT"]
        name = mapping["POSTGRES_DB"]
        user = mapping["POSTGRES_USER"]
        password = mapping.get("POSTGRES_PASSWORD", "")
        if not password:
            raise ConfigurationError("POSTGRES_PASSWORD is required")
        database_url = (
            "postgresql+asyncpg://"
            f"{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{quote_plus(name)}"
        )

        return cls(
            database_url=database_url,
            cabinet_origin=mapping["CABINET_ORIGIN"],
            platega_base_url=mapping["PLATEGA_BASE_URL"],
            platega_merchant_id=merchant_id,
            platega_secret=platega_secret,
            platega_return_url=mapping["PLATEGA_RETURN_URL"],
            platega_failed_url=mapping["PLATEGA_FAILED_URL"],
            remnawave_base_url=mapping["REMNAWAVE_API_URL"],
            remnawave_api_key=remnawave_api_key,
            protected_squad_uuid=protected_squad_uuid,
            commercial_squad_uuids=commercial_squads,
            commercial_tag=commercial_tag,
            stable_user_secret=stable_user_secret,
            token_hash_secret=token_hash_secret,
            ownership_secret=ownership_secret,
            checkout_auth_secret=checkout_auth_secret,
            event_url=mapping["RES_CONNECT_EVENT_URL"],
            event_secret=event_secret,
            control_telegram_ids=control_telegram_ids,
            runtime_mode="payments",
            payments_enabled=True,
            device_addons_enabled=device_addons_enabled,
            trial_fulfillment_secret="",
            trials_enabled=False,
            trial_squad_uuid=trial_squad_uuid,
        )


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tariff_id: int
    period_days: int
    checkout_token: str = Field(min_length=41, max_length=640)
    payment_method: str = Field(min_length=7, max_length=16)
    is_gift: bool
    extra_devices: int = Field(default=0, ge=0, le=MAX_EXTRA_DEVICES)
    language: str | None = Field(default=None, max_length=8)
    referrer: str | None = Field(default=None, max_length=500)
    yandex_cid: str | None = Field(default=None, max_length=128)
    subid: str | None = Field(default=None, max_length=128)
    gift_recipient_type: str | None = Field(default=None, max_length=32)
    gift_recipient_value: str | None = Field(default=None, max_length=254)
    gift_message: str | None = Field(default=None, max_length=500)


class DeviceAddonCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    checkout_token: str = Field(min_length=41, max_length=640)
    payment_method: str = Field(min_length=7, max_length=16)
    additional_devices: int = Field(ge=1, le=MAX_EXTRA_DEVICES)


class TrialFulfillmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    claim_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    telegram_id: int = Field(gt=0)
    source: str = Field(pattern=r"^(ONBOARDING|PROMO)$")
    duration_hours: int = Field(ge=1, le=1440)
    device_limit: int = Field(ge=1, le=10)


@dataclass(frozen=True)
class CheckoutRecord:
    purchase_id: str
    payment_id: str
    token_hash: str
    stable_user_id: str
    contact_type: str
    contact_hash: str
    period_days: int
    extra_devices: int
    amount_kopeks: int
    status: str
    correlation_payload: str
    purchase_kind: str = SUBSCRIPTION_PURCHASE
    checkout_authorization_hash: str | None = None
    support_reference: str | None = None
    telegram_id: int | None = None
    provider_transaction_id: str | None = None
    provider_status: str | None = None
    panel_uuid: str | None = None
    subscription_url: str | None = None
    delivered_at: datetime | None = None
    chargeback_at: datetime | None = None
    fulfillment_count: int = 0
    callback_count: int = 0
    entitlement_effective_at: datetime | None = None
    entitlement_target_expiry: datetime | None = None
    entitlement_target_device_limit: int | None = None
    entitlement_target_status: str | None = None
    entitlement_target_marker: str | None = None
    entitlement_rows: tuple[tuple[str, str, int, int, datetime], ...] = ()
    entitlement_generation_state: str = "NONE"
    entitlement_generation_action: str | None = None


@dataclass(frozen=True)
class TrialFulfillmentRecord:
    claim_id: str
    telegram_id: int
    source: str
    duration_hours: int
    device_limit: int
    status: str
    provisional_expires_at: datetime
    expires_at: datetime | None
    panel_uuid: str | None = None
    subscription_url: str | None = None


@dataclass(frozen=True)
class ProviderPayment:
    transaction_id: str
    redirect_url: str


@dataclass(frozen=True)
class CreatedPanelUser:
    uuid: str
    subscription_url: str
    adopted_after_ambiguous_create: bool = False
    expires_at: datetime | None = None


class LockedCheckoutProtocol(Protocol):
    record: CheckoutRecord

    async def attach_provider_transaction(self, transaction_id: str) -> None: ...

    async def mark_provider_status(self, provider_status: str, callback_digest: str) -> None: ...

    async def mark_delivered(
        self,
        *,
        provider_status: str,
        callback_digest: str,
        panel_uuid: str,
        subscription_url: str,
    ) -> None: ...

    async def mark_chargeback(self, callback_digest: str) -> None: ...

    async def mark_fulfillment_blocked(self, callback_digest: str) -> None: ...

    async def prepare_entitlement_target(
        self,
        action: str,
        effective_at: datetime,
        expiry: datetime | None,
        device_limit: int,
        status_value: str,
        marker: str,
    ) -> None: ...



class CheckoutRepository(Protocol):
    async def create_checkout(self, record: CheckoutRecord) -> None: ...

    async def attach_provider_payment(
        self,
        purchase_id: str,
        transaction_id: str,
        provider_status: str,
    ) -> None: ...

    async def mark_provider_create_failed(self, purchase_id: str) -> None: ...

    async def get_by_token_hash(self, token_hash: str) -> CheckoutRecord | None: ...

    def lock_for_callback(
        self,
        transaction_id: str,
        correlation_payload: str,
    ) -> Any: ...

    async def healthcheck(self) -> bool: ...

    def lock_identity(self, telegram_id: int) -> Any: ...

    async def reserve_trial(
        self,
        request: TrialFulfillmentRequest,
    ) -> TrialFulfillmentRecord: ...

    async def ensure_trial_activation_expiry(
        self,
        claim_id: str,
    ) -> TrialFulfillmentRecord: ...

    async def mark_trial_delivered(
        self,
        claim_id: str,
        *,
        panel_uuid: str,
        subscription_url: str,
    ) -> TrialFulfillmentRecord: ...

    async def mark_trial_blocked(self, claim_id: str) -> None: ...


def _ensure_device_capacity_available(
    record: CheckoutRecord,
    *,
    has_delivered_subscription: bool,
    has_reserved_subscription: bool,
    delivered_subscription_extra: int,
    reserved_subscription_extra: int,
    delivered_and_reserved_addons: int,
) -> None:
    """Reject a checkout whose possible delivered state exceeds the product cap.

    Subscription extras replace the base selection when that subscription is
    delivered, so concurrent subscriptions reserve the largest possible base.
    Device add-ons are durable entitlements and therefore reserve additively.
    The caller must read these values and insert ``record`` while holding the
    same account-scoped transaction lock.
    """

    values = (
        delivered_subscription_extra,
        reserved_subscription_extra,
        delivered_and_reserved_addons,
        record.extra_devices,
    )
    if any(value < 0 or value > MAX_EXTRA_DEVICES for value in values):
        raise DeviceCapacityExceeded("device capacity ledger is outside the product range")
    if record.purchase_kind == SUBSCRIPTION_PURCHASE:
        if has_reserved_subscription:
            raise SubscriptionPurchaseInProgress(
                "a subscription purchase is already being reconciled"
            )
        base_extra = max(
            delivered_subscription_extra,
            reserved_subscription_extra,
            record.extra_devices,
        )
        addon_extra = delivered_and_reserved_addons
    elif record.purchase_kind == DEVICE_ADDON_PURCHASE:
        # The live panel read protects the user boundary, while this durable
        # ledger proof protects the product boundary.  Without a delivered
        # base order an add-on callback would have no paid term to attach to;
        # reject the reservation before Platega can collect money.
        if not has_delivered_subscription:
            raise DeviceAddonBaseMissing(
                "a delivered base subscription is required for a device add-on"
            )
        base_extra = max(delivered_subscription_extra, reserved_subscription_extra)
        addon_extra = delivered_and_reserved_addons + record.extra_devices
    else:
        raise RepositoryError("unknown purchase kind at the capacity boundary")
    if base_extra + addon_extra > MAX_EXTRA_DEVICES:
        raise DeviceCapacityExceeded("the account device capacity would be exceeded")


class PaymentProvider(Protocol):
    async def create_payment(
        self,
        *,
        amount_kopeks: int,
        payment_method: int,
        correlation_payload: str,
        stable_user_id: str,
        return_url: str,
        failed_url: str,
    ) -> ProviderPayment: ...

    async def get_transaction(self, transaction_id: str) -> dict[str, Any]: ...


class CommercialPanel(Protocol):
    def entitlement_target(
        self,
        checkout: CheckoutRecord,
        *,
        include_current: bool,
    ) -> tuple[datetime | None, int, str, str]: ...

    async def create_new_commercial_user(
        self,
        checkout: CheckoutRecord,
    ) -> CreatedPanelUser: ...

    async def revoke_commercial_user(self, checkout: CheckoutRecord) -> None: ...

    async def ensure_device_limit_upgrade_eligible(
        self,
        telegram_id: int,
        additional_devices: int,
    ) -> None: ...

    async def apply_entitlement_target(
        self,
        checkout: CheckoutRecord,
    ) -> CreatedPanelUser | None: ...

    async def create_new_trial_user(
        self,
        trial: TrialFulfillmentRecord,
    ) -> CreatedPanelUser: ...

    async def finalize_trial_expiry(
        self,
        trial: TrialFulfillmentRecord,
        observed: CreatedPanelUser,
    ) -> CreatedPanelUser: ...


class CheckoutAuthorizer(Protocol):
    async def authorize(self, token: str) -> int: ...


def _row_to_record(row: Mapping[str, Any]) -> CheckoutRecord:
    entitlement_rows: list[tuple[str, str, int, int, datetime]] = []
    for raw in row["entitlement_rows"] or ():
        if not isinstance(raw, (list, tuple)) or len(raw) != 5:
            raise RepositoryError("entitlement ledger row has an invalid shape")
        raw_time = raw[4]
        if isinstance(raw_time, str):
            try:
                raw_time = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
            except ValueError as exc:
                raise RepositoryError("entitlement ledger timestamp is invalid") from exc
        if not isinstance(raw_time, datetime):
            raise RepositoryError("entitlement ledger timestamp is invalid")
        if raw_time.tzinfo is None:
            raw_time = raw_time.replace(tzinfo=UTC)
        entitlement_rows.append((str(raw[0]), str(raw[1]), int(raw[2]), int(raw[3]), raw_time.astimezone(UTC)))
    return CheckoutRecord(
        purchase_id=str(row["purchase_id"]),
        payment_id=str(row["payment_id"]),
        token_hash=str(row["token_hash"]),
        checkout_authorization_hash=(
            str(row["checkout_authorization_hash"])
            if row["checkout_authorization_hash"] is not None
            else None
        ),
        support_reference=(
            str(row["support_reference"])
            if row["support_reference"] is not None
            else None
        ),
        stable_user_id=str(row["stable_user_id"]),
        contact_type=str(row["contact_type"]),
        contact_hash=str(row["contact_hash"]),
        telegram_id=(int(row["telegram_id"]) if row["telegram_id"] is not None else None),
        period_days=int(row["period_days"]),
        extra_devices=int(row["extra_devices"]),
        amount_kopeks=int(row["amount_kopeks"]),
        status=str(row["purchase_status"]),
        correlation_payload=str(row["correlation_payload"]),
        purchase_kind=str(row["purchase_kind"]),
        provider_transaction_id=(
            str(row["provider_transaction_id"])
            if row["provider_transaction_id"] is not None
            else None
        ),
        provider_status=(
            str(row["provider_status"]) if row["provider_status"] is not None else None
        ),
        panel_uuid=str(row["panel_uuid"]) if row["panel_uuid"] is not None else None,
        subscription_url=(
            str(row["subscription_url"]) if row["subscription_url"] is not None else None
        ),
        delivered_at=row["delivered_at"],
        chargeback_at=row["chargeback_at"],
        fulfillment_count=int(row["fulfillment_count"]),
        callback_count=int(row["callback_count"]),
        entitlement_effective_at=row["entitlement_effective_at"],
        entitlement_target_expiry=row["entitlement_target_expiry"],
        entitlement_target_device_limit=(
            int(row["entitlement_target_device_limit"])
            if row["entitlement_target_device_limit"] is not None else None
        ),
        entitlement_target_status=(
            str(row["entitlement_target_status"])
            if row["entitlement_target_status"] is not None else None
        ),
        entitlement_target_marker=(
            str(row["entitlement_target_marker"])
            if row["entitlement_target_marker"] is not None else None
        ),
        entitlement_rows=tuple(entitlement_rows),
        entitlement_generation_state=str(row["entitlement_generation_state"]),
        entitlement_generation_action=(
            str(row["entitlement_generation_action"])
            if row["entitlement_generation_action"] is not None else None
        ),
    )


def _row_to_trial(row: Mapping[str, Any]) -> TrialFulfillmentRecord:
    provisional_expires_at = row["provisional_expires_at"]
    if not isinstance(provisional_expires_at, datetime):
        raise RepositoryError("trial provisional expiry has an invalid database value")
    if provisional_expires_at.tzinfo is None:
        provisional_expires_at = provisional_expires_at.replace(tzinfo=UTC)
    expires_at = row["expires_at"]
    if expires_at is not None and not isinstance(expires_at, datetime):
        raise RepositoryError("trial activation expiry has an invalid database value")
    if isinstance(expires_at, datetime) and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return TrialFulfillmentRecord(
        claim_id=str(row["claim_id"]),
        telegram_id=int(row["telegram_id"]),
        source=str(row["source"]),
        duration_hours=int(row["duration_hours"]),
        device_limit=int(row["device_limit"]),
        status=str(row["status"]),
        provisional_expires_at=provisional_expires_at.astimezone(UTC),
        expires_at=expires_at.astimezone(UTC) if expires_at is not None else None,
        panel_uuid=str(row["panel_uuid"]) if row["panel_uuid"] is not None else None,
        subscription_url=(
            str(row["subscription_url"]) if row["subscription_url"] is not None else None
        ),
    )


CHECKOUT_SELECT = """
SELECT
    p.id AS purchase_id,
    pay.id AS payment_id,
    p.token_hash,
    p.checkout_authorization_hash,
    p.support_reference,
    p.stable_user_id,
    p.contact_type,
    p.contact_hash,
    p.telegram_id,
    p.purchase_kind,
    p.period_days,
    p.extra_devices,
    p.entitlement_effective_at,
    p.entitlement_target_expiry,
    p.entitlement_target_device_limit,
    p.entitlement_target_status,
    p.entitlement_target_marker,
    p.entitlement_generation_state,
    p.entitlement_generation_action,
    p.amount_kopeks,
    p.status AS purchase_status,
    p.panel_uuid,
    p.subscription_url,
    p.delivered_at,
    p.chargeback_at,
    p.fulfillment_count,
    pay.correlation_payload,
    pay.provider_transaction_id,
    pay.provider_status,
    pay.callback_count,
    COALESCE((
        SELECT jsonb_agg(jsonb_build_array(
            entitlement.id::text,
            entitlement.purchase_kind,
            entitlement.period_days,
            entitlement.extra_devices,
            entitlement.entitlement_effective_at
        ) ORDER BY entitlement.entitlement_effective_at, entitlement.id)
        FROM res_connect_checkout_purchases AS entitlement
        WHERE entitlement.telegram_id = p.telegram_id
          AND entitlement.status = 'DELIVERED'
          AND entitlement.id <> p.id
          AND entitlement.entitlement_effective_at IS NOT NULL
    ), '[]'::jsonb) AS entitlement_rows
FROM res_connect_checkout_purchases AS p
JOIN res_connect_checkout_payments AS pay ON pay.purchase_id = p.id
"""


class PostgresLockedCheckout:
    def __init__(self, connection: AsyncConnection, record: CheckoutRecord) -> None:
        self.connection = connection
        self.record = record

    async def _touch_payment(self, provider_status: str, callback_digest: str) -> None:
        await self.connection.execute(
            text(
                """
                UPDATE res_connect_checkout_payments
                SET provider_status = :provider_status,
                    last_callback_sha256 = :callback_digest,
                    callback_count = callback_count + 1,
                    updated_at = now()
                WHERE id = :payment_id
                """
            ),
            {
                "provider_status": provider_status,
                "callback_digest": callback_digest,
                "payment_id": _db_uuid(self.record.payment_id),
            },
        )

    async def attach_provider_transaction(self, transaction_id: str) -> None:
        if self.record.provider_transaction_id == transaction_id:
            return
        if self.record.provider_transaction_id is not None:
            raise CheckoutNotFound("callback transaction does not match checkout")
        try:
            attached = await self.connection.execute(
                text(
                    """
                    UPDATE res_connect_checkout_payments
                    SET provider_transaction_id = :transaction_id,
                        updated_at = now()
                    WHERE id = :payment_id
                      AND provider_transaction_id IS NULL
                    RETURNING provider_transaction_id
                    """
                ),
                {
                    "transaction_id": transaction_id,
                    "payment_id": _db_uuid(self.record.payment_id),
                },
            )
        except IntegrityError as exc:
            raise CheckoutNotFound(
                "callback transaction is already bound elsewhere"
            ) from exc
        if attached.scalar_one_or_none() != transaction_id:
            raise CheckoutNotFound("callback transaction could not be attached")
        self.record = replace(
            self.record,
            provider_transaction_id=transaction_id,
        )

    async def mark_provider_status(self, provider_status: str, callback_digest: str) -> None:
        status_value = provider_status if provider_status in FAILED_STATUSES else "PENDING"
        await self.connection.execute(
            text(
                """
                UPDATE res_connect_checkout_purchases
                SET status = :status, updated_at = now()
                WHERE id = :purchase_id
                """
            ),
            {
                "status": status_value,
                "purchase_id": _db_uuid(self.record.purchase_id),
            },
        )
        await self._touch_payment(provider_status, callback_digest)
        self.record = replace(
            self.record,
            status=status_value,
            provider_status=provider_status,
            callback_count=self.record.callback_count + 1,
        )

    async def mark_delivered(
        self,
        *,
        provider_status: str,
        callback_digest: str,
        panel_uuid: str,
        subscription_url: str,
    ) -> None:
        await self.connection.execute(
            text(
                """
                UPDATE res_connect_checkout_purchases
                SET status = 'DELIVERED',
                    panel_uuid = :panel_uuid,
                    subscription_url = :subscription_url,
                    delivered_at = COALESCE(delivered_at, now()),
                    fulfillment_count = CASE
                        WHEN fulfillment_count = 0 THEN 1 ELSE fulfillment_count
                    END,
                    entitlement_generation_state = 'APPLIED',
                    updated_at = now()
                WHERE id = :purchase_id
                """
            ),
            {
                "panel_uuid": _db_uuid(panel_uuid),
                "subscription_url": subscription_url,
                "purchase_id": _db_uuid(self.record.purchase_id),
            },
        )
        await self._touch_payment(provider_status, callback_digest)
        self.record = replace(
            self.record,
            status="DELIVERED",
            provider_status=provider_status,
            panel_uuid=panel_uuid,
            subscription_url=subscription_url,
            delivered_at=self.record.delivered_at or datetime.now(UTC),
            fulfillment_count=max(1, self.record.fulfillment_count),
            callback_count=self.record.callback_count + 1,
            entitlement_generation_state="APPLIED",
        )

    async def mark_chargeback(self, callback_digest: str) -> None:
        await self.connection.execute(
            text(
                """
                UPDATE res_connect_checkout_purchases
                SET status = 'CHARGEBACKED',
                    chargeback_at = COALESCE(chargeback_at, now()),
                    entitlement_generation_state = 'REVOKED',
                    updated_at = now()
                WHERE id = :purchase_id
                """
            ),
            {"purchase_id": _db_uuid(self.record.purchase_id)},
        )
        await self._touch_payment(CHARGEBACK_STATUS, callback_digest)
        self.record = replace(
            self.record,
            status="CHARGEBACKED",
            provider_status=CHARGEBACK_STATUS,
            chargeback_at=self.record.chargeback_at or datetime.now(UTC),
            callback_count=self.record.callback_count + 1,
            entitlement_generation_state="REVOKED",
        )

    async def mark_fulfillment_blocked(self, callback_digest: str) -> None:
        await self.connection.execute(
            text(
                """
                UPDATE res_connect_checkout_purchases
                SET status = 'FULFILLMENT_BLOCKED',
                    entitlement_generation_state = 'REVOKED',
                    updated_at = now()
                WHERE id = :purchase_id
                """
            ),
            {"purchase_id": _db_uuid(self.record.purchase_id)},
        )
        await self._touch_payment(SUCCESS_STATUS, callback_digest)
        self.record = replace(
            self.record,
            status="FULFILLMENT_BLOCKED",
            provider_status=SUCCESS_STATUS,
            callback_count=self.record.callback_count + 1,
            entitlement_generation_state="REVOKED",
        )

    async def prepare_entitlement_target(
        self,
        action: str,
        effective_at: datetime,
        expiry: datetime | None,
        device_limit: int,
        status_value: str,
        marker: str,
    ) -> None:
        try:
            result = await self.connection.execute(
                text(
                """
                UPDATE res_connect_checkout_purchases
                SET entitlement_effective_at = COALESCE(entitlement_effective_at, :effective_at),
                    entitlement_target_expiry = :expiry,
                    entitlement_target_device_limit = :device_limit,
                    entitlement_target_status = :status,
                    entitlement_target_marker = :marker,
                    entitlement_generation_state = 'APPLYING',
                    entitlement_generation_action = :action,
                    updated_at = now()
                WHERE id = :purchase_id
                RETURNING entitlement_effective_at
                """
                ),
                {
                "purchase_id": _db_uuid(self.record.purchase_id),
                "action": action,
                "effective_at": effective_at,
                "expiry": expiry,
                "device_limit": device_limit,
                "status": status_value,
                "marker": marker,
                },
            )
        except IntegrityError as exc:
            raise RepositoryError("another entitlement generation is unresolved") from exc
        stored_effective_at = result.scalar_one()
        self.record = replace(
            self.record,
            entitlement_effective_at=stored_effective_at,
            entitlement_target_expiry=expiry,
            entitlement_target_device_limit=device_limit,
            entitlement_target_status=status_value,
            entitlement_target_marker=marker,
            entitlement_generation_state="APPLYING",
            entitlement_generation_action=action,
        )

class PostgresCheckoutRepository:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        trial_schema_only: bool = False,
    ) -> None:
        self.engine = engine
        self.trial_schema_only = trial_schema_only

    @classmethod
    def from_settings(cls, settings: RuntimeSettings) -> "PostgresCheckoutRepository":
        engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
        )
        return cls(
            engine,
            trial_schema_only=settings.runtime_mode == "trial_only",
        )

    @asynccontextmanager
    async def lock_identity(self, telegram_id: int) -> AsyncIterator[None]:
        if telegram_id <= 0:
            raise RepositoryError("identity lock requires a positive Telegram ID")
        connection: AsyncConnection | None = None
        transaction: Any = None
        try:
            connection = await self.engine.connect()
            transaction = await connection.begin()
            await connection.execute(text("SET LOCAL lock_timeout = '15s'"))
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(:telegram_id)"),
                {"telegram_id": telegram_id},
            )
            yield
            await transaction.commit()
        except SQLAlchemyError as exc:
            if transaction is not None and transaction.is_active:
                try:
                    await transaction.rollback()
                except SQLAlchemyError:
                    logger.exception("failed to roll back the identity-lock transaction")
            raise RepositoryError("identity lock is unavailable") from exc
        except BaseException:
            if transaction is not None and transaction.is_active:
                await transaction.rollback()
            raise
        finally:
            if connection is not None:
                await connection.close()

    async def create_checkout(self, record: CheckoutRecord) -> None:
        if record.telegram_id is None or record.telegram_id <= 0:
            raise RepositoryError("checkout is missing an authenticated Telegram ID")
        try:
            async with self.engine.begin() as connection:
                # Every reviewed writer uses this same identity lock (including
                # callbacks).  Capacity is checked and reserved by the insert
                # below in one transaction, so subscription/add-on races cannot
                # both pass before either asks Platega to collect money.
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(:telegram_id)"),
                    {"telegram_id": record.telegram_id},
                )
                capacity_result = await connection.execute(
                    text(
                        """
                        WITH latest_delivered_subscription AS (
                            SELECT extra_devices
                            FROM res_connect_checkout_purchases
                            WHERE telegram_id = :telegram_id
                              AND purchase_kind = 'SUBSCRIPTION'
                              AND status = 'DELIVERED'
                            ORDER BY
                                COALESCE(entitlement_effective_at, delivered_at, created_at) DESC,
                                id DESC
                            LIMIT 1
                        )
                        SELECT
                            EXISTS (
                                SELECT 1 FROM latest_delivered_subscription
                            ) AS has_delivered_subscription,
                            COUNT(*) FILTER (
                                WHERE purchase_kind = 'SUBSCRIPTION'
                                  AND status IN (
                                      'CREATING', 'PENDING', 'INPROGRESS',
                                      'CONFIRMED', 'FULFILLMENT_BLOCKED'
                                  )
                            ) > 0 AS has_reserved_subscription,
                            COALESCE(
                                (SELECT extra_devices FROM latest_delivered_subscription),
                                0
                            ) AS delivered_subscription_extra,
                            COALESCE(MAX(extra_devices) FILTER (
                                WHERE purchase_kind = 'SUBSCRIPTION'
                                  AND status IN (
                                      'CREATING', 'PENDING', 'INPROGRESS',
                                      'CONFIRMED', 'FULFILLMENT_BLOCKED'
                                  )
                            ), 0) AS reserved_subscription_extra,
                            COALESCE(SUM(extra_devices) FILTER (
                                WHERE purchase_kind = 'DEVICE_ADDON'
                                  AND status IN (
                                      'DELIVERED', 'CREATING', 'PENDING',
                                      'INPROGRESS', 'CONFIRMED',
                                      'FULFILLMENT_BLOCKED'
                                  )
                            ), 0) AS delivered_and_reserved_addons
                        FROM res_connect_checkout_purchases
                        WHERE telegram_id = :telegram_id
                        """
                    ),
                    {"telegram_id": record.telegram_id},
                )
                capacity = capacity_result.mappings().one()
                _ensure_device_capacity_available(
                    record,
                    has_delivered_subscription=bool(
                        capacity["has_delivered_subscription"]
                    ),
                    has_reserved_subscription=bool(
                        capacity["has_reserved_subscription"]
                    ),
                    delivered_subscription_extra=int(
                        capacity["delivered_subscription_extra"]
                    ),
                    reserved_subscription_extra=int(
                        capacity["reserved_subscription_extra"]
                    ),
                    delivered_and_reserved_addons=int(
                        capacity["delivered_and_reserved_addons"]
                    ),
                )
                await connection.execute(
                    text(
                        """
                        INSERT INTO res_connect_checkout_purchases (
                            id, token_hash, checkout_authorization_hash, support_reference,
                            stable_user_id, contact_type, contact_hash, telegram_id,
                            purchase_kind, period_days, extra_devices, amount_kopeks, status
                        ) VALUES (
                            :id, :token_hash, :checkout_authorization_hash, :support_reference,
                            :stable_user_id, :contact_type, :contact_hash, :telegram_id,
                            :purchase_kind, :period_days, :extra_devices, :amount_kopeks, 'CREATING'
                        )
                        """
                    ),
                    {
                        "id": _db_uuid(record.purchase_id),
                        "token_hash": record.token_hash,
                        "checkout_authorization_hash": record.checkout_authorization_hash,
                        "support_reference": record.support_reference,
                        "stable_user_id": record.stable_user_id,
                        "contact_type": record.contact_type,
                        "contact_hash": record.contact_hash,
                        "telegram_id": record.telegram_id,
                        "purchase_kind": record.purchase_kind,
                        "period_days": record.period_days,
                        "extra_devices": record.extra_devices,
                        "amount_kopeks": record.amount_kopeks,
                    },
                )
                await connection.execute(
                    text(
                        """
                        INSERT INTO res_connect_checkout_payments (
                            id, purchase_id, correlation_payload, provider_status
                        ) VALUES (:id, :purchase_id, :correlation_payload, 'CREATING')
                        """
                    ),
                    {
                        "id": _db_uuid(record.payment_id),
                        "purchase_id": _db_uuid(record.purchase_id),
                        "correlation_payload": record.correlation_payload,
                    },
                )
        except IntegrityError as exc:
            if record.purchase_kind == DEVICE_ADDON_PURCHASE:
                raise DeviceAddonInProgress(
                    "a device add-on is already pending for this Telegram account"
                ) from exc
            raise CheckoutAuthorizationUsed("checkout authorization was already consumed") from exc

    async def attach_provider_payment(
        self,
        purchase_id: str,
        transaction_id: str,
        provider_status: str,
    ) -> None:
        async with self.engine.begin() as connection:
            result = await connection.execute(
                text(
                    """
                    UPDATE res_connect_checkout_payments
                    SET provider_transaction_id = COALESCE(
                            provider_transaction_id, :transaction_id
                        ),
                        provider_status = CASE
                            WHEN provider_status = 'CREATING' THEN :provider_status
                            ELSE provider_status
                        END,
                        updated_at = now()
                    WHERE purchase_id = :purchase_id
                      AND (
                          provider_transaction_id IS NULL
                          OR provider_transaction_id = :transaction_id
                      )
                    RETURNING provider_transaction_id
                    """
                ),
                {
                    "transaction_id": transaction_id,
                    "provider_status": provider_status,
                    "purchase_id": _db_uuid(purchase_id),
                },
            )
            attached_transaction_id = result.scalar_one_or_none()
            if attached_transaction_id != transaction_id:
                raise RepositoryError("provider payment could not be attached")
            await connection.execute(
                text(
                    """
                    UPDATE res_connect_checkout_purchases
                    SET status = 'PENDING', updated_at = now()
                    WHERE id = :purchase_id AND status = 'CREATING'
                    """
                ),
                {"purchase_id": _db_uuid(purchase_id)},
            )

    async def mark_provider_create_failed(self, purchase_id: str) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    UPDATE res_connect_checkout_purchases
                    SET status = 'CREATE_FAILED', updated_at = now()
                    WHERE id = :purchase_id AND status = 'CREATING'
                    """
                ),
                {"purchase_id": _db_uuid(purchase_id)},
            )
            await connection.execute(
                text(
                    """
                    UPDATE res_connect_checkout_payments
                    SET provider_status = 'CREATE_FAILED', updated_at = now()
                    WHERE purchase_id = :purchase_id
                      AND provider_status = 'CREATING'
                    """
                ),
                {"purchase_id": _db_uuid(purchase_id)},
            )

    async def get_by_token_hash(self, token_hash: str) -> CheckoutRecord | None:
        async with self.engine.connect() as connection:
            result = await connection.execute(
                text(CHECKOUT_SELECT + " WHERE p.token_hash = :token_hash"),
                {"token_hash": token_hash},
            )
            row = result.mappings().one_or_none()
            return _row_to_record(row) if row is not None else None

    async def reserve_trial(
        self,
        request: TrialFulfillmentRequest,
    ) -> TrialFulfillmentRecord:
        provisional_expires_at = datetime.now(UTC) + timedelta(hours=request.duration_hours)
        try:
            async with self.engine.begin() as connection:
                await connection.execute(
                    text(
                        """
                        INSERT INTO res_connect_trial_fulfillments (
                            claim_id, telegram_id, source, duration_hours,
                            device_limit, status, provisional_expires_at, expires_at
                        ) VALUES (
                            :claim_id, :telegram_id, :source, :duration_hours,
                            :device_limit, 'PENDING', :provisional_expires_at, NULL
                        )
                        ON CONFLICT (claim_id) DO NOTHING
                        """
                    ),
                    {
                        "claim_id": _db_uuid(request.claim_id),
                        "telegram_id": request.telegram_id,
                        "source": request.source,
                        "duration_hours": request.duration_hours,
                        "device_limit": request.device_limit,
                        "provisional_expires_at": provisional_expires_at,
                    },
                )
                result = await connection.execute(
                    text(
                        """
                        SELECT claim_id, telegram_id, source, duration_hours,
                               device_limit, status, provisional_expires_at,
                               expires_at, panel_uuid,
                               subscription_url
                        FROM res_connect_trial_fulfillments
                        WHERE claim_id = :claim_id
                           OR (telegram_id = :telegram_id AND source = :source)
                        FOR UPDATE
                        """
                    ),
                    {
                        "claim_id": _db_uuid(request.claim_id),
                        "telegram_id": request.telegram_id,
                        "source": request.source,
                    },
                )
                rows = result.mappings().all()
                if len(rows) != 1:
                    raise TrialAlreadyClaimed("Telegram account already used a trial")
                record = _row_to_trial(rows[0])
                if (
                    record.claim_id != request.claim_id
                    or record.telegram_id != request.telegram_id
                    or record.source != request.source
                    or record.duration_hours != request.duration_hours
                    or record.device_limit != request.device_limit
                ):
                    raise TrialAlreadyClaimed("Telegram account already used a trial")
                return record
        except IntegrityError as exc:
            raise TrialAlreadyClaimed("Telegram account already used a trial") from exc

    async def ensure_trial_activation_expiry(
        self,
        claim_id: str,
    ) -> TrialFulfillmentRecord:
        async with self.engine.begin() as connection:
            result = await connection.execute(
                text(
                    """
                    UPDATE res_connect_trial_fulfillments
                    SET expires_at = COALESCE(
                            expires_at,
                            now() + duration_hours * interval '1 hour'
                        ),
                        updated_at = now()
                    WHERE claim_id = :claim_id AND status IN ('PENDING', 'DELIVERED')
                    RETURNING claim_id, telegram_id, source, duration_hours,
                              device_limit, status, provisional_expires_at,
                              expires_at, panel_uuid, subscription_url
                    """
                ),
                {"claim_id": _db_uuid(claim_id)},
            )
            row = result.mappings().one_or_none()
            if row is None:
                raise RepositoryError("trial activation expiry could not be persisted")
            return _row_to_trial(row)

    async def mark_trial_delivered(
        self,
        claim_id: str,
        *,
        panel_uuid: str,
        subscription_url: str,
    ) -> TrialFulfillmentRecord:
        async with self.engine.begin() as connection:
            result = await connection.execute(
                text(
                    """
                    UPDATE res_connect_trial_fulfillments
                    SET status = 'DELIVERED',
                        panel_uuid = :panel_uuid,
                        subscription_url = :subscription_url,
                        delivered_at = COALESCE(delivered_at, now()),
                        updated_at = now()
                    WHERE claim_id = :claim_id
                      AND status IN ('PENDING', 'DELIVERED')
                    RETURNING claim_id, telegram_id, source, duration_hours,
                              device_limit, status, provisional_expires_at,
                              expires_at, panel_uuid,
                              subscription_url
                    """
                ),
                {
                    "claim_id": _db_uuid(claim_id),
                    "panel_uuid": _db_uuid(panel_uuid),
                    "subscription_url": subscription_url,
                },
            )
            row = result.mappings().one_or_none()
            if row is None:
                raise RepositoryError("trial fulfillment could not be finalized")
            return _row_to_trial(row)

    async def mark_trial_blocked(self, claim_id: str) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    UPDATE res_connect_trial_fulfillments
                    SET status = 'BLOCKED', updated_at = now()
                    WHERE claim_id = :claim_id AND status = 'PENDING'
                    """
                ),
                {"claim_id": _db_uuid(claim_id)},
            )

    @asynccontextmanager
    async def lock_for_callback(
        self,
        transaction_id: str,
        correlation_payload: str,
    ) -> AsyncIterator[PostgresLockedCheckout]:
        connection = await self.engine.connect()
        transaction = await connection.begin()
        try:
            result = await connection.execute(
                text(
                    CHECKOUT_SELECT
                    + """
                    WHERE pay.provider_transaction_id = :transaction_id
                       OR pay.correlation_payload = :correlation_payload
                    FOR UPDATE OF p, pay
                    """
                ),
                {
                    "transaction_id": transaction_id,
                    "correlation_payload": correlation_payload,
                },
            )
            rows = result.mappings().all()
            if len(rows) != 1:
                raise CheckoutNotFound("callback does not resolve to exactly one checkout")
            record = _row_to_record(rows[0])
            if record.correlation_payload != correlation_payload:
                raise CheckoutNotFound("callback identifiers do not match one checkout")
            if (
                record.provider_transaction_id is not None
                and record.provider_transaction_id != transaction_id
            ):
                raise CheckoutNotFound("callback identifiers do not match one checkout")
            if record.telegram_id is not None:
                # Separate payments for one Telegram identity own different
                # checkout rows. Serialize their Remnawave writes as well so
                # concurrent add-ons cannot both derive the same device limit.
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(:telegram_id)"),
                    {"telegram_id": record.telegram_id},
                )
                # The first SELECT may have waited on another callback's row
                # lock before it obtained this identity lock. Refresh the
                # aggregate ledger after serialization so the target cannot be
                # derived from a stale pre-lock snapshot.
                refreshed = await connection.execute(
                    text(
                        CHECKOUT_SELECT
                        + """
                        WHERE p.id = :purchase_id
                        FOR UPDATE OF p, pay
                        """
                    ),
                    {"purchase_id": _db_uuid(record.purchase_id)},
                )
                refreshed_row = refreshed.mappings().one_or_none()
                if refreshed_row is None:
                    raise CheckoutNotFound("callback checkout disappeared while locking")
                record = _row_to_record(refreshed_row)
            locked = PostgresLockedCheckout(connection, record)
            yield locked
            await transaction.commit()
        except BaseException:
            if transaction.is_active:
                await transaction.rollback()
            raise
        finally:
            await connection.close()

    async def healthcheck(self) -> bool:
        try:
            async with self.engine.connect() as connection:
                if self.trial_schema_only:
                    statement = """
                        SELECT
                            (
                                SELECT count(*) = 1
                                FROM res_connect_trial_schema_contract
                            )
                            AND EXISTS (
                                SELECT 1
                                FROM res_connect_trial_schema_contract
                                WHERE singleton IS TRUE
                                  AND schema_version = :schema_version
                                  AND contract_sha256 = :contract_sha256
                            )
                            AND current_user = 'res_connect_trial_runtime'
                            AND has_table_privilege(
                                current_user,
                                'public.res_connect_trial_fulfillments',
                                'SELECT'
                            )
                            AND has_table_privilege(
                                current_user,
                                'public.res_connect_trial_fulfillments',
                                'INSERT'
                            )
                            AND has_table_privilege(
                                current_user,
                                'public.res_connect_trial_fulfillments',
                                'UPDATE'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_trial_fulfillments',
                                'DELETE'
                            )
                            AND has_table_privilege(
                                current_user,
                                'public.res_connect_trial_schema_contract',
                                'SELECT'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_purchases',
                                'SELECT'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_purchases',
                                'INSERT'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_purchases',
                                'UPDATE'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_payments',
                                'SELECT'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_payments',
                                'INSERT'
                            )
                            AND NOT has_table_privilege(
                                current_user,
                                'public.res_connect_checkout_payments',
                                'UPDATE'
                            )
                        """
                    schema_version = TRIAL_SCHEMA_VERSION
                    contract_sha256 = TRIAL_SCHEMA_CONTRACT_SHA256
                else:
                    statement = """
                        SELECT
                            (
                                SELECT count(*) = 1
                                FROM res_connect_checkout_schema_contract
                            )
                            AND EXISTS (
                                SELECT 1
                                FROM res_connect_checkout_schema_contract
                                WHERE singleton IS TRUE
                                  AND schema_version = :schema_version
                                  AND contract_sha256 = :contract_sha256
                            )
                        """
                    schema_version = CHECKOUT_SCHEMA_VERSION
                    contract_sha256 = CHECKOUT_SCHEMA_CONTRACT_SHA256
                result = await connection.execute(
                    text(statement),
                    {
                        "schema_version": schema_version,
                        "contract_sha256": contract_sha256,
                    },
                )
                return bool(result.scalar_one())
        except Exception:
            return False


class PlategaClient:
    def __init__(self, settings: RuntimeSettings) -> None:
        self.settings = settings
        self.headers = {
            "X-MerchantId": settings.platega_merchant_id,
            "X-Secret": settings.platega_secret,
            "Content-Type": "application/json",
        }
        self.timeout = httpx.Timeout(20.0, connect=5.0)

    async def create_payment(
        self,
        *,
        amount_kopeks: int,
        payment_method: int,
        correlation_payload: str,
        stable_user_id: str,
        return_url: str,
        failed_url: str,
    ) -> ProviderPayment:
        if amount_kopeks <= 0 or amount_kopeks % 100 != 0:
            raise ProviderError("Platega requires a positive whole-ruble amount")
        body = {
            "paymentMethod": payment_method,
            "paymentDetails": {
                "amount": amount_kopeks // 100,
                "currency": "RUB",
            },
            "description": "RES Connect VPN",
            "return": return_url,
            "failedUrl": failed_url,
            "payload": correlation_payload,
            # Platega's current contract requires both metadata fields for
            # merchant anti-fraud checks. The opaque stable identifier is used
            # for both, so no email, username, or Telegram ID is disclosed.
            "metadata": {"userId": stable_user_id, "userName": stable_user_id},
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.post(
                    f"{self.settings.platega_base_url}/transaction/process",
                    headers=self.headers,
                    json=body,
                )
        except httpx.RequestError as exc:
            # Platega allocates the transaction ID server-side and exposes no
            # documented create idempotency key.  A transport failure can
            # therefore happen after the provider accepted this POST.  Never
            # release the local reservation or issue an implicit second POST.
            raise ProviderCreateOutcomeUnknown(
                "Platega create outcome is unknown"
            ) from exc
        if response.status_code >= 400:
            logger.warning(
                "Platega create request rejected: status=%s detail=%s",
                response.status_code,
                _safe_provider_error_detail(response),
            )
            if response.status_code in {400, 401}:
                # These are the two documented create rejections.  Unlike a
                # timeout/5xx, their returned contract says no usable payment
                # was created, so the local reservation may be released.
                raise ProviderCreateRejected("Platega create request was rejected")
            raise ProviderCreateOutcomeUnknown("Platega create outcome is unknown")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderCreateOutcomeUnknown(
                "Platega create response is not JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderCreateOutcomeUnknown(
                "Platega create response has an invalid shape"
            )
        transaction_id = str(payload.get("transactionId") or payload.get("id") or "").strip()
        redirect_url = str(payload.get("redirect") or payload.get("url") or "").strip()
        if (
            PROVIDER_ID_PATTERN.fullmatch(transaction_id) is None
            or not _safe_redirect_url(redirect_url)
        ):
            raise ProviderCreateOutcomeUnknown(
                "Platega create response is missing safe identifiers"
            )
        return ProviderPayment(transaction_id=transaction_id, redirect_url=redirect_url)

    async def get_transaction(self, transaction_id: str) -> dict[str, Any]:
        safe_id = quote(transaction_id, safe="")
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.get(
                    f"{self.settings.platega_base_url}/transaction/{safe_id}",
                    headers=self.headers,
                )
        except httpx.RequestError as exc:
            raise ProviderError("Platega verification request is unavailable") from exc
        if response.status_code >= 400:
            raise ProviderError("Platega verification request failed")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError("Platega verification response is not JSON") from exc
        if not isinstance(payload, dict):
            raise ProviderError("Platega verification response has an invalid shape")
        response = payload.get("response", payload)
        if not isinstance(response, dict):
            raise ProviderError("Platega verification response has an invalid shape")
        return response


def _safe_redirect_url(value: str) -> bool:
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.hostname is not None
        and parsed.username is None
        and parsed.password is None
    )


def _unwrap_response(payload: dict[str, Any]) -> Any:
    return payload.get("response", payload)


def _squad_uuid(item: object) -> str:
    if isinstance(item, str):
        return item.lower()
    if isinstance(item, dict):
        return str(item.get("uuid") or "").lower()
    return ""


def _squad_name(item: object) -> str:
    return str(item.get("name") or "") if isinstance(item, dict) else ""


class RemnawaveCreateOnlyClient:
    """The narrowly-scoped Remnawave writer used by the public checkout.

    It may create a commercial user or renew exactly one already checkout-owned
    commercial user with the authenticated Telegram ID. No arbitrary user
    update, deletion, or lookup by email is exposed to callers.
    """

    def __init__(self, settings: RuntimeSettings) -> None:
        self.settings = settings
        self.headers = {
            "X-Api-Key": settings.remnawave_api_key,
            "Authorization": f"Bearer {settings.remnawave_api_key}",
            "Content-Type": "application/json",
        }
        self.timeout = httpx.Timeout(20.0, connect=5.0)

    def _ownership_marker(self, checkout: CheckoutRecord) -> str:
        message = f"v1:{checkout.purchase_id}:{checkout.stable_user_id}".encode()
        digest = hmac.new(
            self.settings.ownership_secret.encode(),
            message,
            hashlib.sha256,
        ).hexdigest()
        return f"res-connect-checkout:{digest}"

    def _trial_ownership_marker(self, trial: TrialFulfillmentRecord) -> str:
        # ONBOARDING uses a new marker generation so a paid identity that a
        # pre-fix worker partially rewrote with the legacy v1 trial marker can
        # never be mistaken for a post-fix ambiguous CREATE. PROMO retains v1
        # so already-pending promo grants remain safely reconcilable; PROMO is
        # also the only source allowed to adopt an expired paid identity.
        marker_version = "v2:onboarding" if trial.source == "ONBOARDING" else "v1"
        message = (
            f"{marker_version}:{trial.claim_id}:telegram:{trial.telegram_id}"
        ).encode()
        digest = hmac.new(
            self.settings.ownership_secret.encode(),
            message,
            hashlib.sha256,
        ).hexdigest()
        return f"res-connect-trial:{digest}"

    @staticmethod
    def _verified_update_username(raw_user: object, *, context: str) -> str:
        """Return the exact username from a verified Remnawave user read."""

        if not isinstance(raw_user, Mapping):
            raise CommercialPolicyError(f"the {context} user has an invalid shape")
        username = raw_user.get("username")
        if (
            not isinstance(username, str)
            or not username
            or username != username.strip()
        ):
            raise CommercialPolicyError(
                f"the {context} user has no valid update username"
            )
        return username

    def _addon_ownership_marker(
        self,
        checkout: CheckoutRecord,
        *,
        revoked: bool = False,
    ) -> str:
        message = f"v1:addon:{checkout.purchase_id}:{checkout.stable_user_id}".encode()
        digest = hmac.new(
            self.settings.ownership_secret.encode(),
            message,
            hashlib.sha256,
        ).hexdigest()
        kind = "addon-revoked" if revoked else "addon"
        return f"res-connect-{kind}:{digest}"

    def _entitlement_marker(
        self,
        entitlement_ids: tuple[str, ...],
        *,
        expiry: datetime | None,
        device_limit: int,
        status_value: str,
    ) -> str:
        canonical = "|".join((
            ",".join(sorted(entitlement_ids)),
            expiry.isoformat() if expiry is not None else "none",
            str(device_limit),
            status_value,
        ))
        digest = hmac.new(
            self.settings.ownership_secret.encode(), canonical.encode(), hashlib.sha256
        ).hexdigest()
        return f"res-connect-entitlements:{digest}"

    def entitlement_target(
        self,
        checkout: CheckoutRecord,
        *,
        include_current: bool,
    ) -> tuple[datetime | None, int, str, str]:
        effective_at = checkout.entitlement_effective_at or datetime.now(UTC)
        rows = [tuple(row) for row in checkout.entitlement_rows]
        if include_current:
            rows.append((
                checkout.purchase_id,
                checkout.purchase_kind,
                checkout.period_days,
                checkout.extra_devices,
                effective_at,
            ))
        subscriptions = sorted(
            (row for row in rows if row[1] == SUBSCRIPTION_PURCHASE),
            key=lambda row: (row[4], row[0]),
        )
        cursor: datetime | None = None
        for row in subscriptions:
            row_time = row[4]
            if not isinstance(row_time, datetime):
                raise CommercialPolicyError("entitlement ledger timestamp is invalid")
            if row_time.tzinfo is None:
                row_time = row_time.replace(tzinfo=UTC)
            cursor = max(cursor or row_time, row_time) + timedelta(days=int(row[2]))
        latest_base = INCLUDED_DEVICE_LIMIT + int(subscriptions[-1][3]) if subscriptions else INCLUDED_DEVICE_LIMIT
        addon_total = sum(int(row[3]) for row in rows if row[1] == DEVICE_ADDON_PURCHASE)
        limit = latest_base + addon_total
        if limit > INCLUDED_DEVICE_LIMIT + MAX_EXTRA_DEVICES:
            raise CommercialPolicyError("entitlement device limit exceeds the product maximum")
        status_value = (
            "ACTIVE"
            if subscriptions and cursor is not None and cursor > datetime.now(UTC)
            else "DISABLED"
        )
        ids = tuple(str(row[0]) for row in rows)
        marker = self._entitlement_marker(
            ids, expiry=cursor, device_limit=limit, status_value=status_value
        )
        return cursor, limit, status_value, marker

    async def apply_entitlement_target(
        self,
        checkout: CheckoutRecord,
    ) -> CreatedPanelUser | None:
        expiry = checkout.entitlement_target_expiry
        limit = checkout.entitlement_target_device_limit
        status_value = checkout.entitlement_target_status
        marker = checkout.entitlement_target_marker
        if (
            checkout.telegram_id is None
            or limit is None
            or status_value not in {"ACTIVE", "DISABLED"}
            or marker is None
            or ENTITLEMENT_MARKER_PATTERN.fullmatch(marker) is None
            or (status_value == "ACTIVE" and expiry is None)
            or checkout.entitlement_generation_action not in {"CONFIRM", "CHARGEBACK"}
        ):
            raise CommercialPolicyError("entitlement target is incomplete")
        entitlement_ids = tuple(str(row[0]) for row in checkout.entitlement_rows)
        if checkout.entitlement_generation_action == "CONFIRM":
            entitlement_ids += (checkout.purchase_id,)
        expected_marker = self._entitlement_marker(
            entitlement_ids,
            expiry=expiry,
            device_limit=limit,
            status_value=status_value,
        )
        if not hmac.compare_digest(marker, expected_marker):
            raise CommercialPolicyError("entitlement target marker is not authoritative")
        protected_uuid = await self._verified_squad_boundary()
        matches = await self._users_by_telegram_id(checkout.telegram_id)
        if len(matches) > 1:
            raise CommercialPolicyError("Telegram ID resolves to multiple panel users")
        if not matches:
            if status_value == "DISABLED":
                return None
            assert expiry is not None
            username = f"rc_{checkout.purchase_id.replace('-', '')}"
            adopted_after_ambiguous_create = False
            try:
                created_response = await self._post_new_user({
                    "username": username,
                    "status": "ACTIVE",
                    "expireAt": expiry.isoformat(),
                    "trafficLimitBytes": 0,
                    "trafficLimitStrategy": "NO_RESET",
                    "hwidDeviceLimit": limit,
                    "description": marker,
                    "tag": self.settings.commercial_tag,
                    "activeInternalSquads": list(self.settings.commercial_squad_uuids),
                    "telegramId": checkout.telegram_id,
                })
                created_raw = _unwrap_response(created_response)
            except CommercialCreateConflict:
                adopted_after_ambiguous_create = True
                existing_response = await self._get_json(
                    f"/api/users/by-username/{quote(username, safe='')}",
                    allow_not_found=True,
                )
                if existing_response is None:
                    raise CommercialPanelUnavailable(
                        "Remnawave create conflict is not yet observable"
                    )
                created_raw = _unwrap_response(existing_response)
            created = self._validate_owned_user(
                created_raw,
                username=username,
                ownership_marker=marker,
                protected_uuid=protected_uuid,
                telegram_id=checkout.telegram_id,
            )
            refreshed_response = await self._get_json(
                f"/api/users/{quote(created.uuid, safe='')}"
            )
            assert refreshed_response is not None
            refreshed = _unwrap_response(refreshed_response)
            verified = self._validate_owned_user(
                refreshed,
                username=username,
                ownership_marker=marker,
                protected_uuid=protected_uuid,
                telegram_id=checkout.telegram_id,
            )
            if verified.uuid != created.uuid:
                raise CommercialPanelUnavailable("entitlement user identity changed after create")
            if not isinstance(refreshed, dict):
                raise CommercialPanelUnavailable("entitlement verification returned an invalid shape")
            try:
                refreshed_limit = int(refreshed.get("hwidDeviceLimit"))
                refreshed_expiry = datetime.fromisoformat(
                    str(refreshed.get("expireAt") or refreshed.get("expiresAt")).replace("Z", "+00:00")
                )
            except (TypeError, ValueError) as exc:
                raise CommercialPanelUnavailable("entitlement create was not durably applied") from exc
            if (
                refreshed_expiry.tzinfo is None
                or abs((refreshed_expiry.astimezone(UTC) - expiry).total_seconds()) > 2
                or refreshed_limit != limit
                or str(refreshed.get("status") or "").upper() != "ACTIVE"
            ):
                raise CommercialPanelUnavailable("entitlement create was not durably applied")
            return replace(
                verified,
                adopted_after_ambiguous_create=adopted_after_ambiguous_create,
                expires_at=expiry,
            )

        current = matches[0]
        preserves_newer_trial = (
            checkout.entitlement_generation_action == "CHARGEBACK"
            or (
                checkout.entitlement_generation_action == "CONFIRM"
                and checkout.purchase_kind == DEVICE_ADDON_PURCHASE
            )
        )
        if preserves_newer_trial:
            preserved_trial = self._newer_trial_preserved_from_paid_ledger_mutation(
                current,
                protected_uuid=protected_uuid,
                telegram_id=checkout.telegram_id,
            )
            if preserved_trial is not None:
                # The trial marker represents a newer entitlement outside the
                # paid ledger mutation. The caller still finalizes the older
                # purchase state, but must not overwrite this exact trial.
                return preserved_trial
        existing = self._validate_renewable_user(
            current,
            protected_uuid=protected_uuid,
            telegram_id=checkout.telegram_id,
        )
        update_username = self._verified_update_username(current, context="entitlement")
        body: dict[str, Any] = {
            "username": update_username,
            "status": status_value,
            "hwidDeviceLimit": limit,
            "description": marker,
        }
        if expiry is not None:
            body["expireAt"] = expiry.isoformat()
        if status_value == "ACTIVE":
            body["activeInternalSquads"] = list(self.settings.commercial_squad_uuids)
        await self._renew_owned_user(body)
        refreshed_response = await self._get_json(f"/api/users/{quote(existing.uuid, safe='')}")
        assert refreshed_response is not None
        refreshed = _unwrap_response(refreshed_response)
        if not isinstance(refreshed, dict):
            raise CommercialPanelUnavailable("entitlement verification returned an invalid shape")
        refreshed_squads = {
            _squad_uuid(item)
            for item in (refreshed.get("activeInternalSquads") or [])
            if _squad_uuid(item)
        }
        try:
            refreshed_limit = int(refreshed.get("hwidDeviceLimit"))
        except (TypeError, ValueError) as exc:
            raise CommercialPanelUnavailable("entitlement limit was not durably applied") from exc
        if (
            str(refreshed.get("description") or "") != marker
            or str(refreshed.get("status") or "").upper() != status_value
            or refreshed_limit != limit
            or str(refreshed.get("telegramId") or "") != str(checkout.telegram_id)
            or str(refreshed.get("tag") or "") != self.settings.commercial_tag
            or refreshed_squads != set(self.settings.commercial_squad_uuids)
            or str(refreshed.get("username") or "") != update_username
        ):
            raise CommercialPanelUnavailable("entitlement target was not durably applied")
        if expiry is not None:
            raw_expiry = refreshed.get("expireAt") or refreshed.get("expiresAt")
            try:
                refreshed_expiry = datetime.fromisoformat(str(raw_expiry).replace("Z", "+00:00"))
            except ValueError as exc:
                raise CommercialPanelUnavailable("entitlement expiry was not durably applied") from exc
            if refreshed_expiry.tzinfo is None or abs((refreshed_expiry.astimezone(UTC) - expiry).total_seconds()) > 2:
                raise CommercialPanelUnavailable("entitlement expiry was not durably applied")
        return CreatedPanelUser(existing.uuid, existing.subscription_url, expires_at=expiry)

    async def _get_json(self, path: str, *, allow_not_found: bool = False) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.get(
                    f"{self.settings.remnawave_base_url}{path}",
                    headers=self.headers,
                )
        except httpx.RequestError as exc:
            raise CommercialPanelUnavailable("Remnawave safety read is unavailable") from exc
        if allow_not_found and response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise CommercialPanelUnavailable("Remnawave safety read is unavailable")
        try:
            parsed = response.json()
        except ValueError as exc:
            raise CommercialPanelUnavailable(
                "Remnawave safety read returned invalid JSON"
            ) from exc
        if not isinstance(parsed, dict):
            raise CommercialPanelUnavailable(
                "Remnawave safety read returned an invalid shape"
            )
        return parsed

    async def _post_new_user(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.post(
                    f"{self.settings.remnawave_base_url}/api/users",
                    headers=self.headers,
                    json=body,
                )
        except httpx.RequestError as exc:
            raise CommercialPanelUnavailable(
                "Remnawave create-only request is unavailable"
            ) from exc
        if response.status_code == 409:
            raise CommercialCreateConflict("Remnawave create must be reconciled")
        if response.status_code >= 400:
            raise CommercialPanelUnavailable(
                "Remnawave create-only request is unavailable"
            )
        try:
            parsed = response.json()
        except ValueError as exc:
            raise CommercialPanelUnavailable(
                "Remnawave create response returned invalid JSON"
            ) from exc
        if not isinstance(parsed, dict):
            raise CommercialPanelUnavailable(
                "Remnawave create response returned an invalid shape"
            )
        return parsed

    async def _renew_owned_user(self, body: dict[str, Any]) -> dict[str, Any]:
        """Apply one deterministic renewal patch to an already verified user."""
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            ) as client:
                response = await client.patch(
                    f"{self.settings.remnawave_base_url}/api/users",
                    headers=self.headers,
                    json=body,
                )
        except httpx.RequestError as exc:
            raise CommercialPanelUnavailable("Remnawave renewal request is unavailable") from exc
        if response.status_code >= 400:
            raise CommercialPanelUnavailable("Remnawave renewal request is unavailable")
        try:
            parsed = response.json()
        except ValueError as exc:
            raise CommercialPanelUnavailable("Remnawave renewal response returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise CommercialPanelUnavailable("Remnawave renewal response returned an invalid shape")
        return parsed

    async def revoke_commercial_user(self, checkout: CheckoutRecord) -> None:
        """Disable only the entitlement still owned by this exact payment."""

        if not checkout.panel_uuid or checkout.telegram_id is None:
            return
        current_response = await self._get_json(
            f"/api/users/{quote(checkout.panel_uuid, safe='')}",
            allow_not_found=True,
        )
        if current_response is None:
            return
        current = _unwrap_response(current_response)
        if not isinstance(current, dict):
            raise CommercialPolicyError("Remnawave chargeback user has an invalid shape")
        expected_marker = self._ownership_marker(checkout)
        # A later successful renewal replaces the marker. In that case this old
        # chargeback must not revoke the newer paid entitlement.
        if str(current.get("description") or "") != expected_marker:
            return
        if str(current.get("telegramId") or "") != str(checkout.telegram_id):
            raise CommercialPolicyError("Remnawave chargeback identity does not match")
        if str(current.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError("Remnawave chargeback user is outside the commercial tag")
        update_username = self._verified_update_username(
            current,
            context="chargeback",
        )
        await self._renew_owned_user(
            {
                "username": update_username,
                "status": "DISABLED",
                "description": expected_marker,
            }
        )

    async def _verified_squad_boundary(self) -> str:
        response = await self._get_json("/api/internal-squads")
        assert response is not None
        body = _unwrap_response(response)
        squads = body.get("internalSquads") if isinstance(body, dict) else None
        if not isinstance(squads, list):
            raise CommercialPolicyError("internal squad inventory is unavailable")

        protected_by_name = [
            item
            for item in squads
            if _squad_name(item).strip().casefold() == PROTECTED_SQUAD_NAME
        ]
        protected_by_uuid = [
            item
            for item in squads
            if _squad_uuid(item) == self.settings.protected_squad_uuid
        ]
        if len(protected_by_name) != 1 or len(protected_by_uuid) != 1:
            raise CommercialPolicyError("the old-users protection marker is not unique")
        protected_uuid = _squad_uuid(protected_by_name[0])
        if (
            protected_uuid != self.settings.protected_squad_uuid
            or _squad_name(protected_by_uuid[0]).strip().casefold()
            != PROTECTED_SQUAD_NAME
        ):
            raise CommercialPolicyError(
                "the old-users name does not match the pinned protected UUID"
            )

        inventory = {_squad_uuid(item): _squad_name(item) for item in squads if _squad_uuid(item)}
        for squad_uuid in self.settings.commercial_squad_uuids:
            if squad_uuid not in inventory:
                raise CommercialPolicyError("a commercial squad is absent from the panel inventory")
            if (
                squad_uuid == protected_uuid
                or inventory[squad_uuid].strip().casefold() == PROTECTED_SQUAD_NAME
            ):
                raise CommercialPolicyError("old-users cannot be a commercial checkout squad")
        if self.settings.trial_squad_uuid:
            trial_squad_uuid = self.settings.trial_squad_uuid
            if not trial_squad_uuid or trial_squad_uuid not in inventory:
                raise CommercialPolicyError("the trial squad is absent from the panel inventory")
            if (
                trial_squad_uuid == protected_uuid
                or trial_squad_uuid in self.settings.commercial_squad_uuids
                or inventory[trial_squad_uuid].strip().casefold() == PROTECTED_SQUAD_NAME
            ):
                raise CommercialPolicyError("the trial squad overlaps a protected squad boundary")
        return protected_uuid

    def _validate_owned_user(
        self,
        raw_user: object,
        *,
        username: str,
        ownership_marker: str,
        protected_uuid: str,
        telegram_id: int,
    ) -> CreatedPanelUser:
        if not isinstance(raw_user, dict):
            raise CommercialPolicyError("Remnawave user response has an invalid shape")
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError("Remnawave user squads have an invalid shape")
        active_uuids = {_squad_uuid(item) for item in active_squads if _squad_uuid(item)}
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError("a protected old-users identity was encountered")
        if active_uuids != set(self.settings.commercial_squad_uuids):
            raise CommercialPolicyError("the created user does not have the exact commercial squads")
        if str(raw_user.get("username") or "") != username:
            raise CommercialPolicyError("the created username does not match the checkout identity")
        if str(raw_user.get("description") or "") != ownership_marker:
            raise CommercialPolicyError("the user is not owned by this checkout")
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError("the created user does not have the commercial tag")
        if str(raw_user.get("telegramId") or "") != str(telegram_id):
            raise CommercialPolicyError("the created user does not have the authenticated Telegram ID")
        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError("the created user is missing a safe subscription URL")
        return CreatedPanelUser(uuid=panel_uuid, subscription_url=subscription_url)

    def _validate_trial_user(
        self,
        raw_user: object,
        *,
        trial: TrialFulfillmentRecord,
        username: str,
        ownership_marker: str,
        protected_uuid: str,
        allowed_status_expiries: tuple[tuple[str, datetime], ...],
    ) -> CreatedPanelUser:
        if not isinstance(raw_user, dict):
            raise CommercialPolicyError("Remnawave trial user response has an invalid shape")
        trial_squad_uuid = self.settings.trial_squad_uuid
        if not self.settings.trials_enabled or not trial_squad_uuid:
            raise CommercialPolicyError("trial provisioning is disabled")
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError("Remnawave trial user squads have an invalid shape")
        active_uuids = {_squad_uuid(item) for item in active_squads if _squad_uuid(item)}
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError("a protected old-users identity was encountered")
        if active_uuids != {trial_squad_uuid}:
            raise CommercialPolicyError("the trial user does not have the exact trial squad")
        if str(raw_user.get("username") or "") != username:
            raise CommercialPolicyError("the trial username does not match the claim")
        if str(raw_user.get("description") or "") != ownership_marker:
            raise CommercialPolicyError("the trial user is not owned by this claim")
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError("the trial user does not have the RES Connect tag")
        if str(raw_user.get("telegramId") or "") != str(trial.telegram_id):
            raise CommercialPolicyError("the trial user does not match the Telegram identity")
        remote_status = str(raw_user.get("status") or "").upper()
        if remote_status not in {"ACTIVE", "DISABLED"}:
            raise CommercialPolicyError("the trial user has an invalid activation status")
        try:
            device_limit = int(raw_user.get("hwidDeviceLimit"))
        except (TypeError, ValueError) as exc:
            raise CommercialPolicyError("the trial user has an invalid device limit") from exc
        if device_limit != trial.device_limit:
            raise CommercialPolicyError("the trial device limit does not match the claim")
        raw_expiry = raw_user.get("expireAt") or raw_user.get("expiresAt")
        if not isinstance(raw_expiry, str):
            raise CommercialPolicyError("the trial user is missing an expiry date")
        try:
            remote_expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CommercialPolicyError("the trial user has an invalid expiry date") from exc
        if remote_expiry.tzinfo is None:
            raise CommercialPolicyError("the trial user expiry date has no timezone")
        remote_expiry = remote_expiry.astimezone(UTC)
        if not any(
            remote_status == expected_status
            and abs((remote_expiry - expected_expiry.astimezone(UTC)).total_seconds()) <= 2
            for expected_status, expected_expiry in allowed_status_expiries
        ):
            raise CommercialPolicyError(
                "the trial activation state does not match the owned claim"
            )
        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError("the trial user is missing a safe subscription URL")
        return CreatedPanelUser(
            uuid=panel_uuid,
            subscription_url=subscription_url,
            expires_at=remote_expiry,
        )

    def _validate_expired_paid_trial_adoption_candidate(
        self,
        raw_user: object,
        *,
        trial: TrialFulfillmentRecord,
        protected_uuid: str,
    ) -> tuple[CreatedPanelUser, str]:
        """Prove that one expired checkout-owned account is safe to reuse.

        The trial sink deliberately does not trust the main application's
        local mappings.  Adoption is allowed only from the cryptographic
        ownership state previously written by this checkout runtime.
        """

        if not isinstance(raw_user, dict):
            raise CommercialPolicyError(
                "expired paid trial candidate has an invalid shape"
            )
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError(
                "expired paid trial candidate squads have an invalid shape"
            )
        active_uuids = {
            _squad_uuid(item) for item in active_squads if _squad_uuid(item)
        }
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError(
                "a protected old-users identity was encountered"
            )
        if active_uuids != set(self.settings.commercial_squad_uuids):
            raise CommercialPolicyError(
                "expired paid trial adoption requires the exact commercial squads"
            )
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError(
                "expired paid trial candidate is not RES Connect managed"
            )
        if str(raw_user.get("telegramId") or "") != str(trial.telegram_id):
            raise CommercialPolicyError(
                "expired paid trial candidate does not match the Telegram identity"
            )
        marker = str(raw_user.get("description") or "")
        if EXPIRED_PAID_OWNERSHIP_MARKER_PATTERN.fullmatch(marker) is None:
            raise CommercialPolicyError(
                "expired paid trial candidate is not checkout-owned"
            )
        remote_status = str(raw_user.get("status") or "").upper()
        if remote_status not in {"DISABLED", "EXPIRED"}:
            raise CommercialPolicyError(
                "only a disabled or expired paid account can receive a trial"
            )
        raw_expiry = raw_user.get("expireAt") or raw_user.get("expiresAt")
        if (
            not isinstance(raw_expiry, str)
            or not raw_expiry
            or raw_expiry != raw_expiry.strip()
        ):
            raise CommercialPolicyError(
                "expired paid trial candidate has no canonical expiry"
            )
        try:
            expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CommercialPolicyError(
                "expired paid trial candidate has an invalid expiry"
            ) from exc
        if expiry.tzinfo is None:
            raise CommercialPolicyError(
                "expired paid trial candidate expiry has no timezone"
            )
        expiry = expiry.astimezone(UTC)
        if expiry > datetime.now(UTC):
            raise CommercialPolicyError(
                "an unexpired paid account cannot receive a trial"
            )
        username = self._verified_update_username(
            raw_user,
            context="expired paid trial adoption",
        )
        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError(
                "expired paid trial candidate is missing a safe subscription URL"
            )
        return (
            CreatedPanelUser(
                uuid=panel_uuid,
                subscription_url=subscription_url,
                expires_at=expiry,
            ),
            username,
        )

    def _newer_trial_preserved_from_paid_ledger_mutation(
        self,
        raw_user: object,
        *,
        protected_uuid: str,
        telegram_id: int,
    ) -> CreatedPanelUser | None:
        """Preserve a newer exact trial from an older paid-ledger mutation."""

        if not isinstance(raw_user, dict):
            raise CommercialPolicyError(
                "paid-ledger mutation user has an invalid shape"
            )
        marker = str(raw_user.get("description") or "")
        trial_squad_uuid = self.settings.trial_squad_uuid
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError(
                "paid-ledger mutation trial squads have an invalid shape"
            )
        active_uuids = {
            _squad_uuid(item) for item in active_squads if _squad_uuid(item)
        }
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        marker_is_trial = TRIAL_OWNERSHIP_MARKER_PATTERN.fullmatch(marker) is not None
        if not marker_is_trial:
            # A subscription conversion may legitimately read a trial squad,
            # but an older paid-ledger mutation must never interpret that
            # transitional shape as commercial. Only the exact trial marker
            # is a preservation proof; every other marker fails closed.
            if trial_squad_uuid and trial_squad_uuid in active_uuids:
                raise CommercialPolicyError(
                    "paid-ledger mutation encountered a trial squad without a trial marker"
                )
            return None
        if not trial_squad_uuid:
            raise CommercialPolicyError(
                "a trial marker is present while the trial boundary is unavailable"
            )
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError(
                "a protected old-users identity was encountered"
            )
        if active_uuids != {trial_squad_uuid}:
            raise CommercialPolicyError(
                "paid-ledger mutation trial preservation requires the exact trial squad"
            )
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError(
                "paid-ledger mutation trial preservation requires the RES Connect tag"
            )
        if str(raw_user.get("telegramId") or "") != str(telegram_id):
            raise CommercialPolicyError(
                "paid-ledger mutation trial preservation identity does not match"
            )
        if str(raw_user.get("status") or "").upper() not in {"ACTIVE", "DISABLED"}:
            raise CommercialPolicyError(
                "paid-ledger mutation trial preservation has an invalid status"
            )
        self._verified_update_username(raw_user, context="paid-ledger trial")
        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError(
                "paid-ledger trial preservation is missing a safe subscription URL"
            )
        return CreatedPanelUser(panel_uuid, subscription_url)

    async def _adopt_expired_paid_user_as_disabled_trial(
        self,
        raw_user: object,
        *,
        trial: TrialFulfillmentRecord,
        protected_uuid: str,
        ownership_marker: str,
    ) -> CreatedPanelUser:
        if trial.source != "PROMO":
            raise CommercialPolicyError(
                "expired paid adoption is restricted to a promo trial"
            )
        candidate, username = self._validate_expired_paid_trial_adoption_candidate(
            raw_user,
            trial=trial,
            protected_uuid=protected_uuid,
        )
        # Keep the account unusable until the activation expiry has been
        # persisted in the one-time trial ledger.  This absolute patch is safe
        # to repeat after an ambiguous Remnawave response.
        await self._renew_owned_user(
            {
                "username": username,
                "status": "DISABLED",
                "expireAt": trial.provisional_expires_at.isoformat(),
                "trafficLimitBytes": 0,
                "trafficLimitStrategy": "NO_RESET",
                "hwidDeviceLimit": trial.device_limit,
                "description": ownership_marker,
                "tag": self.settings.commercial_tag,
                "activeInternalSquads": [self.settings.trial_squad_uuid],
            }
        )
        refreshed_response = await self._get_json(
            f"/api/users/{quote(candidate.uuid, safe='')}"
        )
        assert refreshed_response is not None
        adopted = self._validate_trial_user(
            _unwrap_response(refreshed_response),
            trial=trial,
            username=username,
            ownership_marker=ownership_marker,
            protected_uuid=protected_uuid,
            allowed_status_expiries=(("DISABLED", trial.provisional_expires_at),),
        )
        if adopted.uuid != candidate.uuid:
            raise CommercialPolicyError(
                "expired paid trial UUID changed during adoption"
            )
        return replace(adopted, adopted_after_ambiguous_create=True)

    async def create_new_trial_user(
        self,
        trial: TrialFulfillmentRecord,
    ) -> CreatedPanelUser:
        if not self.settings.trials_enabled or not self.settings.trial_squad_uuid:
            raise CommercialPolicyError("trial provisioning is disabled")
        protected_uuid = await self._verified_squad_boundary()
        username = f"rt_{trial.claim_id.replace('-', '')}"
        ownership_marker = self._trial_ownership_marker(trial)
        if trial.expires_at is None:
            reconcilable_states = (("DISABLED", trial.provisional_expires_at),)
        else:
            reconcilable_states = (
                ("DISABLED", trial.provisional_expires_at),
                ("DISABLED", trial.expires_at),
                ("ACTIVE", trial.expires_at),
            )

        matches = await self._users_by_telegram_id(trial.telegram_id)
        if matches:
            if len(matches) != 1:
                raise CommercialPolicyError("Telegram ID resolves to multiple panel users")
            matched = matches[0]
            if str(matched.get("description") or "") != ownership_marker:
                return await self._adopt_expired_paid_user_as_disabled_trial(
                    matched,
                    trial=trial,
                    protected_uuid=protected_uuid,
                    ownership_marker=ownership_marker,
                )
            matched_username = self._verified_update_username(
                matched,
                context="trial reconciliation",
            )
            if trial.source == "ONBOARDING" and matched_username != username:
                raise CommercialPolicyError(
                    "onboarding trial reconciliation requires its deterministic username"
                )
            return replace(
                self._validate_trial_user(
                    matched,
                    trial=trial,
                    username=matched_username,
                    ownership_marker=ownership_marker,
                    protected_uuid=protected_uuid,
                    allowed_status_expiries=reconcilable_states,
                ),
                adopted_after_ambiguous_create=True,
            )

        existing_response = await self._get_json(
            f"/api/users/by-username/{quote(username, safe='')}",
            allow_not_found=True,
        )
        if existing_response is not None:
            return replace(
                self._validate_trial_user(
                    _unwrap_response(existing_response),
                    trial=trial,
                    username=username,
                    ownership_marker=ownership_marker,
                    protected_uuid=protected_uuid,
                    allowed_status_expiries=reconcilable_states,
                ),
                adopted_after_ambiguous_create=True,
            )

        create_expiry = trial.expires_at or trial.provisional_expires_at
        request_body = {
            "username": username,
            # The deterministic user must remain unusable until the one-time
            # activation expiry has been committed to our ledger.
            "status": "DISABLED",
            "expireAt": create_expiry.isoformat(),
            "trafficLimitBytes": 0,
            "trafficLimitStrategy": "NO_RESET",
            "hwidDeviceLimit": trial.device_limit,
            "description": ownership_marker,
            "tag": self.settings.commercial_tag,
            "activeInternalSquads": [self.settings.trial_squad_uuid],
            "telegramId": trial.telegram_id,
        }
        try:
            created_response = await self._post_new_user(request_body)
        except CommercialCreateConflict:
            conflict_response = await self._get_json(
                f"/api/users/by-username/{quote(username, safe='')}",
                allow_not_found=True,
            )
            if conflict_response is None:
                raise CommercialPanelUnavailable(
                    "Remnawave trial create conflict is not yet reconcilable"
                )
            return replace(
                self._validate_trial_user(
                    _unwrap_response(conflict_response),
                    trial=trial,
                    username=username,
                    ownership_marker=ownership_marker,
                    protected_uuid=protected_uuid,
                    allowed_status_expiries=reconcilable_states,
                ),
                adopted_after_ambiguous_create=True,
            )
        return self._validate_trial_user(
            _unwrap_response(created_response),
            trial=trial,
            username=username,
            ownership_marker=ownership_marker,
            protected_uuid=protected_uuid,
            allowed_status_expiries=(("DISABLED", create_expiry),),
        )

    async def finalize_trial_expiry(
        self,
        trial: TrialFulfillmentRecord,
        observed: CreatedPanelUser,
    ) -> CreatedPanelUser:
        """Apply the persisted activation expiry to the exact owned trial user.

        The initial create is DISABLED and uses a stable provisional timestamp
        so an ambiguous POST can be reconciled without granting access. Only
        after that exact user is durably observable does the repository choose
        the one-time activation expiry. Retrying this absolute PATCH is safe.
        """

        activation_expiry = trial.expires_at
        if activation_expiry is None:
            raise CommercialPanelUnavailable("trial activation expiry was not persisted")
        protected_uuid = await self._verified_squad_boundary()
        ownership_marker = self._trial_ownership_marker(trial)
        reconcilable_states = (
            ("DISABLED", trial.provisional_expires_at),
            ("DISABLED", activation_expiry),
            ("ACTIVE", activation_expiry),
        )
        current_response = await self._get_json(
            f"/api/users/{quote(observed.uuid, safe='')}",
            allow_not_found=True,
        )
        if current_response is None:
            raise CommercialPanelUnavailable("the observed trial user is temporarily unavailable")
        current_raw = _unwrap_response(current_response)
        username = self._verified_update_username(
            current_raw,
            context="trial activation",
        )
        current = self._validate_trial_user(
            current_raw,
            trial=trial,
            username=username,
            ownership_marker=ownership_marker,
            protected_uuid=protected_uuid,
            allowed_status_expiries=reconcilable_states,
        )
        if current.uuid != observed.uuid:
            raise CommercialPolicyError("the observed trial UUID changed before activation")
        if (
            current.expires_at is not None
            and abs((current.expires_at - activation_expiry).total_seconds()) <= 2
            and str(current_raw.get("status") or "").upper() == "ACTIVE"
        ):
            return current

        await self._renew_owned_user(
            {
                "username": username,
                "expireAt": activation_expiry.isoformat(),
                "status": "ACTIVE",
            }
        )
        refreshed_response = await self._get_json(
            f"/api/users/{quote(observed.uuid, safe='')}"
        )
        assert refreshed_response is not None
        finalized = self._validate_trial_user(
            _unwrap_response(refreshed_response),
            trial=trial,
            username=username,
            ownership_marker=ownership_marker,
            protected_uuid=protected_uuid,
            allowed_status_expiries=(("ACTIVE", activation_expiry),),
        )
        if finalized.uuid != observed.uuid:
            raise CommercialPolicyError("the trial UUID changed during activation")
        return finalized

    async def _users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        response = await self._get_json(
            f"/api/users/by-telegram-id/{telegram_id}",
            allow_not_found=True,
        )
        if response is None:
            return []
        body = _unwrap_response(response)
        if isinstance(body, list):
            return [item for item in body if isinstance(item, dict)]
        if isinstance(body, dict) and isinstance(body.get("users"), list):
            return [item for item in body["users"] if isinstance(item, dict)]
        if isinstance(body, dict) and body.get("uuid"):
            return [body]
        raise CommercialPolicyError("Telegram user lookup has an invalid shape")

    def _validate_device_addon_user(
        self,
        raw_user: object,
        *,
        protected_uuid: str,
        telegram_id: int,
        additional_devices: int,
        replay_marker: str | None = None,
        require_active: bool = True,
    ) -> tuple[CreatedPanelUser, int, datetime]:
        if not isinstance(raw_user, dict):
            raise CommercialPolicyError("Remnawave device add-on user has an invalid shape")
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError("Remnawave device add-on squads have an invalid shape")
        active_uuids = {_squad_uuid(item) for item in active_squads if _squad_uuid(item)}
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError("a protected old-users identity was encountered")
        if active_uuids != set(self.settings.commercial_squad_uuids):
            raise CommercialPolicyError("device add-ons require an exact commercial squad")
        if require_active and str(raw_user.get("status") or "").upper() != "ACTIVE":
            raise CommercialPolicyError("device add-ons require an active subscription")
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError("the device add-on user is not RES Connect managed")
        if str(raw_user.get("telegramId") or "") != str(telegram_id):
            raise CommercialPolicyError("the device add-on Telegram identity does not match")
        self._verified_update_username(raw_user, context="device add-on")
        marker = str(raw_user.get("description") or "")
        if replay_marker is not None and marker == replay_marker:
            pass
        elif OWNERSHIP_MARKER_PATTERN.fullmatch(marker) is None:
            raise CommercialPolicyError("the device add-on user is not checkout-owned")

        raw_expiry = raw_user.get("expireAt") or raw_user.get("expiresAt")
        if not isinstance(raw_expiry, str) or not raw_expiry.strip():
            raise CommercialPolicyError("the device add-on user is missing an expiry date")
        try:
            expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CommercialPolicyError("the device add-on expiry is invalid") from exc
        if expiry.tzinfo is None:
            raise CommercialPolicyError("the device add-on expiry has no timezone")
        expiry = expiry.astimezone(UTC)
        if require_active and expiry <= datetime.now(UTC):
            raise CommercialPolicyError("device add-ons require an unexpired subscription")

        try:
            current_limit = int(raw_user.get("hwidDeviceLimit"))
        except (TypeError, ValueError) as exc:
            raise CommercialPolicyError("the device limit is invalid") from exc
        maximum_limit = INCLUDED_DEVICE_LIMIT + MAX_EXTRA_DEVICES
        if current_limit < INCLUDED_DEVICE_LIMIT or current_limit > maximum_limit:
            raise CommercialPolicyError("the current device limit is outside the product range")
        if marker != replay_marker and current_limit + additional_devices > maximum_limit:
            raise CommercialPolicyError("the maximum device limit would be exceeded")

        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError("the device add-on user is missing a safe subscription URL")
        return CreatedPanelUser(panel_uuid, subscription_url, expires_at=expiry), current_limit, expiry

    async def ensure_device_limit_upgrade_eligible(
        self,
        telegram_id: int,
        additional_devices: int,
    ) -> None:
        protected_uuid = await self._verified_squad_boundary()
        matches = await self._users_by_telegram_id(telegram_id)
        if len(matches) != 1:
            raise CommercialPolicyError(
                "device add-ons require exactly one paid RES Connect subscription"
            )
        self._validate_device_addon_user(
            matches[0],
            protected_uuid=protected_uuid,
            telegram_id=telegram_id,
            additional_devices=additional_devices,
        )

    def _validate_renewable_user(
        self,
        raw_user: object,
        *,
        protected_uuid: str,
        telegram_id: int,
    ) -> CreatedPanelUser:
        if not isinstance(raw_user, dict):
            raise CommercialPolicyError("Remnawave renewal user has an invalid shape")
        active_squads = raw_user.get("activeInternalSquads") or []
        if not isinstance(active_squads, list):
            raise CommercialPolicyError("Remnawave renewal user squads have an invalid shape")
        active_uuids = {_squad_uuid(item) for item in active_squads if _squad_uuid(item)}
        active_names = {
            _squad_name(item).strip().casefold()
            for item in active_squads
            if _squad_name(item)
        }
        if protected_uuid in active_uuids or PROTECTED_SQUAD_NAME in active_names:
            raise CommercialPolicyError("a protected old-users identity was encountered")
        commercial_squads = set(self.settings.commercial_squad_uuids)
        allowed_squad_sets = {frozenset(commercial_squads)}
        if self.settings.trial_squad_uuid:
            allowed_squad_sets.add(frozenset({self.settings.trial_squad_uuid}))
        if frozenset(active_uuids) not in allowed_squad_sets:
            raise CommercialPolicyError("the Telegram user is outside managed RES Connect squads")
        if str(raw_user.get("tag") or "") != self.settings.commercial_tag:
            raise CommercialPolicyError("the Telegram user is not checkout-managed")
        if str(raw_user.get("telegramId") or "") != str(telegram_id):
            raise CommercialPolicyError("the Telegram user does not match the checkout identity")
        if OWNERSHIP_MARKER_PATTERN.fullmatch(str(raw_user.get("description") or "")) is None:
            raise CommercialPolicyError("the Telegram user is not checkout-owned")
        panel_uuid = str(raw_user.get("uuid") or "").strip()
        subscription_url = str(
            raw_user.get("subscriptionUrl")
            or raw_user.get("subscription_url")
            or raw_user.get("shortUuid")
            or ""
        ).strip()
        if not panel_uuid or not _safe_redirect_url(subscription_url):
            raise CommercialPolicyError("the renewal user is missing a safe subscription URL")
        return CreatedPanelUser(uuid=panel_uuid, subscription_url=subscription_url)

    async def _renew_existing_commercial_user(
        self,
        checkout: CheckoutRecord,
        *,
        protected_uuid: str,
    ) -> CreatedPanelUser | None:
        assert checkout.telegram_id is not None
        matches = await self._users_by_telegram_id(checkout.telegram_id)
        if not matches:
            return None
        if len(matches) != 1:
            raise CommercialPolicyError("Telegram ID resolves to multiple panel users")

        existing = self._validate_renewable_user(
            matches[0],
            protected_uuid=protected_uuid,
            telegram_id=checkout.telegram_id,
        )
        renewal_marker = self._ownership_marker(checkout)
        active_uuids = {
            _squad_uuid(item)
            for item in (matches[0].get("activeInternalSquads") or [])
            if _squad_uuid(item)
        }
        already_commercial = active_uuids == set(self.settings.commercial_squad_uuids)
        if already_commercial and str(matches[0].get("description") or "") == renewal_marker:
            return existing

        update_username = self._verified_update_username(
            matches[0],
            context="renewal",
        )

        current_limit = matches[0].get("hwidDeviceLimit")
        try:
            device_limit = int(current_limit)
        except (TypeError, ValueError) as exc:
            raise CommercialPolicyError("the renewal user has an invalid device limit") from exc
        if device_limit < INCLUDED_DEVICE_LIMIT:
            raise CommercialPolicyError("the renewal user has an invalid device limit")
        selected_device_limit = INCLUDED_DEVICE_LIMIT + checkout.extra_devices
        # A separately purchased device slot belongs to the paid subscription
        # and must survive a later renewal. Keep the current paid limit as an
        # absolute value (never add it again on callback replay). Trial-only
        # perks do not carry into a paid conversion unless selected at checkout.
        renewed_device_limit = (
            max(device_limit, selected_device_limit)
            if already_commercial
            else selected_device_limit
        )

        raw_expiry = matches[0].get("expireAt") or matches[0].get("expiresAt")
        if not isinstance(raw_expiry, str) or not raw_expiry.strip():
            raise CommercialPolicyError("the renewal user is missing an expiry date")
        try:
            current_expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CommercialPolicyError("the renewal user has an invalid expiry date") from exc
        if current_expiry.tzinfo is None:
            raise CommercialPolicyError("the renewal user expiry date has no timezone")

        # Remnawave's `extendDays` is not applied by every supported panel
        # version.  Set the resulting timestamp explicitly instead.  An active
        # subscription is extended from its existing end; an already expired
        # one starts again from the time of payment.
        renewal_base = max(current_expiry.astimezone(UTC), datetime.now(UTC))
        renewed_expiry = renewal_base + timedelta(days=checkout.period_days)

        # The description marker makes the patch idempotent across a callback
        # retry: if the panel applied it but the response was lost, the next
        # callback observes this exact marker and must not extend again.
        await self._renew_owned_user({
            "username": update_username,
            "expireAt": renewed_expiry.isoformat(),
            "hwidDeviceLimit": renewed_device_limit,
            "status": "ACTIVE",
            "description": renewal_marker,
            # A paid purchase converts an owned trial into the exact commercial
            # squad set. Reapplying the same absolute patch is idempotent.
            "activeInternalSquads": list(self.settings.commercial_squad_uuids),
        })
        refreshed_response = await self._get_json(f"/api/users/{quote(existing.uuid, safe='')}")
        assert refreshed_response is not None
        refreshed = _unwrap_response(refreshed_response)
        renewed = self._validate_renewable_user(
            refreshed,
            protected_uuid=protected_uuid,
            telegram_id=checkout.telegram_id,
        )
        if str(refreshed.get("description") or "") != renewal_marker:
            raise CommercialPanelUnavailable("Remnawave renewal was not durably applied")
        return renewed

    async def create_new_commercial_user(
        self,
        checkout: CheckoutRecord,
    ) -> CreatedPanelUser:
        if checkout.telegram_id is None:
            raise CommercialPolicyError("checkout is missing an authenticated Telegram ID")
        protected_uuid = await self._verified_squad_boundary()
        renewed = await self._renew_existing_commercial_user(
            checkout,
            protected_uuid=protected_uuid,
        )
        if renewed is not None:
            return renewed
        compact_purchase_id = checkout.purchase_id.replace("-", "")
        username = f"rc_{compact_purchase_id}"
        ownership_marker = self._ownership_marker(checkout)

        existing_response = await self._get_json(
            f"/api/users/by-username/{quote(username, safe='')}",
            allow_not_found=True,
        )
        if existing_response is not None:
            existing = _unwrap_response(existing_response)
            adopted = self._validate_owned_user(
                existing,
                username=username,
                ownership_marker=ownership_marker,
                protected_uuid=protected_uuid,
                telegram_id=checkout.telegram_id,
            )
            return replace(adopted, adopted_after_ambiguous_create=True)

        expire_at = datetime.now(UTC) + timedelta(days=checkout.period_days)
        request_body = {
            "username": username,
            "status": "ACTIVE",
            "expireAt": expire_at.isoformat(),
            "trafficLimitBytes": 0,
            "trafficLimitStrategy": "NO_RESET",
            "hwidDeviceLimit": INCLUDED_DEVICE_LIMIT + checkout.extra_devices,
            "description": ownership_marker,
            "tag": self.settings.commercial_tag,
            "activeInternalSquads": list(self.settings.commercial_squad_uuids),
            "telegramId": checkout.telegram_id,
        }
        try:
            created_response = await self._post_new_user(request_body)
        except CommercialCreateConflict:
            conflict_response = await self._get_json(
                f"/api/users/by-username/{quote(username, safe='')}",
                allow_not_found=True,
            )
            if conflict_response is None:
                raise CommercialPanelUnavailable(
                    "Remnawave create conflict is not yet reconcilable"
                )
            conflict_user = _unwrap_response(conflict_response)
            adopted = self._validate_owned_user(
                conflict_user,
                username=username,
                ownership_marker=ownership_marker,
                protected_uuid=protected_uuid,
                telegram_id=checkout.telegram_id,
            )
            return replace(adopted, adopted_after_ambiguous_create=True)
        created = _unwrap_response(created_response)
        return self._validate_owned_user(
            created,
            username=username,
            ownership_marker=ownership_marker,
            protected_uuid=protected_uuid,
            telegram_id=checkout.telegram_id,
        )


def _telegram_id_from_checkout_token(token: str, secret_value: str) -> int:
    """Verify the short-lived, checkout-scoped token minted by RES Connect API."""

    if CHECKOUT_AUTH_TOKEN_PATTERN.fullmatch(token) is None:
        raise ValueError("invalid checkout token")
    encoded_text, signature_text = token.split(".", 1)
    encoded = encoded_text.encode()
    expected = hmac.new(secret_value.encode(), encoded, hashlib.sha256).digest()
    try:
        received = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        payload = json.loads(base64.urlsafe_b64decode(encoded_text + "=" * (-len(encoded_text) % 4)))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid checkout token") from exc
    if not hmac.compare_digest(expected, received):
        raise ValueError("invalid checkout token")
    telegram_id = payload.get("tg") if isinstance(payload, dict) else None
    token_id = payload.get("jti") if isinstance(payload, dict) else None
    if (
        not isinstance(telegram_id, int)
        or isinstance(telegram_id, bool)
        or telegram_id <= 0
        or payload.get("aud") != "res-connect-checkout"
        or not isinstance(token_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", token_id)
        or not isinstance(payload.get("exp"), int)
        or payload["exp"] < int(datetime.now(UTC).timestamp())
    ):
        raise ValueError("expired or invalid checkout token")
    return telegram_id


class HttpCheckoutAuthorizer:
    """Fail-closed checkout authorization against the live RES Connect session."""

    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.transport = transport

    async def authorize(self, token: str) -> int:
        try:
            telegram_id = _telegram_id_from_checkout_token(
                token,
                self.settings.checkout_auth_secret,
            )
        except ValueError as exc:
            raise CheckoutAuthorizationRejected("invalid checkout token") from exc
        introspection_url = self.settings.event_url.rsplit("/", 1)[0] + "/checkout-token/introspect"
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(5.0, connect=2.0),
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    introspection_url,
                    headers={
                        "X-Checkout-Auth-Secret": self.settings.checkout_auth_secret,
                        "Content-Type": "application/json",
                    },
                    json={"checkout_token": token},
                )
        except httpx.RequestError as exc:
            raise CheckoutAuthorizationUnavailable(
                "checkout authorization service is unavailable"
            ) from exc
        if response.status_code in {401, 403}:
            raise CheckoutAuthorizationRejected("checkout authorization was revoked")
        if response.status_code != 200:
            raise CheckoutAuthorizationUnavailable(
                "checkout authorization service returned an unexpected status"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise CheckoutAuthorizationUnavailable(
                "checkout authorization service returned invalid JSON"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("active") is not True
            or payload.get("telegram_id") != telegram_id
        ):
            raise CheckoutAuthorizationRejected("checkout authorization identity mismatch")
        return telegram_id


def _hmac_identifier(secret_value: str, purpose: str, value: str, *, prefix: str = "") -> str:
    digest = hmac.new(
        secret_value.encode(),
        f"{purpose}:v1:{value}".encode(),
        hashlib.sha256,
    ).digest()
    encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return prefix + encoded


def _callback_digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


def _validate_remote_transaction(
    remote: Mapping[str, Any],
    checkout: CheckoutRecord,
    *,
    callback: Mapping[str, Any],
    callback_status: str,
    transaction_id: str,
) -> None:
    remote_id = str(remote.get("id") or remote.get("transactionId") or "").strip()
    remote_status = str(remote.get("status") or "").strip().upper()
    remote_payload = str(remote.get("payload") or "").strip()
    metadata = remote.get("metadata")
    metadata_user_id = metadata.get("userId") if isinstance(metadata, dict) else None
    if not hmac.compare_digest(remote_id, transaction_id):
        raise ProviderError("verified transaction id does not match")
    if not hmac.compare_digest(remote_status, callback_status):
        raise ProviderError("verified transaction status does not match")
    # The remote response can omit metadata for some methods, so only use
    # fields present there as additional consistency checks.
    callback_payload = str(callback.get("payload") or "").strip()
    if not hmac.compare_digest(callback_payload, checkout.correlation_payload):
        raise ProviderError("callback payload does not match")
    # The callback amount is intentionally not used as an order-total check:
    # Platega reports it after its configured fee distribution, so it can be
    # either lower or higher than the merchant order amount.  The transaction
    # was created server-side at the exact tariff price and is safely bound by
    # its provider ID, a fresh provider status read, and this random payload.
    if remote_payload and not hmac.compare_digest(remote_payload, checkout.correlation_payload):
        raise ProviderError("verified transaction payload does not match")
    if isinstance(metadata_user_id, str) and not hmac.compare_digest(
        metadata_user_id, checkout.stable_user_id
    ):
        raise ProviderError("verified metadata.userId does not match")


@dataclass(frozen=True)
class WebhookResult:
    status_code: int
    body: dict[str, str]


class CheckoutService:
    def __init__(
        self,
        settings: RuntimeSettings,
        repository: CheckoutRepository,
        provider: PaymentProvider,
        panel: CommercialPanel,
        *,
        checkout_authorizer: CheckoutAuthorizer | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.provider = provider
        self.panel = panel
        self.checkout_authorizer = checkout_authorizer or HttpCheckoutAuthorizer(settings)

    def callback_authenticated(self, merchant_id: str, secret_value: str) -> bool:
        merchant_matches = hmac.compare_digest(
            merchant_id,
            self.settings.platega_merchant_id,
        )
        secret_matches = hmac.compare_digest(
            secret_value,
            self.settings.platega_secret,
        )
        return merchant_matches & secret_matches

    def _require_control_admission(self, telegram_id: int) -> None:
        allowed_ids = self.settings.control_telegram_ids
        if allowed_ids and telegram_id not in allowed_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Checkout is not available for this Telegram account",
            )

    async def _publish_payment_event(
        self,
        checkout: CheckoutRecord,
        event_type: str,
    ) -> WebhookResult | None:
        if checkout.telegram_id is None or checkout.support_reference is None:
            return WebhookResult(
                503,
                {"status": "error", "reason": "payment_event_identity_missing"},
            )
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(8.0, connect=3.0),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = await client.post(
                    self.settings.event_url,
                    headers={
                        "X-Payment-Event-Secret": self.settings.event_secret,
                        "Content-Type": "application/json",
                    },
                    json={
                        "telegram_id": checkout.telegram_id,
                        "event_type": event_type,
                        "support_reference": checkout.support_reference,
                        "amount_kopeks": checkout.amount_kopeks,
                        "period_days": checkout.period_days,
                        "purchase_kind": checkout.purchase_kind,
                        "additional_devices": checkout.extra_devices,
                    },
                )
        except httpx.RequestError:
            return WebhookResult(
                503,
                {"status": "error", "reason": "payment_event_unavailable"},
            )
        if response.status_code >= 400:
            return WebhookResult(
                503,
                {"status": "error", "reason": "payment_event_rejected"},
            )
        return None

    async def create_purchase(self, body: CheckoutRequest) -> dict[str, str]:
        if body.tariff_id != TARIFF_ID or body.period_days not in PERIOD_PRICES_KOPEKS:
            raise HTTPException(status_code=400, detail="Unsupported tariff or period")
        if body.is_gift or any(
            value is not None
            for value in (
                body.gift_recipient_type,
                body.gift_recipient_value,
                body.gift_message,
            )
        ):
            raise HTTPException(status_code=400, detail="Gift purchases are not available")
        try:
            telegram_id = await self.checkout_authorizer.authorize(body.checkout_token)
        except (CheckoutAuthorizationRejected, ValueError) as exc:
            raise HTTPException(status_code=401, detail="Telegram authorization is required") from exc
        except CheckoutAuthorizationUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail="Checkout authorization is temporarily unavailable",
            ) from exc
        self._require_control_admission(telegram_id)
        method = self._payment_method(body.payment_method)
        stable_user_id = _hmac_identifier(
            self.settings.stable_user_secret,
            "platega-user",
            f"telegram:{telegram_id}",
            prefix="rc_",
        )
        contact_hash = _hmac_identifier(
            self.settings.stable_user_secret,
            "contact-audit",
            f"telegram:{telegram_id}",
        )
        purchase_token = secrets.token_urlsafe(32)
        token_hash = _hmac_identifier(
            self.settings.token_hash_secret,
            "purchase-token",
            purchase_token,
        )
        purchase_id = str(uuid.uuid4())
        payment_id = str(uuid.uuid4())
        correlation_payload = f"res-connect:{purchase_id}"
        checkout_authorization_hash = _hmac_identifier(
            self.settings.token_hash_secret,
            "checkout-authorization",
            body.checkout_token,
        )
        support_digest = hmac.new(
            self.settings.stable_user_secret.encode(),
            f"support-reference:v1:{purchase_id}".encode(),
            hashlib.sha256,
        ).digest()
        support_reference = "RES-" + base64.b32encode(support_digest).decode()[:12]
        amount_kopeks = (
            PERIOD_PRICES_KOPEKS[body.period_days]
            + body.extra_devices * EXTRA_DEVICE_PRICE_KOPEKS
        )
        record = CheckoutRecord(
            purchase_id=purchase_id,
            payment_id=payment_id,
            token_hash=token_hash,
            stable_user_id=stable_user_id,
            contact_type="telegram",
            contact_hash=contact_hash,
            telegram_id=telegram_id,
            period_days=body.period_days,
            extra_devices=body.extra_devices,
            amount_kopeks=amount_kopeks,
            status="CREATING",
            correlation_payload=correlation_payload,
            checkout_authorization_hash=checkout_authorization_hash,
            support_reference=support_reference,
        )
        try:
            await self.repository.create_checkout(record)
        except DeviceCapacityExceeded as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Выбранный лимит устройств конфликтует с уже оплаченными "
                    "или незавершёнными покупками. Обновите кабинет."
                ),
            ) from exc
        except SubscriptionPurchaseInProgress as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "У вас уже есть незавершённая оплата подписки. "
                    "Не создавайте новый платёж; дождитесь результата "
                    "или обратитесь в поддержку."
                ),
            ) from exc
        except CheckoutAuthorizationUsed as exc:
            raise HTTPException(
                status_code=409,
                detail="Эта платёжная сессия уже использована. Обновите кабинет.",
            ) from exc
        try:
            provider_payment = await self.provider.create_payment(
                amount_kopeks=amount_kopeks,
                payment_method=method,
                correlation_payload=correlation_payload,
                stable_user_id=stable_user_id,
                # The approved public return page is exact and hash-bound by the
                # control-payment evidence. The initiating frontend must retain
                # the returned purchase token locally before following the URL.
                return_url=self.settings.platega_return_url,
                failed_url=self.settings.platega_failed_url,
            )
        except ProviderCreateRejected as exc:
            await self.repository.mark_provider_create_failed(purchase_id)
            raise HTTPException(
                status_code=502,
                detail="Payment provider rejected the request",
            ) from exc
        except Exception as exc:
            # The provider may already own a transaction identified only by
            # the committed correlation payload.  Keep CREATING reserved so a
            # verified callback can attach it and so a retry cannot supersede
            # an outcome that is still unknown.
            raise HTTPException(
                status_code=503,
                detail=(
                    "Payment creation is still being reconciled. "
                    "Do not retry the payment."
                ),
            ) from exc
        try:
            await self.repository.attach_provider_payment(
                purchase_id,
                provider_payment.transaction_id,
                "PENDING",
            )
        except Exception as exc:
            # A successful provider response followed by a local attach error
            # is also ambiguous.  The callback path can safely bind the
            # transaction by its random correlation payload.
            raise HTTPException(
                status_code=503,
                detail=(
                    "Payment creation is still being reconciled. "
                    "Do not retry the payment."
                ),
            ) from exc
        return {
            "purchase_token": purchase_token,
            "payment_url": provider_payment.redirect_url,
        }

    async def create_device_addon_purchase(
        self,
        body: DeviceAddonCheckoutRequest,
    ) -> dict[str, str]:
        try:
            telegram_id = await self.checkout_authorizer.authorize(body.checkout_token)
        except (CheckoutAuthorizationRejected, ValueError) as exc:
            raise HTTPException(status_code=401, detail="Telegram authorization is required") from exc
        except CheckoutAuthorizationUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail="Checkout authorization is temporarily unavailable",
            ) from exc
        self._require_control_admission(telegram_id)
        try:
            # Refuse before asking Platega for money when the authenticated
            # account is not an active, paid, checkout-owned RES Connect user.
            await self.panel.ensure_device_limit_upgrade_eligible(
                telegram_id,
                body.additional_devices,
            )
        except CommercialPolicyError as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Увеличить лимит можно только у активной оплаченной "
                    "подписки RES Connect."
                ),
            ) from exc
        except CommercialPanelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail="Проверка подписки временно недоступна. Попробуйте позже.",
            ) from exc

        method = self._payment_method(body.payment_method)
        stable_user_id = _hmac_identifier(
            self.settings.stable_user_secret,
            "platega-user",
            f"telegram:{telegram_id}",
            prefix="rc_",
        )
        contact_hash = _hmac_identifier(
            self.settings.stable_user_secret,
            "contact-audit",
            f"telegram:{telegram_id}",
        )
        purchase_token = secrets.token_urlsafe(32)
        token_hash = _hmac_identifier(
            self.settings.token_hash_secret,
            "purchase-token",
            purchase_token,
        )
        purchase_id = str(uuid.uuid4())
        payment_id = str(uuid.uuid4())
        correlation_payload = f"res-connect:{purchase_id}"
        checkout_authorization_hash = _hmac_identifier(
            self.settings.token_hash_secret,
            "checkout-authorization",
            body.checkout_token,
        )
        support_digest = hmac.new(
            self.settings.stable_user_secret.encode(),
            f"support-reference:v1:{purchase_id}".encode(),
            hashlib.sha256,
        ).digest()
        support_reference = "RES-" + base64.b32encode(support_digest).decode()[:12]
        amount_kopeks = body.additional_devices * EXTRA_DEVICE_PRICE_KOPEKS
        record = CheckoutRecord(
            purchase_id=purchase_id,
            payment_id=payment_id,
            token_hash=token_hash,
            stable_user_id=stable_user_id,
            contact_type="telegram",
            contact_hash=contact_hash,
            telegram_id=telegram_id,
            period_days=0,
            extra_devices=body.additional_devices,
            amount_kopeks=amount_kopeks,
            status="CREATING",
            correlation_payload=correlation_payload,
            purchase_kind=DEVICE_ADDON_PURCHASE,
            checkout_authorization_hash=checkout_authorization_hash,
            support_reference=support_reference,
        )
        try:
            await self.repository.create_checkout(record)
        except DeviceCapacityExceeded as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Выбранный лимит устройств конфликтует с уже оплаченными "
                    "или незавершёнными покупками. Обновите кабинет."
                ),
            ) from exc
        except DeviceAddonBaseMissing as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Не удалось подтвердить базовую подписку в платёжном "
                    "учёте. Обратитесь в поддержку до доплаты."
                ),
            ) from exc
        except DeviceAddonInProgress as exc:
            raise HTTPException(
                status_code=409,
                detail=(
                    "У вас уже есть незавершённая доплата за устройства. "
                    "Дождитесь её результата или обновите страницу оплаты."
                ),
            ) from exc
        except CheckoutAuthorizationUsed as exc:
            raise HTTPException(
                status_code=409,
                detail="Эта платёжная сессия уже использована. Обновите кабинет.",
            ) from exc
        try:
            provider_payment = await self.provider.create_payment(
                amount_kopeks=amount_kopeks,
                payment_method=method,
                correlation_payload=correlation_payload,
                stable_user_id=stable_user_id,
                return_url=self.settings.platega_return_url,
                failed_url=self.settings.platega_failed_url,
            )
        except ProviderCreateRejected as exc:
            await self.repository.mark_provider_create_failed(purchase_id)
            raise HTTPException(
                status_code=502,
                detail="Payment provider rejected the request",
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Payment creation is still being reconciled. "
                    "Do not retry the payment."
                ),
            ) from exc
        try:
            await self.repository.attach_provider_payment(
                purchase_id,
                provider_payment.transaction_id,
                "PENDING",
            )
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Payment creation is still being reconciled. "
                    "Do not retry the payment."
                ),
            ) from exc
        return {
            "purchase_token": purchase_token,
            "payment_url": provider_payment.redirect_url,
        }

    @staticmethod
    def _payment_method(value: str) -> int:
        if value == "platega":
            return ALLOWED_PLATEGA_METHODS[0]
        prefix = "platega_"
        if not value.startswith(prefix):
            raise HTTPException(status_code=400, detail="Unsupported payment method")
        try:
            method = int(value[len(prefix) :])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Unsupported payment method") from exc
        if method not in ALLOWED_PLATEGA_METHODS:
            raise HTTPException(status_code=400, detail="Unsupported payment method")
        return method

    async def public_status(self, purchase_token: str) -> dict[str, Any]:
        record = await self._record_for_purchase_token(purchase_token)
        return self._public_status_for_record(record)

    async def reconcile_purchase(self, purchase_token: str) -> dict[str, Any]:
        """Reconcile a return page when a provider callback is delayed.

        The high-entropy purchase token is issued only to the browser that
        created this checkout.  We still fetch the transaction from Platega and
        run it through the exact callback validation/fulfilment path; this is
        a fallback, never a trust bypass for the browser.
        """
        record = await self._record_for_purchase_token(purchase_token)
        if record.status in {"DELIVERED", "FAILED", "CANCELED", "CREATE_FAILED", "FULFILLMENT_BLOCKED", "CHARGEBACKED", "EXPIRED"}:
            return self._public_status_for_record(record)
        if not record.provider_transaction_id:
            return self._public_status_for_record(record)
        try:
            remote = await self.provider.get_transaction(record.provider_transaction_id)
        except ProviderError:
            return self._public_status_for_record(record)
        remote_status = str(remote.get("status") or "").strip().upper()
        if remote_status in KNOWN_PROVIDER_STATUSES:
            await self.process_callback({
                "id": record.provider_transaction_id,
                "status": remote_status,
                "payload": record.correlation_payload,
            })
        refreshed = await self._record_for_purchase_token(purchase_token)
        return self._public_status_for_record(refreshed)

    async def _record_for_purchase_token(self, purchase_token: str) -> CheckoutRecord:
        if TOKEN_PATTERN.fullmatch(purchase_token) is None:
            raise HTTPException(status_code=404, detail="Purchase not found")
        token_hash = _hmac_identifier(
            self.settings.token_hash_secret,
            "purchase-token",
            purchase_token,
        )
        record = await self.repository.get_by_token_hash(token_hash)
        if record is None:
            raise HTTPException(status_code=404, detail="Purchase not found")
        return record

    @staticmethod
    def _public_status_for_record(record: CheckoutRecord) -> dict[str, Any]:
        public_status = {
            "CREATING": "pending",
            "PENDING": "pending",
            "INPROGRESS": "pending",
            "CONFIRMED": "paid",
            "DELIVERED": "delivered",
            "FAILED": "failed",
            "CANCELED": "failed",
            "CREATE_FAILED": "failed",
            "FULFILLMENT_BLOCKED": "failed",
            "CHARGEBACKED": "failed",
            "EXPIRED": "expired",
        }.get(record.status, "failed")
        subscription_url: str | None = None
        if (
            record.status == "DELIVERED"
            and record.purchase_kind != DEVICE_ADDON_PURCHASE
            and record.delivered_at is not None
            and datetime.now(UTC) - record.delivered_at <= PURCHASE_TOKEN_TTL
        ):
            subscription_url = record.subscription_url
        return {
            "status": public_status,
            "subscription_url": subscription_url,
            "support_reference": record.support_reference,
            "subscription_crypto_link": None,
            "is_gift": False,
            "contact_value": None,
            "recipient_contact_value": None,
            "period_days": record.period_days,
            "purchase_kind": record.purchase_kind,
            "additional_devices": record.extra_devices,
            "tariff_name": (
                "RES Connect — увеличение лимита устройств"
                if record.purchase_kind == DEVICE_ADDON_PURCHASE
                else "RES Connect"
            ),
            "gift_message": None,
            "contact_type": None,
            "cabinet_email": None,
            "cabinet_password": None,
            "auto_login_token": None,
            "recipient_in_bot": None,
            "bot_link": None,
            "is_claimable": False,
            "claim_url": None,
            "bot_claim_link": None,
        }

    async def process_callback(self, payload: Mapping[str, Any]) -> WebhookResult:
        transaction_id = str(payload.get("id") or payload.get("transactionId") or "").strip()
        correlation_payload = str(payload.get("payload") or "").strip()
        callback_status = str(payload.get("status") or "").strip().upper()
        if (
            PROVIDER_ID_PATTERN.fullmatch(transaction_id) is None
            or CORRELATION_PATTERN.fullmatch(correlation_payload) is None
            or callback_status not in KNOWN_PROVIDER_STATUSES
        ):
            return WebhookResult(400, {"status": "error", "reason": "invalid_callback"})

        try:
            remote = await self.provider.get_transaction(transaction_id)
        except ProviderError:
            remote = None
        digest = _callback_digest(payload)
        prepared: CheckoutRecord | None = None
        terminal: CheckoutRecord | None = None
        event_type: str | None = None
        action: str | None = None
        requested_action: str | None = None
        policy_blocked = False

        try:
            # Phase 1 commits the immutable absolute target before any panel I/O.
            async with self.repository.lock_for_callback(transaction_id, correlation_payload) as locked:
                checkout = locked.record
                confirmed_event = (
                    "payment.device_addon.confirmed"
                    if checkout.purchase_kind == DEVICE_ADDON_PURCHASE
                    else "payment.confirmed"
                )
                chargeback_event = (
                    "payment.device_addon.chargeback"
                    if checkout.purchase_kind == DEVICE_ADDON_PURCHASE
                    else "payment.chargeback"
                )
                if remote is None:
                    if not (
                        callback_status == CHARGEBACK_STATUS
                        and checkout.provider_transaction_id == transaction_id
                    ):
                        return WebhookResult(503, {"status": "error", "reason": "verification_unavailable"})
                else:
                    try:
                        _validate_remote_transaction(
                            remote,
                            checkout,
                            callback=payload,
                            callback_status=callback_status,
                            transaction_id=transaction_id,
                        )
                    except ProviderError:
                        return WebhookResult(400, {"status": "error", "reason": "verification_failed"})
                    await locked.attach_provider_transaction(transaction_id)
                    checkout = locked.record

                if checkout.status == "CHARGEBACKED":
                    await locked.mark_chargeback(digest)
                    terminal = locked.record
                    event_type = chargeback_event
                elif checkout.entitlement_generation_state == "APPLYING":
                    if (
                        checkout.entitlement_generation_action not in {"CONFIRM", "CHARGEBACK"}
                        or checkout.entitlement_target_marker is None
                    ):
                        raise RepositoryError("entitlement generation is incomplete")
                    requested_action = (
                        "chargeback" if callback_status == CHARGEBACK_STATUS
                        else "confirm" if callback_status == SUCCESS_STATUS
                        else None
                    )
                    if requested_action is None:
                        raise RepositoryError("entitlement generation must be reconciled first")
                    action = checkout.entitlement_generation_action.lower()
                    prepared = checkout
                    event_type = chargeback_event if action == "chargeback" else confirmed_event
                elif callback_status == CHARGEBACK_STATUS:
                    action = requested_action = "chargeback"
                    event_type = chargeback_event
                elif checkout.status == "DELIVERED" and checkout.fulfillment_count == 1:
                    if callback_status == SUCCESS_STATUS:
                        await locked.mark_delivered(
                            provider_status=callback_status,
                            callback_digest=digest,
                            panel_uuid=checkout.panel_uuid or "",
                            subscription_url=checkout.subscription_url or "",
                        )
                        terminal = locked.record
                        event_type = confirmed_event
                    else:
                        terminal = checkout
                elif callback_status == SUCCESS_STATUS:
                    action = requested_action = "confirm"
                    event_type = confirmed_event
                else:
                    await locked.mark_provider_status(callback_status, digest)
                    terminal = locked.record
                    if callback_status in FAILED_STATUSES and checkout.purchase_kind == SUBSCRIPTION_PURCHASE:
                        event_type = "payment.failed"

                if action is not None:
                    if prepared is None:
                        effective_at = checkout.entitlement_effective_at or datetime.now(UTC)
                        candidate = replace(checkout, entitlement_effective_at=effective_at)
                        try:
                            expiry, limit, status_value, marker = self.panel.entitlement_target(
                                candidate,
                                include_current=action == "confirm",
                            )
                        except CommercialPolicyError:
                            if action != "confirm":
                                raise
                            await locked.mark_fulfillment_blocked(digest)
                            terminal = locked.record
                            action = None
                            event_type = None
                            policy_blocked = True
                        if not policy_blocked:
                            assert action is not None
                            await locked.prepare_entitlement_target(
                                action.upper(),
                                effective_at,
                                expiry,
                                limit,
                                status_value,
                                marker,
                            )
                            prepared = locked.record
        except CheckoutNotFound:
            return WebhookResult(404, {"status": "error", "reason": "payment_not_found"})
        except RepositoryError:
            return WebhookResult(503, {"status": "error", "reason": "entitlement_generation_pending"})
        except CommercialPolicyError:
            if callback_status == CHARGEBACK_STATUS:
                return WebhookResult(
                    503,
                    {"status": "error", "reason": "entitlement_reversal_pending"},
                )
            return WebhookResult(409, {"status": "error", "reason": "commercial_policy_blocked"})

        if policy_blocked:
            return WebhookResult(409, {"status": "error", "reason": "commercial_policy_blocked"})

        if prepared is None:
            if terminal is not None and event_type is not None:
                event_error = await self._publish_payment_event(terminal, event_type)
                if event_error is not None:
                    return event_error
            return WebhookResult(200, {"status": "ok"})

        try:
            if prepared.telegram_id is None or prepared.telegram_id <= 0:
                raise RepositoryError(
                    "entitlement generation is missing a Telegram identity"
                )
            async with self.repository.lock_identity(prepared.telegram_id):
                panel_user = await self.panel.apply_entitlement_target(prepared)
        except CommercialPanelUnavailable:
            return WebhookResult(503, {"status": "error", "reason": "panel_unavailable"})
        except RepositoryError:
            return WebhookResult(
                503,
                {"status": "error", "reason": "identity_lock_unavailable"},
            )
        except CommercialPolicyError:
            if action == "confirm":
                try:
                    async with self.repository.lock_for_callback(transaction_id, correlation_payload) as locked:
                        current = locked.record
                        if (
                            current.entitlement_generation_state == "APPLYING"
                            and current.entitlement_generation_action == "CONFIRM"
                            and current.entitlement_target_marker == prepared.entitlement_target_marker
                        ):
                            await locked.mark_fulfillment_blocked(digest)
                except CheckoutNotFound:
                    return WebhookResult(404, {"status": "error", "reason": "payment_not_found"})
            else:
                return WebhookResult(
                    503,
                    {"status": "error", "reason": "entitlement_reversal_pending"},
                )
            return WebhookResult(409, {"status": "error", "reason": "commercial_policy_blocked"})

        # Phase 3 finalizes only the exact generation persisted in phase 1.
        try:
            async with self.repository.lock_for_callback(transaction_id, correlation_payload) as locked:
                current = locked.record
                if (
                    current.entitlement_generation_state != "APPLYING"
                    or current.entitlement_target_marker != prepared.entitlement_target_marker
                    or current.entitlement_generation_action != action.upper()
                ):
                    return WebhookResult(503, {"status": "error", "reason": "entitlement_generation_changed"})
                if action == "chargeback":
                    await locked.mark_chargeback(digest)
                else:
                    if panel_user is None:
                        return WebhookResult(503, {"status": "error", "reason": "panel_delivery_missing"})
                    await locked.mark_delivered(
                        provider_status=SUCCESS_STATUS,
                        callback_digest=digest,
                        panel_uuid=panel_user.uuid,
                        subscription_url=panel_user.subscription_url,
                    )
                terminal = locked.record
        except CheckoutNotFound:
            return WebhookResult(404, {"status": "error", "reason": "payment_not_found"})
        except RepositoryError:
            return WebhookResult(503, {"status": "error", "reason": "entitlement_generation_pending"})

        if requested_action is not None and requested_action != action:
            return WebhookResult(
                503,
                {"status": "error", "reason": "previous_entitlement_generation_reconciled"},
            )
        if event_type is not None and terminal is not None:
            event_error = await self._publish_payment_event(terminal, event_type)
            if event_error is not None:
                return event_error
        return WebhookResult(200, {"status": "ok"})


class TrialFulfillmentService:
    """Idempotent one-time trial sink behind the internal Docker network.

    It normally creates a deterministic trial identity and may also adopt the
    one exact, expired checkout-owned paid identity proven by the panel policy.
    """

    def __init__(
        self,
        settings: RuntimeSettings,
        repository: CheckoutRepository,
        panel: CommercialPanel,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.panel = panel

    @staticmethod
    def _payload(record: TrialFulfillmentRecord) -> dict[str, Any]:
        if record.status == "DELIVERED" and record.expires_at is None:
            raise RepositoryError("delivered trial has no activation expiry")
        return {
            "claim_id": record.claim_id,
            "state": "ACTIVE" if record.status == "DELIVERED" else record.status,
            "telegram_id": record.telegram_id,
            "source": record.source,
            "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            "remnawave_user_uuid": record.panel_uuid,
            "subscription_url": record.subscription_url,
        }

    async def fulfill(self, body: TrialFulfillmentRequest) -> dict[str, Any]:
        if not self.settings.trials_enabled:
            raise HTTPException(status_code=503, detail="Trial provisioning is disabled")
        try:
            record = await self.repository.reserve_trial(body)
        except TrialAlreadyClaimed as exc:
            raise HTTPException(
                status_code=409,
                detail="Пробный период уже был использован этим Telegram-аккаунтом",
            ) from exc
        if record.status == "BLOCKED":
            raise HTTPException(status_code=409, detail="Trial provisioning is blocked")
        if record.status == "DELIVERED":
            return self._payload(record)
        try:
            async with self.repository.lock_identity(body.telegram_id):
                observed_user = await self.panel.create_new_trial_user(record)
                # Choose and durably persist the real term only after the exact
                # deterministic user is observable. This happens before PATCH
                # so an ambiguous update is safely replayed with one absolute
                # expiry, while the identity lock also excludes paid writes.
                record = await self.repository.ensure_trial_activation_expiry(
                    record.claim_id
                )
                panel_user = await self.panel.finalize_trial_expiry(
                    record,
                    observed_user,
                )
                delivered = await self.repository.mark_trial_delivered(
                    record.claim_id,
                    panel_uuid=panel_user.uuid,
                    subscription_url=panel_user.subscription_url,
                )
        except CommercialPolicyError as exc:
            await self.repository.mark_trial_blocked(record.claim_id)
            raise HTTPException(
                status_code=409,
                detail="Пробный период недоступен для этого аккаунта",
            ) from exc
        except (CommercialPanelUnavailable, RepositoryError) as exc:
            # The create may have succeeded before a connection was lost. Keep
            # PENDING and reconcile the deterministic identity on the retry.
            raise HTTPException(
                status_code=503,
                detail="Trial provisioning is temporarily unavailable",
            ) from exc
        return self._payload(delivered)


def landing_config() -> dict[str, Any]:
    periods = [
        {
            "days": days,
            "label": f"{days} дней" if days != 90 else "3 месяца",
            "price_kopeks": price,
            "price_label": f"{price // 100} ₽",
            "original_price_kopeks": None,
            "original_price_label": None,
            "discount_percent": None,
        }
        for days, price in PERIOD_PRICES_KOPEKS.items()
    ]
    return {
        "slug": CHECKOUT_SLUG,
        "title": "RES Connect",
        "subtitle": "Защищённое подключение без лишней сложности",
        "features": [],
        "footer_text": None,
        "tariffs": [
            {
                "id": TARIFF_ID,
                "name": "RES Connect",
                "description": "2 устройства включено, каждое дополнительное — 49 ₽",
                "traffic_limit_gb": 0,
                "device_limit": INCLUDED_DEVICE_LIMIT,
                "extra_device_price_kopeks": EXTRA_DEVICE_PRICE_KOPEKS,
                "max_extra_devices": MAX_EXTRA_DEVICES,
                "tier_level": 1,
                "periods": periods,
            }
        ],
        "payment_methods": [
            {
                "method_id": "platega",
                "display_name": "Оплата картой или СБП",
                "description": None,
                "icon_url": None,
                "sort_order": 1,
                "min_amount_kopeks": 100,
                "max_amount_kopeks": 100_000_000,
                "currency": "RUB",
                "sub_options": [
                    {"id": str(method), "name": PLATEGA_METHOD_NAMES[method]}
                    for method in ALLOWED_PLATEGA_METHODS
                ],
            }
        ],
        "gift_enabled": False,
        "custom_css": None,
        "meta_title": "RES Connect",
        "meta_description": "Защищённое подключение RES Connect для личных устройств",
        "discount": None,
        "background_config": None,
        "analytics_view_enabled": False,
        "analytics_view_goal": "",
        "analytics_click_enabled": False,
        "analytics_click_goal": "",
        "sticky_pay_button": True,
    }


async def _read_bounded_body(request: Request, limit: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise InvalidContentLength from exc
        if declared_length < 0:
            raise InvalidContentLength
        if declared_length > limit:
            raise RequestBodyTooLarge

    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit:
            raise RequestBodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(
    settings: RuntimeSettings,
    repository: CheckoutRepository,
    provider: PaymentProvider,
    panel: CommercialPanel,
    *,
    checkout_authorizer: CheckoutAuthorizer | None = None,
) -> FastAPI:
    if settings.runtime_mode != "payments" or not settings.payments_enabled:
        raise ConfigurationError(
            "the public checkout factory requires payments mode"
        )
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if not await repository.healthcheck():
            raise RuntimeError("checkout database schema contract is unavailable")
        yield

    app = FastAPI(
        title="RES Connect checkout",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    service = CheckoutService(
        settings,
        repository,
        provider,
        panel,
        checkout_authorizer=checkout_authorizer,
    )
    app.state.checkout_service = service

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path != "/cabinet/landing/res-connect":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        healthy = await repository.healthcheck()
        return JSONResponse(
            {"status": "ok" if healthy else "unavailable"},
            status_code=200 if healthy else 503,
        )

    @app.get("/cabinet/landing/res-connect")
    async def get_landing() -> dict[str, Any]:
        return landing_config()

    @app.post("/cabinet/landing/res-connect/purchase")
    async def create_purchase(request: Request) -> Any:
        try:
            raw_body = await _read_bounded_body(request, CHECKOUT_BODY_LIMIT)
        except RequestBodyTooLarge:
            return JSONResponse(
                {"status": "error", "reason": "body_too_large"},
                status_code=413,
            )
        except InvalidContentLength:
            return JSONResponse(
                {"status": "error", "reason": "invalid_content_length"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        try:
            raw_payload = json.loads(raw_body)
            body = CheckoutRequest.model_validate(raw_payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
            return JSONResponse(
                {"status": "error", "reason": "invalid_purchase"},
                status_code=422,
            )
        return await service.create_purchase(body)

    if settings.device_addons_enabled:
        @app.post("/cabinet/landing/res-connect/device-addons/purchase")
        async def create_device_addon_purchase(request: Request) -> Any:
            try:
                raw_body = await _read_bounded_body(request, DEVICE_ADDON_BODY_LIMIT)
            except RequestBodyTooLarge:
                return JSONResponse(
                    {"status": "error", "reason": "body_too_large"},
                    status_code=413,
                )
            except InvalidContentLength:
                return JSONResponse(
                    {"status": "error", "reason": "invalid_content_length"},
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            try:
                raw_payload = json.loads(raw_body)
                body = DeviceAddonCheckoutRequest.model_validate(raw_payload)
            except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
                return JSONResponse(
                    {"status": "error", "reason": "invalid_device_addon"},
                    status_code=422,
                )
            return await service.create_device_addon_purchase(body)

    @app.get("/cabinet/landing/purchase/{purchase_token}")
    async def purchase_status(purchase_token: str) -> dict[str, Any]:
        return await service.public_status(purchase_token)

    @app.post("/cabinet/landing/purchase/{purchase_token}/reconcile")
    async def reconcile_purchase(purchase_token: str) -> dict[str, Any]:
        return await service.reconcile_purchase(purchase_token)

    @app.get("/platega-webhook", include_in_schema=False)
    async def callback_health() -> dict[str, str]:
        return {"status": "ok", "service": "platega_webhook"}

    @app.post("/platega-webhook", include_in_schema=False)
    async def platega_callback(request: Request) -> JSONResponse:
        merchant_id = request.headers.get("X-MerchantId", "")
        secret_value = request.headers.get("X-Secret", "")
        if not service.callback_authenticated(merchant_id, secret_value):
            return JSONResponse(
                {"status": "error", "reason": "unauthorized"},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            raw_body = await _read_bounded_body(request, CALLBACK_BODY_LIMIT)
        except RequestBodyTooLarge:
            return JSONResponse(
                {"status": "error", "reason": "body_too_large"},
                status_code=413,
            )
        except InvalidContentLength:
            return JSONResponse(
                {"status": "error", "reason": "invalid_content_length"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        try:
            payload = json.loads(raw_body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(
                {"status": "error", "reason": "invalid_json"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(payload, dict):
            return JSONResponse(
                {"status": "error", "reason": "invalid_json"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        result = await service.process_callback(payload)
        return JSONResponse(result.body, status_code=result.status_code)

    return app


def create_app_from_env() -> FastAPI:
    settings = RuntimeSettings.from_mapping(os.environ)
    if settings.runtime_mode != "payments":
        raise ConfigurationError(
            "create_app_from_env is restricted to payments mode"
        )
    repository = PostgresCheckoutRepository.from_settings(settings)
    provider = PlategaClient(settings)
    panel = RemnawaveCreateOnlyClient(settings)
    return create_app(settings, repository, provider, panel)


def create_trial_app(
    settings: RuntimeSettings,
    repository: CheckoutRepository,
    panel: CommercialPanel,
) -> FastAPI:
    if (
        settings.runtime_mode != "trial_only"
        or settings.payments_enabled
        or not settings.trials_enabled
        or not settings.trial_fulfillment_secret
    ):
        raise ConfigurationError(
            "the trial factory requires the exact private trial-only mode"
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if not await repository.healthcheck():
            raise RuntimeError("trial database schema contract is unavailable")
        yield

    app = FastAPI(
        title="RES Connect trial fulfillment",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    trial_service = TrialFulfillmentService(settings, repository, panel)
    app.state.trial_service = trial_service

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        healthy = await repository.healthcheck()
        return JSONResponse(
            {
                "status": "ok" if healthy else "unavailable",
                "mode": "trial_only",
            },
            status_code=200 if healthy else 503,
        )

    @app.get("/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        healthy = await repository.healthcheck()
        return JSONResponse(
            {
                "status": "ready" if healthy else "unavailable",
                "mode": "trial_only",
            },
            status_code=200 if healthy else 503,
        )

    @app.post("/internal/res-connect/trials/fulfill", include_in_schema=False)
    async def fulfill_trial(request: Request) -> Any:
        supplied_secret = request.headers.get(
            "X-Trial-Fulfillment-Secret",
            "",
        )
        if not hmac.compare_digest(
            supplied_secret,
            settings.trial_fulfillment_secret,
        ):
            return JSONResponse(
                {"status": "error", "reason": "unauthorized"},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            raw_body = await _read_bounded_body(request, TRIAL_BODY_LIMIT)
        except RequestBodyTooLarge:
            return JSONResponse(
                {"status": "error", "reason": "body_too_large"},
                status_code=413,
            )
        except InvalidContentLength:
            return JSONResponse(
                {"status": "error", "reason": "invalid_content_length"},
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        try:
            raw_payload = json.loads(raw_body)
            body = TrialFulfillmentRequest.model_validate(raw_payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
            return JSONResponse(
                {"status": "error", "reason": "invalid_trial_claim"},
                status_code=422,
            )
        return await trial_service.fulfill(body)

    return app


def create_trial_app_from_env() -> FastAPI:
    settings = RuntimeSettings.from_mapping(os.environ)
    if settings.runtime_mode != "trial_only":
        raise ConfigurationError(
            "create_trial_app_from_env requires trial-only mode"
        )
    repository = PostgresCheckoutRepository.from_settings(settings)
    panel = RemnawaveCreateOnlyClient(settings)
    return create_trial_app(settings, repository, panel)
