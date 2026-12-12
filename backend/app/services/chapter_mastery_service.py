"""D5: one read-only chapter projection; unknown mastery stays unknown.

Concept state is authoritative. Chapter display parameters still require
calibration, so this version exposes evidence provenance and withholds the
chapter estimate instead of inventing weights or converting legacy scores.
"""
from __future__ import annotations
from collections import defaultdict

from sqlalchemy import select
from fastapi import HTTPException

from app.models.material import Chapter, Material
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.services.learner_model_service import LEARNER_MODEL_VERSION, counts_as_ability
from app.utils.utc import to_utc_iso, utc_now_db

CHAPTER_MASTERY_MODEL_VERSION = "chapter-evidence-v1-calibration-pending"
_SOURCE_GROUPS = {
    "answer": "quiz", "recall": "review", "review_result": "review",
    "application": "application", "explanation": "explanation",
}
_WAY_ORDER = ("explanation", "quiz", "review", "application")
# A latest direct answer below this normalized score is shown as "missed".
# Quiz verdicts map to 1.0 / 0.5 / 0.0, so only partial-or-worse falls under it.
_MISSED_BELOW = 0.5


def _concept_details(concept_ids, names, evidence_by_concept, states, now) -> list[dict]:
    """Facts behind each concept dot: practice ways used and why it needs a look.

    No estimate is derived here; the display stays honest until calibration.
    """
    details = []
    for cid in concept_ids:
        evidence = evidence_by_concept[cid]
        ways = {_SOURCE_GROUPS[item.evidence_type] for item in evidence}
        latest = max(evidence, key=lambda item: (item.observed_at, item.id)) if evidence else None
        state = states.get(cid)
        attention = None
        if evidence and state is not None and state.next_review_at is not None and state.next_review_at <= now:
            attention = "due"
        elif latest is not None and float(latest.score) < _MISSED_BELOW:
            attention = "missed"
        details.append({
            "id": cid, "name": names[cid],
            "ways": [way for way in _WAY_ORDER if way in ways],
            "attention": attention,
            "last_evidence_at": to_utc_iso(latest.observed_at) if latest else None,
        })
    return details


async def get_chapter_masteries(db, user_id: int, chapter_ids=None, *, include_concepts: bool = False) -> dict[int, dict]:
    """Batch all reads, so maps/reports never add four queries per chapter.

    ``include_concepts`` adds the per-concept facts used by the progress dots;
    whole-library maps leave it off to keep their payload small.
    """
    query = select(Chapter.id).join(Material).where(Material.user_id == user_id)
    if chapter_ids is not None:
        query = query.where(Chapter.id.in_(chapter_ids))
    owned_ids = list((await db.scalars(query)).all())
    if not owned_ids:
        return {}
    links = (await db.execute(
        select(ConceptLink.target_id, Concept.id, Concept.name).join(Concept, Concept.id == ConceptLink.concept_id).where(
            Concept.user_id == user_id, ConceptLink.user_id == user_id,
            ConceptLink.target_type == "chapter", ConceptLink.target_id.in_(owned_ids),
        ).order_by(ConceptLink.id.asc())
    )).all()
    # Link order is the order key points were found in the chapter.
    concepts_by_chapter = defaultdict(dict)
    names = {}
    for chapter_id, concept_id, name in links:
        concepts_by_chapter[chapter_id].setdefault(concept_id, None)
        names[concept_id] = name
    all_concepts = set(names)
    evidence_by_concept = defaultdict(list)
    states = {}
    if all_concepts:
        pairs = (await db.execute(
            select(LearnerEvidence, LearningEvent).join(
                LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id
            ).where(
                LearnerEvidence.user_id == user_id, LearningEvent.user_id == user_id,
                LearnerEvidence.concept_id.in_(all_concepts),
                LearnerEvidence.evidence_category == "direct",
                LearnerEvidence.evidence_type.in_(tuple(_SOURCE_GROUPS)),
                LearnerEvidence.reliability > 0,
            )
        )).all()
        for evidence, event in pairs:
            payload = event.event_data or {}
            if counts_as_ability(evidence) and _active(payload):
                evidence_by_concept[evidence.concept_id].append(evidence)
        states = {state.concept_id: state for state in (await db.scalars(select(UserConceptState).where(
            UserConceptState.user_id == user_id, UserConceptState.concept_id.in_(all_concepts),
            UserConceptState.model_version == LEARNER_MODEL_VERSION,
        ))).all()}
    now = utc_now_db()
    as_of = to_utc_iso(now)
    results = {}
    for chapter_id in owned_ids:
        concept_ids = list(concepts_by_chapter[chapter_id])
        sources = {key: set() for key in ("quiz", "review", "application", "explanation")}
        observed = {cid for cid in concept_ids if evidence_by_concept[cid]}
        latest = None
        for cid in observed:
            for evidence in evidence_by_concept[cid]:
                # Multiple concept rows from one attempt are still one source.
                sources[_SOURCE_GROUPS[evidence.evidence_type]].add(evidence.source_event_id)
                latest = max(latest, evidence.observed_at) if latest else evidence.observed_at
        current_states = [states[cid] for cid in observed if cid in states]
        source_count = sum(bool(ids) for ids in sources.values())
        reason = (
            "no_concepts" if not concept_ids else
            "evidence_insufficient" if not observed or source_count < 2 else
            "projection_pending" if len(current_states) != len(observed) else
            "calibration_pending"
        )
        results[chapter_id] = {
            "chapter_id": chapter_id, "estimate": None,
            # Diagnostic means describe observed current-model concept states,
            # and are never presented as calibrated whole-chapter certainty.
            "confidence": round(sum(float(s.confidence) for s in current_states) / len(current_states), 4) if current_states else 0.0,
            "coverage": round(len(observed) / len(concept_ids), 4) if concept_ids else 0.0,
            "observed_concepts": len(observed), "total_concepts": len(concept_ids),
            "forgetting_risk": round(sum(float(s.forgetting_risk) for s in current_states) / len(current_states), 4) if current_states else None,
            "source_counts": {key: len(ids) for key, ids in sources.items()},
            "model_version": CHAPTER_MASTERY_MODEL_VERSION,
            "concept_model_version": LEARNER_MODEL_VERSION,
            "evidence_insufficient": True, "reason": reason, "as_of": as_of,
            "last_evidence_at": to_utc_iso(latest) if latest else None,
        }
        if include_concepts:
            results[chapter_id]["concepts"] = _concept_details(
                concept_ids, names, evidence_by_concept, states, now)
    return results


async def get_chapter_mastery(db, user_id: int, chapter_id: int) -> dict:
    projection = (await get_chapter_masteries(db, user_id, [chapter_id], include_concepts=True)).get(chapter_id)
    if projection is None:
        raise HTTPException(404, "章节不存在")
    return projection


def compact_progress(projection: dict | None) -> dict | None:
    """The dot-level facts of a projection, small enough to keep on an event."""
    if not projection or "chapter_id" not in projection:
        return None
    keys = ("chapter_id", "observed_concepts", "total_concepts", "source_counts", "reason", "concepts")
    return {key: projection.get(key) for key in keys}


def _active(event_data) -> bool:
    payload = event_data or {}
    return not payload.get("revoked") and not payload.get("retracted")


def _direct_evidence(user_id: int):
    return select(LearnerEvidence, LearningEvent.event_data).join(
        LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id
    ).where(
        LearnerEvidence.user_id == user_id, LearningEvent.user_id == user_id,
        LearnerEvidence.evidence_category == "direct",
        LearnerEvidence.evidence_type.in_(tuple(_SOURCE_GROUPS)),
        LearnerEvidence.reliability > 0,
    )


async def concepts_lit_between(db, user_id: int, start, end, *, limit: int = 40) -> list[dict]:
    """Concepts with direct evidence in [start, end), grouped by their chapter.

    ``new`` marks a concept whose first direct evidence falls in the window.
    Focus or reading time is not evidence and never lights a concept (D5).
    Both reads are bounded: the window, then history of the lit concepts only.
    """
    window = (await db.execute(_direct_evidence(user_id).where(
        LearnerEvidence.observed_at >= start, LearnerEvidence.observed_at < end))).all()
    lit = {row.concept_id for row, data in window if counts_as_ability(row) and _active(data)}
    if not lit:
        return []
    earlier = {row.concept_id for row, data in (await db.execute(_direct_evidence(user_id).where(
        LearnerEvidence.concept_id.in_(lit), LearnerEvidence.observed_at < start))).all()
        if counts_as_ability(row) and _active(data)}
    links = (await db.execute(
        select(ConceptLink.concept_id, Chapter.id, Chapter.title, Concept.name)
        .join(Concept, Concept.id == ConceptLink.concept_id)
        .join(Chapter, Chapter.id == ConceptLink.target_id)
        .join(Material, Material.id == Chapter.material_id)
        .where(ConceptLink.user_id == user_id, Concept.user_id == user_id, Material.user_id == user_id,
               ConceptLink.target_type == "chapter", ConceptLink.concept_id.in_(lit))
        .order_by(ConceptLink.id.asc())
    )).all()
    chapters: dict[int, dict] = {}
    placed = set()
    for concept_id, chapter_id, chapter_title, name in links:
        # A concept shared by two chapters lights up once, in its first chapter.
        if concept_id in placed or len(placed) >= limit:
            continue
        placed.add(concept_id)
        chapter = chapters.setdefault(chapter_id, {
            "chapter_id": chapter_id, "chapter_title": chapter_title, "concepts": []})
        chapter["concepts"].append({"id": concept_id, "name": name, "new": concept_id not in earlier})
    return list(chapters.values())
