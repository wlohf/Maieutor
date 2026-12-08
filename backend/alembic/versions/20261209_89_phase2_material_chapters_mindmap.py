"""Phase 2: lazy chapter extraction, chapter/book mindmaps, and dynamic material roadmap.

Revision ID: 20261209_89
Revises: 20261208_88
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_89"
down_revision = "20261208_88"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("chapters") as batch_op:
        batch_op.add_column(sa.Column("page_start", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("page_end", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("content_status", sa.String(20), nullable=False, server_default="ready")
        )
        batch_op.add_column(sa.Column("mindmap_source", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("mindmap_updated_at", sa.DateTime(), nullable=True))

    with op.batch_alter_table("materials") as batch_op:
        batch_op.add_column(
            sa.Column("outline_status", sa.String(20), nullable=False, server_default="pending")
        )
        batch_op.add_column(sa.Column("page_count", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("book_mindmap_source", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("dynamic_roadmap_json", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("materials") as batch_op:
        batch_op.drop_column("dynamic_roadmap_json")
        batch_op.drop_column("book_mindmap_source")
        batch_op.drop_column("page_count")
        batch_op.drop_column("outline_status")

    with op.batch_alter_table("chapters") as batch_op:
        batch_op.drop_column("mindmap_updated_at")
        batch_op.drop_column("mindmap_source")
        batch_op.drop_column("content_status")
        batch_op.drop_column("page_end")
        batch_op.drop_column("page_start")
