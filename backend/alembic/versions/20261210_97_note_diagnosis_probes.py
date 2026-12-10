"""Add note_diagnosis_records table for nightly note review & next-day Socratic probes.

Revision ID: 20261210_97
Revises: 20261210_96
"""
from alembic import op
import sqlalchemy as sa

revision = "20261210_97"
down_revision = "20261210_96"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _indexes(table: str, columns: list[str]) -> None:
    existing = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}
    for column in columns:
        name = f"ix_{table}_{column}"
        if name not in existing:
            op.create_index(name, table, [column])


def upgrade() -> None:
    if "note_diagnosis_records" not in _tables():
        op.create_table(
            "note_diagnosis_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("note_id", sa.Integer(), sa.ForeignKey("notes.id", ondelete="CASCADE"), nullable=False),
            sa.Column("note_title", sa.String(200), nullable=False, server_default=""),
            sa.Column("note_content_hash", sa.String(64), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="no_issue"),
            sa.Column("issue_type", sa.String(32), nullable=True),
            sa.Column("note_excerpt", sa.Text(), nullable=True),
            sa.Column("material_id", sa.Integer(), sa.ForeignKey("materials.id", ondelete="SET NULL"), nullable=True),
            sa.Column("material_title", sa.String(255), nullable=True),
            sa.Column("material_evidence", sa.Text(), nullable=True),
            sa.Column("socratic_probe", sa.Text(), nullable=True),
            sa.Column("internal_gap_summary", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("surfaced_at", sa.DateTime(), nullable=True),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "note_id", "note_content_hash", name="uq_note_diagnosis_user_note_hash"),
        )
    _indexes("note_diagnosis_records", ["user_id", "note_id", "status", "created_at"])


def downgrade() -> None:
    if "note_diagnosis_records" in _tables():
        op.drop_table("note_diagnosis_records")
