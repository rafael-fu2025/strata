"""Pure ink geometry, coordinate mapping, and stroke planning for Strata drawing.

Everything in this module is deterministic and dependency-free so it can be unit-tested
on Linux CI (no Win32 / PyAutoGUI / desktop packages required).

Coordinate contract
-------------------
- Tool inputs use normalized ``[x, y]`` pairs in ``0..1000`` space relative to a
  resolved canvas/drawable rectangle.
- ``points_to_screen_px`` maps normalized pairs into global virtual-desktop pixels.
- Overlay events carry global pixel points plus the monitor viewport metadata
  (``screen_origin_x/y``, ``screen_width/height``, ``monitor_index``) so
  ``cursor-overlay.js:handleAnnotation`` can map them back onto the overlay viewport.
- OS strokes consume the same global pixel coordinates via ``windows.send_mouse_input``.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

NORM_MAX = 1000.0

ANNOTATION_SHAPES = frozenset({"circle", "ellipse", "arrow", "underline", "box", "freehand"})

DEFAULT_VIEWPORT: dict[str, int] = {
    "screen_origin_x": 0,
    "screen_origin_y": 0,
    "screen_width": 1920,
    "screen_height": 1080,
    "monitor_index": 1,
}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def sanitize_annotation_shape(shape: str | None, *, has_to_target: bool = False) -> str:
    """Validates an annotation shape against the server-side whitelist.

    Unknown shapes fall back to ``arrow`` for A->B callouts or ``box`` for single targets,
    which preserves the historical overlay default while preventing silent mismatches.
    """
    clean = str(shape or "").strip().lower()
    if clean in ANNOTATION_SHAPES:
        return clean
    return "arrow" if has_to_target else "box"


def normalize_points(raw: Any, *, limit: float = NORM_MAX) -> list[list[float]]:
    """Validates and clamps a list of ``[x, y]`` pairs to ``0..limit``.

    Malformed, non-finite, or non-numeric entries are dropped. Returns an empty list
    when fewer than two usable points remain (a stroke needs at least a start and an end).
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[list[float]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            x = float(item[0])
            y = float(item[1])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        out.append([round(_clamp(x, 0.0, limit), 3), round(_clamp(y, 0.0, limit), 3)])
    return out if len(out) >= 2 else []


def points_to_screen_px(points: Sequence[Sequence[float]], bounds: dict[str, Any]) -> list[list[int]]:
    """Maps normalized ``0..1000`` points into global pixels inside ``bounds``.

    ``bounds`` is ``{"x", "y", "width", "height"}`` in virtual-desktop pixels. Values are
    clamped to the inclusive pixel range of the rectangle.
    """
    bx = int(bounds.get("x", 0))
    by = int(bounds.get("y", 0))
    bw = max(1, int(bounds.get("width", 1920)))
    bh = max(1, int(bounds.get("height", 1080)))
    out: list[list[int]] = []
    for pt in points:
        nx = float(pt[0])
        ny = float(pt[1])
        gx = bx + int(round((nx / NORM_MAX) * (bw - 1)))
        gy = by + int(round((ny / NORM_MAX) * (bh - 1)))
        gx = max(bx, min(bx + bw - 1, gx))
        gy = max(by, min(by + bh - 1, gy))
        out.append([gx, gy])
    return out


def resample_stroke(points: Sequence[Sequence[float]], spacing_px: float = 6.0) -> list[list[int]]:
    """Linearly interpolates a stroke so long segments become dense pointer-move events."""
    if not points:
        return []
    if len(points) == 1:
        return [[round(points[0][0]), round(points[0][1])]]
    spacing = max(1.0, float(spacing_px))
    out: list[list[int]] = [[round(points[0][0]), round(points[0][1])]]
    for i in range(1, len(points)):
        x0, y0 = float(points[i - 1][0]), float(points[i - 1][1])
        x1, y1 = float(points[i][0]), float(points[i][1])
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, int(math.ceil(dist / spacing)))
        for s in range(1, steps + 1):
            t = s / steps
            px = round(x0 + (x1 - x0) * t)
            py = round(y0 + (y1 - y0) * t)
            if out and out[-1] == [px, py]:
                continue
            out.append([px, py])
    return out


def build_stroke_plan(
    points: Any,
    bounds: dict[str, Any],
    *,
    spacing_px: float = 6.0,
) -> list[tuple[str, int, int]]:
    """Builds a pure OS-input plan: ``[("down", x, y), ("move", x, y), ..., ("up", x, y)]``.

    ``points`` are normalized ``0..1000`` pairs relative to ``bounds``. Returns an empty
    list when the points are invalid (fewer than two usable pairs).
    """
    norm = normalize_points(points)
    if not norm:
        return []
    px = points_to_screen_px(norm, bounds)
    dense = resample_stroke(px, spacing_px=spacing_px)
    if not dense:
        return []
    if len(dense) == 1:
        dense.append(list(dense[0]))
    plan: list[tuple[str, int, int]] = [("down", dense[0][0], dense[0][1])]
    for pt in dense[1:]:
        plan.append(("move", pt[0], pt[1]))
    plan.append(("up", dense[-1][0], dense[-1][1]))
    return plan


def _rect_from_grounded(grounded: Any) -> dict[str, Any] | None:
    rect = getattr(grounded, "rect", None)
    if isinstance(rect, dict):
        try:
            w = int(rect.get("width", 0) or 0)
            h = int(rect.get("height", 0) or 0)
            if w > 0 and h > 0:
                return {
                    "x": int(rect.get("x", 0) or 0),
                    "y": int(rect.get("y", 0) or 0),
                    "width": w,
                    "height": h,
                }
        except (TypeError, ValueError):
            pass
    sw = int(getattr(grounded, "screen_width", 0) or 0)
    sh = int(getattr(grounded, "screen_height", 0) or 0)
    if sw > 0 and sh > 0:
        return {
            "x": int(getattr(grounded, "screen_origin_x", 0) or 0),
            "y": int(getattr(grounded, "screen_origin_y", 0) or 0),
            "width": sw,
            "height": sh,
        }
    return None


def resolve_canvas_bounds(
    *,
    grounded: Any = None,
    monitor: Any = None,
    window: Any = None,
) -> dict[str, Any]:
    """Resolves a drawable rectangle in global pixels from any available geometry source.

    Priority: grounded target rect -> window rect -> monitor rect -> 1920x1080 fallback.
    The returned dict always contains ``x, y, width, height, monitor_index, source``.
    """
    if grounded is not None and getattr(grounded, "found", False):
        rect = _rect_from_grounded(grounded)
        if rect is not None:
            return {
                **rect,
                "monitor_index": int(getattr(grounded, "monitor_index", 1) or 1),
                "source": "grounded",
            }
    if window is not None:
        try:
            w = int(getattr(window, "width", 0) or 0)
            h = int(getattr(window, "height", 0) or 0)
            if w > 0 and h > 0:
                return {
                    "x": int(getattr(window, "x", 0) or 0),
                    "y": int(getattr(window, "y", 0) or 0),
                    "width": w,
                    "height": h,
                    "monitor_index": int(getattr(window, "monitor_index", 1) or 1),
                    "source": "window",
                }
        except (TypeError, ValueError):
            pass
    if monitor is not None:
        try:
            w = int(getattr(monitor, "width", 0) or 0)
            h = int(getattr(monitor, "height", 0) or 0)
            if w > 0 and h > 0:
                return {
                    "x": int(getattr(monitor, "x", 0) or 0),
                    "y": int(getattr(monitor, "y", 0) or 0),
                    "width": w,
                    "height": h,
                    "monitor_index": int(getattr(monitor, "index", 1) or 1),
                    "source": "monitor",
                }
        except (TypeError, ValueError):
            pass
    return {
        "x": 0,
        "y": 0,
        "width": 1920,
        "height": 1080,
        "monitor_index": 1,
        "source": "fallback",
    }


def monitor_viewport_meta(
    *,
    grounded: Any = None,
    monitor: Any = None,
) -> dict[str, int]:
    """Returns overlay viewport metadata (monitor space) for an annotation/cursor event.

    The overlay covers one monitor, so ``screen_width``/``screen_height`` must describe
    the full monitor and ``screen_origin_x/y`` its virtual-desktop origin. Callers that
    only have a window should resolve its monitor via ``monitor_index`` first.
    """
    if grounded is not None:
        return {
            "screen_origin_x": int(getattr(grounded, "screen_origin_x", 0) or 0),
            "screen_origin_y": int(getattr(grounded, "screen_origin_y", 0) or 0),
            "screen_width": int(getattr(grounded, "screen_width", 1920) or 1920),
            "screen_height": int(getattr(grounded, "screen_height", 1080) or 1080),
            "monitor_index": int(getattr(grounded, "monitor_index", 1) or 1),
        }
    if monitor is not None:
        return {
            "screen_origin_x": int(getattr(monitor, "x", 0) or 0),
            "screen_origin_y": int(getattr(monitor, "y", 0) or 0),
            "screen_width": int(getattr(monitor, "width", 1920) or 1920),
            "screen_height": int(getattr(monitor, "height", 1080) or 1080),
            "monitor_index": int(getattr(monitor, "index", 1) or 1),
        }
    return dict(DEFAULT_VIEWPORT)


def build_annotation_payload(
    *,
    shape: str,
    viewport: dict[str, int] | None = None,
    label: str = "",
    note: str = "",
    color: str = "coral",
    step: int | None = None,
    rect: dict[str, int] | None = None,
    points: list[list[int]] | None = None,
    action: str = "draw",
) -> dict[str, Any]:
    """Builds the ``annotation_event`` payload consumed by ``cursor-overlay.js``."""
    vp = {**DEFAULT_VIEWPORT, **(viewport or {})}
    return {
        "action": action,
        "shape": shape,
        "rect": rect,
        "points": points,
        "screen_width": int(vp.get("screen_width", 1920)),
        "screen_height": int(vp.get("screen_height", 1080)),
        "screen_origin_x": int(vp.get("screen_origin_x", 0)),
        "screen_origin_y": int(vp.get("screen_origin_y", 0)),
        "monitor_index": int(vp.get("monitor_index", 1)),
        "label": label,
        "note": note,
        "color": color,
        "step": int(step) if step is not None else None,
        "duration_ms": 0,
    }
