import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.ai.factory import AIProviderFactory
from app.ai.protocol_adapters import (
    ChatCompletionsAdapter,
    GeminiGenerateContentAdapter,
    MessagesAdapter,
    ResponsesAdapter,
)
from app.ai.protocols import (
    CHAT_COMPLETIONS,
    GEMINI_GENERATE_CONTENT,
    MESSAGES,
    RESPONSES,
)


class ProviderProtocolAdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_factory_selects_adapter_by_protocol_not_provider_name(self):
        common = dict(
            provider_name="anything",
            api_key="test",
            model="model-a",
            base_url="https://proxy.example/v1",
        )
        chat = AIProviderFactory.create_provider_from_settings(
            **common, api_protocol=CHAT_COMPLETIONS
        )
        responses = AIProviderFactory.create_provider_from_settings(
            **common, api_protocol=RESPONSES
        )
        messages = AIProviderFactory.create_provider_from_settings(
            **common, api_protocol=MESSAGES
        )

        self.assertIsInstance(chat, ChatCompletionsAdapter)
        self.assertIsInstance(responses, ResponsesAdapter)
        self.assertIsInstance(messages, MessagesAdapter)
        self.assertEqual(chat.api_protocol, CHAT_COMPLETIONS)
        self.assertEqual(responses.api_protocol, RESPONSES)
        self.assertEqual(messages.api_protocol, MESSAGES)
        from app.ai.codecs import ChatCompletionsCodec, ResponsesCodec, MessagesCodec
        self.assertIsInstance(chat.codec, ChatCompletionsCodec)
        self.assertIsInstance(responses.codec, ResponsesCodec)
        self.assertIsInstance(messages.codec, MessagesCodec)

    def test_gemini_protocol_selects_gemini_adapter(self):
        provider = AIProviderFactory.create_provider_from_settings(
            provider_name="custom-gemini",
            api_key="test",
            model="gemini-test",
            api_protocol=GEMINI_GENERATE_CONTENT,
        )
        self.assertIsInstance(provider, GeminiGenerateContentAdapter)
        self.assertEqual(provider.api_protocol, GEMINI_GENERATE_CONTENT)

    async def test_gemini_catalog_and_generation_use_the_same_custom_endpoint(self):
        from app.routers.ai_settings import _fetch_model_catalog

        requests = []
        def respond(request):
            requests.append((request.method, str(request.url), request.headers.get("x-goog-api-key")))
            if request.method == "GET":
                return httpx.Response(200, json={"models": [{"name": "models/gemini-test"}]})
            return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]})

        base = "https://relay.example/google/v1beta/models"
        with patch("app.routers.ai_settings.create_ai_http_client", return_value=httpx.AsyncClient(transport=httpx.MockTransport(respond))), \
             patch("app.ai.gemini_provider.create_ai_http_transport", return_value=httpx.MockTransport(respond)):
            models = await _fetch_model_catalog(GEMINI_GENERATE_CONTENT, "fixture", base)
            provider = AIProviderFactory.create_provider_from_settings(
                provider_name="relay", api_key="fixture", model=models[0],
                base_url=base, api_protocol=GEMINI_GENERATE_CONTENT,
            )
            try:
                assert await provider.chat([{"role": "user", "content": "hi"}]) == "ok"
            finally:
                await provider.close_extraction()
        assert requests == [("GET", base, "fixture"), ("POST", base + "/gemini-test:generateContent", "fixture")]

    async def test_responses_adapter_uses_responses_for_plain_chat(self):
        provider = AIProviderFactory.create_provider_from_settings(
            provider_name="openai-responses",
            api_key="test",
            model="gpt-test",
            base_url="https://api.openai.com/v1",
            api_protocol=RESPONSES,
        )
        response = SimpleNamespace(
            output_text="ok",
            usage=SimpleNamespace(input_tokens=3, output_tokens=1, total_tokens=4),
        )
        provider.client.responses.create = AsyncMock(return_value=response)

        text = await provider.chat(
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.0,
        )

        self.assertEqual(text, "ok")
        provider.client.responses.create.assert_awaited_once()
        self.assertEqual(provider.client.responses.create.await_args.kwargs["model"], "gpt-test")

    def test_messages_adapter_drops_failed_replies_and_leading_assistant_turns(self):
        provider = AIProviderFactory.create_provider_from_settings(
            provider_name="claude",
            api_key="test",
            model="claude-sonnet-4",
            base_url="https://api.anthropic.com",
            api_protocol=MESSAGES,
        )

        converted = provider._convert_messages([
            {"role": "assistant", "content": "orphaned answer"},
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "retry"},
            {"role": "assistant", "content": "   "},
            {"role": "user", "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ]},
        ])

        # Anthropic rejects empty content and a conversation opening with assistant.
        self.assertEqual([message["role"] for message in converted], ["user", "user", "user"])
        self.assertEqual(converted[0]["content"], "first question")
        self.assertEqual(converted[2]["content"][1]["type"], "image")

    def test_capabilities_are_adapter_specific(self):
        chat = AIProviderFactory.create_provider_from_settings(
            provider_name="relay",
            api_key="test",
            model="model-a",
            base_url="https://relay.example/v1",
            api_protocol=CHAT_COMPLETIONS,
        )
        responses = AIProviderFactory.create_provider_from_settings(
            provider_name="relay",
            api_key="test",
            model="model-a",
            base_url="https://relay.example/v1",
            api_protocol=RESPONSES,
        )
        messages = AIProviderFactory.create_provider_from_settings(
            provider_name="relay",
            api_key="test",
            model="claude-test",
            base_url="https://relay.example",
            api_protocol=MESSAGES,
        )

        self.assertTrue(chat.capabilities()["tool_calling"])
        self.assertFalse(chat.capabilities()["native_web_search"])
        self.assertTrue(responses.capabilities()["tool_calling"])
        self.assertTrue(responses.capabilities()["native_web_search"])
        self.assertTrue(messages.capabilities()["tool_calling"])


if __name__ == "__main__":
    unittest.main()
