"""Minimal learning closure through the real app, temporary SQL and a local fake LLM.

No production configuration or model endpoint is used. In particular this test
also verifies router registration, which isolated router tests cannot catch.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.auth import create_access_token
from app.database import Base, get_db
from app.main import app
from app.models.chapter_quiz import ChapterQuizAttempt
from app.models.concept import Concept, ConceptLink
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.progress import OutputEvaluation
from app.models.question import ReviewSchedule
from app.models.session import StudySession
from app.models.user import User
from app.utils.utc import utc_now_db


def test_learning_loop(tmp_path, monkeypatch):
    """Start -> quiz -> evaluated completion -> tomorrow review -> factual recap."""
    asyncio.run(_learning_loop(tmp_path, monkeypatch))


async def _learning_loop(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'learning-loop.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async def database():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = database
    async def reject_network(*args, **kwargs):
        raise AssertionError("Learning-loop gate must never contact an external service")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_network)

    calls = []
    async def fake_chat(request):
        data = await request.json()
        calls.append(data)
        prompt = data["messages"][0]["content"]
        if data["scenario"] == "output_evaluate":
            payload = {"score": 85, "verdict": "通过", "strengths": ["Magnitude and direction are correct"],
                       "gaps": [], "next_actions": ["Practice vector addition"],
                       "concepts": [{"name": "Vector", "verdict": "covered"}]}
        elif "Create exactly THREE" in prompt:
            payload = {"questions": [
                {"index": i, "question": f"Explain vector property {i}", "reference_answer": f"Point {i}",
                 "concept_id": concept_id} for i in range(3)]}
        elif "Assess these three answers" in prompt:
            payload = {"feedback": "Revisit addition.", "items": [
                {"index": i, "score": [100, 50, 0][i], "verdict": ["correct", "partial", "wrong"][i],
                 "explanation": f"Compare with reference point {i}"} for i in range(3)]}
        else:
            return JSONResponse({"error": "Unexpected model request"}, status_code=422)
        return JSONResponse({"content": json.dumps(payload)})
    fake_model = Starlette(routes=[Route("/chat", fake_chat, methods=["POST"])])
    fake_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_model), base_url="http://fake-model")

    async def provider_factory(*, db, scenario, **kwargs):
        async def chat(messages=None, **options):
            assert not db.in_transaction(), "Do not hold database transactions during model I/O"
            response = await fake_client.post("/chat", json={"scenario": scenario, "messages": messages,
                                                             "system_prompt": options.get("system_prompt")})
            response.raise_for_status()
            return response.json()["content"]
        return SimpleNamespace(chat=chat, model="deterministic-loop-fixture", provider_name="in-process-starlette")
    monkeypatch.setattr("app.ai.factory.AIProviderFactory.create_provider", provider_factory)

    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        async with factory.begin() as db:
            owner = User(username="loop-owner", email="loop-owner@example.test", hashed_password="test-only", locale="en-US")
            other = User(username="loop-other", email="loop-other@example.test", hashed_password="test-only")
            db.add_all([owner, other]); await db.flush()
            uid, other_id = owner.id, other.id
            material = Material(user_id=uid, title="Vectors", content="Vectors have magnitude and direction.")
            db.add(material); await db.flush()
            chapter = Chapter(material_id=material.id, title="Vectors", content=material.content, mastery_level=12)
            goal = Goal(user_id=uid, material_id=material.id, title="Learn vectors", status="active")
            db.add_all([chapter, goal]); await db.flush()
            concept = Concept(user_id=uid, name="Vector", name_normalized="vector")
            task = Task(goal_id=goal.id, chapter_id=chapter.id, title="Explain vectors", task_type="learn", status="pending")
            db.add_all([concept, task]); await db.flush()
            concept_id, chapter_id, task_id = concept.id, chapter.id, task.id
            db.add(ConceptLink(user_id=uid, concept_id=concept_id, target_type="chapter", target_id=chapter_id))
        headers = {"Authorization": "Bearer " + create_access_token({"sub": str(uid), "token_version": 0})}
        foreign = {"Authorization": "Bearer " + create_access_token({"sub": str(other_id), "token_version": 0})}
        async def get(path, auth=None):
            response = await client.get(path, headers=auth or headers)
            assert response.status_code == 200, response.text
            return response.json()
        async def post(path, body):
            response = await client.post(path, headers=headers, json=body)
            assert response.status_code == 200, response.text
            return response.json()

        baseline = await get("/api/learning/day-progress")
        today = baseline["day"]
        async with factory.begin() as db:
            (await db.get(Task, task_id)).planned_date = date.fromisoformat(today)
        assert (await get("/api/review/due-count"))["due_count"] == 0
        started = await post("/api/study-sessions/start", {"task_id": task_id, "source": "today"})
        session_id = started["session"]["id"]
        assert started["task"]["status"] == "in_progress"
        assert (await get("/api/review/due-count"))["due_count"] == 0

        # F3 start/answer/refresh/submit is separate from formal interval review.
        quiz = await post(f"/api/quiz/chapters/{chapter_id}/start",
                          {"attempt_id": str(uuid4()), "study_session_id": session_id})
        assert quiz["status"] == "ready" and len(quiz["questions"]) == 3
        assert (await get(f"/api/quiz/attempts/{quiz['id']}"))["questions"] == quiz["questions"]
        denied = await client.get(f"/api/quiz/attempts/{quiz['id']}", headers=foreign)
        assert denied.status_code == 404
        answers = {"0": "Magnitude", "1": "Direction", "2": "Unsure about addition"}
        scored = await post(f"/api/quiz/attempts/{quiz['id']}/submit", {"answers": answers})
        assert scored["score"] == 50
        assert scored["result"]["mastery_after"] is None
        assert len(scored["result"]["items"]) == 3
        # AI-authored questions and grades provide feedback, not verified mastery.
        assert scored["result"]["verification"] == "unverified"
        assert scored["result"]["mastery_reason"] == "ai_feedback_only"
        assert scored["result"]["progress_before"]["concepts"][0]["ways"] == []
        assert scored["result"]["progress_after"] == scored["result"]["progress_before"]
        assert await post(f"/api/quiz/attempts/{quiz['id']}/submit", {"answers": answers}) == scored
        assert (await get("/api/review/due-count"))["due_count"] == 0
        async with factory() as db:
            assert await db.scalar(select(func.count(ReviewSchedule.id))) == 0
            assert await db.scalar(select(func.count(LearnerEvidence.id))) == 0

        # A02 completion is one transaction: saved output, task, session, events and LP1 schedule.
        evaluation_body = {"task_id": task_id, "attempt_id": str(uuid4()),
                           "task_version": started["task"]["sync_version"],
                           "study_session_id": session_id, "mark_task_completed": True,
                           "output_text": "A vector has magnitude and direction."}
        evaluated = await post("/api/learning/evaluate-output", evaluation_body)
        assert evaluated["task_completed_now"] is True
        assert evaluated["task"]["status"] == "completed"
        assert evaluated["score"] == 85 and evaluated["mastery_after"] is None
        assert await post("/api/learning/evaluate-output", evaluation_body) == evaluated
        assert (await get("/api/study-sessions/current"))["session"] is None
        assert (await get("/api/review/due-count"))["due_count"] == 0
        progress = await get("/api/learning/day-progress")
        assert (progress["tasks_done"], progress["tasks_total"]) == (1, 1)
        assert [e["score"] for e in progress["evaluations"]] == [85]
        assert [q["score"] for q in progress["quizzes"]] == [50]
        assert progress["reviews"]["done"] == 0
        assert progress["tomorrow_reviews"] == 1
        assert progress["mastery_changes"] == []
        assert progress["concepts_lit"] == []
        async with factory() as db:
            schedule = await db.scalar(select(ReviewSchedule).where(ReviewSchedule.user_id == uid))
            review_id, scheduled_date = schedule.id, schedule.scheduled_date
            assert scheduled_date > utc_now_db()
            assert (await db.get(StudySession, session_id)).ended_at is not None
            assert (await db.get(Chapter, chapter_id)).mastery_level == 12
            assert await db.scalar(select(func.count(OutputEvaluation.id))) == 1
            assert await db.scalar(select(func.count(ChapterQuizAttempt.id))) == 1
            feedback = (await db.scalars(select(LearnerEvidence))).one()
            assert feedback.source_type == "task_evaluation"
            assert feedback.evidence_category == "indirect"
            assert feedback.payload["verification"] == "unverified"

        # Advance the test clock, not the persisted due date, to tomorrow's review.
        tomorrow = scheduled_date + timedelta(minutes=1)
        for module in ("app.routers.review", "app.services.day_progress", "app.services.learning_event_service"):
            monkeypatch.setattr(module + ".utc_now_db", lambda: tomorrow)
        assert (await get("/api/review/due-count"))["due_count"] == 1
        due_tasks = await get("/api/review/tasks?scope=due")
        assert [r["task_id"] for r in due_tasks] == [review_id]
        review_body = {"attempt_id": str(uuid4()), "quality": 3, "user_answer": "Recalled with effort"}
        reviewed = await post(f"/api/review/tasks/{review_id}/complete", review_body)
        assert await post(f"/api/review/tasks/{review_id}/complete", review_body) == reviewed
        assert (await get("/api/review/due-count"))["due_count"] == 0
        second_day = await get("/api/learning/day-progress")
        assert second_day["reviews"]["done"] == 1
        assert second_day["reviews"]["remembered"] == 1
        assert second_day["reviews"]["by_type"]["chapter"] == 1
        assert second_day["quizzes"] == [] and second_day["evaluations"] == []
        previous_day = await get("/api/learning/day-progress?day=yesterday")
        assert [q["score"] for q in previous_day["quizzes"]] == [50]
        assert [e["score"] for e in previous_day["evaluations"]] == [85]
        async with factory() as db:
            events = (await db.scalars(select(LearningEvent).where(LearningEvent.user_id == uid))).all()
            assert sum(e.event_type == "task.completed" for e in events) == 1
            assert sum(e.event_type == "task.evaluated" for e in events) == 1
            assert sum(e.event_type == "practice.answered" for e in events) == 1
            assert sum(e.event_type == "review.completed" for e in events) == 1
            assert (await db.get(ReviewSchedule, review_id)).scheduled_date > scheduled_date
        # One generation, one grading, one evaluation despite all lost-response replays.
        assert len(calls) == 3
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        await client.aclose()
        await fake_client.aclose()
        await engine.dispose()
