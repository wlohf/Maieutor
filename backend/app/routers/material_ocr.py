"""Scanned PDF OCR status, lazy start, and cancellation endpoints."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.services.pdf_ocr_service import (
    cancel_ocr_job,
    get_ocr_status,
    start_material_ocr,
)

router = APIRouter()


class MaterialOcrStartRequest(BaseModel):
    scope: Literal["full", "chapter", "toc", "pages"] = "full"
    chapter_id: Optional[int] = Field(default=None, ge=1)
    start_page: Optional[int] = Field(default=None, ge=1)
    end_page: Optional[int] = Field(default=None, ge=1)


@router.get("/{material_id}/ocr/status")
async def get_material_ocr_status(
    material_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """查询扫描 PDF 的 OCR 状态、已缓存页码以及运行中/最近任务进度。"""
    return await get_ocr_status(db, int(current_user.id), int(material_id))


@router.post("/{material_id}/ocr/start")
async def start_material_ocr_endpoint(
    material_id: int,
    body: MaterialOcrStartRequest = MaterialOcrStartRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """启动（或幂等返回）扫描 PDF 的视觉 OCR 识别任务。"""
    job = await start_material_ocr(
        db,
        int(current_user.id),
        int(material_id),
        scope=body.scope,
        chapter_id=body.chapter_id,
        start_page=body.start_page,
        end_page=body.end_page,
        run_inline=False,
    )
    status = await get_ocr_status(db, int(current_user.id), int(material_id))
    return {"ok": True, "job": job, "status": status}


@router.post("/{material_id}/ocr/jobs/{job_id}/cancel")
async def cancel_material_ocr_job_endpoint(
    material_id: int,
    job_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """安全取消运行中的 OCR 任务，已识别页面的永久缓存不会被清除。"""
    return await cancel_ocr_job(db, int(current_user.id), int(material_id), job_id)
