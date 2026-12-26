"""Tests for silent AI policy, local Ollama detection/budgets/timeouts,
Qwen3/Qwen3.5/QwQ reasoning params, handoff silent call, and app logging setup.
"""
from __future__ import annotations

import io
import json
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.ai.model_profile import ModelProfile
from app.ai.protocols import (
    CHAT_COMPLETIONS,
    GEMINI_GENERATE_CONTENT,
    MESSAGES,
    RESPONSES,
)
from app.ai.request_params import (
    is_thinking_model,
    omit_sampling_parameters,
    reasoning_effort_parameters,
    request_parameters,
)
from app.config import Settings, settings
from app.database import Base
from app.models.ai_settings import AIProviderSetting
from app.models.user import User
from app.services.learning_handoff_service import _synthesize_handoff_with_ai
from app.services.silent_ai_policy import (
    _needs_reasoning_headroom,
    call_silent_chat,
    call_silent_structured_text,
    get_effective_silent_daily_limits,
    is_local_ai_endpoint,
    is_local_provider,
    resolve_silent_timeout,
    silent_output_budget,
)


# ---------------------------------------------------------------------------
# 1. Config defaults & validation
# ---------------------------------------------------------------------------


def test_silent_ai_and_local_ollama_settings_defaults_and_bounds():
    assert settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER == 200
    assert settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER == 1_500_000
    assert settings.AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER == 2000
    assert settings.AGENT_KERNEL_LOCAL_DAILY_ESTIMATED_TOKENS_PER_USER == 20_000_000
    assert settings.SILENT_DISTILLATION_TIMEOUT_SECONDS == 120.0
    assert settings.SILENT_LOCAL_DISTILLATION_TIMEOUT_SECONDS == 420.0
    assert settings.SILENT_HANDOFF_TIMEOUT_SECONDS == 30.0
    assert settings.SILENT_LOCAL_HANDOFF_TIMEOUT_SECONDS == 90.0
    assert settings.SILENT_DISTILLATION_REASONING_MAX_TOKENS == 16384
    assert settings.SILENT_AI_REASONING_EFFORT == ""

    # Generous upper bounds accept high user/local overrides.
    high = Settings(
        AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER=10000,
        AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER=100_000_000,
        AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER=50000,
        AGENT_KERNEL_LOCAL_DAILY_ESTIMATED_TOKENS_PER_USER=500_000_000,
        SILENT_DISTILLATION_REASONING_MAX_TOKENS=65536,
    )
    assert high.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER == 10000
    assert high.SILENT_DISTILLATION_REASONING_MAX_TOKENS == 65536

    with pytest.raises(ValidationError):
        Settings(SILENT_DISTILLATION_TIMEOUT_SECONDS=5.0)
    with pytest.raises(ValidationError):
        Settings(SILENT_DISTILLATION_REASONING_MAX_TOKENS=1000)
    with pytest.raises(ValidationError):
        Settings(SILENT_DISTILLATION_REASONING_MAX_TOKENS=65537)
    with pytest.raises(ValidationError):
        Settings(AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER=10001)
    with pytest.raises(ValidationError):
        Settings(AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER=50001)


# ---------------------------------------------------------------------------
# 2. Thinking model detection & reasoning_effort="none"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "qwen3.5:9b",
        "qwen3:8b",
        "qwen3-32b",
        "qwen3-max",
        "qwen-4",
        "qwen4:14b",
        "qwq:32b",
        "qwq-32b",
        "ollama/qwen3.5:9b",
        "deepseek-r1",
        "deepseek-r1:14b",
        "deepseek_r1",
    ],
)
def test_open_reasoning_models_recognized_without_omitting_sampling(model: str):
    assert is_thinking_model(model) is True
    assert omit_sampling_parameters(model) is False
    provider = SimpleNamespace(model=model, api_protocol=CHAT_COMPLETIONS)
    assert _needs_reasoning_headroom(provider) is True


@pytest.mark.parametrize(
    "model",
    [
        "qwen2.5:7b",
        "qwen2.5-coder:32b",
        "qwen-max",
        "qwen-turbo",
        "qwen-plus",
        "deepseek-chat",
        "gpt-4o",
    ],
)
def test_non_reasoning_qwen_and_standard_models_not_misclassified(model: str):
    assert is_thinking_model(model) is False
    provider = SimpleNamespace(model=model, api_protocol=CHAT_COMPLETIONS)
    assert _needs_reasoning_headroom(provider) is False


def test_needs_reasoning_headroom_checks_model_profile_thinking_and_extra_families():
    # Bug 4 regression: ModelProfile defines `thinking`, not `reasoning`.
    thinking_profile = ModelProfile(model="custom-model", base_url_hash="x", thinking=True)
    provider = SimpleNamespace(
        model="custom-model",
        api_protocol=CHAT_COMPLETIONS,
        model_profile=thinking_profile,
    )
    assert _needs_reasoning_headroom(provider) is True

    non_thinking_profile = ModelProfile(model="custom-model", base_url_hash="x", thinking=False)
    plain_provider = SimpleNamespace(
        model="custom-model",
        api_protocol=CHAT_COMPLETIONS,
        model_profile=non_thinking_profile,
    )
    assert _needs_reasoning_headroom(plain_provider) is False

    # Backward compatibility with test doubles setting `reasoning=True`.
    legacy_mock_provider = SimpleNamespace(
        model="custom-model",
        api_protocol=CHAT_COMPLETIONS,
        model_profile=SimpleNamespace(reasoning=True),
    )
    assert _needs_reasoning_headroom(legacy_mock_provider) is True

    # Family regex fallback when model_profile is absent.
    for family_model in ("glm-4.5", "glm-4.5-air", "glm-5", "kimi-k2", "kimi-k3"):
        p = SimpleNamespace(model=family_model, api_protocol=CHAT_COMPLETIONS)
        assert _needs_reasoning_headroom(p) is True, family_model


def test_reasoning_effort_none_mapping_and_silent_budget(monkeypatch):
    # CHAT_COMPLETIONS on thinking model -> reasoning_effort="none"
    assert reasoning_effort_parameters(CHAT_COMPLETIONS, "qwen3.5:9b", "none", 8192) == {
        "reasoning_effort": "none"
    }
    params = request_parameters(
        CHAT_COMPLETIONS, "qwen3.5:9b", 0.2, 8192, reasoning_effort="none"
    )
    assert params["reasoning_effort"] == "none"
    assert params["temperature"] == 0.2

    # RESPONSES on thinking model -> reasoning={"effort": "none"}
    assert reasoning_effort_parameters(RESPONSES, "qwen3.5:9b", "none", 8192) == {
        "reasoning": {"effort": "none"}
    }

    # MESSAGES / GEMINI / non-thinking -> {} (never crash)
    assert reasoning_effort_parameters(MESSAGES, "claude-opus-5", "none", 8192) == {}
    assert reasoning_effort_parameters(GEMINI_GENERATE_CONTENT, "gemini-3-pro", "none", 8192) == {}
    assert reasoning_effort_parameters(CHAT_COMPLETIONS, "gpt-4o", "none", 4096) == {}

    # Invalid effort still raises ValueError
    with pytest.raises(ValueError, match="Invalid reasoning effort: invalid"):
        reasoning_effort_parameters(CHAT_COMPLETIONS, "qwen3.5:9b", "invalid", 4096)

    qwen_provider = SimpleNamespace(
        model="qwen3.5:9b",
        api_protocol=CHAT_COMPLETIONS,
        max_output_tokens=16000,
    )
    gpt4o_provider = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        max_output_tokens=4096,
    )

    monkeypatch.setattr(settings, "SILENT_AI_REASONING_EFFORT", "")
    tokens, effort = silent_output_budget(qwen_provider, 1200, reasoning_max_tokens=8192)
    assert tokens == 8192
    assert effort == "low"

    monkeypatch.setattr(settings, "SILENT_AI_REASONING_EFFORT", "none")
    tokens_none, effort_none = silent_output_budget(qwen_provider, 1200, reasoning_max_tokens=8192)
    assert tokens_none == 8192
    assert effort_none == "none"

    plain_tokens, plain_effort = silent_output_budget(gpt4o_provider, 1200, reasoning_max_tokens=8192)
    assert plain_tokens == 4096
    assert plain_effort is None


def test_silent_output_budget_user_first_ceilings_and_headroom(monkeypatch):
    monkeypatch.setattr(settings, "SILENT_AI_REASONING_EFFORT", "")

    # 1. Explicit user-configured max_output_tokens is respected directly (never shrunk).
    user_cloud_plain = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://api.openai.com/v1",
        provider_name="openai",
        max_output_tokens=32768,
        model_profile=ModelProfile(
            model="gpt-4o",
            base_url_hash="x",
            max_output=32768,
            sources={"max_output": "user"},
        ),
    )
    user_cloud_thinking = SimpleNamespace(
        model="qwen3.5",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        provider_name="qwen",
        max_output_tokens=32768,
        model_profile=ModelProfile(
            model="qwen3.5",
            base_url_hash="x",
            max_output=32768,
            thinking=True,
            sources={"max_output": "user"},
        ),
    )
    assert silent_output_budget(user_cloud_plain, 1800) == (32768, None)
    assert silent_output_budget(user_cloud_plain, 1800, reasoning_max_tokens=8192) == (32768, None)
    assert silent_output_budget(user_cloud_thinking, 1800, reasoning_max_tokens=8192) == (32768, "low")
    assert silent_output_budget(user_cloud_thinking, 1800, reasoning_max_tokens=16384) == (32768, "low")

    # 2. Local Ollama providers keep their full configured ceiling without shrinking.
    for local_ceiling in (16000, 32768):
        ollama_provider = SimpleNamespace(
            model="qwen3.5:9b",
            api_protocol=CHAT_COMPLETIONS,
            base_url="http://127.0.0.1:11434/v1",
            provider_name="ollama",
            max_output_tokens=local_ceiling,
        )
        assert silent_output_budget(ollama_provider, 1800, reasoning_max_tokens=8192) == (
            local_ceiling,
            "low",
        )
        ollama_plain = SimpleNamespace(
            model="qwen2.5:7b",
            api_protocol=CHAT_COMPLETIONS,
            base_url="http://localhost:11434/v1",
            provider_name="ollama",
            max_output_tokens=local_ceiling,
        )
        assert silent_output_budget(ollama_plain, 1800) == (local_ceiling, None)

    # 3. Cloud non-thinking provider (default profile): no premature 1800 choking, still capped at ceiling.
    cloud_gpt4o = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://api.openai.com/v1",
        provider_name="openai",
        max_output_tokens=4096,
    )
    assert silent_output_budget(cloud_gpt4o, 1800) == (4096, None)

    cloud_small_ceiling = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://api.openai.com/v1",
        provider_name="openai",
        max_output_tokens=2048,
    )
    assert silent_output_budget(cloud_small_ceiling, 1800) == (2048, None)

    cloud_no_ceiling_plain = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://api.openai.com/v1",
        provider_name="openai",
        max_output_tokens=None,
    )
    assert silent_output_budget(cloud_no_ceiling_plain, 1800) == (4096, None)

    # 4. Cloud thinking provider (default profile): gets generous reasoning headroom capped by ceiling.
    cloud_qwen_thinking = SimpleNamespace(
        model="qwen3.5",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        provider_name="qwen",
        max_output_tokens=16000,
    )
    assert silent_output_budget(cloud_qwen_thinking, 1800, reasoning_max_tokens=16384) == (16000, "low")
    assert silent_output_budget(cloud_qwen_thinking, 1800) == (16000, "low")

    cloud_no_ceiling_thinking = SimpleNamespace(
        model="qwen3.5",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        provider_name="qwen",
        max_output_tokens=None,
    )
    assert silent_output_budget(cloud_no_ceiling_thinking, 1800) == (16384, "low")


@pytest.mark.asyncio
async def test_silent_wrappers_default_reasoning_max_tokens_is_8192():
    seen: list[int] = []

    class CloudThinkingProvider:
        model = "qwen3.5"
        api_protocol = CHAT_COMPLETIONS
        base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        provider_name = "qwen"
        last_response_truncated = False

        def __init__(self):
            self.max_output_tokens = 16000

        async def chat(
            self,
            messages,
            system_prompt=None,
            temperature=0.2,
            reasoning_effort=None,
            max_tokens=None,
        ):
            seen.append(max_tokens if max_tokens is not None else self.max_output_tokens)
            return '{"ok": true}'

    provider = CloudThinkingProvider()
    await call_silent_chat(
        provider,
        [{"role": "user", "content": "hi"}],
        system_prompt="sys",
    )
    await call_silent_structured_text(
        provider,
        messages=[{"role": "user", "content": "hi"}],
        system_prompt="sys",
        temperature=0.1,
        base_max_tokens=1200,
        timeout=10.0,
    )
    assert seen == [8192, 8192]
    assert provider.max_output_tokens == 16000


# ---------------------------------------------------------------------------
# 3. Local endpoint detection, timeout resolution & daily limits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "provider_name", "expected"),
    [
        ("http://127.0.0.1:11434/v1", "openai", True),
        ("http://localhost:11434/v1", "custom", True),
        ("http://[::1]:11434/v1", "custom", True),
        ("http://0.0.0.0:11434/v1", "custom", True),
        ("http://127.0.1.9:11434/v1", "custom", True),
        ("http://host.docker.internal:11434/v1", "custom", True),
        ("http://localhost.localdomain:11434/v1", "custom", True),
        ("http://mac-studio.local:11434/v1", "custom", True),
        ("http://ollama.internal/v1", "custom", True),
        ("localhost:11434/v1", None, True),
        ("", "ollama", True),
        ("https://my-private-gateway.example/v1", "Ollama", True),
        ("https://api.openai.com/v1", "openai", False),
        ("https://api.deepseek.com/v1", "deepseek", False),
        ("https://localhost.evil.example/v1", "custom", False),
        (None, "openai", False),
        ("", "", False),
    ],
)
def test_is_local_ai_endpoint_and_resolve_silent_timeout(base_url, provider_name, expected):
    assert is_local_ai_endpoint(base_url, provider_name) is expected
    provider = SimpleNamespace(base_url=base_url, provider_name=provider_name)
    assert is_local_provider(provider) is expected
    timeout = resolve_silent_timeout(provider, default_timeout=120.0, local_timeout=420.0)
    assert timeout == (420.0 if expected else 120.0)


@pytest.mark.asyncio
async def test_get_effective_silent_daily_limits_local_vs_cloud():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with session_factory() as db:
            local_user = User(username="local_u", email="local@example.com", hashed_password="x")
            cloud_user = User(username="cloud_u", email="cloud@example.com", hashed_password="x")
            no_provider_user = User(username="none_u", email="none@example.com", hashed_password="x")
            db.add_all([local_user, cloud_user, no_provider_user])
            await db.flush()

            db.add_all(
                [
                    AIProviderSetting(
                        user_id=local_user.id,
                        provider_name="ollama",
                        display_name="Local Ollama",
                        base_url="http://127.0.0.1:11434/v1",
                        model="qwen3.5:9b",
                        is_active=True,
                        enabled=True,
                    ),
                    AIProviderSetting(
                        user_id=cloud_user.id,
                        provider_name="openai",
                        display_name="OpenAI",
                        base_url="https://api.openai.com/v1",
                        model="gpt-4o",
                        is_active=True,
                        enabled=True,
                    ),
                    # Disabled local provider should NOT trigger local limits.
                    AIProviderSetting(
                        user_id=no_provider_user.id,
                        provider_name="ollama",
                        display_name="Disabled Ollama",
                        base_url="http://127.0.0.1:11434/v1",
                        model="qwen3.5:9b",
                        is_active=True,
                        enabled=False,
                    ),
                ]
            )
            await db.commit()

            assert await get_effective_silent_daily_limits(db, local_user.id) == (
                settings.AGENT_KERNEL_LOCAL_DAILY_MODEL_CALLS_PER_USER,
                settings.AGENT_KERNEL_LOCAL_DAILY_ESTIMATED_TOKENS_PER_USER,
            )
            assert await get_effective_silent_daily_limits(db, cloud_user.id) == (
                settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
                settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER,
            )
            assert await get_effective_silent_daily_limits(db, no_provider_user.id) == (
                settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
                settings.AGENT_KERNEL_DAILY_ESTIMATED_TOKENS_PER_USER,
            )
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 4. _synthesize_handoff_with_ai timeout & silent structured wrapper
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_synthesize_handoff_with_ai_selects_local_vs_cloud_timeout_and_headroom():
    valid_json = json.dumps(
        {
            "stage": "第 1 阶段",
            "next_lesson": "第 2 节",
            "completed": [],
            "pending_verification": ["复述定义"],
            "next_step": "打开第 2 节并先口述要点",
        },
        ensure_ascii=False,
    )
    evidence = {"goal_title": "数学", "evidence_refs": []}

    ollama_provider = SimpleNamespace(
        model="qwen3.5:9b",
        api_protocol=CHAT_COMPLETIONS,
        base_url="http://127.0.0.1:11434/v1",
        provider_name="ollama",
        max_output_tokens=16000,
    )
    cloud_provider = SimpleNamespace(
        model="gpt-4o",
        api_protocol=CHAT_COMPLETIONS,
        base_url="https://api.openai.com/v1",
        provider_name="openai",
        max_output_tokens=4096,
    )

    recorded: list[dict] = []

    async def fake_call_silent(provider, **kwargs):
        recorded.append({"provider": provider, **kwargs})
        return valid_json

    db = AsyncMock()
    with (
        patch("app.services.learning_handoff_service.user_locale", return_value="zh"),
        patch(
            "app.services.learning_handoff_service.call_silent_structured_text",
            side_effect=fake_call_silent,
        ),
    ):
        local_card = await _synthesize_handoff_with_ai(
            db, 1, evidence, None, create_provider_fn=AsyncMock(return_value=ollama_provider)
        )
        cloud_card = await _synthesize_handoff_with_ai(
            db, 1, evidence, None, create_provider_fn=AsyncMock(return_value=cloud_provider)
        )
        override_card = await _synthesize_handoff_with_ai(
            db,
            1,
            evidence,
            None,
            create_provider_fn=AsyncMock(return_value=ollama_provider),
            timeout_seconds=12.5,
        )

    assert local_card is not None and local_card["stage"] == "第 1 阶段"
    assert cloud_card is not None and cloud_card["next_lesson"] == "第 2 节"
    assert override_card is not None

    assert recorded[0]["timeout"] == settings.SILENT_LOCAL_HANDOFF_TIMEOUT_SECONDS == 90.0
    assert recorded[0]["base_max_tokens"] == 1000
    assert recorded[0]["reasoning_max_tokens"] == 8192

    assert recorded[1]["timeout"] == settings.SILENT_HANDOFF_TIMEOUT_SECONDS == 30.0
    assert recorded[2]["timeout"] == 12.5


@pytest.mark.asyncio
async def test_synthesize_handoff_with_ai_end_to_end_applies_reasoning_headroom_and_restores_limit():
    valid_json = json.dumps(
        {
            "stage": "矩阵分解",
            "next_lesson": "SVD 几何意义",
            "completed": [],
            "pending_verification": ["奇异值非负性"],
            "next_step": "手算一个 2x2 矩阵的奇异值",
        },
        ensure_ascii=False,
    )
    observed: dict[str, object] = {}

    class StubOllamaProvider:
        model = "qwen3.5:9b"
        api_protocol = CHAT_COMPLETIONS
        base_url = "http://127.0.0.1:11434/v1"
        provider_name = "ollama"
        last_response_truncated = False

        def __init__(self):
            self.max_output_tokens = 16000

        async def chat(self, messages, system_prompt=None, temperature=0.2, reasoning_effort=None):
            observed["max_output_tokens"] = self.max_output_tokens
            observed["reasoning_effort"] = reasoning_effort
            return valid_json

    provider = StubOllamaProvider()
    db = AsyncMock()
    with patch("app.services.learning_handoff_service.user_locale", return_value="zh"):
        card = await _synthesize_handoff_with_ai(
            db, 1, {"goal_title": "线代"}, None, create_provider_fn=AsyncMock(return_value=provider)
        )

    assert card is not None
    assert card["next_lesson"] == "SVD 几何意义"
    # Local Ollama keeps its full configured ceiling (16000) without shrinking.
    assert observed["max_output_tokens"] == 16000
    assert observed["reasoning_effort"] == "low"
    assert provider.max_output_tokens == 16000

    # Cloud thinking provider without user override receives handoff reasoning_max_tokens=8192
    # and restores its original ceiling afterwards.
    cloud_observed: dict[str, object] = {}

    class StubCloudThinkingProvider:
        model = "qwen3.5"
        api_protocol = CHAT_COMPLETIONS
        base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
        provider_name = "qwen"
        last_response_truncated = False

        def __init__(self):
            self.max_output_tokens = 16000

        async def chat(self, messages, system_prompt=None, temperature=0.2, reasoning_effort=None):
            cloud_observed["max_output_tokens"] = self.max_output_tokens
            cloud_observed["reasoning_effort"] = reasoning_effort
            return valid_json

    cloud_provider = StubCloudThinkingProvider()
    with patch("app.services.learning_handoff_service.user_locale", return_value="zh"):
        cloud_card = await _synthesize_handoff_with_ai(
            db, 1, {"goal_title": "线代"}, None, create_provider_fn=AsyncMock(return_value=cloud_provider)
        )

    assert cloud_card is not None
    assert cloud_observed["max_output_tokens"] == 8192
    assert cloud_observed["reasoning_effort"] == "low"
    assert cloud_provider.max_output_tokens == 16000


# ---------------------------------------------------------------------------
# 5. App logging configuration in app.main
# ---------------------------------------------------------------------------


def test_configure_app_logging_emits_to_stderr_idempotently_and_preserves_caplog(
    monkeypatch, caplog
):
    from app.main import _configure_app_logging

    app_logger = logging.getLogger("app")
    saved_handlers = list(app_logger.handlers)
    saved_level = app_logger.level
    saved_propagate = app_logger.propagate

    buf = io.StringIO()
    try:
        app_logger.handlers.clear()
        app_logger.setLevel(logging.NOTSET)
        app_logger.propagate = True
        monkeypatch.setattr(sys, "stderr", buf)

        _configure_app_logging()
        handler_count_after_first = len(app_logger.handlers)
        _configure_app_logging()
        assert len(app_logger.handlers) == handler_count_after_first == 1
        assert app_logger.propagate is True

        worker_logger = logging.getLogger("app.services.coach_idle_digest_worker")
        with caplog.at_level(logging.INFO, logger="app"):
            worker_logger.warning("distillation_warning_smoke_test code=timeout")
            worker_logger.info("distillation_info_smoke_test ok=1")

        output = buf.getvalue()
        assert "distillation_warning_smoke_test code=timeout" in output
        assert "[app.services.coach_idle_digest_worker]" in output
        assert "distillation_info_smoke_test ok=1" in output
        assert any("distillation_warning_smoke_test" in r.message for r in caplog.records)
    finally:
        app_logger.handlers[:] = saved_handlers
        app_logger.setLevel(saved_level)
        app_logger.propagate = saved_propagate


def test_configure_app_logging_avoids_duplicate_when_root_has_console_handler(monkeypatch):
    from app.main import _configure_app_logging

    app_logger = logging.getLogger("app")
    root_logger = logging.getLogger()
    saved_app_handlers = list(app_logger.handlers)
    saved_app_level = app_logger.level
    saved_root_handlers = list(root_logger.handlers)

    buf = io.StringIO()
    try:
        app_logger.handlers.clear()
        app_logger.setLevel(logging.NOTSET)
        monkeypatch.setattr(settings, "DEBUG", False)
        monkeypatch.setattr(sys, "stderr", buf)
        root_stream = logging.StreamHandler(sys.stderr)
        root_logger.addHandler(root_stream)

        _configure_app_logging()
        assert app_logger.handlers == []
        assert app_logger.level == logging.INFO

        logging.getLogger("app.services.coach_idle_digest_worker").warning("single_emit_check")
        assert buf.getvalue().count("single_emit_check") == 1
    finally:
        app_logger.handlers[:] = saved_app_handlers
        app_logger.setLevel(saved_app_level)
        root_logger.handlers[:] = saved_root_handlers
