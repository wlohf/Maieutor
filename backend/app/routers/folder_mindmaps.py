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
from app.services.material_sort_service import (
    get_material_sort_preferences,
    remap_material_sort_preferences,
    update_material_sort_preference,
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
    expected_updated_at: Optional[str] = Field(default=None, max_length=80)


class FolderMindmapActionBody(BaseModel):
    folder_path: Optional[str] = Field(default=None, max_length=300)
    folder: Optional[str] = Field(default=None, max_length=300)


class ExportFolderMindmapNoteBody(FolderMindmapActionBody):
    title: Optional[str] = Field(default=None, max_length=200)


class MaterialSortPreferencesResponse(BaseModel):
    default_sort: str
    folder_sorts: dict[str, str] = Field(default_factory=dict)


class UpdateMaterialSortPreferenceBody(BaseModel):
    folder_path: Optional[str] = Field(default="", max_length=300)
    sort_mode: Optional[
        Literal[
            "name_asc",
            "name_desc",
            "updated_desc",
            "updated_asc",
            "created_desc",
            "created_asc",
            "inherit",
        ]
    ] = None


class RemapMaterialSortPreferencesBody(BaseModel):
    old_path: str = Field(..., min_length=1, max_length=300)
    new_path: Optional[str] = Field(default=None, max_length=300)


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
        expected_updated_at=body.expected_updated_at,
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


@router.get("/folders/distillation")
async def get_folder_distillation_endpoint(
    folder: str = Query(..., min_length=1, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return cross-document distillation progress and synthesized folder cognitive skeleton."""
    from app.services.folder_distillation_service import get_folder_distillation_overview
    return await get_folder_distillation_overview(db, int(current_user.id), folder)


@router.post("/folders/distillation/trigger")
async def trigger_folder_distillation_endpoint(
    body: Optional[FolderMindmapActionBody] = Body(default=None),
    folder: Optional[str] = Query(default=None, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Queue un-distilled member materials inside a folder and trigger cross-doc synthesis."""
    from app.services.coach_idle_digest_worker import trigger_idle_digest_wakeup
    from app.services.folder_distillation_service import (
        get_folder_distillation_overview,
        queue_folder_distillation,
    )
    resolved_folder = _resolve_folder_arg(
        body.folder_path if body else None,
        body.folder if body else None,
        folder,
    )
    queued = await queue_folder_distillation(db, int(current_user.id), resolved_folder, force_retry=True)
    await db.commit()
    if queued > 0:
        trigger_idle_digest_wakeup("distill_folder_trigger")
    overview = await get_folder_distillation_overview(db, int(current_user.id), resolved_folder)
    return {**overview, "queued_count": queued}


@router.get("/folders/distillation/export-skill")
async def export_folder_distillation_skill_endpoint(
    folder: str = Query(..., min_length=1, max_length=300),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export folder-level cross-document cognitive skeleton as a portable SKILL.md."""
    import re
    from fastapi.responses import PlainTextResponse
    from app.services.coach_idle_digest_worker import trigger_idle_digest_wakeup
    from app.services.folder_distillation_service import (
        export_folder_distillation_skill_md,
        get_folder_distillation_overview,
        queue_folder_distillation,
    )
    overview = await get_folder_distillation_overview(db, int(current_user.id), folder)
    if not overview["ready"]:
        queued = await queue_folder_distillation(db, int(current_user.id), folder, force_retry=True)
        await db.commit()
        if queued > 0:
            trigger_idle_digest_wakeup("distill_folder_export")
        raise HTTPException(
            status_code=404,
            detail="已将该文件夹资料加入后台静默蒸馏队列，完成后即可导出合集 Skill，请稍后再试",
        )
    md = export_folder_distillation_skill_md(overview)
    slug = re.sub(r"[^a-z0-9-]+", "-", overview["folder_path"].lower()).strip("-")[:32] or "folder"
    return PlainTextResponse(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="folder-{slug}-SKILL.md"'},
    )


@router.get("/sort-preferences", response_model=MaterialSortPreferencesResponse)
async def get_material_sort_preferences_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the current user's global default and per-folder material sort preferences."""
    return await get_material_sort_preferences(db, int(current_user.id))


@router.put("/sort-preferences", response_model=MaterialSortPreferencesResponse)
async def update_material_sort_preference_endpoint(
    body: UpdateMaterialSortPreferenceBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update the global default sort or set/clear a per-folder sort override."""
    try:
        return await update_material_sort_preference(
            db,
            int(current_user.id),
            folder_path=body.folder_path,
            sort_mode=body.sort_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/sort-preferences/remap", response_model=MaterialSortPreferencesResponse)
async def remap_material_sort_preferences_endpoint(
    body: RemapMaterialSortPreferencesBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Migrate or clear folder sort preferences when a folder is renamed, moved, or deleted."""
    return await remap_material_sort_preferences(
        db,
        int(current_user.id),
        old_path=body.old_path,
        new_path=body.new_path,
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
    # A role change can remove an old opt-in, but never undo a manual exclusion.
    mid = int(material.id)
    folder_rows = (
        await db.execute(select(FolderMindmap).where(FolderMindmap.user_id == int(current_user.id)))
    ).scalars().all()
    for fm in folder_rows:
        inc = list(fm.included_material_ids or [])
        if mid in inc:
            fm.included_material_ids = [x for x in inc if x != mid]
            fm.updated_at = utc_now_db()
    await db.commit()
    return {
        "ok": True,
        "id": int(material.id),
        "doc_role": material.doc_role,
        "doc_role_source": "manual",
    }
