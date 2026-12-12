"""Today is a presentation of the same decision as Coach and MCP."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.learning_focus_service import resolve_learning_focus


async def resolve_today_primary_action(db: AsyncSession, user_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    decision = await resolve_learning_focus(db, user_id, now=now, action_only=True)
    focus = decision["primary_focus"]
    kind = focus["kind"]
    if kind in {"review_due", "take_retest"}:
        display = "due_retest"
    elif kind in {"resume_handoff", "continue_chapter"}:
        display = "continue_chapter"
    elif kind == "clarify_goal":
        display = "first_material"
    else:
        display = "next_roadmap_step"
    meta = {k: focus[k] for k in ("task_id", "retest_id", "goal_id", "review_id", "card_id", "chapter_id",
                                  "material_id", "conversation_id") if focus.get(k) is not None}
    if focus.get("review_group"):
        meta["review_group"] = focus["review_group"]
    return {"primary_action": {
        "kind": display, "badge": focus["evidence_label"] or "快速开始", "title": focus["title"],
        "handoff": focus["reason"], "cta": focus["label"], "route": focus["route"],
        "estimated_minutes": focus.get("estimated_minutes", 3 if display in ("due_retest", "first_material") else 10),
        "meta": {**meta, "action_id": focus["action_id"], "reason_code": kind},
    }, "counts": decision["counts"]}
