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
    view = await resolve_learning_focus(db, user_id, mcp=True)
    hooks = view.pop("starter_hooks")
    if hooks:
        extra = f"{hooks[0]['badge']}：{hooks[0]['prompt_question']}"
        card = "\n".join(filter(None, (view["card"], extra)))
        if len(card) <= MAX_CARD_CHARS:
            view["card"] = card
            view["has_evidence"] = True
    return view


async def get_due_reviews(db, user_id: int) -> dict:
    state = await get_mcp_learning_state(db, user_id)
    return {**due_review_preview(state), "generated_at": state["generated_at"], "time_zone": state["time_zone"]}
