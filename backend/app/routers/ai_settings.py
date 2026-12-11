"""AI 提供商设置路由"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from urllib.parse import urlsplit
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, Field, field_validator
from typing import Dict, Optional, List
import re
import json
import httpx
import math

from app.database import get_db
from app.models.ai_settings import AIProviderSetting
from app.models.ai_routing import AIRoutingSetting
from app.models.ai_model_preference import AIModelPreference, AIToolRouterSetting
from app.config import settings
from app.auth import get_current_user
from app.models.user import User
from app.utils.ai_errors import classify_ai_failure, format_ai_provider_error
from app.utils.utc import to_utc_iso
from app.services.model_availability_service import (
    clear_provider_availability,
    reconcile_provider_catalog_availability,
    record_model_availability,
    should_mark_model_unavailable,
)
from app.utils.secret_crypto import decrypt_secret, encrypt_secret
from app.utils.provider_credentials import user_provider_key
from app.utils.outbound_url import validate_ai_provider_url
from app.utils.outbound_transport import create_ai_http_client
from app.utils.demo_guard import ensure_not_locked_demo_account
from app.i18n import request_locale, t
from app.models.search_settings import AISearchSettings
from app.services.search_settings_service import (
    get_or_create_search_settings,
    normalize_search_settings,
    search_settings_to_dict,
    update_search_settings,
)
from app.services.web_search import SearchProviderSettings, search_web
from app.ai.recommended_models import recommended_in_catalog
from app.ai.protocols import (
    CHAT_COMPLETIONS,
    RESPONSES,
    MESSAGES,
    GEMINI_GENERATE_CONTENT,
    normalize_api_protocol,
    gemini_api_root,
)

router = APIRouter()


# ---- Pydantic schemas ----

def _validated_price_per_million(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    price = float(value)
    if not math.isfinite(price) or price < 0 or price > 1_000_000:
        raise ValueError("Token 单价必须是 0 到 1000000 之间的有限数值")
    return round(price, 6)

class ModelLimitSummary(BaseModel):
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None


class ModelStatusSummary(BaseModel):
    status: str
    reason: Optional[str] = None
    checked_at: Optional[str] = None


class ProviderOut(BaseModel):
    provider_name: str
    display_name: str
    api_protocol: str
    api_key_masked: str
    requires_key_confirmation: bool = False
    base_url: str
    model: str
    available_models: List[str] = []
    model_limits: Dict[str, ModelLimitSummary] = Field(default_factory=dict)
    model_statuses: Dict[str, ModelStatusSummary] = Field(default_factory=dict)
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_price_per_million: Optional[float] = None
    output_price_per_million: Optional[float] = None
    is_active: bool
    enabled: bool


class ProviderUpdate(BaseModel):
    make_active: bool = False
    display_name: Optional[str] = Field(default=None, max_length=100)
    api_protocol: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    available_models: Optional[List[str]] = None
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_price_per_million: Optional[float] = None
    output_price_per_million: Optional[float] = None
    enabled: Optional[bool] = None

    @field_validator("input_price_per_million", "output_price_per_million")
    @classmethod
    def validate_price_per_million(cls, value: Optional[float]) -> Optional[float]:
        return _validated_price_per_million(value)


class ProviderCreate(BaseModel):
    make_active: bool = False
    display_name: str
    provider_name: Optional[str] = None
    api_protocol: Optional[str] = None
    provider_type: Optional[str] = None  # legacy alias
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    available_models: Optional[List[str]] = None
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_price_per_million: Optional[float] = None
    output_price_per_million: Optional[float] = None
    enabled: Optional[bool] = True

    @field_validator("input_price_per_million", "output_price_per_million")
    @classmethod
    def validate_price_per_million(cls, value: Optional[float]) -> Optional[float]:
        return _validated_price_per_million(value)


class SetActiveRequest(BaseModel):
    provider_name: str


class TestResult(BaseModel):
    success: bool
    message: str
    capability: Optional[str] = None
    provider_name: Optional[str] = None
    model: Optional[str] = None
    code: Optional[str] = None
    action: Optional[str] = None
    retryable: Optional[bool] = None
    upstream_status: Optional[int] = None
    upstream_code: Optional[str] = None


class ProviderConnectionRequest(BaseModel):
    api_protocol: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None


class ProviderProbeRequest(BaseModel):
    api_protocol: Optional[str] = None
    provider_type: Optional[str] = None  # legacy alias
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None


class RoutingOut(BaseModel):
    scenario: str
    label: str
    provider_name: Optional[str] = None
    model: Optional[str] = None


class RoutingUpdate(BaseModel):
    provider_name: Optional[str] = None
    model: Optional[str] = None


class ModelSearchRequest(BaseModel):
    api_protocol: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model_hint: Optional[str] = None


class ModelSearchResult(BaseModel):
    provider_name: str
    models: List[str]
    recommended_models: List[str] = []


class SearchSettingsOut(BaseModel):
    enabled: bool
    coach_web_search_enabled: bool = True
    default_mode: str
    provider: str
    tavily_api_key_masked: str = ""
    provider_api_keys_masked: dict[str, List[str]] = {}
    tavily_search_depth: str
    tavily_max_results: int
    tavily_chunks_per_source: int
    tavily_include_answer: bool
    tavily_include_raw_content: bool
    timeout_seconds: float
    fallback_enabled: bool
    updated_at: Optional[str] = None


class SearchSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    coach_web_search_enabled: Optional[bool] = None
    default_mode: Optional[str] = None
    provider: Optional[str] = None
    tavily_api_key: Optional[str] = None
    provider_api_keys: Optional[dict[str, Optional[str | List[str]]]] = None
    tavily_search_depth: Optional[str] = None
    tavily_max_results: Optional[int] = None
    tavily_chunks_per_source: Optional[int] = None
    tavily_include_answer: Optional[bool] = None
    tavily_include_raw_content: Optional[bool] = None
    timeout_seconds: Optional[float] = None
    fallback_enabled: Optional[bool] = None

    @field_validator("tavily_max_results")
    @classmethod
    def clamp_tavily_max_results(cls, value: Optional[int]) -> Optional[int]:
        if value is None:
            return value
        return max(1, min(10, int(value)))

    @field_validator("tavily_chunks_per_source")
    @classmethod
    def clamp_tavily_chunks(cls, value: Optional[int]) -> Optional[int]:
        if value is None:
            return value
        return max(1, min(5, int(value)))

    @field_validator("timeout_seconds")
    @classmethod
    def clamp_timeout(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return value
        return max(2.0, min(30.0, float(value)))


class SearchTestRequest(BaseModel):
    query: Optional[str] = "Maieutor connectivity test"
    tavily_api_key: Optional[str] = None
    provider_api_keys: Optional[dict[str, Optional[str | List[str]]]] = None
    provider: Optional[str] = None


class SearchTestResult(BaseModel):
    success: bool
    message: str
    provider: str
    result_count: int = 0


# ---- Helpers ----

def mask_key(key: str) -> str:
    """将 API key 脱敏显示"""
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return key[:3] + "****" + key[-4:]


def _parse_available_models(raw: str | None, fallback_model: str = "") -> List[str]:
    models: List[str] = []
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                models = [str(m).strip() for m in parsed if str(m).strip()]
        except Exception:
            models = []
    if fallback_model and fallback_model not in models:
        models.insert(0, fallback_model)
    return list(dict.fromkeys(models))


def _dump_available_models(models: List[str], fallback_model: str = "") -> str:
    cleaned = [str(m).strip() for m in models if str(m).strip()]
    if fallback_model and fallback_model not in cleaned:
        cleaned.insert(0, fallback_model)
    return json.dumps(list(dict.fromkeys(cleaned)), ensure_ascii=False)


def _get_effective_values(row: AIProviderSetting) -> tuple[str, str, str]:
    env_attrs = _ENV_MAP.get(row.provider_name, (None, None, None))
    stored_key = user_provider_key(row)
    # API keys are user-owned. Do not fall back to .env here; otherwise a key
    # cleared in the UI can reappear as "configured" and still be used by tests.
    model = row.model or ""
    base_url = row.base_url or (getattr(settings, env_attrs[2], "") if env_attrs[2] else "")
    return stored_key, base_url, model


def _merge_available_models(
    current_raw: str | None,
    discovered: List[str],
    fallback_model: str = "",
) -> List[str]:
    merged = _parse_available_models(current_raw, fallback_model)
    for model in discovered:
        model = str(model).strip()
        if model and model not in merged:
            merged.append(model)
    return merged


def _connection_value(
    saved_value: str,
    submitted_value: Optional[str],
    *,
    use_saved_for_blank: bool = True,
) -> str:
    if submitted_value is None:
        return saved_value
    submitted = submitted_value.strip()
    if not use_saved_for_blank:
        return submitted
    return submitted or saved_value


def _fallback_models_for_catalog_error(exc: Exception, model_hint: str) -> Optional[List[str]]:
    """Return the configured model when a proxy lacks a model catalog endpoint."""
    hint = (model_hint or "").strip()
    if not hint:
        return None
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (404, 405, 501):
            return [hint]
    return None


def _normalize_provider_name(raw_name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_name.strip().lower())
    name = re.sub(r"-+", "-", name).strip("-")
    return name


def _request_api_protocol(
    api_protocol: Optional[str],
    legacy_provider_type: Optional[str] = None,
    *,
    provider_name: str = "",
    base_url: str = "",
    model: str = "",
) -> str:
    return normalize_api_protocol(
        api_protocol or legacy_provider_type,
        provider_name=provider_name,
        base_url=base_url,
        model=model,
    )


def _probe_provider_name(api_protocol: str) -> str:
    protocol = normalize_api_protocol(api_protocol)
    return {
        CHAT_COMPLETIONS: "chat-completions-probe",
        RESPONSES: "responses-probe",
        MESSAGES: "messages-probe",
        GEMINI_GENERATE_CONTENT: "gemini-probe",
    }[protocol]


async def _unique_provider_name(db: AsyncSession, user_id: int, base_name: str) -> str:
    name = (base_name or "custom")[:50]
    if not name:
        name = "custom"

    await db.execute(select(User.id).where(User.id == user_id).with_for_update())
    result = await db.execute(
        select(AIProviderSetting.provider_name).where(AIProviderSetting.user_id == user_id)
    )
    existing = {row[0] for row in result.all()}

    if name not in existing:
        return name

    suffix = 2
    while True:
        candidate = f"{name[:46]}-{suffix}" if len(name) > 46 else f"{name}-{suffix}"
        if candidate not in existing:
            return candidate
        suffix += 1


async def _make_active(db: AsyncSession, row: AIProviderSetting) -> None:
    """Switch the account default in the same transaction as the connection save."""
    with db.no_autoflush:
        await db.execute(select(User.id).where(User.id == row.user_id).with_for_update())
        await db.execute(
            update(AIProviderSetting)
            .where(AIProviderSetting.user_id == row.user_id)
            .values(is_active=(AIProviderSetting.provider_name == row.provider_name))
        )
    row.is_active = True


def _to_out(
    row: AIProviderSetting,
    *,
    model_limits: Optional[Dict[str, ModelLimitSummary]] = None,
    model_statuses: Optional[Dict[str, ModelStatusSummary]] = None,
) -> ProviderOut:
    api_key, base_url, model = _get_effective_values(row)
    available_models = _parse_available_models(row.available_models, model)
    return ProviderOut(
        provider_name=row.provider_name,
        display_name=row.display_name,
        api_protocol=normalize_api_protocol(
            getattr(row, "api_protocol", None),
            provider_name=row.provider_name,
            base_url=base_url or "",
            model=model or "",
        ),
        api_key_masked=mask_key(api_key or ""),
        requires_key_confirmation=bool(row.api_key) and getattr(row, "credential_source", None) != "user",
        base_url=base_url or "",
        model=model or "",
        available_models=available_models,
        model_limits=model_limits or {},
        model_statuses=model_statuses or {},
        max_context_tokens=row.max_context_tokens,
        max_output_tokens=row.max_output_tokens,
        input_price_per_million=row.input_price_per_million,
        output_price_per_million=row.output_price_per_million,
        is_active=bool(row.is_active),
        enabled=bool(row.enabled),
    )


async def _load_provider_model_preferences(
    db: AsyncSession,
    user_id: int,
    provider_name: Optional[str] = None,
) -> tuple[Dict[str, Dict[str, ModelLimitSummary]], Dict[str, Dict[str, ModelStatusSummary]]]:
    query = select(AIModelPreference).where(AIModelPreference.user_id == user_id)
    if provider_name is not None:
        query = query.where(AIModelPreference.provider_name == provider_name)
    pref_rows = (await db.scalars(query)).all()
    limits_grouped: Dict[str, Dict[str, ModelLimitSummary]] = {}
    statuses_grouped: Dict[str, Dict[str, ModelStatusSummary]] = {}
    for pref in pref_rows:
        if pref.max_context_tokens is not None or pref.max_output_tokens is not None:
            limits_grouped.setdefault(pref.provider_name, {})[pref.model] = ModelLimitSummary(
                max_context_tokens=pref.max_context_tokens,
                max_output_tokens=pref.max_output_tokens,
            )
        if pref.availability_status in ("available", "unavailable"):
            statuses_grouped.setdefault(pref.provider_name, {})[pref.model] = ModelStatusSummary(
                status=pref.availability_status,
                reason=pref.availability_reason,
                checked_at=to_utc_iso(pref.availability_checked_at) if pref.availability_checked_at else None,
            )
    return limits_grouped, statuses_grouped


async def _load_provider_model_limits(
    db: AsyncSession,
    user_id: int,
    provider_name: Optional[str] = None,
) -> Dict[str, Dict[str, ModelLimitSummary]]:
    limits_grouped, _ = await _load_provider_model_preferences(db, user_id, provider_name)
    return limits_grouped


def _search_settings_to_out(row: AISearchSettings | None) -> SearchSettingsOut:
    data = search_settings_to_dict(row)
    data.pop("tavily_api_key", None)
    data.pop("provider_api_keys", None)
    return SearchSettingsOut(**data)


def _clamp_token_limit(value: Optional[int], *, low: int = 1, high: int = 1_000_000) -> Optional[int]:
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return max(low, min(high, number))


async def _fetch_model_catalog(
    api_protocol: str,
    api_key: str,
    base_url: str,
    model_hint: str = "",
    *, metadata_out: dict[str, dict[str, int]] | None = None,
    used_fallback_out: dict[str, bool] | None = None,
) -> List[str]:
    protocol = normalize_api_protocol(api_protocol)

    timeout = httpx.Timeout(12.0, connect=5.0)
    try:
        async with create_ai_http_client(timeout=timeout) as client:
            if protocol == MESSAGES:
                root = (base_url or "https://api.anthropic.com").rstrip("/")
                if root.endswith("/v1/messages"):
                    root = root[: -len("/messages")]
                url = f"{root}/v1/models" if not root.endswith("/v1") else f"{root}/models"
                res = await client.get(
                    url,
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
                res.raise_for_status()
                data = res.json()
                raw_items = data.get("data") or data.get("models") or []
                if metadata_out is not None:
                    from app.ai.model_catalog import parse_vendor_capabilities
                    metadata_out.update(parse_vendor_capabilities(raw_items))
                models = [
                    str(item.get("id") or item.get("name") or "").strip()
                    for item in raw_items
                    if isinstance(item, dict)
                ]
                return [m for m in models if m]

            if protocol == GEMINI_GENERATE_CONTENT:
                root = urlsplit(gemini_api_root(base_url))
                url = root._replace(path=root.path + "/models").geturl()
                res = await client.get(url, headers={"x-goog-api-key": api_key})
                res.raise_for_status()
                data = res.json()
                raw_items = data.get("models") or []
                if metadata_out is not None:
                    from app.ai.model_catalog import parse_vendor_capabilities
                    metadata_out.update(parse_vendor_capabilities(raw_items))
                models = []
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "").strip()
                    if name.startswith("models/"):
                        name = name.split("/", 1)[1]
                    supported = item.get("supportedGenerationMethods") or []
                    if not supported or "generateContent" in supported:
                        models.append(name)
                return [m for m in models if m]

            root = (base_url or "https://api.openai.com/v1").rstrip("/")
            if root.endswith("/chat/completions"):
                root = root[: -len("/chat/completions")]
            elif root.endswith("/responses"):
                root = root[: -len("/responses")]
            url = root if root.endswith("/models") else f"{root}/models"
            res = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
            res.raise_for_status()
            data = res.json()
            raw_items = data.get("data") or data.get("models") or []
            if metadata_out is not None:
                from app.ai.model_catalog import parse_vendor_capabilities
                metadata_out.update(parse_vendor_capabilities(raw_items))
            models = [
                str(item.get("id") or item.get("name") or "").strip()
                for item in raw_items
                if isinstance(item, dict)
            ]
            if not models and model_hint:
                if used_fallback_out is not None:
                    used_fallback_out["used"] = True
                models = [model_hint]
            return [m for m in models if m]
    except Exception as exc:
        fallback = _fallback_models_for_catalog_error(exc, model_hint)
        if fallback:
            if used_fallback_out is not None:
                used_fallback_out["used"] = True
            return fallback
        raise


# ---- Default seed data ----

DEFAULT_PROVIDERS = [
    {
        "provider_name": "deepseek",
        "display_name": "DeepSeek",
        "api_protocol": CHAT_COMPLETIONS,
        "base_url": "https://api.deepseek.com/v1",
        "model": "",
    },
    {
        "provider_name": "openai",
        "display_name": "ChatGPT / OpenAI",
        "api_protocol": RESPONSES,
        "base_url": "https://api.openai.com/v1",
        "model": "",
    },
    {
        "provider_name": "claude",
        "display_name": "Claude",
        "api_protocol": MESSAGES,
        "base_url": "https://api.anthropic.com",
        "model": "",
    },
    {
        "provider_name": "gemini",
        "display_name": "Gemini",
        "api_protocol": GEMINI_GENERATE_CONTENT,
        "base_url": "",
        "model": "",
    },
    {
        "provider_name": "qwen",
        "display_name": "通义千问 (Qwen)",
        "api_protocol": CHAT_COMPLETIONS,
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "",
    },
]

ROUTING_SCENARIOS = {
    "chat_main": "主对话",
    "conversation_digest": "对话摘要与记忆整理",
    "wrong_detect": "错题检测",
    "memory_extract": "记忆提炼",
    "reflection": "学习反思",
    "material_analyze": "资料分析",
    "vision_fallback": "识图兜底 (纯文本主模型)",
    "pdf_ocr": "PDF 视觉识别 (OCR)",
    "output_evaluate": "输出评估",
    "review": "复习评估",
    "note_metadata": "笔记元信息",
    "motivation": "今日激励",
}

# Map provider_name -> (env_key_attr, env_model_attr, env_base_url_attr)
_ENV_MAP = {
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL"),
    "claude": ("CLAUDE_API_KEY", "CLAUDE_MODEL", "CLAUDE_BASE_URL"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_MODEL", None),
    "qwen": ("QWEN_API_KEY", "QWEN_MODEL", "QWEN_BASE_URL"),
}


async def seed_user_providers(db: AsyncSession, user_id: int):
    """Create empty user-owned settings; server credentials are never inherited."""
    result = await db.execute(
        select(AIProviderSetting).where(AIProviderSetting.user_id == user_id)
    )
    existing = {row.provider_name for row in result.scalars().all()}

    for prov in DEFAULT_PROVIDERS:
        if prov["provider_name"] in existing:
            continue

        model = prov["model"]
        base_url = prov["base_url"]

        # 如果 .env 中配置了 DEFAULT_AI_PROVIDER，标记为 active
        is_active = (prov["provider_name"] == settings.DEFAULT_AI_PROVIDER)

        row = AIProviderSetting(
            user_id=user_id,
            provider_name=prov["provider_name"],
            display_name=prov["display_name"],
            api_protocol=prov["api_protocol"],
            api_key="",
            credential_source="user",
            base_url=base_url or prov["base_url"],
            model=model,
            available_models=_dump_available_models([], model),
            is_active=is_active,
            enabled=True,
        )
        db.add(row)

    await db.commit()

    # 确保场景路由配置存在（默认跟随当前激活提供商）
    route_result = await db.execute(
        select(AIRoutingSetting).where(AIRoutingSetting.user_id == user_id)
    )
    existing_routes = {r.scenario for r in route_result.scalars().all()}
    for scenario in ROUTING_SCENARIOS.keys():
        if scenario in existing_routes:
            continue
        db.add(AIRoutingSetting(user_id=user_id, scenario=scenario, provider_name=None))
    await db.commit()
    print(f"[OK] AI 提供商默认配置已就绪 (user_id={user_id})")


# Keep backward-compatible name for startup seeding
async def seed_default_providers(db: AsyncSession):
    """Legacy startup seed - now a no-op since providers are seeded per-user."""
    pass


# ---- Endpoints ----

@router.get("/", response_model=List[ProviderOut])
async def list_providers(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出所有 AI 提供商（API key 脱敏）"""
    result = await db.execute(
        select(AIProviderSetting)
        .where(AIProviderSetting.user_id == current_user.id)
        .order_by(AIProviderSetting.id)
    )
    rows = result.scalars().all()
    limits_by_provider, statuses_by_provider = await _load_provider_model_preferences(db, current_user.id)
    return [
        _to_out(
            r,
            model_limits=limits_by_provider.get(r.provider_name),
            model_statuses=statuses_by_provider.get(r.provider_name),
        )
        for r in rows
    ]


@router.get("/search", response_model=SearchSettingsOut)
async def get_web_search_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    row = await get_or_create_search_settings(db, current_user.id)
    return _search_settings_to_out(row)


@router.put("/search", response_model=SearchSettingsOut)
async def put_web_search_settings(
    body: SearchSettingsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_not_locked_demo_account(current_user, "修改联网搜索配置")
    patch = body.model_dump(exclude_unset=True)
    if "tavily_api_key" in patch and patch["tavily_api_key"] is None:
        patch.pop("tavily_api_key")
    if "provider_api_keys" in patch and patch["provider_api_keys"] is None:
        patch.pop("provider_api_keys")
    row_data = await update_search_settings(db, current_user.id, patch)
    await db.commit()
    row_data.pop("tavily_api_key", None)
    row_data.pop("provider_api_keys", None)
    return SearchSettingsOut(**row_data)


@router.post("/search/test", response_model=SearchTestResult)
async def test_web_search_settings(
    body: Optional[SearchTestRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_not_locked_demo_account(current_user, "测试联网搜索配置")
    from app.services.search_settings_service import SEARCH_KEY_PROVIDERS, parse_api_key_list

    row = await get_or_create_search_settings(db, current_user.id)
    data = search_settings_to_dict(row)
    merged_keys = {pid: list(keys) for pid, keys in (data.get("provider_api_keys") or {}).items()}
    if body and body.tavily_api_key is not None:
        parsed_tavily = parse_api_key_list(body.tavily_api_key)
        if parsed_tavily:
            merged_keys["tavily"] = parsed_tavily
        else:
            merged_keys.pop("tavily", None)
    if body and isinstance(body.provider_api_keys, dict):
        for pid, raw_val in body.provider_api_keys.items():
            if pid not in SEARCH_KEY_PROVIDERS or raw_val is None:
                continue
            parsed = parse_api_key_list(raw_val)
            if parsed:
                merged_keys[pid] = parsed
            else:
                merged_keys.pop(pid, None)
    data["provider_api_keys"] = merged_keys
    data["tavily_api_key"] = "\n".join(merged_keys.get("tavily", []))
    if body and body.provider is not None:
        data["provider"] = body.provider
    data["enabled"] = bool(merged_keys.get("tavily"))
    data["fallback_enabled"] = True
    normalized = normalize_search_settings(data)
    try:
        results = await search_web(
            (body.query if body else None) or "Maieutor connectivity test",
            limit=min(int(normalized["tavily_max_results"] or 5), 5),
            settings=SearchProviderSettings(**{key: value for key, value in normalized.items() if key in SearchProviderSettings.__dataclass_fields__}),
        )
        provider = results[0].source_provider if results else normalized["provider"]
        return SearchTestResult(
            success=bool(results),
            message=f"搜索连接成功，返回 {len(results)} 条结果。" if results else "搜索完成，但没有返回结果。",
            provider=provider,
            result_count=len(results),
        )
    except Exception as exc:
        return SearchTestResult(
            success=False,
            message=f"搜索连接失败：{format_ai_provider_error(exc)}",
            provider=normalized["provider"],
            result_count=0,
        )


_OFFICIAL_PROTOCOL_URLS = {
    CHAT_COMPLETIONS: "https://api.openai.com/v1",
    RESPONSES: "https://api.openai.com/v1",
    MESSAGES: "https://api.anthropic.com",
    GEMINI_GENERATE_CONTENT: "https://generativelanguage.googleapis.com/v1beta",
}


def _same_effective_base_url(api_protocol: str, saved_base_url: str, effective_base_url: str) -> bool:
    saved = (saved_base_url or "").strip().rstrip("/")
    effective = (effective_base_url or "").strip().rstrip("/")
    if not saved:
        saved = _OFFICIAL_PROTOCOL_URLS.get(api_protocol, "").rstrip("/")
    return saved == effective


def _url_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80 if scheme == "http" else None)
    return (scheme, host, port)


class ToolRouterOut(BaseModel):
    enabled: bool = False
    base_url: Optional[str] = None
    api_key_masked: str = ""
    has_api_key: bool = False
    model: Optional[str] = None
    protocol: str = "systemone"
    retries: int = 2
    provider_name: Optional[str] = None


class ToolRouterUpdate(BaseModel):
    enabled: bool
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    provider_name: Optional[str] = None


class ToolRouterTestRequest(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


def _tool_router_out(row: Optional[AIToolRouterSetting]) -> ToolRouterOut:
    raw_key = decrypt_secret(row.api_key) if row and row.api_key else ""
    return ToolRouterOut(
        enabled=bool(row and row.enabled),
        base_url=(row.base_url or None) if row else None,
        api_key_masked=mask_key(raw_key),
        has_api_key=bool(raw_key),
        model=(row.model or None) if row else None,
        protocol="systemone",
        retries=2,
        provider_name=(row.provider_name or None) if row else None,
    )


# Registered before `/{provider_name}` so `PUT /tool-router` is never shadowed.
@router.get('/tool-router', response_model=ToolRouterOut)
async def get_tool_router(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    row = await db.scalar(select(AIToolRouterSetting).where(AIToolRouterSetting.user_id == current_user.id))
    return _tool_router_out(row)


@router.put('/tool-router', response_model=ToolRouterOut)
async def update_tool_router(
    body: ToolRouterUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_not_locked_demo_account(current_user, "修改工具路由配置")
    base_url = (body.base_url or '').strip() or None
    new_key = (body.api_key or '').strip()
    provider_name = (body.provider_name or '').strip().lower() or None
    model = (body.model or '').strip() or None
    if model and len(model) > 255:
        raise HTTPException(status_code=422, detail='JEV 模型 ID 长度不能超过 255 个字符')

    row = await db.scalar(select(AIToolRouterSetting).where(
        AIToolRouterSetting.user_id == current_user.id).with_for_update())

    legacy_provider_mode = bool(provider_name and base_url is None and not new_key)
    if legacy_provider_mode:
        if body.enabled:
            if not model:
                raise HTTPException(status_code=422, detail='启用 JEV 路由前请填写 JEV 模型 ID')
            provider = await db.scalar(select(AIProviderSetting).where(
                AIProviderSetting.user_id == current_user.id,
                AIProviderSetting.provider_name == provider_name,
            ))
            if not provider or not provider.enabled or not user_provider_key(provider):
                raise HTTPException(status_code=400, detail='JEV 路由连接不可用，请先启用并配置 API Key')
        if row is None:
            row = AIToolRouterSetting(user_id=current_user.id)
            db.add(row)
        row.enabled = body.enabled
        row.provider_name = provider_name
        row.model = model
        await db.commit()
        return _tool_router_out(row)

    existing_key = decrypt_secret(row.api_key) if row and row.api_key else ""
    existing_url = (row.base_url or "").strip() if row else ""
    validated_url: Optional[str] = None
    if base_url:
        try:
            validated_url = await validate_ai_provider_url(base_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc) or 'Base URL 不合法')

    origin_changed = bool(
        validated_url and existing_url and _url_origin(validated_url) != _url_origin(existing_url)
    )
    if origin_changed and existing_key and not new_key:
        if body.enabled:
            raise HTTPException(status_code=400, detail='服务地址已更换，请输入该地址对应的 API Key')
        existing_key = ""

    effective_key = new_key or existing_key
    if body.enabled:
        if not validated_url or not effective_key or not model:
            raise HTTPException(status_code=422, detail='启用 JEV 路由前请填写 Base URL、API Key 和 JEV 模型 ID')

    if row is None:
        row = AIToolRouterSetting(user_id=current_user.id)
        db.add(row)
    row.enabled = body.enabled
    row.base_url = validated_url
    if new_key:
        row.api_key = encrypt_secret(new_key)
    elif origin_changed:
        row.api_key = None
    row.model = model
    row.provider_name = None
    await db.commit()
    return _tool_router_out(row)


@router.post('/tool-router/test', response_model=TestResult)
async def test_tool_router(
    body: Optional[ToolRouterTestRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """测试 JEV System One / Decisions API 连通性与返回协议。"""
    ensure_not_locked_demo_account(current_user, "测试工具路由连接")
    from app.services.ai_tool_router import DEFAULT_JEV_MODEL, test_jev_connection

    row = await db.scalar(select(AIToolRouterSetting).where(AIToolRouterSetting.user_id == current_user.id))
    existing_url = (row.base_url or "").strip() if row else ""
    existing_key = decrypt_secret(row.api_key) if row and row.api_key else ""

    base_url = ((body.base_url if body else None) or existing_url).strip()
    new_key = ((body.api_key if body else None) or "").strip()
    model = ((body.model if body else None) or (row.model if row else None) or DEFAULT_JEV_MODEL).strip()

    if not base_url:
        return TestResult(success=False, message='请先填写 JEV Base URL', model=model)
    try:
        validated_url = await validate_ai_provider_url(base_url)
    except ValueError as exc:
        return TestResult(success=False, message=str(exc) or 'Base URL 不合法', model=model)

    if existing_url and existing_key and _url_origin(validated_url) != _url_origin(existing_url) and not new_key:
        return TestResult(success=False, message='服务地址已更换，请输入该地址对应的 API Key', model=model)

    effective_key = new_key or existing_key
    if not effective_key:
        return TestResult(success=False, message='请先输入 JEV API Key', model=model)

    try:
        ok, message, resolved_model = await test_jev_connection(
            base_url=validated_url,
            api_key=effective_key,
            model=model,
        )
        return TestResult(success=ok, message=message, model=resolved_model)
    except Exception as exc:
        failure = classify_ai_failure(exc)
        return TestResult(
            success=False,
            message=format_ai_provider_error(exc),
            model=model,
            code=failure.code,
            action=failure.action,
            retryable=failure.retryable,
            upstream_status=failure.upstream_status,
            upstream_code=failure.upstream_code,
        )


@router.post("/probe/models", response_model=ModelSearchResult)
async def probe_provider_models(
    body: ProviderProbeRequest,
    current_user: User = Depends(get_current_user),
):
    """在保存供应商前，用临时配置查询模型列表，不写入数据库。"""
    ensure_not_locked_demo_account(current_user, "探测模型连接")
    api_key = (body.api_key or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="请先填写 API Key")

    api_protocol = _request_api_protocol(body.api_protocol, body.provider_type)
    provider_name = _probe_provider_name(api_protocol)
    model_hint = (body.model or "").strip()
    try:
        base_url = await validate_ai_provider_url(body.base_url)
        models = await _fetch_model_catalog(api_protocol, api_key, base_url, model_hint)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="搜索模型失败，请检查服务地址和密钥")

    cleaned = [str(model).strip() for model in models if str(model).strip()]
    cleaned = list(dict.fromkeys(cleaned))
    return ModelSearchResult(provider_name=provider_name, models=cleaned, recommended_models=recommended_in_catalog(cleaned))


@router.post("/probe/test", response_model=TestResult)
async def probe_provider_connection(
    body: ProviderProbeRequest,
    current_user: User = Depends(get_current_user),
):
    """在保存供应商前测试模型连通性，不写入数据库。"""
    ensure_not_locked_demo_account(current_user, "探测模型连接")
    api_key = (body.api_key or "").strip()
    model = (body.model or "").strip()
    api_protocol = _request_api_protocol(body.api_protocol, body.provider_type)
    provider_name = _probe_provider_name(api_protocol)

    if not api_key:
        return TestResult(
            success=False,
            message="请先填写 API Key",
            capability="chat",
            provider_name=provider_name,
            model=model,
        )
    if not model:
        return TestResult(
            success=False,
            message="请先在 AI 设置中选择模型（可搜索模型列表或手动输入）",
            capability="chat",
            provider_name=provider_name,
            model=model,
        )

    try:
        base_url = await validate_ai_provider_url(body.base_url)
        from app.ai.factory import AIProviderFactory
        provider = AIProviderFactory.create_provider_from_settings(
            provider_name=provider_name,
            api_key=api_key,
            model=model,
            base_url=base_url,
            api_protocol=api_protocol,
        )
        response = await provider.chat(
            messages=[{"role": "user", "content": "Hi, reply with 'ok' only."}],
            temperature=0.0,
        )
        if response:
            return TestResult(
                success=True,
                message="Chat 连接成功。",
                capability="chat",
                provider_name=provider_name,
                model=model,
            )
        return TestResult(
            success=False,
            message="Chat 模型返回空响应",
            capability="chat",
            provider_name=provider_name,
            model=model,
        )
    except Exception as exc:
        failure = classify_ai_failure(exc)
        return TestResult(
            success=False,
            message=f"Chat 连接失败：{failure.message}",
            capability="chat",
            provider_name=provider_name,
            model=model,
            **failure.metadata(),
        )


class QuickConnectRequest(BaseModel):
    api_key: str
    base_url: Optional[str] = None
    provider_hint: Optional[str] = None
    model: Optional[str] = None


class QuickConnectResult(BaseModel):
    provider_name: str
    display_name: str
    api_protocol: str
    model: str
    models: List[str]
    recommended_models: List[str]
    detected: bool = True
    connected: bool = True
    # Deliberately never return an API Key or raw upstream response.


@router.post("/quick-connect", response_model=QuickConnectResult)
async def quick_connect_provider(
    body: QuickConnectRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Identify, verify, and atomically activate a user-owned AI provider."""
    ensure_not_locked_demo_account(current_user, "修改 AI 模型配置")
    from app.ai.quick_connect import detect_candidate, choose_chat_model
    from app.ai.factory import AIProviderFactory
    from app.ai.model_capability_store import persist_observations

    api_key = body.api_key.strip()
    if not api_key or len(api_key) > 2000:
        raise HTTPException(status_code=400, detail={
            'code': 'invalid_key', 'message': '请粘贴完整且有效的 API Key'})
    candidate = detect_candidate(api_key, base_url=(body.base_url or '').strip(),
                                 provider_hint=(body.provider_hint or '').strip())
    if candidate is None:
        raise HTTPException(status_code=400, detail={
            'code': 'unknown_provider', 'message': '无法确定 Key 的供应商，请在高级选项中选择供应商或填写 Base URL。'})
    base_url = await validate_ai_provider_url(candidate.base_url)
    protocols = [candidate.protocol]
    if candidate.name == 'custom':
        protocols += [MESSAGES, RESPONSES]
    selected_protocol = None
    models: List[str] = []
    selected_model = ''
    metadata: dict[str, dict[str, int]] = {}
    last_reason = '连接失败，请检查 Key 和 Base URL'
    for protocol in protocols:
        metadata = {}
        try:
            models = await _fetch_model_catalog(protocol, api_key, base_url,
                                                (body.model or '').strip(), metadata_out=metadata)
        except Exception as exc:
            last_reason = format_ai_provider_error(exc).replace(api_key, '[REDACTED]')
            continue
        cleaned = list(dict.fromkeys(item.strip() for item in models
                       if isinstance(item, str) and item.strip() and api_key not in item))
        selected_model = choose_chat_model(cleaned, body.model or '')
        if not selected_model:
            last_reason = '无法取得可用聊天模型，请在高级选项中填写模型名称后重试'
            continue
        try:
            provider = AIProviderFactory.create_provider_from_settings(
                provider_name=candidate.name, api_key=api_key, model=selected_model,
                base_url=base_url, api_protocol=protocol,
            )
            answer = await provider.chat(messages=[{'role': 'user', 'content': 'Reply with ok.'}],
                                         temperature=0.0)
            if not answer.strip():
                last_reason = '模型没有返回内容，请换个模型重试'
                continue
        except Exception as exc:
            last_reason = format_ai_provider_error(exc).replace(api_key, '[REDACTED]')
            continue
        selected_protocol = protocol
        models = cleaned
        break

    if selected_protocol is None:
        raise HTTPException(status_code=400, detail={
            'code': 'connection_failed', 'message': last_reason})

    name = await _unique_provider_name(db, current_user.id, candidate.name)
    row = AIProviderSetting(
        user_id=current_user.id,
        provider_name=name,
        display_name=candidate.display_name,
        api_protocol=selected_protocol,
        api_key=encrypt_secret(api_key),
        credential_source='user',
        base_url=base_url,
        model=selected_model,
        available_models=_dump_available_models(models, selected_model),
        is_active=True,
        enabled=True,
    )
    db.add(row)
    await _make_active(db, row)
    for model_name, observed in metadata.items():
        await persist_observations(db, base_url, model_name, observed, source='vendor')
    await db.commit()
    return QuickConnectResult(
        provider_name=name, display_name=candidate.display_name,
        api_protocol=selected_protocol, model=selected_model, models=models,
        recommended_models=recommended_in_catalog(models),
    )


@router.post("/", response_model=ProviderOut)
async def create_provider(
    body: ProviderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建自定义 AI 提供商（支持 OpenAI/Anthropic/Gemini）"""
    ensure_not_locked_demo_account(current_user, "新增 AI 模型配置")
    display_name = body.display_name.strip()
    if not display_name:
        raise HTTPException(status_code=400, detail="display_name 不能为空")

    api_protocol = _request_api_protocol(
        body.api_protocol,
        body.provider_type,
        base_url=body.base_url or "",
        model=body.model or "",
    )

    raw_name = (body.provider_name or display_name).strip()
    base_name = _normalize_provider_name(raw_name)
    base_url = await validate_ai_provider_url(body.base_url)
    provider_name = await _unique_provider_name(db, current_user.id, base_name)
    row = AIProviderSetting(
        user_id=current_user.id,
        provider_name=provider_name,
        display_name=display_name,
        api_protocol=api_protocol,
        api_key=encrypt_secret(body.api_key) if body.api_key else "",
        credential_source="user",
        base_url=base_url,
        model=body.model or "",
        available_models=_dump_available_models(body.available_models or [], body.model or ""),
        max_context_tokens=_clamp_token_limit(body.max_context_tokens, low=4000, high=2_000_000),
        max_output_tokens=_clamp_token_limit(body.max_output_tokens, low=1000, high=1_000_000),
        input_price_per_million=body.input_price_per_million,
        output_price_per_million=body.output_price_per_million,
        is_active=False,
        enabled=body.enabled if body.enabled is not None else True,
    )
    if body.make_active:
        if not row.enabled or not body.api_key or not row.model:
            raise HTTPException(status_code=400, detail="请先启用连接并配置 API Key 和模型")
        await _make_active(db, row)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.put("/{provider_name}", response_model=ProviderOut)
async def update_provider(
    provider_name: str,
    body: ProviderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    request: Request = None,
):
    """更新提供商设置（部分更新，仅非 None 字段）"""
    ensure_not_locked_demo_account(current_user, "修改 AI 模型配置")
    result = await db.execute(
        select(AIProviderSetting).where(
            AIProviderSetting.provider_name == provider_name,
            AIProviderSetting.user_id == current_user.id,
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="提供商不存在")

    saved_key, saved_base_url, _ = _get_effective_values(row)
    saved_protocol = normalize_api_protocol(
        getattr(row, "api_protocol", None),
        provider_name=row.provider_name,
        base_url=saved_base_url or "",
        model=row.model or "",
    )
    validated_new_url: Optional[str] = None
    origin_changed = False
    if body.base_url is not None:
        validated_new_url = await validate_ai_provider_url(body.base_url)
        origin_changed = bool(
            saved_base_url and validated_new_url and _url_origin(validated_new_url) != _url_origin(saved_base_url)
        )

    new_key = (body.api_key or "").strip() if body.api_key is not None else ""
    connection_changed = False
    if origin_changed and saved_key and not new_key:
        if body.make_active:
            raise HTTPException(
                status_code=400,
                detail=t("服务地址已更换，请重新输入该地址对应的 API Key", request_locale(request)),
            )
        row.api_key = ""
        row.credential_source = "user"
        connection_changed = True

    if body.display_name is not None:
        cleaned_display_name = body.display_name.strip()
        if not cleaned_display_name:
            raise HTTPException(status_code=400, detail="display_name 不能为空")
        row.display_name = cleaned_display_name
    if body.api_protocol is not None:
        next_protocol = _request_api_protocol(
            body.api_protocol,
            provider_name=row.provider_name,
            base_url=validated_new_url if validated_new_url is not None else row.base_url,
            model=body.model if body.model is not None else row.model,
        )
        if next_protocol != saved_protocol:
            connection_changed = True
        row.api_protocol = next_protocol
    if body.api_key is not None:
        if body.api_key != saved_key:
            connection_changed = True
        row.api_key = encrypt_secret(body.api_key) if body.api_key else ""
        row.credential_source = "user"
    if validated_new_url is not None:
        if validated_new_url.rstrip("/") != (saved_base_url or "").rstrip("/"):
            connection_changed = True
        row.base_url = validated_new_url
    if body.model is not None:
        row.model = body.model
        if row.available_models:
            row.available_models = _dump_available_models(
                _parse_available_models(row.available_models),
                body.model,
            )
    if body.available_models is not None:
        row.available_models = _dump_available_models(body.available_models, row.model or "")
    if "max_context_tokens" in body.model_fields_set:
        row.max_context_tokens = _clamp_token_limit(body.max_context_tokens, low=4000, high=2_000_000)
    if "max_output_tokens" in body.model_fields_set:
        row.max_output_tokens = _clamp_token_limit(body.max_output_tokens, low=1000, high=1_000_000)
    if "input_price_per_million" in body.model_fields_set:
        row.input_price_per_million = body.input_price_per_million
    if "output_price_per_million" in body.model_fields_set:
        row.output_price_per_million = body.output_price_per_million
    if body.enabled is not None:
        row.enabled = body.enabled

    if body.make_active:
        if not row.enabled or not user_provider_key(row) or not row.model:
            raise HTTPException(status_code=400, detail="请先启用连接并配置 API Key 和模型")
        await _make_active(db, row)

    if connection_changed:
        await clear_provider_availability(db, current_user.id, row.provider_name)

    if row.enabled and user_provider_key(row) and (row.model or "").strip():
        from app.services.ai_issue_service import recover_user_issues
        await recover_user_issues(db, current_user.id, provider_name=row.provider_name)

    await db.commit()
    await db.refresh(row)
    limits_by_provider, statuses_by_provider = await _load_provider_model_preferences(
        db, current_user.id, row.provider_name,
    )
    return _to_out(
        row,
        model_limits=limits_by_provider.get(row.provider_name),
        model_statuses=statuses_by_provider.get(row.provider_name),
    )


@router.post("/{provider_name}/models/search", response_model=ModelSearchResult)
async def search_provider_models(
    provider_name: str,
    body: ModelSearchRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    request: Request = None,
):
    """使用当前或临时 API 配置查询供应商可用模型。"""
    ensure_not_locked_demo_account(current_user, "测试或查询模型连接")
    result = await db.execute(
        select(AIProviderSetting).where(
            AIProviderSetting.provider_name == provider_name,
            AIProviderSetting.user_id == current_user.id,
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="提供商不存在")

    saved_key, saved_base_url, saved_model = _get_effective_values(row)
    submitted_key = (body.api_key or "").strip() if body.api_key is not None else ""
    api_key = _connection_value(saved_key, body.api_key, use_saved_for_blank=False)
    base_url = _connection_value(saved_base_url, body.base_url)
    model_hint = _connection_value(saved_model, body.model_hint)
    api_protocol = _request_api_protocol(
        body.api_protocol,
        provider_name=row.provider_name,
        base_url=base_url,
        model=model_hint,
    ) if body.api_protocol is not None else normalize_api_protocol(
        getattr(row, "api_protocol", None),
        provider_name=row.provider_name,
        base_url=base_url,
        model=model_hint,
    )

    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，无法搜索模型")

    try:
        base_url = await validate_ai_provider_url(base_url)
    except Exception:
        raise HTTPException(status_code=400, detail="搜索模型失败，请检查服务地址和密钥")

    if saved_key and not submitted_key and saved_base_url and _url_origin(base_url) != _url_origin(saved_base_url):
        raise HTTPException(
            status_code=400,
            detail=t("服务地址已更换，请重新输入该地址对应的 API Key", request_locale(request)),
        )

    saved_protocol = normalize_api_protocol(
        getattr(row, "api_protocol", None),
        provider_name=row.provider_name,
        base_url=saved_base_url,
        model=saved_model,
    )
    searching_saved_config = (
        not submitted_key
        and api_protocol == saved_protocol
        and _same_effective_base_url(saved_protocol, saved_base_url, base_url)
    )

    try:
        metadata: dict[str, dict[str, int]] = {}
        fallback_state: dict[str, bool] = {}
        discovered = await _fetch_model_catalog(
            api_protocol,
            api_key,
            base_url,
            model_hint,
            metadata_out=metadata,
            used_fallback_out=fallback_state,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail="搜索模型失败，请检查服务地址和密钥")

    models = list(dict.fromkeys(str(item).strip() for item in discovered if str(item).strip()))
    dirty_db = False
    if metadata:
        from app.ai.model_capability_store import persist_observations
        for model_id, observations in metadata.items():
            await persist_observations(db, base_url, model_id, observations, source='vendor')
        dirty_db = True
    if searching_saved_config and not fallback_state.get("used") and models:
        await reconcile_provider_catalog_availability(
            db,
            current_user.id,
            row.provider_name,
            _parse_available_models(row.available_models, saved_model),
            models,
        )
        dirty_db = True
    if dirty_db:
        await db.commit()
    return ModelSearchResult(provider_name=row.provider_name, models=models, recommended_models=recommended_in_catalog(models))


@router.delete("/{provider_name}")
async def delete_provider(
    provider_name: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """删除当前用户的 AI 提供商。"""
    ensure_not_locked_demo_account(current_user, "删除 AI 模型配置")
    result = await db.execute(
        select(AIProviderSetting).where(
            AIProviderSetting.provider_name == provider_name,
            AIProviderSetting.user_id == current_user.id,
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="提供商不存在")

    remaining_result = await db.execute(
        select(AIProviderSetting)
        .where(
            AIProviderSetting.user_id == current_user.id,
            AIProviderSetting.id != row.id,
        )
        .order_by(AIProviderSetting.id)
    )
    remaining = remaining_result.scalars().all()

    if remaining and (row.is_active or not any(provider.is_active for provider in remaining)):
        replacement = next((provider for provider in remaining if provider.enabled), remaining[0])
        for provider in remaining:
            provider.is_active = provider.id == replacement.id

    routing_result = await db.execute(
        select(AIRoutingSetting).where(
            AIRoutingSetting.user_id == current_user.id,
            AIRoutingSetting.provider_name == provider_name,
        )
    )
    for routing in routing_result.scalars().all():
        routing.provider_name = None

    try:
        # Persist route cleanup before deleting the referenced provider row. This
        # avoids FK failures on databases that enforce referential integrity.
        await db.execute(delete(AIModelPreference).where(
            AIModelPreference.user_id == current_user.id,
            AIModelPreference.provider_name == provider_name,
        ))
        jev = await db.scalar(select(AIToolRouterSetting).where(
            AIToolRouterSetting.user_id == current_user.id,
            AIToolRouterSetting.provider_name == provider_name,
        ))
        if jev and not (jev.base_url and jev.api_key):
            jev.enabled = False
            jev.provider_name = None
            jev.model = None
        await db.flush()
        await db.delete(row)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="删除失败：该供应商仍被其他配置引用")
    return {"ok": True}


@router.post("/active", response_model=ProviderOut)
async def set_active_provider(
    body: SetActiveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """设置当前激活的提供商（单选）"""
    ensure_not_locked_demo_account(current_user, "切换默认 AI 模型连接")
    # 验证目标存在
    result = await db.execute(
        select(AIProviderSetting).where(
            AIProviderSetting.provider_name == body.provider_name,
            AIProviderSetting.user_id == current_user.id,
        )
    )
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="提供商不存在")

    await _make_active(db, target)
    if target.enabled and user_provider_key(target) and (target.model or "").strip():
        from app.services.ai_issue_service import recover_user_issues
        await recover_user_issues(db, current_user.id)
    await db.commit()
    await db.refresh(target)
    limits_by_provider, statuses_by_provider = await _load_provider_model_preferences(
        db, current_user.id, target.provider_name,
    )
    return _to_out(
        target,
        model_limits=limits_by_provider.get(target.provider_name),
        model_statuses=statuses_by_provider.get(target.provider_name),
    )


@router.post("/test/{provider_name}", response_model=TestResult)
async def test_provider(
    provider_name: str,
    body: Optional[ProviderConnectionRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    request: Request = None,
):
    """测试提供商连通性"""
    ensure_not_locked_demo_account(current_user, "测试 AI 模型连接")
    result = await db.execute(
        select(AIProviderSetting).where(
            AIProviderSetting.provider_name == provider_name,
            AIProviderSetting.user_id == current_user.id,
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="提供商不存在")

    saved_key, saved_base_url, saved_model = _get_effective_values(row)
    submitted_key = (body.api_key or "").strip() if body and body.api_key is not None else ""
    api_key = _connection_value(
        saved_key,
        body.api_key if body else None,
        use_saved_for_blank=False,
    )
    base_url = _connection_value(saved_base_url, body.base_url if body else None)
    model = _connection_value(saved_model, body.model if body else None)
    api_protocol = _request_api_protocol(
        body.api_protocol if body else None,
        provider_name=row.provider_name,
        base_url=base_url,
        model=model,
    ) if body and body.api_protocol is not None else normalize_api_protocol(
        getattr(row, "api_protocol", None),
        provider_name=row.provider_name,
        base_url=base_url,
        model=model,
    )

    if not api_key:
        return TestResult(success=False, message="API Key 未配置", capability="chat", provider_name=row.provider_name, model=model)
    if not (model or "").strip():
        return TestResult(success=False, message="请先在 AI 设置中选择模型", capability="chat", provider_name=row.provider_name, model=model)

    try:
        base_url = await validate_ai_provider_url(base_url)
    except Exception as e:
        failure = classify_ai_failure(e)
        return TestResult(
            success=False,
            message=f"Chat 连接失败：{failure.message}",
            capability="chat",
            provider_name=row.provider_name,
            model=model,
            **failure.metadata(),
        )

    if saved_key and not submitted_key and saved_base_url and _url_origin(base_url) != _url_origin(saved_base_url):
        return TestResult(
            success=False,
            message=t("服务地址已更换，请重新输入该地址对应的 API Key", request_locale(request)),
            capability="chat",
            provider_name=row.provider_name,
            model=model,
        )

    saved_protocol = normalize_api_protocol(
        getattr(row, "api_protocol", None),
        provider_name=row.provider_name,
        base_url=saved_base_url,
        model=saved_model,
    )
    testing_saved_config = (
        not submitted_key
        and api_protocol == saved_protocol
        and _same_effective_base_url(saved_protocol, saved_base_url, base_url)
    )

    try:
        from app.ai.factory import AIProviderFactory
        provider = AIProviderFactory.create_provider_from_settings(
            provider_name=row.provider_name,
            api_key=api_key,
            model=model,
            base_url=base_url,
            api_protocol=api_protocol,
        )
        response = await provider.chat(
            messages=[{"role": "user", "content": "Hi, reply with 'ok' only."}],
            temperature=0.0,
        )
        if response:
            if testing_saved_config:
                await record_model_availability(
                    db, current_user.id, row.provider_name, model, available=True,
                )
                await db.commit()
            return TestResult(success=True, message=f"{api_protocol} 连接成功。", capability="chat", provider_name=row.provider_name, model=model)
        if testing_saved_config:
            await record_model_availability(
                db, current_user.id, row.provider_name, model, available=False, reason="empty_response",
            )
            await db.commit()
        return TestResult(
            success=False,
            message="Chat 模型返回空响应",
            capability="chat",
            provider_name=row.provider_name,
            model=model,
            code="empty_response",
        )
    except Exception as e:
        failure = classify_ai_failure(e)
        if testing_saved_config and should_mark_model_unavailable(failure.code, explicit_test=True):
            await record_model_availability(
                db, current_user.id, row.provider_name, model, available=False, reason=failure.code,
            )
            await db.commit()
        return TestResult(
            success=False,
            message=f"Chat 连接失败：{failure.message}",
            capability="chat",
            provider_name=row.provider_name,
            model=model,
            **failure.metadata(),
        )


# A model's context window is NOT a property of the shared API connection.
# A per-user, per-provider, per-model override is kept separate from vendor
# capability observations and from the provider's default model selection.
class ModelLimitOut(BaseModel):
    model: str
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    detected_context_tokens: Optional[int] = None
    detected_output_tokens: Optional[int] = None
    context_source: str = 'default'
    output_source: str = 'default'


class ModelLimitUpdate(BaseModel):
    max_context_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None

    @field_validator('max_context_tokens')
    @classmethod
    def valid_context(cls, value):
        if value is not None and not 4000 <= value <= 2_000_000:
            raise ValueError('上下文上限需在 4000～2000000 之间')
        return value

    @field_validator('max_output_tokens')
    @classmethod
    def valid_output(cls, value):
        if value is not None and not 1000 <= value <= 1_000_000:
            raise ValueError('输出上限需在 1000～1000000 之间')
        return value


async def _owned_model_settings(db, user_id: int, provider_name: str, model: str):
    provider = await db.scalar(select(AIProviderSetting).where(
        AIProviderSetting.user_id == user_id,
        AIProviderSetting.provider_name == provider_name.lower(),
    ))
    if provider is None:
        raise HTTPException(status_code=404, detail='连接不存在')
    model = model.strip()
    if not model or len(model) > 255:
        raise HTTPException(status_code=422, detail='请输入有效模型 ID')
    preference = await db.scalar(select(AIModelPreference).where(
        AIModelPreference.user_id == user_id,
        AIModelPreference.provider_name == provider.provider_name,
        AIModelPreference.model == model,
    ))
    return provider, preference, model


async def _model_limit_output(db, provider, preference, model: str) -> ModelLimitOut:
    from app.ai.model_capability_store import read_profile
    profile = await read_profile(db, provider.base_url or '', model)
    return ModelLimitOut(
        model=model,
        max_context_tokens=preference.max_context_tokens if preference else None,
        max_output_tokens=preference.max_output_tokens if preference else None,
        detected_context_tokens=profile.context_window if profile.sources.get('context_window') != 'default' else None,
        detected_output_tokens=profile.max_output if profile.sources.get('max_output') != 'default' else None,
        context_source=profile.sources.get('context_window', 'default'),
        output_source=profile.sources.get('max_output', 'default'),
    )


@router.get('/{provider_name}/model-limits', response_model=ModelLimitOut)
async def get_model_limits(
    provider_name: str,
    model: str = Query(min_length=1, max_length=255),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    provider, preference, model = await _owned_model_settings(db, current_user.id, provider_name, model)
    return await _model_limit_output(db, provider, preference, model)


@router.put('/{provider_name}/model-limits', response_model=ModelLimitOut)
async def update_model_limits(
    provider_name: str,
    body: ModelLimitUpdate,
    model: str = Query(min_length=1, max_length=255),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_not_locked_demo_account(current_user, "修改模型上下文配置")
    provider, preference, model = await _owned_model_settings(db, current_user.id, provider_name, model)
    if preference is None:
        preference = AIModelPreference(user_id=current_user.id, provider_name=provider.provider_name, model=model)
        db.add(preference)
    preference.max_context_tokens = body.max_context_tokens
    preference.max_output_tokens = body.max_output_tokens
    await db.commit()
    return await _model_limit_output(db, provider, preference, model)


@router.get("/routing", response_model=List[RoutingOut])
async def list_routing(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """读取各场景 AI 路由（provider_name 为空表示跟随全局激活）。"""
    result = await db.execute(
        select(AIRoutingSetting)
        .where(AIRoutingSetting.user_id == current_user.id)
        .order_by(AIRoutingSetting.id)
    )
    rows = {r.scenario: r for r in result.scalars().all()}

    out: List[RoutingOut] = []
    for scenario, label in ROUTING_SCENARIOS.items():
        row = rows.get(scenario)
        out.append(
            RoutingOut(
                scenario=scenario,
                label=label,
                provider_name=(row.provider_name if row else None),
                model=(row.model if row else None),
            )
        )
    return out


@router.put("/routing/{scenario}", response_model=RoutingOut)
async def update_routing(
    scenario: str,
    body: RoutingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """更新单个场景的 AI 路由。provider_name 为 null 表示跟随全局。"""
    ensure_not_locked_demo_account(current_user, "修改 AI 场景路由")
    if scenario not in ROUTING_SCENARIOS:
        raise HTTPException(status_code=404, detail="场景不存在")

    provider_name = (body.provider_name or "").strip().lower() or None
    model = (body.model or "").strip() or None
    if provider_name is not None:
        provider_result = await db.execute(
            select(AIProviderSetting).where(
                AIProviderSetting.provider_name == provider_name,
                AIProviderSetting.user_id == current_user.id,
            )
        )
        provider = provider_result.scalar_one_or_none()
        if not provider:
            raise HTTPException(status_code=404, detail="提供商不存在")

    result = await db.execute(
        select(AIRoutingSetting).where(
            AIRoutingSetting.scenario == scenario,
            AIRoutingSetting.user_id == current_user.id,
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        row = AIRoutingSetting(user_id=current_user.id, scenario=scenario, provider_name=provider_name, model=model)
        db.add(row)
    else:
        row.provider_name = provider_name
        row.model = model

    from app.services.ai_issue_service import recover_user_issues
    await recover_user_issues(db, current_user.id, operation=scenario)

    await db.commit()
    await db.refresh(row)
    return RoutingOut(
        scenario=row.scenario,
        label=ROUTING_SCENARIOS.get(row.scenario, row.scenario),
        provider_name=row.provider_name,
        model=row.model,
    )
