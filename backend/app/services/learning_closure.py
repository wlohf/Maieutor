"""Pure Hemingway Bridge natural closure helper (G3 · C15).

Strict purity invariants:
- 0 database calls, 0 LLM calls, 0 network calls, 0 implicit datetime.now() calls.
- Only emits a factual progress sentence and a ~60s next-step hook when real
  learner output exists. Never fabricates praise on empty/passive turns.
- Returns None (silent checkpoint) when the learner explicitly stopped or exited.
- Never withholds the current answer for artificial suspense, and excludes any
  candidate hook that leaks spoiler texts (e.g. reserved retest solutions).
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any, Sequence
import unicodedata

_NON_REAL_OUTPUT_KINDS = frozenset({
    "opened",
    "open",
    "viewed",
    "view",
    "skipped",
    "skip",
    "read_only",
    "readonly",
    "acknowledged",
    "ack",
    "timer_only",
    "clicked",
    "click",
    "dismissed",
    "dismiss",
    "idle",
    "noop",
})

_SUSPENSE_WITHHOLD_PATTERNS = (
    re.compile(r"(?:答案|结论|解法).{0,8}(?:留到下次|下次再(?:公布|揭晓|告诉你)|先不告诉你)", re.IGNORECASE),
    re.compile(r"先不(?:直接)?给(?:你)?答案", re.IGNORECASE),
    re.compile(r"(?:keep|hold|save)\s+(?:the\s+)?answer\s+for\s+next\s+time", re.IGNORECASE),
    re.compile(r"won'?t\s+tell\s+you\s+the\s+answer\s+yet", re.IGNORECASE),
)

_COMPACT_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", re.IGNORECASE)
_PRAISE_PREFIX_RE = re.compile(
    r"^(?:太棒了|真厉害|做得很好|非常棒|很优秀|厉害了|恭喜你)[！!，,。\s]*",
    re.UNICODE,
)


def _clean_line(text: Any, *, max_chars: int = 140) -> str:
    cleaned = " ".join(str(text or "").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip() + "…"


def _ensure_sentence(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    if stripped[-1] in "。！？.!?":
        return stripped
    return f"{stripped}。"


def _compact_norm(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "").casefold()
    return _COMPACT_STRIP_RE.sub("", norm)


def _content_tokens(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKC", text or "").casefold()
    return {tok for tok in _TOKEN_RE.findall(norm) if len(tok) >= 2}


def is_spoiler_leak(candidate: str | None, spoiler_texts: Sequence[str] = ()) -> bool:
    """Return True if ``candidate`` leaks any protected spoiler text."""
    if not candidate or not spoiler_texts:
        return False
    cand_compact = _compact_norm(candidate)
    if not cand_compact:
        return False
    cand_tokens = _content_tokens(candidate)

    for raw_spoiler in spoiler_texts:
        spoiler = str(raw_spoiler or "").strip()
        if not spoiler:
            continue
        sp_compact = _compact_norm(spoiler)
        if len(sp_compact) >= 3 and sp_compact in cand_compact:
            return True
        if len(sp_compact) >= 8:
            # Check meaningful 6-char slices to catch paraphrased solution snippets.
            for idx in range(0, len(sp_compact) - 5, 3):
                if sp_compact[idx : idx + 6] in cand_compact:
                    return True
        sp_tokens = _content_tokens(spoiler)
        if len(sp_tokens) >= 2:
            overlap = len(sp_tokens & cand_tokens)
            if overlap >= 2 and (overlap / len(sp_tokens)) >= 0.6:
                return True
    return False


def withholds_current_answer(candidate: str | None) -> bool:
    """Return True if a closure hook tries to withhold the current answer for suspense."""
    text = str(candidate or "").strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _SUSPENSE_WITHHOLD_PATTERNS)


def is_real_learner_output(item: Any) -> bool:
    """Return True only for concrete learner outputs, never passive opens/skips/reads."""
    if not isinstance(item, dict):
        return False
    if item.get("is_real_output") is False or item.get("verified_output") is False:
        return False
    if item.get("read_only") is True or item.get("skipped") is True:
        return False

    for key in ("kind", "action", "event_type", "interaction"):
        raw_kind = str(item.get(key) or "").strip().casefold()
        if raw_kind and raw_kind in _NON_REAL_OUTPUT_KINDS:
            return False

    for field in ("change", "delta", "fact", "summary", "insight", "answer", "text", "content", "output"):
        if _clean_line(item.get(field)):
            return True
    return False


def _extract_progress_sentence(output: dict[str, Any], checkpoint_topic: str | None) -> str:
    for field in ("change", "delta", "fact", "summary", "insight"):
        raw = _clean_line(output.get(field), max_chars=110)
        if raw:
            raw = _PRAISE_PREFIX_RE.sub("", raw).strip()
            if not raw:
                continue
            if raw.startswith(("你刚才", "刚才", "本轮", "这次")):
                return _ensure_sentence(raw)
            return _ensure_sentence(f"你刚才明确了：{raw}")

    raw_text = _clean_line(
        output.get("answer") or output.get("text") or output.get("content") or output.get("output"),
        max_chars=96,
    )
    raw_text = _PRAISE_PREFIX_RE.sub("", raw_text).strip()
    topic = _clean_line(output.get("topic") or output.get("concept") or checkpoint_topic, max_chars=36)
    assisted = bool(output.get("assisted")) and not bool(output.get("independent"))
    if topic and raw_text:
        prefix = f"你在提示下梳理了「{topic}」" if assisted else f"你刚才围绕「{topic}」给出了自己的判断"
        return _ensure_sentence(f"{prefix}：{raw_text}")
    if raw_text:
        prefix = "你在提示下推进了这一步" if assisted else "你刚才完成了一次有效作答"
        return _ensure_sentence(f"{prefix}：{raw_text}")
    return ""


def _format_next_step_hook(candidate: str) -> str:
    cleaned = _clean_line(candidate, max_chars=110)
    if not cleaned:
        return ""
    if cleaned.startswith(("下次", "明天", "下一次")):
        return _ensure_sentence(cleaned)
    return _ensure_sentence(f"下次先花约 60 秒试试：{cleaned}")


def build_natural_closure(
    *,
    real_outputs: Sequence[dict[str, Any]],
    checkpoint_topic: str | None,
    next_question_candidate: str | None,
    user_stopped_or_exited: bool = False,
    spoiler_texts: Sequence[str] = (),
) -> dict[str, Any] | None:
    """Build a Hemingway Bridge closure from real learner output.

    Returns ``None`` (silent checkpoint) when:
    - ``user_stopped_or_exited`` is True (explicit stop / exit / refusal); or
    - ``real_outputs`` contains no real learner output (never fabricate praise).

    Otherwise returns one factual progress sentence and at most one ~60s
    spoiler-free next-step hook reusable in existing handoff fields.
    """
    if user_stopped_or_exited:
        return None

    valid_outputs = [item for item in (real_outputs or ()) if is_real_learner_output(item)]
    if not valid_outputs:
        return None

    clean_topic = _clean_line(checkpoint_topic, max_chars=56) or None
    progress_sentence = _extract_progress_sentence(valid_outputs[-1], clean_topic)
    if not progress_sentence:
        return None

    spoiler_filtered = False
    suspense_filtered = False
    next_step_hook: str | None = None

    raw_candidate = _clean_line(next_question_candidate, max_chars=120)
    if raw_candidate:
        if is_spoiler_leak(raw_candidate, spoiler_texts):
            spoiler_filtered = True
        elif withholds_current_answer(raw_candidate):
            suspense_filtered = True
        else:
            next_step_hook = _format_next_step_hook(raw_candidate)
    elif clean_topic and not is_spoiler_leak(clean_topic, spoiler_texts):
        candidate_hook = f"下次先花约 60 秒，不看资料说说「{clean_topic}」最关键的一步或容易混淆的边界。"
        if not is_spoiler_leak(candidate_hook, spoiler_texts):
            next_step_hook = candidate_hook

    message = f"{progress_sentence} {next_step_hook}".strip() if next_step_hook else progress_sentence
    return {
        "progress_sentence": progress_sentence,
        "next_step_hook": next_step_hook,
        "estimated_seconds": 60 if next_step_hook else 0,
        "checkpoint_topic": clean_topic,
        "message": message,
        "spoiler_filtered": spoiler_filtered,
        "suspense_filtered": suspense_filtered,
        "withholds_current_answer": False,
        "handoff_fields": {
            "completed": [progress_sentence],
            "next_step": next_step_hook,
            "next_lesson": clean_topic,
        },
    }


def revalidate_closure_hook(
    closure: dict[str, Any] | None,
    *,
    current_scope_key: str | None = None,
    closure_scope_key: str | None = None,
    study_date: date | None = None,
    current_date: date | None = None,
    max_age_days: int = 3,
    spoiler_texts: Sequence[str] = (),
) -> dict[str, Any] | None:
    """Re-evaluate a saved closure hook on a later visit against scope, freshness, and spoiler risk."""
    if not isinstance(closure, dict):
        return None
    if current_scope_key and closure_scope_key and current_scope_key != closure_scope_key:
        return None
    if study_date is not None and current_date is not None:
        age = (current_date - study_date).days
        if age < 0 or age > max_age_days:
            return None
    hook = _clean_line(closure.get("next_step_hook"), max_chars=120)
    if not hook:
        return None
    if is_spoiler_leak(hook, spoiler_texts) or withholds_current_answer(hook):
        return None
    return {
        **closure,
        "next_step_hook": hook,
        "estimated_seconds": 60,
        "revalidated": True,
    }
