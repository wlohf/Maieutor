"""SQL-native memory tenant isolation, versioning, and erasure tests (ChromaDB removed)."""
from __future__ import annotations

import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.memory import UserMemory
from app.models.user import User
from app.services.account_projection_cleanup import clear_user_projections
from app.services.context_policy import ContextRequest
from app.services.memory_embedding_service import ChromaMemoryIndex, MemoryEmbeddingUnavailable
from app.services.memory_source_service import MemoryDocument, source_documents


class MemoryChromaIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_index_filters_tenants_and_erasure_covers_model_versions(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            db.add_all([
                User(id=1, username="u1", email="u1@test.invalid", hashed_password="x"),
                User(id=2, username="u2", email="u2@test.invalid", hashed_password="x"),
            ])
            await db.flush()
            m1 = UserMemory(
                user_id=1,
                memory_key="pref_style",
                memory_value="short explanations",
                category="preference",
                status="active",
                review_status="confirmed",
            )
            m2 = UserMemory(
                user_id=2,
                memory_key="pref_style",
                memory_value="tenant2 private explanations",
                category="preference",
                status="active",
                review_status="confirmed",
            )
            db.add_all([m1, m2])
            await db.commit()

            req = ContextRequest.from_query("explanations")
            u1_docs = await source_documents(db, 1, req, kinds=("memory",), limit=10)
            u2_docs = await source_documents(db, 2, req, kinds=("memory",), limit=10)
            self.assertEqual([d.source for d in u1_docs], [f"memory:{m1.id}"])
            self.assertEqual([d.source for d in u2_docs], [f"memory:{m2.id}"])
            self.assertNotIn("tenant2 private", u1_docs[0].text)

            # Updating canonical SQL memory updates the source version fingerprint.
            original_version = u1_docs[0].version
            m1.memory_value = "new preference"
            await db.commit()
            u1_updated = await source_documents(db, 1, ContextRequest.from_query("preference"), kinds=("memory",), limit=10)
            self.assertEqual(len(u1_updated), 1)
            self.assertNotEqual(u1_updated[0].version, original_version)

        # ChromaMemoryIndex operates as a fail-closed SQL-native compatibility shim.
        index = ChromaMemoryIndex()
        config = index.configuration()
        self.assertFalse(config.enabled)
        self.assertEqual(config.collection, "postgresql_sql_memory")
        self.assertEqual(await index.query(user_id=1, text="concise", kinds=("memory",), limit=5), [])
        self.assertEqual(await index.metadata(1), {})
        with self.assertRaises(MemoryEmbeddingUnavailable):
            await index.upsert(1, MemoryDocument.create("memory:1", "memory", "short explanations", {"value": "short"}))
        await index.purge_user(1)

        # Account projection cleanup reports ChromaDB removed with zero remaining vectors.
        result = await clear_user_projections(1)
        self.assertTrue(result["sql_native"])
        self.assertEqual(result["chroma"]["remaining"], 0)
        self.assertEqual(result["neo4j"]["remaining"], 0)
