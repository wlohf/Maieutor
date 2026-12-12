"""Read-only personalized learning roadmap projection (M0 + M2 pilot).

No schema, LLM calls, writes, autonomous goal/task creation or stored mastery
scores. Skills are a curated candidate index; only existing user-scoped
evidence affects statuses. A project/AI-Coding claim never proves competence.
"""
from __future__ import annotations

import copy
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.concept import Concept, ConceptAlias, ConceptEdge
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.services.learning_roadmap_templates import direction_for_goal, roadmap_template
from app.services.learner_model_service import counts_as_ability


TEMPLATE_VERSION = "2026-11-14-v1"
DIMENSIONS = (
    ("design", "需求与设计"),
    ("principle", "原理解释"),
    ("code_reading", "读代码"),
    ("debugging", "排错与验证"),
    ("independent_implementation", "独立实现"),
)
STATUS_LABELS = {
    "needs_diagnosis": "待诊断",
    "not_started": "未开始",
    "learning": "学习中",
    "needs_validation": "待验收",
    "mastered": "已掌握",
}
DIRECT_TYPES = frozenset({"answer", "recall", "explanation", "application", "review_result"})
ACTION_ROUTES = {
    "diagnose": {"label": "去做诊断", "path": "/"},
    "learn": {"label": "开始学习", "path": "/"},
    "practice": {"label": "去做练习", "path": "/agent"},
    "review": {"label": "去复习", "path": "/review"},
}
MAX_CONCEPTS = 2500
MAX_EVIDENCE = 5000


def _norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _date(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _signal(row: LearnerEvidence) -> dict[str, Any]:
    payload = row.payload if isinstance(row.payload, dict) else {}
    independent = payload.get("independent") is True or payload.get("independence") == "independent"
    hint_free = payload.get("hint_used") is False or payload.get("hint_count") == 0
    if payload.get("hint_used") is True or (isinstance(payload.get("hint_count"), int) and payload["hint_count"] > 0):
        hint_free = False
    return {
        "id": int(row.id),
        "category": "indirect" if row.evidence_category == "direct" and not counts_as_ability(row) else row.evidence_category,
        "kind": row.evidence_type,
        "dimension": row.dimension or None,
        "score": float(row.score),
        "reliability": float(row.reliability or 0),
        "source_type": row.source_type,
        "source_id": row.source_id,
        "source_event_id": row.source_event_id,
        "observed_at": _date(row.observed_at),
        "independent": independent,
        "hint_free": hint_free,
        "provenance": "existing_learner_evidence",
    }


def _mastery_eligible(records: list[dict[str, Any]], *, require_application: bool = False) -> bool:
    """Require corroborated direct, unaided, independent evidence on 2 days.

    A single good result, AI-generated project or model mastery estimate alone
    never reaches the 'mastered' state in this pilot.
    """
    qualified = [
        e for e in records
        if e["category"] == "direct"
        and e["kind"] in DIRECT_TYPES
        and e["independent"] and e["hint_free"]
        and e["source_event_id"] is not None
        and e["score"] >= 0.80 and e["reliability"] >= 0.80
        and e["observed_at"]
    ]
    if len({e["source_event_id"] for e in qualified}) < 2:
        return False
    if len({e["observed_at"][:10] for e in qualified}) < 2:
        return False
    # A system-engineering competency requiring hands-on implementation must
    # not be certified from multiple verbal/recall answers alone.
    if require_application and not any(
        e["kind"] == "application"
        and e["dimension"] in {"debugging", "independent_implementation"}
        for e in qualified
    ):
        return False
    return True


def build_roadmap(
    *,
    direction_key: str,
    goal: Goal | None = None,
    goals: list[Goal] | None = None,
    concepts: list[Concept] | None = None,
    aliases: list[ConceptAlias] | None = None,
    evidence: list[LearnerEvidence] | None = None,
    states: list[UserConceptState] | None = None,
    confirmed_edges: list[ConceptEdge] | None = None,
    tasks: list[Task] | None = None,
    truncated: bool = False,
) -> dict[str, Any]:
    """Pure renderer for independent, deterministic multi-user fixture tests."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    template = copy.deepcopy(roadmap_template(direction_key, goal.title if goal else ""))
    all_concepts = list(concepts or [])
    concept_by_id = {int(c.id): c for c in all_concepts}
    name_to_ids: dict[str, set[int]] = defaultdict(set)
    for c in all_concepts:
        if c.review_status != "confirmed":
            continue
        name_to_ids[_norm(c.name)].add(int(c.id))
        name_to_ids[_norm(c.name_normalized)].add(int(c.id))
    for alias in aliases or []:
        if int(alias.concept_id) in concept_by_id and concept_by_id[int(alias.concept_id)].review_status == "confirmed":
            name_to_ids[_norm(alias.alias)].add(int(alias.concept_id))
    by_concept: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in evidence or []:
        if int(item.concept_id) in concept_by_id:
            by_concept[int(item.concept_id)].append(_signal(item))
    state_by_id = {int(s.concept_id): s for s in states or []}
    hard_edges = {
        (int(edge.from_concept_id), int(edge.to_concept_id))
        for edge in confirmed_edges or []
        if edge.edge_type == "prerequisite_of" and edge.review_status == "confirmed"
    }

    # A goal title is only user *intent*. A task is progress/activity evidence,
    # never independent competence evidence.
    task_list = list(tasks or [])
    all_node_ids: dict[str, set[int]] = {}
    for stage in template["stages"]:
        for n in stage["nodes"]:
            ids: set[int] = set()
            for name in (n["title"], *n["aliases"]):
                ids.update(name_to_ids.get(_norm(name), set()))
            all_node_ids[n["key"]] = ids

    stages: list[dict[str, Any]] = []
    for stage in template["stages"]:
        rendered_nodes: list[dict[str, Any]] = []
        for n in stage["nodes"]:
            ids = all_node_ids[n["key"]]
            signals = sorted(
                (signal for concept_id in ids for signal in by_concept.get(concept_id, [])),
                key=lambda e: (e["observed_at"] or "", e["id"]), reverse=True,
            )
            matched_tasks = [
                task for task in task_list if
                _norm(task.title) in {_norm(n["title"]), *(_norm(a) for a in n["aliases"])}
            ]
            direct = [e for e in signals if e["category"] == "direct" and e["kind"] in DIRECT_TYPES]
            # Missing older evidence must never produce a new mastery claim.
            require_application = (direction_key == "ai_application" and stage["key"] != "diagnostic")
            mastered = not truncated and _mastery_eligible(signals, require_application=require_application)
            has_activity = bool(signals) or bool(matched_tasks)
            if mastered:
                status = "mastered"
            elif direct:
                status = "needs_validation"
            elif has_activity:
                status = "learning"
            elif goal and matched_tasks:
                status = "not_started"
            else:
                status = "needs_diagnosis"
            # Future-scheduled tasks can justify 'not started', but cannot
            # count as a completed session or mastery.
            if matched_tasks and not signals and all(t.status == "pending" for t in matched_tasks):
                status = "not_started"

            due = any(
                state_by_id[cid].next_review_at is not None
                and state_by_id[cid].next_review_at.replace(tzinfo=None) <= now
                for cid in ids if cid in state_by_id
            )
            suggested = n["suggested_prerequisites"]
            confirmed_prereqs = [
                other for other, other_ids in all_node_ids.items()
                if other != n["key"] and any((from_id, to_id) in hard_edges for from_id in other_ids for to_id in ids)
            ]
            # A cycle/related_to does not become a hard lock. This first read-only
            # view surfaces user-confirmed dependencies without changing any plan.
            supported_dimensions = {
                key: {"label": label, "direct_count": sum(
                    1 for e in signals if e["dimension"] == key and e["category"] == "direct"
                )}
                for key, label in DIMENSIONS
            }
            why = n["why"]
            if status == "needs_diagnosis":
                reason = "当前没有足够的个人证据；待诊断不代表不会。"
            elif status == "mastered":
                reason = ("跨天独立无提示证据及实操/排错证据达标；仍需按期复习。"
                          if require_application else "至少两个不同日期的独立无提示直接证据达标；仍需按期复习。")
            elif status == "needs_validation":
                reason = "已有直接练习证据，但还不足以证明跨天独立掌握。"
            else:
                reason = "有学习活动/练习痕迹，不代表独立掌握。"
            rendered_nodes.append({
                "key": n["key"], "title": n["title"], "status": status,
                "status_label": STATUS_LABELS[status], "required": n["required"],
                "why": why, "status_reason": reason,
                "assessment_criteria": n["assessment_criteria"],
                "action": ACTION_ROUTES[n["default_action"]],
                "suggested_prerequisites": list(suggested),
                "confirmed_prerequisites": confirmed_prereqs,
                "blocked": False,  # Resolved in a second pass across all stages.
                "review_due": due,
                "concept_ids": sorted(ids),
                "dimensions": supported_dimensions,
                "evidence": signals[:8],
                "evidence_counts": {
                    "direct": len(direct),
                    "indirect_or_manual": len(signals) - len(direct),
                    "independent_high_confidence": sum(
                        1 for e in signals if e["independent"] and e["hint_free"] and e["category"] == "direct"
                        and e["score"] >= 0.8 and e["reliability"] >= 0.8
                    ),
                },
                "task_count": len(matched_tasks),
            })
        stage_status = "mastered" if all(n["status"] == "mastered" for n in rendered_nodes if n["required"]) else (
            "learning" if any(n["status"] != "needs_diagnosis" for n in rendered_nodes) else "needs_diagnosis"
        )
        stages.append({
            "key": stage["key"], "title": stage["title"],
            "objective": stage["objective"], "exit_criteria": stage["exit_criteria"],
            "status": stage_status, "nodes": rendered_nodes,
        })
    # Confirmed concept edges may refer to another node in the same stage.
    # Resolve prerequisites after every node has its evidence-derived state.
    all_rendered = {n["key"]: n for stage in stages for n in stage["nodes"]}
    deps = {key: [p for p in n["confirmed_prerequisites"] if p in all_rendered]
            for key, n in all_rendered.items()}

    # Detect graph cycles and refuse to use them as a hard learner blocker.
    visiting: set[str] = set()
    visited: set[str] = set()
    cyclical: set[str] = set()

    def walk(key: str, path: tuple[str, ...]) -> None:
        if key in visiting:
            cyclical.update(path[path.index(key):] if key in path else (key,))
            return
        if key in visited:
            return
        visiting.add(key)
        for prev in deps[key]:
            walk(prev, (*path, key))
        visiting.remove(key)
        visited.add(key)

    for key in deps:
        walk(key, ())
    for key, item in all_rendered.items():
        item["blocked"] = key not in cyclical and any(
            prev not in cyclical and all_rendered[prev]["status"] != "mastered"
            for prev in deps[key]
        )
        item["dependency_warning"] = key in cyclical

    # Goal-dependent stage ordering is only a candidate ordering; it is not
    # saved as a confirmed user plan. RAG and Agent may be learned in parallel.
    goal_title = (goal.title or "").lower() if goal else ""
    if direction_key == "ai_application" and (
        ("agent" in goal_title or "智能体" in goal_title or "tool calling" in goal_title)
        and not ("rag" in goal_title or "检索" in goal_title)
    ):
        stages.sort(key=lambda s: ({"diagnostic": 0, "foundations": 1, "agent": 2, "rag": 3, "system": 4, "interview": 5}.get(s["key"], 100)))
    required_nodes = [n for s in stages for n in s["nodes"] if n["required"]]
    remaining = [n for n in required_nodes if n["status"] != "mastered"]
    current_stage = next(
        (stage for stage in stages if any(n["status"] != "mastered" and n["required"] for n in stage["nodes"])),
        stages[-1] if stages else None,
    )
    next_node = None
    if current_stage:
        candidates = [n for n in current_stage["nodes"] if n["status"] != "mastered" and n["required"]]
        # Resume a task or validate an attempted node before opening a new one.
        order = {"needs_validation": 0, "learning": 1, "needs_diagnosis": 2, "not_started": 3}
        if candidates:
            next_node = min(candidates, key=lambda n: (order.get(n["status"], 10), current_stage["nodes"].index(n)))
    mastered_count = len(required_nodes) - len(remaining)
    evidenced_count = sum(n["evidence_counts"]["direct"] > 0 for n in required_nodes)
    return {
        "read_only": True, "template_version": TEMPLATE_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "direction": {
            "key": template["key"], "title": template["title"],
            "kind": template["kind"], "is_preview": True,
            "reason": ("来自已选择的学习目标与当前个人证据的候选路径；未经确认，不会自动生成任务。"
                       if goal else "没有关联已确认的学习目标，这是只读示例路线，不是你的正式能力评价。"),
        },
        "goal": {"id": int(goal.id), "title": goal.title} if goal else None,
        "goal_options": [
            {"id": int(g.id), "title": g.title, "direction_key": direction_for_goal(g.title)}
            for g in (goals or [])
        ],
        "stages": stages,
        "summary": {
            "required_total": len(required_nodes),
            "mastered": mastered_count,
            "with_direct_evidence": evidenced_count,
            "current_stage_key": current_stage["key"] if current_stage else None,
            "next_node_key": next_node["key"] if next_node else None,
            "mastered_definition": "至少两个不同日期、独立无提示的可追溯直接证据；工程实操节点还需要一条独立应用或排错证据。",
            "progress_denominator": "当前试点模板中的必修节点，不代表真实岗位胜任率",
        },
        "limitations": [
            "目标标题与自述不等于独立能力证据；没有证据均标为待诊断。",
            "课程节点之间的建议先修关系不是已审核的个人知识图谱硬依赖。",
            "阶段与顺序是即时只读候选，不保存、不自动创建任务；未来版本化/确认属于 M3/M4。",
            *(["用户证据超过只读查询上限；结果可能不完整，不据此认证新掌握。"] if truncated else []),
            *(["个人知识图谱存在先修依赖环；相关节点不应用作硬阻断，请核对关系。"] if cyclical else []),
        ],
    }


async def current_roadmap(
    db: AsyncSession, user_id: int, *, goal_id: int | None = None,
    direction_key: str = "auto",
    preserve_goal_binding: bool = False,
) -> dict[str, Any] | None:
    goals = (await db.scalars(select(Goal).where(Goal.user_id == user_id)
                              .order_by(Goal.created_at.desc(), Goal.id.desc()).limit(100))).all()
    selected_goal = None
    if goal_id is not None:
        # A user with >100 historical goals must still be able to open any
        # owned goal, without disclosing one belonging to another user.
        selected_goal = await db.scalar(select(Goal).where(
            Goal.user_id == user_id, Goal.id == goal_id,
        ))
        if selected_goal is None:
            return None
        if all(int(g.id) != goal_id for g in goals):
            goals = [selected_goal, *goals]
    elif direction_key == "auto":
        selected_goal = next((g for g in goals if g.status == "active"), None)
    # When the learner explicitly previews a different direction, it does not
    # silently reinterpret or overwrite their existing goals.
    direction = (
        direction_for_goal(selected_goal.title) if direction_key == "auto" and selected_goal
        else ("ai_application" if direction_key == "auto" else direction_key)
    )
    if (direction_key != "auto" and selected_goal
            and direction_for_goal(selected_goal.title) != direction
            and not preserve_goal_binding):
        selected_goal = None

    # Restrict ALL observations to the current user, including aliases,
    # concept states, tasks and edges (never load other users' evidence).
    concepts = (await db.scalars(select(Concept).where(Concept.user_id == user_id)
                                 .order_by(Concept.id).limit(MAX_CONCEPTS + 1))).all()
    truncated = len(concepts) > MAX_CONCEPTS
    concepts = concepts[:MAX_CONCEPTS]
    ids = [int(c.id) for c in concepts]
    aliases: list[ConceptAlias] = []
    evidence: list[LearnerEvidence] = []
    states: list[UserConceptState] = []
    edges: list[ConceptEdge] = []
    if ids:
        aliases = list((await db.scalars(select(ConceptAlias).where(
            ConceptAlias.user_id == user_id, ConceptAlias.concept_id.in_(ids)
        ).limit(5000))).all())
        evidences = list((await db.scalars(select(LearnerEvidence).where(
            LearnerEvidence.user_id == user_id, LearnerEvidence.concept_id.in_(ids)
        ).order_by(LearnerEvidence.observed_at.desc(), LearnerEvidence.id.desc())
            .limit(MAX_EVIDENCE + 1))).all())
        truncated |= len(evidences) > MAX_EVIDENCE
        evidence = evidences[:MAX_EVIDENCE]
        states = list((await db.scalars(select(UserConceptState).where(
            UserConceptState.user_id == user_id, UserConceptState.concept_id.in_(ids)
        ))).all())
        edges = list((await db.scalars(select(ConceptEdge).where(
            ConceptEdge.user_id == user_id,
            ConceptEdge.from_concept_id.in_(ids),
            ConceptEdge.to_concept_id.in_(ids),
            ConceptEdge.review_status == "confirmed",
            ConceptEdge.edge_type == "prerequisite_of",
        ))).all())
    tasks = []
    if selected_goal is not None:
        tasks = list((await db.scalars(select(Task).where(Task.goal_id == selected_goal.id)
                                       .order_by(Task.id).limit(500))).all())
    return build_roadmap(
        direction_key=direction, goal=selected_goal, goals=list(goals),
        concepts=concepts, aliases=aliases, evidence=evidence, states=states,
        confirmed_edges=edges, tasks=tasks, truncated=truncated,
    )
