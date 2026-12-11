"""月计划 / 周计划周期模型（与 daily_plans 组成三级计划体系）。"""
from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.sql import func

from app.database import Base


class PeriodPlan(Base):
    """周期计划表（月计划 / 周计划，按 user + period_type + period_key 唯一）。"""

    __tablename__ = "period_plans"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "period_type",
            "period_key",
            name="uq_periodplan_user_type_key",
        ),
        CheckConstraint(
            "period_type IN ('month', 'week')",
            name="ck_period_plans_period_type",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属用户",
    )
    period_type = Column(String(10), nullable=False, comment="周期类型: month | week")
    period_key = Column(String(16), nullable=False, comment="周期键: YYYY-MM 或 YYYY-Www")
    content = Column(Text, nullable=False, default="", comment="Markdown 正文")
    version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    __mapper_args__ = {"version_id_col": version}
    created_at = Column(DateTime, server_default=func.now(), nullable=False, comment="创建时间")
    updated_at = Column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        comment="更新时间",
    )


class PeriodPlanRevision(Base):
    """周期计划修订历史（与 daily_plan_revisions 对齐）。"""

    __tablename__ = "period_plan_revisions"
    __table_args__ = (
        UniqueConstraint("plan_id", "version", name="uq_period_plan_revision"),
        CheckConstraint(
            "period_type IN ('month', 'week')",
            name="ck_period_plan_revisions_period_type",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    plan_id = Column(
        Integer,
        ForeignKey("period_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_type = Column(String(10), nullable=False)
    period_key = Column(String(16), nullable=False)
    version = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    source = Column(String(32), nullable=False, default="manual", server_default="manual")
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
