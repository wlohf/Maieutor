"""Goal-aware assessment policies and delayed retest evidence.

No global interview assumption: each goal chooses its assessment mode.
"""
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, text
from sqlalchemy.sql import func
from app.database import Base


class GoalOutcomePolicy(Base):
    __tablename__ = "goal_outcome_policies"
    __table_args__ = (UniqueConstraint("goal_id", name="uq_goal_outcome_policy_goal"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    goal_id = Column(Integer, ForeignKey("goals.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    mode = Column(String(24), nullable=False, default="goal_based")
    source_material_id = Column(Integer, ForeignKey("materials.id", ondelete="SET NULL"), nullable=True)
    daily_remediation_limit = Column(Integer, nullable=False, server_default="2", default=2)
    auto_schedule = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    retest_delay_days = Column(Integer, nullable=False, server_default="2", default=2)
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class OutcomeRetest(Base):
    __tablename__ = "outcome_retests"
    __table_args__ = (
        UniqueConstraint("user_id", "evaluation_id", name="uq_outcome_retest_evaluation"),
        Index("ix_outcome_retests_due_owner", "user_id", "due_date", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    goal_id = Column(Integer, ForeignKey("goals.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)
    evaluation_id = Column(Integer, ForeignKey("output_evaluations.id", ondelete="CASCADE"), nullable=False)
    due_date = Column(Date, nullable=False)
    mode = Column(String(24), nullable=False)
    question_id = Column(Integer, ForeignKey("questions.id", ondelete="SET NULL"), nullable=True)
    question_text = Column(Text, nullable=True)
    source_ref = Column(JSON, nullable=True)
    status = Column(String(24), nullable=False, server_default="scheduled", default="scheduled")
    response_text = Column(Text, nullable=True)
    response_score = Column(Integer, nullable=True)
    answer_without_hints = Column(Boolean, nullable=True)
    evidence_kind = Column(String(30), nullable=True)
    evidence_quality = Column(String(30), nullable=True)
    linked_evaluation_id = Column(Integer, ForeignKey("output_evaluations.id", ondelete="SET NULL"), nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
