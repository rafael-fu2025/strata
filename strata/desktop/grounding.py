"""High-Speed Native Windows IUIAutomation (`FindAllBuildCache`) Grounding Engine.

Uses `UIAutomationCore.dll` directly via `comtypes` with `IUIAutomationCacheRequest` and
`FindAllBuildCache(TreeScope_Descendants, interactive_condition, cache_request)`:
- Fetches `Name`, `AutomationId`, `ControlType`, `BoundingRectangle`, and `IsOffscreen`
  for every interactive element in a window in ONE cross-process C++ COM call (~15-60ms warm).
- Searches Foreground Window (unlimited depth — reaches deep Chrome/Electron controls like
  'New Tab', 'Minimize', 'Back', links, and buttons), Taskbar (`Shell_TrayWnd`), and Desktop
  icons (`SysListView32`) with zero oversized-container false positives.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import json
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from strata.desktop.controller import DesktopController
from strata.providers.keys import KeyPoolManager


_STOP_WORDS = {
    "the", "a", "an", "of", "on", "in", "at", "to", "for", "with",
    "desktop", "shortcut", "icon", "button", "window", "active",
    "top", "right", "left", "bottom", "corner", "bar", "taskbar", "app",
    "application", "menu", "item", "link", "field", "input", "box", "click",
    "double", "open", "dash", "horizontal", "browser", "current", "plus",
    "option", "dropdown", "selector", "picker", "list", "popup", "popover",
    "panel", "model", "section", "area", "element", "control",
}

# UIA Property IDs
_UIA_BOUNDING_RECTANGLE = 30001
_UIA_CONTROL_TYPE = 30003
_UIA_NAME = 30005
_UIA_AUTOMATION_ID = 30011
_UIA_HELP_TEXT = 30013
_UIA_IS_OFFSCREEN = 30022

# Generalized UIA ControlType IDs covering Win32, WPF, UWP/WinUI, Qt, Electron, and Browsers
_INTERACTIVE_CONTROL_TYPES = (
    50000,  # Button
    50002,  # CheckBox
    50003,  # ComboBox
    50004,  # Edit
    50005,  # Hyperlink
    50006,  # Image (catches icon buttons with alt/accessible labels)
    50007,  # ListItem
    50011,  # MenuItem
    50013,  # RadioButton
    50019,  # TabItem
    50020,  # Text (catches web/Electron/WinUI menu items & labels)
    50024,  # TreeItem
    50029,  # DataItem
    50031,  # SplitButton
    50035,  # HeaderItem
)

_PRIMARY_INTERACTIVE_TYPES = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50019, 50024, 50031}

# Generalized spatial/visual/canvas cues (zero app-specific terms; covers grids,
# spreadsheets, whiteboards, design tools, maps, charts, and games).
_SPATIAL_CANVAS_NOUNS = {
    "square", "cell", "tile", "canvas", "board", "grid", "piece", "token",
    "sprite", "node", "vertex", "shape", "circle", "rectangle", "triangle",
    "dot", "marker", "pin", "handle", "slider", "thumb", "waypoint",
    "object", "figure", "diagram", "point", "region", "zone", "slot",
    "card", "block", "arrow", "line", "curve", "ring",
}
_VISUAL_SPATIAL_MODIFIERS = {
    "white", "black", "red", "blue", "green", "yellow", "orange", "purple",
    "pink", "cyan", "teal", "gray", "grey", "dark", "light", "bright",
    "empty", "blank", "open", "highlighted", "selected", "glowing", "colored",
    "shaded", "filled", "outlined", "on", "at", "in", "near", "above", "below",
    "between", "beside", "left", "right", "top", "bottom", "center", "middle",
    "corner", "row", "column", "col", "diagonal",
}
_GRID_CELL_STANDALONE_RE = re.compile(r"^[a-z]\d{1,2}$", re.I)
_GRID_CELL_LOCATOR_RE = re.compile(
    r"\b(?:square|cell|tile|slot|grid|box|position|spot|at|on|to|from)\s+[a-z]\d{1,2}\b",
    re.I,
)
_ROW_COL_RE = re.compile(r"\b(?:row|column|col)\s+\d+\b", re.I)

_tls = threading.local()


@dataclass
class GroundedTarget:
    found: bool
    x: int = 0
    y: int = 0
    rect: dict[str, int] | None = None
    screen_width: int = 1920
    screen_height: int = 1080
    box_2d: list[int] | None = None
    label: str = ""
    reason: str = ""
    model: str = "win-uia-cache"
    latency_ms: float = 0.0


def _get_uia_ctx() -> tuple[Any, Any, Any, Any, Any] | None:
    """Initializes and caches per-thread COM IUIAutomation + CacheRequest + Conditions."""
    if sys.platform != "win32":
        return None
    ctx = getattr(_tls, "ctx", None)
    if ctx is not None:
        return ctx
    try:
        import comtypes  # type: ignore
        import comtypes.client  # type: ignore

        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(uia_mod.CUIAutomation, interface=uia_mod.IUIAutomation)
        cr = uia.CreateCacheRequest()
        for pid in (
            _UIA_BOUNDING_RECTANGLE,
            _UIA_CONTROL_TYPE,
            _UIA_NAME,
            _UIA_AUTOMATION_ID,
            _UIA_HELP_TEXT,
            _UIA_IS_OFFSCREEN,
        ):
            cr.AddProperty(pid)

        conds = [uia.CreatePropertyCondition(_UIA_CONTROL_TYPE, ct) for ct in _INTERACTIVE_CONTROL_TYPES]
        interactive_cond = uia.CreateOrConditionFromArray(conds)
        listitem_cond = uia.CreatePropertyCondition(_UIA_CONTROL_TYPE, 50007)
        ctx = (uia_mod, uia, cr, interactive_cond, listitem_cond)
        _tls.ctx = ctx
        return ctx
    except Exception:
        return None


def _find_desktop_listview_hwnd() -> int:
    """Finds the Win32 HWND of the Windows Desktop icon SysListView32 in microseconds."""
    if sys.platform != "win32":
        return 0
    user32 = ctypes.windll.user32
    progman = user32.FindWindowW("Progman", None)
    if progman:
        defview = user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None)
        if defview:
            lv = user32.FindWindowExW(defview, 0, "SysListView32", None)
            if lv:
                return int(lv)

    # On Windows 10/11 with wallpaper slideshow/WorkerW, SHELLDLL_DefView lives under a WorkerW
    found_lv = 0
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal found_lv
        defview = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if defview:
            lv = user32.FindWindowExW(defview, 0, "SysListView32", None)
            if lv:
                found_lv = int(lv)
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return found_lv


def _find_foreground_popup_hwnds(fg_hwnd: int) -> list[int]:
    """Finds visible floating popup/menu/flyout HWNDs owned by the foreground process (or Win32 #32768 menus)."""
    if sys.platform != "win32" or not fg_hwnd:
        return []
    user32 = ctypes.windll.user32
    fg_pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
    target_pid = int(fg_pid.value)

    popups: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    cls_buf = ctypes.create_unicode_buffer(128)
    title_buf = ctypes.create_unicode_buffer(128)

    def enum_cb(hwnd: int, _lparam: int) -> bool:
        h = int(hwnd)
        if h == fg_hwnd or not user32.IsWindowVisible(h):
            return True
        user32.GetClassNameW(h, cls_buf, 128)
        cls_name = cls_buf.value
        # Standard Win32 popup/context menu (#32768) or XAML/WinUI/Chromium/Qt/Electron popup windows
        if cls_name == "#32768":
            popups.append(h)
            return True
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if int(pid.value) == target_pid:
            user32.GetWindowTextW(h, title_buf, 128)
            if "strata desktop overlay" not in title_buf.value.lower():
                popups.append(h)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return popups[:6]


def _clean_query(target: str) -> tuple[str, list[str], str]:
    """Returns (cleaned_phrase, tokens, scope) where scope is 'desktop'|'taskbar'|'window'."""
    low = target.lower().strip()
    scope = "window"
    if "desktop" in low or "shortcut" in low:
        scope = "desktop"
    elif "taskbar" in low or "system tray" in low or "start menu" in low or low == "start":
        scope = "taskbar"

    raw_tokens = re.findall(r"[a-z0-9.+_-]+", low)
    meaningful = [t for t in raw_tokens if t not in _STOP_WORDS]
    if not meaningful:
        meaningful = raw_tokens
    phrase = " ".join(meaningful).strip() or low
    return phrase, meaningful, scope


def _is_spatial_visual_query(target: str) -> bool:
    """Generalized detector for spatial/canvas/grid/visual targets that should not match noisy UIA text."""
    low = target.strip().lower()
    if not low:
        return False
    if _GRID_CELL_STANDALONE_RE.match(low):
        return True
    if _GRID_CELL_LOCATOR_RE.search(low) or _ROW_COL_RE.search(low):
        return True
    words = set(re.findall(r"[a-z0-9]+", low))
    has_canvas_noun = bool(words & _SPATIAL_CANVAS_NOUNS)
    if has_canvas_noun and bool(words & _VISUAL_SPATIAL_MODIFIERS):
        return True
    return False


def _score_name_match(
    candidate_name: str,
    phrase: str,
    tokens: list[str],
    *,
    is_text_node: bool = False,
) -> float:
    """Scores how well an accessibility label matches the requested target (0.0 .. 1.0)."""
    cand = candidate_name.strip().lower()
    if not cand or not phrase:
        return 0.0
    if cand == phrase:
        return 1.0
    # Passive UIA Text nodes that are long sentences/logs/chat messages should not hijack UI queries
    if is_text_node and len(cand) > max(int(len(phrase) * 2.2), len(phrase) + 24):
        return 0.0
    if phrase in cand:
        ratio = len(phrase) / max(len(cand), 1)
        if is_text_node and ratio < 0.45:
            return 0.0
        return 0.85 + 0.14 * ratio
    # Whole-word match when candidate is a short exact UI label like "Neon", "Auto", "Helium"
    # Require candidate to cover a substantial share of the phrase so a stray sidebar word
    # (e.g. "move" or "start") never hijacks a multi-word description.
    min_cover = max(4, int(len(phrase) * 0.6))
    if not is_text_node and len(cand) >= min_cover and re.search(rf"\b{re.escape(cand)}\b", phrase):
        return 0.86
    if not is_text_node and cand in phrase and len(cand) >= min_cover:
        return 0.78
    if tokens:
        cand_tokens = set(re.findall(r"[a-z0-9.+_-]+", cand))
        if is_text_node and len(cand_tokens) > len(tokens) + 3:
            return 0.0
        matched = sum(1 for t in tokens if t in cand_tokens or (len(t) >= 4 and t in cand))
        if matched == len(tokens):
            return 0.88 if not is_text_node else 0.84
        if matched > 0 and not is_text_node:
            score = matched / len(tokens)
            return score * 0.75 if score >= 0.67 else 0.0
    return 0.0


def _rect_center(rect: Any, sw: int, sh: int) -> tuple[int, int, dict[str, int]] | None:
    try:
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None
    w = right - left
    h = bottom - top
    if w <= 2 or h <= 2 or right <= 0 or bottom <= 0 or left >= sw or top >= sh:
        return None
    if (w > sw * 0.60 and h > sh * 0.45) or (w * h > sw * sh * 0.25):
        return None
    clamped_l = max(0, min(sw - 1, left))
    clamped_t = max(0, min(sh - 1, top))
    clamped_r = max(clamped_l + 2, min(sw, right))
    clamped_b = max(clamped_t + 2, min(sh, bottom))
    cx = max(1, min(sw - 1, (clamped_l + clamped_r) // 2))
    cy = max(1, min(sh - 1, (clamped_t + clamped_b) // 2))
    return cx, cy, {
        "x": clamped_l,
        "y": clamped_t,
        "width": clamped_r - clamped_l,
        "height": clamped_b - clamped_t,
    }


def _scan_hwnd_cached(
    hwnd: int,
    tree_scope: int,
    cond: Any,
    phrase: str,
    tokens: list[str],
    sw: int,
    sh: int,
    bonus: float,
    uia: Any,
    cr: Any,
    best: tuple[float, int, int, str, dict[str, int]] | None,
    *,
    spatial_visual: bool = False,
) -> tuple[float, int, int, str, dict[str, int]] | None:
    if not hwnd:
        return best
    try:
        root = uia.ElementFromHandle(hwnd)
        if root is None:
            return best
        arr = root.FindAllBuildCache(tree_scope, cond, cr)
        if arr is None:
            return best
        count = arr.Length
        for i in range(count):
            el = arr.GetElement(i)
            try:
                if el.CachedIsOffscreen:
                    continue
                ctype = int(el.CachedControlType or 0)
                is_primary = ctype in _PRIMARY_INTERACTIVE_TYPES
                is_text_node = ctype == 50020
                if spatial_visual and not is_primary:
                    continue
                name = (el.CachedName or "").strip()
                auto_id = (el.CachedAutomationId or "").strip()
                help_text = (el.CachedHelpText or "").strip()
                if not name and not auto_id and not help_text:
                    continue
                score = _score_name_match(name, phrase, tokens, is_text_node=is_text_node) if name else 0.0
                if help_text:
                    h_score = _score_name_match(help_text, phrase, tokens, is_text_node=is_text_node) * 0.94
                    if h_score > score:
                        score = h_score
                if auto_id:
                    id_score = _score_name_match(auto_id, phrase, tokens, is_text_node=is_text_node) * 0.92
                    if id_score > score:
                        score = id_score
                if score <= 0.0:
                    continue
                if spatial_visual and score < 0.98:
                    continue
                center = _rect_center(el.CachedBoundingRectangle, sw, sh)
                if center is None:
                    continue
                ctype_adj = 0.03 if is_primary else (-0.10 if is_text_node else -0.04)
                total = score + bonus + ctype_adj
                if best is None or total > best[0]:
                    best = (total, center[0], center[1], name or help_text or auto_id, center[2])
                    if best[0] >= 1.07:
                        return best
            except Exception:
                continue
    except Exception:
        pass
    return best


def _ground_via_uia_cache_sync(target_description: str, sw: int, sh: int) -> GroundedTarget:
    """Single-call cached IUIAutomation search across Foreground Window, Taskbar, and Desktop."""
    t0 = time.perf_counter()
    ctx = _get_uia_ctx()
    if ctx is None:
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason="Windows IUIAutomation unavailable.",
            model="win-uia-cache",
        )

    uia_mod, uia, cr, interactive_cond, listitem_cond = ctx
    user32 = ctypes.windll.user32
    phrase, tokens, scope = _clean_query(target_description)
    spatial_visual = _is_spatial_visual_query(target_description)
    best: tuple[float, int, int, str, dict[str, int]] | None = None

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    tb_hwnd = int(user32.FindWindowW("Shell_TrayWnd", None) or 0)
    desktop_lv_hwnd = _find_desktop_listview_hwnd()

    def do_foreground() -> None:
        nonlocal best
        if not fg_hwnd:
            return
        # Skip Strata's own overlay if it ever briefly holds foreground
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(fg_hwnd, buf, 256)
        if "strata desktop overlay" in buf.value.lower():
            return
        # 1. Scan any floating popups / context menus / dropdown flyouts owned by the active app first
        for popup_hwnd in _find_foreground_popup_hwnds(fg_hwnd):
            best = _scan_hwnd_cached(
                popup_hwnd,
                uia_mod.TreeScope_Descendants,
                interactive_cond,
                phrase,
                tokens,
                sw,
                sh,
                0.08 if scope == "window" else 0.04,
                uia,
                cr,
                best,
                spatial_visual=spatial_visual,
            )
            if best is not None and best[0] >= 1.04:
                return
        # 2. Scan the main foreground window
        best = _scan_hwnd_cached(
            fg_hwnd,
            uia_mod.TreeScope_Descendants,
            interactive_cond,
            phrase,
            tokens,
            sw,
            sh,
            0.05 if scope == "window" else 0.0,
            uia,
            cr,
            best,
            spatial_visual=spatial_visual,
        )

    def do_taskbar() -> None:
        nonlocal best
        best = _scan_hwnd_cached(
            tb_hwnd,
            uia_mod.TreeScope_Descendants,
            interactive_cond,
            phrase,
            tokens,
            sw,
            sh,
            0.05 if scope == "taskbar" else 0.0,
            uia,
            cr,
            best,
            spatial_visual=spatial_visual,
        )

    def do_desktop() -> None:
        nonlocal best
        best = _scan_hwnd_cached(
            desktop_lv_hwnd,
            uia_mod.TreeScope_Children,
            listitem_cond,
            phrase,
            tokens,
            sw,
            sh,
            0.06 if scope == "desktop" else 0.0,
            uia,
            cr,
            best,
            spatial_visual=spatial_visual,
        )

    if scope == "desktop":
        do_desktop()
        if best is None or best[0] < 0.85:
            do_taskbar()
    elif scope == "taskbar":
        do_taskbar()
        if best is None or best[0] < 0.85:
            do_foreground()
    else:
        do_foreground()
        if not spatial_visual:
            if best is None or best[0] < 0.85:
                do_taskbar()
            if best is None or best[0] < 0.85:
                do_desktop()

    elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
    if best is None or best[0] < 0.78:
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason=f"'{target_description}' not found in cached Windows UIA tree ({elapsed}ms).",
            model="win-uia-cache",
            latency_ms=elapsed,
        )

    return GroundedTarget(
        found=True,
        x=best[1],
        y=best[2],
        rect=best[4],
        screen_width=sw,
        screen_height=sh,
        label=best[3],
        reason=f"Windows UIA CacheRequest exact match ({elapsed}ms)",
        model="win-uia-cache",
        latency_ms=elapsed,
    )


def _load_grid_font(size: int = 12) -> Any:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def overlay_coordinate_grid(img: Image.Image) -> Image.Image:
    """Draws a crisp 0..1000 normalized coordinate ruler grid onto an in-memory PIL image.

    Sent ONLY to the Tier 2 vision LLM (never displayed to the user) so any vision model
    can read exact normalized coordinates directly from the ruler instead of guessing pixels.
    """
    base = img.convert("RGBA")
    w, h = base.size
    if w < 64 or h < 64:
        return base.convert("RGB")

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    edge_font = _load_grid_font(12)
    inner_font = _load_grid_font(10)

    # 1. Minor grid lines every 50 normalized units (subtle hairline, ~16% alpha)
    for step in range(50, 1000, 100):
        gx = int(round((step / 1000.0) * w))
        gy = int(round((step / 1000.0) * h))
        draw.line([(gx, 0), (gx, h)], fill=(0, 235, 255, 42), width=1)
        draw.line([(0, gy), (w, gy)], fill=(0, 235, 255, 42), width=1)

    # 2. Major grid lines every 100 normalized units (~38% alpha) + 4-edge ruler pills
    def _draw_pill(x0: int, y0: int, text: str, font: Any, text_fill: tuple[int, int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = max(1, bbox[2] - bbox[0])
        th = max(1, bbox[3] - bbox[1])
        pad_x, pad_y = 3, 2
        px0 = max(0, min(w - tw - pad_x * 2 - 1, x0))
        py0 = max(0, min(h - th - pad_y * 2 - 1, y0))
        px1 = px0 + tw + pad_x * 2
        py1 = py0 + th + pad_y * 2
        draw.rectangle([px0, py0, px1, py1], fill=(8, 12, 18, 215), outline=(0, 245, 220, 150), width=1)
        draw.text((px0 + pad_x, py0 + pad_y - bbox[1]), text, fill=text_fill, font=font)

    for step in range(100, 1000, 100):
        gx = int(round((step / 1000.0) * w))
        gy = int(round((step / 1000.0) * h))
        draw.line([(gx, 0), (gx, h)], fill=(0, 245, 220, 98), width=1)
        draw.line([(0, gy), (w, gy)], fill=(0, 245, 220, 98), width=1)
        label = str(step)
        # Top & bottom X-axis ruler ticks
        _draw_pill(gx - 14, 2, label, edge_font, (0, 255, 230, 255))
        _draw_pill(gx - 14, h - 19, label, edge_font, (0, 255, 230, 255))
        # Left & right Y-axis ruler ticks
        _draw_pill(2, gy - 8, label, edge_font, (0, 255, 230, 255))
        _draw_pill(w - 30, gy - 8, label, edge_font, (0, 255, 230, 255))

    # Origin marker
    _draw_pill(2, 2, "0", edge_font, (255, 235, 110, 255))

    # 3. Sparse interior crosshair anchors at (200, 500, 800) x (200, 500, 800)
    for ix in (200, 500, 800):
        for iy in (200, 500, 800):
            gx = int(round((ix / 1000.0) * w))
            gy = int(round((iy / 1000.0) * h))
            draw.line([(gx - 5, gy), (gx + 5, gy)], fill=(255, 230, 80, 175), width=1)
            draw.line([(gx, gy - 5), (gx, gy + 5)], fill=(255, 230, 80, 175), width=1)
            _draw_pill(gx + 5, gy + 5, f"{ix},{iy}", inner_font, (255, 235, 110, 235))

    return Image.alpha_composite(base, overlay).convert("RGB")


def render_coordinate_grid_jpeg(jpeg_bytes: bytes, *, quality: int = 84) -> bytes:
    """Applies the 0..1000 coordinate ruler grid onto JPEG bytes in-memory and returns new JPEG bytes."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        gridded = overlay_coordinate_grid(img)
    buf = io.BytesIO()
    gridded.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _resolve_active_custom_vision_provider(cfg: Any) -> tuple[Any | None, str, str]:
    """Resolves the user's active configured Custom Endpoint vision provider (never hardcoded)."""
    cp = None
    model_id = ""
    active_spec = (getattr(cfg, "active_provider", "") or "").strip()
    if active_spec.startswith("custom:"):
        parts = active_spec.split(":", 2)
        if len(parts) >= 2:
            cp = cfg.get_custom_provider(parts[1])
            if cp is not None:
                model_id = parts[2] if len(parts) == 3 and parts[2] else cp.default_model
    if cp is None:
        cp = next((c for c in getattr(cfg, "custom_providers", []) if c.enabled), None)
        if cp is not None:
            model_id = cp.default_model

    if cp is None or not cp.enabled:
        return None, "", "custom-vision"

    matched_model = next((m for m in (cp.models or []) if m.id == model_id), None)
    display_label = (matched_model.display_name if matched_model and matched_model.display_name else model_id) or cp.name
    return cp, model_id, display_label


def _strip_model_json_wrappers(raw_text: str) -> str:
    """Removes optional <think>...</think> reasoning blocks and markdown code fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text or "", flags=re.S | re.I).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I).strip()
    return cleaned


def _coerce_item_to_grounded(
    entry: dict[str, Any] | None,
    query: str,
    sw: int,
    sh: int,
    display_label: str,
    elapsed_ms: float,
) -> GroundedTarget:
    if not isinstance(entry, dict):
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=query,
            reason=f"'{query}' omitted from vision response ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
        )

    found_val = entry.get("found")
    has_xy = entry.get("x") is not None and entry.get("y") is not None
    is_found = bool(found_val) if found_val is not None else has_xy
    if not is_found or not has_xy:
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=str(entry.get("label") or query),
            reason=f"'{query}' not visible ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
        )

    try:
        nx = max(0.0, min(1000.0, float(entry["x"])))
        ny = max(0.0, min(1000.0, float(entry["y"])))
        nw = max(16.0, min(400.0, float(entry.get("width") or 40)))
        nh = max(16.0, min(400.0, float(entry.get("height") or 40)))
    except (TypeError, ValueError):
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=query,
            reason=f"Invalid coordinates for '{query}' ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
        )

    cx = max(0, min(sw - 1, int(round((nx / 1000.0) * sw))))
    cy = max(0, min(sh - 1, int(round((ny / 1000.0) * sh))))
    rw = max(20, min(sw, int(round((nw / 1000.0) * sw))))
    rh = max(20, min(sh, int(round((nh / 1000.0) * sh))))
    rx = max(0, min(sw - rw, cx - rw // 2))
    ry = max(0, min(sh - rh, cy - rh // 2))
    box_2d = [
        max(0, int(round(ny - nh / 2.0))),
        max(0, int(round(nx - nw / 2.0))),
        min(1000, int(round(ny + nh / 2.0))),
        min(1000, int(round(nx + nw / 2.0))),
    ]
    return GroundedTarget(
        found=True,
        x=cx,
        y=cy,
        rect={"x": rx, "y": ry, "width": rw, "height": rh},
        screen_width=sw,
        screen_height=sh,
        box_2d=box_2d,
        label=str(entry.get("label") or query),
        reason=f"{display_label} grid-vision ({elapsed_ms}ms)",
        model=f"custom:{display_label}",
        latency_ms=elapsed_ms,
    )


def _parse_batch_vision_response(
    raw_text: str,
    targets: list[str],
    sw: int,
    sh: int,
    display_label: str,
    elapsed_ms: float,
) -> list[GroundedTarget]:
    """Parses single-shot JSON response from a vision LLM into ordered GroundedTarget results."""
    cleaned = _strip_model_json_wrappers(raw_text)
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", cleaned, re.S)
        if not m:
            raise
        parsed = json.loads(m.group(1))

    raw_items: list[dict[str, Any]] = []
    if isinstance(parsed, dict):
        if isinstance(parsed.get("targets"), list):
            raw_items = [it for it in parsed["targets"] if isinstance(it, dict)]
        elif isinstance(parsed.get("items"), list):
            raw_items = [it for it in parsed["items"] if isinstance(it, dict)]
        elif len(targets) == 1:
            raw_items = [parsed]
    elif isinstance(parsed, list):
        raw_items = [it for it in parsed if isinstance(it, dict)]

    by_index: dict[int, dict[str, Any]] = {}
    unassigned: list[dict[str, Any]] = []
    for item in raw_items:
        idx_val = item.get("index")
        if isinstance(idx_val, int) and 0 <= idx_val < len(targets) and idx_val not in by_index:
            by_index[idx_val] = item
        else:
            unassigned.append(item)

    # Match remaining items by query string first, then positional fallback
    norm_queries = [t.strip().lower() for t in targets]
    still_unassigned: list[dict[str, Any]] = []
    for item in unassigned:
        q_val = str(item.get("query") or "").strip().lower()
        matched_i = None
        if q_val:
            for i, nq in enumerate(norm_queries):
                if i not in by_index and (q_val == nq or q_val in nq or nq in q_val):
                    matched_i = i
                    break
        if matched_i is not None:
            by_index[matched_i] = item
        else:
            still_unassigned.append(item)

    pos_iter = iter(still_unassigned)
    results: list[GroundedTarget] = []
    for i, target_desc in enumerate(targets):
        entry = by_index.get(i)
        if entry is None:
            entry = next(pos_iter, None)
        results.append(_coerce_item_to_grounded(entry, target_desc, sw, sh, display_label, elapsed_ms))
    return results


async def _ground_batch_via_custom_endpoint(
    targets: list[str],
    desktop: DesktopController,
    key_pool: KeyPoolManager,
) -> list[GroundedTarget]:
    """Tier 2 single-shot batch fallback: ONE screenshot + 0..1000 coordinate ruler grid -> ONE Custom Endpoint call."""
    if not targets:
        return []
    t0 = time.perf_counter()
    cfg = desktop.config
    sw, sh = desktop.get_screen_size()
    cp, model_id, display_label = _resolve_active_custom_vision_provider(cfg)

    if cp is None:
        return [
            GroundedTarget(
                found=False,
                screen_width=sw,
                screen_height=sh,
                label=t,
                reason=f"'{t}' not found in Windows UIA and no custom vision endpoint is configured.",
                model="custom-vision",
            )
            for t in targets
        ]

    jpeg_bytes, was_redacted, sw, sh = await asyncio.to_thread(
        desktop.capture_screen_jpeg, None, max_width=1440, quality=85, draw_grid=False
    )
    if was_redacted:
        return [
            GroundedTarget(
                found=False,
                screen_width=sw,
                screen_height=sh,
                label=t,
                reason="Blocked by Privacy Shield (excluded window is focused).",
                model=f"custom:{display_label}",
            )
            for t in targets
        ]

    # Overlay crisp 0..1000 coordinate ruler in-memory (never shown to the user)
    gridded_jpeg = await asyncio.to_thread(render_coordinate_grid_jpeg, jpeg_bytes, quality=84)
    b64_img = base64.b64encode(gridded_jpeg).decode("ascii")

    numbered_targets = "\n".join(f'{idx}. "{t}"' for idx, t in enumerate(targets))
    prompt = (
        f"You are locating {len(targets)} visual target(s) on this {sw}x{sh} screen.\n"
        "A cyan 0..1000 normalized coordinate ruler grid is overlaid on the image:\n"
        "- Major lines every 100 units (labeled on all 4 edges: 0..1000).\n"
        "- Minor lines every 50 units.\n"
        "- Yellow interior anchor tags show exact (x,y) intersections.\n"
        "Read the nearest grid lines and ruler numbers to find the EXACT visual center (x, y) "
        "on the 0..1000 scale (0,0 = top-left; 1000,1000 = bottom-right) for EVERY target below:\n"
        f"{numbered_targets}\n\n"
        "Return ONLY valid JSON with no prose:\n"
        '{"targets": [{"index": 0, "query": "<exact target>", "found": true, '
        '"x": <0..1000>, "y": <0..1000>, "width": <0..1000>, "height": <0..1000>, '
        '"confidence": <0.0..1.0>, "label": "<short name>"}]}\n'
        "Set found=false only if a target is genuinely not visible on screen."
    )

    api_key = ""
    key_entry = None
    if cp.requires_api_key:
        cands = key_pool.get_candidates(cp.pool_key)
        if not cands:
            return [
                GroundedTarget(
                    found=False,
                    screen_width=sw,
                    screen_height=sh,
                    label=t,
                    reason=f"No API key configured for custom endpoint '{cp.name}'.",
                    model=f"custom:{display_label}",
                )
                for t in targets
            ]
        api_key, key_entry = cands[0]

    base_url = cp.base_url.rstrip("/")
    headers: dict[str, str] = {"content-type": "application/json", **cp.extra_headers}
    max_tokens = min(1024, 192 + 128 * len(targets))

    try:
        async with httpx.AsyncClient(timeout=22.0) as client:
            if cp.api_format == "anthropic_compatible":
                url = f"{base_url}/messages"
                if api_key:
                    headers["x-api-key"] = api_key
                headers.setdefault("anthropic-version", "2023-06-01")
                body: dict[str, Any] = {
                    "model": model_id,
                    "max_tokens": max_tokens,
                    "temperature": 0.0,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64_img}},
                                {"type": "text", "text": prompt},
                            ],
                        }
                    ],
                }
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                raw_text = "".join(
                    blk.get("text", "") for blk in (resp.json().get("content") or []) if isinstance(blk, dict)
                )
            else:
                url = f"{base_url}/chat/completions"
                if api_key:
                    headers["authorization"] = f"Bearer {api_key}"
                body = {
                    "model": model_id,
                    "max_tokens": max_tokens,
                    "temperature": 0.0,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                                {"type": "text", "text": prompt},
                            ],
                        }
                    ],
                }
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                raw_text = str(resp.json()["choices"][0]["message"]["content"] or "")

        if key_entry is not None:
            key_pool.report_success(key_entry)

        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        return _parse_batch_vision_response(raw_text, targets, sw, sh, display_label, elapsed)
    except Exception as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        return [
            GroundedTarget(
                found=False,
                screen_width=sw,
                screen_height=sh,
                label=t,
                reason=f"{display_label} vision error: {exc}",
                model=f"custom:{display_label}",
                latency_ms=elapsed,
            )
            for t in targets
        ]


async def _ground_via_custom_endpoint(
    target_description: str,
    desktop: DesktopController,
    key_pool: KeyPoolManager,
) -> GroundedTarget:
    """Tier 2 fallback: uses the user's active configured Custom Endpoint vision model with 0..1000 coordinate grid."""
    results = await _ground_batch_via_custom_endpoint([target_description], desktop, key_pool)
    return results[0]


async def ground_batch(
    targets: list[str],
    desktop: DesktopController,
    key_pool: KeyPoolManager,
    *,
    prefer_vision: bool = False,
) -> list[GroundedTarget]:
    """2-Tier Batch Grounding: Tier 1 UIA -> single-shot Tier 2 Custom Endpoint vision with 0..1000 grid."""
    if not targets:
        return []
    sw, sh = desktop.get_screen_size()
    if desktop.headless:
        out: list[GroundedTarget] = []
        n = len(targets)
        for i, t in enumerate(targets):
            frac = (i + 1) / (n + 1)
            cx = max(1, min(sw - 1, int(round(sw * frac))))
            cy = sh // 2
            out.append(
                GroundedTarget(
                    found=True,
                    x=cx,
                    y=cy,
                    rect={"x": max(0, cx - 24), "y": max(0, cy - 18), "width": 48, "height": 36},
                    screen_width=sw,
                    screen_height=sh,
                    label=t,
                    reason="Headless simulation target",
                    model="win-uia-cache",
                )
            )
        return out

    active_title = desktop.get_active_window_title()
    if desktop.is_window_excluded(active_title):
        return [
            GroundedTarget(
                found=False,
                screen_width=sw,
                screen_height=sh,
                label=t,
                reason=f"Blocked by Privacy Shield ('{active_title}' is excluded).",
                model="win-uia-cache",
            )
            for t in targets
        ]

    results: list[GroundedTarget | None] = [None] * len(targets)
    missed_indices: list[int] = []
    missed_queries: list[str] = []

    if not prefer_vision:
        def _uia_batch_sync() -> list[GroundedTarget]:
            return [_ground_via_uia_cache_sync(t, sw, sh) for t in targets]

        uia_hits = await asyncio.to_thread(_uia_batch_sync)
        for idx, hit in enumerate(uia_hits):
            if hit.found:
                results[idx] = hit
            else:
                missed_indices.append(idx)
                missed_queries.append(targets[idx])
    else:
        missed_indices = list(range(len(targets)))
        missed_queries = list(targets)

    if missed_queries:
        vision_hits = await _ground_batch_via_custom_endpoint(missed_queries, desktop, key_pool)
        for idx, vhit in zip(missed_indices, vision_hits):
            results[idx] = vhit

    return [
        r
        if r is not None
        else GroundedTarget(found=False, screen_width=sw, screen_height=sh, label=targets[i], reason="Not grounded")
        for i, r in enumerate(results)
    ]


async def ground_pair(
    from_target: str,
    to_target: str,
    desktop: DesktopController,
    key_pool: KeyPoolManager,
) -> tuple[GroundedTarget, GroundedTarget]:
    """Single-shot pair grounding for directional arrows and drags (1 screenshot, 0 spatial drift)."""
    results = await ground_batch([from_target, to_target], desktop, key_pool)
    return results[0], results[1]


async def ground_ui_target(
    target_description: str,
    desktop: DesktopController,
    key_pool: KeyPoolManager,
) -> GroundedTarget:
    """2-Tier Grounding: Native Windows UIA (~35-100ms) -> Active Custom Endpoint Vision (canvases/games/icons)."""
    sw, sh = desktop.get_screen_size()
    if desktop.headless:
        return GroundedTarget(
            found=True,
            x=sw // 2,
            y=sh // 2,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason="Headless simulation center",
            model="win-uia-cache",
        )

    active_title = desktop.get_active_window_title()
    if desktop.is_window_excluded(active_title):
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason=f"Blocked by Privacy Shield ('{active_title}' is excluded).",
            model="win-uia-cache",
        )

    # Tier 1: Fast native Windows UIA FindAllBuildCache (~35-100ms)
    uia_hit = await asyncio.to_thread(_ground_via_uia_cache_sync, target_description, sw, sh)
    if uia_hit.found:
        return uia_hit

    # Tier 2: Active Custom Endpoint Vision with 0..1000 coordinate ruler grid
    return await _ground_via_custom_endpoint(target_description, desktop, key_pool)


def _list_visible_elements_sync(sw: int, sh: int, limit: int = 40) -> list[dict[str, Any]]:
    """Lists distinct visible interactive UIA elements balanced across the entire foreground window.

    Uses spatial region bucketing (top bar, left sidebar, center main canvas, right panel)
    so long sidebars or chat lists never starve main-canvas controls in any application.
    """
    ctx = _get_uia_ctx()
    if ctx is None:
        return []
    uia_mod, uia, cr, interactive_cond, _listitem_cond = ctx
    user32 = ctypes.windll.user32
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    if not fg_hwnd:
        return []
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(fg_hwnd, buf, 256)
    if "strata desktop overlay" in buf.value.lower():
        return []

    hwnds = _find_foreground_popup_hwnds(fg_hwnd) + [fg_hwnd]
    buckets: dict[str, list[dict[str, Any]]] = {
        "top": [],
        "center": [],
        "right": [],
        "left": [],
    }
    seen_keys: set[tuple[str, int, int]] = set()
    # Cap each spatial bucket so a long sidebar list never crowds out center/right/top controls
    bucket_caps = {
        "top": max(8, limit // 4),
        "center": max(16, limit // 2),
        "right": max(8, limit // 4),
        "left": max(8, limit // 4),
    }

    for hwnd in hwnds:
        try:
            root = uia.ElementFromHandle(hwnd)
            if root is None:
                continue
            arr = root.FindAllBuildCache(uia_mod.TreeScope_Descendants, interactive_cond, cr)
            if arr is None:
                continue
            for i in range(arr.Length):
                el = arr.GetElement(i)
                try:
                    if el.CachedIsOffscreen:
                        continue
                    name = (el.CachedName or "").strip() or (el.CachedHelpText or "").strip()
                    if not name or len(name) > 60:
                        continue
                    center = _rect_center(el.CachedBoundingRectangle, sw, sh)
                    if center is None:
                        continue
                    cx, cy, rect = center
                    key = (name.lower(), cx // 20, cy // 20)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)

                    if cy < int(sh * 0.13):
                        region = "top"
                    elif cx < int(sw * 0.22):
                        region = "left"
                    elif cx > int(sw * 0.78):
                        region = "right"
                    else:
                        region = "center"

                    if len(buckets[region]) < bucket_caps[region]:
                        buckets[region].append(
                            {
                                "name": name,
                                "control_type": int(el.CachedControlType or 0),
                                "region": region,
                                "x": cx,
                                "y": cy,
                                "rect": rect,
                            }
                        )
                except Exception:
                    continue
        except Exception:
            continue

    # Interleave center, top, right, left so the returned list covers the whole window
    results: list[dict[str, Any]] = []
    order = ("center", "top", "right", "left")
    max_len = max((len(buckets[r]) for r in order), default=0)
    for idx in range(max_len):
        for r in order:
            if idx < len(buckets[r]):
                results.append(buckets[r][idx])
                if len(results) >= limit:
                    return results
    return results


async def list_visible_ui_elements(desktop: DesktopController, limit: int = 40) -> list[dict[str, Any]]:
    """Returns up to `limit` real visible UIA elements on the active screen for accurate multi-item annotation."""
    sw, sh = desktop.get_screen_size()
    if desktop.headless:
        return []
    active_title = desktop.get_active_window_title()
    if desktop.is_window_excluded(active_title):
        return []
    return await asyncio.to_thread(_list_visible_elements_sync, sw, sh, limit)
