"""D18–D19 through the real chat save and daily recommendation paths."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_first_party_outcome_loop import (  # noqa: F401
    bank, isolated_database_url, migrated_database, migrated_database_url, site,
)
from test_g2_prompt_assembler_chat import _RecordingStreamProvider

from app.config import settings
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.chat_ui_block import ChatUIBlock
from app.models.goal import Task
from app.routers import chat
from app.services.classroom_lesson import reply_requests_answer
from app.services.chat_question_sets import create_coach_question_set
from app.services.coach_answer_feedback import chapter_practice_scope, record_coach_practice_result
from app.services.coach_chat_store import load_coach_history, persist_tool_receipts
from app.services.classroom_interleaving_service import record_review_triage_signal
from app.services.learning_session_context import build_learning_session_context
from app.services.today_primary_action_service import resolve_today_primary_action
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio


async def test_replay_only_the_previous_visible_ai_exercise_for_feedback(site, bank):
    first, second = str(uuid4()), str(uuid4())
    prompt = '异常后这行会执行吗？\n```python\nint("abc")\nprint("继续")\n```'
    async with site.sessions.begin() as db:
        conv = ChatConversation(user_id=1, material_id=bank.material_id, chapter_id=bank.chapter_id)
        assert f'{bank.concept_id}: Python conversion' in await chapter_practice_scope(db, 1, bank.chapter_id)
        assert not await chapter_practice_scope(db, 2, bank.chapter_id)
        db.add(conv)
        await db.flush()
        db.add_all([ChatMessage(conversation_id=conv.id, role='user', content='考我一道题', turn_id=first),
                    ChatMessage(conversation_id=conv.id, role='assistant', content='请看题卡。', turn_id=first)])
    await create_coach_question_set(1, conv.id, first, {'questions':[{'text':prompt}]}, sessionmaker=site.sessions)
    await persist_tool_receipts(1, conv.id, first, [{'call_id':'exercise', 'tool_name':'present_question_set',
        'status':'ok', 'result_digest':'一张题卡'}], sessionmaker=site.sessions)
    async with site.sessions.begin() as db:
        assert 'print("继续")' not in (await load_coach_history(db, 1, conv.id))[-1].content
        history = await load_coach_history(db, 1, conv.id, include_last_exercise=True)
        assert '异常后这行会执行吗' in history[-1].content and 'binding' not in history[-1].content
        answer = '不会，因为转换错误会中断这段代码的执行。'
        db.add_all([ChatTurn(id=second, user_id=1, conversation_id=conv.id, request_hash=second,
                             status='streaming', updated_at=utc_now_db()),
                    ChatMessage(conversation_id=conv.id, role='user', content=answer, turn_id=second)])
        await db.flush()
        args = dict(user_answer=answer, question='教材里的另一个例子会怎样？', verdict='correct')
        assert not (await record_coach_practice_result(db, 1, conv.id, second, args))['recorded']
        args['question'] = '异常后这行会执行吗？'
        result = await record_coach_practice_result(db, 1, conv.id, second, args)
        assert result['recorded'] and not result['durable_diagnostic_allowed']
        assert all('异常后这行会执行吗' not in m.content for m in await load_coach_history(
            db, 1, conv.id, include_last_exercise=True))


@pytest.mark.parametrize(("reply", "asks"), [
    ("为什么索引能加速？因为可以少读很多页。", False),
    ("示例：`a ? b : c`。参考 https://example.org/docs?q=x", False),
    ("下面是语法。\n```js\nconst flag = ok ? 1 : 0\n```", False),
    ("对照公式 $x ? y : z$。", False),
    ("讲到这里。**你会选哪个？**", True),
    ("你会选哪个？不用着急。", True),
    ("请你给出自己的判断。", True),
    ("试着解释一下。", True),
    ("Please explain your reasoning.", True),
])
async def test_reply_budget_distinguishes_markup_from_learner_requests(reply, asks):
    assert reply_requests_answer(reply) is asks


@pytest.mark.parametrize("asks", [False, True])
async def test_streamed_lesson_attaches_one_due_card_without_exposing_binding(site, bank, monkeypatch, asks):
    monkeypatch.setattr(settings, "CHAT_QUESTION_SETS_ENABLED", True)
    monkeypatch.setattr("app.database.async_session_maker", site.sessions)
    reply = "请你给出自己的判断。" if asks else "为什么需要转换？因为输入是文本。示例：`a ? b : c`。"
    provider = _RecordingStreamProvider(chunks=[reply])
    monkeypatch.setattr(chat.AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    monkeypatch.setattr(chat, "detect_progress_feedback", AsyncMock(return_value=None))
    monkeypatch.setattr(chat, "_enrich_streamed_chat_turn", AsyncMock())
    due = utc_now_db() - timedelta(hours=1)
    async with site.sessions.begin() as db:
        conv = ChatConversation(user_id=1, chapter_id=bank.chapter_id, material_id=bank.material_id)
        card = AnkiCard(user_id=1, front="独立短卡的私有题面", back="不可见参考答案", chapter_id=bank.chapter_id,
                        concept_id=bank.concept_id, due_at=due)
        db.add_all([conv, card])
    async with site.sessions() as db:
        for topic in ("只查词 Python conversion", "讲解 Python conversion，不要考我", "推导 Python conversion"):
            ctx = await build_learning_session_context(db, 1, conversation_id=conv.id, topic=topic,
                                                       classroom_conversation_id=conv.id)
            assert "classroom_review" not in ctx
        body = chat.ChatRequest(conversation_id=conv.id, message="请解释 Python conversion", chat_mode="coach")
        response = await chat.chat_send(body, db, SimpleNamespace(id=1))
        frames = "".join([frame async for frame in response.body_iterator])
        assert "[DONE]" in frames, frames
        assert "_classroom_review" not in body.model_dump()
        for private in (card.front, card.back, "prompt_preview", "content_revision"):
            assert private not in provider.captured_system_prompt and private not in frames
    async with site.sessions() as db:
        blocks = (await db.scalars(select(ChatUIBlock).where(ChatUIBlock.conversation_id == conv.id))).all()
        if asks:
            assert not blocks and (await db.get(AnkiCard, card.id)).due_at == due
            return
        [block] = blocks
        msg = await db.get(ChatMessage, block.source_message_id)
        assert msg.role == "assistant" and msg.turn_id == str(body.turn_id) and msg.status == "completed"
        assert (await db.get(AnkiCard, card.id)).due_at == due
        detail = await site.request("GET", f"/api/conversations/{conv.id}")
        assert detail.status_code == 200, detail.text
        saved = next(m for m in detail.json()["messages"] if m["id"] == msg.id)
        [ui] = saved["ui_blocks"]
        assert ui["natural_interleave"] and ui["action"] == "submit_inline"
        assert ui["questions"][0]["text"] == card.front and "binding" not in ui["questions"][0]
        assert card.back not in detail.text
        ctx = await build_learning_session_context(db, 1, conversation_id=conv.id, topic=body.message,
                                                   classroom_conversation_id=conv.id)
        assert "classroom_review" not in ctx


async def test_daily_card_returns_after_explanation_repair(site, bank):
    now = utc_now_db().replace(hour=10)
    due = now - timedelta(hours=2)
    async with site.sessions.begin() as db:
        (await db.get(Task, bank.task_id)).status = "completed"
        card = AnkiCard(user_id=1, front="复习输入条件", back="区分类型和数值", chapter_id=bank.chapter_id,
                        concept_id=bank.concept_id, due_at=due)
        db.add(card)
        await db.flush()
        for i in range(3):
            await record_review_triage_signal(db, 1, concept_id=bank.concept_id, scope_key=f"goal:{bank.goal_id}",
                goal_id=bank.goal_id, attempt_id=f"mechanism-{i}", observed_at=now - timedelta(minutes=4-i),
                mechanism_misconception_key="input-type" if i < 2 else None, hint_exposure="none",
                has_corroborating_explanation_evidence=True, repaired_explained_difference=i == 2, turn_seq=i+1)
            await db.flush()
            result = await resolve_today_primary_action(db, 1, goal_id=bank.goal_id, now=now)
            assert result["evidence"]["primary_kind"] == ("repair_concept" if i == 1 else "review_due")
            if i == 1:
                assert result["primary_action"]["route"].startswith("/?ask=")
                assert result["primary_action"]["meta"]["concept_id"] == bank.concept_id
            assert card.due_at == due
