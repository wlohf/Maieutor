"""Owner-scoped coach history, tool receipts, and lossless-first compaction."""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage, ChatToolCall, ChatTurn
from app.models.memory import ConversationSummary
from app.services.context_builder import estimate_tokens
from app.services.conversation_digest import DIGEST_MAX_CHARS
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.mutation_lock import lock_user_mutation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HistoryMessage:
    id: int
    role: str
    content: str

    def wire(self) -> dict:
        return {'role': self.role, 'content': self.content}


async def load_coach_history(db: AsyncSession, user_id: int, conversation_id: int | None,
                             *, exclude_turn_id: str | None = None, include_last_exercise: bool = False) -> list[HistoryMessage]:
    """Never trust client-supplied history; scope it to owned, persisted messages."""
    if conversation_id is None:
        return []
    conv = await db.scalar(select(ChatConversation).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
    if conv is None:
        raise HTTPException(status_code=404, detail='对话不存在')
    # Covered originals remain in SQL, but are not loaded again on every turn.
    # Unsummarized messages are never silently dropped.
    stored = await db.scalar(select(ConversationSummary).where(
        ConversationSummary.conversation_id == conversation_id,
        ConversationSummary.user_id == user_id,
        ConversationSummary.summary.is_not(None), ConversationSummary.summary != ''))
    # Either producer can own the cumulative summary; both watermarks are
    # monotonic, and all replacements are fenced against the whole snapshot.
    covered = max(stored.covers_until_message_id or 0,
                  stored.digest_until_message_id or 0) if stored else 0
    stmt = select(ChatMessage).where(
        ChatMessage.conversation_id == conversation_id,
        ChatMessage.id > (covered or 0),
        ChatMessage.role.in_(('user', 'assistant')),
        ChatMessage.status.in_(('completed', 'interrupted')))
    if exclude_turn_id is not None:
        stmt = stmt.where(ChatMessage.turn_id.is_(None) | (ChatMessage.turn_id != str(exclude_turn_id)))
    rows = (await db.scalars(stmt.order_by(ChatMessage.id))).all()
    rows = [m for m in rows if (m.content or '').strip()]
    # The last five assistant messages carry compact tool receipts; a detailed
    # result is recovered through get_tool_result by owner and record ID.
    assistants = [m.id for m in rows if m.role == 'assistant'][-5:]
    receipt_by_id: dict[int, list[ChatToolCall]] = defaultdict(list)
    if assistants:
        receipts = (await db.scalars(select(ChatToolCall).where(
            ChatToolCall.user_id == user_id, ChatToolCall.conversation_id == conversation_id,
            ChatToolCall.message_id.in_(assistants)).order_by(
                ChatToolCall.round, ChatToolCall.call_index))).all()
        for item in receipts:
            receipt_by_id[item.message_id].append(item)
    out = []
    for message in rows:
        content = message.content
        if message.id in receipt_by_id:
            summaries = [f'{receipt.result_digest}（记录 #{receipt.id}；可用 get_tool_result 展开）'
                         for receipt in receipt_by_id[message.id]]
            content += '\n\n[本轮查询记录]\n' + '\n'.join(summaries) + '\n[/本轮查询记录]'
            if (include_last_exercise and message is rows[-1] and message.status == 'completed'
                    and any(r.tool_name == 'present_question_set' and r.status == 'ok' for r in receipt_by_id[message.id])):
                from app.services.chat_question_sets import free_practice_prompts
                prompts = await free_practice_prompts(db, user_id, conversation_id, message.id)
                if prompts:
                    content += '\n' + wrap_untrusted_context('上轮可见随堂练习原题（讲评以此为准）',
                        '\n\n'.join(prompts[:5]), source='previous_exercise')
        out.append(HistoryMessage(message.id, message.role, content))
    # The Messages API requires a user-leading history; preserve full turn pairs.
    first_user = next((i for i, message in enumerate(out) if message.role == 'user'), len(out))
    return out[first_user:]


async def persist_tool_receipts(user_id: int, conversation_id: int | None,
                                turn_id: str, records: list[dict], *,
                                stop_reason: str | None = None, sessionmaker=None) -> None:
    if not conversation_id or (not records and not stop_reason):
        return
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    async with sessionmaker() as db:
        conv = await db.scalar(select(ChatConversation).where(
            ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
        if conv is None:
            raise HTTPException(404, '对话不存在')
        response = await db.scalar(select(ChatMessage).where(
            ChatMessage.conversation_id == conversation_id, ChatMessage.turn_id == str(turn_id),
            ChatMessage.role == 'assistant'))
        if response is None:
            raise HTTPException(409, '对话回复不存在')
        turn = await db.get(ChatTurn, str(turn_id))
        if turn and turn.user_id == user_id and stop_reason:
            turn.stop_reason = stop_reason[:24]
        existing = set((await db.scalars(select(ChatToolCall.call_id).where(
            ChatToolCall.user_id == user_id, ChatToolCall.conversation_id == conversation_id,
            ChatToolCall.turn_id == str(turn_id)))).all())
        for r in records:
            call_id = str(r['call_id'])[:128]
            if call_id in existing:
                continue
            existing.add(call_id)
            db.add(ChatToolCall(
                user_id=user_id, conversation_id=conversation_id,
                message_id=response.id, turn_id=str(turn_id),
                call_id=call_id, round=int(r.get('round', 0)),
                call_index=int(r.get('call_index', 0)),
                tool_name=str(r.get('tool_name', ''))[:80],
                args=json.dumps(r.get('args', {}), ensure_ascii=False),
                status=str(r.get('status', 'error'))[:20],
                result_text=str(r.get('result_text', ''))[:32000],
                result_digest=str(r.get('result_digest', ''))[:300],
                sources=json.dumps(r.get('sources', []), ensure_ascii=False),
                draft_id=r.get('draft_id'), duration_ms=int(r.get('duration_ms', 0)),
            ))
        await db.commit()


async def tool_process_for_messages(db: AsyncSession, user_id: int, conversation_id: int,
                                    messages: list[ChatMessage]) -> dict[int, list[dict]]:
    ids = [message.id for message in messages if message.role == 'assistant']
    if not ids:
        return {}
    records = (await db.scalars(select(ChatToolCall).where(
        ChatToolCall.user_id == user_id,
        ChatToolCall.conversation_id == conversation_id,
        ChatToolCall.message_id.in_(ids)).order_by(
            ChatToolCall.round, ChatToolCall.call_index))).all()
    result: dict[int, list[dict]] = defaultdict(list)
    for entry in records:
        try:
            args = json.loads(entry.args or '{}')
            sources = json.loads(entry.sources or '[]')
        except ValueError:
            args, sources = {}, []
        from app.services.tool_registry import COACH_READ_TOOLS, COACH_DRAFT_TOOLS
        spec = COACH_READ_TOOLS.get(entry.tool_name) or COACH_DRAFT_TOOLS.get(entry.tool_name)
        result[entry.message_id].append({
            'call_id': entry.call_id, 'tool': entry.tool_name,
            'label': (spec.label if spec else entry.tool_name), 'preview': str(args.get('query', ''))[:160],
            'status': entry.status, 'summary': entry.result_digest,
            'duration_ms': entry.duration_ms, 'round': entry.round,
            'sources': sources if isinstance(sources, list) else [],
        })
    return result


def estimate_wire_messages(messages: list[dict]) -> int:
    """One estimator for coach preparation and actual protocol tool rounds.

    Large base64 image URLs are counted as the previous [image] placeholder.
    """
    def without_base64(value):
        if isinstance(value, dict):
            if value.get('type') in ('image_url', 'input_image', 'image'):
                return '[image]'
            return {key: without_base64(part) for key, part in value.items()}
        if isinstance(value, list):
            return [without_base64(item) for item in value]
        return value
    return estimate_tokens(json.dumps(without_base64(messages), ensure_ascii=False, default=str))


@dataclass(frozen=True)
class CoachContextPlan:
    effective: int
    fixed: int
    extras_cap: int
    tool_tokens: int
    compress_at: int
    compact_to: int


def plan_context_budget(provider, system_prompt: str, current: dict, *,
                        tool_declarations: list[dict] | None = None,
                        system_tokens_floor: int = 0) -> CoachContextPlan:
    """Fixed = system + current + tools + pure safety guard + 32 response tokens."""
    from app.ai.model_profile import compute_budget, resolve_profile
    profile = getattr(provider, 'model_profile', None) or resolve_profile(
        getattr(provider, 'base_url', ''), getattr(provider, 'model', 'unknown'),
        user={'context_window': getattr(provider, 'max_context_tokens', None)})
    tool_tokens = estimate_tokens(json.dumps(tool_declarations or [], ensure_ascii=False)) if tool_declarations else 0
    budget = compute_budget(profile, tool_tokens=tool_tokens)
    fixed = (max(estimate_tokens(system_prompt), system_tokens_floor)
             + estimate_wire_messages([current]) + tool_tokens + budget.safety_margin + 32)
    if fixed > budget.effective_context:
        raise HTTPException(422, '当前问题与必要指令超过上下文上限，请缩短问题或提高模型的上下文上限。')
    extras_cap = max(0, min(12000, budget.effective_context // 10,
                            (budget.compress_at - fixed) // 2))
    return CoachContextPlan(budget.effective_context, fixed, extras_cap, tool_tokens,
                            budget.compress_at, budget.compact_to)


def coach_tool_declarations(provider, enabled_tools: dict | None = None) -> list[dict]:
    codec = getattr(provider, 'codec', None)
    if codec is None or not enabled_tools:
        return []
    from app.services.tool_registry import coach_tool_schema
    return [coach_tool_schema(spec, codec.protocol) for spec in enabled_tools.values()]


async def proactive_compact_conversation(db: AsyncSession, user_id: int,
                                         conversation_id: int) -> bool:
    """70% proactive digest using the same budget as send, not a fake tiny prompt."""
    history = await load_coach_history(db, user_id, conversation_id)
    if len(history) < 4:
        return False
    from app.ai.factory import AIProviderFactory
    from app.services.tool_registry import COACH_READ_TOOLS, COACH_DRAFT_TOOLS, COACH_PRACTICE_TOOLS
    provider = await AIProviderFactory.create_provider(
        db=db, user_id=user_id, scenario='chat_main')
    declarations = coach_tool_declarations(provider, {**COACH_READ_TOOLS, **COACH_DRAFT_TOOLS, **COACH_PRACTICE_TOOLS})
    current = {'role': 'user', 'content': ''}
    plan = plan_context_budget(provider, '', current, tool_declarations=declarations,
                               system_tokens_floor=2000)
    _, _, count = await prepare_context_window(
        db, user_id, conversation_id, history, current, '',
        provider, trigger_ratio=0.7, plan=plan, extras_tokens=plan.extras_cap)
    return count > 0


async def get_tool_receipt(db: AsyncSession, user_id: int, receipt_id: int):
    return await db.scalar(select(ChatToolCall).where(
        ChatToolCall.id == receipt_id, ChatToolCall.user_id == user_id))


async def prepare_context_window(db: AsyncSession, user_id: int, conversation_id: int | None,
                                 history: list[HistoryMessage], current: dict,
                                 system_prompt: str, provider, *,
                                 trigger_ratio: float = 0.8,
                                 plan: CoachContextPlan | None = None,
                                 extras_tokens: int = 0,
                                 compact_status: dict | None = None) -> tuple[list[dict], str, int]:
    """Compress only after counting ALL fixed context, actual extras, and tool declarations.

    Failed digests never advance the DB cursor and never make a conversation unusable.
    """
    plan = plan or plan_context_budget(provider, system_prompt, current)
    summary = None
    covers = 0
    if conversation_id:
        summary = await db.scalar(select(ConversationSummary).where(
            ConversationSummary.user_id == user_id,
            ConversationSummary.conversation_id == conversation_id))
        if summary and summary.summary:
            covers = max(summary.covers_until_message_id or 0,
                         summary.digest_until_message_id or 0)
    pending = [m for m in history if m.id > covers]
    existing = (summary.summary or '') if summary and covers else ''

    def prefix_for(digest: str) -> str:
        return ('\n[较早对话的 AI 累计摘要]\n'
                + wrap_untrusted_context('对话历史摘要', digest, source='conversation_digest')
                + '\n[/较早对话的 AI 累计摘要]') if digest else ''

    def total_cost(kept: list[HistoryMessage], digest: str) -> int:
        return (plan.fixed + extras_tokens + estimate_tokens(prefix_for(digest))
                + estimate_wire_messages([m.wire() for m in kept]))

    if total_cost(pending, existing) < int(plan.effective * trigger_ratio):
        return [m.wire() for m in pending] + [current], system_prompt + prefix_for(existing), 0

    def keep_recent(limit: int, digest: str) -> list[HistoryMessage]:
        remaining = max(0, limit - plan.fixed - extras_tokens - estimate_tokens(prefix_for(digest)))
        result: list[HistoryMessage] = []
        for message in reversed(pending):
            cost = estimate_wire_messages([message.wire()])
            if cost > remaining:
                break
            result.insert(0, message)
            remaining -= cost
        # Never lead the Anthropic Messages API with an orphan assistant reply.
        while result and result[0].role != 'user':
            result.pop(0)
        return result

    # Leave room for the newly generated digest (up to 3000 characters) as well.
    digest_reserve = min(DIGEST_MAX_CHARS, plan.effective // 10)
    kept = keep_recent(plan.compact_to - digest_reserve, existing)
    dropped = pending[:len(pending) - len(kept)]
    if not dropped or not conversation_id:
        # No durable digest source: keep recent messages only for this request.
        kept = keep_recent(plan.compress_at - 1, existing)
        if compact_status is not None:
            compact_status.update(phase='fallback_trim', summarized_messages=0)
        return [m.wire() for m in kept] + [current], system_prompt + prefix_for(existing) + (
            '\n更早的对话这次没有整理进摘要；需要时用 read_conversation 查看。'), 0

    from app.services.conversation_digest import digest_history_slice
    from app.i18n import user_locale
    from app.services.behavior_evidence_service import resolve_analysis_time_zone
    from app.services.coach_time_service import current_time_line
    # Snapshot primitive values, then release the read transaction while the
    # external model runs. Never carry an ORM summary across this boundary.
    owner = await db.scalar(select(ChatConversation.id).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id))
    if owner is None:
        raise HTTPException(status_code=404, detail='对话不存在')
    snapshot = (summary.id, summary.covers_until_message_id,
                summary.digest_until_message_id, summary.summary) if summary else None
    zone, origin = await resolve_analysis_time_zone(db, user_id)
    locale = await user_locale(db, user_id)
    time_line = current_time_line(zone, unknown_time_zone=(origin != 'coach_preference'))
    from app.services.distillation_policy_service import build_digest_policy_prompt, get_distillation_policy
    digest_policy_prompt = build_digest_policy_prompt(await get_distillation_policy(db, user_id))
    await db.rollback()
    try:
        updated = await digest_history_slice(provider=provider, previous=existing,
                                             messages=dropped, time_line=time_line, locale=locale,
                                             conversation_id=conversation_id,
                                             policy_prompt=digest_policy_prompt)
        if not updated:
            raise RuntimeError('empty coach digest')
    except Exception as exc:
        logger.warning('Coach digest failed without advancing cursor: %s', type(exc).__name__)
        kept = keep_recent(plan.compress_at - 128, existing)
        if compact_status is not None:
            compact_status.update(phase='fallback_trim', summarized_messages=0)
        return [m.wire() for m in kept] + [current], system_prompt + prefix_for(existing) + (
            '\n更早的对话这次没有整理进摘要；需要时用 read_conversation 查看。'), 0

    # Serialize only the short write phase on the owner conversation. SQLite
    # ignores FOR UPDATE, so acquire its write reservation before re-reading.
    await lock_user_mutation(db, user_id)
    owner_stmt = select(ChatConversation.id).where(
        ChatConversation.id == conversation_id, ChatConversation.user_id == user_id)
    if db.get_bind().dialect.name == 'sqlite':
        await db.execute(update(ChatConversation).where(
            ChatConversation.id == conversation_id, ChatConversation.user_id == user_id
        ).values(id=ChatConversation.id))
    owner = await db.scalar(owner_stmt.with_for_update())
    if owner is None:
        await db.rollback()
        raise HTTPException(status_code=404, detail='对话不存在')
    summary = await db.scalar(select(ConversationSummary).where(
        ConversationSummary.user_id == user_id,
        ConversationSummary.conversation_id == conversation_id
    ).execution_options(populate_existing=True))
    actual = (summary.id, summary.covers_until_message_id,
              summary.digest_until_message_id, summary.summary) if summary else None
    if actual != snapshot:
        # Another digest won the race. Its durable coverage must not regress.
        await db.rollback()
        kept = keep_recent(plan.compress_at - 128, existing)
        if compact_status is not None:
            compact_status.update(phase='concurrent_digest', summarized_messages=0)
        return [m.wire() for m in kept] + [current], system_prompt + prefix_for(existing), 0

    # Keep the complete model-distilled digest intact in DB (no mid-sentence hard chop).
    # Only the per-request view below is trimmed if a smaller model window requires it.
    if summary is None:
        summary = ConversationSummary(user_id=user_id, conversation_id=conversation_id,
                                      summary=updated, covers_until_message_id=dropped[-1].id)
        db.add(summary)
    else:
        summary.summary = updated
        summary.covers_until_message_id = dropped[-1].id
    await db.flush()
    # Keep the whole durable digest in DB. Limit only the request view if the
    # model window became smaller; the source remains recoverable.
    visible = updated
    while total_cost(kept, visible) >= plan.compress_at and len(visible) > 120:
        visible = visible[:len(visible) * 3 // 4]
    if total_cost(kept, visible) >= plan.compress_at:
        kept = []
    if compact_status is not None:
        compact_status.update(phase='digest', summarized_messages=len(dropped))
    return [m.wire() for m in kept] + [current], system_prompt + prefix_for(visible), len(dropped)
