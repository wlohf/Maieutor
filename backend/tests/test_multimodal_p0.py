"""Multimodal wire conversion must never stringify image payloads."""
import copy

import pytest

from app.ai.codecs.chat_completions import ChatCompletionsCodec
from app.ai.codecs.messages import MessagesCodec
from app.ai.codecs.responses import ResponsesCodec
from app.ai.gemini_provider import GeminiProvider
from app.ai.model_profile import resolve_profile
from app.ai.openai_provider import OpenAIProvider


def messages():
    return [{'role': 'user', 'content': [
        {'type': 'text', 'text': 'Describe this'},
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,aW1hZ2U=', 'detail': 'high'}},
    ]}]


@pytest.mark.parametrize('codec,model,key', [
    (MessagesCodec(), 'claude-sonnet-4', 'messages'),
    (ResponsesCodec(), 'gpt-5', 'input'),
    (ChatCompletionsCodec(), 'gpt-5', 'messages'),
])
def test_multimodal_conversion_and_explicit_nonvision_downgrade(codec, model, key):
    original = messages()
    saved = copy.deepcopy(original)
    wire = codec.build_request(model=model, messages=original, tools=[], profile=resolve_profile('', model))[key]
    image = wire[0]['content'][1]
    if isinstance(codec, MessagesCodec):
        assert image == {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'aW1hZ2U='}}
    elif isinstance(codec, ResponsesCodec):
        assert wire[0]['content'][0]['type'] == 'input_text'
        assert image == {'type': 'input_image', 'image_url': 'data:image/png;base64,aW1hZ2U=', 'detail': 'high'}
    else:
        assert image == original[0]['content'][1]
    downgraded = codec.build_request(model=model, messages=original, tools=[],
        profile=resolve_profile('', model, user={'supports_images': False}))[key]
    assert 'aW1hZ2U=' not in str(downgraded)
    assert downgraded[0]['content'][0]['text'] == 'Describe this'
    assert original == saved


@pytest.mark.parametrize('model', ['gpt-5.2', 'gpt-6.2-sol', 'o4-mini', 'gemini-2.5-pro',
                                   'gemini-3-pro', 'claude-opus-4-5', 'qwen-vl-max', 'Qwen/Qwen3-VL'])
def test_modern_vision_capability_shared_by_profile_and_legacy_provider(model):
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.model, provider.base_url = model, ''
    assert resolve_profile('', model).supports_images is True
    assert provider._supports_image_input() is True


def test_unknown_nonvision_and_image_only_downgrade():
    profile = resolve_profile('', 'deepseek-chat')
    assert profile.supports_images is False
    original = messages()
    original[0]['content'].pop(0)
    body = ChatCompletionsCodec().build_request(model=profile.model, messages=original, tools=[], profile=profile)
    assert 'base64' not in str(body)
    assert body['messages'][0]['content'][0]['type'] == 'text'


def test_anthropic_url_and_responses_native_replay():
    original = [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'https://example.test/image.png'}}]}]
    body = MessagesCodec().build_request(model='claude-sonnet-4', messages=original, tools=[], profile=resolve_profile('', 'claude-sonnet-4'))
    assert body['messages'][0]['content'][0]['source'] == {'type': 'url', 'url': 'https://example.test/image.png'}
    native = [{'type': 'reasoning', 'id': 'r', 'encrypted_content': 'opaque'},
              {'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'answer', 'annotations': []}]}]
    body = ResponsesCodec().build_request(model='gpt-5', messages=native, tools=[], profile=resolve_profile('', 'gpt-5'))
    assert body['input'] == native


def test_gemini_uses_binary_parts_and_preserves_roles():
    provider = GeminiProvider.__new__(GeminiProvider)
    wire = provider._convert_messages(messages() + [{'role': 'assistant', 'content': 'Answer'}])
    assert wire[0].role == 'user'
    assert wire[0].parts[0].text == 'Describe this'
    assert wire[0].parts[1].inline_data.data == b'image'
    assert wire[0].parts[1].inline_data.mime_type == 'image/png'
    assert wire[1].role == 'model'
    assert all('base64' not in (part.text or '') for item in wire for part in item.parts)
