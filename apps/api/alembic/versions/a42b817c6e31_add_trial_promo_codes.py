"""add trial promo codes

Revision ID: a42b817c6e31
Revises: 5aa7e150bbd0
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a42b817c6e31"
down_revision: Union[str, Sequence[str], None] = "5aa7e150bbd0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("promo_codes"):
        op.create_table(
            "promo_codes",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("label", sa.String(length=100), nullable=False),
            sa.Column("trial_days", sa.Integer(), nullable=False),
            sa.Column("device_limit", sa.Integer(), nullable=False),
            sa.Column("max_redemptions", sa.Integer(), nullable=False),
            sa.Column("redemptions_count", sa.Integer(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_promo_codes_code_hash"), "promo_codes", ["code_hash"], unique=True)
    if not inspector.has_table("promo_redemptions"):
        op.create_table(
            "promo_redemptions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("promo_code_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["promo_code_id"], ["promo_codes.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("promo_code_id", "user_id", name="uq_promo_redemption_user"),
        )
        op.create_index(op.f("ix_promo_redemptions_promo_code_id"), "promo_redemptions", ["promo_code_id"], unique=False)
        op.create_index(op.f("ix_promo_redemptions_user_id"), "promo_redemptions", ["user_id"], unique=False)
    if sa.inspect(op.get_bind()).has_table("client_apps"):
        op.execute(
            "INSERT INTO client_apps (code, name, platforms, hwid_supported, hwid_enabled_by_default, verification_status, is_enabled) "
            "VALUES ('rabbit-hole', 'RabbitHole', '[\"ios\", \"macos\"]', true, true, 'VERIFIED', true) "
            "ON CONFLICT (code) DO NOTHING"
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("client_apps"):
        op.execute("DELETE FROM client_apps WHERE code = 'rabbit-hole'")
    op.drop_index(op.f("ix_promo_redemptions_user_id"), table_name="promo_redemptions")
    op.drop_index(op.f("ix_promo_redemptions_promo_code_id"), table_name="promo_redemptions")
    op.drop_table("promo_redemptions")
    op.drop_index(op.f("ix_promo_codes_code_hash"), table_name="promo_codes")
    op.drop_table("promo_codes")
