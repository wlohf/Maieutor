"""Unit tests for AI conversation title summarization and safety guards."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.chat import ChatConversation
from app.models.material import Chapter, Material
from app.models.user import User
from app.services.chat_titles import (
    build_provisional_title,
    generate_and_persist_conversation_title,
    is_placeholder_title,
    sanitize_generated_title,
)


class _StubTitleProvider:
    def __init__(self, reply: str | Exception):
        self.reply = reply
        self.closed = False
        self.last_messages = None

    async def chat(self, messages, system_prompt=None, temperature=0.2):
        self.last_messages = messages
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    async def aclose(self):
        self.closed = True


class ChatTitlesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'titles.sqlite'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            db.add(User(id=1, username="u1", email="u1@example.com", hashed_password="h", is_active=True))
            mat = Material(id=10, user_id=1, title="深度学习入门", file_type="md", content="...")
            db.add(mat)
            await db.flush()
            db.add(Chapter(id=20, material_id=10, title="第二章 注意力机制", content="...", order_index=2))
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    def test_provisional_and_sanitize_helpers(self):
        self.assertTrue(is_placeholder_title(""))
        self.assertTrue(is_placeholder_title("新对话"))
        self.assertTrue(is_placeholder_title("New chat"))
        self.assertFalse(is_placeholder_title("随手问 · 12月11日"))
        self.assertEqual(build_provisional_title("  解释一下\n梯度下降  "), "解释一下 梯度下降")
        self.assertEqual(sanitize_generated_title('标题：「第二章 · 注意力机制原理」。'), "第二章 · 注意力机制原理")
        self.assertIsNone(sanitize_generated_title("新对话"))

    async def test_generates_and_persists_ai_title_for_provisional_conversation(self):
        provisional = build_provisional_title("老师你好，我想系统学习一下第二章里关于缩放点积注意力的核心推导和直觉")
        async with self.sessions() as db:
            conv = ChatConversation(id=101, user_id=1, title=provisional, chapter_id=20, material_id=10)
            db.add(conv)
            await db.commit()

        stub = _StubTitleProvider("第二章 · 缩放点积注意力推导")

        async def _factory(db, user_id, scenario=None):
            return stub

        title = await generate_and_persist_conversation_title(
            user_id=1,
            conversation_id=101,
            first_message="老师你好，我想系统学习一下第二章里关于缩放点积注意力的核心推导和直觉",
            provisional_title=provisional,
            chapter_id=20,
            material_id=10,
            sessionmaker=self.sessions,
            create_provider_fn=_factory,
        )
        self.assertEqual(title, "第二章 · 缩放点积注意力推导")
        self.assertTrue(stub.closed)
        async with self.sessions() as db:
            saved = await db.scalar(select(ChatConversation).where(ChatConversation.id == 101))
            self.assertEqual(saved.title, "第二章 · 缩放点积注意力推导")

    async def test_never_overwrites_manual_rename_or_explicit_title(self):
        provisional = build_provisional_title("帮我复习上下文压缩")
        async with self.sessions() as db:
            conv = ChatConversation(id=102, user_id=1, title="我手动改好的标题")
            db.add(conv)
            await db.commit()

        stub = _StubTitleProvider("上下文压缩复盘")

        async def _factory(db, user_id, scenario=None):
            return stub

        title = await generate_and_persist_conversation_title(
            user_id=1,
            conversation_id=102,
            first_message="帮我复习上下文压缩",
            provisional_title=provisional,
            sessionmaker=self.sessions,
            create_provider_fn=_factory,
        )
        self.assertIsNone(title)
        async with self.sessions() as db:
            saved = await db.scalar(select(ChatConversation).where(ChatConversation.id == 102))
            self.assertEqual(saved.title, "我手动改好的标题")

    async def test_graceful_fallback_on_provider_error(self):
        provisional = build_provisional_title("解释一下梯度下降")
        async with self.sessions() as db:
            db.add(ChatConversation(id=103, user_id=1, title=provisional))
            await db.commit()

        stub = _StubTitleProvider(RuntimeError("upstream timeout"))

        async def _factory(db, user_id, scenario=None):
            return stub

        title = await generate_and_persist_conversation_title(
            user_id=1,
            conversation_id=103,
            first_message="解释一下梯度下降",
            provisional_title=provisional,
            sessionmaker=self.sessions,
            create_provider_fn=_factory,
        )
        self.assertIsNone(title)
        self.assertTrue(stub.closed)
        async with self.sessions() as db:
            saved = await db.scalar(select(ChatConversation).where(ChatConversation.id == 103))
            self.assertEqual(saved.title, provisional)
