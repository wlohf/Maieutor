"""错题本与复习中心路由"""
from datetime import datetime, timedelta
from typing import List, Optional

from uuid import UUID
from app.services.review_attempts import reserve_review_attempt, finish_review_attempt, replay_review_attempt
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.material import Material, Chapter
from app.config import settings
from app.services.knowledge_source_service import register_material_source
from app.models.concept import ConceptLink, ConceptSourceEvidence
from app.models.question import Question, WrongQuestion, ReviewSchedule
from app.auth import get_current_user
from app.models.user import User
from app.services.event_tracker import EventTracker
from app.i18n import t, user_locale
from app.services.concept_service import link_concept, record_concept_source_evidence, upsert_concept
from app.services.learner_model_service import record_evidence, record_review_result_evidence
from app.services.review_scheduler import apply_review
from app.services.review_auto_tag_service import (
    backfill_unclassified_wrong_questions,
    classify_wrong_question,
    join_tags,
    normalize_error_type,
    schedule_wrong_question_auto_tag,
)
from app.services.learning_event_service import record_review_completed_event, record_review_scheduled_event
from app.services.review_schedule_identity import ensure_review_schedule
from app.models.learning_event import EventType
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation, flush_sync_mutation, require_matching_version
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

router = APIRouter()


class WrongQuestionCreate(BaseModel):
    content: str
    chapter_id: Optional[int] = None
    question_type: Optional[str] = "short_answer"
    answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: Optional[int] = 2
    user_answer: Optional[str] = None
    knowledge_point: Optional[str] = None
    error_type: Optional[str] = None
    tags: Optional[str] = None


class WrongQuestionUpdate(BaseModel):
    mastery_status: Optional[str] = None
    next_review_at: Optional[datetime] = None
    increment_review_count: bool = False
    recall_difficulty: Optional[str] = None  # easy / hard / forgot
    knowledge_point: Optional[str] = None
    error_type: Optional[str] = None
    tags: Optional[str] = None


class WrongQuestionReview(BaseModel):
    user_answer: str | None = Field(None, max_length=500)
    attempt_id: UUID
    quality: int  # 0-5
    recall_difficulty: Optional[str] = None  # easy / hard / forgot


async def _ensure_default_chapter(db: AsyncSession, user_id: int) -> int:
    chapter_result = await db.execute(
        select(Chapter).join(Material, Chapter.material_id == Material.id).where(Material.user_id == user_id).limit(1)
    )
    chapter = chapter_result.scalar_one_or_none()
    if chapter:
        return chapter.id

    material_result = await db.execute(
        select(Material).where(Material.user_id == user_id).limit(1)
    )
    material = material_result.scalar_one_or_none()
    locale = await user_locale(db, user_id)
    if not material:
        material = Material(
            user_id=user_id,
            title=t("默认资料", locale),
            file_type="text",
            content=t("系统自动创建的默认资料，用于承载未分类错题。", locale),
        )
        db.add(material)
        await db.flush()
        if settings.KNOWLEDGE_V2_ENABLED:
            await register_material_source(db, user_id=int(user_id), material_id=int(material.id))

    chapter = Chapter(
        material_id=material.id,
        title=t("未分类", locale),
        content=t("系统自动创建章节", locale),
        order_index=0,
    )
    db.add(chapter)
    await db.flush()
    return chapter.id


def _to_item(wq: WrongQuestion, locale: str = 'zh-CN') -> dict:
    q = wq.__dict__.get("question")
    chapter = q.__dict__.get("chapter") if q else None
    chapter_title = chapter.title if chapter else t("未分类",locale)
    return {
        "id": wq.id,
        "question_id": wq.question_id,
        "content": q.content if q else "",
        "question_type": q.question_type if q else None,
        "answer": q.answer if q else None,
        "explanation": q.explanation if q else None,
        "difficulty": q.difficulty if q else None,
        "chapter_id": q.chapter_id if q else None,
        "chapter_title": chapter_title,
        "wrong_count": wq.wrong_count,
        "mastery_status": wq.mastery_status,
        "review_count": wq.review_count,
        "knowledge_point": wq.knowledge_point,
        "error_type": wq.error_type,
        "tags": wq.tags,
        "tags_source": wq.tags_source or "auto",
        "ai_classified_at": to_utc_iso(wq.ai_classified_at) if wq.ai_classified_at else None,
        "concept_id": wq.concept_id,
        "recall_difficulty": wq.recall_difficulty,
        "mastery_score": wq.mastery_score,
        "next_review_at": to_utc_iso(wq.next_review_at) if wq.next_review_at else None,
        "last_wrong_at": to_utc_iso(wq.last_wrong_at) if wq.last_wrong_at else None,
        "created_at": to_utc_iso(wq.created_at) if wq.created_at else None,
        "source_conversation_id": wq.source_conversation_id,
        "evidence_message_ids": list(wq.evidence_message_ids or []),
        "retracted_at": to_utc_iso(wq.retracted_at) if wq.retracted_at else None,
        "sync_version": wq.sync_version,
    }


def _with_question_and_chapter(query):
    return query.options(selectinload(WrongQuestion.question).selectinload(Question.chapter))


async def _get_wrong_question_for_response(
    db: AsyncSession,
    wrong_question_id: int,
    user_id: int,
) -> WrongQuestion | None:
    result = await db.execute(
        _with_question_and_chapter(
            select(WrongQuestion).where(
                WrongQuestion.id == wrong_question_id,
                WrongQuestion.user_id == user_id,
            )
        )
    )
    return result.scalar_one_or_none()


async def _ensure_user_chapter(db: AsyncSession, chapter_id: int, user_id: int) -> None:
    result = await db.execute(
        select(Chapter)
        .join(Material, Chapter.material_id == Material.id)
        .where(Chapter.id == chapter_id, Material.user_id == user_id)
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="章节不存在")


def _calc_mastery_score(
    quality: int,
    recall_difficulty: Optional[str],
    review_count: int,
    interval_days: int,
) -> float:
    """
    综合掌握度评分（0-100）。

    公式：
      base = recall_difficulty 映射基础分（easy=80, hard=50, forgot=10）
      quality_bonus = quality / 5 × 20（SM-2 质量加成，最高 20 分）
      repetition_bonus = min(review_count, 5) × 2（复习次数加成，最高 10 分）
      interval_bonus = min(interval_days, 30) / 30 × 10（间隔越长说明记忆越牢，最高 10 分）
      score = base + quality_bonus + repetition_bonus + interval_bonus
    """
    difficulty_base = {"easy": 70, "hard": 40, "forgot": 5}
    base = difficulty_base.get(recall_difficulty or "", 30)
    quality_bonus = (quality / 5.0) * 20.0
    repetition_bonus = min(review_count, 5) * 2.0
    interval_bonus = min(interval_days, 30) / 30.0 * 10.0
    return round(min(100.0, max(0.0, base + quality_bonus + repetition_bonus + interval_bonus)), 1)


@router.get("")
async def list_wrong_questions(
    mastery_status: Optional[str] = None,
    due_only: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    after_id: Optional[int] = Query(None, ge=0),
):
    # 在 SQL 层直接过滤，避免加载全部数据到内存
    query = _with_question_and_chapter(select(WrongQuestion)).where(
        WrongQuestion.user_id == current_user.id,
        WrongQuestion.retracted_at.is_(None),
    )
    if mastery_status:
        query = query.where(WrongQuestion.mastery_status == mastery_status)
    if due_only:
        now = utc_now_db()
        query = query.where(
            WrongQuestion.next_review_at.isnot(None),
            WrongQuestion.next_review_at <= now,
        )
    if isinstance(after_id, int):
        query = query.where(WrongQuestion.id > after_id).order_by(WrongQuestion.id.asc()).limit(limit)
    else:
        query = query.order_by(WrongQuestion.last_wrong_at.desc().nullslast(), WrongQuestion.id.desc()).offset(skip).limit(limit)
    result = await db.execute(query)
    items = result.scalars().all()
    locale = await user_locale(db,int(current_user.id))
    return [_to_item(i, locale) for i in items]


@router.post("")
async def create_wrong_question(
    body: WrongQuestionCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="POST", path="/api/wrong-questions", body=body.dict(),
    )
    if operation.replay is not None:
        return operation.replay
    chapter_id = body.chapter_id or await _ensure_default_chapter(db, user_id=current_user.id)
    await _ensure_user_chapter(db, chapter_id, current_user.id)

    question = Question(
        user_id=current_user.id,
        chapter_id=chapter_id,
        question_type=body.question_type,
        content=body.content,
        answer=body.answer,
        explanation=body.explanation,
        difficulty=body.difficulty or 2,
    )
    db.add(question)
    await db.flush()

    now = utc_now_db()
    first_review_at = now + timedelta(days=1)
    manual_kp = (body.knowledge_point or "").strip()[:100] or None
    manual_error_type = normalize_error_type(body.error_type)
    manual_tags = join_tags([body.tags]) if body.tags else None
    has_manual_classification = bool(manual_kp or manual_error_type or manual_tags)
    wrong = WrongQuestion(
        user_id=current_user.id,
        question_id=question.id,
        first_wrong_at=now,
        last_wrong_at=now,
        wrong_count=1,
        mastery_status="not_mastered",
        next_review_at=first_review_at,
        review_count=0,
        knowledge_point=manual_kp,
        error_type=manual_error_type,
        tags=manual_tags,
        tags_source="manual" if has_manual_classification else "auto",
        recall_difficulty="forgot",
        mastery_score=0.0,
    )
    db.add(wrong)
    await db.flush()

    if body.knowledge_point and body.knowledge_point.strip():
        concept = await upsert_concept(
            db, int(current_user.id), body.knowledge_point,
            source="wrong_question", review_status="confirmed",
        )
        if concept is not None:
            wrong.concept_id = int(concept.id)
            await link_concept(
                db, int(current_user.id), int(concept.id), "wrong_question", int(wrong.id), link_type="tests",
            )
            await link_concept(
                db, int(current_user.id), int(concept.id), "chapter", int(chapter_id), link_type="tests",
            )
            await record_concept_source_evidence(
                db, int(current_user.id), int(concept.id), source_type="wrong_question",
                source_id=int(wrong.id), excerpt=body.content[:280], confidence=1.0,
                review_status="confirmed",
            )

    await ensure_review_schedule(db, user_id=current_user.id, item_type="question", item_id=wrong.id,
        scheduled_date=first_review_at, interval_days=1, ease_factor=250, repetitions=0, status="pending")

    await db.refresh(wrong)
    created_result = await db.execute(
        select(WrongQuestion)
        .options(selectinload(WrongQuestion.question).selectinload(Question.chapter))
        .where(WrongQuestion.id == wrong.id, WrongQuestion.user_id == current_user.id)
    )
    wrong_item = created_result.scalar_one_or_none() or wrong

    # 记录学习事件：新增错题
    try:
        tracker = EventTracker(db, user_id=current_user.id)
        tracked_event = await tracker.track(
            event_type=EventType.QUESTION_WRONG,
            category="practice",
            event_data={
                "wrong_question_id": wrong.id,
                "question_type": body.question_type,
                "chapter_id": chapter_id,
                "concept_id": wrong.concept_id,
            },
        )
        if wrong.concept_id is not None:
            await record_evidence(
                db, int(current_user.id), int(wrong.concept_id), "answer", score=0.0,
                reliability=1.0, source_event_id=int(tracked_event.id),
                source_type="wrong_question", source_id=int(wrong.id), dimension="recall",
                observed_at=now, payload={"wrong_question_id": int(wrong.id), "error_type": "答题错误"},
            )
    except Exception:
        pass  # 事件追踪不影响主流程

    saved = await _get_wrong_question_for_response(db, wrong.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    item = _to_item(saved, await user_locale(db,int(current_user.id)))
    await complete_idempotent_operation(db, operation, item)
    if not has_manual_classification:
        schedule_wrong_question_auto_tag(int(wrong.id), int(current_user.id))
    return item


@router.put("/{wrong_question_id}")
async def update_wrong_question(
    wrong_question_id: int,
    body: WrongQuestionUpdate,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="PUT", path=f"/api/wrong-questions/{wrong_question_id}", body=body.dict(exclude_unset=True), if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    result = await db.execute(
        _with_question_and_chapter(
            select(WrongQuestion).where(
                WrongQuestion.id == wrong_question_id,
                WrongQuestion.user_id == current_user.id,
            )
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="错题不存在")
    require_matching_version(item.sync_version, if_match)

    if body.mastery_status is not None:
        item.mastery_status = body.mastery_status
    if body.next_review_at is not None:
        item.next_review_at = to_db_utc(body.next_review_at)
    if body.increment_review_count:
        item.review_count = (item.review_count or 0) + 1
    if body.recall_difficulty and body.recall_difficulty in ("easy", "hard", "forgot"):
        item.recall_difficulty = body.recall_difficulty

    updates = body.dict(exclude_unset=True)
    classification_changed = False
    if "knowledge_point" in updates:
        next_kp = (body.knowledge_point or "").strip()[:100] or None
        if next_kp != item.knowledge_point:
            item.knowledge_point = next_kp
            classification_changed = True
            if next_kp:
                concept = await upsert_concept(
                    db, int(current_user.id), next_kp,
                    source="wrong_question", review_status="confirmed",
                )
                if concept is not None:
                    item.concept_id = int(concept.id)
                    await link_concept(
                        db, int(current_user.id), int(concept.id), "wrong_question", int(item.id), link_type="tests",
                    )
    if "error_type" in updates:
        next_err = normalize_error_type(body.error_type)
        if next_err != item.error_type:
            item.error_type = next_err
            classification_changed = True
    if "tags" in updates:
        next_tags = join_tags([body.tags]) if body.tags else None
        if next_tags != item.tags:
            item.tags = next_tags
            classification_changed = True
    if classification_changed:
        item.tags_source = "manual"

    await flush_sync_mutation(db)
    saved = await _get_wrong_question_for_response(db, item.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    response = _to_item(saved, await user_locale(db,int(current_user.id)))
    await complete_idempotent_operation(db, operation, response)
    return response


@router.post("/auto-tag-unclassified")
async def auto_tag_unclassified_wrong_questions(
    limit: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await backfill_unclassified_wrong_questions(db, int(current_user.id), limit=limit)
    await flush_sync_mutation(db)
    locale = await user_locale(db, int(current_user.id))
    refreshed = []
    for row in result["items"]:
        saved = await _get_wrong_question_for_response(db, int(row.id), int(current_user.id))
        if saved is not None:
            refreshed.append(_to_item(saved, locale))
    return {
        "processed": result["processed"],
        "updated": result["updated"],
        "items": refreshed,
    }


@router.post("/{wrong_question_id}/auto-tag")
async def auto_tag_single_wrong_question(
    wrong_question_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    item = await _get_wrong_question_for_response(db, wrong_question_id, int(current_user.id))
    if item is None:
        raise HTTPException(status_code=404, detail="错题不存在")
    await classify_wrong_question(db, int(current_user.id), item, force=True, allow_llm=True)
    await flush_sync_mutation(db)
    saved = await _get_wrong_question_for_response(db, int(item.id), int(current_user.id))
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    return _to_item(saved, await user_locale(db, int(current_user.id)))


@router.post("/{wrong_question_id}/review")
async def review_wrong_question(
    wrong_question_id: int,
    body: WrongQuestionReview,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await reserve_review_attempt(db, int(current_user.id), f"/api/wrong-questions/{wrong_question_id}/review", body)
    if operation.replay is not None:
        return operation.replay
    if body.quality < 0 or body.quality > 5:
        raise HTTPException(status_code=400, detail="quality 必须在 0-5")

    result = await db.execute(
        select(WrongQuestion).execution_options(populate_existing=True)
        .options(selectinload(WrongQuestion.question).selectinload(Question.chapter))
        .where(
            WrongQuestion.id == wrong_question_id,
            WrongQuestion.user_id == current_user.id,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="错题不存在")

    # Reuse the same FSRS-first scheduler as the review center.
    from app.routers.review import _calc_mastery_status

    # 查找或创建关联的 ReviewSchedule
    review_result = await db.execute(
        select(ReviewSchedule).execution_options(populate_existing=True).where(
            ReviewSchedule.item_type == "question",
            ReviewSchedule.item_id == item.id,
            ReviewSchedule.user_id == current_user.id,
        )
    )
    review_task = review_result.scalar_one_or_none()

    now = utc_now_db()
    if review_task is None:
        review_task, _ = await ensure_review_schedule(db,
            user_id=current_user.id,
            item_type="question",
            item_id=item.id,
            scheduled_date=now,
            interval_days=1,
            ease_factor=250,
            repetitions=0,
            status="pending",
        )
        await db.flush()
    scheduled_for = review_task.scheduled_date or now
    schedule = apply_review(review_task, body.quality, now, "scheduled_date")
    days = int(schedule.interval_days)
    next_review_at = schedule.due_at

    # 更新错题本
    mastery_status_before = item.mastery_status
    item.review_count = (item.review_count or 0) + 1
    item.mastery_status = _calc_mastery_status(body.quality)
    item.next_review_at = next_review_at

    # 更新回忆难度标签 + 掌握度评分
    if body.recall_difficulty and body.recall_difficulty in ("easy", "hard", "forgot"):
        item.recall_difficulty = body.recall_difficulty
    item.mastery_score = _calc_mastery_score(
        quality=body.quality,
        recall_difficulty=body.recall_difficulty or getattr(item, "recall_difficulty", None),
        review_count=item.review_count or 1,
        interval_days=days,
    )

    # 同步更新 ReviewSchedule（保持一致性）
    review_task.completed_at = now
    review_task.status = "pending"

    await db.flush()

    await record_review_completed_event(
        db, int(current_user.id), entity_type="review_schedule", entity_id=int(review_task.id),
        scheduled_for=scheduled_for, source="wrong_questions_router", quality=body.quality,
        user_answer=body.user_answer,
        item_type="question", item_id=int(item.id), next_due_at=next_review_at,
        scheduler=schedule.algorithm, concept_id=item.concept_id, occurred_at=now,
    )
    await record_review_scheduled_event(
        db, int(current_user.id), entity_type="review_schedule", entity_id=int(review_task.id),
        due_at=next_review_at, source="wrong_questions_router", item_type="question",
        item_id=int(item.id), reason="review_completed", occurred_at=now,
    )

    # 记录学习事件：复习答题
    tracker = EventTracker(db, user_id=current_user.id)
    event_type = EventType.QUESTION_CORRECT if body.quality >= 4 else (
        EventType.QUESTION_ANSWERED if body.quality >= 2 else EventType.QUESTION_WRONG
    )
    tracked_event = await tracker.track(
        event_type=event_type,
        category="review",
        dedupe_key=f"review.attempt:{body.attempt_id}",
        event_data={
            "wrong_question_id": wrong_question_id,
            "quality": body.quality,
            "new_interval_days": days,
            "mastery_status": item.mastery_status,
            "concept_id": item.concept_id,
        },
    )
    if item.concept_id is not None:
        await record_review_result_evidence(
            db, int(current_user.id), target_type="wrong_question", target_id=int(item.id),
            quality=body.quality, source_event_id=int(tracked_event.id), observed_at=now,
            next_review_at=next_review_at, concept_id=int(item.concept_id),
        )

    saved = await _get_wrong_question_for_response(db, item.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    response = _to_item(saved, await user_locale(db,int(current_user.id)))
    response.update(
        next_review_at=to_utc_iso(next_review_at),
        mastery_status_before=mastery_status_before,
        mastery_status_after=item.mastery_status,
    )
    return await finish_review_attempt(db, operation, response)


@router.delete("/{wrong_question_id}")
async def delete_wrong_question(
    wrong_question_id: int,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="DELETE", path=f"/api/wrong-questions/{wrong_question_id}", body={}, if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    result = await db.execute(
        select(WrongQuestion)
        .options(selectinload(WrongQuestion.question).selectinload(Question.chapter))
        .where(
            WrongQuestion.id == wrong_question_id,
            WrongQuestion.user_id == current_user.id,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="错题不存在")
    require_matching_version(item.sync_version, if_match)

    # 级联删除关联的 ReviewSchedule（复习中心的复习任务）
    from sqlalchemy import delete
    await db.execute(
        delete(ReviewSchedule).where(
            ReviewSchedule.item_type == "question",
            ReviewSchedule.item_id == item.id,
            ReviewSchedule.user_id == current_user.id,
        )
    )
    await db.execute(
        delete(ConceptSourceEvidence).where(
            ConceptSourceEvidence.user_id == int(current_user.id),
            ConceptSourceEvidence.source_type == "wrong_question",
            ConceptSourceEvidence.source_id == int(item.id),
        )
    )
    await db.execute(
        delete(ConceptLink).where(
            ConceptLink.user_id == int(current_user.id),
            ConceptLink.target_type == "wrong_question",
            ConceptLink.target_id == int(item.id),
        )
    )

    await db.delete(item)
    await flush_sync_mutation(db)
    response = {"ok": True}
    await complete_idempotent_operation(db, operation, response)
    return response


class WrongQuestionRetractRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=240)


@router.post("/{wrong_question_id}/retract")
async def retract_wrong_question(
    wrong_question_id: int,
    body: Optional[WrongQuestionRetractRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """将误判错题移出错题本与复习队列，并保留撤回标记防止后续重复沉淀。"""
    item = await _get_wrong_question_for_response(db, wrong_question_id, int(current_user.id))
    if not item:
        raise HTTPException(status_code=404, detail="错题不存在")
    if item.retracted_at is None:
        item.retracted_at = utc_now_db()
        schedules = list(
            (
                await db.scalars(
                    select(ReviewSchedule).where(
                        ReviewSchedule.user_id == current_user.id,
                        ReviewSchedule.item_type == "question",
                        ReviewSchedule.item_id == item.id,
                        ReviewSchedule.is_archived.is_(False),
                    )
                )
            ).all()
        )
        for sched in schedules:
            sched.is_archived = True
            sched.status = "skipped"
        await flush_sync_mutation(db)
        await db.refresh(item)
    locale = await user_locale(db, int(current_user.id))
    return {"ok": True, "wrong_question": _to_item(item, locale)}
