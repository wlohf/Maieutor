"""Durable chapter preparation queue and chapter-scoped retrieval manifests.

Revision ID: 20261211_99
Revises: 20261211_98
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_99"
down_revision = "20261211_98"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("materials", sa.Column("pdf_text_layer", sa.Boolean(), nullable=True))
    op.add_column("chapters", sa.Column("prepared_content_hash", sa.String(64), nullable=True))
    op.create_table(
        "chapter_prep_jobs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("material_id", sa.Integer(), sa.ForeignKey("materials.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chapter_id", sa.Integer(), sa.ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False, server_default="prepare"),
        sa.Column("priority", sa.SmallInteger(), nullable=False, server_default="50"),
        sa.Column("sequence_hint", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("available_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("material_id", "chapter_id", "stage", name="uq_chapter_prep_job_stage"),
        sa.CheckConstraint("status IN ('queued', 'running', 'ready', 'failed', 'cancelled')", name="ck_chapter_prep_job_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_chapter_prep_job_attempts"),
    )
    op.create_index("ix_chapter_prep_jobs_material_id", "chapter_prep_jobs", ["material_id"])
    op.create_index("ix_chapter_prep_jobs_chapter_id", "chapter_prep_jobs", ["chapter_id"])
    op.create_index("ix_chapter_prep_claim", "chapter_prep_jobs", ["status", "priority", "sequence_hint", "available_at"])
    op.create_index("ix_chapter_prep_lease", "chapter_prep_jobs", ["status", "lease_expires_at"])
    # batch_alter_table also supports adding/removing the FK on SQLite.
    with op.batch_alter_table("retrieval_projection_chunks") as batch:
        batch.add_column(sa.Column("chapter_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("page_start", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("page_end", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_retrieval_chunk_chapter", "chapters", ["chapter_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_retrieval_chunks_projection_chapter", ["projection_id", "chapter_id"])


def downgrade() -> None:
    with op.batch_alter_table("retrieval_projection_chunks") as batch:
        batch.drop_index("ix_retrieval_chunks_projection_chapter")
        batch.drop_constraint("fk_retrieval_chunk_chapter", type_="foreignkey")
        batch.drop_column("page_end")
        batch.drop_column("page_start")
        batch.drop_column("chapter_id")
    op.drop_table("chapter_prep_jobs")
    op.drop_column("chapters", "prepared_content_hash")
    op.drop_column("materials", "pdf_text_layer")
