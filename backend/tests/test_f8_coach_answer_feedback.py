"""F8: isolated SQLite, real persistence/projections, no model/network calls."""
import asyncio
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, _configure_sqlite_connection
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.question import WrongQuestion
from app.models.user import User
from app.services.coach_answer_feedback import (
    execute_coach_practice_tool, list_coach_practice_feedback, record_coach_practice_result, undo_coach_practice,
)
from app.services.learner_model_service import recompute_concept_state, record_evidence
from app.services.learning_event_service import record_learning_event
from app.services.projection_outbox_service import replay_projections
from app.utils.utc import utc_now_db
from app.ai.codecs import ChatCompletionsCodec
from app.ai.codecs.base import NormalizedEvent
from app.ai.model_profile import resolve_profile
from app.ai.turn_runtime import run_turn
from app.services.tool_registry import COACH_PRACTICE_TOOLS


class CoachAnswerFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'f8.db'}")
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.turn = str(uuid.uuid4())
        async with self.sessions() as db:
            a = User(username="f8-owner", email="f8@test.invalid", hashed_password="hash")
            b = User(username="f8-other", email="f8-other@test.invalid", hashed_password="hash")
            db.add_all([a, b])
            await db.flush()
            self.uid, self.other = a.id, b.id
            material = Material(user_id=a.id, title="Math")
            concept = Concept(user_id=a.id, name="Dot product", name_normalized="dot product")
            conv = ChatConversation(user_id=a.id)
            db.add_all([material, concept, conv])
            await db.flush()
            chapter = Chapter(material_id=material.id, title="Vectors", content="点积是对应分量相乘再求和。", mastery_level=17)
            db.add(chapter)
            await db.flush()
            self.cid, self.chapter_id, self.conv = concept.id, chapter.id, conv.id
            db.add(ConceptLink(user_id=a.id, concept_id=concept.id, target_type="chapter", target_id=chapter.id))
            prior = ChatMessage(conversation_id=conv.id, role="assistant",
                                content="练习：请解释点积的计算方法。", status="completed")
            db.add(prior)
            await db.flush()
            current = ChatMessage(conversation_id=conv.id, role="user", turn_id=self.turn,
                                  content="我会先逐对相乘，最后把乘积加起来。", status="completed")
            db.add(current)
            db.add(ChatTurn(id=self.turn, user_id=a.id, conversation_id=conv.id,
                            request_hash="f8-test", status="streaming", updated_at=utc_now_db()))
            await db.flush()
            self.prior, self.current = prior.id, current.id
            await db.commit()
        self.args = dict(question="请解释点积的计算方法。", user_answer="我会先逐对相乘，最后把乘积加起来。",
                         verdict="correct", concept="dot product", chapter_id=self.chapter_id,
                         reference_answer="对应分量相乘再求和。", reference_quote="点积是对应分量相乘再求和。",
                         confidence="high")

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def record(self, db, **changes):
        return await record_coach_practice_result(
            db, self.uid, self.conv, self.turn, {**self.args, **changes})

    async def test_high_confidence_with_real_quote_is_feedback_only_even_on_replay(self):
        async with self.sessions() as db:
            first = await self.record(db, reference_answer="完全不相干的参考答案")
            second = await self.record(db, question="点积的计算方法。")
            self.assertEqual(first["event_id"], second["event_id"])
            await replay_projections(db, self.uid, concept_id=self.cid)
            self.assertIsNone(await db.get(UserConceptState, (self.uid, self.cid)))
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)
            self.assertTrue(first["recorded"])
            self.assertFalse(first["durable_diagnostic_allowed"])
            self.assertEqual(first["verdict"], "correct")
            self.assertIsNone(first["evidence_id"])
            event = await db.get(LearningEvent, first["event_id"])
            self.assertEqual(event.event_data["user_answer"], self.args["user_answer"])
            for data in (first, event.event_data):
                self.assertEqual(data["hint_exposure"], "unknown")
                self.assertEqual(data["verification"], "unverified")
            self.assertIsNone(first["mastery_before"])
            self.assertIsNone(first["mastery_after"])
            self.assertIsNone(first["progress_after"])
            self.assertEqual((await db.get(Chapter, self.chapter_id)).mastery_level, 17)
            self.assertEqual(len(await list_coach_practice_feedback(db, self.uid, self.conv)), 1)

    async def test_registered_tool_runs_without_draft_and_returns_durable_record(self):
        calls = 0
        records = []
        arguments = {**self.args, "facets": [{"facet": "mechanism", "attributed_to": "learner",
                                              "verdict": "covered", "evidence_quote": "先逐对相乘，最后把乘积加起来"}]}
        provider = SimpleNamespace(codec=ChatCompletionsCodec(), model="fake-model",
            model_profile=resolve_profile("", "fake-model"), record_last_usage=lambda **kw: None)

        async def transport(provider, codec, body):
            nonlocal calls
            calls += 1
            if calls == 1:
                yield NormalizedEvent("ToolCallDone", {"id": "f8-call", "name": "record_practice_result",
                                                       "arguments": arguments})
                yield NormalizedEvent("Stop", {"reason": "tool_use"})
            else:
                yield NormalizedEvent("TextDelta", {"text": "✅ 正确"})
                yield NormalizedEvent("Stop", {"reason": "end"})

        async def execute(name, args):
            return await execute_coach_practice_tool(self.uid, self.conv, self.turn, args,
                                                     sessionmaker=self.sessions)

        chunks = [item async for item in run_turn(provider=provider,
            messages=[{"role": "user", "content": self.args["user_answer"]}],
            system_prompt="test", user_id=self.uid, execute=execute,
            enabled_tools=COACH_PRACTICE_TOOLS, stream_transport=transport, records=records)]
        self.assertEqual(records[0]["status"], "ok")
        self.assertIn("✅ 正确", chunks)
        self.assertFalse(any(isinstance(item, dict) and item.get("type") == "draft_created" for item in chunks))
        async with self.sessions() as db:
            feedback, = await list_coach_practice_feedback(db, self.uid, self.conv)
            self.assertTrue(feedback["durable_diagnostic_allowed"])
            self.assertEqual(feedback["facets"][0]["evidence_quote"], arguments["facets"][0]["evidence_quote"])

    async def test_concurrent_rephrased_tool_calls_keep_one_answer(self):
        results = await asyncio.gather(*[
            execute_coach_practice_tool(self.uid, self.conv, self.turn,
                {**self.args, "question": question}, sessionmaker=self.sessions)
            for question in [self.args["question"], "点积的计算方法。"]
        ])
        self.assertEqual(results[0]["event_id"], results[1]["event_id"])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)
            self.assertEqual(len(await list_coach_practice_feedback(db, self.uid, self.conv)), 1)

    async def test_ordinary_chat_and_questions_never_record(self):
        async with self.sessions() as db:
            user = await db.get(ChatMessage, self.current)
            user.content = "为什么点积这样计算？"
            await db.flush()
            self.assertFalse((await self.record(db, user_answer=user.content))["recorded"])
            user.content = self.args["user_answer"]
            prior = await db.get(ChatMessage, self.prior)
            prior.content = "今天心情好吗？"
            await db.flush()
            self.assertFalse((await self.record(db, question=prior.content))["recorded"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearningEvent)), 0)

    async def test_assistant_answer_and_invented_question_cannot_be_user_evidence(self):
        async with self.sessions() as db:
            self.assertFalse((await self.record(db, user_answer="AI提供了这个答案"))["recorded"])
            self.assertFalse((await self.record(db, question="没有问过这个问题"))["recorded"])
            self.assertFalse((await self.record(db, question="  "))["recorded"])
            self.assertFalse((await self.record(db, user_answer="  "))["recorded"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearningEvent)), 0)
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)

    async def test_missing_turn_or_wrong_owner_rejected(self):
        async with self.sessions() as db:
            for owner, turn in [(self.other, self.turn), (self.uid, "missing")]:
                with self.assertRaises(HTTPException) as error:
                    await record_coach_practice_result(db, owner, self.conv, turn, self.args)
                self.assertEqual(error.exception.status_code, 404)

    async def test_foreign_chapter_rejected(self):
        async with self.sessions() as db:
            material = Material(user_id=self.other, title="Private")
            db.add(material)
            await db.flush()
            chapter = Chapter(material_id=material.id, title="Private")
            db.add(chapter)
            await db.flush()
            with self.assertRaises(HTTPException):
                await self.record(db, chapter_id=chapter.id)

    async def test_unknown_concept_is_event_only_and_can_be_undone(self):
        async with self.sessions() as db:
            result = await self.record(db, concept="Unknown")
            self.assertIsNone(result["evidence_id"])
            self.assertEqual(result["mastery_reason"], "unmatched_concept")
            undone = await undo_coach_practice(db, self.uid, event_id=result["event_id"])
            self.assertTrue(undone["revoked"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)

    async def test_low_confidence_unverified_reference_or_unlinked_concept_only_event(self):
        for change in [{"confidence": "low"}, {"reference_quote": "made up"},
                       {"chapter_id": None}, {"reference_answer": None}]:
            async with self.sessions() as db:
                result = await self.record(db, **change)
                self.assertIsNone(result["evidence_id"])
                self.assertIsNone(result["mastery_after"])
                await db.rollback()
        async with self.sessions() as db:
            links = (await db.scalars(select(ConceptLink))).all()
            for link in links:
                await db.delete(link)
            await db.flush()
            self.assertIsNone((await self.record(db))["evidence_id"])

    async def test_wrong_answer_does_not_write_mistake_book_or_review_schedule(self):
        async with self.sessions() as db:
            past = await record_learning_event(db, self.uid, "practice.answer", source="quiz",
                payload={"concept_id": self.cid, "hint_exposure": "none", "score": 1})
            await record_evidence(db, self.uid, self.cid, "answer", score=1, reliability=1,
                source_event_id=past["id"], source_type="quiz", dimension="objective_answer")
            result = await self.record(db, verdict="wrong")
            self.assertEqual(result["verdict"], "wrong")
            self.assertIsNone(result["evidence_id"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(WrongQuestion)), 0)
            undone = await undo_coach_practice(db, self.uid, event_id=result["event_id"])
            self.assertTrue(undone["revoked"])
            self.assertTrue((await self.record(db))["revoked"])
            remaining = (await db.scalars(select(LearnerEvidence))).one()
            self.assertEqual(remaining.source_event_id, past["id"])
            state = await db.get(UserConceptState, (self.uid, self.cid))
            self.assertEqual((state.attempt_count, state.correct_count, state.mastery_estimate), (1, 1, 100))

    async def legacy_feedback(self, db):
        """Reproduce the old event/evidence link for the existing undo API."""
        result = await self.record(db)
        event = await db.get(LearningEvent, result["event_id"])
        legacy = await record_evidence(db, self.uid, self.cid, "answer", score=1, reliability=.5,
            source_event_id=event.id, source_type="coach_chat")
        event.event_data = {**event.event_data, "assessment_version": "coach-practice-v1",
                            "evidence_id": legacy["evidence"]["id"], "progress_after": {"observed_concepts": 1}}
        await db.flush()
        return await self.record(db)

    async def test_undo_removes_evidence_recomputes_and_retry_cannot_resurrect_it(self):
        async with self.sessions() as db:
            result = await self.legacy_feedback(db)
            state = await recompute_concept_state(db, self.uid, self.cid)
            self.assertEqual(state["attempt_count"], 0)
            undone = await undo_coach_practice(db, self.uid, evidence_id=result["evidence_id"])
            repeated = await undo_coach_practice(db, self.uid, evidence_id=result["evidence_id"])
            self.assertTrue(undone["revoked"])
            self.assertEqual(undone, repeated)
            # Undo plays the change backwards: the recorded state becomes "before".
            self.assertEqual(undone["progress_before"], result["progress_after"])
            self.assertEqual(undone["progress_after"]["observed_concepts"], 0)
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)
            state = await db.get(UserConceptState, (self.uid, self.cid))
            self.assertEqual(state.attempt_count, 0)
            self.assertTrue((await self.record(db))["revoked"])
            await replay_projections(db, self.uid, concept_id=self.cid)
            self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)
            audit = await db.scalar(select(LearningEvent).where(LearningEvent.event_type == "practice.revoked"))
            self.assertEqual(set(audit.event_data), {"event_id", "evidence_id"})
            await db.commit()
        async with self.sessions() as db:
            self.assertTrue((await list_coach_practice_feedback(db, self.uid, self.conv))[0]["revoked"])

    async def test_undo_and_list_are_owner_scoped(self):
        async with self.sessions() as db:
            result = await self.legacy_feedback(db)
            with self.assertRaises(HTTPException):
                await undo_coach_practice(db, self.other, evidence_id=result["evidence_id"])
            with self.assertRaises(HTTPException):
                await list_coach_practice_feedback(db, self.other, self.conv)
            evidence = await db.get(LearnerEvidence, result["evidence_id"])
            evidence.source_type = "quiz"
            original = await db.get(LearningEvent, result["event_id"])
            original.source = "quiz"
            await db.flush()
            with self.assertRaises(HTTPException):
                await undo_coach_practice(db, self.uid, evidence_id=result["evidence_id"])
            self.assertIsNotNone(await db.get(LearnerEvidence, result["evidence_id"]))
