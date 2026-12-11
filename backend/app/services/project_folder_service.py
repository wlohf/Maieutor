"""Folder-to-project material binding service (both one-time bulk add and dynamic auto-sync).

Virtual folders in Maieutor are slash-delimited prefixes on ``Material.title``
(e.g. ``深入理解agent/02-第02章-上下文工程``). When a project binds one or more
folder paths in ``chat_project_folders``:
  1. All currently matching user materials (including subfolders when enabled) are
     immediately linked into ``chat_project_materials``.
  2. Any future material created, uploaded, or renamed/moved into a matching folder
     is automatically linked into all projects bound to that folder (or its ancestors).
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatProject, ChatProjectFolder, ChatProjectMaterial
from app.models.material import Material


def normalize_folder_path(raw: str | None) -> str:
    """Normalize a virtual folder path (forward slashes, trimmed segments, no edge slashes)."""
    if not raw:
        return ""
    segments = [seg.strip() for seg in str(raw).replace("\\", "/").split("/") if seg.strip()]
    return "/".join(segments)[:400]


def extract_material_folder(title: str | None) -> str:
    """Return the normalized folder path of a material title, or '' if at library root."""
    if not title:
        return ""
    normalized = str(title).replace("\\", "/").strip()
    parts = [seg.strip() for seg in normalized.split("/") if seg.strip()]
    if len(parts) <= 1:
        return ""
    return "/".join(parts[:-1])


def material_matches_folder(
    title: str | None,
    folder_path: str,
    *,
    include_subfolders: bool = True,
) -> bool:
    """Return True if ``title`` lives inside ``folder_path`` (optionally nested)."""
    target = normalize_folder_path(folder_path)
    if not target:
        return False
    mat_folder = extract_material_folder(title)
    if not mat_folder:
        return False
    if mat_folder == target:
        return True
    if include_subfolders and mat_folder.startswith(target + "/"):
        return True
    return False


async def list_user_folders(db: AsyncSession, user_id: int) -> list[dict]:
    """List every virtual folder in the user's materials along with recursive counts and bound project IDs."""
    mat_rows = (
        await db.execute(select(Material.id, Material.title).where(Material.user_id == int(user_id)))
    ).all()

    folder_counts: dict[str, int] = {}
    for _mid, title in mat_rows:
        folder = extract_material_folder(title)
        if not folder:
            continue
        parts = folder.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            folder_counts[prefix] = folder_counts.get(prefix, 0) + 1

    # Load all active dynamic folder bindings owned by user.
    binding_rows = (
        await db.execute(
            select(ChatProjectFolder.folder_path, ChatProjectFolder.project_id)
            .join(ChatProject, ChatProjectFolder.project_id == ChatProject.id)
            .where(ChatProject.user_id == int(user_id), ChatProject.is_archived.is_(False))
        )
    ).all()

    bound_map: dict[str, list[int]] = {}
    for raw_path, pid in binding_rows:
        norm = normalize_folder_path(raw_path)
        if not norm:
            continue
        bound_map.setdefault(norm, [])
        if int(pid) not in bound_map[norm]:
            bound_map[norm].append(int(pid))
        if norm not in folder_counts:
            folder_counts[norm] = 0

    return [
        {
            "folder_path": path,
            "material_count": folder_counts[path],
            "project_ids": sorted(bound_map.get(path, [])),
        }
        for path in sorted(folder_counts.keys())
    ]


async def get_project_folder_map(
    db: AsyncSession, user_id: int, project_ids: Optional[Iterable[int]] = None
) -> dict[int, list[str]]:
    """Return ``{project_id: [folder_path, ...]}`` for owned projects."""
    stmt = (
        select(ChatProjectFolder.project_id, ChatProjectFolder.folder_path)
        .join(ChatProject, ChatProjectFolder.project_id == ChatProject.id)
        .where(ChatProject.user_id == int(user_id))
        .order_by(ChatProjectFolder.folder_path.asc())
    )
    if project_ids is not None:
        id_list = [int(pid) for pid in project_ids]
        if not id_list:
            return {}
        stmt = stmt.where(ChatProjectFolder.project_id.in_(id_list))
    rows = (await db.execute(stmt)).all()
    out: dict[int, list[str]] = {}
    for pid, fpath in rows:
        out.setdefault(int(pid), []).append(str(fpath))
    return out


async def assign_folder_once_to_project(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: int,
    folder_path: str,
    include_subfolders: bool = True,
) -> dict:
    """One-time bulk add of all current materials under ``folder_path`` into ``project_id``."""
    target = normalize_folder_path(folder_path)
    if not target:
        return {"project_id": int(project_id), "folder_path": "", "added_materials": 0, "total_matched": 0}

    mat_rows = (
        await db.execute(select(Material.id, Material.title).where(Material.user_id == int(user_id)))
    ).all()
    matched_ids = [
        int(mid)
        for mid, title in mat_rows
        if material_matches_folder(title, target, include_subfolders=include_subfolders)
    ]
    if not matched_ids:
        return {
            "project_id": int(project_id),
            "folder_path": target,
            "added_materials": 0,
            "total_matched": 0,
        }

    existing_ids = {
        int(row[0])
        for row in (
            await db.execute(
                select(ChatProjectMaterial.material_id).where(
                    ChatProjectMaterial.project_id == int(project_id),
                    ChatProjectMaterial.material_id.in_(matched_ids),
                )
            )
        ).all()
    }
    added = 0
    for mid in matched_ids:
        if mid not in existing_ids:
            db.add(ChatProjectMaterial(project_id=int(project_id), material_id=mid))
            added += 1
    await db.flush()
    return {
        "project_id": int(project_id),
        "folder_path": target,
        "added_materials": added,
        "total_matched": len(matched_ids),
    }


async def sync_project_folders(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: int,
    folder_paths: Optional[list[str]] = None,
    add_folders: Optional[list[str]] = None,
    remove_folders: Optional[list[str]] = None,
    detach_removed_materials: bool = False,
) -> dict:
    """Update dynamic folder bindings for a project and synchronize ``chat_project_materials``."""
    existing_rows = list(
        (
            await db.scalars(
                select(ChatProjectFolder).where(ChatProjectFolder.project_id == int(project_id))
            )
        ).all()
    )
    existing_by_path = {normalize_folder_path(row.folder_path): row for row in existing_rows}

    removed_paths: list[str] = []
    if folder_paths is not None:
        desired = {normalize_folder_path(p) for p in folder_paths if normalize_folder_path(p)}
        for path, row in list(existing_by_path.items()):
            if path not in desired:
                await db.delete(row)
                existing_by_path.pop(path, None)
                removed_paths.append(path)
        for path in sorted(desired):
            if path not in existing_by_path:
                new_row = ChatProjectFolder(
                    project_id=int(project_id),
                    folder_path=path,
                    include_subfolders=True,
                )
                db.add(new_row)
                existing_by_path[path] = new_row
    else:
        for raw in (remove_folders or []):
            norm = normalize_folder_path(raw)
            row = existing_by_path.pop(norm, None)
            if row is not None:
                await db.delete(row)
                removed_paths.append(norm)
        for raw in (add_folders or []):
            norm = normalize_folder_path(raw)
            if norm and norm not in existing_by_path:
                new_row = ChatProjectFolder(
                    project_id=int(project_id),
                    folder_path=norm,
                    include_subfolders=True,
                )
                db.add(new_row)
                existing_by_path[norm] = new_row

    await db.flush()

    active_rules = list(existing_by_path.values())
    mat_rows = (
        await db.execute(select(Material.id, Material.title).where(Material.user_id == int(user_id)))
    ).all()

    # 1. Link all materials matching active dynamic folders.
    matched_active_ids: set[int] = set()
    for mid, title in mat_rows:
        if any(
            material_matches_folder(title, rule.folder_path, include_subfolders=bool(rule.include_subfolders))
            for rule in active_rules
        ):
            matched_active_ids.add(int(mid))

    existing_assoc_rows = list(
        (
            await db.scalars(
                select(ChatProjectMaterial).where(ChatProjectMaterial.project_id == int(project_id))
            )
        ).all()
    )
    existing_mat_ids = {int(a.material_id) for a in existing_assoc_rows}

    added_materials = 0
    for mid in sorted(matched_active_ids):
        if mid not in existing_mat_ids:
            db.add(ChatProjectMaterial(project_id=int(project_id), material_id=mid))
            added_materials += 1

    # 2. Optionally detach materials from removed folders (unless still covered by another active folder).
    removed_materials = 0
    if detach_removed_materials and removed_paths:
        title_by_id = {int(mid): title for mid, title in mat_rows}
        for assoc in existing_assoc_rows:
            mid = int(assoc.material_id)
            if mid in matched_active_ids:
                continue
            title = title_by_id.get(mid)
            if any(material_matches_folder(title, p, include_subfolders=True) for p in removed_paths):
                await db.delete(assoc)
                removed_materials += 1

    await db.flush()
    return {
        "project_id": int(project_id),
        "folder_paths": sorted(existing_by_path.keys()),
        "added_materials": added_materials,
        "removed_materials": removed_materials,
    }


async def sync_material_to_bound_project_folders(
    db: AsyncSession,
    *,
    user_id: int,
    material: Material,
) -> list[int]:
    """Auto-link a newly created or moved/renamed material into all matching dynamically bound projects."""
    mat_folder = extract_material_folder(getattr(material, "title", None))
    if not mat_folder:
        return []

    rule_rows = (
        await db.execute(
            select(ChatProjectFolder)
            .join(ChatProject, ChatProjectFolder.project_id == ChatProject.id)
            .where(ChatProject.user_id == int(user_id), ChatProject.is_archived.is_(False))
        )
    ).scalars().all()

    matched_project_ids: list[int] = []
    for rule in rule_rows:
        if material_matches_folder(
            material.title,
            rule.folder_path,
            include_subfolders=bool(rule.include_subfolders),
        ):
            pid = int(rule.project_id)
            if pid not in matched_project_ids:
                matched_project_ids.append(pid)

    if not matched_project_ids:
        return []

    mat_id = int(material.id)
    existing_pids = {
        int(row[0])
        for row in (
            await db.execute(
                select(ChatProjectMaterial.project_id).where(
                    ChatProjectMaterial.material_id == mat_id,
                    ChatProjectMaterial.project_id.in_(matched_project_ids),
                )
            )
        ).all()
    }
    newly_added: list[int] = []
    for pid in matched_project_ids:
        if pid not in existing_pids:
            db.add(ChatProjectMaterial(project_id=pid, material_id=mat_id))
            newly_added.append(pid)
    if newly_added:
        await db.flush()
    return newly_added


async def rename_bound_folder_paths(
    db: AsyncSession,
    *,
    user_id: int,
    old_folder: str,
    new_folder: str,
) -> int:
    """Keep dynamic folder bindings intact when the user renames or moves a folder."""
    old_norm = normalize_folder_path(old_folder)
    new_norm = normalize_folder_path(new_folder)
    if not old_norm or not new_norm or old_norm == new_norm:
        return 0

    rows = (
        await db.execute(
            select(ChatProjectFolder)
            .join(ChatProject, ChatProjectFolder.project_id == ChatProject.id)
            .where(ChatProject.user_id == int(user_id))
        )
    ).scalars().all()

    by_project: dict[int, set[str]] = {}
    for row in rows:
        by_project.setdefault(int(row.project_id), set()).add(normalize_folder_path(row.folder_path))

    updated = 0
    for row in rows:
        cur = normalize_folder_path(row.folder_path)
        if cur == old_norm:
            candidate = new_norm
        elif cur.startswith(old_norm + "/"):
            candidate = new_norm + cur[len(old_norm) :]
        else:
            continue
        pid = int(row.project_id)
        if candidate in by_project.get(pid, set()):
            await db.delete(row)
        else:
            row.folder_path = candidate
            by_project.setdefault(pid, set()).add(candidate)
        updated += 1

    if updated:
        await db.flush()

    # Keep folder-bound goals in sync when a virtual folder is renamed.
    from app.models.goal import Goal

    goal_rows = (
        await db.execute(
            select(Goal).where(Goal.user_id == int(user_id), Goal.folder_path.is_not(None))
        )
    ).scalars().all()
    for goal in goal_rows:
        cur = normalize_folder_path(goal.folder_path)
        if cur == old_norm:
            goal.folder_path = new_norm[:300]
            updated += 1
        elif cur.startswith(old_norm + "/"):
            goal.folder_path = (new_norm + cur[len(old_norm) :])[:300]
            updated += 1

    if updated:
        await db.flush()
    return updated


async def resolve_goal_materials_and_chapters(
    db: AsyncSession,
    *,
    user_id: int,
    material_id: int | None = None,
    folder_path: str | None = None,
    include_subfolders: bool = True,
) -> tuple[list[Material], list]:
    """Resolve materials and ordered chapters for either a single-material or folder-bound goal."""
    from app.models.material import Chapter
    from app.services.doc_role_service import normalize_doc_role
    from app.services.folder_mindmap_service import natural_sort_key

    if material_id is not None:
        mat = await db.scalar(
            select(Material).where(Material.id == int(material_id), Material.user_id == int(user_id))
        )
        if mat is None:
            return [], []
        chapters = list(
            (
                await db.scalars(
                    select(Chapter)
                    .where(Chapter.material_id == int(mat.id))
                    .order_by(Chapter.order_index, Chapter.id)
                )
            ).all()
        )
        return [mat], chapters

    norm = normalize_folder_path(folder_path)
    if not norm:
        return [], []

    all_mats = list(
        (await db.scalars(select(Material).where(Material.user_id == int(user_id)))).all()
    )
    matched = [
        m
        for m in all_mats
        if material_matches_folder(m.title, norm, include_subfolders=include_subfolders)
    ]
    if not matched:
        return [], []
    # Prefer authoritative study materials (exclude personal notes unless folder only has notes).
    non_notes = [m for m in matched if normalize_doc_role(getattr(m, "doc_role", None)) != "notes"]
    selected = non_notes or matched
    selected.sort(key=lambda m: (natural_sort_key(m.title), int(m.id)))

    mat_ids = [int(m.id) for m in selected]
    ch_rows = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id.in_(mat_ids))
                .order_by(Chapter.order_index, Chapter.id)
            )
        ).all()
    )
    by_mat: dict[int, list] = {}
    for ch in ch_rows:
        by_mat.setdefault(int(ch.material_id), []).append(ch)
    ordered_chapters: list = []
    for m in selected:
        ordered_chapters.extend(by_mat.get(int(m.id), []))
    return selected, ordered_chapters
