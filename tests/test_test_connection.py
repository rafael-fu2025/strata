"""Tests for the AI configuration "Test Connection" flow (form-driven, unsaved settings)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from strata.config import CustomProvider, StrataConfig
from strata.providers.keys import KeyPoolManager
from strata.providers.router import ModelRouter
from strata.server import create_app


def _router() -> ModelRouter:
    cfg = StrataConfig()
    return ModelRouter(cfg, key_pool=KeyPoolManager(cfg))


@pytest.mark.anyio
async def test_connection_success_openai_and_anthropic(monkeypatch) -> None:
    router = _router()
    seen: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        seen.append((str(url), dict(headers or {}), dict(json or {})))
        req = httpx.Request("POST", str(url))
        if str(url).endswith("/v1/messages"):
            return httpx.Response(200, request=req, json={"content": [{"type": "text", "text": "OK"}]})
        return httpx.Response(200, request=req, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    res = await router.test_connection(
        base_url="https://api.groq.com/openai/v1",
        api_format="openai_compatible",
        model="llama-3.3-70b-versatile",
        api_keys="gsk_key_1234567890",
        requires_api_key=True,
    )
    assert res["ok"] is True and res["error"] == "" and res["status_code"] == 200
    assert res["model"] == "llama-3.3-70b-versatile" and res["reply"] == "OK"
    assert isinstance(res["latency_ms"], int) and res["latency_ms"] >= 0
    assert seen[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen[0][1].get("Authorization") == "Bearer gsk_key_1234567890"
    assert seen[0][2]["model"] == "llama-3.3-70b-versatile"

    res_a = await router.test_connection(
        base_url="https://api.anthropic.com/v1",
        api_format="anthropic_compatible",
        model="claude-sonnet-4-5",
        api_keys="sk-ant-key-123456",
        requires_api_key=True,
    )
    assert res_a["ok"] is True and res_a["reply"] == "OK"
    assert seen[1][0].endswith("/v1/messages")
    assert seen[1][1].get("x-api-key") == "sk-ant-key-123456"


@pytest.mark.anyio
async def test_connection_validation_errors_without_network() -> None:
    router = _router()
    bad_url = await router.test_connection(base_url="ftp://example.com", model="m", api_keys="k")
    assert bad_url["ok"] is False and "http://" in bad_url["error"] and bad_url["status_code"] is None

    no_model = await router.test_connection(base_url="https://api.example.com/v1", model="", api_keys="k")
    assert no_model["ok"] is False and "model" in no_model["error"].lower()

    no_key = await router.test_connection(
        base_url="https://api.example.com/v1", model="m", api_keys="", requires_api_key=True
    )
    assert no_key["ok"] is False and "API key" in no_key["error"]


@pytest.mark.anyio
async def test_connection_reports_clear_401_without_leaking_key(monkeypatch) -> None:
    router = _router()

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        req = httpx.Request("POST", str(url))
        return httpx.Response(401, request=req, json={"error": {"message": "Invalid API key provided"}})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    res = await router.test_connection(
        base_url="https://api.example.com/v1", model="m1", api_keys="sk-secret-123456"
    )
    assert res["ok"] is False and res["status_code"] == 401
    assert "401 Unauthorized" in res["error"] and "Invalid API key provided" in res["error"]
    assert "sk-secret-123456" not in res["error"]


@pytest.mark.anyio
async def test_connection_tries_next_key_on_auth_failure(monkeypatch) -> None:
    router = _router()
    auth_seen: list[str] = []

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        auth = (headers or {}).get("Authorization", "")
        auth_seen.append(auth)
        req = httpx.Request("POST", str(url))
        if "bad_key" in auth:
            return httpx.Response(401, request=req, json={"error": {"message": "bad key"}})
        return httpx.Response(200, request=req, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    res = await router.test_connection(
        base_url="https://api.example.com/v1",
        model="m",
        api_keys="bad_key_1111, good_key_2222",
    )
    assert res["ok"] is True
    assert len(auth_seen) == 2
    assert "bad_key_1111" in auth_seen[0] and "good_key_2222" in auth_seen[1]


@pytest.mark.anyio
async def test_connection_network_and_timeout_errors(monkeypatch) -> None:
    router = _router()

    async def refuse(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        raise httpx.ConnectError("connection refused", request=httpx.Request("POST", str(url)))

    monkeypatch.setattr(httpx.AsyncClient, "post", refuse)
    res = await router.test_connection(base_url="http://127.0.0.1:9/v1", model="m", requires_api_key=False)
    assert res["ok"] is False and "Could not connect" in res["error"] and res["status_code"] is None

    async def slow(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        raise httpx.ReadTimeout("timed out", request=httpx.Request("POST", str(url)))

    monkeypatch.setattr(httpx.AsyncClient, "post", slow)
    res2 = await router.test_connection(base_url="http://127.0.0.1:9/v1", model="m", requires_api_key=False)
    assert res2["ok"] is False and "timed out" in res2["error"]


@pytest.mark.anyio
async def test_connection_saved_provider_uses_pool_keys_headers_and_default_model(
    tmp_path: Path, monkeypatch
) -> None:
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
        ]
    )
    pool = KeyPoolManager(cfg, data_dir=tmp_path)
    pool.add_keys("custom:groq", "gsk_saved_key_12345", label="Groq")
    router = ModelRouter(cfg, key_pool=pool)

    seen: dict[str, Any] = {}

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        seen["auth"] = (headers or {}).get("Authorization", "")
        seen["client"] = (headers or {}).get("X-Client", "")
        seen["model"] = (json or {}).get("model")
        return httpx.Response(
            200,
            request=httpx.Request("POST", str(url)),
            json={"choices": [{"message": {"content": "OK"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    res = await router.test_connection(
        base_url="https://api.groq.com/openai/v1",
        api_format="openai_compatible",
        model="",
        api_keys="",
        provider_id="groq",
        requires_api_key=True,
    )
    assert res["ok"] is True and res["model"] == "llama-3.3-70b-versatile"
    assert seen["auth"] == "Bearer gsk_saved_key_12345"
    assert seen["client"] == "Strata"


def test_test_connection_endpoint_uses_unsaved_form_values(tmp_path: Path, monkeypatch) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)
    seen: dict[str, Any] = {}

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        seen["url"] = str(url)
        seen["auth"] = (headers or {}).get("Authorization", "")
        seen["model"] = (json or {}).get("model")
        return httpx.Response(
            200,
            request=httpx.Request("POST", str(url)),
            json={"choices": [{"message": {"content": "OK"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    resp = client.post(
        "/api/custom-providers/test-connection",
        json={
            "base_url": "https://api.example.com/v1",
            "api_format": "openai_compatible",
            "model": "unsaved-model-x",
            "api_keys": "sk-unsaved-key-9999",
            "requires_api_key": True,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["model"] == "unsaved-model-x" and data["reply"] == "OK"
    assert seen["url"] == "https://api.example.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-unsaved-key-9999"
    assert seen["model"] == "unsaved-model-x"
    # Unsaved form values must never be persisted by a connection test
    assert app.state.agent.config.custom_providers == []

    # Failure result is returned as a structured 200 payload (not an HTTP error)
    async def fake_401(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        return httpx.Response(
            401,
            request=httpx.Request("POST", str(url)),
            json={"error": {"message": "Invalid API key"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_401)
    fail = client.post(
        "/api/custom-providers/test-connection",
        json={"base_url": "https://api.example.com/v1", "model": "m", "api_keys": "bad-key-000"},
    )
    assert fail.status_code == 200
    fdata = fail.json()
    assert fdata["ok"] is False and fdata["status_code"] == 401
    assert "401 Unauthorized" in fdata["error"] and "Invalid API key" in fdata["error"]


def test_saved_provider_test_endpoint_still_works_with_pool_key(tmp_path: Path, monkeypatch) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    agent = app.state.agent
    agent.config.custom_providers.append(
        CustomProvider(
            id="groq",
            name="Groq",
            base_url="https://api.groq.com/openai/v1",
            default_model="llama-3.3-70b-versatile",
        )
    )
    agent.key_pool.add_keys("custom:groq", "gsk_saved_key_12345", label="Groq")

    seen: dict[str, str] = {}

    async def fake_post(self, url, headers=None, json=None, **kwargs):  # type: ignore[no-untyped-def]
        seen["auth"] = (headers or {}).get("Authorization", "")
        return httpx.Response(
            200,
            request=httpx.Request("POST", str(url)),
            json={"choices": [{"message": {"content": "OK"}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = TestClient(app)
    resp = client.post("/api/custom-providers/groq/test")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["model"] == "llama-3.3-70b-versatile"
    assert seen["auth"] == "Bearer gsk_saved_key_12345"


def test_console_ui_has_test_connection_button_and_result_notice() -> None:
    web_dir = Path(__file__).resolve().parent.parent / "strata" / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    assert 'id="cpTestConnectionBtn"' in html and "Test Connection" in html
    assert 'id="cpTestNotice"' in html
    assert 'id="cpTestConnectionLabel"' in html

    app_js = (web_dir / "app.js").read_text(encoding="utf-8")
    for token in (
        "testCustomProviderConnection",
        "/api/custom-providers/test-connection",
        "cpTestConnectionBtn",
        "cpTestNotice",
        "Connection successful",
        "cpTestingConnection",
        "clearCpTestNotice",
    ):
        assert token in app_js, f"Missing '{token}' in app.js"

    css = (web_dir / "styles.css").read_text(encoding="utf-8")
    assert ".cp-test-notice" in css
    assert ".cp-test-notice.ok" in css
    assert ".cp-test-notice.err" in css
