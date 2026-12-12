"""Today's controls change the kernel input; they never substitute a second decision."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.learning_decision_kernel import project_today_primary_action
from app.services.learning_focus_service import resolve_learning_focus


async def resolve_today_primary_action(
    db: AsyncSession, user_id: int, *, now: datetime | None = None,
    available_minutes: int | None = None, exclude_action_id: str | None = None,
    skip_review_today: bool = False, goal_id: int | None = None,
) -> dict[str, Any]:
    if available_minutes is not None and not 0 <= available_minutes <= 1440:
        raise ValueError("available_minutes 必须在 0 到 1440 之间")
    excluded = (exclude_action_id or "").strip() or None
    if excluded and not re.fullmatch(r"(action|micro)-[0-9a-f]{20}", excluded):
        raise ValueError("exclude_action_id 格式无效")
    result = await resolve_learning_focus(
        db, user_id, goal_id=goal_id, now=now, action_only=True, explicit_minutes=available_minutes,
        skip_review_today=skip_review_today, excluded_action_ids=(excluded,) if excluded else (),
    )
    decision = result["_decision"]
    payload = project_today_primary_action(decision, counts=result["counts"])
    action = payload["primary_action"]
    # v1 clients and launch receipts use the domain kind as the reason code.
    action["meta"]["reason_code"] = decision.primary.kind
    if decision.primary.is_micro:
        action["kind"] = "continue_chapter"
    if result["primary_focus"].get("review_group"):
        action["meta"]["review_group"] = result["primary_focus"]["review_group"]
        action["badge"] = result["primary_focus"]["evidence_label"]
    brief = result["rolling_brief"]
    fallback = bool(excluded and decision.action_id == excluded)
    note = "当前没有其他合适的替代学习项，仍保留原推荐；原项目未被永久跳过。" if fallback else ""
    parts = []
    if available_minutes is not None:
        parts.append(f"本次限时 {available_minutes} 分钟")
    if skip_review_today:
        parts.append("今日暂不主动复习")
    if excluded:
        parts.append("暂无其他替代项，已保留原推荐" if fallback else "本轮已换一个（原项保留）")
    if goal_id is not None:
        parts.append(f"已限定目标 #{goal_id}")
    summary = " · ".join(parts)
    return {
        **payload,
        "reason": decision.reason + (f"（{note or summary}）" if parts else ""),
        "evidence": {
            "primary_kind": decision.primary.kind, "priority_tier": decision.primary.priority_tier,
            "evidence_label": action["badge"], "rolling_brief_focus": brief["focus"],
            "estimated_minutes": action["estimated_minutes"], "active_directives": result["active_directives"],
            "excluded_reasons": result["excluded_reasons"],
        },
        "rolling_brief": brief,
        "adjustment_applied": {
            "adjusted": bool(parts), "scope": "today" if skip_review_today else "turn" if parts else "default",
            "available_minutes": available_minutes, "excluded_action_id": excluded,
            "skip_review_today": skip_review_today, "goal_id": goal_id,
            "fallback_to_original": fallback, "fallback_note": note, "summary": summary,
        },
    }
