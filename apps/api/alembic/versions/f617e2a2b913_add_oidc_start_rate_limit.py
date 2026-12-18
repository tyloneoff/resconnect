"""add OIDC start rate-limit state

Revision ID: f617e2a2b913
Revises: d4e8f0a91b52
Create Date: 2026-08-01
"""

from alembic import op
import sqlalchemy as sa


revision = "f617e2a2b913"
down_revision = "d4e8f0a91b52"
branch_labels = None
depends_on = None


INDEX_NAME = "ix_telegram_oidc_login_requests_client_ip_hash_created_at"
CREATED_AT_INDEX_NAME = "ix_telegram_oidc_login_requests_created_at"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("telegram_oidc_login_requests"):
        return
    columns = {column["name"] for column in inspector.get_columns("telegram_oidc_login_requests")}
    if "client_ip_hash" not in columns:
        op.add_column(
            "telegram_oidc_login_requests",
            sa.Column("client_ip_hash", sa.String(length=64), nullable=True),
        )
    indexes = {index["name"] for index in inspector.get_indexes("telegram_oidc_login_requests")}
    if INDEX_NAME not in indexes:
        op.create_index(
            INDEX_NAME,
            "telegram_oidc_login_requests",
            ["client_ip_hash", "created_at"],
            unique=False,
        )
    if CREATED_AT_INDEX_NAME not in indexes:
        op.create_index(
            CREATED_AT_INDEX_NAME,
            "telegram_oidc_login_requests",
            ["created_at"],
            unique=False,
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("telegram_oidc_login_requests"):
        return
    indexes = {index["name"] for index in inspector.get_indexes("telegram_oidc_login_requests")}
    if CREATED_AT_INDEX_NAME in indexes:
        op.drop_index(CREATED_AT_INDEX_NAME, table_name="telegram_oidc_login_requests")
    if INDEX_NAME in indexes:
        op.drop_index(INDEX_NAME, table_name="telegram_oidc_login_requests")
    columns = {column["name"] for column in inspector.get_columns("telegram_oidc_login_requests")}
    if "client_ip_hash" in columns:
        op.drop_column("telegram_oidc_login_requests", "client_ip_hash")
