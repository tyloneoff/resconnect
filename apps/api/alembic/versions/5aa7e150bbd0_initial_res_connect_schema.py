"""initial res connect schema

Revision ID: 5aa7e150bbd0
Revises: 
Create Date: 2026-07-10 16:59:56.517312
"""
from alembic import op

from res_connect_api.database import Base
from res_connect_api import models  # noqa: F401


revision = '5aa7e150bbd0'
down_revision = None
branch_labels = None
depends_on = None

def upgrade() -> None:
    # The project has not been publicly released yet. Keep the first revision
    # as the authoritative clean-install snapshot; later revisions remain
    # idempotent so existing pre-release databases can still move forward.
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
