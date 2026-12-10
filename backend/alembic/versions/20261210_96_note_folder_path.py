"""Add virtual folder_path to notes for unified Knowledge Library file tree.

Revision ID: 20261210_96
Revises: 20261210_95
"""
from alembic import op
import sqlalchemy as sa

revision = "20261210_96"
down_revision = "20261210_95"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _columns("notes")
    with op.batch_alter_table("notes") as batch:
        if "folder_path" not in existing:
            batch.add_column(sa.Column("folder_path", sa.String(500), nullable=True))
    existing_idx = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("notes")}
    if "ix_notes_folder_path" not in existing_idx:
        op.create_index("ix_notes_folder_path", "notes", ["folder_path"])


def downgrade() -> None:
    existing = _columns("notes")
    indexes = sa.inspect(op.get_bind()).get_indexes("notes")
    with op.batch_alter_table("notes") as batch:
        for index in indexes:
            if "folder_path" in set(index["column_names"]):
                batch.drop_index(index["name"])
        if "folder_path" in existing:
            batch.drop_column("folder_path")
