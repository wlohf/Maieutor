"""Protocol-specific AI adapters.

Provider identity (for example "grok" or "openai") is intentionally separate
from the wire protocol used to call that provider.
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, List, Optional

from app.ai.claude_provider import ClaudeProvider
from app.ai.gemini_provider import GeminiProvider
from app.ai.openai_provider import OpenAIProvider
from app.ai.request_params import request_with_parameter_retry, stream_with_parameter_retry
from app.ai.tool_compat import tool_available, remember_tool_unsupported
from app.ai.protocols import (
    CHAT_COMPLETIONS,
    GEMINI_GENERATE_CONTENT,
    MESSAGES,
    RESPONSES,
)


class ChatCompletionsAdapter(OpenAIProvider):
    api_protocol = CHAT_COMPLETIONS

    async def chat_stream_auto_web_search(
        self, messages: List[Dict[str, Any]], system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[Any]:
        if not tool_available(CHAT_COMPLETIONS, self.base_url, self.model):
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk
            return
        emitted = False
        try:
            async for chunk in self._auto_search_chat_completions(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                emitted = True
                yield chunk
        except Exception as exc:
            if emitted or not self._looks_like_tool_unsupported_error(exc):
                raise
            remember_tool_unsupported(CHAT_COMPLETIONS, self.base_url, self.model)
            yield {"type": "web_search_notice", "message": "该模型不支持工具调用，已改为普通对话。"}
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk

    def supports_tool_calling(self) -> bool:
        return True

    def supports_native_web_search(self) -> bool:
        return False

    async def chat_stream_with_web_search(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        """Use Chat Completions function tools only.

        Do not probe the Responses API for a provider configured as
        Chat Completions. If function tools are unsupported, the chat router
        can cleanly fall back to application-layer search.
        """
        try:
            async for chunk in self._chat_stream_with_local_web_search(
                messages=messages,
                system_prompt=system_prompt,
                temperature=temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}),
            ):
                yield chunk
        except Exception as exc:
            if self._looks_like_tool_unsupported_error(exc):
                raise ValueError("当前 Chat Completions 端点不支持工具调用联网搜索。") from exc
            raise


class ResponsesAdapter(OpenAIProvider):
    api_protocol = RESPONSES

    async def chat_stream_auto_web_search(
        self, messages: List[Dict[str, Any]], system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[Any]:
        if not tool_available(RESPONSES, self.base_url, self.model):
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk
            return
        emitted = False
        try:
            if self._hosted_web_search and self._uses_official_openai_api():
                async for chunk in self._stream_responses_hosted_web_search(messages, system_prompt, temperature,
                    **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                    emitted = True
                    yield chunk
            else:
                async for chunk in self._auto_search_responses(messages, system_prompt, temperature,
                    **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                    emitted = True
                    yield chunk
        except Exception as exc:
            if emitted or not (self._looks_like_tool_unsupported_error(exc) or self._looks_like_responses_unsupported_error(exc)):
                raise
            remember_tool_unsupported(RESPONSES, self.base_url, self.model)
            yield {"type": "web_search_notice", "message": "当前端点不支持搜索工具，已改为普通对话。"}
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk

    def supports_tool_calling(self) -> bool:
        return True

    def supports_native_web_search(self) -> bool:
        return True

    def supports_structured_output(self) -> bool:
        # Mnemox currently keeps strict schema extraction on Chat Completions.
        # Responses structured output can be added independently later.
        return False

    def _response_text(self, response: Any) -> str:
        direct = self._get_attr_or_key(response, "output_text", None)
        if direct:
            return str(direct)

        parts: list[str] = []
        for item in self._get_attr_or_key(response, "output", []) or []:
            if self._get_attr_or_key(item, "type", None) != "message":
                continue
            for content in self._get_attr_or_key(item, "content", []) or []:
                if self._get_attr_or_key(content, "type", None) in {"output_text", "text"}:
                    text = self._get_attr_or_key(content, "text", "")
                    if text:
                        parts.append(str(text))
        return "".join(parts)

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        self.clear_last_usage()
        effective_max_tokens = (
            min(self.max_output_tokens, int(max_tokens))
            if isinstance(max_tokens, int) and max_tokens > 0
            else self.max_output_tokens
        )
        async def _send(params):
            return await self.client.responses.create(
                model=self.model, input=self._responses_input(messages),
                instructions=self._responses_instructions(system_prompt), **params,
            )
        response = await request_with_parameter_retry(
            RESPONSES, self.model, self.base_url, temperature, effective_max_tokens, _send, on_error=self.observe_request_error,
            reasoning_effort=reasoning_effort,
        )
        self._observe_response_event({"type": "", "response": response})
        usage = self._get_attr_or_key(response, "usage", {}) or {}
        self.record_last_usage(
            input_tokens=self._get_attr_or_key(usage, "input_tokens", 0),
            output_tokens=self._get_attr_or_key(usage, "output_tokens", 0),
            total_tokens=self._get_attr_or_key(usage, "total_tokens", 0),
        )
        return self._response_text(response)

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        self.last_response_truncated = False
        async for chunk in self._stream_responses_content(
            input_items=self._responses_input(messages),
            instructions=system_prompt,
            temperature=temperature,
            **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}),
        ):
            yield chunk

    async def chat_stream_with_web_search(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[str]:
        """Stay on the Responses protocol; never silently switch protocols."""
        try:
            async for chunk in self._stream_responses_hosted_web_search(
                messages=messages,
                system_prompt=system_prompt,
                temperature=temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}),
            ):
                yield chunk
            return
        except Exception as exc:
            if not (
                self._looks_like_responses_unsupported_error(exc)
                or self._looks_like_tool_unsupported_error(exc)
            ):
                raise

        try:
            async for chunk in self._chat_stream_with_responses_local_web_search(
                messages=messages,
                system_prompt=system_prompt,
                temperature=temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {}),
            ):
                yield chunk
            return
        except Exception as exc:
            if (
                self._looks_like_responses_unsupported_error(exc)
                or self._looks_like_tool_unsupported_error(exc)
            ):
                raise ValueError("当前 Responses 端点不支持工具调用联网搜索。") from exc
            raise


class MessagesAdapter(ClaudeProvider):
    api_protocol = MESSAGES

    def supports_tool_calling(self) -> bool:
        return True

    async def _messages_tool_events(self, payload: Dict[str, Any], temperature: float,
                                    reasoning_effort: str | None = None) -> AsyncIterator[dict]:
        async def _events(params):
            async with self._http_client() as client:
                async with client.stream(
                    "POST", self._messages_url(), headers=self._headers(),
                    json={**payload, **params},
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            yield json.loads(line[5:].strip())
                        except (ValueError, TypeError):
                            continue
        async for event in stream_with_parameter_retry(
            MESSAGES, self.model, self.base_url, temperature, self.max_output_tokens, _events, on_error=self.observe_request_error,
            reasoning_effort=reasoning_effort,
        ):
            yield event

    async def chat_stream_auto_web_search(
        self, messages: List[Dict[str, Any]], system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[Any]:
        if not tool_available(MESSAGES, self.base_url, self.model):
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk
            return
        conversation = self._convert_messages(messages)
        self.last_response_truncated = False
        tools = [{
            "name": "web_search", "description": "仅在需要最新事实或验证外部信息时搜索公开网页。",
            "input_schema": {"type": "object", "properties": {
                "query": {"type": "string"}, "max_results": {"type": "integer"},
            }, "required": ["query"]},
        }]
        emitted = False
        try:
            for round_index in range(4):
                # Keep the tool declarations even when forcing a final answer.
                # Claude rejects history containing tool_use/tool_result without
                # tools; calling chat_stream here would also convert wire-format
                # messages twice, potentially destroying opaque thinking blocks.
                payload: Dict[str, Any] = {
                    "model": self.model, "messages": conversation, "stream": True,
                    "tools": tools, "tool_choice": {"type": "none" if round_index == 3 else "auto"},
                }
                if system_prompt:
                    payload["system"] = system_prompt
                # Preserve the streamed assistant content in wire order. In particular,
                # Claude requires thinking/redacted_thinking (including signatures and
                # empty thinking text) unchanged when a tool result is returned.
                blocks: Dict[int, Dict[str, Any]] = {}
                tool_input_fragments: Dict[int, str] = {}
                async for event in self._messages_tool_events(payload, temperature,
                    **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                    event_type = event.get("type")
                    index = event.get("index", 0)
                    if event_type == "content_block_start":
                        block = event.get("content_block") or {}
                        blocks[index] = dict(block)
                        if block.get("type") == "thinking":
                            blocks[index].setdefault("thinking", "")
                        if block.get("type") == "tool_use":
                            tool_input_fragments[index] = ""
                    elif event_type == "content_block_delta":
                        delta = event.get("delta") or {}
                        delta_type = delta.get("type")
                        if delta_type == "text_delta":
                            text = str(delta.get("text") or "")
                            if text:
                                block = blocks.setdefault(index, {"type": "text", "text": ""})
                                block["text"] = str(block.get("text") or "") + text
                                emitted = True
                                yield text
                        elif delta_type == "thinking_delta":
                            block = blocks.setdefault(index, {"type": "thinking", "thinking": ""})
                            block["thinking"] = str(block.get("thinking") or "") + str(delta.get("thinking") or "")
                        elif delta_type == "signature_delta":
                            block = blocks.setdefault(index, {"type": "thinking", "thinking": ""})
                            block["signature"] = str(block.get("signature") or "") + str(delta.get("signature") or "")
                        elif delta_type == "input_json_delta" and index in tool_input_fragments:
                            tool_input_fragments[index] += str(delta.get("partial_json") or "")
                    elif event_type == "message_delta":
                        self.last_response_truncated = (event.get("delta") or {}).get("stop_reason") == "max_tokens"

                tool_indices = [i for i in sorted(blocks) if blocks[i].get("type") == "tool_use"]
                if not tool_indices or round_index == 3:
                    return
                # Only tool inputs need reconstruction; all other blocks stay
                # intact and in their original indexed positions.
                result_blocks: list[Dict[str, Any]] = []
                for index in tool_indices:
                    block = blocks[index]
                    raw_input = tool_input_fragments.get(index, "")
                    try:
                        arguments = json.loads(raw_input) if raw_input else block.get("input") or {}
                    except (ValueError, TypeError):
                        arguments = {}
                    if not isinstance(arguments, dict):
                        arguments = {}
                    block["input"] = arguments
                    emitted = True
                    yield {"type": "web_search_notice", "message": "正在搜索网页…"}
                    if block.get("name") == "web_search":
                        query = str(arguments.get("query") or "").strip()
                        if query:
                            try:
                                limit = int(arguments.get("max_results") or 5)
                            except (ValueError, TypeError):
                                limit = 5
                            try:
                                result = await self._local_web_search_tool(query, limit=limit)
                            except Exception:
                                result = json.dumps({"error": "联网搜索失败"}, ensure_ascii=False)
                        else:
                            result = json.dumps({"error": "缺少 query"}, ensure_ascii=False)
                    else:
                        result = json.dumps({"error": "未知工具"}, ensure_ascii=False)
                    for search_event in self.pop_web_search_events():
                        yield search_event
                    result_blocks.append({"type": "tool_result", "tool_use_id": block["id"], "content": result})
                assistant_blocks = [blocks[i] for i in sorted(blocks)]
                conversation.extend([{"role": "assistant", "content": assistant_blocks},
                                     {"role": "user", "content": result_blocks}])
        except Exception as exc:
            message = str(exc).lower()
            unsupported = ("tool" in message or "function" in message) and any(
                word in message for word in ("unsupported", "not supported", "unknown", "invalid", "unrecognized")
            )
            if emitted or not unsupported:
                raise
            remember_tool_unsupported(MESSAGES, self.base_url, self.model)
            yield {"type": "web_search_notice", "message": "当前 Claude 端点不支持工具调用，已改为普通对话。"}
            async for chunk in self.chat_stream(messages, system_prompt, temperature,
                **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                yield chunk

    def supports_native_web_search(self) -> bool:
        return False


class GeminiGenerateContentAdapter(GeminiProvider):
    api_protocol = GEMINI_GENERATE_CONTENT

    def supports_tool_calling(self) -> bool:
        return False

    def supports_native_web_search(self) -> bool:
        return False
