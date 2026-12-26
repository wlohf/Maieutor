"""End-to-end tests for Maieutor 3-Stage Silent Distillation:
Stage 1: Learner DNA silent distillation, min-turn guard, anti-spoiler independent mode,
         user edit + lossless revert, and portable SKILL.md export.
Stage 2: MaterialDistillation migration/model, conclusion-overreach guard ("至少" vs "恰好"),
         lazy PDF V2 sync fix, chapter lazy distillation, book skeleton synthesis,
         and shared chapter_lesson + chapter_quiz_service consumer.
Stage 3: Full headerless 21-item exam splitting (no 1,200-char truncation),
         cross-paper playbook distillation, and strict no-official-key auto-grading guard.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.config import settings
from app.database import Base, _configure_sqlite_connection
from app.models.agent import AgentJob
from app.models.chat import ChatConversation, ChatMessage
from app.models.knowledge import KnowledgeSourceRevision, KnowledgeUnit
from app.models.material import Chapter, Material
from app.models.material_distillation import MaterialDistillation
from app.models.memory import UserMemory
from app.models.question import Question
from app.models.user import User
from app.schemas.knowledge_extraction import KnowledgeExtractionResult
from app.services.chapter_quiz_service import get_sibling_exam_reference
from app.services.exam_distillation_service import (
    run_exam_distillation,
    split_exam_items,
)
from app.services.knowledge_extraction_service import ground_extraction_result
from app.services.knowledge_source_service import register_material_source
from app.services.learner_dna_distillation_service import (
    build_learner_dna_prompt_block,
    export_learner_dna_skill_md,
    get_learner_dna,
    render_learner_dna_prompt,
    revert_learner_dna,
    run_learner_dna_distillation,
    update_learner_dna,
)
from app.services.material_distillation_service import (
    content_hash,
    export_material_distillation_skill_md,
    get_verified_book_distillation,
    get_verified_chapter_distillation,
    has_conclusion_overreach,
    queue_book_background_chapters,
    queue_chapter_distillation,
    run_book_distillation,
    run_chapter_distillation,
    verify_chapter_distillation,
)
from app.services.material_service import MaterialService
from app.utils.utc import utc_now_db

from tests.test_chapter_prep import env  # noqa: F401 - pytest fixture

NOW = datetime(2026, 12, 20, 10, 0, 0)


class _StubChatProvider:
    def __init__(self, reply_obj: dict) -> None:
        self.model = "stub-distill-model"
        self._reply_obj = reply_obj
        self.calls: list[dict] = []

    async def chat(self, messages, system_prompt=None, temperature=None, max_tokens=None):
        self.calls.append({"messages": messages, "system_prompt": system_prompt, "max_tokens": max_tokens})
        return json.dumps(self._reply_obj, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Stage 1: Learner DNA Silent Distillation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stage1_learner_dna_threshold_distill_antispoyer_revert_and_export(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dna.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with sessions.begin() as db:
            user = User(id=1, username="alice", email="alice@test.invalid", hashed_password="x")
            db.add(user)
            await db.flush()
            conv = ChatConversation(id=1, user_id=1, title="Study")
            db.add(conv)
            await db.flush()
            # Only 3 turns -> below threshold (MIN_SUBSTANTIVE_USER_TURNS = 8), must abstain!
            for i in range(3):
                db.add(ChatMessage(
                    conversation_id=1, role="user", status="completed",
                    content=f"这是第 {i + 1} 轮比较完整的学习提问内容",
                    created_at=NOW - timedelta(minutes=20 - i),
                ))

        provider = _StubChatProvider({
            "absorption_style": "先给生活类比和反例建立直觉，再进入数学推导。",
            "voice_and_boundaries": {
                "preferred_tone": "精炼直接，先讲结论再展开",
                "avoid": ["堆砌术语", "空洞鼓励"],
                "visual_preference": "碰到函数先给一个小示意图帮助理解",
            },
            "recurring_blind_spots": [
                {"pattern": "容易漏查闭区间连续性前提", "evidence_count": 3, "scope": "微积分"}
            ],
            "study_rhythm": "晚间 20:00-22:00 适合 35 分钟长专注块",
            "calibration_shots": [
                {"good_example": "用现金流方向举例区分资产与负债后秒懂", "bad_example": "先列三段会计定义"}
            ],
            "honest_limits": ["仅覆盖近期已记录学科，不代表未学领域水平"],
        })

        # Sparse turns -> silently skipped with 0 model calls
        res_sparse = await run_learner_dna_distillation(sessions, 1, now=NOW, provider_override=provider)
        assert res_sparse["status"] == "skipped"
        assert res_sparse["reason"] == "insufficient_turns"
        assert len(provider.calls) == 0

        # Add 6 more substantive turns + a style memory -> crosses threshold
        async with sessions.begin() as db:
            for i in range(6):
                db.add(ChatMessage(
                    conversation_id=1, role="user", status="completed",
                    content=f"请先举一个生活中的直观类比再解释第 {i + 4} 个概念",
                    created_at=NOW - timedelta(minutes=10 - i),
                ))
            db.add(UserMemory(
                user_id=1, memory_key="style_pref", memory_value="喜欢先看图和类比，讨厌长篇套话",
                category="style", review_status="staged", status="active",
            ))

        res_ok = await run_learner_dna_distillation(sessions, 1, now=NOW, provider_override=provider)
        assert res_ok["status"] == "completed"
        assert res_ok["version"] == 1
        assert len(provider.calls) == 1

        # Verify prompt rendering: normal includes visual preference & shots; independent strips both!
        async with sessions() as db:
            dna_info = await get_learner_dna(db, 1)
            assert dna_info is not None
            normal_prompt = await build_learner_dna_prompt_block(db, 1, independent=False)
            independent_prompt = await build_learner_dna_prompt_block(db, 1, independent=True)
            assert "碰到函数先给一个小示意图" in normal_prompt
            assert "用现金流方向举例" in normal_prompt
            assert "不做死字数限制" in normal_prompt
            assert "拆成一段一段来学" in normal_prompt
            assert "碰到函数先给一个小示意图" not in independent_prompt
            assert "用现金流方向举例" not in independent_prompt
            assert "不提前泄露核心术语" in independent_prompt
            assert "精炼直接" in independent_prompt  # Non-spoiler tone preserved

            # Export portable SKILL.md
            skill_md = export_learner_dna_skill_md(dna_info["dna"], label="alice-learning-dna")
            assert "name: alice-learning-dna" in skill_md
            assert "诚实边界" in skill_md

        # User edit + lossless revert
        async with sessions.begin() as db:
            edited = await update_learner_dna(db, 1, {"absorption_style": "更喜欢先看反例再看定理"})
            assert edited["dna"]["absorption_style"] == "更喜欢先看反例再看定理"
            assert edited["can_revert"] is True
        async with sessions.begin() as db:
            reverted = await revert_learner_dna(db, 1)
            assert reverted is not None
            assert "先给生活类比" in reverted["dna"]["absorption_style"]
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Stage 2: Conclusion Overreach Guard, Chapter & Book Distillation, Lazy PDF Sync
# ---------------------------------------------------------------------------


def test_stage2_conclusion_overreach_guard_blocks_overclaim_but_allows_questions():
    quote = "若函数在闭区间上连续，且两端函数值异号，开区间内至少有一个零点。"
    assert not has_conclusion_overreach(quote, "开区间内至少有一个零点")
    assert has_conclusion_overreach(quote, "开区间内恰好有一个零点")
    assert has_conclusion_overreach(quote, "说明为什么开区间内恰好有一个零点")
    assert not has_conclusion_overreach(quote, "为什么不能推出开区间内恰好有一个零点？")
    assert not has_conclusion_overreach(quote, "仅凭这两个条件无法断言零点唯一")

    # Verify knowledge_extraction_service.ground_extraction_result shares the same guard!
    ok_res = ground_extraction_result(
        quote,
        KnowledgeExtractionResult.model_validate({
            "claims": [{
                "local_id": "c1",
                "statement": "若函数在闭区间上连续，且两端函数值异号，开区间内至少有一个零点。",
                "claim_kind": "principle",
                "evidence": [{"quote": quote}],
                "confidence": 0.9,
            }]
        }),
    )
    assert len(ok_res.claims) == 1

    bad_res = ground_extraction_result(
        quote,
        KnowledgeExtractionResult.model_validate({
            "claims": [{
                "local_id": "c2",
                "statement": "若函数在闭区间上连续，且两端函数值异号，开区间内恰好有一个零点。",
                "claim_kind": "principle",
                "evidence": [{"quote": quote}],
                "confidence": 0.9,
            }]
        }),
    )
    assert len(bad_res.claims) == 0


@pytest.mark.asyncio
async def test_stage2_chapter_and_book_distillation_and_shared_lookup(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ch_distill.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        ch1_text = (
            "零点存在性定理：若函数在闭区间 [a,b] 上连续，且两端函数值异号，开区间 (a,b) 内至少有一个零点。"
            "注意，若缺少连续性前提，分段跳跃函数即使两端异号也可能没有零点。"
        )
        ch2_text = (
            "介值定理：连续函数在闭区间上能够取到端点函数值之间的任意实数。"
            "该结论同样要求整个闭区间连续，不能由离散点推得。"
        )
        ch3_text = (
            "单调性与零点唯一性：若函数在区间上严格单调且存在零点，则该零点在区间内是唯一的。"
            "单调性补充了零点存在性定理无法单独保证的唯一性。"
        )
        async with sessions.begin() as db:
            db.add(User(id=1, username="bob", email="bob@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="高等数学/微积分讲义", content=ch1_text, file_type="md"))
            await db.flush()
            db.add_all([
                Chapter(id=1, material_id=1, title="第一章 零点定理", order_index=1, content=ch1_text, page_start=1),
                Chapter(id=2, material_id=1, title="第二章 介值定理", order_index=2, content=ch2_text, page_start=5),
                Chapter(id=3, material_id=1, title="第三章 单调与唯一性", order_index=3, content=ch3_text, page_start=9),
            ])

        # Provider returns 1 valid concept + 1 overreaching concept ("恰好有一个零点") -> overreach filtered out!
        p1 = _StubChatProvider({
            "summary_index": "零点存在性定理要求闭区间连续与端点异号，仅保证存在不保证唯一。",
            "concepts": [
                {
                    "title": "零点存在性定理",
                    "quote": "若函数在闭区间 [a,b] 上连续，且两端函数值异号，开区间 (a,b) 内至少有一个零点。",
                    "requires": ["闭区间连续", "两端函数值异号"],
                    "supports": "开区间内至少有一个零点",
                    "does_not_establish": ["零点唯一", "不连续时一定无零点"],
                    "counterexample": {"text": "f(x)=x^3-x 在 [-2,2] 有 3 个零点", "origin": "model_derived"},
                    "probe": "仅知道 f(-1)=-2 且 f(1)=3 能否直接用零点定理？",
                    "rubric": "必须指出缺少闭区间连续性前提",
                },
                {
                    "title": "错误过度推断样例",
                    "quote": "若函数在闭区间 [a,b] 上连续，且两端函数值异号，开区间 (a,b) 内至少有一个零点。",
                    "requires": ["闭区间连续"],
                    "supports": "开区间内恰好有一个零点",
                    "does_not_establish": [],
                },
            ],
        })
        r1 = await run_chapter_distillation(sessions, 1, 1, 1, now=NOW, provider_override=p1)
        assert r1["status"] == "completed"
        assert r1["verified_status"] == "auto_verified"
        assert r1["concepts"] == 1  # Overreaching claim dropped!

        # Verify shared lookup honors source_hash strictly
        async with sessions() as db:
            found = await get_verified_chapter_distillation(db, 1, 1, expected_source_hash=content_hash(ch1_text))
            assert found is not None
            assert found["concepts"][0]["title"] == "零点存在性定理"
            stale = await get_verified_chapter_distillation(db, 1, 1, expected_source_hash="stale-hash")
            assert stale is None

        # Distill chapters 2 & 3 -> auto-enqueues book distillation!
        p2 = _StubChatProvider({
            "summary_index": "介值定理保证连续函数覆盖两端之间的全部取值。",
            "concepts": [{
                "title": "介值定理",
                "quote": "连续函数在闭区间上能够取到端点函数值之间的任意实数。",
                "requires": ["闭区间连续"],
                "supports": "取到端点间任意实数",
                "does_not_establish": ["离散函数成立"],
            }],
        })
        p3 = _StubChatProvider({
            "summary_index": "严格单调性将零点存在性加强为零点唯一性。",
            "concepts": [{
                "title": "零点唯一性",
                "quote": "若函数在区间上严格单调且存在零点，则该零点在区间内是唯一的。",
                "requires": ["严格单调", "存在零点"],
                "supports": "零点唯一",
                "does_not_establish": ["单调本身保证存在零点"],
            }],
        })
        assert (await run_chapter_distillation(sessions, 1, 1, 2, now=NOW, provider_override=p2))["status"] == "completed"
        assert (await run_chapter_distillation(sessions, 1, 1, 3, now=NOW, provider_override=p3))["status"] == "completed"

        async with sessions() as db:
            book_job = await db.scalar(select(AgentJob).where(AgentJob.task == "distill_book"))
            assert book_job is not None

        p_book = _StubChatProvider({
            "summary_index": "全书以连续性为主线，区分存在性结论与单调性带来的唯一性结论。",
            "mental_models": [{
                "name": "存在性与唯一性分离模型",
                "mechanism": "先查连续与符号判存在，再查单调判唯一",
                "when_to_use": "判断方程根个数时",
                "pitfalls": ["把至少一个误当成恰好一个"],
            }],
            "concept_chain": ["闭区间连续", "零点存在性", "严格单调", "零点唯一性"],
            "honest_limits": ["仅覆盖前三章连续与零点内容"],
        })
        r_book = await run_book_distillation(sessions, 1, 1, now=NOW, provider_override=p_book)
        assert r_book["status"] == "completed"

        async with sessions() as db:
            book = await get_verified_book_distillation(db, 1, 1)
            assert book is not None
            md = export_material_distillation_skill_md("微积分讲义", book_distill=book, chapter_distills=[found])
            assert "存在性与唯一性分离模型" in md
            assert "不可过度推断" in md
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stage2_lazy_pdf_completion_syncs_v2_knowledge_and_queues_distillation(env, monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_V2_ENABLED", True)
    monkeypatch.setattr(settings, "KNOWLEDGE_LLM_EXTRACTION_ENABLED", False)

    async with env.factory.begin() as db:
        rev1 = await register_material_source(db, user_id=env.uid, material_id=env.mid)
        rev1_id = rev1.id

    # Hydrate all lazy chapters via real MaterialService.ensure_chapter_content
    for ch_id in env.chapters:
        async with env.factory() as db:
            await MaterialService(db).ensure_chapter_content(env.mid, ch_id, user_id=env.uid)

    # V2 knowledge revision must now have advanced automatically and contain chapter 3's unique text!
    async with env.factory() as db:
        current_rev = await db.scalar(
            select(KnowledgeSourceRevision).where(KnowledgeSourceRevision.status == "current")
        )
        assert current_rev is not None
        assert current_rev.id != rev1_id
        units = list((await db.scalars(
            select(KnowledgeUnit).where(KnowledgeUnit.source_revision_id == current_rev.id)
        )).all())
        assert any("uniquechapter3" in (u.text or "") for u in units)

        # Silent chapter distillation jobs should also be enqueued automatically
        distill_jobs = list((await db.scalars(
            select(AgentJob).where(AgentJob.agent == "chapter_distill", AgentJob.status == "pending")
        )).all())
        assert len(distill_jobs) >= 1


# ---------------------------------------------------------------------------
# Stage 3: Full Exam Item Splitting, Relevance Retrieval & Playbook Distillation
# ---------------------------------------------------------------------------


def test_stage3_exam_splitter_handles_21_headerless_items_without_truncation():
    # Exact scenario from ME-蒸馏样例与验证.md Section 5: 20 derivative items + Q21 zero-theorem item, NO "习题" heading!
    lines = [
        f"{i}. 求复合多项式函数 f(x) = x^{i + 1} + {i}x^2 - 3x + 1 在 x=1 处的一阶导数值、二阶导数值并写出完整求导步骤？"
        for i in range(1, 21)
    ]
    q21 = "21. 函数 f 在 [-1,1] 上有定义，f(-1)=-2，f(1)=3。仅凭这些条件，能否用零点定理断定区间内有零点？请说明理由。"
    paper = "\n".join(lines + [q21])
    assert len(paper) > 1200  # Exceeds old 1,200-char truncation cap!

    items = split_exam_items(paper)
    assert len(items) == 21
    assert items[-1].item_no == "21"
    assert "零点定理" in items[-1].stem
    assert items[-1].answer_origin == "none"
    assert items[-1].needs_review is True  # Blank exam without answer key -> needs_review!


@pytest.mark.asyncio
async def test_stage3_sibling_exam_retrieval_finds_q21_and_respects_no_key_grading_guard(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'exam.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Build a 21-item exam where Q21 is at the very end (>1200 chars), plus a second exam with official answers
        filler = "\n".join(
            f"{i}. 求函数 f(x) = x^{i + 1} + {i}x 在 x=1 处的导数值与切线方程？"
            for i in range(1, 21)
        )
        blank_exam_text = (
            filler
            + "\n21. 函数 f 在 [-1,1] 上有定义，f(-1)=-2，f(1)=3。仅凭这些条件，能否用零点定理断定区间内有零点？"
        )
        keyed_exam_text = (
            "[P.1]\n"
            "1. 下列哪个条件是零点存在性定理的必需前提？\n"
            "A. 闭区间连续且两端异号\n"
            "B. 仅端点异号\n"
            "2. 如图所示曲线在 [-1,1] 上有几个零点？\n"
            "参考答案\n"
            "1. A\n"
            "2. 3\n"
        )
        async with sessions.begin() as db:
            db.add(User(id=1, username="examu", email="examu@test.invalid", hashed_password="x"))
            await db.flush()
            db.add_all([
                Material(id=1, user_id=1, title="高数/教材.md", content="零点定理要求闭区间连续。", doc_role="textbook"),
                Material(id=2, user_id=1, title="高数/2025期末试卷.md", content=blank_exam_text, doc_role="exam", doc_role_source="manual"),
                Material(id=3, user_id=1, title="高数/2024真题含答案.md", content=keyed_exam_text, doc_role="exam", doc_role_source="manual"),
            ])
            await db.flush()
            db.add_all([
                Chapter(id=10, material_id=2, title="空白卷", order_index=1, content=blank_exam_text),
                Chapter(id=11, material_id=3, title="真题卷", order_index=1, content=keyed_exam_text),
            ])

        # Relevance-based sibling retrieval MUST find Q21 even though it's past char 1,200!
        async with sessions() as db:
            ref = await get_sibling_exam_reference(
                db, 1, 1, max_chars=2400, query_text="零点定理 闭区间连续 端点异号",
            )
            assert ref is not None
            assert "零点定理" in ref["excerpt"]
            assert "21." in ref["excerpt"]

        # Distill blank exam -> 0 questions banked into auto-graded Question table!
        p_exam = _StubChatProvider({
            "summary_index": "本卷重点考查求导运算与零点定理前提辨析。",
            "high_freq_topics": [{"topic": "零点存在性前提", "item_nos": ["21"]}],
            "if_then_heuristics": [{
                "trigger": "题干只给区间定义和端点异号问能否用零点定理",
                "strategy": "先核对是否给出闭区间连续性条件",
                "boundary": "缺少连续性时不能用定理，但也不能断言无根",
            }],
            "examiner_traps": ["省略闭区间连续性诱导误用零点定理"],
            "counterfactual_variants": ["把连续曲线换成离散跳跃函数，端点异号但无零点"],
            "item_analyses": [{
                "item_no": "21", "target_concept": "零点存在性定理",
                "given": ["有定义", "端点异号"], "missing": ["闭区间连续"], "trap": "默认连续",
            }],
        })
        r_blank = await run_exam_distillation(sessions, 1, 2, now=NOW, provider_override=p_exam)
        assert r_blank["status"] == "completed"
        assert r_blank["split_items"] == 21
        assert r_blank["banked_questions"] == 0  # Blank exam MUST NOT bank auto-graded keys!

        # Distill keyed exam -> item 1 (clean official key) banked; item 2 ("如图" missing visual) held out!
        r_keyed = await run_exam_distillation(sessions, 1, 3, now=NOW, provider_override=p_exam)
        assert r_keyed["status"] == "completed"
        assert r_keyed["banked_questions"] == 1  # Only item 1; item 2 held out due to "如图"!

        async with sessions() as db:
            banked = list((await db.scalars(select(Question).where(Question.user_id == 1))).all())
            assert len(banked) == 1
            assert banked[0].answer == "A"
            assert "P.1" in (banked[0].explanation or "")
    finally:
        await engine.dispose()


def test_migration_20261220_110_upgrade_downgrade_idempotent(tmp_path):
    """Verify Alembic migration 20261220_110 upgrades, re-runs idempotently, and downgrades cleanly."""
    import importlib.util
    from pathlib import Path
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic" / "versions" / "20261220_110_material_distillations.py"
    )
    spec = importlib.util.spec_from_file_location("mig_110", mig_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    eng = sa.create_engine(f"sqlite:///{tmp_path / 'mig110.db'}")
    try:
        with eng.begin() as conn:
            conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE materials (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE chapters (id INTEGER PRIMARY KEY)"))
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()
                mod.upgrade()  # idempotent
            tables = set(sa.inspect(conn).get_table_names())
            assert "material_distillations" in tables
            with Operations.context(ctx):
                mod.downgrade()
                mod.downgrade()  # idempotent
            tables_after = set(sa.inspect(conn).get_table_names())
            assert "material_distillations" not in tables_after
    finally:
        eng.dispose()


@pytest.mark.asyncio
async def test_stage2_priority_first_and_background_book_sweep(tmp_path):
    """Opening Chapter 3 promotes it to priority=0 ahead of background full-book sweep chapters."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'prio_sweep.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            db.add(User(id=1, username="prio", email="prio@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="教材.pdf", file_type="pdf", content="preview"))
            await db.flush()
            for idx in range(1, 5):
                db.add(Chapter(
                    id=idx, material_id=1, title=f"第{idx}章", order_index=idx,
                    page_start=(idx - 1) * 10 + 1, page_end=idx * 10,
                    content=f"这是第 {idx} 章足够长的正文内容，包含核心定义、定理前提、推理边界与反例示例。" * 2,
                    content_status="ready",
                ))
            await db.flush()
            # 1) Background sweep queues all 4 chapters at priority=1 (delayed)
            queued = await queue_book_background_chapters(db, 1, 1, now=NOW)
            assert queued == 4
            # 2) Learner jumps straight to Chapter 3 -> promoted immediately to priority=0 (scheduled_for=NOW)
            promoted = await queue_chapter_distillation(db, 1, 1, 3, priority=0, now=NOW)
            assert promoted is True

        async with sessions() as db:
            jobs = list((await db.scalars(
                select(AgentJob)
                .where(AgentJob.agent == "chapter_distill", AgentJob.status == "pending")
                .order_by(AgentJob.scheduled_for.asc(), AgentJob.created_at.asc())
            )).all())
            assert len(jobs) == 4
            assert jobs[0].payload["chapter_id"] == 3
            assert jobs[0].payload["priority"] == 0
            assert jobs[0].scheduled_for == NOW
            assert jobs[1].scheduled_for > NOW
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stage2_progress_tracking_book_and_chapters_and_retry(tmp_path):
    """Book-level & chapter-level progress tracks queued/running/completed/scanned and retries cleanly."""
    from app.services.material_distillation_service import (
        get_material_distillation_progress,
        run_book_distillation,
    )

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'progress_track.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            db.add(User(id=1, username="prog", email="prog@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="高等数学.pdf", file_type="pdf", content="preview"))
            await db.flush()
            for idx in range(1, 4):
                db.add(Chapter(
                    id=idx, material_id=1, title=f"第{idx}章 零点与连续", order_index=idx,
                    page_start=(idx - 1) * 10 + 1, page_end=idx * 10,
                    content=(
                        f"第{idx}章：若函数在闭区间上连续，且两端函数值异号，则在开区间内至少有一个零点。"
                        "该定理只保证存在性，不能单独断言唯一性。"
                    ),
                    content_status="ready",
                ))
            db.add(Chapter(
                id=4, material_id=1, title="第4章 扫描附录", order_index=4,
                page_start=31, page_end=40, content="", content_status="scanned",
            ))
            await db.flush()

            # 1) Initial idle snapshot (scanned chapter counted separately, not blocking completion)
            p0 = await get_material_distillation_progress(db, 1, 1)
            assert p0["is_active"] is False
            assert p0["book"]["total_chapters"] == 3
            assert p0["book"]["scanned_chapters"] == 1
            assert p0["book"]["percent"] == 0
            assert p0["book"]["status"] == "idle"
            assert p0["chapters_by_id"]["4"]["status"] == "scanned"
            assert p0["chapters_by_id"]["1"]["status"] == "idle"

            # 2) Queue Chapter 1 at Priority 0 and Chapters 2, 3 at Priority 1
            assert await queue_chapter_distillation(db, 1, 1, 1, priority=0, now=NOW) is True
            assert await queue_book_background_chapters(db, 1, 1, exclude_chapter_ids=(1,), now=NOW) == 2

            p1 = await get_material_distillation_progress(db, 1, 1)
            assert p1["is_active"] is True
            assert p1["book"]["status"] == "queued"
            assert p1["chapters_by_id"]["1"]["status"] == "queued_priority"
            assert p1["chapters_by_id"]["1"]["percent"] == 25
            assert p1["chapters_by_id"]["2"]["status"] == "queued"
            assert p1["chapters_by_id"]["2"]["can_trigger"] is True

            # 3) Simulate Chapter 2 failing and verify force_retry reuses same run_key with zero IntegrityError
            j2 = await db.scalar(
                select(AgentJob).where(AgentJob.user_id == 1, AgentJob.run_key.like("chdistill:1:2:%"))
            )
            assert j2 is not None
            j2.status = "failed"
            await db.flush()
            pf = await get_material_distillation_progress(db, 1, 1)
            assert pf["chapters_by_id"]["2"]["status"] == "failed"
            assert await queue_chapter_distillation(db, 1, 1, 2, priority=0, force_retry=True, now=NOW) is True

        # 4) Run all 3 chapters + book synthesis with a stub provider and verify 100% completion
        fake_ch_payload = {
            "summary_index": "闭区间连续且两端异号推出至少存在一个零点，不能推出唯一零点。",
            "concepts": [{
                "title": "零点存在定理",
                "quote": "若函数在闭区间上连续，且两端函数值异号，则在开区间内至少有一个零点。",
                "requires": ["闭区间上连续", "两端函数值异号"],
                "supports": "开区间内至少存在一个零点",
                "does_not_establish": ["不能断言零点恰好只有一个"],
                "counterexample": {"text": "f(x)=x^3-x 在 [-2,2] 有三个零点", "origin": "model_derived"},
                "probe": "连续且异号能否保证只有一个零点？",
                "rubric": "能指出仅保证存在而不保证唯一",
            }],
        }
        fake_book_payload = {
            "summary_index": "全书围绕连续性、极限存在性与反例辨析展开。",
            "mental_models": [{"name": "存在性 vs 唯一性", "mechanism": "存在定理不自动给唯一性", "when_to_use": "判断零点个数", "pitfalls": ["把至少当成恰好"]}],
            "concept_chain": ["连续 -> 零点存在 -> 单调性补充唯一性"],
            "honest_limits": ["仅覆盖文本章节"],
        }

        for cid in (1, 2, 3):
            res = await run_chapter_distillation(
                sessions, 1, 1, cid,
                now=NOW,
                provider_override=_StubChatProvider(fake_ch_payload),
                force=True,
            )
            assert res["status"] == "completed"
        book_res = await run_book_distillation(
            sessions, 1, 1,
            now=NOW,
            provider_override=_StubChatProvider(fake_book_payload),
            force=True,
        )
        assert book_res["status"] == "completed"

        async with sessions() as db:
            p_done = await get_material_distillation_progress(db, 1, 1)
            assert p_done["book"]["distilled_chapters"] == 3
            assert p_done["book"]["total_chapters"] == 3
            assert p_done["book"]["book_synthesis_status"] == "ready"
            assert p_done["book"]["percent"] == 100
            assert p_done["book"]["status"] == "completed"
            assert p_done["chapters_by_id"]["1"]["status"] == "completed"
            assert p_done["chapters_by_id"]["1"]["percent"] == 100
            assert p_done["chapters_by_id"]["1"]["concepts_count"] == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_system_wide_dynamic_wiring_tool_index_independent_and_note_hints(tmp_path, monkeypatch):
    """Verify read_distilled_knowledge tool, progressive index hint, independent anti-spoiler, and note diagnosis hints."""
    import app.database as dbmod
    from app.services.material_distillation_service import (
        build_distilled_knowledge_index_hint,
        execute_read_distilled_knowledge_tool,
        format_chapter_distillation_for_prompt,
        get_note_diagnosis_distillation_hints,
        run_book_distillation,
    )
    from app.services.tool_registry import COACH_READ_TOOLS, build_progressive_tool_surface

    # 1) Tool registration & contextual promotion
    assert "read_distilled_knowledge" in COACH_READ_TOOLS
    surface = build_progressive_tool_surface(
        COACH_READ_TOOLS,
        message="帮我串一下《深入理解agent》整本书的核心心智模型和命题套路",
    )
    assert "read_distilled_knowledge" in surface.initial_tools

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'wiring_test.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "async_session_maker", sessions)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            db.add(User(id=1, username="owner", email="owner@test.invalid", hashed_password="x"))
            db.add(User(id=2, username="other", email="other@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=10, user_id=1, title="高等数学.pdf", file_type="pdf", content="zero theorem"))
            db.add(Material(id=11, user_id=1, title="期中真题.md", file_type="md", doc_role="exam", content="1. 测试题"))
            await db.flush()
            for cid in (1, 2, 3):
                db.add(Chapter(
                    id=cid, material_id=10, title=f"第{cid}章 零点定理", order_index=cid,
                    content="若函数在闭区间上连续，且两端函数值异号，则在开区间内至少有一个零点。仅凭此无法断言唯一。",
                    content_status="ready",
                ))
            await db.flush()

            # Empty index before distillation
            assert await build_distilled_knowledge_index_hint(db, 1) == ""

        fake_ch = {
            "summary_index": "零点定理保证存在性，不能推出唯一性。",
            "concepts": [{
                "title": "零点存在定理",
                "quote": "若函数在闭区间上连续，且两端函数值异号，则在开区间内至少有一个零点。",
                "requires": ["闭区间上连续", "两端函数值异号"],
                "supports": "开区间内至少有一个零点",
                "does_not_establish": ["不能断言零点恰好只有一个"],
                "counterexample": {"text": "f(x)=x^3-x 在 [-2,2] 有三个零点", "origin": "model_derived"},
                "probe": "连续且异号能保证唯一零点吗？",
                "rubric": "能明确区分存在与唯一",
            }],
        }
        fake_book = {
            "summary_index": "全书主线强调定理适用前提与反例辨析。",
            "mental_models": [{"name": "存在性 vs 唯一性", "mechanism": "存在不蕴含唯一", "when_to_use": "判零点个数", "pitfalls": ["把至少当恰好"]}],
            "concept_chain": ["连续 -> 零点存在 -> 单调性补充唯一性"],
            "honest_limits": ["未覆盖多元函数情形"],
        }
        for cid in (1, 2, 3):
            await run_chapter_distillation(sessions, 1, 10, cid, now=NOW, provider_override=_StubChatProvider(fake_ch), force=True)
        await run_book_distillation(sessions, 1, 10, now=NOW, provider_override=_StubChatProvider(fake_book), force=True)

        async with sessions() as db:
            # 2) Progressive-disclosure index hint now surfaces the distilled book
            hint = await build_distilled_knowledge_index_hint(db, 1)
            assert "高等数学.pdf" in hint
            assert "read_distilled_knowledge" in hint

            # 3) Anti-spoiler formatting strips counterexample & probe in independent mode
            ch_d = await get_verified_chapter_distillation(db, 1, 1)
            normal_fmt = format_chapter_distillation_for_prompt(ch_d, independent=False)
            indep_fmt = format_chapter_distillation_for_prompt(ch_d, independent=True)
            assert "反例(" in normal_fmt and "辨析追问" in normal_fmt
            assert "反例(" not in indep_fmt and "辨析追问" not in indep_fmt
            assert "不可推出" in indep_fmt and "掌握判定要点" in indep_fmt

            # 4) Note diagnosis hints surface prerequisites & non-overclaim boundaries
            note_hints = await get_note_diagnosis_distillation_hints(
                db, 1, 10, "我的笔记：函数闭区间连续且两端异号，所以区间内恰好有唯一一个零点。"
            )
            assert "不可过度推断" in note_hints and "零点存在定理" in note_hints

        # 5) Coach dynamic read tool works across index / book / chapter and enforces strict owner isolation
        idx_res = await execute_read_distilled_knowledge_tool(1, {"scope": "index"})
        assert idx_res["status"] == "ok" and len(idx_res["materials"]) == 1
        assert idx_res["materials"][0]["has_book_skeleton"] is True

        book_res = await execute_read_distilled_knowledge_tool(1, {"scope": "book", "query": "高等数学"})
        assert book_res["status"] == "ok"
        assert len(book_res["mental_models"]) == 1
        assert len(book_res["concept_chain"]) == 1

        ch_res = await execute_read_distilled_knowledge_tool(1, {"scope": "chapter", "query": "零点定理"})
        assert ch_res["status"] == "ok" and ch_res["concepts"][0]["counterexample"] is not None

        ch_indep = await execute_read_distilled_knowledge_tool(1, {"scope": "chapter", "chapter_id": 1}, independent=True)
        assert ch_indep["status"] == "ok" and "counterexample" not in ch_indep["concepts"][0]

        # Cross-user isolation check
        other_book = await execute_read_distilled_knowledge_tool(2, {"scope": "book", "material_id": 10})
        assert other_book["status"] == "not_found"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_p0_single_document_and_p2_folder_cross_doc_distillation(tmp_path, monkeypatch):
    """Verify zero-chapter single-document distillation, Anki topic boundaries, and folder cross-doc Reduce."""
    import app.database as dbmod
    from app.services.folder_distillation_service import (
        export_folder_distillation_skill_md,
        get_folder_distillation_overview,
        queue_folder_distillation,
        run_folder_distillation,
    )
    from app.services.material_distillation_service import (
        build_distilled_knowledge_index_hint,
        execute_read_distilled_knowledge_tool,
        get_distilled_boundaries_for_topic,
        get_material_distillation_progress,
        run_document_distillation,
    )

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'doc_and_folder.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "async_session_maker", sessions)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            db.add(User(id=1, username="u1", email="u1@test.invalid", hashed_password="x"))
            await db.flush()
            # Two zero-chapter single Markdown files inside the same folder: 深入理解agent
            db.add(Material(
                id=21, user_id=1, title="深入理解agent / 01-AI-Agent入门.md", file_type="md",
                content=(
                    "Agent 的核心循环由模型决策、Harness 校验调度和外部工具执行三方分离构成。"
                    "大模型只输出 tool_calls 与 JSON 参数，并不直接执行外部动作。"
                ) * 3,
                content_status="ready",
            ))
            db.add(Material(
                id=22, user_id=1, title="深入理解agent / 02-上下文工程.md", file_type="md",
                content=(
                    "在因果注意力下，任何前部修改都会导致修改点之后的 KV Cache 失效重算。"
                    "因此必须保持稳定前部、动态后置，不能以为语义相同就必然命中前缀缓存。"
                ) * 3,
                content_status="ready",
            ))
            await db.flush()

            # 1) Zero-chapter document is recognized as distillable and queues via queue_book_background_chapters!
            prog0 = await get_material_distillation_progress(db, 1, 21)
            assert prog0["book"]["total_chapters"] == 0
            assert prog0["book"]["can_trigger"] is True
            assert await queue_book_background_chapters(db, 1, 21, initial_delay_seconds=0, now=NOW) == 1
            prog_q = await get_material_distillation_progress(db, 1, 21)
            assert prog_q["is_active"] is True
            assert prog_q["book"]["status"] == "queued"

        fake_doc1 = {
            "summary_index": "Agent 循环严格分离模型决策、Harness 调度与工具执行。",
            "concepts": [{
                "title": "模型决策与Harness职责分离",
                "quote": "大模型只输出 tool_calls 与 JSON 参数，并不直接执行外部动作。",
                "requires": ["具备独立执行层 Harness"],
                "supports": "模型只生成调用请求与参数，校验放行与执行由 Harness 完成",
                "does_not_establish": ["不能推出输出 tool_calls 即表示外部操作已完成"],
                "counterexample": {"text": "参数 schema 校验失败时 Harness 拦截不执行", "origin": "model_derived"},
                "probe": "输出 tool_calls 后外部工具一定被调用了吗？",
                "rubric": "能说明 Harness 负责校验和调度",
            }],
        }
        fake_doc2 = {
            "summary_index": "因果注意力决定前缀修改会破坏后续 KV Cache 复用。",
            "concepts": [{
                "title": "因果注意力前缀依赖",
                "quote": "在因果注意力下，任何前部修改都会导致修改点之后的 KV Cache 失效重算。",
                "requires": ["因果注意力模型", "跨请求 Prompt Cache"],
                "supports": "前部内容稳定且顺序一致才能复用前缀缓存",
                "does_not_establish": ["不能推出语义相同但工具排序改变时仍必然命中缓存"],
                "counterexample": {"text": "首行拼时间戳导致后面 8000 token 全部重算", "origin": "model_derived"},
                "probe": "重排工具列表顺序会影响缓存命中吗？",
                "rubric": "能指出缓存匹配的是序列化后的精确 token 前缀",
            }],
        }
        r1 = await run_document_distillation(sessions, 1, 21, now=NOW, provider_override=_StubChatProvider(fake_doc1), force=True)
        r2 = await run_document_distillation(sessions, 1, 22, now=NOW, provider_override=_StubChatProvider(fake_doc2), force=True)
        assert r1["status"] == "completed" and r2["status"] == "completed"

        # 2) Single-doc progress is now 100%, and Anki/Wrong topic boundary lookup finds its trap!
        async with sessions() as db:
            prog_done = await get_material_distillation_progress(db, 1, 21)
            assert prog_done["book"]["status"] == "completed"
            assert prog_done["book"]["percent"] == 100

            anki_hint = await get_distilled_boundaries_for_topic(db, 1, "KV Cache 前缀缓存与工具排序")
            assert "因果注意力前缀依赖" in anki_hint
            assert "易误推" in anki_hint

            # Queue & check folder overview before synthesis
            f_queued = await queue_folder_distillation(db, 1, "深入理解agent", now=NOW)
            assert f_queued >= 1

        # 3) Run P2 folder cross-document Reduce synthesis
        fake_folder = {
            "summary_index": "本文件夹贯通 Agent 执行循环职责分离与因果注意力前缀缓存两大工程支柱。",
            "mental_models": [{
                "name": "无状态循环 + 稳定前缀协同",
                "mechanism": "Harness 显式维护消息列表并锁死前部静态规则，动态状态追加在后部",
                "when_to_use": "设计多轮工具调用 Agent 时",
                "pitfalls": ["把动态时间戳塞进 system prompt 首行"],
            }],
            "concept_chain": ["三方职责分离 -> 无状态消息显式组装 -> 因果注意力倒逼稳定前部与动态后置"],
            "honest_limits": ["仅覆盖本文件夹已蒸馏两篇文档"],
        }
        f_res = await run_folder_distillation(
            sessions, 1, "深入理解agent", now=NOW, provider_override=_StubChatProvider(fake_folder), force=True
        )
        assert f_res["status"] == "completed"

        async with sessions() as db:
            f_ov = await get_folder_distillation_overview(db, 1, "深入理解agent")
            assert f_ov["ready"] is True
            assert f_ov["progress"]["percent"] == 100
            assert f_ov["progress"]["status"] == "completed"
            md = export_folder_distillation_skill_md(f_ov)
            assert "无状态循环 + 稳定前缀协同" in md
            hint = await build_distilled_knowledge_index_hint(db, 1)
            assert "深入理解agent" in hint

        # 4) Coach read_distilled_knowledge tool serves scope="folder" cleanly!
        tool_f = await execute_read_distilled_knowledge_tool(1, {"scope": "folder", "query": "深入理解agent"})
        assert tool_f["status"] == "ok"
        assert len(tool_f["mental_models"]) == 1
        assert len(tool_f["source_materials"]) == 2
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Hardening Regression Tests (Bugs 1, 2, 3 & Item 6)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bug1_sqlite_retry_only_worker_drains_queued_chapter_distillation(tmp_path):
    """Bug 1: SQLite desktop mode (retry_only=True) must still drain queued silent distillations
    without scanning raw chat sessions."""
    from unittest.mock import patch
    import app.services.coach_idle_digest_worker as worker_mod
    from app.services.coach_idle_digest_worker import CoachIdleDigestWorker

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bug1_worker.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        ch_text = (
            "零点存在性定理：若函数在闭区间 [a,b] 上连续，且两端函数值异号，开区间 (a,b) 内至少有一个零点。"
            "若缺少连续性前提，分段跳跃函数即使两端异号也可能没有零点。"
        )
        due_time = utc_now_db() - timedelta(minutes=2)
        async with sessions.begin() as db:
            db.add(User(id=1, username="sqlite_u", email="sqlite@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="高等数学.pdf", file_type="pdf", content_status="extracted"))
            await db.flush()
            db.add(Chapter(id=1, material_id=1, title="第1章 连续函数", order_index=1, content=ch_text))
            await db.flush()
            queued = await queue_chapter_distillation(
                db, 1, 1, 1, source_hash_val=content_hash(ch_text), delay_seconds=0, now=due_time,
            )
            assert queued is True

        stub_provider = _StubChatProvider({
            "summary_index": "连续函数闭区间异号推出至少存在一个零点。",
            "concepts": [{
                "title": "零点存在性定理",
                "quote": "若函数在闭区间 [a,b] 上连续，且两端函数值异号，开区间 (a,b) 内至少有一个零点。",
                "requires": ["闭区间连续", "两端异号"],
                "supports": "开区间内至少有一个零点",
                "does_not_establish": ["不能推出零点唯一"],
            }],
        })
        settlement_called = False

        async def fake_digest_iter(sf, *, limit=8, retry_only=False):
            assert retry_only is True
            return {"attempted": 0, "digested": 0, "failed": 0}

        async def fake_settlement_iter(*args, **kwargs):
            nonlocal settlement_called
            settlement_called = True
            return {"attempted": 0, "settled": 0, "failed": 0}

        async def fake_handoffs(sf, *, limit=4, **kwargs):
            return {"checked": 0, "ai_calls": 0, "outcomes": {}, "items": []}

        async def fake_lessons(sf, *, limit=2, **kwargs):
            return 0

        worker = CoachIdleDigestWorker(sessions, interval=60.0, batch_size=2, retry_only=True)
        with (
            patch.object(worker_mod, "run_idle_digest_iteration", side_effect=fake_digest_iter),
            patch.object(worker_mod, "run_idle_settlement_iteration", side_effect=fake_settlement_iter),
            patch("app.services.handoff_refinement.run_due_handoffs", side_effect=fake_handoffs),
            patch("app.services.chapter_lesson.run_due_chapter_lessons", side_effect=fake_lessons),
            patch("app.ai.factory.AIProviderFactory.create_provider", new=AsyncMock(return_value=stub_provider)),
        ):
            await worker._execute_cycle()

        assert settlement_called is False
        assert len(stub_provider.calls) == 1
        async with sessions() as db:
            job = await db.scalar(select(AgentJob).where(AgentJob.task == "distill_chapter"))
            assert job is not None
            assert job.status == "completed"
            distill = await get_verified_chapter_distillation(db, 1, 1)
            assert distill is not None
            assert distill["status"] == "auto_verified"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bug2_delete_material_cascades_pending_distillation_jobs(tmp_path):
    """Bug 2a: Deleting a material cleans up all pending chapter_distill & exam_distill jobs for that material
    without touching another material's jobs, historical completed jobs, or folder jobs."""
    from unittest.mock import patch

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bug2_delete.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with sessions.begin() as db:
            db.add(User(id=1, username="del_u", email="del@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="被删教材.md", file_type="md", content="内容A" * 60))
            db.add(Material(id=2, user_id=1, title="保留教材.md", file_type="md", content="内容B" * 60))
            await db.flush()
            db.add(Chapter(id=10, material_id=1, title="第1章", order_index=1, content="章节A" * 40))
            # Intentionally set chapter_id=1 on Material 2 to verify no run_key false positive with material_id=1!
            db.add(Chapter(id=1, material_id=2, title="保留第1章", order_index=1, content="章节B" * 40))
            await db.flush()

            db.add_all([
                # 5 pending jobs tied to Material 1 (must all be deleted)
                AgentJob(
                    id="m1-ch", user_id=1, agent="chapter_distill", task="distill_chapter",
                    scenario="chapter_distill_v1", status="pending", run_key="chdistill:1:10:aaa:v1",
                    payload={"material_id": 1, "chapter_id": 10}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m1-doc", user_id=1, agent="chapter_distill", task="distill_document",
                    scenario="chapter_distill_v1", status="pending", run_key="docdistill:1:1:bbb:v1",
                    payload={"material_id": 1}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m1-book", user_id=1, agent="chapter_distill", task="distill_book",
                    scenario="book_distill_v1", status="pending", run_key="bookdistill:1:1:3:v1",
                    payload={"material_id": 1, "chapter_count": 3}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m1-exam", user_id=1, agent="exam_distill", task="distill_exam",
                    scenario="exam_distill_v1", status="pending", run_key="examdistill:1:1:ccc:v1",
                    payload={"material_id": 1}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m1-legacy", user_id=1, agent="chapter_distill", task="distill_chapter",
                    scenario="chapter_distill_v1", status="pending", run_key="chdistill:1:10:legacy:v1",
                    payload={}, scheduled_for=NOW, created_at=NOW,
                ),
                # 4 jobs that MUST survive deletion of Material 1
                AgentJob(
                    id="m1-done", user_id=1, agent="chapter_distill", task="distill_chapter_run",
                    scenario="chapter_distill_v1", status="completed",
                    payload={"material_id": 1, "chapter_id": 10}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m2-ch", user_id=1, agent="chapter_distill", task="distill_chapter",
                    scenario="chapter_distill_v1", status="pending", run_key="chdistill:1:1:other:v1",
                    payload={"material_id": 2, "chapter_id": 1}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="m2-exam", user_id=1, agent="exam_distill", task="distill_exam",
                    scenario="exam_distill_v1", status="pending", run_key="examdistill:1:2:ddd:v1",
                    payload={"material_id": 2}, scheduled_for=NOW, created_at=NOW,
                ),
                AgentJob(
                    id="folder-1", user_id=1, agent="chapter_distill", task="distill_folder",
                    scenario="folder_distill_v1", status="pending", run_key="folderdistill:1:abc:v1",
                    payload={"folder_path": "课程"}, scheduled_for=NOW, created_at=NOW,
                ),
            ])

        async with sessions() as db:
            with patch("app.services.material_service.get_uploads_dir", return_value=tmp_path):
                deleted = await MaterialService(db).delete_material(1, user_id=1)
            assert deleted is True

        async with sessions() as db:
            remaining_ids = {
                row.id for row in (await db.scalars(select(AgentJob).where(AgentJob.user_id == 1))).all()
            }
            assert remaining_ids == {"m1-done", "m2-ch", "m2-exam", "folder-1"}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bug2_ghost_not_found_jobs_do_not_consume_batch_limit(tmp_path):
    """Bug 2b: Ghost not_found jobs must be marked completed without burning batch limit,
    so real jobs queued behind them execute in the same poll cycle."""
    from unittest.mock import patch
    from app.services.exam_distillation_service import run_due_exam_distillations
    from app.services.material_distillation_service import run_due_chapter_distillations

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bug2_ghost.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        ch_text = (
            "单调性与零点唯一性：若函数在区间上严格单调且存在零点，则该零点在区间内是唯一的。"
            "单调性补充了零点存在性定理无法单独保证的唯一性。"
        )
        exam_text = (
            "1. 已知函数在闭区间 [0,1] 上连续且 f(0)=-1, f(1)=2，判断区间内零点个数。\n"
            "2. 说明连续性与严格单调性各自在零点存在性与唯一性中的作用。\n"
        )
        base_ts = utc_now_db() - timedelta(minutes=10)
        async with sessions.begin() as db:
            db.add(User(id=1, username="ghost_u", email="ghost@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=10, user_id=1, title="真实教材.pdf", file_type="pdf", content_status="extracted"))
            db.add(Material(id=20, user_id=1, title="2025期末真题.pdf", file_type="pdf", content=exam_text, content_status="extracted"))
            await db.flush()
            db.add(Chapter(id=100, material_id=10, title="第3章 单调性", order_index=1, content=ch_text))
            await db.flush()

            # 3 older ghost chapter jobs + 1 newer real chapter job
            for idx in range(3):
                db.add(AgentJob(
                    id=f"ghost-ch-{idx}", user_id=1, agent="chapter_distill", task="distill_chapter",
                    scenario="chapter_distill_v1", status="pending",
                    payload={"material_id": 9990 + idx, "chapter_id": 8880 + idx},
                    scheduled_for=base_ts + timedelta(seconds=idx), created_at=base_ts + timedelta(seconds=idx),
                ))
            db.add(AgentJob(
                id="real-ch", user_id=1, agent="chapter_distill", task="distill_chapter",
                scenario="chapter_distill_v1", status="pending",
                payload={"material_id": 10, "chapter_id": 100},
                scheduled_for=base_ts + timedelta(seconds=30), created_at=base_ts + timedelta(seconds=30),
            ))

            # 3 older ghost exam jobs + 1 newer real exam job
            for idx in range(3):
                db.add(AgentJob(
                    id=f"ghost-ex-{idx}", user_id=1, agent="exam_distill", task="distill_exam",
                    scenario="exam_distill_v1", status="pending",
                    payload={"material_id": 7770 + idx},
                    scheduled_for=base_ts + timedelta(seconds=idx), created_at=base_ts + timedelta(seconds=idx),
                ))
            db.add(AgentJob(
                id="real-ex", user_id=1, agent="exam_distill", task="distill_exam",
                scenario="exam_distill_v1", status="pending",
                payload={"material_id": 20},
                scheduled_for=base_ts + timedelta(seconds=30), created_at=base_ts + timedelta(seconds=30),
            ))

        ch_provider = _StubChatProvider({
            "summary_index": "严格单调性保证零点唯一性。",
            "concepts": [{
                "title": "零点唯一性",
                "quote": "若函数在区间上严格单调且存在零点，则该零点在区间内是唯一的。",
                "requires": ["严格单调", "存在零点"],
                "supports": "零点唯一",
                "does_not_establish": ["单调本身保证存在零点"],
            }],
        })
        exam_provider = _StubChatProvider({
            "summary_index": "期末卷重点考查连续性与单调性边界。",
            "topic_distribution": [{"topic": "零点存在性与唯一性", "item_nos": ["1", "2"], "weight_hint": "核心"}],
            "solving_heuristics": ["先查闭区间连续性，再看单调性是否保证唯一"],
            "common_traps": ["把至少一个零点误写为恰好一个零点"],
            "item_analyses": [],
            "honest_limits": ["本卷无官方答案，仅作题型方法分析"],
        })

        with patch("app.ai.factory.AIProviderFactory.create_provider", new=AsyncMock(return_value=ch_provider)):
            ch_processed = await run_due_chapter_distillations(sessions, limit=1)
        assert ch_processed == 1

        with patch("app.ai.factory.AIProviderFactory.create_provider", new=AsyncMock(return_value=exam_provider)):
            ex_processed = await run_due_exam_distillations(sessions, limit=1)
        assert ex_processed == 1

        async with sessions() as db:
            for idx in range(3):
                g_ch = await db.get(AgentJob, f"ghost-ch-{idx}")
                assert g_ch is not None and g_ch.status == "completed"
                assert g_ch.result == {"status": "skipped", "reason": "not_found"}
                g_ex = await db.get(AgentJob, f"ghost-ex-{idx}")
                assert g_ex is not None and g_ex.status == "completed"
                assert g_ex.result == {"status": "skipped", "reason": "not_found"}
            real_ch = await db.get(AgentJob, "real-ch")
            assert real_ch is not None and real_ch.status == "completed"
            assert real_ch.result.get("status") == "completed"
            real_ex = await db.get(AgentJob, "real-ex")
            assert real_ex is not None and real_ex.status == "completed"
            assert real_ex.result.get("status") == "completed"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bug3_transient_skips_defer_as_pending_and_preserve_backoff(tmp_path, monkeypatch):
    """Bug 3: backoff, budget_exhausted, and no_provider must defer jobs as pending (clearing started_at
    and moving scheduled_for into the future) and never break is_silent_agent_in_backoff."""
    from unittest.mock import patch
    import app.services.exam_distillation_service as exam_mod
    from app.services.exam_distillation_service import run_due_exam_distillations
    from app.services.learner_dna_distillation_service import run_due_learner_dna_distillations
    from app.services.material_distillation_service import run_due_chapter_distillations
    from app.services.silent_ai_policy import is_silent_agent_in_backoff

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bug3_transient.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        now = utc_now_db()
        due_ts = now - timedelta(minutes=2)
        async with sessions.begin() as db:
            db.add(User(id=1, username="defer_u", email="defer@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(
                id=1, user_id=1, title="教材.pdf", file_type="pdf",
                content="1. 测试真题题目内容，长度超过四十个字符以便通过最小长度校验。" * 3,
                content_status="extracted",
            ))
            await db.flush()
            db.add(Chapter(id=1, material_id=1, title="第1章", order_index=1, content="正文内容" * 30))
            db.add(Chapter(id=2, material_id=1, title="第2章", order_index=2, content="正文内容" * 30))
            conv = ChatConversation(id=1, user_id=1, title="学习对话")
            db.add(conv)
            await db.flush()
            for i in range(9):
                db.add(ChatMessage(
                    conversation_id=1, role="user", status="completed",
                    content=f"请用直观类比解释第 {i + 1} 个核心概念并给一个反例",
                    created_at=now - timedelta(minutes=20 - i),
                ))

            # 1) Put chapter_distill into backoff via 2 recent consecutive failed runs
            for idx in range(2):
                db.add(AgentJob(
                    id=f"fail-ch-{idx}", user_id=1, agent="chapter_distill", task="distill_chapter_run",
                    scenario="chapter_distill_v1", status="failed",
                    started_at=now - timedelta(minutes=5 - idx),
                    finished_at=now - timedelta(minutes=5 - idx),
                    created_at=now - timedelta(minutes=5 - idx),
                    result={"error": "TimeoutError"},
                ))
            db.add(AgentJob(
                id="pending-ch-1", user_id=1, agent="chapter_distill", task="distill_chapter",
                scenario="chapter_distill_v1", status="pending",
                payload={"material_id": 1, "chapter_id": 1},
                scheduled_for=due_ts, created_at=due_ts,
            ))
            db.add(AgentJob(
                id="pending-ch-2", user_id=1, agent="chapter_distill", task="distill_chapter",
                scenario="chapter_distill_v1", status="pending",
                payload={"material_id": 1, "chapter_id": 2},
                scheduled_for=due_ts + timedelta(seconds=5), created_at=due_ts + timedelta(seconds=5),
            ))

            # 2) Consume 1 daily call today so exam_distill hits budget_exhausted when limit=1
            db.add(AgentJob(
                id="used-budget-today", user_id=1, agent="exam_distill", task="distill_exam_run",
                scenario="exam_distill_v1", status="completed",
                started_at=now - timedelta(minutes=3), finished_at=now - timedelta(minutes=3),
                created_at=now - timedelta(minutes=3),
                result={"usage": {"run_model_calls": 1, "run_estimated_total_tokens": 5000}},
            ))
            db.add(AgentJob(
                id="pending-ex-1", user_id=1, agent="exam_distill", task="distill_exam",
                scenario="exam_distill_v1", status="pending",
                payload={"material_id": 1},
                scheduled_for=due_ts, created_at=due_ts,
            ))

            # 3) Queue a learner_dna job for no_provider test
            db.add(AgentJob(
                id="pending-dna-1", user_id=1, agent="learner_dna_distill", task="distill",
                scenario="learner_dna_distill_v1", status="pending",
                payload={"force": False},
                scheduled_for=due_ts, created_at=due_ts,
            ))

        # Case A: backoff on chapter_distill
        before_ch = utc_now_db()
        assert await run_due_chapter_distillations(sessions, limit=2) == 0
        async with sessions() as db:
            j1 = await db.get(AgentJob, "pending-ch-1")
            j2 = await db.get(AgentJob, "pending-ch-2")
            assert j1 is not None and j1.status == "pending"
            assert j1.started_at is None and j1.finished_at is None
            assert j1.scheduled_for >= before_ch + timedelta(minutes=14)
            assert j1.result == {"status": "skipped", "reason": "backoff"}
            # Same user's second job was not hammered in the same cycle
            assert j2 is not None and j2.status == "pending" and j2.started_at is None and j2.result is None
            # Crucially, backoff state is preserved (never corrupted by a fake 'completed' job)!
            assert await is_silent_agent_in_backoff(db, 1, agent="chapter_distill", now=utc_now_db()) is True

        # Case B: budget_exhausted on exam_distill (60-minute defer)
        async def _tiny_budget(db, user_id):
            return (1, 10000)

        monkeypatch.setattr(exam_mod, "get_effective_silent_daily_limits", _tiny_budget)
        before_ex = utc_now_db()
        assert await run_due_exam_distillations(sessions, limit=1) == 0
        async with sessions() as db:
            je = await db.get(AgentJob, "pending-ex-1")
            assert je is not None and je.status == "pending"
            assert je.started_at is None and je.finished_at is None
            assert je.scheduled_for >= before_ex + timedelta(minutes=59)
            assert je.result == {"status": "skipped", "reason": "budget_exhausted"}

        # Case C: no_provider on learner_dna_distill (15-minute defer)
        before_dna = utc_now_db()
        with patch(
            "app.ai.factory.AIProviderFactory.create_provider",
            new=AsyncMock(side_effect=RuntimeError("no_active_provider")),
        ):
            assert await run_due_learner_dna_distillations(sessions, limit=1) == 0
        async with sessions() as db:
            jd = await db.get(AgentJob, "pending-dna-1")
            assert jd is not None and jd.status == "pending"
            assert jd.started_at is None and jd.finished_at is None
            assert jd.scheduled_for >= before_dna + timedelta(minutes=14)
            assert jd.result == {"status": "skipped", "reason": "no_provider"}
    finally:
        await engine.dispose()


def test_item6_quote_grounding_punctuation_and_fullwidth_tolerance():
    """Item 6.2: quote_grounded_in_source tolerates full/half-width and punctuation variance
    while still rejecting fabricated or <6-char quotes and keeping overreach guard strict."""
    from app.services.material_distillation_service import quote_grounded_in_source

    source = (
        "零点存在性定理：若函数在闭区间 [a, b] 上连续，且两端函数值异号，"
        "开区间内至少有一个零点……这被称为“介值推论”。\n"
        "在多轮工具调用中，保持 `KV Cache` 前缀稳定至关重要。"
    )
    # Exact & whitespace-normalized fast paths
    assert quote_grounded_in_source(source, "若函数在闭区间 [a, b] 上连续，且两端函数值异号")
    assert quote_grounded_in_source(source, "若函数在闭区间[a,b]上连续，且两端函数值异号")
    # Punctuation & full/half-width differences (comma, quotes, ellipsis, backticks, full-width ASCII)
    assert quote_grounded_in_source(source, "若函数在闭区间[a,b]上连续,且两端函数值异号,开区间内至少有一个零点")
    assert quote_grounded_in_source(source, '开区间内至少有一个零点...这被称为"介值推论"')
    assert quote_grounded_in_source(source, "保持 ＫＶ　Ｃａｃｈｅ 前缀稳定至关重要")
    assert quote_grounded_in_source(source, "保持 **kv cache** 前缀稳定至关重要")
    # Fabricated quote rejected
    assert not quote_grounded_in_source(source, "函数在开区间内恰好有唯一一个零点")
    # Short quotes (<6 real content characters even with heavy punctuation) rejected
    assert not quote_grounded_in_source(source, "零点……！")
    assert not quote_grounded_in_source(source, "a, b, c, d")
    # Conclusion overreach guard remains untouched and strict
    assert has_conclusion_overreach("开区间内至少有一个零点", "开区间内恰好有一个零点")


@pytest.mark.asyncio
async def test_item6_distillation_failure_logs_redacted_warning(tmp_path, caplog):
    """Item 6.1: Silent distillation failure logs concise redacted warning without leaking raw source text."""
    import logging

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'item6_log.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        secret_text = "PRIVATE_CHAPTER_SENTINEL_TEXT " + ("连续函数零点存在性定理正文。" * 10)
        async with sessions.begin() as db:
            db.add(User(id=1, username="log_u", email="log@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(Material(id=1, user_id=1, title="日志测试.pdf", file_type="pdf", content_status="extracted"))
            await db.flush()
            db.add(Chapter(id=1, material_id=1, title="第1章", order_index=1, content=secret_text))

        class _FailingProvider:
            model = "qwen3.5:9b"

            async def chat(self, *args, **kwargs):
                raise TimeoutError("RAW_SECRET_PAYLOAD_SHOULD_NOT_BE_LOGGED")

        with caplog.at_level(logging.WARNING, logger="app.services.material_distillation_service"):
            res = await run_chapter_distillation(
                sessions, 1, 1, 1, now=NOW, provider_override=_FailingProvider(), force=True,
            )
        assert res["status"] == "failed"
        assert res["error"] == "TimeoutError"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any(
            "distill_chapter" in msg and "material_id=1" in msg and "chapter_id=1" in msg
            and "TimeoutError" in msg and "qwen3.5:9b" in msg
            for msg in warnings
        )
        assert all("PRIVATE_CHAPTER_SENTINEL_TEXT" not in msg and "RAW_SECRET_PAYLOAD" not in msg for msg in warnings)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_zombie_distillation_recovery_via_kernel_recovery_requeues_expired_and_legacy_only(tmp_path):
    """Expired-lease and stale legacy NULL-lease distillation queue jobs recover to pending;
    active jobs and *_run audit rows are never touched."""
    from app.services.agent_job_recovery_service import (
        distillation_lease_seconds,
        recover_expired_agent_kernel_jobs,
    )
    from app.utils.utc import utc_now_db

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'zombie_recovery.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        now = utc_now_db().replace(microsecond=0)
        lease_secs = distillation_lease_seconds()
        assert lease_secs >= 240

        async with sessions.begin() as db:
            db.add(User(id=1, username="z_u", email="z@test.invalid", hashed_password="x"))
            await db.flush()
            db.add_all([
                # 1) Expired leases across all 3 distillation agents
                AgentJob(
                    id="ch-expired",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="running",
                    started_at=now - timedelta(minutes=10),
                    lease_owner="dead-worker-1",
                    lease_expires_at=now - timedelta(seconds=10),
                    scheduled_for=now - timedelta(minutes=11),
                ),
                AgentJob(
                    id="exam-expired",
                    user_id=1,
                    agent="exam_distill",
                    task="distill_exam",
                    status="running",
                    started_at=now - timedelta(minutes=10),
                    lease_owner="dead-worker-2",
                    lease_expires_at=now - timedelta(seconds=5),
                    scheduled_for=now - timedelta(minutes=11),
                ),
                AgentJob(
                    id="dna-expired",
                    user_id=1,
                    agent="learner_dna_distill",
                    task="distill",
                    status="running",
                    started_at=now - timedelta(minutes=10),
                    lease_owner="dead-worker-3",
                    lease_expires_at=now - timedelta(seconds=1),
                    scheduled_for=now - timedelta(minutes=11),
                ),
                AgentJob(
                    id="dna-alias-expired",
                    user_id=1,
                    agent="learner_dna_distill",
                    task="distill_learner_dna",
                    status="running",
                    started_at=now - timedelta(minutes=10),
                    lease_owner="dead-worker-4",
                    lease_expires_at=now - timedelta(seconds=1),
                    scheduled_for=now - timedelta(minutes=11),
                ),
                # 2) Pre-upgrade legacy zombie WITHOUT lease_expires_at (started long ago)
                AgentJob(
                    id="legacy-stale",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_document",
                    status="running",
                    started_at=now - timedelta(seconds=lease_secs + 30),
                    lease_owner=None,
                    lease_expires_at=None,
                    scheduled_for=now - timedelta(seconds=lease_secs + 60),
                ),
                # 3) Legacy NULL-lease job still within fallback window -> must NOT be reclaimed
                AgentJob(
                    id="legacy-fresh",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_book",
                    status="running",
                    started_at=now - timedelta(seconds=30),
                    lease_owner=None,
                    lease_expires_at=None,
                    scheduled_for=now - timedelta(seconds=60),
                ),
                # 4) Active non-expired running job -> must NOT be reclaimed
                AgentJob(
                    id="active-fresh",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="running",
                    started_at=now - timedelta(seconds=15),
                    lease_owner="live-worker",
                    lease_expires_at=now + timedelta(minutes=5),
                    scheduled_for=now - timedelta(seconds=20),
                ),
                # 5) *_run audit rows -> must NEVER be touched
                AgentJob(
                    id="audit-ch-run",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_chapter_run",
                    status="running",
                    started_at=now - timedelta(hours=1),
                    lease_expires_at=now - timedelta(minutes=30),
                ),
                AgentJob(
                    id="audit-dna-run",
                    user_id=1,
                    agent="learner_dna_distill",
                    task="distill_run",
                    status="running",
                    started_at=now - timedelta(hours=1),
                    lease_expires_at=now - timedelta(minutes=30),
                ),
            ])

        async with sessions.begin() as db:
            recovered = await recover_expired_agent_kernel_jobs(db, now=now)
        assert recovered == 5

        # Idempotent on immediate second tick
        async with sessions.begin() as db:
            assert await recover_expired_agent_kernel_jobs(db, now=now) == 0

        async with sessions() as db:
            for job_id in ("ch-expired", "exam-expired", "dna-expired", "dna-alias-expired", "legacy-stale"):
                row = await db.get(AgentJob, job_id)
                assert row is not None
                assert row.status == "pending"
                assert row.started_at is None
                assert row.finished_at is None
                assert row.lease_owner is None
                assert row.lease_expires_at is None
                assert row.scheduled_for is not None and row.scheduled_for <= now

            for untouched_id in ("legacy-fresh", "active-fresh", "audit-ch-run", "audit-dna-run"):
                row = await db.get(AgentJob, untouched_id)
                assert row is not None
                assert row.status == "running"
            active_row = await db.get(AgentJob, "active-fresh")
            assert active_row is not None and active_row.lease_owner == "live-worker"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_zombie_distillation_self_heal_on_dispatch_across_all_three_runners(tmp_path, monkeypatch):
    """All three run_due_* runners self-heal zombie running jobs (both legacy NULL-lease and
    expired lease) and immediately execute them without touching active running jobs."""
    from app.services import (
        exam_distillation_service as exam_mod,
        learner_dna_distillation_service as dna_mod,
        material_distillation_service as mat_mod,
    )
    from app.services.agent_job_recovery_service import distillation_lease_seconds
    from app.utils.utc import utc_now_db

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'zombie_dispatch.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        now = utc_now_db()
        lease_secs = distillation_lease_seconds()
        async with sessions.begin() as db:
            db.add(User(id=1, username="zd_u", email="zd@test.invalid", hashed_password="x"))
            await db.flush()
            db.add_all([
                # Pre-upgrade legacy zombie (NULL lease_expires_at, old started_at)
                AgentJob(
                    id="zombie-ch-legacy",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="running",
                    payload={"material_id": 10, "chapter_id": 101},
                    started_at=now - timedelta(seconds=lease_secs + 60),
                    lease_expires_at=None,
                    scheduled_for=now - timedelta(seconds=lease_secs + 90),
                    attempt_count=0,
                ),
                # Active running chapter job that must NOT be reclaimed
                AgentJob(
                    id="active-ch-live",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_document",
                    status="running",
                    payload={"material_id": 11},
                    started_at=now - timedelta(seconds=10),
                    lease_owner="live-worker",
                    lease_expires_at=now + timedelta(minutes=5),
                    scheduled_for=now - timedelta(seconds=20),
                    attempt_count=1,
                ),
                # Expired exam zombie
                AgentJob(
                    id="zombie-exam-expired",
                    user_id=1,
                    agent="exam_distill",
                    task="distill_exam",
                    status="running",
                    payload={"material_id": 20},
                    started_at=now - timedelta(minutes=15),
                    lease_owner="dead-exam",
                    lease_expires_at=now - timedelta(seconds=20),
                    scheduled_for=now - timedelta(minutes=16),
                    attempt_count=0,
                ),
                # Expired learner DNA zombie
                AgentJob(
                    id="zombie-dna-expired",
                    user_id=1,
                    agent="learner_dna_distill",
                    task="distill",
                    status="running",
                    payload={"force": False},
                    started_at=now - timedelta(minutes=15),
                    lease_owner="dead-dna",
                    lease_expires_at=now - timedelta(seconds=20),
                    scheduled_for=now - timedelta(minutes=16),
                    attempt_count=0,
                ),
            ])

        observed_midflight: dict[str, dict] = {}

        async def _record_midflight(job_id: str) -> None:
            async with sessions() as db:
                row = await db.get(AgentJob, job_id)
                assert row is not None
                observed_midflight[job_id] = {
                    "status": row.status,
                    "started_at": row.started_at,
                    "lease_expires_at": row.lease_expires_at,
                    "attempt_count": row.attempt_count,
                }

        async def _fake_ch(sess, uid, mid, cid, *, now=None):
            await _record_midflight("zombie-ch-legacy")
            return {"status": "completed", "distillation_id": 1}

        async def _fake_exam(sess, uid, mid, *, now=None):
            await _record_midflight("zombie-exam-expired")
            return {"status": "completed", "distillation_id": 2}

        async def _fake_dna(sess, uid, *, now=None, force=False):
            await _record_midflight("zombie-dna-expired")
            return {"status": "completed", "version": 1}

        monkeypatch.setattr(mat_mod, "run_chapter_distillation", _fake_ch)
        monkeypatch.setattr(exam_mod, "run_exam_distillation", _fake_exam)
        monkeypatch.setattr(dna_mod, "run_learner_dna_distillation", _fake_dna)

        assert await mat_mod.run_due_chapter_distillations(sessions, limit=2) == 1
        assert await exam_mod.run_due_exam_distillations(sessions, limit=2) == 1
        assert await dna_mod.run_due_learner_dna_distillations(sessions, limit=2) == 1

        for job_id in ("zombie-ch-legacy", "zombie-exam-expired", "zombie-dna-expired"):
            mid = observed_midflight[job_id]
            assert mid["status"] == "running"
            assert mid["started_at"] is not None
            assert mid["lease_expires_at"] is not None
            ttl = (mid["lease_expires_at"] - mid["started_at"]).total_seconds()
            assert abs(ttl - lease_secs) <= 2
            assert mid["attempt_count"] == 1

        async with sessions() as db:
            for job_id in ("zombie-ch-legacy", "zombie-exam-expired", "zombie-dna-expired"):
                row = await db.get(AgentJob, job_id)
                assert row is not None
                assert row.status == "completed"
                assert row.attempt_count == 1
                assert row.lease_owner is None
                assert row.lease_expires_at is None
                assert row.finished_at is not None

            active_row = await db.get(AgentJob, "active-ch-live")
            assert active_row is not None
            assert active_row.status == "running"
            assert active_row.lease_owner == "live-worker"
            assert active_row.lease_expires_at is not None and active_row.lease_expires_at > now
            assert active_row.attempt_count == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_distillation_claim_lease_attempt_count_and_clear_on_complete_fail_and_defer(tmp_path, monkeypatch):
    """Claiming a distillation job sets lease_expires_at & increments attempt_count, and
    always clears lease_owner/lease_expires_at on completed, failed, and transient deferral."""
    from app.services import material_distillation_service as mat_mod
    from app.services.agent_job_recovery_service import distillation_lease_seconds
    from app.utils.utc import utc_now_db

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lease_lifecycle.db'}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        monkeypatch.setattr(settings, "SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS", 420.0)
        monkeypatch.setattr(settings, "SILENT_DISTILLATION_TIMEOUT_SECONDS", 120.0)
        assert distillation_lease_seconds() == 540

        now = utc_now_db()
        due_ts = now - timedelta(seconds=10)
        async with sessions.begin() as db:
            db.add_all([
                User(id=1, username="lc_u1", email="lc1@test.invalid", hashed_password="x"),
                User(id=2, username="lc_u2", email="lc2@test.invalid", hashed_password="x"),
                User(id=3, username="lc_u3", email="lc3@test.invalid", hashed_password="x"),
            ])
            await db.flush()
            db.add_all([
                AgentJob(
                    id="job-complete",
                    user_id=1,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="pending",
                    payload={"material_id": 1, "chapter_id": 1},
                    scheduled_for=due_ts,
                    lease_owner="stale-owner",
                    attempt_count=0,
                ),
                AgentJob(
                    id="job-fail",
                    user_id=2,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="pending",
                    payload={"material_id": 2, "chapter_id": 2},
                    scheduled_for=due_ts + timedelta(seconds=1),
                    lease_owner="stale-owner",
                    attempt_count=1,
                ),
                AgentJob(
                    id="job-defer",
                    user_id=3,
                    agent="chapter_distill",
                    task="distill_chapter",
                    status="pending",
                    payload={"material_id": 3, "chapter_id": 3},
                    scheduled_for=due_ts + timedelta(seconds=2),
                    lease_owner="stale-owner",
                    attempt_count=2,
                ),
            ])

        midflight_leases: dict[int, tuple[datetime | None, int]] = {}

        async def _stub_run(sess, uid, mid, cid, *, now=None):
            job_id = {1: "job-complete", 2: "job-fail", 3: "job-defer"}[uid]
            async with sessions() as db:
                row = await db.get(AgentJob, job_id)
                assert row is not None
                assert row.status == "running"
                assert row.started_at is not None
                assert row.lease_expires_at is not None
                assert abs((row.lease_expires_at - row.started_at).total_seconds() - 540) <= 2
                midflight_leases[uid] = (row.lease_expires_at, int(row.attempt_count))
            if uid == 1:
                return {"status": "completed", "distillation_id": 99}
            if uid == 2:
                return {"status": "failed", "error": "TimeoutError", "provider_fingerprint": "fp-test"}
            return {"status": "skipped", "reason": "backoff"}

        monkeypatch.setattr(mat_mod, "run_chapter_distillation", _stub_run)

        processed = await mat_mod.run_due_chapter_distillations(sessions, limit=5)
        assert processed == 2
        assert midflight_leases[1][1] == 1
        assert midflight_leases[2][1] == 2
        assert midflight_leases[3][1] == 3

        async with sessions() as db:
            j_ok = await db.get(AgentJob, "job-complete")
            assert j_ok is not None and j_ok.status == "completed"
            assert j_ok.attempt_count == 1
            assert j_ok.lease_owner is None and j_ok.lease_expires_at is None
            assert j_ok.finished_at is not None

            j_fail = await db.get(AgentJob, "job-fail")
            assert j_fail is not None and j_fail.status == "failed"
            assert j_fail.attempt_count == 2
            assert j_fail.lease_owner is None and j_fail.lease_expires_at is None
            assert j_fail.finished_at is not None
            assert (j_fail.result or {}).get("provider_fingerprint") == "fp-test"

            j_defer = await db.get(AgentJob, "job-defer")
            assert j_defer is not None and j_defer.status == "pending"
            assert j_defer.attempt_count == 3
            assert j_defer.started_at is None and j_defer.finished_at is None
            assert j_defer.lease_owner is None and j_defer.lease_expires_at is None
            assert j_defer.scheduled_for is not None and j_defer.scheduled_for >= now + timedelta(minutes=14)
    finally:
        await engine.dispose()



