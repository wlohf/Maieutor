"""G2 D09-D10 integration tests: PromptAssembler wired into teaching_policy_service & chat.py.

Covers:
- D09: Dynamic policy slicing across answer_directly, pause, short_example, worked_example,
  contrastive_examples, independent_check, exploratory_discussion, and project isolation
  for BOTH streaming (chat_send) and non-streaming (chat_send_sync) endpoints, including
  small-context models, zero internal strategy/JSON leakage, and anti-spoiler enforcement.
- D10: Local 4096-byte & model total token budget pressure with long Chinese handoff,
  weekly/monthly plans, optional counterexample, and large RAG materials; Tier 3 drops
  before Tier 2; single-field optional_counterexample drop recorded; strictly content-free
  diagnostics & logger output; explicit safe fallback on Tier 0 / invariant overflow;
  and G7 decision_id / action_id / context_version persistence on ChatTurn.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.ai.model_profile import resolve_profile
from app.models.chat import ChatConversation, ChatProject
from app.models.material import Material
from app.models.prompt_template import PromptTemplate
from app.routers.chat import (
    ChatRequest,
    _ChatPromptParts,
    assemble_chat_prompt_with_budget,
    chat_send,
    chat_send_sync,
)
from app.services.coach_answer_feedback import (
    COACH_PRACTICE_INSTRUCTIONS,
    COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS,
)
from app.services.coach_persona_service import COACH_SAFETY_RULES
from app.services.context_builder import ContextBuilder, estimate_tokens
from app.services.prompt_assembler import (
    CORE_BOUNDARY_RULES,
    MOVE_POLICY_MODULES,
    TOOL_POLICY_MODULES,
    _CLASSROOM_BLOAT_MARKERS,
    _FORBIDDEN_INTERNAL_IDENTIFIERS,
)
from app.services.teaching_policy_service import (
    COACH_SYSTEM_PROMPT,
    TEACHING_POLICY_VERSION,
    build_scoped_teaching_policy,
    resolve_policy_tool_modules,
    teaching_policy_view,
)
from scripts.coach_persona_eval_context import evaluation_account


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_sync_provider(*, max_context_tokens: int | None = 32000, reply: str = "好的，这是回答。"):
    profile = (
        resolve_profile(
            "https://small.invalid/v1",
            "small-local-model",
            user={"context_window": max_context_tokens},
        )
        if max_context_tokens is not None
        else None
    )
    return SimpleNamespace(
        chat=AsyncMock(return_value=reply),
        close=AsyncMock(),
        base_url="https://small.invalid/v1",
        model="small-local-model",
        provider_name="mock-provider",
        max_context_tokens=max_context_tokens,
        max_output_tokens=1024,
        model_profile=profile,
        last_response_truncated=False,
    )


class _RecordingStreamProvider:
    """Fake streaming provider capturing exact messages & system_prompt sent by chat_send."""

    def __init__(
        self,
        *,
        max_context_tokens: int | None = 32000,
        chunks: list[str] | None = None,
        supports_tools: bool = False,
    ) -> None:
        self.base_url = "https://stream.invalid/v1"
        self.model = "stream-test-model"
        self.provider_name = "mock-stream"
        self.api_protocol = "openai_chat"
        self.max_context_tokens = max_context_tokens
        self.max_output_tokens = 1024
        self.model_profile = (
            resolve_profile(
                self.base_url,
                self.model,
                user={"context_window": max_context_tokens},
            )
            if max_context_tokens is not None
            else None
        )
        self.last_response_truncated = False
        self._chunks = chunks or ["测试回复片段。"]
        self._supports_tools = supports_tools
        self.codec = SimpleNamespace(protocol="openai_chat") if supports_tools else None
        self.captured_system_prompt: str | None = None
        self.captured_messages: list[dict] | None = None
        self.captured_tools: dict | None = None

    def supports_tool_calling(self) -> bool:
        return self._supports_tools

    async def close(self) -> None:
        return None

    async def chat_stream(self, messages, system_prompt="", temperature=0.7, **_kwargs):
        self.captured_messages = list(messages)
        self.captured_system_prompt = system_prompt
        for chunk in self._chunks:
            yield chunk


def _assert_no_internal_leaks(prompt_text: str) -> None:
    lowered = prompt_text.casefold()
    for ident in _FORBIDDEN_INTERNAL_IDENTIFIERS:
        assert ident.casefold() not in lowered, f"Leaked internal identifier {ident!r} in prompt"


def _assert_no_classroom_bloat(prompt_text: str) -> None:
    lowered = prompt_text.casefold()
    for marker in _CLASSROOM_BLOAT_MARKERS:
        assert marker.casefold() not in lowered, f"Classroom bloat marker {marker!r} found in prompt"


def _sample_session_context(
    *,
    move: str,
    questions: int = 1,
    decision_id: str = "dec-g2-001",
    action_id: str = "act-g2-001",
    context_version: str = "ctx-g2-v1",
    scope_title: str = "向量检索与线性代数",
    user_intent: str = "掌握点积与检索匹配边界",
    checkpoint_summary: str = "已区分精确编号查找与语义相似度检索，下一步核对边界条件",
    extra: dict | None = None,
) -> dict:
    snap: dict = {
        "policy_version": TEACHING_POLICY_VERSION,
        "decision_id": decision_id,
        "action_id": action_id,
        "context_version": context_version,
        "scope_status": "resolved",
        "goal_summary": {"id": 11, "title": scope_title},
        "active_task": {"id": 22, "title": "点积与余弦相似度核心练习", "status": "in_progress"},
        "user_intent": user_intent,
        "teaching_move": {"move": move, "questions": questions},
        "recommended_next_step": {"kind": "continue_task", "task_id": 22},
        "teaching_resume": {
            "goal_id": 11,
            "study_date": "2026-12-12",
            "version": 3,
            "checkpoint_summary": checkpoint_summary,
        },
        "lesson_plan": {
            "estimated_minutes": 15,
            "focus": "比较点积与归一化相似度",
            "week": "本周重点：向量空间基础与近似检索架构",
            "month": "本月重点：完成检索系统核心原理并验证陌生情境迁移",
            "deferred": False,
        },
        "evidence_summary": {
            "status": "partial",
            "verified_attempts": 1,
            "summary": "最近一次能说明点积几何含义，但未区分长度缩放影响",
            "refs": ["evt-101"],
        },
        "suspected_gaps": ["未归一化时向量模长会放大点积得分"],
        "source_refs": ["material:1#p12"],
        "optional_counterexample": {
            "probe_id": 7,
            "question": "如果两个向量方向完全一致，但其中一个长度放大十倍，点积和余弦相似度分别怎么变？",
        },
    }
    if extra:
        snap.update(extra)
    return snap


# ---------------------------------------------------------------------------
# 1. teaching_policy_service.build_scoped_teaching_policy (D09 unit checks)
# ---------------------------------------------------------------------------


def test_teaching_policy_backward_compatible_exports():
    assert TEACHING_POLICY_VERSION == "teaching-v2"
    view = teaching_policy_view()
    assert isinstance(view["rules"], list) and len(view["rules"]) >= 5
    assert view["max_daily_remediation"] == 2
    assert "present_question_set" in COACH_SYSTEM_PROMPT
    assert "read_conversation" in COACH_SYSTEM_PROMPT


@pytest.mark.parametrize("move", ["answer_directly", "pause"])
def test_scoped_policy_direct_and_pause_exclude_classroom_bloat_and_zero_questions(move):
    policy = build_scoped_teaching_policy(
        move,
        allow_questions=2,  # Must be clamped to 0 for direct/pause
        enabled_tools=(
            "mindmap",
            "concept_graph",
            "roadmap_draft",
            "anchor_case",
            "practice_feedback",
            "present_mindmap",
            "update_anchor_case",
        ),
        include_full_baseline=True,
    )
    assert CORE_BOUNDARY_RULES in policy
    assert MOVE_POLICY_MODULES[move] in policy
    assert "本轮追问上限：0" in policy
    _assert_no_internal_leaks(policy)
    _assert_no_classroom_bloat(policy)
    for mod_text in TOOL_POLICY_MODULES.values():
        assert mod_text not in policy


@pytest.mark.parametrize("move", ["independent_check", "independent_evidence_check"])
def test_scoped_policy_independent_check_forbids_hints_examples_and_tools(move):
    policy = build_scoped_teaching_policy(
        move,
        allow_questions=1,
        enabled_tools=("mindmap", "anchor_case", "practice_feedback", "present_mindmap"),
        include_full_baseline=True,
    )
    assert CORE_BOUNDARY_RULES in policy
    assert MOVE_POLICY_MODULES["independent_check"] in policy
    assert "提示上限：0" in policy
    _assert_no_internal_leaks(policy)
    _assert_no_classroom_bloat(policy)
    assert MOVE_POLICY_MODULES["worked_example"] not in policy
    for mod_text in TOOL_POLICY_MODULES.values():
        assert mod_text not in policy


@pytest.mark.parametrize(
    "move",
    [
        "exploratory_discussion",
        "short_example",
        "worked_example",
        "contrastive_examples",
        "prerequisite_probe",
        "fade_support",
        "spaced_transfer",
        "active_recall",
    ],
)
def test_scoped_policy_mounts_only_active_move_and_enabled_tools(move):
    policy = build_scoped_teaching_policy(
        move,
        allow_questions=1,
        enabled_tools=("present_mindmap", "concept_graph", "present_mindmap"),
        include_full_baseline=True,
    )
    assert CORE_BOUNDARY_RULES in policy
    assert MOVE_POLICY_MODULES[move] in policy
    for other_move, other_text in MOVE_POLICY_MODULES.items():
        if other_move != move:
            assert other_text not in policy
    assert TOOL_POLICY_MODULES["mindmap"] in policy
    assert TOOL_POLICY_MODULES["concept_graph"] in policy
    assert TOOL_POLICY_MODULES["roadmap_draft"] not in policy
    assert TOOL_POLICY_MODULES["anchor_case"] not in policy
    assert TOOL_POLICY_MODULES["practice_feedback"] not in policy
    _assert_no_internal_leaks(policy)


def test_resolve_policy_tool_modules_maps_runtime_and_canonical_names():
    resolved = resolve_policy_tool_modules(
        [
            "present_mindmap",
            "trace_concept_graph",
            "get_learning_roadmap",
            "prepare_roadmap_changes",
            "update_anchor_case",
            "inspect_material_image",
            "record_practice_result",
            "unknown_tool_xyz",
        ]
    )
    assert resolved == (
        "mindmap",
        "concept_graph",
        "roadmap_draft",
        "anchor_case",
        "material_image",
        "practice_feedback",
    )


# ---------------------------------------------------------------------------
# 2. D09 End-to-End Chat Prompt Assembly (Streaming & Non-Streaming)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d09_direct_answer_streaming_and_sync_only_applicable_rules_zero_followup():
    session_ctx = _sample_session_context(move="answer_directly", questions=0)
    anchor_stub = {"prompt_block": "【主线演进案例热卡】演进系统 v1：商品搜索引擎"}

    # Non-streaming (chat_send_sync)
    sync_provider = _make_sync_provider(max_context_tokens=4096, reply="GIL 是全局解释器锁。")
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=sync_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.services.anchor_case_service.build_anchor_case_hot_card", AsyncMock(return_value=anchor_stub)),
        ):
            res = await chat_send_sync(
                ChatRequest(message="直接告诉我 Python 的 GIL 是什么，不要提问", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    assert res.reply == "GIL 是全局解释器锁。"
    sync_prompt = sync_provider.chat.call_args.kwargs["system_prompt"]

    # Streaming (chat_send)
    stream_provider = _RecordingStreamProvider(max_context_tokens=4096, chunks=["GIL 是全局解释器锁。"])
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=stream_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.services.anchor_case_service.build_anchor_case_hot_card", AsyncMock(return_value=anchor_stub)),
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": False})),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
        ):
            resp = await chat_send(
                ChatRequest(message="直接告诉我 Python 的 GIL 是什么，不要提问", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
            chunks = [c async for c in resp.body_iterator]
    assert any("GIL 是全局解释器锁" in c for c in chunks)
    stream_prompt = stream_provider.captured_system_prompt or ""

    for prompt in (sync_prompt, stream_prompt):
        assert COACH_SAFETY_RULES in prompt
        assert CORE_BOUNDARY_RULES in prompt
        assert MOVE_POLICY_MODULES["answer_directly"] in prompt
        assert "本轮追问上限：0" in prompt
        assert prompt.index(COACH_SAFETY_RULES) < prompt.index(MOVE_POLICY_MODULES["answer_directly"])
        _assert_no_internal_leaks(prompt)
        _assert_no_classroom_bloat(prompt)
        assert COACH_PRACTICE_INSTRUCTIONS not in prompt
        assert COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS not in prompt
        assert "如果两个向量方向完全一致" not in prompt  # optional_counterexample stripped
        assert "本周重点" not in prompt  # weekly/monthly background stripped
        assert "演进系统 v1" not in prompt  # anchor case stripped
        assert "再自然附上 1 个引导式追问" not in prompt  # default coach follow-up stripped


@pytest.mark.asyncio
async def test_d09_short_lesson_mounts_short_example_without_bloat_or_leaks():
    session_ctx = _sample_session_context(
        move="short_example",
        questions=0,
        extra={
            "teaching_move": {"move": "short_example", "questions": 0, "minutes": 10},
            "lesson_plan": {"estimated_minutes": 10, "focus": "单步点积计算", "week": "本周向量", "month": "本月线性代数", "deferred": False},
        },
    )
    provider = _make_sync_provider(max_context_tokens=4096)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
        ):
            await chat_send_sync(
                ChatRequest(message="今天只有十分钟，接着学", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    prompt = provider.chat.call_args.kwargs["system_prompt"]
    assert CORE_BOUNDARY_RULES in prompt
    assert MOVE_POLICY_MODULES["short_example"] in prompt
    assert "本轮追问上限：0" in prompt
    assert "本轮可用分钟上限：10" in prompt
    assert "再自然附上 1 个引导式追问" not in prompt
    assert MOVE_POLICY_MODULES["worked_example"] not in prompt
    _assert_no_internal_leaks(prompt)


@pytest.mark.asyncio
async def test_d09_deep_dive_tool_gating_and_custom_prompt_preserved():
    session_ctx = _sample_session_context(move="contrastive_examples", questions=1)
    sync_provider = _make_sync_provider(max_context_tokens=8192)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        db.add(PromptTemplate(user_id=user_id, mode_key="coach", content="自定义规则：先讲反例，再给公式。"))
        await db.commit()
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=sync_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
        ):
            await chat_send_sync(
                ChatRequest(message="深入对比点积和余弦相似度的差异", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    sync_prompt = sync_provider.chat.call_args.kwargs["system_prompt"]
    assert COACH_SAFETY_RULES in sync_prompt
    assert MOVE_POLICY_MODULES["contrastive_examples"] in sync_prompt
    assert "自定义规则：先讲反例，再给公式。" in sync_prompt
    assert sync_prompt.index(COACH_SAFETY_RULES) < sync_prompt.index(MOVE_POLICY_MODULES["contrastive_examples"])
    assert sync_prompt.index(COACH_SAFETY_RULES) < sync_prompt.index("自定义规则：先讲反例，再给公式。")
    # Sync path has no tools -> zero tool policy modules mounted.
    for mod_text in TOOL_POLICY_MODULES.values():
        assert mod_text not in sync_prompt
    assert COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS in sync_prompt
    _assert_no_internal_leaks(sync_prompt)

    # Verify streaming tool gating via assemble_chat_prompt_with_budget: ONLY enabled tools mount.
    builder = ContextBuilder()
    parts = _ChatPromptParts(
        chat_mode="coach",
        message="深入对比点积和余弦相似度的差异",
        base_prompt="你是学习助手。",
        session_context=session_ctx,
    )
    stream_prompt, bundle, diag = assemble_chat_prompt_with_budget(
        parts=parts,
        context_builder=builder,
        provider=_make_sync_provider(max_context_tokens=8192),
        current_message={"role": "user", "content": "深入对比点积和余弦相似度的差异"},
        enabled_tool_names=("present_mindmap", "trace_concept_graph"),
        supports_tools=True,
    )
    assert TOOL_POLICY_MODULES["mindmap"] in stream_prompt
    assert TOOL_POLICY_MODULES["concept_graph"] in stream_prompt
    assert TOOL_POLICY_MODULES["roadmap_draft"] not in stream_prompt
    assert TOOL_POLICY_MODULES["anchor_case"] not in stream_prompt
    assert set(diag["mounted_tools"]) == {"mindmap", "concept_graph"}
    assert diag["verification_ok"] is True
    _assert_no_internal_leaks(stream_prompt)


@pytest.mark.asyncio
async def test_d09_independent_check_zero_hints_spoilers_and_fallback_on_leak(caplog):
    secret_answer = "RETEST_SECRET_ANSWER_42"
    session_ctx = _sample_session_context(
        move="independent_check",
        questions=1,
        extra={
            "recommended_next_step": {"kind": "take_retest", "retest_id": 99},
            "answer_key": secret_answer,
            "reference_answer": secret_answer,
            "worked_example": "完整示范：步骤1先点乘再归一化",
            "hints": ["解题提示：把每个维度相乘求和"],
            "solution_steps": ["step 1", "step 2"],
        },
    )
    note_hit = SimpleNamespace(
        id=55,
        title="我的错题笔记",
        excerpt=f"笔记记录了复测答案 {secret_answer}",
        retrieval_mode="fts",
        updated_at=None,
    )
    provider = _make_sync_provider(max_context_tokens=4096)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.routers.chat.search_note_context", AsyncMock(return_value=[note_hit])),
        ):
            await chat_send_sync(
                ChatRequest(message="开始独立复测", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    prompt = provider.chat.call_args.kwargs["system_prompt"]
    assert CORE_BOUNDARY_RULES in prompt
    assert MOVE_POLICY_MODULES["independent_check"] in prompt
    assert "提示上限：0" in prompt
    assert secret_answer not in prompt
    assert "完整示范" not in prompt
    assert "解题提示" not in prompt
    assert "笔记记录了复测答案" not in prompt
    assert COACH_PRACTICE_INSTRUCTIONS not in prompt
    assert COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS not in prompt
    _assert_no_internal_leaks(prompt)
    _assert_no_classroom_bloat(prompt)

    # Tainted custom prompt leaking an answer key MUST trigger verify_assembled_prompt -> safe fallback!
    tainted_parts = _ChatPromptParts(
        chat_mode="coach",
        message="开始独立复测",
        mode_prompt=f"参考答案：{secret_answer}",
        is_custom_mode_prompt=True,
        session_context=session_ctx,
        forbidden_substrings=(secret_answer,),
    )
    with caplog.at_level(logging.INFO, logger="app.routers.chat"):
        fallback_prompt, bundle, diag = assemble_chat_prompt_with_budget(
            parts=tainted_parts,
            context_builder=ContextBuilder(),
            provider=_make_sync_provider(max_context_tokens=4096),
            current_message={"role": "user", "content": "开始独立复测"},
        )
    assert diag["degraded_to_safe_fallback"] is True
    assert diag["verification_ok"] is False
    assert secret_answer not in fallback_prompt
    assert "参考答案" not in fallback_prompt
    assert "安全降级边界" in fallback_prompt
    assert "独立完成" in fallback_prompt
    # Secret answer must NEVER appear in diagnostics or logs.
    assert secret_answer not in json.dumps(bundle.diagnostics, ensure_ascii=False)
    assert secret_answer not in caplog.text


@pytest.mark.asyncio
async def test_d09_exploratory_discussion_allows_open_tradeoffs():
    session_ctx = _sample_session_context(move="worked_example", questions=1)
    provider = _make_sync_provider(max_context_tokens=4096)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
        ):
            await chat_send_sync(
                ChatRequest(message="聊聊分布式缓存一致性的架构选型和工程取舍", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    prompt = provider.chat.call_args.kwargs["system_prompt"]
    assert MOVE_POLICY_MODULES["exploratory_discussion"] in prompt
    assert "不强行套用 2~3 条标准要点打分" in prompt
    assert "不把合理工程分歧判错" in prompt
    _assert_no_internal_leaks(prompt)


@pytest.mark.asyncio
async def test_d09_project_isolation_blocks_account_session_context():
    session_spy = AsyncMock(return_value=_sample_session_context(move="worked_example"))
    provider = _make_sync_provider(max_context_tokens=4096)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        proj = ChatProject(
            user_id=user_id,
            name="独立项目空间",
            default_instructions="项目铁律：仅讨论本项目源码架构。",
        )
        db.add(proj)
        await db.flush()
        conv = ChatConversation(user_id=user_id, title="项目会话", project_id=proj.id)
        db.add(conv)
        await db.commit()
        conv_id = conv.id

        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.build_learning_session_context", session_spy),
        ):
            await chat_send_sync(
                ChatRequest(message="直接告诉我入口函数在哪里", conversation_id=conv_id, chat_mode="normal"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
            await chat_send_sync(
                ChatRequest(message="总结项目设计", chat_mode="project"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    session_spy.assert_not_awaited()
    first_prompt = provider.chat.call_args_list[0].kwargs["system_prompt"]
    assert "项目铁律：仅讨论本项目源码架构。" in first_prompt
    assert "向量检索与线性代数" not in first_prompt
    _assert_no_internal_leaks(first_prompt)


# ---------------------------------------------------------------------------
# 3. D10 Budget Pressure, Tiered Dropping, Content-Free Diagnostics & Fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d10_small_context_drops_tier3_before_tier2_and_logs_content_free(caplog):
    handoff_secret = "UNIQUE_LONG_CHINESE_HANDOFF_BODY_8811"
    weekly_secret = "UNIQUE_WEEKLY_PLAN_BODY_8822"
    monthly_secret = "UNIQUE_MONTHLY_PLAN_BODY_8833"
    counter_secret = "UNIQUE_COUNTEREXAMPLE_PROSE_8844"
    rag_secret = "UNIQUE_RAG_MATERIAL_EXCERPT_8855"
    checkpoint_core = "断点核心：已推导出余弦归一化公式，待检验零向量退化情况"
    intent_core = "理解余弦相似度在稀疏检索中的退化边界"

    session_ctx = _sample_session_context(
        move="worked_example",
        questions=1,
        decision_id="dec-d10-budget",
        action_id="act-d10-budget",
        context_version="ctx-d10-v1",
        user_intent=intent_core,
        checkpoint_summary=checkpoint_core,
        extra={
            "teaching_resume": {
                "goal_id": 11,
                "study_date": "2026-12-12",
                "version": 4,
                "checkpoint_summary": checkpoint_core,
                "long_handoff": f"{handoff_secret}：" + ("长中文交接上下文背景细节。" * 80),
            },
            "lesson_plan": {
                "estimated_minutes": 20,
                "focus": "余弦归一化边界",
                "week": f"{weekly_secret}：" + ("本周计划安排与复习清单。" * 20),
                "month": f"{monthly_secret}：" + ("本月里程碑与长期项目目标。" * 20),
                "deferred": False,
            },
            "optional_counterexample": {
                "probe_id": 19,
                "question": f"{counter_secret}：零向量做余弦相似度会出现什么问题？",
            },
        },
    )

    builder = ContextBuilder()
    builder.add(
        "material:99",
        "material",
        {
            "title": "信息检索教材第三章",
            "text": f"{rag_secret}：" + ("向量空间模型把文档映射到高维实数空间并计算夹角余弦。" * 120),
        },
        priority=85,
        truncatable=True,
    )
    parts = _ChatPromptParts(
        chat_mode="coach",
        message="继续讲余弦相似度边界",
        base_prompt="你是专业学习助手。",
        session_context=session_ctx,
        anchor_case_block="【主线演进案例热卡】主线检索系统 v2 向量检索模块",
        transfer_prompt="【跨领域迁移桥接】参考数据库索引选型经验。",
        grow_prompt="【GROW 复盘】回顾上一次推导卡点。",
        persona_prompt="【教练人格】温和清晰，直击重点。",
    )

    small_provider = _make_sync_provider(max_context_tokens=1550)
    with caplog.at_level(logging.INFO, logger="app.routers.chat"):
        prompt, bundle, diag = assemble_chat_prompt_with_budget(
            parts=parts,
            context_builder=builder,
            provider=small_provider,
            current_message={"role": "user", "content": "继续讲余弦相似度边界"},
            session_byte_budget=4096,
        )

    assert diag["degraded_to_safe_fallback"] is False
    assert diag["verification_ok"] is True
    assert diag["estimated_tokens"] <= diag["token_budget"]
    assert diag["decision_id"] == "dec-d10-budget"
    assert diag["action_id"] == "act-d10-budget"
    assert diag["context_version"] == "ctx-d10-v1"

    # Core intent & checkpoint MUST survive!
    assert intent_core in prompt
    assert checkpoint_core in prompt
    assert COACH_SAFETY_RULES in prompt
    assert CORE_BOUNDARY_RULES in prompt
    assert MOVE_POLICY_MODULES["worked_example"] in prompt

    # Tier 3 MUST be dropped first before Tier 2 RAG is trimmed.
    dropped_set = set(diag["dropped_fragments"])
    for t3_field in ("anchor_case_hot_card", "transfer_bridges", "grow_context", "persona_voice"):
        assert t3_field in dropped_set, f"Expected Tier 3 fragment {t3_field} to drop first"

    # Tier 2 RAG was trimmed (or dropped only after all Tier 3 dropped), and recorded in trims.
    trims_by_field = {item["field"]: item for item in diag["trims"]}
    assert "material:99" in trims_by_field
    assert trims_by_field["material:99"]["tier"] == 2
    assert trims_by_field["material:99"]["status"] in ("trimmed", "dropped")

    # Local 4096-byte trim also dropped long_handoff / optional_counterexample / week / month cleanly.
    local_trims = [item for item in diag["trims"] if item["budget_layer"] == "local_session"]
    assert local_trims, "Expected local_session byte-budget trims to be recorded"

    # Diagnostics AND logs MUST be strictly content-free!
    serialized_diag = json.dumps(bundle.diagnostics, ensure_ascii=False)
    for secret in (
        handoff_secret,
        weekly_secret,
        monthly_secret,
        counter_secret,
        rag_secret,
        checkpoint_core,
        intent_core,
    ):
        assert secret not in serialized_diag, f"Raw prose {secret!r} leaked into diagnostics!"
        assert secret not in caplog.text, f"Raw prose {secret!r} leaked into logs!"

    # Log line must record structured metadata & trims.
    assert "prompt_assembly" in caplog.text
    assert "decision_id=dec-d10-budget" in caplog.text


def test_d10_only_optional_counterexample_dropped_is_explicitly_recorded(caplog):
    counter_prose = "UNIQUE_SINGLE_COUNTEREXAMPLE_DROP_7711"
    session_ctx = _sample_session_context(
        move="worked_example",
        questions=1,
        decision_id="dec-only-ce",
        extra={
            "lesson_plan": {"estimated_minutes": 15, "focus": "点积基础", "deferred": False},
            "optional_counterexample": {"probe_id": 88, "question": f"{counter_prose}：正交向量点积为何为零？"},
        },
    )
    builder = ContextBuilder()
    builder.add(
        "material:10",
        "material",
        {"title": "短教材片段", "text": "两个正交非零向量的点积为零。"},
        priority=85,
        truncatable=True,
    )
    parts = _ChatPromptParts(
        chat_mode="coach",
        message="解释正交向量",
        base_prompt="你是学习助手。",
        session_context=session_ctx,
    )

    # First assemble with plenty of room so optional_counterexample IS included.
    full_prompt, _, full_diag = assemble_chat_prompt_with_budget(
        parts=parts,
        context_builder=builder,
        provider=_make_sync_provider(max_context_tokens=8192),
        current_message={"role": "user", "content": "解释正交向量"},
    )
    assert "optional_counterexample" in full_diag["included_fragments"]
    assert counter_prose in full_prompt

    # Tighten token_budget just enough that ONLY Tier 3 optional_counterexample drops while Tier 2 stays whole!
    ce_cost = estimate_tokens(
        f"【可选反例线索】若与当前主题直接相关，可用作本轮唯一反例追问（非已犯错证据）：{counter_prose}：正交向量点积为何为零？"
    )
    tight_budget = max(1, full_diag["estimated_tokens"] - (ce_cost // 2))
    with caplog.at_level(logging.INFO, logger="app.routers.chat"):
        tight_prompt, tight_bundle, tight_diag = assemble_chat_prompt_with_budget(
            parts=parts,
            context_builder=builder,
            provider=_make_sync_provider(max_context_tokens=8192),
            current_message={"role": "user", "content": "解释正交向量"},
            token_budget_override=tight_budget,
        )
    assert tight_diag["degraded_to_safe_fallback"] is False
    assert "material:10" in tight_diag["included_fragments"]
    assert "optional_counterexample" in tight_diag["dropped_fragments"]
    assert counter_prose not in tight_prompt
    ce_diags = [d for d in tight_diag["trims"] if d["field"] == "optional_counterexample"]
    assert len(ce_diags) == 1
    assert ce_diags[0]["status"] == "dropped"
    assert ce_diags[0]["tier"] == 3
    assert counter_prose not in json.dumps(tight_bundle.diagnostics, ensure_ascii=False)
    assert counter_prose not in caplog.text
    assert "optional_counterexample" in caplog.text

    # Also verify upstream local-session trim recording (when build_learning_session_context already dropped ONLY it).
    upstream_ctx = {
        k: v for k, v in session_ctx.items() if k != "optional_counterexample"
    }
    upstream_ctx["truncated"] = True
    upstream_ctx["trimmed_fields"] = ["session.optional_counterexample"]
    _, upstream_bundle, upstream_diag = assemble_chat_prompt_with_budget(
        parts=_ChatPromptParts(
            chat_mode="coach",
            message="解释正交向量",
            base_prompt="你是学习助手。",
            session_context=upstream_ctx,
        ),
        context_builder=ContextBuilder(),
        provider=_make_sync_provider(max_context_tokens=8192),
        current_message={"role": "user", "content": "解释正交向量"},
    )
    upstream_ce = [
        d for d in upstream_diag["trims"]
        if d["field"] == "session.optional_counterexample" and d["budget_layer"] == "local_session"
    ]
    assert len(upstream_ce) == 1
    assert upstream_ce[0]["status"] == "dropped"
    assert "session.optional_counterexample" in upstream_bundle.diagnostics["prompt_assembly"]["dropped_fragments"]


@pytest.mark.asyncio
async def test_d10_extreme_budget_triggers_explicit_safe_fallback_streaming_and_sync(caplog):
    session_ctx = _sample_session_context(
        move="answer_directly",
        questions=0,
        decision_id="dec-extreme-tiny",
        user_intent="只看点积定义",
        checkpoint_summary="刚完成向量加法",
    )

    # Non-streaming with ultra-small 512-token context window (Tier 0 safety + core > 512).
    tiny_sync_provider = _make_sync_provider(max_context_tokens=512, reply="点积是对应分量乘积之和。")
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            caplog.at_level(logging.INFO, logger="app.routers.chat"),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=tiny_sync_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
        ):
            res = await chat_send_sync(
                ChatRequest(message="直接告诉我点积定义", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    assert res.reply == "点积是对应分量乘积之和。"
    fallback_sync_prompt = tiny_sync_provider.chat.call_args.kwargs["system_prompt"]
    assert "安全降级边界" in fallback_sync_prompt
    assert "追问上限 0" in fallback_sync_prompt
    assert estimate_tokens(fallback_sync_prompt) < 400
    assert "degraded_to_safe_fallback=True" in caplog.text
    _assert_no_internal_leaks(fallback_sync_prompt)

    # Streaming with ultra-small 512-token context window.
    tiny_stream_provider = _RecordingStreamProvider(max_context_tokens=512, chunks=["点积是对应分量乘积之和。"])
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=tiny_stream_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": False})),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
        ):
            resp = await chat_send(
                ChatRequest(message="直接告诉我点积定义", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
            chunks = [c async for c in resp.body_iterator]
    assert any("点积是对应分量乘积之和" in c for c in chunks)
    fallback_stream_prompt = tiny_stream_provider.captured_system_prompt or ""
    assert "安全降级边界" in fallback_stream_prompt
    assert "追问上限 0" in fallback_stream_prompt
    _assert_no_internal_leaks(fallback_stream_prompt)

    # Local session byte budget overflow also triggers explicit safe fallback.
    local_fb_prompt, _, local_fb_diag = assemble_chat_prompt_with_budget(
        parts=_ChatPromptParts(
            chat_mode="coach",
            message="直接告诉我点积定义",
            session_context=session_ctx,
        ),
        context_builder=ContextBuilder(),
        provider=_make_sync_provider(max_context_tokens=4096),
        current_message={"role": "user", "content": "直接告诉我点积定义"},
        session_byte_budget=80,
    )
    assert local_fb_diag["degraded_to_safe_fallback"] is True
    assert local_fb_diag["fallback_reason"] == "local_session_tier0_overflow"
    assert "安全降级边界" in local_fb_prompt


@pytest.mark.asyncio
async def test_d10_g7_decision_id_and_trim_diagnostics_persisted_in_chat_turn():
    session_ctx = _sample_session_context(
        move="worked_example",
        questions=1,
        decision_id="dec-g7-pair-42",
        action_id="act-g7-pair-42",
        context_version="ctx-g7-v9",
    )
    stream_provider = _RecordingStreamProvider(max_context_tokens=1600, chunks=["这是演示回复。"])

    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        mat = Material(
            user_id=user_id,
            title="长教材资料",
            file_type="txt",
            content="UNIQUE_PERSISTED_MATERIAL_PROSE：" + ("向量检索原理与距离度量详解。" * 150),
            content_status="full",
        )
        conv = ChatConversation(user_id=user_id, title="G7 配对测试会话")
        db.add_all([mat, conv])
        await db.commit()
        conv_id = conv.id
        mat_id = mat.id

        saved_diagnostics_capture: list[dict] = []

        async def _capture_save_progress(*, context_diagnostics=None, **_kwargs):
            if context_diagnostics is not None:
                saved_diagnostics_capture.append(context_diagnostics)
            return {
                "existed": False,
                "content": "",
                "status": "streaming",
                "should_auto_title": False,
                "provisional_title": "G7 配对测试会话",
                "chapter_id": None,
                "material_id": None,
            }

        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=stream_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": False})),
            patch("app.routers.chat.save_chat_progress", AsyncMock(side_effect=_capture_save_progress)),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
        ):
            resp = await chat_send(
                ChatRequest(
                    message="结合长教材资料讲讲点积",
                    conversation_id=conv_id,
                    material_ids=[mat_id],
                    chat_mode="coach",
                ),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
            _ = [c async for c in resp.body_iterator]

    assert len(saved_diagnostics_capture) == 1
    persisted = saved_diagnostics_capture[0]
    assert persisted["decision_id"] == "dec-g7-pair-42"
    assert persisted["action_id"] == "act-g7-pair-42"
    assert persisted["context_version"] == "ctx-g7-v9"
    pa = persisted["prompt_assembly"]
    assert pa["decision_id"] == "dec-g7-pair-42"
    assert pa["action_id"] == "act-g7-pair-42"
    assert pa["context_version"] == "ctx-g7-v9"
    assert pa["teaching_move"] == "worked_example"
    assert isinstance(pa["trims"], list) and len(pa["trims"]) > 0
    # Strictly content-free persisted diagnostics!
    assert "UNIQUE_PERSISTED_MATERIAL_PROSE" not in json.dumps(persisted, ensure_ascii=False)


@pytest.mark.asyncio
async def test_d09_streaming_run_turn_tool_gating_and_direct_answer_restriction():
    """Verify streaming run_turn path mounts only enabled tools on worked_example and zero tools on answer_directly."""
    from app.services.tool_registry import COACH_READ_TOOLS

    subset_tools = {
        "present_mindmap": COACH_READ_TOOLS["present_mindmap"],
        "trace_concept_graph": COACH_READ_TOOLS["trace_concept_graph"],
    }
    captured_prompts: dict[str, str] = {}
    runtime_tools = {}

    async def _fake_run_turn(*, system_prompt="", **_kwargs):
        captured_prompts["last"] = system_prompt
        runtime_tools["last"] = set(_kwargs["enabled_tools"])
        yield "工具流式回复。"

    fake_route = SimpleNamespace(source="test", use_tools=True, auto_retrieve=False, attempts=1)

    for label, move, allow_q, user_msg in (
        ("worked_example", "worked_example", 1, "画个导图帮我理解向量检索"),
        ("answer_directly", "answer_directly", 0, "直接告诉我什么是点积，不要提问"),
        ("independent_check", "independent_check", 1, "接着学"),
    ):
        session_ctx = _sample_session_context(move=move, questions=allow_q)
        if move == 'independent_check':
            session_ctx.update(recommended_next_step={'kind':'take_retest', 'retest_id':5},
                               action_route='/practice/22?evaluation=3&retest_id=5')
        stream_provider = _RecordingStreamProvider(max_context_tokens=8192, supports_tools=True)
        async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
            with (
                patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=stream_provider)),
                patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
                patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": False})),
                patch("app.ai.turn_runtime.plan_runtime_route", AsyncMock(return_value=fake_route)),
                patch("app.ai.turn_runtime.run_turn", side_effect=_fake_run_turn),
                patch("app.services.tool_registry.coach_tools_for_skill", return_value=subset_tools),
                patch("app.ai.tool_compat.tool_available", return_value=True),
                patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
                patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            ):
                resp = await chat_send(
                    ChatRequest(message=user_msg, chat_mode="coach"),
                    db=db,
                    current_user=SimpleNamespace(id=user_id),
                )
                chunks = [c async for c in resp.body_iterator]
            assert any("工具流式回复" in c for c in chunks)
            captured_prompts[label] = captured_prompts["last"]
            if move == 'independent_check':
                assert not runtime_tools['last']
                assert '/practice/22?evaluation=3&retest_id=5' in captured_prompts[label]

    worked = captured_prompts["worked_example"]
    assert TOOL_POLICY_MODULES["mindmap"] in worked
    assert TOOL_POLICY_MODULES["concept_graph"] in worked
    assert TOOL_POLICY_MODULES["roadmap_draft"] not in worked
    assert TOOL_POLICY_MODULES["anchor_case"] not in worked
    _assert_no_internal_leaks(worked)

    direct = captured_prompts["answer_directly"]
    assert MOVE_POLICY_MODULES["answer_directly"] in direct
    assert "本轮追问上限：0" in direct
    for mod_text in TOOL_POLICY_MODULES.values():
        assert mod_text not in direct
    _assert_no_internal_leaks(direct)
    _assert_no_classroom_bloat(direct)


@pytest.mark.asyncio
async def test_d10_conversation_digest_reassembles_as_tier2_and_blocks_retest_spoiler():
    """When prepare_context_window appends a digest, chat.py re-assembles as Tier 2 and re-verifies invariants."""
    # 1. Normal worked_example: digest survives as Tier 2 while Tier 3 drops under tight budget.
    session_ctx = _sample_session_context(move="worked_example", questions=1)
    digest_text = "\n[较早对话的 AI 累计摘要]\n用户已经掌握点积几何投影含义。\n[/较早对话的 AI 累计摘要]"

    async def _append_digest(_db, _uid, _cid, _hist, current, sys_prompt, _prov, **_kw):
        return [current], sys_prompt + digest_text, 2

    provider = _make_sync_provider(max_context_tokens=1600)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=session_ctx)),
            patch("app.services.coach_chat_store.prepare_context_window", AsyncMock(side_effect=_append_digest)),
        ):
            await chat_send_sync(
                ChatRequest(message="继续推导余弦相似度", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    prompt = provider.chat.call_args.kwargs["system_prompt"]
    assert "用户已经掌握点积几何投影含义" in prompt
    _assert_no_internal_leaks(prompt)

    # 2. Independent check: if an older conversation digest contains a spoiler ("参考答案：..."),
    # pass-2 verify_assembled_prompt MUST catch it and degrade to safe fallback!
    retest_ctx = _sample_session_context(move="independent_check", questions=1)
    spoiler_digest = "\n[较早对话的 AI 累计摘要]\n参考答案：SECRET_FROM_OLD_DIGEST_999\n[/较早对话的 AI 累计摘要]"

    async def _append_spoiler_digest(_db, _uid, _cid, _hist, current, sys_prompt, _prov, **_kw):
        return [current], sys_prompt + spoiler_digest, 2

    retest_provider = _make_sync_provider(max_context_tokens=4096)
    async with evaluation_account("zh-CN", "kind-mentor", "普通学习记录") as (db, user_id):
        with (
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=retest_provider)),
            patch("app.routers.chat.build_learning_session_context", AsyncMock(return_value=retest_ctx)),
            patch("app.services.coach_chat_store.prepare_context_window", AsyncMock(side_effect=_append_spoiler_digest)),
        ):
            await chat_send_sync(
                ChatRequest(message="开始独立复测", chat_mode="coach"),
                db=db,
                current_user=SimpleNamespace(id=user_id),
            )
    retest_prompt = retest_provider.chat.call_args.kwargs["system_prompt"]
    assert "SECRET_FROM_OLD_DIGEST_999" not in retest_prompt
    assert "参考答案" not in retest_prompt
    assert "安全降级边界" in retest_prompt

