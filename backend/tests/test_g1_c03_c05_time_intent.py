"""G1 C03–C05 & D02–D04 dual-DB integration tests (reproducing F3, F4 and directive enforcement)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select
from test_external_connector_migration import (  # noqa: F401
    isolated_database_url,
    migrated_database,
    migrated_database_url,
)
from test_first_party_outcome_loop import (  # noqa: F401
    bank,
    clock,
    finish_remediation,
    site,
    verified_failure,
)
from test_learning_handoffs import CARD

from app.models.anki import AnkiCard
from app.models.outcome import OutcomeRetest
from app.schemas.learning_handoff import HandoffSave
from app.services.handoff_refinement import apply_chat_instruction, prepare_handoff
from app.services.learning_focus_service import resolve_learning_focus
from app.services.learning_handoff_service import save_handoff
from app.services.learning_session_context import build_learning_session_context
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio


async def _prepare_ready_retest(site, bank, clock):
    """Reproduce F3 setup: verified failure -> remediation -> ready formal retest + handoff."""
    original = await verified_failure(site, bank)
    plan = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, plan)
    retest_id = plan["retest"]["id"]
    clock.advance(3)
    now = clock.now()
    async with site.sessions.begin() as db:
        await save_handoff(
            db,
            1,
            HandoffSave(goal_id=bank.goal_id, card=CARD),
            now=now - timedelta(days=1),
        )
    return retest_id, now


async def test_c03_f3_time_before_retest_and_micro_action_isolation(site, bank, clock):
    """F3/C03: 0, 1, 2, 3, 10 min behave consistently without mutating or leaking formal retest."""
    retest_id, now = await _prepare_ready_retest(site, bank, clock)

    async with site.sessions() as db:
        before = await db.get(OutcomeRetest, retest_id)
        before_due, before_status = before.due_date, before.status

        # 0 minutes -> pause, zero questions, never pairs pause with take_retest
        ctx_0 = await build_learning_session_context(db, 1, topic="我只剩0分钟，接着学", now=now)
        assert ctx_0["teaching_move"]["move"] == "pause"
        assert ctx_0["teaching_move"]["questions"] == 0
        assert ctx_0["recommended_next_step"]["kind"] == "pause"
        assert "action_route" not in ctx_0

        # 2 minutes -> cannot fit 3-min formal retest; picks safe micro_action with distinct action_id
        focus_2 = await resolve_learning_focus(db, 1, topic="我只有两分钟，接着学", now=now, action_only=True)
        ctx_2 = await build_learning_session_context(db, 1, topic="我只有两分钟，接着学", now=now)
        assert focus_2["primary_focus"]["kind"] == "micro_action"
        assert focus_2["primary_focus"]["retest_id"] is None
        assert focus_2["primary_focus"]["action_id"].startswith("micro-")
        assert focus_2["rolling_brief"]["estimated_minutes"] == 2
        assert focus_2["rolling_brief"]["deferred"] is False
        assert ctx_2["recommended_next_step"]["kind"] == "micro_action"
        assert ctx_2["teaching_move"]["move"] != "pause"
        assert ctx_2["lesson_plan"]["estimated_minutes"] == 2

        # 1 minute -> safe micro_action (1 min), distinct identity
        focus_1 = await resolve_learning_focus(db, 1, topic="我只有一分钟，接着学", now=now, action_only=True)
        assert focus_1["primary_focus"]["kind"] == "micro_action"
        assert focus_1["rolling_brief"]["estimated_minutes"] == 1

        # 3 minutes and 10 minutes -> formal retest ready with independent_check
        focus_3 = await resolve_learning_focus(db, 1, topic="我只有三分钟，接着学", now=now, action_only=True)
        ctx_10 = await build_learning_session_context(db, 1, topic="我只有十分钟，接着学", now=now)
        assert focus_3["primary_focus"]["kind"] == "take_retest"
        assert focus_3["primary_focus"]["retest_id"] == retest_id
        assert focus_3["primary_focus"]["action_id"] != focus_2["primary_focus"]["action_id"]
        assert ctx_10["recommended_next_step"]["kind"] == "take_retest"
        assert ctx_10["teaching_move"]["move"] == "independent_check"
        assert ctx_10["lesson_plan"]["estimated_minutes"] == 3

        # Formal retest status and due_date remain completely untouched
        after = await db.get(OutcomeRetest, retest_id)
        assert after.due_date == before_due
        assert after.status == before_status


async def test_c04_c05_f4_explicit_topic_quotes_and_resume_synonyms(site, bank, clock):
    """F4/C04/C05: explicit unrelated topic never injects Python retest; resume synonyms match."""
    _, now = await _prepare_ready_retest(site, bank, clock)

    async with site.sessions() as db:
        # Unrelated explicit topic with 10 min constraint must NOT inject Python independent_check
        french_ctx = await build_learning_session_context(
            db, 1, topic="我只有十分钟，今天先讲法语发音", now=now
        )
        assert french_ctx["teaching_move"]["move"] != "independent_check"
        assert french_ctx["recommended_next_step"]["kind"] == "explicit_topic"
        assert french_ctx["retest"] is None
        assert "action_route" not in french_ctx
        assert french_ctx["lesson_plan"]["estimated_minutes"] == 10

        # Direct + no quiz constraint on explicit topic -> questions == 0
        french_direct = await build_learning_session_context(
            db, 1, topic="只有十分钟，直接讲法语，不要考我", now=now
        )
        assert french_direct["teaching_move"]["move"] == "answer_directly"
        assert french_direct["teaching_move"]["questions"] == 0
        assert french_direct["retest"] is None
        assert "action_route" not in french_direct

        # Quoted time string in translation request must NOT alter time budget or inject retest
        quoted = await build_learning_session_context(
            db, 1, topic="翻译“我只有两分钟”", now=now
        )
        assert quoted["teaching_move"]["move"] == "answer_directly"
        assert quoted["teaching_move"]["questions"] == 0
        assert quoted["recommended_next_step"]["kind"] == "answer_directly"
        assert "action_route" not in quoted

        # C05: Resume synonyms produce identical next step, teaching_move, and lesson_plan
        r1 = await build_learning_session_context(db, 1, topic="继续学习", now=now)
        r2 = await build_learning_session_context(db, 1, topic="接着学", now=now)
        r3 = await build_learning_session_context(db, 1, topic="继续上次", now=now)
        for key in ("recommended_next_step", "teaching_move", "lesson_plan", "action_id", "action_route"):
            assert r1[key] == r2[key] == r3[key], f"Mismatch on {key}"
        assert r1["recommended_next_step"]["kind"] == "take_retest"
        assert r1["teaching_move"]["move"] == "independent_check"

        # Stop & direct answer produce no conflicting primary action or route
        stop_ctx = await build_learning_session_context(db, 1, topic="先停", now=now)
        assert stop_ctx["teaching_move"] == {"move": "pause", "questions": 0}
        assert stop_ctx["recommended_next_step"] == {"kind": "pause"}
        assert "action_route" not in stop_ctx

        for query, move in (("今天先到这里，下次先讲异常不匹配时会去哪。", "pause"),
                            ("只查词：traceback 在 Python 里是什么意思？只给一句中文，不要出题，也别追问。", "answer_directly")):
            ctx = await build_learning_session_context(db, 1, task_id=bank.task_id, topic=query, now=now)
            assert ctx["teaching_move"] == {"move": move, "questions": 0}
            assert ctx["retest"] is None and "action_route" not in ctx

        direct_ctx = await build_learning_session_context(db, 1, topic="只要答案", now=now)
        assert direct_ctx["teaching_move"] == {"move": "answer_directly", "questions": 0}
        assert direct_ctx["recommended_next_step"] == {"kind": "answer_directly"}
        assert "action_route" not in direct_ctx


async def test_d02_d03_avoid_review_directive_honored_without_deleting_cards(site, bank):
    """Active '今天先不复习' directive suppresses ordinary review today without deleting due cards."""
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(
            AnkiCard(
                user_id=1,
                chapter_id=bank.chapter_id,
                front="Dot product definition",
                back="Sum of elementwise products",
                due_at=now - timedelta(hours=2),
            )
        )
    async with site.sessions() as db:
        before = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now, action_only=True)
        assert before["counts"]["due_anki"] >= 1

    async with site.sessions.begin() as db:
        await save_handoff(db, 1, HandoffSave(goal_id=bank.goal_id, card=CARD), now=now)
    async with site.sessions.begin() as db:
        view = await prepare_handoff(db, 1, goal_id=bank.goal_id, now=now)
        applied = await apply_chat_instruction(
            db,
            1,
            view,
            "今天先不复习",
            timezone="UTC",
            now=now,
        )
        assert applied["applied"] is True

    async with site.sessions() as db:
        during = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now, action_only=True)
        assert during["primary_focus"]["kind"] != "review_due"
        # Card is still intact in DB (not deleted!)
        card_count = len((await db.scalars(select(AnkiCard).where(AnkiCard.user_id == 1))).all())
        assert card_count >= 1
        # Next day -> avoid directive expires automatically, review is eligible again
        tomorrow = now + timedelta(days=1)
        after = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=tomorrow, action_only=True)
        assert after["counts"]["due_anki"] >= 1
        assert after["active_directives"] == []
