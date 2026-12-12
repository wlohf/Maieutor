"""Evidence-backed overnight journal, independent of the older idle consolidation.

The no-model path never creates user memories or calls an external provider.
The unique per-user/day row is the database-level idempotency boundary.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coach import CoachPreference
from app.models.coach_sleep import CoachJournalEntry, MemorySleepRun
from app.models.progress import OutputEvaluation
from app.models.chapter_quiz import ChapterQuizAttempt
from app.models.question import ReviewSchedule
from app.models.pomodoro import Pomodoro
from app.models.memory import ConversationSummary, ChatMemoryEvent
from app.models.chat import ChatConversation, ChatMessage
from app.models.goal import Goal, Task
from app.models.user import User
from app.services.coach_time_service import normalize_coach_time_zone
from app.services.memory_consolidation_service import is_idle
from app.utils.utc import to_db_utc, utc_now_db


def utc_bounds(day: date, zone_name: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(normalize_coach_time_zone(zone_name))
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return to_db_utc(start), to_db_utc(end)


def eligible_day(now: datetime, time_zone: str, *, day_completed: bool, last_day_ran: bool = False) -> date | None:
    """Local-day decisions never use UTC calendar dates as proxies (DST safe)."""
    local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(normalize_coach_time_zone(time_zone))) if now.tzinfo is None else now.astimezone(ZoneInfo(time_zone))
    if local.hour < 12 and not last_day_ran:
        return local.date() - timedelta(days=1)
    if local.hour >= 22 or (day_completed and local.hour >= 20):
        return local.date()
    return None


def _fact(source: str, row_id: object, text: object, *, label: str = "") -> dict | None:
    value = str(text or "").strip()
    if not value:
        return None
    # Reference identifies the recorded version even if a source row is subsequently edited.
    value = value[:1200]
    return {"source": f"{source}:{row_id}", "version": hashlib.sha256(value.encode()).hexdigest(),
            "quote": value, "label": label or source}


async def replay_evidence(db: AsyncSession, user_id: int, day: date, time_zone: str) -> list[dict]:
    start, end = utc_bounds(day, time_zone)
    evidence: list[dict] = []
    specs = (
        (OutputEvaluation, OutputEvaluation.created_at, lambda r: f"评估得分 {r.score}；结果 {r.verdict or ''}；改进点 {r.gaps or ''}", "assessment", "评估"),
        (ChapterQuizAttempt, ChapterQuizAttempt.submitted_at, lambda r: "已完成章节小测", "chapter_quiz", "章节小测"),
        (ReviewSchedule, ReviewSchedule.completed_at, lambda r: f"已完成复习计划 {r.id}", "review", "复习"),
        (Pomodoro, Pomodoro.ended_at, lambda r: f"完成专注 {r.duration} 分钟；任务 {r.task_name or ''}；备注 {r.note or ''}", "pomodoro", "专注"),
        (ConversationSummary, ConversationSummary.updated_at, lambda r: r.summary, "conversation_summary", "对话摘要"),
    )
    for model, column, render, source, label in specs:
        query = select(model).where(model.user_id == user_id, column >= start, column < end)
        # An interrupted focus session or skipped review is NOT evidence of
        # completed learning. Do not synthesize a success from an end timestamp.
        if model is Pomodoro:
            query = query.where(Pomodoro.completed.is_(True))
        elif model is ChapterQuizAttempt:
            query = query.where(ChapterQuizAttempt.status == "completed")
        elif model is ReviewSchedule:
            # A completed review returns to pending with its new due date.
            query = query.where(ReviewSchedule.status.in_(("completed", "pending")))
        rows = (await db.scalars(query.order_by(column.desc()).limit(40))).all()
        for row in rows:
            if model is OutputEvaluation and row.grounding != "answer_key":
                value = _fact("assessment_activity", row.id, "已提交学习评估", label=label)
            else:
                value = _fact(source, row.id, render(row), label=label)
            if value:
                evidence.append(value)
    # Chat messages do not themselves have user_id: always join a verified owner.
    messages = (await db.scalars(select(ChatMessage).join(ChatConversation,
        ChatMessage.conversation_id == ChatConversation.id).where(
        ChatConversation.user_id == user_id, ChatMessage.role == "user",
        ChatMessage.created_at >= start, ChatMessage.created_at < end)
        .order_by(ChatMessage.created_at.desc()).limit(40))).all()
    for row in messages:
        value = _fact("chat_message", row.id, (row.content or "")[:300], label="用户原话")
        if value:
            evidence.append(value)
    hints = (await db.scalars(select(ChatMemoryEvent).where(
        ChatMemoryEvent.user_id == user_id, ChatMemoryEvent.created_at >= start,
        ChatMemoryEvent.created_at < end).order_by(ChatMemoryEvent.created_at.desc()).limit(30))).all()
    for hint in hints:
        value = _fact("chat_memory_event", hint.id,
                      f"对话提示记忆 {hint.memory_id}，动作 {hint.action}", label="记忆提示")
        if value:
            evidence.append(value)
    # Never include tool calls, system instructions or assistant streaming internals.
    return evidence[:120]


def template_journal(evidence: list[dict]) -> str:
    if not evidence:
        return ""
    labels = [item["label"] for item in evidence]
    details = []
    for label in ("评估", "章节小测", "复习", "专注"):
        n = labels.count(label)
        if n:
            details.append(f"{label}{n}条")
    if details:
        return ("今天记录了" + "、".join(details) + "。明天可以结合这些记录继续学习。")[:120]
    return "今天留下了学习或对话记录。可以回顾其中的重要内容，再决定明天学什么。"


async def create_template_sleep(db: AsyncSession, user_id: int, day: date, time_zone: str,
                                *, now: datetime | None = None) -> str:
    """Caller controls transaction. Concurrent insert relies on unique constraint.

    No model calls or new memories; a no-evidence day produces a skipped receipt.
    """
    if await db.scalar(select(MemorySleepRun.id).where(
            MemorySleepRun.user_id == user_id, MemorySleepRun.local_date == day)):
        return "already_exists"
    evidence = await replay_evidence(db, user_id, day, time_zone)
    fingerprint = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    stamp = now or utc_now_db()
    run = MemorySleepRun(user_id=user_id, local_date=day, status="skipped" if not evidence else "done",
                         mode="template", input_fingerprint=fingerprint, created_memory_ids=[],
                         staged_memory_ids=[], suppressed_fingerprints=[], dropped_sensitive_count=0,
                         started_at=stamp, finished_at=stamp)
    # SAVEPOINT protects a pre-existing caller transaction on duplicate race.
    try:
        async with db.begin_nested():
            db.add(run)
            await db.flush()
    except IntegrityError:
        return "already_exists"
    if evidence:
        db.add(CoachJournalEntry(user_id=user_id, local_date=day, body=template_journal(evidence),
                                 evidence_refs=[{k: e[k] for k in ("source", "version", "label")}
                                                for e in evidence[:12]], mode="template", sleep_run_id=run.id))
        await db.flush()
    return run.status


async def run_sleep_cycle(factory, *, now: datetime | None = None, limit: int = 2,
                          after_user_id: int = 0) -> dict:
    """Bounded round-robin polling, no model call with an open DB transaction."""
    from app.services.coach_sleep_model import process_sleep_day
    now = now or utc_now_db()
    counts = {"done": 0, "skipped": 0, "already_exists": 0, "disabled": 0}
    counts["recovered"] = await recover_stale_sleep_runs(factory, now=now)
    due = []
    cursor = 0
    async with factory() as db:
        query = (select(CoachPreference).join(User, User.id == CoachPreference.user_id)
                 .where(CoachPreference.sleep_consolidation_enabled.is_(True), User.is_active.is_(True))
                 .order_by(CoachPreference.user_id).limit(max(1, min(limit, 20))))
        users = (await db.scalars(query.where(CoachPreference.user_id > after_user_id))).all()
        if not users and after_user_id:
            users = (await db.scalars(query)).all()
        cursor = int(users[-1].user_id) if users else 0
        for pref in users:
            zone = normalize_coach_time_zone(pref.time_zone)
            local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)) if now.tzinfo is None else now.astimezone(ZoneInfo(zone))
            yesterday = local.date() - timedelta(days=1)
            prior = await db.scalar(select(MemorySleepRun.id).where(
                MemorySleepRun.user_id == pref.user_id, MemorySleepRun.local_date == yesterday))
            # A display acknowledgement is not task completion; always check
            # actual goal-owned tasks so an undone task prevents early replay.
            total, done = (await db.execute(select(
                func.count(Task.id), func.count(Task.id).filter(Task.status == "completed")
            ).join(Goal, Goal.id == Task.goal_id).where(
                Goal.user_id == pref.user_id, Task.planned_date == local.date()
            ))).one()
            day_completed = bool(total and total == done)
            target = eligible_day(now, zone, day_completed=day_completed, last_day_ran=bool(prior))
            if target is not None and await is_idle(db, pref.user_id, now=now):
                due.append((int(pref.user_id), target, zone))
    # All provider requests happen after the read-only scheduling session closes.
    for user_id, day, zone in due:
        outcome = await process_sleep_day(factory, user_id, day, zone, now=now)
        counts[outcome] += 1
    return {**counts, "cursor": cursor}


def journal_dict(row: CoachJournalEntry) -> dict:
    return {"id": row.id, "local_date": row.local_date.isoformat(), "body": row.body,
            "mode": row.mode, "evidence_refs": row.evidence_refs or [],
            "remembered": [], "pending_count": 0, "created_at": row.created_at.isoformat() if row.created_at else None}


async def journal_response(db: AsyncSession, row: CoachJournalEntry, owner_id: int) -> dict:
    """Filter remembered/staged chips against current user-owned memory status."""
    from app.models.memory import UserMemory
    data = journal_dict(row)
    if not row.sleep_run_id:
        return data
    run = await db.scalar(select(MemorySleepRun).where(
        MemorySleepRun.id == row.sleep_run_id, MemorySleepRun.user_id == owner_id))
    if run is None:
        return data
    ids = list(dict.fromkeys((run.created_memory_ids or []) + (run.staged_memory_ids or [])))
    if not ids:
        return data
    memories = (await db.scalars(select(UserMemory).where(
        UserMemory.user_id == owner_id, UserMemory.id.in_(ids)))).all()
    by_id = {mem.id: mem for mem in memories}
    for memory_id in run.created_memory_ids or []:
        mem = by_id.get(memory_id)
        if mem is not None and mem.status == "active" and mem.review_status == "confirmed":
            data["remembered"].append({"id": mem.id, "value": mem.memory_value,
                "evidence": mem.evidence})
    data["pending_count"] = sum(
        bool(mem is not None and mem.review_status == "staged")
        for mem in (by_id.get(i) for i in (run.staged_memory_ids or []))
    )
    return data


async def recover_stale_sleep_runs(factory, *, now: datetime | None = None,
                                   limit: int = 12, grace_seconds: int = 180) -> int:
    """Close an interrupted model attempt using evidence-only templates.

    The original model reservation remains counted as a failed call. Never
    issue a second provider request for the same user/day after a crash.
    """
    from app.models.agent import AgentJob
    from app.services.agent_budget_service import settle_understanding_call
    from app.utils.mutation_lock import lock_user_mutation
    now = now or utc_now_db()
    cutoff = now - timedelta(seconds=max(120, grace_seconds))
    count = 0
    async with factory() as db:
        rows = (await db.scalars(select(MemorySleepRun).where(
            MemorySleepRun.status == "running", MemorySleepRun.started_at <= cutoff)
            .order_by(MemorySleepRun.started_at, MemorySleepRun.id).limit(max(1, min(limit, 50))))).all()
        ids = [(int(row.id), int(row.user_id)) for row in rows]
    for run_id, owner in ids:
        async with factory() as db:
            await lock_user_mutation(db, owner)
            run = await db.scalar(select(MemorySleepRun).where(
                MemorySleepRun.id == run_id, MemorySleepRun.user_id == owner,
                MemorySleepRun.status == "running").with_for_update())
            if run is None or run.started_at > cutoff:
                continue
            pref = await db.get(CoachPreference, owner)
            zone = normalize_coach_time_zone(pref.time_zone if pref else "UTC")
            evidence = await replay_evidence(db, owner, run.local_date, zone)
            already = await db.scalar(select(CoachJournalEntry.id).where(
                CoachJournalEntry.user_id == owner, CoachJournalEntry.local_date == run.local_date))
            if evidence and already is None and (pref is None or pref.sleep_consolidation_enabled):
                db.add(CoachJournalEntry(user_id=owner, local_date=run.local_date,
                    body=template_journal(evidence), mode="template", sleep_run_id=run.id,
                    evidence_refs=[{k:e[k] for k in ("source", "version", "label")}
                                   for e in evidence[:12]]))
                run.status = "done"
            else:
                run.status = "skipped"
            run.mode = "template"
            run.error_summary = "model_call_interrupted"
            run.finished_at = now
            job = await db.scalar(select(AgentJob).where(
                AgentJob.user_id == owner,
                AgentJob.run_key == f"sleep:{owner}:{run.local_date}",
                AgentJob.scenario == "memory_sleep_v1"))
            if job is not None and job.status == "running":
                if (job.checkpoint or {}).get("calls"):
                    await settle_understanding_call(db, job, 0, {}, False)
                job.status = "failed"
                job.finished_at = now
            await db.commit()
            count += 1
    return count
