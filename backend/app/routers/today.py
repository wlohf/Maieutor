"""Today cockpit primary-action arbitration route."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.services.today_primary_action_service import resolve_today_primary_action
from app.services.learning_event_service import record_learning_event

router = APIRouter()


@router.get("/primary-action")
async def get_today_primary_action(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """将教练的统一学习焦点映射为今日主行动。"""
    return await resolve_today_primary_action(db, int(current_user.id))


class ActionStart(BaseModel):
    action_id: str = Field(pattern=r"^action-[0-9a-f]{20}$")
    request_id: UUID


@router.post("/primary-action/start")
async def start_action(data: ActionStart, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    """An explicit launch is not a completion. Never persist titles or answers."""
    uid = int(current_user.id)
    result = await resolve_today_primary_action(db, uid)
    meta = result["primary_action"]["meta"]
    if data.action_id != meta["action_id"]:
        return {"recorded": False}
    for key, kind in (("retest_id", "retest"), ("card_id", "anki_card"), ("review_id", "review_schedule"),
                      ("conversation_id", "conversation"), ("task_id", "task"), ("chapter_id", "chapter")):
        if key == "retest_id" and meta["reason_code"] != "take_retest":
            continue
        if meta.get(key):
            await record_learning_event(db, uid, "learning.action_started", source="today",
                payload={"target_type": kind, "target_id": meta[key], "action_id": data.action_id},
                dedupe_key=f"launch:{data.request_id}")
            return {"recorded": True}
    return {"recorded": False}
