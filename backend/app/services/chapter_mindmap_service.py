"""Deterministic book-outline mindmap builder and programmatic cross-chapter merger.

Zero LLM calls: chapter subtrees are merged purely from each chapter's saved
fine-grained ``mindmap_source`` so the full-book mindmap never hallucinates or
overwrites user-edited notes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

_FENCE_OPEN_RE = re.compile(r"^\s*```(?:mermaid|mindmap)?\s*\n?", re.I)
_FENCE_CLOSE_RE = re.compile(r"\n?\s*```\s*$")
_ROOT_WRAP_RE = re.compile(
    r"^(?:[a-zA-Z_][\w-]*)?\s*(?:\(\((.+?)\)\)|\(\[(.+?)\]\)|\{\{(.+?)\}\}|\[(.+?)\]|\((.+?)\))$"
)
_STANDALONE_CLASS_RE = re.compile(r"^:::[\w-]+$")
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
    r"(?:动手|课后|实践|课堂|演示|代码)?实验\s*[\d一二三四五六七八九十]+(?:[\s.\-–—、,，与和及~至/]*[\d一二三四五六七八九十]+)*(?:[:：].*)?"
    r"|(?:案例|示例|例题|演练|练习|习题|思考题|任务)\s*[\d一二三四五六七八九十]+(?:[\s.\-–—、,，与和及~至/]*[\d一二三四五六七八九十]+)*(?:[:：].*)?"
    r"|(?:lab|experiment|example|exercise|demo)\s*[\d]+(?:[\s.\-–—,&and/]*[\d]+)*(?:[:：].*)?"
    r"|(?:研究延伸|延伸阅读|拓展阅读|扩展阅读|课后习题|思考题|参考文献|参考资料)(?:[:：].*)?"
    r")$",
    re.IGNORECASE,
)


def is_non_knowledge_mindmap_label(text: str | None) -> bool:
    """Return True for textbook experiments/exercises/reading-extension fluff that are not knowledge points."""
    cleaned = " ".join(str(text or "").split()).strip()
    if not cleaned:
        return True
    # Strip optional leading section numbering like "2.3 ", "第2章 ", "(1) ", or "（一）"
    core = re.sub(
        r"^(?:第?\s*[\d一二三四五六七八九十]+(?:[.\-]\d+)*\s*(?:[章节讲课回篇部卷]\s*)?[、.．:：\s]+|[(（][0-9一二三四五六七八九十]+[)）]\s*)",
        "",
        cleaned,
    ).strip()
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
    if not text or text.lower().startswith("::icon(") or text.startswith("%%"):
        return ""
    m = _ROOT_WRAP_RE.match(text)
    if m:
        for group in m.groups():
            if group is not None:
                text = group.strip()
                break
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    if len(text) >= 2 and text[0] == "`" and text[-1] == "`":
        text = text[1:-1].strip()
    if not text:
        return ""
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


@dataclass
class _MindmapComment:
    raw_line: str


@dataclass
class _MindmapNode:
    raw_line: str
    indent: int
    label: str
    is_root: bool = False
    decorators: list[str] = field(default_factory=list)
    entries: list[_MindmapNode | _MindmapComment] = field(default_factory=list)


def prune_non_knowledge_mindmap_source(
    mindmap_source: str,
    *,
    fallback_root: str = "知识导图",
) -> str:
    """Prune non-knowledge leaves and emptied non-knowledge branches from a Mermaid ``mindmap``.

    - Never removes the root node.
    - Preserves valid knowledge nodes, hierarchy, indentation, shapes, CSS classes,
      ``::icon(...)`` decorators, and ``%%`` comments.
    - Deterministic and idempotent.
    """
    normalized = normalize_mindmap_source(mindmap_source, fallback_root=fallback_root)
    lines = [line for line in normalized.splitlines() if line.strip()]
    if len(lines) <= 2:
        return normalized

    root_line = lines[1]
    root_indent = len(root_line) - len(root_line.lstrip(" "))
    root_node = _MindmapNode(
        raw_line=root_line,
        indent=root_indent,
        label=_strip_node_shape(root_line),
        is_root=True,
    )
    stack: list[_MindmapNode] = [root_node]
    last_node: _MindmapNode = root_node

    for line in lines[2:]:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if stripped.lower().startswith("::icon(") or _STANDALONE_CLASS_RE.match(stripped):
            last_node.decorators.append(line)
            continue
        if stripped.startswith("%%"):
            target = root_node
            for ancestor in reversed(stack):
                if ancestor.indent < indent:
                    target = ancestor
                    break
            target.entries.append(_MindmapComment(raw_line=line))
            continue

        while len(stack) > 1 and stack[-1].indent >= indent:
            stack.pop()
        parent = stack[-1]
        node = _MindmapNode(
            raw_line=line,
            indent=indent,
            label=_strip_node_shape(stripped),
        )
        parent.entries.append(node)
        stack.append(node)
        last_node = node

    def _prune(node: _MindmapNode) -> bool:
        kept_entries: list[_MindmapNode | _MindmapComment] = []
        has_child_node = False
        for entry in node.entries:
            if isinstance(entry, _MindmapComment):
                kept_entries.append(entry)
            elif _prune(entry):
                kept_entries.append(entry)
                has_child_node = True
        node.entries = kept_entries
        if node.is_root:
            return True
        if not has_child_node and is_non_knowledge_mindmap_label(node.label):
            return False
        return True

    _prune(root_node)

    out: list[str] = [lines[0]]

    def _emit(node: _MindmapNode) -> None:
        out.append(node.raw_line)
        out.extend(node.decorators)
        for entry in node.entries:
            if isinstance(entry, _MindmapComment):
                out.append(entry.raw_line)
            else:
                _emit(entry)

    _emit(root_node)
    return "\n".join(out)


def _extract_mindmap_children(mindmap_source: str, *, base_indent: int) -> list[str]:
    """Extract child lines under the root node of a saved chapter mindmap."""
    pruned = prune_non_knowledge_mindmap_source(mindmap_source)
    lines = [line for line in pruned.splitlines() if line.strip()]
    if len(lines) <= 2:
        return []
    # lines[0] == "mindmap", lines[1] == "  root((...))", lines[2:] == children
    child_lines = [
        line
        for line in lines[2:]
        if not line.strip().lower().startswith("::icon(")
        and not line.strip().startswith("%%")
        and not _STANDALONE_CLASS_RE.match(line.strip())
    ]
    if not child_lines:
        return []
    min_child_indent = min(len(line) - len(line.lstrip(" ")) for line in child_lines)
    out: list[str] = []
    for line in child_lines:
        stripped = line.strip()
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

    emitted_roots = 0
    for ch in roots:
        ch_id = getattr(ch, "id", None)
        raw_subs = children_map.get(int(ch_id), []) if ch_id is not None else []
        filtered_subs = [
            sub
            for sub in raw_subs
            if not is_non_knowledge_mindmap_label(getattr(sub, "title", ""))
        ]
        ch_title = getattr(ch, "title", "")
        if is_non_knowledge_mindmap_label(ch_title) and not filtered_subs:
            continue

        ch_label = sanitize_mindmap_label(ch_title, max_len=36)
        p_start = getattr(ch, "page_start", None)
        p_end = getattr(ch, "page_end", None)
        if p_start and p_end and p_end >= p_start:
            ch_label = f"{ch_label} P.{p_start}-{p_end}"
        elif p_start:
            ch_label = f"{ch_label} P.{p_start}"
        lines.append(f"    {sanitize_mindmap_label(ch_label, max_len=44)}")
        for sub in filtered_subs[:16]:
            lines.append(f"      {sanitize_mindmap_label(getattr(sub, 'title', ''), max_len=36)}")
        emitted_roots += 1
        if emitted_roots >= 60:
            break

    if emitted_roots == 0:
        lines.append("    待拆解章节")
    return "\n".join(lines)


def merge_material_mindmaps(material_title: str, chapters: Sequence) -> dict:
    """Programmatically splice every studied chapter's fine-grained mindmap into the full book map.

    - Studied chapters (with ``mindmap_source``) expand their full fine-grained subtree
      with non-knowledge leaves pruned.
    - Unstudied chapters keep their chapter title (and any knowledge sub-chapter titles)
      as clean placeholders while skipping non-knowledge fluff entries.
    - Purely deterministic: zero LLM calls and zero risk of hallucination.
    """
    root_label = sanitize_mindmap_label(material_title, max_len=40)
    lines = ["mindmap", f"  root(({root_label}))"]
    chapters_list = list(chapters)
    roots, children_map = _group_chapter_tree(chapters_list)

    chapters_with_mindmap = 0
    total_chapters = len(chapters_list)
    emitted_roots = 0

    for ch in roots:
        ch_title = getattr(ch, "title", "")
        ch_src = (getattr(ch, "mindmap_source", None) or "").strip()
        ch_id = getattr(ch, "id", None)
        raw_subs = children_map.get(int(ch_id), []) if ch_id is not None else []

        kept_subs: list[tuple[object, str, list[str]]] = []
        for sub in raw_subs:
            sub_title = getattr(sub, "title", "")
            sub_src = (getattr(sub, "mindmap_source", None) or "").strip()
            if not sub_src and is_non_knowledge_mindmap_label(sub_title):
                continue
            nested = _extract_mindmap_children(sub_src, base_indent=8) if sub_src else []
            kept_subs.append((sub, sub_src, nested))
            if len(kept_subs) >= 20:
                break

        if not ch_src and is_non_knowledge_mindmap_label(ch_title) and not kept_subs:
            continue

        ch_label = sanitize_mindmap_label(ch_title, max_len=40)
        lines.append(f"    {ch_label}")

        if ch_src:
            chapters_with_mindmap += 1
            sub_lines = _extract_mindmap_children(ch_src, base_indent=6)
            if sub_lines:
                lines.extend(sub_lines)
            elif not kept_subs:
                lines.append("      已完成本章梳理")

        for sub, sub_src, nested in kept_subs:
            sub_label = sanitize_mindmap_label(getattr(sub, "title", ""), max_len=36)
            lines.append(f"      {sub_label}")
            if sub_src:
                chapters_with_mindmap += 1
                lines.extend(nested)

        emitted_roots += 1
        if emitted_roots >= 60:
            break

    if emitted_roots == 0:
        lines.append("    待拆解章节")

    return {
        "merged_mindmap_source": "\n".join(lines),
        "chapters_with_mindmap": chapters_with_mindmap,
        "total_chapters": total_chapters,
    }
