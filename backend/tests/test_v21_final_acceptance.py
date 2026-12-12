"""Integration and migration gate for Vault, Coach and versioned question sets."""
import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import func, inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_external_connector_api import connector_api, login  # noqa: F401
from test_external_connector_migration import (  # noqa: F401
    _add_user, _config, _engine, _reject, isolated_database_url, migrated_database, migrated_database_url,
)

from app.config import settings
from app.models.chat import ChatConversation, ChatMessage
from app.models.chat_ui_block import ChatUIBlock
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.material import Chapter, Material
from app.models.note import Note
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.services.account_data_graph import audit_schema, secret_columns_without_policy
from app.utils.utc import utc_now_db, utc_today

pytestmark = pytest.mark.asyncio


async def _account_course(db):
    material = Material(user_id=1, title="Owned material")
    foreign = Material(user_id=2, title="Private foreign material")
    db.add_all([material, foreign])
    await db.flush()
    chapter = Chapter(material_id=material.id, title="Owned chapter")
    foreign_chapter = Chapter(material_id=foreign.id, title="Foreign chapter")
    goal = Goal(user_id=1, title="Own skill", status="active", material_id=material.id)
    other_goal = Goal(user_id=2, title="Other user's private title", status="active", material_id=foreign.id)
    chat = ChatConversation(user_id=1, title="Own practice")
    other_chat = ChatConversation(user_id=2, title="Other chat")
    db.add_all([chapter, foreign_chapter, goal, other_goal, chat, other_chat])
    await db.flush()
    task = Task(goal_id=goal.id, chapter_id=chapter.id, title="Earlier unfinished task",
                status="pending", planned_date=utc_today() - timedelta(days=1))
    db.add(task)
    for index in range(5):
        db.add(Question(user_id=1, chapter_id=chapter.id, content=f"Question {index + 1}",
                        question_type="short_answer", answer="EXCLUDE_REFERENCE_ANSWER"))
    db.add(Question(user_id=1, chapter_id=foreign_chapter.id, content="EXCLUDE_CROSS_OWNER_QUESTION",
                    question_type="short_answer", answer="unknown"))
    await db.flush()
    return goal.id, other_goal.id, task.id, chat.id, other_chat.id


async def test_coach_owner_scope_overdue_and_retest_readiness(connector_api):
    api = connector_api
    async with api.sessions.begin() as db:
        goal, foreign_goal, task, *_ = await _account_course(db)
    url = "/api/coach/context/next-action"
    reply = await api.client.get(url, headers=login(), params={"goal_id": goal})
    assert reply.status_code == 200, reply.text
    assert reply.json()["kind"] == "continue_task"
    assert reply.json()["route"] == f"/practice/{task}"
    assert "之前未完成" in reply.json()["reason"]
    assert (await api.client.get(url, headers=login(), params={"goal_id": foreign_goal})).status_code == 404
    assert (await api.client.get(url, headers=login(2), params={"task_id": task})).status_code == 404

    async with api.sessions.begin() as db:
        (await db.get(Task, task)).status = "completed"
        result = OutputEvaluation(user_id=1, task_id=task, output_text="Synthetic attempt")
        db.add(result)
        await db.flush()
        db.add(OutcomeRetest(user_id=1, goal_id=goal, task_id=task, evaluation_id=result.id,
                             due_date=utc_today(), status="needs_question", mode="goal_based"))
        db.add(Task(goal_id=goal, parent_task_id=task, title="Completed remediation",
                    planner_origin="remediation", planning_idempotency_key=f"remediation:{result.id}:1",
                    status="completed", completed_at=utc_now_db() - timedelta(days=3)))
    reply = await api.client.get(url, headers=login(), params={"goal_id": goal})
    assert reply.status_code == 200, reply.text
    assert reply.json()["kind"] == "select_retest_question"


async def test_question_set_retry_history_scope_and_flag(connector_api, monkeypatch):
    api = connector_api
    async with api.sessions.begin() as db:
        goal, foreign_goal, task, chat, foreign_chat = await _account_course(db)
    own = f"/api/conversations/{chat}"
    request = {"request_id": str(uuid4()), "task_id": task}
    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", False)
    assert (await api.client.post(own + "/question-set", headers=login(), json=request)).status_code == 404
    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", True)
    assert (await api.client.post(own + "/question-set", headers=login(2), json=request)).status_code == 404
    foreign = {"request_id": str(uuid4()), "goal_id": foreign_goal}
    assert (await api.client.post(own + "/question-set", headers=login(), json=foreign)).status_code == 404

    first, retry = await asyncio.gather(*[
        api.client.post(own + "/question-set", headers=login(), json=request) for _ in range(2)
    ])
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()

    detail = await api.client.get(own, headers=login())
    assert detail.status_code == 200, detail.text
    message, = detail.json()["messages"]
    block, = message["ui_blocks"]
    assert len(block["questions"]) == 4 and block["version"] == 2
    assert block["action"] == "submit_inline" and len(block["source_refs"]) == 4
    assert "EXCLUDE_" not in detail.text
    from app.ai.factory import AIProviderFactory
    from app.models.learning_event import LearningEvent

    calls = []

    class Provider:
        async def chat(self, *, messages, **kwargs):
            # A separate connection must see the answer before the provider runs.
            async with api.sessions() as reader:
                assert await reader.scalar(select(LearningEvent.id).where(
                    LearningEvent.event_type == "classroom.question_set.submitted"))
            calls.append(messages[0]["content"])
            raise TimeoutError

    async def create_provider(**kwargs):
        return Provider()

    monkeypatch.setattr(AIProviderFactory, "create_provider", create_provider)
    body = dict(conversation_id=chat, message_id=message["id"], block_id=block["block_id"], version=2,
                items=[dict(question_id=block["questions"][1]["id"], attempt_id=str(uuid4()), answer_text="我的原答")])
    for replay in (False, True):
        result = await api.client.post("/api/coach/question-sets/submit", headers=login(), json=body)
        assert result.status_code == 200, result.text
        receipt, = result.json()["results"]
        assert receipt["idempotent_replay"] is replay and receipt["feedback_status"] == "degraded"
        assert receipt["question_index"] == 2 and not receipt["l2_credited"]
        assert "我的原答" in receipt["feedback_text"] and "EXCLUDE_REFERENCE_ANSWER" in receipt["feedback_text"]
    assert len(calls) == 1 and "Question 2" in calls[0] and "Question 1" not in calls[0]
    assert (await api.client.get(own, headers=login(2))).status_code == 404
    async with api.sessions.begin() as db:
        assert await db.scalar(select(func.count(LearnerEvidence.id))) == 0
        other_message = ChatMessage(conversation_id=foreign_chat, role="assistant", content="foreign")
        db.add(other_message)
        await db.flush()
        other_message_id = other_message.id
    table = ChatUIBlock.__table__
    values = dict(conversation_id=chat, block_id=str(uuid4()), version=1, payload=block)
    await _reject(api.sessions.kw["bind"], table.insert().values(**values, user_id=2, source_message_id=message["id"]))
    await _reject(api.sessions.kw["bind"], table.insert().values(**values, user_id=1, source_message_id=other_message_id))

    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", False)
    detail = await api.client.get(own, headers=login())
    assert detail.status_code == 200, detail.text
    assert not detail.json()["question_sets_available"]
    assert "ui_blocks" not in detail.json()["messages"][0]
    assert "Question 1" in detail.json()["messages"][0]["content"]


async def test_v76_upgrade_rollback_reupgrade_keeps_chat_and_note(isolated_database_url):
    config = _config(isolated_database_url)
    await asyncio.to_thread(command.upgrade, config, "20261118_76")
    async with _engine(isolated_database_url) as engine:
        async with engine.begin() as db:
            await _add_user(db, 1)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions.begin() as db:
            # Revision 20261118_76 predates 20261208_88 (material_id/chapter_id/study_mode on chat_conversations).
            await db.execute(
                text(
                    "INSERT INTO chat_conversations (user_id, title, is_pinned, is_archived) "
                    "VALUES (:user_id, :title, :is_pinned, :is_archived)"
                ),
                {"user_id": 1, "title": "Pre-upgrade chat", "is_pinned": False, "is_archived": False},
            )
            chat_id = await db.scalar(text("SELECT id FROM chat_conversations WHERE user_id = 1 ORDER BY id DESC LIMIT 1"))
            # Revision 20261118_76 predates 20261210_96 (folder_path on notes).
            await db.execute(
                text(
                    "INSERT INTO notes (user_id, title, content, sync_version) "
                    "VALUES (:user_id, :title, :content, :sync_version)"
                ),
                {"user_id": 1, "title": "Pre-upgrade note", "content": "Original note", "sync_version": 1},
            )
            await db.flush()
            msg = ChatMessage(conversation_id=chat_id, role="assistant", content="Markdown retained after downgrade")
            db.add(msg)
            await db.flush()
        for operation, revision, enabled in (
            (command.upgrade, "head", True),
            (command.downgrade, "20261118_76", False),
            (command.upgrade, "head", True),
        ):
            await asyncio.to_thread(operation, config, revision)
            async with engine.connect() as db:
                tables = set(await db.run_sync(lambda conn: inspect(conn).get_table_names()))
                assert ("chat_message_blocks" in tables) is enabled
                assert ("obsidian_sync_schedules" in tables) is enabled
                assert await db.scalar(select(ChatMessage.content)) == "Markdown retained after downgrade"
                assert await db.scalar(select(Note.content)) == "Original note"
                audit_schema(tables)
            if enabled:
                async with sessions.begin() as db:
                    db.add(ChatUIBlock(conversation_id=chat_id, source_message_id=msg.id, user_id=1,
                                       block_id=str(uuid4()), version=1, payload={"synthetic": True}))
        assert secret_columns_without_policy() == []
