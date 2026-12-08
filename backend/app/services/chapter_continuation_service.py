"""Phase 3 T3.2 multi-window same-chapter learning & 3-layer zero-loss continuation.

Architecture:
  Layer 1 — Structured Chapter Handoff Card (from ``chapter_learning_states``, ~400 chars,
            never compressed/dropped): mastered points, stop point, unresolved confusions
            with exact (conversation_id, message_ids) coordinates, pending checks, and
            preferred example style.
  Layer 2 — Verbatim Tail Hot Replay: automatically pulls the last 4~6 Q&A turns (8~12 raw
            messages) verbatim from ``last_conversation_id`` when opening a fresh window on
            the same chapter so the learner never has to repeat the active example.
  Layer 3 — Citation-Anchored Self-Aware Summary: includes the previous window's cumulative
            summary with ``[conv#X msg#start-end]`` coordinates AND instructs the AI to call
            ``read_conversation(conversation_id, around_message_id)`` before answering any
            question about earlier turns rather than guessing.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage
from app.models.material import Chapter, ChapterLearningState
from app.models.memory import ConversationSummary
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)

VERBATIM_TAIL_MESSAGES = 10  # 5 Q&A turns (4~6 turns per roadmap spec)
VERBATIM_TAIL_CHAR_CAP = 1200


def _dedupe_str_list(items: list[str] | None, *, limit: int = 20) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        text = str(raw or "").strip()
        if not text:
            continue
        key = re.sub(r"\s+", "", text.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(text[:200])
        if len(out) >= limit:
            break
    return out


def _merge_confusions(
    existing: list[dict[str, Any]] | None,
    incoming: list[dict[str, Any]] | None,
    *,
    limit: int = 12,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    index_by_key: dict[str, int] = {}
    for entry in (existing or []) + (incoming or []):
        if not isinstance(entry, dict):
            continue
        topic = str(entry.get("topic") or "").strip()[:200]
        if not topic:
            continue
        key = re.sub(r"\s+", "", topic.lower())
        conv_id = entry.get("conversation_id")
        raw_ids = entry.get("message_ids") or []
        msg_ids = sorted({int(m) for m in raw_ids if isinstance(m, int) or str(m).isdigit()})
        record = {
            "topic": topic,
            "conversation_id": int(conv_id) if conv_id is not None else None,
            "message_ids": msg_ids,
        }
        if key in index_by_key:
            merged[index_by_key[key]] = record
        else:
            index_by_key[key] = len(merged)
            merged.append(record)
    return merged[-limit:]


def serialize_chapter_learning_state(
    state: ChapterLearningState,
    *,
    last_conversation_title: str | None = None,
) -> dict[str, Any]:
    return {
        "id": int(state.id),
        "chapter_id": int(state.chapter_id),
        "mastered_points": list(state.mastered_points or []),
        "current_stop_point": state.current_stop_point or "",
        "unresolved_confusions": list(state.unresolved_confusions or []),
        "pending_checks": list(state.pending_checks or []),
        "preferred_example_style": state.preferred_example_style or "",
        "last_conversation_id": int(state.last_conversation_id) if state.last_conversation_id else None,
        "last_conversation_title": last_conversation_title,
        "updated_at": to_utc_iso(state.updated_at) if state.updated_at else None,
    }


async def upsert_chapter_learning_state(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
    last_conversation_id: int | None = None,
    mastered_points: list[str] | None = None,
    current_stop_point: str | None = None,
    unresolved_confusions: list[dict[str, Any]] | None = None,
    pending_checks: list[str] | None = None,
    preferred_example_style: str | None = None,
) -> dict[str, Any]:
    """Create or merge chapter-level learning state (caller owns commit)."""
    state = await db.scalar(
        select(ChapterLearningState).where(
            ChapterLearningState.user_id == user_id,
            ChapterLearningState.chapter_id == chapter_id,
        )
    )
    now = utc_now_db()
    if state is None:
        state = ChapterLearningState(
            user_id=user_id,
            chapter_id=chapter_id,
            mastered_points=_dedupe_str_list(mastered_points, limit=24),
            current_stop_point=(current_stop_point or "").strip()[:300] or None,
            unresolved_confusions=_merge_confusions([], unresolved_confusions, limit=12),
            pending_checks=_dedupe_str_list(pending_checks, limit=12),
            preferred_example_style=(preferred_example_style or "").strip()[:240] or None,
            last_conversation_id=last_conversation_id,
            updated_at=now,
        )
        db.add(state)
        await db.flush()
    else:
        if mastered_points is not None:
            state.mastered_points = _dedupe_str_list(
                list(state.mastered_points or []) + list(mastered_points), limit=24
            )
        if current_stop_point and current_stop_point.strip():
            state.current_stop_point = current_stop_point.strip()[:300]
        if unresolved_confusions is not None:
            state.unresolved_confusions = _merge_confusions(
                list(state.unresolved_confusions or []), unresolved_confusions, limit=12
            )
        if pending_checks is not None:
            state.pending_checks = _dedupe_str_list(
                list(state.pending_checks or []) + list(pending_checks), limit=12
            )
        if preferred_example_style and preferred_example_style.strip():
            state.preferred_example_style = preferred_example_style.strip()[:240]
        if last_conversation_id is not None:
            state.last_conversation_id = int(last_conversation_id)
        state.updated_at = now
        await db.flush()

    last_title = None
    if state.last_conversation_id:
        last_title = await db.scalar(
            select(ChatConversation.title).where(
                ChatConversation.id == state.last_conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
    return serialize_chapter_learning_state(state, last_conversation_title=last_title)


async def get_chapter_learning_state(
    db: AsyncSession,
    user_id: int,
    chapter_id: int,
) -> dict[str, Any] | None:
    state = await db.scalar(
        select(ChapterLearningState).where(
            ChapterLearningState.user_id == user_id,
            ChapterLearningState.chapter_id == chapter_id,
        )
    )
    if state is None:
        return None
    last_title = None
    if state.last_conversation_id:
        last_title = await db.scalar(
            select(ChatConversation.title).where(
                ChatConversation.id == state.last_conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
    return serialize_chapter_learning_state(state, last_conversation_title=last_title)


async def _find_previous_chapter_conversation_id(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
    current_conversation_id: int | None,
    state: ChapterLearningState | None,
) -> int | None:
    if (
        state is not None
        and state.last_conversation_id
        and int(state.last_conversation_id) != (int(current_conversation_id) if current_conversation_id else -1)
    ):
        exists_id = await db.scalar(
            select(ChatConversation.id).where(
                ChatConversation.id == state.last_conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        if exists_id:
            return int(exists_id)

    stmt = (
        select(ChatConversation.id)
        .where(
            ChatConversation.user_id == user_id,
            ChatConversation.chapter_id == chapter_id,
        )
        .order_by(desc(ChatConversation.updated_at), desc(ChatConversation.id))
        .limit(1)
    )
    if current_conversation_id is not None:
        stmt = stmt.where(ChatConversation.id != int(current_conversation_id))
    prev_id = await db.scalar(stmt)
    return int(prev_id) if prev_id else None


async def build_chapter_continuation_context(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
    current_conversation_id: int | None,
    current_history_count: int = 0,
) -> dict[str, Any] | None:
    """Build the 3-layer zero-loss chapter continuation block for prompt injection & UI handoff."""
    state = await db.scalar(
        select(ChapterLearningState).where(
            ChapterLearningState.user_id == user_id,
            ChapterLearningState.chapter_id == chapter_id,
        )
    )
    source_conv_id = await _find_previous_chapter_conversation_id(
        db,
        user_id=user_id,
        chapter_id=chapter_id,
        current_conversation_id=current_conversation_id,
        state=state,
    )
    if state is None and source_conv_id is None:
        return None

    sections: list[str] = ["[本章跨窗口三层零失真续接上下文]"]

    # Layer 1: Structured Chapter Handoff Card (~400 chars, never compressed)
    handoff_dict: dict[str, Any] | None = None
    if state is not None:
        last_title = None
        if state.last_conversation_id:
            last_title = await db.scalar(
                select(ChatConversation.title).where(
                    ChatConversation.id == state.last_conversation_id,
                    ChatConversation.user_id == user_id,
                )
            )
        handoff_dict = serialize_chapter_learning_state(state, last_conversation_title=last_title)
        card_lines: list[str] = []
        if state.current_stop_point:
            card_lines.append(f"- 当前停点：{state.current_stop_point}")
        if state.mastered_points:
            card_lines.append(f"- 已掌握要点：{'；'.join(str(x) for x in state.mastered_points[:8])}")
        if state.unresolved_confusions:
            conf_strs = []
            for item in state.unresolved_confusions[:6]:
                if not isinstance(item, dict):
                    continue
                topic = str(item.get("topic") or "").strip()
                cid = item.get("conversation_id") or source_conv_id
                mids = item.get("message_ids") or []
                coord = (
                    f" [conv#{cid} msg#{mids[0]}]"
                    if cid and mids
                    else (f" [conv#{cid}]" if cid else "")
                )
                if topic:
                    conf_strs.append(f"{topic}{coord}")
            if conf_strs:
                card_lines.append(f"- 未解疑惑：{'；'.join(conf_strs)}")
        if state.pending_checks:
            card_lines.append(f"- 待验证/复测点：{'；'.join(str(x) for x in state.pending_checks[:6])}")
        if state.preferred_example_style:
            card_lines.append(f"- 用户偏好的讲解/举例风格：{state.preferred_example_style}")
        if card_lines:
            sections.append("[第 1 层 · 结构化章节交接卡（永不压缩）]\n" + "\n".join(card_lines))

    # Layer 2: Verbatim Tail Hot Replay (last 4~6 Q&A turns from previous chapter window)
    verbatim_tail_count = 0
    source_conv_title: str | None = None
    has_cited_summary = False
    early_span_hint = ""
    if source_conv_id is not None:
        source_conv_title = await db.scalar(
            select(ChatConversation.title).where(
                ChatConversation.id == source_conv_id,
                ChatConversation.user_id == user_id,
            )
        )
        tail_limit = VERBATIM_TAIL_MESSAGES if current_history_count < 8 else 6
        tail_rows = list(
            (
                await db.scalars(
                    select(ChatMessage)
                    .where(
                        ChatMessage.conversation_id == source_conv_id,
                        ChatMessage.role.in_(("user", "assistant")),
                        ChatMessage.status.in_(("completed", "interrupted")),
                        func.trim(func.coalesce(ChatMessage.content, "")) != "",
                    )
                    .order_by(desc(ChatMessage.id))
                    .limit(tail_limit)
                )
            ).all()
        )
        tail_rows.reverse()
        verbatim_tail_count = len(tail_rows)
        if tail_rows:
            tail_lines = [
                f"[conv#{source_conv_id} msg#{m.id}][{m.role}]: {(m.content or '').strip()[:VERBATIM_TAIL_CHAR_CAP]}"
                for m in tail_rows
            ]
            sections.append(
                f"[第 2 层 · 上一窗口（conv#{source_conv_id}）末尾原话热回放（最近 {verbatim_tail_count} 条未压缩原话）]\n"
                + wrap_untrusted_context(
                    f"上一窗口 conv#{source_conv_id} 末尾原话",
                    "\n".join(tail_lines),
                    source=f"chapter_continuation_tail:{source_conv_id}",
                )
            )

        # Compute earliest message range before the verbatim tail so the AI has exact coordinates to jump back
        earliest_id = await db.scalar(
            select(func.min(ChatMessage.id)).where(
                ChatMessage.conversation_id == source_conv_id,
                ChatMessage.role.in_(("user", "assistant")),
                ChatMessage.status.in_(("completed", "interrupted")),
            )
        )
        first_tail_id = int(tail_rows[0].id) if tail_rows else None
        if earliest_id and first_tail_id and int(earliest_id) < first_tail_id:
            early_span_hint = f"[conv#{source_conv_id} msg#{int(earliest_id)}-{first_tail_id - 1}]"

        # Layer 3: Citation-Anchored Self-Aware Summary + read_conversation directive
        prev_summary = await db.scalar(
            select(ConversationSummary).where(
                ConversationSummary.user_id == user_id,
                ConversationSummary.conversation_id == source_conv_id,
                ConversationSummary.summary.is_not(None),
                ConversationSummary.summary != "",
            )
        )
        summary_body = (prev_summary.summary or "").strip() if prev_summary else ""
        if summary_body or early_span_hint:
            has_cited_summary = True
            layer3_parts: list[str] = []
            if summary_body:
                if f"conv#{source_conv_id}" not in summary_body and early_span_hint:
                    summary_body = f"{early_span_hint} {summary_body}"
                layer3_parts.append(
                    wrap_untrusted_context(
                        f"上一窗口 conv#{source_conv_id} 带引用坐标摘要",
                        summary_body[:2400],
                        source=f"chapter_continuation_summary:{source_conv_id}",
                    )
                )
            elif early_span_hint:
                layer3_parts.append(
                    f"上一窗口 conv#{source_conv_id} 较早轮次消息区间：{early_span_hint}。"
                )
            layer3_parts.append(
                f"【原话回查铁律】若用户在本窗口直接说「接着刚才的例子往下讲」，直接无缝承接第 2 层末尾原话，无需让用户复述；"
                f"若用户追问上一窗口（conv#{source_conv_id}）更早轮次的细节、公式或代码案例（如 {early_span_hint or f'conv#{source_conv_id}'}），"
                f"必须先调用 read_conversation(conversation_id={source_conv_id}, around_message_id=<对应msg ID>) 核对原话后再回答，绝不可凭猜测编造。"
            )
            sections.append("[第 3 层 · 带引用的自感知摘要与回查指令]\n" + "\n".join(layer3_parts))

    if len(sections) <= 1:
        return None

    sections.append("[/本章跨窗口三层零失真续接上下文]")
    return {
        "prompt_block": "\n".join(sections),
        "handoff": handoff_dict,
        "source_conversation_id": source_conv_id,
        "source_conversation_title": source_conv_title,
        "verbatim_tail_count": verbatim_tail_count,
        "has_cited_summary": has_cited_summary,
        "early_span_hint": early_span_hint,
    }


async def get_conversation_chapter_handoff(
    db: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
) -> dict[str, Any]:
    """Return UI-friendly chapter handoff & long-thread nudge metadata for a conversation."""
    conv = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == conversation_id,
            ChatConversation.user_id == user_id,
        )
    )
    if conv is None:
        return {"status": "missing"}

    msg_count = int(
        await db.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role.in_(("user", "assistant")),
                ChatMessage.status.in_(("completed", "interrupted")),
            )
        )
        or 0
    )
    first_msg_at = await db.scalar(
        select(func.min(ChatMessage.created_at)).where(ChatMessage.conversation_id == conversation_id)
    )
    now = utc_now_db()
    spans_prior_day = bool(first_msg_at and first_msg_at.date() < now.date() and msg_count >= 4)
    should_suggest_fresh_window = bool(conv.chapter_id and (msg_count >= 40 or spans_prior_day))

    if not conv.chapter_id:
        return {
            "conversation_id": conversation_id,
            "chapter_id": None,
            "message_count": msg_count,
            "spans_prior_day": spans_prior_day,
            "should_suggest_fresh_window": False,
            "has_handoff": False,
            "handoff": None,
            "source_conversation_id": None,
            "source_conversation_title": None,
            "verbatim_tail_count": 0,
        }

    ctx = await build_chapter_continuation_context(
        db,
        user_id=user_id,
        chapter_id=int(conv.chapter_id),
        current_conversation_id=conversation_id,
        current_history_count=msg_count,
    )
    return {
        "conversation_id": conversation_id,
        "chapter_id": int(conv.chapter_id),
        "material_id": int(conv.material_id) if conv.material_id else None,
        "message_count": msg_count,
        "spans_prior_day": spans_prior_day,
        "should_suggest_fresh_window": should_suggest_fresh_window,
        "has_handoff": bool(ctx and (ctx.get("handoff") or ctx.get("source_conversation_id"))),
        "handoff": ctx.get("handoff") if ctx else None,
        "source_conversation_id": ctx.get("source_conversation_id") if ctx else None,
        "source_conversation_title": ctx.get("source_conversation_title") if ctx else None,
        "verbatim_tail_count": int(ctx.get("verbatim_tail_count") or 0) if ctx else 0,
    }


async def continue_chapter_in_new_window(
    db: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    settle_first: bool = True,
    provider: Any = None,
) -> dict[str, Any]:
    """Create a fresh clean conversation on the same chapter, inheriting full 3-layer state."""
    conv = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == conversation_id,
            ChatConversation.user_id == user_id,
        )
    )
    if conv is None:
        return {"status": "missing"}
    if not conv.chapter_id:
        return {"status": "no_chapter"}

    chapter_id = int(conv.chapter_id)
    material_id = int(conv.material_id) if conv.material_id else None
    project_id = int(conv.project_id) if conv.project_id else None
    study_mode = conv.study_mode
    chapter_title = await db.scalar(select(Chapter.title).where(Chapter.id == chapter_id))

    settlement_res: dict[str, Any] | None = None
    if settle_first:
        try:
            from app.services.session_settlement_service import settle_conversation_session

            settlement_res = await settle_conversation_session(
                db,
                user_id,
                conversation_id,
                trigger="handoff",
                provider=provider,
            )
        except Exception as exc:
            logger.debug("Best-effort settlement during chapter handoff skipped: %s", type(exc).__name__)
            settlement_res = None

    # Ensure chapter_learning_states records this conversation as last_conversation_id and has a fallback stop point
    existing_state = await db.scalar(
        select(ChapterLearningState).where(
            ChapterLearningState.user_id == user_id,
            ChapterLearningState.chapter_id == chapter_id,
        )
    )
    fallback_stop = None
    if not (existing_state and existing_state.current_stop_point):
        latest_user_msg = await db.scalar(
            select(ChatMessage.content)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role == "user",
                ChatMessage.status.in_(("completed", "interrupted")),
            )
            .order_by(desc(ChatMessage.id))
            .limit(1)
        )
        if latest_user_msg:
            cleaned = re.sub(r"\s+", " ", latest_user_msg).strip()
            fallback_stop = f"上次讨论到：{cleaned[:140]}"

    handoff = await upsert_chapter_learning_state(
        db,
        user_id=user_id,
        chapter_id=chapter_id,
        last_conversation_id=conversation_id,
        current_stop_point=fallback_stop,
    )

    base_title = (chapter_title or conv.title or "章节续学").strip()
    new_title = f"{base_title[:42]} · 续学"
    next_conv = ChatConversation(
        user_id=user_id,
        title=new_title[:100],
        project_id=project_id,
        material_id=material_id,
        chapter_id=chapter_id,
        study_mode=study_mode,
    )
    db.add(next_conv)
    await db.flush()
    await db.refresh(next_conv)

    return {
        "status": "created",
        "conversation": {
            "id": int(next_conv.id),
            "title": next_conv.title,
            "project_id": next_conv.project_id,
            "material_id": next_conv.material_id,
            "chapter_id": next_conv.chapter_id,
            "study_mode": next_conv.study_mode,
            "is_pinned": next_conv.is_pinned,
            "is_archived": next_conv.is_archived,
            "summary": next_conv.summary,
            "created_at": to_utc_iso(next_conv.created_at) if next_conv.created_at else "",
            "updated_at": to_utc_iso(next_conv.updated_at) if next_conv.updated_at else "",
        },
        "handoff": handoff,
        "settlement": settlement_res,
    }
