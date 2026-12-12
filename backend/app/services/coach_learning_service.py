"""Coach feedback aggregation used by the intervention policy."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, func, case
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coach import CoachEvent, CoachNudge, CoachSkillStats
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db


async def build_proactive_calibration_report(
    db: AsyncSession, user_id: int, *, days: int = 30, now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only SQL metrics; behavioral output never becomes ability credit."""
    from app.models.learning_event import LearningEvent
    from app.models.outcome import OutcomeRetest
    from app.services.learning_event_service import CanonicalEventType as E

    safe_days = max(7, min(90, int(days)))
    current = to_db_utc(now) if now else utc_now_db()
    start = current - timedelta(days=safe_days)
    probe = LearningEvent.event_type == E.COACH_PROBE_ANSWERED
    role = LearningEvent.event_data["role"].as_string()
    outcome = LearningEvent.event_data["outcome"].as_string()
    def count_if(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)
    row = (await db.execute(select(
        count_if(probe),
        count_if(probe & (role == "check")),
        count_if(probe & (role == "explore")),
        func.avg(case((probe, LearningEvent.event_data["answer_chars"].as_integer()), else_=None)),
        count_if(LearningEvent.event_type == E.COACH_FRICTION_ESCAPE_USED),
        count_if(LearningEvent.event_type == E.COACH_FRICTION_OPT_OUT),
        count_if(LearningEvent.event_type.in_((E.COACH_NUDGE_EXPIRED, E.COACH_NUDGE_FEEDBACK)) & (outcome == "ignored_after_shown")),
        count_if(LearningEvent.event_type.in_((E.COACH_NUDGE_DISMISSED, E.COACH_NUDGE_FEEDBACK)) & (outcome == "too_disruptive")),
    ).where(LearningEvent.user_id == user_id, LearningEvent.timestamp >= start,
            LearningEvent.timestamp <= current))).one()
    names = ("probe_answers_total", "probe_answers_check", "probe_answers_explore",
             "avg_answer_chars", "friction_escapes_used", "friction_opt_outs",
             "shown_ignored", "too_disruptive")
    proximal = {name: (float(value) if value is not None else None) if name == "avg_answer_chars"
                else int(value) for name, value in zip(names, row)}
    completed, passed, failed, independent = (await db.execute(select(
        func.count(OutcomeRetest.id),
        count_if(OutcomeRetest.status == "passed"),
        count_if(OutcomeRetest.status == "failed"),
        count_if((OutcomeRetest.status == "passed") & OutcomeRetest.answer_without_hints.is_(True)),
    ).where(OutcomeRetest.user_id == user_id, OutcomeRetest.status.in_(("passed", "failed")),
            OutcomeRetest.completed_at >= start, OutcomeRetest.completed_at <= current))).one()
    rate = passed / completed if completed else None
    delayed = {"retest_completed": int(completed), "retest_passed": int(passed),
               "retest_failed": int(failed), "independent_passed": int(independent),
               "delayed_pass_rate": rate, "sample_sufficient": completed >= 3}
    warning = completed >= 3 and proximal["probe_answers_total"] >= 3 and rate < 0.5
    status = "insufficient_sample" if completed < 3 else "false_prosperity_warning" if warning else "healthy"
    return {"window_days": safe_days, "generated_at": to_utc_iso(current),
            "proximal_behavior": proximal, "delayed_transfer": delayed,
            "calibration": {"status": status, "prefer_check_over_explore": warning,
                "reason": "延迟复测样本不足，暂不判断有效性" if completed < 3 else
                          "近端作答活跃但延迟复测通过率偏低，优先独立回想" if warning else
                          "延迟复测样本充足，未触发假繁荣预警"}}


POSITIVE_OUTCOMES = {"helpful", "accepted", "completed"}
STARTED_OUTCOMES = {"started"}
NEGATIVE_OUTCOMES = {"dismissed", "too_disruptive", "too_hard", "too_easy", "irrelevant", "not_my_style", "abandoned"}
SNOOZE_OUTCOMES = {"later", "snoozed"}
OUTCOME_COLUMNS = {
    "helpful": "helpful_count",
    "accepted": "accepted_count",
    "started": "started_count",
    "completed": "completed_count",
    "abandoned": "abandoned_count",
    "later": "snoozed_count",
    "snoozed": "snoozed_count",
    "dismissed": "dismissed_count",
    "too_disruptive": "too_disruptive_count",
    "too_hard": "too_hard_count",
    "too_easy": "too_easy_count",
    "irrelevant": "irrelevant_count",
    "not_my_style": "not_my_style_count",
}


def coach_skill_stats_to_dict(row: CoachSkillStats) -> dict[str, Any]:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "skill_id": row.skill_id,
        "channel": row.channel,
        "event_type": row.event_type,
        "shown_count": row.shown_count,
        "accepted_count": row.accepted_count,
        "started_count": row.started_count,
        "completed_count": row.completed_count,
        "abandoned_count": row.abandoned_count,
        "helpful_count": row.helpful_count,
        "snoozed_count": row.snoozed_count,
        "dismissed_count": row.dismissed_count,
        "too_disruptive_count": row.too_disruptive_count,
        "too_hard_count": row.too_hard_count,
        "too_easy_count": row.too_easy_count,
        "irrelevant_count": row.irrelevant_count,
        "not_my_style_count": row.not_my_style_count,
        "recent_score": row.recent_score,
        "lifetime_score": row.lifetime_score,
        "last_shown_at": to_utc_iso(row.last_shown_at) if row.last_shown_at else None,
        "last_positive_at": to_utc_iso(row.last_positive_at) if row.last_positive_at else None,
        "last_negative_at": to_utc_iso(row.last_negative_at) if row.last_negative_at else None,
        "updated_at": to_utc_iso(row.updated_at) if row.updated_at else None,
    }


async def _event_type_for_nudge(db: AsyncSession, user_id: int, nudge: CoachNudge) -> str:
    if not nudge.event_id:
        return ""
    result = await db.execute(
        select(CoachEvent.event_type).where(CoachEvent.id == nudge.event_id, CoachEvent.user_id == user_id)
    )
    return str(result.scalar_one_or_none() or "")


async def _get_or_create_stats(
    db: AsyncSession,
    user_id: int,
    *,
    skill_id: str,
    channel: str,
    event_type: str,
) -> CoachSkillStats:
    result = await db.execute(
        select(CoachSkillStats).where(
            CoachSkillStats.user_id == user_id,
            CoachSkillStats.skill_id == skill_id,
            CoachSkillStats.channel == channel,
            CoachSkillStats.event_type == event_type,
        )
    )
    row = result.scalar_one_or_none()
    if row:
        return row

    row = CoachSkillStats(
        user_id=user_id,
        skill_id=skill_id,
        channel=channel,
        event_type=event_type,
    )
    db.add(row)
    await db.flush()
    return row


def _apply_score(row: CoachSkillStats, delta: float, now: datetime) -> None:
    row.lifetime_score = float(row.lifetime_score or 0.0) + delta
    row.recent_score = (float(row.recent_score or 0.0) * 0.7) + delta
    row.updated_at = now


async def record_skill_shown(db: AsyncSession, user_id: int, nudge: CoachNudge) -> dict[str, Any]:
    """Count the first actual display of a coach nudge."""

    now = utc_now_db()
    stats = await _get_or_create_stats(
        db,
        user_id,
        skill_id=str(nudge.skill_id or ""),
        channel=str(nudge.channel or ""),
        event_type=await _event_type_for_nudge(db, user_id, nudge),
    )
    stats.shown_count = int(stats.shown_count or 0) + 1
    stats.last_shown_at = now
    stats.updated_at = now
    await db.flush()
    return coach_skill_stats_to_dict(stats)


async def record_skill_feedback(
    db: AsyncSession,
    user_id: int,
    nudge: CoachNudge,
    outcome: str,
) -> dict[str, Any]:
    """Aggregate feedback outcomes into durable policy learning signals."""

    outcome = str(outcome or "").strip()
    now = utc_now_db()
    stats = await _get_or_create_stats(
        db,
        user_id,
        skill_id=str(nudge.skill_id or ""),
        channel=str(nudge.channel or ""),
        event_type=await _event_type_for_nudge(db, user_id, nudge),
    )

    column = OUTCOME_COLUMNS.get(outcome)
    if column:
        setattr(stats, column, int(getattr(stats, column) or 0) + 1)

    if outcome == "ignored_after_shown":
        stats.last_negative_at = now
        _apply_score(stats, -0.35, now)
    elif outcome in POSITIVE_OUTCOMES:
        stats.last_positive_at = now
        _apply_score(stats, 1.0 if outcome != "completed" else 1.5, now)
    elif outcome in STARTED_OUTCOMES:
        _apply_score(stats, 0.5, now)
    elif outcome in NEGATIVE_OUTCOMES:
        stats.last_negative_at = now
        if outcome == "too_disruptive":
            _apply_score(stats, -1.5, now)
        elif outcome == "abandoned":
            _apply_score(stats, -0.75, now)
        else:
            _apply_score(stats, -1.0, now)
    elif outcome in SNOOZE_OUTCOMES:
        stats.last_negative_at = now
        _apply_score(stats, -0.5, now)
    else:
        stats.updated_at = now

    await db.flush()
    return coach_skill_stats_to_dict(stats)


async def list_skill_stats(db: AsyncSession, user_id: int, limit: int = 100) -> list[dict[str, Any]]:
    result = await db.execute(
        select(CoachSkillStats)
        .where(CoachSkillStats.user_id == user_id)
        .order_by(CoachSkillStats.updated_at.desc())
        .limit(max(1, min(int(limit or 100), 200)))
    )
    return [coach_skill_stats_to_dict(row) for row in result.scalars().all()]


async def get_policy_skill_stats(db: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    """Return a compact stats snapshot for pure policy evaluation."""

    return await list_skill_stats(db, user_id, limit=200)


# ---------------------------------------------------------------------------
# G7 v1.2 Entrypoints: Execution Receipt Pairing & 3-Layer Feedback Loop
# ---------------------------------------------------------------------------


def pair_teaching_execution_receipts(
    receipts,
    posttests,
) -> dict[str, Any]:
    """Classify receipts into 5 strict stages and perform single-attribution pairing (C31-C32)."""
    from app.services.teaching_feedback_loop_service import pair_execution_receipts

    return pair_execution_receipts(receipts, posttests).to_dict()


def evaluate_cross_concept_strategy_experience(
    *,
    user_id: int,
    receipts,
    posttests,
    task_type: str,
    difficulty_band: str,
    hint_exposure: str,
    outcome_type: str,
    current_strategy: str | None = None,
    user_override_text: str | None = None,
    explicit_opt_out: bool = False,
    explicit_worked_example_first: bool = False,
    user_denied: bool = False,
    revoked_event_ids=(),
    recent_trial_outcomes_by_strategy: dict[str, list[bool]] | None = None,
    post_12_contract=None,
    observed_stable_time_windows=(),
) -> dict[str, Any]:
    """Run Layer 1 immediate override + strict per-concept pairing + Layer 2 task-type observation."""
    from app.services.teaching_feedback_loop_service import (
        describe_post_12_dormancy,
        evaluate_layer1_immediate_adjustment,
        evaluate_layer2_task_type_observation,
        pair_execution_receipts,
    )

    pairing = pair_execution_receipts(receipts, posttests)
    layer1 = evaluate_layer1_immediate_adjustment(
        current_strategy=current_strategy,
        user_override_text=user_override_text,
        explicit_opt_out=explicit_opt_out,
        explicit_worked_example_first=explicit_worked_example_first,
        explicit_deny_trial=user_denied,
    )
    effective_denied = bool(
        user_denied or layer1.action in {"opt_out_stopped", "worked_example_first", "trial_revoked"}
    )
    layer2 = evaluate_layer2_task_type_observation(
        pairing,
        user_id=user_id,
        task_type=task_type,
        difficulty_band=difficulty_band,
        hint_exposure=hint_exposure,
        outcome_type=outcome_type,
        current_strategy=current_strategy,
        user_denied=effective_denied,
        revoked_event_ids=revoked_event_ids,
        recent_trial_outcomes_by_strategy=recent_trial_outcomes_by_strategy,
        post_12_contract=post_12_contract,
        observed_stable_time_windows=observed_stable_time_windows,
    )
    return {
        "user_id": int(user_id),
        "pairing": pairing.to_dict(),
        "layer1_immediate": layer1.to_dict(),
        "layer2_observation": layer2.to_dict(),
        "post_12_dormancy": describe_post_12_dormancy(post_12_contract),
    }


async def build_teaching_feedback_loop_report(
    db: AsyncSession,
    user_id: int,
    *,
    days: int = 28,
    now: datetime | None = None,
    task_type: str | None = None,
    difficulty_band: str | None = None,
    hint_exposure: str = "none",
    outcome_type: str = "independent_retest",
    current_strategy: str | None = None,
    user_override_text: str | None = None,
    user_denied: bool = False,
    recent_trial_outcomes_by_strategy: dict[str, list[bool]] | None = None,
    post_12_contract=None,
    evidence_window=None,
) -> dict[str, Any]:
    """Read-only DB-backed G7 execution-receipt pairing and Layer 1/2 feedback report.

    Dual-DB compatible (SQLite + PostgreSQL), strictly user-scoped, 0 writes.
    ``ai.question.asked`` is a plan, superseded by a terminal chat receipt.
    """
    from app.services.g7_evidence_service import event_goal, event_scope, linked_attempts, load_evidence_window
    from app.services.teaching_feedback_loop_service import (
        TeachingExecutionReceipt,
        VALID_TASK_TYPES,
        VerifiablePosttestOpportunity,
        describe_post_12_dormancy,
        evaluate_layer1_immediate_adjustment,
        evaluate_layer2_task_type_observation,
        pair_execution_receipts,
    )
    from app.utils.utc import to_utc

    safe_days = max(7, min(90, int(days)))
    current = to_db_utc(now) if now is not None else utc_now_db()
    start = current - timedelta(days=safe_days)

    window = evidence_window or await load_evidence_window(db, user_id, start, current)
    events = [r for r in window.rows if r.user_id == user_id]
    revoked_ids = window.revoked
    attempts = linked_attempts(window)
    terminal = {str(r.event_data.get('receipt_id') or r.dedupe_key or r.id)
                for r in events if r.event_type == 'teaching.execution.receipt'}
    chat_turns = {(r.event_data.get('conversation_id'), r.event_data.get('turn_id')): r.event_data
                  for r in events if r.event_type == 'teaching.execution.receipt' and r.source == 'coach_chat'
                  and r.event_data.get('turn_id')}
    displayed_turns = {(r.event_data.get('conversation_id'), r.event_data.get('turn_id'))
                       for r in events if r.event_type == 'teaching.execution.receipt'
                       and r.source == 'chat_question_sets' and r.event_data.get('turn_id')
                       and r.event_data.get('question_displayed') is True}

    receipts: list[TeachingExecutionReceipt] = []
    posttests: list[VerifiablePosttestOpportunity] = []

    for event in events:
        et = str(event.event_type or "").strip()
        payload = event.event_data if isinstance(event.event_data, dict) else {}
        ts = to_utc(event.timestamp) if event.timestamp is not None else to_utc(current)
        eid = str(event.id)
        scope_key = event_scope(event)

        if et in {"teaching.execution.receipt", "teaching.strategy.planned"}:
            receipt_id = str(payload.get("receipt_id") or event.dedupe_key or eid)
            if et == 'teaching.strategy.planned' and receipt_id in terminal:
                continue
            turn_key = (payload.get('conversation_id'), payload.get('turn_id'))
            if (event.source == 'coach_chat' and turn_key in displayed_turns
                    and payload.get('reply_completed') and not payload.get('execution_evidence_verified')):
                # The card(s) carry execution for this turn. Do not also count
                # their parent as an additional unattempted strategy.
                continue
            if event.source == 'chat_question_sets':
                parent = chat_turns.get(turn_key, {})
                if parent.get('stream_interrupted'):
                    continue  # Only the interrupted parent is reportable.
                if (parent.get('scope_key') == scope_key and payload.get('capability_id')
                        and parent.get('capability_id') == payload['capability_id']):
                    payload = {**payload, 'task_type': parent.get('task_type'),
                               'decision_version': parent.get('decision_version'),
                               'basis_event_id': parent.get('basis_event_id')}
                attempt = attempts.get(tuple(payload.get(k) for k in (
                    'conversation_id', 'message_id', 'block_id', 'question_id', 'attempt_id')))
                if (attempt and payload.get('question_displayed') is True and attempt['attempted_at'] >= event.timestamp
                        and scope_key == attempt['scope_key'] and event.goal_id == attempt['goal_id']
                        and attempt.get('capability_id') == payload.get('capability_id')):
                    payload = {**payload, **attempt, 'learner_attempted': True,
                               'revoked': payload.get('revoked') or attempt['revoked']}
                elif payload.get('learner_attempted'):
                    payload = {**payload, 'difficulty_band': 'unknown'}
            raw_task_type = payload.get("task_type")
            clean_task_type = raw_task_type if raw_task_type in VALID_TASK_TYPES else None
            is_planned_only_event = et == "teaching.strategy.planned"
            receipts.append(
                TeachingExecutionReceipt(
                    receipt_id=receipt_id,
                    user_id=int(user_id),
                    scope_key=scope_key,
                    decision_version=str(payload.get("decision_version") or "v1.2"),
                    action_id=str(payload.get("action_id") or f"action:{receipt_id}"),
                    strategy=str(payload.get("strategy") or "unknown"),
                    basis_event_id=payload.get("basis_event_id"),
                    capability_id=payload.get("capability_id") or "",
                    difficulty_band=str(payload.get("difficulty_band") or "unknown"),
                    hint_exposure=str(payload.get("hint_exposure") or "unknown"),
                    occurred_at=ts,
                    task_type=clean_task_type,
                    goal_id=event_goal(event),
                    planned_in_prompt=bool(payload.get("planned_in_prompt", True)),
                    reply_completed=not is_planned_only_event and payload.get("reply_completed") is True,
                    stream_interrupted=bool(payload.get("stream_interrupted", False)),
                    question_displayed=not is_planned_only_event and payload.get("question_displayed") is True,
                    execution_evidence_verified=(
                        None if is_planned_only_event else payload.get("execution_evidence_verified")
                    ),
                    answer_revealed_before_attempt=bool(payload.get("answer_revealed_before_attempt", False)),
                    learner_attempted=not is_planned_only_event and payload.get("learner_attempted") is True,
                    attempt_id=payload.get("attempt_event_id") or payload.get("attempt_id"),
                    attempted_at=payload.get('attempted_at') if isinstance(payload.get('attempted_at'), datetime) else None,
                    revoked=(
                        bool(payload.get("revoked", False))
                        or receipt_id in revoked_ids
                        or eid in revoked_ids
                        or any(str(payload.get(key)) in revoked_ids for key in (
                            'attempt_id', 'attempt_event_id', 'basis_event_id'))
                    ),
                )
            )
        elif et == "ai.question.asked" and isinstance(payload.get("teaching_move"), dict):
            # Per C31: chat_turn_persistence teaching_move context alone only proves planned_only.
            tm = payload["teaching_move"]
            receipt_id = str(payload.get("receipt_id") or event.dedupe_key or f"turn:{eid}")
            if receipt_id in terminal:
                continue
            raw_task_type = payload.get("task_type") or tm.get("task_type")
            clean_task_type = raw_task_type if raw_task_type in VALID_TASK_TYPES else None
            receipts.append(
                TeachingExecutionReceipt(
                    receipt_id=receipt_id,
                    user_id=int(user_id),
                    scope_key=scope_key,
                    decision_version=str(payload.get("decision_version") or tm.get("decision_version") or "v1.2"),
                    action_id=str(payload.get("action_id") or tm.get("action_id") or f"action:{receipt_id}"),
                    strategy=str(tm.get("move") or payload.get("strategy") or "unknown"),
                    basis_event_id=tm.get("basis_event_id"),
                    capability_id=tm.get("concept_id") if tm.get("concept_id") is not None else (payload.get("capability_id") or ""),
                    difficulty_band=str(payload.get("difficulty_band") or tm.get("difficulty_band") or "unknown"),
                    hint_exposure=str(payload.get("hint_exposure") or tm.get("hint_exposure") or "unknown"),
                    occurred_at=ts,
                    task_type=clean_task_type,
                    goal_id=int(event.goal_id) if event.goal_id is not None else None,
                    planned_in_prompt=True,
                    revoked=receipt_id in revoked_ids or eid in revoked_ids,
                )
            )
        elif et in {"teaching.posttest.verified", "outcome.objective_assessed"}:
            if et == 'outcome.objective_assessed':
                if event.id not in window.objectives:
                    continue
                payload = {**payload, **window.objectives[event.id]}
            sub_id = str(payload.get("subsequent_event_id") or eid)
            cap = payload.get("capability_id")
            if cap is None:
                cids = payload.get("concept_ids")
                if isinstance(cids, list) and len(cids) == 1:
                    cap = cids[0]
            passed_val = payload.get("passed")
            posttests.append(
                VerifiablePosttestOpportunity(
                    subsequent_event_id=sub_id,
                    user_id=int(user_id),
                    scope_key=scope_key,
                    capability_id=cap if cap is not None else "",
                    difficulty_band=str(payload.get("difficulty_band") or "unknown"),
                    hint_exposure=str(payload.get("hint_exposure") or "unknown"),
                    outcome_type=str(payload.get("outcome_type") or "independent_retest"),
                    passed=passed_val if isinstance(passed_val, bool) else None,
                    observed_at=ts,
                    goal_id=event_goal(event),
                    is_independent=payload.get("is_independent", payload.get("hint_exposure") == "none") is True,
                    verifiable=payload.get("verifiable", passed_val is not None) is True,
                    revoked=(
                        bool(payload.get("revoked", False))
                        or sub_id in revoked_ids
                        or eid in revoked_ids
                    ),
                    dedupe_key=str(payload.get("posttest_dedupe_key") or event.dedupe_key or sub_id),
                )
            )

    pairing = pair_execution_receipts(receipts, posttests)
    layer1 = evaluate_layer1_immediate_adjustment(
        current_strategy=current_strategy,
        user_override_text=user_override_text,
        explicit_deny_trial=user_denied,
    )
    layer2_dict = None
    if task_type in VALID_TASK_TYPES and difficulty_band:
        effective_denied = bool(
            user_denied or layer1.action in {"opt_out_stopped", "worked_example_first", "trial_revoked"}
        )
        layer2_dict = evaluate_layer2_task_type_observation(
            pairing,
            user_id=user_id,
            task_type=task_type,
            difficulty_band=difficulty_band,
            hint_exposure=hint_exposure,
            outcome_type=outcome_type,
            current_strategy=current_strategy,
            user_denied=effective_denied,
            revoked_event_ids=tuple(revoked_ids),
            recent_trial_outcomes_by_strategy=recent_trial_outcomes_by_strategy,
            post_12_contract=post_12_contract,
        ).to_dict()

    return {
        "user_id": int(user_id),
        "window_days": safe_days,
        "generated_at": to_utc_iso(current),
        "pairing": pairing.to_dict(),
        "layer1_immediate": layer1.to_dict(),
        "layer2_observation": layer2_dict,
        "post_12_dormancy": describe_post_12_dormancy(post_12_contract),
    }
