"""Tier-1 pure unit tests for G2 PromptAssembler and Open-Ended L1/L1.5 Evidence & Review Triage.

Zero DB, zero LLM, zero network, zero implicit clocks. Covers D06, D07, D08, D09, D10,
all 4 L1.5 <-> L2 orthogonal combinations, intent-based mode routing, and G5/B review triage.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import unittest

from app.services.context_builder import estimate_tokens
from app.services.open_learning_evidence import (
    ALL_UNDERSTANDING_FACETS,
    FacetObservation,
    OpenEvidenceRecord,
    ReviewTriageEvent,
    RubricPointInput,
    WrongQuestionProgressInput,
    aggregate_l15_facets,
    assess_l15_l2_orthogonality,
    classify_open_learning_mode,
    classify_review_triage,
    compute_wrong_question_metrics,
    derive_open_teaching_signal,
    derive_wrong_question_progress,
    evaluate_l1_rubric_points,
    merge_evidence_events,
)
from app.services.prompt_assembler import (
    CORE_BOUNDARY_RULES,
    DEFAULT_SESSION_CONTEXT_BYTE_BUDGET,
    MOVE_POLICY_MODULES,
    RESTRICTED_TOOL_MOVES,
    TOOL_POLICY_MODULES,
    AssembledPrompt,
    PromptAssembler,
    PromptFragment,
    trim_session_context,
    verify_assembled_prompt,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)


class PromptAssemblerD09Tests(unittest.TestCase):
    """D09: modular move slicing, tool gating, small-context support, invariant verification."""

    def setUp(self) -> None:
        self.assembler = PromptAssembler()

    def test_all_eleven_canonical_moves_assemble_and_pass_invariants(self) -> None:
        expected_moves = {
            "answer_directly",
            "pause",
            "short_example",
            "worked_example",
            "contrastive_examples",
            "prerequisite_probe",
            "fade_support",
            "spaced_transfer",
            "active_recall",
            "independent_check",
            "exploratory_discussion",
        }
        self.assertEqual(set(MOVE_POLICY_MODULES.keys()), expected_moves)
        self.assertEqual(
            set(TOOL_POLICY_MODULES.keys()),
            {"mindmap", "concept_graph", "roadmap_draft", "anchor_case", "material_image", "practice_feedback"},
        )

        for move in expected_moves:
            allow_q = 0 if move in ("answer_directly", "pause") else 1
            assembled = self.assembler.assemble(
                teaching_move=move,
                allow_questions=allow_q,
                enabled_tools=("mindmap", "anchor_case", "practice_feedback"),
                decision_id=f"dec-{move}",
            )
            check = verify_assembled_prompt(
                assembled,
                teaching_move=move,
                allow_questions=allow_q,
            )
            self.assertTrue(check.ok, msg=f"move={move} violations={check.violations}")
            self.assertFalse(assembled.degraded_to_safe_fallback)
            self.assertIn(CORE_BOUNDARY_RULES, assembled.system_prompt)
            self.assertEqual(assembled.decision_id, f"dec-{move}")

    def test_answer_directly_has_zero_questions_and_no_classroom_or_tool_bloat(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="answer_directly",
            allow_questions=3,  # Must be clamped to 0 for answer_directly
            enabled_tools=tuple(TOOL_POLICY_MODULES.keys()),
            fragments=(
                PromptFragment(
                    name="optional_counterexample",
                    tier=3,
                    source="notes:probe",
                    content="请思考反例：为什么点积不是向量？",
                ),
            ),
            session_context={
                "scope_status": "resolved",
                "goal_summary": {"id": 1, "title": "线性代数"},
                "recommended_next_step": {"kind": "continue_task"},
                "lesson_plan": {
                    "estimated_minutes": 15,
                    "focus": "矩阵乘法",
                    "week": "本周主攻线性变换",
                    "month": "本月学完线代",
                    "deferred": False,
                },
                "optional_counterexample": {"probe_id": 7, "question": "点积满足结合律吗？"},
            },
        )
        self.assertEqual(assembled.allow_questions, 0)
        self.assertEqual(assembled.mounted_tools, ())
        for bloat in ("present_mindmap", "trace_concept_graph", "prepare_roadmap_changes", "主线演进案例", "点积满足结合律吗"):
            self.assertNotIn(bloat, assembled.system_prompt)
        check = verify_assembled_prompt(assembled, teaching_move="answer_directly", allow_questions=0)
        self.assertTrue(check.ok, msg=check.violations)

    def test_pause_preserves_checkpoint_with_zero_questions_and_no_tools(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="pause",
            allow_questions=2,
            enabled_tools=("mindmap", "practice_feedback", "anchor_case"),
            checkpoint_summary="停在向量点积的几何投影解释之前",
        )
        self.assertEqual(assembled.allow_questions, 0)
        self.assertEqual(assembled.mounted_tools, ())
        self.assertIn("停在向量点积的几何投影解释之前", assembled.system_prompt)
        check = verify_assembled_prompt(assembled, teaching_move="pause", allow_questions=0)
        self.assertTrue(check.ok, msg=check.violations)

    def test_independent_check_blocks_tools_hints_worked_examples_and_answer_keys(self) -> None:
        secret_answer = "SECRET_RET_42_COSINE_SIMILARITY"
        assembled = self.assembler.assemble(
            teaching_move="independent_check",
            allow_questions=1,
            enabled_tools=("mindmap", "anchor_case", "practice_feedback"),
            fragments=(
                PromptFragment(
                    name="bound_question",
                    tier=1,
                    source="retest:99",
                    content="绑定复测题：给定向量 a=(1,2), b=(3,4)，求它们的点积并说明几何意义。",
                ),
                PromptFragment(
                    name="answer_key_leak",
                    tier=2,
                    source="retest:answer_key",
                    content=f"参考答案：{secret_answer}",
                ),
                PromptFragment(
                    name="worked_example_leak",
                    tier=2,
                    source="lesson:worked_example",
                    content="完整示范：先算 1*3 + 2*4 = 11。",
                ),
            ),
            session_context={
                "scope_status": "resolved",
                "goal_summary": {"id": 1, "title": "线性代数"},
                "recommended_next_step": {"kind": "take_retest", "retest_id": 99},
                "answer_key": secret_answer,
                "hints": ["先对应分量相乘"],
                "optional_counterexample": {"question": "如果是三维向量呢？"},
            },
        )
        self.assertEqual(assembled.mounted_tools, ())
        self.assertNotIn(secret_answer, assembled.system_prompt)
        self.assertNotIn("先对应分量相乘", assembled.system_prompt)
        self.assertNotIn("完整示范", assembled.system_prompt)
        self.assertIn("给定向量 a=(1,2), b=(3,4)", assembled.system_prompt)

        check = verify_assembled_prompt(
            assembled,
            teaching_move="independent_check",
            allow_questions=1,
            forbidden_substrings=(secret_answer,),
        )
        self.assertTrue(check.ok, msg=check.violations)

        # Verify invariant checker catches a manually tainted prompt carrying an answer key or raw strategy name.
        tainted = AssembledPrompt(
            system_prompt=assembled.system_prompt + f"\n参考答案：{secret_answer}\nteaching_move=independent_check",
            teaching_move="independent_check",
            allow_questions=1,
            decision_id="dec-bad",
            included_fragments=assembled.included_fragments,
            trimmed_fragments=(),
            dropped_fragments=(),
            mounted_tools=(),
            diagnostics=(),
            token_budget=4096,
            estimated_tokens=500,
            session_byte_budget=4096,
            session_bytes=0,
            degraded_to_safe_fallback=False,
        )
        bad_check = verify_assembled_prompt(
            tainted,
            teaching_move="independent_check",
            allow_questions=1,
            forbidden_substrings=(secret_answer,),
        )
        self.assertFalse(bad_check.ok)
        self.assertTrue(bad_check.should_fallback)
        self.assertTrue(any(v.startswith("independent_check_spoiler:") for v in bad_check.violations))
        self.assertTrue(any(v.startswith("forbidden_substring_leaked:") for v in bad_check.violations))
        self.assertTrue(any(v.startswith("leaked_internal_identifier:") for v in bad_check.violations))
        # Violation log must never echo the secret answer itself.
        self.assertNotIn(secret_answer, " ".join(bad_check.violations))

    def test_exploratory_discussion_allows_open_tradeoffs_without_rubric_forcing(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="exploratory_discussion",
            allow_questions=1,
            enabled_tools=("concept_graph",),
        )
        self.assertEqual(assembled.mounted_tools, ("concept_graph",))
        self.assertIn("不强行套用 2~3 条标准要点打分", assembled.system_prompt)
        self.assertIn("不把合理工程分歧判错", assembled.system_prompt)
        check = verify_assembled_prompt(assembled, teaching_move="exploratory_discussion", allow_questions=1)
        self.assertTrue(check.ok, msg=check.violations)

    def test_small_context_model_slicing_keeps_core_and_fits_tight_budget(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="short_example",
            allow_questions=0,
            enabled_tools=("mindmap", "anchor_case"),
            token_budget=500,
            scope_label="向量检索",
            user_intent_summary="只有 5 分钟看个短例",
            checkpoint_summary="刚区分精确编号与语义查询",
            fragments=(
                PromptFragment(
                    name="source_excerpt",
                    tier=2,
                    source="material:1#p1",
                    content="资料原文：" + ("向量检索适合语义召回，精确编号需要倒排索引。" * 30),
                    truncatable=True,
                    min_tokens=40,
                ),
                PromptFragment(
                    name="persona_flourish",
                    tier=3,
                    source="persona:voice",
                    content="使用轻松幽默的文学比喻展开三段开场白。" * 10,
                ),
            ),
        )
        self.assertFalse(assembled.degraded_to_safe_fallback)
        self.assertLessEqual(assembled.estimated_tokens, 500)
        self.assertIn("persona_flourish", assembled.dropped_fragments)
        check = verify_assembled_prompt(assembled, teaching_move="short_example", allow_questions=0)
        self.assertTrue(check.ok, msg=check.violations)


class PromptAssemblerD10BudgetTests(unittest.TestCase):
    """D10: local 4096B budget, total token budget, Tier-3-before-Tier-2, counterexample logging, safe fallback."""

    def setUp(self) -> None:
        self.assembler = PromptAssembler()

    def test_local_session_only_counterexample_dropped_is_explicitly_logged(self) -> None:
        # Construct a snapshot that exceeds 4096 bytes ONLY because of optional_counterexample.
        base_snapshot = {
            "scope_status": "resolved",
            "goal_summary": {"id": 1, "title": "线性代数"},
            "recommended_next_step": {"kind": "resume_handoff", "goal_id": 1},
            "teaching_resume": {
                "goal_id": 1,
                "study_date": "2026-12-12",
                "version": "v1",
                "checkpoint_summary": "点积计算步骤已讲清，下一步检查方向夹角条件。",
            },
            "lesson_plan": {
                "estimated_minutes": 15,
                "focus": "点积几何意义",
                "week": "周计划：" + ("线性代数向量空间与内积应用。" * 80),
                "month": "月计划：完成线性代数基础模块。",
                "deferred": False,
            },
        }
        base_bytes = len(json.dumps(base_snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLess(base_bytes, DEFAULT_SESSION_CONTEXT_BYTE_BUDGET - 40)

        # Pad optional_counterexample so total exceeds 4096 bytes, yet dropping ONLY it restores <= 4096 bytes.
        pad_needed = (DEFAULT_SESSION_CONTEXT_BYTE_BUDGET - base_bytes) + 120
        sentinel_secret = "RAW_PROBE_SENTINEL_DO_NOT_LOG"
        snapshot = {
            **base_snapshot,
            "optional_counterexample": {
                "probe_id": 101,
                "question": sentinel_secret + ("反例问题补充说明" * (pad_needed // 20)),
            },
        }
        res = trim_session_context(snapshot, byte_budget=DEFAULT_SESSION_CONTEXT_BYTE_BUDGET)
        self.assertTrue(res.truncated)
        self.assertFalse(res.degraded_to_safe_fallback)
        self.assertLessEqual(res.final_bytes, DEFAULT_SESSION_CONTEXT_BYTE_BUDGET)
        self.assertNotIn("optional_counterexample", res.snapshot)
        # Week/month plans remained untouched because dropping optional_counterexample alone was enough!
        self.assertIn("week", res.snapshot["lesson_plan"])
        self.assertIn("month", res.snapshot["lesson_plan"])

        dropped_fields = [d.field for d in res.diagnostics if d.status == "dropped"]
        self.assertEqual(dropped_fields, ["session.optional_counterexample"])
        # Diagnostics must NEVER store raw user/material text.
        diag_blob = json.dumps([d.to_dict() for d in res.diagnostics], ensure_ascii=False)
        self.assertNotIn(sentinel_secret, diag_blob)

    def test_local_session_long_chinese_handoff_week_month_and_refs_preserve_core_and_log_layers(self) -> None:
        sentinel_text = "SENSITIVE_HANDOFF_BODY_TEXT_XYZ"
        snapshot = {
            "scope_status": "resolved",
            "user_intent": "继续学习向量点积",
            "goal_summary": {"id": 5, "title": "线性代数"},
            "recommended_next_step": {"kind": "resume_handoff", "goal_id": 5},
            "teaching_resume": {
                "goal_id": 5,
                "study_date": "2026-12-12",
                "version": "v2",
                "checkpoint_summary": "核心断点：先乘后加已讲清，下一步看夹角余弦。" + ("中文交接细节补充。" * 320),
                "background": sentinel_text + ("很长的历史背景描述。" * 100),
            },
            "lesson_plan": {
                "estimated_minutes": 20,
                "focus": "向量点积与正交性",
                "week": "本周计划：" + ("练习内积、投影与正交分解。" * 80),
                "month": "本月计划：" + ("完成矩阵分解与特征值专题。" * 80),
                "deferred": False,
            },
            "optional_counterexample": {"probe_id": 3, "question": "两个非零向量点积为零说明什么？"},
            "suspected_gaps": [f"缺口条目-{i}-说明文字" for i in range(25)],
            "source_refs": [f"chapter:3#paragraph:{i}" for i in range(30)],
        }
        res = trim_session_context(snapshot, byte_budget=DEFAULT_SESSION_CONTEXT_BYTE_BUDGET)
        self.assertTrue(res.truncated)
        self.assertFalse(res.degraded_to_safe_fallback)
        self.assertLessEqual(res.final_bytes, DEFAULT_SESSION_CONTEXT_BYTE_BUDGET)
        self.assertEqual(res.snapshot["user_intent"], "继续学习向量点积")
        self.assertIn("核心断点：先乘后加已讲清", res.snapshot["teaching_resume"]["checkpoint_summary"])
        dropped_fields = {d.field for d in res.diagnostics if d.status == "dropped"}
        self.assertIn("session.optional_counterexample", dropped_fields)
        self.assertIn("session.lesson_plan.week", dropped_fields)
        self.assertIn("session.lesson_plan.month", dropped_fields)
        # Never leak raw text in diagnostics
        diag_blob = json.dumps([d.to_dict() for d in res.diagnostics], ensure_ascii=False)
        self.assertNotIn(sentinel_text, diag_blob)

    def test_total_model_budget_drops_tier3_before_trimming_tier2_and_logs_only_counterexample_drop(self) -> None:
        t2_excerpt = PromptFragment(
            name="source_excerpt",
            tier=2,
            source="material:1#p2",
            content="教材原文：两个向量的点积等于对应分量相乘再求和，几何上等于模长乘积再乘以夹角余弦。",
            truncatable=True,
            min_tokens=30,
        )
        t3_counter = PromptFragment(
            name="optional_counterexample",
            tier=3,
            source="notes:probe:9",
            content="可选反例：" + ("如果把三维向量点积结果当成三维向量会怎样？" * 6),
            truncatable=False,
        )

        # Measure exact size needed for Tier 0 + Tier 1 + Tier 2 so ONLY Tier 3 counterexample overflows.
        full = self.assembler.assemble(
            teaching_move="worked_example",
            allow_questions=1,
            fragments=(t2_excerpt, t3_counter),
            token_budget=4096,
        )
        self.assertIn("optional_counterexample", full.included_fragments)
        self.assertIn("source_excerpt", full.included_fragments)

        t3_cost = estimate_tokens(t3_counter.content)
        tight_only_t3_budget = full.estimated_tokens - (t3_cost // 2)
        only_t3_dropped = self.assembler.assemble(
            teaching_move="worked_example",
            allow_questions=1,
            fragments=(t2_excerpt, t3_counter),
            token_budget=tight_only_t3_budget,
        )
        self.assertFalse(only_t3_dropped.degraded_to_safe_fallback)
        self.assertIn("source_excerpt", only_t3_dropped.included_fragments)
        self.assertNotIn("source_excerpt", only_t3_dropped.trimmed_fragments)
        self.assertEqual(only_t3_dropped.dropped_fragments, ("optional_counterexample",))
        counter_diags = [d for d in only_t3_dropped.diagnostics if d.field == "optional_counterexample"]
        self.assertEqual(len(counter_diags), 1)
        self.assertEqual(counter_diags[0].status, "dropped")
        self.assertEqual(counter_diags[0].tier, 3)

        # Press budget further so Tier 2 must be trimmed -> Tier 3 MUST be dropped first with explicit reason.
        long_t2 = PromptFragment(
            name="long_source_excerpt",
            tier=2,
            source="material:1#p3",
            content="权威教材摘录：" + ("对应分量相乘再求和，几何意义关联投影与夹角余弦。" * 25),
            truncatable=True,
            min_tokens=30,
        )
        t3_weekly = PromptFragment(
            name="weekly_monthly_background",
            tier=3,
            source="plan:week",
            content="本周重点：完成线性代数内积章节复习。",
        )
        squeezed = self.assembler.assemble(
            teaching_move="worked_example",
            allow_questions=1,
            fragments=(long_t2, t3_counter, t3_weekly),
            token_budget=420,
        )
        self.assertFalse(squeezed.degraded_to_safe_fallback)
        self.assertLessEqual(squeezed.estimated_tokens, 420)
        self.assertIn("long_source_excerpt", squeezed.trimmed_fragments)
        self.assertIn("optional_counterexample", squeezed.dropped_fragments)
        self.assertIn("weekly_monthly_background", squeezed.dropped_fragments)
        for name in ("optional_counterexample", "weekly_monthly_background"):
            d = next(item for item in squeezed.diagnostics if item.field == name)
            self.assertEqual(d.status, "dropped")
            self.assertEqual(d.reason, "tier3_dropped_before_tier2_trim")

    def test_tier0_required_overflow_triggers_safe_fallback_preserving_scope_intent_checkpoint(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="independent_check",
            allow_questions=1,
            token_budget=95,  # Too small to hold required Tier 0 CORE_BOUNDARY_RULES + constraints
            scope_label="线性代数",
            user_intent_summary="独立完成点积复测",
            checkpoint_summary="刚完成前置练习",
        )
        self.assertTrue(assembled.degraded_to_safe_fallback)
        self.assertEqual(assembled.fallback_reason, "tier0_required_budget_exceeded")
        self.assertEqual(assembled.mounted_tools, ())
        self.assertIn("安全降级边界", assembled.system_prompt)
        self.assertIn("不给提示", assembled.system_prompt)
        check = verify_assembled_prompt(assembled, teaching_move="independent_check", allow_questions=1)
        self.assertTrue(check.ok, msg=check.violations)
        self.assertTrue(check.should_fallback)

    def test_local_session_extreme_overflow_triggers_safe_fallback(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="answer_directly",
            allow_questions=0,
            session_byte_budget=40,  # Impossible for even minimal JSON core snapshot
            session_context={
                "scope_status": "resolved",
                "user_intent": "直接回答向量点积定义",
                "goal_summary": {"id": 1, "title": "线性代数"},
                "teaching_resume": {"goal_id": 1, "checkpoint_summary": "点积基础"},
            },
        )
        self.assertTrue(assembled.degraded_to_safe_fallback)
        self.assertEqual(assembled.fallback_reason, "local_session_tier0_overflow")
        self.assertEqual(assembled.allow_questions, 0)
        self.assertEqual(assembled.mounted_tools, ())

    def test_long_checkpoint_in_session_context_still_preserves_tier1_move_policy_on_small_model(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="contrastive_examples",
            allow_questions=1,
            token_budget=480,
            session_context={
                "scope_status": "resolved",
                "user_intent": "继续学点积",
                "goal_summary": {"id": 1, "title": "线性代数"},
                "teaching_resume": {
                    "goal_id": 1,
                    "study_date": "2026-12-12",
                    "version": "v1",
                    "checkpoint_summary": "核心断点：刚才把相乘相加顺序说反。" + ("详细回顾内容。" * 80),
                },
            },
        )
        self.assertFalse(assembled.degraded_to_safe_fallback)
        self.assertLessEqual(assembled.estimated_tokens, 480)
        self.assertIn("move_policy", assembled.included_fragments)
        self.assertIn("session_scope_and_checkpoint", assembled.trimmed_fragments)
        self.assertIn("核心断点：刚才把相乘相加顺序说反", assembled.system_prompt)
        check = verify_assembled_prompt(assembled, teaching_move="contrastive_examples", allow_questions=1)
        self.assertTrue(check.ok, msg=check.violations)

    def test_empty_session_context_keeps_explicit_scope_and_contradictory_question_limit_is_caught(self) -> None:
        assembled = self.assembler.assemble(
            teaching_move="answer_directly",
            allow_questions=0,
            session_context={},
            scope_label="法语发音",
            checkpoint_summary="停在鼻化元音对比",
        )
        self.assertIn("法语发音", assembled.system_prompt)
        self.assertIn("停在鼻化元音对比", assembled.system_prompt)
        bad = AssembledPrompt(
            system_prompt=assembled.system_prompt + "\n本轮追问上限：2",
            teaching_move="answer_directly",
            allow_questions=0,
            decision_id=None,
            included_fragments=assembled.included_fragments,
            trimmed_fragments=(),
            dropped_fragments=(),
            mounted_tools=(),
            diagnostics=(),
            token_budget=4096,
            estimated_tokens=300,
            session_byte_budget=4096,
            session_bytes=2,
            degraded_to_safe_fallback=False,
        )
        check = verify_assembled_prompt(bad, teaching_move="answer_directly", allow_questions=0)
        self.assertFalse(check.ok)
        self.assertIn("contradictory_question_limit_in_prompt", check.violations)


class OpenLearningModeAndL1D06Tests(unittest.TestCase):
    """D06: intent-based routing (never file extension) + L1 rubric point invariants."""

    def test_mode_routing_uses_task_intent_not_file_extension(self) -> None:
        # Open architecture tradeoff stays exploratory regardless of file extension.
        for ext in (".pdf", ".py", ".md", ".txt", None):
            decision = classify_open_learning_mode("缓存一致性怎么选", file_extension=ext)
            self.assertEqual(decision.mode, "exploratory_open", msg=f"ext={ext}")
            self.assertFalse(decision.enforce_rubric_points)
            self.assertTrue(decision.allow_open_disagreement)

        # Paper reading / codebase architecture stay exploratory.
        self.assertEqual(
            classify_open_learning_mode("读这篇论文时，实验结论有哪些争议？", file_extension=".pdf").mode,
            "exploratory_open",
        )
        self.assertEqual(
            classify_open_learning_mode("看看这个源码的架构设计思路", file_extension=".py").mode,
            "exploratory_open",
        )

        # Explicit verification of proof, code behavior, or textbook concept routes to verifiable_textbook
        # regardless of file extension!
        for ext in (".pdf", ".py", ".md", None):
            d_concept = classify_open_learning_mode("解释向量点积", file_extension=ext)
            self.assertEqual(d_concept.mode, "verifiable_textbook", msg=f"ext={ext}")
            self.assertTrue(d_concept.enforce_rubric_points)

        d_proof = classify_open_learning_mode("帮我核对这篇论文第 3 步证明对不对", file_extension=".pdf")
        self.assertEqual(d_proof.mode, "verifiable_textbook")
        self.assertTrue(d_proof.explicit_verification_requested)

        d_code = classify_open_learning_mode("检查这段源码在空列表时的返回行为是否正确", file_extension=".py")
        self.assertEqual(d_code.mode, "verifiable_textbook")
        self.assertTrue(d_code.explicit_verification_requested)

        # Explicit task_intent overrides cleanly.
        self.assertEqual(
            classify_open_learning_mode("看看这里", task_intent="verify_proof", file_extension=".md").mode,
            "verifiable_textbook",
        )
        self.assertEqual(
            classify_open_learning_mode("解释向量点积", task_intent="architecture_discussion").mode,
            "exploratory_open",
        )

    def test_l1_omitted_is_never_contradicted(self) -> None:
        res = evaluate_l1_rubric_points(
            (
                RubricPointInput(point_id="p1", label="对应分量相乘求和", raw_status="covered", source_ref="ch1#p2"),
                RubricPointInput(point_id="p2", label="夹角余弦条件", raw_status="omitted", source_ref="ch1#p3"),
            ),
            mode="verifiable_textbook",
            has_verifiable_reference=True,
        )
        self.assertEqual(res.overall_outcome, "partial")
        self.assertEqual(res.covered_point_ids, ("p1",))
        self.assertEqual(res.omitted_point_ids, ("p2",))
        self.assertEqual(res.contradicted_point_ids, ())
        self.assertEqual(res.next_focus_point_ids, ("p2",))
        p2 = next(p for p in res.points if p.point_id == "p2")
        self.assertEqual(p2.status, "omitted")
        self.assertFalse(p2.counts_as_error)
        self.assertTrue(res.does_not_alter_l2_or_fsrs)

    def test_l1_quote_only_and_keyword_only_cannot_certify_covered(self) -> None:
        res = evaluate_l1_rubric_points(
            (
                RubricPointInput(
                    point_id="q1",
                    label="点积定义",
                    raw_status="covered",
                    source_ref="ch1#p2",
                    quote_only=True,
                ),
                RubricPointInput(
                    point_id="k1",
                    label="正交条件",
                    raw_status="covered",
                    source_ref="ch1#p4",
                    keyword_only=True,
                ),
            ),
            mode="verifiable_textbook",
            has_verifiable_reference=True,
        )
        self.assertEqual(res.covered_point_ids, ())
        self.assertEqual(res.overall_outcome, "partial")
        for pt in res.points:
            self.assertEqual(pt.status, "partial")
            self.assertFalse(pt.counts_as_understood)
            self.assertFalse(pt.counts_as_error)
            self.assertIsNotNone(pt.downgraded_reason)

    def test_l1_missing_or_ungrounded_reference_stays_unknown_and_disallows_durable_diagnosis(self) -> None:
        res_no_ref = evaluate_l1_rubric_points(
            (
                RubricPointInput(
                    point_id="u1",
                    label="未核对要点",
                    raw_status="contradicted",
                    has_source_grounding=False,
                ),
            ),
            mode="verifiable_textbook",
            has_verifiable_reference=False,
        )
        self.assertEqual(res_no_ref.overall_outcome, "unknown")
        self.assertFalse(res_no_ref.durable_diagnostic_allowed)
        self.assertEqual(res_no_ref.unknown_point_ids, ("u1",))
        self.assertFalse(res_no_ref.points[0].counts_as_error)

    def test_l1_exploratory_mode_never_penalizes_reasonable_engineering_disagreement(self) -> None:
        res = evaluate_l1_rubric_points(
            (
                RubricPointInput(point_id="e1", label="强一致 vs 最终一致", raw_status="contradicted"),
            ),
            mode="exploratory_open",
            reasonable_disagreement=True,
        )
        self.assertEqual(res.overall_outcome, "unknown")
        self.assertFalse(res.durable_diagnostic_allowed)
        self.assertFalse(res.points[0].counts_as_error)
        self.assertIn("reasonable_disagreement_preserved", res.notes)


class L15DeepUnderstandingAndOrthogonalityTests(unittest.TestCase):
    """L1.5 facets, learner-only attribution, 24h delayed explanation, and all 4 orthogonal combos."""

    def test_model_attributed_explanations_are_never_credited_to_learner(self) -> None:
        obs = (
            FacetObservation(
                facet="mechanism",
                verdict="covered",
                attributed_to="model",
                event_id="ev-m1",
                turn_seq=1,
                observed_at=T0,
                hint_exposure="none",
            ),
            FacetObservation(
                facet="conditions",
                verdict="covered",
                attributed_to="model",
                event_id="ev-m2",
                turn_seq=2,
                observed_at=T0 + timedelta(minutes=2),
                hint_exposure="none",
            ),
            FacetObservation(
                facet="mechanism",
                verdict="partial",
                attributed_to="learner",
                event_id="ev-l1",
                turn_seq=3,
                observed_at=T0 + timedelta(minutes=5),
                hint_exposure="light",
            ),
        )
        summary = aggregate_l15_facets(obs)
        self.assertEqual(summary.ignored_model_attributed_count, 2)
        self.assertEqual(summary.covered_facets, {})
        self.assertIn("mechanism", summary.partial_facets)
        self.assertEqual(summary.partial_facets["mechanism"].event_id, "ev-l1")
        self.assertEqual(summary.uncovered_facets, ALL_UNDERSTANDING_FACETS)
        self.assertTrue(summary.does_not_alter_l2_or_fsrs)

    def test_cross_turn_cross_day_aggregation_preserves_provenance_and_detects_24h_delayed_explanation(self) -> None:
        day1 = T0
        day2_too_early = T0 + timedelta(hours=23, minutes=59)
        day2_ok = T0 + timedelta(hours=24, minutes=5)

        # Earlier than 24h does not qualify.
        early_summary = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-1",
                    turn_seq=1,
                    observed_at=day1,
                    hint_exposure="light",
                    criterion_version="rubric-v1",
                ),
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-2",
                    turn_seq=2,
                    observed_at=day2_too_early,
                    hint_exposure="none",
                    criterion_version="rubric-v2",
                ),
            )
        )
        self.assertFalse(early_summary.delayed_explanation_24h)

        # >= 24h WITH hint does not qualify.
        hinted_delayed = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-1",
                    turn_seq=1,
                    observed_at=day1,
                    hint_exposure="none",
                ),
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-2",
                    turn_seq=2,
                    observed_at=day2_ok,
                    hint_exposure="light",
                ),
            )
        )
        self.assertFalse(hinted_delayed.delayed_explanation_24h)

        # >= 24h unassisted re-explanation qualifies AND preserves per-facet provenance across days!
        summary = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-d1-mech",
                    turn_seq=1,
                    observed_at=day1,
                    hint_exposure="light",
                    criterion_version="rubric-v1",
                ),
                FacetObservation(
                    facet="conditions",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-d1-cond",
                    turn_seq=2,
                    observed_at=day1 + timedelta(minutes=10),
                    hint_exposure="none",
                    criterion_version="rubric-v1",
                ),
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-d2-mech",
                    turn_seq=5,
                    observed_at=day2_ok,
                    hint_exposure="none",
                    criterion_version="rubric-v2",
                ),
            )
        )
        self.assertTrue(summary.delayed_explanation_24h)
        self.assertEqual(summary.delayed_facets, ("mechanism",))
        self.assertEqual(summary.covered_facets["mechanism"].event_id, "ev-d2-mech")
        self.assertEqual(summary.covered_facets["mechanism"].turn_seq, 5)
        self.assertEqual(summary.covered_facets["mechanism"].criterion_version, "rubric-v2")
        self.assertEqual(summary.covered_facets["conditions"].event_id, "ev-d1-cond")
        self.assertEqual(summary.covered_facets["conditions"].turn_seq, 2)
        self.assertFalse(summary.covered_facets["conditions"].delayed_explanation_24h)
        self.assertEqual(summary.uncovered_facets, ("counterexample", "tradeoff"))
        self.assertTrue(summary.does_not_alter_l2_or_fsrs)

    def test_all_four_l15_l2_orthogonal_combinations(self) -> None:
        # (1) Right answer but wrong reason
        wrong_reason = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="contradicted",
                    attributed_to="learner",
                    event_id="c1",
                    turn_seq=1,
                    observed_at=T0,
                    hint_exposure="none",
                ),
            )
        )
        a1 = assess_l15_l2_orthogonality(wrong_reason, l2_verified_passed=True, answer_matched=True)
        self.assertEqual(a1.profile, "answer_correct_reasoning_wrong")
        self.assertTrue(a1.l2_independent_passed)  # L1.5 does not revoke L2!
        self.assertTrue(a1.l15_has_reasoning_contradiction)
        self.assertFalse(a1.can_alter_fsrs)
        self.assertTrue(a1.does_not_alter_l2_or_fsrs)

        # (2) Clear unassisted explanation without independent practice
        clear_explained = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="c2",
                    turn_seq=1,
                    observed_at=T0,
                    hint_exposure="none",
                ),
            )
        )
        a2 = assess_l15_l2_orthogonality(clear_explained, l2_verified_passed=None)
        self.assertEqual(a2.profile, "explained_without_independent_practice")
        self.assertTrue(a2.l15_explained_unassisted)
        self.assertFalse(a2.can_grant_l2_pass)
        self.assertFalse(a2.can_alter_fsrs)

        # (3) Assisted / hinted restatement
        assisted = aggregate_l15_facets(
            (
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="c3",
                    turn_seq=1,
                    observed_at=T0,
                    hint_exposure="heavy",
                ),
            )
        )
        a3 = assess_l15_l2_orthogonality(assisted, l2_verified_passed=None)
        self.assertEqual(a3.profile, "assisted_restatement")
        self.assertFalse(a3.l15_explained_unassisted)
        self.assertFalse(a3.can_grant_l2_pass)
        self.assertFalse(a3.can_alter_fsrs)

        # (4) Independent practice passed without oral explanation
        empty_l15 = aggregate_l15_facets(())
        a4 = assess_l15_l2_orthogonality(empty_l15, l2_verified_passed=True)
        self.assertEqual(a4.profile, "independent_practice_without_explanation")
        self.assertTrue(a4.l2_independent_passed)
        self.assertFalse(a4.l15_explained_unassisted)
        self.assertFalse(a4.can_alter_fsrs)


class AsyncMergeAndTeachingSignalD07Tests(unittest.TestCase):
    """D07: out-of-order async writeback, dedupe replay, revocation, F8 trajectory, L1/L2 conflict."""

    def test_turn2_self_correction_is_never_overwritten_by_late_turn1_error(self) -> None:
        # Turn 1 occurred at 10:00, but async error evaluation completed LATE at 10:05.
        turn1_late_err = OpenEvidenceRecord(
            attempt_id="att-turn1",
            turn_seq=1,
            observed_at=T0,
            evaluated_at=T0 + timedelta(minutes=5),
            criterion_version="v1",
            concept_id="dot_product",
            scope_key="material:10",
            outcome="contradicted",
            hint_exposure="none",
            source_type="l1_open",
        )
        # Turn 2 learner self-corrected at 10:02 and finished evaluating EARLIER at 10:02:30.
        turn2_self_fixed = OpenEvidenceRecord(
            attempt_id="att-turn2",
            turn_seq=2,
            observed_at=T0 + timedelta(minutes=2),
            evaluated_at=T0 + timedelta(minutes=2, seconds=30),
            criterion_version="v1",
            concept_id="dot_product",
            scope_key="material:10",
            outcome="covered",
            hint_exposure="none",
            source_type="l1_open",
            omitted_points=("direction_angle_condition",),
            facets=(
                FacetObservation(
                    facet="mechanism",
                    verdict="covered",
                    attributed_to="learner",
                    event_id="ev-t2",
                    turn_seq=2,
                    observed_at=T0 + timedelta(minutes=2),
                    hint_exposure="none",
                ),
            ),
        )

        # Deliver out of order: Turn 2 first, then late-arriving Turn 1!
        merged = merge_evidence_events(
            (turn2_self_fixed, turn1_late_err),
            concept_id="dot_product",
            scope_key="material:10",
        )
        self.assertEqual([r.attempt_id for r in merged.active_records], ["att-turn1", "att-turn2"])
        self.assertEqual(merged.history_only_late_attempt_ids, ("att-turn1",))
        self.assertEqual(merged.watermark_turn_seq, 2)
        self.assertIsNotNone(merged.latest_l1_record)
        self.assertEqual(merged.latest_l1_record.attempt_id, "att-turn2")
        self.assertEqual(merged.latest_l1_record.outcome, "covered")

        signal = derive_open_teaching_signal(
            (turn2_self_fixed, turn1_late_err),
            now=T0 + timedelta(minutes=6),
            concept_id="dot_product",
            scope_key="material:10",
        )
        self.assertEqual(signal.consecutive_contradictions, 0)
        self.assertEqual(signal.recommended_move, "fade_support")
        self.assertTrue(signal.shift_to_uncovered_boundary)
        self.assertEqual(signal.target_uncovered_points, ("direction_angle_condition",))

    def test_f8_progression_dedupe_replay_revocation_and_l2_reset(self) -> None:
        # 0 records -> worked_example
        s0 = derive_open_teaching_signal((), now=T0, concept_id="dot", scope_key="m1")
        self.assertEqual(s0.recommended_move, "worked_example")

        # 1 contradiction (replayed twice with same attempt_id!) -> still contrastive_examples, NOT prerequisite_probe
        r1 = OpenEvidenceRecord(
            attempt_id="a1",
            turn_seq=1,
            observed_at=T0,
            evaluated_at=T0 + timedelta(seconds=10),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m1",
            outcome="contradicted",
            hint_exposure="none",
        )
        s1 = derive_open_teaching_signal((r1, r1), now=T0 + timedelta(minutes=1), concept_id="dot", scope_key="m1")
        self.assertEqual(s1.merged_state.deduped_count, 1)
        self.assertEqual(s1.consecutive_contradictions, 1)
        self.assertEqual(s1.recommended_move, "contrastive_examples")

        # 2 distinct same-concept contradictions -> prerequisite_probe
        r2 = OpenEvidenceRecord(
            attempt_id="a2",
            turn_seq=2,
            observed_at=T0 + timedelta(minutes=5),
            evaluated_at=T0 + timedelta(minutes=5, seconds=10),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m1",
            outcome="contradicted",
            hint_exposure="none",
        )
        # Contradiction from another scope must not interfere.
        other_scope = OpenEvidenceRecord(
            attempt_id="other-1",
            turn_seq=3,
            observed_at=T0 + timedelta(minutes=6),
            evaluated_at=T0 + timedelta(minutes=6),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m2",
            outcome="covered",
            hint_exposure="none",
        )
        s2 = derive_open_teaching_signal(
            (r1, r2, other_scope),
            now=T0 + timedelta(minutes=10),
            concept_id="dot",
            scope_key="m1",
        )
        self.assertEqual(s2.consecutive_contradictions, 2)
        self.assertEqual(s2.recommended_move, "prerequisite_probe")

        # Revoke r2 -> drops back to 1 contradiction -> contrastive_examples
        r2_revoked = OpenEvidenceRecord(
            attempt_id="a2",
            turn_seq=2,
            observed_at=T0 + timedelta(minutes=5),
            evaluated_at=T0 + timedelta(minutes=8),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m1",
            revoked=True,
            outcome="contradicted",
            hint_exposure="none",
        )
        s_rev = derive_open_teaching_signal(
            (r1, r2, r2_revoked),
            now=T0 + timedelta(minutes=10),
            concept_id="dot",
            scope_key="m1",
        )
        self.assertEqual(s_rev.consecutive_contradictions, 1)
        self.assertEqual(s_rev.recommended_move, "contrastive_examples")
        self.assertIn("a2", s_rev.merged_state.revoked_attempt_ids)

        # L2 verified pass after 2 contradictions resets consecutive contradiction streak!
        l2_pass = OpenEvidenceRecord(
            attempt_id="l2-1",
            turn_seq=3,
            observed_at=T0 + timedelta(days=1),
            evaluated_at=T0 + timedelta(days=1),
            criterion_version="anskey-v1",
            concept_id="dot",
            scope_key="m1",
            outcome="covered",
            hint_exposure="none",
            source_type="l2_verified",
            l2_passed=True,
        )
        s_l2 = derive_open_teaching_signal(
            (r1, r2, l2_pass),
            now=T0 + timedelta(days=1, minutes=5),
            concept_id="dot",
            scope_key="m1",
        )
        # Latest L1 (r2) contradicts L2 pass -> preserves L2 pass AND flags needs_clarification!
        self.assertTrue(s_l2.needs_clarification)
        self.assertTrue(s_l2.preserves_l2_result)
        self.assertEqual(s_l2.merged_state.authoritative_l2_outcome, "covered")
        self.assertEqual(s_l2.consecutive_contradictions, 0)

    def test_l2_failure_is_never_overwritten_by_newer_l1_covered(self) -> None:
        l2_fail = OpenEvidenceRecord(
            attempt_id="l2-fail",
            turn_seq=1,
            observed_at=T0,
            evaluated_at=T0,
            criterion_version="exam-v1",
            concept_id="dot",
            scope_key="goal:1",
            outcome="contradicted",
            hint_exposure="none",
            source_type="l2_verified",
            l2_passed=False,
        )
        l1_ok = OpenEvidenceRecord(
            attempt_id="l1-ok",
            turn_seq=2,
            observed_at=T0 + timedelta(hours=1),
            evaluated_at=T0 + timedelta(hours=1),
            criterion_version="rubric-v1",
            concept_id="dot",
            scope_key="goal:1",
            outcome="covered",
            hint_exposure="none",
            source_type="l1_open",
        )
        signal = derive_open_teaching_signal(
            (l2_fail, l1_ok),
            now=T0 + timedelta(hours=2),
            concept_id="dot",
            scope_key="goal:1",
        )
        self.assertTrue(signal.needs_clarification)
        self.assertTrue(signal.preserves_l2_result)
        self.assertEqual(signal.merged_state.authoritative_l2_outcome, "contradicted")
        self.assertFalse(signal.can_claim_independent)

    def test_window_expiry_unknown_hint_trial_and_naive_aware_utc_mixing(self) -> None:
        # Stale contradiction 20 days ago falls outside the 14-day window.
        stale = OpenEvidenceRecord(
            attempt_id="stale-1",
            turn_seq=1,
            observed_at=(T0 - timedelta(days=20)).replace(tzinfo=None),  # Naive UTC (SQLite style)
            evaluated_at=(T0 - timedelta(days=20)).replace(tzinfo=None),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m1",
            outcome="contradicted",
            hint_exposure="none",
        )
        s_stale = derive_open_teaching_signal((stale,), now=T0, concept_id="dot", scope_key="m1", window_days=14)
        self.assertEqual(s_stale.recommended_move, "worked_example")
        self.assertEqual(s_stale.consecutive_contradictions, 0)

        # Recent covered L1 with unknown hint exposure -> may trial fewer hints, NEVER claims independent.
        recent_unknown_hint = OpenEvidenceRecord(
            attempt_id="recent-1",
            turn_seq=2,
            observed_at=T0 - timedelta(hours=2),  # Aware UTC mixed with naive UTC above
            evaluated_at=T0 - timedelta(hours=2),
            criterion_version="v1",
            concept_id="dot",
            scope_key="m1",
            outcome="covered",
            hint_exposure="unknown",
            omitted_points=("conditions",),
        )
        s_recent = derive_open_teaching_signal(
            (stale, recent_unknown_hint),
            now=T0,
            concept_id="dot",
            scope_key="m1",
            window_days=14,
        )
        self.assertEqual(s_recent.recommended_move, "fade_support")
        self.assertTrue(s_recent.reduce_hint_trial)
        self.assertFalse(s_recent.can_claim_independent)


class WrongQuestionProgressAndMetricsD08Tests(unittest.TestCase):
    """D08: 5 practices + L1 improvement + manual mark + L2 pass + later fail + revoke + zero denominator."""

    def test_full_d08_lifecycle_and_metrics_separation(self) -> None:
        # 0 wrong questions -> ALL four rates are None (unknown), NEVER 100%!
        empty_metrics = compute_wrong_question_metrics(())
        self.assertEqual(empty_metrics.active_count, 0)
        self.assertIsNone(empty_metrics.legacy_marked_rate)
        self.assertIsNone(empty_metrics.practiced_rate)
        self.assertIsNone(empty_metrics.verified_coverage_rate)
        self.assertIsNone(empty_metrics.latest_verified_pass_rate)

        # Stage 1: practiced 5 times only -> "已练习 5 次"
        p_practiced = derive_wrong_question_progress(
            WrongQuestionProgressInput(wrong_question_id=10, practice_count=5)
        )
        self.assertEqual(p_practiced.consolidation_stage, "practiced")
        self.assertEqual(p_practiced.summary_sentence, "已练习 5 次")
        self.assertEqual(p_practiced.verified_attempts, 0)

        # Stage 2: L1 improvement (partial) -> "consolidating"
        p_consol = derive_wrong_question_progress(
            WrongQuestionProgressInput(wrong_question_id=10, practice_count=5, l1_improved=True)
        )
        self.assertEqual(p_consol.consolidation_stage, "consolidating")

        # Stage 3: L1 recent explained steps -> "awaiting_verification"
        p_await = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=10,
                practice_count=5,
                l1_improved=True,
                l1_recent_explained_steps=True,
            )
        )
        self.assertEqual(p_await.consolidation_stage, "awaiting_verification")
        self.assertEqual(p_await.summary_sentence, "复习过 5 次，最近能解释关键步骤，待独立验证")

        # Stage 4: user manually marks mastered -> manual_status stored separately; verified stays 0 & rate stays None!
        p_manual = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=10,
                practice_count=5,
                l1_recent_explained_steps=True,
                manual_status="mastered",
                manual_source="user_manual",
            )
        )
        self.assertEqual(p_manual.consolidation_stage, "awaiting_verification")
        self.assertEqual(p_manual.manual_status, "mastered")
        self.assertEqual(p_manual.manual_source, "user_manual")
        self.assertEqual(p_manual.verified_attempts, 0)
        m_manual = compute_wrong_question_metrics((p_manual,))
        self.assertEqual(m_manual.legacy_marked_rate, 100.0)
        self.assertEqual(m_manual.practiced_rate, 100.0)
        self.assertEqual(m_manual.verified_coverage_rate, 0.0)
        self.assertIsNone(m_manual.latest_verified_pass_rate)  # Zero verified denominator -> None!

        # Stage 5: L2 independent pass -> "verified_passed"
        p_passed = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=10,
                practice_count=5,
                l1_recent_explained_steps=True,
                manual_status="mastered",
                manual_source="user_manual",
                verified_attempts=1,
                verified_pass_count=1,
                latest_verified_outcome="passed",
            )
        )
        self.assertEqual(p_passed.consolidation_stage, "verified_passed")
        m_passed = compute_wrong_question_metrics((p_passed,))
        self.assertEqual(m_passed.verified_coverage_rate, 100.0)
        self.assertEqual(m_passed.latest_verified_pass_rate, 100.0)

        # Stage 6: later L2 failure -> "needs_recheck" WITHOUT erasing historical verified_pass_count!
        p_failed_later = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=10,
                practice_count=6,
                manual_status="mastered",
                manual_source="user_manual",
                verified_attempts=2,
                verified_pass_count=1,
                latest_verified_outcome="failed",
            )
        )
        self.assertEqual(p_failed_later.consolidation_stage, "needs_recheck")
        self.assertEqual(p_failed_later.verified_pass_count, 1)  # Historical pass preserved!
        self.assertIn("历史独立通过 1 次", p_failed_later.summary_sentence)
        m_failed = compute_wrong_question_metrics((p_failed_later,))
        self.assertEqual(m_failed.verified_coverage_rate, 100.0)
        self.assertEqual(m_failed.latest_verified_pass_rate, 0.0)

        # Stage 7: revoked wrong question excluded -> metrics return None on empty active scope
        p_revoked = derive_wrong_question_progress(
            WrongQuestionProgressInput(
                wrong_question_id=10,
                practice_count=6,
                manual_status="mastered",
                verified_attempts=2,
                verified_pass_count=1,
                latest_verified_outcome="failed",
                revoked=True,
            )
        )
        m_revoked = compute_wrong_question_metrics((p_revoked,))
        self.assertEqual(m_revoked.active_count, 0)
        self.assertEqual(m_revoked.revoked_count, 1)
        self.assertIsNone(m_revoked.legacy_marked_rate)
        self.assertIsNone(m_revoked.practiced_rate)
        self.assertIsNone(m_revoked.verified_coverage_rate)
        self.assertIsNone(m_revoked.latest_verified_pass_rate)


class ReviewTriageG5Tests(unittest.TestCase):
    """G5/B Review Triage: assisted retrieval, mechanism repair, strict guards, and recovery/expiry."""

    def test_light_hint_recall_with_conditions_keeps_review_assisted(self) -> None:
        ev = ReviewTriageEvent(
            attempt_id="rev-1",
            observed_at=T0,
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="light",
            recalled_after_light_hint=True,
            explained_conditions=True,
        )
        decision = classify_review_triage(
            (ev,),
            concept_id="dot",
            scope_key="goal:1",
            now=T0 + timedelta(minutes=5),
        )
        self.assertEqual(decision.triage, "keep_review_assisted")
        self.assertTrue(decision.schedule_as_assisted)
        self.assertFalse(decision.temporarily_pause_repetitive_flashcards)
        self.assertTrue(decision.preserve_original_card)
        self.assertTrue(decision.preserve_due_date)
        self.assertTrue(decision.preserve_manual_entry)
        self.assertTrue(decision.no_early_credit)

    def test_never_triggers_repair_on_silence_phrasing_single_slip_missing_explanation_or_unknown_hint(self) -> None:
        guard_cases = [
            (
                "silence",
                (
                    ReviewTriageEvent(
                        attempt_id="s1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_silence=True,
                        mechanism_misconception_key="swap",
                    ),
                    ReviewTriageEvent(
                        attempt_id="s2",
                        observed_at=T0 + timedelta(minutes=2),
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_silence=True,
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "phrasing_difficulty",
                (
                    ReviewTriageEvent(
                        attempt_id="p1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_phrasing_difficulty=True,
                        mechanism_misconception_key="swap",
                    ),
                    ReviewTriageEvent(
                        attempt_id="p2",
                        observed_at=T0 + timedelta(minutes=2),
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_phrasing_difficulty=True,
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "missing_explanation",
                (
                    ReviewTriageEvent(
                        attempt_id="m1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_missing_explanation=True,
                        mechanism_misconception_key="swap",
                    ),
                    ReviewTriageEvent(
                        attempt_id="m2",
                        observed_at=T0 + timedelta(minutes=2),
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        is_missing_explanation=True,
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "single_slip",
                (
                    ReviewTriageEvent(
                        attempt_id="slip1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "duplicate_replay_same_attempt_id",
                (
                    ReviewTriageEvent(
                        attempt_id="dup1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        mechanism_misconception_key="swap",
                    ),
                    ReviewTriageEvent(
                        attempt_id="dup1",
                        observed_at=T0 + timedelta(minutes=1),
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "unknown_hint_exposure",
                (
                    ReviewTriageEvent(
                        attempt_id="u1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="unknown",
                        mechanism_misconception_key="swap",
                    ),
                    ReviewTriageEvent(
                        attempt_id="u2",
                        observed_at=T0 + timedelta(minutes=2),
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="unknown",
                        mechanism_misconception_key="swap",
                    ),
                ),
            ),
            (
                "explicit_non_understanding_without_corroborating_evidence",
                (
                    ReviewTriageEvent(
                        attempt_id="e1",
                        observed_at=T0,
                        concept_id="dot",
                        scope_key="g1",
                        hint_exposure="none",
                        explicit_non_understanding=True,
                        has_corroborating_explanation_evidence=False,
                    ),
                ),
            ),
        ]
        for label, evs in guard_cases:
            res = classify_review_triage(
                evs,
                concept_id="dot",
                scope_key="g1",
                now=T0 + timedelta(minutes=5),
            )
            self.assertEqual(res.triage, "normal", msg=f"case={label} unexpectedly triggered {res.triage}")

    def test_two_distinct_same_misconception_triggers_repair_and_returns_normal_on_repair_revoke_override_or_next_day(
        self,
    ) -> None:
        # 2026-12-12 22:30 Asia/Shanghai == 2026-12-12 14:30 UTC
        shanghai_night = datetime(2026, 12, 12, 14, 30, 0, tzinfo=UTC)
        e1 = ReviewTriageEvent(
            attempt_id="t1",
            turn_seq=1,
            observed_at=shanghai_night,
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="none",
            mechanism_misconception_key="swap_mul_add",
        )
        e2 = ReviewTriageEvent(
            attempt_id="t2",
            turn_seq=2,
            observed_at=shanghai_night + timedelta(minutes=5),
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="none",
            mechanism_misconception_key="swap_mul_add",
        )

        # Active repair on same local day
        repair = classify_review_triage(
            (e1, e2),
            concept_id="dot",
            scope_key="goal:1",
            now=shanghai_night + timedelta(minutes=10),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(repair.triage, "repair")
        self.assertEqual(repair.misconception_key, "swap_mul_add")
        self.assertEqual(repair.basis_attempt_ids, ("t1", "t2"))
        self.assertTrue(repair.preserve_original_card)
        self.assertTrue(repair.preserve_due_date)
        self.assertTrue(repair.preserve_manual_entry)
        self.assertTrue(repair.preserve_formal_retest)
        self.assertTrue(repair.no_early_credit)
        self.assertTrue(repair.temporarily_pause_repetitive_flashcards)

        # Other concepts/scopes are untouched!
        other_concept = classify_review_triage(
            (e1, e2),
            concept_id="cross_product",
            scope_key="goal:1",
            now=shanghai_night + timedelta(minutes=10),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(other_concept.triage, "normal")

        # (a) Returns to normal once learner explains key difference
        repaired_ev = ReviewTriageEvent(
            attempt_id="t3",
            turn_seq=3,
            observed_at=shanghai_night + timedelta(minutes=12),
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="none",
            repaired_explained_difference=True,
        )
        after_repair = classify_review_triage(
            (e1, e2, repaired_ev),
            concept_id="dot",
            scope_key="goal:1",
            now=shanghai_night + timedelta(minutes=15),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(after_repair.triage, "normal")
        self.assertEqual(after_repair.reason, "repaired_explained_key_difference")

        # (b) Returns to normal on user override
        override_ev = ReviewTriageEvent(
            attempt_id="t3-ovr",
            turn_seq=3,
            observed_at=shanghai_night + timedelta(minutes=12),
            concept_id="dot",
            scope_key="goal:1",
            user_corrected_override=True,
        )
        after_override = classify_review_triage(
            (e1, e2, override_ev),
            concept_id="dot",
            scope_key="goal:1",
            now=shanghai_night + timedelta(minutes=15),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(after_override.triage, "normal")
        self.assertEqual(after_override.reason, "user_corrected_override")

        # (c) Returns to normal when triggering event is revoked
        e2_revoked = ReviewTriageEvent(
            attempt_id="t2",
            turn_seq=2,
            observed_at=shanghai_night + timedelta(minutes=5),
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="none",
            mechanism_misconception_key="swap_mul_add",
            revoked=True,
        )
        after_revoke = classify_review_triage(
            (e1, e2, e2_revoked),
            concept_id="dot",
            scope_key="goal:1",
            now=shanghai_night + timedelta(minutes=15),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(after_revoke.triage, "normal")

        # (d) Expires across next local calendar day (2026-12-13 00:05 Asia/Shanghai == 2026-12-12 16:05 UTC!)
        next_shanghai_day = datetime(2026, 12, 12, 16, 5, 0, tzinfo=UTC)
        expired = classify_review_triage(
            (e1, e2),
            concept_id="dot",
            scope_key="goal:1",
            now=next_shanghai_day,
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(expired.triage, "normal")
        self.assertTrue(expired.expired_to_normal)
        self.assertEqual(expired.reason, "repair_expired_next_local_day")

        # (e) Fresh next-day light-hint retrieval is NOT shadowed by prior-day expired repair!
        next_day_assisted = ReviewTriageEvent(
            attempt_id="t-next-assisted",
            turn_seq=3,
            observed_at=next_shanghai_day + timedelta(minutes=10),
            concept_id="dot",
            scope_key="goal:1",
            hint_exposure="light",
            recalled_after_light_hint=True,
            explained_conditions=True,
        )
        next_day_res = classify_review_triage(
            (e1, e2, next_day_assisted),
            concept_id="dot",
            scope_key="goal:1",
            now=next_shanghai_day + timedelta(minutes=15),
            tz_name="Asia/Shanghai",
        )
        self.assertEqual(next_day_res.triage, "keep_review_assisted")
        self.assertTrue(next_day_res.schedule_as_assisted)

    def test_explicit_non_understanding_with_corroborating_evidence_triggers_repair(self) -> None:
        ev = ReviewTriageEvent(
            attempt_id="exp-1",
            observed_at=T0,
            concept_id="attention",
            scope_key="goal:2",
            hint_exposure="none",
            explicit_non_understanding=True,
            has_corroborating_explanation_evidence=True,
            mechanism_misconception_key="scaling_factor_reason",
        )
        decision = classify_review_triage(
            (ev,),
            concept_id="attention",
            scope_key="goal:2",
            now=T0 + timedelta(minutes=3),
        )
        self.assertEqual(decision.triage, "repair")
        self.assertEqual(decision.reason, "explicit_non_understanding_with_evidence")
        self.assertTrue(decision.preserve_original_card)
        self.assertTrue(decision.preserve_due_date)


if __name__ == "__main__":
    unittest.main()
