"""End-to-end tests for FastAPI server, WebSocket events, and Autonomous Voice Lab harness."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from strata.agent import StrataAgent
from strata.config import StrataConfig
from strata.server import create_app
from strata.testing import run_voice_test_suite


def test_autonomous_voice_harness_all_scenarios_pass(tmp_path: Path) -> None:
    agent = StrataAgent(config=StrataConfig(mode="safety", decision_backend="local"), data_dir=tmp_path, headless=True)
    report = asyncio.run(run_voice_test_suite(agent, play_audio=False))
    assert report["passed"] is True, f"Voice harness failures: {report}"
    assert report["turns_passed"] == report["turns_total"]
    assert report["turns_total"] >= 9


def test_fastapi_endpoints_and_websocket(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # Health & Web UI
    assert client.get("/api/health").status_code == 200
    html = client.get("/")
    assert html.status_code == 200
    assert "STRATA" in html.text

    # State
    st = client.get("/api/state")
    assert st.status_code == 200
    assert "providers" in st.json()

    # Studio generate + adjust + image fetch
    gen = client.post("/api/studio/generate", json={"prompt": "Strata layered diagram"})
    assert gen.status_code == 200
    asset_id = gen.json()["id"]

    adj = client.post(f"/api/studio/{asset_id}/adjust", json={"warmth": 0.4})
    assert adj.status_code == 200
    assert adj.json()["adjustments"]["warmth"] == 0.4

    img_resp = client.get(f"/api/studio/{asset_id}/image")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"

    # Autonomous Voice Lab API
    lab = client.post("/api/voice-lab/run")
    assert lab.status_code == 200
    assert lab.json()["passed"] is True

    # WebSocket turn + Esc x2 hard stop
    with client.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"
        ws.send_json({"type": "turn", "input": "scroll down"})
        # Drain events until turn_result
        got_result = False
        for _ in range(5):
            msg = ws.receive_json()
            if msg["type"] == "turn_result":
                assert msg["data"]["route"] == "instant_command"
                got_result = True
                break
        assert got_result is True

        ws.send_json({"type": "escape"})
        ws.receive_json()
        ws.send_json({"type": "escape"})
        esc2 = ws.receive_json()
        assert esc2["data"]["hard_stop_triggered"] is True
