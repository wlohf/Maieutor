"""学习资料相关模型"""
import hashlib

from sqlalchemy import Boolean, Column, Integer, JSON, String, Text, DateTime, ForeignKey, Float, UniqueConstraint, event, SmallInteger, Index, CheckConstraint
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func, false
from app.database import Base


def material_content_digest(content: str | None) -> str | None:
    """Digest of canonical material text, shared with its retrieval projections."""
    if content is None:
        return None
    return hashlib.sha256(content.strip().encode("utf-8")).hexdigest()


class Material(Base):
    """学习资料表"""
    __tablename__ = "materials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True, comment="所属用户")
    title = Column(String(200), nullable=False, comment="资料标题")
    file_path = Column(String(500), comment="文件路径")
    file_type = Column(String(20), comment="文件类型: pdf, docx, md, txt")
    file_hash = Column(String(64), index=True, comment="文件内容哈希 (sha256)")
    content_hash = Column(String(64), index=True, comment="解析文本哈希 (sha256)")
    content = Column(Text, comment="解析后的文本内容")
    content_status = Column(String(20), default="pending", comment="内容状态: pending, partial, extracted, failed")
    outline_status = Column(String(20), nullable=False, default="pending", server_default="pending", comment="目录拆章状态: pending, ready, scanned, failed")
    doc_role = Column(String(24), nullable=False, default="textbook", server_default="textbook", index=True, comment="资料角色: textbook, notes, exam, reference")
    doc_role_source = Column(String(16), nullable=False, default="auto", server_default="auto", comment="角色来源: auto, manual")
    page_count = Column(Integer, nullable=True, comment="PDF 总页数")
    pdf_text_layer = Column(Boolean, nullable=True, comment="Native text-layer probe; NULL means unverified")
    book_mindmap_source = Column(Text, nullable=True, comment="全书静态大纲思维导图源码")
    dynamic_roadmap_json = Column(Text, nullable=True, comment="AI 动态推荐学习路线 JSON")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    # 关联关系
    chapters = relationship("Chapter", back_populates="material", cascade="all, delete-orphan")
    goals = relationship("Goal", back_populates="material", cascade="all, delete-orphan")
    notes = relationship("Note", back_populates="material")


@event.listens_for(Material.content, "set")
def _keep_content_hash_current(target, value, _oldvalue, _initiator):
    # Retrieval trusts this digest to skip loading bodies, so every ORM write of
    # ``content`` must refresh it. Code must not update ``content`` via Core SQL.
    target.content_hash = material_content_digest(value)


class Chapter(Base):
    """章节/知识点表"""
    __tablename__ = "chapters"

    id = Column(Integer, primary_key=True, autoincrement=True)
    material_id = Column(Integer, ForeignKey("materials.id"), nullable=False, index=True, comment="所属资料")
    parent_id = Column(Integer, ForeignKey("chapters.id"), comment="父章节ID（支持层级结构）")
    title = Column(String(200), nullable=False, comment="章节标题")
    content = Column(Text, comment="章节内容")
    source_start = Column(Integer, nullable=True, comment="章节起点：资料正文字符偏移")
    source_end = Column(Integer, nullable=True, comment="章节终点：资料正文字符偏移")
    page_start = Column(Integer, nullable=True, comment="PDF 起始页（1-based）")
    page_end = Column(Integer, nullable=True, comment="PDF 结束页（1-based）")
    content_status = Column(String(20), nullable=False, default="ready", server_default="ready", comment="章节正文提取状态: pending, ready, scanned, failed")
    prepared_content_hash = Column(String(64), nullable=True)
    mindmap_source = Column(Text, nullable=True, comment="本章定稿细粒度思维导图源码")
    mindmap_updated_at = Column(DateTime, nullable=True, comment="本章导图最后更新时间")
    order_index = Column(Integer, comment="章节顺序")
    mastery_level = Column(Float, default=0.0, comment="掌握程度 0-100")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    # 关联关系
    material = relationship("Material", back_populates="chapters")
    parent = relationship("Chapter", remote_side=[id], back_populates="children")
    children = relationship("Chapter", back_populates="parent", cascade="all, delete-orphan")
    questions = relationship("Question", back_populates="chapter")
    study_sessions = relationship("StudySession", back_populates="chapter")
    pomodoros = relationship("Pomodoro", back_populates="chapter")
    notes = relationship("Note", back_populates="chapter")


class ChapterPrepJob(Base):
    """Restart-safe local PDF preparation; no model calls in this queue."""
    __tablename__ = "chapter_prep_jobs"
    __table_args__ = (
        UniqueConstraint("material_id", "chapter_id", "stage", name="uq_chapter_prep_job_stage"),
        CheckConstraint("status IN ('queued', 'running', 'ready', 'failed', 'cancelled')", name="ck_chapter_prep_job_status"),
        CheckConstraint("attempts >= 0", name="ck_chapter_prep_job_attempts"),
        Index("ix_chapter_prep_claim", "status", "priority", "sequence_hint", "available_at"),
        Index("ix_chapter_prep_lease", "status", "lease_expires_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="CASCADE"), nullable=False, index=True)
    chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False, index=True)
    stage = Column(String(24), nullable=False, default="prepare", server_default="prepare")
    priority = Column(SmallInteger, nullable=False, default=50, server_default="50")
    sequence_hint = Column(Integer, nullable=False, default=0, server_default="0")
    status = Column(String(16), nullable=False, default="queued", server_default="queued")
    lease_owner = Column(String(120), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(Text, nullable=True)
    available_at = Column(DateTime, nullable=False, server_default=func.now())
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class ChapterLearningState(Base):
    """章节级学习状态与交接卡（跨多对话窗口学同一章时共享）"""
    __tablename__ = "chapter_learning_states"
    __table_args__ = (
        UniqueConstraint("user_id", "chapter_id", name="uq_chapter_learning_states_user_chapter"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True, comment="所属用户")
    chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False, index=True, comment="所属章节")
    mastered_points = Column(JSON, nullable=True, comment="已掌握要点列表")
    current_stop_point = Column(Text, nullable=True, comment="当前停点（下一次从哪里接续）")
    unresolved_confusions = Column(
        JSON, nullable=True, comment="未解疑惑列表: [{topic, conversation_id, message_ids}]"
    )
    pending_checks = Column(JSON, nullable=True, comment="待验证/待复测知识点列表")
    preferred_example_style = Column(Text, nullable=True, comment="用户偏好的例子风格与解释方式")
    last_conversation_id = Column(
        Integer, ForeignKey("chat_conversations.id", ondelete="SET NULL"), nullable=True, index=True, comment="最近一次学习该章的对话ID"
    )
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")


class MaterialOcrPage(Base):
    """Per-page permanent OCR cache for scanned PDFs."""
    __tablename__ = "material_ocr_pages"
    __table_args__ = (
        UniqueConstraint("material_id", "page_number", name="uq_material_ocr_pages_mat_page"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="CASCADE"), nullable=False, index=True)
    page_number = Column(Integer, nullable=False, comment="1-based PDF page number")
    content = Column(Text, nullable=False, default="", comment="OCR recognized Markdown+LaTeX text")
    engine = Column(String(40), nullable=False, default="vlm", server_default="vlm")
    model_name = Column(String(120), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class MaterialOcrJob(Base):
    """Resumable, cancellable OCR task state for scanned PDFs."""
    __tablename__ = "material_ocr_jobs"

    id = Column(String(40), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="CASCADE"), nullable=False, index=True)
    chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True, index=True)
    scope = Column(String(24), nullable=False, default="full", comment="full | chapter | toc | pages")
    start_page = Column(Integer, nullable=False, default=1)
    end_page = Column(Integer, nullable=False, default=1)
    total_pages = Column(Integer, nullable=False, default=0)
    completed_pages = Column(Integer, nullable=False, default=0)
    cached_pages = Column(Integer, nullable=False, default=0)
    failed_pages = Column(Integer, nullable=False, default=0)
    status = Column(String(24), nullable=False, default="running", index=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class FolderMindmap(Base):
    """Folder-level multi-document mindmap & scope preferences."""
    __tablename__ = "folder_mindmaps"
    __table_args__ = (
        UniqueConstraint("user_id", "folder_path", name="uq_folder_mindmaps_user_path"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    folder_path = Column(String(300), nullable=False, index=True)
    included_material_ids = Column(JSON, nullable=True, comment="Explicitly included material IDs (e.g. exam overrides)")
    excluded_material_ids = Column(JSON, nullable=True, comment="Explicitly excluded material IDs")
    mindmap_source = Column(Text, nullable=True, comment="Saved/merged/AI-reorganized Mermaid mindmap")
    is_custom_edited = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class MaterialSortPreference(Base):
    """Per-user global and per-folder material sorting preferences."""
    __tablename__ = "material_sort_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", "folder_path", name="uq_material_sort_prefs_user_folder"),
        Index("ix_material_sort_prefs_user", "user_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    folder_path = Column(String(300), nullable=False, default="", server_default="")
    sort_mode = Column(String(32), nullable=False, default="name_asc", server_default="name_asc")
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


# 为了避免循环导入，这里先导入其他模型
from app.models.goal import Goal
from app.models.session import StudySession
from app.models.question import Question
from app.models.pomodoro import Pomodoro
from app.models.note import Note
