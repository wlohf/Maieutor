"""A02: transaction-free model wait, durable history, retry and ownership gates."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base, get_db
from app.auth import get_current_user
from app.routers.learning import router
from app.models.user import User
from app.models.goal import Goal, Task
from app.models.material import Material, Chapter
from app.models.progress import OutputEvaluation
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.sync import SyncReceipt
from app.models.session import StudySession
from app.services.chapter_mastery_service import get_chapter_mastery
from app.services.evaluation_service import latest_session_evaluation
from app.services.learning_event_service import record_learning_event
from app.services.learner_model_service import record_evidence, recompute_concept_state
from app.utils.utc import utc_now_db

# Ensure every referenced table is registered, as in the application's startup.
import app.main  # noqa: F401


class EvaluationAttemptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.temp.name)/'a02.db'}",
                                          connect_args={"timeout": 10})
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api/learning")
        async def database():
            async with self.factory() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=self.uid)
        async with self.factory.begin() as db:
            a = User(username="A02", email="a02@example.com", hashed_password="hash")
            b = User(username="Other", email="other@example.com", hashed_password="hash")
            db.add_all([a, b]); await db.flush()
            self.uid, self.other = a.id, b.id
            material = Material(user_id=a.id, title="Vectors", content="A vector has direction and magnitude.", content_hash="source-v1")
            db.add(material); await db.flush()
            chapter = Chapter(material_id=material.id, title="Vector", content="Direction, magnitude",
                              source_start=0, source_end=len(material.content), mastery_level=37)
            goal = Goal(user_id=a.id, material_id=material.id, title="Learn vectors")
            db.add_all([chapter, goal]); await db.flush()
            task = Task(goal_id=goal.id, chapter_id=chapter.id, title="Explain vectors", status="pending")
            concept = Concept(user_id=a.id, name="Vector", name_normalized="vector")
            db.add_all([task, concept]); await db.flush()
            db.add(ConceptLink(user_id=a.id, concept_id=concept.id,
                               target_type="chapter", target_id=chapter.id))
            self.task, self.chapter, self.goal = task.id, chapter.id, goal.id
            self.material, self.concept = material.id, concept.id
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.calls = 0
        self.model_hook = None
        self.response = {"score": 85, "verdict": "通过", "strengths": ["Accurate"], "gaps": [],
                         "next_actions": ["Practice"], "concepts": [
                             {"name": "Vector", "verdict": "covered"},
                             {"name": "Not linked", "verdict": "covered"}, 7,
                             {"name": "Vector", "verdict": "wrong"}]}
        async def factory(*, db, **kwargs):
            async def chat(**kwargs):
                self.calls += 1
                self.assertFalse(db.in_transaction(), "model wait retained a database transaction")
                if self.model_hook:
                    await self.model_hook()
                return json.dumps(self.response)
            return SimpleNamespace(chat=chat, provider_name="fake", model="test-only")
        self.patch = patch("app.routers.learning.AIProviderFactory.create_provider", side_effect=factory)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await self.client.aclose()
        await self.engine.dispose()
        self.temp.cleanup()

    def body(self, **changes):
        return {"task_id": self.task, "output_text": "A vector has magnitude and direction.",
                "attempt_id": str(uuid4()), "task_version": 1, "mark_task_completed": True,
                **changes}

    async def post(self, body):
        return await self.client.post("/api/learning/evaluate-output", json=body)

    async def count(self, model):
        async with self.factory() as db:
            return await db.scalar(select(func.count()).select_from(model))

    async def test_replay_history_snapshot_and_concept_evidence(self):
        body = self.body()
        first = await self.post(body)
        self.assertEqual(first.status_code, 200, first.text)
        replay = await self.post(body)
        self.assertEqual(first.json(), replay.json())
        self.assertEqual(self.calls, 1)
        self.assertEqual(await self.count(OutputEvaluation), 1)
        self.assertEqual(await self.count(LearnerEvidence), 1)
        self.assertEqual(await self.count(SyncReceipt), 1)
        result = first.json()
        self.assertEqual(result["output_text"], body["output_text"])
        self.assertEqual(result["evaluator"]["prompt_version"], "task-eval-v2")
        self.assertEqual(result["grounding"], "chapter_text")
        self.assertEqual(result["source_ref"]["content_hash"], "source-v1")
        self.assertEqual(result["concepts"], [{"concept_id": self.concept, "name": "Vector", "verdict": "covered"}])
        self.assertTrue(result["task_completed_now"])
        self.assertIsNone(result["mastery_before"])
        self.assertIsNone(result["mastery_after"])
        async with self.factory() as db:
            evidence = await db.scalar(select(LearnerEvidence))
            self.assertEqual(evidence.payload["verification"], "unverified")
            self.assertEqual(evidence.payload["hint_exposure"], "unknown")
            events = (await db.scalars(select(LearningEvent).where(
                LearningEvent.event_type.in_(["task.evaluated", "task.completed"])))).all()
            self.assertEqual(len(events), 2)
            self.assertEqual((await db.get(Chapter, self.chapter)).mastery_level, 37)
        before = (await self.count(LearningEvent), await self.count(LearnerEvidence))
        history = await self.client.get(f"/api/learning/evaluations?task_id={self.task}")
        self.assertEqual(history.json()["evaluations"][0]["output_text"], body["output_text"])
        self.assertEqual(before, (await self.count(LearningEvent), await self.count(LearnerEvidence)))
        conflict = await self.post({**body, "output_text": "Changed"})
        self.assertEqual(conflict.status_code, 409)

    async def test_concurrent_same_attempt_commits_once(self):
        body = self.body()
        barrier = asyncio.Event()
        async def hook():
            if self.calls >= 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 5)
        self.model_hook = hook
        responses = await asyncio.gather(self.post(body), self.post(body))
        self.assertEqual([r.status_code for r in responses], [200, 200], [r.text for r in responses])
        self.assertEqual(responses[0].json(), responses[1].json())
        self.assertEqual(await self.count(OutputEvaluation), 1)
        self.assertEqual(await self.count(LearnerEvidence), 1)

    async def test_new_attempt_same_answer_does_not_duplicate_evidence(self):
        first = await self.post(self.body())
        self.assertEqual(first.status_code, 200, first.text)
        next_body = self.body(task_version=first.json()["task"]["sync_version"], rubric="Another rubric")
        second = await self.post(next_body)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(await self.count(OutputEvaluation), 2)
        self.assertEqual(await self.count(LearnerEvidence), 1)

    async def test_model_failure_writes_nothing_and_preserves_session(self):
        async with self.factory.begin() as db:
            session = StudySession(user_id=self.uid, task_id=self.task,
                                   chapter_id=self.chapter, started_at=utc_now_db(), last_active_at=utc_now_db())
            db.add(session); await db.flush(); sid = session.id
        self.response = {"score": "not a score"}
        response = await self.post(self.body(study_session_id=sid))
        self.assertEqual(response.status_code, 503)
        for model in (OutputEvaluation, LearnerEvidence, SyncReceipt, LearningEvent):
            self.assertEqual(await self.count(model), 0)
        async with self.factory() as db:
            self.assertIsNone((await db.get(StudySession, sid)).ended_at)

    async def test_task_changed_during_model_wait_rejects_atomic_write(self):
        async def change():
            async with self.factory.begin() as db:
                task = await db.get(Task, self.task)
                task.title = "User's newer task"
        self.model_hook = change
        response = await self.post(self.body())
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(await self.count(OutputEvaluation), 0)
        self.assertEqual(await self.count(SyncReceipt), 0)

    async def test_owner_changed_during_wait_is_not_written(self):
        async def change():
            async with self.factory.begin() as db:
                await db.execute(update(Goal).where(Goal.id == self.goal).values(user_id=self.other))
        self.model_hook = change
        response = await self.post(self.body())
        self.assertEqual(response.status_code, 404)
        self.assertEqual(await self.count(OutputEvaluation), 0)

    async def test_session_is_revalidated_after_model_and_summary_is_owned(self):
        async with self.factory.begin() as db:
            session = StudySession(user_id=self.uid, task_id=self.task,
                                   chapter_id=self.chapter, started_at=utc_now_db(), last_active_at=utc_now_db())
            db.add(session); await db.flush(); sid = session.id
        async def end():
            async with self.factory.begin() as db:
                session = await db.get(StudySession, sid)
                session.ended_at = utc_now_db()
        self.model_hook = end
        response = await self.post(self.body(study_session_id=sid))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(await self.count(OutputEvaluation), 0)
        self.model_hook = None
        async with self.factory.begin() as db:
            session = await db.get(StudySession, sid)
            session.ended_at = None
        result = await self.post(self.body(study_session_id=sid))
        self.assertEqual(result.status_code, 200, result.text)
        async with self.factory() as db:
            self.assertIsNotNone((await db.get(StudySession, sid)).ended_at)
            self.assertEqual((await latest_session_evaluation(db, self.uid, sid))["score"], 85)
            self.assertIsNone(await latest_session_evaluation(db, self.other, sid))

    async def test_task_only_never_creates_concept_evidence(self):
        async with self.factory.begin() as db:
            chapter = await db.get(Chapter, self.chapter)
            chapter.source_start = chapter.source_end = None
            chapter.content = None
        response = await self.post(self.body())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["grounding"], "task_only")
        self.assertEqual(await self.count(LearnerEvidence), 0)

    async def test_mastery_reads_do_not_project_or_treat_time_as_mastery(self):
        async with self.factory.begin() as db:
            event = await record_learning_event(db, self.uid, "study.duration", source="test",
                                                payload={}, chapter_id=self.chapter)
            await record_evidence(db, self.uid, self.concept, "study_duration", score=1,
                                  reliability=.5, source_event_id=event["id"], source_type="test")
            initial = await get_chapter_mastery(db, self.uid, self.chapter)
            self.assertIsNone(initial["estimate"])
            self.assertEqual(initial["observed_concepts"], 0)
            for kind, score in (("answer", .9), ("recall", .8)):
                event = await record_learning_event(db, self.uid, "practice.answered", source="test", payload={})
                await record_evidence(db, self.uid, self.concept, kind, score=score, reliability=.6,
                                      source_event_id=event["id"], source_type="test")
            current = await get_chapter_mastery(db, self.uid, self.chapter)
            self.assertEqual(current["source_counts"]["quiz"], 1)
            self.assertEqual(current["source_counts"]["review"], 1)
            self.assertEqual(current["coverage"], 1)
            self.assertEqual(current["reason"], "calibration_pending")
            self.assertIsNone(current["estimate"])
        foreign = self.uid
        self.uid = self.other
        response = await self.client.get(f"/api/learning/chapters/{self.chapter}/mastery")
        self.assertEqual(response.status_code, 404)
        history = await self.client.get(f"/api/learning/evaluations?task_id={self.task}")
        self.assertEqual(history.status_code, 404)
        self.uid = foreign

    async def test_stale_client_version_rejects_before_model(self):
        async with self.factory.begin() as db:
            task = await db.get(Task, self.task)
            task.title = "Already updated"
        response = await self.post(self.body(task_version=1))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.calls, 0)
        self.assertEqual(await self.count(OutputEvaluation), 0)

    async def test_latest_attempt_only_affects_material_output_quality(self):
        first = await self.post(self.body())
        self.assertEqual(first.status_code, 200, first.text)
        self.response["score"] = 45
        second = await self.post(self.body(output_text="A different answer", task_version=first.json()["task"]["sync_version"]))
        self.assertEqual(second.status_code, 200, second.text)
        progress = await self.client.get("/api/learning/progress-engine?include_non_textbook=true")
        self.assertEqual(progress.status_code, 200, progress.text)
        item = next(item for item in progress.json()["materials"] if item["material_id"] == self.material)
        self.assertEqual(item["output_quality"], 45)


    async def test_feedback_comparison_survives_replay_and_history(self):
        self.response.update(score=45, concepts=[{"name": "Vector", "verdict": "wrong"}])
        first = await self.post(self.body(output_text="Only a number"))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["next_step"]["focus_concepts"][0]["id"], self.concept)
        self.response.update(score=85, concepts=[{"name": "Vector", "verdict": "covered"}])
        body = self.body(task_version=first.json()["task"]["sync_version"])
        second = await self.post(body)
        self.assertEqual(second.status_code, 200, second.text)
        comparison = second.json()["comparison"]
        self.assertTrue(comparison["comparable"])
        self.assertEqual(comparison["changes"][0]["change"], "improved")
        self.assertEqual(comparison["previous_id"], first.json()["evaluation_id"])
        self.assertIsNotNone(second.json()["next_step"]["review_at"])
        self.assertEqual((await self.post(body)).json(), second.json())
        history = (await self.client.get(f"/api/learning/evaluations?task_id={self.task}")).json()
        self.assertEqual(history["evaluations"][0]["comparison"], comparison)
        self.assertEqual(history["evaluations"][0]["task"]["sync_version"], second.json()["task"]["sync_version"])
        from app.models.question import ReviewSchedule
        from datetime import timedelta
        from app.utils.utc import to_utc_iso
        async with self.factory.begin() as db:
            schedule = await db.scalar(select(ReviewSchedule).where(ReviewSchedule.user_id == self.uid, ReviewSchedule.item_id == self.chapter))
            schedule.scheduled_date += timedelta(days=2)
            current_date = to_utc_iso(schedule.scheduled_date)
        current = (await self.client.get(f"/api/learning/evaluations?task_id={self.task}")).json()["evaluations"][0]
        self.assertEqual(current["next_step"]["review_at"], current_date)
        self.assertEqual(current["comparison"], comparison)
        self.assertIsNone(second.json()["mastery_after"])
        self.uid = self.other
        self.assertEqual((await self.client.get(f"/api/learning/evaluations?task_id={self.task}")).status_code, 404)

    async def test_changed_reference_or_identical_answer_cannot_claim_improvement(self):
        first = await self.post(self.body())
        version = first.json()["task"]["sync_version"]
        same = await self.post(self.body(task_version=version))
        self.assertEqual(same.json()["comparison"]["reason"], "same_answer")
        self.assertFalse(same.json()["comparison"]["comparable"])
        changed = await self.post(self.body(output_text="New explanation", rubric="Different rubric",
            task_version=same.json()["task"]["sync_version"]))
        self.assertEqual(changed.json()["comparison"]["reason"], "reference_changed")
        self.assertEqual(changed.json()["comparison"]["changes"], [])

    async def test_next_quiz_targets_the_last_explanation_gap(self):
        from app.services.feedback_continuity import quiz_followup
        self.response.update(score=45, concepts=[{"name": "Vector", "verdict": "partial"}])
        result = await self.post(self.body())
        self.assertEqual(result.status_code, 200, result.text)
        async with self.factory() as db:
            chapter = await db.get(Chapter, self.chapter)
            followup = await quiz_followup(db, self.uid, chapter, [{"id": self.concept, "name": "Vector"}])
            self.assertEqual(followup["kind"], "evaluation")
            self.assertEqual(followup["focus_concepts"], [{"id": self.concept, "name": "Vector"}])
            chapter.content = "Changed source"
            self.assertIsNone(await quiz_followup(db, self.uid, chapter, [{"id": self.concept, "name": "Vector"}]))
