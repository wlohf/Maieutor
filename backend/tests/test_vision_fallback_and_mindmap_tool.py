"""Tests for modern vision capability rules, vision fallback chain, and present_mindmap tool."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.model_profile import model_supports_images
from app.ai.recommended_models import DEFAULT_VISION_FALLBACK_MODEL
from app.database import Base
from app.models.ai_routing import AIRoutingSetting
from app.models.ai_settings import AIProviderSetting
from app.models.chat import ChatConversation, ChatMessage
from app.models.material import Material
from app.models.user import User
from app.services.chat_mindmaps import create_coach_mindmap
from app.services.chat_question_sets import blocks_for_messages
from app.services.tool_registry import COACH_READ_TOOLS
from app.services.vision_fallback_service import (
    VisionFallbackUnavailableError,
    describe_images_with_fallback,
    resolve_vision_fallback_provider,
)
from app.utils.secret_crypto import encrypt_secret


def test_modern_vision_capabilities_drop_legacy_models():
    assert DEFAULT_VISION_FALLBACK_MODEL == "gpt-6.2-sol"
    # Modern multimodal models
    for model in ("gpt-6.2-sol", "gpt-6.2", "gpt-5.1", "gemini-3.8-flash", "claude-sonnet-5-5", "qwen3-vl-plus"):
        assert model_supports_images(model) is True, model
    # Pure text & retired legacy models
    for model in ("deepseek-v4.1-flash", "deepseek-flash", "deepseek-v4-pro", "gpt-4o", "o3-mini", "claude-3-opus-20240229"):
        assert model_supports_images(model) is False, model


@pytest.mark.asyncio
async def test_vision_fallback_custom_priority_default_and_honest_degradation(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "vision_fb.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="vf_user", email="vf@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)

            # 1) User only has DeepSeek official endpoint (text-only) -> no valid fallback -> honest degradation
            db.add(AIProviderSetting(
                user_id=uid,
                provider_name="deepseek",
                display_name="DeepSeek",
                api_protocol="chat_completions",
                base_url="https://api.deepseek.com/v1",
                api_key=encrypt_secret("sk-deepseek-test"),
                credential_source="user",
                model="deepseek-v4.1-flash",
                enabled=True,
                is_active=True,
            ))
            await db.commit()

            with pytest.raises(VisionFallbackUnavailableError):
                await resolve_vision_fallback_provider(db, uid, primary_provider_name="deepseek")

            res_missing = await describe_images_with_fallback(
                db,
                uid,
                [{"data_url": "data:image/png;base64,iVBORw0KGgo=", "label": "题图"}],
                primary_model="deepseek-v4.1-flash",
                primary_provider_name="deepseek",
            )
            assert res_missing.ok is False
            assert "严禁" in res_missing.notice and "编造" in res_missing.notice
            assert "deepseek-v4.1-flash" in res_missing.notice

            # 2) Add OpenAI provider without custom vision_fallback route -> defaults to gpt-6.2-sol
            db.add(AIProviderSetting(
                user_id=uid,
                provider_name="openai",
                display_name="OpenAI",
                api_protocol="responses",
                base_url="https://api.openai.com/v1",
                api_key=encrypt_secret("sk-openai-test"),
                credential_source="user",
                model="gpt-6.2",
                enabled=True,
                is_active=False,
            ))
            await db.commit()

            with patch("app.utils.outbound_url.validate_ai_provider_url", AsyncMock(side_effect=lambda u: u)):
                prov, used_custom = await resolve_vision_fallback_provider(db, uid, primary_provider_name="deepseek")
                assert used_custom is False
                assert prov.model == "gpt-6.2-sol"
                await prov.aclose()

                # 3) Custom vision_fallback route takes priority over default gpt-6.2-sol
                db.add(AIProviderSetting(
                    user_id=uid,
                    provider_name="gemini",
                    display_name="Gemini",
                    api_protocol="gemini_generate_content",
                    base_url="",
                    api_key=encrypt_secret("gm-test-key"),
                    credential_source="user",
                    model="gemini-3.8-flash",
                    enabled=True,
                    is_active=False,
                ))
                db.add(AIRoutingSetting(
                    user_id=uid,
                    scenario="vision_fallback",
                    provider_name="gemini",
                    model="gemini-3.8-flash",
                ))
                await db.commit()

                prov2, used_custom2 = await resolve_vision_fallback_provider(db, uid, primary_provider_name="deepseek")
                assert used_custom2 is True
                assert prov2.model == "gemini-3.8-flash"
                await prov2.aclose()

                # 4) Misconfigured custom text-only fallback -> fails honestly without fabricating
                route = await db.get(AIRoutingSetting, (await db.scalar(
                    __import__("sqlalchemy").select(AIRoutingSetting.id).where(
                        AIRoutingSetting.user_id == uid, AIRoutingSetting.scenario == "vision_fallback"
                    )
                )))
                route.provider_name = "deepseek"
                route.model = "deepseek-v4.1-flash"
                await db.commit()

                res_bad = await describe_images_with_fallback(
                    db,
                    uid,
                    [{"data_url": "data:image/png;base64,iVBORw0KGgo="}],
                    primary_model="deepseek-v4.1-flash",
                    primary_provider_name="deepseek",
                )
                assert res_bad.ok is False
                assert "不支持图像输入" in (res_bad.error_reason or "")
                assert "严禁" in res_bad.notice
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_present_mindmap_tool_guardrails_relations_and_persistence(tmp_path):
    assert "present_mindmap" in COACH_READ_TOOLS

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "mindmap_tool.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="mm_user", email="mm@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)

            mat = Material(
                user_id=uid,
                title="Context Engineering Ch2",
                file_type="pdf",
                content="chapter text",
                content_status="extracted",
            )
            db.add(mat)
            await db.flush()
            mid = int(mat.id)

            conv = ChatConversation(user_id=uid, title="Ch2 Study", material_id=mid)
            db.add(conv)
            await db.flush()
            cid = int(conv.id)

            msg = ChatMessage(conversation_id=cid, role="assistant", content="开始梳理本章框架", turn_id="turn-mm-1")
            db.add(msg)
            await db.commit()
            msg_id = int(msg.id)

        # 1) Reject shallow 2-level map (just copying section headings)
        shallow = await create_coach_mindmap(
            uid, cid, "turn-mm-1",
            {
                "title": "第2章 上下文工程",
                "branches": [
                    {
                        "label": "三 KV Cache 友好设计",
                        "children": [{"label": "prefill 与 decode"}],
                    }
                ],
            },
            sessionmaker=maker,
        )
        assert shallow["status"] == "needs_refinement"
        assert shallow["error"] == "mindmap_too_shallow"

        # 2) Reject bare figure reference without image_url or detail
        bare_fig = await create_coach_mindmap(
            uid, cid, "turn-mm-1",
            {
                "title": "第2章 上下文工程",
                "branches": [
                    {
                        "label": "一 为什么需要上下文",
                        "children": [
                            {
                                "label": "上下文窗口构成",
                                "children": [{"label": "上下文窗口构成 图2-1"}],
                            }
                        ],
                    }
                ],
            },
            sessionmaker=maker,
        )
        assert bare_fig["status"] == "needs_refinement"
        assert bare_fig["error"] == "bare_figure_references"

        # 3) Accept rich 3-4 level map with owned image, detail, and cross-branch relations
        good = await create_coach_mindmap(
            uid, cid, "turn-mm-1",
            {
                "title": "第2章 上下文工程",
                "material_id": mid,
                "branches": [
                    {
                        "label": "一 为什么需要上下文",
                        "children": [
                            {
                                "label": "上下文窗口构成",
                                "image_url": f"/api/materials/{mid}/assets/pdf_images/p2_fig1.png",
                                "image_label": "图2-1 上下文窗口组成",
                                "detail": "系统提示、历史对话、工具返回与当前输入共享固定上下文上限。",
                                "children": [
                                    {"label": "系统提示与协议定义"},
                                    {"label": "历史交互与工具观测结果"},
                                ],
                            }
                        ],
                    },
                    {
                        "label": "三 KV Cache 友好设计",
                        "children": [
                            {
                                "label": "前缀稳定与变化后置",
                                "children": [
                                    {"label": "静态系统提示置顶复用"},
                                    {"label": "动态时间戳/易变状态后置"},
                                ],
                            },
                            {
                                "label": "prefill 与 decode",
                                "children": [
                                    {"label": "prefill：并行处理输入生成缓存"},
                                    {"label": "decode：逐 token 复用 KV Cache"},
                                ],
                            },
                        ],
                    },
                ],
                "relations": [
                    {
                        "from_label": "系统提示与协议定义",
                        "to_label": "静态系统提示置顶复用",
                        "label": "决定前缀命中率",
                    }
                ],
            },
            sessionmaker=maker,
        )
        assert good["status"] == "presented"
        assert good["max_depth"] == 3
        assert good["relation_count"] == 1
        assert good["image_count"] == 1

        async with maker() as db:
            blocks = await blocks_for_messages(db, uid, cid, [msg_id])
            assert msg_id in blocks
            assert len(blocks[msg_id]) == 1
            mm_block = blocks[msg_id][0]
            assert mm_block["kind"] == "mindmap"
            assert len(mm_block["relations"]) == 1
            assert mm_block["relations"][0]["label"] == "决定前缀命中率"
            assert "%% link:" in mm_block["mermaid_source"]
            assert f"/api/materials/{mid}/assets/pdf_images/p2_fig1.png" in mm_block["mermaid_source"]
    finally:
        await engine.dispose()
