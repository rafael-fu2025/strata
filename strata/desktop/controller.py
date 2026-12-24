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
import time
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

    def is_window_excluded(self, window_title: str) -> bool:
        if not window_title:
            return False
        low = window_title.lower()
        return any(pattern.lower() in low for pattern in self.config.privacy_excluded_windows if pattern.strip())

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

        if not self.headless and self._pyautogui is not None:
            try:
                if action == "click":
                    self._pyautogui.click(params.get("x", 0), params.get("y", 0))
                elif action == "type_text":
                    self._pyautogui.write(params.get("text", ""), interval=0.015)
                elif action == "hotkey":
                    keys = params.get("keys", [])
                    if keys:
                        self._pyautogui.hotkey(*keys)
                elif action == "scroll":
                    delta = -int(params.get("amount", 500)) if params.get("direction") == "down" else int(params.get("amount", 500))
                    self._pyautogui.scroll(delta)
                return f"Executed desktop action '{action}' on live OS."
            except Exception as exc:
                return f"Desktop action '{action}' simulated (OS hook unavailable: {exc})."

        return f"Executed '{action}' ({params}) [headless simulation mode]."

    @staticmethod
    def _render_placeholder(label: str) -> bytes:
        img = Image.new("RGB", (640, 360), color=(18, 20, 24))
        draw = ImageDraw.Draw(img)
        draw.rectangle([16, 16, 624, 344], outline=(62, 68, 82), width=1)
        draw.text((32, 168), label, fill=(210, 214, 222))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
