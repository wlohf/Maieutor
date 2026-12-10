"""Anthropic Claude 提供商实现"""
import re
import json
from typing import List, Dict, Any, AsyncIterator, Optional
import httpx
from app.utils.outbound_transport import create_claude_http_client
from app.ai.base import AIProvider
from app.ai.protocols import MESSAGES
from app.utils.ai_errors import AIProviderResponseError
from app.ai.request_params import is_thinking_model, request_with_parameter_retry, stream_with_parameter_retry


class ClaudeProvider(AIProvider):
    """Anthropic Claude 提供商"""

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-5-5",
        base_url: Optional[str] = None,
        max_context_tokens: Optional[int] = None,
        max_output_tokens: Optional[int] = None,
        input_price_per_million: Optional[float] = None,
        output_price_per_million: Optional[float] = None,
        provider_name: Optional[str] = None,
    ):
        super().__init__(
            api_key,
            model,
            max_context_tokens=max_context_tokens,
            max_output_tokens=max_output_tokens,
            input_price_per_million=input_price_per_million,
            output_price_per_million=output_price_per_million,
            provider_name=provider_name,
        )
        self.base_url = "https://api.anthropic.com"
        if base_url:
            self.base_url = base_url.rstrip("/")

    def _messages_url(self) -> str:
        if self.base_url.endswith("/v1/messages"):
            return self.base_url
        return f"{self.base_url}/v1/messages"

    def _headers(self) -> Dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def _http_client(self) -> httpx.AsyncClient:
        return create_claude_http_client(timeout=300.0 if is_thinking_model(self.model) else 120.0)

    async def aclose(self) -> None:
        # Every HTTP call owns an async-with client; there is no retained pool.
        await super().aclose()

    def _supports_image_input(self) -> bool:
        from app.ai.model_profile import model_supports_images

        return model_supports_images(self.model)

    def _convert_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Convert OpenAI-format image_url blocks to Claude's image format.

        Anthropic rejects empty text content and a conversation that does not
        open with a user turn, so failed (empty) replies and leading non-user
        turns are dropped instead of failing every later request.
        """
        converted = []
        for msg in messages:
            content = msg.get("content")
            if not isinstance(content, list):
                if str(content or "").strip():
                    converted.append(msg)
                continue
            if not self._supports_image_input():
                text_parts = [
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                ]
                dropped_images = sum(
                    1 for part in content
                    if isinstance(part, dict) and part.get("type") in ("image_url", "input_image", "image")
                )
                text = "".join(text_parts).strip()
                if dropped_images:
                    notice = (
                        f"[图片未传入（共 {dropped_images} 张）：当前模型不支持图像输入，"
                        "严禁猜测或编造图片内容；请如实说明无法看图]"
                    )
                    text = f"{text}\n\n{notice}" if text else notice
                elif not text:
                    text = "[图片已省略：当前模型不支持图像输入]"
                converted.append({"role": msg.get("role"), "content": text})
                continue
            new_parts = []
            for part in content:
                if part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url", "")
                    # Parse data URI: data:<media_type>;base64,<data>
                    m = re.match(r"data:([^;]+);base64,(.+)", url, re.DOTALL)
                    if m:
                        new_parts.append({
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": m.group(1),
                                "data": m.group(2),
                            },
                        })
                    else:
                        # URL-based image — Claude supports url source type
                        new_parts.append({
                            "type": "image",
                            "source": {"type": "url", "url": url},
                        })
                else:
                    new_parts.append(part)
            converted.append({**msg, "content": new_parts})
        start = next((index for index, msg in enumerate(converted) if msg.get("role") == "user"), len(converted))
        return converted[start:]

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """同步对话"""
        self.clear_last_usage()
        converted_messages = self._convert_messages(messages)
        payload: Dict[str, Any] = {"model": self.model, "messages": converted_messages}
        if system_prompt:
            payload["system"] = system_prompt
        effective_max_tokens = (
            min(self.max_output_tokens, int(max_tokens))
            if isinstance(max_tokens, int) and max_tokens > 0
            else self.max_output_tokens
        )

        async def _send(params: Dict[str, Any]):
            async with self._http_client() as client:
                response = await client.post(
                    self._messages_url(), headers=self._headers(), json={**payload, **params},
                )
                response.raise_for_status()
                return response.json()

        data = await request_with_parameter_retry(
            MESSAGES, self.model, self.base_url, temperature, effective_max_tokens, _send, on_error=self.observe_request_error,
            reasoning_effort=reasoning_effort,
        )
        self.last_response_truncated = data.get("stop_reason") == "max_tokens"

        content = data.get("content") or []
        texts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        usage = data.get("usage") or {}
        self.record_last_usage(
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            total_tokens=usage.get("total_tokens"),
        )
        return "".join(texts)

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        """流式对话"""
        self.last_response_truncated = False
        converted_messages = self._convert_messages(messages)
        payload: Dict[str, Any] = {
            "model": self.model, "messages": converted_messages, "stream": True,
        }
        if system_prompt:
            payload["system"] = system_prompt

        async def _events(params: Dict[str, Any]) -> AsyncIterator[Dict[str, Any]]:
            async with self._http_client() as client:
                async with client.stream(
                    "POST", self._messages_url(), headers=self._headers(), json={**payload, **params},
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()  # httpx streaming bodies must be read before raise_for_status
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw_data = line[len("data:"):].strip()
                        if not raw_data:
                            continue
                        try:
                            yield json.loads(raw_data)
                        except (ValueError, TypeError):
                            continue

        async for event in stream_with_parameter_retry(
            MESSAGES, self.model, self.base_url, temperature, self.max_output_tokens, _events, on_error=self.observe_request_error,
            reasoning_effort=reasoning_effort,
        ):
            if event.get("type") == "error":
                raise AIProviderResponseError(event.get("error"))
            if event.get("type") == "message_delta":
                self.last_response_truncated = (event.get("delta") or {}).get("stop_reason") == "max_tokens"
            if event.get("type") == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    text = delta.get("text", "")
                    if text:
                        yield text
