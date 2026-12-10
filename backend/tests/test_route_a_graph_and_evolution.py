"""Tests for Route A: PostgreSQL-native graph paths, auto-edges, Coach diagnostics & cognitive evolution."""
from __future__ import annotations

import json
import unittest
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.rag_service import RAGService
from app.config import settings
from app.database import Base
from app.models.chat import ChatConversation
from app.models.concept import ConceptEdge
from app.models.learner_model import UserConceptState
from app.models.material import Chapter, Material
from app.models.memory import ConversationSummary, MemoryDeclaration, UserMemory
from app.models.user import User
from app.services.cognitive_evolution_service import (
    build_cognitive_evolution_timeline,
    compact_cognitive_evolution_brief,
)
from app.services.concept_service import add_edge, link_concept, upsert_concept
from app.services.episode_recall_service import recall_episodes
from app.services.experience_service import refresh_experiences
from app.services.graph_store.factory import create_graph_store
from app.services.knowledge_path_service import build_learning_paths, diagnose_concept_graph
from app.services.mindmap_graph_service import (
    clean_mindmap_concept_label,
    enrich_material_concept_edges,
    harvest_mindmap_to_concept_graph,
)
from app.services.tool_registry import COACH_READ_TOOLS
from app.utils.utc import utc_now_db


class RouteAGraphAndEvolutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.session_factory() as db:
            user = User(username="routea_user", email="routea@example.com", hashed_password="x")
            db.add(user)
            await db.commit()
            self.uid = int(user.id)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_sql_graph_store_paths_and_coach_diagnosis(self) -> None:
        async with self.session_factory() as db:
            uid = self.uid
            c1 = await upsert_concept(db, uid, "Attention Mechanism", review_status="confirmed")
            c2 = await upsert_concept(db, uid, "Causal Mask", review_status="confirmed")
            c3 = await upsert_concept(db, uid, "KV Cache", review_status="confirmed")
            c4 = await upsert_concept(db, uid, "Prefix Reuse", review_status="confirmed")
            assert c1 and c2 and c3 and c4

            self.assertTrue(await add_edge(db, uid, c1.id, c2.id, "prerequisite_of", review_status="confirmed"))
            self.assertTrue(await add_edge(db, uid, c2.id, c3.id, "prerequisite_of", review_status="confirmed"))
            self.assertTrue(await add_edge(db, uid, c3.id, c4.id, "prerequisite_of", review_status="confirmed"))

            s1 = await db.scalar(
                select(UserConceptState).where(
                    UserConceptState.user_id == uid, UserConceptState.concept_id == c1.id
                )
            )
            s2 = await db.scalar(
                select(UserConceptState).where(
                    UserConceptState.user_id == uid, UserConceptState.concept_id == c2.id
                )
            )
            assert s1 and s2
            s1.mastery_estimate, s1.confidence = 85.0, 0.8
            s2.mastery_estimate, s2.confidence = 35.0, 0.5
            await db.flush()

            store = create_graph_store(db)
            paths = await store.find_concept_paths(
                user_id=uid,
                start_concept_ids=(c1.id,),
                target_concept_ids=(c4.id,),
                relation_types=("prerequisite_of",),
                max_depth=5,
                limit=3,
            )
            self.assertEqual(len(paths), 1)
            self.assertEqual([n.object_id for n in paths[0].nodes], [c1.id, c2.id, c3.id, c4.id])

            path_result = await build_learning_paths(
                db,
                user_id=uid,
                start_concept_ids=(c1.id,),
                target_concept_id=c3.id,
                relation_types=("prerequisite_of",),
            )
            self.assertEqual(path_result["status"], "ok")
            self.assertEqual(path_result["runtime"]["effective_backend"], "sql")
            self.assertEqual(len(path_result["paths"]), 1)

            diag = await diagnose_concept_graph(db, user_id=uid, concept_query="KV Cache", depth=2)
            self.assertTrue(diag["found"])
            self.assertEqual(diag["backend"], "postgresql_sql")
            gap_names = [g["name"] for g in diag["prerequisite_gaps"]]
            self.assertIn("Causal Mask", gap_names)
            unlock_names = [u["name"] for u in diag["downstream_unlocks"]]
            self.assertIn("Prefix Reuse", unlock_names)
            self.assertGreaterEqual(len(diag["learning_paths"]), 1)

    async def test_mindmap_and_chapter_auto_edges(self) -> None:
        self.assertEqual(clean_mindmap_concept_label("一 KV Cache 友好设计 图2-6"), "KV Cache 友好设计")
        self.assertIsNone(clean_mindmap_concept_label("概述"))
        self.assertIsNone(clean_mindmap_concept_label("实验2-3 上下文管理对照"))

        async with self.session_factory() as db:
            uid = self.uid
            mat = Material(user_id=uid, title="Agent 上下文工程", content="body", file_type="md")
            db.add(mat)
            await db.flush()
            ch1 = Chapter(material_id=mat.id, title="第1章 注意力基础", order_index=1, content="a")
            ch2 = Chapter(material_id=mat.id, title="第2章 KV Cache", order_index=2, content="b")
            db.add_all([ch1, ch2])
            await db.flush()

            root = {
                "id": "n0",
                "label": "第2章 思维导图",
                "children": [
                    {
                        "id": "n1",
                        "label": "注意力机制",
                        "children": [
                            {"id": "n2", "label": "因果掩码", "detail": "屏蔽未来 token"},
                            {"id": "n3", "label": "Attention Sink", "detail": "首 token 汇聚注意力"},
                        ],
                    },
                    {
                        "id": "n4",
                        "label": "KV Cache 优化",
                        "children": [
                            {"id": "n5", "label": "跨请求前缀复用", "detail": "保持前缀稳定避免重算"},
                        ],
                    },
                ],
            }
            relations = [
                {"from": "n2", "to": "n5", "label": "前置决定前缀可复用性"},
                {"from": "n3", "to": "n5", "label": "与窗口裁剪存在权衡"},
            ]
            harvest = await harvest_mindmap_to_concept_graph(
                db,
                user_id=uid,
                root=root,
                relations=relations,
                material_id=mat.id,
                chapter_id=ch2.id,
            )
            self.assertGreaterEqual(harvest["concepts_touched"], 4)
            self.assertGreaterEqual(harvest["edges_added"], 4)

            edges = list((await db.scalars(select(ConceptEdge).where(ConceptEdge.user_id == uid))).all())
            edge_types = {e.edge_type for e in edges}
            self.assertIn("part_of", edge_types)
            self.assertIn("prerequisite_of", edge_types)
            self.assertIn("contradicts", edge_types)

            ca = await upsert_concept(db, uid, "Token 嵌入", review_status="confirmed")
            cb = await upsert_concept(db, uid, "位置编码", review_status="confirmed")
            cc = await upsert_concept(db, uid, "Prefill 阶段", review_status="confirmed")
            assert ca and cb and cc
            await link_concept(db, uid, ca.id, "chapter", ch1.id)
            await link_concept(db, uid, cb.id, "chapter", ch1.id)
            await link_concept(db, uid, cc.id, "chapter", ch2.id)

            enrich = await enrich_material_concept_edges(db, user_id=uid, material_id=mat.id)
            self.assertGreaterEqual(enrich["related_added"], 1)
            self.assertGreaterEqual(enrich["prerequisite_added"], 1)

    async def test_cognitive_evolution_timeline_and_sql_only_rag(self) -> None:
        async with self.session_factory() as db:
            uid = self.uid
            now = utc_now_db()

            m_old = UserMemory(
                user_id=uid,
                memory_key="learning_focus",
                memory_value="正在学习第2章 KV Cache",
                category="goal",
                status="archived",
                review_status="confirmed",
            )
            m_new = UserMemory(
                user_id=uid,
                memory_key="learning_focus",
                memory_value="已掌握第2章，切换学习第3章 Tool Calling",
                category="goal",
                status="active",
                review_status="confirmed",
            )
            db.add_all([m_old, m_new])
            await db.flush()

            d_old = MemoryDeclaration(
                user_id=uid,
                memory_id=m_old.id,
                subject="learner",
                predicate="goal",
                fact_key="learning_focus",
                value=m_old.memory_value,
                review_status="superseded",
                valid_from=now - timedelta(days=3),
                valid_to=now,
                observed_at=now - timedelta(days=3),
            )
            db.add(d_old)
            await db.flush()
            d_new = MemoryDeclaration(
                user_id=uid,
                memory_id=m_new.id,
                subject="learner",
                predicate="goal",
                fact_key="learning_focus",
                value=m_new.memory_value,
                review_status="confirmed",
                valid_from=now,
                observed_at=now,
                supersedes_id=d_old.id,
            )
            db.add(d_new)

            conv = ChatConversation(user_id=uid, title="KV Cache 精读")
            db.add(conv)
            await db.flush()
            db.add(
                ConversationSummary(
                    user_id=uid,
                    conversation_id=conv.id,
                    summary="澄清了 Prefill 和 Decode 对 KV Cache 的不同影响",
                    topics=json.dumps(["KV Cache", "Prefill"], ensure_ascii=False),
                    confusions=json.dumps(["前缀改动是否触发全量重算"], ensure_ascii=False),
                    misconceptions=json.dumps(["曾误以为中间改动不影响后续缓存"], ensure_ascii=False),
                    decisions=json.dumps(["通过实验验证前缀稳定原则"], ensure_ascii=False),
                    last_message_at=now,
                )
            )
            await db.flush()

            timeline = await build_cognitive_evolution_timeline(db, user_id=uid, limit=8)
            self.assertEqual(timeline["backend"], "postgresql_temporal_sql")
            self.assertEqual(len(timeline["memory_transitions"]), 1)
            self.assertIn("Tool Calling", timeline["memory_transitions"][0]["to_value"])
            self.assertEqual(len(timeline["coach_milestones"]), 1)
            self.assertIn("KV Cache", timeline["coach_milestones"][0]["topics"])

            brief = await compact_cognitive_evolution_brief(db, user_id=uid)
            self.assertIsNotNone(brief)
            assert brief is not None
            self.assertEqual(len(brief["memory_transitions"]), 1)

            await refresh_experiences(db, uid, now=now)
            recalled = await recall_episodes(db, uid, "KV Cache 前缀", limit=5, now=now)
            self.assertEqual(recalled["backend"], "sql")
            self.assertTrue(
                any(exp.get("epistemic_type") == "coach_digest" for exp in recalled["experiences"])
            )

            self.assertIn("trace_concept_graph", COACH_READ_TOOLS)
            self.assertIn("get_learning_timeline", COACH_READ_TOOLS)
            self.assertEqual(settings.SMALL_MATERIAL_THRESHOLD, 30000)
            rag = RAGService()
            await rag.initialize()
            status = await rag.get_status(uid)
            self.assertEqual(status["backend"], "postgresql_sql")
            self.assertTrue(status["initialized"])

    async def test_patch_mindmap_ui_block_persists_and_harvests_edges(self) -> None:
        from app.models.chat import ChatMessage
        from app.models.chat_ui_block import ChatUIBlock
        from app.routers.conversations import (
            UpdateMindmapUiBlockRequest,
            update_mindmap_ui_block,
        )

        async with self.session_factory() as db:
            uid = self.uid
            user = await db.get(User, uid)
            assert user is not None
            conv = ChatConversation(user_id=uid, title="导图图形编辑测试")
            db.add(conv)
            await db.flush()
            msg = ChatMessage(
                conversation_id=conv.id,
                role="assistant",
                content="思维导图",
                status="completed",
            )
            db.add(msg)
            await db.flush()
            block = ChatUIBlock(
                conversation_id=conv.id,
                block_id="mm-edit-block-1",
                user_id=uid,
                source_message_id=msg.id,
                version=1,
                payload={
                    "kind": "mindmap",
                    "block_id": "mm-edit-block-1",
                    "title": "旧标题",
                    "root": {"id": "n0", "label": "旧标题", "depth": 0, "branchIndex": -1, "children": []},
                    "relations": [],
                    "mermaid_source": "mindmap\n  root((旧标题))",
                },
            )
            db.add(block)
            await db.commit()

            body = UpdateMindmapUiBlockRequest(
                title="Transformer 核心",
                root={
                    "id": "n0",
                    "label": "Transformer 核心",
                    "depth": 0,
                    "branchIndex": -1,
                    "children": [
                        {
                            "id": "n1",
                            "label": "自注意力机制",
                            "depth": 1,
                            "branchIndex": 0,
                            "children": [
                                {"id": "n2", "label": "缩放点积", "depth": 2, "branchIndex": 0, "children": []},
                            ],
                        }
                    ],
                },
                relations=[],
                mermaid_source="mindmap\n  root((Transformer 核心))\n    自注意力机制\n      缩放点积",
                node_count=3,
                max_depth=2,
            )
            res = await update_mindmap_ui_block("mm-edit-block-1", body, db=db, current_user=user)
            self.assertTrue(res["ok"])
            self.assertEqual(res["version"], 2)
            self.assertEqual(res["payload"]["title"], "Transformer 核心")
            self.assertIn("缩放点积", res["payload"]["mermaid_source"])

            edges = list((await db.scalars(select(ConceptEdge).where(ConceptEdge.user_id == uid))).all())
            self.assertGreaterEqual(len(edges), 1)
