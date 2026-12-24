"""Regression tests for Windows non-UTF-8 startup safety and desktop update proxy."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest


def test_coach_json_assets_load_under_windows_ansi_default_encoding(monkeypatch):
    """coach_redline_service and coach_persona_service must never rely on locale encoding."""
    orig_read_text = Path.read_text

    def strict_gbk_default_read_text(self, encoding=None, errors=None):
        if encoding is None:
            encoding = "cp936"
        return orig_read_text(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", strict_gbk_default_read_text)

    for module_name in (
        "app.services.coach_redline_service",
        "app.services.coach_persona_service",
    ):
        mod = importlib.import_module(module_name)
        reloaded = importlib.reload(mod)
        assert reloaded is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "expected_trust_env"),
    [
        ("desktop", True),
        ("production", False),
        ("test", False),
    ],
)
async def test_update_check_trust_env_scoped_to_desktop(environment, expected_trust_env):
    from app.routers import system as system_router

    captured: dict[str, object] = {}

    def fake_async_client(**kwargs):
        captured.update(kwargs)
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "latest_version": system_router.settings.APP_VERSION,
                    "release_notes": "ok",
                },
            )
        )
        return httpx.AsyncClient(transport=transport, **kwargs)

    fake_httpx = SimpleNamespace(
        AsyncClient=fake_async_client,
        HTTPError=httpx.HTTPError,
        HTTPStatusError=httpx.HTTPStatusError,
    )
    fake_user = SimpleNamespace(id=1)
    with (
        patch.object(system_router, "httpx", fake_httpx),
        patch.object(system_router.settings, "ENVIRONMENT", environment),
        patch.object(
            system_router.settings,
            "APP_UPDATE_MANIFEST_URL",
            "https://raw.githubusercontent.com/wlohf/Maieutor/main/release-manifest/latest.json",
        ),
    ):
        result = await system_router.check_update(db=None, current_user=fake_user)

    assert result.has_update is False
    assert captured.get("trust_env") is expected_trust_env
