"""Tests for AI-driven silent daily study handoff (Goal-optional, fingerprint-deduped, zero-form)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.chat import ChatConversation
from app.models.goal import Goal
from app.models.learning_handoff import LearningHandoff
from app.models.memory import ConversationSummary
from app.models.user import User
from app.services.learning_handoff_service import get_or_generate_auto_daily_handoff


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
            db.add(Goal(id=10, user_id=1, title="Agent 架构实战", status="active"))
            db.add(ChatConversation(id=55, user_id=1, title="回归测试边界集", updated_at=moment))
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
