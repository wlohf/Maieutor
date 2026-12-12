"""Group due work for presentation; spend only a fresh, signed bank answer.

Wrong questions point at the live Question row. Anki has no such FK: only a
card explicitly pinned at creation can represent an objective bank question.
Neither a concept match nor even identical text establishes that provenance.
"""
from __future__ import annotations

import hmac
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.learning_event_service import (
    record_learning_event, record_review_completed_event, record_review_scheduled_event,
)
from app.services.outcome_question_service import (
    FIRST_PARTY_OUTCOME, OBJECTIVE_QUESTION_TYPES, OutcomeQuestion, outcome_questions, question_concepts,
)
from app.services.outcome_service import live_retest_question, objective_answer_matches, policy_for, retest_readiness
from app.services.project_folder_service import material_matches_folder
from app.services.review_due_count import due_reviews_where
from app.services.review_scheduler import apply_review
from app.utils.mutation_lock import lock_user_mutation
from app.utils.sync import _canonical_json
from app.utils.utc import to_utc_iso

_BINDING = "review.card_source"
_SOURCE = "first_party_outcome"
_OPPORTUNITY_CLAIM = "review.opportunity_claimed"


def _normalize_due_marker(due_marker: datetime | str | int | None) -> str:
    """Normalize a due timestamp or version marker to one canonical string."""
    if due_marker is None:
        return "none"
    if isinstance(due_marker, datetime):
        return to_utc_iso(due_marker)
    if isinstance(due_marker, str):
        raw = due_marker.strip()
        if not raw:
            return "none"
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return to_utc_iso(parsed)
        except ValueError:
            return raw
    return str(due_marker)


def _opportunity_dedupe_key(opportunity_kind: str, opportunity_id: str, due_marker: str) -> str:
    raw = f"opp:{opportunity_kind}:{opportunity_id}:{due_marker}"
    if len(raw) <= 160:
        return raw
    digest = sha256(due_marker.encode("utf-8")).hexdigest()[:32]
    return f"opp:{opportunity_kind}:{opportunity_id}:sha256:{digest}"


async def claim_review_opportunity_once(
    db: AsyncSession,
    user_id: int,
    *,
    opportunity_kind: str,
    opportunity_id: int | str,
    due_marker: datetime | str | int | None,
    source: str,
    attempt_id: str,
    occurred_at: datetime | None = None,
    receipt_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize & claim a due review opportunity `(object, due_at/version)` at most once.

    Guarantees that if ordinary scheduling AND equivalence credit both target the
    same due opportunity, the first writer succeeds once and the second reads the
    existing receipt without advancing the due date a second time.
    """
    uid = int(user_id)
    kind = str(opportunity_kind or "").strip().lower()
    opp_id_str = str(opportunity_id).strip()
    if not kind or not opp_id_str:
        raise ValueError("opportunity_kind and opportunity_id are required")
    clean_source = str(source or "unknown").strip()[:50] or "unknown"
    clean_attempt = str(attempt_id or "").strip()[:128]
    if not clean_attempt:
        raise ValueError("attempt_id is required")

    marker = _normalize_due_marker(due_marker)
    dedupe_key = _opportunity_dedupe_key(kind, opp_id_str, marker)

    await lock_user_mutation(db, uid)

    existing = await db.scalar(
        select(LearningEvent)
        .where(
            LearningEvent.user_id == uid,
            LearningEvent.event_type == _OPPORTUNITY_CLAIM,
            LearningEvent.dedupe_key == dedupe_key,
        )
        .order_by(LearningEvent.id.asc())
        .limit(1)
    )
    if existing is not None:
        data = dict(existing.event_data or {})
        return {
            "claimed": False,
            "already_claimed": True,
            "event_id": int(existing.id),
            "opportunity_kind": kind,
            "opportunity_id": opportunity_id,
            "due_marker": marker,
            "dedupe_key": dedupe_key,
            "claimed_by_source": data.get("source"),
            "claimed_by_attempt_id": data.get("attempt_id"),
            "same_attempt": str(data.get("attempt_id") or "") == clean_attempt,
            "receipt": data,
        }

    claim_nonce = uuid4().hex
    payload: dict[str, Any] = {
        "opportunity_kind": kind,
        "opportunity_id": opportunity_id,
        "due_marker": marker,
        "source": clean_source,
        "attempt_id": clean_attempt,
        "claim_nonce": claim_nonce,
        **(receipt_data or {}),
    }
    created = await record_learning_event(
        db,
        uid,
        _OPPORTUNITY_CLAIM,
        source=clean_source,
        payload=payload,
        dedupe_key=dedupe_key,
        occurred_at=occurred_at,
    )
    stored_payload = dict(created.get("payload") or {})
    won = stored_payload.get("claim_nonce") == claim_nonce
    return {
        "claimed": won,
        "already_claimed": not won,
        "event_id": int(created["id"]),
        "opportunity_kind": kind,
        "opportunity_id": opportunity_id,
        "due_marker": marker,
        "dedupe_key": dedupe_key,
        "claimed_by_source": stored_payload.get("source"),
        "claimed_by_attempt_id": stored_payload.get("attempt_id"),
        "same_attempt": str(stored_payload.get("attempt_id") or "") == clean_attempt,
        "receipt": stored_payload,
    }


async def update_review_opportunity_receipt(
    db: AsyncSession,
    user_id: int,
    event_id: int,
    *,
    updates: dict[str, Any],
) -> dict[str, Any] | None:
    """Attach final schedule receipt metadata (e.g. next_due_at) onto a claimed opportunity."""
    row = await db.scalar(
        select(LearningEvent).where(
            LearningEvent.id == int(event_id),
            LearningEvent.user_id == int(user_id),
            LearningEvent.event_type == _OPPORTUNITY_CLAIM,
        )
    )
    if row is None:
        return None
    merged = {**(row.event_data or {}), **updates}
    row.event_data = merged
    await db.flush()
    return dict(merged)


async def _scope(db, uid, material_id):
    """A material shared by two goals is ambiguous, even if one is paused."""
    title = await db.scalar(select(Material.title).where(Material.id == material_id, Material.user_id == uid))
    if title is None:
        return None
    matches = set(await db.scalars(select(GoalOutcomePolicy.goal_id).join(Goal).where(
        GoalOutcomePolicy.user_id == uid, Goal.user_id == uid, GoalOutcomePolicy.source_material_id == material_id)))
    matches.update(await db.scalars(select(Task.goal_id).join(Goal, Goal.id == Task.goal_id)
        .join(Chapter, Chapter.id == Task.chapter_id).where(Goal.user_id == uid, Chapter.material_id == material_id)))
    for gid, mid, folder in await db.execute(select(Goal.id, Goal.material_id, Goal.folder_path).where(
            Goal.user_id == uid, or_(Goal.material_id == material_id, Goal.material_id.is_(None)))):
        if mid == material_id or (folder and material_matches_folder(title, folder)):
            matches.add(gid)
    if len(matches) > 1:
        return None
    return next(iter(matches), 0)  # 0: independent material, never a goal write


def _valid_origin(model, uid, mid):
    conv = ChatConversation
    return or_(model.source_conversation_id.is_(None), select(conv.id).where(
        conv.id == model.source_conversation_id, conv.user_id == uid, conv.is_archived.is_(False),
        or_(conv.material_id.is_(None), conv.material_id == mid),
        or_(conv.chapter_id.is_(None), conv.chapter_id == Chapter.id),
        or_(conv.material_id == mid, conv.chapter_id == Chapter.id),
    ).correlate(model, Chapter).exists())


def _card_signature(card, goal_id, ref):
    # Bind the actual card, not just a reusable public question revision. Tags,
    # notes and scheduler sync_version can change without changing the prompt.
    data = ["card-source-v1", card.user_id, card.id, str(card.created_at), card.chapter_id,
            card.concept_id, card.front, card.back, goal_id, ref]
    return hmac.digest(settings.SECRET_KEY.encode(), _canonical_json(data).encode(), "sha256").hex()


async def pin_question_card(db: AsyncSession, uid: int, *, task_id: int, card_id: int,
                            question_id: int, revision: str) -> bool:
    """For a trusted bank-to-card creation transaction only. No legacy backfill."""
    pair = (await db.execute(select(Task, Goal).join(Goal, Goal.id == Task.goal_id).where(
        Task.id == task_id, Goal.user_id == uid, Goal.status == "active"))).first()
    if not pair:
        return False
    task, goal = pair
    sources = await outcome_questions(db, uid, task, goal, await policy_for(db, uid, goal.id),
                                      question_id=question_id, lock_source=True)
    if not sources or not sources[0].has_answer_key or sources[0].revision != revision:
        return False
    source = sources[0]
    q = source.question
    card = await db.scalar(select(AnkiCard).where(AnkiCard.id == card_id, AnkiCard.user_id == uid,
        AnkiCard.chapter_id == q.chapter_id, AnkiCard.retracted_at.is_(None)).with_for_update())
    if (not card or not card.concept_id or await question_concepts(db, uid, source) != [card.concept_id]
            or (q.question_type == "choice" and not source.public_options)):
        return False
    if card.front != "\n".join([q.content, *(source.public_options or [])]) or card.back != q.answer:
        return False
    ref = source.reference()
    signature = _card_signature(card, goal.id, ref)
    event = await record_learning_event(db, uid, _BINDING, source=_SOURCE, goal_id=goal.id,
        material_id=source.material_id, chapter_id=q.chapter_id, dedupe_key=f"card:{card.id}",
        payload={"question_ref": ref, "signature": signature})
    return event["payload"].get("signature") == signature


async def _due_items(db, uid, now, mid, concept_id, goal_id, *, source: OutcomeQuestion | None = None):
    """Batch lookup for one confirmed concept. Only writes require an exact source."""
    review, wrong, card = ReviewSchedule, WrongQuestion, AnkiCard
    reviews = (select(review, wrong).join(wrong, wrong.id == review.item_id)
        .join(Question, Question.id == wrong.question_id).join(Chapter, Chapter.id == Question.chapter_id)
        .where(*due_reviews_where(uid, now), review.item_type == "question", wrong.user_id == uid,
               wrong.retracted_at.is_(None), wrong.concept_id == concept_id, Question.user_id == uid,
               Question.question_type.in_(OBJECTIVE_QUESTION_TYPES), Chapter.material_id == mid,
               _valid_origin(wrong, uid, mid)).order_by(review.id))
    cards = (select(card).join(Chapter, Chapter.id == card.chapter_id).where(
        card.user_id == uid, card.concept_id == concept_id, card.due_at <= now, card.retracted_at.is_(None),
        Chapter.material_id == mid, _valid_origin(card, uid, mid)).order_by(card.id))
    if source:
        reviews = reviews.where(Question.id == source.question.id,
            or_(wrong.next_review_at.is_(None), wrong.next_review_at <= now),
            or_(review.last_review_at.is_(None), review.last_review_at < now),
            or_(review.completed_at.is_(None), review.completed_at < now),
        ).with_for_update(of=(review, wrong)).execution_options(populate_existing=True)
        cards = cards.where(card.chapter_id == source.question.chapter_id,
            or_(card.last_review_at.is_(None), card.last_review_at < now),
        ).with_for_update(of=card).execution_options(populate_existing=True)
    rows = (await db.execute(reviews)).all()
    due = (await db.scalars(cards)).all()
    bindings = {}
    if due and goal_id:
        bindings = dict((await db.execute(select(LearningEvent.dedupe_key, LearningEvent.event_data).where(
            LearningEvent.user_id == uid, LearningEvent.event_type == _BINDING, LearningEvent.source == _SOURCE,
            LearningEvent.goal_id == goal_id, LearningEvent.material_id == mid,
            LearningEvent.dedupe_key.in_([f"card:{c.id}" for c in due])))).all())
    objective, recall = [], []
    for c in due:
        binding = bindings.get(f"card:{c.id}") or {}
        ref = binding.get("question_ref") if isinstance(binding, dict) else None
        if ref and binding.get("signature") == _card_signature(c, goal_id, ref):
            if not source or ref == source.reference():
                objective.append(c)
        elif not source:
            recall.append(c)
    return rows, objective, recall


async def due_group(db, uid, now, mid, concept_id, *, card_id=None, review_id=None, retest=None):
    """Annotate one winning action. Keep the original domain counts and routes."""
    if not mid or not concept_id or not await db.scalar(select(Concept.id).where(
            Concept.id == concept_id, Concept.user_id == uid, Concept.review_status == "confirmed")):
        return {}
    gid = await _scope(db, uid, mid)
    if gid is None or (retest and retest.goal_id != gid):
        return {}
    rows, objective, recall = await _due_items(db, uid, now, mid, concept_id, gid)
    ability = "objective_answer"
    if card_id and any(c.id == card_id for c in recall):
        rows, objective, ability = [], recall, "recall"
    reviews = [r.id for r, _ in rows]
    cards = [c.id for c in objective]
    if (card_id and card_id not in cards) or (review_id and review_id not in reviews):
        return {}
    size = len(reviews) + len(cards) + int(retest is not None)
    if size < 2:
        return {}
    return {"review_group": {"goal_id": gid or None, "material_id": mid, "concept_id": concept_id,
            "ability": ability, "review_ids": reviews, "card_ids": cards,
            "retest_id": retest.id if retest else None, "size": size},
            "evidence_label": f"同一知识点 · {size} 项到期，按题目分别核验"}


async def retest_group(db: AsyncSession, uid: int, row: OutcomeRetest, now: datetime, *,
                       live_and_ready: bool = False) -> dict:
    """For the selected take_retest action only; no write or preparation."""
    ref = row.source_ref or {}
    ids = ref.get("concept_ids")
    if (row.user_id != uid or row.status != "scheduled" or not row.question_id or row.completed_at is not None
            or row.linked_evaluation_id is not None or row.response_score is not None
            or ref.get("flow") != FIRST_PARTY_OUTCOME or not isinstance(ids, list) or len(ids) != 1):
        return {}
    # Reuse the same read-only snapshot on the focus path; never used for credit.
    if not live_and_ready:
        if not (await retest_readiness(db, row, today=now.date()))["ready"]:
            return {}
        live = await live_retest_question(db, row)
        if not live or live["material_id"] != ref.get("material_id"):
            return {}
    return await due_group(db, uid, now, ref.get("material_id"), ids[0], retest=row)


async def _reschedule(db, uid, now, target, wrong, *, attempt_marker: str = "equiv"):
    kind, field = ("review_schedule", "scheduled_date") if wrong else ("anki_card", "due_at")
    scheduled = getattr(target, field)
    claim = await claim_review_opportunity_once(
        db,
        uid,
        opportunity_kind=kind,
        opportunity_id=int(target.id),
        due_marker=scheduled,
        source=_SOURCE,
        attempt_id=f"{attempt_marker}:{kind}:{target.id}",
        occurred_at=now,
    )
    if not claim["claimed"]:
        return None
    result = apply_review(target, 4, now, due_attr=field)
    if wrong:
        target.completed_at = now
        wrong.review_count = (wrong.review_count or 0) + 1
        wrong.next_review_at = result.due_at
    common = dict(entity_type=kind, entity_id=target.id, source=_SOURCE, occurred_at=now,
                  item_type="question" if wrong else kind, item_id=wrong.id if wrong else target.id)
    # No second self-rating/answer or concept evidence on outbox replay. The
    # original assessment owns the verdict, this is just a schedule receipt.
    receipt = await record_review_completed_event(db, uid, **common, scheduled_for=scheduled,
        effective_quality=4, next_due_at=result.due_at, scheduler=result.algorithm)
    await record_review_scheduled_event(db, uid, **common, due_at=result.due_at, reason="objective_answer")
    await update_review_opportunity_receipt(
        db,
        uid,
        int(claim["event_id"]),
        updates={
            "next_due_at": to_utc_iso(result.due_at),
            "review_event_id": int(receipt["id"]),
            "scheduler": result.algorithm,
            "repetitions": result.repetitions,
        },
    )
    return receipt["id"]


async def credit_due_reviews(db: AsyncSession, uid: int, goal_id: int, source: OutcomeQuestion,
                             assessment: OutputEvaluation | OutcomeRetest, now: datetime) -> list[int]:
    """Called under the submission lock, never from asynchronous projection."""
    ref = assessment.source_ref or {}
    if (assessment.user_id != uid or not source.has_answer_key or source.question.user_id != uid
            or any(ref.get(k) != v for k, v in source.reference().items())):
        return []
    if isinstance(assessment, OutcomeRetest):
        meta = ref
        answer = assessment.response_text
        if (assessment.goal_id != goal_id or assessment.status != "passed" or assessment.response_score != 100
                or assessment.evidence_quality != "answer_key" or assessment.answer_without_hints is not True
                or assessment.completed_at != now
                or ref.get("answer_revealed_before_attempt") is True
                or ref.get("hint_exposure") not in (None, "none")):
            return []
        attempt_marker = f"retest:{assessment.id}"
    else:
        meta = assessment.assessment_meta or {}
        answer = assessment.output_text
        if (assessment.grounding != "answer_key" or assessment.score != 100 or assessment.passed is not True
                or meta.get("assessment_status") != "objective_verified" or meta.get("hint_exposure") != "none"
                or meta.get("answer_revealed_before_attempt") is True):
            return []
        attempt_marker = f"eval:{assessment.id}"
    concepts = meta.get("concept_ids") or []
    if (meta.get("flow") != FIRST_PARTY_OUTCOME or not meta.get("source_event_id") or meta.get("review_event_ids")
            or not answer or not objective_answer_matches(source.question, answer) or len(concepts) != 1
            or concepts != await question_concepts(db, uid, source)
            or await _scope(db, uid, source.material_id) != goal_id):
        return []
    rows, cards, _ = await _due_items(db, uid, now, source.material_id, concepts[0], goal_id, source=source)
    raw_receipts = [
        await _reschedule(db, uid, now, review, wrong, attempt_marker=attempt_marker)
        for review, wrong in rows
    ]
    for card in cards:
        raw_receipts.append(await _reschedule(db, uid, now, card, None, attempt_marker=attempt_marker))
    receipts = [r for r in raw_receipts if r is not None]
    if receipts and isinstance(assessment, OutcomeRetest):
        assessment.source_ref = {**ref, "review_event_ids": receipts}
    elif receipts:
        assessment.assessment_meta = {**meta, "review_event_ids": receipts}
    return receipts
