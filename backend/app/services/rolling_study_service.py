"""Read-only working suggestions for an already resolved learning action.

Never call the focus resolver or a generator from here. Re-opening a lesson
projects the current local window, not a backlog of missed planning jobs.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n import user_locale
from app.models.adaptive_schedule import LearningAvailability
from app.models.goal import Goal, Task
from app.models.material import Material
from app.services.adaptive_schedule_service import MIN_BLOCK_MINUTES, _sha256, rolling_capacity
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.services.coach_time_service import local_day_utc_bounds, resolve_coach_time_zone
from app.services.hierarchical_plan_service import rolling_period_priorities
from app.services.learning_availability_service import DEFAULT_DAILY_MINUTES, MAX_DAILY_MINUTES
from app.services.learning_candidates import due_candidate
from app.utils.error_safety import redact_sensitive_text
from app.utils.utc import to_db_utc, to_utc_iso


_ZH_WINDOW = re.compile(
    r"(?:我|现在|今天|这次|本次|目前|临时|暂时|一共|大概|就|还|只|总共|最多|能|可以|\s)*"
    r"(?:有|剩下?|学|用|空出|挤出|安排|给我|留给我|就)\s*"
    r"(?:(\d{1,4}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])\s*分钟|半(?:个)?小时|一刻钟)"
    r"(?:的?时间|能学|可以学|可用|左右|了|啦|啊|学习)*\s*(?:接着学|继续学?)?"
)
_EN_WINDOW = re.compile(
    r"(?:today |right now )?(?:i (?:only |just )?have|i(?:'ve| have) (?:only |just )?got|"
    r"i can (?:study|spare)(?: for)?|only|just) (?:only |just )?(\d{1,4}|ten|five|fifteen)\s*"
    r"(?:min(?:ute)?s?)(?: left| today| to study| right now| available)*", re.I,
)


def explicit_available_minutes(message: str | None) -> int | None:
    """Parse only a current-turn availability statement, never prior chat or a title."""
    text = unicodedata.normalize("NFKC", message or "").strip().replace("’", "'")
    digits = "零一二三四五六七八九"
    for clause in re.split(r"[,。.!;，！；\n]", text):
        clause = clause.strip()
        match = _ZH_WINDOW.fullmatch(clause) or _EN_WINDOW.fullmatch(clause)
        if not match:
            continue
        if not match[1]:
            return 30 if "半" in clause else 15
        value = match[1].lower().replace("两", "二")
        if value.isdecimal():
            minutes = int(value)
        elif "十" in value:
            tens, ones = value.split("十")
            minutes = digits.index(tens or "一") * 10 + digits.index(ones or "零")
        elif value in digits:
            minutes = digits.index(value)
        else:
            minutes = {"five": 5, "ten": 10, "fifteen": 15}[value]
        return minutes if minutes <= MAX_DAILY_MINUTES else None
    return None


async def _scope(db, uid, primary):
    goal_id, task_id = primary.get("goal_id"), primary.get("task_id")
    if goal_id is None and task_id is None:
        return None
    stmt = (select(Goal.id, Goal.title, Goal.material_id, Goal.folder_path,
                   LearningAvailability.time_zone, LearningAvailability.default_minutes,
                   LearningAvailability.weekday_minutes)
            .outerjoin(LearningAvailability, (LearningAvailability.goal_id == Goal.id) &
                       (LearningAvailability.user_id == uid))
            .where(Goal.user_id == uid, Goal.status == "active"))
    if goal_id is not None:
        stmt = stmt.where(Goal.id == goal_id)
    if task_id is not None:
        stmt = stmt.join(Task, Task.goal_id == Goal.id).where(Task.id == task_id)
        if primary.get("kind") in ("continue_task", "prepare_task", "complete_remediation"):
            stmt = stmt.where(Task.status.in_(("pending", "in_progress")))
    goal = (await db.execute(stmt)).one_or_none()
    if goal is None:
        from app.services.learning_session_context import LearningScopeNotFound
        raise LearningScopeNotFound
    return goal


async def _review_reserve(db, uid, goal, primary, now):
    # Same live eligibility as the decision. The caller can pass its counts
    # alongside the primary to avoid a second read; never pick another action.
    if primary.get("kind") in {"review_due", "take_retest", "review_failed_retest", "direct_answer", "answer_question"}:
        return 0
    counts = primary.get("counts")
    if counts is None:
        mid = goal.material_id if goal else primary.get("material_id")
        materials = [mid] if mid else None
        if goal and goal.folder_path and not mid:
            from app.services.project_folder_service import material_matches_folder
            materials = [key for key, title in await db.execute(select(Material.id, Material.title)
                         .where(Material.user_id == uid)) if material_matches_folder(title, goal.folder_path)]
        _, counts = await due_candidate(db, uid, now, materials)
    # Reserve a short review window, not the entire overdue queue. These are
    # time estimates only, never FSRS writes or evidence of a completed review.
    return min(15, (counts.get("due_reviews", 0) + counts.get("due_retests", 0)) * 3 + counts.get("due_anki", 0))


def _lesson(primary, minutes, en):
    kind = primary.get("kind")
    step = (primary.get("handoff_summary") or {}).get("next_step") if kind == "resume_handoff" else None
    title = redact_sensitive_text(step or primary.get("title"), max_chars=56,
                                  fallback="this topic" if en else "当前内容")
    if not minutes:
        return ("Keep the stopping point and leave this step for the next available window." if en else
                "这次时间不够，保留断点，等下个空档再继续。")
    if kind == "take_retest":
        return (f"Allow {minutes} min for one independent attempt, without hints." if en else
                f"留 {minutes} 分钟独立试一道复测题，先不给提示，做完即可停。")
    if kind == "review_due":
        return (f"Allow {minutes} min for one item: {title}; stop there." if en else
                f"用 {minutes} 分钟做这一项：{title}，做完就可以停。")
    if kind == "clarify_goal":
        return (f"Start with one question or a passage in {minutes} min." if en else
                f"用 {minutes} 分钟从一个问题或一小段资料开始。")
    if kind in {"direct_answer", "answer_question"}:
        return (f"Use up to {minutes} min to answer the current question directly." if en else
                f"这次用不超过 {minutes} 分钟直接解答当前问题，不加练习。")
    if kind == "resume_handoff" and minutes <= 10:
        return (f"Resume from the stopping point: {title}; use just one example in {minutes} min, then pause." if en else
                f"从断点接上「{title}」，这次只用 {minutes} 分钟看一个短例子，先不追问。")
    if minutes <= 10:
        return (f"Use one short example for {title} in {minutes} min, then pause without extra questions." if en else
                f"这次用 {minutes} 分钟，只用一个短例子讲清「{title}」的关键一步，先不追问。")
    return (f"Spend up to {minutes} min on one step of {title}, then pause." if en else
            f"用 {minutes} 分钟推进「{title}」的一步，到下一个断点就可以停。")


async def rolling_study_brief(db: AsyncSession, user_id: int, *, primary: dict, now: datetime,
                              available_minutes: int | None = None) -> dict:
    """Project one current lesson. ``available_minutes`` limits this turn only."""
    now = to_db_utc(now)
    with db.no_autoflush:
        goal = await _scope(db, user_id, primary)
        zone, source = await resolve_analysis_time_zone(db, user_id)
        if source != "coach_preference" and goal and goal.time_zone:
            zone, _ = resolve_coach_time_zone(preference=goal.time_zone)
        today, _, expires = local_day_utc_bounds(now, time_zone=zone)
        en = (await user_locale(db, user_id)).startswith("en")
        priorities = {}
        budget = {"capacity_minutes": DEFAULT_DAILY_MINUTES, "actual_minutes": 0,
                  "fixed_minutes": 0, "free_minutes": DEFAULT_DAILY_MINUTES,
                  "task_remaining_minutes": None, "week_free_minutes": None}
        if goal:
            availability = {"time_zone": zone, "weekday_minutes": goal.weekday_minutes,
                            "default_minutes": goal.default_minutes if goal.default_minutes is not None
                            else DEFAULT_DAILY_MINUTES}
            budget = await rolling_capacity(db, user_id, goal.id, task_id=primary.get("task_id"),
                                            availability=availability, today=today, now=now)
            other = await db.scalar(select(Goal.id).where(Goal.user_id == user_id,
                                    Goal.status == "active", Goal.id != goal.id).limit(1))
            if other is None:
                priorities = await rolling_period_priorities(db, user_id, today)
        reserve = await _review_reserve(db, user_id, goal, primary, now)

    free = max(0, budget["free_minutes"] - reserve)
    limit = None if available_minutes is None else max(0, min(MAX_DAILY_MINUTES, available_minutes))
    window = min(free, limit) if limit is not None else free
    kind = primary.get("kind")
    default = 3 if kind in {"take_retest", "review_due", "clarify_goal"} else MIN_BLOCK_MINUTES
    if primary.get("card_id"):
        default = 1
    estimate = primary.get("estimated_minutes")
    unit = default if estimate is None else max(0, estimate)
    minutes = min(window, unit)
    if kind in {"continue_task", "prepare_task", "complete_remediation"} and budget["task_remaining_minutes"]:
        minutes = min(minutes, budget["task_remaining_minutes"])
    if kind == "take_retest" and minutes < unit:
        minutes = 0  # Do not promise a partial independent test as a shorter test.
    budget.update(review_minutes=reserve, available_minutes=limit, window_minutes=window)
    focus = _lesson(primary, minutes, en)
    month = week = ""
    if goal:
        target = redact_sensitive_text(goal.title, max_chars=56)
        month = priorities.get("month") or target
        topic = priorities.get("week") or month
        week_minutes = max(0, budget["week_free_minutes"] - reserve)
        if week_minutes:
            week = (f"{topic} · split about {week_minutes} min into short blocks this week" if en else
                    f"{topic} · 本周扣除固定安排和复习后约余 {week_minutes} 分钟，分小段推进")
        else:
            week = (f"{topic} · keep this week's commitments; no extra work." if en else
                    f"{topic} · 本周保留已有安排，暂不加量。")
    day = focus
    if budget["fixed_minutes"] or reserve:
        day = (f"Other fixed work: {budget['fixed_minutes']} min; review: {reserve} min. " if en else
               f"今日另留固定安排 {budget['fixed_minutes']} 分钟、复习 {reserve} 分钟。") + focus
    result = {"study_date": today.isoformat(), "expires_at": to_utc_iso(expires),
              "estimated_minutes": minutes, "focus": focus, "month": month, "week": week,
              "day": day, "budget": budget, "deferred": minutes == 0}
    result["version"] = "rolling-" + _sha256([user_id, goal.id if goal else None, primary.get("action_id"),
        kind, primary.get("task_id"), result])[:20]
    return result
