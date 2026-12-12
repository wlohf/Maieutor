"""Conservative, evidence-driven teaching adjustment for repeated learning gaps.

No model guess is recorded as a factual error cause. This is a read-only
decision function: explicit learner confirmation is required to change plans.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from sqlalchemy import select

from app.models.concept import Concept
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.outcome import OutcomeRetest
from app.services.learning_event_service import CanonicalEventType
from app.services.learning_intent import is_resume_utterance, parse_turn_intent


def is_resume_request(text: str) -> bool:
    return is_resume_utterance(text)


async def teaching_move(db, uid, *, goal_id, task_id, topic, adjustment, now):
    """Choose at most one instructional move; scoped evidence never certifies a whole lesson."""
    text = (topic or "").strip()[:240]
    turn = parse_turn_intent(text)
    if turn.intent == "direct_answer":
        return {"move": "answer_directly", "questions": 0}
    if turn.intent == "stop" or turn.available_minutes == 0:
        return {"move": "pause", "questions": 0}
    if turn.intent == "explicit_topic" and turn.direct_style:
        return {"move": "answer_directly", "questions": 0}
    if turn.available_minutes is not None and turn.available_minutes <= 10:
        return {"move": "short_example", "questions": 0, "minutes": turn.available_minutes}
    if turn.intent == "explicit_topic" and turn.no_quiz:
        return {"move": "worked_example", "questions": 0}

    facts = []
    if goal_id:
        query = (select(LearnerEvidence.concept_id, Concept.name, LearnerEvidence.score,
                        LearnerEvidence.source_event_id, LearnerEvidence.source_type)
            .join(Concept, Concept.id == LearnerEvidence.concept_id)
            .join(LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id)
            .where(Concept.user_id == uid, LearnerEvidence.user_id == uid, LearningEvent.user_id == uid,
                   Concept.review_status == "confirmed", LearningEvent.goal_id == goal_id,
                   LearningEvent.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED,
                   LearningEvent.source == "first_party_outcome", LearnerEvidence.evidence_category == "direct",
                   LearnerEvidence.source_type.in_(("output_evaluation", "outcome_retest")),
                   LearnerEvidence.observed_at <= now, LearnerEvidence.payload["hint_exposure"].as_string() == "none")
            .order_by(LearnerEvidence.observed_at.desc(), LearnerEvidence.id.desc()).limit(64))
        if task_id is not None:
            query = query.where(LearningEvent.task_id == task_id)
        facts = (await db.execute(query)).all()
    # Do not transfer a prior failure to an unrelated topic in the same course.
    match = next((f for f in facts if len(f.name) >= 2 and f.name.casefold() in text.casefold()), None)
    if not match and facts and (not text or is_resume_request(text)):
        match = facts[0]
    if match:
        scoped = [f for f in facts if f.concept_id == match.concept_id]
        failures = 0
        for fact in scoped:
            if fact.score != 0:
                break
            failures += 1
        if failures:
            move = "prerequisite_probe" if failures >= 2 else "contrastive_examples"
        else:
            move = "spaced_transfer" if match.source_type == "outcome_retest" else "fade_support"
        return {"move": move, "concept_id": match.concept_id, "basis_event_id": match.source_event_id, "questions": 1}
    if text and not is_resume_request(text):
        return {"move": "worked_example", "questions": 1}
    if adjustment and task_id and not facts:
        return {"move": adjustment["method"], "questions": 1}
    return {"move": "active_recall", "questions": 1}

@dataclass(frozen=True)
class TeachingEvidence:
    verified_independent_failures: int = 0
    verified_independent_passes: int = 0
    failures_since_verified_pass: int = 0
    latest_retest_status: str | None = None
    latest_retest_quality: str | None = None
    latest_retest_without_hints: bool | None = None
    latest_assessment_mode: str | None = None
    pending_remediation: int = 0


async def scoped_teaching_adjustment(db, user_id: int, goal_id: int, task_id: int | None, *, pending_remediation: int = 0) -> dict:
    """Inspect only this owner\'s evidence; no prompt text or answers leave SQL."""
    query = select(
        OutcomeRetest.status, OutcomeRetest.evidence_quality,
        OutcomeRetest.answer_without_hints, OutcomeRetest.mode,
    ).where(OutcomeRetest.user_id == user_id, OutcomeRetest.goal_id == goal_id,
            OutcomeRetest.status.in_(("passed", "failed", "awaiting_review")))
    if task_id is not None:
        query = query.where(OutcomeRetest.task_id == task_id)
    rows = (await db.execute(query.order_by(
        OutcomeRetest.completed_at.desc(), OutcomeRetest.id.desc()).limit(32))).all()
    valid_failures = sum(status == "failed" and quality == "answer_key" and without is True
                         for status, quality, without, _mode in rows)
    valid_passes = sum(status == "passed" and quality == "answer_key" and without is True
                      for status, quality, without, _mode in rows)
    failure_streak = 0
    for status, quality, without, _mode in rows:
        if quality != "answer_key" or without is not True:
            continue
        if status == "passed":
            break
        failure_streak += status == "failed"
    last = rows[0] if rows else (None, None, None, None)
    return adapt_teaching(TeachingEvidence(
        verified_independent_failures=valid_failures,
        verified_independent_passes=valid_passes,
        failures_since_verified_pass=failure_streak,
        latest_retest_status=last[0], latest_retest_quality=last[1],
        latest_retest_without_hints=last[2], latest_assessment_mode=last[3],
        pending_remediation=pending_remediation,
    ))


def adapt_teaching(evidence: TeachingEvidence) -> dict:
    """Policy label is not a diagnosis. Never infer a cognitive root cause."""
    failed = max(0, min(int(evidence.verified_independent_failures), 100))
    passed = max(0, min(int(evidence.verified_independent_passes), 100))
    failure_streak = max(0, min(int(evidence.failures_since_verified_pass), failed))
    latest_status = evidence.latest_retest_status
    quality = evidence.latest_retest_quality
    independent = evidence.latest_retest_without_hints is True
    verified = quality == "answer_key" and independent

    if evidence.pending_remediation > 0:
        method, next_step = "complete_bounded_remediation", "finish_existing_tasks"
    elif latest_status == "failed" and verified:
        method = "prerequisite_probe" if failure_streak >= 2 else "contrastive_examples"
        next_step = "review_evidence_then_confirm_remediation"
    elif latest_status == "passed" and verified:
        method, next_step = "spaced_transfer", "plan_future_independent_check"
    elif latest_status == "awaiting_review" or (latest_status in ("failed", "passed") and not verified):
        method, next_step = "independent_evidence_check", "request_verification"
    elif failure_streak:
        method, next_step = "contrastive_examples", "review_evidence_then_confirm_remediation"
    else:
        method, next_step = "active_recall", "continue_goal"

    return {
        "strategy_version": "teaching-adjustment-beta-v1",
        "method": method,
        "next_step": next_step,
        "independent_failures": failed,
        "independent_passes": passed,
        "failures_since_verified_pass": failure_streak,
        "root_cause": "unknown",
        "cause_requires_confirmation": True,
        "max_daily_remediation": 2,
        "requires_explicit_plan_confirmation": True,
        "goal_exam_verified": bool(latest_status == "passed" and verified and evidence.latest_assessment_mode in ("past_exam", "source_based")),
        "skill_mastery_verified": False,
        "source": "verified_assessment_metadata_only",
    }
