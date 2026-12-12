"""M06: one physical answer, multiple due schedules, one evidence fact."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import (  # noqa: F401
    BASE, bank, clock, finish_remediation, site, submission, verified_failure,
)
from test_phase3_settlement_continuation import FakeProvider

from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.outcome import OutcomeRetest
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.side_thread import ChatSideThread
from app.services.learning_candidates import due_candidate
from app.services.projection_outbox_service import replay_projections
from app.services.review_equivalence import pin_question_card, retest_group
from app.services.session_settlement_service import settle_conversation_session
from app.services.side_thread_service import convert_side_thread_to_anki

pytestmark = pytest.mark.asyncio


async def queued(site, bank, clock):
    failure = await verified_failure(site, bank)
    plan = await site.remediate(failure["evaluation_id"])
    await finish_remediation(site, plan)
    source = (await site.questions(bank))[bank.alternate_id]
    return plan["retest"]["id"], source


async def reviews(site, bank, source, due):
    async with site.sessions.begin() as db:
        wrong = WrongQuestion(user_id=1, question_id=source["question_id"], concept_id=bank.concept_id,
                              next_review_at=due, mastery_status="partial")
        other = WrongQuestion(user_id=1, question_id=bank.initial_id, concept_id=bank.concept_id)
        db.add_all([wrong, other])
        await db.flush()
        tasks = [ReviewSchedule(user_id=1, item_type="question", item_id=item.id, scheduled_date=due)
                 for item in (wrong, other)]
        cards = [AnkiCard(user_id=1, chapter_id=bank.chapter_id, concept_id=bank.concept_id,
                          due_at=due, front=source["question_text"], back="TypeError") for _ in range(3)]
        db.add_all(tasks + cards)
        await db.flush()
        for card in cards[:2]:
            assert await pin_question_card(db, 1, task_id=bank.task_id, card_id=card.id,
                                           question_id=source["question_id"], revision=source["revision"])
        cards[1].back = "edited after binding"
        return [t.id for t in tasks], [c.id for c in cards]


async def test_one_answer_grouped_and_spent_once_across_routes(site, bank, clock):
    rid, source = await queued(site, bank, clock)
    clock.advance(4)
    tasks, cards = await reviews(site, bank, source, clock.now())
    async with site.sessions() as db:
        primary, counts = await due_candidate(db, 1, clock.now(), [bank.material_id])
        assert counts["due_reviews"] == 2 and counts["due_anki"] == 3
        assert primary["review_group"]["review_ids"] == tasks
        assert primary["review_group"]["card_ids"] == cards[:1]
        row = await db.get(OutcomeRetest, rid)
        group = (await retest_group(db, 1, row, clock.now()))["review_group"]
        assert group == {**primary["review_group"], "retest_id": rid, "size": 4}
        assert await retest_group(db, 2, row, clock.now()) == {}
        assert not db.dirty and not db.new

    body = submission(source, answer="TypeError")
    responses = await asyncio.gather(site.submit(bank, body), site.submit(bank, body),
                                     site.submit(bank, submission(source, answer="TypeError")))
    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()["evaluation_id"] for r in responses}) == 1
    for answer, status in (("TypeError", 200), ("Other", 409)):
        result = await site.request("POST", f"{BASE}/retests/{rid}/answer",
                                    json={"answer_text": answer, "without_hints": True})
        assert result.status_code == status
    clock.advance(20)
    assert (await site.submit(bank, body)).status_code == 200
    async with site.sessions.begin() as db:
        retest = await db.get(OutcomeRetest, rid)
        assert retest.status == "passed" and retest.response_score == 100
        assert retest.linked_evaluation_id == responses[0].json()["evaluation_id"]
        assert retest.source_ref["source_event_id"] == responses[0].json()["source_event_id"]
        await replay_projections(db, 1, concept_id=bank.concept_id)
        assert await db.scalar(select(func.count()).select_from(LearnerEvidence)) == 2  # failure + new answer
        review = await db.get(ReviewSchedule, tasks[0])
        wrong = await db.get(WrongQuestion, review.item_id)
        assert review.repetitions == wrong.review_count == 1
        assert wrong.mastery_status == "partial" and wrong.next_review_at == review.scheduled_date
        assert review.scheduled_date > review.completed_at
        assert (await db.get(ReviewSchedule, tasks[1])).last_review_at is None
        assert [(await db.get(AnkiCard, cid)).repetitions for cid in cards] == [1, 0, 0]
        assert await db.scalar(select(func.count()).select_from(LearningEvent).where(
            LearningEvent.event_type == "review.completed")) == 2


@pytest.mark.parametrize("case", ["early", "assisted", "unknown", "skipped", "answered", "stale", "retracted"])
async def test_never_borrow_time_help_version_or_overwrite(site, bank, clock, case):
    rid, source = await queued(site, bank, clock)
    if case != "early":
        clock.advance(4)
    tasks, cards = await reviews(site, bank, source, clock.now() + timedelta(days=1 if case == "early" else 0))
    async with site.sessions.begin() as db:
        row = await db.get(OutcomeRetest, rid)
        if case == "skipped":
            row.status = "skipped"
        if case == "answered":
            row.response_text = "retain me"
        if case == "stale":
            (await db.get(Question, bank.alternate_id)).content += "（新版）"
        if case == "retracted":
            (await db.get(ReviewSchedule, tasks[0])).is_archived = True
            (await db.get(AnkiCard, cards[0])).retracted_at = clock.now()
            row.status = "skipped"
    hints = case if case in ("unknown", "assisted") else "none"
    body = submission(source, answer="TypeError", hints=hints)
    response = await site.submit(bank, body)
    assert response.status_code == (409 if case == "stale" else 200)
    if case == "early":
        clock.advance(7)
        assert (await site.submit(bank, body)).status_code == 200
    async with site.sessions() as db:
        row = await db.get(OutcomeRetest, rid)
        assert row.status == ("skipped" if case in ("skipped", "retracted") else "scheduled")
        assert row.response_text == ("retain me" if case == "answered" else None)
        assert row.linked_evaluation_id is None
        # A separate open ordinary review may still be due after skipping the formal test.
        credited = int(case in ("skipped", "answered"))
        assert (await db.get(ReviewSchedule, tasks[0])).repetitions == credited
        assert (await db.get(AnkiCard, cards[0])).repetitions == credited


async def test_ambiguous_material_never_spends_unscoped_reviews(site, bank, clock):
    rid, source = await queued(site, bank, clock)
    clock.advance(3)
    tasks, cards = await reviews(site, bank, source, clock.now())
    async with site.sessions.begin() as db:
        db.add(Goal(user_id=1, title="another goal", material_id=bank.material_id))
        await db.flush()
        assert await retest_group(db, 1, await db.get(OutcomeRetest, rid), clock.now()) == {}
    response = await site.request("POST", f"{BASE}/retests/{rid}/answer",
                                  json={"answer_text": "TypeError", "without_hints": True})
    assert response.json()["status"] == "passed"
    async with site.sessions() as db:
        assert (await db.get(ReviewSchedule, tasks[0])).repetitions == 0
        assert (await db.get(AnkiCard, cards[0])).repetitions == 0


async def test_formal_first_and_ordinary_retry_share_one_fact(site, bank, clock):
    rid, source = await queued(site, bank, clock)
    clock.advance(3)
    tasks, cards = await reviews(site, bank, source, clock.now())
    response = await site.request("POST", f"{BASE}/retests/{rid}/answer",
                                  json={"answer_text": "TypeError", "without_hints": True})
    assert response.json()["status"] == "passed"
    assert (await site.submit(bank, submission(source, answer="TypeError"))).status_code == 409
    async with site.sessions() as db:
        assert (await db.get(ReviewSchedule, tasks[0])).repetitions == 1
        assert (await db.get(AnkiCard, cards[0])).repetitions == 1
        assert await db.scalar(select(func.count()).select_from(LearnerEvidence)) == 2


async def test_bank_revision_change_invalidates_card_and_scheduled_retest(site, bank, clock):
    rid, old = await queued(site, bank, clock)
    clock.advance(3)
    _, cards = await reviews(site, bank, old, clock.now())
    async with site.sessions.begin() as db:
        (await db.get(Question, bank.alternate_id)).content += " (v2)"
    new = (await site.questions(bank))[bank.alternate_id]
    assert old["revision"] != new["revision"]
    assert (await site.submit(bank, submission(new, answer="TypeError"))).json()["passed"]
    async with site.sessions() as db:
        assert (await db.get(AnkiCard, cards[0])).repetitions == 0
        assert (await db.get(OutcomeRetest, rid)).response_text is None


async def test_scheduler_failure_keeps_verified_answer_and_due_rows(site, bank, clock, monkeypatch, caplog):
    source = (await site.questions(bank))[bank.alternate_id]
    tasks, cards = await reviews(site, bank, source, clock.now())

    def broken(*args, **kwargs):
        raise ValueError("synthetic legacy failure")

    monkeypatch.setattr("app.services.review_equivalence.apply_review", broken)
    assert (await site.submit(bank, submission(source, answer="TypeError"))).json()["passed"]
    assert "Equivalent review deferred" in caplog.text
    async with site.sessions() as db:
        assert (await db.get(ReviewSchedule, tasks[0])).repetitions == 0
        assert (await db.get(AnkiCard, cards[0])).repetitions == 0
        assert await db.scalar(select(func.count()).select_from(LearnerEvidence)) == 1


async def test_curiosity_cannot_create_cards_and_explicit_conversion_is_idempotent(site):
    async with site.sessions.begin() as db:
        conv = ChatConversation(user_id=1, title="Curiosity")
        db.add(conv)
        await db.flush()
        msgs = [ChatMessage(conversation_id=conv.id, role=role, content=text) for role, text in (
            ("user", "只是好奇，为什么还有这种写法？"), ("assistant", "你弄混了两个概念"))]
        thread = ChatSideThread(user_id=1, term="Example", conversation_id=conv.id,
                                review_prompt="explicit", review_answer="answer")
        db.add_all([thread, *msgs])
    provider = FakeProvider(lambda *_: {
        "cards": [{"front": "一张卡片", "back": "错误判断", "distill_tier": "explicit_self_report",
                   "evidence_message_ids": [msg.id for msg in msgs]}],
        "wrong_questions": [{"content": "不应转卡", "answer": "错误", "evidence_message_ids": [msgs[1].id]}],
    })
    async with site.sessions() as db:
        result = await settle_conversation_session(db, 1, conv.id, provider=provider)
        await db.commit()
        assert not result["created_cards"] and not result["created_wrong_questions"]
    async def convert():
        async with site.sessions.begin() as db:
            row = await db.get(ChatSideThread, thread.id)
            return await convert_side_thread_to_anki(db, 1, row, tags="manual")
    first, second = await asyncio.gather(convert(), convert())
    assert first[0].id == second[0].id and first[1] != second[1]
    async with site.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(AnkiCard)) == 1
