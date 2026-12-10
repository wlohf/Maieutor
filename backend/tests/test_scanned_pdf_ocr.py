"""Tests for scanned PDF lazy visual OCR service, routing, migration, and endpoints."""
from __future__ import annotations

import asyncio
import io
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from alembic import command
from fastapi import HTTPException
from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.factory import AIProviderFactory, SCENARIO_ALIASES
from app.database import Base, _alembic_config
from app.models.ai_routing import AIRoutingSetting
from app.models.ai_settings import AIProviderSetting
from app.models.material import Chapter, Material, MaterialOcrJob, MaterialOcrPage
from app.models.user import User
from app.routers.ai_settings import ROUTING_SCENARIOS
from app.routers.material_ocr import (
    MaterialOcrStartRequest,
    cancel_material_ocr_job_endpoint,
    get_material_ocr_status,
    start_material_ocr_endpoint,
)
from app.services import pdf_ocr_service
from app.services.pdf_ocr_service import (
    THIN_DOC_THRESHOLD,
    cancel_ocr_job,
    get_ocr_status,
    parse_toc_entries_from_ocr_text,
    render_pdf_page_to_jpeg,
    start_material_ocr,
)
from app.utils.paths import get_uploads_dir, to_repo_relative
from app.utils.secret_crypto import encrypt_secret


def _create_synthetic_scanned_pdf(target_path: Path, num_pages: int = 2) -> Path:
    """Create a real image-only scanned PDF using PIL (no text layer)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    pages: list[Image.Image] = []
    for i in range(1, num_pages + 1):
        img = Image.new("RGB", (600, 800), color=(250, 250, 250))
        draw = ImageDraw.Draw(img)
        draw.rectangle([40, 40, 560, 760], outline=(40, 40, 40), width=3)
        draw.rectangle([80, 120 + (i % 4) * 30, 500, 200 + (i % 4) * 30], fill=(20, 60, 140))
        pages.append(img)
    pages[0].save(
        target_path,
        format="PDF",
        resolution=150.0,
        save_all=True,
        append_images=pages[1:],
    )
    return target_path


class _FakeVisionProvider:
    """Deterministic mock VLM provider tracking calls and payloads."""

    def __init__(self, responses_by_page: dict[int, str] | None = None, *, model: str = "fake-vlm-1"):
        self.model = model
        self.responses_by_page = dict(responses_by_page or {})
        self.calls = 0
        self.seen_messages: list[list[dict]] = []

    async def chat(self, messages, system_prompt=None, temperature=0.1, reasoning_effort=None) -> str:
        self.calls += 1
        self.seen_messages.append(messages)
        user_content = messages[0]["content"]
        # Validate OpenAI-compatible multimodal image_url payload on OCR page calls.
        if isinstance(user_content, list):
            text_part = next(p["text"] for p in user_content if p["type"] == "text")
            img_part = next(p for p in user_content if p["type"] == "image_url")
            assert img_part["image_url"]["url"].startswith("data:image/jpeg;base64,")
            assert img_part["image_url"]["detail"] == "high"
            for page_no, resp in self.responses_by_page.items():
                if f"第 {page_no} 页" in text_part:
                    return resp
            return f"# 识别正文\n\n第 {self.calls} 次识别公式：$E = mc^2$"
        return "[]"


@pytest_asyncio.fixture
async def ocr_env(tmp_path, monkeypatch):
    """Isolated SQLite DB + isolated MNEMOX_DATA_DIR uploads folder."""
    monkeypatch.setenv("MNEMOX_DATA_DIR", str(tmp_path))
    uploads_dir = get_uploads_dir()
    uploads_dir.mkdir(parents=True, exist_ok=True)

    db_path = tmp_path / "ocr_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as db:
        user_a = User(username="ocr_alice", email="alice@example.test", hashed_password="h")
        user_b = User(username="ocr_bob", email="bob@example.test", hashed_password="h")
        db.add_all([user_a, user_b])
        await db.commit()
        await db.refresh(user_a)
        await db.refresh(user_b)

        yield {
            "db": db,
            "engine": engine,
            "session_factory": session_factory,
            "uploads_dir": uploads_dir,
            "tmp_path": tmp_path,
            "user_a": user_a,
            "user_b": user_b,
        }

    await engine.dispose()


def test_alembic_upgrade_and_downgrade_20261209_94():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "mig94.db"
        cfg = _alembic_config(f"sqlite+aiosqlite:///{db_path}")
        command.upgrade(cfg, "20261209_93")
        command.upgrade(cfg, "20261209_94")
        with sqlite3.connect(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"material_ocr_pages", "material_ocr_jobs", "folder_mindmaps"} <= tables
            mat_cols = {row[1] for row in conn.execute("PRAGMA table_info(materials)")}
            assert {"doc_role", "doc_role_source"} <= mat_cols
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "20261209_94"

        command.downgrade(cfg, "20261209_93")
        with sqlite3.connect(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not ({"material_ocr_pages", "material_ocr_jobs", "folder_mindmaps"} & tables)
            mat_cols = {row[1] for row in conn.execute("PRAGMA table_info(materials)")}
            assert not ({"doc_role", "doc_role_source"} & mat_cols)

        command.upgrade(cfg, "head")


def test_3tier_rasterizer_and_path_confinement(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOX_DATA_DIR", str(tmp_path))
    uploads_dir = get_uploads_dir()
    pdf_path = _create_synthetic_scanned_pdf(uploads_dir / "scan_sample.pdf", num_pages=2)

    # Default (uses pdftoppm or gs if installed, else pypdf)
    jpeg_bytes = render_pdf_page_to_jpeg(pdf_path, 1, dpi=120, max_edge=800)
    assert jpeg_bytes.startswith(b"\xff\xd8")
    assert len(jpeg_bytes) <= 1_500_000
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        assert img.format == "JPEG"
        assert max(img.size) <= 800

    # Force Tier 3 pure-Python pypdf fallback (no external binaries)
    with patch("app.services.pdf_ocr_service.shutil.which", return_value=None):
        tier3_bytes = render_pdf_page_to_jpeg(pdf_path, 2, dpi=120, max_edge=600)
    assert tier3_bytes.startswith(b"\xff\xd8")
    with Image.open(io.BytesIO(tier3_bytes)) as img:
        assert img.format == "JPEG"
        assert max(img.size) <= 600

    # Path confinement: PDF outside uploads directory must be rejected
    outside_pdf = _create_synthetic_scanned_pdf(tmp_path / "outside.pdf", num_pages=1)
    with pytest.raises(ValueError, match="上传目录"):
        render_pdf_page_to_jpeg(outside_pdf, 1)


@pytest.mark.asyncio
async def test_pdf_ocr_routing_scenario_and_chat_main_fallback(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]

    assert ROUTING_SCENARIOS.get("pdf_ocr") == "PDF 视觉识别 (OCR)"
    assert SCENARIO_ALIASES.get("ocr") == "pdf_ocr"

    db.add_all(
        [
            AIProviderSetting(
                user_id=user_a.id,
                provider_name="openai",
                display_name="OpenAI",
                api_key=encrypt_secret("sk-test-openai"),
                credential_source="user",
                base_url="https://api.openai.com/v1",
                model="gpt-6.2-sol",
                is_active=True,
                enabled=True,
            ),
            AIProviderSetting(
                user_id=user_a.id,
                provider_name="qwen",
                display_name="Qwen",
                api_key=encrypt_secret("sk-test-qwen"),
                credential_source="user",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model="qwen-vl-max",
                is_active=False,
                enabled=True,
            ),
            AIRoutingSetting(
                user_id=user_a.id,
                scenario="chat_main",
                provider_name="openai",
                model="gpt-6.2",
            ),
            AIRoutingSetting(
                user_id=user_a.id,
                scenario="pdf_ocr",
                provider_name=None,
                model=None,
            ),
        ]
    )
    await db.commit()

    with patch(
        "app.utils.outbound_url.validate_ai_provider_url",
        AsyncMock(side_effect=lambda url: url),
    ):
        # Unconfigured pdf_ocr falls back to multimodal chat_main route (openai + gpt-6.2)
        fallback_provider = await AIProviderFactory.create_provider(
            db=db, user_id=user_a.id, scenario="pdf_ocr"
        )
        assert fallback_provider.provider_name == "openai"
        assert fallback_provider.model == "gpt-6.2"

        alias_provider = await AIProviderFactory.create_provider(
            db=db, user_id=user_a.id, scenario="ocr"
        )
        assert alias_provider.provider_name == "openai"
        assert alias_provider.model == "gpt-6.2"

        # If chat_main is also unconfigured, falls back smoothly to active default provider
        chat_route = await db.scalar(
            select(AIRoutingSetting).where(
                AIRoutingSetting.user_id == user_a.id,
                AIRoutingSetting.scenario == "chat_main",
            )
        )
        chat_route.provider_name = None
        chat_route.model = None
        await db.commit()

        active_fallback = await AIProviderFactory.create_provider(
            db=db, user_id=user_a.id, scenario="pdf_ocr"
        )
        assert active_fallback.provider_name == "openai"
        assert active_fallback.model == "gpt-6.2-sol"

        # Explicit pdf_ocr route overrides chat_main fallback
        ocr_route = await db.scalar(
            select(AIRoutingSetting).where(
                AIRoutingSetting.user_id == user_a.id,
                AIRoutingSetting.scenario == "pdf_ocr",
            )
        )
        ocr_route.provider_name = "qwen"
        ocr_route.model = "qwen-vl-max"
        await db.commit()

        explicit_provider = await AIProviderFactory.create_provider(
            db=db, user_id=user_a.id, scenario="pdf_ocr"
        )
        assert explicit_provider.provider_name == "qwen"
        assert explicit_provider.model == "qwen-vl-max"


@pytest.mark.asyncio
async def test_full_ocr_on_thin_pdf_and_permanent_cache_hit(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "thin_scan.pdf", num_pages=2)

    material = Material(
        user_id=user_a.id,
        title="线性代数笔记（扫描版）",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=None,  # verify backfill via pypdf
    )
    db.add(material)
    await db.commit()
    await db.refresh(material)

    initial_status = await get_ocr_status(db, user_a.id, material.id)
    assert initial_status["material_id"] == material.id
    assert initial_status["is_scanned"] is True
    assert initial_status["page_count"] == 2
    assert initial_status["recognized_pages"] == 0
    assert initial_status["recognized_page_numbers"] == []
    assert initial_status["thin_doc_threshold"] == THIN_DOC_THRESHOLD
    assert initial_status["active_job"] is None
    assert initial_status["latest_job"] is None

    # Starting without configured AI provider must fail BEFORE creating a job
    with pytest.raises(HTTPException) as exc_info:
        await start_material_ocr(db, user_a.id, material.id, scope="full", run_inline=True)
    assert exc_info.value.status_code == 400
    jobs_after_error = (
        await db.scalars(select(MaterialOcrJob).where(MaterialOcrJob.material_id == material.id))
    ).all()
    assert len(jobs_after_error) == 0

    # First OCR run with fake VLM
    fake_vlm = _FakeVisionProvider(
        {
            1: "# 第一讲 矩阵\n\n行内公式 $A x = b$。",
            2: "## 特征值\n\n$$\\det(A - \\lambda I) = 0$$",
        }
    )
    first_job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="full",
        provider=fake_vlm,
        run_inline=True,
        session_factory=ocr_env["session_factory"],
    )
    assert first_job["status"] == "completed"
    assert first_job["total_pages"] == 2
    assert first_job["completed_pages"] == 2
    assert first_job["cached_pages"] == 0
    assert first_job["failed_pages"] == 0
    assert fake_vlm.calls == 2

    await db.refresh(material)
    refreshed = material
    assert refreshed.content_status == "extracted"
    assert refreshed.outline_status == "ready"
    assert "[P.1]\n# 第一讲 矩阵" in refreshed.content
    assert "[P.2]\n## 特征值" in refreshed.content
    assert "\\det(A - \\lambda I) = 0" in refreshed.content

    cached_rows = list(
        (
            await db.scalars(
                select(MaterialOcrPage)
                .where(MaterialOcrPage.material_id == material.id)
                .order_by(MaterialOcrPage.page_number.asc())
            )
        ).all()
    )
    assert [r.page_number for r in cached_rows] == [1, 2]
    assert all(r.model_name == "fake-vlm-1" for r in cached_rows)

    # Second run must hit permanent per-page cache with ZERO VLM calls
    second_vlm = _FakeVisionProvider()
    second_job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="full",
        provider=second_vlm,
        run_inline=True,
        session_factory=ocr_env["session_factory"],
    )
    assert second_job["status"] == "completed"
    assert second_job["cached_pages"] == 2
    assert second_job["completed_pages"] == 2
    assert second_vlm.calls == 0

    status_after = await get_ocr_status(db, user_a.id, material.id)
    assert status_after["recognized_pages"] == 2
    assert status_after["recognized_page_numbers"] == [1, 2]
    assert status_after["active_job"] is None
    assert status_after["latest_job"]["id"] == second_job["id"]


@pytest.mark.asyncio
async def test_toc_scope_parses_chapters_and_fallback_chunks(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "thick_book.pdf", num_pages=20)

    material = Material(
        user_id=user_a.id,
        title="高等数学（扫描教材）",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=20,
    )
    db.add(material)
    await db.commit()
    await db.refresh(material)

    toc_vlm = _FakeVisionProvider(
        {
            1: "# 目录\n\n第一章 函数与极限 ........ 1\n第二章 导数与微分 ........ 8\n",
            2: "第三章 不定积分 ........ 15\n",
        }
    )
    job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="toc",
        start_page=1,
        end_page=2,
        provider=toc_vlm,
        run_inline=True,
        session_factory=ocr_env["session_factory"],
    )
    assert job["status"] == "completed"
    assert job["total_pages"] == 2
    assert toc_vlm.calls == 2

    await db.refresh(material)
    refreshed = material
    assert refreshed.outline_status == "ready"
    assert refreshed.content_status == "partial"
    assert refreshed.book_mindmap_source and "mindmap" in refreshed.book_mindmap_source

    chapters = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id == material.id)
                .order_by(Chapter.order_index.asc())
            )
        ).all()
    )
    assert len(chapters) == 3
    assert [(c.title, c.page_start, c.page_end) for c in chapters] == [
        ("第一章 函数与极限", 1, 7),
        ("第二章 导数与微分", 8, 14),
        ("第三章 不定积分", 15, 20),
    ]

    # Verify fallback 12-page chunks when TOC text cannot be parsed
    pdf_no_toc = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "no_toc.pdf", num_pages=25)
    mat_no_toc = Material(
        user_id=user_a.id,
        title="无目录扫描讲义",
        file_path=to_repo_relative(pdf_no_toc),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=25,
    )
    db.add(mat_no_toc)
    await db.commit()
    await db.refresh(mat_no_toc)

    plain_vlm = _FakeVisionProvider({1: "封面图片说明，无任何目录条目。"})
    await start_material_ocr(
        db,
        user_a.id,
        mat_no_toc.id,
        scope="toc",
        start_page=1,
        end_page=1,
        provider=plain_vlm,
        run_inline=True,
        session_factory=ocr_env["session_factory"],
    )
    await db.refresh(mat_no_toc)
    fallback_chapters = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id == mat_no_toc.id)
                .order_by(Chapter.order_index.asc())
            )
        ).all()
    )
    assert [(c.page_start, c.page_end) for c in fallback_chapters] == [(1, 12), (13, 24), (25, 25)]


@pytest.mark.asyncio
async def test_chapter_scope_recognizes_only_target_chapter(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "lazy_chapters.pdf", num_pages=5)

    material = Material(
        user_id=user_a.id,
        title="概率论（按章懒识别）",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="ready",
        page_count=5,
    )
    db.add(material)
    await db.flush()

    ch1 = Chapter(
        material_id=material.id,
        title="第一章 随机事件",
        page_start=1,
        page_end=2,
        content=None,
        content_status="pending",
        order_index=0,
    )
    ch2 = Chapter(
        material_id=material.id,
        title="第二章 随机变量",
        page_start=3,
        page_end=5,
        content=None,
        content_status="pending",
        order_index=1,
    )
    db.add_all([ch1, ch2])
    await db.commit()
    await db.refresh(ch1)
    await db.refresh(ch2)

    vlm = _FakeVisionProvider(
        {
            3: "## 随机变量定义\n\n第 3 页内容",
            4: "### 分布函数 $F(x)$\n\n第 4 页内容",
            5: "### 期望与方差\n\n第 5 页内容",
        }
    )
    job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="chapter",
        chapter_id=ch2.id,
        provider=vlm,
        run_inline=True,
        session_factory=ocr_env["session_factory"],
    )
    assert job["status"] == "completed"
    assert job["start_page"] == 3
    assert job["end_page"] == 5
    assert job["completed_pages"] == 3
    assert vlm.calls == 3

    await db.refresh(ch1)
    await db.refresh(ch2)
    await db.refresh(material)
    ch1_after = ch1
    ch2_after = ch2
    mat_after = material

    assert ch1_after.content is None
    assert ch1_after.content_status == "pending"
    assert ch2_after.content_status == "extracted"
    assert "[P.3]" in ch2_after.content and "[P.5]" in ch2_after.content
    assert "[P.1]" not in ch2_after.content
    assert mat_after.content_status == "partial"

    status = await get_ocr_status(db, user_a.id, material.id)
    assert status["recognized_page_numbers"] == [3, 4, 5]


@pytest.mark.asyncio
async def test_cancel_ocr_job_stops_cleanly_and_preserves_cache(ocr_env, monkeypatch):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "cancel_book.pdf", num_pages=4)

    material = Material(
        user_id=user_a.id,
        title="可取消扫描教材",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=4,
    )
    db.add(material)
    await db.commit()
    await db.refresh(material)

    # Make page execution strictly sequential so cancellation after page 1 is 100% deterministic.
    monkeypatch.setattr(pdf_ocr_service, "OCR_CONCURRENCY", 1)

    page1_done = asyncio.Event()
    proceed_after_cancel = asyncio.Event()

    class _CancellableVlm:
        model = "cancel-vlm"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, system_prompt=None, temperature=0.1, reasoning_effort=None) -> str:
            self.calls += 1
            if self.calls == 1:
                return "# 第 1 页已识别内容"
            # Should never reach page 2 once cancelled before next page starts.
            await proceed_after_cancel.wait()
            return f"# 第 {self.calls} 页"

    vlm = _CancellableVlm()

    # Intercept page 1 persistence by cancelling right after page 1 is committed.
    orig_recognize = pdf_ocr_service.recognize_pdf_page_with_vlm

    async def _wrapped_recognize(provider, jpeg_bytes, page_number):
        result = await orig_recognize(provider, jpeg_bytes, page_number)
        if page_number == 1:
            page1_done.set()
            # Yield briefly so the caller can invoke cancel_ocr_job after page 1 finishes
            await asyncio.sleep(0.05)
        return result

    monkeypatch.setattr(pdf_ocr_service, "recognize_pdf_page_with_vlm", _wrapped_recognize)

    started = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="full",
        provider=vlm,
        run_inline=False,
        session_factory=ocr_env["session_factory"],
    )
    job_id = started["id"]
    assert started["status"] == "running"

    # Wait until page 1 finishes VLM and is written to cache
    await asyncio.wait_for(page1_done.wait(), timeout=5.0)
    # Wait briefly for page 1 DB commit before cancelling
    for _ in range(40):
        async with ocr_env["session_factory"]() as check_db:
            cached = await check_db.scalar(
                select(MaterialOcrPage).where(
                    MaterialOcrPage.material_id == material.id,
                    MaterialOcrPage.page_number == 1,
                )
            )
            if cached is not None:
                break
        await asyncio.sleep(0.02)

    cancel_res = await cancel_ocr_job(db, user_a.id, material.id, job_id)
    assert cancel_res["ok"] is True
    assert cancel_res["job"]["status"] == "cancelled"
    proceed_after_cancel.set()

    # Wait for background task to exit cleanly
    bg_task = pdf_ocr_service._ACTIVE_OCR_TASKS.get(job_id)
    if bg_task is not None:
        await asyncio.wait_for(bg_task, timeout=5.0)

    final_job = await db.scalar(
        select(MaterialOcrJob)
        .where(MaterialOcrJob.id == job_id)
        .execution_options(populate_existing=True)
    )
    assert final_job.status == "cancelled"

    cached_pages = list(
        (
            await db.scalars(
                select(MaterialOcrPage)
                .where(MaterialOcrPage.material_id == material.id)
                .order_by(MaterialOcrPage.page_number.asc())
            )
        ).all()
    )
    assert len(cached_pages) >= 1
    assert cached_pages[0].page_number == 1
    assert "第 1 页已识别内容" in cached_pages[0].content
    assert len(cached_pages) < 4


@pytest.mark.asyncio
async def test_cross_user_isolation_and_router_endpoints(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    user_b: User = ocr_env["user_b"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "private_scan.pdf", num_pages=2)

    material = Material(
        user_id=user_a.id,
        title="私有扫描资料",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=2,
    )
    db.add(material)
    await db.commit()
    await db.refresh(material)

    job = MaterialOcrJob(
        id="ocr_isolationtestjob1234567890",
        user_id=user_a.id,
        material_id=material.id,
        scope="full",
        start_page=1,
        end_page=2,
        total_pages=2,
        status="running",
    )
    db.add(job)
    await db.commit()

    # User B cannot view status, start OCR, or cancel user A's job -> 404 on all three
    with pytest.raises(HTTPException) as status_exc:
        await get_material_ocr_status(material.id, db=db, current_user=user_b)
    assert status_exc.value.status_code == 404

    with pytest.raises(HTTPException) as start_exc:
        await start_material_ocr_endpoint(
            material.id,
            body=MaterialOcrStartRequest(scope="full"),
            db=db,
            current_user=user_b,
        )
    assert start_exc.value.status_code == 404

    with pytest.raises(HTTPException) as cancel_exc:
        await cancel_material_ocr_job_endpoint(
            material.id,
            job.id,
            db=db,
            current_user=user_b,
        )
    assert cancel_exc.value.status_code == 404

    # User A idempotently gets the already-running job via start endpoint, and can cancel it
    idempotent = await start_material_ocr_endpoint(
        material.id,
        body=MaterialOcrStartRequest(scope="full"),
        db=db,
        current_user=user_a,
    )
    assert idempotent["ok"] is True
    assert idempotent["job"]["id"] == job.id
    assert idempotent["job"]["status"] == "running"
    assert idempotent["status"]["material_id"] == material.id
    assert idempotent["status"]["active_job"]["id"] == job.id

    cancelled = await cancel_material_ocr_job_endpoint(
        material.id,
        job.id,
        db=db,
        current_user=user_a,
    )
    assert cancelled["ok"] is True
    assert cancelled["job"]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_parse_toc_entries_markdown_table_and_over_limit_guard(ocr_env):
    table_toc = """
    | 章节 | 页码 |
    | --- | --- |
    | 第一章 绪论 | 1 |
    | 第二章 线性空间 | 12 |
    | 2.1 基与维数 | 16 |
    | 第三章 内积空间 | 30 |
    """
    entries = await parse_toc_entries_from_ocr_text(table_toc, page_count=50)
    assert len(entries) == 4
    assert entries[0] == {"title": "第一章 绪论", "level": 1, "start_page": 1, "end_page": 11}
    assert entries[1] == {"title": "第二章 线性空间", "level": 1, "start_page": 12, "end_page": 29}
    assert entries[2] == {"title": "2.1 基与维数", "level": 2, "start_page": 16, "end_page": 29}
    assert entries[3] == {"title": "第三章 内积空间", "level": 1, "start_page": 30, "end_page": 50}

    # >60 page PDF must reject scope="full" with 400 guiding TOC/chapter OCR
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "huge_stub.pdf", num_pages=1)
    huge_mat = Material(
        user_id=user_a.id,
        title="超厚扫描书",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=120,
    )
    db.add(huge_mat)
    await db.commit()
    await db.refresh(huge_mat)

    with pytest.raises(HTTPException) as exc_info:
        await start_material_ocr(
            db, user_a.id, huge_mat.id, scope="full", provider=_FakeVisionProvider(), run_inline=True
        )
    assert exc_info.value.status_code == 400

    # scope="pages" > 50 pages must also be rejected with 400
    with pytest.raises(HTTPException) as pages_exc:
        await start_material_ocr(
            db,
            user_a.id,
            huge_mat.id,
            scope="pages",
            start_page=1,
            end_page=55,
            provider=_FakeVisionProvider(),
            run_inline=True,
        )
    assert pages_exc.value.status_code == 400


@pytest.mark.asyncio
async def test_single_page_failure_resilience_and_pages_scope(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "flaky_pages.pdf", num_pages=3)

    material = Material(
        user_id=user_a.id,
        title="含故障页扫描讲义",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=3,
    )
    db.add(material)
    await db.commit()
    await db.refresh(material)

    class _FlakyVlm:
        model = "flaky-vlm"

        async def chat(self, messages, system_prompt=None, temperature=0.1, reasoning_effort=None) -> str:
            text_part = messages[0]["content"][0]["text"]
            if "第 2 页" in text_part:
                raise RuntimeError("transient upstream 502")
            if "第 1 页" in text_part:
                return "# 第一页成功"
            return "# 第三页成功"

    # Also verifies auto-deriving session_factory from db.bind when omitted!
    job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="pages",
        start_page=1,
        end_page=10,  # clamped to page_count=3
        provider=_FlakyVlm(),
        run_inline=True,
    )
    assert job["status"] == "completed"
    assert job["start_page"] == 1
    assert job["end_page"] == 3
    assert job["completed_pages"] == 2
    assert job["failed_pages"] == 1
    assert "P.2:" in (job["error_message"] or "")

    await db.refresh(material)
    assert material.content_status == "partial"
    assert "[P.1]\n# 第一页成功" in material.content
    assert "[P.3]\n# 第三页成功" in material.content
    assert "[P.2]" not in material.content


@pytest.mark.asyncio
async def test_toc_replaces_auto_placeholder_chunks_and_all_fail_marks_failed(ocr_env):
    db: AsyncSession = ocr_env["db"]
    user_a: User = ocr_env["user_a"]
    pdf_path = _create_synthetic_scanned_pdf(ocr_env["uploads_dir"] / "placeholder_book.pdf", num_pages=20)

    material = Material(
        user_id=user_a.id,
        title="带占位分块的扫描教材",
        file_path=to_repo_relative(pdf_path),
        file_type="pdf",
        content="",
        content_status="pending",
        outline_status="scanned",
        page_count=20,
    )
    db.add(material)
    await db.flush()
    db.add(
        Chapter(
            material_id=material.id,
            title="全文（第 1–20 页）",
            page_start=1,
            page_end=20,
            content=None,
            content_status="pending",
            order_index=0,
        )
    )
    await db.commit()
    await db.refresh(material)

    class _AlwaysFailVlm:
        model = "broken-vlm"

        async def chat(self, messages, system_prompt=None, temperature=0.1, reasoning_effort=None) -> str:
            raise RuntimeError("vision endpoint unavailable")

    failed_job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="toc",
        start_page=1,
        end_page=1,
        provider=_AlwaysFailVlm(),
        run_inline=True,
    )
    assert failed_job["status"] == "failed"
    assert failed_job["completed_pages"] == 0
    assert failed_job["failed_pages"] == 1
    await db.refresh(material)
    assert material.outline_status == "scanned"

    # Now succeed with TOC VLM -> placeholder chunk should be replaced by real chapters
    toc_vlm = _FakeVisionProvider(
        {
            1: "第一章 绪论 .... 1\n第二章 进阶 .... 10",
        }
    )
    ok_job = await start_material_ocr(
        db,
        user_a.id,
        material.id,
        scope="toc",
        start_page=1,
        end_page=1,
        provider=toc_vlm,
        run_inline=True,
    )
    assert ok_job["status"] == "completed"
    chapters = list(
        (
            await db.scalars(
                select(Chapter)
                .where(Chapter.material_id == material.id)
                .order_by(Chapter.order_index.asc())
            )
        ).all()
    )
    assert [(c.title, c.page_start, c.page_end) for c in chapters] == [
        ("第一章 绪论", 1, 9),
        ("第二章 进阶", 10, 20),
    ]

