"""Tests for seamless Settings PromptTemplate auto-activation inside main Coach chat."""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import models  # noqa: F401
from app.database import Base
from app.models.chat import ChatConversation, ChatMessage
from app.models.prompt_template import PromptTemplate
from app.models.user import User
from app.routers.chat import _resolve_materials_and_build_prompt
from app.services.prompt_intent_service import (
    build_auto_activated_prompt_appendix,
    detect_implicit_prompt_modes,
    sanitize_template_for_live_chat,
)


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'prompt_intent.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def test_detect_implicit_prompt_modes_covers_natural_learning_requests():
    assert detect_implicit_prompt_modes(
        "我想采用费曼学习法，你提醒我想介绍哪方面的知识点，然后我就介绍给你听"
    ) == ["feynman"]
    assert detect_implicit_prompt_modes(
        "用苏格拉底的方式反问我，别直接告诉我答案"
    ) == ["socratic"]
    assert detect_implicit_prompt_modes("根据这份资料出几道题考考我") == ["quiz"]
    assert detect_implicit_prompt_modes("帮我做一下错题分析，为什么老错这类题") == ["error"]
    assert detect_implicit_prompt_modes("帮我做个每日复盘，总结一下今天学了什么") == ["summary"]
    assert detect_implicit_prompt_modes("帮我排个学习计划，定一个学习方案") == ["okr"]
    assert detect_implicit_prompt_modes("今天完全学不进去，一直走神好累啊") == ["distracted_care"]
    assert detect_implicit_prompt_modes("没听懂，用大白话举个例子讲一下") == ["explain"]
    # Plain factual question should NOT falsely activate heavy templates
    assert detect_implicit_prompt_modes("Python 里 list 和 tuple 的主要区别是什么？") == []


def test_detect_implicit_prompt_modes_preserves_multiturn_continuity_and_exits():
    # Turn 2: user actually explains the concept without repeating "费曼"
    assert detect_implicit_prompt_modes(
        "我先讲 KV Cache：在自回归推理时，把之前 token 算好的 K 和 V 矩阵存起来避免重复计算。",
        recent_user_messages=["我想用费曼学习法，你提醒我讲哪一块"],
    ) == ["feynman"]

    # Turn 3: user explicitly exits interactive mode
    assert detect_implicit_prompt_modes(
        "结束费曼，直接告诉我答案吧",
        recent_user_messages=["我想用费曼学习法，你提醒我讲哪一块"],
    ) == []


def test_sanitize_template_strips_offline_placeholders():
    raw = (
        "评估用户解释。\n\n"
        "知识点原文：\n"
        "{knowledge_point}\n\n"
        "用户的解释：\n"
        "{user_explanation}\n"
    )
    cleaned = sanitize_template_for_live_chat(raw)
    assert "{knowledge_point}" not in cleaned
    assert "{user_explanation}" not in cleaned
    assert "知识点原文：" not in cleaned
    assert "评估用户解释。" in cleaned


@pytest.mark.asyncio
async def test_auto_activation_loads_user_custom_settings_template_and_persists_across_turns(
    db_session: AsyncSession,
):
    user = User(username="prompt_auto_user", email="prompt_auto@example.com", hashed_password="x", is_active=True)
    db_session.add(user)
    await db_session.flush()

    conv = ChatConversation(user_id=user.id, title="上下文工程学习")
    db_session.add(conv)
    await db_session.flush()

    # User customized their Feynman template in Settings
    custom_text = "【我的定制费曼标准】先问我想讲哪个子概念；我讲完后只指出最致命的 1 个逻辑漏洞。"
    db_session.add(PromptTemplate(user_id=user.id, mode_key="feynman", content=custom_text))
    await db_session.commit()

    # Turn 1: user says naturally in main Coach chat they want Feynman method
    turn1_msg = "我想采用费曼学习法，你先提醒我讲哪方面的知识点，然后我讲给你听。"
    appendix1, modes1 = await build_auto_activated_prompt_appendix(
        db_session,
        user_id=user.id,
        message=turn1_msg,
        chat_mode="normal",
        conversation_id=conv.id,
    )
    assert modes1 == ["feynman"]
    assert "用户自定义模板" in appendix1
    assert "最致命的 1 个逻辑漏洞" in appendix1

    # Persist Turn 1 so Turn 2 continuity can read it
    db_session.add(ChatMessage(conversation_id=conv.id, role="user", content=turn1_msg))
    db_session.add(ChatMessage(conversation_id=conv.id, role="assistant", content="好的，你先选一个子概念讲讲吧。"))
    await db_session.commit()

    # Turn 2: user explains in plain prose (no "费曼" keyword) -> custom template stays active!
    turn2_msg = "我先讲上下文窗口：它就像模型的短期工作内存，放不下时就得裁剪旧信息。"
    appendix2, modes2 = await build_auto_activated_prompt_appendix(
        db_session,
        user_id=user.id,
        message=turn2_msg,
        chat_mode="normal",
        conversation_id=conv.id,
    )
    assert modes2 == ["feynman"]
    assert "最致命的 1 个逻辑漏洞" in appendix2

    # Verify full `_resolve_materials_and_build_prompt` actually injects the custom template into system_prompt
    system_prompt, _, _ = await _resolve_materials_and_build_prompt(
        message=turn2_msg,
        manual_ids=[],
        conversation_id=conv.id,
        db=db_session,
        user_id=user.id,
        chat_mode="normal",
    )
    assert "最致命的 1 个逻辑漏洞" in system_prompt
    assert "无感资料精读与看图精讲" in system_prompt


@pytest.mark.asyncio
async def test_auto_activation_respects_custom_template_with_explicit_skill_and_avoids_default_dup(
    db_session: AsyncSession,
):
    user = User(username="prompt_skill_user", email="prompt_skill@example.com", hashed_password="x", is_active=True)
    db_session.add(user)
    await db_session.flush()
    await db_session.commit()

    # Without customization, explicit /feynman skill should not duplicate default Feynman prompt
    appendix_default, modes_default = await build_auto_activated_prompt_appendix(
        db_session,
        user_id=user.id,
        message="开始费曼检验",
        chat_mode="normal",
        explicit_skill_id="feynman",
    )
    assert modes_default == []
    assert appendix_default == ""

    # Once user customizes feynman in Settings, even explicit /feynman receives custom override
    db_session.add(PromptTemplate(user_id=user.id, mode_key="feynman", content="自定义严格评分规则：要求举例验证。"))
    await db_session.commit()

    appendix_custom, modes_custom = await build_auto_activated_prompt_appendix(
        db_session,
        user_id=user.id,
        message="开始费曼检验",
        chat_mode="normal",
        explicit_skill_id="feynman",
    )
    assert modes_custom == ["feynman"]
    assert "自定义严格评分规则：要求举例验证。" in appendix_custom
