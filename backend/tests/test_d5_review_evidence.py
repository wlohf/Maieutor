"""D5: chapter ratings remain observations, not invented concept mastery."""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from fastapi import HTTPException

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.main import app
from app.models.concept import Concept, ConceptLink
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Material, Chapter
from app.models.question import ReviewSchedule
from app.models.user import User
from app.routers.review import ReviewCompleteRequest, ReviewSubmitRequest, complete_review_task, submit_review_answers
from app.services.chapter_mastery_service import concepts_lit_between, get_chapter_mastery
from app.services.learning_event_service import record_learning_event
from app.services.learner_model_service import record_review_result_evidence
from app.services.projection_outbox_service import replay_projections


class ChapterReviewEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'd5.sqlite'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.now = datetime.now() - timedelta(days=1)
        async with self.sessions() as db:
            db.add_all([User(id=i, username=f"d5-{i}", email=f"d5-{i}@example.com",
                             hashed_password="hash") for i in (1, 2)])
            material = Material(user_id=1, title="D5")
            db.add(material)
            await db.flush()
            chapter = Chapter(material_id=material.id, title="Chapter", content="Recall", mastery_level=64)
            db.add(chapter)
            await db.flush()
            concepts = []
            for i in range(3):
                concept = Concept(user_id=1 if i < 2 else 2, name=f"C{i}", name_normalized=f"c{i}")
                db.add(concept)
                await db.flush()
                concepts.append(concept.id)
                if i < 2:
                    db.add(ConceptLink(user_id=1, concept_id=concept.id, target_type="chapter",
                                       target_id=chapter.id, link_type="covers"))
            schedule = ReviewSchedule(user_id=1, item_type="chapter", item_id=chapter.id,
                                      status="pending", scheduled_date=self.now)
            db.add(schedule)
            await db.commit()
            self.chapter_id, self.task_id, self.concepts = chapter.id, schedule.id, concepts

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def assert_unmapped(self, db, result):
        self.assertEqual((await db.get(Chapter, self.chapter_id)).mastery_level, 64)
        self.assertEqual(await db.scalar(select(func.count(LearnerEvidence.id))), 0)
        self.assertEqual(await db.scalar(select(func.count(UserConceptState.concept_id))), 0)
        self.assertIsNone(result["mastery_before"])
        self.assertIsNone(result["mastery_after"])
        self.assertTrue(result["chapter_mastery"]["evidence_insufficient"])

    async def test_self_rating_does_not_change_legacy_score_or_all_linked_concepts(self):
        async with self.sessions() as db:
            result = await complete_review_task(
                self.task_id, ReviewCompleteRequest(attempt_id=uuid4(), quality=5),
                db, await db.get(User, 1))
            await db.commit()
            await self.assert_unmapped(db, result)
            self.assertIsNone(result["chapter_mastery_level"])
            self.assertIsNone(result["mastery_status"])
            self.assertTrue(result["next_review_at"].endswith("Z"))

    async def test_ai_total_is_saved_but_not_distributed_to_chapter_concepts(self):
        provider = type("Provider", (), {"chat": AsyncMock(
            return_value='{"score": 90, "feedback": "Recall is clear."}')})()
        async with self.sessions() as db:
            user = await db.get(User, 1)
            with patch("app.ai.factory.AIProviderFactory.create_provider",
                       new=AsyncMock(return_value=provider)):
                result = await submit_review_answers(
                    self.task_id, ReviewSubmitRequest(attempt_id=uuid4(),
                        answers=[{"question": "Recall?", "answer": "An answer"}]), db, user)
            await db.commit()
            await self.assert_unmapped(db, result)
            self.assertEqual(result["score"], 90)
            self.assertEqual(result["verification"], "unverified")
            event = await db.scalar(select(LearningEvent).where(
                LearningEvent.event_type == "review.completed"))
            self.assertEqual(event.event_data["normalized_score"], 0.9)

    async def test_blank_quiz_never_calls_the_model_or_completes_a_review(self):
        async with self.sessions() as db:
            user = await db.get(User, 1)
            with patch("app.ai.factory.AIProviderFactory.create_provider", new_callable=AsyncMock) as factory:
                for answers in ([], [{"question": "Recall", "answer": "  "}]):
                    with self.assertRaises(HTTPException) as failure:
                        await submit_review_answers(self.task_id, ReviewSubmitRequest(
                            attempt_id=uuid4(), answers=answers), db, user)
                    self.assertEqual(failure.exception.status_code, 422)
                factory.assert_not_awaited()
            self.assertIsNone(await db.scalar(select(LearningEvent)))

    async def test_explicit_owned_mapping_records_only_one_concept_and_replays(self):
        async with self.sessions() as db:
            event = await record_learning_event(
                db, 1, "review.completed", source="review_router", occurred_at=self.now,
                payload={"concept_id": self.concepts[0], "quality": 4, "item_type": "chapter",
                         "used_hint": False, "answer_revealed_before_attempt": False, "user_answer": "A",
                         "item_id": self.chapter_id, "verification": "verified_correct"})
            for _ in range(2):
                count = await record_review_result_evidence(db, 1, target_type="chapter",
                    target_id=self.chapter_id, concept_id=self.concepts[0], quality=4,
                    verification="verified_correct",
                    source_event_id=event["id"], observed_at=self.now, next_review_at=None)
                self.assertEqual(count, 1)
            rejected = await record_review_result_evidence(db, 1, target_type="chapter",
                target_id=self.chapter_id, concept_id=self.concepts[2], quality=4,
                source_event_id=event["id"], observed_at=self.now, next_review_at=None)
            self.assertEqual(rejected, 0)
            await replay_projections(db, 1)
            rows = (await db.scalars(select(LearnerEvidence))).all()
            self.assertEqual([row.concept_id for row in rows], [self.concepts[0]])
            self.assertEqual(rows[0].source_event_id, event["id"])
            self.assertEqual(rows[0].score, 1)
            projection = await get_chapter_mastery(db, 1, self.chapter_id)
            self.assertEqual(projection["source_counts"]["review"], 1)
            self.assertEqual(projection["observed_concepts"], 1)

    async def test_historical_high_rating_does_not_light_concept_or_hide_first_verified_review(self):
        async with self.sessions() as db:
            cid = self.concepts[0]
            payload = {"concept_id": cid, "quality": 5, "item_type": "question", "item_id": 42}
            old = await record_learning_event(db, 1, "review.completed", source="review_router",
                                              occurred_at=self.now, payload=payload)
            db.add(LearnerEvidence(
                user_id=1, concept_id=cid, evidence_category="direct", evidence_type="review_result",
                source_type="review", source_event_id=old["id"], score=1, reliability=.9,
                model_version="explainable-rules-v1", observed_at=self.now, payload={"quality": 5},
            ))
            await db.flush()
            start = self.now + timedelta(hours=1)
            self.assertEqual(await concepts_lit_between(db, 1, self.now, start), [])
            self.assertEqual((await get_chapter_mastery(db, 1, self.chapter_id))["observed_concepts"], 0)
            await record_learning_event(db, 1, "review.completed", source="review_router",
                                        occurred_at=start, payload={**payload, "verification": "verified_incorrect",
                                        "used_hint": False, "answer_revealed_before_attempt": False, "user_answer": "B"})
            await replay_projections(db, 1)
            lit = await concepts_lit_between(db, 1, start, start + timedelta(hours=1))
            self.assertTrue(lit[0]["concepts"][0]["new"])
            projection = await get_chapter_mastery(db, 1, self.chapter_id)
            self.assertEqual(projection["source_counts"]["review"], 1)
            self.assertEqual(projection["concepts"][0]["attention"], "missed")
            self.assertEqual((await db.get(UserConceptState, (1, cid))).correct_count, 0)
