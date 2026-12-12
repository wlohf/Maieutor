"""F4 returns saved scheduler feedback and retains the learner's optional recall."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.main import app
from app.models.learning_event import EventType, LearningEvent
from app.models.material import Material, Chapter
from app.models.question import Question, WrongQuestion, ReviewSchedule
from app.models.user import User
from app.routers.review import ReviewCompleteRequest, complete_review_task, list_review_tasks
from app.routers.wrong_questions import WrongQuestionReview, review_wrong_question
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation
from app.utils.utc import to_utc_iso


class ReviewFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'f4.sqlite'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            db.add(User(id=1, username="f4", email="f4@example.com", hashed_password="hash"))
            material = Material(user_id=1, title="F4")
            db.add(material)
            await db.flush()
            chapter = Chapter(material_id=material.id, title="F4 Chapter", order_index=1)
            db.add(chapter)
            await db.flush()
            question = Question(user_id=1, chapter_id=chapter.id, content="Recall")
            db.add(question)
            await db.flush()
            wrong = WrongQuestion(user_id=1, question_id=question.id, mastery_status="not_mastered")
            db.add(wrong)
            await db.flush()
            task = ReviewSchedule(user_id=1, item_type="question", item_id=wrong.id,
                                  status="pending", scheduled_date=datetime(2026, 10, 14))
            db.add(task)
            await db.commit()
            self.task_id, self.wrong_id = task.id, wrong.id

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def test_optional_answers_are_bounded(self):
        for schema in (ReviewCompleteRequest, WrongQuestionReview):
            body = schema(attempt_id=uuid4(), quality=3, user_answer="答" * 500)
            self.assertEqual(len(body.user_answer), 500)
            with self.assertRaises(ValidationError):
                schema(attempt_id=uuid4(), quality=3, user_answer="答" * 501)
            self.assertIsNone(schema(attempt_id=uuid4(), quality=3).user_answer)

    async def test_review_center_returns_true_transition_and_replays_same_feedback(self):
        body = ReviewCompleteRequest(attempt_id=uuid4(), quality=4, user_answer="My recalled answer")
        responses = []
        for _ in range(2):
            async with self.sessions() as db:
                response = await complete_review_task(self.task_id, body, db, await db.get(User, 1))
                responses.append(response if isinstance(response, dict) else json.loads(response.body))
                await db.commit()
        self.assertEqual(responses[0], responses[1])
        self.assertEqual(responses[0]["mastery_status_before"], "not_mastered")
        self.assertEqual(responses[0]["mastery_status_after"], "not_mastered")
        self.assertEqual(responses[0]["honest_status"], "unverified")
        async with self.sessions() as db:
            task = await db.get(ReviewSchedule, self.task_id)
            self.assertEqual(responses[0]["next_review_at"], to_utc_iso(task.scheduled_date))
            events = (await db.scalars(select(LearningEvent).where(
                LearningEvent.event_type == "review.completed"))).all()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].event_data["user_answer"], body.user_answer)

    async def test_notebook_returns_same_transition_contract(self):
        body = WrongQuestionReview(attempt_id=uuid4(), quality=2, user_answer="Partial recall")
        async with self.sessions() as db:
            response = await review_wrong_question(self.wrong_id, body, db, await db.get(User, 1))
            await db.commit()
            wrong = await db.get(WrongQuestion, self.wrong_id)
            self.assertEqual(response["mastery_status_before"], "not_mastered")
            self.assertEqual(response["mastery_status_after"], "not_mastered")
            self.assertEqual(response["next_review_at"], to_utc_iso(wrong.next_review_at))
            event = await db.scalar(select(LearningEvent).where(
                LearningEvent.event_type == "review.completed"))
            self.assertEqual(event.event_data["user_answer"], body.user_answer)
            self.assertIsNone(event.event_data["used_hint"])
            self.assertEqual(event.event_data["verification"], "unverified")

    async def test_neither_entry_promotes_empty_or_unbound_answers(self):
        for schema, submit, item_id in (
            (ReviewCompleteRequest, complete_review_task, self.task_id),
            (WrongQuestionReview, review_wrong_question, self.wrong_id),
        ):
            for answer, revealed, expected in [
                ("   ", False, "self_rated"), ("wrong", False, "unverified"), ("copied", True, "assisted"),
            ]:
                with self.subTest(entry=schema.__name__, answer=answer):
                    async with self.sessions() as db:
                        body = schema(attempt_id=uuid4(), quality=5, user_answer=answer,
                                      used_hint=False, answer_revealed_before_attempt=revealed)
                        result = await submit(item_id, body, db, await db.get(User, 1))
                        await db.commit()
                        self.assertEqual(result["mastery_status_after"], "not_mastered")
                        self.assertEqual(result["honest_status"], expected)
                        wrong = await db.get(WrongQuestion, self.wrong_id)
                        self.assertEqual(wrong.mastery_score, 0)
                        self.assertIsNone(await db.scalar(select(LearningEvent).where(
                            LearningEvent.event_type.in_((EventType.QUESTION_CORRECT, EventType.QUESTION_WRONG)))))

    async def test_assisted_schedule_is_consistent_and_does_not_erase_history(self):
        async with self.sessions() as db:
            wrong = await db.get(WrongQuestion, self.wrong_id)
            wrong.mastery_status = "mastered"
            await db.commit()
            user = await db.get(User, 1)
            items = await list_review_tasks("all", "all", 0, 10, db, user)
            self.assertEqual(items[0]["honest_status"], "unverified")
            body = ReviewCompleteRequest(attempt_id=uuid4(), quality=5, used_hint=True, user_answer="recalled")
            result = await complete_review_task(self.task_id, body, db, user)
            await db.commit()
            self.assertEqual(result["honest_status"], "assisted")
            self.assertEqual(wrong.mastery_status, "mastered")
            task = await db.get(ReviewSchedule, self.task_id)
            self.assertEqual(task.last_quality, 3)
            self.assertEqual(task.scheduled_date, task.completed_at + timedelta(days=2))
            due = to_utc_iso(task.scheduled_date)
            self.assertEqual(result["next_review_at"], due)
            self.assertEqual(to_utc_iso(wrong.next_review_at), due)
            events = {e.event_type: e.event_data for e in await db.scalars(select(LearningEvent))}
            self.assertEqual(events["review.completed"]["next_due_at"], due)
            self.assertEqual(events["review.scheduled"]["scheduled_for"], due)
            self.assertEqual(events["review.completed"]["quality"], 5)
            self.assertEqual(events["review.completed"]["effective_quality"], 3)
            self.assertEqual(events["review.completed"]["verification"], "assisted")

    async def test_pre_upgrade_queued_retries_do_not_repeat_the_review(self):
        for schema, submit, item_id, path, old_fields in (
            (ReviewCompleteRequest, complete_review_task, self.task_id,
             f"/api/review/tasks/{self.task_id}/complete",
             {"used_hint": False, "lineage_explanation": None, "coach_action_attempt_id": None}),
            (WrongQuestionReview, review_wrong_question, self.wrong_id,
             f"/api/wrong-questions/{self.wrong_id}/review", {"recall_difficulty": None}),
        ):
            body = schema(attempt_id=uuid4(), quality=4)
            async with self.sessions() as db:
                op = await begin_idempotent_operation(
                    db, user_id=1, idempotency_key=str(body.attempt_id), method="POST", path=path,
                    body={"attempt_id": str(body.attempt_id), "quality": 4, "user_answer": None, **old_fields},
                )
                await complete_idempotent_operation(db, op, {"review_count": 1})
                await db.commit()
                replay = await submit(item_id, body, db, await db.get(User, 1))
                self.assertEqual(json.loads(replay.body), {"review_count": 1})
                self.assertIsNone(await db.scalar(select(LearningEvent)))
