"""Conservative, evidence-driven teaching adjustment for repeated learning gaps.

No model guess is recorded as a factual error cause. This is a read-only
decision function: explicit learner confirmation is required to change plans.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import load_only

from app.models.chat import ChatConversation
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.services.coach_answer_feedback import (
    COACH_L1_SOURCE_TYPE,
    COACH_PRACTICE_SOURCES,
    build_open_scope_key,
    resolve_concept_for_open_turn,
    revisited_exercise,
)
from app.services.learning_candidates import goal_material_ids
from app.services.learning_event_service import CanonicalEventType
from app.services.learning_intent import is_resume_utterance, parse_turn_intent
from app.services.open_learning_evidence import (
    ALL_UNDERSTANDING_FACETS,
    FacetObservation,
    HintExposure,
    OpenEvidenceRecord,
    OpenOutcome,
    derive_open_teaching_signal,
)
from app.utils.utc import to_db_utc, to_utc

_VALID_HINTS: frozenset[str] = frozenset({"none", "light", "heavy", "solution_revealed", "unknown"})
_VALID_OUTCOMES: frozenset[str] = frozenset({"contradicted", "partial", "covered", "unknown"})
_VALID_FACETS: frozenset[str] = frozenset(ALL_UNDERSTANDING_FACETS)
_VALID_FACET_VERDICTS: frozenset[str] = frozenset({"covered", "partial", "contradicted", "unknown"})
_OPEN_WINDOW_DAYS = 14


def is_resume_request(text: str) -> bool:
    return is_resume_utterance(text)


def _parse_iso_utc(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, str) and value.strip():
        try:
            return to_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
        except ValueError:
            pass
    return to_utc(fallback)


def _safe_hint(value: Any) -> HintExposure:
    text = str(value or "unknown").strip()
    return text if text in _VALID_HINTS else "unknown"  # type: ignore[return-value]


def _extract_outcome(data: dict[str, Any]) -> OpenOutcome:
    if data.get("durable_diagnostic_allowed") is False:
        return "unknown"
    raw = str(data.get("outcome") or "").strip()
    if raw in _VALID_OUTCOMES:
        return raw  # type: ignore[return-value]
    # Legacy practice.answered compatibility (pre-G2 rows without explicit outcome).
    if data.get("concept_id") is None:
        return "unknown"
    if data.get("mastery_reason") in ("unmatched_concept", "unverified_reference", "low_confidence", "revoked", "exploratory_open_only"):
        return "unknown"
    verdict = str(data.get("verdict") or "").strip()
    return {"wrong": "contradicted", "partial": "partial", "correct": "covered"}.get(verdict, "unknown")  # type: ignore[return-value]


def _extract_learner_facets(
    data: dict[str, Any],
    *,
    attempt_id: str,
    turn_seq: int,
    observed_at: datetime,
    default_hint: HintExposure,
    criterion_version: str,
    revoked: bool,
) -> tuple[FacetObservation, ...]:
    raw_facets = data.get("facets")
    if not isinstance(raw_facets, list):
        return ()
    result: list[FacetObservation] = []
    for item in raw_facets:
        if not isinstance(item, dict):
            continue
        # D06 / L1.5 invariant: ONLY learner-attributed reasoning counts.
        if str(item.get("attributed_to") or "learner") != "learner":
            continue
        facet_name = str(item.get("facet") or "").strip()
        verdict = str(item.get("verdict") or "").strip()
        if facet_name not in _VALID_FACETS or verdict not in _VALID_FACET_VERDICTS:
            continue
        result.append(
            FacetObservation(
                facet=facet_name,  # type: ignore[arg-type]
                verdict=verdict,  # type: ignore[arg-type]
                attributed_to="learner",
                event_id=str(item.get("event_id") or attempt_id),
                turn_seq=int(item["turn_seq"]) if item.get("turn_seq") is not None else turn_seq,
                observed_at=_parse_iso_utc(item.get("observed_at"), observed_at),
                hint_exposure=_safe_hint(item.get("hint_exposure") or default_hint),
                criterion_version=str(item.get("criterion_version") or criterion_version),
                quote_only=bool(item.get("quote_only", False)),
                revoked=bool(revoked or item.get("revoked", False)),
                attempt_id=str(item.get("attempt_id") or attempt_id),
            )
        )
    return tuple(result)


async def _resolve_goal_scope_assets(
    db,
    uid: int,
    goal_id: int,
) -> tuple[Goal | None, set[int], set[int]]:
    goal = await db.scalar(
        select(Goal)
        .options(
            load_only(
                Goal.id,
                Goal.title,
                Goal.material_id,
                Goal.folder_path,
                Goal.plan_current_chapter_id,
                raiseload=True,
            )
        )
        .where(Goal.id == int(goal_id), Goal.user_id == int(uid))
    )
    if goal is None:
        return None, set(), set()
    mids = set(await goal_material_ids(db, uid, goal))
    ch_ids: set[int] = set()
    if goal.plan_current_chapter_id is not None:
        owned_ch = await db.scalar(
            select(Chapter.id)
            .join(Material, Material.id == Chapter.material_id)
            .where(Chapter.id == goal.plan_current_chapter_id, Material.user_id == int(uid))
        )
        if owned_ch is not None:
            ch_ids.add(int(owned_ch))
    task_rows = (
        await db.execute(
            select(Task.chapter_id, Chapter.material_id)
            .join(Chapter, Chapter.id == Task.chapter_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(Task.goal_id == goal.id, Task.chapter_id.is_not(None), Material.user_id == int(uid))
        )
    ).all()
    for ch_id, mat_id in task_rows:
        if ch_id is not None:
            ch_ids.add(int(ch_id))
        if mat_id is not None:
            mids.add(int(mat_id))
    if mids:
        mat_chs = (
            await db.scalars(
                select(Chapter.id)
                .join(Material, Material.id == Chapter.material_id)
                .where(Material.user_id == int(uid), Chapter.material_id.in_(mids))
            )
        ).all()
        ch_ids.update(int(cid) for cid in mat_chs)
    return goal, mids, ch_ids


def _event_in_open_scope(
    event: LearningEvent,
    *,
    goal_id: int | None,
    task_id: int | None,
    goal_mids: set[int],
    goal_ch_ids: set[int],
    effective_material_id: int | None,
    effective_chapter_id: int | None,
    conversation_id: int | None,
    material_chapter_ids: set[int],
) -> bool:
    data = event.event_data or {}
    ev_goal = event.goal_id if event.goal_id is not None else data.get("goal_id")
    ev_mat = event.material_id if event.material_id is not None else data.get("material_id")
    ev_ch = event.chapter_id if event.chapter_id is not None else data.get("chapter_id")
    ev_conv = data.get("conversation_id")

    if goal_id is not None:
        if ev_goal is not None:
            if int(ev_goal) != int(goal_id):
                return False
        else:
            # Goal-less textbook practice on a material/chapter owned by this goal counts within this goal.
            in_goal_mat = ev_mat is not None and int(ev_mat) in goal_mids
            in_goal_ch = ev_ch is not None and int(ev_ch) in goal_ch_ids
            if not (in_goal_mat or in_goal_ch):
                return False
        if task_id is not None and event.task_id is not None and int(event.task_id) != int(task_id):
            return False
        return True

    # Goal-less learner: NEVER borrow any goal-scoped history!
    if ev_goal is not None:
        return False
    if effective_material_id is not None:
        if ev_mat is not None:
            return int(ev_mat) == int(effective_material_id)
        if ev_ch is not None:
            return int(ev_ch) in material_chapter_ids
        return False
    if effective_chapter_id is not None:
        return ev_ch is not None and int(ev_ch) == int(effective_chapter_id)
    if conversation_id is not None:
        return ev_conv is not None and int(ev_conv) == int(conversation_id)
    return True


async def _load_scoped_l1_records(
    db,
    uid: int,
    *,
    now_utc: datetime,
    now_db: datetime,
    goal_id: int | None,
    task_id: int | None,
    goal_mids: set[int],
    goal_ch_ids: set[int],
    effective_material_id: int | None,
    effective_chapter_id: int | None,
    conversation_id: int | None,
    active_scope_base: str,
) -> tuple[list[OpenEvidenceRecord], dict[str, int], dict[str, str]]:
    """Load recent 14-day reversible L1/L1.5 teaching evidence strictly within scope."""
    window_floor_db = to_db_utc(now_utc - timedelta(days=_OPEN_WINDOW_DAYS + 1))

    material_chapter_ids: set[int] = set()
    if goal_id is None and effective_material_id is not None:
        rows = (
            await db.scalars(
                select(Chapter.id)
                .join(Material, Material.id == Chapter.material_id)
                .where(Material.user_id == int(uid), Chapter.material_id == int(effective_material_id))
            )
        ).all()
        material_chapter_ids = {int(cid) for cid in rows}

    events = list(
        (
            await db.scalars(
                select(LearningEvent)
                .where(
                    LearningEvent.user_id == int(uid),
                    LearningEvent.event_type == "practice.answered",
                    LearningEvent.source.in_(COACH_PRACTICE_SOURCES),
                    LearningEvent.timestamp >= window_floor_db,
                )
                .order_by(LearningEvent.timestamp.desc(), LearningEvent.id.desc())
                .limit(128)
            )
        ).all()
    )

    records: list[OpenEvidenceRecord] = []
    attempt_to_event_id: dict[str, int] = {}
    attempt_to_dim: dict[str, str] = {}

    for ev in events:
        if not _event_in_open_scope(
            ev,
            goal_id=goal_id,
            task_id=task_id,
            goal_mids=goal_mids,
            goal_ch_ids=goal_ch_ids,
            effective_material_id=effective_material_id,
            effective_chapter_id=effective_chapter_id,
            conversation_id=conversation_id,
            material_chapter_ids=material_chapter_ids,
        ):
            continue
        data = ev.event_data or {}
        raw_cid = data.get("concept_id")
        if not isinstance(raw_cid, int):
            continue
        attempt_id = str(data.get("attempt_id") or f"coach_event:{ev.id}")
        turn_seq = int(data["turn_seq"]) if data.get("turn_seq") is not None else int(ev.id)
        obs_dt = _parse_iso_utc(data.get("observed_at"), ev.timestamp)
        eval_dt = _parse_iso_utc(data.get("evaluated_at"), obs_dt)
        criterion_version = str(data.get("criterion_version") or "l1-open-v1")
        hint = _safe_hint(data.get("hint_exposure"))
        revoked = bool(data.get("revoked", False))
        outcome = _extract_outcome(data)
        dim = str(data.get("dimension") or "default").strip() or "default"
        facets = _extract_learner_facets(
            data,
            attempt_id=attempt_id,
            turn_seq=turn_seq,
            observed_at=obs_dt,
            default_hint=hint,
            criterion_version=criterion_version,
            revoked=revoked,
        )
        covered_pts = tuple(str(p) for p in (data.get("covered_points") or ()) if str(p))
        omitted_pts = tuple(str(p) for p in (data.get("omitted_points") or ()) if str(p))
        rec_scope = f"{active_scope_base}|dim:{dim}"
        records.append(
            OpenEvidenceRecord(
                attempt_id=attempt_id,
                turn_seq=turn_seq,
                observed_at=obs_dt,
                evaluated_at=eval_dt,
                criterion_version=criterion_version,
                concept_id=raw_cid,
                scope_key=rec_scope,
                revoked=revoked,
                outcome=outcome,
                facets=facets,
                hint_exposure=hint,
                source_type="l1_open",
                misconception_key=data.get("misconception_key"),
                covered_points=covered_pts,
                omitted_points=omitted_pts,
                l2_passed=None,
            )
        )
        attempt_to_event_id[attempt_id] = int(ev.id)
        attempt_to_dim[attempt_id] = dim

    # Defensively also read any indirect L1 LearnerEvidence rows (source_type="coach_l1_feedback")
    # without ever touching or promoting into direct L2 rows.
    indirect_rows = (
        await db.execute(
            select(LearnerEvidence, LearningEvent)
            .outerjoin(LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id)
            .where(
                LearnerEvidence.user_id == int(uid),
                LearnerEvidence.evidence_category == "indirect",
                LearnerEvidence.source_type == COACH_L1_SOURCE_TYPE,
                LearnerEvidence.observed_at >= window_floor_db,
                LearnerEvidence.observed_at <= now_db,
            )
            .order_by(LearnerEvidence.observed_at.desc(), LearnerEvidence.id.desc())
            .limit(64)
        )
    ).all()
    for ev_row, linked_event in indirect_rows:
        data = ev_row.payload or {}
        if linked_event is not None:
            if not _event_in_open_scope(
                linked_event,
                goal_id=goal_id,
                task_id=task_id,
                goal_mids=goal_mids,
                goal_ch_ids=goal_ch_ids,
                effective_material_id=effective_material_id,
                effective_chapter_id=effective_chapter_id,
                conversation_id=conversation_id,
                material_chapter_ids=material_chapter_ids,
            ):
                continue
        else:
            ev_goal = data.get("goal_id")
            if goal_id is not None:
                if ev_goal is not None and int(ev_goal) != int(goal_id):
                    continue
                if ev_goal is None:
                    ev_mat = data.get("material_id")
                    ev_ch = data.get("chapter_id")
                    if not (
                        (ev_mat is not None and int(ev_mat) in goal_mids)
                        or (ev_ch is not None and int(ev_ch) in goal_ch_ids)
                    ):
                        continue
            elif ev_goal is not None:
                continue

        attempt_id = str(data.get("attempt_id") or f"coach_l1_row:{ev_row.id}")
        turn_seq = int(data["turn_seq"]) if data.get("turn_seq") is not None else int(ev_row.id)
        obs_dt = _parse_iso_utc(data.get("observed_at"), ev_row.observed_at)
        eval_dt = _parse_iso_utc(data.get("evaluated_at"), obs_dt)
        criterion_version = str(data.get("criterion_version") or "l1-open-v1")
        hint = _safe_hint(data.get("hint_exposure"))
        revoked = bool(data.get("revoked", False))
        outcome = _extract_outcome(data)
        dim = str(data.get("dimension") or ev_row.dimension or "default").strip() or "default"
        facets = _extract_learner_facets(
            data,
            attempt_id=attempt_id,
            turn_seq=turn_seq,
            observed_at=obs_dt,
            default_hint=hint,
            criterion_version=criterion_version,
            revoked=revoked,
        )
        rec_scope = f"{active_scope_base}|dim:{dim}"
        records.append(
            OpenEvidenceRecord(
                attempt_id=attempt_id,
                turn_seq=turn_seq,
                observed_at=obs_dt,
                evaluated_at=eval_dt,
                criterion_version=criterion_version,
                concept_id=int(ev_row.concept_id),
                scope_key=rec_scope,
                revoked=revoked,
                outcome=outcome,
                facets=facets,
                hint_exposure=hint,
                source_type="l1_open",
                misconception_key=data.get("misconception_key"),
                covered_points=tuple(str(p) for p in (data.get("covered_points") or ()) if str(p)),
                omitted_points=tuple(str(p) for p in (data.get("omitted_points") or ()) if str(p)),
                l2_passed=None,
            )
        )
        if ev_row.source_event_id is not None and attempt_id not in attempt_to_event_id:
            attempt_to_event_id[attempt_id] = int(ev_row.source_event_id)
        attempt_to_dim.setdefault(attempt_id, dim)

    return records, attempt_to_event_id, attempt_to_dim


async def teaching_move(
    db,
    uid,
    *,
    goal_id,
    task_id,
    topic,
    adjustment,
    now,
    material_id: int | None = None,
    chapter_id: int | None = None,
    conversation_id: int | None = None,
    prior_turn_concept_id: int | None = None,
    dimension: str | None = None,
):
    """Choose at most one instructional move; scoped evidence never certifies a whole lesson."""
    text = (topic or "").strip()[:240]
    turn = parse_turn_intent(text)
    if turn.intent == "direct_answer":
        return {"move": "answer_directly", "questions": 0}
    if turn.intent == "stop" or turn.available_minutes == 0:
        return {"move": "pause", "questions": 0}
    if turn.intent == "explicit_topic" and turn.direct_style:
        return {"move": "answer_directly", "questions": 0}
    if turn.available_minutes is not None and turn.available_minutes <= 10:
        return {"move": "short_example", "questions": 0, "minutes": turn.available_minutes}
    if turn.intent == "explicit_topic" and turn.no_quiz:
        return {"move": "worked_example", "questions": 0}

    now_utc = to_utc(now)
    now_db = to_db_utc(now)

    effective_material_id = int(material_id) if material_id is not None else None
    effective_chapter_id = int(chapter_id) if chapter_id is not None else None
    if conversation_id is not None:
        conv = await db.scalar(
            select(ChatConversation).where(
                ChatConversation.id == int(conversation_id),
                ChatConversation.user_id == int(uid),
            )
        )
        if conv is not None:
            if effective_chapter_id is None and conv.chapter_id is not None:
                effective_chapter_id = int(conv.chapter_id)
            if effective_material_id is None and conv.material_id is not None:
                effective_material_id = int(conv.material_id)
    if effective_chapter_id is not None and effective_material_id is None:
        ch_mat = await db.scalar(
            select(Chapter.material_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(Chapter.id == effective_chapter_id, Material.user_id == int(uid))
        )
        if ch_mat is not None:
            effective_material_id = int(ch_mat)

    goal: Goal | None = None
    goal_mids: set[int] = set()
    goal_ch_ids: set[int] = set()
    if goal_id is not None:
        goal, goal_mids, goal_ch_ids = await _resolve_goal_scope_assets(db, int(uid), int(goal_id))
        if goal is None:
            return {"move": "worked_example" if (text and not is_resume_request(text)) else "active_recall", "questions": 1}

    # D05 concept resolution (explicit ID -> confirmed Concept/Alias -> unique anaphora -> local).
    resolved = await resolve_concept_for_open_turn(
        db,
        int(uid),
        text=text,
        goal_id=goal_id,
        material_id=effective_material_id,
        chapter_id=effective_chapter_id,
        prior_turn_concept_id=prior_turn_concept_id,
    )
    if resolved.ambiguous:
        return {"move": "worked_example", "questions": 1, "concept_ambiguous": True, "evidence_tier": "none"}

    # (a) Existing verified L2 LearnerEvidence (strictly owner- & goal-scoped).
    l2_facts = []
    if goal_id is not None:
        query = (
            select(
                LearnerEvidence.id,
                LearnerEvidence.concept_id,
                Concept.name,
                LearnerEvidence.score,
                LearnerEvidence.source_event_id,
                LearnerEvidence.source_type,
                LearnerEvidence.observed_at,
                LearnerEvidence.dimension,
            )
            .join(Concept, Concept.id == LearnerEvidence.concept_id)
            .join(LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id)
            .where(
                Concept.user_id == uid,
                LearnerEvidence.user_id == uid,
                LearningEvent.user_id == uid,
                Concept.review_status == "confirmed",
                LearningEvent.goal_id == goal_id,
                LearningEvent.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED,
                LearningEvent.source == "first_party_outcome",
                LearnerEvidence.evidence_category == "direct",
                LearnerEvidence.source_type.in_(("output_evaluation", "outcome_retest")),
                LearnerEvidence.observed_at <= now_db,
                LearnerEvidence.payload["hint_exposure"].as_string() == "none",
            )
            .order_by(LearnerEvidence.observed_at.desc(), LearnerEvidence.id.desc())
            .limit(64)
        )
        if task_id is not None:
            query = query.where(LearningEvent.task_id == task_id)
        l2_facts = (await db.execute(query)).all()

    # (b) Recent 14-day reversible L1/L1.5 teaching evidence (strictly owner- & scope-isolated).
    active_scope_base = build_open_scope_key(
        goal_id=goal_id,
        material_id=effective_material_id,
        chapter_id=effective_chapter_id,
        conversation_id=conversation_id,
    )
    l1_records, attempt_to_event_id, attempt_to_dim = await _load_scoped_l1_records(
        db,
        int(uid),
        now_utc=now_utc,
        now_db=now_db,
        goal_id=goal_id,
        task_id=task_id,
        goal_mids=goal_mids,
        goal_ch_ids=goal_ch_ids,
        effective_material_id=effective_material_id,
        effective_chapter_id=effective_chapter_id,
        conversation_id=conversation_id,
        active_scope_base=active_scope_base,
    )

    # Determine target concept without leaking prior failures across unrelated concepts.
    target_concept_id: int | None = resolved.concept_id
    if target_concept_id is None and conversation_id and effective_chapter_id:
        revisited = await revisited_exercise(db, uid, conversation_id, effective_chapter_id, text, now=now_db)
        if revisited:
            prior, _ = revisited
            if (prior.get('goal_id') in (None, goal_id) and prior.get('task_id') in (None, task_id)
                    and prior.get('material_id') == effective_material_id
                    and any(r.attempt_id == prior.get('attempt_id') and not r.revoked for r in l1_records)):
                target_concept_id = prior['concept_id']
    if target_concept_id is None and (not text or is_resume_request(text)):
        latest_l2_choice = (to_utc(l2_facts[0].observed_at), int(l2_facts[0].concept_id)) if l2_facts else None
        # Compute latest substantive non-revoked L1 concept inside window.
        l1_any_signal = derive_open_teaching_signal(
            l1_records,
            now=now_utc,
            window_days=_OPEN_WINDOW_DAYS,
        )
        active_l1_sub = [
            rec for rec in l1_any_signal.merged_state.active_records if rec.outcome != "unknown"
        ]
        latest_l1_choice = (
            (to_utc(active_l1_sub[-1].observed_at), int(active_l1_sub[-1].concept_id))
            if active_l1_sub
            else None
        )
        if latest_l2_choice is not None and latest_l1_choice is not None:
            target_concept_id = (
                latest_l2_choice[1] if latest_l2_choice[0] >= latest_l1_choice[0] else latest_l1_choice[1]
            )
        elif latest_l2_choice is not None:
            target_concept_id = latest_l2_choice[1]
        elif latest_l1_choice is not None:
            target_concept_id = latest_l1_choice[1]

    if target_concept_id is not None:
        concept_l1 = [rec for rec in l1_records if rec.concept_id == target_concept_id]
        explicit_dim = (dimension or "").strip() or None
        if explicit_dim is not None:
            target_dim = explicit_dim
        else:
            # Determine latest active substantive dimension so switching dimensions does not
            # carry over the prior dimension's contradiction streak.
            probe_signal = derive_open_teaching_signal(
                concept_l1,
                now=now_utc,
                concept_id=target_concept_id,
                window_days=_OPEN_WINDOW_DAYS,
            )
            probe_sub = [
                rec for rec in probe_signal.merged_state.active_records if rec.outcome != "unknown"
            ]
            target_dim = (
                attempt_to_dim.get(probe_sub[-1].attempt_id, "default")
                if probe_sub
                else "default"
            )
        dim_scope_key = f"{active_scope_base}|dim:{target_dim}"

        l1_signal = derive_open_teaching_signal(
            concept_l1,
            now=now_utc,
            concept_id=target_concept_id,
            scope_key=dim_scope_key,
            window_days=_OPEN_WINDOW_DAYS,
        )
        active_l1_sub = [
            rec for rec in l1_signal.merged_state.active_records if rec.outcome != "unknown"
        ]
        latest_sub_l1 = active_l1_sub[-1] if active_l1_sub else None

        scoped_l2 = [
            f
            for f in l2_facts
            if int(f.concept_id) == target_concept_id
            and (
                explicit_dim is None
                or explicit_dim == "default"
                or (f.dimension or "").strip() == explicit_dim
            )
        ]

        # Newer (or sole) verified L2 always wins: L1 never overrides a newer verified L2 result.
        if scoped_l2 and (
            latest_sub_l1 is None
            or to_utc(scoped_l2[0].observed_at) >= to_utc(latest_sub_l1.observed_at)
        ):
            latest_l2 = scoped_l2[0]
            failures = 0
            for fact in scoped_l2:
                if fact.score != 0:
                    break
                failures += 1
            if failures:
                move = "prerequisite_probe" if failures >= 2 else "contrastive_examples"
            else:
                move = "spaced_transfer" if latest_l2.source_type == "outcome_retest" else "fade_support"
            return {
                "move": move,
                "concept_id": target_concept_id,
                "basis_event_id": latest_l2.source_event_id,
                "questions": 1,
                "evidence_tier": "L2",
                "preserves_l2_result": True,
            }

        # L1 is strictly newer than an earlier L2: merge via derive_open_teaching_signal so any
        # conflict preserves the L2 formal result while flagging needs_clarification.
        if scoped_l2 and latest_sub_l1 is not None:
            latest_l2 = scoped_l2[0]
            min_l1_seq = min((r.turn_seq for r in concept_l1), default=1)
            l2_obs_utc = to_utc(latest_l2.observed_at)
            l2_record = OpenEvidenceRecord(
                attempt_id=f"l2:{latest_l2.source_event_id}:{latest_l2.id}",
                turn_seq=min(0, min_l1_seq - 1),
                observed_at=l2_obs_utc,
                evaluated_at=l2_obs_utc,
                criterion_version="l2-verified-v1",
                concept_id=target_concept_id,
                scope_key=dim_scope_key,
                revoked=False,
                outcome="covered" if float(latest_l2.score) != 0.0 else "contradicted",
                hint_exposure="none",
                source_type="l2_verified",
                l2_passed=(float(latest_l2.score) != 0.0),
            )
            combined_signal = derive_open_teaching_signal(
                [l2_record, *concept_l1],
                now=now_utc,
                concept_id=target_concept_id,
                scope_key=dim_scope_key,
                window_days=_OPEN_WINDOW_DAYS,
            )
            return {
                "move": combined_signal.recommended_move,
                "concept_id": target_concept_id,
                "basis_event_id": attempt_to_event_id.get(latest_sub_l1.attempt_id, latest_l2.source_event_id),
                "basis_attempt_ids": list(combined_signal.basis_attempt_ids),
                "questions": combined_signal.allow_questions,
                "evidence_tier": "L1",
                "reason": combined_signal.reason,
                "consecutive_contradictions": combined_signal.consecutive_contradictions,
                "last_hint_exposure": combined_signal.last_hint_exposure,
                "shift_to_uncovered_boundary": combined_signal.shift_to_uncovered_boundary,
                "target_uncovered_points": list(combined_signal.target_uncovered_points),
                "target_uncovered_facets": list(combined_signal.target_uncovered_facets),
                "needs_clarification": combined_signal.needs_clarification,
                "preserves_l2_result": combined_signal.preserves_l2_result,
                "can_claim_independent": combined_signal.can_claim_independent,
                "does_not_alter_l2_or_fsrs": True,
            }

        # Pure L1/L1.5 textbook open evidence path (works even with 0 question bank and 0 verified passes).
        if latest_sub_l1 is not None:
            return {
                "move": l1_signal.recommended_move,
                "concept_id": target_concept_id,
                "basis_event_id": attempt_to_event_id.get(latest_sub_l1.attempt_id),
                "basis_attempt_ids": list(l1_signal.basis_attempt_ids),
                "questions": l1_signal.allow_questions,
                "evidence_tier": "L1",
                "reason": l1_signal.reason,
                "consecutive_contradictions": l1_signal.consecutive_contradictions,
                "last_hint_exposure": l1_signal.last_hint_exposure,
                "shift_to_uncovered_boundary": l1_signal.shift_to_uncovered_boundary,
                "target_uncovered_points": list(l1_signal.target_uncovered_points),
                "target_uncovered_facets": list(l1_signal.target_uncovered_facets),
                "needs_clarification": l1_signal.needs_clarification,
                "preserves_l2_result": l1_signal.preserves_l2_result,
                "can_claim_independent": False,
                "does_not_alter_l2_or_fsrs": True,
            }

    if text and not is_resume_request(text):
        result: dict[str, Any] = {"move": "worked_example", "questions": 1}
        if target_concept_id is not None:
            result["concept_id"] = target_concept_id
        return result
    if adjustment and task_id and not l2_facts:
        return {"move": adjustment["method"], "questions": 1}
    if target_concept_id is not None:
        return {"move": "worked_example", "concept_id": target_concept_id, "questions": 1}
    return {"move": "active_recall", "questions": 1}

@dataclass(frozen=True)
class TeachingEvidence:
    verified_independent_failures: int = 0
    verified_independent_passes: int = 0
    failures_since_verified_pass: int = 0
    latest_retest_status: str | None = None
    latest_retest_quality: str | None = None
    latest_retest_without_hints: bool | None = None
    latest_assessment_mode: str | None = None
    pending_remediation: int = 0


async def scoped_teaching_adjustment(db, user_id: int, goal_id: int, task_id: int | None, *, pending_remediation: int = 0) -> dict:
    """Inspect only this owner\'s evidence; no prompt text or answers leave SQL."""
    query = select(
        OutcomeRetest.status, OutcomeRetest.evidence_quality,
        OutcomeRetest.answer_without_hints, OutcomeRetest.mode,
    ).where(OutcomeRetest.user_id == user_id, OutcomeRetest.goal_id == goal_id,
            OutcomeRetest.status.in_(("passed", "failed", "awaiting_review")))
    if task_id is not None:
        query = query.where(OutcomeRetest.task_id == task_id)
    rows = (await db.execute(query.order_by(
        OutcomeRetest.completed_at.desc(), OutcomeRetest.id.desc()).limit(32))).all()
    valid_failures = sum(status == "failed" and quality == "answer_key" and without is True
                         for status, quality, without, _mode in rows)
    valid_passes = sum(status == "passed" and quality == "answer_key" and without is True
                      for status, quality, without, _mode in rows)
    failure_streak = 0
    for status, quality, without, _mode in rows:
        if quality != "answer_key" or without is not True:
            continue
        if status == "passed":
            break
        failure_streak += status == "failed"
    last = rows[0] if rows else (None, None, None, None)
    return adapt_teaching(TeachingEvidence(
        verified_independent_failures=valid_failures,
        verified_independent_passes=valid_passes,
        failures_since_verified_pass=failure_streak,
        latest_retest_status=last[0], latest_retest_quality=last[1],
        latest_retest_without_hints=last[2], latest_assessment_mode=last[3],
        pending_remediation=pending_remediation,
    ))


def adapt_teaching(evidence: TeachingEvidence) -> dict:
    """Policy label is not a diagnosis. Never infer a cognitive root cause."""
    failed = max(0, min(int(evidence.verified_independent_failures), 100))
    passed = max(0, min(int(evidence.verified_independent_passes), 100))
    failure_streak = max(0, min(int(evidence.failures_since_verified_pass), failed))
    latest_status = evidence.latest_retest_status
    quality = evidence.latest_retest_quality
    independent = evidence.latest_retest_without_hints is True
    verified = quality == "answer_key" and independent

    if evidence.pending_remediation > 0:
        method, next_step = "complete_bounded_remediation", "finish_existing_tasks"
    elif latest_status == "failed" and verified:
        method = "prerequisite_probe" if failure_streak >= 2 else "contrastive_examples"
        next_step = "review_evidence_then_confirm_remediation"
    elif latest_status == "passed" and verified:
        method, next_step = "spaced_transfer", "plan_future_independent_check"
    elif latest_status == "awaiting_review" or (latest_status in ("failed", "passed") and not verified):
        method, next_step = "independent_evidence_check", "request_verification"
    elif failure_streak:
        method, next_step = "contrastive_examples", "review_evidence_then_confirm_remediation"
    else:
        method, next_step = "active_recall", "continue_goal"

    return {
        "strategy_version": "teaching-adjustment-beta-v1",
        "method": method,
        "next_step": next_step,
        "independent_failures": failed,
        "independent_passes": passed,
        "failures_since_verified_pass": failure_streak,
        "root_cause": "unknown",
        "cause_requires_confirmation": True,
        "max_daily_remediation": 2,
        "requires_explicit_plan_confirmation": True,
        "goal_exam_verified": bool(latest_status == "passed" and verified and evidence.latest_assessment_mode in ("past_exam", "source_based")),
        "skill_mastery_verified": False,
        "source": "verified_assessment_metadata_only",
    }
