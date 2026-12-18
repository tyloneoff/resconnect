"""add session revocation and Telegram avatar

Revision ID: 71c6f29d04a8
Revises: 0c1f7a2e9d44
Create Date: 2026-07-29
"""

from alembic import op
import sqlalchemy as sa


revision = "71c6f29d04a8"
down_revision = "0c1f7a2e9d44"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("users")
    }
    if "telegram_photo_url" not in columns:
        op.add_column(
            "users",
            sa.Column("telegram_photo_url", sa.String(length=2048), nullable=True),
        )
    if "session_version" not in columns:
        op.add_column(
            "users",
            sa.Column(
                "session_version",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )


def downgrade() -> None:
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("users")
    }
    if "session_version" in columns:
        op.drop_column("users", "session_version")
    if "telegram_photo_url" in columns:
        op.drop_column("users", "telegram_photo_url")
