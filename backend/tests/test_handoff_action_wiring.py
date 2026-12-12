"""Real G1/G3 submissions, object loss and G4 transaction boundaries."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_first_party_outcome_loop import (  # noqa: F401
    bank, isolated_database_url, migrated_database, migrated_database_url, site, submission,
)
from test_phase3_settlement_continuation import FakeProvider

from app.config import settings
from app.models.chat import ChatConversation, ChatMessage, ChatProject, ChatTurn
from app.models.goal import Task
from app.models.learning_event import LearningEvent
from app.models.material import Chapter
from app.services import coach_idle_digest_worker as worker
from app.services.chat_turn_persistence import persist_streamed_chat_turn_once
from app.services.coach_answer_feedback import record_coach_practice_result, revoke_coach_practice_evidence
from app.services.handoff_refinement import apply_chat_instruction, current_handoff, get_active_directives, prepare_handoff
from app.services.learning_event_service import record_learning_event
from app.services.learning_handoff_service import read_handoff
from app.services.session_settlement_service import settle_conversation_session
from app.services.task_completion import complete_task
from app.utils.utc import utc_now_db


pytestmark = pytest.mark.asyncio


async def _edit(db, bank, text, when, project=None):
    conv = ChatConversation(user_id=1, title="测试", chapter_id=bank.chapter_id, material_id=bank.material_id,
                            project_id=project, updated_at=when)
    db.add(conv)
    await db.flush()
    db.add(ChatMessage(conversation_id=conv.id, role="user", content=text, created_at=when))
    await db.flush()
    view = await prepare_handoff(db, 1, conversation_id=conv.id, now=when, timezone="UTC")
    return conv.id, await apply_chat_instruction(db, 1, view, text, now=when, timezone="UTC")


async def test_task_attempt_replay_and_deleted_object(site, bank):
    now = utc_now_db()
    scope = f"goal:{bank.goal_id}"
    async with site.sessions.begin() as db:
        _, edit = await _edit(db, bank, "下次先做检查异常类型", now)
        assert edit["directives"][0]["bound_id"] == bank.task_id
        other = Task(goal_id=bank.goal_id, title="再检查异常类型", chapter_id=bank.chapter_id)
        db.add(other)
        await db.flush()
        await complete_task(db, 1, other, source="test")
        await record_learning_event(db, 1, "today.start", source="frontend", goal_id=bank.goal_id, task_id=bank.task_id)
        await record_learning_event(db, 1, "practice.answered", source="frontend", goal_id=bank.goal_id,
                                    task_id=bank.task_id, payload={"user_answer": "B"})
        assert await get_active_directives(db, 1, scope, now.date(), now=now)
    req = submission((await site.questions(bank))[bank.initial_id], answer="B", hints="none")
    assert (await site.submit(bank, req)).status_code == 200
    async with site.sessions.begin() as db:
        recovered = await current_handoff(db, 1, goal_id=bank.goal_id, now=now + timedelta(days=1), timezone="UTC")
        assert recovered and not recovered["is_today"] and recovered["natural_closure"]["revalidated"]
        view = await prepare_handoff(db, 1, goal_id=bank.goal_id, timezone="UTC")
        assert not view["active_directives"] and not view["directive_echo"]
        assert "检查异常类型" in view["natural_closure"]["progress_sentence"]
        assert "60 秒" in view["natural_closure"]["next_step_hook"]
        event_id = await db.scalar(select(LearningEvent.id).where(LearningEvent.event_type == "outcome.objective_assessed"))
        assert view["user_directives"][0]["consumed_event_id"] == str(event_id)
        await apply_chat_instruction(db, 1, view, "下次先做检查异常类型", timezone="UTC")
    assert (await site.submit(bank, req)).status_code == 200
    async with site.sessions.begin() as db:
        assert len(await get_active_directives(db, 1, scope, now.date())) == 1
        view = await prepare_handoff(db, 1, goal_id=bank.goal_id, timezone="UTC")
        task = Task(goal_id=bank.goal_id, title="另一个项目")
        db.add(task)
        await db.flush()
        await apply_chat_instruction(db, 1, view, "下次先做另一个项目", timezone="UTC")
        await db.delete(task)
        await db.flush()
        assert not await get_active_directives(db, 1, scope, now.date())
        assert "另一个项目" not in (await read_handoff(db, 1, bank.goal_id))["handoff"]["next_step"]
        projected = await prepare_handoff(db, 1, goal_id=bank.goal_id, timezone="UTC")
        assert projected["user_directives"][-1]["status"] == "invalidated"


async def test_chapter_ordinal_is_not_an_id_and_old_completion_is_not_a_new_action(site, bank):
    now = utc_now_db()
    scope = f"goal:{bank.goal_id}"
    async with site.sessions.begin() as db:
        second = Chapter(material_id=bank.material_id, title=f"第{bank.chapter_id}章 另一个章节")
        db.add(second)
        await db.flush()
        _, edit = await _edit(db, bank, f"下次从第{bank.chapter_id}章开始", now)
        assert edit["directives"][0]["bound_id"] == second.id
        await complete_task(db, 1, await db.get(Task, bank.task_id), source="test")
        old = Task(goal_id=bank.goal_id, title="以前的任务", chapter_id=second.id)
        live = Task(goal_id=bank.goal_id, title="现在的任务", chapter_id=second.id)
        db.add_all([old, live])
        await db.flush()
        await complete_task(db, 1, old, source="test", completed_at=now - timedelta(minutes=5))
        assert await get_active_directives(db, 1, scope, now.date(), now=now)
        await complete_task(db, 1, live, source="test")
        assert not await get_active_directives(db, 1, scope, now.date(), now=now)


async def test_chat_project_only_consumes_on_actual_answer_and_retraction_removes_closure(site, bank):
    now = utc_now_db()
    turn = str(uuid4())
    async with site.sessions.begin() as db:
        project = ChatProject(user_id=1, name="我的项目")
        db.add(project)
        await db.flush()
        cid, edit = await _edit(db, bank, "下次先做我的项目", now - timedelta(seconds=5), project.id)
        assert edit["directives"][0]["bound_kind"] == "project"
        db.add(ChatMessage(conversation_id=cid, role="assistant", content="练习：请解释异常分类。"))
        await db.flush()
        db.add_all([ChatTurn(id=turn, user_id=1, conversation_id=cid, request_hash=turn, status="streaming", updated_at=now),
                    ChatMessage(conversation_id=cid, role="user", turn_id=turn, content="我认为类型有误。", created_at=now)])
        await db.flush()
        result = await record_coach_practice_result(db, 1, cid, turn, {
            "question": "请解释异常分类。", "user_answer": "我认为类型有误。", "verdict": "wrong"})
        view = await prepare_handoff(db, 1, conversation_id=cid, timezone="UTC")
        assert not view["active_directives"]
        assert "回答" in view["natural_closure"]["progress_sentence"]
        assert "正确" not in view["natural_closure"]["message"]
        await revoke_coach_practice_evidence(db, 1, event_id=result["event_id"])
        cleared = await prepare_handoff(db, 1, conversation_id=cid, timezone="UTC")
        assert not cleared["natural_closure"] and not cleared["handoff"]["completed"]


async def test_settlement_wakes_only_after_commit_and_resume_uses_same_consumer(site, bank, monkeypatch):
    monkeypatch.setattr(settings, "COACH_IDLE_DIGEST_ENABLED", True)
    consumer = worker.CoachIdleDigestWorker(site.sessions, interval=60, retry_only=True)
    monkeypatch.setattr(worker, "_ACTIVE_WORKER", consumer)
    async with site.sessions.begin() as db:
        cid, _ = await _edit(db, bank, "下次先做检查异常类型", utc_now_db())
        db.add(ChatMessage(conversation_id=cid, role="assistant", content="已记录。"))
    provider = FakeProvider(lambda *_: {"summary_note": "已记录。", "cards": [], "wrong_questions": []})
    async with site.sessions() as db:
        for success in (False, True):
            result = await settle_conversation_session(db, 1, cid, provider=provider)
            assert result["status"] == "settled"
            async with db.begin_nested():
                pass
            assert consumer.wakeup_count == 0
            if success:
                await db.commit()
            else:
                await db.rollback()
        assert consumer.wakeup_count == 1 and consumer.last_wakeup_reason == "settlement"
    endpoint = "/api/learning/handoffs/wakeup?reason=resume"
    assert (await site.client.post(endpoint)).status_code in (401, 403)
    assert (await site.request("POST", endpoint)).json() == {"signalled": True}
    assert consumer.wakeup_count == 2 and consumer.last_wakeup_reason == "resume"
    monkeypatch.setattr(settings, "COACH_IDLE_DIGEST_ENABLED", False)
    assert (await site.request("POST", endpoint)).json() == {"signalled": False}
    assert consumer.wakeup_count == 2


async def test_verbal_edit_echo_survives_read_but_retry_does_not_reinstate_cancellation(site, bank):
    text = "明天先做检查异常类型"
    turn = str(uuid4())
    async with site.sessions.begin() as db:
        conv = ChatConversation(user_id=1, material_id=bank.material_id, title="会话")
        db.add(conv)
        await db.flush()
        db.add(ChatMessage(conversation_id=conv.id, role="user", turn_id=turn, content=text))
    body = SimpleNamespace(conversation_id=conv.id, turn_id=turn, message=text)

    async def save():
        await persist_streamed_chat_turn_once(body=body, full_reply="好的。", user_id=1,
                                              sessionmaker=site.sessions, save_progress_fn=AsyncMock())

    await save()
    url = f"/api/learning/handoffs/auto?goal_id={bank.goal_id}"
    view = (await site.request("GET", url)).json()
    assert "检查异常类型" in view["directive_echo"] and "可撤销" in view["directive_echo"]
    assert not view["next_step_overridden"] and view["user_directives"][0]["status"] == "pending"
    cancelled = await site.request("POST", "/api/learning/handoffs/next-step", json={
        "scope_key": view["scope_key"], "study_date": view["study_date"],
        "expected_version": view["version"], "next_step": None,
    })
    assert cancelled.status_code == 200
    await save()
    after = (await site.request("GET", url)).json()
    assert not after["directive_echo"] and [d["status"] for d in after["user_directives"]] == ["cancelled"]
