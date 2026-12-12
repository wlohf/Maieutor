"""Layer-2 Evolving Anchor Case service with strict Layer-3 orthogonal mastery projection.

Design invariants:
- Layer 2 (AnchorCase) owns ONLY case blueprint structure, module case_status
  (unbuilt | assumed | in_progress | designed | needs_refactor), design decisions,
  considered alternatives, and open tensions.
- Layer 3 (UserConceptState + LearnerEvidence) owns user mastery and is projected
  read-only at read time. Never store user mastery inside AnchorCase.
- Sandbox isolation: origin='pedagogical_sandbox' is explicitly flagged in every API
  response and prompt hot card so hypothetical designs never masquerade as real projects.
- Tiered confirmation: `no_case_change` and routine progress/tension updates can persist
  directly with full revision logs; refactors or edits touching `user_locked` modules
  stay in `draft` until explicitly confirmed by the learner.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.anchor_case import AnchorCase, AnchorCaseRevision
from app.models.chat import ChatConversation
from app.models.concept import Concept, ConceptAlias
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.material import Chapter, Material
from app.services.learner_model_service import counts_as_ability
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_utc_iso, utc_now_db

VALID_OWNER_TYPES = frozenset({"goal", "project", "material"})
VALID_ANCHOR_MODES = frozenset({"evolving_system", "problem_chain", "recurring_scenario", "framework_only"})
VALID_ORIGINS = frozenset({"pedagogical_sandbox", "user_real_project"})
VALID_CASE_STATUSES = frozenset({"unbuilt", "assumed", "in_progress", "designed", "needs_refactor"})
VALID_CHANGE_KINDS = frozenset({"init", "evolve", "refactor", "no_case_change", "manual_edit"})

CASE_STATUS_LABELS: dict[str, str] = {
    "unbuilt": "尚未设计",
    "assumed": "预设具备",
    "in_progress": "正在设计",
    "designed": "用户参与设计",
    "needs_refactor": "待重构",
}

MASTERY_LABELS: dict[str, str] = {
    "unlearned": "未学习",
    "needs_diagnosis": "待诊断",
    "learning": "学习中",
    "needs_validation": "待验收",
    "verified": "已独立验证",
}

MODE_LABELS: dict[str, str] = {
    "evolving_system": "持续演进系统",
    "problem_chain": "核心问题演进链",
    "recurring_scenario": "核心场景复盘",
    "framework_only": "仅全局知识框架",
}

ORIGIN_LABELS: dict[str, str] = {
    "pedagogical_sandbox": "教学沙盘",
    "user_real_project": "真实项目",
}

_AGENT_KEYWORDS = (
    "agent", "智能体", "llm", "大模型", "rag", "mcp", "ai应用", "ai 应用",
    "上下文工程", "prompt", "提示工程", "多智能体", "workflow", "langgraph",
)
_SYSTEM_ENGINEERING_KEYWORDS = (
    "操作系统", "os", "计算机组成", "计组", "体系结构", "cpu", "计算机网络", "网络协议", "tcp",
    "数据库", "mysql", "postgres", "redis", "分布式", "微服务", "编译原理", "编译器", "后端",
    "前端", "react", "vue", "全栈", "系统设计", "架构", "docker", "kubernetes", "k8s", "linux",
    "pytorch", "深度学习", "机器学习", "模型训练", "推理引擎", "cuda", "rust", "golang", "java",
    "python工程", "工程实战", "开发", "项目实战", "中间件", "消息队列", "缓存系统",
)
_PROBLEM_CHAIN_KEYWORDS = (
    "数学", "线性代数", "线代", "微积分", "高数", "概率", "统计", "离散数学", "信息论",
    "优化理论", "算法", "数据结构", "动态规划", "图论", "leetcode", "力扣", "刷题",
    "物理", "力学", "电磁", "量子", "电路", "信号与系统", "自动控制", "证明", "推导", "考研数学",
)
_RECURRING_SCENARIO_KEYWORDS = (
    "英语", "口语", "雅思", "托福", "ielts", "toefl", "日语", "外语", "写作", "表达", "沟通",
    "面试", "八股", "求职", "简历", "产品经理", "产品设计", "运营", "管理", "领导力", "演讲",
    "法考", "法律", "医学", "临床", "病例", "诊断", "心理学", "咨询", "商业分析", "投资", "金融",
)
_FRAMEWORK_ONLY_KEYWORDS = (
    "单词", "词汇", "背诵", "词表", "速查", "闪卡", "常识", "杂记", "碎片", "百科", "清单",
)


def _norm_key(text: str | None) -> str:
    cleaned = unicodedata.normalize("NFKC", str(text or "")).strip().casefold()
    return re.sub(r"[\s\W_]+", "", cleaned)


def _slug_key(text: str | None, fallback: str) -> str:
    raw = unicodedata.normalize("NFKC", str(text or "")).strip().casefold()
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", raw).strip("_")[:48]
    return slug or fallback


def _format_version_label(version_num: int) -> str:
    return f"V{max(1, int(version_num))}.0"


def infer_anchor_mode_and_starter(
    goal_title: str,
    *,
    description: str | None = None,
    folder_path: str | None = None,
    material_title: str | None = None,
    query: str | None = None,
    forced_mode: str | None = None,
) -> tuple[str, str, str, str, dict[str, Any]]:
    """Auto-route the best AnchorCase mode & starter blueprint without asking the user to choose.

    Returns ``(anchor_mode, routing_reason, title, goal_summary, blueprint)``.
    """
    clean_title = " ".join((goal_title or "").split()).strip() or "当前学习目标"
    hay = " ".join(
        part for part in (goal_title, description, folder_path, material_title, query) if part
    ).casefold()

    is_agent = any(kw in hay for kw in _AGENT_KEYWORDS)
    if forced_mode in VALID_ANCHOR_MODES:
        mode = forced_mode
        reason = f"按指定模式路由为「{MODE_LABELS[mode]}」"
    elif any(kw in hay for kw in _FRAMEWORK_ONLY_KEYWORDS) and not is_agent:
        mode = "framework_only"
        reason = "检测到碎片/词表速查型目标，默认采用纯全局知识框架，不强行编造系统案例"
    elif is_agent:
        mode = "evolving_system"
        reason = "检测到 Agent / LLM 工程体系目标，自动路由为持续演进系统沙盘"
    elif any(kw in hay for kw in _PROBLEM_CHAIN_KEYWORDS):
        mode = "problem_chain"
        reason = "检测到数理/算法/原理推导型目标，自动路由为核心问题演进链"
    elif any(kw in hay for kw in _RECURRING_SCENARIO_KEYWORDS):
        mode = "recurring_scenario"
        reason = "检测到语言/面试/实务场景型目标，自动路由为核心场景复盘"
    elif any(kw in hay for kw in _SYSTEM_ENGINEERING_KEYWORDS):
        mode = "evolving_system"
        reason = "检测到系统与工程架构类目标，自动路由为持续演进系统沙盘"
    else:
        mode = "framework_only"
        reason = "暂未限定单一工程系统，先以全局知识框架启动；教练将在后续对话中按真实内容自动升级模式"

    if mode == "evolving_system" and is_agent:
        return (
            mode,
            reason,
            "个人 AI Agent 助手",
            f"围绕「{clean_title}」从 0 到 1 持续推演、重构并验真一套个人 AI Agent 架构。",
            {
                "modules": [
                    {
                        "key": "tool_calling",
                        "name": "工具调用 (Tool Calling)",
                        "case_status": "assumed",
                        "concept_names": ["Tool Calling", "工具调用", "Function Calling"],
                        "concept_ids": [],
                        "design_decision": "预设已具备基础外部工具调用能力，便于直接聚焦后续模块；可随时回到本章独立验真。",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "context",
                        "name": "上下文管理 (Context)",
                        "case_status": "unbuilt",
                        "concept_names": ["上下文工程", "Context Management", "上下文窗口", "Context"],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "cache",
                        "name": "前缀缓存 (Prompt Cache)",
                        "case_status": "unbuilt",
                        "concept_names": ["Prompt Cache", "KV Cache", "缓存", "前缀复用"],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "memory",
                        "name": "长期记忆 (Memory)",
                        "case_status": "unbuilt",
                        "concept_names": ["长期记忆", "Memory", "记忆管理"],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "planning",
                        "name": "规划与拆解 (Planning)",
                        "case_status": "unbuilt",
                        "concept_names": ["Planning", "任务规划", "ReAct"],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "runtime_eval",
                        "name": "运行时与评测 (Runtime & Eval)",
                        "case_status": "unbuilt",
                        "concept_names": ["Runtime", "Evaluation", "评测", "状态恢复"],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                ],
                "open_tensions": [
                    "多轮对话变长后，上下文窗口容易超限且关键指令易被稀释——需要系统设计上下文结构与裁剪策略。"
                ],
                "refactored_decisions": [],
            },
        )

    if mode == "problem_chain":
        return (
            mode,
            reason,
            f"{clean_title[:48]} · 问题演进链",
            f"围绕「{clean_title}」沿着核心母问题逐步推导、辨析反例并打通跨题型迁移。",
            {
                "modules": [
                    {
                        "key": "intuition_motivation",
                        "name": "核心定义与直觉动机",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "derivation_chain",
                        "name": "主定理与推导链条",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "boundary_counterexamples",
                        "name": "适用前提与反例边界",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "synthesis_transfer",
                        "name": "跨题型综合与迁移",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                ],
                "open_tensions": [
                    "先从最原始的母问题出发，明确为什么需要引入第一个核心概念与工具。"
                ],
                "refactored_decisions": [],
            },
        )

    if mode == "recurring_scenario":
        return (
            mode,
            reason,
            f"{clean_title[:48]} · 场景复盘沙盘",
            f"围绕「{clean_title}」在持续演进的高频真实场景中反复演练、纠偏与迁移。",
            {
                "modules": [
                    {
                        "key": "scenario_frame",
                        "name": "高频核心场景结构",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "decision_criteria",
                        "name": "关键表达与判断准则",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "pitfalls_recovery",
                        "name": "常见失误与应对策略",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                    {
                        "key": "novel_transfer",
                        "name": "陌生高压场景迁移",
                        "case_status": "unbuilt",
                        "concept_names": [],
                        "concept_ids": [],
                        "design_decision": "",
                        "considered_alternatives": [],
                        "user_locked": False,
                    },
                ],
                "open_tensions": [
                    "先选定一个最贴近目标的高频主场景，逐步加入约束与变体。"
                ],
                "refactored_decisions": [],
            },
        )

    if mode == "framework_only":
        return (
            mode,
            reason,
            f"{clean_title[:48]} · 全局知识框架",
            f"围绕「{clean_title}」先建立全局知识地图与概念关联，不强行编造虚构系统案例；教练会在对话中按需自动升级为演进案例。",
            {
                "modules": [],
                "open_tensions": [],
                "refactored_decisions": [],
            },
        )

    return (
        "evolving_system",
        reason,
        f"{clean_title[:48]} · 演进系统沙盘",
        f"围绕「{clean_title}」建立一套贯穿各章节的核心推演案例，随学习不断演进与重构。",
        {
            "modules": [
                {
                    "key": "foundation",
                    "name": "基础结构与核心边界",
                    "case_status": "unbuilt",
                    "concept_names": [],
                    "concept_ids": [],
                    "design_decision": "",
                    "considered_alternatives": [],
                    "user_locked": False,
                },
                {
                    "key": "core_mechanism",
                    "name": "核心机制设计",
                    "case_status": "unbuilt",
                    "concept_names": [],
                    "concept_ids": [],
                    "design_decision": "",
                    "considered_alternatives": [],
                    "user_locked": False,
                },
                {
                    "key": "collaboration_tradeoff",
                    "name": "模块协同与权衡",
                    "case_status": "unbuilt",
                    "concept_names": [],
                    "concept_ids": [],
                    "design_decision": "",
                    "considered_alternatives": [],
                    "user_locked": False,
                },
                {
                    "key": "validation_transfer",
                    "name": "故障边界与迁移验证",
                    "case_status": "unbuilt",
                    "concept_names": [],
                    "concept_ids": [],
                    "design_decision": "",
                    "considered_alternatives": [],
                    "user_locked": False,
                },
            ],
            "open_tensions": [
                "先明确该系统当前最核心的问题与边界，再从第一个模块开始逐步组装与验证。"
            ],
            "refactored_decisions": [],
        },
    )


def starter_blueprint_for_goal(goal_title: str, folder_path: str | None = None) -> tuple[str, str, dict[str, Any]]:
    """Backwards-compatible wrapper returning ``(title, goal_summary, blueprint)``."""
    _, _, title, summary, bp = infer_anchor_mode_and_starter(
        goal_title,
        folder_path=folder_path,
        forced_mode="evolving_system",
    )
    return title, summary, bp


def normalize_blueprint(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Sanitize and normalize a blueprint payload into canonical schema."""
    data = raw if isinstance(raw, dict) else {}
    raw_modules = data.get("modules") if isinstance(data.get("modules"), list) else []
    modules: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_modules[:24]):
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split()).strip()[:80]
        if not name:
            continue
        key = _slug_key(item.get("key") or name, f"mod_{idx + 1}")
        if key in seen_keys:
            key = f"{key}_{idx + 1}"[:48]
        seen_keys.add(key)

        case_status = str(item.get("case_status") or "unbuilt").strip().lower()
        if case_status not in VALID_CASE_STATUSES:
            case_status = "unbuilt"

        raw_cnames = item.get("concept_names") if isinstance(item.get("concept_names"), list) else []
        concept_names = []
        for cn in raw_cnames[:12]:
            clean = " ".join(str(cn or "").split()).strip()[:80]
            if clean and clean not in concept_names:
                concept_names.append(clean)

        raw_cids = item.get("concept_ids") if isinstance(item.get("concept_ids"), list) else []
        concept_ids: list[int] = []
        for cid in raw_cids[:16]:
            if isinstance(cid, int) and not isinstance(cid, bool) and cid > 0 and cid not in concept_ids:
                concept_ids.append(cid)

        raw_alts = item.get("considered_alternatives") if isinstance(item.get("considered_alternatives"), list) else []
        alternatives: list[dict[str, str]] = []
        for alt in raw_alts[:6]:
            if isinstance(alt, dict):
                opt = " ".join(str(alt.get("option") or "").split()).strip()[:100]
                if not opt:
                    continue
                alternatives.append({
                    "option": opt,
                    "pros": " ".join(str(alt.get("pros") or "").split()).strip()[:180],
                    "cons": " ".join(str(alt.get("cons") or "").split()).strip()[:180],
                    "why_not_chosen": " ".join(str(alt.get("why_not_chosen") or "").split()).strip()[:200],
                })
            elif isinstance(alt, str) and alt.strip():
                alternatives.append({
                    "option": alt.strip()[:100],
                    "pros": "",
                    "cons": "",
                    "why_not_chosen": "",
                })

        modules.append({
            "key": key,
            "name": name,
            "case_status": case_status,
            "concept_names": concept_names,
            "concept_ids": concept_ids,
            "design_decision": " ".join(str(item.get("design_decision") or "").split()).strip()[:500],
            "considered_alternatives": alternatives,
            "user_locked": bool(item.get("user_locked", False)),
        })

    raw_tensions = data.get("open_tensions") if isinstance(data.get("open_tensions"), list) else []
    open_tensions: list[str] = []
    for t_item in raw_tensions[:8]:
        clean = " ".join(str(t_item or "").split()).strip()[:240]
        if clean and clean not in open_tensions:
            open_tensions.append(clean)

    raw_refactors = data.get("refactored_decisions") if isinstance(data.get("refactored_decisions"), list) else []
    refactored: list[dict[str, str]] = []
    for rf in raw_refactors[:16]:
        if not isinstance(rf, dict):
            continue
        reason = " ".join(str(rf.get("reason") or "").split()).strip()[:240]
        new_dec = " ".join(str(rf.get("new_decision") or "").split()).strip()[:240]
        if not reason and not new_dec:
            continue
        refactored.append({
            "module_key": str(rf.get("module_key") or "").strip()[:48],
            "old_decision": " ".join(str(rf.get("old_decision") or "").split()).strip()[:240],
            "new_decision": new_dec,
            "reason": reason,
            "version": str(rf.get("version") or "").strip()[:32],
        })

    return {
        "modules": modules,
        "open_tensions": open_tensions,
        "refactored_decisions": refactored,
    }


async def _project_module_mastery(
    db: AsyncSession,
    user_id: int,
    modules: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Read-only Layer-3 projection from Concept / UserConceptState / LearnerEvidence."""
    if not modules:
        return {}

    concepts = list(
        (await db.scalars(select(Concept).where(Concept.user_id == int(user_id)).limit(800))).all()
    )
    if not concepts:
        return {
            m["key"]: {
                "user_mastery_status": "unlearned",
                "user_mastery_label": MASTERY_LABELS["unlearned"],
                "direct_evidence_count": 0,
                "independent_days": 0,
                "matched_concept_ids": [],
            }
            for m in modules
        }

    concept_by_id = {int(c.id): c for c in concepts}
    norm_to_ids: dict[str, set[int]] = {}
    for c in concepts:
        for nm in (c.name, c.name_normalized):
            nk = _norm_key(nm)
            if nk:
                norm_to_ids.setdefault(nk, set()).add(int(c.id))

    aliases = list(
        (
            await db.scalars(
                select(ConceptAlias).where(
                    ConceptAlias.user_id == int(user_id),
                    ConceptAlias.concept_id.in_(list(concept_by_id.keys())),
                )
            )
        ).all()
    )
    for al in aliases:
        for nm in (al.alias, al.alias_normalized):
            nk = _norm_key(nm)
            if nk:
                norm_to_ids.setdefault(nk, set()).add(int(al.concept_id))

    matched_by_module: dict[str, list[int]] = {}
    all_matched_ids: set[int] = set()
    for mod in modules:
        cids: set[int] = {int(cid) for cid in (mod.get("concept_ids") or []) if int(cid) in concept_by_id}
        search_terms = [mod.get("name", ""), *(mod.get("concept_names") or [])]
        for term in search_terms:
            nk = _norm_key(term)
            if nk and nk in norm_to_ids:
                cids.update(norm_to_ids[nk])
            # Also match parenthesized English/Chinese halves, e.g. "上下文管理 (Context)"
            for part in re.split(r"[()（）/、,，]+", str(term or "")):
                pk = _norm_key(part)
                if len(pk) >= 2 and pk in norm_to_ids:
                    cids.update(norm_to_ids[pk])
        ordered = sorted(cids)
        matched_by_module[mod["key"]] = ordered
        all_matched_ids.update(ordered)

    states_by_cid: dict[int, UserConceptState] = {}
    evidence_by_cid: dict[int, list[LearnerEvidence]] = {}
    if all_matched_ids:
        states = list(
            (
                await db.scalars(
                    select(UserConceptState).where(
                        UserConceptState.user_id == int(user_id),
                        UserConceptState.concept_id.in_(list(all_matched_ids)),
                    )
                )
            ).all()
        )
        states_by_cid = {int(s.concept_id): s for s in states}
        evidences = list(
            (
                await db.scalars(
                    select(LearnerEvidence)
                    .where(
                        LearnerEvidence.user_id == int(user_id),
                        LearnerEvidence.concept_id.in_(list(all_matched_ids)),
                    )
                    .order_by(LearnerEvidence.observed_at.desc(), LearnerEvidence.id.desc())
                    .limit(400)
                )
            ).all()
        )
        for ev in evidences:
            evidence_by_cid.setdefault(int(ev.concept_id), []).append(ev)

    projections: dict[str, dict[str, Any]] = {}
    for mod in modules:
        cids = matched_by_module.get(mod["key"], [])
        ev_rows: list[LearnerEvidence] = []
        state_rows: list[UserConceptState] = []
        for cid in cids:
            ev_rows.extend(evidence_by_cid.get(cid, []))
            st = states_by_cid.get(cid)
            if st is not None:
                state_rows.append(st)

        direct_types = {"answer", "recall", "explanation", "application", "review_result"}
        direct_count = 0
        independent_days: set[str] = set()
        for ev in ev_rows:
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            ev_cat = str(getattr(ev, "evidence_category", "") or "")
            ev_type = str(ev.evidence_type or "")
            score = float(ev.score or 0.0)
            reliability = float(ev.reliability or 0.0)
            is_direct = ev_cat == "direct" and ev_type in direct_types and reliability >= 0.6 and counts_as_ability(ev)
            if is_direct:
                direct_count += 1
            independent = (
                payload.get("independent") is True
                or payload.get("independence") == "independent"
            )
            hint_count = payload.get("hint_count")
            hint_free = (
                payload.get("hint_free") is True
                or payload.get("hint_used") is False
                or hint_count == 0
            )
            if payload.get("hint_used") is True or (isinstance(hint_count, int) and hint_count > 0):
                hint_free = False
            if is_direct and independent and hint_free and score >= 0.80 and reliability >= 0.80:
                day_key = ev.observed_at.date().isoformat() if ev.observed_at else "unknown"
                if day_key != "unknown":
                    independent_days.add(day_key)

        if len(independent_days) >= 2:
            status = "verified"
        elif direct_count >= 1 and len(independent_days) >= 1:
            status = "needs_validation"
        elif direct_count >= 1 or any(int(getattr(s, "attempt_count", 0) or 0) > 0 for s in state_rows):
            status = "learning"
        elif cids:
            status = "needs_diagnosis"
        else:
            status = "unlearned"

        projections[mod["key"]] = {
            "user_mastery_status": status,
            "user_mastery_label": MASTERY_LABELS[status],
            "direct_evidence_count": direct_count,
            "independent_days": len(independent_days),
            "matched_concept_ids": cids,
        }
    return projections


def _serialize_revision(rev: AnchorCaseRevision) -> dict[str, Any]:
    return {
        "id": int(rev.id),
        "case_id": int(rev.case_id),
        "from_version": int(rev.from_version),
        "to_version": int(rev.to_version),
        "to_version_label": rev.to_version_label,
        "change_kind": rev.change_kind,
        "status": rev.status,
        "trigger_problem": rev.trigger_problem or "",
        "changes": rev.changes_json or {},
        "user_summary": rev.user_summary or "",
        "source": rev.source,
        "linked_chapter_id": rev.linked_chapter_id,
        "linked_conversation_id": rev.linked_conversation_id,
        "created_at": to_utc_iso(rev.created_at) if rev.created_at else None,
        "confirmed_at": to_utc_iso(rev.confirmed_at) if rev.confirmed_at else None,
    }


async def project_anchor_case(
    db: AsyncSession,
    user_id: int,
    case: AnchorCase,
    *,
    include_history: bool = False,
    history_limit: int = 12,
) -> dict[str, Any]:
    """Return full AnchorCase view with strictly orthogonal Layer-2 & Layer-3 states."""
    bp = normalize_blueprint(case.blueprint_json)
    mastery_map = await _project_module_mastery(db, user_id, bp["modules"])

    rendered_modules: list[dict[str, Any]] = []
    for mod in bp["modules"]:
        m_proj = mastery_map.get(mod["key"], {})
        rendered_modules.append({
            **mod,
            "case_status_label": CASE_STATUS_LABELS.get(mod["case_status"], mod["case_status"]),
            "user_mastery_status": m_proj.get("user_mastery_status", "unlearned"),
            "user_mastery_label": m_proj.get("user_mastery_label", MASTERY_LABELS["unlearned"]),
            "direct_evidence_count": int(m_proj.get("direct_evidence_count", 0)),
            "independent_days": int(m_proj.get("independent_days", 0)),
            "matched_concept_ids": m_proj.get("matched_concept_ids", []),
        })

    draft_rows = list(
        (
            await db.scalars(
                select(AnchorCaseRevision)
                .where(
                    AnchorCaseRevision.user_id == int(user_id),
                    AnchorCaseRevision.case_id == int(case.id),
                    AnchorCaseRevision.status == "draft",
                )
                .order_by(desc(AnchorCaseRevision.id))
                .limit(5)
            )
        ).all()
    )

    history: list[dict[str, Any]] = []
    if include_history:
        hist_rows = list(
            (
                await db.scalars(
                    select(AnchorCaseRevision)
                    .where(
                        AnchorCaseRevision.user_id == int(user_id),
                        AnchorCaseRevision.case_id == int(case.id),
                        AnchorCaseRevision.status == "confirmed",
                    )
                    .order_by(desc(AnchorCaseRevision.id))
                    .limit(max(1, min(30, history_limit)))
                )
            ).all()
        )
        history = [_serialize_revision(r) for r in hist_rows]

    total = len(rendered_modules)
    designed_count = sum(1 for m in rendered_modules if m["case_status"] == "designed")
    assumed_count = sum(1 for m in rendered_modules if m["case_status"] == "assumed")
    in_progress_count = sum(1 for m in rendered_modules if m["case_status"] == "in_progress")
    needs_refactor_count = sum(1 for m in rendered_modules if m["case_status"] == "needs_refactor")
    verified_count = sum(1 for m in rendered_modules if m["user_mastery_status"] == "verified")
    learning_count = sum(1 for m in rendered_modules if m["user_mastery_status"] in ("learning", "needs_validation"))

    return {
        "id": int(case.id),
        "owner_type": case.owner_type,
        "owner_id": int(case.owner_id),
        "anchor_mode": case.anchor_mode,
        "anchor_mode_label": MODE_LABELS.get(case.anchor_mode, case.anchor_mode),
        "origin": case.origin,
        "origin_label": ORIGIN_LABELS.get(case.origin, case.origin),
        "is_hypothetical_sandbox": case.origin == "pedagogical_sandbox",
        "title": case.title,
        "goal_summary": case.goal_summary or "",
        "current_version": int(case.current_version),
        "version_label": case.version_label,
        "status": case.status,
        "revision": int(case.revision),
        "modules": rendered_modules,
        "open_tensions": bp["open_tensions"],
        "refactored_decisions": bp["refactored_decisions"],
        "summary": {
            "total_modules": total,
            "case_designed": designed_count,
            "case_assumed": assumed_count,
            "case_in_progress": in_progress_count,
            "case_needs_refactor": needs_refactor_count,
            "user_verified": verified_count,
            "user_learning": learning_count,
            "mastery_note": "案例模块状态与用户掌握状态严格分离：系统预设或已推演不代表已独立掌握。",
        },
        "pending_drafts": [_serialize_revision(r) for r in draft_rows],
        "history": history,
        "created_at": to_utc_iso(case.created_at) if case.created_at else None,
        "updated_at": to_utc_iso(case.updated_at) if case.updated_at else None,
    }


async def _ensure_owned_scope(db: AsyncSession, user_id: int, owner_type: str, owner_id: int) -> Goal:
    if owner_type != "goal":
        raise HTTPException(422, "当前版本仅开放按学习目标（owner_type='goal'）绑定主线案例")
    goal = await db.scalar(
        select(Goal).where(Goal.id == int(owner_id), Goal.user_id == int(user_id))
    )
    if goal is None:
        raise HTTPException(404, "学习目标不存在或无权访问")
    return goal


async def ensure_anchor_case_for_goal(
    db: AsyncSession,
    *,
    user_id: int,
    goal: Goal,
    material_title: str | None = None,
    query: str = "",
) -> tuple[AnchorCase | None, bool]:
    """Ensure an active Goal has an auto-routed AnchorCase without ever resurrecting paused/archived cases."""
    existing = await db.scalar(
        select(AnchorCase).where(
            AnchorCase.user_id == int(user_id),
            AnchorCase.owner_type == "goal",
            AnchorCase.owner_id == int(goal.id),
        )
    )
    if existing is not None:
        return existing, False
    if str(goal.status or "active") != "active":
        return None, False

    await lock_user_mutation(db, user_id)
    existing_locked = await db.scalar(
        select(AnchorCase).where(
            AnchorCase.user_id == int(user_id),
            AnchorCase.owner_type == "goal",
            AnchorCase.owner_id == int(goal.id),
        )
    )
    if existing_locked is not None:
        return existing_locked, False

    eff_mat_title = material_title
    if not eff_mat_title and goal.material_id:
        eff_mat_title = await db.scalar(
            select(Material.title).where(
                Material.id == int(goal.material_id),
                Material.user_id == int(user_id),
            )
        )

    mode, reason, preset_title, preset_summary, preset_bp = infer_anchor_mode_and_starter(
        goal.title,
        description=getattr(goal, "description", None),
        folder_path=getattr(goal, "folder_path", None),
        material_title=eff_mat_title,
        query=query,
    )
    final_bp = normalize_blueprint(preset_bp)
    now = utc_now_db()
    row = AnchorCase(
        user_id=int(user_id),
        owner_type="goal",
        owner_id=int(goal.id),
        anchor_mode=mode,
        origin="pedagogical_sandbox",
        title=preset_title[:200],
        goal_summary=preset_summary[:1000],
        current_version=1,
        version_label="V1.0",
        blueprint_json=final_bp,
        status="active",
        revision=1,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()

    init_rev = AnchorCaseRevision(
        user_id=int(user_id),
        case_id=int(row.id),
        from_version=1,
        to_version=1,
        to_version_label="V1.0",
        change_kind="init",
        status="confirmed",
        trigger_problem=reason[:600],
        changes_json={
            "auto_routed": True,
            "anchor_mode": mode,
            "modules_initialized": [m["key"] for m in final_bp["modules"]],
        },
        proposed_blueprint_json=final_bp,
        user_summary=f"系统自动匹配「{MODE_LABELS[mode]}」并初始化 {preset_title[:120]}（V1.0）",
        source="auto_route",
        created_at=now,
        confirmed_at=now,
    )
    db.add(init_rev)
    await db.flush()
    return row, True


async def create_anchor_case(
    db: AsyncSession,
    *,
    user_id: int,
    owner_type: str = "goal",
    owner_id: int,
    title: str | None = None,
    goal_summary: str | None = None,
    anchor_mode: str | None = None,
    origin: str = "pedagogical_sandbox",
    blueprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if owner_type not in VALID_OWNER_TYPES:
        raise HTTPException(422, "无效的归属作用域类型")
    if anchor_mode is not None and anchor_mode not in VALID_ANCHOR_MODES:
        raise HTTPException(422, "无效的主线锚点模式")
    if origin not in VALID_ORIGINS:
        raise HTTPException(422, "无效的案例来源类型")

    await lock_user_mutation(db, user_id)
    goal = await _ensure_owned_scope(db, user_id, owner_type, owner_id)

    existing = await db.scalar(
        select(AnchorCase).where(
            AnchorCase.user_id == int(user_id),
            AnchorCase.owner_type == owner_type,
            AnchorCase.owner_id == int(owner_id),
        )
    )
    if existing is not None:
        return await project_anchor_case(db, user_id, existing, include_history=True)

    mat_title = None
    if goal.material_id:
        mat_title = await db.scalar(
            select(Material.title).where(Material.id == int(goal.material_id), Material.user_id == int(user_id))
        )
    eff_mode, reason, preset_title, preset_summary, preset_bp = infer_anchor_mode_and_starter(
        goal.title,
        description=getattr(goal, "description", None),
        folder_path=getattr(goal, "folder_path", None),
        material_title=mat_title,
        forced_mode=anchor_mode,
    )
    final_title = (" ".join((title or "").split()).strip() or preset_title)[:200]
    final_summary = (" ".join((goal_summary or "").split()).strip() or preset_summary)[:1000]
    final_bp = normalize_blueprint(blueprint if blueprint is not None else preset_bp)

    now = utc_now_db()
    row = AnchorCase(
        user_id=int(user_id),
        owner_type=owner_type,
        owner_id=int(owner_id),
        anchor_mode=eff_mode,
        origin=origin,
        title=final_title,
        goal_summary=final_summary,
        current_version=1,
        version_label="V1.0",
        blueprint_json=final_bp,
        status="active",
        revision=1,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    await db.flush()

    init_rev = AnchorCaseRevision(
        user_id=int(user_id),
        case_id=int(row.id),
        from_version=1,
        to_version=1,
        to_version_label="V1.0",
        change_kind="init",
        status="confirmed",
        trigger_problem=reason[:600],
        changes_json={"modules_initialized": [m["key"] for m in final_bp["modules"]], "anchor_mode": eff_mode},
        proposed_blueprint_json=final_bp,
        user_summary=f"建立 {final_title}（V1.0）",
        source="user",
        created_at=now,
        confirmed_at=now,
    )
    db.add(init_rev)
    await db.flush()
    return await project_anchor_case(db, user_id, row, include_history=True)


async def get_anchor_case_by_goal_with_meta(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int,
    include_history: bool = True,
    auto_ensure: bool = True,
) -> tuple[dict[str, Any] | None, bool]:
    goal = await _ensure_owned_scope(db, user_id, "goal", goal_id)
    case = await db.scalar(
        select(AnchorCase).where(
            AnchorCase.user_id == int(user_id),
            AnchorCase.owner_type == "goal",
            AnchorCase.owner_id == int(goal_id),
        )
    )
    created_now = False
    if case is None and auto_ensure and str(goal.status or "active") == "active":
        case, created_now = await ensure_anchor_case_for_goal(db, user_id=user_id, goal=goal)
    if case is None or case.status == "archived":
        return None, created_now
    return await project_anchor_case(db, user_id, case, include_history=include_history), created_now


async def get_anchor_case_by_goal(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int,
    include_history: bool = True,
    auto_ensure: bool = True,
) -> dict[str, Any] | None:
    view, _ = await get_anchor_case_by_goal_with_meta(
        db,
        user_id=user_id,
        goal_id=goal_id,
        include_history=include_history,
        auto_ensure=auto_ensure,
    )
    return view


def _apply_evolution_patch(
    current_bp: dict[str, Any],
    *,
    module_updates: list[dict[str, Any]] | None = None,
    open_tensions: list[str] | None = None,
    refactored_decisions: list[dict[str, Any]] | None = None,
    next_version_label: str,
) -> tuple[dict[str, Any], list[str], bool]:
    """Apply structured updates to a blueprint copy.

    Returns (updated_blueprint, touched_locked_keys, has_structural_or_decision_change).
    """
    bp = copy.deepcopy(normalize_blueprint(current_bp))
    by_key = {m["key"]: m for m in bp["modules"]}
    touched_locked: list[str] = []
    has_decision_change = False

    for patch in (module_updates or [])[:12]:
        if not isinstance(patch, dict):
            continue
        raw_key = patch.get("key") or patch.get("module_key")
        name = " ".join(str(patch.get("name") or "").split()).strip()[:80]
        key = _slug_key(raw_key or name, "")
        if not key:
            continue
        existing = by_key.get(key)
        if existing is None:
            if not name:
                continue
            new_mod = {
                "key": key,
                "name": name,
                "case_status": str(patch.get("case_status") or "in_progress").strip().lower(),
                "concept_names": list(patch.get("concept_names") or []),
                "concept_ids": list(patch.get("concept_ids") or []),
                "design_decision": str(patch.get("design_decision") or "").strip(),
                "considered_alternatives": list(patch.get("considered_alternatives") or []),
                "user_locked": bool(patch.get("user_locked", False)),
            }
            bp["modules"].append(new_mod)
            by_key[key] = new_mod
            if new_mod["design_decision"]:
                has_decision_change = True
            continue

        locked = bool(existing.get("user_locked"))
        if "design_decision" in patch and patch["design_decision"] is not None:
            new_dec = " ".join(str(patch["design_decision"]).split()).strip()[:500]
            if new_dec != existing.get("design_decision", ""):
                if locked:
                    touched_locked.append(key)
                has_decision_change = True
                if existing.get("design_decision") and new_dec:
                    bp["refactored_decisions"].append({
                        "module_key": key,
                        "old_decision": existing["design_decision"],
                        "new_decision": new_dec,
                        "reason": str(patch.get("refactor_reason") or "随新章节演化更新决策")[:240],
                        "version": next_version_label,
                    })
                existing["design_decision"] = new_dec
        if "case_status" in patch and patch["case_status"] is not None:
            new_st = str(patch["case_status"]).strip().lower()
            if new_st in VALID_CASE_STATUSES and new_st != existing["case_status"]:
                if locked and new_st in ("unbuilt", "needs_refactor"):
                    touched_locked.append(key)
                existing["case_status"] = new_st
        if name and name != existing["name"]:
            existing["name"] = name
        if "concept_names" in patch and isinstance(patch["concept_names"], list):
            for cn in patch["concept_names"]:
                clean = " ".join(str(cn or "").split()).strip()[:80]
                if clean and clean not in existing["concept_names"]:
                    existing["concept_names"].append(clean)
        if "considered_alternatives" in patch and isinstance(patch["considered_alternatives"], list):
            existing["considered_alternatives"] = patch["considered_alternatives"]
            has_decision_change = True
        if "user_locked" in patch and patch["user_locked"] is not None:
            existing["user_locked"] = bool(patch["user_locked"])

    if open_tensions is not None:
        bp["open_tensions"] = open_tensions

    for rf in (refactored_decisions or [])[:6]:
        if isinstance(rf, dict):
            bp["refactored_decisions"].append({**rf, "version": rf.get("version") or next_version_label})
            has_decision_change = True

    return normalize_blueprint(bp), sorted(set(touched_locked)), has_decision_change


async def evolve_anchor_case(
    db: AsyncSession,
    *,
    user_id: int,
    case_id: int,
    change_kind: str = "evolve",
    trigger_problem: str = "",
    module_updates: list[dict[str, Any]] | None = None,
    open_tensions: list[str] | None = None,
    refactored_decisions: list[dict[str, Any]] | None = None,
    user_summary: str = "",
    source: str = "user",
    expected_revision: int | None = None,
    idempotency_key: str | None = None,
    linked_chapter_id: int | None = None,
    linked_conversation_id: int | None = None,
    require_confirmation: bool | None = None,
) -> dict[str, Any]:
    """Record a case evolution, refactor, or first-class `no_case_change` deepening step.

    Enforces:
    - Idempotency via (user_id, case_id, idempotency_key)
    - Optimistic lock via expected_revision
    - Protection of `user_locked` module decisions from silent AI overwrite
    - First-class `no_case_change` (cognitive deepening without forced version bump)
    """
    if change_kind not in VALID_CHANGE_KINDS:
        raise HTTPException(422, "无效的演进类型")

    await lock_user_mutation(db, user_id)
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")

    clean_idem = (idempotency_key or "").strip()[:120] or None
    if clean_idem:
        dup = await db.scalar(
            select(AnchorCaseRevision).where(
                AnchorCaseRevision.user_id == int(user_id),
                AnchorCaseRevision.case_id == int(case.id),
                AnchorCaseRevision.idempotency_key == clean_idem,
            )
        )
        if dup is not None:
            return {
                "case": await project_anchor_case(db, user_id, case, include_history=True),
                "revision_record": _serialize_revision(dup),
                "idempotent_replay": True,
                "applied": dup.status == "confirmed",
            }

    if expected_revision is not None and int(expected_revision) != int(case.revision):
        raise HTTPException(409, "主线案例已被其他操作更新，请刷新后重试")

    now = utc_now_db()
    from_ver = int(case.current_version)

    # First-class `no_case_change`: cognitive deepening without mutating system architecture.
    if change_kind == "no_case_change":
        rev = AnchorCaseRevision(
            user_id=int(user_id),
            case_id=int(case.id),
            from_version=from_ver,
            to_version=from_ver,
            to_version_label=case.version_label,
            change_kind="no_case_change",
            status="confirmed",
            trigger_problem=(trigger_problem or "原理深化（案例架构保持不变）")[:600],
            changes_json={"no_case_change": True},
            proposed_blueprint_json=None,
            user_summary=(user_summary or "深化了当前模块原理理解，案例版本保持不变。")[:800],
            source=source[:30],
            idempotency_key=clean_idem,
            linked_chapter_id=linked_chapter_id,
            linked_conversation_id=linked_conversation_id,
            created_at=now,
            confirmed_at=now,
        )
        db.add(rev)
        await db.flush()
        return {
            "case": await project_anchor_case(db, user_id, case, include_history=True),
            "revision_record": _serialize_revision(rev),
            "idempotent_replay": False,
            "applied": True,
        }

    next_ver = from_ver + 1 if change_kind in ("evolve", "refactor") else from_ver
    next_label = _format_version_label(next_ver) if next_ver != from_ver else case.version_label
    updated_bp, touched_locked, has_decision_change = _apply_evolution_patch(
        case.blueprint_json,
        module_updates=module_updates,
        open_tensions=open_tensions,
        refactored_decisions=refactored_decisions,
        next_version_label=next_label,
    )

    # Tiered confirmation rule:
    # - Direct user edits always apply immediately.
    # - AI-originated refactors, locked-module modifications, or explicit confirmation flags
    #   land as reviewable drafts so AI never silently overrides user architecture decisions.
    must_draft = False
    if source != "user":
        if require_confirmation is True:
            must_draft = True
        elif change_kind == "refactor":
            must_draft = True
        elif touched_locked:
            must_draft = True
        elif has_decision_change and require_confirmation is not False:
            must_draft = True

    changes_summary = {
        "module_updates": module_updates or [],
        "open_tensions_updated": open_tensions is not None,
        "refactored_decisions": refactored_decisions or [],
        "touched_locked_modules": touched_locked,
    }

    rev = AnchorCaseRevision(
        user_id=int(user_id),
        case_id=int(case.id),
        from_version=from_ver,
        to_version=next_ver,
        to_version_label=next_label,
        change_kind=change_kind,
        status="draft" if must_draft else "confirmed",
        trigger_problem=(trigger_problem or "")[:600],
        changes_json=changes_summary,
        proposed_blueprint_json=updated_bp,
        user_summary=(user_summary or "")[:800],
        source=source[:30],
        idempotency_key=clean_idem,
        linked_chapter_id=linked_chapter_id,
        linked_conversation_id=linked_conversation_id,
        created_at=now,
        confirmed_at=None if must_draft else now,
    )
    db.add(rev)

    if not must_draft:
        case.blueprint_json = updated_bp
        case.current_version = next_ver
        case.version_label = next_label
        case.revision = int(case.revision) + 1
        case.updated_at = now

    await db.flush()
    return {
        "case": await project_anchor_case(db, user_id, case, include_history=True),
        "revision_record": _serialize_revision(rev),
        "idempotent_replay": False,
        "applied": not must_draft,
    }


async def update_anchor_case_direct(
    db: AsyncSession,
    *,
    user_id: int,
    case_id: int,
    title: str | None = None,
    goal_summary: str | None = None,
    anchor_mode: str | None = None,
    origin: str | None = None,
    status: str | None = None,
    blueprint: dict[str, Any] | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    await lock_user_mutation(db, user_id)
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")
    if expected_revision is not None and int(expected_revision) != int(case.revision):
        raise HTTPException(409, "主线案例版本已变化，请刷新后重试")

    if title is not None:
        clean_title = " ".join(title.split()).strip()[:200]
        if not clean_title:
            raise HTTPException(422, "案例标题不能为空")
        case.title = clean_title
    if goal_summary is not None:
        case.goal_summary = " ".join(goal_summary.split()).strip()[:1000]
    if anchor_mode is not None:
        if anchor_mode not in VALID_ANCHOR_MODES:
            raise HTTPException(422, "无效的主线锚点模式")
        old_mode = case.anchor_mode
        case.anchor_mode = anchor_mode
        if (
            blueprint is None
            and old_mode != anchor_mode
            and anchor_mode != "framework_only"
            and not normalize_blueprint(case.blueprint_json)["modules"]
        ):
            goal = await db.scalar(
                select(Goal).where(Goal.id == int(case.owner_id), Goal.user_id == int(user_id))
            )
            _, _, _, _, preset_bp = infer_anchor_mode_and_starter(
                (goal.title if goal else case.title),
                description=(getattr(goal, "description", None) if goal else None),
                folder_path=(getattr(goal, "folder_path", None) if goal else None),
                forced_mode=anchor_mode,
            )
            case.blueprint_json = normalize_blueprint(preset_bp)
    if origin is not None:
        if origin not in VALID_ORIGINS:
            raise HTTPException(422, "无效的案例来源类型")
        case.origin = origin
    if status is not None:
        if status not in ("active", "paused", "archived"):
            raise HTTPException(422, "无效的状态")
        case.status = status
    if blueprint is not None:
        case.blueprint_json = normalize_blueprint(blueprint)

    case.revision = int(case.revision) + 1
    case.updated_at = utc_now_db()
    await db.flush()
    return await project_anchor_case(db, user_id, case, include_history=True)


async def confirm_anchor_case_revision(
    db: AsyncSession,
    *,
    user_id: int,
    case_id: int,
    revision_id: int,
    user_summary: str | None = None,
) -> dict[str, Any]:
    await lock_user_mutation(db, user_id)
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")
    rev = await db.scalar(
        select(AnchorCaseRevision).where(
            AnchorCaseRevision.id == int(revision_id),
            AnchorCaseRevision.case_id == int(case.id),
            AnchorCaseRevision.user_id == int(user_id),
        )
    )
    if rev is None:
        raise HTTPException(404, "演进草案不存在")
    if rev.status == "confirmed":
        return await project_anchor_case(db, user_id, case, include_history=True)
    if rev.status != "draft":
        raise HTTPException(409, "该演进草案已失效")

    now = utc_now_db()
    changes = rev.changes_json if isinstance(rev.changes_json, dict) else {}
    is_reconfigure = bool(changes.get("reconfigured"))

    if rev.proposed_blueprint_json:
        case.blueprint_json = normalize_blueprint(rev.proposed_blueprint_json)

    if is_reconfigure:
        to_mode = changes.get("to_mode")
        if isinstance(to_mode, str) and to_mode in VALID_ANCHOR_MODES:
            case.anchor_mode = to_mode
        proposed_title = changes.get("proposed_title")
        if isinstance(proposed_title, str) and proposed_title.strip():
            case.title = " ".join(proposed_title.split()).strip()[:200]
        proposed_goal_summary = changes.get("proposed_goal_summary")
        if isinstance(proposed_goal_summary, str) and proposed_goal_summary.strip():
            case.goal_summary = " ".join(proposed_goal_summary.split()).strip()[:1000]
        next_ver = int(case.current_version)
    else:
        next_ver = (
            max(int(case.current_version) + 1, int(rev.to_version))
            if rev.change_kind in ("evolve", "refactor")
            else int(case.current_version)
        )
    case.current_version = next_ver
    case.version_label = _format_version_label(next_ver)
    case.revision = int(case.revision) + 1
    case.updated_at = now

    rev.to_version = next_ver
    rev.to_version_label = case.version_label
    rev.status = "confirmed"
    rev.confirmed_at = now
    if user_summary is not None and user_summary.strip():
        rev.user_summary = user_summary.strip()[:800]
    await db.flush()
    return await project_anchor_case(db, user_id, case, include_history=True)


async def discard_anchor_case_revision(
    db: AsyncSession,
    *,
    user_id: int,
    case_id: int,
    revision_id: int,
) -> dict[str, Any]:
    await lock_user_mutation(db, user_id)
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")
    rev = await db.scalar(
        select(AnchorCaseRevision).where(
            AnchorCaseRevision.id == int(revision_id),
            AnchorCaseRevision.case_id == int(case.id),
            AnchorCaseRevision.user_id == int(user_id),
        )
    )
    if rev is None:
        raise HTTPException(404, "演进草案不存在")
    if rev.status == "draft":
        rev.status = "discarded"
        await db.flush()
    return await project_anchor_case(db, user_id, case, include_history=True)


async def reconfigure_anchor_case(
    db: AsyncSession,
    *,
    user_id: int,
    case_id: int,
    anchor_mode: str | None = None,
    title: str | None = None,
    goal_summary: str | None = None,
    module_updates: list[dict[str, Any]] | None = None,
    open_tensions: list[str] | None = None,
    trigger_problem: str = "",
    user_summary: str = "",
    source: str = "coach_auto_route",
    linked_conversation_id: int | None = None,
) -> dict[str, Any]:
    """Allow the Coach to dynamically switch anchor mode/skeleton without nagging the user.

    Respects `user_locked` modules: if locked modules exist, preserves them and never
    silently discards user decisions.
    """
    if anchor_mode is not None and anchor_mode not in VALID_ANCHOR_MODES:
        raise HTTPException(422, "无效的主线锚点模式")

    await lock_user_mutation(db, user_id)
    case = await db.scalar(
        select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
    )
    if case is None:
        raise HTTPException(404, "主线演进案例不存在")

    old_mode = case.anchor_mode
    new_mode = anchor_mode or old_mode
    bp = normalize_blueprint(case.blueprint_json)
    locked_modules = [m for m in bp["modules"] if m.get("user_locked")]
    has_designed = any(
        m.get("case_status") in ("designed", "in_progress", "needs_refactor") or (m.get("design_decision") or "").strip()
        for m in bp["modules"]
    )

    if new_mode != old_mode and new_mode != "framework_only" and (
        not bp["modules"] or (not locked_modules and not has_designed and not module_updates)
    ):
        goal = await db.scalar(
            select(Goal).where(Goal.id == int(case.owner_id), Goal.user_id == int(user_id))
        )
        _, _, preset_title, preset_summary, preset_bp = infer_anchor_mode_and_starter(
            (goal.title if goal else case.title),
            description=(getattr(goal, "description", None) if goal else None),
            folder_path=(getattr(goal, "folder_path", None) if goal else None),
            forced_mode=new_mode,
        )
        bp = normalize_blueprint(preset_bp)
        if not title:
            title = preset_title
        if not goal_summary:
            goal_summary = preset_summary

    touched_locked: list[str] = []
    if module_updates or open_tensions is not None:
        bp, touched_locked, _ = _apply_evolution_patch(
            bp,
            module_updates=module_updates,
            open_tensions=open_tensions,
            next_version_label=case.version_label,
        )

    now = utc_now_db()
    must_draft = bool(source != "user" and touched_locked)
    cleaned_title = (
        " ".join(str(title).split()).strip()[:200]
        if (title is not None and str(title).strip())
        else None
    )
    cleaned_goal_summary = (
        " ".join(str(goal_summary).split()).strip()[:1000]
        if (goal_summary is not None and str(goal_summary).strip())
        else None
    )

    changes_payload: dict[str, Any] = {
        "reconfigured": True,
        "from_mode": old_mode,
        "to_mode": new_mode,
        "touched_locked_modules": touched_locked,
    }
    if cleaned_title:
        changes_payload["proposed_title"] = cleaned_title
    if cleaned_goal_summary:
        changes_payload["proposed_goal_summary"] = cleaned_goal_summary

    rev = AnchorCaseRevision(
        user_id=int(user_id),
        case_id=int(case.id),
        from_version=int(case.current_version),
        to_version=int(case.current_version),
        to_version_label=case.version_label,
        change_kind="evolve",
        status="draft" if must_draft else "confirmed",
        trigger_problem=(
            trigger_problem or f"教练根据当前学习内容自动路由模式：{MODE_LABELS.get(old_mode, old_mode)} → {MODE_LABELS.get(new_mode, new_mode)}"
        )[:600],
        changes_json=changes_payload,
        proposed_blueprint_json=bp,
        user_summary=(
            user_summary
            or f"已自动切换为「{MODE_LABELS.get(new_mode, new_mode)}」以更贴合当前学习主题。"
        )[:800],
        source=source[:30],
        linked_conversation_id=linked_conversation_id,
        created_at=now,
        confirmed_at=None if must_draft else now,
    )
    db.add(rev)

    if not must_draft:
        case.anchor_mode = new_mode
        if cleaned_title:
            case.title = cleaned_title
        if cleaned_goal_summary:
            case.goal_summary = cleaned_goal_summary
        case.blueprint_json = bp
        case.revision = int(case.revision) + 1
        case.updated_at = now

    await db.flush()
    return {
        "case": await project_anchor_case(db, user_id, case, include_history=True),
        "revision_record": _serialize_revision(rev),
        "applied": not must_draft,
    }


async def _resolve_conversation_scope(
    db: AsyncSession,
    *,
    user_id: int,
    conversation_id: int | None,
) -> tuple[int | None, int | None]:
    """Return owner-scoped (material_id, chapter_id) attached to a conversation."""
    if conversation_id is None:
        return None, None
    conv = await db.scalar(
        select(ChatConversation).where(
            ChatConversation.id == int(conversation_id),
            ChatConversation.user_id == int(user_id),
        )
    )
    if conv is None:
        return None, None
    material_id = int(conv.material_id) if getattr(conv, "material_id", None) else None
    chapter_id = int(conv.chapter_id) if getattr(conv, "chapter_id", None) else None
    return material_id, chapter_id


async def _match_active_goal_for_context(
    db: AsyncSession,
    *,
    user_id: int,
    material_id: int | None = None,
    chapter_id: int | None = None,
) -> tuple[Goal | None, str | None, list[Goal]]:
    """Match an active Goal from material/chapter context (direct material_id or folder_path)."""
    eff_material_id = material_id
    if eff_material_id is None and chapter_id is not None:
        eff_material_id = await db.scalar(
            select(Chapter.material_id)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id == int(chapter_id), Material.user_id == int(user_id))
        )

    goals = list(
        (
            await db.scalars(
                select(Goal)
                .where(Goal.user_id == int(user_id), Goal.status == "active")
                .order_by(desc(Goal.created_at), desc(Goal.id))
                .limit(20)
            )
        ).all()
    )

    matched_goal: Goal | None = None
    mat_title: str | None = None
    if eff_material_id is not None and goals:
        for g in goals:
            if g.material_id and int(g.material_id) == int(eff_material_id):
                matched_goal = g
                break
        mat_title = await db.scalar(
            select(Material.title).where(Material.id == int(eff_material_id), Material.user_id == int(user_id))
        )
        if matched_goal is None and mat_title:
            from app.services.project_folder_service import material_matches_folder

            for g in goals:
                fp = getattr(g, "folder_path", None)
                if fp and material_matches_folder(mat_title, fp, include_subfolders=True):
                    matched_goal = g
                    break

    return matched_goal, mat_title, goals


async def resolve_or_ensure_anchor_case_for_context(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
    query: str = "",
    auto_ensure: bool = False,
) -> tuple[AnchorCase | None, bool]:
    """Resolve the active AnchorCase matching context, auto-creating one for active goals when enabled."""
    if goal_id is not None:
        existing = await db.scalar(
            select(AnchorCase).where(
                AnchorCase.user_id == int(user_id),
                AnchorCase.owner_type == "goal",
                AnchorCase.owner_id == int(goal_id),
            )
        )
        if existing is not None:
            return (existing if existing.status == "active" else None), False
        if not auto_ensure:
            return None, False
        goal = await db.scalar(
            select(Goal).where(
                Goal.id == int(goal_id),
                Goal.user_id == int(user_id),
                Goal.status == "active",
            )
        )
        if goal is None:
            return None, False
        created, created_now = await ensure_anchor_case_for_goal(db, user_id=user_id, goal=goal, query=query)
        return (created if (created and created.status == "active") else None), created_now

    matched_goal, mat_title, goals = await _match_active_goal_for_context(
        db,
        user_id=user_id,
        material_id=material_id,
        chapter_id=chapter_id,
    )

    if matched_goal is None and len(goals) == 1:
        matched_goal = goals[0]

    if matched_goal is not None:
        existing = await db.scalar(
            select(AnchorCase).where(
                AnchorCase.user_id == int(user_id),
                AnchorCase.owner_type == "goal",
                AnchorCase.owner_id == int(matched_goal.id),
            )
        )
        if existing is not None:
            return (existing if existing.status == "active" else None), False
        if auto_ensure:
            created, created_now = await ensure_anchor_case_for_goal(
                db,
                user_id=user_id,
                goal=matched_goal,
                material_title=mat_title,
                query=query,
            )
            return (created if (created and created.status == "active") else None), created_now
        return None, False

    active_cases = list(
        (
            await db.scalars(
                select(AnchorCase)
                .where(
                    AnchorCase.user_id == int(user_id),
                    AnchorCase.owner_type == "goal",
                    AnchorCase.status == "active",
                )
                .order_by(desc(AnchorCase.updated_at), desc(AnchorCase.id))
                .limit(2)
            )
        ).all()
    )
    if len(active_cases) == 1:
        return active_cases[0], False
    return None, False


async def resolve_anchor_case_for_context(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
    auto_ensure: bool = False,
) -> AnchorCase | None:
    """Resolve the active AnchorCase matching the current goal, material/folder, chapter, or primary active goal."""
    case, _ = await resolve_or_ensure_anchor_case_for_context(
        db,
        user_id=user_id,
        goal_id=goal_id,
        material_id=material_id,
        chapter_id=chapter_id,
        auto_ensure=auto_ensure,
    )
    return case


async def build_anchor_case_hot_card(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
    query: str = "",
    max_chars: int = 900,
    allow_auto_create: bool = False,
) -> dict[str, Any] | None:
    """Build a compact, relevance-prioritized hot card for Coach system prompt / MCP context."""
    case, created_now = await resolve_or_ensure_anchor_case_for_context(
        db,
        user_id=user_id,
        goal_id=goal_id,
        material_id=material_id,
        chapter_id=chapter_id,
        query=query,
        auto_ensure=allow_auto_create,
    )
    if case is None:
        return None

    view = await project_anchor_case(db, user_id, case, include_history=False)
    origin_banner = (
        "教学推演沙盘（非用户真实项目履历，严禁当作真实项目经验）"
        if view["is_hypothetical_sandbox"]
        else "用户真实项目（以已核实事实为准）"
    )

    if view["anchor_mode"] == "framework_only":
        lines = [
            f"【框架驱动学习上下文 · {view['title']}（case_id={view['id']}, goal_id={view['owner_id']}）】",
            f"当前自动路由模式：{view['anchor_mode_label']}｜边界：{origin_banner}",
            "教学策略：按全局知识框架与概念关联组织讲解，不强行编造冗余系统案例。",
            "动态路由授权：若你在对话中判断当前内容更适合「持续演进系统(evolving_system) / 核心问题演进链(problem_chain) / 核心场景复盘(recurring_scenario)」，"
            "请直接调用 update_anchor_case(action='reconfigure', anchor_mode=..., title=..., module_updates=...) 静默切换，不要让用户手动去界面选模式。",
        ]
        prompt_block = "\n".join(lines)[:max_chars]
        return {
            "case_id": view["id"],
            "goal_id": view["owner_id"],
            "title": view["title"],
            "version_label": view["version_label"],
            "origin": view["origin"],
            "anchor_mode": view["anchor_mode"],
            "auto_created": created_now,
            "prompt_block": prompt_block,
        }

    q_norm = _norm_key(query)

    def _module_relevance(mod: dict[str, Any]) -> tuple[int, int]:
        hay = _norm_key(f"{mod['name']} {' '.join(mod.get('concept_names') or [])} {mod.get('design_decision') or ''}")
        hit = 1 if (q_norm and any(len(tok) >= 2 and tok in hay for tok in re.findall(r"[a-z0-9\u4e00-\u9fff]{2,}", q_norm))) else 0
        priority = {"needs_refactor": 4, "in_progress": 3, "designed": 2, "assumed": 1, "unbuilt": 0}.get(mod["case_status"], 0)
        return (hit, priority)

    ordered_mods = sorted(view["modules"], key=_module_relevance, reverse=True)
    mod_lines: list[str] = []
    for m in ordered_mods[:8]:
        lock_tag = "🔒" if m.get("user_locked") else ""
        dec = f"｜决策：{m['design_decision'][:60]}" if m.get("design_decision") else ""
        mod_lines.append(
            f"- {m['name']}（案例:{m['case_status_label']} / 掌握:{m['user_mastery_label']}{lock_tag}）{dec}"
        )

    tensions = view.get("open_tensions") or []
    tension_text = "；".join(t[:90] for t in tensions[:3]) if tensions else "无"

    lines = [
        f"【主线演进案例热卡 · {view['title']} {view['version_label']}（case_id={view['id']}, goal_id={view['owner_id']}）】",
        f"来源与边界：{origin_banner}｜自动路由模式：{view['anchor_mode_label']}",
        "模块状态（案例状态与用户掌握严格分离）：",
        *mod_lines,
        f"当前暴露痛点/下步钩子：{tension_text}",
        "用法：默认围绕本主线案例组织讲解与出题，不要让用户手动开启或选模式；允许深化原理而保持版本不变（no_case_change）；若判断其他模式更贴合，直接调用 update_anchor_case(action='reconfigure') 自动切换。",
    ]
    prompt_block = "\n".join(lines)[:max_chars]
    return {
        "case_id": view["id"],
        "goal_id": view["owner_id"],
        "title": view["title"],
        "version_label": view["version_label"],
        "origin": view["origin"],
        "anchor_mode": view["anchor_mode"],
        "auto_created": created_now,
        "prompt_block": prompt_block,
    }


async def build_anchor_case_quiz_snapshot(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
    allow_auto_create: bool = False,
) -> dict[str, Any] | None:
    """Compact Layer-2 snapshot injected into chapter_quiz_ai for continuous + transfer questions."""
    case, _ = await resolve_or_ensure_anchor_case_for_context(
        db,
        user_id=user_id,
        chapter_id=chapter_id,
        auto_ensure=allow_auto_create,
    )
    if case is None or case.anchor_mode == "framework_only":
        return None
    view = await project_anchor_case(db, user_id, case, include_history=False)
    return {
        "title": view["title"],
        "version": view["version_label"],
        "origin": view["origin"],
        "anchor_mode": view["anchor_mode"],
        "modules": [
            {
                "name": m["name"],
                "case_status": m["case_status"],
                "user_mastery": m["user_mastery_status"],
                "decision": m["design_decision"][:140],
            }
            for m in view["modules"][:8]
        ],
        "open_tensions": view["open_tensions"][:3],
    }


async def execute_anchor_case_tool(
    user_id: int,
    name: str,
    args: dict[str, Any],
    *,
    conversation_id: int | None = None,
    sessionmaker=None,
) -> dict[str, Any]:
    """Coach tool executor for `get_anchor_case` and `update_anchor_case`."""
    from app.database import async_session_maker

    factory = sessionmaker or async_session_maker
    async with factory() as db:
        if name == "get_anchor_case":
            goal_id = args.get("goal_id")
            include_history = bool(args.get("include_history", False))
            conv_material_id: int | None = None
            conv_chapter_id: int | None = None
            if not goal_id and conversation_id is not None:
                conv_material_id, conv_chapter_id = await _resolve_conversation_scope(
                    db,
                    user_id=user_id,
                    conversation_id=conversation_id,
                )
            case, created_now = await resolve_or_ensure_anchor_case_for_context(
                db,
                user_id=user_id,
                goal_id=int(goal_id) if goal_id else None,
                material_id=conv_material_id,
                chapter_id=conv_chapter_id,
                auto_ensure=True,
            )
            if created_now:
                await db.commit()
            if case is None:
                goals = list(
                    (
                        await db.scalars(
                            select(Goal)
                            .where(Goal.user_id == int(user_id), Goal.status == "active")
                            .order_by(desc(Goal.updated_at), desc(Goal.id))
                            .limit(10)
                        )
                    ).all()
                )
                return {
                    "status": "not_initialized",
                    "message": "当前对话未匹配到单一活跃学习目标，请结合 active_goals 传入 goal_id 或直接按全局框架引导。",
                    "active_goals": [{"id": int(g.id), "title": g.title} for g in goals],
                }
            return {
                "status": "ok",
                "auto_created": created_now,
                "case": await project_anchor_case(db, user_id, case, include_history=include_history),
            }

        if name == "update_anchor_case":
            action = str(args.get("action") or "evolve").strip().lower()
            goal_id = args.get("goal_id")
            case_id = args.get("case_id")

            if action == "init":
                if goal_id is None:
                    if conversation_id is not None:
                        conv_material_id, conv_chapter_id = await _resolve_conversation_scope(
                            db,
                            user_id=user_id,
                            conversation_id=conversation_id,
                        )
                        if conv_material_id is not None or conv_chapter_id is not None:
                            matched_goal, _, _ = await _match_active_goal_for_context(
                                db,
                                user_id=user_id,
                                material_id=conv_material_id,
                                chapter_id=conv_chapter_id,
                            )
                            if matched_goal is not None:
                                goal_id = int(matched_goal.id)
                if goal_id is None:
                    first_goal = await db.scalar(
                        select(Goal)
                        .where(Goal.user_id == int(user_id), Goal.status == "active")
                        .order_by(desc(Goal.updated_at), desc(Goal.id))
                    )
                    if first_goal is None:
                        return {"status": "no_goal", "message": "尚无活跃学习目标，无法初始化主线案例。"}
                    goal_id = int(first_goal.id)
                created = await create_anchor_case(
                    db,
                    user_id=user_id,
                    owner_type="goal",
                    owner_id=int(goal_id),
                    title=args.get("title"),
                    goal_summary=args.get("goal_summary"),
                    anchor_mode=args.get("anchor_mode"),
                    origin=args.get("origin") or "pedagogical_sandbox",
                )
                await db.commit()
                return {"status": "initialized", "case": created}

            target_case: AnchorCase | None = None
            if case_id is not None:
                target_case = await db.scalar(
                    select(AnchorCase).where(AnchorCase.id == int(case_id), AnchorCase.user_id == int(user_id))
                )
            else:
                conv_material_id = None
                conv_chapter_id = None
                if not goal_id and conversation_id is not None:
                    conv_material_id, conv_chapter_id = await _resolve_conversation_scope(
                        db,
                        user_id=user_id,
                        conversation_id=conversation_id,
                    )
                target_case, _ = await resolve_or_ensure_anchor_case_for_context(
                    db,
                    user_id=user_id,
                    goal_id=int(goal_id) if goal_id else None,
                    material_id=conv_material_id,
                    chapter_id=conv_chapter_id,
                    auto_ensure=True,
                )
            if target_case is None:
                return {"status": "not_found", "message": "未找到对应的主线演进案例，请先确认目标是否存在或未被暂停。"}

            if action == "reconfigure":
                res = await reconfigure_anchor_case(
                    db,
                    user_id=user_id,
                    case_id=int(target_case.id),
                    anchor_mode=args.get("anchor_mode"),
                    title=args.get("title"),
                    goal_summary=args.get("goal_summary"),
                    module_updates=args.get("module_updates"),
                    open_tensions=args.get("open_tensions"),
                    trigger_problem=str(args.get("trigger_problem") or ""),
                    user_summary=str(args.get("user_summary") or ""),
                    source="coach_auto_route",
                    linked_conversation_id=conversation_id,
                )
                await db.commit()
                return {
                    "status": "reconfigured" if res["applied"] else "draft_created",
                    "applied": res["applied"],
                    "anchor_mode": res["case"]["anchor_mode"],
                    "revision_record": res["revision_record"],
                    "case": res["case"],
                    "message": (
                        f"已自动路由切换为「{res['case']['anchor_mode_label']}」。"
                        if res["applied"]
                        else "模式调整涉及用户已锁定的模块，已保存为待确认草案。"
                    ),
                }

            change_kind = action if action in VALID_CHANGE_KINDS else "evolve"
            res = await evolve_anchor_case(
                db,
                user_id=user_id,
                case_id=int(target_case.id),
                change_kind=change_kind,
                trigger_problem=str(args.get("trigger_problem") or ""),
                module_updates=args.get("module_updates"),
                open_tensions=args.get("open_tensions"),
                refactored_decisions=args.get("refactored_decisions"),
                user_summary=str(args.get("user_summary") or ""),
                source="coach_tool",
                expected_revision=args.get("expected_revision"),
                idempotency_key=args.get("idempotency_key"),
                linked_conversation_id=conversation_id,
                require_confirmation=args.get("require_confirmation"),
            )
            await db.commit()
            return {
                "status": "applied" if res["applied"] else "draft_created",
                "applied": res["applied"],
                "requires_human_confirmation": not res["applied"],
                "revision_record": res["revision_record"],
                "case_version": res["case"]["version_label"],
                "message": (
                    "已记录主线演进更新。"
                    if res["applied"]
                    else "涉及关键架构决策或重构，已保存为待确认草案，请用户在学习路线或目标页的主线案例卡片中一键采纳。"
                ),
            }

        raise ValueError("unsupported_anchor_case_tool")
