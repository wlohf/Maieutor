"""Transactional priorities for native PDF chapter preparation (no AI calls)."""
from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import weakref

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.material import Chapter, ChapterPrepJob, Material
from app.utils.dialect import conflict_insert
from app.utils.utc import utc_now_db

logger = logging.getLogger(__name__)
_wake_events: weakref.WeakSet = weakref.WeakSet()


class ChapterPrepPreempted(Exception):
    """A newer foreground target superseded speculative work."""


def register_wake_event(event: asyncio.Event) -> None:
    _wake_events.add(event)


def wake_chapter_prep_workers() -> None:
    # Other processes observe the same committed queue on their next poll.
    for event in list(_wake_events):
        event.set()


def chapter_prefetch_order(material: Material, chapters: list[Chapter], current_id: int) -> list[Chapter]:
    """Follow the saved route, falling back to physical order on an invalid route."""
    by_id = {int(ch.id): ch for ch in chapters}
    route, skip = [], set()
    try:
        value = json.loads(material.dynamic_roadmap_json or "{}")
        steps = value.get("steps", []) if isinstance(value, dict) else []
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            cid = int(step.get("chapter_id") or 0)
            if cid not in by_id:
                continue
            if step.get("skippable") is True:
                skip.add(cid)
            if cid not in route:
                route.append(cid)
    except (ValueError, TypeError):
        route = []
    if current_id in route:
        successors = [by_id[cid] for cid in route[route.index(current_id) + 1:]]
    else:
        current = by_id[current_id]
        # Prefer siblings; do not reinterpret a child order_index as a book order.
        siblings = sorted((ch for ch in chapters if ch.parent_id == current.parent_id),
                          key=lambda ch: (ch.order_index or 0, ch.id))
        index = next(i for i, ch in enumerate(siblings) if ch.id == current_id)
        successors = siblings[index + 1:]
    return [ch for ch in successors if ch.id not in skip
            and not (ch.content_status == "ready" and (ch.content or "").strip())][:3]


async def schedule_chapter_prefetch(
    db: AsyncSession, material_id: int, chapter_id: int, *, user_id: int,
) -> dict:
    """Commit a focus change and its priorities together, then wake local workers.

    Call only after validating the enclosing request. This function commits its
    transaction, including a conversation binding flushed by the caller.
    """
    material = await db.scalar(select(Material).where(
        Material.id == int(material_id), Material.user_id == int(user_id),
    ))
    if material is None:
        raise ValueError("资料不存在")
    chapter = await db.scalar(select(Chapter).where(
        Chapter.id == int(chapter_id), Chapter.material_id == int(material_id),
    ))
    if chapter is None:
        raise ValueError("章节不存在")
    if (material.file_type or "").lower().lstrip(".") != "pdf" or not material.file_path:
        return {"scheduled": 0, "automatic": False}

    # Older uploads have no persisted native-text probe. Fail closed if a
    # bounded local probe cannot verify them; never infer text from OCR output.
    if material.pdf_text_layer is None:
        from app.services.material_service import _get_extract_semaphore, _bounded_extract
        from app.utils.file_extract import extract_pdf_toc_fast_isolated
        from app.utils.paths import from_repo_relative
        try:
            async with _get_extract_semaphore():
                probe = await _bounded_extract(extract_pdf_toc_fast_isolated,
                                              from_repo_relative(material.file_path), 5, 80, 3.0)
            material.pdf_text_layer = not bool(probe.get("is_scanned", True))
        except (OSError, RuntimeError, TimeoutError, ValueError):
            material.pdf_text_layer = False
        await db.flush()

    # Serialize changes per material across processes. The worker only holds a
    # short row lock when claiming, never during extraction or indexing.
    material = await db.scalar(select(Material).where(
        Material.id == int(material_id), Material.user_id == int(user_id),
    ).with_for_update().execution_options(populate_existing=True))
    if material is None:
        raise ValueError("资料不存在")
    chapters = list((await db.scalars(select(Chapter).where(
        Chapter.material_id == int(material_id),
    ).order_by(Chapter.order_index, Chapter.id))).all())
    automatic = material.pdf_text_layer is True and material.outline_status != "scanned"
    successors = chapter_prefetch_order(material, chapters, int(chapter_id)) if automatic else []
    priorities = {int(chapter_id): 0, **{int(ch.id): 10 + i for i, ch in enumerate(successors)}}
    now = utc_now_db()
    await db.execute(update(ChapterPrepJob).where(
        ChapterPrepJob.material_id == int(material_id),
        ChapterPrepJob.stage == "prepare", ChapterPrepJob.chapter_id != int(chapter_id),
        ChapterPrepJob.status.in_(("queued", "running")),
    ).values(priority=50, status=ChapterPrepJob.status if automatic else "cancelled")
      .execution_options(synchronize_session=False))
    scheduled = 0
    for sequence, ch in enumerate(chapters):
        priority = priorities.get(int(ch.id), 50)
        if int(ch.id) != int(chapter_id):
            if not automatic or ch.parent_id is not None and priority == 50:
                continue  # Parents cover all their child pages in the idle pass.
            if ch.content_status == "ready" and (ch.content or "").strip():
                continue
        stmt = conflict_insert(db, ChapterPrepJob).values(
            material_id=int(material_id), chapter_id=int(ch.id), stage="prepare",
            priority=priority, sequence_hint=sequence, status="queued", available_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["material_id", "chapter_id", "stage"],
            set_={"priority": priority, "sequence_hint": sequence, "updated_at": now,
                  "available_at": now},
        )
        await db.execute(stmt)
        # An explicit new foreground request can retry a failed job. Merely
        # changing priorities must not reset a running lease or retry budget.
        if priority == 0:
            stale = not (ch.content or "").strip() or ch.content_status != "ready" or (
                ch.prepared_content_hash != hashlib.sha256((ch.content or "").encode()).hexdigest())
            retry_statuses = ("failed", "cancelled", "ready") if stale else ("failed", "cancelled")
            await db.execute(update(ChapterPrepJob).where(
                ChapterPrepJob.material_id == int(material_id),
                ChapterPrepJob.chapter_id == int(ch.id), ChapterPrepJob.stage == "prepare",
                ChapterPrepJob.status.in_(retry_statuses),
            ).values(status="queued", attempts=0, last_error=None, lease_owner=None,
                     lease_expires_at=None).execution_options(synchronize_session=False))
        scheduled += 1
    await db.commit()
    wake_chapter_prep_workers()
    return {"scheduled": scheduled, "automatic": automatic,
            "current_chapter_id": int(chapter_id), "prefetch_chapter_ids": [int(ch.id) for ch in successors]}
