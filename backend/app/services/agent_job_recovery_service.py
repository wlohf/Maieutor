"""Recover interrupted AgentKernel runs without racing a live owner."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update, delete, exists, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.base import new_job_id
from app.config import settings
from app.models.agent import AgentExecutionLog, AgentJob
from app.models.chat import ChatMessage, ChatTurn
from app.utils.error_safety import safe_exception_summary
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db
from app.services.worker_cleanup import stop_worker_tasks

logger = logging.getLogger(__name__)
STALE_STREAM_SECONDS = 900
DISTILLATION_QUEUE_AGENTS = ("chapter_distill", "exam_distill", "learner_dna_distill")
DISTILLATION_QUEUE_TASKS = (
    "distill",
    "distill_chapter",
    "distill_book",
    "distill_document",
    "distill_folder",
    "distill_exam",
    "distill_learner_dna",
)


def distillation_lease_seconds() -> int:
    """Return lease TTL for silent distillation jobs (max timeout + 120s buffer)."""
    return (
        max(
            int(getattr(settings, "SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS", 420)),
            int(getattr(settings, "SILENT_DISTILLATION_TIMEOUT_SECONDS", 120)),
            120,
        )
        + 120
    )


async def recover_stale_distillation_jobs(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    stale_fallback_seconds: int | None = None,
) -> int:
    """Re-queue stale running distillation jobs whose lease expired or legacy NULL-lease jobs past fallback.

    Only touches queue tasks in ``DISTILLATION_QUEUE_TASKS`` (never ``*_run`` audit rows).
    Caller commits.
    """
    recovered_at = to_db_utc(now) if now is not None else utc_now_db()
    fallback_secs = (
        int(stale_fallback_seconds)
        if stale_fallback_seconds is not None
        else distillation_lease_seconds()
    )
    fallback_cutoff = recovered_at - timedelta(seconds=fallback_secs)
    result = await db.execute(
        update(AgentJob)
        .where(
            AgentJob.agent.in_(DISTILLATION_QUEUE_AGENTS),
            AgentJob.task.in_(DISTILLATION_QUEUE_TASKS),
            AgentJob.status == "running",
            or_(
                and_(
                    AgentJob.lease_expires_at.is_not(None),
                    AgentJob.lease_expires_at <= recovered_at,
                ),
                and_(
                    AgentJob.lease_expires_at.is_(None),
                    func.coalesce(AgentJob.started_at, AgentJob.created_at) <= fallback_cutoff,
                ),
            ),
        )
        .values(
            status="pending",
            started_at=None,
            finished_at=None,
            lease_owner=None,
            lease_expires_at=None,
            scheduled_for=recovered_at,
            updated_at=recovered_at,
        )
        .execution_options(synchronize_session=False)
    )
    rowcount = int(result.rowcount or 0)
    if rowcount > 0:
        logger.warning("Recovered %d stale running distillation job(s) back to pending", rowcount)
    return rowcount


def active_streaming_message(cutoff):
    """Messages have no updated_at; a linked turn is their heartbeat."""
    linked = exists(select(ChatTurn.id).where(
        ChatTurn.id == ChatMessage.turn_id,
        ChatTurn.conversation_id == ChatMessage.conversation_id))
    live = exists(select(ChatTurn.id).where(
        ChatTurn.id == ChatMessage.turn_id,
        ChatTurn.conversation_id == ChatMessage.conversation_id,
        ChatTurn.status == 'streaming', ChatTurn.updated_at >= cutoff))
    return and_(ChatMessage.status == 'streaming', or_(
        live, and_(~linked, ChatMessage.created_at >= cutoff)))


async def recover_stale_streaming_turns(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Atomically close expired heartbeats and orphan replies; caller commits.

    ChatConversation has no status column. Preserve its activity timestamp, so
    recovery itself does not postpone Sleep or the idle digest.
    """
    cutoff = (to_db_utc(now) if now is not None else utc_now_db()) - timedelta(
        seconds=STALE_STREAM_SECONDS)
    result = await db.execute(update(ChatTurn).where(
        ChatTurn.status == 'streaming', ChatTurn.updated_at < cutoff
    ).values(status='interrupted').execution_options(synchronize_session=False))
    from app.services.chat_replacement import STAGING
    await db.execute(delete(ChatMessage).where(
        ChatMessage.status == STAGING, ChatMessage.turn_id.in_(select(ChatTurn.id).where(
            ChatTurn.status == 'interrupted', ChatTurn.updated_at < cutoff))))
    messages = await db.execute(update(ChatMessage).where(
        ChatMessage.status == 'streaming',
        or_(exists(select(ChatTurn.id).where(
            ChatTurn.id == ChatMessage.turn_id,
            ChatTurn.conversation_id == ChatMessage.conversation_id,
            ChatTurn.status == 'interrupted', ChatTurn.updated_at < cutoff)),
            and_(~active_streaming_message(cutoff), ChatMessage.created_at < cutoff)),
    ).values(status='interrupted').execution_options(synchronize_session=False))
    return result.rowcount + messages.rowcount


def _checkpoint_step(checkpoint: Any) -> int | None:
    if (
        not isinstance(checkpoint, dict)
        or checkpoint.get("version") != 1
        or not isinstance(checkpoint.get("messages"), list)
        or not checkpoint.get("messages")
    ):
        return None
    try:
        return max(0, int(checkpoint.get("next_step_index") or 1) - 1)
    except (TypeError, ValueError):
        return None


async def recover_expired_agent_kernel_jobs(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Terminalize active Kernel and proactive AI jobs with expired leases.

    PostgreSQL locks candidate rows with ``SKIP LOCKED`` so concurrent app
    startups cannot recover the same run. Jobs created before leases existed
    have a NULL expiry and are deliberately left untouched during rolling
    deployments.
    """

    recovered_at = (
        to_db_utc(now) if now is not None else utc_now_db()
    ).replace(microsecond=0)
    result = await db.execute(
        select(AgentJob)
        .where(
            AgentJob.agent == "kernel",
            AgentJob.scenario == "agent_kernel_v1",
            AgentJob.status.in_(("running", "cancelling")),
            AgentJob.lease_expires_at.is_not(None),
            AgentJob.lease_expires_at <= recovered_at,
        )
        .order_by(AgentJob.lease_expires_at, AgentJob.id)
        .with_for_update(skip_locked=True)
    )
    jobs = list(result.scalars().all())

    for job in jobs:
        prior_status = str(job.status)
        stored = dict(job.result) if isinstance(job.result, dict) else {}
        steps = stored.get("steps") if isinstance(stored.get("steps"), list) else []
        checkpoint_usage = (
            job.checkpoint.get("usage")
            if isinstance(job.checkpoint, dict) and isinstance(job.checkpoint.get("usage"), dict)
            else stored.get("usage") if isinstance(stored.get("usage"), dict) else {}
        )
        checkpoint_step = _checkpoint_step(job.checkpoint)
        cancelled = bool(job.cancel_requested_at or prior_status == "cancelling")

        job.status = "cancelled" if cancelled else "failed"
        job.finished_at = recovered_at
        job.lease_owner = None
        job.lease_expires_at = None
        job.updated_at = recovered_at
        if cancelled:
            job.summary = "AgentKernel 在进程恢复时确认取消"
            job.result = {
                "status": "cancelled",
                "reason": "cancelled_by_user",
                "steps": steps,
                "recoverable": checkpoint_step is not None,
                "checkpoint_step": checkpoint_step,
                "usage": checkpoint_usage,
            }
            log_status = "cancelled"
            log_message = "进程恢复时确认了用户取消；没有执行任何写入"
        else:
            job.summary = (
                f"AgentKernel 进程中断，可从 step {checkpoint_step} 继续"
                if checkpoint_step is not None
                else "AgentKernel 进程中断，可沿用原目标重新运行"
            )
            job.result = {
                "status": "failed",
                "error": "process_interrupted",
                "steps": steps,
                "recoverable": checkpoint_step is not None,
                "checkpoint_step": checkpoint_step,
                "usage": checkpoint_usage,
            }
            log_status = "interrupted"
            log_message = (
                "运行租约已过期；任务已安全停止，可从持久 checkpoint 继续"
                if checkpoint_step is not None
                else "运行租约已过期；任务已安全停止，可沿用原目标重新运行"
            )

        db.add(
            AgentExecutionLog(
                id=new_job_id(),
                user_id=int(job.user_id),
                job_id=str(job.id),
                agent="kernel",
                status=log_status,
                message=log_message,
                extra_metadata={
                    "reason": "process_interrupted",
                    "previous_status": prior_status,
                    "checkpoint_step": checkpoint_step,
                },
                created_at=recovered_at,
            )
        )

    if jobs:
        await db.flush()
    proactive = await db.execute(update(AgentJob).where(
        AgentJob.agent.in_(("proactive_ai", "note_diagnosis")),
        AgentJob.status == "running",
        AgentJob.lease_expires_at.is_not(None),
        AgentJob.lease_expires_at <= recovered_at,
    ).values(status="failed", finished_at=recovered_at, updated_at=recovered_at,
             lease_owner=None, lease_expires_at=None,
             summary="Background AI process interrupted"))
    distill_recovered = await recover_stale_distillation_jobs(db, now=recovered_at)
    return len(jobs) + int(proactive.rowcount or 0) + distill_recovered


class AgentJobRecoveryWorker:
    """Small lifecycle task that eventually reaps leases expiring after boot."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        if poll_interval_seconds < 1:
            raise ValueError("AgentKernel 回收轮询间隔不能小于 1 秒")
        self._session_factory = session_factory
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._maintenance_tasks: dict[str, asyncio.Task[None]] = {}
        self._running = False
        self._last_run_at: datetime | None = None
        self._recovered_jobs = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "poll_interval_seconds": self._poll_interval_seconds,
            "last_run_at": to_utc_iso(self._last_run_at) if self._last_run_at else None,
            "recovered_jobs": self._recovered_jobs,
        }

    def start(self) -> None:
        if (self._task is not None and not self._task.done()) or any(
            not task.done() for task in self._maintenance_tasks.values()
        ):
            return
        self._stop_event.clear()
        self._running = True
        self._task = asyncio.create_task(self._run(), name="agent-job-recovery-worker")

    async def stop(self, *, grace_seconds: float = 5.0, cancel_seconds: float = 2.0) -> None:
        self._stop_event.set()
        await stop_worker_tasks(
            [self._task, *self._maintenance_tasks.values()],
            grace_seconds=grace_seconds, cancel_seconds=cancel_seconds)
        self._task = None
        self._maintenance_tasks.clear()
        self._running = False

    async def run_once(self) -> int:
        # None of these may hold up lease/stream recovery, or overlap itself.
        self._schedule_maintenance()
        self._last_run_at = utc_now_db().replace(microsecond=0)
        async with self._session_factory() as session:
            recovered = await recover_expired_agent_kernel_jobs(session, now=self._last_run_at)
            recovered_streams = await recover_stale_streaming_turns(session, now=self._last_run_at)
            if recovered or recovered_streams:
                await session.commit()
                self._recovered_jobs += recovered
        return recovered

    def _schedule_maintenance(self) -> None:
        if self._stop_event.is_set():
            return
        for name, cycle in (
            ("consolidation", self._run_consolidation),
            ("sleep", self._run_sleep),
            ("understanding", self._run_understanding),
        ):
            task = self._maintenance_tasks.get(name)
            if task is None or task.done():
                self._maintenance_tasks[name] = asyncio.create_task(
                    self._run_maintenance(name, cycle),
                    name=f"agent-recovery-{name}")

    async def _run_maintenance(self, name, cycle) -> None:
        try:
            await cycle()
        except Exception as exc:
            logger.warning("Agent recovery %s cycle failed: %s", name, safe_exception_summary(exc))

    async def _run_consolidation(self) -> None:
        from app.services.memory_consolidation_service import schedule_consolidation_once
        scheduled = await schedule_consolidation_once(
            self._session_factory,
            after_user_id=getattr(self, '_memory_consolidation_cursor', 0))
        self._memory_consolidation_cursor = scheduled['cursor']

    async def _run_sleep(self) -> None:
        from app.services.coach_sleep_service import run_sleep_cycle
        sleep_status = await run_sleep_cycle(
            self._session_factory, after_user_id=getattr(self, "_sleep_cursor", 0))
        self._sleep_cursor = sleep_status["cursor"]

    async def _run_understanding(self) -> None:
        from app.services.understanding_runtime import run_understanding_once
        await run_understanding_once(self._session_factory)

    async def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                recovered = await self.run_once()
                if recovered:
                    logger.warning("recovered %d expired AgentKernel jobs", recovered)
            except Exception as exc:
                logger.warning("AgentKernel recovery cycle failed: %s", safe_exception_summary(exc))
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._poll_interval_seconds
                )
            except asyncio.TimeoutError:
                continue
