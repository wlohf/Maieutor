"""Add anchor_cases and anchor_case_revisions tables for evolving case-based learning.

Revision ID: 20261211_102
Revises: 20261211_101
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_102"
down_revision = "20261211_101"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    existing = _tables()
    if "anchor_cases" not in existing:
        op.create_table(
            "anchor_cases",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("owner_type", sa.String(20), nullable=False, server_default="goal"),
            sa.Column("owner_id", sa.Integer(), nullable=False),
            sa.Column("anchor_mode", sa.String(30), nullable=False, server_default="evolving_system"),
            sa.Column("origin", sa.String(30), nullable=False, server_default="pedagogical_sandbox"),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("goal_summary", sa.Text(), nullable=True),
            sa.Column("current_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("version_label", sa.String(32), nullable=False, server_default="V1.0"),
            sa.Column("blueprint_json", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", "owner_type", "owner_id", name="uq_anchor_cases_owner_scope"),
            sa.CheckConstraint("owner_type IN ('goal', 'project', 'material')", name="ck_anchor_cases_owner_type"),
            sa.CheckConstraint(
                "anchor_mode IN ('evolving_system', 'problem_chain', 'recurring_scenario', 'framework_only')",
                name="ck_anchor_cases_mode",
            ),
            sa.CheckConstraint(
                "origin IN ('pedagogical_sandbox', 'user_real_project')",
                name="ck_anchor_cases_origin",
            ),
            sa.CheckConstraint("status IN ('active', 'paused', 'archived')", name="ck_anchor_cases_status"),
            sa.CheckConstraint("current_version >= 1", name="ck_anchor_cases_version"),
            sa.CheckConstraint("revision >= 1", name="ck_anchor_cases_revision"),
        )
        op.create_index("ix_anchor_cases_user_id", "anchor_cases", ["user_id"])
        op.create_index("ix_anchor_cases_owner_id", "anchor_cases", ["owner_id"])
        op.create_index("ix_anchor_cases_user_status", "anchor_cases", ["user_id", "status"])

    if "anchor_case_revisions" not in existing:
        op.create_table(
            "anchor_case_revisions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("case_id", sa.Integer(), sa.ForeignKey("anchor_cases.id", ondelete="CASCADE"), nullable=False),
            sa.Column("from_version", sa.Integer(), nullable=False),
            sa.Column("to_version", sa.Integer(), nullable=False),
            sa.Column("to_version_label", sa.String(32), nullable=False),
            sa.Column("change_kind", sa.String(24), nullable=False, server_default="evolve"),
            sa.Column("status", sa.String(20), nullable=False, server_default="confirmed"),
            sa.Column("trigger_problem", sa.Text(), nullable=True),
            sa.Column("changes_json", sa.JSON(), nullable=False),
            sa.Column("proposed_blueprint_json", sa.JSON(), nullable=True),
            sa.Column("user_summary", sa.Text(), nullable=True),
            sa.Column("source", sa.String(30), nullable=False, server_default="user"),
            sa.Column("idempotency_key", sa.String(120), nullable=True),
            sa.Column("linked_chapter_id", sa.Integer(), sa.ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True),
            sa.Column("linked_conversation_id", sa.Integer(), sa.ForeignKey("chat_conversations.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("confirmed_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "change_kind IN ('init', 'evolve', 'refactor', 'no_case_change', 'manual_edit')",
                name="ck_anchor_case_revisions_kind",
            ),
            sa.CheckConstraint(
                "status IN ('draft', 'confirmed', 'discarded')",
                name="ck_anchor_case_revisions_status",
            ),
        )
        op.create_index("ix_anchor_case_revisions_user_id", "anchor_case_revisions", ["user_id"])
        op.create_index("ix_anchor_case_revisions_case_id", "anchor_case_revisions", ["case_id"])
        op.create_index("ix_anchor_case_revisions_case_status", "anchor_case_revisions", ["case_id", "status"])
        op.create_index(
            "uq_anchor_case_revisions_idempotency",
            "anchor_case_revisions",
            ["user_id", "case_id", "idempotency_key"],
            unique=True,
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        )


def downgrade() -> None:
    existing = _tables()
    if "anchor_case_revisions" in existing:
        op.drop_table("anchor_case_revisions")
    if "anchor_cases" in existing:
        op.drop_table("anchor_cases")
