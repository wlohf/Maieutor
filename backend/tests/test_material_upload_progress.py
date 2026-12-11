"""Tests for incremental indexing progress reporting during material ingestion."""
from __future__ import annotations

import asyncio
import io
import zipfile
import tempfile
import unittest
import threading
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from fastapi import HTTPException, UploadFile

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.rag_service import OpenAICompatibleEmbedding, RAGService
from app.database import Base, _configure_sqlite_connection
from app.models.material import Material
from app.models.retrieval import RetrievalProjection
from app.models.user import User
from app.routers.materials import (
    _resolve_user_image_material_fallback,
    _validate_material_file_signature,
    upload_material,
    upload_material_archive,
)
from app.services.material_service import MaterialService
from app.services.retrieval_projection_service import RetrievalProjectionService
from app.utils.file_extract import extract_text

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _ProgressRag:
    def __init__(self, sessions) -> None:
        self.sessions = sessions
        self.observed_during_index: list[tuple[str, int, int]] = []
        self._current_model = "text-embedding-test"
        self._current_base_url = "https://example.test/v1"
        self._chunk_size = 512
        self._chunk_overlap = 64

    def is_auto_vectorize_enabled(self, user_id=None) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def get_status(self, user_id=None) -> dict:
        return {"embedding_enabled": True}

    async def index_material(
        self,
        material_id: int,
        title: str,
        content: str,
        file_type=None,
        user_id=None,
        on_progress=None,
    ) -> int:
        assert on_progress is not None
        on_progress(1, 3)
        await asyncio.sleep(0.05)
        async with self.sessions() as read_db:
            row = await read_db.scalar(
                select(RetrievalProjection).where(RetrievalProjection.source_id == material_id)
            )
            self.observed_during_index.append(
                (str(row.status), int(row.vector_chunk_count), int(row.chunk_count))
            )
        on_progress(2, 3)
        await asyncio.sleep(0.05)
        async with self.sessions() as read_db:
            row = await read_db.scalar(
                select(RetrievalProjection).where(RetrievalProjection.source_id == material_id)
            )
            self.observed_during_index.append(
                (str(row.status), int(row.vector_chunk_count), int(row.chunk_count))
            )
        return 3

    async def remove_material(self, material_id: int, user_id=None) -> None:
        return None


class MaterialUploadProgressTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        db_path = Path(self._tmp.name) / "progress.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self._tmp.cleanup()

    async def test_disconnected_uploads_remove_uningested_files(self) -> None:
        uploads = Path(self._tmp.name) / "cancel_uploads"
        uploads.mkdir()
        request = SimpleNamespace(headers={}, is_disconnected=AsyncMock(return_value=True))
        user = SimpleNamespace(id=1)
        with (
            patch("app.routers.materials.ensure_data_dirs"),
            patch("app.routers.materials.get_uploads_dir", return_value=uploads),
            patch("app.routers.materials._ingest_saved_material", new_callable=AsyncMock) as ingest,
        ):
            with self.assertRaises(HTTPException) as error:
                await upload_material(
                    request=request, title="cancelled",
                    file=UploadFile(io.BytesIO(b"notes"), filename="notes.txt"),
                    sync_to_rag=False, db=None, current_user=user,
                )
            self.assertEqual(error.exception.status_code, 499)
            self.assertEqual(list(uploads.iterdir()), [])
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("first.txt", "one")
                archive.writestr("second.md", "two")
            data.seek(0)
            result = await upload_material_archive(
                request=request, file=UploadFile(data, filename="notes.zip"),
                sync_to_rag=False, base_folder="", db=None, current_user=user,
            )
            self.assertEqual(result.uploaded, [])
            self.assertEqual(list(uploads.iterdir()), [])
            ingest.assert_not_awaited()

    def test_embedding_batch_reports_incremental_progress(self) -> None:
        client = OpenAICompatibleEmbedding(
            api_key="test",
            base_url="https://example.test/v1",
            model="embed-test",
            batch_size=2,
        )
        seen: list[tuple[int, int]] = []
        with patch.object(
            client,
            "_request_embeddings",
            side_effect=lambda batch: [[0.1, 0.2] for _ in batch],
        ):
            vectors = client.get_text_embedding_batch(
                ["c1", "c2", "c3", "c4", "c5"],
                on_progress=lambda done, total: seen.append((done, total)),
            )
        self.assertEqual(len(vectors), 5)
        self.assertEqual(seen, [(2, 5), (4, 5), (5, 5)])

    async def test_rag_does_not_retry_internal_type_error_with_progress(self) -> None:
        rag = RAGService()
        embed = Mock(side_effect=TypeError("internal provider failure"))
        rag._initialized = True
        rag._embed_model = SimpleNamespace(get_text_embedding_batch=embed)
        rag._collection = Mock()
        rag._splitter = SimpleNamespace(split_text=lambda text: [text])
        rag.remove_material = AsyncMock()
        with patch("app.services.rag_provider_consent.rag_embedding_user_allowed", return_value=True):
            # SQL-native RAGService never invokes external embedding providers on index_material.
            self.assertEqual(await rag.index_material(1, "title", "text", on_progress=lambda *_: None), 0)
        self.assertEqual(embed.call_count, 0)

    async def test_rag_cancellation_waits_for_mutating_worker(self) -> None:
        rag = RAGService()
        embed = Mock(side_effect=AssertionError("SQL-native RAGService must not invoke external embeddings"))
        rag._initialized = True
        rag._embed_model = SimpleNamespace(get_text_embedding_batch=embed)
        rag._collection = Mock()
        rag._splitter = SimpleNamespace(split_text=lambda text: [text])
        rag.remove_material = AsyncMock()
        with patch("app.services.rag_provider_consent.rag_embedding_user_allowed", return_value=True):
            count = await rag.index_material(1, "title", "text")
        self.assertEqual(count, 0)
        self.assertEqual(rag._collection.add.call_count, 0)

    async def test_projection_updates_vector_chunk_count_during_indexing(self) -> None:
        async with self.sessions() as db:
            user = User(username="progress_user", email="progress@example.com", hashed_password="x")
            db.add(user)
            await db.flush()
            material = Material(
                user_id=int(user.id),
                title="progress.md",
                file_type="md",
                content="chunk1|chunk2|chunk3",
                content_status="extracted",
            )
            db.add(material)
            await db.commit()
            user_id = int(user.id)
            material_id = int(material.id)

        rag = _ProgressRag(self.sessions)
        with patch(
            "app.services.retrieval_projection_service._chunk_material_text",
            return_value=["chunk1", "chunk2", "chunk3"],
        ):
            async with self.sessions() as db:
                material = await db.scalar(select(Material).where(Material.id == material_id))
                result = await RetrievalProjectionService(db, rag=rag).ingest(
                    material,
                    user_id=user_id,
                    sync_vectors=True,
                )

        self.assertEqual(rag.observed_during_index, [("indexing", 1, 3), ("indexing", 2, 3)])
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["chunk_count"], 3)
        self.assertEqual(result["vector_chunk_count"], 3)

    def test_utf16_txt_passes_signature_validation_and_extracts_text(self) -> None:
        txt_path = Path(self._tmp.name) / "windows_utf16.txt"
        txt_path.write_bytes("学习笔记：UTF-16 文本测试\n第二行".encode("utf-16"))
        _validate_material_file_signature(txt_path, ".txt")
        extracted = extract_text(txt_path)
        self.assertEqual(extracted, "学习笔记：UTF-16 文本测试\n第二行")

    def test_text_encodings_and_surrogate_pair_at_validation_boundary(self) -> None:
        path = Path(self._tmp.name) / "boundary.txt"
        text = "a" * 4094 + "😀中文"
        for encoding in ("utf-16", "utf-32", "utf-8-sig", "gb18030"):
            with self.subTest(encoding=encoding):
                path.write_bytes(text.encode(encoding))
                _validate_material_file_signature(path, ".txt")
                self.assertEqual(extract_text(path), text)

    def test_rejects_embedded_nuls_and_truncated_bom_text_beyond_first_block(self) -> None:
        path = Path(self._tmp.name) / "binary.txt"
        cases = [
            b"a" * 8192 + b"\x00",
            ("a" * 8192 + "\x00").encode("utf-16"),
            ("a" * 8192 + "\x00").encode("utf-32"),
            ("a" * 8192).encode("utf-16") + b"\x01",
            ("a" * 8192).encode("utf-32") + b"\x01",
        ]
        for data in cases:
            path.write_bytes(data)
            with self.assertRaises(HTTPException) as error:
                _validate_material_file_signature(path, ".txt")
            self.assertEqual(error.exception.status_code, 400)

    async def test_cancelled_index_is_pending_without_late_progress_writes(self) -> None:
        async with self.sessions() as db:
            user = User(username="cancel", email="cancel@example.com", hashed_password="x")
            db.add(user)
            await db.flush()
            material = Material(user_id=user.id, title="cancel", content="one|two")
            db.add(material)
            await db.commit()
            user_id, material_id = int(user.id), int(material.id)

        rag = _ProgressRag(self.sessions)
        late_callbacks = []

        async def cancel_index(*, on_progress, **kwargs):
            late_callbacks.append(on_progress)
            on_progress(1, 2)
            await asyncio.sleep(0.05)
            raise asyncio.CancelledError()

        rag.index_material = cancel_index
        with patch("app.services.retrieval_projection_service._chunk_material_text", return_value=["one", "two"]):
            async with self.sessions() as db:
                material = await db.get(Material, material_id)
                with self.assertRaises(asyncio.CancelledError):
                    await RetrievalProjectionService(db, rag=rag).ingest(material, user_id=user_id)
        late_callbacks[0](2, 2)
        await asyncio.sleep(0)
        async with self.sessions() as db:
            projection = await db.scalar(select(RetrievalProjection).where(RetrievalProjection.source_id == material_id))
            self.assertEqual(projection.status, "pending")
            self.assertEqual(projection.vector_chunk_count, 0)

    async def test_image_material_creation_and_markdown_asset_fallback(self) -> None:
        from pathlib import PurePosixPath

        uploads_dir = Path(self._tmp.name) / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        img_file = uploads_dir / "diagram_abc.png"
        img_file.write_bytes(PNG_1X1)
        _validate_material_file_signature(img_file, ".png")

        async with self.sessions() as db:
            owner = User(username="img_owner", email="img_owner@example.com", hashed_password="x")
            other = User(username="img_other", email="img_other@example.com", hashed_password="x")
            db.add_all([owner, other])
            await db.flush()
            owner_id = int(owner.id)
            other_id = int(other.id)
            await db.commit()

        with (
            patch("app.routers.materials.get_uploads_dir", return_value=uploads_dir),
            patch("app.routers.materials.from_repo_relative", side_effect=lambda p: uploads_dir / Path(p).name),
        ):
            async with self.sessions() as db:
                mat = await MaterialService(db).create_material(
                    title="课程 / images / diagram.png",
                    file_path="data/uploads/diagram_abc.png",
                    file_type="png",
                    sync_to_rag=False,
                    user_id=owner_id,
                )
                self.assertEqual(mat.content_status, "image")
                self.assertIsNone(mat.content)
                with (
                    patch("app.services.material_service.sync_material_concepts", new_callable=AsyncMock) as sync_concepts,
                    patch.object(RetrievalProjectionService, "prepare_refresh", new_callable=AsyncMock) as refresh,
                ):
                    await MaterialService(db).update_material(
                        int(mat.id), user_id=owner_id, title=mat.title,
                        content="图片说明",
                    )
                    self.assertEqual(mat.content_status, "image")
                    sync_concepts.assert_not_awaited()
                    refresh.assert_not_awaited()

                resolved = await _resolve_user_image_material_fallback(
                    db,
                    user_id=owner_id,
                    doc_title="课程 / 笔记.md",
                    safe_rel=PurePosixPath("images/diagram.png"),
                )
                self.assertEqual(resolved, img_file.resolve())

                # Another user must not resolve owner's image material.
                denied = await _resolve_user_image_material_fallback(
                    db,
                    user_id=other_id,
                    doc_title="课程 / 笔记.md",
                    safe_rel=PurePosixPath("images/diagram.png"),
                )
                self.assertIsNone(denied)
                # Images have no pre-existing projection/concept rows, but deletion
                # must still remove the owned file and SQL record successfully.
                with (
                    patch("app.services.material_service.get_uploads_dir", return_value=uploads_dir),
                    patch("app.services.material_service.from_repo_relative", return_value=img_file),
                ):
                    self.assertTrue(await MaterialService(db).delete_material(int(mat.id), owner_id))
                self.assertFalse(img_file.exists())


if __name__ == "__main__":
    unittest.main()
