"""Deterministic document role classifier for uploaded/created study materials.

Classifies materials into ``textbook``, ``notes``, ``exam``, or ``reference`` in <1ms
with zero LLM calls so folder-level mindmaps automatically focus on study content
while exam papers stay available for quiz difficulty calibration.
"""
from __future__ import annotations

import re

VALID_DOC_ROLES: tuple[str, ...] = ("textbook", "notes", "exam", "reference")
VALID_DOC_ROLE_SET: frozenset[str] = frozenset(VALID_DOC_ROLES)
DEFAULT_DOC_ROLE: str = "textbook"

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_KNOWN_EXT_RE = re.compile(
    r"\.(?:pdf|md|markdown|txt|docx?|pptx?|epub|html?|csv|png|jpe?g|gif|webp|svg)$",
    re.IGNORECASE,
)

# Exam / problem-set title patterns (Chinese substring + English token boundaries)
_EXAM_TITLE_ZH_RE = re.compile(
    r"试卷|真题|模拟卷|模拟题|模考|期中|期末|月考|单元测试|测试卷|练习题|"
    r"习题集|习题册|习题|作业|押题|密卷|考卷|题库|参考答案|答案解析|试题"
)
_EXAM_TITLE_EN_RE = re.compile(
    r"(?<![a-zA-Z])(?:"
    r"exams?|midterms?|finals?|quiz(?:zes)?|test[\s_-]*papers?|worksheets?|"
    r"homeworks?|problem[\s_-]*sets?|past[\s_-]*papers?|solutions?"
    r")(?![a-zA-Z])",
    re.IGNORECASE,
)

# Strong exam structure inside the first 800 chars of extracted content
_EXAM_CONTENT_MARKERS_RE = re.compile(
    r"一、\s*选择|二、\s*填空|三、\s*计算|四、\s*解答|满分|考试时间|单项选择题|多项选择题"
)
_EXAM_MCQ_RE = re.compile(
    r"(?<![a-zA-Z])A\s*[\.．、][\s\S]{1,80}(?<![a-zA-Z])B\s*[\.．、][\s\S]{1,80}(?<![a-zA-Z])C\s*[\.．、]"
)

# Personal notes / summary / review sheet title patterns
_NOTES_TITLE_ZH_RE = re.compile(
    r"笔记|总结|复盘|提纲|纲要|错题整理|思维导图"
)
_NOTES_TITLE_EN_RE = re.compile(
    r"(?<![a-zA-Z])(?:"
    r"notes?|summary|summaries|recap|cheatsheets?|cheat[\s_-]*sheets?|review[\s_-]*notes?"
    r")(?![a-zA-Z])",
    re.IGNORECASE,
)

# Reference / appendix / glossary / lookup sheet title patterns
_REFERENCE_TITLE_ZH_RE = re.compile(
    r"附录|公式表|速查|词汇表|术语表|目录索引|参考文献"
)
_REFERENCE_TITLE_EN_RE = re.compile(
    r"(?<![a-zA-Z])(?:"
    r"appendix|appendices|glossary|references?|handbooks?|index"
    r")(?![a-zA-Z])",
    re.IGNORECASE,
)

# Explicit textbook / chapter markers that keep reference-sounding chapter titles as textbook
_TEXTBOOK_CHAPTER_RE = re.compile(
    r"第\s*[0-9一二三四五六七八九十百零两]+\s*[章讲课节回篇]|"
    r"教材|教程|讲义|"
    r"(?<![a-zA-Z])(?:chapter|ch\.?\s*\d+|lecture|textbook|tutorial)(?![a-zA-Z])",
    re.IGNORECASE,
)


def normalize_doc_role(value: str | None) -> str:
    """Return a valid doc_role string, defaulting to ``textbook``."""
    raw = str(value or "").strip().lower()
    return raw if raw in VALID_DOC_ROLE_SET else DEFAULT_DOC_ROLE


def extract_leaf_stem(title: str | None) -> str:
    """Strip virtual folder prefixes (`` / `` or ``/``) and trailing document extension."""
    clean = str(title or "").strip()
    if not clean:
        return ""
    if _URL_RE.match(clean):
        return clean
    parts = [seg.strip() for seg in clean.replace("\\", "/").split("/") if seg.strip()]
    leaf = parts[-1] if parts else clean
    stem = _KNOWN_EXT_RE.sub("", leaf).strip()
    return stem or leaf


def classify_doc_role(title: str, content_preview: str | None = None) -> str:
    """Classify a material's study role deterministically (<1ms, zero LLM cost).

    Inspects the leaf filename (without folder prefix or extension) and the first
    800 characters of ``content_preview``.
    """
    leaf = extract_leaf_stem(title)
    preview = str(content_preview or "")[:800]

    # 1. Exam / exercise / answer key detection (title or strong exam content structure)
    if leaf and (_EXAM_TITLE_ZH_RE.search(leaf) or _EXAM_TITLE_EN_RE.search(leaf)):
        return "exam"

    if preview:
        marker_hits = _EXAM_CONTENT_MARKERS_RE.findall(preview)
        if len(marker_hits) >= 2 or _EXAM_MCQ_RE.search(preview):
            return "exam"

    # 2. Study notes / summaries / cheatsheets
    if leaf and (_NOTES_TITLE_ZH_RE.search(leaf) or _NOTES_TITLE_EN_RE.search(leaf)):
        return "notes"

    # 3. Reference sheets / appendices / glossaries (unless clearly a chapter/textbook)
    if leaf and (_REFERENCE_TITLE_ZH_RE.search(leaf) or _REFERENCE_TITLE_EN_RE.search(leaf)):
        if not _TEXTBOOK_CHAPTER_RE.search(leaf):
            return "reference"

    # 4. Default: textbook / chapter / lecture / general study material
    return DEFAULT_DOC_ROLE


def is_authoritative_study_material(doc_role: str | None) -> bool:
    """Return True for authoritative learning materials (non-personal-notes)."""
    return normalize_doc_role(doc_role) != "notes"


def is_ground_truth_curriculum_material(doc_role: str | None) -> bool:
    """Return True for canonical textbook/lecture sources used for roadmaps & mindmaps."""
    return normalize_doc_role(doc_role) == "textbook"
