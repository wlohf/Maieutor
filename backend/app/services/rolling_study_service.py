"""Read-only working suggestions for an already resolved learning action.

Never call the focus resolver or a generator from here. Re-opening a lesson
projects the current local window, not a backlog of missed planning jobs.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
import re
from typing import Any, Sequence
import unicodedata
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.i18n import user_locale
from app.models.adaptive_schedule import LearningAvailability, LearningDayOverride, ManualStudyTimeEntry
from app.models.goal import Goal, Task
from app.models.pomodoro import Pomodoro
from app.services.adaptive_schedule_service import MIN_BLOCK_MINUTES, _sha256, rolling_capacity
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.services.coach_time_service import local_day_utc_bounds, resolve_coach_time_zone
from app.services.hierarchical_plan_service import rolling_period_priorities
from app.services.learning_availability_service import (
    DEFAULT_DAILY_MINUTES,
    MAX_DAILY_MINUTES,
    capacity_for_date,
)
from app.services.learning_candidates import due_candidate, goal_material_ids
from app.services.learning_time_aggregation_service import _split_minutes, reliable_pomodoro
from app.utils.error_safety import redact_sensitive_text
from app.utils.utc import to_db_utc, to_utc_iso


from app.services.learning_intent import parse_available_minutes


def explicit_available_minutes(message: str | None) -> int | None:
    """Parse only a current-turn availability statement, never prior chat or a title."""
    return parse_available_minutes(message)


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
    if primary.get("kind") in {
        "review_due", "take_retest", "review_failed_retest",
        "direct_answer", "answer_question", "answer_directly",
        "explicit_topic", "pause", "micro_action",
    }:
        return 0
    counts = primary.get("counts")
    if counts is None:
        if goal is not None:
            materials = await goal_material_ids(db, uid, goal)
        else:
            materials = [primary["material_id"]] if primary.get("material_id") else None
        _, counts = await due_candidate(db, uid, now, materials)
    # Reserve a short review window, not the entire overdue queue. These are
    # time estimates only, never FSRS writes or evidence of a completed review.
    return min(15, (counts.get("due_reviews", 0) + counts.get("due_retests", 0)) * 3 + counts.get("due_anki", 0))


def _lesson(primary, minutes, en):
    kind = primary.get("kind")
    step = (primary.get("handoff_summary") or {}).get("next_step") if kind == "resume_handoff" else None
    title = redact_sensitive_text(step or primary.get("title"), max_chars=56,
                                  fallback="this topic" if en else "当前内容")
    if kind == "pause" or not minutes:
        return ("Keep the stopping point and leave this step for the next available window." if en else
                "这次时间不够，保留断点，等下个空档再继续。")
    if kind == "micro_action":
        return (f"Spend {minutes} min on one short check: {title}; you can stop right after." if en else
                f"先用 {minutes} 分钟做一个极简短练：{title}，做完就可以停，正式复测原样保留。")
    if kind == "explicit_topic":
        return (f"Spend up to {minutes} min on {title}; existing commitments stay unchanged." if en else
                f"本轮用不超过 {minutes} 分钟围绕「{title}」展开，原有学习进度和复测保留。")
    if kind == "take_retest":
        return (f"Allow {minutes} min for one independent attempt, without hints." if en else
                f"留 {minutes} 分钟独立试一道复测题，先不给提示，做完即可停。")
    if kind == "review_due":
        return (f"Allow {minutes} min for one item: {title}; stop there." if en else
                f"用 {minutes} 分钟做这一项：{title}，做完就可以停。")
    if kind == "clarify_goal":
        return (f"Start with one question or a passage in {minutes} min." if en else
                f"用 {minutes} 分钟从一个问题或一小段资料开始。")
    if kind in {"direct_answer", "answer_question", "answer_directly"}:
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
                              available_minutes: int | None = None,
                              preloaded_zone: str | None = None) -> dict:
    """Project one current lesson. ``available_minutes`` limits this turn only."""
    now = to_db_utc(now)
    with db.no_autoflush:
        goal = await _scope(db, user_id, primary)
        if preloaded_zone is not None:
            zone, source = preloaded_zone, "preloaded"
        else:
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
            else:
                priorities = await rolling_period_priorities(
                    db, user_id, today, goal_id=goal.id, goal_title=goal.title,
                )
        reserve = await _review_reserve(db, user_id, goal, primary, now)

    free = max(0, budget["free_minutes"] - reserve)
    limit = None if available_minutes is None else max(0, min(MAX_DAILY_MINUTES, available_minutes))
    window = min(free, limit) if limit is not None else free
    kind = primary.get("kind")
    default = (
        0 if kind == "pause"
        else 1 if kind == "micro_action"
        else 3 if kind in {"take_retest", "review_due", "clarify_goal"}
        else MIN_BLOCK_MINUTES
    )
    if primary.get("card_id"):
        default = 1
    estimate = primary.get("estimated_minutes")
    unit = default if estimate is None else max(0, estimate)
    minutes = 0 if kind == "pause" else min(window, unit)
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


_NAMED_WINDOWS: dict[str, tuple[int, int]] = {
    "morning": (6 * 60, 12 * 60),
    "上午": (6 * 60, 12 * 60),
    "afternoon": (12 * 60, 18 * 60),
    "下午": (12 * 60, 18 * 60),
    "daytime": (9 * 60, 18 * 60),
    "白天": (9 * 60, 18 * 60),
    "evening": (18 * 60, 23 * 60),
    "晚间": (18 * 60, 23 * 60),
    "晚上": (18 * 60, 23 * 60),
}
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_CLOCK_RANGE_RE = re.compile(r"^(\d{1,2}:\d{2})\s*[-~–—]\s*(\d{1,2}:\d{2})$")


def _parse_clock_minute(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        minute = int(value)
        return minute if 0 <= minute <= MAX_DAILY_MINUTES else None
    text = str(value or "").strip()
    m = _CLOCK_RE.match(text)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh == 24 and mm == 0:
        return MAX_DAILY_MINUTES
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


def parse_time_window(window: Any) -> tuple[int, int] | None:
    """Parse a daytime/evening/HH:MM-HH:MM/(start, end)/dict window into (start_min, end_min)."""
    if window is None:
        return None
    if isinstance(window, str):
        raw = window.strip()
        named = _NAMED_WINDOWS.get(raw.casefold()) or _NAMED_WINDOWS.get(raw)
        if named:
            return named
        m = _CLOCK_RANGE_RE.match(raw)
        if m:
            start = _parse_clock_minute(m.group(1))
            end = _parse_clock_minute(m.group(2))
            if start is not None and end is not None and start < end:
                return (start, end)
        return None
    if isinstance(window, (tuple, list)) and len(window) == 2:
        start = _parse_clock_minute(window[0])
        end = _parse_clock_minute(window[1])
        if start is not None and end is not None and start < end:
            return (start, end)
        return None
    if isinstance(window, dict):
        if "slot" in window or "name" in window:
            parsed = parse_time_window(window.get("slot") or window.get("name"))
            if parsed:
                return parsed
        start = _parse_clock_minute(
            window.get("start_minute") if "start_minute" in window else window.get("start")
        )
        end = _parse_clock_minute(
            window.get("end_minute") if "end_minute" in window else window.get("end")
        )
        if start is not None and end is not None and start < end:
            return (start, end)
    return None


def merge_time_windows(windows: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping [start, end) minute intervals so shared hours are counted once."""
    cleaned = sorted(
        (max(0, int(s)), min(MAX_DAILY_MINUTES, int(e)))
        for s, e in windows
        if int(s) < int(e)
    )
    if not cleaned:
        return []
    merged: list[tuple[int, int]] = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def compute_shared_window_partition(
    windows_by_goal: dict[int, Sequence[tuple[int, int]]],
) -> dict[str, Any]:
    """Sweep-line partition of goal windows into union capacity, exclusive minutes, and overlap."""
    normalized: dict[int, list[tuple[int, int]]] = {
        int(gid): merge_time_windows(wins) for gid, wins in windows_by_goal.items()
    }
    points: set[int] = set()
    for wins in normalized.values():
        for s, e in wins:
            points.add(s)
            points.add(e)
    sorted_pts = sorted(points)

    exclusive: dict[int, int] = {gid: 0 for gid in normalized}
    per_goal_total: dict[int, int] = {
        gid: sum(e - s for s, e in wins) for gid, wins in normalized.items()
    }
    shared_segments: list[tuple[int, list[int]]] = []
    union_minutes = 0
    overlap_minutes = 0

    for left, right in zip(sorted_pts, sorted_pts[1:]):
        span = right - left
        if span <= 0:
            continue
        owners = [
            gid
            for gid, wins in normalized.items()
            if any(s <= left and right <= e for s, e in wins)
        ]
        if not owners:
            continue
        union_minutes += span
        if len(owners) == 1:
            exclusive[owners[0]] += span
        else:
            overlap_minutes += span
            shared_segments.append((span, owners))

    return {
        "union_minutes": union_minutes,
        "overlap_minutes": overlap_minutes,
        "exclusive_by_goal": exclusive,
        "window_minutes_by_goal": per_goal_total,
        "shared_segments": shared_segments,
    }


def _extract_goal_spec(item: Any) -> tuple[int, str, list[tuple[int, int]], str | None]:
    if isinstance(item, dict):
        gid = int(item.get("id") or item.get("goal_id"))
        title = str(item.get("title") or "")
        raw_windows = item.get("windows") or item.get("time_windows") or item.get("slots") or ()
        next_step = item.get("next_step")
    else:
        gid = int(getattr(item, "id"))
        title = str(getattr(item, "title", "") or "")
        raw_windows = (
            getattr(item, "windows", None)
            or getattr(item, "time_windows", None)
            or getattr(item, "slots", None)
            or ()
        )
        next_step = getattr(item, "next_step", None)
    if isinstance(raw_windows, (str, dict)):
        raw_windows = [raw_windows]
    parsed = [w for w in (parse_time_window(x) for x in raw_windows) if w is not None]
    return gid, title, parsed, (str(next_step).strip() if next_step else None)


async def allocate_shared_goal_windows(
    db: AsyncSession,
    user_id: int,
    goals: Sequence[Any],
    *,
    today: date,
    now: datetime,
    goal_windows: dict[int, Sequence[Any]] | None = None,
    total_budget_minutes: int | None = None,
    time_zone: str | None = None,
) -> dict[str, Any]:
    """Compute shared available capacity ONCE across overlapping windows + locked tasks (G3 · D14).

    Guarantees:
    - Overlapping daytime/evening hours are NEVER double-counted across goals.
    - Actual recorded study time today and locked/fixed tasks are deducted ONCE from
      the shared capacity window before per-goal allocation.
    - Total allocated minutes across all goals never exceeds ``shared_free_minutes``.
    - When no total budget is known, returns each goal's own ``next_step`` without
      fabricating a global remaining time.
    - Only unambiguous goal-attributed period priorities participate per goal.
    """
    moment = to_db_utc(now)
    if time_zone is not None:
        zone = time_zone
    else:
        zone, _ = await resolve_analysis_time_zone(db, user_id)
    tz = ZoneInfo(zone)

    specs: list[tuple[int, str, list[tuple[int, int]], str | None]] = []
    seen_ids: set[int] = set()
    for item in goals or ():
        gid, title, embedded_wins, explicit_next = _extract_goal_spec(item)
        if gid in seen_ids:
            continue
        seen_ids.add(gid)
        extra_raw = (goal_windows or {}).get(gid) or ()
        if isinstance(extra_raw, (str, dict)):
            extra_raw = [extra_raw]
        extra_wins = [w for w in (parse_time_window(x) for x in extra_raw) if w is not None]
        specs.append((gid, title, merge_time_windows([*embedded_wins, *extra_wins]), explicit_next))

    if not specs:
        return {
            "study_date": today.isoformat(),
            "time_zone": zone,
            "total_budget_known": False,
            "total_capacity_minutes": None,
            "overlap_minutes": 0,
            "actual_minutes": 0.0,
            "fixed_minutes": 0,
            "shared_free_minutes": None,
            "total_allocated_minutes": None,
            "allocations": [],
            "by_goal": {},
        }

    requested_ids = [gid for gid, _, _, _ in specs]
    owned_rows = {
        int(row.id): row
        for row in (await db.scalars(select(Goal).where(
            Goal.user_id == user_id,
            Goal.id.in_(requested_ids),
            Goal.status == "active",
        ))).all()
    }
    ordered_specs = [
        (gid, owned_rows[gid].title or title, wins, explicit_next)
        for gid, title, wins, explicit_next in specs
        if gid in owned_rows
    ]
    if not ordered_specs:
        return {
            "study_date": today.isoformat(),
            "time_zone": zone,
            "total_budget_known": False,
            "total_capacity_minutes": None,
            "overlap_minutes": 0,
            "actual_minutes": 0.0,
            "fixed_minutes": 0,
            "shared_free_minutes": None,
            "total_allocated_minutes": None,
            "allocations": [],
            "by_goal": {},
        }

    goal_ids = [gid for gid, _, _, _ in ordered_specs]
    all_goal_pairs = [(gid, title) for gid, title, _, _ in ordered_specs]

    # 1. Read availability configs & single-day overrides per goal.
    avail_rows = {
        int(row.goal_id): row
        for row in (await db.scalars(select(LearningAvailability).where(
            LearningAvailability.user_id == user_id,
            LearningAvailability.goal_id.in_(goal_ids),
        ))).all()
    }
    override_rows = dict((await db.execute(select(
        LearningDayOverride.goal_id, LearningDayOverride.available_minutes,
    ).where(
        LearningDayOverride.user_id == user_id,
        LearningDayOverride.goal_id.in_(goal_ids),
        LearningDayOverride.local_date == today,
    ))).all())

    # 2. Read actual recorded study time today ONCE across all owned goals.
    day_start_utc = to_db_utc(datetime.combine(today, time.min, tzinfo=tz))
    actual_by_goal: dict[int, float] = defaultdict(float)
    total_actual = 0.0

    pom_rows = (await db.execute(select(
        Pomodoro.id, Task.goal_id, Pomodoro.ended_at, Pomodoro.started_at,
        Pomodoro.actual_duration, Pomodoro.record_origin, Pomodoro.time_basis,
    ).outerjoin(Task, Task.id == Pomodoro.task_id).where(
        Pomodoro.user_id == user_id,
        Pomodoro.ended_at <= moment,
        Pomodoro.ended_at >= day_start_utc,
        Pomodoro.record_origin == "recorded",
        Pomodoro.time_basis == "utc",
    ))).all()
    for row in pom_rows:
        if not reliable_pomodoro(row):
            continue
        mins = float(_split_minutes(
            started_at=row.started_at,
            ended_at=row.ended_at,
            minutes=row.actual_duration,
            zone=tz,
        ).get(today, 0))
        if mins <= 0:
            continue
        total_actual += mins
        if row.goal_id is not None and int(row.goal_id) in owned_rows:
            actual_by_goal[int(row.goal_id)] += mins

    manual_rows = (await db.execute(select(
        ManualStudyTimeEntry.goal_id, ManualStudyTimeEntry.local_date,
        ManualStudyTimeEntry.started_at, ManualStudyTimeEntry.ended_at,
        ManualStudyTimeEntry.minutes,
    ).where(
        ManualStudyTimeEntry.user_id == user_id,
        ManualStudyTimeEntry.voided_at.is_(None),
        ManualStudyTimeEntry.local_date <= today,
        ManualStudyTimeEntry.local_date >= today - timedelta(days=1),
        or_(ManualStudyTimeEntry.ended_at.is_(None), ManualStudyTimeEntry.ended_at <= moment),
    ))).all()
    for row in manual_rows:
        if row.ended_at:
            mins = float(_split_minutes(
                started_at=row.started_at,
                ended_at=row.ended_at,
                minutes=row.minutes,
                zone=tz,
            ).get(today, 0))
        elif row.local_date == today:
            mins = float(row.minutes)
        else:
            mins = 0.0
        if mins <= 0:
            continue
        total_actual += mins
        if row.goal_id is not None and int(row.goal_id) in owned_rows:
            actual_by_goal[int(row.goal_id)] += mins

    # 3. Read pending/in_progress tasks & locked tasks today ONCE across goals.
    all_open_tasks = list((await db.scalars(select(Task).where(
        Task.goal_id.in_(goal_ids),
        Task.status.in_(("pending", "in_progress")),
    ).order_by((Task.status != "in_progress"), Task.planned_date.is_(None), Task.planned_date, Task.id))).all())

    fixed_by_goal: dict[int, int] = defaultdict(int)
    next_task_by_goal: dict[int, str] = {}
    for task in all_open_tasks:
        gid = int(task.goal_id)
        next_task_by_goal.setdefault(gid, task.title)
        is_locked_today = (
            task.planned_date == today
            and (bool(task.date_locked) or task.planner_origin is None or task.planner_origin != "roadmap")
        )
        if is_locked_today:
            est = int(task.estimated_minutes) if task.estimated_minutes and task.estimated_minutes > 0 else MIN_BLOCK_MINUTES
            fixed_by_goal[gid] += est
    total_fixed = sum(fixed_by_goal.values())

    # 4. Read unambiguous goal-attributed month/week priorities per goal.
    priorities_by_goal: dict[int, dict[str, str]] = {}
    for gid, title, _, _ in ordered_specs:
        priorities_by_goal[gid] = await rolling_period_priorities(
            db, user_id, today, goal_id=gid, goal_title=title, all_goals=all_goal_pairs,
        )

    # 5. Compute shared window union & capacities without double-counting overlapping hours.
    windows_by_goal = {gid: wins for gid, _, wins, _ in ordered_specs}
    has_explicit_windows = any(bool(wins) for wins in windows_by_goal.values())
    partition = compute_shared_window_partition(windows_by_goal)

    avail_cap_by_goal: dict[int, int | None] = {}
    for gid in goal_ids:
        row = avail_rows.get(gid)
        if row is not None:
            avail_dict = {
                "time_zone": row.time_zone or zone,
                "default_minutes": int(row.default_minutes),
                "weekday_minutes": row.weekday_minutes or {},
            }
            ov = {today: int(override_rows[gid])} if gid in override_rows else {}
            avail_cap_by_goal[gid] = int(capacity_for_date(avail_dict, today, ov))
        elif gid in override_rows:
            avail_cap_by_goal[gid] = int(override_rows[gid])
        else:
            avail_cap_by_goal[gid] = None

    has_known_avail = any(cap is not None for cap in avail_cap_by_goal.values())
    total_budget_known = has_explicit_windows or has_known_avail or total_budget_minutes is not None

    allocated_by_goal: dict[int, int | None] = {gid: None for gid in goal_ids}
    total_capacity_minutes: int | None = None
    shared_free_minutes: int | None = None
    total_allocated_minutes: int | None = None

    if total_budget_known:
        if has_explicit_windows:
            raw_union = int(partition["union_minutes"])
            # Also include any goal that has availability configured but no explicit window?
            # Never exceed MAX_DAILY_MINUTES or explicit total_budget_minutes.
            total_capacity_minutes = min(MAX_DAILY_MINUTES, raw_union)
            if total_budget_minutes is not None:
                total_capacity_minutes = min(total_capacity_minutes, max(0, int(total_budget_minutes)))
        elif total_budget_minutes is not None:
            total_capacity_minutes = max(0, min(MAX_DAILY_MINUTES, int(total_budget_minutes)))
        else:
            known_caps = [cap for cap in avail_cap_by_goal.values() if cap is not None]
            # Without distinct non-overlapping clock windows, goals share the day's single
            # capacity ceiling rather than summing capacities naively.
            total_capacity_minutes = min(MAX_DAILY_MINUTES, max(known_caps) if known_caps else 0)

        shared_free_minutes = max(0, int(total_capacity_minutes - round(total_actual) - total_fixed))
        remaining_shared = shared_free_minutes

        # Per-goal max remaining free cap (window cap & availability cap if set).
        goal_cap_remaining: dict[int, int] = {}
        for gid in goal_ids:
            caps: list[int] = [shared_free_minutes]
            if has_explicit_windows:
                caps.append(max(0, partition["window_minutes_by_goal"][gid] - round(actual_by_goal[gid]) - fixed_by_goal[gid]))
            if avail_cap_by_goal[gid] is not None:
                caps.append(max(0, int(avail_cap_by_goal[gid]) - round(actual_by_goal[gid]) - fixed_by_goal[gid]))
            goal_cap_remaining[gid] = min(caps) if caps else 0

        allocated: dict[int, int] = {gid: 0 for gid in goal_ids}

        # Pass 1: allocate each goal's exclusive (non-overlapping) window capacity first.
        if has_explicit_windows:
            for gid in goal_ids:
                if remaining_shared <= 0:
                    break
                excl_free = max(
                    0,
                    partition["exclusive_by_goal"][gid] - round(actual_by_goal[gid]) - fixed_by_goal[gid],
                )
                grant = min(excl_free, goal_cap_remaining[gid], remaining_shared)
                if grant > 0:
                    allocated[gid] += grant
                    goal_cap_remaining[gid] -= grant
                    remaining_shared -= grant

            # Pass 2: allocate each overlapping segment ONCE across its participating goals.
            for seg_minutes, owners in partition["shared_segments"]:
                if remaining_shared <= 0:
                    break
                seg_pool = min(seg_minutes, remaining_shared)
                eligible = [gid for gid in owners if goal_cap_remaining[gid] > 0]
                while seg_pool > 0 and eligible:
                    share = max(1, seg_pool // len(eligible))
                    progressed = False
                    next_eligible: list[int] = []
                    for gid in eligible:
                        if seg_pool <= 0:
                            break
                        grant = min(share, goal_cap_remaining[gid], seg_pool, remaining_shared)
                        if grant > 0:
                            allocated[gid] += grant
                            goal_cap_remaining[gid] -= grant
                            seg_pool -= grant
                            remaining_shared -= grant
                            progressed = True
                        if goal_cap_remaining[gid] > 0:
                            next_eligible.append(gid)
                    if not progressed:
                        break
                    eligible = next_eligible
        else:
            # No explicit windows: distribute shared_free_minutes fairly across goals with room.
            eligible = [gid for gid in goal_ids if goal_cap_remaining[gid] > 0]
            while remaining_shared > 0 and eligible:
                share = max(1, remaining_shared // len(eligible))
                progressed = False
                next_eligible = []
                for gid in eligible:
                    if remaining_shared <= 0:
                        break
                    grant = min(share, goal_cap_remaining[gid], remaining_shared)
                    if grant > 0:
                        allocated[gid] += grant
                        goal_cap_remaining[gid] -= grant
                        remaining_shared -= grant
                        progressed = True
                    if goal_cap_remaining[gid] > 0:
                        next_eligible.append(gid)
                if not progressed:
                    break
                eligible = next_eligible

        for gid in goal_ids:
            allocated_by_goal[gid] = allocated[gid]
        total_allocated_minutes = sum(allocated.values())

    allocations: list[dict[str, Any]] = []
    by_goal: dict[int, dict[str, Any]] = {}
    for gid, title, wins, explicit_next in ordered_specs:
        goal_prios = priorities_by_goal[gid]
        next_step = (
            explicit_next
            or goal_prios.get("week")
            or goal_prios.get("month")
            or next_task_by_goal.get(gid)
            or redact_sensitive_text(title, max_chars=56)
        )
        alloc_min = allocated_by_goal[gid]
        entry = {
            "goal_id": gid,
            "goal_title": redact_sensitive_text(title, max_chars=56),
            "windows": list(wins),
            "window_minutes": partition["window_minutes_by_goal"][gid] if has_explicit_windows else None,
            "exclusive_minutes": partition["exclusive_by_goal"][gid] if has_explicit_windows else None,
            "fixed_minutes": fixed_by_goal[gid],
            "actual_minutes": round(actual_by_goal[gid], 2),
            "allocated_minutes": alloc_min,
            "deferred": (alloc_min == 0) if alloc_min is not None else False,
            "next_step": next_step,
            "priorities": goal_prios,
        }
        allocations.append(entry)
        by_goal[gid] = entry

    return {
        "study_date": today.isoformat(),
        "time_zone": zone,
        "total_budget_known": total_budget_known,
        "total_capacity_minutes": total_capacity_minutes,
        "overlap_minutes": int(partition["overlap_minutes"]) if has_explicit_windows else 0,
        "actual_minutes": round(total_actual, 2),
        "fixed_minutes": total_fixed,
        "shared_free_minutes": shared_free_minutes,
        "total_allocated_minutes": total_allocated_minutes,
        "allocations": allocations,
        "by_goal": by_goal,
    }
