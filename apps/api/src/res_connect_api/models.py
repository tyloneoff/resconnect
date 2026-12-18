from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def now_utc() -> datetime:
    return datetime.now(tz=UTC)


class UserSegment(StrEnum):
    LEGACY = "LEGACY"
    COMMERCIAL = "COMMERCIAL"
    TRIAL = "TRIAL"
    PRIVILEGED = "PRIVILEGED"
    SERVICE = "SERVICE"
    SUSPENDED = "SUSPENDED"


class SubscriptionStatus(StrEnum):
    PENDING = "PENDING"
    TRIAL = "TRIAL"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    SUSPENDED = "SUSPENDED"
    CANCELED = "CANCELED"


class VerificationStatus(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    EXPERIMENTAL = "EXPERIMENTAL"
    DISABLED = "DISABLED"


class PaymentStatus(StrEnum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELED = "CANCELED"
    REFUNDED = "REFUNDED"


class PromoCode(Base):
    __tablename__ = "promo_codes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(100))
    trial_days: Mapped[int] = mapped_column(Integer, default=3)
    device_limit: Mapped[int] = mapped_column(Integer, default=2)
    max_redemptions: Mapped[int] = mapped_column(Integer, default=1)
    redemptions_count: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PromoRedemption(Base):
    __tablename__ = "promo_redemptions"
    __table_args__ = (UniqueConstraint("promo_code_id", "user_id", name="uq_promo_redemption_user"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promo_code_id: Mapped[str] = mapped_column(ForeignKey("promo_codes.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    redeemed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PromoRedeemRateLimit(Base):
    __tablename__ = "promo_redeem_rate_limits"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_promo_redeem_rate_limits_attempts_nonnegative"),
        Index("ix_promo_redeem_rate_limits_updated_at", "updated_at"),
    )

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=now_utc,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=now_utc,
        onupdate=now_utc,
        nullable=False,
    )


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), unique=True, nullable=True)
    display_name: Mapped[str] = mapped_column(String(160), default="Пользователь")
    telegram_photo_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    segment: Mapped[str] = mapped_column(String(32), default=UserSegment.COMMERCIAL.value, index=True)
    status: Mapped[str] = mapped_column(String(32), default="ACTIVE")
    session_version: Mapped[int] = mapped_column(Integer, default=0)
    first_bot_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trial_offer_dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    subscriptions: Mapped[list["Subscription"]] = relationship(back_populates="user")


class TrialClaim(Base):
    __tablename__ = "trial_claims"
    __table_args__ = (
        # A welcome offer and a promo grant are separate entitlements.  Keeping
        # their ledger rows independent prevents declining (or using) the
        # welcome offer from consuming a promo code.
        UniqueConstraint("user_id", "source", name="uq_trial_claims_user_source"),
        CheckConstraint(
            "telegram_id IS NULL OR telegram_id > 0",
            name="ck_trial_claims_telegram_id_positive",
        ),
        CheckConstraint("duration_hours > 0", name="ck_trial_claims_duration_positive"),
        CheckConstraint("device_limit > 0", name="ck_trial_claims_device_limit_positive"),
        Index("ix_trial_claims_state", "state"),
        Index("ix_trial_claims_promo_code_id", "promo_code_id"),
        Index("ix_trial_claims_expires_at", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="BOT", nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="OFFERED", nullable=False)
    promo_code_id: Mapped[str | None] = mapped_column(
        ForeignKey("promo_codes.id"),
        nullable=True,
    )
    duration_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    device_limit: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    offered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    remnawave_user_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subscription_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=now_utc,
        onupdate=now_utc,
    )


class EmailLoginChallenge(Base):
    __tablename__ = "email_login_challenges"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    purpose: Mapped[str] = mapped_column(String(20), default="LINK")
    code_hash: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TelegramLoginRequest(Base):
    __tablename__ = "telegram_login_requests"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    poll_secret_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TelegramOIDCLoginRequest(Base):
    __tablename__ = "telegram_oidc_login_requests"
    __table_args__ = (
        Index(
            "ix_telegram_oidc_login_requests_client_ip_hash_created_at",
            "client_ip_hash",
            "created_at",
        ),
        Index("ix_telegram_oidc_login_requests_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    browser_binding_hash: Mapped[str] = mapped_column(String(64))
    client_ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    code_verifier: Mapped[str] = mapped_column(String(128))
    nonce_hash: Mapped[str] = mapped_column(String(64))
    handoff_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Tariff(Base):
    __tablename__ = "tariffs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text)
    duration_days: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    device_limit: Mapped[int] = mapped_column(Integer, default=2)
    extra_device_price: Mapped[float] = mapped_column(Numeric(10, 2), default=49)
    traffic_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    tariff_id: Mapped[int] = mapped_column(ForeignKey("tariffs.id"))
    status: Mapped[str] = mapped_column(String(32), default=SubscriptionStatus.PENDING.value)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    device_limit: Mapped[int] = mapped_column(Integer, default=2)
    traffic_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    used_traffic_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    user: Mapped[User] = relationship(back_populates="subscriptions")
    tariff: Mapped[Tariff] = relationship()


class RemnawaveUserMapping(Base):
    __tablename__ = "remnawave_user_mappings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    remnawave_user_uuid: Mapped[str] = mapped_column(String(64), unique=True)
    remnawave_username: Mapped[str] = mapped_column(String(160))
    segment: Mapped[str] = mapped_column(String(32), default=UserSegment.LEGACY.value)
    management_mode: Mapped[str] = mapped_column(String(32), default="protected")
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ClientApp(Base):
    __tablename__ = "client_apps"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    platforms: Mapped[list[str]] = mapped_column(JSON, default=list)
    hwid_supported: Mapped[bool] = mapped_column(Boolean, default=False)
    hwid_enabled_by_default: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_status: Mapped[str] = mapped_column(String(32), default=VerificationStatus.UNVERIFIED.value)
    minimum_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    installation_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("user_id", "hwid_hash", name="uq_user_hwid"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    remnawave_user_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hwid_hash: Mapped[str] = mapped_column(String(128))
    display_name: Mapped[str] = mapped_column(String(120), default="Новое устройство")
    device_os: Mapped[str] = mapped_column(String(80))
    device_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    app_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    tariff_id: Mapped[int] = mapped_column(ForeignKey("tariffs.id"))
    provider: Mapped[str] = mapped_column(String(30), default="mock")
    provider_transaction_id: Mapped[str] = mapped_column(String(120), unique=True)
    amount: Mapped[float] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    status: Mapped[str] = mapped_column(String(32), default=PaymentStatus.PENDING.value)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LegalAcceptance(Base):
    __tablename__ = "legal_acceptances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    agreement_version: Mapped[str] = mapped_column(String(30))
    privacy_version: Mapped[str] = mapped_column(String(30))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class ConsentGrant(Base):
    __tablename__ = "consent_grants"
    __table_args__ = (UniqueConstraint("user_id", "document_type", "document_version", name="uq_user_consent_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    document_type: Mapped[str] = mapped_column(String(40), index=True)
    document_version: Mapped[str] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(30), default="web")
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_notification_outbox_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    channel: Mapped[str] = mapped_column(String(20), index=True)
    recipient: Mapped[str] = mapped_column(String(320))
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(180))
    subject: Mapped[str] = mapped_column(String(180), default="")
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    subject: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(32), default="OPEN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class SupportRelayBinding(Base):
    __tablename__ = "support_relay_bindings"
    __table_args__ = (
        UniqueConstraint(
            "group_chat_id",
            "group_message_id",
            name="uq_support_relay_bindings_group_message",
        ),
        UniqueConstraint(
            "user_chat_id",
            "user_message_id",
            name="uq_support_relay_bindings_user_message",
        ),
        CheckConstraint("group_chat_id < 0", name="ck_support_relay_bindings_group_chat_negative"),
        CheckConstraint("group_message_id > 0", name="ck_support_relay_bindings_group_message_positive"),
        CheckConstraint("user_chat_id > 0", name="ck_support_relay_bindings_user_chat_positive"),
        CheckConstraint("user_message_id > 0", name="ck_support_relay_bindings_user_message_positive"),
        Index("ix_support_relay_bindings_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_chat_id: Mapped[int] = mapped_column(BigInteger)
    group_message_id: Mapped[int] = mapped_column(BigInteger)
    user_chat_id: Mapped[int] = mapped_column(BigInteger)
    user_message_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class SupportRelayDelivery(Base):
    __tablename__ = "support_relay_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "group_chat_id",
            "group_message_id",
            name="uq_support_relay_deliveries_group_message",
        ),
        CheckConstraint("group_chat_id < 0", name="ck_support_relay_deliveries_group_chat_negative"),
        CheckConstraint(
            "group_message_id > 0",
            name="ck_support_relay_deliveries_group_message_positive",
        ),
        CheckConstraint(
            "status IN ('PROCESSING', 'UNKNOWN', 'DELIVERED')",
            name="ck_support_relay_deliveries_status",
        ),
        CheckConstraint(
            "delivered_message_id IS NULL OR delivered_message_id > 0",
            name="ck_support_relay_deliveries_delivered_message_positive",
        ),
        CheckConstraint(
            "(status = 'PROCESSING' AND delivered_message_id IS NULL "
            "AND delivered_at IS NULL AND ((lease_token IS NULL AND lease_until IS NULL) "
            "OR (lease_token IS NOT NULL AND lease_until IS NOT NULL))) "
            "OR (status = 'DELIVERED' AND delivered_message_id IS NOT NULL "
            "AND delivered_at IS NOT NULL AND lease_token IS NOT NULL AND lease_until IS NULL) "
            "OR (status = 'UNKNOWN' AND delivered_message_id IS NULL "
            "AND delivered_at IS NULL AND lease_token IS NOT NULL AND lease_until IS NULL)",
            name="ck_support_relay_deliveries_state",
        ),
        Index("ix_support_relay_deliveries_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_chat_id: Mapped[int] = mapped_column(BigInteger)
    group_message_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="PROCESSING")
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
