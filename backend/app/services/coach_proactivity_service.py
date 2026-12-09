"""Local routine windows and bounded proactive policy context. No model calls."""
from __future__ import annotations

import hashlib
import statistics
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models.coach import CoachEvent, CoachNudge, CoachMetacognitiveInsight
from app.models.learning_event import LearningEvent
from app.models.notification import UserNotification
from app.services.coach_time_service import local_day_utc_bounds, normalize_coach_time_zone, is_quiet_time
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

LEVEL_CAPS = {"quiet": 0, "medium": 3, "active": 5}
MODEL_CAPS = {"quiet": 0, "medium": 4, "active": 7}


def proactivity_level(prefs: dict) -> str:
    if not prefs.get("proactive_enabled", False):
        return "quiet"
    level = prefs.get("proactivity_level")
    return level if level in {"medium", "active"} else "medium"


def nudge_cap(prefs: dict) -> int:
    ceiling = LEVEL_CAPS[proactivity_level(prefs)]
    value = int(prefs.get("max_nudges_per_day") or ceiling)
    return min(ceiling, max(1, value)) if ceiling else 0


async def study_window_minutes(db, user_id: int, now: datetime, zone: str) -> tuple[int, bool]:
    from app.models.session import StudySession
    from app.models.pomodoro import Pomodoro
    from app.models.goal import Task, Goal

    start = now - timedelta(days=14)
    minutes = []
    for model, column in ((StudySession, StudySession.started_at), (Pomodoro, Pomodoro.started_at),
                          (Task, Task.completed_at)):
        if model is Task:
            query = select(column).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == user_id, Task.status == "completed", column >= start, column <= now)
        else:
            query = select(column).where(model.user_id == user_id, column >= start, column <= now)
        for stamp in (await db.scalars(query)).all():
            local = to_utc(stamp).astimezone(ZoneInfo(zone))
            minutes.append(local.hour * 60 + local.minute)
    if not minutes:
        return 19 * 60, True
    return (int(statistics.median(minutes)) - 30) % 1440, False


def _resolve_local_wall_time(value: datetime, zone: str) -> datetime:
    """Resolve a local wall time deterministically through DST gaps/folds.

    During a spring-forward gap, shift the nonexistent wall time forward by
    the DST gap. During a fall-back fold, use the first occurrence (fold=0).
    """
    tz = ZoneInfo(zone)
    candidate = value.replace(tzinfo=tz, fold=0)
    roundtrip = to_utc(candidate).astimezone(tz)
    if roundtrip.replace(tzinfo=None) != value:
        return roundtrip
    return candidate


def routine_windows(user_id: int, local_day, zone: str, level: str, study_minutes: int) -> list[dict]:
    """Stable per-user/day random offset; repeated polling cannot move a window."""
    from datetime import time
    if level == "quiet":
        return []
    points = [(750, "midday"), (study_minutes, "study"), (1290, "evening")]
    if level == "active":
        points += [(540, "morning"), (960, "afternoon")]
    merged = []
    for minute, kind in sorted(points):
        if merged and minute - merged[-1]["last_minute"] < 90:
            merged[-1]["last_minute"] = minute
            merged[-1]["kinds"].append(kind)
        else:
            merged.append({"minute": minute, "last_minute": minute, "kinds": [kind]})
    windows = []
    for point in merged:
        minute = point["minute"]
        seed = f"{user_id}:{local_day}:{zone}:{minute}".encode()
        offset = int.from_bytes(hashlib.sha256(seed).digest()[:4], "big") % 21
        wall = datetime.combine(local_day, time(minute // 60, minute % 60))
        base_utc = to_db_utc(_resolve_local_wall_time(wall, zone))
        # Jitter and the 30-minute window are elapsed durations in UTC;
        # applying them as wall-clock arithmetic can invert the bounds on DST.
        wake = base_utc + timedelta(minutes=offset)
        end = base_utc + timedelta(minutes=30)
        windows.append({"id": f"{local_day}:{minute}", "time": f"{minute // 60:02}:{minute % 60:02}",
                        "kinds": point["kinds"], "wake": wake, "end": end})
    return windows


async def schedule_context(db, user_id: int, prefs: dict, now: datetime | None = None) -> dict:
    current = to_db_utc(now) if now else utc_now_db()
    zone = normalize_coach_time_zone(prefs.get("time_zone"))
    day = to_utc(current).astimezone(ZoneInfo(zone)).date()
    study, default = await study_window_minutes(db, user_id, current, zone)
    level = proactivity_level(prefs)
    today = routine_windows(user_id, day, zone, level, study)
    upcoming = []
    current_window = None
    # A late study slot can spill into the next civil day. Include yesterday
    # when looking for a window active just after midnight.
    for delta in range(-1, 3):
        for window in routine_windows(user_id, day + timedelta(days=delta), zone, level, study):
            if window["wake"] <= current < window["end"]:
                current_window = window
            if window["wake"] > current and not is_quiet_time(window["wake"], time_zone=zone,
                    start=prefs.get("quiet_hours_start"), end=prefs.get("quiet_hours_end")):
                upcoming.append(window["wake"])
    return {"windows": today, "current": current_window, "next": min(upcoming) if upcoming else None,
            "study_window_time": f"{study // 60:02}:{study % 60:02}", "study_window_default": default}


def concept_id_for(nudge, event=None):
    metadata = (nudge.explainability or {}).get("proactive") or {}
    return metadata.get("concept_id") or ((event.payload or {}).get("concept_id") if event else None)


async def proactive_policy_context(db, user_id: int, now: datetime, *, time_zone: str = "UTC") -> dict:
    # Lifetime, not the sliding window below: a commitment never gets a new
    # Push budget just because its previous reminders aged out.
    history_rows = (await db.execute(select(
        CoachNudge.id, CoachNudge.channel, CoachNudge.explainability,
    ).where(
        CoachNudge.user_id == user_id, CoachNudge.created_at <= now,
    ).order_by(CoachNudge.created_at.desc()).limit(500))).all()
    commitment_counts, commitment_stopped, commitment_by_nudge = {}, set(), {}
    for nudge_id, channel, explainability in history_rows:
        meta = (explainability or {}).get("proactive") or {}
        cid = meta.get("commitment_id")
        if not cid:
            continue
        commitment_by_nudge[nudge_id] = cid
        if channel != "silent_prep":
            commitment_counts[cid] = commitment_counts.get(cid, 0) + 1
    if commitment_by_nudge:
        lifetime_feedback = await db.scalars(select(LearningEvent.event_data).where(
            LearningEvent.user_id == user_id, LearningEvent.source == "coach",
            LearningEvent.timestamp <= now).order_by(LearningEvent.timestamp.desc()).limit(500))
        for raw_data in lifetime_feedback:
            data = raw_data or {}
            cid = commitment_by_nudge.get(data.get("nudge_id"))
            if cid and data.get("outcome") in {"later", "too_disruptive"}:
                commitment_stopped.add(cid)
    rows = (await db.execute(select(CoachNudge, CoachEvent).outerjoin(CoachEvent,
        (CoachEvent.id == CoachNudge.event_id) & (CoachEvent.user_id == user_id)).where(
            CoachNudge.user_id == user_id, CoachNudge.created_at >= now - timedelta(days=14),
            CoachNudge.created_at <= now))).all()
    nudges = [{"skill_id": n.skill_id, "channel": n.channel, "concept_id": concept_id_for(n, e), "body": n.body,
               "created_at": to_utc_iso(n.created_at),
               "window_key": ((n.explainability or {}).get("proactive") or {}).get("window_key"),
               "proactive": bool(((n.explainability or {}).get("proactive") or {}).get("source") in {"agent_runtime", "automatic"}
                                  or (e and e.source != "chat") or (not e and n.channel != "chat_inline"))} for n, e in rows]
    insight_rows = (await db.scalars(select(CoachMetacognitiveInsight).where(
        CoachMetacognitiveInsight.user_id == user_id,
        CoachMetacognitiveInsight.delivery_mode == "orb_whisper",
        CoachMetacognitiveInsight.created_at >= now - timedelta(days=14),
        CoachMetacognitiveInsight.created_at <= now,
    ))).all()
    nudges.extend({
        "skill_id": "metacognitive_insight", "channel": "orb_whisper", "concept_id": None,
        "body": row.observation, "created_at": to_utc_iso(row.created_at),
        "window_key": None, "proactive": True,
    } for row in insight_rows)
    feedback = []
    ignored_skill, ignored_kind = {}, {}
    events = (await db.scalars(select(LearningEvent).where(LearningEvent.user_id == user_id,
        LearningEvent.source == "coach", LearningEvent.timestamp >= now - timedelta(days=14),
        LearningEvent.timestamp <= now))).all()
    for event in events:
        data = event.event_data or {}
        from app.services.learning_event_service import CanonicalEventType
        if (event.event_type == CanonicalEventType.COACH_NUDGE_EXPIRED and
                event.timestamp >= now - timedelta(days=7) and data.get("outcome") == "ignored_after_shown"):
            skill = data.get("skill_id")
            kind = data.get("candidate_kind")
            nudge = await db.scalar(select(CoachNudge).where(CoachNudge.user_id == user_id,
                CoachNudge.id == data.get("nudge_id")))
            if nudge:
                skill = skill or nudge.skill_id
                kind = kind or ((nudge.explainability or {}).get("proactive") or {}).get("candidate_kind")
            if skill:
                ignored_skill[skill] = ignored_skill.get(skill, 0) + 1
            if kind:
                ignored_kind[kind] = ignored_kind.get(kind, 0) + 1
        if data.get("outcome") != "irrelevant" or not data.get("nudge_id"):
            continue
        nudge = await db.scalar(select(CoachNudge).where(CoachNudge.user_id == user_id,
            CoachNudge.id == data["nudge_id"]))
        if nudge:
            original = await db.scalar(select(CoachEvent).where(CoachEvent.user_id == user_id,
                CoachEvent.id == nudge.event_id))
            feedback.append({"concept_id": concept_id_for(nudge, original), "recorded_at": to_utc_iso(event.timestamp)})
    last_review = await db.scalar(select(UserNotification.created_at).where(
        UserNotification.user_id == user_id, UserNotification.kind == "review",
        UserNotification.dedupe_key.like("review_reminder:%"), UserNotification.created_at <= now,
        UserNotification.created_at > now - timedelta(minutes=60)).order_by(UserNotification.created_at.desc()).limit(1))
    _, day_start, day_end = local_day_utc_bounds(now, time_zone=time_zone)
    count = sum(1 for n, e in rows if n.channel != "silent_prep" and day_start <= n.created_at < day_end
        and (((n.explainability or {}).get("proactive") or {}).get("source") in {"agent_runtime", "automatic"}
             or (e and e.source != "chat") or (not e and n.channel != "chat_inline")))
    count += sum(day_start <= r.created_at < day_end for r in insight_rows)
    return {"recent_nudges": nudges, "irrelevant_feedback": feedback, "recent_f11": bool(last_review),
            "commitment_push_counts": commitment_counts, "commitment_push_stopped": sorted(commitment_stopped),
            "today_proactive_count": count,
            "ignored_after_shown_by_skill": ignored_skill, "ignored_after_shown_by_kind": ignored_kind}


def normalized_bigrams(text: str) -> set[str]:
    value = "".join(c.lower() for c in unicodedata.normalize("NFKC", text)
                    if unicodedata.category(c).startswith("L"))
    return {value[i:i+2] for i in range(len(value)-1)} or ({value} if value else set())


def duplicate_message(message: str, previous: str) -> bool:
    a, b = normalized_bigrams(message), normalized_bigrams(previous)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.6


async def preference_status(db, user_id: int, prefs: dict, now: datetime | None = None) -> dict:
    current = to_db_utc(now) if now else utc_now_db()
    schedule = await schedule_context(db, user_id, prefs, current)
    _, start, end = local_day_utc_bounds(current, time_zone=prefs.get("time_zone"))
    context = await proactive_policy_context(db, user_id, current, time_zone=prefs.get("time_zone") or "UTC")
    count = sum(1 for n in context["recent_nudges"] if n["proactive"] and n["channel"] != "silent_prep" and
                start <= to_db_utc(datetime.fromisoformat(n["created_at"].replace("Z", "+00:00"))) < end)
    return {"today_nudges_sent": count, "today_nudge_cap": nudge_cap(prefs),
            "ai_model_call_cap": MODEL_CAPS[proactivity_level(prefs)] if prefs.get("ai_judgement_enabled", True) else 0,
            "next_window_at": to_utc_iso(schedule["next"]) if schedule["next"] else None,
            "windows": [{"id": w["id"], "time": w["time"], "kinds": w["kinds"],
                         "scheduled_at": to_utc_iso(w["wake"])} for w in schedule["windows"]],
            "study_window_time": schedule["study_window_time"], "study_window_default": schedule["study_window_default"]}


async def window_already_evaluated(db, user_id: int, window: dict) -> bool:
    """A routine opportunity is one-shot even if new evidence moves its clock.

    An evaluated merged window claims every contained kind for that local day.
    The AgentJob row is the durable ownership record; no model call is needed.
    """
    from app.models.agent import AgentJob
    day = str(window['id']).split(':', 1)[0]
    rows = (await db.scalars(select(AgentJob).where(
        AgentJob.user_id == user_id,
        AgentJob.scenario == 'proactive_learning_v1',
        AgentJob.run_key.like(f'proactive-learning:{day}:%'),
        AgentJob.status.in_(('completed', 'skipped')),
    ))).all()
    for job in rows:
        if job.run_key == f"proactive-learning:{window['id']}":
            return True
        if set((job.payload or {}).get('window_kinds') or ()) & set(window['kinds']):
            return True
    return False


async def refresh_proactivity_schedule(db, user_id: int, *, now: datetime | None = None) -> None:
    """Persist the same schedule displayed by GET after authoritative evidence writes.

    Caller must hold the user's mutation lock before changing study evidence;
    taking it again is safe and keeps direct callers serialized as well.
    """
    from app.models.coach import CoachPreference
    from app.utils.mutation_lock import lock_user_mutation
    from app.services.coach_preference_service import coach_preferences_to_dict
    await lock_user_mutation(db, user_id)
    preference = await db.get(CoachPreference, user_id, populate_existing=True)
    if preference is None or not preference.enabled or not preference.proactive_enabled:
        return
    current = to_db_utc(now) if now is not None else utc_now_db()
    schedule = await schedule_context(db, user_id, coach_preferences_to_dict(preference), current)
    current_window = schedule['current']
    if (current_window and
            not await window_already_evaluated(db, user_id, current_window)):
        # Due immediately, but never recreate a previously evaluated window.
        preference.proactive_next_evaluate_at = current
    else:
        preference.proactive_next_evaluate_at = schedule['next'] or current + timedelta(days=1)
    await db.flush()
