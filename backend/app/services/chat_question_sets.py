"""Create and replay practice questions from verified, account-owned material."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.chat import ChatConversation, ChatMessage
from app.models.chat_ui_block import ChatUIBlock
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.question import Question
from app.services.learning_session_context import LearningScopeNotFound, build_learning_session_context
from app.services.outcome_service import policy_for
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import utc_now_db

PromptText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
OptionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


class QuestionPrompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    text: PromptText
    format: Literal["free_text", "single_choice", "boolean"] = "free_text"
    options: list[OptionText] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def _validate_format_options(self) -> QuestionPrompt:
        if self.format == "single_choice" and len(self.options) < 2:
            raise ValueError("single_choice requires at least 2 options")
        if self.format == "boolean" and not self.options:
            self.options = ["正确", "错误"]
        return self


class QuestionSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    material_id: int = Field(gt=0)
    chapter_id: int = Field(gt=0)
    question_id: int = Field(gt=0)
    revision: str = Field(pattern=r"^[0-9a-f]{16}$")


class QuestionSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    block_id: UUID
    kind: Literal["question_set"] = "question_set"
    title: str = Field(min_length=1, max_length=80)
    questions: list[QuestionPrompt] = Field(min_length=1, max_length=5)
    source_refs: list[QuestionSource] = Field(default_factory=list, max_length=5)
    action: Literal["append_to_draft"] = "append_to_draft"

    @model_validator(mode="after")
    def _validate_refs(self) -> QuestionSet:
        if self.source_refs and len(self.source_refs) != len(self.questions):
            raise ValueError("source_refs must be empty or match questions length")
        return self


class CreateQuestionSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    goal_id: int | None = Field(default=None, gt=0)
    task_id: int | None = Field(default=None, gt=0)


async def blocks_for_messages(
    db: AsyncSession, user_id: int, conversation_id: int, message_ids: list[int],
) -> dict[int, list[dict]]:
    blocks: dict[int, list[dict]] = defaultdict(list)
    if not settings.CHAT_QUESTION_SETS_ENABLED or not message_ids:
        return blocks
    rows = await db.scalars(select(ChatUIBlock).where(
        ChatUIBlock.user_id == user_id, ChatUIBlock.conversation_id == conversation_id,
        ChatUIBlock.source_message_id.in_(message_ids),
    ).order_by(ChatUIBlock.block_id))
    for row in rows:
        if row.version != 1 or not isinstance(row.payload, dict):
            continue
        kind = row.payload.get("kind")
        if kind == "mindmap":
            from app.services.chat_mindmaps import MindmapBlock
            try:
                mm = MindmapBlock.model_validate(row.payload)
            except ValidationError:
                continue
            if str(mm.block_id) == row.block_id:
                blocks[row.source_message_id].append(mm.model_dump(mode="json"))
            continue
        try:
            block = QuestionSet.model_validate(row.payload)
        except ValidationError:
            continue
        if str(block.block_id) == row.block_id:
            blocks[row.source_message_id].append(block.model_dump(mode="json"))
    return blocks


async def create_question_set(db: AsyncSession, user_id: int, conversation_id: int, request: CreateQuestionSet) -> int:
    await lock_user_mutation(db, user_id)
    conversation = await db.scalar(select(ChatConversation).where(
        ChatConversation.user_id == user_id, ChatConversation.id == conversation_id,
    ).with_for_update())
    if conversation is None:
        raise HTTPException(404, "对话不存在")
    if conversation.is_archived:
        raise HTTPException(409, "请先恢复该对话")

    existing = await db.get(ChatUIBlock, (conversation_id, str(request.request_id)))
    if existing is not None:
        return existing.source_message_id

    try:
        context = await build_learning_session_context(
            db, user_id, goal_id=request.goal_id, task_id=request.task_id, include_preferences=False,
        )
    except LearningScopeNotFound as exc:
        raise HTTPException(404, "学习目标或任务不存在") from exc
    goal_summary = context["goal_summary"]
    if not goal_summary or goal_summary["status"] != "active":
        raise HTTPException(409, "请在学习路线图里选择一个进行中的目标")
    goal = await db.get(Goal, goal_summary["id"])
    active_task = context["active_task"]
    task = await db.get(Task, active_task["id"]) if active_task else None
    policy = await policy_for(db, user_id, goal.id)
    material_id = (policy.source_material_id if policy else None) or goal.material_id
    query = (
        select(Question.id, Question.content, Question.chapter_id, Material.id.label("material_id"))
        .join(Chapter, Chapter.id == Question.chapter_id)
        .join(Material, Material.id == Chapter.material_id)
        .where(Question.user_id == user_id, Material.user_id == user_id,
               Question.question_type.in_(("short_answer", "essay")),
               func.length(func.trim(Question.content)).between(1, 1200))
    )
    if task is not None and task.chapter_id is not None:
        query = query.where(Question.chapter_id == task.chapter_id)
        if material_id is not None:
            query = query.where(Material.id == material_id)
    elif material_id is not None:
        query = query.where(Material.id == material_id)
    else:
        raise HTTPException(409, "请先给目标关联带有练习题的学习资料")

    candidates = (await db.execute(query.order_by(Question.id).limit(16))).all()
    rows = [row for row in candidates if row.content.strip()][:4]
    if not rows:
        raise HTTPException(409, "关联资料里还没有可用的简答题")
    block = QuestionSet(
        block_id=request.request_id,
        title="独立练习",
        questions=[QuestionPrompt(id=row.id, text=row.content) for row in rows],
        source_refs=[
            QuestionSource(material_id=row.material_id, chapter_id=row.chapter_id, question_id=row.id,
                           revision=sha256(row.content.encode()).hexdigest()[:16])
            for row in rows
        ],
    )
    fallback = f"**{block.title}**\n\n" + "\n\n".join(
        f"{index}. {prompt.text}" for index, prompt in enumerate(block.questions, 1)
    )
    message = ChatMessage(conversation_id=conversation_id, role="assistant", content=fallback)
    db.add(message)
    await db.flush()
    db.add(ChatUIBlock(
        conversation_id=conversation_id, block_id=str(block.block_id), user_id=user_id,
        source_message_id=message.id, version=1, payload=block.model_dump(mode="json"),
    ))
    conversation.updated_at = utc_now_db()
    await db.flush()
    return message.id


async def create_coach_question_set(
    user_id: int,
    conversation_id: int | None,
    turn_id: str,
    values: dict,
    *,
    sessionmaker=None,
) -> dict:
    """Attach an AI-authored interactive question form card to the active assistant reply."""
    if not settings.CHAT_QUESTION_SETS_ENABLED:
        return {"status": "disabled"}
    if not conversation_id or not turn_id or user_id <= 0:
        raise ValueError("owned_chat_turn_required")
    raw_questions = values.get("questions") if isinstance(values, dict) else None
    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValueError("questions_required")

    prompts: list[QuestionPrompt] = []
    for idx, item in enumerate(raw_questions[:5], start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        fmt = str(item.get("format") or "free_text").strip().lower()
        if fmt not in ("free_text", "single_choice", "boolean"):
            fmt = "free_text"
        raw_options = item.get("options") if isinstance(item.get("options"), list) else []
        options = [str(opt).strip()[:240] for opt in raw_options if str(opt).strip()][:6]
        if fmt == "single_choice":
            if len(options) < 2:
                fmt = "free_text"
                options = []
        elif fmt == "boolean":
            options = options[:2] if len(options) >= 2 else ["正确", "错误"]
        else:
            options = []
        prompts.append(QuestionPrompt(id=idx, text=text[:1200], format=fmt, options=options))

    if not prompts:
        raise ValueError("questions_required")

    title = str(values.get("title") or "随堂练习").strip()[:80] or "随堂练习"
    block_id = uuid4()
    block = QuestionSet(block_id=block_id, title=title, questions=prompts, source_refs=[])

    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker

    async with sessionmaker() as db:
        await lock_user_mutation(db, user_id)
        conv = await db.scalar(select(ChatConversation).where(
            ChatConversation.id == conversation_id, ChatConversation.user_id == user_id,
        ))
        if conv is None or conv.is_archived:
            raise ValueError("conversation_not_available")
        assistant = await db.scalar(select(ChatMessage).where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.turn_id == turn_id,
            ChatMessage.role == "assistant",
        ).order_by(ChatMessage.id.desc()))
        if assistant is None:
            raise ValueError("assistant_message_not_found")
        db.add(ChatUIBlock(
            conversation_id=conversation_id,
            block_id=str(block_id),
            user_id=user_id,
            source_message_id=assistant.id,
            version=1,
            payload=block.model_dump(mode="json"),
        ))
        conv.updated_at = utc_now_db()
        await db.commit()

    return {
        "status": "presented",
        "block_id": str(block_id),
        "title": block.title,
        "question_count": len(block.questions),
    }

