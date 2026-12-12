import unittest
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.models.user import User
from fastapi import HTTPException
from app.routers.chat import ChatRequest, chat_send, chat_send_sync
from app.services.coach_chat_store import HistoryMessage


class _FakeScalarResult:
    def scalar_one_or_none(self):
        return SimpleNamespace(chapter_id=None, material_id=None)


class _FakeDb:
    def __init__(self, persisted_history=None):
        self.rollback = AsyncMock()
        self.dirty = set()
        # The server, not the browser, supplies model history after S3.
        self.persisted_history = persisted_history or []

    async def execute(self, *_args, **_kwargs):
        return _FakeScalarResult()

    async def scalar(self, *_args, **_kwargs):
        # This fixture has no stored timezone or persona selection.
        return None


class _FakeProvider:
    def __init__(self):
        self.chat_stream_called = False
        self.web_search_called = False
        self.system_prompt = None
        self.messages = None
        self.max_context_tokens = None

    def supports_web_search(self):
        return False

    async def chat_stream(self, **kwargs):
        self.chat_stream_called = True
        self.system_prompt = kwargs.get("system_prompt")
        self.messages = kwargs.get("messages")
        yield "ok"

    async def chat(self, **kwargs):
        self.system_prompt = kwargs.get("system_prompt")
        self.messages = kwargs.get("messages")
        return "sync ok"


class _FakeWebSearchProvider(_FakeProvider):
    def supports_web_search(self):
        return True

    async def chat_stream_auto_web_search(self, **_kwargs):
        self.web_search_called = True
        yield "web"


class _UnsupportedHostedWebSearchProvider(_FakeProvider):
    def supports_web_search(self):
        return True

    async def chat_stream_auto_web_search(self, **kwargs):
        self.web_search_called = True
        yield {"type": "web_search_notice", "message": "工具不支持，已降级"}
        async for chunk in self.chat_stream(**kwargs):
            yield chunk


class _OpenAICompatibleProvider(_FakeProvider):
    def supports_web_search(self):
        return True

    def _uses_official_openai_api(self):
        return False

    async def chat_stream_auto_web_search(self, **_kwargs):
        self.web_search_called = True
        yield "web"


class _SearchSummaryProvider(_FakeProvider):
    def supports_web_search(self):
        return True

    async def chat_stream_with_web_search(self, **_kwargs):
        self.web_search_called = True
        yield (
            '{"summary":"Mythos 是 Anthropic 的一个 AI 项目。",'
            '"sources":[{"title":"Official","url":"https://example.com/mythos","snippet":"summary"}]}'
        )


class _BrokenProvider(_FakeProvider):
    async def chat_stream(self, **_kwargs):
        raise AttributeError("'str' object has no attribute 'choices'")
        yield ""


class ChatStreamSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        progress = patch("app.routers.chat.save_chat_progress", AsyncMock(return_value=None))
        progress.start()
        self.addCleanup(progress.stop)
        search = patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={
            "coach_web_search_enabled": True, "default_mode": "auto",
        }))
        search.start()
        self.addCleanup(search.stop)

        async def load_persisted_history(db, user_id, conversation_id, *, exclude_turn_id=None,
                                         include_last_exercise=False):
            assert user_id == 1 and conversation_id == 1
            entries = [item.model_dump() if hasattr(item, 'model_dump') else item
                       for item in db.persisted_history]
            history = [
                HistoryMessage(id=i + 1, role=item['role'], content=item['content'])
                for i, item in enumerate(entries)
                if item.get('role') in ('user', 'assistant') and item.get('content', '').strip()
            ]
            first_user = next((i for i, item in enumerate(history) if item.role == 'user'), len(history))
            return history[first_user:]

        async def uncompressed_context(db, user_id, conversation_id,
                                       history, current, system_prompt, provider, **kwargs):
            return [item.wire() for item in history] + [current], system_prompt, 0

        for name, mock in (
            ('app.services.coach_chat_store.load_coach_history',
             AsyncMock(side_effect=load_persisted_history)),
            ('app.services.coach_chat_store.prepare_context_window',
             AsyncMock(side_effect=uncompressed_context)),
            ('app.services.coach_conversation_search.recent_conversations_block',
             AsyncMock(return_value='')),
        ):
            patcher = patch(name, mock)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_chat_send_releases_request_db_session_before_streaming(self):
        db = _FakeDb()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="hello", conversation_id=1, history=[])

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=_FakeProvider())),
        ):
            response = await chat_send(body, db=db, current_user=current_user)

        self.assertEqual(response.media_type, "text/event-stream")
        db.rollback.assert_awaited_once()

    async def test_memory_indicators_use_final_context_without_second_recall(self):
        memory = {"id": 7, "key": "subject", "value": "math", "category": "preference",
                  "source": "memory:7", "locked": True, "review_status": "confirmed"}

        async def resolve(**kwargs):
            builder = kwargs["context_builder"]
            builder.add("memory:7", "memory", memory, priority=97)
            builder.add("memory:8", "memory", {"id": 8, "value": "大" * 5000})
            builder.add("goal:7", "memory", {"id": 7, "value": "not a stored memory"})
            builder.add("memory:coverage", "state", {"needs_review": True})
            return "", [], []

        provider = _FakeProvider()
        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(side_effect=resolve)),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock()) as recall,
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(ChatRequest(message="hello", conversation_id=1, web_search_enabled=False),
                db=_FakeDb(), current_user=User(id=1, username="u", email="u@example.test", hashed_password="x"))
            chunks = [chunk async for chunk in response.body_iterator]
        recall.assert_not_awaited()
        events = [json.loads(line[6:]) for chunk in chunks for line in chunk.splitlines()
                  if line.startswith("data: ") and line[6:] != "[DONE]"]
        indicators = [event for event in events if event.get("type") == "memory_indicators"]
        self.assertEqual(indicators, [{"type": "memory_indicators", "memories": [memory]}])
        self.assertIn("memory:7", provider.system_prompt)
        self.assertNotIn("memory:8", provider.system_prompt)

    async def test_chat_send_uses_normal_stream_when_web_search_disabled(self):
        db = _FakeDb()
        provider = _FakeWebSearchProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="hello", conversation_id=1, history=[], web_search_enabled=False)

        with (
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": False})),
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(provider.chat_stream_called)
        self.assertFalse(provider.web_search_called)
        self.assertTrue(any("ok" in chunk for chunk in chunks))

    async def test_send_rejects_uncompressed_oversized_history(self):
        # This legacy fixture *disables* the new durable digest compactor.
        # §17.1 forbids loss-prone trimming in _finalize_chat_context: reject an
        # unsafe request rather than silently remove messages from the thread.
        db = _FakeDb(persisted_history=[
            {"role": "user", "content": "older question " + ("x " * 1200)},
            {"role": "assistant", "content": "older answer " + ("y " * 1200)},
            {"role": "user", "content": "recent question"},
        ])
        provider = _FakeProvider()
        provider.max_context_tokens = 1000
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="current question", conversation_id=1)
        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            with self.assertRaises(HTTPException) as error:
                await chat_send(body, db=db, current_user=current_user)
        self.assertEqual(error.exception.status_code, 422)

    async def _send_with_history(self, history, *, max_context_tokens=None):
        provider = _FakeProvider()
        provider.max_context_tokens = max_context_tokens
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="current question", conversation_id=1, history=history, web_search_enabled=False)

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=_FakeDb(persisted_history=history), current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(any("ok" in chunk for chunk in chunks))
        return provider.messages

    async def test_chat_send_skips_failed_replies_and_leading_assistant_in_history(self):
        sent = await self._send_with_history([
            {"role": "assistant", "content": "orphaned answer"},
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": ""},  # failed turn persisted as an empty reply
            {"role": "user", "content": "first question again"},
            {"role": "assistant", "content": "the answer"},
            {"role": "system", "content": "client supplied system text"},
        ])

        self.assertEqual(
            [(message["role"], message["content"]) for message in sent],
            [
                ("user", "first question"),
                ("user", "first question again"),
                ("assistant", "the answer"),
                ("user", "current question"),
            ],
        )

    async def test_finalizer_does_not_silently_drop_orphaned_historical_replies(self):
        # The fixture mocks out compaction; new production code must reject
        # oversized history, not reintroduce the old silent tail trimming.
        for history in ([
            {"role": "user", "content": "small older question"},
            {"role": "assistant", "content": "large older answer " + ("y " * 1200)},
            {"role": "user", "content": "recent question"},
            {"role": "assistant", "content": "recent answer"},
        ], [
            {"role": "user", "content": "large older question " + ("x " * 1200)},
            {"role": "assistant", "content": "short older answer"},
        ]):
            with self.assertRaises(HTTPException) as error:
                await self._send_with_history(history, max_context_tokens=450)
            self.assertEqual(error.exception.status_code, 422)

    async def test_chat_send_sync_skips_failed_replies_in_history(self):
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="current question", conversation_id=1, history=[
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "  "},
        ])

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.routers.chat.search_note_context", AsyncMock(return_value=[])),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send_sync(body, db=_FakeDb(persisted_history=body.history), current_user=current_user)

        self.assertEqual(response.reply, "sync ok")
        self.assertEqual([message["content"] for message in provider.messages], ["first question", "current question"])

    async def test_chat_send_uses_web_search_stream_when_enabled_and_supported(self):
        db = _FakeDb()
        provider = _FakeWebSearchProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="search this", conversation_id=1, history=[], web_search_enabled=True)

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertFalse(provider.chat_stream_called)
        self.assertTrue(provider.web_search_called)
        self.assertTrue(any("web" in chunk for chunk in chunks))

    async def test_chat_send_uses_provider_hosted_search_for_openai_compatible_provider(self):
        db = _FakeDb()
        provider = _OpenAICompatibleProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="search this", conversation_id=1, history=[], web_search_enabled=True)

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertFalse(provider.chat_stream_called)
        self.assertTrue(provider.web_search_called)
        self.assertTrue(any("web" in chunk for chunk in chunks))

    async def test_chat_send_uses_external_search_context_when_hosted_web_search_unsupported(self):
        db = _FakeDb()
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="search this", conversation_id=1, history=[], web_search_enabled=True)

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()) as persist_mock,
            patch("app.routers.chat.search_web", AsyncMock(return_value=[
                type("Result", (), {"title": "Result A", "url": "https://example.com/a", "snippet": "summary"})()
            ])),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(provider.chat_stream_called)
        self.assertNotIn("https://example.com/a", provider.system_prompt)
        self.assertFalse(any("web_search_results" in chunk for chunk in chunks))
        self.assertTrue(any("ok" in chunk for chunk in chunks))
        persist_mock.assert_awaited_once()

    async def test_chat_send_uses_external_search_when_app_search_mode_is_selected(self):
        db = _FakeDb()
        provider = _OpenAICompatibleProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(
            message="search this",
            conversation_id=1,
            history=[],
            web_search_enabled=True,
            web_search_mode="app_search",
        )

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()) as persist_mock,
            patch("app.routers.chat.search_web", AsyncMock(return_value=[
                type("Result", (), {"title": "Result A", "url": "https://example.com/a", "snippet": "summary"})()
            ])),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertFalse(provider.chat_stream_called)
        self.assertTrue(provider.web_search_called)
        self.assertIsNone(provider.system_prompt)
        self.assertFalse(any("web_search_results" in chunk for chunk in chunks))
        self.assertTrue(any("web" in chunk for chunk in chunks))
        persist_mock.assert_awaited_once()

    async def test_chat_send_uses_grok_summary_mode_with_dedicated_provider(self):
        db = _FakeDb()
        main_provider = _FakeProvider()
        search_provider = _SearchSummaryProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(
            message="search this",
            conversation_id=1,
            history=[],
            web_search_enabled=True,
            web_search_mode="grok_summary",
            web_search_provider_name="openai-grok",
        )

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()) as persist_mock,
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch(
                "app.routers.chat.AIProviderFactory.create_provider",
                AsyncMock(side_effect=[main_provider, search_provider]),
            ),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(main_provider.chat_stream_called)
        self.assertFalse(search_provider.web_search_called)
        self.assertNotIn("https://example.com/mythos", main_provider.system_prompt)
        self.assertNotIn("Anthropic", main_provider.system_prompt)
        self.assertFalse(any("web_search_results" in chunk for chunk in chunks))
        self.assertTrue(any("ok" in chunk for chunk in chunks))
        persist_mock.assert_awaited_once()

    async def test_chat_send_falls_back_when_hosted_web_search_raises_unsupported(self):
        db = _FakeDb()
        provider = _UnsupportedHostedWebSearchProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="search this", conversation_id=1, history=[], web_search_enabled=True)

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()) as persist_mock,
            patch("app.routers.chat.search_web", AsyncMock(return_value=[
                type("Result", (), {"title": "Result A", "url": "https://example.com/a", "snippet": "summary"})()
            ])),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(provider.web_search_called)
        self.assertTrue(provider.chat_stream_called)
        self.assertNotIn("https://example.com/a", provider.system_prompt)
        self.assertFalse(any("web_search_results" in chunk for chunk in chunks))
        self.assertTrue(any("ok" in chunk for chunk in chunks))
        self.assertTrue(any("工具不支持" in chunk for chunk in chunks))
        persist_mock.assert_awaited_once()

    async def test_chat_send_returns_user_readable_provider_error(self):
        db = _FakeDb()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="hello", conversation_id=1, history=[])

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()) as persist_mock,
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=_BrokenProvider())),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        payloads = [chunk.removeprefix("data: ").strip() for chunk in chunks if chunk.startswith("data: {")]
        errors = [json.loads(payload)["error"] for payload in payloads if "error" in json.loads(payload)]
        self.assertEqual(
            errors,
            ["AI 回复失败：供应商返回的数据格式不对。请检查 Base URL 是否是 OpenAI 兼容的 /v1 地址，模型是否支持聊天接口。"],
        )
        persist_mock.assert_not_awaited()

    async def test_chat_send_appends_note_context_and_emits_indicators(self):
        db = _FakeDb()
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="梯度下降怎么坚持学", conversation_id=1, history=[])
        hit = type(
            "Hit",
            (),
            {
                "id": 7,
                "title": "梯度下降复盘",
                "excerpt": "坚持不是兴奋时才学习，而是先完成一个最小步骤。",
                "tags": ["机器学习"],
                "score": 4.2,
                "reason": "关键词匹配：梯度下降",
                "updated_at": None,
                "retrieval_mode": "keyword_sql",
            },
        )()

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("base prompt", [], []))),
            patch("app.routers.chat.search_note_context", AsyncMock(return_value=[hit])),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertIn("base prompt", provider.system_prompt)
        self.assertIn("用户相关笔记摘录", provider.system_prompt)
        self.assertIn("梯度下降复盘", provider.system_prompt)
        self.assertTrue(any("note_context_indicators" in chunk for chunk in chunks))
        self.assertTrue(any("梯度下降复盘" in chunk for chunk in chunks))
        note_events = [
            json.loads(chunk.removeprefix("data: ").strip())
            for chunk in chunks
            if "note_context_indicators" in chunk
        ]
        self.assertEqual(note_events[0]["notes"][0]["retrieval_mode"], "keyword_sql")

    async def test_chat_send_sync_appends_note_context(self):
        db = _FakeDb()
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="梯度下降怎么坚持学", conversation_id=1, history=[])
        hit = type(
            "Hit",
            (),
            {
                "id": 7,
                "title": "梯度下降复盘",
                "excerpt": "先完成一个最小步骤。",
                "tags": ["机器学习"],
                "score": 4.2,
                "reason": "关键词匹配：梯度下降",
                "updated_at": None,
                "retrieval_mode": "keyword_sql",
            },
        )()

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("base prompt", [], []))),
            patch("app.routers.chat.search_note_context", AsyncMock(return_value=[hit])),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
        ):
            response = await chat_send_sync(body, db=db, current_user=current_user)

        self.assertEqual(response.reply, "sync ok")
        self.assertIn("用户相关笔记摘录", provider.system_prompt)
        self.assertIn("梯度下降复盘", provider.system_prompt)

    async def test_chat_send_degrades_note_context_without_logging_private_error_details(self):
        db = _FakeDb()
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="private-query", conversation_id=1, history=[])
        private_values = ("private-query", "private-title", "private-excerpt", "private-prompt")
        error = RuntimeError("; ".join(private_values))

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("base prompt", [], []))),
            patch("app.routers.chat.search_note_context", AsyncMock(side_effect=error)),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            self.assertLogs("app.routers.chat", level="WARNING") as logs,
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        output = "\n".join(logs.output)
        self.assertTrue(any("ok" in chunk for chunk in chunks))
        self.assertIn("构建笔记上下文失败", output)
        for value in private_values:
            self.assertNotIn(value, output)

    async def test_chat_send_sync_degrades_note_context_without_logging_private_error_details(self):
        db = _FakeDb()
        provider = _FakeProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="private-query", conversation_id=1, history=[])
        private_values = ("private-query", "private-title", "private-excerpt", "private-prompt")
        error = RuntimeError("; ".join(private_values))

        with (
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("base prompt", [], []))),
            patch("app.routers.chat.search_note_context", AsyncMock(side_effect=error)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            self.assertLogs("app.routers.chat", level="WARNING") as logs,
        ):
            response = await chat_send_sync(body, db=db, current_user=current_user)

        output = "\n".join(logs.output)
        self.assertEqual(response.reply, "sync ok")
        self.assertIn("构建同步对话笔记上下文失败", output)
        for value in private_values:
            self.assertNotIn(value, output)

    async def test_chat_send_web_search_false_disables_search_tools_even_when_user_setting_enabled(self):
        from app.ai.codecs import ChatCompletionsCodec
        from app.ai.protocols import CHAT_COMPLETIONS

        class _ToolProvider(_FakeProvider):
            codec = ChatCompletionsCodec()
            api_protocol = CHAT_COMPLETIONS
            base_url = "https://api.openai.com/v1"
            model = "gpt-4o"

            def supports_tool_calling(self):
                return True

        captured = {}

        async def fake_run_turn(**kwargs):
            captured["enabled_tools"] = dict(kwargs["enabled_tools"])
            yield "ok"

        db = _FakeDb()
        provider = _ToolProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="hello", conversation_id=1, history=[], web_search_enabled=False)

        with (
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": True})),
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.ai.turn_runtime.run_turn", side_effect=fake_run_turn),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(any("ok" in chunk for chunk in chunks))
        self.assertIn("enabled_tools", captured)
        self.assertNotIn("web_search", captured["enabled_tools"])
        self.assertNotIn("fetch_url", captured["enabled_tools"])

    async def test_chat_send_web_search_none_inherits_user_setting(self):
        from app.ai.codecs import ChatCompletionsCodec
        from app.ai.protocols import CHAT_COMPLETIONS

        class _ToolProvider(_FakeProvider):
            codec = ChatCompletionsCodec()
            api_protocol = CHAT_COMPLETIONS
            base_url = "https://api.openai.com/v1"
            model = "gpt-4o"

            def supports_tool_calling(self):
                return True

        captured = {}

        async def fake_run_turn(**kwargs):
            captured["enabled_tools"] = dict(kwargs["enabled_tools"])
            yield "ok"

        db = _FakeDb()
        provider = _ToolProvider()
        current_user = User(id=1, username="u", email="u@example.com", hashed_password="x")
        body = ChatRequest(message="hello", conversation_id=1, history=[])
        self.assertIsNone(body.web_search_enabled)

        with (
            patch("app.routers.chat.get_search_settings_dict", AsyncMock(return_value={"coach_web_search_enabled": True})),
            patch("app.routers.chat._resolve_materials_and_build_prompt", AsyncMock(return_value=("", [], []))),
            patch("app.services.memory_service.get_relevant_memories", AsyncMock(side_effect=AssertionError("duplicate recall"))),
            patch("app.routers.chat._persist_streamed_chat_turn", AsyncMock()),
            patch("app.routers.chat.detect_progress_feedback", AsyncMock(return_value=None)),
            patch("app.routers.chat.AIProviderFactory.create_provider", AsyncMock(return_value=provider)),
            patch("app.ai.turn_runtime.run_turn", side_effect=fake_run_turn),
        ):
            response = await chat_send(body, db=db, current_user=current_user)
            chunks = [chunk async for chunk in response.body_iterator]

        self.assertTrue(any("ok" in chunk for chunk in chunks))
        self.assertIn("enabled_tools", captured)
        self.assertIn("web_search", captured["enabled_tools"])
        self.assertIn("fetch_url", captured["enabled_tools"])


if __name__ == "__main__":
    unittest.main()
