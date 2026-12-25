"""Tests for Custom OpenAI-Compatible & Anthropic-Compatible Providers and Key Pool integration."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from strata.config import CustomModelOption, CustomProvider, StrataConfig, format_model_display_name, load_config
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


def test_custom_provider_model_normalization_and_display_name_formatter() -> None:
    # Legacy single default_model initializes models list seamlessly
    legacy = CustomProvider(
        id="legacy",
        name="Legacy",
        base_url="https://example.com/v1",
        default_model="gpt-4o-mini",
    )
    assert legacy.default_model == "gpt-4o-mini"
    assert [m.model_dump() for m in legacy.models] == [{"id": "gpt-4o-mini", "display_name": ""}]

    # Multi-model without default_model syncs default_model to first entry & deduplicates
    multi = CustomProvider(
        id="multi",
        name="Multi",
        base_url="https://example.com/v1",
        models=[
            CustomModelOption(id="deepseek-chat", display_name="DeepSeek Chat"),
            CustomModelOption(id="deepseek-reasoner", display_name="DeepSeek R1"),
            CustomModelOption(id="deepseek-chat", display_name="Duplicate Ignored"),
        ],
    )
    assert multi.default_model == "deepseek-chat"
    assert len(multi.models) == 2
    assert multi.models[0].display_name == "DeepSeek Chat"

    # Auto display-name formatting
    assert format_model_display_name("llama-3.3-70b-versatile") == "Llama 3.3 70B Versatile"
    assert format_model_display_name("meta-llama/llama-3.3-70b-instruct") == "Llama 3.3 70B Instruct"
    assert format_model_display_name("deepseek-chat") == "DeepSeek Chat"
    assert format_model_display_name("gpt-4o-mini") == "GPT-4o Mini"
    assert format_model_display_name("qwen2.5-coder-14b") == "Qwen 2.5 Coder 14B"
    assert format_model_display_name("claude-3-5-sonnet-20241022") == "Claude 3 5 Sonnet"


@pytest.mark.anyio
async def test_multi_model_detection_and_routing(tmp_path: Path, monkeypatch) -> None:
    cfg = StrataConfig(
        custom_providers=[
            CustomProvider(
                id="groq",
                name="Groq",
                base_url="https://api.groq.com/openai/v1",
                api_format="openai_compatible",
                default_model="llama-3.3-70b-versatile",
                models=[
                    CustomModelOption(id="llama-3.3-70b-versatile", display_name="Llama 3.3 70B"),
                    CustomModelOption(id="mixtral-8x7b-32768", display_name=""),
                ],
                requires_api_key=True,
            )
        ]
    )
    pool = KeyPoolManager(cfg, data_dir=tmp_path)
    pool.add_keys("custom:groq", "gsk_test_1234567890", label="Groq")
    router = ModelRouter(cfg, key_pool=pool)

    detected = {p["id"]: p for p in router.detect_providers()}
    m1 = detected["custom:groq:llama-3.3-70b-versatile"]
    m2 = detected["custom:groq:mixtral-8x7b-32768"]

    assert m1["label"] == "Llama 3.3 70B"
    assert m1["display_name"] == "Llama 3.3 70B"
    assert m1["model_id"] == "llama-3.3-70b-versatile"
    assert m1["provider_name"] == "Groq"
    assert m1["custom_id"] == "groq"
    assert m1["is_default"] is True
    assert m1["available"] is True

    # Model without custom display_name falls back to raw model ID
    assert m2["label"] == "mixtral-8x7b-32768"
    assert m2["display_name"] == "mixtral-8x7b-32768"
    assert m2["model_id"] == "mixtral-8x7b-32768"
    assert m2["is_default"] is False

    # Routing to the non-default model sends that exact model ID upstream
    sent_models: list[str] = []

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        sent_models.append((json or {}).get("model", ""))
        req = httpx.Request("POST", str(url))
        return httpx.Response(
            200,
            request=req,
            json={"choices": [{"message": {"content": f"routed:{(json or {}).get('model')}"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    reply = await router.complete("hello", provider_spec="custom:groq:mixtral-8x7b-32768")
    assert reply == "routed:mixtral-8x7b-32768"
    assert sent_models == ["mixtral-8x7b-32768"]


def test_fetch_models_openai_anthropic_saved_pool_and_errors(tmp_path: Path, monkeypatch) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Create a saved Anthropic-compatible provider with a key in the pool
    r_create = client.post(
        "/api/custom-providers",
        json={
            "name": "Anthropic Proxy",
            "base_url": "https://proxy.anthropic.local",
            "api_format": "anthropic_compatible",
            "models": [{"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"}],
            "api_keys": "ant_saved_key_9999",
        },
    )
    assert r_create.status_code == 200

    seen_requests: list[tuple[str, dict[str, str]]] = []

    async def fake_get(self, url, headers=None, **kwargs):  # type: ignore[no-untyped-def]
        url_str = str(url)
        hdrs = dict(headers or {})
        seen_requests.append((url_str, hdrs))
        req = httpx.Request("GET", url_str)

        if "timeout.local" in url_str:
            raise httpx.ReadTimeout("timed out", request=req)
        if "authfail.local" in url_str:
            if hdrs.get("Authorization") == "Bearer bad_key":
                return httpx.Response(401, request=req, json={"error": {"message": "Invalid key"}})
            return httpx.Response(200, request=req, json={"data": [{"id": "gpt-4o-mini"}]})
        if "proxy.anthropic.local" in url_str:
            assert hdrs.get("x-api-key") == "ant_saved_key_9999"
            assert hdrs.get("anthropic-version") == "2023-06-01"
            return httpx.Response(
                200,
                request=req,
                json={
                    "data": [
                        {"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"},
                        {"id": "claude-haiku-3-5"},
                    ]
                },
            )
        # OpenAI-compatible response
        assert hdrs.get("Authorization") == "Bearer sk_direct_123"
        return httpx.Response(
            200,
            request=req,
            json={
                "data": [
                    {"id": "llama-3.3-70b-versatile"},
                    {"id": "deepseek-chat", "name": "DeepSeek Chat V3"},
                    {"id": "llama-3.3-70b-versatile"},  # duplicate should be deduped
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    # 1) OpenAI-compatible fetch with direct api_keys
    r_oai = client.post(
        "/api/custom-providers/fetch-models",
        json={
            "base_url": "https://api.groq.com/openai/v1",
            "api_format": "openai_compatible",
            "api_keys": "sk_direct_123",
        },
    )
    assert r_oai.status_code == 200
    body_oai = r_oai.json()
    assert body_oai["ok"] is True
    assert body_oai["models"] == [
        {"id": "llama-3.3-70b-versatile", "display_name": "Llama 3.3 70B Versatile"},
        {"id": "deepseek-chat", "display_name": "DeepSeek Chat V3"},
    ]

    # 2) Anthropic-compatible fetch using saved key pool via provider_id
    r_ant = client.post(
        "/api/custom-providers/fetch-models",
        json={
            "base_url": "https://proxy.anthropic.local",
            "api_format": "anthropic_compatible",
            "provider_id": "anthropic-proxy",
        },
    )
    assert r_ant.status_code == 200
    body_ant = r_ant.json()
    assert body_ant["ok"] is True
    assert body_ant["models"] == [
        {"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"},
        {"id": "claude-haiku-3-5", "display_name": "Claude Haiku 3 5"},
    ]
    assert any(u == "https://proxy.anthropic.local/v1/models" for u, _ in seen_requests)

    # 3) Multi-key failover when first key returns 401
    r_failover = client.post(
        "/api/custom-providers/fetch-models",
        json={
            "base_url": "https://authfail.local/v1",
            "api_keys": ["bad_key", "good_key"],
        },
    )
    assert r_failover.status_code == 200
    assert r_failover.json()["ok"] is True
    assert r_failover.json()["models"] == [{"id": "gpt-4o-mini", "display_name": "GPT-4o Mini"}]

    # 4) Clean timeout error handling
    r_to = client.post(
        "/api/custom-providers/fetch-models",
        json={"base_url": "https://timeout.local/v1"},
    )
    assert r_to.status_code == 200
    assert r_to.json()["ok"] is False
    assert "timed out" in r_to.json()["error"].lower()

    # 5) Invalid URL error handling
    r_bad = client.post(
        "/api/custom-providers/fetch-models",
        json={"base_url": "not-a-url"},
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["ok"] is False
    assert r_bad.json()["models"] == []


def test_custom_provider_multi_model_crud_and_persistence(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Create with multiple models and display names (no explicit default_model -> first model wins)
    r = client.post(
        "/api/custom-providers",
        json={
            "name": "Together AI",
            "base_url": "https://api.together.xyz/v1",
            "models": [
                {"id": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "display_name": "Llama 3.3 70B Turbo"},
                {"id": "deepseek-ai/DeepSeek-R1", "display_name": "DeepSeek R1"},
            ],
            "requires_api_key": False,
            "set_active": True,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["provider"]["default_model"] == "meta-llama/Llama-3.3-70B-Instruct-Turbo"
    assert len(data["provider"]["models"]) == 2
    prov_ids = {p["id"]: p for p in data["providers"]}
    assert prov_ids["custom:together-ai:meta-llama/Llama-3.3-70B-Instruct-Turbo"]["display_name"] == "Llama 3.3 70B Turbo"
    assert prov_ids["custom:together-ai:deepseek-ai/DeepSeek-R1"]["display_name"] == "DeepSeek R1"

    # PATCH to remove the active model and rename the remaining model
    r_patch = client.patch(
        "/api/custom-providers/together-ai",
        json={
            "models": [{"id": "deepseek-ai/DeepSeek-R1", "display_name": "DeepSeek R1 Reasoning"}],
        },
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()
    assert patched["provider"]["default_model"] == "deepseek-ai/DeepSeek-R1"
    assert patched["provider"]["models"] == [
        {"id": "deepseek-ai/DeepSeek-R1", "display_name": "DeepSeek R1 Reasoning"}
    ]

    # Active provider should have safely moved to the surviving default model
    state = client.get("/api/state").json()
    assert state["config"]["active_provider"] == "custom:together-ai:deepseek-ai/DeepSeek-R1"

    # Persistence across reload
    reloaded = load_config(tmp_path)
    cp = reloaded.get_custom_provider("together-ai")
    assert cp is not None
    assert cp.default_model == "deepseek-ai/DeepSeek-R1"
    assert cp.models == [CustomModelOption(id="deepseek-ai/DeepSeek-R1", display_name="DeepSeek R1 Reasoning")]
