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
from app.models.concept import Concept, ConceptAlias
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.material import Chapter, Material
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
    "evolving_system": "演进系统",
    "problem_chain": "母问题推进",
    "recurring_scenario": "持续情境",
    "framework_only": "纯框架导图",
}

ORIGIN_LABELS: dict[str, str] = {
    "pedagogical_sandbox": "教学沙盘",
    "user_real_project": "真实项目",
}

_AGENT_KEYWORDS = ("agent", "智能体", "llm", "大模型", "rag", "ai应用", "ai 应用", "上下文工程")


def _norm_key(text: str | None) -> str:
    cleaned = unicodedata.normalize("NFKC", str(text or "")).strip().casefold()
    return re.sub(r"[\s\W_]+", "", cleaned)


def _slug_key(text: str | None, fallback: str) -> str:
    raw = unicodedata.normalize("NFKC", str(text or "")).strip().casefold()
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", raw).strip("_")[:48]
    return slug or fallback


def _format_version_label(version_num: int) -> str:
    return f"V{max(1, int(version_num))}.0"


def starter_blueprint_for_goal(goal_title: str, folder_path: str | None = None) -> tuple[str, str, dict[str, Any]]:
    """Create a sensible, editable initial blueprint tailored to the goal title/folder."""
    hay = f"{goal_title or ''} {folder_path or ''}".casefold()
    if any(kw in hay for kw in _AGENT_KEYWORDS):
        return (
            "个人 AI Agent 助手",
            f"围绕「{goal_title}」从 0 到 1 持续推演、重构并验真一套个人 AI Agent 架构。",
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

    short_title = (goal_title or "主线演进案例").strip()[:80]
    return (
        f"{short_title} · 主线演进案例",
        f"围绕「{short_title}」建立一套贯穿各章节的核心推演案例，随学习不断演进与重构。",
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
            is_direct = ev_cat == "direct" and ev_type in direct_types and reliability >= 0.6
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


async def create_anchor_case(
    db: AsyncSession,
    *,
    user_id: int,
    owner_type: str = "goal",
    owner_id: int,
    title: str | None = None,
    goal_summary: str | None = None,
    anchor_mode: str = "evolving_system",
    origin: str = "pedagogical_sandbox",
    blueprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if owner_type not in VALID_OWNER_TYPES:
        raise HTTPException(422, "无效的归属作用域类型")
    if anchor_mode not in VALID_ANCHOR_MODES:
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

    preset_title, preset_summary, preset_bp = starter_blueprint_for_goal(
        goal.title, getattr(goal, "folder_path", None)
    )
    final_title = (" ".join((title or "").split()).strip() or preset_title)[:200]
    final_summary = (" ".join((goal_summary or "").split()).strip() or preset_summary)[:1000]
    final_bp = normalize_blueprint(blueprint if blueprint is not None else preset_bp)

    now = utc_now_db()
    row = AnchorCase(
        user_id=int(user_id),
        owner_type=owner_type,
        owner_id=int(owner_id),
        anchor_mode=anchor_mode,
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
        trigger_problem="初始化主线演进案例",
        changes_json={"modules_initialized": [m["key"] for m in final_bp["modules"]]},
        proposed_blueprint_json=final_bp,
        user_summary=f"建立 {final_title}（V1.0）",
        source="user",
        created_at=now,
        confirmed_at=now,
    )
    db.add(init_rev)
    await db.flush()
    return await project_anchor_case(db, user_id, row, include_history=True)


async def get_anchor_case_by_goal(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int,
    include_history: bool = True,
) -> dict[str, Any] | None:
    await _ensure_owned_scope(db, user_id, "goal", goal_id)
    case = await db.scalar(
        select(AnchorCase).where(
            AnchorCase.user_id == int(user_id),
            AnchorCase.owner_type == "goal",
            AnchorCase.owner_id == int(goal_id),
        )
    )
    if case is None:
        return None
    return await project_anchor_case(db, user_id, case, include_history=include_history)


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
        case.anchor_mode = anchor_mode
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
    if rev.proposed_blueprint_json:
        case.blueprint_json = normalize_blueprint(rev.proposed_blueprint_json)
    next_ver = max(int(case.current_version) + 1, int(rev.to_version)) if rev.change_kind in ("evolve", "refactor") else int(case.current_version)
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


async def resolve_anchor_case_for_context(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
) -> AnchorCase | None:
    """Resolve the active AnchorCase matching the current goal, material/folder, chapter, or primary active goal."""
    if goal_id is not None:
        return await db.scalar(
            select(AnchorCase).where(
                AnchorCase.user_id == int(user_id),
                AnchorCase.owner_type == "goal",
                AnchorCase.owner_id == int(goal_id),
                AnchorCase.status == "active",
            )
        )

    eff_material_id = material_id
    if eff_material_id is None and chapter_id is not None:
        eff_material_id = await db.scalar(
            select(Chapter.material_id)
            .join(Material, Chapter.material_id == Material.id)
            .where(Chapter.id == int(chapter_id), Material.user_id == int(user_id))
        )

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
                .limit(12)
            )
        ).all()
    )
    if not active_cases:
        return None

    case_by_goal = {int(c.owner_id): c for c in active_cases}
    goals = list(
        (
            await db.scalars(
                select(Goal).where(
                    Goal.user_id == int(user_id),
                    Goal.id.in_(list(case_by_goal.keys())),
                    Goal.status == "active",
                )
            )
        ).all()
    )

    if eff_material_id is not None:
        # 1) Direct material_id match
        for g in goals:
            if g.material_id and int(g.material_id) == int(eff_material_id):
                return case_by_goal[int(g.id)]
        # 2) Bound folder_path match
        mat_title = await db.scalar(
            select(Material.title).where(Material.id == int(eff_material_id), Material.user_id == int(user_id))
        )
        if mat_title:
            from app.services.project_folder_service import material_matches_folder

            for g in goals:
                fp = getattr(g, "folder_path", None)
                if fp and material_matches_folder(mat_title, fp, include_subfolders=True):
                    return case_by_goal[int(g.id)]

    # 3) If user has a single active goal anchor case, reuse it cleanly in main coach chat
    if len(goals) == 1:
        return case_by_goal[int(goals[0].id)]
    if len(active_cases) == 1:
        return active_cases[0]
    return None


async def build_anchor_case_hot_card(
    db: AsyncSession,
    *,
    user_id: int,
    goal_id: int | None = None,
    material_id: int | None = None,
    chapter_id: int | None = None,
    query: str = "",
    max_chars: int = 900,
) -> dict[str, Any] | None:
    """Build a compact, relevance-prioritized hot card for Coach system prompt / MCP context."""
    case = await resolve_anchor_case_for_context(
        db,
        user_id=user_id,
        goal_id=goal_id,
        material_id=material_id,
        chapter_id=chapter_id,
    )
    if case is None or case.anchor_mode == "framework_only":
        return None

    view = await project_anchor_case(db, user_id, case, include_history=False)
    origin_banner = (
        "教学推演沙盘（非用户真实项目履历，严禁当作真实项目经验）"
        if view["is_hypothetical_sandbox"]
        else "用户真实项目（以已核实事实为准）"
    )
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
        f"来源与边界：{origin_banner}｜模式：{view['anchor_mode_label']}",
        "模块状态（案例状态与用户掌握严格分离）：",
        *mod_lines,
        f"当前暴露痛点/下步钩子：{tension_text}",
        "用法：讲解与出题优先复用本案例；允许深化原理而保持版本不变（no_case_change）；若需查看历史演进或推进案例，调用 get_anchor_case / update_anchor_case。",
    ]
    prompt_block = "\n".join(lines)[:max_chars]
    return {
        "case_id": view["id"],
        "goal_id": view["owner_id"],
        "title": view["title"],
        "version_label": view["version_label"],
        "origin": view["origin"],
        "prompt_block": prompt_block,
    }


async def build_anchor_case_quiz_snapshot(
    db: AsyncSession,
    *,
    user_id: int,
    chapter_id: int,
) -> dict[str, Any] | None:
    """Compact Layer-2 snapshot injected into chapter_quiz_ai for continuous + transfer questions."""
    case = await resolve_anchor_case_for_context(db, user_id=user_id, chapter_id=chapter_id)
    if case is None or case.anchor_mode == "framework_only":
        return None
    view = await project_anchor_case(db, user_id, case, include_history=False)
    return {
        "title": view["title"],
        "version": view["version_label"],
        "origin": view["origin"],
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
            case = await resolve_anchor_case_for_context(
                db, user_id=user_id, goal_id=int(goal_id) if goal_id else None
            )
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
                    "message": "当前目标尚未开启主线演进案例；可先调用 update_anchor_case(action='init', goal_id=...) 或请用户在路线图/目标页一键开启。",
                    "active_goals": [{"id": int(g.id), "title": g.title} for g in goals],
                }
            return {
                "status": "ok",
                "case": await project_anchor_case(db, user_id, case, include_history=include_history),
            }

        if name == "update_anchor_case":
            action = str(args.get("action") or "evolve").strip().lower()
            goal_id = args.get("goal_id")
            case_id = args.get("case_id")

            if action == "init":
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
                    anchor_mode=args.get("anchor_mode") or "evolving_system",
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
                target_case = await resolve_anchor_case_for_context(
                    db, user_id=user_id, goal_id=int(goal_id) if goal_id else None
                )
            if target_case is None:
                return {"status": "not_found", "message": "未找到对应的主线演进案例，请先调用 get_anchor_case 确认。"}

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
