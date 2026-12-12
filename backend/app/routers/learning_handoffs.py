"""Explicit daily handoffs for the website. Previewing a draft never saves it."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.learning_handoff import HandoffNextStep, HandoffSave
from app.services.handoff_refinement import change_next_step
from app.services.learning_handoff_service import (
    HandoffError,
    draft_handoff,
    get_or_generate_auto_daily_handoff,
    read_handoff,
    save_handoff,
)

router = APIRouter()


@router.post("/handoffs/wakeup")
async def wakeup(reason: Literal["resume", "online", "visible", "ready"] = "resume",
                 user: User = Depends(get_current_user)):
    """Only signal the local retry consumer. Never start a scan, writer or provider here."""
    from app.services.coach_idle_digest_worker import get_active_idle_digest_worker
    from app.services.handoff_refinement import notify_handoff_wakeup

    worker = get_active_idle_digest_worker()
    return {"signalled": bool(worker and worker.retry_only and notify_handoff_wakeup(reason))}


async def _with_next_action(db, uid, result, goal_id=None):
    if result.get("handoff"):
        from app.services.learning_focus_service import resolve_learning_focus
        focus = await resolve_learning_focus(db, uid, goal_id=goal_id, action_only=True)
        action = focus["primary_focus"]
        result.update(continue_route=action["route"], action_id=action["action_id"],
                      action_label=action["label"] if action["kind"] != "resume_handoff" else None)
    return result


@router.get("/handoffs/auto")
async def auto_daily(
    response: Response,
    refresh: bool = Query(False),
    goal_id: int | None = Query(None, ge=1),
    zone: str | None = Header(None, alias="X-Mnemox-Time-Zone"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await get_or_generate_auto_daily_handoff(
            db,
            user.id,
            goal_id=goal_id,
            timezone=zone,
            allow_llm=refresh,
            force=refresh,
        )
        await db.commit()
        return await _with_next_action(db, user.id, result, goal_id)
    except HandoffError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/handoffs/next-step")
async def edit_next_step(data: HandoffNextStep, response: Response,
                         zone: str | None = Header(None, alias="X-Mnemox-Time-Zone"),
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    try:
        result = await change_next_step(db, user.id, data, timezone=zone)
        await db.commit()
        return await _with_next_action(db, user.id, result, result.get("goal_id"))
    except HandoffError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/handoffs")
async def latest(response: Response, goal_id: int | None = Query(None, ge=1), study_date: date | None = None,
                 zone: str | None = Header(None, alias="X-Mnemox-Time-Zone"),
                 user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await read_handoff(db, user.id, goal_id, study_date, timezone=zone)
    except HandoffError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/handoffs/draft")
async def preview(response: Response, goal_id: int = Query(ge=1),
                  zone: str | None = Header(None, alias="X-Mnemox-Time-Zone"),
                  user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await draft_handoff(db, user.id, goal_id, zone)
    except HandoffError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/handoffs")
async def save(data: HandoffSave, response: Response,
               zone: str | None = Header(None, alias="X-Mnemox-Time-Zone"),
               user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if zone and data.time_zone is None:
        data = data.model_copy(update={"time_zone": zone})
    try:
        result = await save_handoff(db, user.id, data)
        await db.commit()
        return result
    except HandoffError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
