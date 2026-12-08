"""Phase 3: session settlement watermarks/provenance and chapter learning states.

Revision ID: 20261209_91
Revises: 20261209_90
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_91"
down_revision = "20261209_90"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("conversation_summaries") as batch_op:
        batch_op.add_column(sa.Column("settled_until_message_id", sa.Integer(), nullable=True))

    with op.batch_alter_table("anki_cards") as batch_op:
        batch_op.add_column(sa.Column("chapter_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("concept_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("source_conversation_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("evidence_message_ids", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("distill_tier", sa.String(20), nullable=True))
        batch_op.add_column(sa.Column("retracted_at", sa.DateTime(), nullable=True))
        batch_op.create_foreign_key(
            "fk_anki_cards_chapter_id",
            "chapters",
            ["chapter_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_anki_cards_concept_id",
            "concepts",
            ["concept_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_anki_cards_source_conversation_id",
            "chat_conversations",
            ["source_conversation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_anki_cards_chapter_id", ["chapter_id"])
        batch_op.create_index("ix_anki_cards_concept_id", ["concept_id"])
        batch_op.create_index("ix_anki_cards_source_conversation_id", ["source_conversation_id"])

    with op.batch_alter_table("wrong_questions") as batch_op:
        batch_op.add_column(sa.Column("source_conversation_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("evidence_message_ids", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("retracted_at", sa.DateTime(), nullable=True))
        batch_op.create_foreign_key(
            "fk_wrong_questions_source_conversation_id",
            "chat_conversations",
            ["source_conversation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_wrong_questions_source_conversation_id", ["source_conversation_id"])

    op.create_table(
        "chapter_learning_states",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chapter_id", sa.Integer(), sa.ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("mastered_points", sa.JSON(), nullable=True),
        sa.Column("current_stop_point", sa.Text(), nullable=True),
        sa.Column("unresolved_confusions", sa.JSON(), nullable=True),
        sa.Column("pending_checks", sa.JSON(), nullable=True),
        sa.Column("preferred_example_style", sa.Text(), nullable=True),
        sa.Column(
            "last_conversation_id",
            sa.Integer(),
            sa.ForeignKey("chat_conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "chapter_id", name="uq_chapter_learning_states_user_chapter"),
    )
    op.create_index("ix_chapter_learning_states_user_id", "chapter_learning_states", ["user_id"])
    op.create_index("ix_chapter_learning_states_chapter_id", "chapter_learning_states", ["chapter_id"])
    op.create_index(
        "ix_chapter_learning_states_last_conversation_id",
        "chapter_learning_states",
        ["last_conversation_id"],
    )


def downgrade():
    op.drop_index("ix_chapter_learning_states_last_conversation_id", table_name="chapter_learning_states")
    op.drop_index("ix_chapter_learning_states_chapter_id", table_name="chapter_learning_states")
    op.drop_index("ix_chapter_learning_states_user_id", table_name="chapter_learning_states")
    op.drop_table("chapter_learning_states")

    with op.batch_alter_table("wrong_questions") as batch_op:
        batch_op.drop_index("ix_wrong_questions_source_conversation_id")
        batch_op.drop_constraint("fk_wrong_questions_source_conversation_id", type_="foreignkey")
        batch_op.drop_column("retracted_at")
        batch_op.drop_column("evidence_message_ids")
        batch_op.drop_column("source_conversation_id")

    with op.batch_alter_table("anki_cards") as batch_op:
        batch_op.drop_index("ix_anki_cards_source_conversation_id")
        batch_op.drop_index("ix_anki_cards_concept_id")
        batch_op.drop_index("ix_anki_cards_chapter_id")
        batch_op.drop_constraint("fk_anki_cards_source_conversation_id", type_="foreignkey")
        batch_op.drop_constraint("fk_anki_cards_concept_id", type_="foreignkey")
        batch_op.drop_constraint("fk_anki_cards_chapter_id", type_="foreignkey")
        batch_op.drop_column("retracted_at")
        batch_op.drop_column("distill_tier")
        batch_op.drop_column("evidence_message_ids")
        batch_op.drop_column("source_conversation_id")
        batch_op.drop_column("concept_id")
        batch_op.drop_column("chapter_id")

    with op.batch_alter_table("conversation_summaries") as batch_op:
        batch_op.drop_column("settled_until_message_id")
