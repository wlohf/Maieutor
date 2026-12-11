"""P0-a / P0-b regression suite for Framework-Driven Evolving Anchor Cases.

Covers:
1. Alembic 20261211_102 upgrade -> downgrade -> upgrade on SQLite
2. Unique (user_id, owner_type, owner_id) scope idempotency & cross-user isolation
3. Strict orthogonal separation: Layer-2 `case_status` vs Layer-3 read-only `user_mastery_status`
4. First-class `no_case_change`, tiered AI draft protection (`user_locked` + `refactor`),
   optimistic locking (409), idempotent replay, and confirm/discard draft flows
5. Hot-card resolution across explicit goal_id, material_id, and Goal.folder_path + sandbox isolation wording
6. Coach tool gating (`get_anchor_case` / `update_anchor_case`) + full dispatcher roundtrip
7. Continuous + far-transfer chapter quiz prompt injection
8. Session settlement optional `anchor_case_update` idempotent linkage
"""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect as sa_inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.model_profile import resolve_profile
from app.database import Base
from app.models.anchor_case import AnchorCase, AnchorCaseRevision
from app.models.chat import ChatConversation, ChatMessage
from app.models.concept import Concept
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence
from app.models.material import Chapter, Material
from app.models.user import User
from app.services.anchor_case_service import (
    build_anchor_case_hot_card,
    build_anchor_case_quiz_snapshot,
    confirm_anchor_case_revision,
    create_anchor_case,
    discard_anchor_case_revision,
    evolve_anchor_case,
    execute_anchor_case_tool,
    get_anchor_case_by_goal,
    infer_anchor_mode_and_starter,
    project_anchor_case,
    update_anchor_case_direct,
)
from app.services.chapter_quiz_ai import generate_quiz
from app.services.session_settlement_service import settle_conversation_session
from app.services.tool_registry import coach_tools_for_skill
from app.utils.utc import utc_now_db


async def _make_db(tmp_path, name: str):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


def test_alembic_102_anchor_cases_upgrade_and_downgrade(tmp_path):
    db_file = tmp_path / "mig102.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_file}")

    command.upgrade(cfg, "20261211_102")
    engine = create_engine(f"sqlite:///{db_file}")
    try:
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        assert "anchor_cases" in tables
        assert "anchor_case_revisions" in tables
        case_cols = {c["name"] for c in insp.get_columns("anchor_cases")}
        assert {"owner_type", "owner_id", "anchor_mode", "origin", "revision", "blueprint_json"}.issubset(case_cols)

        command.downgrade(cfg, "20261211_101")
        tables_down = set(sa_inspect(engine).get_table_names())
        assert "anchor_cases" not in tables_down
        assert "anchor_case_revisions" not in tables_down

        command.upgrade(cfg, "head")
        tables_head = set(sa_inspect(engine).get_table_names())
        assert "anchor_cases" in tables_head
        assert "anchor_case_revisions" in tables_head
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_anchor_case_unique_scope_and_cross_user_isolation(tmp_path):
    engine, factory = await _make_db(tmp_path, "scope_iso.db")
    try:
        async with factory() as db:
            u1 = User(username="u1", email="u1@test.com", hashed_password="x")
            u2 = User(username="u2", email="u2@test.com", hashed_password="x")
            db.add_all([u1, u2])
            await db.flush()

            goal = Goal(user_id=u1.id, title="深入理解 Agent 工程体系", status="active")
            db.add(goal)
            await db.commit()

            created1 = await create_anchor_case(db, user_id=u1.id, owner_type="goal", owner_id=goal.id)
            await db.commit()
            assert created1["is_hypothetical_sandbox"] is True
            assert created1["origin"] == "pedagogical_sandbox"
            assert created1["version_label"] == "V1.0"
            assert any(m["key"] == "tool_calling" for m in created1["modules"])

            # Repeated create on same (user, goal) returns existing case idempotently (no duplicate row)
            created2 = await create_anchor_case(db, user_id=u1.id, owner_type="goal", owner_id=goal.id)
            assert created2["id"] == created1["id"]
            count = len((await db.scalars(select(AnchorCase))).all())
            assert count == 1

            # Cross-user isolation: user 2 cannot access or mutate user 1's goal/case
            with pytest.raises(HTTPException) as exc1:
                await get_anchor_case_by_goal(db, user_id=u2.id, goal_id=goal.id)
            assert exc1.value.status_code == 404

            with pytest.raises(HTTPException) as exc2:
                await evolve_anchor_case(db, user_id=u2.id, case_id=created1["id"], change_kind="no_case_change")
            assert exc2.value.status_code == 404
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_anchor_case_orthogonal_layer2_vs_layer3_mastery(tmp_path):
    engine, factory = await _make_db(tmp_path, "orthogonal.db")
    try:
        async with factory() as db:
            user = User(username="learner", email="l@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            goal = Goal(user_id=user.id, title="系统学习 Agent 架构", status="active")
            db.add(goal)
            await db.flush()

            view = await create_anchor_case(db, user_id=user.id, owner_type="goal", owner_id=goal.id)
            case_id = view["id"]

            # Mark Tool Calling as `assumed` in Layer 2 (hypothetical progress)
            next_mods = [
                {
                    **m,
                    "case_status": "assumed" if m["key"] == "tool_calling" else m["case_status"],
                }
                for m in view["modules"]
            ]
            updated = await update_anchor_case_direct(
                db,
                user_id=user.id,
                case_id=case_id,
                blueprint={"modules": next_mods, "open_tensions": view["open_tensions"]},
                expected_revision=view["revision"],
            )
            await db.commit()

            tc = next(m for m in updated["modules"] if m["key"] == "tool_calling")
            assert tc["case_status"] == "assumed"
            assert tc["user_mastery_status"] == "unlearned"
            assert tc["direct_evidence_count"] == 0

            # Add Concept node without evidence -> needs_diagnosis, Layer 2 unchanged
            concept = Concept(user_id=user.id, name="Tool Calling", name_normalized="tool calling")
            db.add(concept)
            await db.commit()

            case_row = await db.get(AnchorCase, case_id)
            proj1 = await project_anchor_case(db, user.id, case_row)
            tc1 = next(m for m in proj1["modules"] if m["key"] == "tool_calling")
            assert tc1["case_status"] == "assumed"
            assert tc1["user_mastery_status"] == "needs_diagnosis"

            now = utc_now_db()
            # Add hinted evidence -> learning (NEVER verified)
            db.add(
                LearnerEvidence(
                    user_id=user.id,
                    concept_id=concept.id,
                    evidence_type="answer",
                    evidence_category="direct",
                    score=0.95,
                    reliability=0.9,
                    source_type="quiz",
                    source_id="q0",
                    observed_at=now - timedelta(days=3),
                    model_version="v1",
                    payload={"independent": True, "hint_used": True},
                )
            )
            await db.commit()
            proj_hinted = await project_anchor_case(db, user.id, case_row)
            tc_hinted = next(m for m in proj_hinted["modules"] if m["key"] == "tool_calling")
            assert tc_hinted["user_mastery_status"] == "learning"
            assert tc_hinted["case_status"] == "assumed"

            # Add Day 1 independent hint-free evidence -> needs_validation
            db.add(
                LearnerEvidence(
                    user_id=user.id,
                    concept_id=concept.id,
                    evidence_type="application",
                    evidence_category="direct",
                    score=0.92,
                    reliability=0.92,
                    source_type="quiz",
                    source_id="q1",
                    observed_at=now - timedelta(days=2),
                    model_version="v1",
                    payload={"independent": True, "hint_used": False},
                )
            )
            await db.commit()
            proj_day1 = await project_anchor_case(db, user.id, case_row)
            tc_day1 = next(m for m in proj_day1["modules"] if m["key"] == "tool_calling")
            assert tc_day1["user_mastery_status"] == "needs_validation"
            assert tc_day1["independent_days"] == 1
            assert tc_day1["case_status"] == "assumed"

            # Add Day 2 independent hint-free evidence -> verified (Layer 2 STILL untouched)
            db.add(
                LearnerEvidence(
                    user_id=user.id,
                    concept_id=concept.id,
                    evidence_type="review_result",
                    evidence_category="direct",
                    score=0.90,
                    reliability=0.95,
                    source_type="retest",
                    source_id="q2",
                    observed_at=now,
                    model_version="v1",
                    payload={"independent": True, "hint_count": 0},
                )
            )
            await db.commit()
            proj_day2 = await project_anchor_case(db, user.id, case_row)
            tc_day2 = next(m for m in proj_day2["modules"] if m["key"] == "tool_calling")
            assert tc_day2["user_mastery_status"] == "verified"
            assert tc_day2["independent_days"] == 2
            assert tc_day2["case_status"] == "assumed"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_anchor_case_no_case_change_draft_lock_optimistic_and_idempotency(tmp_path):
    engine, factory = await _make_db(tmp_path, "evolve_rules.db")
    try:
        async with factory() as db:
            user = User(username="u_ev", email="ev@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            goal = Goal(user_id=user.id, title="Agent 上下文与缓存工程", status="active")
            db.add(goal)
            await db.commit()

            v1 = await create_anchor_case(db, user_id=user.id, owner_type="goal", owner_id=goal.id)
            case_id = v1["id"]

            # 1. First-class `no_case_change`: keeps version V1.0 unchanged while logging cognitive deepening
            deep = await evolve_anchor_case(
                db,
                user_id=user.id,
                case_id=case_id,
                change_kind="no_case_change",
                trigger_problem="深入理解 KV Cache 因果注意力掩码前缀复用原理",
                user_summary="理解了前缀一处变动就会导致后续全部重算，当前系统架构暂不加新模块",
                source="coach_tool",
                idempotency_key="deep-1",
            )
            await db.commit()
            assert deep["applied"] is True
            assert deep["case"]["current_version"] == 1
            assert deep["case"]["version_label"] == "V1.0"
            assert deep["revision_record"]["change_kind"] == "no_case_change"

            # 2. Idempotent replay returns exact same revision without duplication
            replay = await evolve_anchor_case(
                db,
                user_id=user.id,
                case_id=case_id,
                change_kind="no_case_change",
                trigger_problem="duplicate",
                source="coach_tool",
                idempotency_key="deep-1",
            )
            assert replay["idempotent_replay"] is True
            assert replay["revision_record"]["id"] == deep["revision_record"]["id"]

            # 3. Lock context module directly, then verify AI evolve lands as draft instead of silently overwriting
            locked_mods = [
                {
                    **m,
                    "case_status": "designed" if m["key"] == "context" else m["case_status"],
                    "design_decision": "固定滑动窗口" if m["key"] == "context" else m["design_decision"],
                    "user_locked": True if m["key"] == "context" else False,
                }
                for m in deep["case"]["modules"]
            ]
            v_locked = await update_anchor_case_direct(
                db,
                user_id=user.id,
                case_id=case_id,
                blueprint={"modules": locked_mods},
                expected_revision=deep["case"]["revision"],
            )
            await db.commit()
            assert v_locked["revision"] == 2

            # Optimistic lock conflict on stale revision 1
            with pytest.raises(HTTPException) as conflict:
                await evolve_anchor_case(
                    db,
                    user_id=user.id,
                    case_id=case_id,
                    change_kind="evolve",
                    trigger_problem="stale test",
                    expected_revision=1,
                )
            assert conflict.value.status_code == 409

            # AI tries to modify locked `context` module -> must create draft
            ai_draft = await evolve_anchor_case(
                db,
                user_id=user.id,
                case_id=case_id,
                change_kind="refactor",
                trigger_problem="滑动窗口破坏前缀稳定性导致 Prompt Cache 失效",
                module_updates=[
                    {
                        "key": "context",
                        "case_status": "designed",
                        "design_decision": "固定 System Prefix + 尾部滚动摘要",
                    }
                ],
                open_tensions=["记忆动态注入时如何不击穿稳定前缀？"],
                source="coach_tool",
                expected_revision=v_locked["revision"],
            )
            await db.commit()
            assert ai_draft["applied"] is False
            assert ai_draft["revision_record"]["status"] == "draft"
            # Live blueprint must remain untouched before confirmation
            ctx_live = next(m for m in ai_draft["case"]["modules"] if m["key"] == "context")
            assert ctx_live["design_decision"] == "固定滑动窗口"
            assert len(ai_draft["case"]["pending_drafts"]) == 1

            # Confirm draft -> bumps to V2.0 and applies new decision
            confirmed = await confirm_anchor_case_revision(
                db,
                user_id=user.id,
                case_id=case_id,
                revision_id=ai_draft["revision_record"]["id"],
                user_summary="确认重构为稳定前缀+尾部摘要",
            )
            await db.commit()
            assert confirmed["current_version"] == 2
            assert confirmed["version_label"] == "V2.0"
            ctx_after = next(m for m in confirmed["modules"] if m["key"] == "context")
            assert ctx_after["design_decision"] == "固定 System Prefix + 尾部滚动摘要"
            assert confirmed["pending_drafts"] == []

            # Another AI refactor draft -> discard keeps V2.0 intact
            d2 = await evolve_anchor_case(
                db,
                user_id=user.id,
                case_id=case_id,
                change_kind="refactor",
                trigger_problem="激进删掉工具调用",
                module_updates=[{"key": "tool_calling", "case_status": "needs_refactor"}],
                source="coach_tool",
            )
            await db.commit()
            assert d2["applied"] is False
            discarded = await discard_anchor_case_revision(
                db, user_id=user.id, case_id=case_id, revision_id=d2["revision_record"]["id"]
            )
            await db.commit()
            assert discarded["current_version"] == 2
            assert discarded["pending_drafts"] == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_anchor_case_hot_card_resolution_and_sandbox_isolation(tmp_path):
    engine, factory = await _make_db(tmp_path, "hot_card.db")
    try:
        async with factory() as db:
            user = User(username="hc", email="hc@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            mat = Material(
                user_id=user.id,
                title="深入理解agent / 02-上下文与缓存.md",
                file_type="md",
                content="# 第2章 上下文与缓存",
            )
            db.add(mat)
            await db.flush()
            chap = Chapter(material_id=mat.id, title="第2章 缓存友好的上下文设计", content="前缀复用", order_index=1)
            db.add(chap)
            goal = Goal(
                user_id=user.id,
                title="完成深入理解Agent全书",
                folder_path="深入理解agent",
                status="active",
            )
            db.add(goal)
            await db.commit()

            await create_anchor_case(db, user_id=user.id, owner_type="goal", owner_id=goal.id)
            await db.commit()

            # Resolve via material bound through Goal.folder_path
            hot_card = await build_anchor_case_hot_card(
                db,
                user_id=user.id,
                material_id=mat.id,
                chapter_id=chap.id,
                query="Prompt Cache 为什么会被破坏？",
            )
            assert hot_card is not None
            prompt_block = hot_card["prompt_block"]
            assert "主线演进案例热卡" in prompt_block
            assert "教学推演沙盘（非用户真实项目履历" in prompt_block
            assert "Cache" in prompt_block or "缓存" in prompt_block

            snap = await build_anchor_case_quiz_snapshot(db, user_id=user.id, chapter_id=chap.id)
            assert snap is not None
            assert snap["origin"] == "pedagogical_sandbox"
            assert len(snap["modules"]) >= 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_anchor_case_coach_tools_gating_and_roundtrip(tmp_path):
    # Main coach (skill=None): exposes both read + bounded_write anchor case tools
    main_names = set(coach_tools_for_skill(None).keys())
    assert "get_anchor_case" in main_names
    assert "update_anchor_case" in main_names

    # Builtin /roadmap skill: read-only + roadmap draft tools, never escalates to update_anchor_case
    roadmap_names = set(coach_tools_for_skill({"id": "roadmap", "source": "builtin"}).keys())
    assert "get_anchor_case" in roadmap_names
    assert "update_anchor_case" not in roadmap_names

    # Custom skill / unrelated builtin skill: strictly read-only, never exposes update_anchor_case
    custom_names = set(coach_tools_for_skill({"id": "my_custom", "source": "custom"}).keys())
    assert "get_anchor_case" in custom_names
    assert "update_anchor_case" not in custom_names

    review_names = set(coach_tools_for_skill({"id": "review", "source": "builtin"}).keys())
    assert "update_anchor_case" not in review_names

    # Full tool execution roundtrip
    engine, factory = await _make_db(tmp_path, "tool_rt.db")
    try:
        async with factory() as db:
            user = User(username="tool_u", email="tu@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            goal = Goal(user_id=user.id, title="Agent 主线实战", status="active")
            db.add(goal)
            await db.commit()

            uid, gid = int(user.id), int(goal.id)

        # init
        init_res = await execute_anchor_case_tool(
            uid,
            "update_anchor_case",
            {"action": "init", "goal_id": gid, "title": "个人 AI 助手沙盘"},
            sessionmaker=factory,
        )
        assert init_res["status"] == "initialized"
        assert init_res["case"]["title"] == "个人 AI 助手沙盘"
        case_id = init_res["case"]["id"]

        # get
        get_res = await execute_anchor_case_tool(
            uid,
            "get_anchor_case",
            {"goal_id": gid, "include_history": True},
            sessionmaker=factory,
        )
        assert get_res["status"] == "ok"
        assert get_res["case"]["id"] == case_id

        # no_case_change
        nc_res = await execute_anchor_case_tool(
            uid,
            "update_anchor_case",
            {
                "action": "no_case_change",
                "case_id": case_id,
                "trigger_problem": "剖析 attention mask 对缓存前缀的影响",
                "user_summary": "理解了前缀稳定性边界",
            },
            sessionmaker=factory,
        )
        assert nc_res["status"] == "applied"
        assert nc_res["case_version"] == "V1.0"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_chapter_quiz_prompt_injects_anchor_case_and_far_transfer():
    captured: list[str] = []

    class FakeQuizProvider:
        async def chat(self, messages, system_prompt="", temperature=0.0):
            captured.append(messages[-1]["content"])
            return json.dumps(
                {
                    "questions": [
                        {"index": 0, "question": "结合个人 AI 助手 V2.0 分析缓存失效原因", "reference_answer": "前缀变动", "concept_id": None},
                        {"index": 1, "question": "上下文压缩如何与缓存协同？", "reference_answer": "尾部摘要", "concept_id": None},
                        {"index": 2, "question": "在全新多租户客服网关场景中如何设计前缀复用？", "reference_answer": "共享静态规则前缀", "concept_id": None},
                    ]
                },
                ensure_ascii=False,
            )

    source = {
        "chapter_id": 11,
        "chapter_title": "第2章 缓存友好的上下文设计",
        "material_title": "深入理解Agent",
        "chapter_content": "系统提示词稳定前缀与 KV Cache 复用",
        "concepts": [],
        "anchor_case": {
            "title": "个人 AI Agent 助手",
            "version_label": "V2.0",
            "is_hypothetical_sandbox": True,
            "modules": [{"name": "上下文管理", "case_status": "designed", "design_decision": "固定前缀"}],
            "open_tensions": ["重复系统提示词导致延迟升高"],
        },
    }
    qs = await generate_quiz(FakeQuizProvider(), source, "zh-CN")
    assert len(qs) == 3
    assert len(captured) == 1
    assert "个人 AI Agent 助手" in captured[0]
    assert "far transfer" in captured[0]
    assert "pedagogical sandbox" in captured[0]


@pytest.mark.asyncio
async def test_settlement_linkage_records_anchor_case_update_idempotently(tmp_path):
    engine, factory = await _make_db(tmp_path, "settle_anchor.db")
    try:
        async with factory() as db:
            user = User(username="settle_u", email="su@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            mat = Material(user_id=user.id, title="深入理解agent / 02-缓存.md", file_type="md", content="# 缓存")
            db.add(mat)
            await db.flush()
            chap = Chapter(material_id=mat.id, title="第2章 缓存", content="前缀缓存", order_index=1)
            db.add(chap)
            goal = Goal(user_id=user.id, title="深入理解Agent", folder_path="深入理解agent", status="active")
            db.add(goal)
            await db.flush()

            created = await create_anchor_case(db, user_id=user.id, owner_type="goal", owner_id=goal.id)
            case_id = created["id"]

            conv = ChatConversation(user_id=user.id, title="第2章讨论", material_id=mat.id, chapter_id=chap.id)
            db.add(conv)
            await db.flush()
            m1 = ChatMessage(
                conversation_id=conv.id,
                role="user",
                status="completed",
                content="我发现直接把动态摘要塞进系统提示词开头会让前缀缓存全部失效，应该放尾部！",
            )
            m2 = ChatMessage(
                conversation_id=conv.id,
                role="assistant",
                status="completed",
                content="非常准确！这就是缓存友好的上下文布局重构。",
            )
            db.add_all([m1, m2])
            await db.commit()
            uid, conv_id, mid1 = int(user.id), int(conv.id), int(m1.id)

            captured_prompts: list[str] = []

            class FakeSettlementProvider:
                max_output_tokens = 2048
                model = "fake-model"
                model_profile = resolve_profile("", "fake-model", user={"context_window": 32000})

                async def chat(self, *, messages, system_prompt="", temperature=0.0):
                    captured_prompts.append(messages[-1]["content"])
                    return json.dumps(
                        {
                            "cards": [],
                            "wrong_questions": [],
                            "retract_card_ids": [],
                            "retract_wrong_question_ids": [],
                            "retract_reason": "",
                            "summary_note": "完成缓存友好上下文布局重构讨论",
                            "chapter_state": None,
                            "anchor_case_update": {
                                "change_kind": "refactor",
                                "trigger_problem": "动态摘要放在系统提示词开头破坏前缀缓存",
                                "module_updates": [
                                    {
                                        "key": "cache",
                                        "case_status": "designed",
                                        "design_decision": "静态前缀置顶 + 动态摘要尾注",
                                    }
                                ],
                                "user_summary": "将上下文布局调整为稳定前缀优先",
                            },
                        },
                        ensure_ascii=False,
                    )

            out = await settle_conversation_session(
                db,
                uid,
                conv_id,
                trigger="manual",
                provider=FakeSettlementProvider(),
            )
            await db.commit()
            assert out["status"] == "settled"
            assert out["anchor_case_settlement"] is not None
            assert out["anchor_case_settlement"]["case_id"] == case_id
            assert out["anchor_case_settlement"]["change_kind"] == "refactor"
            # Refactor from settlement lands safely as reviewable draft (not silently mutating V1.0)
            assert out["anchor_case_settlement"]["applied"] is False
            assert "当前活跃主线演进案例" in captured_prompts[0]

            revs = list(
                (
                    await db.scalars(
                        select(AnchorCaseRevision).where(
                            AnchorCaseRevision.case_id == case_id,
                            AnchorCaseRevision.source == "settlement",
                        )
                    )
                ).all()
            )
            assert len(revs) == 1
            assert revs[0].status == "draft"
            assert mid1 > 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_auto_routing_zero_config_and_coach_dynamic_reconfigure(tmp_path):
    # 1. Domain auto-routing accuracy across all 4 modes without asking user to choose
    mode_agent, _, title_agent, _, bp_agent = infer_anchor_mode_and_starter("完成深入理解Agent全书")
    assert mode_agent == "evolving_system"
    assert title_agent == "个人 AI Agent 助手"
    assert any(m["key"] == "context" for m in bp_agent["modules"])

    mode_sys, _, _, _, bp_sys = infer_anchor_mode_and_starter("系统掌握分布式数据库与存储引擎")
    assert mode_sys == "evolving_system"
    assert len(bp_sys["modules"]) >= 4

    mode_math, _, _, _, bp_math = infer_anchor_mode_and_starter("线性代数与概率论推导")
    assert mode_math == "problem_chain"
    assert len(bp_math["modules"]) >= 4

    mode_eng, _, _, _, bp_eng = infer_anchor_mode_and_starter("雅思口语与后端技术面试准备")
    assert mode_eng == "recurring_scenario"
    assert len(bp_eng["modules"]) >= 4

    mode_fw, _, _, _, bp_fw = infer_anchor_mode_and_starter("零散词表与日常速查")
    assert mode_fw == "framework_only"
    assert bp_fw["modules"] == []

    # 2. Lazy zero-config auto-ensure on chat hot card + goal lookup, respecting explicit user pause
    engine, factory = await _make_db(tmp_path, "auto_route.db")
    try:
        async with factory() as db:
            user = User(username="auto_u", email="auto@test.com", hashed_password="x")
            db.add(user)
            await db.flush()
            mat = Material(user_id=user.id, title="深入理解agent / 02-上下文.md", file_type="md", content="# 上下文")
            db.add(mat)
            await db.flush()
            goal_open = Goal(user_id=user.id, title="个人专题阅读", status="active")
            goal_agent = Goal(
                user_id=user.id,
                title="Agent 核心工程",
                folder_path="深入理解agent",
                status="active",
            )
            db.add_all([goal_open, goal_agent])
            await db.commit()
            uid, g_open_id, g_agent_id, mid = int(user.id), int(goal_open.id), int(goal_agent.id), int(mat.id)

            # Never clicked any "enable" button -> chat hot card auto-creates & routes Agent goal to evolving_system
            card = await build_anchor_case_hot_card(
                db,
                user_id=uid,
                material_id=mid,
                query="如何优化 Prompt Cache？",
                allow_auto_create=True,
            )
            await db.commit()
            assert card is not None
            assert card["auto_created"] is True
            assert card["anchor_mode"] == "evolving_system"
            assert "自动路由模式：持续演进系统" in card["prompt_block"]

            # Ambiguous open goal + generic query auto-routes to framework_only (no fabricated modules) and still informs coach
            open_card = await build_anchor_case_hot_card(
                db,
                user_id=uid,
                goal_id=g_open_id,
                query="今天先随便梳理一下大纲",
                allow_auto_create=True,
            )
            await db.commit()
            assert open_card is not None
            assert open_card["anchor_mode"] == "framework_only"
            assert "action='reconfigure'" in open_card["prompt_block"]

        # 3. Coach silently reconfigures framework_only -> evolving_system once real subject emerges
        reconf = await execute_anchor_case_tool(
            uid,
            "update_anchor_case",
            {
                "action": "reconfigure",
                "goal_id": g_open_id,
                "anchor_mode": "evolving_system",
                "title": "迷你 Raft 键值存储集群",
                "trigger_problem": "对话明确聚焦分布式一致性 Raft 实现，自动升级为演进系统模式",
            },
            sessionmaker=factory,
        )
        assert reconf["status"] == "reconfigured"
        assert reconf["applied"] is True
        assert reconf["anchor_mode"] == "evolving_system"
        assert reconf["case"]["title"] == "迷你 Raft 键值存储集群"
        assert len(reconf["case"]["modules"]) >= 4

        # 4. If user explicitly pauses a case, hot card NEVER resurrects or injects it
        async with factory() as db:
            agent_view = await get_anchor_case_by_goal(db, user_id=uid, goal_id=g_agent_id)
            assert agent_view is not None
            await update_anchor_case_direct(
                db,
                user_id=uid,
                case_id=agent_view["id"],
                status="paused",
                expected_revision=agent_view["revision"],
            )
            await db.commit()

            paused_card = await build_anchor_case_hot_card(
                db,
                user_id=uid,
                material_id=mid,
                allow_auto_create=True,
            )
            assert paused_card is None
    finally:
        await engine.dispose()
