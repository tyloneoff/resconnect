from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
import hmac
import re
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .gateways import RemnawaveGateway
from .models import AuditEvent, Payment, PaymentStatus, PromoCode, PromoRedeemRateLimit, PromoRedemption, RemnawaveUserMapping, Subscription, SubscriptionStatus, Tariff, TrialClaim, User, UserSegment, now_utc
from .notifications import enqueue_user_event
from .policies import require_manageable


class ManualLinkConflict(ValueError):
    """Raised when an operator tries to claim an already-owned panel user."""


class TrialServiceError(ValueError):
    """A trial request is invalid or the account is not eligible."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


class TrialFulfillmentUnavailable(RuntimeError):
    """Cabinet did not produce a durable fulfillment result; the claim is retryable."""


class TrialFulfillmentBlocked(RuntimeError):
    """Cabinet permanently rejected the trial claim."""


PROMO_CODE_PATTERN = re.compile(r"[A-Z0-9-]{4,64}")
PROMO_REDEEM_RATE_WINDOW = timedelta(minutes=15)
MAX_PROMO_DAYS = 60
MOSCOW_TIMEZONE = timezone(timedelta(hours=3))


def _trial_block_message(reason: str) -> str:
    return {
        "NOT_ELIGIBLE": "Пробный период недоступен для этого аккаунта",
        "ACTIVE_SUBSCRIPTION": "Пробный период недоступен при существующей подписке",
        "MANUAL_SUBSCRIPTION": "Пробный период недоступен для подписки, выданной вручную",
    }.get(reason, "Пробный период недоступен для этого аккаунта")


def get_or_create_telegram_user(
    session: Session,
    telegram_id: int,
    display_name: str,
    *,
    commit: bool = True,
) -> User:
    user = session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user:
        return user
    user = User(telegram_id=telegram_id, display_name=display_name, segment=UserSegment.COMMERCIAL.value)
    session.add(user)
    if commit:
        session.commit()
        session.refresh(user)
    else:
        session.flush()
    return user


def active_subscription(session: Session, user_id: str) -> Subscription | None:
    return session.scalar(
        select(Subscription)
        .where(Subscription.user_id == user_id)
        .order_by(Subscription.expires_at.desc())
    )


def _trial_claim(
    session: Session,
    user_id: str,
    *,
    source: str | None = None,
    lock: bool = False,
) -> TrialClaim | None:
    query = select(TrialClaim).where(TrialClaim.user_id == user_id)
    if source is not None:
        query = query.where(TrialClaim.source == source)
    if lock:
        query = query.with_for_update()
    return session.scalar(query)


def _claim_is_live(claim: TrialClaim | None) -> bool:
    if claim is None or claim.state == "PROVISIONING":
        return claim is not None
    if claim.state != "ACTIVE" or claim.expires_at is None:
        return False
    expires_at = claim.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at > now_utc()


def _has_only_expired_paid_subscriptions(
    session: Session,
    user_id: str,
    *,
    at: datetime | None = None,
) -> bool:
    """Return true only for an unambiguous history of expired paid access.

    Status values can lag behind Remnawave, so expiry is authoritative here.
    A missing expiry fails closed, and a historical local trial is never
    reclassified as paid access merely because it has expired.
    """

    subscriptions = session.scalars(
        select(Subscription).where(Subscription.user_id == user_id)
    ).all()
    if not subscriptions:
        return False
    checked_at = at or now_utc()
    if checked_at.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=UTC)
    for subscription in subscriptions:
        if (
            subscription.status not in {
                SubscriptionStatus.ACTIVE.value,
                SubscriptionStatus.EXPIRED.value,
                SubscriptionStatus.CANCELED.value,
            }
            or subscription.expires_at is None
        ):
            return False
        expires_at = subscription.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at > checked_at:
            return False
    return True


def _trial_block_reason(
    session: Session,
    user: User,
    *,
    allow_expired_paid: bool = False,
) -> str | None:
    if (
        user.status != "ACTIVE"
        or user.segment != UserSegment.COMMERCIAL.value
        or user.telegram_id is None
        or user.telegram_id <= 0
    ):
        return "NOT_ELIGIBLE"
    has_subscription = session.scalar(
        select(Subscription.id).where(Subscription.user_id == user.id).limit(1)
    )
    if has_subscription and not (
        allow_expired_paid
        and _has_only_expired_paid_subscriptions(session, user.id)
    ):
        return "ACTIVE_SUBSCRIPTION"
    # Local mappings predate the isolated checkout runtime and do not carry
    # enough ownership evidence for the trial sink to mutate them safely.
    # Keep them fail-closed; checkout-owned users without a local mapping are
    # reconciled by the private runtime under its Telegram identity lock.
    if session.scalar(
        select(RemnawaveUserMapping.id)
        .where(RemnawaveUserMapping.user_id == user.id)
        .limit(1)
    ):
        return "MANUAL_SUBSCRIPTION"
    return None


def register_bot_start(
    session: Session,
    telegram_id: int,
    display_name: str,
    *,
    trials_enabled: bool,
    duration_hours: int,
    device_limit: int,
) -> tuple[User, TrialClaim | None]:
    if telegram_id <= 0:
        raise TrialServiceError("Invalid Telegram ID", status_code=400)
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        lock_key = int.from_bytes(
            sha256(f"res-connect:bot-start:{telegram_id}".encode()).digest()[:8],
            byteorder="big",
            signed=True,
        )
        session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": lock_key},
        )
    safe_display_name = display_name.strip()[:160] or f"Telegram {telegram_id}"
    user = session.scalar(
        select(User).where(User.telegram_id == telegram_id).with_for_update()
    )
    if user is None:
        user = User(
            telegram_id=telegram_id,
            display_name=safe_display_name,
            segment=UserSegment.COMMERCIAL.value,
        )
        session.add(user)
        session.flush()
    else:
        user.display_name = safe_display_name

    claim = _trial_claim(session, user.id, source="ONBOARDING", lock=True)
    if user.first_bot_started_at is None:
        started_at = now_utc()
        user.first_bot_started_at = started_at
        if trials_enabled and claim is None and _trial_block_reason(session, user) is None:
            claim = TrialClaim(
                user_id=user.id,
                telegram_id=user.telegram_id,
                source="ONBOARDING",
                state="AVAILABLE",
                duration_hours=duration_hours,
                device_limit=device_limit,
                offered_at=started_at,
            )
            session.add(claim)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:
            raise TrialServiceError("Bot start was updated concurrently") from error
        claim = _trial_claim(session, user.id, source="ONBOARDING")
    session.refresh(user)
    if claim is not None:
        session.refresh(claim)
    return user, claim


def trial_status_payload(
    session: Session,
    user: User,
    *,
    trials_enabled: bool,
    legal_complete: bool,
) -> dict:
    claim = _trial_claim(session, user.id, source="ONBOARDING")
    promo_claim = _trial_claim(session, user.id, source="PROMO")

    def is_expired(active_claim: TrialClaim | None) -> bool:
        if active_claim is None or active_claim.state != "ACTIVE" or active_claim.expires_at is None:
            return False
        expiry = active_claim.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return expiry <= now_utc()

    active_claim_expired = is_expired(claim)
    promo_claim_expired = is_expired(promo_claim)
    onboarding_live = bool(
        claim is not None
        and not active_claim_expired
        and claim.state in {"PROVISIONING", "ACTIVE"}
    )
    promo_live = bool(
        promo_claim is not None
        and not promo_claim_expired
        and promo_claim.state in {"PROVISIONING", "ACTIVE"}
    )
    display_claim = promo_claim if promo_live else claim
    display_claim_expired = promo_claim_expired if promo_live else active_claim_expired
    reason = None
    can_claim = False
    offer_available = False
    promo_can_redeem = False
    state = (
        "USED"
        if display_claim_expired
        else display_claim.state
        if display_claim is not None
        else "NONE"
    )
    if not trials_enabled:
        reason = "DISABLED"
    elif not legal_complete:
        reason = "CONSENT_REQUIRED"
    else:
        reason = _trial_block_reason(session, user, allow_expired_paid=True)
        if reason is None:
            expired_paid_history = _has_only_expired_paid_subscriptions(
                session,
                user.id,
            )
            if promo_live:
                reason = "PROMO_ACTIVE"
            elif claim is None:
                can_claim = True
            elif claim.state == "AVAILABLE":
                can_claim = True
                offer_available = bool(
                    claim.source == "ONBOARDING"
                    and user.trial_offer_dismissed_at is None
                    and not expired_paid_history
                )
            elif claim.state == "PROVISIONING":
                can_claim = True
                offer_available = bool(
                    claim.source == "ONBOARDING"
                    and user.trial_offer_dismissed_at is None
                    and not expired_paid_history
                )
            elif claim.state in {"ACTIVE", "HISTORICAL"}:
                reason = "ALREADY_CLAIMED"
            elif claim.state == "BLOCKED":
                reason = "NOT_ELIGIBLE"
            else:
                reason = "ALREADY_CLAIMED"

            # Promo eligibility has its own ledger.  A dismissed or completed
            # onboarding offer must not hide the promo input, while an active
            # entitlement of either kind cannot be provisioned concurrently.
            if not onboarding_live:
                if promo_claim is None:
                    promo_can_redeem = True
                elif promo_claim.state == "PROVISIONING":
                    promo_can_redeem = True
    return {
        "state": state,
        "source": display_claim.source if display_claim is not None else None,
        "offer_available": offer_available,
        "can_claim": can_claim,
        "promo_can_redeem": promo_can_redeem,
        "reason": reason,
        "expires_at": display_claim.expires_at if display_claim is not None else None,
        "subscription_url": (
            display_claim.subscription_url
            if display_claim is not None and not display_claim_expired
            else None
        ),
        "duration_hours": display_claim.duration_hours if display_claim is not None else None,
        "device_limit": display_claim.device_limit if display_claim is not None else None,
    }


def dismiss_trial_offer(session: Session, user: User) -> TrialClaim | None:
    claim = _trial_claim(session, user.id, source="ONBOARDING", lock=True)
    if (
        claim is not None
        and claim.source == "ONBOARDING"
        and claim.state in {"AVAILABLE", "PROVISIONING"}
    ):
        user.trial_offer_dismissed_at = now_utc()
        session.commit()
        session.refresh(claim)
    return claim


def _remote_telegram_id(remote: dict) -> int | None:
    value = remote.get("telegramId")
    try:
        telegram_id = int(value)
    except (TypeError, ValueError):
        return None
    return telegram_id if telegram_id > 0 else None


def link_manual_remnawave_user(
    session: Session,
    *,
    actor_telegram_id: int,
    target_telegram_id: int,
    identifier: str,
    gateway: RemnawaveGateway,
) -> dict:
    """Attach an existing panel entitlement to a Telegram user without changing it."""
    remote = gateway.resolve_user(identifier)
    remote_uuid = str(remote.get("uuid") or "").strip()
    if not remote_uuid:
        raise ValueError("Remnawave user was not found")
    remote_telegram_id = _remote_telegram_id(remote)
    if remote_telegram_id is not None and remote_telegram_id != target_telegram_id:
        raise ManualLinkConflict("The Remnawave user is already linked to another Telegram account")

    remote_mapping = session.scalar(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.remnawave_user_uuid == remote_uuid)
    )
    if remote_mapping is not None and (
        remote_mapping.user_id is None
        or remote_mapping.segment != UserSegment.PRIVILEGED.value
        or remote_mapping.management_mode != "manual"
    ):
        raise ManualLinkConflict("The Remnawave user is protected by another management mode")

    user = session.scalar(select(User).where(User.telegram_id == target_telegram_id))
    if user is None:
        user = User(
            telegram_id=target_telegram_id,
            display_name=f"Telegram {target_telegram_id}",
            segment=UserSegment.PRIVILEGED.value,
        )
        session.add(user)
        session.flush()

    other_mappings = session.scalars(
        select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id)
    ).all()
    if any(mapping.remnawave_user_uuid != remote_uuid for mapping in other_mappings):
        raise ManualLinkConflict("The Telegram account is already linked to another Remnawave user")
    if remote_mapping is not None and remote_mapping.user_id != user.id:
        raise ManualLinkConflict("The Remnawave user is already linked to another Telegram account")

    updated_remote = remote
    if remote_telegram_id != target_telegram_id:
        updated_remote = gateway.link_user_telegram_id(remote_uuid, target_telegram_id) or remote

    username = str(updated_remote.get("username") or remote.get("username") or remote_uuid)[:160]
    if remote_mapping is None:
        remote_mapping = RemnawaveUserMapping(
            user_id=user.id,
            remnawave_user_uuid=remote_uuid,
            remnawave_username=username,
            segment=UserSegment.PRIVILEGED.value,
            management_mode="manual",
            last_synced_at=now_utc(),
        )
        session.add(remote_mapping)
    else:
        remote_mapping.user_id = user.id
        remote_mapping.remnawave_username = username
        remote_mapping.segment = UserSegment.PRIVILEGED.value
        remote_mapping.management_mode = "manual"
        remote_mapping.last_synced_at = now_utc()
    user.segment = UserSegment.PRIVILEGED.value
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="remnawave.user.manual_linked",
            metadata_json={
                "actor_telegram_id": actor_telegram_id,
                "remnawave_user_uuid": remote_uuid,
            },
        )
    )
    session.commit()
    return updated_remote


def confirm_mock_payment(session: Session, user: User, tariff: Tariff, transaction_id: str) -> Payment:
    existing = session.scalar(select(Payment).where(Payment.provider_transaction_id == transaction_id))
    if existing:
        return existing
    require_manageable(user, "extend")
    payment = Payment(
        user_id=user.id,
        tariff_id=tariff.id,
        provider="mock",
        provider_transaction_id=transaction_id,
        amount=tariff.price,
        currency=tariff.currency,
        status=PaymentStatus.CONFIRMED.value,
        confirmed_at=now_utc(),
    )
    subscription = active_subscription(session, user.id)
    start = now_utc()
    if subscription and subscription.expires_at:
        expires_at = subscription.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at > start:
            start = expires_at
    if subscription is None:
        subscription = Subscription(user_id=user.id, tariff_id=tariff.id)
        session.add(subscription)
    subscription.tariff_id = tariff.id
    subscription.status = SubscriptionStatus.ACTIVE.value
    subscription.starts_at = subscription.starts_at or now_utc()
    subscription.expires_at = start + timedelta(days=tariff.duration_days)
    subscription.device_limit = tariff.device_limit
    subscription.traffic_limit_bytes = tariff.traffic_limit_bytes
    session.add(payment)
    session.add(AuditEvent(user_id=user.id, event_type="payment.confirmed", metadata_json={"transaction_id": transaction_id}))
    enqueue_user_event(
        session,
        user,
        event_type="payment.confirmed",
        idempotency_key=f"payment.confirmed:{transaction_id}",
        subject="Оплата подтверждена",
        body=f"Оплата подтверждена. Подписка RES Connect активна до {subscription.expires_at:%d.%m.%Y}.",
    )
    session.commit()
    session.refresh(payment)
    return payment


def new_transaction_id() -> str:
    return f"mock-{uuid4().hex}"


def normalize_promo_code(code: str) -> str:
    raw = code.strip()
    normalized = raw.upper()
    if not raw.isascii() or PROMO_CODE_PATTERN.fullmatch(normalized) is None:
        raise TrialServiceError(
            "Промокод должен содержать 4–64 латинских букв, цифр или дефисов",
            status_code=400,
        )
    return normalized


def promo_code_hash(code: str, secret: str) -> str:
    normalized = normalize_promo_code(code)
    return hmac.new(secret.encode(), normalized.encode(), sha256).hexdigest()


def _legacy_promo_code_hash(code: str, session_secret: str) -> str:
    return sha256(f"{session_secret}:{normalize_promo_code(code)}".encode()).hexdigest()


def _exact_reserved_promo_retry(
    session: Session,
    user: User,
    normalized_code: str,
    *,
    promo_secret: str,
    legacy_session_secret: str,
) -> bool:
    claim = _trial_claim(session, user.id, source="PROMO")
    if (
        claim is None
        or claim.source != "PROMO"
        or claim.state not in {"PROVISIONING", "ACTIVE"}
        or claim.promo_code_id is None
        or not 1 <= claim.duration_hours <= MAX_PROMO_DAYS * 24
        or not 1 <= claim.device_limit <= 10
    ):
        return False
    redemption = session.scalar(
        select(PromoRedemption.id).where(
            PromoRedemption.promo_code_id == claim.promo_code_id,
            PromoRedemption.user_id == user.id,
        )
    )
    if redemption is None:
        return False
    promo = session.get(PromoCode, claim.promo_code_id)
    if promo is None:
        return False
    expected_hashes = (
        promo_code_hash(normalized_code, promo_secret),
        _legacy_promo_code_hash(normalized_code, legacy_session_secret),
    )
    return any(
        hmac.compare_digest(promo.code_hash, expected_hash)
        for expected_hash in expected_hashes
    )


def enforce_promo_redeem_rate_limit(
    session: Session,
    user: User,
    code: str,
    *,
    promo_secret: str,
    legacy_session_secret: str,
    max_attempts: int,
) -> None:
    """Persist an account-scoped attempt before the general promo hash lookup."""

    normalization_error: TrialServiceError | None = None
    try:
        normalized = normalize_promo_code(code)
    except TrialServiceError as error:
        normalized = None
        normalization_error = error

    try:
        if normalized is not None and _exact_reserved_promo_retry(
            session,
            user,
            normalized,
            promo_secret=promo_secret,
            legacy_session_secret=legacy_session_secret,
        ):
            return
        if not 1 <= max_attempts <= 100:
            raise TrialServiceError(
                "Активация промокода временно недоступна",
                status_code=503,
            )
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            lock_key = int.from_bytes(
                sha256(f"res-connect:promo-redeem:{user.id}".encode()).digest()[:8],
                byteorder="big",
                signed=True,
            )
            session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": lock_key},
            )

        now = now_utc()
        rate_limit = session.scalar(
            select(PromoRedeemRateLimit)
            .where(PromoRedeemRateLimit.user_id == user.id)
            .with_for_update()
        )
        if rate_limit is None:
            rate_limit = PromoRedeemRateLimit(
                user_id=user.id,
                window_started_at=now,
                attempts=0,
                updated_at=now,
            )
            session.add(rate_limit)
        else:
            window_started_at = rate_limit.window_started_at
            if window_started_at.tzinfo is None:
                window_started_at = window_started_at.replace(tzinfo=UTC)
            if window_started_at <= now - PROMO_REDEEM_RATE_WINDOW:
                rate_limit.window_started_at = now
                rate_limit.attempts = 0

        if rate_limit.attempts >= max_attempts:
            session.rollback()
            raise TrialServiceError(
                "Слишком много попыток ввода промокода. Повторите позже",
                status_code=429,
            )
        rate_limit.attempts += 1
        rate_limit.updated_at = now
        session.commit()
    except TrialServiceError:
        raise
    except SQLAlchemyError as error:
        session.rollback()
        raise TrialServiceError(
            "Активация промокода временно недоступна",
            status_code=503,
        ) from error

    if normalization_error is not None:
        raise TrialServiceError(
            "Промокод недействителен или недоступен",
            status_code=400,
        ) from normalization_error


def reserve_onboarding_trial(
    session: Session,
    user: User,
    *,
    legal_complete: bool,
) -> TrialClaim:
    if not legal_complete:
        raise TrialServiceError("Сначала подтвердите актуальные условия сервиса", status_code=403)
    reason = _trial_block_reason(session, user)
    if reason is not None:
        raise TrialServiceError(_trial_block_message(reason))
    if _claim_is_live(_trial_claim(session, user.id, source="PROMO", lock=True)):
        raise TrialServiceError("Сначала дождитесь завершения текущей активации")
    claim = _trial_claim(session, user.id, source="ONBOARDING", lock=True)
    if claim is None or claim.source != "ONBOARDING":
        raise TrialServiceError("Пробное предложение недоступно")
    if claim.state == "ACTIVE":
        return claim
    if claim.state not in {"AVAILABLE", "PROVISIONING"}:
        raise TrialServiceError("Пробный период уже был использован")
    claim.state = "PROVISIONING"
    claim.claimed_at = claim.claimed_at or now_utc()
    claim.last_error = None
    session.commit()
    session.refresh(claim)
    return claim


def reserve_promo_trial(
    session: Session,
    user: User,
    code: str,
    *,
    promo_secret: str,
    legacy_session_secret: str,
    legal_complete: bool,
) -> TrialClaim:
    if not legal_complete:
        raise TrialServiceError("Сначала подтвердите актуальные условия сервиса", status_code=403)
    reason = _trial_block_reason(session, user, allow_expired_paid=True)
    if reason is not None:
        raise TrialServiceError(_trial_block_message(reason))
    if _claim_is_live(_trial_claim(session, user.id, source="ONBOARDING", lock=True)):
        raise TrialServiceError("Сначала дождитесь завершения текущей активации")
    normalized = normalize_promo_code(code)
    promo = session.scalar(
        select(PromoCode)
        .where(PromoCode.code_hash == promo_code_hash(normalized, promo_secret))
        .with_for_update()
    )
    if promo is None:
        promo = session.scalar(
            select(PromoCode)
            .where(
                PromoCode.code_hash
                == _legacy_promo_code_hash(normalized, legacy_session_secret)
            )
            .with_for_update()
        )
    if promo is None:
        raise TrialServiceError("Промокод недействителен или недоступен", status_code=400)
    now = now_utc()
    own_redemption = session.scalar(
        select(PromoRedemption).where(
            PromoRedemption.promo_code_id == promo.id,
            PromoRedemption.user_id == user.id,
        )
    )
    claim = _trial_claim(session, user.id, source="PROMO", lock=True)
    if own_redemption is not None:
        if (
            claim is None
            or claim.promo_code_id != promo.id
            or claim.source != "PROMO"
            or claim.state not in {"PROVISIONING", "ACTIVE"}
            or claim.telegram_id != user.telegram_id
            or not 1 <= claim.duration_hours <= MAX_PROMO_DAYS * 24
            or not 1 <= claim.device_limit <= 10
        ):
            raise TrialServiceError("Не удалось подтвердить предыдущую активацию промокода")
        if claim.state == "ACTIVE":
            return claim
    else:
        if session.scalar(
            select(PromoRedemption.id)
            .where(PromoRedemption.user_id == user.id)
            .limit(1)
        ):
            # Legacy promo rows are durable evidence of a previous trial even
            # if an old or partially migrated database lacks its claim row.
            raise TrialServiceError("Пробный период уже был использован")
        if not promo.is_active:
            raise TrialServiceError("Промокод недействителен или недоступен", status_code=400)
        if promo.expires_at:
            expiry = promo.expires_at if promo.expires_at.tzinfo else promo.expires_at.replace(tzinfo=UTC)
            if expiry <= now:
                raise TrialServiceError("Промокод недействителен или недоступен", status_code=400)
        if not 1 <= promo.trial_days <= MAX_PROMO_DAYS or not 1 <= promo.device_limit <= 10:
            raise TrialServiceError("Промокод недействителен или недоступен", status_code=400)
        if claim is not None:
            raise TrialServiceError("Пробный период уже был использован")
        if promo.redemptions_count >= promo.max_redemptions:
            raise TrialServiceError("Промокод недействителен или недоступен", status_code=400)
        session.add(PromoRedemption(promo_code_id=promo.id, user_id=user.id))
        promo.redemptions_count += 1
        claim = TrialClaim(
            user_id=user.id,
            telegram_id=user.telegram_id,
            source="PROMO",
            state="PROVISIONING",
            promo_code_id=promo.id,
            duration_hours=promo.trial_days * 24,
            device_limit=promo.device_limit,
            claimed_at=now,
        )
        session.add(claim)
    claim.state = "PROVISIONING"
    claim.claimed_at = claim.claimed_at or now
    claim.last_error = None
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise TrialServiceError("Пробный период уже активируется другим запросом") from error
    session.refresh(claim)
    return claim


def _release_promo_reservation(session: Session, claim: TrialClaim) -> None:
    if claim.promo_code_id is None:
        return
    redemption = session.scalar(
        select(PromoRedemption).where(
            PromoRedemption.promo_code_id == claim.promo_code_id,
            PromoRedemption.user_id == claim.user_id,
        )
    )
    if redemption is None:
        return
    promo = session.scalar(
        select(PromoCode)
        .where(PromoCode.id == claim.promo_code_id)
        .with_for_update()
    )
    session.delete(redemption)
    if promo is not None:
        promo.redemptions_count = max(0, promo.redemptions_count - 1)


def _post_trial_fulfillment(
    fulfillment_url: str,
    *,
    trial_fulfillment_secret: str,
    payload: dict,
    timeout_seconds: float,
) -> httpx.Response:
    # This request carries an internal bearer secret and must stay on the
    # explicitly pinned Docker-network URL. Never inherit HTTP(S)_PROXY from
    # the host process.
    with httpx.Client(
        timeout=timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        return client.post(
            fulfillment_url,
            headers={"X-Trial-Fulfillment-Secret": trial_fulfillment_secret},
            json=payload,
        )


def fulfill_trial_claim(
    session: Session,
    user: User,
    claim: TrialClaim,
    *,
    fulfillment_url: str,
    trial_fulfillment_secret: str,
    timeout_seconds: float,
) -> TrialClaim:
    if claim.state == "ACTIVE":
        return claim
    payload = {
        "claim_id": claim.id,
        "telegram_id": claim.telegram_id,
        "source": claim.source,
        "duration_hours": claim.duration_hours,
        "device_limit": claim.device_limit,
    }
    try:
        response = _post_trial_fulfillment(
            fulfillment_url,
            trial_fulfillment_secret=trial_fulfillment_secret,
            payload=payload,
            timeout_seconds=timeout_seconds,
        )
    except httpx.HTTPError as error:
        response = None
        failure = type(error).__name__

    saved = _trial_claim(session, user.id, source=claim.source, lock=True)
    if saved is None:
        raise TrialFulfillmentUnavailable("Не удалось подтвердить заявку на пробный период")
    if saved.state == "ACTIVE":
        return saved
    if response is None or response.status_code == 503 or response.status_code >= 500:
        saved.state = "PROVISIONING"
        saved.last_error = f"fulfillment unavailable: {failure if response is None else response.status_code}"
        session.commit()
        raise TrialFulfillmentUnavailable("Активация временно недоступна. Повторите попытку позже")
    if response.status_code == 409:
        saved.state = "BLOCKED"
        saved.last_error = "fulfillment blocked"
        _release_promo_reservation(session, saved)
        session.commit()
        raise TrialFulfillmentBlocked("Пробный период недоступен для этого аккаунта")
    if response.status_code < 200 or response.status_code >= 300:
        saved.state = "PROVISIONING"
        saved.last_error = f"fulfillment rejected: {response.status_code}"
        session.commit()
        raise TrialFulfillmentUnavailable("Активация временно недоступна. Повторите попытку позже")
    try:
        result = response.json()
        expires_at = datetime.fromisoformat(str(result["expires_at"]).replace("Z", "+00:00"))
        remote_uuid = str(result["remnawave_user_uuid"]).strip()
        parsed_uuid = UUID(remote_uuid)
        if parsed_uuid.version != 4 or str(parsed_uuid) != remote_uuid.lower():
            raise ValueError("non-canonical remote UUID")
        subscription_url = str(result["subscription_url"]).strip()
        parsed_url = urlparse(subscription_url)
        expiry_limit = now_utc() + timedelta(days=61)
        if (
            result.get("claim_id") != saved.id
            or result.get("state") != "ACTIVE"
            or not remote_uuid
            or len(remote_uuid) > 64
            or len(subscription_url) > 1000
            or expires_at.tzinfo is None
            or expires_at <= now_utc()
            or expires_at > expiry_limit
            or parsed_url.scheme != "https"
            or not parsed_url.netloc
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.port is not None
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("invalid fulfillment response")
    except (KeyError, TypeError, ValueError) as error:
        saved.state = "PROVISIONING"
        saved.last_error = "invalid fulfillment response"
        session.commit()
        raise TrialFulfillmentUnavailable("Активация временно недоступна. Повторите попытку позже") from error

    saved.state = "ACTIVE"
    saved.activated_at = now_utc()
    saved.expires_at = expires_at
    saved.remnawave_user_uuid = remote_uuid
    saved.subscription_url = subscription_url
    saved.last_error = None
    session.add(
        AuditEvent(
            user_id=user.id,
            event_type="trial.activated",
            metadata_json={"claim_id": saved.id, "source": saved.source},
        )
    )
    enqueue_user_event(
        session,
        user,
        event_type="trial.activated",
        idempotency_key=f"trial.activated:{saved.id}",
        subject="Пробный доступ активирован",
        body=(
            "Пробный доступ RES Connect активирован до "
            f"{expires_at.astimezone(MOSCOW_TIMEZONE):%d.%m.%Y %H:%M} (МСК)."
        ),
    )
    session.commit()
    session.refresh(saved)
    return saved


def redeem_trial_promo(session: Session, user: User, code: str, secret: str) -> Subscription:
    promo = session.scalar(
        select(PromoCode)
        .where(PromoCode.code_hash == promo_code_hash(code, secret))
        .with_for_update()
    )
    now = now_utc()
    if promo is None or not promo.is_active:
        raise ValueError("Промокод недействителен")
    if promo.expires_at:
        expiry = promo.expires_at if promo.expires_at.tzinfo else promo.expires_at.replace(tzinfo=UTC)
        if expiry <= now:
            raise ValueError("Срок действия промокода истёк")
    if promo.redemptions_count >= promo.max_redemptions:
        raise ValueError("Лимит активаций промокода исчерпан")
    if session.scalar(select(PromoRedemption).where(PromoRedemption.promo_code_id == promo.id, PromoRedemption.user_id == user.id)):
        raise ValueError("Промокод уже использован этим аккаунтом")
    if active_subscription(session, user.id) is not None:
        raise ValueError("An existing subscription cannot be replaced by a trial")
    tariff = session.scalar(select(Tariff).where(Tariff.code == "start", Tariff.is_active.is_(True)))
    if tariff is None:
        raise RuntimeError("Trial tariff is not configured")
    subscription = Subscription(user_id=user.id, tariff_id=tariff.id)
    session.add(subscription)
    subscription.tariff_id = tariff.id
    subscription.status = SubscriptionStatus.TRIAL.value
    subscription.starts_at = now
    subscription.expires_at = now + timedelta(days=promo.trial_days)
    subscription.device_limit = promo.device_limit
    subscription.traffic_limit_bytes = tariff.traffic_limit_bytes
    promo.redemptions_count += 1
    session.add(PromoRedemption(promo_code_id=promo.id, user_id=user.id))
    session.add(AuditEvent(user_id=user.id, event_type="promo.trial.redeemed", metadata_json={"promo_id": promo.id, "days": promo.trial_days}))
    enqueue_user_event(
        session,
        user,
        event_type="subscription.activated",
        idempotency_key=f"subscription.trial:{promo.id}:{user.id}",
        subject="Подписка активирована",
        body=f"Тестовая подписка RES Connect активирована до {subscription.expires_at:%d.%m.%Y}.",
    )
    session.commit()
    session.refresh(subscription)
    return subscription


def provision_commercial_user(
    session: Session,
    user: User,
    gateway: RemnawaveGateway,
    squad_uuids: list[str],
    trial_days: int,
    default_device_limit: int,
) -> dict:
    if user.segment != UserSegment.COMMERCIAL.value or user.telegram_id is None:
        raise PermissionError("Only commercial Telegram users can be provisioned")
    mapping = session.scalar(select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id))
    if mapping is not None:
        return gateway.get_user(mapping.remnawave_user_uuid)
    matches = gateway.get_users_by_telegram_id(user.telegram_id)
    remote = matches[0] if matches else None
    subscription = active_subscription(session, user.id)
    if subscription is None or subscription.status not in {SubscriptionStatus.TRIAL.value, SubscriptionStatus.ACTIVE.value}:
        raise PermissionError("An active or promo trial subscription is required")
    expires_at = subscription.expires_at if subscription.expires_at else now_utc() + timedelta(days=trial_days)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if remote is None:
        remote = gateway.create_user({
            "username": f"tg_{user.telegram_id}",
            "status": "ACTIVE",
            "expireAt": expires_at.isoformat().replace("+00:00", "Z"),
            "telegramId": user.telegram_id,
            "hwidDeviceLimit": subscription.device_limit or default_device_limit,
            "trafficLimitBytes": subscription.traffic_limit_bytes or 0,
            "trafficLimitStrategy": "NO_RESET",
            "activeInternalSquads": squad_uuids,
            "description": "Managed by RES Connect",
            "tag": "RES_CONNECT",
        })
    remote_uuid = str(remote.get("uuid") or "")
    if not remote_uuid:
        raise RuntimeError("Remnawave returned a user without uuid")
    session.add(RemnawaveUserMapping(
        user_id=user.id,
        remnawave_user_uuid=remote_uuid,
        remnawave_username=str(remote.get("username") or f"tg_{user.telegram_id}"),
        segment=UserSegment.COMMERCIAL.value,
        management_mode="managed",
        last_synced_at=now_utc(),
    ))
    session.add(AuditEvent(user_id=user.id, event_type="remnawave.user.provisioned", metadata_json={"uuid": remote_uuid}))
    session.commit()
    return remote
