import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.memory import MemoryDeclaration, UserMemory
from app.models.user import User
from app.services.agent_long_memory_service import CORE_PROFILE_CATEGORY, CORE_PROFILE_KEY, CORE_PROFILE_TYPE
from app.services.agent_memory_learning_service import (
    CHECKPOINT_KEY,
    get_learning_checkpoint,
    run_agent_memory_learning,
    run_agent_memory_learning_if_due,
)
from app.services.learning_event_service import record_learning_event


class AgentMemoryLearningServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "agent_memory_learning.sqlite3"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}", future=True)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmpdir.cleanup()

    async def _create_user(self, username: str) -> int:
        async with self.sessionmaker() as session:
            user = User(username=username, email=f"{username}@example.com", hashed_password="hash", is_active=True)
            session.add(user)
            await session.flush()
            user_id = int(user.id)
            await session.commit()
            return user_id

    async def test_learning_stages_subjective_candidates_auto_confirms_aggregates_and_updates_checkpoint(self):
        user_id = await self._create_user("owner")
        other_id = await self._create_user("other")

        async with self.sessionmaker() as session:
            await record_learning_event(
                session,
                user_id,
                "pomodoro.completed",
                source="test",
                payload={"title": "专注学习"},
                duration=1500,
            )
            note_event = await record_learning_event(
                session,
                user_id,
                "note.created",
                source="test",
                payload={"title": "线性代数错题总结", "content": "raw note body should not be copied"},
                note_id=12,
            )
            await record_learning_event(
                session,
                other_id,
                "note.created",
                source="test",
                payload={"title": "其他用户笔记"},
                note_id=99,
            )
            await session.commit()

        async with self.sessionmaker() as session:
            result = await run_agent_memory_learning(session, user_id)
            await session.commit()

        self.assertEqual(result["processed_event_count"], 2)
        self.assertEqual(result["auto_confirmed_count"], 0)
        self.assertEqual(result["staged_count"], 1)
        self.assertEqual(result["checkpoint"]["last_event_id"], note_event["id"])

        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(UserMemory).where(UserMemory.user_id == user_id).order_by(UserMemory.memory_key)
                )
            ).scalars().all()
            other_rows = (
                await session.execute(select(UserMemory).where(UserMemory.user_id == other_id))
            ).scalars().all()

        staged = [row for row in rows if row.review_status == "staged"]
        confirmed = [row for row in rows if row.review_status == "confirmed" and row.status == "active"]
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0].status, "staged")
        self.assertIn("线性代数错题总结", staged[0].memory_value)
        self.assertNotIn("raw note body", staged[0].memory_value)
        self.assertFalse(any(row.memory_key == "agent_recent_learning_activity" for row in rows))
        self.assertFalse(any(row.memory_key == "agent_dominant_learning_category" for row in rows))
        self.assertTrue(any(row.memory_key == "agent_core_profile" for row in confirmed))
        self.assertEqual(other_rows, [])

        async with self.sessionmaker() as session:
            second = await run_agent_memory_learning(session, user_id)
            await session.commit()
        self.assertEqual(second["processed_event_count"], 0)
        self.assertEqual(second["auto_confirmed_count"], 0)
        self.assertEqual(second["staged_count"], 0)

    async def test_learning_with_no_events_creates_hidden_locked_checkpoint(self):
        user_id = await self._create_user("owner")
        async with self.sessionmaker() as session:
            result = await run_agent_memory_learning(session, user_id)
            await session.commit()

        self.assertEqual(result["processed_event_count"], 0)
        async with self.sessionmaker() as session:
            row = (
                await session.execute(
                    select(UserMemory).where(UserMemory.user_id == user_id, UserMemory.memory_key == CHECKPOINT_KEY)
                )
            ).scalar_one()
        self.assertEqual(row.status, "ignored")
        self.assertEqual(row.is_locked, 1)
        self.assertEqual(row.category, "system")

    async def test_if_due_serializes_concurrent_requests_and_skips_fresh_checkpoint(self):
        user_id = await self._create_user("concurrent_owner")
        async with self.sessionmaker() as session:
            await record_learning_event(
                session,
                user_id,
                "pomodoro.completed",
                source="test",
                payload={"title": "并发记忆学习"},
                duration=1500,
            )
            await session.commit()

        async def invoke():
            async with self.sessionmaker() as session:
                return await run_agent_memory_learning_if_due(session, user_id, interval_hours=6)

        first, second = await asyncio.gather(invoke(), invoke())
        results = [first, second]
        ran = [item for item in results if item is not None]
        skipped = [item for item in results if item is None]
        self.assertEqual(len(ran), 1)
        self.assertEqual(len(skipped), 1)
        self.assertEqual(ran[0]["processed_event_count"], 1)

        async with self.sessionmaker() as session:
            checkpoint = await session.scalar(
                select(UserMemory).where(
                    UserMemory.user_id == user_id,
                    UserMemory.memory_key == CHECKPOINT_KEY,
                )
            )
            declarations = (
                await session.execute(
                    select(MemoryDeclaration).where(
                        MemoryDeclaration.user_id == user_id,
                        MemoryDeclaration.fact_key == "agent_recent_learning_activity",
                        MemoryDeclaration.review_status == "confirmed",
                        MemoryDeclaration.valid_to.is_(None),
                    )
                )
            ).scalars().all()

        self.assertIsNotNone(checkpoint)
        self.assertEqual(len(declarations), 0)

        async with self.sessionmaker() as session:
            third = await run_agent_memory_learning_if_due(session, user_id, interval_hours=6)
        self.assertIsNone(third)

    async def test_if_due_failure_does_not_break_caller_session(self):
        user_id = await self._create_user("isolated_owner")

        async def fail_learning(*args, **kwargs):
            raise RuntimeError("simulated memory learner failure")

        from unittest.mock import patch

        async with self.sessionmaker() as session:
            with patch(
                "app.services.agent_memory_learning_service._run_agent_memory_learning_if_due_in_session",
                side_effect=fail_learning,
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated memory learner failure"):
                    await run_agent_memory_learning_if_due(session, user_id)

            owner = await session.scalar(select(User).where(User.id == user_id))
            self.assertIsNotNone(owner)


    async def test_if_due_database_failure_rolls_back_only_learning_transaction(self):
        user_id = await self._create_user("failed_transaction")

        async def fail_learning(learning_db, *args, **kwargs):
            learning_db.add(UserMemory(user_id=user_id, memory_key="partial", memory_value="must roll back"))
            await learning_db.flush()
            learning_db.add(User(username="failed_transaction", email="duplicate@example.com", hashed_password="hash"))
            await learning_db.flush()

        async with self.sessionmaker() as caller:
            pending = User(username="caller_pending", email="caller@example.com", hashed_password="hash")
            caller.add(pending)
            with patch("app.services.agent_memory_learning_service._run_agent_memory_learning_if_due_in_session", side_effect=fail_learning):
                with self.assertRaises(IntegrityError):
                    await run_agent_memory_learning_if_due(caller, user_id)
            self.assertIn(pending, caller.new)
            await caller.commit()

        async with self.sessionmaker() as session:
            self.assertIsNotNone(await session.scalar(select(User).where(User.username == "caller_pending")))
            self.assertIsNone(await session.scalar(select(UserMemory).where(UserMemory.memory_key == "partial")))
            # A failed attempt must also release the per-user operation lock.
            result = await asyncio.wait_for(run_agent_memory_learning_if_due(session, user_id), timeout=5)
            self.assertEqual(result["processed_event_count"], 0)

    async def test_if_due_normalizes_utc_offset_and_runs_at_interval_boundary(self):
        for index, updated_at in enumerate(("2026-10-07T02:00:00Z", "2026-10-07T10:00:00+08:00", "2026-10-07T02:00:00")):
            with self.subTest(updated_at=updated_at):
                user_id = await self._create_user(f"utc_owner_{index}")
                async with self.sessionmaker() as session:
                    session.add(UserMemory(user_id=user_id, memory_key=CHECKPOINT_KEY,
                        memory_value=json.dumps({"last_event_id": 0, "updated_at": updated_at}),
                        category="system", status="ignored", review_status="confirmed", is_locked=1))
                    await session.commit()
                async with self.sessionmaker() as session:
                    skipped = await run_agent_memory_learning_if_due(session, user_id,
                        now=datetime(2026, 10, 7, 7, 59, 59, tzinfo=timezone.utc))
                    self.assertIsNone(skipped)
                    ran = await run_agent_memory_learning_if_due(session, user_id,
                        now=datetime(2026, 10, 7, 8, 0, 0, tzinfo=timezone.utc))
                    self.assertEqual(ran["processed_event_count"], 0)

    async def test_duplicate_system_rows_from_a_racing_first_load_no_longer_block_learning(self):
        # Two first requests once created every per-user system row twice; the
        # single-row checkpoint lookup then failed on every later run.
        user_id = await self._create_user("racing_first_load")
        async with self.sessionmaker() as session:
            for _ in range(2):
                session.add(UserMemory(
                    user_id=user_id, memory_key=CHECKPOINT_KEY, category="system", status="ignored",
                    review_status="confirmed", source_type="agent_memory_learning", source_id=CHECKPOINT_KEY,
                    memory_value=json.dumps({"last_event_id": 0, "last_event_at": None}),
                ))
                session.add(UserMemory(
                    user_id=user_id, memory_key=CORE_PROFILE_KEY, category=CORE_PROFILE_CATEGORY,
                    memory_type=CORE_PROFILE_TYPE, status="active", review_status="confirmed",
                    source_type="agent_memory", source_id=CORE_PROFILE_KEY, memory_value=json.dumps({"summary": []}),
                ))
            await record_learning_event(session, user_id, "pomodoro.completed", source="test", payload={"title": "专注学习"}, duration=1500)
            await session.commit()

        async with self.sessionmaker() as session:
            self.assertEqual((await get_learning_checkpoint(session, user_id))["last_event_id"], 0)
            result = await run_agent_memory_learning(session, user_id)
            await session.commit()
        self.assertGreater(result["checkpoint"]["last_event_id"], 0)

        async with self.sessionmaker() as session:
            for key in (CHECKPOINT_KEY, CORE_PROFILE_KEY):
                rows = (await session.scalars(select(UserMemory).where(
                    UserMemory.user_id == user_id, UserMemory.memory_key == key))).all()
                self.assertEqual(len(rows), 1, key)
            self.assertEqual((await get_learning_checkpoint(session, user_id))["last_event_id"], result["checkpoint"]["last_event_id"])

if __name__ == "__main__":
    unittest.main()
