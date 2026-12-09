"""Today cockpit primary-action arbitration route."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.services.today_primary_action_service import resolve_today_primary_action

router = APIRouter()


@router.get("/primary-action")
async def get_today_primary_action(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """按「到期脉络变式复测 > 继续上次未完章节 > 开始 AI 路线下一节」返回唯一主行动与自动交接语。"""
    return await resolve_today_primary_action(db, int(current_user.id))
