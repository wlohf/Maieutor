"""Shared, confirmation-first runtime orchestration for Coach.

The HTTP router, the server-side proactive worker, and future desktop delivery
must make exactly the same policy decision.  This module keeps that decision
and nudge creation in one place; it never performs a user-facing write such as
creating a task or changing a plan.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coach import CoachNudge, CoachPreference
from app.services.coach_action_attempt_service import expire_due_coach_nudges
from app.services.coach_action_service import create_coach_nudge
from app.services.coach_context_retriever import retrieve_coach_context
from app.services.coach_event_service import record_coach_event
from app.services.coach_feedback_service import list_recent_coach_feedback
from app.services.coach_learning_service import get_policy_skill_stats
from app.services.coach_policy_engine import evaluate_coach_policy
from app.services.coach_preference_service import (
    coach_preferences_to_dict,
    get_or_create_coach_preferences,
)
from app.services.coach_skills.base import CoachSkillContext
from app.services.coach_skills.registry import coach_skill_registry
from app.services.learning_recommendation_service import list_learning_recommendations
from app.services.learning_snapshot_service import build_learning_snapshot
from app.services.note_quote_service import record_note_quote_usage, select_note_quote
from app.utils.error_safety import safe_exception_summary
from app.utils.utc import to_db_utc, utc_now_db

logger = logging.getLogger(__name__)

NOTE_QUOTE_SKILL_IDS = {
    "low_motivation",
    "frustration_support",
    "restart_after_interruption",
}
PROACTIVE_REVIEW_DEBT_THRESHOLD = 6
PROACTIVE_LEARNING_MIN_SCORE = 0.30
PROACTIVE_LEARNING_HIGH_SCORE = 0.55
PROACTIVE_LEARNING_TASK_TYPES = {
    "review_due",
    "prerequisite_gap",
    "targeted_practice",
    "retrieval_practice",
}


async def evaluate_coach_event(
    db: AsyncSession,
    user_id: int,
    event: dict[str, Any],
    *,
    include_recent_notes: bool = True,
    include_memories: bool = True,
    preferences: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
    explicit_chat: bool | None = None,
    p2_judgement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one already-recorded event and create at most one nudge.

    The return shape is deliberately the existing Coach API shape.  The
    caller owns event recording and transaction commit, making this safe for
    both requests and background workers.
    """

    # One user-scoped lock protects policy reads, daily budget and nudge writes.
    # Explicit chat can be trusted by internal callers; HTTP callers pass the
    # separately verified explicit_chat flag, never an arbitrary source string.
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, user_id)
    trusted_chat = (explicit_chat if explicit_chat is not None else
                    event.get("source") == "chat" and str(event.get("event_type") or "").startswith("chat."))
    event = {**event, "_automated": not trusted_chat}
    await expire_due_coach_nudges(db, user_id)
    event_id = str(event.get("id") or "")
    if event_id:
        existing_nudge = await db.scalar(
            select(CoachNudge)
            .where(CoachNudge.user_id == user_id, CoachNudge.event_id == event_id)
            .order_by(CoachNudge.created_at.desc())
        )
        if existing_nudge is not None:
            return {
                "nudge": None,
                "policy": {
                    "should_intervene": False,
                    "intervention_type": "nudge",
                    "priority": "low",
                    "skill_id": existing_nudge.skill_id,
                    "channel": existing_nudge.channel,
                    "cooldown_until": None,
                    "reason": "event_already_nudged",
                    "evidence": [f"existing_nudge_id={existing_nudge.id}"],
                    "requires_confirmation": False,
                },
                "event": event,
            }
    active_preferences = preferences or await get_or_create_coach_preferences(db, user_id)
    # Enforce the zero-model setting at this common entrypoint as well as at
    # scheduled callers: legacy event-based nudges reach here independently.
    include_memories = bool(include_memories and active_preferences.get("ai_judgement_enabled", False)
                            and not event["_automated"])
    active_snapshot = snapshot or await build_learning_snapshot(
        db,
        user_id,
        include_recent_notes=include_recent_notes,
        include_memories=include_memories,
        allow_external_models=bool(active_preferences.get("ai_judgement_enabled", False)
                                   and not event["_automated"]),
        now=utc_now_db(),
        time_zone=str(active_preferences.get("time_zone") or "UTC"),
        context_query=str((event.get("payload") or {}).get("text") or
            (event.get("payload") or {}).get("task_name") or "当前学习任务与近期变化"),
    )
    recent_feedback = await list_recent_coach_feedback(db, user_id, limit=30)
    skill_stats = await get_policy_skill_stats(db, user_id)
    if event["_automated"]:
        from app.services.coach_proactivity_service import proactive_policy_context, schedule_context
        from app.services.coach_time_service import local_day_utc_bounds
        now = to_db_utc(datetime.fromisoformat(active_snapshot["generated_at"].replace("Z", "+00:00")))
        schedule = await schedule_context(db, user_id, active_preferences, now)
        current_window = schedule["current"]
        # Do not trust an old deduped event or caller supplied window metadata.
        # Off-schedule reactive nudges share one bounded ad-hoc window per day.
        payload = dict(event.get("payload") or {})
        _, day_start, day_end = local_day_utc_bounds(now, time_zone=active_preferences.get("time_zone"))
        local_day = str(active_snapshot.get("date") or now.date().isoformat())
        payload.update(window_key=current_window["id"] if current_window else f"{local_day}:adhoc",
                       evening_window=bool(current_window and "evening" in current_window["kinds"]))
        event["payload"] = payload
        context = await proactive_policy_context(db, user_id, now, time_zone=active_preferences.get("time_zone") or "UTC")
        from app.services.coach_intervention_service import intervention_blocks
        context["intervention_blocks"] = await intervention_blocks(
            db, user_id, now, time_zone=active_preferences.get("time_zone") or "UTC")
        _, day_start, day_end = local_day_utc_bounds(now, time_zone=active_preferences.get("time_zone"))
        context["today_proactive_count"] = sum(1 for n in context["recent_nudges"] if n["proactive"] and n.get("channel") != "silent_prep" and
            day_start <= to_db_utc(datetime.fromisoformat(n["created_at"].replace("Z", "+00:00"))) < day_end)
        active_snapshot["coach"] = {**(active_snapshot.get("coach") or {}), **context}
    if p2_judgement and p2_judgement.get("decision") == "prepare_silently":
        event["payload"] = {**(event.get("payload") or {}), "delivery_mode": "silent_prep"}
    policy = evaluate_coach_policy(
        event,
        active_snapshot,
        active_preferences,
        recent_feedback,
        skill_stats,
    )
    if not policy.get("should_intervene"):
        return {"nudge": None, "policy": policy, "event": event}

    skill_id = str(policy.get("skill_id") or "")
    skill = coach_skill_registry.get(skill_id)
    if not skill:
        raise ValueError("Coach skill 未注册")

    if event["_automated"]:
        policy["proactive"] = {"source": "automatic", "origin": str(event.get("source") or "unknown"), "concept_id": (event.get("payload") or {}).get("concept_id"),
            "candidate_kind": (event.get("payload") or {}).get("candidate_kind"),
            "commitment_id": (event.get("payload") or {}).get("commitment_id"),
            **{key: payload[key] for key in ("review_schedule_id", "review_id", "retest_id", "card_id", "note_id", "diagnosis_probe_id")
               if isinstance(payload.get(key), int)},
            "goal_id": (event.get("payload") or {}).get("goal_id"),
            "task_id": (event.get("payload") or {}).get("task_id"),
            "delivery_mode": "silent_prep" if policy.get("channel") == "silent_prep" else "suggest",
            "window_key": (event.get("payload") or {}).get("window_key"), "now": active_snapshot["generated_at"],
            "recent_nudges": (active_snapshot.get("coach") or {}).get("recent_nudges") or []}
    # The context provider may evolve to perform semantic retrieval; skip it
    # entirely in deterministic/zero-model mode, not just memory snapshots.
    # Proactive model judgement is already budgeted and executed before this
    # user-locked transaction (P2). Automated events must not start a second,
    # unmetered embedding/model request while holding the database lock.
    # Reactive chat requests keep their existing semantic context behavior.
    if active_preferences.get("ai_judgement_enabled", False) and not event["_automated"]:
        coach_context = await retrieve_coach_context(db, user_id, event, active_snapshot)
    else:
        coach_context = {"query_terms": [], "sources": [], "wrapped_context": "", "context_manifest": {}}
    active_snapshot["coach_context"] = coach_context
    if skill_id in NOTE_QUOTE_SKILL_IDS:
        try:
            note_quote = await select_note_quote(db, user_id)
            if note_quote:
                active_snapshot["note_quote"] = note_quote
        except Exception as exc:
            # A personal note quote improves warmth but can never block the
            # core suggestion.
            logger.warning(
                "coach note quote selection failed user_id=%s err=%s",
                user_id,
                safe_exception_summary(exc),
            )

    if skill_id in ("low_motivation", "comeback", "review_debt"):
        try:
            from app.services.coach_persona_quote_service import retrieve_persona_quote_for_turn
            from app.services.coach_persona_service import resolve_coach_persona

            active_persona = await resolve_coach_persona(db, user_id)
            active_persona_id = active_persona.id if hasattr(active_persona, "id") else active_persona.get("id")
            ev_type = str(event.get("event_type") or "")
            mapped_scene = (
                "frustration" if "frustration" in ev_type
                else "comeback" if ("inactive" in ev_type or skill_id == "comeback")
                else "low_motivation"
            )
            persona_quote = await retrieve_persona_quote_for_turn(
                db, user_id, active_persona_id, scene_hint=mapped_scene,
                mark_used=True, strict_cooldown=True,
            )
            if persona_quote:
                active_snapshot["persona_quote"] = persona_quote
        except Exception:
            pass

    generated = await skill.generate(
        CoachSkillContext(
            user_id=user_id,
            event=event,
            snapshot=active_snapshot,
            policy=policy,
            recent_feedback=recent_feedback,
        )
    )
    # Model judgement is validated outside this locked transaction. The
    # template skill still owns actions, route and permissions; only a bounded
    # copy override or its already-confirmation-only draft may be selected.
    if p2_judgement and active_preferences.get("ai_judgement_enabled", False):
        from dataclasses import replace
        decision = str(p2_judgement.get("decision") or "")
        if decision in {"prepare_silently", "suggest", "propose_plan"}:
            if decision != "propose_plan" or (generated.draft is not None and generated.requires_confirmation):
                proof = {
                    "message": p2_judgement["message"],
                    "evidence_ids": list(p2_judgement["evidence_ids"]),
                    "decision": decision,
                    "locale": p2_judgement.get("locale", "zh-CN"),
                    **{k: p2_judgement[k] for k in ("title", "starter_prompt", "action_label", "concept_name") if k in p2_judgement},
                }
                generated = replace(generated, explainability={
                    **(generated.explainability or {}), "p2_verified_copy": proof,
                    "sources": p2_judgement.get("source_items") or (generated.explainability or {}).get("sources") or [],
                })
    nudge = await create_coach_nudge(
        db,
        user_id,
        event_id=event.get("id"),
        skill_id=skill_id,
        policy=policy,
        result=generated,
    )

    if nudge is None:
        return {"nudge": None, "policy": policy, "event": event}
    used_quote = (generated.explainability or {}).get("note_quote")
    if isinstance(used_quote, dict):
        try:
            await record_note_quote_usage(
                db,
                user_id,
                used_quote,
                channel="coach",
                nudge_id=str(nudge.get("id") or "") or None,
            )
        except Exception as exc:
            logger.warning(
                "coach note quote usage failed user_id=%s err=%s",
                user_id,
                safe_exception_summary(exc),
            )

    return {"nudge": nudge, "policy": policy, "event": event}


async def run_proactive_review_debt_cycle(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run the first bounded AgentRuntime scenario: review debt only.

    A locked preference row serializes concurrent application instances for
    this user.  The cycle is opt-in, produces an Agent-panel nudge only, and
    relies on normal Coach caps, snooze and feedback policy before creating
    anything.  It never sends a browser notification, starts a timer, or
    changes a plan by itself.
    """

    current = to_db_utc(now) if now is not None else utc_now_db()
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, user_id)
    preference_row = await db.scalar(
        select(CoachPreference)
        .where(CoachPreference.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if preference_row is None:
        return {"status": "skipped", "reason": "not_opted_in", "nudge": None}
    preferences = coach_preferences_to_dict(preference_row)
    if not preferences.get("enabled") or not preferences.get("proactive_enabled"):
        return {"status": "skipped", "reason": "proactive_disabled", "nudge": None}

    snapshot = await build_learning_snapshot(
        db,
        user_id,
        include_recent_notes=False,
        # Memory search can invoke external embedding/model providers.
        include_memories=bool(preferences.get("ai_judgement_enabled", False)),
        allow_external_models=bool(preferences.get("ai_judgement_enabled", False)),
        now=current,
        time_zone=str(preferences.get("time_zone") or "UTC"),
    )
    due_review_count = int((snapshot.get("review") or {}).get("due_review_count") or 0)
    if due_review_count < PROACTIVE_REVIEW_DEBT_THRESHOLD:
        return {
            "status": "skipped",
            "reason": "review_debt_below_threshold",
            "due_review_count": due_review_count,
            "nudge": None,
        }

    from app.services.coach_proactivity_service import schedule_context
    current_window = (await schedule_context(db, user_id, preferences, current))["current"]
    window_key = current_window["id"] if current_window else f"{snapshot.get('date') or current.date().isoformat()}:adhoc"
    event = await record_coach_event(
        db,
        user_id,
        "review.debt_high",
        "agent_runtime",
        {
            "origin": "server_scheduler",
            "due_review_count": due_review_count,
            "scenario": "review_debt_rescue_v1",
            "window_key": window_key,
            "evening_window": bool(current_window and "evening" in current_window["kinds"]),
        },
        severity="warning" if due_review_count >= 10 else "info",
        # One opportunity per day is enough.  If the user snoozes or rejects
        # it, the normal Coach policy should not keep creating pressure.
        dedupe_key=f"agent-runtime:review-debt:{window_key}",
        occurred_at=current,
        dedupe_window_hours=24.0,
    )
    result = await evaluate_coach_event(
        db,
        user_id,
        event,
        include_recent_notes=False,
        include_memories=bool(preferences.get("ai_judgement_enabled", False)),
        preferences=preferences,
        snapshot=snapshot,
    )
    return {
        "status": "nudge_created" if result.get("nudge") else "skipped",
        "reason": str((result.get("policy") or {}).get("reason") or "policy_blocked"),
        "due_review_count": due_review_count,
        **result,
    }


def _select_proactive_learning_candidate(recommendations: dict[str, Any]) -> dict[str, Any] | None:
    """Pick one high-value, clearly actionable learning candidate."""
    eligible: list[dict[str, Any]] = []
    for item in recommendations.get("items") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("task_type") or "") not in PROACTIVE_LEARNING_TASK_TYPES:
            continue
        score = float(item.get("score") or 0.0)
        if score < PROACTIVE_LEARNING_MIN_SCORE:
            continue
        if int(item.get("concept_id") or 0) <= 0:
            continue
        eligible.append(item)
    if not eligible:
        return None
    return max(eligible, key=lambda item: float(item.get("score") or 0.0))


def _proactive_candidate_payload(candidate: dict[str, Any], model_version: str | None) -> dict[str, Any]:
    """Persist only bounded, explainable recommendation fields on the Coach event."""
    component_keys = {
        "forgetting_risk",
        "goal_relevance",
        "prerequisite_blockage",
        "error_frequency",
        "urgency",
        "recent_fatigue",
    }
    raw_components = candidate.get("score_components") or {}
    components = {
        key: round(float(raw_components.get(key) or 0.0), 4)
        for key in component_keys
        if key in raw_components
    }
    return {
        "origin": "server_scheduler",
        "scenario": "proactive_learning_v1",
        "task_type": str(candidate.get("task_type") or "")[:40],
        "concept_id": int(candidate.get("concept_id") or 0),
        "concept_name": str(candidate.get("concept_name") or "")[:120],
        "score": round(float(candidate.get("score") or 0.0), 4),
        "score_components": components,
        "reason": str(candidate.get("reason") or "")[:500],
        "suggested_action": str(candidate.get("suggested_action") or "")[:300],
        "estimated_minutes": int(candidate.get("estimated_minutes") or 0) or None,
        "mastery_estimate": candidate.get("mastery_estimate"),
        "confidence": candidate.get("confidence"),
        "forgetting_risk": candidate.get("forgetting_risk"),
        "goal_id": candidate.get("goal_id"),
        "goal_title": str(candidate.get("goal_title") or "")[:120] or None,
        "blocked_concept_id": candidate.get("blocked_concept_id"),
        "blocked_concept_name": str(candidate.get("blocked_concept_name") or "")[:120] or None,
        "evidence_ids": [int(value) for value in (candidate.get("evidence_ids") or [])[:5]],
        "review_schedule_id": candidate.get("review_schedule_id"),
        "recommendation_model_version": str(model_version or "")[:80] or None,
    }


async def run_proactive_learning_cycle(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    p2_prepared: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate one user for the single highest-value cognitive learning nudge."""
    current = to_db_utc(now) if now is not None else utc_now_db()
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, user_id)
    preference_row = await db.scalar(
        select(CoachPreference)
        .where(CoachPreference.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if preference_row is None:
        return {"status": "skipped", "reason": "not_opted_in", "nudge": None, "scenario": "proactive_learning_v1"}
    preferences = coach_preferences_to_dict(preference_row)
    if not preferences.get("enabled") or not preferences.get("proactive_enabled"):
        return {"status": "skipped", "reason": "proactive_disabled", "nudge": None, "scenario": "proactive_learning_v1"}

    snapshot = await build_learning_snapshot(
        db,
        user_id,
        include_recent_notes=False,
        # Prescreen is always free. Embedding/model calls belong exclusively to
        # P2's separately reserved, bounded phase outside the worker DB lock.
        include_memories=False,
        allow_external_models=False,
        now=current,
        time_zone=str(preferences.get("time_zone") or "UTC"),
    )
    from app.services.coach_proactivity_service import schedule_context
    schedule = await schedule_context(db, user_id, preferences, current)
    window = schedule["current"]
    if not window:
        return {"status": "skipped", "reason": "outside_routine_window", "nudge": None, "scenario": "proactive_learning_v1"}
    if preferences.get("ai_judgement_enabled") and p2_prepared is None:
        from app.models.agent import AgentJob
        from app.services.coach_time_service import local_day_utc_bounds
        local_day, _, _ = local_day_utc_bounds(current, time_zone=preferences.get("time_zone") or "UTC")
        failed = await db.scalar(select(AgentJob.id).where(
            AgentJob.user_id == user_id, AgentJob.agent == "proactive_ai", AgentJob.status == "failed",
            AgentJob.run_key == f"coach-p2:{local_day}:{window['id']}",
        ))
        if failed:
            return {"status": "skipped", "reason": "ai_judgement_failed", "nudge": None,
                    "scenario": "proactive_learning_v1"}
    recommendations = await list_learning_recommendations(db, user_id, limit=20, as_of=current)
    candidate = _select_proactive_learning_candidate(recommendations)
    from app.services.coach_proactive_judgement import rule_candidates, additional_rule_candidates
    chosen_rule = None
    selected_copy = None
    # A prepared decision is untrusted until its evidence, settings, and actual
    # window are rechecked under the same lock as the final policy gate.
    if (p2_prepared and p2_prepared.get("user_id") == int(user_id)
            and preferences.get("ai_judgement_enabled")
            and p2_prepared.get("window") == window["id"]):
        available = await rule_candidates(db, user_id, current, str(preferences.get("time_zone") or "UTC"))
        output = p2_prepared.get("output") or {}
        if available and output.get("decision") == "none":
            return {"status": "skipped", "reason": "model_judged_no_nudge", "nudge": None,
                    "scenario": "proactive_learning_v1"}
        matched = next((c for c in available if c["candidate_id"] == output.get("candidate_id")), None)
        if matched and set(map(str, output.get("evidence_ids") or [])).issubset(
            set(map(str, matched["evidence_ids"]))
        ):
            chosen_rule = matched
            selected_copy = {**output, "locale": p2_prepared.get("locale", "zh-CN"),
                             "source_items": matched.get("source_items") or [],
                             "concept_name": matched["payload"].get("concept_name")}
    if chosen_rule and chosen_rule["kind"] == "recommendation":
        candidate = next((item for item in recommendations.get("items") or [] if
            f"recommendation:{item.get('task_type')}:{item.get('concept_id')}" == chosen_rule["candidate_id"]), candidate)
    if chosen_rule and chosen_rule["kind"] == "review_debt":
        candidate = None
    extra = (chosen_rule if chosen_rule and chosen_rule["kind"] not in ("recommendation", "review_debt")
             else None)
    if candidate is None and extra is None:
        due_count = int((snapshot.get("review") or {}).get("due_review_count") or 0)
        if due_count < PROACTIVE_REVIEW_DEBT_THRESHOLD:
            extras = await additional_rule_candidates(db, user_id, current,
                str(preferences.get("time_zone") or "UTC"))
            extra = extras[0] if extras else None
    if extra is not None:
        payload = {**extra["payload"], "origin": "server_scheduler", "scenario": "proactive_learning_v1",
                   "source_items": extra.get("source_items") or [],
                   "candidate_id": extra["candidate_id"], "candidate_kind": extra["kind"], "evidence_ids": extra["evidence_ids"],
                   "window_key": window["id"], "evening_window": "evening" in window["kinds"]}
        event = await record_coach_event(db, user_id, extra["event_type"], "agent_runtime", payload,
            severity="info", dedupe_key=f"agent-runtime:p2-rule:{window['id']}:{extra['candidate_id']}",
            occurred_at=current, dedupe_window_hours=24.0)
        result = await evaluate_coach_event(db, user_id, event, include_recent_notes=False,
            include_memories=False, preferences=preferences, snapshot=snapshot,
            p2_judgement=selected_copy)
        return {"status": "nudge_created" if result.get("nudge") else "skipped",
                "reason": str((result.get("policy") or {}).get("reason") or "policy_blocked"),
                "candidate_type": extra["kind"], "candidate_score": None,
                "scenario": "proactive_learning_v1", **result}
    if candidate is None:
        due_review_count = int((snapshot.get("review") or {}).get("due_review_count") or 0)
        if due_review_count < PROACTIVE_REVIEW_DEBT_THRESHOLD:
            return {
                "status": "skipped",
                "reason": "no_high_value_learning_candidate",
                "due_review_count": due_review_count,
                "nudge": None,
                "scenario": "proactive_learning_v1",
            }
        event = await record_coach_event(
            db,
            user_id,
            "review.debt_high",
            "agent_runtime",
            {
                "origin": "server_scheduler",
                "due_review_count": due_review_count,
                "scenario": "review_debt_rescue_v1",
                "window_key": window["id"],
                "evening_window": "evening" in window["kinds"],
                "candidate_kind": "review_debt",
            },
            severity="warning" if due_review_count >= 10 else "info",
            dedupe_key=f"agent-runtime:review-debt:{window['id']}",
            occurred_at=current,
            dedupe_window_hours=24.0,
        )
        result = await evaluate_coach_event(
            db,
            user_id,
            event,
            include_recent_notes=False,
            include_memories=bool(preferences.get("ai_judgement_enabled", False)),
            preferences=preferences,
            snapshot=snapshot,
            p2_judgement=selected_copy,
        )
        return {
            "status": "nudge_created" if result.get("nudge") else "skipped",
            "reason": str((result.get("policy") or {}).get("reason") or "policy_blocked"),
            "due_review_count": due_review_count,
            "candidate_type": "review_debt",
            "candidate_score": None,
            "concept_id": None,
            "scenario": "proactive_learning_v1",
            **result,
        }

    payload = _proactive_candidate_payload(candidate, recommendations.get("model_version"))
    task_type = str(payload.get("task_type") or "unknown")
    payload["candidate_kind"] = f"recommendation:{task_type}" if task_type != "unknown" else "recommendation"
    payload.update(window_key=window["id"], evening_window="evening" in window["kinds"])
    concept_id = int(payload.get("concept_id") or 0)
    blocked_id = int(payload.get("blocked_concept_id") or 0)
    score = float(payload.get("score") or 0.0)
    event = await record_coach_event(
        db,
        user_id,
        "learning.priority_detected",
        "agent_runtime",
        payload,
        severity="warning" if score >= PROACTIVE_LEARNING_HIGH_SCORE else "info",
        dedupe_key=f"agent-runtime:learning-priority:{window['id']}:{task_type}:{concept_id}:{blocked_id}",
        occurred_at=current,
        dedupe_window_hours=24.0,
    )
    result = await evaluate_coach_event(
        db,
        user_id,
        event,
        include_recent_notes=False,
        include_memories=bool(preferences.get("ai_judgement_enabled", False)),
        preferences=preferences,
        snapshot=snapshot,
        p2_judgement=selected_copy,
    )
    return {
        "status": "nudge_created" if result.get("nudge") else "skipped",
        "reason": str((result.get("policy") or {}).get("reason") or "policy_blocked"),
        "due_review_count": int((snapshot.get("review") or {}).get("due_review_count") or 0),
        "candidate_type": task_type,
        "candidate_score": score,
        "concept_id": concept_id,
        "candidate": candidate,
        "scenario": "proactive_learning_v1",
        **result,
    }
