"""Deterministic book-outline mindmap builder and programmatic cross-chapter merger.

Zero LLM calls: chapter subtrees are merged purely from each chapter's saved
fine-grained ``mindmap_source`` so the full-book mindmap never hallucinates or
overwrites user-edited notes.
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

_FENCE_OPEN_RE = re.compile(r"^\s*```(?:mermaid|mindmap)?\s*\n?", re.I)
_FENCE_CLOSE_RE = re.compile(r"\n?\s*```\s*$")
_ROOT_WRAP_RE = re.compile(
    r"^(?:[a-zA-Z_][\w-]*)?\s*(?:\(\((.+?)\)\)|\(\[(.+?)\]\)|\{\{(.+?)\}\}|\[(.+?)\]|\((.+?)\))$"
)
_FORBIDDEN_LABEL_CHARS = re.compile(r'[\r\n\t`]+')
_BRACKET_MAP = str.maketrans({
    "(": "（",
    ")": "）",
    "[": "【",
    "]": "】",
    "{": "｛",
    "}": "｝",
    '"': "'",
})


_NON_KNOWLEDGE_EXACT_LABELS = frozenset({
    "研究延伸", "延伸阅读", "拓展阅读", "扩展阅读", "延伸思考", "拓展思考",
    "课后习题", "课后练习", "思考题", "练习题", "习题", "自测题", "动手实验",
    "实践练习", "实操演练", "代码示例", "案例演示", "参考资料", "参考文献",
    "延伸资料", "致谢", "附录", "本章练习", "本章小结", "本章总结", "小结与思考",
    "further reading", "references", "exercises", "appendix", "acknowledgments",
})
_NON_KNOWLEDGE_HEADING_RE = re.compile(
    r"^(?:"
    r"(?:动手|课后|实践|课堂|演示|代码)?实验\s*[\d一二三四五六七八九十]+(?:[\s.\-–—、,，与和及~至/]*[\d一二三四五六七八九十]+)*"
    r"|(?:案例|示例|例题|演练|练习|习题|思考题|任务)\s*[\d一二三四五六七八九十]+(?:[\s.\-–—、,，与和及~至/]*[\d一二三四五六七八九十]+)*"
    r"|(?:lab|experiment|example|exercise|demo)\s*[\d]+(?:[\s.\-–—,&and/]*[\d]+)*"
    r"|(?:研究延伸|延伸阅读|拓展阅读|扩展阅读|课后习题|思考题|参考文献|参考资料)(?:[:：].*)?"
    r")$",
    re.IGNORECASE,
)


def is_non_knowledge_mindmap_label(text: str | None) -> bool:
    """Return True for textbook experiments/exercises/reading-extension fluff that are not knowledge points."""
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return True
    # Strip optional leading section numbering like "2.3 " or "（一）"
    core = re.sub(r"^(?:第?\s*[\d一二三四五六七八九十]+(?:[.\-]\d+)*\s*[、.．:：\s]+|\([0-9一二三四五六七八九十]+\)\s*)", "", cleaned).strip()
    candidate = core or cleaned
    lowered = candidate.casefold()
    if lowered in _NON_KNOWLEDGE_EXACT_LABELS:
        return True
    if _NON_KNOWLEDGE_HEADING_RE.match(candidate):
        return True
    return False


def sanitize_mindmap_label(text: str | None, *, max_len: int = 44) -> str:
    """Clean a node label so Mermaid mindmap parsing never breaks on brackets/newlines."""
    raw = _FORBIDDEN_LABEL_CHARS.sub(" ", str(text or "")).strip()
    if not raw:
        return "未命名主题"
    cleaned = " ".join(raw.translate(_BRACKET_MAP).split())
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _strip_node_shape(raw_line: str) -> str:
    text = raw_line.strip()
    text = re.sub(r":::[\w-]+", "", text).strip()
    if not text or text.lower().startswith("::icon("):
        return ""
    m = _ROOT_WRAP_RE.match(text)
    if m:
        for group in m.groups():
            if group is not None:
                text = group.strip()
                break
    return sanitize_mindmap_label(text, max_len=64)


def normalize_mindmap_source(raw: str, *, fallback_root: str = "知识导图") -> str:
    """Strip markdown fences and normalize into a clean Mermaid ``mindmap`` block."""
    text = (raw or "").strip()
    text = _FENCE_OPEN_RE.sub("", text)
    text = _FENCE_CLOSE_RE.sub("", text).strip()
    if not text:
        return f"mindmap\n  root(({sanitize_mindmap_label(fallback_root)}))"

    raw_lines = [line.replace("\t", "  ").rstrip() for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return f"mindmap\n  root(({sanitize_mindmap_label(fallback_root)}))"

    if raw_lines[0].strip().lower() == "mindmap":
        body = raw_lines[1:]
    else:
        body = raw_lines

    if not body:
        return f"mindmap\n  root(({sanitize_mindmap_label(fallback_root)}))"

    # Normalize indentation relative to the minimum leading spaces in body.
    min_indent = min(len(line) - len(line.lstrip(" ")) for line in body)
    normalized: list[str] = ["mindmap"]
    for idx, line in enumerate(body):
        rel = max(0, (len(line) - len(line.lstrip(" "))) - min_indent)
        content = line.strip()
        if idx == 0:
            if not re.match(r"^root\s*\(\(", content):
                content = f"root(({_strip_node_shape(content) or sanitize_mindmap_label(fallback_root)}))"
            normalized.append("  " + content)
        else:
            indent_spaces = max(4, 2 + rel)
            normalized.append((" " * indent_spaces) + content)
    return "\n".join(normalized)


def _extract_mindmap_children(mindmap_source: str, *, base_indent: int) -> list[str]:
    """Extract child lines under the root node of a saved chapter mindmap."""
    normalized = normalize_mindmap_source(mindmap_source)
    lines = [line for line in normalized.splitlines() if line.strip()]
    if len(lines) <= 2:
        return []
    # lines[0] == "mindmap", lines[1] == "  root((...))", lines[2:] == children
    child_lines = lines[2:]
    min_child_indent = min(len(line) - len(line.lstrip(" ")) for line in child_lines)
    out: list[str] = []
    for line in child_lines:
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("::icon("):
            continue
        rel = max(0, (len(line) - len(line.lstrip(" "))) - min_child_indent)
        # Preserve nested hierarchy cleanly (2 spaces per depth step)
        level_step = max(0, round(rel / 2))
        clean = _strip_node_shape(stripped)
        if not clean:
            continue
        out.append((" " * (base_indent + level_step * 2)) + clean)
    return out


def _group_chapter_tree(chapters: Sequence) -> tuple[list, dict[int, list]]:
    """Split flat chapters into ordered top-level chapters + child mapping."""
    ordered = sorted(
        chapters,
        key=lambda ch: (
            getattr(ch, "order_index", 0) if getattr(ch, "order_index", None) is not None else 0,
            getattr(ch, "id", 0) or 0,
        ),
    )
    by_id = {getattr(ch, "id", None): ch for ch in ordered if getattr(ch, "id", None) is not None}
    roots: list = []
    children_map: dict[int, list] = {}
    for ch in ordered:
        pid = getattr(ch, "parent_id", None)
        if pid is not None and pid in by_id:
            children_map.setdefault(int(pid), []).append(ch)
        else:
            roots.append(ch)
    return roots, children_map


def build_book_outline_mindmap(material_title: str, chapters: Sequence) -> str:
    """Build a static whole-book skeleton Mermaid mindmap from the chapter tree."""
    root_label = sanitize_mindmap_label(material_title, max_len=40)
    lines = ["mindmap", f"  root(({root_label}))"]
    roots, children_map = _group_chapter_tree(chapters)
    if not roots:
        lines.append("    待拆解章节")
        return "\n".join(lines)

    for ch in roots[:60]:
        ch_label = sanitize_mindmap_label(getattr(ch, "title", ""), max_len=36)
        p_start = getattr(ch, "page_start", None)
        p_end = getattr(ch, "page_end", None)
        if p_start and p_end and p_end >= p_start:
            ch_label = f"{ch_label} P.{p_start}-{p_end}"
        elif p_start:
            ch_label = f"{ch_label} P.{p_start}"
        lines.append(f"    {sanitize_mindmap_label(ch_label, max_len=44)}")
        ch_id = getattr(ch, "id", None)
        for sub in (children_map.get(int(ch_id), []) if ch_id is not None else [])[:16]:
            lines.append(f"      {sanitize_mindmap_label(getattr(sub, 'title', ''), max_len=36)}")
    return "\n".join(lines)


def merge_material_mindmaps(material_title: str, chapters: Sequence) -> dict:
    """Programmatically splice every studied chapter's fine-grained mindmap into the full book map.

    - Studied chapters (with ``mindmap_source``) expand their full fine-grained subtree.
    - Unstudied chapters keep their chapter title (and any sub-chapter titles) as clean placeholders.
    - Purely deterministic: zero LLM calls and zero risk of hallucination.
    """
    root_label = sanitize_mindmap_label(material_title, max_len=40)
    lines = ["mindmap", f"  root(({root_label}))"]
    roots, children_map = _group_chapter_tree(chapters)

    chapters_with_mindmap = 0
    total_chapters = len(list(chapters))

    for ch in roots[:60]:
        ch_label = sanitize_mindmap_label(getattr(ch, "title", ""), max_len=40)
        lines.append(f"    {ch_label}")
        ch_src = (getattr(ch, "mindmap_source", None) or "").strip()
        ch_id = getattr(ch, "id", None)
        subs = children_map.get(int(ch_id), []) if ch_id is not None else []

        if ch_src:
            chapters_with_mindmap += 1
            sub_lines = _extract_mindmap_children(ch_src, base_indent=6)
            if sub_lines:
                lines.extend(sub_lines)
            elif not subs:
                lines.append("      已完成本章梳理")

        for sub in subs[:20]:
            sub_label = sanitize_mindmap_label(getattr(sub, "title", ""), max_len=36)
            lines.append(f"      {sub_label}")
            sub_src = (getattr(sub, "mindmap_source", None) or "").strip()
            if sub_src:
                chapters_with_mindmap += 1
                nested = _extract_mindmap_children(sub_src, base_indent=8)
                lines.extend(nested)

    if not roots:
        lines.append("    待拆解章节")

    return {
        "merged_mindmap_source": "\n".join(lines),
        "chapters_with_mindmap": chapters_with_mindmap,
        "total_chapters": total_chapters,
    }
