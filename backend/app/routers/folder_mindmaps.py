"""Folder-level multi-document mindmap and material doc_role endpoints."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.material import FolderMindmap, Material
from app.models.user import User
from app.services.folder_mindmap_service import (
    export_folder_mindmap_to_note,
    get_folder_mindmap,
    reorganize_folder_mindmap_with_ai,
    update_folder_mindmap,
)
from app.utils.ownership import get_owned_row
from app.utils.utc import utc_now_db

router = APIRouter()


class UpdateDocRoleBody(BaseModel):
    doc_role: Literal["textbook", "notes", "exam", "reference"]


class UpdateFolderMindmapBody(BaseModel):
    folder_path: Optional[str] = Field(default=None, max_length=300)
    folder: Optional[str] = Field(default=None, max_length=300)
    included_material_ids: Optional[list[int]] = None
    excluded_material_ids: Optional[list[int]] = None
    mindmap_source: Optional[str] = Field(default=None, max_length=60000)
    reset_to_merged: bool = False


class FolderMindmapActionBody(BaseModel):
    folder_path: Optional[str] = Field(default=None, max_length=300)
    folder: Optional[str] = Field(default=None, max_length=300)


class ExportFolderMindmapNoteBody(FolderMindmapActionBody):
    title: Optional[str] = Field(default=None, max_length=200)


def _resolve_folder_arg(
    body_folder_path: Optional[str],
    body_folder: Optional[str],
    query_folder: Optional[str],
) -> str:
    resolved = (body_folder_path or body_folder or query_folder or "").strip()
    if not resolved:
        raise HTTPException(status_code=400, detail="folder is required")
    return resolved


@router.get("/folders/mindmap")
async def get_folder_mindmap_endpoint(
    folder: str = Query(..., min_length=1, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the multi-document mindmap and smart inclusion list for a virtual folder."""
    return await get_folder_mindmap(db, int(current_user.id), folder)


@router.put("/folders/mindmap")
async def update_folder_mindmap_endpoint(
    body: UpdateFolderMindmapBody = Body(default_factory=UpdateFolderMindmapBody),
    folder: Optional[str] = Query(default=None, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update folder mindmap file scope overrides or save/reset custom Mermaid source."""
    resolved_folder = _resolve_folder_arg(body.folder_path, body.folder, folder)
    return await update_folder_mindmap(
        db,
        int(current_user.id),
        folder_path=resolved_folder,
        included_material_ids=body.included_material_ids,
        excluded_material_ids=body.excluded_material_ids,
        mindmap_source=body.mindmap_source,
        reset_to_merged=body.reset_to_merged,
    )


@router.post("/folders/mindmap/reorganize")
async def reorganize_folder_mindmap_endpoint(
    body: Optional[FolderMindmapActionBody] = Body(default=None),
    folder: Optional[str] = Query(default=None, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Use AI to thematically reorganize included folder files into a cohesive mindmap."""
    resolved_folder = _resolve_folder_arg(
        body.folder_path if body else None,
        body.folder if body else None,
        folder,
    )
    return await reorganize_folder_mindmap_with_ai(db, int(current_user.id), resolved_folder)


@router.post("/folders/mindmap/export-note")
async def export_folder_mindmap_to_note_endpoint(
    body: Optional[ExportFolderMindmapNoteBody] = Body(default=None),
    folder: Optional[str] = Query(default=None, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export the folder's multi-document mindmap to an editable Note."""
    resolved_folder = _resolve_folder_arg(
        body.folder_path if body else None,
        body.folder if body else None,
        folder,
    )
    return await export_folder_mindmap_to_note(
        db,
        int(current_user.id),
        resolved_folder,
        title=body.title if body else None,
    )


@router.patch("/{material_id}/doc-role")
async def update_material_doc_role_endpoint(
    material_id: int,
    body: UpdateDocRoleBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Manually override a material's study role (textbook / notes / exam / reference)."""
    material = await get_owned_row(
        db,
        Material,
        material_id,
        int(current_user.id),
        not_found_detail="资料不存在",
    )
    material.doc_role = body.doc_role
    material.doc_role_source = "manual"
    material.updated_at = utc_now_db()
    # Clear stale explicit include/exclude overrides for this material in folder mindmaps
    # so changing e.g. exam -> textbook or textbook -> exam takes effect immediately.
    mid = int(material.id)
    folder_rows = (
        await db.execute(select(FolderMindmap).where(FolderMindmap.user_id == int(current_user.id)))
    ).scalars().all()
    for fm in folder_rows:
        inc = list(fm.included_material_ids or [])
        exc = list(fm.excluded_material_ids or [])
        changed = False
        if mid in inc:
            fm.included_material_ids = [x for x in inc if x != mid]
            changed = True
        if mid in exc:
            fm.excluded_material_ids = [x for x in exc if x != mid]
            changed = True
        if changed:
            fm.updated_at = utc_now_db()
    await db.commit()
    return {
        "ok": True,
        "id": int(material.id),
        "doc_role": material.doc_role,
        "doc_role_source": "manual",
    }
