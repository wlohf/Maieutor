"""Evidence-based study card for DSH and other MCP clients; no LLM call."""
from __future__ import annotations

from sqlalchemy import select

from app.models.progress import OutputEvaluation
from app.services.mcp_learning_state_service import get_mcp_learning_state

MAX_CARD_CHARS = 600


def due_review_preview(state: dict) -> dict:
    """Only titles, concept labels and counts; never include solutions or grading."""
    items = []
    for source in state.get("due_reviews") or []:
        if not isinstance(source, dict):
            continue
        kind = source.get("item_type")
        if kind not in ("chapter", "question"):
            continue
        item = {"item_type": kind, "title": str(source.get("title") or "复习")[:80]}
        if source.get("knowledge_point"):
            item["concept"] = str(source["knowledge_point"])[:80]
        items.append(item)
    return {"count": int(state.get("due_review_count") or 0), "items": items[:8]}


def build_today_card(state: dict, next_step: dict | None = None) -> dict:
    lines: list[str] = []
    sources: list[str] = []
    focus = state.get("current_focus")
    if isinstance(focus, dict) and isinstance(focus.get("title"), str) and focus["title"].strip():
        # Snapshot focus may be a scheduled/upcoming task, not a started session.
        # Do not misrepresent a planned task as already in progress.
        lines.append(f"可优先处理的学习任务：{focus['title'].strip()[:110]}")
        sources.append(f"task:{focus['id']}")
    due = due_review_preview(state)
    if due["count"] > 0:
        lines.append(f"今天待复习：{due['count']} 项")
        sources.append("review_schedule:due")
    if next_step and isinstance(next_step.get("focus_concepts"), list):
        weak = [str(item.get("name", "")).strip()[:50] for item in next_step["focus_concepts"] if isinstance(item, dict) and item.get("name")]
        if weak:
            lines.append("上次评估建议先复习：" + "、".join(weak[:3]))
            sources.append("output_evaluation:next_step")
    if not lines:
        return {"card": "", "has_evidence": False, "source_refs": [], "due_count": due["count"], "message": "暂无可以确认的任务或复习，不注入学习卡"}
    card = "\n".join(lines)
    if len(card) > MAX_CARD_CHARS:
        card = card[:MAX_CARD_CHARS - 1] + "…"
    return {"card": card, "has_evidence": True, "source_refs": sources, "due_count": due["count"]}


async def get_today_brief(db, user_id: int) -> dict:
    from app.services.learning_focus_service import resolve_learning_focus
    from app.services.behavior_evidence_service import resolve_analysis_time_zone
    with db.no_autoflush:
        focus = await resolve_learning_focus(db, user_id)
        zone, _ = await resolve_analysis_time_zone(db, user_id)
    primary = focus["primary_focus"]
    lines = []
    refs = []
    if primary["kind"] != "clarify_goal":
        lines.append(f"当前学习焦点：{primary['title']}\n{primary['reason']}\n{primary['route']}")
        refs.append(primary["commitment_id"] or primary["action_id"])
    if focus["due_reviews_count"]:
        lines.append(f"今天待复习：{focus['due_reviews_count']} 项")
        refs.append("review_schedule:due")
    if focus["starter_hooks"]:
        hook = focus["starter_hooks"][0]
        extra = f"{hook['badge']}：{hook['prompt_question']}"
        if len("\n".join([*lines, extra])) <= MAX_CARD_CHARS:
            lines.append(extra)
    card = "\n".join(lines)[:MAX_CARD_CHARS]
    return {"card": card, "has_evidence": bool(card), "source_refs": refs,
            "due_count": focus["due_reviews_count"], "generated_at": focus["generated_at"],
            "time_zone": zone, "primary_focus": primary, "friction_state": focus["friction"]["state"]}


async def get_due_reviews(db, user_id: int) -> dict:
    state = await get_mcp_learning_state(db, user_id)
    return {**due_review_preview(state), "generated_at": state["generated_at"], "time_zone": state["time_zone"]}
