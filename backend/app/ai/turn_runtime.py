"""Owner-scoped, protocol-neutral streaming tool loop for coach chats.

This module intentionally does not mutate knowledge: all exposed tools are read
operations. S6 adds persisted, user-confirmed write drafts.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from copy import deepcopy
from dataclasses import replace
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from pydantic import ValidationError

from app.ai.codecs.base import AssistantTurn, NormalizedEvent, ToolCallAssembler
from app.ai.protocols import CHAT_COMPLETIONS, MESSAGES, RESPONSES
from app.services.context_builder import estimate_tokens
from app.services.coach_chat_store import estimate_wire_messages
from app.ai.model_profile import compute_budget, images_enabled
from app.services.tool_registry import COACH_READ_TOOLS, ToolSpec, coach_tool_schema
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.async_cleanup import cancel_and_drain, close_stream

# Plan optional automatic note-RAG and primary tool access together, before
# assembling context; the Runtime itself retains all tool execution authority.
from app.services.ai_tool_router import RuntimeRouteDecision, route_runtime_capabilities


async def plan_runtime_route(db, *, user_id: int, user_message: str, tool_names: list[str],
                             has_explicit_materials: bool = False, has_image: bool = False,
                             has_selected_skill: bool = False, resume: bool = False) -> RuntimeRouteDecision:
    return await route_runtime_capabilities(
        db, user_id=user_id, user_message=user_message, tool_names=tool_names,
        has_explicit_materials=has_explicit_materials, has_image=has_image,
        has_selected_skill=has_selected_skill, resume=resume,
    )


MAX_ROUNDS = 30
logger = logging.getLogger(__name__)
TOOL_STAGE_SECONDS = 300
MAX_CONCURRENT_TOOLS = 4
MAX_RESULT_CHARS = 8000
TOOL_VISION_MARKER = '[工具原图视觉分析]'
TOOL_VISION_RELEASED = '[此前已查看的原图已释放以节省上下文]'


def _release_tool_vision(history: list[dict], *, keep_latest: int = 0) -> int:
    """Release only our injected images, never user uploads or tool-result IDs."""
    vision_messages = [
        msg for msg in history if isinstance(msg.get('content'), list)
        and any(isinstance(block, dict) and block.get('type') == 'text'
                and str(block.get('text', '')).startswith(TOOL_VISION_MARKER)
                for block in msg['content'])
    ]
    changed = 0
    for msg in vision_messages[:max(0, len(vision_messages) - keep_latest)]:
        blocks = []
        for block in msg['content']:
            if isinstance(block, dict) and block.get('type') == 'image_url':
                blocks.append({'type': 'text', 'text': TOOL_VISION_RELEASED})
                changed += 1
            else:
                blocks.append(block)
        msg['content'] = blocks
    return changed


def _vision_attachments(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    attachments = []
    for item in value:
        if not isinstance(item, dict):
            continue
        data_url = item.get('data_url')
        if not (isinstance(data_url, str) and data_url.startswith('data:image/')
                and ';base64,' in data_url):
            continue
        att = {'data_url': data_url,
               'detail': item.get('detail') if item.get('detail') in ('auto', 'high', 'low') else 'auto'}
        for key in ('label', 'url'):
            if isinstance(item.get(key), str) and not item[key].startswith('data:'):
                att[key] = item[key][:500]
        attachments.append(att)
        if len(attachments) == 4:
            break
    return attachments


def _append_tool_vision(history: list[dict], protocol: str, responses: list[dict]) -> None:
    attachments = [att for response in responses
                   for att in response.get('vision_attachments', [])][:4]
    if not attachments:
        return
    _release_tool_vision(history)
    text = (TOOL_VISION_MARKER +
            ' 以下为工具读取的资料原图，仅供视觉分析；回复引用时请使用标注的标准站内链接，不要输出 base64。\n' +
            '\n'.join(f'- {att.get("label") or "资料图片"} -> {att.get("url") or "未提供站内链接"}'
                      for att in attachments))
    blocks = [{'type': 'text', 'text': text}] + [
        {'type': 'image_url', 'image_url': {'url': att['data_url'], 'detail': att['detail']}}
        for att in attachments]
    if (protocol == MESSAGES and history and history[-1].get('role') == 'user'
            and isinstance(history[-1].get('content'), list)):
        history[-1] = {**history[-1], 'content': [*history[-1]['content'], *blocks]}
    else:
        history.append({'role': 'user', 'content': blocks})


def compact_old_tool_results(history: list[dict], protocol: str,
                             *, keep_latest: int = 2, excerpt_chars: int = 350) -> tuple[list[dict], int]:
    """Trim wire content while retaining every tool-use/result ID and reasoning item.

    All detailed results remain in chat_tool_calls and may be reopened via
    get_tool_result. This is deterministic shortening; not a fabricated AI
    summary. The tool call pairing and original ordering are never changed.
    """
    out = deepcopy(history)
    refs: list[tuple[int, int | None]] = []
    for idx, msg in enumerate(out):
        if protocol == CHAT_COMPLETIONS and msg.get('role') == 'tool':
            refs.append((idx, None))
        elif protocol == RESPONSES and msg.get('type') == 'function_call_output':
            refs.append((idx, None))
        elif protocol == MESSAGES and msg.get('role') == 'user' and isinstance(msg.get('content'), list):
            for block_ix, block in enumerate(msg['content']):
                if isinstance(block, dict) and block.get('type') == 'tool_result':
                    refs.append((idx, block_ix))
    changed = _release_tool_vision(out, keep_latest=keep_latest)
    for idx, block_ix in refs[:max(0, len(refs) - keep_latest)]:
        field = 'output' if protocol == RESPONSES else 'content'
        target = out[idx] if block_ix is None else out[idx]['content'][block_ix]
        value = target.get(field)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if len(text) <= excerpt_chars + 120:
            continue
        target[field] = (
            '[Earlier tool result shortened to preserve context; detailed data '
            'is saved and can be recovered via get_tool_result. Excerpt:] '
            + text[:excerpt_chars])
        changed += 1
    return out, changed


def _plain_history_text_nodes(history: list[dict], protocol: str) -> list[int]:
    return [ix for ix, msg in enumerate(history)
            if isinstance(msg.get('content'), str) and msg.get('content') and
            msg.get('role') in ('user', 'assistant')]


async def compact_plain_history_with_ai(provider, history: list[dict], protocol: str,
                                        target_tokens: int | None = None) -> tuple[list[dict], int]:
    """Chunk-digest older plain text. Preserve the newest user message and wire IDs."""
    from types import SimpleNamespace
    from app.services.conversation_digest import digest_history_slice
    from app.services.coach_time_service import current_time_line
    nodes = _plain_history_text_nodes(history, protocol)
    last_user = next((ix for ix in reversed(nodes) if history[ix].get('role') == 'user'), None)
    old = [ix for ix in nodes if ix != last_user and (last_user is None or ix < last_user)]
    if not old:
        return history, 0
    # digest_history_slice handles arbitrarily long messages in bounded chunks.
    entries = [SimpleNamespace(id=ix, role=history[ix]['role'],
                               content=history[ix]['content']) for ix in old]
    try:
        digest = await digest_history_slice(
            provider=provider, previous='', messages=entries,
            time_line=current_time_line('UTC', unknown_time_zone=True))
        if not digest:
            return history, 0
    except Exception:
        return history, 0
    compacted = deepcopy(history)
    compacted[old[0]]['content'] = '[Earlier conversation AI digest] ' + digest
    for ix in old[1:]:
        compacted[ix]['content'] = '[Previously summarized conversation text]'
    return compacted, len(old)


ToolExecutor = Callable[..., Awaitable[Any]]


def _wire_messages(protocol: str, messages: list[dict], system_prompt: str) -> list[dict]:
    if protocol == MESSAGES:
        # The Messages API takes system separately and must start with a user.
        return list(messages)
    if not system_prompt:
        return list(messages)
    return [{'role': 'system' if protocol == CHAT_COMPLETIONS else 'developer',
             'content': system_prompt}, *messages]


def _estimate(messages: list[dict], system_prompt: str) -> int:
    # The system/developer message is already represented by system_prompt;
    # do not count it twice on OpenAI wire protocols.
    content_messages = messages[1:] if messages and messages[0].get('role') in ('system', 'developer') else messages
    return estimate_wire_messages(content_messages) + estimate_tokens(system_prompt)


def _tool_tokens(tools: list[dict]) -> int:
    return estimate_tokens(json.dumps(tools, ensure_ascii=False))


async def _messages_http_stream(provider, body: dict, codec) -> AsyncIterator[NormalizedEvent]:
    """Reuse the provider's DNS-pinned no-proxy httpx client, not a new SDK."""
    assembler = ToolCallAssembler()
    thinking: dict[int, dict] = {}
    async with provider._http_client() as client:
        async with client.stream('POST', provider._messages_url(),
                                 headers=provider._headers(), json=body) as response:
            if getattr(response, 'status_code', 200) >= 400:
                # StreamingResponse bodies must be buffered before raising to
                # retain the provider's exact 400 reason for safe classification.
                await response.aread()
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith('data:'):
                    continue
                payload = line[5:].strip()
                if not payload or payload == '[DONE]':
                    continue
                try:
                    event = json.loads(payload)
                except ValueError:
                    continue
                if event.get('type') == 'error':
                    raise RuntimeError('Anthropic model stream returned an error')
                idx = event.get('index')
                kind = event.get('type')
                block = event.get('content_block') or {}
                delta = event.get('delta') or {}
                if kind == 'content_block_start' and block.get('type') in ('thinking', 'redacted_thinking'):
                    thinking[idx] = dict(block)
                elif kind == 'content_block_delta' and idx in thinking:
                    if delta.get('type') == 'thinking_delta':
                        piece = delta.get('thinking', '')
                        thinking[idx]['thinking'] = thinking[idx].get('thinking', '') + piece
                        if piece:
                            yield NormalizedEvent('ThinkingDelta', {'text': piece})
                    elif delta.get('type') == 'signature_delta':
                        thinking[idx]['signature'] = thinking[idx].get('signature', '') + delta.get('signature', '')
                elif kind == 'content_block_stop' and idx in thinking:
                    yield NormalizedEvent('Opaque', {'raw': thinking.pop(idx), 'index': idx})
                if kind == 'content_block_start' and block.get('type') in ('thinking', 'redacted_thinking'):
                    continue
                if kind == 'content_block_delta' and delta.get('type') in ('thinking_delta', 'signature_delta'):
                    continue
                for normalized in assembler.accept(codec.parse_event(event)):
                    yield normalized


async def provider_events(provider, codec, body: dict) -> AsyncIterator[NormalizedEvent]:
    if codec.protocol == MESSAGES:
        stream = _messages_http_stream(provider, body, codec)
    else:
        stream = codec.stream(provider.client, body)
    try:
        async for event in stream:
            yield event
    finally:
        await close_stream(stream)


def _extract_opaque_thinking(data: dict) -> str:
    """Extract visible reasoning delta from provider-specific opaque payloads without mutating them."""
    raw = data.get('raw') if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return ''
    reasoning_content = raw.get('reasoning_content')
    if isinstance(reasoning_content, str) and reasoning_content:
        return reasoning_content
    if raw.get('type') == 'thinking_delta' and isinstance(raw.get('thinking'), str) and raw['thinking']:
        return raw['thinking']
    if raw.get('type') == 'reasoning' and isinstance(raw.get('summary'), list):
        parts = [
            item.get('text', '')
            for item in raw['summary']
            if isinstance(item, dict) and isinstance(item.get('text'), str) and item.get('text')
        ]
        if parts:
            return '\n'.join(parts)
    return ''


def _assistant_turn(protocol: str, model: str, text: str, calls: list[dict],
                    opaque: list[dict]) -> AssistantTurn:
    """Keep vendor-specific reasoning and tool call identifiers in wire replay."""
    if protocol == MESSAGES:
        blocks = [o['raw'] for o in opaque if o.get('raw', {}).get('type') in ('thinking', 'redacted_thinking')]
        if text:
            blocks.append({'type': 'text', 'text': text})
        blocks += [{'type': 'tool_use', 'id': call['id'], 'name': call['name'],
                    'input': call['arguments']} for call in calls]
        return AssistantTurn(protocol, model, text=text, tool_calls=calls, opaque=opaque, raw=blocks)
    if protocol == RESPONSES:
        raw = [o['raw'] for o in opaque if o.get('raw', {}).get('type') == 'reasoning']
        if text:
            raw.append({'role': 'assistant', 'content': text})
        raw += [{'type': 'function_call', 'call_id': call['id'], 'name': call['name'],
                 'arguments': json.dumps(call['arguments'], ensure_ascii=False)}
                for call in calls]
        return AssistantTurn(protocol, model, text=text, tool_calls=calls, opaque=opaque, raw=raw)
    message = {'role': 'assistant', 'content': text or None}
    if calls:
        message['tool_calls'] = [{'id': call['id'], 'type': 'function',
                                  'function': {'name': call['name'], 'arguments':
                                               json.dumps(call['arguments'], ensure_ascii=False)}}
                                 for call in calls]
    reasoning = ''.join(str(o.get('raw', {}).get('reasoning_content', '')) for o in opaque)
    if reasoning:
        message['reasoning_content'] = reasoning
    return AssistantTurn(protocol, model, text=text, tool_calls=calls,
                         opaque=opaque, raw=[message])


def _truncate_result(value: Any, limit: int = MAX_RESULT_CHARS) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > limit:
        return text[:limit] + '\n[truncated: true; use a read_* tool to fetch more]'
    return text


def _digest_result(name: str, value: Any) -> str:
    """A factual, bounded receipt that is useful without another tool call."""
    labels = {
        'search_wrong_questions': '错题', 'search_notes': '笔记',
        'search_materials': '学习资料', 'search_memories': '记忆',
        'search_conversations': '历史对话', 'get_review_queue': '复习项',
        'search_concepts': '概念', 'get_study_stats': '学习统计',
        'web_search': '网页', 'read_material': '资料内容',
        'fetch_url': '网页正文',
        'list_material_images': '资料配图',
        'inspect_material_image': '资料原图',
        'present_question_set': '交互题卡',
        'present_mindmap': '思维导图',
        'trace_concept_graph': '知识图谱诊断',
        'get_learning_timeline': '认知演变时间线',
        'search_persona_quotes': '角色语录库',
        'save_persona_quote': '收藏角色语录',
        'get_distillation_policy': '提炼与洞察策略',
        'update_distillation_policy': '调整提炼与洞察策略',
    }
    label = labels.get(name, name)
    if not isinstance(value, dict):
        return f'{label}：返回完成'
    if value.get('error'):
        if value.get('status') == 'needs_refinement':
            return f'{label}：需按细粒度要求补充后重试'
        return f'{label}：查询失败'
    if name == 'present_mindmap' and value.get('status') == 'presented':
        title = ' '.join(str(value.get('title') or '').split())[:80]
        nodes = int(value.get('node_count') or 0)
        rels = int(value.get('relation_count') or 0)
        rel_tag = f' · {rels} 条跨分支关联' if rels else ''
        return f'已生成思维导图《{title}》（{nodes} 节点{rel_tag}）'
    if name == 'trace_concept_graph':
        if not value.get('found'):
            return f'图谱诊断：未找到《{str(value.get("query") or "")[:40]}》'
        cname = str((value.get('concept') or {}).get('name') or '')[:40]
        gaps = len(value.get('prerequisite_gaps') or [])
        paths = len(value.get('learning_paths') or [])
        return f'图谱诊断《{cname}》：{gaps} 个前置缺口 · {paths} 条学习路径'
    if name == 'get_learning_timeline':
        trans = len(value.get('memory_transitions') or [])
        miles = len(value.get('coach_milestones') or [])
        return f'认知演变时间线：{trans} 条状态演进 · {miles} 条对话里程碑'
    if name == 'inspect_material_image':
        title = ' '.join(str(value.get('title') or '').split())[:110]
        return f'已读取原图《{title}》' if title else '已读取原图细节'
    if name == 'list_material_images':
        items = value.get('images') or value.get('results') or value.get('items') or []
        return f'找到 {len(items) if isinstance(items, list) else 0} 张资料图片'
    if name == 'remember':
        return f'记忆：{value.get("status", "待确认")} · {str(value.get("value", ""))[:110]}'
    if name == 'save_persona_quote':
        return f'角色语录：{value.get("status", "已处理")} · {str(value.get("content", ""))[:110]}'
    if name in ('get_distillation_policy', 'update_distillation_policy'):
        policy = value.get('policy') if isinstance(value.get('policy'), dict) else {}
        level = policy.get('detail_level', 'balanced')
        cap = policy.get('daily_decision_cap', 3)
        prefix = '已调整提炼策略' if name == 'update_distillation_policy' else '当前提炼策略'
        return f'{prefix}：详细度 {level}，每日需决策上限 {cap} 条'
    if name == 'fetch_url':
        extractor = str(value.get('extractor') or '').strip()
        detail = next((str(value[key]).strip() for key in ('title', 'url', 'content')
                       if value.get(key) and str(value[key]).strip()), '')
        detail = ' '.join(detail.split())[:180]
        tag = f'（{extractor}）' if extractor else ''
        return f'{label}{tag}：{detail if detail else "已返回结果"}'
    hits = value.get('results')
    if hits is None:
        hits = value.get('items')
    if hits is None:
        hits = value.get('associations')
    if isinstance(hits, list):
        parts = []
        for item in hits[:3]:
            if not isinstance(item, dict):
                continue
            identifier = f'#{item["id"]}' if item.get('id') is not None else ''
            detail = next((str(item[key]) for key in (
                'question', 'title', 'knowledge_point', 'name', 'excerpt',
                'snippet', 'content', 'value') if item.get(key)), '')
            detail = ' '.join(detail.split())[:55]
            if identifier or detail:
                parts.append(f'{identifier} {detail}'.strip())
        provider_tag = ''
        if name == 'web_search':
            providers = list(dict.fromkeys(
                str(h['source_provider']).strip()
                for h in hits
                if isinstance(h, dict) and h.get('source_provider') and str(h['source_provider']).strip()
            ))
            if providers:
                provider_tag = f'（{"/".join(providers[:2])}）'
        return f'{label} {len(hits)} 条{provider_tag}：' + ('；'.join(parts) if parts else '无可展示要点')
    if name == 'get_study_stats':
        return ('学习统计：' + '，'.join(f'{k}={v}' for k, v in value.items()
                                   if k in ('days', 'focus_minutes',
                                            'reviews_completed', 'quiz_accuracy')))[:260]
    detail = next((str(value[key]) for key in ('content', 'summary', 'title')
                   if value.get(key)), '')
    return f'{label}：{detail[:180] if detail else "已返回结果"}'


def _sources(value: Any) -> list[dict]:
    if not isinstance(value, dict):
        return []
    entries = value.get('results') or value.get('sources') or []
    if not isinstance(entries, list):
        return []
    return [dict(item) for item in entries[:10] if isinstance(item, dict)
            and (item.get('url') or item.get('id'))]


def _append_steer_message(history: list[dict], protocol: str, steers: list[str]) -> str:
    combined = '\n'.join(s.strip() for s in steers if s and s.strip())
    prompt = (
        '[用户实时插队纠偏] ' + combined +
        '\n请立即按用户这条最新纠偏要求调整接下来的推理与回答方向，承接前面已查到的有效信息，不要重复已经说过的内容。'
    )
    if protocol == MESSAGES:
        if history and history[-1].get('role') == 'user':
            last_content = history[-1].get('content')
            if isinstance(last_content, list):
                history[-1] = {**history[-1], 'content': [*last_content, {'type': 'text', 'text': prompt}]}
            else:
                history[-1] = {
                    **history[-1],
                    'content': [{'type': 'text', 'text': str(last_content)}, {'type': 'text', 'text': prompt}],
                }
        else:
            history.append({'role': 'user', 'content': [{'type': 'text', 'text': prompt}]})
    else:
        history.append({'role': 'user', 'content': prompt})
    return combined


async def run_turn(
    *,
    provider,
    messages: list[dict],
    system_prompt: str,
    user_id: int,
    execute: ToolExecutor,
    enabled_tools: dict[str, ToolSpec] | None = None,
    max_rounds: int = MAX_ROUNDS,
    tool_stage_seconds: float = TOOL_STAGE_SECONDS,
    heartbeat_interval: float = 15.0,
    stream_transport=None,
    records: list[dict] | None = None,
    on_tool_receipt: Callable[[dict], Awaitable[None]] | None = None,
    on_phase_change: Callable[[str], None] | None = None,
    drain_steers: Callable[[], list[str]] | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[str | dict]:
    """Emit text chunks + typed UI events; no tool directly writes user records.

    stream_transport is injectable for deterministic strict-server contract tests.
    """
    if user_id <= 0:
        raise ValueError('authenticated user required')
    codec = getattr(provider, 'codec', None)
    if codec is None or codec.protocol not in (MESSAGES, RESPONSES, CHAT_COMPLETIONS):
        raise ValueError('tool codec unavailable')
    profile = provider.model_profile
    max_rounds = min(MAX_ROUNDS, max(1, int(max_rounds)))
    tool_specs = dict(COACH_READ_TOOLS if enabled_tools is None else enabled_tools)
    history = _wire_messages(codec.protocol, messages, system_prompt)
    cache: dict[str, tuple[str, str, list[dict], list[dict]]] = {}
    inflight: dict[str, asyncio.Task] = {}
    owned_tasks: set[asyncio.Task] = set()
    failures: dict[str, int] = defaultdict(int)
    failed: set[str] = set()
    records = records if records is not None else []
    started = time.monotonic()
    stop_reason: str | None = None
    round_count = 0
    disabled_call_hits = 0
    consecutive_error_rounds = 0
    provider.last_response_truncated = False

    async def call_tool(call: dict, round_number: int, index: int, sem: asyncio.Semaphore) -> dict:
        nonlocal disabled_call_hits
        name, call_id = call['name'], call['id']
        spec = tool_specs.get(name)
        begin = time.monotonic()
        status = 'ok'
        attachments = []
        args = call.get('arguments')
        error_code = None
        try:
            if name in failed:
                disabled_call_hits += 1
                error_code = 'tool_disabled_after_repeated_errors'
                raise ValueError(error_code)
            if spec is None:
                error_code = 'unsupported_tool'
                raise ValueError(error_code)
            if call.get('arguments_parse_error'):
                error_code = 'arguments_parse_error'
                raise ValueError(error_code)
            validated = spec.validate(args, user_id=user_id)
            key = json.dumps([name, validated], ensure_ascii=False, sort_keys=True)
            read_only = spec.kind == 'read'
            if read_only and key in cache:
                content, digest, cached_sources, attachments = cache[key]
                status = 'cached'
                value = None
            else:
                remaining = tool_stage_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    raise asyncio.TimeoutError()
                if read_only and key in inflight:
                    value = await inflight[key]
                    status = 'cached'
                else:
                    async def bounded_read():
                        async with sem:
                            async def dispatch():
                                try:
                                    if spec.kind in {'write_draft', 'roadmap_draft'}:
                                        return await execute(name, validated, call_id=call_id)
                                    return await execute(name, validated)
                                finally:
                                    # Even a failed write may have committed a partial effect.
                                    if not read_only:
                                        cache.clear()
                            return await asyncio.wait_for(
                                dispatch(), timeout=min(remaining, spec.timeout_seconds))
                    task = asyncio.create_task(bounded_read())
                    owned_tasks.add(task)
                    if read_only:
                        inflight[key] = task
                    try:
                        value = await task
                    finally:
                        if read_only:
                            inflight.pop(key, None)
                if isinstance(value, dict) and '_vision_attachments' in value:
                    attachments = _vision_attachments(value['_vision_attachments'])
                    value = {k: v for k, v in value.items() if k != '_vision_attachments'}
                content = wrap_untrusted_context(
                    f'工具 {name} 的查询结果',
                    _truncate_result(value, min(spec.result_cap, 32000)),
                    source=f'coach_tool:{name}')
                digest = _digest_result(name, value)
                cached_sources = _sources(value)
                if read_only:
                    cache[key] = (content, digest, cached_sources, attachments)
            if status == 'ok':
                failures[name] = 0
        except Exception as exc:
            status = 'error'
            attachments = []
            value = None
            # Return a safe error class, never secrets or raw upstream exceptions.
            if error_code == 'tool_disabled_after_repeated_errors':
                message = f'工具 {name} 已因连续失败在本次对话中停用，请勿再次调用该工具；请直接基于已有信息回答，或改用其他可用工具。'
            elif error_code == 'unsupported_tool':
                message = f'工具 {name} 当前不可用，请勿继续调用。'
            elif error_code == 'arguments_parse_error':
                message = f'工具 {name} 的参数 JSON 不完整或格式无效，请重新输出合法的 JSON 对象并包含必填参数。'
            elif isinstance(exc, ValidationError):
                # Never include input values or arbitrary extra-field keys.
                fields = spec.arguments.model_fields if spec else {}
                summaries = []
                for error in exc.errors(include_url=False, include_context=False, include_input=False)[:4]:
                    field = next((part for part in error['loc'] if part in fields), 'arguments')
                    summaries.append(f"{field}: {error['type']}")
                message = f'参数校验失败（{"；".join(summaries)}），请按工具定义修正参数后重试'
            else:
                message = '工具执行失败，请换一种方式查询或直接基于已有信息回答。'
            if error_code == 'arguments_parse_error' or isinstance(exc, ValidationError):
                logger.warning('tool_argument_error tool=%s round=%d error_type=%s',
                               name if spec else 'unsupported_tool', round_number,
                               error_code or 'ValidationError')
            content = json.dumps({'error': error_code or type(exc).__name__, 'message': message},
                                 ensure_ascii=False)
            failures[name] += 1
            if failures[name] >= 3:
                failed.add(name)
        record = {'call_id': call_id, 'round': round_number, 'call_index': index,
                  'tool_name': name, 'args': args if isinstance(args, dict) else {},
                  'status': status, 'result_text': content[:32000],
                  'result_digest': digest if status != 'error' else f'{name}: 查询失败',
                  'sources': cached_sources if status != 'error' else [], 'duration_ms': int((time.monotonic() - begin) * 1000)}
        draft = value if spec and spec.kind == 'write_draft' and isinstance(value, dict) else None
        memory_event = value if spec and spec.kind == 'memory_direct' and isinstance(value, dict) else None
        if draft and draft.get('id'):
            record['draft_id'] = draft['id']
        return {'id': call_id, 'name': name, 'content': content, 'record': record,
                'vision_attachments': attachments,
                'draft': draft if status == 'ok' else None,
                'memory_event': memory_event if status == 'ok' else None}

    while True:
        round_count += 1
        if on_phase_change is not None:
            on_phase_change('tool_loop')
        time_limit = time.monotonic() - started >= tool_stage_seconds
        exhausted = round_count > max_rounds
        if (time_limit or exhausted) and not stop_reason:
            stop_reason = 'time_budget' if time_limit else 'max_rounds'
        available = {name: spec for name, spec in tool_specs.items() if name not in failed}
        # Keep historic tool declarations on Anthropic to allow valid replay even
        # after the current step is forced to tool_choice:none.
        declarations = [coach_tool_schema(spec, codec.protocol) for spec in
                        (tool_specs.values() if codec.protocol == MESSAGES else available.values())]
        prompt = system_prompt
        # S7: a single prompt may grow across 30 tool rounds. Shorten older
        # tool results first while preserving EVERY ID/reasoning block; only
        # later summarize plain old text with the model. No silent truncation.
        declarations_tokens = _tool_tokens(declarations)
        budget = compute_budget(profile, tool_tokens=declarations_tokens)
        input_size = _estimate(history, prompt) + declarations_tokens
        if input_size >= budget.compress_at:
            for preserve in (2, 0):
                shortened, count = compact_old_tool_results(
                    history, codec.protocol, keep_latest=preserve)
                if count:
                    history = shortened
                    yield {'type': 'context_compacted',
                           'phase': 'tool_results' if preserve else 'tool_results_all',
                           'summarized_messages': count}
                input_size = _estimate(history, prompt) + declarations_tokens
                if input_size < budget.compress_at:
                    break
            if input_size >= budget.compress_at:
                summarized, count = await compact_plain_history_with_ai(
                    provider, history, codec.protocol)
                if count:
                    history = summarized
                    yield {'type': 'context_compacted', 'phase': 'conversation',
                           'summarized_messages': count}
            input_size = _estimate(history, prompt) + declarations_tokens
            if input_size >= budget.compress_at:
                stop_reason = 'context_full'
        choice = 'none' if stop_reason or not available else 'auto'
        if stop_reason:
            yield {'type': 'loop_stopped', 'reason': stop_reason, 'rounds': round_count - 1}
            prompt += ('\n部分工具连续失败已停用，请直接基于已获取的资料与上下文给出清晰回答，并说明哪些部分未能读取。'
                       if stop_reason == 'tool_failure_loop'
                       else '\n查询已达上限，请基于已有结果回答，并说明还缺什么。')
        # If even a no-tool final answer cannot safely fit, surface a precise
        # recoverable error rather than sending an invalid oversized request.
        minimum_prompt = _estimate(history, prompt)
        if (minimum_prompt + _tool_tokens(declarations)
                >= budget.effective_context - budget.safety_margin - 32):
            yield ('这次查到的内容太多，放不下了。原始结果已保存，可以把问题拆小一点再问。')
            break
        if codec.protocol != MESSAGES:
            if history and history[0].get('role') in ('system', 'developer'):
                history[0] = {**history[0], 'content': prompt}
        kwargs = dict(model=provider.model, messages=history, tools=declarations,
                      profile=profile, tool_choice=choice,
                      input_tokens=_estimate(history, prompt),
                      tool_tokens=_tool_tokens(declarations), temperature=0.7,
                      base_url=getattr(provider, 'base_url', '') or '')
        if reasoning_effort is not None:
            kwargs['reasoning_effort'] = reasoning_effort
        if codec.protocol == MESSAGES:
            kwargs['system_prompt'] = prompt
        body = codec.build_request(**kwargs)
        text_parts: list[str] = []
        calls: list[dict] = []
        opaque: list[dict] = []
        round_text_chars = 0
        retry_used = False
        round_truncated = False
        while True:
            emitted = False
            transport = (stream_transport(provider, codec, body) if stream_transport
                         else provider_events(provider, codec, body))
            try:
                async for event in transport:
                    # Never repeat an attempted stream after receiving *any*
                    # event (even signed thinking or usage, not just visible text).
                    emitted = True
                    if event.type == 'TextDelta':
                        piece = event.data.get('text', '')
                        if piece:
                            text_parts.append(piece)
                            round_text_chars += len(piece.strip())
                            if round_text_chars >= 12 and not calls and on_phase_change is not None:
                                on_phase_change('streaming_text')
                            yield piece
                    elif event.type == 'ToolCallDone':
                        data = event.data
                        if data.get('id') and data.get('name'):
                            calls.append({'id': str(data['id']), 'name': str(data['name']),
                                          'arguments': data.get('arguments') or {},
                                          'arguments_parse_error': data.get('arguments_parse_error', False)})
                            if on_phase_change is not None:
                                on_phase_change('tool_loop')
                    elif event.type == 'ThinkingDelta':
                        piece = event.data.get('text', '')
                        if piece:
                            yield {'type': 'thinking_delta', 'text': piece}
                    elif event.type == 'Opaque':
                        opaque.append(event.data)
                        thinking_piece = _extract_opaque_thinking(event.data)
                        if thinking_piece:
                            yield {'type': 'thinking_delta', 'text': thinking_piece}
                    elif event.type == 'Stop':
                        if event.data.get('reason') in {'length', 'max_tokens', 'max_output_tokens'}:
                            round_truncated = True
                            provider.last_response_truncated = True
                    elif event.type == 'Usage':
                        usage = event.data
                        if hasattr(provider, 'record_last_usage'):
                            provider.record_last_usage(input_tokens=usage.get('input_tokens'),
                                                       output_tokens=usage.get('output_tokens'))
                break
            except Exception as exc:
                if emitted or retry_used:
                    raise
                # At most one pre-output retry for parameter errors OR unsupported
                # tools. Model-side errors in tools never perform domain writes.
                from app.ai.model_capability_store import classify_capability_error
                from app.ai.request_params import _learn_and_adjust
                from app.ai.tool_compat import (
                    is_tool_unsupported_error, remember_tool_unsupported)
                base_url = getattr(provider, 'base_url', '') or ''
                if round_count == 1 and declarations and is_tool_unsupported_error(exc):
                    remember_tool_unsupported(codec.protocol, base_url, provider.model)
                    observer = getattr(provider, '_on_tool_unsupported', None)
                    if observer is not None:
                        await observer()
                    # Recover useful facts even when this relay cannot accept
                    # function-call schemas. The normal chat handler has an
                    # initial context bundle; augment it with at most two
                    # owner-scoped read-only queries chosen from the question.
                    raw_question = next((
                        m.get('content', '') for m in reversed(messages)
                        if m.get('role') == 'user' and isinstance(m.get('content'), str)
                    ), '')
                    lookup_order = (
                        ['search_wrong_questions', 'search_notes'] if any(
                            key in raw_question for key in ('错题', '做错', '错的'))
                        else ['search_notes', 'search_materials'] if '笔记' in raw_question
                        else ['search_memories', 'search_notes'] if '记忆' in raw_question
                        else ['search_materials', 'search_notes']
                    )
                    extra = []
                    for read_name in lookup_order:
                        if read_name not in COACH_READ_TOOLS:
                            continue
                        try:
                            argument = COACH_READ_TOOLS[read_name].validate(
                                {'query': raw_question[:1500], 'limit': 3}, user_id=user_id)
                            found = await asyncio.wait_for(
                                execute(read_name, argument), timeout=10)
                            extra.append(_truncate_result(found, 1800))
                        except Exception:
                            continue
                    if extra:
                        prompt += '\n' + wrap_untrusted_context(
                            '该模型不支持工具时的预检索结果', '\n'.join(extra),
                            source='coach_tool_fallback')
                        if codec.protocol == MESSAGES:
                            kwargs['system_prompt'] = prompt
                        elif history and history[0].get('role') in ('system', 'developer'):
                            history[0] = {**history[0], 'content': prompt}
                            kwargs['messages'] = history
                        kwargs['input_tokens'] = _estimate(history, prompt)
                    declarations = []
                    tool_specs = {}
                    stop_reason = 'tools_unsupported'
                    kwargs['tools'] = []
                    kwargs['tool_tokens'] = 0
                    kwargs['tool_choice'] = 'none'
                    body = codec.build_request(**kwargs)
                    yield {'type': 'tool_fallback_notice',
                           'message': '该模型不支持工具调用，已改为普通对话与预检索。'}
                    retry_used = True
                    continue
                observer = getattr(provider, 'observe_request_error', None)
                if observer is not None:
                    await observer(exc, body)
                learned = classify_capability_error(exc)
                if learned.get('context_window'):
                    old_window = profile.model_window or profile.context_window
                    if learned['context_window'] < old_window:
                        profile = replace(profile, model_window=learned['context_window'])
                        provider.model_profile = profile
                        # Never drop conversation evidence blindly; reserve a
                        # fresh bounded response only when the prompt still fits.
                        limit = compute_budget(profile, input_tokens=kwargs['input_tokens'],
                                               tool_tokens=kwargs['tool_tokens'])
                        if limit.output_limit > 0:
                            kwargs['profile'] = profile
                            body = codec.build_request(**kwargs)
                            retry_used = True
                            continue
                corrected = _learn_and_adjust(exc, codec.protocol, provider.model,
                                              base_url, body)
                if corrected is None:
                    raise
                if learned.get('max_output'):
                    profile = replace(profile, model_output=learned['max_output'])
                    provider.model_profile = profile
                body = corrected
                retry_used = True
            finally:
                await close_stream(transport)
        if round_truncated:
            # A truncated tool batch is not safe to execute, even if some
            # argument objects happened to finish before the token limit.
            yield {'type': 'loop_stopped', 'reason': 'response_truncated', 'rounds': round_count}
            break
        if stop_reason:
            break
        if not calls:
            pending_steers = drain_steers() if drain_steers is not None else []
            if pending_steers:
                if text_parts or opaque:
                    history.extend(codec.replay_assistant(
                        _assistant_turn(codec.protocol, provider.model, ''.join(text_parts), [], opaque),
                        model=provider.model))
                combined_steer = _append_steer_message(history, codec.protocol, pending_steers)
                steer_record = {
                    'call_id': f'steer-{round_count}',
                    'round': round_count,
                    'call_index': 0,
                    'tool_name': 'user_steer',
                    'args': {},
                    'status': 'ok',
                    'result_text': combined_steer[:2000],
                    'result_digest': f'实时插队纠偏：{combined_steer[:200]}',
                    'sources': [],
                    'duration_ms': 0,
                }
                if on_tool_receipt is not None:
                    await on_tool_receipt(steer_record)
                records.append(steer_record)
                yield {'type': 'steer_applied', 'message': combined_steer[:400], 'round': round_count}
                if text_parts:
                    yield '\n\n'
                continue
            break
        if on_phase_change is not None:
            on_phase_change('tool_loop')
        history.extend(codec.replay_assistant(
            _assistant_turn(codec.protocol, provider.model, ''.join(text_parts), calls, opaque),
            model=provider.model))
        sem = asyncio.Semaphore(MAX_CONCURRENT_TOOLS)
        for call in calls:
            call_args = call.get('arguments') if isinstance(call.get('arguments'), dict) else {}
            yield {'type': 'tool_call_started', 'call_id': call['id'], 'tool': call['name'],
                   'label': tool_specs.get(call['name'], ToolSpec(
                       call['name'], '', COACH_READ_TOOLS['web_search'].arguments)).label or call['name'],
                   'preview': str(call_args.get('query') or call_args.get('url')
                                  or call_args.get('asset_path') or call_args.get('material_id') or '')[:160],
                   'round': round_count}
        # Read-only tools can execute concurrently but use separate DB sessions
        # in the caller-supplied executor, never share an AsyncSession.
        async def execute_batch():
            if any(spec is not None and (not spec.parallel_safe or spec.kind != 'read')
                   for spec in (tool_specs.get(call['name']) for call in calls)):
                return [await call_tool(call, round_count, idx, sem)
                        for idx, call in enumerate(calls)]
            tasks = [asyncio.create_task(call_tool(call, round_count, idx, sem))
                     for idx, call in enumerate(calls)]
            owned_tasks.update(tasks)
            return await asyncio.gather(*tasks)

        batch = asyncio.create_task(execute_batch())
        try:
            while not batch.done():
                try:
                    await asyncio.wait_for(asyncio.shield(batch), timeout=max(0.01, heartbeat_interval))
                except asyncio.TimeoutError:
                    yield {'type': 'heartbeat'}
            responses = batch.result()
        finally:
            # Join the batch AND deduplicated reads even if gather failed early
            # or the consumer closed the generator while it yielded a heartbeat.
            await cancel_and_drain([batch])
            await cancel_and_drain(owned_tasks)
            owned_tasks.clear()
            inflight.clear()
        if all(response['record']['status'] == 'error' for response in responses):
            consecutive_error_rounds += 1
        else:
            consecutive_error_rounds = 0
        if disabled_call_hits >= 2 or consecutive_error_rounds >= 4:
            stop_reason = 'tool_failure_loop'
        for response in responses:
            record = response.pop('record')
            draft = response.pop('draft', None)
            memory_event = response.pop('memory_event', None)
            # The receipt is durable BEFORE any success event reaches the
            # browser or a subsequent model round starts. Process crashes can
            # resume using completed receipts without rerunning writes.
            if on_tool_receipt is not None:
                await on_tool_receipt(record)
            records.append(record)
            yield {'type': 'tool_call_finished',
                   'call_id': record['call_id'], 'tool': record['tool_name'],
                   'status': record['status'], 'summary': record['result_digest'],
                   'sources': record['sources'], 'duration_ms': record['duration_ms']}
            if draft and draft.get('id'):
                yield {'type': 'draft_created', 'draft': draft}
            if memory_event and memory_event.get('status') in ('auto_remembered', 'needs_confirmation'):
                yield {'type': 'memory_created', 'memory': memory_event}
        history.extend(codec.tool_results(responses))
        if images_enabled(profile):
            _append_tool_vision(history, codec.protocol, responses)
        pending_steers = drain_steers() if drain_steers is not None else []
        if pending_steers:
            combined_steer = _append_steer_message(history, codec.protocol, pending_steers)
            steer_record = {
                'call_id': f'steer-{round_count}',
                'round': round_count,
                'call_index': len(responses),
                'tool_name': 'user_steer',
                'args': {},
                'status': 'ok',
                'result_text': combined_steer[:2000],
                'result_digest': f'实时插队纠偏：{combined_steer[:200]}',
                'sources': [],
                'duration_ms': 0,
            }
            if on_tool_receipt is not None:
                await on_tool_receipt(steer_record)
            records.append(steer_record)
            yield {'type': 'steer_applied', 'message': combined_steer[:400], 'round': round_count}
