"""Autonomous coach runtime API."""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.user import User
from app.models.coach import CoachNudge
from app.services.chat_question_sets import (
    DisplayQuestionRequest, SubmitQuestionSetRequest, coach_feedback_generator,
    record_question_display, submit_question_set_answers,
)
from app.services.coach_action_service import coach_nudge_to_dict, list_coach_nudges, mark_coach_nudge_shown
from app.services.coach_action_attempt_service import (
    ACTIVE_ATTEMPT_STATUSES,
    bind_coach_attempt_to_domain_event,
    get_coach_action_attempt,
    get_coach_nudge_replay,
    list_coach_action_attempts,
    start_coach_action_attempt,
)
from app.services.coach_event_service import get_coach_event, list_recent_coach_events, record_coach_event
from app.services.coach_feedback_service import record_coach_feedback
from app.services.coach_learning_service import list_skill_stats
from app.services.coach_preference_service import get_or_create_coach_preferences, update_coach_preferences
from app.services.coach_skills.registry import coach_skill_registry
from app.services.coach_runtime_service import evaluate_coach_event
from app.services.coach_time_service import normalize_coach_time_zone, parse_quiet_hour
from app.services.coach_workflow_service import advance_coach_workflow, list_coach_workflows, start_coach_workflow
from app.services.learning_event_service import record_learning_event
from app.services.agent_service import execute_agent_write_draft
from app.services.note_quote_service import attach_note_quote_feedback
from app.services.learning_session_context import LearningScopeNotFound, build_learning_session_context
from app.services.notification_service import mark_source_read
from app.utils.error_safety import redact_sensitive_text, safe_exception_summary

router = APIRouter()


class InsightRespondRequest(BaseModel):
    action: Literal["discuss", "dismiss", "inaccurate", "snooze"]
    reply_text: str | None = Field(None, max_length=4000)
    reason: str | None = Field(None, max_length=1000)


@router.get("/insights")
async def get_insights(
    status: Literal["active", "all", "discussed", "dismissed"] = "active",
    limit: int = Query(10, ge=1, le=30),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.metacognitive_synthesis_service import list_metacognitive_insights
    result = await list_metacognitive_insights(db, int(current_user.id), status=status, limit=limit)
    await db.commit()
    return result


class BatchDeleteInsightsRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)


class BatchDeleteJournalsRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=100)


@router.post("/insights/refresh")
async def refresh_insights(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.metacognitive_synthesis_service import refresh_metacognitive_insights
    result = await refresh_metacognitive_insights(
        db, int(current_user.id), release_db_during_llm=True, manual=True,
    )
    await db.commit()
    return result


@router.delete("/insights/{insight_id}")
async def delete_insight(
    insight_id: str,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.models.coach import CoachMetacognitiveInsight
    row = await db.scalar(select(CoachMetacognitiveInsight).where(
        CoachMetacognitiveInsight.id == insight_id,
        CoachMetacognitiveInsight.user_id == int(current_user.id),
    ))
    if not row:
        raise HTTPException(status_code=404, detail="Insight not found")
    await db.delete(row)
    await db.commit()
    return {"ok": True, "deleted": True, "id": insight_id}


@router.post("/insights/batch-delete")
async def batch_delete_insights(
    body: BatchDeleteInsightsRequest,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.models.coach import CoachMetacognitiveInsight
    unique_ids = list(dict.fromkeys(str(i).strip() for i in body.ids if str(i or "").strip()))
    if not unique_ids:
        return {"ok": True, "deleted_ids": [], "deleted_count": 0}
    rows = list((await db.scalars(select(CoachMetacognitiveInsight).where(
        CoachMetacognitiveInsight.user_id == int(current_user.id),
        CoachMetacognitiveInsight.id.in_(unique_ids),
    ))).all())
    deleted_ids = [row.id for row in rows]
    for row in rows:
        await db.delete(row)
    await db.commit()
    return {"ok": True, "deleted_ids": deleted_ids, "deleted_count": len(deleted_ids)}


@router.post("/insights/{insight_id}/shown")
async def show_insight(
    insight_id: str,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.metacognitive_synthesis_service import mark_insight_shown
    result = await mark_insight_shown(db, int(current_user.id), insight_id)
    await db.commit()
    return result


@router.post("/insights/{insight_id}/respond")
async def respond_insight(
    insight_id: str, body: InsightRespondRequest,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.metacognitive_synthesis_service import respond_to_insight
    result = await respond_to_insight(db, int(current_user.id), insight_id, **body.model_dump())
    await db.commit()
    return result
from app.routers.coach_personas import router as persona_import_router
router.include_router(persona_import_router)
logger = logging.getLogger(__name__)

class FrictionActionRequest(BaseModel):
    commitment_id: str = Field(..., min_length=1, max_length=120)
    action: Literal["escape_used", "opt_out", "confirm_obstacle"]
    goal_id: int | None = Field(None, gt=0)
    mode: Literal["1min", "alt"] | None = None
    reason: str | None = None


@router.post("/friction/action")
async def friction_action(body: FrictionActionRequest,
                          db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    from app.services.learning_friction_service import record_friction_action
    try:
        result = await record_friction_action(db, int(current_user.id), **body.model_dump())
        await db.commit()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/learning/calibration")
async def learning_calibration(days: int = Query(30, ge=7, le=90),
                               db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    from app.services.coach_learning_service import build_proactive_calibration_report
    return await build_proactive_calibration_report(db, int(current_user.id), days=days)


class OpeningProbeAnswerRequest(BaseModel):
    hook_id: str = Field(..., min_length=1, max_length=120)
    conversation_id: int
    turn_id: str = Field(..., min_length=1, max_length=64)
    user_answer: str = Field(..., min_length=1, max_length=20000)
    role: str = "check"
    concept_id: int | None = None
    commitment_id: str | None = None
    nudge_id: str | None = None
    prompt_question: str | None = None


@router.post("/probes/answer")
async def answer_opening_probe(body: OpeningProbeAnswerRequest,
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    from app.services.coach_action_attempt_service import record_opening_probe_answer
    try:
        if body.hook_id.startswith("chk:note_diag:"):
            from app.services.note_diagnosis_service import answer_note_probe
            result = await answer_note_probe(db, current_user.id, hook_id=body.hook_id,
                conversation_id=body.conversation_id, turn_id=body.turn_id,
                user_answer=body.user_answer, prompt_question=body.prompt_question)
        else:
            result = await record_opening_probe_answer(db, current_user.id, **body.model_dump())
        await db.commit()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

class CoachEventCreateRequest(BaseModel):
    event_type: str = Field(..., max_length=100)
    source: str = Field("frontend", max_length=50)
    channel: str | None = Field(None, max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict)
    severity: str = Field("info", max_length=20)
    dedupe_key: str | None = Field(None, max_length=160)


class CoachEvaluateRequest(BaseModel):
    event_id: str | None = None
    event: CoachEventCreateRequest | None = None
    include_recent_notes: bool = True
    include_memories: bool = True


class CoachFeedbackRequest(BaseModel):
    outcome: Literal[
        "helpful",
        "accepted",
        "started",
        "completed",
        "abandoned",
        "later",
        "snoozed",
        "dismissed",
        "too_disruptive",
        "too_hard",
        "too_easy",
        "irrelevant",
        "not_my_style",
    ]
    notes: str | None = None


class CoachPreferencePatch(BaseModel):
    persona_id: str | None = Field(None, max_length=40)
    enabled: bool | None = None
    proactive_enabled: bool | None = None
    silent_reflection_enabled: bool | None = None
    memory_compaction_mode: Literal["semi_auto", "manual", "off"] | None = None
    cross_domain_transfer_enabled: bool | None = None
    proactivity_level: Literal["quiet", "medium", "active"] | None = None
    ai_judgement_enabled: bool | None = None
    sleep_consolidation_enabled: bool | None = None
    review_reminder_enabled: bool | None = None
    review_reminder_time: str | None = Field(None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    desktop_notifications_enabled: bool | None = None
    time_zone: str | None = Field(None, max_length=64)
    time_zone_auto: bool | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    max_nudges_per_day: int | None = None
    min_minutes_between_nudges: int | None = None
    allowed_channels: list[str] | None = None
    disabled_skill_ids: list[str] | None = None
    orb_name: str | None = Field(None, max_length=40)
    orb_avatar_url: str | None = Field(None, max_length=500)
    orb_style: Literal[
        "lantern", "bearded_elder", "seal", "ember_jade", "freeform",
        "classic", "aurora", "amber", "mint", "obsidian",
    ] | None = None

    @field_validator("review_reminder_time")
    @classmethod
    def validate_review_reminder_time(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("review_reminder_time must be HH:mm")
        return value

    @field_validator("time_zone")
    @classmethod
    def validate_time_zone(cls, value: str | None) -> str | None:
        return normalize_coach_time_zone(value) if value is not None else None

    @field_validator("quiet_hours_start", "quiet_hours_end")
    @classmethod
    def validate_quiet_hour(cls, value: str | None) -> str | None:
        parsed = parse_quiet_hour(value)
        return parsed.strftime("%H:%M") if parsed else None


class CoachWorkflowStartRequest(BaseModel):
    workflow_type: Literal["weekly_review_planning", "exam_sprint", "comeback_plan", "guided_reflection"]
    event_id: str | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    pending_draft: dict[str, Any] | None = None


class CoachWorkflowAdvanceRequest(BaseModel):
    action: str = Field("advance", max_length=80)
    step: str | None = Field(None, max_length=80)
    status: Literal["active", "paused", "completed", "cancelled"] | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    pending_draft: dict[str, Any] | None = None


class CoachDraftConfirmRequest(BaseModel):
    attempt_id: str = Field(..., min_length=1, max_length=40)


@router.post("/events")
async def create_event(
    body: CoachEventCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await record_coach_event(
            db,
            int(current_user.id),
            body.event_type,
            body.source,
            body.payload,
            body.severity,
            dedupe_key=body.dedupe_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc


@router.get("/events")
async def list_events(
    limit: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await list_recent_coach_events(db, int(current_user.id), limit=limit)


@router.post("/evaluate")
async def evaluate_coach(
    body: CoachEvaluateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user_id = int(current_user.id)
    event: dict[str, Any] | None = None
    if body.event_id:
        event = await get_coach_event(db, user_id, body.event_id)
        if not event:
            raise HTTPException(status_code=404, detail="Coach event 不存在")
    elif body.event:
        event = await record_coach_event(
            db,
            user_id,
            body.event.event_type,
            body.event.source,
            body.event.payload,
            body.event.severity,
            dedupe_key=body.event.dedupe_key,
        )
        if body.event.channel:
            event["channel"] = body.event.channel
    else:
        event = {
            "id": None,
            "user_id": user_id,
            "event_type": "app.evaluate",
            "source": "frontend",
            "severity": "info",
            "payload": {},
        }

    # Source and channel fields in this public endpoint are user-controlled.
    # A reactive chat event is exempt from automatic nudge quotas only if it
    # refers to a conversation owned by the authenticated user.
    from app.models.chat import ChatConversation
    conversation_id = (event.get("payload") or {}).get("conversation_id")
    verified_chat = bool(
        event.get("source") == "chat"
        and str(event.get("event_type") or "").startswith("chat.")
        and type(conversation_id) is int
        and await db.scalar(select(ChatConversation.id).where(
            ChatConversation.id == conversation_id,
            ChatConversation.user_id == user_id,
        ))
    )
    try:
        return await evaluate_coach_event(
            db,
            user_id,
            event,
            include_recent_notes=body.include_recent_notes,
            include_memories=body.include_memories,
            explicit_chat=verified_chat,
        )
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=redact_sensitive_text(exc)) from exc


_NEXT_ACTION_COPY = {
    "continue_task": ("还有未完成的学习任务。", "继续学习"),
    "prepare_task": ("下一项学习任务已经安排。", "查看学习任务"),
    "complete_remediation": ("复测前还有一项补学任务。", "查看补学"),
    "select_retest_question": ("复测还缺一道有来源的题。", "选择复测题"),
    "take_retest": ("有一道延迟复测可以开始了。", "打开复测"),
    "review_assessment": ("这次复测已作答，等待复核。", "查看复测"),
    "review_failed_retest": ("上次独立复测仍有错。先核对证据、确认错因，再选择少量补学；不能直接标为已掌握。", "查看复测"),
    "wait_for_retest": ("复测还未到期。", "查看复测安排"),
    "choose_practice": ("当前目标暂无到期任务。", "查看学习目标"),
    "choose_goal": ("选一个学习目标，再查看它的进度。", "查看目标"),
    "clarify_goal": ("设置一个学习目标，就可以按目标推荐下一步。", "查看目标"),
    "review_due": ("有到期的内容可以复习。", "开始复习"),
}


@router.get("/context/next-action")
async def get_next_coach_action(
    goal_id: int | None = Query(None, gt=0),
    task_id: int | None = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Project one existing, account-owned next step for a manual Coach request."""
    from app.services.learning_focus_service import resolve_learning_focus
    try:
        focus = await resolve_learning_focus(db, current_user.id, goal_id=goal_id, task_id=task_id)
    except LearningScopeNotFound as exc:
        raise HTTPException(404, "学习目标或任务不存在") from exc

    primary = focus["primary_focus"]
    return {key: primary[key] for key in ("kind", "reason", "label", "route", "action_id")}


@router.get("/focus")
async def get_learning_focus(
    goal_id: int | None = Query(None, gt=0),
    task_id: int | None = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.learning_focus_service import resolve_learning_focus
    try:
        return await resolve_learning_focus(db, current_user.id, goal_id=goal_id, task_id=task_id)
    except LearningScopeNotFound as exc:
        raise HTTPException(404, "学习目标或任务不存在") from exc


@router.get("/nudges")
async def get_nudges(
    status: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_intervention_service import visible_nudges
    from app.utils.utc import utc_now_db
    rows = await list_coach_nudges(db, int(current_user.id), status=status, limit=limit)
    return await visible_nudges(db, int(current_user.id), rows, utc_now_db())


@router.get("/learning/stats")
async def get_learning_stats(
    limit: int = Query(100, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await list_skill_stats(db, int(current_user.id), limit=limit)


@router.post("/nudges/{nudge_id}/shown")
async def mark_nudge_shown(
    nudge_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    nudge = await mark_coach_nudge_shown(db, int(current_user.id), nudge_id)
    if not nudge:
        raise HTTPException(status_code=404, detail="Coach nudge 不存在")
    return nudge


@router.post("/nudges/{nudge_id}/start")
async def start_nudge_action(
    nudge_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Record intent to act, then let the target domain confirm the outcome."""

    try:
        started = await start_coach_action_attempt(db, int(current_user.id), nudge_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc
    await mark_source_read(db, int(current_user.id), source_type="coach_nudge", source_id=nudge_id)
    return started


@router.get("/nudges/{nudge_id}/attempts")
async def get_nudge_attempts(
    nudge_id: str,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await list_coach_action_attempts(
        db,
        int(current_user.id),
        nudge_id=nudge_id,
        limit=limit,
    )


@router.get("/nudges/{nudge_id}/replay")
async def replay_nudge(
    nudge_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    replay = await get_coach_nudge_replay(db, int(current_user.id), nudge_id)
    if not replay:
        raise HTTPException(status_code=404, detail="Coach nudge 不存在")
    return replay


@router.get("/nudges/{nudge_id}/draft")
async def get_nudge_draft(
    nudge_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    nudge = await db.scalar(
        select(CoachNudge).where(
            CoachNudge.id == nudge_id,
            CoachNudge.user_id == int(current_user.id),
        )
    )
    if not nudge:
        raise HTTPException(status_code=404, detail="Coach nudge 不存在")
    if not nudge.requires_confirmation or not isinstance(nudge.draft, dict):
        raise HTTPException(status_code=400, detail="这条 Coach 建议没有待确认草案")
    return {
        "nudge": coach_nudge_to_dict(nudge),
        "draft": nudge.draft,
    }


@router.post("/nudges/{nudge_id}/draft/confirm")
async def confirm_nudge_draft(
    nudge_id: str,
    body: CoachDraftConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Execute only a displayed Coach plan draft after explicit confirmation."""

    user_id = int(current_user.id)
    nudge = await db.scalar(
        select(CoachNudge).where(CoachNudge.id == nudge_id, CoachNudge.user_id == user_id)
    )
    if not nudge:
        raise HTTPException(status_code=404, detail="Coach nudge 不存在")
    if not nudge.requires_confirmation or not isinstance(nudge.draft, dict):
        raise HTTPException(status_code=400, detail="这条 Coach 建议没有可确认草案")
    if str((nudge.suggested_action or {}).get("type") or "") != "create_daily_plan_draft":
        raise HTTPException(status_code=400, detail="暂不支持确认这种 Coach 草案")

    attempt = await get_coach_action_attempt(db, user_id, body.attempt_id)
    if not attempt or attempt.nudge_id != nudge.id or attempt.status not in ACTIVE_ATTEMPT_STATUSES:
        raise HTTPException(status_code=400, detail="Coach 行动尝试不可用")

    intent = str(nudge.draft.get("intent") or "")
    if intent != "add_daily_plan_items":
        raise HTTPException(status_code=400, detail="Coach 草案类型不匹配")
    try:
        result = await execute_agent_write_draft(db, user_id, intent, nudge.draft)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc

    created = result.get("created") or {}
    plan = created.get("plan") or {}
    domain_event = await record_learning_event(
        db,
        user_id,
        "daily_plan.updated",
        source="coach_draft_confirmation",
        payload={
            "date": plan.get("date") or nudge.draft.get("date"),
            "item_count": len(created.get("items") or []),
            "coach_nudge_id": nudge.id,
            "coach_action_attempt_id": attempt.id,
        },
        dedupe_key=f"coach:daily_plan.confirmed:{attempt.id}",
    )
    try:
        attribution = await bind_coach_attempt_to_domain_event(
            db,
            user_id,
            attempt.id,
            event_id=int(domain_event["id"]),
            event_type="daily_plan.updated",
            outcome="completed",
            reason="draft_confirmed",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc
    return {"ok": True, "result": result, "attribution": attribution}


@router.post("/nudges/{nudge_id}/feedback")
async def feedback_nudge(
    nudge_id: str,
    body: CoachFeedbackRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        feedback = await record_coach_feedback(db, int(current_user.id), nudge_id, body.outcome, body.notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc
    await mark_source_read(db, int(current_user.id), source_type="coach_nudge", source_id=nudge_id)

    try:
        await attach_note_quote_feedback(db, int(current_user.id), nudge_id, body.outcome)
    except Exception as exc:  # 引用反馈回写失败不影响反馈主流程
        logger.warning(
            "笔记自引反馈回写失败 nudge_id=%s err=%s",
            nudge_id,
            safe_exception_summary(exc),
        )
    return feedback


@router.get("/skills")
async def get_skills(
    current_user: User = Depends(get_current_user),
):
    return coach_skill_registry.list()


@router.get("/personas")
async def get_personas(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_persona_service import list_coach_personas
    from app.i18n import request_locale
    return await list_coach_personas(db, int(current_user.id), request_locale(request))


@router.get("/preferences")
async def get_preferences(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_compliance_service import dependency_notice_due
    user_id = int(current_user.id)
    result = await get_or_create_coach_preferences(db, user_id)
    from app.services.coach_proactivity_service import preference_status
    result.update(await preference_status(db, user_id, result))
    result["dependency_notice_due"] = await dependency_notice_due(db, user_id, time_zone=result.get("time_zone"))
    return result


@router.post("/preferences/onboarding-complete")
async def complete_proactivity_onboarding(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.models.coach import CoachPreference
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, int(current_user.id))
    prefs = await get_or_create_coach_preferences(db, int(current_user.id))
    from sqlalchemy import update
    # A concurrent settings PATCH must keep an explicit Quiet choice, even
    # when this request read the old onboarding flag before that PATCH committed.
    claimed = await db.execute(update(CoachPreference).where(
        CoachPreference.user_id == int(current_user.id),
        CoachPreference.proactivity_onboarded.is_(False),
    ).values(proactivity_onboarded=True))
    if claimed.rowcount == 1:
        prefs = await update_coach_preferences(db, int(current_user.id), {"proactivity_level": "medium"})
    else:
        from app.services.coach_preference_service import coach_preferences_to_dict
        row = await db.get(CoachPreference, int(current_user.id))
        await db.refresh(row)
        prefs = coach_preferences_to_dict(row)
    return prefs


@router.post("/notices/dependency/ack")
async def acknowledge_dependency(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_compliance_service import acknowledge_dependency_notice
    return {"show": await acknowledge_dependency_notice(db, int(current_user.id))}


@router.put("/preferences")
@router.patch("/preferences")
async def patch_preferences(
    body: CoachPreferencePatch,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    patch = body.model_dump(exclude_unset=True)
    try:
        result = await update_coach_preferences(db, int(current_user.id), patch)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if 'time_zone' in patch:
        from app.services.understanding_runtime import enqueue_understanding
        await enqueue_understanding(db, int(current_user.id))
    return result


@router.post("/workflows")
async def create_workflow(
    body: CoachWorkflowStartRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await start_coach_workflow(
            db,
            int(current_user.id),
            body.workflow_type,
            event_id=body.event_id,
            state=body.state,
            pending_draft=body.pending_draft,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc


@router.get("/workflows")
async def get_workflows(
    status: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await list_coach_workflows(db, int(current_user.id), status=status, limit=limit)


@router.patch("/workflows/{workflow_id}")
async def advance_workflow(
    workflow_id: str,
    body: CoachWorkflowAdvanceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await advance_coach_workflow(
            db,
            int(current_user.id),
            workflow_id,
            action=body.action,
            step=body.step,
            status=body.status,
            payload=body.payload,
            pending_draft=body.pending_draft,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=redact_sensitive_text(exc)) from exc


@router.get("/journal/yesterday")
async def get_yesterday_journal(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Yesterday means the user's saved time zone, not the server's UTC day."""
    from datetime import timedelta, timezone, datetime
    from zoneinfo import ZoneInfo
    from app.models.coach_sleep import CoachJournalEntry
    from app.models.coach import CoachPreference
    from app.services.coach_sleep_service import journal_response
    pref = await db.get(CoachPreference, int(current_user.id))
    zone = ZoneInfo(normalize_coach_time_zone(pref.time_zone if pref else "UTC"))
    yesterday = datetime.now(timezone.utc).astimezone(zone).date() - timedelta(days=1)
    row = await db.scalar(select(CoachJournalEntry).where(
        CoachJournalEntry.user_id == int(current_user.id),
        CoachJournalEntry.local_date == yesterday))
    return await journal_response(db, row, int(current_user.id)) if row else None


@router.get("/journal")
async def list_journal_entries(
    limit: int = 30,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from sqlalchemy import func
    from app.models.coach_sleep import CoachJournalEntry
    from app.services.coach_sleep_service import journal_response
    if not 1 <= limit <= 30 or offset < 0:
        raise HTTPException(status_code=422, detail="Invalid journal page")
    owner = int(current_user.id)
    total = await db.scalar(select(func.count(CoachJournalEntry.id)).where(CoachJournalEntry.user_id == owner))
    rows = (await db.scalars(select(CoachJournalEntry)
            .where(CoachJournalEntry.user_id == owner)
            .order_by(CoachJournalEntry.local_date.desc(), CoachJournalEntry.id.desc())
            .limit(limit).offset(offset))).all()
    return {"items": [await journal_response(db, row, owner) for row in rows], "total": total or 0}


@router.delete("/journal/{journal_id}")
async def delete_journal_entry(
    journal_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.models.coach_sleep import CoachJournalEntry
    row = await db.scalar(select(CoachJournalEntry).where(
        CoachJournalEntry.id == journal_id,
        CoachJournalEntry.user_id == int(current_user.id)))
    if not row:
        raise HTTPException(status_code=404, detail="Journal not found")
    await db.delete(row)
    await db.commit()
    return {"deleted": True}


@router.post("/journal/batch-delete")
async def batch_delete_journal_entries(
    body: BatchDeleteJournalsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.models.coach_sleep import CoachJournalEntry
    unique_ids = list(dict.fromkeys(int(i) for i in body.ids if int(i) > 0))
    if not unique_ids:
        return {"ok": True, "deleted_ids": [], "deleted_count": 0}
    rows = list((await db.scalars(select(CoachJournalEntry).where(
        CoachJournalEntry.user_id == int(current_user.id),
        CoachJournalEntry.id.in_(unique_ids),
    ))).all())
    deleted_ids = [int(row.id) for row in rows]
    for row in rows:
        await db.delete(row)
    await db.commit()
    return {"ok": True, "deleted_ids": deleted_ids, "deleted_count": len(deleted_ids)}


@router.post("/question-sets/display")
async def display_coach_question(
    body: DisplayQuestionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await record_question_display(db, int(current_user.id), body)


@router.post("/question-sets/submit")
async def submit_coach_question_set(
    body: SubmitQuestionSetRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Versioned one-click inline QuestionSet submission (G5 D17/D19/C25)."""
    uid = int(current_user.id)
    return await submit_question_set_answers(db, uid, body, feedback_generator=coach_feedback_generator(db, uid))

