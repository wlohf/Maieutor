"""AI 对话相关模型：项目、对话、消息"""
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class ChatProject(Base):
    """对话项目表"""
    __tablename__ = "chat_projects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True, comment="所属用户")
    name = Column(String(200), nullable=False, comment="项目名称")
    description = Column(Text, comment="项目描述")
    default_instructions = Column(Text, comment="默认系统指令")
    color = Column(String(20), default="#1890ff", comment="项目颜色")
    is_archived = Column(Boolean, default=False, comment="是否归档")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="��新时间")

    conversations = relationship("ChatConversation", back_populates="project")
    materials = relationship("ChatProjectMaterial", back_populates="project", cascade="all, delete-orphan")
    folders = relationship("ChatProjectFolder", back_populates="project", cascade="all, delete-orphan")


class ChatProjectMaterial(Base):
    """项目-资料关联表"""
    __tablename__ = "chat_project_materials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("chat_projects.id", ondelete="CASCADE"), nullable=False)
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, server_default=func.now())

    project = relationship("ChatProject", back_populates="materials")


class ChatProjectFolder(Base):
    """项目-文件夹动态绑定表（文件夹内已有及后续新增资料自动归入该项目）"""
    __tablename__ = "chat_project_folders"
    __table_args__ = (
        UniqueConstraint("project_id", "folder_path", name="uq_chat_project_folders_project_path"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("chat_projects.id", ondelete="CASCADE"), nullable=False, index=True)
    folder_path = Column(String(400), nullable=False, comment="规范化的虚拟文件夹路径，例如 深入理解agent 或 课程/AI")
    include_subfolders = Column(Boolean, nullable=False, default=True, server_default="1", comment="是否包含子文件夹内资料")
    created_at = Column(DateTime, server_default=func.now())

    project = relationship("ChatProject", back_populates="folders")


class ChatConversation(Base):
    """对话表"""
    __tablename__ = "chat_conversations"
    __table_args__ = (Index("uq_chat_conversation_owner_identity", "user_id", "id", unique=True),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True, comment="所属用户")
    project_id = Column(Integer, ForeignKey("chat_projects.id", ondelete="SET NULL"), nullable=True, index=True, comment="所属项目")
    material_id = Column(Integer, ForeignKey("materials.id", ondelete="SET NULL"), nullable=True, index=True, comment="关联学习资料")
    chapter_id = Column(Integer, ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True, index=True, comment="关联章节")
    study_mode = Column(String(20), nullable=True, comment="学习入口模式: guided | diagnostic | free")
    title = Column(String(200), default="", comment="对话标题")
    summary = Column(Text, comment="对话摘要")
    is_pinned = Column(Boolean, default=False, comment="是否置顶")
    is_archived = Column(Boolean, nullable=False, default=False, server_default="false", comment="是否归档")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), comment="更新时间")

    project = relationship("ChatProject", back_populates="conversations")
    messages = relationship("ChatMessage", back_populates="conversation", cascade="all, delete-orphan", order_by="ChatMessage.id")


class ChatMessage(Base):
    """对话消息表"""
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("uq_chat_message_turn_role", "conversation_id", "turn_id", "role", unique=True),
        Index("uq_chat_message_conversation_identity", "conversation_id", "id", unique=True),
    )

    turn_id = Column(String(36), nullable=True)
    status = Column(String(20), nullable=False, default="completed", server_default="completed")

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(20), nullable=False, comment="角色: user/assistant")
    content = Column(Text, nullable=False, comment="消息内容")
    image_data = Column(Text, comment="图片数据 JSON")
    created_at = Column(DateTime, server_default=func.now(), comment="创建时间")

    conversation = relationship("ChatConversation", back_populates="messages")


class ChatToolCall(Base):
    """Durable per-owner receipts for one model-invoked tool step."""
    __tablename__ = "chat_tool_calls"
    __table_args__ = (
        UniqueConstraint("user_id", "conversation_id", "turn_id", "call_id",
                         name="uq_chat_tool_call_turn"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id = Column(Integer, ForeignKey("chat_conversations.id", ondelete="CASCADE"),
                             nullable=False, index=True)
    message_id = Column(Integer, ForeignKey("chat_messages.id", ondelete="SET NULL"), nullable=True, index=True)
    turn_id = Column(String(64), nullable=False)
    call_id = Column(String(128), nullable=False)
    round = Column(Integer, nullable=False)
    call_index = Column(Integer, nullable=False)
    tool_name = Column(String(80), nullable=False)
    args = Column(Text, nullable=False, default="{}")
    status = Column(String(20), nullable=False)
    result_text = Column(Text, nullable=False, default="")
    result_digest = Column(String(300), nullable=False, default="")
    sources = Column(Text, nullable=False, default="[]")
    draft_id = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, server_default=func.now())


class ChatExecutionResume(Base):
    """Durable one-to-one claim: an interrupted turn can be continued once.

    A restart is a NEW model request with safe read-only tools, not an exact
    provider-stream rewind or an automatic replay of writes.
    """
    __tablename__ = "chat_execution_resumes"
    source_turn_id = Column(String(36), ForeignKey("chat_turns.id", ondelete="CASCADE"), primary_key=True)
    resumed_turn_id = Column(String(36), unique=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id = Column(Integer, ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class ChatActionDraft(Base):
    """A proposal saved by a model tool; never execute without user confirmation."""
    __tablename__ = 'chat_action_drafts'
    __table_args__ = (
        UniqueConstraint('user_id', 'conversation_id', 'turn_id', 'tool_call_id',
                         name='uq_chat_action_draft_call'),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    conversation_id = Column(Integer, ForeignKey('chat_conversations.id', ondelete='CASCADE'),
                             nullable=False, index=True)
    message_id = Column(Integer, ForeignKey('chat_messages.id', ondelete='SET NULL'), nullable=True, index=True)
    turn_id = Column(String(64), nullable=False)
    tool_call_id = Column(String(128), nullable=False)
    intent = Column(String(40), nullable=False)
    payload = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default='pending')
    result_ref = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    decided_at = Column(DateTime, nullable=True)


class ChatTurn(Base):
    """Durable stream identity; progress is committed before its SSE payload."""
    __tablename__ = "chat_turns"
    id = Column(String(36), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    conversation_id = Column(Integer, ForeignKey("chat_conversations.id", ondelete="CASCADE"))
    study_session_id = Column(Integer, ForeignKey("study_sessions.id", ondelete="CASCADE"))
    request_hash = Column(String(64), nullable=False)
    context_diagnostics = Column(Text, nullable=False, default="{}", server_default="{}")
    status = Column(String(20), nullable=False)
    stop_reason = Column(String(24), nullable=True)
    timeline = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False)
