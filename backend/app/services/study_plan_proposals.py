"""D1 durable review-before-write barrier for multi-task study plans.

Analysis can persist chapter outlines and a *proposal*, never Goals/Tasks.
A user-scoped, hash-bound explicit confirm is the only write boundary.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.study_plan_proposal import StudyPlanProposal
from app.models.user import User
from app.services.study_plan_builder import (
    PlanBuildError, PlanParams, build_schedule, default_options, summarize_schedule,
)
from app.services.learning_event_service import record_learning_event
from app.services.user_today import user_today
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import utc_now_db, to_utc_iso


class PlanConflict(HTTPException):
    def __init__(self, code: str, message: str):
        super().__init__(status_code=409, detail={"code": code, "message": message})


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",",":"),default=str).encode("utf-8")).hexdigest()


def chapter_snapshot(chapters: list[Chapter]) -> str:
    return _hash([
        {"id":int(ch.id), "title":ch.title, "start":ch.source_start,
         "end":ch.source_end, "order":ch.order_index}
        for ch in sorted(chapters, key=lambda c:(c.order_index or 0,c.id))
    ])


async def _owned_proposal(db: AsyncSession, user_id: int, proposal_id: int) -> StudyPlanProposal:
    row = await db.scalar(select(StudyPlanProposal).where(
        StudyPlanProposal.id == proposal_id,
        StudyPlanProposal.user_id == int(user_id),
    ))
    if not row:
        raise HTTPException(404,"学习方案不存在")
    return row


async def _load_source(db: AsyncSession, user_id: int, material_id: int):
    material = await db.scalar(select(Material).where(
        Material.id==int(material_id), Material.user_id==int(user_id)
    ))
    if material is None:
        raise HTTPException(404,"资料不存在")
    chapters = (await db.scalars(select(Chapter).where(
        Chapter.material_id == material.id
    ).order_by(Chapter.order_index,Chapter.id))).all()
    return material,chapters


def _content_revision(material: Material) -> str:
    return str(material.content_hash or _hash(material.content or ""))


async def _matching_goal(db: AsyncSession, user_id: int, material_id: int):
    return await db.scalar(select(Goal).where(
        Goal.user_id==int(user_id), Goal.material_id==int(material_id),
        Goal.status=="active",
    ).order_by(Goal.id.desc()))


def _proposal_payload(material, chapters, options, goal=None) -> dict:
    return {
        "material_title":material.title,
        "goal_title":(goal.title if goal else "学习：" + material.title),
        "recommended_key":next((o.key for o in options if o.recommended),
                               options[0].key),
        "options":[o.to_dict() for o in options],
        "chapters":[{
            "id":int(ch.id),"title":ch.title,
            "source_start":ch.source_start,"source_end":ch.source_end,
            "estimate":None,"coverage":None,"confidence":None,
        } for ch in chapters],
        "existing_goal_title": goal.title if goal else None,
    }


def proposal_dict(proposal: StudyPlanProposal) -> dict[str,Any]:
    status = ("expired" if proposal.status == "pending"
              and proposal.expires_at < utc_now_db() else proposal.status)
    return {
        "id":int(proposal.id),"source":proposal.source,
        "status":status,
        "user_id":int(proposal.user_id),
        "material_id":proposal.material_id,"goal_id":proposal.goal_id,
        "revision":int(proposal.revision),
        "preview_hash":proposal.preview_hash,
        "payload":proposal.payload,
        "decision":proposal.decision,
        "result":proposal.result,
        "expires_at":to_utc_iso(proposal.expires_at),
        "created_at":to_utc_iso(proposal.created_at) if proposal.created_at else None,
    }


async def create_material_proposal(
    db: AsyncSession, user_id: int, material_id: int,
) -> tuple[str, StudyPlanProposal | None, dict | None]:
    """Must only run after a successful outline analysis, inside a short write transaction."""
    await lock_user_mutation(db, user_id)
    material, chapters = await _load_source(db, user_id, material_id)
    if not chapters:
        return "no_chapters",None,None
    goal = await _matching_goal(db,user_id,material_id)
    scheduled_ids:set[int]=set()
    next_task = None
    if goal:
        previous = (await db.scalars(select(Task).where(
            Task.goal_id==goal.id
        ).order_by(Task.planned_date,Task.id))).all()
        scheduled_ids={int(t.chapter_id) for t in previous if t.chapter_id}
        next_task = next(({
            "id":int(t.id), "title":t.title,
            "planned_date":t.planned_date.isoformat() if t.planned_date else None,
        } for t in previous if t.status!="completed"), None)
    unplanned=[ch for ch in chapters if ch.id not in scheduled_ids]
    if not unplanned:
        return "already_planned",None,{"goal_id":goal.id if goal else None,
                                       "next_task":next_task}

    # One account/local-day clock, used by every default proposal option.
    today = await user_today(db,int(user_id))
    locale = await db.scalar(select(User.locale).where(
        User.id==int(user_id)
    )) or "zh-CN"
    try:
        options = default_options(unplanned,today,locale=locale)
    except PlanBuildError as exc:
        raise HTTPException(422,str(exc)) from exc

    outline_revision=chapter_snapshot(chapters)
    content_hash=_content_revision(material)
    payload=_proposal_payload(material,unplanned,options,goal)
    if locale=="en-US" and goal is None:
        payload["goal_title"]="Study: "+material.title
    existing = await db.scalar(select(StudyPlanProposal).where(
        StudyPlanProposal.user_id==int(user_id),
        StudyPlanProposal.material_id==int(material_id),
        StudyPlanProposal.source=="material_start",
        StudyPlanProposal.status=="pending",
    ))
    if existing and existing.expires_at < utc_now_db():
        existing.status="expired"
        existing=None
        await db.flush()
    if existing:
        if (existing.outline_revision!=outline_revision
                or existing.material_content_hash!=content_hash
                or existing.goal_id!=(goal.id if goal else None)
                or existing.goal_sync_version!=(goal.sync_version if goal else None)):
            existing.payload=payload
            existing.decision=None
            existing.preview_hash=None
            existing.revision+=1
            existing.outline_revision=outline_revision
            existing.material_content_hash=content_hash
            existing.goal_id=goal.id if goal else None
            existing.goal_sync_version=goal.sync_version if goal else None
            await db.flush()
        return "pending",existing,None
    row=StudyPlanProposal(
        user_id=int(user_id), source="material_start",
        material_id=material.id,goal_id=goal.id if goal else None,
        status="pending", revision=1, payload=payload,
        material_content_hash=content_hash,
        outline_revision=outline_revision,
        goal_sync_version=goal.sync_version if goal else None,
        created_at=utc_now_db(),expires_at=utc_now_db()+timedelta(days=7),
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return "pending",row,None


async def _load_folder_goal_source(db: AsyncSession, user_id: int, goal: Goal):
    from types import SimpleNamespace
    from app.services.project_folder_service import resolve_goal_materials_and_chapters

    materials, chapters = await resolve_goal_materials_and_chapters(
        db,
        user_id=user_id,
        folder_path=goal.folder_path,
    )
    folder_label = f"文件夹：{goal.folder_path}"
    source_hash = _hash([
        {"id": int(m.id), "rev": _content_revision(m)}
        for m in materials
    ])
    pseudo = SimpleNamespace(
        id=None,
        title=folder_label,
        content_hash=source_hash,
        content="",
    )
    return pseudo, chapters, source_hash


async def _verified_source(db: AsyncSession, user_id: int, proposal: StudyPlanProposal):
    if proposal.material_id is None:
        if proposal.source == "goal_replan" and proposal.goal_id is not None:
            goal = await db.scalar(select(Goal).where(
                Goal.id == proposal.goal_id,
                Goal.user_id == int(user_id),
                Goal.status == "active",
                Goal.folder_path.is_not(None),
            ))
            if not goal or goal.sync_version != proposal.goal_sync_version:
                raise PlanConflict("PROPOSAL_STALE", "目标已变化，请重新生成预览")
            pseudo, chapters, source_hash = await _load_folder_goal_source(db, user_id, goal)
            if not chapters:
                raise PlanConflict("PROPOSAL_STALE", "文件夹内暂无可规划章节，请重新生成预览")
            if source_hash != proposal.material_content_hash:
                raise PlanConflict("PROPOSAL_STALE", "文件夹资料已更新，请重新生成预览")
            if chapter_snapshot(chapters) != proposal.outline_revision:
                raise PlanConflict("PROPOSAL_STALE", "章节已变化，请重新生成预览")
            prior = set((await db.scalars(select(Task.chapter_id).where(
                Task.goal_id == goal.id, Task.chapter_id.is_not(None)
            ))).all())
            selected = {ch["id"] for ch in (proposal.payload or {}).get("chapters", [])}
            if prior.intersection(selected):
                raise PlanConflict("PROPOSAL_STALE", "部分章节已排过任务，请重新预览")
            return pseudo, chapters
        raise PlanConflict("PROPOSAL_STALE", "原资料已被删除，请重新开始")
    material,chapters = await _load_source(db,user_id,proposal.material_id)
    if _content_revision(material)!=proposal.material_content_hash:
        raise PlanConflict("PROPOSAL_STALE","资料正文已更新，请重新分析")
    if chapter_snapshot(chapters)!=proposal.outline_revision:
        raise PlanConflict("PROPOSAL_STALE","章节已变化，请重新分析")
    if proposal.goal_id is None:
        if await _matching_goal(db, user_id, proposal.material_id):
            raise PlanConflict("PROPOSAL_STALE", "这份资料已建立其他学习目标，请重新生成方案")
    if proposal.goal_id is not None:
        goal=await db.scalar(select(Goal).where(
            Goal.id==proposal.goal_id,Goal.user_id==int(user_id),Goal.status=="active",
            Goal.material_id==proposal.material_id,
        ))
        if not goal or goal.sync_version!=proposal.goal_sync_version:
            raise PlanConflict("PROPOSAL_STALE","目标已变化，请重新生成预览")
        prior=set((await db.scalars(select(Task.chapter_id).where(
            Task.goal_id==goal.id,Task.chapter_id.is_not(None)
        ))).all())
        selected={ch["id"] for ch in (proposal.payload or {}).get("chapters",[])}
        if prior.intersection(selected):
            raise PlanConflict("PROPOSAL_STALE","部分章节已排过任务，请重新预览")
    return material,chapters


def _date_value(value: Any, name: str) -> date | None:
    if value is None:
        return None
    try:
        if isinstance(value,date) and not isinstance(value,str):
            return value
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise HTTPException(422,f"{name} 日期格式无效") from exc


def _resolved_preview(
    proposal: StudyPlanProposal, chapters:list[Chapter], today:date,
    option_key: str, adjustments: dict[str,Any], locale:str,
) -> tuple[dict[str,Any],dict[str,Any]]:
    raw=(proposal.payload or {}).get("chapters",[])
    selected={int(item["id"]) for item in raw}
    chapter_by_id={int(ch.id):ch for ch in chapters if ch.id in selected}
    options=default_options(list(chapter_by_id.values()),today,locale=locale)
    deadline=_date_value(adjustments.get("deadline"),"deadline")
    if deadline:
        options=default_options(list(chapter_by_id.values()),today,deadline,locale=locale)
    picked=next((option for option in options if option.key==option_key),None)
    if picked is None:
        raise HTTPException(422,"学习方案选项无效，请重新选择")
    weekdays=adjustments.get("weekdays",picked.params.weekdays)
    per_session=adjustments.get("per_session",picked.params.per_session)
    start=_date_value(adjustments.get("start_date"),"start_date") or today
    if start<today:
        raise HTTPException(422,"开始日期不能早于今天")
    chapter_ids=adjustments.get("chapter_ids",picked.params.chapter_ids)
    if not isinstance(chapter_ids,(list,tuple)) or not chapter_ids or not all(
        type(item) is int and item>0 for item in chapter_ids
    ):
        raise HTTPException(422,"请选择要学习的章节")
    if len(set(chapter_ids))!=len(chapter_ids) or not set(chapter_ids).issubset(selected):
        raise HTTPException(422,"不能选择不属于资料的章节")
    goal_title=str(adjustments.get("goal_title") or proposal.payload.get("goal_title") or "").strip()
    if not (1<=len(goal_title)<=120):
        raise HTTPException(422,"目标名称长度必须在 1 到 120 字之间")
    try:
        params=PlanParams(weekdays,int(per_session),start,chapter_ids,deadline)
        tasks=build_schedule(list(chapter_by_id.values()),params,locale=locale)
    except (PlanBuildError,ValueError,TypeError) as exc:
        raise HTTPException(422,str(exc)) from exc
    decision={
        "option_key":option_key,"goal_title":goal_title,
        "params":{
            "weekdays":list(params.weekdays),"per_session":params.per_session,
            "start_date":params.start_date.isoformat(),
            "chapter_ids":list(params.chapter_ids),
            "deadline":params.deadline.isoformat() if params.deadline else None,
        }
    }
    return decision,summarize_schedule(tasks,deadline)


async def preview_plan(
    db: AsyncSession, user_id: int, proposal_id: int,
    option_key: str, adjustments: dict[str,Any], revision:int,
) -> dict:
    await lock_user_mutation(db,user_id)
    row=await _owned_proposal(db,user_id,proposal_id)
    if row.status!="pending" or row.expires_at < utc_now_db():
        raise PlanConflict("PROPOSAL_NOT_PENDING", f"方案状态为 {proposal_dict(row)['status']}")
    if revision!=row.revision:
        raise PlanConflict("PROPOSAL_REVISION_CHANGED","方案预览已更新")
    if row.source == "coach":
        from app.services.coach_plan_proposals import preview_coach_plan
        return await preview_coach_plan(db, user_id, row,
                                        option_key, adjustments, revision)
    from app.services.progress_plan_proposals import SOURCES, preview_progress_plan
    if row.source in SOURCES:
        return await preview_progress_plan(db, user_id, row,
                                           option_key, adjustments, revision)
    _,chapters=await _verified_source(db,user_id,row)
    today=await user_today(db,user_id)
    locale=await db.scalar(select(User.locale).where(
        User.id==user_id,
    )) or "zh-CN"
    decision,preview=_resolved_preview(row,chapters,today,option_key,adjustments,locale)
    digest=_hash({
        "proposal_id":row.id,"decision":decision,"preview":preview,
        "material_content_hash":row.material_content_hash,
        "outline_revision":row.outline_revision,
        "goal_sync_version":row.goal_sync_version,
    })
    row.revision+=1
    row.preview_hash=digest
    row.decision={**decision,"preview":preview}
    await db.flush()
    return {
        "id":row.id,"status":row.status,"revision":row.revision,
        "preview_hash":digest,"decision":decision,
        **preview,
    }


async def confirm_plan(
    db: AsyncSession, user_id:int, proposal_id:int,
    revision:int,preview_hash:str,
) -> dict:
    await lock_user_mutation(db,user_id)
    row=await _owned_proposal(db,user_id,proposal_id)
    if row.status=="confirmed" and row.result is not None:
        return row.result
    if row.status!="pending" or row.expires_at < utc_now_db():
        raise PlanConflict("PROPOSAL_NOT_PENDING", f"方案状态为 {proposal_dict(row)['status']}")
    if (row.revision!=revision or not row.preview_hash
            or row.preview_hash!=preview_hash or not row.decision):
        raise PlanConflict("PROPOSAL_PREVIEW_MISMATCH","请先查看并确认最新方案")
    if row.source == "coach":
        from app.services.coach_plan_proposals import confirm_coach_plan
        return await confirm_coach_plan(db, user_id, row)
    material,chapters=await _verified_source(db,user_id,row)
    from app.services.progress_plan_proposals import SOURCES, confirm_progress_plan
    if row.source in SOURCES:
        return await confirm_progress_plan(db, user_id, row, material)
    today=await user_today(db,user_id)
    locale=await db.scalar(select(User.locale).where(
        User.id==user_id,
    )) or "zh-CN"
    params=row.decision["params"]
    # Recompute using stored fixed params; no front-end task list is trusted.
    decision,preview=_resolved_preview(
        row,chapters,today,
        row.decision["option_key"],
        {
            "weekdays":params["weekdays"],
            "per_session":params["per_session"],
            "start_date":params["start_date"],
            "chapter_ids":params["chapter_ids"],
            "deadline":params["deadline"],
            "goal_title":row.decision["goal_title"],
        },
        locale,
    )
    digest=_hash({
        "proposal_id":row.id,"decision":decision,"preview":preview,
        "material_content_hash":row.material_content_hash,
        "outline_revision":row.outline_revision,
        "goal_sync_version":row.goal_sync_version,
    })
    if digest!=preview_hash or preview!=row.decision["preview"]:
        raise PlanConflict("PROPOSAL_PREVIEW_MISMATCH","最新任务日期与预览不一致")
    if row.goal_id:
        goal=await db.get(Goal,row.goal_id)
        if not goal:
            raise PlanConflict("PROPOSAL_STALE","目标已不存在")
        from app.services.learning_availability_service import adaptive_planning_enabled
        if await adaptive_planning_enabled(db, user_id, int(goal.id)):
            raise PlanConflict(
                "ADAPTIVE_PLANNER_OWNS_GOAL",
                "该目标已启用自适应日程，旧学习方案不能再确认并创建任务。",
            )
        if goal.title != decision["goal_title"]:
            goal.title = decision["goal_title"]
            await record_learning_event(
                db, user_id, "goal.updated", source="plan_proposals",
                payload={"title": goal.title, "reason": "confirmed_study_plan"},
                material_id=material.id, goal_id=int(goal.id),
                dedupe_key=f"goal.updated:plan_proposal:{row.id}",
            )
    else:
        goal=Goal(
            user_id=user_id,material_id=material.id,
            title=decision["goal_title"],description="根据已确认的学习方案建立。",
            status="active",target_level="80%",
        )
        db.add(goal)
        await db.flush()
        await record_learning_event(
            db,user_id,"goal.created",source="plan_proposals",
            payload={"title":goal.title,"deadline":params["deadline"]},
            material_id=material.id,goal_id=int(goal.id),
            dedupe_key=f"goal.created:{goal.id}",
        )
    goal.plan_weekdays=",".join(str(day) for day in params["weekdays"])
    goal.plan_per_session=int(params["per_session"])
    goal.plan_start_date=date.fromisoformat(params["start_date"])
    goal.plan_study_days_per_week=len(params["weekdays"])
    goal.plan_total_days=int(preview["sessions"])
    result_tasks=[]
    for row_task in preview["tasks"]:
        task=Task(
            goal_id=goal.id, chapter_id=int(row_task["chapter_id"]),
            title=row_task["title"],task_type="learn",
            planned_date=date.fromisoformat(row_task["planned_date"]),
            status="pending",
        )
        db.add(task)
        await db.flush()
        result_tasks.append({
            "id":int(task.id),"title":task.title,
            "chapter_id":int(task.chapter_id),
            "goal_id":int(goal.id),
            "task_type":task.task_type,
            "status":task.status,
            "planned_date":task.planned_date.isoformat(),
        })
        await record_learning_event(
            db,user_id,"task.created",source="plan_proposals",
            payload={"title":task.title,"planned_date":task.planned_date.isoformat()},
            material_id=material.id,goal_id=goal.id,task_id=task.id,
            chapter_id=task.chapter_id,dedupe_key=f"task.created:{task.id}",
        )
    goal_record={
        "id":int(goal.id),"title":goal.title,
        "material_id":material.id,"status":goal.status,
    }
    result={
        "status":"confirmed","proposal_id":row.id,
        "goal":goal_record,
        "tasks":result_tasks,
        "goal_id":goal.id,"task_ids":[task["id"] for task in result_tasks],
        "first_task":result_tasks[0] if result_tasks else None,
    }
    row.status="confirmed"
    row.result=result
    row.decided_at=utc_now_db()
    # Other pending plans derived from the same material/goal cannot be confirmed
    # after this complete Task batch is created.
    scope_filter = (
        StudyPlanProposal.material_id == row.material_id
        if row.material_id is not None
        else StudyPlanProposal.goal_id == row.goal_id
    )
    others=(await db.scalars(select(StudyPlanProposal).where(
        StudyPlanProposal.user_id==user_id,
        scope_filter,
        StudyPlanProposal.status=="pending",
        StudyPlanProposal.id!=row.id,
    ))).all()
    for other in others:
        other.status="superseded"
    await db.flush()
    return result

async def dismiss_plan(db: AsyncSession, user_id: int, proposal_id: int) -> dict:
    """Explicitly discard a draft. Leaving a modal never calls this method."""
    await lock_user_mutation(db, user_id)
    row = await _owned_proposal(db, user_id, proposal_id)
    if row.status == 'dismissed':
        return proposal_dict(row)
    if row.status != 'pending' or row.expires_at < utc_now_db():
        raise PlanConflict('PROPOSAL_NOT_PENDING', f"方案状态为 {proposal_dict(row)['status']}")
    row.status = 'dismissed'
    row.decided_at = utc_now_db()
    await db.flush()
    return proposal_dict(row)


async def create_goal_plan_proposal(
    db: AsyncSession, user_id: int, goal_id: int,
) -> tuple[str, StudyPlanProposal | None, dict | None]:
    """D1 draft for an EXISTING active material-bound goal.

    Unlike the legacy /goals/{id}/plan, this never updates the goal, plan
    cadence or tasks. A confirmed preview is the only write boundary.
    """
    await lock_user_mutation(db, user_id)
    goal = await db.scalar(select(Goal).where(
        Goal.id == int(goal_id), Goal.user_id == int(user_id),
        Goal.status == 'active',
    ))
    if goal is None:
        raise HTTPException(404, '目标不存在或不可用')
    if goal.material_id is None and not goal.folder_path:
        raise HTTPException(422, '没有绑定资料或文件夹的目标请手动添加任务')
    if goal.material_id is not None:
        material, chapters = await _load_source(db, user_id, int(goal.material_id))
        source_hash = _content_revision(material)
        proposal_material_id: int | None = int(material.id)
    else:
        material, chapters, source_hash = await _load_folder_goal_source(db, user_id, goal)
        proposal_material_id = None
    if not chapters:
        return 'no_chapters', None, None
    previous = (await db.scalars(select(Task).where(
        Task.goal_id == goal.id,
    ).order_by(Task.planned_date, Task.id))).all()
    planned = {int(task.chapter_id) for task in previous if task.chapter_id}
    unplanned = [ch for ch in chapters if int(ch.id) not in planned]
    next_task = next(({'id': int(task.id), 'title': task.title,
                       'planned_date': task.planned_date.isoformat()
                       if task.planned_date else None}
                      for task in previous if task.status != 'completed'), None)
    if not unplanned:
        return 'already_planned', None, {'goal_id':goal.id,'next_task': next_task}
    today = await user_today(db, int(user_id))
    locale = await db.scalar(select(User.locale).where(User.id == int(user_id))) or 'zh-CN'
    try:
        options = default_options(unplanned, today, locale=locale)
    except PlanBuildError as exc:
        raise HTTPException(422, str(exc)) from exc
    payload = _proposal_payload(material, unplanned, options, goal)
    payload['goal_title'] = goal.title
    revision = chapter_snapshot(chapters)
    pending = await db.scalar(select(StudyPlanProposal).where(
        StudyPlanProposal.user_id == int(user_id),
        StudyPlanProposal.goal_id == int(goal_id),
        StudyPlanProposal.source == 'goal_replan',
        StudyPlanProposal.status == 'pending',
    ).order_by(StudyPlanProposal.id.desc()))
    if pending is not None and pending.expires_at < utc_now_db():
        pending.status = 'expired'
        pending = None
        await db.flush()
    if pending is not None:
        if (pending.goal_sync_version != goal.sync_version
                or pending.outline_revision != revision
                or pending.material_content_hash != source_hash
                or [item['id'] for item in pending.payload.get('chapters', [])]
                    != [int(ch.id) for ch in unplanned]):
            pending.payload = payload
            pending.material_id = proposal_material_id
            pending.revision += 1
            pending.decision = None
            pending.preview_hash = None
            pending.outline_revision = revision
            pending.material_content_hash = source_hash
            pending.goal_sync_version = goal.sync_version
            await db.flush()
        return 'pending', pending, None
    row = StudyPlanProposal(
        user_id=int(user_id), source='goal_replan',
        material_id=proposal_material_id, goal_id=int(goal.id),
        revision=1, status='pending', payload=payload,
        material_content_hash=source_hash, outline_revision=revision,
        goal_sync_version=goal.sync_version,
        created_at=utc_now_db(), expires_at=utc_now_db() + timedelta(days=7),
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return 'pending', row, None
