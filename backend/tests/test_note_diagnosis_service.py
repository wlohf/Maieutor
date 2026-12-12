"""Phase 3 tests: Nightly personal-note diagnosis -> next-day Socratic counterexample probes."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from alembic import command
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import Base, _alembic_config, get_db
from app.main import app
from app.models.coach import CoachPreference
from app.models.material import Material
from app.models.note import Note
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.models.user import User
from app.services.learning_focus_service import resolve_learning_focus
from app.services.note_diagnosis_service import (
    diagnose_note,
    diagnose_recent_notes_for_user,
    list_active_note_probes,
    run_nightly_note_diagnosis_cycle,
    sanitize_socratic_probe,
)


class _StubDiagnosisProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = 0
        self.closed = False

    async def chat(self, messages, system_prompt=None, temperature=0.15):
        self.calls += 1
        return json.dumps(self.payload, ensure_ascii=False)

    async def aclose(self):
        self.closed = True


class NoteDiagnosisServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "phase3_diag.sqlite"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            db.add(
                User(
                    id=1,
                    username="diag_tester",
                    email="diag_tester@example.com",
                    hashed_password="hash",
                    is_active=True,
                )
            )
            db.add(CoachPreference(user_id=1, time_zone="Asia/Shanghai", sleep_consolidation_enabled=True))
            db.add(
                Material(
                    id=10,
                    user_id=1,
                    title="上下文工程 / 第2章 KV Cache.md",
                    file_type="md",
                    doc_role="textbook",
                    doc_role_source="auto",
                    content=(
                        "# 第二章 KV Cache 友好设计\n"
                        "当状态每次占 S token、替换需重算平均后缀 R token、缓存命中价为普通价的 α 倍时，"
                        "只有当 αSN/2 < (1-α)R 时持久追加才比就地替换更省；否则替换更省。"
                    ),
                )
            )
            # A personal-notes material that MUST NEVER be used as ground truth
            db.add(
                Material(
                    id=11,
                    user_id=1,
                    title="量子计算个人笔记.md",
                    file_type="md",
                    doc_role="notes",
                    doc_role_source="auto",
                    content="量子比特可以同时处于叠加态，量子纠缠可以超光速传消息（错误草稿）",
                )
            )
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def test_alembic_migration_97_creates_and_drops_table(self):
        mig_path = Path(self.tmp.name) / "mig97.sqlite"
        cfg = _alembic_config(f"sqlite+aiosqlite:///{mig_path.as_posix()}")
        await asyncio.to_thread(command.upgrade, cfg, "20261210_97")

        eng = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng.connect() as conn:
                tables = await conn.run_sync(lambda sync_conn: set(inspect(sync_conn).get_table_names()))
            self.assertIn("note_diagnosis_records", tables)
        finally:
            await eng.dispose()

        await asyncio.to_thread(command.downgrade, cfg, "20261210_96")
        eng2 = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng2.connect() as conn:
                tables_after = await conn.run_sync(lambda sync_conn: set(inspect(sync_conn).get_table_names()))
            self.assertNotIn("note_diagnosis_records", tables_after)
        finally:
            await eng2.dispose()

    def test_socratic_probe_rejects_blunt_criticism(self):
        self.assertIsNone(sanitize_socratic_probe("你的笔记有错，把 KV Cache 的前提条件写得不对。"))
        self.assertIsNone(sanitize_socratic_probe("你写错了，应该是替换更省。"))
        good = sanitize_socratic_probe(
            "如果一个长对话里缓存命中率 α 很高、但每次都要追加很大一段状态 S，你觉得「追加一定更省」还会成立吗？"
        )
        self.assertIsNotNone(good)

    async def test_zero_hallucination_skips_notes_without_authoritative_material(self):
        stub = _StubDiagnosisProvider({"has_issue": True, "issue_type": "deviation"})
        async with self.sessions() as db:
            # Matches only Material #11 which has doc_role="notes" (non-authoritative!)
            note = Note(
                user_id=1,
                title="量子纠缠速记",
                content="今天读到量子计算里的量子比特叠加态和量子纠缠现象，我觉得量子纠缠可以用来直接超光速通信。",
                note_type="general",
            )
            db.add(note)
            await db.commit()

            with patch(
                "app.services.note_diagnosis_service._create_diagnosis_provider",
                new=AsyncMock(return_value=stub),
            ):
                rec = await diagnose_note(db, 1, note, allow_llm=True)

            self.assertIsNone(rec)
            self.assertEqual(stub.calls, 0)

    async def test_diagnosis_idempotency_auto_retire_and_learning_focus_hook(self):
        stub = _StubDiagnosisProvider(
            {
                "has_issue": True,
                "issue_type": "missing_boundary",
                "note_excerpt": "只要做上下文工程，永远选择持久追加状态就一定比就地替换更省成本。",
                "material_evidence": "只有当 αSN/2 < (1-α)R 时持久追加才比就地替换更省；否则替换更省。",
                "socratic_probe": "假设长对话的轮数 N 很大、单次状态 S 也不小，而需要重算的后缀 R 很短，你觉得「持久追加一定更省」还会成立吗？",
                "internal_gap_summary": "遗漏了 αSN/2 < (1-α)R 的代价临界条件",
            }
        )
        async with self.sessions() as db:
            note = Note(
                user_id=1,
                title="KV Cache 上下文复盘",
                folder_path="上下文工程",
                material_id=10,
                content=(
                    "学完第二章 KV Cache 友好设计后的核心结论：为了复用前缀缓存，"
                    "只要做上下文工程，永远选择持久追加状态就一定比就地替换更省成本。"
                ),
                note_type="summary",
            )
            db.add(note)
            await db.commit()

            with patch(
                "app.services.note_diagnosis_service._create_diagnosis_provider",
                new=AsyncMock(return_value=stub),
            ):
                r1 = await diagnose_recent_notes_for_user(db, 1, allow_llm=True)
                await db.commit()
                # Second run on unchanged note must be 100% idempotent (0 extra LLM calls!)
                r2 = await diagnose_recent_notes_for_user(db, 1, allow_llm=True)
                await db.commit()

            self.assertEqual(r1["scanned"], 1)
            self.assertEqual(r1["probes_created"], 1)
            self.assertEqual(r2["scanned"], 0)
            self.assertEqual(stub.calls, 1)
            self.assertTrue(stub.closed)

            # Surfaces in next-day learning focus starter_hooks!
            focus = await resolve_learning_focus(db, 1)
            self.assertEqual(focus["primary_focus"]["material_id"], 10)
            hooks = focus["starter_hooks"]
            self.assertTrue(any(h.get("badge") == "来自昨日笔记的思考" for h in hooks))
            note_hook = next(h for h in hooks if h.get("badge") == "来自昨日笔记的思考")
            self.assertEqual(note_hook["note_id"], note.id)
            self.assertIn("持久追加一定更省", note_hook["prompt_question"])
            self.assertIn("αSN/2", note_hook["material_evidence"])

            # When learner edits their note, old hash probe auto-retires!
            note.content += "\n补充：仅在 αSN/2 < (1-α)R 时持久追加更省。"
            await db.commit()
            active_after_edit = await list_active_note_probes(db, 1)
            self.assertEqual(active_after_edit, [])

    async def test_nightly_window_and_http_endpoints(self):
        stub = _StubDiagnosisProvider(
            {
                "has_issue": True,
                "issue_type": "missing_boundary",
                "note_excerpt": "KV Cache 只要追加就一定省钱。",
                "material_evidence": "只有当 αSN/2 < (1-α)R 时持久追加才比就地替换更省。",
                "socratic_probe": "如果把需要重算的后缀 R 缩到几乎为 0，你猜持久追加和就地替换哪个更省 token？",
                "internal_gap_summary": "缺少临界条件讨论",
            }
        )
        async with self.sessions() as db:
            note = Note(
                user_id=1,
                title="KV Cache 随记",
                material_id=10,
                content="KV Cache 只要追加就一定省钱，因为前面全都能命中前缀缓存，不需要考虑后缀长度与轮数。",
                note_type="general",
            )
            db.add(note)
            await db.commit()

        # Daytime in Asia/Shanghai (UTC 04:00 = 12:00 CST) -> nightly cycle skips cleanly
        daytime = await run_nightly_note_diagnosis_cycle(
            self.sessions,
            now_utc=datetime(2026, 12, 10, 4, 0, 0),
        )
        self.assertEqual(daytime["users_checked"], 0)

        # Nighttime in Asia/Shanghai (UTC 15:00 = 23:00 CST) -> nightly cycle scans!
        with patch(
            "app.services.note_diagnosis_service._create_diagnosis_provider",
            new=AsyncMock(return_value=stub),
        ):
            night = await run_nightly_note_diagnosis_cycle(
                self.sessions,
                now_utc=datetime(2026, 12, 10, 15, 0, 0),
            )
        self.assertEqual(night["users_checked"], 1)
        self.assertEqual(night["probes_created"], 1)

        # Verify HTTP endpoints & UTC timestamps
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
                r_list = await client.get("/api/notes/diagnosis-probes")
                self.assertEqual(r_list.status_code, 200)
                items = r_list.json()["items"]
                self.assertEqual(len(items), 1)
                probe_id = items[0]["id"]

                r_dis = await client.post(f"/api/notes/diagnosis-probes/{probe_id}/dismiss")
                self.assertEqual(r_dis.status_code, 200)
                self.assertEqual(r_dis.json()["item"]["status"], "dismissed")

                r_after = await client.get("/api/notes/diagnosis-probes")
                self.assertEqual(r_after.json()["items"], [])
        finally:
            app.dependency_overrides.clear()
