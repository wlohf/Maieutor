"""F3/D2: durable active quizzes never consume formal review opportunities."""
import asyncio
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import httpx
from fastapi import FastAPI, Header
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
import app.models
from app.auth import get_current_user
from app.database import Base, get_db
from app.models.chapter_quiz import ChapterQuizAttempt
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.question import ReviewSchedule, WrongQuestion
from app.models.session import StudySession
from app.models.user import User
from app.routers.chapter_quiz import router
from app.services import chapter_quiz_service as service
from app.services.projection_outbox_service import replay_projections
from app.utils.utc import utc_now_db

class ChapterQuizTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine("sqlite+aiosqlite:///" + str(Path(self.temp.name) / "quiz.db"))
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        app = FastAPI()
        app.include_router(router)
        async def db_dep():
            async with self.factory() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
        async def user_dep(x_user: int = Header()):
            return SimpleNamespace(id=x_user)
        app.dependency_overrides[get_db] = db_dep
        app.dependency_overrides[get_current_user] = user_dep
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        async with self.factory.begin() as db:
            a = User(username="quiz-owner", email="quiz-owner@example.test", hashed_password="hash")
            b = User(username="quiz-other", email="quiz-other@example.test", hashed_password="hash")
            db.add_all([a, b]); await db.flush()
            self.uid, self.other = a.id, b.id
            m = Material(user_id=a.id, title="Physics")
            db.add(m); await db.flush()
            c = Chapter(material_id=m.id, title="Energy", content="Energy is conserved. Kinetic energy depends on mass and speed.")
            db.add(c); await db.flush(); self.chapter = c.id
            concept = Concept(user_id=a.id, name="Energy", name_normalized="energy")
            db.add(concept); await db.flush(); self.concept = concept.id
            db.add(ConceptLink(user_id=a.id, concept_id=concept.id, target_type="chapter", target_id=c.id))
        self.questions = [{"index": i, "question": f"Question {i}", "reference_answer": f"Reference {i}",
                           "concept_id": self.concept} for i in range(3)]
        self.grade = {"feedback": "Revisit conservation.", "items": [
            {"index": 0, "verdict": "correct", "score": 100, "explanation": "Accurate"},
            {"index": 1, "verdict": "partial", "score": 50, "explanation": "Missing condition"},
            {"index": 2, "verdict": "wrong", "score": 0, "explanation": "Conservation is missing"}]}
        self.provider = SimpleNamespace(model="test-model", chat=AsyncMock(side_effect=[
            json.dumps({"questions": self.questions}), json.dumps(self.grade)]))
        self.stub = patch.object(service, "_provider", AsyncMock(return_value=(self.provider, "English")))
        self.stub.start()
        self.headers = {"x-user": str(self.uid)}
        self.answers = {"0": "first", "1": "second", "2": "third"}

    async def asyncTearDown(self):
        self.stub.stop()
        await self.client.aclose()
        await self.engine.dispose()
        self.temp.cleanup()

    async def start(self, key=None, **kwargs):
        return await self.client.post(f"/api/quiz/chapters/{self.chapter}/start", headers=self.headers,
            json={"attempt_id": key or str(uuid4()), **kwargs})

    async def submit(self, row_id, answers=None, headers=None):
        return await self.client.post(f"/api/quiz/attempts/{row_id}/submit", headers=headers or self.headers,
            json={"answers": answers or self.answers})

    async def test_start_and_replay_are_durable_without_any_formal_review(self):
        key = str(uuid4())
        first = await self.start(key); self.assertEqual(first.status_code, 200, first.text)
        row = first.json(); self.assertEqual(row["status"], "ready")
        self.assertEqual(len(row["questions"]), 3); self.assertNotIn("reference_answer", row["questions"][0])
        again = await self.start(key); self.assertEqual(again.json()["id"], row["id"])
        got = await self.client.get(f"/api/quiz/attempts/{row['id']}", headers=self.headers)
        self.assertEqual(got.json()["questions"], row["questions"])
        async with self.factory() as db:
            self.assertEqual(await db.scalar(select(func.count(ChapterQuizAttempt.id))), 1)
            self.assertEqual(await db.scalar(select(func.count(ReviewSchedule.id))), 0)
            self.assertEqual(await db.scalar(select(func.count(LearningEvent.id))), 0)
        self.assertEqual(self.provider.chat.await_count, 1)

    async def test_submission_keeps_future_due_and_dedupes_feedback_and_mistakes(self):
        due = utc_now_db() + timedelta(days=3)
        async with self.factory.begin() as db:
            schedule = ReviewSchedule(user_id=self.uid, item_type="chapter", item_id=self.chapter, scheduled_date=due, status="pending")
            db.add(schedule); await db.flush(); schedule_id = schedule.id
        row = (await self.start()).json()
        first = await self.submit(row["id"]); self.assertEqual(first.status_code, 200, first.text)
        result = first.json()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["score"], 50)
        self.assertEqual([i["verdict"] for i in result["result"]["items"]], ["correct", "partial", "wrong"])
        self.assertIsNone(result["result"]["mastery_after"])
        replay = await self.submit(row["id"]); self.assertEqual(replay.json()["result"], result["result"])
        changed = await self.submit(row["id"], {**self.answers, "0": "changed"})
        self.assertEqual(changed.status_code, 409)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(select(func.count(ReviewSchedule.id))), 1)
        path = f"/api/quiz/attempts/{row['id']}/wrong-questions"
        added = await self.client.post(path, headers=self.headers, json={"indexes": [1, 2]})
        repeated = await self.client.post(path, headers=self.headers, json={"indexes": [1, 2]})
        self.assertEqual(added.json()["wrong_question_ids"], repeated.json()["wrong_question_ids"])
        async with self.factory() as db:
            self.assertEqual((await db.get(ReviewSchedule, schedule_id)).scheduled_date, due)
            self.assertEqual(await db.scalar(select(func.count(ReviewSchedule.id))), 3)
            self.assertEqual(await db.scalar(select(func.count(WrongQuestion.id))), 2)
            events = (await db.scalars(select(LearningEvent))).all()
            self.assertEqual(sum(e.event_type == "practice.answered" for e in events), 1)
            self.assertFalse(any(e.event_type in ("review.completed", "review.scheduled") for e in events))
            self.assertEqual(await db.scalar(select(func.count(LearnerEvidence.id))), 0)
        self.assertEqual(self.provider.chat.await_count, 2)

    async def test_ai_full_marks_are_feedback_only_even_on_replay(self):
        grade = {"feedback": "Independently mastered.", "items": [
            {**item, "verdict": "correct", "score": 100} for item in self.grade["items"]]}
        self.provider.chat.side_effect = [json.dumps({"questions": self.questions}), json.dumps(grade)]
        row = (await self.start()).json()
        blank = await self.submit(row["id"], {**self.answers, "1": "  "})
        self.assertEqual(blank.status_code, 422)
        self.assertEqual(self.provider.chat.await_count, 1)
        result = (await self.submit(row["id"])).json()["result"]
        self.assertEqual(result["score"], 100)
        self.assertEqual(result["feedback"], grade["feedback"])
        async with self.factory() as db:
            await replay_projections(db, self.uid)
            state = await db.get(UserConceptState, (self.uid, self.concept))
            self.assertIsNone(state)
            self.assertEqual(await db.scalar(select(func.count(LearnerEvidence.id))), 0)
            event = await db.scalar(select(LearningEvent).where(LearningEvent.event_type == "practice.answered"))
            for data in (result, event.event_data):
                self.assertEqual(data["hint_exposure"], "unknown")
                self.assertEqual(data["verification"], "unverified")
            self.assertEqual(result["progress_after"]["observed_concepts"], 0)

    async def test_failed_generation_and_grading_are_retryable_preserving_answers(self):
        self.provider.chat.side_effect = [RuntimeError("unavailable"), json.dumps({"questions": self.questions}),
                                          RuntimeError("unavailable"), json.dumps(self.grade)]
        key = str(uuid4())
        failed = (await self.start(key)).json(); self.assertEqual(failed["status"], "generation_failed")
        row = (await self.start(key)).json(); self.assertEqual(row["id"], failed["id"])
        grade = (await self.submit(row["id"])).json(); self.assertEqual(grade["status"], "grading_failed")
        self.assertIsNone(grade["score"])
        got = (await self.client.get(f"/api/quiz/attempts/{row['id']}", headers=self.headers)).json()
        self.assertEqual(got["answers"], self.answers)
        retry = (await self.submit(row["id"])).json(); self.assertEqual(retry["status"], "completed")

    async def test_foreign_owner_session_and_answer_validation(self):
        foreign = {"x-user": str(self.other)}
        hidden = await self.client.post(f"/api/quiz/chapters/{self.chapter}/start", headers=foreign, json={"attempt_id": str(uuid4())})
        self.assertEqual(hidden.status_code, 404)
        async with self.factory.begin() as db:
            session = StudySession(user_id=self.other, chapter_id=self.chapter)
            db.add(session); await db.flush(); sid = session.id
        self.assertEqual((await self.start(study_session_id=sid)).status_code, 404)
        row = (await self.start()).json()
        for suffix, method, body in [("", "GET", None), ("/submit", "POST", {"answers": self.answers}),
                                    ("/wrong-questions", "POST", {"indexes": [1]})]:
            response = await self.client.request(method, f"/api/quiz/attempts/{row['id']}{suffix}", headers=foreign, json=body)
            self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.submit(row["id"], {"0": "x" * 501, "1": "a", "2": "b"})).status_code, 422)
        saved = await self.client.put(f"/api/quiz/attempts/{row['id']}/answers", headers=self.headers, json={"answers": {"0": "draft"}})
        self.assertEqual(saved.json()["answers"], {"0": "draft"})

    async def test_concurrent_start_same_attempt_calls_model_once(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def chat(*args, **kwargs):
            entered.set(); await release.wait()
            return json.dumps({"questions": self.questions})
        self.provider.chat.side_effect = chat
        key = str(uuid4())
        task = asyncio.create_task(self.start(key))
        await asyncio.wait_for(entered.wait(), 3)
        replay = await self.start(key)
        self.assertEqual(replay.json()["status"], "generating")
        release.set()
        result = await task
        self.assertEqual(result.json()["id"], replay.json()["id"])
        self.assertEqual(self.provider.chat.await_count, 1)

    async def test_concurrent_submit_same_attempt_records_one_result(self):
        row = (await self.start()).json()
        entered, release = asyncio.Event(), asyncio.Event()
        async def chat(*args, **kwargs):
            entered.set(); await release.wait()
            return json.dumps(self.grade)
        self.provider.chat.side_effect = chat
        task = asyncio.create_task(self.submit(row["id"]))
        await asyncio.wait_for(entered.wait(), 3)
        replay = await self.submit(row["id"])
        self.assertEqual(replay.json()["status"], "grading")
        release.set()
        result = await task
        self.assertEqual(result.json()["status"], "completed")
        async with self.factory() as db:
            self.assertEqual(await db.scalar(select(func.count(LearningEvent.id)).where(
                LearningEvent.event_type == "practice.answered")), 1)
            self.assertEqual(await db.scalar(select(func.count(LearnerEvidence.id))), 0)
        self.assertEqual(self.provider.chat.await_count, 2)

    async def test_invalid_ai_schema_does_not_create_fake_results(self):
        self.provider.chat.side_effect = ['{"questions": []}']
        response = await self.start()
        self.assertEqual(response.status_code, 503)
        failed = response.json()
        self.assertEqual(failed["status"], "generation_failed")
        self.assertEqual(failed["questions"], [])
        self.assertIsNone(failed["score"])


    async def test_followup_tests_weak_point_and_comparison_is_durable(self):
        first = (await self.start()).json()
        self.assertEqual((await self.submit(first["id"])).status_code, 200)
        questions = [{**q, "question": "New application " + str(q["index"])} for q in self.questions]
        grade = {"feedback": "Explained independently.", "items": [
            {**item, "verdict": "correct", "score": 100} for item in self.grade["items"]]}
        self.provider.chat.side_effect = [json.dumps({"questions": questions}), json.dumps(grade)]
        next_quiz = await self.start()
        self.assertEqual(next_quiz.status_code, 200, next_quiz.text)
        self.assertEqual(next_quiz.json()["focus_concepts"], [{"id": self.concept, "name": "Energy"}])
        current = await self.submit(next_quiz.json()["id"])
        self.assertEqual(current.status_code, 200, current.text)
        comparison = current.json()["result"]["comparison"]
        self.assertTrue(comparison["comparable"])
        self.assertEqual(comparison["changes"][0]["change"], "improved")
        self.assertEqual(comparison["previous_id"], first["id"])
        latest = await self.client.get(f"/api/quiz/chapters/{self.chapter}/latest", headers=self.headers)
        self.assertEqual(latest.json()["attempt"]["result"]["comparison"], comparison)
        foreign = await self.client.get(f"/api/quiz/chapters/{self.chapter}/latest", headers={"x-user": str(self.other)})
        self.assertEqual(foreign.status_code, 404)
        async with self.factory() as db:
            self.assertEqual(await db.scalar(select(func.count(ReviewSchedule.id))), 0)
        # Grading does not see previous verdicts, avoiding an anchored assessor.
        grading_prompt = self.provider.chat.call_args.args[0][0]["content"]
        self.assertNotIn("avoid_questions", grading_prompt)

    async def test_followup_rejects_repeated_questions_without_fake_result(self):
        first = (await self.start()).json()
        await self.submit(first["id"])
        self.provider.chat.side_effect = [json.dumps({"questions": self.questions})]
        result = await self.start()
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json()["status"], "generation_failed")
        self.assertIsNone(result.json()["result"])
        self.assertEqual(result.json()["questions"], [])
