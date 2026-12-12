"""Stage A: diagnostic -> draft -> explicit confirmed roadmap version."""
from __future__ import annotations

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.chat import ChatConversation
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.learning_roadmap import DiagnosticRun, LearningRoadmapVersion
from app.models.user import User
from app.services.roadmap_diagnostic_service import (
    RoadmapDiagnosticConflict,
    clean_json_block,
    complete_diagnostic,
    next_question,
    start_diagnostic,
    submit_answer,
)
from app.services.roadmap_version_service import (
    RoadmapVersionConflict,
    confirm_draft,
    create_draft,
    current_view,
)


class FakeProvider:
    model = "fake-coach"
    max_output_tokens = 1000

    def supports_structured_output(self):
        return False

    async def chat(self, messages, system_prompt=None, temperature=0.1):
        return '{"verdict":"correct","score":0.95,"feedback":"核心解释基本正确，但仍需实操验证。"}'


class StageATests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'stage-a.sqlite3'}"
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            db.add_all([
                User(username="alice-stage-a", email="alice-stage-a@example.test",
                     hashed_password="hash", is_active=True),
                User(username="bob-stage-a", email="bob-stage-a@example.test",
                     hashed_password="hash", is_active=True),
            ])
            await db.flush()
            users = (await db.scalars(select(User).order_by(User.id))).all()
            self.alice, self.bob = int(users[0].id), int(users[1].id)
            db.add_all([
                Goal(user_id=self.alice, title="AI Agent 应用开发", status="active"),
                Goal(user_id=self.bob, title="AI Agent 应用开发", status="active"),
            ])
            await db.commit()
            goals = (await db.scalars(select(Goal).order_by(Goal.id))).all()
            self.alice_goal, self.bob_goal = int(goals[0].id), int(goals[1].id)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def _draft_and_confirm_ai(self):
        async with self.sessions() as db:
            run = await start_diagnostic(db, self.alice, self.alice_goal)
            question = await next_question(db, self.alice, run["id"])
            await submit_answer(
                db, self.alice, run["id"],
                node_key=question["node_key"],
                answer="不知道",
                hint_used=False,
                client_answer_id=str(uuid.uuid4()),
            )
            await complete_diagnostic(db, self.alice, run["id"])
            draft = await create_draft(
                db, self.alice,
                goal_id=self.alice_goal,
                diagnostic_run_id=run["id"],
                use_ai_summary=False,
            )
            confirmed = await confirm_draft(
                db, self.alice, draft["id"],
                expected_revision=draft["revision"],
                preview_hash=draft["preview_hash"],
                auto_shift_unlocked=False,
            )
            await db.commit()
            return run, draft, confirmed

    async def test_unknown_answer_is_audited_but_never_fake_mastery(self):
        async with self.sessions() as db:
            run = await start_diagnostic(db, self.alice, self.alice_goal)
            same = await start_diagnostic(db, self.alice, self.alice_goal)
            self.assertEqual(run["id"], same["id"])
            question = await next_question(db, self.alice, run["id"])
            result = await submit_answer(
                db, self.alice, run["id"],
                node_key=question["node_key"],
                answer="不知道",
                hint_used=False,
                client_answer_id=str(uuid.uuid4()),
            )
            await db.commit()
            self.assertEqual(result["evaluation"]["verdict"], "incorrect")
            self.assertFalse(result["evidence_recorded"])
            event = await db.scalar(select(LearningEvent).where(
                LearningEvent.user_id == self.alice,
                LearningEvent.event_type == "roadmap.diagnostic.answer",
            ))
            self.assertIsNotNone(event)
            self.assertEqual(event.event_data["answer"], "不知道")
            self.assertEqual(await db.scalar(
                select(func.count()).select_from(LearnerEvidence)
            ), 0)

            draft = await create_draft(
                db, self.alice,
                goal_id=self.alice_goal,
                diagnostic_run_id=run["id"],
                use_ai_summary=False,
            )
            first = draft["route"]["stages"][0]["nodes"][0]
            self.assertEqual(first["status"], "learning")
            self.assertEqual(first["diagnostic_evidence"]["verdict"], "incorrect")
            self.assertEqual(draft["diff"]["added_node_keys"][0], first["key"])
            self.assertFalse(draft["diff"]["direction_changed"])

    async def test_model_grade_is_capped_below_mastery_threshold(self):
        async with self.sessions() as db:
            db.add(Concept(
                user_id=self.alice,
                name="项目架构",
                name_normalized="项目架构",
                review_status="confirmed",
                source="manual",
                mastery=0,
            ))
            await db.commit()
            run = await start_diagnostic(db, self.alice, self.alice_goal)
            question = await next_question(db, self.alice, run["id"])
            with patch(
                "app.services.roadmap_diagnostic_service.AIProviderFactory.create_provider",
                new=AsyncMock(return_value=FakeProvider()),
            ):
                result = await submit_answer(
                    db, self.alice, run["id"],
                    node_key=question["node_key"],
                    answer="我会先画输入、状态、工具调用和失败恢复的数据流，再针对关键边界写测试。",
                    hint_used=False,
                    client_answer_id=str(uuid.uuid4()),
                )
            await db.commit()
            self.assertTrue(result["evidence_recorded"])
            evidence = await db.scalar(select(LearnerEvidence).where(
                LearnerEvidence.user_id == self.alice,
            ))
            self.assertIsNotNone(evidence)
            # The feedback still carries the model's confidence, but its weight
            # as an independent capability observation must be zero.
            self.assertEqual(result["evaluation"]["reliability"], 0.65)
            self.assertEqual(float(evidence.reliability), 0)
            self.assertEqual(evidence.evidence_category, "indirect")
            self.assertEqual(evidence.payload["verification"], "unverified")
            self.assertFalse(evidence.payload["independent"])
            route = await current_view(db, self.alice, goal_id=self.alice_goal)
            node = next(
                n for s in route["stages"] for n in s["nodes"]
                if n["key"] == question["node_key"]
            )
            self.assertNotEqual(node["status"], "mastered")

    async def test_confirm_freezes_direction_and_creates_no_tasks(self):
        _, draft, confirmed = await self._draft_and_confirm_ai()
        self.assertEqual(confirmed["status"], "active")
        self.assertEqual(confirmed["direction_key"], "ai_application")
        self.assertFalse(confirmed["auto_shift_unlocked"])
        async with self.sessions() as db:
            route = await current_view(db, self.alice, goal_id=self.alice_goal)
            self.assertTrue(route["confirmed"])
            self.assertEqual(route["direction"]["key"], "ai_application")
            self.assertFalse(route["direction"]["is_preview"])
            self.assertEqual(route["active_version"]["id"], confirmed["id"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(Task)), 0)
            db.add(Task(goal_id=self.alice_goal, title="FastAPI", status="pending"))
            await db.commit()
            with_task = await current_view(db, self.alice, goal_id=self.alice_goal)
            fastapi = next(n for s in with_task["stages"] for n in s["nodes"] if n["key"] == "python-fastapi")
            self.assertEqual(fastapi["task_count"], 1)

            goal = await db.get(Goal, self.alice_goal)
            goal.title = "英语口语"
            await db.commit()
            route_after_title_change = await current_view(db, self.alice, goal_id=self.alice_goal)
            self.assertEqual(route_after_title_change["direction"]["key"], "ai_application")
            self.assertEqual(route_after_title_change["active_version"]["id"], confirmed["id"])
            fastapi_after = next(n for s in route_after_title_change["stages"] for n in s["nodes"] if n["key"] == "python-fastapi")
            self.assertEqual(fastapi_after["task_count"], 1)

    async def test_direction_change_requires_explicit_ack_and_archives_old_version(self):
        _, _, first = await self._draft_and_confirm_ai()
        async with self.sessions() as db:
            run = await start_diagnostic(
                db, self.alice, self.alice_goal, direction_key="english",
            )
            draft = await create_draft(
                db, self.alice,
                goal_id=self.alice_goal,
                diagnostic_run_id=run["id"],
                use_ai_summary=False,
            )
            self.assertTrue(draft["diff"]["direction_changed"])
            self.assertEqual(draft["diff"]["from_direction"], "ai_application")
            self.assertEqual(draft["diff"]["to_direction"], "english")
            with self.assertRaises(RoadmapVersionConflict) as cm:
                await confirm_draft(
                    db, self.alice, draft["id"],
                    expected_revision=draft["revision"],
                    preview_hash=draft["preview_hash"],
                    auto_shift_unlocked=True,
                    direction_change_acknowledged=False,
                )
            self.assertEqual(cm.exception.code, "DIRECTION_CHANGE_REQUIRES_ACK")
            second = await confirm_draft(
                db, self.alice, draft["id"],
                expected_revision=draft["revision"],
                preview_hash=draft["preview_hash"],
                auto_shift_unlocked=True,
                direction_change_acknowledged=True,
            )
            await db.commit()
            self.assertEqual(second["direction_key"], "english")
            previous = await db.get(LearningRoadmapVersion, first["id"])
            self.assertEqual(previous.status, "archived")
            active = await current_view(db, self.alice, goal_id=self.alice_goal)
            self.assertEqual(active["direction"]["key"], "english")
            self.assertTrue(active["active_version"]["auto_shift_unlocked"])

    async def test_goal_change_after_preview_blocks_confirmation(self):
        async with self.sessions() as db:
            draft = await create_draft(
                db, self.alice,
                goal_id=self.alice_goal,
                diagnostic_run_id=None,
                use_ai_summary=False,
            )
            goal = await db.get(Goal, self.alice_goal)
            goal.description = "changed after preview"
            await db.flush()
            with self.assertRaises(RoadmapVersionConflict) as cm:
                await confirm_draft(
                    db, self.alice, draft["id"],
                    expected_revision=draft["revision"],
                    preview_hash=draft["preview_hash"],
                    auto_shift_unlocked=False,
                )
            self.assertEqual(cm.exception.code, "GOAL_CHANGED")

    async def test_other_user_cannot_read_or_reuse_diagnostic_and_draft(self):
        async with self.sessions() as db:
            run = await start_diagnostic(db, self.alice, self.alice_goal)
            with self.assertRaises(HTTPException) as cm:
                await next_question(db, self.bob, run["id"])
            self.assertEqual(cm.exception.status_code, 404)
            draft = await create_draft(
                db, self.alice,
                goal_id=self.alice_goal,
                diagnostic_run_id=run["id"],
                use_ai_summary=False,
            )
            with self.assertRaises(HTTPException) as cm2:
                await create_draft(
                    db, self.bob,
                    goal_id=self.bob_goal,
                    diagnostic_run_id=run["id"],
                    use_ai_summary=False,
                )
            self.assertEqual(cm2.exception.status_code, 404)

    async def test_foreign_chat_conversation_cannot_be_attached_to_diagnostic(self):
        async with self.sessions() as db:
            convo = ChatConversation(user_id=self.bob, title="Bob private conversation")
            db.add(convo)
            await db.commit()
            with self.assertRaises(HTTPException) as cm:
                await start_diagnostic(
                    db, self.alice, self.alice_goal, conversation_id=int(convo.id),
                )
            self.assertEqual(cm.exception.status_code, 404)
            self.assertEqual(await db.scalar(select(func.count()).select_from(DiagnosticRun)), 0)

    def test_fenced_model_json_is_parsed_without_relaxing_schema(self):
        parsed = clean_json_block('```json\n{"verdict":"partial","score":0.5,"feedback":"needs more"}\n```')
        self.assertEqual(parsed["verdict"], "partial")
        self.assertEqual(parsed["score"], 0.5)

    async def test_automatic_end_records_one_completion_event(self):
        async with self.sessions() as db:
            started = await start_diagnostic(db, self.alice, self.alice_goal)
            row = await db.get(DiagnosticRun, started["id"])
            coverage = dict(row.coverage)
            for key in coverage["_meta"]["node_order"]:
                coverage[key] = {"status": "answered"}
            row.coverage = coverage
            result = await next_question(db, self.alice, started["id"])
            self.assertTrue(result["done"])
            events = (await db.scalars(select(LearningEvent).where(
                LearningEvent.user_id == self.alice,
                LearningEvent.event_type == "roadmap.diagnostic.completed",
            ))).all()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].event_data["answered"], result["progress"]["total"])

    async def test_active_diagnostic_cannot_silently_switch_direction(self):
        async with self.sessions() as db:
            await start_diagnostic(db, self.alice, self.alice_goal, direction_key="ai_application")
            with self.assertRaises(RoadmapDiagnosticConflict) as cm:
                await start_diagnostic(db, self.alice, self.alice_goal, direction_key="english")
            self.assertEqual(cm.exception.code, "ACTIVE_DIAGNOSTIC_DIRECTION_MISMATCH")
            self.assertEqual(await db.scalar(select(func.count()).select_from(DiagnosticRun)), 1)
