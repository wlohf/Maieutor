"""Persist user submissions as evaluations and project only verified rule scores."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import null, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learning_event import EventCategory, LearningEvent
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.services.evaluation_service import evaluation_item
from app.services.learner_model_service import recompute_concept_state, record_evidence
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.outcome_question_service import (
    FIRST_PARTY_OUTCOME, OBJECTIVE_QUESTION_TYPES, OBJECTIVE_SCORING_VERSION, OutcomeQuestion,
    extract_question_transfer_metadata, outcome_questions, question_concepts, retest_question,
)
from app.services.outcome_service import (
    live_retest_question, objective_answer_aliases, objective_answer_matches, policy_for,
    retest_readiness, schedule_bounded_remediation,
)
from app.services.review_equivalence import credit_due_reviews
from app.services.transfer_verification_service import (
    QuestionTransferMetadata,
    classify_db_transfer_attempt,
    current_prompt_display,
)
from app.utils.sync import _canonical_json
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)
_EVENT_SOURCE = "first_party_outcome"


def attempt_data(evaluation: OutputEvaluation) -> dict:
    meta = evaluation.assessment_meta
    return {
        **evaluation_item(evaluation),
        "assessment_status": meta["assessment_status"],
        "hint_exposure": meta["hint_exposure"],
        "source_event_id": meta.get("source_event_id"),
        "remediation": meta.get("bounded_remediation"),
    }


def _rule_score(source: OutcomeQuestion | None, answer_text: str, hint_exposure: str) -> int | None:
    if source is None or not source.has_answer_key or hint_exposure != "none" or not answer_text.strip():
        return None
    correct = objective_answer_matches(source.question, answer_text)
    return 100 if correct else 0


async def _matching_retest(db, uid, goal, task, policy, source, concepts):
    """Validate before inserting the answer: a previously exposed variant is ineligible."""
    if len(concepts) != 1 or not policy:
        return None
    row = await db.scalar(select(OutcomeRetest).where(
        OutcomeRetest.user_id == uid, OutcomeRetest.goal_id == goal.id, OutcomeRetest.task_id == task.id,
        OutcomeRetest.mode == policy.mode, OutcomeRetest.status == "scheduled",
        OutcomeRetest.question_id == source.question.id, OutcomeRetest.completed_at.is_(None),
        OutcomeRetest.response_text.is_(None), OutcomeRetest.response_score.is_(None),
        OutcomeRetest.answer_without_hints.is_(None), OutcomeRetest.linked_evaluation_id.is_(None),
        OutcomeRetest.evidence_quality.is_(None), OutcomeRetest.evidence_kind.is_(None),
    ).order_by(OutcomeRetest.id).limit(1).with_for_update().execution_options(populate_existing=True))
    if row is None:
        return None
    # The focus resolver hides older commitments after a newer cycle closed.
    # Do not reopen one through the ordinary-practice endpoint either.
    closed = await db.scalar(select(OutcomeRetest.id).where(
        OutcomeRetest.user_id == uid, OutcomeRetest.goal_id == goal.id, OutcomeRetest.task_id == task.id,
        OutcomeRetest.status.in_(("passed", "failed", "skipped")),
        (OutcomeRetest.created_at > row.created_at) |
        ((OutcomeRetest.created_at == row.created_at) & (OutcomeRetest.id > row.id)),
    ).limit(1))
    if closed:
        return None
    ref = row.source_ref or {}
    if (not isinstance(ref, dict) or ref.get("flow") != FIRST_PARTY_OUTCOME or ref.get("concept_ids") != concepts
            or ref.get("source_event_id") is not None or ref.get("options") != source.public_options
            or any(ref.get(key) != value for key, value in source.reference().items())
            or not (await retest_readiness(db, row))["ready"] or not await live_retest_question(db, row)):
        return None
    return row


async def _spend_reviews(db, uid, goal, source, assessment, now):
    # A broken legacy schedule must not roll back an already graded answer.
    try:
        async with db.begin_nested():
            return await credit_due_reviews(db, uid, goal.id, source, assessment, now)
    except Exception as exc:
        logger.warning("Equivalent review deferred user=%s question=%s reason=%s",
                       uid, source.question.id, type(exc).__name__)
        return []


async def submit_attempt(
    db: AsyncSession, user_id: int, task: Task, goal: Goal, *,
    attempt_id: str, question_ref: dict | None, answer_text: str, hint_exposure: str,
    display_id: str | None = None,
) -> OutputEvaluation:
    """Caller holds the user mutation lock. Store the first original answer."""
    if goal.user_id != user_id or task.goal_id != goal.id:
        raise HTTPException(404, "该任务不存在")
    policy = await policy_for(db, user_id, goal.id)
    source = None
    if question_ref is not None:
        candidates = await outcome_questions(
            db, user_id, task, goal, policy, question_id=question_ref["question_id"], lock_source=True,
        )
        if not candidates:
            raise HTTPException(404, "该任务的题源不存在")
        source = candidates[0]
        if source.revision != question_ref["revision"]:
            raise HTTPException(409, "题源版本已更新，请刷新题目后再提交")

    # An independently graded retest opens a new cycle. A later relapse may
    # have exactly the original wrong answer. Explicit client retries still
    # resolve to their original attempt, regardless of the current cycle.
    existing_attempt = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.user_id == user_id, OutputEvaluation.attempt_id == attempt_id))
    if existing_attempt is not None:
        previous_ref = existing_attempt.source_ref or {}
        same_question = (previous_ref.get("question_id") if isinstance(previous_ref, dict) else None) == (
            question_ref.get("question_id") if question_ref else None)
        if (existing_attempt.task_id == task.id and same_question
                and (question_ref is None or previous_ref.get("revision") == question_ref["revision"])
                and (existing_attempt.output_text or "").strip() == answer_text.strip()):
            return existing_attempt
        raise HTTPException(409, "作答编号已用于另一份评价")

    latest_retest = await db.scalar(select(OutcomeRetest).where(
        OutcomeRetest.user_id == user_id, OutcomeRetest.task_id == task.id,
        OutcomeRetest.evidence_quality == "answer_key",
        OutcomeRetest.answer_without_hints.is_(True),
        OutcomeRetest.status.in_(("passed", "failed")),
        OutcomeRetest.completed_at.is_not(None),
    ).order_by(OutcomeRetest.completed_at.desc(), OutcomeRetest.id.desc()).limit(1))
    after_failed_retest_id = latest_retest.id if latest_retest and latest_retest.status == "failed" else None
    after_passed_retest_id = latest_retest.id if latest_retest and latest_retest.status == "passed" else None

    # A second UUID for the same answer within a cycle is a replay. Keep the
    # legacy failed-cycle fingerprint so existing duplicate protection holds.
    identity = {
        "flow": FIRST_PARTY_OUTCOME, "task_id": task.id, "question": question_ref, "answer": answer_text.strip(),
    }
    spellings = {answer_text.strip()}
    if source is not None and source.question.question_type in OBJECTIVE_QUESTION_TYPES:
        spellings = objective_answer_aliases(source.question, answer_text)
    # An answer that itself closed the cycle must still dedupe under a fresh
    # transport UUID. A different question can start a genuine new cycle.
    if (source and latest_retest and latest_retest.question_id == source.question.id
            and latest_retest.goal_id == goal.id
            and (latest_retest.source_ref or {}).get("flow") == FIRST_PARTY_OUTCOME
            and (latest_retest.source_ref or {}).get("revision") == source.revision
            and spellings.intersection(objective_answer_aliases(source.question, latest_retest.response_text or ""))):
        if latest_retest.linked_evaluation_id is None:
            # A formal submission won a concurrent race against this practice
            # page. There is no OutputEvaluation for its answer to return.
            if latest_retest.completed_at.date() == utc_now_db().date():
                raise HTTPException(409, "本题已作为今日复测提交，请查看复测结果")
        else:
            linked = await db.scalar(select(OutputEvaluation).where(
                OutputEvaluation.id == latest_retest.linked_evaluation_id,
                OutputEvaluation.user_id == user_id, OutputEvaluation.task_id == task.id))
            if linked and (linked.assessment_meta or {}).get("credited_retest_id") == latest_retest.id:
                return linked
    if after_failed_retest_id is not None:
        identity["after_failed_retest_id"] = after_failed_retest_id
    if after_passed_retest_id is not None:
        identity["after_passed_retest_id"] = after_passed_retest_id
    # A radio selection and an earlier typed option label describe one attempt.
    # Retain all legacy fingerprints when replaying an old receipt.
    digests = [hashlib.sha256(_canonical_json({**identity, "answer": spelling}).encode()).hexdigest()
               for spelling in sorted(spellings)]
    digest = digests[0]
    legacy_digest = hashlib.sha256(_canonical_json(identity).encode()).hexdigest()
    if legacy_digest not in digests:
        digests.append(legacy_digest)
    previous = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.user_id == user_id,
        OutputEvaluation.request_fingerprint.in_(digests),
    ).order_by(OutputEvaluation.id).limit(1))
    if previous is not None:
        return previous
    if await db.scalar(select(OutputEvaluation.id).where(
        OutputEvaluation.user_id == user_id, OutputEvaluation.attempt_id == attempt_id,
    )) is not None:
        raise HTTPException(409, "作答编号已用于另一份评价")

    score = _rule_score(source, answer_text, hint_exposure)
    status = "objective_verified" if score is not None else "awaiting_review" if source else "needs_question"
    # Pin the scope for a later independent variant even when today's answer
    # needed help. This mapping alone must not create a verdict or evidence.
    concepts = await question_concepts(db, user_id, source) if source and source.has_answer_key else []
    active = goal.status == "active"
    submitted_at = utc_now_db()
    matched = await _matching_retest(db, user_id, goal, task, policy, source, concepts) if (
        active and score is not None) else None
    concept_results = []
    if concepts and score is not None:
        labels = await db.execute(select(Concept.id, Concept.name).where(
            Concept.user_id == user_id, Concept.id.in_(concepts),
        ).order_by(Concept.id))
        concept_results = [
            {"concept_id": concept_id, "name": name, "verdict": "covered" if score == 100 else "wrong"}
            for concept_id, name in labels
        ]
    gaps = ["本次作答与题库答案不一致。"] if score == 0 else (
        ["本次作答依赖了提示，仍需 48 小时后独立验证。"] if hint_exposure == "assisted" else []
    )
    actions = ["回到题源，核对关键判断并用自己的话解释答案。"] if score == 0 else (
        ["48 小时后不看提示独立完成一道换情境变式题。"] if hint_exposure == "assisted" else []
    )
    evaluation = OutputEvaluation(
        user_id=user_id, task_id=task.id, attempt_id=attempt_id, request_fingerprint=digest,
        chapter_id=source.question.chapter_id if source else task.chapter_id,
        material_id=source.material_id if source else None,
        output_text=answer_text, grounding="answer_key" if score is not None else "pending",
        source_ref=source.view() if source else None,
        rubric="客观题与选定题库答案一致" if score is not None else None,
        evaluator={"kind": "rule", "version": OBJECTIVE_SCORING_VERSION} if score is not None else None,
        score=score if score is not None else null(),
        passed=(score == 100) if score is not None else None, completed_task=False,
        verdict=status, gaps=json.dumps(gaps, ensure_ascii=False), next_actions=json.dumps(actions, ensure_ascii=False),
        concept_results=concept_results,
        assessment_meta={
            "flow": FIRST_PARTY_OUTCOME,
            "after_failed_retest_id": after_failed_retest_id,
            "after_passed_retest_id": after_passed_retest_id,
            "assessment_status": status,
            "hint_exposure": hint_exposure,
            "concept_ids": concepts,
            "assessment_mode": policy.mode if policy else "goal_based",
            "task_title": task.title,
            "submitted_at": to_utc_iso(submitted_at),
        },
    )
    db.add(evaluation)
    await db.flush()
    if score is not None:
        if matched is None:
            await _record_outcome_event(db, user_id, goal.id, evaluation, display_id=display_id)
        else:
            # Link the exact same fact instead of projecting another answer.
            matched.linked_evaluation_id = evaluation.id
            matched.response_text = answer_text
            matched.answer_without_hints = True
            matched.completed_at = submitted_at
            if source.has_transfer_metadata():
                matched.source_ref = {**matched.source_ref, **source.transfer_metadata()}
            _set_objective_verdict(matched, score)
            original = await db.get(OutputEvaluation, matched.evaluation_id)
            await _record_outcome_event(db, user_id, goal.id, original, retest=matched, display_id=display_id)
            evaluation.assessment_meta = {**evaluation.assessment_meta, "credited_retest_id": matched.id,
                                          "source_event_id": matched.source_ref["source_event_id"]}
        if active and score == 100:
            await _spend_reviews(db, user_id, goal, source, matched or evaluation, submitted_at)
    should_auto_schedule = policy.auto_schedule if policy is not None else True
    if (score == 0 or hint_exposure == "assisted") and should_auto_schedule:
        try:
            async with db.begin_nested():
                plan = await schedule_bounded_remediation(db, user_id, evaluation)
            evaluation.assessment_meta = {**evaluation.assessment_meta, "bounded_remediation": plan}
        except ValueError as exc:
            logger.info("First-party remediation deferred reason=%s", exc)
    await db.flush()
    if score is None:
        # The explicit SQL NULL bypasses the legacy score's Python default.
        # Load it before serializing the ORM row outside an async DB call.
        await db.refresh(evaluation, attribute_names=["score"])
    return evaluation


def _set_objective_verdict(retest, score):
    retest.response_score = score
    retest.status = "passed" if score == 100 else "failed"
    retest.evidence_kind = "objective_exam"
    retest.evidence_quality = "answer_key"
    retest.source_ref = {**retest.source_ref, "scoring_version": OBJECTIVE_SCORING_VERSION}


async def submit_first_party_retest(
    db: AsyncSession, user_id: int, task: Task, goal: Goal, evaluation: OutputEvaluation,
    retest: OutcomeRetest, *,
    answer_text: str, without_hints: bool, question_ref: dict | None, question_text: str | None,
    display_id: str | None = None,
) -> None:
    """Validate the pinned source and record a separate retest fact."""
    if (goal.user_id != user_id or task.goal_id != goal.id or retest.user_id != user_id
            or retest.task_id != task.id or retest.goal_id != goal.id or evaluation.user_id != user_id
            or evaluation.task_id != task.id or retest.evaluation_id != evaluation.id
            or (evaluation.assessment_meta or {}).get("flow") != FIRST_PARTY_OUTCOME
            or (retest.source_ref or {}).get("flow") != FIRST_PARTY_OUTCOME):
        raise HTTPException(404, "复测所属任务不存在")
    if (retest.status not in ("scheduled", "needs_question") or retest.response_text is not None
            or retest.completed_at is not None or retest.response_score is not None
            or retest.answer_without_hints is not None or retest.evidence_quality is not None
            or retest.evidence_kind is not None or (retest.source_ref or {}).get("source_event_id") is not None
            or retest.linked_evaluation_id is not None or not (await retest_readiness(db, retest))["ready"]):
        raise HTTPException(409, "本次复测尚未开放或已作答")
    policy = await policy_for(db, user_id, goal.id)
    source = None
    reference = retest.source_ref
    if retest.question_id is not None or question_ref is not None:
        target = retest.question_id if question_ref is None else question_ref["question_id"]
        if retest.question_id is not None and target != retest.question_id:
            raise HTTPException(409, "复测题目与已安排题源不一致")
        chosen = await retest_question(
            db, user_id, task, goal, policy, evaluation.source_ref, evaluation.assessment_meta["concept_ids"],
            question_id=target, evaluation_id=evaluation.id,
        ) if policy else None
        expected = reference.get("revision") if retest.question_id is not None else question_ref["revision"]
        if chosen is None or chosen[0].revision != expected:
            if retest.question_id is None:
                raise HTTPException(409, "请选择当前可核验的变式题源")
            # Invalidate the schedule's old question without consuming the
            # answer. A fresh, explicitly selected version can be submitted.
            retest.question_id = retest.question_text = None
            retest.source_ref = {"flow": FIRST_PARTY_OUTCOME}
            retest.status = "needs_question"
            return
        source, concepts = chosen
        if question_ref is not None and source.revision != question_ref["revision"]:
            raise HTTPException(409, "复测题源版本已更新")
        if question_text is not None and question_text.strip() != source.question.content.strip():
            raise HTTPException(409, "复测题面与所选题源不一致")
        retest.question_id = source.question.id
        retest.question_text = source.question.content
        reference = {
            **source.reference(), "flow": FIRST_PARTY_OUTCOME, "concept_ids": concepts,
            "options": source.public_options,
        }
        if source.has_transfer_metadata():
            reference.update(source.transfer_metadata())
    elif question_text:
        reference = {"flow": FIRST_PARTY_OUTCOME, "type": "learner_provided", "trusted_answer_key": False}
        retest.question_text = question_text.strip()
    else:
        raise HTTPException(422, "请先选择可核验的变式题，或提交题目等待复核")
    retest.source_ref = reference
    retest.response_text = answer_text
    retest.answer_without_hints = without_hints
    retest.completed_at = utc_now_db()
    score = _rule_score(source, answer_text, "none" if without_hints else "assisted")
    retest.response_score = score
    if score is None:
        retest.status = "awaiting_review"
        retest.evidence_kind = "source_question" if source is not None else "learner_provided"
        retest.evidence_quality = "unverified"
        return
    _set_objective_verdict(retest, score)
    await _record_outcome_event(db, user_id, goal.id, evaluation, retest=retest, display_id=display_id)
    if score == 100 and goal.status == "active":
        await _spend_reviews(db, user_id, goal, source, retest, retest.completed_at)


async def _record_outcome_event(
    db: AsyncSession, user_id: int, goal_id: int, evaluation: OutputEvaluation,
    *, retest: OutcomeRetest | None = None, display_id: str | None = None,
) -> None:
    if retest is None:
        source, concept_ids = evaluation.source_ref, evaluation.assessment_meta["concept_ids"]
        key = f"evaluation:{evaluation.id}"
        score = evaluation.score
        prompt_text = source.get("question_text") if isinstance(source, dict) else None
        observed_at = utc_now_db()
        exclude_evals = (evaluation.id,)
        exclude_retests: tuple[int, ...] = ()
    else:
        source, concept_ids = retest.source_ref, retest.source_ref["concept_ids"]
        key = f"retest:{retest.id}"
        score = retest.response_score
        prompt_text = retest.question_text or (source.get("question_text") if isinstance(source, dict) else None)
        observed_at = retest.completed_at or utc_now_db()
        exclude_evals = (retest.linked_evaluation_id,) if retest.linked_evaluation_id is not None else ()
        exclude_retests = (retest.id,)

    question_id = source.get("question_id") if isinstance(source, dict) else None
    question = (
        await db.scalar(select(Question).where(Question.id == question_id, Question.user_id == user_id))
        if question_id is not None else None
    )
    if prompt_text is None and question is not None:
        prompt_text = question.content
    raw_meta = extract_question_transfer_metadata(
        question,
        source_metadata=source if isinstance(source, dict) else None,
    )
    transfer_meta = QuestionTransferMetadata(
        question_family=raw_meta["question_family"],
        scenario_key=raw_meta["scenario_key"],
        constraints=raw_meta["constraints"],
        criterion_version=raw_meta["criterion_version"] or OBJECTIVE_SCORING_VERSION,
        method_hint_hidden=raw_meta["method_hint_hidden"],
        tags_verified=raw_meta["tags_verified"],
        metadata_source=raw_meta["metadata_source"],
        capability_ids=tuple(int(cid) for cid in (concept_ids or ())),
    )
    material_id = source.get("material_id") if isinstance(source, dict) else None
    display_event = await current_prompt_display(
        db, user_id, evaluation.task_id, source, display_id,
        retest.id if retest and retest.linked_evaluation_id is None else None, observed_at,
    ) if display_id else None
    classification = await classify_db_transfer_attempt(
        db,
        user_id,
        goal_id=goal_id,
        capability_ids=concept_ids or (),
        question_id=question_id,
        prompt_text=prompt_text,
        metadata=transfer_meta,
        material_ids=(material_id,) if material_id is not None else (),
        hint_exposure="none",
        passed=(score == 100) if score in (0, 100) else None,
        has_credible_criterion=True,
        observed_at=observed_at,
        exclude_evaluation_ids=exclude_evals,
        exclude_retest_ids=exclude_retests,
        exclude_event_ids=(display_event,) if display_event else (),
        exposure_history_complete=bool(concept_ids and raw_meta["criterion_version"] and raw_meta["constraints"]
                                       and raw_meta["question_family"] and (not display_id or display_event)),
        before_at=observed_at,
    )
    transfer_fields = {
        "evidence_dimension": classification.evidence_dimension,
        "recorded_dimensions": list(classification.recorded_dimensions),
        "novelty_status": classification.novelty_status,
        "exposure_checked": classification.exposure_checked,
        "question_family": classification.question_family,
        "scenario_key": classification.scenario_key,
        "criterion_version": classification.criterion_version,
        "strict_unfamiliar_eligible": classification.strict_unfamiliar_eligible,
        "strict_unfamiliar_transfer": classification.strict_unfamiliar_transfer,
        "normal_independent_verified": classification.normal_independent_verified,
        "hint_exposure": classification.hint_exposure,
        "passed": classification.passed,
        "delay_days": classification.delay_days,
        "different_question_id": classification.different_question_id,
        "classification_reasons": list(classification.reasons),
    }
    has_transfer_meta = any((
        raw_meta["question_family"] is not None,
        raw_meta["scenario_key"] is not None,
        bool(raw_meta["constraints"]),
        raw_meta["criterion_version"] is not None,
        raw_meta["method_hint_hidden"] is not None,
        raw_meta["tags_verified"],
        raw_meta["metadata_source"] not in ("", "none"),
    ))
    event_payload = {
        "evaluation_id": evaluation.id,
        "retest_id": retest.id if retest is not None else None,
        "concept_ids": concept_ids,
    }
    if has_transfer_meta:
        event_payload.update({"question_id": question_id, **transfer_fields})
    event = await record_learning_event(
        db, user_id, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, source=_EVENT_SOURCE,
        payload=event_payload,
        metadata={"transfer_classification": transfer_fields, **transfer_fields, "display_event_id": display_event},
        occurred_at=observed_at,
        event_category=EventCategory.PRACTICE, goal_id=goal_id, task_id=evaluation.task_id,
        material_id=source["material_id"], chapter_id=source["chapter_id"], dedupe_key=key,
    )
    event_id = event["id"]
    if retest is None:
        evaluation.assessment_meta = {**evaluation.assessment_meta, "source_event_id": event_id}
    else:
        retest.source_ref = {**retest.source_ref, "source_event_id": event_id}
    await db.flush()
    await project_objective_outcome(db, await db.get(LearningEvent, event_id))


async def project_objective_outcome(
    db: AsyncSession, event: LearningEvent, concept_id: int | None = None,
) -> int:
    """Use the owner-scoped, persisted assessment as the only scoring authority."""
    if event.source != _EVENT_SOURCE:
        return 0
    payload = event.event_data or {}
    evaluation = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.id == payload.get("evaluation_id"), OutputEvaluation.user_id == event.user_id,
    ))
    meta = evaluation.assessment_meta if evaluation is not None else None
    if not meta or meta.get("flow") != FIRST_PARTY_OUTCOME:
        return 0
    retest_id = payload.get("retest_id")
    if retest_id is None:
        if (meta.get("assessment_status") != "objective_verified"
                or meta.get("source_event_id") != event.id or meta.get("hint_exposure") != "none"):
            return 0
        source, concept_ids = evaluation.source_ref, meta["concept_ids"]
        source_type, source_id, score = "output_evaluation", evaluation.id, evaluation.score
    else:
        retest = await db.scalar(select(OutcomeRetest).where(
            OutcomeRetest.id == retest_id, OutcomeRetest.user_id == event.user_id,
            OutcomeRetest.evaluation_id == evaluation.id,
        ))
        if not (
            retest and retest.source_ref and retest.source_ref.get("source_event_id") == event.id
            and retest.task_id == evaluation.task_id and retest.status in ("passed", "failed")
            and retest.source_ref.get("flow") == FIRST_PARTY_OUTCOME
            and retest.answer_without_hints and retest.evidence_quality == "answer_key"
        ):
            return 0
        source, concept_ids = retest.source_ref, retest.source_ref["concept_ids"]
        source_type, source_id, score = "outcome_retest", retest.id, retest.response_score
    if score not in (0, 100) or not concept_ids:
        return 0
    targets = select(Concept.id).where(Concept.user_id == event.user_id, Concept.id.in_(concept_ids))
    if concept_id is not None:
        targets = targets.where(Concept.id == concept_id)
    owned = list(await db.scalars(targets.order_by(Concept.id)))
    transfer_source = payload if "novelty_status" in payload else (
        event.extra_metadata if isinstance(event.extra_metadata, dict) else {}
    )
    for target in owned:
        evidence_payload = {
            "scoring_version": OBJECTIVE_SCORING_VERSION, "hint_exposure": "none",
            "verification": "verified_correct" if score == 100 else "verified_incorrect",
            "independent": True, "hint_used": False,
            "question_ref": {key: source[key] for key in ("material_id", "chapter_id", "question_id", "revision")},
            "evaluation_id": evaluation.id, "retest_id": retest_id,
        }
        for transfer_key in (
            "evidence_dimension", "novelty_status", "exposure_checked",
            "question_family", "scenario_key", "criterion_version",
            "strict_unfamiliar_transfer",
        ):
            if transfer_key in transfer_source:
                evidence_payload[transfer_key] = transfer_source[transfer_key]
        projected = await record_evidence(
            db, event.user_id, target, "answer", score=score / 100, reliability=0.8,
            source_event_id=event.id, source_type=source_type, source_id=source_id,
            dimension="objective_answer", observed_at=event.timestamp,
            payload=evidence_payload,
        )
        # The assessment clock can lead the projection clock. Replays must
        # include this server-graded fact without moving newer evidence back.
        projected_at = projected["state"].get("updated_at")
        if projected_at and event.timestamp > to_db_utc(datetime.fromisoformat(projected_at)):
            await recompute_concept_state(
                db, event.user_id, target, as_of=max(event.timestamp, utc_now_db()), persist=True,
            )
    return len(owned)
