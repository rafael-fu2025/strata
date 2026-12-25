"""Generalized Perceptual Screen-Change & User-Activity Watcher for Strata.

Uses lightweight Pillow `96x54` grayscale thumbnail differencing (<3ms per check, zero
extra pip dependencies) with a two-threshold settle-hysteresis state machine (`IDLE` <->
`SETTLING`) so Strata reacts ONCE after a user finishes an on-screen action and NEVER
spams on blinking carets, clocks, continuous video playback, Strata's own overlay,
Privacy Shield excluded windows, or Strata's own synthesized actions.
"""

from __future__ import annotations

import asyncio
import io
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

from PIL import Image, ImageChops

from strata.desktop.controller import DesktopController


@dataclass
class ScreenChangeEvent:
    """Emitted once a meaningful user-driven screen change has settled."""

    kind: str  # "window_switch" | "visual_change" | "window_and_visual"
    window_title: str
    prev_window_title: str
    change_ratio: float
    summary: str
    ts: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "window_title": self.window_title,
            "prev_window_title": self.prev_window_title,
            "change_ratio": self.change_ratio,
            "summary": self.summary,
            "ts": self.ts,
        }


def extract_grayscale_thumbnail(
    frame: bytes | Image.Image,
    size: tuple[int, int] = (96, 54),
) -> Image.Image:
    """Converts JPEG/PNG bytes or a PIL Image into a compact grayscale thumbnail."""
    if isinstance(frame, Image.Image):
        img = frame
        gray = img.convert("L") if img.mode != "L" else img
        return gray.resize(size, Image.Resampling.BILINEAR) if gray.size != size else gray.copy()

    with Image.open(io.BytesIO(frame)) as opened:
        gray = opened.convert("L")
        return gray.resize(size, Image.Resampling.BILINEAR)


def compute_thumbnail_diff(
    thumb_a: Image.Image,
    thumb_b: Image.Image,
    pixel_delta_threshold: int = 18,
) -> tuple[float, float]:
    """Computes `(changed_pixel_ratio, normalized_mad)` in Pillow C code (<0.3ms).

    - `changed_pixel_ratio`: fraction of pixels with `|a - b| >= pixel_delta_threshold` (0.0..1.0).
    - `normalized_mad`: mean absolute difference divided by 255.0 (0.0..1.0).
    """
    if thumb_a.size != thumb_b.size:
        thumb_b = thumb_b.resize(thumb_a.size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(thumb_a, thumb_b)
    hist = diff.histogram()
    total = sum(hist)
    if total <= 0:
        return 0.0, 0.0
    thresh = max(1, min(255, int(pixel_delta_threshold)))
    changed = sum(hist[thresh:])
    changed_ratio = changed / float(total)
    mad = sum(idx * count for idx, count in enumerate(hist)) / float(total * 255)
    return changed_ratio, mad


class ScreenChangeWatcher:
    """Perceptual screen-change & window-transition detector with settle debounce & self-suppression."""

    def __init__(
        self,
        desktop: DesktopController,
        *,
        thumb_size: tuple[int, int] = (96, 54),
        pixel_delta_threshold: int = 18,
        change_ratio_threshold: float = 0.018,
        motion_ratio_threshold: float = 0.008,
        net_change_ratio_threshold: float = 0.012,
        settle_seconds: float = 0.9,
        cooldown_seconds: float = 3.5,
        agent_suppression_seconds: float = 2.2,
        poll_interval_seconds: float = 0.35,
        max_pending_seconds: float = 6.0,
        video_cooldown_seconds: float = 12.0,
    ) -> None:
        self.desktop = desktop
        self.thumb_size = thumb_size
        self.pixel_delta_threshold = pixel_delta_threshold
        self.change_ratio_threshold = change_ratio_threshold
        self.motion_ratio_threshold = motion_ratio_threshold
        self.net_change_ratio_threshold = net_change_ratio_threshold
        self.settle_seconds = settle_seconds
        self.cooldown_seconds = cooldown_seconds
        self.agent_suppression_seconds = agent_suppression_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.max_pending_seconds = max_pending_seconds
        self.video_cooldown_seconds = video_cooldown_seconds

        self._baseline_img: Image.Image | None = None
        self._prev_img: Image.Image | None = None
        self._baseline_window: str = ""
        self._last_window: str = ""
        self._state: str = "idle"  # "idle" | "settling"
        self._pending_started_ts: float = 0.0
        self._last_motion_ts: float = 0.0
        self._pending_window_changed: bool = False
        self._pending_peak_ratio: float = 0.0
        self._suppress_until: float = -1e9
        self._has_emitted: bool = False
        self._last_emit_ts: float = -1e9
        self._video_cooldown_until: float = -1e9

    @property
    def state(self) -> str:
        return self._state

    def mark_agent_action(
        self,
        duration_s: float | None = None,
        *,
        now: float | None = None,
    ) -> None:
        """Suppresses detection while Strata performs clicks/keys/drags/annotations (~2.2s)."""
        ts = float(now) if now is not None else time.monotonic()
        dur = self.agent_suppression_seconds if duration_s is None else max(0.0, float(duration_s))
        self._suppress_until = max(self._suppress_until, ts + dur)
        # Discard any in-flight pending motion caused by Strata's action
        self._state = "idle"
        self._pending_window_changed = False
        self._pending_peak_ratio = 0.0

    def reset(self) -> None:
        """Clears baseline frames and hysteresis state."""
        self._baseline_img = None
        self._prev_img = None
        self._baseline_window = ""
        self._last_window = ""
        self._state = "idle"
        self._pending_started_ts = 0.0
        self._last_motion_ts = 0.0
        self._pending_window_changed = False
        self._pending_peak_ratio = 0.0

    def compute_frame_delta(
        self,
        frame_a: bytes | Image.Image,
        frame_b: bytes | Image.Image,
    ) -> tuple[float, float]:
        """Helper returning `(changed_pixel_ratio, normalized_mad)` for two arbitrary frames."""
        ta = extract_grayscale_thumbnail(frame_a, self.thumb_size)
        tb = extract_grayscale_thumbnail(frame_b, self.thumb_size)
        return compute_thumbnail_diff(ta, tb, self.pixel_delta_threshold)

    @staticmethod
    def _is_strata_overlay(window_title: str) -> bool:
        return "strata desktop overlay" in (window_title or "").lower()

    def _clear_pending(self) -> None:
        self._state = "idle"
        self._pending_window_changed = False
        self._pending_peak_ratio = 0.0

    @staticmethod
    def _build_summary(
        kind: str,
        window_title: str,
        prev_window_title: str,
        change_ratio: float,
    ) -> str:
        pct = round(change_ratio * 100.0, 1)
        if kind == "window_and_visual":
            if prev_window_title and window_title:
                return f"User switched from '{prev_window_title}' to '{window_title}' ({pct}% visual change)."
            if window_title:
                return f"Active window changed to '{window_title}' ({pct}% visual change)."
            return f"Window and screen updated ({pct}% visual change)."
        if kind == "window_switch":
            if prev_window_title and window_title:
                return f"User switched window from '{prev_window_title}' to '{window_title}'."
            if window_title:
                return f"Active window changed to '{window_title}'."
            return "Active window changed."
        if window_title:
            return f"User activity changed screen in '{window_title}' ({pct}% pixels updated)."
        return f"User activity changed screen ({pct}% pixels updated)."

    def check_frame(
        self,
        jpeg_or_image: bytes | Image.Image,
        window_title: str = "",
        *,
        now: float | None = None,
    ) -> ScreenChangeEvent | None:
        """Processes one captured frame + active window title and emits ONE settled event when ready."""
        ts = float(now) if now is not None else time.monotonic()
        win = (window_title or "").strip()

        # 1. Ignore Strata's own transparent overlay window
        if self._is_strata_overlay(win):
            return None

        # 2. Respect Privacy Shield — never watch or retain frames from excluded windows
        if self.desktop.is_window_excluded(win):
            self._clear_pending()
            return None

        curr_img = extract_grayscale_thumbnail(jpeg_or_image, self.thumb_size)

        # 3. Self-action suppression window (Strata's own clicks/keys/annotations)
        if ts < self._suppress_until or bool(getattr(self.desktop, "_synthesizing", False)):
            self._baseline_img = curr_img
            self._prev_img = curr_img
            self._baseline_window = win
            self._last_window = win
            self._clear_pending()
            return None

        # 4. First frame establishes baseline without emitting
        if self._baseline_img is None:
            self._baseline_img = curr_img
            self._prev_img = curr_img
            self._baseline_window = win
            self._last_window = win
            self._clear_pending()
            return None

        baseline_ratio, _baseline_mad = compute_thumbnail_diff(
            curr_img,
            self._baseline_img,
            self.pixel_delta_threshold,
        )
        frame_ratio, _frame_mad = compute_thumbnail_diff(
            curr_img,
            self._prev_img or self._baseline_img,
            self.pixel_delta_threshold,
        )
        window_changed_from_baseline = win != self._baseline_window
        window_step_changed = win != self._last_window

        # Always advance previous-frame tracker
        self._prev_img = curr_img
        self._last_window = win

        # 5. IDLE -> SETTLING trigger
        if self._state == "idle":
            if window_changed_from_baseline or baseline_ratio >= self.change_ratio_threshold:
                self._state = "settling"
                self._pending_started_ts = ts
                self._last_motion_ts = ts
                self._pending_window_changed = window_changed_from_baseline
                self._pending_peak_ratio = baseline_ratio
            return None

        # 6. SETTLING state: wait for motion to stop for `settle_seconds`
        self._pending_peak_ratio = max(self._pending_peak_ratio, baseline_ratio)
        if window_changed_from_baseline:
            self._pending_window_changed = True

        still_moving = frame_ratio >= self.motion_ratio_threshold or window_step_changed
        if still_moving:
            self._last_motion_ts = ts
            # Guard against continuous video/GIF playback spamming every `max_pending_seconds`
            if (ts - self._pending_started_ts) >= self.max_pending_seconds and not self._pending_window_changed:
                self._baseline_img = curr_img
                self._baseline_window = win
                self._clear_pending()
                self._video_cooldown_until = max(self._video_cooldown_until, ts + self.video_cooldown_seconds)
            return None

        # Check whether the screen has stayed still long enough to settle
        if (ts - self._last_motion_ts) < self.settle_seconds:
            return None

        # 7. Settled! Re-verify net delta against baseline so transient hover/revert doesn't emit
        net_visual_changed = baseline_ratio >= self.net_change_ratio_threshold
        net_window_changed = win != self._baseline_window
        if not net_visual_changed and not net_window_changed:
            self._clear_pending()
            return None

        # Enforce post-emit cooldown and continuous-video cooldown
        in_emit_cooldown = self._has_emitted and (ts - self._last_emit_ts) < self.cooldown_seconds
        in_video_cooldown = (not net_window_changed) and (ts < self._video_cooldown_until)
        if in_emit_cooldown or in_video_cooldown:
            self._baseline_img = curr_img
            self._baseline_window = win
            self._clear_pending()
            return None

        prev_win = self._baseline_window
        if net_window_changed and net_visual_changed:
            kind = "window_and_visual"
        elif net_window_changed:
            kind = "window_switch"
        else:
            kind = "visual_change"

        reported_ratio = round(max(baseline_ratio, 0.0), 4)
        summary = self._build_summary(kind, win, prev_win, reported_ratio)

        # Commit new baseline and start cooldown
        self._baseline_img = curr_img
        self._baseline_window = win
        self._clear_pending()
        self._has_emitted = True
        self._last_emit_ts = ts

        return ScreenChangeEvent(
            kind=kind,
            window_title=win,
            prev_window_title=prev_win,
            change_ratio=reported_ratio,
            summary=summary,
            ts=time.time(),
        )

    def poll_once(self, *, now: float | None = None) -> ScreenChangeEvent | None:
        """Captures a lightweight screenshot from `desktop` and evaluates one watcher tick."""
        if self.desktop.safety.hard_stopped:
            return None
        if bool(getattr(self.desktop, "_synthesizing", False)):
            self.mark_agent_action(now=now)
            return None

        title = self.desktop.get_active_window_title()
        if self._is_strata_overlay(title):
            return None
        if self.desktop.is_window_excluded(title):
            self._clear_pending()
            return None

        jpeg_bytes, was_redacted, _sw, _sh = self.desktop.capture_screen_jpeg(
            title,
            max_width=320,
            quality=55,
            draw_grid=False,
        )
        if was_redacted or not jpeg_bytes:
            self._clear_pending()
            return None

        return self.check_frame(jpeg_bytes, title, now=now)

    async def poll_once_async(self) -> ScreenChangeEvent | None:
        """Async non-blocking wrapper around `poll_once()`."""
        return await asyncio.to_thread(self.poll_once)

    async def watch(
        self,
        *,
        stop_event: asyncio.Event | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> AsyncIterator[ScreenChangeEvent]:
        """Async generator yielding settled `ScreenChangeEvent`s until cancelled or `stop_event` is set."""
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            if not (should_pause is not None and should_pause()):
                try:
                    event = await self.poll_once_async()
                except Exception:
                    event = None
                if event is not None:
                    yield event
            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval_seconds)
                    return
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self.poll_interval_seconds)

    async def run(
        self,
        on_change: Callable[[ScreenChangeEvent], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
        should_pause: Callable[[], bool] | None = None,
    ) -> None:
        """Background loop that invokes `await on_change(event)` for every settled screen change."""
        async for event in self.watch(stop_event=stop_event, should_pause=should_pause):
            await on_change(event)
