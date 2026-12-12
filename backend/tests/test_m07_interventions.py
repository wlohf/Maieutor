"""A13/A17: passive note prep, verified responses, one intervention across channels."""
import asyncio
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401

from app.auth import get_current_user
from app.database import get_db
from app.main import app
from app.models.agent import AgentJob
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachNudge, CoachPreference
from app.models.concept import Concept, ConceptLink
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.note import Note
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.models.notification import UserNotification
from app.models.question import ReviewSchedule
from app.models.user import User
from app.services import note_diagnosis_service as notes
from app.services.coach_intervention_service import intervention_blocks, visible_nudges
from app.services.coach_policy_engine import evaluate_coach_policy
from app.services.coach_proactive_judgement import rule_candidates
from app.services.learning_event_service import CanonicalEventType

NOW = datetime(2026, 12, 12, 4, 0)
PROMPT = "如果路径里有负权边，第一次取出节点就一定得到最短距离吗？"
TEXT = "我目前的笔记：使用 Dijkstra 求最短路径时，不管边权正负，第一次取出某个节点就得到了最短距离。"
FACT = "Dijkstra 算法要求边权非负。"
ANSWER = "不一定，后续的负边可能再缩短路径。"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def sessions(migrated_database, monkeypatch):
    factory = async_sessionmaker(migrated_database, expire_on_commit=False)
    monkeypatch.setattr(notes, "utc_now_db", lambda: NOW)
    async with factory.begin() as db:
        for uid in (1, 2):
            db.add(User(id=uid, username=f"m07-{uid}", email=f"{uid}@example.org", hashed_password="x"))
        await db.flush()
        db.add_all([CoachPreference(user_id=1, time_zone="Asia/Shanghai"),
                    Material(id=1, user_id=1, title="算法", content=FACT * 8, updated_at=NOW - timedelta(days=1)),
                    Concept(id=8, user_id=1, name="最短路", name_normalized="最短路")])
        await db.flush()
        db.add(Note(id=1, user_id=1, material_id=1, title="最短路", content=TEXT, created_at=NOW, updated_at=NOW))
        db.add(ConceptLink(user_id=1, concept_id=8, target_type="note", target_id=1))
    yield factory


@pytest_asyncio.fixture
async def client(sessions, monkeypatch):
    async with sessions.begin() as db:
        db.add(NoteDiagnosisRecord(id=7, user_id=1, note_id=1, note_title="最短路", material_id=1,
            note_content_hash=notes.compute_note_hash("最短路", TEXT), status="probe_ready", material_evidence=FACT,
            socratic_probe=PROMPT, created_at=NOW - timedelta(hours=4)))
        db.add_all([ChatConversation(id=i, user_id=i) for i in (1, 2)])
        await db.flush()
        db.add_all([ChatMessage(conversation_id=i, turn_id=turn, role=role, content=content, created_at=NOW)
                    for i, turn, role, content in (
            (1, "answer", "user", f"> 教练开场问题：{PROMPT}\n\n关于「最短路」：{ANSWER}"),
            (1, "other", "user", ANSWER), (1, "teacher", "assistant", ANSWER),
            (2, "foreign", "user", f"> 教练开场问题：{PROMPT}\n\n{ANSWER}"))])

    async def get_session():
        async with sessions() as db:
            yield db
            await db.commit()

    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: User(id=1))
    monkeypatch.setitem(app.dependency_overrides, get_db, get_session)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


def answer(**kwargs):
    return {"hook_id": "chk:note_diag:7", "conversation_id": 1, "turn_id": "answer",
            "prompt_question": PROMPT, "user_answer": ANSWER, **kwargs}


async def test_only_persisted_original_response_consumes_probe_once(client, sessions):
    url = "/api/notes/diagnosis-probes/7"
    for path in ("surface", "resolve"):
        item = (await client.post(f"{url}/{path}")).json()["item"]
        assert item["status"] == "surfaced" and item["surfaced_at"] and not item["resolved_at"]
    api = "/api/coach/probes/answer"
    for invalid in (answer(turn_id="missing"), answer(turn_id="other"), answer(turn_id="teacher"),
                    answer(conversation_id=2, turn_id="foreign"), answer(user_answer=" "), answer(user_answer="无关")):
        assert (await client.post(api, json=invalid)).status_code == 400
    async with sessions() as db:
        assert not await notes.list_active_note_probes(db, 1)
        assert not await db.scalar(select(LearningEvent.id))
    one, two = await asyncio.gather(*(client.post(api, json=answer()) for _ in range(2)))
    assert one.json()["event_id"] == two.json()["event_id"]
    assert {one.json()["idempotent"], two.json()["idempotent"]} == {True, False}
    assert (await client.post(f"{url}/dismiss")).status_code == 404
    async with sessions() as db:
        probe = await db.get(NoteDiagnosisRecord, 7)
        assert probe.status == "resolved" and probe.resolved_at == NOW
        event = (await db.scalars(select(LearningEvent))).one()
        assert event.event_type == CanonicalEventType.COACH_PROBE_ANSWERED
        assert ANSWER not in str(event.event_data)


def policy(payload, blocks, *, channel="agent_panel", at=NOW, source="agent_runtime"):
    event = {"event_type": "chat.overload_detected" if source == "chat" else "learning.priority_detected",
             "source": source, "channel": channel, "payload": payload}
    return evaluate_coach_policy(event, {"generated_at": at, "coach": {"intervention_blocks": blocks}},
        {"proactive_enabled": True, "time_zone": "Asia/Shanghai", "quiet_hours_start": "22:00",
         "quiet_hours_end": "06:00", "desktop_notifications_enabled": True, "allowed_channels": [channel]}, [])


async def test_dismissal_is_terminal_across_channels_and_not_negative_evidence(client, sessions):
    url = "/api/notes/diagnosis-probes/7"
    item = (await client.post(f"{url}/dismiss")).json()["item"]
    assert item["status"] == "dismissed" and item["resolved_at"] is None
    assert (await client.post(f"{url}/surface")).status_code == 404
    assert (await client.post("/api/coach/probes/answer", json=answer())).status_code == 400
    async with sessions() as db:
        assert not await db.scalar(select(LearningEvent.id))
        blocks = await intervention_blocks(db, 1, NOW, time_zone="Asia/Shanghai")
        assert "concept:8" not in await intervention_blocks(db, 2, NOW, time_zone="Asia/Shanghai")
    for channel in ("desktop_notification", "agent_panel", "in_app_nudge"):
        assert policy({"concept_id": 8}, blocks, channel=channel)["reason"] == "intent_dismissed"
        assert policy({"concept_id": 9}, blocks, channel=channel)["should_intervene"]
        assert policy({}, {}, at=NOW.replace(hour=15), channel=channel)["reason"] == "quiet_hours"
    assert policy({}, {}, channel="chat_inline", source="chat", at=NOW.replace(hour=15))["should_intervene"]


async def test_primary_review_and_snooze_exclude_note_and_repeat_push(client, sessions):
    async with sessions.begin() as db:
        primary = {"kind": "review_due", "concept_id": 8, "review_id": 12}
        assert not await notes.list_active_note_probes(db, 1, primary=primary)
        blocks = await intervention_blocks(db, 1, NOW, time_zone="UTC", primary=primary)
        assert "review" in blocks and "review_schedule:12" in blocks
        assert not policy({"concept_id": 8, "task_type": "targeted_practice"}, blocks)["should_intervene"]
        assert not policy({"task_type": "review_due"}, blocks)["should_intervene"]
        pref = await db.get(CoachPreference, 1)
        pref.review_snoozed_local_day = NOW.date()
        pref.review_snoozed_until_utc = NOW + timedelta(hours=1)
        assert (await intervention_blocks(db, 1, NOW, time_zone="UTC", primary={}))["review"] == "snoozed"
        pref.review_snoozed_local_day = None
        db.add(UserNotification(user_id=1, title="复习", priority="normal", kind="review",
            dedupe_key="review_reminder:2026-12-12", created_at=NOW - timedelta(hours=2)))
        db.add(LearningEvent(user_id=1, source="coach", event_type=CanonicalEventType.COACH_FRICTION_OPT_OUT,
            event_data={"commitment_id": "retest:22"}, timestamp=NOW - timedelta(days=30)))
        db.add(CoachNudge(id="a", user_id=1, channel="in_app_nudge", skill_id="learning_priority",
            priority="low", explainability={"proactive": {"concept_id": 8}}, title="换个场景",
            body="回忆最短路", created_at=NOW))
        await db.flush()
        blocks = await intervention_blocks(db, 1, NOW, time_zone="UTC", primary={})
        assert not await notes.list_active_note_probes(db, 1, primary={})
        assert policy({"task_type": "review_due"}, blocks)["reason"] == "recent_review_reminder"
        assert policy({"retest_id": 22}, blocks)["reason"] == "commitment_opted_out"


async def test_resuming_desktop_does_not_replay_pending_pushes_or_hide_history(sessions):
    def row(key, age, channel="agent_panel", status="pending"):
        return {"id": key, "channel": channel, "status": status, "suggested_action": {},
                "skill_id": "learning_priority", "created_at": (NOW - age).isoformat(),
                "explainability": {"proactive": {"concept_id": 8}}}

    rows = [row("new", timedelta(minutes=1)), row("other-channel", timedelta(hours=1), "in_app_nudge"),
            row("yesterday", timedelta(days=1)), row("history", timedelta(days=2), status="completed")]
    async with sessions.begin() as db:
        pref = await db.get(CoachPreference, 1)
        pref.proactive_enabled = True
        assert await visible_nudges(db, 1, rows, NOW) == [rows[0], rows[-1]]
        pref.allowed_channels = ["chat_inline"]
        assert await visible_nudges(db, 1, rows, NOW) == [rows[-1]]
        pref.allowed_channels = []
        pref.quiet_hours_start, pref.quiet_hours_end = "11:30", "13:00"
        assert await visible_nudges(db, 1, rows, NOW) == [rows[-1]]
        pref.quiet_hours_end = None
        pref.proactive_enabled = False
        assert await visible_nudges(db, 1, rows, NOW) == [rows[-1]]


async def test_stale_note_or_revoked_material_cannot_be_consumed(client, sessions):
    async with sessions.begin() as db:
        # The fixture has two recent learner turns. Silent preparation must not
        # become a Today reminder until the continuous-focus window has ended.
        protected = await intervention_blocks(db, 1, NOW, time_zone="Asia/Shanghai")
        assert protected["note_diag"] == "focus_protected:continuous_derivation"
        assert "concept:8" not in protected
        assert not await notes.list_active_note_probes(db, 1, now=NOW)
        after = NOW + timedelta(minutes=11)
        assert len(await notes.list_active_note_probes(db, 1, now=after)) == 1
        blocks = await intervention_blocks(db, 1, after, time_zone="Asia/Shanghai")
        assert blocks["concept:8"] == "note_candidate_selected"
        assert not policy({"task_type": "review_due", "concept_id": 8}, blocks)["should_intervene"]
        selected = await intervention_blocks(db, 1, after, time_zone="Asia/Shanghai", primary={"note_id": 1})
        assert selected["concept:8"] == "primary_action_selected"
        assert not await notes.list_active_note_probes(db, 1, now=after, primary={"material_id": 2})
        (await db.get(Material, 1)).doc_role = "notes"
        assert not await notes.list_active_note_probes(db, 1, now=after)
        (await db.get(Material, 1)).doc_role = "textbook"
        (await db.get(Note, 1)).content += "我已经修订过。"
    assert (await client.post("/api/notes/diagnosis-probes/7/surface")).status_code == 404
    assert (await client.post("/api/coach/probes/answer", json=answer())).status_code == 400


async def test_same_chapter_review_wins_before_model_judgement(client, sessions, monkeypatch):
    from app.services import coach_proactive_judgement as judgement

    async with sessions.begin() as db:
        db.add(Chapter(id=1, material_id=1, title="图算法", order_index=1))
        db.add(ConceptLink(user_id=1, concept_id=8, target_type="chapter", target_id=1))
        db.add(ReviewSchedule(id=12, user_id=1, item_type="chapter", item_id=1, scheduled_date=NOW))
        await db.flush()
        blocks = await intervention_blocks(db, 1, NOW, time_zone="UTC")
        assert blocks["review"] == blocks["concept:8"] == "primary_action_selected"
        monkeypatch.setattr(judgement, "list_learning_recommendations", AsyncMock(return_value={"items": [
            {"concept_id": 8, "task_type": "review_due", "score": 0.99, "review_schedule_id": 12},
            {"concept_id": 8, "task_type": "targeted_practice", "score": 0.95},
        ]}))
        assert await rule_candidates(db, 1, NOW, "UTC") == []
        assert not await db.scalar(select(AgentJob.id))
        assert not await db.scalar(select(CoachNudge.id))
        assert not await db.scalar(select(UserNotification.id))


async def test_preparation_retries_share_one_budget_and_stale_results_are_discarded(sessions, monkeypatch):
    started, resume = asyncio.Event(), asyncio.Event()

    async def chat(**kwargs):
        started.set()
        await resume.wait()
        return json.dumps({"has_issue": True, "issue_type": "missing_boundary", "socratic_probe": PROMPT,
                           "material_evidence": FACT})

    provider = Mock(max_output_tokens=800, chat=AsyncMock(side_effect=chat), aclose=AsyncMock())
    monkeypatch.setattr(notes, "_create_diagnosis_provider", AsyncMock(return_value=provider))
    async with sessions() as one, sessions() as two:
        first = asyncio.create_task(notes.diagnose_recent_notes_for_user(one, 1))
        await asyncio.wait_for(started.wait(), 3)
        assert (await notes.diagnose_recent_notes_for_user(two, 1))["probes_created"] == 0
        async with sessions.begin() as edit:
            (await edit.get(Note, 1)).content += "新内容"
        resume.set()
        assert (await first)["probes_created"] == 0
        job = (await one.scalars(select(AgentJob))).one()
        assert job.result["usage"]["run_model_calls"] == provider.chat.await_count == 1
        assert job.result["error"] == "source_changed" and job.status == "failed"
        assert not await one.scalar(select(func.count(NoteDiagnosisRecord.id)))


async def test_no_provider_budget_exhaustion_and_timeout_never_generate_reminders(sessions, monkeypatch):
    async with sessions() as db:
        monkeypatch.setattr(notes, "_create_diagnosis_provider", AsyncMock(return_value=None))
        assert (await notes.diagnose_recent_notes_for_user(db, 1))["probes"] == []
        provider = Mock(max_output_tokens=800, chat=AsyncMock(side_effect=TimeoutError), aclose=AsyncMock())
        monkeypatch.setattr(notes, "_create_diagnosis_provider", AsyncMock(return_value=provider))
        with monkeypatch.context() as patch:
            patch.setattr(notes, "get_agent_kernel_daily_budget", AsyncMock(return_value={"remaining_model_calls": 0}))
            assert (await notes.diagnose_recent_notes_for_user(db, 1))["probes"] == []
            provider.chat.assert_not_called()
        for _ in range(2):
            assert (await notes.diagnose_recent_notes_for_user(db, 1))["probes"] == []
        job = (await db.scalars(select(AgentJob))).one()
        assert job.status == "failed" and job.result["error"] == "TimeoutError"
        provider.chat.assert_awaited_once()
        assert not await db.scalar(select(UserNotification.id))
