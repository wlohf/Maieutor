"""S7: context-preserving tool compression, SSE heartbeat and idle digest scope."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.turn_runtime import compact_old_tool_results, run_turn
from app.ai.codecs import ChatCompletionsCodec
from app.ai.codecs.base import NormalizedEvent
from app.ai.model_profile import resolve_profile
from app.database import Base
from app.models.chat import ChatConversation, ChatMessage
from app.models.user import User
from app.services.tool_registry import COACH_READ_TOOLS
from app.services.coach_idle_digest_worker import idle_digest_candidates


def _long():
    return '旧工具结果-推导细节' * 100


@pytest.mark.parametrize('protocol, history, extract', [
    ('chat_completions', [
        {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'a', 'type': 'function', 'function': {'name': 'search_notes','arguments':'{}'}}]},
        {'role': 'tool', 'tool_call_id': 'a', 'content': _long()},
        {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'b', 'type': 'function', 'function': {'name': 'search_notes','arguments':'{}'}}]},
        {'role': 'tool', 'tool_call_id': 'b', 'content': _long()},
    ], 'tool_call_id'),
    ('responses', [
        {'type': 'reasoning', 'encrypted_content': 'opaque-reasoning'},
        {'type': 'function_call', 'call_id': 'a', 'name': 'search_notes', 'arguments': '{}'},
        {'type': 'function_call_output', 'call_id': 'a', 'output': _long()},
        {'type': 'function_call', 'call_id': 'b', 'name': 'search_notes', 'arguments': '{}'},
        {'type': 'function_call_output', 'call_id': 'b', 'output': _long()},
    ], 'call_id'),
    ('messages', [
        {'role': 'assistant', 'content': [
            {'type': 'thinking', 'thinking': 'private reasoning', 'signature': 'signature-1'},
            {'type': 'tool_use', 'id': 'a', 'name': 'search_notes', 'input': {}}]},
        {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'a', 'content': _long()}]},
        {'role': 'assistant', 'content': [
            {'type': 'tool_use', 'id': 'b', 'name': 'search_notes', 'input': {}}]},
        {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'b', 'content': _long()}]},
    ], 'tool_use_id'),
])
def test_wire_tool_result_compaction_keeps_opaque_and_ids(protocol, history, extract):
    import copy
    original = copy.deepcopy(history)
    compacted, count = compact_old_tool_results(history, protocol, keep_latest=1)
    assert count == 1
    assert original == history  # never mutate caller-owned wire state
    raw = str(compacted)
    assert 'signature-1' in raw if protocol == 'messages' else True
    if protocol == 'responses':
        assert {'type': 'reasoning', 'encrypted_content': 'opaque-reasoning'} in compacted
        assert compacted[2]['call_id'] == 'a' and compacted[4]['call_id'] == 'b'
        assert len(compacted[2]['output']) < len(original[2]['output'])
        assert compacted[4]['output'] == original[4]['output']
    elif protocol == 'messages':
        assert compacted[0] == original[0] and compacted[2] == original[2]
        assert compacted[1]['content'][0]['tool_use_id'] == 'a'
        assert compacted[3]['content'][0]['tool_use_id'] == 'b'
        assert compacted[3] == original[3]
        assert len(compacted[1]['content'][0]['content']) < len(original[1]['content'][0]['content'])
    else:
        assert compacted[0] == original[0] and compacted[2] == original[2]
        assert compacted[1]['tool_call_id'] == 'a' and compacted[3]['tool_call_id'] == 'b'
        assert compacted[3] == original[3]


@pytest.mark.asyncio
async def test_tool_phase_heartbeat_visible_without_duplicate_execution():
    codec = ChatCompletionsCodec()
    provider = SimpleNamespace(codec=codec, model='mock-model',
                               model_profile=resolve_profile('', 'mock-model'))
    count = 0
    rounds = 0

    async def transport(prov, c, body):
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            yield NormalizedEvent('ToolCallDone', {
                'id': 'a', 'name': 'search_notes', 'arguments': {'query': '定义'}})
        else:
            yield NormalizedEvent('TextDelta', {'text': '回答'})

    async def execute(name, args):
        nonlocal count
        count += 1
        await asyncio.sleep(0.055)
        return {'results': [{'id': 1, 'title': '定义'}]}

    events = [e async for e in run_turn(
        provider=provider, messages=[{'role':'user', 'content':'查定义'}],
        user_id=7, system_prompt='系统', execute=execute,
        enabled_tools={'search_notes': COACH_READ_TOOLS['search_notes']},
        stream_transport=transport, heartbeat_interval=.01)]
    assert count == 1
    assert len([e for e in events if isinstance(e, dict) and e.get('type') == 'heartbeat']) >= 1
    assert any(e == '回答' for e in events)


@pytest.mark.asyncio
async def test_idle_digest_only_targets_completed_idle_conversations(tmp_path):
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path/'idle.db'))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.utcnow()
    async with factory() as db:
        from app.models.ai_settings import AIProviderSetting
        from app.utils.secret_crypto import encrypt_secret

        owner = User(username='s7-user', email='s7-user@test.local', hashed_password='x')
        db.add(owner)
        await db.flush()
        db.add(AIProviderSetting(
            user_id=owner.id, provider_name='openai', display_name='OpenAI',
            api_protocol='chat_completions', api_key=encrypt_secret('sk-s7-test'),
            credential_source='user', base_url='https://api.openai.com/v1',
            model='gpt-4o', enabled=True, is_active=True,
        ))
        idle = ChatConversation(user_id=owner.id, title='旧的学习')
        active = ChatConversation(user_id=owner.id, title='还在生成')
        recent = ChatConversation(user_id=owner.id, title='刚聊完')
        db.add_all([idle, active, recent])
        await db.flush()
        idle.updated_at = now - timedelta(minutes=31)
        active.updated_at = now - timedelta(minutes=32)
        recent.updated_at = now - timedelta(minutes=15)
        db.add_all([
            ChatMessage(conversation_id=idle.id, role='user', content='问', status='completed'),
            ChatMessage(conversation_id=idle.id, role='assistant', content='答', status='completed'),
            ChatMessage(conversation_id=active.id, role='user', content='问', status='completed'),
            ChatMessage(conversation_id=active.id, role='assistant', content='', status='streaming'),
            ChatMessage(conversation_id=recent.id, role='user', content='问', status='completed'),
        ])
        await db.flush()
        result = await idle_digest_candidates(db, now=now)
        assert result == [(idle.id, owner.id)]
    await engine.dispose()


@pytest.mark.asyncio
async def test_coach_settings_persist_per_user_with_strict_round_bounds(tmp_path):
    from app.routers.conversations import (
        CoachConversationPrivacy, CoachConversationPrivacyUpdate,
        get_coach_conversation_privacy, update_coach_conversation_privacy,
    )
    from pydantic import ValidationError
    from app.models.coach import CoachPreference
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path/'settings.db'))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        user1 = User(username='s7-pref-a', email='s7-pref-a@test.local', hashed_password='x')
        user2 = User(username='s7-pref-b', email='s7-pref-b@test.local', hashed_password='x')
        db.add_all([user1, user2]); await db.flush()
        id1, id2 = user1.id, user2.id
        await db.commit()
    async with factory() as db:
        default = await get_coach_conversation_privacy(db=db, current_user=SimpleNamespace(id=id1))
        assert default == {'cross_conversation_enabled': True, 'max_tool_rounds': 30}
        saved = await update_coach_conversation_privacy(
            body=CoachConversationPrivacy(cross_conversation_enabled=False,
                                          max_tool_rounds=12),
            db=db, current_user=SimpleNamespace(id=id1))
        assert saved['max_tool_rounds'] == 12
        await db.commit()
    async with factory() as db:
        one = await get_coach_conversation_privacy(db=db, current_user=SimpleNamespace(id=id1))
        two = await get_coach_conversation_privacy(db=db, current_user=SimpleNamespace(id=id2))
        assert one == {'cross_conversation_enabled': False, 'max_tool_rounds': 12}
        assert two == {'cross_conversation_enabled': True, 'max_tool_rounds': 30}
        assert (await db.get(CoachPreference, id1)).max_tool_rounds == 12
        # Older clients may only send the privacy switch, without round count.
        legacy = await update_coach_conversation_privacy(
            body=CoachConversationPrivacyUpdate(cross_conversation_enabled=True),
            db=db, current_user=SimpleNamespace(id=id1))
        assert legacy['cross_conversation_enabled'] is True
        assert legacy['max_tool_rounds'] == 12
        with pytest.raises(ValidationError):
            CoachConversationPrivacy(cross_conversation_enabled=True, max_tool_rounds=31)
        with pytest.raises(ValidationError):
            CoachConversationPrivacy(cross_conversation_enabled=True, max_tool_rounds=0)
    await engine.dispose()


def test_idle_worker_disabled_in_sqlite_runtime(monkeypatch):
    import app.main as entry
    monkeypatch.setattr(entry.settings, 'COACH_IDLE_DIGEST_ENABLED', True)
    monkeypatch.setattr(entry, '_is_sqlite', lambda: True)
    assert not entry._coach_idle_digest_worker_allowed()
    monkeypatch.setattr(entry, '_is_sqlite', lambda: False)
    assert entry._coach_idle_digest_worker_allowed()
    monkeypatch.setattr(entry.settings, 'COACH_IDLE_DIGEST_ENABLED', False)
    assert not entry._coach_idle_digest_worker_allowed()
