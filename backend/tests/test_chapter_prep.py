"""Native PDF preparation, priority changes, recovery and consumer contracts."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import event, func, select, text, create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models
from app.ai.factory import AIProviderFactory
from app.database import Base
from app.models.material import Chapter, ChapterPrepJob, Material
from app.models.retrieval import RetrievalProjectionChunk
from app.models.user import User
from app.services import material_service
from app.services.chapter_prep_service import schedule_chapter_prefetch
from app.services.chapter_prep_worker import ChapterPrepWorker
from app.services.material_retrieval_backend import KeywordMaterialRetrievalBackend, MaterialSearchScope
from app.services.retrieval_projection_service import RetrievalProjectionService
from app.utils.utc import utc_now_db
from tests.test_phase2_materials_workspace import _create_text_pdf_with_bookmarks


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch, request):
    monkeypatch.setenv("MNEMOX_DATA_DIR", str(tmp_path))
    # Background and foreground preparation alike must be model-free.
    ai = AsyncMock(side_effect=AssertionError("PDF preparation must not call an AI provider"))
    monkeypatch.setattr(AIProviderFactory, "create_provider", ai)
    schema = None
    if getattr(request, "param", "sqlite") == "postgresql":
        url = os.environ.get("CHAPTER_PREP_TEST_PG_URL")
        if not url:
            pytest.skip("isolated PostgreSQL URL required")
        schema = "chapter_qa_" + uuid.uuid4().hex
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        await admin.dispose()
        engine = create_async_engine(url, execution_options={"schema_translate_map": {None: schema}},
            connect_args={"server_settings": {
            "search_path": f"{schema}, public", "timezone": "UTC"}})
    else:
        engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "chapter.db"))
        @event.listens_for(engine.sync_engine, "connect")
        def configure(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    pdf = uploads / "book.pdf"
    _create_text_pdf_with_bookmarks(pdf, [f"chapter{i // 10 + 1} uniquechapter{i // 10 + 1} page {i + 1} " * 5
        for i in range(40)], [(f"Chapter {i + 1}", i * 10) for i in range(4)])
    async with factory.begin() as db:
        owner = User(username="chapter-owner", email="chapter-owner@example.invalid", hashed_password="h")
        other = User(username="chapter-other", email="chapter-other@example.invalid", hashed_password="h")
        db.add_all([owner, other])
        await db.flush()
        material = Material(user_id=owner.id, title="Book", file_type="pdf", file_path="uploads/book.pdf",
                            content="6000-char upload preview", content_status="partial", outline_status="ready",
                            page_count=40, pdf_text_layer=True)
        db.add(material)
        await db.flush()
        chapters = [Chapter(material_id=material.id, title=f"Chapter {i + 1}", content_status="pending",
                    page_start=i * 10 + 1, page_end=(i + 1) * 10, order_index=i) for i in range(4)]
        db.add_all(chapters)
        await db.flush()
        values = SimpleNamespace(factory=factory, engine=engine, uid=owner.id, other=other.id,
                    mid=material.id, chapters=[ch.id for ch in chapters], pdf=pdf, tmp=tmp_path, ai=ai)
    try:
        yield values
        ai.assert_not_awaited()
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


async def jobs(env):
    async with env.factory() as db:
        return {row.chapter_id: (row.priority, row.status, row.attempts) for row in
                (await db.scalars(select(ChapterPrepJob).where(ChapterPrepJob.material_id == env.mid))).all()}


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_atomic_jump_demotes_old_priorities_and_follows_route(env):
    a, b, c, d = env.chapters
    async with env.factory() as db:
        material = await db.get(Material, env.mid)
        material.dynamic_roadmap_json = json.dumps({"steps": [
            {"chapter_id": a}, {"chapter_id": d}, {"chapter_id": b, "skippable": True}, {"chapter_id": c}]})
        result = await schedule_chapter_prefetch(db, env.mid, a, user_id=env.uid)
        assert result["prefetch_chapter_ids"] == [d, c]
    first = await jobs(env)
    assert [first[cid][0] for cid in (a, b, c, d)] == [0, 50, 11, 10]
    async with env.factory() as db:
        result = await schedule_chapter_prefetch(db, env.mid, d, user_id=env.uid)
        assert result["prefetch_chapter_ids"] == [c]
        await schedule_chapter_prefetch(db, env.mid, d, user_id=env.uid)
    second = await jobs(env)
    assert [second[cid][0] for cid in (a, b, c, d)] == [50, 50, 10, 0]
    assert len(second) == 4


@pytest.mark.asyncio
async def test_order_fallback_skips_ready_chapters_and_schedules_idle_remainder(env):
    async with env.factory() as db:
        ready = await db.get(Chapter, env.chapters[1])
        ready.content, ready.content_status = "already prepared", "ready"
        result = await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        assert result["prefetch_chapter_ids"] == env.chapters[2:]
    state = await jobs(env)
    assert env.chapters[1] not in state


@pytest.mark.asyncio
async def test_scans_have_only_user_triggered_p0_and_no_background_claim(env):
    async with env.factory() as db:
        material = await db.get(Material, env.mid)
        material.pdf_text_layer, material.outline_status = False, "scanned"
        result = await schedule_chapter_prefetch(db, env.mid, env.chapters[2], user_id=env.uid)
        assert result["automatic"] is False
    assert list(await jobs(env)) == [env.chapters[2]]
    assert await ChapterPrepWorker(env.factory)._claim_one(foreground=False) is None


@pytest.mark.asyncio
async def test_unknown_text_probe_fails_closed(env, monkeypatch):
    from app.utils import file_extract
    monkeypatch.setattr(file_extract, "extract_pdf_toc_fast_isolated",
                        lambda *a: {"is_scanned": True})
    async with env.factory() as db:
        material = await db.get(Material, env.mid)
        material.pdf_text_layer = None
        result = await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        assert result["automatic"] is False
    assert len(await jobs(env)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_singleflight_extracts_only_target_pages_and_indexes_figures(env, monkeypatch):
    from app.utils import file_extract
    calls, images = [], []
    original = material_service.extract_pdf_page_range_isolated
    def extract(path, start, end):
        calls.append((start, end))
        return original(path, start, end)
    def figures(path, assets, start, end):
        images.append((start, end))
        target = assets / "pdf_images/p22_img1.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (100, 100), "red").save(target)
        return [{"page": 22, "rel_path": "pdf_images/p22_img1.png", "alt": "chapter figure"}]
    monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", extract)
    monkeypatch.setattr(file_extract, "extract_pdf_chapter_images_isolated", figures)
    async def load():
        async with env.factory() as db:
            return await material_service.MaterialService(db).ensure_chapter_content(
                env.mid, env.chapters[2], user_id=env.uid)
    one, two = await asyncio.gather(load(), load())
    assert calls == [(21, 24), (25, 28), (29, 30)]
    assert images == [(21, 30)]
    assert sum(item["extracted_now"] for item in (one, two)) == 1
    assert "uniquechapter3" in one["content"] and "uniquechapter1" not in one["content"]
    assert one["content"].count("pdf_images/p22_img1.png") == 1
    async with env.factory() as db:
        chunks = (await db.scalars(select(RetrievalProjectionChunk))).all()
        assert chunks and all(row.chapter_id == env.chapters[2] for row in chunks)
        assert all(row.page_start == 21 and row.page_end == 30 for row in chunks)
        assert any("pdf_images/p22_img1.png" in row.text for row in chunks)
        backend = KeywordMaterialRetrievalBackend(db)
        hit = await backend.search("uniquechapter3", scope=MaterialSearchScope(user_id=env.uid), top_k=3)
        assert hit and "uniquechapter3" in hit[0].text
        assert not await backend.search("uniquechapter3", scope=MaterialSearchScope(user_id=env.other), top_k=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_incremental_rows_survive_other_chapters_completion_and_rebuild(env):
    async with env.factory() as db:
        service = material_service.MaterialService(db)
        await service.ensure_chapter_content(env.mid, env.chapters[2], user_id=env.uid)
        ids = list((await db.scalars(select(RetrievalProjectionChunk.id).where(
            RetrievalProjectionChunk.chapter_id == env.chapters[2]))).all())
        for cid in (env.chapters[0], env.chapters[3], env.chapters[1]):
            await service.ensure_chapter_content(env.mid, cid, user_id=env.uid)
        material = await db.get(Material, env.mid)
        assert material.content_status == "extracted"
        assert all(f"uniquechapter{i}" in material.content for i in range(1, 5))
        assert ids == list((await db.scalars(select(RetrievalProjectionChunk.id).where(
            RetrievalProjectionChunk.chapter_id == env.chapters[2]))).all())
        for i in range(1, 5):
            assert await KeywordMaterialRetrievalBackend(db).search(f"uniquechapter{i}",
                scope=MaterialSearchScope(user_id=env.uid), top_k=3)
        await RetrievalProjectionService(db).ingest(material, user_id=env.uid, force=True)
        assert set((await db.scalars(select(RetrievalProjectionChunk.chapter_id))).all()) == set(env.chapters)


@pytest.mark.asyncio
async def test_preparing_a_chapter_does_not_hide_a_fully_loaded_documents_other_text(env):
    async with env.factory() as db:
        material = Material(user_id=env.uid, title="Complete document", file_type="md",
            content="firstchapter topic then untouchedtailtoken other topic", content_status="extracted")
        db.add(material)
        await db.flush()
        chapter = Chapter(material_id=material.id, title="First", content="firstchapter topic", content_status="ready")
        db.add(chapter)
        await db.commit()
        await RetrievalProjectionService(db).ingest(material, user_id=env.uid, sync_vectors=False)
        await material_service.MaterialService(db).ensure_chapter_content(material.id, chapter.id, user_id=env.uid)
        scope = MaterialSearchScope(user_id=env.uid, material_ids=(material.id,))
        assert await KeywordMaterialRetrievalBackend(db).search("untouchedtailtoken", scope=scope)
        await RetrievalProjectionService(db).ingest(material, user_id=env.uid, force=True)
        assert await KeywordMaterialRetrievalBackend(db).search("untouchedtailtoken", scope=scope)


@pytest.mark.asyncio
async def test_300_page_pdf_jump_extracts_only_the_last_ten_pages(env, monkeypatch):
    _create_text_pdf_with_bookmarks(env.pdf,
        [f"longbook page {i + 1} latechaptertoken " * 5 for i in range(300)],
        [("Long book", 0), ("Late chapter", 290)])
    calls = []
    original = material_service.extract_pdf_page_range_isolated
    def extract(path, start, end):
        calls.append((start, end))
        return original(path, start, end)
    monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", extract)
    async with env.factory() as db:
        chapter = await db.get(Chapter, env.chapters[3])
        chapter.page_start, chapter.page_end = 291, 300
        (await db.get(Material, env.mid)).page_count = 300
        await db.commit()
        result = await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, chapter.id, user_id=env.uid)
    assert calls == [(291, 294), (295, 298), (299, 300)]
    assert "page 300 " in result["content"] and "page 1 " not in result["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_expired_lease_recovery_and_old_owner_cannot_complete(env):
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
    first, second = ChapterPrepWorker(env.factory), ChapterPrepWorker(env.factory)
    old = await first._claim_one(foreground=True)
    async with env.factory.begin() as db:
        row = await db.get(ChapterPrepJob, old[0])
        row.lease_expires_at = utc_now_db() - timedelta(seconds=1)
    new = await second._claim_one(foreground=True)
    assert old[0] == new[0] and old[1] != new[1]
    await first._finish(old, "ready")
    async with env.factory() as db:
        row = await db.get(ChapterPrepJob, old[0])
        assert row.status == "running" and row.lease_owner == new[1] and row.attempts == 2
    await second._finish(new, "ready")


@pytest.mark.asyncio
async def test_heartbeats_keep_long_job_owned_and_shutdown_releases_lease(env, monkeypatch):
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
    worker = ChapterPrepWorker(env.factory, lease_seconds=3)
    entered = asyncio.Event()
    async def slow(*args):
        entered.set()
        await asyncio.sleep(30)
        return "ready"
    monkeypatch.setattr(worker, "_prepare", slow)
    task = asyncio.create_task(worker.run_once())
    await entered.wait()
    await asyncio.sleep(3.2)
    assert await ChapterPrepWorker(env.factory)._claim_one(foreground=True) is None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert (await jobs(env))[env.chapters[0]][1:] == ("queued", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_reserved_p0_lane_and_running_prefetch_preemption(env, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def extract(path, start, end):
        if start == 11:
            entered.set()
            assert release.wait(8), "test prefetch was not released"
        return f"[第 {start} 页] uniquechapter{(start - 1) // 10 + 1} native text"
    monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", extract)
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        current = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.priority == 0))
        current.status = "ready"
        await db.commit()
    worker = ChapterPrepWorker(env.factory)
    speculative = asyncio.create_task(worker.run_once(foreground=False))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        async with env.factory() as db:
            await schedule_chapter_prefetch(db, env.mid, env.chapters[3], user_id=env.uid)
        await asyncio.wait_for(worker.run_once(foreground=True), timeout=5)
        assert not speculative.done()
        assert (await jobs(env))[env.chapters[3]][1] == "ready"
    finally:
        release.set()
        await speculative
    assert (await jobs(env))[env.chapters[1]] == (50, "queued", 0)


@pytest.mark.asyncio
async def test_foreground_requeues_stale_ready_job_and_failed_attempts_are_bounded(env, monkeypatch):
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        job = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.priority == 0))
        job.status = "ready"
        await db.commit()
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
    assert (await jobs(env))[env.chapters[0]][1] == "queued"
    worker = ChapterPrepWorker(env.factory, max_attempts=2)
    async def fail(*args):
        raise RuntimeError("local parser unavailable")
    monkeypatch.setattr(worker, "_prepare", fail)
    for _ in range(2):
        async with env.factory.begin() as db:
            job = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.priority == 0))
            job.available_at = utc_now_db() - timedelta(seconds=1)
        await worker.run_once()
    assert (await jobs(env))[env.chapters[0]][1:] == ("failed", 2)
    assert await worker.run_once() is None


@pytest.mark.asyncio
async def test_background_native_pipeline_handles_p1_then_p2_without_models(env):
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
    initial = await jobs(env)
    assert [initial[cid][0] for cid in env.chapters] == [0, 10, 11, 12]
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[2], user_id=env.uid)
    worker = ChapterPrepWorker(env.factory)
    assert await worker.run_once(foreground=True) == 0
    assert await worker.run_once(foreground=False) == 10
    assert await worker.run_once(foreground=False) == 50
    assert await worker.run_once(foreground=False) == 50
    assert await worker.run_once(foreground=False) is None
    async with env.factory() as db:
        assert (await db.get(Material, env.mid)).content_status == "extracted"
    assert all(status == "ready" for _, status, _ in (await jobs(env)).values())


@pytest.mark.asyncio
async def test_worker_start_wake_and_stop_join_all_owned_tasks(env):
    worker = ChapterPrepWorker(env.factory, poll_interval_seconds=0.1, idle_seconds=0.1)
    worker.start()
    owned = list(worker._tasks)
    try:
        async with env.factory() as db:
            await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        async def wait_ready():
            while (await jobs(env))[env.chapters[0]][1] != "ready":
                await asyncio.sleep(0.03)
        await asyncio.wait_for(wait_ready(), timeout=8)
    finally:
        await worker.stop(grace_seconds=0.2)
    assert all(task.done() for task in owned)
    assert worker.snapshot()["running"] is False


@pytest.mark.asyncio
async def test_scanned_chapter_does_not_call_vision_or_retry_full_book(env, monkeypatch):
    monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", lambda *args: "")
    async with env.factory() as db:
        material = await db.get(Material, env.mid)
        material.pdf_text_layer, material.outline_status = False, "scanned"
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
    worker = ChapterPrepWorker(env.factory)
    await worker.run_once()
    assert (await jobs(env))[env.chapters[0]][1] == "cancelled"
    assert await worker.run_once(foreground=False) is None


@pytest.mark.asyncio
async def test_tool_reads_real_chapter_and_checks_material_ownership(env, monkeypatch):
    import app.database
    from app.services.coach_tools import execute_coach_read_tool
    from app.services.tool_registry import COACH_READ_TOOLS
    monkeypatch.setattr(app.database, "async_session_maker", env.factory)
    args = COACH_READ_TOOLS["read_material"].validate(
        {"material_id": env.mid, "chapter_id": env.chapters[2]}, user_id=env.uid)
    payload = await execute_coach_read_tool(env.uid, "read_material", args)
    assert payload["chapter_id"] == env.chapters[2] and "uniquechapter3" in payload["content"]
    assert payload["content_status"] == "ready"
    assert await execute_coach_read_tool(env.other, "read_material", args) == {"error": "not_found"}
    args.pop("chapter_id")
    preview = await execute_coach_read_tool(env.uid, "read_material", args)
    assert preview["is_excerpt"] and len(preview["chapters"]) == 4


@pytest.mark.asyncio
async def test_partial_pdf_goes_through_retrieval_even_with_a_short_preview(env, monkeypatch):
    from app.routers import chat
    from app.config import settings
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(chat.RetrievalRouter, "search", search)
    monkeypatch.setattr(settings, "RAG_ENABLED", True)
    async with env.factory() as db:
        await chat._build_system_prompt_with_rag("chapter three", [env.mid], db, user_id=env.uid)
    search.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["sqlite", "postgresql"], indirect=True)
async def test_creating_and_rebinding_conversation_prioritizes_target(env):
    from app.routers.conversations import (
        ConversationCreate, ConversationUpdate, create_conversation, update_conversation)
    user = SimpleNamespace(id=env.uid)
    async with env.factory() as db:
        result = await create_conversation(ConversationCreate(chapter_id=env.chapters[0]), db=db, current_user=user)
        await update_conversation(result["id"], ConversationUpdate(chapter_id=env.chapters[2]), db=db, current_user=user)
    state = await jobs(env)
    assert state[env.chapters[2]][0] == 0 and state[env.chapters[0]][0] == 50


@pytest.mark.asyncio
async def test_quiz_lazily_prepares_chapter_before_provider(env, monkeypatch):
    from app.services import chapter_quiz_service as quiz
    questions = [{"index": i, "question": f"Q{i}", "reference_answer": f"A{i}"} for i in range(3)]
    provider = SimpleNamespace(model="test-model", chat=AsyncMock(return_value=json.dumps({"questions": questions})))
    monkeypatch.setattr(quiz, "_provider", AsyncMock(return_value=(provider, "English")))
    async with env.factory() as db:
        result = await quiz.start_quiz(db, env.uid, env.chapters[2], "lazy-chapter-quiz")
        assert result["status"] == "ready"
        assert "uniquechapter3" in (await db.get(Chapter, env.chapters[2])).content


def test_image_extraction_does_not_visit_other_pages(tmp_path, monkeypatch):
    from app.utils.file_extract import extract_pdf_embedded_images
    import pypdf
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), "red").save(buffer, "PNG")
    visited = []
    class Page:
        def __init__(self, number):
            self.number = number
        @property
        def images(self):
            visited.append(self.number)
            return [SimpleNamespace(data=buffer.getvalue())]
    monkeypatch.setattr(pypdf, "PdfReader", lambda _: SimpleNamespace(pages=[Page(i) for i in range(1, 41)]))
    assets = tmp_path / "assets"
    assets.mkdir()
    images = extract_pdf_embedded_images(tmp_path / "fake.pdf", assets, page_start=21, page_end=23)
    assert visited == [21, 22, 23]
    assert images and images[0]["page"] == 21


def test_chapter_migration_roundtrip(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).parents[1] / "alembic/versions/20261211_99_chapter_prep_queue.py"
    spec = importlib.util.spec_from_file_location("chapter_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite:///" + str(tmp_path / "migration.db"))
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            migration.upgrade()
        from sqlalchemy import inspect
        assert "chapter_prep_jobs" in inspect(conn).get_table_names()
        assert "chapter_id" in {col["name"] for col in inspect(conn).get_columns("retrieval_projection_chunks")}
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["postgresql"], indirect=True)
async def test_postgres_migration_upgrade_downgrade_preserves_existing_chapters(env):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    path = Path(__file__).parents[1] / "alembic/versions/20261211_99_chapter_prep_queue.py"
    spec = importlib.util.spec_from_file_location("chapter_pg_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    def roundtrip(conn):
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            migration.upgrade()
        assert "chapter_prep_jobs" in inspect(conn).get_table_names(schema=conn.dialect.default_schema_name)
    async with env.engine.begin() as conn:
        await conn.run_sync(roundtrip)
    async with env.factory() as db:
        assert await db.scalar(select(func.count()).select_from(Chapter)) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("env", ["postgresql"], indirect=True)
async def test_postgres_skip_locked_fencing_and_cascades(env):
    factory = env.factory
    async with factory.begin() as db:
        db.add_all([ChapterPrepJob(material_id=env.mid, chapter_id=cid, priority=0)
                    for cid in env.chapters[:2]])
    first, second = ChapterPrepWorker(factory), ChapterPrepWorker(factory)
    async with factory() as held:
        locked = await held.scalar(select(ChapterPrepJob).order_by(ChapterPrepJob.id).with_for_update().limit(1))
        other = await asyncio.wait_for(second._claim_one(foreground=True), timeout=3)
        assert other and other[0] != locked.id
        await held.rollback()
    claims = await asyncio.gather(first._claim_one(foreground=True), second._claim_one(foreground=True))
    assert sum(claim is not None for claim in claims) == 1
    async with factory.begin() as db:
        await db.execute(text("DELETE FROM chapters WHERE material_id=:mid"), {"mid": env.mid})
        await db.execute(text("DELETE FROM materials WHERE id=:mid"), {"mid": env.mid})
        assert await db.scalar(select(func.count()).select_from(ChapterPrepJob)) == 0


@pytest.mark.asyncio
async def test_image_extraction_timeout_preserves_chapter_text_and_chunks(env, monkeypatch):
    from fastapi import HTTPException
    from app.routers.materials import extract_chapter_content_endpoint
    from app.utils import file_extract

    def boom(*args, **kwargs):
        raise TimeoutError("image decode timed out")

    monkeypatch.setattr(file_extract, "extract_pdf_chapter_images_isolated", boom)
    async with env.factory() as db:
        result = await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, env.chapters[2], user_id=env.uid,
        )
        assert result["content_status"] == "ready"
        assert "uniquechapter3" in result["content"]
        hits = await KeywordMaterialRetrievalBackend(db).search(
            "uniquechapter3", scope=MaterialSearchScope(user_id=env.uid), top_k=3,
        )
        assert hits and "uniquechapter3" in hits[0].text

    monkeypatch.setattr(
        material_service.MaterialService,
        "ensure_chapter_content",
        AsyncMock(side_effect=TimeoutError("extract timeout")),
    )
    async with env.factory() as db:
        with pytest.raises(HTTPException) as exc_info:
            await extract_chapter_content_endpoint(
                env.mid, env.chapters[0], db=db, current_user=SimpleNamespace(id=env.uid),
            )
        assert exc_info.value.status_code == 504


@pytest.mark.asyncio
async def test_scanned_chapter_does_not_reextract_or_requeue_on_repeated_turns(env, monkeypatch):
    extract_calls = []

    def empty_extract(path, start, end):
        extract_calls.append((start, end))
        return ""

    monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", empty_extract)
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        first = await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, env.chapters[0], user_id=env.uid,
        )
        assert first["content_status"] == "scanned" and first["is_scanned"] is True
    calls_after_first = len(extract_calls)
    assert calls_after_first > 0

    worker = ChapterPrepWorker(env.factory)
    await worker.run_once(foreground=True)
    assert (await jobs(env))[env.chapters[0]][1] == "cancelled"
    assert len(extract_calls) == calls_after_first

    # Subsequent chat turns on the same scanned chapter must neither spawn subprocesses
    # nor requeue the cancelled job.
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        second = await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, env.chapters[0], user_id=env.uid,
        )
        assert second["content_status"] == "scanned" and second["extracted_now"] is False
    assert len(extract_calls) == calls_after_first
    assert (await jobs(env))[env.chapters[0]][1] == "cancelled"
    assert await worker.run_once(foreground=True) is None


@pytest.mark.asyncio
async def test_no_active_db_transaction_during_pdf_subprocess_extraction(env, monkeypatch):
    from app.utils import file_extract

    observed_in_tx: list[tuple[str, bool]] = []
    original_text = material_service.extract_pdf_page_range_isolated

    async with env.factory() as db:
        def tracked_text(path, start, end):
            observed_in_tx.append(("text", db.in_transaction()))
            return original_text(path, start, end)

        def tracked_images(path, assets, start, end):
            observed_in_tx.append(("images", db.in_transaction()))
            return []

        monkeypatch.setattr(material_service, "extract_pdf_page_range_isolated", tracked_text)
        monkeypatch.setattr(file_extract, "extract_pdf_chapter_images_isolated", tracked_images)
        result = await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, env.chapters[2], user_id=env.uid,
        )
        assert result["content_status"] == "ready"
    assert observed_in_tx
    assert all(in_tx is False for _, in_tx in observed_in_tx), observed_in_tx


@pytest.mark.asyncio
async def test_read_material_chapter_filters_images_before_slicing_limit_20(env, monkeypatch):
    import app.database
    from app.services.coach_tools import execute_coach_read_tool
    from app.services.tool_registry import COACH_READ_TOOLS

    monkeypatch.setattr(app.database, "async_session_maker", env.factory)
    pdf_images_dir = env.tmp / "uploads" / "material_assets" / str(env.mid) / "pdf_images"
    pdf_images_dir.mkdir(parents=True, exist_ok=True)
    # Create 24 earlier-page images so naive [:20] slicing would hide chapter 3 (pages 21-30).
    for idx in range(1, 25):
        page_no = (idx % 20) + 1
        Image.new("RGB", (90, 90), "blue").save(pdf_images_dir / f"p{page_no}_img{idx}.png")
    Image.new("RGB", (90, 90), "green").save(pdf_images_dir / "p22_img1.png")
    Image.new("RGB", (90, 90), "yellow").save(pdf_images_dir / "p28_img1.png")

    args = COACH_READ_TOOLS["read_material"].validate(
        {"material_id": env.mid, "chapter_id": env.chapters[2]}, user_id=env.uid,
    )
    payload = await execute_coach_read_tool(env.uid, "read_material", args)
    asset_paths = {img["asset_path"] for img in payload["images"]}
    assert "pdf_images/p22_img1.png" in asset_paths
    assert "pdf_images/p28_img1.png" in asset_paths
    assert all(
        21 <= int(path.split("/p", 1)[1].split("_", 1)[0]) <= 30
        for path in asset_paths
    )


@pytest.mark.asyncio
async def test_subchapters_and_ordinary_doc_rebuilds_do_not_duplicate_chunks(env):
    async with env.factory() as db:
        service = material_service.MaterialService(db)
        await service.ensure_chapter_content(env.mid, env.chapters[2], user_id=env.uid)
        sub = Chapter(
            material_id=env.mid, parent_id=env.chapters[2], title="Sub 3.1",
            content="uniquechapter3 subchapter overlapping text",
            page_start=21, page_end=25, content_status="ready", order_index=201,
        )
        db.add(sub)
        await db.commit()
        await service.ensure_chapter_content(env.mid, sub.id, user_id=env.uid)
        chunk_chapter_ids = list((await db.scalars(select(RetrievalProjectionChunk.chapter_id).where(
            RetrievalProjectionChunk.source_id == env.mid,
        ))).all())
        assert chunk_chapter_ids and set(chunk_chapter_ids) == {env.chapters[2]}
        material = await db.get(Material, env.mid)
        await RetrievalProjectionService(db).ingest(material, user_id=env.uid, force=True)
        rebuilt_ids = list((await db.scalars(select(RetrievalProjectionChunk.chapter_id).where(
            RetrievalProjectionChunk.source_id == env.mid,
        ))).all())
        assert rebuilt_ids and set(rebuilt_ids) == {env.chapters[2]}

        # Ordinary complete MD doc: editing canonical content & rebuilding must not retain stale chapter chunks.
        md = Material(
            user_id=env.uid, title="Notes.md", file_type="md",
            content="legacychaptertoken original body", content_status="extracted",
        )
        db.add(md)
        await db.flush()
        md_ch = Chapter(
            material_id=md.id, title="Sec 1", content="legacychaptertoken", content_status="ready",
        )
        db.add(md_ch)
        await db.commit()
        await RetrievalProjectionService(db).ingest(md, user_id=env.uid, sync_vectors=False)
        await service.ensure_chapter_content(md.id, md_ch.id, user_id=env.uid)
        md.content = "brandnewbodytoken only"
        await db.commit()
        await RetrievalProjectionService(db).ingest(md, user_id=env.uid, force=True)
        md_chunks = list((await db.scalars(select(RetrievalProjectionChunk).where(
            RetrievalProjectionChunk.source_id == md.id,
        ))).all())
        assert md_chunks and all(row.chapter_id is None for row in md_chunks)
        scope = MaterialSearchScope(user_id=env.uid, material_ids=(md.id,))
        assert await KeywordMaterialRetrievalBackend(db).search("brandnewbodytoken", scope=scope)
        assert not await KeywordMaterialRetrievalBackend(db).search("legacychaptertoken", scope=scope)


@pytest.mark.asyncio
async def test_conversations_isolate_prefetch_failure_and_legacy_pdf_never_blocks_probe(env, monkeypatch):
    from app.models.chat import ChatConversation
    from app.routers.conversations import (
        ConversationCreate, ConversationUpdate, create_conversation, update_conversation,
    )
    from app.services import chapter_prep_service
    from app.utils import file_extract

    user = SimpleNamespace(id=env.uid)
    with monkeypatch.context() as mp:
        mp.setattr(
            chapter_prep_service,
            "schedule_chapter_prefetch",
            AsyncMock(side_effect=RuntimeError("queue temporarily unavailable")),
        )
        async with env.factory() as db:
            created = await create_conversation(
                ConversationCreate(chapter_id=env.chapters[0]), db=db, current_user=user,
            )
            updated = await update_conversation(
                created["id"], ConversationUpdate(chapter_id=env.chapters[2]), db=db, current_user=user,
            )
            assert updated["chapter_id"] == env.chapters[2]
            persisted = await db.get(ChatConversation, created["id"])
            assert persisted is not None and persisted.chapter_id == env.chapters[2]

    # Legacy PDF (pdf_text_layer=None): scheduling must NOT run a blocking subprocess probe;
    # once worker extracts P0 native text, pdf_text_layer flips True and P1 is automatically queued.
    monkeypatch.setattr(
        file_extract,
        "extract_pdf_toc_fast_isolated",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not probe synchronously")),
    )
    async with env.factory() as db:
        mat = await db.get(Material, env.mid)
        mat.pdf_text_layer = None
        res = await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        assert res["automatic"] is False
    assert list(await jobs(env)) == [env.chapters[0]]

    worker = ChapterPrepWorker(env.factory)
    assert await worker.run_once(foreground=True) == 0
    async with env.factory() as db:
        assert (await db.get(Material, env.mid)).pdf_text_layer is True
    after_jobs = await jobs(env)
    assert after_jobs[env.chapters[0]][1] == "ready"
    assert after_jobs[env.chapters[1]][0] == 10


@pytest.mark.asyncio
async def test_backoff_p0_does_not_starve_background_lane_and_repeated_focus_preserves_backoff(env):
    async with env.factory() as db:
        await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        # Put P0 and P1(ch2) into exponential retry backoff in the future.
        future_p0 = utc_now_db() + timedelta(seconds=30)
        future_p1 = utc_now_db() + timedelta(seconds=45)
        p0_job = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.chapter_id == env.chapters[0]))
        p0_job.attempts = 1
        p0_job.available_at = future_p0
        p1_job = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.chapter_id == env.chapters[2]))
        p1_job.attempts = 1
        p1_job.available_at = future_p1
        await db.commit()

        # Repeated focus on ch0 must not reset ch2's failure backoff (and skips redundant non-P0 writes).
        # Note: ch0 itself is explicitly focused P0 in backoff, so first test background lane BEFORE refocus!
    worker = ChapterPrepWorker(env.factory)
    claim = await worker._claim_one(foreground=False)
    assert claim is not None and claim[2] == 10  # ch1 (priority=10) claimed despite ch0 sleeping in backoff!

    async with env.factory() as db:
        # Reset ch0 to ready so refocus on ch0 produces 0 redundant writes and preserves ch2's backoff.
        ch0 = await db.get(Chapter, env.chapters[0])
        ch0.content = "ready text"
        ch0.content_status = "ready"
        import hashlib
        ch0.prepared_content_hash = hashlib.sha256(b"ready text").hexdigest()
        p0_job = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.chapter_id == env.chapters[0]))
        p0_job.status = "ready"
        await db.commit()
        res = await schedule_chapter_prefetch(db, env.mid, env.chapters[0], user_id=env.uid)
        assert res["scheduled"] == 0
        p1_after = await db.scalar(select(ChapterPrepJob).where(ChapterPrepJob.chapter_id == env.chapters[2]))
        assert p1_after.available_at >= future_p1 - timedelta(seconds=1)


@pytest.mark.asyncio
async def test_quiz_idempotent_hit_scanned_hint_and_extract_timeout_status(env, monkeypatch):
    from fastapi import HTTPException
    from app.services import chapter_quiz_service as quiz

    # 1. Scanned chapter gives a clear OCR hint with HTTP 422.
    async with env.factory() as db:
        ch = await db.get(Chapter, env.chapters[0])
        ch.content = None
        ch.content_status = "scanned"
        await db.commit()
        with pytest.raises(HTTPException) as exc_scanned:
            await quiz.start_quiz(db, env.uid, env.chapters[0], "scanned-quiz")
        assert exc_scanned.value.status_code == 422
        assert "OCR" in exc_scanned.value.detail or "扫描" in exc_scanned.value.detail

    # 2. Extraction timeout maps to HTTP 504 (not unhandled 500).
    with monkeypatch.context() as mp:
        mp.setattr(
            material_service.MaterialService,
            "ensure_chapter_content",
            AsyncMock(side_effect=TimeoutError("pdf extract timed out")),
        )
        async with env.factory() as db:
            with pytest.raises(HTTPException) as exc_timeout:
                await quiz.start_quiz(db, env.uid, env.chapters[1], "timeout-quiz")
            assert exc_timeout.value.status_code == 504

    # 3. Existing completed/ready attempt returns idempotently without re-extracting.
    questions = [{"index": i, "question": f"Q{i}", "reference_answer": f"A{i}"} for i in range(3)]
    provider = SimpleNamespace(model="test-model", chat=AsyncMock(return_value=json.dumps({"questions": questions})))
    monkeypatch.setattr(quiz, "_provider", AsyncMock(return_value=(provider, "English")))
    async with env.factory() as db:
        created = await quiz.start_quiz(db, env.uid, env.chapters[2], "idem-quiz")
        assert created["status"] == "ready"
        spy = AsyncMock(side_effect=AssertionError("idempotent retry must not re-extract"))
        monkeypatch.setattr(material_service.MaterialService, "ensure_chapter_content", spy)
        replayed = await quiz.start_quiz(db, env.uid, env.chapters[2], "idem-quiz")
        assert replayed["id"] == created["id"]
        spy.assert_not_awaited()


@pytest.mark.asyncio
async def test_atomic_image_save_and_null_content_material_search_and_tx_policy(env, tmp_path, monkeypatch):
    import inspect as py_inspect
    import pypdf
    from app.utils.file_extract import extract_pdf_embedded_images
    from app.utils.transaction_policy import TRANSACTION_OWNERS
    from tests.test_transaction_ownership_architecture import _service_commit_locations

    # 1. Atomic image write leaves no leftover .img_* temp files and cleans up on replace failure.
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), "purple").save(buffer, "PNG")
    class Page:
        @property
        def images(self):
            return [SimpleNamespace(data=buffer.getvalue())]
    monkeypatch.setattr(pypdf, "PdfReader", lambda _: SimpleNamespace(pages=[Page()]))
    assets = tmp_path / "atomic_assets"
    assets.mkdir()
    imgs = extract_pdf_embedded_images(tmp_path / "f.pdf", assets, page_start=1, page_end=1)
    assert len(imgs) == 1
    files = list((assets / "pdf_images").iterdir())
    assert [f.name for f in files] == ["p1_img1.png"]

    # 2. Legacy Material with content=None is still searchable once a chapter's chunks exist.
    async with env.factory() as db:
        mat = await db.get(Material, env.mid)
        mat.content = None
        mat.content_hash = None
        await db.commit()
        await material_service.MaterialService(db).ensure_chapter_content(
            env.mid, env.chapters[2], user_id=env.uid,
        )
        hits = await KeywordMaterialRetrievalBackend(db).search(
            "uniquechapter3", scope=MaterialSearchScope(user_id=env.uid), top_k=3,
        )
        assert hits and "uniquechapter3" in hits[0].text

    # 3. Worker shutdown default bounds fit Docker's default 10s grace period.
    sig = py_inspect.signature(ChapterPrepWorker.stop)
    assert sig.parameters["grace_seconds"].default + sig.parameters["cancel_seconds"].default <= 10.0

    # 4. All commit owners in chapter prep / material / retrieval projection modules are registered.
    discovered = _service_commit_locations()
    scoped_prefixes = (
        "app.services.chapter_prep_service.",
        "app.services.chapter_prep_worker.",
        "app.services.material_service.",
        "app.services.retrieval_projection_service.",
    )
    scoped_missing = [
        name for name in discovered
        if name.startswith(scoped_prefixes) and name not in TRANSACTION_OWNERS
    ]
    stale = sorted(set(TRANSACTION_OWNERS) - set(discovered))
    assert scoped_missing == [], f"Unregistered scoped commits: {scoped_missing}"
    assert stale == [], f"Stale transaction owners: {stale}"
