from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .models import NotificationOutbox, Subscription, SubscriptionStatus, User, now_utc


SENSITIVE_CODE_EVENT_TYPES = frozenset({
    "auth.email.code",
    "profile.email.verification_code",
})


def enqueue_notification(
    session: Session,
    *,
    user_id: str | None,
    channel: str,
    recipient: str,
    event_type: str,
    idempotency_key: str,
    subject: str,
    body: str,
    expires_at: datetime | None = None,
) -> bool:
    if session.scalar(select(NotificationOutbox.id).where(NotificationOutbox.idempotency_key == idempotency_key)):
        return False
    session.add(NotificationOutbox(
        user_id=user_id,
        channel=channel,
        recipient=recipient,
        event_type=event_type,
        idempotency_key=idempotency_key,
        subject=subject,
        body=body,
        expires_at=expires_at,
    ))
    return True


def enqueue_user_event(
    session: Session,
    user: User,
    *,
    event_type: str,
    idempotency_key: str,
    subject: str,
    body: str,
) -> int:
    queued = 0
    if user.telegram_id is not None:
        queued += enqueue_notification(
            session,
            user_id=user.id,
            channel="TELEGRAM",
            recipient=str(user.telegram_id),
            event_type=event_type,
            idempotency_key=f"{idempotency_key}:telegram",
            subject=subject,
            body=body,
        )
    if user.email:
        queued += enqueue_notification(
            session,
            user_id=user.id,
            channel="EMAIL",
            recipient=user.email,
            event_type=event_type,
            idempotency_key=f"{idempotency_key}:email",
            subject=subject,
            body=body,
        )
    return queued


def schedule_subscription_reminders(session: Session, at: datetime | None = None) -> int:
    now = at or now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    queued = 0
    rows = session.execute(
        select(Subscription, User)
        .join(User, Subscription.user_id == User.id)
        .where(
            Subscription.status.in_([SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIAL.value]),
            Subscription.expires_at.is_not(None),
            Subscription.expires_at <= now + timedelta(days=8),
        )
    ).all()
    for subscription, user in rows:
        expires_at = subscription.expires_at
        if expires_at is None:
            continue
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        queued += enqueue_expiry_reminder(session, user, f"local:{subscription.id}", expires_at, at=now)
    session.commit()
    return queued


def enqueue_expiry_reminder(session: Session, user: User, subscription_key: str, expires_at: datetime, *, at: datetime | None = None) -> int:
    now = at or now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    seconds = (expires_at - now).total_seconds()
    if seconds <= 0:
        event_type, marker, subject = "subscription.expired", "expired", "Подписка истекла"
        body = "Срок действия подписки RES Connect истёк. Продлите её, чтобы восстановить подключение."
    else:
        days = max(1, int((seconds + 86399) // 86400))
        if days not in {1, 3, 7}:
            return 0
        event_type, marker, subject = "subscription.expiring", f"d{days}", "Подписка скоро закончится"
        body = f"До окончания подписки RES Connect осталось {days} дн. Дата окончания: {expires_at:%d.%m.%Y}."
    return enqueue_user_event(
        session,
        user,
        event_type=event_type,
        idempotency_key=f"subscription:{subscription_key}:{expires_at.date()}:{marker}",
        subject=subject,
        body=body,
    )


def claim_notifications(session: Session, worker_id: str, *, limit: int, lease_seconds: int) -> list[NotificationOutbox]:
    now = now_utc()
    expired = session.scalars(
        select(NotificationOutbox).where(
            NotificationOutbox.status.in_(["PENDING", "PROCESSING"]),
            NotificationOutbox.expires_at.is_not(None),
            NotificationOutbox.expires_at <= now,
        )
    ).all()
    for row in expired:
        row.status = "FAILED"
        row.last_error = "Notification expired before delivery"
        row.lease_until = None
        row.worker_id = None
        if row.event_type in SENSITIVE_CODE_EVENT_TYPES:
            row.body = "[redacted expired verification code]"
    ids = session.scalars(
        select(NotificationOutbox.id)
        .where(
            NotificationOutbox.status.in_(["PENDING", "PROCESSING"]),
            NotificationOutbox.available_at <= now,
            or_(NotificationOutbox.expires_at.is_(None), NotificationOutbox.expires_at > now),
            or_(NotificationOutbox.lease_until.is_(None), NotificationOutbox.lease_until < now),
        )
        .order_by(NotificationOutbox.created_at)
        .limit(max(1, min(limit, 100)))
    ).all()
    if not ids:
        if expired:
            session.commit()
        return []
    session.execute(
        update(NotificationOutbox)
        .where(
            NotificationOutbox.id.in_(ids),
            or_(NotificationOutbox.lease_until.is_(None), NotificationOutbox.lease_until < now),
        )
        .values(status="PROCESSING", worker_id=worker_id[:80], lease_until=now + timedelta(seconds=lease_seconds))
    )
    session.commit()
    return list(session.scalars(select(NotificationOutbox).where(NotificationOutbox.id.in_(ids), NotificationOutbox.worker_id == worker_id[:80])).all())
