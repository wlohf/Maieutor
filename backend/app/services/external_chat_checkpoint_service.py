"""Validate and persist a ChatGPT-distilled checkpoint of a synced chat; makes no model calls."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.schemas import Checkpoint, MemoryCandidate
from app.models.chat import ChatMessage
from app.models.memory import ConversationSummary
from app.models.external_chat import ExternalChatCheckpoint, ExternalChatTurn
from app.models.learning_event import EventType
from app.services.event_tracker import EventTracker
from app.services.external_chat_service import find_active_session, fold_text
from app.services.external_chat_settings_service import get_memory_source
from app.services.memory_service import RESERVED_MEMORY_KEYS, ReflectionSource, apply_reflection

CHATGPT_CHECKPOINT = ReflectionSource(
    source_type="chatgpt_checkpoint",
    model_version="chatgpt-checkpoint-v1",
    keep_quotes=True,
    respect_user_rejections=True,
    enforce_daily_cap=False,
)
_USER_DECIDED_SKIP_REASONS = frozenset({"locked_by_user", "rejected_by_user"})

# Same caps as the native reflection prompt, so both sources feed memory at the same rate.
_LIST_LIMITS = {"questions_asked": 5, "confusions": 3, "misconceptions": 3, "review_prompts": 3}
_MAX_CANDIDATES = 5
_SUMMARY_CHARS = 500
_LINE_CHARS = 200
_VALUE_CHARS = 300
_QUOTE_CHARS = 300
_KEY_CHARS = 100  # UserMemory.memory_key is String(100)
_MIN_QUOTE_FOLDED = 8
_RESERVED_KEY_PREFIXES = ("agent_", "demo_", "misconception_")
_USER_ONLY_CATEGORIES = frozenset({"goal", "style", "preference"})
# Newest messages first; bounds the scan on very long chats.
_EVIDENCE_PAGE = 100
_EVIDENCE_SCAN_MESSAGES = 4000
_MAX_REPORTED_DROPS = 10
_KEY_RE = re.compile(r"[^a-z0-9]+")

NOT_SYNCED = "Maieutor has no stored turns for this chat, so nothing was saved. Call sync_conversation with its turns first."
MEMORY_IS_INTERNAL = (
    "The user lets Maieutor's own AI distil memory for synced chats, so this checkpoint was not used. "
    "Do not send checkpoints."
)
NOTHING_USABLE = "The checkpoint had nothing usable, so nothing was saved. Do not retry it in this reply."
ALREADY_SAVED = "This checkpoint was already saved. Do not send it again."
SAVE_FAILED = "The checkpoint could not be saved. The turns were saved. Do not retry it in this reply."
_QUOTE_HELP = (
    "A memory is kept only when its evidence is one contiguous passage copied verbatim from this chat "
    "(goal/style/preference: from a user message)."
)


@dataclass
class _Cleaned:
    summary: str
    questions_asked: list[str]
    confusions: list[str]
    misconceptions: list[str]
    review_prompts: list[str]
    candidates: list[dict]
    dropped: list[dict] = field(default_factory=list)
    ignored_over_limit: int = 0

    def has_content(self) -> bool:
        return bool(
            self.summary or self.questions_asked or self.confusions or self.misconceptions
            or self.review_prompts or self.candidates
        )

    def fingerprint(self) -> str:
        payload = {
            name: getattr(self, name)
            for name in ("summary", "questions_asked", "confusions", "misconceptions", "review_prompts", "candidates")
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean_text(value: object, limit: int) -> str:
    """NFC, no control/format characters (zero-width, bidi, tag), single-spaced, capped."""
    text = unicodedata.normalize("NFC", str(value))
    kept = (" " if ch.isspace() else ch for ch in text if ch.isspace() or unicodedata.category(ch)[0] != "C")
    return " ".join("".join(kept).split())[:limit].rstrip()


def _clean_key(raw: str, value: str) -> str:
    key = _KEY_RE.sub("_", unicodedata.normalize("NFKC", raw).casefold()).strip("_")[:_KEY_CHARS].strip("_")
    return key or "chatgpt_" + hashlib.sha256(fold_text(value).encode("utf-8")).hexdigest()[:12]


def _is_reserved_key(key: str) -> bool:
    return key in RESERVED_MEMORY_KEYS or key.startswith(_RESERVED_KEY_PREFIXES)


def _clean_lines(values: list[str], max_items: int) -> tuple[list[str], int]:
    kept: list[str] = []
    seen: set[str] = set()
    over = 0
    for raw in values:
        text = _clean_text(raw, _LINE_CHARS)
        folded = fold_text(text)
        if not text or folded in seen:
            continue
        seen.add(folded)
        if len(kept) >= max_items:
            over += 1
        else:
            kept.append(text)
    return kept, over


def _clean_candidates(items: list[MemoryCandidate]) -> tuple[list[dict], list[dict], int]:
    kept: list[dict] = []
    dropped: list[dict] = []
    seen_keys: set[str] = set()
    over = 0
    for item in items:
        value = _clean_text(item.memory_value, _VALUE_CHARS)
        key = _clean_key(item.memory_key, value)
        if not value:
            dropped.append({"item": key, "reason": "empty_value"})
        elif _is_reserved_key(key):
            dropped.append({"item": key, "reason": "reserved_key"})
        elif key in seen_keys:
            dropped.append({"item": key, "reason": "duplicate_key"})
        elif len(kept) >= _MAX_CANDIDATES:
            over += 1
        else:
            seen_keys.add(key)
            kept.append({
                "memory_key": key,
                "memory_value": value,
                "category": item.category,
                "memory_type": item.memory_type,
                "confidence": round(item.confidence, 2),
                "evidence": _clean_text(item.evidence, _QUOTE_CHARS),
            })
    return kept, dropped, over


def _clean_checkpoint(checkpoint: Checkpoint) -> _Cleaned:
    over = 0
    lists: dict[str, list[str]] = {}
    for name, limit in _LIST_LIMITS.items():
        lists[name], extra = _clean_lines(getattr(checkpoint, name), limit)
        over += extra
    candidates, dropped, extra = _clean_candidates(checkpoint.memory_candidates)
    return _Cleaned(
        summary=_clean_text(checkpoint.summary, _SUMMARY_CHARS),
        candidates=candidates, dropped=dropped, ignored_over_limit=over + extra, **lists,
    )


async def _verify_evidence(
    db: AsyncSession, conversation_id: int, candidates: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Keep candidates whose quote really occurs (whitespace/punctuation/case-insensitively) in the stored chat."""
    dropped: list[dict] = []
    pending: dict[int, tuple[str, frozenset[str]]] = {}
    for index, candidate in enumerate(candidates):
        quote = fold_text(candidate["evidence"])
        if len(quote) < _MIN_QUOTE_FOLDED:
            dropped.append({"item": candidate["memory_key"], "reason": "evidence_too_short"})
            continue
        roles = frozenset({"user"}) if candidate["category"] in _USER_ONLY_CATEGORIES else frozenset({"user", "assistant"})
        pending[index] = (quote, roles)

    satisfied: set[int] = set()
    found_in: dict[int, set[str]] = {index: set() for index in pending}
    scanned = 0
    before_id: int | None = None
    while pending and len(satisfied) < len(pending) and scanned < _EVIDENCE_SCAN_MESSAGES:
        query = (
            select(ChatMessage.id, ChatMessage.role, ChatMessage.content)
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.id.desc())
            .limit(_EVIDENCE_PAGE)
        )
        if before_id is not None:
            query = query.where(ChatMessage.id < before_id)
        rows = (await db.execute(query)).all()
        if not rows:
            break
        for _, role, content in rows:
            folded = fold_text(content or "")
            for index, (quote, roles) in pending.items():
                if index not in satisfied and quote in folded:
                    found_in[index].add(role)
                    if role in roles:
                        satisfied.add(index)
        before_id = rows[-1][0]
        scanned += len(rows)

    kept: list[dict] = []
    for index, candidate in enumerate(candidates):
        if index in satisfied:
            kept.append(candidate)
        elif index in pending:
            reason = "evidence_not_from_user" if found_in[index] else "evidence_not_found"
            dropped.append({"item": candidate["memory_key"], "reason": reason})
    return kept, dropped


def _applied_message(staged: int, reviews: int, dropped: list[dict], ignored: int) -> str:
    parts = [
        "Saved. "
        + (f"{staged} memory candidate(s) now wait for the user to confirm on Maieutor's Memory page. " if staged else "")
        + (f"{reviews} review item(s) were scheduled. " if reviews else "")
    ]
    if dropped:
        parts.append("Not saved: " + ", ".join(f"{d['item']} ({d['reason']})" for d in dropped[:_MAX_REPORTED_DROPS]) + ". ")
        if any(d["reason"].startswith("evidence_") for d in dropped):
            parts.append(_QUOTE_HELP + " ")
    if ignored:
        parts.append(f"{ignored} item(s) beyond the limits were ignored. ")
    return "".join(parts).strip()


async def apply_checkpoint(
    db: AsyncSession, *, user_id: int, external_session_id: str, checkpoint: Checkpoint,
) -> dict:
    """Stage what ChatGPT distilled from an already-synced chat. Flush-only; the caller owns the transaction.

    The result is shown to the model, so it carries counts and the model's own sanitized keys, never chat text.
    """
    owned = await find_active_session(db, user_id=user_id, external_session_id=external_session_id)
    if owned is None:
        return {"status": "not_synced", "message": NOT_SYNCED}
    mapping, conversation = owned
    if await get_memory_source(db, user_id) != "mcp":
        return {"status": "skipped", "reason": "memory_source_internal", "message": MEMORY_IS_INTERNAL}

    clean = _clean_checkpoint(checkpoint)
    if not clean.has_content():
        return {
            "status": "empty", "dropped": clean.dropped[:_MAX_REPORTED_DROPS], "message": NOTHING_USABLE,
        }
    fingerprint = clean.fingerprint()
    already = await db.scalar(
        select(ExternalChatCheckpoint.id).where(
            ExternalChatCheckpoint.external_session_row_id == mapping.id,
            ExternalChatCheckpoint.fingerprint == fingerprint,
        )
    )
    if already is not None:
        return {"status": "duplicate", "covered_turns": mapping.checkpointed_turns or 0, "message": ALREADY_SAVED}

    covered = await db.scalar(
        select(func.count()).select_from(ExternalChatTurn).where(ExternalChatTurn.external_session_row_id == mapping.id)
    ) or 0
    if covered == 0:
        return {"status": "not_synced", "message": NOT_SYNCED}

    verified, rejected = await _verify_evidence(db, conversation.id, clean.candidates)
    dropped = [*clean.dropped, *rejected]
    total_messages = await db.scalar(
        select(func.count()).select_from(ChatMessage).where(ChatMessage.conversation_id == conversation.id)
    ) or 0
    last_message_at = await db.scalar(
        select(func.max(ChatMessage.created_at)).where(ChatMessage.conversation_id == conversation.id)
    )
    counts = await apply_reflection(
        db,
        conversation_id=conversation.id,
        user_id=user_id,
        data={
            "summary": clean.summary,
            "questions_asked": clean.questions_asked,
            "confusions": clean.confusions,
            "misconceptions": clean.misconceptions,
            "review_prompts": clean.review_prompts,
            "memory_candidates": verified,
        },
        total_msg_count=total_messages,
        last_message_at=last_message_at,
        source=CHATGPT_CHECKPOINT,
    )
    for skipped in counts["memories_skipped"]:
        raw_reason = str(skipped.get("reason") or "").strip()
        reason = (
            "already_decided_by_user"
            if not raw_reason or raw_reason in _USER_DECIDED_SKIP_REASONS
            else raw_reason
        )
        dropped.append({"item": skipped["memory_key"], "reason": reason})

    summary = await db.scalar(select(ConversationSummary).where(
        ConversationSummary.conversation_id == conversation.id,
        ConversationSummary.user_id == user_id,
    ))
    if summary is not None:
        last_id = await db.scalar(select(func.max(ChatMessage.id)).where(
            ChatMessage.conversation_id == conversation.id,
        ))
        summary.digest_until_message_id = max(summary.digest_until_message_id or 0, last_id or 0)
    mapping.checkpointed_turns = covered
    db.add(
        ExternalChatCheckpoint(
            user_id=user_id,
            external_session_row_id=mapping.id,
            fingerprint=fingerprint,
            covered_turns=covered,
            result=json.dumps(
                {
                    "memories_staged": counts["memories_staged"],
                    "reviews_scheduled": counts["reviews_scheduled"],
                    "dropped": len(dropped),
                    "ignored_over_limit": clean.ignored_over_limit,
                },
                sort_keys=True,
            ),
        )
    )
    await db.flush()
    await EventTracker(db, user_id).track(
        EventType.AI_QUESTION_ASKED,
        {
            "conversation_id": conversation.id,
            "turns": covered,
            "questions": len(clean.questions_asked),
            "memories_staged": counts["memories_staged"],
            "chat_mode": "chatgpt_checkpoint",
        },
        source="chatgpt_checkpoint",
        session_id=str(conversation.id),
        dedupe_key=f"chatgpt_checkpoint:{mapping.id}:{fingerprint[:32]}",
    )
    return {
        "status": "applied",
        "covered_turns": covered,
        "summary_saved": bool(clean.summary),
        "memories_staged": counts["memories_staged"],
        "reviews_scheduled": counts["reviews_scheduled"],
        "dropped": dropped[:_MAX_REPORTED_DROPS],
        "ignored_over_limit": clean.ignored_over_limit,
        "message": _applied_message(counts["memories_staged"], counts["reviews_scheduled"], dropped, clean.ignored_over_limit),
    }
