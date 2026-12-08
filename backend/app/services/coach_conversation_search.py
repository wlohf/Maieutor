"""Owner-scoped SQL retrieval across coach conversations.

The privacy toggle is checked server-side on every retrieval. A disabled toggle
restricts both summaries and raw message reads to the current conversation.
"""
from __future__ import annotations
from app.utils.utc import utc_now_db

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachPreference
from app.models.memory import ConversationSummary
from app.services.context_policy import query_terms, relevance
from app.services.context_builder import estimate_tokens


async def cross_conversation_enabled(db: AsyncSession, user_id: int) -> bool:
    value = await db.scalar(select(CoachPreference.cross_conversation_enabled).where(
        CoachPreference.user_id == user_id))
    return True if value is None else bool(value)


async def _allowed_conversations(db: AsyncSession, user_id: int, current_id: int | None):
    predicate = [ChatConversation.user_id == user_id]
    if not await cross_conversation_enabled(db, user_id):
        if not current_id:
            return []
        predicate.append(ChatConversation.id == current_id)
    return (await db.scalars(select(ChatConversation).where(*predicate)
                             .order_by(ChatConversation.updated_at.desc())
                             )).all()


async def recent_conversations_block(db: AsyncSession, user_id: int,
                                     current_id: int | None) -> str:
    if not await cross_conversation_enabled(db, user_id):
        return ''
    cutoff = utc_now_db() - timedelta(days=14)
    conversations = (await db.scalars(select(ChatConversation).where(
        ChatConversation.user_id == user_id,
        ChatConversation.id != current_id if current_id else True,
        ChatConversation.updated_at >= cutoff)
        .order_by(ChatConversation.updated_at.desc()).limit(5))).all()
    if not conversations:
        return ''
    summaries = (await db.scalars(select(ConversationSummary).where(
        ConversationSummary.user_id == user_id,
        ConversationSummary.conversation_id.in_([c.id for c in conversations])))).all()
    by_id = {s.conversation_id: s for s in summaries}
    lines = []
    for conv in conversations:
        summary = by_id.get(conv.id)
        if not summary or not summary.summary:
            continue
        text = (summary.summary or '').replace('\n', ' ')[:80]
        issues = (summary.open_questions or '')[:110]
        date = conv.updated_at.strftime('%m-%d') if conv.updated_at else ''
        line = f'{date} · {conv.title or "对话"} · {text} · 待解决：{issues}'
        if estimate_tokens('\n'.join(lines + [line])) > 600:
            break
        lines.append(line)
    return '\n'.join(lines)


async def search_conversations(db: AsyncSession, user_id: int, query: str,
                               *, current_id: int | None, since: str | None = None,
                               limit: int = 5) -> dict:
    conversations = await _allowed_conversations(db, user_id, current_id)
    if since:
        try:
            threshold = datetime.fromisoformat(since)
        except ValueError:
            threshold = None
        if threshold:
            conversations = [c for c in conversations if c.updated_at and c.updated_at >= threshold]
    if not conversations:
        return {'results': []}
    ids = [c.id for c in conversations]
    summaries = (await db.scalars(select(ConversationSummary).where(
        ConversationSummary.user_id == user_id,
        ConversationSummary.conversation_id.in_(ids)))).all()
    summary_by_id = {row.conversation_id: row for row in summaries}
    # Each message belongs to an owner-verified conversation (not a client ID).
    terms = query_terms(query)
    raw_score = sum((case((func.lower(ChatMessage.content).contains(t, autoescape=True), min(len(t), 8)),
                           else_=0) for t in terms), ChatMessage.id * 0)
    raw = (await db.scalars(select(ChatMessage).where(
        ChatMessage.conversation_id.in_(ids), raw_score > 0,
        ChatMessage.role.in_(('user', 'assistant')),
        ChatMessage.status.in_(('completed', 'interrupted')))
        .order_by(raw_score.desc(), ChatMessage.id.desc()).limit(80))).all()
    from app.services.context_policy import ContextRequest
    from app.services.memory_retrieval_service import semantic_candidates
    semantic, _ = await semantic_candidates(db, user_id, ContextRequest.from_query(query),
        kinds=("history", "raw"), current_id=current_id)
    semantic_ids = {int(hit.document.content["message_id"]) for hit in semantic
                    if hit.document.kind == "raw" and hit.document.conversation_id in ids}
    semantic_scores = {}
    for hit in semantic:
        cid = hit.document.conversation_id
        if cid in ids:
            semantic_scores[cid] = max(semantic_scores.get(cid, 0), hit.score)
    if semantic_ids:
        existing_ids = {m.id for m in raw}
        raw.extend((await db.scalars(select(ChatMessage).where(
            ChatMessage.id.in_(semantic_ids - existing_ids),
            ChatMessage.conversation_id.in_(ids),
            ChatMessage.status.in_(('completed', 'interrupted')))
            .execution_options(populate_existing=True))).all())
    if not await cross_conversation_enabled(db, user_id):
        conversations = [c for c in conversations if c.id == current_id]
    by_conv = defaultdict(list)
    for m in raw:
        if (m.content or '').strip():
            by_conv[m.conversation_id].append(m)
    terms = query_terms(query)
    scored = []
    for conv in conversations:
        summary = summary_by_id.get(conv.id)
        summary_text = summary.summary if summary else ''
        matches = [m for m in by_conv[conv.id] if m.id in semantic_ids or any(t in m.content.lower() for t in terms)]
        score = 2.0 * relevance(query, conv.title or '', summary_text or '') + semantic_scores.get(conv.id, 0.0)
        if matches:
            score += 1.0 + sum(relevance(query, m.content) for m in matches[:4])
        if not terms or score <= 0:
            continue
        entries = sorted(by_conv[conv.id], key=lambda m: m.id)
        positions = {m.id: i for i, m in enumerate(entries)}
        clips = []
        for hit in matches[:3]:
            from app.services.memory_source_service import message_document
            from app.services.memory_retrieval_service import excerpt_content
            nearby = await read_conversation(db, user_id, conv.id, current_id=current_id,
                                             around_message_id=hit.id, max_messages=3)
            neighborhood = nearby.get("messages", [])
            position = next((i for i, row in enumerate(neighborhood) if row["id"] == hit.id), -1)
            if position < 0:
                continue
            excerpt = excerpt_content(message_document(hit), query, max_chars=320)
            clips.append({
                'message_id': hit.id, 'role': hit.role, 'excerpt': excerpt["text"],
                'before': neighborhood[position - 1]["content"][:180] if position > 0 else '',
                'after': neighborhood[position + 1]["content"][:180] if position + 1 < len(neighborhood) else '',
                'excerpt_start': excerpt.get("excerpt_start", 0),
            })
        scored.append((score, conv.updated_at or datetime.min, {
            'conversation_id': conv.id, 'title': conv.title,
            'updated_at': conv.updated_at.isoformat() if conv.updated_at else '',
            'summary': (summary_text or '')[:600],
            'matches': clips,
        }))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return {'query': query, 'results': [entry for _, _, entry in scored[:max(1, min(10, limit))]]}


async def read_conversation(db: AsyncSession, user_id: int, conversation_id: int,
                            *, current_id: int | None, around_message_id: int | None = None,
                            max_messages: int = 10) -> dict:
    target_conv = await db.scalar(select(ChatConversation).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
    if target_conv is None:
        return {'error': 'not_found_or_not_permitted'}
    if conversation_id != current_id and not await cross_conversation_enabled(db, user_id):
        # Allow reading sibling windows that belong to the exact same chapter for T3.2 continuation.
        same_chapter = False
        if current_id and target_conv.chapter_id:
            current_chapter_id = await db.scalar(select(ChatConversation.chapter_id).where(
                ChatConversation.id == current_id, ChatConversation.user_id == user_id))
            same_chapter = (current_chapter_id is not None and int(current_chapter_id) == int(target_conv.chapter_id))
        if not same_chapter:
            return {'error': 'not_found_or_not_permitted'}
    predicates = (ChatMessage.conversation_id == conversation_id,
        ChatMessage.status.in_(('completed', 'interrupted')),
        ChatMessage.role.in_(('user', 'assistant')),
        func.trim(func.coalesce(ChatMessage.content, '')) != '')
    total = await db.scalar(select(func.count()).select_from(ChatMessage).where(*predicates))
    count = max(1, min(20, int(max_messages)))
    if around_message_id is not None:
        anchor = await db.scalar(select(ChatMessage.id).where(*predicates, ChatMessage.id == around_message_id))
        if anchor is None:
            return {'error': 'message_not_found'}
        position = await db.scalar(select(func.count()).select_from(ChatMessage).where(
            *predicates, ChatMessage.id < around_message_id))
        start = max(0, min(position - count // 2, total - count))
    else:
        start = max(0, total - count)
    items = (await db.scalars(select(ChatMessage).where(*predicates).order_by(ChatMessage.id)
        .offset(start).limit(count).execution_options(populate_existing=True))).all()
    return {'conversation_id': conversation_id, 'total_messages': total,
            'messages': [{'id': m.id, 'role': m.role, 'content': m.content[:4000]} for m in items]}
