"""Snapshots, pure history reads and concept evidence for output evaluations."""
from __future__ import annotations
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import select
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.concept import Concept, ConceptLink
from app.models.progress import OutputEvaluation
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import EventCategory
from app.services.learning_event_service import record_learning_event
from app.services.learner_model_service import record_evidence
from app.utils.sync import _canonical_json, require_matching_version
from app.utils.utc import to_utc_iso

EVALUATION_PATH = "/api/learning/evaluate-output"
DEFAULT_RUBRIC = "准确性、结构清晰、覆盖关键点、可复述性"


async def owned_task(db, user_id: int, task_id: int):
    row = (await db.execute(select(Task, Goal).join(Goal, Goal.id == Task.goal_id).where(
        Task.id == task_id, Goal.user_id == user_id
    ).execution_options(populate_existing=True))).one_or_none()
    if row is None:
        raise HTTPException(404, "任务不存在")
    return row


async def owned_live_session(db, user_id, task_id, session_id):
    if session_id is None:
        return None
    from app.models.session import StudySession
    from app.services.study_session_service import is_session_live
    session = await db.scalar(select(StudySession).where(
        StudySession.id == session_id, StudySession.user_id == user_id,
        StudySession.task_id == task_id,
    ).execution_options(populate_existing=True))
    if session is None:
        raise HTTPException(404, "学习时段不存在")
    if not is_session_live(session):
        raise HTTPException(409, "这段学习已结束，请重新开始学习")
    return session


async def evaluation_snapshot(db, user_id, body):
    task, goal = await owned_task(db, user_id, body.task_id)
    require_matching_version(task.sync_version,
                             str(body.task_version) if body.task_version is not None else None)
    await owned_live_session(db, user_id, task.id, body.study_session_id)
    material = await db.scalar(select(Material).where(
        Material.id == goal.material_id, Material.user_id == user_id
    )) if goal.material_id else None
    chapter = await db.scalar(select(Chapter).join(Material).where(
        Chapter.id == task.chapter_id, Material.user_id == user_id
    )) if task.chapter_id else None
    if task.chapter_id and chapter is None:
        raise HTTPException(404, "章节不存在")
    if chapter and (material is None or chapter.material_id != material.id):
        raise HTTPException(409, "任务与章节所属资料不一致")
    text, source_ref, grounding = "", None, "task_only"
    if chapter:
        start, end = chapter.source_start, chapter.source_end
        content = material.content or ""
        if start is not None and end is not None and 0 <= start < end <= len(content):
            text = content[start:end]
            if text.strip():
                grounding = "chapter_text"
                source_ref = {"material_id": material.id, "chapter_id": chapter.id,
                              "content_hash": material.content_hash, "start": start, "end": end}
                if len(text) > 6000:
                    text = text[:4000] + "\n…\n" + text[-2000:]
        if grounding != "chapter_text" and (chapter.content or "").strip():
            grounding, text = "key_points", chapter.content[:6000]
    concepts = []
    if chapter:
        concepts = [{"concept_id": c.id, "name": c.name} for c in (await db.scalars(
            select(Concept).join(ConceptLink, ConceptLink.concept_id == Concept.id).where(
                Concept.user_id == user_id, ConceptLink.user_id == user_id,
                ConceptLink.target_type == "chapter", ConceptLink.target_id == chapter.id
            ).order_by(Concept.id).limit(8)
        )).all()]
    output = body.output_text[:5000]
    rubric = body.rubric.strip() if body.rubric and body.rubric.strip() else DEFAULT_RUBRIC
    # One unchanged learner answer remains one piece of evidence even when
    # its rubric, model or source is re-evaluated. Request fingerprinting is
    # separate and still includes every transport field.
    answer_hash = hashlib.sha256(_canonical_json({
        "task_id": task.id, "output": output,
        "chapter_id": chapter.id if chapter else None,
    }).encode()).hexdigest()
    return {"task_id": task.id, "task_title": task.title, "task_type": task.task_type,
            "task_version": task.sync_version, "goal_id": goal.id,
            "material_id": material.id if material else None,
            "chapter_id": chapter.id if chapter else None,
            "chapter_title": chapter.title if chapter else None,
            "output_text": output, "rubric": rubric, "grounding": grounding,
            "source_ref": source_ref, "reference_text": text, "concepts": concepts,
            "answer_hash": answer_hash,
            "chapter_content_hash": hashlib.sha256((chapter.content or "").encode()).hexdigest() if chapter else None}


def matched_concepts(raw, allowed):
    names = {item["name"]: item["concept_id"] for item in allowed}
    clean, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name, verdict = item.get("name"), item.get("verdict")
        if isinstance(name, str) and name in names and name not in seen and verdict in (
                "covered", "partial", "missing", "wrong"):
            clean.append({"concept_id": names[name], "name": name, "verdict": verdict})
            seen.add(name)
    return clean


async def record_evaluation_evidence(db, user_id, evaluation, snapshot):
    event = await record_learning_event(
        db, user_id, "task.evaluated", source="evaluation", event_category=EventCategory.PRACTICE,
        task_id=evaluation.task_id, chapter_id=evaluation.chapter_id,
        material_id=evaluation.material_id, goal_id=snapshot["goal_id"],
        session_id=evaluation.study_session_id,
        dedupe_key=f"task.evaluated:{evaluation.attempt_id or evaluation.id}",
        payload={"evaluation_id": evaluation.id, "score": evaluation.score,
                 "verification": "unverified", "hint_exposure": "unknown",
                 "passed": evaluation.passed, "grounding": evaluation.grounding},
    )
    if evaluation.grounding == "task_only":
        return 0
    count = 0
    scores = {"covered": .85, "partial": .55, "wrong": .15}
    for result in evaluation.concept_results or []:
        if result["verdict"] not in scores:
            continue
        # A new attempt evaluating the same unchanged answer is not independent
        # learning evidence (including a response lost on another device).
        prior = (await db.scalars(select(LearnerEvidence).where(
            LearnerEvidence.user_id == user_id,
            LearnerEvidence.concept_id == result["concept_id"],
            LearnerEvidence.source_type == "task_evaluation",
        ))).all()
        if any((row.payload or {}).get("answer_hash") == snapshot["answer_hash"] for row in prior):
            continue
        await record_evidence(
            db, user_id, result["concept_id"], "explanation", dimension="explanation",
            score=scores[result["verdict"]],
            reliability=.6 if evaluation.grounding == "chapter_text" else .5,
            source_event_id=event["id"], source_type="task_evaluation",
            source_id=f"evaluation:{evaluation.id}",
            payload={"evaluation_id": evaluation.id, "answer_hash": snapshot["answer_hash"],
                     "verification": "unverified", "hint_exposure": "unknown",
                     "verdict": result["verdict"], "grounding": evaluation.grounding,
                     "source_ref": evaluation.source_ref},
        )
        count += 1
    return count


def evaluation_item(row):
    def values(raw):
        try:
            value = json.loads(raw or "[]")
            return value if isinstance(value, list) else []
        except (TypeError, ValueError):
            return []
    meta = row.assessment_meta or {}
    return {
        "evaluation_id": row.id, "attempt_id": row.attempt_id,
        "task_id": row.task_id, "task_title": meta.get("task_title"),
        "chapter_id": row.chapter_id, "chapter_title": meta.get("chapter_title"),
        "material_id": row.material_id, "study_session_id": row.study_session_id,
        "output_text": row.output_text, "rubric": row.rubric,
        "score": row.score, "verdict": row.verdict, "passed": row.passed,
        "strengths": values(row.strengths), "gaps": values(row.gaps),
        "next_actions": values(row.next_actions), "grounding": row.grounding,
        "source_ref": row.source_ref, "evaluator": row.evaluator,
        "concepts": row.concept_results or [],
        "task_completed_now": bool(row.completed_task),
        "mastery_before": row.mastery_before, "mastery_after": row.mastery_after,
        "mastery_reason": meta.get("mastery_reason", "legacy"),
        "mastery_model_version": meta.get("mastery_model_version"),
        "mastery_projection": meta.get("projection"),
        # Same-chapter snapshots taken just before and after this attempt's
        # evidence was written; the UI animates their per-concept difference.
        "progress_before": meta.get("projection_before"),
        "progress_after": meta.get("projection"),
        "comparison": meta.get("comparison"), "next_step": meta.get("next_step"),
        "created_at": to_utc_iso(row.created_at),
    }


async def latest_session_evaluation(db, user_id: int, study_session_id: int):
    row = await db.scalar(select(OutputEvaluation).where(
        OutputEvaluation.user_id == user_id,
        OutputEvaluation.study_session_id == study_session_id,
    ).order_by(OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc()).limit(1))
    if row is None:
        return None
    return {key: value for key, value in evaluation_item(row).items()
            if key in {"evaluation_id", "task_id", "score", "verdict", "passed", "created_at"}}
