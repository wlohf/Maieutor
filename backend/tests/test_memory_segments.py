from argparse import Namespace
from datetime import datetime
import json
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.chat import ChatConversation, ChatTurn
from app.models.user import User
from app.services.context_presentation import learner_context_view
from app.services.memory_segment_service import recent_injected_sources
from scripts import evaluate_memory_architecture as architecture
from scripts import memory_baseline_eval as m0


@pytest.mark.asyncio
async def test_whole_turn_zero_hit_and_other_thirteen_families_recall(tmp_path):
    from app.services.context_builder import CONTEXT_INSTRUCTION, estimate_tokens
    args = Namespace(live=False, repeats=1, output=tmp_path / "m2.json")
    data = await m0.run_m0(args, architecture)
    for case in data["cases"]:
        c, b = case["arms"]["C"], case["arms"]["B"]
        if case["family"] == "chitchat":
            assert c["estimated_tokens"] - estimate_tokens(CONTEXT_INSTRUCTION) <= 450
            assert not any(source.startswith(("experience:", "hypothesis:", "understanding:", "memory:coverage"))
                           for source in c["selected_sources"])
        else:
            assert set(c["evidence_hits"]) >= set(b["evidence_hits"])
    for case in data["cases"]:
        if case["family"] == "buried_fact":
            assert len(case["arms"]["C"]["evidence_hits"]) == 1
        for item in case["arms"].values():
            for term in ('"backend"', "SQL", "后端", "回退", "reference_only", "candidate"):
                assert term not in item["rendered"], (case["id"], term)


@pytest.mark.asyncio
async def test_rotation_uses_only_actual_selected_sources_of_last_ten_owned_completed_turns():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        owner = User(username="owner", email="owner@eval.invalid", hashed_password="x")
        other = User(username="other", email="other@eval.invalid", hashed_password="x")
        db.add_all([owner, other])
        await db.flush()
        conv = ChatConversation(user_id=owner.id, title="test")
        db.add(conv)
        await db.flush()
        for index in range(12):
            db.add(ChatTurn(id=f"turn-{index}", user_id=owner.id,
                conversation_id=conv.id, request_hash="x", status="completed",
                updated_at=datetime(2026, 11, 10, 0, index),
                context_diagnostics=json.dumps({"decisions": [
                    {"source": f"memory:{index}", "reason": "selected"},
                    {"source": "memory:999", "reason": "token_budget"}]})))
        db.add(ChatTurn(id="foreign", user_id=other.id, conversation_id=conv.id,
            request_hash="x", status="completed", updated_at=datetime(2026, 11, 10, 1),
            context_diagnostics=json.dumps({"decisions": [{"source": "memory:888", "reason": "selected"}]})))
        await db.commit()
        seen = await recent_injected_sources(db, owner.id, conv.id)
        assert seen == {f"memory:{i}" for i in range(2, 12)}
    await engine.dispose()


def test_internal_metadata_translation_preserves_learning_source_prose():
    original = {"backend": "sql", "status": "candidate", "applicability": "reference_only",
                "value": "我要学习 SQL；这个数据库后端为什么要回退？"}
    view = learner_context_view(original)
    assert "backend" not in view
    assert view["status"] == "待核对" and view["applicability"] == "仅供回顾"
    assert view["value"] == original["value"]
    assert original["backend"] == "sql"


@pytest.mark.asyncio
async def test_stream_checkpoint_keeps_actual_context_across_retries():
    from app.services.chat_progress import save_chat_progress
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        user = User(username='stream', email='stream@eval.invalid', hashed_password='x')
        db.add(user)
        await db.flush()
        conv = ChatConversation(user_id=user.id, title='context')
        db.add(conv)
        await db.commit()
        uid, cid = user.id, conv.id
    body = SimpleNamespace(conversation_id=cid, study_session_id=None, turn_id='context-turn',
                           image_data=None, message='继续')
    original = {'decisions': [{'source': 'memory:1', 'reason': 'selected'}]}
    await save_chat_progress(body=body, user_id=uid, sessionmaker=sessions, request_hash='same',
                             context_diagnostics=original)
    await save_chat_progress(body=body, user_id=uid, sessionmaker=sessions, request_hash='same',
                             context_diagnostics={'decisions': []})
    await save_chat_progress(body=body, user_id=uid, sessionmaker=sessions, request_hash='same',
                             content='记得 memory:1', status='completed')
    async with sessions() as db:
        saved = await db.get(ChatTurn, 'context-turn')
        assert json.loads(saved.context_diagnostics) == original
        assert await recent_injected_sources(db, uid, cid) == {'memory:1'}
    await engine.dispose()


@pytest.mark.asyncio
async def test_zero_hit_keeps_real_current_goal_and_revalidates_its_status(monkeypatch):
    from app.config import settings
    from app.models.goal import Goal
    from app.services.context_builder import CONTEXT_INSTRUCTION, build_personal_context, estimate_tokens
    from app.services.context_policy import ContextRequest
    monkeypatch.setattr(settings, 'MEMORY_CONTEXT_SEGMENTS_ENABLED', True)
    monkeypatch.setattr(settings, 'MEMORY_SEMANTIC_ENABLED', False)
    monkeypatch.setattr(settings, 'MEMORY_DECISION_MODE', 'off')
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        owner = User(username='goal-owner', email='goal@eval.invalid', hashed_password='x')
        other = User(username='goal-other', email='other-goal@eval.invalid', hashed_password='x')
        db.add_all([owner,other]); await db.flush()
        goal = Goal(user_id=owner.id, title='学会 Tool Calling', status='active')
        foreign = Goal(user_id=other.id, title='其他账户的目标秘密', status='active')
        db.add_all([goal, foreign]); await db.commit()
        request = ContextRequest.from_query('你好', now=datetime(2026,11,10))
        bundle = await build_personal_context(db, owner.id, '你好', request=request)
        assert bundle.diagnostics['sources']['zero_hit'] is True
        assert '学会 Tool Calling' in bundle.render()
        assert '其他账户的目标秘密' not in bundle.render()
        assert estimate_tokens(bundle.render()) - estimate_tokens(CONTEXT_INSTRUCTION) <= 450
        goal.status='completed'; await db.flush()
        after = await build_personal_context(db, owner.id, '你好', request=request)
        assert not after.items
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["嗯", "好", "👍", "？"])
async def test_no_effective_query_terms_keep_only_pinned_memories(monkeypatch, query):
    from app.config import settings
    from app.models.memory import UserMemory
    from app.services.context_builder import build_personal_context
    from app.services.context_policy import ContextRequest
    from app.services.memory_context_service import select_memory_context
    from app.services.memory_segment_service import select_memory_segments

    monkeypatch.setattr(settings, "MEMORY_CONTEXT_SEGMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", False)
    monkeypatch.setattr(settings, "MEMORY_DECISION_MODE", "off")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions() as db:
        owner = User(username="no-terms", email="no-terms@eval.invalid", hashed_password="x")
        db.add(owner)
        await db.flush()
        memories = [UserMemory(user_id=owner.id, memory_key=key, memory_value=value,
            category="preference", status="active", review_status="confirmed",
            is_locked=locked, created_at=datetime(2026, 11, day), updated_at=datetime(2026, 11, day))
            for key, value, locked, day in [
                ("置顶", "先给一个简短例子", True, 1),
                ("最近", "最近在练习矩阵乘法", False, 10),
                ("旧偏好", "使用紫杉卡片复习", False, 1)]]
        db.add_all(memories)
        await db.commit()
        request = ContextRequest.from_query(query, now=datetime(2026, 11, 10, 8))
        _, diagnostics = await select_memory_segments(db, owner.id, request)
        assert diagnostics["topic_hits"] == 0
        assert diagnostics["segments"]["topic"] == []
        assert diagnostics["segments"]["rotation"] == []
        bundle = await build_personal_context(db, owner.id, query, request=request)
        assert bundle.diagnostics["sources"]["zero_hit"] is True
        assert {item.source for item in bundle.items} == {f"memory:{memories[0].id}"}
        assert all(item.content["memory_segment"] == "pinned" for item in bundle.items)
        # Existing callers still receive all eligible memories for an empty term set.
        fallback = await select_memory_context(db, owner.id, request)
        assert {row["source"] for row in fallback} == {f"memory:{row.id}" for row in memories}
    await engine.dispose()


def test_learning_a_word_named_candidate_does_not_rewrite_the_source():
    assert learner_context_view({'value':'candidate','status':'candidate'}) == {
        'value':'candidate','status':'待核对'}
