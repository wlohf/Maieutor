"""Release gate: 14 user paths, run against migrated SQLite and PostgreSQL."""

from datetime import timedelta
from uuid import uuid4
import pytest
from sqlalchemy import select
from test_first_party_outcome_loop import (  # noqa: F401
    isolated_database_url,
    migrated_database_url,
    migrated_database,
    site,
    bank,
    clock,
    submission,
)
from test_g1_c03_c05_time_intent import _prepare_ready_retest
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.anki import AnkiCard
from app.models.question import Question
from app.models.outcome import OutcomeRetest
from app.models.learning_event import LearningEvent
from app.services.learning_session_context import build_learning_session_context
from app.services.today_primary_action_service import resolve_today_primary_action
from app.services.handoff_refinement import prepare_handoff, apply_chat_instruction, get_active_directives
from app.services.chat_question_sets import create_coach_question_set, blocks_for_messages
from app.services.north_star_metrics_service import build_north_star_metrics
from app.config import settings
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio


async def test_v2_formal_no_help_signal(site, bank, monkeypatch):
    from app.services.chat_question_sets import create_submittable_question_set

    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", True)
    async with site.sessions.begin() as db:
        db.add(
            ChatConversation(
                id=67, user_id=1, material_id=bank.material_id, chapter_id=bank.chapter_id, title="test"
            )
        )
        await db.flush()
        question = await db.get(Question, bank.initial_id)
        block = await create_submittable_question_set(
            db,
            1,
            67,
            title="review",
            questions=[
                dict(
                    id=1,
                    text=question.content,
                    binding=dict(
                        kind="formal_outcome",
                        goal_id=bank.goal_id,
                        task_id=bank.task_id,
                        question_id=bank.initial_id,
                        hint_exposure="unknown",
                    ),
                )
            ],
        )
    req = {k: block[k] for k in ("block_id", "conversation_id", "version", "message_id")}
    req["items"] = [dict(question_id=1, attempt_id=str(uuid4()), answer_text="B")]
    resp = await site.request("POST", "/api/coach/question-sets/submit", json=req)
    assert resp.status_code == 200, resp.text[:200]
    result = resp.json()["results"][0]
    assert result["hint_exposure"] == "unknown"
    assert not result["l2_credited"]


async def test_actual_deadline_budget(site, bank, clock):
    from app.models.adaptive_schedule import LearningAvailability

    rid, now = await _prepare_ready_retest(site, bank, clock)
    async with site.sessions.begin() as db:
        db.add(
            LearningAvailability(
                user_id=1, goal_id=bank.goal_id, default_minutes=2, weekday_minutes={}, time_zone="UTC"
            )
        )
        db.add(
            AnkiCard(
                user_id=1, chapter_id=bank.chapter_id, front="What is a string?", back="text", due_at=now
            )
        )
    async with site.sessions() as db:
        ui = await resolve_today_primary_action(db, 1, now=now)
        ctx = await build_learning_session_context(db, 1, topic="接着学", now=now)
        assert ctx["recommended_next_step"]["kind"] == "micro_action"
        assert ui["primary_action"]["meta"].get("retest_id") != rid
        assert not (ui["primary_action"]["estimated_minutes"] == 0 and ui["primary_action"]["route"])


async def test_entry_preface(site):
    from app.models.material import Material, Chapter
    from app.services.chapter_prep_service import resolve_first_lesson_entry

    async with site.sessions.begin() as db:
        m = Material(
            user_id=1,
            title="分布式系统导论",
            file_type="pdf",
            content_status="extracted",
            outline_status="ready",
        )
        db.add(m)
        await db.flush()
        pre = Chapter(
            material_id=m.id,
            title="前言",
            order_index=0,
            content="本书讨论分布式系统中的共识与容错基础问题，感谢各位读者。",
            content_status="ready",
        )
        first = Chapter(
            material_id=m.id,
            title="第 1 章 复制与日志",
            order_index=1,
            content="状态机复制要求所有副本按相同顺序执行确定性状态转移，从而在节点故障后仍保持一致。",
            content_status="ready",
        )
        db.add_all([pre, first])
    async with site.sessions() as db:
        prep = await resolve_first_lesson_entry(db, m.id, user_id=1)
        ui = await site.request("GET", "/api/today/primary-action")
        assert ui.status_code == 200
        action = ui.json()["primary_action"]
        assert action["meta"]["chapter_id"] == prep["chapter_id"] == first.id


async def test_closure_no_answer(site):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(ChatConversation(id=92, user_id=1, title="查词", updated_at=now))
        await db.flush()
        db.add(
            ChatMessage(conversation_id=92, role="user", content="只查一下单词，不用考我。", created_at=now)
        )
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=92, now=now)
    resp = await site.request("GET", "/api/learning/handoffs/auto")
    assert resp.status_code == 200
    assert not resp.json().get("natural_closure")


async def test_manual_mark_changes_progress(site, bank):
    from app.models.question import WrongQuestion

    async with site.sessions.begin() as db:
        wrong = WrongQuestion(
            user_id=1,
            question_id=bank.initial_id,
            concept_id=bank.concept_id,
            mastery_status="not_mastered",
        )
        db.add(wrong)

    async def progress():
        r = await site.request(
            "GET",
            "/api/learning/progress-engine?include_non_textbook=true&w_chapter=0&w_wrong=1&w_output=0&w_quiz=0",
        )
        assert r.status_code == 200, r.text[:200]
        return next(item for item in r.json()["materials"] if item["material_id"] == bank.material_id)

    a = await progress()
    updated = await site.request(
        "PUT", f"/api/wrong-questions/{wrong.id}", json={"mastery_status": "mastered"}
    )
    assert updated.status_code == 200
    b = await progress()
    assert b["wrong_fix_rate"] > a["wrong_fix_rate"]
    assert b["overall_progress"] == a["overall_progress"]
    assert a["question_type_coverage"] == b["question_type_coverage"]


async def test_criterion_revision(site, bank):
    from app.services.outcome_question_service import encode_question_transfer_metadata

    async def change(v):
        async with site.sessions.begin() as db:
            q = await db.get(Question, bank.initial_id)
            q.explanation = encode_question_transfer_metadata(
                dict(
                    criterion_version=v,
                    question_family="f",
                    scenario_key="s",
                    tags_verified=True,
                    method_hint_hidden=True,
                    constraints=["abc"],
                )
            )
        return (await site.questions(bank))[bank.initial_id]

    a = await change("v1")
    b = await change("v2")
    r = await site.submit(bank, submission(a, answer="B", hints="none"))
    assert a["revision"] != b["revision"]
    assert r.status_code == 409


async def test_unbound_task_leak(site, bank, clock):
    rid, now = await _prepare_ready_retest(site, bank, clock)
    async with site.sessions.begin() as db:
        conversation = ChatConversation(user_id=1, chapter_id=bank.chapter_id, material_id=bank.material_id)
        db.add(conversation)
    async with site.sessions() as db:
        for binding in ({"task_id": bank.task_id}, {"goal_id": bank.goal_id}, {"conversation_id": conversation.id}, {}):
            ctx = await build_learning_session_context(
                db, 1, **binding, topic="我只有十分钟，今天先讲法语发音", now=now
            )
            assert ctx["retest"] is ctx["active_task"] is ctx["goal_summary"] is None
            assert ctx["recommended_next_step"]["kind"] == "explicit_topic"
            assert "法语发音" in ctx["lesson_plan"]["focus"] and "action_route" not in ctx
        resumed = await build_learning_session_context(db, 1, topic="接着学", now=now)
        assert resumed["recommended_next_step"] == {"kind": "take_retest", "retest_id": rid}


async def test_unsubstantiated_l1(site, bank):
    from app.services.coach_answer_feedback import record_coach_practice_result
    from app.models.material import Chapter

    tid = str(uuid4())
    async with site.sessions.begin() as db:
        (
            await db.get(Chapter, bank.chapter_id)
        ).content = "Python: a failed conversion may raise ValueError."
        db.add(
            ChatConversation(
                id=90, user_id=1, title="test", material_id=bank.material_id, chapter_id=bank.chapter_id
            )
        )
        await db.flush()
        db.add(ChatMessage(conversation_id=90, role="assistant", content="练习：请解释异常分类。"))
        await db.flush()
        db.add_all(
            [
                ChatMessage(conversation_id=90, role="user", turn_id=tid, content="B"),
                ChatTurn(
                    id=tid,
                    user_id=1,
                    conversation_id=90,
                    request_hash=tid,
                    status="streaming",
                    updated_at=utc_now_db(),
                ),
            ]
        )
        await db.flush()
        result = await record_coach_practice_result(
            db,
            1,
            90,
            tid,
            dict(
                question="请解释异常分类。",
                user_answer="B",
                verdict="correct",
                concept_id=bank.concept_id,
                chapter_id=bank.chapter_id,
                mode="verifiable_textbook",
                rubric_points=[
                    dict(
                        point_id="one",
                        label="未在教材中出现的要点",
                        status="covered",
                        source_ref="missing:123",
                    )
                ],
                facets=[dict(facet="mechanism", verdict="covered")],
            ),
        )
        ev = await db.get(LearningEvent, result["event_id"])
        assert not ev.event_data["facets"]
        assert not ev.event_data["durable_diagnostic_allowed"]


async def test_question_sources(site, bank, monkeypatch):
    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", True)
    turn = str(uuid4())
    async with site.sessions.begin() as db:
        db.add(
            ChatConversation(
                id=72, user_id=1, material_id=bank.material_id, chapter_id=bank.chapter_id, title="test"
            )
        )
        await db.flush()
        reply = ChatMessage(conversation_id=72, role="assistant", turn_id=turn, content="test")
        db.add(reply)
        await db.flush()
    created = await site.request(
        "POST",
        "/api/conversations/72/question-set",
        json={"request_id": str(uuid4()), "goal_id": bank.goal_id},
    )
    assert created.status_code == 200, created.text
    mid = created.json()["message_id"]
    await create_coach_question_set(
        1, 72, turn, {"questions": [{"text": "What is an exception?"}]}, sessionmaker=site.sessions
    )
    async with site.sessions() as db:
        blocks = await blocks_for_messages(db, 1, 72, [reply.id, mid])
        assert all(blocks[i][0]["action"] == "submit_inline" for i in (mid, reply.id))


async def test_retest_spoiler(site, bank, clock):
    rid, now = await _prepare_ready_retest(site, bank, clock)
    async with site.sessions.begin() as db:
        retest = await db.get(OutcomeRetest, rid)
        q = await db.get(Question, retest.question_id)
        leak = AnkiCard(
            user_id=1,
            chapter_id=bank.chapter_id,
            concept_id=bank.concept_id,
            front=q.content,
            back=q.answer,
            due_at=now - timedelta(hours=1),
        )
        db.add(leak)
    async with site.sessions() as db:
        short = await resolve_today_primary_action(db, 1, now=now, available_minutes=2)
        ctx = await build_learning_session_context(db, 1, topic="我只有两分钟，接着学", now=now)
        assert q.content not in str(short) and q.content not in str(ctx)
        assert ctx["recommended_next_step"].get("card_id") != leak.id
        assert short["primary_action"]["meta"].get("card_id") != leak.id


async def test_skip_review(site, bank, clock):
    rid, now = await _prepare_ready_retest(site, bank, clock)
    async with site.sessions() as db:
        skip = await resolve_today_primary_action(db, 1, now=now, skip_review_today=True)
        for msg in [
            "我只有十分钟，今天先讲法语发音",
            "我只有十分钟，接着学，但不要考我",
            "接着学，今天先不复习",
        ]:
            ctx = await build_learning_session_context(db, 1, goal_id=bank.goal_id, topic=msg, now=now)
            assert ctx["recommended_next_step"]["kind"] != "take_retest"
            assert ctx["teaching_move"]["move"] != "independent_check"
            assert ctx["retest"] is None
        assert skip["primary_action"]["meta"].get("retest_id") != rid


async def test_changed_action_plan(site, bank):
    from app.models.goal import Task

    now = utc_now_db()
    async with site.sessions.begin() as db:
        (await db.get(Task, bank.task_id)).estimated_minutes = 7
        db.add(AnkiCard(user_id=1, chapter_id=bank.chapter_id, front="new choice", back="test", due_at=now))
    async with site.sessions() as db:
        before = await resolve_today_primary_action(db, 1, now=now)
        assert before["rolling_brief"]["estimated_minutes"] == before["primary_action"]["estimated_minutes"] == 7
        after = await resolve_today_primary_action(
            db, 1, now=now, exclude_action_id=before["primary_action"]["meta"]["action_id"]
        )
        assert after["primary_action"]["meta"]["action_id"] != before["primary_action"]["meta"]["action_id"]
        assert before["primary_action"]["title"] not in after["rolling_brief"]["focus"]
        assert after["rolling_brief"]["estimated_minutes"] == after["primary_action"]["estimated_minutes"]


async def test_metrics_actual(site, bank, clock):
    from app.services.outcome_question_service import encode_question_transfer_metadata

    async with site.sessions.begin() as db:
        for qid, family, scenario, constraints in [
            (bank.initial_id, "sku_lookup", "ecommerce_sku", ["exact_sku"]),
            (
                bank.alternate_id,
                "policy_lookup",
                "hr_policy_effective_date",
                ["effective_date", "semantic_plus_exact"],
            ),
        ]:
            q = await db.get(Question, qid)
            q.explanation = encode_question_transfer_metadata(
                dict(
                    question_family=family,
                    scenario_key=scenario,
                    constraints=constraints,
                    criterion_version="v1",
                    method_hint_hidden=qid == bank.alternate_id,
                    tags_verified=True,
                    metadata_source="verified_bank",
                )
            )
    questions = await site.questions(bank)
    for qid, answer in [(bank.initial_id, "B"), (bank.alternate_id, "TypeError")]:
        result = await site.submit(bank, submission(questions[qid], answer=answer, hints="none"))
        assert result.status_code == 200 and result.json()["score"] == 100
        if qid == bank.initial_id:
            clock.advance(7)
    async with site.sessions() as db:
        verified = [
            e
            for e in (await db.scalars(select(LearningEvent).where(LearningEvent.user_id == 1))).all()
            if (e.event_data or {}).get("strict_unfamiliar_transfer") is True
        ]
        metrics = await build_north_star_metrics(db, 1, now=clock.now() + timedelta(hours=1))
        strict = metrics["learning_quality"]["strict_scenario_transfer"]
        assert len(verified) == strict["samples"] == strict["passed"] == 1


async def test_directive_after_real_attempt(site, bank, clock):
    t = clock.now() - timedelta(minutes=10)
    async with site.sessions.begin() as db:
        db.add(
            ChatConversation(
                id=91,
                user_id=1,
                title="test",
                material_id=bank.material_id,
                chapter_id=bank.chapter_id,
                updated_at=t,
            )
        )
        await db.flush()
        db.add(ChatMessage(conversation_id=91, role="user", content="下次先做检查异常类型", created_at=t))
        await db.flush()
        view = await prepare_handoff(db, 1, conversation_id=91, now=t, timezone="UTC")
        applied = await apply_chat_instruction(db, 1, view, "下次先做检查异常类型", now=t, timezone="UTC")
    qs = await site.questions(bank)
    r = await site.submit(bank, submission(qs[bank.initial_id], answer="B", hints="none"))
    assert r.status_code == 200 and r.json()["score"] == 100
    async with site.sessions() as db:
        active = await get_active_directives(
            db, 1, f"goal:{bank.goal_id}", clock.now().date(), now=clock.now()
        )
        assert applied["applied"] and not active
