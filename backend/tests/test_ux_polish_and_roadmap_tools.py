"""Regression tests for Goal folder binding, Mindmap filters, Two-layer gap capture,
cross-context memory staging governance, and Main-Coach roadmap tool integration."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect as sa_inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.goal import Goal
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.memory import UserMemory
from app.models.user import User


def test_alembic_101_goal_folder_path_upgrade_and_downgrade(tmp_path):
    db_file = tmp_path / "mig101.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_file}")
    command.upgrade(cfg, "20261211_101")
    engine = create_engine(f"sqlite:///{db_file}")
    try:
        cols = {c["name"] for c in sa_inspect(engine).get_columns("goals")}
        assert "folder_path" in cols
        command.downgrade(cfg, "20261211_100")
        cols_after = {c["name"] for c in sa_inspect(engine).get_columns("goals")}
        assert "folder_path" not in cols_after
        command.upgrade(cfg, "head")
        cols_head = {c["name"] for c in sa_inspect(engine).get_columns("goals")}
        assert "folder_path" in cols_head
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_goal_folder_binding_resolution_and_plan_proposal(tmp_path):
    from app.services.project_folder_service import rename_bound_folder_paths, resolve_goal_materials_and_chapters
    from app.services.study_plan_proposals import create_goal_plan_proposal

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "goal_folder.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="gf_user", email="gf@test.invalid", hashed_password="h", is_active=True)
            db.add(user)
            await db.flush()
            uid = int(user.id)

            m2 = Material(user_id=uid, title="深入理解agent / 02-第02章-上下文工程.md", file_type="md", content="c2", doc_role="textbook")
            m1 = Material(user_id=uid, title="深入理解agent / 01-第01章-AI-Agent-入门.md", file_type="md", content="c1", doc_role="textbook")
            m_note = Material(user_id=uid, title="深入理解agent / 个人笔记.md", file_type="md", content="n", doc_role="notes")
            m_other = Material(user_id=uid, title="其他书籍 / 01-前言.md", file_type="md", content="o", doc_role="textbook")
            db.add_all([m2, m1, m_note, m_other])
            await db.flush()

            db.add_all([
                Chapter(material_id=m1.id, title="1.1 Agent 基础", order_index=1),
                Chapter(material_id=m2.id, title="2.1 上下文工程", order_index=1),
                Chapter(material_id=m2.id, title="2.2 前缀缓存", order_index=2),
            ])
            goal = Goal(user_id=uid, title="完成深入理解Agent全书", folder_path="深入理解agent", status="active")
            db.add(goal)
            await db.commit()

            mats, chapters = await resolve_goal_materials_and_chapters(
                db, user_id=uid, folder_path=goal.folder_path
            )
            # Natural sort: 01 before 02, and excludes personal notes & unrelated folders
            assert [m.id for m in mats] == [m1.id, m2.id]
            assert [c.title for c in chapters] == ["1.1 Agent 基础", "2.1 上下文工程", "2.2 前缀缓存"]

            status, proposal, _ = await create_goal_plan_proposal(db, uid, int(goal.id))
            assert status == "pending"
            assert proposal is not None
            assert proposal.material_id is None
            assert len(proposal.payload["chapters"]) == 3

            # Folder rename keeps Goal.folder_path synced
            await rename_bound_folder_paths(db, user_id=uid, old_folder="深入理解agent", new_folder="Agent专题")
            await db.refresh(goal)
            assert goal.folder_path == "Agent专题"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_mindmap_prunes_non_knowledge_leaves_and_excess_annotations(tmp_path):
    from app.services.chapter_mindmap_service import is_non_knowledge_mindmap_label
    from app.services.chat_mindmaps import create_coach_mindmap
    from app.services.folder_mindmap_service import extract_markdown_headings

    assert is_non_knowledge_mindmap_label("实验2-1") is True
    assert is_non_knowledge_mindmap_label("实验2-4与2-5") is True
    assert is_non_knowledge_mindmap_label("研究延伸") is True
    assert is_non_knowledge_mindmap_label("KV Cache 前缀复用") is False

    md_headings = extract_markdown_headings(
        "# 第2章 上下文工程\n## 核心机制\n### 前缀缓存\n### 实验2-1\n### 研究延伸\n",
        display_name="第2章 上下文工程",
    )
    labels = [lbl for _, lbl in md_headings]
    assert "前缀缓存" in labels
    assert "实验2-1" not in labels
    assert "研究延伸" not in labels

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "mm_prune.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="mm_p", email="mmp@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)
            conv = ChatConversation(user_id=uid, title="Ch2")
            db.add(conv)
            await db.flush()
            cid = int(conv.id)
            msg = ChatMessage(conversation_id=cid, role="assistant", content="思维导图", turn_id="t-mm")
            db.add(msg)
            await db.commit()
            msg_id = int(msg.id)

        res = await create_coach_mindmap(
            uid, cid, "t-mm",
            {
                "title": "第2章 上下文工程",
                "branches": [
                    {
                        "label": "API 与消息结构",
                        "children": [
                            {
                                "label": "循环与输入布局",
                                "children": [
                                    {"label": "四类角色", "detail": "系统、用户、助手和工具四类消息角色"},
                                    {"label": "调用结果配对", "detail": "每次工具调用必须有配对结果"},
                                    {"label": "稳定前缀加增长历史", "detail": "核心前提：动态内容放前面会导致缓存失效，必须保持前缀稳定"},
                                    {"label": "实验2-1", "detail": "演示实验"},
                                ],
                            },
                            {
                                "label": "架构与实验",
                                "children": [
                                    {"label": "恢复与协议约束", "detail": "关键边界：中断恢复时必须维持消息协议一致否则报错"},
                                    {"label": "预填充与逐步生成", "detail": "区别：prefill 并行计算输入，decode 逐 token 复用缓存"},
                                    {"label": "跨请求前缀复用", "detail": "修改靠前位置会导致后续全部重算，权衡顺序很关键"},
                                    {"label": "实验2-2与2-3", "detail": "实验记录"},
                                    {"label": "研究延伸", "detail": "延伸阅读方向"},
                                ],
                            },
                        ],
                    }
                ],
            },
            sessionmaker=maker,
        )
        assert res["status"] == "presented"
        from app.services.chat_question_sets import blocks_for_messages
        async with maker() as db:
            blocks = await blocks_for_messages(db, uid, cid, [msg_id])
            block = blocks[msg_id][0]
        mermaid = block["mermaid_source"]
        assert "实验2-1" not in mermaid
        assert "实验2-2与2-3" not in mermaid
        assert "研究延伸" not in mermaid
        assert "稳定前缀加增长历史" in mermaid

        # Verify excess `detail` annotations were trimmed selectively rather than kept on every node
        annotated_count = 0
        total_non_root = 0

        def _count(node):
            nonlocal annotated_count, total_non_root
            for ch in node.get("children") or []:
                total_non_root += 1
                if ch.get("detail"):
                    annotated_count += 1
                _count(ch)

        _count(block["root"])
        assert total_non_root >= 8
        assert 3 <= annotated_count <= max(3, round(total_non_root * 0.35))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_two_layer_semantic_gap_capture_and_dedup(tmp_path):
    from app.services.chat_turn_persistence import capture_realtime_self_reported_gaps
    from app.services.session_settlement_service import _build_settlement_prompt

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "gap.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="gap_u", email="gap@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)
            mat = Material(user_id=uid, title="深入理解Agent", file_type="md", content="x")
            db.add(mat)
            await db.flush()
            chap = Chapter(material_id=mat.id, title="第2章 上下文工程", order_index=1)
            db.add(chap)
            await db.flush()
            conv = ChatConversation(user_id=uid, title="Ch2", material_id=mat.id, chapter_id=chap.id)
            db.add(conv)
            await db.flush()
            u_msg = ChatMessage(
                conversation_id=conv.id, role="user", status="completed", turn_id="t-gap-1",
                content="1. 上下文包含系统提示和历史；2. 关于 KV Cache 前缀失效的条件我有点模棱两可，不是很清楚具体什么时候会重算。",
            )
            db.add(u_msg)
            await db.commit()
            chap_id = int(chap.id)
            chap_title = chap.title
            conv_id = int(conv.id)
            u_msg_id = int(u_msg.id)
            u_msg_content = u_msg.content

            class FakeProvider:
                async def chat(self, messages, system_prompt="", temperature=0.1):
                    return json.dumps([
                        {
                            "topic": "KV Cache 前缀失效条件",
                            "front": "在多轮 Agent 对话中，修改哪个位置的消息会导致 Prompt Cache 失效并触发全量重算？",
                            "back": "模糊点：不清楚修改哪里会破坏前缀缓存\n正确本质：前缀缓存按 token 序列严格逐位匹配，修改越靠前重算越多\n关键边界：动态时间戳和易变上下文应后置",
                            "tags": "Agent,PromptCache",
                            "evidence": "有点模棱两可，不是很清楚具体什么时候会重算",
                        }
                    ], ensure_ascii=False)

            async def fake_factory(*_args, **_kwargs):
                return FakeProvider()

            created = await capture_realtime_self_reported_gaps(
                u_msg_content,
                "🟡 第 2 题部分正确，我来帮你补齐 KV Cache 前缀匹配的关键条件。",
                conv_id,
                db,
                uid,
                turn_id="t-gap-1",
                create_provider_fn=fake_factory,
            )
            await db.commit()
            assert len(created) == 1

            # Calling again on the same topic deduplicates cleanly
            dup = await capture_realtime_self_reported_gaps(
                u_msg_content,
                "补充说明",
                conv_id,
                db,
                uid,
                turn_id="t-gap-1",
                create_provider_fn=fake_factory,
            )
            assert dup == []

            cards = (await db.scalars(select(AnkiCard).where(AnkiCard.user_id == uid))).all()
            assert len(cards) == 1
            assert cards[0].retracted_at is None
            assert cards[0].evidence_message_ids == [u_msg_id]

            cls_row = await db.scalar(
                select(ChapterLearningState).where(
                    ChapterLearningState.user_id == uid,
                    ChapterLearningState.chapter_id == chap_id,
                )
            )
            assert cls_row is not None
            assert any("KV Cache" in (c.get("topic") or "") for c in (cls_row.unresolved_confusions or []))

            # Layer-2 settlement prompt also flags soft uncertainty message IDs
            prompt = _build_settlement_prompt(
                window_rows=[SimpleNamespace(id=u_msg_id, role="user", content=u_msg_content)],
                active_cards=[], retracted_cards=[], active_wqs=[], retracted_wqs=[],
                chapter_title=chap_title, has_chapter=True,
            )
            assert str(u_msg_id) in prompt
            assert "模棱两可" in prompt
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_corroborated_learning_direction_and_ephemeral_chatter_do_not_spam_staged(tmp_path):
    from app.services.conversation_digest_service import (
        MemoryCandidate,
        _apply_memory_candidate,
        _load_corroborating_learning_context,
    )

    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "mem_gov.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="mg_u", email="mg@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)
            db.add(Goal(user_id=uid, title="完成深入理解Agent全书", folder_path="深入理解agent", status="active"))
            conv = ChatConversation(user_id=uid, title="Agent")
            db.add(conv)
            await db.flush()
            u_msg = ChatMessage(
                conversation_id=conv.id, role="user", status="completed",
                content="若学习顺序无问题，希望把该顺序直接纳入后续学习路线，主攻 Agent 上下文工程",
            )
            db.add(u_msg)
            await db.commit()

            summary, corpus = await _load_corroborating_learning_context(db, uid)
            assert "深入理解agent" in summary

            # 1) Ephemeral conditional chatter is dropped instead of staging
            ephemeral = await _apply_memory_candidate(
                db, user_id=uid, conversation_id=int(conv.id),
                user_rows={int(u_msg.id): u_msg}, assistant_id=None,
                candidate=MemoryCandidate(
                    key="route_order_temp",
                    value="若学习顺序无问题，希望把该顺序直接纳入后续学习路线",
                    category="preference",
                    kind="plan",
                    importance="low",
                    evidence_message_ids=[int(u_msg.id)],
                    evidence_text="若学习顺序无问题",
                ),
                corroborating_corpus=corpus,
            )
            assert ephemeral is None

            # 2) Routine inferred learning direction already corroborated by active Goal/folder is absorbed silently
            corroborated = await _apply_memory_candidate(
                db, user_id=uid, conversation_id=int(conv.id),
                user_rows={int(u_msg.id): u_msg}, assistant_id=None,
                candidate=MemoryCandidate(
                    key="agent_direction",
                    value="近期主攻 Agent 上下文工程学习方向",
                    category="goal",
                    kind="inferred",
                    importance="low",
                    evidence_message_ids=[int(u_msg.id)],
                    evidence_text="Agent 上下文工程",
                ),
                corroborating_corpus=corpus,
            )
            assert corroborated == "auto_remembered"

            # 3) Uncorroborated major direction still requires user confirmation
            unrelated = await _apply_memory_candidate(
                db, user_id=uid, conversation_id=int(conv.id),
                user_rows={int(u_msg.id): u_msg}, assistant_id=None,
                candidate=MemoryCandidate(
                    key="switch_major",
                    value="准备转行备考临床医学执业医师",
                    category="goal",
                    kind="inferred",
                    importance="high",
                    evidence_message_ids=[int(u_msg.id)],
                    evidence_text="主攻",
                ),
                corroborating_corpus=corpus,
            )
            assert unrelated == "needs_confirmation"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_main_coach_can_read_and_prepare_roadmap_without_slash_skill(tmp_path):
    from app.services import roadmap_skill_tools
    from app.services.chat_tool_dispatch import build_coach_tool_dispatcher, resolve_turn_tool_capabilities
    from app.services.tool_registry import coach_tools_for_skill

    # Main coach (skill=None) now includes roadmap tools; custom/review skills remain blocked
    main_tools = coach_tools_for_skill(None)
    assert {"get_learning_roadmap", "prepare_roadmap_changes"}.issubset(main_tools)
    assert "prepare_roadmap_changes" not in coach_tools_for_skill({"id": "custom:1", "source": "custom"})
    assert "prepare_roadmap_changes" not in coach_tools_for_skill({"id": "review", "source": "builtin"})

    # Resume mode still strips roadmap_draft write tools
    dummy_provider = SimpleNamespace(
        codec=None, supports_tool_calling=lambda: False, api_protocol="chat_completions", model="x",
    )
    resume_caps = resolve_turn_tool_capabilities(
        provider=dummy_provider,
        selected_skill=None,
        search_settings={"coach_web_search_enabled": False},
        request_web_search_enabled=False,
        resume_source_turn_id="turn_prev",
        resume_context_prompt=None,
        system_prompt="base",
    )
    assert "get_learning_roadmap" in resume_caps.enabled_tools
    assert "prepare_roadmap_changes" not in resume_caps.enabled_tools

    # End-to-end dispatch in main coach chat (selected_skill=None) with optional goal_id
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "rm_main.db"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async with maker() as db:
            user = User(username="rm_u", email="rm@test.invalid", hashed_password="h")
            db.add(user)
            await db.flush()
            uid = int(user.id)
            goal = Goal(user_id=uid, title="掌握 AI Agent 开发", folder_path="深入理解agent", status="active")
            db.add(goal)
            await db.commit()
            gid = int(goal.id)

        with patch.object(roadmap_skill_tools, "async_session_maker", maker):
            dispatcher = build_coach_tool_dispatcher(
                user_id=uid,
                conversation_id=1,
                turn_id="t-rm-1",
                selected_skill=None,
                search_settings=None,
                search_allowed=False,
            )
            # 1) Read roadmap without specifying goal_id -> auto-resolves primary active goal
            read_res = await dispatcher("get_learning_roadmap", {})
            assert read_res["goal_id"] == gid
            assert read_res["goal_title"] == "掌握 AI Agent 开发"
            assert any(opt["id"] == gid and opt["folder_path"] == "深入理解agent" for opt in read_res["goal_options"])

            # 2) Prepare editable roadmap draft directly from main coach chat
            stage_key = read_res["active_stages"][0]["stage_key"]
            patch_res = await dispatcher(
                "prepare_roadmap_changes",
                {
                    "goal_id": gid,
                    "expected_active_version_id": read_res["active_version_id"],
                    "operations": [
                        {
                            "action": "node_add",
                            "stage_key": stage_key,
                            "title": "Prompt Cache 与上下文前缀设计",
                            "why": "控制多轮 Agent 推理成本与延迟",
                            "assessment_criteria": "独立说明前缀失效边界并设计上下文布局",
                        }
                    ],
                },
            )
            assert patch_res["type"] == "roadmap_draft_ready"
            assert patch_res["formal_route_unchanged"] is True
            assert patch_res["requires_human_confirmation"] is True
            assert f"/roadmap?goal_id={gid}&draft=" in patch_res["preview_path"]

            # 3) Custom skill still blocked from roadmap tools at dispatch boundary
            custom_dispatcher = build_coach_tool_dispatcher(
                user_id=uid,
                conversation_id=1,
                turn_id="t-rm-2",
                selected_skill={"id": "custom:9", "source": "custom"},
                search_settings=None,
                search_allowed=False,
            )
            with pytest.raises(ValueError, match="roadmap_skill_required"):
                await custom_dispatcher("prepare_roadmap_changes", {"goal_id": gid, "expected_active_version_id": 0, "operations": []})
    finally:
        await engine.dispose()


def test_prune_non_knowledge_mindmap_source_preserves_hierarchy_and_is_idempotent():
    from app.services.chapter_mindmap_service import prune_non_knowledge_mindmap_source

    raw = (
        "```mermaid\n"
        "mindmap\n"
        "  root((第2章 上下文工程))\n"
        "    ::icon(fa fa-book)\n"
        "    id1[核心机制]:::core\n"
        "      ::icon(fa fa-cogs)\n"
        "      (前缀缓存)\n"
        "      {{实验2-1}}\n"
        "        ::icon(fa fa-flask)\n"
        "      实验2-4：环境配置\n"
        "      [研究延伸]\n"
        "    课后习题\n"
        "      习题1\n"
        "      思考题\n"
        "    研究延伸\n"
        "      延伸阅读\n"
        "        参考文献\n"
        "    拓展阅读\n"
        "      KV Cache 稀疏淘汰\n"
        "      Lab 2\n"
        "    %% link: 核心机制 -> 前缀缓存 | 核心路径\n"
        "```"
    )

    pruned = prune_non_knowledge_mindmap_source(raw, fallback_root="第2章 上下文工程")
    # Root, valid knowledge nodes, shapes, classes, icons, and comments are preserved
    assert "  root((第2章 上下文工程))" in pruned
    assert "    ::icon(fa fa-book)" in pruned
    assert "    id1[核心机制]:::core" in pruned
    assert "      ::icon(fa fa-cogs)" in pruned
    assert "      (前缀缓存)" in pruned
    assert "      KV Cache 稀疏淘汰" in pruned
    assert "%% link: 核心机制 -> 前缀缓存 | 核心路径" in pruned

    # Fluff leaves, their icons, and emptied fluff subtrees are stripped
    for forbidden in (
        "实验2-1",
        "fa-flask",
        "实验2-4",
        "研究延伸",
        "课后习题",
        "习题1",
        "思考题",
        "延伸阅读",
        "参考文献",
        "Lab 2",
    ):
        assert forbidden not in pruned

    # Idempotency
    assert prune_non_knowledge_mindmap_source(pruned, fallback_root="第2章 上下文工程") == pruned

    # Root node is never removed even when root label itself matches a non-knowledge term
    root_fluff = "mindmap\n  root((研究延伸))\n    实验2-1\n    思考题\n"
    root_only = prune_non_knowledge_mindmap_source(root_fluff, fallback_root="研究延伸")
    assert root_only == "mindmap\n  root((研究延伸))"


def test_book_outline_and_merge_mindmaps_filter_non_knowledge_chapters_and_leaves():
    from app.services.chapter_mindmap_service import (
        build_book_outline_mindmap,
        merge_material_mindmaps,
    )

    chapters = [
        SimpleNamespace(id=1, parent_id=None, order_index=1, title="第1章 Agent 架构", page_start=1, page_end=20, mindmap_source=None),
        SimpleNamespace(id=11, parent_id=1, order_index=1, title="1.1 工具调用循环", page_start=2, page_end=10, mindmap_source=None),
        SimpleNamespace(id=12, parent_id=1, order_index=2, title="实验1-1", page_start=11, page_end=15, mindmap_source=None),
        SimpleNamespace(id=13, parent_id=1, order_index=3, title="研究延伸", page_start=16, page_end=20, mindmap_source=None),
        SimpleNamespace(
            id=2,
            parent_id=None,
            order_index=2,
            title="第2章 上下文工程",
            page_start=21,
            page_end=45,
            mindmap_source=(
                "mindmap\n"
                "  root((第2章 上下文工程))\n"
                "    前缀缓存机制\n"
                "      稳定前缀与动态历史\n"
                "      实验2-1\n"
                "    课后习题\n"
                "      思考题\n"
                "    研究延伸\n"
            ),
        ),
        SimpleNamespace(id=3, parent_id=None, order_index=3, title="思考题", page_start=46, page_end=48, mindmap_source=None),
        SimpleNamespace(id=4, parent_id=None, order_index=4, title="研究延伸", page_start=49, page_end=55, mindmap_source=None),
        SimpleNamespace(id=41, parent_id=4, order_index=1, title="多模态记忆架构", page_start=49, page_end=55, mindmap_source=None),
    ]

    outline = build_book_outline_mindmap("深入理解Agent", chapters)
    assert "第1章 Agent 架构 P.1-20" in outline
    assert "1.1 工具调用循环" in outline
    assert "第2章 上下文工程 P.21-45" in outline
    assert "多模态记忆架构" in outline
    assert "实验1-1" not in outline
    assert "思考题" not in outline

    merged = merge_material_mindmaps("深入理解Agent", chapters)
    src = merged["merged_mindmap_source"]
    assert merged["chapters_with_mindmap"] == 1
    assert "第1章 Agent 架构" in src
    assert "1.1 工具调用循环" in src
    assert "前缀缓存机制" in src
    assert "稳定前缀与动态历史" in src
    assert "多模态记忆架构" in src
    for forbidden in ("实验1-1", "实验2-1", "课后习题", "思考题"):
        assert forbidden not in src

    # Fallback when every chapter in the material is non-knowledge fluff: never empty/broken
    only_fluff = [
        SimpleNamespace(id=101, parent_id=None, order_index=1, title="实验2-1", page_start=1, page_end=5, mindmap_source=None),
        SimpleNamespace(id=102, parent_id=None, order_index=2, title="思考题", page_start=6, page_end=8, mindmap_source=None),
    ]
    fluff_outline = build_book_outline_mindmap("纯练习册", only_fluff)
    assert fluff_outline == "mindmap\n  root((纯练习册))\n    待拆解章节"
    fluff_merged = merge_material_mindmaps("纯练习册", only_fluff)
    assert fluff_merged["merged_mindmap_source"] == "mindmap\n  root((纯练习册))\n    待拆解章节"
