"""Add distillation_policy_json to coach_preferences for coach-managed adaptive distillation.

Revision ID: 20261211_98
Revises: 20261210_97
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_98"
down_revision = "20261210_97"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if "distillation_policy_json" not in _columns("coach_preferences"):
        op.add_column(
            "coach_preferences",
            sa.Column("distillation_policy_json", sa.JSON(), nullable=True),
        )


def downgrade() -> None:
    if "distillation_policy_json" in _columns("coach_preferences"):
        op.drop_column("coach_preferences", "distillation_policy_json")
