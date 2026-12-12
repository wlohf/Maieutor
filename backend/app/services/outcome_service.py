"""Goal-aware, bounded remediation scheduling and delayed retest projection.

Deterministic local policy; never uses an LLM to invent a question, never marks
tasks complete, and never promotes an AI oral score into engineering mastery.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Sequence
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.progress import OutputEvaluation
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.material import Chapter, Material
from app.models.question import Question
from app.models.concept import Concept, ConceptLink
from app.services.outcome_question_service import (
    OBJECTIVE_QUESTION_TYPES, _OBJECTIVE_MODES, assessment_chapter_id, scoped_question_chapter,
)
from app.services.outcome_question_service import FIRST_PARTY_OUTCOME, outcome_question_revision, retest_question
from app.utils.utc import utc_today

ASSESSMENT_MODES = frozenset({"goal_based", "interview", "past_exam", "practice", "source_based"})
DEFAULT_MAX_DAILY = 2
MAX_EXISTING_LOAD_PER_DAY = 3
MAX_LOOKAHEAD_DAYS = 365


async def owned_goal(db: AsyncSession, user_id: int, goal_id: int) -> Goal | None:
    return await db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))


async def policy_for(db: AsyncSession, user_id: int, goal_id: int) -> GoalOutcomePolicy | None:
    return await db.scalar(select(GoalOutcomePolicy).where(
        GoalOutcomePolicy.user_id == user_id, GoalOutcomePolicy.goal_id == goal_id,
    ))


def policy_data(policy: GoalOutcomePolicy | None, goal_id: int) -> dict:
    if policy is None:
        return {"goal_id": goal_id, "mode": "goal_based", "source_material_id": None,
                "daily_remediation_limit": DEFAULT_MAX_DAILY, "auto_schedule": True,
                "retest_delay_days": 2, "configured": False}
    return {"goal_id": goal_id, "mode": policy.mode,
            "source_material_id": policy.source_material_id,
            "daily_remediation_limit": policy.daily_remediation_limit,
            "auto_schedule": policy.auto_schedule, "retest_delay_days": policy.retest_delay_days,
            "configured": True}


def json_actions(raw: str | None) -> list[str]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    cleaned: list[str] = []
    for item in items:
        if isinstance(item, str):
            action = " ".join(item.split())[:180]
            if len(action) >= 3 and action not in cleaned:
                cleaned.append(action)
    return cleaned


async def _select_distinct_source_question(
    db: AsyncSession, uid: int, goal: Goal, task: Task,
    policy: GoalOutcomePolicy,
    original_evaluation: OutputEvaluation,
) -> Question | None:
    material_id = policy.source_material_id or goal.material_id
    if not material_id:
        return None
    prior = original_evaluation.source_ref if isinstance(original_evaluation.source_ref, dict) else {}
    exclude = prior.get("question_id")
    query = (
        select(Question).join(Chapter, Question.chapter_id == Chapter.id)
        .join(Material, Chapter.material_id == Material.id)
        .where(Question.user_id == uid, Material.user_id == uid, Material.id == material_id,
               Question.answer.is_not(None), Question.answer != "")
    )
    chapter_id = await scoped_question_chapter(db, uid, task, goal, policy)
    if chapter_id:
        query = query.where(Question.chapter_id == chapter_id)
    if isinstance(exclude, int):
        query = query.where(Question.id != exclude)
    return await db.scalar(query.order_by(Question.id).limit(1))


async def schedule_bounded_remediation(
    db: AsyncSession,
    uid: int,
    evaluation: OutputEvaluation,
    *,
    requested_actions: list[str] | None = None,
    today: date | None = None,
) -> dict:
    """Caller holds per-user mutation lock; commit is caller's responsibility.

    Idempotent by Task.planning_idempotency_key and OutcomeRetest unique eval ID.
    Handles up to two actions from a single AI evaluation, with a hard per-user
    daily budget and no forced catch-up of long overdue work.
    """
    if evaluation.user_id != uid:
        raise ValueError("unowned_evaluation")
    task = await db.get(Task, evaluation.task_id)
    if task is None:
        raise ValueError("task_removed")
    goal = await owned_goal(db, uid, task.goal_id)
    if goal is None:
        raise ValueError("goal_not_owned")
    policy = await policy_for(db, uid, goal.id)
    if policy is None:
        policy = SimpleNamespace(
            mode="goal_based",
            source_material_id=goal.material_id,
            daily_remediation_limit=DEFAULT_MAX_DAILY,
            auto_schedule=True,
            retest_delay_days=2,
        )
    if evaluation.passed is True:
        return {"created": [], "existing": [], "retest": None, "reason": "assessment_passed"}
    options = json_actions(evaluation.next_actions)
    chosen = requested_actions or options[:2]
    if any(action not in options for action in chosen) or not chosen or len(chosen) > 2:
        raise ValueError("invalid_actions")
    chosen = list(dict.fromkeys(chosen))
    anchor = today or utc_today()
    if not isinstance(anchor, date):
        raise ValueError("invalid_date")
    # Capacity across ALL the user's active goals. Overdue remediation tasks
    # remain in the daily queue; scheduling never changes an older plan.
    future = (await db.scalars(select(Task).join(Goal, Goal.id == Task.goal_id).where(
        Goal.user_id == uid,
        or_(Task.planner_origin == "remediation",
            (Goal.status == "active") & (Task.status != "completed")),
        Task.planned_date.is_not(None), Task.planned_date >= anchor + timedelta(days=1),
        Task.planned_date <= anchor + timedelta(days=MAX_LOOKAHEAD_DAYS),
    ))).all()
    remediation_by_day: dict[date, int] = defaultdict(int)
    goal_remediation_by_day: dict[date, int] = defaultdict(int)
    original_by_day: dict[date, int] = defaultdict(int)
    for existing in future:
        target = remediation_by_day if existing.planner_origin == "remediation" else original_by_day
        target[existing.planned_date] += 1
        if existing.planner_origin == "remediation" and existing.goal_id == goal.id:
            goal_remediation_by_day[existing.planned_date] += 1

    created: list[dict] = []
    existed: list[dict] = []
    latest = anchor
    for index, action in enumerate(chosen):
        key = f"remediation:{evaluation.id}:{index}"
        previous = await db.scalar(select(Task).where(
            Task.goal_id == goal.id, Task.planning_idempotency_key == key,
        ))
        if previous is not None:
            existed.append({"id": previous.id, "planned_date": previous.planned_date.isoformat(),
                            "title": previous.title})
            if previous.planned_date > latest:
                latest = previous.planned_date
            continue
        plan_date = None
        for offset in range(1, MAX_LOOKAHEAD_DAYS + 1):
            candidate = anchor + timedelta(days=offset)
            if (remediation_by_day[candidate] < DEFAULT_MAX_DAILY
                    and goal_remediation_by_day[candidate] < policy.daily_remediation_limit
                    and original_by_day[candidate] < MAX_EXISTING_LOAD_PER_DAY):
                plan_date = candidate
                break
        if plan_date is None:
            raise ValueError("no_safe_schedule_slot")
        remediation_by_day[plan_date] += 1
        goal_remediation_by_day[plan_date] += 1
        remedial = Task(
            goal_id=goal.id, parent_task_id=task.id,
            roadmap_version_id=task.roadmap_version_id,
            roadmap_node_key=task.roadmap_node_key,
            title="补学：" + action[:186], description=(
                f"来自学习效果检测 #{evaluation.id}，请针对这一个薄弱点练习并说明原因。"
                "此补学不替代长期学习路线，完成后仍需延迟复测。"),
            task_type="review", planned_date=plan_date, status="pending",
            planner_origin="remediation", planning_idempotency_key=key,
            date_locked=False, estimated_minutes=10, estimate_source="outcome_gap_v1",
        )
        db.add(remedial)
        await db.flush()
        created.append({"id": remedial.id, "planned_date": plan_date.isoformat(),
                        "title": remedial.title})
        if plan_date > latest:
            latest = plan_date

    retest = await db.scalar(select(OutcomeRetest).where(
        OutcomeRetest.user_id == uid, OutcomeRetest.evaluation_id == evaluation.id))
    if retest is None:
        meta = evaluation.assessment_meta or {}
        if meta.get("flow") == FIRST_PARTY_OUTCOME:
            # Each confirmed new learning cycle requires a genuinely fresh
            # source question. Old retests must not be reused as new proof.
            chosen = await retest_question(
                db, uid, task, goal, policy, evaluation.source_ref, meta["concept_ids"],
                evaluation_id=evaluation.id,
            )
            source_ref = {"flow": FIRST_PARTY_OUTCOME}
            question = None
            if chosen:
                source, concept_ids = chosen
                question = source.question
                source_ref.update(source.reference(), concept_ids=concept_ids, options=source.public_options)
        else:
            question = await _select_distinct_source_question(db, uid, goal, task, policy, evaluation)
            source_ref = {"type": "imported_question", "question_id": question.id} if question else None
        # Retest after the last remediation date. Candidate questions from
        # imported study material are never rewritten or fabricated by a model.
        retest = OutcomeRetest(
            user_id=uid, goal_id=goal.id, task_id=task.id, evaluation_id=evaluation.id,
            due_date=latest + timedelta(days=policy.retest_delay_days),
            mode=policy.mode, question_id=question.id if question else None,
            question_text=question.content[:4000] if question else None,
            source_ref=source_ref,
            status="scheduled" if question else "needs_question",
        )
        db.add(retest)
        await db.flush()
    return {"created": created, "existing": existed, "retest": retest_data(retest),
            "reason": "scheduled"}


async def live_retest_question(db: AsyncSession, row: OutcomeRetest):
    """Resolve a due question without mutating its pinned identity on read."""
    ref = row.source_ref or {}
    if row.status not in ("scheduled", "needs_question") or row.response_text is not None:
        return None
    if ref.get("flow") != FIRST_PARTY_OUTCOME:
        if not row.question_id or not row.question_text:
            return None
        question = await db.scalar(select(Question).join(Chapter, Chapter.id == Question.chapter_id)
            .join(Material, Material.id == Chapter.material_id).where(Question.user_id == row.user_id,
                Material.user_id == row.user_id, Question.id == row.question_id))
        if question and question.content[:4000] == row.question_text:
            return {"question_id": question.id, "question_text": row.question_text}
        return None
    record = (await db.execute(select(Task, Goal, OutputEvaluation).select_from(Task)
        .join(Goal, Goal.id == Task.goal_id).join(OutputEvaluation, OutputEvaluation.task_id == Task.id)
        .where(Task.id == row.task_id, Goal.id == row.goal_id, Goal.user_id == row.user_id,
               OutputEvaluation.id == row.evaluation_id, OutputEvaluation.user_id == row.user_id))).first()
    if not record:
        return None
    task, goal, original = record
    policy = await policy_for(db, row.user_id, goal.id)
    meta = original.assessment_meta or {}
    if not policy or meta.get("flow") != FIRST_PARTY_OUTCOME or not original.source_ref:
        return None
    candidate = await retest_question(db, row.user_id, task, goal, policy, original.source_ref,
        meta.get("concept_ids", []), question_id=row.question_id, evaluation_id=original.id, lock_source=False)
    if not candidate:
        return None
    source = candidate[0]
    if row.question_id and (source.revision != ref.get("revision") or row.question_text != source.question.content[:4000]):
        return None
    return source.view()


async def retest_readiness(db: AsyncSession, row: OutcomeRetest, *, today: date | None = None) -> dict:
    """Use completion evidence, not planned calendar dates, to unlock a retest.

    A delayed task does NOT silently become completed when its due date passes.
    The 1–2 item carryover queue remains the same until the learner finishes.
    """
    # Filter by the exact evaluation ID; other tasks on the same goal or node
    # must not block or falsely satisfy this retest.
    remedials = (await db.execute(select(Task.id, Task.title, Task.sync_version, Task.status, Task.completed_at).where(
        Task.goal_id == row.goal_id,
        Task.parent_task_id == row.task_id,
        Task.planner_origin == "remediation",
        Task.planning_idempotency_key.like(f"remediation:{row.evaluation_id}:%"),
    ))).all()
    incomplete = [t for t in remedials if t.status != "completed" or t.completed_at is None]
    policy = await policy_for(db, row.user_id, row.goal_id)
    delay = policy.retest_delay_days if policy is not None else 2
    latest = max((task.completed_at.date() for task in remedials if task.completed_at),
                 default=None)
    completed_after = latest + timedelta(days=delay) if latest else None
    effective = max(row.due_date, completed_after) if completed_after else row.due_date
    reference_day = today or utc_today()
    return {
        "ready": not incomplete and bool(remedials) and reference_day >= effective,
        "pending_remediation": len(incomplete),
        "tasks": [{"id": t.id, "title": t.title, "sync_version": t.sync_version,
                   "completed": t.status == "completed" and t.completed_at is not None} for t in remedials],
        "effective_due_date": effective.isoformat(),
        "reason": "remediation_unfinished" if incomplete or not remedials
            else "retest_not_due" if reference_day < effective else "ready",
    }


async def batch_retest_readiness(
    db: AsyncSession,
    rows: Sequence[OutcomeRetest],
    *,
    today: date | None = None,
) -> dict[int, dict]:
    """O(1)-query batched equivalent of ``retest_readiness`` for 1..N pending retests (C10)."""
    if not rows:
        return {}
    user_id = rows[0].user_id
    goal_ids = {r.goal_id for r in rows}
    task_ids = {r.task_id for r in rows}
    eval_prefixes = {f"remediation:{r.evaluation_id}:" for r in rows}

    remedial_rows = (
        await db.execute(
            select(
                Task.id,
                Task.goal_id,
                Task.parent_task_id,
                Task.title,
                Task.sync_version,
                Task.planned_date,
                Task.status,
                Task.completed_at,
                Task.planning_idempotency_key,
            ).where(
                Task.goal_id.in_(goal_ids),
                Task.parent_task_id.in_(task_ids),
                Task.planner_origin == "remediation",
            )
        )
    ).all()

    by_key: dict[tuple[int, int, str], list] = defaultdict(list)
    for t in remedial_rows:
        key = t.planning_idempotency_key or ""
        parts = key.split(":", 2)
        if len(parts) >= 2 and f"{parts[0]}:{parts[1]}:" in eval_prefixes:
            by_key[(t.goal_id, t.parent_task_id, f"{parts[0]}:{parts[1]}:")].append(t)

    policies = {
        p.goal_id: p
        for p in (
            await db.scalars(
                select(GoalOutcomePolicy).where(
                    GoalOutcomePolicy.user_id == user_id,
                    GoalOutcomePolicy.goal_id.in_(goal_ids),
                )
            )
        ).all()
    }
    reference_day = today or utc_today()
    out: dict[int, dict] = {}
    for row in rows:
        remedials = by_key.get((row.goal_id, row.task_id, f"remediation:{row.evaluation_id}:"), [])
        incomplete = [t for t in remedials if t.status != "completed" or t.completed_at is None]
        policy = policies.get(row.goal_id)
        delay = policy.retest_delay_days if policy is not None else 2
        latest = max((t.completed_at.date() for t in remedials if t.completed_at), default=None)
        completed_after = latest + timedelta(days=delay) if latest else None
        effective = max(row.due_date, completed_after) if completed_after else row.due_date
        out[row.id] = {
            "ready": not incomplete and bool(remedials) and reference_day >= effective,
            "pending_remediation": len(incomplete),
            "tasks": [
                {
                    "id": t.id,
                    "title": t.title,
                    "sync_version": t.sync_version,
                    "planned_date": t.planned_date.isoformat() if t.planned_date else None,
                    "completed": t.status == "completed" and t.completed_at is not None,
                }
                for t in remedials
            ],
            "effective_due_date": effective.isoformat(),
            "reason": (
                "remediation_unfinished"
                if incomplete or not remedials
                else "retest_not_due"
                if reference_day < effective
                else "ready"
            ),
        }
    return out


async def batch_live_retest_question_ids(
    db: AsyncSession,
    rows: Sequence[OutcomeRetest],
) -> set[int]:
    """O(1)-query batched check of which ready retests have a live, tamper-free question (C10)."""
    eligible = [
        r for r in rows
        if r.status in ("scheduled", "needs_question") and r.response_text is None
    ]
    if not eligible:
        return set()
    user_id = eligible[0].user_id
    live_ids: set[int] = set()

    # Imported questions retain their legacy pin check. All first-party questions
    # share the same policy, exposure and concept filters as the single-row path.
    eligible = [r for r in eligible if r.user_id == user_id]
    non_fp = [r for r in eligible if (r.source_ref or {}).get("flow") != FIRST_PARTY_OUTCOME]
    first_party = [r for r in eligible if (r.source_ref or {}).get("flow") == FIRST_PARTY_OUTCOME]

    # 1. Non-first-party pinned questions (1 batched query)
    qids_non_fp = {r.question_id for r in non_fp if r.question_id and r.question_text}
    if qids_non_fp:
        q_rows = (
            await db.execute(
                select(Question.id, Question.content)
                .join(Chapter, Chapter.id == Question.chapter_id)
                .join(Material, Material.id == Chapter.material_id)
                .where(
                    Question.user_id == user_id,
                    Material.user_id == user_id,
                    Question.id.in_(qids_non_fp),
                )
            )
        ).all()
        content_by_qid = {qid: (content or "")[:4000] for qid, content in q_rows}
        for r in non_fp:
            if r.question_id and r.question_text and content_by_qid.get(r.question_id) == r.question_text:
                live_ids.add(r.id)

    if first_party:
        live_ids.update(await _available_variants(db, user_id, first_party))

    return live_ids


async def _available_variants(db: AsyncSession, uid: int, rows: Sequence[OutcomeRetest]) -> set[int]:
    """Batch the same ownership, exposure and concept rules as retest_question.

    Only decide readiness here. The submission still pins and verifies the exact
    question under the ordinary domain lock.
    """
    originals = (await db.execute(select(
        OutputEvaluation.id, OutputEvaluation.task_id, Task.goal_id, Task.chapter_id,
        Material.id.label("task_mid"), Goal.material_id.label("goal_mid"),
        OutputEvaluation.source_ref, OutputEvaluation.assessment_meta, GoalOutcomePolicy.source_material_id,
    ).select_from(OutputEvaluation).join(Task, Task.id == OutputEvaluation.task_id)
        .outerjoin(Chapter, Chapter.id == Task.chapter_id)
        .outerjoin(Material, (Material.id == Chapter.material_id) & (Material.user_id == uid))
        .join(Goal, Goal.id == Task.goal_id).join(GoalOutcomePolicy, GoalOutcomePolicy.goal_id == Goal.id)
        .where(OutputEvaluation.user_id == uid, Goal.user_id == uid, GoalOutcomePolicy.user_id == uid,
               GoalOutcomePolicy.mode.in_(_OBJECTIVE_MODES), GoalOutcomePolicy.source_material_id.is_not(None),
               OutputEvaluation.id.in_([r.evaluation_id for r in rows])))).all()
    sources = {o.id: o for o in originals if o.source_ref and (o.assessment_meta or {}).get("flow") == FIRST_PARTY_OUTCOME}
    if not sources:
        return set()
    mids = {o.source_material_id for o in sources.values()}
    seen_ids, seen_text = defaultdict(set), defaultdict(set)
    for mid, qid, text in await db.execute(select(
        OutputEvaluation.material_id,
        OutputEvaluation.source_ref["question_id"].as_integer(),
        OutputEvaluation.source_ref["question_text"].as_string(),
    ).where(OutputEvaluation.user_id == uid, OutputEvaluation.material_id.in_(mids),
            OutputEvaluation.assessment_meta["flow"].as_string() == FIRST_PARTY_OUTCOME)):
        seen_ids[mid].add(qid)
        if text:
            seen_text[mid].add(" ".join(text.casefold().split()))
    reserved = defaultdict(set)
    for task, qid, eid in await db.execute(select(OutcomeRetest.task_id, OutcomeRetest.question_id,
                                                OutcomeRetest.evaluation_id).where(
            OutcomeRetest.user_id == uid, OutcomeRetest.task_id.in_([r.task_id for r in rows]),
            OutcomeRetest.question_id.is_not(None))):
        reserved[task, qid].add(eid)
    pool = defaultdict(list)
    pinned = {r.question_id for r in rows if r.question_id}
    unpinned_mids = {sources[r.evaluation_id].source_material_id for r in rows
                     if not r.question_id and r.evaluation_id in sources}
    revisions = {}
    for q, mid, content_hash, file_hash in await db.execute(select(
        Question, Material.id, Material.content_hash, Material.file_hash,
    ).select_from(Question).join(Chapter, Chapter.id == Question.chapter_id)
        .join(Material, Material.id == Chapter.material_id)
        .where(Material.user_id == uid, Material.id.in_(mids), Question.user_id == uid,
               or_(Material.id.in_(unpinned_mids), Question.id.in_(pinned)),
               Question.question_type.in_(OBJECTIVE_QUESTION_TYPES), func.trim(Question.answer) != "")):
        normalized = " ".join(q.content.casefold().split())
        if q.answer.strip() and q.id not in seen_ids[mid] and normalized not in seen_text[mid]:
            pool[mid].append((q.chapter_id, q.id, normalized))
            if q.id in pinned:
                revisions[q.id] = (q.content[:4000], outcome_question_revision(uid, mid, content_hash, file_hash, q))
    if not pool:
        return set()
    links = defaultdict(set)
    for kind, target, cid in await db.execute(select(
        ConceptLink.target_type, ConceptLink.target_id, ConceptLink.concept_id,
    ).join(Concept, Concept.id == ConceptLink.concept_id).where(
        ConceptLink.user_id == uid, Concept.user_id == uid, Concept.review_status == "confirmed",
        or_((ConceptLink.target_type == "question") & ConceptLink.target_id.in_(
            select(Question.id).join(Chapter).where(Chapter.material_id.in_(mids), Question.user_id == uid)),
            (ConceptLink.target_type == "chapter") & ConceptLink.target_id.in_(
                select(Chapter.id).where(Chapter.material_id.in_(mids)))))):
        links[kind, target].add(cid)
    live = set()
    for r in rows:
        original = sources.get(r.evaluation_id)
        if not original or (original.task_id, original.goal_id) != (r.task_id, r.goal_id):
            continue
        required = set(original.assessment_meta.get("concept_ids") or ())
        prior = original.source_ref
        prompt = " ".join((prior.get("question_text") or "").casefold().split())
        scope_chapter = assessment_chapter_id(original.chapter_id, original.task_mid, original.goal_mid,
                                               original.source_material_id)
        for chapter, qid, text in pool[original.source_material_id]:
            if scope_chapter is not None and scope_chapter != chapter:
                continue
            if r.question_id and (qid != r.question_id or revisions.get(qid) != (
                    r.question_text, r.source_ref.get("revision"))):
                continue
            if reserved[r.task_id, qid] - {r.evaluation_id} or qid == prior.get("question_id") or text == prompt:
                continue
            direct = links["question", qid]
            fallback = links["chapter", chapter]
            if not required or required.intersection(direct or (fallback if len(fallback) == 1 else ())):
                live.add(r.id)
                break
    return live


def retest_data(row: OutcomeRetest) -> dict:
    result = {"id": row.id, "goal_id": row.goal_id, "task_id": row.task_id,
            "evaluation_id": row.evaluation_id, "mode": row.mode,
            "due_date": row.due_date.isoformat(), "status": row.status,
            "question_id": row.question_id, "question_text": row.question_text,
            "source_ref": row.source_ref, "response_score": row.response_score,
            "answer_without_hints": row.answer_without_hints,
            "evidence_kind": row.evidence_kind, "evidence_quality": row.evidence_quality,
            "mastery_status": mastery_projection(row)}
    if (row.source_ref or {}).get("flow") == FIRST_PARTY_OUTCOME:
        result["response_text"] = row.response_text
    return result


def mastery_projection(row: OutcomeRetest) -> str:
    """No oral or AI-only result promotes engineering mastery."""
    if row.status == "needs_question":
        return "source_required"
    if row.status == "awaiting_review" and row.evidence_quality == "ai_assessed":
        return "provisional_needs_independent_evidence"
    if row.status in ("scheduled", "awaiting_review"):
        return "retest_pending"
    if row.status != "passed":
        return "needs_more_practice"
    if not row.answer_without_hints:
        return "guided_practice"
    if row.mode in ("past_exam", "source_based") and row.evidence_quality == "answer_key":
        return "goal_assessment_verified"
    return "provisional_needs_independent_evidence"


def normalized_objective_answer(text: str) -> str:
    # Only objective single answers are automatically checked. No fuzzy free
    # form semantic comparison that could incorrectly certify essay answers.
    return re.sub(r"\s+", "", (text or "").strip()).casefold()


def objective_answer_aliases(question: Question, text: str) -> set[str]:
    """Recognize an unambiguous choice label or option text, including legacy banks."""
    value = normalized_objective_answer(text)
    options = question.options
    if question.question_type != "choice" or not isinstance(options, list) or not all(isinstance(o, str) for o in options):
        return {value, text.strip()}
    groups = []
    for i, option in enumerate(options):
        label = re.match(r"^\s*([A-Za-z])[.、:：)）．]\s*(.+)$", option)
        aliases = {option.strip()}
        if label:
            aliases.update((label[1].upper(), label[1].lower(), label[2].strip()))
        elif i < 26:
            aliases.update((chr(ord("A") + i), chr(ord("a") + i)))
        groups.append(aliases | {normalized_objective_answer(alias) for alias in aliases})
    matches = [group for group in groups if value in group]
    if len(matches) != 1:
        return {value, text.strip()}
    group = matches[0]
    return {alias for alias in group if sum(normalized_objective_answer(alias) in other for other in groups) == 1}


def objective_answer_matches(question: Question, answer: str) -> bool:
    return normalized_objective_answer(question.answer) in objective_answer_aliases(question, answer)


async def skip_retest(db: AsyncSession, uid: int, retest_id: int) -> dict | None:
    """Explicitly skip a delayed retest so it stays skipped and is never re-queued."""
    row = await db.scalar(
        select(OutcomeRetest)
        .where(OutcomeRetest.id == retest_id, OutcomeRetest.user_id == uid)
        .with_for_update()
    )
    if row is None:
        return None
    row.status = "skipped"
    await db.flush()
    return retest_data(row)
