"""G2 C10 / F5: snapshot query reduction and O(1) SQL scaling for 1 -> 10 -> 100 pending retests."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event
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

from app.models.goal import Task
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.schemas.learning_handoff import HandoffSave
from app.services.learning_focus_service import resolve_learning_focus
from app.services.learning_handoff_service import save_handoff
from app.services.learning_session_context import build_learning_session_context

pytestmark = pytest.mark.asyncio


async def _count_queries(engine, coro):
    queries: list[str] = []

    def _on_exec(_conn, _cursor, statement, *_args):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _on_exec)
    try:
        result = await coro
    finally:
        event.remove(engine, "before_cursor_execute", _on_exec)
    return result, len(queries)


async def test_c10_f5_context_sql_below_baseline_and_o1_retest_scaling(site, bank, clock, migrated_database):
    """F5 baseline was 83 SQL queries; scaling 1 -> 10 -> 100 pending retests must not add per-retest SQL."""
    original = await verified_failure(site, bank)
    plan = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, plan)
    clock.advance(3)
    now = clock.now()
    async with site.sessions.begin() as db:
        await save_handoff(db, 1, HandoffSave(goal_id=bank.goal_id, card=CARD), now=now - timedelta(days=1))

    engine = migrated_database.sync_engine

    # F5 single-context build count (baseline 83 -> must be strictly lower)
    async with site.sessions() as db:
        ctx, f5_count = await _count_queries(
            engine,
            build_learning_session_context(db, 1, topic="接着学", now=now),
        )
    assert ctx["recommended_next_step"]["kind"] == "take_retest"
    assert f5_count < 83, f"Expected F5 SQL count below 83 baseline, got {f5_count}"

    async with site.sessions() as db:
        _, focus_1 = await _count_queries(
            engine,
            resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now, action_only=True),
        )

    retest_q_id = plan["retest"]["question_id"]
    retest_q_text = plan["retest"]["question_text"]

    # Seed 9 more pending retests (total 10), then 90 more (total 100)
    async def _seed_extra_retests(count: int, offset: int):
        async with site.sessions.begin() as db:
            for idx in range(offset, offset + count):
                t = Task(
                    goal_id=bank.goal_id,
                    chapter_id=bank.chapter_id,
                    title=f"Scale task {idx}",
                    status="pending",
                    planned_date=now.date(),
                )
                db.add(t)
                await db.flush()
                ev = OutputEvaluation(
                    user_id=1,
                    task_id=t.id,
                    score=40,
                    passed=False,
                    gaps="[]",
                    created_at=now - timedelta(days=5),
                )
                db.add(ev)
                await db.flush()
                rem = Task(
                    goal_id=bank.goal_id,
                    parent_task_id=t.id,
                    title=f"补学 {idx}",
                    status="completed",
                    completed_at=now - timedelta(days=3),
                    planner_origin="remediation",
                    planning_idempotency_key=f"remediation:{ev.id}:0",
                )
                db.add(rem)
                db.add(
                    OutcomeRetest(
                        user_id=1,
                        goal_id=bank.goal_id,
                        task_id=t.id,
                        evaluation_id=ev.id,
                        due_date=now.date() - timedelta(days=1),
                        status="scheduled",
                        mode="goal_based",
                        question_id=retest_q_id,
                        question_text=retest_q_text[:4000],
                        source_ref={"type": "imported_question", "question_id": retest_q_id},
                    )
                )

    await _seed_extra_retests(9, 1)
    async with site.sessions() as db:
        _, focus_10 = await _count_queries(
            engine,
            resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now, action_only=True),
        )

    await _seed_extra_retests(90, 10)
    async with site.sessions() as db:
        res_100, focus_100 = await _count_queries(
            engine,
            resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now, action_only=True),
        )

    # 10 -> 100 pending retests MUST NOT add per-retest queries!
    assert res_100["counts"]["due_retests"] >= 100
    print(f"C10_BENCHMARK f5_ctx_sql={f5_count} focus_1={focus_1} focus_10={focus_10} focus_100={focus_100}")
    assert focus_100 == focus_10, f"Expected O(1) SQL from 10->100 retests, got 10:{focus_10} vs 100:{focus_100}"
    assert focus_10 <= focus_1 + 2, f"Expected O(1) SQL from 1->10 retests, got 1:{focus_1} vs 10:{focus_10}"
