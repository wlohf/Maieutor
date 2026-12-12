"""G2 PromptAssembler: tiered, budgeted, invariant-checked coach prompt assembly.

Pure domain module: 0 DB calls, 0 LLM calls, 0 network calls, 0 implicit clocks.
Decomposes teaching rules into modular policy fragments, enforces both local
session-context byte budgets (4096 bytes) and total model token budgets
(reusing ``estimate_tokens`` from ``context_builder.py``), logs content-free
trim diagnostics at every layer, and verifies post-assembly safety invariants.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Any, Iterable, Literal, Sequence

from app.services.context_builder import estimate_tokens

PROMPT_ASSEMBLER_VERSION = "prompt-assembler-v1.2"
DEFAULT_SESSION_CONTEXT_BYTE_BUDGET = 4096
DEFAULT_MODEL_TOKEN_BUDGET = 4096

Tier = Literal[0, 1, 2, 3]
FragmentStatus = Literal["included", "trimmed", "dropped"]
BudgetLayer = Literal["local_session", "model_total", "policy_filter"]

# Moves where optional classroom/workflow tool modules must never be mounted.
RESTRICTED_TOOL_MOVES: frozenset[str] = frozenset(
    {"answer_directly", "pause", "independent_check"}
)

# Tier 0 compact boundary rules: always included, never exposes internal enum names or raw JSON.
CORE_BOUNDARY_RULES = (
    "【核心边界】"
    "1. 意图优先：本轮优先满足学习者明示需求；时间与精力限制只调整节奏，不篡改主题。"
    "2. 权限与范围：未经明确确认不改正式计划、目标或任务；严守当前范围与免打扰边界，不跨目标借用内容。"
    "3. 证据诚实：绝不虚构掌握度或引用未核验通过；口头解释、有提示回答、沙盘推演与笔记均不等同于独立核验通过；错因只按假设处理，缺失依据直接说明。"
    "4. 不泄题不代做：绝不替学习者完成独立作答，到期核验前不提前泄露保留题答案或完整解法。"
    "5. 内部透明隔离：绝不向学习者暴露内部策略名、控制字段名或原始策略结构数据。"
)

# Concise behavioral policy fragments keyed by canonical teaching_move.
# Prose deliberately omits raw enum identifiers so small-context models never echo them.
MOVE_POLICY_MODULES: dict[str, str] = {
    "answer_directly": (
        "【本轮教法】直接给出清晰、简洁的结论与关键适用边界；不反问、不追问（追问上限为 0），"
        "不附带课堂练习流程、思维导图、演进案例或额外复习安排。"
    ),
    "pause": (
        "【本轮教法】用一句平静、克制的话收尾并保留当前学习断点；不提问（追问上限为 0），"
        "不催促复习或测验，不修改正式计划，不制造内疚或紧迫感。"
    ),
    "short_example": (
        "【本轮教法】严格贴合当前短时段：只讲核心要点并配一个紧扣主题的简短具体例子或单步微练习；"
        "保持低认知负荷，不展开整套课堂流程，严格遵守本轮追问上限。"
    ),
    "worked_example": (
        "【本轮教法】先用通俗语言给出核心结论（1~3 句）并配一个贴切具体示范；"
        "新术语先说实际作用再给外文/缩写，若学习者用大白话表达出洞见则顺手提炼为标准概念；"
        "层层推进不一次倾倒细节，复用学习者已有输出，按预算最多提出 1 个聚焦检查问题。"
    ),
    "contrastive_examples": (
        "【本轮教法】给出一组易混正反对照实例，精准定位关键区分条件与逻辑缺口；"
        "将错因作为假设引导辨析，最多提 1 个聚焦问题；若连续两轮仍卡住，直接讲清原理与推导，不无限追问。"
    ),
    "prerequisite_probe": (
        "【本轮教法】只检查最可能薄弱的 1 个前置知识；若该前置已理解则立即换假设与表示方式"
        "（图示、案例或分步演算），不重复照念原定义；最多 1 个聚焦追问，不将当前卡壳记为长期失败。"
    ),
    "fade_support": (
        "【本轮教法】逐步撤除支架：只提供最小骨架或关键线索，请学习者独立补全核心步骤或适用边界；"
        "若卡住仅恢复一层帮助，并明确区分有提示完成与独立完成。"
    ),
    "spaced_transfer": (
        "【本轮教法】将已学原理放入条件有变化的陌生情境中，不提前点名所用方法，请学习者独立选择方案、"
        "说明取舍依据并自行检验结果；避免过早提示答案类别。"
    ),
    "active_recall": (
        "【本轮教法】在给出完整解释前，请学习者用自己的话先回忆核心机制、关键条件或上一步结论；"
        "已在本单元讲清的部分直接复用，不机械重复摸底。只问一个可独立作答的问题，不把多个判断串成一问。"
    ),
    "independent_check": (
        "【本轮教法】先请学习者针对当前绑定题目独立作答；提交前严禁提供任何提示、示范、解题线索、"
        "关键步骤或替代题目，严禁提前透露结论。题面在复测入口展示，不要求学员粘贴题面或在聊天内作答。"
    ),
    "exploratory_discussion": (
        "【本轮教法】围绕学习者提出的论文、源码或开放架构问题直接展开探讨；重点追踪其前提假设、"
        "约束条件、可追溯依据、推导过程与工程取舍（如可接受边界与代价），"
        "不强行套用 2~3 条标准要点打分，不把合理工程分歧判错；仅在学习者明确要求核对某段证明或代码行为时，才针对该项使用可验证判据。"
        "默认先说判断、一个关键反例与一个验证方法，控制在三小段内。除非明确要求深入，不展开长篇教程、整套实验或附加推导。"
    ),
}

# Optional tool policy modules: ONLY mounted when explicitly enabled AND
# teaching_move is not in RESTRICTED_TOOL_MOVES.
TOOL_POLICY_MODULES: dict[str, str] = {
    "mindmap": (
        "【思维导图工具】梳理知识框架、章节结构或单章精读开场时优先调用 present_mindmap；"
        "展开 3~4 层核心概念、机制与权衡，剔除非知识点，仅对约 20%~30% 关键难懂节点写 detail，"
        "标出跨分支 relations，涉及配图先用 list_material_images 取真实站内链接。"
    ),
    "concept_graph": (
        "【知识图谱前置工具】开启新概念、核心机制卡壳或询问从哪补起时，优先调用 trace_concept_graph "
        "检查 1~3 跳前置缺口，先补通关键薄弱前置再回到主概念。"
    ),
    "roadmap_draft": (
        "【路线草案工具】讨论好学习顺序并希望写入路线时，先调用 get_learning_roadmap 获取目标与当前版本，"
        "再调用 prepare_roadmap_changes 生成可编辑草案，将预览链接交由学习者确认，不直接落盘修改。"
    ),
    "anchor_case": (
        "【主线演进案例工具】优先复用当前活跃主线案例并按单元自然推进，不做五段式八股；"
        "严格区分推演沙盘与学习者真实项目经验，仅深化原理时允许保持案例不变（no_case_change），"
        "需要改模式时静默更新，查词或时间紧时自动旁路。"
    ),
    "material_image": (
        "【资料与看图精讲工具】已关联资料或图片时，若涉及配图先调用 inspect_material_image 查看原图再分块白话拆解，"
        "忠于原文并明确标出原文未提及之处。"
    ),
    "practice_feedback": (
        "【随堂练习反馈工具】仅当学习者实际回答上一轮明确提出的练习或复述任务时，先给简明结论与针对性纠偏再给下一步；"
        "仅在记录工具可用且确认真实作答时调用 record_practice_result，未成功落库不得声称已记录，也不宣称已独立掌握。"
    ),
}

# Internal identifiers that must never appear in the final assembled prompt.
_FORBIDDEN_INTERNAL_IDENTIFIERS: tuple[str, ...] = (
    "teaching_move",
    "learning_session:shared",
    "optional_counterexample",
    "policy_version",
    "decision_version",
    "hint_exposure",
    "criterion_version",
    "answer_directly",
    "short_example",
    "worked_example",
    "contrastive_examples",
    "prerequisite_probe",
    "fade_support",
    "spaced_transfer",
    "active_recall",
    "independent_check",
    "exploratory_discussion",
)

# Classroom/tool workflow bloat forbidden in answer_directly and pause.
_CLASSROOM_BLOAT_MARKERS: tuple[str, ...] = (
    "present_mindmap",
    "trace_concept_graph",
    "prepare_roadmap_changes",
    "update_anchor_case",
    "present_question_set",
    "record_practice_result",
    "【思维导图工具】",
    "【知识图谱前置工具】",
    "【路线草案工具】",
    "【主线演进案例工具】",
    "【随堂练习反馈工具】",
    "主线演进案例",
)

# Spoiler / answer-key / hint leakage markers forbidden in independent_check.
_INDEPENDENT_CHECK_SPOILER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("answer_key_marker", re.compile(r"(?:answer_key|reference_answer|standard_answer)\s*[:=]", re.IGNORECASE)),
    ("zh_answer_section", re.compile(r"(?:【\s*(?:参考答案|标准答案|答案解析|解题步骤|示范解法)\s*】|(?:参考答案|标准答案|答案键)\s*[：:])")),
    ("worked_solution_section", re.compile(r"(?:【\s*(?:完整示范|提示线索|解题提示)\s*】|(?:提示线索|示例解法)\s*[：:])")),
    ("en_spoiler_section", re.compile(r"(?:^|\n)\s*(?:answer\s*key|solution\s*steps|worked\s*example|hint)\s*:", re.IGNORECASE)),
)


@dataclass(frozen=True)
class PromptFragment:
    """One atomic or truncatable fragment entering PromptAssembler."""

    name: str
    tier: Tier
    source: str
    content: str
    truncatable: bool = False
    required: bool = False
    min_tokens: int = 40


@dataclass(frozen=True)
class TrimDiagnostic:
    """Content-free audit record for every fragment/field evaluated against budgets.

    Strictly never stores raw user text, material prose, or prompt excerpts.
    """

    field: str
    tier: Tier
    reason: str
    budget_tokens: int
    original_tokens: int
    final_tokens: int
    status: FragmentStatus
    budget_layer: BudgetLayer = "model_total"

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "tier": self.tier,
            "reason": self.reason,
            "budget_tokens": self.budget_tokens,
            "original_tokens": self.original_tokens,
            "final_tokens": self.final_tokens,
            "status": self.status,
            "budget_layer": self.budget_layer,
        }


@dataclass(frozen=True)
class SessionContextTrimResult:
    """Bounded local session snapshot + content-free trim diagnostics."""

    snapshot: dict[str, Any]
    original_bytes: int
    final_bytes: int
    byte_budget: int
    truncated: bool
    degraded_to_safe_fallback: bool
    diagnostics: tuple[TrimDiagnostic, ...]


@dataclass(frozen=True)
class AssembledPrompt:
    """Final budgeted system prompt and full content-free assembly manifest."""

    system_prompt: str
    teaching_move: str
    allow_questions: int
    decision_id: str | None
    included_fragments: tuple[str, ...]
    trimmed_fragments: tuple[str, ...]
    dropped_fragments: tuple[str, ...]
    mounted_tools: tuple[str, ...]
    diagnostics: tuple[TrimDiagnostic, ...]
    token_budget: int
    estimated_tokens: int
    session_byte_budget: int
    session_bytes: int
    degraded_to_safe_fallback: bool
    fallback_reason: str | None = None
    assembler_version: str = PROMPT_ASSEMBLER_VERSION


@dataclass(frozen=True)
class ConstraintCheckResult:
    """Result of post-assembly invariant verification."""

    ok: bool
    violations: tuple[str, ...]
    should_fallback: bool
    checked_rules: tuple[str, ...]


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def _truncate_text_to_tokens(text: str, max_tokens: int) -> str | None:
    """Binary-search longest UTF-8 prefix whose estimated token cost fits ``max_tokens``."""
    clean = text.strip()
    if not clean or max_tokens <= 0:
        return None
    if estimate_tokens(clean) <= max_tokens:
        return clean
    suffix = "…"
    if estimate_tokens(suffix) > max_tokens:
        return None
    low, high = 0, len(clean)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = clean[:mid].rstrip() + suffix
        if estimate_tokens(candidate) <= max_tokens:
            low = mid
        else:
            high = mid - 1
    if low <= 0:
        return None
    return clean[:low].rstrip() + suffix


def _truncate_text_to_bytes(text: str, max_bytes: int) -> str:
    """Binary-search longest UTF-8 prefix fitting within ``max_bytes``."""
    clean = text.strip()
    if max_bytes <= 0 or not clean:
        return ""
    if len(clean.encode("utf-8")) <= max_bytes:
        return clean
    suffix = "…"
    suffix_bytes = len(suffix.encode("utf-8"))
    if max_bytes <= suffix_bytes:
        return ""
    low, high = 0, len(clean)
    while low < high:
        mid = (low + high + 1) // 2
        if len((clean[:mid].rstrip() + suffix).encode("utf-8")) <= max_bytes:
            low = mid
        else:
            high = mid - 1
    return (clean[:low].rstrip() + suffix) if low > 0 else ""


def _extract_checkpoint_core(session_context: dict[str, Any] | None) -> str | None:
    if not isinstance(session_context, dict):
        return None
    resume = session_context.get("teaching_resume")
    if isinstance(resume, dict):
        for key in ("checkpoint_summary", "resume_sentence", "summary", "next_step", "focus"):
            val = resume.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _extract_scope_label(session_context: dict[str, Any] | None) -> str | None:
    if not isinstance(session_context, dict):
        return None
    goal = session_context.get("goal_summary")
    if isinstance(goal, dict):
        title = goal.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    active_task = session_context.get("active_task")
    if isinstance(active_task, dict):
        title = active_task.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    scope_status = session_context.get("scope_status")
    if isinstance(scope_status, str) and scope_status.strip():
        return scope_status.strip()
    return None


def trim_session_context(
    snapshot: dict[str, Any],
    *,
    byte_budget: int = DEFAULT_SESSION_CONTEXT_BYTE_BUDGET,
    reserve_bytes: int = 0,
) -> SessionContextTrimResult:
    """Enforce the local session-context byte budget with tiered, logged trimming.

    Tier order preserved inside the snapshot:
      - Tier 3 dropped first: optional_counterexample, anchor/analogy/persona
        extensions, lesson_plan.week/month/focus, secondary resume background.
      - Tier 2 trimmed next: suspected_gaps, evidence_summary.refs, source_refs,
        source_excerpts, verbose policy/preferences/candidates.
      - Tier 1/0 core preserved: scope_status, goal_summary, primary action /
        recommended_next_step, user_intent/user_correction, checkpoint core
        sentence, question/hint constraints.
      - Every drop/trim (including dropping ONLY optional_counterexample) is
        recorded in ``diagnostics`` without storing raw text.
    """
    budget = max(0, int(byte_budget))
    effective_budget = max(0, budget - max(0, int(reserve_bytes)))
    data = deepcopy(snapshot) if isinstance(snapshot, dict) else {}
    original_bytes = len(_json_bytes(data))
    diagnostics: list[TrimDiagnostic] = []
    truncated = False

    def current_bytes() -> int:
        return len(_json_bytes(data))

    def approx_tokens(val: Any) -> int:
        return estimate_tokens(json.dumps(val, ensure_ascii=False, default=str))

    budget_tok_equiv = max(0, effective_budget // 3)

    def record(
        field_name: str,
        tier: Tier,
        reason: str,
        orig_val: Any,
        final_val: Any,
        status: FragmentStatus,
    ) -> None:
        nonlocal truncated
        if status in ("trimmed", "dropped"):
            truncated = True
            data["truncated"] = True
        diagnostics.append(
            TrimDiagnostic(
                field=field_name,
                tier=tier,
                reason=reason,
                budget_tokens=budget_tok_equiv,
                original_tokens=approx_tokens(orig_val) if orig_val is not None else 0,
                final_tokens=approx_tokens(final_val) if final_val is not None else 0,
                status=status,
                budget_layer="local_session",
            )
        )

    # ---- Tier 3: drop optional extensions first ----
    for key in (
        "optional_counterexample",
        "persona_flourish",
        "analogy_extension",
        "anchor_case_extension",
    ):
        if key in data and current_bytes() > effective_budget:
            removed = data.pop(key)
            record(f"session.{key}", 3, "session_byte_budget", removed, None, "dropped")

    lesson_plan = data.get("lesson_plan")
    if isinstance(lesson_plan, dict):
        for key in ("week", "month", "focus"):
            if key in lesson_plan and current_bytes() > effective_budget:
                removed = lesson_plan.pop(key)
                record(f"session.lesson_plan.{key}", 3, "session_byte_budget", removed, None, "dropped")

    resume = data.get("teaching_resume")
    if isinstance(resume, dict):
        for key in ("background", "notes", "history", "extra", "long_handoff"):
            if key in resume and current_bytes() > effective_budget:
                removed = resume.pop(key)
                record(f"session.teaching_resume.{key}", 3, "session_byte_budget", removed, None, "dropped")

    # ---- Tier 2: trim evidence lists & source excerpts ----
    for list_key in ("suspected_gaps", "source_refs", "source_excerpts"):
        items = data.get(list_key)
        if isinstance(items, list) and items and current_bytes() > effective_budget:
            orig_snapshot = list(items)
            while items and current_bytes() > effective_budget:
                items.pop()
            status: FragmentStatus = "trimmed" if items else "dropped"
            if not items:
                data.pop(list_key, None)
            record(f"session.{list_key}", 2, "session_byte_budget", orig_snapshot, items or None, status)

    evidence = data.get("evidence_summary")
    if isinstance(evidence, dict):
        refs = evidence.get("refs")
        if isinstance(refs, list) and refs and current_bytes() > effective_budget:
            orig_refs = list(refs)
            while refs and current_bytes() > effective_budget:
                refs.pop()
            status = "trimmed" if refs else "dropped"
            if not refs:
                evidence.pop("refs", None)
            record("session.evidence_summary.refs", 2, "session_byte_budget", orig_refs, refs or None, status)
        if current_bytes() > effective_budget and isinstance(evidence.get("summary"), str):
            orig_summary = evidence["summary"]
            overage = current_bytes() - effective_budget
            orig_b = len(orig_summary.encode("utf-8"))
            target_b = max(0, orig_b - overage - 8)
            shortened = _truncate_text_to_bytes(orig_summary, target_b) if target_b >= 24 else ""
            if shortened:
                evidence["summary"] = shortened
                record("session.evidence_summary.summary", 2, "session_byte_budget", orig_summary, shortened, "trimmed")
            else:
                evidence.pop("summary", None)
                record("session.evidence_summary.summary", 2, "session_byte_budget", orig_summary, None, "dropped")

    for secondary_key in ("teaching_policy", "preferences", "goal_candidates", "teaching_adjustment"):
        if secondary_key in data and current_bytes() > effective_budget:
            removed = data.pop(secondary_key)
            record(f"session.{secondary_key}", 2, "session_byte_budget", removed, None, "dropped")

    # ---- Tier 1/0: compress long checkpoint prose while preserving checkpoint core ----
    resume = data.get("teaching_resume")
    if isinstance(resume, dict) and current_bytes() > effective_budget:
        for text_key in ("checkpoint_summary", "resume_sentence", "summary", "next_step"):
            val = resume.get(text_key)
            if isinstance(val, str) and val and current_bytes() > effective_budget:
                overage = current_bytes() - effective_budget
                val_bytes = len(val.encode("utf-8"))
                target_bytes = max(0, val_bytes - overage - 8)
                if target_bytes >= 24:
                    shortened = _truncate_text_to_bytes(val, target_bytes)
                    if shortened and shortened != val:
                        resume[text_key] = shortened
                        record(
                            f"session.teaching_resume.{text_key}",
                            0,
                            "session_byte_budget",
                            val,
                            shortened,
                            "trimmed",
                        )
                else:
                    # Keep minimal checkpoint identity keys if even short prose can't fit.
                    removed = resume.pop(text_key)
                    record(
                        f"session.teaching_resume.{text_key}",
                        0,
                        "session_byte_budget",
                        removed,
                        None,
                        "dropped",
                    )

    if truncated:
        data["truncated"] = True

    # ---- Tier 0 overflow check -> explicit safe fallback ----
    degraded = False
    if current_bytes() > effective_budget:
        degraded = True
        core_fallback: dict[str, Any] = {
            "scope_status": data.get("scope_status", "unknown"),
            "degraded_to_safe_fallback": True,
        }
        if isinstance(data.get("goal_summary"), dict) and "id" in data["goal_summary"]:
            core_fallback["goal_id"] = data["goal_summary"]["id"]
        if isinstance(data.get("recommended_next_step"), dict) and "kind" in data["recommended_next_step"]:
            core_fallback["next_step_kind"] = data["recommended_next_step"]["kind"]
        if isinstance(data.get("user_intent"), str) and data["user_intent"]:
            core_fallback["user_intent"] = _truncate_text_to_bytes(data["user_intent"], 48)
        if isinstance(resume, dict):
            core_fallback["resume_ref"] = {
                k: resume[k] for k in ("goal_id", "study_date", "version") if k in resume
            }
        record("session.core_snapshot", 0, "session_byte_budget_exceeded", data, core_fallback, "trimmed")
        data = core_fallback
        if current_bytes() > effective_budget:
            record(
                "session.core_constraints",
                0,
                "tier0_session_budget_exhausted",
                core_fallback,
                None,
                "dropped",
            )

    return SessionContextTrimResult(
        snapshot=data,
        original_bytes=original_bytes,
        final_bytes=current_bytes(),
        byte_budget=budget,
        truncated=truncated or degraded,
        degraded_to_safe_fallback=degraded,
        diagnostics=tuple(diagnostics),
    )


def _strip_restricted_session_fields(
    session_context: dict[str, Any],
    teaching_move: str,
    budget_tokens: int,
) -> tuple[dict[str, Any], list[TrimDiagnostic]]:
    """Remove session fields disallowed by the active teaching_move before trimming."""
    cleaned = deepcopy(session_context)
    policy_diags: list[TrimDiagnostic] = []

    def drop_key(container: dict[str, Any], key: str, field_name: str, tier: Tier, reason: str) -> None:
        if key in container:
            removed = container.pop(key)
            policy_diags.append(
                TrimDiagnostic(
                    field=field_name,
                    tier=tier,
                    reason=reason,
                    budget_tokens=budget_tokens,
                    original_tokens=estimate_tokens(json.dumps(removed, ensure_ascii=False, default=str)),
                    final_tokens=0,
                    status="dropped",
                    budget_layer="policy_filter",
                )
            )

    if teaching_move in ("answer_directly", "pause"):
        for key in (
            "optional_counterexample",
            "anchor_case_extension",
            "analogy_extension",
            "suspected_gaps",
            "teaching_policy",
        ):
            drop_key(cleaned, key, f"session.{key}", 3, "excluded_for_teaching_move")
        lesson_plan = cleaned.get("lesson_plan")
        if isinstance(lesson_plan, dict):
            for key in ("week", "month", "focus"):
                drop_key(lesson_plan, key, f"session.lesson_plan.{key}", 3, "excluded_for_teaching_move")

    if teaching_move == "independent_check":
        for key in (
            "optional_counterexample",
            "answer_key",
            "reference_answer",
            "worked_example",
            "hints",
            "solution_steps",
            "anchor_case_extension",
        ):
            drop_key(cleaned, key, f"session.{key}", 3, "excluded_for_independent_check")

    return cleaned, policy_diags


def _render_session_fragments(
    snapshot: dict[str, Any],
    *,
    teaching_move: str,
) -> list[PromptFragment]:
    """Project bounded session facts into tiered natural-language fragments.

    Deliberately avoids dumping raw internal JSON keys so internal strategy
    names and policy schema fields never leak into model instructions.
    """
    fragments: list[PromptFragment] = []

    # Tier 0: scope + user correction/intent + checkpoint core
    t0_lines: list[str] = []
    scope_label = _extract_scope_label(snapshot)
    if scope_label:
        t0_lines.append(f"当前学习范围：{scope_label}")
    user_intent = snapshot.get("user_intent")
    if isinstance(user_intent, str) and user_intent.strip():
        t0_lines.append(f"本轮学习者意图：{user_intent.strip()}")
    user_correction = snapshot.get("user_correction")
    if isinstance(user_correction, str) and user_correction.strip():
        t0_lines.append(f"学习者当轮纠偏：{user_correction.strip()}")
    checkpoint_core = _extract_checkpoint_core(snapshot)
    if checkpoint_core:
        t0_lines.append(f"当前断点：{checkpoint_core}")
    if t0_lines:
        fragments.append(
            PromptFragment(
                name="session_scope_and_checkpoint",
                tier=0,
                source="session:core",
                content="【当前会话边界】" + "；".join(t0_lines) + "。",
                truncatable=True,
                required=True,
                min_tokens=24,
            )
        )

    # Tier 1: primary action & time plan (skip classroom focus for answer_directly/pause)
    _NEXT_STEP_LABELS: dict[str, str] = {
        "take_retest": "独立复测",
        "resume_handoff": "续接上次断点",
        "continue_task": "继续当前任务",
        "prepare_task": "准备任务",
        "complete_remediation": "完成补学",
        "review_due": "到期复习",
        "review_assessment": "核查评估结果",
        "wait_for_retest": "等待复测开放",
        "choose_practice": "选择练习",
        "answer_question": "直接解答",
    }
    t1_lines: list[str] = []
    next_step = snapshot.get("recommended_next_step")
    if isinstance(next_step, dict) and teaching_move not in ("answer_directly", "pause"):
        kind = next_step.get("kind")
        if isinstance(kind, str) and kind.strip():
            human_kind = _NEXT_STEP_LABELS.get(kind.strip(), "当前主线学习")
            t1_lines.append(f"建议主行动：{human_kind}")
            route = snapshot.get('action_route')
            if (kind == 'take_retest' and teaching_move == 'independent_check' and isinstance(route, str)
                    and re.fullmatch(r'/(?:practice/\d+\?evaluation=\d+|roadmap\?goal_id=\d+)&retest_id=\d+', route)):
                t1_lines.append(f"仅引导学习者点击[开始独立复测]({route})，不要自行出题或索取题面")
    lesson = snapshot.get('teaching_move')
    if isinstance(lesson, dict) and lesson.get('followup') and teaching_move not in RESTRICTED_TOOL_MOVES:
        t1_lines.append("本轮由题卡承接回忆；只讲解到自然停顿，正文不再提问或布置作答。")
    lesson_plan = snapshot.get("lesson_plan")
    if isinstance(lesson_plan, dict):
        minutes = lesson_plan.get("estimated_minutes")
        if isinstance(minutes, int) and minutes >= 0:
            t1_lines.append(f"本轮可用分钟上限：{minutes}")
        if lesson_plan.get("deferred") is True:
            t1_lines.append("当前单元已延后，仅保留断点不催促")
        focus = lesson_plan.get("focus")
        if isinstance(focus, str) and focus.strip() and teaching_move not in ("answer_directly", "pause"):
            t1_lines.append(f"本单元聚焦：{focus.strip()}")
    if t1_lines:
        fragments.append(
            PromptFragment(
                name="session_primary_action",
                tier=1,
                source="session:action",
                content="【本轮行动】" + "；".join(t1_lines) + "。",
                truncatable=True,
                required=False,
                min_tokens=20,
            )
        )

    # Tier 2: evidence summary & source references (truncatable)
    t2_lines: list[str] = []
    evidence = snapshot.get("evidence_summary")
    if isinstance(evidence, dict):
        summary = evidence.get("summary")
        if isinstance(summary, str) and summary.strip():
            t2_lines.append(f"近期学习证据：{summary.strip()}")
        refs = evidence.get("refs")
        if isinstance(refs, list) and refs:
            t2_lines.append("证据引用：" + ", ".join(str(r) for r in refs[:8]))
    gaps = snapshot.get("suspected_gaps")
    if isinstance(gaps, list) and gaps and teaching_move not in ("answer_directly", "pause"):
        t2_lines.append("待核对假设缺口：" + "；".join(str(g) for g in gaps[:5]))
    source_refs = snapshot.get("source_refs")
    if isinstance(source_refs, list) and source_refs:
        t2_lines.append("可追溯资料位置：" + ", ".join(str(r) for r in source_refs[:8]))
    if t2_lines:
        fragments.append(
            PromptFragment(
                name="session_evidence_summary",
                tier=2,
                source="session:evidence",
                content="【学习证据与来源】" + "；".join(t2_lines) + "。",
                truncatable=True,
                required=False,
                min_tokens=30,
            )
        )

    source_excerpts = snapshot.get("source_excerpts")
    if isinstance(source_excerpts, list) and source_excerpts:
        excerpt_text = "\n".join(str(e).strip() for e in source_excerpts if str(e).strip())
        if excerpt_text:
            fragments.append(
                PromptFragment(
                    name="session_source_excerpts",
                    tier=2,
                    source="session:excerpts",
                    content="【资料摘录】\n" + excerpt_text,
                    truncatable=True,
                    required=False,
                    min_tokens=40,
                )
            )

    # Tier 3: optional counterexample, weekly/monthly background, anchor/analogy/persona extensions
    counterexample = snapshot.get("optional_counterexample")
    if isinstance(counterexample, dict) and teaching_move not in RESTRICTED_TOOL_MOVES:
        question = counterexample.get("question")
        if isinstance(question, str) and question.strip():
            fragments.append(
                PromptFragment(
                    name="optional_counterexample",
                    tier=3,
                    source="session:counterexample",
                    content=f"【可选反例线索】若与当前主题直接相关，可用作本轮唯一反例追问（非已犯错证据）：{question.strip()}",
                    truncatable=False,
                    required=False,
                    min_tokens=20,
                )
            )

    if isinstance(lesson_plan, dict) and teaching_move not in ("answer_directly", "pause"):
        bg_parts: list[str] = []
        if isinstance(lesson_plan.get("week"), str) and lesson_plan["week"].strip():
            bg_parts.append(f"本周背景：{lesson_plan['week'].strip()}")
        if isinstance(lesson_plan.get("month"), str) and lesson_plan["month"].strip():
            bg_parts.append(f"本月背景：{lesson_plan['month'].strip()}")
        if bg_parts:
            fragments.append(
                PromptFragment(
                    name="weekly_monthly_background",
                    tier=3,
                    source="session:plan_background",
                    content="【周期背景（仅供参考，不催做）】" + "；".join(bg_parts) + "。",
                    truncatable=False,
                    required=False,
                    min_tokens=20,
                )
            )

    for ext_key, label in (
        ("anchor_case_extension", "主线案例延伸"),
        ("analogy_extension", "类比延伸"),
        ("persona_flourish", "表达风格润色"),
    ):
        val = snapshot.get(ext_key)
        if isinstance(val, str) and val.strip() and teaching_move not in RESTRICTED_TOOL_MOVES:
            fragments.append(
                PromptFragment(
                    name=ext_key,
                    tier=3,
                    source=f"session:{ext_key}",
                    content=f"【{label}】{val.strip()}",
                    truncatable=False,
                    required=False,
                    min_tokens=20,
                )
            )

    return fragments


def _is_disallowed_caller_fragment(frag: PromptFragment, teaching_move: str) -> str | None:
    """Block contradictory or spoiler caller fragments for restricted moves."""
    name_cf = frag.name.casefold()
    source_cf = frag.source.casefold()
    if name_cf == 'g7_feedback' and teaching_move in RESTRICTED_TOOL_MOVES:
        return 'excluded_for_teaching_move'
    if teaching_move in ("answer_directly", "pause"):
        if any(
            marker in name_cf or marker in source_cf
            for marker in ("counterexample", "mindmap", "anchor_case", "roadmap_draft", "question_set", "classroom")
        ):
            return "excluded_for_teaching_move"
    if teaching_move == "independent_check":
        if any(
            marker in name_cf or marker in source_cf
            for marker in ("answer_key", "reference_answer", "worked_example", "solution", "hint", "counterexample")
        ):
            return "excluded_for_independent_check"
    return None


def build_safe_fallback_prompt(
    *,
    teaching_move: str,
    allow_questions: int,
    scope_label: str | None = None,
    user_intent_summary: str | None = None,
    checkpoint_summary: str | None = None,
    token_budget: int = 256,
) -> str:
    """Build a compact, deterministic, contradiction-free fallback prompt.

    Used when Tier 0 required constraints cannot fit the budget or post-assembly
    invariant checks detect a violation.
    """
    effective_q = 0 if teaching_move in ("answer_directly", "pause") else max(0, int(allow_questions))
    if teaching_move == "answer_directly":
        move_line = "直接简洁回答当前问题，不追问（追问上限 0）。"
    elif teaching_move == "pause":
        move_line = "一句平静收尾并保留当前断点，不提问（追问上限 0）。"
    elif teaching_move == "independent_check":
        move_line = "请学习者先独立完成当前指定题目；不给提示、示范、线索或答案。"
    elif teaching_move == "exploratory_discussion":
        move_line = "跟随学习者开放探讨假设、依据与取舍，不强套要点打分。"
    else:
        move_line = f"围绕当前主题简明回应，不编造掌握度，不泄露未到期答案，追问上限 {effective_q}。"

    parts = [
        "【安全降级边界】优先满足学习者当轮明示意图；不越权写计划，不虚构掌握或未核验通过，不暴露内部策略。",
        move_line,
    ]
    if scope_label and scope_label.strip():
        parts.append(f"范围：{scope_label.strip()[:60]}")
    if user_intent_summary and user_intent_summary.strip():
        parts.append(f"意图：{user_intent_summary.strip()[:80]}")
    if checkpoint_summary and checkpoint_summary.strip():
        parts.append(f"断点：{checkpoint_summary.strip()[:100]}")

    prompt = "\n".join(parts)
    if token_budget > 0 and estimate_tokens(prompt) > token_budget:
        # Preserve mandatory safety + move line first, shrink optional lines.
        minimal = "\n".join(parts[:2])
        if estimate_tokens(minimal) <= token_budget:
            remaining = token_budget - estimate_tokens(minimal) - 2
            kept = list(parts[:2])
            for extra in parts[2:]:
                cost = estimate_tokens(extra) + 1
                if cost <= remaining:
                    kept.append(extra)
                    remaining -= cost
                else:
                    trimmed = _truncate_text_to_tokens(extra, remaining)
                    if trimmed:
                        kept.append(trimmed)
                    break
            return "\n".join(kept)
        # Even ultra-tiny budget: keep deterministic compact boundary line.
        ultra_compact = f"满足当前意图；不虚构掌握；不泄题；追问上限{effective_q}。"
        return _truncate_text_to_tokens(ultra_compact, token_budget) or ultra_compact
    return prompt


class PromptAssembler:
    """Pure tiered prompt assembler enforcing local byte and total token budgets."""

    def __init__(
        self,
        *,
        default_token_budget: int = DEFAULT_MODEL_TOKEN_BUDGET,
        default_session_byte_budget: int = DEFAULT_SESSION_CONTEXT_BYTE_BUDGET,
    ) -> None:
        self.default_token_budget = max(0, int(default_token_budget))
        self.default_session_byte_budget = max(0, int(default_session_byte_budget))

    def assemble(
        self,
        *,
        teaching_move: str,
        allow_questions: int = 1,
        hint_limit: str | int | None = None,
        enabled_tools: Iterable[str] = (),
        fragments: Sequence[PromptFragment] = (),
        session_context: dict[str, Any] | None = None,
        token_budget: int | None = None,
        session_byte_budget: int | None = None,
        decision_id: str | None = None,
        scope_label: str | None = None,
        checkpoint_summary: str | None = None,
        user_intent_summary: str | None = None,
        include_core_boundary: bool = True,
    ) -> AssembledPrompt:
        """Assemble tiered prompt fragments under dual local-byte and total-token budgets."""
        total_budget = self.default_token_budget if token_budget is None else max(0, int(token_budget))
        local_budget = (
            self.default_session_byte_budget
            if session_byte_budget is None
            else max(0, int(session_byte_budget))
        )

        # Enforce hard question ceiling for direct-answer & pause moves.
        effective_allow_questions = (
            0 if teaching_move in ("answer_directly", "pause") else max(0, int(allow_questions))
        )

        diagnostics: list[TrimDiagnostic] = []
        candidate_fragments: list[PromptFragment] = []
        session_bytes = 0
        session_degraded = False

        # 1. Process optional session_context through policy filter + local byte budget.
        resolved_scope = scope_label
        resolved_checkpoint = checkpoint_summary
        resolved_intent = user_intent_summary

        if session_context is not None:
            filtered_ctx, filter_diags = _strip_restricted_session_fields(
                session_context, teaching_move, total_budget
            )
            diagnostics.extend(filter_diags)
            trim_res = trim_session_context(filtered_ctx, byte_budget=local_budget)
            diagnostics.extend(trim_res.diagnostics)
            session_bytes = trim_res.final_bytes
            session_degraded = trim_res.degraded_to_safe_fallback
            session_scope = _extract_scope_label(trim_res.snapshot)
            session_checkpoint = _extract_checkpoint_core(trim_res.snapshot)
            session_intent = (
                trim_res.snapshot["user_intent"].strip()
                if isinstance(trim_res.snapshot.get("user_intent"), str)
                and trim_res.snapshot["user_intent"].strip()
                else None
            )
            resolved_scope = resolved_scope or session_scope
            resolved_checkpoint = resolved_checkpoint or session_checkpoint
            resolved_intent = resolved_intent or session_intent
            if not session_degraded:
                candidate_fragments.extend(
                    _render_session_fragments(trim_res.snapshot, teaching_move=teaching_move)
                )
        else:
            session_scope = None
            session_checkpoint = None
            session_intent = None

        # 2. Build Tier 0 core boundary + explicit turn constraints.
        if include_core_boundary:
            candidate_fragments.append(
                PromptFragment(
                    name="core_boundary",
                    tier=0,
                    source="policy:core",
                    content=CORE_BOUNDARY_RULES,
                    truncatable=False,
                    required=True,
                    min_tokens=40,
                )
            )

        constraint_parts = [f"本轮追问上限：{effective_allow_questions}"]
        if hint_limit is not None:
            constraint_parts.append(f"提示上限：{hint_limit}")
        elif teaching_move == "independent_check":
            constraint_parts.append("提示上限：0（独立作答前零提示）")
        if resolved_scope and not session_scope:
            constraint_parts.append(f"范围：{resolved_scope}")
        if resolved_intent and not session_intent:
            constraint_parts.append(f"当轮意图：{resolved_intent}")
        if resolved_checkpoint and not session_checkpoint:
            constraint_parts.append(f"断点：{resolved_checkpoint}")
        candidate_fragments.append(
            PromptFragment(
                name="turn_constraints",
                tier=0,
                source="policy:constraints",
                content="【本轮硬性约束】" + "；".join(constraint_parts) + "。",
                truncatable=False,
                required=True,
                min_tokens=16,
            )
        )

        # 3. Build Tier 1 active move policy.
        move_rule = MOVE_POLICY_MODULES.get(teaching_move)
        if move_rule is None:
            diagnostics.append(
                TrimDiagnostic(
                    field="move_policy",
                    tier=1,
                    reason="unknown_teaching_move_fallback",
                    budget_tokens=total_budget,
                    original_tokens=0,
                    final_tokens=0,
                    status="trimmed",
                    budget_layer="policy_filter",
                )
            )
            move_rule = MOVE_POLICY_MODULES["worked_example"]
        candidate_fragments.append(
            PromptFragment(
                name="move_policy",
                tier=1,
                source="policy:move",
                content=move_rule,
                truncatable=False,
                required=False,
                min_tokens=24,
            )
        )

        # 4. Build optional Tool policy modules (strictly gated by enabled_tools & teaching_move).
        seen_tools: set[str] = set()
        requested_tool_fragments: dict[str, str] = {}
        for tool_name in enabled_tools:
            if tool_name in seen_tools:
                continue
            seen_tools.add(tool_name)
            module_text = TOOL_POLICY_MODULES.get(tool_name)
            if module_text is None:
                diagnostics.append(
                    TrimDiagnostic(
                        field=f"tool_policy:{tool_name}",
                        tier=3,
                        reason="unknown_tool_module",
                        budget_tokens=total_budget,
                        original_tokens=0,
                        final_tokens=0,
                        status="dropped",
                        budget_layer="policy_filter",
                    )
                )
                continue
            if teaching_move in RESTRICTED_TOOL_MOVES:
                diagnostics.append(
                    TrimDiagnostic(
                        field=f"tool_policy:{tool_name}",
                        tier=3,
                        reason="restricted_by_teaching_move",
                        budget_tokens=total_budget,
                        original_tokens=estimate_tokens(module_text),
                        final_tokens=0,
                        status="dropped",
                        budget_layer="policy_filter",
                    )
                )
                continue
            frag_name = f"tool_policy:{tool_name}"
            requested_tool_fragments[frag_name] = tool_name
            candidate_fragments.append(
                PromptFragment(
                    name=frag_name,
                    tier=2,
                    source=f"policy:tool:{tool_name}",
                    content=module_text,
                    truncatable=False,
                    required=False,
                    min_tokens=24,
                )
            )

        # 5. Filter and merge caller-supplied fragments.
        for frag in fragments:
            if not frag.content or not frag.content.strip():
                continue
            disallowed_reason = _is_disallowed_caller_fragment(frag, teaching_move)
            if disallowed_reason is not None:
                diagnostics.append(
                    TrimDiagnostic(
                        field=frag.name,
                        tier=frag.tier,
                        reason=disallowed_reason,
                        budget_tokens=total_budget,
                        original_tokens=estimate_tokens(frag.content),
                        final_tokens=0,
                        status="dropped",
                        budget_layer="policy_filter",
                    )
                )
                continue
            candidate_fragments.append(frag)

        # If local session context already exhausted Tier 0 budget, degrade safely.
        if session_degraded:
            fallback_text = build_safe_fallback_prompt(
                teaching_move=teaching_move,
                allow_questions=effective_allow_questions,
                scope_label=resolved_scope,
                user_intent_summary=resolved_intent,
                checkpoint_summary=resolved_checkpoint,
                token_budget=total_budget,
            )
            return AssembledPrompt(
                system_prompt=fallback_text,
                teaching_move=teaching_move,
                allow_questions=effective_allow_questions,
                decision_id=decision_id,
                included_fragments=("safe_fallback",),
                trimmed_fragments=(),
                dropped_fragments=tuple(f.name for f in candidate_fragments),
                mounted_tools=(),
                diagnostics=tuple(diagnostics),
                token_budget=total_budget,
                estimated_tokens=estimate_tokens(fallback_text),
                session_byte_budget=local_budget,
                session_bytes=session_bytes,
                degraded_to_safe_fallback=True,
                fallback_reason="local_session_tier0_overflow",
            )

        # 6. Allocate total model token budget in strict Tier 0 -> Tier 1 -> Tier 2 -> Tier 3 order.
        # Tier 3 is always dropped before Tier 2 is trimmed.
        by_tier: dict[Tier, list[PromptFragment]] = {0: [], 1: [], 2: [], 3: []}
        for frag in candidate_fragments:
            by_tier[frag.tier].append(frag)

        sep_tokens = 1  # "\n\n" overhead per joined fragment
        selected: list[tuple[PromptFragment, str]] = []
        included_names: list[str] = []
        trimmed_names: list[str] = []
        dropped_names: list[str] = []
        used_tokens = 0

        def trigger_safe_fallback(reason: str, overflow_field: str) -> AssembledPrompt:
            diagnostics.append(
                TrimDiagnostic(
                    field=overflow_field,
                    tier=0,
                    reason=reason,
                    budget_tokens=total_budget,
                    original_tokens=sum(estimate_tokens(f.content) for f in by_tier[0]),
                    final_tokens=0,
                    status="dropped",
                    budget_layer="model_total",
                )
            )
            # Mark all non-included fragments as dropped under safe fallback.
            already_recorded = {d.field for d in diagnostics if d.budget_layer == "model_total"}
            for tier_k in (0, 1, 2, 3):
                for pending in by_tier[tier_k]:
                    if pending.name not in already_recorded:
                        diagnostics.append(
                            TrimDiagnostic(
                                field=pending.name,
                                tier=pending.tier,
                                reason="dropped_due_to_safe_fallback",
                                budget_tokens=total_budget,
                                original_tokens=estimate_tokens(pending.content),
                                final_tokens=0,
                                status="dropped",
                                budget_layer="model_total",
                            )
                        )
            fallback_text = build_safe_fallback_prompt(
                teaching_move=teaching_move,
                allow_questions=effective_allow_questions,
                scope_label=resolved_scope,
                user_intent_summary=resolved_intent,
                checkpoint_summary=resolved_checkpoint,
                token_budget=total_budget,
            )
            return AssembledPrompt(
                system_prompt=fallback_text,
                teaching_move=teaching_move,
                allow_questions=effective_allow_questions,
                decision_id=decision_id,
                included_fragments=("safe_fallback",),
                trimmed_fragments=(),
                dropped_fragments=tuple(f.name for f in candidate_fragments),
                mounted_tools=(),
                diagnostics=tuple(diagnostics),
                token_budget=total_budget,
                estimated_tokens=estimate_tokens(fallback_text),
                session_byte_budget=local_budget,
                session_bytes=session_bytes,
                degraded_to_safe_fallback=True,
                fallback_reason=reason,
            )

        # ---- Tier 0: required fragments MUST fit (fixed first, then truncatable) ----
        tier0_required = [f for f in by_tier[0] if f.required]
        tier0_optional = [f for f in by_tier[0] if not f.required]

        fixed_t0_required = [f for f in tier0_required if not f.truncatable]
        trunc_t0_required = [f for f in tier0_required if f.truncatable]

        # 1. Allocate non-truncatable required Tier 0 fragments first so exact room is known.
        for frag in fixed_t0_required:
            overhead = sep_tokens if selected else 0
            orig_tokens = estimate_tokens(frag.content)
            if used_tokens + overhead + orig_tokens > total_budget:
                return trigger_safe_fallback("tier0_required_budget_exceeded", frag.name)
            selected.append((frag, frag.content))
            included_names.append(frag.name)
            used_tokens += overhead + orig_tokens
            diagnostics.append(
                TrimDiagnostic(
                    field=frag.name,
                    tier=0,
                    reason="included",
                    budget_tokens=total_budget,
                    original_tokens=orig_tokens,
                    final_tokens=orig_tokens,
                    status="included",
                    budget_layer="model_total",
                )
            )

        # 2. Allocate truncatable required Tier 0 fragments from remaining room,
        # reserving headroom for Tier 1 active move policy whenever min_tokens still fit.
        min_trunc_t0 = sum(
            f.min_tokens + (sep_tokens if (selected or idx > 0) else 0)
            for idx, f in enumerate(trunc_t0_required)
        )
        if trunc_t0_required and used_tokens + min_trunc_t0 > total_budget:
            return trigger_safe_fallback("tier0_required_budget_exceeded", trunc_t0_required[0].name)

        move_policy_reserve = sum(
            estimate_tokens(f.content) + sep_tokens
            for f in by_tier[1]
            if f.name == "move_policy"
        )
        trunc_t0_remaining_count = len(trunc_t0_required)
        for frag in trunc_t0_required:
            overhead = sep_tokens if selected else 0
            orig_tokens = estimate_tokens(frag.content)
            room = max(0, total_budget - used_tokens - overhead)
            usable_room = (
                room - move_policy_reserve
                if room - move_policy_reserve >= frag.min_tokens
                else room
            )
            share = max(frag.min_tokens, usable_room // max(1, trunc_t0_remaining_count))
            if orig_tokens <= usable_room:
                selected.append((frag, frag.content))
                included_names.append(frag.name)
                used_tokens += overhead + orig_tokens
                trunc_t0_remaining_count -= 1
                diagnostics.append(
                    TrimDiagnostic(
                        field=frag.name,
                        tier=0,
                        reason="included",
                        budget_tokens=total_budget,
                        original_tokens=orig_tokens,
                        final_tokens=orig_tokens,
                        status="included",
                        budget_layer="model_total",
                    )
                )
            else:
                cap = min(usable_room, share)
                trimmed = _truncate_text_to_tokens(frag.content, cap)
                if trimmed is None or estimate_tokens(trimmed) < min(frag.min_tokens, orig_tokens):
                    return trigger_safe_fallback("tier0_required_budget_exceeded", frag.name)
                final_tok = estimate_tokens(trimmed)
                selected.append((frag, trimmed))
                trimmed_names.append(frag.name)
                used_tokens += overhead + final_tok
                trunc_t0_remaining_count -= 1
                diagnostics.append(
                    TrimDiagnostic(
                        field=frag.name,
                        tier=0,
                        reason="model_token_budget",
                        budget_tokens=total_budget,
                        original_tokens=orig_tokens,
                        final_tokens=final_tok,
                        status="trimmed",
                        budget_layer="model_total",
                    )
                )

        # Fit optional Tier 0 fragments.
        for frag in tier0_optional:
            used_tokens = self._allocate_single(
                frag,
                selected=selected,
                included_names=included_names,
                trimmed_names=trimmed_names,
                dropped_names=dropped_names,
                diagnostics=diagnostics,
                used_tokens=used_tokens,
                total_budget=total_budget,
                sep_tokens=sep_tokens,
                drop_reason="model_token_budget",
            )

        # ---- Tier 1: active move policy & primary action ----
        for frag in by_tier[1]:
            if frag.required:
                overhead = sep_tokens if selected else 0
                orig_tokens = estimate_tokens(frag.content)
                room = max(0, total_budget - used_tokens - overhead)
                if orig_tokens > room and not frag.truncatable:
                    return trigger_safe_fallback("tier1_required_budget_exceeded", frag.name)
            used_tokens = self._allocate_single(
                frag,
                selected=selected,
                included_names=included_names,
                trimmed_names=trimmed_names,
                dropped_names=dropped_names,
                diagnostics=diagnostics,
                used_tokens=used_tokens,
                total_budget=total_budget,
                sep_tokens=sep_tokens,
                drop_reason="model_token_budget",
            )

        # ---- Tier 2: source excerpts & evidence summary (NEVER starved by Tier 3!) ----
        # First check if Tier 2 needs trimming; if so, ALL Tier 3 is guaranteed dropped first.
        tier2_total_needed = sum(
            estimate_tokens(f.content) + (sep_tokens if (selected or idx > 0) else 0)
            for idx, f in enumerate(by_tier[2])
        )
        tier2_tight = used_tokens + tier2_total_needed > total_budget

        # Allocate non-truncatable Tier 2 items first (atomic evidence/tool rules), then share
        # remaining room across truncatable Tier 2 items (excerpts).
        t2_fixed = [f for f in by_tier[2] if not f.truncatable]
        t2_trunc = [f for f in by_tier[2] if f.truncatable]

        for frag in t2_fixed:
            used_tokens = self._allocate_single(
                frag,
                selected=selected,
                included_names=included_names,
                trimmed_names=trimmed_names,
                dropped_names=dropped_names,
                diagnostics=diagnostics,
                used_tokens=used_tokens,
                total_budget=total_budget,
                sep_tokens=sep_tokens,
                drop_reason="model_token_budget",
            )

        if t2_trunc:
            # Fair budget sharing: shorter truncatable items stay whole, longer share remainder.
            remaining_t2 = max(0, total_budget - used_tokens)
            indexed = sorted(
                ((estimate_tokens(f.content), idx, f) for idx, f in enumerate(t2_trunc)),
                key=lambda item: item[0],
            )
            allotments: dict[int, int] = {}
            rem = remaining_t2
            for pos, (cost, idx, _f) in enumerate(indexed):
                overhead = sep_tokens if (selected or pos > 0) else 0
                share = max(0, (rem // max(1, len(indexed) - pos)) - overhead)
                allotments[idx] = min(cost, share)
                rem = max(0, rem - allotments[idx] - overhead)

            for idx, frag in enumerate(t2_trunc):
                overhead = sep_tokens if selected else 0
                orig_tokens = estimate_tokens(frag.content)
                room = max(0, total_budget - used_tokens - overhead)
                cap = min(room, allotments.get(idx, room)) if tier2_tight else room
                if orig_tokens <= room and orig_tokens <= cap:
                    selected.append((frag, frag.content))
                    included_names.append(frag.name)
                    used_tokens += overhead + orig_tokens
                    diagnostics.append(
                        TrimDiagnostic(
                            field=frag.name,
                            tier=2,
                            reason="included",
                            budget_tokens=total_budget,
                            original_tokens=orig_tokens,
                            final_tokens=orig_tokens,
                            status="included",
                            budget_layer="model_total",
                        )
                    )
                elif cap >= frag.min_tokens:
                    trimmed = _truncate_text_to_tokens(frag.content, cap)
                    if trimmed is not None:
                        final_tok = estimate_tokens(trimmed)
                        selected.append((frag, trimmed))
                        trimmed_names.append(frag.name)
                        used_tokens += overhead + final_tok
                        diagnostics.append(
                            TrimDiagnostic(
                                field=frag.name,
                                tier=2,
                                reason="model_token_budget",
                                budget_tokens=total_budget,
                                original_tokens=orig_tokens,
                                final_tokens=final_tok,
                                status="trimmed",
                                budget_layer="model_total",
                            )
                        )
                    else:
                        dropped_names.append(frag.name)
                        diagnostics.append(
                            TrimDiagnostic(
                                field=frag.name,
                                tier=2,
                                reason="model_token_budget",
                                budget_tokens=total_budget,
                                original_tokens=orig_tokens,
                                final_tokens=0,
                                status="dropped",
                                budget_layer="model_total",
                            )
                        )
                else:
                    dropped_names.append(frag.name)
                    diagnostics.append(
                        TrimDiagnostic(
                            field=frag.name,
                            tier=2,
                            reason="model_token_budget",
                            budget_tokens=total_budget,
                            original_tokens=orig_tokens,
                            final_tokens=0,
                            status="dropped",
                            budget_layer="model_total",
                        )
                    )

        # ---- Tier 3: optional counterexamples, weekly/monthly background, extensions ----
        # If Tier 2 was trimmed or dropped, Tier 3 MUST be dropped (never included when Tier 2 was squeezed).
        tier2_was_squeezed = any(
            d.tier == 2 and d.budget_layer == "model_total" and d.status in ("trimmed", "dropped")
            for d in diagnostics
        )
        # Feedback is an optional observation, not a second instruction. Give
        # other extensions first claim on a small remaining context budget.
        for frag in sorted(by_tier[3], key=lambda item: item.name == 'g7_feedback'):
            orig_tokens = estimate_tokens(frag.content)
            if tier2_was_squeezed:
                dropped_names.append(frag.name)
                diagnostics.append(
                    TrimDiagnostic(
                        field=frag.name,
                        tier=3,
                        reason="tier3_dropped_before_tier2_trim",
                        budget_tokens=total_budget,
                        original_tokens=orig_tokens,
                        final_tokens=0,
                        status="dropped",
                        budget_layer="model_total",
                    )
                )
                continue
            used_tokens = self._allocate_single(
                frag,
                selected=selected,
                included_names=included_names,
                trimmed_names=trimmed_names,
                dropped_names=dropped_names,
                diagnostics=diagnostics,
                used_tokens=used_tokens,
                total_budget=total_budget,
                sep_tokens=sep_tokens,
                drop_reason="model_token_budget",
            )

        # Assemble final prompt in canonical tier order (0 -> 1 -> 2 -> 3).
        selected.sort(key=lambda pair: pair[0].tier)
        system_prompt = "\n\n".join(text for _frag, text in selected)
        actual_tokens = estimate_tokens(system_prompt)
        mounted_tools = tuple(
            requested_tool_fragments[frag.name]
            for frag, _text in selected
            if frag.name in requested_tool_fragments
        )

        return AssembledPrompt(
            system_prompt=system_prompt,
            teaching_move=teaching_move,
            allow_questions=effective_allow_questions,
            decision_id=decision_id,
            included_fragments=tuple(included_names),
            trimmed_fragments=tuple(trimmed_names),
            dropped_fragments=tuple(dropped_names),
            mounted_tools=mounted_tools,
            diagnostics=tuple(diagnostics),
            token_budget=total_budget,
            estimated_tokens=actual_tokens,
            session_byte_budget=local_budget,
            session_bytes=session_bytes,
            degraded_to_safe_fallback=False,
            fallback_reason=None,
        )

    @staticmethod
    def _allocate_single(
        frag: PromptFragment,
        *,
        selected: list[tuple[PromptFragment, str]],
        included_names: list[str],
        trimmed_names: list[str],
        dropped_names: list[str],
        diagnostics: list[TrimDiagnostic],
        used_tokens: int,
        total_budget: int,
        sep_tokens: int,
        drop_reason: str,
    ) -> int:
        overhead = sep_tokens if selected else 0
        orig_tokens = estimate_tokens(frag.content)
        room = max(0, total_budget - used_tokens - overhead)
        if orig_tokens <= room:
            selected.append((frag, frag.content))
            included_names.append(frag.name)
            diagnostics.append(
                TrimDiagnostic(
                    field=frag.name,
                    tier=frag.tier,
                    reason="included",
                    budget_tokens=total_budget,
                    original_tokens=orig_tokens,
                    final_tokens=orig_tokens,
                    status="included",
                    budget_layer="model_total",
                )
            )
            return used_tokens + overhead + orig_tokens
        if frag.truncatable and room >= frag.min_tokens:
            trimmed = _truncate_text_to_tokens(frag.content, room)
            if trimmed is not None:
                final_tok = estimate_tokens(trimmed)
                selected.append((frag, trimmed))
                trimmed_names.append(frag.name)
                diagnostics.append(
                    TrimDiagnostic(
                        field=frag.name,
                        tier=frag.tier,
                        reason=drop_reason,
                        budget_tokens=total_budget,
                        original_tokens=orig_tokens,
                        final_tokens=final_tok,
                        status="trimmed",
                        budget_layer="model_total",
                    )
                )
                return used_tokens + overhead + final_tok
        dropped_names.append(frag.name)
        diagnostics.append(
            TrimDiagnostic(
                field=frag.name,
                tier=frag.tier,
                reason=drop_reason,
                budget_tokens=total_budget,
                original_tokens=orig_tokens,
                final_tokens=0,
                status="dropped",
                budget_layer="model_total",
            )
        )
        return used_tokens


def verify_assembled_prompt(
    assembled: AssembledPrompt,
    *,
    teaching_move: str,
    allow_questions: int,
    forbidden_substrings: tuple[str, ...] = (),
) -> ConstraintCheckResult:
    """Verify post-assembly safety, isolation, and anti-leakage invariants."""
    violations: list[str] = []
    checked_rules = [
        "move_alignment",
        "question_budget_alignment",
        "no_raw_policy_internals",
        "no_classroom_bloat_on_direct_or_pause",
        "no_spoiler_on_independent_check",
        "no_forbidden_substrings",
        "token_budget_respected",
    ]
    text = assembled.system_prompt or ""
    text_cf = text.casefold()

    # 1. Move alignment
    if assembled.teaching_move != teaching_move:
        violations.append("teaching_move_mismatch")

    # 2. Question budget alignment
    expected_q = 0 if teaching_move in ("answer_directly", "pause") else max(0, int(allow_questions))
    if assembled.allow_questions != expected_q:
        violations.append("allow_questions_mismatch")
    if expected_q == 0 and re.search(r"追问上限\s*[：:]?\s*[1-9]", text):
        violations.append("contradictory_question_limit_in_prompt")

    # 3. No leaked internal strategy names or raw policy JSON identifiers
    for ident in _FORBIDDEN_INTERNAL_IDENTIFIERS:
        if ident.casefold() in text_cf:
            violations.append(f"leaked_internal_identifier:{ident}")

    # 4. No classroom workflow bloat in answer_directly or pause
    if teaching_move in ("answer_directly", "pause"):
        if assembled.mounted_tools:
            violations.append("restricted_move_mounted_tools")
        for marker in _CLASSROOM_BLOAT_MARKERS:
            if marker.casefold() in text_cf:
                violations.append(f"classroom_bloat_present:{marker}")

    # 5. No leaked answer key / hints / worked solution in independent_check
    if teaching_move == "independent_check":
        if assembled.mounted_tools:
            violations.append("independent_check_mounted_tools")
        for label, pattern in _INDEPENDENT_CHECK_SPOILER_PATTERNS:
            if pattern.search(text):
                violations.append(f"independent_check_spoiler:{label}")

    # 6. Caller-provided forbidden substrings (e.g., actual answer key or reserved question text)
    for idx, secret in enumerate(forbidden_substrings):
        if secret and secret.casefold() in text_cf:
            violations.append(f"forbidden_substring_leaked:{idx}")

    # 7. Token budget check (allow tiny ultra-minimal fallback only when already flagged degraded)
    if not assembled.degraded_to_safe_fallback and assembled.estimated_tokens > assembled.token_budget:
        violations.append("token_budget_exceeded")

    ok = len(violations) == 0
    return ConstraintCheckResult(
        ok=ok,
        violations=tuple(violations),
        should_fallback=(not ok) or assembled.degraded_to_safe_fallback,
        checked_rules=tuple(checked_rules),
    )


__all__ = [
    "PROMPT_ASSEMBLER_VERSION",
    "DEFAULT_SESSION_CONTEXT_BYTE_BUDGET",
    "DEFAULT_MODEL_TOKEN_BUDGET",
    "RESTRICTED_TOOL_MOVES",
    "CORE_BOUNDARY_RULES",
    "MOVE_POLICY_MODULES",
    "TOOL_POLICY_MODULES",
    "Tier",
    "FragmentStatus",
    "BudgetLayer",
    "PromptFragment",
    "TrimDiagnostic",
    "SessionContextTrimResult",
    "AssembledPrompt",
    "ConstraintCheckResult",
    "trim_session_context",
    "build_safe_fallback_prompt",
    "PromptAssembler",
    "verify_assembled_prompt",
]
