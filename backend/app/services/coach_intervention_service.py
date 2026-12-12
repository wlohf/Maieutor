"""Owner-local intervention identities. Read-only; no model, new queue or delivery log."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.anki import AnkiCard
from app.models.coach import CoachNudge, CoachPreference
from app.models.concept import Concept, ConceptLink
from app.models.note import Note, NoteLink
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.models.notification import UserNotification
from app.models.question import ReviewSchedule, WrongQuestion
from app.services.coach_time_service import is_quiet_time, local_day_utc_bounds
from app.utils.utc import to_db_utc


def intent_keys(payload: dict, skill_id: str | None = None) -> set[str]:
    """Match a specific object even when the copy, candidate kind or channel changes."""
    keys = set()
    if payload.get("commitment_id"):
        keys.add(str(payload["commitment_id"]))
    for field, kind in (("task_id", "task"), ("retest_id", "retest"), ("concept_id", "concept"),
                        ("diagnosis_probe_id", "note_diag"), ("note_id", "note"),
                        ("review_id", "review_schedule"), ("review_schedule_id", "review_schedule"),
                        ("card_id", "anki_card")):
        value = payload.get(field)
        if value and str(value).isdecimal():
            keys.add(f"{kind}:{value}")
    if (skill_id == "review_debt_rescue" or payload.get("kind") == "review_due" or payload.get("review_id")
            or payload.get("task_type") == "review_due" or payload.get("review_schedule_id")
            or payload.get("candidate_kind") in ("review_debt", "recommendation:review_due")):
        keys.add("review")
    return keys


async def note_intents(db: AsyncSession, user_id: int, note_ids: set[int]) -> dict[int, set[str]]:
    """Only explicit links; a matching title or shared material isn't a concept link."""
    keys = {nid: {f"note:{nid}"} for nid in note_ids}
    if not keys:
        return keys
    for nid, cid in await db.execute(select(ConceptLink.target_id, ConceptLink.concept_id)
            .join(Concept, Concept.id == ConceptLink.concept_id).where(
                ConceptLink.user_id == user_id, ConceptLink.target_type == "note",
                ConceptLink.target_id.in_(note_ids), Concept.user_id == user_id,
                Concept.review_status == "confirmed")):
        keys[nid].add(f"concept:{cid}")
    for nid, kind, ident in await db.execute(select(NoteLink.note_id, NoteLink.link_type, NoteLink.link_id)
            .join(Note, Note.id == NoteLink.note_id).where(Note.user_id == user_id,
                NoteLink.note_id.in_(note_ids), NoteLink.link_type.in_(("task", "review_schedule", "retest")))):
        keys[nid].add(f"{kind}:{ident}")
    return keys


async def intervention_blocks(db: AsyncSession, user_id: int, now: datetime, *, time_zone: str,
                              primary: dict | None = None, presenting: tuple[str, ...] = ()) -> dict[str, str]:
    """Read under the delivery caller's user lock. Do not count silent prep as a push."""
    from app.services.learning_friction_service import friction_blocks

    now = to_db_utc(now)
    day, start, _ = local_day_utc_bounds(now, time_zone=time_zone)
    blocked = await friction_blocks(db, user_id, now)
    pref = await db.get(CoachPreference, user_id)
    if pref and not pref.review_reminder_enabled:
        blocked["review"] = "review_reminder_disabled"
    if (pref and pref.review_snoozed_local_day == day and
            (pref.review_snoozed_until_utc is None or pref.review_snoozed_until_utc > now)):
        blocked["review"] = "snoozed"
    reminder = await db.scalar(select(UserNotification.id).where(
        UserNotification.user_id == user_id, UserNotification.kind == "review",
        UserNotification.dedupe_key == f"review_reminder:{day}", UserNotification.created_at <= now))
    if reminder is not None:
        blocked["review"] = "recent_review_reminder"

    nudges = await db.execute(select(CoachNudge.skill_id, CoachNudge.explainability, CoachNudge.suggested_action,
                                     CoachNudge.created_at, CoachNudge.status).where(
        CoachNudge.user_id == user_id, CoachNudge.channel != "silent_prep",
        CoachNudge.id.not_in(presenting),
        CoachNudge.created_at > now - timedelta(days=3), CoachNudge.created_at <= now))
    for skill, explanation, action, stamp, status in nudges:
        meta = (explanation or {}).get("proactive") or {}
        if not meta and skill != "review_debt_rescue":
            continue
        for key in intent_keys({**(action or {}), **meta}, skill):
            if key == "review" and stamp < start:
                continue
            blocked.setdefault(key, "intent_dismissed" if status == "dismissed" else "intent_cooldown")

    closed = await db.execute(select(NoteDiagnosisRecord.note_id, NoteDiagnosisRecord.status)
        .join(Note, Note.id == NoteDiagnosisRecord.note_id).where(Note.user_id == user_id,
            NoteDiagnosisRecord.user_id == user_id, NoteDiagnosisRecord.created_at > now - timedelta(days=7),
            NoteDiagnosisRecord.created_at <= now, NoteDiagnosisRecord.status.in_(("surfaced", "dismissed", "resolved")))
        .order_by(NoteDiagnosisRecord.created_at, NoteDiagnosisRecord.id))
    notes = dict(closed.all())
    for nid, keys in (await note_intents(db, user_id, set(notes))).items():
        for key in keys:
            blocked.setdefault(key, "intent_dismissed" if notes[nid] == "dismissed" else "intent_cooldown")

    if primary is None:
        from app.services.learning_focus_service import resolve_learning_focus
        # Only delivery callers need the selected opening. During focus assembly
        # the candidate reader passes its primary explicitly (no recursive focus).
        has_candidates = await db.scalar(select(NoteDiagnosisRecord.id).where(
            NoteDiagnosisRecord.user_id == user_id, NoteDiagnosisRecord.status == "probe_ready",
            NoteDiagnosisRecord.created_at.between(now - timedelta(days=7), now)).limit(1))
        focus = await resolve_learning_focus(db, user_id, now=now, action_only=has_candidates is None)
        primary = focus["primary_focus"]
        for hook in focus.get("starter_hooks", ()):
            if hook.get("diagnosis_probe_id") and hook.get("note_id"):
                chosen = await note_intents(db, user_id, {hook["note_id"]})
                for key in chosen[hook["note_id"]]:
                    blocked.setdefault(key, "note_candidate_selected")
    if primary.get("note_id"):
        chosen = await note_intents(db, user_id, {primary["note_id"]})
        for key in chosen[primary["note_id"]]:
            blocked.setdefault(key, "primary_action_selected")
    keys = intent_keys(primary)
    group = primary.get("review_group") or {}
    if group:
        keys.update(intent_keys(group))
        keys.update(f"review_schedule:{i}" for i in group.get("review_ids", ()))
        keys.update(f"anki_card:{i}" for i in group.get("card_ids", ()))
        keys.add("review")
    if primary.get("review_id"):
        target = await db.execute(select(ReviewSchedule.item_type, ReviewSchedule.item_id).where(
            ReviewSchedule.user_id == user_id, ReviewSchedule.id == primary["review_id"]))
        item = target.first()
        if item and item.item_type == "question":
            concept = await db.scalar(select(WrongQuestion.concept_id).where(WrongQuestion.id == item.item_id,
                WrongQuestion.user_id == user_id, WrongQuestion.retracted_at.is_(None)))
            if concept:
                keys.add(f"concept:{concept}")
        if item and item.item_type in ("chapter", "question"):
            target_type = "wrong_question" if item.item_type == "question" else "chapter"
            concepts = await db.scalars(select(ConceptLink.concept_id).join(Concept).where(
                ConceptLink.user_id == user_id, Concept.user_id == user_id, Concept.review_status == "confirmed",
                ConceptLink.target_type == target_type, ConceptLink.target_id == item.item_id))
            keys.update(f"concept:{cid}" for cid in concepts)
    if primary.get("card_id"):
        concept = await db.scalar(select(AnkiCard.concept_id).where(AnkiCard.user_id == user_id,
            AnkiCard.id == primary["card_id"], AnkiCard.retracted_at.is_(None)))
        if concept:
            keys.add(f"concept:{concept}")
    for key in keys:
        blocked.setdefault(key, "primary_action_selected")
    return blocked


async def visible_nudges(db: AsyncSession, user_id: int, rows: list[dict], now: datetime) -> list[dict]:
    """Recheck old pending pushes on resume; keep history and explicit chat replies accessible."""
    active = tuple(n["id"] for n in rows if n["status"] in ("pending", "shown")
                   and n["channel"] != "silent_prep" and (n.get("explainability") or {}).get("proactive"))
    if not active:
        return rows
    pref = await db.get(CoachPreference, user_id)
    zone = (pref.time_zone if pref else None) or "UTC"
    if not pref or not pref.enabled or not pref.proactive_enabled or is_quiet_time(
            now, time_zone=zone, start=pref.quiet_hours_start, end=pref.quiet_hours_end):
        return [n for n in rows if n["id"] not in active]
    _, start, _ = local_day_utc_bounds(now, time_zone=zone)
    seen = set(await intervention_blocks(db, user_id, now, time_zone=zone, presenting=active))
    visible = []
    for n in rows:
        if n["id"] in active:
            stamp = to_db_utc(datetime.fromisoformat(n["created_at"].replace("Z", "+00:00")))
            keys = intent_keys({**n["suggested_action"], **n["explainability"]["proactive"]}, n["skill_id"])
            if not start <= stamp <= now or not keys.isdisjoint(seen) or n["skill_id"] in (pref.disabled_skill_ids or []):
                continue
            if pref.allowed_channels and n["channel"] not in pref.allowed_channels:
                continue
            if n["channel"] == "desktop_notification" and not pref.desktop_notifications_enabled:
                continue
            seen.update(keys)
        visible.append(n)
    return visible
