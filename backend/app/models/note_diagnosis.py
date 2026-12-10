"""夜间个人笔记复盘诊断与次日苏格拉底反例微探针模型。"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class NoteDiagnosisRecord(Base):
    """每条个人笔记按内容哈希幂等记录一次与权威资料的对照诊断结果。"""

    __tablename__ = "note_diagnosis_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "note_id",
            "note_content_hash",
            name="uq_note_diagnosis_user_note_hash",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    note_id = Column(Integer, ForeignKey("notes.id", ondelete="CASCADE"), nullable=False, index=True)
    note_title = Column(String(200), nullable=False, default="")
    note_content_hash = Column(String(64), nullable=False, comment="笔记标题+正文的 SHA-256 幂等哈希")
    status = Column(
        String(24),
        nullable=False,
        default="no_issue",
        index=True,
        comment="no_issue | probe_ready | surfaced | resolved | dismissed",
    )
    issue_type = Column(
        String(32),
        nullable=True,
        comment="deviation(机制偏差) | missing_boundary(边界遗漏) | confusion(概念混淆) | none",
    )
    note_excerpt = Column(Text, nullable=True, comment="笔记中触发探讨的原句摘录")
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="SET NULL"), nullable=True)
    material_title = Column(String(255), nullable=True, comment="对照的权威学习资料标题")
    material_evidence = Column(Text, nullable=True, comment="权威资料中用于对照的原文依据")
    socratic_probe = Column(Text, nullable=True, comment="温和反例/情景式苏格拉底引导提问（绝不生硬纠错）")
    internal_gap_summary = Column(Text, nullable=True, comment="仅供教练后台理解的缺口摘要")
    created_at = Column(DateTime, server_default=func.now(), nullable=False, index=True)
    surfaced_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
