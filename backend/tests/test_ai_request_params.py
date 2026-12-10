"""F1-F4 request compatibility, retries, errors and response-limit regression tests."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.ai.base import AIProvider
from app.ai.claude_provider import ClaudeProvider
from app.ai.gemini_provider import GeminiProvider
from app.ai.factory import AIProviderFactory
from app.ai.openai_provider import OpenAIProvider
from app.ai.protocol_adapters import ChatCompletionsAdapter, ResponsesAdapter
from app.ai.protocols import CHAT_COMPLETIONS, RESPONSES, MESSAGES, GEMINI_GENERATE_CONTENT
from app.ai.request_params import (
    _UNSUPPORTED, default_output_tokens, is_thinking_model, omit_sampling_parameters,
    request_parameters, request_with_parameter_retry, stream_with_parameter_retry,
)
from app.routers.ai_settings import (
    DEFAULT_PROVIDERS, ProviderProbeRequest, probe_provider_connection,
)
from app.utils.ai_errors import format_ai_provider_error


def _ok_chat(text="ok", reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=reason)],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _error(message, status=400):
    request = httpx.Request("POST", "https://relay.example/v1/chat/completions")
    response = httpx.Response(status, json={"error": {"message": message}}, request=request)
    return httpx.HTTPStatusError("upstream request failed", request=request, response=response)


class RequestParameterRulesTests(unittest.TestCase):
    def setUp(self):
        _UNSUPPORTED.clear()

    def test_reasoning_effort_openai_protocol_mapping(self):
        for protocol, field in [(CHAT_COMPLETIONS, "reasoning_effort"), (RESPONSES, "reasoning")]:
            for level in ("low", "medium", "high", "xhigh", "max"):
                expected = "high" if level in ("xhigh", "max") else level
                params = request_parameters(protocol, "gpt-5", .7, 32000, reasoning_effort=level)
                self.assertEqual(params[field], expected if protocol == CHAT_COMPLETIONS else {"effort": expected})
            self.assertNotIn(field, request_parameters(protocol, "gpt-5", .7, 32000))

    def test_deepseek_flash_and_v4_classified_as_thinking_models(self):
        for model in ("deepseek-flash", "deepseek-v4.1-flash", "deepseek-v4-pro", "deepseek-reasoner"):
            self.assertTrue(is_thinking_model(model), model)
            self.assertEqual(default_output_tokens(model, None), 16000, model)
        self.assertFalse(is_thinking_model("deepseek-chat"))
        self.assertEqual(default_output_tokens("deepseek-chat", None), 4096)
        self.assertEqual(
            request_parameters(CHAT_COMPLETIONS, "deepseek-flash", 0.0, 16000, reasoning_effort="low")["reasoning_effort"],
            "low",
        )
        self.assertEqual(
            request_parameters(RESPONSES, "deepseek-v4.1-flash", 0.0, 16000, reasoning_effort="low")["reasoning"],
            {"effort": "low"},
        )

    def test_reasoning_effort_ignores_ordinary_models_and_validates(self):
        for protocol, model in [
            (CHAT_COMPLETIONS, "gpt-4o"), (RESPONSES, "gpt-4.1"),
            (MESSAGES, "claude-3-5-sonnet"), (GEMINI_GENERATE_CONTENT, "gemini-1.5-flash"),
        ]:
            baseline = request_parameters(protocol, model, .7, 4096)
            self.assertEqual(request_parameters(protocol, model, .7, 4096, reasoning_effort="max"), baseline)
            self.assertEqual(request_parameters(protocol, model, .7, 4096, reasoning_effort=None), baseline)
        with self.assertRaises(ValueError):
            request_parameters(CHAT_COMPLETIONS, "gpt-5", .7, 4096, reasoning_effort="invalid")

    def test_reasoning_effort_messages_budgets_and_sampling(self):
        for model in ("claude-3-7-sonnet-20250219", "claude-sonnet-4-20250514", "claude-opus-4.6", "claude-opus-5"):
            for level, budget in zip(("low", "medium", "high", "xhigh", "max"), (2048, 6144, 12288, 18432, 24576)):
                params = request_parameters(MESSAGES, model, .7, 32000,
                                            extra={"top_p": .5, "top_k": 40},
                                            reasoning_effort=level)
                self.assertEqual(params["thinking"], {"type": "enabled", "budget_tokens": budget})
                self.assertLess(budget, params["max_tokens"])
                for key in ("temperature", "top_p", "top_k"):
                    self.assertNotIn(key, params)
        for level in ("xhigh", "max"):
            for ceiling in (1, 1024, 2047, 2048, 4096):
                params = request_parameters(MESSAGES, "claude-sonnet-4", .7, ceiling, reasoning_effort=level)
                self.assertEqual(params["max_tokens"], ceiling)
                if ceiling < 2048:
                    self.assertNotIn("thinking", params)
                else:
                    self.assertGreaterEqual(params["thinking"]["budget_tokens"], 1024)
                    self.assertLess(params["thinking"]["budget_tokens"], ceiling)

    def test_reasoning_effort_gemini_uses_sdk_thinking_config(self):
        for model in ("gemini-2.5-pro", "gemini-3-pro"):
            for level, budget in zip(("low", "medium", "high", "xhigh", "max"), (1024, 4096, 8192, 12288, 16384)):
                params = request_parameters(GEMINI_GENERATE_CONTENT, model, .7, 32000, reasoning_effort=level)
                self.assertEqual(params["thinking_config"], {"thinking_budget": budget})
                provider = GeminiProvider(api_key="test", model=model)
                config = provider._chat_config(None, .7, params)
                self.assertEqual(config.thinking_config.thinking_budget, budget)

    def test_new_models_and_proxy_names_omit_temperature(self):
        names = [
            "claude-opus-4.7", "claude-opus-4.8", "claude-opus-5", "claude-opus-5.5",
            "claude-sonnet-5", "anthropic/claude-opus-4-7",
            "vendor/claude-sonnet-5.1[1m]", "claude-fable-5",
            "claude-fable-5.1", "claude-mythos-5", "openai/o1",
            "o3-mini", "openai/o4-mini", "gpt-5", "gpt-5-chat",
            "gpt-5.1-codex", "router/gpt-5.2-codex[1m]",
            "gemini-3-pro", "models/gemini-3.8-flash", "gemini-4-flash",
        ]
        for model in names:
            with self.subTest(model=model):
                self.assertTrue(omit_sampling_parameters(model), model)
                self.assertNotIn("temperature", request_parameters(CHAT_COMPLETIONS, model, .2, 5000))

    def test_legacy_models_are_not_misclassified(self):
        names = [
            "claude-opus-4-6-thinking", "claude-sonnet-4.6", "claude-haiku-4-5",
            "claude-opus-4-20250514", "claude-3-5-sonnet-20241022",
            "claude-3-opus-20240229", "claude-sonnet-4-20250514",
            "gpt-4o", "gpt-4.1", "gpt-4o-mini",
            "deepseek-chat", "deepseek-reasoner", "qwen3-max", "gemini-2.5-flash",
            "gpt-4o-custom", "legacy-40-mini",
        ]
        for model in names:
            with self.subTest(model=model):
                self.assertFalse(omit_sampling_parameters(model), model)
                self.assertEqual(request_parameters(CHAT_COMPLETIONS, model, .2, 4000)["temperature"], .2)
                self.assertEqual(default_output_tokens(model, None),
                                 16000 if is_thinking_model(model) else 4096)

    def test_protocol_specific_output_names_and_sampling(self):
        for protocol, model, output_field in [
            (CHAT_COMPLETIONS, "gpt-5", "max_completion_tokens"),
            (CHAT_COMPLETIONS, "openai/o4-mini", "max_completion_tokens"),
            (CHAT_COMPLETIONS, "gpt-4o", "max_tokens"),
            (CHAT_COMPLETIONS, "deepseek-chat", "max_tokens"),
            (RESPONSES, "gpt-5", "max_output_tokens"),
            (MESSAGES, "claude-opus-5", "max_tokens"),
            (GEMINI_GENERATE_CONTENT, "gemini-3.1-pro", "max_output_tokens"),
        ]:
            with self.subTest(protocol=protocol, model=model):
                params = request_parameters(protocol, model, .2, 12000)
                self.assertEqual(params[output_field], 12000)
                self.assertEqual(sum(key.startswith("max_") for key in params), 1)
        self.assertEqual(
            request_parameters(MESSAGES, "claude-opus-5", .2, 100,
                               extra={"top_p": .5, "top_k": 30, "tool_choice": "auto"}),
            {"max_tokens": 100, "tool_choice": "auto"},
        )

    def test_output_defaults_and_new_account_model_seeds(self):
        self.assertEqual(default_output_tokens("claude-opus-5", None), 16000)
        self.assertEqual(default_output_tokens("gpt-5.1", None), 16000)
        self.assertEqual(default_output_tokens("deepseek-reasoner", None), 16000)
        self.assertEqual(default_output_tokens("gpt-4o", None), 4096)
        self.assertEqual(default_output_tokens("claude-opus-5", 700), 700)
        self.assertEqual([row["model"] for row in DEFAULT_PROVIDERS], [""] * 5)
        with self.assertRaisesRegex(ValueError, "请先在 AI 设置中选择模型"):
            AIProviderFactory.create_provider_from_settings("openai", "test", "")


class ProviderWireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _UNSUPPORTED.clear()
        self.messages = [{"role": "user", "content": "hi"}]

    async def test_chat_completions_models_send_their_actual_kwargs(self):
        for model, omit, field in [
            ("gpt-5", True, "max_completion_tokens"),
            ("openai/o4-mini", True, "max_completion_tokens"),
            ("gpt-4o", False, "max_tokens"),
            ("deepseek-chat", False, "max_tokens"),
        ]:
            with self.subTest(model=model):
                provider = ChatCompletionsAdapter(api_key="test", model=model,
                                                   base_url="https://relay.example/v1")
                mocked = AsyncMock(return_value=_ok_chat())
                provider.client.chat.completions.create = mocked
                self.assertEqual(await provider.chat(self.messages, temperature=.3), "ok")
                kwargs = mocked.await_args.kwargs
                self.assertEqual("temperature" not in kwargs, omit)
                self.assertEqual(kwargs[field], provider.max_output_tokens)
                self.assertEqual(provider.max_output_tokens, 16000 if omit else 4096)

    async def test_responses_request_actual_kwargs(self):
        provider = ResponsesAdapter(api_key="test", model="gpt-5",
                                    base_url="https://relay.example/v1")
        mocked = AsyncMock(return_value=SimpleNamespace(output_text="ok", status="completed",
                                                          usage=SimpleNamespace()))
        provider.client.responses.create = mocked
        self.assertEqual(await provider.chat(self.messages, temperature=.3), "ok")
        kwargs = mocked.await_args.kwargs
        self.assertNotIn("temperature", kwargs)
        self.assertEqual(kwargs["max_output_tokens"], 16000)

    async def test_claude_wire_bodies_use_model_rules(self):
        for model, has_temperature in [
            ("claude-opus-5", False), ("claude-sonnet-5", False),
            ("claude-haiku-4-5", True),
        ]:
            with self.subTest(model=model):
                captured = []
                def handler(request):
                    captured.append(json.loads(request.content))
                    return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}],
                                                     "stop_reason": "end_turn"})
                transport = httpx.MockTransport(handler)
                provider = ClaudeProvider(api_key="test", model=model)
                provider._http_client = lambda: httpx.AsyncClient(transport=transport)
                self.assertEqual(await provider.chat(self.messages, temperature=.1), "ok")
                self.assertEqual("temperature" in captured[0], has_temperature)
                self.assertEqual(captured[0]["max_tokens"], provider.max_output_tokens)

    async def test_gemini_generate_content_model_configs(self):
        for model, has_temperature in [("gemini-3-pro", False), ("gemini-2.5-flash", True)]:
            with self.subTest(model=model):
                provider = GeminiProvider(api_key="test", model=model)
                mocked = AsyncMock(return_value=SimpleNamespace(text="ok", candidates=[], usage_metadata=None))
                provider.client.aio.models.generate_content = mocked
                self.assertEqual(await provider.chat(self.messages, temperature=.2), "ok")
                config = mocked.await_args.kwargs["config"]
                self.assertEqual(config.temperature is not None, has_temperature)
                self.assertEqual(config.max_output_tokens, provider.max_output_tokens)

    async def test_retries_unsupported_temperature_once_and_learns(self):
        provider = OpenAIProvider(api_key="test", model="relay-custom-v9",
                                  base_url="https://relay.example/v1/retry")
        mock = AsyncMock(side_effect=[_error("Unsupported parameter: 'temperature'"),
                                      _ok_chat(), _ok_chat()])
        provider.client.chat.completions.create = mock
        self.assertEqual(await provider.chat(self.messages, temperature=.3), "ok")
        self.assertEqual(mock.await_count, 2)
        self.assertIn("temperature", mock.await_args_list[0].kwargs)
        self.assertNotIn("temperature", mock.await_args_list[1].kwargs)
        self.assertEqual(await provider.chat(self.messages, temperature=.4), "ok")
        self.assertEqual(mock.await_count, 3)
        self.assertNotIn("temperature", mock.await_args_list[2].kwargs)

    async def test_reasoning_fields_400_drop_once_and_cache(self):
        for protocol, model, field in [
            (CHAT_COMPLETIONS, "gpt-5", "reasoning_effort"),
            (RESPONSES, "gpt-5", "reasoning"),
            (MESSAGES, "claude-sonnet-4", "thinking"),
            (GEMINI_GENERATE_CONTENT, "gemini-2.5-pro", "thinking_config"),
        ]:
            _UNSUPPORTED.clear()
            calls = []
            async def send(params):
                calls.append(dict(params))
                if len(calls) == 1:
                    raise _error(f"Unsupported parameter: {field}")
                return "ok"
            result = await request_with_parameter_retry(
                protocol, model, "https://relay.example/effort", .7, 32000, send, reasoning_effort="max")
            self.assertEqual(result, "ok")
            self.assertIn(field, calls[0])
            self.assertNotIn(field, calls[1])
            self.assertNotIn(field, request_parameters(
                protocol, model, .7, 32000, base_url="https://relay.example/effort", reasoning_effort="high"))

    async def test_reasoning_stream_drops_before_events_but_not_after(self):
        for late in (False, True):
            _UNSUPPORTED.clear()
            calls = []
            async def events(params):
                calls.append(dict(params))
                if late:
                    yield "first"
                if len(calls) == 1:
                    raise _error("Unsupported parameter: reasoning_effort")
                yield "ok"
            stream = stream_with_parameter_retry(
                CHAT_COMPLETIONS, "gpt-5", "", .7, 4096, events, reasoning_effort="high")
            if late:
                with self.assertRaises(httpx.HTTPStatusError):
                    _ = [chunk async for chunk in stream]
                self.assertEqual(len(calls), 1)
            else:
                self.assertEqual([chunk async for chunk in stream], ["ok"])
                self.assertEqual(len(calls), 2)
                self.assertNotIn("reasoning_effort", calls[1])

    async def test_gemini_sdk_400_unknown_thinking_config_can_drop(self):
        from google.genai.errors import ClientError
        calls = []
        async def events(params):
            calls.append(dict(params))
            if len(calls) == 1:
                raise ClientError(400, {"error": {"message": 'Unknown name "thinkingConfig"'}})
            yield "ok"
        chunks = [chunk async for chunk in stream_with_parameter_retry(
            GEMINI_GENERATE_CONTENT, "gemini-2.5-pro", "", .7, 8192, events,
            reasoning_effort="medium")]
        self.assertEqual(chunks, ["ok"])
        self.assertNotIn("thinking_config", calls[1])

    async def test_claude_thinking_budget_respects_learned_output_ceiling(self):
        calls = []
        async def send(params):
            calls.append(params)
            if len(calls) == 1:
                raise _error("max_tokens limit 4096")
            return "ok"
        self.assertEqual(await request_with_parameter_retry(
            MESSAGES, "claude-sonnet-4", "", .7, 32000, send,
            reasoning_effort="max"), "ok")
        self.assertEqual(calls[0]["thinking"]["budget_tokens"], 24576)
        self.assertEqual(calls[1]["max_tokens"], 4096)
        self.assertEqual(calls[1]["thinking"]["budget_tokens"], 3072)

    async def test_retries_max_tokens_as_max_completion_tokens(self):
        calls = []
        async def send(params):
            calls.append(params.copy())
            if len(calls) == 1:
                raise _error("Unsupported parameter: max_tokens")
            return "ok"
        self.assertEqual(await request_with_parameter_retry(
            CHAT_COMPLETIONS, "relay-special", "https://relay.example/token",
            .2, 100, send,
        ), "ok")
        self.assertIn("max_tokens", calls[0])
        self.assertEqual(calls[1]["max_completion_tokens"], 100)
        self.assertNotIn("max_tokens", calls[1])
        remembered = request_parameters(
            CHAT_COMPLETIONS, "relay-special", .2, 101, base_url="https://relay.example/token",
        )
        self.assertEqual(remembered["max_completion_tokens"], 101)

    async def test_stream_retry_before_content_never_duplicate_output(self):
        calls = []
        async def initial_error(params):
            calls.append(dict(params))
            if len(calls) == 1:
                raise _error("Unsupported parameter: 'temperature'")
            yield "visible"
        chunks = [event async for event in stream_with_parameter_retry(
            CHAT_COMPLETIONS, "relay-stream", "https://relay.example/stream",
            .2, 100, initial_error,
        )]
        self.assertEqual(chunks, ["visible"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("temperature", calls[1])

        count = []
        async def late_error(params):
            count.append(dict(params))
            yield "already sent"
            raise _error("Unsupported parameter: 'temperature'")
        streamed = []
        with self.assertRaises(httpx.HTTPStatusError):
            async for text in stream_with_parameter_retry(
                CHAT_COMPLETIONS, "relay-late", "https://relay.example/late",
                .2, 100, late_error,
            ):
                streamed.append(text)
        self.assertEqual(streamed, ["already sent"])
        self.assertEqual(len(count), 1)


    async def test_claude_stream_400_reads_body_and_returns_safe_summary(self):
        def handler(request):
            return httpx.Response(400, json={"error": {"message": "model name is invalid"}})
        provider = ClaudeProvider(api_key="test", model="claude-opus-5")
        provider._http_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with self.assertRaises(httpx.HTTPStatusError) as context:
            async for _ in provider.chat_stream(self.messages):
                self.fail("No content should have been yielded")
        self.assertTrue(context.exception.response.is_stream_consumed)
        self.assertEqual(context.exception.response.json(), {"error": {"message": "model name is invalid"}})
        self.assertEqual(format_ai_provider_error(context.exception), "AI 服务请求失败。请检查供应商配置后重试。")

    async def test_unread_httpx_error_response_can_be_safely_formatted(self):
        request = httpx.Request("POST", "https://relay.example/v1/messages")
        response = httpx.Response(
            400, request=request,
            stream=httpx.ByteStream(b'{"error": {"message": "Bad model"}}'),
        )
        exc = httpx.HTTPStatusError("400 from upstream", request=request, response=response)
        self.assertTrue(format_ai_provider_error(exc))

    async def test_claude_stream_truncation_end_reason(self):
        data = [
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hello"}},
            {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}},
        ]
        def handler(_request):
            body = "".join("data: " + json.dumps(event) + "\n\n" for event in data)
            return httpx.Response(200, content=body)
        provider = ClaudeProvider(api_key="test", model="claude-opus-5")
        provider._http_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.assertEqual([chunk async for chunk in provider.chat_stream(self.messages)], ["hello"])
        self.assertTrue(provider.last_response_truncated)

    async def test_openai_chat_and_responses_detect_truncation(self):
        chat = ChatCompletionsAdapter(api_key="test", model="gpt-5",
                                      base_url="https://relay.example/v1")
        chat.client.chat.completions.create = AsyncMock(return_value=_ok_chat("part", "length"))
        self.assertEqual(await chat.chat(self.messages), "part")
        self.assertTrue(chat.last_response_truncated)
        responses = ResponsesAdapter(api_key="test", model="gpt-5",
                                     base_url="https://relay.example/v1")
        responses.client.responses.create = AsyncMock(return_value=SimpleNamespace(
            output_text="partial", status="incomplete",
            incomplete_details=SimpleNamespace(reason="max_output_tokens"), usage=SimpleNamespace(),
        ))
        self.assertEqual(await responses.chat(self.messages), "partial")
        self.assertTrue(responses.last_response_truncated)

    async def test_responses_chat_stream_resets_last_response_truncated(self):
        responses = ResponsesAdapter(api_key="test", model="gpt-5",
                                     base_url="https://relay.example/v1")

        class _FakeStream:
            def __init__(self, events):
                self._events = list(events)

            def __aiter__(self):
                return self

            async def __anext__(self):
                if not self._events:
                    raise StopAsyncIteration
                return self._events.pop(0)

            async def close(self):
                pass

        incomplete_events = [
            SimpleNamespace(type="response.output_text.delta", delta="half"),
            SimpleNamespace(
                type="response.incomplete",
                response=SimpleNamespace(
                    status="incomplete",
                    incomplete_details=SimpleNamespace(reason="max_output_tokens"),
                ),
            ),
        ]
        complete_events = [
            SimpleNamespace(type="response.output_text.delta", delta="full answer"),
            SimpleNamespace(type="response.completed", response=SimpleNamespace(status="completed")),
        ]
        responses.client.responses.create = AsyncMock(
            side_effect=[_FakeStream(incomplete_events), _FakeStream(complete_events)]
        )

        first = [chunk async for chunk in responses.chat_stream(self.messages)]
        self.assertEqual("".join(first), "half")
        self.assertTrue(responses.last_response_truncated)

        second = [chunk async for chunk in responses.chat_stream(self.messages)]
        self.assertEqual("".join(second), "full answer")
        self.assertFalse(responses.last_response_truncated)

    async def test_connection_probe_for_claude_opus_5_and_gpt_5(self):
        claude = ClaudeProvider(api_key="test", model="claude-opus-5")
        def handler(request):
            body = json.loads(request.content)
            self.assertNotIn("temperature", body)
            return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})
        claude._http_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))

        gpt = ChatCompletionsAdapter(api_key="test", model="gpt-5",
                                     base_url="https://relay.example/v1")
        async def fake_chat(**kwargs):
            self.assertNotIn("temperature", kwargs)
            self.assertEqual(kwargs["max_completion_tokens"], 16000)
            return _ok_chat()
        gpt.client.chat.completions.create = AsyncMock(side_effect=fake_chat)

        for protocol, model, provider in [
            (MESSAGES, "claude-opus-5", claude),
            (CHAT_COMPLETIONS, "gpt-5", gpt),
        ]:
            with self.subTest(model=model):
                with patch("app.routers.ai_settings.validate_ai_provider_url",
                           new=AsyncMock(return_value="https://relay.example/v1")):
                    with patch.object(AIProviderFactory, "create_provider_from_settings",
                                      return_value=provider):
                        result = await probe_provider_connection(
                            ProviderProbeRequest(
                                api_protocol=protocol, api_key="test", model=model,
                                base_url="https://relay.example/v1",
                            ),
                            current_user=SimpleNamespace(),
                        )
                self.assertTrue(result.success, result.message)

    async def test_test_connection_missing_model_returns_clear_message(self):
        result = await probe_provider_connection(
            ProviderProbeRequest(
                api_protocol=CHAT_COMPLETIONS, api_key="test", model="",
                base_url="https://relay.example/v1",
            ), current_user=SimpleNamespace(),
        )
        self.assertFalse(result.success)
        self.assertIn("请先在 AI 设置中选择模型", result.message)


if __name__ == "__main__":
    unittest.main()
