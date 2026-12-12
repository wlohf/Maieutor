"""Tests for temporary side-thread clarifications, fast distillation, main-context toggle, and Anki conversion."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import Base, get_db
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.user import User
from app.routers.side_threads import router as side_threads_router
from app.services.side_thread_service import build_side_thread_context_block
import app.main  # noqa: F401


class FakeProvider:
    def __init__(self, responses: list[str], model: str = "fast-mini"):
        self.responses = list(responses)
        self.model = model
        self.calls: list[dict] = []

    async def chat(self, messages, system_prompt="", temperature=0.4):
        self.calls.append({"messages": messages, "system_prompt": system_prompt, "temperature": temperature})
        if not self.responses:
            raise RuntimeError("upstream unavailable")
        return self.responses.pop(0)


class SideThreadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.temp.name) / 'side.db'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

        self.app = FastAPI()
        self.app.include_router(side_threads_router, prefix="/api/side-threads")

        async def db_dep():
            async with self.factory() as session:
                yield session

        self.uid = 1
        self.app.dependency_overrides[get_db] = db_dep
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=self.uid)

        async with self.factory.begin() as db:
            u1 = User(username="learner1", email="l1@example.com", hashed_password="x")
            u2 = User(username="learner2", email="l2@example.com", hashed_password="x")
            db.add_all([u1, u2])
            await db.flush()
            c1 = ChatConversation(user_id=u1.id, title="Transformer 主线")
            c2 = ChatConversation(user_id=u1.id, title="另一段复习对话")
            db.add_all([c1, c2])
            await db.flush()
            self.u1_id, self.u2_id = u1.id, u2.id
            self.c1_id, self.c2_id = c1.id, c2.id

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.engine.dispose()
        self.temp.cleanup()

    async def test_full_side_thread_lifecycle_context_toggle_and_idempotent_anki(self):
        self.uid = self.u1_id
        # 1. Create side thread anchored to conversation c1
        created = await self.client.post("/api/side-threads", json={
            "term": "KV Cache",
            "source_excerpt": "解码阶段引入 KV Cache 可以避免重复计算历史 token 的键和值矩阵。",
            "conversation_id": self.c1_id,
            "inject_main_context": True,
        })
        self.assertEqual(created.status_code, 201, created.text)
        tid = created.json()["id"]

        # 2. Ask a quick question inside side thread
        reply_provider = FakeProvider(["KV Cache 就是把前面已经算过的 Key 和 Value 矩阵缓存下来，每生成一个新词时只算新词的 QKV，再和缓存拼接。"])
        with patch("app.services.side_thread_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=reply_provider)):
            asked = await self.client.post(f"/api/side-threads/{tid}/messages", json={
                "question": "KV Cache 到底缓存了什么，为什么能加速？",
            })
        self.assertEqual(asked.status_code, 200, asked.text)
        self.assertEqual(len(asked.json()["messages"]), 2)

        # Verify main chat_messages table remained completely untouched (0 messages)
        async with self.factory() as db:
            main_msg_count = await db.scalar(select(func.count(ChatMessage.id)))
            self.assertEqual(main_msg_count, 0)

        # 3. Settle with fast model JSON distillation -> marks needs_review
        distill_json = json.dumps({
            "confusion_point": "不清楚 KV Cache 缓存的具体张量及加速原因",
            "resolution_summary": "已理清 KV Cache 缓存历史 token 的 K/V 矩阵，解码时免去重复前向计算",
            "review_prompt": "推理阶段 KV Cache 缓存了哪两个矩阵？为什么不缓存 Q？",
            "review_answer": "缓存历史 token 的 Key 和 Value 矩阵；Query 只用于当前步计算注意力，无需给后续步复用。",
            "still_unclear": False,
        }, ensure_ascii=False)
        fast_provider = FakeProvider([distill_json], model="qwen-fast")
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(fast_provider, "fast:qwen-fast"))):
            settled = await self.client.post(f"/api/side-threads/{tid}/settle", json={
                "status": "needs_review",
                "inject_main_context": True,
            })
        self.assertEqual(settled.status_code, 200, settled.text)
        body = settled.json()
        self.assertEqual(body["status"], "needs_review")
        self.assertEqual(body["distill_model"], "fast:qwen-fast")
        self.assertIn("KV Cache", body["resolution_summary"])

        # 4. Context block includes concise 1-line note for c1 AND cross-conv blindspot for c2
        async with self.factory() as db:
            c1_ctx = await build_side_thread_context_block(db, self.u1_id, self.c1_id)
            c2_ctx = await build_side_thread_context_block(db, self.u1_id, self.c2_id)
        self.assertIn("本次对话的临时概念澄清", c1_ctx)
        self.assertIn("KV Cache", c1_ctx)
        self.assertIn("近期待巩固的概念盲点", c2_ctx)
        self.assertIn("为什么不缓存 Q", c2_ctx)

        # 5. Turning off inject_main_context removes it from c1 current-thread injection
        patched = await self.client.patch(f"/api/side-threads/{tid}", json={"inject_main_context": False})
        self.assertEqual(patched.status_code, 200)
        async with self.factory() as db:
            c1_ctx_after = await build_side_thread_context_block(db, self.u1_id, self.c1_id)
        self.assertNotIn("本次对话的临时概念澄清", c1_ctx_after)

        # 6. Pending Anki inbox returns this thread before conversion
        pending = await self.client.get("/api/side-threads?pending_anki=true")
        self.assertEqual(pending.status_code, 200)
        self.assertEqual([x["id"] for x in pending.json()["items"]], [tid])

        # 7. Convert to Anki card (idempotent on second call)
        conv1 = await self.client.post(f"/api/side-threads/{tid}/to-anki", json={})
        self.assertEqual(conv1.status_code, 200, conv1.text)
        self.assertTrue(conv1.json()["created"])
        card_id = conv1.json()["card"]["id"]

        conv2 = await self.client.post(f"/api/side-threads/{tid}/to-anki", json={})
        self.assertEqual(conv2.status_code, 200)
        self.assertFalse(conv2.json()["created"])
        self.assertEqual(conv2.json()["card"]["id"], card_id)

        async with self.factory() as db:
            anki_count = await db.scalar(select(func.count(AnkiCard.id)).where(AnkiCard.user_id == self.u1_id))
            self.assertEqual(anki_count, 1)

        # After conversion, pending_anki inbox no longer lists it
        pending_after = await self.client.get("/api/side-threads?pending_anki=true")
        self.assertEqual(pending_after.json()["items"], [])

        # 8. Owner isolation: user 2 cannot touch user 1's side thread
        self.uid = self.u2_id
        for method, url, payload in [
            ("post", f"/api/side-threads/{tid}/messages", {"question": "steal"}),
            ("post", f"/api/side-threads/{tid}/settle", {"status": "resolved"}),
            ("patch", f"/api/side-threads/{tid}", {"status": "dismissed"}),
            ("post", f"/api/side-threads/{tid}/to-anki", {}),
            ("delete", f"/api/side-threads/{tid}", None),
        ]:
            resp = await getattr(self.client, method)(url, json=payload) if payload is not None else await getattr(self.client, method)(url)
            self.assertEqual(resp.status_code, 404)

    async def test_settle_falls_back_to_rules_when_fast_model_unavailable(self):
        self.uid = self.u1_id
        created = await self.client.post("/api/side-threads", json={"term": "FlashAttention"})
        tid = created.json()["id"]
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(None, None))):
            settled = await self.client.post(f"/api/side-threads/{tid}/settle", json={"status": "resolved"})
        self.assertEqual(settled.status_code, 200)
        self.assertEqual(settled.json()["distill_model"], "rules_fallback")
        self.assertIn("FlashAttention", settled.json()["review_prompt"])

    async def test_real_side_stream_parks_returns_and_resumes_only_when_relevant(self):
        from app.models.goal import Task
        async with self.factory.begin() as db:
            main = ChatMessage(conversation_id=self.c1_id, role="user", content="注意力梯度怎么计算？")
            db.add(main)
        base = "/api/side-threads"
        invalid = await self.client.post(base, json={"term": "符号", "conversation_id": self.c2_id,
                                                     "main_question_id": main.id})
        self.assertEqual(invalid.status_code, 404)
        created = (await self.client.post(base, json={"term": "softmax", "conversation_id": self.c1_id,
                                                     "return_checkpoint": "方差展开第二步"})).json()
        self.assertEqual(created["main_question_id"], str(main.id))
        tid = created["id"]
        tangent = "顺便先记一下：" + "设备" * 120 + " FlashAttention SRAM"
        with patch("app.services.side_thread_service.AIProviderFactory.create_provider") as factory:
            resp = await self.client.post(f"{base}/{tid}/messages/stream", json={"question": tangent})
            factory.assert_not_called()
        self.assertIn("data: [DONE]", resp.text)
        returned = (await self.client.post(f"{base}/{tid}/return", json={})).json()
        self.assertEqual(returned["thread"]["status"], "parked")
        self.assertEqual(returned["thread"]["parked_question"], tangent)
        self.assertEqual(returned["thread"]["messages"], [])
        self.assertEqual(returned["return_to_main"]["return_checkpoint"], "方差展开第二步")
        self.assertEqual(returned["return_to_main"]["return_route"], f"/conversations/{self.c1_id}?highlight_msg={main.id}")
        relevant = f"{base}/relevant?conversation_id={self.c1_id}"
        self.assertEqual((await self.client.get(relevant)).json()["items"], [])
        async with self.factory.begin() as db:
            self.assertEqual(await db.scalar(select(func.count(Task.id))), 0)
            self.assertEqual(await db.scalar(select(func.count(ChatMessage.id))), 1)
            db.add(ChatMessage(conversation_id=self.c1_id, role="user", content="FlashAttention 怎么分块？"))
        self.assertEqual((await self.client.get(relevant)).json()["items"][0]["id"], tid)
        self.uid = self.u2_id
        self.assertEqual((await self.client.get(relevant)).status_code, 404)
        self.assertEqual((await self.client.post(f"{base}/{tid}/return", json={})).status_code, 404)
        self.uid = self.u1_id
        provider = FakeProvider(["分块计算。"])
        with patch("app.services.side_thread_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=provider)):
            answer = await self.client.post(f"{base}/{tid}/messages", json={"question": tangent, "deepen": True})
        self.assertEqual(answer.json()["status"], "open")
        self.assertEqual(answer.json()["messages"][0]["content"], tangent)
        self.assertIn("主动接上", provider.calls[0]["system_prompt"])
        self.assertEqual((await self.client.get(relevant)).json()["items"], [])

    async def test_followup_question_reopens_settled_side_thread(self):
        self.uid = self.u1_id
        created = await self.client.post("/api/side-threads", json={"term": "RoPE"})
        tid = created.json()["id"]
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(None, None))):
            settled = await self.client.post(f"/api/side-threads/{tid}/settle", json={"status": "resolved"})
        self.assertEqual(settled.status_code, 200)
        self.assertEqual(settled.json()["status"], "resolved")

        reply_provider = FakeProvider(["RoPE 通过旋转矩阵把绝对位置编码转为相对位置依赖。"])
        with patch("app.services.side_thread_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=reply_provider)):
            asked = await self.client.post(f"/api/side-threads/{tid}/messages", json={"question": "为什么能表达相对位置？"})
        self.assertEqual(asked.status_code, 200, asked.text)
        self.assertEqual(asked.json()["status"], "open")
        self.assertEqual(len(asked.json()["messages"]), 2)

    async def test_stream_endpoint_emits_sse_deltas_persists_messages_and_reopens_settled(self):
        self.uid = self.u1_id
        created = await self.client.post("/api/side-threads", json={"term": "状态卡 vs 交接记录"})
        tid = created.json()["id"]
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(None, None))):
            await self.client.post(f"/api/side-threads/{tid}/settle", json={"status": "resolved"})

        class StreamingFakeProvider:
            model = "stream-test"

            async def chat_stream(self, messages, system_prompt="", temperature=0.4):
                for piece in ["状态卡用于当前窗口提醒目标，", "交接记录用于清空上下文后接力。"]:
                    yield piece

        with patch("app.services.side_thread_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=StreamingFakeProvider())):
            resp = await self.client.post(
                f"/api/side-threads/{tid}/messages/stream",
                json={"question": "为什么状态卡不够，还要交接记录？"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
        events = []
        done_seen = False
        for line in resp.text.splitlines():
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                done_seen = True
                continue
            events.append(json.loads(payload))
        self.assertTrue(done_seen)
        deltas = [e["content"] for e in events if "content" in e]
        self.assertEqual("".join(deltas), "状态卡用于当前窗口提醒目标，交接记录用于清空上下文后接力。")
        thread_evt = next(e for e in events if e.get("type") == "thread")
        self.assertEqual(thread_evt["thread"]["status"], "open")
        self.assertEqual(len(thread_evt["thread"]["messages"]), 2)

    async def test_to_anki_re_distills_fallback_card_with_why_and_parses_think_tags(self):
        self.uid = self.u1_id
        created = await self.client.post("/api/side-threads", json={
            "term": "哪怕刚做完压缩还是会急着收尾，真正根治的招是写一份结构化交接记录",
            "source_excerpt": "上下文压缩后模型仍可能仓促收尾，需要交接记录承接完整任务状态。",
        })
        tid = created.json()["id"]
        reply_provider = FakeProvider(["状态卡只保留轻量约束，新窗口模型完全失忆，必须靠交接记录保存已查明事实与下一步。"])
        with patch("app.services.side_thread_service.AIProviderFactory.create_provider", new=AsyncMock(return_value=reply_provider)):
            await self.client.post(f"/api/side-threads/{tid}/messages", json={"question": "这个东西和状态卡有啥区别？"})

        # Initially falls back to rules when fast model is unavailable
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(None, None))):
            settled = await self.client.post(f"/api/side-threads/{tid}/settle", json={"status": "needs_review"})
        self.assertEqual(settled.json()["distill_model"], "rules_fallback")
        self.assertIn("为什么：", settled.json()["review_answer"])

        # Later when fast model returns (even wrapped in <think>...</think>), converting to Anki upgrades it!
        distill_payload = "<think>分析用户追问的是跨窗口失忆原因...</think>\n```json\n" + json.dumps({
            "confusion_point": "混淆状态卡与结构化交接记录的适用场景",
            "resolution_summary": "跨窗口重启时须用结构化交接记录承接完整事实与边界，状态卡仅用于同窗口轻提醒。",
            "review_prompt": "清空上下文开新窗口时，为什么不能只用状态卡而必须写结构化交接记录？",
            "review_answer": "结论：状态卡只存轻量目标约束，新窗口必须靠结构化交接记录传递已查明事实、排除假设和下一步。\n为什么：新窗口模型会完全失忆，缺少事实与排查边界会导致重复踩坑或过早收尾。",
            "still_unclear": False,
        }, ensure_ascii=False) + "\n```"
        fast_provider = FakeProvider([distill_payload], model="qwen-reason")
        with patch("app.services.side_thread_service.resolve_fast_provider", new=AsyncMock(return_value=(fast_provider, "fast:qwen-reason"))):
            anki_res = await self.client.post(f"/api/side-threads/{tid}/to-anki", json={})
        self.assertEqual(anki_res.status_code, 200, anki_res.text)
        card = anki_res.json()["card"]
        self.assertIn("为什么不能只用状态卡", card["front"])
        self.assertIn("结论：", card["back"])
        self.assertIn("为什么：", card["back"])
        self.assertEqual(anki_res.json()["thread"]["distill_model"], "fast:qwen-reason")


if __name__ == "__main__":
    unittest.main()
