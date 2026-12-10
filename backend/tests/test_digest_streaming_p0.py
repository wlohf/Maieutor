"""Shared-summary fencing and crash-left streaming regression contracts."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.ai_settings import AIProviderSetting
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.memory import ConversationSummary
from app.models.user import User
from app.ai.model_profile import resolve_profile
from app.services.coach_chat_store import HistoryMessage, load_coach_history, prepare_context_window
from app.services.conversation_digest_service import run_conversation_digest
from app.services.agent_job_recovery_service import STALE_STREAM_SECONDS, recover_stale_streaming_turns
from app.services.coach_idle_digest_worker import idle_digest_candidates, run_digest_job
from app.services.memory_consolidation_service import is_idle
from app.utils.secret_crypto import encrypt_secret
from app.utils.utc import utc_now_db


@pytest_asyncio.fixture
async def store(tmp_path):
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'p0.db'),
                                 pool_size=1, max_overflow=0, pool_timeout=2)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = utc_now_db()
    async with factory() as db:
        user = User(username='p0', email='p0@test.local', hashed_password='x', is_active=True)
        db.add(user)
        await db.flush()
        db.add(AIProviderSetting(
            user_id=user.id, provider_name='openai', display_name='OpenAI',
            api_protocol='chat_completions', api_key=encrypt_secret('sk-p0-test'),
            credential_source='user', base_url='https://api.openai.com/v1',
            model='gpt-4o', enabled=True, is_active=True,
        ))
        conv = ChatConversation(user_id=user.id, title='test', updated_at=now-timedelta(days=1))
        db.add(conv)
        await db.flush()
        history = []
        for i in range(20):
            msg = ChatMessage(conversation_id=conv.id, role='user' if i % 2 == 0 else 'assistant',
                              content='数学定义与推导细节。' * 190,
                              status='completed', created_at=now-timedelta(days=1))
            db.add(msg)
            await db.flush()
            history.append(HistoryMessage(msg.id, msg.role, msg.content))
        ids = user.id, conv.id
        await db.commit()
    yield factory, *ids, history, now
    await engine.dispose()


def provider():
    return SimpleNamespace(model='test', max_output_tokens=4096,
        model_profile=resolve_profile('', 'test', user={'context_window': 4000}))


def install_digest(monkeypatch, callback):
    class Provider:
        model = 'test'
        max_output_tokens = 4096
        model_profile = resolve_profile('', 'test', user={'context_window': 40000})

        async def chat(self, **kwargs):
            await callback()
            return json.dumps({'summary': 'extraction winner'})

        def configure_extraction(self, limit):
            pass

        async def close_extraction(self):
            pass

    async def create(**kwargs):
        return Provider()
    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', create)


@pytest.mark.asyncio
@pytest.mark.parametrize('winner', ['compaction', 'extraction'])
async def test_cross_pipeline_stale_results_cannot_overwrite(store, monkeypatch, winner):
    factory, uid, cid, history, _ = store
    won = False
    async with factory() as slow:
        async def compact(**kwargs):
            assert not slow.in_transaction()
            if winner == 'extraction':
                async with factory() as fast:
                    assert (await run_conversation_digest(fast, uid, cid, force=True))['status'] == 'digested'
                    await fast.commit()
            return 'compaction winner'

        async def chat():
            nonlocal won
            assert not slow.in_transaction()
            if winner == 'compaction' and not won:
                won = True
                async with factory() as fast:
                    _, _, count = await prepare_context_window(fast, uid, cid, history,
                        {'role': 'user', 'content': 'next'}, '', provider())
                    assert count > 0
                    await fast.commit()

        install_digest(monkeypatch, chat)
        monkeypatch.setattr('app.services.conversation_digest.digest_history_slice', compact)
        if winner == 'compaction':
            out = await run_conversation_digest(slow, uid, cid, force=True)
            assert out['status'] == 'concurrent_digest'
        else:
            _, _, count = await prepare_context_window(slow, uid, cid, history,
                {'role': 'user', 'content': 'next'}, '', provider())
            assert count == 0
        await slow.commit()
    async with factory() as db:
        summary = await db.scalar(select(ConversationSummary))
        assert summary.summary == winner + ' winner'
        if winner == 'extraction':
            assert summary.digest_until_message_id == history[-1].id
            assert await load_coach_history(db, uid, cid) == []
            messages, prompt, count = await prepare_context_window(db, uid, cid, history,
                {'role': 'user', 'content': 'next'}, '', provider())
            assert count == 0 and len(messages) == 1
            assert 'extraction winner' in prompt
            assert summary.summary == 'extraction winner'
        else:
            assert summary.covers_until_message_id > 0


@pytest.mark.asyncio
async def test_lagging_extraction_preserves_higher_compaction_coverage(store, monkeypatch):
    factory, uid, cid, history, _ = store
    async with factory() as db:
        db.add(ConversationSummary(user_id=uid, conversation_id=cid,
            summary='newer coverage', covers_until_message_id=history[-1].id + 100))
        await db.commit()
    async with factory() as db:
        async def chat():
            assert not db.in_transaction()
        install_digest(monkeypatch, chat)
        assert (await run_conversation_digest(db, uid, cid, force=True))['status'] == 'digested'
        await db.commit()
        summary = await db.scalar(select(ConversationSummary))
        assert summary.summary == 'newer coverage'
        assert summary.covers_until_message_id == history[-1].id + 100


@pytest.mark.asyncio
async def test_worker_model_has_no_transaction_or_reserved_pool_connection(store, monkeypatch):
    factory, uid, cid, _, _ = store
    async def chat():
        # Only one pooled connection: this would time out under a read transaction.
        async with factory() as other:
            assert await other.scalar(select(User.id)) == uid
    install_digest(monkeypatch, chat)
    assert await run_digest_job(factory, uid, cid, force=True) == 'digested'


@pytest.mark.asyncio
async def test_worker_preflight_stream_and_post_probe_hold_no_pool_connection(store, monkeypatch):
    factory, uid, cid, _, _ = store
    phases: list[str] = []

    class PoolCheckingProvider:
        provider_name = 'openai'
        model = 'gpt-4o'
        max_output_tokens = 16384
        last_response_truncated = False
        model_profile = resolve_profile('', 'gpt-4o', user={'context_window': 40000})

        async def _assert_pool_free(self, phase: str):
            phases.append(phase)
            async with factory() as other:
                assert await other.scalar(select(User.id)) == uid

        async def chat(self, messages, system_prompt=None, temperature=0.0):
            phase = 'preflight' if 'preflight' not in phases else 'post_probe'
            await self._assert_pool_free(phase)
            return 'ok'

        async def chat_stream(self, messages, system_prompt=None, temperature=0.0):
            await self._assert_pool_free('stream')
            raise TimeoutError('simulated stream timeout')
            yield ''  # pragma: no cover

        def configure_extraction(self, limit):
            pass

        async def close_extraction(self):
            pass

    async def create(**kwargs):
        cb = kwargs.get('on_provider_selected')
        if cb:
            cb('openai')
        return PoolCheckingProvider()

    monkeypatch.setattr('app.ai.factory.AIProviderFactory.create_provider', create)
    assert await run_digest_job(factory, uid, cid, force=True) == 'failed'
    assert phases == ['preflight', 'stream', 'post_probe']


@pytest.mark.asyncio
async def test_stale_recovery_preserves_active_heartbeat_and_idle_window(store):
    factory, uid, cid, _, now = store
    cutoff = now - timedelta(seconds=STALE_STREAM_SECONDS)
    async with factory() as db:
        stale = ChatTurn(id='stale', user_id=uid, conversation_id=cid, request_hash='x',
                         status='streaming', updated_at=cutoff-timedelta(seconds=1))
        live = ChatTurn(id='live', user_id=uid, conversation_id=cid, request_hash='x',
                        status='streaming', updated_at=cutoff)
        db.add_all([stale, live])
        db.add_all([
            ChatMessage(conversation_id=cid, turn_id='stale', role='assistant',
                        content='partial', status='streaming', created_at=now),
            ChatMessage(conversation_id=cid, turn_id='live', role='assistant',
                        content='active', status='streaming', created_at=now-timedelta(days=1)),
            ChatMessage(conversation_id=cid, role='assistant', content='orphan',
                        status='streaming', created_at=now-timedelta(days=1))])
        await db.commit()
        assert not await is_idle(db, uid, now=now)
        assert await idle_digest_candidates(db, now=now) == []
        assert await recover_stale_streaming_turns(db, now=now) == 3
        await db.commit()
        await db.refresh(stale)
        await db.refresh(live)
        assert stale.status == 'interrupted' and live.status == 'streaming'
        assert await db.scalar(select(ChatMessage.status).where(ChatMessage.content == 'active')) == 'streaming'
        # The same heartbeat becomes stale on the next tick without blocking idle forever.
        later = now + timedelta(seconds=STALE_STREAM_SECONDS + 1)
        assert await is_idle(db, uid, now=later)
        assert await idle_digest_candidates(db, now=later) == [(cid, uid)]
        assert await recover_stale_streaming_turns(db, now=later) == 2
        await db.commit()
        assert await recover_stale_streaming_turns(db, now=later) == 0


@pytest.mark.asyncio
async def test_fork_normalizes_streaming_messages(store):
    from app.routers.conversations import ConversationFork, fork_conversation
    factory, uid, cid, _, now = store
    async with factory() as db:
        db.add(ChatMessage(conversation_id=cid, role='assistant', content='partial',
                           status='streaming', created_at=now))
        await db.commit()
        user = await db.get(User, uid)
        fork = await fork_conversation(cid, ConversationFork(), db=db, current_user=user)
        cloned = await db.scalar(select(ChatMessage).where(
            ChatMessage.conversation_id == fork['id'], ChatMessage.content == 'partial'))
        assert cloned.status == 'interrupted' and cloned.turn_id is None
        original = await db.scalar(select(ChatMessage.status).where(
            ChatMessage.conversation_id == cid, ChatMessage.content == 'partial'))
        assert original == 'streaming'
