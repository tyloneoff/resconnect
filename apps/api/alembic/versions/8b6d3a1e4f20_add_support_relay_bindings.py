"""add support relay bindings

Revision ID: 8b6d3a1e4f20
Revises: f617e2a2b913
Create Date: 2026-08-11
"""

from alembic import op
import sqlalchemy as sa


revision = "8b6d3a1e4f20"
down_revision = "f617e2a2b913"
branch_labels = None
depends_on = None


TABLE_NAME = "support_relay_bindings"
CREATED_AT_INDEX_NAME = "ix_support_relay_bindings_created_at"
DELIVERY_TABLE_NAME = "support_relay_deliveries"
DELIVERY_CREATED_AT_INDEX_NAME = "ix_support_relay_deliveries_created_at"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE_NAME):
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("group_chat_id", sa.BigInteger(), nullable=False),
            sa.Column("group_message_id", sa.BigInteger(), nullable=False),
            sa.Column("user_chat_id", sa.BigInteger(), nullable=False),
            sa.Column("user_message_id", sa.BigInteger(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "group_chat_id < 0",
                name="ck_support_relay_bindings_group_chat_negative",
            ),
            sa.CheckConstraint(
                "group_message_id > 0",
                name="ck_support_relay_bindings_group_message_positive",
            ),
            sa.CheckConstraint(
                "user_chat_id > 0",
                name="ck_support_relay_bindings_user_chat_positive",
            ),
            sa.CheckConstraint(
                "user_message_id > 0",
                name="ck_support_relay_bindings_user_message_positive",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "group_chat_id",
                "group_message_id",
                name="uq_support_relay_bindings_group_message",
            ),
            sa.UniqueConstraint(
                "user_chat_id",
                "user_message_id",
                name="uq_support_relay_bindings_user_message",
            ),
        )

    indexes = {
        index["name"]
        for index in sa.inspect(op.get_bind()).get_indexes(TABLE_NAME)
    }
    if CREATED_AT_INDEX_NAME not in indexes:
        op.create_index(
            CREATED_AT_INDEX_NAME,
            TABLE_NAME,
            ["created_at"],
            unique=False,
        )

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(DELIVERY_TABLE_NAME):
        op.create_table(
            DELIVERY_TABLE_NAME,
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("group_chat_id", sa.BigInteger(), nullable=False),
            sa.Column("group_message_id", sa.BigInteger(), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("lease_token", sa.String(length=36), nullable=True),
            sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("delivered_message_id", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "group_chat_id < 0",
                name="ck_support_relay_deliveries_group_chat_negative",
            ),
            sa.CheckConstraint(
                "group_message_id > 0",
                name="ck_support_relay_deliveries_group_message_positive",
            ),
            sa.CheckConstraint(
                "status IN ('PROCESSING', 'UNKNOWN', 'DELIVERED')",
                name="ck_support_relay_deliveries_status",
            ),
            sa.CheckConstraint(
                "delivered_message_id IS NULL OR delivered_message_id > 0",
                name="ck_support_relay_deliveries_delivered_message_positive",
            ),
            sa.CheckConstraint(
                "(status = 'PROCESSING' AND delivered_message_id IS NULL "
                "AND delivered_at IS NULL AND ((lease_token IS NULL AND lease_until IS NULL) "
                "OR (lease_token IS NOT NULL AND lease_until IS NOT NULL))) "
                "OR (status = 'DELIVERED' AND delivered_message_id IS NOT NULL "
                "AND delivered_at IS NOT NULL AND lease_token IS NOT NULL "
                "AND lease_until IS NULL) "
                "OR (status = 'UNKNOWN' AND delivered_message_id IS NULL "
                "AND delivered_at IS NULL AND lease_token IS NOT NULL "
                "AND lease_until IS NULL)",
                name="ck_support_relay_deliveries_state",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "group_chat_id",
                "group_message_id",
                name="uq_support_relay_deliveries_group_message",
            ),
        )

    delivery_indexes = {
        index["name"]
        for index in sa.inspect(op.get_bind()).get_indexes(DELIVERY_TABLE_NAME)
    }
    if DELIVERY_CREATED_AT_INDEX_NAME not in delivery_indexes:
        op.create_index(
            DELIVERY_CREATED_AT_INDEX_NAME,
            DELIVERY_TABLE_NAME,
            ["created_at"],
            unique=False,
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(DELIVERY_TABLE_NAME):
        op.drop_table(DELIVERY_TABLE_NAME)
    if sa.inspect(op.get_bind()).has_table(TABLE_NAME):
        op.drop_table(TABLE_NAME)
