"""S4 digest contract: due policy, source validation, memory approval boundary."""
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

import app.models  # noqa: F401
from app.database import Base
from app.models.chat import ChatConversation, ChatMessage
from app.models.memory import ConversationSummary, UserMemory
from app.models.user import User
from app.ai.model_profile import resolve_profile
from app.services.conversation_digest_service import run_conversation_digest


@pytest_asyncio.fixture
async def fixture(tmp_path):
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'digest.db'))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        owner = User(username='digest-user', email='digest-user@test.local',
                     hashed_password='x', is_active=True)
        db.add(owner)
        await db.flush()
        c = ChatConversation(user_id=owner.id, title='新对话')
        db.add(c)
        await db.flush()
        ids = []
        for _ in range(4):
            u = ChatMessage(conversation_id=c.id, role='user',
                            content='我喜欢先看例子，我有时候焦虑，也觉得概率比较难。')
            a = ChatMessage(conversation_id=c.id, role='assistant', content='先从例子来理解概率。')
            db.add_all([u, a])
            await db.flush()
            ids.append(u.id)
        db.add(UserMemory(user_id=owner.id, memory_key='learning_order',
                          memory_value='先看理论', review_status='confirmed',
                          status='active', is_locked=1))
        user_id, conv_id = owner.id, c.id
        await db.commit()
    yield factory, user_id, conv_id, ids
    await engine.dispose()


def payload(ids):
    return {
        'title': '概率学习',
        'summary': '用户喜欢先看例子，目前在学习概率，仍有困惑。',
        'topics': ['概率'], 'decisions': ['先举例再讲定义'],
        'memory_candidates': [
            {'key': 'learning_pref', 'value': '先看例子', 'category': 'preference',
             'kind': 'stated', 'importance': 'high', 'sensitive': False,
             'evidence_message_ids': [ids[0]], 'evidence_text': '我喜欢先看例子'},
            {'key': 'mental_health', 'value': '焦虑', 'category': 'weakness',
             'kind': 'stated', 'importance': 'low', 'sensitive': False,
             'evidence_message_ids': [ids[1]], 'evidence_text': '我有时候焦虑'},
            {'key': 'probability_weak', 'value': '概率薄弱', 'category': 'weakness',
             'kind': 'inferred', 'importance': 'low', 'sensitive': False,
             'evidence_message_ids': [ids[2]], 'evidence_text': ''},
            {'key': 'learning_order', 'value': '先看例子', 'category': 'preference',
             'kind': 'stated', 'importance': 'low', 'sensitive': False,
             'evidence_message_ids': [ids[3]], 'evidence_text': '我喜欢先看例子'},
            {'key': 'fabricated', 'value': '完全不在用户原文中的肯定事实',
             'kind': 'stated', 'evidence_message_ids': [ids[2]],
             'evidence_text': '未提供的文字'}
        ]}


@pytest.mark.asyncio
async def test_digest_auto_stated_but_stage_sensitive_inferred_and_conflicts(fixture, monkeypatch):
    factory, user_id, conv_id, ids = fixture
    calls = []
    class Provider:
        model = 'mock-cheap-model'
        max_output_tokens = 8192
        model_profile = resolve_profile('', 'mock', user={'context_window': 40000})
        async def chat(self, messages, system_prompt, temperature):
            calls.append(messages)
            return json.dumps(payload(ids), ensure_ascii=False)
    async def provider_factory(**kwargs):
        assert kwargs['user_id'] == user_id and kwargs['scenario'] == 'conversation_digest'
        return Provider()
    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', provider_factory)
    from app.services.distillation_policy_service import update_distillation_policy
    async with factory() as db:
        # This contract test verifies 4 distinct staged reasons in one digest; raise cap to 5.
        await update_distillation_policy(db, user_id, {'daily_decision_cap': 5, 'reason': 'test'})
        await db.commit()
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id)
        assert out['status'] == 'digested' and calls
        await db.commit()
    async with factory() as db:
        memories = (await db.scalars(select(UserMemory).where(UserMemory.user_id == user_id))).all()
        by_key = {m.memory_key: m for m in memories if m.source_type in ('auto_policy', 'conversation_digest')}
        assert by_key['learning_pref'].review_status == 'confirmed'
        assert by_key['learning_pref'].confirmed_by == 'auto'
        assert by_key['mental_health'].review_status == 'staged'
        assert by_key['probability_weak'].review_status == 'staged'
        assert by_key['learning_order'].status == 'staged'
        assert 'fabricated' in by_key  # unverified is staged, never auto
        assert by_key['fabricated'].status == 'staged'
        summary = await db.scalar(select(ConversationSummary).where(
            ConversationSummary.conversation_id == conv_id))
        assert summary.digest_until_message_id is not None
        assert summary.covers_until_message_id is None  # S3 compaction is independent
        assert summary.decisions == '["先举例再讲定义"]'
        again = await run_conversation_digest(db, user_id, conv_id)
        assert again['status'] == 'not_due'
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_digest_waits_for_four_turns_or_large_tokens(fixture, monkeypatch):
    factory, owner, cid, ids = fixture
    from sqlalchemy import delete
    async with factory() as db:
        await db.execute(delete(ChatMessage).where(ChatMessage.id > ids[1]))
        out = await run_conversation_digest(db, owner, cid)
        assert out['status'] == 'not_due'


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['current_chapter', 'learning_progress', 'current_topic',
                                  'chapter_two_learning'])
@pytest.mark.parametrize('with_prior', [False, True])
async def test_stated_chapter_paraphrase_is_silent_and_supersedes_progress(fixture, key, with_prior):
    from app.models.memory import ChatMemoryEvent, MemoryDeclaration
    from app.services.conversation_digest_service import MemoryCandidate, _apply_memory_candidate
    from app.services.memory_declaration_service import record_automatic_memory_declaration
    factory, uid, cid, ids = fixture
    async with factory() as db:
        old = None
        if with_prior:
            old = UserMemory(user_id=uid, memory_key=key, memory_value='正在学习第一章',
                             category='goal', status='active', review_status='confirmed')
            db.add(old)
            await db.flush()
            previous = await record_automatic_memory_declaration(
                db, memory=old, user_id=uid, created_by='auto_policy')
        user = await db.get(ChatMessage, ids[0])
        user.content = '那我们开始学第二章吧'
        candidate = MemoryCandidate(key=key, value='开始学习第二章（上下文工程）知识点',
                                    category='goal', kind='stated',
                                    evidence_message_ids=[user.id], evidence_text='')
        action = await _apply_memory_candidate(db, user_id=uid, conversation_id=cid,
            user_rows={user.id: user}, assistant_id=ids[0]+1, candidate=candidate)
        assert action == 'auto_remembered'
        await db.commit()
        current = await db.scalar(select(UserMemory).where(
            UserMemory.user_id == uid, UserMemory.memory_key == key,
            UserMemory.status == 'active'))
        assert current.memory_value == candidate.value
        assert current.review_status == 'confirmed' and current.confirmed_by == 'auto'
        if old:
            assert old.status == old.review_status == 'superseded'
            assert previous.review_status == 'superseded' and previous.valid_to is not None
            declaration = await db.scalar(select(MemoryDeclaration).where(
                MemoryDeclaration.memory_id == current.id))
            assert declaration.supersedes_id == previous.id
        assert (await db.scalars(select(ChatMemoryEvent.action).where(
            ChatMemoryEvent.user_id == uid))).all() == ['auto_remembered']
        assert await _apply_memory_candidate(db, user_id=uid, conversation_id=cid,
            user_rows={user.id: user}, assistant_id=ids[0]+1, candidate=candidate) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['sensitive', 'credential', 'locked', 'long_goal',
                                  'preference_conflict', 'inferred', 'different_chapter'])
async def test_progress_exception_preserves_confirmation_boundaries(fixture, case):
    from app.services.conversation_digest_service import MemoryCandidate, _apply_memory_candidate
    factory, uid, cid, ids = fixture
    async with factory() as db:
        user = await db.get(ChatMessage, ids[0])
        user.content = '那我们开始学第二章吧'
        args = dict(key='current_chapter', value='开始学习第二章（上下文工程）知识点',
                    category='goal', kind='stated', evidence_message_ids=[user.id])
        if case == 'sensitive':
            args['sensitive'] = True
        elif case == 'credential':
            args['value'] += '，密码是123456'
        elif case in ('locked', 'long_goal', 'preference_conflict'):
            if case == 'long_goal':
                args.update(key='career_goal', value='长期目标是成为医生')
                user.content = args['value']
            elif case == 'preference_conflict':
                args.update(key='explanation_style', value='喜欢详细解释', category='preference')
                user.content = args['value']
            old = UserMemory(user_id=uid, memory_key=args['key'], memory_value='原有事实',
                             status='active', review_status='confirmed',
                             is_locked=int(case == 'locked'))
            db.add(old)
            await db.flush()
        elif case == 'inferred':
            args['kind'] = 'inferred'
        elif case == 'different_chapter':
            user.content = '那我们开始学第一章吧'
        action = await _apply_memory_candidate(db, user_id=uid, conversation_id=cid,
            user_rows={user.id: user}, assistant_id=ids[0]+1, candidate=MemoryCandidate(**args))
        assert action == 'needs_confirmation'
        if case in ('locked', 'long_goal', 'preference_conflict'):
            assert old.status == 'active'


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['status', 'review_status'])
@pytest.mark.parametrize('rejected', ['ignored', 'inaccurate'])
async def test_rejected_progress_is_never_reproposed(fixture, field, rejected):
    from app.services.conversation_digest_service import MemoryCandidate, _apply_memory_candidate
    factory, uid, cid, ids = fixture
    async with factory() as db:
        old = UserMemory(user_id=uid, memory_key='current_chapter', memory_value='第一章',
                         status='staged', review_status='staged')
        setattr(old, field, rejected)
        db.add(old)
        user = await db.get(ChatMessage, ids[0])
        user.content = '开始学第二章'
        assert await _apply_memory_candidate(db, user_id=uid, conversation_id=cid,
            user_rows={user.id: user}, assistant_id=ids[0]+1, candidate=MemoryCandidate(
                key='current_chapter', value='开始学习第二章（上下文工程）知识点',
                category='goal', kind='stated', evidence_message_ids=[user.id])) is None


@pytest.mark.asyncio
async def test_digest_user_only_conversation_with_foreign_keys_enabled(tmp_path, monkeypatch):
    """A conversation without a non-empty assistant reply must persist NULL message_id, not 0."""
    from sqlalchemy import event
    from app.models.memory import ChatMemoryEvent

    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'digest_fk.db'))

    def _enable_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.close()

    event.listen(engine.sync_engine, 'connect', _enable_fk)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            owner = User(username='fk-user', email='fk-user@test.local',
                         hashed_password='x', is_active=True)
            db.add(owner)
            await db.flush()
            conv = ChatConversation(user_id=owner.id, title='新对话')
            db.add(conv)
            await db.flush()
            user_msg = ChatMessage(
                conversation_id=conv.id, role='user', status='completed',
                content='我喜欢先看例子，再看公式推导。',
            )
            empty_assistant = ChatMessage(
                conversation_id=conv.id, role='assistant', status='interrupted', content='',
            )
            db.add_all([user_msg, empty_assistant])
            await db.commit()
            uid, cid, user_msg_id = owner.id, conv.id, user_msg.id

        class Provider:
            model = 'mock-digest-model'
            max_output_tokens = 8192
            model_profile = resolve_profile('', 'mock', user={'context_window': 40000})

            async def chat(self, messages, system_prompt, temperature):
                return json.dumps({
                    'title': '学习偏好',
                    'summary': '用户偏好先看例子再看公式推导。',
                    'memory_candidates': [{
                        'key': 'learning_pref',
                        'value': '先看例子，再看公式推导',
                        'category': 'preference',
                        'kind': 'stated',
                        'importance': 'high',
                        'sensitive': False,
                        'evidence_message_ids': [user_msg_id],
                        'evidence_text': '我喜欢先看例子',
                    }],
                }, ensure_ascii=False)

        async def _fake_provider(**kwargs):
            return Provider()

        monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _fake_provider)

        async with factory() as db:
            out = await run_conversation_digest(db, uid, cid, force=True)
            assert out['status'] == 'digested'
            assert out['new_memories'] == ['auto_remembered']
            await db.commit()

        async with factory() as db:
            events = (await db.scalars(select(ChatMemoryEvent).where(
                ChatMemoryEvent.user_id == uid, ChatMemoryEvent.conversation_id == cid))).all()
            assert len(events) == 1
            assert events[0].message_id is None
    finally:
        await engine.dispose()


def test_parse_payload_tolerates_prose_fences_trailing_commas_and_salvages_dirty_fields():
    from app.services.conversation_digest_service import _parse_payload
    from app.services.conversation_digest import DIGEST_MAX_CHARS

    raw = (
        "以下是为您整理好的摘要结果：\n"
        "```json\n"
        "{\n"
        '  "title": "概率论复习",\n'
        f'  "summary": "{"核心结论。" * 2000}",\n'
        '  "key_points": ["贝叶斯公式", {"bad": 1}, "  全概率公式  ", ""],\n'
        '  "topics": ["概率论",],\n'
        '  "memory_candidates": [\n'
        '    {"key": "bad_cat", "value": "x", "category": "unsupported_enum", "evidence_message_ids": [1]},\n'
        '    {"key": "study_style", "value": "喜欢先看例子", "category": "PREFERENCE", "kind": "STATED", '
        '"importance": "HIGH", "sensitive": false, "evidence_message_ids": ["#12", "15", "bad"], '
        '"evidence_text": "先看例子",},\n'
        "  ],\n"
        "}\n"
        "```\n"
        "希望这份摘要对你有帮助！"
    )
    payload = _parse_payload(raw)
    assert DIGEST_MAX_CHARS == 8000
    assert payload.title == "概率论复习"
    # AI-generated summaries are preserved intact without hard character truncation.
    assert len(payload.summary) == 10000
    medium = _parse_payload(json.dumps({"summary": "核心结论。" * 900}, ensure_ascii=False))
    assert len(medium.summary) == 4500
    assert payload.key_points == ["贝叶斯公式", "全概率公式"]
    assert payload.topics == ["概率论"]
    assert len(payload.memory_candidates) == 1
    cand = payload.memory_candidates[0]
    assert cand.key == "study_style"
    assert cand.category == "preference"
    assert cand.kind == "stated"
    assert cand.importance == "high"
    assert cand.evidence_message_ids == [12, 15]


def test_parse_payload_raises_retryable_digest_format_error_on_unusable_output():
    from app.services.conversation_digest_service import _parse_payload
    from app.utils.ai_errors import DigestFormatError, classify_ai_failure

    for bad in ("完全不是 JSON 的自然语言回复", '{"title": "缺摘要"}', '{"summary": "   "}'):
        with pytest.raises(DigestFormatError) as exc_info:
            _parse_payload(bad, truncated=True)
        assert exc_info.value.truncated is True
        failure = classify_ai_failure(exc_info.value)
        assert failure.code == "digest_output_invalid"
        assert failure.retryable is True
        assert failure.configuration is False


@pytest.mark.asyncio
async def test_digest_keeps_default_thinking_effort_raises_caps_and_rejects_empty_response(fixture, monkeypatch):
    from app.services.conversation_digest_service import _DIGEST_META
    from app.utils.ai_errors import DigestFormatError, classify_ai_failure

    factory, user_id, conv_id, _ = fixture
    captured: list[dict] = []

    class ThinkingProvider:
        model = 'deepseek-flash'
        api_protocol = 'chat_completions'
        max_output_tokens = 64000
        last_response_truncated = False
        model_profile = resolve_profile('https://api.deepseek.com/v1', 'deepseek-flash')

        async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
            captured.append({
                'max_output_tokens': self.max_output_tokens,
                'reasoning_effort': reasoning_effort,
                'prompt': messages[0]['content'],
            })
            return json.dumps({'title': 'ok', 'summary': '有效摘要'}, ensure_ascii=False)

    async def _make_thinking(**kwargs):
        return ThinkingProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_thinking)
    meta: dict = {'model': None, 'truncated': False}
    token = _DIGEST_META.set(meta)
    try:
        async with factory() as db:
            out = await run_conversation_digest(db, user_id, conv_id, force=True)
            assert out['status'] == 'digested'
    finally:
        _DIGEST_META.reset(token)

    assert len(captured) == 1
    assert captured[0]['max_output_tokens'] == 32768
    assert captured[0]['reasoning_effort'] is None
    assert 'summary<=3000字' not in captured[0]['prompt']
    assert '详略得当' in captured[0]['prompt']
    assert meta['model'] == 'deepseek-flash'
    assert meta['truncated'] is False

    # Ordinary non-thinking model output cap is raised to min(16384, old_limit).
    normal_calls: list[dict] = []

    class NormalProvider:
        model = 'qwen-max'
        api_protocol = 'chat_completions'
        max_output_tokens = 32000
        last_response_truncated = False
        model_profile = resolve_profile('https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-max')

        async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
            normal_calls.append({'reasoning_effort': reasoning_effort, 'max_output_tokens': self.max_output_tokens})
            return json.dumps({'summary': 'normal 摘要'}, ensure_ascii=False)

    async def _make_normal(**kwargs):
        return NormalProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_normal)
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
    assert normal_calls == [{'reasoning_effort': None, 'max_output_tokens': 16384}]

    # Empty response must raise retryable empty_response (not invalid_provider_response).
    class EmptyProvider(ThinkingProvider):
        async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
            self.last_response_truncated = True
            return '   '

    async def _make_empty(**kwargs):
        return EmptyProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_empty)
    meta_empty: dict = {'model': None, 'truncated': False}
    token = _DIGEST_META.set(meta_empty)
    try:
        async with factory() as db:
            with pytest.raises(RuntimeError) as exc_info:
                await run_conversation_digest(db, user_id, conv_id, force=True)
    finally:
        _DIGEST_META.reset(token)
    empty_failure = classify_ai_failure(exc_info.value)
    assert empty_failure.code == 'empty_response'
    assert empty_failure.retryable is True
    assert meta_empty['truncated'] is True

    # Truncated invalid JSON raises DigestFormatError(truncated=True).
    class TruncatedProvider(ThinkingProvider):
        async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
            self.last_response_truncated = True
            return '{"title": "半截", "summary": "未闭合'

    async def _make_truncated(**kwargs):
        return TruncatedProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_truncated)
    async with factory() as db:
        with pytest.raises(DigestFormatError) as fmt_exc:
            await run_conversation_digest(db, user_id, conv_id, force=True)
    assert fmt_exc.value.truncated is True
    assert classify_ai_failure(fmt_exc.value).code == 'digest_output_invalid'

    # Claude Messages protocol preserves default reasoning_effort=None and respects old_limit.
    claude_calls: list[dict] = []

    class ClaudeMockProvider:
        model = 'claude-sonnet-5'
        api_protocol = 'messages'
        max_output_tokens = 16000
        last_response_truncated = False
        model_profile = resolve_profile('https://api.anthropic.com', 'claude-sonnet-5')

        async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
            claude_calls.append({'reasoning_effort': reasoning_effort, 'max_output_tokens': self.max_output_tokens})
            return json.dumps({'summary': 'claude 摘要'}, ensure_ascii=False)

    async def _make_claude(**kwargs):
        return ClaudeMockProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_claude)
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
    assert claude_calls == [{'reasoning_effort': None, 'max_output_tokens': 16000}]


@pytest.mark.asyncio
async def test_digest_streams_chunks_and_enforces_three_stage_timeouts(fixture, monkeypatch):
    import asyncio
    from app.services import conversation_digest_service as svc

    factory, user_id, conv_id, _ = fixture
    chat_called = 0
    stream_called = 0

    class StreamingProvider:
        model = 'deepseek-flash'
        max_output_tokens = 64000
        last_response_truncated = False
        model_profile = resolve_profile('https://api.deepseek.com/v1', 'deepseek-flash')

        async def chat(self, **kwargs):
            nonlocal chat_called
            chat_called += 1
            raise AssertionError('formal digest should use chat_stream when available')

        async def chat_stream(self, messages, system_prompt=None, temperature=0.7):
            nonlocal stream_called
            stream_called += 1
            for piece in ('   ', '{"title": "流式标题", ', '"summary": "分段拼接完成的摘要"}'):
                yield piece

    async def _make_stream(**kwargs):
        return StreamingProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_stream)
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
        await db.commit()
    assert stream_called == 1 and chat_called == 0
    async with factory() as db:
        summary = await db.scalar(select(ConversationSummary).where(ConversationSummary.conversation_id == conv_id))
        assert summary is not None and summary.summary == '分段拼接完成的摘要'

    # 1) TTFT timeout triggers when no content arrives before ttft_timeout.
    class SlowTTFTProvider:
        async def chat_stream(self, **kwargs):
            await asyncio.sleep(0.5)
            yield '{"summary": "late"}'

    with pytest.raises(TimeoutError, match='ttft'):
        await svc._collect_digest_response(
            SlowTTFTProvider(), messages=[{'role': 'user', 'content': 'hi'}],
            system_prompt='sys', temperature=0.0,
            ttft_timeout=0.05, chunk_idle_timeout=0.5, total_timeout=1.0,
        )

    # 2) Chunk idle timeout triggers after first token and closes stream cleanly.
    closed = False

    class StalledMidStreamProvider:
        async def chat_stream(self, **kwargs):
            nonlocal closed
            try:
                yield '{"summary": "start'
                await asyncio.sleep(0.5)
                yield '"}'
            finally:
                closed = True

    with pytest.raises(TimeoutError, match='chunk_idle'):
        await svc._collect_digest_response(
            StalledMidStreamProvider(), messages=[{'role': 'user', 'content': 'hi'}],
            system_prompt='sys', temperature=0.0,
            ttft_timeout=1.0, chunk_idle_timeout=0.05, total_timeout=1.0,
        )
    assert closed is True

    # 3) Total timeout triggers even if chunks keep trickling faster than chunk_idle_timeout.
    class TrickleProvider:
        async def chat_stream(self, **kwargs):
            for _ in range(50):
                await asyncio.sleep(0.02)
                yield 'a'

    with pytest.raises(TimeoutError, match='total'):
        await svc._collect_digest_response(
            TrickleProvider(), messages=[{'role': 'user', 'content': 'hi'}],
            system_prompt='sys', temperature=0.0,
            ttft_timeout=1.0, chunk_idle_timeout=0.5, total_timeout=0.08,
        )


@pytest.mark.asyncio
async def test_digest_smart_preflight_probe_ttl_and_failure_short_circuit(fixture, monkeypatch):
    from datetime import timedelta
    import httpx
    from app.models.ai_model_preference import AIModelPreference
    from app.services.conversation_digest_service import _DIGEST_META
    from app.utils.utc import utc_now_db

    factory, user_id, conv_id, _ = fixture
    probe_calls: list[dict] = []
    stream_calls = 0

    class HealthyStreamProvider:
        provider_name = 'relay'
        model = 'deepseek-flash'
        max_output_tokens = 32768
        last_response_truncated = False
        model_profile = resolve_profile('https://relay.example/v1', 'deepseek-flash')

        async def chat(self, messages, system_prompt=None, temperature=0.0):
            probe_calls.append({'messages': messages, 'system_prompt': system_prompt, 'temperature': temperature})
            return 'ok'

        async def chat_stream(self, messages, system_prompt=None, temperature=0.0):
            nonlocal stream_calls
            stream_calls += 1
            yield json.dumps({'summary': f'摘要 #{stream_calls}'}, ensure_ascii=False)

    async def _make_healthy(**kwargs):
        cb = kwargs.get('on_provider_selected')
        if cb:
            cb('relay')
        return HealthyStreamProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_healthy)

    # Case 1: Unverified model triggers preflight probe -> records available -> runs stream.
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
        await db.commit()
    assert len(probe_calls) == 1
    assert probe_calls[0] == {
        'messages': [{'role': 'user', 'content': "Hi, reply with 'ok' only."}],
        'system_prompt': None,
        'temperature': 0.0,
    }
    assert stream_calls == 1

    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == 'relay',
            AIModelPreference.model == 'deepseek-flash',
        ))
        assert pref is not None
        assert pref.availability_status == 'available'
        assert pref.availability_checked_at is not None
        ten_min_ago = utc_now_db() - timedelta(minutes=10)
        pref.availability_checked_at = ten_min_ago
        db.add(ChatMessage(conversation_id=conv_id, role='user', content='新消息 2'))
        await db.commit()

    # Case 2: Freshly verified within 30m TTL skips preflight probe (0 extra calls) and refreshes timestamp.
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
        await db.commit()
    assert len(probe_calls) == 1
    assert stream_calls == 2
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == 'relay',
            AIModelPreference.model == 'deepseek-flash',
        ))
        assert pref is not None and pref.availability_checked_at > ten_min_ago
        pref.availability_checked_at = utc_now_db() - timedelta(minutes=31)
        db.add(ChatMessage(conversation_id=conv_id, role='user', content='新消息 3'))
        await db.commit()

    # Case 3: Stale (>30m) triggers preflight again.
    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
        await db.commit()
    assert len(probe_calls) == 2
    assert stream_calls == 3

    # Case 4: Previously unavailable (even checked 1 min ago) triggers preflight and recovers on pass.
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == 'relay',
            AIModelPreference.model == 'deepseek-flash',
        ))
        pref.availability_status = 'unavailable'
        pref.availability_reason = 'model_not_found'
        pref.availability_checked_at = utc_now_db() - timedelta(minutes=1)
        db.add(ChatMessage(conversation_id=conv_id, role='user', content='新消息 4'))
        await db.commit()

    async with factory() as db:
        out = await run_conversation_digest(db, user_id, conv_id, force=True)
        assert out['status'] == 'digested'
        await db.commit()
    assert len(probe_calls) == 3
    assert stream_calls == 4
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == 'relay',
            AIModelPreference.model == 'deepseek-flash',
        ))
        assert pref.availability_status == 'available'
        assert pref.availability_reason is None
        pref.availability_checked_at = utc_now_db() - timedelta(minutes=40)
        db.add(ChatMessage(conversation_id=conv_id, role='user', content='新消息 5'))
        await db.commit()

    # Case 5: Preflight failure marks unavailable and aborts before sending long digest.
    broken_stream_called = 0

    class BrokenPreflightProvider(HealthyStreamProvider):
        async def chat(self, messages, system_prompt=None, temperature=0.0):
            req = httpx.Request('POST', 'https://relay.example/v1/chat/completions')
            res = httpx.Response(404, request=req, json={'error': {'code': 'model_not_found', 'message': 'model not found'}})
            raise httpx.HTTPStatusError('404', request=req, response=res)

        async def chat_stream(self, messages, system_prompt=None, temperature=0.0):
            nonlocal broken_stream_called
            broken_stream_called += 1
            yield '{"summary": "should never run"}'

    async def _make_broken(**kwargs):
        cb = kwargs.get('on_provider_selected')
        if cb:
            cb('relay')
        return BrokenPreflightProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_broken)
    meta: dict = {'model': None, 'truncated': False, 'probe_passed': None}
    token = _DIGEST_META.set(meta)
    try:
        async with factory() as db:
            with pytest.raises(httpx.HTTPStatusError):
                await run_conversation_digest(db, user_id, conv_id, force=True)
    finally:
        _DIGEST_META.reset(token)

    assert broken_stream_called == 0
    assert meta['probe_passed'] is False
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id,
            AIModelPreference.provider_name == 'relay',
            AIModelPreference.model == 'deepseek-flash',
        ))
        assert pref.availability_status == 'unavailable'
        assert pref.availability_reason == 'model_not_found'


@pytest.mark.asyncio
async def test_digest_post_failure_diagnostic_probe_triage(fixture, monkeypatch):
    import httpx
    from app.models.ai_model_preference import AIModelPreference
    from app.services.conversation_digest_service import _DIGEST_META
    from app.utils.ai_errors import DigestTaskTransientError, classify_ai_failure
    from app.utils.utc import utc_now_db

    factory, user_id, conv_id, _ = fixture
    async with factory() as db:
        db.add(AIModelPreference(
            user_id=user_id, provider_name='relay', model='deepseek-flash',
            availability_status='available', availability_checked_at=utc_now_db(),
        ))
        await db.commit()

    # 1) Digest times out, diagnostic probe passes -> stays available, retryable TimeoutError, probe_passed=True.
    probe_count = 0

    class TimeoutDigestHealthyProbe:
        provider_name = 'relay'
        model = 'deepseek-flash'
        max_output_tokens = 32768
        last_response_truncated = False
        model_profile = resolve_profile('https://relay.example/v1', 'deepseek-flash')

        async def chat(self, messages, system_prompt=None, temperature=0.0):
            nonlocal probe_count
            probe_count += 1
            return 'ok'

        async def chat_stream(self, messages, system_prompt=None, temperature=0.0):
            raise TimeoutError('digest stream timed out')
            yield ''  # pragma: no cover

    async def _make_timeout_healthy(**kwargs):
        return TimeoutDigestHealthyProbe()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_timeout_healthy)
    meta: dict = {'model': None, 'truncated': False, 'probe_passed': None}
    token = _DIGEST_META.set(meta)
    try:
        async with factory() as db:
            with pytest.raises(TimeoutError):
                await run_conversation_digest(db, user_id, conv_id, force=True)
    finally:
        _DIGEST_META.reset(token)
    assert probe_count == 1
    assert meta['probe_passed'] is True
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id, AIModelPreference.provider_name == 'relay',
        ))
        assert pref.availability_status == 'available'

    # 2) Digest raises non-retryable provider_request_failed, probe passes -> converted to retryable digest_task_failed!
    class RequestFailedHealthyProbe(TimeoutDigestHealthyProbe):
        async def chat_stream(self, messages, system_prompt=None, temperature=0.0):
            req = httpx.Request('POST', 'https://relay.example/v1/chat/completions')
            res = httpx.Response(400, request=req, json={'error': {'message': 'unexpected long payload error'}})
            raise httpx.HTTPStatusError('400', request=req, response=res)
            yield ''  # pragma: no cover

    async def _make_reqfail_healthy(**kwargs):
        return RequestFailedHealthyProbe()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_reqfail_healthy)
    meta2: dict = {'model': None, 'truncated': False, 'probe_passed': None}
    token = _DIGEST_META.set(meta2)
    try:
        async with factory() as db:
            with pytest.raises(DigestTaskTransientError) as transient_exc:
                await run_conversation_digest(db, user_id, conv_id, force=True)
    finally:
        _DIGEST_META.reset(token)
    failure = classify_ai_failure(transient_exc.value)
    assert failure.code == 'digest_task_failed'
    assert failure.retryable is True
    assert failure.configuration is False
    assert meta2['probe_passed'] is True

    # 3) Digest times out AND diagnostic probe fails with 404 model_not_found -> raises 404 & marks unavailable.
    class BothFailProvider(TimeoutDigestHealthyProbe):
        async def chat(self, messages, system_prompt=None, temperature=0.0):
            req = httpx.Request('POST', 'https://relay.example/v1/chat/completions')
            res = httpx.Response(404, request=req, json={'error': {'code': 'model_not_found', 'message': 'gone'}})
            raise httpx.HTTPStatusError('404', request=req, response=res)

    async def _make_both_fail(**kwargs):
        return BothFailProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', _make_both_fail)
    meta3: dict = {'model': None, 'truncated': False, 'probe_passed': None}
    token = _DIGEST_META.set(meta3)
    try:
        async with factory() as db:
            with pytest.raises(httpx.HTTPStatusError) as probe_err:
                await run_conversation_digest(db, user_id, conv_id, force=True)
    finally:
        _DIGEST_META.reset(token)
    assert classify_ai_failure(probe_err.value).code == 'model_not_found'
    assert meta3['probe_passed'] is False
    async with factory() as db:
        pref = await db.scalar(select(AIModelPreference).where(
            AIModelPreference.user_id == user_id, AIModelPreference.provider_name == 'relay',
        ))
        assert pref.availability_status == 'unavailable'
        assert pref.availability_reason == 'model_not_found'


