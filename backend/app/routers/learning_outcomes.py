"""Goal-specific outcome policy, <=2 light remediation tasks/day and delayed retests.

All endpoints are user scoped. Open-ended answers are never auto-marked as
mastered; objective imported answer keys may verify only the exam outcome.
"""
from __future__ import annotations
import json
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.material import Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.models.user import User
from app.routers.admin import get_current_admin
from app.services.practice_bank_import import import_practice_bank, read_bank
from app.services.starter_practice import open_starter_practice
from app.services.evaluation_service import owned_task
from app.services.outcome_attempt_service import attempt_data, submit_attempt, submit_first_party_retest
from app.services.outcome_question_service import (
    FIRST_PARTY_OUTCOME, extract_question_transfer_metadata, outcome_questions, public_explanation, question_concepts,
    retest_question, task_discrimination,
)
from app.services.outcome_service import (
    owned_goal, policy_data, policy_for, retest_data, schedule_bounded_remediation,
    live_retest_question, objective_answer_matches, retest_readiness, skip_retest,
)
from app.services.projection_outbox_service import _lock_projection_users
from app.services.transfer_verification_service import (
    ARTIFACT_CRITERIA, display_key, list_artifact_verifications, rebuild_artifact_projections,
    record_transfer_exposure, review_task_artifact, revoke_artifact_verification, submit_task_artifact,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.sync import begin_idempotent_operation, complete_idempotent_operation
from app.utils.utc import utc_now_db

router = APIRouter()


class AssessmentPolicyBody(BaseModel):
    mode: Literal["goal_based", "interview", "past_exam", "practice", "source_based"]
    source_material_id: int | None = Field(default=None, ge=1)
    daily_remediation_limit: Literal[1, 2] = 2
    auto_schedule: bool = True
    retest_delay_days: int = Field(default=2, ge=1, le=7)


@router.get("/outcomes/goals/{goal_id}/policy")
async def read_policy(
    goal_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    if not await owned_goal(db, uid, goal_id):
        raise HTTPException(404, "目标不存在")
    return policy_data(await policy_for(db, uid, goal_id), goal_id)


@router.put("/outcomes/goals/{goal_id}/policy")
async def update_policy(
    goal_id: int, body: AssessmentPolicyBody,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    goal = await owned_goal(db, uid, goal_id)
    if not goal:
        raise HTTPException(404, "目标不存在")
    if body.source_material_id is not None:
        material = await db.scalar(select(Material.id).where(
            Material.id == body.source_material_id, Material.user_id == uid,
        ))
        if not material:
            raise HTTPException(404, "关联资料不存在")
    policy = await policy_for(db, uid, goal_id)
    if policy is None:
        policy = GoalOutcomePolicy(goal_id=goal_id, user_id=uid)
        db.add(policy)
    policy.mode = body.mode
    policy.source_material_id = body.source_material_id
    policy.daily_remediation_limit = body.daily_remediation_limit
    policy.auto_schedule = body.auto_schedule
    policy.retest_delay_days = body.retest_delay_days
    await db.commit()
    return policy_data(policy, goal_id)


@router.post("/outcomes/starter")
async def start_sample(
    response: Response, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    result = await open_starter_practice(db, int(current_user.id))
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


class PracticeBankBody(BaseModel):
    csv_text: str = Field(min_length=1, max_length=131072)


@router.post("/outcomes/tasks/{task_id}/question-bank")
async def import_task_questions(
    task_id: int, body: PracticeBankBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    task, goal = await owned_task(db, uid, task_id)
    # Never accept a copied bank-side attestation as a learner-imported review.
    if any(extract_question_transfer_metadata(Question(explanation=item.get("explanation")))["tags_verified"]
           for item in read_bank(body.csv_text)):
        raise HTTPException(422, "导入的解析不能包含核验签名")
    result = await import_practice_bank(db, uid, task, goal, body.csv_text)
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


class OutcomeQuestionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: int = Field(ge=1)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


def _nonblank_answer(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("请输入有效的原始答案")
    return value


class AttemptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: UUID
    display_id: UUID | None = None
    question_ref: OutcomeQuestionRef | None = None
    answer_text: str = Field(min_length=1, max_length=10000)
    hint_exposure: Literal["none", "assisted", "unknown"] = "unknown"

    validate_answer = field_validator("answer_text")(_nonblank_answer)


class DisplayBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_id: UUID
    question_ref: OutcomeQuestionRef
    retest_id: int | None = Field(default=None, ge=1)
    feedback_evaluation_id: int | None = Field(default=None, ge=1)


@router.post("/outcomes/tasks/{task_id}/exposures")
async def record_display(
    task_id: int, body: DisplayBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """A visible prompt or graded explanation; a bank GET is not a display."""
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    task, goal = await owned_task(db, uid, task_id)
    policy = await policy_for(db, uid, goal.id)
    ref = body.question_ref
    sources = await outcome_questions(db, uid, task, goal, policy, question_id=ref.question_id, lock_source=True)
    if not sources:
        raise HTTPException(404, "题源不存在")
    source = sources[0]
    if source.revision != ref.revision:
        raise HTTPException(409, "题源已更新")
    feedback = body.feedback_evaluation_id is not None
    if body.retest_id is not None:
        row = await db.scalar(select(OutcomeRetest).where(
            OutcomeRetest.id == body.retest_id, OutcomeRetest.user_id == uid,
            OutcomeRetest.task_id == task.id, OutcomeRetest.goal_id == goal.id,
        ))
        if row is None:
            raise HTTPException(404, "复测不存在")
        live = await live_retest_question(db, row)
        if feedback or not live or live.get("revision") != ref.revision or not (await retest_readiness(db, row))["ready"]:
            raise HTTPException(409, "复测题源未开放或已更新")
    elif feedback:
        attempt = await _owned_attempt(db, uid, body.feedback_evaluation_id)
        if (attempt.task_id != task.id or attempt.score is None or not public_explanation(source.question)
                or (attempt.source_ref or {}).get("revision") != ref.revision):
            raise HTTPException(409, "解析与本次作答不匹配")
    event = await record_transfer_exposure(
        db, uid, goal_id=goal.id, task_id=task.id, capability_ids=await question_concepts(db, uid, source),
        question_id=ref.question_id, revision=ref.revision, retest_id=body.retest_id,
        feedback_evaluation_id=body.feedback_evaluation_id, prompt_text=source.question.content,
        question_family=source.question_family, scenario_key=source.scenario_key, solution_exposed=feedback,
        source="graded_feedback" if feedback else "retest" if body.retest_id else "task_practice",
        dedupe_key=display_key(task.id, str(body.display_id), feedback=feedback),
    )
    if any(event["payload"].get(k) != v for k, v in {
        "revision": ref.revision, "retest_id": body.retest_id, "feedback_evaluation_id": body.feedback_evaluation_id,
    }.items()):
        raise HTTPException(409, "展示编号已用于其他题源")
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"event_id": event["id"], "solution_exposed": feedback}


async def _retest_view(db: AsyncSession, row: OutcomeRetest) -> dict:
    readiness = await retest_readiness(db, row)
    result = {**retest_data(row), "readiness": readiness}
    ref = row.source_ref or {}
    if not readiness["ready"] or row.response_text is not None:
        return result
    if row.status == "skipped" or (row.question_id and not await live_retest_question(db, row)):
        result["readiness"] = {**readiness, "ready": False, "reason": "question_unavailable"}
        result["question_text"] = None
        return result
    # Only a due, unanswered retest needs live options or a replacement.
    if row.question_id and "options" not in ref:
        question = await db.scalar(select(Question).where(
            Question.user_id == row.user_id, Question.id == row.question_id,
        ))
        if question and question.content == row.question_text and isinstance(question.options, list) and all(
            isinstance(option, str) for option in question.options
        ):
            result["source_ref"] = {**ref, "options": question.options}
    elif row.status == "needs_question" and ref.get("flow") == FIRST_PARTY_OUTCOME:
        task, goal = await owned_task(db, row.user_id, row.task_id)
        original = await _owned_attempt(db, row.user_id, row.evaluation_id)
        policy = await policy_for(db, row.user_id, goal.id)
        if policy and original.source_ref:
            candidate = await retest_question(
                db, row.user_id, task, goal, policy, original.source_ref,
                original.assessment_meta.get("concept_ids", []), evaluation_id=original.id,
            )
            if candidate:
                result["suggested_question"] = candidate[0].view()
    return result


@router.get("/outcomes/tasks/{task_id}/discrimination")
async def read_discrimination(task_id: int, response: Response, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    uid = int(current_user.id)
    task, goal = await owned_task(db, uid, task_id)
    response.headers["Cache-Control"] = "no-store"
    return await task_discrimination(db, uid, task, goal, await policy_for(db, uid, goal.id))


@router.get("/outcomes/tasks/{task_id}/questions")
async def list_outcome_questions(
    task_id: int, response: Response, limit: int = Query(default=30, ge=1, le=100),
    after_id: int = Query(default=0, ge=0), evaluation_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    task, goal = await owned_task(db, uid, task_id)
    policy = await policy_for(db, uid, goal.id)
    loaded = await outcome_questions(db, uid, task, goal, policy, limit=limit + 1, after_id=after_id)
    questions = loaded[:limit]
    response.headers["Cache-Control"] = "no-store"
    attempts = select(OutputEvaluation).where(
        OutputEvaluation.user_id == uid, OutputEvaluation.task_id == task.id,
        OutputEvaluation.assessment_meta["flow"].as_string() == FIRST_PARTY_OUTCOME,
    )
    if evaluation_id is not None:
        attempts = attempts.where(OutputEvaluation.id == evaluation_id)
    latest = await db.scalar(attempts.order_by(OutputEvaluation.id.desc()).limit(1))
    if evaluation_id is not None and latest is None:
        raise HTTPException(404, "作答记录不存在")
    retest = None
    feedback = None
    if latest is not None:
        row = await db.scalar(select(OutcomeRetest).where(
            OutcomeRetest.user_id == uid, OutcomeRetest.evaluation_id == latest.id,
        ))
        if row is not None:
            retest = await _retest_view(db, row)
        ref = latest.source_ref or {}
        if latest.score is not None:
            source = next((q for q in questions if q.question.id == ref.get("question_id")
                           and q.revision == ref.get("revision")), None)
            if source is None and ref.get("question_id"):
                direct = await outcome_questions(db, uid, task, goal, policy, question_id=ref["question_id"])
                source = next((q for q in direct if q.revision == ref.get("revision")), None)
            if source is not None:
                feedback = public_explanation(source.question)
    return {
        "task_title": task.title, "goal_id": goal.id,
        "material_id": (policy.source_material_id if policy else None) or goal.material_id,
        "remediation_parent_id": task.parent_task_id if task.planner_origin == "remediation" else None,
        "questions": [question.view() for question in questions],
        "next_after_id": questions[-1].question.id if len(loaded) > limit else None,
        "latest_attempt": attempt_data(latest) if latest else None, "retest": retest, "feedback": feedback,
    }


async def _owned_attempt(db: AsyncSession, uid: int, evaluation_id: int) -> OutputEvaluation:
    row = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.id == evaluation_id, OutputEvaluation.user_id == uid,
    ))
    if row is None or (row.assessment_meta or {}).get("flow") != FIRST_PARTY_OUTCOME:
        raise HTTPException(404, "作答记录不存在")
    return row


@router.get("/outcomes/attempts/{evaluation_id}")
async def read_outcome_attempt(
    evaluation_id: int, response: Response, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    return attempt_data(await _owned_attempt(db, int(current_user.id), evaluation_id))


@router.post("/outcomes/tasks/{task_id}/attempts")
async def create_outcome_attempt(
    task_id: int, body: AttemptBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    # Use the projection lock before row writes. The Outbox consumer acquires
    # that lock before writing evidence for this user, in the same order.
    await _lock_projection_users(db, [uid])
    await lock_user_mutation(db, uid)
    task, goal = await owned_task(db, uid, task_id)
    operation = await begin_idempotent_operation(
        db, user_id=uid, idempotency_key=str(body.attempt_id), method="POST",
        path=f"/api/learning/outcomes/tasks/{task_id}/attempts", body=body.model_dump(mode="json", exclude={"display_id"}),
    )
    if operation.replay is not None:
        result = await _owned_attempt(db, uid, json.loads(operation.replay.body)["evaluation_id"])
    else:
        result = await submit_attempt(
            db, uid, task, goal, attempt_id=str(body.attempt_id),
            question_ref=body.question_ref.model_dump() if body.question_ref else None,
            answer_text=body.answer_text, hint_exposure=body.hint_exposure,
            display_id=str(body.display_id) if body.display_id else None,
        )
        # The synced receipt retains only the reference, never private text.
        await complete_idempotent_operation(db, operation, {"evaluation_id": result.id})
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return attempt_data(result)


class RemediateBody(BaseModel):
    actions: list[str] | None = Field(default=None, min_length=1, max_length=2)


@router.post("/outcomes/evaluations/{evaluation_id}/remediate")
async def remediate_evaluation(
    evaluation_id: int, body: RemediateBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    evaluation = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.id == evaluation_id, OutputEvaluation.user_id == uid,
    ))
    if evaluation is None or evaluation.task_id is None:
        raise HTTPException(404, "学习评估不存在")
    try:
        result = await schedule_bounded_remediation(
            db, uid, evaluation, requested_actions=body.actions)
    except ValueError as exc:
        reason = str(exc)
        status = 404 if reason in ("goal_not_owned", "task_removed") else (
            400 if reason in ("invalid_actions", "assessment_policy_not_configured") else 409)
        raise HTTPException(status, reason) from exc
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/outcomes/retests")
async def list_retests(
    response: Response, goal_id: int | None = Query(default=None, ge=1),
    retest_id: int | None = Query(default=None, ge=1, le=2147483647),
    ready_only: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    if goal_id is not None and not await owned_goal(db, uid, goal_id):
        raise HTTPException(404, "目标不存在")
    query = select(OutcomeRetest).where(OutcomeRetest.user_id == uid)
    if retest_id is not None:
        query = query.where(OutcomeRetest.id == retest_id)
    if goal_id:
        query = query.where(OutcomeRetest.goal_id == goal_id)
    if ready_only:
        query = query.where(OutcomeRetest.status.in_(("scheduled", "needs_question")))
        items = (await db.scalars(query.order_by(
            OutcomeRetest.due_date, OutcomeRetest.id))).all()
        items_data = []
        for item in items:
            view = await _retest_view(db, item)
            if (view.get("readiness") or {}).get("ready"):
                items_data.append(view)
                if len(items_data) >= limit:
                    break
    else:
        items = (await db.scalars(query.order_by(
            OutcomeRetest.due_date, OutcomeRetest.id).limit(limit))).all()
        items_data = []
        for item in items:
            items_data.append(await _retest_view(db, item))
    response.headers["Cache-Control"] = "no-store"
    return {"retests": items_data}


class RetestAnswerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_id: UUID | None = None
    answer_text: str = Field(min_length=1, max_length=10000)
    without_hints: bool
    # For non-objective learning, a learner may supply a question from their
    # own study material. This is NOT automatically marked correct.
    question_text: str | None = Field(default=None, min_length=12, max_length=4000)
    question_ref: OutcomeQuestionRef | None = None

    validate_text = field_validator("answer_text", "question_text")(
        lambda value: _nonblank_answer(value) if value is not None else None
    )


@router.post("/outcomes/retests/{retest_id}/answer")
async def answer_retest(
    retest_id: int, body: RetestAnswerBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await _lock_projection_users(db, [uid])
    await lock_user_mutation(db, uid)
    item = await db.scalar(select(OutcomeRetest).where(
        OutcomeRetest.id == retest_id, OutcomeRetest.user_id == uid).with_for_update())
    if item is None or not await owned_goal(db, uid, item.goal_id):
        raise HTTPException(404, "复测不存在")
    if item.status == "skipped":
        raise HTTPException(409, "这项复测目前无法作答，请回到今天查看最新安排。")
    first_party = (item.source_ref or {}).get("flow") == FIRST_PARTY_OUTCOME
    if first_party:
        response.headers["Cache-Control"] = "no-store"
    if first_party and item.response_text is not None:
        matches_ref = body.question_ref is None or (
            body.question_ref.question_id == item.question_id
            and body.question_ref.revision == item.source_ref.get("revision")
        )
        matches_text = body.question_text is None or (item.question_text or "").strip() == body.question_text.strip()
        if (item.response_text == body.answer_text and item.answer_without_hints == body.without_hints
                and matches_ref and matches_text):
            return retest_data(item)
        raise HTTPException(409, "本次复测已提交，历史作答不能覆盖")
    readiness = await retest_readiness(db, item)
    if not readiness["ready"]:
        if readiness["pending_remediation"]:
            raise HTTPException(409, "关联的少量补学尚未完成，请先完成补学；复测不会因日期流逝自动通过")
        raise HTTPException(409, "补学完成后仍需间隔一段时间，再进行变式复测")
    if first_party:
        task, goal = await owned_task(db, uid, item.task_id)
        original = await _owned_attempt(db, uid, item.evaluation_id)
        if task.id != original.task_id or goal.id != item.goal_id:
            raise HTTPException(404, "复测所属任务不存在")
        await submit_first_party_retest(
            db, uid, task, goal, original, item, answer_text=body.answer_text,
            without_hints=body.without_hints, question_text=body.question_text,
            display_id=str(body.display_id) if body.display_id else None,
            question_ref=body.question_ref.model_dump() if body.question_ref else None,
        )
        await db.commit()
        return retest_data(item)
    if item.response_text is not None:
        if (item.response_text == body.answer_text.strip()
                and item.answer_without_hints == body.without_hints):
            return retest_data(item)
        raise HTTPException(409, "本次复测已提交，历史作答不能覆盖")
    if item.question_id is None and not (item.question_text or body.question_text):
        raise HTTPException(422, "请从自己的真题、资料或目标验收标准选择不同题目")
    if item.question_id is None and body.question_text:
        item.question_text = body.question_text.strip()
        item.source_ref = {"type": "learner_provided", "trusted_answer_key": False}
    if item.question_id and not await live_retest_question(db, item):
        raise HTTPException(409, "这项复测目前无法作答，请回到今天查看最新安排。")
    question = await db.scalar(select(Question).where(
        Question.id == item.question_id, Question.user_id == uid,
    )) if item.question_id else None
    item.response_text = body.answer_text.strip()
    item.answer_without_hints = body.without_hints
    objective = question is not None and question.question_type in ("choice", "fill_blank")
    if objective and question.answer and body.without_hints:
        correct = objective_answer_matches(question, item.response_text)
        item.response_score = 100 if correct else 0
        item.status = "passed" if correct else "failed"
        item.evidence_kind = "objective_exam"
        item.evidence_quality = "answer_key"
    else:
        # Subjective, AI-assisted, interview, and code answers require an
        # independent review; a self-declared correct answer is not mastery.
        item.status = "awaiting_review"
        item.evidence_kind = "source_question" if question else "learner_provided"
        item.evidence_quality = "unverified"
    item.completed_at = utc_now_db()
    await db.commit()
    return retest_data(item)


class ReviewRetestBody(BaseModel):
    evaluation_id: int = Field(ge=1)


@router.post("/outcomes/retests/{retest_id}/review")
async def attach_retest_review(
    retest_id: int, body: ReviewRetestBody, response: Response,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    item = await db.scalar(select(OutcomeRetest).where(
        OutcomeRetest.id == retest_id, OutcomeRetest.user_id == uid).with_for_update())
    if item is None:
        raise HTTPException(404, "复测不存在")
    if item.status not in ("awaiting_review", "passed", "failed"):
        raise HTTPException(409, "请先完成复测作答")
    first_party = (item.source_ref or {}).get("flow") == FIRST_PARTY_OUTCOME
    if first_party:
        response.headers["Cache-Control"] = "no-store"
    if first_party and item.evidence_quality == "answer_key":
        raise HTTPException(409, "复测已有客观题判分")
    evaluation = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.id == body.evaluation_id, OutputEvaluation.user_id == uid,
        OutputEvaluation.task_id == item.task_id,
    ))
    if evaluation is None or evaluation.id == item.evaluation_id:
        raise HTTPException(404, "独立复测评估不存在")
    if first_party and (evaluation.assessment_meta or {}).get("flow") == FIRST_PARTY_OUTCOME:
        raise HTTPException(409, "另一道题的结果不能充当本次复测评估")
    # An existing high score may not be recycled as proof of a later retest.
    # The independent evaluation must be created after this answer was saved.
    if (evaluation.created_at is None or item.completed_at is None
            or evaluation.created_at < item.completed_at
            or evaluation.created_at.date() < item.due_date
            or not evaluation.output_text or evaluation.output_text.strip() != item.response_text):
        raise HTTPException(409, "复测评估必须在到期后针对本次真实回答独立完成")
    if item.linked_evaluation_id is not None:
        if item.linked_evaluation_id == evaluation.id:
            return retest_data(item)
        raise HTTPException(409, "已有评估结果，不得覆盖")
    item.linked_evaluation_id = evaluation.id
    item.response_score = evaluation.score
    if not first_party:
        item.status = "passed" if evaluation.score is not None and evaluation.score >= 80 else "failed"
    # AI grading does not become an objective answer key or L3 practical proof.
    item.evidence_quality = "ai_assessed"
    item.completed_at = utc_now_db()
    await db.commit()
    return retest_data(item)


@router.post("/outcomes/retests/{retest_id}/skip")
async def skip_outcome_retest(
    retest_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """明确跳过一次延迟复测：标记 skipped 且绝不偷偷重排。"""
    uid = int(current_user.id)
    await lock_user_mutation(db, uid)
    data = await skip_retest(db, uid, retest_id)
    if data is None:
        raise HTTPException(404, "复测不存在")
    await db.commit()
    return data


def _work_reference(value: str) -> str:
    # References are never fetched. Do not persist credentials or signed URL parameters in the ledger.
    parts = urlsplit(value)
    if (parts.scheme not in {"https", "git", "doc"} or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or not parts.path.strip("/") or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError("请填写具体版本的作品或核验记录地址，不含账号和查询参数")
    return value


class ArtifactBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    artifact_ref: str = Field(min_length=1, max_length=500)
    evaluation_id: int | None = Field(default=None, ge=1)
    validate_ref = field_validator("artifact_ref")(_work_reference)


class ArtifactReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    artifact_ref: str = Field(min_length=1, max_length=500)
    criterion_version: str = Field(min_length=1, max_length=64)
    covered_criteria: list[str] = Field(min_length=1, max_length=len(ARTIFACT_CRITERIA))
    verification_passed: bool = Field(strict=True)
    author_attribution: Literal["learner_owned", "collaborative", "unknown", "ai_demo"]
    assistance_level: Literal["none", "unknown", "collaborative", "assisted"]
    review_ref: str = Field(min_length=1, max_length=500)
    validate_ref = field_validator("review_ref", "artifact_ref")(_work_reference)


@router.get("/outcomes/tasks/{task_id}/artifacts")
async def task_artifacts(task_id: int, response: Response, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(get_current_user)):
    uid = int(current_user.id)
    _, goal = await owned_task(db, uid, task_id)
    response.headers["Cache-Control"] = "no-store"
    items = await list_artifact_verifications(db, uid, task_id=task_id, goal_id=goal.id, include_revoked=True)
    return {"items": items, "criteria": ARTIFACT_CRITERIA}


@router.post("/outcomes/tasks/{task_id}/artifacts")
async def add_task_artifact(task_id: int, body: ArtifactBody, response: Response, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    item = await submit_task_artifact(db, int(current_user.id), task_id, **body.model_dump())
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return item


@router.post("/outcomes/artifacts/{submission_id}/review")
async def human_artifact_review(submission_id: str, body: ArtifactReviewBody, response: Response,
                                db: AsyncSession = Depends(get_db), reviewer: User = Depends(get_current_admin)):
    item = await review_task_artifact(db, int(reviewer.id), submission_id, **body.model_dump())
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {key: item[key] for key in ("submission_id", "artifact_status", "formal_pass", "partial_coverage")}


@router.post("/outcomes/tasks/{task_id}/artifacts/{submission_id}/revoke")
async def withdraw_task_artifact(task_id: int, submission_id: str, db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(get_current_user)):
    uid = int(current_user.id)
    await _lock_projection_users(db, [uid])
    await owned_task(db, uid, task_id)
    result = await revoke_artifact_verification(db, uid, submission_id, task_id=task_id)
    await db.commit()
    return {key: result[key] for key in ("revoked", "already_revoked", "deleted_evidence_rows")}


@router.post("/outcomes/tasks/{task_id}/artifacts/rebuild")
async def rebuild_task_artifacts(task_id: int, db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(get_current_user)):
    uid = int(current_user.id)
    await _lock_projection_users(db, [uid])
    await owned_task(db, uid, task_id)
    result = await rebuild_artifact_projections(db, uid, task_id=task_id)
    await db.commit()
    return {key: result[key] for key in ("replayed_events", "skipped_revoked", "projected_evidence_rows")}
