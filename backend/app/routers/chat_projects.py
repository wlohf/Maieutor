"""对话项目管理路由"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc
from pydantic import BaseModel, Field
from typing import Optional, List

from app.utils.utc import to_utc_iso
from app.database import get_db
from app.models.chat import ChatProject, ChatProjectFolder, ChatProjectMaterial, ChatConversation
from app.models.material import Material
from app.services.project_folder_service import (
    assign_folder_once_to_project,
    get_project_folder_map,
    list_user_folders,
    normalize_folder_path,
    rename_bound_folder_paths,
    sync_project_folders,
)
from app.auth import get_current_user
from app.i18n import t, user_locale
from app.models.user import User

router = APIRouter()


async def _ensure_user_material(db: AsyncSession, material_id: int, user_id: int) -> None:
    result = await db.execute(
        select(Material.id).where(Material.id == material_id, Material.user_id == user_id)
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="资料不存在")


async def _ensure_user_materials(db: AsyncSession, material_ids: List[int], user_id: int) -> None:
    unique_ids = {mid for mid in material_ids if mid is not None}
    if not unique_ids:
        return
    result = await db.execute(
        select(Material.id).where(Material.id.in_(unique_ids), Material.user_id == user_id)
    )
    found_ids = {row[0] for row in result.all()}
    if found_ids != unique_ids:
        raise HTTPException(status_code=404, detail="资料不存在")


# Project membership lives only in SQL: retrieval resolves a project to its
# material IDs before querying vectors, so association changes never re-embed.


# ---- Schemas ----

class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    default_instructions: Optional[str] = Field(None, max_length=2000)
    color: Optional[str] = "#1890ff"


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    default_instructions: Optional[str] = Field(None, max_length=2000)
    color: Optional[str] = None
    is_archived: Optional[bool] = None


class MaterialAssociate(BaseModel):
    material_id: int


class MaterialBatchUpdate(BaseModel):
    add_material_ids: List[int] = []
    remove_material_ids: List[int] = []


class MaterialArchiveResponse(BaseModel):
    project_id: int
    project_name: str
    added_count: int
    total_unassigned: int


class ProjectFoldersUpdate(BaseModel):
    folder_paths: Optional[List[str]] = None
    add_folders: Optional[List[str]] = None
    remove_folders: Optional[List[str]] = None
    detach_removed_materials: bool = False


class ProjectFolderAssignOnce(BaseModel):
    folder_path: str = Field(..., min_length=1, max_length=400)
    include_subfolders: bool = True


class ProjectFolderRenameBody(BaseModel):
    old_folder: str = Field(..., min_length=1, max_length=400)
    new_folder: str = Field(..., min_length=1, max_length=400)


# ---- Endpoints ----

@router.get("")
async def list_projects(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出所有项目"""
    # Single query with conversation count via outerjoin + group_by
    from sqlalchemy import literal_column
    stmt = (
        select(
            ChatProject,
            func.count(ChatConversation.id).label("conv_count"),
        )
        .outerjoin(
            ChatConversation,
            (ChatConversation.project_id == ChatProject.id)
            & (ChatConversation.user_id == current_user.id)
            & ChatConversation.is_archived.is_(False),
        )
        .where(
            ChatProject.is_archived == False,
            ChatProject.user_id == current_user.id,
        )
        .group_by(ChatProject.id)
        .order_by(desc(ChatProject.updated_at))
    )
    result = await db.execute(stmt)
    rows = result.all()
    project_ids = [int(row[0].id) for row in rows]
    folder_map = await get_project_folder_map(db, int(current_user.id), project_ids)

    out = []
    for row in rows:
        p = row[0]
        conv_count = row[1] or 0
        out.append({
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "default_instructions": p.default_instructions,
            "color": p.color,
            "is_archived": p.is_archived,
            "conversation_count": conv_count,
            "folder_paths": folder_map.get(int(p.id), []),
            "created_at": to_utc_iso(p.created_at) if p.created_at else "",
            "updated_at": to_utc_iso(p.updated_at) if p.updated_at else "",
        })

    return out


@router.get("/folders")
async def list_project_folders(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出资料库中所有虚拟文件夹及其动态绑定的项目 ID 列表。"""
    return await list_user_folders(db, int(current_user.id))


@router.post("/folders/rename")
async def rename_project_bound_folders(
    body: ProjectFolderRenameBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """文件夹重命名或移动后同步更新项目动态文件夹绑定路径。"""
    updated = await rename_bound_folder_paths(
        db,
        user_id=int(current_user.id),
        old_folder=body.old_folder,
        new_folder=body.new_folder,
    )
    return {"ok": True, "updated": updated}


@router.post("/materials/archive-unassigned", response_model=MaterialArchiveResponse)
async def archive_unassigned_materials(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """将未归属任何项目的资料批量归档到默认项目（未分类）。"""
    # Ensure default project exists
    result = await db.execute(
        select(ChatProject).where(
            ChatProject.user_id == current_user.id,
            ChatProject.name.in_(("未分类", "Uncategorized")),
            ChatProject.is_archived == False,
        )
    )
    project = result.scalar_one_or_none()
    if not project:
        locale = await user_locale(db, current_user.id)
        project = ChatProject(
            user_id=current_user.id,
            name=t("未分类", locale),
            description=t("系统默认分类", locale),
            color="#bfbfbf",
        )
        db.add(project)
        await db.flush()
        await db.refresh(project)

    # All materials for current user
    mat_result = await db.execute(
        select(Material.id).where(Material.user_id == current_user.id)
    )
    all_material_ids = [row[0] for row in mat_result.all()]
    if not all_material_ids:
        return {
            "project_id": project.id,
            "project_name": project.name,
            "added_count": 0,
            "total_unassigned": 0,
        }

    # All material ids already associated to any project of current user
    assoc_result = await db.execute(
        select(ChatProjectMaterial.material_id)
        .join(ChatProject, ChatProjectMaterial.project_id == ChatProject.id)
        .where(ChatProject.user_id == current_user.id)
    )
    assigned_ids = {row[0] for row in assoc_result.all()}

    unassigned_ids = [mid for mid in all_material_ids if mid not in assigned_ids]
    if not unassigned_ids:
        return {
            "project_id": project.id,
            "project_name": project.name,
            "added_count": 0,
            "total_unassigned": 0,
        }

    for mid in unassigned_ids:
        db.add(ChatProjectMaterial(project_id=project.id, material_id=mid))
    await db.flush()

    return {
        "project_id": project.id,
        "project_name": project.name,
        "added_count": len(unassigned_ids),
        "total_unassigned": len(unassigned_ids),
    }


@router.post("")
async def create_project(
    body: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建项目"""
    project = ChatProject(
        user_id=current_user.id,
        name=body.name,
        description=body.description,
        default_instructions=body.default_instructions,
        color=body.color or "#1890ff",
    )
    db.add(project)
    await db.flush()
    await db.refresh(project)
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "default_instructions": project.default_instructions,
        "color": project.color,
        "is_archived": project.is_archived,
        "conversation_count": 0,
        "created_at": to_utc_iso(project.created_at) if project.created_at else "",
        "updated_at": to_utc_iso(project.updated_at) if project.updated_at else "",
    }


@router.get("/{project_id}")
async def get_project(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取项目详情"""
    result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    count_result = await db.execute(
        select(func.count(ChatConversation.id)).where(
            ChatConversation.project_id == project.id,
            ChatConversation.user_id == current_user.id,
        )
    )
    conv_count = count_result.scalar() or 0

    # 获取关联的资料 ID
    mat_result = await db.execute(
        select(ChatProjectMaterial.material_id)
        .join(Material, ChatProjectMaterial.material_id == Material.id)
        .where(
            ChatProjectMaterial.project_id == project.id,
            Material.user_id == current_user.id,
        )
    )
    material_ids = [row[0] for row in mat_result.all()]
    folder_map = await get_project_folder_map(db, int(current_user.id), [int(project.id)])

    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "default_instructions": project.default_instructions,
        "color": project.color,
        "is_archived": project.is_archived,
        "conversation_count": conv_count,
        "material_ids": material_ids,
        "folder_paths": folder_map.get(int(project.id), []),
        "created_at": to_utc_iso(project.created_at) if project.created_at else "",
        "updated_at": to_utc_iso(project.updated_at) if project.updated_at else "",
    }


@router.put("/{project_id}")
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """更新项目"""
    result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    if body.name is not None:
        project.name = body.name
    if body.description is not None:
        project.description = body.description
    if body.default_instructions is not None:
        project.default_instructions = body.default_instructions
    if body.color is not None:
        project.color = body.color
    if body.is_archived is not None:
        project.is_archived = body.is_archived

    await db.flush()
    await db.refresh(project)
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "default_instructions": project.default_instructions,
        "color": project.color,
        "is_archived": project.is_archived,
        "created_at": to_utc_iso(project.created_at) if project.created_at else "",
        "updated_at": to_utc_iso(project.updated_at) if project.updated_at else "",
    }


@router.delete("/{project_id}")
async def delete_project(
    project_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """删除项目（对话变为无项目）"""
    result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    # 将该项目下的对话设为无项目
    conv_result = await db.execute(
        select(ChatConversation).where(
            ChatConversation.project_id == project_id,
            ChatConversation.user_id == current_user.id,
        )
    )
    for conv in conv_result.scalars().all():
        conv.project_id = None

    await db.delete(project)
    return {"ok": True}


@router.post("/{project_id}/materials")
async def add_material(
    project_id: int,
    body: MaterialAssociate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """关联资料到项目"""
    # 检查项目存在且属于当前用户
    result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="项目不存在")

    await _ensure_user_material(db, body.material_id, current_user.id)

    # 检查是否已关联
    existing = await db.execute(
        select(ChatProjectMaterial).where(
            ChatProjectMaterial.project_id == project_id,
            ChatProjectMaterial.material_id == body.material_id,
        )
    )
    if existing.scalar_one_or_none():
        return {"ok": True, "message": "已关联"}

    assoc = ChatProjectMaterial(project_id=project_id, material_id=body.material_id)
    db.add(assoc)
    await db.flush()
    return {"ok": True}


@router.delete("/{project_id}/materials/{material_id}")
async def remove_material(
    project_id: int,
    material_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """移除项目的资料关联"""
    # Verify project and material belong to current user
    proj_result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    if not proj_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="项目不存在")
    await _ensure_user_material(db, material_id, current_user.id)

    material_result = await db.execute(
        select(Material).where(Material.id == material_id, Material.user_id == current_user.id)
    )
    if not material_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="资料不存在")

    result = await db.execute(
        select(ChatProjectMaterial).where(
            ChatProjectMaterial.project_id == project_id,
            ChatProjectMaterial.material_id == material_id,
        )
    )
    assoc = result.scalar_one_or_none()
    if not assoc:
        raise HTTPException(status_code=404, detail="关联不存在")

    await db.delete(assoc)
    await db.flush()
    return {"ok": True}


@router.put("/{project_id}/materials")
async def batch_update_materials(
    project_id: int,
    body: MaterialBatchUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """批量更新项目资料关联"""
    # 验证项目归属
    result = await db.execute(
        select(ChatProject).where(
            ChatProject.id == project_id,
            ChatProject.user_id == current_user.id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="项目不存在")

    await _ensure_user_materials(
        db,
        body.add_material_ids + body.remove_material_ids,
        current_user.id,
    )

    added = 0
    removed = 0

    # 移除关联
    if body.remove_material_ids:
        for mid in body.remove_material_ids:
            result = await db.execute(
                select(ChatProjectMaterial).where(
                    ChatProjectMaterial.project_id == project_id,
                    ChatProjectMaterial.material_id == mid,
                )
            )
            assoc = result.scalar_one_or_none()
            if assoc:
                await db.delete(assoc)
                removed += 1

    # 添加关联（跳过已存在）
    if body.add_material_ids:
        for mid in body.add_material_ids:
            existing = await db.execute(
                select(ChatProjectMaterial).where(
                    ChatProjectMaterial.project_id == project_id,
                    ChatProjectMaterial.material_id == mid,
                )
            )
            if not existing.scalar_one_or_none():
                db.add(ChatProjectMaterial(project_id=project_id, material_id=mid))
                added += 1

    await db.flush()
    return {
        "ok": True,
        "added": added,
        "removed": removed,
    }


@router.put("/{project_id}/folders")
async def update_project_folders(
    project_id: int,
    body: ProjectFoldersUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """动态绑定或解绑项目关联文件夹（支持单个/多个文件夹；立即同步现有资料，且后续新增/移入自动归入）。"""
    proj_result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    if not proj_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="项目不存在")

    res = await sync_project_folders(
        db,
        user_id=int(current_user.id),
        project_id=int(project_id),
        folder_paths=body.folder_paths,
        add_folders=body.add_folders,
        remove_folders=body.remove_folders,
        detach_removed_materials=bool(body.detach_removed_materials),
    )
    return {"ok": True, **res}


@router.post("/{project_id}/folders/assign-once")
async def assign_folder_once(
    project_id: int,
    body: ProjectFolderAssignOnce,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """仅一次性将某文件夹下当前全部资料加入项目，不开启后续新增自动同步。"""
    proj_result = await db.execute(
        select(ChatProject).where(ChatProject.id == project_id, ChatProject.user_id == current_user.id)
    )
    if not proj_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="项目不存在")

    clean = normalize_folder_path(body.folder_path)
    if not clean:
        raise HTTPException(status_code=400, detail="文件夹路径不能为空")

    res = await assign_folder_once_to_project(
        db,
        user_id=int(current_user.id),
        project_id=int(project_id),
        folder_path=clean,
        include_subfolders=bool(body.include_subfolders),
    )
    return {"ok": True, **res}
