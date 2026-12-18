"""offer only verified HWID-capable clients

Revision ID: f31d6b87a420
Revises: e94c2154b1f0
"""

from alembic import op
import sqlalchemy as sa


revision = "f31d6b87a420"
down_revision = "e94c2154b1f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE client_apps SET is_enabled = false, hwid_supported = false, "
        "verification_status = 'DISABLED' WHERE code IN ('rabbit-hole', 'streisand')"
    )
    clients = [
        ("karing", "Karing", '["ios", "android", "windows", "macos"]', True),
        ("shadowrocket", "Shadowrocket", '["ios"]', False),
    ]
    for code, name, platforms, enabled_default in clients:
        op.execute(sa.text(
            "INSERT INTO client_apps (code, name, platforms, hwid_supported, hwid_enabled_by_default, verification_status, is_enabled) "
            "VALUES (:code, :name, CAST(:platforms AS json), true, :enabled_default, 'VERIFIED', true) "
            "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, platforms = EXCLUDED.platforms, hwid_supported = true, "
            "hwid_enabled_by_default = EXCLUDED.hwid_enabled_by_default, verification_status = 'VERIFIED', is_enabled = true"
        ).bindparams(code=code, name=name, platforms=platforms, enabled_default=enabled_default))


def downgrade() -> None:
    op.execute("DELETE FROM client_apps WHERE code IN ('karing', 'shadowrocket')")
    op.execute(
        "UPDATE client_apps SET is_enabled = true, hwid_supported = true, "
        "verification_status = 'VERIFIED' WHERE code = 'rabbit-hole'"
    )
