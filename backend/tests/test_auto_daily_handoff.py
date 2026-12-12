"""Tests for AI-driven silent daily study handoff (Goal-optional, fingerprint-deduped, zero-form)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import tempfile
import unittest
import asyncio
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.chat import ChatConversation
from app.models.goal import Goal
from app.models.learning_handoff import LearningHandoff
from app.models.material import Material
from app.models.memory import ConversationSummary
from app.models.user import User
from app.models.coach import CoachPreference
from app.schemas.learning_handoff import HandoffNextStep
from app.services.handoff_refinement import apply_chat_instruction, change_next_step, current_handoff, run_due_handoffs
from app.services.learning_handoff_service import HandoffError, auto_sync_daily_handoff, get_or_generate_auto_daily_handoff


class _CountingStubProvider:
    def __init__(self, payload: dict | Exception):
        self.payload = payload
        self.calls = 0
        self.closed = False

    async def chat(self, messages, system_prompt=None, temperature=0.2):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return json.dumps(self.payload, ensure_ascii=False)

    async def aclose(self):
        self.closed = True


class AutoDailyHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'auto_handoff.sqlite'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            db.add(User(id=1, username="u1", email="u1@example.com", hashed_password="h", is_active=True))
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def _checkpoint(self, moment):
        async with self.sessions.begin() as db:
            db.add(ChatConversation(id=7, user_id=1, title="Indexing", updated_at=moment))
            await db.flush()
            return await auto_sync_daily_handoff(db, 1, conversation_id=7, now=moment, allow_llm=True)

    async def test_checkpoint_refines_once_even_with_concurrent_worker_and_reads(self):
        now = datetime(2026, 12, 11, 12)
        first = await self._checkpoint(now)
        self.assertEqual(first["generated_by"], "heuristic")
        provider = _CountingStubProvider({"stage": "stage", "next_lesson": "lesson", "next_step": "compare"})
        started, resume = asyncio.Event(), asyncio.Event()
        original = provider.chat

        async def slow(**kwargs):
            started.set()
            await resume.wait()
            return await original(**kwargs)

        provider.chat = slow

        async def factory(**kwargs):
            return provider

        async def worker():
            await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)

        running = asyncio.create_task(worker())
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            await worker()
            async with self.sessions.begin() as db:
                self.assertEqual((await get_or_generate_auto_daily_handoff(
                    db, 1, allow_llm=False, now=now))["version"], first["version"])
        finally:
            resume.set()
            await running
        async with self.sessions.begin() as db:
            ready = await get_or_generate_auto_daily_handoff(db, 1, now=now, create_provider_fn=factory)
            self.assertEqual(ready["generated_by"], "ai")
            self.assertEqual(ready["handoff"]["next_step"], "compare")
            self.assertEqual(provider.calls, 1)

    async def test_edit_during_generation_wins_and_is_reversible_without_a_goal(self):
        now = datetime(2026, 12, 11, 12)
        view = await self._checkpoint(now)
        change = HandoffNextStep(scope_key=view["scope_key"], study_date=view["study_date"],
                                 expected_version=view["version"], next_step="Use my project")
        provider = _CountingStubProvider({"stage": "late", "next_lesson": "late", "next_step": "late"})
        original = provider.chat

        async def edit_in_flight(**kwargs):
            async with self.sessions.begin() as db:
                await change_next_step(db, 1, change, now=now)
            return await original(**kwargs)

        provider.chat = edit_in_flight

        async def factory(**kwargs):
            return provider

        await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)
        self.assertEqual(provider.calls, 1)
        async with self.sessions.begin() as db:
            edited = await current_handoff(db, 1, now=now)
            self.assertTrue(edited["next_step_overridden"])
            self.assertEqual(edited["handoff"]["next_step"], "Use my project")
            with self.assertRaises(HandoffError) as error:
                await change_next_step(db, 1, change, now=now)
            self.assertEqual(error.exception.status, 409)
            restored = await change_next_step(db, 1, change.model_copy(update={
                "expected_version": edited["version"], "next_step": None}), now=now)
            self.assertEqual(restored["handoff"]["next_step"], view["handoff"]["next_step"])
            self.assertFalse(restored["next_step_overridden"])

    async def test_failed_refinement_retries_without_opening_today_or_refreshing(self):
        now = datetime(2026, 12, 11, 12)
        await self._checkpoint(now)
        provider = _CountingStubProvider(RuntimeError("offline"))

        async def factory(**kwargs):
            return provider

        await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)
        await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)
        self.assertEqual(provider.calls, 1)
        provider.payload = {"stage": "stage", "next_lesson": "lesson", "next_step": "retry"}
        await run_due_handoffs(self.sessions, now=now + timedelta(minutes=3), create_provider_fn=factory)
        async with self.sessions() as db:
            view = await current_handoff(db, 1, now=now)
            self.assertEqual(view["handoff"]["next_step"], "retry")
        self.assertEqual(provider.calls, 2)

    async def test_no_background_model_when_disabled_and_chat_correction_is_scoped(self):
        now = datetime(2026, 12, 11, 12)
        view = await self._checkpoint(now)
        async with self.sessions.begin() as db:
            db.add(CoachPreference(user_id=1, enabled=False))
            await apply_chat_instruction(db, 1, view, "明天先复习吗？", now=now)
            await apply_chat_instruction(db, 1, view, "明天先做我的项目", now=now)
        provider = _CountingStubProvider({})

        async def factory(**kwargs):
            return provider

        await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)
        self.assertEqual(provider.calls, 0)
        async with self.sessions() as db:
            saved = await current_handoff(db, 1, now=now + timedelta(days=1))
            self.assertEqual(saved["handoff"]["next_step"], "明天先做我的项目")
            self.assertFalse(saved["is_today"])

    async def test_archiving_and_exhausted_budget_fence_the_pending_job(self):
        from app.models.agent import AgentJob
        from app.config import settings
        now = datetime(2026, 12, 11, 12)
        await self._checkpoint(now)
        async with self.sessions.begin() as db:
            db.add(AgentJob(id="budget", user_id=1, agent="study_brief_gen", status="completed",
                            started_at=now, result={"usage": {"run_model_calls": settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER}}))
        stub = _CountingStubProvider({})

        async def factory(**kwargs):
            return stub

        await run_due_handoffs(self.sessions, now=now, create_provider_fn=factory)
        self.assertEqual(stub.calls, 0)
        async with self.sessions.begin() as db:
            self.assertEqual((await current_handoff(db, 1, now=now))["generated_by"], "heuristic")
            (await db.get(ChatConversation, 7)).is_archived = True
        await run_due_handoffs(self.sessions, now=now + timedelta(days=1), create_provider_fn=factory)
        async with self.sessions() as db:
            self.assertIsNone(await current_handoff(db, 1, now=now + timedelta(days=1)))
        self.assertEqual(stub.calls, 0)

    async def test_resume_explains_the_requested_topic_before_any_recall_prompt(self):
        from app.services.learning_session_context import build_learning_session_context
        now = datetime(2026, 12, 11, 21)
        view = await self._checkpoint(now)
        async with self.sessions.begin() as db:
            await apply_chat_instruction(db, 1, view, '今天先到这里，下次先讲异常不匹配时会去哪。', now=now)
        async with self.sessions() as db:
            ctx = await build_learning_session_context(db, 1, topic='接着学', now=now + timedelta(hours=13))
            self.assertEqual(ctx['teaching_resume']['next_step'], '下次先讲异常不匹配时会去哪')
            self.assertEqual(ctx['teaching_move']['move'], 'worked_example')
            self.assertEqual(ctx['teaching_move']['questions'], 0)

    async def test_desktop_reopen_direct_chat_uses_yesterdays_override_without_today_or_ai(self):
        from app.services.learning_session_context import build_learning_session_context
        from app.services.today_primary_action_service import resolve_today_primary_action
        now = datetime(2026, 12, 11, 21)
        view = await self._checkpoint(now)
        async with self.sessions.begin() as db:
            await apply_chat_instruction(db, 1, view, "明天先做我的项目", now=now)
        await self.engine.dispose()
        tomorrow = now + timedelta(hours=13)
        provider = _CountingStubProvider(RuntimeError("not expected"))

        async def factory(**kwargs):
            return provider

        await run_due_handoffs(self.sessions, now=tomorrow, create_provider_fn=factory)
        async with self.sessions() as db:
            direct = await build_learning_session_context(db, 1, topic="我只有十分钟，接着学", now=tomorrow)
            self.assertEqual(direct["teaching_resume"]["next_step"], "明天先做我的项目")
            self.assertEqual(direct["teaching_move"]["questions"], 0)
            self.assertEqual(direct["lesson_plan"]["estimated_minutes"], 10)
            self.assertEqual(direct["action_route"], "/conversations/7")
            today = await resolve_today_primary_action(db, 1, now=tomorrow)
            self.assertEqual(today["primary_action"]["meta"]["action_id"], direct["action_id"])
            self.assertEqual(provider.calls, 0)
            self.assertFalse(db.dirty or db.new)
            saved = await current_handoff(db, 1, now=tomorrow)
            await apply_chat_instruction(db, 1, saved, "下一步恢复自动安排", now=tomorrow)
            restored = await current_handoff(db, 1, now=tomorrow)
            self.assertFalse(restored["next_step_overridden"])
            self.assertEqual(restored["handoff"]["next_step"], view["handoff"]["next_step"])

    async def test_empty_day_without_activity_uses_zero_llm_calls(self):
        stub = _CountingStubProvider({"stage": "x", "next_lesson": "y", "next_step": "z"})

        async def _factory(db, user_id, scenario=None):
            return stub

        moment = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        async with self.sessions() as db:
            res = await get_or_generate_auto_daily_handoff(
                db, 1, timezone="UTC", allow_llm=True, now=moment, create_provider_fn=_factory,
            )
            self.assertEqual(res["status"], "empty")
            self.assertIsNone(res["handoff"])
            self.assertEqual(stub.calls, 0)

    async def test_goalless_ai_synthesis_and_fingerprint_cache_avoids_repeat_llm_calls(self):
        moment = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        async with self.sessions() as db:
            conv = ChatConversation(
                id=42,
                user_id=1,
                title="上下文压缩与交接策略",
                updated_at=moment,
            )
            db.add(conv)
            await db.flush()
            db.add(
                ConversationSummary(
                    user_id=1,
                    conversation_id=42,
                    summary="理解了上下文压缩会丢失原始目标约束，需改用结构化交接记录。",
                )
            )
            await db.commit()

        stub = _CountingStubProvider({
            "stage": "上下文工程 · 记忆压缩与交接",
            "next_lesson": "结构化交接记录字段设计",
            "completed": ["厘清了纯摘要压缩导致急着收尾的根因"],
            "pending_verification": ["脱离笔记口述压缩摘要与结构化交接的核心区别"],
            "next_step": "明天先花 2 分钟用自己的话复述结构化交接必填字段，再开始工具容错实战。",
        })

        async def _factory(db, user_id, scenario=None):
            return stub

        async with self.sessions() as db:
            first = await get_or_generate_auto_daily_handoff(
                db, 1, timezone="UTC", allow_llm=True, now=moment, create_provider_fn=_factory,
            )
            await db.commit()
            self.assertEqual(first["status"], "ready")
            self.assertEqual(first["generated_by"], "ai")
            self.assertIsNone(first["goal_id"])
            self.assertEqual(first["continue_route"], "/conversations/42")
            self.assertEqual(first["handoff"]["next_lesson"], "结构化交接记录字段设计")
            self.assertEqual(stub.calls, 1)
            self.assertTrue(stub.closed)

            # Second visit with identical evidence MUST hit fingerprint cache (0 LLM calls!)
            second = await get_or_generate_auto_daily_handoff(
                db, 1, timezone="UTC", allow_llm=True, now=moment, create_provider_fn=_factory,
            )
            self.assertEqual(second["status"], "ready")
            self.assertEqual(second["handoff"]["next_step"], first["handoff"]["next_step"])
            self.assertEqual(stub.calls, 1)

    async def test_goal_linked_ai_handoff_persists_to_learning_handoffs_table(self):
        moment = datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        async with self.sessions() as db:
            db.add(Material(id=2, user_id=1, title="Agent"))
            await db.flush()
            db.add(Goal(id=10, user_id=1, material_id=2, title="Agent 架构实战", status="active"))
            db.add(ChatConversation(id=55, user_id=1, material_id=2, title="回归测试边界集", updated_at=moment))
            await db.commit()

        stub = _CountingStubProvider({
            "stage": "Agent 架构实战 · 回归测试",
            "next_lesson": "区分保留集与边界集",
            "completed": ["明确了修复工具参数 Bug 后的回归样本分类"],
            "pending_verification": ["写出一条边界集回归用例"],
            "next_step": "明天直接对照今天讨论的边界集标准，给工具调用补 1 条回归用例。",
        })

        async def _factory(db, user_id, scenario=None):
            return stub

        async with self.sessions() as db:
            res = await get_or_generate_auto_daily_handoff(
                db, 1, timezone="UTC", allow_llm=True, now=moment, create_provider_fn=_factory,
            )
            await db.commit()
            self.assertEqual(res["status"], "ready")
            self.assertEqual(res["goal_id"], 10)
            row = await db.scalar(select(LearningHandoff).where(LearningHandoff.goal_id == 10))
            self.assertIsNotNone(row)
            self.assertEqual(row.content["next_lesson"], "区分保留集与边界集")

    async def test_provider_failure_gracefully_falls_back_to_heuristic(self):
        moment = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        async with self.sessions() as db:
            db.add(ChatConversation(id=66, user_id=1, title="梯度消失与残差连接", updated_at=moment))
            await db.commit()

        stub = _CountingStubProvider(RuntimeError("upstream unavailable"))

        async def _factory(db, user_id, scenario=None):
            return stub

        async with self.sessions() as db:
            res = await get_or_generate_auto_daily_handoff(
                db, 1, timezone="UTC", allow_llm=True, now=moment, create_provider_fn=_factory,
            )
            await db.commit()
            self.assertEqual(res["status"], "ready")
            self.assertEqual(res["generated_by"], "heuristic")
            self.assertTrue(res["handoff"]["next_step"])
            self.assertTrue(stub.closed)
