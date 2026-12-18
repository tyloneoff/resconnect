"""separate onboarding and promo trial claims

Revision ID: f8c0b32a9d51
Revises: f617e2a2b913
Create Date: 2026-09-10
"""

from alembic import op
import sqlalchemy as sa


revision = "f8c0b32a9d51"
down_revision = "c7a6e1d92f40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("trial_claims")
    }
    with op.batch_alter_table("trial_claims") as batch_op:
        for name in ("uq_trial_claims_user_id", "uq_trial_claims_telegram_id"):
            if name in constraints:
                batch_op.drop_constraint(name, type_="unique")
        batch_op.create_unique_constraint(
            "uq_trial_claims_user_source", ["user_id", "source"]
        )


def downgrade() -> None:
    with op.batch_alter_table("trial_claims") as batch_op:
        batch_op.drop_constraint("uq_trial_claims_user_source", type_="unique")
        batch_op.create_unique_constraint("uq_trial_claims_user_id", ["user_id"])
        batch_op.create_unique_constraint(
            "uq_trial_claims_telegram_id", ["telegram_id"]
        )
