"""Multiple distinct subject question banks: real HTTP answers -> teaching revision.

All tests create disposable PostgreSQL/SQLite databases through the existing
migrated_database fixtures. No paid LLM, prod Test account or fabricated score.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from test_first_party_outcome_loop import (  # noqa: F401
    BASE, configure_policy, finish_remediation, migrated_database,
    migrated_database_url, isolated_database_url, site, clock, seed_bank,
    submission, verified_failure,
)
from app.models.question import Question
from app.services.learning_session_context import build_learning_session_context
from app.services.rolling_study_service import explicit_available_minutes as brief_minutes

pytestmark = pytest.mark.asyncio

BANKS = [
    ("Python 异常", "int('abc') 属于哪类错误？", "int([]) 的异常类型？", "TypeError", "ValueError"),
    ("Agent Tool Calling", "工具执行由模型还是 Runtime 负责？", "Tool JSON Schema 校验应由哪个运行组件完成？", "Runtime", "LLM"),
    ("RAG 辨别", "Dense 与 Sparse 的作用有什么差别？", "设备 ABC-200 编号应由何种精确检索优先过滤？", "BM25", "Dense"),
    ("基础英语", "She does vs do 的形式怎么选？", "She ___ play tennis on Sunday?", "does", "do"),
]


async def test_same_topic_changes_scaffolding_and_one_turn_preferences_do_not_change_ability(site):
    bank = await seed_bank(site, title="异常分类")
    await configure_policy(site, bank)
    questions = await site.questions(bank)

    async def move(topic):
        async with site.sessions() as db:
            context = await build_learning_session_context(db, 1, goal_id=bank.goal_id, task_id=bank.task_id, topic=topic)
            return context["teaching_move"]

    assert (await move("解释异常分类"))["move"] == "worked_example"
    await verified_failure(site, bank)
    assert (await move("解释异常分类"))["move"] == "contrastive_examples"
    failed = await site.submit(bank, submission(questions[bank.alternate_id], answer="ValueError"))
    assert failed.json()["score"] == 0
    assert (await move("解释异常分类"))["move"] == "prerequisite_probe"
    assert (await move("讲讲向量检索"))["move"] == "worked_example"
    assert await move("今天只有十分钟，接着学") == {"move": "short_example", "questions": 0, "minutes": 10}
    assert await move("直接回答，不要追问") == {"move": "answer_directly", "questions": 0}
    assert await move("我太累了") == {"move": "pause", "questions": 0}
    assert (await move("解释异常分类"))["move"] == "prerequisite_probe"
    passed = await site.submit(bank, submission(questions[bank.initial_id], answer="B"))
    assert passed.json()["score"] == 100
    assert (await move("解释异常分类"))["move"] == "fade_support"
    assert brief_minutes("只有半小时") == 30
    assert brief_minutes("I only have 5 minutes") == 5
    assert brief_minutes("这道题只有十分") is None


@pytest.mark.parametrize("subject, initial, alternate, correct, wrong", BANKS, ids=[x[0] for x in BANKS])
@pytest.mark.parametrize("retest_should_pass", [True, False], ids=["transfer_pass", "repeat_fail"])
async def test_distinct_subject_outcomes_adapt_conservatively(
    site, clock, subject, initial, alternate, correct, wrong, retest_should_pass,
):
    bank = await seed_bank(site, title=subject)
    async with site.sessions.begin() as db:
        primary = await db.get(Question, bank.initial_id)
        change = await db.get(Question, bank.alternate_id)
        primary.content = initial
        change.content = alternate
        change.answer = correct
        primary.options = ["A. Wrong", "B. Source verified"]
    await configure_policy(site, bank)

    original = await verified_failure(site, bank)
    followup = await site.remediate(original["evaluation_id"])
    assert len(followup["created"]) == 1
    await finish_remediation(site, followup)
    clock.advance(6)
    retest_id = followup["retest"]["id"]
    answer = correct if retest_should_pass else wrong
    recorded = await site.request("POST", f"{BASE}/retests/{retest_id}/answer",
                                  json={"answer_text": answer, "without_hints": True})
    assert recorded.status_code == 200, recorded.text
    expected_status = "passed" if retest_should_pass else "failed"
    assert recorded.json()["status"] == expected_status
    async with site.sessions() as db:
        context = await build_learning_session_context(
            db, 1, goal_id=bank.goal_id, task_id=bank.task_id, now=clock.now(),
        )
    strategy = context["teaching_adjustment"]
    assert strategy["source"] == "verified_assessment_metadata_only"
    assert strategy["root_cause"] == "unknown"
    assert strategy["cause_requires_confirmation"]
    assert strategy["requires_explicit_plan_confirmation"]
    assert not strategy["skill_mastery_verified"]
    assert strategy["max_daily_remediation"] == 2
    assert strategy["independent_failures"] == (0 if retest_should_pass else 1)
    assert strategy["independent_passes"] == (1 if retest_should_pass else 0)
    assert strategy["method"] == ("spaced_transfer" if retest_should_pass else "contrastive_examples")
    if not retest_should_pass:
        assert context["recommended_next_step"]["kind"] == "review_failed_retest"
    else:
        assert context["retest"]["mastery_status"] in (
            "goal_assessment_verified", "provisional_needs_independent_evidence",
        )

    # Independent account cannot use the same goal scope for a strategy report.
    other = await site.request(
        "GET", "/api/coach/context/next-action", user_id=2,
        params={"goal_id": bank.goal_id},
    )
    assert other.status_code == 404


async def test_two_independent_retest_failures_change_teaching_strategy(site, clock):
    """A repeated *observed* failure changes method without asserting a cause."""
    bank = await seed_bank(site, title="repeated Python exception misconception")
    # A second real source-backed transfer question is required. Without it,
    # the next round must pause as needs_question rather than fabricate one.
    async with site.sessions.begin() as db:
        db.add(Question(user_id=1, chapter_id=bank.chapter_id,
                        content="int({}) 会抛出哪种类型异常？",
                        question_type="fill_blank", answer="TypeError"))
    await configure_policy(site, bank)

    for round_number in (1, 2):
        attempt = await verified_failure(site, bank)
        plan = await site.remediate(attempt["evaluation_id"])
        await finish_remediation(site, plan)
        clock.advance(6)
        retest = await site.request(
            "POST", f"{BASE}/retests/{plan['retest']['id']}/answer",
            json={"answer_text": "ValueError", "without_hints": True},
        )
        assert retest.status_code == 200 and retest.json()["status"] == "failed"
        async with site.sessions() as db:
            snapshot = await build_learning_session_context(
                db, 1, goal_id=bank.goal_id, task_id=bank.task_id, now=clock.now(),
            )
        teaching = snapshot["teaching_adjustment"]
        assert teaching["independent_failures"] == round_number
        assert teaching["method"] == ("contrastive_examples" if round_number == 1 else "prerequisite_probe")
        assert teaching["root_cause"] == "unknown"
        assert teaching["requires_explicit_plan_confirmation"]


async def test_new_cycle_replay_protection_and_no_reused_transfer_question(site, clock):
    """After a failed retest: original request replay stays idempotent, new
    real attempt can repeat the same wrong text, but cannot reuse old retest Q.
    """
    from test_first_party_outcome_loop import submission
    bank = await seed_bank(site, title="boundary check: no more fresh variant")
    await configure_policy(site, bank)
    questions = await site.questions(bank)
    payload = submission(questions[bank.initial_id])
    initial_response = await site.submit(bank, payload)
    assert initial_response.status_code == 200
    original = initial_response.json()
    first_plan = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, first_plan)
    clock.advance(6)
    wrong = await site.request(
        "POST", f"{BASE}/retests/{first_plan['retest']['id']}/answer",
        json={"answer_text": "ValueError", "without_hints": True},
    )
    assert wrong.status_code == 200 and wrong.json()["status"] == "failed"

    retry = await site.submit(bank, payload)
    assert retry.status_code == 200
    assert retry.json()["evaluation_id"] == original["evaluation_id"]

    new_round = await site.submit(bank, submission(questions[bank.initial_id]))
    assert new_round.status_code == 200
    assert new_round.json()["evaluation_id"] != original["evaluation_id"]
    second_plan = await site.remediate(new_round.json()["evaluation_id"])
    assert second_plan["retest"]["status"] == "needs_question"
    assert second_plan["retest"]["question_id"] is None
    # Cannot recycle the already consumed source as independent evidence.
    await finish_remediation(site, second_plan)
    clock.advance(6)
    old_variant = questions[bank.alternate_id]
    response = await site.request(
        "POST", f"{BASE}/retests/{second_plan['retest']['id']}/answer",
        json={
            "answer_text": "TypeError", "without_hints": True,
            "question_ref": {field: old_variant[field] for field in ("question_id", "revision")},
        },
    )
    assert response.status_code == 409
