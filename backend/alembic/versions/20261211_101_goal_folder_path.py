"""Add optional folder_path to goals so a goal can bind an entire material folder.

Revision ID: 20261211_101
Revises: 20261211_100
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_101"
down_revision = "20261211_100"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _columns("goals")
    with op.batch_alter_table("goals") as batch:
        if "folder_path" not in existing:
            batch.add_column(sa.Column("folder_path", sa.String(300), nullable=True))
    existing_idx = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("goals")}
    if "ix_goals_folder_path" not in existing_idx:
        op.create_index("ix_goals_folder_path", "goals", ["folder_path"])


def downgrade() -> None:
    existing = _columns("goals")
    indexes = sa.inspect(op.get_bind()).get_indexes("goals")
    with op.batch_alter_table("goals") as batch:
        for index in indexes:
            if "folder_path" in set(index["column_names"]):
                batch.drop_index(index["name"])
        if "folder_path" in existing:
            batch.drop_column("folder_path")
