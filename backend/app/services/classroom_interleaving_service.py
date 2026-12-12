"""G5 Classroom Natural Review Interleaving, Unit Teaching Budget & Review Triage Wiring.

Implements C21-C24 and D18 rules:
- ``select_natural_interleave_candidate``: strictly scoped, read-only candidate selector
  with priority (1) current concept -> (2) explicit prerequisite -> (3) directly related
  chapter ONLY when concept-relevant. Never updates intervals on show/skip and occupies
  the unit's single follow-up slot (``replaces_note_probe = True``).
- ``compute_unit_teaching_budget``: pure deterministic budget & stall-recovery calculator
  (0 DB calls, 0 LLM calls, 0 clock reads).
- ``evaluate_concept_review_triage``: DB adapter wrapping
  ``open_learning_evidence.classify_review_triage`` so repetitive flashcards pause only
  on verified stable mechanism misconceptions while preserving original cards, due dates,
  formal retests, and manual entries.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.anki import AnkiCard
from app.models.concept import ConceptEdge, ConceptLink
from app.models.goal import Goal, Task
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.coach_answer_feedback import build_open_scope_key
from app.services.learning_candidates import goal_material_ids
from app.services.learning_event_service import record_learning_event
from app.services.open_learning_evidence import (
    HintExposure,
    ReviewTriageDecision,
    ReviewTriageEvent,
    classify_review_triage,
)
from app.services.review_due_count import due_reviews_where
from app.utils.utc import to_db_utc, to_utc, to_utc_iso

MIN_INTERLEAVE_MINUTES = 2
ANKI_ESTIMATED_MINUTES = 2
WRONG_QUESTION_ESTIMATED_MINUTES = 4

MAX_FOLLOWUPS_PER_TURN = 1
MAX_DEEP_POINTS_PER_UNIT = 2

STALL_MODALITY_SWITCH_OPTIONS: tuple[str, ...] = (
    "diagram",
    "table",
    "anchor_case",
    "stepwise_derivation",
)
STALL_RECOVERY_SEQUENCE: tuple[str, ...] = (
    "switch_modality",
    "check_prerequisite",
    "real_substep",
    "return_to_original_problem",
)
SHARED_BUDGET_CATEGORIES: tuple[str, ...] = (
    "prediction",
    "warmup",
    "contrast",
    "interleave",
)

REVIEW_TRIAGE_SIGNAL_EVENT = "review.triage.signal"
_TRIAGE_SOURCE_EVENT_TYPES: tuple[str, ...] = (
    "practice.answered",
    "review.completed",
    REVIEW_TRIAGE_SIGNAL_EVENT,
)
_VALID_HINT_EXPOSURES: frozenset[str] = frozenset(
    {"none", "light", "heavy", "solution_revealed", "unknown"}
)


def _parse_utc_dt(value: datetime | str | None, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, str) and value.strip():
        try:
            return to_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
        except ValueError:
            pass
    return to_utc(fallback)


def _normalize_hint_exposure(event_type: str, data: dict[str, Any]) -> HintExposure:
    raw = str(data.get("hint_exposure") or "").strip().lower()
    if raw in _VALID_HINT_EXPOSURES:
        return raw  # type: ignore[return-value]
    if data.get("answer_revealed_before_attempt") is True:
        return "solution_revealed"
    if data.get("used_hint") is True:
        return "light"
    if data.get("used_hint") is False:
        return "none"
    if event_type == "review.completed" and data.get("verification") == "assisted":
        return "light"
    return "unknown"


def _event_scope_key(event: LearningEvent, data: dict[str, Any]) -> str | None:
    explicit = str(data.get("scope_key") or "").strip()
    if explicit:
        return explicit
    goal_id = event.goal_id if event.goal_id is not None else data.get("goal_id")
    material_id = event.material_id if event.material_id is not None else data.get("material_id")
    chapter_id = event.chapter_id if event.chapter_id is not None else data.get("chapter_id")
    conversation_id = data.get("conversation_id")
    if goal_id is None and material_id is None and chapter_id is None and conversation_id is None:
        return None
    return build_open_scope_key(
        goal_id=int(goal_id) if goal_id is not None else None,
        material_id=int(material_id) if material_id is not None else None,
        chapter_id=int(chapter_id) if chapter_id is not None else None,
        conversation_id=int(conversation_id) if conversation_id is not None else None,
    )


def _learning_event_to_triage_event(
    event: LearningEvent,
    *,
    concept_id: int,
    scope_key: str,
) -> ReviewTriageEvent | None:
    data = event.event_data if isinstance(event.event_data, dict) else {}
    raw_cid = data.get("concept_id")
    if raw_cid is None:
        return None
    try:
        ev_concept_id = int(raw_cid)
    except (TypeError, ValueError):
        return None
    if ev_concept_id != int(concept_id):
        return None

    ev_scope = _event_scope_key(event, data)
    if ev_scope != scope_key:
        return None

    hint_exposure = _normalize_hint_exposure(str(event.event_type or ""), data)
    facets = data.get("facets") if isinstance(data.get("facets"), list) else []
    rubric_points = data.get("rubric_points") if isinstance(data.get("rubric_points"), list) else []

    learner_explained_conditions = any(
        isinstance(f, dict)
        and str(f.get("attributed_to") or "learner") == "learner"
        and str(f.get("facet") or "") in ("conditions", "mechanism")
        and str(f.get("verdict") or "") == "covered"
        for f in facets
    )
    explained_conditions = bool(data.get("explained_conditions")) or learner_explained_conditions

    verdict = str(data.get("verdict") or "").strip().lower()
    outcome = str(data.get("outcome") or "").strip().lower()
    eff_quality = data.get("effective_quality") if data.get("effective_quality") is not None else data.get("quality")
    recalled_after_light_hint = bool(data.get("recalled_after_light_hint")) or (
        hint_exposure == "light"
        and (
            verdict == "correct"
            or outcome == "covered"
            or (
                str(event.event_type or "") == "review.completed"
                and isinstance(eff_quality, (int, float))
                and eff_quality >= 3
            )
        )
    )

    misconception_key = str(
        data.get("mechanism_misconception_key") or data.get("misconception_key") or ""
    ).strip() or None

    has_corroboration = (
        bool(data.get("has_corroborating_explanation_evidence"))
        or bool(facets)
        or bool(rubric_points)
        or bool(data.get("explanation_evidence"))
    )

    attempt_id = str(data.get("attempt_id") or f"event:{event.id}").strip()
    observed_at = _parse_utc_dt(data.get("observed_at"), event.timestamp)
    turn_seq_raw = data.get("turn_seq")
    try:
        turn_seq = int(turn_seq_raw) if turn_seq_raw is not None else int(event.id or 0)
    except (TypeError, ValueError):
        turn_seq = int(event.id or 0)

    return ReviewTriageEvent(
        attempt_id=attempt_id,
        observed_at=observed_at,
        concept_id=int(concept_id),
        scope_key=scope_key,
        hint_exposure=hint_exposure,
        recalled_after_light_hint=recalled_after_light_hint,
        explained_conditions=explained_conditions,
        mechanism_misconception_key=misconception_key,
        explicit_non_understanding=bool(data.get("explicit_non_understanding")),
        has_corroborating_explanation_evidence=has_corroboration,
        is_silence=bool(data.get("is_silence")),
        is_phrasing_difficulty=bool(data.get("is_phrasing_difficulty")),
        is_missing_explanation=bool(data.get("is_missing_explanation")),
        repaired_explained_difference=bool(data.get("repaired_explained_difference")),
        user_corrected_override=bool(data.get("user_corrected_override")),
        revoked=bool(data.get("revoked")),
        turn_seq=turn_seq,
    )


def _decision_to_dict(decision: ReviewTriageDecision, *, evaluated_event_count: int) -> dict[str, Any]:
    return {
        "triage": decision.triage,
        "reason": decision.reason,
        "concept_id": decision.concept_id,
        "scope_key": decision.scope_key,
        "misconception_key": decision.misconception_key,
        "basis_attempt_ids": list(decision.basis_attempt_ids),
        "preserve_original_card": decision.preserve_original_card,
        "preserve_due_date": decision.preserve_due_date,
        "preserve_manual_entry": decision.preserve_manual_entry,
        "preserve_formal_retest": decision.preserve_formal_retest,
        "no_early_credit": decision.no_early_credit,
        "schedule_as_assisted": decision.schedule_as_assisted,
        "temporarily_pause_repetitive_flashcards": decision.temporarily_pause_repetitive_flashcards,
        "recommended_repair_move": decision.recommended_repair_move,
        "expired_to_normal": decision.expired_to_normal,
        "evaluated_event_count": evaluated_event_count,
    }


async def record_review_triage_signal(
    db: AsyncSession,
    user_id: int,
    *,
    concept_id: int,
    scope_key: str,
    attempt_id: str,
    observed_at: datetime,
    hint_exposure: HintExposure = "unknown",
    recalled_after_light_hint: bool = False,
    explained_conditions: bool = False,
    mechanism_misconception_key: str | None = None,
    explicit_non_understanding: bool = False,
    has_corroborating_explanation_evidence: bool = False,
    is_silence: bool = False,
    is_phrasing_difficulty: bool = False,
    is_missing_explanation: bool = False,
    repaired_explained_difference: bool = False,
    user_corrected_override: bool = False,
    revoked: bool = False,
    turn_seq: int = 0,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
) -> dict[str, Any]:
    """Persist a scoped, non-destructive review triage observation without altering FSRS or cards."""
    clean_attempt = str(attempt_id).strip()
    if not clean_attempt:
        raise ValueError("attempt_id is required")
    dedupe_suffix = "revoked" if revoked else "obs"
    dedupe_key = f"triage:{scope_key}:{int(concept_id)}:{clean_attempt}:{dedupe_suffix}"[:160]
    payload: dict[str, Any] = {
        "attempt_id": clean_attempt,
        "concept_id": int(concept_id),
        "scope_key": scope_key,
        "observed_at": to_utc_iso(observed_at),
        "hint_exposure": hint_exposure,
        "recalled_after_light_hint": bool(recalled_after_light_hint),
        "explained_conditions": bool(explained_conditions),
        "mechanism_misconception_key": (mechanism_misconception_key or "").strip() or None,
        "explicit_non_understanding": bool(explicit_non_understanding),
        "has_corroborating_explanation_evidence": bool(has_corroborating_explanation_evidence),
        "is_silence": bool(is_silence),
        "is_phrasing_difficulty": bool(is_phrasing_difficulty),
        "is_missing_explanation": bool(is_missing_explanation),
        "repaired_explained_difference": bool(repaired_explained_difference),
        "user_corrected_override": bool(user_corrected_override),
        "revoked": bool(revoked),
        "turn_seq": int(turn_seq),
        "does_not_alter_l2_or_fsrs": True,
    }
    return await record_learning_event(
        db,
        int(user_id),
        REVIEW_TRIAGE_SIGNAL_EVENT,
        source="classroom_interleaving",
        payload=payload,
        goal_id=goal_id,
        material_id=material_id,
        chapter_id=chapter_id,
        dedupe_key=dedupe_key,
        occurred_at=observed_at,
    )


async def evaluate_concept_review_triage(
    db: AsyncSession,
    user_id: int,
    *,
    concept_id: int,
    scope_key: str,
    now: datetime,
    tz_name: str = "UTC",
    extra_events: Sequence[ReviewTriageEvent] = (),
) -> dict[str, Any]:
    """Evaluate review triage for `(user_id, concept_id, scope_key)` via ``classify_review_triage``.

    Distinguishes retrieval difficulty (``keep_review_assisted``) from stable mechanism
    misconception (``repair``), always preserving the original card, due date, formal
    retests, and manual review entry. Clears automatically when repaired, user-overridden,
    revoked, or when the next local calendar day arrives.
    """
    uid = int(user_id)
    cid = int(concept_id)
    now_db = to_db_utc(now)

    rows = (
        await db.scalars(
            select(LearningEvent)
            .where(
                LearningEvent.user_id == uid,
                LearningEvent.event_type.in_(_TRIAGE_SOURCE_EVENT_TYPES),
                LearningEvent.timestamp <= now_db,
            )
            .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
        )
    ).all()

    triage_events: list[ReviewTriageEvent] = []
    for row in rows:
        converted = _learning_event_to_triage_event(row, concept_id=cid, scope_key=scope_key)
        if converted is not None:
            triage_events.append(converted)

    if extra_events:
        triage_events.extend(extra_events)

    decision = classify_review_triage(
        triage_events,
        concept_id=cid,
        scope_key=scope_key,
        now=now,
        tz_name=tz_name,
    )
    return _decision_to_dict(decision, evaluated_event_count=len(triage_events))


def compute_unit_teaching_budget(
    *,
    turn_questions_used: int = 0,
    unit_deep_points: int = 0,
    consecutive_stalls: int = 0,
    user_wants_direct_answer: bool = False,
    user_tired_or_declined: bool = False,
    has_current_unit_output: bool = False,
    has_prior_foundation: bool = False,
    pretest_used: bool = False,
) -> dict[str, Any]:
    """Pure deterministic unit follow-up, pre-test, and stall-recovery budget calculator.

    Guarantees:
    - 0 DB calls, 0 LLM calls, 0 network calls, 0 implicit clock reads.
    - Enforces at most 1 teaching follow-up per turn and 1-2 deep points per ordinary unit.
    - Prediction, warmup, contrast, and natural interleaving share the single turn budget.
    - Pre-test allowed once before a new concept when ``has_prior_foundation`` and budget
      permits; guess errors NEVER count as failure.
    - On 2 consecutive stalls: switches modality (diagram/table/anchor_case/stepwise_derivation)
      -> prerequisite check -> real sub-step -> return to original problem.
    - Stops probing immediately when user asks for direct answer or signals fatigue/decline.
    """
    used_turns = max(0, int(turn_questions_used))
    deep_used = max(0, int(unit_deep_points))
    stalls = max(0, int(consecutive_stalls))

    remaining_turn_followups = max(0, MAX_FOLLOWUPS_PER_TURN - used_turns)
    remaining_unit_deep_points = max(0, MAX_DEEP_POINTS_PER_UNIT - deep_used)

    # 1. Immediate stop conditions (C24: direct answer / tired / declined).
    if user_wants_direct_answer or user_tired_or_declined:
        action = "give_direct_answer" if user_wants_direct_answer else "respect_stop_or_rest"
        reason = "user_requested_direct_answer" if user_wants_direct_answer else "user_tired_or_declined"
        return {
            "action": action,
            "reason": reason,
            "stop_probing": True,
            "allow_followup_question": False,
            "allow_pretest": False,
            "allow_interleave": False,
            "allow_note_probe": False,
            "pretest_guess_error_counts_as_failure": False,
            "reuse_current_unit_output": bool(has_current_unit_output),
            "stall_recovery_required": False,
            "modality_switch_options": (),
            "recovery_sequence": (),
            "suggest_optional_short_break": bool(user_tired_or_declined),
            "no_freebie_or_forced_break": True,
            "max_followups_per_turn": MAX_FOLLOWUPS_PER_TURN,
            "max_deep_points_per_unit": MAX_DEEP_POINTS_PER_UNIT,
            "remaining_turn_followups": 0,
            "remaining_unit_deep_points": remaining_unit_deep_points,
            "shared_budget_categories": SHARED_BUDGET_CATEGORIES,
        }

    # 2. Two consecutive stalls -> explain key step & switch modality (C22/C23).
    if stalls >= 2:
        return {
            "action": "explain_key_step_and_switch_modality",
            "reason": "two_consecutive_stalls_recover",
            "stop_probing": False,
            "allow_followup_question": False,
            "allow_pretest": False,
            "allow_interleave": False,
            "allow_note_probe": False,
            "pretest_guess_error_counts_as_failure": False,
            "reuse_current_unit_output": bool(has_current_unit_output),
            "stall_recovery_required": True,
            "modality_switch_options": STALL_MODALITY_SWITCH_OPTIONS,
            "recovery_sequence": STALL_RECOVERY_SEQUENCE,
            "suggest_optional_short_break": False,
            "no_freebie_or_forced_break": True,
            "max_followups_per_turn": MAX_FOLLOWUPS_PER_TURN,
            "max_deep_points_per_unit": MAX_DEEP_POINTS_PER_UNIT,
            "remaining_turn_followups": 0,
            "remaining_unit_deep_points": remaining_unit_deep_points,
            "shared_budget_categories": SHARED_BUDGET_CATEGORIES,
        }

    # 3. Budget availability & C21 reuse / pre-test rules.
    slot_open = remaining_turn_followups > 0 and remaining_unit_deep_points > 0
    if has_current_unit_output:
        return {
            "action": "reuse_current_unit_output",
            "reason": "equivalent_output_already_present_in_unit",
            "stop_probing": False,
            "allow_followup_question": False,
            "allow_pretest": False,
            "allow_interleave": False,
            "allow_note_probe": False,
            "pretest_guess_error_counts_as_failure": False,
            "reuse_current_unit_output": True,
            "stall_recovery_required": False,
            "modality_switch_options": (),
            "recovery_sequence": (),
            "suggest_optional_short_break": False,
            "no_freebie_or_forced_break": True,
            "max_followups_per_turn": MAX_FOLLOWUPS_PER_TURN,
            "max_deep_points_per_unit": MAX_DEEP_POINTS_PER_UNIT,
            "remaining_turn_followups": remaining_turn_followups,
            "remaining_unit_deep_points": remaining_unit_deep_points,
            "shared_budget_categories": SHARED_BUDGET_CATEGORIES,
        }

    if not slot_open:
        reason = (
            "turn_followup_budget_exhausted"
            if remaining_turn_followups == 0
            else "unit_deep_points_budget_exhausted"
        )
        return {
            "action": "continue_explanation_without_probe",
            "reason": reason,
            "stop_probing": False,
            "allow_followup_question": False,
            "allow_pretest": False,
            "allow_interleave": False,
            "allow_note_probe": False,
            "pretest_guess_error_counts_as_failure": False,
            "reuse_current_unit_output": False,
            "stall_recovery_required": False,
            "modality_switch_options": (),
            "recovery_sequence": (),
            "suggest_optional_short_break": False,
            "no_freebie_or_forced_break": True,
            "max_followups_per_turn": MAX_FOLLOWUPS_PER_TURN,
            "max_deep_points_per_unit": MAX_DEEP_POINTS_PER_UNIT,
            "remaining_turn_followups": remaining_turn_followups,
            "remaining_unit_deep_points": remaining_unit_deep_points,
            "shared_budget_categories": SHARED_BUDGET_CATEGORIES,
        }

    allow_pretest = bool(has_prior_foundation and not pretest_used and stalls == 0)
    if stalls == 1:
        action = "contrastive_example_or_scaffold"
        reason = "single_stall_contrast_before_escalation"
    elif allow_pretest:
        action = "optional_short_pretest"
        reason = "prior_foundation_allows_single_pretest"
    else:
        action = "single_targeted_followup"
        reason = "within_unit_followup_budget"

    return {
        "action": action,
        "reason": reason,
        "stop_probing": False,
        "allow_followup_question": True,
        "allow_pretest": allow_pretest,
        "allow_interleave": True,
        "allow_note_probe": True,
        "pretest_guess_error_counts_as_failure": False,
        "pretest_target_seconds": 30 if allow_pretest else None,
        "reuse_current_unit_output": False,
        "stall_recovery_required": False,
        "modality_switch_options": (),
        "recovery_sequence": (),
        "suggest_optional_short_break": False,
        "no_freebie_or_forced_break": True,
        "max_followups_per_turn": MAX_FOLLOWUPS_PER_TURN,
        "max_deep_points_per_unit": MAX_DEEP_POINTS_PER_UNIT,
        "remaining_turn_followups": remaining_turn_followups,
        "remaining_unit_deep_points": remaining_unit_deep_points,
        "shared_budget_categories": SHARED_BUDGET_CATEGORIES,
    }


async def _goal_scope_sets(
    db: AsyncSession,
    uid: int,
    scope_goal_id: int,
) -> tuple[set[int], set[int], set[int]] | None:
    """Resolve `(material_ids, chapter_ids, concept_ids)` strictly belonging to ``scope_goal_id``."""
    goal = await db.scalar(
        select(Goal).where(Goal.id == int(scope_goal_id), Goal.user_id == uid)
    )
    if goal is None:
        return None

    material_ids: set[int] = set(await goal_material_ids(db, uid, goal))
    policy_mids = (
        await db.scalars(
            select(GoalOutcomePolicy.source_material_id).where(
                GoalOutcomePolicy.user_id == uid,
                GoalOutcomePolicy.goal_id == int(scope_goal_id),
                GoalOutcomePolicy.source_material_id.is_not(None),
            )
        )
    ).all()
    material_ids.update(int(mid) for mid in policy_mids if mid is not None)

    task_chapter_rows = (
        await db.execute(
            select(Task.chapter_id, Chapter.material_id)
            .join(Chapter, Chapter.id == Task.chapter_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(
                Task.goal_id == int(scope_goal_id),
                Material.user_id == uid,
                Task.chapter_id.is_not(None),
            )
        )
    ).all()
    chapter_ids: set[int] = set()
    for ch_id, mat_id in task_chapter_rows:
        if ch_id is not None:
            chapter_ids.add(int(ch_id))
        if mat_id is not None:
            material_ids.add(int(mat_id))

    if material_ids:
        mat_chapters = (
            await db.scalars(
                select(Chapter.id)
                .join(Material, Material.id == Chapter.material_id)
                .where(Material.user_id == uid, Chapter.material_id.in_(material_ids))
            )
        ).all()
        chapter_ids.update(int(cid) for cid in mat_chapters)

    concept_ids: set[int] = set()
    if chapter_ids:
        linked = (
            await db.scalars(
                select(ConceptLink.concept_id).where(
                    ConceptLink.user_id == uid,
                    ConceptLink.target_type == "chapter",
                    ConceptLink.target_id.in_(chapter_ids),
                )
            )
        ).all()
        concept_ids.update(int(cid) for cid in linked)

    return material_ids, chapter_ids, concept_ids


async def select_natural_interleave_candidate(
    db: AsyncSession,
    user_id: int,
    *,
    scope_goal_id: int | None = None,
    current_concept_ids: Sequence[int] = (),
    prereq_concept_ids: Sequence[int] = (),
    related_chapter_ids: Sequence[int] = (),
    remaining_minutes: int | float | None = None,
    now: datetime,
    already_interleaved_in_unit: bool = False,
    is_protected_or_deriving: bool = False,
    is_lookup_or_declined: bool = False,
    reserved_retest_question_ids: Sequence[int] = (),
    current_unit_answered_concept_ids: Sequence[int] = (),
    repair_concept_ids: Sequence[int] = (),
) -> dict[str, Any] | None:
    """Select at most ONE due, scope-safe natural interleave item for the current unit.

    Strict matching priority within the same scope:
      1. Current concept
      2. Explicit prerequisite concept (passed in OR confirmed ``prerequisite_of`` edge)
      3. Directly related chapter ONLY when concept-relevant (never chapter-only with
         an unrelated or missing concept)

    Tie-break within same priority tier:
      fits remaining time window -> earliest due -> deterministic stable ID.

    Read-only: selecting, presenting, or skipping NEVER modifies due dates or schedules.
    Occupies the unit's single follow-up slot (``replaces_note_probe = True``).
    """
    if already_interleaved_in_unit or is_protected_or_deriving or is_lookup_or_declined:
        return None
    if remaining_minutes is not None and remaining_minutes < MIN_INTERLEAVE_MINUTES:
        return None

    uid = int(user_id)
    now_db = to_db_utc(now)
    now_utc = to_utc(now)

    current_set = {int(c) for c in current_concept_ids if c is not None}
    prereq_set = {int(c) for c in prereq_concept_ids if c is not None} - current_set
    related_chap_set = {int(ch) for ch in related_chapter_ids if ch is not None}
    answered_set = {int(c) for c in current_unit_answered_concept_ids if c is not None}
    explicit_repair_set = {int(c) for c in repair_concept_ids if c is not None}

    if not current_set and not prereq_set and not related_chap_set:
        return None

    # Scope resolution (strict tenant & goal isolation).
    allowed_material_ids: set[int] | None = None
    allowed_chapter_ids: set[int] | None = None
    scoped_concept_ids: set[int] = set()
    if scope_goal_id is not None:
        scope_sets = await _goal_scope_sets(db, uid, int(scope_goal_id))
        if scope_sets is None:
            return None
        allowed_material_ids, allowed_chapter_ids, scoped_concept_ids = scope_sets
        if not allowed_material_ids and not allowed_chapter_ids:
            return None

    # Enrich prerequisites & directly concept-relevant neighbors from confirmed ConceptEdge.
    related_concept_set: set[int] = set()
    if current_set:
        edges = (
            await db.scalars(
                select(ConceptEdge).where(
                    ConceptEdge.user_id == uid,
                    ConceptEdge.review_status == "confirmed",
                    ConceptEdge.edge_type.in_(("prerequisite_of", "related_to", "analogous_to")),
                    or_(
                        ConceptEdge.to_concept_id.in_(current_set),
                        ConceptEdge.from_concept_id.in_(current_set),
                    ),
                )
            )
        ).all()
        for edge in edges:
            src_id = int(edge.from_concept_id)
            dst_id = int(edge.to_concept_id)
            if edge.edge_type == "prerequisite_of" and dst_id in current_set and src_id not in current_set:
                prereq_set.add(src_id)
            if src_id in current_set and dst_id not in current_set:
                related_concept_set.add(dst_id)
            elif dst_id in current_set and src_id not in current_set:
                related_concept_set.add(src_id)

    # Spoiler protection: collect both caller-specified and live DB scheduled retest questions.
    reserved_qids: set[int] = {int(q) for q in reserved_retest_question_ids if q is not None}
    db_reserved = (
        await db.scalars(
            select(OutcomeRetest.question_id).where(
                OutcomeRetest.user_id == uid,
                OutcomeRetest.status == "scheduled",
                OutcomeRetest.question_id.is_not(None),
            )
        )
    ).all()
    reserved_qids.update(int(qid) for qid in db_reserved if qid is not None)

    # Load due AnkiCards (user-owned, non-retracted, due <= now).
    due_cards = (
        await db.scalars(
            select(AnkiCard)
            .where(
                AnkiCard.user_id == uid,
                AnkiCard.retracted_at.is_(None),
                AnkiCard.due_at.is_not(None),
                AnkiCard.due_at <= now_db,
            )
            .order_by(AnkiCard.due_at.asc(), AnkiCard.id.asc())
        )
    ).all()

    # Load due WrongQuestions joined with ReviewSchedule & Question & Chapter.
    due_wq_rows = (
        await db.execute(
            select(ReviewSchedule, WrongQuestion, Question, Chapter)
            .join(WrongQuestion, WrongQuestion.id == ReviewSchedule.item_id)
            .join(Question, Question.id == WrongQuestion.question_id)
            .join(Chapter, Chapter.id == Question.chapter_id)
            .where(
                *due_reviews_where(uid, now_db),
                ReviewSchedule.item_type == "question",
                WrongQuestion.user_id == uid,
                WrongQuestion.retracted_at.is_(None),
                Question.user_id == uid,
            )
            .order_by(ReviewSchedule.scheduled_date.asc(), WrongQuestion.id.asc())
        )
    ).all()

    if not due_cards and not due_wq_rows:
        return None

    # Resolve chapter -> material mapping for due AnkiCards.
    card_chapter_ids = {int(c.chapter_id) for c in due_cards if c.chapter_id is not None}
    chapter_material_map: dict[int, int] = {}
    if card_chapter_ids:
        chap_rows = (
            await db.execute(
                select(Chapter.id, Chapter.material_id)
                .join(Material, Material.id == Chapter.material_id)
                .where(Material.user_id == uid, Chapter.id.in_(card_chapter_ids))
            )
        ).all()
        chapter_material_map = {int(cid): int(mid) for cid, mid in chap_rows}

    # Resolve pinned question bindings for due AnkiCards (for spoiler protection + provenance).
    card_bindings: dict[int, dict[str, Any]] = {}
    if due_cards:
        dedupe_keys = [f"card:{int(c.id)}" for c in due_cards]
        binding_rows = (
            await db.execute(
                select(LearningEvent.dedupe_key, LearningEvent.event_data).where(
                    LearningEvent.user_id == uid,
                    LearningEvent.event_type == "review.card_source",
                    LearningEvent.dedupe_key.in_(dedupe_keys),
                )
            )
        ).all()
        for dk, edata in binding_rows:
            if isinstance(dk, str) and dk.startswith("card:") and isinstance(edata, dict):
                try:
                    card_bindings[int(dk.split(":", 1)[1])] = edata
                except ValueError:
                    pass

    # Load extra ConceptLinks for due cards, wrong questions, and questions.
    card_ids = [int(c.id) for c in due_cards]
    wq_ids = [int(wq.id) for _, wq, _, _ in due_wq_rows]
    q_ids = [int(q.id) for _, _, q, _ in due_wq_rows]
    linked_concepts: dict[tuple[str, int], set[int]] = {}
    link_clauses = []
    if card_ids:
        link_clauses.append((ConceptLink.target_type == "anki_card") & ConceptLink.target_id.in_(card_ids))
    if wq_ids:
        link_clauses.append((ConceptLink.target_type == "wrong_question") & ConceptLink.target_id.in_(wq_ids))
    if q_ids:
        link_clauses.append((ConceptLink.target_type == "question") & ConceptLink.target_id.in_(q_ids))
    if link_clauses:
        link_rows = (
            await db.execute(
                select(ConceptLink.target_type, ConceptLink.target_id, ConceptLink.concept_id).where(
                    ConceptLink.user_id == uid,
                    or_(*link_clauses),
                )
            )
        ).all()
        for ttype, tid, cid in link_rows:
            linked_concepts.setdefault((str(ttype), int(tid)), set()).add(int(cid))

    # Cache DB repair triage checks per (concept_id, scope_key).
    triage_cache: dict[tuple[int, str], str] = {}

    async def _is_concept_in_repair(cids: set[int], mat_id: int | None, chap_id: int | None) -> bool:
        if cids & explicit_repair_set:
            return True
        scope_keys: list[str] = []
        if scope_goal_id is not None:
            scope_keys.append(f"goal:{int(scope_goal_id)}")
        if mat_id is not None:
            scope_keys.append(f"material:{int(mat_id)}")
        if chap_id is not None:
            scope_keys.append(f"chapter:{int(chap_id)}")
        for cid in cids:
            for sk in scope_keys:
                key = (cid, sk)
                if key not in triage_cache:
                    res = await evaluate_concept_review_triage(
                        db, uid, concept_id=cid, scope_key=sk, now=now_utc
                    )
                    triage_cache[key] = str(res["triage"])
                if triage_cache[key] == "repair":
                    return True
        return False

    def _classify_tier(cids: set[int], chap_id: int | None) -> tuple[int, str, int | None] | None:
        hit_current = sorted(cids & current_set)
        if hit_current:
            return 1, "current_concept", hit_current[0]
        hit_prereq = sorted(cids & prereq_set)
        if hit_prereq:
            return 2, "prerequisite_concept", hit_prereq[0]
        # Tier 3: directly related chapter ONLY when concept-relevant!
        if chap_id is not None and chap_id in related_chap_set and cids:
            hit_related = sorted(cids & related_concept_set)
            if hit_related:
                return 3, "related_chapter_concept_relevant", hit_related[0]
        return None

    scored_candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    # Evaluate due AnkiCards.
    for card in due_cards:
        cid = int(card.id)
        chap_id = int(card.chapter_id) if card.chapter_id is not None else None
        mat_id = chapter_material_map.get(chap_id) if chap_id is not None else None

        # Strict scope check when scope_goal_id is specified.
        if allowed_chapter_ids is not None:
            if chap_id is not None:
                if chap_id not in allowed_chapter_ids:
                    continue
            else:
                card_primary_cid = int(card.concept_id) if card.concept_id is not None else None
                if card_primary_cid is None or card_primary_cid not in scoped_concept_ids:
                    continue

        # Spoiler check for pinned question cards.
        binding = card_bindings.get(cid) or {}
        qref = binding.get("question_ref") if isinstance(binding.get("question_ref"), dict) else None
        pinned_qid = int(qref["question_id"]) if qref and qref.get("question_id") else None
        if pinned_qid is not None and pinned_qid in reserved_qids:
            continue

        cids: set[int] = set(linked_concepts.get(("anki_card", cid), set()))
        if card.concept_id is not None:
            cids.add(int(card.concept_id))

        if cids & answered_set:
            continue

        tier = _classify_tier(cids, chap_id)
        if tier is None:
            continue

        if await _is_concept_in_repair(cids, mat_id, chap_id):
            continue

        rank, tier_label, matched_cid = tier
        due_dt = to_utc(card.due_at)
        est_minutes = ANKI_ESTIMATED_MINUTES
        fits_window = remaining_minutes is None or est_minutes <= remaining_minutes
        due_iso = to_utc_iso(due_dt)

        candidate = {
            "candidate_kind": "anki_card",
            "item_id": cid,
            "review_schedule_id": None,
            "question_id": pinned_qid,
            "question_revision": str(qref.get("revision")) if qref and qref.get("revision") else None,
            "concept_id": matched_cid,
            "chapter_id": chap_id,
            "material_id": mat_id,
            "scope_goal_id": int(scope_goal_id) if scope_goal_id is not None else None,
            "match_tier": tier_label,
            "match_rank": rank,
            "due_at": due_iso,
            "estimated_minutes": est_minutes,
            "fits_remaining_window": fits_window,
            "prompt_preview": (card.front or "").strip()[:240],
            "opportunity": {
                "opportunity_kind": "anki_card",
                "opportunity_id": cid,
                "due_marker": due_iso,
            },
            "replaces_note_probe": True,
            "occupies_followup_slot": True,
            "updates_interval_on_show": False,
            "return_to_main_thread": True,
            "display_timing": "opening_or_natural_pause",
        }
        sort_key = (rank, 0 if fits_window else 1, due_dt, 0, cid)
        scored_candidates.append((sort_key, candidate))

    # Evaluate due WrongQuestions / ReviewSchedules.
    for review, wrong, question, chapter in due_wq_rows:
        wq_id = int(wrong.id)
        q_id = int(question.id)
        chap_id = int(chapter.id)
        mat_id = int(chapter.material_id)

        if allowed_chapter_ids is not None and chap_id not in allowed_chapter_ids:
            continue
        if q_id in reserved_qids:
            continue

        cids = set(linked_concepts.get(("wrong_question", wq_id), set()))
        cids.update(linked_concepts.get(("question", q_id), set()))
        if wrong.concept_id is not None:
            cids.add(int(wrong.concept_id))

        if cids & answered_set:
            continue

        tier = _classify_tier(cids, chap_id)
        if tier is None:
            continue

        if await _is_concept_in_repair(cids, mat_id, chap_id):
            continue

        rank, tier_label, matched_cid = tier
        due_dt = to_utc(review.scheduled_date)
        est_minutes = WRONG_QUESTION_ESTIMATED_MINUTES
        fits_window = remaining_minutes is None or est_minutes <= remaining_minutes
        due_iso = to_utc_iso(due_dt)

        candidate = {
            "candidate_kind": "wrong_question",
            "item_id": wq_id,
            "review_schedule_id": int(review.id),
            "question_id": q_id,
            "question_revision": None,
            "concept_id": matched_cid,
            "chapter_id": chap_id,
            "material_id": mat_id,
            "scope_goal_id": int(scope_goal_id) if scope_goal_id is not None else None,
            "match_tier": tier_label,
            "match_rank": rank,
            "due_at": due_iso,
            "estimated_minutes": est_minutes,
            "fits_remaining_window": fits_window,
            "prompt_preview": (question.content or "").strip()[:240],
            "opportunity": {
                "opportunity_kind": "review_schedule",
                "opportunity_id": int(review.id),
                "due_marker": due_iso,
            },
            "replaces_note_probe": True,
            "occupies_followup_slot": True,
            "updates_interval_on_show": False,
            "return_to_main_thread": True,
            "display_timing": "opening_or_natural_pause",
        }
        sort_key = (rank, 0 if fits_window else 1, due_dt, 1, wq_id)
        scored_candidates.append((sort_key, candidate))

    if not scored_candidates:
        return None

    scored_candidates.sort(key=lambda pair: pair[0])
    return scored_candidates[0][1]


__all__ = [
    "MIN_INTERLEAVE_MINUTES",
    "ANKI_ESTIMATED_MINUTES",
    "WRONG_QUESTION_ESTIMATED_MINUTES",
    "MAX_FOLLOWUPS_PER_TURN",
    "MAX_DEEP_POINTS_PER_UNIT",
    "STALL_MODALITY_SWITCH_OPTIONS",
    "STALL_RECOVERY_SEQUENCE",
    "SHARED_BUDGET_CATEGORIES",
    "REVIEW_TRIAGE_SIGNAL_EVENT",
    "select_natural_interleave_candidate",
    "compute_unit_teaching_budget",
    "evaluate_concept_review_triage",
    "record_review_triage_signal",
]
