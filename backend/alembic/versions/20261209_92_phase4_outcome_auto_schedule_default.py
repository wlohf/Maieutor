"""Phase 4 T4.1: default GoalOutcomePolicy.auto_schedule to true.

Revision ID: 20261209_92
Revises: 20261209_91
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_92"
down_revision = "20261209_91"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("goal_outcome_policies") as batch_op:
        batch_op.alter_column(
            "auto_schedule",
            existing_type=sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        )


def downgrade():
    with op.batch_alter_table("goal_outcome_policies") as batch_op:
        batch_op.alter_column(
            "auto_schedule",
            existing_type=sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        )
