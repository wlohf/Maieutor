"""TASK-02 owner-scoped answer, remediation, retest and evidence replay."""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_external_connector_migration import (  # noqa: F401
    isolated_database_url, migrated_database, migrated_database_url,
)

from app.auth import create_access_token
from app.database import get_db
from app.main import app
from app.models.concept import Concept, ConceptLink
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence, ProjectionOutbox, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.sync import SyncReceipt
from app.models.user import User
from app.services import outcome_attempt_service, outcome_service, task_completion
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.projection_outbox_service import replay_projections
from app.utils.sync import _canonical_json
from app.utils.utc import utc_today

pytestmark = pytest.mark.asyncio
BASE = "/api/learning/outcomes"
OUTCOME_EVENT = CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED


@dataclass
class Site:
    client: httpx.AsyncClient
    sessions: async_sessionmaker

    async def request(self, method, url, *, user_id=1, **kwargs):
        headers = {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}
        return await self.client.request(method, url, headers=headers, **kwargs)

    async def questions(self, bank, *, user_id=1):
        response = await self.request("GET", f"{BASE}/tasks/{bank.task_id}/questions", user_id=user_id)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        return {question["question_id"]: question for question in response.json()["questions"]}

    async def submit(self, bank, body, *, user_id=1):
        return await self.request("POST", f"{BASE}/tasks/{bank.task_id}/attempts", user_id=user_id, json=body)

    async def remediate(self, evaluation_id):
        response = await self.request("POST", f"{BASE}/evaluations/{evaluation_id}/remediate", json={})
        assert response.status_code == 200, response.text
        return response.json()


@dataclass
class Bank:
    goal_id: int
    task_id: int
    material_id: int
    chapter_id: int
    concept_id: int
    initial_id: int
    alternate_id: int
    subjective_id: int


@dataclass
class Clock:
    day: date

    def today(self):
        return self.day

    def now(self):
        return datetime.combine(self.day, time(hour=10))

    def advance(self, days):
        self.day += timedelta(days=days)


@pytest.fixture
def clock(monkeypatch):
    value = Clock(utc_today())
    monkeypatch.setattr(outcome_service, "utc_today", value.today)
    monkeypatch.setattr(task_completion, "utc_now_db", value.now)
    monkeypatch.setattr(outcome_attempt_service, "utc_now_db", value.now)
    return value


@pytest_asyncio.fixture
async def site(migrated_database, monkeypatch):
    sessions = async_sessionmaker(migrated_database, expire_on_commit=False)

    async def isolated_db():
        async with sessions() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    async with sessions.begin() as db:
        db.add_all([
            User(id=user_id, username=f"task02-{user_id}", email=f"task02-{user_id}@example.test",
                 hashed_password="synthetic-hash", is_active=True)
            for user_id in (1, 2)
        ])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://maieutor.test") as client:
        yield Site(client, sessions)


async def configure_policy(site, bank, *, user_id=1, auto_schedule=False, daily_limit=2):
    response = await site.request("PUT", f"{BASE}/goals/{bank.goal_id}/policy", user_id=user_id, json={
        "mode": "past_exam", "source_material_id": bank.material_id,
        "daily_remediation_limit": daily_limit, "retest_delay_days": 2, "auto_schedule": auto_schedule,
    })
    assert response.status_code == 200, response.text


async def seed_bank(site, user_id=1, *, title="Python conversion"):
    async with site.sessions.begin() as db:
        material = Material(user_id=user_id, title=title, file_type="md",
                            content="Synthetic keyed question bank for the conversion chapter.")
        db.add(material)
        await db.flush()
        chapter = Chapter(material_id=material.id, title=title)
        goal = Goal(user_id=user_id, material_id=material.id, title=title)
        concept = Concept(user_id=user_id, name=title, name_normalized=title.casefold(), review_status="confirmed")
        db.add_all([chapter, goal, concept])
        await db.flush()
        task = Task(goal_id=goal.id, title="检查异常类型", chapter_id=chapter.id, status="in_progress")
        initial = Question(
            user_id=user_id, chapter_id=chapter.id, content="int('abc') 会抛出哪一种异常？",
            question_type="choice", options=["A. TypeError", "B. ValueError"], answer="B",
        )
        alternate = Question(
            user_id=user_id, chapter_id=chapter.id, content="int([]) 的异常类型是什么？",
            question_type="fill_blank", answer="TypeError",
        )
        subjective = Question(
            user_id=user_id, chapter_id=chapter.id, content="解释类型错误和数值错误的区别。",
            question_type="short_answer", answer="比较输入类型和数值的合法性。",
        )
        # An existing chapter link with a single confirmed concept must work
        # without asking the client to supply its own concept identifier.
        db.add_all([task, initial, alternate, subjective, ConceptLink(
            user_id=user_id, concept_id=concept.id, target_type="chapter", target_id=chapter.id, link_type="covers",
        )])
        await db.flush()
        return Bank(goal.id, task.id, material.id, chapter.id, concept.id, initial.id, alternate.id, subjective.id)


@pytest_asyncio.fixture
async def bank(site):
    result = await seed_bank(site)
    await configure_policy(site, result)
    return result


def question_ref(question):
    return {key: question[key] for key in ("question_id", "revision")}


def submission(question=None, *, answer="  A  ", hints="none"):
    return {
        "attempt_id": str(uuid4()),
        "question_ref": question_ref(question) if question is not None else None,
        "answer_text": answer, "hint_exposure": hints,
    }


async def verified_failure(site, bank):
    questions = await site.questions(bank)
    response = await site.submit(bank, submission(questions[bank.initial_id]))
    assert response.status_code == 200, response.text
    outcome = response.json()
    assert outcome["score"] == 0 and outcome["passed"] is False
    return outcome


async def finish_remediation(site, outcome):
    for task in outcome["created"]:
        response = await site.request("PUT", f"/api/goals/tasks/{task['id']}", json={"status": "completed"})
        assert response.status_code == 200, response.text


async def read_retest(site, retest_id, *, user_id=1):
    result = await site.request("GET", f"{BASE}/retests", user_id=user_id)
    assert result.status_code == 200, result.text
    assert result.headers["Cache-Control"] == "no-store"
    return next(item for item in result.json()["retests"] if item["id"] == retest_id)


async def objective_facts(site, bank):
    async with site.sessions() as db:
        evidence = list(await db.scalars(select(LearnerEvidence).where(
            LearnerEvidence.user_id == 1, LearnerEvidence.concept_id == bank.concept_id,
        ).order_by(LearnerEvidence.id)))
        state = await db.get(UserConceptState, (1, bank.concept_id))
        return evidence, state


async def test_real_answer_late_remediation_distinct_retest_and_replay(site, bank, clock):
    original = await verified_failure(site, bank)
    original_id = original["evaluation_id"]
    assert original["output_text"] == "  A  "
    assert original["source_ref"]["question_id"] == bank.initial_id
    assert original["assessment_status"] == "objective_verified" and original["task_completed_now"] is False
    assert original["concepts"][0]["verdict"] == "wrong"
    first, state = await objective_facts(site, bank)
    assert len(first) == state.attempt_count == 1 and state.correct_count == 0
    assert first[0].source_event_id == original["source_event_id"]
    assert first[0].source_type == "output_evaluation" and first[0].source_id == str(original_id)

    scheduled = await site.remediate(original_id)
    assert len(scheduled["created"]) == 1
    retest = scheduled["retest"]
    assert (retest["status"], retest["question_id"]) == ("scheduled", bank.alternate_id)
    assert retest["source_ref"]["revision"] != original["source_ref"]["revision"]
    repeated = await site.remediate(original_id)
    assert repeated["created"] == [] and repeated["retest"]["id"] == retest["id"]
    retest_url = f"{BASE}/retests/{retest['id']}"
    answer = {"answer_text": "TypeError", "without_hints": True}

    clock.advance(5)
    pending = await read_retest(site, retest["id"])
    assert pending["readiness"]["pending_remediation"] == 1
    assert (await site.request("POST", f"{retest_url}/answer", json=answer)).status_code == 409
    await finish_remediation(site, scheduled)
    later = await read_retest(site, retest["id"])
    assert later["readiness"]["effective_due_date"] == (clock.day + timedelta(days=2)).isoformat()
    assert (await site.request("POST", f"{retest_url}/answer", json=answer)).status_code == 409

    clock.advance(2)
    mismatched = await site.request("POST", f"{retest_url}/answer", json={
        **answer, "question_text": "这是和选定题目不同的复测题面。",
    })
    assert mismatched.status_code == 409
    graded = await site.request("POST", f"{retest_url}/answer", json=answer)
    assert graded.status_code == 200, graded.text
    assert (graded.json()["status"], graded.json()["mastery_status"]) == ("passed", "goal_assessment_verified")
    assert graded.json()["response_score"] == 100 and graded.headers["Cache-Control"] == "no-store"
    assert graded.json()["source_ref"]["scoring_version"] == original["evaluator"]["version"]
    assert (await read_retest(site, retest["id"]))["response_text"] == "TypeError"
    duplicate = await site.request("POST", f"{retest_url}/answer", json=answer)
    assert duplicate.status_code == 200 and duplicate.json() == graded.json()
    changed = await site.request("POST", f"{retest_url}/answer", json={**answer, "answer_text": "ValueError"})
    assert changed.status_code == 409
    reviewed = await site.request("POST", f"{retest_url}/review", json={"evaluation_id": original_id})
    assert reviewed.status_code == 409

    evidence, state = await objective_facts(site, bank)
    assert [(row.source_type, row.score) for row in evidence] == [("output_evaluation", 0), ("outcome_retest", 1)]
    assert (state.attempt_count, state.correct_count) == (2, 1)
    provenance = [(row.source_event_id, row.source_id, row.payload) for row in evidence]
    async with site.sessions.begin() as db:
        task = await db.get(Task, bank.task_id)
        assert task.status == "in_progress"
        events = list(await db.scalars(select(LearningEvent).where(LearningEvent.event_type == OUTCOME_EVENT)))
        ids = {row.id for row in events}
        assert ids == {row.source_event_id for row in evidence}
        assert all(set(row.event_data) == {"evaluation_id", "retest_id", "concept_ids"} for row in events)
        assert await db.scalar(select(func.count()).select_from(ProjectionOutbox).where(
            ProjectionOutbox.source_event_id.in_(ids),
        )) == 2
        await db.execute(delete(LearnerEvidence).where(LearnerEvidence.source_event_id.in_(ids)))
        await db.execute(delete(UserConceptState).where(UserConceptState.concept_id == bank.concept_id))
    for _ in range(2):
        async with site.sessions.begin() as db:
            replay = await replay_projections(db, 1, concept_id=bank.concept_id)
            assert replay["processed"] == 2 and replay["failed"] == 0
        evidence, state = await objective_facts(site, bank)
        assert sorted((row.source_event_id, row.source_id, row.payload) for row in evidence) == sorted(provenance)
        assert (state.attempt_count, state.correct_count) == (2, 1)


async def test_concurrent_duplicate_attempts_preserve_original_and_receipt_privacy(site, bank):
    questions = await site.questions(bank)
    body = submission(questions[bank.initial_id], answer="  B  ")
    alias = {**body, "attempt_id": str(uuid4()), "answer_text": "b"}
    results = await asyncio.gather(
        site.submit(bank, body), site.submit(bank, body), site.submit(bank, body), site.submit(bank, alias),
    )
    assert all(response.status_code == 200 for response in results), [r.text for r in results]
    evaluations = {response.json()["evaluation_id"] for response in results}
    assert len(evaluations) == 1
    altered = await site.submit(bank, {**alias, "answer_text": "A"})
    assert altered.status_code == 409
    async with site.sessions() as db:
        row = await db.get(OutputEvaluation, evaluations.pop())
        assert row.score == 100 and row.passed is True and row.completed_task is False
        assert row.output_text in (body["answer_text"], alias["answer_text"])
        assert await db.scalar(select(func.count()).select_from(OutputEvaluation)) == 1
        receipts = list(await db.scalars(select(SyncReceipt)))
        assert len(receipts) == 2 and len({receipt.response_body for receipt in receipts}) == 1
        assert all('"evaluation_id"' in receipt.response_body and "answer_text" not in receipt.response_body for receipt in receipts)
        existing_attempt = row.attempt_id
    with pytest.raises(IntegrityError):
        async with site.sessions.begin() as db:
            db.add(OutputEvaluation(user_id=1, attempt_id=existing_attempt, task_id=bank.task_id))
            await db.flush()
    with pytest.raises(IntegrityError):
        async with site.sessions.begin() as db:
            db.add(OutputEvaluation(user_id=9001, attempt_id=str(uuid4()), task_id=bank.task_id))
            await db.flush()
    items, state = await objective_facts(site, bank)
    assert len(items) == state.correct_count == state.attempt_count == 1


@pytest.mark.parametrize("hints,expected", [("none", 100), ("assisted", None), ("unknown", None)])
async def test_same_bound_answer_requires_independent_evidence(site, bank, hints, expected):
    initial = (await site.questions(bank))[bank.initial_id]
    submitted = await site.submit(bank, submission(initial, answer="B", hints=hints))
    assert submitted.status_code == 200, submitted.text
    result = submitted.json()
    assert result["score"] == expected
    assert (result["source_event_id"] is not None) == (expected == 100)
    evidence, _ = await objective_facts(site, bank)
    assert len(evidence) == int(expected == 100)


async def test_assisted_practice_only_earns_evidence_on_later_independent_variant(site, bank, clock):
    initial = (await site.questions(bank))[bank.initial_id]
    assisted = await site.submit(bank, submission(initial, answer="B", hints="assisted"))
    assert assisted.status_code == 200, assisted.text
    original = assisted.json()
    assert original["score"] is None and original["concepts"] == []
    assert (await objective_facts(site, bank))[0] == []
    plan = await site.remediate(original["evaluation_id"])
    assert plan["retest"]["question_id"] == bank.alternate_id
    await finish_remediation(site, plan)
    clock.advance(4)
    url = f"{BASE}/retests/{plan['retest']['id']}/answer"
    graded = await site.request("POST", url, json={"answer_text": "TypeError", "without_hints": True})
    assert graded.status_code == 200, graded.text
    assert graded.json()["status"] == "passed"
    async with site.sessions.begin() as db:
        await replay_projections(db, 1, concept_id=bank.concept_id)
    evidence, state = await objective_facts(site, bank)
    assert state.attempt_count == state.correct_count == len(evidence) == 1
    assert evidence[0].source_type == "outcome_retest"
    assert evidence[0].payload["verification"] == "verified_correct"
    assert evidence[0].payload["independent"] and not evidence[0].payload["hint_used"]


@pytest.mark.parametrize("entry", ["review", "notebook"])
async def test_self_rating_does_not_become_a_pass_on_replay(site, bank, entry):
    async with site.sessions.begin() as db:
        wrong = WrongQuestion(user_id=1, question_id=bank.initial_id, concept_id=bank.concept_id)
        db.add(wrong)
        await db.flush()
        task = ReviewSchedule(user_id=1, item_type="question", item_id=wrong.id,
                              scheduled_date=datetime.combine(utc_today(), time.min))
        db.add(task)
        await db.flush()
        url = (f"/api/review/tasks/{task.id}/complete" if entry == "review"
               else f"/api/wrong-questions/{wrong.id}/review")
    body = {"attempt_id": str(uuid4()), "quality": 5, "user_answer": "", "verification": "verified_correct"}
    for _ in range(2):
        response = await site.request("POST", url, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["honest_status"] == "self_rated"
    async with site.sessions.begin() as db:
        await replay_projections(db, 1, concept_id=bank.concept_id)
        saved = await db.get(WrongQuestion, wrong.id)
        assert saved.review_count == 1 and saved.mastery_status != "mastered"
        receipts = list(await db.scalars(select(LearningEvent).where(LearningEvent.event_type == "review.completed")))
        assert len(receipts) == 1 and receipts[0].event_data["verification"] == "self_rated"
    evidence, state = await objective_facts(site, bank)
    assert not any(item.evidence_category == "direct" for item in evidence)
    assert state is None or state.attempt_count == 0


async def test_missing_source_hints_and_subjective_answers_stay_pending(site, bank):
    questions = await site.questions(bank)
    initial = questions[bank.initial_id]
    assert initial["has_answer_key"] is True and "answer" not in initial
    subjective = questions[bank.subjective_id]
    assert subjective["has_answer_key"] is False
    pending = [
        (submission(initial, answer="B", hints="assisted"), "awaiting_review"),
        (submission(initial, answer="A", hints="unknown"), "awaiting_review"),
        (submission(subjective, answer="输入 flag x 和 flagx 的区别。"), "awaiting_review"),
        (submission(subjective, answer="输入 flagx 和 flag x 的区别。"), "awaiting_review"),
        (submission(answer="我懂了", hints="unknown"), "needs_question"),
    ]
    for body, expected in pending:
        submitted = await site.submit(bank, body)
        assert submitted.status_code == 200, submitted.text
        item = submitted.json()
        assert item["assessment_status"] == expected
        assert item["score"] is item["passed"] is item["source_event_id"] is None
        assert item["output_text"] == body["answer_text"]
    assisted = await site.submit(bank, submission(initial, answer="b", hints="none"))
    assert assisted.json()["hint_exposure"] == "assisted" and assisted.json()["score"] is None

    for invalid in (
        {**submission(initial), "score": 100},
        {**submission(initial), "answer_text": " "},
        {**submission(initial), "answer_text": "A\x00"},
    ):
        assert (await site.submit(bank, invalid)).status_code == 422
    async with site.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(OutputEvaluation)) == len(pending)
        assert await db.scalar(select(func.count()).select_from(LearningEvent)) == 0
        assert await db.scalar(select(func.count()).select_from(OutcomeRetest)) == 0
    evidence, state = await objective_facts(site, bank)
    assert evidence == [] and state is None


async def test_pending_attempt_does_not_replace_a_graded_score_in_progress(site, bank):
    questions = await site.questions(bank)
    graded = await site.submit(bank, submission(questions[bank.initial_id], answer="B"))
    assert graded.status_code == 200 and graded.json()["score"] == 100
    assisted = submission(questions[bank.alternate_id], answer="TypeError", hints="assisted")
    pending = await site.submit(bank, assisted)
    assert pending.status_code == 200 and pending.json()["score"] is None

    overview = await site.request("GET", "/api/learning/progress-engine?include_non_textbook=true")
    assert overview.status_code == 200, overview.text
    [item] = overview.json()["materials"]
    assert item["material_id"] == bank.material_id and item["output_quality"] == 100.0


async def test_owner_and_question_revision_are_checked(site, bank):
    other = await seed_bank(site, 2, title="Foreign bank")
    await configure_policy(site, other, user_id=2)
    questions = await site.questions(bank)
    me = questions[bank.initial_id]
    foreign = (await site.questions(other, user_id=2))[other.initial_id]
    request_url = f"{BASE}/tasks/{bank.task_id}/attempts"
    assert (await site.client.post(request_url, json=submission(me))).status_code == 401
    assert (await site.submit(bank, submission(me), user_id=2)).status_code == 404
    assert (await site.submit(bank, submission(foreign))).status_code == 404
    assert (await site.submit(other, submission(me), user_id=2)).status_code == 404

    async with site.sessions.begin() as db:
        question = await db.get(Question, bank.initial_id)
        question.answer = "A"
    assert (await site.submit(bank, submission(me))).status_code == 409
    refreshed = (await site.questions(bank))[bank.initial_id]
    async with site.sessions.begin() as db:
        source = await db.get(Material, bank.material_id)
        source.content += "\nRevision to a new exercise edition."
    assert (await site.submit(bank, submission(refreshed))).status_code == 409
    now = (await site.questions(bank))[bank.initial_id]
    result = await site.submit(bank, submission(now))
    assert result.status_code == 200 and result.json()["score"] == 100
    evaluation_id = result.json()["evaluation_id"]
    path = f"{BASE}/attempts/{evaluation_id}"
    assert (await site.request("GET", path, user_id=2)).status_code == 404
    assert (await site.request("GET", path)).json()["output_text"] == "  A  "
    async with site.sessions.begin() as db:
        # Replaying a mismatched ledger reference cannot project another
        # user's evaluation, even with a same-tenant concept on the event.
        await record_learning_event(db, 2, OUTCOME_EVENT, source="first_party_outcome", payload={
            "evaluation_id": evaluation_id, "retest_id": None, "concept_ids": [other.concept_id],
        })
    async with site.sessions.begin() as db:
        assert (await replay_projections(db, 2))["processed"] == 1
        assert await db.scalar(select(func.count()).select_from(LearnerEvidence).where(
            LearnerEvidence.user_id == 2,
        )) == 0


async def test_retest_source_change_requires_fresh_question_and_ai_score_stays_provisional(site, bank, clock):
    original = await verified_failure(site, bank)
    scheduled = await site.remediate(original["evaluation_id"])
    assert scheduled["retest"]["question_id"] == bank.alternate_id
    await finish_remediation(site, scheduled)
    clock.advance(6)
    async with site.sessions.begin() as db:
        question = await db.get(Question, bank.alternate_id)
        question.content = "int({}) 会抛出哪一种异常？"
    retest_id = scheduled["retest"]["id"]
    url = f"{BASE}/retests/{retest_id}"
    stale = await read_retest(site, retest_id)
    assert not stale["readiness"]["ready"] and stale["question_text"] is None
    result = await site.request("POST", f"{url}/answer", json={"answer_text": "TypeError", "without_hints": True})
    assert result.status_code == 200 and result.json()["status"] == "needs_question"
    assert result.json()["response_text"] is None
    fresh = (await site.questions(bank))[bank.alternate_id]
    due_view = await read_retest(site, retest_id)
    assert due_view["suggested_question"] == fresh and "answer" not in fresh
    answer = "我参考提示后认为是 TypeError。"
    result = await site.request("POST", f"{url}/answer", json={
        "question_ref": question_ref(fresh), "answer_text": answer, "without_hints": False,
    })
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "awaiting_review" and result.json()["response_score"] is None

    async with site.sessions.begin() as db:
        stale = OutputEvaluation(
            user_id=1, task_id=bank.task_id, output_text=answer, score=100, passed=True,
            created_at=clock.now() - timedelta(seconds=1), evaluator={"kind": "ai"},
        )
        new = OutputEvaluation(
            user_id=1, task_id=bank.task_id, output_text=answer, score=97, passed=True,
            created_at=clock.now() + timedelta(seconds=1), evaluator={"kind": "ai"},
        )
        db.add_all([stale, new])
        await db.flush()
        stale_id, new_id = stale.id, new.id
    review_url = f"{url}/review"
    assert (await site.request("POST", review_url, json={"evaluation_id": stale_id})).status_code == 409
    reviewed = await site.request("POST", review_url, json={"evaluation_id": new_id})
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "awaiting_review"
    assert reviewed.json()["mastery_status"] == "provisional_needs_independent_evidence"
    evidence, state = await objective_facts(site, bank)
    assert len(evidence) == state.attempt_count == 1 and state.correct_count == 0


async def test_without_distinct_question_retest_requires_source(site, bank, clock):
    async with site.sessions.begin() as db:
        initial = await db.get(Question, bank.initial_id)
        alternate = await db.get(Question, bank.alternate_id)
        alternate.content = initial.content
    original = await verified_failure(site, bank)
    scheduled = await site.remediate(original["evaluation_id"])
    retest = scheduled["retest"]
    assert retest["status"] == "needs_question" and retest["question_id"] is None
    await finish_remediation(site, scheduled)
    clock.advance(6)
    url = f"{BASE}/retests/{retest['id']}/answer"
    answer = {"answer_text": "我能说明类型判断的理由。", "without_hints": True}
    assert (await site.request("POST", url, json=answer)).status_code == 422
    with_text = await site.request("POST", url, json={
        **answer, "question_text": "请用自己的话解释两个异常的触发条件。",
    })
    assert with_text.status_code == 200 and with_text.json()["status"] == "awaiting_review"
    items, _ = await objective_facts(site, bank)
    assert len(items) == 1


async def test_wrong_book_card_is_bound_only_by_the_owned_live_question(site, bank, clock):
    from app.models.anki import AnkiCard
    async with site.sessions.begin() as db:
        wrong = WrongQuestion(user_id=1, question_id=bank.alternate_id, concept_id=bank.concept_id)
        db.add(wrong)
        await db.flush()
        question = await db.get(Question, bank.alternate_id)
        body = {"wrong_question_id": wrong.id, "front": question.content, "back": question.answer, "tags": "mistake"}
    exact = await site.request("POST", "/api/anki/cards", json=body)
    assert exact.status_code == 200, exact.text
    assert exact.json()["concept_id"] == bank.concept_id
    custom = await site.request("POST", "/api/anki/cards", json={**body, "back": "my own interpretation"})
    assert custom.json()["concept_id"] is None
    source = (await site.questions(bank))[bank.alternate_id]
    clock.advance(2)
    response = await site.submit(bank, submission(source, answer="TypeError"))
    assert response.status_code == 200, response.text
    async with site.sessions() as db:
        assert (await db.get(AnkiCard, exact.json()["id"])).repetitions == 1
        assert (await db.get(AnkiCard, custom.json()["id"])).repetitions == 0


async def test_skipped_retest_rejects_a_stale_page_submission(site, bank, clock):
    original = await verified_failure(site, bank)
    plan = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, plan)
    clock.advance(6)
    rid = plan["retest"]["id"]
    assert (await site.request("POST", f"{BASE}/retests/{rid}/skip")).status_code == 200
    answer = await site.request("POST", f"{BASE}/retests/{rid}/answer",
                                json={"answer_text": "TypeError", "without_hints": True})
    assert answer.status_code == 409
    assert (await read_retest(site, rid))["status"] == "skipped"
    assert len((await objective_facts(site, bank))[0]) == 1


async def test_wrong_delayed_retest_is_recorded_without_marking_a_pass(site, bank, clock):
    original = await verified_failure(site, bank)
    scheduled = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, scheduled)
    clock.advance(6)
    path = f"{BASE}/retests/{scheduled['retest']['id']}/answer"
    wrong = await site.request("POST", path, json={"answer_text": "ValueError", "without_hints": True})
    assert wrong.status_code == 200, wrong.text
    assert (wrong.json()["status"], wrong.json()["response_score"]) == ("failed", 0)
    assert wrong.json()["mastery_status"] == "needs_more_practice"
    replacement = await site.request("POST", path, json={"answer_text": "TypeError", "without_hints": True})
    assert replacement.status_code == 409
    evidence, state = await objective_facts(site, bank)
    assert [row.score for row in evidence] == [0, 0]
    assert (state.attempt_count, state.correct_count) == (2, 0)


async def test_auto_schedule_uses_global_and_per_goal_capacity_including_completed(site, bank, clock):
    another = await seed_bank(site, title="Another owner-selected bank")
    await configure_policy(site, bank, auto_schedule=True, daily_limit=1)
    await configure_policy(site, another, auto_schedule=True, daily_limit=2)
    first = (await verified_failure(site, bank))["remediation"]
    second = (await verified_failure(site, another))["remediation"]
    assert len(first["created"]) == len(second["created"]) == 1
    original_day = (clock.day + timedelta(days=1)).isoformat()
    assert first["created"][0]["planned_date"] == second["created"][0]["planned_date"] == original_day
    await finish_remediation(site, first)
    await finish_remediation(site, second)

    async def plan_again(target, answer):
        question = (await site.questions(target))[target.initial_id]
        response = await site.submit(target, submission(question, answer=answer))
        assert response.status_code == 200, response.text
        return response.json()["remediation"]["created"][0]["planned_date"]

    next_day = (clock.day + timedelta(days=2)).isoformat()
    assert await plan_again(bank, "C") == next_day
    assert await plan_again(bank, "D") == (clock.day + timedelta(days=3)).isoformat()
    assert await plan_again(another, "C") == next_day
    async with site.sessions() as db:
        rows = (await db.execute(select(Task.planned_date, func.count()).where(
            Task.planner_origin == "remediation",
        ).group_by(Task.planned_date))).all()
        assert all(count <= 2 for _, count in rows)


async def test_starter_is_repeatable_and_exposes_only_real_progress(site):
    first = await site.request("POST", f"{BASE}/starter")
    assert first.status_code == 200, first.text
    assert (await site.request("POST", f"{BASE}/starter")).json() == first.json()
    other = await site.request("POST", f"{BASE}/starter", user_id=2)
    assert other.json()["task_id"] != first.json()["task_id"]
    task = first.json()["task_id"]
    read = f"{BASE}/tasks/{task}/questions"
    assert (await site.request("GET", read, user_id=2)).status_code == 404
    unopened = (await site.request("GET", read)).json()
    assert unopened["latest_attempt"] is unopened["retest"] is unopened["feedback"] is None
    question = unopened["questions"][0]
    assert question["has_answer_key"] and len(question["options"]) == 2
    attempt = await site.request("POST", f"{BASE}/tasks/{task}/attempts",
                                 json=submission(question, answer=question["options"][0]))
    assert attempt.status_code == 200 and attempt.json()["score"] == 0
    saved = (await site.request("GET", read)).json()
    assert saved["latest_attempt"]["output_text"] == question["options"][0] and saved["feedback"]
    await site.remediate(attempt.json()["evaluation_id"])
    state = (await site.request("GET", read)).json()["retest"]
    assert state["readiness"]["pending_remediation"] == 1
    assert state["readiness"]["tasks"][0]["completed"] is False


async def test_choice_label_and_display_text_share_receipt_and_grading(site, bank):
    source = (await site.questions(bank))[bank.initial_id]
    first = await site.submit(bank, submission(source, answer="B. ValueError", hints="none"))
    assert first.status_code == 200 and first.json()["score"] == 100
    # A pre-radio release hashed the exact typed answer, case and punctuation included.
    old_identity = {"flow": "first_party_outcome_v1", "task_id": bank.task_id,
                    "question": question_ref(source), "answer": "B. ValueError"}
    async with site.sessions.begin() as db:
        old = await db.get(OutputEvaluation, first.json()["evaluation_id"])
        old.request_fingerprint = hashlib.sha256(_canonical_json(old_identity).encode()).hexdigest()
    alternate = await site.submit(bank, submission(source, answer="B", hints="none"))
    assert alternate.json()["evaluation_id"] == first.json()["evaluation_id"]
    first_wrong = await site.submit(bank, submission(source, answer="A", hints="assisted"))
    replay = await site.submit(bank, submission(source, answer="A. TypeError", hints="none"))
    assert replay.json()["evaluation_id"] == first_wrong.json()["evaluation_id"]
    assert replay.json()["score"] is None


async def test_retest_reserves_unanswered_variants_and_recovers_when_bank_grows(site, bank, clock):
    questions = await site.questions(bank)
    exposed = await site.submit(bank, submission(questions[bank.alternate_id], answer="Already seen", hints="assisted"))
    assert exposed.json()["score"] is None
    original = await verified_failure(site, bank)
    scheduled = await site.remediate(original["evaluation_id"])
    retest = scheduled["retest"]
    assert retest["status"] == "needs_question" and retest["question_id"] is None
    async with site.sessions.begin() as db:
        new = Question(user_id=1, chapter_id=bank.chapter_id, content="What does int(None) raise?",
                       question_type="choice", options=["TypeError", "ValueError"], answer="A")
        db.add(new)
        await db.flush()
        new_id = new.id
    assert "suggested_question" not in await read_retest(site, retest["id"])
    await finish_remediation(site, scheduled)
    clock.advance(6)
    view = (await site.request("GET", f"{BASE}/tasks/{bank.task_id}/questions")).json()["retest"]
    question = view["suggested_question"]
    assert question["question_id"] == new_id and question["options"] == ["TypeError", "ValueError"]
    assert "answer" not in question and "explanation" not in question
    result = await site.request("POST", f"{BASE}/retests/{retest['id']}/answer", json={
        "question_ref": question_ref(question), "answer_text": "TypeError", "without_hints": True,
    })
    assert result.json()["status"] == "passed" and result.json()["response_score"] == 100


async def test_import_bank_is_scoped_atomic_and_does_not_create_learning_evidence(site, bank):
    path = f"{BASE}/tasks/{bank.task_id}/question-bank"
    csv_text = "题目,参考答案,选项,知识点\n新题一,B,甲|乙,作用域\n新题二,词典,,作用域"
    assert (await site.request("POST", path, user_id=2, json={"csv_text": csv_text})).status_code == 404
    first = await site.request("POST", path, json={"csv_text": csv_text})
    assert first.status_code == 200 and first.json()["added"] == 2
    replay = await site.request("POST", path, json={"csv_text": csv_text})
    assert replay.json() == {**first.json(), "added": 0, "duplicates": 2}
    conflict = await site.request("POST", path, json={
        "csv_text": "题目,参考答案,选项\n不能残留,A,对|错\n新题一,A,甲|乙",
    })
    assert conflict.status_code == 409
    async with site.sessions() as db:
        assert await db.scalar(select(func.count(Question.id)).where(Question.content == "不能残留")) == 0
        assert await db.scalar(select(func.count(OutputEvaluation.id)).where(OutputEvaluation.user_id == 1)) == 0
        assert await db.scalar(select(func.count(LearnerEvidence.id)).where(LearnerEvidence.user_id == 1)) == 0
    question_id = first.json()["first_question_id"]
    view = (await site.request("GET", f"{BASE}/tasks/{bank.task_id}/questions?after_id={question_id-1}&limit=1")).json()
    assert view["next_after_id"] == question_id and view["questions"][0]["question_text"] == "新题一"
    result = await site.submit(bank, submission(view["questions"][0], answer="乙"))
    assert result.json()["score"] == 100 and result.json()["concepts"][0]["name"] == "作用域"
    assert (await site.request("GET", f"{BASE}/goals/{bank.goal_id}/policy")).json()["mode"] == "past_exam"
