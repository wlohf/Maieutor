"""Cross-conversation teaching positions through real MCP, HTTP and migrated databases."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import site  # noqa: F401
from test_shared_learning_session_context import mcp_client, tool_call

from app.models.anki import AnkiCard
from app.models.chat import ChatConversation
from app.models.coach import CoachPreference
from app.models.goal import Goal, Task
from app.models.learning_handoff import LearningHandoff
from app.models.material import Material
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.note import Note
from app.models.session import StudySession
from app.schemas.learning_handoff import HandoffSave
from app.services.learning_handoff_service import save_handoff
from app.services.memory_continuation_service import build_continuation_card
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio
URL = "/api/learning/handoffs"
CARD = {"stage": "S3 · Agent 与 Runtime", "teaching_round": 2, "next_lesson": "S2-01 Tool Calling",
        "completed": ["第一轮概念复习"], "pending_verification": ["独立排查异常"],
        "next_step": "阅读工具分发，解释 json.loads 和 **params。", "evidence_refs": []}


async def goals(site):
    async with site.sessions.begin() as db:
        db.add_all([Goal(id=10, user_id=1, title="Agent"), Goal(id=20, user_id=1, title="RAG"),
                    Goal(id=30, user_id=2, title="Private")])
        await db.flush()
        db.add(Task(id=7, goal_id=20, title="R05", status="in_progress"))


async def test_auto_checkpoint_and_edit_are_scoped_and_versioned(site, monkeypatch):
    from app.services import learning_handoff_service as service
    from app.services.handoff_refinement import run_due_handoffs
    from unittest.mock import AsyncMock
    await goals(site)
    moment = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(Material(id=12, user_id=1, title="Agent"))
        await db.flush()
        (await db.get(Goal, 10)).material_id = 12
        db.add(ChatConversation(id=2, title="context", user_id=1, material_id=12, updated_at=moment))
    model = AsyncMock(return_value=CARD)
    monkeypatch.setattr("app.services.handoff_refinement._synthesize_handoff_with_ai", model)
    first = await site.request("GET", URL + "/auto?goal_id=10")
    assert first.status_code == 200, first.text
    quick = first.json()
    assert quick["scope_key"] == "goal:10" and quick["generated_by"] == "heuristic"
    model.assert_not_awaited()
    data = {"scope_key": "goal:10", "study_date": quick["study_date"],
            "expected_version": quick["version"], "next_step": "先画项目架构"}
    assert (await site.request("POST", URL + "/next-step", user_id=2, json=data)).status_code == 404
    edited = await site.request("POST", URL + "/next-step", json=data)
    assert edited.status_code == 200, edited.text
    assert (await site.request("POST", URL + "/next-step", json=data)).status_code == 409
    async with site.sessions.begin() as db:
        await service.auto_sync_daily_handoff(db, 1, conversation_id=2)
    await run_due_handoffs(site.sessions)
    model.assert_awaited_once()
    state = (await site.request("GET", URL + "/auto?goal_id=10")).json()
    assert state["generated_by"] == "ai" and state["next_step_overridden"]
    assert state["handoff"]["next_lesson"] == CARD["next_lesson"]
    assert state["handoff"]["next_step"] == data["next_step"]
    saved = (await site.request("GET", URL + "?goal_id=10")).json()["handoff"]
    assert saved["next_step"] == data["next_step"]
    assert (await site.request("GET", URL + "/auto?goal_id=20")).json()["status"] == "empty"
    restore = await site.request("POST", URL + "/next-step", json={**data,
        "expected_version": state["version"], "next_step": None})
    assert restore.json()["handoff"]["next_step"] == CARD["next_step"]
    async with site.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(LearnerEvidence)) == 0


async def test_mcp_resume_across_two_chats_and_account_boundaries(site):
    await goals(site)
    async with site.sessions.begin() as db:
        db.add_all([Note(id=99, user_id=1, title="复习笔记"), AnkiCard(id=23, user_id=1, front="题", back="答"),
                    Note(id=100, user_id=2, title="private"), ChatConversation(id=2, user_id=1)])
    card = {**CARD, "evidence_refs": [{"kind": "note", "id": 99}, {"kind": "anki_card", "id": 23}]}
    async with mcp_client(site) as client:
        failed, receipt = await tool_call(client, "save_learning_handoff", {"goal_id": 10, "card": card}, session="old")
        assert not failed, receipt
        failed, new = await tool_call(client, "get_learning_handoff", {"goal_id": 10}, session="new")
        assert not failed and new["handoff"] == receipt["handoff"]
        assert new["conversation_sync"]["stored_turns"] == 0
        _, state = await tool_call(client, "get_learning_state", {}, session="new")
        assert state["teaching_resume"]["handoff"]["next_lesson"] == CARD["next_lesson"]
        _, guidance = await tool_call(client, "get_learning_session_context", {"goal_id": 10}, session="new")
        assert guidance["recommended_next_step"]["kind"] == "resume_handoff"
        assert guidance["teaching_resume"]["pending_verification"] == card["pending_verification"]
        _, other = await tool_call(client, "get_learning_handoff", {"goal_id": 20}, session="new")
        assert other == {**{k: other[k] for k in ("conversation_sync",)}, "status": "empty", "handoff": None}
        assert (await tool_call(client, "get_learning_handoff", {"goal_id": 30}))[0]
        assert (await tool_call(client, "save_learning_handoff", {"goal_id": 20, "card": {**card,
                "evidence_refs": [{"kind": "note", "id": 100}]}}))[0]
        err, multi_save = await tool_call(client, "save_learning_handoff", {"goal_id": 20, "card": {**CARD, "stage": "RAG"}})
        assert not err, multi_save
        _, unscoped = await tool_call(client, "get_learning_handoff")
        assert unscoped["status"] == "choose_goal" and unscoped["handoff"] is None
    async with site.sessions() as db:
        request = SimpleNamespace(conversation_id=2, target_scope={"goal_id": 10}, material_ids=(), time_zone="UTC", now=utc_now_db())
        result = await build_continuation_card(db, 1, request)
        assert "S2-01" in result.text and "R05" not in result.text
        request.target_scope = {}
        request.query = "接着上次学"
        choices = await build_continuation_card(db, 1, request)
        assert "Agent" in choices.text and "RAG" in choices.text and "S2-01" not in choices.text
        request.target_scope = {"task_id": 7}
        explicit = await build_continuation_card(db, 1, request)
        assert "R05" in explicit.text and "S2-01" not in explicit.text
        for model in (LearnerEvidence, UserConceptState, LearningEvent):
            assert await db.scalar(select(func.count()).select_from(model)) == 0
    assert (await site.request("GET", URL + "?goal_id=10", user_id=2)).status_code == 404


async def test_retries_concurrency_timezone_and_newest_study_day(site):
    await goals(site)
    moment = datetime(2026, 11, 21, 17, 30)
    async with site.sessions.begin() as db:
        db.add(CoachPreference(user_id=1, time_zone="Asia/Shanghai"))
        await db.flush()
        first = await save_handoff(db, 1, HandoffSave(goal_id=10, card=CARD), now=moment)
        assert first["handoff"]["study_date"] == "2026-11-22"
    day = first["handoff"]["study_date"]
    url = URL + "?goal_id=10&study_date=" + day
    payload = {"goal_id": 10, "card": CARD, "study_date": day, "expected_version": 0}
    # Control the day for both HTTP and direct calls, independently of the CI clock.
    from unittest.mock import patch
    with patch("app.services.learning_handoff_service.utc_now_db", return_value=moment):
        result = await site.request("POST", URL, json=payload)
        assert result.json()["status"] == "unchanged" and result.json()["handoff"]["version"] == 1
        edits = [{**payload, "expected_version": 1, "card": {**CARD, "next_step": step}} for step in ("A", "B")]
        responses = await asyncio.gather(*(site.request("POST", URL, json=body) for body in edits))
        assert sorted(r.status_code for r in responses) == [200, 409]
        assert (await site.request("GET", url)).json()["handoff"]["version"] == 2
        older = {**payload, "study_date": "2026-11-20"}
        assert (await site.request("POST", URL, json=older)).status_code == 200
        assert (await site.request("GET", URL + "?goal_id=10")).json()["handoff"]["study_date"] == day
        assert (await site.request("POST", URL, json={**older, "study_date": "2026-11-24"})).status_code == 422
    async with site.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(LearningHandoff)) == 2


async def test_web_draft_reads_only_this_goals_day_without_adding_evidence(site):
    await goals(site)
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(Task(id=8, goal_id=10, title="分发工具", status="in_progress"))
        await db.flush()
        db.add_all([StudySession(id=8, user_id=1, task_id=8, ended_at=now, summary="读过参数校验分支"),
                    StudySession(id=9, user_id=1, task_id=7, ended_at=now, summary="unrelated RAG")])
    draft = (await site.request("GET", URL + "/draft?goal_id=10")).json()
    assert draft["expected_version"] == 0
    assert draft["draft"]["completed"] == ["读过参数校验分支"] and draft["draft"]["next_lesson"] == ""
    assert draft["draft"]["evidence_refs"] == [{"kind": "session", "id": 8}]
    assert (await site.request("GET", URL + "?goal_id=10")).json()["status"] == "empty"
    bad = await site.request("POST", URL, json={"goal_id": 10, "card": {**CARD, "evidence_refs": [{"kind":"task","id":7}]}})
    assert bad.status_code == 422
    posted = await site.request("POST", URL, json={"goal_id": 10, "card": {**CARD, "completed": draft["draft"]["completed"]}})
    assert posted.status_code == 200
    again = (await site.request("GET", URL + "/draft?goal_id=10")).json()
    assert again["expected_version"] == 1 and again["draft"]["completed"] == draft["draft"]["completed"]

async def test_existing_goal_survives_upgrade_and_rollback_rehearsal(isolated_database_url):
    from alembic import command
    from sqlalchemy import inspect
    from test_external_connector_migration import _add_user, _config, _engine

    config = _config(isolated_database_url)
    previous, current = "20261118_78", "20261121_79"
    await asyncio.to_thread(command.upgrade, config, previous)
    async with _engine(isolated_database_url) as engine, engine.begin() as conn:
        await _add_user(conn, 1)
        await conn.execute(Goal.__table__.insert().values(id=91, user_id=1, title="Existing course"))

    for revision, action in ((current, command.upgrade), (previous, command.downgrade), (current, command.upgrade)):
        await asyncio.to_thread(action, config, revision)
        async with _engine(isolated_database_url) as engine, engine.begin() as conn:
            assert await conn.scalar(select(Goal.title).where(Goal.id == 91)) == "Existing course"
            assert (await conn.run_sync(lambda c: inspect(c).has_table("learning_handoffs"))) == (revision == current)
            if revision == current:
                assert await conn.scalar(select(func.count()).select_from(LearningHandoff)) == 0
                constraints = await conn.run_sync(lambda c: inspect(c).get_unique_constraints("learning_handoffs"))
                assert any(item["column_names"] == ["goal_id", "study_date"] for item in constraints)
