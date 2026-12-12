"""Transactional priorities for native PDF chapter preparation (no AI calls)."""
from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import re
from typing import Any, Sequence
import weakref

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.material import Chapter, ChapterLearningState, ChapterPrepJob, Material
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
            and not (ch.content_status == "ready" and (ch.content or "").strip())
            and not (ch.content_status == "scanned" and not (ch.content or "").strip())][:3]


async def schedule_chapter_prefetch(
    db: AsyncSession, material_id: int, chapter_id: int, *, user_id: int,
) -> dict:
    """Commit a focus change and its priorities together, then wake local workers.

    Never performs blocking PDF subprocess probes inside request paths: legacy
    PDFs with ``pdf_text_layer is None`` fail closed to P0-only until foreground
    or worker chapter extraction verifies native text.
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
    if automatic:
        keep_ids = list(priorities.keys())
        await db.execute(update(ChapterPrepJob).where(
            ChapterPrepJob.material_id == int(material_id),
            ChapterPrepJob.stage == "prepare",
            ChapterPrepJob.chapter_id.notin_(keep_ids),
            ChapterPrepJob.status.in_(("queued", "running")),
            ChapterPrepJob.priority != 50,
        ).values(priority=50, updated_at=now).execution_options(synchronize_session=False))
    else:
        await db.execute(update(ChapterPrepJob).where(
            ChapterPrepJob.material_id == int(material_id),
            ChapterPrepJob.stage == "prepare",
            ChapterPrepJob.chapter_id != int(chapter_id),
            ChapterPrepJob.status.in_(("queued", "running")),
        ).values(priority=50, status="cancelled", updated_at=now)
          .execution_options(synchronize_session=False))

    existing_jobs = {
        int(job.chapter_id): job
        for job in (await db.scalars(select(ChapterPrepJob).where(
            ChapterPrepJob.material_id == int(material_id),
            ChapterPrepJob.stage == "prepare",
        ).execution_options(populate_existing=True))).all()
    }

    scheduled = 0
    woke = False
    for sequence, ch in enumerate(chapters):
        cid = int(ch.id)
        priority = priorities.get(cid, 50)
        if cid != int(chapter_id):
            if not automatic or (ch.parent_id is not None and priority == 50):
                continue  # Parents cover all their child pages in the idle pass.
            if ch.content_status == "ready" and (ch.content or "").strip():
                continue
            if ch.content_status == "scanned" and not (ch.content or "").strip():
                continue

        existing = existing_jobs.get(cid)
        if cid == int(chapter_id) and ch.content_status == "scanned" and not (ch.content or "").strip():
            # Already confirmed scanned with no native text: do not requeue on
            # every chat turn; keep a terminal cancelled record if missing.
            if existing is None:
                stmt = conflict_insert(db, ChapterPrepJob).values(
                    material_id=int(material_id), chapter_id=cid, stage="prepare",
                    priority=0, sequence_hint=sequence, status="cancelled", available_at=now,
                ).on_conflict_do_nothing(index_elements=["material_id", "chapter_id", "stage"])
                await db.execute(stmt)
            continue

        if existing is not None:
            if priority == 0:
                stale = not (ch.content or "").strip() or ch.content_status != "ready" or (
                    ch.prepared_content_hash != hashlib.sha256((ch.content or "").encode()).hexdigest())
                retry_statuses = ("failed", "cancelled", "ready") if stale else ("failed", "cancelled")
                if existing.status in retry_statuses:
                    await db.execute(update(ChapterPrepJob).where(
                        ChapterPrepJob.id == int(existing.id),
                        ChapterPrepJob.status.in_(retry_statuses),
                    ).values(
                        priority=0, sequence_hint=sequence, status="queued",
                        attempts=0, last_error=None, lease_owner=None,
                        lease_expires_at=None, available_at=now, updated_at=now,
                    ).execution_options(synchronize_session=False))
                    scheduled += 1
                    woke = True
                elif (
                    int(existing.priority) != 0
                    or int(existing.sequence_hint) != sequence
                    or (existing.status == "queued" and existing.available_at is not None and existing.available_at > now)
                ):
                    await db.execute(update(ChapterPrepJob).where(
                        ChapterPrepJob.id == int(existing.id),
                    ).values(
                        priority=0, sequence_hint=sequence, available_at=now, updated_at=now,
                    ).execution_options(synchronize_session=False))
                    scheduled += 1
                    woke = True
            else:
                if int(existing.priority) != priority or int(existing.sequence_hint) != sequence:
                    values = {
                        "priority": priority,
                        "sequence_hint": sequence,
                        "updated_at": now,
                    }
                    # Preserve failure exponential backoff on retried non-P0 rows.
                    if int(existing.attempts or 0) == 0:
                        values["available_at"] = now
                    await db.execute(update(ChapterPrepJob).where(
                        ChapterPrepJob.id == int(existing.id),
                    ).values(**values).execution_options(synchronize_session=False))
                    scheduled += 1
                    woke = True
            continue

        stmt = conflict_insert(db, ChapterPrepJob).values(
            material_id=int(material_id), chapter_id=cid, stage="prepare",
            priority=priority, sequence_hint=sequence, status="queued", available_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["material_id", "chapter_id", "stage"],
            set_={"priority": priority, "sequence_hint": sequence, "updated_at": now},
        )
        await db.execute(stmt)
        scheduled += 1
        woke = True
    await db.commit()
    if woke:
        wake_chapter_prep_workers()
    return {"scheduled": scheduled, "automatic": automatic,
            "current_chapter_id": int(chapter_id), "prefetch_chapter_ids": [int(ch.id) for ch in successors]}


_COPYRIGHT_TITLE_RE = re.compile(
    r"(?:^|\b)(?:版权页|版权声明|图书在版编目|cip|封面|扉页|书名页|copyright|title\s*page|colophon|imprint|isbn)(?:\b|$)",
    re.IGNORECASE,
)
_COPYRIGHT_BODY_MARKERS = (
    re.compile(r"isbn[\s:：-]*[0-9xX-]{8,}", re.IGNORECASE),
    re.compile(r"copyright\s*[©(c)]?", re.IGNORECASE),
    re.compile(r"all\s+rights\s+reserved", re.IGNORECASE),
    re.compile(r"版权所有|翻印必究|图书在版编目|在版编目\s*\(cip\)", re.IGNORECASE),
    re.compile(r"(?:出版发行|出版社|印刷厂|第\s*\d+\s*版第\s*\d+\s*次印刷)"),
)
_PREFACE_TOC_RE = re.compile(
    r"(?:^|\b)(?:前言|序言|自序|再版序|译者序|导读|目录|总目录|内容简介|作者简介|致谢|鸣谢|献词|preface|foreword|table\s+of\s+contents|contents|acknowledg(?:e)?ments|about\s+the\s+author)(?:\b|$)",
    re.IGNORECASE,
)
_APPENDIX_RE = re.compile(
    r"(?:^|\b)(?:附录|后记|参考文献|参考书目|索引|术语表|appendix|references|bibliography|index|glossary|afterword)(?:\b|$)",
    re.IGNORECASE,
)
_TOC_LINE_RE = re.compile(r"^.{1,60}(?:\.{2,}|…+|\s{2,})\s*\d+\s*$")


def _chapter_field(ch: Any, name: str, default: Any = None) -> Any:
    if isinstance(ch, dict):
        return ch.get(name, default)
    return getattr(ch, name, default)


def _normalize_excerpt(content: str, *, max_chars: int = 280) -> str:
    paragraphs = [
        " ".join(part.split()).strip()
        for part in re.split(r"\n\s*\n+", content or "")
        if " ".join(part.split()).strip()
    ]
    if not paragraphs:
        return ""
    out = paragraphs[0]
    if len(out) < 80 and len(paragraphs) > 1:
        out = f"{out}\n\n{paragraphs[1]}"
    if len(out) <= max_chars:
        return out
    return out[: max_chars - 1].rstrip() + "…"


def _is_copyright_or_title_page(title: str, content: str) -> bool:
    clean_title = " ".join((title or "").split()).strip()
    clean_content = " ".join((content or "").split()).strip()
    if _COPYRIGHT_TITLE_RE.search(clean_title):
        return True
    if not clean_content:
        return False
    marker_hits = sum(1 for pattern in _COPYRIGHT_BODY_MARKERS if pattern.search(clean_content))
    if marker_hits >= 2 and len(clean_content) < 420:
        return True
    if marker_hits >= 1 and len(clean_content) < 140:
        return True
    return False


def _is_pure_toc_content(content: str) -> bool:
    lines = [line.strip() for line in (content or "").splitlines() if line.strip()]
    if len(lines) < 3:
        return False
    toc_like = sum(1 for line in lines if _TOC_LINE_RE.match(line))
    return (toc_like / len(lines)) >= 0.6


def _classify_section_role(title: str, content: str) -> str:
    clean_title = " ".join((title or "").split()).strip()
    if _is_copyright_or_title_page(clean_title, content):
        return "copyright"
    if _PREFACE_TOC_RE.search(clean_title) or _is_pure_toc_content(content) or re.match(
        r"^(?:第[一二三四五六七八九十\d]+版|新版|原书|译者)?(?:前言|序言|自序|致谢|目录)", clean_title,
    ):
        return "preface"
    if _APPENDIX_RE.search(clean_title) or clean_title.startswith(("附录", "参考文献")):
        return "appendix"
    return "body"


def _has_readable_text(ch: Any, *, strict_substantive: bool = True) -> bool:
    status = str(_chapter_field(ch, "content_status", "ready") or "ready").strip().casefold()
    raw_content = str(_chapter_field(ch, "content", "") or "")
    clean = " ".join(raw_content.split()).strip()
    if status in {"scanned", "failed", "error"} and not clean:
        return False
    if not clean:
        return False
    title = str(_chapter_field(ch, "title", "") or "")
    if _is_copyright_or_title_page(title, raw_content):
        return False
    if not strict_substantive:
        return len(clean) >= 6
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", clean))
    words = len(re.findall(r"[A-Za-z0-9]+", clean))
    return cjk_chars >= 12 or words >= 6 or len(clean) >= 24


def _build_recovery_options(material_id: int | None) -> list[dict[str, str]]:
    mat_base = f"/materials/{material_id}" if material_id is not None else "/materials"
    coach_route = f"/coach?material_id={material_id}" if material_id is not None else "/coach"
    return [
        {
            "id": "retry_parse",
            "label": "重新解析原文",
            "description": "重新提取文本或对扫描页面触发识别，不编造缺失正文。",
            "route": f"{mat_base}?action=retry_parse",
        },
        {
            "id": "select_excerpt",
            "label": "手动选段开始",
            "description": "直接框选或粘贴一段可读内容作为首课起点。",
            "route": f"{mat_base}?action=select_excerpt",
        },
        {
            "id": "ask_directly",
            "label": "先直接提问",
            "description": "无需等待解析完成，直接把问题发给教练开始学习。",
            "route": coach_route,
        },
    ]


def _build_recovery_entry(
    *,
    parse_status: str,
    selection_reason: str,
    material_id: int | None,
    chapter_id: int | None = None,
    chapter_title: str | None = None,
) -> dict[str, Any]:
    return {
        "status": "recovery_required",
        "parse_status": parse_status,
        "selection_reason": selection_reason,
        "chapter_id": chapter_id,
        "chapter_title": chapter_title,
        "section_role": None,
        "source_position": None,
        "excerpt": "",
        "action": None,
        "requires_goal": False,
        "requires_whole_book_plan": False,
        "auto_send_prompt": False,
        "recovery_options": _build_recovery_options(material_id),
    }


def select_first_lesson_entry(
    chapters: Sequence[Any],
    *,
    existing_chapter_id: int | None = None,
    requested_chapter_id: int | None = None,
    parse_status: str = "ready",
    material_id: int | None = None,
    material_title: str | None = None,
    goal_title: str | None = None,
) -> dict[str, Any]:
    """Locate the first substantive readable lesson entry without whole-book planning (G3 · D11).

    Priority:
    1. Explicit ``requested_chapter_id`` (learner-selected chapter).
    2. Existing progress ``existing_chapter_id``.
    3. First chapter with substantive body text, skipping empty chapters,
       copyright/title pages, and pure preface/TOC/appendix.

    On scanned/parse failure with no readable text, returns explicit recovery options
    (``retry_parse``, ``select_excerpt``, ``ask_directly``) without fabricating content.
    """
    norm_status = str(parse_status or "ready").strip().casefold()
    ordered = sorted(
        list(chapters or ()),
        key=lambda ch: (
            _chapter_field(ch, "order_index") if _chapter_field(ch, "order_index") is not None else 10**9,
            int(_chapter_field(ch, "id") or 0),
        ),
    )

    resolved_material_id = material_id
    if resolved_material_id is None and ordered:
        first_mid = _chapter_field(ordered[0], "material_id")
        if first_mid is not None:
            resolved_material_id = int(first_mid)

    by_id: dict[int, Any] = {}
    for ch in ordered:
        raw_id = _chapter_field(ch, "id")
        if raw_id is not None:
            by_id[int(raw_id)] = ch

    chosen: Any = None
    selection_reason = ""

    # 1. Explicit learner chapter choice always takes precedence.
    if requested_chapter_id is not None:
        req = by_id.get(int(requested_chapter_id))
        if req is not None:
            if _has_readable_text(req, strict_substantive=False):
                chosen = req
                selection_reason = "requested_chapter"
            else:
                ch_status = str(_chapter_field(req, "content_status", norm_status) or norm_status).casefold()
                return _build_recovery_entry(
                    parse_status=ch_status if ch_status in {"scanned", "failed"} else norm_status,
                    selection_reason="requested_chapter_unreadable",
                    material_id=resolved_material_id,
                    chapter_id=int(requested_chapter_id),
                    chapter_title=str(_chapter_field(req, "title", "") or "") or None,
                )

    # 2. Existing progress takes precedence over default first-lesson scan.
    if chosen is None and existing_chapter_id is not None:
        existing = by_id.get(int(existing_chapter_id))
        if existing is not None and _has_readable_text(existing, strict_substantive=False):
            chosen = existing
            selection_reason = "existing_progress"

    # 3. Scan for first substantive body chapter (skipping empty, copyright, preface/TOC, appendix).
    if chosen is None:
        for ch in ordered:
            if not _has_readable_text(ch, strict_substantive=True):
                continue
            title = str(_chapter_field(ch, "title", "") or "")
            content = str(_chapter_field(ch, "content", "") or "")
            role = _classify_section_role(title, content)
            if role == "body":
                chosen = ch
                selection_reason = "first_substantive_body"
                break

    if chosen is None:
        effective_status = norm_status if norm_status in {"scanned", "failed", "error", "unreadable"} else "unreadable"
        if any(str(_chapter_field(ch, "content_status", "") or "").casefold() == "scanned" for ch in ordered):
            effective_status = "scanned"
        elif any(str(_chapter_field(ch, "content_status", "") or "").casefold() == "failed" for ch in ordered):
            effective_status = "failed"
        return _build_recovery_entry(
            parse_status=effective_status,
            selection_reason="scanned_or_parse_failed",
            material_id=resolved_material_id,
        )

    ch_id = int(_chapter_field(chosen, "id") or 0)
    ch_title = " ".join(str(_chapter_field(chosen, "title", "") or "").split()).strip() or f"第 {ch_id} 节"
    ch_content = str(_chapter_field(chosen, "content", "") or "")
    ch_mid = _chapter_field(chosen, "material_id")
    effective_mid = int(ch_mid) if ch_mid is not None else resolved_material_id
    excerpt = _normalize_excerpt(ch_content, max_chars=280)
    role = _classify_section_role(ch_title, ch_content)
    source_start = _chapter_field(chosen, "source_start")
    source_end = _chapter_field(chosen, "source_end")
    page_start = _chapter_field(chosen, "page_start")
    page_end = _chapter_field(chosen, "page_end")

    source_position = {
        "material_id": effective_mid,
        "material_title": material_title,
        "chapter_id": ch_id,
        "chapter_title": ch_title,
        "order_index": _chapter_field(chosen, "order_index"),
        "page_start": page_start,
        "page_end": page_end,
        "source_start": source_start if source_start is not None else 0,
        "source_end": source_end if source_end is not None else len(excerpt),
        "section_role": role,
    }

    route = f"/materials/{effective_mid}?chapter_id={ch_id}" if effective_mid is not None else f"/coach?chapter_id={ch_id}"
    if goal_title:
        prompt_preview = f"结合目标「{goal_title}」，先用一个短例子讲清「{ch_title}」的核心问题，再给一个可检验的小问题。"
    else:
        prompt_preview = f"先从「{ch_title}」这一段开始，用通俗例子讲清核心概念并给一个关键判断问题。"

    return {
        "status": "partial_ready" if norm_status == "partial" else "ready",
        "parse_status": norm_status,
        "selection_reason": selection_reason,
        "chapter_id": ch_id,
        "chapter_title": ch_title,
        "section_role": role,
        "source_position": source_position,
        "excerpt": excerpt,
        "action": {
            "kind": "resume_chapter" if selection_reason == "existing_progress" else "start_first_lesson",
            "label": "从上次位置继续" if selection_reason == "existing_progress" else "进入首课",
            "route": route,
            "chapter_id": ch_id,
            "material_id": effective_mid,
            "prompt_preview": prompt_preview,
            "auto_send": False,
        },
        "requires_goal": False,
        "requires_whole_book_plan": False,
        "auto_send_prompt": False,
        "recovery_options": [],
    }


def _unchaptered_lesson(content: str, material_id: int, title: str, parse_status: str) -> dict | None:
    """Start from a text excerpt while outline extraction is pending, without inventing a chapter."""
    headings = list(re.finditer(
        r"(?im)^(?:#{1,6}[ \t]+|(?=(?:前言|序言|目录|版权页|附录|第[ \t]*[一二三四五六七八九十\d]+[ \t]*[章节]|chapter\s+\d+)))"
        r"([^\n]{1,120})\n", content))
    candidates = [(heading[1], content[heading.end():headings[i + 1].start() if i + 1 < len(headings) else None],
                   heading.end()) for i, heading in enumerate(headings)] or [(title, content, 0)]
    for heading, body, offset in candidates:
        if _classify_section_role(heading, body) != "body" or not _has_readable_text({"content": body}):
            continue
        excerpt = _normalize_excerpt(body)
        return {
            "status": "partial_ready", "parse_status": parse_status, "selection_reason": "first_readable_excerpt",
            "chapter_id": None, "chapter_title": heading, "section_role": "body", "excerpt": excerpt,
            "source_position": {"material_id": material_id, "material_title": title, "chapter_id": None,
                                "source_start": offset, "source_end": offset + len(body)},
            "action": {"kind": "start_first_lesson", "label": "进入首课", "material_id": material_id,
                       "route": f"/?material_id={material_id}&reader=1", "auto_send": False,
                       "prompt_preview": f"先用一个例子讲清「{heading[:80]}」的核心问题。"},
            "requires_goal": False, "requires_whole_book_plan": False, "auto_send_prompt": False,
            "recovery_options": [],
        }
    return None


async def resolve_first_lesson_entry(
    db: AsyncSession,
    material_id: int,
    *,
    user_id: int,
    requested_chapter_id: int | None = None,
    goal_title: str | None = None,
    progress_checked: bool = False,
) -> dict[str, Any]:
    """Read-only DB wrapper for first-lesson entry selection (zero LLM calls, zero plan writes)."""
    from app.models.chat import ChatConversation

    material = (await db.execute(select(
        Material.id, Material.title, Material.outline_status, Material.content_status, Material.dynamic_roadmap_json,
    ).where(
        Material.id == int(material_id),
        Material.user_id == int(user_id),
    ))).one_or_none()
    if material is None:
        raise ValueError("资料不存在")

    chapters = (await db.execute(select(
        Chapter.id, Chapter.material_id, Chapter.order_index, Chapter.title, Chapter.content_status,
        Chapter.source_start, Chapter.source_end, Chapter.page_start, Chapter.page_end,
        func.substr(Chapter.content, 1, 1600).label("content"),
    ).where(
        Chapter.material_id == int(material_id),
    ).order_by(Chapter.order_index, Chapter.id))).all()

    existing_chapter_id: int | None = None
    chapter_ids = [int(ch.id) for ch in chapters]
    if requested_chapter_id is not None and requested_chapter_id not in chapter_ids:
        raise ValueError("章节不存在")
    if chapter_ids and requested_chapter_id is None and not progress_checked:
        existing_chapter_id = await db.scalar(
            select(ChapterLearningState.chapter_id)
            .where(
                ChapterLearningState.user_id == int(user_id),
                ChapterLearningState.chapter_id.in_(chapter_ids),
                or_(ChapterLearningState.last_conversation_id.is_(None), select(ChatConversation.id).where(
                    ChatConversation.user_id == user_id, ChatConversation.is_archived.is_(False),
                    ChatConversation.id == ChapterLearningState.last_conversation_id,
                    ChatConversation.chapter_id == ChapterLearningState.chapter_id,
                ).exists()),
            )
            .order_by(ChapterLearningState.updated_at.desc(), ChapterLearningState.id.desc())
            .limit(1)
        )
        if existing_chapter_id is None:
            existing_chapter_id = await db.scalar(select(ChatConversation.chapter_id).where(
                ChatConversation.user_id == user_id, ChatConversation.is_archived.is_(False),
                ChatConversation.chapter_id.in_(chapter_ids),
            ).order_by(ChatConversation.updated_at.desc(), ChatConversation.id.desc()).limit(1))

    outline_status = str(material.outline_status or "").strip().casefold()
    content_status = str(material.content_status or "").strip().casefold()
    if outline_status == "scanned":
        parse_status = "scanned"
    elif content_status == "failed" or outline_status == "failed":
        parse_status = "failed"
    elif content_status == "partial":
        parse_status = "partial"
    else:
        parse_status = "ready"

    if not chapters and parse_status not in ("scanned", "failed"):
        prefix = await db.scalar(select(func.substr(Material.content, 1, 16_000)).where(
            Material.id == material_id, Material.user_id == user_id))
        entry = _unchaptered_lesson(prefix or "", material.id, material.title, parse_status)
        if entry:
            return entry

    # A saved roadmap may reorder readable body chapters, never front matter.
    roadmap_reason = None
    if not existing_chapter_id and not requested_chapter_id and material.dynamic_roadmap_json:
        try:
            data = json.loads(material.dynamic_roadmap_json)
        except (TypeError, ValueError):
            data = None
        steps = data.get("steps") if isinstance(data, dict) else None
        by_id = {ch.id: ch for ch in chapters}
        for step in steps if isinstance(steps, list) else ():
            cid = step.get("chapter_id") if isinstance(step, dict) else None
            ch = by_id.get(cid) if type(cid) is int else None
            if ch and _has_readable_text(ch, strict_substantive=False) and _classify_section_role(ch.title, ch.content) == "body":
                requested_chapter_id = ch.id
                roadmap_reason = str(step.get("reason") or "按推荐顺序从这一节开始。")
                break
    entry = select_first_lesson_entry(
        chapters,
        existing_chapter_id=int(existing_chapter_id) if existing_chapter_id is not None else None,
        requested_chapter_id=int(requested_chapter_id) if requested_chapter_id is not None else None,
        parse_status=parse_status,
        material_id=int(material.id),
        material_title=material.title,
        goal_title=goal_title,
    )
    if roadmap_reason:
        entry.update(selection_reason="saved_roadmap", roadmap_reason=roadmap_reason)
    return entry
