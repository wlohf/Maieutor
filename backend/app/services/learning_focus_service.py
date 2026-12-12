"""Single read-only, SQL-backed learning focus. Never consumes coaching evidence."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.coach import CoachNudge
from app.models.chat import ChatConversation, ChatMessage
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.chapter_quiz import ChapterQuizAttempt
from app.services.learning_session_context import LearningScopeNotFound, _goal_view, _version, _label
from app.services.learning_recommendation_service import compute_active_focus
from app.models.material import Chapter
from app.services.handoff_refinement import current_handoff
from app.services.learning_candidates import chapter_candidate, due_candidate, goal_material_ids
from app.services.learning_handoff_service import conversation_position, resolve_handoff_scope
from app.services.outcome_service import live_retest_question, retest_readiness
from app.services.coach_redline_service import guard_generated_copy
from app.services.learning_friction_service import evaluate_commitment_friction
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
    """Check actual readiness before letting an independent conversation win."""
    query = (select(OutcomeRetest).join(Task, Task.id == OutcomeRetest.task_id)
        .join(Goal, Goal.id == Task.goal_id).join(OutputEvaluation, OutputEvaluation.id == OutcomeRetest.evaluation_id)
        .where(OutcomeRetest.user_id == uid, OutcomeRetest.goal_id == Goal.id, Goal.id.in_(goal_ids),
            Goal.user_id == uid, OutputEvaluation.user_id == uid, OutputEvaluation.task_id == Task.id)
        .order_by(OutcomeRetest.created_at.desc(), OutcomeRetest.id.desc()))
    if task_id is not None:
        query = query.where(OutcomeRetest.task_id == task_id)
    options = []
    resolved_tasks = set()
    for row in await db.scalars(query):
        if row.task_id in resolved_tasks:
            continue
        if row.status in ("passed", "failed", "skipped"):
            resolved_tasks.add(row.task_id)
        if row.status == "failed":
            options.append((0, row, "review_failed_retest"))
        elif row.status in ("scheduled", "needs_question"):
            ready = await retest_readiness(db, row, today=day)
            if ready["pending_remediation"]:
                options.append((1, row, "complete_remediation"))
            elif ready["ready"] and await live_retest_question(db, row):
                options.append((2, row, "take_retest"))
            elif ready["ready"]:
                options.append((3, row, "select_retest_question"))
    return options


async def resolve_learning_focus(db: AsyncSession, user_id: int, *, goal_id: int | None = None,
                                 task_id: int | None = None, topic: str | None = None,
                                 conversation_id: int | None = None,
                                 now: datetime | None = None, action_only: bool = False) -> dict[str, Any]:
    moment = to_db_utc(now) if now else utc_now_db()
    with db.no_autoflush:
        zone, _ = await resolve_analysis_time_zone(db, user_id)
        day = to_utc(moment).astimezone(ZoneInfo(zone)).date()
        goals = list(await db.scalars(select(Goal).where(Goal.user_id == user_id,
            Goal.status == "active").order_by(Goal.deadline.is_(None), Goal.deadline, Goal.id)))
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
        if goal:
            independent = checkpoint and checkpoint["goal_id"] is None
            scope = [g.id for g in goals] if independent else [goal.id]
            options = await _retest_options(db, user_id, scope, task_id, day)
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
        if goal and not task:
            task = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == user_id, Task.goal_id == goal.id, Task.status.in_(("pending", "in_progress")))
                .order_by((Task.status != "in_progress"), Task.planned_date.is_(None), Task.planned_date, Task.id).limit(1))
        materials = await goal_material_ids(db, user_id, goal) if goal else None
        if local_chat or (checkpoint and checkpoint["goal_id"] is None):
            materials = []
        review, counts = await due_candidate(db, user_id, moment, materials)
        if goal and not checkpoint and task_id is None and not options:
            checkpoint = await current_handoff(db, user_id, goal_id=goal.id, now=moment)
        primary = {"kind": "choose_practice" if goal else "clarify_goal", "priority_tier": "P3",
            "title": _label(goal.title) if goal else "导入第一份想学的资料",
            "reason": "选择一个小练习开始" if goal else "上传教材，或直接向教练提问。",
            "label": "开始学习" if goal else "导入资料开始学",
            "route": f"/roadmap?view=goal:{goal.id}" if goal else "/materials", "goal_id": goal.id if goal else None,
            "task_id": None, "retest_id": None, "commitment_id": None, "evidence_label": "",
            "handoff_summary": None}
        chosen = None
        if goal:
            counts["due_retests"] = sum(kind == "take_retest" for _, _, kind in options)
            if options:
                _, chosen, kind = min(options, key=lambda x: (x[0], x[1].due_date, x[1].id))
                title = {"review_failed_retest": "回看复测错因", "complete_remediation": "完成补学",
                         "take_retest": "开始复测", "select_retest_question": "选择复测题目"}[kind]
                primary.update(kind=kind, priority_tier="P1", title=title, reason="先完成尚未兑现的能力承诺",
                    label=title, task_id=chosen.task_id, retest_id=chosen.id,
                    commitment_id=f"retest:{chosen.id}", evidence_label="能力承诺 · 复测")
                if kind == "review_failed_retest":
                    primary["reason"] = "上次独立复测仍有错。先核对证据、确认错因，再选择少量补学；不能直接标为已掌握。"
                if (chosen.source_ref or {}).get("flow") == "first_party_outcome_v1":
                    primary["route"] = f"/practice/{chosen.task_id}?evaluation={chosen.evaluation_id}"
                if kind == "complete_remediation":
                    pending = await db.scalar(select(Task).where(Task.goal_id == goal.id,
                        Task.parent_task_id == chosen.task_id, Task.planner_origin == "remediation",
                        Task.planning_idempotency_key.like(f"remediation:{chosen.evaluation_id}:%"),
                        (Task.status != "completed") | Task.completed_at.is_(None))
                        .order_by(Task.planned_date.asc().nullslast(), Task.id).limit(1))
                    if pending:
                        primary.update(task_id=pending.id, overdue=bool(pending.planned_date and pending.planned_date < day),
                                       title=_label(pending.title), reason="先补上这个知识点，再独立复测。")
                if kind == "take_retest":
                    from app.services.review_equivalence import retest_group
                    primary.update(await retest_group(db, user_id, chosen, moment))
                    primary["route"] = (primary["route"] + f"&retest_id={chosen.id}"
                        if (chosen.source_ref or {}).get("flow") == "first_party_outcome_v1"
                        else f"/roadmap?goal_id={goal.id}&retest_id={chosen.id}")
                    primary.update(reason="换一道题，不看提示试试自己能否独立完成。", estimated_minutes=3)
                elif kind == "select_retest_question":
                    primary.update(reason="这次复测还缺少可核验的题目，先核对题源。")
        if not chosen:
            if checkpoint and fresh_handoff(checkpoint, day):
                card = checkpoint["handoff"]
                primary.update(kind="resume_handoff", priority_tier="P2", title=_label(card["next_lesson"]),
                    reason=_label(card["next_step"]), label="继续学习", route=checkpoint["continue_route"],
                    evidence_label=f"学习交接 · {checkpoint['study_date']}",
                    handoff_summary={"study_date": checkpoint["study_date"], "version": checkpoint["version"],
                        **{k: _label(card[k]) for k in ("stage", "next_lesson", "next_step")}})
                if not goal:
                    primary["conversation_id"] = int(checkpoint["scope_key"].split(":")[1])
                elif checkpoint["continue_route"].startswith("/conversations/"):
                    primary["conversation_id"] = int(checkpoint["continue_route"].split("/")[-1])
            elif position is not None and (local_chat or not review):
                newer = None if local_chat else await chapter_candidate(
                    db, user_id, materials, newer_than=position.activity_at)
                if newer:
                    primary.update(newer)
                else:
                    primary.update(kind="continue_chapter", conversation_id=position.id,
                        title=_label(position.title or position.chapter_title or "上次的学习对话"),
                        label="继续学习", reason="先回到上次的问题，从这里继续。",
                        evidence_label="上次学习位置", route=f"/conversations/{position.id}")
                    materials = []
            elif local_chat:
                primary.update(kind="answer_question", title="继续当前对话", reason="从当前问题接着聊。",
                               label="继续对话", conversation_id=conversation_id,
                               route=f"/conversations/{conversation_id}")
            elif task and task.status in ("pending", "in_progress") and (
                    task.status == "in_progress" or task.planned_date is None or task.planned_date <= day):
                overdue = bool(task.planned_date and task.planned_date < day)
                primary.update(kind="continue_task", title=_label(task.title), task_id=task.id,
                    commitment_id=f"task:{task.id}", overdue=overdue, label="继续学习",
                    reason=f"{'从之前未完成的任务继续' if overdue else '继续当前任务'}「{_label(task.title)}」。",
                    evidence_label="学习任务", route=f"/practice/{task.id}")
            elif review and not task_id:
                primary.update(review)
            elif task and task.status == "pending":
                primary.update(kind="prepare_task", title=_label(task.title), task_id=task.id, commitment_id=f"task:{task.id}")
            elif not task_id:
                chapter = await chapter_candidate(db, user_id, materials)
                if chapter:
                    primary.update(chapter)
        counts["total_due"] = sum(counts.values())
        primary["action_id"] = _version("action-", [primary["kind"], primary["goal_id"], primary["route"],
            primary["task_id"], primary["retest_id"], (primary["handoff_summary"] or {}).get("version")])
        from app.services.rolling_study_service import explicit_available_minutes, rolling_study_brief
        brief = await rolling_study_brief(db, user_id, primary={**primary, "counts": counts}, now=moment,
                                          available_minutes=explicit_available_minutes(topic))
        primary["estimated_minutes"] = brief["estimated_minutes"]
        if brief["deferred"]:
            primary.update(reason=brief["focus"], label="有空再继续")
        elif primary["kind"] == "review_due" and not primary.get("card_id") and brief["estimated_minutes"] != 3:
            primary["label"] = "复习这一项"
        if action_only:
            return {"primary_focus": primary, "counts": counts, "rolling_brief": brief}
        report = await build_proactive_calibration_report(db, user_id, days=30, now=moment)
        prefer_check = report["calibration"]["prefer_check_over_explore"] and primary["priority_tier"] == "P1"
        result = {"scope_status": "resolved" if goal else "no_active_goal",
            "goal_summary": _goal_view(goal) if goal else None, "goal_candidates": [_goal_view(g) for g in goals[:3]],
            "more_goals": len(goals) > 3, "due_reviews_count": counts["total_due"], "primary_focus": primary,
            "counts": counts, "rolling_brief": brief,
            "friction": await evaluate_commitment_friction(db, user_id, goal=goal, task=task,
                retest=chosen, primary=primary, moment=moment),
            "calibration_status": report["calibration"]["status"],
            "starter_hooks": await _hooks(db, user_id, moment, primary, chosen,
                                          material_ids=materials, prefer_check=prefer_check)}
        result["focus_version"] = _version("focus-", result)
        result["generated_at"] = to_utc_iso(moment)
        return result
