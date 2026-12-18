"""disable client without documented device tracking

Revision ID: e94c2154b1f0
Revises: d81f6c44b7a2
"""

from alembic import op


revision = "e94c2154b1f0"
down_revision = "d81f6c44b7a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE client_apps SET is_enabled = false, hwid_supported = false, "
        "verification_status = 'DISABLED' WHERE code = 'streisand'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE client_apps SET is_enabled = true, hwid_supported = true, "
        "verification_status = 'VERIFIED' WHERE code = 'streisand'"
    )
