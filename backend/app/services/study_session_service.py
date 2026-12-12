"""A06 authoritative, user-scoped learning-session lifecycle.

Call session mutations only inside one short user-serialized DB transaction.
GET is intentionally read-only and hides abandoned (>3h idle) sessions.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.pomodoro import Pomodoro
from app.models.session import StudySession
from app.services.review_schedule_identity import ensure_review_schedule
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db


SESSION_IDLE_LIMIT = timedelta(hours=3)
MINIMUM_REVIEW_SECONDS = 5 * 60
FOCUS_CONTINUOUS_WINDOW_MINUTES = 10
FOCUS_MIN_SUBSTANTIVE_TURNS = 2

FOCUS_STATE_IDLE = "idle"
FOCUS_STATE_ACTIVE_SESSION = "active_session"
FOCUS_STATE_FOCUSING = "focusing"
FOCUS_STATE_ON_BREAK = "on_break"
FOCUS_STATE_PAUSED = "paused"
FOCUS_STATE_TIMED_OUT = "timed_out"

FOCUS_DURATION_RANGES: dict[str, tuple[int, int, int]] = {
    "starter": (5, 10, 8),
    "error_analysis": (10, 20, 15),
    "new_concept": (15, 30, 25),
    "practice": (20, 35, 25),
    "complex_practice": (40, 60, 45),
    "general": (15, 30, 25),
}

_TRIVIAL_ACK_MESSAGES = frozenset({
    "ok", "okay", "k", "yes", "no", "hi", "hello", "thanks", "thx", "ty",
    "好的", "好", "嗯", "嗯嗯", "哦", "谢谢", "收到", "明白", "知道了", "行",
})

_EXPLICIT_EXIT_PHRASES = (
    "退出", "不学了", "先不学", "先停一下", "停一下", "暂停", "休息一下",
    "去休息", "换个话题", "切个题", "换个主题", "先到这里", "今天就到这",
    "stop studying", "take a break", "pause focus", "exit focus", "switch topic",
)


def is_explicit_focus_exit_message(text: str | None) -> bool:
    """Detect explicit learner exit/break/topic-switch phrasing without inferring fatigue."""
    cleaned = " ".join(str(text or "").strip().lower().split())
    if not cleaned or len(cleaned) > 60:
        return False
    return any(phrase in cleaned for phrase in _EXPLICIT_EXIT_PHRASES)


def is_substantive_focus_message(text: str | None) -> bool:
    """Return True when a user message reflects substantive problem engagement."""
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return False
    lowered = cleaned.lower().strip(".,!?。！？~～ ")
    if lowered in _TRIVIAL_ACK_MESSAGES:
        return False
    if is_explicit_focus_exit_message(cleaned):
        return False
    if len(lowered) >= 4:
        return True
    return any(ch in cleaned for ch in ("=", "+", "-", "*", "/", "^", "?", "？"))


def classify_study_session_state(
    *,
    has_live_session: bool,
    session_timed_out: bool = False,
    session_is_break: bool = False,
    manual_timer_running: bool = False,
    timer_state: str | None = None,
    pomodoro_timed_out: bool = False,
    has_unsubmitted_input: bool = False,
    continuous_derivation: bool = False,
    explicit_exit: bool = False,
) -> str:
    """Distinguish active_session vs focusing vs on_break vs paused vs timed_out vs idle.

    An open/idle StudySession alone NEVER proves active focus.
    """
    normalized_timer = (timer_state or "").strip().lower()
    if normalized_timer == "break":
        normalized_timer = FOCUS_STATE_ON_BREAK

    if not explicit_exit and (manual_timer_running or has_unsubmitted_input or continuous_derivation):
        return FOCUS_STATE_FOCUSING
    if normalized_timer == FOCUS_STATE_ON_BREAK or session_is_break:
        return FOCUS_STATE_ON_BREAK
    if normalized_timer == FOCUS_STATE_PAUSED:
        return FOCUS_STATE_PAUSED
    if normalized_timer == FOCUS_STATE_TIMED_OUT or pomodoro_timed_out or session_timed_out:
        return FOCUS_STATE_TIMED_OUT
    if explicit_exit:
        return FOCUS_STATE_IDLE
    if has_live_session:
        return FOCUS_STATE_ACTIVE_SESSION
    return FOCUS_STATE_IDLE


def suggest_focus_duration(
    task_kind: str = "general",
    *,
    manual_minutes: int | None = None,
    available_minutes: int | None = None,
    history_minutes: list[int] | None = None,
) -> dict[str, Any]:
    """Flexible rhythm duration suggestion; manual setting always wins and never alters mastery."""
    key = task_kind if task_kind in FOCUS_DURATION_RANGES else "general"
    low, high, default_minutes = FOCUS_DURATION_RANGES[key]
    valid_history = [int(m) for m in (history_minutes or []) if isinstance(m, (int, float)) and m >= 5]
    if len(valid_history) >= 3:
        sorted_hist = sorted(valid_history)
        median = sorted_hist[len(sorted_hist) // 2]
        suggested = max(low, min(high, median))
        source = "history_median"
    else:
        suggested = default_minutes
        source = "default_range"

    if available_minutes is not None and available_minutes > 0:
        suggested = min(suggested, int(available_minutes))

    if manual_minutes is not None and manual_minutes > 0:
        return {
            "minutes": int(manual_minutes),
            "suggested_minutes": int(suggested),
            "manual_override": True,
            "source": "manual_setting",
            "range_min": low,
            "range_max": high,
            "auto_start": False,
            "affects_mastery_evidence": False,
        }

    return {
        "minutes": int(suggested),
        "suggested_minutes": int(suggested),
        "manual_override": False,
        "source": source,
        "range_min": low,
        "range_max": high,
        "auto_start": False,
        "affects_mastery_evidence": False,
    }


def _last_activity(session: StudySession) -> datetime | None:
    return session.last_active_at or session.started_at or session.created_at


def is_session_live(session: StudySession, *, now: datetime | None = None) -> bool:
    if session.ended_at is not None:
        return False
    last = _last_activity(session)
    return last is not None and (now or utc_now_db()) - last < SESSION_IDLE_LIMIT


async def active_session(
    db: AsyncSession, user_id: int, *, now: datetime | None = None,
) -> StudySession | None:
    """Read-only: return current session unless it is already timed out."""
    session = await db.scalar(select(StudySession).where(
        StudySession.user_id == user_id,
        StudySession.ended_at.is_(None),
    ).order_by(StudySession.started_at.desc(), StudySession.id.desc()))
    return session if session and is_session_live(session, now=now) else None


def serialized_session(session: StudySession) -> dict:
    return {
        "id": session.id, "task_id": session.task_id,
        "chapter_id": session.chapter_id, "session_type": session.session_type,
        "started_at": to_utc_iso(session.started_at) if session.started_at else None,
        "ended_at": to_utc_iso(session.ended_at) if session.ended_at else None,
        "last_active_at": to_utc_iso(session.last_active_at) if session.last_active_at else None,
        "end_reason": session.end_reason,
        "summary": session.summary, "ai_feedback": session.ai_feedback,
        "created_at": to_utc_iso(session.created_at) if session.created_at else None,
    }


async def owned_task(
    db: AsyncSession, user_id: int, task_id: int,
) -> Task:
    task = await db.scalar(select(Task).join(
        Goal, Task.goal_id == Goal.id,
    ).where(Task.id == task_id, Goal.user_id == user_id))
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


async def close_active_session(
    db: AsyncSession, user_id: int, session: StudySession, reason: str, *,
    now: datetime | None = None,
) -> None:
    """Already user locked. Closing never directly completes an unconfirmed task."""
    if session.ended_at is not None:
        return
    current = now or utc_now_db()
    last = _last_activity(session) or current
    ended = last if reason == "timeout" else current
    if session.started_at is not None and ended < session.started_at:
        ended = session.started_at
    session.ended_at = ended
    session.last_active_at = last
    session.end_reason = reason

    elapsed = max(0, (ended - (session.started_at or ended)).total_seconds())
    if session.chapter_id is not None and (
        reason in ("completed", "evaluated") or elapsed >= MINIMUM_REVIEW_SECONDS
    ):
        await ensure_review_schedule(
            db, user_id=user_id, item_type="chapter", item_id=int(session.chapter_id),
            scheduled_date=ended + timedelta(days=1), interval_days=1,
            ease_factor=250, repetitions=0, status="pending",
        )
    await db.flush()


async def start_task_session(
    db: AsyncSession, user_id: int, task_id: int, *,
    session_type: str = "new_learning", source: str = "goals",
    now: datetime | None = None,
    already_locked: bool = False,
) -> tuple[StudySession, Task, dict | None]:
    """Exclusive active session; switching task ends previous but does not complete it."""
    if not already_locked:
        await lock_user_mutation(db, user_id)
    current = now or utc_now_db()
    task = await owned_task(db, user_id, task_id)
    if task.status == "completed":
        raise HTTPException(409, "任务已完成，不能再开始本任务")
    previous = await db.scalar(select(StudySession).where(
        StudySession.user_id == user_id,
        StudySession.ended_at.is_(None),
    ).order_by(StudySession.started_at.desc(), StudySession.id.desc()))
    ended_info = None
    if previous:
        if is_session_live(previous, now=current) and previous.task_id == task.id:
            previous.last_active_at = current
            await db.flush()
            await db.refresh(task)
            return previous, task, None
        former_task_id = previous.task_id
        former_title = None
        if former_task_id:
            former_title = await db.scalar(select(Task.title).where(
                Task.id == former_task_id,
            ))
        reason = "switched" if is_session_live(previous, now=current) else "timeout"
        await close_active_session(db, user_id, previous, reason, now=current)
        ended_info = {
            "id": int(previous.id), "task_id": former_task_id,
            "task_title": former_title or "",
            "end_reason": reason,
        }
    session = StudySession(
        user_id=user_id, task_id=task.id, chapter_id=task.chapter_id,
        session_type=session_type, started_at=current, last_active_at=current,
    )
    db.add(session)
    if task.status == "pending":
        task.status = "in_progress"
    await db.flush()
    await db.refresh(session)
    await db.refresh(task)
    from app.services.coach_proactivity_service import refresh_proactivity_schedule
    await refresh_proactivity_schedule(db, user_id, now=current)
    return session, task, ended_info


async def touch_active_session(
    db: AsyncSession, user_id: int, session_id: int,
    *, now: datetime | None = None, already_locked: bool = False,
) -> StudySession:
    if not already_locked:
        await lock_user_mutation(db, user_id)
    session = await db.scalar(select(StudySession).where(
        StudySession.id == session_id, StudySession.user_id == user_id,
    ))
    current = now or utc_now_db()
    if not session or not is_session_live(session, now=current):
        raise HTTPException(409, {
            "code": "STUDY_SESSION_ENDED",
            "message": "这段学习已经结束或超时",
        })
    session.last_active_at = current
    await db.flush()
    return session


async def expire_inactive_sessions(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Worker call: close stale active rows using last activity, not wall clock now."""
    current = now or utc_now_db()
    # Discover identifiers read-only, then acquire the user lock before rechecking.
    candidates = (await db.execute(select(
        StudySession.id, StudySession.user_id,
    ).where(
        StudySession.ended_at.is_(None),
        StudySession.last_active_at <= current - SESSION_IDLE_LIMIT,
    ).order_by(StudySession.user_id, StudySession.id))).all()
    if candidates:
        await db.rollback()  # release the read transaction before user writes
    expired = 0
    for session_id, user_id in candidates:
        await lock_user_mutation(db, user_id)
        row = await db.get(StudySession, session_id, populate_existing=True)
        if row and not is_session_live(row, now=current):
            await close_active_session(db, user_id, row, "timeout", now=current)
            expired += 1
        await db.commit()
    return expired


async def session_task_context(
    db: AsyncSession, user_id: int, session: StudySession,
) -> dict:
    result = await db.execute(select(
        Task.title,
        Task.chapter_id,
        func.coalesce(Chapter.material_id, Goal.material_id).label("material_id"),
        Chapter.title.label("chapter_title"),
        Material.title.label("material_title"),
    ).join(Goal, Goal.id == Task.goal_id)
     .outerjoin(Chapter, Chapter.id == Task.chapter_id)
     .outerjoin(Material, Material.id == func.coalesce(Chapter.material_id, Goal.material_id))
     .where(Task.id == session.task_id, Goal.user_id == user_id))
    row = result.one_or_none()
    if not row:
        return {
            "id": session.task_id, "title": "",
            "chapter_id": session.chapter_id, "chapter_title": None,
            "material_id": None, "material_title": None,
        }
    return {
        "id": session.task_id, "title": row.title,
        "chapter_id": row.chapter_id,
        "chapter_title": row.chapter_title,
        "material_id": row.material_id,
        "material_title": row.material_title,
    }


async def session_recap(
    db: AsyncSession, user_id: int, session: StudySession,
) -> dict:
    stop = session.ended_at or utc_now_db()
    start = session.started_at or stop
    minutes = round(max(0, (stop - start).total_seconds()) / 60, 1)
    pomodoros = int(await db.scalar(select(func.count(Pomodoro.id)).where(
        Pomodoro.user_id == user_id,
        Pomodoro.session_id == session.id,
        Pomodoro.completed.is_(True),
    )) or 0)
    focus_minutes = float(await db.scalar(select(func.coalesce(func.sum(Pomodoro.actual_duration), 0)).where(
        Pomodoro.user_id == user_id, Pomodoro.session_id == session.id,
        Pomodoro.completed.is_(True),
    )) or 0)
    turns = await db.execute(select(ChatTurn.conversation_id).where(
        ChatTurn.user_id == user_id, ChatTurn.study_session_id == session.id,
    ).order_by(ChatTurn.updated_at.desc(), ChatTurn.id.desc()))
    ids = list(turns.scalars())
    from app.services.evaluation_service import latest_session_evaluation
    evaluation = await latest_session_evaluation(db, user_id, int(session.id))
    return {
        "minutes": minutes, "focus_minutes": focus_minutes,
        "pomodoros": pomodoros, "chat_turns": len(ids),
        "conversation_id": next((item for item in ids if item), None),
        "evaluation": evaluation, "end_reason": session.end_reason,
    }


async def evaluate_focus_protection(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    conversation_id: int | None = None,
    has_unsubmitted_input: bool = False,
    timer_state: str | None = None,
    explicit_exit: bool = False,
    topic_switched: bool = False,
    submitted: bool = False,
    continuous_window_minutes: int = FOCUS_CONTINUOUS_WINDOW_MINUTES,
    min_substantive_turns: int = FOCUS_MIN_SUBSTANTIVE_TURNS,
) -> dict[str, Any]:
    """Evaluate owner-scoped focus protection (C16, C20).

    Protected when:
    (a) a manual Pomodoro/focus timer is actively running (not paused/break/timed_out), OR
    (b) `has_unsubmitted_input=True`, OR
    (c) without a timer, the same non-archived conversation had >= 2 substantive user
        interactions within the last 10 minutes (expires 10 min after last substantive turn,
        or immediately upon explicit exit, topic switch, submission, or account switch).

    An open/idle StudySession alone NEVER proves focus. Typing speed, silence, and
    wrong answers are NEVER treated as fatigue.
    """
    current = to_db_utc(now) if now is not None else utc_now_db()
    window_minutes = max(1, int(continuous_window_minutes))
    required_turns = max(1, int(min_substantive_turns))
    normalized_timer = (timer_state or "").strip().lower()
    if normalized_timer == "break":
        normalized_timer = FOCUS_STATE_ON_BREAK

    latest_open_session = await db.scalar(
        select(StudySession)
        .where(StudySession.user_id == user_id, StudySession.ended_at.is_(None))
        .order_by(StudySession.started_at.desc(), StudySession.id.desc())
    )
    session_live = bool(latest_open_session and is_session_live(latest_open_session, now=current))
    session_timed_out = bool(latest_open_session is not None and not session_live)
    session_is_break = bool(session_live and (latest_open_session.session_type or "").lower() == "break")

    open_pomodoro = await db.scalar(
        select(Pomodoro)
        .where(
            Pomodoro.user_id == user_id,
            Pomodoro.ended_at.is_(None),
            Pomodoro.completed.is_(False),
            Pomodoro.stop_reason.is_(None),
        )
        .order_by(Pomodoro.started_at.desc(), Pomodoro.id.desc())
    )
    pomo_note = (open_pomodoro.note or "").strip().lower() if open_pomodoro else ""
    if not normalized_timer and pomo_note in (FOCUS_STATE_PAUSED, FOCUS_STATE_ON_BREAK, "break"):
        normalized_timer = FOCUS_STATE_ON_BREAK if pomo_note == "break" else pomo_note

    manual_timer_running = False
    pomodoro_timed_out = False
    pomo_expires_at: datetime | None = None

    if normalized_timer in (FOCUS_STATE_PAUSED, FOCUS_STATE_ON_BREAK, FOCUS_STATE_TIMED_OUT):
        manual_timer_running = False
        pomodoro_timed_out = normalized_timer == FOCUS_STATE_TIMED_OUT
    elif normalized_timer == FOCUS_STATE_FOCUSING and not explicit_exit:
        manual_timer_running = True
    elif open_pomodoro is not None and open_pomodoro.started_at is not None:
        started_at = to_db_utc(open_pomodoro.started_at)
        planned_minutes = float(open_pomodoro.planned_duration or open_pomodoro.duration or 25.0)
        expected_end = started_at + timedelta(minutes=max(1.0, planned_minutes))
        if current > expected_end:
            pomodoro_timed_out = True
        elif started_at <= current <= expected_end and not explicit_exit:
            manual_timer_running = True
            pomo_expires_at = expected_end

    # Continuous substantive interaction check on the same main conversation.
    substantive_turn_count = 0
    continuous_derivation = False
    continuous_expires_at: datetime | None = None
    active_conversation_id: int | None = conversation_id
    exited_by_message = False
    switched_conversation = False

    if not explicit_exit and not topic_switched and not submitted:
        # Look back 2 * window_minutes so that when Turn 1 and Turn 2 occurred within
        # `window_minutes` of each other, protection stays active for the full
        # `window_minutes` after Turn 2 (the last substantive turn).
        query_cutoff = current - timedelta(minutes=window_minutes * 2)
        recent_rows = (
            await db.execute(
                select(ChatMessage.conversation_id, ChatMessage.content, ChatMessage.created_at)
                .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
                .where(
                    ChatConversation.user_id == user_id,
                    ChatConversation.is_archived.is_(False),
                    ChatMessage.role == "user",
                    ChatMessage.status.in_(("completed", "interrupted")),
                    ChatMessage.created_at > query_cutoff,
                    ChatMessage.created_at <= current,
                )
                .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
                .limit(20)
            )
        ).all()

        if recent_rows:
            latest_conv_id = int(recent_rows[0][0])
            latest_any_at = to_db_utc(recent_rows[0][2]) if recent_rows[0][2] is not None else None
            if (
                conversation_id is not None
                and latest_conv_id != conversation_id
                and latest_any_at is not None
                and latest_any_at > current - timedelta(minutes=window_minutes)
            ):
                switched_conversation = True
            else:
                target_conv_id = conversation_id if conversation_id is not None else latest_conv_id
                active_conversation_id = target_conv_id
                latest_substantive_at: datetime | None = None
                for idx, (msg_conv_id, content, created_at) in enumerate(recent_rows):
                    if int(msg_conv_id) != target_conv_id:
                        break
                    msg_time = to_db_utc(created_at) if created_at is not None else None
                    if idx == 0 and is_explicit_focus_exit_message(content):
                        exited_by_message = True
                        break
                    if not is_substantive_focus_message(content) or msg_time is None:
                        continue
                    if latest_substantive_at is None:
                        # Last substantive turn must still be within `window_minutes` of `current`.
                        if msg_time <= current - timedelta(minutes=window_minutes):
                            break
                        latest_substantive_at = msg_time
                        substantive_turn_count = 1
                    else:
                        # Earlier substantive turns must be within `window_minutes` of the latest turn.
                        if msg_time < latest_substantive_at - timedelta(minutes=window_minutes):
                            break
                        substantive_turn_count += 1
                if (
                    not exited_by_message
                    and substantive_turn_count >= required_turns
                    and latest_substantive_at is not None
                ):
                    candidate_expiry = latest_substantive_at + timedelta(minutes=window_minutes)
                    if current < candidate_expiry:
                        continuous_derivation = True
                        continuous_expires_at = candidate_expiry

    effective_exit = explicit_exit or exited_by_message
    effective_topic_switched = topic_switched or switched_conversation

    reasons: list[str] = []
    if manual_timer_running and not effective_exit:
        reasons.append("manual_pomodoro_running")
    if has_unsubmitted_input and not effective_exit:
        reasons.append("unsubmitted_input")
    if continuous_derivation and not effective_exit:
        reasons.append("continuous_derivation")

    protected = bool(reasons)
    state = classify_study_session_state(
        has_live_session=session_live,
        session_timed_out=session_timed_out,
        session_is_break=session_is_break,
        manual_timer_running=manual_timer_running,
        timer_state=normalized_timer,
        pomodoro_timed_out=pomodoro_timed_out,
        has_unsubmitted_input=has_unsubmitted_input and not effective_exit,
        continuous_derivation=continuous_derivation,
        explicit_exit=effective_exit,
    )

    if protected:
        reason = reasons[0]
    elif effective_exit:
        reason = "explicit_exit"
    elif state == FOCUS_STATE_ON_BREAK:
        reason = "on_break"
    elif state == FOCUS_STATE_PAUSED:
        reason = "paused"
    elif state == FOCUS_STATE_TIMED_OUT:
        reason = "timed_out"
    elif submitted:
        reason = "submitted"
    elif effective_topic_switched:
        reason = "topic_switched"
    elif state == FOCUS_STATE_ACTIVE_SESSION:
        reason = "active_session_not_focusing"
    else:
        reason = "idle"

    expiry_candidates = [dt for dt in (pomo_expires_at, continuous_expires_at) if dt is not None]
    expires_at = max(expiry_candidates) if expiry_candidates else None

    return {
        "protected": protected,
        "state": state,
        "reason": reason,
        "reasons": reasons,
        "user_id": int(user_id),
        "session_id": int(latest_open_session.id) if (latest_open_session and session_live) else None,
        "pomodoro_id": int(open_pomodoro.id) if (open_pomodoro and manual_timer_running) else None,
        "conversation_id": active_conversation_id,
        "substantive_turn_count": substantive_turn_count,
        "has_active_session": session_live,
        "has_unsubmitted_input": bool(has_unsubmitted_input),
        "expires_at": to_utc_iso(expires_at) if expires_at else None,
        "evaluated_at": to_utc_iso(current),
        "allow_user_initiated": True,
        "allow_user_alarm": True,
        "allow_save_error_feedback": True,
        "fatigue_inferred": False,
    }
