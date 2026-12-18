"""add web login requests and verified HWID clients

Revision ID: d81f6c44b7a2
Revises: a42b817c6e31
"""

from alembic import op
import sqlalchemy as sa


revision = "d81f6c44b7a2"
down_revision = "a42b817c6e31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("telegram_login_requests"):
        op.create_table(
            "telegram_login_requests",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("poll_secret_hash", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
        )
    indexes = {index["name"] for index in inspector.get_indexes("telegram_login_requests")}
    status_index = op.f("ix_telegram_login_requests_status")
    if status_index not in indexes:
        op.create_index(status_index, "telegram_login_requests", ["status"], unique=False)

    clients = [
        ("happ", "Happ", '["ios", "android", "windows", "macos"]', True),
        ("streisand", "Streisand", '["ios"]', True),
        ("flclashx", "FlClashX", '["android", "windows", "macos"]', True),
        ("koala-clash", "Koala Clash", '["windows", "macos"]', True),
        ("prizrak-box", "Prizrak-Box", '["windows", "macos"]', True),
        ("clash-mi", "Clash Mi", '["ios"]', True),
        ("rabbit-hole", "RabbitHole", '["ios", "macos"]', True),
        ("v2raytun", "v2RayTun", '["ios", "android"]', True),
    ]
    for code, name, platforms, enabled_default in clients:
        op.execute(sa.text(
            "INSERT INTO client_apps (code, name, platforms, hwid_supported, hwid_enabled_by_default, verification_status, is_enabled) "
            "VALUES (:code, :name, CAST(:platforms AS json), true, :enabled_default, 'VERIFIED', true) "
            "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, platforms = EXCLUDED.platforms, hwid_supported = true, "
            "hwid_enabled_by_default = EXCLUDED.hwid_enabled_by_default, verification_status = 'VERIFIED', is_enabled = true"
        ).bindparams(code=code, name=name, platforms=platforms, enabled_default=enabled_default))
    op.execute("UPDATE client_apps SET is_enabled = false WHERE code IN ('karing', 'deskbox', 'shadowrocket')")


def downgrade() -> None:
    op.drop_index(op.f("ix_telegram_login_requests_status"), table_name="telegram_login_requests")
    op.drop_table("telegram_login_requests")
    for code in ("streisand", "flclashx", "koala-clash", "prizrak-box", "clash-mi"):
        op.execute(sa.text("DELETE FROM client_apps WHERE code = :code").bindparams(code=code))
