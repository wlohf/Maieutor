"""P1 billing, credential, transaction, transport and lifecycle regressions."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import Column, Integer, MetaData, Table, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_external_connector_migration import (  # noqa: F401
    isolated_database_url, migrated_database_url, migrated_database, _add_user,
)


@pytest.mark.asyncio
async def test_failed_tool_savepoint_preserves_outer_transaction(isolated_database_url, monkeypatch):
    from app.agents import agent_kernel
    engine = create_async_engine(isolated_database_url)
    metadata = MetaData()
    table = Table("probe", metadata, Column("id", Integer, primary_key=True))
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
    async def broken(db, *args):
        await db.execute(insert(table).values(id=1))
        await db.execute(insert(table).values(id=1))
    monkeypatch.setattr(agent_kernel, "_execute_tool_in_savepoint", broken)
    try:
        async with async_sessionmaker(engine)() as db:
            await db.execute(insert(table).values(id=2))
            with pytest.raises(IntegrityError):
                await agent_kernel._execute_tool(db, 1, "search_notes", {})
            await db.execute(insert(table).values(id=3))
            assert list((await db.scalars(select(table.c.id).order_by(table.c.id)))) == [2, 3]
            await db.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["knowledge", "memory"])
async def test_embedding_key_rotation_rebuilds_without_collection_change(monkeypatch, kind):
    import chromadb
    from app.ai import rag_service
    from app.config import settings
    from app.services.knowledge_embedding_service import ChromaKnowledgeEmbeddingIndex
    from app.services.memory_embedding_service import ChromaMemoryIndex
    from app.utils import outbound_url
    monkeypatch.setattr(settings, "KNOWLEDGE_EMBEDDING_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", True)
    saved = {"api_key": "old-key", "base_url": "https://example.test/v1", "model": "embed"}
    monkeypatch.setattr(rag_service, "load_rag_settings", lambda: saved)
    monkeypatch.setattr("app.services.knowledge_embedding_service.load_rag_settings", lambda: saved)
    monkeypatch.setattr(outbound_url, "validate_ai_provider_url", AsyncMock(side_effect=lambda url: url))
    monkeypatch.setattr("app.services.knowledge_embedding_service.validate_ai_provider_url",
                        AsyncMock(side_effect=lambda url: url))
    collections, keys = [], []
    def collection(**kwargs):
        collections.append(kwargs["name"])
        return object()
    client = SimpleNamespace(get_or_create_collection=collection)
    monkeypatch.setattr(chromadb, "PersistentClient", lambda **kwargs: client)
    def embed(**kwargs):
        keys.append(kwargs["api_key"])
        return object()
    monkeypatch.setattr(rag_service, "create_embedding_model", embed)
    monkeypatch.setattr("app.services.knowledge_embedding_service.create_embedding_model", embed)
    index = ChromaKnowledgeEmbeddingIndex() if kind == "knowledge" else ChromaMemoryIndex()
    if kind == "knowledge":
        index._client = client
    ready = index._ensure_ready if kind == "knowledge" else index._ready
    first = await ready()
    await asyncio.gather(ready(), ready())
    saved["api_key"] = "new-key"
    second = await ready()
    assert keys == ["old-key", "new-key"]
    assert first.fingerprint == second.fingerprint
    assert collections[0] == collections[1]


@pytest.mark.asyncio
async def test_mcp_business_errors_are_safe():
    from app.mcp.server import _write_tool_errors
    from app.services.roadmap_version_service import RoadmapVersionConflict
    from mcp.server.mcpserver.exceptions import ToolError
    @_write_tool_errors
    async def rejected():
        raise HTTPException(404, "database-secret-password")
    with pytest.raises(ToolError, match="not found") as caught:
        await rejected()
    assert "secret" not in str(caught.value)
    @_write_tool_errors
    async def conflict():
        raise RoadmapVersionConflict("version_conflict", "internal-secret")
    with pytest.raises(ToolError, match="Roadmap changed") as caught:
        await conflict()
    assert "secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_provider_cleanup_tolerates_legacy_doubles_and_closes_owned_clients():
    from app.ai.base import close_provider_safely
    from app.ai.openai_provider import OpenAIProvider
    from app.ai.gemini_provider import GeminiProvider
    await close_provider_safely(object())
    openai = object.__new__(OpenAIProvider)
    openai.client = SimpleNamespace(close=AsyncMock())
    await close_provider_safely(openai)
    openai.client.close.assert_awaited_once()
    gemini = object.__new__(GeminiProvider)
    gemini.client = SimpleNamespace(aio=SimpleNamespace(aclose=AsyncMock()), close=lambda: None)
    await close_provider_safely(gemini)
    gemini.client.aio.aclose.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_side_reply_releases_provider_on_success_and_error(monkeypatch, fails):
    from app.services import side_thread_service as service
    provider = SimpleNamespace(model="test", chat=AsyncMock(return_value="reply"), aclose=AsyncMock())
    if fails:
        provider.chat.side_effect = RuntimeError("failed model")
    monkeypatch.setattr(service.AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    thread = SimpleNamespace(term="SQL", source_excerpt="", messages_json=[])
    if fails:
        with pytest.raises(RuntimeError):
            await service.generate_side_reply(None, 1, thread, "Why?")
    else:
        assert (await service.generate_side_reply(None, 1, thread, "Why?"))[0] == "reply"
    provider.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_tool_support_closes_created_provider(monkeypatch):
    from app.routers import chat
    provider = SimpleNamespace(codec=True, api_protocol="chat_completions", model="test",
                               supports_tool_calling=lambda: True, aclose=AsyncMock())
    monkeypatch.setattr(chat.AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    monkeypatch.setattr("app.ai.tool_compat.tool_available", lambda *args: True)
    assert await chat.coach_tool_support(db=None, current_user=SimpleNamespace(id=1)) == {"supports_tools": True}
    provider.aclose.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("compressed", [False, True])
async def test_embedding_requests_use_shared_pinned_client(monkeypatch, compressed):
    from app.ai.rag_service import OpenAICompatibleEmbedding
    from app.utils import outbound_transport
    calls = []
    def respond(request):
        import gzip
        import json
        data = {"data": [{"embedding": [1.0, 0.0]}]}
        if compressed:
            return httpx.Response(200, content=gzip.compress(json.dumps(data).encode()),
                                  headers={"content-encoding": "gzip"})
        return httpx.Response(200, json=data)
    def client(**kwargs):
        calls.append(kwargs)
        return httpx.AsyncClient(transport=httpx.MockTransport(respond),
            trust_env=False, follow_redirects=False)
    monkeypatch.setattr(outbound_transport, "create_ai_http_client", client)
    embed = OpenAICompatibleEmbedding(api_key="test", model="embed", base_url="https://example.test/v1")
    assert embed.get_text_embedding("hi") == [1.0, 0.0]
    assert len(calls) == 1


def test_mcp_billing_filter_joins_real_owner_settings():
    from app.services.coach_idle_digest_worker import _eligible_jobs
    from app.utils.utc import utc_now_db
    query = str(_eligible_jobs(utc_now_db(), idle=True))
    assert "external_chat_sessions" in query
    assert "external_chat_settings.memory_source" in query
    assert "external_chat_sessions.user_id = chat_conversations.user_id" in query


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [True, False])
async def test_truncated_vault_uses_regular_interval_and_retains_warning(monkeypatch, final):
    from app.services import obsidian_schedule_service as service
    from app.services.obsidian_sync_service import VaultScan
    from app.utils.utc import utc_now_db
    now = utc_now_db()
    schedule = SimpleNamespace(user_id=1, lease_token="lease", lease_until=now + timedelta(minutes=3),
                               interval_minutes=120, last_success_at=None)
    connection = SimpleNamespace(user_id=1, status="active", consent_revision=1,
                                  allowed_capabilities=[service.CAPABILITY])
    db = SimpleNamespace(get=AsyncMock(side_effect=[connection, schedule]), scalar=AsyncMock(return_value=1))
    monkeypatch.setattr(service, "lock_user_mutation", AsyncMock())
    monkeypatch.setattr(service, "utc_now_db", lambda: now)
    stats = {field: 0 for field in service.SUMMARY_FIELDS}
    stats["truncated"] = True
    monkeypatch.setattr(service, "apply_vault_scan", AsyncMock(return_value=stats))
    claim = SimpleNamespace(user_id=1, connection_id=1, lease_token="lease", consent_revision=1)
    assert await service.finish_claim(db, claim, VaultScan("vault", truncated=True), None,
                                      final=final, totals={})
    assert schedule.last_summary["truncated"] is True
    if final:
        assert schedule.last_error_code == "partial_scan"
        assert schedule.next_run_at == now + timedelta(minutes=120)
    else:
        assert schedule.lease_token == "lease"
    assert schedule.last_success_at is None


@pytest.mark.asyncio
async def test_mcp_checkpoint_cursor_and_idle_billing_boundary(migrated_database):
    from app.mcp.schemas import Checkpoint, CompleteTurn
    from app.models.ai_settings import AIProviderSetting
    from app.models.chat import ChatMessage
    from app.models.memory import ConversationSummary
    from app.services.coach_idle_digest_worker import _eligible_jobs
    from app.services.external_chat_checkpoint_service import apply_checkpoint
    from app.services.external_chat_service import sync_external_conversation
    from app.services.external_chat_settings_service import set_memory_source
    from app.utils.secret_crypto import encrypt_secret
    from app.utils.utc import utc_now_db
    async with migrated_database.begin() as connection:
        await _add_user(connection, 1)
    sessions = async_sessionmaker(migrated_database, expire_on_commit=False)
    async with sessions.begin() as db:
        db.add(AIProviderSetting(
            user_id=1, provider_name="openai", display_name="OpenAI",
            api_protocol="chat_completions", api_key=encrypt_secret("sk-mcp-test"),
            credential_source="user", base_url="https://api.openai.com/v1",
            model="gpt-4o", enabled=True, is_active=True,
        ))
        await set_memory_source(db, 1, "mcp")
        result = await sync_external_conversation(db, user_id=1, external_session_id="p1-session",
            turns=[CompleteTurn(user="What is a savepoint?", assistant="A nested rollback boundary.")])
        conversation_id = result["conversation_id"]
        future = utc_now_db() + timedelta(hours=1)
        assert not (await db.execute(_eligible_jobs(future, idle=True))).all()
        outcome = await apply_checkpoint(db, user_id=1, external_session_id="p1-session",
                                         checkpoint=Checkpoint(summary="We studied savepoint isolation."))
        assert outcome["status"] == "applied"
        summary = await db.scalar(select(ConversationSummary).where(
            ConversationSummary.conversation_id == conversation_id))
        last_id = await db.scalar(select(ChatMessage.id).where(
            ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.id.desc()).limit(1))
        assert summary.digest_until_message_id == last_id
        # Newly synced turns are still exempt even beyond digest coverage.
        db.add(ChatMessage(conversation_id=conversation_id, role="user", content="Another question"))
        await db.flush()
        assert not (await db.execute(_eligible_jobs(future, idle=True))).all()
        await set_memory_source(db, 1, "internal")
        assert (conversation_id, 1) in (await db.execute(_eligible_jobs(future, idle=True))).all()


@pytest.mark.asyncio
async def test_scheduler_applies_bounded_transaction_batches(monkeypatch):
    from contextlib import asynccontextmanager
    from app.services import obsidian_schedule_service as service
    from app.services.obsidian_sync_service import VaultScan
    scan = VaultScan("vault", files=[(f"{i}.md", "title", "text", str(i), "hash")
                                    for i in range(123)], scanned=123)
    transactions, batches = [], []
    @asynccontextmanager
    async def begin():
        transactions.append(object())
        yield object()
    monkeypatch.setattr(service, "claim_due", AsyncMock(return_value=object()))
    monkeypatch.setattr(service, "_read_claim", lambda claim: scan)
    async def finish(db, claim, part, error, **kwargs):
        batches.append((len(part.files), kwargs["final"], part.truncated))
        return True
    monkeypatch.setattr(service, "finish_claim", finish)
    assert await service.run_once(SimpleNamespace(begin=begin))
    assert batches == [(50, False, True), (50, False, True), (23, True, False)]
    assert len(transactions) == 4  # lease claim plus three short write transactions
