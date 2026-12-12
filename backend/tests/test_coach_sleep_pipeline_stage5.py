"""Integration of the M7 replay budget and model fallback with a fake provider."""
from datetime import date, datetime, timezone
import json
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base
from app.models.user import User
from app.models.memory import UserMemory
from app.models.coach_sleep import CoachJournalEntry, MemorySleepRun
from app.models.agent import AgentJob
from app.services.coach_sleep_service import _fact
from app.services.coach_sleep_model import process_sleep_day


class FakeProvider:
    max_output_tokens = 5000
    def __init__(self, output=None, error=None):
        self.output = output
        self.error = error
        self.calls = 0
    def clear_last_usage(self):
        pass
    def get_last_usage(self):
        return {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140}
    async def chat(self, messages, *, system_prompt, temperature):
        self.calls += 1
        assert temperature == 0
        assert self.max_output_tokens <= 1500
        assert "evidence" in messages[0]["content"]
        if self.error:
            raise self.error
        return self.output


@pytest_asyncio.fixture
async def dummy_factory():
    import app.models  # noqa: F401
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(User(id=1, username="sleep_model_1", email="sleep_model_1@example.org", hashed_password="fake"))
        db.add(User(id=2, username="sleep_model_2", email="sleep_model_2@example.org", hashed_password="fake"))
        await db.commit()
    yield factory
    await engine.dispose()


def facts():
    return [_fact("assessment", 1, "索引条件总写反，评估未通过", label="评估"),
            _fact("assessment", 2, "索引条件总写反，第二次评估未通过", label="评估")]


def model_json():
    items = facts()
    return json.dumps({"candidates": [{
        "key": "索引条件", "value": "索引条件总写反", "category": "weakness",
        "evidence_refs": [{k:e[k] for k in ("source", "version", "quote")} for e in items],
        "reason": "两次评估证据",
    }], "journal": "索引条件总写反，评估未通过。"}, ensure_ascii=False)


@pytest.mark.asyncio
async def test_one_model_call_persists_a_and_idempotent(dummy_factory, monkeypatch):
    import app.services.coach_sleep_model as sleep_model
    monkeypatch.setattr(sleep_model, "replay_evidence", lambda *args, **kwargs: _async_facts())
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_MODEL_CALLS", 20)
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_TOKENS", 100000)
    fake = FakeProvider(model_json())
    stamp = datetime(2026, 11, 13, 16, tzinfo=timezone.utc)
    outcome = await process_sleep_day(dummy_factory, 1, date(2026, 11, 13), "Asia/Shanghai",
                                      now=stamp, provider_override=fake)
    assert outcome == "done"
    assert fake.calls == 1
    assert await process_sleep_day(dummy_factory, 1, date(2026, 11, 13), "Asia/Shanghai",
                                   now=stamp, provider_override=fake) == "already_exists"
    assert fake.calls == 1
    async with dummy_factory() as db:
        run = await db.scalar(select(MemorySleepRun).where(MemorySleepRun.user_id == 1))
        assert run.status == "done" and run.mode == "model"
        assert len(run.created_memory_ids) == 1 and not run.staged_memory_ids
        row = await db.get(UserMemory, run.created_memory_ids[0])
        assert (row.review_status, row.confirmed_by, row.source_type) == ("confirmed", "auto", "sleep_consolidation")
        journal = await db.scalar(select(CoachJournalEntry).where(CoachJournalEntry.user_id == 1))
        assert journal.mode == "model"
        assert journal.sleep_run_id == run.id
        assert not (await db.scalars(select(UserMemory).where(UserMemory.user_id == 2))).all()
        jobs = (await db.scalars(select(AgentJob).where(AgentJob.user_id == 1, AgentJob.agent == "understanding"))).all()
        assert len(jobs) == 1 and len(jobs[0].checkpoint["calls"]) == 1


@pytest.mark.asyncio
async def test_quiz_grades_and_review_activity_do_not_create_or_stage_ability_claims(dummy_factory, monkeypatch):
    from app.models.chapter_quiz import ChapterQuizAttempt
    from app.models.question import ReviewSchedule
    from app.services import coach_sleep_model as sleep_model

    stamp = datetime(2026, 11, 13, 16)
    async with dummy_factory.begin() as db:
        db.add(ReviewSchedule(user_id=1, item_type="chapter", item_id=1, status="completed", completed_at=stamp))
        for status in ("completed", "grading_failed"):
            db.add(ChapterQuizAttempt(user_id=1, chapter_id=1, attempt_id=status, status=status,
                submitted_at=stamp, score=100, grade_json={"feedback": "独立掌握索引", "hint_used": False}))
    async with dummy_factory() as db:
        evidence = await sleep_model.replay_evidence(db, 1, stamp.date(), "UTC")
    assert [e["source"].split(":")[0] for e in evidence] == ["chapter_quiz", "review"]
    assert "独立掌握" not in evidence[0]["quote"] and "100" not in evidence[0]["quote"]
    refs = [{k: e[k] for k in ("source", "version", "quote")} for e in evidence]
    fake = FakeProvider(json.dumps({"candidates": [
        {"key": "索引", "value": "独立掌握索引", "category": "progress", "evidence_refs": refs, "reason": "满分"},
        {"key": "排序", "value": "排序薄弱", "category": "weakness", "evidence_refs": refs, "reason": "两条记录"},
    ], "journal": "独立掌握索引"}))
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_MODEL_CALLS", 20)
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_TOKENS", 100000)
    assert await process_sleep_day(dummy_factory, 1, stamp.date(), "UTC", provider_override=fake) == "done"
    assert fake.calls == 1
    async with dummy_factory() as db:
        run = await db.scalar(select(MemorySleepRun))
        assert not run.created_memory_ids and not run.staged_memory_ids
        assert not (await db.scalars(select(UserMemory))).all()
        journal = await db.scalar(select(CoachJournalEntry))
        assert "章节小测1条" in journal.body and "复习1条" in journal.body


@pytest.mark.asyncio
async def test_invalid_or_failed_model_is_template_only(dummy_factory, monkeypatch):
    import app.services.coach_sleep_model as sleep_model
    monkeypatch.setattr(sleep_model, "replay_evidence", lambda *args, **kwargs: _async_facts())
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_MODEL_CALLS", 20)
    monkeypatch.setattr(sleep_model.settings, "UNDERSTANDING_DAILY_TOKENS", 100000)
    fake = FakeProvider("this is not JSON")
    day = date(2026, 11, 11)
    outcome = await process_sleep_day(dummy_factory, 1, day, "Asia/Shanghai", provider_override=fake)
    assert outcome == "done" and fake.calls == 1
    async with dummy_factory() as db:
        run = await db.scalar(select(MemorySleepRun).where(MemorySleepRun.local_date == day))
        assert run.mode == "template" and run.error_summary == "JSONDecodeError"
        journal = await db.scalar(select(CoachJournalEntry).where(CoachJournalEntry.local_date == day))
        assert journal.mode == "template"
        assert not (await db.scalars(select(UserMemory))).all()
    fail = FakeProvider(error=TimeoutError())
    assert await process_sleep_day(dummy_factory, 1, date(2026, 11, 12), "Asia/Shanghai",
                                   provider_override=fail) == "done"
    assert fail.calls == 1
    async with dummy_factory() as db:
        runs = (await db.scalars(select(MemorySleepRun))).all()
        assert all(not run.created_memory_ids for run in runs)


async def _async_facts():
    return facts()


@pytest.mark.asyncio
async def test_interrupted_model_receipt_recovers_as_template(dummy_factory, monkeypatch):
    from datetime import timedelta
    import app.services.coach_sleep_service as sleep_service
    async def model_evidence(*args, **kwargs):
        return facts()
    monkeypatch.setattr(sleep_service, 'replay_evidence', model_evidence)
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=6)
    async with dummy_factory() as db:
        run = MemorySleepRun(user_id=1, local_date=date(2026, 11, 9), status='running',
                             mode='model', input_fingerprint='abc', created_memory_ids=[],
                             staged_memory_ids=[], suppressed_fingerprints=[], started_at=old)
        db.add(run)
        db.add(AgentJob(id='a' * 32, user_id=1, agent='understanding', task='sleep',
                        scenario='memory_sleep_v1', run_key='sleep:1:2026-11-09',
                        status='running', checkpoint={'calls': [{'date': '2026-11-13', 'category': 'sleep',
                           'reserved_tokens': 500, 'state': 'reserved', 'usage': None}]}))
        await db.commit()
    assert await sleep_service.recover_stale_sleep_runs(dummy_factory, now=datetime.now(timezone.utc).replace(tzinfo=None)) == 1
    assert await sleep_service.recover_stale_sleep_runs(dummy_factory, now=datetime.now(timezone.utc).replace(tzinfo=None)) == 0
    async with dummy_factory() as db:
        run = await db.scalar(select(MemorySleepRun).where(MemorySleepRun.local_date == date(2026, 11, 9)))
        assert (run.status, run.mode, run.error_summary) == ('done', 'template', 'model_call_interrupted')
        journal = await db.scalar(select(CoachJournalEntry).where(CoachJournalEntry.user_id == 1))
        assert journal.mode == 'template'
        assert not (await db.scalars(select(UserMemory))).all()
        job = await db.get(AgentJob, 'a' * 32)
        assert job.status == 'failed'
        assert job.checkpoint['calls'][0]['state'] == 'failed'


@pytest.mark.asyncio
async def test_paid_model_default_off_even_if_key_configured(dummy_factory, monkeypatch):
    import app.services.coach_sleep_model as sleep_model
    from app.ai.factory import AIProviderFactory
    async def fake_facts(*args, **kwargs):
        return facts()
    monkeypatch.setattr(sleep_model, 'replay_evidence', fake_facts)
    import app.services.coach_sleep_service as sleep_service
    monkeypatch.setattr(sleep_service, 'replay_evidence', fake_facts)
    monkeypatch.setattr(sleep_model.settings, 'SLEEP_MODEL_ENABLED', False)
    calls = []
    async def forbidden_provider(*args, **kwargs):
        calls.append(True)
        raise AssertionError('provider should not initialize without paid opt-in')
    monkeypatch.setattr(AIProviderFactory, 'create_provider', forbidden_provider)
    result = await process_sleep_day(dummy_factory, 1, date(2026, 11, 7), 'Asia/Shanghai')
    assert result == 'done'
    assert not calls
    async with dummy_factory() as db:
        run = await db.scalar(select(MemorySleepRun).where(MemorySleepRun.local_date == date(2026, 11, 7)))
        assert run.mode == 'template' and not run.created_memory_ids
