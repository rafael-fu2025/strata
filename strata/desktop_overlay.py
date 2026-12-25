"""Native desktop overlay software for Strata (Floating Dynamic Island + Live Cursor).

Renders Strata's standalone `/overlay` view (Liquid Pill Dynamic Island + full-screen
live visual cursor) as a frameless, always-on-top, per-pixel transparent native desktop
window outside the browser.

- Windows: Uses PySide6 (`QtWebEngineWidgets` + `QWebChannel`) with Win32
  `WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE` and dynamic
  60Hz `WS_EX_TRANSPARENT` hit-testing so areas outside the interactive Dynamic Island
  rects are 100% click-through with zero shadow clipping.
- macOS / Linux: Gracefully falls back to Qt `WindowTransparentForInput` / region
  handling without requiring Win32 APIs.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import signal
import subprocess
import sys
import urllib.parse
import webbrowser
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

DEFAULT_OVERLAY_HOST = "127.0.0.1"
DEFAULT_OVERLAY_PORT = 7742
DEFAULT_HIT_PADDING_PX = 8.0

_ACTIVE_OVERLAY_WINDOW: Any | None = None


@dataclass(frozen=True)
class ScreenInfo:
    """Logical (Qt) and physical (virtual-desktop) geometry metadata for one screen."""

    index: int
    x: int
    y: int
    width: int
    height: int
    dpr: float = 1.0
    is_primary: bool = False
    physical_x: int | None = None
    physical_y: int | None = None
    physical_width: int | None = None
    physical_height: int | None = None
    name: str = ""

    @property
    def phys_x(self) -> int:
        return self.x if self.physical_x is None else self.physical_x

    @property
    def phys_y(self) -> int:
        return self.y if self.physical_y is None else self.physical_y

    @property
    def phys_width(self) -> int:
        return self.width if self.physical_width is None else self.physical_width

    @property
    def phys_height(self) -> int:
        return self.height if self.physical_height is None else self.physical_height

    def contains_point(
        self,
        px: float,
        py: float,
        *,
        physical: bool = True,
        inclusive: bool = False,
    ) -> bool:
        rx = self.phys_x if physical else self.x
        ry = self.phys_y if physical else self.y
        rw = self.phys_width if physical else self.width
        rh = self.phys_height if physical else self.height
        if rw <= 0 or rh <= 0:
            return False
        if inclusive:
            return rx <= px <= (rx + rw) and ry <= py <= (ry + rh)
        return rx <= px < (rx + rw) and ry <= py < (ry + rh)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "is_primary": self.is_primary,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "dpr": self.dpr,
            "physical_x": self.phys_x,
            "physical_y": self.phys_y,
            "physical_width": self.phys_width,
            "physical_height": self.phys_height,
        }


def _extract_screen_bounds(
    screen: Any,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]] | None:
    """Return ((phys_x, phys_y, phys_w, phys_h), (log_x, log_y, log_w, log_h)) for any screen-like object."""
    if isinstance(screen, ScreenInfo):
        if screen.width <= 0 or screen.height <= 0:
            return None
        phys = (
            float(screen.phys_x),
            float(screen.phys_y),
            float(screen.phys_width),
            float(screen.phys_height),
        )
        log = (float(screen.x), float(screen.y), float(screen.width), float(screen.height))
        return phys, log

    if isinstance(screen, dict):
        lx = _finite_float(screen.get("x", screen.get("left")))
        ly = _finite_float(screen.get("y", screen.get("top")))
        lw = _finite_float(screen.get("width", screen.get("w")))
        lh = _finite_float(screen.get("height", screen.get("h")))
        if lx is None or ly is None or lw is None or lh is None or lw <= 0 or lh <= 0:
            return None
        px = _finite_float(screen.get("physical_x"), lx)
        py = _finite_float(screen.get("physical_y"), ly)
        pw = _finite_float(screen.get("physical_width"), lw)
        ph = _finite_float(screen.get("physical_height"), lh)
        return (px if px is not None else lx, py if py is not None else ly, pw or lw, ph or lh), (
            lx,
            ly,
            lw,
            lh,
        )

    if isinstance(screen, (tuple, list)) and len(screen) >= 4:
        lx = _finite_float(screen[0])
        ly = _finite_float(screen[1])
        lw = _finite_float(screen[2])
        lh = _finite_float(screen[3])
        if lx is None or ly is None or lw is None or lh is None or lw <= 0 or lh <= 0:
            return None
        rect = (lx, ly, lw, lh)
        return rect, rect

    geom_fn = getattr(screen, "geometry", None)
    if callable(geom_fn):
        try:
            g = geom_fn()
            gx = _finite_float(g.x() if callable(getattr(g, "x", None)) else getattr(g, "x", None))
            gy = _finite_float(g.y() if callable(getattr(g, "y", None)) else getattr(g, "y", None))
            gw = _finite_float(g.width() if callable(getattr(g, "width", None)) else getattr(g, "width", None))
            gh = _finite_float(g.height() if callable(getattr(g, "height", None)) else getattr(g, "height", None))
        except Exception:
            return None
        if gx is None or gy is None or gw is None or gh is None or gw <= 0 or gh <= 0:
            return None
        dpr_attr = getattr(screen, "devicePixelRatio", None)
        dpr_val = dpr_attr() if callable(dpr_attr) else dpr_attr
        dpr = _finite_float(dpr_val, 1.0) or 1.0
        dpr = max(0.5, dpr)
        log = (gx, gy, gw, gh)
        phys = (gx, gy, float(round(gw * dpr)), float(round(gh * dpr)))
        return phys, log

    lx = _finite_float(getattr(screen, "x", None))
    ly = _finite_float(getattr(screen, "y", None))
    lw = _finite_float(getattr(screen, "width", None))
    lh = _finite_float(getattr(screen, "height", None))
    if lx is None or ly is None or lw is None or lh is None or lw <= 0 or lh <= 0:
        return None
    px = _finite_float(getattr(screen, "physical_x", None), lx)
    py = _finite_float(getattr(screen, "physical_y", None), ly)
    pw = _finite_float(getattr(screen, "physical_width", None), lw)
    ph = _finite_float(getattr(screen, "physical_height", None), lh)
    return (px if px is not None else lx, py if py is not None else ly, pw or lw, ph or lh), (
        lx,
        ly,
        lw,
        lh,
    )


def _is_primary_screen(screen: Any) -> bool:
    if isinstance(screen, dict):
        return bool(screen.get("is_primary"))
    val = getattr(screen, "is_primary", False)
    return bool(val() if callable(val) else val)


def _screen_index(screen: Any) -> int | None:
    raw = screen.get("index") if isinstance(screen, dict) else getattr(screen, "index", None)
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _pick_primary_screen(screen_list: list[Any]) -> Any | None:
    if not screen_list:
        return None
    for s in screen_list:
        if _is_primary_screen(s):
            return s
    return screen_list[0]


def _rect_contains(rect: tuple[float, float, float, float], px: float, py: float, *, inclusive: bool = False) -> bool:
    rx, ry, rw, rh = rect
    if rw <= 0 or rh <= 0:
        return False
    if inclusive:
        return rx <= px <= (rx + rw) and ry <= py <= (ry + rh)
    return rx <= px < (rx + rw) and ry <= py < (ry + rh)


def _rect_dist_sq(rect: tuple[float, float, float, float], px: float, py: float) -> float:
    rx, ry, rw, rh = rect
    cx = min(max(px, rx), rx + rw)
    cy = min(max(py, ry), ry + rh)
    return (px - cx) ** 2 + (py - cy) ** 2


def find_screen_for_point(x: float, y: float, screens: Iterable[Any]) -> Any | None:
    """Return the screen containing virtual-desktop point (x, y), with nearest-monitor fallback.

    Supports negative secondary-monitor coordinates and mixed-DPI screens, and works with
    `ScreenInfo`, `MonitorInfo`, plain dicts, `(x, y, w, h)` tuples, or Qt `QScreen` objects.
    CI-safe: never imports PySide6.
    """
    screen_list = list(screens or [])
    if not screen_list:
        return None

    px = _finite_float(x)
    py = _finite_float(y)
    if px is None or py is None:
        return _pick_primary_screen(screen_list)

    entries: list[tuple[Any, tuple[float, float, float, float], tuple[float, float, float, float]]] = []
    for s in screen_list:
        bounds = _extract_screen_bounds(s)
        if bounds is not None:
            entries.append((s, bounds[0], bounds[1]))
    if not entries:
        return _pick_primary_screen(screen_list)

    # 1. Exact half-open physical containment (clean on shared monitor edges like x = 0)
    for s, phys, _log in entries:
        if _rect_contains(phys, px, py, inclusive=False):
            return s

    # 2. Exact half-open logical containment (when caller passes Qt logical coordinates)
    for s, phys, log in entries:
        if log != phys and _rect_contains(log, px, py, inclusive=False):
            return s

    # 3. Inclusive boundary match (handles right/bottom edge pixel)
    for s, phys, _log in entries:
        if _rect_contains(phys, px, py, inclusive=True):
            return s
    for s, phys, log in entries:
        if log != phys and _rect_contains(log, px, py, inclusive=True):
            return s

    # 4. Nearest-monitor fallback (non-rectangular monitor dead-zones / slight overshoot)
    best_screen = entries[0][0]
    best_dist = _rect_dist_sq(entries[0][1], px, py)
    for s, phys, _log in entries[1:]:
        d2 = _rect_dist_sq(phys, px, py)
        if d2 < best_dist:
            best_dist = d2
            best_screen = s
    return best_screen


def resolve_monitor_target(monitor_index_or_point: Any, screens: Iterable[Any]) -> Any | None:
    """Resolve a 1-based monitor index, `(x, y)` point, or payload dict to a target screen."""
    screen_list = list(screens or [])
    if not screen_list:
        return None
    if monitor_index_or_point is None or isinstance(monitor_index_or_point, bool):
        return _pick_primary_screen(screen_list)

    if isinstance(monitor_index_or_point, int):
        for s in screen_list:
            if _screen_index(s) == monitor_index_or_point:
                return s
        if 1 <= monitor_index_or_point <= len(screen_list):
            return screen_list[monitor_index_or_point - 1]
        return _pick_primary_screen(screen_list)

    if isinstance(monitor_index_or_point, (tuple, list)) and len(monitor_index_or_point) >= 2:
        return find_screen_for_point(monitor_index_or_point[0], monitor_index_or_point[1], screen_list)

    if isinstance(monitor_index_or_point, dict):
        px = _finite_float(monitor_index_or_point.get("x"))
        py = _finite_float(monitor_index_or_point.get("y"))
        if px is not None and py is not None:
            return find_screen_for_point(px, py, screen_list)

        ox = _finite_float(
            monitor_index_or_point.get("origin_x", monitor_index_or_point.get("screen_origin_x"))
        )
        oy = _finite_float(
            monitor_index_or_point.get("origin_y", monitor_index_or_point.get("screen_origin_y"))
        )
        raw_idx = monitor_index_or_point.get("monitor_index", monitor_index_or_point.get("index"))
        idx_val: int | None = None
        if raw_idx is not None and not isinstance(raw_idx, bool):
            try:
                parsed_idx = int(raw_idx)
                if parsed_idx >= 1:
                    idx_val = parsed_idx
            except (TypeError, ValueError):
                idx_val = None

        if ox is not None and oy is not None:
            # Prefer exact origin match (immune to monitor enumeration order differences)
            if ox != 0.0 or oy != 0.0 or idx_val in (None, 1):
                for s in screen_list:
                    bounds = _extract_screen_bounds(s)
                    if bounds is not None:
                        phys, log = bounds
                        if (abs(phys[0] - ox) <= 2.0 and abs(phys[1] - oy) <= 2.0) or (
                            abs(log[0] - ox) <= 2.0 and abs(log[1] - oy) <= 2.0
                        ):
                            return s
                return find_screen_for_point(ox + 8.0, oy + 8.0, screen_list)

        if idx_val is not None:
            return resolve_monitor_target(idx_val, screen_list)
        return _pick_primary_screen(screen_list)

    for s in screen_list:
        if s is monitor_index_or_point:
            return s
    return _pick_primary_screen(screen_list)


def move_overlay_to_monitor(
    monitor_index_or_point: Any,
    *,
    window: Any | None = None,
    screens: Iterable[Any] | None = None,
) -> Any | None:
    """Move the active native desktop overlay window to a target monitor (or resolve in CI/headless mode).

    Accepts a 1-based monitor index, an `(x, y)` virtual-desktop point tuple, or a dict with
    `origin_x`/`origin_y`/`monitor_index`/`x`/`y`.
    """
    target_window = window if window is not None else _ACTIVE_OVERLAY_WINDOW
    if target_window is not None and hasattr(target_window, "move_overlay_to_monitor"):
        return target_window.move_overlay_to_monitor(monitor_index_or_point)
    if screens is not None:
        return resolve_monitor_target(monitor_index_or_point, screens)
    return None


def _win32_physical_monitor_rects() -> dict[str, tuple[int, int, int, int, bool]]:
    """Return `{device_name: (x, y, width, height, is_primary)}` via Win32 EnumDisplayMonitors."""
    if sys.platform != "win32":
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        class _MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", ctypes.c_wchar * 32),
            ]

        user32 = ctypes.windll.user32
        result: dict[str, tuple[int, int, int, int, bool]] = {}

        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def _callback(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> bool:
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w > 0 and h > 0:
                    result[str(info.szDevice)] = (
                        int(r.left),
                        int(r.top),
                        w,
                        h,
                        bool(info.dwFlags & 1),
                    )
            return True

        cb = monitor_enum_proc(_callback)
        user32.EnumDisplayMonitors(None, None, cb, 0)
        return result
    except Exception:
        return {}


@dataclass(frozen=True)
class InteractiveRect:
    """Logical viewport rectangle (CSS px) that should capture pointer input."""

    x: float
    y: float
    width: float
    height: float
    dpr: float = 1.0

    def contains(self, px: float, py: float, padding: float = DEFAULT_HIT_PADDING_PX) -> bool:
        if self.width <= 0 or self.height <= 0:
            return False
        return (
            (self.x - padding) <= px <= (self.x + self.width + padding)
            and (self.y - padding) <= py <= (self.y + self.height + padding)
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "dpr": self.dpr,
        }


def _finite_float(val: Any, default: float | None = None) -> float | None:
    if isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return num


def parse_interactive_rects(raw: Any) -> list[InteractiveRect]:
    """Parse interactive rects from a JSON string or list of dict/rect objects."""
    data = raw
    if isinstance(raw, str):
        raw_str = raw.strip()
        if not raw_str:
            return []
        try:
            data = json.loads(raw_str)
        except (json.JSONDecodeError, ValueError):
            return []

    if isinstance(data, dict) and "rects" in data:
        data = data["rects"]

    if not isinstance(data, (list, tuple)):
        return []

    parsed: list[InteractiveRect] = []
    for item in data:
        if isinstance(item, InteractiveRect):
            if item.width > 0 and item.height > 0:
                parsed.append(item)
            continue
        if not isinstance(item, dict):
            continue
        x = _finite_float(item.get("x"))
        y = _finite_float(item.get("y"))
        width = _finite_float(item.get("width"))
        height = _finite_float(item.get("height"))
        dpr = _finite_float(item.get("dpr"), 1.0) or 1.0
        if x is None or y is None or width is None or height is None:
            continue
        if width <= 0 or height <= 0:
            continue
        parsed.append(
            InteractiveRect(
                x=x,
                y=y,
                width=width,
                height=height,
                dpr=max(0.5, dpr),
            )
        )
    return parsed


def point_in_interactive_rects(
    px: float,
    py: float,
    rects: Iterable[InteractiveRect],
    *,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
    padding: float = DEFAULT_HIT_PADDING_PX,
) -> bool:
    """Return True if global logical point (px, py) falls inside any interactive rect."""
    local_x = px - origin_x
    local_y = py - origin_y
    return any(rect.contains(local_x, local_y, padding=padding) for rect in rects)


def build_server_url(host: str = DEFAULT_OVERLAY_HOST, port: int = DEFAULT_OVERLAY_PORT) -> str:
    clean_host = host.strip() if host else DEFAULT_OVERLAY_HOST
    if clean_host in ("0.0.0.0", "::", ""):
        clean_host = "127.0.0.1"
    return f"http://{clean_host}:{int(port)}"


def build_overlay_url(
    host: str = DEFAULT_OVERLAY_HOST,
    port: int = DEFAULT_OVERLAY_PORT,
    path: str = "/overlay",
) -> str:
    base = build_server_url(host=host, port=port)
    clean_path = path if path.startswith("/") else f"/{path}"
    return f"{base}{clean_path}"


def _module_available(module_name: str) -> bool:
    """Return True if a (possibly dotted) module can be found without importing it or raising."""
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def is_overlay_backend_available() -> tuple[bool, str]:
    """Check whether the native PySide6 QtWebEngine overlay backend is installed."""
    has_widgets = _module_available("PySide6.QtWidgets")
    has_webengine = _module_available("PySide6.QtWebEngineWidgets")
    has_webchannel = _module_available("PySide6.QtWebChannel")
    if has_widgets and has_webengine and has_webchannel:
        return True, "pyside6-webengine"
    missing = []
    if not has_widgets:
        missing.append("PySide6.QtWidgets")
    if not has_webengine:
        missing.append("PySide6.QtWebEngineWidgets")
    if not has_webchannel:
        missing.append("PySide6.QtWebChannel")
    return False, f"missing:{','.join(missing)}"


def build_overlay_command(
    host: str = DEFAULT_OVERLAY_HOST,
    port: int = DEFAULT_OVERLAY_PORT,
    *,
    python_executable: str | None = None,
) -> list[str]:
    exe = python_executable or sys.executable
    return [
        exe,
        "-m",
        "strata.cli",
        "overlay",
        "--host",
        str(host),
        "--port",
        str(int(port)),
    ]


class OverlayProcessManager:
    """Lifecycle manager for the Strata native desktop overlay subprocess."""

    def __init__(
        self,
        host: str = DEFAULT_OVERLAY_HOST,
        port: int = DEFAULT_OVERLAY_PORT,
        *,
        headless: bool = False,
        popen_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.headless = headless
        self._popen_factory = popen_factory or subprocess.Popen
        self._proc: Any | None = None

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> int | None:
        if not self.is_running or self._proc is None:
            return None
        return getattr(self._proc, "pid", None)

    def status(self) -> dict[str, Any]:
        available, backend = is_overlay_backend_available()
        return {
            "running": self.is_running,
            "pid": self.pid,
            "backend_available": available,
            "backend": backend,
            "overlay_url": build_overlay_url(self.host, self.port),
            "platform": sys.platform,
            "headless": self.headless,
        }

    def launch(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        force_restart: bool = False,
    ) -> dict[str, Any]:
        if host:
            self.host = host
        if port is not None:
            self.port = int(port)

        if self.headless:
            return {"ok": False, "reason": "headless_mode", **self.status()}

        available, _ = is_overlay_backend_available()
        if not available:
            return {"ok": False, "reason": "backend_unavailable", **self.status()}

        if self.is_running:
            if not force_restart:
                return {"ok": True, "already_running": True, **self.status()}
            self.stop()

        cmd = build_overlay_command(self.host, self.port)
        popen_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = self._popen_factory(cmd, **popen_kwargs)
        return {"ok": True, "already_running": False, **self.status()}

    def stop(self) -> dict[str, Any]:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    return {"ok": False, **self.status()}
        return {"ok": True, **self.status()}


# --- Win32 transparent click-through helpers ---

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_HWND_TOPMOST = -1


def _win32_apply_overlay_styles(hwnd: int, *, click_through: bool = True) -> bool:
    """Apply Win32 extended styles for always-on-top transparent overlay."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        ex_style |= _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_TOPMOST | _WS_EX_NOACTIVATE
        if click_through:
            ex_style |= _WS_EX_TRANSPARENT
        else:
            ex_style &= ~_WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, ex_style)
        user32.SetWindowPos(
            hwnd,
            _HWND_TOPMOST,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        )
        return True
    except (AttributeError, OSError):
        return False


def _win32_set_click_through(hwnd: int, click_through: bool) -> bool:
    """Toggle WS_EX_TRANSPARENT on a Win32 HWND without flickering or stealing focus."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if click_through:
            new_style = ex_style | _WS_EX_TRANSPARENT
        else:
            new_style = ex_style & ~_WS_EX_TRANSPARENT
        if new_style != ex_style:
            user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
        return True
    except (AttributeError, OSError):
        return False


# --- Injected JavaScript bridge for QWebChannel ---

_BRIDGE_BOOTSTRAP_JS = r"""
(function () {
  if (window.__strataNativeBootstrapped) return;
  window.__strataNativeBootstrapped = true;

  var pendingRects = null;
  var pendingMonitor = null;
  var channelObj = null;

  function serializeRects(rects) {
    if (typeof rects === 'string') return rects;
    try {
      return JSON.stringify(rects || []);
    } catch (_err) {
      return '[]';
    }
  }

  window.strataNative = {
    isNativeOverlay: true,
    setInteractiveRects: function (rects) {
      var payload = serializeRects(rects);
      if (channelObj && typeof channelObj.setInteractiveRects === 'function') {
        channelObj.setInteractiveRects(payload);
      } else {
        pendingRects = payload;
      }
    },
    moveToMonitor: function (originX, originY, monitorIndex) {
      var ox = Number(originX);
      var oy = Number(originY);
      var idx = Number(monitorIndex);
      if (!Number.isFinite(ox)) ox = 0;
      if (!Number.isFinite(oy)) oy = 0;
      if (!Number.isFinite(idx)) idx = 0;
      if (channelObj && typeof channelObj.moveToMonitor === 'function') {
        channelObj.moveToMonitor(ox, oy, Math.round(idx));
      } else {
        pendingMonitor = [ox, oy, Math.round(idx)];
      }
    },
    openConsole: function () {
      if (channelObj && typeof channelObj.openConsole === 'function') {
        channelObj.openConsole();
      }
    },
    closeOverlay: function () {
      if (channelObj && typeof channelObj.closeOverlay === 'function') {
        channelObj.closeOverlay();
      }
    },
  };

  function connectChannel() {
    if (typeof QWebChannel === 'undefined' || !window.qt || !window.qt.webChannelTransport) {
      setTimeout(connectChannel, 40);
      return;
    }
    new QWebChannel(window.qt.webChannelTransport, function (channel) {
      channelObj = channel.objects.strataNative;
      if (pendingRects !== null && channelObj && typeof channelObj.setInteractiveRects === 'function') {
        channelObj.setInteractiveRects(pendingRects);
        pendingRects = null;
      }
      if (pendingMonitor !== null && channelObj && typeof channelObj.moveToMonitor === 'function') {
        channelObj.moveToMonitor(pendingMonitor[0], pendingMonitor[1], pendingMonitor[2]);
        pendingMonitor = null;
      }
    });
  }

  connectChannel();
})();
"""


def run_desktop_overlay(
    *,
    host: str = DEFAULT_OVERLAY_HOST,
    port: int = DEFAULT_OVERLAY_PORT,
    overlay_url: str | None = None,
    debug_border: bool = False,
) -> int:
    """Launch the native PySide6 transparent desktop overlay application."""
    available, reason = is_overlay_backend_available()
    if not available:
        raise RuntimeError(
            f"Native desktop overlay backend unavailable ({reason}). "
            "Install with: uv pip install PySide6"
        )

    # Ensure Chromium allows transparent visuals cleanly on Windows/Linux.
    existing_flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--enable-transparent-visuals" not in existing_flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
            f"{existing_flags} --enable-transparent-visuals".strip()
        )

    from PySide6.QtCore import QFile, QIODevice, QObject, Qt, QTimer, QUrl, Slot
    from PySide6.QtGui import (
        QAction,
        QColor,
        QCursor,
        QGuiApplication,
        QIcon,
        QPainter,
        QPixmap,
    )
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineScript
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QSystemTrayIcon

    target_url = overlay_url or build_overlay_url(host, port)
    parsed = urllib.parse.urlparse(target_url)
    console_url = f"{parsed.scheme or 'http'}://{parsed.netloc or f'{host}:{port}'}/"

    if QApplication.instance() is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Strata Desktop Overlay")
    app.setQuitOnLastWindowClosed(True)

    class _OverlayBridge(QObject):
        def __init__(
            self,
            on_rects: Callable[[str], None],
            on_open_console: Callable[[], None],
            on_close: Callable[[], None],
            on_move_monitor: Callable[[float, float, int], None] | None = None,
        ) -> None:
            super().__init__()
            self._on_rects = on_rects
            self._on_open_console = on_open_console
            self._on_close = on_close
            self._on_move_monitor = on_move_monitor

        @Slot(str)
        def setInteractiveRects(self, rects_json: str) -> None:
            self._on_rects(rects_json)

        @Slot(float, float, int)
        def moveToMonitor(self, origin_x: float, origin_y: float, monitor_index: int) -> None:
            if self._on_move_monitor is not None:
                self._on_move_monitor(origin_x, origin_y, monitor_index)

        @Slot()
        def openConsole(self) -> None:
            self._on_open_console()

        @Slot()
        def closeOverlay(self) -> None:
            self._on_close()

    class _TransparentWebPage(QWebEnginePage):
        def __init__(self, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self.setBackgroundColor(QColor(0, 0, 0, 0))
            self.featurePermissionRequested.connect(self._on_feature_permission)

        def _on_feature_permission(self, origin: QUrl, feature: QWebEnginePage.Feature) -> None:
            host_name = (origin.host() or "").lower()
            allowed_features = {
                QWebEnginePage.Feature.MediaAudioCapture,
                QWebEnginePage.Feature.MediaAudioVideoCapture,
            }
            if host_name in {"127.0.0.1", "localhost", "::1"} and feature in allowed_features:
                self.setFeaturePermission(
                    origin, feature, QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
                )
            else:
                self.setFeaturePermission(
                    origin, feature, QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
                )

    class StrataDesktopOverlayWindow(QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self._interactive_rects: list[InteractiveRect] = []
            self._click_through: bool = True
            self._load_ok: bool = False
            self._retry_timer: QTimer | None = None
            self._screens: list[tuple[ScreenInfo, Any]] = []
            self._connected_screens: set[int] = set()
            self._active_screen: Any | None = None
            self._active_screen_info: ScreenInfo | None = None
            self._active_dpr: float = 1.0
            self._window_screen_hooked: bool = False

            self.setWindowTitle("Strata Desktop Overlay")
            flags = (
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setStyleSheet("background: transparent;")

            self._view = QWebEngineView(self)
            self._page = _TransparentWebPage(self._view)
            self._view.setPage(self._page)
            self._view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._view.setStyleSheet("background: transparent;")
            self._view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.setCentralWidget(self._view)

            # Register QWebChannel + bootstrap scripts
            self._channel = QWebChannel(self._page)
            self._bridge = _OverlayBridge(
                on_rects=self._handle_interactive_rects,
                on_open_console=self._open_console,
                on_close=self.close,
                on_move_monitor=self._handle_move_to_monitor,
            )
            self._channel.registerObject("strataNative", self._bridge)
            self._page.setWebChannel(self._channel)
            self._install_bridge_scripts()

            self._view.loadFinished.connect(self._on_load_finished)
            self._refresh_screens()
            self._apply_geometry(self._active_screen)

            app.screenAdded.connect(lambda _s: self._on_screens_changed())
            app.screenRemoved.connect(lambda _s: self._on_screens_changed())

            # 60Hz hit-test timer for click-through outside interactive rects
            self._hit_timer = QTimer(self)
            self._hit_timer.setInterval(16)
            self._hit_timer.timeout.connect(self._poll_hit_test)
            self._hit_timer.start()

            # Periodic fallback sync of interactive rects from window.StrataOverlay
            self._rect_poll_timer = QTimer(self)
            self._rect_poll_timer.setInterval(300)
            self._rect_poll_timer.timeout.connect(self._poll_js_rects)
            self._rect_poll_timer.start()

            self._load_overlay()

        def _install_bridge_scripts(self) -> None:
            qwc_file = QFile(":/qtwebchannel/qwebchannel.js")
            qwc_source = ""
            if qwc_file.open(QIODevice.OpenModeFlag.ReadOnly):
                qwc_source = bytes(qwc_file.readAll()).decode("utf-8", errors="ignore")
                qwc_file.close()

            if qwc_source:
                qwc_script = QWebEngineScript()
                qwc_script.setName("strata_qwebchannel")
                qwc_script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
                qwc_script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
                qwc_script.setRunsOnSubFrames(False)
                qwc_script.setSourceCode(qwc_source)
                self._page.scripts().insert(qwc_script)

            bootstrap = QWebEngineScript()
            bootstrap.setName("strata_native_bridge")
            bootstrap.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            bootstrap.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
            bootstrap.setRunsOnSubFrames(False)
            bootstrap.setSourceCode(_BRIDGE_BOOTSTRAP_JS)
            self._page.scripts().insert(bootstrap)

        def _refresh_screens(self) -> list[ScreenInfo]:
            qt_screens = list(QGuiApplication.screens() or [])
            primary = QGuiApplication.primaryScreen()
            win32_rects = _win32_physical_monitor_rects()

            raw_entries: list[tuple[bool, int, int, int, int, int, int, int, int, float, str, Any]] = []
            for seq, qscreen in enumerate(qt_screens, start=1):
                geom = qscreen.geometry()
                dpr = max(0.5, float(qscreen.devicePixelRatio() or 1.0))
                sname = str(qscreen.name() or f"Display {seq}")
                is_prim = qscreen == primary
                win_phys = win32_rects.get(sname)
                if win_phys is not None:
                    px, py, pw, ph, win_primary = win_phys
                    is_prim = is_prim or win_primary
                else:
                    px = int(geom.x())
                    py = int(geom.y())
                    pw = max(1, int(round(geom.width() * dpr)))
                    ph = max(1, int(round(geom.height() * dpr)))
                raw_entries.append(
                    (
                        is_prim,
                        px,
                        py,
                        pw,
                        ph,
                        int(geom.x()),
                        int(geom.y()),
                        max(1, int(geom.width())),
                        max(1, int(geom.height())),
                        dpr,
                        sname,
                        qscreen,
                    )
                )

            # Match strata/desktop/windows.py ordering: primary = index 1, secondary sorted by (x, y)
            raw_entries.sort(key=lambda item: (0 if item[0] else 1, item[1], item[2]))

            collected: list[tuple[ScreenInfo, Any]] = []
            for idx, item in enumerate(raw_entries, start=1):
                is_prim, px, py, pw, ph, gx, gy, gw, gh, dpr, sname, qscreen = item
                info = ScreenInfo(
                    index=idx,
                    x=gx,
                    y=gy,
                    width=gw,
                    height=gh,
                    dpr=dpr,
                    is_primary=is_prim or idx == 1,
                    physical_x=px,
                    physical_y=py,
                    physical_width=pw,
                    physical_height=ph,
                    name=sname,
                )
                collected.append((info, qscreen))

                sid = id(qscreen)
                if sid not in self._connected_screens:
                    self._connected_screens.add(sid)
                    try:
                        qscreen.geometryChanged.connect(lambda _g, s=qscreen: self._on_screen_geometry_changed(s))
                        qscreen.logicalDotsPerInchChanged.connect(
                            lambda _dpi, s=qscreen: self._on_screen_geometry_changed(s)
                        )
                    except Exception:
                        pass

            self._screens = collected
            live_qscreens = [qs for _info, qs in collected]
            if self._active_screen not in live_qscreens:
                self._active_screen = live_qscreens[0] if live_qscreens else primary
            self._active_screen_info = next(
                (info for info, qs in collected if qs == self._active_screen),
                collected[0][0] if collected else None,
            )
            return [info for info, _qs in collected]

        def get_screens(self) -> list[ScreenInfo]:
            return self._refresh_screens()

        def _on_screens_changed(self) -> None:
            self._refresh_screens()
            self._apply_geometry(self._active_screen)

        def _on_screen_geometry_changed(self, qscreen: Any) -> None:
            self._refresh_screens()
            if qscreen == self._active_screen:
                self._apply_geometry(qscreen)

        def _reconcile_chromium_dpr(self, qscreen: Any) -> None:
            if qscreen is None:
                return
            new_dpr = max(0.5, float(qscreen.devicePixelRatio() or 1.0))
            dpr_changed = abs(new_dpr - self._active_dpr) > 0.01
            self._active_dpr = new_dpr
            geom = qscreen.geometry()
            if dpr_changed:
                # 1px micro-resize toggle forces QtWebEngine/Chromium to re-sync DPR & backing store
                self.resize(geom.width() + 1, geom.height())
                QTimer.singleShot(16, lambda g=geom: self.setGeometry(g))
            self._view.update()
            if sys.platform == "win32" and self.isVisible():
                _win32_apply_overlay_styles(int(self.winId()), click_through=self._click_through)
            if self._load_ok:
                QTimer.singleShot(40, self._poll_js_rects)

        def _on_window_screen_changed(self, new_screen: Any) -> None:
            if new_screen is None:
                return
            self._reconcile_chromium_dpr(new_screen)

        def _apply_geometry(self, screen: Any | None = None) -> None:
            target = screen or self._active_screen or QGuiApplication.primaryScreen()
            if target is None:
                return
            prev_screen = self._active_screen
            prev_dpr = self._active_dpr
            self._active_screen = target
            self._active_screen_info = next(
                (info for info, qs in self._screens if qs == target),
                self._active_screen_info,
            )
            geom = target.geometry()
            self.setGeometry(geom)
            new_dpr = max(0.5, float(target.devicePixelRatio() or 1.0))
            self._active_dpr = new_dpr

            if sys.platform == "win32" and self.isVisible():
                _win32_apply_overlay_styles(int(self.winId()), click_through=self._click_through)

            if prev_screen is not None and (prev_screen != target or abs(new_dpr - prev_dpr) > 0.01):
                if abs(new_dpr - prev_dpr) > 0.01:
                    self.resize(geom.width() + 1, geom.height())
                    QTimer.singleShot(16, lambda g=geom: self.setGeometry(g))
                self._view.update()
                if self._load_ok:
                    QTimer.singleShot(40, self._poll_js_rects)

        def _sync_screen_geometry(self) -> None:
            self._apply_geometry(self._active_screen)

        def move_overlay_to_monitor(self, monitor_index_or_point: Any) -> ScreenInfo | None:
            """Reposition the overlay onto the single target QScreen (mixed-DPI & GPU safe)."""
            screen_infos = self._refresh_screens()
            if not screen_infos:
                return None
            target_info = resolve_monitor_target(monitor_index_or_point, screen_infos)
            if target_info is None:
                return self._active_screen_info
            target_qscreen = next(
                (qs for info, qs in self._screens if info == target_info),
                None,
            )
            if target_qscreen is None:
                return self._active_screen_info

            geom = target_qscreen.geometry()
            if target_qscreen != self._active_screen or self.geometry() != geom:
                self._click_through = True
                self._apply_geometry(target_qscreen)
            return target_info

        def _handle_move_to_monitor(self, origin_x: float, origin_y: float, monitor_index: int) -> None:
            payload: dict[str, Any] = {
                "origin_x": origin_x,
                "origin_y": origin_y,
            }
            if monitor_index >= 1:
                payload["monitor_index"] = monitor_index
            self.move_overlay_to_monitor(payload)

        def _load_overlay(self) -> None:
            self._view.setUrl(QUrl(target_url))

        def reload_overlay(self) -> None:
            self._load_overlay()

        def _on_load_finished(self, ok: bool) -> None:
            self._load_ok = ok
            if ok:
                if self._retry_timer is not None:
                    self._retry_timer.stop()
                if debug_border:
                    self._page.runJavaScript(
                        "document.documentElement.style.outline = '2px dashed rgba(217,119,6,0.6)';"
                    )
                self._poll_js_rects()
                return

            # Server might still be starting up; retry cleanly every 800ms
            if self._retry_timer is None:
                self._retry_timer = QTimer(self)
                self._retry_timer.setInterval(800)
                self._retry_timer.timeout.connect(self._load_overlay)
            if not self._retry_timer.isActive():
                self._retry_timer.start()

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            if not self._window_screen_hooked:
                handle = self.windowHandle()
                if handle is not None:
                    self._window_screen_hooked = True
                    try:
                        handle.screenChanged.connect(self._on_window_screen_changed)
                    except Exception:
                        pass
            if sys.platform == "win32":
                _win32_apply_overlay_styles(int(self.winId()), click_through=self._click_through)

        def _handle_interactive_rects(self, rects_json: str) -> None:
            self._interactive_rects = parse_interactive_rects(rects_json)

        def _poll_js_rects(self) -> None:
            if not self._load_ok:
                return
            js = (
                "(function(){"
                "if (window.StrataOverlay && typeof window.StrataOverlay.getInteractiveRects === 'function') {"
                "  return JSON.stringify(window.StrataOverlay.getInteractiveRects() || []);"
                "}"
                "var el = document.getElementById('strataDynamicIsland') || document.querySelector('[data-strata-interactive]');"
                "if (!el) return '[]';"
                "var r = el.getBoundingClientRect();"
                "return JSON.stringify([{x:r.left,y:r.top,width:r.width,height:r.height,dpr:window.devicePixelRatio||1}]);"
                "})()"
            )
            self._page.runJavaScript(js, self._on_polled_rects)

        def _on_polled_rects(self, result: Any) -> None:
            if result:
                parsed_rects = parse_interactive_rects(result)
                if parsed_rects:
                    self._interactive_rects = parsed_rects

        def _poll_hit_test(self) -> None:
            pos = QCursor.pos()
            geom = self.geometry()
            inside = point_in_interactive_rects(
                float(pos.x()),
                float(pos.y()),
                self._interactive_rects,
                origin_x=float(geom.x()),
                origin_y=float(geom.y()),
            )
            desired_click_through = not inside
            if desired_click_through == self._click_through:
                return
            self._click_through = desired_click_through
            if sys.platform == "win32":
                _win32_set_click_through(int(self.winId()), self._click_through)
            else:
                self.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                    self._click_through,
                )

        def _open_console(self) -> None:
            webbrowser.open(console_url)

    StrataOverlayWindow = StrataDesktopOverlayWindow

    global _ACTIVE_OVERLAY_WINDOW
    window = StrataOverlayWindow()
    _ACTIVE_OVERLAY_WINDOW = window
    window.show()

    # Load Strata desktop icon (strata.ico / strata-icon.png) for app window & system tray
    from pathlib import Path

    icon_dir = Path(__file__).parent / "web"
    strata_qicon: QIcon | None = None
    for candidate_icon in (icon_dir / "strata.ico", icon_dir / "strata-icon.png"):
        if candidate_icon.exists():
            ic = QIcon(str(candidate_icon))
            if not ic.isNull():
                strata_qicon = ic
                break

    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Strata.DesktopAgent")
        except Exception:
            pass

    if strata_qicon is not None:
        app.setWindowIcon(strata_qicon)
        window.setWindowIcon(strata_qicon)

    # Optional system tray icon so the user can reload/open/quit the overlay easily
    tray_icon: QSystemTrayIcon | None = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        if strata_qicon is not None:
            tray_qicon = strata_qicon
        else:
            pm = QPixmap(24, 24)
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor("#2F5D50"))
            painter.setPen(QColor("#244A3F"))
            painter.drawRoundedRect(2, 5, 20, 14, 7, 7)
            painter.end()
            tray_qicon = QIcon(pm)

        tray_icon = QSystemTrayIcon(tray_qicon, app)
        tray_icon.setToolTip("Strata — Desktop AI Agent")
        menu = QMenu()
        act_console = QAction("Open Strata Console", menu)
        act_console.triggered.connect(lambda: webbrowser.open(console_url))
        act_reload = QAction("Reload Overlay", menu)
        act_reload.triggered.connect(window.reload_overlay)
        act_quit = QAction("Quit Desktop Overlay", menu)
        act_quit.triggered.connect(app.quit)
        menu.addAction(act_console)
        menu.addAction(act_reload)
        avail_screens = window.get_screens()
        if len(avail_screens) > 1:
            mon_menu = menu.addMenu("Move Overlay to Monitor")
            for sinfo in avail_screens:
                label = f"Monitor {sinfo.index} ({sinfo.phys_width}×{sinfo.phys_height})"
                if sinfo.is_primary:
                    label += " — Primary"
                act_mon = QAction(label, mon_menu)
                act_mon.triggered.connect(
                    lambda _checked=False, idx=sinfo.index: window.move_overlay_to_monitor(idx)
                )
                mon_menu.addAction(act_mon)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray_icon.setContextMenu(menu)
        tray_icon.show()

    # Allow Ctrl+C in terminal to quit cleanly
    signal.signal(signal.SIGINT, lambda *_args: app.quit())
    sig_timer = QTimer()
    sig_timer.setInterval(250)
    sig_timer.timeout.connect(lambda: None)
    sig_timer.start()

    try:
        return int(app.exec())
    finally:
        if _ACTIVE_OVERLAY_WINDOW is window:
            _ACTIVE_OVERLAY_WINDOW = None
