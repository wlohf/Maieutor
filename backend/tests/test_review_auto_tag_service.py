"""Phase 1 tests: AI silent auto-classification & tagging for Anki cards and wrong questions."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from alembic import command
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import Base, _alembic_config, get_db
from app.main import app
from app.models.anki import AnkiCard
from app.models.concept import Concept
from app.models.material import Chapter, Material
from app.models.question import Question, WrongQuestion
from app.models.user import User
from app.services.review_auto_tag_service import (
    backfill_unclassified_anki_cards,
    backfill_unclassified_wrong_questions,
    classify_anki_card,
    classify_wrong_question,
)
import httpx


class _StubProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.closed = False

    async def chat(self, messages, system_prompt=None, temperature=0.1):
        return json.dumps(self.payload, ensure_ascii=False)

    async def aclose(self):
        self.closed = True


class ReviewAutoTagServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "phase1_auto_tag.sqlite"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.db_path}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            user = User(
                id=1,
                username="tag_tester",
                email="tag_tester@example.com",
                hashed_password="hash",
                is_active=True,
            )
            db.add(user)
            material = Material(
                id=10,
                user_id=1,
                title="上下文工程实战",
                file_type="markdown",
                content="# 上下文工程\nKV Cache 复用与前缀稳定",
            )
            db.add(material)
            chapter = Chapter(
                id=100,
                material_id=10,
                title="KV Cache 友好设计",
                content="保持前缀稳定可复用 KV Cache",
                order_index=1,
            )
            db.add(chapter)
            concept = Concept(
                id=500,
                user_id=1,
                name="KV Cache",
                name_normalized="kv cache",
                source="extract",
                review_status="confirmed",
            )
            db.add(concept)
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def test_alembic_migration_95_adds_and_drops_columns(self):
        mig_path = Path(self.tmp.name) / "mig95.sqlite"
        cfg = _alembic_config(f"sqlite+aiosqlite:///{mig_path.as_posix()}")
        await asyncio.to_thread(command.upgrade, cfg, "20261210_95")

        eng = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng.connect() as conn:
                anki_cols = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("anki_cards")}
                )
                wq_cols = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("wrong_questions")}
                )
            self.assertTrue({"category", "tags_source", "ai_classified_at"} <= anki_cols)
            self.assertTrue({"error_type", "tags", "tags_source", "ai_classified_at"} <= wq_cols)
        finally:
            await eng.dispose()

        await asyncio.to_thread(command.downgrade, cfg, "20261209_94")
        eng2 = create_async_engine(f"sqlite+aiosqlite:///{mig_path}")
        try:
            async with eng2.connect() as conn:
                anki_cols_after = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("anki_cards")}
                )
                wq_cols_after = await conn.run_sync(
                    lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("wrong_questions")}
                )
            self.assertNotIn("category", anki_cols_after)
            self.assertNotIn("error_type", wq_cols_after)
        finally:
            await eng2.dispose()

    async def test_heuristic_classifies_anki_and_links_existing_concept(self):
        async with self.sessions() as db:
            card = AnkiCard(
                user_id=1,
                front="为什么 KV Cache 要求对话前缀保持稳定？",
                back="前缀一旦改动，后续所有 token 的注意力键值都要重算。",
                source="manual",
                chapter_id=100,
                tags_source="auto",
            )
            db.add(card)
            await db.flush()

            res = await classify_anki_card(db, 1, card, allow_llm=False)
            await db.commit()

            self.assertTrue(res["updated"])
            self.assertEqual(res["via"], "heuristic")
            self.assertEqual(card.category, "上下文工程实战")
            self.assertIn("KV Cache", card.tags or "")
            self.assertEqual(card.concept_id, 500)
            self.assertEqual(card.tags_source, "auto")
            self.assertIsNotNone(card.ai_classified_at)

    async def test_llm_classifies_wrong_question_and_respects_manual_lock(self):
        stub = _StubProvider(
            {
                "knowledge_point": "KV Cache",
                "error_type": "边界遗漏",
                "tags": ["KV Cache", "上下文工程"],
                "matched_concept": "KV Cache",
            }
        )
        async with self.sessions() as db:
            q = Question(
                user_id=1,
                chapter_id=100,
                question_type="short_answer",
                content="在什么条件下替换上下文比持久追加更省 token？",
                answer="当 αSN/2 >= (1-α)R 时替换更省",
                explanation="忽略了前缀缓存命中率 α 的前提条件",
            )
            db.add(q)
            await db.flush()
            wq = WrongQuestion(
                user_id=1,
                question_id=q.id,
                wrong_count=1,
                mastery_status="not_mastered",
                tags_source="auto",
            )
            db.add(wq)
            await db.flush()

            with patch(
                "app.services.review_auto_tag_service._create_classifier_provider",
                new=AsyncMock(return_value=stub),
            ):
                res = await classify_wrong_question(db, 1, wq, allow_llm=True)

            self.assertTrue(res["updated"])
            self.assertEqual(res["via"], "llm")
            self.assertEqual(wq.knowledge_point, "KV Cache")
            self.assertEqual(wq.error_type, "边界遗漏")
            self.assertIn("上下文工程", wq.tags or "")
            self.assertEqual(wq.concept_id, 500)
            self.assertTrue(stub.closed)

            # User manually overrides classification -> auto classifier must NOT overwrite
            wq.knowledge_point = "手动自定义考点"
            wq.error_type = "推导疏忽"
            wq.tags_source = "manual"
            await db.flush()

            skip_res = await classify_wrong_question(db, 1, wq, force=False, allow_llm=False)
            self.assertTrue(skip_res["skipped"])
            self.assertEqual(skip_res["reason"], "manual_locked")
            self.assertEqual(wq.knowledge_point, "手动自定义考点")
            self.assertEqual(wq.error_type, "推导疏忽")

            # Backfill skips manual items too
            bf = await backfill_unclassified_wrong_questions(db, 1, allow_llm=False)
            self.assertEqual(bf["processed"], 0)

    async def test_router_endpoints_and_manual_lock_over_http(self):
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
                # 1. Create Anki card without tags -> tags_source="auto"
                r1 = await client.post(
                    "/api/anki/cards",
                    json={"front": "KV Cache 如何节省计算？", "back": "复用前缀注意力键值"},
                )
                self.assertEqual(r1.status_code, 200)
                c1 = r1.json()
                self.assertEqual(c1["tags_source"], "auto")

                # 2. Batch auto-tag unclassified cards (heuristic fallback when no AI key configured)
                with patch(
                    "app.services.review_auto_tag_service._create_classifier_provider",
                    new=AsyncMock(return_value=None),
                ):
                    r_bf = await client.post("/api/anki/cards/auto-tag-unclassified")
                self.assertEqual(r_bf.status_code, 200)
                bf_data = r_bf.json()
                self.assertEqual(bf_data["processed"], 1)
                self.assertGreaterEqual(bf_data["updated"], 1)
                self.assertEqual(bf_data["cards"][0]["category"], "KV Cache")
                self.assertNotIn("KV Cache", bf_data["cards"][0]["tags"] or "")
                self.assertIsNotNone(bf_data["cards"][0]["ai_classified_at"])

                # 3. User edits tags -> locks to manual
                r_upd = await client.put(
                    f"/api/anki/cards/{c1['id']}",
                    json={"tags": "我的专属标签", "category": "自定义主题"},
                )
                self.assertEqual(r_upd.status_code, 200)
                self.assertEqual(r_upd.json()["tags_source"], "manual")
                self.assertEqual(r_upd.json()["category"], "自定义主题")

                # 4. Create WrongQuestion without knowledge_point -> auto-classify via endpoint
                r_wq = await client.post(
                    "/api/wrong-questions",
                    json={
                        "content": "为什么容易把 KV Cache 和向量检索混淆？",
                        "chapter_id": 100,
                        "explanation": "把两者概念混淆了，一个是推理缓存一个是外部检索。",
                    },
                )
                self.assertEqual(r_wq.status_code, 200)
                wq_item = r_wq.json()
                self.assertEqual(wq_item["tags_source"], "auto")

                with patch(
                    "app.services.review_auto_tag_service._create_classifier_provider",
                    new=AsyncMock(return_value=None),
                ):
                    r_wq_bf = await client.post("/api/wrong-questions/auto-tag-unclassified")
                self.assertEqual(r_wq_bf.status_code, 200)
                wq_bf_data = r_wq_bf.json()
                self.assertEqual(wq_bf_data["processed"], 1)
                tagged = wq_bf_data["items"][0]
                self.assertEqual(tagged["error_type"], "概念混淆")
                self.assertEqual(tagged["knowledge_point"], "KV Cache")
                self.assertIsNotNone(tagged["ai_classified_at"])

                # 5. Manual edit on WrongQuestion locks manual
                r_wq_upd = await client.put(
                    f"/api/wrong-questions/{wq_item['id']}",
                    json={"knowledge_point": "推理缓存机制", "error_type": "边界遗漏", "tags": "推理优化,KV"},
                )
                self.assertEqual(r_wq_upd.status_code, 200)
                self.assertEqual(r_wq_upd.json()["tags_source"], "manual")
                self.assertEqual(r_wq_upd.json()["error_type"], "边界遗漏")
                self.assertEqual(r_wq_upd.json()["knowledge_point"], "推理缓存机制")
        finally:
            app.dependency_overrides.clear()

    async def test_tag_hygiene_strips_hash_rejects_sentences_and_dedups_category(self):
        from app.services.review_auto_tag_service import (
            normalize_tag_list,
            sanitize_anki_tags_for_display,
        )

        raw = "#上下文工程, 上下文工程, #上下文压缩, 概念盲点, #哪怕刚做完压缩还是会急着收尾。真正根治的招是写一份结构化交接记录"
        cleaned = normalize_tag_list(raw, exclude_category="上下文工程", drop_noise=True)
        self.assertEqual(cleaned, ["上下文压缩"])

        displayed = sanitize_anki_tags_for_display(raw, category="上下文工程")
        self.assertEqual(displayed, "上下文压缩")

    async def test_side_thread_to_anki_does_not_dump_sentence_into_tags(self):
        from app.models.chat import ChatConversation
        from app.models.side_thread import ChatSideThread
        from app.services.side_thread_service import convert_side_thread_to_anki

        async with self.sessions() as db:
            conv = ChatConversation(user_id=1, title="上下文工程学习")
            db.add(conv)
            await db.flush()
            thread = ChatSideThread(
                user_id=1,
                conversation_id=conv.id,
                term="哪怕刚做完压缩还是会急着收尾。真正根治的招是写一份结构化交接记录",
                status="needs_review",
                review_prompt="为什么刚做完压缩还会急着收尾？",
                review_answer="因为压缩摘要丢失了原始目标与约束，需写入结构化交接记录。",
            )
            db.add(thread)
            await db.flush()

            with patch("app.services.review_auto_tag_service.schedule_anki_auto_tag"):
                card, created = await convert_side_thread_to_anki(db, 1, thread)
            self.assertTrue(created)
            self.assertIsNone(card.tags)
            self.assertEqual(card.tags_source, "auto")

