"""REST API for Layer-2 Evolving Anchor Cases (with read-only Layer-3 mastery projection)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.anchor_case import AnchorCase
from app.models.user import User
from app.services.anchor_case_service import (
    confirm_anchor_case_revision,
    create_anchor_case,
    discard_anchor_case_revision,
    evolve_anchor_case,
    get_anchor_case_by_goal_with_meta,
    project_anchor_case,
    update_anchor_case_direct,
)

router = APIRouter()


class AnchorCaseCreateBody(BaseModel):
    owner_type: Literal["goal", "project", "material"] = "goal"
    owner_id: int = Field(gt=0)
    title: Optional[str] = Field(default=None, max_length=200)
    goal_summary: Optional[str] = Field(default=None, max_length=1000)
    anchor_mode: Optional[Literal["evolving_system", "problem_chain", "recurring_scenario", "framework_only"]] = None
    origin: Literal["pedagogical_sandbox", "user_real_project"] = "pedagogical_sandbox"
    blueprint: Optional[dict[str, Any]] = None


class AnchorCaseUpdateBody(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    goal_summary: Optional[str] = Field(default=None, max_length=1000)
    anchor_mode: Optional[Literal["evolving_system", "problem_chain", "recurring_scenario", "framework_only"]] = None
    origin: Optional[Literal["pedagogical_sandbox", "user_real_project"]] = None
    status: Optional[Literal["active", "paused", "archived"]] = None
    blueprint: Optional[dict[str, Any]] = None
    expected_revision: Optional[int] = Field(default=None, ge=1)


class AnchorCaseEvolveBody(BaseModel):
    change_kind: Literal["evolve", "refactor", "no_case_change", "manual_edit"] = "evolve"
    trigger_problem: str = Field(default="", max_length=600)
    module_updates: Optional[list[dict[str, Any]]] = None
    open_tensions: Optional[list[str]] = None
    refactored_decisions: Optional[list[dict[str, Any]]] = None
    user_summary: str = Field(default="", max_length=800)
    expected_revision: Optional[int] = Field(default=None, ge=1)
    idempotency_key: Optional[str] = Field(default=None, max_length=120)
    linked_chapter_id: Optional[int] = Field(default=None, gt=0)
    linked_conversation_id: Optional[int] = Field(default=None, gt=0)


class AnchorCaseConfirmBody(BaseModel):
    user_summary: Optional[str] = Field(default=None, max_length=800)


@router.get("")
async def list_anchor_cases(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = list(
        (
            await db.scalars(
                select(AnchorCase)
                .where(AnchorCase.user_id == int(current_user.id), AnchorCase.status != "archived")
                .order_by(desc(AnchorCase.updated_at), desc(AnchorCase.id))
                .limit(20)
            )
        ).all()
    )
    return [await project_anchor_case(db, int(current_user.id), row, include_history=False) for row in rows]


@router.get("/by-goal/{goal_id}")
async def get_goal_anchor_case(
    goal_id: int,
    include_history: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    view, created_now = await get_anchor_case_by_goal_with_meta(
        db,
        user_id=int(current_user.id),
        goal_id=goal_id,
        include_history=include_history,
        auto_ensure=True,
    )
    if created_now:
        await db.commit()
    return {"case": view}


@router.post("")
async def create_goal_anchor_case(
    body: AnchorCaseCreateBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    view = await create_anchor_case(
        db,
        user_id=int(current_user.id),
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        title=body.title,
        goal_summary=body.goal_summary,
        anchor_mode=body.anchor_mode,
        origin=body.origin,
        blueprint=body.blueprint,
    )
    await db.commit()
    return view


@router.put("/{case_id}")
async def update_anchor_case(
    case_id: int,
    body: AnchorCaseUpdateBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    view = await update_anchor_case_direct(
        db,
        user_id=int(current_user.id),
        case_id=case_id,
        title=body.title,
        goal_summary=body.goal_summary,
        anchor_mode=body.anchor_mode,
        origin=body.origin,
        status=body.status,
        blueprint=body.blueprint,
        expected_revision=body.expected_revision,
    )
    await db.commit()
    return view


@router.post("/{case_id}/revisions")
async def create_anchor_case_revision(
    case_id: int,
    body: AnchorCaseEvolveBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    res = await evolve_anchor_case(
        db,
        user_id=int(current_user.id),
        case_id=case_id,
        change_kind=body.change_kind,
        trigger_problem=body.trigger_problem,
        module_updates=body.module_updates,
        open_tensions=body.open_tensions,
        refactored_decisions=body.refactored_decisions,
        user_summary=body.user_summary,
        source="user",
        expected_revision=body.expected_revision,
        idempotency_key=body.idempotency_key,
        linked_chapter_id=body.linked_chapter_id,
        linked_conversation_id=body.linked_conversation_id,
    )
    await db.commit()
    return res


@router.post("/{case_id}/revisions/{revision_id}/confirm")
async def confirm_revision_endpoint(
    case_id: int,
    revision_id: int,
    body: AnchorCaseConfirmBody | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    view = await confirm_anchor_case_revision(
        db,
        user_id=int(current_user.id),
        case_id=case_id,
        revision_id=revision_id,
        user_summary=body.user_summary if body else None,
    )
    await db.commit()
    return view


@router.post("/{case_id}/revisions/{revision_id}/discard")
async def discard_revision_endpoint(
    case_id: int,
    revision_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    view = await discard_anchor_case_revision(
        db,
        user_id=int(current_user.id),
        case_id=case_id,
        revision_id=revision_id,
    )
    await db.commit()
    return view


@router.get("/{case_id}")
async def get_anchor_case_detail(
    case_id: int,
    include_history: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(current_user.id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")
    return await project_anchor_case(db, int(current_user.id), case, include_history=include_history)
