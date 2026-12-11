import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.models.ai_settings import AIProviderSetting
from app.routers.ai_settings import (
    ProviderCreate,
    ProviderProbeRequest,
    ProviderUpdate,
    _connection_value,
    _fetch_model_catalog,
    _get_effective_values,
    _merge_available_models,
    _parse_available_models,
    _probe_provider_name,
    probe_provider_connection,
    probe_provider_models,
    update_provider,
)
from fastapi import HTTPException
from pydantic import ValidationError


class _StaticResponseClient:
    def __init__(self, response: httpx.Response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, **kwargs):
        self.response.request = httpx.Request("GET", url)
        return self.response


class AISettingsModelCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_unsaved_provider_probe_uses_protocol_without_persisting_a_provider(self):
        self.assertEqual(_probe_provider_name('chat_completions'), 'chat-completions-probe')
        self.assertEqual(_probe_provider_name('messages'), 'messages-probe')
        self.assertEqual(_probe_provider_name('gemini_generate_content'), 'gemini-probe')

        with patch(
            'app.routers.ai_settings.validate_ai_provider_url',
            new=AsyncMock(return_value='https://proxy.example/v1'),
        ), patch(
            'app.routers.ai_settings._fetch_model_catalog',
            new=AsyncMock(return_value=['model-b', 'model-a', 'model-b']),
        ) as fetch:
            result = await probe_provider_models(
                ProviderProbeRequest(
                    api_protocol='chat_completions',
                    api_key='sk-test',
                    base_url='https://proxy.example/v1',
                    model='model-a',
                ),
                current_user=SimpleNamespace(id=1),
            )

        self.assertEqual(result.models, ['model-b', 'model-a'])
        fetch.assert_awaited_once_with(
            'chat_completions',
            'sk-test',
            'https://proxy.example/v1',
            'model-a',
        )

    async def test_unsaved_provider_probe_can_test_a_model_connection(self):
        provider = SimpleNamespace(chat=AsyncMock(return_value='ok'))
        with patch(
            'app.routers.ai_settings.validate_ai_provider_url',
            new=AsyncMock(return_value='https://proxy.example/v1'),
        ), patch(
            'app.ai.factory.AIProviderFactory.create_provider_from_settings',
            return_value=provider,
        ) as factory:
            result = await probe_provider_connection(
                ProviderProbeRequest(
                    api_protocol='chat_completions',
                    api_key='sk-test',
                    base_url='https://proxy.example/v1',
                    model='model-a',
                ),
                current_user=SimpleNamespace(id=1),
            )

        self.assertTrue(result.success)
        self.assertEqual(result.model, 'model-a')
        factory.assert_called_once_with(
            provider_name='chat-completions-probe',
            api_key='sk-test',
            model='model-a',
            base_url='https://proxy.example/v1',
            api_protocol='chat_completions',
        )
        provider.chat.assert_awaited_once()

    async def test_provider_pricing_accepts_free_and_rejects_invalid_values(self):
        free = ProviderUpdate(
            input_price_per_million=0,
            output_price_per_million=0,
        )
        self.assertEqual(free.input_price_per_million, 0)

        with self.assertRaises(ValidationError):
            ProviderCreate(
                display_name="Invalid pricing",
                input_price_per_million=-0.01,
            )

    async def test_model_search_falls_back_to_configured_model_when_catalog_missing(self):
        response = httpx.Response(404)

        with patch("app.routers.ai_settings.httpx.AsyncClient", return_value=_StaticResponseClient(response)):
            models = await _fetch_model_catalog(
                api_protocol="chat_completions",
                api_key="sk-test",
                base_url="https://proxy.example/v1",
                model_hint="gpt-4.1",
            )

        self.assertEqual(models, ["gpt-4.1"])

    async def test_model_search_does_not_hide_auth_failures(self):
        response = httpx.Response(401)

        with patch("app.routers.ai_settings.httpx.AsyncClient", return_value=_StaticResponseClient(response)):
            with self.assertRaises(httpx.HTTPStatusError):
                await _fetch_model_catalog(
                    api_protocol="chat_completions",
                    api_key="bad-key",
                    base_url="https://proxy.example/v1",
                    model_hint="gpt-4.1",
                )

    async def test_effective_values_do_not_fall_back_to_env_api_key(self):
        row = AIProviderSetting(
            user_id=1,
            provider_name="openai",
            display_name="OpenAI",
            api_key="",
            base_url="",
            model="",
            enabled=True,
        )

        with patch("app.routers.ai_settings.settings.OPENAI_API_KEY", "sk-env"), patch(
            "app.routers.ai_settings.settings.OPENAI_BASE_URL",
            "https://api.openai.com/v1",
        ):
            api_key, base_url, model = _get_effective_values(row)

        self.assertEqual(api_key, "")
        self.assertEqual(base_url, "https://api.openai.com/v1")
        self.assertEqual(model, "")

    async def test_available_models_can_be_cleared_without_default_model_reappearing(self):
        row = AIProviderSetting(
            user_id=1,
            provider_name="openai",
            display_name="OpenAI",
            api_key="",
            base_url="https://api.openai.com/v1",
            model="",
            available_models="[]",
            enabled=False,
        )

        with patch("app.routers.ai_settings.settings.OPENAI_MODEL", "gpt-4"):
            api_key, base_url, model = _get_effective_values(row)
            models = _parse_available_models(row.available_models, model)

        self.assertEqual(api_key, "")
        self.assertEqual(base_url, "https://api.openai.com/v1")
        self.assertEqual(model, "")
        self.assertEqual(models, [])

    async def test_model_search_merges_without_mutating_provider_settings(self):
        row = AIProviderSetting(
            user_id=1,
            provider_name="openai-proxy",
            display_name="Proxy",
            api_key="",
            base_url="https://old.example/v1",
            model="old-model",
            available_models='["old-model"]',
            enabled=True,
        )

        models = _merge_available_models(row.available_models, ["new-model", "old-model"], "new-model")

        self.assertEqual(row.api_key, "")
        self.assertEqual(row.base_url, "https://old.example/v1")
        self.assertEqual(row.model, "old-model")
        self.assertEqual(
            models,
            ["new-model", "old-model"],
        )

    async def test_connection_value_uses_unsaved_nonempty_input(self):
        self.assertEqual(_connection_value("saved", None), "saved")
        self.assertEqual(_connection_value("saved", ""), "saved")
        self.assertEqual(_connection_value("saved", " unsaved "), "unsaved")

    async def test_connection_value_can_treat_blank_key_as_explicitly_empty(self):
        self.assertEqual(_connection_value("saved", "", use_saved_for_blank=False), "")

    async def test_update_provider_display_name_keeps_identifier_key_and_availability(self):
        row = AIProviderSetting(
            user_id=7,
            provider_name="custom-relay",
            display_name="Old Relay Name",
            api_protocol="chat_completions",
            api_key="enc:secret-key",
            credential_source="user",
            base_url="https://relay.example.com/v1",
            model="gpt-5",
            available_models='["gpt-5"]',
            is_active=True,
            enabled=True,
        )
        fake_db = SimpleNamespace(
            execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: row)),
            commit=AsyncMock(),
            refresh=AsyncMock(),
        )
        fake_user = SimpleNamespace(id=7, is_demo=False)

        with (
            patch("app.routers.ai_settings.ensure_not_locked_demo_account"),
            patch("app.routers.ai_settings._get_effective_values", return_value=("plain-key", row.base_url, row.model)),
            patch("app.routers.ai_settings.user_provider_key", return_value="plain-key"),
            patch("app.routers.ai_settings.clear_provider_availability", new_callable=AsyncMock) as clear_avail,
            patch("app.routers.ai_settings._load_provider_model_preferences", new_callable=AsyncMock, return_value=({}, {})),
            patch("app.services.ai_issue_service.recover_user_issues", new_callable=AsyncMock),
        ):
            out = await update_provider(
                "custom-relay",
                ProviderUpdate(display_name="  My Renamed Relay  "),
                db=fake_db,
                current_user=fake_user,
            )

        self.assertEqual(row.display_name, "My Renamed Relay")
        self.assertEqual(row.provider_name, "custom-relay")
        self.assertEqual(row.api_key, "enc:secret-key")
        self.assertEqual(out.display_name, "My Renamed Relay")
        clear_avail.assert_not_awaited()
        fake_db.commit.assert_awaited_once()

    async def test_update_provider_rejects_blank_display_name(self):
        row = AIProviderSetting(
            user_id=7,
            provider_name="custom-relay",
            display_name="Old Relay Name",
            api_protocol="chat_completions",
            api_key="enc:secret-key",
            credential_source="user",
            base_url="https://relay.example.com/v1",
            model="gpt-5",
            available_models='["gpt-5"]',
            is_active=True,
            enabled=True,
        )
        fake_db = SimpleNamespace(
            execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: row)),
            commit=AsyncMock(),
            refresh=AsyncMock(),
        )
        fake_user = SimpleNamespace(id=7, is_demo=False)

        with (
            patch("app.routers.ai_settings.ensure_not_locked_demo_account"),
            patch("app.routers.ai_settings._get_effective_values", return_value=("plain-key", row.base_url, row.model)),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await update_provider(
                    "custom-relay",
                    ProviderUpdate(display_name="   "),
                    db=fake_db,
                    current_user=fake_user,
                )

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(row.display_name, "Old Relay Name")
        fake_db.commit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
