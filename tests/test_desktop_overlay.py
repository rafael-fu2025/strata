"""Unit tests for the native desktop overlay module, CLI integration, and server routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from strata import cli
from strata import desktop_overlay as desktop_overlay_mod
from strata.desktop_overlay import (
    InteractiveRect,
    OverlayProcessManager,
    build_overlay_command,
    build_overlay_url,
    build_server_url,
    is_overlay_backend_available,
    parse_interactive_rects,
    point_in_interactive_rects,
)
from strata.server import create_app


class _FakeProc:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self._returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        self._returncode = 0
        return 0

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9


def test_parse_interactive_rects_and_hit_testing() -> None:
    rects = parse_interactive_rects(
        [
            {"x": 400, "y": 14, "width": 320, "height": 48, "dpr": 1.25},
            {"x": float("nan"), "y": 10, "width": 100, "height": 40},
            {"x": 10, "y": 10, "width": 0, "height": 40},
            "invalid",
        ]
    )
    assert len(rects) == 1
    assert rects[0] == InteractiveRect(x=400.0, y=14.0, width=320.0, height=48.0, dpr=1.25)

    # JSON string & wrapped dict support
    from_json = parse_interactive_rects('[{"x": 100, "y": 20, "width": 200, "height": 40}]')
    assert len(from_json) == 1
    assert from_json[0].x == 100.0

    from_wrapped = parse_interactive_rects({"rects": [{"x": 50, "y": 10, "width": 80, "height": 30}]})
    assert len(from_wrapped) == 1
    assert from_wrapped[0].width == 80.0

    assert parse_interactive_rects("{broken json") == []
    assert parse_interactive_rects("") == []

    # Hit-testing with padding and window origin offset
    assert point_in_interactive_rects(550, 35, rects) is True
    assert point_in_interactive_rects(395, 35, rects, padding=8.0) is True
    assert point_in_interactive_rects(100, 500, rects, padding=8.0) is False
    assert point_in_interactive_rects(650, 135, rects, origin_x=100, origin_y=100) is True


def test_url_and_command_builders() -> None:
    assert build_server_url("0.0.0.0", 7742) == "http://127.0.0.1:7742"
    assert build_overlay_url("127.0.0.1", 8123) == "http://127.0.0.1:8123/overlay"
    assert build_overlay_url("127.0.0.1", 7742, "overlay?view=island") == "http://127.0.0.1:7742/overlay?view=island"

    cmd = build_overlay_command("127.0.0.1", 7742, python_executable="python-test")
    assert cmd == ["python-test", "-m", "strata.cli", "overlay", "--host", "127.0.0.1", "--port", "7742"]


def test_overlay_backend_available_in_venv() -> None:
    available, backend = is_overlay_backend_available()
    if available:
        assert backend == "pyside6-webengine"
    else:
        assert backend.startswith("missing:")


def test_overlay_backend_missing_parent_package_does_not_raise(monkeypatch) -> None:
    def raise_missing(name: str) -> None:
        raise ModuleNotFoundError("No module named 'PySide6'", name="PySide6")

    monkeypatch.setattr(desktop_overlay_mod.importlib.util, "find_spec", raise_missing)
    available, backend = is_overlay_backend_available()
    assert available is False
    assert backend == "missing:PySide6.QtWidgets,PySide6.QtWebEngineWidgets,PySide6.QtWebChannel"


def test_overlay_process_manager_lifecycle(monkeypatch) -> None:
    monkeypatch.setattr(desktop_overlay_mod, "is_overlay_backend_available", lambda: (True, "pyside6-webengine"))
    spawned: list[tuple[list[str], dict[str, Any]]] = []
    procs: list[_FakeProc] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        spawned.append((cmd, kwargs))
        p = _FakeProc(pid=5000 + len(procs))
        procs.append(p)
        return p

    mgr = OverlayProcessManager(host="127.0.0.1", port=7742, headless=False, popen_factory=fake_popen)
    st0 = mgr.status()
    assert st0["running"] is False
    assert st0["pid"] is None

    r1 = mgr.launch()
    assert r1["ok"] is True
    assert r1["already_running"] is False
    assert r1["running"] is True
    assert r1["pid"] == 5000
    assert len(spawned) == 1

    # Second launch without force_restart reuses running overlay
    r2 = mgr.launch()
    assert r2["ok"] is True
    assert r2["already_running"] is True
    assert len(spawned) == 1

    # Force restart terminates old process and starts a new one
    r3 = mgr.launch(force_restart=True)
    assert r3["ok"] is True
    assert r3["already_running"] is False
    assert procs[0].terminated is True
    assert r3["pid"] == 5001
    assert len(spawned) == 2

    # Stop terminates active process
    r_stop = mgr.stop()
    assert r_stop["ok"] is True
    assert r_stop["running"] is False
    assert procs[1].terminated is True


def test_server_overlay_routes_and_headless_safety(tmp_path: Path, monkeypatch) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    # /api/overlay/status works cleanly
    st = client.get("/api/overlay/status")
    assert st.status_code == 200
    body = st.json()
    assert body["running"] is False
    assert body["headless"] is True
    assert body["overlay_url"].endswith("/overlay")

    # Headless mode refuses to spawn a real GUI window
    launch_res = client.post("/api/overlay/launch", json={})
    assert launch_res.status_code == 200
    assert launch_res.json()["ok"] is False
    assert launch_res.json()["reason"] == "headless_mode"

    # Inject a fake popen factory on a non-headless manager to test real API launch/stop flow
    monkeypatch.setattr(desktop_overlay_mod, "is_overlay_backend_available", lambda: (True, "pyside6-webengine"))
    fake_procs: list[_FakeProc] = []
    app.state.overlay_manager = OverlayProcessManager(
        host="127.0.0.1",
        port=7742,
        headless=False,
        popen_factory=lambda _cmd, **_kw: (fake_procs.append(_FakeProc(pid=9901)) or fake_procs[-1]),
    )
    r_on = client.post("/api/overlay/launch")
    assert r_on.status_code == 200
    assert r_on.json()["ok"] is True
    assert r_on.json()["running"] is True
    assert r_on.json()["pid"] == 9901

    r_off = client.post("/api/overlay/stop")
    assert r_off.status_code == 200
    assert r_off.json()["running"] is False
    assert fake_procs[0].terminated is True

    # GET /overlay responds 200 if strata/web/overlay.html exists, else 404
    ov = client.get("/overlay")
    overlay_html_path = Path(__file__).resolve().parent.parent / "strata" / "web" / "overlay.html"
    if overlay_html_path.exists():
        assert ov.status_code == 200
    else:
        assert ov.status_code == 404


def test_cli_parser_and_serve_no_overlay_wiring(monkeypatch) -> None:
    parser = cli.build_parser()

    args_serve_default = parser.parse_args(["serve"])
    assert args_serve_default.command == "serve"
    assert args_serve_default.no_overlay is False

    args_serve_no_ov = parser.parse_args(["serve", "--no-overlay", "--port", "7799"])
    assert args_serve_no_ov.no_overlay is True
    assert args_serve_no_ov.port == 7799

    args_overlay = parser.parse_args(["overlay", "--host", "127.0.0.1", "--port", "7742", "--debug-border"])
    assert args_overlay.command == "overlay"
    assert args_overlay.host == "127.0.0.1"
    assert args_overlay.port == 7742
    assert args_overlay.debug_border is True

    # Verify `strata overlay` delegates to run_desktop_overlay
    called_overlay: dict[str, Any] = {}

    def fake_run_desktop_overlay(**kwargs: Any) -> int:
        called_overlay.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_desktop_overlay", fake_run_desktop_overlay)
    cli.main(["overlay", "--host", "127.0.0.1", "--port", "7788"])
    assert called_overlay["host"] == "127.0.0.1"
    assert called_overlay["port"] == 7788
    assert called_overlay["overlay_url"] == "http://127.0.0.1:7788/overlay"

    # Verify `strata serve --no-overlay` does NOT launch overlay
    launched: list[bool] = []
    monkeypatch.setattr(OverlayProcessManager, "launch", lambda self, **_kw: (launched.append(True) or {"ok": True}))
    monkeypatch.setattr(cli.uvicorn, "run", lambda *_a, **_kw: None)
    cli.main(["serve", "--no-overlay"])
    assert launched == []

    # Verify `strata serve` (default) DOES launch overlay and stops it on exit
    monkeypatch.setattr(cli, "is_overlay_backend_available", lambda: (True, "pyside6-webengine"))
    stopped: list[bool] = []
    monkeypatch.setattr(OverlayProcessManager, "stop", lambda self: (stopped.append(True) or {"ok": True}))
    cli.main(["serve"])
    assert launched == [True]
    assert stopped == [True]
