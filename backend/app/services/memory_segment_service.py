"""Bounded five-part memory selection; canonical validity always comes first."""
from datetime import timedelta
import json

from sqlalchemy import or_, select

from app.models.chat import ChatTurn
from app.models.memory import UserMemory
from app.models.goal import Goal
from app.services.context_policy import query_terms
from app.services.memory_source_service import goal_document
from app.services.memory_context_service import eligible_memory_statement, memory_to_context, select_memory_context
from app.utils.utc import to_db_utc


async def recent_injected_sources(db, user_id, conversation_id):
    if conversation_id is None:
        return set()
    turns = (await db.scalars(select(ChatTurn).where(
        ChatTurn.user_id == user_id, ChatTurn.conversation_id == conversation_id,
        ChatTurn.status == "completed").order_by(ChatTurn.updated_at.desc(), ChatTurn.id.desc()).limit(10))).all()
    seen = set()
    for turn in turns:
        try:
            diagnostics = json.loads(turn.context_diagnostics or "{}")
            seen.update(item["source"] for item in diagnostics.get("decisions", [])
                        if item.get("reason") in ("selected", "truncated"))
        except (ValueError, TypeError, KeyError):
            continue
    return seen


async def select_memory_segments(db, user_id, request):
    diagnostics = {}
    has_query_terms = bool(query_terms(request.query))
    topic = (await select_memory_context(db, user_id, request, limit=30, diagnostics=diagnostics)
             if has_query_terms else [])
    valid = eligible_memory_statement(user_id, request)
    pinned_rows = (await db.scalars(valid.where(or_(UserMemory.is_locked == 1,
        UserMemory.category == "goal", UserMemory.memory_key == "当前学习目标"))
        .order_by(UserMemory.is_locked.desc(), UserMemory.id.desc()).limit(4))).all()
    habit_rows = (
        await db.scalars(
            valid.where(
                UserMemory.category.in_(("style", "habit", "preference")),
                UserMemory.material_id.is_(None),
                or_(UserMemory.memory_type.is_(None), UserMemory.memory_type != "episodic"),
            )
            .order_by(
                UserMemory.is_locked.desc(),
                UserMemory.confidence.desc(),
                UserMemory.last_seen_at.desc(),
                UserMemory.id.desc(),
            )
            .limit(6)
        )
    ).all() if (has_query_terms or bool(request.material_ids)) else []
    now = to_db_utc(request.now)
    cutoff = now - timedelta(days=3)
    recent_rows = (await db.scalars(valid.where(or_(
        UserMemory.created_at.between(cutoff, now), UserMemory.updated_at.between(cutoff, now)))
        .order_by(UserMemory.updated_at.desc(), UserMemory.id.desc()).limit(7))).all()
    goal_statement = select(Goal).where(Goal.user_id == user_id, Goal.status == "active")
    if request.material_ids:
        goal_statement = goal_statement.where(or_(Goal.material_id.is_(None), Goal.material_id.in_(request.material_ids)))
    current_goal = await db.scalar(goal_statement.order_by(Goal.updated_at.desc(), Goal.id.desc()).limit(1))
    seen = await recent_injected_sources(db, user_id, request.conversation_id)
    selected, used, segments = [], set(), {}

    def take(name, rows, cap):
        chosen = []
        for memory in rows:
            if memory["source"] in used:
                continue
            used.add(memory["source"])
            selected.append({**memory, "memory_segment": name})
            chosen.append(memory["source"])
            if len(chosen) >= cap:
                break
        segments[name] = chosen

    pinned = ([{**goal_document(current_goal).content, "score": 0}] if current_goal else [])
    pinned += [memory_to_context(row, request) for row in pinned_rows]
    take("pinned", pinned, 4)
    take("habits", [memory_to_context(row, request) for row in habit_rows], 3)
    take("recent", [memory_to_context(row, request) for row in recent_rows], 3)
    take("topic", topic, 6)
    rotation = sorted((r for r in topic if r["source"] not in seen),
                      key=lambda r: (r.get("score", 0), r.get("confidence", 0)), reverse=True)
    take("rotation", rotation, 2)
    return selected, {**diagnostics, "segments": segments, "topic_hits": len(topic),
                      "recent_turn_source_count": len(seen)}
