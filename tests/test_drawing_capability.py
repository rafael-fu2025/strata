"""Tests for the drawing capability (overlay freehand, OS ink strokes, draw_on_canvas).

Covers:
- Pure ink geometry / coordinate mapping (strata/desktop/ink.py)
- Live tool schema + system instruction routing
- Freehand annotation passthrough via the /ws/gemini-live dispatch (no grounding needed)
- draw_on_canvas dispatch (headless stroke execution, Word guidance, confirmation, paused)
- Risk policy: draw actions are safe in Safety and YOLO modes
- send_mouse_stroke / DesktopController draw_stroke (headless + mocked OS hooks)
- drag_ui coordinate fallback
- word_ink COM preparation with mocked win32com
- Analyst normalization of freehand / draw recommendations
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from strata.brain.analyst import _normalize_recommended_action
from strata.config import StrataConfig
from strata.decision.engine import assess_live_action_risk
from strata.desktop import ink as ink_geom
from strata.desktop import windows as win_mod
from strata.desktop import word_ink
from strata.desktop.controller import DesktopController
from strata.desktop.windows import MonitorInfo, VirtualDesktopBounds, WindowInfo
from strata.server import (
    build_gemini_live_system_instruction,
    build_gemini_live_tool_declarations,
    create_app,
)


# ---------------------------------------------------------------------------
# Pure geometry
# ---------------------------------------------------------------------------

def test_normalize_points_clamps_and_drops_malformed() -> None:
    pts = ink_geom.normalize_points([[0, 0], [1200, -5], ["bad", 1], [float("nan"), 2], [500, 500]])
    assert pts == [[0.0, 0.0], [1000.0, 0.0], [500.0, 500.0]]
    assert ink_geom.normalize_points([[1, 2]]) == []
    assert ink_geom.normalize_points("nope") == []
    assert ink_geom.normalize_points([[1, 2], [3, "x"]]) == []


def test_points_to_screen_px_negative_origin_monitor() -> None:
    bounds = {"x": -1920, "y": 0, "width": 1920, "height": 1080}
    px = ink_geom.points_to_screen_px([[0, 0], [500, 500], [1000, 1000]], bounds)
    assert px[0] == [-1920, 0]
    assert px[1] == [-960, 540]
    assert px[2] == [-1, 1079]


def test_build_stroke_plan_interpolates_and_has_down_up() -> None:
    bounds = {"x": 0, "y": 0, "width": 1001, "height": 1001}
    plan = ink_geom.build_stroke_plan([[0, 0], [1000, 0]], bounds, spacing_px=100)
    assert plan[0] == ("down", 0, 0)
    assert plan[-1] == ("up", 1000, 0)
    moves = [p for p in plan if p[0] == "move"]
    assert len(moves) >= 10
    assert all(p[0] in ("down", "move", "up") for p in plan)
    assert ink_geom.build_stroke_plan([[1, 1]], bounds) == []


def test_resolve_canvas_bounds_priority_and_viewport_meta() -> None:
    from strata.desktop.grounding import GroundedTarget

    g = GroundedTarget(
        found=True,
        x=-1500,
        y=260,
        rect={"x": -1600, "y": 240, "width": 200, "height": 40},
        screen_width=1920,
        screen_height=1080,
        screen_origin_x=-1920,
        monitor_index=2,
    )
    b = ink_geom.resolve_canvas_bounds(grounded=g)
    assert b["source"] == "grounded" and b["x"] == -1600 and b["width"] == 200 and b["monitor_index"] == 2

    win = WindowInfo(1, "Doc - Word", "WINWORD.EXE", -1920, 0, 1920, 1080, 2, False, True, 0)
    bw = ink_geom.resolve_canvas_bounds(window=win)
    assert bw["source"] == "window" and bw["x"] == -1920 and bw["monitor_index"] == 2

    mon = MonitorInfo(2, False, -1920, 0, 1920, 1080, 1.0, "Left")
    bm = ink_geom.resolve_canvas_bounds(monitor=mon)
    assert bm["source"] == "monitor" and bm["x"] == -1920
    assert ink_geom.resolve_canvas_bounds()["source"] == "fallback"

    vp = ink_geom.monitor_viewport_meta(monitor=mon)
    assert vp == {
        "screen_origin_x": -1920,
        "screen_origin_y": 0,
        "screen_width": 1920,
        "screen_height": 1080,
        "monitor_index": 2,
    }
    vp_g = ink_geom.monitor_viewport_meta(grounded=g)
    assert vp_g["screen_origin_x"] == -1920 and vp_g["monitor_index"] == 2


# ---------------------------------------------------------------------------
# Schemas, prompt, analyst normalization
# ---------------------------------------------------------------------------

def _tools_by_name() -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in build_gemini_live_tool_declarations()}


def test_tool_declarations_include_freehand_and_draw_on_canvas() -> None:
    tools = _tools_by_name()
    draw = tools["draw_annotation"]
    props = draw["parameters"]["properties"]
    assert "points" in props and "freehand" in props["shape"]["description"].lower()
    item_props = props["items"]["items"]["properties"]
    assert "points" in item_props
    assert "required" not in props["items"] or "target" not in props["items"].get("required", [])

    canvas = tools["draw_on_canvas"]
    cprops = canvas["parameters"]["properties"]
    assert canvas["parameters"]["required"] == ["points"]
    assert {"points", "window_hint", "target", "spacing_ms", "note"} <= set(cprops)
    assert "draw_annotation" in canvas["description"]

    drag = tools["drag_ui"]
    dprops = drag["parameters"]["properties"]
    assert {"from_x", "from_y", "to_x", "to_y"} <= set(dprops)
    assert "required" not in drag["parameters"]


def test_system_instruction_routes_canvas_drawing() -> None:
    instr = build_gemini_live_system_instruction(
        "test-model",
        "Test Provider",
        safety_mode="safety",
        tutor_mode=False,
        live_context_block="",
    )
    assert "draw_on_canvas" in instr
    assert "DRAWING ON A CANVAS / PAGE" in instr
    assert "draw_annotation" in instr


def test_analyst_normalizes_freehand_and_draw_points() -> None:
    a = _normalize_recommended_action(
        {"kind": "annotate", "shape": "freehand", "points": [[10, 20], [30, 40]], "note": "wave"}
    )
    assert a is not None and a["shape"] == "freehand" and a["points"] == [[10.0, 20.0], [30.0, 40.0]]

    d = _normalize_recommended_action({"kind": "draw", "points": [[0, 0], [1000, 1000]]})
    assert d is not None and d["kind"] == "draw" and d["shape"] == "freehand" and len(d["points"]) == 2

    assert _normalize_recommended_action({"kind": "draw"}) is None
    assert _normalize_recommended_action({"kind": "annotate", "shape": "freehand", "points": [[1, 1]]}) is None
    coerced = _normalize_recommended_action({"kind": "annotate", "target": "X", "shape": "zigzag"})
    assert coerced is not None and coerced["shape"] == "circle"


# ---------------------------------------------------------------------------
# Risk policy
# ---------------------------------------------------------------------------

def test_draw_actions_are_safe_in_safety_and_yolo_modes() -> None:
    for mode in ("safety", "yolo"):
        for kind in ("draw_on_canvas", "draw_stroke", "draw_annotation"):
            risk = assess_live_action_risk(kind, target="Delete icon", mode=mode)
            assert risk.requires_confirmation is False, (kind, mode)
            assert risk.risk_level == "none"


# ---------------------------------------------------------------------------
# send_mouse_stroke + controller draw_stroke
# ---------------------------------------------------------------------------

def test_send_mouse_stroke_flag_sequence_and_abort_release(monkeypatch) -> None:
    recorded: list[tuple[int, int, int]] = []

    def fake_send(x: int, y: int, flags: int = 0, *, bounds=None, mouse_data: int = 0) -> bool:
        recorded.append((x, y, flags))
        return True

    monkeypatch.setattr(win_mod, "send_mouse_input", fake_send)
    monkeypatch.setattr(win_mod, "ensure_dpi_awareness", lambda: True)
    monkeypatch.setattr(win_mod, "get_virtual_desktop_bounds", lambda: VirtualDesktopBounds(0, 0, 1920, 1080, []))
    monkeypatch.setattr(win_mod.sys, "platform", "win32")

    plan = [("down", 10, 10), ("move", 20, 20), ("move", 30, 30), ("up", 40, 40)]
    res = win_mod.send_mouse_stroke(plan, spacing_ms=2)
    assert res == {"ok": True, "events_sent": 4, "aborted": False, "reason": ""}
    assert recorded[0] == (10, 10, win_mod.MOUSEEVENTF_LEFTDOWN)
    assert recorded[1] == (20, 20, 0)
    assert recorded[-1] == (40, 40, win_mod.MOUSEEVENTF_LEFTUP)

    # Abort after the first event must still release the left button
    recorded.clear()
    calls = {"n": 0}

    def abort_after_first() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    res2 = win_mod.send_mouse_stroke(plan, spacing_ms=2, should_abort=abort_after_first)
    assert res2["aborted"] is True and res2["ok"] is False and res2["reason"] == "aborted"
    assert recorded[-1] == (10, 10, win_mod.MOUSEEVENTF_LEFTUP)

    assert win_mod.send_mouse_stroke([], spacing_ms=2)["reason"] == "empty-plan"

    monkeypatch.setattr(win_mod.sys, "platform", "linux")
    assert win_mod.send_mouse_stroke(plan)["reason"] == "unsupported-platform"


def test_controller_draw_stroke_headless_and_guards() -> None:
    ctrl = DesktopController(StrataConfig(), headless=True)
    out = ctrl.execute_action("draw_stroke", {"points_px": [[0, 0], [100, 100]], "spacing_px": 25, "spacing_ms": 2})
    assert out.startswith("Executed 'draw_stroke'") and "headless simulation mode" in out
    assert "Nothing to draw" in ctrl.execute_action("draw_stroke", {"points_px": []})

    ctrl.safety.paused = True
    assert ctrl.execute_action("draw_stroke", {"points_px": [[0, 0], [10, 10]]}).startswith("Paused:")
    ctrl.safety.paused = False
    ctrl.safety.hard_stopped = True
    assert ctrl.execute_action("draw_stroke", {"points_px": [[0, 0], [10, 10]]}).startswith("Blocked:")
    ctrl.safety.hard_stopped = False


def test_controller_draw_stroke_pyautogui_fallback(monkeypatch) -> None:
    class _FakePyAutoGUI:
        def __init__(self) -> None:
            self.calls: list[tuple[Any, ...]] = []
            self._pos = (5, 6)

        def position(self) -> tuple[int, int]:
            return self._pos

        def moveTo(self, x: int, y: int, duration: float = 0) -> None:
            self.calls.append(("moveTo", x, y))

        def mouseDown(self, button: str = "left") -> None:
            self.calls.append(("mouseDown", button))

        def mouseUp(self, button: str = "left") -> None:
            self.calls.append(("mouseUp", button))

    monkeypatch.setattr("strata.desktop.controller.sys.platform", "linux")
    ctrl = DesktopController(StrataConfig(), headless=True)
    ctrl.headless = False
    fake = _FakePyAutoGUI()
    ctrl._pyautogui = fake
    out = ctrl.execute_action(
        "draw_stroke", {"points_px": [[100, 100], [200, 200]], "spacing_px": 50, "spacing_ms": 2}
    )
    assert out.startswith("Drew stroke")
    names = [c[0] for c in fake.calls]
    assert names[0] == "moveTo" and names[1] == "mouseDown" and "mouseUp" in names
    assert names[-1] == "moveTo" and fake.calls[-1] == ("moveTo", 5, 6)


# ---------------------------------------------------------------------------
# word_ink (mocked COM)
# ---------------------------------------------------------------------------

def test_word_ink_prepare_paths(monkeypatch) -> None:
    monkeypatch.setattr(word_ink.sys, "platform", "linux")
    res = word_ink.prepare_word_for_ink("Document1 - Word")
    assert res["available"] is False and res["reason"] == "not-windows" and res["ready"] is False

    monkeypatch.setattr(word_ink.sys, "platform", "win32")
    monkeypatch.setattr(word_ink, "_com_client", lambda: None)
    assert word_ink.prepare_word_for_ink()["reason"] == "pywin32-not-installed"

    class _ClientNotRunning:
        @staticmethod
        def GetActiveObject(_prog: str) -> Any:
            raise RuntimeError("no running object")

    monkeypatch.setattr(word_ink, "_com_client", lambda: _ClientNotRunning)
    assert word_ink.prepare_word_for_ink()["reason"].startswith("word-not-running")

    class _View:
        def __init__(self, t: int) -> None:
            self.Type = t

    class _Window:
        def __init__(self, t: int) -> None:
            self.View = _View(t)

    class _App:
        def __init__(self, t: int) -> None:
            self.ActiveWindow = _Window(t)

    class _ClientRunning:
        def __init__(self, app: Any) -> None:
            self._app = app

        def GetActiveObject(self, _prog: str) -> Any:
            return self._app

    app = _App(1)  # not Print Layout -> should be switched to 3
    monkeypatch.setattr(word_ink, "_com_client", lambda: _ClientRunning(app))
    ok = word_ink.prepare_word_for_ink("Document1 - Word")
    assert ok["available"] is True and ok["ready"] is True and ok["engine"] == "word_com+os_input"
    assert app.ActiveWindow.View.Type == word_ink.WD_PRINT_VIEW

    class _BadView:
        @property
        def Type(self) -> int:
            raise RuntimeError("no view")

        @Type.setter
        def Type(self, _v: int) -> None:
            raise RuntimeError("no view")

    class _BadWindow:
        View = _BadView()

    class _BadApp:
        ActiveWindow = _BadWindow()

    monkeypatch.setattr(word_ink, "_com_client", lambda: _ClientRunning(_BadApp()))
    bad = word_ink.prepare_word_for_ink()
    assert bad["available"] is True and bad["ready"] is False and "Print Layout" in bad["message"]


# ---------------------------------------------------------------------------
# /ws/gemini-live dispatch tests
# ---------------------------------------------------------------------------

class _FakeUpstreamWS:
    def __init__(self, function_calls: list[dict[str, Any]]) -> None:
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._function_calls = function_calls

    async def __aenter__(self) -> "_FakeUpstreamWS":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def send(self, raw: str) -> None:
        payload = json.loads(raw)
        if "setup" in payload:
            await self._queue.put(json.dumps({"setupComplete": {}}))
            await self._queue.put(json.dumps({"toolCall": {"functionCalls": self._function_calls}}))
        elif "toolResponse" in payload:
            await self._queue.put(None)

    def __aiter__(self) -> "_FakeUpstreamWS":
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


def _run_live_tool_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    function_calls: list[dict[str, Any]],
    configure: Any = None,
) -> tuple[Any, Any, list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    app = create_app(data_dir=tmp_path, headless=True)
    agent = app.state.agent
    agent.key_pool.add_keys("gemini", "AIza-mock-gemini-key", label="Primary")
    if configure is not None:
        configure(app, agent)

    emitted: list[dict[str, Any]] = []

    async def _capture(ev: dict[str, Any]) -> None:
        emitted.append(ev)

    agent.add_event_listener(_capture)

    upstream_sent: list[dict[str, Any]] = []
    fake_holder: dict[str, _FakeUpstreamWS] = {}

    def _connect(*_a: Any, **_kw: Any) -> _FakeUpstreamWS:
        fake = _FakeUpstreamWS(function_calls)
        fake_holder["ws"] = fake
        return fake

    import websockets

    orig_send = _FakeUpstreamWS.send

    async def _send_and_record(self: _FakeUpstreamWS, raw: str) -> None:
        upstream_sent.append(json.loads(raw))
        await orig_send(self, raw)

    monkeypatch.setattr(_FakeUpstreamWS, "send", _send_and_record)
    monkeypatch.setattr(websockets, "connect", _connect)

    client = TestClient(app)
    with client.websocket_connect("/ws/gemini-live") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        for _ in range(16):
            try:
                ws.receive_json()
            except Exception:
                break

    tool_msgs = [m for m in upstream_sent if "toolResponse" in m]
    assert len(tool_msgs) == 1
    fn_resps = {r["id"]: r["response"] for r in tool_msgs[0]["toolResponse"]["functionResponses"]}
    return app, agent, emitted, fn_resps, upstream_sent


def test_ws_freehand_annotation_bypasses_grounding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("grounding must not be called for freehand points")

    monkeypatch.setattr("strata.desktop.grounding.ground_ui_target", _boom)
    monkeypatch.setattr("strata.desktop.grounding.ground_batch", _boom)
    monkeypatch.setattr("strata.desktop.grounding.ground_pair", _boom)

    calls = [
        {
            "id": "f1",
            "name": "draw_annotation",
            "args": {
                "shape": "freehand",
                "points": [[100, 100], [500, 500], [900, 900]],
                "note": "wave",
            },
        }
    ]
    _app, _agent, emitted, fn_resps, _sent = _run_live_tool_calls(tmp_path, monkeypatch, calls)

    assert fn_resps["f1"]["ok"] is True and len(fn_resps["f1"]["drawn"]) == 1
    anno = [e["data"] for e in emitted if e["type"] == "annotation_event" and e["data"].get("action") == "draw"]
    assert len(anno) == 1
    assert anno[0]["shape"] == "freehand"
    assert anno[0]["points"] == [[192, 108], [960, 540], [1727, 971]]
    assert anno[0]["screen_width"] == 1920 and anno[0]["monitor_index"] == 1
    assert anno[0]["note"] == "wave"


def test_ws_freehand_annotation_window_hint_uses_window_bounds_and_monitor_viewport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mon1 = MonitorInfo(1, True, 0, 0, 1920, 1080, 1.0, "Primary")
    mon2 = MonitorInfo(2, False, -1920, 0, 1920, 1080, 1.0, "Left")
    win = WindowInfo(77, "Excalidraw - Chrome", "chrome.exe", -1920, 0, 1920, 1080, 2, False, True, 0)

    def configure(_app: Any, agent: Any) -> None:
        agent.desktop.get_monitors = lambda: [mon1, mon2]  # type: ignore[method-assign]
        agent.desktop.find_window = lambda query, include_minimized=True: win  # type: ignore[method-assign]

    calls = [
        {
            "id": "f2",
            "name": "draw_annotation",
            "args": {
                "shape": "freehand",
                "points": [[0, 0], [500, 500], [1000, 1000]],
                "window_hint": "Excalidraw - Chrome",
            },
        }
    ]
    _app, _agent, emitted, fn_resps, _sent = _run_live_tool_calls(
        tmp_path, monkeypatch, calls, configure=configure
    )

    assert fn_resps["f2"]["ok"] is True
    anno = [e["data"] for e in emitted if e["type"] == "annotation_event" and e["data"].get("action") == "draw"]
    assert len(anno) == 1
    assert anno[0]["shape"] == "freehand"
    assert anno[0]["points"] == [[-1920, 0], [-960, 540], [-1, 1079]]
    assert anno[0]["screen_origin_x"] == -1920 and anno[0]["monitor_index"] == 2


def test_ws_draw_on_canvas_and_drag_coordinates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "strata.desktop.word_ink.prepare_word_for_ink",
        lambda title="": {
            "available": True,
            "ready": False,
            "engine": "os_input",
            "message": "Switch Word to Print Layout view (View > Print Layout) and select a pen on the Draw tab, then ask again.",
            "reason": "could-not-verify-print-layout: test",
        },
    )
    calls = [
        {
            "id": "d1",
            "name": "draw_on_canvas",
            "args": {"points": [[100, 100], [300, 200], [600, 400]], "window_hint": "Document1 - Word", "note": "sign"},
        },
        {
            "id": "d2",
            "name": "draw_on_canvas",
            "args": {"points": [[0, 0], [500, 500]], "window_hint": "Excalidraw - Chrome"},
        },
        {"id": "d3", "name": "draw_on_canvas", "args": {"points": [[1, 1]]}},
        {
            "id": "d4",
            "name": "drag_ui",
            "args": {"from_x": 100, "from_y": 120, "to_x": 400, "to_y": 420, "window_hint": "Excalidraw - Chrome"},
        },
    ]
    _app, _agent, emitted, fn_resps, _sent = _run_live_tool_calls(tmp_path, monkeypatch, calls)

    d1 = fn_resps["d1"]
    assert d1["ok"] is True and d1["engine"] == "os_input"
    assert d1["points_sent"] == 3 and d1["events"] > 3
    assert "Print Layout" in d1["message"]
    assert "Ctrl+Z" in d1["undo_hint"]
    assert d1["bounds"]["source"] == "monitor" and d1["bounds"]["width"] == 1920

    d2 = fn_resps["d2"]
    assert d2["ok"] is True and "Print Layout" not in d2["message"]

    d3 = fn_resps["d3"]
    assert d3["ok"] is False and "at least 2" in d3["error"]

    d4 = fn_resps["d4"]
    assert d4["ok"] is True and d4["method"] == "coordinates"
    assert d4["from"] == [100, 120] and d4["to"] == [400, 420]

    cursor_evs = [e["data"] for e in emitted if e["type"] == "cursor_event"]
    starts = [c for c in cursor_evs if c.get("action") == "drag_start"]
    drops = [c for c in cursor_evs if c.get("action") == "drag_drop"]
    assert len(starts) == 3 and len(drops) == 3


def test_ws_draw_on_canvas_paused_and_confirmation_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Paused state -> blocked without executing
    calls = [{"id": "p1", "name": "draw_on_canvas", "args": {"points": [[0, 0], [100, 100]]}}]

    def configure_paused(_app: Any, agent: Any) -> None:
        agent.desktop.safety.paused = True
        agent.desktop.safety.last_reason = "Paused automatically: user mouse input detected."

    _app, _agent, _emitted, fn_resps, _sent = _run_live_tool_calls(
        tmp_path / "paused", monkeypatch, calls, configure=configure_paused
    )
    assert fn_resps["p1"]["ok"] is False and "Paused" in fn_resps["p1"]["error"]

    # Confirmation path: when risk policy demands confirmation, register and return confirm_id
    import strata.decision.engine as decision_engine

    real_assess = decision_engine.assess_live_action_risk

    def _force_confirm(kind: str, **kw: Any) -> Any:
        res = real_assess(kind, **kw)
        if kind == "draw_on_canvas":
            res.requires_confirmation = True
            res.title = "Draw on canvas?"
            res.reason = "Forced confirmation for test"
        return res

    monkeypatch.setattr(decision_engine, "assess_live_action_risk", _force_confirm)
    calls2 = [{"id": "c1", "name": "draw_on_canvas", "args": {"points": [[0, 0], [500, 500]]}}]
    _app2, _agent2, emitted2, fn_resps2, _sent2 = _run_live_tool_calls(
        tmp_path / "confirm", monkeypatch, calls2
    )
    c1 = fn_resps2["c1"]
    assert c1["ok"] is False and c1["awaiting_confirmation"] is True and c1["confirm_id"].startswith("cfm_")
    assert any(e["type"] == "confirmation_required" for e in emitted2)


# ---------------------------------------------------------------------------
# Overlay renderer contract (real cursor-overlay.js via Node)
# ---------------------------------------------------------------------------

def test_cursor_overlay_freehand_renders_svg_path_via_node() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed in environment")
    repo_root = Path(__file__).resolve().parents[1]
    cursor_js_path = (repo_root / "strata" / "web" / "cursor-overlay.js").as_posix()
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeEl(tag) {
  const attrs = {};
  const classes = new Set();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    style: {},
    children,
    offsetWidth: 120,
    offsetHeight: 32,
    textContent: "",
    setAttribute(k, v) {
      attrs[k] = String(v);
      if (k === "class") {
        classes.clear();
        String(v).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
      }
    },
    getAttribute(k) { return attrs[k]; },
    appendChild(ch) { children.push(ch); ch.parentNode = el; return ch; },
    removeChild(ch) { const i = children.indexOf(ch); if (i >= 0) children.splice(i, 1); },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    contains(node) { return node === el || children.some((c) => c === node || (c.contains && c.contains(node))); },
    get firstChild() { return children[0] || null; },
    addEventListener() {},
    getBoundingClientRect() { return { left: 100, top: 100, width: 80, height: 32 }; },
    classList: {
      add(...xs) { xs.forEach((x) => classes.add(x)); },
      remove(...xs) { xs.forEach((x) => classes.delete(x)); },
      toggle(x, f) { if (f === undefined) { classes.has(x) ? classes.delete(x) : classes.add(x); } else if (f) classes.add(x); else classes.delete(x); },
      contains(x) { return classes.has(x); },
    },
    set className(v) { el.setAttribute("class", v); },
    get className() { return Array.from(classes).join(" "); },
  };
  return el;
}

const body = makeEl("body");
const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Promise,
  setTimeout: () => 1, clearTimeout: () => {}, requestAnimationFrame: () => 0,
  performance: { now: () => 1000 },
  document: {
    readyState: "complete",
    body,
    documentElement: { clientWidth: 1920, clientHeight: 1080, classList: { contains: () => false } },
    getElementById: (id) => {
      function find(node) {
        if (node.id === id) return node;
        for (const ch of node.children || []) { const r = find(ch); if (r) return r; }
        return null;
      }
      return find(body);
    },
    createElement: (tag) => makeEl(tag),
    createElementNS: (_ns, tag) => makeEl(tag),
    querySelector: () => null,
    addEventListener: () => {},
  },
  window: null,
};
sandbox.window = {
  innerWidth: 1920, innerHeight: 1080,
  matchMedia: () => ({ matches: true }),
  addEventListener: () => {},
  strataNative: { moveToMonitor() {} },
};
sandbox.globalThis = sandbox;

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(code, sandbox, { filename: "cursor-overlay.js" });
const C = sandbox.window.StrataCursor;
assert(C && typeof C.handleAnnotation === "function", "StrataCursor.handleAnnotation missing");

// Freehand stroke on negative-origin Monitor 2 (global px points from server)
C.handleAnnotation({
  action: "draw",
  shape: "freehand",
  points: [[-1728, 108], [-960, 540], [-193, 971], [-900, 700]],
  screen_origin_x: -1920,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
  monitor_index: 2,
  note: "wave",
  color: "coral",
});
const svg = sandbox.document.getElementById("strataAnnoSvg");
assert(svg, "Expected strataAnnoSvg node");
function findAll(node, cls, out) {
  out = out || [];
  if (node.classList && node.classList.contains(cls)) out.push(node);
  for (const ch of node.children || []) findAll(ch, cls, out);
  return out;
}
const paths = findAll(svg, "strata-anno-path");
assert.strictEqual(paths.length, 1, "Expected exactly one freehand stroke path, got " + paths.length);
const d = paths[0].getAttribute("d") || "";
assert(d.startsWith("M "), "Freehand path must start with M: " + d);
assert((d.match(/[MLCQ]/g) || []).length >= 3, "Freehand path must contain multiple segments: " + d);
assert.strictEqual(paths[0].getAttribute("stroke-width"), "3.2");

// Clearing removes the stroke
C.handleAnnotation({ action: "clear" });
assert.strictEqual(findAll(svg, "strata-anno-path").length, 0, "clear must remove freehand paths");
console.log("NODE_CURSOR_OVERLAY_FREEHAND_OK");
"""
    proc = subprocess.run(
        [node_bin, "-e", script, cursor_js_path],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:/nSTDOUT:/n{proc.stdout}/nSTDERR:/n{proc.stderr}"
    assert "NODE_CURSOR_OVERLAY_FREEHAND_OK" in proc.stdout


def test_ws_freehand_and_draw_on_canvas_with_grounded_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from strata.desktop.grounding import GroundedTarget

    async def _fake_ground_ui(target: str, _desktop: Any, _kp: Any, window_hint: str = "") -> GroundedTarget:
        return GroundedTarget(
            found=True,
            x=-1500,
            y=260,
            rect={"x": -1600, "y": 240, "width": 200, "height": 40},
            screen_width=1920,
            screen_height=1080,
            label=target,
            screen_origin_x=-1920,
            screen_origin_y=0,
            monitor_index=2,
            window_title="Excalidraw - Chrome",
        )

    monkeypatch.setattr("strata.desktop.grounding.ground_ui_target", _fake_ground_ui)
    calls = [
        {
            "id": "g1",
            "name": "draw_annotation",
            "args": {"shape": "freehand", "target": "Canvas", "points": [[0, 0], [1000, 1000]], "note": "edge"},
        },
        {
            "id": "g2",
            "name": "draw_on_canvas",
            "args": {"target": "Canvas", "points": [[0, 0], [500, 500]]},
        },
    ]
    _app, _agent, emitted, fn_resps, _sent = _run_live_tool_calls(tmp_path, monkeypatch, calls)

    assert fn_resps["g1"]["ok"] is True
    anno = [e["data"] for e in emitted if e["type"] == "annotation_event" and e["data"].get("action") == "draw"]
    assert len(anno) == 1
    assert anno[0]["shape"] == "freehand"
    assert anno[0]["points"] == [[-1600, 240], [-1401, 279]]
    assert anno[0]["screen_origin_x"] == -1920 and anno[0]["monitor_index"] == 2

    g2 = fn_resps["g2"]
    assert g2["ok"] is True
    assert g2["bounds"]["source"] == "grounded" and g2["bounds"]["width"] == 200
    cursor_evs = [e["data"] for e in emitted if e["type"] == "cursor_event"]
    starts = [c for c in cursor_evs if c.get("action") == "drag_start"]
    assert starts and starts[-1]["x"] == -1600 and starts[-1]["y"] == 240
    assert starts[-1]["screen_origin_x"] == -1920 and starts[-1]["monitor_index"] == 2


def test_ws_draw_window_hint_uses_screenshot_coordinates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A small window must not shift points the model read off the full screenshot."""
    from types import SimpleNamespace

    from strata.desktop.controller import DesktopController

    win = SimpleNamespace(title="Canvas", x=300, y=200, width=800, height=600, monitor_index=1, process_name="chrome")
    monkeypatch.setattr(DesktopController, "find_window", lambda self, *a, **k: win)
    calls = [{"id": "w1", "name": "draw_on_canvas", "args": {"points": [[500, 500], [600, 600]], "window_hint": "Canvas"}}]
    *_, fn_resps, _sent = _run_live_tool_calls(tmp_path, monkeypatch, calls)
    bounds = fn_resps["w1"]["bounds"]
    assert bounds["source"] == "monitor" and (bounds["x"], bounds["y"]) == (0, 0)
