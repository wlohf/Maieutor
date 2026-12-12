"""Pure, deterministic turn-intent and constraint parser for the v1.2 Learning Growth Loop.

Zero DB calls, zero LLM calls, zero network calls, zero implicit clock reads.
Quoted and translated spans are stripped *before* extracting time, stop, fatigue,
or directive cues so content mentioned by the user never hijacks turn constraints.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal
import unicodedata

MAX_DAILY_MINUTES = 1440

IntentKind = Literal["stop", "direct_answer", "explicit_topic", "resume", "seek_advice"]

_CN_DIGITS = "零一二三四五六七八九"
_EN_NUMERALS: dict[str, int] = {
    "zero": 0,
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
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "sixty": 60,
}

# Quoted spans stripped *before* ASCII-quote normalization so smart quotes and
# English contractions ("I've", "let's") are handled cleanly.
_QUOTED_SPAN_RE = re.compile(
    r"“[^”\n]*”|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』|\"[^\"\n]*\"|(?<![A-Za-z])'[^'\n]+'(?![A-Za-z])"
)

# Translation commands (with or without explicit quotes).
_ZH_TRANSLATE_CLAUSE_RE = re.compile(
    r"^(?:请|帮我|帮忙|麻烦|能不能|可以|请帮我)?\s*(?:把.+?)?"
    r"(?:翻译|译成|翻成|译为|怎么翻译|如何翻译)(?:一下|成\S*|为\S*)?(?:[:：\s].*)?$"
)
_EN_TRANSLATE_CLAUSE_RE = re.compile(
    r"^(?:please\s+)?(?:translate\b.*|how\s+do\s+(?:you|i)\s+(?:say|translate)\b.*)$",
    re.I,
)

# Clauses that must NOT be parsed as speaker's current-turn time availability.
_NON_SPEAKER_TIME_PREFIX_RE = re.compile(
    r"^(?:他|她|它|别人|对方|同学|老师|朋友|明天|后天|昨天|下周|下个月|每周|每天|一个|一段|那[个段]?|这[个段]?|"
    r"he|she|they|someone|tomorrow|yesterday|next\s+week|a\s+|an\s+|explain\s+why)",
    re.I,
)
_QUESTION_END_RE = re.compile(r"(?:吗|么|嘛|\?|？)\s*$")
_TIME_NOUN_MODIFIER_RE = re.compile(r"分钟\s*的\s*(?:例子|视频|课|课程|内容|题|练习|演讲|录音|文章|片段)")

# Speaker current-turn availability expressions (leading or standalone in a clause).
_ZH_TIME_EXPR_RE = re.compile(
    r"^(?:"
    r"(?:我|现在|今天|这次|本次|目前|临时|暂时|一共|大概|就|还|只|总共|最多|能|可以|\s)*"
    r"(?:有|剩下?|学|用|空出|挤出|安排|给我|留给我|就)\s*"
    r"(?:(?P<zh_num>\d{1,4}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])\s*分钟"
    r"|(?P<zh_half>半(?:个)?小时)|(?P<zh_quarter>一刻钟))"
    r"|(?P<zh_bare_zero>零|0)\s*分钟"
    r")"
    r"(?:的?时间|能学|可以学|可用|左右|了|啦|啊|学习|\s)*"
)
_EN_TIME_EXPR_RE = re.compile(
    r"^(?:today\s+|right\s+now\s+)?"
    r"(?:(?:i\s+(?:only\s+|just\s+)?have|i(?:'ve|\s+have)\s+(?:only\s+|just\s+)?got|"
    r"i\s+can\s+(?:study|spare)(?:\s+for)?|only|just)\s+(?:only\s+|just\s+)?"
    r"(?:(?P<en_num>\d{1,4}|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty-five|forty|sixty)"
    r"\s*min(?:ute)?s?|(?P<en_half>half\s+an\s+hour))"
    r"|(?P<en_bare_zero>0|zero)\s*min(?:ute)?s?)"
    r"(?:\s+(?:left|today|to\s+study|right\s+now|available))*",
    re.I,
)

# Stop / pause cues.
_STOP_RE = re.compile(
    r"(?:^|\b)(?:先停(?:一下|吧)?|停一下|暂停(?:学习|一下)?|先到这(?:里|儿)?|今天(?:就先|就|先)?到这(?:里|儿)?|"
    r"先休息(?:一下)?|不想学了|今天不学了|停下来|结束(?:学习|吧)|"
    r"stop\s+here|let'?s\s+stop|pause(?:\s+for\s+now)?|take\s+a\s+break|done\s+for\s+(?:today|now))",
    re.I,
)

# Fatigue cues (ephemeral current-turn modifier; only stops if not paired with continue/topic).
_TIRED_RE = re.compile(
    r"(?:(?:我|今天|现在|实在|真的?)?(?:有点累|好累|太累|很累|累了|学不动|没精力|没状态|精力不够)(?:了|啊|呀)?|"
    r"(?:我|今天|现在)?累(?=[，,、。！!\s]|但|$)|"
    r"\b(?:i(?:'m| am)\s+)?(?:too\s+tired|tired|exhausted|low\s+energy)\b)",
    re.I,
)
_NOT_TIRED_OR_DEEP_RE = re.compile(
    r"(?:可以深入|深入(?:讲|一点|聊聊|学)|展开讲|不累了|精神好了|\b(?:dive\s+deeper|go\s+deeper|deep\s+dive|not\s+tired)\b)",
    re.I,
)

# No-quiz / direct-answer cues.
_NO_QUIZ_RE = re.compile(
    r"(?:不要(?:提问|追问|考我|出题|测我|测验|测试)|别(?:再)?(?:问我?|考我?|提问|追问|出题)|"
    r"先别(?:问我?|考我?|出题)|不用(?:问我?|考我?|出题|提问)|不追问|"
    r"\b(?:no\s+quiz|no\s+questions|don'?t\s+quiz\s+me|skip\s+quiz)\b)",
    re.I,
)
_DIRECT_ANSWER_RE = re.compile(
    r"(?:^只查词(?=[:：\s]|$)|只要答案|直接(?:告诉我|告诉|回答|给(?:我)?(?:个)?(?:答案|结果)|说(?:答案|结果)?)(?!讲|解释)|"
    r"\b(?:just\s+(?:tell\s+me|tell|answer|give\s+(?:me\s+)?the\s+answer)|answer\s+directly|direct\s+answer)\b)",
    re.I,
)
_DIRECT_EXPLAIN_RE = re.compile(
    r"(?:直接(?:给我)?(?:讲|解释|展示|演示)|只看(?:例子|示例)|先只看|\bjust\s+(?:explain|show)\b)",
    re.I,
)

# Skip review today & alternative ("换一个") cues.
_SKIP_REVIEW_RE = re.compile(
    r"(?:今天(?:先)?不(?:想)?复习|先不复习|暂不复习|暂停复习|跳过(?:今天)?复习|"
    r"\b(?:skip\s+review(?:\s+today)?|no\s+review(?:\s+today)?)\b)",
    re.I,
)
_ALTERNATIVE_RE = re.compile(
    r"(?:换一个|换个(?:别的|题|内容|任务)|换一题|不想做这个|跳过这个|"
    r"\b(?:something\s+else|another\s+one|skip\s+this(?:\s+one)?|different\s+one)\b)",
    re.I,
)

# Resume synonyms (C05 / F4: all normalize to identical intent="resume").
_RESUME_CLAUSE_RE = re.compile(
    r"^(?:那(?:就)?|好(?:的|吧)?|嗯|行|现在|今天|但(?:是)?|还是|先|我(?:还)?|可以|请|let'?s\s+)*"
    r"(?:继续学习|继续学|接着学习|接着学|继续上次(?:的(?:内容|学习|进度|话题))?|接着上次(?:的(?:内容|学习|进度|话题))?|"
    r"上次学到哪(?:里|儿)?了?|上次停在哪(?:里|儿)?了?|接下来(?:学|做)什么|今天(?:学|做)什么|下一步(?:学|做)什么|"
    r"从断点(?:继续|开始)?|回到断点|接上上次|继续|接着|还?想学|还?想看|想继续学?|继续深入|"
    r"resume(?:\s+(?:learning|studying|from\s+checkpoint))?|"
    r"continue(?:\s+(?:learning|studying|where\s+we\s+left\s+off|from\s+last\s+time|from\s+checkpoint))?|"
    r"pick\s+up\s+where\s+we\s+left\s+off|where\s+did\s+we\s+leave\s+off|what(?:'s|\s+is)\s+next|keep\s+going)"
    r"(?:吧|呀|啊|咯|呗|呢|了|一下|please)*[\s？?！!。.]*$",
    re.I,
)

# Advice-seeking phrases (distinct from resume & explicit topic).
_ADVICE_CLAUSE_RE = re.compile(
    r"^(?:请|帮我|帮忙|给(?:我|点)?)?(?:学习建议|给个?建议|安排一下|帮我规划一下|我该怎么学|"
    r"any\s+suggestions?|what\s+should\s+i\s+do|give\s+me\s+advice)[\s？?！!。.]*$",
    re.I,
)

# Leading filler/teaching verbs stripped when extracting clean explicit_topic.
_TOPIC_LEADING_FILLER_RE = re.compile(
    r"^(?:(?:我|今天|现在|这次|本次|那|就|只|先|想|想要|请|帮我|帮忙|麻烦|给|给我|直接|可以|能|要|还是|但是|但)+\s*)*"
    r"(?:讲一?讲|讲|学一?学|学|看一?看|看|练一?练|练|聊一?聊|聊|说说|说一说|介绍|解释|教我|带我学|了解一下|复习)"
    r"(?:一下|一点|关于|个)?\s*",
    re.I,
)
_EN_TOPIC_LEADING_RE = re.compile(
    r"^(?:(?:today|now|first|just|please)\s+)*"
    r"(?:(?:let'?s\s+)?(?:study|learn|review|explain|teach\s+me|talk\s+about|cover|go\s+over|focus\s+on)\s+)",
    re.I,
)
_TRAILING_PUNCT_RE = re.compile(r"[\s。！!？?，,、；;：:]+$")
_LEADING_CONJUNCTION_RE = re.compile(r"^(?:那|但|但是|不过|然后|而且|并|并且|还有|同时|以及|so|and|but|then)\s*", re.I)

# Standalone bare filler words that are NOT a topic.
_NON_TOPIC_TOKENS = frozenset({
    "", "答案", "结果", "这个", "那个", "一下", "一点", "好", "好的", "行", "嗯", "哦",
    "吧", "啊", "呢", "了", "吗", "例子", "示例", "短例子", "一个例子",
    "ok", "okay", "yes", "no", "please", "thanks", "example", "an example",
})


@dataclass(frozen=True)
class TurnIntent:
    """Normalized, channel-independent intent and turn constraints."""

    intent: IntentKind
    available_minutes: int | None = None
    allow_questions: int = 1
    no_quiz: bool = False
    direct_style: bool = False
    tired: bool = False
    wants_deep_dive: bool = False
    skip_review_today: bool = False
    excluded_action_ids: tuple[str, ...] = ()
    wants_alternative: bool = False
    explicit_topic: str | None = None
    direct_query: str | None = None
    is_translation_or_quote: bool = False
    raw_text: str = ""
    cleaned_text: str = ""
    reason_codes: tuple[str, ...] = ()

    def semantic_key(self) -> tuple[object, ...]:
        """Channel- and wording-independent key used for deterministic decision hashing."""
        topic_norm = (self.explicit_topic or "").strip().casefold() or None
        return (
            self.intent,
            self.available_minutes,
            self.allow_questions,
            self.no_quiz,
            self.direct_style,
            self.tired,
            self.wants_deep_dive,
            self.skip_review_today,
            self.excluded_action_ids,
            self.wants_alternative,
            topic_norm,
            self.is_translation_or_quote,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "intent": self.intent,
            "available_minutes": self.available_minutes,
            "allow_questions": self.allow_questions,
            "no_quiz": self.no_quiz,
            "direct_style": self.direct_style,
            "tired": self.tired,
            "wants_deep_dive": self.wants_deep_dive,
            "skip_review_today": self.skip_review_today,
            "excluded_action_ids": list(self.excluded_action_ids),
            "wants_alternative": self.wants_alternative,
            "explicit_topic": self.explicit_topic,
            "direct_query": self.direct_query,
            "is_translation_or_quote": self.is_translation_or_quote,
            "reason_codes": list(self.reason_codes),
        }


def _strip_quoted_spans(text: str) -> tuple[str, bool]:
    """Remove quoted spans before cue extraction so quoted text cannot inject constraints."""
    stripped, count = _QUOTED_SPAN_RE.subn(" ", text)
    return stripped, count > 0


def _normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).strip()
    return normalized.replace("’", "'").replace("‘", "'")


def _parse_cn_number(raw: str) -> int | None:
    value = raw.strip().replace("两", "二")
    if not value:
        return None
    if value.isdecimal():
        return int(value)
    if "十" in value:
        tens, ones = value.split("十", 1)
        if (tens and tens not in _CN_DIGITS) or (ones and ones not in _CN_DIGITS):
            return None
        return _CN_DIGITS.index(tens or "一") * 10 + _CN_DIGITS.index(ones or "零")
    if len(value) == 1 and value in _CN_DIGITS:
        return _CN_DIGITS.index(value)
    return None


def _extract_clause_minutes(clause: str) -> tuple[int | None, str]:
    """Extract a speaker's current-turn availability window from one clause.

    Returns ``(minutes, remaining_clause)`` where ``minutes`` is None if the clause
    does not state the speaker's current-turn available time.
    """
    trimmed = clause.strip()
    if not trimmed:
        return None, ""
    if _NON_SPEAKER_TIME_PREFIX_RE.search(trimmed):
        return None, trimmed
    if _QUESTION_END_RE.search(trimmed):
        return None, trimmed
    if _TIME_NOUN_MODIFIER_RE.search(trimmed):
        return None, trimmed

    match = _ZH_TIME_EXPR_RE.match(trimmed)
    if match:
        rest = trimmed[match.end():].strip()
        if rest.startswith("的"):
            # Noun modifier like "十分钟的视频" / "十分钟的例子".
            return None, trimmed
        if match.group("zh_half"):
            minutes: int | None = 30
        elif match.group("zh_quarter"):
            minutes = 15
        elif match.group("zh_bare_zero") is not None:
            minutes = 0
        else:
            minutes = _parse_cn_number(match.group("zh_num") or "")
        if minutes is None or minutes > MAX_DAILY_MINUTES:
            return None, trimmed
        return minutes, rest

    match = _EN_TIME_EXPR_RE.match(trimmed)
    if match:
        rest = trimmed[match.end():].strip()
        if match.group("en_half"):
            minutes = 30
        elif match.group("en_bare_zero") is not None:
            minutes = 0
        else:
            raw = (match.group("en_num") or "").lower()
            minutes = int(raw) if raw.isdecimal() else _EN_NUMERALS.get(raw)
        if minutes is None or minutes > MAX_DAILY_MINUTES:
            return None, trimmed
        return minutes, rest

    return None, trimmed


def _is_translation_clause(clause: str) -> bool:
    trimmed = clause.strip()
    if not trimmed:
        return False
    return bool(_ZH_TRANSLATE_CLAUSE_RE.match(trimmed) or _EN_TRANSLATE_CLAUSE_RE.match(trimmed))


def _clean_topic_fragment(fragment: str) -> str | None:
    text = fragment.strip()
    if not text:
        return None
    text = _LEADING_CONJUNCTION_RE.sub("", text).strip()
    text = _TOPIC_LEADING_FILLER_RE.sub("", text).strip()
    text = _EN_TOPIC_LEADING_RE.sub("", text).strip()
    text = _TRAILING_PUNCT_RE.sub("", text).strip()
    if not text or text.casefold() in _NON_TOPIC_TOKENS:
        return None
    return text[:120]


def parse_available_minutes(text: str | None) -> int | None:
    """Parse only a speaker's current-turn availability statement (never quotes/translations)."""
    if not text or not text.strip():
        return None
    no_quotes, _ = _strip_quoted_spans(text)
    normalized = _normalize_text(no_quotes)
    if _is_translation_clause(normalized):
        return None
    for raw_clause in re.split(r"[,。.!;，！；\n]+", normalized):
        clause = raw_clause.strip()
        if not clause or _is_translation_clause(clause):
            continue
        minutes, _ = _extract_clause_minutes(clause)
        if minutes is not None:
            return minutes
    return None


def is_resume_utterance(text: str | None) -> bool:
    """Return True if the utterance normalizes to a resume-learning request."""
    return parse_turn_intent(text).intent == "resume"


def parse_turn_intent(
    text: str | None,
    *,
    explicit_minutes: int | None = None,
    no_quiz: bool | None = None,
    skip_review_today: bool = False,
    excluded_action_ids: tuple[str, ...] = (),
) -> TurnIntent:
    """Parse raw user turn text and explicit UI/API overrides into a frozen TurnIntent.

    Precedence & invariants:
    1. Quoted and translated spans are stripped before cue extraction.
    2. Time and fatigue are modifiers, never substitutes for topic or resume.
    3. ``available_minutes=None`` (unknown) is strictly distinct from ``0`` (zero minutes).
    4. All resume synonyms normalize to identical ``intent="resume"`` semantics (C05/F4).
    5. Multiple constraints intersect rather than overwrite each other.
    """
    raw = (text or "").strip()
    dedup_excluded = tuple(dict.fromkeys(str(aid).strip() for aid in excluded_action_ids if str(aid).strip()))

    clamped_explicit: int | None = None
    if explicit_minutes is not None:
        clamped_explicit = max(0, min(MAX_DAILY_MINUTES, int(explicit_minutes)))

    reason_codes: list[str] = []
    if not raw:
        final_minutes = clamped_explicit
        if final_minutes == 0:
            reason_codes.append("explicit_zero_minutes")
            return TurnIntent(
                intent="stop",
                available_minutes=0,
                allow_questions=0,
                no_quiz=bool(no_quiz) if no_quiz is not None else False,
                skip_review_today=bool(skip_review_today),
                excluded_action_ids=dedup_excluded,
                raw_text="",
                cleaned_text="",
                reason_codes=tuple(reason_codes),
            )
        final_no_quiz = bool(no_quiz) if no_quiz is not None else False
        return TurnIntent(
            intent="seek_advice",
            available_minutes=final_minutes,
            allow_questions=0 if final_no_quiz else 1,
            no_quiz=final_no_quiz,
            skip_review_today=bool(skip_review_today),
            excluded_action_ids=dedup_excluded,
            raw_text="",
            cleaned_text="",
            reason_codes=("empty_turn_seek_advice",),
        )

    # Step 1: Strip quoted spans *before* normalizing ASCII quotes/punctuation.
    without_quotes, had_quotes = _strip_quoted_spans(raw)
    normalized = _normalize_text(without_quotes)

    # Whole-utterance translation check before splitting on punctuation, so
    # unquoted multi-clause text like "翻译：我只有两分钟，先停" never leaks cues.
    if _is_translation_clause(normalized):
        reason_codes.append("translation_request")
        if had_quotes:
            reason_codes.append("quoted_span_stripped")
        final_minutes = clamped_explicit
        if final_minutes == 0:
            reason_codes.append("explicit_zero_minutes")
            return TurnIntent(
                intent="stop",
                available_minutes=0,
                allow_questions=0,
                no_quiz=True if no_quiz is None else bool(no_quiz),
                direct_style=True,
                skip_review_today=bool(skip_review_today),
                excluded_action_ids=dedup_excluded,
                is_translation_or_quote=True,
                raw_text=raw,
                cleaned_text="",
                reason_codes=tuple(dict.fromkeys(reason_codes)),
            )
        return TurnIntent(
            intent="direct_answer",
            available_minutes=final_minutes,
            allow_questions=0,
            no_quiz=True if no_quiz is None else bool(no_quiz),
            direct_style=True,
            skip_review_today=bool(skip_review_today),
            excluded_action_ids=dedup_excluded,
            direct_query=raw,
            is_translation_or_quote=True,
            raw_text=raw,
            cleaned_text="",
            reason_codes=tuple(dict.fromkeys(reason_codes)),
        )

    clauses = [c.strip() for c in re.split(r"[,。.!;，！；\n]+", normalized) if c.strip()]
    cleaned_clauses: list[str] = []

    parsed_minutes: int | None = None
    has_translation = False
    has_stop = False
    has_tired = False
    has_deep_dive = False
    has_no_quiz = False
    has_direct_answer = False
    has_direct_explain = False
    has_skip_review = False
    has_alternative = False
    has_resume = False
    has_advice = False
    topic_fragments: list[str] = []

    for clause in clauses:
        if _is_translation_clause(clause):
            has_translation = True
            has_direct_answer = True
            has_no_quiz = True
            reason_codes.append("translation_request")
            continue

        # Extract speaker availability window if present.
        clause_minutes, remainder = _extract_clause_minutes(clause)
        if clause_minutes is not None:
            parsed_minutes = clause_minutes if parsed_minutes is None else min(parsed_minutes, clause_minutes)
            reason_codes.append("parsed_time_limit")
            clause = remainder
            if not clause:
                continue

        cleaned_clauses.append(clause)

        # Deep-dive override cancels fatigue.
        if _NOT_TIRED_OR_DEEP_RE.search(clause):
            has_deep_dive = True
            reason_codes.append("deep_dive_requested")
            clause = _NOT_TIRED_OR_DEEP_RE.sub(" ", clause).strip()
            if not clause:
                has_resume = True
                continue

        # Skip review today (never implies stopping the whole session).
        if _SKIP_REVIEW_RE.search(clause):
            has_skip_review = True
            reason_codes.append("skip_review_today")
            clause = _SKIP_REVIEW_RE.sub(" ", clause).strip()
            if not clause:
                continue

        # Alternative ("换一个").
        if _ALTERNATIVE_RE.search(clause):
            has_alternative = True
            reason_codes.append("wants_alternative")
            clause = _ALTERNATIVE_RE.sub(" ", clause).strip()
            if not clause:
                continue

        # Fatigue cue (modifier unless paired with stop or alone).
        if _TIRED_RE.search(clause):
            has_tired = True
            reason_codes.append("ephemeral_tired")
            clause = _TIRED_RE.sub(" ", clause).strip()
            clause = _LEADING_CONJUNCTION_RE.sub("", clause).strip()
            if not clause:
                continue

        # Explicit stop cue.
        if _STOP_RE.search(clause):
            has_stop = True
            reason_codes.append("explicit_stop")
            clause = _STOP_RE.sub(" ", clause).strip()
            if not clause:
                continue

        # No-quiz cue.
        if _NO_QUIZ_RE.search(clause):
            has_no_quiz = True
            reason_codes.append("no_quiz_requested")
            clause = _NO_QUIZ_RE.sub(" ", clause).strip()
            if not clause:
                continue

        # Direct-answer cue ("只要答案", "直接告诉我", "just tell me").
        if _DIRECT_ANSWER_RE.search(clause):
            has_direct_answer = True
            has_no_quiz = True
            reason_codes.append("direct_answer_requested")
            clause = _DIRECT_ANSWER_RE.sub(" ", clause).strip()
            cleaned_direct = _clean_topic_fragment(clause)
            if cleaned_direct:
                topic_fragments.append(cleaned_direct)
            continue

        # Direct explanation with a topic ("直接讲法语", "只看例子").
        if _DIRECT_EXPLAIN_RE.search(clause):
            has_direct_explain = True
            has_no_quiz = True
            reason_codes.append("direct_explain_requested")
            cleaned_topic = _clean_topic_fragment(clause)
            if cleaned_topic:
                topic_fragments.append(cleaned_topic)
            continue

        # Resume synonyms.
        if _RESUME_CLAUSE_RE.match(clause):
            has_resume = True
            reason_codes.append("resume_synonym")
            continue

        # Explicit advice request.
        if _ADVICE_CLAUSE_RE.match(clause):
            has_advice = True
            reason_codes.append("seek_advice")
            continue

        # Otherwise treat remaining substantive text as a candidate explicit topic.
        cleaned_topic = _clean_topic_fragment(clause)
        if cleaned_topic:
            topic_fragments.append(cleaned_topic)

    if had_quotes and has_translation:
        reason_codes.append("quoted_span_stripped")

    # Intersect parsed minutes and explicit override minutes.
    if parsed_minutes is not None and clamped_explicit is not None:
        final_minutes = min(parsed_minutes, clamped_explicit)
    elif clamped_explicit is not None:
        final_minutes = clamped_explicit
    else:
        final_minutes = parsed_minutes

    if has_deep_dive:
        has_tired = False

    final_skip_review = bool(skip_review_today) or has_skip_review
    explicit_topic = " ".join(topic_fragments).strip() if topic_fragments else None
    if explicit_topic:
        explicit_topic = explicit_topic[:120]

    # Resolve primary intent deterministically.
    intent: IntentKind
    if has_stop or final_minutes == 0:
        intent = "stop"
        if final_minutes == 0:
            reason_codes.append("zero_minutes_stop")
    elif has_translation or (has_direct_answer and not has_direct_explain):
        intent = "direct_answer"
    elif explicit_topic:
        intent = "explicit_topic"
        reason_codes.append("explicit_topic_detected")
    elif has_no_quiz and not has_resume and not has_tired and not has_skip_review and not has_alternative:
        # Bare "先别考我" / "不要考我" / "no quiz" means answer without quizzing.
        intent = "direct_answer"
        has_direct_explain = True
    elif has_resume:
        intent = "resume"
    elif has_tired and not has_deep_dive and not has_skip_review and not has_alternative:
        # Bare fatigue ("太累了" / "学不动了") without continue/topic pauses gently.
        intent = "stop"
        reason_codes.append("bare_fatigue_stop")
    elif has_advice or has_skip_review or has_alternative or final_minutes is not None:
        # Never assume resume merely because a time limit was stated (Runbook 1.1).
        intent = "seek_advice"
    else:
        intent = "seek_advice"

    final_direct_style = has_direct_answer or has_direct_explain or (intent == "direct_answer")
    if no_quiz is True:
        final_no_quiz = True
    elif no_quiz is False:
        final_no_quiz = False
    else:
        final_no_quiz = has_no_quiz or final_direct_style

    if intent in ("stop", "direct_answer") or final_minutes == 0 or final_no_quiz or has_tired:
        allow_questions = 0
    else:
        allow_questions = 1

    direct_query = raw if intent == "direct_answer" else None
    cleaned_text = " ".join(cleaned_clauses).strip()

    return TurnIntent(
        intent=intent,
        available_minutes=final_minutes,
        allow_questions=allow_questions,
        no_quiz=final_no_quiz,
        direct_style=final_direct_style,
        tired=has_tired,
        wants_deep_dive=has_deep_dive,
        skip_review_today=final_skip_review,
        excluded_action_ids=dedup_excluded,
        wants_alternative=has_alternative,
        explicit_topic=explicit_topic if intent == "explicit_topic" else None,
        direct_query=direct_query,
        is_translation_or_quote=has_translation,
        raw_text=raw,
        cleaned_text=cleaned_text,
        reason_codes=tuple(dict.fromkeys(reason_codes)),
    )
