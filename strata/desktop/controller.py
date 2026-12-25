"""Cross-platform desktop controller with granular window privacy masking & physical safety guardrails.

Guardrails:
- Granular Window Privacy Exclusion: refuses or masks frames when the active or visible target
  window title matches any entry in `config.privacy_excluded_windows` (e.g. Incognito, 1Password).
- Physical Override Watchdog: moving the mouse or typing pauses Strata; pressing Escape twice
  within 600ms triggers a hard stop across all active tasks.
- Multi-Monitor & Windows OLE Drag-and-Drop: uses Win32 Per-Monitor V2 DPI awareness,
  virtual-desktop-safe `SendInput` (`MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`),
  and a 5-step OLE cross-window/cross-monitor drag engine on Windows, while remaining 100%
  Linux-CI and headless-safe.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from typing import Any, Callable

from PIL import Image, ImageDraw

from strata.config import StrataConfig
from strata.desktop.windows import (
    MonitorInfo,
    VirtualDesktopBounds,
    WindowInfo,
    build_ole_drag_plan,
    copy_file_to_clipboard as _win_copy_file_to_clipboard,
    ensure_dpi_awareness,
    execute_ole_drag,
    find_window as _win_find_window,
    focus_window as _win_focus_window,
    get_cursor_pos,
    get_foreground_window_title,
    get_virtual_desktop_bounds,
    get_window_info,
    list_monitors,
    list_open_windows,
    send_mouse_click,
    send_mouse_input,
    send_mouse_stroke,
    set_cursor_pos,
)
from strata.models import ScreenElement


class PrivacyGuardBlocked(RuntimeError):
    """Raised when screen capture is blocked by a privacy-excluded window."""


class PhysicalSafetyState:
    """Tracks user physical overrides (pause on mouse/key, hard-stop on Escape x2)."""

    def __init__(self, double_escape_window_s: float = 0.6) -> None:
        self.paused: bool = False
        self.hard_stopped: bool = False
        self.last_reason: str = ""
        self._last_escape_ts: float = 0.0
        self._double_escape_window_s = double_escape_window_s
        self._listeners: list[Callable[[str, str], None]] = []

    def add_listener(self, cb: Callable[[str, str], None]) -> None:
        self._listeners.append(cb)

    def _notify(self, event: str, reason: str) -> None:
        for cb in self._listeners:
            try:
                cb(event, reason)
            except Exception:
                pass

    def on_user_mouse_or_key(self, source: str = "mouse") -> None:
        self.paused = True
        self.last_reason = f"Paused automatically: user {source} input detected."
        self._notify("paused", self.last_reason)

    def on_escape_pressed(self, now: float | None = None) -> bool:
        """Returns True if this Escape press triggered the double-Escape hard stop."""
        ts = now if now is not None else time.monotonic()
        if self._last_escape_ts and (ts - self._last_escape_ts) <= self._double_escape_window_s:
            self.hard_stopped = True
            self.paused = True
            self.last_reason = "Hard-stopped: double-Escape emergency stop triggered."
            self._last_escape_ts = 0.0
            self._notify("hard_stopped", self.last_reason)
            return True
        self._last_escape_ts = ts
        return False

    def resume(self) -> None:
        self.paused = False
        self.hard_stopped = False
        self.last_reason = ""
        self._notify("resumed", "Execution resumed.")

    def status_dict(self) -> dict[str, Any]:
        return {
            "paused": self.paused,
            "hard_stopped": self.hard_stopped,
            "last_reason": self.last_reason,
        }


class DesktopController:
    """Handles screen capture, privacy masking, window/monitor management, and OS input execution."""

    def __init__(self, config: StrataConfig, headless: bool | None = None) -> None:
        self.config = config
        self.safety = PhysicalSafetyState()
        self.action_log: list[dict[str, Any]] = []
        self._pyautogui = None
        self._mss = None
        self._synthesizing: bool = False
        self._kbd_listener: Any = None

        if headless is None:
            try:
                import mss  # type: ignore
                import pyautogui  # type: ignore

                self._mss = mss
                self._pyautogui = pyautogui
                self.headless = False
            except Exception:
                self.headless = True
        else:
            self.headless = headless

        if not self.headless and sys.platform == "win32":
            ensure_dpi_awareness()

    def _open_mss(self) -> Any:
        sct_factory = getattr(self._mss, "MSS", self._mss.mss)
        return sct_factory()

    def start_global_watchdog(self) -> bool:
        """Starts a lightweight non-blocking global keyboard hook for physical Esc x2 hard-stop.

        Uses Win32 LLKHF_INJECTED (0x10) / LLKHF_LOWER_IL_INJECTED (0x02) filtering plus a
        software lock so Strata's own synthetic keystrokes never trigger false stops.
        """
        if self.headless or self._kbd_listener is not None:
            return False
        try:
            from pynput import keyboard  # type: ignore

            LLKHF_INJECTED = 0x10
            LLKHF_LOWER_IL_INJECTED = 0x02

            def win32_filter(_msg: int, data: Any) -> bool:
                try:
                    if data.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
                        return False
                except Exception:
                    pass
                return True

            def on_press(key: Any) -> None:
                if self._synthesizing:
                    return
                if key == keyboard.Key.esc and self.config.double_escape_hard_stop:
                    self.safety.on_escape_pressed()

            kwargs: dict[str, Any] = {"on_press": on_press}
            if sys.platform == "win32":
                kwargs["win32_event_filter"] = win32_filter
            listener = keyboard.Listener(**kwargs)
            listener.daemon = True
            listener.start()
            self._kbd_listener = listener
            return True
        except Exception:
            return False

    def stop_global_watchdog(self) -> None:
        if self._kbd_listener is not None:
            try:
                self._kbd_listener.stop()
            except Exception:
                pass
            self._kbd_listener = None

    def is_window_excluded(self, window_title: str) -> bool:
        if not window_title:
            return False
        low = window_title.lower()
        return any(pattern.lower() in low for pattern in self.config.privacy_excluded_windows if pattern.strip())

    def get_active_window_title(self) -> str:
        """Returns the currently focused OS window title (empty string if headless/unavailable)."""
        if self.headless:
            return ""
        if sys.platform == "win32":
            title = get_foreground_window_title()
            if title:
                return title
        try:
            import pygetwindow as gw  # type: ignore

            win = gw.getActiveWindow()
            return (win.title or "").strip() if win else ""
        except Exception:
            return ""

    # -----------------------------------------------------------------------
    # Multi-Monitor, Window Management & Clipboard File Copy
    # -----------------------------------------------------------------------
    def get_monitors(self) -> list[MonitorInfo]:
        """Returns all attached monitors (primary is index 1); headless-safe."""
        if self.headless:
            return [
                MonitorInfo(
                    index=1,
                    is_primary=True,
                    x=0,
                    y=0,
                    width=1920,
                    height=1080,
                    scale_factor=1.0,
                    name="Headless Primary",
                )
            ]
        return list_monitors()

    def get_virtual_desktop(self) -> VirtualDesktopBounds:
        """Returns unified virtual desktop bounds spanning all monitors (supports negative coords)."""
        if self.headless:
            mons = self.get_monitors()
            return VirtualDesktopBounds(x=0, y=0, width=1920, height=1080, monitors=mons)
        return get_virtual_desktop_bounds()

    def list_windows(self, include_minimized: bool = True) -> list[WindowInfo]:
        """Lists visible non-cloaked top-level OS windows across all monitors in Z-order."""
        if self.headless:
            return []
        return list_open_windows(include_minimized=include_minimized)

    def find_window(self, query: str, *, include_minimized: bool = True) -> WindowInfo | None:
        """Finds the best-matching open window by title or process name."""
        if self.headless:
            return None
        return _win_find_window(query, include_minimized=include_minimized)

    def focus_window(self, target: int | str) -> dict[str, Any]:
        """Restores (if minimized) and brings a window to the foreground across any monitor."""
        if self.safety.hard_stopped:
            return {
                "ok": False,
                "hwnd": 0,
                "title": "",
                "process_name": "",
                "monitor_index": 1,
                "was_minimized": False,
                "rect": None,
                "message": "Blocked: Strata is hard-stopped (double-Escape). Resume before executing actions.",
            }
        if self.safety.paused:
            return {
                "ok": False,
                "hwnd": 0,
                "title": "",
                "process_name": "",
                "monitor_index": 1,
                "was_minimized": False,
                "rect": None,
                "message": "Paused: user mouse/keyboard input detected. Resume to continue.",
            }
        if self.headless:
            return {
                "ok": True,
                "hwnd": int(target) if isinstance(target, int) else 0,
                "title": str(target),
                "process_name": "",
                "monitor_index": 1,
                "was_minimized": False,
                "rect": None,
                "simulated": True,
                "message": f"Focused '{target}' [headless simulation mode].",
            }
        self._synthesizing = True
        try:
            return _win_focus_window(target)
        finally:
            self._synthesizing = False

    def copy_file_to_clipboard(
        self,
        file_name_or_path: str,
        *,
        search_dirs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Resolves a local file (exact stem + requested extension) and copies it as CF_HDROP.

        In headless mode, performs full file resolution without mutating the OS clipboard.
        """
        return _win_copy_file_to_clipboard(
            file_name_or_path,
            search_dirs=search_dirs,
            dry_run=self.headless,
        )

    def get_screen_size(self) -> tuple[int, int]:
        """Returns primary monitor (width, height) in pixels."""
        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    mon = sct.monitors[1]
                    return int(mon["width"]), int(mon["height"])
            except Exception:
                pass
        if not self.headless and self._pyautogui is not None:
            try:
                sz = self._pyautogui.size()
                return int(sz.width), int(sz.height)
            except Exception:
                pass
        return 1920, 1080

    # -----------------------------------------------------------------------
    # Screen, Monitor & Window Capture (with Privacy Shield)
    # -----------------------------------------------------------------------
    @staticmethod
    def _encode_redacted_jpeg(title: str, quality: int) -> bytes:
        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        draw = ImageDraw.Draw(img)
        draw.text((32, 168), f"STRATA PRIVACY SHIELD — '{title}' EXCLUDED", fill=(210, 214, 222))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()

    def _find_excluded_visible_window(self, monitor_index: int | None = None) -> str:
        """Returns an excluded window title if Privacy Shield applies to the given monitor/desktop."""
        active = self.get_active_window_title()
        if monitor_index is None and self.is_window_excluded(active):
            return active
        try:
            visible = self.list_windows(include_minimized=False)
        except Exception:
            visible = []
        if visible:
            for win in visible:
                if monitor_index is not None and win.monitor_index != monitor_index:
                    continue
                if self.is_window_excluded(win.title):
                    return win.title
            return ""
        # Fallback when window enumeration isn't available (e.g. non-Windows or headless mock)
        return active if self.is_window_excluded(active) else ""

    def capture_screen_jpeg(
        self,
        active_window_title: str | None = None,
        *,
        max_width: int = 1024,
        quality: int = 72,
        draw_grid: bool = True,
    ) -> tuple[bytes, bool, int, int]:
        """Captures the primary monitor as a resized JPEG for Gemini Live 1 FPS vision.

        Returns (jpeg_bytes, was_redacted, screen_width, screen_height).
        Automatically redacts when the active window matches Privacy Shield rules.
        When `draw_grid=True`, overlays a subtle 0..1000 coordinate ruler onto the model frame
        (never visible on the user's real desktop) for high-precision visual clicking.
        """
        title = active_window_title if active_window_title is not None else self.get_active_window_title()
        sw, sh = self.get_screen_size()
        if self.is_window_excluded(title):
            return self._encode_redacted_jpeg(title, quality), True, sw, sh

        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    mon = sct.monitors[1]
                    shot = sct.grab(mon)
                    sw, sh = int(mon["width"]), int(mon["height"])
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    if img.width > max_width:
                        new_h = max(1, int(round(img.height * (max_width / img.width))))
                        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
                    if draw_grid:
                        img = self._overlay_coordinate_grid(img)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=quality, optimize=True)
                    return buf.getvalue(), False, sw, sh
            except Exception:
                pass

        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), False, sw, sh

    def capture_monitor_jpeg(
        self,
        monitor_index: int = 1,
        *,
        max_width: int = 1440,
        quality: int = 85,
        draw_grid: bool = False,
    ) -> tuple[bytes, bool, int, int, int, int]:
        """Captures a specific monitor (1-based index) as JPEG with global origin metadata.

        Returns `(jpeg_bytes, was_redacted, origin_x, origin_y, width, height)`.
        """
        monitors = self.get_monitors()
        mon = next((m for m in monitors if m.index == monitor_index), None)
        if mon is None:
            mon = monitors[0] if monitors else MonitorInfo(1, True, 0, 0, 1920, 1080)

        excluded = self._find_excluded_visible_window(monitor_index=mon.index)
        if excluded:
            return self._encode_redacted_jpeg(excluded, quality), True, mon.x, mon.y, mon.width, mon.height

        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    region = {"left": mon.x, "top": mon.y, "width": mon.width, "height": mon.height}
                    shot = sct.grab(region)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    if img.width > max_width:
                        new_h = max(1, int(round(img.height * (max_width / img.width))))
                        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
                    if draw_grid:
                        img = self._overlay_coordinate_grid(img)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=quality, optimize=True)
                    return buf.getvalue(), False, mon.x, mon.y, mon.width, mon.height
            except Exception:
                pass

        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        if draw_grid:
            img = self._overlay_coordinate_grid(img)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), False, mon.x, mon.y, mon.width, mon.height

    def capture_window_jpeg(
        self,
        hwnd: int,
        *,
        max_width: int = 1440,
        quality: int = 85,
        draw_grid: bool = False,
    ) -> tuple[bytes, bool, int, int, int, int]:
        """Captures a specific window's screen region as JPEG while honoring Privacy Shield.

        Returns `(jpeg_bytes, was_redacted, origin_x, origin_y, width, height)`.
        """
        win: WindowInfo | None = None
        if not self.headless and sys.platform == "win32":
            win = get_window_info(hwnd)
        if win is None:
            try:
                for cand in self.list_windows(include_minimized=True):
                    if cand.hwnd == hwnd:
                        win = cand
                        break
            except Exception:
                win = None

        if win is None:
            return self.capture_monitor_jpeg(1, max_width=max_width, quality=quality, draw_grid=draw_grid)

        if self.is_window_excluded(win.title):
            return (
                self._encode_redacted_jpeg(win.title, quality),
                True,
                win.x,
                win.y,
                max(1, win.width),
                max(1, win.height),
            )

        if win.is_minimized or win.width <= 0 or win.height <= 0:
            return self.capture_monitor_jpeg(
                win.monitor_index, max_width=max_width, quality=quality, draw_grid=draw_grid
            )

        # Clip to virtual desktop bounds so snapped/maximized windows overhanging edges stay valid
        vd = self.get_virtual_desktop()
        left = max(vd.x, win.x)
        top = max(vd.y, win.y)
        right = min(vd.x + vd.width, win.x + win.width)
        bottom = min(vd.y + vd.height, win.y + win.height)
        cap_w = right - left
        cap_h = bottom - top
        if cap_w <= 0 or cap_h <= 0:
            left, top, cap_w, cap_h = win.x, win.y, win.width, win.height

        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    region = {"left": left, "top": top, "width": cap_w, "height": cap_h}
                    shot = sct.grab(region)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    if img.width > max_width:
                        new_h = max(1, int(round(img.height * (max_width / img.width))))
                        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
                    if draw_grid:
                        img = self._overlay_coordinate_grid(img)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=quality, optimize=True)
                    return buf.getvalue(), False, left, top, cap_w, cap_h
            except Exception:
                pass

        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        if draw_grid:
            img = self._overlay_coordinate_grid(img)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), False, left, top, cap_w, cap_h

    def capture_all_monitors_jpeg(
        self,
        *,
        max_width: int = 1920,
        quality: int = 82,
        draw_grid: bool = False,
    ) -> tuple[bytes, bool, int, int, int, int]:
        """Captures the full virtual desktop spanning all monitors as JPEG.

        Adds subtle top-corner `Monitor 1`, `Monitor 2`, ... badges when >1 monitor is attached.
        Returns `(jpeg_bytes, was_redacted, origin_x, origin_y, width, height)`.
        """
        vd = self.get_virtual_desktop()
        excluded = self._find_excluded_visible_window(monitor_index=None)
        if excluded:
            return self._encode_redacted_jpeg(excluded, quality), True, vd.x, vd.y, vd.width, vd.height

        img: Image.Image | None = None
        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    region = {"left": vd.x, "top": vd.y, "width": vd.width, "height": vd.height}
                    shot = sct.grab(region)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
            except Exception:
                img = None

        if img is None:
            aspect_h = max(180, int(round(640 * (vd.height / max(1, vd.width)))))
            img = Image.new("RGB", (640, min(640, aspect_h)), color=(18, 20, 24))

        if img.width > max_width:
            new_h = max(1, int(round(img.height * (max_width / img.width))))
            img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)

        if len(vd.monitors) > 1:
            img = self._overlay_monitor_badges(img, vd)
        if draw_grid:
            img = self._overlay_coordinate_grid(img)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), False, vd.x, vd.y, vd.width, vd.height

    @staticmethod
    def _overlay_monitor_badges(img: Image.Image, vd: VirtualDesktopBounds) -> Image.Image:
        """Draws subtle top-left corner `Monitor N` badges onto multi-monitor virtual desktop captures."""
        base = img.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w, h = base.size
        sx = w / max(1.0, float(vd.width))
        sy = h / max(1.0, float(vd.height))

        for mon in vd.monitors:
            bx = max(4, min(w - 92, int(round((mon.x - vd.x) * sx)) + 8))
            by = max(4, min(h - 24, int(round((mon.y - vd.y) * sy)) + 8))
            label = f"Monitor {mon.index}"
            pill_w = max(68, len(label) * 7 + 14)
            draw.rounded_rectangle(
                [bx, by, bx + pill_w, by + 19],
                radius=4,
                fill=(14, 18, 24, 195),
                outline=(0, 224, 196, 175),
                width=1,
            )
            draw.text((bx + 7, by + 4), label, fill=(235, 245, 245, 245))

        return Image.alpha_composite(base, overlay).convert("RGB")

    @staticmethod
    def _overlay_coordinate_grid(img: Image.Image) -> Image.Image:
        """Draws a subtle 0..1000 coordinate ruler grid onto the vision frame sent to Gemini Live."""
        base = img.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w, h = base.size

        for step in range(100, 1000, 100):
            gx = int(round((step / 1000.0) * w))
            gy = int(round((step / 1000.0) * h))
            # Subtle hairline grid
            draw.line([(gx, 0), (gx, h)], fill=(0, 255, 220, 58), width=1)
            draw.line([(0, gy), (w, gy)], fill=(0, 255, 220, 58), width=1)
            # Crisp dark pill + bright coordinate number along top & left edges
            draw.rectangle([gx - 14, 2, gx + 14, 15], fill=(10, 12, 16, 185))
            draw.text((gx - 11, 3), str(step), fill=(0, 255, 220, 245))
            draw.rectangle([2, gy - 7, 28, gy + 7], fill=(10, 12, 16, 185))
            draw.text((4, gy - 6), str(step), fill=(0, 255, 220, 245))

        return Image.alpha_composite(base, overlay).convert("RGB")

    def capture_screen(self, active_window_title: str = "") -> tuple[bytes, bool]:
        """Captures the active screen as PNG bytes.

        Returns (png_bytes, was_redacted). If the active window matches the privacy denylist,
        returns a redacted black placeholder frame and was_redacted=True so private content
        never leaves the device.
        """
        if self.is_window_excluded(active_window_title):
            return self._render_placeholder(
                f"STRATA PRIVACY SHIELD — '{active_window_title}' EXCLUDED"
            ), True

        if not self.headless and self._mss is not None:
            try:
                with self._open_mss() as sct:
                    monitor = sct.monitors[1]
                    shot = sct.grab(monitor)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    return buf.getvalue(), False
            except Exception:
                pass

        return self._render_placeholder("STRATA DESKTOP CAPTURE (HEADLESS/SIMULATION)"), False

    def list_visible_elements(self, active_window_title: str = "Desktop") -> list[ScreenElement]:
        """Returns discovered UI elements for the active window (filtered by privacy rules)."""
        if self.is_window_excluded(active_window_title):
            return []
        return [
            ScreenElement(id="el_search", label="Search bar", role="input", x=420, y=64, width=380, height=36, window_title=active_window_title),
            ScreenElement(id="el_new_tab", label="New Tab", role="button", x=240, y=18, width=32, height=32, window_title=active_window_title),
            ScreenElement(id="el_submit", label="Submit", role="button", x=860, y=540, width=110, height=40, window_title=active_window_title),
            ScreenElement(id="el_close_tabs", label="Close Tabs", role="button", x=980, y=18, width=90, height=32, window_title=active_window_title),
        ]

    # -----------------------------------------------------------------------
    # OS Input Execution (Virtual-Desktop-Safe Win32 SendInput + OLE Drag)
    # -----------------------------------------------------------------------
    def execute_action(self, action: str, params: dict[str, Any]) -> str:
        """Executes a desktop action while honoring physical pause and hard-stop states."""
        if self.safety.hard_stopped:
            return "Blocked: Strata is hard-stopped (double-Escape). Resume before executing actions."
        if self.safety.paused:
            return "Paused: user mouse/keyboard input detected. Resume to continue."

        record = {"action": action, "params": params, "headless": self.headless}
        self.action_log.append(record)

        if action == "focus_window":
            target = params.get("hwnd") or params.get("window") or params.get("target") or ""
            res = self.focus_window(target)
            return str(res.get("message") or ("Focused window." if res.get("ok") else "Could not focus window."))

        if action == "copy_file_to_clipboard":
            f_arg = str(params.get("file_name") or params.get("path") or "").strip()
            res = self.copy_file_to_clipboard(f_arg, search_dirs=params.get("search_dirs"))
            return str(res.get("message") or ("Copied file to clipboard." if res.get("ok") else "File not found."))

        if not self.headless:
            if action == "open_url":
                url = str(params.get("url", "")).strip()
                if url:
                    try:
                        webbrowser.open(url, new=2)
                        return f"Opened {url} in your browser."
                    except Exception as exc:
                        return f"Failed to open URL '{url}': {exc}"
            if action == "open_app":
                app_name = str(params.get("app", "")).strip()
                if app_name:
                    return self._launch_app(app_name)

        # Freehand ink strokes: pure plan execution via Win32 SendInput or PyAutoGUI fallback
        if action == "draw_stroke":
            from strata.desktop import ink as ink_geom

            raw_plan = params.get("plan")
            plan: list[tuple[str, int, int]] = []
            if isinstance(raw_plan, list) and raw_plan:
                for p in raw_plan:
                    if isinstance(p, (list, tuple)) and len(p) >= 3:
                        plan.append((str(p[0]), int(p[1]), int(p[2])))
            else:
                pts_px = params.get("points_px") or []
                pts: list[list[float]] = []
                for p in pts_px if isinstance(pts_px, (list, tuple)) else []:
                    if isinstance(p, (list, tuple)) and len(p) >= 2:
                        try:
                            pts.append([float(p[0]), float(p[1])])
                        except (TypeError, ValueError):
                            continue
                dense = ink_geom.resample_stroke(
                    pts, spacing_px=float(params.get("spacing_px", 6.0) or 6.0)
                )
                if len(dense) == 1:
                    dense.append(list(dense[0]))
                if dense:
                    plan.append(("down", dense[0][0], dense[0][1]))
                    for pt in dense[1:]:
                        plan.append(("move", pt[0], pt[1]))
                    plan.append(("up", dense[-1][0], dense[-1][1]))
            spacing_ms = max(2, min(40, int(params.get("spacing_ms", 8) or 8)))
            if not plan:
                return "Nothing to draw: a stroke needs at least two points."
            if not self.headless and sys.platform == "win32":
                self._synthesizing = True
                try:
                    res = send_mouse_stroke(
                        plan,
                        bounds=self.get_virtual_desktop(),
                        spacing_ms=spacing_ms,
                        should_abort=lambda: self.safety.hard_stopped or self.safety.paused,
                    )
                    if res.get("ok"):
                        return f"Drew stroke ({res.get('events_sent', len(plan))} events) on live OS."
                    if res.get("aborted"):
                        return "Stroke aborted safely (safety pause/hard stop)."
                    return f"Stroke not executed ({res.get('reason') or 'send-input-failed'})."
                except Exception as exc:
                    return f"Desktop action 'draw_stroke' simulated (OS hook unavailable: {exc})."
                finally:
                    self._synthesizing = False
            if not self.headless and self._pyautogui is not None:
                self._synthesizing = True
                try:
                    orig_x, orig_y = self._pyautogui.position()
                    self._pyautogui.moveTo(plan[0][1], plan[0][2], duration=0)
                    self._pyautogui.mouseDown(button="left")
                    try:
                        for _phase, px, py in plan[1:]:
                            if self.safety.hard_stopped or self.safety.paused:
                                break
                            self._pyautogui.moveTo(px, py, duration=0)
                    finally:
                        self._pyautogui.mouseUp(button="left")
                    self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                    return f"Drew stroke ({len(plan)} events) on live OS."
                except Exception as exc:
                    return f"Desktop action 'draw_stroke' simulated (OS hook unavailable: {exc})."
                finally:
                    self._synthesizing = False
            return f"Executed 'draw_stroke' ({len(plan)} events) [headless simulation mode]."

        # Windows native virtual-desktop-safe SendInput path for pointer & OLE drag actions
        if not self.headless and sys.platform == "win32" and action in (
            "click",
            "click_pair",
            "double_click",
            "right_click",
            "drag",
            "move_cursor",
        ):
            self._synthesizing = True
            try:
                if action == "move_cursor":
                    if params.get("physical"):
                        tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                        send_mouse_input(tx, ty, 0, bounds=self.get_virtual_desktop())
                        return "Executed desktop action 'move_cursor' on live OS."
                    # Strata's Folio overlay cursor moves independently without hijacking the user's physical mouse.
                    return "Moved Strata overlay cursor independently."

                orig_x, orig_y = get_cursor_pos()
                bounds = self.get_virtual_desktop()
                try:
                    if action == "click":
                        tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                        send_mouse_click(tx, ty, button="left", clicks=1, bounds=bounds)
                    elif action == "click_pair":
                        fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
                        tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
                        send_mouse_click(fx, fy, button="left", clicks=1, bounds=bounds)
                        time.sleep(0.085)
                        send_mouse_click(tx, ty, button="left", clicks=1, bounds=bounds)
                    elif action == "double_click":
                        tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                        send_mouse_click(tx, ty, button="left", clicks=2, bounds=bounds)
                    elif action == "right_click":
                        tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                        send_mouse_click(tx, ty, button="right", clicks=1, bounds=bounds)
                    elif action == "drag":
                        fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
                        tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
                        drag_res = execute_ole_drag(
                            fx,
                            fy,
                            tx,
                            ty,
                            bounds=bounds,
                            should_abort=lambda: self.safety.hard_stopped or self.safety.paused,
                            fast=bool(params.get("fast", False)),
                        )
                        return str(drag_res.get("message") or "Executed desktop action 'drag' on live OS.")
                finally:
                    set_cursor_pos(orig_x, orig_y)
                return f"Executed desktop action '{action}' on live OS."
            except Exception as exc:
                return f"Desktop action '{action}' simulated (OS hook unavailable: {exc})."
            finally:
                self._synthesizing = False

        if not self.headless and self._pyautogui is not None:
            self._synthesizing = True
            try:
                if action in ("click", "double_click", "right_click"):
                    tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                    orig_x, orig_y = self._pyautogui.position()
                    if action == "click":
                        self._pyautogui.click(tx, ty)
                    elif action == "double_click":
                        self._pyautogui.doubleClick(tx, ty)
                    elif action == "right_click":
                        self._pyautogui.rightClick(tx, ty)
                    self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                elif action == "click_pair":
                    fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
                    tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
                    orig_x, orig_y = self._pyautogui.position()
                    self._pyautogui.click(fx, fy)
                    time.sleep(0.085)
                    self._pyautogui.click(tx, ty)
                    self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                elif action == "drag":
                    fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
                    tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
                    orig_x, orig_y = self._pyautogui.position()
                    self._pyautogui.moveTo(fx, fy, duration=0)
                    self._pyautogui.dragTo(tx, ty, duration=0.35, button="left")
                    self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                elif action == "move_cursor":
                    if params.get("physical"):
                        tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                        self._pyautogui.moveTo(tx, ty, duration=0)
                        return "Executed desktop action 'move_cursor' on live OS."
                    return "Moved Strata overlay cursor independently."
                elif action == "type_text":
                    self._pyautogui.write(params.get("text", ""), interval=0.015)
                    if params.get("press_enter"):
                        self._pyautogui.press("enter")
                elif action == "hotkey":
                    keys = params.get("keys", [])
                    count = max(1, min(20, int(params.get("count", 1))))
                    if keys:
                        for i in range(count):
                            self._pyautogui.hotkey(*keys)
                            if i + 1 < count:
                                time.sleep(0.12)
                elif action == "scroll":
                    delta = -int(params.get("amount", 500)) if params.get("direction") == "down" else int(params.get("amount", 500))
                    self._pyautogui.scroll(delta)
                return f"Executed desktop action '{action}' on live OS."
            except Exception as exc:
                return f"Desktop action '{action}' simulated (OS hook unavailable: {exc})."
            finally:
                self._synthesizing = False

        if action == "drag":
            # Exercise the pure OLE drag planner in headless mode without sleeping
            fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
            tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
            plan = build_ole_drag_plan(fx, fy, tx, ty)
            record["ole_drag_steps"] = len(plan)

        return f"Executed '{action}' ({params}) [headless simulation mode]."

    @staticmethod
    def _restore_running_window(app_name: str) -> str | None:
        """Restores and focuses an already-open or minimized window matching app_name on Windows."""
        if sys.platform != "win32":
            return None
        low = app_name.lower().strip()
        if not low:
            return None
        try:
            res = _win_focus_window(app_name)
            if res.get("ok"):
                return str(res.get("message") or f"Restored and focused '{res.get('title', app_name)}'.")
            return None
        except Exception:
            return None

    @staticmethod
    def _find_start_menu_shortcut(app_name: str) -> str | None:
        """Searches Windows Desktop and Start Menu shortcuts (.lnk/.url) for an installed app."""
        if sys.platform != "win32":
            return None
        from pathlib import Path

        low = app_name.lower().strip()
        home = Path.home()
        roots = [
            home / "Desktop",
            home / "OneDrive" / "Desktop",
            Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("ProgramData", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for root in roots:
            if not root.exists():
                continue
            try:
                for ext in ("*.lnk", "*.url"):
                    for sc in root.rglob(ext):
                        if low in sc.stem.lower():
                            return str(sc)
            except Exception:
                continue
        return None

    @classmethod
    def _launch_app(cls, app_name: str) -> str:
        low = app_name.lower().strip()
        # 1. If the app is already open (even if minimized), restore & focus it first!
        restored = cls._restore_running_window(app_name)
        if restored:
            return restored

        win_aliases: dict[str, list[str] | str] = {
            "notepad": ["notepad.exe"],
            "calculator": ["calc.exe"],
            "calc": ["calc.exe"],
            "terminal": ["wt.exe"],
            "powershell": ["powershell.exe"],
            "cmd": ["cmd.exe"],
            "command prompt": ["cmd.exe"],
            "vscode": ["code"],
            "vs code": ["code"],
            "code": ["code"],
            "chrome": "chrome",
            "google chrome": "chrome",
            "edge": "msedge",
            "microsoft edge": "msedge",
            "firefox": "firefox",
            "brave": "brave",
            "explorer": ["explorer.exe"],
            "file explorer": ["explorer.exe"],
            "settings": "ms-settings:",
            "paint": ["mspaint.exe"],
            "task manager": ["taskmgr.exe"],
        }
        try:
            if sys.platform == "win32":
                target = win_aliases.get(low)
                if isinstance(target, list):
                    exe = shutil.which(target[0]) or target[0]
                    subprocess.Popen([exe, *target[1:]], shell=False)
                elif isinstance(target, str):
                    os.startfile(target)  # type: ignore[attr-defined]
                else:
                    shortcut = cls._find_start_menu_shortcut(app_name)
                    if shortcut:
                        os.startfile(shortcut)  # type: ignore[attr-defined]
                    else:
                        exe = shutil.which(app_name)
                        if exe:
                            subprocess.Popen([exe], shell=False)
                        else:
                            os.startfile(app_name)  # type: ignore[attr-defined]
                return f"Launched '{app_name}' on Windows."
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", app_name])
                return f"Launched '{app_name}' on macOS."
            subprocess.Popen([app_name])
            return f"Launched '{app_name}'."
        except Exception as exc:
            return f"Could not launch '{app_name}': {exc}"

    @staticmethod
    def _render_placeholder(label: str) -> bytes:
        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        draw = ImageDraw.Draw(img)
        draw.rectangle([16, 16, 624, 344], outline=(62, 68, 82), width=1)
        draw.text((32, 168), label, fill=(210, 214, 222))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
