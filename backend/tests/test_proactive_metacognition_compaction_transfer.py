"""Contract and safety acceptance: silent radar, reversible memory and transfer."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.auth import get_current_user
from app.database import Base, get_db
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachMetacognitiveInsight, CoachNudge, CoachPreference
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.goal import Goal, Task
from app.models.learner_model import UserConceptState
from app.models.material import Chapter, Material
from app.models.memory import MemoryCompactionProposal, UserMemory
from app.models.note import Note
from app.models.outcome import OutcomeRetest
from app.models.pomodoro import Pomodoro
from app.models.progress import OutputEvaluation
from app.models.question import ReviewSchedule
from app.models.user import User
from app.routers.coach import router as coach_router
from app.routers.memory import router as memory_router
from app.services.coach_action_service import silent_prep_context
from app.services.coach_preference_service import update_coach_preferences
from app.services.cross_domain_transfer_service import find_cross_domain_transfer_bridges
from app.services.memory_compaction_service import memory_snapshot, scan_memory_compaction
from app.services.metacognitive_synthesis_service import (
    grow_conversation_context, refresh_metacognitive_insights, respond_to_insight,
    run_due_silent_reflections,
)
from app.utils.utc import utc_now_db


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'radar.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        users = [User(username=name, email=f"{name}@example.test", hashed_password="x")
                 for name in ("learner", "other")]
        db.add_all(users)
        await db.flush()
        owners = [u.id for u in users]
        await db.commit()
    application = FastAPI()
    application.include_router(coach_router, prefix="/api/coach")
    application.include_router(memory_router, prefix="/api/memory")
    application.state.user_id = owners[0]

    async def database():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def user():
        return SimpleNamespace(id=application.state.user_id)

    application.dependency_overrides[get_db] = database
    application.dependency_overrides[get_current_user] = user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test") as client:
        yield SimpleNamespace(factory=factory, owner=owners[0], other=owners[1],
                              app=application, client=client, now=utc_now_db().replace(microsecond=0))
    await engine.dispose()


async def memories(env, *, locked=False, values=None):
    async with env.factory() as db:
        now = env.now - timedelta(days=4)
        values = values or ["KV Cache 保存已有 K/V，避免重复计算。", "KV Cache 保存已有K/V，避免重复计算"]
        rows = [
            UserMemory(
                user_id=env.owner, memory_key="kv_cache", memory_value=value,
                category="weakness", confidence=0.8 + i * 0.02,
                is_locked=1 if locked else 0, status="active", review_status="confirmed",
                evidence=json.dumps([{"message_id": i + 1}, {"shared": True}]),
                memory_kind="inferred", importance="high", confirmed_by="user",
                created_at=now - timedelta(seconds=i), updated_at=now,
                last_seen_at=now, last_recalled_at=now, recall_count=i + 3,
                source_type="user", source_id=f"source-{i}",
            ) for i, value in enumerate(values)
        ]
        db.add_all(rows)
        await db.flush()
        result = [memory_snapshot(r) for r in rows]
        await db.commit()
        return result


async def passive_data(env, *, now=None, owner=None):
    now, owner = now or env.now, owner or env.owner
    async with env.factory() as db:
        db.add_all([Note(user_id=owner, title=f"笔记{i}", content="真实阅读记录",
                         created_at=now - timedelta(hours=12), updated_at=now - timedelta(hours=12))
                    for i in range(5)])
        existing_reviews = len((await db.scalars(select(ReviewSchedule.id).where(ReviewSchedule.user_id == owner))).all())
        db.add_all([ReviewSchedule(user_id=owner, item_type="chapter", item_id=existing_reviews + i + 1,
                                   status="skipped", scheduled_date=now - timedelta(days=1),
                                   created_at=now - timedelta(days=1), completed_at=now - timedelta(hours=1))
                    for i in range(2)])
        await db.commit()


async def retest_data(env, *, passed=False, count=1, delay_hours=72, assisted=True):
    result = []
    async with env.factory() as db:
        goal = Goal(user_id=env.owner, title="掌握缓存", status="active")
        db.add(goal)
        await db.flush()
        for i in range(count):
            task = Task(goal_id=goal.id, title=f"独立解释{i}", status="pending")
            db.add(task)
            await db.flush()
            evaluation = OutputEvaluation(
                user_id=env.owner, task_id=task.id, score=100 if assisted else 0,
                passed=assisted, output_text="原始回答", grounding="answer_key",
                assessment_meta={"hint_exposure": "assisted" if assisted else "none"},
                created_at=env.now - timedelta(hours=delay_hours + 12),
            )
            db.add(evaluation)
            await db.flush()
            retest = OutcomeRetest(
                user_id=env.owner, goal_id=goal.id, task_id=task.id,
                evaluation_id=evaluation.id, due_date=env.now.date(), mode="variant",
                status="passed" if passed else "failed", answer_without_hints=True,
                response_score=100 if passed else 0, evidence_quality="answer_key",
                evidence_kind="objective_exam", response_text="独立回答",
                completed_at=env.now - timedelta(hours=12), created_at=env.now - timedelta(days=2),
                source_ref={},
            )
            db.add(retest)
            await db.flush()
            result.append((evaluation.id, retest.id))
        await db.commit()
    return result


async def transfer_data(env, *, learned=True, foreign=False):
    owner = env.other if foreign else env.owner
    async with env.factory() as db:
        old = Concept(
            user_id=owner, name="突触可塑性", name_normalized="突触可塑性",
            description="连接强度会随局部神经活动变化", domain_tag="生物学",
            structural_archetype="weight_adaptation",
            mechanism_abstract="多路输入按连接强度汇聚，并根据反馈动态调整权重",
            created_at=env.now - timedelta(days=20),
        )
        new = Concept(
            user_id=env.owner, name="神经网络权重更新", name_normalized="神经网络权重更新",
            description="反向传播利用全局损失梯度更新权重", domain_tag="计算机",
            structural_archetype="weight_adaptation",
            mechanism_abstract="多路输入按连接强度汇聚，并根据反馈动态调整权重",
            created_at=env.now - timedelta(hours=1),
        )
        db.add_all([old, new])
        await db.flush()
        if learned:
            db.add(UserConceptState(
                user_id=owner, concept_id=old.id, mastery_estimate=85, confidence=0.9,
                correct_count=3, attempt_count=3, hint_count=0, model_version="test",
                last_evidence_at=env.now - timedelta(days=15),
            ))
        material = Material(user_id=owner, title="神经科学导论", file_type="md", content="真实旧资料")
        db.add(material)
        await db.flush()
        chapter = Chapter(material_id=material.id, title="第3章", order_index=3)
        db.add(chapter)
        await db.flush()
        db.add(ConceptLink(user_id=owner, concept_id=old.id, target_type="chapter", target_id=chapter.id))
        await db.commit()
        return old.id, new.id


def test_revision_93_up_and_down_on_empty_sqlite(tmp_path):
    """Exercise the actual migration chain, not metadata.create_all + stamp."""
    backend = Path(__file__).resolve().parents[1]
    path = tmp_path / "migration.db"
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{path}")
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "20261209_92")
    # Check preservation and server defaults for existing preference rows too.
    sync_engine = create_engine(f"sqlite:///{path}")
    with sync_engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email, hashed_password) VALUES (1, 'migration', 'm@test', 'x')"))
        conn.execute(text("INSERT INTO coach_preferences (user_id, enabled, proactive_enabled, desktop_notifications_enabled, max_nudges_per_day, min_minutes_between_nudges, allowed_channels, disabled_skill_ids, proactive_failure_count) VALUES (1, 1, 0, 0, 3, 60, '[]', '[]', 0)"))
    command.upgrade(cfg, "20261209_93")
    with sync_engine.connect() as conn:
        inspector = inspect(conn)
        assert {"memory_compaction_proposals", "coach_metacognitive_insights"} <= set(inspector.get_table_names())
        assert {"domain_tag", "structural_archetype", "mechanism_abstract"} <= {c["name"] for c in inspector.get_columns("concepts")}
        flags = conn.execute(text("SELECT silent_reflection_enabled, memory_compaction_mode, cross_domain_transfer_enabled FROM coach_preferences WHERE user_id=1")).one()
        assert tuple(flags) == (1, "semi_auto", 1)
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "20261209_93"
    command.downgrade(cfg, "20261209_92")
    with sync_engine.connect() as conn:
        assert "memory_compaction_proposals" not in inspect(conn).get_table_names()
        assert "silent_reflection_enabled" not in {c["name"] for c in inspect(conn).get_columns("coach_preferences")}
        assert conn.scalar(text("SELECT username FROM users WHERE id=1")) == "migration"
    command.upgrade(cfg, "head")
    sync_engine.dispose()


@pytest.mark.asyncio
async def test_preferences_contract_readonly_and_validation(env):
    response = await env.client.get("/api/coach/preferences")
    assert response.status_code == 200
    prefs = response.json()
    assert prefs["silent_reflection_enabled"] is True
    assert prefs["memory_compaction_mode"] == "semi_auto"
    assert prefs["cross_domain_transfer_enabled"] is True
    assert prefs["last_awakened_at"] is None
    response = await env.client.put("/api/coach/preferences", json={
        "silent_reflection_enabled": False, "memory_compaction_mode": "manual",
        "cross_domain_transfer_enabled": False, "last_awakened_at": "2001-01-01T00:00:00Z",
    })
    assert response.status_code == 200
    assert response.json()["memory_compaction_mode"] == "manual"
    assert response.json()["last_awakened_at"] is None
    assert (await env.client.put("/api/coach/preferences", json={"memory_compaction_mode": "invalid"})).status_code == 422
    assert (await env.client.put("/api/coach/preferences", json={"silent_reflection_enabled": None})).status_code == 422


@pytest.mark.asyncio
async def test_locked_and_telemetry_are_never_scanned(env):
    before = await memories(env, locked=True)
    async with env.factory() as db:
        db.add_all([UserMemory(user_id=env.owner, memory_key=f"__telemetry_{i}",
                               memory_value="同一个内部状态", confidence=0.9) for i in range(2)])
        await db.commit()
    response = (await env.client.post("/api/memory/compaction/scan")).json()
    assert response["scanned_memories"] == 0
    assert response["auto_merged_groups"] == 0
    async with env.factory() as db:
        rows = (await db.scalars(select(UserMemory).where(UserMemory.id.in_([s["id"] for s in before])).order_by(UserMemory.id))).all()
        assert [memory_snapshot(r) for r in rows] == before


@pytest.mark.asyncio
async def test_auto_merge_evidence_soft_archive_and_exact_http_undo(env):
    before = await memories(env)
    response = await env.client.post("/api/memory/compaction/scan")
    assert response.status_code == 200
    data = response.json()
    assert data["auto_merged_groups"] == 1 and data["reduced_entries"] == 1
    assert data["last_scanned_at"]
    history = data["history"][0]
    group = history["merge_group_id"]
    assert history["auto_applied"] is True
    async with env.factory() as db:
        rows = (await db.scalars(select(UserMemory).where(UserMemory.user_id == env.owner).order_by(UserMemory.id))).all()
        assert len(rows) == 2 and rows[1].status == "merged" and rows[1].merged_into_id == rows[0].id
        assert {json.dumps(e, sort_keys=True) for e in json.loads(rows[0].evidence)} == {
            json.dumps(e, sort_keys=True) for s in before for e in json.loads(s["evidence"])
        }
        proposal = await db.scalar(select(MemoryCompactionProposal))
        assert proposal.snapshot_before["memories"] == before
    response = await env.client.post(f"/api/memory/compaction/{group}/undo")
    assert response.status_code == 200 and response.json()["restored_ids"] == [s["id"] for s in before]
    async with env.factory() as db:
        rows = (await db.scalars(select(UserMemory).where(UserMemory.user_id == env.owner).order_by(UserMemory.id))).all()
        assert [memory_snapshot(r) for r in rows] == before
    assert (await env.client.get("/api/memory/compaction/proposals")).json()["history"][0]["reverted"]
    # Repeated scans do not reapply a decision that was explicitly undone.
    assert (await env.client.post("/api/memory/compaction/scan")).json()["auto_merged_groups"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["manual", "off"])
async def test_manual_preview_modes_and_single_proposal_apply(env, mode):
    await memories(env)
    await env.client.put("/api/coach/preferences", json={"memory_compaction_mode": mode})
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 0 and len(data["proposals"]) == 1
    proposal_id = data["proposals"][0]["id"]
    response = await env.client.post("/api/memory/compaction/apply", json={"proposal_id": proposal_id})
    assert response.status_code == 200 and response.json()["applied_count"] == 1
    response = await env.client.post("/api/memory/compaction/apply", json={"proposal_ids": [proposal_id]})
    assert response.json()["applied_count"] == 0


@pytest.mark.asyncio
async def test_enrich_and_conflicts_require_review(env):
    await memories(env, values=["KV Cache 保存历史键值以便下一轮复用", "KV Cache 保存历史键值以便下一轮复用，减少重复计算"])
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 1
    async with env.factory() as db:
        assert (await db.scalar(select(MemoryCompactionProposal))).compaction_type == "enrich"
    # Same topic with conflicting numbers: preview only, never silently choose.
    async with env.factory() as db:
        db.add_all([UserMemory(user_id=env.owner, memory_key="study_duration",
                               memory_value=f"当前每天学习目标为 {n} 分钟，优先安排到早上",
                               category="preference", confidence=0.9) for n in (30, 60)])
        await db.commit()
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 0
    assert len(data["proposals"]) == 1
    assert "30" in data["proposals"][0]["proposed_value"] and "60" in data["proposals"][0]["proposed_value"]


@pytest.mark.asyncio
async def test_pending_apply_rechecks_lock_and_undo_preserves_later_edits(env):
    before = await memories(env)
    data = (await env.client.post("/api/memory/compaction/scan", json={"apply_safe_auto": False})).json()
    proposal_id = data["proposals"][0]["id"]
    async with env.factory() as db:
        source = await db.get(UserMemory, before[1]["id"])
        source.is_locked = 1
        await db.commit()
    assert (await env.client.post("/api/memory/compaction/apply", json={"proposal_ids": [proposal_id]})).status_code == 409
    async with env.factory() as db:
        source = await db.get(UserMemory, before[1]["id"])
        source.is_locked = 0
        await db.commit()
    # Rescan because the lock mutation changed the timestamp.
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["history"]
    group = data["history"][0]["merge_group_id"]
    async with env.factory() as db:
        target = await db.get(UserMemory, before[0]["id"])
        target.memory_value = "用户在合并后亲自更正"
        await db.commit()
    assert (await env.client.post(f"/api/memory/compaction/{group}/undo")).status_code == 409
    async with env.factory() as db:
        assert (await db.get(UserMemory, before[0]["id"])).memory_value == "用户在合并后亲自更正"


@pytest.mark.asyncio
async def test_evolve_is_pending_and_apply_dismiss_work(env):
    links = await retest_data(env, passed=True)
    async with env.factory() as db:
        for i in range(2):
            db.add(UserMemory(user_id=env.owner, memory_key=f"weakness_{i}",
                              memory_value=f"缓存判断的薄弱环节{i}", category="weakness",
                              confidence=0.9, evidence=json.dumps([{"retest_id": links[0][1]}])))
        await db.commit()
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    evolve = [p for p in data["proposals"] if p["compaction_type"] == "evolve"]
    assert len(evolve) == 2 and not any(p["auto_applied"] for p in evolve)
    response = await env.client.post("/api/memory/compaction/apply", json={"proposal_ids": [evolve[0]["id"]]})
    assert response.status_code == 200
    response = await env.client.post(f"/api/memory/compaction/{evolve[1]['id']}/dismiss")
    assert response.json()["status"] == "dismissed"
    async with env.factory() as db:
        assert (await db.get(UserMemory, evolve[0]["target_memory_id"])).category == "progress"


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", [12, 24, 47])
async def test_evolution_rejects_early_retest(env, delay):
    links = await retest_data(env, passed=True, delay_hours=delay)
    async with env.factory() as db:
        db.add(UserMemory(user_id=env.owner, memory_key="weakness", memory_value="缓存薄弱点",
                          category="weakness", evidence=json.dumps([{"retest_id": links[0][1]}])))
        await db.commit()
    assert not (await env.client.post("/api/memory/compaction/scan")).json()["proposals"]


@pytest.mark.asyncio
async def test_passive_input_insight_is_evidenced_objective_and_quiet(env):
    await passive_data(env)
    response = await env.client.post("/api/coach/insights/refresh")
    assert response.status_code == 200
    data = response.json()
    assert data["created"] == 1
    item = data["items"][0]
    assert item["pattern_type"] == "passive_input_illusion"
    assert "5 条笔记" in item["observation"] and "2 次跳过" in item["observation"]
    assert item["reflection_question"].count("？") == 1
    assert 2 <= len(item["quick_replies"]) <= 3 and all(len(s) <= 14 for s in item["quick_replies"])
    assert {r["type"] for r in item["evidence_refs"]} >= {"note", "review"}
    assert item["delivery_mode"] == "silent_board"
    assert not any(word in item["observation"] for word in ("你拖延", "你焦虑", "你不自律"))
    async with env.factory() as db:
        assert "5 条笔记" in await silent_prep_context(db, env.owner)
    assert (await env.client.post("/api/coach/insights/refresh")).json()["created"] == 0


@pytest.mark.asyncio
async def test_hint_dependency_requires_linked_independent_48h_failures(env):
    await retest_data(env, count=2)
    async with env.factory() as db:
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        assert data["created"] == 1
        item = data["items"][0]
        assert item["pattern_type"] == "hint_dependency"
        assert "2 次" in item["observation"]
        assert {r["type"] for r in item["evidence_refs"]} == {"evaluation", "retest"}


@pytest.mark.asyncio
async def test_rhythm_mismatch_uses_finished_real_records(env):
    async with env.factory() as db:
        for i in range(3):
            for length, complete in ((25, True), (50, False)):
                start = env.now - timedelta(days=i + 1)
                db.add(Pomodoro(
                    user_id=env.owner, planned_duration=length, duration=length,
                    completed=complete, started_at=start, ended_at=start + timedelta(minutes=length),
                    stop_reason=None if complete else "interrupted", record_origin="recorded",
                ))
        # A still-running timer and a simulation cannot increase abandonment.
        db.add(Pomodoro(user_id=env.owner, duration=50, planned_duration=50, completed=False,
                        started_at=env.now - timedelta(minutes=10), record_origin="recorded"))
        db.add(Pomodoro(user_id=env.owner, duration=50, planned_duration=50, completed=False,
                        started_at=env.now - timedelta(days=1), ended_at=env.now,
                        stop_reason="interrupted", record_origin="simulation"))
        await db.flush()
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = next(i for i in data["items"] if i["pattern_type"] == "rhythm_mismatch")
        assert "0/3" in item["observation"] and "3/3" in item["observation"]
        assert len(item["evidence_refs"]) == 6


@pytest.mark.asyncio
async def test_healthy_or_insufficient_data_does_not_invent_blindspot(env):
    data = (await env.client.post("/api/coach/insights/refresh")).json()
    assert data["created"] == 0 and data["items"] == [] and data["no_blindspot_message"]
    async with env.factory() as db:
        db.add(Note(user_id=env.owner, title="一条正常学习记录", content="真实输出"))
        await db.commit()
    data = (await env.client.post("/api/coach/insights/refresh")).json()
    assert data["created"] == 0 and data["no_blindspot_message"]


@pytest.mark.asyncio
async def test_positive_breakthrough_is_not_ignored(env):
    await retest_data(env, passed=True)
    async with env.factory() as db:
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        assert any(i["pattern_type"] == "breakthrough_reinforce" for i in result["items"])


@pytest.mark.asyncio
async def test_discuss_reuses_conversation_and_injects_grow_into_main_chat(env, monkeypatch):
    await passive_data(env)
    item = (await env.client.post("/api/coach/insights/refresh")).json()["items"][0]
    response = await env.client.post(f"/api/coach/insights/{item['id']}/respond",
                                     json={"action": "discuss", "reply_text": "担心没记住"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "discussed" and data["route"] == f"/conversations/{data['conversation_id']}"
    assert data["prefill_message"] == "担心没记住"
    repeated = (await env.client.post(f"/api/coach/insights/{item['id']}/respond", json={"action": "discuss"})).json()
    assert repeated["conversation_id"] == data["conversation_id"]
    async with env.factory() as db:
        rows = (await db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == data["conversation_id"]))).all()
        assert len(rows) == 1 and rows[0].role == "assistant" and item["reflection_question"] in rows[0].content
        context = await grow_conversation_context(db, env.owner, data["conversation_id"])
        assert all(word in context for word in ("Goal", "Reality", "Options", "Will", "habit/preference"))
        assert not await grow_conversation_context(db, env.other, data["conversation_id"])
        from app.routers import chat
        async def rag(*args, **kwargs):
            return "教学"
        monkeypatch.setattr(chat, "_build_system_prompt_with_rag", rag)
        prompt, _, _ = await chat._resolve_materials_and_build_prompt(
            "我想先尝试自己解释", [], data["conversation_id"], db, env.owner,
        )
        assert "GROW" in prompt and "Will" in prompt


@pytest.mark.asyncio
async def test_inaccurate_suppresses_same_pattern_for_14_days(env):
    await passive_data(env)
    async with env.factory() as db:
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        insight_id = data["items"][0]["id"]
        await respond_to_insight(db, env.owner, insight_id, action="inaccurate", now=env.now)
        await db.commit()
    async with env.factory() as db:
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now + timedelta(days=8))
        assert data["created"] == 0
        await db.commit()
    await passive_data(env, now=env.now + timedelta(days=15))
    async with env.factory() as db:
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now + timedelta(days=15))
        assert data["created"] == 1


@pytest.mark.asyncio
async def test_structural_transfer_is_real_user_scoped_and_writes_edge(env):
    old_id, new_id = await transfer_data(env)
    async with env.factory() as db:
        bridges = await find_cross_domain_transfer_bridges(
            db, env.owner, message="我正在学神经网络权重更新", now=env.now,
        )
        assert len(bridges) == 1
        bridge = bridges[0]
        assert bridge["source_concept"] == "突触可塑性" and "神经科学导论" in bridge["source_material_title"]
        assert bridge["shared_mechanism"] and "梯度" in bridge["key_difference"]
        edge = await db.scalar(select(ConceptEdge).where(ConceptEdge.edge_type == "analogous_to"))
        assert (edge.from_concept_id, edge.to_concept_id) == (old_id, new_id)
        assert json.loads(edge.rationale)["key_difference"] == bridge["key_difference"]
        # Repeated discovery is idempotent.
        await find_cross_domain_transfer_bridges(db, env.owner, message="神经网络权重更新", now=env.now)
        assert len((await db.scalars(select(ConceptEdge))).all()) == 1
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        assert data["items"][0]["pattern_type"] == "cross_domain_transfer"
        assert data["items"][0]["transfer_bridge"]["source_domain"] == "生物学"


@pytest.mark.asyncio
@pytest.mark.parametrize("learned,foreign", [(False, False), (True, True)])
async def test_transfer_never_invents_unlearned_or_other_users_old_knowledge(env, learned, foreign):
    await transfer_data(env, learned=learned, foreign=foreign)
    async with env.factory() as db:
        assert not await find_cross_domain_transfer_bridges(db, env.owner, message="神经网络权重更新", now=env.now)
        assert not (await db.scalars(select(ConceptEdge))).all()


@pytest.mark.asyncio
async def test_real_chat_transfer_prompt_and_switch(env, monkeypatch):
    await transfer_data(env)
    from app.routers import chat
    async def rag(*args, **kwargs):
        return "教学"
    monkeypatch.setattr(chat, "_build_system_prompt_with_rag", rag)
    async with env.factory() as db:
        prompt, _, _ = await chat._resolve_materials_and_build_prompt("神经网络权重更新", [], None, db, env.owner)
        assert "【跨学科结构迁移线索（仅限用户真实学过的旧知）】" in prompt
        assert "突触可塑性" in prompt and "神经科学导论" in prompt and "关键差异边界" in prompt
        await update_coach_preferences(db, env.owner, {"cross_domain_transfer_enabled": False})
        prompt, _, _ = await chat._resolve_materials_and_build_prompt("神经网络权重更新", [], None, db, env.owner)
        assert "【跨学科结构迁移线索（仅限用户真实学过的旧知）】" not in prompt


@pytest.mark.asyncio
async def test_quiet_worker_reflects_merges_and_stores_insights(env, monkeypatch):
    await memories(env)
    await passive_data(env)
    async with env.factory() as db:
        await update_coach_preferences(db, env.owner, {
            "proactive_enabled": False, "silent_reflection_enabled": True,
        })
        await db.commit()
    from app.services.agent_runtime_worker import AgentRuntimeWorker
    import app.services.study_brief_prep_service as prep
    import app.services.review_reminders as reminders
    async def noop(*args, **kwargs):
        return {}
    monkeypatch.setattr(prep, "run_due_study_brief_prep_cycle", noop)
    monkeypatch.setattr(reminders, "run_review_reminder_cycle", noop)
    worker = AgentRuntimeWorker(env.factory)
    await worker.run_once(now=env.now)
    async with env.factory() as db:
        pref = await db.get(CoachPreference, env.owner)
        assert pref.last_awakened_at == env.now
        proposal = await db.scalar(select(MemoryCompactionProposal))
        insight = await db.scalar(select(CoachMetacognitiveInsight))
        assert proposal.status == "applied" and proposal.auto_applied is True
        assert insight.delivery_mode == "silent_board"
        assert not (await db.scalars(select(CoachNudge))).all()
    assert (await run_due_silent_reflections(env.factory, now=env.now + timedelta(hours=1)))["awakened"] == 0


@pytest.mark.asyncio
async def test_silent_disabled_and_compaction_off_respected(env):
    await memories(env)
    async with env.factory() as db:
        await update_coach_preferences(db, env.owner, {"silent_reflection_enabled": False})
        await db.commit()
    assert (await run_due_silent_reflections(env.factory, now=env.now))["awakened"] == 0
    async with env.factory() as db:
        await update_coach_preferences(db, env.owner, {
            "silent_reflection_enabled": True, "memory_compaction_mode": "off",
        })
        await db.commit()
    result = await run_due_silent_reflections(env.factory, now=env.now)
    assert result["awakened"] == 1
    async with env.factory() as db:
        assert not (await db.scalars(select(MemoryCompactionProposal))).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["quiet", "dnd", "cap", "allowed"])
async def test_whisper_gate_high_value_only_with_current_preferences(env, case):
    await passive_data(env)
    async with env.factory() as db:
        patch = {"proactivity_level": "medium", "time_zone": "UTC", "min_minutes_between_nudges": 0}
        if case == "quiet":
            patch["proactivity_level"] = "quiet"
        if case == "dnd":
            patch["quiet_hours_start"] = (env.now - timedelta(hours=1)).strftime("%H:%M")
            patch["quiet_hours_end"] = (env.now + timedelta(hours=1)).strftime("%H:%M")
        await update_coach_preferences(db, env.owner, patch)
        if case == "cap":
            for i in range(3):
                db.add(CoachNudge(
                    id=f"cap_{i}", user_id=env.owner, skill_id="test", channel="in_app_nudge",
                    priority="normal", title="已有提醒", body="真实提醒", created_at=env.now,
                ))
        data = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = data["items"][0]
        assert item["severity"] == "high"
        assert item["delivery_mode"] == ("orb_whisper" if case == "allowed" else "silent_board")
        await db.commit()
    if case == "allowed":
        await env.client.put("/api/coach/preferences", json={"proactivity_level": "quiet"})
        data = (await env.client.get("/api/coach/insights")).json()
        assert data["items"][0]["delivery_mode"] == "silent_board"


@pytest.mark.asyncio
async def test_cross_user_mutations_return_404_and_collections_are_scoped(env):
    await memories(env)
    await passive_data(env)
    scan = (await env.client.post("/api/memory/compaction/scan", json={"apply_safe_auto": False})).json()
    proposal_id = scan["proposals"][0]["id"]
    applied = (await env.client.post("/api/memory/compaction/apply", json={"proposal_id": proposal_id})).json()
    group = applied["merge_group_ids"][0]
    item = (await env.client.post("/api/coach/insights/refresh")).json()["items"][0]
    env.app.state.user_id = env.other
    for path, body in [
        ("/api/memory/compaction/apply", {"proposal_ids": [proposal_id]}),
        (f"/api/memory/compaction/{proposal_id}/dismiss", None),
        (f"/api/memory/compaction/{group}/undo", None),
        (f"/api/coach/insights/{item['id']}/shown", None),
        (f"/api/coach/insights/{item['id']}/respond", {"action": "discuss"}),
    ]:
        response = await env.client.post(path, **({"json": body} if body else {}))
        assert response.status_code == 404, (path, response.text)
    assert (await env.client.get("/api/coach/insights", params={"status": "all"})).json()["items"] == []
    data = (await env.client.get("/api/memory/compaction/proposals")).json()
    assert data["proposals"] == [] and data["history"] == []


@pytest.mark.asyncio
async def test_insight_shown_filters_expiry_and_snooze_lifecycle(env):
    await passive_data(env)
    item = (await env.client.post("/api/coach/insights/refresh")).json()["items"][0]
    assert (await env.client.post(f"/api/coach/insights/{item['id']}/shown")).json()["status"] == "shown"
    assert (await env.client.post(f"/api/coach/insights/{item['id']}/respond",
                                  json={"action": "snooze"})).json()["status"] == "snoozed"
    assert (await env.client.get("/api/coach/insights")).json()["items"] == []
    async with env.factory() as db:
        row = await db.get(CoachMetacognitiveInsight, item["id"])
        row.updated_at = env.now - timedelta(days=2)
        await refresh_metacognitive_insights(db, env.owner, now=env.now)
        await db.commit()
    assert len((await env.client.get("/api/coach/insights")).json()["items"]) == 1
    async with env.factory() as db:
        row = await db.get(CoachMetacognitiveInsight, item["id"])
        row.expires_at = env.now - timedelta(seconds=1)
        await db.commit()
    assert (await env.client.get("/api/coach/insights")).json()["items"] == []


@pytest.mark.asyncio
async def test_low_similarity_same_key_and_polarity_changes_are_review_only(env):
    await memories(env, values=[
        "当前每天学习计划：早上学习 Python，晚上复习错题。",
        "当前每天学习计划：早上复习错题，晚上学习 Python。",
    ])
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 0
    async with env.factory() as db:
        db.add_all([UserMemory(
            user_id=env.owner, memory_key="notifications", category="preference", confidence=0.95,
            memory_value=f"学习时段的消息提醒功能默认{word}，其他设置按原计划执行",
        ) for word in ("开启", "关闭")])
        await db.commit()
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 0
    assert any("开启" in p["proposed_value"] and "关闭" in p["proposed_value"] for p in data["proposals"])


@pytest.mark.asyncio
async def test_locked_derived_profile_survives_merge_and_merged_sources_leave_memory_list(env):
    before = await memories(env)
    from app.services.memory_declaration_service import DERIVED_PROFILE_KEY
    async with env.factory() as db:
        profile = UserMemory(
            user_id=env.owner, memory_key=DERIVED_PROFILE_KEY, category="system",
            memory_value=json.dumps({"source_memory_ids": [before[0]["id"]]}),
            is_locked=1, confidence=0.9,
        )
        db.add(profile)
        await db.flush()
        snapshot = memory_snapshot(profile)
        profile_id = profile.id
        await db.commit()
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    assert data["auto_merged_groups"] == 1
    from app.services.memory_service import list_memories
    async with env.factory() as db:
        assert memory_snapshot(await db.get(UserMemory, profile_id)) == snapshot
        listed = await list_memories(db, env.owner)
        assert before[1]["id"] not in [m["id"] for m in listed]
        assert before[0]["id"] in [m["id"] for m in listed]


@pytest.mark.asyncio
async def test_assisted_awaiting_review_does_not_masquerade_as_correct(env):
    await retest_data(env, count=2)
    async with env.factory() as db:
        evaluations = (await db.scalars(select(OutputEvaluation))).all()
        for e in evaluations:
            e.passed = None
            e.score = None
            e.grounding = "pending"
        await db.flush()
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = next(i for i in result["items"] if i["pattern_type"] == "hint_dependency")
        assert "0 次记录为通过" in item["observation"]
        assert "未核验" in item["observation"]


@pytest.mark.asyncio
async def test_legacy_mastery_with_an_uploaded_book_is_not_learning_proof(env):
    old_id, _ = await transfer_data(env, learned=False)
    async with env.factory() as db:
        old = await db.get(Concept, old_id)
        old.mastery = 0.95
        await db.flush()
        assert not await find_cross_domain_transfer_bridges(db, env.owner, message="神经网络权重更新", now=env.now)


@pytest.mark.asyncio
async def test_transfer_recognizes_related_mechanism_words_and_rejects_unrelated_archetypes(env):
    old_id, new_id = await transfer_data(env)
    async with env.factory() as db:
        bridges = await find_cross_domain_transfer_bridges(db, env.owner, message="反向传播是怎样调整参数的？", now=env.now)
        assert bridges and bridges[0]["source_concept_id"] == old_id
        old = await db.get(Concept, old_id)
        old.structural_archetype = "resource_tradeoff"
        await db.flush()
        assert not await find_cross_domain_transfer_bridges(db, env.owner, message="神经网络权重更新", now=env.now)


@pytest.mark.asyncio
async def test_recurring_root_gap_correlates_questions_summaries_and_forgetting(env):
    from app.models.anki import AnkiCard
    from app.models.memory import ConversationSummary
    from app.models.question import Question, WrongQuestion
    async with env.factory() as db:
        concept = Concept(user_id=env.owner, name="边界条件", name_normalized="边界条件")
        conv = ChatConversation(user_id=env.owner, title="边界练习")
        material = Material(user_id=env.owner, title="边界判断", file_type="md")
        db.add_all([concept, conv, material])
        await db.flush()
        chapter = Chapter(material_id=material.id, title="退出条件", order_index=1)
        db.add(chapter)
        await db.flush()
        for i in range(3):
            q = Question(user_id=env.owner, chapter_id=chapter.id, question_type="short_answer", content=f"边界题{i}", answer="判断退出条件")
            db.add(q)
            await db.flush()
            db.add(WrongQuestion(
                user_id=env.owner, question_id=q.id, knowledge_point="边界条件", concept_id=concept.id,
                last_wrong_at=env.now - timedelta(hours=i + 1), mastery_status="not_mastered",
            ))
        db.add(ConversationSummary(
            user_id=env.owner, conversation_id=conv.id, summary="练习结算",
            misconceptions=json.dumps(["边界条件判断遗漏"]), updated_at=env.now - timedelta(hours=1),
        ))
        db.add(AnkiCard(
            user_id=env.owner, front="如何确定边界条件", back="检查退出条件",
            concept_id=concept.id, last_review_at=env.now - timedelta(hours=1), last_quality=1,
        ))
        await db.flush()
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = next(i for i in result["items"] if i["pattern_type"] == "recurring_root_gap")
        assert "3 道不同错题" in item["observation"]
        assert {r["type"] for r in item["evidence_refs"]} >= {"wrong_question", "summary", "anki"}


@pytest.mark.asyncio
async def test_scope_drift_requires_stalled_real_tasks_not_just_new_goals(env):
    async with env.factory() as db:
        for i in range(3):
            goal = Goal(user_id=env.owner, title=f"目标{i}", status="active",
                        created_at=env.now - timedelta(days=5))
            db.add(goal)
            await db.flush()
            db.add_all([Task(goal_id=goal.id, title=f"步骤{j}", status="pending",
                             created_at=env.now - timedelta(days=5), updated_at=env.now - timedelta(hours=1))
                        for j in range(2)])
        await db.flush()
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = next(i for i in result["items"] if i["pattern_type"] == "scope_drift")
        assert "3 个" in item["observation"] and len(item["evidence_refs"]) == 3


@pytest.mark.asyncio
async def test_scan_selects_at_most_two_and_keeps_positive_feedback(env):
    await passive_data(env)
    await retest_data(env, count=2)
    await retest_data(env, passed=True)
    await transfer_data(env)
    async with env.factory() as db:
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        assert result["created"] == 2
        assert any(i["pattern_type"] == "breakthrough_reinforce" for i in result["items"])


@pytest.mark.asyncio
async def test_whisper_quota_is_shared_with_legacy_policy_and_not_refunded_by_dismiss(env):
    await passive_data(env)
    from app.services.coach_proactivity_service import preference_status, proactive_policy_context
    from app.services.learning_snapshot_service import _collect_coach_state
    from app.services.coach_time_service import local_day_utc_bounds
    async with env.factory() as db:
        prefs = await update_coach_preferences(db, env.owner, {
            "proactivity_level": "medium", "min_minutes_between_nudges": 0,
        })
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        item = result["items"][0]
        assert item["delivery_mode"] == "orb_whisper"
        await respond_to_insight(db, env.owner, item["id"], action="dismiss", now=env.now)
        context = await proactive_policy_context(db, env.owner, env.now)
        assert context["today_proactive_count"] == 1
        assert (await preference_status(db, env.owner, prefs, now=env.now))["today_nudges_sent"] == 1
        _, start, end = local_day_utc_bounds(env.now, time_zone="UTC")
        state = await _collect_coach_state(db, env.owner, env.now, start, end)
        assert state["today_nudge_count"] == 1


@pytest.mark.asyncio
async def test_cooldown_across_local_midnight(env):
    midnight = env.now.replace(hour=0, minute=10, second=0)
    await passive_data(env, now=midnight)
    async with env.factory() as db:
        await update_coach_preferences(db, env.owner, {
            "proactivity_level": "medium", "time_zone": "UTC", "min_minutes_between_nudges": 60,
        })
        db.add(CoachNudge(id="previous_day", user_id=env.owner, skill_id="test",
                          channel="in_app_nudge", priority="normal", title="前一天提醒", body="已有记录",
                          created_at=midnight - timedelta(minutes=20)))
        # Use real 14-day input records before midnight.
        result = await refresh_metacognitive_insights(db, env.owner, now=midnight)
        assert result["items"][0]["severity"] == "high"
        assert result["items"][0]["delivery_mode"] == "silent_board"


@pytest.mark.asyncio
async def test_undo_after_normal_chat_recall_restores_every_original_field(env):
    before = await memories(env)
    data = (await env.client.post("/api/memory/compaction/scan")).json()
    group = data["history"][0]["merge_group_id"]
    async with env.factory() as db:
        target = await db.get(UserMemory, before[0]["id"])
        target.recall_count += 1
        target.last_recalled_at = env.now
        target.last_seen_at = env.now
        await db.commit()
    response = await env.client.post(f"/api/memory/compaction/{group}/undo")
    assert response.status_code == 200
    async with env.factory() as db:
        rows = (await db.scalars(select(UserMemory).where(UserMemory.user_id == env.owner).order_by(UserMemory.id))).all()
        assert [memory_snapshot(r) for r in rows] == before


@pytest.mark.asyncio
async def test_inaccurate_transfer_suppresses_chat_bridge_for_14_days(env):
    await transfer_data(env)
    async with env.factory() as db:
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        insight = next(i for i in result["items"] if i["pattern_type"] == "cross_domain_transfer")
        await respond_to_insight(db, env.owner, insight["id"], action="inaccurate", now=env.now)
        assert not await find_cross_domain_transfer_bridges(
            db, env.owner, message="神经网络权重更新", now=env.now + timedelta(days=8),
        )
        assert await find_cross_domain_transfer_bridges(
            db, env.owner, message="神经网络权重更新", now=env.now + timedelta(days=15),
        )


class _ScriptedFakeProvider:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls = 0

    async def chat(self, messages, system_prompt=None, temperature=0.1, max_tokens=1000):
        self.calls += 1
        return self._responses.pop(0) if self._responses else "{}"


@pytest.mark.asyncio
async def test_insight_evidence_refs_use_valid_frontend_routes_labels_and_string_ids(env):
    from zoneinfo import ZoneInfo
    from app.services.metacognitive_synthesis_service import _safe_zone

    assert _safe_zone("Mars/Invalid_Zone") == ZoneInfo("UTC")
    await transfer_data(env)
    async with env.factory() as db:
        for i in range(3):
            db.add(Pomodoro(
                user_id=env.owner, task_name=f"短专注{i}", duration=25, planned_duration=25,
                completed=True, started_at=env.now - timedelta(days=i + 1, hours=2),
                ended_at=env.now - timedelta(days=i + 1, hours=1, minutes=35),
            ))
            db.add(Pomodoro(
                user_id=env.owner, task_name=f"长专注{i}", duration=50, planned_duration=50,
                completed=False, stop_reason="interrupted",
                started_at=env.now - timedelta(days=i + 1, hours=4),
                ended_at=env.now - timedelta(days=i + 1, hours=3, minutes=40),
            ))
        for i in range(3):
            g = Goal(user_id=env.owner, title=f"停滞目标{i}", status="active",
                     created_at=env.now - timedelta(days=5))
            db.add(g)
            await db.flush()
            for j in range(2):
                db.add(Task(goal_id=g.id, title=f"任务{i}-{j}", status="pending",
                            updated_at=env.now - timedelta(days=1)))
        await db.commit()

    async with env.factory() as db:
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now)
        assert result["items"]
        for item in result["items"]:
            for ref in item["evidence_refs"]:
                assert isinstance(ref["id"], str) and ref["id"]
                assert isinstance(ref.get("label"), str) and ref["label"].strip()
                assert "material_id" not in ref
                route = ref.get("route") or ""
                assert route != "/focus"
                assert not route.startswith("/materials/")
                assert not route.startswith("/goals/")


@pytest.mark.asyncio
async def test_llm_cross_domain_transfer_discovers_arbitrary_disciplines_and_reuses_persisted_edge_in_chat(env):
    async with env.factory() as db:
        bio_mat = Material(user_id=env.owner, title="免疫学导论", file_type="md", content="免疫记忆细胞")
        cs_mat = Material(user_id=env.owner, title="计算机组成原理", file_type="md", content="CPU 缓存")
        db.add_all([bio_mat, cs_mat])
        await db.flush()
        bio_ch = Chapter(material_id=bio_mat.id, title="第2章 适应性免疫", order_index=1)
        cs_ch = Chapter(material_id=cs_mat.id, title="第4章 存储层次", order_index=1)
        db.add_all([bio_ch, cs_ch])
        await db.flush()
        c_bio = Concept(
            user_id=env.owner, name="免疫记忆细胞", name_normalized="免疫记忆细胞",
            description="初次接触病原体后留存记忆细胞，再次遭遇同种抗原时快速启动二次应答。",
            review_status="confirmed", created_at=env.now - timedelta(days=10),
        )
        c_cs = Concept(
            user_id=env.owner, name="CPU 缓存", name_normalized="cpu缓存",
            description="在高速小容量存储中保留近期高频访问的数据块，避免每次都访问慢速主存。",
            review_status="confirmed", created_at=env.now - timedelta(hours=2),
        )
        db.add_all([c_bio, c_cs])
        await db.flush()
        db.add_all([
            ConceptLink(user_id=env.owner, concept_id=c_bio.id, target_type="chapter", target_id=bio_ch.id),
            ConceptLink(user_id=env.owner, concept_id=c_cs.id, target_type="chapter", target_id=cs_ch.id),
            UserConceptState(
                user_id=env.owner, concept_id=c_bio.id, mastery_estimate=88.0,
                attempt_count=3, correct_count=3, hint_count=0,
                model_version="v1",
                last_evidence_at=env.now - timedelta(days=8),
            ),
        ])
        await db.commit()
        bio_id, cs_id = c_bio.id, c_cs.id

    fake = _ScriptedFakeProvider([
        json.dumps({"items": [
            {
                "id": bio_id, "domain_tag": "生物学", "structural_archetype": "cache_reuse",
                "mechanism_abstract": "将初次高成本识别得到的有效模式长期留存，下次遇到同类输入时跳过慢路径直接快速响应",
            },
            {
                "id": cs_id, "domain_tag": "计算机", "structural_archetype": "cache_reuse",
                "mechanism_abstract": "把近期访问过的高频结果保存在高速小空间内，再次命中时直接复用避免访问慢介质",
            },
        ]}, ensure_ascii=False),
        json.dumps({
            "is_isomorphic": True,
            "shared_mechanism": "都通过留存首次高成本处理的结果，在后续重复遇到相同请求时实现快速命中与响应。",
            "key_difference": "CPU 缓存按确定性淘汰策略（如 LRU）管理固定容量；免疫记忆细胞依赖生物克隆扩增与亲和力成熟。",
            "confidence": 0.91,
        }, ensure_ascii=False),
    ])

    async with env.factory() as db:
        result = await refresh_metacognitive_insights(db, env.owner, now=env.now, provider=fake)
        await db.commit()
        transfer_items = [i for i in result["items"] if i["pattern_type"] == "cross_domain_transfer"]
        assert len(transfer_items) == 1
        bridge = transfer_items[0]["transfer_bridge"]
        assert bridge["source_domain"] == "生物学"
        assert bridge["target_domain"] == "计算机"
        assert "LRU" in bridge["key_difference"]
        assert fake.calls == 2

    # Real-time chat path (allow_llm=False) immediately reuses persisted ConceptEdge with 0 LLM calls
    async with env.factory() as db:
        bridges = await find_cross_domain_transfer_bridges(
            db, env.owner, message="帮我解释一下 CPU 缓存为什么能加速？",
            persist_edges=False, allow_llm=False, now=env.now,
        )
        assert len(bridges) == 1
        assert bridges[0]["source_concept"] == "免疫记忆细胞"
        assert "LRU" in bridges[0]["key_difference"]


@pytest.mark.asyncio
async def test_llm_semantic_memory_compaction_creates_pending_proposal_and_respects_locked_rows(env):
    from app.services.memory_compaction_service import scan_memory_compaction

    async with env.factory() as db:
        m1 = UserMemory(
            user_id=env.owner, memory_key="kv_mem_1",
            memory_value="计算 KV Cache 显存占用时老忘记乘以 2",
            category="weakness", confidence=0.82, status="active",
            review_status="confirmed", is_locked=0,
        )
        m2 = UserMemory(
            user_id=env.owner, memory_key="llm_infer_mem",
            memory_value="大模型推理估算显存经常漏算 K 和 V 两份缓存系数",
            category="weakness", confidence=0.85, status="active",
            review_status="confirmed", is_locked=0,
        )
        m_locked = UserMemory(
            user_id=env.owner, memory_key="locked_rule",
            memory_value="用户手动锁定的显存计算笔记，绝不能合并",
            category="weakness", confidence=0.95, status="active",
            review_status="confirmed", is_locked=1,
        )
        db.add_all([m1, m2, m_locked])
        await db.commit()
        id1, id2, locked_id = m1.id, m2.id, m_locked.id

    fake = _ScriptedFakeProvider([
        json.dumps({"groups": [
            {
                "source_ids": [id1, id2],
                "compaction_type": "enrich",
                "title": "合并 KV Cache 显存漏乘系数薄弱点",
                "reason": "两条记忆表达同一核心误区（忽略 K 与 V 双份缓存系数），建议精简为一条。",
                "proposed_value": "估算大模型推理 KV Cache 显存占用时，容易漏掉 K 和 V 两份缓存导致的 2 倍系数。",
            },
            {
                "source_ids": [id1, locked_id],
                "compaction_type": "dedupe",
                "title": "试图触碰锁定记忆",
                "reason": "应被护栏拦截",
                "proposed_value": "非法合并",
            },
        ]}, ensure_ascii=False),
    ])

    async with env.factory() as db:
        result = await scan_memory_compaction(
            db, env.owner, apply_safe_auto=True, now=env.now, provider=fake,
        )
        await db.commit()
        # LLM semantic proposal MUST stay pending (never silently auto-merged) and locked group rejected
        assert result["auto_merged_groups"] == 0
        assert result["pending_proposals"] == 1
        prop = result["proposals"][0]
        assert sorted(prop["source_memory_ids"]) == sorted([id1, id2])
        assert locked_id not in prop["source_memory_ids"]
        assert "两份缓存" in prop["proposed_value"]

