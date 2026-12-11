"""Add period_plans and period_plan_revisions for monthly/weekly hierarchical planning.

Revision ID: 20261211_100
Revises: 20261211_99
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_100"
down_revision = "20261211_99"
branch_labels = None
depends_on = None


def _table_names() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def _index_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {item["name"] for item in inspector.get_indexes(table)}


def upgrade() -> None:
    tables = _table_names()
    if "period_plans" not in tables:
        op.create_table(
            "period_plans",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("period_type", sa.String(10), nullable=False),
            sa.Column("period_key", sa.String(16), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", "period_type", "period_key", name="uq_periodplan_user_type_key"),
            sa.CheckConstraint("period_type IN ('month', 'week')", name="ck_period_plans_period_type"),
        )
    if "ix_period_plans_user_id" not in _index_names("period_plans"):
        op.create_index("ix_period_plans_user_id", "period_plans", ["user_id"])

    tables = _table_names()
    if "period_plan_revisions" not in tables:
        op.create_table(
            "period_plan_revisions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("plan_id", sa.Integer(), sa.ForeignKey("period_plans.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("period_type", sa.String(10), nullable=False),
            sa.Column("period_key", sa.String(16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("plan_id", "version", name="uq_period_plan_revision"),
            sa.CheckConstraint("period_type IN ('month', 'week')", name="ck_period_plan_revisions_period_type"),
        )
    rev_indexes = _index_names("period_plan_revisions")
    if "ix_period_plan_revisions_plan_id" not in rev_indexes:
        op.create_index("ix_period_plan_revisions_plan_id", "period_plan_revisions", ["plan_id"])
    if "ix_period_plan_revisions_user_id" not in rev_indexes:
        op.create_index("ix_period_plan_revisions_user_id", "period_plan_revisions", ["user_id"])


def downgrade() -> None:
    tables = _table_names()
    if "period_plan_revisions" in tables:
        op.drop_table("period_plan_revisions")
    if "period_plans" in tables:
        op.drop_table("period_plans")
