"""AI silent auto-classification and tagging fields for Anki cards and wrong questions.

Revision ID: 20261210_95
Revises: 20261209_94
"""
from alembic import op
import sqlalchemy as sa

revision = "20261210_95"
down_revision = "20261209_94"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _add(table: str, columns: list[sa.Column]) -> None:
    existing = _columns(table)
    with op.batch_alter_table(table) as batch:
        for column in columns:
            if column.name not in existing:
                batch.add_column(column)


def _indexes(table: str, columns: list[str]) -> None:
    existing = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}
    for column in columns:
        name = f"ix_{table}_{column}"
        if name not in existing:
            op.create_index(name, table, [column])


def _drop_columns(table: str, names: list[str]) -> None:
    existing = _columns(table)
    indexes = sa.inspect(op.get_bind()).get_indexes(table)
    with op.batch_alter_table(table) as batch:
        for index in indexes:
            if set(index["column_names"]) & set(names):
                batch.drop_index(index["name"])
        for name in reversed(names):
            if name in existing:
                batch.drop_column(name)


def upgrade() -> None:
    _add(
        "anki_cards",
        [
            sa.Column("category", sa.String(80), nullable=True),
            sa.Column("tags_source", sa.String(16), nullable=False, server_default="auto"),
            sa.Column("ai_classified_at", sa.DateTime(), nullable=True),
        ],
    )
    _indexes("anki_cards", ["category", "tags_source"])

    _add(
        "wrong_questions",
        [
            sa.Column("error_type", sa.String(40), nullable=True),
            sa.Column("tags", sa.String(255), nullable=True),
            sa.Column("tags_source", sa.String(16), nullable=False, server_default="auto"),
            sa.Column("ai_classified_at", sa.DateTime(), nullable=True),
        ],
    )
    _indexes("wrong_questions", ["error_type", "tags_source"])


def downgrade() -> None:
    _drop_columns("wrong_questions", ["error_type", "tags", "tags_source", "ai_classified_at"])
    _drop_columns("anki_cards", ["category", "tags_source", "ai_classified_at"])
