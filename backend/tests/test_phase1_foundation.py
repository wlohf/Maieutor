"""Phase 1 tests: QuestionSetCard AI tool, chapter-bound conversations, and teaching-v2."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.auth import create_access_token
from app.config import settings
from app.database import Base, get_db
from app.models.chat import ChatConversation, ChatMessage, ChatProject
from app.models.material import Chapter, Material
from app.models.user import User
from app.routers.conversations import router as conv_router
from app.routers.coach import router as coach_router
from app.services.chat_question_sets import blocks_for_messages, create_coach_question_set
from app.services.teaching_policy_service import COACH_SYSTEM_PROMPT, TEACHING_POLICY_VERSION
from app.services.tool_registry import COACH_READ_TOOLS


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'phase1.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with factory() as db:
        u1 = User(username="owner1", email="owner1@test.local", hashed_password="x", is_active=True)
        u2 = User(username="owner2", email="owner2@test.local", hashed_password="x", is_active=True)
        db.add_all([u1, u2])
        await db.flush()
        mat1 = Material(user_id=u1.id, title="线性代数", file_type="md", content="# 第1章\n特征值")
        mat2 = Material(user_id=u2.id, title="他人资料", file_type="md", content="# 私有")
        db.add_all([mat1, mat2])
        await db.flush()
        ch1 = Chapter(material_id=mat1.id, title="第1章 特征值", content="特征值内容", order_index=1)
        ch2 = Chapter(material_id=mat2.id, title="他人章节", content="私有", order_index=1)
        proj1 = ChatProject(user_id=u1.id, name="线性代数项目")
        db.add_all([ch1, ch2, proj1])
        await db.commit()
        ids = {
            "u1": u1.id, "u2": u2.id,
            "mat1": mat1.id, "mat2": mat2.id,
            "ch1": ch1.id, "ch2": ch2.id,
            "proj1": proj1.id,
        }

    app = FastAPI()
    app.include_router(conv_router, prefix="/api/conversations")
    app.include_router(coach_router, prefix="/api/coach")

    async def override_db():
        async with factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield factory, client, ids
    await engine.dispose()


def _auth(user_id: int) -> dict[str, str]:
    token = create_access_token(data={"sub": str(user_id)})
    return {"Authorization": f"Bearer {token}"}


def test_question_sets_enabled_by_default_and_tool_registered():
    assert settings.CHAT_QUESTION_SETS_ENABLED is True
    assert "present_question_set" in COACH_READ_TOOLS
    assert TEACHING_POLICY_VERSION == "teaching-v2"
    assert "present_question_set" in COACH_SYSTEM_PROMPT
    assert "read_conversation" in COACH_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_coach_present_question_set_mixed_formats_and_project_conv_allowed(env, monkeypatch):
    factory, client, ids = env
    create_resp = await client.post(
        "/api/conversations",
        headers=_auth(ids["u1"]),
        json={
            "title": "第1章精读",
            "project_id": ids["proj1"],
            "chapter_id": ids["ch1"],
            "study_mode": "diagnostic",
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    conv_data = create_resp.json()
    conv_id = conv_data["id"]
    assert conv_data["material_id"] == ids["mat1"]
    assert conv_data["chapter_id"] == ids["ch1"]
    assert conv_data["study_mode"] == "diagnostic"

    async with factory() as db:
        msg = ChatMessage(
            conversation_id=conv_id,
            role="assistant",
            turn_id="turn-qset-1",
            content="先用 3 道小题测一下你的薄弱点：",
        )
        db.add(msg)
        await db.commit()
        msg_id = msg.id

    with pytest.raises(ValueError, match="invalid_question_options"):
        await create_coach_question_set(ids["u1"], conv_id, "turn-qset-1", {"questions": [
            {"text": "选择最后一项", "format": "single_choice", "options": list("ABCDEFG")},
        ]}, sessionmaker=factory)

    tool_result = await create_coach_question_set(
        ids["u1"],
        conv_id,
        "turn-qset-1",
        {
            "title": "特征值快速测漏",
            "questions": [
                {
                    "text": "若 Av = 3v (v != 0)，则 3 称为什么？",
                    "format": "single_choice",
                    "options": ["特征值", "行列式", "秩"],
                },
                {
                    "text": "实对称矩阵的不同特征值对应的特征向量一定正交。",
                    "format": "boolean",
                },
                {
                    "text": "用一句话解释为什么矩阵相似不改变特征值。",
                    "format": "free_text",
                },
            ],
        },
        sessionmaker=factory,
    )
    assert tool_result["status"] == "presented"
    assert tool_result["question_count"] == 3

    async with factory() as db:
        blocks = await blocks_for_messages(db, ids["u1"], conv_id, [msg_id])
        assert len(blocks[msg_id]) == 1
        payload = blocks[msg_id][0]
        assert payload["title"] == "特征值快速测漏"
        assert payload["source_refs"] == []
        assert [q["format"] for q in payload["questions"]] == ["single_choice", "boolean", "free_text"]
        assert payload["questions"][1]["options"] == ["正确", "错误"]

    detail = await client.get(f"/api/conversations/{conv_id}", headers=_auth(ids["u1"]))
    assert detail.status_code == 200
    body = detail.json()
    assert body["question_sets_available"] is True
    assert body["chapter_id"] == ids["ch1"]
    assert body["messages"][0]["ui_blocks"][0]["title"] == "特征值快速测漏"
    from app.ai.factory import AIProviderFactory
    from app.services.chat_tool_dispatch import build_coach_tool_dispatcher

    monkeypatch.setattr("app.database.async_session_maker", factory)
    dispatch = build_coach_tool_dispatcher(user_id=ids["u1"], conversation_id=conv_id, turn_id="turn-qset-1",
                                           selected_skill=None, search_settings=None, search_allowed=False)
    args = {"questions": [{"text": "请解释特征向量。", "binding": {"kind": "formal_outcome"}}, {"text": "未作答题干"}]}
    created = await dispatch("present_question_set", args)
    assert created == await dispatch("present_question_set", args)
    detail = await client.get(f"/api/conversations/{conv_id}", headers=_auth(ids["u1"]))
    blocks = detail.json()["messages"][0]["ui_blocks"]
    assert len(blocks) == 2 and all(b["version"] == 2 and b["action"] == "submit_inline" for b in blocks)
    calls = []

    class Provider:
        async def chat(self, *, messages, **kwargs):
            calls.append(messages[0]["content"])
            return "保持方向还需说明非零向量这个条件。"

    async def create_provider(**kwargs):
        return Provider()

    monkeypatch.setattr(AIProviderFactory, "create_provider", create_provider)
    submit = await client.post("/api/coach/question-sets/submit", headers=_auth(ids["u1"]), json={
        "conversation_id": conv_id, "message_id": msg_id, "block_id": created["block_id"], "version": 2,
        "items": [{"question_id": 1, "answer_text": "方向不变", "attempt_id": "prompt-1"}],
    })
    assert submit.status_code == 200, submit.text
    item, = submit.json()["results"]
    assert "非零向量" in item["feedback_text"] and item["binding_kind"] == "free_ai" and not item["l2_credited"]
    assert len(calls) == 1 and "方向不变" in calls[0] and "未作答题干" not in calls[0]


@pytest.mark.asyncio
async def test_conversation_chapter_binding_enforces_ownership_and_filters(env):
    _, client, ids = env
    # Reject foreign chapter
    bad = await client.post(
        "/api/conversations",
        headers=_auth(ids["u1"]),
        json={"title": "越权测试", "chapter_id": ids["ch2"]},
    )
    assert bad.status_code == 404

    ok = await client.post(
        "/api/conversations",
        headers=_auth(ids["u1"]),
        json={"title": "第1章从头学", "chapter_id": ids["ch1"], "study_mode": "guided"},
    )
    assert ok.status_code == 200
    listed = await client.get(
        f"/api/conversations?chapter_id={ids['ch1']}",
        headers=_auth(ids["u1"]),
    )
    assert listed.status_code == 200
    items = listed.json()
    assert len(items) == 1
    assert items[0]["chapter_id"] == ids["ch1"]
    assert items[0]["study_mode"] == "guided"
