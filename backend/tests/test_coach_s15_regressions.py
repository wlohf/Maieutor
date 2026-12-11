"""§15 focused regression assertions beyond the real-SDK HTTP acceptance."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.ai.model_capability_store import classify_capability_error
from app.ai.model_catalog import lookup_model
from app.ai.model_profile import resolve_profile
from app.ai.turn_runtime import _digest_result, compact_plain_history_with_ai
from app.utils.outbound_url import validate_public_web_url
from app.services.tool_registry import COACH_READ_TOOLS


def upstream_error(message: str, code: int = 400):
    request = httpx.Request('POST', 'https://vendor.example/v1/chat/completions')
    response = httpx.Response(code, json={'error': {'message': message}}, request=request)
    return httpx.HTTPStatusError(message, request=request, response=response)


@pytest.mark.parametrize('message, expected', [
    ('Invalid max_tokens value, the valid range of max_tokens is [1, 8192]',
     {'max_output': 8192}),
    ('max_tokens is too large: 128000. This model supports at most 16384 completion tokens, whereas you provided 128000.',
     {'max_output': 16384}),
    ('max_tokens: 128000 > 64000, which is the maximum allowed number of output tokens',
     {'max_output': 64000}),
    ('This model\'s maximum context length is 128000 tokens. However, you requested 180000 tokens',
     {'context_window': 128000}),
])
def test_upstream_400_limit_classifier(message, expected):
    assert classify_capability_error(upstream_error(message)) == expected
    assert classify_capability_error(upstream_error(message, 429)) == {}


def test_unknown_limit_never_inferred_from_requested_number():
    assert classify_capability_error(upstream_error('max_tokens 128000 is invalid')) == {}


@pytest.mark.parametrize('model,expected_context,expected_max', [
    ('deepseek-chat', 131_072, 8192), ('deepseek-v4.1-flash', 1_048_576, 393_216),
    ('gpt-4o-2024-08-06', 500_000, 128_000), ('gpt-4.1-mini', 500_000, 128_000),
    ('gpt-5', 500_000, 128_000), ('claude-sonnet-4-20250514', 200_000, 64000),
    ('claude-sonnet-4-5-20250929', 200_000, 64000),
    ('gemini-2.5-pro', 1_048_576, 65536), ('gemini-3.5-flash', 1_048_576, 65536),
    ('qwen-max', 128_000, 8192), ('qwen4-max', 1_000_000, 131_072),
    ('kimi-k2', 131_072, 32_768), ('kimi-k3', 1_000_000, 128_000),
    ('glm-4.5', 131_072, 98_304), ('glm-5.2', 1_048_576, 131_072),
    ('grok-4', 256_000, 65_536), ('grok-4.7', 500_000, 128_000),
])
def test_common_model_catalog_reserves_realistic_output_limits(model, expected_context, expected_max):
    entry = lookup_model(model)
    assert entry is not None
    assert entry.context_window == expected_context
    assert entry.max_output == expected_max


def test_source_digest_contains_facts_without_repeating_internal_function_name():
    digest = _digest_result('search_wrong_questions', {'results': [
        {'id': 12, 'question': '定积分换元忘记改上下限', 'knowledge_point': '定积分'},
        {'id': 13, 'question': '连续性定义没记牢'},
    ]})
    assert '错题 2 条' in digest
    assert '#12 定积分换元' in digest
    assert '#13 连续性' in digest
    assert 'search_wrong_questions' not in digest
    assert _digest_result('search_wrong_questions', {'results': []}).startswith('错题 0 条')


@pytest.mark.asyncio
async def test_compact_plain_history_separates_speakers_with_newlines():
    seen = []
    class Provider:
        max_output_tokens = 5000
        model_profile = resolve_profile('', 'local-test', user={'context_window': 4000})
        async def chat(self, messages, system_prompt, temperature):
            seen.append(messages[0]['content'])
            return 'Earlier steps and original facts'
    history = [
        {'role': 'user', 'content': 'first question'},
        {'role': 'assistant', 'content': 'first answer'},
        {'role': 'user', 'content': 'second question'},
        {'role': 'assistant', 'content': 'second answer'},
        {'role': 'user', 'content': 'latest question'},
    ]
    updated, count = await compact_plain_history_with_ai(
        Provider(), history, 'chat_completions', 2500)
    assert count >= 1
    assert 'user: first question\n#1 assistant: first answer' in seen[0]
    assert updated[-1] == history[-1]


def test_web_fragments_are_dropped_not_rejected():
    url = validate_public_web_url('https://example.com/public/reference#chapter-two')
    assert url == 'https://example.com/public/reference'
    for invalid in ('http://localhost/#x', 'http://127.0.0.1/private#section'):
        with pytest.raises(ValueError):
            validate_public_web_url(invalid)


def test_remember_has_closed_contract_and_is_not_a_general_write_tool():
    spec = COACH_READ_TOOLS['remember']
    assert spec.kind == 'memory_direct'
    assert spec.risk_level == 'bounded_write'
    assert spec.arguments.model_json_schema()['additionalProperties'] is False
    with pytest.raises(Exception):
        spec.validate({'key': 'a', 'value': 'b', 'user_id': 12}, user_id=2)
