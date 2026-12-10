"""Classify AI failures without exporting any upstream text."""
from __future__ import annotations

from dataclasses import dataclass
from socket import gaierror
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.utils.error_safety import normalize_error_code

_SETTINGS = "请打开 AI 设置，检查当前供应商的配置，然后手动重试。"
_LATER = "请稍后重试。若问题持续，请在 AI 设置中测试连接。"

# Only recognized provider codes may leave this boundary. A syntactically valid
# upstream string could still be a credential or echoed input.
_QUOTA = {
    "insufficient_quota", "insufficient_balance", "balance_not_enough",
    "billing_hard_limit_reached", "billing_not_active", "billing_disabled",
    "payment_required", "credit_balance_too_low", "quota_exceeded",
}
_AUTH = {"invalid_api_key", "api_key_invalid", "authentication_error", "unauthenticated", "invalid_token"}
_FORBIDDEN = {"permission_denied", "permission_error", "forbidden", "access_denied", "api_key_service_blocked"}
_MODEL = {"model_not_found", "model_not_available", "model_not_supported", "not_found", "not_found_error"}
_RATE = {"rate_limit_exceeded", "rate_limit_error", "rate_limit", "resource_exhausted", "too_many_requests"}
_SERVER = {"overloaded_error", "api_error", "internal", "internal_server_error", "unavailable", "service_unavailable"}
_TIMEOUT = {"timeout", "request_timeout", "deadline_exceeded"}
_SAFE_CODES = _QUOTA | _AUTH | _FORBIDDEN | _MODEL | _RATE | _SERVER | _TIMEOUT | {
    "bad_request", "invalid_request_error", "invalid_argument", "context_length_exceeded",
}


@dataclass(frozen=True)
class AIFailure:
    code: str
    message: str
    action: str
    retryable: bool = False
    configuration: bool = False
    upstream_status: int | None = None
    upstream_code: str | None = None

    def metadata(self) -> dict[str, Any]:
        return {
            "code": self.code, "action": self.action, "retryable": self.retryable,
            "upstream_status": self.upstream_status, "upstream_code": self.upstream_code,
        }


class DigestFormatError(Exception):
    """Raised when a model returns malformed or unusable structured digest output."""

    def __init__(self, message: str = "digest output format invalid", *, truncated: bool = False):
        super().__init__(message)
        self.truncated = truncated


class DigestTaskTransientError(Exception):
    """Raised when a long digest call fails while a short diagnostic probe succeeds."""

    def __init__(
        self,
        message: str = "digest task failed on healthy model",
        *,
        upstream_status: int | None = None,
        upstream_code: str | None = None,
        truncated: bool = False,
    ):
        super().__init__(message)
        self.upstream_status = upstream_status
        self.upstream_code = upstream_code
        self.truncated = truncated


def _provider_fields(exc: Exception) -> tuple[int | None, set[str], str | None, str]:
    response = getattr(exc, "response", None)
    status = next((value for value in (
        getattr(exc, "status_code", None), getattr(response, "status_code", None),
        getattr(exc, "code", None),
    ) if type(value) is int and 400 <= value <= 599), None)
    bodies = [getattr(exc, "body", None), getattr(exc, "details", None)]
    if response is not None:
        try:
            bodies.append(response.json())
        except Exception:
            pass
    codes = [getattr(exc, "code", None), getattr(exc, "type", None), getattr(exc, "status", None)]
    messages = [getattr(exc, "message", None)]
    for body in bodies:
        if isinstance(body, list) and len(body) == 1:
            body = body[0]
        if not isinstance(body, dict):
            continue
        detail = body.get("error", body)
        if isinstance(detail, str):
            messages.append(detail)
        if not isinstance(detail, dict):
            continue
        codes.extend(detail.get(key) for key in ("code", "type", "status"))
        messages.append(detail.get("message"))
        if status is None and type(detail.get("code")) is int and 400 <= detail["code"] <= 599:
            status = detail["code"]
        details = detail.get("details")
        if isinstance(details, list):
            for entry in details[:20]:
                if not isinstance(entry, dict):
                    continue
                codes.append(entry.get("reason"))
                violations = entry.get("violations")
                if isinstance(violations, list):
                    messages.extend(v.get("quotaId") for v in violations[:20] if isinstance(v, dict))
    known = list(dict.fromkeys(
        code for value in codes if isinstance(value, str) and len(value) <= 80
        if (code := normalize_error_code(value)) in _SAFE_CODES
    ))
    # Prefer a specific quota or auth reason to Gemini's broad HTTP status.
    upstream_code = next((code for code in known if code in _QUOTA | _AUTH), known[0] if known else None)
    parts = [value[:4096] for value in messages if isinstance(value, str) and value]
    if not parts:
        parts.append(str(exc)[:4096])
    return status, set(known), upstream_code, " ".join(parts).casefold()


def _classify(exc: Exception) -> AIFailure:
    if isinstance(exc, SQLAlchemyError):
        return AIFailure(
            "internal_storage_error",
            "保存结果时发生内部数据错误，与 AI 供应商连接无关。",
            "无需更换模型或 API Key，请查看服务端日志后重试。",
            retryable=False,
            configuration=False,
        )
    if isinstance(exc, DigestFormatError):
        return AIFailure(
            "digest_output_invalid",
            "模型本次生成的摘要格式不完整，系统将自动重试。",
            "请等待系统自动重试。若多次失败，可在 AI 设置中切换更稳定的模型。",
            retryable=True,
            configuration=False,
        )
    if isinstance(exc, DigestTaskTransientError):
        return AIFailure(
            "digest_task_failed",
            "模型连接正常，但本次长对话摘要生成失败，系统将自动重试。",
            "请等待系统自动重试。若多次失败，可在 AI 设置中切换更稳定的模型。",
            retryable=True,
            configuration=False,
            upstream_status=exc.upstream_status,
            upstream_code=exc.upstream_code,
        )
    status, codes, upstream, lower = _provider_fields(exc)

    def failure(code, message, action=_SETTINGS, *, retryable=False, configuration=False):
        return AIFailure(code, message, action, retryable, configuration, status, upstream)

    if any(marker in lower for marker in (
        "api key 未配置", "请先填写 api key", "请先在 ai 设置中配置自己的提供商",
        "api key is required", "missing api key", "no api key provided",
    )):
        return failure("api_key_missing", "尚未配置 AI 供应商的 API Key。",
                       "请在 AI 设置中保存自己的 API Key 并选择模型，然后重试。", configuration=True)
    if codes & _QUOTA or status == 402 or any(marker in lower for marker in (
        "insufficient_quota", "insufficient quota", "insufficient balance", "balance is insufficient",
        "credit balance", "out of credits", "billing hard limit", "check your plan and billing",
        "exceeded your current quota", "quota limit: 0", "limit: 0", "requestsperday",
        "daily quota", "monthly quota", "payment required", "额度不足", "余额不足",
    )):
        return failure("insufficient_quota", "AI 供应商的余额或可用配额不足。",
                       "请到供应商控制台检查余额、账单和配额，或在 AI 设置中更换可用连接。", configuration=True)
    if codes & _AUTH or status == 401 or any(marker in lower for marker in (
        "invalid api key", "incorrect api key", "api key not valid",
    )):
        return failure("invalid_api_key", "API Key 不正确或没有权限。请检查当前供应商的 API Key。",
                       "请在 AI 设置中更新 API Key，并测试当前连接。", configuration=True)
    if codes & _MODEL or status == 404 or any(marker in lower for marker in (
        "model_not_found", "model not found", "model does not exist",
        "model_not_available", "model_not_supported", "model not available",
        "model not supported", "model is not supported", "unsupported model",
        "model is not available", "model is unavailable", "model is disabled",
        "model is deprecated", "model has been deprecated",
        "no available channel for model", "无可用渠道",
        "is not found for api version", "请先在 ai 设置中选择模型",
    )):
        return failure("model_not_found", "模型不存在或当前账号不能使用。请检查模型名称。",
                       "请在 AI 设置中重新选择供应商当前可用的模型。", configuration=True)
    if any(marker in lower for marker in (
        "没有返回回复内容", "模型没有返回内容", "返回空响应",
    )):
        return failure(
            "empty_response",
            "模型没有返回回复内容，当前可能不可用。",
            "请等待系统自动重试，或在 AI 设置中选择其他可用模型并测试连接。",
            retryable=True,
        )
    if codes & _FORBIDDEN or status == 403:
        return failure("provider_forbidden", "AI 供应商拒绝了当前账号的请求。",
                       "请检查 API Key 的权限、模型访问权限和供应商的账号限制。", configuration=True)
    if isinstance(exc, ValueError) and any(marker in lower for marker in (
        "已禁用", "不支持的 ai 提供商", "不支持的 api 协议", "ai 服务地址",
        "公网部署不允许访问",
    )):
        return failure("provider_configuration", "AI 连接的协议、服务地址或启用状态有误。", configuration=True)
    if status == 429 or codes & _RATE:
        return failure("rate_limit", "AI 供应商请求过于频繁，暂时限流。", _LATER, retryable=True)
    sdk_error = type(exc).__module__.partition(".")[0] in {"openai", "anthropic", "httpx2"}
    exception_names = {cls.__name__ for cls in type(exc).__mro__} if sdk_error else set()
    if (
        status in (408, 504) or codes & _TIMEOUT
        or isinstance(exc, (TimeoutError, httpx.TimeoutException))
        or exception_names & {"APITimeoutError", "TimeoutException"}
    ):
        return failure("provider_timeout", "等待 AI 供应商响应超时。", _LATER, retryable=True)
    if (status is not None and status >= 500) or codes & _SERVER:
        return failure("provider_unavailable", "AI 服务暂时不可用。请稍后重试。", _LATER, retryable=True)
    if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError, ConnectionError, gaierror)) or (
        exception_names & {"APIConnectionError", "NetworkError", "RemoteProtocolError", "ProxyError"}
    ):
        return failure("provider_network", "无法连接到 AI 服务。请检查 Base URL 是否正确，或稍后重试。",
                       _LATER, retryable=True)
    if "choices" in lower and "attribute" in lower:
        return failure("invalid_provider_response",
                       "供应商返回的数据格式不对。请检查 Base URL 是否是 OpenAI 兼容的 /v1 地址，模型是否支持聊天接口。")
    if isinstance(exc, ValueError) or any(marker in lower for marker in ("not valid json", "expecting value", "<html")):
        return failure("invalid_provider_response", "AI 设置有误，或供应商返回的数据格式不符合预期。")
    return failure("provider_request_failed", "AI 服务请求失败。请检查供应商配置后重试。")


def classify_ai_failure(exc: Exception) -> AIFailure:
    """Recognize wrappers while preserving explicit outer provider statuses."""
    if isinstance(exc, AIProviderResponseError):
        return exc.failure
    failure = _classify(exc)
    cause = getattr(exc, "__cause__", None)
    if cause is None and not getattr(exc, "__suppress_context__", False):
        cause = getattr(exc, "__context__", None)
    seen = {id(exc)}
    while isinstance(cause, Exception) and id(cause) not in seen:
        if failure.upstream_status is not None or failure.configuration:
            break
        if failure.code not in {"provider_request_failed", "provider_network", "invalid_provider_response"}:
            break
        seen.add(id(cause))
        inner = cause.failure if isinstance(cause, AIProviderResponseError) else _classify(cause)
        if inner.code != "provider_request_failed":
            failure = inner
        cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
    return failure


class AIProviderResponseError(Exception):
    """A vendor reported an error within an otherwise successful HTTP response."""

    def __init__(self, detail: Any):
        if hasattr(detail, "model_dump"):
            detail = detail.model_dump(exclude_none=True)
        self.body = {"error": detail}
        self.failure = _classify(self)
        del self.body
        super().__init__(self.failure.message)


def format_ai_provider_error(exc: Exception) -> str:
    """Maintain the existing text-only interface for API callers."""
    return classify_ai_failure(exc).message
