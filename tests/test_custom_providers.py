"""Tests for Custom OpenAI-Compatible & Anthropic-Compatible Providers and Key Pool integration."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from strata.config import CustomProvider, StrataConfig
from strata.providers.keys import KeyPoolManager
from strata.providers.router import ModelRouter
from strata.server import create_app


@pytest.mark.anyio
async def test_custom_openai_compat_routing_and_multi_key_failover(tmp_path: Path, monkeypatch) -> None:
    cfg = StrataConfig(
        custom_providers=[
            CustomProvider(
                id="groq",
                name="Groq",
                base_url="https://api.groq.com/openai/v1",
                api_format="openai_compatible",
                default_model="llama-3.3-70b-versatile",
                requires_api_key=True,
                extra_headers={"X-Client": "Strata"},
            )
        ],
        key_rotation_strategy="priority_failover",
    )
    pool = KeyPoolManager(cfg, data_dir=tmp_path)
    pool.add_keys("custom:groq", "gsk_primary_1111,gsk_backup_2222", label="Groq")
    router = ModelRouter(cfg, key_pool=pool)

    seen_calls: list[tuple[str, str, str]] = []

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        auth = (headers or {}).get("Authorization", "")
        seen_calls.append((str(url), auth, (headers or {}).get("X-Client", "")))
        req = httpx.Request("POST", str(url))
        if "gsk_primary_1111" in auth:
            return httpx.Response(429, request=req, json={"error": "rate_limit"})
        return httpx.Response(
            200,
            request=req,
            json={"choices": [{"message": {"content": "Hello from Groq backup"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    reply = await router.complete("Say hi", provider_spec="custom:groq:llama-3.3-70b-versatile")
    assert reply == "Hello from Groq backup"
    assert len(seen_calls) == 2
    assert seen_calls[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen_calls[0][2] == "Strata"
    assert "gsk_backup_2222" in seen_calls[1][1]
    assert cfg.key_pools["custom:groq"][0].cooldown_until > 0
    assert cfg.key_pools["custom:groq"][1].success_count == 1


@pytest.mark.anyio
async def test_custom_anthropic_compat_and_keyless_local_provider(tmp_path: Path, monkeypatch) -> None:
    cfg = StrataConfig(
        custom_providers=[
            CustomProvider(
                id="minimax",
                name="MiniMax Anthropic Gateway",
                base_url="https://api.minimax.chat/anthropic",
                api_format="anthropic_compatible",
                default_model="MiniMax-M1",
                requires_api_key=True,
            ),
            CustomProvider(
                id="lmstudio",
                name="LM Studio Local",
                base_url="http://127.0.0.1:1234/v1",
                api_format="openai_compatible",
                default_model="qwen2.5-coder-14b",
                requires_api_key=False,
            ),
        ]
    )
    pool = KeyPoolManager(cfg, data_dir=tmp_path)
    pool.add_keys("custom:minimax", "mm_key_1234567890", label="Main")
    router = ModelRouter(cfg, key_pool=pool)

    # Both should appear as available in detect_providers()
    detected = {p["id"]: p for p in router.detect_providers()}
    assert detected["custom:minimax:MiniMax-M1"]["available"] is True
    assert detected["custom:lmstudio:qwen2.5-coder-14b"]["available"] is True
    assert detected["custom:lmstudio:qwen2.5-coder-14b"]["kind"] == "custom"

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        req = httpx.Request("POST", str(url))
        if str(url).endswith("/v1/messages"):
            assert (headers or {}).get("x-api-key") == "mm_key_1234567890"
            return httpx.Response(
                200,
                request=req,
                json={"content": [{"type": "text", "text": "Anthropic-compat OK"}]},
            )
        # Keyless local LM Studio call should omit Authorization header
        assert "Authorization" not in (headers or {})
        return httpx.Response(
            200,
            request=req,
            json={"choices": [{"message": {"content": "Local LM Studio OK"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    assert await router.complete("ping", provider_spec="custom:minimax") == "Anthropic-compat OK"
    assert await router.complete("ping", provider_spec="custom:lmstudio") == "Local LM Studio OK"


def test_custom_providers_rest_api_crud_and_key_pool_sync(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Create a custom DeepSeek provider with two initial keys and set it active
    r = client.post(
        "/api/custom-providers",
        json={
            "name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "default_model": "deepseek-chat",
            "api_format": "openai_compatible",
            "requires_api_key": True,
            "api_keys": "ds_key_alpha_1111, ds_key_beta_2222",
            "set_active": True,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["provider"]["id"] == "deepseek"
    assert len(body["key_pools"]["custom:deepseek"]) == 2
    assert any(p["id"] == "custom:deepseek:deepseek-chat" and p["available"] for p in body["providers"])

    # State should reflect active_provider and custom_providers
    state = client.get("/api/state").json()
    assert state["config"]["active_provider"] == "custom:deepseek:deepseek-chat"
    assert len(state["custom_providers"]) == 1

    # Add a third key via /api/keys targeting custom:deepseek
    r_add = client.post(
        "/api/keys",
        json={"provider": "custom:deepseek", "keys": "ds_key_gamma_3333", "label": "Extra"},
    )
    assert r_add.status_code == 200
    assert len(r_add.json()["pools"]["custom:deepseek"]) == 3

    # Toggle disabled via PATCH
    r_patch = client.patch("/api/custom-providers/deepseek", json={"enabled": False})
    assert r_patch.status_code == 200
    assert r_patch.json()["provider"]["enabled"] is False

    # Delete resets active_provider back to local:heuristic and cleans up key pool
    r_del = client.delete("/api/custom-providers/deepseek")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert "custom:deepseek" not in r_del.json()["key_pools"]
    assert client.get("/api/state").json()["config"]["active_provider"] == "local:heuristic"
