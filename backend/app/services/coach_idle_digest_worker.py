"""Bounded, owner-safe scheduler for conversation digests."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import aliased

from app.config import settings
from app.models.ai_issue import AIIssue
from app.models.ai_settings import AIProviderSetting
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.memory import ConversationSummary
from app.models.external_chat import ExternalChatSession, ExternalChatSettings
from app.services.ai_issue_service import DIGEST_OPERATION, INTERRUPTED, record_failure, resolve_issue, retry_limit
from app.utils.ai_errors import classify_ai_failure
from app.utils.provider_credentials import user_provider_key
from app.utils.utc import utc_now_db
from app.services.agent_job_recovery_service import STALE_STREAM_SECONDS, active_streaming_message

logger = logging.getLogger(__name__)

_IDLOCK_NAMESPACE = 620312
_TIMEOUT = 300
_PROBE_HEADROOM = 45
_LEASE = timedelta(minutes=8)


async def _user_has_configured_ai_key(db, user_id: int) -> bool:
    rows = (await db.scalars(select(AIProviderSetting).where(
        AIProviderSetting.user_id == user_id,
        AIProviderSetting.enabled.is_(True),
        AIProviderSetting.credential_source == "user",
        func.trim(func.coalesce(AIProviderSetting.api_key, "")) != "",
    ))).all()
    return any(bool(user_provider_key(row)) for row in rows)


def _eligible_jobs(now: datetime, *, idle: bool, retry_only: bool = False):
    summary = select(ConversationSummary.digest_until_message_id).where(
        ConversationSummary.conversation_id == ChatConversation.id,
        ConversationSummary.user_id == ChatConversation.user_id,
    ).scalar_subquery()
    pending = exists(select(ChatMessage.id).where(
        ChatMessage.conversation_id == ChatConversation.id,
        ChatMessage.role.in_(("assistant", "user")),
        ChatMessage.status.in_(("completed", "interrupted")),
        func.trim(ChatMessage.content) != "",
        ChatMessage.id > func.coalesce(summary.correlate(ChatConversation), 0),
    ))
    streaming = exists(select(ChatMessage.id).where(
        ChatMessage.conversation_id == ChatConversation.id,
        active_streaming_message(now - timedelta(seconds=STALE_STREAM_SECONDS)),
    ))
    streaming = or_(streaming, exists(select(ChatTurn.id).where(
        ChatTurn.conversation_id == ChatConversation.id,
        ChatTurn.user_id == ChatConversation.user_id,
        ChatTurn.status == 'streaming',
        ChatTurn.updated_at >= now - timedelta(seconds=STALE_STREAM_SECONDS))))
    lane = aliased(AIIssue)
    owner_blocked = exists(select(lane.id).where(
        lane.user_id == ChatConversation.user_id, lane.operation == DIGEST_OPERATION,
        or_(
            lane.status == "running",
            and_(lane.blocks_owner.is_(True), lane.conversation_id != ChatConversation.id),
            and_(
                lane.status.in_(("retrying", "paused")),
                lane.code.is_not(None),
                lane.dismissed_at.is_(None),
                lane.conversation_id != ChatConversation.id,
            ),
        ),
    ))
    has_user_key = exists(select(AIProviderSetting.id).where(
        AIProviderSetting.user_id == ChatConversation.user_id,
        AIProviderSetting.enabled.is_(True),
        AIProviderSetting.credential_source == "user",
        func.trim(func.coalesce(AIProviderSetting.api_key, "")) != "",
    ))
    initial = and_(pending, has_user_key, or_(AIIssue.id.is_(None), AIIssue.status == "resolved"))
    if idle:
        idle_minutes = max(1, int(getattr(settings, "COACH_IDLE_DIGEST_MINUTES", 30)))
        initial = and_(initial, ChatConversation.updated_at <= now - timedelta(minutes=idle_minutes))
        retry_due = and_(AIIssue.status == "retrying", AIIssue.next_retry_at <= now)
        allowed = retry_due if retry_only else or_(initial, retry_due)
    else:
        allowed = initial
    mcp_owned = exists(select(ExternalChatSession.id).join(
        ExternalChatSettings, ExternalChatSettings.user_id == ExternalChatSession.user_id,
    ).where(
        ExternalChatSession.conversation_id == ChatConversation.id,
        ExternalChatSession.user_id == ChatConversation.user_id,
        ExternalChatSettings.memory_source == "mcp",
    ))
    return select(ChatConversation.id, ChatConversation.user_id).outerjoin(AIIssue, and_(
        AIIssue.user_id == ChatConversation.user_id,
        AIIssue.operation == DIGEST_OPERATION,
        AIIssue.conversation_id == ChatConversation.id,
    )).where(~streaming, ~owner_blocked, ~mcp_owned, allowed)


async def idle_digest_candidates(db, *, now: datetime | None = None, limit: int = 8, retry_only: bool = False):
    query = _eligible_jobs(now or utc_now_db(), idle=True, retry_only=retry_only)
    rows = (await db.execute(query.order_by(
        ChatConversation.updated_at, ChatConversation.id,
    ).limit(max(1, min(50, limit))))).all()
    return [(int(row[0]), int(row[1])) for row in rows]


async def _lock_owner(db, user_id: int) -> bool:
    if db.bind.dialect.name == "postgresql":
        return bool(await db.scalar(
            text("SELECT pg_try_advisory_xact_lock(:namespace, :owner)"),
            {"namespace": _IDLOCK_NAMESPACE, "owner": user_id},
        ))
    # SQLite serializes reservations before the eligibility read.
    await db.execute(text("BEGIN IMMEDIATE"))
    return True


async def _recover_expired(db, now: datetime, *, limit: int = 50, user_id: int | None = None):
    query = select(AIIssue).where(
        AIIssue.operation == DIGEST_OPERATION, AIIssue.status == "running",
        AIIssue.lease_expires_at <= now,
    )
    if user_id is not None:
        query = query.where(AIIssue.user_id == user_id)
    rows = (await db.scalars(query.order_by(AIIssue.lease_expires_at, AIIssue.id)
        .limit(limit).with_for_update(skip_locked=True))).all()
    for issue in rows:
        await record_failure(db, issue, INTERRUPTED, now)


async def _reserve_digest(session_factory, user_id: int, conversation_id: int, *,
                          now: datetime, force: bool, retry_only: bool):
    async with session_factory() as db:
        if not await _lock_owner(db, user_id):
            return None
        await _recover_expired(db, now, user_id=user_id)
        eligible = await db.execute(_eligible_jobs(now, idle=force, retry_only=retry_only).where(
            ChatConversation.id == conversation_id, ChatConversation.user_id == user_id,
        ))
        if eligible.first() is None:
            await db.commit()
            return None
        if not force:
            from app.services.conversation_digest_service import digest_due, pending_digest_messages

            _, messages = await pending_digest_messages(db, user_id, conversation_id)
            if not digest_due(messages):
                await db.commit()
                return None
        issue = await db.scalar(select(AIIssue).where(
            AIIssue.user_id == user_id, AIIssue.conversation_id == conversation_id,
            AIIssue.operation == DIGEST_OPERATION,
        ).with_for_update())
        if issue is None or issue.status == "resolved":
            if not await _user_has_configured_ai_key(db, user_id):
                await db.commit()
                return None
            if issue is None:
                issue = AIIssue(user_id=user_id, conversation_id=conversation_id, operation=DIGEST_OPERATION)
                db.add(issue)
            issue.attempts = 0
            issue.max_attempts = retry_limit()
            issue.code = issue.message = issue.action = None
            issue.provider_name = issue.upstream_code = issue.upstream_status = None
            issue.retryable = issue.blocks_owner = False
            issue.dismissed_at = None
            issue.created_at = now
        elif issue.status != "retrying" or issue.next_retry_at > now:
            return None
        issue.status = "running"
        issue.attempts += 1
        issue.lease_expires_at = now + _LEASE
        issue.next_retry_at = None
        issue.updated_at = now
        await db.flush()
        claim = issue.id, issue.lease_expires_at
        await db.commit()
        return claim


async def _claimed_issue(db, claim):
    issue_id, lease = claim
    return await db.scalar(select(AIIssue).where(
        AIIssue.id == issue_id, AIIssue.status == "running", AIIssue.lease_expires_at == lease,
    ).with_for_update())


async def run_digest_job(session_factory, user_id: int, conversation_id: int, *,
                         force: bool = False, now: datetime | None = None, retry_only: bool = False) -> str:
    """Reserve an attempt before calling the provider and fence late DB writes."""
    from app.services.conversation_digest_service import _DIGEST_META, run_conversation_digest

    claim = await _reserve_digest(session_factory, user_id, conversation_id,
                                  now=now or utc_now_db(), force=force, retry_only=retry_only)
    if claim is None:
        return "skipped"

    provider_name = None

    def selected(name):
        nonlocal provider_name
        provider_name = name

    started = time.monotonic()
    digest_meta: dict[str, object] = {
        "model": None,
        "truncated": False,
        "probe_passed": None,
        "sessionmaker": session_factory,
    }
    meta_token = _DIGEST_META.set(digest_meta)
    try:
        async with session_factory() as db:
            result = await asyncio.wait_for(
                run_conversation_digest(db, user_id, conversation_id, force=force, on_provider=selected),
                timeout=_TIMEOUT + _PROBE_HEADROOM,
            )
            issue = await _claimed_issue(db, claim)
            if issue is None:
                return "skipped"
            await resolve_issue(db, issue, now or utc_now_db())
            await db.commit()
        # Best-effort lossless session settlement in a separate session so digest
        # resolution and tests without an AI provider stay isolated.
        try:
            from app.services.session_settlement_service import settle_conversation_session

            async with session_factory() as settle_db:
                await asyncio.wait_for(
                    settle_conversation_session(settle_db, user_id, conversation_id, trigger="idle"),
                    timeout=_TIMEOUT,
                )
                await settle_db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as settle_exc:
            logger.debug(
                "Idle session settlement skipped/failed conv=%s code=%s",
                conversation_id,
                classify_ai_failure(settle_exc).code,
            )
        return result["status"]
    except asyncio.CancelledError:
        # A restart recovers the durable reservation after its lease expires.
        raise
    except Exception as exc:
        failure = classify_ai_failure(exc)
        is_storage_error = failure.code == "internal_storage_error"
        elapsed_ms = int((time.monotonic() - started) * 1000)
        exc_type = type(exc).__name__
        model_name = digest_meta.get("model")
        truncated = bool(digest_meta.get("truncated") or getattr(exc, "truncated", False))
        async with session_factory() as db:
            issue = await _claimed_issue(db, claim)
            if issue is None:
                return "skipped"
            await record_failure(
                db, issue, failure, now or utc_now_db(),
                provider_name=None if is_storage_error else provider_name,
            )
            await db.commit()
        if is_storage_error:
            orig = getattr(exc, "orig", None)
            constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
            pgcode = getattr(orig, "pgcode", None)
            logger.error(
                "Conversation digest persistence failed owner=%s conversation=%s code=%s exc_type=%s orig_type=%s pgcode=%s constraint=%s elapsed_ms=%d",
                user_id, conversation_id, failure.code, exc_type,
                type(orig).__name__ if orig is not None else None, pgcode, constraint, elapsed_ms,
            )
        else:
            probe_passed = digest_meta.get("probe_passed")
            logger.warning(
                "Conversation digest failed owner=%s conversation=%s code=%s status=%s exc_type=%s model=%s elapsed_ms=%d truncated=%s probe_passed=%s",
                user_id, conversation_id, failure.code, failure.upstream_status,
                exc_type, model_name, elapsed_ms, truncated, probe_passed,
            )
        return "failed"
    finally:
        _DIGEST_META.reset(meta_token)


async def run_idle_digest_iteration(session_factory, *, now: datetime | None = None,
                                    limit: int = 8, retry_only: bool = False) -> dict:
    async with session_factory() as db:
        if db.bind.dialect.name == "sqlite":
            await db.execute(text("BEGIN IMMEDIATE"))
        await _recover_expired(db, now or utc_now_db())
        await db.commit()
        eligible = await idle_digest_candidates(db, now=now, limit=limit, retry_only=retry_only)
    result = {"attempted": 0, "digested": 0, "failed": 0}
    for conversation_id, user_id in eligible:
        status = await run_digest_job(
            session_factory, user_id, conversation_id, force=True, now=now, retry_only=retry_only,
        )
        if status != "skipped":
            result["attempted"] += 1
        if status in ("digested", "failed"):
            result[status] += 1
    return result


async def idle_settlement_candidates(db, *, now: datetime | None = None, limit: int = 8) -> list[tuple[int, int]]:
    """Find idle conversations (default >= 30 min) with raw messages beyond settled_until_message_id."""
    now = now or utc_now_db()
    idle_minutes = max(1, int(getattr(settings, "COACH_IDLE_DIGEST_MINUTES", 30)))
    settled_sub = select(ConversationSummary.settled_until_message_id).where(
        ConversationSummary.conversation_id == ChatConversation.id,
        ConversationSummary.user_id == ChatConversation.user_id,
    ).scalar_subquery()
    has_unsettled = exists(select(ChatMessage.id).where(
        ChatMessage.conversation_id == ChatConversation.id,
        ChatMessage.role.in_(("assistant", "user")),
        ChatMessage.status.in_(("completed", "interrupted")),
        func.trim(ChatMessage.content) != "",
        ChatMessage.id > func.coalesce(settled_sub.correlate(ChatConversation), 0),
    ))
    streaming = exists(select(ChatMessage.id).where(
        ChatMessage.conversation_id == ChatConversation.id,
        active_streaming_message(now - timedelta(seconds=STALE_STREAM_SECONDS)),
    ))
    streaming = or_(streaming, exists(select(ChatTurn.id).where(
        ChatTurn.conversation_id == ChatConversation.id,
        ChatTurn.user_id == ChatConversation.user_id,
        ChatTurn.status == "streaming",
        ChatTurn.updated_at >= now - timedelta(seconds=STALE_STREAM_SECONDS),
    )))
    stmt = (
        select(ChatConversation.id, ChatConversation.user_id)
        .where(
            ~streaming,
            has_unsettled,
            ChatConversation.updated_at <= now - timedelta(minutes=idle_minutes),
        )
        .order_by(ChatConversation.updated_at.asc(), ChatConversation.id.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).all()
    return [(int(cid), int(uid)) for cid, uid in rows]


async def run_idle_settlement_iteration(
    session_factory,
    *,
    now: datetime | None = None,
    limit: int = 4,
    provider: object = None,
) -> dict[str, int]:
    """Run 30-minute idle lossless settlement over conversations with unsettled raw messages."""
    from app.services.session_settlement_service import settle_conversation_session

    now = now or utc_now_db()
    async with session_factory() as db:
        candidates = await idle_settlement_candidates(db, now=now, limit=limit)
    summary = {"attempted": 0, "settled": 0, "failed": 0}
    for conversation_id, user_id in candidates:
        summary["attempted"] += 1
        try:
            async with session_factory() as db:
                res = await asyncio.wait_for(
                    settle_conversation_session(
                        db, user_id, conversation_id, trigger="idle", provider=provider
                    ),
                    timeout=_TIMEOUT,
                )
                await db.commit()
                if res.get("status") == "settled":
                    summary["settled"] += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            summary["failed"] += 1
            logger.debug(
                "Idle settlement failed conv=%s code=%s",
                conversation_id,
                classify_ai_failure(exc).code,
            )
    return summary


_ACTIVE_WORKER: CoachIdleDigestWorker | None = None


def register_idle_digest_worker(worker: CoachIdleDigestWorker | None) -> None:
    """Register or clear the process's single CoachIdleDigestWorker instance."""
    global _ACTIVE_WORKER
    _ACTIVE_WORKER = worker


def get_active_idle_digest_worker() -> CoachIdleDigestWorker | None:
    return _ACTIVE_WORKER


def trigger_idle_digest_wakeup(reason: str = "wakeup") -> bool:
    """Send a coalesceable wakeup signal to the active worker without spawning any new worker/timer."""
    worker = _ACTIVE_WORKER
    if worker is None:
        return False
    return worker.trigger_wakeup(reason)


class CoachIdleDigestWorker:
    def __init__(self, session_factory, *, interval: float = 60.0, batch_size: int = 6,
                 retry_only: bool = False):
        self.session_factory = session_factory
        self.interval = interval
        self.batch_size = batch_size
        self.retry_only = retry_only
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self._wakeup = asyncio.Event()
        self._draining = False
        self._followup_requested = False
        self.started_at_monotonic: float | None = None
        self.first_check_started_at_monotonic: float | None = None
        self.first_check_latency_ms: float | None = None
        self.check_count: int = 0
        self.wakeup_count: int = 0
        self.last_wakeup_reason: str | None = None
        self.last_handoff_summary: dict | None = None

    def trigger_wakeup(self, reason: str = "wakeup") -> bool:
        """Coalesceable wakeup signal bypassing poll sleep.

        - Stop always takes precedence.
        - Signals arriving while draining collapse into at most one follow-up batch.
        - Single writer only; never starts a new worker or timer.
        """
        if self._stopping.is_set():
            return False
        self.wakeup_count += 1
        self.last_wakeup_reason = reason
        if self._draining:
            self._followup_requested = True
        else:
            self._wakeup.set()
        return True

    def wakeup_metrics(self) -> dict[str, object]:
        """Cold-start recovery observability snapshot (Runbook 9.2 / D15)."""
        return {
            "retry_only": self.retry_only,
            "interval": self.interval,
            "check_count": self.check_count,
            "wakeup_count": self.wakeup_count,
            "first_check_latency_ms": self.first_check_latency_ms,
            "last_wakeup_reason": self.last_wakeup_reason,
            "last_handoff_summary": self.last_handoff_summary,
        }

    def start(self):
        if self._task is None or self._task.done():
            self._stopping.clear()
            self.started_at_monotonic = time.monotonic()
            self._task = asyncio.create_task(self._run(), name='coach-idle-digest')

    async def _wait_for_signal_or_timeout(self) -> bool:
        """Wait for stop, coalesceable wakeup, or poll interval; stop takes precedence."""
        if self._stopping.is_set():
            self._wakeup.clear()
            return False
        if self._wakeup.is_set():
            self._wakeup.clear()
            return not self._stopping.is_set()

        stop_task = asyncio.create_task(self._stopping.wait())
        wake_task = asyncio.create_task(self._wakeup.wait())
        try:
            await asyncio.wait(
                {stop_task, wake_task},
                timeout=self.interval,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for pending_task in (stop_task, wake_task):
                if not pending_task.done():
                    pending_task.cancel()
            await asyncio.gather(stop_task, wake_task, return_exceptions=True)

        if self._stopping.is_set():
            self._wakeup.clear()
            return False
        if self._wakeup.is_set():
            self._wakeup.clear()
        return True

    async def _execute_cycle(self) -> None:
        if self.first_check_started_at_monotonic is None:
            now_mono = time.monotonic()
            self.first_check_started_at_monotonic = now_mono
            if self.started_at_monotonic is not None:
                self.first_check_latency_ms = round((now_mono - self.started_at_monotonic) * 1000.0, 2)
        self.check_count += 1
        try:
            # Check the local queue before any digest retry can block on a
            # provider. A SQLite wakeup never schedules a raw-chat sweep.
            from app.services.handoff_refinement import run_due_handoffs
            if self.retry_only:
                self.last_handoff_summary = await run_due_handoffs(
                    self.session_factory, limit=min(2, self.batch_size),
                )
            if self._stopping.is_set():
                return
            await run_idle_digest_iteration(
                self.session_factory, limit=self.batch_size, retry_only=self.retry_only,
            )
            if not self.retry_only:
                await run_idle_settlement_iteration(
                    self.session_factory, limit=self.batch_size,
                )
                self.last_handoff_summary = await run_due_handoffs(
                    self.session_factory, limit=min(2, self.batch_size),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning('Idle digest scheduler failed code=%s', classify_ai_failure(exc).code)

    async def _run(self):
        while not self._stopping.is_set():
            should_run = await self._wait_for_signal_or_timeout()
            if not should_run or self._stopping.is_set():
                break
            self._followup_requested = False
            self._draining = True
            try:
                await self._execute_cycle()
            finally:
                self._draining = False

            # If a wakeup arrived while draining, run AT MOST ONE coalesced follow-up batch.
            if self._followup_requested and not self._stopping.is_set():
                self._followup_requested = False
                self._wakeup.clear()
                self._draining = True
                try:
                    await self._execute_cycle()
                finally:
                    self._draining = False
            self._followup_requested = False
            self._wakeup.clear()

    async def stop(self):
        self._stopping.set()
        self._followup_requested = False
        self._wakeup.clear()
        task = self._task
        if task:
            try:
                await asyncio.wait_for(task, timeout=10)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self._task = None
