"""Cross-chapter positive habit transfer: reusable style auto-activation & global habits recall."""
from datetime import datetime, timedelta
import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.config import settings
from app.database import Base
from app.models.chat import ChatConversation, ChatMessage
from app.models.memory import UserMemory
from app.models.user import User
from app.services.context_builder import CONTEXT_INSTRUCTION, build_personal_context, estimate_tokens
from app.services.context_policy import ContextRequest
from app.services.conversation_digest_service import (
    MemoryCandidate,
    _apply_memory_candidate,
    _grounded_reusable_style,
)
from app.services.memory_segment_service import select_memory_segments
from app.utils.utc import utc_now_db


@pytest_asyncio.fixture
async def db_factory(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "habit_transfer.db"))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        owner = User(
            username="habit-learner",
            email="habit-learner@test.local",
            hashed_password="x",
            is_active=True,
        )
        db.add(owner)
        await db.flush()
        conv = ChatConversation(user_id=owner.id, title="第一章导论")
        db.add(conv)
        await db.flush()
        uid, cid = owner.id, conv.id
        await db.commit()
    yield factory, uid, cid
    await engine.dispose()


@pytest.mark.asyncio
async def test_paraphrased_global_style_auto_activates_with_grounded_evidence(db_factory):
    factory, uid, cid = db_factory
    async with factory() as db:
        m1 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="以后讲解抽象概念时，请先用生活类比帮我建立直觉，再推导数学公式。",
        )
        m2 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="请用 Mermaid 思维导图把知识点串起来，再配一个代码示例。",
        )
        db.add_all([m1, m2])
        await db.flush()

        # 1) Stated paraphrased global style without generalized_from auto-activates.
        stated_style = MemoryCandidate(
            key="teaching_style_analogy_first",
            value="讲解抽象概念时偏好先用生活类比建立直觉，再推导数学公式",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[m1.id],
            evidence_text="请先用生活类比帮我建立直觉，再推导数学公式",
        )
        assert _grounded_reusable_style(stated_style, [m1]) is True
        action = await _apply_memory_candidate(
            db,
            user_id=uid,
            conversation_id=cid,
            user_rows={m1.id: m1, m2.id: m2},
            assistant_id=None,
            candidate=stated_style,
        )
        assert action == "auto_remembered"

        row1 = await db.scalar(
            select(UserMemory).where(
                UserMemory.user_id == uid,
                UserMemory.memory_key == "teaching_style_analogy_first",
            )
        )
        assert row1 is not None
        assert row1.status == "active"
        assert row1.review_status == "confirmed"
        assert row1.confirmed_by == "auto"
        assert row1.material_id is None
        assert row1.memory_type == "semantic"
        assert "quote" in json.loads(row1.evidence)[0]

        # 2) Inferred paraphrased style grounded in explicit teaching/presentation preference auto-activates.
        inferred_style = MemoryCandidate(
            key="teaching_style_mermaid_code",
            value="梳理知识点时偏好用 Mermaid 思维导图串联结构，并配合代码示例",
            category="style",
            kind="inferred",
            scope="global",
            evidence_message_ids=[m2.id],
            evidence_text="用 mermaid 思维导图把知识点串起来，再配一个代码示例",
        )
        assert _grounded_reusable_style(inferred_style, [m2]) is True
        action2 = await _apply_memory_candidate(
            db,
            user_id=uid,
            conversation_id=cid,
            user_rows={m1.id: m1, m2.id: m2},
            assistant_id=None,
            candidate=inferred_style,
        )
        assert action2 == "auto_remembered"
        row2 = await db.scalar(
            select(UserMemory).where(
                UserMemory.user_id == uid,
                UserMemory.memory_key == "teaching_style_mermaid_code",
            )
        )
        assert row2 is not None and row2.review_status == "confirmed" and row2.confirmed_by == "auto"


@pytest.mark.asyncio
async def test_reusable_style_guards_polarity_sensitive_conflict_correction_and_ephemeral(db_factory):
    factory, uid, cid = db_factory
    async with factory() as db:
        m1 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="希望用 Mermaid 思维导图查看知识点及已学/未学状态",
        )
        m2 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="我最近焦虑严重，讲解时请柔和简短一点",
        )
        m3 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="我喜欢先用表格对比易混概念",
        )
        m4 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="我改主意了，其实我不喜欢表格对比",
        )
        m5 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="若学习顺序无问题，希望先按大纲顺一遍",
        )
        m6 = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="今天学完了第二章向量空间内容",
        )
        db.add_all([m1, m2, m3, m4, m5, m6])
        await db.flush()

        # Existing active memory to verify conflict protection
        existing = UserMemory(
            user_id=uid,
            memory_key="explanation_order",
            memory_value="偏好先看完整公理定义再看例子",
            category="style",
            status="active",
            review_status="confirmed",
            confirmed_by="user",
        )
        db.add(existing)
        await db.flush()

        # 1) Polarity reversal MUST stay staged
        bad_pol = MemoryCandidate(
            key="style_bad_pol",
            value="学习章节时不要使用 Mermaid 思维导图展示知识点及已学/未学状态",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[m1.id],
            evidence_text="希望用 Mermaid 思维导图查看知识点及已学/未学状态",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m1.id: m1}, assistant_id=None, candidate=bad_pol, enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )

        # 2) Sensitive style MUST stay staged
        sensitive_style = MemoryCandidate(
            key="style_sensitive",
            value="因焦虑偏好柔和简短的讲解方式",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[m2.id],
            evidence_text="我最近焦虑严重，讲解时请柔和简短一点",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m2.id: m2}, assistant_id=None, candidate=sensitive_style, enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )

        # 3) Conflicting style MUST stay staged and leave existing active memory untouched
        conflict_style = MemoryCandidate(
            key="explanation_order",
            value="学习章节时偏好使用 Mermaid 思维导图展示知识点",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[m1.id],
            evidence_text="希望用 Mermaid 思维导图查看知识点及已学/未学状态",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m1.id: m1}, assistant_id=None, candidate=conflict_style, enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )
        assert existing.status == "active"

        # 4) Later-corrected style MUST stay staged
        corrected_style = MemoryCandidate(
            key="style_corrected",
            value="偏好先用表格对比易混概念",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[m3.id],
            evidence_text="我喜欢先用表格对比易混概念",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m3.id: m3, m4.id: m4}, assistant_id=None, candidate=corrected_style,
                enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )

        # 5) Ephemeral conditional chatter MUST be dropped (return None), never auto-activated
        chatter_style = MemoryCandidate(
            key="style_ephemeral_chatter",
            value="若学习顺序无问题，希望先按大纲顺一遍",
            category="style",
            kind="inferred",
            scope="global",
            evidence_message_ids=[m5.id],
            evidence_text="若学习顺序无问题，希望先按大纲顺一遍",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m5.id: m5}, assistant_id=None, candidate=chatter_style, enforce_daily_cap=False,
            )
            is None
        )

        # 6) Ungrounded / speculative inferred style MUST stay staged
        ungrounded = MemoryCandidate(
            key="style_ungrounded",
            value="偏好苏格拉底式连续追问",
            category="style",
            kind="inferred",
            scope="global",
            evidence_message_ids=[m6.id],
            evidence_text="今天学完了第二章向量空间内容",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m6.id: m6}, assistant_id=None, candidate=ungrounded, enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )

        # 7) Chapter-ephemeral paraphrased style MUST NOT auto-activate via _grounded_reusable_style
        ephemeral_scope_style = MemoryCandidate(
            key="style_ch_ephemeral",
            value="偏好用 Mermaid 思维导图梳理知识点状态",
            category="style",
            kind="stated",
            scope="chapter_ephemeral",
            evidence_message_ids=[m1.id],
            evidence_text="希望用 Mermaid 思维导图查看知识点及已学/未学状态",
        )
        assert _grounded_reusable_style(ephemeral_scope_style, [m1]) is False
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={m1.id: m1}, assistant_id=None, candidate=ephemeral_scope_style,
                enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )


@pytest.mark.asyncio
async def test_weakness_single_slip_blocked_but_recurring_markers_and_repeated_messages_auto_confirm(db_factory):
    factory, uid, cid = db_factory
    async with factory() as db:
        slip_msg = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="这题我刚才不小心算错了",
        )
        recurring_msg = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="我容易混淆矩阵乘法和哈达玛积",
        )
        rep1 = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="条件概率的方向我还是没搞懂",
        )
        rep2 = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="这道条件概率题我又算错了",
        )
        neg1 = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="条件概率我觉得不难",
        )
        neg2 = ChatMessage(
            conversation_id=cid, role="user", status="completed", content="条件概率已经理解了，不难",
        )
        db.add_all([slip_msg, recurring_msg, rep1, rep2, neg1, neg2])
        await db.flush()

        # 1) Single accidental slip MUST stay staged
        slip_cand = MemoryCandidate(
            key="slip_weakness",
            value="这题我刚才不小心算错了",
            category="weakness",
            kind="stated",
            evidence_message_ids=[slip_msg.id],
            evidence_text="这题我刚才不小心算错了",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={slip_msg.id: slip_msg}, assistant_id=None, candidate=slip_cand,
                enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )

        # 2) Expanded recurring marker ("容易混") auto-confirms when stated & grounded
        recurring_cand = MemoryCandidate(
            key="matrix_product_confusion",
            value="容易混淆矩阵乘法和哈达玛积",
            category="weakness",
            kind="stated",
            evidence_message_ids=[recurring_msg.id],
            evidence_text="我容易混淆矩阵乘法和哈达玛积",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={recurring_msg.id: recurring_msg}, assistant_id=None, candidate=recurring_cand,
                enforce_daily_cap=False,
            )
            == "auto_remembered"
        )

        # 3) Repeated difficulty across >= 2 distinct user messages auto-confirms
        repeated_cand = MemoryCandidate(
            key="conditional_prob_weakness",
            value="条件概率方向薄弱",
            category="weakness",
            kind="stated",
            evidence_message_ids=[rep1.id, rep2.id],
            evidence_text="条件概率的方向我还是没搞懂",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={rep1.id: rep1, rep2.id: rep2}, assistant_id=None, candidate=repeated_cand,
                enforce_daily_cap=False,
            )
            == "auto_remembered"
        )

        # 4) Negated difficulty ("不难") across 2 messages MUST NOT trigger weakness auto-confirm
        negated_cand = MemoryCandidate(
            key="conditional_prob_negated",
            value="条件概率方向薄弱",
            category="weakness",
            kind="stated",
            evidence_message_ids=[neg1.id, neg2.id],
            evidence_text="条件概率我觉得不难",
        )
        assert (
            await _apply_memory_candidate(
                db, user_id=uid, conversation_id=cid,
                user_rows={neg1.id: neg1, neg2.id: neg2}, assistant_id=None, candidate=negated_cand,
                enforce_daily_cap=False,
            )
            == "needs_confirmation"
        )


@pytest.mark.asyncio
async def test_cross_chapter_day10_recalls_day1_global_habit_under_zero_lexical_overlap(monkeypatch, db_factory):
    monkeypatch.setattr(settings, "MEMORY_CONTEXT_SEGMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", False)
    monkeypatch.setattr(settings, "MEMORY_DECISION_MODE", "off")
    monkeypatch.setattr(settings, "MEMORY_CONTINUATION_ENABLED", False)

    factory, uid, cid = db_factory
    day1 = datetime(2026, 11, 1, 9, 0)
    day10 = datetime(2026, 11, 11, 10, 0)

    async with factory() as db:
        # Day-1 unlocked global style habit (created via auto-activation or confirmed memory)
        global_style = UserMemory(
            user_id=uid,
            memory_key="teaching_style_analogy",
            memory_value="讲解概念时先用生活类比建立直觉，再给 Mermaid 导图",
            category="style",
            confidence=0.85,
            status="active",
            review_status="confirmed",
            confirmed_by="auto",
            material_id=None,
            memory_type="semantic",
            is_locked=0,
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        # Chapter-ephemeral episodic style note MUST NOT be carried over in habits
        episodic_style = UserMemory(
            user_id=uid,
            memory_key="ch1_oneoff_style",
            memory_value="这一章临时先跳过例题",
            category="style",
            confidence=0.9,
            status="active",
            review_status="confirmed",
            confirmed_by="auto",
            material_id=None,
            memory_type="episodic",
            is_locked=0,
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        # Material-1-bound style note MUST NOT leak into Material 2 via habits
        material1_style = UserMemory(
            user_id=uid,
            memory_key="mat1_only_style",
            memory_value="资料1里多用化学实验案例",
            category="style",
            confidence=0.95,
            status="active",
            review_status="confirmed",
            confirmed_by="auto",
            material_id=1,
            memory_type="semantic",
            is_locked=0,
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        # Non-habit old weakness memory (zero overlap, >3 days old) should NOT leak into habits
        old_weakness = UserMemory(
            user_id=uid,
            memory_key="old_matrix_weakness",
            memory_value="特征值分解计算容易出错",
            category="weakness",
            confidence=0.9,
            status="active",
            review_status="confirmed",
            material_id=None,
            memory_type="semantic",
            is_locked=0,
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        db.add_all([global_style, episodic_style, material1_style, old_weakness])
        await db.commit()

        # Day 10 in Chapter 2 (material_ids=(2,)), zero lexical overlap with Day-1 style habit
        ch2_query = "反向传播里的链式求导怎么算"
        ch2_req = ContextRequest.from_query(ch2_query, now=day10, material_ids=(2,))
        selected, seg_diag = await select_memory_segments(db, uid, ch2_req)
        assert seg_diag["topic_hits"] == 0
        assert seg_diag["segments"]["habits"] == [f"memory:{global_style.id}"]
        assert f"memory:{episodic_style.id}" not in seg_diag["segments"]["habits"]
        assert f"memory:{material1_style.id}" not in seg_diag["segments"]["habits"]
        assert f"memory:{old_weakness.id}" not in seg_diag["segments"]["habits"]
        assert any(m["source"] == f"memory:{global_style.id}" and m["memory_segment"] == "habits" for m in selected)

        bundle = await build_personal_context(db, uid, ch2_query, request=ch2_req)
        assert bundle.diagnostics["sources"]["zero_hit"] is True
        by_source = {item.source: item for item in bundle.items}
        assert f"memory:{global_style.id}" in by_source
        assert by_source[f"memory:{global_style.id}"].content["memory_segment"] == "habits"
        assert by_source[f"memory:{global_style.id}"].priority == 88
        assert f"memory:{episodic_style.id}" not in by_source
        assert f"memory:{material1_style.id}" not in by_source
        assert f"memory:{old_weakness.id}" not in by_source


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["嗯", "好", "你好"])
async def test_chitchat_and_empty_queries_without_material_ids_do_not_leak_unpinned_habits(
    monkeypatch, db_factory, query
):
    monkeypatch.setattr(settings, "MEMORY_CONTEXT_SEGMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", False)
    monkeypatch.setattr(settings, "MEMORY_DECISION_MODE", "off")
    monkeypatch.setattr(settings, "MEMORY_CONTINUATION_ENABLED", False)

    factory, uid, _cid = db_factory
    day1 = datetime(2026, 11, 1, 9, 0)
    day10 = datetime(2026, 11, 11, 10, 0)

    async with factory() as db:
        pinned = UserMemory(
            user_id=uid,
            memory_key="pinned_goal_pref",
            memory_value="每周完成两章复习",
            category="preference",
            status="active",
            review_status="confirmed",
            is_locked=1,
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        unpinned_habit = UserMemory(
            user_id=uid,
            memory_key="unpinned_style",
            memory_value="讲解时先给生活类比再推导公式",
            category="style",
            status="active",
            review_status="confirmed",
            is_locked=0,
            material_id=None,
            memory_type="semantic",
            created_at=day1,
            updated_at=day1,
            last_seen_at=day1,
        )
        db.add_all([pinned, unpinned_habit])
        await db.commit()

        req = ContextRequest.from_query(query, now=day10)  # material_ids=()
        _, seg_diag = await select_memory_segments(db, uid, req)
        if query in ("嗯", "好"):
            assert seg_diag["segments"]["habits"] == []

        bundle = await build_personal_context(db, uid, query, request=req)
        assert bundle.diagnostics["sources"]["zero_hit"] is True
        assert {item.source for item in bundle.items} == {f"memory:{pinned.id}"}
        assert f"memory:{unpinned_habit.id}" not in {item.source for item in bundle.items}
        assert estimate_tokens(bundle.render()) - estimate_tokens(CONTEXT_INSTRUCTION) <= 450


@pytest.mark.asyncio
async def test_end_to_end_chapter1_auto_activated_style_transfers_to_chapter2(monkeypatch, db_factory):
    monkeypatch.setattr(settings, "MEMORY_CONTEXT_SEGMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", False)
    monkeypatch.setattr(settings, "MEMORY_DECISION_MODE", "off")
    monkeypatch.setattr(settings, "MEMORY_CONTINUATION_ENABLED", False)

    factory, uid, cid = db_factory
    async with factory() as db:
        msg = ChatMessage(
            conversation_id=cid,
            role="user",
            status="completed",
            content="以后讲解新算法请先画 Mermaid 流程图，再给简短伪代码，不要一上来就堆公式。",
        )
        db.add(msg)
        await db.flush()

        candidate = MemoryCandidate(
            key="algorithm_presentation_style",
            value="讲解新算法时偏好先画 Mermaid 流程图再给简短伪代码，不要一上来堆公式",
            category="style",
            kind="stated",
            scope="global",
            evidence_message_ids=[msg.id],
            evidence_text="以后讲解新算法请先画 Mermaid 流程图，再给简短伪代码，不要一上来就堆公式",
        )
        action = await _apply_memory_candidate(
            db,
            user_id=uid,
            conversation_id=cid,
            user_rows={msg.id: msg},
            assistant_id=None,
            candidate=candidate,
        )
        assert action == "auto_remembered"
        saved = await db.scalar(
            select(UserMemory).where(
                UserMemory.user_id == uid,
                UserMemory.memory_key == "algorithm_presentation_style",
            )
        )
        assert saved is not None and saved.review_status == "confirmed"
        # Simulate 10 days passing so `recent` (>3 days) cannot rescue it
        ten_days_ago = utc_now_db() - timedelta(days=10)
        saved.created_at = ten_days_ago
        saved.updated_at = ten_days_ago
        saved.last_seen_at = ten_days_ago
        await db.commit()

        # Chapter 2 query with zero lexical overlap and material_ids=(2,)
        ch2_now = utc_now_db() + timedelta(minutes=1)
        ch2_req = ContextRequest.from_query("动态规划的状态转移方程怎么写", now=ch2_now, material_ids=(2,))
        bundle = await build_personal_context(db, uid, ch2_req.query, request=ch2_req)
        assert bundle.diagnostics["sources"]["memory"]["topic_hits"] == 0
        assert bundle.diagnostics["sources"]["zero_hit"] is True
        assert bundle.diagnostics["sources"]["memory"]["segments"]["habits"] == [f"memory:{saved.id}"]
        assert any(
            item.source == f"memory:{saved.id}" and item.content.get("memory_segment") == "habits"
            for item in bundle.items
        )


@pytest.mark.asyncio
async def test_habits_segment_respects_cap_ordering_and_does_not_duplicate_pinned(monkeypatch, db_factory):
    monkeypatch.setattr(settings, "MEMORY_CONTEXT_SEGMENTS_ENABLED", True)
    monkeypatch.setattr(settings, "MEMORY_SEMANTIC_ENABLED", False)
    monkeypatch.setattr(settings, "MEMORY_DECISION_MODE", "off")
    monkeypatch.setattr(settings, "MEMORY_CONTINUATION_ENABLED", False)

    factory, uid, _cid = db_factory
    day1 = datetime(2026, 11, 1, 9, 0)
    day10 = datetime(2026, 11, 11, 10, 0)

    async with factory() as db:
        pinned_style = UserMemory(
            user_id=uid, memory_key="pinned_style", memory_value="置顶先看案例",
            category="style", confidence=0.99, status="active", review_status="confirmed",
            is_locked=1, material_id=None, memory_type="semantic",
            created_at=day1, updated_at=day1, last_seen_at=day1,
        )
        h_high = UserMemory(
            user_id=uid, memory_key="h_high", memory_value="高置信度画图",
            category="style", confidence=0.95, status="active", review_status="confirmed",
            is_locked=0, material_id=None, memory_type="semantic",
            created_at=day1, updated_at=day1, last_seen_at=day1,
        )
        h_mid_newer = UserMemory(
            user_id=uid, memory_key="h_mid_newer", memory_value="中置信度较新表格对比",
            category="habit", confidence=0.80, status="active", review_status="confirmed",
            is_locked=0, material_id=None, memory_type="semantic",
            created_at=day1, updated_at=day1, last_seen_at=day1 + timedelta(hours=5),
        )
        h_mid_older = UserMemory(
            user_id=uid, memory_key="h_mid_older", memory_value="中置信度较旧要点列表",
            category="preference", confidence=0.80, status="active", review_status="confirmed",
            is_locked=0, material_id=None, memory_type="semantic",
            created_at=day1, updated_at=day1, last_seen_at=day1,
        )
        h_low = UserMemory(
            user_id=uid, memory_key="h_low", memory_value="低置信度补充偏好",
            category="style", confidence=0.50, status="active", review_status="confirmed",
            is_locked=0, material_id=None, memory_type="semantic",
            created_at=day1, updated_at=day1, last_seen_at=day1,
        )
        db.add_all([pinned_style, h_high, h_mid_newer, h_mid_older, h_low])
        await db.commit()

        req = ContextRequest.from_query("反向传播梯度更新", now=day10, material_ids=(3,))
        _, diag = await select_memory_segments(db, uid, req)
        assert diag["segments"]["pinned"] == [f"memory:{pinned_style.id}"]
        assert diag["segments"]["habits"] == [
            f"memory:{h_high.id}",
            f"memory:{h_mid_newer.id}",
            f"memory:{h_mid_older.id}",
        ]
        assert f"memory:{pinned_style.id}" not in diag["segments"]["habits"]
        assert f"memory:{h_low.id}" not in diag["segments"]["habits"]
