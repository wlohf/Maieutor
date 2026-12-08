"""Bind chat conversations optionally to a material, chapter, and study mode.

Revision ID: 20261208_88
Revises: 20261206_87
"""
from alembic import op
import sqlalchemy as sa

revision = "20261208_88"
down_revision = "20261206_87"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("chat_conversations") as batch_op:
        batch_op.add_column(sa.Column("material_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("chapter_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("study_mode", sa.String(20), nullable=True))
        batch_op.create_foreign_key(
            "fk_chat_conversations_material_id",
            "materials",
            ["material_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_chat_conversations_chapter_id",
            "chapters",
            ["chapter_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_chat_conversations_material_id", ["material_id"])
        batch_op.create_index("ix_chat_conversations_chapter_id", ["chapter_id"])


def downgrade():
    with op.batch_alter_table("chat_conversations") as batch_op:
        batch_op.drop_index("ix_chat_conversations_chapter_id")
        batch_op.drop_index("ix_chat_conversations_material_id")
        batch_op.drop_constraint("fk_chat_conversations_chapter_id", type_="foreignkey")
        batch_op.drop_constraint("fk_chat_conversations_material_id", type_="foreignkey")
        batch_op.drop_column("study_mode")
        batch_op.drop_column("chapter_id")
        batch_op.drop_column("material_id")
