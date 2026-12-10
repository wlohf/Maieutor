"""Comprehensive tests for adaptive distillation policy, memory governance, AI observer insights & batch delete APIs."""
from __future__ import annotations

import inspect
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect as sa_inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.claude_provider import ClaudeProvider
from app.ai.gemini_provider import GeminiProvider
from app.ai.model_profile import resolve_profile
from app.ai.openai_provider import OpenAIProvider
from app.ai.protocol_adapters import ResponsesAdapter
from app.auth import get_current_user
from app.database import Base, get_db
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachMetacognitiveInsight, CoachPreference
from app.models.coach_sleep import CoachJournalEntry
from app.models.memory import ConversationSummary, MemoryDeclaration, UserMemory
from app.models.note import Note
from app.models.pomodoro import Pomodoro
from app.models.user import User
from app.routers import agent_memory as agent_memory_router
from app.routers import coach as coach_router
from app.routers import memory as memory_router
from app.services.agent_long_memory_service import CONFIRMED, STAGED, upsert_agent_memory
from app.services.agent_memory_learning_service import run_agent_memory_learning
from app.services.chat_tool_dispatch import build_coach_tool_dispatcher, resolve_turn_tool_capabilities
from app.services.conversation_digest_service import run_conversation_digest
from app.services.distillation_policy_service import (
    execute_distillation_policy_tool,
    get_distillation_policy,
    update_distillation_policy,
)
from app.services.learning_event_service import record_learning_event
from app.services.memory_declaration_service import list_memory_conflicts
from app.services.memory_decision_policy import is_trivial_wording_diff
from app.services.metacognitive_synthesis_service import refresh_metacognitive_insights
from app.services.tool_registry import COACH_READ_TOOLS, coach_tools_for_skill


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "gov.db"))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        u1 = User(username="owner", email="owner@test.local", hashed_password="x", is_active=True)
        u2 = User(username="other", email="other@test.local", hashed_password="x", is_active=True)
        db.add_all([u1, u2])
        await db.flush()
        owner_id, other_id = int(u1.id), int(u2.id)
        await db.commit()

    app = FastAPI()
    app.include_router(memory_router.router, prefix="/api/memory")
    app.include_router(agent_memory_router.router, prefix="/api/agent/memory")
    app.include_router(coach_router.router, prefix="/api/coach")
    active = {"id": owner_id}

    async def override_db():
        async with factory() as session:
            yield session
            await session.commit()

    async def override_user():
        return SimpleNamespace(id=active["id"], username="owner")

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield SimpleNamespace(
            engine=engine,
            factory=factory,
            owner=owner_id,
            other=other_id,
            active=active,
            client=client,
            now=datetime(2026, 12, 11, 2, 0, 0),
        )
    await engine.dispose()


def test_alembic_revision_98_up_and_down_on_sqlite(tmp_path):
    backend = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "mig98.db"
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")
    cfg.attributes["configure_logger"] = False

    command.upgrade(cfg, "20261210_97")
    sync_engine = create_engine(f"sqlite:///{db_path}")
    with sync_engine.connect() as conn:
        assert "distillation_policy_json" not in {c["name"] for c in sa_inspect(conn).get_columns("coach_preferences")}

    command.upgrade(cfg, "20261211_98")
    with sync_engine.connect() as conn:
        assert "distillation_policy_json" in {c["name"] for c in sa_inspect(conn).get_columns("coach_preferences")}
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "20261211_98"

    command.downgrade(cfg, "20261210_97")
    with sync_engine.connect() as conn:
        assert "distillation_policy_json" not in {c["name"] for c in sa_inspect(conn).get_columns("coach_preferences")}
    sync_engine.dispose()


@pytest.mark.asyncio
async def test_distillation_policy_tools_persist_and_respect_resume_guard(env):
    assert "get_distillation_policy" in COACH_READ_TOOLS
    assert "update_distillation_policy" in COACH_READ_TOOLS
    assert COACH_READ_TOOLS["get_distillation_policy"].kind == "read"
    assert COACH_READ_TOOLS["update_distillation_policy"].kind == "policy_direct"

    # Custom skill cannot escalate to policy write.
    custom_tools = coach_tools_for_skill({"id": "custom_x", "source": "custom"})
    assert "get_distillation_policy" in custom_tools
    assert "update_distillation_policy" not in custom_tools

    # Resume mode forbids side-effect policy writes.
    dummy_provider = SimpleNamespace(codec=None, supports_tool_calling=lambda: False, api_protocol="chat_completions", model="x")
    caps = resolve_turn_tool_capabilities(
        provider=dummy_provider,
        selected_skill=None,
        search_settings={"coach_web_search_enabled": False},
        request_web_search_enabled=False,
        resume_source_turn_id="turn_prev",
        resume_context_prompt=None,
        system_prompt="base",
    )
    assert "get_distillation_policy" in caps.enabled_tools
    assert "update_distillation_policy" not in caps.enabled_tools

    # Default read -> update -> read roundtrip via tool executor.
    initial = await execute_distillation_policy_tool(env.owner, "get_distillation_policy", {}, sessionmaker=env.factory)
    assert initial["ok"] is True
    assert initial["policy"]["detail_level"] == "balanced"
    assert initial["policy"]["daily_decision_cap"] == 3

    updated = await execute_distillation_policy_tool(
        env.owner,
        "update_distillation_policy",
        {
            "detail_level": "detailed",
            "digest_guidance": "保留关键推导步骤与反例",
            "insight_guidance": "重点关注跨章节概念混淆",
            "daily_decision_cap": 2,
            "reason": "用户反馈摘要太简略且需决策偏多",
        },
        sessionmaker=env.factory,
    )
    assert updated["ok"] is True
    assert set(updated["changed_fields"]) == {"detail_level", "digest_guidance", "insight_guidance", "daily_decision_cap"}

    async with env.factory() as db:
        stored = await get_distillation_policy(db, env.owner)
        assert stored["detail_level"] == "detailed"
        assert stored["digest_guidance"] == "保留关键推导步骤与反例"
        assert stored["insight_guidance"] == "重点关注跨章节概念混淆"
        assert stored["daily_decision_cap"] == 2
        assert "太简略" in stored["last_reason"]

    # Public preferences endpoint must not expose distillation_policy_json form fields.
    pref_resp = await env.client.get("/api/coach/preferences")
    assert pref_resp.status_code == 200
    assert "distillation_policy_json" not in pref_resp.json()


@pytest.mark.asyncio
async def test_telemetry_stopped_noisy_notes_filtered_and_conflicts_double_guarded(env):
    async with env.factory() as db:
        empty_note = Note(user_id=env.owner, title="新笔记", content="   ")
        test_note = Note(user_id=env.owner, title="测试笔记", content="这是一条随便测试的内容测试测试")
        real_note = Note(user_id=env.owner, title="上下文工程核心机制", content="滑动窗口裁剪与前缀缓存设计细节总结，包含工程权衡与失败案例。")
        db.add_all([empty_note, test_note, real_note])
        await db.flush()
        await record_learning_event(db, env.owner, "ai.question.asked", source="chat")
        await record_learning_event(db, env.owner, "coach.nudge.created", source="coach")
        await record_learning_event(db, env.owner, "note.created", source="note", note_id=empty_note.id, payload={"title": empty_note.title})
        await record_learning_event(db, env.owner, "note.created", source="note", note_id=test_note.id, payload={"title": test_note.title})
        await record_learning_event(db, env.owner, "note.created", source="note", note_id=real_note.id, payload={"title": real_note.title})
        await db.commit()

    async with env.factory() as db:
        res = await run_agent_memory_learning(db, env.owner)
        await db.commit()
        assert res["auto_confirmed_count"] == 0
        assert res["staged_count"] == 1
        rows = (await db.scalars(select(UserMemory).where(UserMemory.user_id == env.owner))).all()
        keys = {r.memory_key for r in rows}
        assert "agent_recent_learning_activity" not in keys
        assert "agent_dominant_learning_category" not in keys
        assert "agent_time_investment_pattern" not in keys
        staged = [r for r in rows if r.review_status == STAGED]
        assert len(staged) == 1
        assert "上下文工程核心机制" in staged[0].memory_value

    # Even if legacy telemetry conflict rows already exist in DB, list_memory_conflicts filters them out.
    async with env.factory() as db:
        await upsert_agent_memory(
            db, env.owner, memory_key="agent_dominant_learning_category",
            memory_value="近期学习行为以 interaction 类为主（10/14）。",
            category="pattern", review_status=CONFIRMED, status="active",
            source_type="learning_event_aggregate", source_id="events:1-14:category",
        )
        await upsert_agent_memory(
            db, env.owner, memory_key="agent_dominant_learning_category",
            memory_value="近期学习行为以 review 类为主（16/17）。",
            category="pattern", review_status=CONFIRMED, status="active",
            source_type="learning_event_aggregate", source_id="events:15-31:category",
        )
        await db.commit()
        conflicts = await list_memory_conflicts(db, user_id=env.owner)
        assert not any(c["fact_key"] == "agent_dominant_learning_category" for c in conflicts)


@pytest.mark.asyncio
async def test_trivial_wording_conflict_auto_updates_while_real_conflict_stages(env):
    assert is_trivial_wording_diff("开始学习第二章（上下文工程）知识点", "开始学习第二章（上下文工程）的知识点") is True
    assert is_trivial_wording_diff("开始学习第二章知识点", "开始学习第三章知识点") is False
    assert is_trivial_wording_diff("喜欢先看例子", "不喜欢先看例子") is False

    async with env.factory() as db:
        conv = ChatConversation(user_id=env.owner, title="学习", study_mode="coach")
        db.add(conv)
        await db.flush()
        u_msgs = []
        for idx, text_msg in enumerate([
            "我开始学习第二章（上下文工程）的知识点，记住进度",
            "我想系统学一下",
            "顺便也觉得概率题容易错",
            "今天重点看窗口裁剪",
        ], start=1):
            um = ChatMessage(conversation_id=conv.id, role="user", content=text_msg, status="completed")
            am = ChatMessage(conversation_id=conv.id, role="assistant", content=f"收到{idx}", status="completed")
            db.add_all([um, am])
            u_msgs.append(um)
        await db.flush()
        # Seed existing confirmed memory differing only by a single "的"
        await upsert_agent_memory(
            db, env.owner, memory_key="current_learning_chapter",
            memory_value="开始学习第二章（上下文工程）知识点",
            category="goal", review_status=CONFIRMED, status="active",
            source_type="auto_policy", source_id="seed:1",
        )
        await db.commit()
        conv_id = conv.id
        first_uid = u_msgs[0].id

    # Digest returns a 10,000-char summary + 1 trivial wording update + 4 staged candidates (to verify daily_cap=2).
    long_summary = "核心推导与案例细节。" * 1050  # 10,500 chars > 8000
    captured_prompts: list[str] = []

    class MockProvider:
        model = "mock-digest"
        max_output_tokens = 16384
        model_profile = resolve_profile("", "mock", user={"context_window": 64000})

        async def chat(self, messages, system_prompt=None, temperature=0.0):
            captured_prompts.append(messages[0]["content"])
            return json.dumps({
                "title": "第二章上下文工程",
                "summary": long_summary,
                "key_points": ["窗口裁剪"],
                "memory_candidates": [
                    {
                        "key": "current_learning_chapter",
                        "value": "开始学习第二章（上下文工程）的知识点",
                        "category": "goal",
                        "kind": "stated",
                        "importance": "high",
                        "sensitive": False,
                        "evidence_message_ids": [first_uid],
                        "evidence_text": "开始学习第二章（上下文工程）的知识点",
                    },
                    {"key": "inferred_1", "value": "可能偏好拆解练习", "category": "style", "kind": "inferred", "importance": "low", "sensitive": False, "evidence_message_ids": [first_uid], "evidence_text": "系统学"},
                    {"key": "inferred_2", "value": "可能想强化例题", "category": "style", "kind": "inferred", "importance": "low", "sensitive": False, "evidence_message_ids": [first_uid], "evidence_text": "系统学"},
                    {"key": "inferred_3", "value": "可能想加练变式题", "category": "style", "kind": "inferred", "importance": "low", "sensitive": False, "evidence_message_ids": [first_uid], "evidence_text": "系统学"},
                    {"key": "inferred_4", "value": "可能想晚间复盘", "category": "style", "kind": "inferred", "importance": "low", "sensitive": False, "evidence_message_ids": [first_uid], "evidence_text": "系统学"},
                ],
            }, ensure_ascii=False)

    async def fake_create_provider(**kwargs):
        return MockProvider()

    from app.ai.factory import AIProviderFactory
    orig_create = AIProviderFactory.create_provider
    AIProviderFactory.create_provider = staticmethod(fake_create_provider)
    try:
        async with env.factory() as db:
            await update_distillation_policy(
                db, env.owner,
                {"detail_level": "detailed", "digest_guidance": "保留代码与公式细节", "daily_decision_cap": 2, "reason": "test"},
            )
            await db.commit()
        async with env.factory() as db:
            out = await run_conversation_digest(db, env.owner, conv_id)
            assert out["status"] == "digested"
            await db.commit()
    finally:
        AIProviderFactory.create_provider = orig_create

    assert captured_prompts and "详尽模式" in captured_prompts[0] and "保留代码与公式细节" in captured_prompts[0]
    async with env.factory() as db:
        summary_row = await db.scalar(select(ConversationSummary).where(ConversationSummary.conversation_id == conv_id))
        assert len(summary_row.summary) == len(long_summary)  # Zero hard truncation!
        conflicts = await list_memory_conflicts(db, user_id=env.owner)
        assert conflicts == []  # Near-synonym "的" diff did NOT create a conflict card!
        staged = (await db.scalars(select(UserMemory).where(
            UserMemory.user_id == env.owner, UserMemory.review_status == STAGED,
        ))).all()
        assert len(staged) == 2  # Strictly respected daily_decision_cap = 2!


def test_all_real_ai_providers_accept_optional_max_tokens():
    for cls in (OpenAIProvider, ResponsesAdapter, ClaudeProvider, GeminiProvider):
        sig = inspect.signature(cls.chat)
        assert "max_tokens" in sig.parameters, f"{cls.__name__}.chat missing max_tokens"
        assert sig.parameters["max_tokens"].default is None


@pytest.mark.asyncio
async def test_rhythm_mismatch_handles_40m_and_early_done_and_ai_observer_releases_db(env):
    async with env.factory() as db:
        # Replicate user_id=2's real pomodoro profile: 2x25m done, 3x40m done, 1x40m early_done, 2x45m interrupted, 1x45m early_done
        specs = [
            (25, True, None), (25, True, None),
            (40, True, None), (40, True, None), (40, True, None), (40, False, "early_done"),
            (45, False, "interrupted"), (45, False, "interrupted"), (45, False, "early_done"),
        ]
        for idx, (planned, completed, stop_reason) in enumerate(specs):
            start = env.now - timedelta(days=idx + 1, hours=2)
            db.add(Pomodoro(
                user_id=env.owner, planned_duration=planned, duration=planned, actual_duration=planned - 5 if not completed else planned,
                completed=completed, stop_reason=stop_reason, record_origin="recorded",
                started_at=start, ended_at=start + timedelta(minutes=planned),
            ))
        conv = ChatConversation(user_id=env.owner, title="上下文工程复盘", study_mode="coach")
        db.add(conv)
        await db.flush()
        cs = ConversationSummary(
            user_id=env.owner, conversation_id=conv.id,
            summary="讨论了窗口裁剪与状态交接，用户倾向于提前压缩留余量。",
            confusions=json.dumps(["不确定什么时候该用结构化交接替代压缩"], ensure_ascii=False),
            misconceptions=json.dumps(["低容错排障时过早压缩可能丢失一手报错栈"], ensure_ascii=False),
            updated_at=env.now - timedelta(days=1),
        )
        mem = UserMemory(
            user_id=env.owner, memory_key="context_compression_habit",
            memory_value="面对长对话容易提前压缩，忽略结构化交接方案",
            category="weakness", confidence=0.85, status="active", review_status=CONFIRMED,
            source_type="auto_policy", last_seen_at=env.now - timedelta(days=1),
        )
        db.add_all([cs, mem])
        await update_distillation_policy(
            db, env.owner,
            {"detail_level": "detailed", "insight_guidance": "多结合排障与专注时长分析", "reason": "用户反馈想更深入"},
        )
        await db.commit()
        summary_id = cs.id
        mem_id = mem.id

    long_obs = "跨对话与长期记忆显示，你在低容错排障和长对话场景里容易因为上下文焦虑而过早压缩，从而损失一手报错栈。" * 15
    long_q = "下一次遇到长对话压力时，你愿意怎样先区分“需要保留一手现场”与“可以结构化交接重置”的边界？" * 4
    in_tx_during_llm: list[bool] = []
    prompts_seen: list[str] = []

    class ObserverProvider:
        max_output_tokens = 4096

        async def chat(self, messages, system_prompt=None, temperature=0.2, max_tokens=None):
            in_tx_during_llm.append(active_db_ref[0].in_transaction())
            prompts_seen.append(system_prompt or "")
            return json.dumps({
                "insights": [
                    {
                        "topic_key": "context_compression_boundary",
                        "pattern_label": "策略校准",
                        "title": "提前压缩与保留一手报错栈的张力",
                        "observation": long_obs,
                        "reflection_question": long_q,
                        "quick_replies": ["想设定压缩触发条件", "先试一次结构化交接"],
                        "evidence_ids": [f"summary:{summary_id}", f"memory:{mem_id}", "fake:99999"],
                        "severity": "gentle",
                    },
                    {
                        "topic_key": "ungrounded_should_drop",
                        "pattern_label": "无证据",
                        "title": "应该被丢弃",
                        "observation": "没有有效证据ID",
                        "reflection_question": "应该被丢弃吗？",
                        "evidence_ids": ["nonexistent:1"],
                    },
                ]
            }, ensure_ascii=False)

    active_db_ref = []
    async with env.factory() as db:
        active_db_ref.append(db)
        res = await refresh_metacognitive_insights(
            db, env.owner, now=env.now, provider=ObserverProvider(),
            release_db_during_llm=True, manual=True,
        )
        await db.commit()

    assert in_tx_during_llm == [False]  # Zero DB transaction held during LLM call!
    assert prompts_seen and "深入模式" in prompts_seen[0] and "多结合排障与专注时长分析" in prompts_seen[0]
    patterns = {item["pattern_type"] for item in res["items"]}
    assert "rhythm_mismatch" in patterns
    assert "ai_observer" in patterns
    ai_item = next(i for i in res["items"] if i["pattern_type"] == "ai_observer")
    assert ai_item["observation"] == long_obs  # Zero hard truncation!
    assert ai_item["reflection_question"] == long_q
    assert len(ai_item["evidence_refs"]) == 2  # Fabricated evidence ID dropped; 2 verified refs kept!

    # Repeated refresh deduplicates and does not spam duplicates.
    async with env.factory() as db:
        active_db_ref[0] = db
        second = await refresh_metacognitive_insights(
            db, env.owner, now=env.now + timedelta(minutes=5), provider=ObserverProvider(),
            release_db_during_llm=True, manual=True,
        )
        await db.commit()
    assert second["created"] == 0


@pytest.mark.asyncio
async def test_batch_and_single_delete_apis_enforce_ownership(env):
    async with env.factory() as db:
        m1 = UserMemory(user_id=env.owner, memory_key="k1", memory_value="v1", category="goal", status="active", review_status=CONFIRMED)
        m2 = UserMemory(user_id=env.owner, memory_key="k2", memory_value="v2", category="style", status="staged", review_status=STAGED)
        m_other = UserMemory(user_id=env.other, memory_key="k3", memory_value="v3", category="goal", status="active", review_status=CONFIRMED)
        i1 = CoachMetacognitiveInsight(
            id="ins_owner_1", user_id=env.owner, pattern_type="ai_observer", pattern_label="观察",
            severity="gentle", title="t1", observation="o1", reflection_question="q1",
            quick_replies=[], evidence_refs=[], delivery_mode="silent_board", status="pending",
            fingerprint="fp1", created_at=env.now, updated_at=env.now,
        )
        i2 = CoachMetacognitiveInsight(
            id="ins_owner_2", user_id=env.owner, pattern_type="ai_observer", pattern_label="观察",
            severity="gentle", title="t2", observation="o2", reflection_question="q2",
            quick_replies=[], evidence_refs=[], delivery_mode="silent_board", status="pending",
            fingerprint="fp2", created_at=env.now, updated_at=env.now,
        )
        i_other = CoachMetacognitiveInsight(
            id="ins_other_1", user_id=env.other, pattern_type="ai_observer", pattern_label="观察",
            severity="gentle", title="t3", observation="o3", reflection_question="q3",
            quick_replies=[], evidence_refs=[], delivery_mode="silent_board", status="pending",
            fingerprint="fp3", created_at=env.now, updated_at=env.now,
        )
        j1 = CoachJournalEntry(user_id=env.owner, local_date=date(2026, 12, 9), body="手记1", mode="template", evidence_refs=[])
        j2 = CoachJournalEntry(user_id=env.owner, local_date=date(2026, 12, 10), body="手记2", mode="template", evidence_refs=[])
        j_other = CoachJournalEntry(user_id=env.other, local_date=date(2026, 12, 10), body="他人手记", mode="template", evidence_refs=[])
        db.add_all([m1, m2, m_other, i1, i2, i_other, j1, j2, j_other])
        await db.commit()
        m1_id, m2_id, m_other_id = m1.id, m2.id, m_other.id
        j1_id, j2_id, j_other_id = j1.id, j2.id, j_other.id

    # Batch delete memories (attempting to include other user's ID)
    resp = await env.client.post("/api/memory/memories/batch-delete", json={"ids": [m1_id, m2_id, m_other_id]})
    assert resp.status_code == 200
    assert set(resp.json()["deleted_ids"]) == {m1_id, m2_id}
    assert resp.json()["deleted_count"] == 2

    # Single delete insight: 404 on other user, 200 on owner
    assert (await env.client.delete("/api/coach/insights/ins_other_1")).status_code == 404
    assert (await env.client.delete("/api/coach/insights/ins_owner_1")).status_code == 200

    # Batch delete insights
    iresp = await env.client.post("/api/coach/insights/batch-delete", json={"ids": ["ins_owner_2", "ins_other_1"]})
    assert iresp.status_code == 200
    assert iresp.json()["deleted_ids"] == ["ins_owner_2"]

    # Batch delete journals
    jresp = await env.client.post("/api/coach/journal/batch-delete", json={"ids": [j1_id, j2_id, j_other_id]})
    assert jresp.status_code == 200
    assert set(jresp.json()["deleted_ids"]) == {j1_id, j2_id}

    # Other user's data remains untouched
    async with env.factory() as db:
        assert await db.get(UserMemory, m_other_id) is not None
        assert await db.get(CoachMetacognitiveInsight, "ins_other_1") is not None
        assert await db.get(CoachJournalEntry, j_other_id) is not None
