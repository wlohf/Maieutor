"""学习目标相关模型"""
from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class Goal(Base):
    """学习目标表"""
    __tablename__ = "goals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True, comment="所属用户")
    material_id = Column(Integer, ForeignKey("materials.id"), comment="关联资料")
    folder_path = Column(String(300), nullable=True, index=True, comment="关联资料文件夹路径")
    title = Column(String(200), nullable=False, comment="目标标题")
    description = Column(Text, comment="目标描述")
    target_level = Column(String(50), comment="目标掌握程度")
    deadline = Column(Date, comment="截止日期")
    status = Column(String(20), default="active", index=True, comment="状态: active, completed, paused")

    # 学习计划字段
    plan_total_days = Column(Integer, comment="计划总天数")
    plan_current_chapter_id = Column(Integer, ForeignKey("chapters.id"), comment="当前进度章节")
    plan_study_days_per_week = Column(Integer, comment="每周学习天数")
    plan_weekdays = Column(String(20), comment="学习日编号 0..6，逗号分隔")
    plan_per_session = Column(Integer, comment="每个学习日的章节数")
    plan_start_date = Column(Date, comment="计划开始日期")
    plan_last_generated_week = Column(Date, comment="最后生成任务的周起始日期")

    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    sync_version = Column(Integer, nullable=False, server_default=text("1"), default=1, comment="离线同步版本")

    __mapper_args__ = {"version_id_col": sync_version}

    # 关联关系
    material = relationship("Material", back_populates="goals")
    tasks = relationship("Task", back_populates="goal", cascade="all, delete-orphan")


class Task(Base):
    """OKR 任务表"""
    __tablename__ = "tasks"
    __table_args__ = (
        Index("uq_tasks_goal_planning_key", "goal_id", "planning_idempotency_key", unique=True),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    goal_id = Column(Integer, ForeignKey("goals.id"), nullable=False, index=True, comment="所属目标")
    parent_task_id = Column(Integer, ForeignKey("tasks.id"), nullable=True, index=True, comment="父任务（用于子任务）")
    chapter_id = Column(Integer, ForeignKey("chapters.id"), comment="关联章节")
    title = Column(String(200), nullable=False, comment="任务标题")
    description = Column(Text, comment="任务描述")
    task_type = Column(String(20), comment="任务类型: learn, review, practice, summarize")
    planned_date = Column(Date, index=True, comment="计划日期")
    roadmap_version_id = Column(Integer, ForeignKey("learning_roadmap_versions.id", ondelete="SET NULL"), nullable=True, index=True)
    roadmap_node_key = Column(String(100), nullable=True, index=True)
    estimated_minutes = Column(Integer, nullable=True, comment="预计剩余工作量的初始总分钟数；不代表已完成")
    estimate_source = Column(String(40), nullable=True, comment="估计来源，如 roadmap_default_v1 / user")
    planner_origin = Column(String(30), nullable=True, index=True, comment="roadmap 表示 Stage B 规划器创建")
    date_locked = Column(Boolean, nullable=False, default=False, server_default="false", comment="用户锁定后规划器不得移动日期")
    planning_idempotency_key = Column(String(120), nullable=True)
    status = Column(String(20), default="pending", index=True, comment="状态: pending, in_progress, completed")
    completed_at = Column(DateTime, comment="完成时间")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    sync_version = Column(Integer, nullable=False, server_default=text("1"), default=1, comment="离线同步版本")

    __mapper_args__ = {"version_id_col": sync_version}

    # 关联关系
    goal = relationship("Goal", back_populates="tasks")
    parent_task = relationship("Task", remote_side=[id], back_populates="subtasks")
    subtasks = relationship("Task", back_populates="parent_task", cascade="all")
    study_sessions = relationship("StudySession", back_populates="task")
    pomodoros = relationship("Pomodoro", back_populates="task")
