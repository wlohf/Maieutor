"""Tests for dependency-free text chunking, DB-side sparse prefilter, and hybrid material QA."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.rag_service import RAGService
from app.database import Base
from app.models.material import Material
from app.models.retrieval import RetrievalProjection, RetrievalProjectionChunk
from app.models.user import User
from app.services import material_retrieval_backend as backend_module
from app.services.material_retrieval_backend import (
    KeywordMaterialRetrievalBackend,
    MaterialSearchScope,
    _chunk_material_text,
    _prefilter_terms,
    _tokenize,
)
from app.services.material_service import MaterialService
from app.services.text_chunker import (
    TextChunkSplitter,
    estimate_chunk_units,
    split_text_into_chunks,
)


class TextChunkerTests(unittest.TestCase):
    def test_empty_and_whitespace_return_empty_list(self) -> None:
        self.assertEqual(split_text_into_chunks(""), [])
        self.assertEqual(split_text_into_chunks("   \n\t\r\n  "), [])
        self.assertEqual(estimate_chunk_units(""), 0)
        self.assertEqual(estimate_chunk_units("   \n  "), 0)

    def test_markdown_headings_attach_to_following_paragraph_without_orphans(self) -> None:
        text = (
            "# Chapter 1\n\n"
            "Introductory paragraph with several clear sentences explaining the basics.\n\n"
            "## Section 1.1\n\n"
            "First body paragraph explaining sparse BM25 ranking and term saturation.\n\n"
            "### Subsection 1.1.1\n\n"
            "Second body paragraph explaining reciprocal rank fusion across backends."
        )
        chunks = split_text_into_chunks(text, chunk_size=22, chunk_overlap=4)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertEqual(chunk, chunk.strip())
            self.assertTrue(chunk)
            self.assertLessEqual(estimate_chunk_units(chunk), 22)
            # No chunk should consist solely of standalone Markdown heading(s).
            non_empty_lines = [line for line in chunk.splitlines() if line.strip()]
            self.assertFalse(
                all(line.lstrip().startswith("#") for line in non_empty_lines),
                f"Found orphan heading chunk: {chunk!r}",
            )
        self.assertTrue(any("## Section 1.1" in chunk and "BM25" in chunk for chunk in chunks))
        self.assertTrue(
            any("### Subsection 1.1.1" in chunk and "reciprocal" in chunk for chunk in chunks)
        )

    def test_cjk_and_english_sentence_splitting_respects_boundaries(self) -> None:
        cjk_paragraph = (
            "第一句介绍倒数排名融合算法的基本原理。"
            "第二句说明稀疏关键词检索在零配置环境下的作用！"
            "第三句讨论中文双字切片如何提升召回率？"
            "第四句总结向量检索与关键词检索的互补关系；"
            "第五句验证长段落按中文句末标点切分。"
        )
        cjk_chunks = split_text_into_chunks(cjk_paragraph, chunk_size=36, chunk_overlap=8)
        self.assertGreaterEqual(len(cjk_chunks), 3)
        for chunk in cjk_chunks:
            self.assertLessEqual(estimate_chunk_units(chunk), 36)
            self.assertTrue(chunk)
        # First chunk should end cleanly at a Chinese sentence boundary.
        self.assertIn(cjk_chunks[0][-1], "。！？；")

        eng_paragraph = (
            "Version 3.14 introduces a fast dependency-free splitter. "
            "Does it preserve decimal numbers like 2.718 intact? "
            "Yes, sentence breaks only trigger before whitespace or line ends! "
            "Finally, each chunk stays within the requested unit budget."
        )
        eng_chunks = split_text_into_chunks(eng_paragraph, chunk_size=18, chunk_overlap=4)
        self.assertGreaterEqual(len(eng_chunks), 2)
        for chunk in eng_chunks:
            self.assertLessEqual(estimate_chunk_units(chunk), 18)
        self.assertTrue(any("3.14" in chunk for chunk in eng_chunks))
        self.assertTrue(any("2.718" in chunk for chunk in eng_chunks))

    def test_overlap_carries_tail_continuity_and_clamps_excessive_overlap(self) -> None:
        sentences = [f"Sentence{i} discusses topic{i} clearly." for i in range(1, 13)]
        text = " ".join(sentences)
        chunks = split_text_into_chunks(text, chunk_size=20, chunk_overlap=6)
        self.assertGreaterEqual(len(chunks), 3)
        # Consecutive chunks should overlap by at least one sentence.
        overlaps = 0
        for prev, curr in zip(chunks, chunks[1:]):
            if any(sent in prev and sent in curr for sent in sentences):
                overlaps += 1
        self.assertGreaterEqual(overlaps, len(chunks) - 1)

        # Overlap >= chunk_size // 2 must be clamped without hanging or exceeding size.
        clamped = split_text_into_chunks(text, chunk_size=20, chunk_overlap=99)
        self.assertGreaterEqual(len(clamped), 2)
        for chunk in clamped:
            self.assertLessEqual(estimate_chunk_units(chunk), 20)

    def test_giant_unbroken_word_falls_back_to_bounded_hard_slicing(self) -> None:
        giant_ascii = "a" * 1000
        ascii_chunks = split_text_into_chunks(giant_ascii, chunk_size=40, chunk_overlap=8)
        self.assertGreaterEqual(len(ascii_chunks), 6)
        for chunk in ascii_chunks:
            self.assertTrue(chunk)
            self.assertLessEqual(estimate_chunk_units(chunk), 40)

        giant_cjk = "测" * 200
        cjk_chunks = split_text_into_chunks(giant_cjk, chunk_size=40, chunk_overlap=8)
        self.assertGreaterEqual(len(cjk_chunks), 5)
        for chunk in cjk_chunks:
            self.assertLessEqual(estimate_chunk_units(chunk), 40)

    def test_text_chunk_splitter_adapter_compatibility(self) -> None:
        splitter = TextChunkSplitter(chunk_size=16, chunk_overlap=3)
        raw_text = "Alpha beta gamma delta. Epsilon zeta eta theta. Iota kappa lambda mu."
        direct = splitter.split_text(raw_text)
        doc_obj = SimpleNamespace(text=raw_text, metadata={"material_id": "7"})
        nodes = splitter.get_nodes_from_documents([doc_obj])
        self.assertEqual([node.get_content() for node in nodes], direct)
        self.assertTrue(all(node.metadata == {"material_id": "7"} for node in nodes))


class SparsePrefilterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'prefilter.db'}"
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.tmp.cleanup()

    def test_prefilter_terms_prefers_selective_tokens_and_handles_fallbacks(self) -> None:
        query = "What is the reciprocal rank fusion algorithm for BM25?"
        terms = _prefilter_terms(query, _tokenize(query), max_terms=4)
        self.assertEqual(terms, ["reciprocal", "algorithm", "fusion", "rank"])

        bilingual = "请告诉我 embedding 如何与 贝叶斯定理 结合"
        bilingual_terms = _prefilter_terms(bilingual, _tokenize(bilingual), max_terms=6)
        self.assertIn("embedding", bilingual_terms)
        self.assertTrue(any(t in bilingual_terms for t in ("贝叶", "叶斯", "定理")))

        # Pure stopword/short query falls back instead of returning empty.
        fallback_terms = _prefilter_terms("the of a", _tokenize("the of a"), max_terms=4)
        self.assertEqual(fallback_terms, ["the", "of", "a"])

    async def _seed_ten_chunk_corpus(self, db) -> tuple[int, int, list[int]]:
        user = User(
            username="prefilter-owner",
            email="prefilter@example.test",
            hashed_password="hash",
        )
        db.add(user)
        await db.flush()

        chunks = [
            f"Background paragraph number {i} covering general study habits and notes."
            for i in range(10)
        ]
        chunks[6] = "Special section discussing quantum_entanglement_42 and Bell inequality."
        chunks[8] = "第八段专门讨论贝叶斯先验分布更新与马尔可夫链蒙特卡洛采样。"
        chunks[9] = "Decoy section containing quantumXentanglementX42 without underscores."
        full_content = "\n\n".join(chunks)
        digest = hashlib.sha256(full_content.strip().encode("utf-8")).hexdigest()

        material = Material(
            user_id=user.id,
            title="Large Study Corpus",
            content=full_content,
            content_hash=digest,
            content_status="extracted",
            file_type="md",
        )
        db.add(material)
        await db.flush()

        projection = RetrievalProjection(
            user_id=user.id,
            source_type="material",
            source_id=material.id,
            backend="chroma",
            status="degraded",
            last_operation="ingest",
            source_version=1,
            content_hash=digest,
            chunk_count=len(chunks),
            vector_chunk_count=0,
        )
        db.add(projection)
        await db.flush()

        chunk_ids: list[int] = []
        for idx, text in enumerate(chunks):
            row = RetrievalProjectionChunk(
                projection_id=projection.id,
                user_id=user.id,
                source_type="material",
                source_id=material.id,
                source_version=1,
                chunk_index=idx,
                chunk_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                text=text,
            )
            db.add(row)
            await db.flush()
            chunk_ids.append(int(row.id))

        await db.commit()
        return int(user.id), int(material.id), chunk_ids

    async def test_prefilter_triggers_above_threshold_narrows_loads_and_escapes_wildcards(self) -> None:
        async with self.sessions() as db:
            user_id, material_id, chunk_ids = await self._seed_ten_chunk_corpus(db)
            backend = KeywordMaterialRetrievalBackend(db)
            scope = MaterialSearchScope(user_id=user_id, material_ids=[material_id])

            prefilter_calls: list[tuple] = []
            loaded_chunk_id_batches: list[list[int]] = []
            orig_prefilter = backend._prefilter_chunk_ids
            orig_chunk_texts = backend._chunk_texts

            async def spy_prefilter(uid, mids, terms, *, limit):
                ids = await orig_prefilter(uid, mids, terms, limit=limit)
                prefilter_calls.append((uid, list(mids), list(terms), limit, list(ids)))
                return ids

            async def spy_chunk_texts(uid, cids):
                loaded_chunk_id_batches.append(list(cids))
                return await orig_chunk_texts(uid, cids)

            with (
                patch.object(backend_module, "DB_PREFILTER_MIN_CHUNKS", 2),
                patch.object(
                    backend_module,
                    "_chunk_token_cache",
                    backend_module._ChunkTokenCache(10_000),
                ),
                patch.object(backend, "_prefilter_chunk_ids", side_effect=spy_prefilter),
                patch.object(backend, "_chunk_texts", side_effect=spy_chunk_texts),
            ):
                hits = await backend.search("quantum_entanglement_42", scope=scope, top_k=3)
                cjk_hits = await backend.search("马尔可夫链蒙特卡洛", scope=scope, top_k=3)

        # Verify prefilter ran for the Latin underscore query and did NOT match the decoy chunk
        # (proving '_' was properly escaped as a literal underscore).
        self.assertEqual(len(prefilter_calls), 2)
        self.assertEqual(prefilter_calls[0][4], [chunk_ids[6]])
        self.assertEqual(loaded_chunk_id_batches[0], [chunk_ids[6]])
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].chunk_index, 6)
        self.assertIn("quantum_entanglement_42", hits[0].text)

        # Verify CJK prefilter also narrowed and matched chunk 8.
        self.assertEqual(prefilter_calls[1][4], [chunk_ids[8]])
        self.assertEqual(len(cjk_hits), 1)
        self.assertEqual(cjk_hits[0].chunk_index, 8)
        self.assertIn("马尔可夫链蒙特卡洛", cjk_hits[0].text)

    async def test_prefilter_fails_open_when_prefilter_returns_empty(self) -> None:
        async with self.sessions() as db:
            user_id, material_id, _ = await self._seed_ten_chunk_corpus(db)
            backend = KeywordMaterialRetrievalBackend(db)
            scope = MaterialSearchScope(user_id=user_id, material_ids=[material_id])

            with (
                patch.object(backend_module, "DB_PREFILTER_MIN_CHUNKS", 2),
                patch.object(
                    backend,
                    "_prefilter_chunk_ids",
                    new=AsyncMock(return_value=[]),
                ) as mock_prefilter,
            ):
                hits = await backend.search("quantum_entanglement_42", scope=scope, top_k=3)

        mock_prefilter.assert_awaited_once()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].chunk_index, 6)

    async def test_small_corpus_below_threshold_skips_prefilter(self) -> None:
        async with self.sessions() as db:
            user_id, material_id, _ = await self._seed_ten_chunk_corpus(db)
            backend = KeywordMaterialRetrievalBackend(db)
            scope = MaterialSearchScope(user_id=user_id, material_ids=[material_id])

            with patch.object(
                backend,
                "_prefilter_chunk_ids",
                new=AsyncMock(side_effect=AssertionError("prefilter should not run on small corpus")),
            ):
                hits = await backend.search("quantum_entanglement_42", scope=scope, top_k=3)

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].chunk_index, 6)


class MaterialServiceHybridContextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'material_service.db'}"
        )
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.tmp.cleanup()

    @staticmethod
    def _build_zero_key_rag() -> RAGService:
        rag = RAGService()
        rag._initialized = True
        rag._embed_model = None
        rag._collection = MagicMock()
        rag._collection.count.return_value = 0
        rag._splitter = TextChunkSplitter(chunk_size=512, chunk_overlap=64)
        return rag

    async def test_zero_key_material_qa_retrieves_deep_chunk_beyond_4000_chars(self) -> None:
        filler_block = (
            "## Routine Background Chapter\n\n"
            + ("This chapter reviews routine historical context and general study methods. " * 14)
        )
        prefix_parts: list[str] = []
        while len("\n\n".join(prefix_parts)) < 9000:
            prefix_parts.append(filler_block)
        prefix = "\n\n".join(prefix_parts)
        deep_answer = (
            "## Chapter 9: Bell Inequality and Nonlocality\n\n"
            "The key experimental result BELL_OFFSET_9000 proves that local hidden variable "
            "models cannot reproduce quantum entanglement correlations measured in Aspect's "
            "1982 experiment."
        )
        suffix = "\n\n".join([filler_block] * 3)
        full_content = f"{prefix}\n\n{deep_answer}\n\n{suffix}"
        self.assertGreater(len(full_content), 12000)
        self.assertGreater(full_content.index("BELL_OFFSET_9000"), 9000)
        self.assertNotIn("BELL_OFFSET_9000", full_content[:4000])

        zero_key_rag = self._build_zero_key_rag()
        fake_provider = SimpleNamespace(
            chat=AsyncMock(return_value="Based on the material, BELL_OFFSET_9000 disproves local hidden variables.")
        )

        with (
            patch("app.services.material_service.get_rag_service", return_value=zero_key_rag),
            patch("app.services.material_service.sync_material_concepts", AsyncMock(return_value={})),
            patch("app.ai.factory.AIProviderFactory.create_provider", AsyncMock(return_value=fake_provider)),
        ):
            async with self.sessions() as db:
                user = User(
                    username="zero-key-learner",
                    email="zerokey@example.test",
                    hashed_password="hash",
                )
                db.add(user)
                await db.commit()

                service = MaterialService(db)
                material = await service.create_material(
                    title="Quantum Mechanics Textbook",
                    content=full_content,
                    file_type="md",
                    user_id=int(user.id),
                )

                # Confirm embedding is disabled (zero-key user).
                status = await zero_key_rag.get_status(int(user.id))
                self.assertFalse(status["embedding_enabled"])

                # Direct helper check: must retrieve the deep chunk at offset > 9000.
                context = await service._retrieve_material_context(
                    material,
                    "What does BELL_OFFSET_9000 prove about local hidden variable models?",
                    user_id=int(user.id),
                )
                self.assertIn("BELL_OFFSET_9000", context)
                self.assertIn("local hidden variable", context)

                # End-to-end ask_question_about_material check.
                reply = await service.ask_question_about_material(
                    int(material.id),
                    "What does BELL_OFFSET_9000 prove about quantum entanglement?",
                    user_id=int(user.id),
                )
                self.assertIn("BELL_OFFSET_9000", reply)
                sent_prompt = fake_provider.chat.await_args.kwargs["messages"][0]["content"]
                self.assertIn("BELL_OFFSET_9000", sent_prompt)
                self.assertIn("local hidden variable", sent_prompt)

                # Also verify generate_chapter_outline passes top_k=12, max_chars=10000.
                with patch.object(
                    service,
                    "_retrieve_material_context",
                    wraps=service._retrieve_material_context,
                ) as spy_ctx:
                    outline = await service.generate_chapter_outline(
                        int(material.id),
                        user_id=int(user.id),
                    )
                self.assertEqual(outline["material_id"], int(material.id))
                self.assertEqual(spy_ctx.await_args.kwargs["top_k"], 12)
                self.assertEqual(spy_ctx.await_args.kwargs["max_chars"], 10000)

    async def test_retrieve_material_context_falls_back_to_legacy_rag_mock_when_hybrid_empty(self) -> None:
        async with self.sessions() as db:
            user = User(
                username="legacy-mock-user",
                email="legacymock@example.test",
                hashed_password="hash",
            )
            db.add(user)
            await db.flush()
            material = Material(
                user_id=user.id,
                title="Mocked Material",
                content="Short fallback content",
                content_status="extracted",
            )
            db.add(material)
            await db.commit()

            service = MaterialService(db)
            fake_backend = SimpleNamespace(search=AsyncMock(return_value=[]))
            with (
                patch(
                    "app.services.material_service.create_material_retrieval_backend",
                    return_value=fake_backend,
                ),
                patch.object(
                    service.rag,
                    "retrieve_for_material",
                    new=AsyncMock(return_value=[{"text": "Mocked RAG chunk content"}]),
                ) as mock_legacy,
            ):
                context = await service._retrieve_material_context(
                    material,
                    "mocked question",
                    user_id=int(user.id),
                    top_k=5,
                    max_chars=6000,
                )

        mock_legacy.assert_awaited_once_with(
            "mocked question",
            int(material.id),
            top_k=5,
            user_id=int(user.id),
        )
        self.assertEqual(context, "Mocked RAG chunk content")


class NoLlamaIndexAndMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_rag_service_and_material_retrieval_backend_do_not_require_llama_index(self) -> None:
        blocked_modules = {
            "llama_index": None,
            "llama_index.core": None,
            "llama_index.core.node_parser": None,
            "chromadb": None,
        }
        with patch.dict(sys.modules, blocked_modules):
            # 1) _chunk_material_text and TextChunkSplitter must work without llama_index or chromadb.
            chunks = _chunk_material_text("# Title\n\nFirst sentence. Second sentence.")
            self.assertEqual(chunks, ["# Title\n\nFirst sentence. Second sentence."])
            splitter = TextChunkSplitter(chunk_size=64, chunk_overlap=8)
            self.assertEqual(splitter.chunk_size, 64)
            self.assertGreaterEqual(len(splitter.split_text("# Header\n\nSentence one. Sentence two.")), 1)

            # 2) SQL-native RAGService initialize, reinitialize, status, and index_material work without llama_index or chromadb.
            rag = RAGService()
            with (
                patch(
                    "app.ai.rag_service.load_rag_settings",
                    return_value={"chunk_size": 128, "chunk_overlap": 16},
                ),
                patch(
                    "app.ai.rag_service.validate_ai_provider_url",
                    return_value="https://api.openai.com/v1",
                ),
            ):
                self.assertTrue(await rag.initialize())
                self.assertTrue(
                    await rag.reinitialize(
                        api_key="",
                        base_url="https://api.openai.com/v1",
                        model="text-embedding-3-small",
                        chunk_size=64,
                        chunk_overlap=8,
                    )
                )
                status = await rag.get_status(user_id=1)
                self.assertEqual(status["backend"], "postgresql_sql")
                count = await rag.index_material(
                    material_id=10,
                    title="No LlamaIndex",
                    content="# Header\n\nSentence one. Sentence two.",
                    file_type="md",
                    user_id=1,
                )
                self.assertEqual(count, 0)

    def test_pg_trgm_migration_is_noop_on_sqlite_and_creates_gin_on_postgresql(self) -> None:
        migration_path = (
            Path(__file__).resolve().parents[1]
            / "alembic"
            / "versions"
            / "20261127_85_pg_trgm_retrieval_chunks_gin.py"
        )
        spec = importlib.util.spec_from_file_location("migration_20261127_85", migration_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(module.revision, "20261127_85")
        self.assertEqual(module.down_revision, "20261127_84")

        # SQLite: upgrade and downgrade execute nothing.
        sqlite_op = MagicMock()
        sqlite_op.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
        with patch.object(module, "op", sqlite_op):
            module.upgrade()
            module.downgrade()
        sqlite_op.execute.assert_not_called()

        # PostgreSQL: creates extension + GIN index on upgrade, drops index on downgrade.
        pg_op = MagicMock()
        pg_op.get_bind.return_value = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        with patch.object(module, "op", pg_op):
            module.upgrade()
            self.assertEqual(pg_op.execute.call_count, 2)
            self.assertIn("CREATE EXTENSION IF NOT EXISTS pg_trgm", pg_op.execute.call_args_list[0].args[0])
            self.assertIn("ix_retrieval_projection_chunks_text_trgm", pg_op.execute.call_args_list[1].args[0])
            self.assertIn("gin_trgm_ops", pg_op.execute.call_args_list[1].args[0])

            pg_op.execute.reset_mock()
            module.downgrade()
            pg_op.execute.assert_called_once()
            self.assertIn("DROP INDEX IF EXISTS ix_retrieval_projection_chunks_text_trgm", pg_op.execute.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
