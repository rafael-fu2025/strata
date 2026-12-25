"""Tests for Milestone 1: setup_status, Gemini Live voice resolution, config reconciliation, and cursor events."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from strata.agent import StrataAgent
from strata.config import ApiKeyEntry, CustomProvider, StrataConfig
from strata.models import ScreenElement
from strata.providers.keys import KeyPoolManager
from strata.server import compute_setup_status, create_app
from strata.voice import VoiceEngine


def test_setup_status_progression_and_api_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    state0 = client.get("/api/state").json()
    assert state0["setup_status"] == {
        "custom_endpoint_ready": False,
        "gemini_decision_ready": False,
        "gemini_live_ready": False,
        "ready_count": 0,
        "total_count": 3,
        "state": "needs_setup",
    }

    # Add a key-requiring custom provider WITHOUT keys -> still not ready
    r_cp = client.post(
        "/api/custom-providers",
        json={
            "name": "Groq",
            "base_url": "https://api.groq.com/openai/v1",
            "default_model": "llama-3.3-70b-versatile",
            "requires_api_key": True,
        },
    )
    assert r_cp.status_code == 200
    assert client.get("/api/state").json()["setup_status"]["custom_endpoint_ready"] is False

    # Add key for custom provider -> 1/3 partial
    client.post("/api/keys", json={"provider": "custom:groq", "keys": "gsk_test_123456"})
    st1 = client.get("/api/state").json()["setup_status"]
    assert st1["custom_endpoint_ready"] is True
    assert st1["ready_count"] == 1
    assert st1["state"] == "partial"

    # Disable custom provider -> back to needs_setup
    client.patch("/api/custom-providers/groq", json={"enabled": False})
    assert client.get("/api/state").json()["setup_status"]["state"] == "needs_setup"

    # Re-enable and save Gemini key (decision_backend is gemini-decision-2 by default -> 2/3 partial)
    client.patch("/api/custom-providers/groq", json={"enabled": True})
    r_patch = client.patch("/api/config", json={"secrets": {"gemini_api_key": "AIzaSyTestKey_12345"}})
    assert r_patch.status_code == 200
    st2 = r_patch.json()["setup_status"]
    assert st2["custom_endpoint_ready"] is True
    assert st2["gemini_decision_ready"] is True
    assert st2["gemini_live_ready"] is False
    assert st2["ready_count"] == 2
    assert st2["state"] == "partial"

    # Switch voice_provider to gemini-live -> 3/3 ready
    r_live = client.patch(
        "/api/config",
        json={"voice_provider": "gemini-live", "active_voice_id": "Puck"},
    )
    assert r_live.status_code == 200
    st3 = r_live.json()["setup_status"]
    assert st3 == {
        "custom_endpoint_ready": True,
        "gemini_decision_ready": True,
        "gemini_live_ready": True,
        "ready_count": 3,
        "total_count": 3,
        "state": "ready",
    }
    assert r_live.json()["voice_session"]["provider"] == "gemini-live"
    assert r_live.json()["voice_session"]["voice_id"] == "Puck"
    assert r_live.json()["voice_session"]["ready"] is True


def test_setup_status_keyless_custom_endpoint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    cfg = StrataConfig(
        custom_providers=[
            CustomProvider(
                id="lmstudio",
                name="LM Studio",
                base_url="http://127.0.0.1:1234/v1",
                default_model="qwen2.5",
                requires_api_key=False,
                enabled=True,
            )
        ]
    )
    agent = StrataAgent(config=cfg, data_dir=tmp_path, headless=True)
    status = compute_setup_status(agent)
    assert status["custom_endpoint_ready"] is True
    assert status["ready_count"] == 1
    assert status["state"] == "partial"


def test_voice_engine_provider_filtering_and_presets(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("FISH_API_KEY", raising=False)
    monkeypatch.delenv("FISH_API_KEYS", raising=False)

    # 1. voice_provider='gemini-live' with default Fish active_voice_id='default' uses gemini-duplex ('Aoede')
    cfg = StrataConfig(voice_provider="gemini-live", active_voice_id="default")
    voice = VoiceEngine(cfg, data_dir=tmp_path)
    active = voice.get_active_profile()
    assert active is not None
    assert active.provider == "gemini-live"
    assert active.id == "gemini-duplex"

    desc = voice.get_session_descriptor()
    assert desc["provider"] == "gemini-live"
    assert desc["voice_id"] == "Aoede"
    assert desc["ready"] is False

    # 2. Gemini Live presets ('Puck', 'Charon', 'Kore', 'Fenrir', 'Zephyr') resolve directly
    for preset in ("Aoede", "Puck", "Charon", "Kore", "Fenrir", "Zephyr"):
        cfg.active_voice_id = preset
        assert voice.get_session_descriptor()["voice_id"] == preset

    # 3. Empty active_voice_id defaults to Aoede
    cfg.active_voice_id = ""
    assert voice.get_session_descriptor()["voice_id"] == "Aoede"

    # 4. Cloned Fish profile active_voice_id is ignored under gemini-live
    voice.register_cloned_voice("Founder Voice", "fish_clone_99", provider="fish-live-3", set_default=True)
    cfg.voice_provider = "gemini-live"
    assert voice.get_active_profile().provider == "gemini-live"  # type: ignore[union-attr]
    assert voice.get_session_descriptor()["voice_id"] == "Aoede"

    # 5. fish-live-3 & fish-realtime ignore Gemini presets and fall back to Fish profile
    cfg.voice_provider = "fish-live-3"
    cfg.active_voice_id = "Puck"
    assert voice.get_active_profile().provider == "fish-live-3"  # type: ignore[union-attr]
    assert voice.get_session_descriptor()["voice_id"] == "default"

    cfg.voice_provider = "fish-realtime"
    cfg.active_voice_id = "Aoede"
    assert voice.get_session_descriptor()["voice_id"] == "default"
    cfg.active_voice_id = "gemini-duplex"
    assert voice.get_session_descriptor()["voice_id"] == "default"

    # 6. Key availability reflects KeyPoolManager (respecting cooldown)
    cfg.voice_provider = "gemini-live"
    cfg.key_pools["gemini"] = [
        ApiKeyEntry(label="Cool", key="AIzaCoolingKey", enabled=True, cooldown_until=time.time() + 120)
    ]
    assert voice.get_session_descriptor()["ready"] is False
    cfg.key_pools["gemini"][0].cooldown_until = 0.0
    assert voice.get_session_descriptor()["ready"] is True


def test_patch_config_validation_422_and_gemini_key_reconciliation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Invalid enum returns 422 instead of 500
    bad = client.patch("/api/config", json={"voice_provider": "invalid-voice-provider"})
    assert bad.status_code == 422

    # Seed key_pools['gemini'] with an older cooling-down key and a disabled matching key
    agent: StrataAgent = app.state.agent
    agent.config.key_pools["gemini"] = [
        ApiKeyEntry(
            id="old_key",
            label="Old",
            key="AIzaOldKey_0000",
            enabled=True,
            cooldown_until=time.time() + 300,
            last_error="HTTP 429",
        ),
        ApiKeyEntry(
            id="reused_key",
            label="Reused",
            key="AIzaSavedFromSetup_9999",
            enabled=False,
            cooldown_until=time.time() + 300,
            last_error="HTTP 401",
        ),
    ]

    # Saving that key via PATCH /api/config re-enables, clears cooldown/last_error, and moves to index 0
    r1 = client.patch("/api/config", json={"secrets": {"gemini_api_key": "AIzaSavedFromSetup_9999"}})
    assert r1.status_code == 200
    pool = agent.config.key_pools["gemini"]
    assert pool[0].key == "AIzaSavedFromSetup_9999"
    assert pool[0].enabled is True
    assert pool[0].cooldown_until == 0.0
    assert pool[0].last_error == ""
    assert agent.key_pool.get_candidates("gemini")[0][0] == "AIzaSavedFromSetup_9999"

    # Saving a brand new key inserts enabled entry at index 0
    r2 = client.patch("/api/config", json={"secrets": {"gemini_api_key": "AIzaBrandNewKey_7777"}})
    assert r2.status_code == 200
    assert agent.config.key_pools["gemini"][0].key == "AIzaBrandNewKey_7777"
    assert agent.config.key_pools["gemini"][0].label == "Primary (Setup)"
    assert agent.config.key_pools["gemini"][0].enabled is True

    # Empty secret leaves existing secret & pool intact
    r3 = client.patch("/api/config", json={"secrets": {"gemini_api_key": ""}})
    assert r3.status_code == 200
    assert agent.config.secrets.gemini_api_key == "AIzaBrandNewKey_7777"
    assert agent.config.key_pools["gemini"][0].key == "AIzaBrandNewKey_7777"


def test_patch_config_emits_config_updated_and_cursor_ws_and_rest(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    with client.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"

        # PATCH /api/config broadcasts config_updated
        r_cfg = client.patch("/api/config", json={"mode": "yolo", "voice_provider": "gemini-live"})
        assert r_cfg.status_code == 200
        cfg_evt = ws.receive_json()
        assert cfg_evt["type"] == "config_updated"
        assert cfg_evt["data"]["config"]["mode"] == "yolo"
        assert cfg_evt["data"]["voice_session"]["provider"] == "gemini-live"
        assert "setup_status" in cfg_evt["data"]

        # POST /api/cursor/event broadcasts cursor_event
        r_cur = client.post(
            "/api/cursor/event",
            json={
                "action": "click",
                "x": 512.0,
                "y": 300.0,
                "selector": '[data-tab="providers"]',
                "tab": "providers",
                "label": "Providers",
                "caption": "Opening Providers",
            },
        )
        assert r_cur.status_code == 200
        assert r_cur.json()["ok"] is True
        cur_evt = ws.receive_json()
        assert cur_evt["type"] == "cursor_event"
        assert cur_evt["data"]["action"] == "click"
        assert cur_evt["data"]["x"] == 512.0
        assert cur_evt["data"]["caption"] == "Opening Providers"

        # Incoming /ws cursor_event broadcasts to listeners
        ws.send_json(
            {
                "type": "cursor_event",
                "data": {"action": "navigate", "tab": "studio", "caption": "Go to Studio"},
            }
        )
        ws_cur = ws.receive_json()
        assert ws_cur["type"] == "cursor_event"
        assert ws_cur["data"]["action"] == "navigate"
        assert ws_cur["data"]["tab"] == "studio"


def test_agent_emits_cursor_events_across_execution_paths(tmp_path: Path) -> None:
    cfg = StrataConfig(mode="safety", decision_backend="local")
    agent = StrataAgent(config=cfg, data_dir=tmp_path, headless=True)

    events: list[dict[str, Any]] = []

    async def capture(msg: dict[str, Any]) -> None:
        events.append(msg)

    agent.add_event_listener(capture)

    async def scenario() -> None:
        # 1. instant_command -> navigate
        await agent.run_turn("scroll down")

        # 2. desktop_vision approved click -> click
        elements = [ScreenElement(id="el_search", label="Search bar", role="input", x=420, y=64)]
        await agent.run_turn("click Search bar", elements=elements)

        # 3. desktop_vision held/blocked -> move
        held_elements = [ScreenElement(id="el_delete", label="Delete files", role="button", x=700, y=420)]
        held_res = await agent.run_turn("click delete files", elements=held_elements)
        assert held_res.awaiting_confirmation is True
        assert held_res.confirmation_token is not None

        # 4. confirm_pending approved -> click
        await agent.confirm_pending(held_res.confirmation_token, approve=True)

    asyncio.run(scenario())

    cursor_events = [e["data"] for e in events if e["type"] == "cursor_event"]
    assert len(cursor_events) == 4
    assert cursor_events[0]["action"] == "navigate"
    assert cursor_events[0]["caption"] == "Scroll down"

    assert cursor_events[1]["action"] == "click"
    assert cursor_events[1]["x"] == 420.0
    assert cursor_events[1]["y"] == 64.0
    assert cursor_events[1]["label"] == "Search bar"

    assert cursor_events[2]["action"] == "move"
    assert cursor_events[2]["x"] == 700.0
    assert cursor_events[2]["y"] == 420.0
    assert cursor_events[2]["label"] == "Delete files"

    assert cursor_events[3]["action"] == "click"
    assert cursor_events[3]["x"] == 700.0
    assert cursor_events[3]["y"] == 420.0


def test_setup_status_multiple_custom_providers_keyless_and_cooldown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Create one keyless custom provider and one key-requiring custom provider
    r1 = client.post(
        "/api/custom-providers",
        json={
            "name": "Local vLLM",
            "base_url": "http://127.0.0.1:8000/v1",
            "default_model": "qwen2.5",
            "requires_api_key": False,
        },
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/custom-providers",
        json={
            "name": "Groq",
            "base_url": "https://api.groq.com/openai/v1",
            "default_model": "llama-3.3-70b-versatile",
            "requires_api_key": True,
        },
    )
    assert r2.status_code == 200
    assert client.get("/api/state").json()["setup_status"]["custom_endpoint_ready"] is True

    # Disable keyless provider -> Groq has no keys -> custom_endpoint_ready becomes False
    client.patch("/api/custom-providers/local-vllm", json={"enabled": False})
    assert client.get("/api/state").json()["setup_status"]["custom_endpoint_ready"] is False

    # Add key to Groq -> True; put that key in cooldown -> False
    client.post("/api/keys", json={"provider": "custom:groq", "keys": "gsk_live_test"})
    assert client.get("/api/state").json()["setup_status"]["custom_endpoint_ready"] is True
    app.state.agent.config.key_pools["custom:groq"][0].cooldown_until = time.time() + 120
    assert client.get("/api/state").json()["setup_status"]["custom_endpoint_ready"] is False


def test_patch_config_rejects_out_of_range_and_nan_thresholds(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    for field in ("decision_risk_threshold", "decision_injection_threshold"):
        for bad_val in (-0.5, 1.5):
            r = client.patch("/api/config", json={field: bad_val})
            assert r.status_code == 422, f"{field}={bad_val} should return 422, got {r.status_code}"

    r_nan = client.patch(
        "/api/config",
        content='{"decision_risk_threshold": NaN}',
        headers={"Content-Type": "application/json"},
    )
    assert r_nan.status_code == 422, f"NaN threshold should return 422, got {r_nan.status_code}"


def test_cursor_event_non_finite_coords_never_emit_invalid_ws_json(tmp_path: Path) -> None:
    import json

    def _reject_nan(token: str) -> None:
        raise ValueError(f"Non-standard JSON constant emitted over WebSocket: {token}")

    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        r = client.post(
            "/api/cursor/event",
            json={"action": "click", "x": "NaN", "y": 100.0, "tab": "providers"},
        )
        assert r.status_code in (200, 422)
        if r.status_code == 200:
            raw = ws.receive_text()
            parsed = json.loads(raw, parse_constant=_reject_nan)
            assert parsed["type"] == "cursor_event"


def test_ws_survives_malformed_and_nondict_json(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    with client.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"

        ws.send_text("{malformed json")
        ws.send_json([1, 2, 3])
        ws.send_json({"type": "cursor_event", "data": {"action": "navigate", "tab": "providers"}})
        evt = ws.receive_json()
        assert evt["type"] == "cursor_event"
        assert evt["data"]["tab"] == "providers"

