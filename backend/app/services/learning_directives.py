"""Pure domain parser and lifecycle engine for user learning directives (G1 D02-D04).

Zero DB calls, zero LLM calls, zero network calls, zero implicit clock calls.
All dates and timestamps are passed explicitly by callers so rules remain
deterministic, timezone-anchored at creation, and replay-safe.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Any, Literal, Sequence
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.utils.utc import to_utc, to_utc_iso

DirectiveSource = Literal["manual_edit", "chat_verbal"]
DirectiveKind = Literal["prefer_next", "avoid", "start_at", "long_term_candidate"]
DirectiveTargetKind = Literal[
    "project", "chapter", "review", "goal", "task", "topic", "general", "unknown"
]
DirectiveStatus = Literal[
    "pending", "active", "consumed", "expired", "cancelled", "replaced", "invalidated"
]
DirectiveTiming = Literal["today", "tomorrow", "next_time", "long_term", "unspecified"]
ParsedDirectiveAction = Literal["directive", "cancel"]

TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"consumed", "expired", "cancelled", "replaced", "invalidated"}
)
ACTIONABLE_OVERRIDE_KINDS: frozenset[str] = frozenset({"prefer_next", "start_at"})
NON_SUBSTANTIVE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "lookup",
        "word_lookup",
        "term_lookup",
        "click",
        "link_click",
        "page_view",
        "view",
        "open",
        "preview",
        "read_handoff",
        "chat_lookup",
        "navigation",
        "hover",
    }
)


@dataclass(frozen=True)
class ParsedDirective:
    """Result of parsing one speaker clause before persistence or scope binding."""

    action: ParsedDirectiveAction
    raw_text: str
    clause_text: str
    kind: DirectiveKind | None
    timing: DirectiveTiming
    target_kind: DirectiveTargetKind
    target_id: int | str | None
    target_label: str
    needs_clarification: bool = False
    clarification_reason: str | None = None


@dataclass(frozen=True)
class UserDirective:
    """Structured lifecycle record for a single user learning directive."""

    directive_id: str
    user_id: int
    scope: str
    source: DirectiveSource
    raw_text: str
    kind: DirectiveKind
    target_kind: DirectiveTargetKind
    target_id: int | str | None
    target_label: str
    effective_date: str
    expires_date: str | None
    version: int
    status: DirectiveStatus
    consumed_at: str | None
    consumed_event_id: str | None
    created_at: str
    timezone: str
    clause_text: str | None = None
    timing: DirectiveTiming | None = None
    # A spoken chapter number is not a database primary key. Only the server
    # may pin an unambiguous owned object when accepting the instruction.
    bound_kind: str | None = None
    bound_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "directive_id": self.directive_id,
            "user_id": self.user_id,
            "scope": self.scope,
            "source": self.source,
            "raw_text": self.raw_text,
            "kind": self.kind,
            "target_kind": self.target_kind,
            "target_id": self.target_id,
            "target_label": self.target_label,
            "effective_date": self.effective_date,
            "expires_date": self.expires_date,
            "version": self.version,
            "status": self.status,
            "consumed_at": self.consumed_at,
            "consumed_event_id": self.consumed_event_id,
            "created_at": self.created_at,
            "timezone": self.timezone,
        }
        if self.clause_text is not None:
            payload["clause_text"] = self.clause_text
        if self.timing is not None:
            payload["timing"] = self.timing
        if self.bound_kind and self.bound_id is not None:
            payload.update(bound_kind=self.bound_kind, bound_id=self.bound_id)
        return payload

    @classmethod
    def from_dict(cls, data: UserDirective | dict[str, Any]) -> UserDirective:
        if isinstance(data, cls):
            return data
        return cls(
            directive_id=str(data["directive_id"]),
            user_id=int(data["user_id"]),
            scope=str(data["scope"]),
            source=data["source"],
            raw_text=str(data["raw_text"]),
            kind=data["kind"],
            target_kind=data.get("target_kind", "unknown"),
            target_id=data.get("target_id"),
            target_label=str(data.get("target_label") or ""),
            effective_date=str(data["effective_date"]),
            expires_date=str(data["expires_date"]) if data.get("expires_date") else None,
            version=int(data.get("version", 1)),
            status=data.get("status", "pending"),
            consumed_at=str(data["consumed_at"]) if data.get("consumed_at") else None,
            consumed_event_id=(
                str(data["consumed_event_id"]) if data.get("consumed_event_id") else None
            ),
            created_at=str(data["created_at"]),
            timezone=str(data.get("timezone") or "UTC"),
            clause_text=(
                str(data["clause_text"]) if data.get("clause_text") is not None else None
            ),
            timing=data.get("timing"),
            bound_kind=data.get("bound_kind"),
            bound_id=data.get("bound_id"),
        )


@dataclass(frozen=True)
class ConsumptionResult:
    """Outcome of attempting idempotent directive consumption."""

    directives: list[dict[str, Any]]
    consumed_ids: list[str]
    already_consumed_ids: list[str]
    changed: bool


# ---------------------------------------------------------------------------
# Quote masking, sentence splitting, and non-directive exclusion
# ---------------------------------------------------------------------------

_QUOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"“[^”\n]*”"),
    re.compile(r"‘[^’\n]*’"),
    re.compile(r"「[^」\n]*」"),
    re.compile(r"『[^』\n]*』"),
    re.compile(r'"[^"\n]*"'),
    re.compile(r"`[^`\n]*`"),
    # Single-quoted spans while preserving English contractions (don't, let's, I'll).
    re.compile(r"(?<![A-Za-z0-9])'(?:[^'\n]|(?<=[A-Za-z])'(?=[A-Za-z]))+'(?![A-Za-z0-9])"),
)

_SENTENCE_SPLIT_RE = re.compile(
    r"(?<=[。！？!?；;\n])|(?<!\be\.g)(?<!\bi\.e)(?<!\bch)(?<!\bsec)(?<!\bno)(?<!\bvs)(?<!\d)\.(?=\s|$)",
    re.IGNORECASE,
)

_CN_QUESTION_PHRASES = (
    "要不要",
    "是不是",
    "行不行",
    "可以吗",
    "好不好",
    "能不能",
    "可不可以",
    "需不需要",
    "该不该",
    "对不对",
    "还是说",
    "什么意思",
    "怎么说",
    "怎么翻译",
    "如何翻译",
    "怎么表达",
    "为什么",
)
_CN_QUESTION_ENDINGS = ("吗", "么", "呢")

_EN_QUESTION_START_RE = re.compile(
    r"^\s*(?:(?:ok|okay|well|so|hey|hi|um|uh|wait|actually|please)[\s,]+)*"
    r"(?:can|could|should|shall|would|will|do|does|did|is|are|am|may|might|what|how|why|when|where|which)"
    r"\s+(?:we|i|you|they|it|this|that|there|to)\b",
    re.IGNORECASE,
)
_EN_QUESTION_INLINE_RE = re.compile(
    r"\b(?:can we|can i|should i|should we|could we|could i|shall we|would you|what if)\b",
    re.IGNORECASE,
)

_CN_WRAPPER_PHRASES = (
    "翻译",
    "译成",
    "译为",
    "用英文",
    "用英语",
    "用中文",
    "比如",
    "例如",
    "举个例子",
    "举例",
    "示例",
    "例句",
    "造句",
    "打个比方",
    "比方说",
    "好比",
    "譬如",
    "引用",
    "原话",
    "他说",
    "她说",
    "别人说",
    "有人说",
)
_EN_WRAPPER_RE = re.compile(
    r"(?:\b(?:translate|translation|for example|for instance|such as|sample sentence|"
    r"how do you say|in english|in chinese|meaning of|he said|she said|someone said|quote)\b"
    r"|\be\.g\.|\bi\.e\.|\bexample\s*:)",
    re.IGNORECASE,
)

_CN_CONDITIONAL_PHRASES = (
    "如果",
    "假如",
    "要是",
    "万一",
    "假设",
    "假定",
    "倘若",
    "若是",
    "除非",
    "若明天",
    "若今天",
    "若下次",
)
_EN_CONDITIONAL_RE = re.compile(
    r"\b(?:if|suppose|supposing|assuming|in case|unless|provided that)\b",
    re.IGNORECASE,
)

_LEADING_FILLER_RE = re.compile(
    r"^(?:(?:好的?|行|嗯+|哦|噢|明白(?:了)?|懂了|了解(?:了)?|知道了|没问题|可以|收到|谢谢|感谢|"
    r"反正|总之|顺便说一下|对了|ok|okay|alright|all right|sure|got it|understood|"
    r"thanks|thank you|great|cool|fine|well|so|anyway|actually|hey)[\s,，、!！]+|"
    r"(?:好的?|行|嗯+|哦|噢|明白(?:了)?|懂了|知道了|ok|okay|alright|well|so)[,，、!！]+\s*|"
    r"那(?:就|么)?[\s,，]*(?=(?:今天|今日|今晚|明天|明日|明早|明晚|下次|下一次|下回|下一轮|下节课|"
    r"以后|今后|长期|先|别|不要|不|从|取消|撤销|恢复)))",
    re.IGNORECASE,
)

_BARE_FILLER_OR_TIMING_RE = re.compile(
    r"^(?:好的?|行|嗯+|哦|噢|明白(?:了)?|懂了|知道了|那(?:就|么)?|ok|okay|alright|sure|well|so|"
    r"今天|今日|今晚|明天|明日|明早|明晚|下次|下一次|下回|以后|今后|长期|"
    r"today|tonight|tomorrow|next time|next session|next lesson|from now on|always|going forward)$",
    re.IGNORECASE,
)

_CN_CANCEL_RE = re.compile(
    r"^(?:"
    r"(?:(?:把)?(?:刚才|之前|这个|原|当前|今天|明天|下次)?(?:的)?(?:安排|计划|指令|改序|覆盖|设置|交接(?:卡)?|下一步)?)?"
    r"(?:取消|撤销)"
    r"(?:(?:刚才|之前|这个|原|当前|今天|明天|下次)?(?:的)?(?:安排|计划|指令|改序|覆盖|设置|交接(?:卡)?|下一步))?"
    r"|(?:交接卡|下一步|下次安排|明天安排|今天安排|先|还是)?恢复自动(?:安排|续学|推荐|建议)?"
    r"|(?:不要|不用|别)按(?:刚才|之前|前面|我刚才说)的(?:来|安排|做)"
    r"|算了(?:，|,)?(?:还是)?(?:按原来的|按自动|恢复自动)"
    r")[吧了呢。！!.\s]*$"
)

_EN_CANCEL_RE = re.compile(
    r"^(?:please\s+)?(?:"
    r"(?:cancel|undo|revert|reset|clear)"
    r"(?:\s+(?:that|it|this|the\s+last|my\s+last|the|my|tomorrow'?s?|today'?s?)?"
    r"\s*(?:override|directive|instruction|plan|arrangement|schedule|next\s+step|next-step)?)?"
    r"|(?:restore|go\s+back\s+to|return\s+to|back\s+to)\s+auto(?:matic)?"
    r"(?:\s+(?:plan|schedule|next\s+step|suggestion|resume|mode))?"
    r")[.!\s]*$",
    re.IGNORECASE,
)

_CN_LONG_TERM_RE = re.compile(
    r"^(?:请|希望|麻烦)?(以后|今后|长期|往后|从今以后|从现在起|平时|一直|总是|每次都)[\s,，]*(.+)$"
)
_CN_LONG_TERM_CUE_RE = re.compile(
    r"(?:多|少|先|用|给|讲|解释|示范|例子|提醒|不要|别|别再|不|改成|改为|保持|注重|只|按|从|风格|方式|提问|追问|简短|详细)"
)

_EN_LONG_TERM_LEAD_RE = re.compile(
    r"^(?:please\s+)?(?:from now on|always|going forward|in the future|long[\s-]?term|permanently|every time)[\s,]+(.+)$",
    re.IGNORECASE,
)
_EN_LONG_TERM_TRAIL_RE = re.compile(
    r"^(?:please\s+)?(.+?)\s+(?:from now on|always|permanently|going forward)[.!\s]*$",
    re.IGNORECASE,
)
_EN_LONG_TERM_CUE_RE = re.compile(
    r"\b(?:use|give|explain|show|start|focus|skip|avoid|don't|do not|keep|prefer|include|"
    r"provide|ask|teach|walk|make|be|less|more)\b",
    re.IGNORECASE,
)

_CN_TIMING_MAP: dict[str, DirectiveTiming] = {
    "今天": "today",
    "今日": "today",
    "今晚": "today",
    "明天": "tomorrow",
    "明日": "tomorrow",
    "明早": "tomorrow",
    "明晚": "tomorrow",
    "下次": "next_time",
    "下一次": "next_time",
    "下回": "next_time",
    "下一轮": "next_time",
    "下节课": "next_time",
}
_CN_TIMING_LEAD_RE = re.compile(
    r"^(今天|今日|今晚|明天|明日|明早|明晚|下次|下一次|下回|下一轮|下节课)[\s,，]*(?:我|我们|咱|咱们)?[\s,，]*(.+)$"
)
_CN_PAST_REPORT_RE = re.compile(
    r"^(?:已经|刚|刚刚)?(?:学|做|看|练|复习|写|讲|懂|明白|完成|过|刷)(?:了|过|完)"
)

_CN_AVOID_RE = re.compile(
    r"^(?:先|暂时|暂)?(?:不要|别再|别|不用|暂停|跳过|不)"
    r"(?:(?:再)?(?:学|做|看|练|刷|考|测|讲|写|搞|弄|碰|进|安排|继续))?"
    r"(.+?)[吧了呢。！!.\s]*$"
)
_CN_START_AT_RE = re.compile(
    r"^(?:先|直接|还是先|就先)?从(.+?)(?:开始|接着|继续|学起|做起|讲起|推进|往后学)[吧了。！!.\s]*$"
)
_CN_PREFER_RE = re.compile(
    r"^(?:(?:先|优先|改为|改成|换成|直接|还是先|就先|改做|改学)"
    r"(?:做|学|看|练|写|搞|弄|接|推进|处理|完成|刷|跑|讲|过|研究|开始)?|"
    r"(?:继续|接着)(?:做|学|看|练|推进|讲)?|"
    r"(?:做|学|看|练|复习|接|推进))(.+?)[吧了。！!.\s]*$"
)

_EN_TIMING_PATTERNS: tuple[tuple[re.Pattern[str], DirectiveTiming], ...] = (
    (re.compile(r"\b(?:next time|next session|next lesson)\b", re.IGNORECASE), "next_time"),
    (re.compile(r"\btomorrow\b", re.IGNORECASE), "tomorrow"),
    (re.compile(r"\b(?:for today|today|tonight)\b", re.IGNORECASE), "today"),
)
_EN_PAST_REPORT_RE = re.compile(
    r"^(?:i|we)\s+(?:learned|studied|finished|read|did|completed|understood|saw|reviewed|got)\b",
    re.IGNORECASE,
)
_EN_SOFT_PREFIX_RE = re.compile(
    r"^(?:(?:please|just|let's|lets|we should|we can|i want to|i'd like to|i will|i'll|we'll|we will|and)\s+)+",
    re.IGNORECASE,
)
_EN_AVOID_RE = re.compile(
    r"^(?:don't|do not|dont|skip|avoid|pause|hold off on|no|not)\s+"
    r"(?:(?:do|study|work on|learn|read|practice|start|tackle|cover|focus on)\s+)?(.+?)[.!\s]*$",
    re.IGNORECASE,
)
_EN_START_AT_RE = re.compile(
    r"^(?:first\s+)?(?:start|begin|resume|continue)\s+(?:with|from|at|on)\s+(.+?)[.!\s]*$",
    re.IGNORECASE,
)
_EN_PREFER_RE = re.compile(
    r"^(?:first\s+)?(?:do|work on|focus on|study|prioritize|switch to|tackle|practice|review|continue|go to|start)\s+(.+?)[.!\s]*$",
    re.IGNORECASE,
)

_AMBIGUOUS_TARGETS = frozenset(
    {
        "",
        "那个",
        "这个",
        "那件事",
        "这件事",
        "那个东西",
        "这个东西",
        "那个内容",
        "这个内容",
        "它",
        "一下",
        "一点",
        "别的",
        "其他的",
        "that",
        "this",
        "it",
        "that one",
        "this one",
        "something",
        "stuff",
        "thing",
    }
)

_CN_CHAPTER_RE = re.compile(r"第\s*([0-9一二三四五六七八九十百零两]+)\s*[章节课单元]")
_EN_CHAPTER_RE = re.compile(
    r"\b(?:chapter|ch\.?|section|unit|lesson)\s+([0-9]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b",
    re.IGNORECASE,
)

_EN_NUM_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_GENERIC_PROJECT_LABELS = frozenset({"项目", "我的项目", "project", "my project"})
_GENERIC_REVIEW_LABELS = frozenset({"复习", "错题复习", "review", "reviews", "reviewing"})


def _parse_int_token(token: str) -> int | None:
    raw = (token or "").strip().lower()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    if raw in _EN_NUM_WORDS:
        return _EN_NUM_WORDS[raw]
    total = 0
    current = 0
    matched_any = False
    for ch in raw:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
            matched_any = True
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
            matched_any = True
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
            matched_any = True
        else:
            return None
    if not matched_any:
        return None
    return total + current


def _extract_chapter_number(text: str) -> int | None:
    m_cn = _CN_CHAPTER_RE.search(text or "")
    if m_cn:
        return _parse_int_token(m_cn.group(1))
    m_en = _EN_CHAPTER_RE.search(text or "")
    if m_en:
        return _parse_int_token(m_en.group(1))
    return None


def chapter_number_matches(title: str, number: int) -> bool:
    return _extract_chapter_number(title) == number


def strip_quoted_spans(text: str) -> str:
    """Remove quoted spans while preserving English contractions."""
    cleaned = text or ""
    for pattern in _QUOTE_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def _split_sentences(text: str) -> list[str]:
    if not text or not text.strip():
        return []
    parts = _SENTENCE_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p and p.strip()]


def _is_excluded_sentence(sentence: str) -> bool:
    s = (sentence or "").strip()
    if not s:
        return True
    if "?" in s or "？" in s:
        return True
    stripped_end = s.rstrip("。！!.,，;； ")
    if stripped_end.endswith(_CN_QUESTION_ENDINGS):
        return True
    if any(phrase in s for phrase in _CN_QUESTION_PHRASES):
        return True
    if _EN_QUESTION_START_RE.search(s) or _EN_QUESTION_INLINE_RE.search(s):
        return True
    if any(phrase in s for phrase in _CN_WRAPPER_PHRASES):
        return True
    if _EN_WRAPPER_RE.search(s):
        return True
    if any(phrase in s for phrase in _CN_CONDITIONAL_PHRASES):
        return True
    if _EN_CONDITIONAL_RE.search(s):
        return True
    return False


def _strip_leading_fillers(text: str) -> str:
    cur = (text or "").strip()
    for _ in range(5):
        nxt = _LEADING_FILLER_RE.sub("", cur, count=1).strip()
        if nxt == cur:
            break
        cur = nxt
    return cur


def segment_speaker_clauses(text: str) -> list[str]:
    """Segment speaker text into non-quoted, non-question, non-conditional clauses."""
    unquoted = strip_quoted_spans(text)
    clauses: list[str] = []
    for sentence in _split_sentences(unquoted):
        if _is_excluded_sentence(sentence):
            continue
        raw_parts = [p.strip() for p in re.split(r"[,，]", sentence) if p and p.strip()]
        if not raw_parts:
            continue
        merged: list[str] = []
        idx = 0
        while idx < len(raw_parts):
            chunk = raw_parts[idx]
            while idx + 1 < len(raw_parts):
                stripped = _strip_leading_fillers(chunk)
                if not stripped or _BARE_FILLER_OR_TIMING_RE.fullmatch(chunk) or _BARE_FILLER_OR_TIMING_RE.fullmatch(stripped):
                    sep = ", " if chunk.isascii() and raw_parts[idx + 1].isascii() else "，"
                    chunk = f"{chunk}{sep}{raw_parts[idx + 1]}"
                    idx += 1
                else:
                    break
            cleaned = _strip_leading_fillers(chunk)
            if cleaned:
                clauses.append(cleaned)
            idx += 1
    return clauses


def _clean_target_text(raw_target: str) -> str:
    text = " ".join((raw_target or "").split()).strip()
    text = text.strip("。！!.,，;；:： ")
    text = re.sub(r"\s+\bfirst\b$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"[吧啦呀哈哦]$", "", text).strip()
    if text == "了":
        return ""
    if len(text) > 1 and text.endswith("了"):
        text = text[:-1].strip()
    return text


def _classify_target(raw_target: str) -> tuple[DirectiveTargetKind, int | str | None, str, bool]:
    target = _clean_target_text(raw_target)
    lower = target.lower()
    if not target or lower in _AMBIGUOUS_TARGETS:
        return "unknown", None, target, True

    chapter_num = _extract_chapter_number(target)
    if chapter_num is not None:
        return "chapter", chapter_num, target, False

    if (
        "复习" in target
        or "刷卡" in target
        or re.search(r"\b(?:review|reviews|reviewing|flashcards?|anki)\b", lower)
    ):
        return "review", None, target, False

    if "项目" in target or re.search(r"\b(?:my\s+)?project\b", lower):
        return "project", None, target, False

    if (
        target.startswith(("任务", "练习", "作业", "实验"))
        or re.search(r"\b(?:task|exercise|assignment|lab)\b", lower)
    ):
        return "task", None, target, False

    if "目标" in target or re.search(r"\bgoal\b", lower):
        return "goal", None, target, False

    return "topic", None, target, False


def _parse_cn_clause(clause: str, raw_text: str) -> ParsedDirective | None:
    # A sign-off can share the sentence with a separate next-session instruction.
    if re.fullmatch(r"今天(?:就先|就|先)?到这(?:里|儿)?(?:吧|了)?[。！!. ]*", clause):
        return None
    m_lt = _CN_LONG_TERM_RE.match(clause)
    if m_lt:
        body = _clean_target_text(m_lt.group(2))
        if len(body) >= 2 and _CN_LONG_TERM_CUE_RE.search(body):
            return ParsedDirective(
                action="directive",
                raw_text=raw_text,
                clause_text=clause.rstrip("。！!. "),
                kind="long_term_candidate",
                timing="long_term",
                target_kind="general",
                target_id=None,
                target_label=body[:120],
            )
        return None

    m_lead = _CN_TIMING_LEAD_RE.match(clause)
    if not m_lead:
        return None

    timing_word = m_lead.group(1)
    timing = _CN_TIMING_MAP[timing_word]
    body = m_lead.group(2).strip()
    if not body:
        return None

    # Past-tense progress report like "今天学了向量点积" is never a directive.
    if timing == "today" and _CN_PAST_REPORT_RE.match(body):
        return None

    display_clause = clause.rstrip("。！!. ")

    # 1. Negative / avoid polarity (check BEFORE affirmative so negation never inverts!)
    m_avoid = _CN_AVOID_RE.match(body)
    if m_avoid:
        raw_target = m_avoid.group(1)
        # Preserve bare "复习" when phrase was "先不复习" / "不要复习"
        if re.match(r"^(?:先|暂时|暂)?(?:不要|别|不|暂停|跳过)复习", body):
            raw_target = "复习"
        t_kind, t_id, t_label, needs_clar = _classify_target(raw_target)
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="avoid",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    # 2. Explicit start_at ("从...开始/接着/继续")
    m_start = _CN_START_AT_RE.match(body)
    if m_start:
        t_kind, t_id, t_label, needs_clar = _classify_target(m_start.group(1))
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="start_at",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    # 3. Affirmative prefer_next ("先做...", "改为...", "做...")
    m_pref = _CN_PREFER_RE.match(body)
    if m_pref:
        # For "今天", require an explicit priority/change cue ("先/优先/改为/改成/换成/直接/继续/接着")
        # so casual present statements don't trigger false positives.
        if timing == "today" and not re.match(
            r"^(?:先|优先|改为|改成|换成|直接|还是先|就先|改做|改学|继续|接着)", body
        ):
            return None
        raw_target = m_pref.group(1)
        if re.match(r"^(?:先|优先|改为|改成|换成|直接)?复习", body) and not _clean_target_text(raw_target):
            raw_target = "复习"
        t_kind, t_id, t_label, needs_clar = _classify_target(raw_target)
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="prefer_next",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    return None


def _parse_en_clause(clause: str, raw_text: str) -> ParsedDirective | None:
    m_lt = _EN_LONG_TERM_LEAD_RE.match(clause) or _EN_LONG_TERM_TRAIL_RE.match(clause)
    if m_lt:
        body = _clean_target_text(m_lt.group(1))
        if body and _EN_LONG_TERM_CUE_RE.search(body):
            return ParsedDirective(
                action="directive",
                raw_text=raw_text,
                clause_text=clause.strip(),
                kind="long_term_candidate",
                timing="long_term",
                target_kind="general",
                target_id=None,
                target_label=body[:120],
            )
        return None

    timing: DirectiveTiming | None = None
    body = clause
    for pattern, candidate_timing in _EN_TIMING_PATTERNS:
        if pattern.search(body):
            timing = candidate_timing
            body = pattern.sub(" ", body, count=1)
            break
    if timing is None:
        return None

    body = re.sub(r"^[\s,]+|[\s,]+$", "", body)
    body = re.sub(r"\s+", " ", body).strip()
    if not body or _EN_PAST_REPORT_RE.match(body):
        return None

    body = _EN_SOFT_PREFIX_RE.sub("", body).strip()
    if not body:
        return None

    display_clause = clause.strip()

    # 1. Negative / avoid polarity
    m_avoid = _EN_AVOID_RE.match(body)
    if m_avoid:
        t_kind, t_id, t_label, needs_clar = _classify_target(m_avoid.group(1))
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="avoid",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    # 2. Explicit start_at ("start with/from/at ...")
    m_start = _EN_START_AT_RE.match(body)
    if m_start:
        t_kind, t_id, t_label, needs_clar = _classify_target(m_start.group(1))
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="start_at",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    # 3. Affirmative prefer_next ("work on ...", "do ... first", "focus on ...")
    m_pref = _EN_PREFER_RE.match(body)
    if m_pref:
        t_kind, t_id, t_label, needs_clar = _classify_target(m_pref.group(1))
        return ParsedDirective(
            action="directive",
            raw_text=raw_text,
            clause_text=display_clause,
            kind="prefer_next",
            timing=timing,
            target_kind=t_kind,
            target_id=t_id,
            target_label=t_label,
            needs_clarification=needs_clar,
            clarification_reason="ambiguous_target" if needs_clar else None,
        )

    return None


def parse_user_directives(message: str) -> list[ParsedDirective]:
    """Parse all valid speaker directives / cancel commands from CN or EN input."""
    raw_text = (message or "").strip()
    if not raw_text:
        return []

    results: list[ParsedDirective] = []
    for clause in segment_speaker_clauses(raw_text):
        if _CN_CANCEL_RE.match(clause) or _EN_CANCEL_RE.match(clause):
            results.append(
                ParsedDirective(
                    action="cancel",
                    raw_text=raw_text,
                    clause_text=clause.rstrip("。！!. "),
                    kind=None,
                    timing="unspecified",
                    target_kind="general",
                    target_id=None,
                    target_label="",
                )
            )
            continue

        parsed = _parse_cn_clause(clause, raw_text)
        if parsed is None:
            parsed = _parse_en_clause(clause, raw_text)
        if parsed is not None:
            results.append(parsed)
    return results


def parse_user_directive(message: str) -> ParsedDirective | None:
    """Return the primary (last) parsed directive or cancel action, if any."""
    items = parse_user_directives(message)
    return items[-1] if items else None


# ---------------------------------------------------------------------------
# Anchored directive construction & lifecycle transitions
# ---------------------------------------------------------------------------


def _anchor_window(
    timing: DirectiveTiming, local_day: date, kind: DirectiveKind
) -> tuple[str, str | None, DirectiveStatus]:
    if kind == "long_term_candidate" or timing == "long_term":
        return local_day.isoformat(), None, "pending"
    if timing == "today":
        day_iso = local_day.isoformat()
        return day_iso, day_iso, "active"
    if timing == "tomorrow":
        target_iso = (local_day + timedelta(days=1)).isoformat()
        return target_iso, target_iso, "pending"
    # "next_time" or timing-unspecified manual edit -> active immediately, open-ended until consumed/cancelled.
    return local_day.isoformat(), None, "active"


def build_directive(
    parsed: ParsedDirective,
    *,
    user_id: int,
    scope: str,
    source: DirectiveSource,
    local_day: date,
    created_at: datetime,
    timezone: str,
    directive_id: str | None = None,
    target_id: int | str | None = None,
    target_label: str | None = None,
    version: int = 1,
) -> UserDirective:
    """Build a creation-anchored UserDirective from a ParsedDirective."""
    if parsed.action != "directive" or parsed.kind is None:
        raise ValueError("Cannot build a UserDirective from a non-directive parsed action")
    eff_iso, exp_iso, status = _anchor_window(parsed.timing, local_day, parsed.kind)
    return UserDirective(
        directive_id=directive_id or uuid4().hex[:16],
        user_id=int(user_id),
        scope=str(scope),
        source=source,
        raw_text=parsed.raw_text,
        kind=parsed.kind,
        target_kind=parsed.target_kind,
        target_id=target_id if target_id is not None else parsed.target_id,
        target_label=target_label if target_label is not None else parsed.target_label,
        effective_date=eff_iso,
        expires_date=exp_iso,
        version=int(version),
        status=status,
        consumed_at=None,
        consumed_event_id=None,
        created_at=to_utc_iso(created_at),
        timezone=str(timezone or "UTC"),
        clause_text=parsed.clause_text,
        timing=parsed.timing,
    )


def build_manual_directive(
    text: str,
    *,
    user_id: int,
    scope: str,
    local_day: date,
    created_at: datetime,
    timezone: str,
    directive_id: str | None = None,
) -> UserDirective:
    """Build an open-ended manual_edit directive when explicit UI text has no timing word."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Manual directive text cannot be empty")
    neg = bool(
        re.match(r"^(?:先)?(?:别|不要|不学|不做|不复习|跳过)", cleaned)
        or re.match(r"^(?:don't|do not|skip|avoid|no)\b", cleaned, re.IGNORECASE)
    )
    # The editor already implies "next time". Strip the same action prefix
    # used in chat for binding, but preserve the user's full display text.
    action = (_CN_START_AT_RE.match(cleaned) or _EN_START_AT_RE.match(cleaned)
              or _CN_PREFER_RE.match(cleaned) or _EN_PREFER_RE.match(cleaned))
    target = action.group(1) if action and not neg else cleaned
    t_kind, t_id, t_label, _ = _classify_target(target)
    if t_kind == "unknown":
        t_kind = "topic"
        t_label = cleaned[:120]
    parsed = ParsedDirective(
        action="directive",
        raw_text=cleaned,
        clause_text=cleaned,
        kind="avoid" if neg else "prefer_next",
        timing="unspecified",
        target_kind=t_kind,
        target_id=t_id,
        target_label=t_label,
    )
    return build_directive(
        parsed,
        user_id=user_id,
        scope=scope,
        source="manual_edit",
        local_day=local_day,
        created_at=created_at,
        timezone=timezone,
        directive_id=directive_id,
    )


def _anchor_day_for_directive(
    directive: UserDirective, local_day: date, now: datetime | None
) -> date:
    """Evaluate expiry/activation in the directive's creation-confirmed timezone when `now` is given."""
    if now is not None and directive.timezone:
        try:
            zone = ZoneInfo(directive.timezone)
            return to_utc(now).astimezone(zone).date()
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return local_day


def effective_directive_status(
    directive: UserDirective | dict[str, Any],
    local_day: date,
    *,
    now: datetime | None = None,
) -> DirectiveStatus:
    """Compute a directive's read-time status without mutating state."""
    d = UserDirective.from_dict(directive)
    if d.status in TERMINAL_STATUSES:
        return d.status
    if d.kind == "long_term_candidate":
        return "pending"

    day = _anchor_day_for_directive(d, local_day, now)
    eff = date.fromisoformat(d.effective_date)
    exp = date.fromisoformat(d.expires_date) if d.expires_date else None
    if exp is not None and day > exp:
        return "expired"
    if day < eff:
        return "pending"
    return "active"


def filter_active_directives(
    directives: Sequence[UserDirective | dict[str, Any]],
    local_day: date,
    *,
    now: datetime | None = None,
    scope: str | None = None,
    kinds: Sequence[DirectiveKind] | None = None,
) -> list[dict[str, Any]]:
    """Pure read-time filter: returns only currently active directives, never mutating inputs."""
    allowed_kinds = set(kinds) if kinds is not None else None
    active: list[dict[str, Any]] = []
    for item in directives or ():
        try:
            d = UserDirective.from_dict(item)
        except (KeyError, TypeError, ValueError):
            continue
        if scope is not None and d.scope != scope:
            continue
        if allowed_kinds is not None and d.kind not in allowed_kinds:
            continue
        if effective_directive_status(d, local_day, now=now) == "active":
            out = d.to_dict()
            out["status"] = "active"
            active.append(out)
    return active


def project_directives_for_read(
    directives: Sequence[UserDirective | dict[str, Any]],
    local_day: date,
    *,
    now: datetime | None = None,
    scope: str | None = None,
) -> list[dict[str, Any]]:
    """Return read-only copies of directives with their effective status for `local_day`."""
    projected: list[dict[str, Any]] = []
    for item in directives or ():
        try:
            d = UserDirective.from_dict(item)
        except (KeyError, TypeError, ValueError):
            continue
        if scope is not None and d.scope != scope:
            continue
        out = d.to_dict()
        out["status"] = effective_directive_status(d, local_day, now=now)
        projected.append(out)
    return projected


def sync_directive_statuses(
    directives: Sequence[UserDirective | dict[str, Any]],
    local_day: date,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Materialize expired/active/pending transitions for write paths (never resurrects terminal states)."""
    synced: list[dict[str, Any]] = []
    for item in directives or ():
        try:
            d = UserDirective.from_dict(item)
        except (KeyError, TypeError, ValueError):
            continue
        out = d.to_dict()
        out["status"] = effective_directive_status(d, local_day, now=now)
        synced.append(out)
    return synced


def select_display_directive(
    directives: Sequence[UserDirective | dict[str, Any]],
    local_day: date,
    *,
    now: datetime | None = None,
    scope: str | None = None,
) -> dict[str, Any] | None:
    """Pick the active positive override (`prefer_next` / `start_at`) for handoff `next_step` display."""
    candidates = filter_active_directives(
        directives,
        local_day,
        now=now,
        scope=scope,
        kinds=("prefer_next", "start_at"),
    )
    if not candidates:
        return None
    # Dated day-specific directives ("today"/"tomorrow" on its target day) beat open-ended "next_time".
    candidates.sort(
        key=lambda d: (
            1 if d.get("expires_date") is not None else 0,
            str(d.get("created_at") or ""),
            int(d.get("version") or 0),
        ),
        reverse=True,
    )
    return candidates[0]


def _normalize_label(label: str | None) -> str:
    text = " ".join(str(label or "").split()).strip().lower()
    text = re.sub(r"^(?:我的|这个|那个|my\s+|the\s+)", "", text).strip()
    return text


def _strip_task_prefix(norm_label: str) -> str:
    return re.sub(r"^(?:任务|练习|作业|实验|task\s+|exercise\s+|lab\s+)", "", norm_label).strip()


def directive_title_matches(d: UserDirective, title: str, *, project: bool = False) -> bool:
    label = _normalize_label(d.target_label)
    name = _normalize_label(title)
    if project:
        if label in _GENERIC_PROJECT_LABELS:
            return True
        return label == name or re.sub(r"项目$|^project\s+", "", label).strip() == name
    return bool(name) and name in (label, _strip_task_prefix(label).lstrip("：: "))


def _targets_match(
    directive: UserDirective,
    *,
    target_kind: str | None,
    target_id: int | str | None,
    target_label: str | None,
) -> bool:
    if directive.target_kind == "unknown":
        return False

    if directive.bound_kind and target_id is not None and target_kind == directive.bound_kind:
        return str(directive.bound_id) == str(target_id)

    d_kind = directive.target_kind
    e_kind = (target_kind or "").strip().lower() or None
    d_label_raw = directive.target_label or ""
    e_label_raw = target_label or ""
    d_norm = _normalize_label(d_label_raw)
    e_norm = _normalize_label(e_label_raw)

    if d_kind == "chapter":
        if e_kind is not None and e_kind not in ("chapter", "lesson", "section"):
            return False
        if directive.target_id is not None and target_id is not None:
            if str(directive.target_id) == str(target_id):
                return True
        d_ch = (
            directive.target_id
            if isinstance(directive.target_id, int)
            else _extract_chapter_number(d_label_raw)
        )
        e_ch = _extract_chapter_number(e_label_raw)
        if e_ch is None and isinstance(target_id, int) and not e_label_raw:
            e_ch = target_id
        if d_ch is not None and e_ch is not None:
            return d_ch == e_ch
        if d_norm and e_norm:
            return d_norm == e_norm
        return False

    if d_kind == "project":
        if e_kind in ("review", "chapter"):
            return False
        if directive.target_id is not None and target_id is not None:
            if str(directive.target_id) == str(target_id):
                return True
            if e_kind == "project":
                return False
        if d_label_raw.strip().lower() in _GENERIC_PROJECT_LABELS or d_norm in _GENERIC_PROJECT_LABELS:
            if e_kind == "project":
                return True
            return bool(e_norm and ("项目" in e_norm or "project" in e_norm))
        if d_norm and e_norm:
            return d_norm == e_norm or (len(d_norm) >= 2 and d_norm in e_norm)
        return False

    if d_kind == "review":
        if e_kind == "review":
            return True
        return bool(e_norm and (e_norm in _GENERIC_REVIEW_LABELS or "复习" in e_norm or "review" in e_norm))

    # task / goal / topic / general
    if e_kind in ("review", "chapter") and d_kind != e_kind:
        return False
    if directive.target_id is not None and target_id is not None and e_kind == d_kind:
        return str(directive.target_id) == str(target_id)

    d_core = _strip_task_prefix(d_norm)
    e_core = _strip_task_prefix(e_norm)
    if not d_core or not e_core:
        return False
    if d_core == e_core:
        return True
    if len(d_core) >= 3 and len(e_core) >= 3 and (d_core in e_core or e_core in d_core):
        return True
    return False


def _same_temporal_slot(a: UserDirective, b: UserDirective) -> bool:
    if a.expires_date is None and b.expires_date is None:
        return True
    return a.effective_date == b.effective_date and a.expires_date == b.expires_date


def _should_replace(existing: UserDirective, incoming: UserDirective) -> bool:
    if existing.scope != incoming.scope:
        return False
    if existing.status in TERMINAL_STATUSES:
        return False
    # Same target (e.g. "先学第三章" replaced by "先别学第三章", or vice versa) always replaces.
    if (existing.bound_kind and existing.bound_kind == incoming.bound_kind
            and existing.bound_id == incoming.bound_id) or _targets_match(
        existing,
        target_kind=incoming.target_kind,
        target_id=incoming.bound_id if incoming.bound_kind == incoming.target_kind else incoming.target_id,
        target_label=incoming.target_label,
    ):
        return True
    # Two affirmative overrides in the same temporal slot (e.g. both for tomorrow, or both open "next_time")
    if (
        existing.kind in ACTIONABLE_OVERRIDE_KINDS
        and incoming.kind in ACTIONABLE_OVERRIDE_KINDS
        and _same_temporal_slot(existing, incoming)
    ):
        return True
    return False


def upsert_directive(
    directives: Sequence[UserDirective | dict[str, Any]],
    new_directive: UserDirective | dict[str, Any],
    *,
    local_day: date,
    now: datetime | None = None,
    max_history: int = 24,
) -> list[dict[str, Any]]:
    """Insert a directive, marking expired ones and replacing conflicting active/pending ones."""
    incoming = UserDirective.from_dict(new_directive)
    synced = sync_directive_statuses(directives, local_day, now=now)
    if incoming.kind == "long_term_candidate":
        return synced

    updated: list[dict[str, Any]] = []
    for item in synced:
        cur = UserDirective.from_dict(item)
        if _should_replace(cur, incoming):
            replaced = cur.to_dict()
            replaced["status"] = "replaced"
            replaced["version"] = cur.version + 1
            updated.append(replaced)
        else:
            updated.append(item)

    incoming_dict = incoming.to_dict()
    incoming_dict["status"] = effective_directive_status(incoming, local_day, now=now)
    updated.append(incoming_dict)

    # Keep all non-terminal directives plus bounded recent history for idempotent event tracking.
    live = [d for d in updated if d["status"] not in TERMINAL_STATUSES]
    terminal = [d for d in updated if d["status"] in TERMINAL_STATUSES]
    if len(terminal) > max_history:
        terminal = terminal[-max_history:]
    return terminal + live


def _parse_utc_iso(ts: str) -> datetime:
    raw = str(ts or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    return to_utc(datetime.fromisoformat(raw))


def apply_directive_consumption(
    directives: Sequence[UserDirective | dict[str, Any]],
    *,
    scope: str,
    target_kind: str | None = None,
    target_id: int | str | None = None,
    target_label: str | None = None,
    event_id: str,
    event_occurred_at: datetime,
    local_day: date,
    substantive: bool = True,
    event_type: str | None = None,
    directive_id: str | None = None,
    expected_version: int | None = None,
) -> ConsumptionResult:
    """Idempotently consume matching active one-shot directives on a substantive study event.

    Guards:
    - Non-substantive events (lookups, clicks, page views) never consume.
    - Pending (pre-effective_date), expired, cancelled, or avoid directives never consume.
    - Stale offline replay events (`event_occurred_at < directive.created_at`) never consume.
    - Replaying the same `(directive_id, event_id)` is idempotent without version churn.
    """
    normalized = [UserDirective.from_dict(item).to_dict() for item in (directives or ())]
    if not substantive or (event_type and event_type.strip().lower() in NON_SUBSTANTIVE_EVENT_TYPES):
        return ConsumptionResult(
            directives=normalized,
            consumed_ids=[],
            already_consumed_ids=[],
            changed=False,
        )

    event_ts = to_utc(event_occurred_at)
    event_ts_iso = to_utc_iso(event_ts)
    consumed_ids: list[str] = []
    already_consumed_ids: list[str] = []
    updated: list[dict[str, Any]] = []
    changed = False

    for raw in normalized:
        d = UserDirective.from_dict(raw)
        if d.scope != scope:
            updated.append(raw)
            continue
        if directive_id is not None and d.directive_id != directive_id:
            updated.append(raw)
            continue

        # Exact-event idempotency check before status/version filtering.
        if d.status == "consumed" and d.consumed_event_id == event_id:
            already_consumed_ids.append(d.directive_id)
            updated.append(raw)
            continue

        if expected_version is not None and d.version != expected_version:
            updated.append(raw)
            continue

        if d.kind not in ACTIONABLE_OVERRIDE_KINDS:
            updated.append(raw)
            continue

        cur_status = effective_directive_status(d, local_day, now=event_ts)
        if cur_status != "active":
            updated.append(raw)
            continue

        try:
            created_ts = _parse_utc_iso(d.created_at)
        except ValueError:
            updated.append(raw)
            continue
        if event_ts < created_ts:
            # Stale offline replay event occurred before this directive existed.
            updated.append(raw)
            continue

        target_provided = any(x is not None and x != "" for x in (target_kind, target_id, target_label))
        if directive_id is None or target_provided:
            if not _targets_match(
                d,
                target_kind=target_kind,
                target_id=target_id,
                target_label=target_label,
            ):
                updated.append(raw)
                continue

        consumed = d.to_dict()
        consumed["status"] = "consumed"
        consumed["consumed_at"] = event_ts_iso
        consumed["consumed_event_id"] = event_id
        consumed["version"] = d.version + 1
        updated.append(consumed)
        consumed_ids.append(d.directive_id)
        changed = True

    return ConsumptionResult(
        directives=updated,
        consumed_ids=consumed_ids,
        already_consumed_ids=already_consumed_ids,
        changed=changed,
    )


def cancel_directives(
    directives: Sequence[UserDirective | dict[str, Any]],
    *,
    scope: str,
    local_day: date,
    now: datetime | None = None,
    directive_id: str | None = None,
    target_label: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Cancel matching pending/active directives in `scope`."""
    synced = sync_directive_statuses(directives, local_day, now=now)
    cancelled_ids: list[str] = []
    updated: list[dict[str, Any]] = []
    norm_filter = _normalize_label(target_label) if target_label else None

    for item in synced:
        d = UserDirective.from_dict(item)
        if d.scope != scope or d.status in TERMINAL_STATUSES:
            updated.append(item)
            continue
        if directive_id is not None and d.directive_id != directive_id:
            updated.append(item)
            continue
        if norm_filter is not None and _normalize_label(d.target_label) != norm_filter:
            updated.append(item)
            continue
        out = d.to_dict()
        out["status"] = "cancelled"
        out["version"] = d.version + 1
        updated.append(out)
        cancelled_ids.append(d.directive_id)
    return updated, cancelled_ids


def invalidate_directives_for_target(
    directives: Sequence[UserDirective | dict[str, Any]],
    *,
    scope: str,
    target_kind: str,
    target_id: int | str | None = None,
    target_label: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Invalidate pending/active directives when their target is deleted or archived."""
    invalidated_ids: list[str] = []
    updated: list[dict[str, Any]] = []
    for item in directives or ():
        d = UserDirective.from_dict(item)
        if d.scope != scope or d.status in TERMINAL_STATUSES:
            updated.append(d.to_dict())
            continue
        if _targets_match(
            d, target_kind=target_kind, target_id=target_id, target_label=target_label
        ):
            out = d.to_dict()
            out["status"] = "invalidated"
            out["version"] = d.version + 1
            updated.append(out)
            invalidated_ids.append(d.directive_id)
        else:
            updated.append(d.to_dict())
    return updated, invalidated_ids


# ---------------------------------------------------------------------------
# Confirmation echo formatting
# ---------------------------------------------------------------------------


def _is_english_text(text: str) -> bool:
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))
    has_ascii_alpha = any("a" <= ch.lower() <= "z" for ch in (text or ""))
    return has_ascii_alpha and not has_cjk


def format_directive_echo(
    directive: UserDirective | dict[str, Any],
    *,
    scope_label: str | None = None,
) -> str:
    """Return a concise confirmation showing target, scope, effective window, and undo hint."""
    d = UserDirective.from_dict(directive)
    en = _is_english_text(d.raw_text)
    scope_text = scope_label or d.scope
    target = d.target_label or d.clause_text or d.raw_text

    if d.kind == "long_term_candidate":
        if en:
            return (
                f'Noted long-term preference suggestion "{target}" (scope: {scope_text}). '
                'Confirm before saving permanently; one-shot handoff unchanged. Say "undo" to discard.'
            )
        return (
            f"已识别长期偏好建议「{target}」（范围：{scope_text}），"
            "需确认后才保存为长期偏好，未写入一次性交接，可撤销"
        )

    if d.expires_date is None:
        window_cn = "下次生效"
        window_en = "Next time"
    elif d.timing == "tomorrow":
        window_cn = f"明天（{d.effective_date}）"
        window_en = f"Tomorrow ({d.effective_date})"
    elif d.timing == "today":
        window_cn = f"今天（{d.effective_date}）"
        window_en = f"Today ({d.effective_date})"
    else:
        window_cn = f"{d.effective_date}"
        window_en = f"{d.effective_date}"

    if en:
        if d.kind == "avoid":
            action_en = f'skip "{target}"'
        elif d.kind == "start_at":
            action_en = f'start with "{target}"'
        else:
            action_en = f'prioritize "{target}"'
        return f'{window_en}: {action_en} (scope: {scope_text}). Say "undo" to cancel.'

    if d.kind == "avoid":
        if d.target_kind == "review":
            action_cn = "先不复习（不删复习任务）"
        else:
            action_cn = f"先不学「{target}」"
    elif d.kind == "start_at":
        action_cn = f"从「{target}」开始"
    else:
        action_cn = f"先接「{target}」"
    return f"{window_cn}{action_cn}（范围：{scope_text}），可撤销"
