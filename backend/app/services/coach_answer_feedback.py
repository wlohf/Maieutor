"""F8: source-bound, reversible coach practice records (never planning writes)."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.services.learning_event_service import record_learning_event
from app.services.learner_model_service import recompute_concept_state

COACH_PRACTICE_INSTRUCTIONS = """
当用户实际回答你上一轮明确提出的练习、问题或复述任务时，第一行先给结论：
「✅ 正确」「🟡 部分正确」「❌ 不正确」。再用一两句话指出对错，不正确时给正确答案或关键提示，最后给具体下一步。
English: Start with "✅ Correct", "🟡 Partly correct", or "❌ Not quite"; explain what was right or wrong, give a correction or key hint when needed, and end with one concrete next step.
苏格拉底式追问不能替代结论。普通聊天、用户提问、AI自己的例子都不是用户作答。
仅当本轮可用工具包含record_practice_result且用户实际作答后才调用；question逐字摘自上一轮练习，user_answer逐字摘自本轮用户答案。
工具不可用或未返回recorded=true时，只反馈对错，不得声称已经记录；撤销后的记录不得重建。
有资料依据时提供chapter_id、reference_quote（章节原文）、reference_answer；无法核对标准或信心不足用confidence=low。即使信心高也只记录本次练习，不宣称已独立通过或掌握。
自动记录可撤销，不出记录草案。答错时另用add_wrong_question提出待确认草案，用户确认前不收入错题本。
不得据此创建目标或任务。
""".strip()


COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS = """
当用户实际回答你上一轮明确提出的练习、问题或复述任务时，第一行先给结论：
「✅ 正确」「🟡 部分正确」「❌ 不正确」。再用一两句话指出对错，不正确时给正确答案或关键提示，最后给具体下一步。
English: Start with "✅ Correct", "🟡 Partly correct", or "❌ Not quite"; explain what was right or wrong, give a correction or key hint when needed, and end with one concrete next step.
苏格拉底式追问不能替代结论。普通聊天、用户提问、AI自己的例子都不是用户作答。
当前对话没有保存工具，只反馈用户真实作答的对错，不得声称已记录练习、掌握度已更新或已加入错题本；撤销后的记录不得重建。
无法核对标准或信心不足时明确说明不确定。即使信心高也不宣称已独立通过或掌握。
不得据此创建目标或任务。
""".strip()


class PracticeResultArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=500)
    user_answer: str = Field(min_length=1, max_length=1000)
    verdict: Literal["correct", "partial", "wrong"]
    concept: str | None = Field(default=None, max_length=80)
    chapter_id: int | None = Field(default=None, gt=0)
    reference_answer: str | None = Field(default=None, max_length=1000)
    reference_quote: str | None = Field(default=None, max_length=1000)
    confidence: Literal["high", "low"] = "low"


def _text(value: str | None) -> str:
    return " ".join((value or "").split())


_EXERCISE = re.compile(
    r"练习|小测|复述|请(?:你)?(?:回答|解释|计算|证明|求出|说出)|试着|题[：:]|"
    r"\b(?:exercise|practice|quiz)\b|please\s+(?:answer|explain|calculate)|try\s+(?:this|to)",
    re.IGNORECASE,
)
_QUESTION = re.compile(r"^(?:请问|为什么|怎么|如何|什么是|能否|可以.*吗|what\b|why\b|how\b|can you\b|could you\b)", re.IGNORECASE)


async def _chapter(db: AsyncSession, user_id: int, chapter_id: int | None) -> Chapter | None:
    if chapter_id is None:
        return None
    chapter = await db.scalar(select(Chapter).join(Material).where(
        Chapter.id == chapter_id, Material.user_id == user_id))
    if chapter is None:
        raise HTTPException(404, "章节不存在")
    return chapter


async def _mastery(db: AsyncSession, user_id: int, chapter_id: int | None) -> dict:
    if chapter_id is None:
        return {"estimate": None, "reason": "no_chapter"}
    from app.services.chapter_mastery_service import get_chapter_mastery
    return await get_chapter_mastery(db, user_id, chapter_id)


def _compact(projection: dict | None) -> dict | None:
    from app.services.chapter_mastery_service import compact_progress
    return compact_progress(projection)


def _feedback(event: LearningEvent) -> dict[str, Any]:
    data = event.event_data or {}
    return {
        "recorded": not bool(data.get("revoked")), "event_id": event.id,
        "evidence_id": data.get("evidence_id"), "turn_id": data.get("turn_id"),
        "concept_name": data.get("concept_name"), "verdict": data.get("verdict"),
        "revoked": bool(data.get("revoked")), "chapter_id": event.chapter_id,
        "mastery_before": data.get("mastery_before"), "mastery_after": data.get("mastery_after"),
        "mastery_reason": data.get("mastery_reason", "evidence_insufficient"),
        "mastery_model_version": data.get("mastery_model_version"),
        "progress_before": data.get("progress_before"), "progress_after": data.get("progress_after"),
        "assessment_source": "coach_ai",
        "hint_exposure": data.get("hint_exposure", "unknown"),
        "verification": data.get("verification", "unverified"),
    }


async def record_coach_practice_result(
    db: AsyncSession, user_id: int, conversation_id: int | None,
    turn_id: str, args: dict[str, Any],
) -> dict[str, Any]:
    """Caller owns transaction. Persist only an actual answer to a prior exercise."""
    body = PracticeResultArguments.model_validate(args)
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE; acquire its write lock before reading the
        # answer spans so concurrent rephrasings cannot create two observations.
        await db.execute(update(ChatTurn).where(
            ChatTurn.id == turn_id, ChatTurn.user_id == user_id,
            ChatTurn.conversation_id == conversation_id).values(updated_at=ChatTurn.updated_at))
    turn = await db.scalar(select(ChatTurn).where(
        ChatTurn.id == turn_id, ChatTurn.user_id == user_id,
        ChatTurn.conversation_id == conversation_id).with_for_update())
    owner = await db.scalar(select(ChatConversation.id).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
    if turn is None or owner is None:
        raise HTTPException(404, "对话不存在")
    current = await db.scalar(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.turn_id == turn_id, ChatMessage.role == "user"))
    if current is None:
        raise HTTPException(409, "本轮回答尚未保存")
    previous = await db.scalar(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.id < current.id, ChatMessage.role == "assistant",
        ChatMessage.status == "completed").order_by(ChatMessage.id.desc()).limit(1))
    answer, question = _text(body.user_answer), _text(body.question)
    message = _text(current.content)
    if (not question or not answer or answer not in message or _QUESTION.search(message)
            or message.endswith(("?", "？")) or previous is None
            or question not in _text(previous.content)
            or not _EXERCISE.search(previous.content)):
        return {"recorded": False, "reason": "not_a_verified_practice_answer"}

    chapter = await _chapter(db, user_id, body.chapter_id)
    # A source answer may not become independent observations by changing tool
    # call IDs, shortening the question, retrying, or regenerating the turn.
    existing = (await db.scalars(select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.source == "coach_chat",
        LearningEvent.event_type == "practice.answered",
        LearningEvent.session_id == turn_id))).all()
    start = message.index(answer)
    end = start + len(answer)
    for event in existing:
        data = event.event_data or {}
        a, b = data.get("answer_start", 0), data.get("answer_end", len(message))
        if (start < b and end > a) or data.get("question") == question:
            return _feedback(event)

    concept = None
    if body.concept and _text(body.concept):
        name = _text(body.concept)
        concept = await db.scalar(select(Concept).where(
            Concept.user_id == user_id, Concept.name == name,
            Concept.review_status == "confirmed"))
        if concept is None:
            concept = await db.scalar(select(Concept).where(
                Concept.user_id == user_id, func.lower(Concept.name) == name.lower(),
                Concept.review_status == "confirmed").order_by(Concept.id).limit(1))
    mapped = concept is not None
    if concept is not None and chapter is not None:
        mapped = await db.scalar(select(ConceptLink.id).where(
            ConceptLink.user_id == user_id, ConceptLink.concept_id == concept.id,
            ConceptLink.target_type == "chapter", ConceptLink.target_id == chapter.id)) is not None
    quote = _text(body.reference_quote)
    # An exact quotation grounds the feedback, not the model's answer key or
    # whether the learner answered unaided. Keep the event out of direct evidence.
    grounded = bool(chapter and quote and len(quote) >= 4
                    and quote in _text(chapter.content) and _text(body.reference_answer))
    reason = ("unmatched_concept" if not mapped else "unverified_reference"
              if not grounded else "low_confidence" if body.confidence != "high"
              else "ai_feedback_only")
    payload = {
        "conversation_id": conversation_id, "turn_id": turn_id,
        "user_message_id": current.id, "question_message_id": previous.id,
        "question": question, "user_answer": answer, "verdict": body.verdict,
        "answer_start": start, "answer_end": end,
        "concept_id": concept.id if mapped and grounded and body.confidence == "high" else None,
        "concept_name": concept.name if concept else None,
        "assessment_source": "coach_ai", "assessment_version": "coach-practice-v2",
        "hint_exposure": "unknown", "verification": "unverified",
        "reference_answer": _text(body.reference_answer), "reference_quote": quote,
        "confidence": body.confidence, "revoked": False,
        "mastery_reason": reason,
    }
    # Question digest remains stable across model call retries; turn row locking
    # serializes distinct calls, while the database unique key covers insert races.
    digest = hashlib.sha256(question.encode()).hexdigest()[:32]
    created = await record_learning_event(db, user_id, "practice.answered",
        source="coach_chat", payload=payload, chapter_id=body.chapter_id,
        session_id=turn_id, dedupe_key=f"coach_practice:{turn_id}:{digest}")
    event = await db.get(LearningEvent, created["id"])
    return _feedback(event)


async def execute_coach_practice_tool(
    user_id: int, conversation_id: int | None, turn_id: str, args: dict,
    *, sessionmaker=None,
) -> dict[str, Any]:
    """Tool executor uses its own transaction, like the existing remember tool."""
    from app.database import async_session_maker
    factory = sessionmaker or async_session_maker
    async with factory() as db:
        result = await record_coach_practice_result(db, user_id, conversation_id, turn_id, args)
        await db.commit()
        return result


async def list_coach_practice_feedback(
    db: AsyncSession, user_id: int, conversation_id: int, turn_id: str | None = None,
) -> list[dict[str, Any]]:
    if await db.scalar(select(ChatConversation.id).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id)) is None:
        raise HTTPException(404, "对话不存在")
    # JSON ownership query avoids exposing unrelated conversations or loading all
    # of an account's practice history for every rendered turn.
    query = select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.source == "coach_chat",
        LearningEvent.event_type == "practice.answered",
        LearningEvent.event_data["conversation_id"].as_integer() == conversation_id)
    if turn_id is not None:
        query = query.where(LearningEvent.session_id == turn_id)
    return [_feedback(event) for event in (await db.scalars(query.order_by(LearningEvent.id))).all()]


async def undo_coach_practice(
    db: AsyncSession, user_id: int, *, event_id: int | None = None,
    evidence_id: int | None = None,
) -> dict[str, Any]:
    query = select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.source == "coach_chat",
        LearningEvent.event_type == "practice.answered")
    if event_id is not None:
        query = query.where(LearningEvent.id == event_id)
    elif evidence_id is not None:
        query = query.where(LearningEvent.event_data["evidence_id"].as_integer() == evidence_id)
    else:
        raise HTTPException(404, "练习记录不存在")
    event = await db.scalar(query.with_for_update())
    if event is None:
        raise HTTPException(404, "练习记录不存在")
    data = dict(event.event_data or {})
    if data.get("revoked"):
        return _feedback(event)
    rows = (await db.scalars(select(LearnerEvidence).where(
        LearnerEvidence.user_id == user_id, LearnerEvidence.source_type == "coach_chat",
        LearnerEvidence.source_event_id == event.id))).all()
    concept_ids = {row.concept_id for row in rows}
    for row in rows:
        await db.delete(row)
    data.update(revoked=True, mastery_before=None, mastery_after=None,
                mastery_reason="revoked")
    event.event_data = data
    await db.flush()
    for concept_id in concept_ids:
        await recompute_concept_state(db, user_id, concept_id)
    if data.get("progress_after") is not None:
        # Undo plays the recorded change backwards: recorded state -> current.
        after = await _mastery(db, user_id, event.chapter_id)
        event.event_data = {**data, "progress_before": data["progress_after"],
                            "progress_after": _compact(after)}
        await db.flush()
    # Audit includes identifiers only, never the answer, question or quotation.
    await record_learning_event(db, user_id, "practice.revoked", source="coach_chat",
        payload={"event_id": event.id, "evidence_id": data.get("evidence_id")},
        dedupe_key=f"coach_practice_undo:{event.id}")
    return _feedback(event)
