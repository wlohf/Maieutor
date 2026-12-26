"""LP4 deterministic full-source chapter detection; never truncate to first 6000 chars.

Single source of chapter start/end offsets used for source citation and
chapter-aware plan proposals. File parsers run inside a 20s killable child.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from app.utils.file_extract import run_in_killable_subprocess
from app.utils.paths import from_repo_relative, get_uploads_dir

MAX_CHAPTERS = 60
MIN_GROUP_COUNT = 3
MAX_FILE_PARSE_SECONDS = 20.0
_HEAD = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_PANDOC_HEADING_ATTR_RE = re.compile(r"(?:\s+\{(?:[#.][^}\r\n]+|-)\})+\s*$")
_CN_TITLE = re.compile(
    r"^\s*(第[一二三四五六七八九十百零\d]+(?:[章节篇]|部分))\s*[:：、.\s]?\s*(.{0,40})$"
)
_EN_CHAPTER = re.compile(r"^\s*(?:Chapter|CHAPTER)\s+([0-9]+|[IVXLCDM]+)\b\s*[.：:-]?\s*(.{0,80})$", re.I)
_NUMBERED = re.compile(r"^\s*([1-9]\d{0,2})\s+([^\n]{3,90})$")
_CODE = re.compile(r"^\s*`{3,}")


@dataclass(frozen=True)
class OutlineChapter:
    title: str
    level: int
    start: int
    end: int


@dataclass(frozen=True)
class OutlineResult:
    chapters: tuple[OutlineChapter, ...]
    source: str
    truncated: bool = False


class _Candidate(NamedTuple):
    title: str
    level: int
    offset: int
    number: int | None


def _candidate_lines(text: str, *, md: bool):
    cursor = 0
    fenced = False
    entries = []
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if _CODE.match(line):
            fenced = not fenced
        elif not fenced:
            if md:
                hit = _HEAD.match(line)
                if hit:
                    clean_md_title = _PANDOC_HEADING_ATTR_RE.sub("", hit.group(2).strip()).strip()
                    if clean_md_title:
                        entries.append(_Candidate(clean_md_title, len(hit.group(1)), cursor, None))
            ch = _CN_TITLE.match(line)
            en = _EN_CHAPTER.match(line)
            num = _NUMBERED.match(line)
            if ch and (md or not ch.group(1).endswith("节")):
                number = _chinese_number(ch.group(1))
                title = ch.group(1) + (" " + ch.group(2).strip() if ch.group(2) else "")
                if not entries or entries[-1].offset != cursor:
                    entries.append(_Candidate(title, 2 if md else 1, cursor, number))
            elif en:
                try:
                    number = int(en.group(1))
                except ValueError:
                    number = None
                entries.append(_Candidate(line.strip(), 1, cursor, number))
            elif not md and num:
                entries.append(_Candidate(line.strip(), 1, cursor, int(num.group(1))))
        cursor += len(raw_line)
    return entries


_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
             "七": 7, "八": 8, "九": 9}


def _chinese_number(title: str) -> int | None:
    digits = re.search(r"第([一二三四五六七八九十百零\d]+)", title)
    if not digits:
        return None
    raw = digits.group(1)
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if "百" in raw:
        left, right = raw.split("百", 1)
        return (_CN_DIGIT.get(left or "一", 1) * 100
                + (_chinese_tens(right) if right else 0))
    return _chinese_tens(raw)


def _chinese_tens(value: str) -> int:
    if "十" in value:
        left, right = value.split("十", 1)
        return _CN_DIGIT.get(left or "一", 1) * 10 + _CN_DIGIT.get(right, 0)
    return _CN_DIGIT.get(value, 0)


def _numbered_ascending(group: list[_Candidate]) -> bool:
    nums = [c.number for c in group]
    if len(group) < MIN_GROUP_COUNT or any(n is None for n in nums):
        return False
    return all(nums[i] < nums[i + 1] for i in range(len(nums) - 1))


def _pick_level(candidates: list[_Candidate], *, structural: bool) -> tuple[list[_Candidate], bool]:
    if not structural:
        # Contents and body may repeat the same chapter title in order.
        # Discard TOC candidates BEFORE checking ascending numbers.
        last = {c.title.casefold(): c for c in candidates}
        candidates = [c for c in candidates if last[c.title.casefold()] is c]
    # Prefer the shallowest repeated chapter level; a single top-level book
    # name is not a chapter. Valid 60+ chapter books keep their first 60.
    levels = sorted({c.level for c in candidates})
    for level in levels:
        group = [c for c in candidates if c.level == level]
        if len(group) < MIN_GROUP_COUNT:
            continue
        if not structural and not _numbered_ascending(group):
            continue
        if len(group) > MAX_CHAPTERS:
            return group[:MAX_CHAPTERS], True
        return group, False
    return [], False


def _as_result(candidates: list[_Candidate], text: str, source: str,
               *, structural: bool = True) -> OutlineResult:
    chosen, truncated = _pick_level(candidates, structural=structural)
    if not chosen:
        return OutlineResult((), source, False)
    # In text-pattern mode a duplicate heading in an index before the real
    # section is resolved by retaining its last occurrence.
    chosen.sort(key=lambda c: c.offset)
    return OutlineResult(tuple(
        OutlineChapter(c.title, c.level, c.offset,
                       chosen[i+1].offset if i+1 < len(chosen) else len(text))
        for i,c in enumerate(chosen)
    ), source, truncated)


def _safe_source_file(file_path: str | None) -> Path | None:
    if not file_path:
        return None
    candidate = from_repo_relative(file_path)
    uploads = get_uploads_dir().resolve()
    if not candidate.resolve(strict=False).is_relative_to(uploads):
        return None
    if any(part.is_symlink() for part in [candidate, *candidate.parents]):
        return None
    return candidate if candidate.is_file() else None


def _word_headings(file_path: str):
    from docx import Document
    doc = Document(file_path)
    results = []
    for paragraph in doc.paragraphs:
        title = paragraph.text.strip()
        if not title:
            continue
        style = (paragraph.style.name or "").strip()
        match = re.match(r"^(Heading|标题)\s*([1-9])", style, re.I)
        if match:
            results.append((title, int(match.group(2)), None))
            continue
        try:
            level = paragraph._p.pPr.outlineLvl.val
        except (AttributeError, TypeError):
            level = None
        if level in (0, 1):
            results.append((title, int(level) + 1, None))
    return results


def _pdf_headings(file_path: str):
    from pypdf import PdfReader
    reader = PdfReader(file_path)
    results = []

    def visit(tree, level):
        for item in tree:
            if isinstance(item, list):
                visit(item, level + 1)
                continue
            if level > 2:
                continue
            title = str(getattr(item, "title", "")).strip()
            if not title:
                continue
            try:
                page = reader.get_destination_page_number(item)
            except (KeyError, IndexError, ValueError, TypeError):
                continue
            if page is not None and page >= 0:
                results.append((title, level, int(page)))
    visit(reader.outline, 1)
    # Match source extraction's page ordering, which joins only non-empty
    # page extracts with a double newline. Page titles can differ from
    # headings; these offsets provide a safe second location candidate.
    page_text = [page.extract_text() or "" for page in reader.pages]
    return results, page_text


def _find_heading_in_source(text: str, heading: str, from_offset: int) -> int | None:
    compact = re.sub(r"\s+", "", heading).casefold()
    if not compact:
        return None
    source = text[from_offset:]
    normalized = []
    locations = []
    for i,ch in enumerate(source):
        if not ch.isspace():
            normalized.append(ch.casefold())
            locations.append(i)
    start = "".join(normalized).find(compact)
    return (from_offset + locations[start]) if start >= 0 else None


def _pdf_page_starts(page_texts: list[str], text: str) -> dict[int, int]:
    offsets = {}
    cursor = 0
    for page, section in enumerate(page_texts):
        if not section.strip():
            continue
        # The source may contain normalized spaces, newlines or truncated
        # text. Use an actual excerpt as anchor rather than assuming byte-
        # identical extraction in the current pypdf release.
        first_line = next((line for line in section.splitlines() if line.strip()), "")
        if not first_line:
            continue
        start = _find_heading_in_source(text, first_line[:80], cursor)
        if start is None:
            # No trustworthy page boundary: do not manufacture an offset.
            continue
        offsets[page] = start
        cursor = start
    return offsets


def _structured_candidates(headings, text: str, page_starts=None) -> list[_Candidate]:
    candidates = []
    minimum = 0
    for title, level, page in headings:
        start = _find_heading_in_source(text, title, minimum)
        if start is None and page_starts and page is not None:
            start = page_starts.get(page)
        if start is None or start < minimum:
            continue
        candidates.append(_Candidate(title, level, start, None))
        minimum = start + 1
    return candidates


def find_outline(material) -> OutlineResult:
    text = material.content or ""
    if not text.strip():
        return OutlineResult((), "none")
    kind = str(material.file_type or "").lower().lstrip(".")
    path = _safe_source_file(material.file_path)
    if kind in ("md", "markdown", "txt") or (not kind and re.search(r"^#{1,4} ", text, re.M)):
        markdown = _as_result(_candidate_lines(text, md=True), text, "headings")
        if markdown.chapters:
            return markdown
    if kind == "docx" and path is not None:
        try:
            headings = run_in_killable_subprocess(_word_headings, (str(path),), MAX_FILE_PARSE_SECONDS)
            result = _as_result(_structured_candidates(headings, text), text, "docx_styles")
            if result.chapters:
                return result
        except (TimeoutError, RuntimeError, OSError):
            pass
    if kind == "pdf" and path is not None:
        try:
            headings, page_texts = run_in_killable_subprocess(
                _pdf_headings, (str(path),), MAX_FILE_PARSE_SECONDS,
            )
            result = _as_result(_structured_candidates(
                headings, text, _pdf_page_starts(page_texts, text)
            ), text, "pdf_outline")
            if result.chapters:
                return result
        except (TimeoutError, RuntimeError, OSError):
            pass
    return _as_result(_candidate_lines(text, md=False), text, "text_patterns", structural=False)


def find_chapters(material) -> list[OutlineChapter]:
    return list(find_outline(material).chapters)


def sampled_outline_context(text: str, *, max_chars: int = 12000) -> str:
    """Directory-like early lines + evenly distributed samples, including tail."""
    if not text:
        return ""
    lines = text[:max(1000, int(len(text)*0.15))].splitlines()
    runs: list[str] = []
    current: list[str] = []
    for line in lines:
        if re.search(r"(?:\.{2,}\s*\d+|\s\d{1,4})\s*$", line.strip()):
            current.append(line)
        else:
            if len(current) >= 5:
                runs.append("\n".join(current))
            current = []
    if len(current) >= 5:
        runs.append("\n".join(current))
    toc = "\n".join(runs)[:4000]
    span = max(1, len(text) - 800)
    excerpts = [text[round(span*i/7):][:800] for i in range(8)]
    return ("\n".join([toc, *excerpts])).strip()[:max_chars]
