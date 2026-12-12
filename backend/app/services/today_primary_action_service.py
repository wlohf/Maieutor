"""Today is a presentation of the same decision as Coach and MCP (G3 · C11, C15, D12)."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.services.learning_candidates import chapter_candidate, due_candidate, goal_material_ids
from app.services.learning_focus_service import resolve_learning_focus
from app.services.learning_session_context import _label, _version
from app.utils.utc import to_db_utc, utc_now_db

_ACTION_ID_RE = re.compile(r"^(action|micro)-[0-9a-f]{20}$")


def _compute_action_id(focus: dict[str, Any]) -> str:
    prefix = "micro-" if focus.get("kind") == "micro_action" else "action-"
    return _version(
        prefix,
        [
            focus.get("kind"),
            focus.get("goal_id"),
            focus.get("route"),
            focus.get("task_id"),
            focus.get("retest_id"),
            focus.get("card_id"),
            (focus.get("handoff_summary") or {}).get("version"),
        ],
    )


def _display_kind(kind: str) -> str:
    if kind in {"review_due", "take_retest"}:
        return "due_retest"
    if kind in {"resume_handoff", "continue_chapter", "micro_action"}:
        return "continue_chapter"
    if kind == "clarify_goal":
        return "first_material"
    return "next_roadmap_step"


async def _find_turn_alternative(
    db: AsyncSession,
    user_id: int,
    *,
    decision: dict[str, Any],
    exclude_action_id: str,
    now: datetime | None,
    available_minutes: int | None,
    skip_review_today: bool,
    goal_id: int | None,
) -> dict[str, Any] | None:
    """Find a read-only alternative for this turn without permanently skipping anything."""
    moment = to_db_utc(now) if now else utc_now_db()
    current = decision["primary_focus"]
    current_kind = current.get("kind")
    goal = decision.get("_goal")
    materials = await goal_material_ids(db, user_id, goal) if goal is not None else None

    # 1. If the excluded action was a due review, resolving with skip_review_today=True
    #    naturally surfaces the next valid non-review focus.
    if current_kind == "review_due" and not skip_review_today:
        alt_decision = await resolve_learning_focus(
            db,
            user_id,
            goal_id=goal_id,
            now=now,
            action_only=True,
            explicit_minutes=available_minutes,
            skip_review_today=True,
            excluded_action_ids=(exclude_action_id,),
        )
        if alt_decision["primary_focus"]["action_id"] != exclude_action_id:
            return alt_decision

    # 2. If not skipping reviews and current wasn't review_due, try an eligible due item.
    if not skip_review_today and current_kind != "review_due":
        review, _ = await due_candidate(db, user_id, moment, materials)
        if review:
            alt_focus = {
                **current,
                "task_id": None,
                "retest_id": None,
                "commitment_id": None,
                "handoff_summary": None,
                **review,
            }
            alt_focus["action_id"] = _compute_action_id(alt_focus)
            if alt_focus["action_id"] != exclude_action_id:
                est = 1 if alt_focus.get("card_id") else 3
                if available_minutes is not None:
                    est = min(est, available_minutes)
                alt_focus["estimated_minutes"] = est
                return {**decision, "primary_focus": alt_focus}

    # 3. Try another pending/in_progress task in scope.
    task_stmt = (
        select(Task)
        .join(Goal, Goal.id == Task.goal_id)
        .where(
            Goal.user_id == user_id,
            Goal.status == "active",
            Task.status.in_(("pending", "in_progress")),
        )
        .order_by((Task.status != "in_progress"), Task.planned_date.is_(None), Task.planned_date, Task.id)
    )
    if goal_id is not None:
        task_stmt = task_stmt.where(Goal.id == goal_id)
    elif goal is not None:
        task_stmt = task_stmt.where(Goal.id == goal.id)
    if current.get("task_id") is not None:
        task_stmt = task_stmt.where(Task.id != int(current["task_id"]))
    alt_task = await db.scalar(task_stmt.limit(1))
    if alt_task is not None:
        est = min(10, available_minutes) if available_minutes is not None else 10
        alt_focus = {
            "kind": "continue_task",
            "priority_tier": "P2",
            "title": _label(alt_task.title),
            "reason": f"本轮暂时换做任务「{_label(alt_task.title)}」，原推荐已保留。",
            "label": "继续学习",
            "route": f"/practice/{alt_task.id}",
            "goal_id": alt_task.goal_id,
            "task_id": alt_task.id,
            "retest_id": None,
            "commitment_id": f"task:{alt_task.id}",
            "evidence_label": "学习任务 · 本轮备选",
            "handoff_summary": None,
            "estimated_minutes": est,
        }
        alt_focus["action_id"] = _compute_action_id(alt_focus)
        if alt_focus["action_id"] != exclude_action_id:
            return {**decision, "primary_focus": alt_focus}

    # 4. Try an alternative readable chapter in scope.
    chapter = await chapter_candidate(db, user_id, materials)
    if chapter and chapter.get("chapter_id") != current.get("chapter_id") and chapter.get("route") != current.get("route"):
        est = min(10, available_minutes) if available_minutes is not None else 10
        alt_focus = {
            "kind": "continue_chapter",
            "priority_tier": "P2",
            "goal_id": goal.id if goal is not None else None,
            "task_id": None,
            "retest_id": None,
            "commitment_id": None,
            "handoff_summary": None,
            "estimated_minutes": est,
            **chapter,
        }
        alt_focus["action_id"] = _compute_action_id(alt_focus)
        if alt_focus["action_id"] != exclude_action_id:
            return {**decision, "primary_focus": alt_focus}

    # 5. If account-wide (goal_id is None), try another active goal.
    if goal_id is None and goal is not None:
        other_goals = list((await db.scalars(
            select(Goal.id)
            .where(Goal.user_id == user_id, Goal.status == "active", Goal.id != goal.id)
            .order_by(Goal.deadline.is_(None), Goal.deadline, Goal.id)
            .limit(3)
        )).all())
        for other_gid in other_goals:
            alt_decision = await resolve_learning_focus(
                db,
                user_id,
                goal_id=int(other_gid),
                now=now,
                action_only=True,
                explicit_minutes=available_minutes,
                skip_review_today=skip_review_today,
                excluded_action_ids=(exclude_action_id,),
            )
            if alt_decision["primary_focus"]["action_id"] != exclude_action_id:
                return alt_decision

    return None


async def resolve_today_primary_action(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    available_minutes: int | None = None,
    exclude_action_id: str | None = None,
    skip_review_today: bool = False,
    goal_id: int | None = None,
) -> dict[str, Any]:
    if available_minutes is not None and not (0 <= int(available_minutes) <= 1440):
        raise ValueError("available_minutes 必须在 0–1440 之间")
    if exclude_action_id is not None:
        exclude_action_id = str(exclude_action_id).strip()
        if not exclude_action_id:
            exclude_action_id = None
        elif not _ACTION_ID_RE.fullmatch(exclude_action_id):
            raise ValueError("exclude_action_id 格式无效")

    excluded_ids = (exclude_action_id,) if exclude_action_id else ()
    decision = await resolve_learning_focus(
        db,
        user_id,
        goal_id=goal_id,
        now=now,
        action_only=True,
        explicit_minutes=available_minutes,
        skip_review_today=skip_review_today,
        excluded_action_ids=excluded_ids,
    )

    fallback_to_original = False
    fallback_note = ""
    switched_alternative = False
    if exclude_action_id and decision["primary_focus"]["action_id"] == exclude_action_id:
        alt_decision = await _find_turn_alternative(
            db,
            user_id,
            decision=decision,
            exclude_action_id=exclude_action_id,
            now=now,
            available_minutes=available_minutes,
            skip_review_today=skip_review_today,
            goal_id=goal_id,
        )
        if alt_decision is not None:
            decision = alt_decision
            switched_alternative = True
        else:
            fallback_to_original = True
            fallback_note = "当前没有其他合适的替代学习项，仍保留原推荐；原项目未被永久跳过。"

    focus = decision["primary_focus"]
    kind = focus["kind"]
    display = _display_kind(kind)
    meta = {
        k: focus[k]
        for k in (
            "task_id",
            "retest_id",
            "goal_id",
            "review_id",
            "card_id",
            "chapter_id",
            "material_id",
            "conversation_id",
        )
        if focus.get(k) is not None
    }
    if focus.get("review_group"):
        meta["review_group"] = focus["review_group"]

    est_minutes = focus.get("estimated_minutes", 3 if display in ("due_retest", "first_material") else 10)
    if available_minutes is not None and est_minutes is not None:
        est_minutes = min(int(est_minutes), int(available_minutes))

    adjusted = bool(
        available_minutes is not None
        or exclude_action_id is not None
        or skip_review_today
        or goal_id is not None
    )
    summary_parts: list[str] = []
    if available_minutes is not None:
        summary_parts.append(f"本次限时 {available_minutes} 分钟")
    if skip_review_today:
        summary_parts.append("今日暂不主动复习")
    if exclude_action_id is not None:
        if switched_alternative:
            summary_parts.append("本轮已换一个（原项保留）")
        elif fallback_to_original:
            summary_parts.append("暂无其他替代项，已保留原推荐")
    if goal_id is not None:
        summary_parts.append(f"已限定目标 #{goal_id}")

    adjustment_summary = " · ".join(summary_parts)
    brief = decision.get("rolling_brief")
    reason_text = focus["reason"]
    if fallback_note:
        reason_text = f"{reason_text} {fallback_note}"
    elif adjustment_summary and adjustment_summary not in reason_text:
        reason_text = f"{reason_text}（{adjustment_summary}）"

    return {
        "primary_action": {
            "kind": display,
            "badge": focus["evidence_label"] or "快速开始",
            "title": focus["title"],
            "handoff": focus["reason"],
            "cta": focus["label"],
            "route": focus["route"],
            "estimated_minutes": est_minutes,
            "meta": {**meta, "action_id": focus["action_id"], "reason_code": kind},
        },
        "counts": decision["counts"],
        "reason": reason_text,
        "evidence": {
            "primary_kind": kind,
            "priority_tier": focus.get("priority_tier"),
            "evidence_label": focus.get("evidence_label") or "",
            "rolling_brief_focus": (brief or {}).get("focus") or "",
            "estimated_minutes": est_minutes,
            "active_directives": decision.get("active_directives") or [],
            "excluded_reasons": decision.get("excluded_reasons") or [],
        },
        "rolling_brief": brief,
        "adjustment_applied": {
            "adjusted": adjusted,
            "scope": "today" if skip_review_today else ("turn" if adjusted else "default"),
            "available_minutes": available_minutes,
            "excluded_action_id": exclude_action_id,
            "skip_review_today": bool(skip_review_today),
            "goal_id": goal_id,
            "fallback_to_original": fallback_to_original,
            "fallback_note": fallback_note,
            "summary": adjustment_summary,
        },
    }
