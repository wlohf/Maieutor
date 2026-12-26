"""Add material_sort_preferences table for per-user global and per-folder material sorting.

Revision ID: 20261226_111
Revises: 20261220_110
Create Date: 2026-12-26 09:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261226_111"
down_revision = "20261220_110"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "material_sort_preferences" not in set(inspector.get_table_names()):
        op.create_table(
            "material_sort_preferences",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("folder_path", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("sort_mode", sa.String(length=32), nullable=False, server_default="name_asc"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "user_id",
                "folder_path",
                name="uq_material_sort_prefs_user_folder",
            ),
        )
        op.create_index("ix_material_sort_prefs_user", "material_sort_preferences", ["user_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "material_sort_preferences" in set(inspector.get_table_names()):
        op.drop_table("material_sort_preferences")
