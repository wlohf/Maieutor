"""Create and replay practice questions from verified, account-owned material."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import inspect
import logging
from typing import Annotated, Any, Awaitable, Callable, Literal, Sequence
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.chat_ui_block import ChatUIBlock
from app.models.goal import Goal, Task
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.coach_answer_feedback import (
    COACH_L1_EVIDENCE_TIER,
    build_open_scope_key,
)
from app.services.learning_event_service import (
    record_learning_event,
    record_review_completed_event,
    record_review_scheduled_event,
)
from app.services.learning_session_context import LearningScopeNotFound, build_learning_session_context
from app.services.outcome_attempt_service import submit_attempt, submit_first_party_retest
from app.services.outcome_question_service import outcome_questions
from app.services.outcome_service import policy_for, retest_readiness
from app.services.review_equivalence import claim_review_opportunity_once, update_review_opportunity_receipt
from app.services.review_lineage_service import apply_recall_rating
from app.services.review_schedule_identity import ensure_review_schedule
from app.services.review_scheduler import apply_review
from app.utils.mutation_lock import lock_user_mutation
from app.utils.sync import _canonical_json
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

_QSET_SUBMITTED_EVENT = "classroom.question_set.submitted"
_QSET_SOURCE = "chat_question_sets"
_L1_FEEDBACK_SOURCE = "coach_practice_feedback"

QuestionBindingKind = Literal["free_ai", "summary_cited", "anki_card", "wrong_question", "formal_outcome"]
QuestionHintExposure = Literal["none", "light", "heavy", "solution_revealed", "unknown"]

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


class QuestionItemBinding(BaseModel):
    """Server-authoritative item binding stored in ChatUIBlock.payload (never client-supplied)."""
    model_config = ConfigDict(extra="forbid")
    kind: QuestionBindingKind = "free_ai"
    card_id: int | None = Field(default=None, gt=0)
    wrong_question_id: int | None = Field(default=None, gt=0)
    review_schedule_id: int | None = Field(default=None, gt=0)
    goal_id: int | None = Field(default=None, gt=0)
    task_id: int | None = Field(default=None, gt=0)
    retest_id: int | None = Field(default=None, gt=0)
    question_id: int | None = Field(default=None, gt=0)
    material_id: int | None = Field(default=None, gt=0)
    chapter_id: int | None = Field(default=None, gt=0)
    concept_id: int | None = Field(default=None, gt=0)
    question_revision: str | None = Field(default=None, max_length=64)
    due_marker: str | None = Field(default=None, max_length=80)
    requires_self_rating: bool = False
    answer_revealed: bool = False
    hint_exposure: QuestionHintExposure = "unknown"


class QuestionPromptV2(QuestionPrompt):
    model_config = ConfigDict(extra="forbid")
    binding: QuestionItemBinding | None = None
    binding_kind: QuestionBindingKind | None = None
    requires_self_rating: bool = False

    @model_validator(mode="after")
    def _sync_binding_flags(self) -> QuestionPromptV2:
        if self.binding is not None:
            self.binding_kind = self.binding.kind
            if self.binding.kind in ("anki_card", "wrong_question"):
                self.requires_self_rating = True
                self.binding.requires_self_rating = True
            else:
                self.requires_self_rating = bool(self.requires_self_rating or self.binding.requires_self_rating)
        return self


class QuestionSetV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[2] = 2
    block_id: UUID
    kind: Literal["question_set"] = "question_set"
    title: str = Field(min_length=1, max_length=80)
    questions: list[QuestionPromptV2] = Field(min_length=1, max_length=5)
    source_refs: list[QuestionSource] = Field(default_factory=list, max_length=5)
    action: Literal["submit_inline", "append_to_draft"] = "submit_inline"

    @model_validator(mode="after")
    def _validate_v2(self) -> QuestionSetV2:
        if len({q.id for q in self.questions}) != len(self.questions):
            raise ValueError("question ids must be unique")
        if self.source_refs and len(self.source_refs) != len(self.questions):
            raise ValueError("source_refs must be empty or match questions length")
        return self

    def public_dump(self) -> dict[str, Any]:
        """Strip server-only bindings before sending UI payload to clients."""
        data = self.model_dump(mode="json")
        for q in data.get("questions", []):
            q.pop("binding", None)
        return data


class QuestionSetItemSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: int = Field(gt=0)
    attempt_id: str = Field(min_length=1, max_length=128)
    answer_text: str = Field(min_length=1, max_length=2000)
    self_rating: int | None = Field(default=None, ge=0, le=5)
    used_hint: bool | None = None
    hint_exposure: QuestionHintExposure | None = None
    answer_revealed_before_attempt: bool | None = None
    recall_difficulty: Literal["easy", "hard", "forgot"] | None = None


class SubmitQuestionSetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: int = Field(gt=0)
    message_id: int = Field(gt=0)
    block_id: UUID
    version: int = Field(ge=1, le=2)
    items: list[QuestionSetItemSubmission] = Field(min_length=1, max_length=5)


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
        if row.version not in (1, 2) or not isinstance(row.payload, dict):
            continue
        kind = row.payload.get("kind")
        if row.version == 1 and kind == "mindmap":
            from app.services.chat_mindmaps import MindmapBlock
            try:
                mm = MindmapBlock.model_validate(row.payload)
            except ValidationError:
                continue
            if str(mm.block_id) == row.block_id:
                blocks[row.source_message_id].append(mm.model_dump(mode="json"))
            continue
        if row.version == 2:
            try:
                block_v2 = QuestionSetV2.model_validate(row.payload)
            except ValidationError:
                continue
            if str(block_v2.block_id) == row.block_id:
                blocks[row.source_message_id].append(block_v2.public_dump())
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


async def _verify_and_snapshot_binding(
    db: AsyncSession,
    user_id: int,
    binding: QuestionItemBinding,
) -> QuestionItemBinding:
    """Validate ownership and capture immutable server snapshots for v2 item bindings."""
    uid = int(user_id)
    data = binding.model_dump()

    if binding.kind in ("free_ai", "summary_cited"):
        return QuestionItemBinding.model_validate(data)

    if binding.kind == "anki_card":
        if binding.card_id is None:
            raise HTTPException(422, "anki_card binding requires card_id")
        card = await db.scalar(
            select(AnkiCard).where(
                AnkiCard.id == int(binding.card_id),
                AnkiCard.user_id == uid,
                AnkiCard.retracted_at.is_(None),
            )
        )
        if card is None:
            raise HTTPException(404, "绑定的记忆卡不存在")
        if not data.get("due_marker") and card.due_at is not None:
            data["due_marker"] = to_utc_iso(card.due_at)
        if data.get("chapter_id") is None and card.chapter_id is not None:
            data["chapter_id"] = int(card.chapter_id)
        if data.get("concept_id") is None and card.concept_id is not None:
            data["concept_id"] = int(card.concept_id)
        data["requires_self_rating"] = True
        return QuestionItemBinding.model_validate(data)

    if binding.kind == "wrong_question":
        if binding.wrong_question_id is None:
            raise HTTPException(422, "wrong_question binding requires wrong_question_id")
        wrong = await db.scalar(
            select(WrongQuestion).where(
                WrongQuestion.id == int(binding.wrong_question_id),
                WrongQuestion.user_id == uid,
                WrongQuestion.retracted_at.is_(None),
            )
        )
        if wrong is None:
            raise HTTPException(404, "绑定的错题不存在")
        review = await db.scalar(
            select(ReviewSchedule).where(
                ReviewSchedule.user_id == uid,
                ReviewSchedule.item_type == "question",
                ReviewSchedule.item_id == int(wrong.id),
            )
        )
        if review is not None:
            data["review_schedule_id"] = int(review.id)
            if not data.get("due_marker") and review.scheduled_date is not None:
                data["due_marker"] = to_utc_iso(review.scheduled_date)
        data["question_id"] = int(wrong.question_id)
        if data.get("concept_id") is None and wrong.concept_id is not None:
            data["concept_id"] = int(wrong.concept_id)
        data["requires_self_rating"] = True
        return QuestionItemBinding.model_validate(data)

    # formal_outcome: verify goal, task, optional retest, and live outcome question revision.
    if binding.goal_id is None or binding.task_id is None or binding.question_id is None:
        raise HTTPException(422, "formal_outcome binding requires goal_id, task_id, and question_id")
    goal = await db.scalar(select(Goal).where(Goal.id == int(binding.goal_id), Goal.user_id == uid))
    if goal is None:
        raise HTTPException(404, "绑定的学习目标不存在")
    task = await db.scalar(select(Task).where(Task.id == int(binding.task_id), Task.goal_id == goal.id))
    if task is None:
        raise HTTPException(404, "绑定的学习任务不存在")
    if binding.retest_id is not None:
        retest = await db.scalar(
            select(OutcomeRetest).where(
                OutcomeRetest.id == int(binding.retest_id),
                OutcomeRetest.user_id == uid,
                OutcomeRetest.goal_id == goal.id,
                OutcomeRetest.task_id == task.id,
            )
        )
        if retest is None:
            raise HTTPException(404, "绑定的复测不存在")
    policy = await policy_for(db, uid, goal.id)
    sources = await outcome_questions(
        db, uid, task, goal, policy, question_id=int(binding.question_id),
    )
    if not sources:
        raise HTTPException(404, "绑定的正式题源不存在")
    source = sources[0]
    if not data.get("question_revision"):
        data["question_revision"] = source.revision
    data["material_id"] = int(source.material_id)
    data["chapter_id"] = int(source.question.chapter_id)
    if data.get("hint_exposure") == "unknown" and not data.get("answer_revealed"):
        # Unassisted formal card defaults to "none" until server records hint/reveal.
        data["hint_exposure"] = "none"
    return QuestionItemBinding.model_validate(data)


async def create_submittable_question_set(
    db: AsyncSession,
    user_id: int,
    conversation_id: int,
    *,
    title: str,
    questions: Sequence[QuestionPromptV2 | dict[str, Any]],
    source_refs: Sequence[QuestionSource | dict[str, Any]] = (),
    source_message_id: int | None = None,
    block_id: UUID | None = None,
    action: Literal["submit_inline", "append_to_draft"] = "submit_inline",
) -> dict[str, Any]:
    """Create a server-authoritative v2 question set block supporting one-click inline submit."""
    uid = int(user_id)
    await lock_user_mutation(db, uid)
    conversation = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.user_id == uid,
            ChatConversation.id == int(conversation_id),
        )
    )
    if conversation is None:
        raise HTTPException(404, "对话不存在")
    if conversation.is_archived:
        raise HTTPException(409, "请先恢复该对话")

    verified_prompts: list[QuestionPromptV2] = []
    for raw_q in questions:
        prompt = raw_q if isinstance(raw_q, QuestionPromptV2) else QuestionPromptV2.model_validate(raw_q)
        if prompt.binding is not None:
            snap = await _verify_and_snapshot_binding(db, uid, prompt.binding)
            prompt = prompt.model_copy(update={"binding": snap})._sync_binding_flags()
        verified_prompts.append(prompt)

    parsed_refs = [
        ref if isinstance(ref, QuestionSource) else QuestionSource.model_validate(ref)
        for ref in source_refs
    ]
    bid = block_id or uuid4()
    block = QuestionSetV2(
        version=2,
        block_id=bid,
        title=title.strip()[:80] or "随堂练习",
        questions=verified_prompts,
        source_refs=parsed_refs,
        action=action,
    )

    if source_message_id is not None:
        message = await db.scalar(
            select(ChatMessage).where(
                ChatMessage.id == int(source_message_id),
                ChatMessage.conversation_id == int(conversation_id),
                ChatMessage.role == "assistant",
            )
        )
        if message is None:
            raise HTTPException(404, "来源消息不存在")
    else:
        fallback = f"**{block.title}**\n\n" + "\n\n".join(
            f"{idx}. {q.text}" for idx, q in enumerate(block.questions, 1)
        )
        message = ChatMessage(conversation_id=int(conversation_id), role="assistant", content=fallback)
        db.add(message)
        await db.flush()

    db.add(
        ChatUIBlock(
            conversation_id=int(conversation_id),
            block_id=str(block.block_id),
            user_id=uid,
            source_message_id=int(message.id),
            version=2,
            payload=block.model_dump(mode="json"),
        )
    )
    conversation.updated_at = utc_now_db()
    await db.flush()

    return {
        "block_id": str(block.block_id),
        "message_id": int(message.id),
        "conversation_id": int(conversation_id),
        "version": 2,
        "block": block.public_dump(),
    }


def _attempt_dedupe_key(attempt_id: str) -> str:
    clean = attempt_id.strip()
    raw = f"qset_attempt:{clean}"
    if len(raw) <= 160:
        return raw
    return f"qset_attempt:sha256:{sha256(clean.encode('utf-8')).hexdigest()[:32]}"


def _submission_fingerprint(
    request: SubmitQuestionSetRequest,
    item: QuestionSetItemSubmission,
) -> str:
    canonical = _canonical_json({
        "conversation_id": int(request.conversation_id),
        "message_id": int(request.message_id),
        "block_id": str(request.block_id),
        "version": int(request.version),
        "question_id": int(item.question_id),
        "answer_text": item.answer_text.strip(),
        "self_rating": item.self_rating,
    })
    return sha256(canonical.encode("utf-8")).hexdigest()


def _merge_hint_state(
    binding: QuestionItemBinding | None,
    item: QuestionSetItemSubmission,
) -> tuple[QuestionHintExposure, bool, bool]:
    """Monotonically merge server-recorded help/reveal with client declarations.

    Client can only declare MORE assistance; it can never downgrade a server-recorded
    hint, answer reveal, or unknown help state to ``"none"``.
    """
    server_revealed = bool(binding.answer_revealed) if binding is not None else False
    client_revealed = item.answer_revealed_before_attempt is True
    server_hint: QuestionHintExposure = binding.hint_exposure if binding is not None else "unknown"
    client_hint: QuestionHintExposure | None = item.hint_exposure

    answer_revealed = (
        server_revealed
        or client_revealed
        or server_hint == "solution_revealed"
        or client_hint == "solution_revealed"
    )
    if answer_revealed:
        return "solution_revealed", True, True

    if server_hint == "heavy" or client_hint == "heavy":
        return "heavy", True, False
    if server_hint == "light" or client_hint == "light" or item.used_hint is True:
        return "light", True, False
    if server_hint == "none" and client_hint in (None, "none") and item.used_hint is not True:
        return "none", False, False
    return "unknown", bool(item.used_hint is True), False


def _default_item_feedback(receipt: dict[str, Any]) -> str:
    route = receipt.get("route")
    if route == "formal_outcome":
        if receipt.get("passed") is True:
            credited = receipt.get("credited_review_event_ids") or []
            if credited:
                return f"独立核验通过，已同步核销 {len(credited)} 项等价到期复习。"
            return "独立核验通过，结果已记入正式能力记录。"
        if receipt.get("passed") is False:
            return "与题库标准答案不一致，请核对关键判断并重试或查看补学建议。"
        return "作答已提交，当前处于待核验状态（含提示或非客观题不授予独立通过）。"
    if route in ("ordinary_anki_card", "ordinary_wrong_question"):
        if receipt.get("already_scheduled"):
            return "该复习机会已调度完成，本次保留原到期计划，不重复更新。"
        return "已完成本项复习并按你的自评更新下次复习间隔。"
    return "已收到你的回答（L1 随堂反馈，不影响正式测评与复习排程）。"


async def submit_question_set_answers(
    db: AsyncSession,
    user_id: int,
    request: SubmitQuestionSetRequest,
    *,
    now: datetime | None = None,
    feedback_generator: Callable[[dict[str, Any]], Awaitable[str] | str] | None = None,
) -> dict[str, Any]:
    """One-click versioned inline QuestionSet submission with 3-way dispatch & fault isolation.

    Security & correctness invariants:
    - Reconstructs question prompts & item bindings STRICTLY from server-stored
      ``ChatUIBlock`` / ``ChatMessage`` keyed by ``(user_id, conversation_id, message_id,
      block_id, version)``. Never trusts client-supplied answer keys or bindings.
    - Per-item idempotency by ``attempt_id``: exact retry returns cached receipt without
      double scoring/scheduling; reusing ``attempt_id`` with a different answer/card raises 409.
    - Supports partial submission (unanswered questions remain untouched).
    - 3-way dispatch (D19):
        1. Free/AI/summary-cited -> L1 coach feedback ONLY (never L2 or FSRS).
        2. Bound ordinary due AnkiCard / WrongQuestion -> existing scheduling with explicit
           user self-rating (never fabricated) and anti-double-schedule guard.
        3. Bound formal first-party outcome question -> server verifies revision, attempt
           identity, hint/reveal state, and actual unlock date via ``outcome_attempt_service``
           + ``review_equivalence``.
    - Phase-1 domain commit completes BEFORE Phase-2 feedback generation, so feedback
      generation failures NEVER roll back committed submissions or trigger double-submit.
    """
    uid = int(user_id)

    seen_qids: set[int] = set()
    seen_aids: set[str] = set()
    for item in request.items:
        if item.question_id in seen_qids:
            raise HTTPException(422, f"同一请求中包含重复题号 #{item.question_id}")
        seen_qids.add(item.question_id)
        aid = item.attempt_id.strip()
        if not aid:
            raise HTTPException(422, "attempt_id 不能为空")
        if aid in seen_aids:
            raise HTTPException(422, f"同一请求中包含重复作答编号 {aid}")
        seen_aids.add(aid)

    await lock_user_mutation(db, uid)

    conversation = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == int(request.conversation_id),
            ChatConversation.user_id == uid,
        )
    )
    if conversation is None:
        raise HTTPException(404, "对话不存在")
    if conversation.is_archived:
        raise HTTPException(409, "请先恢复该对话")

    block_row = await db.scalar(
        select(ChatUIBlock).where(
            ChatUIBlock.conversation_id == int(request.conversation_id),
            ChatUIBlock.block_id == str(request.block_id),
            ChatUIBlock.user_id == uid,
            ChatUIBlock.source_message_id == int(request.message_id),
        )
    )
    if block_row is None:
        raise HTTPException(404, "题卡不存在或无权访问")

    source_message = await db.scalar(
        select(ChatMessage).where(
            ChatMessage.id == int(request.message_id),
            ChatMessage.conversation_id == int(request.conversation_id),
        )
    )
    if source_message is None:
        raise HTTPException(404, "题卡来源消息不存在")

    if int(block_row.version) != int(request.version):
        raise HTTPException(409, "题卡版本不匹配，请刷新后重试")

    if int(block_row.version) == 2:
        try:
            parsed_block: QuestionSet | QuestionSetV2 = QuestionSetV2.model_validate(block_row.payload)
        except ValidationError as exc:
            raise HTTPException(409, "题卡数据已失效") from exc
    else:
        try:
            parsed_block = QuestionSet.model_validate(block_row.payload)
        except ValidationError as exc:
            raise HTTPException(409, "题卡数据已失效") from exc

    if str(parsed_block.block_id) != str(request.block_id):
        raise HTTPException(409, "题卡标识不一致")

    prompts_by_id: dict[int, tuple[int, QuestionPrompt | QuestionPromptV2]] = {
        int(q.id): (idx, q) for idx, q in enumerate(parsed_block.questions)
    }
    for item in request.items:
        if int(item.question_id) not in prompts_by_id:
            raise HTTPException(404, f"题目 #{item.question_id} 不在该题卡中")

    # Pre-check per-item idempotency & conflicts across the entire batch before mutating.
    replayed_by_qid: dict[int, dict[str, Any]] = {}
    fingerprints_by_qid: dict[int, str] = {}
    for item in request.items:
        fp = _submission_fingerprint(request, item)
        fingerprints_by_qid[int(item.question_id)] = fp
        existing = await db.scalar(
            select(LearningEvent)
            .where(
                LearningEvent.user_id == uid,
                LearningEvent.event_type == _QSET_SUBMITTED_EVENT,
                LearningEvent.dedupe_key == _attempt_dedupe_key(item.attempt_id),
            )
            .order_by(LearningEvent.id.asc())
            .limit(1)
        )
        if existing is not None:
            edata = existing.event_data if isinstance(existing.event_data, dict) else {}
            if edata.get("fingerprint") != fp:
                raise HTTPException(409, "同一作答尝试编号不能提交不同答案或题卡")
            cached = dict(edata.get("receipt") or {})
            cached["idempotent_replay"] = True
            replayed_by_qid[int(item.question_id)] = cached

    now_db = to_db_utc(now) if now is not None else utc_now_db()
    now_utc = to_utc(now_db)

    results: list[dict[str, Any]] = []
    newly_committed: list[tuple[int, int, dict[str, Any]]] = []  # (results_idx, receipt_event_id, receipt)

    for item in request.items:
        qid = int(item.question_id)
        if qid in replayed_by_qid:
            results.append(replayed_by_qid[qid])
            continue

        idx, prompt = prompts_by_id[qid]
        binding: QuestionItemBinding | None = prompt.binding if isinstance(prompt, QuestionPromptV2) else None
        if binding is None:
            inferred_kind: QuestionBindingKind = "summary_cited" if parsed_block.source_refs else "free_ai"
            binding = QuestionItemBinding(kind=inferred_kind)

        effective_hint, used_hint, answer_revealed = _merge_hint_state(binding, item)
        clean_answer = item.answer_text.strip()
        aid = item.attempt_id.strip()

        # ---------------- Route 1: Free AI / Summary-cited -> L1 ONLY ----------------
        if binding.kind in ("free_ai", "summary_cited"):
            scope_key = build_open_scope_key(
                goal_id=binding.goal_id,
                material_id=binding.material_id,
                chapter_id=binding.chapter_id,
                conversation_id=int(request.conversation_id),
            )
            l1_payload = {
                "conversation_id": int(request.conversation_id),
                "question_message_id": int(request.message_id),
                "block_id": str(request.block_id),
                "block_version": int(request.version),
                "block_question_id": qid,
                "question": prompt.text,
                "user_answer": clean_answer,
                "attempt_id": aid,
                "observed_at": to_utc_iso(now_utc),
                "evaluated_at": to_utc_iso(now_utc),
                "concept_id": binding.concept_id,
                "chapter_id": binding.chapter_id,
                "material_id": binding.material_id,
                "goal_id": binding.goal_id,
                "scope_key": scope_key,
                "binding_kind": binding.kind,
                "assessment_source": "classroom_question_set",
                "evidence_tier": COACH_L1_EVIDENCE_TIER,
                "verification": "unverified",
                "hint_exposure": effective_hint,
                "answer_revealed_before_attempt": answer_revealed,
                "revoked": False,
                "does_not_alter_l2_or_fsrs": True,
            }
            l1_event = await record_learning_event(
                db,
                uid,
                "practice.answered",
                source=_L1_FEEDBACK_SOURCE,
                payload=l1_payload,
                goal_id=binding.goal_id,
                material_id=binding.material_id,
                chapter_id=binding.chapter_id,
                dedupe_key=f"qset_l1:{aid}"[:160],
                occurred_at=now_db,
            )
            receipt: dict[str, Any] = {
                "question_id": qid,
                "question_index": idx + 1,
                "attempt_id": aid,
                "status": "submitted",
                "committed": True,
                "idempotent_replay": False,
                "route": "l1_coach_feedback",
                "binding_kind": binding.kind,
                "evidence_tier": COACH_L1_EVIDENCE_TIER,
                "verification": "unverified",
                "hint_exposure": effective_hint,
                "l2_credited": False,
                "schedule_updated": False,
                "already_scheduled": False,
                "learning_event_id": int(l1_event["id"]),
            }

        # ---------------- Route 2A: Bound ordinary due AnkiCard ----------------
        elif binding.kind == "anki_card":
            if item.self_rating is None:
                results.append({
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "needs_self_rating",
                    "committed": False,
                    "idempotent_replay": False,
                    "route": "ordinary_anki_card",
                    "binding_kind": "anki_card",
                    "requires_self_rating": True,
                    "l2_credited": False,
                    "schedule_updated": False,
                    "already_scheduled": False,
                    "feedback_status": "ready",
                    "feedback_text": "请先选择本张卡片的自评熟悉度，再更新复习间隔（系统不会代填评分）。",
                })
                continue

            card = await db.scalar(
                select(AnkiCard)
                .execution_options(populate_existing=True)
                .where(
                    AnkiCard.id == int(binding.card_id),
                    AnkiCard.user_id == uid,
                    AnkiCard.retracted_at.is_(None),
                )
            )
            if card is None:
                raise HTTPException(404, "绑定的记忆卡不存在")

            scheduled_for = card.due_at or now_db
            due_marker = binding.due_marker or to_utc_iso(scheduled_for)
            claim = await claim_review_opportunity_once(
                db,
                uid,
                opportunity_kind="anki_card",
                opportunity_id=int(card.id),
                due_marker=due_marker,
                source=_QSET_SOURCE,
                attempt_id=aid,
                occurred_at=now_db,
            )
            moved_externally = bool(
                card.due_at is not None
                and card.due_at > now_db
                and card.last_review_at is not None
                and binding.due_marker is not None
                and to_utc_iso(card.due_at) != binding.due_marker
            )
            if not claim["claimed"] or moved_externally:
                next_due_iso = str(
                    claim["receipt"].get("next_due_at")
                    or (to_utc_iso(card.due_at) if card.due_at is not None else to_utc_iso(now_db))
                )
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "ordinary_anki_card",
                    "binding_kind": "anki_card",
                    "card_id": int(card.id),
                    "self_rating": int(item.self_rating),
                    "hint_exposure": effective_hint,
                    "l2_credited": False,
                    "schedule_updated": False,
                    "already_scheduled": True,
                    "next_due_at": next_due_iso,
                    "opportunity_claim_event_id": int(claim["event_id"]),
                    "review_event_id": claim["receipt"].get("review_event_id"),
                }
            else:
                assisted = bool(used_hint or answer_revealed)
                effective_quality = min(int(item.self_rating), 3) if assisted else int(item.self_rating)
                verification = "assisted" if assisted else "self_rated"
                schedule = apply_review(card, effective_quality, now_db, due_attr="due_at")
                await db.flush()
                completed = await record_review_completed_event(
                    db,
                    uid,
                    entity_type="anki_card",
                    entity_id=int(card.id),
                    scheduled_for=scheduled_for,
                    source=_QSET_SOURCE,
                    quality=int(item.self_rating),
                    effective_quality=effective_quality,
                    verification=verification,
                    used_hint=used_hint,
                    answer_revealed_before_attempt=answer_revealed,
                    user_answer=clean_answer,
                    item_type="anki_card",
                    item_id=int(card.id),
                    next_due_at=schedule.due_at,
                    scheduler=schedule.algorithm,
                    concept_id=card.concept_id,
                    occurred_at=now_db,
                )
                await record_review_scheduled_event(
                    db,
                    uid,
                    entity_type="anki_card",
                    entity_id=int(card.id),
                    due_at=schedule.due_at,
                    source=_QSET_SOURCE,
                    item_type="anki_card",
                    item_id=int(card.id),
                    reason="review_completed",
                    occurred_at=now_db,
                )
                next_due_iso = to_utc_iso(schedule.due_at)
                await update_review_opportunity_receipt(
                    db,
                    uid,
                    int(claim["event_id"]),
                    updates={
                        "next_due_at": next_due_iso,
                        "review_event_id": int(completed["id"]),
                        "scheduler": schedule.algorithm,
                        "repetitions": schedule.repetitions,
                    },
                )
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "ordinary_anki_card",
                    "binding_kind": "anki_card",
                    "card_id": int(card.id),
                    "self_rating": int(item.self_rating),
                    "effective_quality": effective_quality,
                    "verification": verification,
                    "hint_exposure": effective_hint,
                    "l2_credited": False,
                    "schedule_updated": True,
                    "already_scheduled": False,
                    "next_due_at": next_due_iso,
                    "interval_days": schedule.interval_days,
                    "opportunity_claim_event_id": int(claim["event_id"]),
                    "review_event_id": int(completed["id"]),
                }

        # ---------------- Route 2B: Bound ordinary due WrongQuestion ----------------
        elif binding.kind == "wrong_question":
            if item.self_rating is None:
                results.append({
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "needs_self_rating",
                    "committed": False,
                    "idempotent_replay": False,
                    "route": "ordinary_wrong_question",
                    "binding_kind": "wrong_question",
                    "requires_self_rating": True,
                    "l2_credited": False,
                    "schedule_updated": False,
                    "already_scheduled": False,
                    "feedback_status": "ready",
                    "feedback_text": "请先选择本题的自评熟悉度，再更新错题复习间隔（系统不会代填评分）。",
                })
                continue

            wrong = await db.scalar(
                select(WrongQuestion)
                .execution_options(populate_existing=True)
                .where(
                    WrongQuestion.id == int(binding.wrong_question_id),
                    WrongQuestion.user_id == uid,
                    WrongQuestion.retracted_at.is_(None),
                )
            )
            if wrong is None:
                raise HTTPException(404, "绑定的错题不存在")

            review_task = await db.scalar(
                select(ReviewSchedule)
                .execution_options(populate_existing=True)
                .where(
                    ReviewSchedule.user_id == uid,
                    ReviewSchedule.item_type == "question",
                    ReviewSchedule.item_id == int(wrong.id),
                )
            )
            if review_task is None:
                review_task, _ = await ensure_review_schedule(
                    db,
                    user_id=uid,
                    item_type="question",
                    item_id=int(wrong.id),
                    scheduled_date=now_db,
                    interval_days=1,
                    ease_factor=250,
                    repetitions=0,
                    status="pending",
                )
                await db.flush()

            scheduled_for = review_task.scheduled_date or now_db
            due_marker = binding.due_marker or to_utc_iso(scheduled_for)
            claim = await claim_review_opportunity_once(
                db,
                uid,
                opportunity_kind="review_schedule",
                opportunity_id=int(review_task.id),
                due_marker=due_marker,
                source=_QSET_SOURCE,
                attempt_id=aid,
                occurred_at=now_db,
            )
            moved_externally = bool(
                review_task.scheduled_date is not None
                and review_task.scheduled_date > now_db
                and review_task.completed_at is not None
                and binding.due_marker is not None
                and to_utc_iso(review_task.scheduled_date) != binding.due_marker
            )
            if not claim["claimed"] or moved_externally:
                next_due_iso = str(
                    claim["receipt"].get("next_due_at")
                    or (to_utc_iso(review_task.scheduled_date) if review_task.scheduled_date else to_utc_iso(now_db))
                )
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "ordinary_wrong_question",
                    "binding_kind": "wrong_question",
                    "wrong_question_id": int(wrong.id),
                    "review_schedule_id": int(review_task.id),
                    "self_rating": int(item.self_rating),
                    "hint_exposure": effective_hint,
                    "l2_credited": False,
                    "schedule_updated": False,
                    "already_scheduled": True,
                    "next_due_at": next_due_iso,
                    "opportunity_claim_event_id": int(claim["event_id"]),
                    "review_event_id": claim["receipt"].get("review_event_id"),
                }
            else:
                recall = apply_recall_rating(
                    review_task,
                    now_db,
                    quality=int(item.self_rating),
                    user_answer=clean_answer,
                    used_hint=used_hint,
                    answer_revealed_before_attempt=answer_revealed,
                )
                schedule = recall.schedule
                wrong.review_count = (wrong.review_count or 0) + 1
                wrong.next_review_at = schedule.due_at
                if item.recall_difficulty in ("easy", "hard", "forgot"):
                    wrong.recall_difficulty = item.recall_difficulty
                await db.flush()
                completed = await record_review_completed_event(
                    db,
                    uid,
                    entity_type="review_schedule",
                    entity_id=int(review_task.id),
                    scheduled_for=scheduled_for,
                    source=_QSET_SOURCE,
                    quality=int(item.self_rating),
                    effective_quality=recall.effective_quality,
                    verification=recall.verification,
                    used_hint=used_hint,
                    answer_revealed_before_attempt=answer_revealed,
                    user_answer=clean_answer,
                    item_type="question",
                    item_id=int(wrong.id),
                    next_due_at=schedule.due_at,
                    scheduler=schedule.algorithm,
                    concept_id=wrong.concept_id,
                    occurred_at=now_db,
                )
                await record_review_scheduled_event(
                    db,
                    uid,
                    entity_type="review_schedule",
                    entity_id=int(review_task.id),
                    due_at=schedule.due_at,
                    source=_QSET_SOURCE,
                    item_type="question",
                    item_id=int(wrong.id),
                    reason="review_completed",
                    occurred_at=now_db,
                )
                next_due_iso = to_utc_iso(schedule.due_at)
                await update_review_opportunity_receipt(
                    db,
                    uid,
                    int(claim["event_id"]),
                    updates={
                        "next_due_at": next_due_iso,
                        "review_event_id": int(completed["id"]),
                        "scheduler": schedule.algorithm,
                        "repetitions": schedule.repetitions,
                    },
                )
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "ordinary_wrong_question",
                    "binding_kind": "wrong_question",
                    "wrong_question_id": int(wrong.id),
                    "review_schedule_id": int(review_task.id),
                    "self_rating": int(item.self_rating),
                    "effective_quality": recall.effective_quality,
                    "verification": recall.verification,
                    "hint_exposure": effective_hint,
                    "l2_credited": False,
                    "schedule_updated": True,
                    "already_scheduled": False,
                    "next_due_at": next_due_iso,
                    "interval_days": schedule.interval_days,
                    "opportunity_claim_event_id": int(claim["event_id"]),
                    "review_event_id": int(completed["id"]),
                }

        # ---------------- Route 3: Bound formal first-party outcome question ----------------
        else:
            if (
                binding.goal_id is None
                or binding.task_id is None
                or binding.question_id is None
                or not binding.question_revision
            ):
                raise HTTPException(409, "正式题绑定信息不完整")
            goal = await db.scalar(
                select(Goal).where(Goal.id == int(binding.goal_id), Goal.user_id == uid)
            )
            if goal is None:
                raise HTTPException(404, "绑定的学习目标不存在")
            task = await db.scalar(
                select(Task).where(Task.id == int(binding.task_id), Task.goal_id == goal.id)
            )
            if task is None:
                raise HTTPException(404, "绑定的学习任务不存在")

            formal_hint = (
                "none"
                if (effective_hint == "none" and not answer_revealed)
                else ("assisted" if (effective_hint in ("light", "heavy", "solution_revealed") or answer_revealed) else "unknown")
            )
            question_ref = {
                "question_id": int(binding.question_id),
                "revision": str(binding.question_revision),
            }

            if binding.retest_id is not None:
                retest = await db.scalar(
                    select(OutcomeRetest).where(
                        OutcomeRetest.id == int(binding.retest_id),
                        OutcomeRetest.user_id == uid,
                        OutcomeRetest.goal_id == goal.id,
                        OutcomeRetest.task_id == task.id,
                    )
                )
                if retest is None:
                    raise HTTPException(404, "绑定的延迟复测不存在")
                readiness = await retest_readiness(db, retest, today=now_db.date())
                if not readiness["ready"]:
                    raise HTTPException(409, "该延迟复测尚未到达实际开放日期，不能提前提交")
                origin_eval = await db.get(OutputEvaluation, retest.evaluation_id)
                if origin_eval is None or int(origin_eval.user_id) != uid:
                    raise HTTPException(404, "复测原始评价不存在")
                await submit_first_party_retest(
                    db,
                    uid,
                    task,
                    goal,
                    origin_eval,
                    retest,
                    answer_text=clean_answer,
                    without_hints=(formal_hint == "none"),
                    question_ref=question_ref,
                    question_text=None,
                )
                credited = list((retest.source_ref or {}).get("review_event_ids") or [])
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "formal_outcome",
                    "binding_kind": "formal_outcome",
                    "retest_id": int(retest.id),
                    "evaluation_id": int(origin_eval.id),
                    "assessment_status": retest.status,
                    "score": retest.response_score,
                    "passed": True if retest.status == "passed" else (False if retest.status == "failed" else None),
                    "hint_exposure": effective_hint,
                    "l2_credited": bool(retest.status == "passed" and retest.evidence_quality == "answer_key"),
                    "schedule_updated": bool(credited),
                    "already_scheduled": False,
                    "credited_review_event_ids": credited,
                }
            else:
                evaluation = await submit_attempt(
                    db,
                    uid,
                    task,
                    goal,
                    attempt_id=aid,
                    question_ref=question_ref,
                    answer_text=clean_answer,
                    hint_exposure=formal_hint,
                )
                meta = evaluation.assessment_meta or {}
                credited = list(meta.get("review_event_ids") or [])
                receipt = {
                    "question_id": qid,
                    "question_index": idx + 1,
                    "attempt_id": aid,
                    "status": "submitted",
                    "committed": True,
                    "idempotent_replay": False,
                    "route": "formal_outcome",
                    "binding_kind": "formal_outcome",
                    "evaluation_id": int(evaluation.id),
                    "credited_retest_id": meta.get("credited_retest_id"),
                    "assessment_status": meta.get("assessment_status"),
                    "score": evaluation.score,
                    "passed": evaluation.passed,
                    "hint_exposure": effective_hint,
                    "l2_credited": bool(
                        evaluation.passed is True
                        and meta.get("assessment_status") == "objective_verified"
                        and formal_hint == "none"
                    ),
                    "schedule_updated": bool(credited),
                    "already_scheduled": False,
                    "credited_review_event_ids": credited,
                }

        # Persist idempotency receipt inside Phase 1 transaction.
        stored_receipt_event = await record_learning_event(
            db,
            uid,
            _QSET_SUBMITTED_EVENT,
            source=_QSET_SOURCE,
            payload={
                "attempt_id": aid,
                "fingerprint": fingerprints_by_qid[qid],
                "conversation_id": int(request.conversation_id),
                "message_id": int(request.message_id),
                "block_id": str(request.block_id),
                "version": int(request.version),
                "question_id": qid,
                "receipt": receipt,
            },
            goal_id=binding.goal_id,
            material_id=binding.material_id,
            chapter_id=binding.chapter_id,
            dedupe_key=_attempt_dedupe_key(aid),
            occurred_at=now_db,
        )
        results_idx = len(results)
        results.append(receipt)
        newly_committed.append((results_idx, int(stored_receipt_event["id"]), receipt))

    # Phase 1: Durable commit BEFORE any feedback generation!
    await db.commit()

    # Phase 2: Isolated best-effort feedback generation (failure NEVER rolls back Phase 1).
    for results_idx, receipt_event_id, receipt in newly_committed:
        fallback_text = _default_item_feedback(receipt)
        if feedback_generator is not None:
            try:
                raw_fb = feedback_generator(dict(receipt))
                generated = await raw_fb if inspect.isawaitable(raw_fb) else raw_fb
                receipt["feedback_text"] = str(generated).strip() or fallback_text
                receipt["feedback_status"] = "ready"
            except Exception as exc:
                logger.warning(
                    "Question-set feedback generation failed after commit user=%s attempt=%s err=%s",
                    uid,
                    receipt.get("attempt_id"),
                    type(exc).__name__,
                )
                receipt["feedback_text"] = fallback_text
                receipt["feedback_status"] = "degraded"
                receipt["feedback_error"] = "反馈生成暂时失败，你的作答已安全保存"
        else:
            receipt["feedback_text"] = fallback_text
            receipt["feedback_status"] = "ready"
        results[results_idx] = receipt

        # Best-effort cache of generated feedback onto the committed receipt row.
        try:
            row = await db.get(LearningEvent, receipt_event_id)
            if row is not None and int(row.user_id) == uid:
                edata = dict(row.event_data or {})
                edata["receipt"] = dict(receipt)
                row.event_data = edata
                await db.commit()
        except Exception:
            await db.rollback()

    submitted_qids = {int(item.question_id) for item in request.items}
    unanswered_ids = [int(q.id) for q in parsed_block.questions if int(q.id) not in submitted_qids]

    return {
        "conversation_id": int(request.conversation_id),
        "message_id": int(request.message_id),
        "block_id": str(request.block_id),
        "version": int(request.version),
        "committed_count": sum(1 for r in results if r.get("committed")),
        "pending_rating_count": sum(1 for r in results if r.get("status") == "needs_self_rating"),
        "unanswered_question_ids": unanswered_ids,
        "results": results,
    }


