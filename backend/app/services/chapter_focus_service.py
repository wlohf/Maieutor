"""Phase 2 T2.3 single-chapter focused context builder for Coach conversations.

Guarantees:
  1. Strict context isolation: ONLY loads the active chapter (or sub-chapter) content,
     lazily extracting its PDF page range on demand (< 3s) without loading the whole book.
  2. Global orientation anchor: prepends a <= 350-char whole-book positioning anchor
     (book title, chapter index, previous/next chapter names, AI route rationale).
  3. Dual-entry teaching strategy:
     - ``guided``: build/show fine-grained chapter mindmap + start plain-language node #1.
     - ``diagnostic``: immediately emit a 2-3 question ``present_question_set`` form card
       to skip mastered points and focus strictly on gaps.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.material import Chapter, Material
from app.services.material_service import MaterialService
from app.utils.error_safety import safe_exception_summary
from app.utils.prompt_safety import wrap_untrusted_context

logger = logging.getLogger(__name__)

_MAX_CHAPTER_CONTEXT_CHARS = 18_000


def _route_note_for_chapter(material: Material, chapter_id: int) -> str:
    if not material.dynamic_roadmap_json:
        return ""
    try:
        route = json.loads(material.dynamic_roadmap_json)
        steps = route.get("steps") if isinstance(route, dict) else None
        if not isinstance(steps, list):
            return ""
        for step in steps:
            if isinstance(step, dict) and step.get("chapter_id") == chapter_id:
                reason = str(step.get("reason") or "").strip()
                if reason:
                    return reason[:120]
    except Exception:
        return ""
    return ""


async def build_chapter_focus_context(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
    study_mode: Optional[str] = None,
    is_opening_turn: bool = False,
) -> Optional[dict[str, Any]]:
    """Load strictly focused context for one chapter bound to a conversation."""
    row = (
        await db.execute(
            select(Chapter, Material)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id == int(chapter_id), Material.user_id == int(user_id))
        )
    ).first()
    if row is None:
        return None

    chapter, material = row
    sibling_query = (
        select(Chapter)
        .where(
            Chapter.material_id == int(material.id),
            Chapter.parent_id == chapter.parent_id,
        )
        .order_by(Chapter.order_index.asc(), Chapter.id.asc())
    )
    siblings = list((await db.scalars(sibling_query)).all())
    pos_idx = next((i for i, ch in enumerate(siblings) if int(ch.id) == int(chapter.id)), 0)
    prev_title = siblings[pos_idx - 1].title if pos_idx > 0 else "无（本书起始章）"
    next_title = siblings[pos_idx + 1].title if pos_idx + 1 < len(siblings) else "无（本书末章）"

    # Lazily extract ONLY this chapter's PDF pages / slice on demand.
    subchapters: list[dict[str, Any]] = []
    is_scanned = False
    try:
        extracted = await MaterialService(db).ensure_chapter_content(
            int(material.id), int(chapter.id), user_id=int(user_id)
        )
        chapter_text = str(extracted.get("content") or "")
        subchapters = list(extracted.get("subchapters") or [])
        is_scanned = bool(extracted.get("is_scanned"))
    except Exception as exc:
        logger.warning("章节聚焦懒提取降级 chapter=%s: %s", chapter_id, safe_exception_summary(exc))
        chapter_text = chapter.content or ""

    # 1. Whole-book positioning anchor (strictly <= 350 chars).
    page_span = (
        f"（第 {chapter.page_start}–{chapter.page_end} 页）"
        if chapter.page_start and chapter.page_end
        else ""
    )
    route_reason = _route_note_for_chapter(material, int(chapter.id))
    anchor_lines = [
        f"所属资料：《{material.title}》（第 {pos_idx + 1}/{max(1, len(siblings))} 节）",
        f"当前聚焦章节：{chapter.title}{page_span}",
        f"上一章：{prev_title} ｜ 下一章：{next_title}",
    ]
    if route_reason:
        anchor_lines.append(f"路线定位：{route_reason}")
    book_anchor = "\n".join(anchor_lines)[:350]

    # 2. Study-mode instruction.
    mode = (study_mode or "free").strip().lower()
    if mode == "guided":
        mode_instruction = (
            "【当前模式：从头带我学（零基础）】\n"
            + (
                "- 这是本章开场：先输出一张**细粒度本章思维导图**（使用 ```mermaid\\nmindmap``` 代码块，"
                "叶节点禁止写“概念介绍/基本原理/概述”等空泛词，必须具体到核心定义、关键机制、适用条件、易混边界或典型反例），"
                "然后直接用 ≤200 字大白话 + 现实小例子开讲第 1 个核心子节点，并在末尾抛 1 个小步反问。\n"
                if is_opening_turn
                else "- 按本章细粒度节点循序推进：每轮只聚焦 1 个小节点，大白话讲透后用小步反问或 `present_question_set` 检验，严禁跑偏去讲其他章节。\n"
            )
        )
    elif mode == "diagnostic":
        mode_instruction = (
            "【当前模式：我学过，直接测漏】\n"
            + (
                "- 这是本章测漏开场：**必须立即调用 `present_question_set` 工具**向用户发出 2~3 道覆盖本章核心重点与高频易错点的表单题目"
                "（建议混合 `single_choice` / `boolean` / `free_text`），正文只用 1~2 句话说明“先用这几道小题定位掌握盲区”，不要提前剧透答案。\n"
                if is_opening_turn
                else "- 根据用户提交的表单作答逐题判别：答对的知识点直接标为已过关并跳过，集中精力精讲暴露出的薄弱缺口，并给出对比总结。\n"
            )
        )
    else:
        mode_instruction = (
            "【当前模式：单章聚焦精读】\n"
            "- 严格围绕当前章节内容答疑与精讲；如需解释与其他章节的联系，仅用全书定位锚点点到为止，不要展开无关章节。\n"
        )

    # 3. Assemble strict single-chapter body.
    sections: list[str] = [
        "[单章聚焦学习上下文]",
        "[全书定位锚点]",
        book_anchor,
        "[/全书定位锚点]",
        mode_instruction.strip(),
    ]
    if chapter.mindmap_source and chapter.mindmap_source.strip():
        sections.append(
            "[本章已有细粒度思维导图]\n"
            + wrap_untrusted_context(
                "本章导图源码", chapter.mindmap_source[:3000], source=f"chapter:{chapter.id}:mindmap"
            )
            + "\n[/本章已有细粒度思维导图]"
        )
    if subchapters:
        sub_list = "\n".join(
            f"- {sub['title']}" + (f" (P.{sub['page_start']}-{sub['page_end']})" if sub.get("page_start") else "")
            for sub in subchapters[:12]
        )
        sections.append(f"[本章已自动拆分的子小节]\n{sub_list}\n[/本章已自动拆分的子小节]")

    if is_scanned and not chapter_text.strip():
        sections.append(
            "[扫描版 PDF 提示] 当前章节页码未检测到可选文字层（纯图片扫描版）。"
            "请提醒学习者可直接截图粘贴当前学习页到对话中（或上传带文字层 PDF / Markdown），你再结合图片内容逐节精讲。"
        )
    elif chapter_text.strip():
        sections.append(
            "[本章精读原文]\n"
            + wrap_untrusted_context(
                f"章节原文：{chapter.title}",
                chapter_text[:_MAX_CHAPTER_CONTEXT_CHARS],
                source=f"material:{material.id}#chapter:{chapter.id}",
                max_chars=_MAX_CHAPTER_CONTEXT_CHARS,
            )
            + "\n[/本章精读原文]"
        )
    sections.append("[/单章聚焦学习上下文]")

    return {
        "material_id": int(material.id),
        "material_title": material.title,
        "chapter_id": int(chapter.id),
        "chapter_title": chapter.title,
        "page_start": chapter.page_start,
        "page_end": chapter.page_end,
        "is_scanned": is_scanned,
        "prompt_block": "\n".join(sections),
        "detected_material": {
            "id": int(material.id),
            "title": material.title,
            "chapter_id": int(chapter.id),
            "chapter_title": chapter.title,
            "pages": (
                list(range(int(chapter.page_start), min(int(chapter.page_end or chapter.page_start) + 1, int(chapter.page_start) + 6)))
                if chapter.page_start
                else []
            ),
        },
    }
