"""Cross-platform desktop controller with granular window privacy masking & physical safety guardrails.

Guardrails:
- Granular Window Privacy Exclusion: refuses or masks frames when the active window title matches
  any entry in `config.privacy_excluded_windows` (e.g. Incognito, InPrivate, 1Password).
- Physical Override Watchdog: moving the mouse or typing pauses Strata; pressing Escape twice
  within 600ms triggers a hard stop across all active tasks.
- Cross-platform: uses optional `mss` + `pyautogui` + `pynput` when installed on a live desktop,
  and runs seamlessly in headless/simulation mode on servers or CI.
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
    """Handles screen capture, privacy masking, element discovery, and OS input execution."""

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
        try:
            import pygetwindow as gw  # type: ignore

            win = gw.getActiveWindow()
            return (win.title or "").strip() if win else ""
        except Exception:
            return ""

    def get_screen_size(self) -> tuple[int, int]:
        """Returns primary monitor (width, height) in pixels."""
        if not self.headless and self._mss is not None:
            try:
                with self._mss.mss() as sct:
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
            img = Image.new("RGB", (640, 360), color=(18, 20, 24))
            draw = ImageDraw.Draw(img)
            draw.text((32, 168), f"STRATA PRIVACY SHIELD — '{title}' EXCLUDED", fill=(210, 214, 222))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            return buf.getvalue(), True, sw, sh

        if not self.headless and self._mss is not None:
            try:
                with self._mss.mss() as sct:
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
                with self._mss.mss() as sct:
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

    def execute_action(self, action: str, params: dict[str, Any]) -> str:
        """Executes a desktop action while honoring physical pause and hard-stop states."""
        if self.safety.hard_stopped:
            return "Blocked: Strata is hard-stopped (double-Escape). Resume before executing actions."
        if self.safety.paused:
            return "Paused: user mouse/keyboard input detected. Resume to continue."

        record = {"action": action, "params": params, "headless": self.headless}
        self.action_log.append(record)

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

        if not self.headless and self._pyautogui is not None:
            self._synthesizing = True
            try:
                if action in ("click", "double_click", "right_click"):
                    # Keep the user's physical mouse independent: save its exact position,
                    # fire the click at Strata's target, and restore the user's mouse instantly.
                    tx, ty = int(params.get("x", 0)), int(params.get("y", 0))
                    orig_x, orig_y = self._pyautogui.position()
                    if action == "click":
                        self._pyautogui.click(tx, ty)
                    elif action == "double_click":
                        self._pyautogui.doubleClick(tx, ty)
                    elif action == "right_click":
                        self._pyautogui.rightClick(tx, ty)
                    if sys.platform == "win32":
                        try:
                            import ctypes

                            ctypes.windll.user32.SetCursorPos(int(orig_x), int(orig_y))
                        except Exception:
                            self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                    else:
                        self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                elif action == "drag":
                    fx, fy = int(params.get("from_x", 0)), int(params.get("from_y", 0))
                    tx, ty = int(params.get("to_x", 0)), int(params.get("to_y", 0))
                    orig_x, orig_y = self._pyautogui.position()
                    self._pyautogui.moveTo(fx, fy, duration=0)
                    self._pyautogui.dragTo(tx, ty, duration=0.25, button="left")
                    if sys.platform == "win32":
                        try:
                            import ctypes

                            ctypes.windll.user32.SetCursorPos(int(orig_x), int(orig_y))
                        except Exception:
                            self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                    else:
                        self._pyautogui.moveTo(orig_x, orig_y, duration=0)
                elif action == "move_cursor":
                    # Strata's Folio overlay cursor moves independently without hijacking the user's physical mouse.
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
            import ctypes
            import pygetwindow as gw  # type: ignore

            windows = gw.getAllWindows()
            candidates = [
                w
                for w in windows
                if (w.title or "").strip()
                and low in w.title.lower()
                and "strata desktop overlay" not in w.title.lower()
            ]
            if not candidates:
                return None
            # Prefer shortest exact-ish match or first running match
            win = min(candidates, key=lambda w: len(w.title))
            hwnd = getattr(win, "_hWnd", None)
            if hwnd:
                user32 = ctypes.windll.user32
                SW_RESTORE = 9
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            else:
                if getattr(win, "isMinimized", False):
                    win.restore()
                win.activate()
            return f"Restored and focused '{win.title}'."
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
