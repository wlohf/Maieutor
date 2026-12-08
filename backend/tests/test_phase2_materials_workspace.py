"""Phase 2 tests: fast PDF TOC + lazy per-chapter extraction, auto workspace, chapter focus, and mindmap merge."""
from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models.goal import Goal
from app.models.material import Chapter, Material
from app.models.note import Note
from app.models.user import User
from app.services.chapter_focus_service import build_chapter_focus_context
from app.services.chapter_mindmap_service import build_book_outline_mindmap, merge_material_mindmaps
from app.services.material_service import MaterialService
from app.services.material_workspace_service import auto_prepare_material_workspace
from app.utils.file_extract import (
    extract_pdf_page_range,
    extract_pdf_toc_fast,
    split_long_chapter_sections,
)


def _create_text_pdf_with_bookmarks(path: Path, page_texts: list[str], bookmarks: list[tuple[str, int]]) -> None:
    """Create a real valid PDF with selectable text streams and bookmarks using pypdf only."""
    writer = PdfWriter()
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            # Minimal valid PDF Type1 Helvetica text content stream
            from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1", errors="replace"))
            font_dict = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dict})
            })
            page[NameObject("/Contents")] = writer._add_object(stream)
    for title, page_index_zero_based in bookmarks:
        writer.add_outline_item(title, page_index_zero_based)
    with path.open("wb") as handle:
        writer.write(handle)


@pytest.mark.asyncio
async def test_fast_pdf_toc_lazy_chapter_extraction_and_subsplit(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "PDF_LAZY_PAGE_THRESHOLD", 10)
    monkeypatch.setattr(settings, "CHAPTER_SUBSPLIT_CHARS", 4000)

    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    pdf_path = uploads / "textbook.pdf"
    page_texts = [
        f"Page {i + 1} content body: " + (
            f"CHAPTER_3_UNIQUE_TOKEN_P{i + 1} " + ("eigenvalue detail " * 35)
            if 4 <= i <= 9
            else f"other chapter body p{i + 1} " * 5
        )
        for i in range(12)
    ]
    _create_text_pdf_with_bookmarks(
        pdf_path,
        page_texts,
        [
            ("Preface and Introduction", 0),
            ("Chapter 1 Foundations", 2),
            ("Chapter 3 Eigenvalues", 4),
            ("Chapter 4 Singular Values", 10),
        ],
    )

    fast = extract_pdf_toc_fast(pdf_path)
    assert fast["page_count"] == 12
    assert fast["source"] == "pdf_bookmarks"
    assert fast["is_scanned"] is False
    assert [e["title"] for e in fast["entries"]] == [
        "Preface and Introduction",
        "Chapter 1 Foundations",
        "Chapter 3 Eigenvalues",
        "Chapter 4 Singular Values",
    ]
    assert fast["entries"][2]["page_start"] == 5
    assert fast["entries"][2]["page_end"] == 10

    # Pure page range extraction touches ONLY Chapter 3 pages 5..10
    ch3_raw = extract_pdf_page_range(pdf_path, 5, 10)
    assert "CHAPTER_3_UNIQUE_TOKEN_P5" in ch3_raw
    assert "CHAPTER_3_UNIQUE_TOKEN_P10" in ch3_raw
    assert "other chapter body p1" not in ch3_raw
    assert "other chapter body p12" not in ch3_raw

    # End-to-end DB upload uses lazy PDF mode and lazily extracts only Chapter 3
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "p2.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            user = User(username="p2_learner", email="p2@example.invalid", hashed_password="h", is_active=True)
            db.add(user)
            await db.flush()

            svc = MaterialService(db)
            material = await svc.create_material(
                title="Linear Algebra Done Right",
                file_path="uploads/textbook.pdf",
                file_type="pdf",
                sync_to_rag=False,
                user_id=int(user.id),
            )
            assert material.page_count == 12
            assert material.outline_status == "ready"
            assert material.content_status == "partial"
            assert material.book_mindmap_source and "Chapter 3 Eigenvalues" in material.book_mindmap_source

            chapters = list(
                (
                    await db.scalars(
                        select(Chapter)
                        .where(Chapter.material_id == material.id)
                        .order_by(Chapter.order_index.asc())
                    )
                ).all()
            )
            assert len(chapters) == 4
            assert all(ch.content_status == "pending" for ch in chapters)
            assert all(ch.content is None for ch in chapters)

            ch3 = chapters[2]
            extracted = await svc.ensure_chapter_content(material.id, ch3.id, user_id=int(user.id))
            assert extracted["extracted_now"] is True
            assert extracted["content_status"] == "ready"
            assert "CHAPTER_3_UNIQUE_TOKEN_P5" in extracted["content"]
            assert "other chapter body p1 " not in extracted["content"]
            # Oversized chapter (> 4000 chars in test) auto-splits into child sub-chapters
            assert extracted["subchapters_created"] >= 2
            assert len(extracted["subchapters"]) >= 2

            # Other chapters remain pending (never touched!)
            ch1_fresh = await db.get(Chapter, chapters[1].id)
            assert ch1_fresh.content_status == "pending"
            assert ch1_fresh.content is None
    finally:
        await engine.dispose()


def test_scanned_pdf_detection_and_long_chapter_subsplit(tmp_path):
    scanned_pdf = tmp_path / "scanned.pdf"
    _create_text_pdf_with_bookmarks(scanned_pdf, ["", "", "", ""], [])
    res = extract_pdf_toc_fast(scanned_pdf)
    assert res["page_count"] == 4
    assert res["is_scanned"] is True
    assert res["source"] == "pdf_scanned"

    # Sub-heading split test
    long_md = (
        "## 3.1 特征值定义\n" + ("定义细节 " * 700) + "\n\n"
        "## 3.2 相似对角化条件\n" + ("对角化条件 " * 700) + "\n\n"
        "## 3.3 实对称矩阵正交分解\n" + ("正交分解 " * 700)
    )
    sections = split_long_chapter_sections(long_md, threshold=5000)
    assert len(sections) == 3
    assert sections[0]["title"].startswith("3.1")
    assert sections[2]["title"].startswith("3.3")


@pytest.mark.asyncio
async def test_workspace_auto_prepare_dynamic_order_focus_and_mindmap_merge(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "p2_ws.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            user = User(username="ws_user", email="ws@example.invalid", hashed_password="h", is_active=True)
            db.add(user)
            await db.flush()

            md_content = (
                "# 前言与导论\n本书背景简介与阅读指南。\n\n"
                "# 第一章 梯度下降直觉\n梯度指向函数上升最快的方向，负梯度下降。\n\n"
                "# 第二章 反向传播链式法则\nCHAPTER_2_SECRET_PROOF 误差从输出层逐层回传。\n\n"
                "# 第三章 注意力机制\nQuery 与 Key 点积计算相关性权重。\n\n"
                "# 附录 参考文献\n经典论文列表。\n"
            )
            material = Material(
                user_id=user.id,
                title="深度学习精要",
                file_type="md",
                content=md_content,
                content_status="extracted",
            )
            db.add(material)
            await db.flush()
            uid = int(user.id)
            mat_id = int(material.id)

            # T2.2: Auto-prepare workspace creates book mindmap, active goal, and dynamic reordered route (0 approval wall)
            ws = await auto_prepare_material_workspace(db, uid, mat_id)
            assert ws["outline_status"] == "ready"
            assert ws["goal_id"] is not None
            goal = await db.get(Goal, ws["goal_id"])
            assert goal is not None and goal.status == "active"
            assert "root((深度学习精要))" in ws["book_mindmap_source"]
            steps = ws["dynamic_roadmap"]["steps"]
            assert len(steps) == 5
            # Deterministic fallback prioritizes core chapters ahead of skippable intro & appendix!
            assert ws["dynamic_roadmap"]["reordered"] is True
            assert steps[0]["title"] == "第一章 梯度下降直觉"
            intro_step = next(s for s in steps if "前言" in s["title"])
            assert intro_step["skippable"] is True

            # T2.3: Strict single-chapter focus context (guided vs diagnostic)
            ch2 = next(c for c in ws["chapters"] if "反向传播" in c["title"])
            guided_ctx = await build_chapter_focus_context(
                db, user_id=uid, chapter_id=ch2["id"], study_mode="guided", is_opening_turn=True
            )
            assert guided_ctx is not None
            assert "CHAPTER_2_SECRET_PROOF" in guided_ctx["prompt_block"]
            assert "Query 与 Key 点积" not in guided_ctx["prompt_block"]  # No Chapter 3 leakage!
            assert "上一章：第一章 梯度下降直觉" in guided_ctx["prompt_block"]
            assert "下一章：第三章 注意力机制" in guided_ctx["prompt_block"]
            assert "从头带我学" in guided_ctx["prompt_block"]

            diag_ctx = await build_chapter_focus_context(
                db, user_id=uid, chapter_id=ch2["id"], study_mode="diagnostic", is_opening_turn=True
            )
            assert diag_ctx is not None
            assert "present_question_set" in diag_ctx["prompt_block"]

            # T2.3: Programmatic zero-LLM merge of chapter fine-grained mindmaps into full-book mindmap
            ch2_row = await db.get(Chapter, ch2["id"])
            ch3 = next(c for c in ws["chapters"] if "注意力" in c["title"])
            ch3_row = await db.get(Chapter, ch3["id"])
            ch2_row.mindmap_source = (
                "mindmap\n"
                "  root((反向传播))\n"
                "    链式法则分解\n"
                "      局部梯度 x 上游梯度\n"
                "    常见坑点\n"
                "      Sigmoid 饱和导致梯度消失\n"
            )
            ch3_row.mindmap_source = (
                "mindmap\n"
                "  root((注意力机制))\n"
                "    缩放点积\n"
                "      除以 sqrt(d_k) 防止 Softmax 饱和\n"
            )
            await db.commit()

            all_chapters = list(
                (
                    await db.scalars(
                        select(Chapter).where(Chapter.material_id == mat_id).order_by(Chapter.order_index.asc())
                    )
                ).all()
            )
            merged = merge_material_mindmaps("深度学习精要", all_chapters)
            assert merged["chapters_with_mindmap"] == 2
            assert "局部梯度 x 上游梯度" in merged["merged_mindmap_source"]
            assert "Sigmoid 饱和导致梯度消失" in merged["merged_mindmap_source"]
            assert "除以 sqrt（d_k） 防止 Softmax 饱和" in merged["merged_mindmap_source"]
            # Unstudied Chapter 1 stays clean as a compact placeholder
            assert "第一章 梯度下降直觉" in merged["merged_mindmap_source"]

            # Router-level test for saving mindmap & exporting merged mindmap to Note
            from app.routers.materials import (
                ChapterMindmapUpdateBody,
                MindmapExportNoteBody,
                export_material_mindmap_to_note_endpoint,
                update_chapter_mindmap_endpoint,
            )

            fresh_user = await db.get(User, uid)
            saved_res = await update_chapter_mindmap_endpoint(
                mat_id,
                ch2["id"],
                ChapterMindmapUpdateBody(
                    mindmap_source="mindmap\n  root((反向传播))\n    梯度回传\n      链式法则相乘\n"
                ),
                db=db,
                current_user=fresh_user,
            )
            assert saved_res["chapters_with_mindmap"] == 2
            assert "链式法则相乘" in saved_res["merged_mindmap_source"]

            exported = await export_material_mindmap_to_note_endpoint(
                mat_id,
                MindmapExportNoteBody(scope="merged"),
                db=db,
                current_user=fresh_user,
            )
            note = await db.get(Note, exported["note_id"])
            assert note is not None
            assert note.material_id == mat_id
            assert "```mindmap" in note.content
            assert "链式法则相乘" in note.content
            assert "除以 sqrt（d_k） 防止 Softmax 饱和" in note.content
    finally:
        await engine.dispose()
