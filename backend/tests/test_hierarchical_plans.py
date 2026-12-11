"""Tests for hierarchical planning (Month -> Week -> Day), period plans CRUD, overview, and AI habit-calibrated generation."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth import create_access_token
from app.database import Base, get_db
from app.main import app
from app.models.adaptive_schedule import LearningAvailability
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation
from app.models.concept import Concept
from app.models.daily_plan import DailyPlan
from app.models.goal import Goal, Task
from app.models.learner_model import UserConceptState
from app.models.material import Chapter, Material
from app.models.memory import ConversationSummary, UserMemory
from app.models.period_plan import PeriodPlan, PeriodPlanRevision
from app.models.pomodoro import Pomodoro
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.user import User
from app.utils.utc import utc_now_db


class _FakeStreamingProvider:
    """Mock AI provider verifying streaming-first invocation and zero open DB transactions."""

    def __init__(
        self,
        chunks: list[str],
        *,
        db_holder: list[AsyncSession],
        stream_supported: bool = True,
        raise_on_call: Exception | None = None,
    ) -> None:
        self.chunks = chunks
        self.db_holder = db_holder
        self.stream_supported = stream_supported
        self.raise_on_call = raise_on_call
        self.calls: list[dict] = []
        self.tx_states_during_call: list[bool] = []
        self.closed = False

    def supports_streaming(self) -> bool:
        return self.stream_supported

    async def chat_stream(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None):
        if self.db_holder:
            self.tx_states_during_call.append(self.db_holder[-1].in_transaction())
        self.calls.append({"method": "chat_stream", "messages": messages, "system_prompt": system_prompt})
        if self.raise_on_call is not None:
            raise self.raise_on_call
        if not self.stream_supported:
            raise NotImplementedError("streaming disabled")
        for chunk in self.chunks:
            yield chunk

    async def chat(self, messages, system_prompt=None, temperature=0.7, reasoning_effort=None, max_tokens=None):
        if self.db_holder:
            self.tx_states_during_call.append(self.db_holder[-1].in_transaction())
        self.calls.append({"method": "chat", "messages": messages, "system_prompt": system_prompt})
        if self.raise_on_call is not None:
            raise self.raise_on_call
        return "".join(self.chunks)

    async def aclose(self) -> None:
        self.closed = True


class HierarchicalPlansTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "hierarchical_plans.sqlite"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

        self.active_sessions: list[AsyncSession] = []

        async def _override_get_db():
            async with self.factory() as session:
                self.active_sessions.append(session)
                yield session

        self._prev_get_db = app.dependency_overrides.get(get_db)
        app.dependency_overrides[get_db] = _override_get_db

        async with self.factory.begin() as db:
            db.add_all([
                User(id=1, username="alice", email="alice@example.test", hashed_password="hash", locale="zh-CN"),
                User(id=2, username="bob", email="bob@example.test", hashed_password="hash", locale="zh-CN"),
            ])

        self.token_a = create_access_token({"sub": "1"})
        self.token_b = create_access_token({"sub": "2"})
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {self.token_a}"},
        )
        self.client_b = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {self.token_b}"},
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.client_b.aclose()
        if self._prev_get_db is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = self._prev_get_db
        await self.engine.dispose()
        self.tmp.cleanup()

    # ------------------------------------------------------------------
    # 1. Alembic migration roundtrip & idempotency
    # ------------------------------------------------------------------
    def test_alembic_100_migration_idempotent_roundtrip(self) -> None:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        path = Path(__file__).parents[1] / "alembic/versions/20261211_100_period_plans.py"
        spec = importlib.util.spec_from_file_location("mig_100", path)
        migration = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(migration)
        self.assertEqual(migration.revision, "20261211_100")
        self.assertEqual(migration.down_revision, "20261211_99")

        mig_db = Path(self.tmp.name) / "mig100.sqlite"
        sync_engine = create_engine(f"sqlite:///{mig_db}")
        try:
            with sync_engine.begin() as conn:
                Base.metadata.create_all(conn)
                with Operations.context(MigrationContext.configure(conn)):
                    migration.downgrade()
                    self.assertNotIn("period_plans", inspect(conn).get_table_names())
                    self.assertNotIn("period_plan_revisions", inspect(conn).get_table_names())
                    migration.upgrade()
                    # Re-running upgrade must be idempotent
                    migration.upgrade()
                tables = set(inspect(conn).get_table_names())
                self.assertIn("period_plans", tables)
                self.assertIn("period_plan_revisions", tables)
                pp_cols = {c["name"] for c in inspect(conn).get_columns("period_plans")}
                self.assertTrue({"id", "user_id", "period_type", "period_key", "content", "version", "created_at", "updated_at"} <= pp_cols)
                rev_cols = {c["name"] for c in inspect(conn).get_columns("period_plan_revisions")}
                self.assertTrue({"id", "plan_id", "user_id", "period_type", "period_key", "version", "content", "source", "created_at"} <= rev_cols)
        finally:
            sync_engine.dispose()

    # ------------------------------------------------------------------
    # 2. Period Plans CRUD, format validation, optimistic locking & revisions
    # ------------------------------------------------------------------
    async def test_period_plan_crud_validation_optimistic_lock_and_revisions(self) -> None:
        # Empty fetch returns version 0 and valid date window
        resp = await self.client.get("/api/plans/periods/month/2026-12")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["period_type"], "month")
        self.assertEqual(data["period_key"], "2026-12")
        self.assertEqual(data["label"], "2026年12月")
        self.assertEqual(data["start_date"], "2026-12-01")
        self.assertEqual(data["end_date"], "2026-12-31")
        self.assertEqual(data["content"], "")
        self.assertEqual(data["version"], 0)
        self.assertIsNone(data["updated_at"])

        # Empty week fetch
        w_resp = await self.client.get("/api/plans/periods/week/2026-W50")
        self.assertEqual(w_resp.status_code, 200)
        self.assertEqual(w_resp.json()["start_date"], "2026-12-07")
        self.assertEqual(w_resp.json()["end_date"], "2026-12-13")

        # Invalid period keys & types -> 422
        for bad_url in (
            "/api/plans/periods/month/2026-13",
            "/api/plans/periods/month/2026-00",
            "/api/plans/periods/month/2026-1",
            "/api/plans/periods/week/2026-W00",
            "/api/plans/periods/week/2026-W54",
            "/api/plans/periods/week/2025-W53",  # 2025 has only 52 ISO weeks
            "/api/plans/periods/day/2026-12-11",
            "/api/plans/periods/overview?month=2026-99",
        ):
            r = await self.client.get(bad_url)
            self.assertEqual(r.status_code, 422, f"{bad_url} returned {r.status_code}: {r.text}")

        # Create v1
        put1 = await self.client.put(
            "/api/plans/periods/month/2026-12",
            json={"content": "# 2026年12月\n- [ ] 线性代数特征值", "expected_version": 0},
        )
        self.assertEqual(put1.status_code, 200, put1.text)
        self.assertEqual(put1.json()["version"], 1)
        self.assertIsNotNone(put1.json()["updated_at"])

        # Update to v2 with source="ai_apply"
        put2 = await self.client.put(
            "/api/plans/periods/month/2026-12",
            json={"content": "# 2026年12月\n- [x] 线性代数特征值\n- [ ] 概率论大数定律", "expected_version": 1, "source": "ai_apply"},
        )
        self.assertEqual(put2.status_code, 200, put2.text)
        self.assertEqual(put2.json()["version"], 2)

        # Idempotent save of identical content keeps version 2
        put_same = await self.client.put(
            "/api/plans/periods/month/2026-12",
            json={"content": "# 2026年12月\n- [x] 线性代数特征值\n- [ ] 概率论大数定律", "expected_version": 2},
        )
        self.assertEqual(put_same.status_code, 200)
        self.assertEqual(put_same.json()["version"], 2)

        # Stale expected_version -> 409 with `current` server document
        conflict = await self.client.put(
            "/api/plans/periods/month/2026-12",
            json={"content": "过时草稿", "expected_version": 1},
        )
        self.assertEqual(conflict.status_code, 409)
        detail = conflict.json()["detail"]
        self.assertEqual(detail["version"], 2)
        self.assertEqual(detail["current"]["version"], 2)
        self.assertIn("概率论大数定律", detail["current"]["content"])

        # Missing expected_version -> 409
        missing_ver = await self.client.put(
            "/api/plans/periods/month/2026-12",
            json={"content": "无版本覆盖"},
        )
        self.assertEqual(missing_ver.status_code, 409)

        # Verify revision history persisted in DB
        async with self.factory() as db:
            revs = (
                await db.scalars(
                    select(PeriodPlanRevision)
                    .where(PeriodPlanRevision.user_id == 1, PeriodPlanRevision.period_key == "2026-12")
                    .order_by(PeriodPlanRevision.version.asc())
                )
            ).all()
            self.assertEqual([r.version for r in revs], [1, 2])
            self.assertEqual(revs[0].source, "manual")
            self.assertEqual(revs[1].source, "ai_apply")

        # User isolation: User B does not see User A's plan
        bob_get = await self.client_b.get("/api/plans/periods/month/2026-12")
        self.assertEqual(bob_get.status_code, 200)
        self.assertEqual(bob_get.json()["version"], 0)
        self.assertEqual(bob_get.json()["content"], "")

        # Existing daily plan route /{date} remains unaffected by /periods/...
        with patch("app.services.understanding_runtime.enqueue_understanding", new=AsyncMock()):
            day_put = await self.client.put(
                "/api/plans/2026-12-11",
                json={"content": "- [ ] 今日正常保存", "expected_version": 0},
            )
        self.assertEqual(day_put.status_code, 200)
        day_get = await self.client.get("/api/plans/2026-12-11")
        self.assertEqual(day_get.status_code, 200)
        self.assertEqual(day_get.json()["content"], "- [ ] 今日正常保存")

    # ------------------------------------------------------------------
    # 3. Overview endpoint & cross-month/cross-year ISO week boundaries
    # ------------------------------------------------------------------
    async def test_period_overview_iso_week_boundaries_and_aggregation(self) -> None:
        async with self.factory.begin() as db:
            db.add_all([
                PeriodPlan(user_id=1, period_type="month", period_key="2026-12", content="# 12月\n- [x] A\n- [ ] B"),
                PeriodPlan(user_id=1, period_type="month", period_key="2026-10", content="# 10月\n- [ ] 旧计划"),
                PeriodPlan(user_id=1, period_type="month", period_key="2026-06", content="# 6月超出近6个月窗口"),
                PeriodPlan(user_id=1, period_type="week", period_key="2026-W50", content="# W50\n- [x] W1\n- [ ] W2\n- [ ] W3"),
                PeriodPlan(user_id=1, period_type="week", period_key="2026-W53", content="# 跨年周\n- [ ] 收官"),
                DailyPlan(user_id=1, date="2026-12-11", content="# 12-11\n- [x] D1\n- [ ] D2"),
                DailyPlan(user_id=1, date="2026-11-30", content="# 11-30 不应出现在12月days里"),
            ])

        with patch("app.services.period_plan_service.user_today", new=AsyncMock(return_value=date(2026, 12, 11))):
            resp = await self.client.get("/api/plans/periods/overview?month=2026-12")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()

        self.assertEqual(body["month"], "2026-12")
        self.assertEqual(body["month_plan"]["checklist_total"], 2)
        self.assertEqual(body["month_plan"]["checklist_done"], 1)

        # recent_months includes 2026-12 (current) + 2026-10 (within 6m), excludes empty months & 2026-06
        self.assertEqual([m["period_key"] for m in body["recent_months"]], ["2026-12", "2026-10"])

        # Dec 2026 overlaps 2026-W49 (Nov 30-Dec 6) through 2026-W53 (Dec 28-Jan 3, 2027)
        week_keys = [w["period_key"] for w in body["weeks"]]
        self.assertEqual(week_keys, ["2026-W49", "2026-W50", "2026-W51", "2026-W52", "2026-W53"])
        self.assertEqual(body["weeks"][0]["start_date"], "2026-11-30")
        self.assertEqual(body["weeks"][-1]["end_date"], "2027-01-03")
        w50 = next(w for w in body["weeks"] if w["period_key"] == "2026-W50")
        self.assertTrue(w50["is_current_week"])
        self.assertEqual(w50["week_number"], 50)
        self.assertEqual((w50["checklist_done"], w50["checklist_total"]), (1, 3))
        self.assertFalse(body["weeks"][0]["is_current_week"])

        # days only contains Dec 2026 daily plans
        self.assertEqual([d["date"] for d in body["days"]], ["2026-12-11"])
        self.assertEqual((body["days"][0]["checklist_done"], body["days"][0]["checklist_total"]), (1, 2))

        # Cross-year check: 2027-01 starts on Friday of 2026-W53!
        with patch("app.services.period_plan_service.user_today", new=AsyncMock(return_value=date(2027, 1, 2))):
            jan_resp = await self.client.get("/api/plans/periods/overview?month=2027-01")
        self.assertEqual(jan_resp.status_code, 200)
        jan_weeks = jan_resp.json()["weeks"]
        self.assertEqual(jan_weeks[0]["period_key"], "2026-W53")
        self.assertTrue(jan_weeks[0]["is_current_week"])
        self.assertIn("收官", jan_weeks[0]["content"])

    # ------------------------------------------------------------------
    # 4. AI Hierarchical Generation: Prompt Injection + Habit Calibration + Zero DB Tx During LLM
    # ------------------------------------------------------------------
    async def test_ai_hierarchical_generation_injects_upstream_and_habits_and_releases_db_tx(self) -> None:
        now = utc_now_db()
        target_day = date(2026, 12, 11)

        async with self.factory.begin() as db:
            mat = Material(
                id=10,
                user_id=1,
                title="高等线性代数",
                doc_role="textbook",
                dynamic_roadmap_json=json.dumps([
                    {"title": "第一阶段：特征值与对角化", "goal": "掌握谱定理", "days": 10},
                    {"title": "第二阶段：奇异值分解 SVD", "goal": "能推导几何意义", "days": 10},
                ], ensure_ascii=False),
            )
            db.add(mat)
            await db.flush()
            ch = Chapter(id=100, material_id=mat.id, title="第5章 特征值与特征向量", order_index=1, mastery_level=35.0)
            db.add(ch)
            goal = Goal(
                id=20,
                user_id=1,
                material_id=mat.id,
                title="12月底前吃透线性代数核心",
                target_level="能独立推导并讲清楚",
                deadline=date(2026, 12, 31),
                status="active",
                plan_study_days_per_week=5,
            )
            db.add(goal)
            await db.flush()
            today_task = Task(id=201, goal_id=goal.id, title="完成特征值基础习题 5 道", planned_date=target_day, status="pending", estimated_minutes=30)
            overdue_task = Task(id=202, goal_id=goal.id, title="补完第4章正交投影笔记", planned_date=date(2026, 12, 9), status="pending", estimated_minutes=25)
            db.add_all([today_task, overdue_task])

            # Upstream Month, Week, Yesterday plans
            db.add_all([
                PeriodPlan(user_id=1, period_type="month", period_key="2026-11", content="# 11月\n- [ ] 上月遗留：矩阵秩证明"),
                PeriodPlan(user_id=1, period_type="month", period_key="2026-12", content="# 2026年12月\n- [ ] 吃透特征值分解\n- [ ] 攻克 SVD 奇异值分解"),
                PeriodPlan(user_id=1, period_type="week", period_key="2026-W49", content="# W49\n- [x] 行列式\n- [ ] 上周遗留：正交矩阵推导"),
                PeriodPlan(user_id=1, period_type="week", period_key="2026-W50", content="# W50\n- [ ] 本周主线：完成第5章特征值与对角化"),
                DailyPlan(user_id=1, date="2026-12-10", content="# 12-10\n- [x] 复习行列式\n- [ ] 昨日未完：整理相似矩阵反例"),
                # Low 7d completion rate (2/8 = 25% < 55%) -> overload reduction
                DailyPlan(user_id=1, date="2026-12-09", content="- [x] 任务A\n- [ ] 任务B\n- [ ] 任务C"),
                DailyPlan(user_id=1, date="2026-12-08", content="- [ ] 任务D\n- [ ] 任务E\n- [ ] 任务F"),
            ])

            # Availability budget
            db.add(LearningAvailability(
                user_id=1,
                goal_id=goal.id,
                default_minutes=90,
                weekday_minutes={"0": 90, "1": 90, "2": 90, "3": 90, "4": 90, "5": 180, "6": 180},
            ))

            # 14d Pomodoro history: long (>=45m) high interruption (2/3=67%), standard (30m) high completion (4/4=100%)
            for i in range(4):
                db.add(Pomodoro(
                    user_id=1,
                    started_at=now - timedelta(days=i + 1, hours=2),
                    ended_at=now - timedelta(days=i + 1, hours=1, minutes=30),
                    duration=30.0,
                    planned_duration=30.0,
                    actual_duration=30.0,
                    completed=True,
                    record_origin="recorded",
                ))
            for i in range(3):
                interrupted = i < 2
                db.add(Pomodoro(
                    user_id=1,
                    started_at=now - timedelta(days=i + 2, hours=3),
                    ended_at=now - timedelta(days=i + 2, hours=2, minutes=20),
                    duration=50.0,
                    planned_duration=50.0,
                    actual_duration=28.0 if interrupted else 50.0,
                    completed=not interrupted,
                    stop_reason="interrupted" if interrupted else None,
                    record_origin="recorded",
                ))

            # Due reviews, Anki, wrong question
            q = Question(id=301, user_id=1, chapter_id=ch.id, content="证明实对称矩阵不同特征值对应的特征向量正交", question_type="short_answer")
            db.add(q)
            await db.flush()
            wq = WrongQuestion(id=401, user_id=1, question_id=q.id, knowledge_point="实对称矩阵正交性", next_review_at=now - timedelta(hours=2), mastery_status="learning")
            db.add(wq)
            await db.flush()
            db.add(ReviewSchedule(user_id=1, item_type="chapter", item_id=ch.id, scheduled_date=now - timedelta(hours=3), status="pending", is_archived=False))
            db.add(AnkiCard(user_id=1, front="什么是代数重数与几何重数？", back="...", category="线性代数", due_at=now - timedelta(hours=1)))

            # Memory, weak concept, conversation summary
            db.add(UserMemory(user_id=1, memory_key="study_style", memory_value="喜欢先看几何直觉再看代数证明", category="style", status="active", review_status="confirmed", confidence=0.9))
            concept = Concept(id=501, user_id=1, name="谱定理", name_normalized="谱定理", review_status="confirmed")
            db.add(concept)
            await db.flush()
            db.add(UserConceptState(user_id=1, concept_id=concept.id, mastery_estimate=35.0, confidence=0.5, forgetting_risk=0.82, model_version="v1"))
            conv = ChatConversation(id=601, user_id=1, title="线性代数答疑")
            db.add(conv)
            await db.flush()
            db.add(ConversationSummary(
                user_id=1,
                conversation_id=conv.id,
                summary="讨论了实对称矩阵的对角化条件",
                confusions=json.dumps(["分不清正交相似与普通相似的区别"], ensure_ascii=False),
                open_questions=json.dumps(["非对称矩阵何时能对角化？"], ensure_ascii=False),
                todo_items=json.dumps(["对比总结相似对角化充要条件"], ensure_ascii=False),
            ))

        # --- Test Daily Plan AI Generation ---
        fake_day_md = (
            "# 2026-12-11 学习计划\n\n"
            "## 核心执行块（按 25-35 分钟拆解）\n"
            "- [ ] 📖 章节复习：第5章 特征值与特征向量（25分钟）\n"
            "- [ ] 📝 完成特征值基础习题 5 道（30分钟） <!-- task:201:v1 -->\n"
            "- [ ] ⚠️ [逾期2天] 补完第4章正交投影笔记（25分钟） <!-- task:202:v1 -->\n"
            "\n## 晚间费曼复盘\n- [ ] 用自己的话讲清谱定理\n"
        )
        day_provider = _FakeStreamingProvider([fake_day_md[:40], fake_day_md[40:]], db_holder=self.active_sessions)
        with patch("app.services.hierarchical_plan_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=day_provider)):
            day_resp = await self.client.post("/api/plans/generate/2026-12-11")

        self.assertEqual(day_resp.status_code, 200, day_resp.text)
        day_body = day_resp.json()
        self.assertEqual(day_body["generator"], "llm")
        self.assertIsNone(day_body["fallback_reason"])
        self.assertFalse(day_body["saved"])
        self.assertEqual(day_body["date"], "2026-12-11")
        self.assertIn("<!-- task:201:v1 -->", day_body["content"])
        self.assertIn("<!-- task:202:v1 -->", day_body["content"])
        self.assertTrue(day_provider.closed)

        # Verify ZERO open DB transaction during LLM call!
        self.assertEqual(day_provider.tx_states_during_call, [False])
        self.assertEqual(day_provider.calls[0]["method"], "chat_stream")

        # Verify prompt contains month plan, week plan, yesterday carryover, pomodoro 25-40m advice, <55% overload reduction, and due reviews!
        prompt_text = day_provider.calls[0]["messages"][0]["content"]
        self.assertIn("攻克 SVD 奇异值分解", prompt_text)  # month plan
        self.assertIn("完成第5章特征值与对角化", prompt_text)  # week plan
        self.assertIn("整理相似矩阵反例", prompt_text)  # yesterday carryover
        self.assertIn("25-40 分钟", prompt_text)  # pomodoro rhythm calibration
        self.assertIn("减负收敛", prompt_text)  # 7d completion rate < 55%
        self.assertIn("第5章 特征值与特征向量", prompt_text)  # due review
        self.assertIn("Anki 记忆卡复习", prompt_text)  # due anki
        self.assertIn("谱定理", prompt_text)  # weak concept
        self.assertIn("几何直觉", prompt_text)  # confirmed user memory
        self.assertIn("正交相似与普通相似", prompt_text)  # conversation summary confusion
        self.assertIn("相似对角化充要条件", prompt_text)  # conversation summary todo

        cs = day_body["context_sources"]
        self.assertTrue(cs["has_month_plan"])
        self.assertTrue(cs["has_week_plan"])
        self.assertTrue(cs["has_goals"])
        self.assertTrue(cs["has_habits"])
        self.assertTrue(cs["has_due_reviews"])
        notes_joined = " | ".join(cs["habit_notes"])
        self.assertIn("本月计划", notes_joined)
        self.assertIn("本周计划", notes_joined)
        self.assertIn("25–40 分钟", notes_joined)
        self.assertIn("减负收敛", notes_joined)
        self.assertIn("到期复习", notes_joined)

        # --- Test Week Plan AI Generation (with non-streaming fallback to `chat`) ---
        fake_week_md = "# 2026年第50周 (12/07-12/13) 周学习计划\n\n## 本周核心\n- [ ] 完成第5章特征值与对角化\n- [ ] 补完上周正交矩阵推导\n"
        week_provider = _FakeStreamingProvider([fake_week_md], db_holder=self.active_sessions, stream_supported=False)
        with patch("app.services.hierarchical_plan_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=week_provider)):
            week_resp = await self.client.post("/api/plans/periods/generate/week/2026-W50")

        self.assertEqual(week_resp.status_code, 200, week_resp.text)
        week_body = week_resp.json()
        self.assertEqual(week_body["generator"], "llm")
        self.assertEqual(week_body["period_type"], "week")
        self.assertEqual(week_body["period_key"], "2026-W50")
        self.assertFalse(week_body["saved"])
        self.assertEqual(week_provider.tx_states_during_call, [False])
        self.assertEqual(week_provider.calls[0]["method"], "chat")
        week_prompt = week_provider.calls[0]["messages"][0]["content"]
        self.assertIn("吃透特征值分解", week_prompt)  # full parent month plan
        self.assertIn("正交矩阵推导", week_prompt)  # previous week carryover
        self.assertIn("50%", week_prompt)  # previous week 1/2 completion rate
        self.assertIn("完成特征值基础习题", week_prompt)  # this week's task

        # --- Test Month Plan AI Generation ---
        fake_month_md = "# 2026年12月 学习计划\n\n## 核心目标\n- [ ] 12月底前吃透线性代数核心\n- [ ] 完成特征值与 SVD 两阶段\n"
        month_provider = _FakeStreamingProvider([fake_month_md], db_holder=self.active_sessions)
        with patch("app.services.hierarchical_plan_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=month_provider)):
            month_resp = await self.client.post("/api/plans/periods/generate/month/2026-12", json={"mode": "default", "focus_hint": "重视证明推导"})

        self.assertEqual(month_resp.status_code, 200, month_resp.text)
        month_body = month_resp.json()
        self.assertEqual(month_body["generator"], "llm")
        self.assertEqual(month_body["period_type"], "month")
        self.assertEqual(month_provider.tx_states_during_call, [False])
        month_prompt = month_provider.calls[0]["messages"][0]["content"]
        self.assertIn("12月底前吃透线性代数核心", month_prompt)
        self.assertIn("奇异值分解 SVD", month_prompt)
        self.assertIn("矩阵秩证明", month_prompt)
        self.assertIn("重视证明推导", month_prompt)

    # ------------------------------------------------------------------
    # 5. Cold Start (0 History) & Graceful Fallback (No API Key / LLM Error)
    # ------------------------------------------------------------------
    async def test_cold_start_and_no_key_or_llm_error_fall_back_to_rules(self) -> None:
        # User 2 has zero pomodoros, zero daily plans, zero memories, zero AI providers configured — only 1 goal + 1 month plan
        async with self.factory.begin() as db:
            db.add(Goal(user_id=2, title="从零入门 Rust 所有权", status="active", deadline=date(2026, 12, 31)))
            db.add(PeriodPlan(user_id=2, period_type="month", period_key="2026-12", content="# 12月\n- [ ] 完成 Rust Book 前 8 章"))

        # Month generate without API key -> smooth rules fallback
        m_resp = await self.client_b.post("/api/plans/periods/generate/month/2026-12")
        self.assertEqual(m_resp.status_code, 200, m_resp.text)
        m_body = m_resp.json()
        self.assertEqual(m_body["generator"], "rules")
        self.assertIsNotNone(m_body["fallback_reason"])
        self.assertIn("Rust 所有权", m_body["content"])
        self.assertFalse(m_body["context_sources"]["has_habits"])
        self.assertTrue(m_body["context_sources"]["has_goals"])

        # Week generate without API key -> pulls parent month plan into rules draft!
        w_resp = await self.client_b.post("/api/plans/periods/generate/week/2026-W50")
        self.assertEqual(w_resp.status_code, 200, w_resp.text)
        w_body = w_resp.json()
        self.assertEqual(w_body["generator"], "rules")
        self.assertIn("完成 Rust Book 前 8 章", w_body["content"])
        self.assertTrue(w_body["context_sources"]["has_month_plan"])

        # Daily generate when LLM raises RuntimeError -> graceful fallback to rules without 500
        failing_provider = _FakeStreamingProvider(
            [],
            db_holder=self.active_sessions,
            raise_on_call=RuntimeError("upstream 503 secret-api-key-should-not-leak"),
        )
        with patch("app.services.hierarchical_plan_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=failing_provider)):
            d_resp = await self.client_b.post("/api/plans/generate/2026-12-11")
        self.assertEqual(d_resp.status_code, 200, d_resp.text)
        d_body = d_resp.json()
        self.assertEqual(d_body["generator"], "rules")
        self.assertIsNotNone(d_body["fallback_reason"])
        self.assertNotIn("secret-api-key", d_body["fallback_reason"])
        self.assertIn("完成 Rust Book 前 8 章", d_body["content"])
        self.assertTrue(failing_provider.closed)


if __name__ == "__main__":
    unittest.main()
