"""G2 C10 / F5: snapshot query reduction and O(1) SQL scaling for 1 -> 10 -> 100 pending retests."""
from __future__ import annotations

from datetime import timedelta
from statistics import median
from time import perf_counter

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
    assert f5_count <= 47, f"F5 exceeded 1.2 budget: {f5_count} SQL"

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


async def test_unpinned_question_lookup_uses_bounded_queries(site, bank, clock, migrated_database):
    from sqlalchemy import select
    from app.services.outcome_service import batch_live_retest_question_ids, live_retest_question

    attempt = await verified_failure(site, bank)
    await site.remediate(attempt["evaluation_id"])
    async with site.sessions.begin() as db:
        original = await db.scalar(select(OutputEvaluation).where(OutputEvaluation.id == attempt["evaluation_id"]))
        rows = []
        for i in range(100):
            task = Task(goal_id=bank.goal_id, chapter_id=bank.chapter_id, title=f"unbound {i}")
            db.add(task)
            await db.flush()
            ev = OutputEvaluation(user_id=1, task_id=task.id, material_id=bank.material_id,
                                  assessment_meta=original.assessment_meta, source_ref=original.source_ref)
            db.add(ev)
            await db.flush()
            row = OutcomeRetest(user_id=1, goal_id=bank.goal_id, task_id=task.id, evaluation_id=ev.id,
                due_date=clock.day, mode="past_exam", status="needs_question",
                source_ref={"flow": "first_party_outcome_v1"})
            db.add(row)
            rows.append(row)
        await db.flush()
        assert await live_retest_question(db, rows[0])
        engine = migrated_database.sync_engine
        few, n10 = await _count_queries(engine, batch_live_retest_question_ids(db, rows[:10]))
        all_rows, n100 = await _count_queries(engine, batch_live_retest_question_ids(db, rows))
        assert len(few) == 10 and len(all_rows) == 100
        assert n10 == n100
        print(f"C10_UNPINNED queries_10={n10} queries_100={n100}")


async def test_f5_latency_sample(site, bank, clock, migrated_database):
    """Report a reproducible latency sample, not a machine-dependent absolute threshold."""
    from test_g1_c03_c05_time_intent import _prepare_ready_retest

    _, now = await _prepare_ready_retest(site, bank, clock)
    samples = []
    async with site.sessions() as db:
        for _ in range(35):
            start = perf_counter()
            ctx = await build_learning_session_context(db, 1, topic="接着学", now=now)
            samples.append((perf_counter() - start) * 1000)
            assert ctx["recommended_next_step"]["kind"] == "take_retest"
    warmed = sorted(samples[5:])
    print(f"F5_latency_ms {migrated_database.dialect.name} p50={median(warmed):.2f} p95={warmed[28]:.2f}")
