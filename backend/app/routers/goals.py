"""学习目标与任务路由（MVP）"""
from app.services.user_today import user_today
from app.i18n import t, user_locale
from app.utils.utc import utc_today
from datetime import date, datetime, timedelta
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func, and_, or_, case, delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.adaptive_schedule import LearningAvailability, LearningDayOverride
from app.models.goal import Goal, Task
from app.models.learning_roadmap import LearningRoadmapVersion
from app.models.pomodoro import Pomodoro
from app.models.session import StudySession
from app.models.material import Material, Chapter
from app.auth import get_current_user
from app.models.user import User
from app.services.learning_event_service import record_learning_event
from app.services.task_completion import complete_task
from app.utils.pydantic_compat import provided_model_fields
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation, flush_sync_mutation, require_matching_version
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)


async def _ensure_user_chapter(db: AsyncSession, chapter_id: int, user_id: int) -> Chapter:
    """章节归属校验：章节必须属于当前用户的资料，否则按不存在处理。"""
    result = await db.execute(
        select(Chapter)
        .join(Material, Chapter.material_id == Material.id)
        .where(Chapter.id == chapter_id, Material.user_id == user_id)
    )
    chapter = result.scalar_one_or_none()
    if not chapter:
        raise HTTPException(status_code=404, detail="章节不存在")
    return chapter

router = APIRouter()


class GoalCreate(BaseModel):
    title: str
    description: Optional[str] = None
    target_level: Optional[str] = None
    deadline: Optional[date] = None
    material_id: Optional[int] = None
    folder_path: Optional[str] = Field(default=None, max_length=300)


class GoalUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    target_level: Optional[str] = None
    deadline: Optional[date] = None
    status: Optional[str] = None
    material_id: Optional[int] = None
    folder_path: Optional[str] = Field(default=None, max_length=300)


class TaskCreate(BaseModel):
    title: str
    description: Optional[str] = None
    task_type: Optional[str] = "learn"
    planned_date: Optional[date] = None
    chapter_id: Optional[int] = None
    parent_task_id: Optional[int] = None
    estimated_minutes: Optional[int] = Field(default=None, ge=1, le=10080)
    date_locked: bool = False


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    task_type: Optional[str] = None
    planned_date: Optional[date] = None
    chapter_id: Optional[int] = None
    parent_task_id: Optional[int] = None
    status: Optional[str] = None
    estimated_minutes: Optional[int] = Field(default=None, ge=1, le=10080)
    date_locked: Optional[bool] = None


def _goal_item(
    g: Goal,
    material_title: Optional[str] = None,
    folder_material_count: Optional[int] = None,
) -> dict:
    return {
        "id": g.id,
        "title": g.title,
        "description": g.description,
        "target_level": g.target_level,
        "deadline": g.deadline.isoformat() if g.deadline else None,
        "status": g.status,
        "material_id": g.material_id,
        "material_title": material_title,
        "folder_path": g.folder_path,
        "folder_material_count": folder_material_count,
        "created_at": to_utc_iso(g.created_at) if g.created_at else None,
        "updated_at": to_utc_iso(g.updated_at) if g.updated_at else None,
        "sync_version": g.sync_version,
    }


def _task_item(t: Task, chapter_title: Optional[str] = None) -> dict:
    return {
        "id": t.id,
        "goal_id": t.goal_id,
        "parent_task_id": t.parent_task_id,
        "chapter_id": t.chapter_id,
        "chapter_title": chapter_title,
        "title": t.title,
        "description": t.description,
        "task_type": t.task_type,
        "planned_date": t.planned_date.isoformat() if t.planned_date else None,
        "roadmap_version_id": t.roadmap_version_id,
        "roadmap_node_key": t.roadmap_node_key,
        "estimated_minutes": t.estimated_minutes,
        "estimate_source": t.estimate_source,
        "planner_origin": t.planner_origin,
        "date_locked": bool(t.date_locked),
        "status": t.status,
        "completed_at": to_utc_iso(t.completed_at) if t.completed_at else None,
        "created_at": to_utc_iso(t.created_at) if t.created_at else None,
        "updated_at": to_utc_iso(t.updated_at) if t.updated_at else None,
        "sync_version": t.sync_version,
    }


@router.get("")
async def list_goals(
    status: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(Goal).where(Goal.user_id == current_user.id)
    if status:
        query = query.where(Goal.status == status)
    result = await db.execute(query)
    goals = result.scalars().all()

    # Batch load material titles and folder counts to avoid N+1
    material_ids = {g.material_id for g in goals if g.material_id}
    material_map = {}
    if material_ids:
        mat_result = await db.execute(select(Material).where(Material.id.in_(material_ids)))
        material_map = {m.id: m.title for m in mat_result.scalars().all()}

    folder_paths = {g.folder_path for g in goals if g.folder_path}
    folder_count_map: dict[str, int] = {}
    if folder_paths:
        from app.services.project_folder_service import material_matches_folder, normalize_folder_path

        all_titles = list(
            (await db.scalars(select(Material.title).where(Material.user_id == current_user.id))).all()
        )
        for fp in folder_paths:
            norm = normalize_folder_path(fp)
            folder_count_map[fp] = (
                sum(1 for title in all_titles if material_matches_folder(title, norm, include_subfolders=True))
                if norm
                else 0
            )

    out = []
    for g in goals:
        material_title = material_map.get(g.material_id) if g.material_id else None
        folder_count = folder_count_map.get(g.folder_path) if g.folder_path else None
        out.append(_goal_item(g, material_title, folder_count))
    return out


@router.post("")
async def create_goal(
    body: GoalCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.project_folder_service import normalize_folder_path

    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="POST", path="/api/goals", body=body.dict(),
    )
    if operation.replay is not None:
        return operation.replay

    norm_folder = normalize_folder_path(body.folder_path)[:300] if body.folder_path else None
    norm_folder = norm_folder or None
    material_id = None if norm_folder else body.material_id
    material_title = None
    if material_id:
        mat_result = await db.execute(
            select(Material).where(Material.id == material_id, Material.user_id == current_user.id)
        )
        mat = mat_result.scalar_one_or_none()
        if not mat:
            raise HTTPException(status_code=404, detail="资料不存在或无权访问")
        material_title = mat.title

    goal = Goal(
        user_id=current_user.id,
        material_id=material_id,
        folder_path=norm_folder,
        title=body.title,
        description=body.description,
        target_level=body.target_level,
        deadline=body.deadline,
        status="active",
    )
    db.add(goal)
    await db.flush()
    await db.refresh(goal)
    await record_learning_event(
        db,
        int(current_user.id),
        "goal.created",
        source="goals_router",
        payload={
            "title": goal.title,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "folder_path": goal.folder_path,
        },
        material_id=goal.material_id,
        goal_id=int(goal.id),
        dedupe_key=f"goal.created:{goal.id}",
    )
    try:
        from app.services.anchor_case_service import ensure_anchor_case_for_goal

        async with db.begin_nested():
            await ensure_anchor_case_for_goal(
                db,
                user_id=int(current_user.id),
                goal=goal,
                material_title=material_title,
            )
    except Exception as exc:
        logger.warning("创建目标后自动路由主线案例失败，已降级跳过: %s", exc)
    item = _goal_item(goal, material_title=material_title)
    await complete_idempotent_operation(db, operation, item)
    return item


@router.get("/tasks/{task_id:int}")
async def get_task(task_id: int, db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    from app.services.study_session_service import owned_task
    task = await owned_task(db, int(current_user.id), task_id)
    return _task_item(task)


@router.put("/tasks/{task_id}")
async def update_task(
    task_id: int,
    body: TaskUpdate,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="PUT", path=f"/api/goals/tasks/{task_id}", body=body.dict(exclude_unset=True), if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    # Verify task belongs to a goal owned by current_user
    result = await db.execute(select(Task).where(Task.id == task_id))
    task = result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    # Check that the parent goal belongs to current user
    goal_result = await db.execute(select(Goal).where(Goal.id == task.goal_id, Goal.user_id == current_user.id))
    if not goal_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="任务不存在")
    require_matching_version(task.sync_version, if_match)

    if body.chapter_id is not None:
        await _ensure_user_chapter(db, body.chapter_id, int(current_user.id))
        task.chapter_id = body.chapter_id

    fields_set = provided_model_fields(body)
    if "parent_task_id" in fields_set:
        if body.parent_task_id is None:
            task.parent_task_id = None
        else:
            if body.parent_task_id == task.id:
                raise HTTPException(status_code=400, detail="父任务不能是自己")
            parent_result = await db.execute(
                select(Task).where(Task.id == body.parent_task_id, Task.goal_id == task.goal_id)
            )
            parent_task = parent_result.scalar_one_or_none()
            if not parent_task:
                raise HTTPException(status_code=404, detail="父任务不存在")

            check_node = parent_task
            visited = set()
            while check_node is not None and check_node.parent_task_id is not None:
                if check_node.id == task.id:
                    raise HTTPException(status_code=400, detail="不能将任务移动到自己的子任务下")
                if check_node.id in visited:
                    break
                visited.add(check_node.id)
                next_result = await db.execute(
                    select(Task).where(Task.id == check_node.parent_task_id, Task.goal_id == task.goal_id)
                )
                check_node = next_result.scalar_one_or_none()

            task.parent_task_id = body.parent_task_id
    if body.title is not None:
        task.title = body.title
    if body.description is not None:
        task.description = body.description
    if body.task_type is not None:
        task.task_type = body.task_type
    if "planned_date" in fields_set:
        if task.planner_origin == "roadmap" and body.planned_date != task.planned_date:
            task.date_locked = True
        task.planned_date = body.planned_date
    if "estimated_minutes" in fields_set:
        task.estimated_minutes = body.estimated_minutes
        task.estimate_source = "user" if body.estimated_minutes is not None else None
    if body.date_locked is not None:
        task.date_locked = bool(body.date_locked)
    if body.status is not None and body.status != "completed":
        task.status = body.status
        task.completed_at = None

    for field in ("description", "task_type", "chapter_id"):
        if field in fields_set and getattr(body, field) is None:
            setattr(task, field, None)
    if body.status == "completed":
        completion = await complete_task(
            db, int(current_user.id), task, source="goals_router",
        )
        # A status that was already completed can still carry title/date edits.
        # Flush first: async refresh must not discard those pending mutations.
        await flush_sync_mutation(db)
        await db.refresh(task)
        item = _task_item(task)
        item["day_progress"] = {
            "done": completion.day_done, "total": completion.day_total,
            "all_done_now": completion.day_all_done_now,
        }
        if not completion.newly_completed:
            await record_learning_event(
                db, int(current_user.id), "task.updated", source="goals_router",
                payload={"title": task.title, "status": task.status},
                goal_id=int(task.goal_id), task_id=int(task.id),
                dedupe_key=f"task.updated:{task.id}:{utc_now_db().strftime('%Y%m%d%H%M%S')}",
            )
    else:
        await flush_sync_mutation(db)
        await db.refresh(task)
        await record_learning_event(
            db, int(current_user.id), "task.updated", source="goals_router",
            payload={"title": task.title, "status": task.status},
            goal_id=int(task.goal_id), task_id=int(task.id),
            dedupe_key=f"task.updated:{task.id}:{utc_now_db().strftime('%Y%m%d%H%M%S')}",
        )
        item = _task_item(task)
    await complete_idempotent_operation(db, operation, item)
    return item


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: int,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="DELETE", path=f"/api/goals/tasks/{task_id}", body={}, if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    result = await db.execute(select(Task).join(Goal).where(Task.id == task_id, Goal.user_id == current_user.id))
    task = result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    require_matching_version(task.sync_version, if_match)

    # Check that the parent goal belongs to current user
    goal_result = await db.execute(select(Goal).where(Goal.id == task.goal_id, Goal.user_id == current_user.id))
    if not goal_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="任务不存在")

    child_result = await db.execute(select(Task.id).where(Task.parent_task_id == task.id).limit(1))
    if child_result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="请先删除或调整该任务的子任务")

    # 先解除其他业务表对 task_id 的引用，避免外键约束导致删除失败（500）
    pomodoro_result = await db.execute(select(Pomodoro).where(Pomodoro.task_id == task.id))
    for p in pomodoro_result.scalars().all():
        p.task_id = None

    session_result = await db.execute(select(StudySession).where(StudySession.task_id == task.id))
    for s in session_result.scalars().all():
        s.task_id = None

    await db.delete(task)
    await flush_sync_mutation(db)
    from app.services.understanding_runtime import enqueue_understanding
    await enqueue_understanding(db, current_user.id)
    item = {"ok": True}
    await complete_idempotent_operation(db, operation, item)
    return item


DEFAULT_DAILY_ROADMAP_TASK_LIMIT = 4
DEFAULT_DAILY_MINUTES = 120
DEFAULT_ROADMAP_TASK_MINUTES = 60
MAX_BUDGET_DERIVED_ROADMAP_TASKS = 10


def _budget_roadmap_limit(
    goal_tasks: list[Task],
    *,
    day: date,
    availability: Optional[LearningAvailability],
    override: Optional[LearningDayOverride],
) -> Optional[int]:
    """Return a user-customized daily roadmap task cap when availability was explicitly set.

    Returns None when the user is on unconfigured/default 120-min settings so the calm
    default frontier cap (DEFAULT_DAILY_ROADMAP_TASK_LIMIT) applies.
    """
    weekday_key = str(day.weekday())
    weekday_map = (availability.weekday_minutes or {}) if availability is not None else {}
    has_weekday = weekday_key in weekday_map and weekday_map[weekday_key] is not None
    has_custom_default = (
        availability is not None and int(availability.default_minutes) != DEFAULT_DAILY_MINUTES
    )
    if override is None and not has_weekday and not has_custom_default:
        return None

    if override is not None:
        capacity = int(override.minutes)
    elif has_weekday:
        capacity = int(weekday_map[weekday_key])
    else:
        capacity = int(availability.default_minutes) if availability is not None else DEFAULT_DAILY_MINUTES

    if capacity <= 0:
        return 0

    count = 0
    used = 0
    for task in goal_tasks:
        est = max(15, int(task.estimated_minutes or DEFAULT_ROADMAP_TASK_MINUTES))
        if count == 0 or used + est <= capacity:
            count += 1
            used += est
            if count >= MAX_BUDGET_DERIVED_ROADMAP_TASKS:
                break
        else:
            break
    return max(1, count)


@router.get("/tasks/daily")
async def list_daily_tasks(
    day: date = Query(...),
    max_roadmap: Optional[int] = Query(default=None, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # A date is a plan, NOT a completion signal. Unfinished tasks from the
    # current confirmed adaptive roadmap stay visible on subsequent days,
    # anchored at the learner's current frontier rather than piling up without
    # bound when the learner takes days off.
    # Keep their original planned_date intact; only an explicit/authorized
    # adaptive-plan confirmation is allowed to persist a date change.
    #
    # Legacy/manual overdue tasks remain visible in Goals, but are not
    # automatically merged into Today's learning queue (a learner may have
    # dozens of old, deliberately unscheduled backlog tasks).
    explicit_roadmap_limit = max_roadmap if isinstance(max_roadmap, int) else None
    carryover = and_(
        Task.planned_date < day,
        Task.status.in_(("pending", "in_progress")),
        Task.planner_origin == "roadmap",
        Task.roadmap_version_id == LearningRoadmapVersion.id,
        LearningRoadmapVersion.status == "active",
        LearningRoadmapVersion.user_id == current_user.id,
        LearningRoadmapVersion.goal_id == Goal.id,
        Goal.status == "active",
    )
    # Remediation is a small supplementary queue, not an ever-growing daily
    # backlog. Show at most two unfinished items, prioritizing old ones before
    # the new day's items. Do not rewrite missed due dates or erase tasks.
    remediation_carryover = and_(
        Task.planned_date < day, Task.status.in_(("pending", "in_progress")),
        Task.planner_origin == "remediation", Goal.status == "active",
    )
    result = await db.execute(
        select(Task, Goal.material_id)
        .join(Goal, Task.goal_id == Goal.id)
        .outerjoin(LearningRoadmapVersion, Task.roadmap_version_id == LearningRoadmapVersion.id)
        .where(Goal.user_id == current_user.id,
               or_(Task.planned_date == day, carryover, remediation_carryover))
        .order_by(case((or_(carryover, remediation_carryover), 0), else_=1),
                  Task.planned_date.asc(), Task.id.asc())
    )
    raw_rows = result.all()

    # Load user availability/day overrides for active roadmap goals so customized
    # study budgets determine how many frontier tasks surface; otherwise stay at
    # a calm default cap (DEFAULT_DAILY_ROADMAP_TASK_LIMIT) so missed days never
    # snowball into a 14+ item backlog.
    roadmap_goal_tasks: dict[int, list[Task]] = {}
    for task, _ in raw_rows:
        if task.planner_origin == "roadmap" and task.status in ("pending", "in_progress"):
            roadmap_goal_tasks.setdefault(int(task.goal_id), []).append(task)

    goal_roadmap_limits: dict[int, int] = {}
    if roadmap_goal_tasks and explicit_roadmap_limit is None:
        goal_ids = list(roadmap_goal_tasks.keys())
        avail_rows = (await db.execute(
            select(LearningAvailability).where(
                LearningAvailability.user_id == current_user.id,
                LearningAvailability.goal_id.in_(goal_ids),
            )
        )).scalars().all()
        override_rows = (await db.execute(
            select(LearningDayOverride).where(
                LearningDayOverride.user_id == current_user.id,
                LearningDayOverride.goal_id.in_(goal_ids),
                LearningDayOverride.local_date == day,
            )
        )).scalars().all()
        avail_by_goal = {int(row.goal_id): row for row in avail_rows}
        override_by_goal = {int(row.goal_id): row for row in override_rows}
        for gid, gtasks in roadmap_goal_tasks.items():
            custom_limit = _budget_roadmap_limit(
                gtasks,
                day=day,
                availability=avail_by_goal.get(gid),
                override=override_by_goal.get(gid),
            )
            if custom_limit is not None:
                goal_roadmap_limits[gid] = custom_limit

    tasks_and_materials = []
    active_remediation_count = 0
    active_roadmap_total = 0
    active_roadmap_by_goal: dict[int, int] = {}
    for task, material_id in raw_rows:
        if task.planner_origin == "remediation" and task.status in ("pending", "in_progress"):
            if active_remediation_count >= 2:
                continue
            active_remediation_count += 1
        elif task.planner_origin == "roadmap" and task.status in ("pending", "in_progress"):
            gid = int(task.goal_id)
            if explicit_roadmap_limit is not None:
                if active_roadmap_total >= explicit_roadmap_limit:
                    continue
            elif gid in goal_roadmap_limits:
                if active_roadmap_by_goal.get(gid, 0) >= goal_roadmap_limits[gid]:
                    continue
            else:
                if active_roadmap_total >= DEFAULT_DAILY_ROADMAP_TASK_LIMIT:
                    continue
            active_roadmap_total += 1
            active_roadmap_by_goal[gid] = active_roadmap_by_goal.get(gid, 0) + 1
        tasks_and_materials.append((task, material_id))

    # Batch load owner-scoped chapters with material IDs (no N+1).
    chapter_ids = {task.chapter_id for task, _ in tasks_and_materials if task.chapter_id}
    chapter_map = {}
    if chapter_ids:
        ch_result = await db.execute(
            select(Chapter)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id.in_(chapter_ids), Material.user_id == current_user.id)
        )
        chapter_map = {chapter.id: chapter for chapter in ch_result.scalars().all()}

    out = []
    for task, goal_material_id in tasks_and_materials:
        chapter = chapter_map.get(task.chapter_id) if task.chapter_id else None
        out.append({
            **_task_item(task, chapter.title if chapter else None),
            "material_id": chapter.material_id if chapter else goal_material_id,
            # Presentation-only annotation; does not change the task's date.
            "is_carryover": bool(task.planned_date and task.planned_date < day),
        })
    return out


@router.put("/{goal_id}")
async def update_goal(
    goal_id: int,
    body: GoalUpdate,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="PUT", path=f"/api/goals/{goal_id}", body=body.dict(exclude_unset=True), if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    goal = result.scalar_one_or_none()
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")
    require_matching_version(goal.sync_version, if_match)

    from app.services.project_folder_service import normalize_folder_path

    fields_set = provided_model_fields(body)
    if "folder_path" in fields_set:
        norm_folder = normalize_folder_path(body.folder_path)[:300] if body.folder_path else None
        goal.folder_path = norm_folder or None
        if goal.folder_path is not None and body.material_id is None:
            goal.material_id = None
    if body.material_id is not None:
        mat_result = await db.execute(
            select(Material).where(Material.id == body.material_id, Material.user_id == current_user.id)
        )
        if not mat_result.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="资料不存在或无权访问")
        goal.material_id = body.material_id
        if "folder_path" not in fields_set or not body.folder_path:
            goal.folder_path = None
    if body.title is not None:
        goal.title = body.title
    if body.description is not None:
        goal.description = body.description
    if body.target_level is not None:
        goal.target_level = body.target_level
    if body.deadline is not None:
        goal.deadline = body.deadline
    if body.status is not None:
        goal.status = body.status

    for field in ("description", "target_level", "deadline", "material_id", "folder_path"):
        if field in fields_set and getattr(body, field) is None:
            setattr(goal, field, None)
    await flush_sync_mutation(db)
    await db.refresh(goal)
    material_title = None
    if goal.material_id:
        material_title = await db.scalar(
            select(Material.title).where(Material.id == goal.material_id, Material.user_id == current_user.id)
        )
    await record_learning_event(
        db,
        int(current_user.id),
        "goal.updated",
        source="goals_router",
        payload={
            "title": goal.title,
            "status": goal.status,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "folder_path": goal.folder_path,
        },
        material_id=goal.material_id,
        goal_id=int(goal.id),
        dedupe_key=f"goal.updated:{goal.id}:{utc_now_db().strftime('%Y%m%d%H%M%S')}",
    )
    item = _goal_item(goal, material_title=material_title)
    await complete_idempotent_operation(db, operation, item)
    return item


@router.delete("/{goal_id}")
async def delete_goal(
    goal_id: int,
    if_match: Optional[str] = Header(None, alias="If-Match"),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="DELETE", path=f"/api/goals/{goal_id}", body={}, if_match=if_match,
    )
    if operation.replay is not None:
        return operation.replay
    result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    goal = result.scalar_one_or_none()
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")
    require_matching_version(goal.sync_version, if_match)

    # 显式查询任务，避免异步 Session 上访问 goal.tasks 懒加载导致 MissingGreenlet
    tasks_result = await db.execute(select(Task.id).where(Task.goal_id == goal.id))
    task_ids = list(tasks_result.scalars())

    # 先解除外部表对 Task 的引用，避免 Goal 级联删除 Task 时触发外键错误
    if task_ids:
        await db.execute(
            update(Pomodoro)
            .where(Pomodoro.task_id.in_(task_ids))
            .values(task_id=None)
        )
        await db.execute(
            update(StudySession)
            .where(StudySession.task_id.in_(task_ids))
            .values(task_id=None)
        )

    # ReviewSchedule belongs to the user's chapter, not to a goal referencing it.
    # Preserve FSRS and archive state even when this is the last referencing goal.
    from app.models.anchor_case import AnchorCase
    await db.execute(
        delete(AnchorCase).where(
            AnchorCase.user_id == int(current_user.id),
            AnchorCase.owner_type == "goal",
            AnchorCase.owner_id == int(goal.id),
        )
    )

    await db.delete(goal)
    await flush_sync_mutation(db)
    from app.services.understanding_runtime import enqueue_understanding
    await enqueue_understanding(db, current_user.id)
    item = {"ok": True}
    await complete_idempotent_operation(db, operation, item)
    return item


@router.get("/{goal_id}/tasks")
async def list_goal_tasks(
    goal_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    goal_result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    if not goal_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="目标不存在")

    result = await db.execute(
        select(Task)
        .where(Task.goal_id == goal_id)
        .order_by(Task.parent_task_id.is_not(None), Task.created_at.asc(), Task.id.asc())
    )
    tasks = result.scalars().all()

    # Batch load chapter titles to avoid N+1
    chapter_ids = {t.chapter_id for t in tasks if t.chapter_id}
    chapter_map = {}
    if chapter_ids:
        ch_result = await db.execute(
            select(Chapter)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id.in_(chapter_ids), Material.user_id == current_user.id)
        )
        chapter_map = {c.id: c.title for c in ch_result.scalars().all()}

    out = []
    for t in tasks:
        chapter_title = chapter_map.get(t.chapter_id) if t.chapter_id else None
        out.append(_task_item(t, chapter_title))
    return out


@router.post("/{goal_id}/tasks")
async def create_goal_task(
    goal_id: int,
    body: TaskCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    operation = await begin_idempotent_operation(
        db, user_id=int(current_user.id), idempotency_key=idempotency_key,
        method="POST", path=f"/api/goals/{goal_id}/tasks", body=body.dict(),
    )
    if operation.replay is not None:
        return operation.replay
    goal_result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    if not goal_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="目标不存在")

    if body.chapter_id:
        await _ensure_user_chapter(db, body.chapter_id, int(current_user.id))

    if body.parent_task_id is not None:
        parent_result = await db.execute(
            select(Task).where(Task.id == body.parent_task_id, Task.goal_id == goal_id)
        )
        if not parent_result.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="父任务不存在")

    task = Task(
        goal_id=goal_id,
        parent_task_id=body.parent_task_id,
        chapter_id=body.chapter_id,
        title=body.title,
        description=body.description,
        task_type=body.task_type,
        planned_date=body.planned_date,
        estimated_minutes=body.estimated_minutes,
        estimate_source="user" if body.estimated_minutes is not None else None,
        date_locked=bool(body.date_locked),
        status="pending",
    )
    db.add(task)
    await db.flush()
    await db.refresh(task)
    await record_learning_event(
        db,
        int(current_user.id),
        "task.created",
        source="goals_router",
        payload={"title": task.title, "planned_date": task.planned_date.isoformat() if task.planned_date else None},
        chapter_id=task.chapter_id,
        goal_id=int(goal_id),
        task_id=int(task.id),
        dedupe_key=f"task.created:{task.id}",
    )
    item = _task_item(task)
    await complete_idempotent_operation(db, operation, item)
    return item


@router.get("/{goal_id}/time-summary")
async def get_goal_time_summary(
    goal_id: int,
    range: str = Query("all"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    goal_result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    if not goal_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="目标不存在")

    task_result = await db.execute(select(Task).where(Task.goal_id == goal_id))
    tasks = list(task_result.scalars().all())
    task_map = {t.id: t for t in tasks}

    now = utc_now_db()
    period = (range or "all").strip().lower()
    if period not in {"all", "week", "month"}:
        raise HTTPException(status_code=400, detail="range 仅支持 all/week/month")

    pomodoro_filters = [Pomodoro.user_id == current_user.id, Pomodoro.task_id.is_not(None)]
    if period == "week":
        week_start = now - timedelta(days=now.weekday())
        week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
        pomodoro_filters.append(Pomodoro.created_at >= week_start)
    elif period == "month":
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        pomodoro_filters.append(Pomodoro.created_at >= month_start)

    duration_result = await db.execute(
        select(Pomodoro.task_id, func.sum(Pomodoro.duration))
        .where(and_(*pomodoro_filters))
        .group_by(Pomodoro.task_id)
    )
    direct_minutes = {
        int(task_id): float(minutes or 0)
        for task_id, minutes in duration_result.all()
        if task_id is not None and int(task_id) in task_map
    }

    children_map: dict[int, list[Task]] = {}
    root_tasks: list[Task] = []
    for task in tasks:
        if task.parent_task_id and task.parent_task_id in task_map:
            children_map.setdefault(task.parent_task_id, []).append(task)
        else:
            root_tasks.append(task)

    def _build(node: Task, visited: set[int]) -> dict:
        if node.id in visited:
            return {
                "task_id": node.id,
                "title": node.title,
                "task_type": node.task_type,
                "self_minutes": round(direct_minutes.get(node.id, 0.0), 1),
                "total_minutes": round(direct_minutes.get(node.id, 0.0), 1),
                "children": [],
            }

        next_visited = set(visited)
        next_visited.add(node.id)
        child_nodes = sorted(children_map.get(node.id, []), key=lambda x: (x.created_at is None, x.created_at or datetime.min, x.id))
        children = [_build(child, next_visited) for child in child_nodes]
        self_minutes = float(direct_minutes.get(node.id, 0.0))
        total_minutes = self_minutes + sum(float(child["total_minutes"]) for child in children)

        return {
            "task_id": node.id,
            "title": node.title,
            "task_type": node.task_type,
            "self_minutes": round(self_minutes, 1),
            "total_minutes": round(total_minutes, 1),
            "children": children,
        }

    roots = sorted(root_tasks, key=lambda x: (x.created_at is None, x.created_at or datetime.min, x.id))
    tree = [_build(root, set()) for root in roots]

    overall_minutes = round(sum(float(item["total_minutes"]) for item in tree), 1)
    return {
        "goal_id": goal_id,
        "range": period,
        "total_minutes": overall_minutes,
        "tasks": tree,
    }


# ============ 动态任务生成 API ============

class GoalPlanRequest(BaseModel):
    total_days: int
    current_chapter_id: Optional[int] = None
    study_days_per_week: int = 5


@router.post("/{goal_id}/plan")
async def create_goal_plan(
    goal_id: int,
    body: GoalPlanRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """D1: no bulk task or Goal writes before a reviewed proposal."""
    if not 1 <= body.total_days <= 365 or not 1 <= body.study_days_per_week <= 7:
        raise HTTPException(status_code=422, detail='计划参数无效')
    # Legacy callers can still send a selected starting chapter: never
    # accept a foreign chapter merely because planning is now draft-only.
    if body.current_chapter_id is not None:
        await _ensure_user_chapter(db, body.current_chapter_id, int(current_user.id))
    from app.services.study_plan_proposals import create_goal_plan_proposal
    status, proposal, result = await create_goal_plan_proposal(
        db, int(current_user.id), goal_id,
    )
    return {
        'goal_id': goal_id,
        'status': status,
        'generated_tasks': 0,
        'proposal': {'id': int(proposal.id), 'status': proposal.status}
                    if proposal else None,
        'next_task': result.get('next_task') if result else None,
    }


@router.post("/{goal_id}/plan/next-week")
async def generate_next_week_tasks(
    goal_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """生成下周任务"""
    # Lock *before* the first SELECT to avoid a read-snapshot upgrade race
    # on concurrent SQLite requests to the same account.
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, int(current_user.id))
    goal_result = await db.execute(select(Goal).where(Goal.id == goal_id, Goal.user_id == current_user.id))
    goal = goal_result.scalar_one_or_none()
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")

    from app.services.learning_availability_service import adaptive_planning_enabled
    if await adaptive_planning_enabled(db, int(current_user.id), int(goal_id)):
        raise HTTPException(status_code=409, detail={
            "code": "ADAPTIVE_PLANNER_OWNS_GOAL",
            "message": "该目标已启用自适应日程，旧的下周计划器不能再创建任务。",
        })

    if not goal.plan_start_date:
        raise HTTPException(status_code=400, detail="请先设定学习计划")

    # Calculate next week start
    from datetime import timedelta
    today = await user_today(db, int(current_user.id))
    next_monday = today + timedelta(days=(7 - today.weekday()))
    if goal.plan_last_generated_week == next_monday:
        return {
            "goal_id": goal.id,
            "week_start": str(next_monday),
            "generated_tasks": 0,
            "tasks": [],
        }

    # Update last generated week
    goal.plan_last_generated_week = next_monday
    await db.flush()

    # Generate next week's tasks
    tasks = await _generate_weekly_tasks(goal, db, next_monday)

    return {
        "goal_id": goal.id,
        "week_start": str(next_monday),
        "generated_tasks": len(tasks),
        "tasks": tasks,
    }


async def _generate_weekly_tasks(goal: Goal, db: AsyncSession, week_start: date) -> list:
    """Next confirmed-plan week: whole-goal dedupe and learner weekdays.

    A chapter can only have one task in this goal, irrespective of which
    earlier week contains it. Never invent weekend work for a weekday plan.
    """
    if not goal.material_id and not goal.folder_path:
        return []
    from app.services.project_folder_service import resolve_goal_materials_and_chapters

    _, chapters = await resolve_goal_materials_and_chapters(
        db,
        user_id=int(goal.user_id),
        material_id=goal.material_id,
        folder_path=goal.folder_path,
    )
    if not chapters:
        return []
    existing = set((await db.scalars(select(Task.chapter_id).where(
        Task.goal_id == goal.id, Task.chapter_id.is_not(None),
    ))).all())
    first = 0
    if goal.plan_current_chapter_id:
        first = next((idx for idx, ch in enumerate(chapters)
                      if ch.id == goal.plan_current_chapter_id), 0)
    remaining = [ch for ch in chapters[first:] if ch.id not in existing]
    if not remaining:
        return []
    raw_days = (goal.plan_weekdays or '').split(',')
    try:
        weekdays = sorted({int(day) for day in raw_days if day.strip()})
    except ValueError:
        weekdays = []
    if not weekdays or any(day < 0 or day > 6 for day in weekdays):
        weekdays = list(range(min(7, max(1, goal.plan_study_days_per_week or 5))))
    per_session = min(3, max(1, int(goal.plan_per_session or 1)))
    locale = await user_locale(db, int(goal.user_id))
    from datetime import timedelta
    tasks = []
    covered = iter(remaining)
    for offset in range(7):
        planned = week_start + timedelta(days=offset)
        if planned.weekday() not in weekdays:
            continue
        for _ in range(per_session):
            chapter = next(covered, None)
            if chapter is None:
                break
            db.add(Task(
                goal_id=goal.id, chapter_id=chapter.id,
                title=t('学习：{chapter}', locale, chapter=chapter.title),
                description=t('学习章节「{chapter}」', locale, chapter=chapter.title),
                task_type='learn', status='pending', planned_date=planned,
            ))
            tasks.append({
                'title': t('学习：{chapter}', locale, chapter=chapter.title),
                'chapter_id': chapter.id, 'planned_date': str(planned),
            })
        if len(tasks) == len(remaining):
            break
    if tasks:
        goal.plan_current_chapter_id = tasks[-1]['chapter_id']
        await db.flush()
        # Maintain canonical history used by Today and Coach.
        for row in (await db.scalars(select(Task).where(
            Task.goal_id == goal.id,
            Task.chapter_id.in_([t['chapter_id'] for t in tasks]),
        ))).all():
            await record_learning_event(
                db, int(goal.user_id), 'task.created', source='goals_router',
                payload={'title': row.title,
                         'planned_date': row.planned_date.isoformat() if row.planned_date else None},
                chapter_id=row.chapter_id, goal_id=int(goal.id), task_id=int(row.id),
                dedupe_key=f'task.created:{row.id}',
            )
    return tasks
