"""错题本与复习中心路由"""
import csv
from datetime import datetime, timedelta
import io
from typing import Any, List, Literal, Optional, Sequence

from uuid import UUID
from app.services.review_attempts import reserve_review_attempt, finish_review_attempt, replay_review_attempt
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import load_only, selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.material import Material, Chapter
from app.config import settings
from app.services.knowledge_source_service import register_material_source
from app.models.concept import ConceptLink, ConceptSourceEvidence
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import EventType, LearningEvent
from app.models.question import Question, WrongQuestion, ReviewSchedule
from app.auth import get_current_user
from app.models.user import User
from app.services.event_tracker import EventTracker
from app.i18n import t, user_locale
from app.services.concept_service import link_concept, record_concept_source_evidence, upsert_concept
from app.services.learner_model_service import counts_as_ability, record_evidence
from app.services.open_learning_evidence import (
    ConsolidationStage,
    OpenOutcome,
    WrongQuestionMetrics,
    WrongQuestionProgress,
    WrongQuestionProgressInput,
    compute_wrong_question_metrics,
    derive_wrong_question_progress,
)
from app.services.projection_outbox_service import process_event_projection
from app.services.review_lineage_service import apply_recall_rating
from app.services.review_auto_tag_service import (
    backfill_unclassified_wrong_questions,
    classify_wrong_question,
    join_tags,
    normalize_error_type,
    schedule_wrong_question_auto_tag,
)
from app.services.learning_event_service import (
    record_learning_event,
    record_review_completed_event,
    record_review_scheduled_event,
)
from app.services.review_schedule_identity import ensure_review_schedule
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation, flush_sync_mutation, require_matching_version
from app.utils.utc import UTC, to_db_utc, to_utc, to_utc_iso, utc_now_db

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
    used_hint: bool | None = None
    answer_revealed_before_attempt: bool | None = None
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


_PROGRESS_EVENT_TYPES: tuple[str, ...] = (
    "review.completed",
    "review_complete",
    "practice.answered",
    "practice.explanation",
    "l1.evaluated",
    "outcome.objective_assessed",
    "wrong_question.manual_status_updated",
    "wrong_question.verified",
    "practice.revoked",
    "review.revoked",
    "evidence.revoked",
)

_REVOCATION_EVENT_TYPES: frozenset[str] = frozenset(
    {"practice.revoked", "review.revoked", "evidence.revoked"}
)

_REVIEW_EVENT_TYPES: frozenset[str] = frozenset({"review.completed", "review_complete"})
_L1_EVENT_TYPES: frozenset[str] = frozenset({"practice.answered", "practice.explanation", "l1.evaluated"})
_VERIFIED_OUTCOME_VALUES: frozenset[str] = frozenset({"verified_correct", "verified_incorrect"})
_OBJECTIVE_SOURCES = frozenset({"first_party_outcome", "outcome_retest", "retest_grader", "output_evaluation", "retest"})

VALID_CONSOLIDATION_STAGES: tuple[ConsolidationStage, ...] = (
    "unpracticed",
    "practiced",
    "consolidating",
    "awaiting_verification",
    "verified_passed",
    "needs_recheck",
)


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=UTC)
    return to_utc(dt)


def _event_wrong_question_id(ev: LearningEvent, data: dict[str, Any]) -> int | None:
    direct = _safe_int(ev.wrong_question_id)
    if direct is not None:
        return direct
    in_data = _safe_int(data.get("wrong_question_id"))
    if in_data is not None:
        return in_data
    item_type = str(data.get("item_type") or data.get("target_type") or "").strip()
    if item_type in ("question", "wrong_question"):
        return _safe_int(data.get("item_id") if data.get("item_id") is not None else data.get("target_id"))
    return None


def _evidence_wrong_question_id(row: LearnerEvidence, payload: dict[str, Any]) -> int | None:
    in_payload = _safe_int(payload.get("wrong_question_id"))
    if in_payload is not None:
        return in_payload
    source_id = str(row.source_id or "").strip()
    for prefix in ("question:", "wrong_question:"):
        if source_id.startswith(prefix):
            return _safe_int(source_id[len(prefix):])
    return None


def _conflicts_with_independence(data: dict[str, Any]) -> bool:
    return (
        data.get("independent") is False or data.get("answer_revealed_before_attempt") is True
        or data.get("used_hint") is True or data.get("hint_used") is True
        or data.get("hint_exposure") not in (None, "none")
        or data.get("verification") in ("assisted", "unverified", "self_rated")
    )


def _independent_result(data: dict[str, Any]) -> bool:
    """Missing/unknown help status is not affirmative evidence of independence."""
    return (
        data.get("independent") is True and not _conflicts_with_independence(data)
        and (data.get("hint_exposure") == "none" or data.get("hint_used") is False or data.get("used_hint") is False)
    )


def _normalize_l1_outcome(raw: Any) -> OpenOutcome | None:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if val in ("covered", "correct"):
        return "covered"
    if val in ("partial", "partly_correct"):
        return "partial"
    if val in ("contradicted", "incorrect", "wrong"):
        return "contradicted"
    if val == "omitted":
        return "omitted"
    if val == "unknown":
        return "unknown"
    return None


def _fallback_progress(wq: WrongQuestion) -> WrongQuestionProgress:
    is_legacy_manual = wq.mastery_status in ("partial", "mastered")
    return derive_wrong_question_progress(
        WrongQuestionProgressInput(
            wrong_question_id=int(wq.id),
            practice_count=max(0, int(wq.review_count or 0)),
            manual_status=wq.mastery_status if is_legacy_manual else None,
            manual_source="user_manual" if is_legacy_manual else None,
            revoked=wq.retracted_at is not None,
        )
    )


def serialize_wrong_question_metrics(metrics: WrongQuestionMetrics) -> dict[str, Any]:
    """Serialize ``WrongQuestionMetrics`` to the canonical G2 D08 API payload."""
    return {
        "metric_version": metrics.metric_version,
        "total_wrong_questions": metrics.active_count,
        "active_count": metrics.active_count,
        "revoked_count": metrics.revoked_count,
        "legacy_marked_count": metrics.legacy_marked_count,
        "practiced_count": metrics.practiced_count,
        "verified_count": metrics.verified_count,
        "latest_verified_pass_count": metrics.latest_verified_pass_count,
        "legacy_marked_rate": metrics.legacy_marked_rate,
        "legacy_marked_rate_label": "标记比例",
        "practiced_rate": metrics.practiced_rate,
        "verified_coverage_rate": metrics.verified_coverage_rate,
        "latest_verified_pass_rate": metrics.latest_verified_pass_rate,
    }


async def load_wrong_question_progress_map(
    db: AsyncSession,
    user_id: int,
    items: Sequence[WrongQuestion],
) -> dict[int, WrongQuestionProgress]:
    """Batch-derive separated progress for wrong questions using traceable evidence only.

    Guarantees (G2 D08):
    - Practice count, L1 improvement, manual status mark, and L2 verification remain separate.
    - Only traceable question/wrong_question or canonical ``concept_id`` bindings apply;
      shared tags or raw ``knowledge_point`` strings NEVER batch-green other questions.
    - Revoked events/evidence are excluded cleanly on recomputation.
    """
    if not items:
        return {}

    uid = int(user_id)
    wq_list = list(items)
    wq_ids = {int(w.id) for w in wq_list}
    question_ids = {int(w.question_id) for w in wq_list if w.question_id is not None}
    concept_ids = {int(w.concept_id) for w in wq_list if w.concept_id is not None}
    wq_source_ids = {f"question:{wid}" for wid in wq_ids} | {f"wrong_question:{wid}" for wid in wq_ids}

    ev_rows = list(
        (
            await db.execute(
                select(LearningEvent)
                .where(
                    LearningEvent.user_id == uid,
                    LearningEvent.event_type.in_(_PROGRESS_EVENT_TYPES),
                )
                .options(
                    load_only(
                        LearningEvent.id,
                        LearningEvent.event_type,
                        LearningEvent.source,
                        LearningEvent.wrong_question_id,
                        LearningEvent.event_data,
                        LearningEvent.timestamp,
                    )
                )
                .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
            )
        ).scalars().all()
    )

    ev_filters = []
    if concept_ids:
        ev_filters.append(LearnerEvidence.concept_id.in_(concept_ids))
    if wq_source_ids:
        ev_filters.append(LearnerEvidence.source_id.in_(wq_source_ids))
    if question_ids:
        # First-party submissions bind the original question even for a wrong
        # question that has no concept link. Prefer that to a broader concept.
        ev_filters.append(LearnerEvidence.payload["question_ref"]["question_id"].as_integer().in_(question_ids))

    evidence_rows: list[LearnerEvidence] = []
    if ev_filters:
        evidence_rows = list(
            (
                await db.execute(
                    select(LearnerEvidence)
                    .where(
                        LearnerEvidence.user_id == uid,
                        or_(*ev_filters),
                    )
                    .options(
                        load_only(
                            LearnerEvidence.id,
                            LearnerEvidence.concept_id,
                            LearnerEvidence.evidence_type,
                            LearnerEvidence.evidence_category,
                            LearnerEvidence.score,
                            LearnerEvidence.reliability,
                            LearnerEvidence.source_event_id,
                            LearnerEvidence.source_type,
                            LearnerEvidence.source_id,
                            LearnerEvidence.observed_at,
                            LearnerEvidence.payload,
                        )
                    )
                    .order_by(LearnerEvidence.observed_at.asc(), LearnerEvidence.id.asc())
                )
            ).scalars().all()
        )

    # Check any referenced source_event_id not already in ev_rows for revocation flags.
    loaded_events = {int(ev.id): ev for ev in ev_rows}
    missing_source_event_ids = {
        int(row.source_event_id)
        for row in evidence_rows
        if row.source_event_id is not None and int(row.source_event_id) not in loaded_events
    }
    extra_events: list[LearningEvent] = []
    if missing_source_event_ids:
        extra_events = list(
            (
                await db.execute(
                    select(LearningEvent)
                    .where(
                        LearningEvent.user_id == uid,
                        LearningEvent.id.in_(missing_source_event_ids),
                    )
                    .options(
                        load_only(
                            LearningEvent.id,
                            LearningEvent.event_type,
                            LearningEvent.source,
                            LearningEvent.wrong_question_id,
                            LearningEvent.event_data,
                            LearningEvent.timestamp,
                        )
                    )
                )
            ).scalars().all()
        )

    loaded_events.update((int(ev.id), ev) for ev in extra_events)
    # 1. Collect revocations and event -> attempt_id mapping for cross-table dedupe.
    revoked_event_ids: set[int] = set()
    revoked_evidence_ids: set[int] = set()
    revoked_attempt_ids: set[str] = set()
    event_attempt_id: dict[int, str] = {}

    for ev in (*ev_rows, *extra_events):
        data = ev.event_data if isinstance(ev.event_data, dict) else {}
        att = str(data.get("attempt_id") or "").strip()
        if att:
            event_attempt_id[int(ev.id)] = att
        if ev.event_type in _REVOCATION_EVENT_TYPES:
            ref_ev = _safe_int(data.get("event_id"))
            if ref_ev is not None:
                revoked_event_ids.add(ref_ev)
            ref_le = _safe_int(data.get("evidence_id"))
            if ref_le is not None:
                revoked_evidence_ids.add(ref_le)
            if att:
                revoked_attempt_ids.add(att)
        if data.get("revoked") is True or data.get("retracted") is True:
            revoked_event_ids.add(int(ev.id))
            if att:
                revoked_attempt_ids.add(att)

    for row in evidence_rows:
        payload = row.payload if isinstance(row.payload, dict) else {}
        att = str(payload.get("attempt_id") or "").strip()
        if row.id in revoked_evidence_ids or payload.get("revoked") is True or payload.get("retracted") is True:
            revoked_evidence_ids.add(int(row.id))
            if row.source_event_id is not None:
                revoked_event_ids.add(int(row.source_event_id))
            if att:
                revoked_attempt_ids.add(att)

    # 2. Index events & evidence by traceable keys (wq_id, question_id, concept_id).
    manual_event_by_wq: dict[int, tuple[datetime, int, str]] = {}
    review_active_by_wq: dict[int, set[tuple[str, Any]]] = {}
    review_revoked_by_wq: dict[int, set[tuple[str, Any]]] = {}
    direct_practice_by_wq: dict[int, set[tuple[str, Any]]] = {}
    direct_practice_by_q: dict[int, set[tuple[str, Any]]] = {}

    # L1 records: (sort_key, dedupe_key, outcome, l1_improved, explained_steps)
    L1Tuple = tuple[tuple[int, datetime, int], tuple[str, Any], OpenOutcome | None, bool, bool]
    l1_by_wq: dict[int, list[L1Tuple]] = {}
    l1_by_q: dict[int, list[L1Tuple]] = {}
    l1_by_concept: dict[int, list[L1Tuple]] = {}

    # L2 records: (sort_key, dedupe_key, outcome_str)
    L2Tuple = tuple[tuple[datetime, int, int], tuple[str, Any], Literal["passed", "failed"]]
    l2_by_wq: dict[int, list[L2Tuple]] = {}
    l2_by_q: dict[int, list[L2Tuple]] = {}
    l2_by_concept: dict[int, list[L2Tuple]] = {}

    for ev in ev_rows:
        if ev.event_type in _REVOCATION_EVENT_TYPES:
            continue
        data = ev.event_data if isinstance(ev.event_data, dict) else {}
        ev_id = int(ev.id)
        ev_ts = _safe_utc(ev.timestamp)
        att = str(data.get("attempt_id") or "").strip()
        ev_dedupe: tuple[str, Any] = ("attempt", att) if att else ("event", ev_id)
        is_revoked = ev_id in revoked_event_ids or (bool(att) and att in revoked_attempt_ids)

        ev_wq_id = _event_wrong_question_id(ev, data)
        ev_q_id = _safe_int(data.get("question_id"))
        ev_concept_id = _safe_int(data.get("concept_id"))

        if ev.event_type == "wrong_question.manual_status_updated":
            if not is_revoked and ev_wq_id is not None and ev_wq_id in wq_ids:
                src = str(data.get("manual_source") or ev.source or "user_manual").strip() or "user_manual"
                prev = manual_event_by_wq.get(ev_wq_id)
                if prev is None or (ev_ts, ev_id) >= (prev[0], prev[1]):
                    manual_event_by_wq[ev_wq_id] = (ev_ts, ev_id, src)
            continue

        if ev.event_type in _REVIEW_EVENT_TYPES:
            if ev_wq_id is not None and ev_wq_id in wq_ids:
                if is_revoked:
                    review_revoked_by_wq.setdefault(ev_wq_id, set()).add(ev_dedupe)
                else:
                    review_active_by_wq.setdefault(ev_wq_id, set()).add(ev_dedupe)

        # Check traceable L2 independent verification on LearningEvent.
        verification = str(data.get("verification") or "").strip()
        verified_review = (
            ev.event_type in _REVIEW_EVENT_TYPES and ev.source in ("review_router", "wrong_questions_router")
            and data.get("used_hint") is False and data.get("answer_revealed_before_attempt") is False
            and bool(str(data.get("user_answer") or "").strip())
            and not _conflicts_with_independence(data)
        )
        verified_objective = (
            ev.event_type in ("wrong_question.verified", "outcome.objective_assessed")
            and ev.source in _OBJECTIVE_SOURCES and _independent_result(data)
        )
        l2_outcome: Literal["passed", "failed"] | None = None
        if not is_revoked and (verified_review or verified_objective):
            if verification in _VERIFIED_OUTCOME_VALUES:
                l2_outcome = "passed" if verification == "verified_correct" else "failed"
            elif verified_objective and not verification:
                if isinstance(data.get("passed"), bool):
                    l2_outcome = "passed" if data["passed"] else "failed"
                elif data.get("score") in (0, 100):
                    l2_outcome = "passed" if int(data["score"]) == 100 else "failed"

        if l2_outcome is not None:
            l2_entry: L2Tuple = ((ev_ts, ev_id, 0), ev_dedupe, l2_outcome)
            if ev_wq_id is not None:
                l2_by_wq.setdefault(ev_wq_id, []).append(l2_entry)
            elif ev_q_id is not None:
                l2_by_q.setdefault(ev_q_id, []).append(l2_entry)
            elif ev_concept_id is not None:
                l2_by_concept.setdefault(ev_concept_id, []).append(l2_entry)
            continue

        # Check L1 open-learning evidence & direct non-L1 question practice.
        if ev.event_type in _L1_EVENT_TYPES and not is_revoked:
            source_str = str(ev.source or "")
            assess_src = str(data.get("assessment_source") or "")
            source_type_str = str(data.get("source_type") or "")
            coach_feedback = source_str in ("coach_chat", "coach_practice_feedback") or assess_src == "coach_ai"
            if data.get("durable_diagnostic_allowed") is False or (
                coach_feedback and data.get("durable_diagnostic_allowed") is not True
            ):
                continue
            is_open_l1_only = (
                coach_feedback
                or source_type_str == "l1_open"
                or assess_src in ("chapter_quiz_ai", "l1_open")
            )
            if not is_open_l1_only:
                if ev_wq_id is not None:
                    direct_practice_by_wq.setdefault(ev_wq_id, set()).add(ev_dedupe)
                elif ev_q_id is not None:
                    direct_practice_by_q.setdefault(ev_q_id, set()).add(ev_dedupe)

            turn_seq = _safe_int(data.get("turn_seq")) or 0
            sort_key = (turn_seq, ev_ts, ev_id)

            # Handle multi-item chapter_quiz payload when no top-level outcome is present.
            quiz_items = data.get("items")
            if isinstance(quiz_items, list) and ev_wq_id is None and ev_q_id is None and ev_concept_id is None:
                for idx, sub in enumerate(quiz_items):
                    if not isinstance(sub, dict):
                        continue
                    sub_cid = _safe_int(sub.get("concept_id"))
                    if sub_cid is None or sub_cid not in concept_ids:
                        continue
                    sub_outcome = _normalize_l1_outcome(sub.get("verdict") or sub.get("outcome"))
                    if sub_outcome is None:
                        continue
                    sub_explained = sub_outcome == "covered"
                    sub_improved = sub_outcome in ("covered", "partial")
                    l1_by_concept.setdefault(sub_cid, []).append(
                        (sort_key, ("event_item", ev_id, idx), sub_outcome, sub_improved, sub_explained)
                    )
                continue

            outcome = _normalize_l1_outcome(
                data.get("l1_latest_outcome")
                or data.get("l1_outcome")
                or data.get("overall_outcome")
                or data.get("outcome")
                or data.get("verdict")
            )
            explicit_explained = data.get("l1_recent_explained_steps")
            if explicit_explained is None:
                explicit_explained = data.get("explained_steps")
            if explicit_explained is None:
                explicit_explained = data.get("explained_key_steps")
            explained_steps = (
                bool(explicit_explained) if isinstance(explicit_explained, bool) else (outcome == "covered")
            )
            explicit_improved = data.get("l1_improved")
            l1_improved = (
                bool(explicit_improved)
                if isinstance(explicit_improved, bool)
                else (explained_steps or outcome in ("covered", "partial"))
            )
            if outcome is not None or l1_improved or explained_steps:
                l1_entry: L1Tuple = (sort_key, ev_dedupe, outcome, l1_improved, explained_steps)
                if ev_wq_id is not None:
                    l1_by_wq.setdefault(ev_wq_id, []).append(l1_entry)
                elif ev_q_id is not None:
                    l1_by_q.setdefault(ev_q_id, []).append(l1_entry)
                elif ev_concept_id is not None:
                    l1_by_concept.setdefault(ev_concept_id, []).append(l1_entry)

    # 3. Scan LearnerEvidence for traceable L2 verified records.
    for row in evidence_rows:
        row_id = int(row.id)
        if row_id in revoked_evidence_ids:
            continue
        src_ev_id = int(row.source_event_id) if row.source_event_id is not None else None
        if src_ev_id is not None and (src_ev_id in revoked_event_ids or src_ev_id not in loaded_events):
            continue
        payload = row.payload if isinstance(row.payload, dict) else {}
        att = str(payload.get("attempt_id") or "").strip() or (
            event_attempt_id.get(src_ev_id, "") if src_ev_id is not None else ""
        )
        if att and att in revoked_attempt_ids:
            continue
        # Reviews were handled above from the canonical event, including its
        # answer and reveal flags. A projection cannot override those checks.
        if row.source_type not in _OBJECTIVE_SOURCES or not counts_as_ability(row) or not _independent_result(payload):
            continue
        source_event = loaded_events.get(src_ev_id)
        if source_event is None and not row.source_id:
            continue
        source_data = (source_event.event_data or {}) if source_event else {}
        if source_event is not None and (
            source_event.source not in _OBJECTIVE_SOURCES or _conflicts_with_independence(source_data)
        ):
            continue

        verification = str(payload.get("verification") or "").strip()
        if verification not in _VERIFIED_OUTCOME_VALUES and (
            verification or row.evidence_category != "direct" or row.score is None
        ):
            continue

        if verification == "verified_correct":
            le_outcome: Literal["passed", "failed"] = "passed"
        elif verification == "verified_incorrect":
            le_outcome = "failed"
        else:
            le_outcome = "passed" if float(row.score or 0.0) >= 0.8 else "failed"

        le_dedupe: tuple[str, Any] = (
            ("attempt", att)
            if att
            else (("event", src_ev_id) if src_ev_id is not None else ("evidence", row_id))
        )
        le_entry: L2Tuple = ((_safe_utc(row.observed_at), src_ev_id or 0, row_id), le_dedupe, le_outcome)

        le_wq_id = _evidence_wrong_question_id(row, payload)
        question_ref = payload.get("question_ref")
        le_q_id = _safe_int(question_ref.get("question_id")) if isinstance(question_ref, dict) else None
        if source_event is not None:
            le_wq_id = le_wq_id or _event_wrong_question_id(source_event, source_data)
            le_q_id = le_q_id or _safe_int(source_data.get("question_id"))
        if le_wq_id is not None:
            l2_by_wq.setdefault(le_wq_id, []).append(le_entry)
        elif le_q_id is not None:
            l2_by_q.setdefault(le_q_id, []).append(le_entry)
        elif row.concept_id is not None:
            l2_by_concept.setdefault(int(row.concept_id), []).append(le_entry)

    # 4. Derive WrongQuestionProgress for each wrong question using pure domain kernel.
    progress_map: dict[int, WrongQuestionProgress] = {}
    for wq in wq_list:
        wid = int(wq.id)
        qid = _safe_int(wq.question_id)
        cid = _safe_int(wq.concept_id)

        # Practice count: non-revoked reviews/practice on THIS wrong question only.
        active_reviews = len(review_active_by_wq.get(wid, set()))
        revoked_reviews = len(review_revoked_by_wq.get(wid, set()))
        direct_practices = len(
            direct_practice_by_wq.get(wid, set())
            | (direct_practice_by_q.get(qid, set()) if qid is not None else set())
        )
        effective_review_count = max(0, int(wq.review_count or 0) - revoked_reviews)
        practice_count = max(effective_review_count, active_reviews) + direct_practices

        # Manual status mark (strictly separated from verified progress).
        if wid in manual_event_by_wq:
            manual_status: str | None = wq.mastery_status
            manual_source: str | None = manual_event_by_wq[wid][2]
        elif wq.mastery_status in ("partial", "mastered"):
            manual_status = wq.mastery_status
            manual_source = "user_manual"
        else:
            manual_status = None
            manual_source = None

        # L1 open-learning evidence (deduped & ordered chronologically).
        raw_l1: list[L1Tuple] = []
        raw_l1.extend(l1_by_wq.get(wid, ()))
        if qid is not None:
            raw_l1.extend(l1_by_q.get(qid, ()))
        if cid is not None:
            raw_l1.extend(l1_by_concept.get(cid, ()))
        l1_deduped: dict[tuple[str, Any], L1Tuple] = {}
        for rec in raw_l1:
            existing = l1_deduped.get(rec[1])
            if existing is None or rec[0] >= existing[0]:
                l1_deduped[rec[1]] = rec
        ordered_l1 = sorted(l1_deduped.values(), key=lambda r: r[0])

        l1_latest_outcome: OpenOutcome | None = None
        l1_improved = False
        l1_recent_explained_steps = False
        if ordered_l1:
            latest_l1 = ordered_l1[-1]
            l1_latest_outcome = latest_l1[2]
            if l1_latest_outcome == "covered" or latest_l1[4]:
                l1_improved = True
                l1_recent_explained_steps = True
            elif l1_latest_outcome == "partial" or (latest_l1[3] and l1_latest_outcome != "contradicted"):
                l1_improved = True
                l1_recent_explained_steps = False

        # L2 independent verification (strictly traceable; deduped across Event + LearnerEvidence).
        raw_l2: list[L2Tuple] = []
        raw_l2.extend(l2_by_wq.get(wid, ()))
        if qid is not None:
            raw_l2.extend(l2_by_q.get(qid, ()))
        if cid is not None:
            raw_l2.extend(l2_by_concept.get(cid, ()))
        l2_deduped: dict[tuple[str, Any], L2Tuple] = {}
        for rec in raw_l2:
            existing = l2_deduped.get(rec[1])
            if existing is None or rec[0] >= existing[0]:
                l2_deduped[rec[1]] = rec
        ordered_l2 = sorted(l2_deduped.values(), key=lambda r: r[0])

        verified_attempts = len(ordered_l2)
        verified_pass_count = sum(1 for r in ordered_l2 if r[2] == "passed")
        latest_verified_outcome: Literal["passed", "failed", "none"] = (
            ordered_l2[-1][2] if ordered_l2 else "none"
        )

        progress_map[wid] = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=wid,
                practice_count=practice_count,
                l1_improved=l1_improved,
                l1_latest_outcome=l1_latest_outcome,
                l1_recent_explained_steps=l1_recent_explained_steps,
                manual_status=manual_status,
                manual_source=manual_source,
                verified_attempts=verified_attempts,
                verified_pass_count=verified_pass_count,
                latest_verified_outcome=latest_verified_outcome,
                revoked=wq.retracted_at is not None,
            )
        )

    return progress_map


async def compute_user_wrong_question_metrics(
    db: AsyncSession,
    user_id: int,
    wrongs: Sequence[WrongQuestion] | None = None,
) -> tuple[WrongQuestionMetrics, dict[int, WrongQuestionProgress]]:
    """Load wrong questions (if omitted), derive progress, and compute G2 D08 metrics."""
    if wrongs is None:
        wrongs = list(
            (
                await db.execute(
                    select(WrongQuestion)
                    .where(WrongQuestion.user_id == int(user_id))
                    .options(
                        load_only(
                            WrongQuestion.id,
                            WrongQuestion.question_id,
                            WrongQuestion.mastery_status,
                            WrongQuestion.review_count,
                            WrongQuestion.concept_id,
                            WrongQuestion.retracted_at,
                        )
                    )
                )
            ).scalars().all()
        )
    progress_map = await load_wrong_question_progress_map(db, int(user_id), wrongs)
    metrics = compute_wrong_question_metrics([progress_map[int(w.id)] for w in wrongs])
    return metrics, progress_map


def _to_item(
    wq: WrongQuestion,
    locale: str = "zh-CN",
    *,
    progress: WrongQuestionProgress | None = None,
) -> dict:
    q = wq.__dict__.get("question")
    chapter = q.__dict__.get("chapter") if q else None
    chapter_title = chapter.title if chapter else t("未分类", locale)
    derived = progress or _fallback_progress(wq)
    latest_verified_passed: bool | None = (
        True
        if derived.latest_verified_outcome == "passed"
        else (False if derived.latest_verified_outcome == "failed" else None)
    )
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
        "practice_count": derived.practice_count,
        "consolidation_stage": derived.consolidation_stage,
        "progress_summary": derived.summary_sentence,
        "verified_attempts": derived.verified_attempts,
        "verified_pass_count": derived.verified_pass_count,
        "latest_verified_outcome": derived.latest_verified_outcome,
        "latest_verified_passed": latest_verified_passed,
        "manual_status": derived.manual_status,
        "manual_source": derived.manual_source,
        "manual_status_is_not_verification": derived.manual_status_is_not_verification,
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


@router.get("")
async def list_wrong_questions(
    mastery_status: Optional[str] = None,
    consolidation_stage: Optional[str] = Query(None),
    due_only: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    after_id: Optional[int] = Query(None, ge=0),
):
    if consolidation_stage is not None and consolidation_stage not in VALID_CONSOLIDATION_STAGES:
        raise HTTPException(status_code=400, detail="不支持的巩固阶段筛选")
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
        query = query.where(WrongQuestion.id > after_id).order_by(WrongQuestion.id.asc())
        if consolidation_stage is None:
            query = query.limit(limit)
    else:
        query = query.order_by(WrongQuestion.last_wrong_at.desc().nullslast(), WrongQuestion.id.desc())
        if consolidation_stage is None:
            query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    items = list(result.scalars().all())
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), items)
    if consolidation_stage is not None:
        items = [i for i in items if progress_map[int(i.id)].consolidation_stage == consolidation_stage]
        if isinstance(after_id, int):
            items = items[:limit]
        else:
            items = items[skip : skip + limit]
    locale = await user_locale(db, int(current_user.id))
    return [_to_item(i, locale, progress=progress_map[int(i.id)]) for i in items]


@router.get("/summary")
async def get_wrong_questions_summary(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """汇总错题本的练习、巩固、手动标记与独立验证指标（与 /api/learning 口径一致）。"""
    all_wrongs = list(
        (
            await db.execute(
                select(WrongQuestion)
                .where(WrongQuestion.user_id == current_user.id)
                .options(
                    load_only(
                        WrongQuestion.id,
                        WrongQuestion.question_id,
                        WrongQuestion.mastery_status,
                        WrongQuestion.review_count,
                        WrongQuestion.concept_id,
                        WrongQuestion.retracted_at,
                    )
                )
            )
        ).scalars().all()
    )
    metrics, progress_map = await compute_user_wrong_question_metrics(
        db, int(current_user.id), all_wrongs
    )
    by_stage: dict[str, int] = {stage: 0 for stage in VALID_CONSOLIDATION_STAGES}
    by_mastery_status: dict[str, int] = {"not_mastered": 0, "partial": 0, "mastered": 0}
    for wq in all_wrongs:
        if wq.retracted_at is not None:
            continue
        stage = progress_map[int(wq.id)].consolidation_stage
        by_stage[stage] = by_stage.get(stage, 0) + 1
        st = wq.mastery_status if wq.mastery_status in by_mastery_status else "not_mastered"
        by_mastery_status[st] += 1
    metrics_payload = serialize_wrong_question_metrics(metrics)
    return {
        "total": metrics.active_count,
        "by_consolidation_stage": by_stage,
        "by_mastery_status": by_mastery_status,
        "wrong_question_metrics": metrics_payload,
        **metrics_payload,
    }


@router.get("/export")
async def export_wrong_questions(
    mastery_status: Optional[str] = None,
    consolidation_stage: Optional[str] = Query(None),
    due_only: bool = Query(False),
    format: Literal["json", "csv"] = Query("json"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """导出错题列表与分离后的进展指标，复用与列表/汇总一致的派生逻辑。"""
    if consolidation_stage is not None and consolidation_stage not in VALID_CONSOLIDATION_STAGES:
        raise HTTPException(status_code=400, detail="不支持的巩固阶段筛选")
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
    query = query.order_by(WrongQuestion.last_wrong_at.desc().nullslast(), WrongQuestion.id.desc())
    items = list((await db.execute(query)).scalars().all())
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), items)
    if consolidation_stage is not None:
        items = [i for i in items if progress_map[int(i.id)].consolidation_stage == consolidation_stage]
    locale = await user_locale(db, int(current_user.id))
    serialized = [_to_item(i, locale, progress=progress_map[int(i.id)]) for i in items]
    metrics = compute_wrong_question_metrics([progress_map[int(i.id)] for i in items])

    if format == "csv":
        buf = io.StringIO()
        columns = [
            "id",
            "question_id",
            "content",
            "knowledge_point",
            "error_type",
            "wrong_count",
            "practice_count",
            "consolidation_stage",
            "progress_summary",
            "verified_attempts",
            "verified_pass_count",
            "latest_verified_passed",
            "mastery_status",
            "manual_status",
            "manual_source",
        ]
        writer = csv.DictWriter(buf, fieldnames=columns)
        writer.writeheader()
        for row in serialized:
            writer.writerow({col: row.get(col) for col in columns})
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="wrong-questions.csv"'},
        )

    return {
        "total": len(serialized),
        "items": serialized,
        "wrong_question_metrics": serialize_wrong_question_metrics(metrics),
    }


@router.get("/{wrong_question_id}")
async def get_wrong_question(
    wrong_question_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    item = await _get_wrong_question_for_response(db, wrong_question_id, int(current_user.id))
    if not item:
        raise HTTPException(status_code=404, detail="错题不存在")
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [item])
    locale = await user_locale(db, int(current_user.id))
    return _to_item(item, locale, progress=progress_map[int(item.id)])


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
                observed_at=now, payload={"wrong_question_id": int(wrong.id), "verification": "unverified"},
            )
    except Exception:
        pass  # 事件追踪不影响主流程

    saved = await _get_wrong_question_for_response(db, wrong.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [saved])
    item = _to_item(saved, await user_locale(db, int(current_user.id)), progress=progress_map[int(saved.id)])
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

    previous_mastery_status = item.mastery_status
    manual_status_changed = body.mastery_status is not None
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
    if manual_status_changed:
        await record_learning_event(
            db,
            int(current_user.id),
            "wrong_question.manual_status_updated",
            source="user_manual",
            wrong_question_id=int(item.id),
            payload={
                "wrong_question_id": int(item.id),
                "question_id": int(item.question_id),
                "manual_status": item.mastery_status,
                "previous_status": previous_mastery_status,
                "manual_source": "user_manual",
            },
        )
    saved = await _get_wrong_question_for_response(db, item.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [saved])
    response = _to_item(saved, await user_locale(db, int(current_user.id)), progress=progress_map[int(saved.id)])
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
    saved_rows: list[WrongQuestion] = []
    for row in result["items"]:
        saved = await _get_wrong_question_for_response(db, int(row.id), int(current_user.id))
        if saved is not None:
            saved_rows.append(saved)
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), saved_rows)
    refreshed = [_to_item(saved, locale, progress=progress_map[int(saved.id)]) for saved in saved_rows]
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
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [saved])
    return _to_item(saved, await user_locale(db, int(current_user.id)), progress=progress_map[int(saved.id)])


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
    recall = apply_recall_rating(
        review_task, now, quality=body.quality, user_answer=body.user_answer, used_hint=body.used_hint,
        answer_revealed_before_attempt=body.answer_revealed_before_attempt,
    )
    schedule = recall.schedule
    next_review_at = schedule.due_at

    # 更新错题本
    mastery_status_before = item.mastery_status
    item.review_count = (item.review_count or 0) + 1
    item.next_review_at = next_review_at

    # Recall difficulty is the learner's own report, not a mastery score.
    if body.recall_difficulty and body.recall_difficulty in ("easy", "hard", "forgot"):
        item.recall_difficulty = body.recall_difficulty

    await db.flush()

    completed = await record_review_completed_event(
        db, int(current_user.id), entity_type="review_schedule", entity_id=int(review_task.id),
        scheduled_for=scheduled_for, source="wrong_questions_router", quality=body.quality,
        effective_quality=recall.effective_quality, verification=recall.verification,
        used_hint=body.used_hint, answer_revealed_before_attempt=body.answer_revealed_before_attempt,
        user_answer=body.user_answer,
        item_type="question", item_id=int(item.id), next_due_at=next_review_at,
        scheduler=schedule.algorithm, concept_id=item.concept_id, occurred_at=now,
    )
    await process_event_projection(
        db, user_id=int(current_user.id), source_event_id=int(completed["id"]),
        max_attempts=settings.OUTBOX_WORKER_MAX_ATTEMPTS,
        retry_policy_version=settings.OUTBOX_WORKER_RETRY_POLICY_VERSION,
    )
    await record_review_scheduled_event(
        db, int(current_user.id), entity_type="review_schedule", entity_id=int(review_task.id),
        due_at=next_review_at, source="wrong_questions_router", item_type="question",
        item_id=int(item.id), reason="review_completed", occurred_at=now,
    )

    # Do not manufacture correct/incorrect events or duplicate the canonical projection.
    if (body.user_answer or "").strip():
        await EventTracker(db, user_id=current_user.id).track(
            event_type=EventType.QUESTION_ANSWERED,
            category="review",
            dedupe_key=f"review.attempt:{body.attempt_id}",
            event_data={
                "wrong_question_id": wrong_question_id,
                "verification": recall.verification,
                "new_interval_days": schedule.interval_days,
                "concept_id": item.concept_id,
            },
        )

    saved = await _get_wrong_question_for_response(db, item.id, current_user.id)
    if not saved:
        raise HTTPException(status_code=500, detail="错题保存失败")
    locale = await user_locale(db, int(current_user.id))
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [saved])
    response = _to_item(saved, locale, progress=progress_map[int(saved.id)])
    response.update(
        recall.feedback(locale),
        used_hint=body.used_hint,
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
    progress_map = await load_wrong_question_progress_map(db, int(current_user.id), [item])
    return {"ok": True, "wrong_question": _to_item(item, locale, progress=progress_map[int(item.id)])}
