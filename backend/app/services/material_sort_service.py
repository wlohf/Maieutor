"""Per-user global and per-folder material sort preference persistence service."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.material import MaterialSortPreference
from app.services.folder_mindmap_service import FOLDER_SEP, normalize_folder_display_path
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import utc_now_db

VALID_SORT_MODES: tuple[str, ...] = (
    "name_asc",
    "name_desc",
    "updated_desc",
    "updated_asc",
    "created_desc",
    "created_asc",
)
DEFAULT_SORT_MODE: str = "name_asc"
INHERIT_SORT_MODE: str = "inherit"


async def get_material_sort_preferences(db: AsyncSession, user_id: int) -> dict[str, Any]:
    """Return ``{"default_sort": str, "folder_sorts": {folder_path: sort_mode}}`` for ``user_id``."""
    uid = int(user_id)
    rows = (
        await db.execute(
            select(MaterialSortPreference)
            .where(MaterialSortPreference.user_id == uid)
            .order_by(MaterialSortPreference.folder_path.asc())
        )
    ).scalars().all()

    default_sort = DEFAULT_SORT_MODE
    folder_sorts: dict[str, str] = {}
    for row in rows:
        mode = row.sort_mode if row.sort_mode in VALID_SORT_MODES else DEFAULT_SORT_MODE
        norm_path = normalize_folder_display_path(row.folder_path)
        if not norm_path:
            default_sort = mode
        else:
            folder_sorts[norm_path] = mode

    return {
        "default_sort": default_sort,
        "folder_sorts": dict(sorted(folder_sorts.items())),
    }


async def update_material_sort_preference(
    db: AsyncSession,
    user_id: int,
    *,
    folder_path: str | None = "",
    sort_mode: str | None = None,
) -> dict[str, Any]:
    """Upsert or clear a global/per-folder material sort preference and return full preferences."""
    uid = int(user_id)
    norm_path = normalize_folder_display_path(folder_path)

    is_reset = sort_mode is None or sort_mode == INHERIT_SORT_MODE
    if not is_reset and sort_mode not in VALID_SORT_MODES:
        raise ValueError(
            f"Invalid sort_mode {sort_mode!r}; expected one of {VALID_SORT_MODES} or {INHERIT_SORT_MODE!r}"
        )

    await lock_user_mutation(db, uid)

    existing = (
        await db.execute(
            select(MaterialSortPreference).where(
                MaterialSortPreference.user_id == uid,
                MaterialSortPreference.folder_path == norm_path,
            )
        )
    ).scalar_one_or_none()

    now = utc_now_db()

    if norm_path == "":
        target_mode = DEFAULT_SORT_MODE if is_reset else str(sort_mode)
        if existing is not None:
            existing.sort_mode = target_mode
            existing.updated_at = now
        else:
            db.add(
                MaterialSortPreference(
                    user_id=uid,
                    folder_path="",
                    sort_mode=target_mode,
                    created_at=now,
                    updated_at=now,
                )
            )
    else:
        if is_reset:
            if existing is not None:
                await db.delete(existing)
        else:
            target_mode = str(sort_mode)
            if existing is not None:
                existing.sort_mode = target_mode
                existing.updated_at = now
            else:
                db.add(
                    MaterialSortPreference(
                        user_id=uid,
                        folder_path=norm_path,
                        sort_mode=target_mode,
                        created_at=now,
                        updated_at=now,
                    )
                )

    await db.commit()
    return await get_material_sort_preferences(db, uid)


async def remap_material_sort_preferences(
    db: AsyncSession,
    user_id: int,
    *,
    old_path: str,
    new_path: str | None = None,
) -> dict[str, Any]:
    """Migrate or delete sort preferences when a virtual folder is renamed, moved, or deleted."""
    uid = int(user_id)
    old_norm = normalize_folder_display_path(old_path)
    new_norm = normalize_folder_display_path(new_path)

    if not old_norm or old_norm == new_norm:
        return await get_material_sort_preferences(db, uid)

    await lock_user_mutation(db, uid)

    rows = (
        await db.execute(
            select(MaterialSortPreference)
            .where(MaterialSortPreference.user_id == uid)
            .order_by(MaterialSortPreference.folder_path.asc())
        )
    ).scalars().all()

    old_prefix = f"{old_norm}{FOLDER_SEP}"
    matched: list[MaterialSortPreference] = []
    other_by_path: dict[str, MaterialSortPreference] = {}

    for row in rows:
        if row.folder_path == old_norm or row.folder_path.startswith(old_prefix):
            matched.append(row)
        else:
            other_by_path[row.folder_path] = row

    if not matched:
        return await get_material_sort_preferences(db, uid)

    if not new_norm:
        for row in matched:
            await db.delete(row)
        await db.commit()
        return await get_material_sort_preferences(db, uid)

    remapped_targets: list[tuple[MaterialSortPreference, str]] = []
    seen_targets: set[str] = set()
    duplicate_rows: list[MaterialSortPreference] = []

    for row in matched:
        if row.folder_path == old_norm:
            target = new_norm
        else:
            suffix = row.folder_path[len(old_norm) :]
            target = f"{new_norm}{suffix}"[:300]
        if target in seen_targets:
            duplicate_rows.append(row)
        else:
            seen_targets.add(target)
            remapped_targets.append((row, target))

    # Delete conflicting pre-existing target rows (and any truncation duplicates) first
    # and flush so subsequent UPDATE statements cannot trip the unique constraint.
    deleted_any = False
    for _, target in remapped_targets:
        conflict = other_by_path.get(target)
        if conflict is not None:
            await db.delete(conflict)
            deleted_any = True
    for dup in duplicate_rows:
        await db.delete(dup)
        deleted_any = True
    if deleted_any:
        await db.flush()

    now = utc_now_db()
    matched_old_paths = {row.folder_path for row, _ in remapped_targets}
    has_internal_overlap = any(target in matched_old_paths for _, target in remapped_targets)

    if has_internal_overlap:
        # Moving into a descendant (e.g. "A" -> "A / B") increases every path length strictly,
        # so updating longest paths first and flushing each avoids intermediate key collisions.
        for row, target in sorted(
            remapped_targets, key=lambda item: len(item[0].folder_path), reverse=True
        ):
            row.folder_path = target
            row.updated_at = now
            await db.flush()
    else:
        for row, target in remapped_targets:
            row.folder_path = target
            row.updated_at = now

    await db.commit()
    return await get_material_sort_preferences(db, uid)
