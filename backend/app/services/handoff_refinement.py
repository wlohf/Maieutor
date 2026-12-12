"""One resumable handoff per owned scope; provider I/O runs outside domain writes."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import AgentJob
from app.models.chat import ChatConversation
from app.models.coach import CoachPreference
from app.models.learning_handoff import LearningHandoff
from app.schemas.learning_handoff import HandoffContent, HandoffNextStep, HandoffSave
from app.services.agent_budget_service import get_agent_kernel_daily_budget
from app.services.learning_closure import build_natural_closure, revalidate_closure_hook
from app.services.learning_directives import (
    NON_SUBSTANTIVE_EVENT_TYPES,
    apply_directive_consumption,
    build_directive,
    build_manual_directive,
    cancel_directives,
    filter_active_directives,
    format_directive_echo,
    invalidate_directives_for_target,
    parse_user_directives,
    project_directives_for_read,
    select_display_directive,
    sync_directive_statuses,
    upsert_directive,
)
from app.services.learning_handoff_service import (
    HandoffError,
    _build_heuristic_handoff,
    _collect_daily_study_evidence,
    _synthesize_handoff_with_ai,
    resolve_handoff_day,
    resolve_handoff_scope,
    save_handoff,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)
_CACHE = "daily_handoff"
_RUN = "daily_handoff_gen"
_MAX_ATTEMPTS = 3

REFINEMENT_OUTCOME_PENDING = "pending"
REFINEMENT_OUTCOME_REFINED = "refined"
REFINEMENT_OUTCOME_RULE_FALLBACK = "rule_fallback"
REFINEMENT_OUTCOME_SKIPPED_EXPIRED = "skipped_expired"
REFINEMENT_OUTCOME_SKIPPED_BUDGET = "skipped_budget"
REFINEMENT_OUTCOME_SKIPPED_OFFLINE = "skipped_offline"

VALID_REFINEMENT_OUTCOMES = frozenset({
    REFINEMENT_OUTCOME_REFINED,
    REFINEMENT_OUTCOME_RULE_FALLBACK,
    REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
    REFINEMENT_OUTCOME_SKIPPED_BUDGET,
    REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
})


def notify_handoff_wakeup(reason: str = "settlement") -> bool:
    """Signal the single registered CoachIdleDigestWorker after a committed settlement."""
    from app.services.coach_idle_digest_worker import trigger_idle_digest_wakeup

    return trigger_idle_digest_wakeup(reason)


def _set_row_meta(row: AgentJob, **updates: Any) -> dict[str, Any]:
    """Assign a fresh dict to AgentJob.result so SQLAlchemy persists JSON metadata updates."""
    merged = {**(row.result or {}), **updates}
    row.result = merged
    return merged


def _resolve_refinement_outcome(row: AgentJob | None, data: dict[str, Any], today: date) -> str | None:
    explicit = data.get("refinement_outcome")
    if explicit in VALID_REFINEMENT_OUTCOMES or explicit == REFINEMENT_OUTCOME_PENDING:
        return str(explicit)
    if data.get("generated_by") == "ai":
        return REFINEMENT_OUTCOME_REFINED
    if row is not None and row.status == "expired":
        return REFINEMENT_OUTCOME_SKIPPED_EXPIRED
    if (
        row is not None
        and row.status == "pending"
        and data.get("generated_by") != "saved"
        and data.get("study_date") == today.isoformat()
    ):
        return REFINEMENT_OUTCOME_PENDING
    if data.get("handoff"):
        return REFINEMENT_OUTCOME_RULE_FALLBACK
    return None


def _scope(goal, cid):
    return f"goal:{goal.id}" if goal else f"conversation:{cid}" if cid else None


async def _row(db: AsyncSession, uid: int, scope: str) -> AgentJob | None:
    return await db.scalar(
        select(AgentJob)
        .where(
            AgentJob.user_id == uid,
            AgentJob.agent == _CACHE,
            AgentJob.run_key == f"handoff:{scope}",
        )
        .execution_options(populate_existing=True)
    )


async def _saved(db: AsyncSession, goal) -> LearningHandoff | None:
    if goal is None:
        return None
    return await db.scalar(
        select(LearningHandoff)
        .where(LearningHandoff.goal_id == goal.id)
        .order_by(LearningHandoff.study_date.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


def _view(row, saved, today: date, scope, goal, route, *, moment: datetime | None = None):
    data = dict(row.result or {}) if row else {}
    # Explicit web/MCP writes take precedence over a derived copy, even if
    # both refer to the same day and the input fingerprint is unchanged.
    if goal and not saved:
        data = {}
    if saved and (data.get("saved_version"), data.get("study_date")) != (
        saved.version,
        saved.study_date.isoformat(),
    ):
        saved_card = dict(saved.content)
        saved_next = saved_card.get("next_step", "")
        data = {
            "handoff": saved_card,
            "study_date": saved.study_date.isoformat(),
            "version": data.get("version", 0) + saved.version,
            "updated_at": to_utc_iso(saved.updated_at),
            "generated_by": "saved",
            "next_step_overridden": True,
            "auto_next_step": saved_next,
            "automatic_step": saved_next,
        }

    card = data.get("handoff")
    if card:
        raw_directives = data.get("user_directives")
        if isinstance(raw_directives, list):
            auto_step = (
                data.get("auto_next_step")
                or data.get("automatic_step")
                or card["next_step"]
            )
            projected_directives = project_directives_for_read(
                raw_directives, today, now=moment, scope=scope
            )
            active_directives = filter_active_directives(
                raw_directives, today, now=moment, scope=scope
            )
            display = select_display_directive(
                raw_directives, today, now=moment, scope=scope
            )
            if display is not None:
                manual_step = display.get("clause_text") or display.get("raw_text")
                card = {**card, "next_step": manual_step}
                overridden = True
            else:
                manual_step = None
                card = {**card, "next_step": auto_step}
                overridden = False
        else:
            # Legacy record without expiry metadata: preserve text, date, and edit state intact.
            card = dict(card)
            auto_step = (
                data.get("auto_next_step")
                or data.get("automatic_step")
                or card["next_step"]
            )
            overridden = bool(data.get("next_step_overridden"))
            manual_step = card["next_step"] if overridden else None
            projected_directives = []
            active_directives = []
    else:
        auto_step = None
        overridden = False
        manual_step = None
        projected_directives = []
        active_directives = []

    natural_closure = None
    if isinstance(card, dict):
        completed_items = card.get("completed") or []
        real_outputs = [
            {"kind": "answer", "summary": str(item).strip(), "substantive": True}
            for item in completed_items
            if isinstance(item, str) and item.strip()
        ]
        if real_outputs:
            raw_closure = build_natural_closure(
                real_outputs=real_outputs,
                checkpoint_topic=card.get("next_lesson") or card.get("stage"),
                next_question_candidate=card.get("next_step"),
            )
            try:
                card_day = date.fromisoformat(str(data.get("study_date") or today.isoformat()))
            except ValueError:
                card_day = today
            natural_closure = revalidate_closure_hook(
                raw_closure,
                current_scope_key=scope,
                closure_scope_key=scope,
                study_date=card_day,
                current_date=today,
            )

    refinement_outcome = _resolve_refinement_outcome(row, data, today)
    return {
        "status": "ready" if card else "empty",
        "scope_key": scope,
        "goal_id": goal.id if goal else None,
        "goal_title": goal.title if goal else None,
        "study_date": data.get("study_date", today.isoformat()),
        "is_today": data.get("study_date") == today.isoformat(),
        "generated_by": data.get("generated_by"),
        "refinement_outcome": refinement_outcome,
        "refinement_reason": data.get("refinement_reason"),
        "refinement_ai_calls": int(data.get("refinement_ai_calls") or 0),
        "job_status": row.status if row else None,
        "updated_at": data.get("updated_at"),
        "continue_route": route,
        "handoff": card,
        "natural_closure": natural_closure,
        "version": data.get("version", 0),
        "next_step_overridden": overridden,
        "user_edited": overridden,
        "manual_next_step": manual_step,
        "auto_next_step": auto_step,
        "user_directives": projected_directives,
        "active_directives": active_directives,
        "refining": bool(
            row
            and row.status == "pending"
            and data.get("generated_by") != "saved"
            and data.get("study_date") == today.isoformat()
            and refinement_outcome != REFINEMENT_OUTCOME_SKIPPED_BUDGET
        ),
    }


async def _snapshot(db, uid, *, goal_id=None, conversation_id=None, timezone=None, now=None):
    moment = now or utc_now_db()
    _, today, start, end = await resolve_handoff_day(db, uid, timezone, moment)
    goal, cid = await resolve_handoff_scope(
        db, uid, goal_id=goal_id, conversation_id=conversation_id
    )
    scope = _scope(goal, cid)
    # Goal snapshots always use the same ordering, regardless of the opening surface.
    evidence = await _collect_daily_study_evidence(
        db,
        uid,
        goal=goal,
        conversation_id=None if goal else cid,
        start=start,
        end=end,
    )
    row = await _row(db, uid, scope) if scope else None
    saved = await _saved(db, goal)
    view = _view(row, saved, today, scope, goal, evidence["continue_route"], moment=moment)
    if row and view["generated_by"] != "saved" and view["handoff"]:
        previous_route = (row.result or {}).get("continue_route", "")
        if previous_route.startswith("/conversations/") and previous_route != view["continue_route"]:
            still_active = await db.scalar(
                select(ChatConversation.id).where(
                    ChatConversation.user_id == uid,
                    ChatConversation.is_archived.is_(False),
                    ChatConversation.id == int(previous_route.split("/")[-1]),
                )
            )
            if not still_active:
                view.update(
                    status="empty",
                    handoff=None,
                    next_step_overridden=False,
                    user_edited=False,
                    manual_next_step=None,
                    auto_next_step=None,
                    user_directives=[],
                    active_directives=[],
                    refining=False,
                )
        if view["is_today"] and not evidence["has_today_activity"]:
            view.update(
                status="empty",
                handoff=None,
                next_step_overridden=False,
                user_edited=False,
                manual_next_step=None,
                auto_next_step=None,
                user_directives=[],
                active_directives=[],
                refining=False,
            )
    return view, row, saved, evidence


async def current_handoff(db, uid, **kwargs):
    """No model, no write, no stale fallback from a different goal."""
    view, row, _, evidence = await _snapshot(db, uid, **kwargs)
    if (
        row
        and view["is_today"]
        and view["generated_by"] != "saved"
        and row.payload.get("fingerprint") != evidence["evidence_hash"]
    ):
        return None
    return view if view["handoff"] else None


async def _store(
    db: AsyncSession,
    uid: int,
    row: AgentJob,
    view: dict[str, Any],
    saved: LearningHandoff | None,
    automatic: dict[str, Any],
    *,
    directives: list[dict[str, Any]] | None,
    legacy_override: str | None = None,
    moment: datetime,
    local_day: date,
    directive_echo: str | None = None,
):
    auto_step = automatic["next_step"]
    if directives is not None:
        synced = sync_directive_statuses(directives, local_day, now=moment)
        active = filter_active_directives(
            synced, local_day, now=moment, scope=view["scope_key"]
        )
        display = select_display_directive(
            synced, local_day, now=moment, scope=view["scope_key"]
        )
        override_text = (display.get("clause_text") or display.get("raw_text")) if display else None
    else:
        synced = None
        active = []
        override_text = legacy_override

    content = HandoffContent.model_validate(
        {**automatic, "next_step": override_text or auto_step}
    )
    day = date.fromisoformat(view["study_date"])
    saved_version = None
    if view["goal_id"]:
        day_saved = (
            saved
            if saved is not None and saved.study_date == day
            else await db.scalar(
                select(LearningHandoff)
                .where(
                    LearningHandoff.goal_id == view["goal_id"],
                    LearningHandoff.study_date == day,
                )
                .execution_options(populate_existing=True)
            )
        )
        result = await save_handoff(
            db,
            uid,
            HandoffSave(
                goal_id=view["goal_id"],
                study_date=day,
                time_zone=(row.payload or {}).get("timezone"),
                expected_version=day_saved.version if day_saved is not None else 0,
                card=content,
            ),
            now=moment,
        )
        saved_version = result["handoff"]["version"]

    overridden = bool(override_text)
    view.update(
        handoff=content.model_dump(mode="json"),
        version=view["version"] + 1,
        next_step_overridden=overridden,
        user_edited=overridden,
        manual_next_step=override_text,
        auto_next_step=auto_step,
        user_directives=synced if synced is not None else [],
        active_directives=active,
        updated_at=to_utc_iso(moment),
        status="ready",
        refining=row.status == "pending",
    )
    if directive_echo is not None:
        view["directive_echo"] = directive_echo

    stored: dict[str, Any] = {
        **view,
        "automatic_step": auto_step,
        "auto_next_step": auto_step,
        "saved_version": saved_version,
    }
    stored.pop("directive_echo", None)
    if synced is None:
        stored.pop("user_directives", None)
    else:
        stored["user_directives"] = synced
    row.result = stored
    await db.flush()
    return view


async def prepare_handoff(
    db,
    uid,
    *,
    goal_id=None,
    conversation_id=None,
    timezone=None,
    now=None,
    force=False,
    immediate=False,
):
    """Short caller-owned transaction: update the checkpoint and coalesce pending work."""
    moment = now or utc_now_db()
    await lock_user_mutation(db, uid)
    view, row, saved, evidence = await _snapshot(
        db,
        uid,
        goal_id=goal_id,
        conversation_id=conversation_id,
        timezone=timezone,
        now=moment,
    )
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
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_PENDING,
            refinement_reason=None,
            refining=True,
        )
        await db.flush()
        view["refining"] = True
        view["refinement_outcome"] = REFINEMENT_OUTCOME_PENDING
        view["refinement_reason"] = None
        view["job_status"] = "pending"
        return view

    existing_result = dict(row.result or {}) if row else {}
    if row is None:
        row = AgentJob(
            id=uuid4().hex,
            user_id=uid,
            agent=_CACHE,
            task="refine",
            run_key=f"handoff:{view['scope_key']}",
        )
        db.add(row)
        existing_directives: list[dict[str, Any]] | None = []
        legacy_override = None
    elif isinstance(existing_result.get("user_directives"), list):
        existing_directives = existing_result["user_directives"]
        legacy_override = None
    else:
        # Legacy pre-1.2 row without directive expiry metadata: preserve edit state intact.
        existing_directives = None
        legacy_override = view["handoff"]["next_step"] if view["next_step_overridden"] else None

    _, today, _, _ = await resolve_handoff_day(db, uid, timezone, moment)
    previous = view["handoff"]
    prev_auto = existing_result.get("auto_next_step") or existing_result.get("automatic_step")
    # Never inherit an expired/consumed/cancelled override as automatic fallback text.
    if previous and view["is_today"]:
        previous = {"teaching_round": previous.get("teaching_round")}
    elif previous:
        previous = {**previous, "next_step": prev_auto or ""}

    row.payload = {"fingerprint": fingerprint, "timezone": timezone}
    row.lease_owner = row.lease_expires_at = None
    row.status, row.attempt_count = "pending", 0
    row.scheduled_for = (
        moment if immediate else moment + timedelta(minutes=settings.COACH_IDLE_DIGEST_MINUTES)
    )
    view.update(
        study_date=today.isoformat(),
        is_today=True,
        generated_by="heuristic",
        refinement_outcome=REFINEMENT_OUTCOME_PENDING,
        refinement_reason=None,
        refinement_ai_calls=0,
        job_status="pending",
    )
    return await _store(
        db,
        uid,
        row,
        view,
        saved,
        _build_heuristic_handoff(evidence, previous),
        directives=existing_directives,
        legacy_override=legacy_override,
        moment=moment,
        local_day=today,
    )


def _params(scope: str) -> dict[str, int]:
    kind, value = scope.split(":")
    if int(value) > 2147483647:
        raise HandoffError(404, "Handoff not found")
    return {f"{kind}_id": int(value)}


async def change_next_step(
    db: AsyncSession,
    uid: int,
    data: HandoffNextStep,
    *,
    timezone: str | None = None,
    now: datetime | None = None,
    source: str = "manual_edit",
):
    moment = now or utc_now_db()
    await lock_user_mutation(db, uid)
    zone, today, _, _ = await resolve_handoff_day(db, uid, timezone, moment)
    view, row, saved, evidence = await _snapshot(
        db, uid, **_params(data.scope_key), timezone=timezone, now=moment
    )
    if (
        view["scope_key"] != data.scope_key
        or not view["handoff"]
        or view["version"] != data.expected_version
        or view["study_date"] != data.study_date.isoformat()
    ):
        raise HandoffError(409, "Handoff changed. Reload before editing.")

    existing_result = dict(row.result or {}) if row else {}
    saved_is_fresh = bool(
        view["generated_by"] == "saved"
        and (
            row is None
            or existing_result.get("saved_version") != (saved.version if saved else None)
            or existing_result.get("study_date") != (saved.study_date.isoformat() if saved else None)
        )
    )
    if saved_is_fresh:
        base_auto = view["handoff"]["next_step"]
    else:
        base_auto = (
            existing_result.get("auto_next_step")
            or existing_result.get("automatic_step")
            or _build_heuristic_handoff(evidence)["next_step"]
        )

    existing_directives: list[dict[str, Any]] = (
        list(existing_result["user_directives"])
        if isinstance(existing_result.get("user_directives"), list)
        else []
    )

    def _ensure_row() -> AgentJob:
        nonlocal row
        if row is None:
            row = AgentJob(
                id=uuid4().hex,
                user_id=uid,
                agent=_CACHE,
                task="refine",
                status="completed",
                run_key=f"handoff:{data.scope_key}",
                payload={"timezone": timezone, "fingerprint": evidence["evidence_hash"]},
            )
            db.add(row)
        return row

    scope_label = view.get("goal_title") or data.scope_key
    cancel_id = getattr(data, "cancel_directive_id", None)

    if data.next_step is None or cancel_id is not None:
        updated_directives, cancelled_ids = cancel_directives(
            existing_directives,
            scope=data.scope_key,
            local_day=today,
            now=moment,
            directive_id=cancel_id,
        )
        echo = (
            "已撤销自定义安排，恢复自动建议"
            if (cancelled_ids or view["next_step_overridden"])
            else None
        )
        return await _store(
            db,
            uid,
            _ensure_row(),
            view,
            saved,
            {**view["handoff"], "next_step": base_auto},
            directives=updated_directives,
            moment=moment,
            local_day=today,
            directive_echo=echo,
        )

    parsed_items = parse_user_directives(data.next_step)
    has_cancel = any(p.action == "cancel" for p in parsed_items)
    actionable = [
        p
        for p in parsed_items
        if p.action == "directive"
        and p.kind != "long_term_candidate"
        and not p.needs_clarification
    ]
    long_term_items = [
        p for p in parsed_items if p.action == "directive" and p.kind == "long_term_candidate"
    ]
    clarify_items = [p for p in parsed_items if p.needs_clarification]

    if has_cancel and not actionable:
        updated_directives, cancelled_ids = cancel_directives(
            existing_directives,
            scope=data.scope_key,
            local_day=today,
            now=moment,
        )
        echo = (
            "已撤销自定义安排，恢复自动建议"
            if (cancelled_ids or view["next_step_overridden"])
            else None
        )
        return await _store(
            db,
            uid,
            _ensure_row(),
            view,
            saved,
            {**view["handoff"], "next_step": base_auto},
            directives=updated_directives,
            moment=moment,
            local_day=today,
            directive_echo=echo,
        )

    if long_term_items and not actionable:
        candidate = build_directive(
            long_term_items[-1],
            user_id=uid,
            scope=data.scope_key,
            source="chat_verbal" if source == "chat_verbal" else "manual_edit",
            local_day=today,
            created_at=moment,
            timezone=zone,
        )
        return {
            **view,
            "long_term_candidates": [candidate.to_dict()],
            "directive_echo": format_directive_echo(candidate, scope_label=scope_label),
        }

    if clarify_items and not actionable:
        return {
            **view,
            "needs_clarification": True,
            "clarification_reason": clarify_items[-1].clarification_reason,
            "directive_echo": "对象不够明确，请说明具体章节、项目或任务后再调整。",
        }

    directive_source = "chat_verbal" if source == "chat_verbal" else "manual_edit"
    updated_directives = list(existing_directives)
    created_last = None

    if actionable:
        for item in actionable:
            built = build_directive(
                item,
                user_id=uid,
                scope=data.scope_key,
                source=directive_source,
                local_day=today,
                created_at=moment,
                timezone=zone,
            )
            updated_directives = upsert_directive(
                updated_directives, built, local_day=today, now=moment
            )
            created_last = built
    elif directive_source == "manual_edit":
        built = build_manual_directive(
            data.next_step,
            user_id=uid,
            scope=data.scope_key,
            local_day=today,
            created_at=moment,
            timezone=zone,
        )
        updated_directives = upsert_directive(
            updated_directives, built, local_day=today, now=moment
        )
        created_last = built
    else:
        return view

    echo = (
        format_directive_echo(created_last, scope_label=scope_label)
        if created_last is not None
        else None
    )
    return await _store(
        db,
        uid,
        _ensure_row(),
        view,
        saved,
        {**view["handoff"], "next_step": base_auto},
        directives=updated_directives,
        moment=moment,
        local_day=today,
        directive_echo=echo,
    )


async def apply_chat_instruction(
    db: AsyncSession,
    uid: int,
    view: dict[str, Any] | None,
    message: str,
    *,
    timezone: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Parse speaker directives from chat via `learning_directives` without writing quotes/questions."""
    if not view or not view.get("handoff"):
        return {"applied": False, "action": "none", "directives": [], "echo": None}

    parsed_items = parse_user_directives(message)
    if not parsed_items:
        return {"applied": False, "action": "none", "directives": [], "echo": None}

    moment = now or utc_now_db()
    has_cancel = any(p.action == "cancel" for p in parsed_items)
    actionable = [
        p
        for p in parsed_items
        if p.action == "directive"
        and p.kind != "long_term_candidate"
        and not p.needs_clarification
    ]
    long_term_items = [
        p for p in parsed_items if p.action == "directive" and p.kind == "long_term_candidate"
    ]
    clarify_items = [p for p in parsed_items if p.needs_clarification]

    if long_term_items and not actionable and not has_cancel:
        zone, today, _, _ = await resolve_handoff_day(db, uid, timezone, moment)
        scope_label = view.get("goal_title") or view["scope_key"]
        candidates = [
            build_directive(
                item,
                user_id=uid,
                scope=view["scope_key"],
                source="chat_verbal",
                local_day=today,
                created_at=moment,
                timezone=zone,
            )
            for item in long_term_items
        ]
        return {
            "applied": False,
            "action": "long_term_candidate",
            "directives": [],
            "candidates": [c.to_dict() for c in candidates],
            "echo": format_directive_echo(candidates[-1], scope_label=scope_label),
        }

    if clarify_items and not actionable and not has_cancel:
        return {
            "applied": False,
            "action": "clarify",
            "needs_clarification": True,
            "clarification_reason": clarify_items[-1].clarification_reason,
            "directives": [],
            "echo": "对象不够明确，请说明具体章节、项目或任务后再调整。",
        }

    if has_cancel and not actionable:
        has_live_directive = bool(view.get("next_step_overridden")) or any(
            d.get("status") in ("pending", "active")
            for d in (view.get("user_directives") or ())
        )
        if not has_live_directive:
            row = await _row(db, uid, view["scope_key"])
            stored_directives = (row.result or {}).get("user_directives") if row else None
            has_live_directive = isinstance(stored_directives, list) and any(
                d.get("status") in ("pending", "active") for d in stored_directives
            )
        if not has_live_directive:
            return {"applied": False, "action": "none", "directives": [], "echo": None}
        updated = await change_next_step(
            db,
            uid,
            HandoffNextStep(
                scope_key=view["scope_key"],
                expected_version=view["version"],
                study_date=view["study_date"],
                next_step=None,
            ),
            timezone=timezone,
            now=moment,
            source="chat_verbal",
        )
        return {
            "applied": True,
            "action": "cancel",
            "directives": [],
            "echo": updated.get("directive_echo"),
            "handoff": updated,
        }

    if not actionable:
        return {"applied": False, "action": "none", "directives": [], "echo": None}

    text = message.strip()
    if len(text) > 400:
        text = "；".join(item.clause_text for item in actionable)[:400]
    updated = await change_next_step(
        db,
        uid,
        HandoffNextStep(
            scope_key=view["scope_key"],
            expected_version=view["version"],
            study_date=view["study_date"],
            next_step=text,
        ),
        timezone=timezone,
        now=moment,
        source="chat_verbal",
    )
    live_directives = [
        d for d in (updated.get("user_directives") or []) if d.get("status") in ("pending", "active")
    ]
    return {
        "applied": True,
        "action": "directive",
        "directives": live_directives,
        "echo": updated.get("directive_echo"),
        "handoff": updated,
    }


async def get_active_directives(
    db: AsyncSession,
    user_id: int,
    scope: str,
    local_day: date,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Read-only active directives for `(user_id, scope, local_day)` without mutating DB."""
    row = await _row(db, user_id, scope)
    if row is None:
        return []
    raw_directives = (row.result or {}).get("user_directives")
    if not isinstance(raw_directives, list):
        return []
    return filter_active_directives(raw_directives, local_day, now=now, scope=scope)


async def _sync_row_directives_mutation(
    db: AsyncSession,
    user_id: int,
    scope: str,
    row: AgentJob,
    updated_directives: list[dict[str, Any]],
    *,
    local_day: date,
    moment: datetime,
) -> None:
    data = dict(row.result or {})
    synced = sync_directive_statuses(updated_directives, local_day, now=moment)
    active = filter_active_directives(synced, local_day, now=moment, scope=scope)
    display = select_display_directive(synced, local_day, now=moment, scope=scope)

    card = dict(data["handoff"]) if data.get("handoff") else None
    auto_step = data.get("auto_next_step") or data.get("automatic_step")
    if card and auto_step is None:
        auto_step = card["next_step"]
    override_text = (display.get("clause_text") or display.get("raw_text")) if display else None

    saved_version = data.get("saved_version")
    if card is not None and auto_step is not None:
        card["next_step"] = override_text or auto_step
        if scope.startswith("goal:") and data.get("study_date"):
            goal_id = int(scope.split(":")[1])
            saved = await db.scalar(
                select(LearningHandoff)
                .where(
                    LearningHandoff.goal_id == goal_id,
                    LearningHandoff.study_date == date.fromisoformat(data["study_date"]),
                )
                .execution_options(populate_existing=True)
            )
            if saved is not None and saved.version == saved_version:
                validated = HandoffContent.model_validate(card)
                res = await save_handoff(
                    db,
                    user_id,
                    HandoffSave(
                        goal_id=goal_id,
                        study_date=saved.study_date,
                        time_zone=(row.payload or {}).get("timezone"),
                        expected_version=saved.version,
                        card=validated,
                    ),
                    now=moment,
                )
                saved_version = res["handoff"]["version"]

    overridden = bool(override_text)
    data.update(
        handoff=card,
        version=int(data.get("version", 0)) + 1,
        updated_at=to_utc_iso(moment),
        next_step_overridden=overridden,
        user_edited=overridden,
        manual_next_step=override_text,
        auto_next_step=auto_step,
        automatic_step=auto_step,
        user_directives=synced,
        active_directives=active,
        saved_version=saved_version,
    )
    row.result = data
    await db.flush()


async def consume_matching_directives(
    db: AsyncSession,
    user_id: int,
    scope: str,
    *,
    target_kind: str | None = None,
    target_id: int | str | None = None,
    target_label: str | None = None,
    event_id: str,
    occurred_at: datetime,
    local_day: date,
    substantive: bool = True,
    event_type: str | None = None,
    directive_id: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Idempotently consume matching active directives for a substantive study event."""
    if not substantive or (
        event_type and event_type.strip().lower() in NON_SUBSTANTIVE_EVENT_TYPES
    ):
        return {
            "changed": False,
            "consumed_ids": [],
            "already_consumed_ids": [],
            "active_directives": await get_active_directives(
                db, user_id, scope, local_day, now=occurred_at
            ),
        }

    await lock_user_mutation(db, user_id)
    row = await _row(db, user_id, scope)
    if row is None or not isinstance((row.result or {}).get("user_directives"), list):
        return {
            "changed": False,
            "consumed_ids": [],
            "already_consumed_ids": [],
            "active_directives": [],
        }

    result = apply_directive_consumption(
        row.result["user_directives"],
        scope=scope,
        target_kind=target_kind,
        target_id=target_id,
        target_label=target_label,
        event_id=event_id,
        event_occurred_at=occurred_at,
        local_day=local_day,
        substantive=substantive,
        event_type=event_type,
        directive_id=directive_id,
        expected_version=expected_version,
    )
    if result.changed:
        await _sync_row_directives_mutation(
            db,
            user_id,
            scope,
            row,
            result.directives,
            local_day=local_day,
            moment=occurred_at,
        )
    active = filter_active_directives(
        result.directives, local_day, now=occurred_at, scope=scope
    )
    return {
        "changed": result.changed,
        "consumed_ids": result.consumed_ids,
        "already_consumed_ids": result.already_consumed_ids,
        "active_directives": active,
    }


async def invalidate_scope_directives(
    db: AsyncSession,
    user_id: int,
    scope: str,
    *,
    target_kind: str,
    target_id: int | str | None = None,
    target_label: str | None = None,
    local_day: date,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Invalidate pending/active directives in `scope` whose target was deleted or archived."""
    moment = now or utc_now_db()
    await lock_user_mutation(db, user_id)
    row = await _row(db, user_id, scope)
    if row is None or not isinstance((row.result or {}).get("user_directives"), list):
        return {"changed": False, "invalidated_ids": [], "active_directives": []}

    updated, invalidated_ids = invalidate_directives_for_target(
        row.result["user_directives"],
        scope=scope,
        target_kind=target_kind,
        target_id=target_id,
        target_label=target_label,
    )
    if invalidated_ids:
        await _sync_row_directives_mutation(
            db, user_id, scope, row, updated, local_day=local_day, moment=moment
        )
    return {
        "changed": bool(invalidated_ids),
        "invalidated_ids": invalidated_ids,
        "active_directives": filter_active_directives(
            updated, local_day, now=moment, scope=scope
        ),
    }


async def _permitted(db, uid):
    pref = await db.get(CoachPreference, uid, populate_existing=True)
    return pref is None or (
        pref.enabled and pref.ai_judgement_enabled and pref.silent_reflection_enabled
    )


async def refine_handoff(
    db,
    uid,
    scope,
    *,
    now=None,
    create_provider_fn=None,
    offline: bool = False,
):
    """Own the lease transaction, release it before network I/O, then fence publication.

    F9 / D15-D16 contract:
    - Never masquerade a skipped/expired/offline/rule-fallback job as AI-refined (`completed`).
    - Yesterday's job keeps its original `study_date` and transitions to `expired` with 0 AI calls.
    - Late AI refinement NEVER overwrites newer user directives, edits, or revocations.
    - Repeated wakeup/recovery is strictly idempotent (same valid input -> at most 1 prep result).
    """
    moment = to_db_utc(now) if now is not None else utc_now_db()
    await lock_user_mutation(db, uid)
    scheduled = await _row(db, uid, scope)
    if not scheduled:
        raise HandoffError(404, "Handoff not found")
    params = {**_params(scope), "timezone": scheduled.payload.get("timezone")}
    view, row, _, evidence = await _snapshot(db, uid, **params, now=moment)
    if view["scope_key"] != scope:
        scheduled.status = "cancelled"
        scheduled.lease_owner = scheduled.lease_expires_at = None
        _set_row_meta(
            scheduled,
            refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
            refinement_reason="scope_archived_or_changed",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        raise HandoffError(409, "Handoff scope changed")

    # F9 fix: Cross-day / expired job must NOT transition pending -> completed as if AI-refined,
    # must keep its original study_date, must NEVER fabricate today's study fact, and makes 0 AI calls.
    if not view["is_today"]:
        row.status = "expired"
        row.lease_owner = row.lease_expires_at = None
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
            refinement_reason="expired_study_day",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
            "refinement_reason": "expired_study_day",
            "job_status": "expired",
        }

    # Already AI-refined for this valid checkpoint -> idempotent no-op (0 extra model charges).
    if view["generated_by"] == "ai" and row.status == "completed":
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_REFINED,
            "job_status": "completed",
        }

    if view["generated_by"] == "saved":
        row.status = "completed"
        row.lease_owner = row.lease_expires_at = None
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_RULE_FALLBACK,
            refinement_reason="user_saved_handoff",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_RULE_FALLBACK,
            "refinement_reason": "user_saved_handoff",
            "job_status": "completed",
        }

    if not evidence["has_today_activity"]:
        row.status = "expired"
        row.lease_owner = row.lease_expires_at = None
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
            refinement_reason="no_today_activity",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
            "refinement_reason": "no_today_activity",
            "job_status": "expired",
        }

    if not await _permitted(db, uid):
        row.status = "skipped"
        row.lease_owner = row.lease_expires_at = None
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_RULE_FALLBACK,
            refinement_reason="ai_refinement_not_permitted",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_RULE_FALLBACK,
            "refinement_reason": "ai_refinement_not_permitted",
            "job_status": "skipped",
        }

    if row.attempt_count >= _MAX_ATTEMPTS:
        row.status = "fallback"
        row.lease_owner = row.lease_expires_at = None
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_RULE_FALLBACK,
            refinement_reason="max_attempts_rule_fallback",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_RULE_FALLBACK,
            "refinement_reason": "max_attempts_rule_fallback",
            "job_status": "fallback",
        }

    if row.status != "pending":
        await db.commit()
        return {**view, "refining": False, "job_status": row.status}

    if row.payload.get("fingerprint") != evidence["evidence_hash"]:
        view = await prepare_handoff(db, uid, **params, now=moment, immediate=True)
        await db.commit()
        return view
    if row.scheduled_for > moment or (row.lease_owner and row.lease_expires_at > moment):
        await db.commit()
        return view

    if offline:
        row.scheduled_for = moment + timedelta(minutes=2)
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
            refinement_reason="device_offline",
            refinement_checked_at=to_utc_iso(moment),
            refining=True,
        )
        await db.commit()
        return {
            **view,
            "refining": True,
            "refinement_outcome": REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
            "refinement_reason": "device_offline",
            "job_status": row.status,
        }

    from app.services.context_builder import estimate_tokens

    estimate = estimate_tokens(json.dumps(evidence, ensure_ascii=False)) + 1800
    budget = await get_agent_kernel_daily_budget(
        db,
        uid,
        now=moment,
        model_call_limit=settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
        estimated_token_limit=settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER,
    )
    if budget["remaining_model_calls"] < 1 or budget["remaining_estimated_tokens"] < estimate:
        row.scheduled_for = moment.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        _set_row_meta(
            row,
            refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_BUDGET,
            refinement_reason="daily_budget_exhausted",
            refinement_checked_at=to_utc_iso(moment),
            refining=False,
        )
        await db.commit()
        return {
            **view,
            "refining": False,
            "refinement_outcome": REFINEMENT_OUTCOME_SKIPPED_BUDGET,
            "refinement_reason": "daily_budget_exhausted",
            "job_status": row.status,
        }

    token = uuid4().hex
    row.lease_owner, row.lease_expires_at = token, moment + timedelta(minutes=2)
    row.attempt_count += 1
    db.add(
        AgentJob(
            id=token,
            user_id=uid,
            agent=_RUN,
            task="refine",
            started_at=moment,
            status="running",
            result={"usage": {"run_model_calls": 1, "run_estimated_total_tokens": estimate}},
        )
    )
    await db.commit()
    card = await _synthesize_handoff_with_ai(
        db, uid, evidence, view["handoff"], create_provider_fn=create_provider_fn
    )
    await db.rollback()
    finished = to_db_utc(now) if now is not None else utc_now_db()
    await lock_user_mutation(db, uid)
    run = await db.get(AgentJob, token)
    if run is None:
        raise HandoffError(404, "Handoff no longer available")
    run.status, run.finished_at = ("completed" if card else "failed"), finished
    current, row, saved, latest = await _snapshot(db, uid, **params, now=finished)
    if row and row.lease_owner == token:
        prev_ai_calls = int((row.result or {}).get("refinement_ai_calls") or 0)
        ai_calls_now = prev_ai_calls + 1
        valid = (
            current["scope_key"] == scope
            and current["status"] == "ready"
            and current["version"] == view["version"]
            and current["is_today"]
            and current["generated_by"] != "saved"
            and row.lease_expires_at > finished
            and latest["evidence_hash"] == evidence["evidence_hash"]
            and await _permitted(db, uid)
        )
        row.lease_owner = row.lease_expires_at = None
        if valid and card:
            row.status = "completed"
            _, today, _, _ = await resolve_handoff_day(
                db, uid, params.get("timezone"), finished
            )
            raw_directives = (row.result or {}).get("user_directives")
            if isinstance(raw_directives, list):
                directives = raw_directives
                legacy_override = None
            else:
                directives = None
                legacy_override = (
                    current["handoff"]["next_step"]
                    if current["next_step_overridden"]
                    else None
                )
            current.update(
                generated_by="ai",
                refinement_outcome=REFINEMENT_OUTCOME_REFINED,
                refinement_reason="ai_refined",
                refinement_ai_calls=ai_calls_now,
                job_status="completed",
            )
            await _store(
                db,
                uid,
                row,
                current,
                saved,
                card,
                directives=directives,
                legacy_override=legacy_override,
                moment=finished,
                local_day=today,
            )
            _set_row_meta(
                row,
                refinement_outcome=REFINEMENT_OUTCOME_REFINED,
                refinement_reason="ai_refined",
                refinement_ai_calls=ai_calls_now,
                refinement_checked_at=to_utc_iso(finished),
                refining=False,
            )
        elif card is not None and not valid:
            # Late AI refinement MUST NOT overwrite newer user directives, edits, or revocations.
            if current["scope_key"] != scope or current["status"] == "empty":
                row.status = "cancelled"
                outcome, reason_code = REFINEMENT_OUTCOME_SKIPPED_EXPIRED, "scope_archived_or_changed"
            elif not current["is_today"]:
                row.status = "expired"
                outcome, reason_code = REFINEMENT_OUTCOME_SKIPPED_EXPIRED, "expired_during_refinement"
            else:
                row.status = "skipped"
                outcome = REFINEMENT_OUTCOME_RULE_FALLBACK
                reason_code = (
                    "superseded_by_newer_user_edit"
                    if current["version"] != view["version"] or current["generated_by"] == "saved"
                    else "stale_evidence_or_lease"
                )
            _set_row_meta(
                row,
                refinement_outcome=outcome,
                refinement_reason=reason_code,
                refinement_ai_calls=ai_calls_now,
                refinement_checked_at=to_utc_iso(finished),
                refining=False,
            )
            current.update(
                refinement_outcome=outcome,
                refinement_reason=reason_code,
                refinement_ai_calls=ai_calls_now,
                job_status=row.status,
            )
        elif (
            row.attempt_count < _MAX_ATTEMPTS
            and current["is_today"]
            and current["generated_by"] != "saved"
            and latest["has_today_activity"]
            and await _permitted(db, uid)
        ):
            row.status = "pending"
            row.scheduled_for = finished + timedelta(minutes=2 ** row.attempt_count)
            _set_row_meta(
                row,
                refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
                refinement_reason="provider_unavailable_or_offline",
                refinement_ai_calls=ai_calls_now,
                refinement_checked_at=to_utc_iso(finished),
                refining=True,
            )
            current.update(
                refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
                refinement_reason="provider_unavailable_or_offline",
                refinement_ai_calls=ai_calls_now,
                job_status="pending",
            )
        elif not current["is_today"]:
            row.status = "expired"
            _set_row_meta(
                row,
                refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
                refinement_reason="expired_during_refinement",
                refinement_ai_calls=ai_calls_now,
                refinement_checked_at=to_utc_iso(finished),
                refining=False,
            )
            current.update(
                refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
                refinement_reason="expired_during_refinement",
                refinement_ai_calls=ai_calls_now,
                job_status="expired",
            )
        else:
            row.status = "fallback"
            _set_row_meta(
                row,
                refinement_outcome=REFINEMENT_OUTCOME_RULE_FALLBACK,
                refinement_reason="max_attempts_rule_fallback",
                refinement_ai_calls=ai_calls_now,
                refinement_checked_at=to_utc_iso(finished),
                refining=False,
            )
            current.update(
                refinement_outcome=REFINEMENT_OUTCOME_RULE_FALLBACK,
                refinement_reason="max_attempts_rule_fallback",
                refinement_ai_calls=ai_calls_now,
                job_status="fallback",
            )
        current["refining"] = row.status == "pending"
    await db.commit()
    if current["scope_key"] != scope:
        raise HandoffError(409, "Handoff scope changed")
    return current


async def run_due_handoffs(
    factory,
    *,
    now=None,
    limit=4,
    create_provider_fn=None,
    offline: bool = False,
) -> dict[str, Any]:
    moment = to_db_utc(now) if now is not None else utc_now_db()
    async with factory() as db:
        jobs = (
            await db.execute(
                select(AgentJob.user_id, AgentJob.run_key)
                .where(
                    AgentJob.agent == _CACHE,
                    AgentJob.status == "pending",
                    AgentJob.scheduled_for <= moment,
                    or_(AgentJob.lease_expires_at.is_(None), AgentJob.lease_expires_at <= moment),
                )
                .order_by(AgentJob.scheduled_for, AgentJob.id)
                .limit(limit)
            )
        ).all()

    summary: dict[str, Any] = {
        "checked": 0,
        "ai_calls": 0,
        "outcomes": {
            REFINEMENT_OUTCOME_REFINED: 0,
            REFINEMENT_OUTCOME_RULE_FALLBACK: 0,
            REFINEMENT_OUTCOME_SKIPPED_EXPIRED: 0,
            REFINEMENT_OUTCOME_SKIPPED_BUDGET: 0,
            REFINEMENT_OUTCOME_SKIPPED_OFFLINE: 0,
            "failed": 0,
        },
        "items": [],
    }
    for uid, key in jobs:
        scope = key.removeprefix("handoff:")
        summary["checked"] += 1
        async with factory() as db:
            prev_row = await _row(db, uid, scope)
            prev_calls = int(((prev_row.result or {}).get("refinement_ai_calls")) or 0) if prev_row else 0
            try:
                res = await refine_handoff(
                    db,
                    uid,
                    scope,
                    now=now,
                    create_provider_fn=create_provider_fn,
                    offline=offline,
                )
                outcome = res.get("refinement_outcome") or REFINEMENT_OUTCOME_RULE_FALLBACK
                delta_calls = max(0, int(res.get("refinement_ai_calls") or 0) - prev_calls)
                summary["ai_calls"] += delta_calls
                if outcome in summary["outcomes"]:
                    summary["outcomes"][outcome] += 1
                summary["items"].append({
                    "user_id": uid,
                    "scope_key": scope,
                    "study_date": res.get("study_date"),
                    "job_status": res.get("job_status"),
                    "generated_by": res.get("generated_by"),
                    "refinement_outcome": outcome,
                    "refinement_reason": res.get("refinement_reason"),
                    "ai_calls": delta_calls,
                })
            except HandoffError:
                await db.rollback()
                await lock_user_mutation(db, uid)
                row = await _row(db, uid, scope)
                if row:
                    row.status = "cancelled"
                    row.lease_owner = row.lease_expires_at = None
                    _set_row_meta(
                        row,
                        refinement_outcome=REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
                        refinement_reason="scope_archived_or_changed",
                        refinement_checked_at=to_utc_iso(moment),
                        refining=False,
                    )
                await db.commit()
                summary["outcomes"][REFINEMENT_OUTCOME_SKIPPED_EXPIRED] += 1
                summary["items"].append({
                    "user_id": uid,
                    "scope_key": scope,
                    "study_date": (row.result or {}).get("study_date") if row else None,
                    "job_status": "cancelled",
                    "generated_by": (row.result or {}).get("generated_by") if row else None,
                    "refinement_outcome": REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
                    "refinement_reason": "scope_archived_or_changed",
                    "ai_calls": 0,
                })
            except Exception as exc:
                summary["outcomes"]["failed"] += 1
                logger.warning(
                    "handoff refinement failed uid=%s error=%s", uid, type(exc).__name__
                )
    return summary
