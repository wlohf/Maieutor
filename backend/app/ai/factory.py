"""AI provider factory.

Provider identity is independent from the wire protocol. Runtime code asks the
factory for an AIProvider; the factory selects a protocol adapter using the
stored api_protocol field.
"""

from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import AIProvider
from app.ai.model_profile import resolve_profile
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
    normalize_api_protocol,
)
from app.config import settings
from app.utils.provider_credentials import user_provider_key


# Runtime names predate the configurable settings scenarios. Resolve aliases
# here so every caller uses the same user-owned route (including its model).
# Targets must remain keys in ai_settings.ROUTING_SCENARIOS.
SCENARIO_ALIASES = {
    "coach": "chat_main",
    "chat": "chat_main",
    "agent_planner": "chat_main",
    "plan_generation": "chat_main",
    "note_assist": "note_metadata",
    "knowledge_reranker": "material_analyze",
    "ocr": "pdf_ocr",
    "vision": "vision_fallback",
}


class AIProviderFactory:
    """Create protocol-specific provider adapters."""

    @staticmethod
    def _resolve_api_protocol(
        api_protocol: Optional[str],
        provider_name: str,
        base_url: str = "",
        model: str = "",
    ) -> str:
        return normalize_api_protocol(
            api_protocol,
            provider_name=provider_name,
            base_url=base_url,
            model=model,
        )

    @staticmethod
    def _resolve_provider_kind(provider_name: str, base_url: str = "", model: str = "") -> str:
        """Backward-compatible helper kept for older tests/callers."""
        protocol = AIProviderFactory._resolve_api_protocol(
            None,
            provider_name,
            base_url,
            model,
        )
        if protocol == MESSAGES:
            return "claude"
        if protocol == GEMINI_GENERATE_CONTENT:
            return "gemini"
        return "openai"

    @staticmethod
    def create_provider_from_settings(
        provider_name: str,
        api_key: str,
        model: str,
        base_url: str = "",
        api_protocol: Optional[str] = None,
        max_context_tokens: Optional[int] = None,
        max_output_tokens: Optional[int] = None,
        input_price_per_million: Optional[float] = None,
        output_price_per_million: Optional[float] = None,
    ) -> AIProvider:
        """Create an adapter from explicit settings.

        api_protocol is authoritative when supplied. Legacy callers that omit
        it still receive conservative protocol inference.
        """
        if not (model or "").strip():
            raise ValueError("请先在 AI 设置中选择模型")
        protocol = AIProviderFactory._resolve_api_protocol(
            api_protocol,
            provider_name,
            base_url,
            model,
        )
        common = dict(
            api_key=api_key,
            model=model,
            max_context_tokens=max_context_tokens,
            max_output_tokens=max_output_tokens,
            input_price_per_million=input_price_per_million,
            output_price_per_million=output_price_per_million,
            provider_name=provider_name,
        )

        if protocol == CHAT_COMPLETIONS:
            provider = ChatCompletionsAdapter(**common, base_url=base_url or None)
        elif protocol == RESPONSES:
            provider = ResponsesAdapter(**common, base_url=base_url or None)
        elif protocol == MESSAGES:
            provider = MessagesAdapter(**common, base_url=base_url or None)
        elif protocol == GEMINI_GENERATE_CONTENT:
            provider = GeminiGenerateContentAdapter(**common, base_url=base_url or None)
        else:
            raise ValueError(f"不支持的 API 协议: {protocol}")
        provider.model_profile = resolve_profile(base_url, model, user={
            'context_window': max_context_tokens,
            'max_output': max_output_tokens,
        })
        from app.ai.codecs import ChatCompletionsCodec, ResponsesCodec, MessagesCodec
        codec_map = {CHAT_COMPLETIONS: ChatCompletionsCodec,
                     RESPONSES: ResponsesCodec, MESSAGES: MessagesCodec}
        provider.codec = codec_map[protocol]() if protocol in codec_map else None
        return provider

    @staticmethod
    async def create_provider(
        provider_name: Optional[str] = None,
        model: Optional[str] = None,
        scenario: Optional[str] = None,
        db: Optional[AsyncSession] = None,
        user_id: Optional[int] = None,
        on_provider_selected: Callable[[str], None] | None = None,
    ) -> AIProvider:
        """Create the effective provider for one runtime request.

        User-scoped requests only use the user's own stored credentials.
        Unscoped internal calls may still use server environment credentials.
        """
        if db is not None and user_id is not None:
            from app.models.ai_settings import AIProviderSetting

            resolved_provider_name = provider_name

            if not resolved_provider_name and scenario:
                from app.models.ai_routing import AIRoutingSetting

                canonical_scenario = SCENARIO_ALIASES.get(scenario, scenario)
                route_query = select(AIRoutingSetting).where(
                    AIRoutingSetting.scenario == canonical_scenario,
                    AIRoutingSetting.user_id == user_id,
                )
                route_result = await db.execute(route_query)
                route_row = route_result.scalar_one_or_none()
                if (
                    canonical_scenario == "pdf_ocr"
                    and (not route_row or (not route_row.provider_name and not route_row.model))
                ):
                    # Follow the unified vision rule: primary chat_main first if multimodal;
                    # otherwise fall back to vision_fallback (custom or default gpt-6.2-sol).
                    fallback_query = select(AIRoutingSetting).where(
                        AIRoutingSetting.scenario == "chat_main",
                        AIRoutingSetting.user_id == user_id,
                    )
                    fallback_result = await db.execute(fallback_query)
                    chat_main_route = fallback_result.scalar_one_or_none()
                    candidate_model = (chat_main_route.model if chat_main_route else None) or ""
                    if not candidate_model:
                        cand_prov_name = chat_main_route.provider_name if chat_main_route else None
                        if cand_prov_name:
                            cand_prov = await db.scalar(
                                select(AIProviderSetting).where(
                                    AIProviderSetting.user_id == user_id,
                                    AIProviderSetting.provider_name == cand_prov_name.lower(),
                                )
                            )
                        else:
                            cand_prov = await db.scalar(
                                select(AIProviderSetting).where(
                                    AIProviderSetting.user_id == user_id,
                                    AIProviderSetting.is_active == True,  # noqa: E712
                                )
                            )
                        candidate_model = (cand_prov.model if cand_prov else "") or ""

                    from app.ai.model_profile import model_supports_images
                    if candidate_model and model_supports_images(candidate_model):
                        route_row = chat_main_route
                    else:
                        from app.services.vision_fallback_service import resolve_vision_fallback_provider
                        fallback_provider, _ = await resolve_vision_fallback_provider(
                            db,
                            user_id,
                            primary_provider_name=(chat_main_route.provider_name if chat_main_route else None),
                        )
                        if on_provider_selected is not None and getattr(fallback_provider, "provider_name", None):
                            on_provider_selected(str(fallback_provider.provider_name))
                        return fallback_provider
                if route_row and route_row.provider_name:
                    resolved_provider_name = route_row.provider_name
                if route_row and route_row.model and not model:
                    model = route_row.model

            if resolved_provider_name:
                provider_query = select(AIProviderSetting).where(
                    AIProviderSetting.provider_name == resolved_provider_name.lower(),
                    AIProviderSetting.user_id == user_id,
                )
                result = await db.execute(provider_query)
                row = result.scalar_one_or_none()
            else:
                active_query = select(AIProviderSetting).where(
                    AIProviderSetting.is_active == True,
                    AIProviderSetting.user_id == user_id,
                )
                result = await db.execute(active_query)
                row = result.scalar_one_or_none()

            if row:
                if on_provider_selected is not None:
                    on_provider_selected(row.provider_name)
                if not row.enabled:
                    raise ValueError(f"{row.display_name or row.provider_name} 已禁用")
                api_key = user_provider_key(row)
                if not api_key:
                    raise ValueError(
                        f"{row.display_name or row.provider_name} API Key 未配置；"
                        "请在 AI 设置中重新填写并保存自己的 API Key"
                    )
                from app.utils.outbound_url import validate_ai_provider_url

                safe_base_url = await validate_ai_provider_url(row.base_url)
                # The same connection can host models with different windows.
                # Only an exact user + connection + model override may replace
                # the model's vendor/catalog limits.
                from app.models.ai_model_preference import AIModelPreference
                selected_model = model or row.model
                override = await db.scalar(select(AIModelPreference).where(
                    AIModelPreference.user_id == user_id,
                    AIModelPreference.provider_name == row.provider_name,
                    AIModelPreference.model == selected_model,
                ))
                # Model limits are never inherited from the connection. The
                # v80 migration copied old limits to the original model; keep
                # the historical columns only for old-image rollback.
                context_limit = override.max_context_tokens if override else None
                output_limit = override.max_output_tokens if override else None
                provider = AIProviderFactory.create_provider_from_settings(
                    provider_name=row.provider_name,
                    api_key=api_key,
                    model=selected_model,
                    base_url=safe_base_url,
                    api_protocol=getattr(row, "api_protocol", None),
                    max_context_tokens=context_limit,
                    max_output_tokens=output_limit,
                    input_price_per_million=row.input_price_per_million,
                    output_price_per_million=row.output_price_per_million,
                )
                # DB observations survive restarts and override catalog defaults;
                # never persist the key or raw endpoint URL.
                from app.ai.model_capability_store import read_profile
                provider.model_profile = await read_profile(
                    db, safe_base_url, provider.model,
                    user={'context_window': context_limit,
                          'max_output': output_limit},
                )
                from app.models.ai_model_capability import AIModelCapability
                import json
                cap_row = await db.get(AIModelCapability,
                                       (provider.model_profile.base_url_hash, provider.model))
                if cap_row is not None:
                    from app.ai.request_params import seed_parameter_compatibility
                    seed_parameter_compatibility(provider.api_protocol, provider.model,
                                                 safe_base_url, json.loads(cap_row.unsupported_parameters or '[]'))
                    if cap_row.supports_tools is False:
                        from app.ai.tool_compat import remember_tool_unsupported
                        remember_tool_unsupported(provider.api_protocol, safe_base_url, provider.model)

                async def _save_model_error(exc, params):
                    # Streaming responses outlive the request database session;
                    # use a fresh short transaction for durable observations.
                    from app.database import async_session_maker
                    from app.ai.model_capability_store import (
                        persist_error_observation, remember_unsupported_parameter,
                    )
                    from app.ai.request_params import _unsupported_parameter
                    from app.ai.model_capability_store import classify_capability_error
                    field = _unsupported_parameter(exc, params)
                    observation = classify_capability_error(exc)
                    if not field and not observation:
                        return
                    async with async_session_maker() as observation_db:
                        if observation:
                            await persist_error_observation(observation_db, safe_base_url,
                                                            provider.model, exc)
                        if field:
                            await remember_unsupported_parameter(
                                observation_db, safe_base_url, provider.model, field)
                        await observation_db.commit()

                async def _save_tools_unsupported():
                    from app.database import async_session_maker
                    from app.ai.model_capability_store import persist_observations
                    async with async_session_maker() as observation_db:
                        await persist_observations(observation_db, safe_base_url,
                                                   provider.model, {'supports_tools': False})
                        await observation_db.commit()

                provider._on_tool_unsupported = _save_tools_unsupported
                provider._capability_error_observer = _save_model_error
                if provider.codec is not None:
                    provider.codec.on_error = provider.observe_request_error
                return provider

        if user_id is not None:
            raise ValueError("请先在 AI 设置中配置自己的提供商和 API Key")

        if provider_name is None:
            provider_name = settings.DEFAULT_AI_PROVIDER

        provider_name = provider_name.lower()

        if provider_name == "openai":
            if not settings.OPENAI_API_KEY:
                raise ValueError("OpenAI API Key 未配置")
            return AIProviderFactory.create_provider_from_settings(
                provider_name="openai",
                api_key=settings.OPENAI_API_KEY,
                model=model or settings.OPENAI_MODEL,
                base_url=settings.OPENAI_BASE_URL,
                api_protocol=CHAT_COMPLETIONS,
            )

        if provider_name == "claude":
            if not settings.CLAUDE_API_KEY:
                raise ValueError("Claude API Key 未配置")
            return AIProviderFactory.create_provider_from_settings(
                provider_name="claude",
                api_key=settings.CLAUDE_API_KEY,
                model=model or settings.CLAUDE_MODEL,
                base_url=settings.CLAUDE_BASE_URL if hasattr(settings, "CLAUDE_BASE_URL") else "",
                api_protocol=MESSAGES,
            )

        if provider_name == "gemini":
            if not settings.GEMINI_API_KEY:
                raise ValueError("Gemini API Key 未配置")
            return AIProviderFactory.create_provider_from_settings(
                provider_name="gemini",
                api_key=settings.GEMINI_API_KEY,
                model=model or settings.GEMINI_MODEL,
                api_protocol=GEMINI_GENERATE_CONTENT,
            )

        if provider_name == "deepseek":
            if not settings.DEEPSEEK_API_KEY:
                raise ValueError("DeepSeek API Key 未配置")
            return AIProviderFactory.create_provider_from_settings(
                provider_name="deepseek",
                api_key=settings.DEEPSEEK_API_KEY,
                model=model or settings.DEEPSEEK_MODEL,
                base_url=settings.DEEPSEEK_BASE_URL,
                api_protocol=CHAT_COMPLETIONS,
            )

        if provider_name == "qwen":
            if not settings.QWEN_API_KEY:
                raise ValueError("Qwen API Key 未配置")
            return AIProviderFactory.create_provider_from_settings(
                provider_name="qwen",
                api_key=settings.QWEN_API_KEY,
                model=model or settings.QWEN_MODEL,
                base_url=settings.QWEN_BASE_URL,
                api_protocol=CHAT_COMPLETIONS,
            )

        raise ValueError(f"不支持的 AI 提供商: {provider_name}")


async def get_ai_provider(db: AsyncSession = None) -> AIProvider:
    """获取 AI 提供商实例（依赖注入）"""
    return await AIProviderFactory.create_provider(db=db)
