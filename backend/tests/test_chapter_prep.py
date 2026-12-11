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
