"""Persistent, tenant-scoped friction feedback. Never writes ability evidence."""
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.outcome import OutcomeRetest
from app.models.coach import CoachNudge, CoachPreference
from app.models.learning_event import LearningEvent
from app.services.coach_time_service import is_quiet_time
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.learning_recommendation_service import compute_active_focus
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

FRICTION_ESCAPE_COOLDOWN_HOURS = 48
ACTION_EVENTS = {
    "escape_used": CanonicalEventType.COACH_FRICTION_ESCAPE_USED,
    "opt_out": CanonicalEventType.COACH_FRICTION_OPT_OUT,
    "confirm_obstacle": CanonicalEventType.COACH_FRICTION_CONFIRMED,
}


async def friction_blocks(db: AsyncSession, user_id: int, now: datetime) -> dict[str, str]:
    """An opt-out is tied to the commitment, not the presenting skill or channel."""
    moment = to_db_utc(now)
    rows = await db.execute(select(LearningEvent.event_type, LearningEvent.event_data).where(
        LearningEvent.user_id == user_id, LearningEvent.source == "coach", LearningEvent.timestamp <= moment,
        (LearningEvent.event_type == ACTION_EVENTS["opt_out"]) |
        ((LearningEvent.event_type == ACTION_EVENTS["escape_used"]) &
         (LearningEvent.timestamp > moment - timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS)))))
    blocked = {}
    for event_type, data in rows:
        cid = (data or {}).get("commitment_id")
        if cid:
            if event_type == ACTION_EVENTS["opt_out"]:
                blocked[cid] = "commitment_opted_out"
            else:
                blocked.setdefault(cid, "commitment_cooldown")
    return blocked


async def record_friction_action(db: AsyncSession, user_id: int, *, commitment_id: str,
                                 action: str, goal_id: int | None = None,
                                 mode: str | None = None, reason: str | None = None,
                                 now: datetime | None = None) -> dict:
    if action not in ACTION_EVENTS:
        raise ValueError("Invalid friction action")
    if mode not in (None, "1min", "alt"):
        raise ValueError("Invalid escape mode")
    match = re.fullmatch(r"(task|retest):([1-9][0-9]*)", commitment_id)
    if not match:
        raise ValueError("Invalid commitment_id")
    await lock_user_mutation(db, user_id)
    kind, ident = match[1], int(match[2])
    if kind == "task":
        row = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
            Goal.user_id == user_id, Task.id == ident))
    else:
        row = await db.scalar(select(OutcomeRetest).where(
            OutcomeRetest.user_id == user_id, OutcomeRetest.id == ident))
    if row is None:
        raise ValueError("Commitment not found")
    if goal_id is not None:
        goal = await db.scalar(select(Goal).where(Goal.user_id == user_id, Goal.id == goal_id))
        if goal is None or row.goal_id != goal_id:
            raise ValueError("Goal not found or does not match commitment")
    current = to_db_utc(now) if now else utc_now_db()
    payload = {"commitment_id": commitment_id, "goal_id": row.goal_id,
               "action": action, "mode": mode}
    if action == "confirm_obstacle":
        payload["reason"] = (reason or "")[:200]
    await record_learning_event(db, user_id, ACTION_EVENTS[action], source="coach",
                                event_category="coach", payload=payload, occurred_at=current)
    result = {"ok": True, "commitment_id": commitment_id, "action": action}
    if action == "escape_used":
        result["cooldown_until"] = to_utc_iso(current + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS))
    elif action == "opt_out":
        result["opted_out"] = True
    else:
        result["state"] = "confirmed"
    return result


async def evaluate_commitment_friction(db: AsyncSession, user_id: int, *,
                                        goal, task, retest, primary: dict,
                                        moment: datetime) -> dict:
    moment = to_db_utc(moment)
    cid = primary.get("commitment_id")
    none = {"state": "none", "commitment_id": cid, "allow_one_minute_escape": False,
            "opted_out": False, "cooldown_until": None, "reason": ""}
    if not goal or not cid:
        return none
    events = list(await db.scalars(select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.timestamp <= moment,
        LearningEvent.event_type.in_(tuple(ACTION_EVENTS.values())),
        ((LearningEvent.event_type == ACTION_EVENTS["opt_out"]) |
         (LearningEvent.timestamp >= moment - timedelta(days=7))),
        LearningEvent.event_data["commitment_id"].as_string() == cid)))
    if any(e.event_type == ACTION_EVENTS["opt_out"] for e in events):
        return {**none, "opted_out": True, "reason": "已关闭该承诺的破冰建议"}
    recent = [e for e in events if e.timestamp >= moment - timedelta(days=7)]
    escapes = [e.timestamp for e in recent if e.event_type == ACTION_EVENTS["escape_used"]]
    if escapes and max(escapes) + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS) > moment:
        return {**none, "cooldown_until": to_utc_iso(max(escapes) + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS)),
                "reason": "破冰建议冷却中"}
    pref = await db.get(CoachPreference, user_id)
    if pref and (not pref.enabled or is_quiet_time(moment, time_zone=pref.time_zone,
            start=pref.quiet_hours_start, end=pref.quiet_hours_end)):
        return none

    from app.models.session import StudySession
    from app.models.pomodoro import Pomodoro
    from app.models.chat import ChatConversation
    goal_task_ids = set(await db.scalars(select(Task.id).join(Goal, Goal.id == Task.goal_id).where(
        Goal.user_id == user_id, Goal.id == goal.id)))
    activity, progress = set(), []
    for model, stamp in ((StudySession, StudySession.started_at), (Pomodoro, Pomodoro.started_at),
                         (ChatConversation, ChatConversation.updated_at)):
        rows = await db.scalars(select(model).where(model.user_id == user_id,
            stamp >= moment - timedelta(days=7), stamp <= moment))
        for row in rows:
            when = getattr(row, stamp.key)
            tid = getattr(row, "task_id", None)
            if tid and tid == primary.get("task_id"):
                progress.append(when)
            elif tid and tid not in goal_task_ids:
                continue
            else:
                activity.add(when)
    if task and task.completed_at and task.completed_at <= moment and task.id == primary.get("task_id"):
        progress.append(task.completed_at)
    if retest:
        completions = list(await db.scalars(select(Task.completed_at).join(Goal, Goal.id == Task.goal_id).where(
            Goal.user_id == user_id, Task.goal_id == goal.id, Task.parent_task_id == retest.task_id,
            Task.planner_origin == "remediation",
            Task.planning_idempotency_key.like(f"remediation:{retest.evaluation_id}:%"),
            Task.completed_at.is_not(None), Task.completed_at <= moment)))
        progress.extend(completions)
        if retest.completed_at and retest.completed_at <= moment:
            progress.append(retest.completed_at)
    last = max(progress) if progress else (retest.created_at if retest else moment - timedelta(days=7))
    confirmations = [e for e in recent if e.event_type == ACTION_EVENTS["confirm_obstacle"] and e.timestamp > last]
    state = "confirmed" if confirmations else "suspected"
    if not confirmations:
        nudges = await db.scalars(select(CoachNudge).where(CoachNudge.user_id == user_id))
        related = set()
        for n in nudges:
            meta = (n.explainability or {}).get("proactive") or {}
            nudge_goal = meta.get("goal_id", (n.suggested_action or {}).get("goal_id"))
            if nudge_goal is not None and str(nudge_goal) != str(goal.id):
                continue
            if meta.get("commitment_id") == cid or (
                not meta.get("commitment_id") and primary.get("task_id") and meta.get("task_id") == primary["task_id"]):
                related.add(n.id)
        feedback = await db.scalars(select(LearningEvent).where(
            LearningEvent.user_id == user_id, LearningEvent.timestamp >= moment - timedelta(days=7),
            LearningEvent.timestamp <= moment))
        explicit = 0
        for e in feedback:
            data = e.event_data or {}
            if (progress and e.timestamp <= max(progress)) or data.get("nudge_id") not in related:
                continue
            explicit += data.get("outcome") in {"later", "too_hard"}
        zone = ZoneInfo((pref.time_zone if pref else None) or "UTC")
        days = {to_utc(a).astimezone(zone).date() for a in activity if a > last}
        local_day = to_utc(moment).astimezone(zone).date()
        eligible = primary["kind"] in {"complete_remediation", "take_retest", "select_retest_question"} or (
            task and task.planned_date and (local_day - task.planned_date).days >= 2)
        active = await compute_active_focus(db, user_id, moment)
        if explicit < 2 and not (eligible and goal.id in active["goal_ids"] and len(days) >= 2):
            return none
    title = primary["title"]
    return {**none, "state": state, "allow_one_minute_escape": True,
            "reason": "已确认学习障碍" if confirmations else "该学习项已跨多个学习日未推进，可以先缩成 1 分钟极简起步",
            "one_minute_prompt": f"把「{title}」缩到 1 分钟：先不看资料，用一句话说说你现在卡在哪里或还记得什么？",
            "alternate_prompt": f"我想换一种更轻松的方式理解「{title}」，先给我一个直觉例子再出一道极简小题。"}
