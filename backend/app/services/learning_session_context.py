"""Bounded, read-only learning facts shared by the Coach and external clients."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models.coach import CoachPreference
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.knowledge import KnowledgeSource, KnowledgeSourceRevision
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.services.learning_handoff_service import HandoffError, read_handoff, resolve_handoff_scope, resume_pointer
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.services.adaptive_teaching_service import is_resume_request, scoped_teaching_adjustment, teaching_move
from app.services.learning_event_service import CanonicalEventType
from app.services.learning_candidates import count_goal_reviews
from app.services.learning_intent import parse_turn_intent
from app.services.learning_snapshot_service import count_due_reviews
from app.services.outcome_service import ASSESSMENT_MODES, mastery_projection, policy_for, retest_readiness
from app.services.prompt_assembler import trim_session_context
from app.services.teaching_policy_service import TEACHING_POLICY_VERSION, teaching_policy_view
from app.utils.error_safety import redact_sensitive_text
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

MAX_CONTEXT_BYTES = 4096
MAX_CONTEXT_TOPIC_CHARS = 120
_GOAL_COUNT = 3
_OPEN_TASKS = ("pending", "in_progress")
_PENDING_RETESTS = ("scheduled", "needs_question", "awaiting_review")
_PROACTIVITY_LEVELS = {"quiet", "medium", "active"}
_GOAL_STATUSES = {"active", "completed", "paused"}
_MATERIAL_DIGEST = re.compile(r"[0-9a-f]{64}")
_GOAL_VIEW_COLUMNS = (Goal.id, Goal.title, Goal.status, Goal.material_id, Goal.folder_path)
_TASK_VIEW_COLUMNS = (Task.id, Task.title, Task.status, Task.planned_date, Task.chapter_id)


class LearningScopeNotFound(LookupError):
    """The requested scope is missing, unowned, or inconsistent."""


def _label(value: str | None) -> str:
    return redact_sensitive_text(value, max_chars=56, fallback="未命名")


def _json_bytes(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _version(prefix: str, payload: dict) -> str:
    return prefix + hashlib.sha256(_json_bytes(payload)).hexdigest()[:20]


def _goal_view(goal: Goal) -> dict:
    status = goal.status if goal.status in _GOAL_STATUSES else "unknown"
    return {"id": goal.id, "title": _label(goal.title), "status": status}


async def _resolve_scope(db: AsyncSession, user_id: int, goal_id: int | None, task_id: int | None):
    if task_id is not None:
        row = (await db.execute(
            select(Goal, Task).join(Task, Task.goal_id == Goal.id)
            .where(Task.id == task_id, Goal.user_id == user_id)
            .options(load_only(*_GOAL_VIEW_COLUMNS, raiseload=True), load_only(*_TASK_VIEW_COLUMNS, raiseload=True))
        )).one_or_none()
        if row is None or (goal_id is not None and row.Goal.id != goal_id):
            raise LearningScopeNotFound
        return row.Goal, row.Task, [], False

    owned_goals = select(Goal).where(Goal.user_id == user_id).options(load_only(*_GOAL_VIEW_COLUMNS, raiseload=True))
    if goal_id is not None:
        goal = await db.scalar(owned_goals.where(Goal.id == goal_id))
        if goal is None:
            raise LearningScopeNotFound
    else:
        active = list(await db.scalars(
            owned_goals.where(Goal.status == "active")
            .order_by(Goal.deadline.is_(None), Goal.deadline, Goal.id).limit(_GOAL_COUNT + 1)
        ))
        if len(active) != 1:
            return None, None, [_goal_view(item) for item in active[:_GOAL_COUNT]], len(active) > _GOAL_COUNT
        goal = active[0]
    task = await db.scalar(select(Task).where(
        Task.goal_id == goal.id, Task.status.in_(_OPEN_TASKS),
    ).options(load_only(*_TASK_VIEW_COLUMNS, raiseload=True)).order_by(
        Task.status != "in_progress", Task.planned_date.is_(None), Task.planned_date, Task.id).limit(1))
    return goal, task, [], False


async def _preferences(db: AsyncSession, user_id: int) -> dict:
    preference = (await db.execute(select(
        CoachPreference.proactivity_level, CoachPreference.review_reminder_enabled,
    ).where(CoachPreference.user_id == user_id))).one_or_none()
    if preference is None:
        return {"proactivity_level": "quiet", "review_reminder_enabled": True}
    level = preference.proactivity_level
    return {
        "proactivity_level": level if level in _PROACTIVITY_LEVELS else "quiet",
        "review_reminder_enabled": bool(preference.review_reminder_enabled),
    }


async def _source_refs(db: AsyncSession, user_id: int, material_ids: list[int]) -> tuple[list[dict], str]:
    if not material_ids:
        return [], "missing"
    rows = (await db.execute(
        select(
            Material.id, Material.content_hash, KnowledgeSource.id.label("source_id"),
            KnowledgeSource.status, KnowledgeSourceRevision.revision,
        )
        .select_from(Material)
        .outerjoin(KnowledgeSource, and_(
            KnowledgeSource.user_id == user_id,
            KnowledgeSource.source_type == "material",
            KnowledgeSource.source_record_id == Material.id,
        ))
        .outerjoin(KnowledgeSourceRevision, and_(
            KnowledgeSourceRevision.knowledge_source_id == KnowledgeSource.id,
            KnowledgeSourceRevision.user_id == user_id,
            KnowledgeSourceRevision.revision == KnowledgeSource.current_revision,
            KnowledgeSourceRevision.status == "current",
        ))
        .where(Material.user_id == user_id, Material.id.in_(material_ids))
        .order_by(Material.id)
    )).all()
    sources = []
    stale = False
    for material_id, content_hash, source_id, status, revision in rows:
        if source_id is not None:
            if status != "active" or revision is None:
                stale = True
                continue
            sources.append({"type": "knowledge_source", "id": source_id, "revision": revision,
                            "material_id": material_id})
        elif content_hash and _MATERIAL_DIGEST.fullmatch(content_hash):
            sources.append({"type": "material", "id": material_id, "revision": content_hash})
    if stale:
        return sources, "stale"
    return sources, "available" if sources else "missing"


async def _evidence(db: AsyncSession, user_id: int, goal_id: int, task_id: int | None, topic: str):
    rows = select(
        LearnerEvidence.id, LearnerEvidence.concept_id, LearnerEvidence.score,
        LearningEvent.id.label("event_id"), LearningEvent.timestamp.label("event_at"),
    ).join(LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id).where(
        LearnerEvidence.user_id == user_id, LearnerEvidence.evidence_category == "direct",
        LearnerEvidence.source_type.in_(("output_evaluation", "outcome_retest")),
        LearningEvent.user_id == user_id, LearningEvent.goal_id == goal_id,
        LearningEvent.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED,
        LearningEvent.source == "first_party_outcome",
    )
    if task_id is not None:
        rows = rows.where(LearningEvent.task_id == task_id)
    scoped = rows.subquery()
    total = await db.scalar(select(func.count(func.distinct(scoped.c.event_id))))
    summary = {"status": "insufficient_evidence", "verified_attempts": int(total or 0), "refs": []}
    if not total:
        return summary, []

    recent = (await db.execute(
        select(scoped.c.event_id, scoped.c.event_at).distinct()
        .order_by(scoped.c.event_at.desc(), scoped.c.event_id.desc()).limit(3)
    )).all()
    summary.update(status="partial", refs=[
        {"type": "learning_event", "id": event_id, "observed_at": to_utc_iso(moment)}
        for event_id, moment in recent
    ])
    ranked = select(scoped, func.row_number().over(
        partition_by=scoped.c.concept_id,
        order_by=(scoped.c.event_at.desc(), scoped.c.id.desc()),
    ).label("position")).subquery()
    gaps_query = (
        select(Concept.id, Concept.name, UserConceptState.mastery_estimate,
               UserConceptState.confidence, ranked.c.event_id)
        .join(ranked, ranked.c.concept_id == Concept.id)
        .join(UserConceptState, and_(UserConceptState.concept_id == Concept.id,
                                    UserConceptState.user_id == user_id))
        .where(Concept.user_id == user_id, Concept.review_status == "confirmed",
               ranked.c.position == 1, ranked.c.score == 0)
    )
    if topic:
        gaps_query = gaps_query.order_by(func.lower(Concept.name).contains(topic.lower(), autoescape=True).desc())
    gaps = (await db.execute(gaps_query.order_by(UserConceptState.mastery_estimate, Concept.id).limit(2))).all()
    return summary, [
        {"concept_id": concept_id, "name": _label(name), "status": "hypothesis",
         "mastery_estimate": round(mastery, 2), "confidence": round(confidence, 2), "event_id": event_id}
        for concept_id, name, mastery, confidence, event_id in gaps
    ]


async def _retest(db: AsyncSession, user_id: int, goal_id: int, task_id: int | None, day, retest_id=None, *, preloaded_readiness: dict | None = None):
    pending = OutcomeRetest.status.in_(_PENDING_RETESTS)
    query = (
        select(OutcomeRetest)
        .join(Task, and_(Task.id == OutcomeRetest.task_id, Task.goal_id == goal_id))
        .join(OutputEvaluation, and_(OutputEvaluation.id == OutcomeRetest.evaluation_id,
                                    OutputEvaluation.user_id == user_id,
                                    OutputEvaluation.task_id == OutcomeRetest.task_id))
        .where(OutcomeRetest.user_id == user_id, OutcomeRetest.goal_id == goal_id)
        .options(load_only(
            OutcomeRetest.id, OutcomeRetest.user_id, OutcomeRetest.goal_id, OutcomeRetest.task_id,
            OutcomeRetest.evaluation_id, OutcomeRetest.status, OutcomeRetest.due_date,
            OutcomeRetest.mode, OutcomeRetest.evidence_quality, OutcomeRetest.answer_without_hints,
            raiseload=True,
        ))
    )
    if task_id is not None:
        query = query.where(OutcomeRetest.task_id == task_id)
    if retest_id is not None:
        query = query.where(OutcomeRetest.id == retest_id)
    row = await db.scalar(query.order_by(
        case((pending, 0), else_=1), case((pending, OutcomeRetest.due_date)),
        OutcomeRetest.completed_at.desc(), OutcomeRetest.id.desc(),
    ).limit(1))
    if row is None:
        return None
    status = row.status if row.status in (*_PENDING_RETESTS, "passed", "failed") else "unknown"
    view = {"id": row.id, "status": status, "mastery_status": mastery_projection(row)}
    if row.status in ("scheduled", "needs_question"):
        readiness = preloaded_readiness if (preloaded_readiness is not None and row.id == retest_id) else await retest_readiness(db, row, today=day)
        view.update(ready=readiness["ready"], effective_due_date=readiness["effective_due_date"],
                    pending_remediation=readiness["pending_remediation"])
    return view


def _next_step(goal, task, retest, *, today, due_count, needs_goal_choice) -> dict:
    if goal is None or goal.status != "active":
        return {"kind": "choose_goal" if needs_goal_choice or goal is not None else "clarify_goal"}
    if retest and retest["status"] == "failed":
        # An independently failed retest is not a pass or a generic to-do.
        # Suggest inspecting its evidence; never create new tasks without consent.
        return {"kind": "review_failed_retest", "retest_id": retest["id"]}
    if retest and retest.get("pending_remediation"):
        step = {"kind": "complete_remediation", "retest_id": retest["id"]}
        if task and task.status in _OPEN_TASKS:
            step.update(task_id=task.id, overdue=bool(task.planned_date and task.planned_date < today))
        return step
    if retest and retest.get("ready"):
        kind = "select_retest_question" if retest["status"] == "needs_question" else "take_retest"
        return {"kind": kind, "retest_id": retest["id"]}
    if task and task.status in _OPEN_TASKS and (
        task.status == "in_progress" or task.planned_date is None or task.planned_date <= today
    ):
        return {"kind": "continue_task", "task_id": task.id,
                "overdue": task.planned_date is not None and task.planned_date < today}
    if due_count:
        return {"kind": "review_due"}
    if retest and retest["status"] == "awaiting_review":
        return {"kind": "review_assessment", "retest_id": retest["id"]}
    if retest and retest["status"] in _PENDING_RETESTS:
        return {"kind": "wait_for_retest", "retest_id": retest["id"]}
    return {"kind": "prepare_task", "task_id": task.id} if task and task.status in _OPEN_TASKS else {"kind": "choose_practice"}


async def build_learning_session_context(
    db: AsyncSession, user_id: int, *, goal_id: int | None = None, task_id: int | None = None,
    topic: str | None = None, include_preferences: bool = True, now: datetime | None = None,
    skill: dict | None = None, conversation_id: int | None = None,
) -> dict:
    """Build a fresh snapshot. Only allowlisted fields enter the shared model view."""
    moment = to_db_utc(now) if now is not None else utc_now_db()
    turn_intent = parse_turn_intent(topic)
    with db.no_autoflush:
        primary = None
        decision = None
        local_chat = conversation_id is not None and goal_id is None and task_id is None
        resume = turn_intent.intent in {"resume", "seek_advice"}
        if local_chat and not resume:
            try:
                linked, _ = await resolve_handoff_scope(db, user_id, conversation_id=conversation_id)
            except HandoffError as exc:
                raise LearningScopeNotFound from exc
            goal_id = linked.id if linked else None
        # Only pull unified default focus when resuming / seeking advice (C04/F4: explicit unrelated topic
        # with a time constraint like "我只有十分钟，今天先讲法语发音" must NOT inject Python retest!).
        if resume and turn_intent.available_minutes != 0:
            from app.services.learning_focus_service import resolve_learning_focus
            try:
                decision = await resolve_learning_focus(db, user_id, goal_id=goal_id, task_id=task_id,
                    conversation_id=conversation_id if local_chat else None, now=moment, topic=topic, action_only=True)
            except HandoffError as exc:
                raise LearningScopeNotFound from exc
            primary = decision["primary_focus"]
        independent = (local_chat and not goal_id and not primary) or bool(
            primary and primary.get("conversation_id") and not primary["goal_id"])
        if independent:
            goal, task, candidates, more_goals = None, None, [], False
        elif decision and decision.get("_goal") is not None and task_id is None:
            goal, task, candidates, more_goals = decision["_goal"], decision.get("_task"), [], False
        else:
            goal, task, candidates, more_goals = await _resolve_scope(db, user_id,
                primary["goal_id"] if primary else goal_id, task_id)
        # Detach unrelated explicit topic from active goal's blocking retest (C04 / F4) while keeping
        # ambiguous multi-goal choose_goal intact when goal is None.
        detached_explicit_topic = False
        if (
            turn_intent.intent == "explicit_topic"
            and goal_id is None
            and task_id is None
            and goal is not None
            and bool(turn_intent.explicit_topic)
        ):
            needle = turn_intent.explicit_topic.strip().casefold()
            g_title = (goal.title or "").casefold()
            matches_goal = len(needle) >= 2 and (needle in g_title or (len(g_title) >= 2 and g_title in needle))
            if not matches_goal and (
                turn_intent.available_minutes is not None
                or turn_intent.no_quiz
                or turn_intent.direct_style
                or bool(re.search(r"今天先|先讲|改学|换(?:成|个)|只讲|只看", topic or ""))
            ):
                detached_explicit_topic = True
        zone = decision["_zone"] if (decision and decision.get("_zone")) else (await resolve_analysis_time_zone(db, user_id))[0]
        day = to_utc(moment).astimezone(ZoneInfo(zone)).date()
        preferences = await _preferences(db, user_id) if include_preferences else None
        if independent or detached_explicit_topic:
            due = 0
        elif goal is None:
            due = await count_due_reviews(db, user_id, moment)
        elif primary:
            due = decision["counts"]["due_reviews"]
        else:
            due = await count_goal_reviews(db, user_id, moment, goal)
        assessment = await policy_for(db, user_id, goal.id) if (goal is not None and not detached_explicit_topic) else None

        material_ids = [
            value for value in (assessment.source_material_id if assessment else None,
                                goal.material_id if (goal and not detached_explicit_topic) else None) if value is not None
        ]
        if task is not None and task.chapter_id is not None and not detached_explicit_topic:
            material_id = await db.scalar(select(Chapter.material_id).where(Chapter.id == task.chapter_id))
            if material_id is not None:
                material_ids.append(material_id)
        refs, source_status = await _source_refs(db, user_id, material_ids)
        evidence = {"status": "insufficient_evidence", "verified_attempts": 0, "refs": []}
        gaps, retest, teaching_adjustment = [], None, None
        teaching_task = None
        if goal is not None and not detached_explicit_topic and turn_intent.intent not in {"stop", "direct_answer"} and turn_intent.available_minutes != 0:
            evidence, gaps = await _evidence(db, user_id, goal.id, task_id, (topic or "").strip()[:MAX_CONTEXT_TOPIC_CHARS])
            preloaded_ready = decision.get("_retest_readiness") if decision else None
            retest = await _retest(db, user_id, goal.id, task_id, day, primary["retest_id"] if primary else None, preloaded_readiness=preloaded_ready)
            teaching_task = task_id or (task.id if task else None)
            if primary and primary["retest_id"]:
                teaching_task = primary.get("task_id") or await db.scalar(select(OutcomeRetest.task_id).where(
                    OutcomeRetest.id == primary["retest_id"], OutcomeRetest.user_id == user_id))
            teaching_adjustment = await scoped_teaching_adjustment(
                db, user_id, goal.id, teaching_task,
                pending_remediation=(retest or {}).get("pending_remediation", 0),
            )
        if (
            primary
            and primary["kind"] == "take_retest"
            and not decision["rolling_brief"]["deferred"]
            and turn_intent.intent not in {"stop", "direct_answer"}
            and turn_intent.available_minutes != 0
            and not detached_explicit_topic
        ):
            move = {"move": "independent_check", "questions": 1}
        else:
            move = await teaching_move(db, user_id, goal_id=goal.id if (goal and not detached_explicit_topic) else None,
                task_id=teaching_task if (goal and not detached_explicit_topic) else None,
                topic=topic, adjustment=teaching_adjustment, now=moment,
                material_id=material_ids[0] if material_ids else None,
                conversation_id=conversation_id)
            if primary and move["move"] not in {"answer_directly", "pause"}:
                if primary["kind"] == "pause" or decision["rolling_brief"]["deferred"]:
                    move = {"move": "pause", "questions": 0, "reason": "time_budget"}
                elif primary["kind"] == "take_retest":
                    move = {"move": "independent_check", "questions": 1}
                elif primary["kind"] == "micro_action":
                    move = {
                        "move": "short_example" if turn_intent.no_quiz else "active_recall",
                        "questions": 0 if turn_intent.no_quiz else 1,
                        "minutes": decision["rolling_brief"]["estimated_minutes"],
                    }

    snapshot = {
        "policy_version": TEACHING_POLICY_VERSION, "teaching_policy": teaching_policy_view(),
        "preference_revision": _version("pref-", preferences) if preferences is not None else None,
        "preferences": preferences,
        "scope_status": "resolved" if goal else "choose_goal" if candidates else "no_active_goal",
        "goal_summary": _goal_view(goal) if goal else None,
        "goal_candidates": candidates, "more_goals": more_goals,
        "active_task": (
            {"id": task.id, "title": _label(task.title),
             "status": task.status if task.status in (*_OPEN_TASKS, "completed") else "unknown",
             "planned_date": task.planned_date.isoformat() if task.planned_date else None}
            if task else None
        ),
        "assessment_mode": assessment.mode if assessment and assessment.mode in ASSESSMENT_MODES else "goal_based",
        "teaching_adjustment": teaching_adjustment, "teaching_move": move,
        "evidence_summary": evidence, "suspected_gaps": gaps, "retest": retest,
        "due_reviews": {"count": due, "scope": "conversation" if independent else "goal" if goal else "account"},
        "source_status": source_status, "source_refs": refs,
        "recommended_next_step": {} if primary else _next_step(goal, task, retest, today=day, due_count=due, needs_goal_choice=bool(candidates)),
        "allowed_actions": ["read"],
    }
    # For an unqualified continuation, consume the shared decision rather than
    # ranking the same evidence a second time. Explicit questions retain scope.
    if independent and not primary:
        snapshot["recommended_next_step"] = {"kind": "answer_question"}
    if detached_explicit_topic:
        snapshot["recommended_next_step"] = {"kind": "explicit_topic"}
        snapshot.pop("action_route", None)
        snapshot.pop("action_id", None)
        if turn_intent.available_minutes is not None:
            snapshot["lesson_plan"] = {
                "estimated_minutes": turn_intent.available_minutes,
                "focus": f"本轮围绕「{_label(turn_intent.explicit_topic)}」安排不超过 {turn_intent.available_minutes} 分钟，原有学习进度保留。",
                "month": "",
                "week": "",
                "deferred": False,
            }
    if primary:
        kind = primary["kind"]
        step = {"kind": kind}
        if primary["retest_id"]:
            step["retest_id"] = primary["retest_id"]
        if kind in ("continue_task", "prepare_task", "complete_remediation"):
            step.update(task_id=primary["task_id"], overdue=primary.get("overdue", False))
        if kind == "micro_action":
            step.update(goal_id=primary["goal_id"], verification_mode="practice_only")
            if primary.get("card_id"):
                step["card_id"] = primary["card_id"]
            if primary.get("deferred_retest_id"):
                step["deferred_retest_id"] = primary["deferred_retest_id"]
        if kind == "resume_handoff":
            brief = primary["handoff_summary"]
            step.update(goal_id=primary["goal_id"], study_date=brief["study_date"])
            if primary["goal_id"]:
                saved = (await read_handoff(db, user_id, primary["goal_id"], timezone=zone, now=moment))["handoff"]
                if saved:
                    snapshot["teaching_resume"] = resume_pointer(saved)
            else:
                snapshot["teaching_resume"] = {**brief, "goal_id": None}
        snapshot["recommended_next_step"] = step
        snapshot["action_id"] = primary["action_id"]
        if primary["route"]:
            snapshot["action_route"] = primary["route"]
        plan = decision["rolling_brief"]
        snapshot["lesson_plan"] = {key: plan[key] for key in ("estimated_minutes", "focus", "month", "week", "deferred")}
    if move["move"] in {"answer_directly", "pause"} and move.get("reason") != "time_budget":
        snapshot["recommended_next_step"] = {"kind": move["move"]}
        snapshot.pop("action_route", None)
        snapshot.pop("action_id", None)
        snapshot.pop("lesson_plan", None)
    elif (primary and "lesson_plan" in snapshot and not snapshot["lesson_plan"]["deferred"]
          and snapshot["lesson_plan"]["estimated_minutes"] > 10 and move["questions"] > 0):
        from app.services.note_diagnosis_service import list_active_note_probes
        probes = await list_active_note_probes(db, user_id, limit=1, now=moment, primary=primary)
        if probes:
            snapshot["optional_counterexample"] = {"probe_id": probes[0].id,
                "question": redact_sensitive_text(probes[0].socratic_probe, max_chars=140)}
    if skill:
        snapshot["skill"] = {"id": str(skill["id"])[:48], "version": int(skill.get("revision", 1))}
    # Truncate whole optional items via PromptAssembler's trim_session_context (D10: records
    # even optional_counterexample removal cleanly without copying raw prose).
    trim_res = trim_session_context(snapshot, byte_budget=MAX_CONTEXT_BYTES, reserve_bytes=112)
    snapshot = trim_res.snapshot
    if trim_res.truncated:
        snapshot["truncated"] = True
        dropped = [d.field for d in trim_res.diagnostics if d.status != "included"]
        if dropped:
            candidate = {**snapshot, "trimmed_fields": dropped}
            if len(_json_bytes(candidate)) <= MAX_CONTEXT_BYTES - 96:
                snapshot = candidate
    snapshot["context_version"] = _version("ctx-", snapshot)
    snapshot["generated_at"] = to_utc_iso(moment)
    return snapshot
