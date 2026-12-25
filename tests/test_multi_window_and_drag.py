"""Comprehensive QA tests for Strata's Multi-Window, Multi-Monitor, File-Precision Grounding,
CF_HDROP Clipboard Copy, Windows OLE Drag-and-Drop, and Overlay/Live-Server Contracts.

100% headless-safe and Linux / no-PySide6 CI-safe.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from strata.brain.analyst import CustomAIAnalyst
from strata.config import ApiKeyEntry, CustomModelOption, CustomProvider, StrataConfig
from strata.desktop import windows as win_mod
from strata.desktop.controller import DesktopController
from strata.desktop.grammar import parse_instant_command
from strata.desktop.grounding import (
    GroundedTarget,
    _ground_batch_via_custom_endpoint,
    _ground_via_uia_cache_sync,
    _parse_file_query,
    _rect_center,
    _scan_hwnd_cached,
    _score_name_match,
    ground_pair,
)
from strata.desktop.screen_watcher import ScreenChangeWatcher
from strata.desktop.windows import (
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MonitorInfo,
    VirtualDesktopBounds,
    WindowInfo,
    build_ole_drag_plan,
    copy_file_to_clipboard,
    execute_ole_drag,
    find_window,
    get_virtual_desktop_bounds,
    list_monitors,
    list_open_windows,
    resolve_local_file,
    virtual_desktop_to_sendinput_abs,
)
from strata.desktop_overlay import (
    ScreenInfo,
    find_screen_for_point,
    move_overlay_to_monitor,
    resolve_monitor_target,
)
from strata.providers.keys import KeyPoolManager
from strata.server import (
    CursorEventRequest,
    build_gemini_live_system_instruction,
    build_gemini_live_tool_declarations,
    create_app,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_jpeg_bytes(color: tuple[int, int, int] = (24, 28, 36), size: tuple[int, int] = (320, 180)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


# =============================================================================
# 1. File-Name & File-Type Disambiguation + Multi-Window UIA Grounding
# =============================================================================


def test_grounding_file_disambiguation_pdf_vs_zip_and_variants() -> None:
    """Exact filename + file-type metadata decisively picks PDF over ZIP / prefixed siblings."""
    # Exact user-reported collision: hidden-extension Explorer names
    s_pdf = _score_name_match("magical-athlete.pdf", "magical-athlete", item_type="PDF File", control_type=50007)
    s_edge_pdf = _score_name_match(
        "magical-athlete.pdf", "magical-athlete", item_type="Microsoft Edge PDF Document", control_type=50007
    )
    s_acrobat_pdf = _score_name_match(
        "magical-athlete.pdf", "magical-athlete", item_type="Adobe Acrobat Document", control_type=50007
    )
    s_zip_long = _score_name_match(
        "magical-athlete.pdf",
        "magical-athlete-36-cards-cropped",
        item_type="Compressed (zipped) Folder",
        control_type=50007,
    )
    s_folder = _score_name_match(
        "magical-athlete.pdf",
        "magical-athlete",
        item_type="File folder",
        control_type=50007,
    )
    s_hidden_zip_trap = _score_name_match(
        "magical-athlete.pdf",
        "magical-athlete.pdf",
        item_type="Compressed (zipped) Folder",
        control_type=50007,
    )

    assert s_pdf >= 0.95
    assert s_edge_pdf >= 0.95
    assert s_acrobat_pdf >= 0.95
    assert s_zip_long < 0.35
    assert s_pdf - s_zip_long >= 0.65
    assert s_folder < 0.60
    assert s_hidden_zip_trap < 0.78  # Below UIA hit threshold

    # Generalized second filename ("report.pdf")
    r_pdf = _score_name_match("report.pdf", "report", item_type="PDF File", control_type=50007)
    r_zip = _score_name_match(
        "report.pdf", "report-2025-archive-cropped", item_type="Compressed (zipped) Folder", control_type=50007
    )
    r_pdf_longer = _score_name_match(
        "report.pdf", "report-2025-final-draft", item_type="PDF File", control_type=50007
    )
    assert r_pdf >= 0.95
    assert r_zip < 0.35
    assert r_pdf > r_pdf_longer

    # Space-separated type qualifier ("report pdf file" & "archive zip folder")
    assert (
        _score_name_match("report pdf file", "report", item_type="PDF File", control_type=50007)
        > _score_name_match("report pdf file", "report", item_type="Compressed (zipped) Folder", control_type=50007)
        + 0.45
    )
    assert (
        _score_name_match("bundle zip folder", "bundle", item_type="Compressed (zipped) Folder", control_type=50007)
        > _score_name_match("bundle zip folder", "bundle", item_type="File folder", control_type=50007) + 0.40
    )

    # Same-family extension conflict (.png vs .jpg)
    s_png = _score_name_match("banner.png", "banner.png", item_type="PNG File", control_type=50007)
    s_jpg = _score_name_match("banner.png", "banner.jpg", item_type="JPEG Image", control_type=50007)
    assert s_png >= 0.95
    assert s_png - s_jpg >= 0.25

    # Non-file UI label stays non-file query
    _phrase, _stem, req_ext, req_fam = _parse_file_query("Extract PDF Pages")
    assert req_ext == "" and req_fam == ""
    assert _score_name_match("Extract PDF Pages", "Extract PDF Pages", control_type=50000) == 1.0

    # Legacy 3-arg call signature remains 100% backwards-compatible
    legacy_score = _score_name_match("Settings", "settings", ["settings"])
    assert legacy_score == 1.0


def test_uia_two_pass_explorer_enrichment_and_negative_monitor_hitbox() -> None:
    """2-pass UIA Explorer scan enriches hidden-extension ListItems with System.ItemTypeText
    and targets the narrow System.ItemNameDisplay draggable hitbox on Monitor 2 (negative X)."""

    class _FakeEl:
        def __init__(
            self,
            *,
            name: str,
            ctype: int,
            rect: dict[str, int],
            auto_id: str = "",
            class_name: str = "UIItem",
            item_type: str = "",
            val_str: str = "",
            offscreen: bool = False,
        ) -> None:
            self.CachedName = name
            self.CachedControlType = ctype
            self.CachedBoundingRectangle = rect
            self.CachedAutomationId = auto_id
            self.CachedClassName = class_name
            self.CachedHelpText = ""
            self.CachedItemType = item_type
            self.CachedItemStatus = ""
            self.CachedIsOffscreen = offscreen
            self._val_str = val_str

        def GetCachedPropertyValue(self, pid: int) -> Any:
            return self._val_str if pid == 30045 else None

    class _FakeArr:
        def __init__(self, els: list[_FakeEl]) -> None:
            self._els = els
            self.Length = len(els)

        def GetElement(self, i: int) -> _FakeEl:
            return self._els[i]

    class _FakeRoot:
        def __init__(self, els: list[_FakeEl]) -> None:
            self._arr = _FakeArr(els)

        def FindAllBuildCache(self, _scope: int, _cond: Any, _cr: Any) -> _FakeArr:
            return self._arr

    class _FakeUIA:
        def __init__(self, els: list[_FakeEl]) -> None:
            self._root = _FakeRoot(els)

        def ElementFromHandle(self, _hwnd: int) -> _FakeRoot:
            return self._root

    # Explorer Downloads window on Monitor 2 at x = -1800..-1000
    fake_elements = [
        # Row 1: ZIP file (wide row 700px)
        _FakeEl(
            name="magical-athlete-36-cards-cropped",
            ctype=50007,
            rect={"left": -1780, "top": 200, "right": -1080, "bottom": 228},
        ),
        _FakeEl(
            name="Name",
            ctype=50004,
            auto_id="System.ItemNameDisplay",
            val_str="magical-athlete-36-cards-cropped",
            rect={"left": -1772, "top": 202, "right": -1520, "bottom": 226},
        ),
        _FakeEl(
            name="Type",
            ctype=50004,
            auto_id="System.ItemTypeText",
            val_str="Compressed (zipped) Folder",
            rect={"left": -1420, "top": 202, "right": -1200, "bottom": 226},
        ),
        # Row 2: PDF file (hidden extension; wide row 700px)
        _FakeEl(
            name="magical-athlete",
            ctype=50007,
            rect={"left": -1780, "top": 236, "right": -1080, "bottom": 264},
        ),
        _FakeEl(
            name="Name",
            ctype=50004,
            auto_id="System.ItemNameDisplay",
            val_str="magical-athlete",
            rect={"left": -1772, "top": 238, "right": -1600, "bottom": 262},
        ),
        _FakeEl(
            name="Type",
            ctype=50004,
            auto_id="System.ItemTypeText",
            val_str="Microsoft Edge PDF Document",
            rect={"left": -1420, "top": 238, "right": -1200, "bottom": 262},
        ),
    ]

    vbounds = VirtualDesktopBounds(
        x=-1920,
        y=0,
        width=3840,
        height=1080,
        monitors=[
            MonitorInfo(1, True, 0, 0, 1920, 1080, 1.0, "Primary"),
            MonitorInfo(2, False, -1920, 0, 1920, 1080, 1.0, "Left"),
        ],
    )

    best = _scan_hwnd_cached(
        hwnd=4242,
        tree_scope=4,
        cond=object(),
        target_query="magical-athlete.pdf",
        vbounds=vbounds,
        bonus=0.12,
        uia=_FakeUIA(fake_elements),
        cr=object(),
        best=None,
        window_title="Downloads - File Explorer",
    )
    assert best is not None
    score, cx, cy, label, rect, hwnd, win_title = best
    assert label == "magical-athlete"
    assert hwnd == 4242
    assert win_title == "Downloads - File Explorer"
    assert score >= 1.0
    # Center MUST be on the narrow System.ItemNameDisplay hitbox (-1772..-1600 -> -1686), NOT empty row middle (-1430)!
    assert -1772 <= cx <= -1600
    assert 238 <= cy <= 262
    assert rect["width"] <= 180


def test_window_scoped_and_multi_monitor_vision_offset_and_analyst_layout(monkeypatch, tmp_path: Path) -> None:
    """Tier 2 Vision offsets window-scoped & multi-monitor captures into global virtual coords,
    and CustomAIAnalyst injects live multi-monitor & open-windows layout."""
    cp = CustomProvider(
        id="mock-vision",
        name="Mock Vision",
        base_url="https://mock.vision.local/v1",
        default_model="vision-1",
        models=[CustomModelOption(id="vision-1", display_name="Vision 1")],
        api_format="openai_compatible",
        requires_api_key=True,
        enabled=True,
    )
    cfg = StrataConfig(
        active_provider="custom:mock-vision:vision-1",
        custom_providers=[cp],
        key_pools={"custom:mock-vision": [ApiKeyEntry(label="k1", key="sk-test", enabled=True)]},
    )
    key_pool = KeyPoolManager(cfg, data_dir=tmp_path)
    desktop = DesktopController(cfg, headless=False)

    mon1 = MonitorInfo(1, True, 0, 0, 1920, 1080, 1.0, "Primary")
    mon2 = MonitorInfo(2, False, -1920, 0, 1920, 1080, 1.0, "Left")
    vbounds = VirtualDesktopBounds(x=-1920, y=0, width=3840, height=1080, monitors=[mon1, mon2])
    win_explorer = WindowInfo(
        hwnd=202,
        title="Downloads - File Explorer",
        process_name="explorer.exe",
        x=-1800,
        y=100,
        width=800,
        height=600,
        monitor_index=2,
        is_minimized=False,
        is_foreground=False,
        z_order=1,
    )
    win_browser = WindowInfo(
        hwnd=101,
        title="Workspace - Chrome",
        process_name="chrome.exe",
        x=0,
        y=0,
        width=1920,
        height=1080,
        monitor_index=1,
        is_minimized=False,
        is_foreground=True,
        z_order=0,
    )

    desktop.get_screen_size = lambda: (1920, 1080)  # type: ignore[method-assign]
    desktop.get_active_window_title = lambda: win_browser.title  # type: ignore[method-assign]
    desktop.get_monitors = lambda: [mon1, mon2]  # type: ignore[method-assign]
    desktop.get_virtual_desktop = lambda: vbounds  # type: ignore[method-assign]
    desktop.list_windows = lambda include_minimized=True: [win_browser, win_explorer]  # type: ignore[method-assign]
    desktop.find_window = lambda q, include_minimized=True: (  # type: ignore[method-assign]
        win_explorer if "explorer" in q.lower() or "downloads" in q.lower() else win_browser
    )

    capture_calls: list[str] = []

    def fake_capture_window(hwnd: int, **_kw: Any) -> tuple[bytes, bool, int, int, int, int]:
        capture_calls.append(f"window:{hwnd}")
        return _make_jpeg_bytes(), False, -1800, 100, 800, 600

    def fake_capture_all(**_kw: Any) -> tuple[bytes, bool, int, int, int, int]:
        capture_calls.append("all_monitors")
        return _make_jpeg_bytes(), False, -1920, 0, 3840, 1080

    desktop.capture_window_jpeg = fake_capture_window  # type: ignore[method-assign]
    desktop.capture_all_monitors_jpeg = fake_capture_all  # type: ignore[method-assign]

    seen_prompts: list[str] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, *, headers: Any = None, json: dict[str, Any] | None = None) -> _FakeResp:
            msgs = (json or {}).get("messages") or []
            user_parts = msgs[-1]["content"]
            prompt_text = user_parts[-1]["text"] if isinstance(user_parts, list) else str(user_parts)
            seen_prompts.append(prompt_text)
            if "candidate_action" in prompt_text:
                content = {
                    "observed_state": "Two monitors with Explorer on Monitor 2 and Chrome on Monitor 1.",
                    "candidate_action": {
                        "kind": "drag",
                        "target": "report.pdf",
                        "to_target": "Drop files here",
                        "from_window": "Downloads",
                        "to_window": "Chrome",
                    },
                    "verification": {
                        "origin_exists_as_described": True,
                        "target_valid_and_unobstructed": True,
                        "consistent_with_user_hint": True,
                        "discrepancies": [],
                        "verified": True,
                        "verification_note": "Both windows visible.",
                    },
                    "answer": "Drag report.pdf from Downloads to Chrome.",
                    "confidence": 0.94,
                }
            else:
                # 500, 500 -> center of captured region
                content = {
                    "targets": [
                        {
                            "index": 0,
                            "query": "report.pdf",
                            "found": True,
                            "x": 500,
                            "y": 500,
                            "width": 100,
                            "height": 50,
                            "label": "report.pdf",
                        }
                    ]
                }
            import json as _json

            return _FakeResp({"choices": [{"message": {"content": _json.dumps(content)}}]})

    monkeypatch.setattr("strata.desktop.grounding.httpx.AsyncClient", _FakeClient)
    monkeypatch.setattr("strata.brain.analyst.httpx.AsyncClient", _FakeClient)

    # 1. Window-scoped vision capture on Monitor 2: origin (-1800, 100), size (800, 600) -> center (-1400, 400)
    res = asyncio.run(
        _ground_batch_via_custom_endpoint(["report.pdf"], desktop, key_pool, window_hint="Downloads")
    )
    assert capture_calls[-1] == "window:202"
    assert res[0].found is True
    assert res[0].x == -1400
    assert res[0].y == 400
    assert res[0].screen_origin_x == -1920
    assert res[0].screen_origin_y == 0
    assert res[0].monitor_index == 2
    assert res[0].window_hwnd == 202
    assert "FILE & ICON PRECISION RULE" in seen_prompts[-1]

    # 2. CustomAIAnalyst injects multi-monitor + open windows layout & captures all monitors
    analyst = CustomAIAnalyst(cfg)
    analysis = asyncio.run(analyst.analyze_screen("Move report.pdf to Chrome", desktop=desktop, key_pool=key_pool))
    assert capture_calls[-1] == "all_monitors"
    assert analysis.ok is True and analysis.verified is True
    assert analysis.recommended_action is not None
    assert analysis.recommended_action["from_window"] == "Downloads"
    assert analysis.recommended_action["to_window"] == "Chrome"
    assert "Monitors (2)" in seen_prompts[-1]
    assert "Downloads - File Explorer" in seen_prompts[-1]


# =============================================================================
# 2. Multi-Monitor Virtual Desktop Coordinate Math & Overlay Screen Resolution
# =============================================================================


def test_multi_monitor_coordinate_math_sendinput_rect_center_and_find_screen() -> None:
    mon1 = MonitorInfo(index=1, is_primary=True, x=0, y=0, width=1920, height=1080, scale_factor=1.25, name="Primary")
    mon2 = MonitorInfo(index=2, is_primary=False, x=-1920, y=0, width=1920, height=1080, scale_factor=1.0, name="Left")
    vbounds = VirtualDesktopBounds(x=-1920, y=0, width=3840, height=1080, monitors=[mon1, mon2])

    # virtual_desktop_to_sendinput_abs() maps negative secondary & positive primary strictly into 0..65535
    dx_tl, dy_tl = virtual_desktop_to_sendinput_abs(-1920, 0, vbounds)
    assert 0 <= dx_tl <= 32 and 0 <= dy_tl <= 64

    dx_m2_ctr, dy_m2_ctr = virtual_desktop_to_sendinput_abs(-960, 540, vbounds)
    assert abs(dx_m2_ctr - 16384) <= 32  # 25% of virtual width
    assert abs(dy_m2_ctr - 32768) <= 64  # 50% of virtual height

    dx_seam, dy_seam = virtual_desktop_to_sendinput_abs(0, 540, vbounds)
    assert abs(dx_seam - 32768) <= 32  # 50% seam between Monitor 2 and Monitor 1

    dx_m1_ctr, dy_m1_ctr = virtual_desktop_to_sendinput_abs(960, 540, vbounds)
    assert abs(dx_m1_ctr - 49152) <= 32  # 75% of virtual width

    dx_br, dy_br = virtual_desktop_to_sendinput_abs(1919, 1079, vbounds)
    assert 65480 <= dx_br <= 65535 and 65450 <= dy_br <= 65535

    # Out-of-bounds clamps cleanly inside 0..65535
    assert virtual_desktop_to_sendinput_abs(-9999, -500, vbounds)[0] >= 0
    assert virtual_desktop_to_sendinput_abs(99999, 99999, vbounds)[0] <= 65535

    # Vertical negative-Y monitor above primary
    top_bounds = VirtualDesktopBounds(
        x=0,
        y=-1080,
        width=1920,
        height=2160,
        monitors=[mon1, MonitorInfo(2, False, 0, -1080, 1920, 1080, 1.0, "Top")],
    )
    _tx, ty_top = virtual_desktop_to_sendinput_abs(960, -540, top_bounds)
    assert abs(ty_top - 16384) <= 64

    # _rect_center() accepts negative Monitor 2 rects (both VirtualDesktopBounds & 4-arg forms)
    neg_rect = {"left": -1600, "top": 240, "right": -1400, "bottom": 280}
    c1 = _rect_center(neg_rect, vbounds)
    assert c1 is not None
    assert c1[0] == -1500 and c1[1] == 260
    assert c1[2] == {"x": -1600, "y": 240, "width": 200, "height": 40}

    c2 = _rect_center(neg_rect, -1920, 0, 3840, 1080)
    assert c2 == c1

    # Completely off-virtual-desktop rect is rejected
    assert _rect_center({"left": -2500, "top": 100, "right": -2100, "bottom": 140}, vbounds) is None
    # Oversized full-monitor background container on Monitor 2 is rejected
    assert _rect_center({"left": -1900, "top": 10, "right": -20, "bottom": 1060}, vbounds) is None

    # find_screen_for_point() & resolve_monitor_target() in desktop_overlay.py (zero PySide6!)
    screens = [
        ScreenInfo(
            index=1,
            x=0,
            y=0,
            width=1536,
            height=864,
            dpr=1.25,
            is_primary=True,
            physical_x=0,
            physical_y=0,
            physical_width=1920,
            physical_height=1080,
            name="Primary",
        ),
        ScreenInfo(
            index=2,
            x=-1920,
            y=0,
            width=1920,
            height=1080,
            dpr=1.0,
            is_primary=False,
            physical_x=-1920,
            physical_y=0,
            physical_width=1920,
            physical_height=1080,
            name="Left",
        ),
    ]
    assert find_screen_for_point(-960, 540, screens) == screens[1]
    assert find_screen_for_point(-1, 540, screens) == screens[1]
    assert find_screen_for_point(0, 540, screens) == screens[0]  # Shared edge belongs cleanly to primary
    assert find_screen_for_point(1800, 900, screens) == screens[0]  # Physical px > logical width at 125% DPI
    assert find_screen_for_point(-2100, 540, screens) == screens[1]  # Nearest-monitor fallback
    assert resolve_monitor_target({"origin_x": -1920, "origin_y": 0, "monitor_index": 2}, screens) == screens[1]
    assert resolve_monitor_target(2, screens) == screens[1]
    assert move_overlay_to_monitor((-1500, 260), screens=screens) == screens[1]


# =============================================================================
# 3. Monitors, Windows, Window Search & CF_HDROP Local File Resolution
# =============================================================================


def test_monitors_windows_find_window_and_linux_ci_safety(monkeypatch) -> None:
    # Monitor enumeration & virtual desktop bounds work cleanly
    mons = list_monitors()
    assert len(mons) >= 1
    assert any(m.is_primary for m in mons)
    vd = get_virtual_desktop_bounds()
    assert vd.width > 0 and vd.height > 0

    # Window matching across title, process alias, and minimized/foreground tie-breakers
    sample_windows = [
        WindowInfo(101, "Extract PDF Pages - Google Chrome", "chrome.exe", 0, 0, 960, 1080, 1, False, True, 0),
        WindowInfo(102, "Downloads - File Explorer", "explorer.exe", -1920, 0, 960, 1080, 2, False, False, 1),
        WindowInfo(103, "Team Chat - Slack", "slack.exe", 100, 100, 1000, 700, 1, True, False, 2),
    ]
    assert find_window("Chrome", windows=sample_windows) == sample_windows[0]
    assert find_window("File Explorer", windows=sample_windows) == sample_windows[1]
    assert find_window("Downloads", windows=sample_windows) == sample_windows[1]
    assert find_window("Slack", include_minimized=True, windows=sample_windows) == sample_windows[2]
    assert find_window("Slack", include_minimized=False, windows=sample_windows) is None
    assert find_window("NonexistentApp999", windows=sample_windows) is None

    # Simulated Linux CI guard: zero Win32 ctypes calls, clean graceful returns
    monkeypatch.setattr(win_mod.sys, "platform", "linux")
    assert list_open_windows() == []
    focus_linux = win_mod.focus_window("Chrome")
    assert focus_linux["ok"] is False
    assert "Windows" in focus_linux["message"]


def test_copy_file_to_clipboard_exact_stem_and_ext_disambiguation(tmp_path: Path) -> None:
    """In a tmp_path Downloads folder with zip & prefixed collisions, exact stem + ext wins cleanly."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()

    # Create decoy ZIP and prefixed siblings FIRST (and even newer mtime on decoy!)
    pdf_main = downloads / "magical-athlete.pdf"
    pdf_main.write_bytes(b"%PDF-1.7 main")
    zip_decoy = downloads / "magical-athlete-36-cards-cropped.zip"
    zip_decoy.write_bytes(b"PK\x03\x04 decoy")
    pdf_report = downloads / "report.pdf"
    pdf_report.write_bytes(b"%PDF-1.7 report")
    zip_report = downloads / "report-2025-backup.zip"
    zip_report.write_bytes(b"PK\x03\x04 report zip")
    pdf_report_draft = downloads / "report-draft-v2.pdf"
    pdf_report_draft.write_bytes(b"%PDF-1.7 draft")
    only_zip = downloads / "bundle-assets.zip"
    only_zip.write_bytes(b"PK\x03\x04 bundle")

    search_dirs = [str(downloads)]

    # Exact stem + ext matches PDF (never ZIP)
    assert resolve_local_file("magical-athlete.pdf", search_dirs=search_dirs) == pdf_main.resolve()
    assert resolve_local_file("magical-athlete pdf", search_dirs=search_dirs) == pdf_main.resolve()
    assert resolve_local_file("report.pdf", search_dirs=search_dirs) == pdf_report.resolve()
    assert resolve_local_file("magical-athlete-36-cards-cropped.zip", search_dirs=search_dirs) == zip_decoy.resolve()

    # Wrong extension MUST NOT resolve to a different file type
    assert resolve_local_file("bundle-assets.pdf", search_dirs=search_dirs) is None

    # Headless DesktopController.copy_file_to_clipboard uses dry_run=True (never touches OS clipboard)
    desktop = DesktopController(StrataConfig(), headless=True)
    res_ok = desktop.copy_file_to_clipboard("magical-athlete.pdf", search_dirs=search_dirs)
    assert res_ok["ok"] is True
    assert res_ok["resolved"] is True
    assert res_ok["simulated"] is True
    assert res_ok["file_name"] == "magical-athlete.pdf"
    assert Path(res_ok["path"]).resolve() == pdf_main.resolve()
    assert res_ok["size_bytes"] == len(b"%PDF-1.7 main")

    res_miss = copy_file_to_clipboard("bundle-assets.pdf", search_dirs=search_dirs, dry_run=True)
    assert res_miss["ok"] is False
    assert res_miss["resolved"] is False


# =============================================================================
# 4. Windows OLE Drag Choreography Sequence & Headless / Abort / Watcher Safety
# =============================================================================


def test_ole_drag_choreography_headless_abort_and_watcher_suppression(monkeypatch) -> None:
    # 1. Verify full 5-phase OLE drag plan across negative-origin Monitor 2 -> Monitor 1
    plan = build_ole_drag_plan(-1400, 300, 480, 520, cx_drag=4, cy_drag=4, steps=24)
    phases = [s["phase"] for s in plan]
    assert phases[0] == "move_source"
    assert phases[1] == "left_down"
    assert phases[2] == "drag_nudge" and phases[3] == "drag_nudge"
    assert phases[-1] == "left_up"

    # Nudge exceeds SM_CXDRAG * 2 (= 8px) and pauses ~140ms for DoDragDrop
    nudge_step = plan[3]
    assert abs(nudge_step["x"] - (-1400)) >= 7
    assert nudge_step["delay_ms"] >= 120

    # Smooth multi-step interpolation (~24 steps) monotonically crosses from Monitor 2 to Monitor 1
    move_steps = [s for s in plan if s["phase"] == "drag_move"]
    assert len(move_steps) == 24
    xs = [s["x"] for s in move_steps]
    assert xs[0] < 0 and xs[-1] == 480
    assert all(xs[i] <= xs[i + 1] for i in range(len(xs) - 1))

    # Hover dwell + 2px wiggle at destination totals >= 300ms for HTML5 dragenter/dragover
    dwell_steps = [s for s in plan if s["phase"] in ("hover_dwell", "hover_wiggle")]
    assert sum(s["delay_ms"] for s in dwell_steps) >= 300
    assert any(s["phase"] == "hover_wiggle" and s["x"] == 482 for s in dwell_steps)

    # 2. Headless DesktopController executes drag cleanly without sleeping or crashing
    desktop = DesktopController(StrataConfig(), headless=True)
    out = desktop.execute_action("drag", {"from_x": -1400, "from_y": 300, "to_x": 480, "to_y": 520})
    assert "headless" in out.lower()
    assert desktop.action_log[-1]["ole_drag_steps"] == len(plan)

    # Physical hard-stop blocks drag cleanly
    desktop.safety.on_escape_pressed(now=1.0)
    desktop.safety.on_escape_pressed(now=1.2)
    assert "hard-stopped" in desktop.execute_action("drag", {"from_x": 0, "from_y": 0, "to_x": 100, "to_y": 100}).lower()
    desktop.safety.resume()

    # 3. execute_ole_drag() guarantees LEFTUP on mid-drag abort (mocked Win32, zero real OS input!)
    dispatched: list[tuple[int, int, int]] = []
    focused_hwnds: list[int] = []

    monkeypatch.setattr(win_mod.sys, "platform", "win32")
    monkeypatch.setattr(win_mod, "ensure_dpi_awareness", lambda: True)
    monkeypatch.setattr(win_mod, "get_root_window_at_point", lambda x, y: 777)
    monkeypatch.setattr(win_mod, "get_foreground_window_hwnd", lambda: 888)
    monkeypatch.setattr(
        win_mod,
        "get_window_info",
        lambda hwnd: WindowInfo(hwnd, "Downloads - File Explorer", "explorer.exe", -1920, 0, 900, 800, 2, False, False, 1),
    )
    monkeypatch.setattr(win_mod, "focus_window", lambda target: focused_hwnds.append(int(target)) or {"ok": True})
    monkeypatch.setattr(win_mod, "get_drag_thresholds", lambda: (4, 4))
    monkeypatch.setattr(win_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        win_mod,
        "send_mouse_input",
        lambda x, y, flags=0, **_kw: dispatched.append((x, y, flags)) or True,
    )

    vd = VirtualDesktopBounds(x=-1920, y=0, width=3840, height=1080, monitors=[])
    abort_counter = {"n": 0}

    def _abort_after_five() -> bool:
        abort_counter["n"] += 1
        return abort_counter["n"] > 5

    res_abort = execute_ole_drag(-1400, 300, 480, 520, bounds=vd, should_abort=_abort_after_five)
    assert focused_hwnds == [777]
    assert res_abort["aborted"] is True and res_abort["ok"] is False
    assert any(flags == MOUSEEVENTF_LEFTDOWN for _, _, flags in dispatched)
    # Critical safety invariant: final event MUST release the left mouse button!
    assert dispatched[-1][2] == MOUSEEVENTF_LEFTUP

    # 4. ScreenChangeWatcher mark_agent_action suppresses self-triggered drag frames cleanly
    watcher = ScreenChangeWatcher(desktop, agent_suppression_seconds=2.2)
    f_before = _make_jpeg_bytes((20, 20, 20))
    f_after = _make_jpeg_bytes((235, 235, 235))
    assert watcher.check_frame(f_before, "Browser", now=1.0) is None
    watcher.mark_agent_action(now=2.0)
    assert watcher.check_frame(f_after, "Browser", now=2.5) is None
    assert watcher.check_frame(f_after, "Browser", now=3.8) is None
    assert watcher.check_frame(f_after, "Browser", now=5.5) is None


# =============================================================================
# 5. Server `/ws/gemini-live` Tool Schema, Grammar, REST & E2E Multi-Monitor WS
# =============================================================================


def test_gemini_live_tool_declarations_schema_grammar_and_cursor_api(tmp_path: Path) -> None:
    decls = build_gemini_live_tool_declarations()
    by_name = {d["name"]: d for d in decls}

    # New generalized multi-window & clipboard tools
    for tool_name in ("list_open_windows", "focus_window", "copy_file_to_clipboard"):
        assert tool_name in by_name, f"Missing tool declaration: {tool_name}"

    assert "include_minimized" in by_name["list_open_windows"]["parameters"]["properties"]
    assert by_name["focus_window"]["parameters"]["required"] == ["window"]
    assert by_name["copy_file_to_clipboard"]["parameters"]["required"] == ["file_name"]

    # Upgraded multi-window parameters on existing tools
    for tool_name in ("click_ui", "move_cursor_to", "list_screen_elements", "draw_annotation"):
        assert "window_hint" in by_name[tool_name]["parameters"]["properties"], f"Missing window_hint on {tool_name}"

    for tool_name in ("drag_ui", "draw_annotation"):
        props = by_name[tool_name]["parameters"]["properties"]
        assert "from_window" in props and "to_window" in props, f"Missing from/to_window on {tool_name}"

    item_props = by_name["draw_annotation"]["parameters"]["properties"]["items"]["items"]["properties"]
    assert {"window_hint", "from_window", "to_window"} <= set(item_props.keys())

    # System instruction includes generalized single/multi-monitor cross-app playbook
    sys_inst = build_gemini_live_system_instruction(
        "DeepSeek V4.1 Flash", "Custom Proxy", safety_mode="safety", tutor_mode=False
    )
    for phrase in (
        "list_open_windows()",
        "copy_file_to_clipboard",
        "focus_window",
        "window_hint",
        "from_window",
        "to_window",
    ):
        assert phrase in sys_inst, f"Missing '{phrase}' in systemInstruction"

    # Quick window-switch instant grammar works & avoids hijacking mode/tab/multi-clause phrases
    cmd_focus = parse_instant_command("switch to Chrome")
    assert cmd_focus is not None and cmd_focus.action == "focus_window" and cmd_focus.params["window"] == "Chrome"
    cmd_exp = parse_instant_command("focus File Explorer window")
    assert cmd_exp is not None and cmd_exp.action == "focus_window" and cmd_exp.params["window"] == "File Explorer"
    assert parse_instant_command("switch to dark mode") is None
    assert parse_instant_command("focus Chrome and paste the file") is None

    # CursorEventRequest + POST /api/cursor/event accept drag_start/drag_move/drag_drop + negative origins
    req = CursorEventRequest(
        action="drag_start",
        x=-1400,
        y=300,
        screen_width=1920,
        screen_height=1080,
        screen_origin_x=-1920,
        screen_origin_y=0,
        monitor_index=2,
        caption="Dragging report.pdf",
    )
    assert req.screen_origin_x == -1920 and req.monitor_index == 2

    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)
    resp = client.post("/api/cursor/event", json=req.model_dump())
    assert resp.status_code == 200
    ev = resp.json()["event"]
    assert ev["action"] == "drag_start"
    assert ev["screen_origin_x"] == -1920
    assert ev["monitor_index"] == 2


def test_ws_gemini_live_multi_window_tool_dispatch_and_drag_events(tmp_path: Path, monkeypatch) -> None:
    """End-to-end mocked /ws/gemini-live dispatch validating multi-monitor payloads & drag_start/drag_drop."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    pdf_file = downloads / "report.pdf"
    pdf_file.write_bytes(b"%PDF-1.7 ok")
    (downloads / "report-old-backup.zip").write_bytes(b"PK\x03\x04 zip")

    app = create_app(data_dir=tmp_path, headless=True)
    agent = app.state.agent
    agent.key_pool.add_keys("gemini", "AIza-mock-gemini-key", label="Primary")

    mon1 = MonitorInfo(1, True, 0, 0, 1920, 1080, 1.0, "Primary")
    mon2 = MonitorInfo(2, False, -1920, 0, 1920, 1080, 1.0, "Left")
    vd = VirtualDesktopBounds(x=-1920, y=0, width=3840, height=1080, monitors=[mon1, mon2])
    win_chrome = WindowInfo(101, "Upload Page - Chrome", "chrome.exe", 0, 0, 1920, 1080, 1, False, True, 0)
    win_exp = WindowInfo(202, "Downloads - File Explorer", "explorer.exe", -1920, 0, 1920, 1080, 2, False, False, 1)

    agent.desktop.get_virtual_desktop = lambda: vd  # type: ignore[method-assign]
    agent.desktop.list_windows = lambda include_minimized=True: [win_chrome, win_exp]  # type: ignore[method-assign]
    agent.desktop.copy_file_to_clipboard = (  # type: ignore[method-assign]
        lambda fname, search_dirs=None: copy_file_to_clipboard(fname, search_dirs=[str(downloads)], dry_run=True)
    )

    emitted_events: list[dict[str, Any]] = []

    async def _capture_ev(ev: dict[str, Any]) -> None:
        emitted_events.append(ev)

    agent.add_event_listener(_capture_ev)

    ground_calls: list[dict[str, Any]] = []

    async def _fake_ground_ui(target: str, _desktop: Any, _kp: Any, window_hint: str = "") -> GroundedTarget:
        ground_calls.append({"fn": "ui", "target": target, "window_hint": window_hint})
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
            window_hwnd=202,
            window_title="Downloads - File Explorer",
        )

    async def _fake_ground_pair(
        src: str, dst: str, _desktop: Any, _kp: Any, from_window: str = "", to_window: str = ""
    ) -> tuple[GroundedTarget, GroundedTarget]:
        ground_calls.append({"fn": "pair", "src": src, "dst": dst, "from_window": from_window, "to_window": to_window})
        return (
            GroundedTarget(
                found=True,
                x=-1500,
                y=260,
                rect={"x": -1600, "y": 240, "width": 200, "height": 40},
                screen_width=1920,
                screen_height=1080,
                label=src,
                screen_origin_x=-1920,
                screen_origin_y=0,
                monitor_index=2,
                window_hwnd=202,
                window_title="Downloads - File Explorer",
            ),
            GroundedTarget(
                found=True,
                x=640,
                y=520,
                rect={"x": 440, "y": 400, "width": 400, "height": 240},
                screen_width=1920,
                screen_height=1080,
                label=dst,
                screen_origin_x=0,
                screen_origin_y=0,
                monitor_index=1,
                window_hwnd=101,
                window_title="Upload Page - Chrome",
            ),
        )

    monkeypatch.setattr("strata.desktop.grounding.ground_ui_target", _fake_ground_ui)
    monkeypatch.setattr("strata.desktop.grounding.ground_pair", _fake_ground_pair)

    upstream_sent: list[dict[str, Any]] = []

    class _FakeUpstreamWS:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def __aenter__(self) -> "_FakeUpstreamWS":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def send(self, raw: str) -> None:
            payload = json.loads(raw)
            upstream_sent.append(payload)
            if "setup" in payload:
                await self._queue.put(json.dumps({"setupComplete": {}}))
                await self._queue.put(
                    json.dumps(
                        {
                            "toolCall": {
                                "functionCalls": [
                                    {"id": "c1", "name": "list_open_windows", "args": {"include_minimized": True}},
                                    {"id": "c2", "name": "focus_window", "args": {"window": "Downloads"}},
                                    {"id": "c3", "name": "copy_file_to_clipboard", "args": {"file_name": "report.pdf"}},
                                    {
                                        "id": "c4",
                                        "name": "click_ui",
                                        "args": {"target": "report.pdf", "window_hint": "Downloads"},
                                    },
                                    {
                                        "id": "c5",
                                        "name": "drag_ui",
                                        "args": {
                                            "from_target": "report.pdf",
                                            "from_window": "Downloads",
                                            "to_target": "Drop files here",
                                            "to_window": "Chrome",
                                        },
                                    },
                                    {
                                        "id": "c6",
                                        "name": "draw_annotation",
                                        "args": {
                                            "shape": "arrow",
                                            "target": "report.pdf",
                                            "to_target": "Drop files here",
                                            "from_window": "Downloads",
                                            "to_window": "Chrome",
                                            "note": "Drop PDF here",
                                        },
                                    },
                                ]
                            }
                        }
                    )
                )
            elif "toolResponse" in payload:
                await self._queue.put(None)

        def __aiter__(self) -> "_FakeUpstreamWS":
            return self

        async def __anext__(self) -> str:
            item = await self._queue.get()
            if item is None:
                raise StopAsyncIteration
            return item

    import websockets

    monkeypatch.setattr(websockets, "connect", lambda *a, **kw: _FakeUpstreamWS())

    client = TestClient(app)
    with client.websocket_connect("/ws/gemini-live") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        # Drain tool_result notifications until upstream closes cleanly
        for _ in range(12):
            try:
                ws.receive_json()
            except Exception:
                break

    tool_resp_msgs = [m for m in upstream_sent if "toolResponse" in m]
    assert len(tool_resp_msgs) == 1
    fn_resps = {r["id"]: r["response"] for r in tool_resp_msgs[0]["toolResponse"]["functionResponses"]}

    assert fn_resps["c1"]["ok"] is True and fn_resps["c1"]["monitor_count"] == 2 and fn_resps["c1"]["window_count"] == 2
    assert fn_resps["c2"]["ok"] is True
    assert fn_resps["c3"]["ok"] is True and fn_resps["c3"]["file_name"] == "report.pdf"
    assert fn_resps["c4"]["ok"] is True and fn_resps["c4"]["monitor_index"] == 2
    assert fn_resps["c5"]["ok"] is True and fn_resps["c5"]["from_monitor"] == 2 and fn_resps["c5"]["to_monitor"] == 1
    assert fn_resps["c6"]["ok"] is True and len(fn_resps["c6"]["drawn"]) == 1

    # Grounding received exact window_hint / from_window / to_window
    assert any(c["fn"] == "ui" and c["window_hint"] == "Downloads" for c in ground_calls)
    assert any(c["fn"] == "pair" and c["from_window"] == "Downloads" and c["to_window"] == "Chrome" for c in ground_calls)

    # Emitted cursor_event sequence includes drag_start on Monitor 2 (-1920 origin) and drag_drop on Monitor 1 (0 origin)
    cursor_evs = [e["data"] for e in emitted_events if e["type"] == "cursor_event"]
    drag_starts = [c for c in cursor_evs if c.get("action") == "drag_start"]
    drag_drops = [c for c in cursor_evs if c.get("action") == "drag_drop"]
    assert len(drag_starts) == 1
    assert drag_starts[0]["x"] == -1500 and drag_starts[0]["screen_origin_x"] == -1920 and drag_starts[0]["monitor_index"] == 2
    assert len(drag_drops) == 1
    assert drag_drops[0]["x"] == 640 and drag_drops[0]["screen_origin_x"] == 0 and drag_drops[0]["monitor_index"] == 1

    # Emitted annotation_event preserves negative-origin multi-monitor metadata
    anno_evs = [e["data"] for e in emitted_events if e["type"] == "annotation_event" and e["data"].get("action") == "draw"]
    assert len(anno_evs) == 1
    assert anno_evs[0]["screen_origin_x"] == -1920
    assert anno_evs[0]["monitor_index"] == 2
    assert anno_evs[0]["points"] == [[-1500, 260], [640, 520]]


# =============================================================================
# 6. Multi-Monitor `cursor-overlay.js` Origin-Offset Coordinate Test (via Node)
#    + Dynamic Island Overlap & Generalization Guards
# =============================================================================


def test_cursor_overlay_js_multi_monitor_origin_offset_and_drag_via_node() -> None:
    """Runs the real `strata/web/cursor-overlay.js` inside Node with a minimal DOM mock to verify
    negative-origin coordinate mapping (100% & 125% DPI), monitor switching, drag UX, and annotations."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed in environment")

    cursor_js_path = (REPO_ROOT / "strata" / "web" / "cursor-overlay.js").as_posix()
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
const moveToMonitorCalls = [];

const sandbox = {
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Promise,
  setTimeout: (fn) => { return 1; },
  clearTimeout: () => {},
  requestAnimationFrame: () => 0,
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
  innerWidth: 1920,
  innerHeight: 1080,
  matchMedia: () => ({ matches: true }), // reduced motion => deterministic synchronous arrival
  addEventListener: () => {},
  strataNative: {
    moveToMonitor(ox, oy, idx) {
      moveToMonitorCalls.push([ox, oy, idx]);
    },
  },
};
sandbox.globalThis = sandbox;

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(code, sandbox, { filename: "cursor-overlay.js" });

const C = sandbox.window.StrataCursor;
assert(C && typeof C.mapScreenPoint === "function", "StrataCursor.mapScreenPoint missing");

// 1. 100% DPI negative-origin Monitor 2 (-1920, 0, 1920x1080)
const pt1 = C.mapScreenPoint(-960, 540, {
  screen_origin_x: -1920,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
});
assert.strictEqual(pt1.x, 960);
assert.strictEqual(pt1.y, 540);

// 2. 125% DPI viewport (1536x864 CSS px for 1920x1080 physical px) on negative-origin Monitor 2
sandbox.window.innerWidth = 1536;
sandbox.window.innerHeight = 864;
const pt2 = C.resolvePayloadPoint({
  x: -1440,
  y: 270,
  screen_origin_x: -1920,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
});
// (-1440 - (-1920)) * (1536 / 1920) = 480 * 0.8 = 384; 270 * 0.8 = 216
assert.strictEqual(Math.round(pt2.x), 384);
assert.strictEqual(Math.round(pt2.y), 216);

// 3. Top-stacked negative-Y monitor (0, -1080, 1920x1080)
sandbox.window.innerWidth = 1920;
sandbox.window.innerHeight = 1080;
const pt3 = C.mapScreenPoint(400, -540, {
  screen_origin_x: 0,
  screen_origin_y: -1080,
  screen_width: 1920,
  screen_height: 1080,
});
assert.strictEqual(pt3.x, 400);
assert.strictEqual(pt3.y, 540);

// 4. Drag lifecycle (drag_start -> drag_move -> drag_drop) + native monitor switching
C.handleEvent({
  action: "drag_start",
  x: -1500,
  y: 260,
  screen_origin_x: -1920,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
  monitor_index: 2,
});
assert.strictEqual(C.getState().dragging, true);
assert.strictEqual(C.getState().lastAction, "drag_start");
assert.strictEqual(Math.round(C.getState().x), 420);
assert.deepStrictEqual(moveToMonitorCalls[0], [-1920, 0, 2]);

C.handleEvent({
  action: "drag_drop",
  x: 640,
  y: 520,
  screen_origin_x: 0,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
  monitor_index: 1,
});
assert.strictEqual(C.getState().dragging, false);
assert.strictEqual(C.getState().lastAction, "drag_drop");
assert.strictEqual(Math.round(C.getState().x), 640);
assert.deepStrictEqual(moveToMonitorCalls[1], [0, 0, 1]);

// 5. Negative-origin annotation mapping places box accurately inside Monitor 2 viewport
C.handleAnnotation({
  action: "draw",
  shape: "box",
  rect: { x: -1600, y: 240, width: 200, height: 40 },
  screen_origin_x: -1920,
  screen_origin_y: 0,
  screen_width: 1920,
  screen_height: 1080,
  monitor_index: 2,
  note: "PDF file",
});
const annoLayer = sandbox.document.getElementById("strataAnnotationLayer");
const boxNode = annoLayer.children.find((n) => n.className === "strata-anno-box");
assert(boxNode, "Expected strata-anno-box node");
// (-1600 - (-1920)) = 320 -> box left = 320 - 4 = 316px
assert.strictEqual(boxNode.style.left, "316px");
console.log("NODE_CURSOR_OVERLAY_MULTI_MONITOR_OK");
"""
    proc = subprocess.run(
        [node_bin, "-e", script, cursor_js_path],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_CURSOR_OVERLAY_MULTI_MONITOR_OK" in proc.stdout


def test_dynamic_island_opaque_anti_overlap_and_generalization_guards() -> None:
    """Verifies Dynamic Island overlap fix (opaque surfaces + isolation) and zero app/filename hardcoding."""
    web_dir = REPO_ROOT / "strata" / "web"
    overlay_css = (web_dir / "overlay.css").read_text(encoding="utf-8")
    assert "--di-track-bg: #ECE8E0;" in overlay_css
    assert "--di-track-bg: #121313;" in overlay_css
    assert "isolation: isolate;" in overlay_css
    assert ".strata-drag-tether-svg" in overlay_css
    assert ".strata-drag-drop-ring" in overlay_css

    di_js = (web_dir / "dynamic-island.js").read_text(encoding="utf-8")
    assert "expanded || activeConfirmation" in di_js

    # Zero Ollama UI across all web assets
    for ui_file in ("overlay.html", "overlay.css", "dynamic-island.js", "cursor-overlay.js", "index.html", "styles.css", "app.js", "gemini-live-client.js"):
        assert "ollama" not in (web_dir / ui_file).read_text(encoding="utf-8").lower(), f"Ollama UI found in {ui_file}"

    # Zero app-specific / filename-specific hardcoding or hardcoded Gemini 2.5 Flash grounding across modified modules
    checked_modules = (
        "desktop/windows.py",
        "desktop/controller.py",
        "desktop/grounding.py",
        "desktop/grammar.py",
        "brain/analyst.py",
        "desktop_overlay.py",
        "server.py",
    )
    forbidden_patterns = (
        r"magical-athlete",
        r"smallpdf",
        r"lichess",
        r"chess\.com",
        r"checkmate",
        r"gemini-2\.5-flash",
    )
    for rel in checked_modules:
        src = (REPO_ROOT / "strata" / rel).read_text(encoding="utf-8").lower()
        for pat in forbidden_patterns:
            assert not re.search(pat, src), f"Forbidden hardcoded pattern '{pat}' found in strata/{rel}"
