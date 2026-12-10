"""User-scoped note context retrieval for chat and motivation prompts."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.retrieval_router import RetrievalHit, RetrievalRouter
from app.utils.prompt_safety import wrap_untrusted_context


_MARKDOWN_RE = re.compile(r"(```.*?```|`[^`]*`)|(?P<image>!\[[^\]]*\]\([^)]+\))|\[[^\]]*\]\([^)]+\)|[#>*_\-]+", re.S)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NoteContextHit:
    id: int
    title: str
    excerpt: str
    tags: list[str]
    score: float
    reason: str
    updated_at: datetime | None = None
    retrieval_mode: str = "unknown"


def _compact_text(value: Any, *, limit: int | None = None) -> str:
    text = str(value or "")
    text = _MARKDOWN_RE.sub(lambda m: m.group("image") or " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit is not None and len(text) > limit:
        return text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _context_item_to_note_hit(item: RetrievalHit) -> NoteContextHit:
    metadata = item.metadata if isinstance(item.metadata, dict) else {}
    raw_tags = metadata.get("tags", [])
    tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()][:8] if isinstance(raw_tags, list) else []
    updated_at = metadata.get("updated_at")
    if not isinstance(updated_at, datetime):
        updated_at = None
    return NoteContextHit(
        id=int(item.source_id),
        title=_compact_text(item.title or "未命名笔记", limit=80),
        excerpt=_compact_text(item.excerpt),
        tags=tags,
        score=float(item.score or 0.0),
        reason=str(metadata.get("reason") or ""),
        updated_at=updated_at,
        retrieval_mode=str(metadata.get("retrieval_mode") or "unknown"),
    )


async def search_note_context(
    db: AsyncSession,
    *,
    user_id: int,
    query: str,
    limit: int = 3,
) -> list[NoteContextHit]:
    """Return ranked current-user note excerpts through the ContextStore boundary."""
    if not str(query or "").strip():
        return []
    try:
        response = await RetrievalRouter(db).search_with_diagnostics(
            query,
            user_id=user_id,
            top_k=max(1, min(int(limit or 3), 12)),
            source_types=("note",),
        )
        if "note" in response.diagnostics.degraded_sources:
            raise RuntimeError("note retrieval failed")
        items = response.hits
    except Exception:
        logger.warning(
            "event=contextstore.retrieve status=failure source_types=note",
        )
        raise

    hits = [_context_item_to_note_hit(item) for item in items if item.source_type == "note"]
    retrieval_mode = hits[0].retrieval_mode if hits else "unknown"
    logger.info(
        "event=contextstore.retrieve status=success source_types=note result_count=%s retrieval_mode=%s",
        len(hits),
        retrieval_mode,
    )
    return hits


def build_note_context_prompt(hits: list[NoteContextHit], *, max_chars: int = 5000) -> str:
    if not hits:
        return ""

    blocks: list[str] = []
    source_ids: list[str] = []
    for index, hit in enumerate(hits, start=1):
        source_ids.append(str(hit.id))
        tags = "、".join(hit.tags) if hit.tags else "无"
        blocks.append(
            "\n".join(
                [
                    f"[{index}] 笔记ID: {hit.id}（来源角色: 用户个人笔记·学习者输出，非权威教材）",
                    f"标题: {hit.title}",
                    f"标签: {tags}",
                    f"匹配原因: {hit.reason}",
                    f"摘录: {hit.excerpt}",
                ]
            )
        )

    payload = "\n\n".join(blocks)
    wrapped = wrap_untrusted_context(
        "用户相关笔记摘录",
        payload,
        source=f"notes:{','.join(source_ids)}",
        max_chars=max_chars,
    )
    return (
        "\n\n以下是启问从当前用户个人笔记中检索到的相关摘录（属于学习者自己的理解输出，非权威真值基准）。"
        "请结合权威学习资料同步参考与对比：若用户笔记存在遗漏、前提边界缺失或概念偏差，"
        "请以权威学习资料为准，通过反例或温和追问引导用户自行发现并完善，切勿把个人笔记当作标准答案或课程路线依据；"
        "不要虚构不存在的笔记标题、原文或学习进度。如果引用用户笔记，请用克制、具体的表达，并说明这是来自用户笔记的线索。\n"
        f"{wrapped}"
    )


def to_note_context_indicators(hits: list[NoteContextHit]) -> list[dict]:
    return [
        {
            "id": hit.id,
            "title": hit.title,
            "excerpt": _compact_text(hit.excerpt, limit=180),
            "tags": hit.tags,
            "reason": hit.reason,
            "score": round(hit.score, 3),
            "retrieval_mode": hit.retrieval_mode,
        }
        for hit in hits
    ]
