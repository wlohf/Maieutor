"""M05: local rolling suggestions, locked work and bounded optional prep."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, func, select
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import site, bank, seed_bank  # noqa: F401
from test_study_brief_prep_phase2 import seed_evidence

from app.ai.factory import AIProviderFactory
from app.models.adaptive_schedule import LearningAvailability, LearningDayOverride, ManualStudyTimeEntry
from app.models.agent import AgentJob
from app.models.anki import AnkiCard
from app.models.coach import CoachPreference
from app.models.daily_plan import DailyPlan
from app.models.goal import Goal, Task
from app.models.material import Chapter
from app.models.period_plan import PeriodPlan
from app.models.pomodoro import Pomodoro
from app.models.question import ReviewSchedule
from app.services import study_brief_prep_service as prep
from app.services.agent_budget_service import get_agent_kernel_daily_budget
from app.services.learning_session_context import LearningScopeNotFound, build_learning_session_context
from app.services.rolling_study_service import explicit_available_minutes, rolling_study_brief


NOW = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)
TODAY = date(2026, 12, 1)  # Tuesday in Shanghai


@pytest.mark.parametrize("message, expected", [
    ("只有十分钟，接着学。", 10), ("我今天临时只剩 １０ 分钟了", 10), ("今天还能学二十五分钟。", 25),
    ("继续，我只有两分钟", 2), ("现在只有半小时", 30), ("我只剩0分钟", 0),
    ("我只有10分钟接着学", 10), ("今天就十分钟", 10), ("只有10分钟时间了，继续", 10),
    ("I only have ten minutes, let's continue.", 10), ("I've got 8 mins left!", 8),
    ("他只有十分钟，怎么办？", None), ("明天我只有十分钟", None), ("一个十分钟的例子", None),
    ("翻译“我只有十分钟”", None), ("我有十分钟吗？", None), ("只有十分钟的视频", None),
    ("Explain why it takes 5 minutes.", None), (None, None),
])
def test_only_explicit_current_turn_windows(message, expected):
    assert explicit_available_minutes(message) == expected


async def schedule(site, bank):
    async with site.sessions.begin() as db:
        task = await db.get(Task, bank.task_id)
        task.date_locked, task.planned_date, task.estimated_minutes = True, TODAY, 40
        db.add_all([
            CoachPreference(user_id=1, time_zone="Asia/Shanghai"),
            LearningAvailability(user_id=1, goal_id=bank.goal_id, time_zone="Asia/Shanghai",
                                 default_minutes=30, weekday_minutes={"1": 0, "2": 5}),
            LearningDayOverride(user_id=1, goal_id=bank.goal_id, local_date=TODAY, available_minutes=60),
            PeriodPlan(user_id=1, period_type="month", period_key="2026-12",
                       content="# 计划\n- [x] 已完成\n- [ ] 能判断检索方式"),
            PeriodPlan(user_id=1, period_type="month", period_key="2026-11", content="上个月"),
            PeriodPlan(user_id=1, period_type="week", period_key="2026-W49", content="对比两种检索"),
            PeriodPlan(user_id=2, period_type="week", period_key="2026-W49", content="其他用户"),
            DailyPlan(user_id=1, date=TODAY.isoformat(), content="- [ ] 保留手写内容"),
            Task(goal_id=bank.goal_id, title="锁定演示", planned_date=TODAY, estimated_minutes=20,
                 planner_origin="roadmap", date_locked=True),
            Task(goal_id=bank.goal_id, title="手动任务", planned_date=TODAY, estimated_minutes=5),
            Task(goal_id=bank.goal_id, title="不复制积压", planned_date=TODAY - timedelta(days=1), estimated_minutes=70),
            Task(goal_id=bank.goal_id, title="可移动", planned_date=TODAY, estimated_minutes=50,
                 planner_origin="roadmap"),
            Task(goal_id=bank.goal_id, title="已完成", planned_date=TODAY, estimated_minutes=30, status="completed"),
            Task(goal_id=bank.goal_id, title="之后的安排", planned_date=TODAY + timedelta(days=2), estimated_minutes=10),
        ])
    return {"goal_id": bank.goal_id, "task_id": bank.task_id, "title": "检查异常类型", "kind": "continue_task"}


@pytest.mark.asyncio
async def test_a11_short_lesson_keeps_locked_primary_and_saved_plans(site, bank, monkeypatch):
    primary = await schedule(site, bank)
    factory = AsyncMock(side_effect=AssertionError("ordinary reads are free"))
    monkeypatch.setattr(AIProviderFactory, "create_provider", factory)
    writes = []

    def capture(conn, cursor, statement, params, context, many):
        if not statement.lstrip().upper().startswith("SELECT"):
            writes.append(statement)

    async with site.sessions() as db:
        engine = db.bind.sync_engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            db.add(DailyPlan(user_id=1, date="2026-12-02", content="调用方未保存的编辑"))
            previous = None
            for _ in range(2):
                brief = await rolling_study_brief(db, 1, primary=primary, now=NOW,
                                                  available_minutes=explicit_available_minutes("只有十分钟，接着学。"))
                if previous is not None:
                    assert brief == previous
                previous = brief
                assert brief["estimated_minutes"] == 10
                assert "短例子" in brief["focus"] and primary["title"] in brief["focus"]
                assert brief["month"] == "能判断检索方式" and "对比两种检索" in brief["week"]
                assert brief["budget"]["fixed_minutes"] == 25
                assert brief["budget"]["week_free_minutes"] == 35 + 5 + 4 * 30 - 10
                assert brief["study_date"] == TODAY.isoformat() and "其他用户" not in str(brief)
                assert "不复制积压" not in str(brief) and "确认" not in str(brief)
            normal = await rolling_study_brief(db, 1, primary=primary, now=NOW)
            assert normal["estimated_minutes"] == 25 and normal["version"] != brief["version"]
            assert normal["week"] == brief["week"] and normal["month"] == brief["month"]
            assert len(db.new) == 1 and not db.dirty
        finally:
            event.remove(engine, "before_cursor_execute", capture)
    assert not writes
    factory.assert_not_called()
    async with site.sessions() as db:
        locked = await db.get(Task, bank.task_id)
        assert locked.date_locked and locked.planned_date == TODAY and locked.estimated_minutes == 40
        context = await build_learning_session_context(db, 1, goal_id=bank.goal_id, task_id=bank.task_id,
                                                       topic="只有十分钟，接着学。", now=NOW)
        assert context["lesson_plan"]["focus"] == brief["focus"]
        assert context["teaching_move"] == {"move": "short_example", "minutes": 10, "questions": 0}
        factory.assert_not_called()
        assert await db.scalar(select(func.count()).select_from(AgentJob)) == 0


@pytest.mark.asyncio
async def test_actual_minutes_live_reviews_and_overload(site, bank):
    primary = await schedule(site, bank)
    moment = NOW.replace(tzinfo=None)
    async with site.sessions.begin() as db:
        locked = await db.scalar(select(Task).where(Task.title == "锁定演示"))
        archived = Chapter(material_id=bank.material_id, title="归档复习")
        db.add(archived)
        await db.flush()
        db.add_all([
            ManualStudyTimeEntry(user_id=1, goal_id=bank.goal_id, task_id=locked.id,
                                 local_date=TODAY, minutes=10, client_record_id="locked"),
            ManualStudyTimeEntry(user_id=1, goal_id=bank.goal_id, local_date=TODAY,
                                 minutes=20, client_record_id="void", voided_at=moment),
            Pomodoro(user_id=1, task_id=bank.task_id, actual_duration=20, record_origin="recorded",
                     time_basis="utc", started_at=moment - timedelta(minutes=40), ended_at=moment - timedelta(minutes=20)),
            Pomodoro(user_id=1, task_id=bank.task_id, actual_duration=15, record_origin="demo",
                     time_basis="utc", ended_at=moment),
            ReviewSchedule(user_id=1, item_type="chapter", item_id=bank.chapter_id, scheduled_date=moment),
            ReviewSchedule(user_id=1, item_type="chapter", item_id=archived.id, scheduled_date=moment,
                           is_archived=True),
            AnkiCard(user_id=1, chapter_id=bank.chapter_id, front="题", back="答", due_at=moment),
            AnkiCard(user_id=1, chapter_id=bank.chapter_id, front="撤回", back="答", due_at=moment, retracted_at=moment),
        ])
    async with site.sessions.begin() as db:
        brief = await rolling_study_brief(db, 1, primary=primary, now=NOW)
        budget = brief["budget"]
        assert budget["actual_minutes"] == 20 and budget["fixed_minutes"] == 15
        assert budget["review_minutes"] == 4 and budget["task_remaining_minutes"] == 20
        assert brief["estimated_minutes"] == 20
        override = await db.scalar(select(LearningDayOverride))
        override.available_minutes = 45
        await db.flush()
        short = await rolling_study_brief(db, 1, primary=primary, now=NOW, available_minutes=10)
        assert short["estimated_minutes"] == 6 and short["version"] != brief["version"]
        override.available_minutes = 35
        await db.flush()
        pause = await rolling_study_brief(db, 1, primary=primary, now=NOW)
        assert pause["deferred"] and pause["estimated_minutes"] == 0 and "断点" in pause["focus"]
        assert (await db.get(Task, bank.task_id)).status == "in_progress"


@pytest.mark.asyncio
async def test_reopen_current_day_only_and_reject_wrong_scope(site, bank):
    primary = await schedule(site, bank)
    async with site.sessions() as db:
        reopened = await rolling_study_brief(db, 1, primary=primary, now=NOW + timedelta(days=1))
        assert reopened["estimated_minutes"] == 5 and reopened["budget"]["fixed_minutes"] == 0
        off = await rolling_study_brief(db, 1, primary=primary, now=NOW + timedelta(days=7))
        assert off["week"].startswith(off["month"]) and "对比两种检索" not in off["week"] and off["deferred"]
        assert not await db.scalar(select(AgentJob.id))
        with pytest.raises(LearningScopeNotFound):
            await rolling_study_brief(db, 2, primary=primary, now=NOW)
    other = await seed_bank(site, title="另一个目标")
    other_note, other_memory = await seed_evidence(site, other, NOW.replace(tzinfo=None))
    async with site.sessions() as db:
        with pytest.raises(LearningScopeNotFound):
            await rolling_study_brief(db, 1, primary={**primary, "task_id": other.task_id}, now=NOW)
        scoped = await rolling_study_brief(db, 1, primary=primary, now=NOW)
        assert "对比两种检索" not in str(scoped) and "另一个目标" not in str(scoped)
        assert not await prep.collect_bounded_prep_evidence(db, 1, {"primary_focus": primary}, NOW)
        evidence = await prep.collect_bounded_prep_evidence(db, 1, {"goal_id": other.goal_id}, NOW)
        assert {f"note:{other_note}", f"memory:{other_memory}"} <= {e["ref"] for e in evidence}
        direct = await rolling_study_brief(db, 1, primary={"kind": "direct_answer"}, now=NOW, available_minutes=3)
        assert not direct["month"] and not direct["week"] and "直接解答" in direct["focus"]
        revised = await rolling_study_brief(db, 1, primary={"kind": "resume_handoff", "title": "教材",
            "handoff_summary": {"next_step": "先做我的项目"}}, now=NOW, available_minutes=10)
        assert "先做我的项目" in revised["focus"] and "教材" not in revised["focus"]
        retest = await rolling_study_brief(db, 1, primary={"kind": "take_retest", "estimated_minutes": 3},
                                           now=NOW, available_minutes=2)
        assert retest["deferred"] and retest["estimated_minutes"] == 0
        paused = await rolling_study_brief(db, 1, primary=primary, now=NOW, available_minutes=0)
        assert paused["estimated_minutes"] == 0 and paused["deferred"]


@pytest.mark.asyncio
async def test_a17_concurrent_prep_and_repeat_signals_charge_once(site, bank, monkeypatch):
    now = NOW.replace(tzinfo=None)
    await seed_evidence(site, bank, now)
    async with site.sessions.begin() as db:
        await prep.mark_study_brief_dirty(db, 1, now=now)
    provider = type("Provider", (), {"chat": AsyncMock(return_value='{"hooks": []}')})()
    monkeypatch.setattr(AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    results = await asyncio.gather(*(prep.run_study_brief_prep_for_user(site.sessions, 1, now=now) for _ in range(2)))
    assert sorted(row["status"] for row in results) == ["completed", "skipped"]
    async with site.sessions.begin() as db:
        await prep.mark_study_brief_dirty(db, 1, reason="availability", now=now)
        db.add(LearningDayOverride(user_id=1, goal_id=bank.goal_id, local_date=now.date(), available_minutes=5))
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now))["reason"] == "unchanged"
    async with site.sessions() as db:
        budget = await get_agent_kernel_daily_budget(db, 1, now=now, model_call_limit=5, estimated_token_limit=10000)
        assert budget["model_calls"] == provider.chat.await_count == 1
        assert (await rolling_study_brief(db, 1, primary={"goal_id": bank.goal_id}, now=now))["estimated_minutes"] == 5


@pytest.mark.asyncio
async def test_no_paid_prep_for_closed_window_and_no_late_publication(site, bank, monkeypatch):
    now = NOW.replace(tzinfo=None)
    await seed_evidence(site, bank, now)

    async def change_window(minutes):
        async with site.sessions.begin() as db:
            row = await db.scalar(select(LearningDayOverride))
            if not row:
                row = LearningDayOverride(user_id=1, goal_id=bank.goal_id, local_date=now.date())
                db.add(row)
            row.available_minutes = minutes
            await prep.mark_study_brief_dirty(db, 1, now=now)

    async def while_generating(*args, **kwargs):
        await change_window(0)
        return '{"hooks": []}'

    provider = type("Provider", (), {"chat": AsyncMock(side_effect=while_generating)})()
    factory = AsyncMock(return_value=provider)
    monkeypatch.setattr(AIProviderFactory, "create_provider", factory)
    await change_window(0)
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now))["reason"] == "no_study_window"
    factory.assert_not_called()
    await change_window(30)
    result = await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now)
    assert result["status"] == "discarded" and result["reason"] == "inputs_changed"
    async with site.sessions() as db:
        assert not await db.scalar(select(AgentJob.id).where(AgentJob.agent == "study_brief_cache"))
        assert provider.chat.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", [True, False], ids=["no-provider", "timeout"])
async def test_a17_failure_has_free_fallback_and_bounded_recovery(site, bank, monkeypatch, unavailable):
    now = NOW.replace(tzinfo=None)
    await seed_evidence(site, bank, now)
    async with site.sessions.begin() as db:
        await prep.mark_study_brief_dirty(db, 1, now=now)
    provider = type("Provider", (), {"chat": AsyncMock(return_value='{"hooks": []}')})()
    failure = ValueError("not configured") if unavailable else type("Offline", (), {"chat": AsyncMock(side_effect=TimeoutError)})()
    factory = AsyncMock(side_effect=[failure, provider])
    monkeypatch.setattr(AIProviderFactory, "create_provider", factory)
    failed = await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now)
    assert failed["reason"] == ("ValueError" if unavailable else "TimeoutError")
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now))["reason"] == "backoff"
    async with site.sessions() as db:
        budget = await get_agent_kernel_daily_budget(db, 1, now=now, model_call_limit=5, estimated_token_limit=10000)
        assert budget["model_calls"] == (0 if unavailable else 1)
        brief = await rolling_study_brief(db, 1, primary={"goal_id": bank.goal_id}, now=now, available_minutes=8)
        assert brief["estimated_minutes"] == 8 and brief["focus"]
    recovered = await prep.run_due_study_brief_prep_cycle(site.sessions, now=now + timedelta(minutes=6))
    assert recovered["results"][0]["status"] == "completed" and factory.await_count == 2
    assert (await prep.run_due_study_brief_prep_cycle(site.sessions, now=now + timedelta(days=8)))["processed"] == 0
