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
    """将教练的统一学习焦点映射为今日主行动。"""
    return await resolve_today_primary_action(db, int(current_user.id))
