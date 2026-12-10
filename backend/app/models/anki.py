"""Anki 风格记忆卡模型"""
from sqlalchemy import Column, Float, Integer, JSON, String, Text, DateTime, ForeignKey, text
from sqlalchemy.sql import func

from app.database import Base


class AnkiCard(Base):
    """记忆卡片"""
    __tablename__ = "anki_cards"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True, comment="所属用户")
    front = Column(Text, nullable=False, comment="问题面")
    back = Column(Text, nullable=False, comment="答案面")
    source = Column(String(20), default="manual", index=True, comment="来源: manual | ai")
    category = Column(String(80), nullable=True, index=True, comment="知识分类/主题（默认由 AI 静默归类，用户可覆盖）")
    tags = Column(String(255), nullable=True, comment="逗号分隔标签")
    tags_source = Column(String(16), nullable=False, server_default="auto", default="auto", index=True, comment="标签归类来源: auto | manual")
    ai_classified_at = Column(DateTime, nullable=True, comment="最近一次 AI 自动归类时间")
    note = Column(Text, nullable=True, comment="备注")

    # 阶段三：章节与原文溯源、分层提炼与误判撤回字段
    chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True, index=True, comment="关联章节")
    concept_id = Column(Integer, ForeignKey("concepts.id", ondelete="SET NULL"), nullable=True, index=True, comment="关联概念")
    source_conversation_id = Column(
        Integer, ForeignKey("chat_conversations.id", ondelete="SET NULL"), nullable=True, index=True, comment="来源对话"
    )
    evidence_message_ids = Column(JSON, nullable=True, comment="溯源原始消息ID列表")
    distill_tier = Column(String(20), nullable=True, comment="提炼层级: explicit_self_report | verified_gap")
    retracted_at = Column(DateTime, nullable=True, comment="误判撤回时间（非空则移出复习队列且不再重复沉淀）")

    # 调度字段（legacy SM-2 字段保留一个版本周期，见决策 D1）
    due_at = Column(DateTime, index=True, nullable=False, server_default=func.now(), comment="下次到期时间")
    interval_days = Column(Integer, nullable=False, default=1, comment="间隔天数")
    ease_factor = Column(Integer, nullable=False, default=250, comment="简易系数 *100（legacy）")
    repetitions = Column(Integer, nullable=False, default=0, comment="连续成功次数")
    last_quality = Column(Integer, nullable=True, comment="最近评分 0-5")

    # FSRS 调度字段
    stability = Column(Float, nullable=True, comment="FSRS 记忆稳定性（天）")
    difficulty = Column(Float, nullable=True, comment="FSRS 难度 1-10")
    fsrs_state = Column(Integer, nullable=True, comment="FSRS 状态 1=Learning 2=Review 3=Relearning")
    fsrs_step = Column(Integer, nullable=True, comment="FSRS 学习步骤")
    last_review_at = Column(DateTime, nullable=True, comment="最近一次复习时间")

    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")
    sync_version = Column(Integer, nullable=False, server_default=text("1"), default=1, comment="离线同步版本")

    __mapper_args__ = {"version_id_col": sync_version}
