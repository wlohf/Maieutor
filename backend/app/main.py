"""FastAPI 应用入口"""
import logging
import os
import sys
import time
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from contextlib import asynccontextmanager

class RedactPasswordResetQuery(logging.Filter):
    """Uvicorn access logs must not expose reset tokens in GET query strings."""

    def filter(self, record: logging.LogRecord) -> bool:
        import re
        args = record.args
        # Uvicorn access uses (client, method, full_path, http_version, status).
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            if "/password-reset/check?" in args[2]:
                redacted = re.sub(r"([?&]token=)[^&\s]*", r"\1[REDACTED]", args[2])
                record.args = (*args[:2], redacted, *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(RedactPasswordResetQuery())
logger = logging.getLogger(__name__)

from app.config import settings


def _has_console_stream_handler(target_logger: logging.Logger) -> bool:
    for handler in target_logger.handlers:
        if type(handler).__module__.startswith("_pytest"):
            continue
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            stream = getattr(handler, "stream", None)
            if stream in (sys.stderr, sys.stdout) or getattr(handler, "_maieutor_app_handler", False):
                return True
    return False


def _configure_app_logging() -> None:
    """Ensure ``app.*`` logs emit cleanly to stderr without duplicating handlers.

    Uvicorn only attaches handlers to ``uvicorn*`` loggers by default, leaving
    ``app`` without a handler or INFO level. We keep ``propagate = True`` so
    pytest ``caplog`` continues receiving ``app.*`` records while avoiding
    duplicate console output whenever the root logger already has a stream
    handler.
    """
    app_logger = logging.getLogger("app")
    target_level = logging.DEBUG if settings.DEBUG else logging.INFO
    if app_logger.level == logging.NOTSET or app_logger.level > target_level:
        app_logger.setLevel(target_level)

    for existing in app_logger.handlers:
        if getattr(existing, "_maieutor_app_handler", False) and isinstance(existing, logging.StreamHandler):
            if existing.stream is not sys.stderr:
                existing.setStream(sys.stderr)
            return

    if not any(isinstance(h, logging.StreamHandler) for h in app_logger.handlers) and not _has_console_stream_handler(logging.getLogger()):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        handler._maieutor_app_handler = True  # type: ignore[attr-defined]
        app_logger.addHandler(handler)


_configure_app_logging()
from app.database import init_db, close_db, _is_sqlite
from app.middleware.security import RateLimitMiddleware, RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from app.frontend_static import register_frontend_static
from app.utils.error_safety import safe_exception_summary
from app.utils.paths import get_project_root, get_uploads_dir, ensure_data_dirs

# Interrupted material vectorization stays pending and is re-ingested at startup;
# interrupted chat enrichment is best-effort and is dropped.
BACKGROUND_DRAIN_TIMEOUT_SECONDS = 10.0


def create_projection_outbox_worker(session_factory):
    """Build the application-local consumer from environment-backed settings."""
    from app.services.projection_outbox_worker import (
        ProjectionOutboxWorker,
        default_worker_id,
    )

    return ProjectionOutboxWorker(
        session_factory,
        worker_id=default_worker_id(settings.OUTBOX_WORKER_ID),
        batch_size=settings.OUTBOX_WORKER_BATCH_SIZE,
        max_attempts=settings.OUTBOX_WORKER_MAX_ATTEMPTS,
        retry_policy_version=settings.OUTBOX_WORKER_RETRY_POLICY_VERSION,
        poll_interval_seconds=settings.OUTBOX_WORKER_POLL_INTERVAL_SECONDS,
        heartbeat_enabled=True,
        heartbeat_interval_seconds=settings.OUTBOX_WORKER_HEARTBEAT_INTERVAL_SECONDS,
        heartbeat_ttl_seconds=settings.OUTBOX_WORKER_HEARTBEAT_TTL_SECONDS,
        alert_backlog_count_threshold=settings.OUTBOX_ALERT_BACKLOG_COUNT_THRESHOLD,
        alert_backlog_age_seconds=settings.OUTBOX_ALERT_BACKLOG_AGE_SECONDS,
        alert_terminal_failure_threshold=settings.OUTBOX_ALERT_TERMINAL_FAILURE_THRESHOLD,
        alert_stale_processing_threshold=settings.OUTBOX_ALERT_STALE_PROCESSING_THRESHOLD,
    )


def create_external_connector_worker(session_factory):
    from app.services.external_connector_worker import ExternalConnectorWorker

    return ExternalConnectorWorker(
        session_factory,
        poll_interval_seconds=settings.EXTERNAL_CONNECTOR_WORKER_POLL_INTERVAL_SECONDS,
        batch_size=settings.EXTERNAL_CONNECTOR_WORKER_BATCH_SIZE,
        lease_seconds=settings.EXTERNAL_CONNECTOR_WORKER_LEASE_SECONDS,
        max_attempts=settings.EXTERNAL_CONNECTOR_WORKER_MAX_ATTEMPTS,
        retry_base_seconds=settings.EXTERNAL_CONNECTOR_WORKER_RETRY_BASE_SECONDS,
    )


def _outbox_worker_allowed() -> bool:
    """SQLite keeps request-time consumption as its single-consumer path."""
    return bool(settings.OUTBOX_WORKER_ENABLED and not _is_sqlite())


def trigger_recovery_wakeup(app_obj: FastAPI | None = None, *, reason: str = "wakeup") -> bool:
    """Coalesceable hook for startup, desktop wake, or post-settlement recovery.

    Reuses the single CoachIdleDigestWorker when enabled; returns False without
    spawning any new timer or worker when COACH_IDLE_DIGEST_ENABLED is off.
    """
    if app_obj is not None:
        worker = getattr(getattr(app_obj, "state", None), "coach_idle_digest_worker", None)
        if worker is not None:
            return bool(worker.trigger_wakeup(reason))
    from app.services.coach_idle_digest_worker import trigger_idle_digest_wakeup

    return trigger_idle_digest_wakeup(reason)


def _coach_idle_digest_worker_allowed() -> bool:
    """Use the server PostgreSQL scheduler, not the desktop SQLite process.

    SQLite drains only queued window IDs and retries. A broad raw history
    sweep would create competing desktop writers.
    """
    return bool(settings.COACH_IDLE_DIGEST_ENABLED and not _is_sqlite())


def _agent_runtime_worker_allowed() -> bool:
    """The server scheduler is a PostgreSQL production capability.

    Desktop/SQLite retains request-time Coach evaluation, avoiding a hidden
    background writer in the local single-consumer mode.
    """
    return bool(settings.AGENT_RUNTIME_SCHEDULER_ENABLED and not _is_sqlite())


def _knowledge_extraction_worker_allowed() -> bool:
    """The V2 master switch owns both SQLite and PostgreSQL consumers."""
    return bool(settings.KNOWLEDGE_V2_ENABLED)


def create_knowledge_extraction_worker(session_factory):
    from app.services.knowledge_extraction_worker import KnowledgeExtractionWorker

    return KnowledgeExtractionWorker(
        session_factory,
        poll_interval_seconds=settings.KNOWLEDGE_EXTRACTION_WORKER_POLL_INTERVAL_SECONDS,
        batch_size=settings.KNOWLEDGE_EXTRACTION_WORKER_BATCH_SIZE,
        max_attempts=settings.KNOWLEDGE_EXTRACTION_MAX_ATTEMPTS,
        lease_seconds=settings.KNOWLEDGE_EXTRACTION_LEASE_SECONDS,
        retry_base_seconds=settings.KNOWLEDGE_EXTRACTION_RETRY_BASE_SECONDS,
    )


def _knowledge_projection_worker_allowed() -> bool:
    """Run the projection worker when any rebuildable knowledge projection is enabled."""
    sparse_enabled = (
        str(settings.KNOWLEDGE_SPARSE_BACKEND or "reference").strip().casefold()
        != "reference"
    )
    return bool(
        settings.KNOWLEDGE_V2_ENABLED
        and (settings.KNOWLEDGE_EMBEDDING_ENABLED or sparse_enabled)
    )


def create_knowledge_projection_worker(session_factory):
    from app.services.knowledge_projection_worker import KnowledgeProjectionWorker

    return KnowledgeProjectionWorker(
        session_factory,
        poll_interval_seconds=settings.KNOWLEDGE_PROJECTION_WORKER_POLL_INTERVAL_SECONDS,
        batch_size=settings.KNOWLEDGE_PROJECTION_WORKER_BATCH_SIZE,
        max_attempts=settings.KNOWLEDGE_PROJECTION_MAX_ATTEMPTS,
        lease_seconds=settings.KNOWLEDGE_PROJECTION_LEASE_SECONDS,
        retry_base_seconds=settings.KNOWLEDGE_PROJECTION_RETRY_BASE_SECONDS,
    )


def create_agent_job_recovery_worker(session_factory):
    """Build the lease reaper used by both server and desktop runtimes."""
    from app.services.agent_job_recovery_service import AgentJobRecoveryWorker

    return AgentJobRecoveryWorker(
        session_factory,
        poll_interval_seconds=min(30.0, max(5.0, settings.AGENT_KERNEL_LEASE_SECONDS / 4)),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    _configure_app_logging()
    # 启动时初始化数据库
    await init_db()
    ensure_data_dirs()
    logger.info("数据库初始化完成")

    from app.database import async_session_maker
    from sqlalchemy import func, select
    from app.models.user import User
    async with async_session_maker() as _account_db:
        _total = int(await _account_db.scalar(select(func.count()).select_from(User)) or 0)
        if _total and not await _account_db.scalar(select(User.id).where(
            User.is_admin.is_(True), User.is_active.is_(True)).limit(1)):
            logger.warning("还没有管理员账号。运行 python -m app.cli.accounts promote <用户名> 指定一个。")

    # D4 disaster-recovery gate: a restored old SQL snapshot must NEVER
    # serve users already deleted according to the independent fsynced journal.
    from app.services.account_deletion_journal import assert_no_restored_accounts
    async with async_session_maker() as _restore_guard_db:
        await assert_no_restored_accounts(_restore_guard_db)

    # Restart-safe export jobs: only truly stale jobs are marked failed.
    # The main data export lifecycle is never started inside a GET request.
    from app.services.account_export import cleanup_exports
    try:
        await cleanup_exports(restart_recovery=True)
    except Exception as exc:
        logger.warning("账号导出清理启动检查失败: %s", safe_exception_summary(exc))

    async def _export_retention_loop():
        import asyncio
        while True:
            await asyncio.sleep(3600)
            try:
                await cleanup_exports(restart_recovery=True)
            except Exception as exc:
                logger.warning("账号导出文件清理失败: %s", safe_exception_summary(exc))

    import asyncio
    export_cleanup_task = asyncio.create_task(_export_retention_loop())

    # Pending D4 cleanup survives process crashes and dropped HTTP clients.
    # Never claim completion until SQL/files/all external projections verify.
    from app.services.account_deletion import (
        pending_deletions, resume_deletion, account_deletion_runner,
    )

    def _schedule_deletion_retries():
        from datetime import datetime, timezone
        for item in pending_deletions():
            until = item.get("next_retry_at")
            if until:
                try:
                    retry_at = datetime.fromisoformat(until.replace("Z", "+00:00"))
                    if retry_at > datetime.now(timezone.utc):
                        continue
                except (ValueError, TypeError):
                    # Invalid retry metadata must not block the durable intent.
                    pass
            did = item["deletion_id"]
            uid = item["user_id"]
            account_deletion_runner.submit(
                uid, lambda did=did: resume_deletion(did)
            )

    _schedule_deletion_retries()

    async def _deletion_retry_loop():
        while True:
            await asyncio.sleep(900)
            _schedule_deletion_retries()

    deletion_retry_task = asyncio.create_task(_deletion_retry_loop())

    outbox_worker = None
    external_connector_worker = None
    vault_scheduler_task = None
    note_diagnosis_task = None
    coach_tool_review_task = None
    upload_image_gc_task = None
    rag_bg_index_task = None
    agent_runtime_worker = None
    agent_job_recovery_worker = None
    knowledge_extraction_worker = None
    knowledge_projection_worker = None
    coach_idle_digest_worker = None
    memory_index_worker = None
    chapter_prep_worker = None
    app.state.chapter_prep_worker = None
    app.state.memory_index_worker = None
    app.state.coach_idle_digest_worker = None
    app.state.projection_outbox_worker = None
    app.state.external_connector_worker = None
    app.state.agent_runtime_worker = None
    app.state.agent_job_recovery_worker = None
    app.state.knowledge_extraction_worker = None
    app.state.knowledge_projection_worker = None

    # A process may have stopped between two durable Kernel steps. Reclaim
    # only expired leases; a still-live owner keeps renewing its own lease.
    try:
        from app.services.agent_job_recovery_service import recover_expired_agent_kernel_jobs, recover_stale_streaming_turns

        async with async_session_maker() as session:
            recovered = await recover_expired_agent_kernel_jobs(session)
            recovered_streams = await recover_stale_streaming_turns(session)
            if recovered or recovered_streams:
                await session.commit()
                logger.warning("已回收 %d 个租约过期的 AgentKernel 任务", recovered)
    except Exception as exc:
        logger.warning("AgentKernel 过期任务回收失败（不影响启动）: %s", safe_exception_summary(exc))

    # Decay stale episodic memories
    try:
        from app.services.memory_service import decay_episodic_memories
        async with async_session_maker() as session:
            decayed = await decay_episodic_memories(session)
            if decayed > 0:
                await session.commit()
                logger.info("已衰减 %d 条过期 episodic 记忆", decayed)
    except Exception as e:
        logger.warning("记忆衰减失败: %s", safe_exception_summary(e))

    # 初始化 RAG 服务
    if settings.RAG_ENABLED:
        try:
            from app.ai.rag_service import get_rag_service
            from app.models.material import Material
            from app.models.retrieval import RetrievalProjection
            from app.services.retrieval_projection_service import (
                RetrievalProjectionService,
                schedule_incompatible_vector_reset,
            )
            from sqlalchemy import select, func

            rag = get_rag_service()
            # A dimension mismatch seen by any request resets the shared
            # collection once, serialized with ingests, and flags projections.
            rag.set_incompatibility_handler(
                lambda: schedule_incompatible_vector_reset(async_session_maker, rag)
            )
            await rag.initialize()

            # Recover missing/stale manifests and interrupted deletes without
            # making startup depend on embeddings or a healthy vector store.
            status = await rag.get_status()
            async with async_session_maker() as check_session:
                material_count = int(
                    await check_session.scalar(
                        select(func.count()).select_from(Material).where(Material.content.is_not(None))
                    )
                    or 0
                )
                active_projection_count = int(
                    await check_session.scalar(
                        select(func.count()).select_from(RetrievalProjection).where(
                            RetrievalProjection.source_type == "material",
                            RetrievalProjection.status.in_(("ready", "degraded")),
                        )
                    )
                    or 0
                )
                stale_projection_count = int(await check_session.scalar(
                    select(func.count()).select_from(RetrievalProjection).join(Material,
                        (Material.id == RetrievalProjection.source_id) & (Material.user_id == RetrievalProjection.user_id))
                    .where(RetrievalProjection.source_type == "material",
                           RetrievalProjection.content_hash.is_distinct_from(Material.content_hash))
                ) or 0)
                recovery_count = int(
                    await check_session.scalar(
                        select(func.count()).select_from(RetrievalProjection).where(
                            RetrievalProjection.status.in_(("pending", "indexing", "failed", "deleting"))
                        )
                    )
                    or 0
                )
            if (
                active_projection_count < material_count
                or recovery_count > 0
                or stale_projection_count > 0
            ):
                import asyncio

                async def _bg_index():
                    try:
                        async with async_session_maker() as delete_session:
                            delete_service = RetrievalProjectionService(delete_session, rag=rag)
                            delete_result = await delete_session.execute(
                                select(RetrievalProjection).where(
                                    RetrievalProjection.last_operation == "forget",
                                    RetrievalProjection.status.in_(("failed", "deleting")),
                                )
                            )
                            pending_deletes = [
                                (int(row.user_id), int(row.source_id))
                                for row in delete_result.scalars().all()
                            ]
                            for owner_id, source_id in pending_deletes:
                                await delete_service.forget(owner_id, source_id)

                        if material_count == 0:
                            return

                        from sqlalchemy import and_, or_

                        batch_size = 20
                        last_material_id = 0
                        indexed = 0
                        degraded = 0
                        failed = 0
                        scanned = 0

                        while True:
                            async with async_session_maker() as batch_session:
                                batch_stmt = (
                                    select(Material)
                                    .outerjoin(
                                        RetrievalProjection,
                                        and_(
                                            RetrievalProjection.source_type == "material",
                                            RetrievalProjection.source_id == Material.id,
                                            RetrievalProjection.user_id == Material.user_id,
                                        ),
                                    )
                                    .where(
                                        Material.content.is_not(None),
                                        Material.id > last_material_id,
                                        or_(
                                            RetrievalProjection.id.is_(None),
                                            RetrievalProjection.status.notin_(("ready", "degraded")),
                                            RetrievalProjection.content_hash.is_distinct_from(Material.content_hash),
                                        ),
                                    )
                                    .order_by(Material.id.asc())
                                    .limit(batch_size)
                                )
                                mats = list((await batch_session.execute(batch_stmt)).scalars().all())
                                if not mats:
                                    break
                                if scanned == 0:
                                    logger.info("RAG 后台增量索引开始：检测到待补建/过期资料")
                                scanned += len(mats)
                                last_material_id = int(mats[-1].id)
                                service = RetrievalProjectionService(batch_session, rag=rag)
                                for mat in mats:
                                    try:
                                        mat_user_id = getattr(mat, "user_id", None)
                                        projection = await service.ingest(
                                            mat,
                                            user_id=mat_user_id,
                                            operation="rebuild",
                                            sync_vectors=rag.is_auto_vectorize_enabled(user_id=mat_user_id),
                                        )
                                        proj_status = projection.get("status")
                                        if proj_status == "ready":
                                            indexed += 1
                                        elif proj_status == "degraded":
                                            degraded += 1
                                        elif proj_status == "failed":
                                            failed += 1
                                    except Exception as item_error:
                                        failed += 1
                                        logger.warning(
                                            "RAG 后台索引跳过资料 id=%s title=%r：%s",
                                            mat.id,
                                            mat.title,
                                            safe_exception_summary(item_error),
                                        )
                        if scanned:
                            if failed:
                                logger.warning(
                                    "RAG 后台增量索引完成：成功 %d 份，SQL 降级 %d 份，失败 %d 份",
                                    indexed,
                                    degraded,
                                    failed,
                                )
                            else:
                                logger.info(
                                    "RAG 后台增量索引完成：成功 %d 份，SQL 降级 %d 份",
                                    indexed,
                                    degraded,
                                )
                    except Exception as e:
                        logger.warning(
                            "RAG 后台索引任务异常（不影响主流程）: %s",
                            safe_exception_summary(e),
                        )

                rag_bg_index_task = asyncio.create_task(_bg_index(), name="rag-bg-index")
        except Exception as e:
            logger.warning("RAG 服务初始化失败（不影响主流程）: %s", safe_exception_summary(e))

    try:
        # Start lifecycle workers only after startup maintenance and RAG
        # initialization have completed. The surrounding finally still closes
        # the DB if setup fails after this point.
        if settings.CHAPTER_PREP_WORKER_ENABLED and settings.ENVIRONMENT.lower() not in {"test", "testing"}:
            from app.services.chapter_prep_worker import ChapterPrepWorker
            chapter_prep_worker = ChapterPrepWorker(
                async_session_maker, poll_interval_seconds=settings.CHAPTER_PREP_POLL_SECONDS,
                idle_seconds=settings.CHAPTER_PREP_IDLE_SECONDS,
            )
            app.state.chapter_prep_worker = chapter_prep_worker
            chapter_prep_worker.start()
        agent_job_recovery_worker = create_agent_job_recovery_worker(async_session_maker)
        app.state.agent_job_recovery_worker = agent_job_recovery_worker
        agent_job_recovery_worker.start()
        if settings.MEMORY_SEMANTIC_ENABLED and settings.ENVIRONMENT.lower() not in {"test", "testing"}:
            from app.services.memory_index_worker import MemoryIndexWorker
            memory_index_worker = MemoryIndexWorker(async_session_maker)
            app.state.memory_index_worker = memory_index_worker
            memory_index_worker.start()
        scan_idle_digests = _coach_idle_digest_worker_allowed()
        if settings.COACH_IDLE_DIGEST_ENABLED:
            from app.services.coach_idle_digest_worker import (
                CoachIdleDigestWorker,
                register_idle_digest_worker,
            )
            coach_idle_digest_worker = CoachIdleDigestWorker(
                async_session_maker, interval=settings.COACH_IDLE_DIGEST_POLL_SECONDS,
                retry_only=not scan_idle_digests,
            )
            app.state.coach_idle_digest_worker = coach_idle_digest_worker
            app.state.trigger_recovery_wakeup = lambda reason="wakeup": coach_idle_digest_worker.trigger_wakeup(reason)
            register_idle_digest_worker(coach_idle_digest_worker)
            coach_idle_digest_worker.start()
            coach_idle_digest_worker.trigger_wakeup("startup")
            logger.info('Conversation digest scheduler started retry_only=%s', not scan_idle_digests)
        else:
            app.state.trigger_recovery_wakeup = lambda reason="wakeup": False
        if _outbox_worker_allowed():
            outbox_worker = create_projection_outbox_worker(async_session_maker)
            app.state.projection_outbox_worker = outbox_worker
            outbox_worker.start()
            logger.info("projection outbox worker started worker_id=%s", outbox_worker.worker_id)
        if settings.EXTERNAL_CONNECTOR_WORKER_ENABLED:
            external_connector_worker = create_external_connector_worker(async_session_maker)
            app.state.external_connector_worker = external_connector_worker
            external_connector_worker.start()
            logger.info("external connector inbox worker started")
        if settings.OBSIDIAN_SCHEDULE_ENABLED and settings.OBSIDIAN_SCHEDULE_ROOT.strip():
            from app.services.obsidian_schedule_service import run_scheduler

            vault_scheduler_task = asyncio.create_task(run_scheduler(async_session_maker))
        if settings.ENVIRONMENT.lower() not in {"test", "testing"}:
            from app.services.note_diagnosis_service import run_note_diagnosis_scheduler
            from app.services.coach_tool_review_service import run_coach_tool_review_scheduler
            from app.services.upload_image_gc_service import run_upload_image_gc_scheduler

            note_diagnosis_task = asyncio.create_task(run_note_diagnosis_scheduler(async_session_maker))
            logger.info("nightly note diagnosis scheduler started")
            coach_tool_review_task = asyncio.create_task(run_coach_tool_review_scheduler(async_session_maker))
            logger.info("coach daily tool self-review scheduler started")
            upload_image_gc_task = asyncio.create_task(run_upload_image_gc_scheduler(async_session_maker))
            logger.info("upload image orphan GC scheduler started")
        if _agent_runtime_worker_allowed():
            from app.services.agent_runtime_worker import AgentRuntimeWorker

            agent_runtime_worker = AgentRuntimeWorker(
                async_session_maker,
                poll_interval_seconds=settings.AGENT_RUNTIME_POLL_INTERVAL_SECONDS,
                batch_size=settings.AGENT_RUNTIME_BATCH_SIZE,
                user_interval_seconds=settings.AGENT_RUNTIME_USER_INTERVAL_SECONDS,
                retry_interval_seconds=settings.AGENT_RUNTIME_RETRY_INTERVAL_SECONDS,
                user_timeout_seconds=settings.AGENT_RUNTIME_USER_TIMEOUT_SECONDS,
            )
            app.state.agent_runtime_worker = agent_runtime_worker
            agent_runtime_worker.start()
            logger.info("agent runtime worker started")
        if _knowledge_extraction_worker_allowed():
            knowledge_extraction_worker = create_knowledge_extraction_worker(async_session_maker)
            app.state.knowledge_extraction_worker = knowledge_extraction_worker
            knowledge_extraction_worker.start()
            logger.info("knowledge extraction worker started")
        if _knowledge_projection_worker_allowed():
            knowledge_projection_worker = create_knowledge_projection_worker(async_session_maker)
            app.state.knowledge_projection_worker = knowledge_projection_worker
            knowledge_projection_worker.start()
            logger.info(
                "knowledge projection worker started worker_id=%s",
                knowledge_projection_worker.worker_id,
            )
        if settings.MCP_ENABLED:
            from app.mcp.server import mcp_lifespan

            async with mcp_lifespan(app, settings, async_session_maker):
                yield
        else:
            yield
    finally:
        if memory_index_worker is not None:
            await memory_index_worker.stop()
        if vault_scheduler_task is not None:
            vault_scheduler_task.cancel()
            await asyncio.gather(vault_scheduler_task, return_exceptions=True)
        if note_diagnosis_task is not None:
            note_diagnosis_task.cancel()
            await asyncio.gather(note_diagnosis_task, return_exceptions=True)
        if coach_tool_review_task is not None:
            coach_tool_review_task.cancel()
            await asyncio.gather(coach_tool_review_task, return_exceptions=True)
        if upload_image_gc_task is not None:
            upload_image_gc_task.cancel()
            await asyncio.gather(upload_image_gc_task, return_exceptions=True)
        if rag_bg_index_task is not None:
            rag_bg_index_task.cancel()
            await asyncio.gather(rag_bg_index_task, return_exceptions=True)
        deletion_retry_task.cancel()
        export_cleanup_task.cancel()
        await asyncio.gather(deletion_retry_task, export_cleanup_task, return_exceptions=True)
        # Request-detached work (chat enrichment, material vectorization) uses
        # the database; let it finish briefly before workers and the engine stop.
        try:
            from app.services.background_runner import drain_background_runners

            await drain_background_runners(timeout=BACKGROUND_DRAIN_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.warning("后台任务收尾失败: %s", safe_exception_summary(exc))
        if chapter_prep_worker is not None:
            try:
                await chapter_prep_worker.stop()
                logger.info("chapter prep worker stopped")
            except Exception as exc:
                logger.warning("chapter prep worker shutdown failed: %s", safe_exception_summary(exc))
        if coach_idle_digest_worker is not None:
            try:
                from app.services.coach_idle_digest_worker import register_idle_digest_worker
                register_idle_digest_worker(None)
                await coach_idle_digest_worker.stop()
            except Exception as exc:
                logger.warning('idle digest worker shutdown failed: %s', safe_exception_summary(exc))
        if knowledge_projection_worker is not None:
            try:
                await knowledge_projection_worker.stop()
                logger.info("knowledge projection worker stopped")
            except Exception as exc:
                logger.warning(
                    "knowledge projection worker shutdown failed: %s",
                    safe_exception_summary(exc),
                )
        if knowledge_extraction_worker is not None:
            try:
                await knowledge_extraction_worker.stop()
                logger.info("knowledge extraction worker stopped")
            except Exception as exc:
                logger.warning("knowledge extraction worker shutdown failed: %s", safe_exception_summary(exc))
        if agent_job_recovery_worker is not None:
            try:
                await agent_job_recovery_worker.stop()
                logger.info("agent job recovery worker stopped")
            except Exception as exc:
                logger.warning("agent job recovery worker shutdown failed: %s", safe_exception_summary(exc))
        if agent_runtime_worker is not None:
            try:
                await agent_runtime_worker.stop()
                logger.info("agent runtime worker stopped")
            except Exception as exc:
                logger.warning("agent runtime worker shutdown failed: %s", safe_exception_summary(exc))
        if external_connector_worker is not None:
            try:
                await external_connector_worker.stop()
            except Exception as exc:
                logger.warning("external connector worker shutdown failed error_type=%s", type(exc).__name__)
        if outbox_worker is not None:
            try:
                await outbox_worker.stop()
                logger.info("projection outbox worker stopped worker_id=%s", outbox_worker.worker_id)
            except Exception as exc:
                logger.warning("projection outbox worker shutdown failed: %s", safe_exception_summary(exc))
        # 关闭时清理资源
        await close_db()
        logger.info("应用关闭，数据库连接已关闭")


# 创建 FastAPI 应用（生产非调试模式默认关闭 OpenAPI/Swagger 暴露）
_hide_api_docs = settings.ENVIRONMENT.lower() in {"prod", "production"} and not settings.DEBUG
app = FastAPI(
    title="Maieutor API",
    description="AI 驱动的个性化学习教练 API",
    version=settings.APP_VERSION,
    docs_url=None if _hide_api_docs else "/docs",
    redoc_url=None if _hide_api_docs else "/redoc",
    openapi_url=None if _hide_api_docs else "/openapi.json",
    lifespan=lifespan,
)

# Starlette executes the last registered middleware first. Keep CORS outside
# early 429/413 responses, and let preflight terminate before rate limiting.
# Keep the ASGI size limiter inside BaseHTTP rate limiting so receive errors
# reach FastAPI's exception handlers without a BaseHTTP task-group wrapper.
app.add_middleware(RequestSizeLimitMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SecurityHeadersMiddleware)


# Pydantic 422 验证错误 → 用户友好的中文提示
_FIELD_LABELS = {
    "username": "用户名",
    "email": "邮箱",
    "password": "密码",
}


from sqlalchemy.orm.exc import StaleDataError


@app.exception_handler(StaleDataError)
async def sync_conflict_exception_handler(request: Request, exc: StaleDataError):
    return JSONResponse(status_code=409, content={"detail": {
        "code": "SYNC_CONFLICT", "message": "资源已被其他设备修改，请重新同步",
    }})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = []
    for err in exc.errors():
        loc = err.get("loc", [])
        field = loc[-1] if loc else ""
        label = _FIELD_LABELS.get(field, field)
        msg = err.get("msg", "")
        # Translate common Pydantic messages
        if "missing" in msg.lower():
            msg = "此字段为必填项"
        elif "not a valid email" in msg.lower() or "email" in msg.lower():
            msg = "请输入有效的邮箱地址"
        elif "at least" in msg.lower():
            msg = msg.replace("ensure this value has at least", "长度不能少于").replace("characters", "个字符")
        errors.append(f"{label}：{msg}" if label else msg)
    detail = "；".join(errors) if errors else "请求参数校验失败"
    return JSONResponse(status_code=422, content={"detail": detail})


async def root():
    """根路径"""
    return {
        "message": "Maieutor API",
        "version": settings.APP_VERSION,
        "docs": "/docs"
    }


@app.get("/health")
async def health():
    """Public liveness/essential worker status; no internal queue telemetry."""
    checks = (
        ("projection_outbox_worker", _outbox_worker_allowed()),
        ("external_connector_worker", settings.EXTERNAL_CONNECTOR_WORKER_ENABLED),
        ("agent_runtime_worker", _agent_runtime_worker_allowed()),
        ("knowledge_extraction_worker", _knowledge_extraction_worker_allowed()),
        ("knowledge_projection_worker", _knowledge_projection_worker_allowed()),
        ("chapter_prep_worker", settings.CHAPTER_PREP_WORKER_ENABLED
         and settings.ENVIRONMENT.lower() not in {"test", "testing"}),
    )
    healthy = True
    for name, required in checks:
        if not required:
            continue
        worker = getattr(app.state, name, None)
        try:
            snapshot = worker.snapshot() if worker is not None else {}
            running = bool(snapshot.get("running") and snapshot.get("healthy", True))
        except Exception:
            running = False
        if not running:
            healthy = False
    return {"status": "ok" if healthy else "degraded"}


@app.get("/health/live")
async def health_live():
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready():
    from fastapi.responses import JSONResponse
    state = await health()
    return JSONResponse(state, status_code=200 if state["status"] == "ok" else 503)


# 引入路由
from app.routers import materials, pomodoro, rag, plans, ai_settings, chat, conversations, chat_projects, wrong_questions, review, goals, study_sessions, memory, notes, learning, images, obsidian_import, auth, motivation, profile, prompt_templates, analytics, interventions, anki, system, agent, agent_memory, coach, concepts, learner_model, knowledge, outbox_operations

from app.routers import plan_proposals
from app.routers import sync as sync_router
from app.routers import external_connectors, personal_access_tokens

app.include_router(sync_router.router, prefix="/api/sync", tags=["离线同步"])
app.include_router(external_connectors.router, prefix="/api/connectors", tags=["外部连接"])
app.include_router(personal_access_tokens.router, prefix="/api/oauth", tags=["已连接应用"])
app.include_router(auth.router, prefix="/api/auth", tags=["认证"])
from app.routers import admin as account_admin
app.include_router(account_admin.router, prefix="/api/admin", tags=["用户管理"])
from app.routers import account as account_router
app.include_router(account_router.router, prefix="/api/account", tags=["账号数据"])

from app.routers import folder_mindmaps, material_ocr
app.include_router(folder_mindmaps.router, prefix="/api/materials", tags=["文件夹思维导图与资料角色"])
app.include_router(material_ocr.router, prefix="/api/materials", tags=["扫描 PDF 视觉识别"])
app.include_router(materials.router, prefix="/api/materials", tags=["资料管理"])
app.include_router(pomodoro.router, prefix="/api/pomodoro", tags=["番茄钟"])
app.include_router(rag.router, prefix="/api/rag", tags=["RAG 知识库"])
app.include_router(plans.router, prefix="/api/plans", tags=["日历/计划"])
app.include_router(ai_settings.router, prefix="/api/ai-settings", tags=["AI 设置"])
from app.routers import ai_issues
app.include_router(ai_issues.router, prefix="/api/ai/issues", tags=["AI 问题"])
app.include_router(chat.router, prefix="/api/chat", tags=["AI 对话"])
from app.routers import execution_runs
app.include_router(execution_runs.router, prefix="/api/chat", tags=["Agent 执行历史"])
from app.routers import execution_resume
app.include_router(execution_resume.router, prefix="/api/chat", tags=["Agent 安全恢复执行"])
from app.routers import chat_skills
app.include_router(chat_skills.router, prefix="/api/chat-skills", tags=["聊天技能"])
from app.routers import side_threads
app.include_router(side_threads.router, prefix="/api/side-threads", tags=["临时追问小窗"])
app.include_router(conversations.router, prefix="/api/conversations", tags=["对话管理"])
app.include_router(chat_projects.router, prefix="/api/chat-projects", tags=["对话项目"])
app.include_router(wrong_questions.router, prefix="/api/wrong-questions", tags=["错题本/复习"])
app.include_router(review.router, prefix="/api/review", tags=["复习计划"])
app.include_router(goals.router, prefix="/api/goals", tags=["目标/任务"])
app.include_router(study_sessions.router, prefix="/api/study-sessions", tags=["学习会话"])
app.include_router(memory.router, prefix="/api/memory", tags=["AI记忆"])
app.include_router(notes.router, prefix="/api/notes", tags=["笔记"])
app.include_router(learning.router, prefix="/api/learning", tags=["学习驾驶舱"])
from app.routers import interview_assessments
app.include_router(interview_assessments.router, prefix="/api/learning", tags=["面试检测与补学记录"])
from app.routers import learning_handoffs, learning_outcomes
app.include_router(learning_handoffs.router, prefix="/api/learning", tags=["学习交接卡"])
app.include_router(learning_outcomes.router, prefix="/api/learning", tags=["目标驱动学习验收与延迟复测"])
from app.routers import chapter_quiz, daily_feedback
app.include_router(chapter_quiz.router, tags=["章节小测"])
app.include_router(daily_feedback.router, prefix="/api/learning", tags=["学习反馈"])
app.include_router(plan_proposals.router, prefix="/api/plan-proposals", tags=["学习方案"])
app.include_router(images.router, prefix="/api/images", tags=["图片上传"])
app.include_router(obsidian_import.router, prefix="/api/obsidian", tags=["Obsidian 导入"])
app.include_router(motivation.router, prefix="/api/motivation", tags=["今日激励"])
app.include_router(interventions.router, prefix="/api/interventions", tags=["主动干预"])
app.include_router(agent.router, prefix="/api/agent", tags=["自主学习 Agent"])
app.include_router(agent_memory.router, prefix="/api/agent/memory", tags=["Agent 记忆"])
app.include_router(coach.router, prefix="/api/coach", tags=["自主 Coach"])
app.include_router(profile.router, prefix="/api/profile", tags=["用户画像"])
app.include_router(prompt_templates.router, prefix="/api/prompts", tags=["Prompt 模板"])
app.include_router(analytics.router, prefix="/api/analytics", tags=["数据分析"])
app.include_router(anki.router, prefix="/api/anki", tags=["Anki记忆卡"])
app.include_router(system.router, prefix="/api/system", tags=["系统"])
app.include_router(concepts.router, prefix="/api/concepts", tags=["概念图谱"])
app.include_router(knowledge.router, prefix="/api/knowledge", tags=["Claim 抽取"])
app.include_router(learner_model.router, prefix="/api/learner-model", tags=["学习者模型"])
from app.routers import learning_roadmaps, adaptive_learning, anchor_cases
app.include_router(learning_roadmaps.router, prefix="/api/learning-roadmaps", tags=["学习路线图"])
app.include_router(anchor_cases.router, prefix="/api/anchor-cases", tags=["主线演进案例"])
app.include_router(adaptive_learning.router, prefix="/api", tags=["自适应学习日程"])
from app.routers import coach_answer_feedback
app.include_router(coach_answer_feedback.router, prefix="/api/learner-model", tags=["练习反馈"])
app.include_router(outbox_operations.router, prefix="/internal/outbox")
from app.routers import understanding
app.include_router(understanding.router, prefix="/api/understanding", tags=["阶段性理解"])
from app.routers import external_chat
app.include_router(external_chat.router, prefix="/api/external-chat", tags=["ChatGPT 同步"])
from app.routers import notifications
app.include_router(notifications.router, prefix="/api/notifications", tags=["通知"])
from app.routers import today as today_router
app.include_router(today_router.router, prefix="/api/today", tags=["今日主行动"])


ensure_data_dirs()


def _normalise_material_upload_path(file_path: str, uploads_root: Path) -> Path | None:
    """Return a stored material path relative to ``uploads_root`` when safe.

    Material rows have historically stored an absolute path, a project-relative
    ``data/uploads/...`` path, an ``uploads/...`` path, or just a filename.
    Resolve each supported representation and accept it only if it stays under
    the current uploads root.
    """
    try:
        stored_path = Path(file_path)
    except (TypeError, ValueError):
        return None

    if stored_path.is_absolute():
        candidates = (stored_path,)
    elif stored_path.parts[:2] == ("data", "uploads"):
        candidates = (uploads_root.joinpath(*stored_path.parts[2:]),)
    elif stored_path.parts[:1] == ("uploads",):
        candidates = (uploads_root.joinpath(*stored_path.parts[1:]),)
    else:
        candidates = (
            get_project_root() / stored_path,
            uploads_root / stored_path,
        )

    for candidate in candidates:
        try:
            return candidate.resolve().relative_to(uploads_root)
        except (OSError, RuntimeError, ValueError):
            continue
    return None


async def _is_upload_owned_by_user(session, user_id: int, relative_path) -> bool:
    """Return whether an upload path belongs to the requesting user.

    User image directories are authoritative. Legacy ``images/{filename}``
    files have no ownership metadata and therefore fail closed. Material files
    are authorized only when their normalized stored path exactly matches the
    requested path; filename suffix matching would permit collisions.
    """
    from sqlalchemy import select

    from app.models.material import Material

    parts = relative_path.parts
    if parts and parts[0] == "images":
        return len(parts) >= 3 and parts[1] == str(user_id)

    if not parts:
        return False

    uploads_root = get_uploads_dir().resolve()
    result = await session.execute(
        select(Material.file_path).where(Material.user_id == user_id)
    )
    return any(
        _normalise_material_upload_path(file_path, uploads_root) == relative_path
        for file_path in result.scalars()
        if file_path
    )


@app.get("/api/uploads/{file_path:path}")
async def get_uploaded_file(file_path: str, request: Request):
    """Serve uploaded files only to their owner (authenticated + ownership bound)."""
    from urllib.parse import unquote

    from fastapi import HTTPException, status

    from app.auth import get_user_from_token
    from app.database import async_session_maker

    auth_header = request.headers.get("Authorization", "")
    token = auth_header.split(" ", 1)[1].strip() if auth_header.lower().startswith("bearer ") else ""
    if not token:
        token = request.cookies.get(settings.AUTH_COOKIE_NAME, "")

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未提供访问令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Authenticate BEFORE probing the path, including existence or traversal.
    # Anonymous/bad-token requests must all return 401, without disclosing
    # whether an arbitrary uploaded filename exists.
    async with async_session_maker() as session:
        user = await get_user_from_token(token, session)
        uploads_root = get_uploads_dir().resolve()
        target = (uploads_root / unquote(file_path)).resolve()
        try:
            relative = target.relative_to(uploads_root)
        except ValueError:
            raise HTTPException(status_code=404, detail="文件不存在")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        owned = await _is_upload_owned_by_user(session, int(user.id), relative)

    if not owned:
        # 与不存在同样返回 404，避免泄露他人文件是否存在
        raise HTTPException(status_code=404, detail="文件不存在")

    # Touch active user images at most once per day so actively displayed legacy
    # client-side wallpapers stay protected from orphan GC.
    if relative.parts[:1] == ("images",):
        try:
            st = target.stat()
            if time.time() - st.st_mtime > 86400:
                os.utime(target, None)
        except OSError:
            pass

    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    media_type = None
    if target.suffix.lower() == ".svg":
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        media_type = "image/svg+xml"
    return FileResponse(target, media_type=media_type, headers=headers)


def _resolve_frontend_dist_dir():
    configured = (settings.FRONTEND_DIST_DIR or "").strip()
    if configured:
        configured_path = Path(configured)
        if configured_path.is_absolute():
            return configured_path.resolve()
        return (get_project_root() / configured_path).resolve()
    return (get_project_root() / "frontend" / "dist").resolve()


if settings.MCP_ENABLED:
    from app.database import async_session_maker
    from app.mcp.oauth import mount_oauth
    from app.mcp.server import mount_mcp

    mount_oauth(app, settings)
    mount_mcp(app, settings, async_session_maker)

if not (settings.SERVE_FRONTEND and register_frontend_static(app, _resolve_frontend_dist_dir())):
    app.get("/")(root)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG
    )
