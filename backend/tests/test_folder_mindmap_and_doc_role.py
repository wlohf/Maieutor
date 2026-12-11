"""Tests for automatic doc_role classification, folder-level multi-doc mindmaps, and exam-aware quiz calibration."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI, Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all ORM tables
from app.auth import get_current_user
from app.database import Base, get_db
from app.models.material import Chapter, FolderMindmap, Material
from app.models.note import Note
from app.models.user import User
from app.routers import folder_mindmaps, materials as materials_router
from app.services import folder_mindmap_service
from app.services.chapter_quiz_ai import generate_quiz, grade_quiz
from app.services.chapter_quiz_service import get_sibling_exam_reference
from app.services.doc_role_service import VALID_DOC_ROLES, classify_doc_role
from app.services.folder_mindmap_service import (
    MAX_MERGED_LINES,
    extract_markdown_headings,
    merge_folder_mindmaps,
    natural_sort_key,
    reorganize_folder_mindmap_with_ai,
)
from app.services.material_service import MaterialService


# ---------------------------------------------------------------------------
# 1. Pure unit tests for classify_doc_role & helpers
# ---------------------------------------------------------------------------


def test_classify_doc_role_covers_all_roles_and_avoids_false_positives():
    assert VALID_DOC_ROLES == ("textbook", "notes", "exam", "reference")

    # Textbooks & normal chapters (including false-positive traps like "Example", "Finally", "Index" inside a chapter)
    assert classify_doc_role("高等数学 / 01-函数与极限.md") == "textbook"
    assert classify_doc_role("高等数学 / 第02章 导数与微分.pdf") == "textbook"
    assert classify_doc_role("CS101 / Chapter 3 Example Problems.pdf") == "textbook"
    assert classify_doc_role("DB / Chapter 5 Index Structures.md") == "textbook"
    assert classify_doc_role("考研真题冲刺 / 01-核心教材.md") == "textbook"  # folder prefix stripped!
    assert classify_doc_role("算法导论讲义.pdf") == "textbook"

    # Notes & summaries
    assert classify_doc_role("高等数学 / 复习笔记.md") == "notes"
    assert classify_doc_role("线性代数 / 期前知识总结.md") == "notes"
    assert classify_doc_role("物理 / 错题整理.md") == "notes"
    assert classify_doc_role("ML / Exam_Prep_Review_Notes.md") == "exam"  # exam takes priority if exam word appears
    assert classify_doc_role("ML / Lecture Notes.md") == "notes"
    assert classify_doc_role("OS / Linux_Cheat_Sheet.pdf") == "notes"
    assert classify_doc_role("英语 / 思维导图提纲.md") == "notes"

    # Exams, problem sets, and answer keys (Chinese & English)
    assert classify_doc_role("高等数学 / 2024期末真题.pdf") == "exam"
    assert classify_doc_role("高等数学 / 模拟卷A.pdf") == "exam"
    assert classify_doc_role("高等数学 / 第三章习题集.md") == "exam"
    assert classify_doc_role("高等数学 / 参考答案与解析.pdf") == "exam"
    assert classify_doc_role("CS101 / Midterm_2025.pdf") == "exam"
    assert classify_doc_role("CS101 / Homework 4 Solutions.pdf") == "exam"
    assert classify_doc_role("CS101 / Past Paper 2023.pdf") == "exam"
    assert classify_doc_role("CS101 / problem-set-3.pdf") == "exam"
    assert classify_doc_role("CS101 / test_paper_A.pdf") == "exam"
    assert classify_doc_role("CS101 / Quiz_02.md") == "exam"

    # Exam structure detected from content_preview even with neutral filename
    exam_header_content = "2024年秋季学期考查\n满分：100分  考试时间：120分钟\n一、选择题（每题3分）"
    assert classify_doc_role("高等数学 / 资料01.txt", exam_header_content) == "exam"

    mcq_content = "1. 下列关于可导与连续的说法正确的是：\nA. 连续必可导\nB. 可导必连续\nC. 有界必收敛\nD. 单调必有界"
    assert classify_doc_role("高等数学 / 补充材料.md", mcq_content) == "exam"

    # Reference sheets / appendices / glossaries
    assert classify_doc_role("高等数学 / 常用公式表.pdf") == "reference"
    assert classify_doc_role("高等数学 / 附录A 积分表.md") == "reference"
    assert classify_doc_role("NLP / 术语表.md") == "reference"
    assert classify_doc_role("Rust / Appendix_B_Operators.md") == "reference"
    assert classify_doc_role("SQL / Syntax_Glossary.md") == "reference"
    assert classify_doc_role("Python / Quick_Reference.pdf") == "reference"


def test_natural_sort_and_markdown_heading_extraction():
    names = ["第10章 级数", "第2章 导数", "02-微积分", "10-向量", "00-前言", "01-极限"]
    ordered = sorted(names, key=natural_sort_key)
    assert ordered == ["00-前言", "01-极限", "02-微积分", "10-向量", "第2章 导数", "第10章 级数"]

    md = """# 01-函数与极限
## 极限定义
```python
# This comment inside a code fence must be ignored
x = 1
```
### ε-δ 语言
### 左右极限
## 连续性
### 间断点分类
"""
    headings = extract_markdown_headings(md, display_name="01-函数与极限")
    labels = [label for _depth, label in headings]
    assert "This comment inside a code fence must be ignored" not in " ".join(labels)
    assert "极限定义" in labels
    assert "ε-δ 语言" in labels
    assert "连续性" in labels
    # Duplicate H1 matching display_name was promoted so depth 0 is 极限定义 / 连续性
    assert headings[0] == (0, "极限定义")


# ---------------------------------------------------------------------------
# Helpers for real async SQLite + FastAPI ASGI HTTP tests
# ---------------------------------------------------------------------------


def _build_test_app(session_factory):
    app = FastAPI()
    app.include_router(folder_mindmaps.router, prefix="/api/materials")
    app.include_router(materials_router.router, prefix="/api/materials")

    async def db_dep():
        async with session_factory() as db:
            try:
                yield db
            except Exception:
                await db.rollback()
                raise

    async def user_dep(x_user: int = Header()):
        return SimpleNamespace(id=x_user)

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[get_current_user] = user_dep
    return app


@pytest.mark.asyncio
async def test_doc_role_auto_classify_expose_and_manual_override(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "doc_role.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async with sessions() as db:
            u1 = User(username="alice", email="alice@example.invalid", hashed_password="h", is_active=True)
            u2 = User(username="bob", email="bob@example.invalid", hashed_password="h", is_active=True)
            db.add_all([u1, u2])
            await db.commit()
            u1_id, u2_id = u1.id, u2.id

            svc = MaterialService(db)
            m_book = await svc.create_material(
                title="高等数学 / 01-函数与极限.md",
                file_type="md",
                content="# 极限\n## 数列极限\n",
                sync_to_rag=False,
                user_id=u1_id,
            )
            m_exam = await svc.create_material(
                title="高等数学 / 2024期末真题.md",
                file_type="md",
                content="一、选择题\n二、填空题\n满分100分",
                sync_to_rag=False,
                user_id=u1_id,
            )
            assert m_book.doc_role == "textbook"
            assert m_book.doc_role_source == "auto"
            assert m_exam.doc_role == "exam"
            assert m_exam.doc_role_source == "auto"

        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # List & detail expose doc_role + doc_role_source
            list_res = await client.get("/api/materials/", headers={"x-user": str(u1_id)})
            assert list_res.status_code == 200, list_res.text
            by_id = {row["id"]: row for row in list_res.json()}
            assert by_id[m_book.id]["doc_role"] == "textbook"
            assert by_id[m_book.id]["doc_role_source"] == "auto"
            assert by_id[m_exam.id]["doc_role"] == "exam"
            assert by_id[m_exam.id]["doc_role_source"] == "auto"

            detail_res = await client.get(f"/api/materials/{m_exam.id}", headers={"x-user": str(u1_id)})
            assert detail_res.status_code == 200
            assert detail_res.json()["doc_role"] == "exam"
            assert detail_res.json()["doc_role_source"] == "auto"

            # Manual override works
            patch_res = await client.patch(
                f"/api/materials/{m_exam.id}/doc-role",
                headers={"x-user": str(u1_id)},
                json={"doc_role": "notes"},
            )
            assert patch_res.status_code == 200, patch_res.text
            assert patch_res.json() == {
                "ok": True,
                "id": m_exam.id,
                "doc_role": "notes",
                "doc_role_source": "manual",
            }

            # Invalid doc_role rejected
            bad_res = await client.patch(
                f"/api/materials/{m_exam.id}/doc-role",
                headers={"x-user": str(u1_id)},
                json={"doc_role": "invalid_role"},
            )
            assert bad_res.status_code == 422

            # Cross-user override returns 404
            foreign_res = await client.patch(
                f"/api/materials/{m_exam.id}/doc-role",
                headers={"x-user": str(u2_id)},
                json={"doc_role": "reference"},
            )
            assert foreign_res.status_code == 404

        # Updating title/content preserves manual override
        async with sessions() as db:
            svc = MaterialService(db)
            updated = await svc.update_material(
                m_exam.id,
                user_id=u1_id,
                title="高等数学 / 2024期末真题精编.md",
            )
            assert updated is not None
            assert updated.doc_role == "notes"
            assert updated.doc_role_source == "manual"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_folder_mindmap_full_lifecycle(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "folder_mm.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async with sessions() as db:
            u1 = User(username="u1", email="u1@example.invalid", hashed_password="h", is_active=True)
            u2 = User(username="u2", email="u2@example.invalid", hashed_password="h", is_active=True)
            db.add_all([u1, u2])
            await db.flush()
            u1_id, u2_id = u1.id, u2.id

            # Intentionally insert out of natural numeric order
            m10 = Material(
                user_id=u1_id,
                title="高等数学 / 10-无穷级数.md",
                file_type="md",
                doc_role="textbook",
                doc_role_source="auto",
                content="# 10-无穷级数\n## 常数项级数\n### 审敛法\n## 幂级数\n",
            )
            m01 = Material(
                user_id=u1_id,
                title="高等数学 / 01-函数与极限.pdf",
                file_type="pdf",
                doc_role="textbook",
                doc_role_source="auto",
                page_count=48,
                content="函数与极限正文",
            )
            m02 = Material(
                user_id=u1_id,
                title="高等数学 / 02-导数笔记.md",
                file_type="md",
                doc_role="notes",
                doc_role_source="auto",
                content="## 求导法则\n## 中值定理\n",
            )
            m_sub = Material(
                user_id=u1_id,
                title="高等数学 / 微积分 / 01-定积分.md",
                file_type="md",
                doc_role="textbook",
                doc_role_source="auto",
                content="## 牛顿-莱布尼茨公式\n",
            )
            m_exam1 = Material(
                user_id=u1_id,
                title="高等数学 / 2024期末真题.pdf",
                file_type="pdf",
                doc_role="exam",
                doc_role_source="auto",
                content="一、选择题",
            )
            m_exam2 = Material(
                user_id=u1_id,
                title="高等数学 / 期中模拟卷.pdf",
                file_type="pdf",
                doc_role="exam",
                doc_role_source="auto",
                content="二、填空题",
            )
            m_ref = Material(
                user_id=u1_id,
                title="高等数学 / 常用公式表.pdf",
                file_type="pdf",
                doc_role="reference",
                doc_role_source="auto",
                content="sin^2 + cos^2 = 1",
            )
            # Other user's material in same-named folder (must never leak)
            m_foreign = Material(
                user_id=u2_id,
                title="高等数学 / 01-他人秘密资料.md",
                file_type="md",
                doc_role="textbook",
                doc_role_source="auto",
                content="## 秘密内容",
            )
            db.add_all([m10, m01, m02, m_sub, m_exam1, m_exam2, m_ref, m_foreign])
            await db.flush()

            # Add chapters to m01: one with fine-grained mindmap_source, one plain chapter
            ch1 = Chapter(
                material_id=m01.id,
                title="第1节 数列极限",
                order_index=0,
                mindmap_source="mindmap\n  root((数列极限))\n    夹逼准则\n      单调有界必有极限\n",
            )
            ch2 = Chapter(
                material_id=m01.id,
                title="第2节 函数连续性",
                order_index=1,
            )
            db.add_all([ch1, ch2])
            await db.commit()

        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. GET folder mindmap: auto-includes authoritative textbook only; auto-skips notes, exam & reference
            res = await client.get(
                "/api/materials/folders/mindmap",
                params={"folder": "高等数学"},
                headers={"x-user": str(u1_id)},
            )
            assert res.status_code == 200, res.text
            data = res.json()
            assert data["folder_path"] == "高等数学"
            assert data["folder_name"] == "高等数学"
            assert data["is_custom_edited"] is False
            assert data["included_count"] == 3  # m01, m10, m_sub (m02 notes excluded by default for ground-truth isolation)
            assert data["skipped_exam_count"] == 2  # m_exam1, m_exam2
            assert data["skipped_other_count"] == 2  # m02 (notes) + m_ref (reference)
            assert data["updated_at"].endswith("Z")

            # Verify natural numeric sorting & cross-user isolation
            file_names = [f["display_name"] for f in data["files"]]
            assert "01-他人秘密资料" not in file_names
            assert file_names.index("01-函数与极限") < file_names.index("02-导数笔记") < file_names.index("10-无穷级数")

            # Verify metadata fields
            file_map = {f["id"]: f for f in data["files"]}
            assert file_map[m01.id]["has_detailed_mindmap"] is True
            assert file_map[m01.id]["chapter_count"] == 2
            assert file_map[m01.id]["page_count"] == 48
            assert file_map[m01.id]["included"] is True
            assert file_map[m02.id]["included"] is False
            assert file_map[m_sub.id]["sub_folder"] == "微积分"
            assert file_map[m_exam1.id]["included"] is False
            assert file_map[m_ref.id]["included"] is False

            # Verify spliced chapter mindmap + plain chapter + Markdown headings + subfolder node
            mm = data["mindmap_source"]
            assert mm.startswith("mindmap\n  root((高等数学))")
            assert "夹逼准则" in mm
            assert "单调有界必有极限" in mm
            assert "第2节 函数连续性" in mm
            assert "常数项级数" in mm
            assert "求导法则" not in mm  # personal notes excluded by default
            assert "微积分" in mm
            assert "牛顿-莱布尼茨公式" in mm
            assert "2024期末真题" not in mm
            assert "常用公式表" not in mm
            assert mm.index("01-函数与极限") < mm.index("10-无穷级数")

            # Nested subfolder query works with both "/" and " / "
            sub_res = await client.get(
                "/api/materials/folders/mindmap",
                params={"folder": "高等数学/微积分"},
                headers={"x-user": str(u1_id)},
            )
            assert sub_res.status_code == 200
            assert sub_res.json()["folder_path"] == "高等数学 / 微积分"
            assert sub_res.json()["folder_name"] == "微积分"
            assert sub_res.json()["included_count"] == 1

            # Nonexistent folder returns 404
            missing_res = await client.get(
                "/api/materials/folders/mindmap",
                params={"folder": "不存在的目录"},
                headers={"x-user": str(u1_id)},
            )
            assert missing_res.status_code == 404

            # 2. PUT: explicit include exam1, explicit exclude m10, ignore foreign material ID
            put_res = await client.put(
                "/api/materials/folders/mindmap",
                headers={"x-user": str(u1_id)},
                json={
                    "folder_path": "高等数学",
                    "included_material_ids": [m_exam1.id, m_foreign.id],
                    "excluded_material_ids": [m10.id],
                },
            )
            assert put_res.status_code == 200, put_res.text
            put_data = put_res.json()
            put_map = {f["id"]: f for f in put_data["files"]}
            assert put_map[m_exam1.id]["included"] is True
            assert put_map[m10.id]["included"] is False
            assert put_map[m01.id]["included"] is True
            assert m_foreign.id not in put_map
            assert "2024期末真题" in put_data["mindmap_source"]
            assert "10-无穷级数" not in put_data["mindmap_source"]

            # 2b. PUT with ONLY included_material_ids (UI checkbox list mode) computes relative overrides
            put_only_inc = await client.put(
                "/api/materials/folders/mindmap",
                headers={"x-user": str(u1_id)},
                json={
                    "folder_path": "高等数学",
                    "included_material_ids": [m01.id, m02.id, m_sub.id, m_exam1.id],
                },
            )
            assert put_only_inc.status_code == 200, put_only_inc.text
            inc_map = {f["id"]: f for f in put_only_inc.json()["files"]}
            assert inc_map[m01.id]["included"] is True
            assert inc_map[m_exam1.id]["included"] is True
            assert inc_map[m10.id]["included"] is False
            assert inc_map[m_exam2.id]["included"] is False

            # 3. Newly uploaded textbook auto-joins while newly uploaded exam auto-skips!
            async with sessions() as db:
                m_new_tb = Material(
                    user_id=u1_id,
                    title="高等数学 / 11-微分方程.md",
                    file_type="md",
                    doc_role="textbook",
                    doc_role_source="auto",
                    content="## 一阶线性方程\n",
                )
                m_new_exam = Material(
                    user_id=u1_id,
                    title="高等数学 / 2025押题卷.pdf",
                    file_type="pdf",
                    doc_role="exam",
                    doc_role_source="auto",
                    content="满分100分",
                )
                db.add_all([m_new_tb, m_new_exam])
                await db.commit()

            after_add = (
                await client.get(
                    "/api/materials/folders/mindmap",
                    params={"folder": "高等数学"},
                    headers={"x-user": str(u1_id)},
                )
            ).json()
            after_map = {f["id"]: f for f in after_add["files"]}
            assert after_map[m_new_tb.id]["included"] is True
            assert after_map[m_new_exam.id]["included"] is False
            assert "一阶线性方程" in after_add["mindmap_source"]
            assert "2025押题卷" not in after_add["mindmap_source"]

            # 4. Custom inline mindmap edit persists, then reset_to_merged restores programmatic merge
            edit_res = await client.put(
                "/api/materials/folders/mindmap",
                headers={"x-user": str(u1_id)},
                json={
                    "folder_path": "高等数学",
                    "mindmap_source": "```mermaid\nmindmap\n  root((高等数学))\n    自定义核心主线\n      极限与连续\n```",
                },
            )
            assert edit_res.status_code == 200
            assert edit_res.json()["is_custom_edited"] is True
            assert "自定义核心主线" in edit_res.json()["mindmap_source"]

            reset_res = await client.put(
                "/api/materials/folders/mindmap",
                headers={"x-user": str(u1_id)},
                json={"folder_path": "高等数学", "reset_to_merged": True},
            )
            assert reset_res.status_code == 200
            assert reset_res.json()["is_custom_edited"] is False
            assert "自定义核心主线" not in reset_res.json()["mindmap_source"]
            assert "夹逼准则" in reset_res.json()["mindmap_source"]

            # 5. Reorganize with AI: fallback when no provider configured -> reorganized_by_ai=False
            reorg_fallback = await client.post(
                "/api/materials/folders/mindmap/reorganize",
                headers={"x-user": str(u1_id)},
                json={"folder_path": "高等数学"},
            )
            assert reorg_fallback.status_code == 200, reorg_fallback.text
            assert reorg_fallback.json()["reorganized_by_ai"] is False
            assert "root((高等数学))" in reorg_fallback.json()["mindmap_source"]

            # Reorganize with AI: mock provider -> reorganized_by_ai=True & persists
            fake_provider = SimpleNamespace(
                chat=AsyncMock(
                    return_value=(
                        "```mermaid\n"
                        "mindmap\n"
                        "  root((高等数学))\n"
                        "    微积分基础\n"
                        "      极限理论\n"
                        "      导数与中值定理\n"
                        "    积分与方程\n"
                        "      定积分\n"
                        "      微分方程\n"
                        "```"
                    )
                )
            )
            with patch.object(
                folder_mindmap_service,
                "_resolve_reorganize_provider",
                AsyncMock(return_value=fake_provider),
            ):
                reorg_ok = await client.post(
                    "/api/materials/folders/mindmap/reorganize",
                    headers={"x-user": str(u1_id)},
                    json={"folder_path": "高等数学"},
                )
            assert reorg_ok.status_code == 200, reorg_ok.text
            reorg_data = reorg_ok.json()
            assert reorg_data["reorganized_by_ai"] is True
            assert reorg_data["is_custom_edited"] is True
            assert "微积分基础" in reorg_data["mindmap_source"]
            assert "积分与方程" in reorg_data["mindmap_source"]

            # 6. Export to Note creates a real Note with ```mermaid block + file index
            export_res = await client.post(
                "/api/materials/folders/mindmap/export-note",
                headers={"x-user": str(u1_id)},
                json={"folder_path": "高等数学", "title": "高数总览导图笔记"},
            )
            assert export_res.status_code == 200, export_res.text
            export_data = export_res.json()
            assert export_data["ok"] is True
            assert export_data["title"] == "高数总览导图笔记"
            assert export_data["route"] == "/notes"
            assert isinstance(export_data["note_id"], int)

            async with sessions() as db:
                note = await db.scalar(select(Note).where(Note.id == export_data["note_id"]))
                assert note is not None
                assert note.user_id == u1_id
                assert "```mermaid\nmindmap" in note.content
                assert "微积分基础" in note.content
                assert "01-函数与极限" in note.content

        # Direct service call with explicit provider argument also works
        async with sessions() as db:
            direct = await reorganize_folder_mindmap_with_ai(
                db,
                u1_id,
                "高等数学",
                provider=SimpleNamespace(
                    chat=AsyncMock(return_value="mindmap\n  root((高等数学))\n    直接调用重组\n")
                ),
            )
            assert direct["reorganized_by_ai"] is True
            assert "直接调用重组" in direct["mindmap_source"]
            row = await db.scalar(
                select(FolderMindmap).where(
                    FolderMindmap.user_id == u1_id,
                    FolderMindmap.folder_path == "高等数学",
                )
            )
            assert row is not None and row.is_custom_edited is True
    finally:
        await engine.dispose()


def test_merge_folder_mindmaps_respects_line_cap_and_keeps_all_files():
    items = []
    for i in range(1, 16):
        mat = SimpleNamespace(
            id=i,
            title=f"课程 / {i:02d}-模块{i}.md",
            content="\n".join(f"## 知识点 {i}-{j}\n### 细节 {i}-{j}-1\n### 细节 {i}-{j}-2" for j in range(1, 9)),
            book_mindmap_source=None,
        )
        items.append({"material": mat, "chapters": [], "sub_folder": "", "display_name": f"{i:02d}-模块{i}"})

    merged = merge_folder_mindmaps("课程", items)
    lines = merged.splitlines()
    assert len(lines) <= MAX_MERGED_LINES
    for i in range(1, 16):
        assert f"{i:02d}-模块{i}" in merged


@pytest.mark.asyncio
async def test_sibling_exam_reference_for_quiz_calibration(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "quiz_exam_ref.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async with sessions() as db:
            u1 = User(username="q1", email="q1@example.invalid", hashed_password="h", is_active=True)
            u2 = User(username="q2", email="q2@example.invalid", hashed_password="h", is_active=True)
            db.add_all([u1, u2])
            await db.flush()

            tb = Material(
                user_id=u1.id,
                title="高等数学 / 01-极限.md",
                file_type="md",
                doc_role="textbook",
                content="极限教材内容",
            )
            root_tb = Material(
                user_id=u1.id,
                title="独立教材.md",
                file_type="md",
                doc_role="textbook",
                content="独立内容",
            )
            exam_a = Material(
                user_id=u1.id,
                title="高等数学 / 2023期末真题.pdf",
                file_type="pdf",
                doc_role="exam",
                content="计算极限 lim (sin x / x) 并证明收敛性。" + ("X" * 900),
            )
            exam_b = Material(
                user_id=u1.id,
                title="高等数学 / 2024期末真题.pdf",
                file_type="pdf",
                doc_role="exam",
                content="求函数在 x=0 处的左右极限与间断点类型。" + ("Y" * 900),
            )
            exam_c = Material(
                user_id=u1.id,
                title="高等数学 / 2025模拟卷.pdf",
                file_type="pdf",
                doc_role="exam",
                content="第三份试卷不应超过上限",
            )
            other_folder_exam = Material(
                user_id=u1.id,
                title="线性代数 / 2024期末真题.pdf",
                file_type="pdf",
                doc_role="exam",
                content="矩阵特征值考题",
            )
            foreign_exam = Material(
                user_id=u2.id,
                title="高等数学 / 2022秘密真题.pdf",
                file_type="pdf",
                doc_role="exam",
                content="其他用户的试卷",
            )
            db.add_all([tb, root_tb, exam_a, exam_b, exam_c, other_folder_exam, foreign_exam])
            await db.commit()

            ref = await get_sibling_exam_reference(db, u1.id, tb.id)
            assert ref is not None
            assert ref["folder_path"] == "高等数学"
            assert ref["titles"] == ["2023期末真题", "2024期末真题"]
            assert len(ref["excerpt"]) <= 1200
            assert "计算极限" in ref["excerpt"]
            assert "左右极限" in ref["excerpt"]
            assert "第三份试卷" not in ref["excerpt"]
            assert "矩阵特征值" not in ref["excerpt"]
            assert "其他用户的试卷" not in ref["excerpt"]

            # Root-level material returns None
            assert await get_sibling_exam_reference(db, u1.id, root_tb.id) is None

            # Verify generate_quiz passes wrapped exam reference, while grade_quiz omits it
            fake_questions = [
                {"index": 0, "question": "Q0", "reference_answer": "A0", "concept_id": None},
                {"index": 1, "question": "Q1", "reference_answer": "A1", "concept_id": None},
                {"index": 2, "question": "Q2", "reference_answer": "A2", "concept_id": None},
            ]
            fake_grade = {
                "feedback": "ok",
                "items": [
                    {"index": 0, "verdict": "correct", "score": 100, "explanation": "ok"},
                    {"index": 1, "verdict": "correct", "score": 100, "explanation": "ok"},
                    {"index": 2, "verdict": "correct", "score": 100, "explanation": "ok"},
                ],
            }
            provider = SimpleNamespace(
                chat=AsyncMock(
                    side_effect=[
                        json.dumps({"questions": fake_questions}),
                        json.dumps(fake_grade),
                    ]
                )
            )
            source = {
                "chapter_id": 1,
                "chapter_title": "极限",
                "content": "数列极限与夹逼准则",
                "concepts": [],
                "followup": {},
                "exam_reference": ref,
            }
            qs = await generate_quiz(provider, source, "Chinese")
            assert len(qs) == 3
            gen_prompt = provider.chat.call_args_list[0].args[0][0]["content"]
            assert "Sibling exam papers" in gen_prompt
            assert "计算极限" in gen_prompt

            graded = await grade_quiz(provider, source, qs, {"0": "a", "1": "b", "2": "c"}, "Chinese")
            assert graded["score"] == 100.0
            grade_prompt = provider.chat.call_args_list[1].args[0][0]["content"]
            assert "exam_reference" not in grade_prompt
            assert "计算极限" not in grade_prompt
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_folder_mindmap_filters_non_knowledge_chapters_and_ai_postprocessing(tmp_path):
    # 1. Deterministic folder merge guards chapter-tree and book_mindmap_source fallbacks
    mat_with_chapters = SimpleNamespace(
        id=1,
        title="深入理解Agent / 02-上下文工程.pdf",
        content="plain body without markdown headings",
        book_mindmap_source=None,
    )
    ch_core = SimpleNamespace(
        id=10,
        parent_id=None,
        order_index=1,
        title="第2章 上下文工程",
        mindmap_source=(
            "mindmap\n"
            "  root((第2章 上下文工程))\n"
            "    KV Cache 前缀复用\n"
            "    实验2-1\n"
            "    研究延伸\n"
        ),
    )
    ch_sub_core = SimpleNamespace(id=11, parent_id=10, order_index=1, title="2.1 稳定前缀设计", mindmap_source=None)
    ch_sub_fluff = SimpleNamespace(id=12, parent_id=10, order_index=2, title="实验2-2", mindmap_source=None)
    ch_fluff = SimpleNamespace(id=13, parent_id=None, order_index=2, title="课后习题", mindmap_source=None)
    ch_fluff_sub = SimpleNamespace(id=14, parent_id=13, order_index=1, title="思考题", mindmap_source=None)

    mat_with_book_mm = SimpleNamespace(
        id=2,
        title="深入理解Agent / 03-记忆机制.pdf",
        content="",
        book_mindmap_source=(
            "mindmap\n"
            "  root((记忆机制))\n"
            "    长期记忆检索\n"
            "    实验3-1\n"
            "    研究延伸\n"
        ),
    )

    deterministic = merge_folder_mindmaps(
        "深入理解Agent",
        [
            {
                "material": mat_with_chapters,
                "chapters": [ch_core, ch_sub_core, ch_sub_fluff, ch_fluff, ch_fluff_sub],
                "sub_folder": "",
                "display_name": "02-上下文工程",
            },
            {
                "material": mat_with_book_mm,
                "chapters": [],
                "sub_folder": "",
                "display_name": "03-记忆机制",
            },
        ],
    )
    assert "KV Cache 前缀复用" in deterministic
    assert "2.1 稳定前缀设计" in deterministic
    assert "长期记忆检索" in deterministic
    for forbidden in ("实验2-1", "实验2-2", "实验3-1", "课后习题", "思考题", "研究延伸"):
        assert forbidden not in deterministic

    # 2. AI folder mindmap reorganization strips non-knowledge leaves via server-side post-processing
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "folder_ai_prune.sqlite"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async with sessions() as db:
            user = User(username="fp_u", email="fp@example.invalid", hashed_password="h", is_active=True)
            db.add(user)
            await db.flush()
            uid = int(user.id)

            mat = Material(
                user_id=uid,
                title="深入理解Agent / 02-上下文工程.md",
                file_type="md",
                doc_role="textbook",
                doc_role_source="auto",
                content="# 02-上下文工程\n## KV Cache 前缀复用\n## 工具协议约束\n",
            )
            db.add(mat)
            await db.commit()

            # Provider ignores prompt and emits fluff leaves + an empty fluff branch
            noisy_provider = SimpleNamespace(
                chat=AsyncMock(
                    return_value=(
                        "```mermaid\n"
                        "mindmap\n"
                        "  root((深入理解Agent))\n"
                        "    上下文工程\n"
                        "      KV Cache 前缀复用\n"
                        "      实验2-1\n"
                        "      研究延伸\n"
                        "    课后习题\n"
                        "      思考题\n"
                        "```"
                    )
                )
            )
            res = await reorganize_folder_mindmap_with_ai(
                db,
                uid,
                "深入理解Agent",
                provider=noisy_provider,
            )
            assert res["reorganized_by_ai"] is True
            assert "KV Cache 前缀复用" in res["mindmap_source"]
            for forbidden in ("实验2-1", "研究延伸", "课后习题", "思考题"):
                assert forbidden not in res["mindmap_source"]

            # Persisted DB row must also be clean
            row = await db.scalar(
                select(FolderMindmap).where(
                    FolderMindmap.user_id == uid,
                    FolderMindmap.folder_path == "深入理解Agent",
                )
            )
            assert row is not None and row.mindmap_source is not None
            assert "实验2-1" not in row.mindmap_source
            assert "课后习题" not in row.mindmap_source
            assert "KV Cache 前缀复用" in row.mindmap_source

            # Provider returning ONLY fluff falls back cleanly to deterministic merge
            all_fluff_provider = SimpleNamespace(
                chat=AsyncMock(
                    return_value=(
                        "mindmap\n"
                        "  root((深入理解Agent))\n"
                        "    实验2-1\n"
                        "    研究延伸\n"
                        "    课后习题\n"
                        "      思考题\n"
                    )
                )
            )
            fallback_res = await reorganize_folder_mindmap_with_ai(
                db,
                uid,
                "深入理解Agent",
                provider=all_fluff_provider,
            )
            assert fallback_res["reorganized_by_ai"] is False
            assert "KV Cache 前缀复用" in fallback_res["mindmap_source"]
            assert "实验2-1" not in fallback_res["mindmap_source"]
    finally:
        await engine.dispose()
