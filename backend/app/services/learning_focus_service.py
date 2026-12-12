"""Single read-only, SQL-backed learning focus. Never consumes coaching evidence."""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.goal import Goal, Task
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.coach import CoachNudge
from app.models.chat import ChatConversation, ChatMessage
from app.models.anki import AnkiCard
from app.models.question import Question
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.chapter_quiz import ChapterQuizAttempt
from app.services.learning_session_context import LearningScopeNotFound, _goal_view, _version, _label
from app.services.learning_recommendation_service import compute_active_focus
from app.models.material import Chapter
from app.services.handoff_refinement import current_handoff, get_active_directives
from app.services.learning_candidates import chapter_candidate, due_candidate, goal_material_ids
from app.services.learning_decision_kernel import (
    ActionCandidate, DirectiveConstraint, EvidenceSummary, LearningWorldSnapshot, ProtectionState, ScopeRef, TurnInput,
    decide_learning_action, project_primary_focus, project_mcp_brief,
)
from app.services.learning_closure import is_spoiler_leak
from app.services.learning_handoff_service import conversation_position, resolve_handoff_scope
from app.services.learning_intent import parse_turn_intent
from app.services.outcome_service import (
    batch_live_retest_question_ids,
    batch_retest_readiness,
)
from app.services.coach_redline_service import guard_generated_copy
from app.services.learning_friction_service import evaluate_commitment_friction, is_icebreaker_opted_out
from app.services.coach_learning_service import build_proactive_calibration_report
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

P1_KINDS = {"review_failed_retest", "complete_remediation", "take_retest", "select_retest_question"}


def fresh_handoff(saved, day):
    try:
        return 0 <= (day - date.fromisoformat(saved["study_date"])).days <= 3
    except (ValueError, TypeError, KeyError):
        return False


def _gap(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            value = [value]
    if isinstance(value, list) and value:
        item = value[0]
        return str(item.get("gap") or item.get("name") or item.get("description") or "") if isinstance(item, dict) else str(item)
    return ""


def _row_concept(row, concepts, gap=""):
    raw = getattr(row, "concept_results", None) or getattr(row, "grade_json", None) or []
    entries = raw.get("items", []) if isinstance(raw, dict) else raw
    ids = {str(item.get("concept_id")) for item in entries if isinstance(item, dict)}
    return next((c for c in concepts if c.name in gap or str(c.id) in ids), None)


def _hook(role, ident, title, prompt, evidence, concept=None, commitment=None, nudge=None):
    prompt, blocked = guard_generated_copy(prompt[:140], "")
    if blocked or not prompt:
        return None
    return {"hook_id": f"{'chk' if role == 'check' else 'exp'}:{ident}", "role": role,
            "badge": "1 分钟回想" if role == "check" else "关联延展", "title": title[:36],
            "prompt_question": prompt, "concept_id": concept.id if concept else None,
            "concept_name": concept.name if concept else None, "evidence_label": evidence,
            "expected_minutes": 1 if role == "check" else 2,
            "commitment_id": commitment, "nudge_id": nudge}


async def _hooks(db, uid, moment, primary, retest, *, material_ids, prefer_check=False):
    from app.services.study_brief_prep_service import load_valid_prepared_hooks, consumed_hook_ids
    if primary.get("conversation_id") and primary.get("goal_id") is None and material_ids == []:
        # Never refill an independent conversation with account-wide course prompts.
        return []
    prepared = await load_valid_prepared_hooks(db, uid, {"primary_focus": primary}, moment)
    selected = {h["role"]: h for h in prepared}
    if prefer_check:
        selected.pop("explore", None)
        if "check" in selected:
            return [selected["check"]]
    if "check" in selected and "explore" in selected:
        return [selected["check"], selected["explore"]]
    consumed = await consumed_hook_ids(db, uid, moment)
    def candidate_hook(*args, **kwargs):
        hook = _hook(*args, **kwargs)
        return hook if hook and hook["hook_id"] not in consumed else None
    concepts = list(await db.scalars(select(Concept).where(
        Concept.user_id == uid, Concept.review_status == "confirmed").order_by(Concept.id)))
    goal_id = primary.get("goal_id")
    evaluations_query = select(OutputEvaluation).where(
        OutputEvaluation.user_id == uid, OutputEvaluation.created_at >= moment - timedelta(days=7),
        OutputEvaluation.created_at <= moment)
    quizzes_query = select(ChapterQuizAttempt).where(
        ChapterQuizAttempt.user_id == uid, ChapterQuizAttempt.submitted_at >= moment - timedelta(days=7),
        ChapterQuizAttempt.submitted_at <= moment)
    if goal_id is not None:
        chapters = select(Chapter.id).where(Chapter.material_id.in_(material_ids))
        evaluations_query = evaluations_query.where(OutputEvaluation.task_id.in_(
            select(Task.id).where(Task.goal_id == goal_id)))
        quizzes_query = quizzes_query.where(ChapterQuizAttempt.chapter_id.in_(chapters))
    evaluations = list(await db.scalars(evaluations_query.order_by(
        OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc())))
    quizzes = list(await db.scalars(quizzes_query.order_by(ChapterQuizAttempt.submitted_at.desc())))
    check = selected.get("check")
    explore = selected.get("explore")
    # Nightly personal-note Socratic misconception probes surface first as gentle counterexample check-ins
    if not check:
        from app.services.note_diagnosis_service import list_active_note_probes

        note_probes = await list_active_note_probes(db, uid, limit=2, primary=primary, now=moment)
        for np in note_probes:
            evidence_lbl = f"对比《{(np.material_title or '')[:18]}》" if np.material_title else "昨日笔记复盘"
            hook = candidate_hook(
                "check",
                f"note_diag:{np.id}",
                f"关于笔记《{(np.note_title or '近期笔记')[:22]}》的小思考",
                np.socratic_probe or "",
                evidence_lbl,
            )
            if hook:
                hook["badge"] = "来自昨日笔记的思考"
                hook["note_id"] = int(np.note_id)
                hook["note_title"] = np.note_title
                hook["note_excerpt"] = np.note_excerpt
                hook["material_id"] = np.material_id
                hook["material_title"] = np.material_title
                hook["material_evidence"] = np.material_evidence
                hook["diagnosis_probe_id"] = int(np.id)
                check = hook
                break
    if not check and retest and primary["kind"] in P1_KINDS:
        evaluation = await db.scalar(select(OutputEvaluation).where(
            OutputEvaluation.user_id == uid, OutputEvaluation.id == retest.evaluation_id))
        gap = _gap(evaluation.gaps) if evaluation else ""
        if gap:
            concept = _row_concept(evaluation, concepts, gap)
            check = candidate_hook("check", f"retest:{retest.id}", gap, f"不看资料，你能用一句话解释「{gap[:70]}」吗？",
                          f"评估错因 · {gap[:48]}", concept, primary["commitment_id"])
    if not check:
        nudges = await db.scalars(select(CoachNudge).where(
            CoachNudge.user_id == uid, CoachNudge.channel == "silent_prep",
            CoachNudge.status.in_(("pending", "shown")),
            CoachNudge.created_at >= moment - timedelta(hours=48), CoachNudge.created_at <= moment,
            (CoachNudge.expires_at.is_(None) | (CoachNudge.expires_at > moment)))
            .order_by(CoachNudge.created_at.desc(), CoachNudge.id))
        for n in nudges:
            meta = (n.explainability or {}).get("proactive") or {}
            if goal_id is not None and meta.get("goal_id", (n.suggested_action or {}).get("goal_id")) != goal_id:
                continue
            if meta.get("candidate_kind") in {"review_debt", "plan_lag", "goal_near", "retest_ready"}:
                continue
            if not any(c.name in n.body or c.name in n.title for c in concepts):
                continue
            check = candidate_hook("check", f"nudge:{n.id}", n.title, n.body, f"离线备课 · {n.title[:40]}", nudge=n.id)
            if check:
                break
    if not check:
        for row in [*evaluations, *quizzes]:
            gap = _gap(getattr(row, "gaps", None) or (getattr(row, "grade_json", None) or {}).get("gaps"))
            concept = _row_concept(row, concepts, gap)
            if concept and gap:
                check = candidate_hook("check", f"{row.__tablename__}:{row.id}", concept.name,
                              f"关于「{concept.name}」，你能解释一下「{gap[:65]}」吗？",
                              f"评估错因 · {concept.name}", concept)
                if check:
                    break
    if not explore and not prefer_check and (goal_id is None or material_ids):
        active = await compute_active_focus(db, uid, moment, hours=48)
        by_id = {c.id: c for c in concepts}
        if goal_id is not None and active["concept_ids"]:
            linked = select(ConceptLink.concept_id).where(
                ConceptLink.user_id == uid, ConceptLink.concept_id.in_(active["concept_ids"]),
                or_((ConceptLink.target_type == "chapter") & ConceptLink.target_id.in_(chapters),
                    (ConceptLink.target_type == "material") & ConceptLink.target_id.in_(material_ids)))
            active["concept_ids"] = set(await db.scalars(linked))
        if active["concept_ids"]:
            edges = await db.scalars(select(ConceptEdge).where(
                ConceptEdge.user_id == uid, ConceptEdge.review_status == "confirmed",
                or_(ConceptEdge.from_concept_id.in_(active["concept_ids"]),
                    ConceptEdge.to_concept_id.in_(active["concept_ids"]))).order_by(ConceptEdge.id))
            for edge in edges:
                focus_cid, linked_cid = edge.from_concept_id, edge.to_concept_id
                if focus_cid not in active["concept_ids"]:
                    focus_cid, linked_cid = linked_cid, focus_cid
                left, right = by_id.get(focus_cid), by_id.get(linked_cid)
                if left and right and (not check or right.id != check["concept_id"]):
                    explore = candidate_hook("explore", f"edge:{edge.id}", f"{left.name}与{right.name}",
                                    f"你觉得「{left.name}」与「{right.name}」有什么有趣的联系？",
                                    f"概念关联 · {left.name}", right)
                    if explore:
                        break
    if not explore and not prefer_check:
        for row in [*evaluations, *quizzes]:
            stamp = getattr(row, "created_at", None) if isinstance(row, OutputEvaluation) else row.submitted_at
            if stamp < moment - timedelta(hours=48) or (row.score or 0) < (80 if isinstance(row, OutputEvaluation) else 85):
                continue
            if isinstance(row, OutputEvaluation) and not row.passed:
                continue
            concept = _row_concept(row, concepts)
            if concept and (not check or concept.id != check["concept_id"]):
                explore = candidate_hook("explore", f"{row.__tablename__}:{row.id}", concept.name,
                                f"如果把「{concept.name}」用在生活里，你会选哪个轻松的小场景？",
                                f"高分练习 · {concept.name}", concept)
                if explore:
                    break
    for hook in (check, explore):
        if hook and hook["hook_id"] not in consumed:
            selected.setdefault(hook["role"], hook)
    return [selected[role] for role in ("check", "explore") if role in selected and (role == "check" or not prefer_check)]


async def _sustained_conversation(db, uid, cid, moment):
    """A linked source or a return turn is stronger than one incidental lookup."""
    second_turn = select(ChatMessage.id).where(
        ChatMessage.conversation_id == ChatConversation.id, ChatMessage.role == "user",
        ChatMessage.status == "completed", ChatMessage.created_at.between(moment - timedelta(days=3), moment),
        or_(func.trim(ChatMessage.content) != "", ChatMessage.image_data.is_not(None)),
    ).offset(1).limit(1).exists()
    return await db.scalar(select(or_(ChatConversation.material_id.is_not(None),
        ChatConversation.chapter_id.is_not(None), second_turn)).where(
            ChatConversation.id == cid, ChatConversation.user_id == uid, ChatConversation.is_archived.is_(False)))


async def _retest_options(db, uid, goal_ids, task_id, day):
    """Batch-check readiness and live questions in O(1) queries before letting chat win (C10)."""
    later = aliased(OutcomeRetest)
    superseded = select(later.id).where(
        later.user_id == uid, later.goal_id == OutcomeRetest.goal_id, later.task_id == OutcomeRetest.task_id,
        later.status.in_(("passed", "failed", "skipped")),
        or_(later.created_at > OutcomeRetest.created_at,
            (later.created_at == OutcomeRetest.created_at) & (later.id > OutcomeRetest.id)),
    ).exists()
    query = (select(OutcomeRetest).join(Task, Task.id == OutcomeRetest.task_id)
        .join(Goal, Goal.id == Task.goal_id).join(OutputEvaluation, OutputEvaluation.id == OutcomeRetest.evaluation_id)
        .where(OutcomeRetest.user_id == uid, OutcomeRetest.goal_id == Goal.id, Goal.id.in_(goal_ids),
            Goal.user_id == uid, OutputEvaluation.user_id == uid, OutputEvaluation.task_id == Task.id,
            OutcomeRetest.status.in_(("failed", "scheduled", "needs_question")), ~superseded)
        .order_by(OutcomeRetest.created_at.desc(), OutcomeRetest.id.desc()))
    if task_id is not None:
        query = query.where(OutcomeRetest.task_id == task_id)
    rows = list((await db.scalars(query)).all())
    options = []
    pending_candidates: list[OutcomeRetest] = []
    for row in rows:
        if row.status == "failed":
            options.append((0, row, "review_failed_retest"))
        elif row.status in ("scheduled", "needs_question"):
            pending_candidates.append(row)
    readiness_map = await batch_retest_readiness(db, pending_candidates, today=day)
    ready_candidates = [
        row for row in pending_candidates
        if not readiness_map[row.id]["pending_remediation"] and readiness_map[row.id]["ready"]
    ]
    live_ids = await batch_live_retest_question_ids(db, ready_candidates)
    for row in pending_candidates:
        ready = readiness_map[row.id]
        if ready["pending_remediation"]:
            options.append((1, row, "complete_remediation"))
        elif ready["ready"] and row.id in live_ids:
            options.append((2, row, "take_retest"))
        elif ready["ready"]:
            options.append((3, row, "select_retest_question"))
    return options, readiness_map, pending_candidates


def _constraint(item):
    # Dates have already been checked in the instruction's original time zone.
    return DirectiveConstraint(
        directive_id=item["directive_id"], kind=item["kind"],
        target_kind=item.get("bound_kind") or item.get("target_kind"),
        target_id=item.get("bound_id") or item.get("target_id"),
        target_label=item.get("target_label"), version=item.get("version", 1),
    )


def _retest_candidate(row, kind, readiness, day):
    title, reason = {
        "review_failed_retest": ("回看复测错因", "上次独立复测仍有错。先核对证据、确认错因，再选择少量补学；不能直接标为已掌握。"),
        "complete_remediation": ("完成补学", "先补上这个知识点，再独立复测。"),
        "take_retest": ("开始复测", "换一道题，不看提示试试自己能否独立完成。"),
        "select_retest_question": ("选择复测题目", "这次复测还缺少可核验的题目，先核对题源。"),
    }[kind]
    label = title
    task_id = row.task_id
    meta = {"commitment_id": f"retest:{row.id}"}
    if kind == "complete_remediation":
        pending = [t for t in readiness["tasks"] if not t["completed"]]
        if pending:
            next_task = min(pending, key=lambda t: (t.get("planned_date") or "9999-12-31", t["id"]))
            task_id, title = next_task["id"], _label(next_task["title"])
            meta.update(remediation_for=row.task_id,
                        overdue=bool(next_task.get("planned_date") and next_task["planned_date"] < day.isoformat()))
    ref = row.source_ref or {}
    route = f"/roadmap?view=goal:{row.goal_id}"
    if ref.get("flow") == "first_party_outcome_v1":
        route = f"/practice/{row.task_id}?evaluation={row.evaluation_id}"
        if kind == "take_retest":
            route += f"&retest_id={row.id}"
    elif kind == "take_retest":
        route = f"/roadmap?goal_id={row.goal_id}&retest_id={row.id}"
    formal = kind == "take_retest"
    return ActionCandidate(
        action_id=f"retest:{row.id}", kind=kind, title=title, reason=reason, label=label, route=route,
        goal_id=row.goal_id, task_id=task_id, retest_id=row.id, priority_tier="P1", metadata=meta,
        is_formal_retest=formal, min_minutes=3 if formal else 1, estimated_minutes=3 if formal else 25,
        due_at=row.due_date.isoformat(), source_version=ref.get("revision"), evidence_label="能力承诺 · 复测",
    )


def _lesson_candidate(data, gid, *, minimum=1):
    kind = data["kind"]
    minutes = 1 if data.get("card_id") else 3 if kind in ("review_due", "repair_concept") else 25
    return ActionCandidate(
        action_id=data["route"], kind=kind, route=data["route"], goal_id=gid,
        title=data["title"], label=data["label"], reason=data["reason"],
        evidence_label=data["evidence_label"], min_minutes=minimum, estimated_minutes=minutes,
        is_due_review=kind in ("review_due", "repair_concept"), chapter_id=data.get("chapter_id"),
        concept_id=data.get("concept_id"), concept_name=data.get("concept_name"),
        material_id=data.get("material_id"), conversation_id=data.get("conversation_id"),
        metadata={k: data[k] for k in ("card_id", "review_id", "review_group") if k in data},
    )


def _task_candidate(task, day):
    overdue = bool(task.planned_date and task.planned_date < day)
    upcoming = task.status == "pending" and task.planned_date and task.planned_date > day
    title = _label(task.title)
    return ActionCandidate(
        action_id=f"task:{task.id}", kind="prepare_task" if upcoming else "continue_task",
        title=title, task_id=task.id, goal_id=task.goal_id, route=f"/practice/{task.id}",
        reason=f"{'从之前未完成的任务继续' if overdue else '继续当前任务'}「{title}」。",
        label="继续学习", evidence_label="学习任务", estimated_minutes=25,
        due_at=task.planned_date.isoformat() if task.planned_date else None,
        metadata={"overdue": overdue, "commitment_id": f"task:{task.id}"},
    )


def _handoff_candidate(checkpoint):
    card = checkpoint["handoff"]
    route = checkpoint["continue_route"]
    cid = int(route.rsplit("/", 1)[1]) if route.startswith("/conversations/") else None
    return ActionCandidate(
        action_id=checkpoint["scope_key"], kind="resume_handoff", priority_tier="P2",
        title=_label(card["next_lesson"]), reason=_label(card["next_step"]), label="继续学习",
        route=route, goal_id=checkpoint["goal_id"], conversation_id=cid, estimated_minutes=25,
        evidence_label=f"学习交接 · {checkpoint['study_date']}",
        metadata={"explain_first": bool(checkpoint.get('next_step_overridden') and re.search(
            r'(?:下次|下回|明天|下一次|下一轮|下节课|今天)(?:先|优先)(?:讲|解释|示范)', card['next_step']))},
        handoff_summary={"study_date": checkpoint["study_date"], "version": checkpoint["version"],
                         **{k: _label(card[k]) for k in ("stage", "next_lesson", "next_step")}},
    )


async def _reserved_material(db, uid, rows):
    """Private comparison data only. Never put question text/keys into the snapshot."""
    ids = {r.question_id for r in rows if r.question_id}
    from app.services.classroom_interleaving_service import reserved_question_content
    reserved = await reserved_question_content(db, uid, ids)
    if ids:
        linked = await db.scalars(select(ConceptLink.concept_id).where(
            ConceptLink.user_id == uid, ConceptLink.target_type == "question", ConceptLink.target_id.in_(ids)))
        reserved = replace(reserved, concepts=reserved.concepts.union(linked))
    return reserved


async def _review_or_repair(db, uid, review, gid, now, zone):
    """Redirect only the suggested action, keeping the original due opportunity available."""
    from app.services.classroom_interleaving_service import evaluate_concept_review_triage

    cid = review.get("concept_id")
    if not cid:
        return review
    for kind, key in (("goal", gid), ("material", review.get("material_id")), ("chapter", review.get("chapter_id"))):
        if not key:
            continue
        signal = await evaluate_concept_review_triage(db, uid, concept_id=cid, scope_key=f"{kind}:{key}",
                                                      now=now, tz_name=zone)
        if signal["triage"] != "repair":
            continue
        name = await db.scalar(select(Concept.name).where(Concept.id == cid, Concept.user_id == uid))
        if name:
            title = _label(name)
            prompt = f"请用一组对照例子帮我理解「{title}」的关键差别，然后回到原题。"
            return {"kind": "repair_concept", "title": f"重新理解「{title}」", "concept_id": cid,
                    "concept_name": title, "route": "/?" + urlencode({"ask": prompt}),
                    "label": "看对照例子", "reason": "先讲清容易混淆的地方，原卡仍留在复习队列。",
                    "evidence_label": "理解修复", "material_id": review.get("material_id")}
    return review


async def _safe_candidate(db, uid, candidate, reserved):
    prompts, concepts = reserved.protected, reserved.concepts
    if not prompts:
        return False
    texts = [candidate.title, candidate.reason]
    card_id = candidate.metadata.get("card_id")
    if card_id:
        card = await db.scalar(select(AnkiCard).where(
            AnkiCard.user_id == uid, AnkiCard.id == card_id, AnkiCard.retracted_at.is_(None)))
        if not card or card.concept_id in concepts or reserved.overlaps(card):
            return False
        texts.extend((card.front, card.back))
    elif candidate.is_due_review and candidate.metadata.get("review_id"):
        # A chapter recall schedule can be independent of the reserved exercise.
        from app.models.question import ReviewSchedule, WrongQuestion
        source = (await db.execute(select(Question, WrongQuestion.concept_id)
            .select_from(ReviewSchedule).join(WrongQuestion, WrongQuestion.id == ReviewSchedule.item_id)
            .join(Question, Question.id == WrongQuestion.question_id).where(
                ReviewSchedule.user_id == uid, ReviewSchedule.id == candidate.metadata["review_id"],
                ReviewSchedule.item_type == "question", WrongQuestion.user_id == uid, Question.user_id == uid))).first()
        if source:
            question, cid = source
            if cid in concepts or reserved.overlaps(question):
                return False
            texts.extend((question.content, question.answer))
    if candidate.handoff_summary:
        texts.extend(str(v) for v in candidate.handoff_summary.values())
    keys = {str(t).strip().casefold() for t in prompts}
    return not any(t and (t.strip().casefold() in keys or is_spoiler_leak(t, prompts)) for t in texts)


async def resolve_learning_focus(db: AsyncSession, user_id: int, *, goal_id: int | None = None,
                                 task_id: int | None = None, topic: str | None = None,
                                 conversation_id: int | None = None,
                                 now: datetime | None = None, action_only: bool = False, mcp: bool = False,
                                 explicit_minutes: int | None = None,
                                 skip_review_today: bool = False,
                                 excluded_action_ids: tuple[str, ...] | list[str] | None = None) -> dict[str, Any]:
    moment = to_db_utc(now) if now else utc_now_db()
    turn_intent = parse_turn_intent(
        topic,
        explicit_minutes=explicit_minutes,
        skip_review_today=skip_review_today,
        excluded_action_ids=tuple(excluded_action_ids or ()),
    )
    with db.no_autoflush:
        zone, _ = await resolve_analysis_time_zone(db, user_id)
        day = to_utc(moment).astimezone(ZoneInfo(zone)).date()
        goals = list(await db.scalars(select(Goal).where(Goal.user_id == user_id,
            Goal.status == "active").order_by(Goal.deadline.is_(None), Goal.deadline, Goal.id)))
        if goal_id is None and len(goals) > 1:
            active = await compute_active_focus(db, user_id, moment)
            goals.sort(key=lambda g: g.id not in active["goal_ids"])
        checkpoint = recent_cid = None
        position = None
        if goal_id is None and task_id is None:
            recent_goal, recent_cid = await resolve_handoff_scope(db, user_id, conversation_id=conversation_id)
            if conversation_id is not None and recent_goal:
                goal_id = recent_goal.id
            if recent_cid is not None:
                checkpoint = await current_handoff(db, user_id, conversation_id=recent_cid, now=moment)
                if checkpoint and fresh_handoff(checkpoint, day):
                    if recent_goal:
                        goals.sort(key=lambda g: g.id != recent_goal.id)
                else:
                    if checkpoint and not recent_goal and (conversation_id is not None or not goals):
                        position = await conversation_position(db, user_id, recent_cid, moment)
                    checkpoint = None
        task = None
        if task_id is not None:
            task = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == user_id, Task.id == task_id))
            if task is None or (goal_id is not None and task.goal_id != goal_id):
                raise LearningScopeNotFound
            goal_id = task.goal_id
        goal = next((g for g in goals if g.id == goal_id), None) if goal_id is not None else (goals[0] if goals else None)
        if goal_id is not None and goal is None:
            raise LearningScopeNotFound
        local_chat = conversation_id is not None and goal_id is None
        if local_chat:
            goal = None
        options = []
        pending = []
        readiness_map: dict[int, dict] = {}
        if goal:
            independent = checkpoint and checkpoint["goal_id"] is None
            scope = [g.id for g in goals] if independent else [goal.id]
            options, readiness_map, pending = await _retest_options(db, user_id, scope, task_id, day)
            if independent:
                blocking = {row.goal_id for _, row, kind in options if kind != "select_retest_question"}
                if blocking:
                    goal = next(g for g in goals if g.id in blocking)
                elif checkpoint["next_step_overridden"] or await _sustained_conversation(
                        db, user_id, recent_cid, moment):
                    goal = None
                if goal:
                    checkpoint = None
                options = [item for item in options if goal and item[1].goal_id == goal.id]
        gid = goal.id if goal else None
        pending = [row for row in pending if row.goal_id == gid]
        tasks = [task] if task else []
        if goal and not task:
            tasks = list(await db.scalars(select(Task).where(
                Task.goal_id == gid, Task.status.in_(("pending", "in_progress")))
                .order_by(Task.status != "in_progress", Task.planned_date.is_(None), Task.planned_date, Task.id)
                .limit(2 if excluded_action_ids else 1)))
            task = tasks[0] if tasks else None
        independent = local_chat or (checkpoint and checkpoint["goal_id"] is None)
        materials = await goal_material_ids(db, user_id, goal) if goal else [] if independent else None
        scope_key = f"goal:{gid}" if goal else (f"conversation:{recent_cid}" if recent_cid else None)
        active_directives = await get_active_directives(db, user_id, scope_key, day, now=moment) if scope_key else []
        directives = tuple(_constraint(item) for item in active_directives)
        paused_review = turn_intent.skip_review_today or any(
            d.kind == "avoid" and d.target_kind == "review" for d in directives)
        review, counts = await due_candidate(db, user_id, moment, materials)
        counts["due_retests"] = sum(kind == "take_retest" for _, _, kind in options)
        counts["total_due"] = sum(counts.values())

        from app.services.rolling_study_service import compute_lesson_budget, rolling_study_brief
        candidates = [_retest_candidate(row, kind, readiness_map.get(row.id), day) for _, row, kind in options]
        budget_task = task.id if task else None
        if candidates and not paused_review and not turn_intent.no_quiz:
            # Task specific time is reserved only for scheduled study, not a retest.
            budget_task = next((c.task_id for c in candidates if c.kind == "complete_remediation"), None)
        budget = await compute_lesson_budget(db, user_id, primary={
            "goal_id": gid, "task_id": budget_task,
        }, now=moment, preloaded_zone=zone)
        free = int(budget["free_minutes"])
        available = turn_intent.available_minutes
        window = min(free, available) if available is not None else free
        short = 0 < window < 3
        from app.services.study_session_service import evaluate_focus_protection
        focus = await evaluate_focus_protection(db, user_id, now=moment, conversation_id=conversation_id)
        protection = ProtectionState(is_protected=focus["protected"], reason=focus["reason"],
                                     active_conversation_id=focus["conversation_id"])
        # Load only observable alternatives on the hot, ready-retest path. Selection,
        # including rejection of a formal retest, always belongs to the kernel.
        needs_fallback = (not options or short or paused_review or turn_intent.no_quiz
                          or turn_intent.tired or bool(excluded_action_ids) or bool(directives) or focus["protected"])
        if goal and not checkpoint and task_id is None and needs_fallback:
            checkpoint = await current_handoff(db, user_id, goal_id=gid, now=moment)
        alternatives = []
        if checkpoint and fresh_handoff(checkpoint, day):
            alternatives.append(_handoff_candidate(checkpoint))
        if review and not task_id:
            if needs_fallback and not paused_review and not short:
                review = await _review_or_repair(db, user_id, review, gid, moment, zone)
            alternatives.append(_lesson_candidate(review, gid))
        for item in tasks:
            if item.status in ("pending", "in_progress"):
                if not options or item.planner_origin != "remediation":
                    alternatives.append(_task_candidate(item, day))
        if position is not None or (not task_id and not independent and needs_fallback and (
                not alternatives or short or excluded_action_ids or directives or paused_review or turn_intent.no_quiz)):
            chapter = None if local_chat else await chapter_candidate(
                db, user_id, materials, newer_than=position.activity_at if position else None)
            if chapter:
                entry = _lesson_candidate(chapter, gid)
                alternatives.append(replace(entry, metadata={**entry.metadata, "chapter_fallback": True}))
            elif position:
                alternatives.append(ActionCandidate(
                    action_id=f"conversation:{position.id}", kind="continue_chapter", conversation_id=position.id,
                    title=_label(position.title or position.chapter_title or "上次的学习对话"),
                    label="继续学习", reason="先回到上次的问题，从这里继续。", estimated_minutes=25,
                    evidence_label="上次学习位置", route=f"/conversations/{position.id}"))
                materials = []

        micro = []
        blocked_micro = False
        if short and counts["due_retests"]:
            due_id = next(row.id for _, row, kind in options if kind == "take_retest")
            blocked_micro = await is_icebreaker_opted_out(db, user_id, commitment_id=f"retest:{due_id}", now=moment)
        reserved = await _reserved_material(db, user_id, pending) if pending and needs_fallback else None
        for candidate in alternatives:
            if reserved and not await _safe_candidate(db, user_id, candidate, reserved):
                continue
            if short and counts["due_retests"]:
                if blocked_micro or candidate.kind in ("continue_task", "prepare_task", "next_roadmap_step") or (
                        candidate.is_due_review and not candidate.metadata.get("card_id")):
                    continue
                card = candidate.metadata.get("card_id")
                micro.append(replace(candidate, kind="micro_action", label="开始短练",
                    is_micro_safe=True, min_minutes=1, estimated_minutes=1 if card else 2,
                    due_at=day.isoformat() if card else None,
                    evidence_label="微行动 · 短卡回忆" if card else "微行动 · 断点回忆",
                    reason="只做这一步，正式复测保留到时间充足时。",
                    metadata={**candidate.metadata, "micro_prompt": candidate.reason, "deferred_retest_id": due_id}))
            else:
                candidates.append(candidate)
        scope = ScopeRef(user_id, scope_kind="task" if task_id else "goal" if gid else
                         "conversation" if independent else "account", goal_id=gid, task_id=task_id,
                         conversation_id=recent_cid if independent else None,
                         material_ids=tuple(materials) if materials is not None else None)
        snapshot = LearningWorldSnapshot(
            scope=scope, local_date=day.isoformat(), now_iso=to_utc_iso(moment), timezone=zone,
            budget_minutes=free, candidates=tuple(candidates), micro_candidates=tuple(micro), directives=directives,
            protection=protection, opt_out_micro=blocked_micro,
            review_reserve_minutes=0 if paused_review else min(max(0, free - 1), 15, counts["due_reviews"] * 3 + counts["due_anki"]),
            snapshot_version=_version("snapshot-", [counts, [(d.directive_id, d.version) for d in directives]]),
        )
        turn = TurnInput(intent=turn_intent)
        decision = decide_learning_action(snapshot, turn)
        selected = decision.primary
        task_kinds = {"prepare_task", "continue_task", "complete_remediation"}
        selected_task = selected.task_id if selected.kind in task_kinds else None
        if selected_task != budget_task and (selected_task or budget.get("_reserved_minutes") != 0):
            # A locked slot belongs only to its own task. Recheck capacity when
            # a handoff, a review or an explicit alternative replaces that task.
            budget = await compute_lesson_budget(db, user_id, primary={"goal_id": gid, "task_id": selected_task},
                                                 now=moment, preloaded_zone=zone)
            free = int(budget["free_minutes"])
            snapshot = replace(snapshot, budget_minutes=free,
                               review_reserve_minutes=min(snapshot.review_reserve_minutes, max(0, free - 1)))
        if selected_task and budget["task_remaining_minutes"]:
            snapshot = replace(snapshot, candidates=tuple(
                replace(c, estimated_minutes=min(c.estimated_minutes, budget["task_remaining_minutes"]))
                if c.task_id == selected_task and c.kind in task_kinds else c for c in snapshot.candidates))
        if selected_task != budget_task:
            decision = decide_learning_action(snapshot, turn)
            selected = decision.primary
        if selected.task_id and (not task or task.id != selected.task_id):
            task = next((t for t in tasks if t.id == selected.task_id), None)
            if not task:
                task = await db.scalar(select(Task).where(Task.goal_id == gid, Task.id == selected.task_id))
        # Load evidence for only the selected scope. The same pure decision supplies
        # the final lesson, version and receipt for every projection.
        teaching = adjustment = None
        if selected.kind not in ("take_retest", "pause", "micro_action", "answer_directly"):
            from app.services.adaptive_teaching_service import scoped_teaching_adjustment, teaching_move
            if goal:
                adjustment = await scoped_teaching_adjustment(db, user_id, gid, task.id if task else None,
                    pending_remediation=readiness_map.get(selected.retest_id, {}).get("pending_remediation", 0))
            teaching = await teaching_move(db, user_id, goal_id=gid, task_id=task.id if task else None,
                topic=topic, adjustment=adjustment, now=moment, conversation_id=conversation_id,
                material_id=selected.material_id or (goal.material_id if goal else None),
                chapter_id=selected.chapter_id, prior_turn_concept_id=selected.concept_id)
            if selected.kind == "repair_concept":
                teaching = {"move": "contrastive_examples", "concept_id": selected.concept_id, "questions": 1,
                            "reason": "repair", "evidence_tier": "L1"}
            elif (selected.concept_id and teaching.get("concept_id")
                    and teaching["concept_id"] != selected.concept_id):
                # The last recorded answer can be about a different chapter.
                # It cannot justify this card's teaching method or receipt.
                teaching = {"move": "active_recall", "concept_id": selected.concept_id, "questions": 1}
            evidence = EvidenceSummary(concept_id=teaching.get("concept_id"), basis_event_id=teaching.get("basis_event_id"),
                scoped_move=teaching["move"], scoped_tier=teaching.get("evidence_tier", "none"),
                scoped_questions=0 if paused_review else int(teaching["questions"]),
                l1_missing_facets=tuple(teaching.get("target_uncovered_facets") or ()))
            snapshot = replace(snapshot, default_evidence=evidence)
            decision = decide_learning_action(snapshot, turn)
        primary = project_primary_focus(decision)
        chosen = next((row for _, row, _ in options if row.id == primary["retest_id"]), None)
        if primary["kind"] == "take_retest" and (counts["due_reviews"] or counts["due_anki"]):
            from app.services.review_equivalence import retest_group
            group = await retest_group(db, user_id, chosen, moment, live_and_ready=True)
            if group:
                decision = replace(decision, primary=replace(decision.primary,
                    evidence_label=group["evidence_label"], metadata={**decision.primary.metadata, **group}))
                primary = project_primary_focus(decision)
        plan_input = {**primary, "counts": counts if not paused_review else {},
                      "include_goal_allocations": goal_id is None and task_id is None and conversation_id is None}
        if primary["kind"] in ("take_retest", "review_failed_retest", "select_retest_question"):
            plan_input["task_id"] = None
        brief = await rolling_study_brief(db, user_id, primary=plan_input, now=moment,
            available_minutes=available, preloaded_zone=zone, preloaded_budget=budget)
        if action_only:
            return {
                "primary_focus": primary, "counts": counts, "rolling_brief": brief,
                "lesson": decision.lesson.to_dict(), "_decision": decision,
                "active_directives": active_directives, "excluded_reasons": [x.to_dict() for x in decision.excluded_reasons],
                "_zone": zone, "_goal": goal, "_task": task,
                "_teaching": teaching, "_adjustment": adjustment, "_protected": focus["protected"],
                "_selected_retest": chosen,
                "_retest_readiness": readiness_map.get(primary["retest_id"]),
            }
        report = await build_proactive_calibration_report(db, user_id, days=30, now=moment)
        prefer_check = report["calibration"]["prefer_check_over_explore"] and primary["priority_tier"] == "P1"
        result = {"scope_status": "resolved" if goal else "no_active_goal",
            "goal_summary": _goal_view(goal) if goal else None, "goal_candidates": [_goal_view(g) for g in goals[:3]],
            "more_goals": len(goals) > 3, "due_reviews_count": counts["total_due"], "primary_focus": primary,
            "counts": counts, "rolling_brief": brief,
            "friction": await evaluate_commitment_friction(db, user_id, goal=goal, task=task,
                retest=chosen, primary=primary, moment=moment),
            "calibration_status": report["calibration"]["status"],
            "starter_hooks": [] if (paused_review or turn_intent.no_quiz or focus["protected"]
                                    or primary["kind"] in ("take_retest", "micro_action", "pause")) else
                await _hooks(db, user_id, moment, primary, chosen, material_ids=materials, prefer_check=prefer_check)}
        if mcp:
            brief_view = project_mcp_brief(decision, due_count=counts["total_due"], time_zone=zone)
            brief_view.update(starter_hooks=result["starter_hooks"], friction_state=result["friction"]["state"])
            return brief_view
        result["focus_version"] = _version("focus-", result)
        result["generated_at"] = to_utc_iso(moment)
        return result
