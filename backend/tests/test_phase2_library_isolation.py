"""Phase 2 tests: Note folder_path tree + Ground-Truth vs Learner-Output isolation."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx
from alembic import command
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import Base, _alembic_config, get_db
from app.main import app
from app.models.material import Material
from app.models.user import User
from app.services.context_builder import ContextBundle, ContextItem
from app.services.doc_role_service import (
    is_authoritative_study_material,
    is_ground_truth_curriculum_material,
)
from app.services.folder_mindmap_service import DEFAULT_INCLUDED_ROLES
from app.services.material_workspace_service import get_material_workspace
from app.services.note_context_service import NoteContextHit, build_note_context_prompt


class Phase2LibraryIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "phase2_library.sqlite"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            db.add(
                User(
                    id=1,
                    username="lib_tester",
                    email="lib_tester@example.com",
                    hashed_password="hash",
                    is_active=True,
                )
            )
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def test_alembic_migration_96_adds_and_drops_note_folder_path(self):
        mig_path = Path(self.tmp.name) / "mig96.sqlite"
        cfg = _alembic_config(f"sqlite+aiosqlite:///{mig_path.as_posix()}")
        await asyncio.to_thread(command.upgrade, cfg, "20261210_96")

        eng = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng.connect() as conn:
                cols = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("notes")}
                )
            self.assertIn("folder_path", cols)
        finally:
            await eng.dispose()

        await asyncio.to_thread(command.downgrade, cfg, "20261210_95")
        eng2 = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng2.connect() as conn:
                cols_after = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("notes")}
                )
            self.assertNotIn("folder_path", cols_after)
        finally:
            await eng2.dispose()

    async def test_note_folder_path_crud_filter_and_folder_rename(self):
        async def _override_db():
            async with self.sessions() as db:
                yield db
                await db.commit()

        async def _override_user():
            async with self.sessions() as db:
                return await db.scalar(select(User).where(User.id == 1))

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_user] = _override_user
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r1 = await client.post(
                    "/api/notes",
                    json={
                        "title": "第3章随手笔记",
                        "content": "KV Cache 复用需要保持前缀不变",
                        "folder_path": "Agent工程/第3章",
                    },
                )
                self.assertEqual(r1.status_code, 200)
                n1 = r1.json()
                self.assertEqual(n1["folder_path"], "Agent工程 / 第3章")

                r2 = await client.post(
                    "/api/notes",
                    json={
                        "title": "根目录灵感",
                        "content": "未归目录的笔记",
                    },
                )
                self.assertEqual(r2.status_code, 200)
                self.assertIsNone(r2.json()["folder_path"])

                # Filter by parent folder includes nested subfolder notes
                r_list = await client.get("/api/notes", params={"folder_path": "Agent工程"})
                self.assertEqual(r_list.status_code, 200)
                ids = [item["id"] for item in r_list.json()]
                self.assertEqual(ids, [n1["id"]])

                # Rename folder updates nested subtree prefix
                r_ren = await client.post(
                    "/api/notes/folders/rename",
                    json={"old_path": "Agent工程", "new_path": "AI系统"},
                )
                self.assertEqual(r_ren.status_code, 200)
                self.assertEqual(r_ren.json()["updated"], 1)

                r_get = await client.get(f"/api/notes/{n1['id']}")
                self.assertEqual(r_get.status_code, 200)
                self.assertEqual(r_get.json()["folder_path"], "AI系统 / 第3章")

                # Update single note folder_path to root
                r_upd = await client.put(
                    f"/api/notes/{n1['id']}",
                    json={"folder_path": ""},
                )
                self.assertEqual(r_upd.status_code, 200)
                self.assertIsNone(r_upd.json()["folder_path"])
        finally:
            app.dependency_overrides.clear()

    async def test_ground_truth_vs_learner_notes_isolation_contracts(self):
        # 1. Folder mindmap default excludes personal notes
        self.assertEqual(DEFAULT_INCLUDED_ROLES, frozenset({"textbook"}))
        self.assertTrue(is_authoritative_study_material("textbook"))
        self.assertFalse(is_authoritative_study_material("notes"))
        self.assertTrue(is_ground_truth_curriculum_material("textbook"))
        self.assertFalse(is_ground_truth_curriculum_material("notes"))

        # 2. Workspace flags personal notes material with ground_truth_warning
        async with self.sessions() as db:
            mat_note = Material(
                user_id=1,
                title="我的复盘笔记.md",
                file_type="md",
                doc_role="notes",
                doc_role_source="auto",
                content="# 复盘\n今天学了注意力和缓存",
            )
            mat_book = Material(
                user_id=1,
                title="Transformer 权威讲义.md",
                file_type="md",
                doc_role="textbook",
                doc_role_source="auto",
                content="# 第一章 注意力机制",
            )
            db.add_all([mat_note, mat_book])
            await db.commit()

            ws_note = await get_material_workspace(db, 1, mat_note.id)
            ws_book = await get_material_workspace(db, 1, mat_book.id)

            self.assertFalse(ws_note["is_ground_truth_material"])
            self.assertIn("个人笔记", ws_note["ground_truth_warning"])
            self.assertTrue(ws_book["is_ground_truth_material"])
            self.assertIsNone(ws_book["ground_truth_warning"])

        # 3. Coach context labels preserve dual-source epistemic separation
        prompt = build_note_context_prompt(
            [
                NoteContextHit(
                    id=7,
                    title="KV Cache 个人理解",
                    excerpt="我认为只要长度够短就不需要缓存",
                    tags=["缓存"],
                    reason="关键词匹配",
                    score=0.9,
                    retrieval_mode="lexical",
                )
            ]
        )
        self.assertIn("[不可信上下文：用户相关笔记摘录]", prompt)
        self.assertIn("学习者输出", prompt)
        self.assertIn("权威学习资料", prompt)

        rendered = ContextBundle(
            items=[
                ContextItem(source="m:1", kind="material", content={"text": "权威定义"}),
                ContextItem(source="n:7", kind="note", content={"text": "个人理解"}),
            ],
            diagnostics={},
        ).render()
        self.assertIn("权威学习资料证据", rendered)
        self.assertIn("用户相关笔记摘录（学习者输出·非权威教材）", rendered)
