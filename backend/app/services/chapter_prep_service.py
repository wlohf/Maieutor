"""Transactional priorities for native PDF chapter preparation (no AI calls)."""
from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import re
from types import SimpleNamespace
from typing import Any, Sequence
import weakref

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.material import Chapter, ChapterLearningState, ChapterPrepJob, Material
from app.models.progress import MaterialProfile
from app.services.chapter_source import is_legacy_summary, looks_like_summary, profile_chapters, source_slice
from app.services.material_workspace_service import is_reference_heading, material_route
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


def _entry_steps(material, chapters) -> list[dict]:
    """Use validated routes. Only entry and PDF warmup also accept legacy TOC hints."""
    try:
        value = json.loads(material.dynamic_roadmap_json or 'null')
    except (ValueError, TypeError):
        value = None
    if isinstance(value, dict) and value.keys() == {'steps'} and isinstance(value['steps'], list):
        titles = {ch.id: ch.title for ch in chapters}
        seen = set()
        for step in value['steps']:
            cid = step.get('chapter_id') if isinstance(step, dict) else None
            if (type(cid) is not int or cid not in titles or cid in seen
                    or step.get('title', titles[cid]) != titles[cid]
                    or not isinstance(step.get('skippable', False), bool)):
                break
            seen.add(cid)
        else:
            if seen:
                return value['steps']
    return material_route(material, chapters)['steps']


def chapter_prefetch_order(material: Material, chapters: list[Chapter], current_id: int) -> list[Chapter]:
    """Follow the same backbone as the workspace; children stay with their siblings."""
    by_id = {int(ch.id): ch for ch in chapters}
    steps = _entry_steps(material, chapters)
    route = [step['chapter_id'] for step in steps]
    skip = {step['chapter_id'] for step in steps if step.get('skippable')}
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
            and not (ch.content or "").startswith("[P.")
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
        if (ch.content or "").startswith("[P."):
            continue  # OCR owns page retries; a native worker cannot complete a missing scan.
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
_TOC_LINE_RE = re.compile(r"^.{1,60}(?:\.{2,}|…+|\s{2,})\s*\d+\s*$")


def _chapter_field(ch: Any, name: str, default: Any = None) -> Any:
    if isinstance(ch, dict):
        return ch.get(name, default)
    return getattr(ch, name, default)


def _normalize_excerpt(content: str, *, max_chars: int = 280) -> str:
    # Line breaks end Markdown headings and indentation carries list structure.
    # Only use blank lines to choose the preview boundary; keep the source inside it.
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    paragraphs = re.split(r"\n(?:[ \t]*\n)+", text, maxsplit=2)
    out = paragraphs[0]
    if len(out.strip()) < 80 and len(paragraphs) > 1:
        out = f"{out}\n\n{paragraphs[1]}"
    out = out.rstrip()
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


_PANDOC_HEADING_ATTR_RE = re.compile(r"(?:\s+\{(?:[#.][^}\r\n]+|-)\})+\s*$")


def _clean_heading_title(title: str | None) -> str:
    clean = " ".join(str(title or "").split()).strip()
    clean = _PANDOC_HEADING_ATTR_RE.sub("", clean).strip()
    return clean.rstrip("#").strip()


def _classify_section_role(title: str, content: str) -> str:
    clean_title = _clean_heading_title(title)
    if _is_copyright_or_title_page(clean_title, content):
        return "copyright"
    if _PREFACE_TOC_RE.search(clean_title) or _is_pure_toc_content(content) or re.match(
        r"^(?:第[一二三四五六七八九十\d]+版|新版|原书|译者)?(?:前言|序言|自序|致谢|目录)", clean_title,
    ):
        return "preface"
    if is_reference_heading(clean_title):
        return "appendix"
    return "body"


_PLACEHOLDER_CHAPTER_BODIES = frozenset({"系统自动创建章节"})


def _is_placeholder_chapter(ch: Any) -> bool:
    clean = " ".join(str(_chapter_field(ch, "content", "") or "").split()).strip()
    return clean in _PLACEHOLDER_CHAPTER_BODIES


def _has_readable_text(ch: Any, *, strict_substantive: bool = True) -> bool:
    status = str(_chapter_field(ch, "content_status", "ready") or "ready").strip().casefold()
    raw_content = str(_chapter_field(ch, "content", "") or "")
    clean = " ".join(raw_content.split()).strip()
    if status in {"scanned", "failed", "error"} and not clean:
        return False
    if not clean or clean in _PLACEHOLDER_CHAPTER_BODIES:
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
    coach_route = f"/?material_id={material_id}" if material_id is not None else "/"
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

    # A missing source must not silently move a selected chapter or a personal stop.
    for cid, reason in ((requested_chapter_id, 'requested_chapter'), (existing_chapter_id, 'existing_progress')):
        if cid is None or int(cid) not in by_id:
            continue
        chosen = by_id[int(cid)]
        if not _has_readable_text(chosen, strict_substantive=False):
            ch_status = str(_chapter_field(chosen, 'content_status') or norm_status).casefold()
            return _build_recovery_entry(
                parse_status=ch_status if ch_status in {'scanned', 'failed', 'error'} else 'unreadable',
                selection_reason=f'{reason}_unreadable', material_id=resolved_material_id,
                chapter_id=int(cid), chapter_title=_chapter_field(chosen, 'title'),
            )
        selection_reason = reason
        break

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

    # 3b. Standalone preface/intro document fallback: if there is no substantive body
    # chapter at all (and the material is not scanned/failed), allow entering a
    # substantive non-TOC, non-copyright preface chapter instead of stranding the learner.
    if (
        chosen is None
        and norm_status not in {"scanned", "failed", "error"}
        and not any(str(_chapter_field(ch, "content_status", "") or "").casefold() == "scanned" for ch in ordered)
    ):
        for ch in ordered:
            if not _has_readable_text(ch, strict_substantive=True):
                continue
            title = str(_chapter_field(ch, "title", "") or "")
            content = str(_chapter_field(ch, "content", "") or "")
            if _classify_section_role(title, content) == "preface" and not _is_pure_toc_content(content):
                chosen = ch
                selection_reason = "first_substantive_preface"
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
    ch_title = _clean_heading_title(_chapter_field(chosen, "title", "")) or f"第 {ch_id} 节"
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

    route = f"/materials/{effective_mid}?chapter_id={ch_id}" if effective_mid is not None else f"/?chapter_id={ch_id}"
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
    candidates = [(_clean_heading_title(heading[1]) or heading[1].strip(),
                   content[heading.end():headings[i + 1].start() if i + 1 < len(headings) else None],
                   heading.end()) for i, heading in enumerate(headings)] or [(_clean_heading_title(title) or title, content, 0)]

    def _build_entry(heading: str, body: str, offset: int, section_role: str) -> dict[str, Any]:
        excerpt = _normalize_excerpt(body)
        return {
            "status": "partial_ready", "parse_status": parse_status, "selection_reason": "first_readable_excerpt",
            "chapter_id": None, "chapter_title": heading, "section_role": section_role, "excerpt": excerpt,
            "source_position": {"material_id": material_id, "material_title": title, "chapter_id": None,
                                "source_start": offset, "source_end": offset + len(body)},
            "action": {"kind": "start_first_lesson", "label": "进入首课", "material_id": material_id,
                       "route": f"/?material_id={material_id}&reader=1", "auto_send": False,
                       "prompt_preview": f"先用一个例子讲清「{heading[:80]}」的核心问题。"},
            "requires_goal": False, "requires_whole_book_plan": False, "auto_send_prompt": False,
            "recovery_options": [],
        }

    for heading, body, offset in candidates:
        if _classify_section_role(heading, body) != "body" or not _has_readable_text({"title": heading, "content": body}):
            continue
        return _build_entry(heading, body, offset, "body")

    # Standalone preface/intro document fallback (e.g. a dedicated "00-前言.md" file):
    # only used when no body section exists, still rejecting copyright pages and pure TOCs.
    for heading, body, offset in candidates:
        if (
            _classify_section_role(heading, body) == "preface"
            and not _is_pure_toc_content(body)
            and _has_readable_text({"title": heading, "content": body}, strict_substantive=True)
        ):
            return _build_entry(heading, body, offset, "preface")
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
        Material.file_type, Material.user_id, Material.page_count,
    ).where(
        Material.id == int(material_id),
        Material.user_id == int(user_id),
    ))).one_or_none()
    if material is None:
        raise ValueError("资料不存在")

    chapters = (await db.execute(select(
        Chapter.id, Chapter.material_id, Chapter.parent_id, Chapter.order_index, Chapter.title, Chapter.content_status,
        Chapter.source_start, Chapter.source_end, Chapter.page_start, Chapter.page_end,
        func.substr(Chapter.content, 1, 1600).label("content"),
    ).where(
        Chapter.material_id == int(material_id),
    ).order_by(Chapter.order_index, Chapter.id))).all()

    # Check legacy notes against their old serializer and OCR against the cache.
    suspected = {ch.id for ch in chapters if looks_like_summary(ch.content)}
    slices = [ch for ch in chapters if not (ch.content or '').strip()
              and ch.source_start is not None and ch.source_end is not None]
    is_pdf = (material.file_type or "").lower().lstrip(".") == "pdf"
    clean = {}
    if suspected or slices:
        parent = await db.get(Material, material_id)
        clean.update({ch.id: source_slice(parent, ch) for ch in slices})
    if suspected:
        rows = (await db.scalars(select(Chapter).where(
            Chapter.material_id == material_id, Chapter.id.in_(suspected),
        ))).all()
        raw = await db.scalar(select(MaterialProfile.structure_json).where(MaterialProfile.material_id == material_id))
        summaries = profile_chapters(raw, parent)
        clean.update({ch.id: source_slice(parent, ch) for ch in rows
                      if is_legacy_summary(ch, parent, summaries.get(ch.title, {}))})
    ocr_statuses = {}
    ocr = {ch.id for ch in chapters if is_pdf and (clean.get(ch.id, ch.content) or "").startswith("[P.")}
    if ocr:
        from app.services.pdf_ocr_service import filtered_ocr_bodies, ocr_projection_status
        bodies = dict((await db.execute(select(Chapter.id, Chapter.content).where(
            Chapter.material_id == material_id, Chapter.id.in_(ocr),
        ))).all())
        bodies.update({cid: clean[cid] for cid in ocr if cid in clean})
        clean_ocr = await filtered_ocr_bodies(db, material, bodies)
        clean.update(clean_ocr)
        page_ranges = {ch.id: (ch.page_start, ch.page_end) for ch in chapters if ch.id in ocr}
        ocr_statuses = {
            cid: ocr_projection_status(body, page_start=page_ranges[cid][0] or 1,
                                      page_end=page_ranges[cid][1] or page_ranges[cid][0])
            for cid, body in clean_ocr.items()
        }
    if clean:
        chapters = [SimpleNamespace(**{**ch._mapping, "content": clean[ch.id][:1600],
                                       "content_status": ocr_statuses.get(ch.id, ch.content_status)})
                    if ch.id in clean else ch for ch in chapters]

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
    if content_status == "partial" or any(status == "partial" for status in ocr_statuses.values()):
        parse_status = "partial"
    elif outline_status == "scanned":
        parse_status = "scanned"
    elif content_status == "failed" or outline_status == "failed":
        parse_status = "failed"
    else:
        parse_status = "ready"

    async def _try_material_content_fallback() -> dict[str, Any] | None:
        fallback_status = parse_status
        prefix = await db.scalar(select(func.substr(Material.content, 1, 16_000)).where(
            Material.id == material_id, Material.user_id == user_id))
        if is_pdf and (prefix or "").startswith("[P."):
            from app.services.pdf_ocr_service import filtered_ocr_bodies, ocr_projection_status
            parent = await db.get(Material, material_id)
            clean_material = await filtered_ocr_bodies(
                db, parent, {int(parent.id): parent.content or ""},
            )
            body = clean_material.get(int(parent.id), parent.content or "")
            if ocr_projection_status(body, page_end=parent.page_count) != "extracted":
                fallback_status = "partial" if body else "scanned"
            prefix = body[:16_000]
        return _unchaptered_lesson(prefix or "", material.id, material.title, fallback_status)

    if (not chapters or all(_is_placeholder_chapter(ch) for ch in chapters)) and requested_chapter_id is None and parse_status not in ("scanned", "failed"):
        entry = await _try_material_content_fallback()
        if entry:
            return entry

    # Resolve the required step before testing readability, never substituting a
    # later chapter just because it already has a cached body.
    roadmap_reason = None
    if not existing_chapter_id and not requested_chapter_id and material.dynamic_roadmap_json:
        by_id = {ch.id: ch for ch in chapters}
        steps = _entry_steps(material, chapters)
        for step in steps:
            if step.get('skippable'):
                continue
            ch = by_id[step['chapter_id']]
            if _classify_section_role(ch.title, ch.content) == "body":
                requested_chapter_id = ch.id
                roadmap_reason = str(step.get("reason") or "按推荐顺序从这一节开始。")
                break
        else:
            # A route of optional references is not an instruction to start one.
            optional = {step['chapter_id'] for step in steps if step.get('skippable')}
            chapters = [ch for ch in chapters if ch.id not in optional and ch.parent_id not in optional]
    entry = select_first_lesson_entry(
        chapters,
        existing_chapter_id=int(existing_chapter_id) if existing_chapter_id is not None else None,
        requested_chapter_id=int(requested_chapter_id) if requested_chapter_id is not None else None,
        parse_status=parse_status,
        material_id=int(material.id),
        material_title=material.title,
        goal_title=goal_title,
    )
    if (
        entry["action"] is None
        and requested_chapter_id is None
        and existing_chapter_id is None
        and roadmap_reason is None
        and parse_status not in ("scanned", "failed")
        and not any(str(_chapter_field(ch, "content_status", "") or "").casefold() == "scanned" for ch in chapters)
        and not any(_has_readable_text(ch, strict_substantive=True) for ch in chapters)
    ):
        # Legacy placeholder chapters (e.g. "未分类: 系统自动创建章节") should not block
        # entering a document whose full Material.content is already extracted and readable.
        fallback_entry = await _try_material_content_fallback()
        if fallback_entry:
            return fallback_entry
    if roadmap_reason and entry['action']:
        entry.update(selection_reason="saved_roadmap", roadmap_reason=roadmap_reason)
    elif roadmap_reason:
        entry['selection_reason'] = 'saved_roadmap_unreadable'
    return entry
