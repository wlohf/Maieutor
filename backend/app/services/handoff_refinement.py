"""One resumable handoff per owned scope; provider I/O runs outside domain writes."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import or_, select

from app.config import settings
from app.models.agent import AgentJob
from app.models.chat import ChatConversation
from app.models.coach import CoachPreference
from app.models.learning_handoff import LearningHandoff
from app.schemas.learning_handoff import HandoffContent, HandoffNextStep, HandoffSave
from app.services.agent_budget_service import get_agent_kernel_daily_budget
from app.services.learning_handoff_service import (
    HandoffError, _build_heuristic_handoff, _collect_daily_study_evidence,
    _synthesize_handoff_with_ai, day_bounds, resolve_handoff_scope, save_handoff,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)
_CACHE = "daily_handoff"
_RUN = "daily_handoff_gen"
_MAX_ATTEMPTS = 3


def _scope(goal, cid):
    return f"goal:{goal.id}" if goal else f"conversation:{cid}" if cid else None


async def _row(db, uid, scope):
    return await db.scalar(select(AgentJob).where(
        AgentJob.user_id == uid, AgentJob.agent == _CACHE, AgentJob.run_key == f"handoff:{scope}",
    ).execution_options(populate_existing=True))


async def _saved(db, goal):
    if goal is None:
        return None
    return await db.scalar(select(LearningHandoff).where(LearningHandoff.goal_id == goal.id)
                           .order_by(LearningHandoff.study_date.desc()).limit(1)
                           .execution_options(populate_existing=True))


def _view(row, saved, today, scope, goal, route):
    data = dict(row.result or {}) if row else {}
    # Explicit web/MCP writes take precedence over a derived copy, even if
    # both refer to the same day and the input fingerprint is unchanged.
    if goal and not saved:
        data = {}
    if saved and (data.get("saved_version"), data.get("study_date")) != (
            saved.version, saved.study_date.isoformat()):
        data = {"handoff": saved.content, "study_date": saved.study_date.isoformat(),
                "version": data.get("version", 0) + saved.version,
                "updated_at": to_utc_iso(saved.updated_at), "generated_by": "saved",
                "next_step_overridden": True}
    card = data.get("handoff")
    return {"status": "ready" if card else "empty", "scope_key": scope,
            "goal_id": goal.id if goal else None, "goal_title": goal.title if goal else None,
            "study_date": data.get("study_date", today.isoformat()), "is_today": data.get("study_date") == today.isoformat(),
            "generated_by": data.get("generated_by"), "updated_at": data.get("updated_at"),
            "continue_route": route, "handoff": card, "version": data.get("version", 0),
            "next_step_overridden": bool(data.get("next_step_overridden")),
            "refining": bool(row and row.status == "pending" and data.get("generated_by") != "saved"
                             and data.get("study_date") == today.isoformat())}


async def _snapshot(db, uid, *, goal_id=None, conversation_id=None, timezone=None, now=None):
    today, start, end = await day_bounds(db, uid, timezone, now or utc_now_db())
    goal, cid = await resolve_handoff_scope(db, uid, goal_id=goal_id, conversation_id=conversation_id)
    scope = _scope(goal, cid)
    # Goal snapshots always use the same ordering, regardless of the opening surface.
    evidence = await _collect_daily_study_evidence(db, uid, goal=goal,
        conversation_id=None if goal else cid, start=start, end=end)
    row = await _row(db, uid, scope) if scope else None
    saved = await _saved(db, goal)
    view = _view(row, saved, today, scope, goal, evidence["continue_route"])
    if row and view["generated_by"] != "saved" and view["handoff"]:
        previous_route = (row.result or {}).get("continue_route", "")
        if previous_route.startswith("/conversations/") and previous_route != view["continue_route"]:
            still_active = await db.scalar(select(ChatConversation.id).where(
                ChatConversation.user_id == uid, ChatConversation.is_archived.is_(False),
                ChatConversation.id == int(previous_route.split("/")[-1])))
            if not still_active:
                view.update(status="empty", handoff=None, next_step_overridden=False, refining=False)
        if view["is_today"] and not evidence["has_today_activity"]:
            view.update(status="empty", handoff=None, next_step_overridden=False, refining=False)
    return view, row, saved, evidence


async def current_handoff(db, uid, **kwargs):
    """No model, no write, no stale fallback from a different goal."""
    view, row, _, evidence = await _snapshot(db, uid, **kwargs)
    if (row and view["is_today"] and view["generated_by"] != "saved"
            and row.payload.get("fingerprint") != evidence["evidence_hash"]):
        return None
    return view if view["handoff"] else None


async def _store(db, uid, row, view, saved, automatic, override, moment):
    content = HandoffContent.model_validate({**automatic, "next_step": override or automatic["next_step"]})
    day = date.fromisoformat(view["study_date"])
    saved_version = None
    if view["goal_id"]:
        result = await save_handoff(db, uid, HandoffSave(
            goal_id=view["goal_id"], study_date=day, time_zone=row.payload.get("timezone"),
            expected_version=saved.version if saved and saved.study_date == day else 0, card=content,
        ), now=moment)
        saved_version = result["handoff"]["version"]
    view.update(handoff=content.model_dump(mode="json"), version=view["version"] + 1,
                next_step_overridden=bool(override), updated_at=to_utc_iso(moment), status="ready",
                refining=row.status == "pending")
    row.result = {**view, "automatic_step": automatic["next_step"], "saved_version": saved_version}
    await db.flush()
    return view


async def prepare_handoff(db, uid, *, goal_id=None, conversation_id=None, timezone=None,
                          now=None, force=False, immediate=False):
    """Short caller-owned transaction: update the checkpoint and coalesce pending work."""
    moment = now or utc_now_db()
    await lock_user_mutation(db, uid)
    view, row, saved, evidence = await _snapshot(db, uid, goal_id=goal_id, conversation_id=conversation_id,
                                               timezone=timezone, now=moment)
    if not view["scope_key"] or not evidence["has_today_activity"]:
        return view
    if view["generated_by"] == "saved" and view["is_today"]:
        return view
    fingerprint = evidence["evidence_hash"]
    if row and view["handoff"] and row.payload.get("fingerprint") == fingerprint and view["is_today"]:
        if row.lease_owner and row.lease_expires_at and row.lease_expires_at > moment:
            return view
        if not force:
            if immediate and row.status == "pending" and not row.attempt_count:
                row.scheduled_for = moment
                await db.flush()
            return view
        row.status, row.attempt_count, row.scheduled_for = "pending", 0, moment
        await db.flush()
        view["refining"] = True
        return view
    if row is None:
        row = AgentJob(id=uuid4().hex, user_id=uid, agent=_CACHE, task="refine",
                       run_key=f"handoff:{view['scope_key']}")
        db.add(row)
    today, _, _ = await day_bounds(db, uid, timezone, moment)
    previous = view["handoff"]
    override = previous["next_step"] if view["next_step_overridden"] else None
    # A personal instruction is an overlay, not the automatic fallback itself.
    if previous and view["is_today"]:
        # Rebuild today's pending items from live evidence, not stale card text.
        previous = {"teaching_round": previous.get("teaching_round")}
    elif override:
        previous = {**previous, "next_step": (row.result or {}).get("automatic_step")}
    row.payload = {"fingerprint": fingerprint, "timezone": timezone}
    row.lease_owner = row.lease_expires_at = None
    row.status, row.attempt_count = "pending", 0
    row.scheduled_for = moment if immediate else moment + timedelta(minutes=settings.COACH_IDLE_DIGEST_MINUTES)
    view.update(study_date=today.isoformat(), is_today=True, generated_by="heuristic")
    return await _store(db, uid, row, view, saved, _build_heuristic_handoff(evidence, previous), override, moment)


def _params(scope):
    kind, value = scope.split(":")
    if int(value) > 2147483647:
        raise HandoffError(404, "Handoff not found")
    return {f"{kind}_id": int(value)}


async def change_next_step(db, uid, data, *, timezone=None, now=None):
    moment = now or utc_now_db()
    await lock_user_mutation(db, uid)
    view, row, saved, evidence = await _snapshot(db, uid, **_params(data.scope_key), timezone=timezone, now=moment)
    if (view["scope_key"] != data.scope_key or not view["handoff"] or view["version"] != data.expected_version
            or view["study_date"] != data.study_date.isoformat()):
        raise HandoffError(409, "Handoff changed. Reload before editing.")
    if row is None:
        row = AgentJob(id=uuid4().hex, user_id=uid, agent=_CACHE, task="refine", status="completed",
                       run_key=f"handoff:{data.scope_key}", payload={"timezone": timezone})
        db.add(row)
    auto = (row.result or {}).get("automatic_step") or _build_heuristic_handoff(evidence)["next_step"]
    if view["generated_by"] == "saved":
        view["generated_by"] = "heuristic"
        row.payload = {"timezone": timezone, "fingerprint": evidence["evidence_hash"]}
    return await _store(db, uid, row, view, saved, {**view["handoff"], "next_step": auto}, data.next_step, moment)


async def apply_chat_instruction(db, uid, view, message, *, now=None):
    """Only an explicit whole-message directive edits the next step, never quoted examples."""
    if not view or not view.get("handoff"):
        return
    text = message.strip()
    restore = re.fullmatch(r"(?:交接卡|下一步|下次安排)?恢复自动(?:安排|续学)?[。！!]?", text)
    directive = re.fullmatch(r"(?:明天|下次)(?:先|从|不学|不要|继续|改为|改成)[^？?\n]{1,380}[。！!]?", text)
    if restore:
        if not view["next_step_overridden"]:
            return
        text = None
    elif not directive or text.rstrip("。！!").endswith(("吗", "呢", "么")):
        return
    if text == view["handoff"]["next_step"]:
        return
    await change_next_step(db, uid, HandoffNextStep(scope_key=view["scope_key"],
        expected_version=view["version"], study_date=view["study_date"], next_step=text), now=now)


async def _permitted(db, uid):
    pref = await db.get(CoachPreference, uid, populate_existing=True)
    return pref is None or (pref.enabled and pref.ai_judgement_enabled and pref.silent_reflection_enabled)


async def refine_handoff(db, uid, scope, *, now=None, create_provider_fn=None):
    """Own the lease transaction, release it before network I/O, then fence publication."""
    moment = now or utc_now_db()
    await lock_user_mutation(db, uid)
    scheduled = await _row(db, uid, scope)
    if not scheduled:
        raise HandoffError(404, "Handoff not found")
    params = {**_params(scope), "timezone": scheduled.payload.get("timezone")}
    view, row, _, evidence = await _snapshot(db, uid, **params, now=moment)
    if view["scope_key"] != scope:
        scheduled.status = "cancelled"
        await db.commit()
        raise HandoffError(409, "Handoff scope changed")
    if (not view["refining"] or not evidence["has_today_activity"] or not await _permitted(db, uid)
            or row.attempt_count >= _MAX_ATTEMPTS):
        row.status = "completed"
        await db.commit()
        return {**view, "refining": False}
    if row.payload.get("fingerprint") != evidence["evidence_hash"]:
        view = await prepare_handoff(db, uid, **params, now=moment, immediate=True)
        await db.commit()
        return view
    if row.scheduled_for > moment or (row.lease_owner and row.lease_expires_at > moment):
        await db.commit()
        return view
    from app.services.context_builder import estimate_tokens
    estimate = estimate_tokens(json.dumps(evidence, ensure_ascii=False)) + 1800
    budget = await get_agent_kernel_daily_budget(db, uid, now=moment,
        model_call_limit=settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
        estimated_token_limit=settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER)
    if budget["remaining_model_calls"] < 1 or budget["remaining_estimated_tokens"] < estimate:
        row.scheduled_for = moment.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        await db.commit()
        return view
    token = uuid4().hex
    row.lease_owner, row.lease_expires_at = token, moment + timedelta(minutes=2)
    row.attempt_count += 1
    db.add(AgentJob(id=token, user_id=uid, agent=_RUN, task="refine", started_at=moment, status="running",
                    result={"usage": {"run_model_calls": 1, "run_estimated_total_tokens": estimate}}))
    await db.commit()
    card = await _synthesize_handoff_with_ai(db, uid, evidence, view["handoff"], create_provider_fn=create_provider_fn)
    await db.rollback()
    finished = now or utc_now_db()
    await lock_user_mutation(db, uid)
    run = await db.get(AgentJob, token)
    if run is None:
        raise HandoffError(404, "Handoff no longer available")
    run.status, run.finished_at = ("completed" if card else "failed"), finished
    current, row, saved, latest = await _snapshot(db, uid, **params, now=finished)
    if row and row.lease_owner == token:
        valid = (current["scope_key"] == scope and current["version"] == view["version"]
                 and current["is_today"] and row.lease_expires_at > finished
                 and latest["evidence_hash"] == evidence["evidence_hash"] and await _permitted(db, uid))
        row.lease_owner = row.lease_expires_at = None
        row.status = "completed"
        if valid and card:
            override = current["handoff"]["next_step"] if current["next_step_overridden"] else None
            current["generated_by"] = "ai"
            await _store(db, uid, row, current, saved, card, override, finished)
        elif (row.attempt_count < _MAX_ATTEMPTS and current["is_today"]
              and current["generated_by"] != "saved" and latest["has_today_activity"] and await _permitted(db, uid)):
            row.status = "pending"
            row.scheduled_for = finished + timedelta(minutes=2 ** row.attempt_count)
        current["refining"] = row.status == "pending"
    await db.commit()
    if current["scope_key"] != scope:
        raise HandoffError(409, "Handoff scope changed")
    return current


async def run_due_handoffs(factory, *, now=None, limit=4, create_provider_fn=None):
    moment = now or utc_now_db()
    async with factory() as db:
        jobs = (await db.execute(select(AgentJob.user_id, AgentJob.run_key).where(
            AgentJob.agent == _CACHE, AgentJob.status == "pending", AgentJob.scheduled_for <= moment,
            or_(AgentJob.lease_expires_at.is_(None), AgentJob.lease_expires_at <= moment),
        ).order_by(AgentJob.scheduled_for, AgentJob.id).limit(limit))).all()
    for uid, key in jobs:
        async with factory() as db:
            try:
                await refine_handoff(db, uid, key.removeprefix("handoff:"), now=now, create_provider_fn=create_provider_fn)
            except HandoffError:
                await db.rollback()
                await lock_user_mutation(db, uid)
                row = await _row(db, uid, key.removeprefix("handoff:"))
                if row:
                    row.status = "cancelled"
                await db.commit()
            except Exception as exc:
                logger.warning("handoff refinement failed uid=%s error=%s", uid, type(exc).__name__)
