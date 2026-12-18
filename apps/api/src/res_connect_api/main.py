from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import ipaddress
import re
import secrets
from typing import Annotated
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import get_settings
from .gateways import HttpRemnawaveGateway, ReadOnlyOperationError
from .auth import (
    AuthenticationError,
    create_checkout_token,
    create_pkce_code_challenge,
    create_session_token,
    decode_checkout_token,
    decode_session_token,
    token_hash,
    validate_telegram_init_data,
    validate_telegram_oidc_id_token,
)
from .database import Base, engine, get_session
from .models import (
    AuditEvent,
    ClientApp,
    ConsentGrant,
    Device,
    EmailLoginChallenge,
    NotificationOutbox,
    Payment,
    PaymentStatus,
    PromoCode,
    RemnawaveUserMapping,
    Subscription,
    SubscriptionStatus,
    SupportRelayBinding,
    SupportRelayDelivery,
    Tariff,
    TelegramLoginRequest,
    TelegramOIDCLoginRequest,
    TrialClaim,
    User,
    UserSegment,
    VerificationStatus,
    now_utc,
)
from .notifications import SENSITIVE_CODE_EVENT_TYPES, claim_notifications, enqueue_expiry_reminder, enqueue_notification, enqueue_user_event, schedule_subscription_reminders
from .policies import require_manageable, require_managed_remnawave_mapping
from .seed import seed_defaults
from .services import (
    ManualLinkConflict,
    TrialFulfillmentBlocked,
    TrialFulfillmentUnavailable,
    TrialServiceError,
    active_subscription,
    confirm_mock_payment,
    dismiss_trial_offer,
    enforce_promo_redeem_rate_limit,
    fulfill_trial_claim,
    get_or_create_telegram_user,
    link_manual_remnawave_user,
    new_transaction_id,
    normalize_promo_code,
    promo_code_hash,
    provision_commercial_user,
    register_bot_start,
    reserve_onboarding_trial,
    reserve_promo_trial,
    trial_status_payload,
)

SessionDep = Annotated[Session, Depends(get_session)]
TELEGRAM_OIDC_BINDING_COOKIE = "res_connect_telegram_oidc"
TELEGRAM_OIDC_AUTHORIZATION_URL = "https://oauth.telegram.org/auth"
TELEGRAM_OIDC_TOKEN_URL = "https://oauth.telegram.org/token"
TELEGRAM_OIDC_CLIENT_IP_HEADER = "X-RES-Connect-Client-IP"
TELEGRAM_OIDC_START_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"res-connect:telegram-oidc-start").digest()[:8],
    byteorder="big",
    signed=True,
)
PAYMENT_PERIOD_PRICES_KOPEKS = {3: 5_900, 30: 23_900, 90: 67_900}
PAYMENT_EXTRA_DEVICE_PRICE_KOPEKS = 4_900
PAYMENT_MAX_EXTRA_DEVICES = 8
REMNAWAVE_PAID_OWNERSHIP_PATTERN = re.compile(
    r"res-connect-(?:checkout|addon|addon-revoked|entitlements):[0-9a-f]{64}"
)


class TelegramAuthRequest(BaseModel):
    init_data: str | None = None
    telegram_id: int | None = None
    display_name: str = "Пользователь"


class TelegramLoginPollRequest(BaseModel):
    poll_secret: str


class BotStartRequest(BaseModel):
    telegram_id: int = Field(gt=0)
    display_name: str = Field(default="Пользователь", max_length=160)


class TelegramLoginApproveRequest(BaseModel):
    request_id: str
    telegram_id: int
    display_name: str = "Пользователь"


class TelegramOIDCConsumeRequest(BaseModel):
    handoff: str


class MockPaymentRequest(BaseModel):
    tariff_code: str = "plus"
    provider_transaction_id: str | None = None


class ConsentRequest(BaseModel):
    document_type: str
    document_version: str
    source: str = "web"


class PromoRedeemRequest(BaseModel):
    code: str


class PromoCreateRequest(BaseModel):
    code: str
    label: str = "Trial promo"
    trial_days: int = 3
    device_limit: int = 2
    max_redemptions: int = 1


class EmailUpdateRequest(BaseModel):
    email: str


class EmailChallengeVerifyRequest(BaseModel):
    request_id: str
    code: str


class NotificationClaimRequest(BaseModel):
    worker_id: str
    limit: int = 20


class NotificationAckRequest(BaseModel):
    worker_id: str
    outcome: str
    error: str | None = None
    retry_after_seconds: int | None = None


class PaymentEventRequest(BaseModel):
    telegram_id: int
    event_type: str
    support_reference: str
    amount_kopeks: int
    period_days: int
    purchase_kind: str = "SUBSCRIPTION"
    additional_devices: int = 0


class ManualLinkRequest(BaseModel):
    actor_telegram_id: int
    target_telegram_id: int
    identifier: str


class SupportReferenceLookupRequest(BaseModel):
    actor_telegram_id: int
    support_reference: str


class SupportRelayBindingRequest(BaseModel):
    group_chat_id: int = Field(lt=0)
    group_message_id: int = Field(gt=0)
    user_chat_id: int = Field(gt=0)
    user_message_id: int = Field(gt=0)


class SupportRelayDeliveryClaimRequest(BaseModel):
    group_chat_id: int = Field(lt=0)
    group_message_id: int = Field(gt=0)
    lease_seconds: int = Field(default=120, ge=15, le=300)


class SupportRelayDeliveryMarkRequest(BaseModel):
    group_chat_id: int = Field(lt=0)
    group_message_id: int = Field(gt=0)
    lease_token: str = Field(min_length=32, max_length=36)
    delivered_message_id: int = Field(gt=0)


class SupportRelayDeliveryReleaseRequest(BaseModel):
    group_chat_id: int = Field(lt=0)
    group_message_id: int = Field(gt=0)
    lease_token: str = Field(min_length=32, max_length=36)


class CheckoutTokenIntrospectionRequest(BaseModel):
    checkout_token: str = Field(min_length=41, max_length=640)


def is_expired(value: datetime) -> bool:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value < now_utc()


def telegram_oidc_nonce(state: str) -> str:
    return token_hash(f"telegram-oidc-nonce:{state}")


def telegram_oidc_start_client_hash(request: Request) -> str:
    # Caddy overwrites this header from its transport-level remote host before
    # forwarding to the API. The API is not published directly in production.
    raw_client_ip = request.headers.get(TELEGRAM_OIDC_CLIENT_IP_HEADER)
    if not raw_client_ip:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=503,
                detail="Telegram Login client address is unavailable",
            )
        raw_client_ip = request.client.host if request.client is not None else "test-client"
    try:
        client_ip = ipaddress.ip_address(raw_client_ip or "").compressed
    except ValueError:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=503,
                detail="Telegram Login client address is unavailable",
            )
        client_ip = (raw_client_ip or "test-client")[:128]
    return hmac.new(
        settings.session_secret.encode(),
        f"telegram-oidc-start:{client_ip}".encode(),
        hashlib.sha256,
    ).hexdigest()


def reject_telegram_oidc_start(
    session: Session,
    detail: str,
    *,
    retry_after_seconds: int = 900,
) -> None:
    session.rollback()
    raise HTTPException(
        status_code=429,
        detail=detail,
        headers={"Retry-After": str(retry_after_seconds)},
    )


def enforce_telegram_oidc_start_limit(session: Session, request: Request, now: datetime) -> str:
    client_ip_hash = telegram_oidc_start_client_hash(request)
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        acquired = session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
            {"lock_key": TELEGRAM_OIDC_START_LOCK_KEY},
        )
        if acquired is not True:
            reject_telegram_oidc_start(
                session,
                "Telegram Login is busy. Try again shortly",
                retry_after_seconds=1,
            )

    rate_window_start = now - timedelta(minutes=15)
    session.execute(
        delete(TelegramOIDCLoginRequest).where(
            TelegramOIDCLoginRequest.created_at < rate_window_start,
        )
    )
    recent_requests = session.scalar(
        select(func.count(TelegramOIDCLoginRequest.id)).where(
            TelegramOIDCLoginRequest.client_ip_hash == client_ip_hash,
            TelegramOIDCLoginRequest.created_at >= rate_window_start,
        )
    ) or 0
    if recent_requests >= settings.telegram_oidc_start_max_requests_per_15m:
        reject_telegram_oidc_start(session, "Too many Telegram Login attempts. Try again later")

    starts_in_window = session.scalar(
        select(func.count(TelegramOIDCLoginRequest.id)).where(
            TelegramOIDCLoginRequest.created_at >= rate_window_start,
        )
    ) or 0
    if starts_in_window >= settings.telegram_oidc_max_starts_per_15m:
        reject_telegram_oidc_start(session, "Telegram Login is busy. Try again shortly")
    return client_ip_hash


def telegram_oidc_return_url(fragment_key: str, fragment_value: str) -> str:
    parts = urlsplit(settings.telegram_oidc_return_url)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            parts.query,
            urlencode({fragment_key: fragment_value}),
        )
    )


def telegram_oidc_error_redirect(reason: str) -> RedirectResponse:
    return RedirectResponse(
        telegram_oidc_return_url("telegram_oidc_error", reason),
        status_code=303,
    )


def exchange_telegram_oidc_code(
    *,
    code: str,
    code_verifier: str,
    expected_nonce: str,
) -> dict:
    client_id = (settings.telegram_oidc_client_id or "").strip()
    client_secret = (settings.telegram_oidc_client_secret or "").strip()
    if not settings.telegram_oidc_enabled or not client_id or not client_secret:
        raise AuthenticationError("Telegram Login is not configured")
    try:
        response = httpx.post(
            TELEGRAM_OIDC_TOKEN_URL,
            auth=(client_id, client_secret),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings.telegram_oidc_redirect_uri,
                "client_id": client_id,
                "code_verifier": code_verifier,
            },
            timeout=10.0,
            follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise ValueError("Telegram did not return an ID token")
        return validate_telegram_oidc_id_token(
            id_token,
            settings,
            expected_nonce=expected_nonce,
        )
    except (httpx.HTTPError, ValueError) as error:
        raise AuthenticationError("Telegram Login token exchange failed") from error


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.validate_runtime()
    if settings.app_env != "production":
        Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed_defaults(session)
        if settings.demo_mode:
            demo = get_or_create_telegram_user(session, 10001, "Алексей")
            if active_subscription(session, demo.id) is None:
                tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
                if tariff:
                    confirm_mock_payment(session, demo, tariff, "mock-demo-bootstrap")
            if session.scalar(select(Device.id).where(Device.user_id == demo.id).limit(1)) is None:
                session.add_all([
                    Device(user_id=demo.id, hwid_hash="demo-phone", display_name="Личный телефон", device_os="iOS", device_model="iPhone", app_name="Happ", app_version="3.2"),
                    Device(user_id=demo.id, hwid_hash="demo-laptop", display_name="Рабочий ноутбук", device_os="Windows", device_model="PC", app_name="DeskBox", app_version="1.4"),
                ])
                session.commit()
    yield


settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", include_in_schema=False)
def root() -> dict:
    return {
        "service": "RES Connect API",
        "status": "ok",
        "website": "http://localhost:3000" if settings.demo_mode else None,
        "health": "/health",
        "readiness": "/ready",
        "documentation": "/docs",
    }


def current_user(
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
    x_telegram_id: Annotated[int | None, Header()] = None,
) -> User:
    if authorization and authorization.startswith("Bearer "):
        try:
            claims = decode_session_token(authorization[7:], settings)
        except AuthenticationError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        user = session.get(User, str(claims["sub"]))
        if user is None:
            raise HTTPException(status_code=401, detail="Session user not found")
        if claims["ver"] != user.session_version:
            raise HTTPException(status_code=401, detail="Session has been revoked")
        require_active_user(user)
        return user
    if not settings.demo_mode:
        raise HTTPException(status_code=401, detail="Authentication required")
    telegram_id = x_telegram_id or 10001
    user = session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = get_or_create_telegram_user(session, telegram_id, "Пользователь")
    require_active_user(user)
    return user


def admin_guard(x_admin_secret: Annotated[str | None, Header()] = None) -> None:
    if x_admin_secret != settings.admin_secret:
        raise HTTPException(status_code=401, detail="Invalid admin secret")


def require_active_user(user: User) -> None:
    if user.status != "ACTIVE" or user.segment == UserSegment.SUSPENDED.value:
        raise HTTPException(status_code=403, detail="Account is suspended")


def user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "telegram_id": user.telegram_id,
        "email": user.email,
        "email_verified": bool(user.email),
        "display_name": user.display_name,
        "telegram_photo_url": user.telegram_photo_url,
        "segment": user.segment,
        "status": user.status,
    }


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 320 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=400, detail="Укажите корректный email")
    return email


def create_email_challenge(
    session: Session,
    user: User | None,
    email: str,
    *,
    purpose: str,
    subject: str,
    body_prefix: str,
) -> tuple[EmailLoginChallenge, str]:
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        lock_key = int.from_bytes(
            hashlib.sha256(f"email-otp:{email}".encode()).digest()[:8],
            byteorder="big",
            signed=True,
        )
        session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": lock_key},
        )
    since = now_utc() - timedelta(minutes=15)
    recent = session.scalar(select(func.count(EmailLoginChallenge.id)).where(EmailLoginChallenge.email == email, EmailLoginChallenge.created_at >= since)) or 0
    if recent >= settings.email_otp_max_requests_per_15m:
        raise HTTPException(status_code=429, detail="Слишком много запросов. Попробуйте через 15 минут")
    request_id = secrets.token_urlsafe(24)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = hashlib.sha256(f"{settings.session_secret}:{request_id}:{code}".encode()).hexdigest()
    challenge = EmailLoginChallenge(
        id=request_id,
        user_id=user.id if user is not None else None,
        email=email,
        purpose=purpose,
        code_hash=code_hash,
        expires_at=now_utc() + timedelta(seconds=settings.email_otp_ttl_seconds),
    )
    session.add(challenge)
    if user is not None:
        enqueue_notification(
            session,
            user_id=user.id,
            channel="EMAIL",
            recipient=email,
            event_type=("profile.email.verification_code" if purpose == "LINK" else "auth.email.code"),
            idempotency_key=f"{purpose.lower()}.email.code:{request_id}",
            subject=subject,
            body=f"{body_prefix}: {code}\n\nКод действует 10 минут. Никому его не сообщайте.",
            expires_at=challenge.expires_at,
        )
    session.commit()
    return challenge, code


def verify_email_challenge(session: Session, request_id: str, code: str, expected_user_id: str) -> tuple[EmailLoginChallenge, User]:
    challenge = session.get(EmailLoginChallenge, request_id, with_for_update=True)
    if challenge is None or challenge.consumed_at is not None or is_expired(challenge.expires_at):
        raise HTTPException(status_code=400, detail="Код недействителен или истёк")
    if challenge.user_id != expected_user_id:
        raise HTTPException(status_code=403, detail="Запрос создан для другого аккаунта")
    if challenge.purpose != "LINK":
        raise HTTPException(status_code=400, detail="Неверный тип запроса")
    if challenge.attempts >= settings.email_otp_max_attempts:
        raise HTTPException(status_code=429, detail="Лимит попыток исчерпан")
    challenge.attempts += 1
    supplied = hashlib.sha256(f"{settings.session_secret}:{request_id}:{code.strip()}".encode()).hexdigest()
    if not secrets.compare_digest(challenge.code_hash, supplied):
        session.commit()
        raise HTTPException(status_code=400, detail="Неверный код")
    user = session.get(User, challenge.user_id)
    if user is None:
        raise HTTPException(status_code=400, detail="Код недействителен или истёк")
    challenge.consumed_at = now_utc()
    existing = session.scalar(select(User).where(User.email == challenge.email, User.id != user.id))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Этот email уже используется")
    user.email = challenge.email
    session.add(AuditEvent(user_id=user.id, event_type="profile.email.verified", metadata_json={}))
    session.commit()
    return challenge, user


def verify_email_login_challenge(session: Session, request_id: str, code: str) -> User:
    challenge = session.get(EmailLoginChallenge, request_id, with_for_update=True)
    if (
        challenge is None
        or challenge.purpose != "LOGIN"
        or challenge.consumed_at is not None
        or is_expired(challenge.expires_at)
        or challenge.attempts >= settings.email_otp_max_attempts
    ):
        raise HTTPException(status_code=400, detail="Код недействителен или истёк")
    if not re.fullmatch(r"\d{6}", code.strip()):
        raise HTTPException(status_code=400, detail="Неверный код")
    challenge.attempts += 1
    supplied = hashlib.sha256(f"{settings.session_secret}:{request_id}:{code.strip()}".encode()).hexdigest()
    if not secrets.compare_digest(challenge.code_hash, supplied):
        session.commit()
        raise HTTPException(status_code=400, detail="Неверный код")
    user = session.get(User, challenge.user_id)
    if user is None or user.email != challenge.email or user.status != "ACTIVE":
        raise HTTPException(status_code=400, detail="Код недействителен или истёк")
    challenge.consumed_at = now_utc()
    session.add(AuditEvent(user_id=user.id, event_type="auth.email.signed_in", metadata_json={}))
    session.commit()
    return user


def consent_payload(session: Session, user: User) -> dict:
    required = {
        "terms": settings.terms_version,
        "privacy": settings.privacy_version,
        "personal_data": settings.personal_data_consent_version,
    }
    accepted = {
        row.document_type: row.document_version
        for row in session.scalars(select(ConsentGrant).where(ConsentGrant.user_id == user.id)).all()
    }
    missing = [kind for kind, version in required.items() if accepted.get(kind) != version]
    return {"required": required, "accepted": accepted, "missing": missing, "complete": not missing}


def subscription_payload(subscription: Subscription | None) -> dict:
    if subscription is None:
        return {"status": "INACTIVE", "tariff": None, "device_limit": 0, "used_traffic_bytes": 0}
    payload = {
        "id": subscription.id,
        "status": subscription.status,
        "tariff": {"code": subscription.tariff.code, "name": subscription.tariff.name},
        "starts_at": subscription.starts_at,
        "expires_at": subscription.expires_at,
        "device_limit": subscription.device_limit,
        "traffic_limit_bytes": subscription.traffic_limit_bytes,
        "used_traffic_bytes": subscription.used_traffic_bytes,
        "access_type": "TRIAL" if subscription.status == SubscriptionStatus.TRIAL.value else "PAID",
    }
    if settings.demo_mode:
        payload["subscription_url"] = f"{settings.subscription_public_base_url.rstrip('/')}/sub/{subscription.id}"
    return payload


def remnawave_user_for(session: Session, user: User) -> dict | None:
    if settings.remnawave_mode == "mock":
        return None
    mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    )
    gateway = HttpRemnawaveGateway(settings)
    if mapping is not None:
        remote = gateway.get_user(mapping.remnawave_user_uuid)
        return remote or None
    if user.telegram_id is None:
        return None
    matches = gateway.get_users_by_telegram_id(user.telegram_id)
    return matches[0] if len(matches) == 1 else None


def _remnawave_squad_uuid(item: object) -> str | None:
    if isinstance(item, str):
        value = item
    elif isinstance(item, dict):
        value = item.get("uuid")
    else:
        return None
    raw_value = str(value or "")
    if raw_value != raw_value.strip():
        return None
    normalized = raw_value.lower()
    return normalized or None


def _is_demonstrably_expired_checkout_user(
    remote: dict,
    *,
    telegram_id: int,
    checked_at: datetime | None = None,
) -> bool:
    """Recognize only an expired user that the isolated checkout owns.

    This is intentionally stricter than the cabinet subscription renderer:
    ambiguous/manual/trial/protected users remain ineligible, and the private
    trial runtime repeats the same boundary while holding the identity lock.
    """

    if str(remote.get("status") or "").upper() not in {"EXPIRED", "DISABLED"}:
        return False
    if str(remote.get("tag") or "") != "RES_CONNECT":
        return False
    if REMNAWAVE_PAID_OWNERSHIP_PATTERN.fullmatch(
        str(remote.get("description") or "")
    ) is None:
        return False
    if str(remote.get("telegramId") or "") != str(telegram_id):
        return False
    panel_uuid = str(remote.get("uuid") or "")
    if not panel_uuid or panel_uuid != panel_uuid.strip():
        return False
    username = remote.get("username")
    if (
        not isinstance(username, str)
        or not username
        or username != username.strip()
    ):
        return False
    subscription_url = str(
        remote.get("subscriptionUrl")
        or remote.get("subscription_url")
        or remote.get("shortUuid")
        or ""
    ).strip()
    parsed_subscription_url = urlsplit(subscription_url)
    if (
        parsed_subscription_url.scheme != "https"
        or parsed_subscription_url.hostname is None
        or parsed_subscription_url.username is not None
        or parsed_subscription_url.password is not None
    ):
        return False

    raw_expiry = remote.get("expireAt") or remote.get("expiresAt")
    if (
        not isinstance(raw_expiry, str)
        or not raw_expiry
        or raw_expiry != raw_expiry.strip()
    ):
        return False
    try:
        expires_at = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
    except ValueError:
        return False
    eligibility_checked_at = checked_at or now_utc()
    if eligibility_checked_at.tzinfo is None:
        eligibility_checked_at = eligibility_checked_at.replace(tzinfo=UTC)
    if (
        expires_at.tzinfo is None
        or expires_at.astimezone(UTC) > eligibility_checked_at
    ):
        return False

    expected_squads = {
        squad_uuid.strip().lower()
        for squad_uuid in settings.remnawave_commercial_squad_uuid_list
        if squad_uuid.strip()
    }
    raw_squads = remote.get("activeInternalSquads")
    if not expected_squads or not isinstance(raw_squads, list):
        return False
    actual_squads: set[str] = set()
    for item in raw_squads:
        squad_uuid = _remnawave_squad_uuid(item)
        if squad_uuid is None:
            return False
        if (
            isinstance(item, dict)
            and str(item.get("name") or "").strip().casefold() == "old-users"
        ):
            return False
        actual_squads.add(squad_uuid)
    trial_squad_uuid = settings.remnawave_trial_squad_uuid.strip().lower()
    if trial_squad_uuid and trial_squad_uuid in actual_squads:
        return False
    return actual_squads == expected_squads


def _trial_status_for_user(
    session: Session,
    user: User,
    *,
    legal_complete: bool,
) -> dict:
    payload = trial_status_payload(
        session,
        user,
        trials_enabled=settings.trials_enabled,
        legal_complete=legal_complete,
    )
    if (
        not payload["can_claim"]
        or settings.remnawave_mode == "mock"
        or user.telegram_id is None
        or str(payload["state"]).upper() not in {"NONE", "AVAILABLE"}
    ):
        return payload

    # The payment runtime writes entitlements directly to Remnawave and does
    # not create rows in this API database. Check the panel before advertising
    # a trial so an existing paying user never sees a false welcome offer. The
    # private fulfillment service repeats this check while holding the shared
    # identity lock and remains the authoritative race-safe sink.
    try:
        remote_users = HttpRemnawaveGateway(settings).get_users_by_telegram_id(
            user.telegram_id
        )
    except (httpx.HTTPError, RuntimeError):
        payload.update(
            offer_available=False,
            can_claim=False,
            reason="ELIGIBILITY_UNAVAILABLE",
        )
        return payload
    if (
        len(remote_users) == 1
        and _is_demonstrably_expired_checkout_user(
            remote_users[0],
            telegram_id=user.telegram_id,
        )
    ):
        # Returning paid users may redeem a promo, but must never receive the
        # one-time onboarding offer after their paid term has expired.
        payload.update(offer_available=False, can_claim=True, reason=None)
    elif remote_users:
        payload.update(
            offer_available=False,
            can_claim=False,
            reason="ACTIVE_SUBSCRIPTION",
        )
    return payload


def remnawave_email_sync_uuid(session: Session, user: User) -> str | None:
    """Return a verified managed or checkout-owned panel user for email sync."""
    require_manageable(user, "update_email")
    mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    )
    if mapping is not None:
        require_managed_remnawave_mapping(user, mapping, "update_email")
        return mapping.remnawave_user_uuid
    remote = remnawave_user_for(session, user)
    if (
        remote is None
        or user.telegram_id is None
        or str(remote.get("telegramId") or "") != str(user.telegram_id)
        or str(remote.get("tag") or "") != "RES_CONNECT"
        or re.fullmatch(
            r"res-connect-(?:checkout|addon|addon-revoked|entitlements|trial):[0-9a-f]{64}",
            str(remote.get("description") or ""),
        ) is None
    ):
        return None
    remote_uuid = str(remote.get("uuid") or "").strip()
    return remote_uuid or None


def remnawave_subscription_payload(remote: dict) -> dict:
    traffic = remote.get("userTraffic") or {}
    status = str(remote.get("status") or "INACTIVE").upper()
    description = str(remote.get("description") or "")
    if re.fullmatch(r"res-connect-trial:[0-9a-f]{64}", description):
        access_type = "TRIAL"
    elif re.fullmatch(
        r"res-connect-(?:checkout|addon|addon-revoked|entitlements):[0-9a-f]{64}",
        description,
    ):
        access_type = "PAID"
    else:
        access_type = "MANUAL"
    return {
        "id": str(remote.get("uuid")),
        "status": status,
        "tariff": None,
        "starts_at": remote.get("createdAt"),
        "expires_at": remote.get("expireAt"),
        "device_limit": remote.get("hwidDeviceLimit") or 0,
        "traffic_limit_bytes": remote.get("trafficLimitBytes") or 0,
        "used_traffic_bytes": traffic.get("usedTrafficBytes") or 0,
        "last_activity": traffic.get("onlineAt"),
        # A provisional trial user is deliberately created DISABLED. Never
        # expose its credential before the activation write has completed.
        "subscription_url": remote.get("subscriptionUrl") if status == "ACTIVE" else None,
        "source": "remnawave",
        "access_type": access_type,
    }


def authenticated_session_payload(session: Session, user: User) -> dict:
    require_active_user(user)
    consents = consent_payload(session, user)
    cabinet_authorized = bool(consents["complete"] and user.telegram_id)
    mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    )
    is_manual_subscription = (
        user.segment == UserSegment.PRIVILEGED.value
        or (mapping is not None and mapping.management_mode == "manual")
    )
    checkout_authorized = cabinet_authorized and not is_manual_subscription
    return {
        "user": user_payload(user),
        "access_token": create_session_token(
            user.id,
            settings,
            session_version=user.session_version,
        ),
        "token_type": "bearer",
        "cabinet_authorized": cabinet_authorized,
        "checkout_authorized": checkout_authorized,
        "checkout_block_reason": "manual_subscription" if cabinet_authorized and is_manual_subscription else None,
        "checkout_token": (
            create_checkout_token(
                user.telegram_id,
                settings,
                user_id=user.id,
                session_version=user.session_version,
            )
            if checkout_authorized and user.telegram_id is not None
            else None
        ),
    }


@app.post("/api/v1/internal/checkout-token/introspect")
def introspect_checkout_token(
    payload: CheckoutTokenIntrospectionRequest,
    session: SessionDep,
    x_checkout_auth_secret: Annotated[str | None, Header()] = None,
) -> dict[str, bool | int]:
    if not secrets.compare_digest(
        x_checkout_auth_secret or "",
        settings.checkout_auth_secret,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid checkout introspection secret",
        )
    try:
        claims = decode_checkout_token(payload.checkout_token, settings)
    except AuthenticationError as error:
        raise HTTPException(
            status_code=401,
            detail="Checkout authorization is no longer active",
        ) from error
    user = session.get(User, str(claims["sub"]))
    if (
        user is None
        or user.telegram_id != claims["tg"]
        or user.session_version != claims["ver"]
        or user.status != "ACTIVE"
        or user.segment == UserSegment.SUSPENDED.value
    ):
        raise HTTPException(
            status_code=401,
            detail="Checkout authorization is no longer active",
        )
    consents = consent_payload(session, user)
    mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    )
    is_manual_subscription = (
        user.segment == UserSegment.PRIVILEGED.value
        or (mapping is not None and mapping.management_mode == "manual")
    )
    if not consents["complete"] or is_manual_subscription:
        raise HTTPException(
            status_code=401,
            detail="Checkout authorization is no longer active",
        )
    return {"active": True, "telegram_id": user.telegram_id}


@app.post("/api/v1/internal/manual-links")
def manual_link_remnawave_user(
    payload: ManualLinkRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    if (
        not settings.manual_link_write_enabled
        or settings.remnawave_mode != "production"
    ):
        raise HTTPException(status_code=503, detail="Manual Remnawave linking is disabled")
    if payload.actor_telegram_id not in settings.manual_link_admin_telegram_id_set:
        raise HTTPException(status_code=403, detail="Manual linking is not allowed for this operator")
    identifier = payload.identifier.strip()
    if (
        payload.actor_telegram_id <= 0
        or payload.target_telegram_id <= 0
        or not identifier
        or len(identifier) > 160
    ):
        raise HTTPException(status_code=400, detail="Invalid manual link request")
    try:
        remote = link_manual_remnawave_user(
            session,
            actor_telegram_id=payload.actor_telegram_id,
            target_telegram_id=payload.target_telegram_id,
            identifier=identifier,
            gateway=HttpRemnawaveGateway(settings),
        )
    except ManualLinkConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ReadOnlyOperationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"Remnawave rejected the manual link ({error.response.status_code})") from error
    return {
        "status": "linked",
        "remnawave_user_uuid": str(remote.get("uuid") or ""),
        "username": str(remote.get("username") or ""),
    }


@app.post("/api/v1/internal/support-references/lookup")
def lookup_support_reference(
    payload: SupportReferenceLookupRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    if payload.actor_telegram_id not in settings.manual_link_admin_telegram_id_set:
        raise HTTPException(status_code=403, detail="Support lookup is not allowed for this operator")

    support_reference = payload.support_reference.strip().upper()
    if not re.fullmatch(r"RES-[A-Z2-7]{12}", support_reference):
        raise HTTPException(status_code=400, detail="Invalid support reference")

    audit_event = session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.event_type.in_(
                {"payment.confirmed", "payment.failed", "payment.chargeback"}
            ),
            AuditEvent.metadata_json["support_reference"].as_string()
            == support_reference,
        )
        .order_by(AuditEvent.created_at.desc())
    )
    if audit_event is None or audit_event.user_id is None:
        raise HTTPException(status_code=404, detail="Support reference was not found")

    user = session.get(User, audit_event.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Support reference owner was not found")

    mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    )
    remote: dict | None = None
    if settings.remnawave_mode != "mock":
        try:
            remote = remnawave_user_for(session, user)
        except (httpx.HTTPError, RuntimeError):
            remote = None

    remnawave_uuid = str(
        (remote or {}).get("uuid")
        or (mapping.remnawave_user_uuid if mapping is not None else "")
    )
    remnawave_username = str(
        (remote or {}).get("username")
        or (mapping.remnawave_username if mapping is not None else "")
    )
    metadata = audit_event.metadata_json or {}
    return {
        "support_reference": support_reference,
        "user": {
            "telegram_id": user.telegram_id,
            "display_name": user.display_name,
            "segment": user.segment,
            "status": user.status,
        },
        "payment_event": {
            "type": audit_event.event_type,
            "created_at": audit_event.created_at,
            "amount_kopeks": metadata.get("amount_kopeks"),
            "period_days": metadata.get("period_days"),
        },
        "remnawave": {
            "found": bool(remnawave_uuid),
            "uuid": remnawave_uuid or None,
            "username": remnawave_username or None,
            "status": str((remote or {}).get("status") or "") or None,
            "expires_at": (remote or {}).get("expireAt"),
            "device_limit": (remote or {}).get("hwidDeviceLimit"),
        },
    }


def support_relay_binding_payload(row: SupportRelayBinding, *, created: bool) -> dict:
    return {
        "id": row.id,
        "group_chat_id": row.group_chat_id,
        "group_message_id": row.group_message_id,
        "user_chat_id": row.user_chat_id,
        "user_message_id": row.user_message_id,
        "created_at": row.created_at,
        "created": created,
    }


def existing_support_relay_binding(
    session: Session,
    payload: SupportRelayBindingRequest,
) -> SupportRelayBinding | None:
    by_group_message = session.scalar(
        select(SupportRelayBinding).where(
            SupportRelayBinding.group_chat_id == payload.group_chat_id,
            SupportRelayBinding.group_message_id == payload.group_message_id,
        )
    )
    if by_group_message is not None:
        if (
            by_group_message.user_chat_id != payload.user_chat_id
            or by_group_message.user_message_id != payload.user_message_id
        ):
            raise HTTPException(
                status_code=409,
                detail="Support relay binding already points to another user message",
            )
        return by_group_message

    # A retry can copy the same source message to a new group message before it
    # learns that the first bind succeeded. The source message is the stable
    # idempotency key: return its original route and never retarget it.
    return session.scalar(
        select(SupportRelayBinding).where(
            SupportRelayBinding.user_chat_id == payload.user_chat_id,
            SupportRelayBinding.user_message_id == payload.user_message_id,
        )
    )


def support_relay_delivery_payload(
    row: SupportRelayDelivery,
    *,
    claimed: bool = False,
    marked: bool | None = None,
    released: bool | None = None,
) -> dict:
    result = {
        "group_chat_id": row.group_chat_id,
        "group_message_id": row.group_message_id,
        "status": row.status,
        "claimed": claimed,
        # Lease credentials are returned only to the worker that acquired the
        # claim. Other retries can observe state without stealing the lease.
        "lease_token": row.lease_token if claimed else None,
        "lease_until": row.lease_until,
        "delivered_message_id": row.delivered_message_id,
        "delivered_at": row.delivered_at,
    }
    if marked is not None:
        result["marked"] = marked
    if released is not None:
        result["released"] = released
    return result


@app.post("/api/v1/internal/support-relay/bindings")
def upsert_support_relay_binding(
    payload: SupportRelayBindingRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")

    existing = existing_support_relay_binding(session, payload)
    if existing is not None:
        return support_relay_binding_payload(existing, created=False)

    row = SupportRelayBinding(
        group_chat_id=payload.group_chat_id,
        group_message_id=payload.group_message_id,
        user_chat_id=payload.user_chat_id,
        user_message_id=payload.user_message_id,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # A concurrent retry may have inserted the same Telegram message after
        # the lookup above. Resolve that race as an idempotent replay, but
        # never let a collision silently retarget a support reply.
        session.rollback()
        existing = existing_support_relay_binding(session, payload)
        if existing is None:
            raise
        return support_relay_binding_payload(existing, created=False)
    session.refresh(row)
    return support_relay_binding_payload(row, created=True)


@app.get("/api/v1/internal/support-relay/bindings/resolve")
def resolve_support_relay_binding(
    group_chat_id: Annotated[int, Query(lt=0)],
    group_message_id: Annotated[int, Query(gt=0)],
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    row = session.scalar(
        select(SupportRelayBinding).where(
            SupportRelayBinding.group_chat_id == group_chat_id,
            SupportRelayBinding.group_message_id == group_message_id,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Support relay binding not found")
    return support_relay_binding_payload(row, created=False)


@app.post("/api/v1/internal/support-relay/deliveries/claim")
def claim_support_relay_delivery(
    payload: SupportRelayDeliveryClaimRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")

    key_filter = (
        SupportRelayDelivery.group_chat_id == payload.group_chat_id,
        SupportRelayDelivery.group_message_id == payload.group_message_id,
    )
    now = now_utc()
    lease_token = secrets.token_hex(16)
    lease_until = now + timedelta(seconds=payload.lease_seconds)
    row = session.scalar(select(SupportRelayDelivery).where(*key_filter))
    if row is None:
        row = SupportRelayDelivery(
            group_chat_id=payload.group_chat_id,
            group_message_id=payload.group_message_id,
            status="PROCESSING",
            lease_token=lease_token,
            lease_until=lease_until,
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            # Another worker inserted the claim concurrently. Read its state
            # and apply the same lease rules below.
            session.rollback()
            row = session.scalar(select(SupportRelayDelivery).where(*key_filter))
            if row is None:
                raise
        else:
            session.refresh(row)
            return support_relay_delivery_payload(row, claimed=True)

    if row.status in {"DELIVERED", "UNKNOWN"}:
        return support_relay_delivery_payload(row)

    # An expired in-flight delivery has an ambiguous Telegram side effect: the
    # copy may have succeeded even if its receipt was never stored. Freeze it
    # instead of reclaiming and risking a duplicate. A late worker can still
    # mark or explicitly release the same fenced claim token.
    unknown_result = session.execute(
        update(SupportRelayDelivery)
        .where(
            *key_filter,
            SupportRelayDelivery.status == "PROCESSING",
            SupportRelayDelivery.lease_token.is_not(None),
            SupportRelayDelivery.lease_until.is_not(None),
            SupportRelayDelivery.lease_until <= now,
        )
        .values(status="UNKNOWN", lease_until=None)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    if max(unknown_result.rowcount or 0, 0) == 1:
        session.expire_all()
        row = session.scalar(select(SupportRelayDelivery).where(*key_filter))
        if row is None:
            raise HTTPException(status_code=409, detail="Support relay delivery claim was lost")
        return support_relay_delivery_payload(row)

    # Only a claim explicitly released after a confirmed Telegram rejection
    # can be acquired again. The conditional UPDATE keeps concurrent workers
    # from sharing one delivery token.
    claim_result = session.execute(
        update(SupportRelayDelivery)
        .where(
            *key_filter,
            SupportRelayDelivery.status == "PROCESSING",
            SupportRelayDelivery.lease_token.is_(None),
            SupportRelayDelivery.lease_until.is_(None),
        )
        .values(lease_token=lease_token, lease_until=lease_until)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.expire_all()
    row = session.scalar(select(SupportRelayDelivery).where(*key_filter))
    if row is None:
        raise HTTPException(status_code=409, detail="Support relay delivery claim was lost")
    return support_relay_delivery_payload(
        row,
        claimed=max(claim_result.rowcount or 0, 0) == 1,
    )


@app.post("/api/v1/internal/support-relay/deliveries/mark-delivered")
def mark_support_relay_delivery(
    payload: SupportRelayDeliveryMarkRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")

    key_filter = (
        SupportRelayDelivery.group_chat_id == payload.group_chat_id,
        SupportRelayDelivery.group_message_id == payload.group_message_id,
    )
    delivered_at = now_utc()
    mark_result = session.execute(
        update(SupportRelayDelivery)
        .where(
            *key_filter,
            SupportRelayDelivery.status.in_(("PROCESSING", "UNKNOWN")),
            SupportRelayDelivery.lease_token == payload.lease_token,
        )
        .values(
            status="DELIVERED",
            lease_until=None,
            delivered_message_id=payload.delivered_message_id,
            delivered_at=delivered_at,
        )
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.expire_all()
    row = session.scalar(
        select(SupportRelayDelivery).where(*key_filter)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Support relay delivery not found")
    if max(mark_result.rowcount or 0, 0) == 1:
        return support_relay_delivery_payload(row, marked=True)

    token_matches = secrets.compare_digest(row.lease_token or "", payload.lease_token)
    if row.status == "DELIVERED":
        if token_matches and row.delivered_message_id == payload.delivered_message_id:
            return support_relay_delivery_payload(row, marked=False)
        raise HTTPException(
            status_code=409,
            detail="Support relay delivery already has another receipt",
        )
    raise HTTPException(status_code=409, detail="Support relay delivery lease is missing")


@app.post("/api/v1/internal/support-relay/deliveries/release")
def release_support_relay_delivery(
    payload: SupportRelayDeliveryReleaseRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")

    key_filter = (
        SupportRelayDelivery.group_chat_id == payload.group_chat_id,
        SupportRelayDelivery.group_message_id == payload.group_message_id,
    )
    release_result = session.execute(
        update(SupportRelayDelivery)
        .where(
            *key_filter,
            SupportRelayDelivery.status.in_(("PROCESSING", "UNKNOWN")),
            SupportRelayDelivery.lease_token == payload.lease_token,
        )
        .values(status="PROCESSING", lease_token=None, lease_until=None)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.expire_all()
    row = session.scalar(
        select(SupportRelayDelivery).where(*key_filter)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Support relay delivery not found")
    if max(release_result.rowcount or 0, 0) == 1:
        return support_relay_delivery_payload(row, released=True)
    if row.status == "DELIVERED":
        raise HTTPException(status_code=409, detail="Support relay delivery is already complete")
    raise HTTPException(status_code=409, detail="Support relay delivery lease is missing")


@app.delete("/api/v1/internal/support-relay/bindings")
def prune_support_relay_bindings(
    retention_days: Annotated[int, Query(ge=1, le=365)],
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    cutoff = now_utc() - timedelta(days=retention_days)
    result = session.execute(
        delete(SupportRelayBinding).where(SupportRelayBinding.created_at < cutoff)
    )
    delivery_result = session.execute(
        delete(SupportRelayDelivery).where(SupportRelayDelivery.created_at < cutoff)
    )
    session.commit()
    return {
        "deleted": max(result.rowcount or 0, 0),
        "deleted_deliveries": max(delivery_result.rowcount or 0, 0),
        "retention_days": retention_days,
    }


@app.post("/api/v1/auth/email/start")
def start_email_login(payload: EmailUpdateRequest, session: SessionDep) -> dict:
    email = normalize_email(payload.email)
    user = session.scalar(select(User).where(User.email == email, User.status == "ACTIVE"))
    challenge, code = create_email_challenge(
        session,
        user,
        email,
        purpose="LOGIN",
        subject="Код входа в RES Connect",
        body_prefix="Ваш код входа в личный кабинет RES Connect",
    )
    result = {"request_id": challenge.id, "expires_in": settings.email_otp_ttl_seconds}
    if settings.demo_mode and user is not None:
        result["demo_code"] = code
    return result


@app.post("/api/v1/auth/email/verify")
def verify_email_login(payload: EmailChallengeVerifyRequest, session: SessionDep) -> dict:
    user = verify_email_login_challenge(session, payload.request_id, payload.code)
    return authenticated_session_payload(session, user)


@app.get("/api/v1/auth/session")
def current_session(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    return authenticated_session_payload(session, user)


@app.post("/api/v1/auth/logout", status_code=204)
def logout(
    session: SessionDep,
    user: Annotated[User, Depends(current_user)],
) -> None:
    user.session_version += 1
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="auth.session.revoked",
            metadata_json={},
        )
    )
    session.commit()


def remnawave_device_payload(device: dict) -> dict:
    return {
        "id": str(device.get("hwid") or device.get("id") or ""),
        "display_name": device.get("deviceModel") or device.get("deviceName") or "Устройство",
        "device_os": device.get("platform") or device.get("os") or "Unknown",
        "device_model": device.get("deviceModel"),
        "app_name": device.get("app") or device.get("appName"),
        "app_version": device.get("appVersion"),
        "last_seen_at": device.get("updatedAt") or device.get("lastSeenAt"),
        "source": "remnawave",
    }


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "RES Connect API", "remnawave_mode": settings.remnawave_mode}


@app.get("/ready")
def ready(session: SessionDep) -> dict:
    session.execute(text("SELECT 1"))
    return {"status": "ready", "database": "ok", "demo_mode": settings.demo_mode, "payments_enabled": settings.payments_enabled}


@app.post("/api/v1/auth/telegram")
def telegram_auth(payload: TelegramAuthRequest, session: SessionDep, x_bot_secret: Annotated[str | None, Header()] = None) -> dict:
    if payload.init_data:
        try:
            telegram_user = validate_telegram_init_data(payload.init_data, settings)
        except AuthenticationError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        display_name = " ".join(filter(None, [telegram_user.get("first_name"), telegram_user.get("last_name")])) or "Пользователь"
        user = get_or_create_telegram_user(session, int(telegram_user["id"]), display_name)
        photo_url = telegram_user.get("photo_url")
        if isinstance(photo_url, str) and photo_url.startswith("https://"):
            user.telegram_photo_url = photo_url[:2048]
        user.display_name = display_name
        session.commit()
    elif payload.telegram_id and (settings.demo_mode or x_bot_secret == settings.bot_service_secret):
        user = get_or_create_telegram_user(session, payload.telegram_id, payload.display_name)
    else:
        raise HTTPException(status_code=401, detail="Valid Telegram initData is required")
    require_active_user(user)
    return authenticated_session_payload(session, user)


@app.post("/api/v1/internal/bot-start")
def bot_start(
    payload: BotStartRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    try:
        user, _ = register_bot_start(
            session,
            payload.telegram_id,
            payload.display_name,
            trials_enabled=settings.trials_enabled,
            duration_hours=settings.trial_duration_hours,
            device_limit=settings.trial_default_device_limit,
        )
    except TrialServiceError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    result = authenticated_session_payload(session, user)
    result["trial"] = _trial_status_for_user(
        session,
        user,
        legal_complete=bool(consent_payload(session, user)["complete"]),
    )
    return result


@app.post("/api/v1/auth/telegram/oidc/start", status_code=201)
def start_telegram_oidc_login(session: SessionDep, response: Response, request: Request) -> dict:
    if not settings.telegram_oidc_enabled or not settings.telegram_oidc_configured:
        raise HTTPException(status_code=503, detail="Telegram Login is not configured")
    now = now_utc()
    client_ip_hash = enforce_telegram_oidc_start_limit(session, request, now)
    state = secrets.token_urlsafe(32)
    browser_binding = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    nonce = telegram_oidc_nonce(state)
    session.add(
        TelegramOIDCLoginRequest(
            state_hash=token_hash(state),
            browser_binding_hash=token_hash(browser_binding),
            client_ip_hash=client_ip_hash,
            code_verifier=code_verifier,
            nonce_hash=token_hash(nonce),
            status="PENDING",
            created_at=now,
            expires_at=now + timedelta(seconds=settings.telegram_browser_login_ttl_seconds),
        )
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        TELEGRAM_OIDC_BINDING_COOKIE,
        browser_binding,
        max_age=settings.telegram_browser_login_ttl_seconds,
        httponly=True,
        secure=settings.app_env == "production",
        samesite="lax",
        path="/api/v1/auth/telegram/oidc",
    )
    authorization_params = {
        "client_id": settings.telegram_oidc_client_id or "",
        "redirect_uri": settings.telegram_oidc_redirect_uri,
        "response_type": "code",
        "scope": "openid profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": create_pkce_code_challenge(code_verifier),
        "code_challenge_method": "S256",
    }
    authorization_url = f"{TELEGRAM_OIDC_AUTHORIZATION_URL}?{urlencode(authorization_params)}"
    return {
        "authorization_url": authorization_url,
        "expires_in": settings.telegram_browser_login_ttl_seconds,
    }


@app.get("/api/v1/auth/telegram/oidc/callback", include_in_schema=False)
def complete_telegram_oidc_login(
    session: SessionDep,
    state: Annotated[str | None, Query(max_length=128)] = None,
    code: Annotated[str | None, Query(max_length=2048)] = None,
    error: Annotated[str | None, Query(max_length=128)] = None,
    browser_binding: Annotated[str | None, Cookie(alias=TELEGRAM_OIDC_BINDING_COOKIE)] = None,
) -> RedirectResponse:
    if error:
        return telegram_oidc_error_redirect("cancelled")
    if (
        not settings.telegram_oidc_enabled
        or not settings.telegram_oidc_configured
        or not state
        or not code
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", state)
    ):
        return telegram_oidc_error_redirect("invalid")
    query = select(TelegramOIDCLoginRequest).where(
        TelegramOIDCLoginRequest.state_hash == token_hash(state),
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    login_request = session.scalar(query)
    if login_request is None:
        return telegram_oidc_error_redirect("expired")
    if (
        not browser_binding
        or not secrets.compare_digest(
            token_hash(browser_binding),
            login_request.browser_binding_hash,
        )
    ):
        return telegram_oidc_error_redirect("invalid")
    if is_expired(login_request.expires_at):
        login_request.status = "EXPIRED"
        login_request.code_verifier = ""
        session.commit()
        return telegram_oidc_error_redirect("expired")
    if login_request.status != "PENDING":
        return telegram_oidc_error_redirect("expired")

    nonce = telegram_oidc_nonce(state)
    if not secrets.compare_digest(token_hash(nonce), login_request.nonce_hash):
        login_request.status = "FAILED"
        login_request.code_verifier = ""
        session.commit()
        return telegram_oidc_error_redirect("invalid")
    try:
        claims = exchange_telegram_oidc_code(
            code=code,
            code_verifier=login_request.code_verifier,
            expected_nonce=nonce,
        )
        raw_telegram_id = claims.get("id")
        if isinstance(raw_telegram_id, bool):
            raise ValueError("Telegram user id is invalid")
        telegram_id = int(raw_telegram_id)
        if telegram_id <= 0:
            raise ValueError("Telegram user id is invalid")
    except (AuthenticationError, TypeError, ValueError):
        login_request.status = "FAILED"
        login_request.code_verifier = ""
        session.commit()
        return telegram_oidc_error_redirect("failed")

    display_name = str(
        claims.get("name") or claims.get("preferred_username") or f"Telegram {telegram_id}"
    ).strip()[:160]
    if not display_name:
        display_name = f"Telegram {telegram_id}"
    user = get_or_create_telegram_user(
        session,
        telegram_id,
        display_name,
        commit=False,
    )
    photo_url = claims.get("picture")
    if isinstance(photo_url, str) and photo_url.startswith("https://"):
        user.telegram_photo_url = photo_url[:2048]
    user.display_name = display_name
    try:
        require_active_user(user)
    except HTTPException:
        login_request.status = "FAILED"
        login_request.code_verifier = ""
        session.commit()
        return telegram_oidc_error_redirect("denied")
    handoff = secrets.token_urlsafe(32)
    login_request.status = "APPROVED"
    login_request.code_verifier = ""
    login_request.user_id = user.id
    login_request.handoff_hash = token_hash(handoff)
    login_request.completed_at = now_utc()
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="auth.telegram.oidc.approved",
            metadata_json={"provider": "telegram"},
        )
    )
    session.commit()
    return RedirectResponse(
        telegram_oidc_return_url("telegram_oidc", handoff),
        status_code=303,
    )


@app.post("/api/v1/auth/telegram/oidc/consume")
def consume_telegram_oidc_login(
    payload: TelegramOIDCConsumeRequest,
    session: SessionDep,
    response: Response,
    browser_binding: Annotated[str | None, Cookie(alias=TELEGRAM_OIDC_BINDING_COOKIE)] = None,
) -> dict:
    if not settings.telegram_oidc_enabled:
        raise HTTPException(status_code=503, detail="Telegram Login is not configured")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", payload.handoff):
        raise HTTPException(status_code=400, detail="Invalid Telegram Login handoff")
    query = select(TelegramOIDCLoginRequest).where(
        TelegramOIDCLoginRequest.handoff_hash == token_hash(payload.handoff),
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    login_request = session.scalar(query)
    if login_request is None or is_expired(login_request.expires_at):
        if login_request is not None:
            login_request.status = "EXPIRED"
            login_request.code_verifier = ""
            session.commit()
        raise HTTPException(status_code=410, detail="Telegram Login handoff expired")
    if login_request.status != "APPROVED" or not login_request.user_id:
        raise HTTPException(status_code=410, detail="Telegram Login handoff is no longer active")
    if (
        not browser_binding
        or not secrets.compare_digest(
            token_hash(browser_binding),
            login_request.browser_binding_hash,
        )
    ):
        raise HTTPException(status_code=401, detail="Telegram Login browser binding is invalid")
    user = session.get(User, login_request.user_id)
    if user is None:
        raise HTTPException(status_code=410, detail="Telegram Login user no longer exists")
    require_active_user(user)
    login_request.status = "CONSUMED"
    login_request.consumed_at = now_utc()
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="auth.telegram.oidc.signed_in",
            metadata_json={"provider": "telegram"},
        )
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(TELEGRAM_OIDC_BINDING_COOKIE, path="/api/v1/auth/telegram/oidc")
    return authenticated_session_payload(session, user)


@app.post("/api/v1/auth/telegram/start", status_code=201)
def start_telegram_browser_login(session: SessionDep, response: Response) -> dict:
    now = now_utc()
    session.execute(
        delete(TelegramLoginRequest).where(
            TelegramLoginRequest.expires_at < now,
        )
    )
    request_id = secrets.token_urlsafe(18)
    poll_secret = secrets.token_urlsafe(32)
    session.add(
        TelegramLoginRequest(
            id=request_id,
            poll_secret_hash=hashlib.sha256(poll_secret.encode()).hexdigest(),
            status="PENDING",
            created_at=now,
            expires_at=now + timedelta(seconds=settings.telegram_browser_login_ttl_seconds),
        )
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {
        "request_id": request_id,
        "poll_secret": poll_secret,
        "bot_url": f"https://t.me/{settings.bot_username}?start=webauth_{request_id}",
        "expires_in": settings.telegram_browser_login_ttl_seconds,
    }


@app.post("/api/v1/auth/telegram/approve")
def approve_telegram_browser_login(
    payload: TelegramLoginApproveRequest,
    session: SessionDep,
    x_bot_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(x_bot_secret or "", settings.bot_service_secret):
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", payload.request_id)
        or payload.telegram_id <= 0
        or not payload.display_name.strip()
    ):
        raise HTTPException(status_code=400, detail="Invalid Telegram login request")

    query = select(TelegramLoginRequest).where(
        TelegramLoginRequest.id == payload.request_id,
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    login_request = session.scalar(query)
    if login_request is None or is_expired(login_request.expires_at):
        raise HTTPException(status_code=410, detail="Login request expired")
    if login_request.status == "APPROVED" and login_request.user_id:
        approved_user = session.get(User, login_request.user_id)
        if approved_user and approved_user.telegram_id == payload.telegram_id:
            return {"status": "approved"}
        raise HTTPException(status_code=409, detail="Login request already approved")
    if login_request.status != "PENDING":
        raise HTTPException(status_code=410, detail="Login request is no longer active")

    user = get_or_create_telegram_user(
        session,
        payload.telegram_id,
        payload.display_name.strip()[:160],
    )
    require_active_user(user)
    login_request.status = "APPROVED"
    login_request.user_id = user.id
    login_request.approved_at = now_utc()
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="auth.telegram.browser.approved",
            metadata_json={"request_id": login_request.id},
        )
    )
    session.commit()
    return {"status": "approved"}


@app.post("/api/v1/auth/telegram/status/{request_id}")
def poll_telegram_browser_login(
    request_id: str,
    payload: TelegramLoginPollRequest,
    session: SessionDep,
    response: Response,
) -> dict:
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", request_id)
        or not 32 <= len(payload.poll_secret) <= 128
    ):
        raise HTTPException(status_code=400, detail="Invalid Telegram login request")
    query = select(TelegramLoginRequest).where(
        TelegramLoginRequest.id == request_id,
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    login_request = session.scalar(query)
    if login_request is None:
        raise HTTPException(status_code=410, detail="Login request expired")
    received_secret_hash = hashlib.sha256(payload.poll_secret.encode()).hexdigest()
    if not secrets.compare_digest(received_secret_hash, login_request.poll_secret_hash):
        raise HTTPException(status_code=401, detail="Invalid polling secret")
    if is_expired(login_request.expires_at):
        login_request.status = "EXPIRED"
        session.commit()
        raise HTTPException(status_code=410, detail="Login request expired")
    if login_request.status == "PENDING":
        response.status_code = 202
        response.headers["Cache-Control"] = "no-store"
        return {"status": "pending"}
    if login_request.status != "APPROVED" or not login_request.user_id:
        raise HTTPException(status_code=410, detail="Login request is no longer active")

    user = session.get(User, login_request.user_id)
    if user is None:
        raise HTTPException(status_code=410, detail="Login user no longer exists")
    require_active_user(user)
    login_request.status = "CONSUMED"
    login_request.consumed_at = now_utc()
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="auth.telegram.browser.signed_in",
            metadata_json={"request_id": login_request.id},
        )
    )
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return authenticated_session_payload(session, user)


@app.get("/api/v1/me")
def me(user: Annotated[User, Depends(current_user)]) -> dict:
    return user_payload(user)


@app.post("/api/v1/me/email/start")
def update_my_email(payload: EmailUpdateRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    try:
        require_manageable(user, "update_email")
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    email = normalize_email(payload.email)
    existing = session.scalar(select(User).where(User.email == email, User.id != user.id))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Этот email уже используется")
    challenge, code = create_email_challenge(
        session,
        user,
        email,
        purpose="LINK",
        subject="Код подтверждения email RES Connect",
        body_prefix="Ваш код подтверждения email RES Connect",
    )
    result = {"request_id": challenge.id, "expires_in": settings.email_otp_ttl_seconds}
    if settings.demo_mode:
        result["demo_code"] = code
    return result


@app.post("/api/v1/me/email/verify")
def verify_my_email(payload: EmailChallengeVerifyRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    try:
        require_manageable(user, "update_email")
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    _, verified_user = verify_email_challenge(session, payload.request_id, payload.code, user.id)
    if settings.remnawave_write_enabled:
        try:
            remote_uuid = remnawave_email_sync_uuid(session, verified_user)
            if remote_uuid:
                HttpRemnawaveGateway(settings).update_user_email(
                    remote_uuid,
                    verified_user.email or "",
                )
        except (PermissionError, httpx.HTTPError):
            pass
    return user_payload(verified_user)


@app.get("/api/v1/me/consents")
def my_consents(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    return consent_payload(session, user)


@app.post("/api/v1/me/consents")
def accept_consent(payload: ConsentRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    required = {"terms": settings.terms_version, "privacy": settings.privacy_version, "personal_data": settings.personal_data_consent_version}
    if required.get(payload.document_type) != payload.document_version:
        raise HTTPException(status_code=400, detail="Unknown or outdated document version")
    existing = session.scalar(select(ConsentGrant).where(ConsentGrant.user_id == user.id, ConsentGrant.document_type == payload.document_type, ConsentGrant.document_version == payload.document_version))
    if existing is None:
        session.add(ConsentGrant(user_id=user.id, document_type=payload.document_type, document_version=payload.document_version, source=payload.source[:30]))
        session.add(AuditEvent(user_id=user.id, event_type="legal.consent.accepted", metadata_json={"document_type": payload.document_type, "document_version": payload.document_version, "source": payload.source[:30]}))
        session.commit()
    return consent_payload(session, user)


@app.get("/api/v1/me/subscription")
def my_subscription(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    remote = remnawave_user_for(session, user)
    if remote is not None:
        payload = remnawave_subscription_payload(remote)
        payload["devices_count"] = len(
            HttpRemnawaveGateway(settings).get_user_devices(str(remote["uuid"]))
        )
        return payload
    payload = subscription_payload(active_subscription(session, user.id))
    payload["devices_count"] = session.scalar(select(func.count(Device.id)).where(Device.user_id == user.id)) or 0
    payload["last_activity"] = now_utc()
    return payload


@app.post("/api/v1/me/provision")
def provision_my_subscription(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    if not settings.commercial_provisioning_enabled:
        raise HTTPException(status_code=503, detail="Commercial provisioning is not enabled")
    try:
        local_subscription = active_subscription(session, user.id)
        if local_subscription is None or local_subscription.status not in {SubscriptionStatus.TRIAL.value, SubscriptionStatus.ACTIVE.value}:
            raise HTTPException(status_code=403, detail="An active or promo trial subscription is required")
        is_trial = local_subscription.status == SubscriptionStatus.TRIAL.value
        squad_uuids = [settings.remnawave_trial_squad_uuid] if is_trial and settings.remnawave_trial_squad_uuid else settings.remnawave_commercial_squad_uuid_list
        if not squad_uuids:
            raise HTTPException(status_code=503, detail="Remnawave squad is not configured for this subscription type")
        remote = provision_commercial_user(
            session,
            user,
            HttpRemnawaveGateway(settings),
            squad_uuids,
            settings.commercial_trial_days,
            settings.commercial_default_device_limit,
        )
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ReadOnlyOperationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"Remnawave rejected provisioning ({error.response.status_code})") from error
    return remnawave_subscription_payload(remote)


def _require_trials_enabled() -> None:
    if not settings.trials_enabled:
        raise HTTPException(status_code=503, detail="Trial activation is disabled")


def _fulfill_reserved_trial(session: Session, user: User, claim: TrialClaim) -> dict:
    try:
        fulfilled = fulfill_trial_claim(
            session,
            user,
            claim,
            fulfillment_url=settings.trial_fulfillment_url,
            trial_fulfillment_secret=settings.trial_fulfillment_secret,
            timeout_seconds=settings.trial_fulfillment_timeout_seconds,
        )
    except TrialFulfillmentBlocked as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except TrialFulfillmentUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    payload = _trial_status_for_user(
        session,
        user,
        legal_complete=True,
    )
    # Return the entitlement just activated.  The status endpoint can prefer a
    # still-live promo over the welcome offer, but this response must remain
    # stable for the caller that submitted the activation.
    payload.update(
        state=fulfilled.state,
        source=fulfilled.source,
        expires_at=fulfilled.expires_at,
        subscription_url=fulfilled.subscription_url,
        duration_hours=fulfilled.duration_hours,
        device_limit=fulfilled.device_limit,
    )
    return payload


@app.get("/api/v1/me/trial")
def my_trial(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    return _trial_status_for_user(
        session,
        user,
        legal_complete=bool(consent_payload(session, user)["complete"]),
    )


@app.post("/api/v1/me/trial/dismiss")
def dismiss_my_trial(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    _require_trials_enabled()
    dismiss_trial_offer(session, user)
    return _trial_status_for_user(
        session,
        user,
        legal_complete=bool(consent_payload(session, user)["complete"]),
    )


@app.post("/api/v1/me/trial/claim")
def claim_my_trial(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    _require_trials_enabled()
    legal_complete = bool(consent_payload(session, user)["complete"])
    eligibility = _trial_status_for_user(
        session,
        user,
        legal_complete=legal_complete,
    )
    if legal_complete and eligibility.get("reason") == "ELIGIBILITY_UNAVAILABLE":
        raise HTTPException(
            status_code=503,
            detail="Проверка доступности пробного периода временно недоступна",
        )
    if (
        legal_complete
        and str(eligibility.get("state") or "").upper() in {"NONE", "AVAILABLE"}
        and not eligibility.get("offer_available")
    ):
        raise HTTPException(status_code=409, detail="Пробное предложение недоступно")
    try:
        claim = reserve_onboarding_trial(
            session,
            user,
            legal_complete=legal_complete,
        )
    except TrialServiceError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    return _fulfill_reserved_trial(session, user, claim)


@app.post("/api/v1/me/trial/redeem")
@app.post("/api/v1/me/promo-codes/redeem")
def redeem_trial(payload: PromoRedeemRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    _require_trials_enabled()
    try:
        enforce_promo_redeem_rate_limit(
            session,
            user,
            payload.code,
            promo_secret=settings.promo_code_secret,
            legacy_session_secret=settings.session_secret,
            max_attempts=settings.promo_redeem_max_attempts_per_15m,
        )
        claim = reserve_promo_trial(
            session,
            user,
            payload.code,
            promo_secret=settings.promo_code_secret,
            legacy_session_secret=settings.session_secret,
            legal_complete=bool(consent_payload(session, user)["complete"]),
        )
    except TrialServiceError as error:
        headers = {"Retry-After": "900"} if error.status_code == 429 else None
        raise HTTPException(
            status_code=error.status_code,
            detail=str(error),
            headers=headers,
        ) from error
    return _fulfill_reserved_trial(session, user, claim)


@app.post("/api/v1/admin/promo-codes", dependencies=[Depends(admin_guard)])
def create_promo_code(payload: PromoCreateRequest, session: SessionDep) -> dict:
    if (
        not 1 <= payload.trial_days <= 60
        or not 1 <= payload.device_limit <= 10
        or not 1 <= payload.max_redemptions <= 1_000_000
    ):
        raise HTTPException(status_code=400, detail="Invalid promo code parameters")
    try:
        normalized_code = normalize_promo_code(payload.code)
    except TrialServiceError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    code_hash = promo_code_hash(normalized_code, settings.promo_code_secret)
    legacy_hash = hashlib.sha256(
        f"{settings.session_secret}:{normalized_code}".encode()
    ).hexdigest()
    if session.scalar(select(PromoCode).where(PromoCode.code_hash.in_([code_hash, legacy_hash]))):
        raise HTTPException(status_code=409, detail="Promo code already exists")
    promo = PromoCode(code_hash=code_hash, label=payload.label[:100], trial_days=payload.trial_days, device_limit=payload.device_limit, max_redemptions=payload.max_redemptions)
    session.add(promo)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="Promo code already exists") from error
    session.refresh(promo)
    return {"id": promo.id, "label": promo.label, "trial_days": promo.trial_days, "device_limit": promo.device_limit, "max_redemptions": promo.max_redemptions}


@app.get("/api/v1/me/devices")
def my_devices(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> list[dict]:
    remote = remnawave_user_for(session, user)
    if remote is not None:
        devices = HttpRemnawaveGateway(settings).get_user_devices(str(remote["uuid"]))
        return [remnawave_device_payload(device) for device in devices]
    devices = session.scalars(select(Device).where(Device.user_id == user.id).order_by(Device.last_seen_at.desc())).all()
    return [{"id": d.id, "display_name": d.display_name, "device_os": d.device_os, "device_model": d.device_model, "app_name": d.app_name, "app_version": d.app_version, "last_seen_at": d.last_seen_at} for d in devices]


@app.get("/api/v1/me/statistics")
def my_statistics(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    remote = remnawave_user_for(session, user)
    if remote is None:
        subscription = active_subscription(session, user.id)
        used = subscription.used_traffic_bytes if subscription else 0
        return {"categories": [], "traffic": [], "top_nodes": [], "used_traffic_bytes": used, "requests_count": 0, "last_request_at": None}
    gateway = HttpRemnawaveGateway(settings)
    end = now_utc().date()
    start = end - timedelta(days=13)
    try:
        bandwidth = gateway.get_user_bandwidth_series(str(remote["uuid"]), start.isoformat(), end.isoformat())
        history = gateway.get_user_request_history(str(remote["uuid"]))
    except httpx.HTTPError:
        bandwidth, history = {}, []
    traffic = bandwidth.get("sparklineData") or []
    if not traffic and bandwidth.get("series"):
        length = max((len(row.get("data", [])) for row in bandwidth["series"]), default=0)
        traffic = [sum((row.get("data", [0] * length) + [0] * length)[index] for row in bandwidth["series"]) for index in range(length)]
    return {
        "categories": bandwidth.get("categories") or [],
        "traffic": traffic,
        "top_nodes": bandwidth.get("topNodes") or [],
        "used_traffic_bytes": (remote.get("userTraffic") or {}).get("usedTrafficBytes") or 0,
        "requests_count": len(history),
        "last_request_at": history[0].get("requestAt") if history else None,
    }


@app.delete("/api/v1/me/devices/{device_id}")
def remove_device(device_id: str, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    try:
        require_manageable(user, "delete_device")
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error

    try:
        remote = remnawave_user_for(session, user)
        if remote is not None:
            remote_uuid = str(remote.get("uuid") or "").strip()
            if not remote_uuid:
                raise HTTPException(status_code=502, detail="Remnawave returned an invalid user")
            gateway = HttpRemnawaveGateway(settings)
            devices = gateway.get_user_devices(remote_uuid)
            device = next(
                (
                    candidate
                    for candidate in devices
                    if str(candidate.get("hwid") or candidate.get("id") or "") == device_id
                ),
                None,
            )
            if device is None:
                raise HTTPException(status_code=404, detail="Device not found")
            hwid = str(device.get("hwid") or device.get("id") or "")
            remaining = gateway.delete_user_device(remote_uuid, hwid)
            payload = [remnawave_device_payload(candidate) for candidate in remaining]
            session.add(
                AuditEvent(
                    user_id=user.id,
                    event_type="device.deleted",
                    metadata_json={
                        "device_id_hash": hashlib.sha256(device_id.encode()).hexdigest(),
                        "source": "remnawave",
                    },
                )
            )
            session.commit()
            return {"status": "deleted", "devices": payload, "devices_count": len(payload)}
    except ReadOnlyOperationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except httpx.HTTPStatusError as error:
        status_code = 404 if error.response.status_code == 404 else 502
        detail = "Device not found" if status_code == 404 else f"Remnawave rejected device deletion ({error.response.status_code})"
        raise HTTPException(status_code=status_code, detail=detail) from error

    device = session.get(Device, device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(status_code=404, detail="Device not found")
    session.delete(device)
    session.add(AuditEvent(user_id=user.id, event_type="device.deleted", metadata_json={"device_id": device_id}))
    session.commit()
    remaining = session.scalars(
        select(Device).where(Device.user_id == user.id).order_by(Device.last_seen_at.desc())
    ).all()
    payload = [
        {
            "id": candidate.id,
            "display_name": candidate.display_name,
            "device_os": candidate.device_os,
            "device_model": candidate.device_model,
            "app_name": candidate.app_name,
            "app_version": candidate.app_version,
            "last_seen_at": candidate.last_seen_at,
        }
        for candidate in remaining
    ]
    return {"status": "deleted", "devices": payload, "devices_count": len(payload)}


@app.post("/api/v1/me/devices/reset")
def reset_devices(session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    require_manageable(user, "reset_devices")
    count = session.scalar(select(func.count(Device.id)).where(Device.user_id == user.id)) or 0
    session.execute(delete(Device).where(Device.user_id == user.id))
    session.add(AuditEvent(user_id=user.id, event_type="devices.reset", metadata_json={"count": count}))
    session.commit()
    return {"status": "reset", "deleted": count}


@app.get("/api/v1/tariffs")
def tariffs(session: SessionDep) -> list[dict]:
    rows = session.scalars(select(Tariff).where(Tariff.is_active.is_(True)).order_by(Tariff.price)).all()
    return [{"code": t.code, "name": t.name, "description": t.description, "duration_days": t.duration_days, "price": float(t.price), "currency": t.currency, "device_limit": t.device_limit, "extra_device_price": float(t.extra_device_price), "traffic_limit_bytes": t.traffic_limit_bytes} for t in rows]


@app.get("/api/v1/client-apps")
def client_apps(session: SessionDep, user: Annotated[User, Depends(current_user)], platform: str | None = Query(default=None)) -> list[dict]:
    filters = [ClientApp.is_enabled.is_(True), ClientApp.verification_status == VerificationStatus.VERIFIED.value, ClientApp.hwid_supported.is_(True)]
    rows = session.scalars(select(ClientApp).where(*filters)).all()
    if platform:
        rows = [row for row in rows if platform.lower() in [p.lower() for p in row.platforms]]
    return [{"code": row.code, "name": row.name, "platforms": row.platforms, "hwid_supported": row.hwid_supported, "hwid_enabled_by_default": row.hwid_enabled_by_default, "recommended": row.code == "happ", "access_policy": "hwid_required", "minimum_version": row.minimum_version, "installation_url": row.installation_url} for row in rows]


@app.post("/api/v1/internal/notifications/sweep")
def notification_sweep(session: SessionDep, x_bot_secret: Annotated[str | None, Header()] = None) -> dict:
    if x_bot_secret != settings.bot_service_secret:
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    queued = schedule_subscription_reminders(session)
    if settings.remnawave_mode != "mock":
        try:
            remote_users = HttpRemnawaveGateway(settings).list_users()
        except httpx.HTTPError:
            remote_users = []
        telegram_ids = [int(str(row.get("telegramId"))) for row in remote_users if str(row.get("telegramId") or "").isdigit()]
        local_users = session.scalars(select(User).where(User.telegram_id.in_(telegram_ids))).all() if telegram_ids else []
        by_telegram_id = {str(user.telegram_id): user for user in local_users}
        for remote in remote_users:
            user = by_telegram_id.get(str(remote.get("telegramId") or ""))
            raw_expiry = remote.get("expireAt") or remote.get("expiresAt")
            if user is None or not raw_expiry or str(remote.get("status") or "ACTIVE").upper() not in {"ACTIVE", "TRIAL"}:
                continue
            try:
                expires_at = datetime.fromisoformat(str(raw_expiry).replace("Z", "+00:00"))
            except ValueError:
                continue
            queued += enqueue_expiry_reminder(session, user, f"remnawave:{remote.get('uuid')}", expires_at)
        session.commit()
    return {"queued": queued}


@app.post("/api/v1/internal/payment-events")
def payment_event(
    payload: PaymentEventRequest,
    session: SessionDep,
    x_payment_event_secret: Annotated[str | None, Header()] = None,
) -> dict:
    if not secrets.compare_digest(
        x_payment_event_secret or "",
        settings.payment_event_secret,
    ):
        raise HTTPException(status_code=401, detail="Invalid payment event secret")
    purchase_kind = payload.purchase_kind.upper()
    subscription_amount = (
        PAYMENT_PERIOD_PRICES_KOPEKS.get(payload.period_days, 0)
        + payload.additional_devices * PAYMENT_EXTRA_DEVICE_PRICE_KOPEKS
    )
    subscription_event = (
        purchase_kind == "SUBSCRIPTION"
        and payload.period_days in PAYMENT_PERIOD_PRICES_KOPEKS
        and 0 <= payload.additional_devices <= PAYMENT_MAX_EXTRA_DEVICES
        and payload.amount_kopeks == subscription_amount
    )
    addon_event = (
        purchase_kind == "DEVICE_ADDON"
        and payload.period_days == 0
        and 1 <= payload.additional_devices <= PAYMENT_MAX_EXTRA_DEVICES
        and payload.amount_kopeks
        == payload.additional_devices * PAYMENT_EXTRA_DEVICE_PRICE_KOPEKS
    )
    if (
        payload.telegram_id <= 0
        or not re.fullmatch(r"RES-[A-Z2-7]{12}", payload.support_reference)
        or payload.amount_kopeks <= 0
        or not (subscription_event or addon_event)
    ):
        raise HTTPException(status_code=400, detail="Invalid payment event")
    event_copy = {
        "payment.confirmed": (
            "Оплата подтверждена",
            f"Оплата RES Connect подтверждена. Доступ на {payload.period_days} дн. готов. Номер обращения: {payload.support_reference}.",
        ),
        "payment.failed": (
            "Оплата не завершена",
            f"Оплата RES Connect не завершена. Если деньги списались, сообщите поддержке номер {payload.support_reference}.",
        ),
        "payment.chargeback": (
            "Платёж отменён",
            f"Платёж RES Connect отменён платёжным сервисом, доступ приостановлен. Номер обращения: {payload.support_reference}.",
        ),
        "payment.device_addon.confirmed": (
            "Дополнительные устройства подключены",
            f"Лимит увеличен на {payload.additional_devices}, срок не изменён. Номер обращения: {payload.support_reference}.",
        ),
        "payment.device_addon.chargeback": (
            "Доплата отменена",
            f"Доплата за дополнительные устройства отменена. Номер обращения: {payload.support_reference}.",
        ),
    }
    copy = event_copy.get(payload.event_type)
    allowed_types = (
        {"payment.confirmed", "payment.failed", "payment.chargeback"}
        if subscription_event
        else {"payment.device_addon.confirmed", "payment.device_addon.chargeback"}
    )
    if copy is None or payload.event_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Unknown payment event type")
    user = session.scalar(select(User).where(User.telegram_id == payload.telegram_id))
    if user is None:
        return {"queued": 0, "reason": "user_not_found"}
    queued = enqueue_user_event(
        session,
        user,
        event_type=payload.event_type,
        idempotency_key=f"{payload.event_type}:{payload.support_reference}",
        subject=copy[0],
        body=copy[1],
    )
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type=payload.event_type,
            metadata_json={
                "support_reference": payload.support_reference,
                "amount_kopeks": payload.amount_kopeks,
                "period_days": payload.period_days,
                "purchase_kind": purchase_kind,
                "additional_devices": payload.additional_devices,
            },
        )
    )
    session.commit()
    return {"queued": queued}


@app.post("/api/v1/internal/notifications/claim")
def notification_claim(payload: NotificationClaimRequest, session: SessionDep, x_bot_secret: Annotated[str | None, Header()] = None) -> list[dict]:
    if x_bot_secret != settings.bot_service_secret:
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    rows = claim_notifications(session, payload.worker_id, limit=payload.limit, lease_seconds=settings.notification_claim_lease_seconds)
    return [{"id": row.id, "channel": row.channel, "recipient": row.recipient, "subject": row.subject, "body": row.body, "event_type": row.event_type, "attempts": row.attempts} for row in rows]


@app.post("/api/v1/internal/notifications/{notification_id}/ack")
def notification_ack(notification_id: str, payload: NotificationAckRequest, session: SessionDep, x_bot_secret: Annotated[str | None, Header()] = None) -> dict:
    if x_bot_secret != settings.bot_service_secret:
        raise HTTPException(status_code=401, detail="Invalid bot secret")
    row = session.get(NotificationOutbox, notification_id)
    if row is None or row.worker_id != payload.worker_id[:80] or row.status != "PROCESSING":
        raise HTTPException(status_code=409, detail="Notification lease is missing")
    outcome = payload.outcome.upper()
    row.attempts += 1
    row.lease_until = None
    row.worker_id = None
    row.last_error = (payload.error or "")[:2000] or None
    if outcome == "SENT":
        row.status = "SENT"
        row.sent_at = now_utc()
    elif outcome == "FAILED" or row.attempts >= settings.notification_max_attempts:
        row.status = "FAILED"
    else:
        delay = max(5, min(payload.retry_after_seconds or 30 * (2 ** min(row.attempts, 6)), 3600))
        row.status = "PENDING"
        row.available_at = now_utc() + timedelta(seconds=delay)
    if row.event_type in SENSITIVE_CODE_EVENT_TYPES and row.status in {"SENT", "FAILED"}:
        row.body = "[redacted verification code]"
    session.commit()
    return {"status": row.status, "attempts": row.attempts}


@app.post("/api/v1/payments/mock/success")
def mock_success(payload: MockPaymentRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    if not settings.demo_mode or settings.payment_provider != "mock":
        raise HTTPException(status_code=404, detail="Mock payments are disabled")
    tariff = session.scalar(select(Tariff).where(Tariff.code == payload.tariff_code, Tariff.is_active.is_(True)))
    if tariff is None:
        raise HTTPException(status_code=404, detail="Tariff not found")
    transaction_id = payload.provider_transaction_id or new_transaction_id()
    try:
        payment = confirm_mock_payment(session, user, tariff, transaction_id)
    except PermissionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"payment_id": payment.id, "transaction_id": payment.provider_transaction_id, "status": payment.status, "subscription": subscription_payload(active_subscription(session, user.id))}


@app.post("/api/v1/payments/mock/cancel")
def mock_cancel(payload: MockPaymentRequest, session: SessionDep, user: Annotated[User, Depends(current_user)]) -> dict:
    if not settings.demo_mode or settings.payment_provider != "mock":
        raise HTTPException(status_code=404, detail="Mock payments are disabled")
    tariff = session.scalar(select(Tariff).where(Tariff.code == payload.tariff_code))
    if tariff is None:
        raise HTTPException(status_code=404, detail="Tariff not found")
    payment = Payment(user_id=user.id, tariff_id=tariff.id, provider="mock", provider_transaction_id=payload.provider_transaction_id or new_transaction_id(), amount=tariff.price, currency=tariff.currency, status=PaymentStatus.CANCELED.value)
    session.add(payment)
    session.commit()
    return {"payment_id": payment.id, "status": payment.status}


@app.get("/api/v1/admin/users", dependencies=[Depends(admin_guard)])
def admin_users(session: SessionDep) -> list[dict]:
    return [user_payload(user) for user in session.scalars(select(User).order_by(User.created_at.desc())).all()]


@app.get("/api/v1/admin/legacy-users", dependencies=[Depends(admin_guard)])
def legacy_users(session: SessionDep) -> list[dict]:
    rows = session.scalars(select(RemnawaveUserMapping).where(RemnawaveUserMapping.segment == UserSegment.LEGACY.value)).all()
    return [{"uuid": row.remnawave_user_uuid, "username": row.remnawave_username, "management_mode": row.management_mode, "imported_at": row.imported_at} for row in rows]


@app.get("/api/v1/admin/statistics", dependencies=[Depends(admin_guard)])
def admin_statistics(session: SessionDep) -> dict:
    segments = dict(session.execute(select(User.segment, func.count(User.id)).group_by(User.segment)).all())
    active = session.scalar(select(func.count(Subscription.id)).where(Subscription.status == "ACTIVE")) or 0
    expiring = session.scalar(select(func.count(Subscription.id)).where(Subscription.status == "ACTIVE", Subscription.expires_at <= now_utc() + timedelta(days=7))) or 0
    revenue = session.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).join(User, Payment.user_id == User.id).where(Payment.status == PaymentStatus.CONFIRMED.value, User.segment == UserSegment.COMMERCIAL.value)) or 0
    return {"users_total": sum(segments.values()), "segments": segments, "active_subscriptions": active, "expiring_in_7_days": expiring, "devices_total": session.scalar(select(func.count(Device.id))) or 0, "mock_revenue": float(revenue)}
