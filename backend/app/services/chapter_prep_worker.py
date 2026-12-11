"""Leased Postgres queue with a reserved foreground lane and one speculative lane."""
from __future__ import annotations

import asyncio
import os
import socket
import uuid
from datetime import timedelta

from sqlalchemy import select, update

from app.models.material import Chapter, ChapterPrepJob, Material
from app.services.chapter_prep_service import ChapterPrepPreempted, register_wake_event
from app.services.worker_cleanup import stop_worker_tasks
from app.utils.error_safety import safe_exception_summary
from app.utils.utc import utc_now_db


class ChapterPrepWorker:
    def __init__(self, session_factory, *, poll_interval_seconds=2.0,
                 idle_seconds=5.0, lease_seconds=60, max_attempts=3):
        self._sessions = session_factory
        self.worker_id = f"chapter-prep:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"[:80]
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self.idle_seconds = max(0.1, float(idle_seconds))
        self.lease_seconds = max(3, int(lease_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self._stop = asyncio.Event()
        self._events = [asyncio.Event(), asyncio.Event()]
        self._tasks = []
        self._processed = 0
        self._failed = 0
        self._last_error = None

    def snapshot(self):
        return {"running": bool(self._tasks) and all(not task.done() for task in self._tasks),
                "processed": self._processed, "failed": self._failed, "last_error": self._last_error}

    async def _claim_one(self, *, foreground: bool):
        now = utc_now_db()
        async with self._sessions() as db:
            await db.execute(update(ChapterPrepJob).where(
                ChapterPrepJob.status == "running", ChapterPrepJob.lease_expires_at <= now,
            ).values(status="queued", lease_owner=None, lease_expires_at=None)
              .execution_options(synchronize_session=False))
            await db.execute(update(ChapterPrepJob).where(
                ChapterPrepJob.status == "queued", ChapterPrepJob.attempts >= self.max_attempts,
            ).values(status="failed", last_error="Preparation retry limit reached")
              .execution_options(synchronize_session=False))
            query = select(ChapterPrepJob).where(
                ChapterPrepJob.stage == "prepare", ChapterPrepJob.status == "queued",
                ChapterPrepJob.available_at <= now, ChapterPrepJob.attempts < self.max_attempts,
                ChapterPrepJob.priority == 0 if foreground else ChapterPrepJob.priority > 0,
            )
            if not foreground:
                # Do not start speculative I/O while any running or due foreground work exists.
                # A P0 job sleeping in retry backoff (available_at > now) must not starve global P1/P2.
                urgent = await db.scalar(select(ChapterPrepJob.id).where(
                    ChapterPrepJob.priority == 0,
                    ChapterPrepJob.status.in_(("queued", "running")),
                    (ChapterPrepJob.status == "running") | (ChapterPrepJob.available_at <= now),
                ).limit(1))
                if urgent is not None:
                    await db.commit()
                    return None
            row = await db.scalar(query.order_by(ChapterPrepJob.priority,
                                  ChapterPrepJob.sequence_hint, ChapterPrepJob.id)
                                  .with_for_update(skip_locked=True).limit(1))
            if row is None:
                await db.commit()
                return None
            token = f"{self.worker_id}:{uuid.uuid4().hex[:16]}"
            job_id, priority = int(row.id), int(row.priority)
            # CAS also protects the SQLite fallback, where SKIP LOCKED is absent.
            claimed = await db.execute(update(ChapterPrepJob).where(
                ChapterPrepJob.id == job_id, ChapterPrepJob.status == "queued",
                ChapterPrepJob.attempts < self.max_attempts,
            ).values(status="running", lease_owner=token,
                     lease_expires_at=now + timedelta(seconds=self.lease_seconds),
                     attempts=ChapterPrepJob.attempts + 1)
               .execution_options(synchronize_session=False))
            await db.commit()
            return (job_id, token, priority) if claimed.rowcount == 1 else None

    async def _heartbeat(self, job_id, token):
        while True:
            await asyncio.sleep(self.lease_seconds / 3)
            async with self._sessions() as db:
                result = await db.execute(update(ChapterPrepJob).where(
                    ChapterPrepJob.id == job_id, ChapterPrepJob.status == "running",
                    ChapterPrepJob.lease_owner == token,
                    ChapterPrepJob.lease_expires_at > utc_now_db(),
                ).values(lease_expires_at=utc_now_db() + timedelta(seconds=self.lease_seconds))
                  .execution_options(synchronize_session=False))
                await db.commit()
                if result.rowcount != 1:
                    raise ChapterPrepPreempted("Chapter preparation lease was lost")

    async def _check_priority(self, job_id, token, priority):
        async with self._sessions() as db:
            row = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.id == job_id))
            if row is None or row.status != "running" or row.lease_owner != token \
                    or row.lease_expires_at <= utc_now_db() or row.priority != priority:
                raise ChapterPrepPreempted("Chapter preparation was superseded")
            if priority > 0:
                higher = await db.scalar(select(ChapterPrepJob.id).where(
                    ChapterPrepJob.id != job_id, ChapterPrepJob.priority < priority,
                    ChapterPrepJob.status.in_(("queued", "running")),
                    ChapterPrepJob.available_at <= utc_now_db(),
                ).limit(1))
                if higher is not None:
                    raise ChapterPrepPreempted("Foreground preparation takes precedence")

    async def _prepare(self, job_id, token, priority):
        from app.services.material_service import MaterialService
        await self._check_priority(job_id, token, priority)
        async with self._sessions() as db:
            row = (await db.execute(select(ChapterPrepJob, Material).join(
                Material, Material.id == ChapterPrepJob.material_id,
            ).join(Chapter, Chapter.id == ChapterPrepJob.chapter_id).where(
                ChapterPrepJob.id == job_id, Chapter.material_id == Material.id,
            ))).first()
            if row is None:
                return "cancelled"
            job, material = row
            if priority > 0 and (material.pdf_text_layer is not True or material.outline_status == "scanned"):
                return "cancelled"
            was_unknown_text_layer = material.pdf_text_layer is None
            material_id_val, chapter_id_val, user_id_val = int(material.id), int(job.chapter_id), int(material.user_id)
            result = await MaterialService(db).ensure_chapter_content(
                material_id_val, chapter_id_val, user_id=user_id_val,
                before_step=lambda: self._check_priority(job_id, token, priority),
            )
            if result["content_status"] != "ready":
                # A native-text probe can miss an image-only chapter in a mixed
                # book. Never escalate that background job to vision/OCR.
                return "cancelled" if result["is_scanned"] else "failed"
            if priority == 0 and was_unknown_text_layer:
                try:
                    from app.services.chapter_prep_service import schedule_chapter_prefetch
                    await schedule_chapter_prefetch(db, material_id_val, chapter_id_val, user_id=user_id_val)
                except Exception:
                    await db.rollback()
            return "ready"

    async def _finish(self, claim, status, error=None, *, preempted=False):
        job_id, token, _ = claim
        now = utc_now_db()
        async with self._sessions() as db:
            row = await db.scalar(select(ChapterPrepJob).where(
                ChapterPrepJob.id == job_id, ChapterPrepJob.status == "running",
                ChapterPrepJob.lease_owner == token, ChapterPrepJob.lease_expires_at > now,
            ).with_for_update())
            if row is None:
                return
            if preempted:
                status = "queued"
                row.attempts = max(0, row.attempts - 1)
            elif status == "failed" and row.attempts < self.max_attempts:
                status = "queued"
            delay = min(60, 2 ** row.attempts) if error and not preempted else 0
            row.status = status
            row.last_error = error
            row.available_at = now + timedelta(seconds=delay)
            row.lease_owner = row.lease_expires_at = None
            await db.commit()

    async def _process_claim(self, claim):
        heartbeat = asyncio.create_task(self._heartbeat(claim[0], claim[1]))
        preparation = asyncio.create_task(self._prepare(*claim))
        status, error, preempted = "failed", None, False
        try:
            done, _ = await asyncio.wait({heartbeat, preparation}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat  # propagate a lost lease or database failure
            status = await preparation
            if status == "failed":
                error = "Chapter has no extractable native text or valid source range"
            if status == "ready":
                self._processed += 1
        except ChapterPrepPreempted:
            preempted = True
        except asyncio.CancelledError:
            preempted = True
            raise
        except Exception as exc:
            error = safe_exception_summary(exc)
            self._last_error = error
            self._failed += 1
        finally:
            heartbeat.cancel()
            preparation.cancel()
            # Bounded parser subprocesses finish before releasing their semaphore.
            await asyncio.gather(heartbeat, preparation, return_exceptions=True)
            await self._finish(claim, status, error, preempted=preempted)

    async def run_once(self, *, foreground=True):
        claim = await self._claim_one(foreground=foreground)
        if claim is None:
            return None
        await self._process_claim(claim)
        return claim[2]

    def start(self):
        if self._tasks and any(not task.done() for task in self._tasks):
            return
        self._stop.clear()
        for event in self._events:
            register_wake_event(event)
        self._tasks = [asyncio.create_task(self._run(foreground=foreground, event=event),
                       name=f"{self.worker_id}:{lane}")
                       for lane, (foreground, event) in enumerate(zip((True, False), self._events))]

    async def stop(self, *, grace_seconds=3.0, cancel_seconds=6.0):
        self._stop.set()
        for event in self._events:
            event.set()
        await stop_worker_tasks(self._tasks, grace_seconds=grace_seconds, cancel_seconds=cancel_seconds)
        self._tasks = []

    async def _run(self, *, foreground, event):
        while not self._stop.is_set():
            event.clear()
            try:
                priority = await self.run_once(foreground=foreground)
                if priority is not None and priority < 50:
                    continue
            except Exception as exc:
                self._last_error = safe_exception_summary(exc)
            delay = self.poll_interval_seconds if foreground else self.idle_seconds
            try:
                await asyncio.wait_for(event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
