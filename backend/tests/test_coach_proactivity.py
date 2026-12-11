"""Step 9: routine scheduling, hard caps, cooldowns, migration and tenant bounds."""
from datetime import date, datetime, timedelta
import importlib.util
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

import app.models
from app.database import Base
from app.models.user import User
from app.models.coach import CoachEvent, CoachNudge, CoachPreference
from app.services.coach_proactivity_service import (
    routine_windows, schedule_context, study_window_minutes, nudge_cap, duplicate_message,
    proactive_policy_context, preference_status,
)
from app.services.coach_policy_engine import evaluate_coach_policy
from app.services.coach_preference_service import get_or_create_coach_preferences, update_coach_preferences, coach_preferences_to_dict
from app.services.coach_action_service import create_coach_nudge
from app.services.coach_skills.base import CoachSkillResult

NOW = datetime(2026, 11, 11, 12, 55)


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add_all([User(id=i, username=f"p{i}", email=f"p{i}@eval.invalid", hashed_password="x") for i in (1, 2)])
        await session.flush()
        yield session
    await engine.dispose()


@pytest.mark.parametrize("level,count", [("quiet",0),("medium",3),("active",5)])
def test_windows_levels_and_stable_jitter(level, count):
    windows = routine_windows(1, NOW.date(), "UTC", level, 1140)
    assert len(windows) == count
    assert windows == routine_windows(1, NOW.date(), "UTC", level, 1140)
    for window in windows:
        hour, minute = map(int, window["time"].split(":"))
        assert 0 <= (window["wake"] - NOW.replace(hour=hour, minute=minute)).total_seconds() <= 1200


def test_close_windows_merge_and_timezone_rollover():
    windows = routine_windows(1, NOW.date(), "Asia/Shanghai", "active", 760)
    assert len(windows) == 4
    assert windows[1]["kinds"] == ["midday", "study"]
    assert windows[0]["wake"].hour in (1,)
    assert len(routine_windows(1, NOW.date(), "UTC", "medium", 840)) == 3  # exactly 90m
    dst = routine_windows(1, date(2026, 11, 1), "America/New_York", "medium", 1140)
    assert dst[0]["wake"].hour == 17


@pytest.mark.parametrize("level,custom,expected", [("quiet",3,0),("medium",99,3),("active",99,5),("active",2,2)])
def test_caps(level, custom, expected):
    assert nudge_cap({"proactivity_level":level,"proactive_enabled":level != "quiet","max_nudges_per_day":custom}) == expected


@pytest.mark.parametrize("a,b,expected", [
    ("复习第12题，理解递归！","复习第99题 理解递归", True),
    ("ＡＢＣ １２３","abc 999", True),
    ("Explain recursion.","Explain recursion!", True),
    ("","",False), ("学习索引","去练习游泳",False),
])
def test_content_normalization(a,b,expected):
    assert duplicate_message(a,b) is expected


def decision(*, concept=7, coach=None, cap=3, level="medium", payload=None):
    return evaluate_coach_policy(
        {"event_type":"learning.priority_detected","source":"agent_runtime","severity":"critical",
         "payload":{"concept_id":concept,"score":0.99,**(payload or {})}},
        {"generated_at":NOW.isoformat(),"coach":coach or {}},
        {"enabled":True,"proactive_enabled":True,"proactivity_level":level,"max_nudges_per_day":cap,
         "min_minutes_between_nudges":0}, [])


@pytest.mark.parametrize("age,blocked", [(2.99,True),(3,False)])
def test_same_skill_concept_boundary(age,blocked):
    result = decision(coach={"recent_nudges":[{"skill_id":"learning_priority","concept_id":7,
        "created_at":(NOW-timedelta(days=age)).isoformat()}]})
    assert result["should_intervene"] is not blocked
    if blocked:
        assert result["reason"] == "skill_concept_cooldown"


def test_different_concept_and_14_day_irrelevant_boundary():
    previous = {"skill_id":"learning_priority","concept_id":8,"created_at":NOW.isoformat()}
    assert decision(coach={"recent_nudges":[previous]})["should_intervene"]
    for age, blocked in [(13.99,True),(14,False)]:
        result = decision(coach={"irrelevant_feedback":[{"concept_id":7,"recorded_at":(NOW-timedelta(days=age)).isoformat()}]})
        assert result["should_intervene"] is not blocked


@pytest.mark.parametrize("level,cap", [("medium",3),("active",5)])
def test_critical_priority_cannot_bypass_proactive_hard_cap(level,cap):
    result=decision(level=level,cap=cap,coach={"today_proactive_count":cap})
    assert result["reason"] == "daily_cap_reached"


def test_one_per_window_and_evening_f11():
    result=decision(payload={"window_key":"one"},coach={"recent_nudges":[{"window_key":"one"}]})
    assert result["reason"] == "window_cap_reached"
    result=decision(payload={"task_type":"review_due","evening_window":True},coach={"recent_f11":True})
    assert result["reason"] == "recent_review_reminder"
    assert decision(payload={"task_type":"review_due","evening_window":False},coach={"recent_f11":True})["should_intervene"]


@pytest.mark.asyncio
async def test_study_median_uses_owned_14_day_evidence_and_task_goal_join(db):
    from app.models.session import StudySession
    from app.models.goal import Goal, Task
    db.add_all([StudySession(user_id=1,started_at=NOW-timedelta(days=1), ended_at=NOW),
                StudySession(user_id=2,started_at=NOW-timedelta(days=1,hours=8), ended_at=NOW),
                StudySession(user_id=1,started_at=NOW-timedelta(days=15,hours=10), ended_at=NOW)])
    goal=Goal(user_id=1,title="g");db.add(goal);await db.flush()
    db.add(Task(goal_id=goal.id,title="t",status="completed",completed_at=NOW-timedelta(hours=1)))
    await db.flush()
    minute,default=await study_window_minutes(db,1,NOW,"UTC")
    assert (minute,default) == (12*60+25-30,False)
    assert await study_window_minutes(db,99,NOW,"UTC") == (1140,True)


@pytest.mark.asyncio
async def test_preferences_new_user_quiet_until_onboarding_and_legacy_opt_in(db):
    from app.routers.coach import complete_proactivity_onboarding
    prefs=await get_or_create_coach_preferences(db,1)
    assert prefs["proactivity_level"] == "quiet"
    assert prefs["max_nudges_per_day"] == 0
    assert not prefs["proactivity_onboarded"]
    prefs=await complete_proactivity_onboarding(db=db,current_user=await db.get(User,1))
    assert prefs["proactivity_level"] == "medium"
    await update_coach_preferences(db,1,{"proactivity_level":"active","max_nudges_per_day":99})
    assert (await get_or_create_coach_preferences(db,1))["max_nudges_per_day"] == 5
    await update_coach_preferences(db,1,{"proactivity_level":"quiet"})
    assert (await complete_proactivity_onboarding(db=db,current_user=await db.get(User,1)))["proactivity_level"] == "quiet"
    assert (await update_coach_preferences(db,2,{"proactive_enabled":True}))["proactivity_level"] == "medium"


@pytest.mark.asyncio
async def test_schedule_no_catchup_quiet_hours_and_status(db):
    prefs={"proactive_enabled":True,"proactivity_level":"medium","time_zone":"Asia/Shanghai","max_nudges_per_day":3}
    result=await schedule_context(db,1,prefs,NOW.replace(hour=15))
    assert result["current"] is None
    assert result["next"].date() == (NOW+timedelta(days=1)).date()
    assert result["next"].hour == 4  # 12:30 local
    quiet={**prefs,"quiet_hours_start":"12:00","quiet_hours_end":"22:00"}
    assert (await schedule_context(db,1,quiet,NOW))["next"] is None
    status=await preference_status(db,1,prefs,NOW)
    assert status["today_nudge_cap"] == 3 and status["ai_model_call_cap"] == 4


@pytest.mark.asyncio
async def test_final_copy_duplicate_blocks_notification_and_counts_dismissed(db):
    now_text=NOW.isoformat()
    base={"channel":"agent_panel","proactive":{"source":"agent_runtime","concept_id":7,"window_key":"one","now":now_text,"recent_nudges":[]}}
    result=CoachSkillResult(title="提示",body="请先解释索引，再做第12题。",suggested_action={},route="/today")
    first=await create_coach_nudge(db,1,event_id=None,skill_id="custom",policy=base,result=result)
    n=await db.get(CoachNudge,first["id"]);n.status="dismissed";await db.flush()
    context=await proactive_policy_context(db,1,NOW)
    status=await preference_status(db,1,{"proactive_enabled":True,"proactivity_level":"medium","time_zone":"UTC"},NOW)
    assert status["today_nudges_sent"] == 1
    policy={**base,"proactive":{**base["proactive"],"concept_id":8,"window_key":"two","recent_nudges":context["recent_nudges"]}}
    assert await create_coach_nudge(db,1,event_id=None,skill_id="custom",policy=policy,result=result) is None
    assert policy["reason"] == "duplicate_content"
    assert (await db.scalars(sa.select(CoachNudge))).all() == [n]
    assert (await proactive_policy_context(db,2,NOW))["recent_nudges"] == []


@pytest.mark.asyncio
async def test_step9_migration_maps_missing_old_users_and_roundtrips(db):
    # Real Alembic chain on an independent SQLite file is covered by final migrations;
    # this fixture exercises the new migration with populated pre-step-9 tables.
    spec=importlib.util.spec_from_file_location("step9",Path(__file__).parents[1]/"alembic/versions/20261111_66_coach_proactivity.py")
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    def exercise(conn):
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("""CREATE TABLE coach_preferences (
          user_id INTEGER PRIMARY KEY REFERENCES users(id), enabled BOOLEAN, proactive_enabled BOOLEAN,
          desktop_notifications_enabled BOOLEAN, max_nudges_per_day INTEGER,
          min_minutes_between_nudges INTEGER, allowed_channels JSON, disabled_skill_ids JSON,
          proactive_failure_count INTEGER, proactive_next_evaluate_at DATETIME)""")
        conn.exec_driver_sql("INSERT INTO users VALUES (1),(2),(3)")
        conn.exec_driver_sql("INSERT INTO coach_preferences VALUES (1,1,0,0,8,60,'[]','[]',0,NULL),(2,1,1,0,2,60,'[]','[]',0,NULL)")
        module.op=Operations(MigrationContext.configure(conn))
        module.upgrade()
        assert conn.exec_driver_sql("SELECT user_id,proactivity_level,max_nudges_per_day,proactivity_onboarded FROM coach_preferences ORDER BY user_id").all() == [(1,"quiet",0,1),(2,"medium",2,1),(3,"quiet",0,1)]
        owner_fk=sa.inspect(conn).get_foreign_keys("coach_preferences")[0]
        assert owner_fk["options"]["ondelete"] == "CASCADE"
        conn.exec_driver_sql("DELETE FROM users WHERE id=1")
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM coach_preferences WHERE user_id=1").scalar() == 0
        module.downgrade()
        assert sa.inspect(conn).get_foreign_keys("coach_preferences")[0]["options"].get("ondelete") is None
        assert "proactivity_level" not in {c["name"] for c in sa.inspect(conn).get_columns("coach_preferences")}
        module.upgrade()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(exercise)
    finally:
        await engine.dispose()

@pytest.mark.parametrize('previous,blocked', [('abcdef',True),('abcdefg',False)])
def test_jaccard_threshold_is_inclusive(previous,blocked):
    assert duplicate_message('abcd', previous) is blocked


@pytest.mark.asyncio
async def test_irrelevant_feedback_survives_old_nudge_and_is_concept_scoped(db):
    from app.models.learning_event import LearningEvent
    db.add(CoachEvent(id='old-event',user_id=1,event_type='learning.priority_detected',source='agent_runtime',
        occurred_at=NOW-timedelta(days=30),payload={'concept_id':7}))
    db.add(CoachNudge(id='old-nudge',user_id=1,event_id='old-event',skill_id='learning_priority',channel='agent_panel',
        priority='low',title='old',body='old',created_at=NOW-timedelta(days=30)))
    db.add(LearningEvent(user_id=1,event_type='coach.feedback',source='coach',timestamp=NOW-timedelta(days=1),
        event_data={'nudge_id':'old-nudge','outcome':'irrelevant'}))
    await db.flush()
    context=await proactive_policy_context(db,1,NOW)
    assert context['irrelevant_feedback'][0]['concept_id'] == 7
    assert decision(coach=context)['reason'] == 'concept_irrelevant_cooldown'
    assert decision(concept=8,coach=context)['should_intervene']


@pytest.mark.asyncio
async def test_two_workers_claim_only_one_window(tmp_path,monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from app.services.agent_runtime_worker import AgentRuntimeWorker
    engine=create_async_engine('sqlite+aiosqlite:///'+str(tmp_path/'workers.sqlite'))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory=async_sessionmaker(engine,expire_on_commit=False)
    async with factory() as session:
        session.add(User(id=1,username='parallel',email='parallel@eval.invalid',hashed_password='x'))
        await session.flush()
        session.add(CoachPreference(user_id=1,enabled=True,proactive_enabled=True,proactivity_level='medium'))
        await session.commit()
    cycle=AsyncMock(return_value={'reason':'no_high_value_learning_candidate','nudge':None})
    monkeypatch.setattr('app.services.agent_runtime_worker.run_proactive_learning_cycle',cycle)
    try:
        outcomes=await asyncio.gather(*(AgentRuntimeWorker(factory,poll_interval_seconds=30).run_once(now=NOW) for _ in range(2)))
        assert sum(item['scanned'] for item in outcomes) == 1
        assert sum(item['failed'] for item in outcomes) == 0
        assert cycle.await_count == 1
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_onboarding_claim_does_not_overwrite_a_concurrent_quiet_choice(db,monkeypatch):
    import app.routers.coach as router
    original=router.get_or_create_coach_preferences
    async def read_then_choose_quiet(session,user_id):
        stale=await original(session,user_id)
        await session.execute(sa.update(CoachPreference).where(CoachPreference.user_id==user_id).values(
            proactivity_onboarded=True,proactivity_level='quiet',proactive_enabled=False))
        return stale
    monkeypatch.setattr(router,'get_or_create_coach_preferences',read_then_choose_quiet)
    result=await router.complete_proactivity_onboarding(db=db,current_user=await db.get(User,1))
    assert result['proactivity_level'] == 'quiet'
    assert result['proactivity_onboarded'] is True

@pytest.mark.parametrize('local_day,study_minutes', [
    (date(2026, 3, 8), 150),   # New York spring-forward gap, 02:30 absent
    (date(2026, 11, 1), 90),   # New York fall-back fold, 01:30 twice
])
def test_dst_windows_have_real_positive_duration(local_day, study_minutes):
    from datetime import timezone
    from zoneinfo import ZoneInfo
    windows = routine_windows(1, local_day, 'America/New_York', 'medium', study_minutes)
    study = next(w for w in windows if 'study' in w['kinds'])
    assert 10 <= (study['end'] - study['wake']).total_seconds() / 60 <= 30
    local_wake = study['wake'].replace(tzinfo=timezone.utc).astimezone(ZoneInfo('America/New_York'))
    if local_day.month == 3:
        assert local_wake.hour == 3
    else:
        assert local_wake.fold == 0


@pytest.mark.asyncio
async def test_schedule_includes_previous_local_day_after_midnight(monkeypatch):
    import app.services.coach_proactivity_service as service
    async def fixed_study(*_args):
        return 23 * 60 + 55, False
    monkeypatch.setattr(service, 'study_window_minutes', fixed_study)
    for user_id in range(1, 100):
        previous = routine_windows(user_id, date(2026, 11, 12), 'UTC', 'medium', 23*60+55)
        study = next(w for w in previous if 'study' in w['kinds'])
        if study['wake'].date() == date(2026, 11, 13):
            now = study['wake'] + timedelta(minutes=1)
            result = await schedule_context(None, user_id, {
                'time_zone': 'UTC', 'proactive_enabled': True, 'proactivity_level': 'medium',
            }, now)
            assert result['current']['id'] == study['id']
            break
    else:
        pytest.fail('Could not find deterministic cross-midnight jitter')

@pytest.mark.asyncio
@pytest.mark.parametrize('cycle_name', [
    'run_proactive_learning_cycle', 'run_proactive_review_debt_cycle',
])
async def test_no_memory_provider_retrieval_when_ai_judgement_disabled(db, monkeypatch, cycle_name):
    import app.services.coach_runtime_service as runtime
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
                           proactivity_level='medium', ai_judgement_enabled=False))
    await db.flush()
    calls = []

    async def snapshot(_db, _user_id, **kwargs):
        calls.append(kwargs)
        assert kwargs['include_memories'] is False
        return {'review': {'due_review_count': 0}, 'date': '2026-11-11'}

    monkeypatch.setattr(runtime, 'build_learning_snapshot', snapshot)
    result = await getattr(runtime, cycle_name)(db, 1, now=NOW)
    assert calls and result['status'] == 'skipped'

@pytest.mark.asyncio
async def test_evening_review_dedup_uses_user_local_day(db):
    from app.models.notification import UserNotification
    # At 18:00Z the local day in Shanghai is already the next day.
    sent = datetime(2026, 11, 11, 11, 0)  # Shanghai 19:00
    db.add(UserNotification(user_id=1, kind='review', priority='normal',
                            title='Review', body='Review now',
                            dedupe_key='review_reminder:2026-11-11', created_at=sent))
    await db.flush()
    recent = await proactive_policy_context(db, 1, datetime(2026, 11, 11, 11, 25),
                                            time_zone='Asia/Shanghai')
    assert recent['recent_f11'] is True  # Exactly the product's last-hour rule
    same_day_late = await proactive_policy_context(db, 1, datetime(2026, 11, 11, 14, 30),
                                                   time_zone='Asia/Shanghai')
    assert same_day_late['recent_f11'] is False  # Not an all-day ban
    next_day = await proactive_policy_context(db, 1, datetime(2026, 11, 11, 17, 0),
                                              time_zone='Asia/Shanghai')
    assert next_day['recent_f11'] is False


def test_explicit_quiet_blocks_legacy_focus_reminders_but_not_chat_reply():
    from app.services.coach_policy_engine import default_coach_preferences
    prefs = {**default_coach_preferences(), 'proactivity_level': 'quiet',
             'proactive_enabled': False, 'proactivity_onboarded': True}
    snapshot = {'generated_at': '2026-11-11T12:00:00+00:00',
                'coach': {'today_nudge_count': 0, 'last_nudge_at': None},
                'review': {'due_review_count': 0}, 'risk_flags': {}}
    for event_type in ('pomodoro.completed', 'pomodoro.interrupted'):
        result = evaluate_coach_policy({'event_type': event_type, 'source': 'pomodoro',
                                        'severity': 'info', 'payload': {}},
                                       snapshot, prefs, [])
        assert result['should_intervene'] is False
        assert result['reason'] == 'proactive_disabled'
    conversational = evaluate_coach_policy({'event_type': 'chat.low_motivation_detected',
                                             'source': 'chat', 'severity': 'info',
                                             'payload': {}}, snapshot, prefs, [])
    assert conversational['reason'] != 'proactive_disabled'

@pytest.mark.asyncio
async def test_new_study_event_recomputes_persisted_worker_next_window(db, monkeypatch):
    from app.services.learning_event_service import record_learning_event
    from app.services import coach_proactivity_service
    observed_now = NOW.replace(hour=15)
    monkeypatch.setattr(coach_proactivity_service, 'utc_now_db', lambda: observed_now)
    cached = NOW + timedelta(days=1)
    row = CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
                          proactivity_level='medium', proactive_next_evaluate_at=cached)
    db.add(row)
    await db.flush()
    await record_learning_event(db, 1, 'pomodoro.completed', source='pomodoro_router',
                                payload={'minutes': 25}, dedupe_key='schedule-test:pomodoro:1',
                                occurred_at=NOW)
    await db.refresh(row)
    expected = await schedule_context(db, 1, coach_preferences_to_dict(row), observed_now)
    assert row.proactive_next_evaluate_at == expected['next']
    assert row.proactive_next_evaluate_at != cached

@pytest.mark.asyncio
async def test_legacy_focus_evaluation_never_retrieves_memories_in_zero_ai_mode(db, monkeypatch):
    import app.services.coach_runtime_service as runtime
    from app.services.coach_policy_engine import default_coach_preferences
    calls = []

    async def snapshot(_db, _user_id, **kwargs):
        calls.append(kwargs)
        assert kwargs['include_memories'] is False
        return {'generated_at': '2026-11-11T12:00:00Z',
                'review': {'due_review_count': 0}, 'risk_flags': {}, 'coach': {}}

    monkeypatch.setattr(runtime, 'build_learning_snapshot', snapshot)
    prefs = {**default_coach_preferences(), 'proactivity_level': 'quiet',
             'proactive_enabled': False, 'ai_judgement_enabled': False}
    event = {'event_type': 'pomodoro.completed', 'source': 'pomodoro',
             'severity': 'info', 'payload': {}}
    result = await runtime.evaluate_coach_event(db, 1, event, preferences=prefs)
    assert calls and result['nudge'] is None
    assert result['policy']['reason'] == 'proactive_disabled'

@pytest.mark.asyncio
async def test_medium_zero_ai_does_not_enter_semantic_coach_context(db, monkeypatch):
    from unittest.mock import AsyncMock
    import app.services.coach_runtime_service as runtime
    from app.services.coach_policy_engine import default_coach_preferences
    semantic = AsyncMock(side_effect=AssertionError('context retrieval must be skipped'))
    monkeypatch.setattr(runtime, 'retrieve_coach_context', semantic)
    monkeypatch.setattr(runtime, 'create_coach_nudge', AsyncMock(return_value=None))

    async def snapshot(*_args, **kwargs):
        assert kwargs['include_memories'] is False
        return {'generated_at': '2026-11-11T12:00:00Z',
                'review': {'due_review_count': 0}, 'risk_flags': {},
                'coach': {'today_nudge_count': 0, 'last_nudge_at': None}}

    monkeypatch.setattr(runtime, 'build_learning_snapshot', snapshot)
    prefs = {**default_coach_preferences(), 'proactivity_level': 'medium',
             'proactive_enabled': True, 'ai_judgement_enabled': False}
    event = {'event_type': 'pomodoro.interrupted', 'source': 'pomodoro',
             'severity': 'info', 'payload': {'task_name': 'Math'}}
    await runtime.evaluate_coach_event(db, 1, event, preferences=prefs)
    semantic.assert_not_awaited()

@pytest.mark.asyncio
async def test_zero_ai_status_exposes_zero_model_budget(db):
    prefs = {'proactive_enabled': True, 'proactivity_level': 'medium',
             'ai_judgement_enabled': False, 'time_zone': 'UTC'}
    status = await preference_status(db, 1, prefs, NOW)
    assert status['today_nudge_cap'] == 3
    assert status['ai_model_call_cap'] == 0

@pytest.mark.asyncio
async def test_real_snapshot_with_understanding_disabled_ai_never_reaches_model_boundary(db, monkeypatch):
    """Exercise real SQL snapshot + enabled understanding, not a stub snapshot."""
    import socket
    from unittest.mock import AsyncMock
    from app.models.understanding import UnderstandingPreference
    from app.services import coach_runtime_service
    from app.services.memory_embedding_service import ChromaMemoryIndex
    from app.config import settings

    # No accidental TCP connections, including from newly introduced providers.
    original_connect = socket.socket.connect
    def deny_tcp(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            raise AssertionError('zero-model test attempted a TCP connection')
        return original_connect(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', deny_tcp)
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
                           proactivity_level='medium', ai_judgement_enabled=False))
    db.add(UnderstandingPreference(user_id=1, consume_enabled=True,
                                  analysis_enabled=False, graph_enabled=True))
    await db.flush()
    calls = []
    class SpyMemoryIndex:
        async def query(self, *, user_id, text="", **kwargs):
            calls.append((user_id, text))
            return []
        async def search(self, *args, **kwargs):
            calls.append((args, kwargs))
            return []
        async def upsert(self, *args, **kwargs):
            calls.append(("upsert", args, kwargs))
            return {}
    index = SpyMemoryIndex()
    monkeypatch.setattr('app.services.memory_embedding_service.get_memory_index', lambda: index)
    monkeypatch.setattr(settings, 'MEMORY_SEMANTIC_ENABLED', True)
    monkeypatch.setattr(settings, 'UNDERSTANDING_ENABLED', True)
    monkeypatch.setattr(coach_runtime_service, 'list_learning_recommendations',
                        AsyncMock(return_value={'items': []}))
    result = await coach_runtime_service.run_proactive_learning_cycle(db, 1, now=NOW)
    assert result['reason'] == 'no_high_value_learning_candidate'
    assert calls == []
    # SQL-only understanding still returns the user's provisional context.
    from app.services.learning_snapshot_service import build_learning_snapshot
    snapshot = await build_learning_snapshot(db, 1, now=NOW,
            include_memories=False, allow_external_models=False)
    assert 'continuous_memory' in snapshot['understanding']
    assert 'tasks' in snapshot and 'review' in snapshot

@pytest.mark.asyncio
async def test_mixed_automatic_sources_share_one_cooldown_window_and_api_count(db, monkeypatch):
    """Original counterexample: three focus prompts then worker = four nudges."""
    from unittest.mock import AsyncMock
    from sqlalchemy import func, select
    from app.models.notification import UserNotification
    from app.services.coach_event_service import record_coach_event
    from app.services.coach_runtime_service import evaluate_coach_event, run_proactive_learning_cycle
    import app.services.coach_runtime_service as runtime
    from app.services.learning_snapshot_service import build_learning_snapshot

    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False,
        max_nudges_per_day=3, min_minutes_between_nudges=0, time_zone='UTC'))
    await db.flush()
    prefs = await get_or_create_coach_preferences(db, 1)
    observed = []
    for index in range(3):
        event = await record_coach_event(db, 1, 'pomodoro.interrupted', 'pomodoro',
            {'task_name': 'Math', 'pomodoro_id': index},
            dedupe_key=f'mixed-focus:{index}', occurred_at=NOW)
        snap = await build_learning_snapshot(db, 1, now=NOW, include_memories=False,
                                              allow_external_models=False)
        result = await evaluate_coach_event(db, 1, event, preferences=prefs, snapshot=snap)
        observed.append(result)
    assert sum(bool(item['nudge']) for item in observed) == 1
    assert observed[1]['policy']['reason'] in ('skill_concept_cooldown', 'window_cap_reached')
    before = await preference_status(db, 1, prefs, NOW)
    assert (before['today_nudges_sent'], before['today_nudge_cap']) == (1, 3)
    monkeypatch.setattr(runtime, 'list_learning_recommendations', AsyncMock(return_value={
        'items': [{'concept_id': 991, 'concept_name': 'Concurrency',
            'task_type': 'targeted_practice', 'score': 0.6,
            'reason': 'weak evidence', 'suggested_action': 'practice'}]}))
    worker_result = await run_proactive_learning_cycle(db, 1, now=NOW)
    assert worker_result['nudge'] is None
    assert worker_result['reason'] == 'window_cap_reached'
    assert await db.scalar(select(func.count(CoachNudge.id)).where(CoachNudge.user_id == 1)) == 1
    assert await db.scalar(select(func.count(UserNotification.id)).where(
        UserNotification.user_id == 1, UserNotification.kind == 'coach')) == 1


@pytest.mark.asyncio
async def test_f11_is_outside_automatic_nudge_quota(db):
    from app.models.notification import UserNotification
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False, time_zone='UTC'))
    db.add(UserNotification(user_id=1, kind='review', priority='normal', title='Review',
        body='Review', dedupe_key='review_reminder:2026-11-11', created_at=NOW))
    await db.flush()
    status = await preference_status(db, 1, await get_or_create_coach_preferences(db, 1), NOW)
    assert status['today_nudges_sent'] == 0
    assert status['today_nudge_cap'] == 3


@pytest.mark.asyncio
async def test_reevaluated_same_kind_after_study_time_drift_is_not_claimed(db, monkeypatch):
    from app.models.agent import AgentJob
    from app.services.agent_runtime_worker import AgentRuntimeWorker
    from app.services import coach_proactivity_service
    current = datetime(2026, 11, 11, 19, 15)
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False,
        proactive_next_evaluate_at=current, time_zone='UTC'))
    db.add(AgentJob(id='j_same_kind_test', user_id=1, agent='runtime',
        task='proactive_learning', status='skipped',
        scenario='proactive_learning_v1', run_key='proactive-learning:2026-11-11:1135',
        payload={'window_kinds': ['study'], 'window_id': '2026-11-11:1135'}))
    await db.commit()
    async def fixed_study(*_args):
        return 1140, False
    monkeypatch.setattr(coach_proactivity_service, 'study_window_minutes', fixed_study)
    engine = db.bind
    factory = async_sessionmaker(engine, expire_on_commit=False)
    result = await AgentRuntimeWorker(factory)._run_user(1, current)
    assert not result['claimed'] and not result['nudge_created']
    await db.refresh(await db.get(CoachPreference, 1))
    assert (await db.get(CoachPreference, 1)).proactive_next_evaluate_at > current


@pytest.mark.asyncio
async def test_public_source_spoof_cannot_bypass_quiet_and_verified_chat_can(db):
    from app.models.chat import ChatConversation
    from app.routers.coach import evaluate_coach, CoachEvaluateRequest, CoachEventCreateRequest
    user = await db.get(User, 1)
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=False,
        proactivity_level='quiet', ai_judgement_enabled=False))
    await db.flush()
    spoof = await evaluate_coach(body=CoachEvaluateRequest(event=CoachEventCreateRequest(
        event_type='chat.low_motivation_detected', source='chat', payload={'text':'Hard'})),
        db=db, current_user=user)
    assert spoof['nudge'] is None
    assert spoof['policy']['reason'] == 'proactive_disabled'
    conversation = ChatConversation(user_id=1, title='Real chat')
    db.add(conversation)
    await db.flush()
    real = await evaluate_coach(body=CoachEvaluateRequest(event=CoachEventCreateRequest(
        event_type='chat.low_motivation_detected', source='chat',
        payload={'text':'Hard', 'conversation_id':conversation.id})),
        db=db, current_user=user)
    assert real['policy']['reason'] != 'proactive_disabled'

@pytest.mark.asyncio
async def test_real_start_task_session_replans_worker_and_does_not_repeat_claim(db, monkeypatch):
    """Original 19:14->17:05 missed-scan reproduction using the real service."""
    from unittest.mock import AsyncMock
    from app.models.session import StudySession
    from app.models.goal import Goal, Task
    from app.models.agent import AgentJob
    from app.services.study_session_service import start_task_session
    from app.services.agent_runtime_worker import AgentRuntimeWorker
    from app.services import coach_proactivity_service
    from app.services.coach_proactivity_service import refresh_proactivity_schedule
    from app.utils.utc import to_db_utc
    from sqlalchemy import select, func

    today = datetime(2026, 11, 13, 12, 55)
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False, time_zone='UTC',
        proactive_next_evaluate_at=today.replace(hour=19, minute=14)))
    db.add(StudySession(user_id=1, started_at=today - timedelta(days=1) +
        timedelta(hours=6, minutes=35), ended_at=today - timedelta(days=1) +
        timedelta(hours=7, minutes=5)))
    goal = Goal(user_id=1, title='Study schedule')
    db.add(goal)
    await db.flush()
    task = Task(goal_id=goal.id, title='Learn Agent', status='pending')
    db.add(task)
    await db.commit()
    old_next = today.replace(hour=19, minute=14)
    await start_task_session(db, 1, task.id, now=today.replace(hour=15, minute=30))
    await db.commit()
    row = await db.get(CoachPreference, 1, populate_existing=True)
    api = await preference_status(db, 1, coach_preferences_to_dict(row),
                                  today.replace(hour=15, minute=35))
    from datetime import timezone
    saved = row.proactive_next_evaluate_at
    assert saved != old_next
    assert to_db_utc(datetime.fromisoformat(api['next_window_at'].replace('Z','+00:00'))) == saved
    assert saved.hour == 17
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    worker = AgentRuntimeWorker(factory)
    monkeypatch.setattr('app.services.review_reminders.run_review_reminder_cycle', AsyncMock())
    first = await worker.run_once(now=today.replace(hour=17,minute=25))
    assert first['scanned'] == 1 and first['failed'] == 0
    rows = (await db.scalars(select(AgentJob).where(AgentJob.user_id == 1,
        AgentJob.run_key.like('proactive-learning:%')))).all()
    assert len(rows) == 1 and 'study' in (rows[0].payload or {}).get('window_kinds', [])
    # Same study kind moves slightly but must not be claimed twice that day.
    async def shifted_study(*_args):
        return 17*60 + 6, False
    monkeypatch.setattr(coach_proactivity_service, 'study_window_minutes', shifted_study)
    await refresh_proactivity_schedule(db, 1, now=today.replace(hour=17, minute=26))
    await db.commit()
    again = await worker.run_once(now=today.replace(hour=17, minute=27))
    assert again['scanned'] == 0
    assert await db.scalar(select(func.count(AgentJob.id)).where(
        AgentJob.user_id == 1, AgentJob.run_key.like('proactive-learning:%'))) == 1


@pytest.mark.asyncio
async def test_failed_worker_window_retries_without_consuming_success_claim(db, monkeypatch):
    from unittest.mock import AsyncMock
    import app.services.coach_runtime_service as runtime
    from app.services.agent_runtime_worker import AgentRuntimeWorker
    from app.models.agent import AgentJob
    from sqlalchemy import select, func
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False,
        time_zone='UTC', proactive_next_evaluate_at=None))
    await db.commit()
    attempts = 0
    async def recommendations(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError('synthetic local recommendation failure')
        return {'items': []}
    monkeypatch.setattr(runtime, 'list_learning_recommendations', recommendations)
    monkeypatch.setattr('app.services.review_reminders.run_review_reminder_cycle', AsyncMock())
    worker = AgentRuntimeWorker(async_sessionmaker(db.bind, expire_on_commit=False),
                                retry_interval_seconds=60)
    result1 = await worker.run_once(now=NOW)
    assert result1['failed'] == 1
    result2 = await worker.run_once(now=NOW + timedelta(minutes=1))
    assert result2['failed'] == 0 and result2['scanned'] == 1
    assert attempts == 2
    assert await db.scalar(select(func.count(AgentJob.id)).where(
        AgentJob.user_id == 1, AgentJob.run_key.like('proactive-learning:2026-11-11:%'))) == 1

@pytest.mark.asyncio
@pytest.mark.parametrize('with_candidate', [False, True])
async def test_f11_evening_window_blocks_review_in_both_learning_branches(db, monkeypatch, with_candidate):
    from unittest.mock import AsyncMock
    from app.models.notification import UserNotification
    from app.services import coach_runtime_service as runtime
    now = NOW.replace(hour=21, minute=55)
    db.add(CoachPreference(user_id=1, enabled=True, proactive_enabled=True,
        proactivity_level='medium', ai_judgement_enabled=False,
        proactivity_onboarded=True, time_zone='UTC', max_nudges_per_day=3))
    db.add(UserNotification(user_id=1, kind='review', priority='normal',
        title='F11', body='Time to review',
        dedupe_key='review_reminder:2026-11-11', created_at=now - timedelta(minutes=25)))
    await db.flush()
    snapshot = {'generated_at': now.isoformat()+'Z', 'date': str(now.date()),
        'review': {'due_review_count': 6}, 'coach': {}, 'tasks': {},
        'daily_plan': {}, 'risk_flags': {}, 'learning': {}}
    monkeypatch.setattr(runtime, 'build_learning_snapshot', AsyncMock(return_value=snapshot))
    candidate = [{'task_type':'review_due','concept_id':888,'concept_name':'Recall',
        'score':0.64,'reason':'review evidence','suggested_action':'recall'}] if with_candidate else []
    monkeypatch.setattr(runtime, 'list_learning_recommendations',
                        AsyncMock(return_value={'items': candidate}))
    result = await runtime.run_proactive_learning_cycle(db, 1, now=now)
    assert result['nudge'] is None
    assert result['reason'] == 'recent_review_reminder'
    assert result['event']['payload']['evening_window'] is True
    assert result['event']['payload']['window_key'] == f'{now.date()}:1290'


@pytest.mark.asyncio
async def test_final_localized_copy_dedup_applies_across_automatic_skills(db):
    from app.models.notification import UserNotification
    from sqlalchemy import select, func
    from app.services.coach_action_service import create_coach_nudge
    from app.services.coach_skills.base import CoachSkillResult
    from app.utils.utc import to_utc_iso
    words = '今天花十分钟回顾上次的知识点。'
    result = CoachSkillResult(title='复习建议', body=words,
        suggested_action={'type':'route','route':'/today','label':'查看'},route='/today')
    params = {'channel':'in_app_nudge','reason':'policy_allowed','priority':'medium'}
    first = await create_coach_nudge(db, 1, event_id=None, skill_id='skill_one',
        policy={**params, 'proactive': {'source':'automatic','now':to_utc_iso(NOW),
        'recent_nudges': []}}, result=result)
    assert first is not None
    second_policy = {**params,'proactive': {'source':'automatic','now':to_utc_iso(NOW),
        'recent_nudges': [{'body':first['body'],'created_at':to_utc_iso(NOW)}]}}
    second = await create_coach_nudge(db, 1, event_id=None, skill_id='skill_two',
        policy=second_policy, result=result)
    assert second is None and second_policy['reason'] == 'duplicate_content'
    assert await db.scalar(select(func.count(CoachNudge.id)).where(CoachNudge.user_id == 1)) == 1
    assert await db.scalar(select(func.count(UserNotification.id)).where(
        UserNotification.user_id == 1, UserNotification.kind=='coach')) == 1
