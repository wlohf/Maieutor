"""Silent reflection, reversible compaction and structural transfer.

Revision ID: 20261209_93
Revises: 20261209_92
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_93"
down_revision = "20261209_92"
branch_labels = None
depends_on = None


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _add(table, columns):
    existing = _columns(table)
    with op.batch_alter_table(table) as batch:
        for column in columns:
            if column.name not in existing:
                batch.add_column(column)


def _indexes(table, columns):
    existing = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}
    for column in columns:
        name = f"ix_{table}_{column}"
        if name not in existing:
            op.create_index(name, table, [column])


def upgrade():
    _add("coach_preferences", [
        sa.Column("silent_reflection_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("memory_compaction_mode", sa.String(20), nullable=False, server_default="semi_auto"),
        sa.Column("cross_domain_transfer_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_awakened_at", sa.DateTime(), nullable=True),
    ])
    _add("user_memories", [
        sa.Column("merged_into_id", sa.Integer(), nullable=True),
        sa.Column("merge_group_id", sa.String(40), nullable=True),
    ])
    _indexes("user_memories", ["merged_into_id", "merge_group_id"])
    _add("concepts", [
        sa.Column("domain_tag", sa.String(60), nullable=True),
        sa.Column("structural_archetype", sa.String(60), nullable=True),
        sa.Column("mechanism_abstract", sa.Text(), nullable=True),
    ])
    _indexes("concepts", ["domain_tag", "structural_archetype"])
    _add("concept_edges", [sa.Column("rationale", sa.Text(), nullable=True)])
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "memory_compaction_proposals" not in tables:
        op.create_table(
            "memory_compaction_proposals",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("compaction_type", sa.String(20), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("auto_applied", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("title", sa.String(120), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("target_memory_id", sa.Integer(), nullable=True),
            sa.Column("source_memory_ids", sa.JSON(), nullable=False),
            sa.Column("snapshot_before", sa.JSON(), nullable=False),
            sa.Column("proposed_key", sa.String(100), nullable=False),
            sa.Column("proposed_value", sa.Text(), nullable=False),
            sa.Column("proposed_category", sa.String(50), nullable=False),
            sa.Column("proposed_confidence", sa.Float(), nullable=False),
            sa.Column("merged_evidence", sa.JSON(), nullable=False),
            sa.Column("merge_group_id", sa.String(40), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("applied_at", sa.DateTime(), nullable=True),
        )
    _indexes("memory_compaction_proposals", ["user_id", "status", "merge_group_id"])
    if "coach_metacognitive_insights" not in tables:
        op.create_table(
            "coach_metacognitive_insights",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("pattern_type", sa.String(50), nullable=False),
            sa.Column("pattern_label", sa.String(40), nullable=False),
            sa.Column("severity", sa.String(20), nullable=False, server_default="gentle"),
            sa.Column("title", sa.String(120), nullable=False),
            sa.Column("observation", sa.Text(), nullable=False),
            sa.Column("reflection_question", sa.Text(), nullable=False),
            sa.Column("quick_replies", sa.JSON(), nullable=False),
            sa.Column("evidence_refs", sa.JSON(), nullable=False),
            sa.Column("transfer_bridge", sa.JSON(), nullable=True),
            sa.Column("delivery_mode", sa.String(24), nullable=False, server_default="silent_board"),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("chat_conversations.id"), nullable=True),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    _indexes("coach_metacognitive_insights", ["user_id", "pattern_type", "status", "fingerprint"])


def downgrade():
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("coach_metacognitive_insights", "memory_compaction_proposals"):
        if table in tables:
            op.drop_table(table)
    for table, names in (
        ("concept_edges", ["rationale"]),
        ("concepts", ["domain_tag", "structural_archetype", "mechanism_abstract"]),
        ("user_memories", ["merged_into_id", "merge_group_id"]),
        ("coach_preferences", ["silent_reflection_enabled", "memory_compaction_mode",
                               "cross_domain_transfer_enabled", "last_awakened_at"]),
    ):
        existing = _columns(table)
        indexes = sa.inspect(op.get_bind()).get_indexes(table)
        with op.batch_alter_table(table) as batch:
            for index in indexes:
                if set(index["column_names"]) & set(names):
                    batch.drop_index(index["name"])
            for name in reversed(names):
                if name in existing:
                    batch.drop_column(name)
