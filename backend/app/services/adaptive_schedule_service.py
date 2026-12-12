"""Stage B deterministic adaptive schedule preview and confirmation.

No LLM is called here. Time changes execution dates only; they never mutate a
confirmed route, task completion status, or mastery evidence.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.adaptive_schedule import LearningAvailability, LearningDayOverride, ManualStudyTimeEntry
from app.models.goal import Goal, Task
from app.models.learning_roadmap import LearningRoadmapVersion
from app.models.material import Chapter
from app.models.pomodoro import Pomodoro
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.learning_availability_service import (
    activate_adaptive_planning,
    capacity_for_date,
    ensure_availability,
    get_availability,
    list_overrides,
    owned_goal,
)
from app.services.learning_event_service import record_learning_event
from app.services.learning_time_aggregation_service import (
    _split_minutes,
    aggregate_goal_time,
    goal_task_actual_totals,
    goal_task_recorded_pomodoro_totals,
    reliable_pomodoro,
)
from app.services.review_due_count import count_due_reviews, due_reviews_where
from app.services.roadmap_version_service import current_view
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db


DEFAULT_HORIZON_DAYS = 7
MAX_HORIZON_DAYS = 14
FORECAST_DAYS = 90
MIN_BLOCK_MINUTES = 25
MAX_BLOCK_MINUTES = 90
ROADMAP_DEFAULT_ESTIMATE = 60


class AdaptivePlanConflict(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _task_state(task: Task) -> dict[str, Any]:
    return {
        "id": int(task.id),
        "sync_version": int(task.sync_version),
        "status": task.status,
        "planned_date": task.planned_date.isoformat() if task.planned_date else None,
        "roadmap_version_id": int(task.roadmap_version_id) if task.roadmap_version_id else None,
        "roadmap_node_key": task.roadmap_node_key,
        "estimated_minutes": int(task.estimated_minutes) if task.estimated_minutes else None,
        "estimate_source": task.estimate_source,
        "planner_origin": task.planner_origin,
        "date_locked": bool(task.date_locked),
    }


def _node_order(route: dict[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for stage in route.get("stages", []):
        for node in stage.get("nodes", []):
            if not node.get("required") or node.get("status") == "mastered":
                continue
            nodes.append({
                "key": str(node["key"]),
                "title": str(node["title"]),
                "status": str(node.get("status") or "needs_diagnosis"),
                "stage_key": str(stage.get("key") or ""),
                "stage_title": str(stage.get("title") or ""),
                "assessment_criteria": str(node.get("assessment_criteria") or ""),
            })
    return nodes


def _remaining_for_task(task: Task, actual_minutes: float) -> tuple[int | None, str]:
    estimate = int(task.estimated_minutes or 0)
    if estimate <= 0:
        return None, "missing_estimate"
    if actual_minutes >= estimate and task.status != "completed":
        return None, "estimate_exceeded_needs_reestimate"
    remaining = max(1, int(round(estimate - actual_minutes)))
    return remaining, "estimated_minus_recorded" if actual_minutes > 0 else "estimated"


def _make_day(local_date: date, capacity: int, actual: float) -> dict[str, Any]:
    available_after_actual = max(0, int(round(capacity - actual)))
    return {
        "local_date": local_date.isoformat(),
        "capacity_minutes": int(capacity),
        "actual_minutes": round(float(actual), 2),
        "available_after_actual_minutes": available_after_actual,
        "remaining_capacity_minutes": available_after_actual,
        "planned_minutes": 0,
        "blocks": [],
    }


async def rolling_capacity(db: AsyncSession, user_id: int, goal_id: int, *, task_id: int | None,
                           availability: dict, today: date, now: datetime) -> dict:
    """Remaining ISO week, without requiring or previewing a confirmed roadmap.

    Read only today's study time and the history of tasks that can consume
    this week's capacity. A fixed primary is the work, not a second reservation.
    """
    end = today + timedelta(days=6 - today.weekday())
    overrides = dict((await db.execute(select(
        LearningDayOverride.local_date, LearningDayOverride.available_minutes,
    ).where(LearningDayOverride.user_id == user_id, LearningDayOverride.goal_id == goal_id,
            LearningDayOverride.local_date.between(today, end)))).all())
    tasks = (await db.execute(select(Task.id, Task.status, Task.planned_date, Task.estimated_minutes)
        .join(Goal, Goal.id == Task.goal_id).where(
            Goal.user_id == user_id, Goal.id == goal_id, Task.status.in_(("pending", "in_progress")),
            or_(Task.id == task_id, Task.planned_date.between(today, end) & or_(
                Task.date_locked.is_(True), Task.planner_origin.is_(None), Task.planner_origin != "roadmap")),
        ))).all()
    task_ids = [task.id for task in tasks]
    spent = defaultdict(float)
    zone = ZoneInfo(availability["time_zone"])
    start = to_db_utc(datetime.combine(today, time.min, tzinfo=zone))
    actual = 0.0
    poms = await db.execute(select(Pomodoro.task_id, Pomodoro.ended_at, Pomodoro.started_at,
        Pomodoro.actual_duration, Pomodoro.record_origin, Pomodoro.time_basis)
        .join(Task, Task.id == Pomodoro.task_id).where(
        Pomodoro.user_id == user_id, Task.goal_id == goal_id, Pomodoro.ended_at <= now,
        Pomodoro.record_origin == "recorded", Pomodoro.time_basis == "utc",
        or_(Pomodoro.ended_at >= start, Pomodoro.task_id.in_(task_ids)),
    ))
    for row in poms:
        if not reliable_pomodoro(row):
            continue
        spent[row.task_id] += row.actual_duration
        if row.ended_at >= start:
            actual += _split_minutes(started_at=row.started_at, ended_at=row.ended_at,
                                     minutes=row.actual_duration, zone=zone).get(today, 0)
    manual = await db.execute(select(ManualStudyTimeEntry.task_id, ManualStudyTimeEntry.local_date,
        ManualStudyTimeEntry.started_at, ManualStudyTimeEntry.ended_at, ManualStudyTimeEntry.minutes).where(
        ManualStudyTimeEntry.user_id == user_id, ManualStudyTimeEntry.goal_id == goal_id,
        ManualStudyTimeEntry.voided_at.is_(None), ManualStudyTimeEntry.local_date <= today,
        or_(ManualStudyTimeEntry.ended_at.is_(None), ManualStudyTimeEntry.ended_at <= now),
        or_(ManualStudyTimeEntry.local_date >= today - timedelta(days=1),
            ManualStudyTimeEntry.task_id.in_(task_ids)),
    ))
    for row in manual:
        spent[row.task_id] += row.minutes
        if row.ended_at:
            actual += _split_minutes(started_at=row.started_at, ended_at=row.ended_at,
                                     minutes=row.minutes, zone=zone).get(today, 0)
        elif row.local_date == today:
            actual += row.minutes

    fixed = defaultdict(int)
    primary_remaining = None
    for task in tasks:
        remaining, _ = _remaining_for_task(task, spent[task.id])
        if task.id == task_id:
            primary_remaining = remaining
        else:
            # Reserve one working block for unknown or exhausted estimates.
            fixed[task.planned_date] += remaining or MIN_BLOCK_MINUTES
    free = {}
    for offset in range((end - today).days + 1):
        day = today + timedelta(days=offset)
        capacity = capacity_for_date(availability, day, overrides)
        slot = _make_day(day, capacity, actual if day == today else 0)
        free[day] = max(0, slot["available_after_actual_minutes"] - fixed[day])
    return {"capacity_minutes": capacity_for_date(availability, today, overrides),
            "actual_minutes": round(actual, 2), "fixed_minutes": fixed[today],
            "free_minutes": free[today], "week_free_minutes": sum(free.values()),
            "task_remaining_minutes": primary_remaining}


def _add_fixed_block(
    day: dict[str, Any],
    *,
    task: Task,
    remaining: int | None,
    estimate_status: str,
) -> None:
    block_minutes = remaining if remaining is not None else None
    if block_minutes is not None:
        # A fixed task can exceed the day's capacity; preserve it and make the
        # overload explicit instead of silently moving the user's date.
        day["planned_minutes"] += block_minutes
        day["remaining_capacity_minutes"] = max(
            0,
            int(day["remaining_capacity_minutes"]) - block_minutes,
        )
    day["blocks"].append({
        "kind": "fixed_task",
        "task_id": int(task.id),
        "roadmap_node_key": task.roadmap_node_key,
        "title": task.title,
        "block_minutes": block_minutes,
        "estimated_remaining_minutes": remaining,
        "estimate_status": estimate_status,
        "planner_origin": task.planner_origin,
        "date_locked": bool(task.date_locked),
        "movable": False,
    })


def _allocate_candidate(
    candidate: dict[str, Any],
    *,
    days: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    remaining = int(candidate["remaining_minutes"])
    blocks: list[dict[str, Any]] = []
    for day in days:
        if remaining <= 0:
            break
        if any(block.get("kind") == "due_review" for block in day.get("blocks", [])):
            # Review duration is currently unknown. Do not consume the same day's
            # budget with new roadmap work and pretend there is known space left.
            continue
        available = int(day["remaining_capacity_minutes"])
        if available <= 0:
            continue
        if remaining > MIN_BLOCK_MINUTES and available < MIN_BLOCK_MINUTES:
            continue
        block = min(MAX_BLOCK_MINUTES, remaining, available)
        if block <= 0:
            continue
        day["remaining_capacity_minutes"] = available - block
        day["planned_minutes"] += block
        block_item = {
            "kind": "roadmap_task",
            "task_id": candidate.get("task_id"),
            "virtual_key": candidate.get("virtual_key"),
            "roadmap_node_key": candidate["roadmap_node_key"],
            "title": candidate["title"],
            "block_minutes": int(block),
            "estimated_remaining_minutes": int(candidate["remaining_minutes"]),
            "estimate_status": candidate["estimate_status"],
            "estimate_source": candidate["estimate_source"],
            "planner_origin": "roadmap",
            "date_locked": False,
            "movable": True,
        }
        day["blocks"].append(block_item)
        blocks.append({"local_date": day["local_date"], **block_item})
        remaining -= block
    return blocks, remaining




def _completed_task_estimates(
    tasks: list[Task],
    recorded_minutes: dict[int, float],
) -> dict[str, dict[str, Any]]:
    """Calibrate only after >=3 completed planner tasks of the same task_type."""
    samples: dict[str, list[float]] = defaultdict(list)
    for task in tasks:
        if task.status != "completed" or task.planner_origin != "roadmap":
            continue
        task_type = str(task.task_type or "learn")
        actual = float(recorded_minutes.get(int(task.id), 0.0))
        if actual > 0:
            samples[task_type].append(actual)

    result: dict[str, dict[str, Any]] = {}
    for task_type, values in samples.items():
        ordered = sorted(values)
        if len(ordered) < 3:
            result[task_type] = {
                "sample_count": len(ordered),
                "median_minutes": None,
                "estimate_minutes": ROADMAP_DEFAULT_ESTIMATE,
                "estimate_source": "roadmap_default_v1",
            }
            continue
        med = float(median(ordered))
        estimate = max(1, min(10080, int(round(med))))
        result[task_type] = {
            "sample_count": len(ordered),
            "median_minutes": round(med, 2),
            "estimate_minutes": estimate,
            "estimate_source": f"completed_task_median_v1:{task_type}:n{len(ordered)}",
        }
    return result


async def _goal_due_reviews(
    db: AsyncSession,
    user_id: int,
    goal: Goal,
    now: datetime,
) -> list[dict[str, Any]]:
    """Return due review facts belonging to this goal without changing FSRS dates."""
    if goal.material_id is None:
        return []

    chapter_ids = select(Chapter.id).where(Chapter.material_id == int(goal.material_id))
    question_ids = select(Question.id).where(
        Question.user_id == int(user_id),
        Question.chapter_id.in_(chapter_ids),
    )
    wrong_ids = select(WrongQuestion.id).where(
        WrongQuestion.user_id == int(user_id),
        WrongQuestion.question_id.in_(question_ids),
    )
    rows = (await db.scalars(
        select(ReviewSchedule)
        .where(
            *due_reviews_where(int(user_id), now),
            or_(
                (ReviewSchedule.item_type == "chapter") & ReviewSchedule.item_id.in_(chapter_ids),
                (ReviewSchedule.item_type == "question") & ReviewSchedule.item_id.in_(wrong_ids),
            ),
        )
        .order_by(ReviewSchedule.scheduled_date, ReviewSchedule.id)
        .limit(50)
    )).all()
    return [
        {
            "review_schedule_id": int(row.id),
            "item_type": row.item_type,
            "item_id": int(row.item_id),
            "scheduled_date": to_utc_iso(row.scheduled_date),
            "title": "到期章节复习" if row.item_type == "chapter" else "到期错题复习",
        }
        for row in rows
    ]


async def _active_route(
    db: AsyncSession,
    user_id: int,
    goal_id: int,
) -> tuple[LearningRoadmapVersion, dict[str, Any]]:
    active = await db.scalar(select(LearningRoadmapVersion).where(
        LearningRoadmapVersion.user_id == int(user_id),
        LearningRoadmapVersion.goal_id == int(goal_id),
        LearningRoadmapVersion.status == "active",
    ))
    if active is None:
        raise AdaptivePlanConflict(
            "CONFIRMED_ROADMAP_REQUIRED",
            "请先完成 Stage A 并确认正式学习路线，再生成自适应日程。",
        )
    route = await current_view(db, user_id, goal_id=goal_id)
    if route is None or not route.get("confirmed"):
        raise AdaptivePlanConflict("CONFIRMED_ROADMAP_REQUIRED", "正式学习路线不可用，请重新确认路线。")
    return active, route


async def build_adaptive_plan(
    db: AsyncSession,
    user_id: int,
    goal_id: int,
    *,
    from_date: date | None = None,
    days: int = DEFAULT_HORIZON_DAYS,
) -> dict[str, Any]:
    if not 1 <= int(days) <= MAX_HORIZON_DAYS:
        raise HTTPException(status_code=422, detail="预览天数必须在 1–14 天之间")
    goal = await owned_goal(db, user_id, goal_id)
    active, route = await _active_route(db, user_id, goal_id)
    availability = await get_availability(db, user_id, goal_id)
    zone = ZoneInfo(availability["time_zone"])
    today = to_utc(utc_now_db()).astimezone(zone).date()
    start = from_date or today
    if start < today:
        raise HTTPException(status_code=422, detail="自适应计划不能从过去日期开始")
    end = start + timedelta(days=int(days) - 1)
    forecast_end = start + timedelta(days=FORECAST_DAYS - 1)

    override_rows = await list_overrides(
        db,
        user_id,
        goal_id,
        start=start,
        end=forecast_end,
    )
    override_map = {row.local_date: int(row.available_minutes) for row in override_rows}

    time_summary = await aggregate_goal_time(
        db,
        user_id,
        goal_id,
        start=start,
        end=end,
        time_zone=availability["time_zone"],
    )
    actual_by_day = {
        date.fromisoformat(item["local_date"]): float(item["actual_minutes"])
        for item in time_summary["daily"]
    }
    task_actual = await goal_task_actual_totals(db, user_id, goal_id)
    recorded_task_actual = await goal_task_recorded_pomodoro_totals(db, user_id, goal_id)

    day_rows: list[dict[str, Any]] = []
    for offset in range(int(days)):
        local_day = start + timedelta(days=offset)
        day_rows.append(_make_day(
            local_day,
            capacity_for_date(availability, local_day, override_map),
            actual_by_day.get(local_day, 0.0),
        ))
    day_map = {date.fromisoformat(item["local_date"]): item for item in day_rows}

    now = utc_now_db()
    due_reviews = await count_due_reviews(db, int(user_id), now=now)
    goal_due_reviews = await _goal_due_reviews(db, int(user_id), goal, now)
    if goal_due_reviews and day_rows:
        review_day = next((day for day in day_rows if int(day["capacity_minutes"]) > 0), day_rows[0])
        review_day["blocks"] = [
            {
                "kind": "due_review",
                "task_id": None,
                "roadmap_node_key": None,
                "title": item["title"],
                "block_minutes": None,
                "estimated_remaining_minutes": None,
                "estimate_status": "review_time_unknown",
                "estimate_source": None,
                "planner_origin": None,
                "date_locked": True,
                "movable": False,
                "review_schedule_id": item["review_schedule_id"],
                "scheduled_date": item["scheduled_date"],
            }
            for item in goal_due_reviews
        ] + list(review_day["blocks"])

    all_tasks = list((await db.scalars(select(Task).where(
        Task.goal_id == int(goal_id),
    ).order_by(Task.created_at, Task.id))).all())
    tasks = [task for task in all_tasks if task.status != "completed"]
    estimate_models = _completed_task_estimates(all_tasks, recorded_task_actual)
    route_nodes = _node_order(route)
    node_index = {node["key"]: index for index, node in enumerate(route_nodes)}
    task_by_node: dict[str, Task] = {}
    for task in tasks:
        if task.roadmap_node_key and task.roadmap_node_key not in task_by_node:
            task_by_node[task.roadmap_node_key] = task

    fixed_unknown: list[dict[str, Any]] = []
    external_unscheduled: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []

    # Existing non-roadmap or explicitly locked tasks are never moved.
    for task in tasks:
        actual = float(task_actual.get(int(task.id), 0.0))
        remaining, estimate_status = _remaining_for_task(task, actual)
        immutable = task.planner_origin != "roadmap" or bool(task.date_locked)
        if immutable:
            if task.planned_date and task.planned_date in day_map:
                _add_fixed_block(
                    day_map[task.planned_date],
                    task=task,
                    remaining=remaining,
                    estimate_status=estimate_status,
                )
            else:
                external_unscheduled.append({
                    "task_id": int(task.id),
                    "title": task.title,
                    "planned_date": task.planned_date.isoformat() if task.planned_date else None,
                    "estimated_remaining_minutes": remaining,
                    "estimate_status": estimate_status,
                    "planner_origin": task.planner_origin,
                    "date_locked": bool(task.date_locked),
                    "reason": "manual_or_legacy_task_not_moved",
                })

    route_blocked_by: dict[str, Any] | None = None
    for node in route_nodes:
        existing = task_by_node.get(node["key"])
        if existing is not None and existing.status != "completed":
            actual = float(task_actual.get(int(existing.id), 0.0))
            remaining, estimate_status = _remaining_for_task(existing, actual)
            if existing.planner_origin != "roadmap" or bool(existing.date_locked):
                route_blocked_by = {
                    "task_id": int(existing.id),
                    "roadmap_node_key": node["key"],
                    "title": existing.title,
                    "reason": "route_task_is_user_owned_or_date_locked",
                }
                break
            if remaining is None:
                fixed_unknown.append({
                    "task_id": int(existing.id),
                    "roadmap_node_key": node["key"],
                    "title": existing.title,
                    "actual_minutes": round(actual, 2),
                    "estimated_minutes": existing.estimated_minutes,
                    "reason": estimate_status,
                })
                route_blocked_by = {
                    "task_id": int(existing.id),
                    "roadmap_node_key": node["key"],
                    "title": existing.title,
                    "reason": estimate_status,
                }
                break
            candidates.append({
                "task_id": int(existing.id),
                "virtual_key": None,
                "roadmap_node_key": node["key"],
                "title": existing.title,
                "remaining_minutes": remaining,
                "estimate_status": estimate_status,
                "estimate_source": existing.estimate_source or "task_estimate",
                "current_planned_date": existing.planned_date,
                "node_order": node_index[node["key"]],
            })
        elif existing is None:
            task_type = "practice" if node["status"] == "needs_validation" else "learn"
            model = estimate_models.get(task_type) or {
                "sample_count": 0,
                "median_minutes": None,
                "estimate_minutes": ROADMAP_DEFAULT_ESTIMATE,
                "estimate_source": "roadmap_default_v1",
            }
            candidates.append({
                "task_id": None,
                "virtual_key": f"route:{active.id}:{node['key']}",
                "roadmap_node_key": node["key"],
                "title": node["title"],
                "remaining_minutes": int(model["estimate_minutes"]),
                "estimate_status": (
                    "sample_median" if int(model["sample_count"]) >= 3 else "initial_estimate"
                ),
                "estimate_source": model["estimate_source"],
                "task_type": task_type,
                "current_planned_date": None,
                "node_order": node_index[node["key"]],
                "assessment_criteria": node["assessment_criteria"],
                "route_status": node["status"],
            })

    candidates.sort(key=lambda item: (item["node_order"], item["task_id"] or 0))
    create_changes: list[dict[str, Any]] = []
    move_changes: list[dict[str, Any]] = []
    unscheduled_known: list[dict[str, Any]] = []
    total_known_remaining = 0

    for candidate in candidates:
        total_known_remaining += int(candidate["remaining_minutes"])
        blocks, leftover = _allocate_candidate(candidate, days=day_rows)
        first_date = date.fromisoformat(blocks[0]["local_date"]) if blocks else None
        if candidate["task_id"] is None and first_date is not None:
            create_changes.append({
                "virtual_key": candidate["virtual_key"],
                "roadmap_node_key": candidate["roadmap_node_key"],
                "title": candidate["title"],
                "estimated_minutes": int(candidate["remaining_minutes"]),
                "estimate_source": candidate["estimate_source"],
                "task_type": candidate.get("task_type", "learn"),
                "planned_date": first_date.isoformat(),
                "assessment_criteria": candidate.get("assessment_criteria", ""),
                "route_status": candidate.get("route_status"),
            })
        elif candidate["task_id"] is not None and first_date is not None:
            current = candidate["current_planned_date"]
            if current != first_date:
                move_changes.append({
                    "task_id": int(candidate["task_id"]),
                    "from_date": current.isoformat() if current else None,
                    "to_date": first_date.isoformat(),
                })
        if leftover > 0:
            unscheduled_known.append({
                "task_id": candidate["task_id"],
                "virtual_key": candidate["virtual_key"],
                "roadmap_node_key": candidate["roadmap_node_key"],
                "title": candidate["title"],
                "remaining_after_horizon_minutes": int(leftover),
            })

    # Deterministic forecast can extend past the visible window. It is only
    # shown when every route task has a traceable estimate.
    eta_date: date | None = None
    eta_reason: str | None = None
    if fixed_unknown:
        eta_reason = "存在已超出/缺少工时估计的路线任务，暂无法给出精确预计完成日期。"
    else:
        need = total_known_remaining
        for offset in range(FORECAST_DAYS):
            local_day = start + timedelta(days=offset)
            capacity = capacity_for_date(availability, local_day, override_map)
            if local_day == today:
                capacity = max(0, int(round(capacity - actual_by_day.get(local_day, 0.0))))
            # Preserve immutable known work on its fixed day.
            for task in tasks:
                if task.status == "completed" or task.planned_date != local_day:
                    continue
                if task.planner_origin == "roadmap" and not task.date_locked:
                    continue
                remaining, _status = _remaining_for_task(
                    task,
                    float(task_actual.get(int(task.id), 0.0)),
                )
                if remaining is not None:
                    capacity = max(0, capacity - remaining)
            need -= max(0, capacity)
            if need <= 0:
                eta_date = local_day
                break
        if eta_date is None:
            eta_reason = "未来 90 天的已知可用时间不足以覆盖当前可估算工作量。"

    if goal_due_reviews:
        eta_date = None
        eta_reason = "当前目标存在到期复习，但复习耗时尚无可靠估计；为避免伪精确，暂不提供完成日期。"
    deadline_risk = bool(goal.deadline and (eta_date is None or eta_date > goal.deadline))

    next_action = None
    for day in day_rows:
        action_block = next(
            (block for block in day["blocks"] if block["kind"] in {"due_review", "roadmap_task"}),
            None,
        )
        if action_block:
            next_action = {
                "kind": action_block["kind"],
                "local_date": day["local_date"],
                "title": action_block["title"],
                "roadmap_node_key": action_block.get("roadmap_node_key"),
                "block_minutes": action_block.get("block_minutes"),
                "task_id": action_block.get("task_id"),
                "review_schedule_id": action_block.get("review_schedule_id"),
            }
            break

    today_row = day_map.get(today)
    input_snapshot = {
        "goal_id": int(goal_id),
        "goal_sync_version": int(goal.sync_version),
        "roadmap_version_id": int(active.id),
        "roadmap_version_revision": int(active.revision),
        "availability": availability,
        "overrides": [
            {
                "local_date": row.local_date.isoformat(),
                "available_minutes": int(row.available_minutes),
                "revision": int(row.revision),
            }
            for row in override_rows
        ],
        "tasks": [_task_state(task) for task in all_tasks],
        "task_actual_minutes": {str(k): v for k, v in sorted(task_actual.items())},
        "recorded_task_actual_minutes": {str(k): v for k, v in sorted(recorded_task_actual.items())},
        "estimate_models": estimate_models,
        "goal_due_reviews": [
            {
                "review_schedule_id": item["review_schedule_id"],
                "scheduled_date": item["scheduled_date"],
            }
            for item in goal_due_reviews
        ],
        "from": start.isoformat(),
        "days": int(days),
    }
    plan_core = {
        "days": day_rows,
        "create": create_changes,
        "move": move_changes,
        "unknown": fixed_unknown,
        "unscheduled_known": unscheduled_known,
    }
    preview_hash = _sha256({"input": input_snapshot, "plan": plan_core})

    return {
        "goal": {
            "id": int(goal.id),
            "title": goal.title,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
        },
        "roadmap_version": {
            "id": int(active.id),
            "version": int(active.version),
            "direction_key": active.direction_key,
        },
        "availability": availability,
        "from": start.isoformat(),
        "days": int(days),
        "preview_hash": preview_hash,
        "daily": day_rows,
        "time_summary": time_summary,
        "review_due_count": due_reviews,
        "goal_review_due_count": len(goal_due_reviews),
        "goal_due_reviews": goal_due_reviews,
        "review_time_estimated": False,
        "estimate_model": estimate_models,
        "next_action": next_action,
        "eta": {
            "estimated_finish_date": eta_date.isoformat() if eta_date else None,
            "reason": eta_reason,
            "deadline_risk": deadline_risk,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "basis": "remaining_work_and_available_minutes",
        },
        "changes": {
            "create_tasks": create_changes,
            "move_tasks": move_changes,
            "unknown_estimate_tasks": fixed_unknown,
            "unscheduled_after_horizon": unscheduled_known,
            "external_tasks_not_moved": external_unscheduled,
            "route_blocked_by": route_blocked_by,
        },
        "today": {
            "local_date": today.isoformat(),
            "budget_minutes": today_row["capacity_minutes"] if today_row else None,
            "actual_minutes": today_row["actual_minutes"] if today_row else 0,
            "remaining_capacity_minutes": today_row["available_after_actual_minutes"] if today_row else None,
            "unallocated_after_plan_minutes": today_row["remaining_capacity_minutes"] if today_row else None,
        },
        "limitations": [
            "学习时间只改变执行排程，不会自动完成 Task，也不会提升路线掌握状态。",
            "只有 record_origin=recorded、UTC 时间可信且 actual_duration 有效的番茄钟进入可靠实际时长。",
            "到期复习数量会展示，但 Stage B 不改写 FSRS/SM-2 到期日，也不虚构每条复习所需分钟数。",
            "用户/旧计划任务和 date_locked 任务不会被自适应规划器移动。",
            "路线节点初始 60 分钟是 roadmap_default_v1 工程估计；真实完成样本不足时不会宣称为实测速度。",
        ],
    }


async def confirm_adaptive_plan(
    db: AsyncSession,
    user_id: int,
    goal_id: int,
    *,
    from_date: date,
    days: int,
    preview_hash: str,
    auto_shift_unlocked: bool,
) -> dict[str, Any]:
    await lock_user_mutation(db, int(user_id))
    plan = await build_adaptive_plan(
        db,
        user_id,
        goal_id,
        from_date=from_date,
        days=days,
    )
    if plan["preview_hash"] != preview_hash:
        raise AdaptivePlanConflict(
            "ADAPTIVE_PLAN_PREVIEW_CHANGED",
            "时间预算、学习记录或任务已经变化，请刷新计划预览后重新确认。",
        )

    active_id = int(plan["roadmap_version"]["id"])
    active = await db.get(LearningRoadmapVersion, active_id)
    if active is None or active.status != "active" or int(active.user_id) != int(user_id):
        raise AdaptivePlanConflict("CONFIRMED_ROADMAP_REQUIRED", "正式学习路线已经变化，请刷新。")

    availability = await activate_adaptive_planning(
        db,
        user_id,
        goal_id,
        auto_shift_unlocked=auto_shift_unlocked,
    )

    created_tasks: list[dict[str, Any]] = []
    moved_tasks: list[dict[str, Any]] = []
    for item in plan["changes"]["create_tasks"]:
        planning_key = f"roadmap:{active.id}:{item['roadmap_node_key']}"
        existing = await db.scalar(select(Task).where(
            Task.goal_id == int(goal_id),
            Task.planning_idempotency_key == planning_key,
        ))
        if existing is not None:
            continue
        task_type = str(item.get("task_type") or (
            "practice" if item.get("route_status") == "needs_validation" else "learn"
        ))
        task = Task(
            goal_id=int(goal_id),
            title=item["title"],
            description=item.get("assessment_criteria") or None,
            task_type=task_type,
            planned_date=date.fromisoformat(item["planned_date"]),
            roadmap_version_id=int(active.id),
            roadmap_node_key=item["roadmap_node_key"],
            estimated_minutes=int(item["estimated_minutes"]),
            estimate_source=item["estimate_source"],
            planner_origin="roadmap",
            date_locked=False,
            planning_idempotency_key=planning_key,
            status="pending",
        )
        db.add(task)
        await db.flush()
        await db.refresh(task)
        created_tasks.append({
            "id": int(task.id),
            "title": task.title,
            "planned_date": task.planned_date.isoformat(),
            "roadmap_node_key": task.roadmap_node_key,
            "estimated_minutes": int(task.estimated_minutes),
        })
        await record_learning_event(
            db,
            int(user_id),
            "task.created",
            source="adaptive_schedule",
            payload={
                "title": task.title,
                "planned_date": task.planned_date.isoformat(),
                "roadmap_node_key": task.roadmap_node_key,
                "estimated_minutes": int(task.estimated_minutes),
                "planner_origin": "roadmap",
            },
            goal_id=int(goal_id),
            task_id=int(task.id),
            dedupe_key=f"task.created:{task.id}",
        )

    for move in plan["changes"]["move_tasks"]:
        task = await db.scalar(select(Task).where(
            Task.id == int(move["task_id"]),
            Task.goal_id == int(goal_id),
            Task.planner_origin == "roadmap",
            Task.status != "completed",
            Task.date_locked.is_(False),
        ))
        if task is None:
            continue
        old_date = task.planned_date
        new_date = date.fromisoformat(move["to_date"])
        if old_date == new_date:
            continue
        task.planned_date = new_date
        moved_tasks.append({
            "id": int(task.id),
            "from_date": old_date.isoformat() if old_date else None,
            "to_date": new_date.isoformat(),
        })
        await record_learning_event(
            db,
            int(user_id),
            "task.rescheduled",
            source="adaptive_schedule",
            payload={
                "from_date": old_date.isoformat() if old_date else None,
                "to_date": new_date.isoformat(),
                "reason": "explicit_adaptive_plan_confirmation",
            },
            goal_id=int(goal_id),
            task_id=int(task.id),
            dedupe_key=f"task.rescheduled:{task.id}:{new_date.isoformat()}:{preview_hash[:12]}",
        )

    await record_learning_event(
        db,
        int(user_id),
        "adaptive_plan.confirmed",
        source="adaptive_schedule",
        payload={
            "preview_hash": preview_hash,
            "from": from_date.isoformat(),
            "days": int(days),
            "roadmap_version_id": int(active.id),
            "auto_shift_unlocked": bool(auto_shift_unlocked),
            "created_task_ids": [item["id"] for item in created_tasks],
            "moved_task_ids": [item["id"] for item in moved_tasks],
        },
        goal_id=int(goal_id),
        dedupe_key=f"adaptive_plan.confirmed:{goal_id}:{preview_hash}",
    )
    await db.flush()
    return {
        "status": "confirmed",
        "goal_id": int(goal_id),
        "roadmap_version_id": int(active.id),
        "availability_revision": int(availability.revision),
        "planning_mode": availability.planning_mode,
        "auto_shift_unlocked": bool(availability.auto_shift_unlocked),
        "created_tasks": created_tasks,
        "moved_tasks": moved_tasks,
        "preview_hash": preview_hash,
    }


async def auto_shift_existing_tasks(
    db: AsyncSession,
    user_id: int,
    goal_id: int,
) -> dict[str, Any]:
    """Best-effort automatic date shift after new time evidence.

    Permission only covers dates of existing planner-owned tasks. This function
    never creates tasks and never changes title/status/goal/node/route.
    """
    availability = await db.scalar(select(LearningAvailability).where(
        LearningAvailability.user_id == int(user_id),
        LearningAvailability.goal_id == int(goal_id),
    ))
    if availability is None or availability.planning_mode != "adaptive" or not availability.auto_shift_unlocked:
        return {"applied": False, "reason": "auto_shift_not_enabled", "moved_tasks": []}

    now = utc_now_db()
    if availability.last_auto_shift_at and (now - availability.last_auto_shift_at).total_seconds() < 30:
        return {"applied": False, "reason": "debounced", "moved_tasks": []}

    zone = ZoneInfo(availability.time_zone)
    today = to_utc(now).astimezone(zone).date()
    plan = await build_adaptive_plan(
        db,
        user_id,
        goal_id,
        from_date=today,
        days=DEFAULT_HORIZON_DAYS,
    )
    moved: list[dict[str, Any]] = []
    for move in plan["changes"]["move_tasks"]:
        task = await db.scalar(select(Task).where(
            Task.id == int(move["task_id"]),
            Task.goal_id == int(goal_id),
            Task.planner_origin == "roadmap",
            Task.status != "completed",
            Task.date_locked.is_(False),
        ))
        if task is None:
            continue
        new_date = date.fromisoformat(move["to_date"])
        if task.planned_date is not None and task.planned_date < today:
            continue
        old_date = task.planned_date
        if old_date == new_date:
            continue
        task.planned_date = new_date
        moved.append({
            "id": int(task.id),
            "from_date": old_date.isoformat() if old_date else None,
            "to_date": new_date.isoformat(),
        })
        await record_learning_event(
            db,
            int(user_id),
            "task.rescheduled",
            source="adaptive_schedule",
            payload={
                "from_date": old_date.isoformat() if old_date else None,
                "to_date": new_date.isoformat(),
                "reason": "automatic_after_time_evidence",
            },
            goal_id=int(goal_id),
            task_id=int(task.id),
            dedupe_key=f"task.auto_rescheduled:{task.id}:{new_date.isoformat()}:{plan['preview_hash'][:12]}",
        )

    availability.last_auto_shift_at = now
    if moved:
        await record_learning_event(
            db,
            int(user_id),
            "adaptive_plan.auto_shifted",
            source="adaptive_schedule",
            payload={
                "preview_hash": plan["preview_hash"],
                "moved_task_ids": [item["id"] for item in moved],
            },
            goal_id=int(goal_id),
            dedupe_key=f"adaptive_plan.auto_shifted:{goal_id}:{plan['preview_hash']}",
        )
    await db.flush()
    return {"applied": bool(moved), "reason": "updated" if moved else "no_change", "moved_tasks": moved}
