"""Add chat_project_folders table for dynamic folder-to-project material binding.

Revision ID: 20261209_90
Revises: 20261209_89
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_90"
down_revision = "20261209_89"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_project_folders",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("chat_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("folder_path", sa.String(400), nullable=False),
        sa.Column(
            "include_subfolders",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "folder_path", name="uq_chat_project_folders_project_path"),
    )
    op.create_index("ix_chat_project_folders_project_id", "chat_project_folders", ["project_id"])


def downgrade():
    op.drop_index("ix_chat_project_folders_project_id", table_name="chat_project_folders")
    op.drop_table("chat_project_folders")
