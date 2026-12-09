"""Scanned PDF OCR cache/jobs, material doc_role, and folder-level mindmaps.

Revision ID: 20261209_94
Revises: 20261209_93
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_94"
down_revision = "20261209_93"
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


def upgrade() -> None:
    _add("materials", [
        sa.Column("doc_role", sa.String(24), nullable=False, server_default="textbook"),
        sa.Column("doc_role_source", sa.String(16), nullable=False, server_default="auto"),
    ])
    _indexes("materials", ["doc_role"])

    tables = set(sa.inspect(op.get_bind()).get_table_names())

    if "material_ocr_pages" not in tables:
        op.create_table(
            "material_ocr_pages",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("material_id", sa.Integer(), sa.ForeignKey("materials.id", ondelete="CASCADE"), nullable=False),
            sa.Column("page_number", sa.Integer(), nullable=False),
            sa.Column("content", sa.Text(), nullable=False, server_default=""),
            sa.Column("engine", sa.String(40), nullable=False, server_default="vlm"),
            sa.Column("model_name", sa.String(120), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("material_id", "page_number", name="uq_material_ocr_pages_mat_page"),
        )
    _indexes("material_ocr_pages", ["user_id", "material_id"])

    if "material_ocr_jobs" not in tables:
        op.create_table(
            "material_ocr_jobs",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("material_id", sa.Integer(), sa.ForeignKey("materials.id", ondelete="CASCADE"), nullable=False),
            sa.Column("chapter_id", sa.Integer(), sa.ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True),
            sa.Column("scope", sa.String(24), nullable=False, server_default="full"),
            sa.Column("start_page", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("end_page", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("total_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("completed_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cached_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(24), nullable=False, server_default="running"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
    _indexes("material_ocr_jobs", ["user_id", "material_id", "chapter_id", "status"])

    if "folder_mindmaps" not in tables:
        op.create_table(
            "folder_mindmaps",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("folder_path", sa.String(300), nullable=False),
            sa.Column("included_material_ids", sa.JSON(), nullable=True),
            sa.Column("excluded_material_ids", sa.JSON(), nullable=True),
            sa.Column("mindmap_source", sa.Text(), nullable=True),
            sa.Column("is_custom_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", "folder_path", name="uq_folder_mindmaps_user_path"),
        )
    _indexes("folder_mindmaps", ["user_id", "folder_path"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("folder_mindmaps", "material_ocr_jobs", "material_ocr_pages"):
        if table in tables:
            op.drop_table(table)

    existing = _columns("materials")
    indexes = sa.inspect(op.get_bind()).get_indexes("materials")
    names = ["doc_role", "doc_role_source"]
    with op.batch_alter_table("materials") as batch:
        for index in indexes:
            if set(index["column_names"]) & set(names):
                batch.drop_index(index["name"])
        for name in reversed(names):
            if name in existing:
                batch.drop_column(name)
