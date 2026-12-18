"""add trial claim ledger

Revision ID: c7a6e1d92f40
Revises: 8b6d3a1e4f20
Create Date: 2026-08-12
"""

from datetime import UTC, datetime, timedelta
from math import ceil
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision = "c7a6e1d92f40"
down_revision = "8b6d3a1e4f20"
branch_labels = None
depends_on = None


TABLE_NAME = "trial_claims"
PROMO_RATE_LIMIT_TABLE_NAME = "promo_redeem_rate_limits"
PROMO_RATE_LIMIT_UPDATED_AT_INDEX = "ix_promo_redeem_rate_limits_updated_at"
INDEXES = {
    "ix_trial_claims_state": ["state"],
    "ix_trial_claims_promo_code_id": ["promo_code_id"],
    "ix_trial_claims_expires_at": ["expires_at"],
}


def _positive_int(value: object, fallback: int) -> int:
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _duration_between(start: object, end: object) -> int | None:
    if not isinstance(start, datetime) or not isinstance(end, datetime) or end <= start:
        return None
    return max(1, ceil((end - start).total_seconds() / 3600))


def _earlier_historical_row(current: dict | None, candidate: dict, time_key: str) -> dict:
    if current is None:
        return candidate
    current_key = (str(current.get(time_key) or "9999"), str(current.get("id") or ""))
    candidate_key = (str(candidate.get(time_key) or "9999"), str(candidate.get("id") or ""))
    return candidate if candidate_key < current_key else current


def _backfill_historical_claims() -> None:
    bind = op.get_bind()
    users = sa.table(
        "users",
        sa.column("id", sa.String(36)),
        sa.column("telegram_id", sa.BigInteger()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    promo_codes = sa.table(
        "promo_codes",
        sa.column("id", sa.String(36)),
        sa.column("trial_days", sa.Integer()),
        sa.column("device_limit", sa.Integer()),
    )
    promo_redemptions = sa.table(
        "promo_redemptions",
        sa.column("id", sa.Integer()),
        sa.column("promo_code_id", sa.String(36)),
        sa.column("user_id", sa.String(36)),
        sa.column("redeemed_at", sa.DateTime(timezone=True)),
    )
    subscriptions = sa.table(
        "subscriptions",
        sa.column("id", sa.String(36)),
        sa.column("user_id", sa.String(36)),
        sa.column("status", sa.String(32)),
        sa.column("starts_at", sa.DateTime(timezone=True)),
        sa.column("expires_at", sa.DateTime(timezone=True)),
        sa.column("device_limit", sa.Integer()),
    )
    trial_claims = sa.table(
        TABLE_NAME,
        sa.column("id", sa.String(36)),
        sa.column("user_id", sa.String(36)),
        sa.column("telegram_id", sa.BigInteger()),
        sa.column("source", sa.String(32)),
        sa.column("state", sa.String(32)),
        sa.column("promo_code_id", sa.String(36)),
        sa.column("duration_hours", sa.Integer()),
        sa.column("device_limit", sa.Integer()),
        sa.column("offered_at", sa.DateTime(timezone=True)),
        sa.column("claimed_at", sa.DateTime(timezone=True)),
        sa.column("activated_at", sa.DateTime(timezone=True)),
        sa.column("expires_at", sa.DateTime(timezone=True)),
        sa.column("remnawave_user_uuid", sa.String(64)),
        sa.column("subscription_url", sa.String(1000)),
        sa.column("last_error", sa.Text()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )

    redemptions_by_user: dict[str, dict] = {}
    redemption_rows = bind.execute(
        sa.select(
            promo_redemptions.c.id,
            promo_redemptions.c.user_id,
            promo_redemptions.c.promo_code_id,
            promo_redemptions.c.redeemed_at,
            promo_codes.c.trial_days,
            promo_codes.c.device_limit,
        ).select_from(
            promo_redemptions.join(
                promo_codes,
                promo_codes.c.id == promo_redemptions.c.promo_code_id,
            )
        )
    ).mappings()
    for raw_row in redemption_rows:
        row = dict(raw_row)
        user_id = str(row["user_id"])
        redemptions_by_user[user_id] = _earlier_historical_row(
            redemptions_by_user.get(user_id),
            row,
            "redeemed_at",
        )

    subscriptions_by_user: dict[str, dict] = {}
    subscription_rows = bind.execute(
        sa.select(
            subscriptions.c.id,
            subscriptions.c.user_id,
            subscriptions.c.starts_at,
            subscriptions.c.expires_at,
            subscriptions.c.device_limit,
        ).where(subscriptions.c.status == "TRIAL")
    ).mappings()
    for raw_row in subscription_rows:
        row = dict(raw_row)
        user_id = str(row["user_id"])
        subscriptions_by_user[user_id] = _earlier_historical_row(
            subscriptions_by_user.get(user_id),
            row,
            "starts_at",
        )

    candidate_user_ids = set(redemptions_by_user) | set(subscriptions_by_user)
    if not candidate_user_ids:
        return

    existing_user_ids = set(
        bind.scalars(sa.select(trial_claims.c.user_id)).all()
    )
    users_by_id = {
        str(row["id"]): dict(row)
        for row in bind.execute(sa.select(users.c.id, users.c.telegram_id, users.c.created_at)).mappings()
    }
    now = datetime.now(tz=UTC)

    for user_id in sorted(candidate_user_ids):
        if user_id in existing_user_ids:
            continue
        user = users_by_id.get(user_id)
        if user is None:
            continue

        redemption = redemptions_by_user.get(user_id)
        subscription = subscriptions_by_user.get(user_id)
        promo_duration = (
            _positive_int(redemption.get("trial_days"), 1) * 24
            if redemption is not None
            else None
        )
        subscription_duration = (
            _duration_between(subscription.get("starts_at"), subscription.get("expires_at"))
            if subscription is not None
            else None
        )
        duration_hours = promo_duration or subscription_duration or 24
        device_limit = _positive_int(
            subscription.get("device_limit") if subscription is not None else None,
            _positive_int(
                redemption.get("device_limit") if redemption is not None else None,
                2,
            ),
        )
        claimed_at = (
            redemption.get("redeemed_at")
            if redemption is not None
            else subscription.get("starts_at") if subscription is not None else None
        )
        activated_at = (
            subscription.get("starts_at")
            if subscription is not None
            else claimed_at
        )
        expires_at = (
            subscription.get("expires_at")
            if subscription is not None
            else claimed_at + timedelta(hours=duration_hours)
            if isinstance(claimed_at, datetime)
            else None
        )
        created_at = claimed_at or activated_at or user.get("created_at") or now

        bind.execute(
            trial_claims.insert().values(
                id=str(uuid4()),
                user_id=user_id,
                telegram_id=user.get("telegram_id"),
                source="HISTORICAL",
                state="HISTORICAL",
                promo_code_id=(
                    redemption.get("promo_code_id") if redemption is not None else None
                ),
                duration_hours=duration_hours,
                device_limit=device_limit,
                offered_at=None,
                claimed_at=claimed_at,
                activated_at=activated_at,
                expires_at=expires_at,
                remnawave_user_uuid=None,
                subscription_url=None,
                last_error=None,
                created_at=created_at,
                updated_at=now,
            )
        )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "first_bot_started_at" not in user_columns:
        op.add_column(
            "users",
            sa.Column("first_bot_started_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "trial_offer_dismissed_at" not in user_columns:
        op.add_column(
            "users",
            sa.Column("trial_offer_dismissed_at", sa.DateTime(timezone=True), nullable=True),
        )

    users = sa.table(
        "users",
        sa.column("telegram_id", sa.BigInteger()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("first_bot_started_at", sa.DateTime(timezone=True)),
    )
    op.get_bind().execute(
        users.update()
        .where(users.c.telegram_id.is_not(None), users.c.first_bot_started_at.is_(None))
        .values(first_bot_started_at=users.c.created_at)
    )

    if not sa.inspect(op.get_bind()).has_table(TABLE_NAME):
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("telegram_id", sa.BigInteger(), nullable=True),
            sa.Column("source", sa.String(length=32), nullable=False),
            sa.Column("state", sa.String(length=32), nullable=False),
            sa.Column("promo_code_id", sa.String(length=36), nullable=True),
            sa.Column("duration_hours", sa.Integer(), nullable=False),
            sa.Column("device_limit", sa.Integer(), nullable=False),
            sa.Column("offered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("remnawave_user_uuid", sa.String(length=64), nullable=True),
            sa.Column("subscription_url", sa.String(length=1000), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "telegram_id IS NULL OR telegram_id > 0",
                name="ck_trial_claims_telegram_id_positive",
            ),
            sa.CheckConstraint(
                "duration_hours > 0",
                name="ck_trial_claims_duration_positive",
            ),
            sa.CheckConstraint(
                "device_limit > 0",
                name="ck_trial_claims_device_limit_positive",
            ),
            sa.ForeignKeyConstraint(["promo_code_id"], ["promo_codes.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("telegram_id", name="uq_trial_claims_telegram_id"),
            sa.UniqueConstraint("user_id", name="uq_trial_claims_user_id"),
        )

    existing_indexes = {
        index["name"]
        for index in sa.inspect(op.get_bind()).get_indexes(TABLE_NAME)
    }
    for index_name, columns in INDEXES.items():
        if index_name not in existing_indexes:
            op.create_index(index_name, TABLE_NAME, columns, unique=False)

    if not sa.inspect(op.get_bind()).has_table(PROMO_RATE_LIMIT_TABLE_NAME):
        op.create_table(
            PROMO_RATE_LIMIT_TABLE_NAME,
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "attempts >= 0",
                name="ck_promo_redeem_rate_limits_attempts_nonnegative",
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("user_id"),
        )
    promo_rate_limit_indexes = {
        index["name"]
        for index in sa.inspect(op.get_bind()).get_indexes(
            PROMO_RATE_LIMIT_TABLE_NAME
        )
    }
    if PROMO_RATE_LIMIT_UPDATED_AT_INDEX not in promo_rate_limit_indexes:
        op.create_index(
            PROMO_RATE_LIMIT_UPDATED_AT_INDEX,
            PROMO_RATE_LIMIT_TABLE_NAME,
            ["updated_at"],
            unique=False,
        )

    _backfill_historical_claims()


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(PROMO_RATE_LIMIT_TABLE_NAME):
        op.drop_table(PROMO_RATE_LIMIT_TABLE_NAME)
    if sa.inspect(op.get_bind()).has_table(TABLE_NAME):
        op.drop_table(TABLE_NAME)

    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "trial_offer_dismissed_at" in user_columns:
        op.drop_column("users", "trial_offer_dismissed_at")
    if "first_bot_started_at" in user_columns:
        op.drop_column("users", "first_bot_started_at")
