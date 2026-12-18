"""add Telegram OIDC login requests

Revision ID: d4e8f0a91b52
Revises: 71c6f29d04a8
Create Date: 2026-08-01
"""

from alembic import op
import sqlalchemy as sa


revision = "d4e8f0a91b52"
down_revision = "71c6f29d04a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("telegram_oidc_login_requests"):
        return
    op.create_table(
        "telegram_oidc_login_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("browser_binding_hash", sa.String(length=64), nullable=False),
        sa.Column("code_verifier", sa.String(length=128), nullable=False),
        sa.Column("nonce_hash", sa.String(length=64), nullable=False),
        sa.Column("handoff_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("handoff_hash"),
        sa.UniqueConstraint("state_hash"),
    )
    op.create_index(
        op.f("ix_telegram_oidc_login_requests_status"),
        "telegram_oidc_login_requests",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_telegram_oidc_login_requests_expires_at"),
        "telegram_oidc_login_requests",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("telegram_oidc_login_requests"):
        return
    op.drop_index(
        op.f("ix_telegram_oidc_login_requests_expires_at"),
        table_name="telegram_oidc_login_requests",
    )
    op.drop_index(
        op.f("ix_telegram_oidc_login_requests_status"),
        table_name="telegram_oidc_login_requests",
    )
    op.drop_table("telegram_oidc_login_requests")
