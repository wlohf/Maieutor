"""Deterministic Agent long-memory learning from normalized events."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models.learning_event import LearningEvent
from app.models.memory import UserMemory
from app.models.note import Note
from app.services.agent_long_memory_service import (
    CONFIRMED,
    STAGED,
    keep_single_system_memory,
    rebuild_core_profile,
    upsert_agent_memory,
)
from app.services.memory_decision_policy import (
    get_daily_decision_budget,
    is_noisy_note_signal,
)
from app.utils.dialect import is_postgresql
from app.utils.operation_lock import _local_lock, stable_advisory_lock_key
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

CHECKPOINT_KEY = "agent_memory_learning_checkpoint"
MEMORY_LEARNING_LOCK_NAMESPACE = "agent-memory-learning"


def _now() -> datetime:
    return utc_now_db()


def _json_loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except Exception:
        return fallback


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _to_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return to_utc_iso(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _payload(event: LearningEvent) -> dict[str, Any]:
    return event.event_data if isinstance(event.event_data, dict) else {}


def _safe_title(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _event_to_evidence(event: LearningEvent, *, include_payload_title: bool = True) -> dict[str, Any]:
    payload = _payload(event)
    evidence = {
        "event_id": event.id,
        "event_type": event.event_type,
        "timestamp": _to_iso(event.timestamp),
        "goal_id": event.goal_id,
        "task_id": event.task_id,
        "note_id": event.note_id,
        "material_id": event.material_id,
    }
    if include_payload_title and payload.get("title"):
        evidence["title"] = _safe_title(payload.get("title"))
    return {key: value for key, value in evidence.items() if value is not None}


async def get_learning_checkpoint(db: AsyncSession, user_id: int) -> dict[str, Any]:
    # Newest copy wins: an older duplicate must not stop learning (the next write removes it).
    result = await db.execute(
        select(UserMemory)
        .where(UserMemory.user_id == user_id, UserMemory.memory_key == CHECKPOINT_KEY)
        .order_by(UserMemory.updated_at.desc(), UserMemory.id.desc())
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if not row:
        return {"last_event_id": 0, "last_event_at": None}
    payload = _json_loads(row.memory_value, {})
    return {
        "last_event_id": int(payload.get("last_event_id") or 0),
        "last_event_at": payload.get("last_event_at"),
        "updated_at": payload.get("updated_at"),
    }


async def _set_learning_checkpoint(
    db: AsyncSession,
    user_id: int,
    *,
    last_event_id: int,
    last_event_at: str | None,
) -> UserMemory:
    payload = {
        "last_event_id": int(last_event_id or 0),
        "last_event_at": last_event_at,
        "updated_at": to_utc_iso(_now()),
    }
    await keep_single_system_memory(db, user_id, CHECKPOINT_KEY)
    return await upsert_agent_memory(
        db,
        user_id,
        memory_key=CHECKPOINT_KEY,
        memory_value=_json_dumps(payload),
        category="system",
        confidence=1.0,
        review_status=CONFIRMED,
        status="ignored",
        source_type="agent_memory_learning",
        source_id=CHECKPOINT_KEY,
        evidence=[{"kind": "checkpoint"}],
        memory_type="semantic",
        lock=True,
        respect_lock=False,
        record_declaration=False,
    )


async def _events_since_checkpoint(db: AsyncSession, user_id: int, last_event_id: int) -> list[LearningEvent]:
    result = await db.execute(
        select(LearningEvent)
        .where(LearningEvent.user_id == user_id, LearningEvent.id > last_event_id)
        .order_by(LearningEvent.id.asc())
        .limit(500)
    )
    return list(result.scalars().all())


def _aggregate_candidates(events: list[LearningEvent]) -> list[dict[str, Any]]:
    """Batch event counters are operational telemetry, never durable learner memories.

    Writing per-batch counts into UserMemory/MemoryDeclaration previously caused every
    6-hour run to emit English internal event-name conflict cards into the user's
    decision queue. Keep event aggregation in analytics/evidence views instead.
    """
    _ = events
    return []


def _subjective_or_raw_candidates(
    events: list[LearningEvent],
    *,
    notes_by_id: dict[int, Note] | None = None,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    outcome_zh = {
        "accepted": "已采纳",
        "completed": "已完成",
        "dismissed": "已忽略",
        "rejected": "已拒绝",
        "later": "稍后处理",
        "snoozed": "稍后处理",
    }
    for event in events:
        payload = _payload(event)
        event_type = event.event_type or ""

        if event_type.startswith("note."):
            note_row = notes_by_id.get(int(event.note_id)) if (notes_by_id and event.note_id) else None
            raw_title = (note_row.title if note_row and note_row.title else None) or payload.get("title")
            raw_content = note_row.content if note_row is not None else payload.get("content")
            if is_noisy_note_signal(raw_title, raw_content):
                continue
            title = _safe_title(raw_title or f"笔记 {event.note_id or event.id}")
            candidates.append(
                {
                    "memory_key": f"agent_note_signal_{event.id}",
                    "memory_value": f"用户新增或更新了笔记：{title}。内容需人工确认后再沉淀为长期偏好或知识状态。",
                    "category": "note_signal",
                    "confidence": 0.55,
                    "review_status": STAGED,
                    "source_type": "learning_event",
                    "source_id": str(event.id),
                    "evidence": [_event_to_evidence(event, include_payload_title=True)],
                }
            )

        if event_type in {"agent.action_feedback", "agent.feedback"}:
            raw_outcome = _safe_title(payload.get("outcome"), 40)
            outcome = outcome_zh.get(raw_outcome.lower(), raw_outcome)
            reason = _safe_title(payload.get("reason_label") or payload.get("reason_code"), 40)
            value = "用户对教练建议给出了反馈"
            if outcome:
                value += f"：{outcome}"
            if reason:
                value += f"（{reason}）"
            value += "。是否代表稳定偏好需人工确认。"
            candidates.append(
                {
                    "memory_key": f"agent_feedback_signal_{event.id}",
                    "memory_value": value,
                    "category": "agent_feedback",
                    "confidence": 0.6,
                    "review_status": STAGED,
                    "source_type": "learning_event",
                    "source_id": str(event.id),
                    "evidence": [_event_to_evidence(event, include_payload_title=False)],
                }
            )

        if event_type in {"goal.created", "goal.updated"} and payload.get("title"):
            title = _safe_title(payload.get("title"))
            candidates.append(
                {
                    "memory_key": f"agent_goal_signal_{event.goal_id or event.id}",
                    "memory_value": f"用户近期关注目标：{title}。",
                    "category": "goal",
                    "confidence": 0.65,
                    "review_status": STAGED,
                    "source_type": "learning_event",
                    "source_id": str(event.id),
                    "evidence": [_event_to_evidence(event, include_payload_title=True)],
                }
            )

    return candidates


async def run_agent_memory_learning(
    db: AsyncSession,
    user_id: int,
    *,
    rebuild_profile: bool = True,
) -> dict[str, Any]:
    """Learn from new events since checkpoint.

    Low-risk aggregate memories are auto-confirmed. Subjective or raw-note-derived
    signals are staged for review. Running with no events is a no-op that still
    ensures the checkpoint row exists.
    """

    checkpoint = await get_learning_checkpoint(db, user_id)
    last_event_id = int(checkpoint.get("last_event_id") or 0)
    events = await _events_since_checkpoint(db, user_id, last_event_id)

    if not events:
        checkpoint_row = await _set_learning_checkpoint(
            db,
            user_id,
            last_event_id=last_event_id,
            last_event_at=checkpoint.get("last_event_at"),
        )
        profile = await rebuild_core_profile(db, user_id) if rebuild_profile else None
        return {
            "ok": True,
            "processed_event_count": 0,
            "scanned_events": 0,
            "auto_confirmed_count": 0,
            "confirmed": 0,
            "staged_count": 0,
            "staged": 0,
            "created": 0,
            "candidate_count": 0,
            "checkpoint": _json_loads(checkpoint_row.memory_value, {}),
            "core_profile": profile,
        }

    observed_events = [event for event in events if not (
        _payload(event).get("demo") or _payload(event).get("simulation")
        or _payload(event).get("record_origin") in {"demo", "simulation"}
        or (event.extra_metadata or {}).get("record_origin") in {"demo", "simulation"}
    )]
    note_ids = sorted({int(e.note_id) for e in observed_events if e.note_id})
    notes_by_id: dict[int, Note] = {}
    if note_ids:
        note_rows = (
            await db.scalars(
                select(Note).where(Note.user_id == user_id, Note.id.in_(note_ids))
            )
        ).all()
        notes_by_id = {int(n.id): n for n in note_rows}
    candidates = _aggregate_candidates(observed_events) + _subjective_or_raw_candidates(
        observed_events,
        notes_by_id=notes_by_id,
    )
    _, _, remaining_decisions = await get_daily_decision_budget(db, user_id)
    auto_confirmed = 0
    staged = 0
    written_ids: list[int] = []
    for candidate in candidates:
        wants_staged = candidate["review_status"] != CONFIRMED
        if wants_staged and remaining_decisions <= 0:
            continue
        row = await upsert_agent_memory(
            db,
            user_id,
            memory_key=candidate["memory_key"],
            memory_value=candidate["memory_value"],
            category=candidate["category"],
            confidence=candidate["confidence"],
            review_status=candidate["review_status"],
            status="active" if candidate["review_status"] == CONFIRMED else "staged",
            source_type=candidate.get("source_type"),
            source_id=candidate.get("source_id"),
            evidence=candidate.get("evidence") or [],
            memory_type="semantic",
        )
        written_ids.append(int(row.id))
        if row.review_status == CONFIRMED:
            auto_confirmed += 1
        else:
            staged += 1
            remaining_decisions = max(0, remaining_decisions - 1)

    newest = events[-1]
    checkpoint_row = await _set_learning_checkpoint(
        db,
        user_id,
        last_event_id=int(newest.id or 0),
        last_event_at=_to_iso(newest.timestamp),
    )
    profile = await rebuild_core_profile(db, user_id) if rebuild_profile else None
    return {
        "ok": True,
        "processed_event_count": len(events),
        "scanned_events": len(events),
        "auto_confirmed_count": auto_confirmed,
        "confirmed": auto_confirmed,
        "staged_count": staged,
        "staged": staged,
        "created": len(written_ids),
        "candidate_count": len(written_ids),
        "memory_ids": written_ids,
        "checkpoint": _json_loads(checkpoint_row.memory_value, {}),
        "core_profile": profile,
    }


async def _run_agent_memory_learning_if_due_in_session(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    interval_hours: int = 6,
) -> dict[str, Any] | None:
    """Check the checkpoint and run the learner inside one database session."""

    current = to_db_utc(now or _now())
    checkpoint = await get_learning_checkpoint(db, user_id)
    updated_at = checkpoint.get("updated_at")
    if updated_at:
        try:
            parsed = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
            last_run = to_db_utc(parsed)
            if current - last_run < timedelta(hours=max(1, interval_hours)):
                return None
        except (TypeError, ValueError, OverflowError):
            # Legacy or malformed checkpoints are treated as due once and then
            # rewritten in canonical UTC format by the successful run.
            pass
    return await run_agent_memory_learning(db, user_id)


async def run_agent_memory_learning_if_due(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    interval_hours: int = 6,
) -> dict[str, Any] | None:
    """Run scheduled memory learning without poisoning the caller transaction.

    Agent pages can request the brief and goal context concurrently. Serialize
    the scheduled learner per user and execute it in a short independent
    transaction. The transaction commits before the advisory/local lock is
    released, so the next waiter observes the refreshed checkpoint instead of
    replaying the same events.
    """

    bind = db.bind
    if bind is None:
        raise RuntimeError("Agent memory learning requires a bound database session")
    engine = bind if isinstance(bind, AsyncEngine) else bind.engine
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # The learner never commits intermediate checkpoints. Use a transaction
    # advisory lock on its own connection, not the separate connection used by
    # long-running sagas. Holding both a lock connection and a learner connection
    # can exhaust the pool even when the caller has not issued a query yet.
    async with _local_lock(MEMORY_LEARNING_LOCK_NAMESPACE, int(user_id)):
        async with session_factory() as learning_db:
            try:
                if is_postgresql(engine):
                    await learning_db.execute(
                        text("SELECT pg_advisory_xact_lock(CAST(:lock_key AS BIGINT))"),
                        {"lock_key": stable_advisory_lock_key(MEMORY_LEARNING_LOCK_NAMESPACE, int(user_id))},
                    )
                result = await _run_agent_memory_learning_if_due_in_session(
                    learning_db,
                    user_id,
                    now=now,
                    interval_hours=interval_hours,
                )
                await learning_db.commit()
                return result
            except BaseException:
                await learning_db.rollback()
                raise
