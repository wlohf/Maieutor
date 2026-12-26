"""Model/protocol-aware generation parameters and one-shot 400/422 fallback."""
from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from app.ai.capability_errors import PARAMETERS as _PARAMETERS, rejected_capability
from app.ai.protocols import CHAT_COMPLETIONS, RESPONSES, MESSAGES, GEMINI_GENERATE_CONTENT
from app.ai.tool_compat import (
    _PARAM_UNSUPPORTED as _UNSUPPORTED,  # noqa: F401 - legacy cache reset hook
    Endpoint, cached_rejections, key, remember_rejection,
)
from app.utils.ai_errors import classify_ai_failure

logger = logging.getLogger(__name__)
T = TypeVar("T")


def _model_id(model: str) -> str:
    return (model or "").strip().lower()


def is_openai_reasoning_model(model: str) -> bool:
    """Recognize token boundaries; never treat gpt-4o as o4."""
    return bool(re.search(r"(?<![a-z0-9])(?:o[134]|gpt[-_]5)(?=$|[.\-_\[\s])", _model_id(model)))


def is_modern_claude_model(model: str) -> bool:
    name = _model_id(model)
    if re.search(r"(?<![a-z0-9])(?:claude[-_./])?(?:fable|mythos)(?=$|[.\-_\[\s\d])", name):
        return True
    match = re.search(
        r"(?<![a-z0-9])(?:claude[-_./])?(?:opus|sonnet|haiku)[-_./](\d{1,2})(?!\d)"
        r"(?:[.-](\d{1,2})(?!\d))?", name,
    )
    if not match:
        return False
    return (int(match.group(1)), int(match.group(2) or 0)) >= (4, 7)


def is_modern_gemini_model(model: str) -> bool:
    match = re.search(r"(?<![a-z0-9])gemini[-_](\d+)(?=$|[.\-_\[\s])", _model_id(model))
    return bool(match and int(match.group(1)) >= 3)


def omit_sampling_parameters(model: str) -> bool:
    return is_openai_reasoning_model(model) or is_modern_claude_model(model) or is_modern_gemini_model(model)


def is_thinking_model(model: str) -> bool:
    name = _model_id(model)
    return (
        omit_sampling_parameters(model)
        or bool(
            re.search(
                r"(?<![a-z0-9])deepseek[-_](?:reasoner|r1(?:[.:_\-/\[\s]|$)|v4(?:[.\-_]|$)|flash(?:[.\-_]|$))",
                name,
            )
        )
        or bool(
            re.search(
                r"(?<![a-z0-9])(?:qwen(?:[-_]?3(?:[.:_\-/\[\s]|$)|[-_]?4(?:[.:_\-/\[\s]|$))|qwq(?:[.:_\-/\[\s]|$))",
                name,
            )
        )
        or bool(re.search(r"(?<![a-z0-9])thinking(?=$|[.\-_\[\s])", name))
    )


def default_output_tokens(model: str, configured: int | None) -> int:
    return configured if configured is not None and configured > 0 else (16000 if is_thinking_model(model) else 4096)


def reasoning_effort_parameters(
    protocol: str, model: str, reasoning_effort: str | None, output_tokens: int | None,
) -> dict[str, Any]:
    """Map the UI contract only for recognizable reasoning-capable models.

    Never raise an output ceiling: it may encode a context or vendor limit.
    Claude budgets are clamped to leave at least 1024 answer tokens.
    """
    if reasoning_effort is None:
        return {}
    if reasoning_effort == "none":
        if protocol in (CHAT_COMPLETIONS, RESPONSES) and is_thinking_model(model):
            return {"reasoning_effort": "none"} if protocol == CHAT_COMPLETIONS else {"reasoning": {"effort": "none"}}
        return {}
    levels = ("low", "medium", "high", "xhigh", "max")
    if reasoning_effort not in levels:
        raise ValueError(f"Invalid reasoning effort: {reasoning_effort}")
    index = levels.index(reasoning_effort)
    name = _model_id(model)
    if protocol in (CHAT_COMPLETIONS, RESPONSES) and is_thinking_model(model):
        effort = "high" if reasoning_effort in ("xhigh", "max") else reasoning_effort
        return {"reasoning_effort": effort} if protocol == CHAT_COMPLETIONS else {"reasoning": {"effort": effort}}
    # Keep this independent of the sampling-omission rules: Claude 3.7/4.0
    # support extended thinking even though their normal requests allow sampling.
    claude_thinking = (is_modern_claude_model(model) or bool(re.search(
        r"(?<![a-z0-9])claude[-_./](?:3[-_.]7|(?:sonnet|opus|haiku)[-_./]4|4)"
        r"(?=$|[.\-_\[/\s])", name)))
    if protocol == MESSAGES and (claude_thinking or is_thinking_model(model)):
        if output_tokens is None:
            return {}
        ceiling = output_tokens
        budget = min((2048, 6144, 12288, 18432, 24576)[index], ceiling - 1024)
        if budget >= 1024:
            return {"thinking": {"type": "enabled", "budget_tokens": budget}}
    if protocol == GEMINI_GENERATE_CONTENT and (
        is_thinking_model(model) or bool(re.search(r"gemini[-_]2[.]5", name))
    ):
        return {"thinking_config": {"thinking_budget": (1024, 4096, 8192, 12288, 16384)[index]}}
    return {}


def _adjust_field(protocol: str, params: dict[str, Any], field: str) -> None:
    if field == 'tool_choice' and params[field] not in ('auto', {'type': 'auto'}):
        # Omitting a forced tool or a final-round prohibition changes semantics.
        return
    value = params.pop(field)
    if protocol == CHAT_COMPLETIONS and value is not None:
        if field == 'max_tokens':
            params['max_completion_tokens'] = value
        elif field == 'max_completion_tokens':
            params['max_tokens'] = value


def _apply_rejections(protocol: str, model: str, base_url: Endpoint, params: dict[str, Any]) -> dict[str, Any]:
    for field in cached_rejections(key(protocol, base_url, model)).intersection(params):
        _adjust_field(protocol, params, field)
    return params


def build_compatible_request(codec, **kwargs) -> dict[str, Any]:
    """Codecs append tool controls *after* generation parameters are built."""
    if scope := getattr(codec, 'capability_scope', None):
        kwargs['base_url'] = scope
    body = codec.build_request(**kwargs)
    # Do not reapply generation substitutions such as max_tokens aliases here.
    rejected = cached_rejections(key(codec.protocol, kwargs.get('base_url', ''), kwargs['model']))
    for field in ('tool_choice', 'parallel_tool_calls'):
        if field in rejected and field in body:
            _adjust_field(codec.protocol, body, field)
    return body


def request_parameters(
    protocol: str, model: str, temperature: float | None,
    output_tokens: int | None, *, base_url: Endpoint = "",
    extra: dict[str, Any] | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Return the final generation kwargs, reusable by tool calls."""
    output_fields = {
        CHAT_COMPLETIONS: "max_completion_tokens" if is_openai_reasoning_model(model) else "max_tokens",
        RESPONSES: "max_output_tokens",
        MESSAGES: "max_tokens",
        GEMINI_GENERATE_CONTENT: "max_output_tokens",
    }
    if protocol not in output_fields:
        raise ValueError(f"Unsupported AI protocol: {protocol}")
    params: dict[str, Any] = dict(extra or {})
    if output_tokens is not None:
        params[output_fields[protocol]] = output_tokens
    if temperature is not None:
        params["temperature"] = temperature
    params.update(reasoning_effort_parameters(
        protocol, model, reasoning_effort, params.get(output_fields[protocol]),
    ))
    if protocol == MESSAGES and "thinking" in params:
        for field in ("temperature", "top_p", "top_k"):
            params.pop(field, None)
    if omit_sampling_parameters(model):
        params.pop("temperature", None)
    if is_modern_claude_model(model) or is_modern_gemini_model(model):
        params.pop("top_p", None)
        params.pop("top_k", None)
    return _apply_rejections(protocol, model, base_url, params)


def _unsupported_parameter(exc: Exception, params: dict[str, Any]) -> str | None:
    field = rejected_capability(exc)
    if field not in _PARAMETERS or field not in params:
        return None
    if field == 'tool_choice' and params[field] not in ('auto', {'type': 'auto'}):
        return None
    return field


def _learn_and_adjust(
    exc: Exception, protocol: str, model: str, base_url: Endpoint,
    params: dict[str, Any],
) -> dict[str, Any] | None:
    # A numeric output ceiling returned by the vendor is stronger than the
    # client's configured upper bound; reduce it and reissue only once.
    from app.ai.model_capability_store import classify_capability_error
    observation = classify_capability_error(exc)
    if 'max_output' in observation:
        corrected = dict(params)
        for output_field in ('max_output_tokens', 'max_completion_tokens', 'max_tokens'):
            if output_field in corrected and corrected[output_field] > observation['max_output']:
                corrected[output_field] = observation['max_output']
                # A learned vendor ceiling must not make extended thinking
                # invalid on the sole retry.
                if protocol == MESSAGES and isinstance(corrected.get('thinking'), dict):
                    ceiling = corrected[output_field] - 1024
                    thinking = corrected['thinking']
                    if ceiling < 1024:
                        corrected.pop('thinking')
                    elif thinking.get('type') == 'enabled':
                        corrected['thinking'] = {
                            **thinking, 'budget_tokens': min(thinking['budget_tokens'], ceiling),
                        }
                return corrected
    field = _unsupported_parameter(exc, params)
    if not field:
        return None
    corrected = dict(params)
    _adjust_field(protocol, corrected, field)
    if corrected == params:
        return None
    remember_rejection(key(protocol, base_url, model), field)
    # Do not log raw upstream error bodies or Base URLs (they may contain credentials).
    logger.warning("AI parameter fallback protocol=%s field=%s", protocol, field)
    return corrected


def _request_scope(base_url: Endpoint, on_error: Callable | None) -> Endpoint:
    # Existing adapters pass the provider's bound observe_request_error. Reuse
    # that exact connection for retries, including plain chat and streaming.
    owner = getattr(on_error, '__self__', None)
    return getattr(owner, 'capability_scope', None) or base_url


async def request_with_parameter_retry(
    protocol: str, model: str, base_url: Endpoint, temperature: float | None,
    output_tokens: int | None, call: Callable[[dict[str, Any]], Awaitable[T]],
    *, on_error: Callable[[Exception, dict[str, Any]], Awaitable[None]] | None = None,
    reasoning_effort: str | None = None,
) -> T:
    base_url = _request_scope(base_url, on_error)
    params = request_parameters(protocol, model, temperature, output_tokens, base_url=base_url, reasoning_effort=reasoning_effort)
    try:
        return await call(params)
    except Exception as exc:
        if on_error is not None:
            try:
                await on_error(exc, params)
            except Exception:
                logger.exception('Failed to persist upstream model capability error')
        from app.ai.structured import structured_call_active
        failure = classify_ai_failure(exc)
        if failure.configuration or failure.retryable or structured_call_active.get():
            raise
        corrected = _learn_and_adjust(exc, protocol, model, base_url, params)
        if corrected is None:
            raise
    return await call(corrected)


async def stream_with_parameter_retry(
    protocol: str, model: str, base_url: Endpoint, temperature: float | None,
    output_tokens: int | None, stream: Callable[[dict[str, Any]], AsyncIterator[T]],
    *, on_error: Callable[[Exception, dict[str, Any]], Awaitable[None]] | None = None,
    reasoning_effort: str | None = None,
    extra: dict[str, Any] | None = None,
) -> AsyncIterator[T]:
    """Retry once only if the failed attempt emitted NO stream events."""
    base_url = _request_scope(base_url, on_error)
    params = request_parameters(protocol, model, temperature, output_tokens, base_url=base_url,
                                reasoning_effort=reasoning_effort, extra=extra)
    attempted = False
    while True:
        emitted = False
        try:
            async for event in stream(params):
                emitted = True
                yield event
            return
        except Exception as exc:
            from app.ai.structured import structured_call_active
            if emitted or attempted or structured_call_active.get():
                raise
            if on_error is not None:
                try:
                    await on_error(exc, params)
                except Exception:
                    logger.exception('Failed to persist upstream model capability error')
            corrected = _learn_and_adjust(exc, protocol, model, base_url, params)
            if corrected is None:
                raise
            params = corrected
            attempted = True


def seed_parameter_compatibility(protocol: str, model: str, base_url: Endpoint,
                                 unsupported: list[str]) -> None:
    """Restore persistent parameter rejections when constructing a provider."""
    item = key(protocol, base_url, model)
    for field in unsupported:
        if field in _PARAMETERS:
            remember_rejection(item, field)
