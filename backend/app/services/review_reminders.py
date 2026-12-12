"""Independent, local-time evening review reminders (no model calls)."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from app.models.coach import CoachPreference
from app.models.user import User
from app.services.coach_time_service import is_quiet_time, local_day_utc_bounds, normalize_coach_time_zone, parse_quiet_hour
from app.services.notification_service import record_notification
from app.services.review_due_count import count_due_reviews
from app.services.review_stats import review_activity
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)


def _zone(preference: CoachPreference | None) -> str:
    try:
        return normalize_coach_time_zone(preference.time_zone if preference else "UTC")
    except ValueError:
        return "UTC"


def _scheduled(now: datetime, preference: CoachPreference | None, zone: str) -> datetime:
    local = to_utc(now).astimezone(ZoneInfo(zone))
    clock = parse_quiet_hour(preference.review_reminder_time if preference else "20:00")
    return to_db_utc(datetime.combine(local.date(), clock or parse_quiet_hour("20:00"), tzinfo=ZoneInfo(zone)))


def _quiet(now: datetime, preference: CoachPreference | None, zone: str) -> bool:
    return is_quiet_time(now, time_zone=zone,
                         start=preference.quiet_hours_start if preference else None,
                         end=preference.quiet_hours_end if preference else None)


async def maybe_send_review_reminder(
    db,
    user: User,
    preference: CoachPreference | None,
    *,
    now: datetime,
    conversation_id: int | None = None,
    has_unsubmitted_input: bool = False,
) -> bool:
    if not user.is_active or (preference is not None and not preference.review_reminder_enabled):
        return False
    now = to_db_utc(now)
    zone = _zone(preference)
    day, start, end = local_day_utc_bounds(now, time_zone=zone)
    target = _scheduled(now, preference, zone)
    if preference is not None and preference.review_snoozed_local_day == day:
        # A null target explicitly suppresses today's reminder (cross-day/quiet-hours snooze).
        if preference.review_snoozed_until_utc is None:
            return False
        target = to_db_utc(preference.review_snoozed_until_utc)
    if not target <= now < min(target + timedelta(hours=1), end) or _quiet(now, preference, zone):
        return False
    # Checkpoint 2 (delivery): suppress review reminders during active focus protection
    # without cancelling or modifying any due review obligations.
    from app.services.study_session_service import evaluate_focus_protection
    focus = await evaluate_focus_protection(
        db,
        user.id,
        now=now,
        conversation_id=conversation_id,
        has_unsubmitted_input=has_unsubmitted_input,
    )
    if focus["protected"]:
        return False
    due = await count_due_reviews(db, user.id, now)
    if not due:
        return False
    activity = await review_activity(db, user.id, start_utc=start, end_utc=end)
    if activity["done"] and due < 3:
        return False
    from app.services.coach_intervention_service import intervention_blocks
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, user.id)
    if "review" in await intervention_blocks(
        db,
        user.id,
        now,
        time_zone=zone,
        conversation_id=conversation_id,
        has_unsubmitted_input=has_unsubmitted_input,
    ):
        return False
    minutes = max(2, int(due * 1.5 + 0.5))
    english = str(user.locale or "").lower().startswith("en")
    return await record_notification(
        db, user.id, kind="review", priority="normal", route="/review",
        title=f"{due} reviews left today" if english else f"今天还有 {due} 项复习",
        body=f"About {minutes} minutes. A quick recall before bed helps it stick." if english
             else f"大约 {minutes} 分钟。睡前回忆一遍，明天记得更牢。",
        action_label="Start review" if english else "开始复习",
        dedupe_key=f"review_reminder:{day.isoformat()}",
    )


async def snooze_review_reminder(db, user_id: int, *, expected_day: date | None = None,
                                 now: datetime | None = None) -> dict:
    """Before the configured time keep it; after it defer two hours within this day."""
    now = to_db_utc(now or utc_now_db())
    preference = await db.get(CoachPreference, user_id)
    zone = _zone(preference)
    day, _start, end = local_day_utc_bounds(now, time_zone=zone)
    if expected_day is not None and expected_day != day:
        return {"scheduled": False, "remind_at": None, "day": day.isoformat(), "reason": "day_changed"}
    if preference is None:
        from app.services.coach_preference_service import create_missing_preferences
        preference = await create_missing_preferences(db, user_id)
        zone = _zone(preference)
        day, _start, end = local_day_utc_bounds(now, time_zone=zone)
        if expected_day is not None and expected_day != day:
            return {"scheduled": False, "remind_at": None, "day": day.isoformat(), "reason": "day_changed"}
    target = _scheduled(now, preference, zone)
    if now >= target:
        target = now + timedelta(hours=2)
    allowed = target < end and not _quiet(target, preference, zone)
    preference.review_snoozed_local_day = day
    preference.review_snoozed_until_utc = target if allowed else None
    await db.flush()
    return {"scheduled": bool(allowed and preference.review_reminder_enabled),
            "remind_at": to_utc_iso(target) if allowed and preference.review_reminder_enabled else None,
            "day": day.isoformat(),
            "reason": "scheduled" if allowed and preference.review_reminder_enabled else
                      "disabled" if not preference.review_reminder_enabled else "outside_today_or_quiet_hours"}


async def run_review_reminder_cycle(session_factory, *, now: datetime | None = None) -> int:
    """Called independently every 300 seconds, including when proactive coaching is off."""
    moment = now or utc_now_db()
    async with session_factory() as db:
        user_ids = list((await db.scalars(select(User.id).outerjoin(
            CoachPreference, CoachPreference.user_id == User.id,
        ).where(User.is_active.is_(True), or_(
            CoachPreference.user_id.is_(None), CoachPreference.review_reminder_enabled.is_(True),
        )))).all())
    sent = 0
    for user_id in user_ids:
        try:
            async with session_factory.begin() as db:
                user = await db.get(User, user_id)
                preference = await db.get(CoachPreference, user_id)
                if user is not None:
                    sent += int(await maybe_send_review_reminder(db, user, preference, now=moment))
        except Exception:
            logger.exception("Review reminder cycle failed for user %s", user_id)
    return sent
