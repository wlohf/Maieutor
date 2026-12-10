"""Single read-only, SQL-backed learning focus. Never consumes coaching evidence."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal, Task
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.coach import CoachNudge
from app.models.concept import Concept, ConceptEdge
from app.models.chapter_quiz import ChapterQuizAttempt
from app.services.learning_session_context import LearningScopeNotFound, _goal_view, _version, _label
from app.services.learning_recommendation_service import compute_active_focus
from app.services.learning_snapshot_service import count_due_reviews
from app.services.learning_handoff_service import read_handoff
from app.services.outcome_service import retest_readiness
from app.services.coach_redline_service import guard_generated_copy
from app.services.learning_friction_service import evaluate_commitment_friction
from app.services.coach_learning_service import build_proactive_calibration_report
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

P1_KINDS = {"review_failed_retest", "complete_remediation", "take_retest", "select_retest_question"}


def fresh_handoff(saved, day):
    try:
        return -1 <= (day - date.fromisoformat(saved["study_date"])).days <= 3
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


async def _hooks(db, uid, moment, primary, retest, *, prefer_check=False):
    from app.services.study_brief_prep_service import load_valid_prepared_hooks, consumed_hook_ids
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
    evaluations = list(await db.scalars(select(OutputEvaluation).where(
        OutputEvaluation.user_id == uid, OutputEvaluation.created_at >= moment - timedelta(days=7),
        OutputEvaluation.created_at <= moment).order_by(OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc())))
    quizzes = list(await db.scalars(select(ChapterQuizAttempt).where(
        ChapterQuizAttempt.user_id == uid, ChapterQuizAttempt.submitted_at >= moment - timedelta(days=7),
        ChapterQuizAttempt.submitted_at <= moment).order_by(ChapterQuizAttempt.submitted_at.desc())))
    check = selected.get("check")
    explore = selected.get("explore")
    # Nightly personal-note Socratic misconception probes surface first as gentle counterexample check-ins
    if not check:
        from app.services.note_diagnosis_service import list_active_note_probes

        note_probes = await list_active_note_probes(db, uid, limit=2)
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
    if not explore and not prefer_check:
        active = await compute_active_focus(db, uid, moment, hours=48)
        by_id = {c.id: c for c in concepts}
        if active["concept_ids"]:
            from sqlalchemy import or_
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


async def resolve_learning_focus(db: AsyncSession, user_id: int, *, goal_id: int | None = None,
                                 task_id: int | None = None, topic: str | None = None,
                                 now: datetime | None = None) -> dict[str, Any]:
    moment = to_db_utc(now) if now else utc_now_db()
    with db.no_autoflush:
        zone, _ = await resolve_analysis_time_zone(db, user_id)
        day = to_utc(moment).astimezone(ZoneInfo(zone)).date()
        goals = list(await db.scalars(select(Goal).where(Goal.user_id == user_id,
            Goal.status == "active").order_by(Goal.deadline.is_(None), Goal.deadline, Goal.id)))
        active = await compute_active_focus(db, user_id, moment)
        goals.sort(key=lambda g: g.id not in active["goal_ids"])
        task = None
        if task_id is not None:
            task = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == user_id, Task.id == task_id))
            if task is None or (goal_id is not None and task.goal_id != goal_id):
                raise LearningScopeNotFound
            goal_id = task.goal_id
        goal = await db.scalar(select(Goal).where(Goal.user_id == user_id, Goal.id == goal_id)) if goal_id is not None else (goals[0] if goals else None)
        if goal_id is not None and goal is None:
            raise LearningScopeNotFound
        if goal and not task:
            task = await db.scalar(select(Task).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == user_id, Task.goal_id == goal.id, Task.status.in_(("pending", "in_progress")))
                .order_by((Task.status != "in_progress"), Task.planned_date.is_(None), Task.planned_date, Task.id).limit(1))
        due = await count_due_reviews(db, user_id, moment)
        primary = {"kind": "choose_practice" if goal else "clarify_goal", "priority_tier": "P3",
            "title": _label(goal.title) if goal else "明确学习目标", "reason": "选择一个小练习开始", "label": "开始学习",
            "route": f"/roadmap?view=goal:{goal.id}" if goal else "/goals", "goal_id": goal.id if goal else None,
            "task_id": None, "retest_id": None, "commitment_id": None, "evidence_label": "",
            "handoff_summary": None}
        chosen = None
        if goal:
            rows = await db.scalars(select(OutcomeRetest).join(Task, Task.id == OutcomeRetest.task_id)
                .join(Goal, Goal.id == Task.goal_id).join(OutputEvaluation, OutputEvaluation.id == OutcomeRetest.evaluation_id)
                .where(OutcomeRetest.user_id == user_id, OutcomeRetest.goal_id == goal.id,
                    Goal.user_id == user_id, Goal.id == goal.id, OutputEvaluation.user_id == user_id,
                    OutputEvaluation.task_id == Task.id,
                    *([OutcomeRetest.task_id == task_id] if task_id is not None else []))
                .order_by(OutcomeRetest.created_at.desc(), OutcomeRetest.id.desc()))
            options = []
            for row in rows:
                if row.status == "failed":
                    options.append((0, row, "review_failed_retest"))
                elif row.status in ("scheduled", "needs_question"):
                    ready = await retest_readiness(db, row, today=day)
                    if ready["pending_remediation"]:
                        options.append((1, row, "complete_remediation"))
                    elif ready["ready"]:
                        options.append((2, row, "select_retest_question" if row.status == "needs_question" else "take_retest"))
            if options:
                _, chosen, kind = min(options, key=lambda x: x[0])
                title = {"review_failed_retest": "回看复测错因", "complete_remediation": "完成补学",
                         "take_retest": "开始复测", "select_retest_question": "选择复测题目"}[kind]
                primary.update(kind=kind, priority_tier="P1", title=title, reason="先完成尚未兑现的能力承诺",
                    label=title, task_id=chosen.task_id, retest_id=chosen.id,
                    commitment_id=f"retest:{chosen.id}", evidence_label="能力承诺 · 复测")
                if kind == "review_failed_retest":
                    primary["reason"] = "上次独立复测仍有错。先核对证据、确认错因，再选择少量补学；不能直接标为已掌握。"
                if (chosen.source_ref or {}).get("flow") == "first_party_outcome_v1":
                    primary["route"] = f"/practice/{chosen.task_id}?evaluation={chosen.evaluation_id}"
            else:
                saved = (await read_handoff(db, user_id, goal.id))["handoff"]
                if saved and fresh_handoff(saved, day):
                    lesson = _label(saved.get("next_lesson")) if saved.get("next_lesson") else "接着上次继续"
                    primary.update(kind="resume_handoff", priority_tier="P2", title=lesson,
                        reason=f"延续上次学习断点（{saved.get('stage') or saved.get('study_date') or '近期交接'}）",
                        label="继续学习", evidence_label=f"学习交接 · {saved.get('study_date') or ''}".strip(" ·"),
                        handoff_summary={k: saved.get(k) for k in ("stage", "next_lesson", "next_step", "study_date", "version")})
                elif task and (task.status == "in_progress" or task.planned_date is None or task.planned_date <= day):
                    overdue = bool(task.planned_date and task.planned_date < day)
                    primary.update(kind="continue_task", title=_label(task.title), task_id=task.id,
                        commitment_id=f"task:{task.id}", overdue=overdue, label="继续学习",
                        reason=f"{'从之前未完成的任务继续' if overdue else '继续当前任务'}「{_label(task.title)}」。",
                        evidence_label="学习任务")
                elif due:
                    primary.update(kind="review_due", title="到期复习", route="/review", evidence_label="复习计划")
                elif task:
                    primary.update(kind="prepare_task", title=_label(task.title), task_id=task.id, commitment_id=f"task:{task.id}")
        report = await build_proactive_calibration_report(db, user_id, days=30, now=moment)
        prefer_check = report["calibration"]["prefer_check_over_explore"] and primary["priority_tier"] == "P1"
        result = {"scope_status": "resolved" if goal else "no_active_goal",
            "goal_summary": _goal_view(goal) if goal else None, "goal_candidates": [_goal_view(g) for g in goals[:3]],
            "more_goals": len(goals) > 3, "due_reviews_count": due, "primary_focus": primary,
            "friction": await evaluate_commitment_friction(db, user_id, goal=goal, task=task,
                retest=chosen, primary=primary, moment=moment),
            "calibration_status": report["calibration"]["status"],
            "starter_hooks": await _hooks(db, user_id, moment, primary, chosen, prefer_check=prefer_check)}
        result["focus_version"] = _version("focus-", result)
        result["generated_at"] = to_utc_iso(moment)
        return result
