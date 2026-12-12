"""Persistent, tenant-scoped friction feedback and G3 micro-start selection.

Never writes ability evidence and never labels the learner "low motivation".
"""
from datetime import datetime, timedelta
import re
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.outcome import OutcomeRetest
from app.models.coach import CoachNudge, CoachPreference
from app.models.learning_event import LearningEvent
from app.services.coach_time_service import is_quiet_time
from app.services.learning_closure import is_spoiler_leak
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.learning_recommendation_service import compute_active_focus
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

FRICTION_ESCAPE_COOLDOWN_HOURS = 48
GLOBAL_ICEBREAKER_COMMITMENT_ID = "icebreaker:global"
ACTION_EVENTS = {
    "escape_used": CanonicalEventType.COACH_FRICTION_ESCAPE_USED,
    "opt_out": CanonicalEventType.COACH_FRICTION_OPT_OUT,
    "confirm_obstacle": CanonicalEventType.COACH_FRICTION_CONFIRMED,
}

MICRO_SOURCE_ORDER = (
    "checkpoint",
    "learned_case",
    "due_short_card",
    "prepared_check",
    "direct_question",
)
NON_PROGRESS_INTERACTIONS = frozenset({
    "opened",
    "open",
    "viewed",
    "view",
    "skipped",
    "skip",
    "read_only",
    "readonly",
    "acknowledged",
    "ack",
    "timer_only",
    "clicked",
    "click",
    "dismissed",
    "dismiss",
})
_READ_ONLY_PATTERNS = (
    re.compile(r"(?:今天|先|就)?只看(?:个)?例子", re.IGNORECASE),
    re.compile(r"累.{0,6}还想看", re.IGNORECASE),
    re.compile(r"不(?:想)?(?:答题|做题|测试).{0,6}只看", re.IGNORECASE),
    re.compile(r"\b(?:read\s*only|example\s*only|just\s+read)\b", re.IGNORECASE),
)
_OPT_OUT_PATTERNS = (
    re.compile(r"(?:关闭|停用|不要|别再发?).{0,6}破冰", re.IGNORECASE),
    re.compile(r"(?:别再|不要再)(?:这样)?提醒", re.IGNORECASE),
    re.compile(r"关闭这类(?:建议|提醒)", re.IGNORECASE),
)


def counts_as_real_attempt(interaction: str | None) -> bool:
    """Opening, skipping, read-only browsing, or starting a timer never count as an attempt."""
    kind = str(interaction or "").strip().casefold()
    return bool(kind) and kind not in NON_PROGRESS_INTERACTIONS


def counts_as_verified_progress(
    interaction: str | None,
    *,
    independent: bool = False,
    assisted: bool = False,
    read_only: bool = False,
) -> bool:
    """Only an unassisted, independent real attempt can count as verified progress."""
    if read_only or assisted or not independent:
        return False
    return counts_as_real_attempt(interaction)


def detect_read_only_request(text: str | None) -> bool:
    """Detect learner requests to only read a familiar short example without quizzing."""
    raw = str(text or "").strip()
    return bool(raw) and any(p.search(raw) for p in _READ_ONLY_PATTERNS)


def detect_explicit_opt_out(text: str | None) -> bool:
    """Detect explicit learner opt-out of icebreaker prompts across channels."""
    raw = str(text or "").strip()
    return bool(raw) and any(p.search(raw) for p in _OPT_OUT_PATTERNS)


def _clean_micro_text(value: Any, max_chars: int = 120) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _is_reserved_or_spoiler(
    item: dict[str, Any],
    *,
    reserved_retest_ids: set[int],
    reserved_question_ids: set[int],
    spoiler_texts: Sequence[str],
) -> bool:
    kind = str(item.get("kind") or item.get("type") or "").strip().casefold()
    if item.get("is_reserved_retest") is True or kind in {"take_retest", "formal_retest", "retest"}:
        return True
    if item.get("reveals_solution") is True or item.get("is_spoiler") is True:
        return True
    retest_id = item.get("retest_id")
    if retest_id is not None:
        try:
            if int(retest_id) in reserved_retest_ids:
                return True
        except (TypeError, ValueError):
            pass
    question_id = item.get("question_id")
    if question_id is not None:
        try:
            if int(question_id) in reserved_question_ids:
                return True
        except (TypeError, ValueError):
            pass
    check_text = " ".join(
        str(item.get(k) or "")
        for k in ("title", "prompt", "excerpt", "hint", "answer_preview", "solution")
    )
    if check_text.strip() and is_spoiler_leak(check_text, spoiler_texts):
        return True
    return False


def _default_micro_prompt(source: str, title: str, *, read_only: bool) -> str:
    if read_only:
        return f"先看一个熟悉的短例子回顾「{title}」，不用作答，看完随时可停。"
    if source == "checkpoint":
        return f"从上次断点接上「{title}」：先不翻资料，用 1 句话说说最关键的一步或差别。"
    if source == "learned_case":
        return f"看一个已学过的「{title}」小例子：1 分钟内判断哪里容易混淆、关键差别是什么？"
    if source == "due_short_card":
        return f"用 1 分钟先回忆这张到期短卡「{title}」，答完给一句具体反馈即可停止。"
    if source == "prepared_check":
        return f"用 1 分钟完成这道准备好的短检查「{title}」（只补关键一步，做完即可停）。"
    return "把你此刻最想弄清的一句话问题或一段材料发给我，我们直接从一个最小例子开始。"


def _direct_question_candidate(*, topic_hint: str | None = None, read_only: bool = False) -> dict[str, Any]:
    clean_hint = _clean_micro_text(topic_hint, 48)
    title = f"直接提问：{clean_hint}" if clean_hint else "直接提一个问题开始"
    prompt = (
        f"直接围绕「{clean_hint}」看一个最小例子，无需先建计划或开计时器。"
        if clean_hint and read_only
        else (
            f"围绕「{clean_hint}」，先说说你最卡住的那一句或直接让我给一个最小例子。"
            if clean_hint
            else "直接发一句你想弄清的问题或一小段材料，我们从一个最小例子开始，不用先建计划。"
        )
    )
    return {
        "source": "direct_question",
        "title": title,
        "topic": clean_hint or None,
        "prompt": prompt,
        "min_minutes": 1,
        "expected_output": "仅看一个最小例子，不强迫作答" if read_only else "一句你想弄清的问题或一小段材料",
        "feedback_mode": "none" if read_only else "direct_response",
        "stop_point": "看完这个最小例子就可以停" if read_only else "弄清这一个小问题后就可以直接停",
        "route": "/coach",
        "timer_optional": True,
        "chain_next_question": False,
        "read_only": bool(read_only),
        "verification_mode": "practice_only",
        "counts_as_verified_progress": False,
        "counts_as_independent": False,
        "item_id": None,
    }


def select_micro_start_candidate(
    candidates: Sequence[dict[str, Any]],
    *,
    reserved_retest_ids: Sequence[int] = (),
    reserved_question_ids: Sequence[int] = (),
    spoiler_texts: Sequence[str] = (),
    available_minutes: int = 1,
    read_only: bool = False,
    opted_out: bool = False,
    topic_hint: str | None = None,
) -> dict[str, Any] | None:
    """Pick one real-content micro-start item (timer strictly optional).

    Priority: valid checkpoint -> learned case -> due short card -> prepared check.
    Strictly excludes reserved formal retests and spoiler items; falls back to
    another safe topic or a direct-question entry when no safe history exists.
    """
    if opted_out:
        return None

    reserved_retests = {int(x) for x in reserved_retest_ids if x is not None}
    reserved_questions = {int(x) for x in reserved_question_ids if x is not None}
    source_rank = {name: idx for idx, name in enumerate(MICRO_SOURCE_ORDER)}
    if read_only:
        source_rank = {
            "learned_case": 0,
            "checkpoint": 1,
            "due_short_card": 2,
            "prepared_check": 3,
            "direct_question": 4,
        }

    safe_items: list[tuple[int, int, dict[str, Any]]] = []
    for idx, raw in enumerate(candidates or ()):
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or "").strip().casefold()
        if source not in source_rank or source == "direct_question":
            continue
        if _is_reserved_or_spoiler(
            raw,
            reserved_retest_ids=reserved_retests,
            reserved_question_ids=reserved_questions,
            spoiler_texts=spoiler_texts,
        ):
            continue
        min_minutes = int(raw.get("min_minutes") or 1)
        if available_minutes > 0 and min_minutes > max(available_minutes, 1):
            continue
        title = _clean_micro_text(raw.get("title") or raw.get("topic") or raw.get("next_lesson"), 56)
        if not title:
            continue
        safe_items.append((source_rank[source], idx, raw))

    if not safe_items:
        return _direct_question_candidate(topic_hint=topic_hint, read_only=read_only)

    safe_items.sort(key=lambda pair: (pair[0], pair[1]))
    chosen = safe_items[0][2]
    source = str(chosen.get("source") or "").strip().casefold()
    title = _clean_micro_text(chosen.get("title") or chosen.get("topic") or chosen.get("next_lesson"), 56)
    prompt = _clean_micro_text(chosen.get("prompt"), 140) or _default_micro_prompt(
        source, title, read_only=read_only
    )
    if read_only and not chosen.get("read_only_prompt"):
        prompt = _default_micro_prompt(source, title, read_only=True)
    elif read_only and chosen.get("read_only_prompt"):
        prompt = _clean_micro_text(chosen.get("read_only_prompt"), 140)

    min_minutes = max(1, min(int(chosen.get("min_minutes") or 1), max(1, available_minutes)))
    route = str(chosen.get("route") or "").strip()
    if not route:
        if source == "due_short_card":
            route = "/review"
        elif chosen.get("conversation_id"):
            route = f"/conversations/{chosen['conversation_id']}"
        elif chosen.get("task_id"):
            route = f"/practice/{chosen['task_id']}"
        else:
            route = "/coach"

    return {
        "source": source,
        "title": title,
        "topic": _clean_micro_text(chosen.get("topic") or title, 48) or None,
        "prompt": prompt,
        "min_minutes": min_minutes,
        "expected_output": (
            "仅阅读这个短例子，无需作答"
            if read_only
            else _clean_micro_text(
                chosen.get("expected_output")
                or ("一句核心回忆或关键差别判断" if min_minutes <= 1 else "一次简短尝试加一次对照修正"),
                80,
            )
        ),
        "feedback_mode": (
            "none"
            if read_only
            else _clean_micro_text(chosen.get("feedback_mode") or "specific_factual_feedback", 48)
        ),
        "stop_point": (
            "看完这个例子就可以停，不追问"
            if read_only
            else _clean_micro_text(
                chosen.get("stop_point") or "收到针对这一次回答的反馈后即可停止，不连续出题",
                80,
            )
        ),
        "route": route,
        "timer_optional": True,
        "chain_next_question": False,
        "read_only": bool(read_only),
        "verification_mode": "practice_only",
        "counts_as_verified_progress": False,
        "counts_as_independent": False,
        "item_id": chosen.get("item_id") or chosen.get("card_id") or chosen.get("task_id") or chosen.get("conversation_id"),
    }


def build_micro_start_from_snapshot(
    snapshot: dict[str, Any] | None,
    event: dict[str, Any] | None,
    *,
    available_minutes: int = 1,
    default_topic: str | None = None,
) -> dict[str, Any] | None:
    """Extract real study candidates from a Coach skill snapshot without pushing a timer."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    ev = event if isinstance(event, dict) else {}
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    text = str(payload.get("text") or payload.get("message") or "").strip()

    friction_meta = snap.get("friction") if isinstance(snap.get("friction"), dict) else {}
    opted_out = bool(
        snap.get("friction_opted_out")
        or snap.get("icebreaker_opted_out")
        or friction_meta.get("opted_out")
        or payload.get("opted_out")
        or detect_explicit_opt_out(text)
    )
    if opted_out:
        return None

    read_only = bool(payload.get("read_only") or snap.get("read_only") or detect_read_only_request(text))
    reserved_retest_ids = list(snap.get("reserved_retest_ids") or payload.get("reserved_retest_ids") or ())
    reserved_question_ids = list(snap.get("reserved_question_ids") or payload.get("reserved_question_ids") or ())
    spoiler_texts = list(snap.get("spoiler_texts") or payload.get("spoiler_texts") or ())

    candidates: list[dict[str, Any]] = []
    for raw in snap.get("micro_candidates") or ():
        if isinstance(raw, dict):
            candidates.append(raw)

    # 1. Valid resumable checkpoint / handoff
    handoff = snap.get("handoff") or snap.get("checkpoint")
    if isinstance(handoff, dict):
        card = handoff.get("handoff") if isinstance(handoff.get("handoff"), dict) else handoff
        next_step = _clean_micro_text(card.get("next_step"), 120)
        next_lesson = _clean_micro_text(card.get("next_lesson") or card.get("stage") or card.get("title"), 56)
        if next_step or next_lesson:
            candidates.append({
                "source": "checkpoint",
                "title": next_lesson or next_step[:36],
                "topic": next_lesson or None,
                "prompt": next_step or _default_micro_prompt("checkpoint", next_lesson, read_only=read_only),
                "min_minutes": 1,
                "route": handoff.get("continue_route") or card.get("route") or "/coach",
                "conversation_id": handoff.get("conversation_id"),
                "retest_id": handoff.get("retest_id"),
                "is_reserved_retest": bool(handoff.get("is_reserved_retest")),
            })

    # 2. Learned cases
    for item in snap.get("learned_cases") or ():
        if isinstance(item, dict):
            candidates.append({
                "source": "learned_case",
                "title": item.get("title") or item.get("concept") or item.get("topic"),
                "topic": item.get("topic") or item.get("concept") or item.get("title"),
                "prompt": item.get("prompt"),
                "read_only_prompt": item.get("read_only_prompt") or item.get("example"),
                "min_minutes": int(item.get("min_minutes") or 1),
                "route": item.get("route") or "/coach",
                "retest_id": item.get("retest_id"),
                "question_id": item.get("question_id"),
                "is_reserved_retest": bool(item.get("is_reserved_retest")),
                "reveals_solution": bool(item.get("reveals_solution") or item.get("is_spoiler")),
            })

    # 3. Due short cards / due review items
    review = snap.get("review") if isinstance(snap.get("review"), dict) else {}
    due_items = review.get("due_review_items") or review.get("due_cards") or []
    for item in due_items:
        if isinstance(item, dict):
            candidates.append({
                "source": "due_short_card",
                "title": item.get("title") or item.get("front") or item.get("knowledge_point") or "到期短卡",
                "topic": item.get("knowledge_point") or item.get("title"),
                "prompt": item.get("prompt") or item.get("front"),
                "min_minutes": int(item.get("min_minutes") or 1),
                "route": item.get("route") or "/review",
                "card_id": item.get("card_id") or item.get("id"),
                "retest_id": item.get("retest_id"),
                "question_id": item.get("question_id"),
                "is_reserved_retest": bool(item.get("is_reserved_retest")),
                "reveals_solution": bool(item.get("reveals_solution") or item.get("is_spoiler")),
            })
    due_count = int(review.get("due_review_count") or 0)
    if due_count > 0 and not due_items:
        candidates.append({
            "source": "due_short_card",
            "title": "最旧的 1 条到期短卡",
            "prompt": "只做最旧的 1 条到期回忆，答完看一眼反馈就可以停，不要求清空积压。",
            "min_minutes": 1,
            "route": "/review",
        })

    # 4. Prepared checks or concrete study tasks (never forced timer!)
    for item in snap.get("prepared_checks") or ():
        if isinstance(item, dict):
            candidates.append({
                "source": "prepared_check",
                "title": item.get("title") or item.get("topic"),
                "topic": item.get("topic") or item.get("title"),
                "prompt": item.get("prompt") or item.get("question"),
                "min_minutes": int(item.get("min_minutes") or 1),
                "route": item.get("route") or "/coach",
                "question_id": item.get("question_id"),
                "retest_id": item.get("retest_id"),
                "is_reserved_retest": bool(item.get("is_reserved_retest")),
                "reveals_solution": bool(item.get("reveals_solution") or item.get("is_spoiler")),
            })

    tasks = snap.get("tasks") if isinstance(snap.get("tasks"), dict) else {}
    for bucket in (tasks.get("today_tasks") or (), tasks.get("overdue_tasks") or ()):
        for task in bucket:
            if not isinstance(task, dict):
                continue
            title = _clean_micro_text(task.get("title"), 48)
            if not title:
                continue
            tid = task.get("id")
            candidates.append({
                "source": "prepared_check",
                "title": title,
                "topic": title,
                "prompt": f"先用 1 分钟围绕「{title}」做一次简短回忆或补出关键一步（不要求开计时器，做完可停）。",
                "min_minutes": 1,
                "route": task.get("route") or (f"/practice/{tid}" if tid else "/coach"),
                "task_id": tid,
                "retest_id": task.get("retest_id"),
                "is_reserved_retest": bool(task.get("is_reserved_retest")),
            })

    if default_topic:
        topic_hint = default_topic
    else:
        topic_hint = _clean_micro_text(payload.get("task_name") or payload.get("task") or payload.get("topic"), 48) or None

    return select_micro_start_candidate(
        candidates,
        reserved_retest_ids=reserved_retest_ids,
        reserved_question_ids=reserved_question_ids,
        spoiler_texts=spoiler_texts,
        available_minutes=available_minutes,
        read_only=read_only,
        opted_out=False,
        topic_hint=topic_hint,
    )


async def friction_blocks(db: AsyncSession, user_id: int, now: datetime) -> dict[str, str]:
    """An opt-out is tied to the commitment, not the presenting skill or channel."""
    moment = to_db_utc(now)
    rows = await db.execute(select(LearningEvent.event_type, LearningEvent.event_data).where(
        LearningEvent.user_id == user_id, LearningEvent.source == "coach", LearningEvent.timestamp <= moment,
        (LearningEvent.event_type == ACTION_EVENTS["opt_out"]) |
        ((LearningEvent.event_type == ACTION_EVENTS["escape_used"]) &
         (LearningEvent.timestamp > moment - timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS)))))
    blocked = {}
    for event_type, data in rows:
        cid = (data or {}).get("commitment_id")
        if cid:
            if event_type == ACTION_EVENTS["opt_out"]:
                blocked[cid] = "commitment_opted_out"
            else:
                blocked.setdefault(cid, "commitment_cooldown")
    return blocked


async def record_friction_action(db: AsyncSession, user_id: int, *, commitment_id: str,
                                 action: str, goal_id: int | None = None,
                                 mode: str | None = None, reason: str | None = None,
                                 now: datetime | None = None) -> dict:
    if action not in ACTION_EVENTS:
        raise ValueError("Invalid friction action")
    if mode not in (None, "1min", "alt"):
        raise ValueError("Invalid escape mode")
    match = re.fullmatch(r"(task|retest):([1-9][0-9]*)", commitment_id)
    if not match:
        raise ValueError("Invalid commitment_id")
    await lock_user_mutation(db, user_id)
    kind, ident = match[1], int(match[2])
    if kind == "task":
        row = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
            Goal.user_id == user_id, Task.id == ident))
    else:
        row = await db.scalar(select(OutcomeRetest).where(
            OutcomeRetest.user_id == user_id, OutcomeRetest.id == ident))
    if row is None:
        raise ValueError("Commitment not found")
    if goal_id is not None:
        goal = await db.scalar(select(Goal).where(Goal.user_id == user_id, Goal.id == goal_id))
        if goal is None or row.goal_id != goal_id:
            raise ValueError("Goal not found or does not match commitment")
    current = to_db_utc(now) if now else utc_now_db()
    payload = {"commitment_id": commitment_id, "goal_id": row.goal_id,
               "action": action, "mode": mode}
    if action == "confirm_obstacle":
        payload["reason"] = (reason or "")[:200]
    await record_learning_event(db, user_id, ACTION_EVENTS[action], source="coach",
                                event_category="coach", payload=payload, occurred_at=current)
    result = {"ok": True, "commitment_id": commitment_id, "action": action}
    if action == "escape_used":
        result["cooldown_until"] = to_utc_iso(current + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS))
    elif action == "opt_out":
        result["opted_out"] = True
    else:
        result["state"] = "confirmed"
    return result


async def record_icebreaker_opt_out(
    db: AsyncSession,
    user_id: int,
    *,
    channel: str = "all",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist cross-channel icebreaker opt-out without labeling the learner."""
    await lock_user_mutation(db, user_id)
    current = to_db_utc(now) if now else utc_now_db()
    await record_learning_event(
        db,
        user_id,
        ACTION_EVENTS["opt_out"],
        source="coach",
        event_category="coach",
        payload={
            "commitment_id": GLOBAL_ICEBREAKER_COMMITMENT_ID,
            "scope": "global",
            "channel": channel,
            "action": "opt_out",
        },
        occurred_at=current,
    )
    return {
        "ok": True,
        "commitment_id": GLOBAL_ICEBREAKER_COMMITMENT_ID,
        "action": "opt_out",
        "opted_out": True,
        "channel": channel,
    }


async def is_icebreaker_opted_out(
    db: AsyncSession,
    user_id: int,
    *,
    commitment_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Return True if either global cross-channel or commitment-specific opt-out is active."""
    moment = to_db_utc(now) if now else utc_now_db()
    blocks = await friction_blocks(db, user_id, moment)
    if blocks.get(GLOBAL_ICEBREAKER_COMMITMENT_ID) == "commitment_opted_out":
        return True
    if commitment_id and blocks.get(commitment_id) == "commitment_opted_out":
        return True
    return False


async def evaluate_commitment_friction(db: AsyncSession, user_id: int, *,
                                        goal, task, retest, primary: dict,
                                        moment: datetime) -> dict:
    moment = to_db_utc(moment)
    cid = primary.get("commitment_id")
    none = {"state": "none", "commitment_id": cid, "allow_one_minute_escape": False,
            "opted_out": False, "cooldown_until": None, "reason": ""}
    if not goal or not cid:
        return none
    events = list(await db.scalars(select(LearningEvent).where(
        LearningEvent.user_id == user_id, LearningEvent.timestamp <= moment,
        LearningEvent.event_type.in_(tuple(ACTION_EVENTS.values())),
        ((LearningEvent.event_type == ACTION_EVENTS["opt_out"]) |
         (LearningEvent.timestamp >= moment - timedelta(days=7))),
        LearningEvent.event_data["commitment_id"].as_string().in_((cid, GLOBAL_ICEBREAKER_COMMITMENT_ID)))))
    if any(e.event_type == ACTION_EVENTS["opt_out"] for e in events):
        return {**none, "opted_out": True, "reason": "已关闭破冰建议"}
    recent = [e for e in events if e.timestamp >= moment - timedelta(days=7)]
    escapes = [e.timestamp for e in recent if e.event_type == ACTION_EVENTS["escape_used"]]
    if escapes and max(escapes) + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS) > moment:
        return {**none, "cooldown_until": to_utc_iso(max(escapes) + timedelta(hours=FRICTION_ESCAPE_COOLDOWN_HOURS)),
                "reason": "破冰建议冷却中"}
    pref = await db.get(CoachPreference, user_id)
    if pref and (not pref.enabled or is_quiet_time(moment, time_zone=pref.time_zone,
            start=pref.quiet_hours_start, end=pref.quiet_hours_end)):
        return none

    from app.models.session import StudySession
    from app.models.pomodoro import Pomodoro
    from app.models.chat import ChatConversation
    goal_task_ids = set(await db.scalars(select(Task.id).join(Goal, Goal.id == Task.goal_id).where(
        Goal.user_id == user_id, Goal.id == goal.id)))
    activity, progress = set(), []
    for model, stamp in ((StudySession, StudySession.started_at), (Pomodoro, Pomodoro.started_at),
                         (ChatConversation, ChatConversation.updated_at)):
        rows = await db.scalars(select(model).where(model.user_id == user_id,
            stamp >= moment - timedelta(days=7), stamp <= moment))
        for row in rows:
            when = getattr(row, stamp.key)
            tid = getattr(row, "task_id", None)
            if tid and tid == primary.get("task_id"):
                progress.append(when)
            elif tid and tid not in goal_task_ids:
                continue
            else:
                activity.add(when)
    if task and task.completed_at and task.completed_at <= moment and task.id == primary.get("task_id"):
        progress.append(task.completed_at)
    if retest:
        completions = list(await db.scalars(select(Task.completed_at).join(Goal, Goal.id == Task.goal_id).where(
            Goal.user_id == user_id, Task.goal_id == goal.id, Task.parent_task_id == retest.task_id,
            Task.planner_origin == "remediation",
            Task.planning_idempotency_key.like(f"remediation:{retest.evaluation_id}:%"),
            Task.completed_at.is_not(None), Task.completed_at <= moment)))
        progress.extend(completions)
        if retest.completed_at and retest.completed_at <= moment:
            progress.append(retest.completed_at)
    last = max(progress) if progress else (retest.created_at if retest else moment - timedelta(days=7))
    confirmations = [e for e in recent if e.event_type == ACTION_EVENTS["confirm_obstacle"] and e.timestamp > last]
    state = "confirmed" if confirmations else "suspected"
    if not confirmations:
        nudges = await db.scalars(select(CoachNudge).where(CoachNudge.user_id == user_id))
        related = set()
        for n in nudges:
            meta = (n.explainability or {}).get("proactive") or {}
            nudge_goal = meta.get("goal_id", (n.suggested_action or {}).get("goal_id"))
            if nudge_goal is not None and str(nudge_goal) != str(goal.id):
                continue
            if meta.get("commitment_id") == cid or (
                not meta.get("commitment_id") and primary.get("task_id") and meta.get("task_id") == primary["task_id"]):
                related.add(n.id)
        feedback = await db.scalars(select(LearningEvent).where(
            LearningEvent.user_id == user_id, LearningEvent.timestamp >= moment - timedelta(days=7),
            LearningEvent.timestamp <= moment))
        explicit = 0
        for e in feedback:
            data = e.event_data or {}
            if (progress and e.timestamp <= max(progress)) or data.get("nudge_id") not in related:
                continue
            explicit += data.get("outcome") in {"later", "too_hard"}
        zone = ZoneInfo((pref.time_zone if pref else None) or "UTC")
        days = {to_utc(a).astimezone(zone).date() for a in activity if a > last}
        local_day = to_utc(moment).astimezone(zone).date()
        eligible = primary["kind"] in {"complete_remediation", "take_retest", "select_retest_question"} or (
            task and task.planned_date and (local_day - task.planned_date).days >= 2)
        active = await compute_active_focus(db, user_id, moment)
        if explicit < 2 and not (eligible and goal.id in active["goal_ids"] and len(days) >= 2):
            return none
    title = primary["title"]
    reserved_ids = [int(retest.id)] if retest is not None else []
    micro_candidates: list[dict[str, Any]] = []
    if primary.get("kind") != "take_retest" and not reserved_ids:
        micro_candidates.append({
            "source": "prepared_check",
            "title": title,
            "prompt": f"把「{title}」缩到 1 分钟：先不看资料，用一句话说说你现在卡在哪里或还记得什么？",
            "min_minutes": 1,
            "route": primary.get("route") or "/coach",
            "task_id": primary.get("task_id"),
        })
    micro_start = select_micro_start_candidate(
        micro_candidates,
        reserved_retest_ids=reserved_ids,
        available_minutes=1,
        topic_hint=None if reserved_ids else title,
    )
    return {**none, "state": state, "allow_one_minute_escape": True,
            "timer_optional": True,
            "micro_start": micro_start,
            "reason": "已确认学习障碍" if confirmations else "该学习项已跨多个学习日未推进，可以先缩成 1 分钟极简起步",
            "one_minute_prompt": f"把「{title}」缩到 1 分钟：先不看资料，用一句话说说你现在卡在哪里或还记得什么？",
            "alternate_prompt": f"我想换一种更轻松的方式理解「{title}」，先给我一个直觉例子再出一道极简小题。"}
