"""Generalized Windows multi-monitor, Z-order window manager, CF_HDROP clipboard & Win32 SendInput helpers.

100% Linux-CI / headless safe: all Win32 `ctypes.WinDLL` and `ctypes.wintypes` calls are
strictly guarded behind `sys.platform == "win32"`, while pure coordinate math, window matching,
local file resolution, and OLE drag choreography planning work identically on every platform.
"""

from __future__ import annotations

import ctypes
import math
import os
import re
import struct
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Win32 Constants (plain ints — safe to define on all platforms)
# ---------------------------------------------------------------------------
SM_CXDRAG = 68
SM_CYDRAG = 69
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MONITORINFOF_PRIMARY = 0x00000001
MONITOR_DEFAULTTONEAREST = 0x00000002
MDT_EFFECTIVE_DPI = 0

GW_HWNDNEXT = 2
GA_ROOT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
SW_RESTORE = 9

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

CF_HDROP = 15
GHND = 0x0042  # GMEM_MOVEABLE (0x0002) | GMEM_ZEROINIT (0x0040)
DROPEFFECT_COPY = 1

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_KEYUP = 0x0002
VK_MENU = 0x12

_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

_IGNORED_WINDOW_TITLES = {
    "program manager",
    "windows input experience",
    "msctfime ui",
    "default ime",
}

_IGNORED_WINDOW_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "DV2ControlHost",
    "MsgrIMEWindowClass",
    "SysShadow",
    "IME",
    "MSCTFIME UI",
}

# Common generic application name -> executable stem aliases (zero site/filename hardcoding).
_APP_PROCESS_ALIASES: dict[str, set[str]] = {
    "chrome": {"chrome"},
    "google chrome": {"chrome"},
    "edge": {"msedge"},
    "microsoft edge": {"msedge"},
    "firefox": {"firefox"},
    "brave": {"brave"},
    "explorer": {"explorer"},
    "file explorer": {"explorer"},
    "windows explorer": {"explorer"},
    "vscode": {"code"},
    "vs code": {"code"},
    "visual studio code": {"code"},
    "terminal": {"windowsterminal", "wt", "powershell", "pwsh", "cmd"},
    "windows terminal": {"windowsterminal", "wt"},
    "powershell": {"powershell", "pwsh", "windowsterminal"},
    "command prompt": {"cmd", "windowsterminal"},
    "notepad": {"notepad"},
    "calculator": {"calculatorapp", "calc", "applicationframehost"},
    "discord": {"discord"},
    "slack": {"slack"},
    "teams": {"ms-teams", "teams"},
    "word": {"winword"},
    "microsoft word": {"winword"},
    "excel": {"excel"},
    "microsoft excel": {"excel"},
    "powerpoint": {"powerpnt"},
    "outlook": {"olk", "outlook"},
    "spotify": {"spotify"},
    "paint": {"mspaint"},
    "task manager": {"taskmgr"},
}

# Generalized file type keyword -> canonical file extensions.
_FILE_TYPE_GROUPS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "zip": {".zip"},
    "archive": {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"},
    "compressed": {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"},
    "zipped": {".zip", ".7z", ".rar"},
    "rar": {".rar"},
    "7z": {".7z"},
    "png": {".png"},
    "jpg": {".jpg", ".jpeg"},
    "jpeg": {".jpg", ".jpeg"},
    "webp": {".webp"},
    "gif": {".gif"},
    "svg": {".svg"},
    "bmp": {".bmp"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico", ".tiff", ".heic"},
    "photo": {".png", ".jpg", ".jpeg", ".webp", ".heic"},
    "picture": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"},
    "doc": {".doc", ".docx"},
    "docx": {".docx"},
    "word": {".docx", ".doc", ".rtf", ".odt"},
    "document": {".pdf", ".docx", ".doc", ".rtf", ".odt", ".txt"},
    "xls": {".xls", ".xlsx"},
    "xlsx": {".xlsx"},
    "excel": {".xlsx", ".xls", ".csv", ".ods"},
    "spreadsheet": {".xlsx", ".xls", ".csv", ".ods"},
    "csv": {".csv"},
    "ppt": {".ppt", ".pptx"},
    "pptx": {".pptx"},
    "powerpoint": {".pptx", ".ppt", ".odp"},
    "presentation": {".pptx", ".ppt", ".odp", ".pdf"},
    "mp4": {".mp4"},
    "mov": {".mov"},
    "mkv": {".mkv"},
    "webm": {".webm"},
    "video": {".mp4", ".mov", ".mkv", ".avi", ".webm", ".wmv"},
    "mp3": {".mp3"},
    "wav": {".wav"},
    "audio": {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac"},
    "txt": {".txt"},
    "text": {".txt", ".md", ".log"},
    "md": {".md"},
    "markdown": {".md"},
    "json": {".json"},
    "xml": {".xml"},
    "yaml": {".yaml", ".yml"},
    "yml": {".yaml", ".yml"},
    "py": {".py"},
    "python": {".py"},
    "js": {".js"},
    "ts": {".ts"},
    "html": {".html", ".htm"},
    "css": {".css"},
    "exe": {".exe"},
    "msi": {".msi"},
}

_FILE_QUALIFIER_NOISE = {
    "file",
    "files",
    "the",
    "a",
    "an",
    "my",
    "in",
    "from",
    "downloads",
    "desktop",
    "documents",
    "folder",
}

_SKIP_SEARCH_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "$recycle.bin",
}

_dpi_initialized = False
_win32_apis_cache: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Public Dataclasses
# ---------------------------------------------------------------------------
@dataclass
class MonitorInfo:
    """Physical geometry & DPI metadata for a single display monitor."""

    index: int
    is_primary: bool
    x: int
    y: int
    width: int
    height: int
    scale_factor: float = 1.0
    name: str = ""

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < (self.x + self.width) and self.y <= py < (self.y + self.height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "is_primary": self.is_primary,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "scale_factor": self.scale_factor,
            "name": self.name,
        }


@dataclass
class VirtualDesktopBounds:
    """Unified bounding box across all attached displays (supports negative coordinates)."""

    x: int
    y: int
    width: int
    height: int
    monitors: list[MonitorInfo] = field(default_factory=list)

    def monitor_for_point(self, px: int, py: int) -> MonitorInfo | None:
        if not self.monitors:
            return None
        for mon in self.monitors:
            if mon.contains(px, py):
                return mon
        # Nearest monitor by clamped Euclidean distance to rect
        best: MonitorInfo | None = None
        best_dist = float("inf")
        for mon in self.monitors:
            cx = max(mon.x, min(px, mon.x + max(1, mon.width) - 1))
            cy = max(mon.y, min(py, mon.y + max(1, mon.height) - 1))
            dist = math.hypot(px - cx, py - cy)
            if dist < best_dist:
                best_dist = dist
                best = mon
        return best

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "monitors": [m.to_dict() for m in self.monitors],
        }


@dataclass
class WindowInfo:
    """Metadata and Z-order position for a visible top-level OS window."""

    hwnd: int
    title: str
    process_name: str
    x: int
    y: int
    width: int
    height: int
    monitor_index: int
    is_minimized: bool
    is_foreground: bool
    z_order: int

    @property
    def rect(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "process_name": self.process_name,
            "process": self.process_name,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "rect": self.rect,
            "monitor_index": self.monitor_index,
            "is_minimized": self.is_minimized,
            "is_foreground": self.is_foreground,
            "z_order": self.z_order,
        }


# ---------------------------------------------------------------------------
# Pure Cross-Platform Helpers (Testable on Linux & Windows)
# ---------------------------------------------------------------------------
def virtual_desktop_to_sendinput_abs(
    x: int,
    y: int,
    bounds: VirtualDesktopBounds,
) -> tuple[int, int]:
    """Maps global virtual-desktop pixel coordinates `(x, y)` (including negative coords)
    into Win32 `SendInput` `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` `0..65535` space.

    Uses `+0.5` pixel-center offset so Win32's integer truncation lands on the exact target pixel.
    """
    w = max(1, int(bounds.width))
    h = max(1, int(bounds.height))
    rx = max(0, min(w - 1, int(x) - int(bounds.x)))
    ry = max(0, min(h - 1, int(y) - int(bounds.y)))
    dx = max(0, min(65535, int(((rx + 0.5) * 65536.0) / w)))
    dy = max(0, min(65535, int(((ry + 0.5) * 65536.0) / h)))
    return dx, dy


def build_ole_drag_plan(
    from_x: int,
    from_y: int,
    to_x: int,
    to_y: int,
    *,
    cx_drag: int = 4,
    cy_drag: int = 4,
    steps: int = 24,
    fast: bool = False,
) -> list[dict[str, Any]]:
    """Builds the deterministic Windows drag choreography.

    - `fast=False` (default): Full 5-phase Windows OLE cross-window/cross-monitor drag-and-drop
      (`SM_CXDRAG` nudge + 140ms OLE pause + 24-step travel + 320ms Chromium dropzone dwell).
    - `fast=True`: Low-latency (~170ms) same-window interactive canvas/board/UI drag with zero OLE dwell.
    """
    fx, fy = int(from_x), int(from_y)
    tx, ty = int(to_x), int(to_y)
    dx_total = tx - fx
    dy_total = ty - fy

    if fast:
        fast_steps = max(6, min(12, int(steps) if steps < 14 else 8))
        plan_fast: list[dict[str, Any]] = [
            {"phase": "move_source", "x": fx, "y": fy, "delay_ms": 18},
            {"phase": "left_down", "x": fx, "y": fy, "delay_ms": 28},
        ]
        for i in range(1, fast_steps + 1):
            t = i / float(fast_steps)
            plan_fast.append(
                {
                    "phase": "drag_move",
                    "x": int(round(fx + dx_total * t)),
                    "y": int(round(fy + dy_total * t)),
                    "delay_ms": 12,
                }
            )
        plan_fast.append({"phase": "hover_dwell", "x": tx, "y": ty, "delay_ms": 24})
        plan_fast.append({"phase": "left_up", "x": tx, "y": ty, "delay_ms": 22})
        return plan_fast

    n_steps = max(4, int(steps))
    nudge_dist = max(8, int(cx_drag) * 2, int(cy_drag) * 2)

    dist = math.hypot(dx_total, dy_total)
    if dist >= 1.0:
        ux = dx_total / dist
        uy = dy_total / dist
        eff_nudge = min(float(nudge_dist), dist) if dist >= nudge_dist else float(nudge_dist)
    else:
        ux, uy = 1.0, 0.0
        eff_nudge = float(nudge_dist)

    n1x = int(round(fx + ux * (eff_nudge * 0.5)))
    n1y = int(round(fy + uy * (eff_nudge * 0.5)))
    n2x = int(round(fx + ux * eff_nudge))
    n2y = int(round(fy + uy * eff_nudge))

    plan: list[dict[str, Any]] = [
        {"phase": "move_source", "x": fx, "y": fy, "delay_ms": 40},
        {"phase": "left_down", "x": fx, "y": fy, "delay_ms": 90},
        {"phase": "drag_nudge", "x": n1x, "y": n1y, "delay_ms": 30},
        {"phase": "drag_nudge", "x": n2x, "y": n2y, "delay_ms": 140},
    ]

    step_delay_ms = max(10, int(round(420.0 / n_steps)))
    for i in range(1, n_steps + 1):
        t = i / float(n_steps)
        # Mild ease-in-out for natural pointer velocity across monitors
        smooth_t = t * t * (3.0 - 2.0 * t)
        ix = int(round(n2x + (tx - n2x) * smooth_t))
        iy = int(round(n2y + (ty - n2y) * smooth_t))
        plan.append({"phase": "drag_move", "x": ix, "y": iy, "delay_ms": step_delay_ms})

    # Hover dwell (~320ms) with subtle 2px wiggle halfway for HTML5 dragenter/dragover
    plan.append({"phase": "hover_dwell", "x": tx, "y": ty, "delay_ms": 140})
    plan.append({"phase": "hover_wiggle", "x": tx + 2, "y": ty, "delay_ms": 90})
    plan.append({"phase": "hover_dwell", "x": tx, "y": ty, "delay_ms": 90})
    plan.append({"phase": "left_up", "x": tx, "y": ty, "delay_ms": 120})
    return plan


def _tokenize_identifier(text: str) -> list[str]:
    return [tok for tok in re.split(r"[\s._\-:/\\|—–()\[\]]+", (text or "").lower()) if tok]


def _score_window_match(query: str, win: WindowInfo) -> float:
    q = (query or "").strip().lower()
    if not q:
        return 0.0

    title_low = (win.title or "").strip().lower()
    proc_low = (win.process_name or "").strip().lower()
    proc_stem = proc_low[:-4] if proc_low.endswith(".exe") else proc_low

    score = 0.0
    if title_low == q:
        score = 1.0
    elif proc_stem and (q == proc_stem or q == proc_low):
        score = 0.90
    elif q in _APP_PROCESS_ALIASES and proc_stem in _APP_PROCESS_ALIASES[q]:
        score = 0.88
    elif title_low and q in title_low:
        # Prefer tighter title coverage and whole-word match
        boundary = bool(re.search(rf"(?:^|[\s\-—–|:/]){re.escape(q)}(?:$|[\s\-—–|:/])", title_low))
        coverage = len(q) / max(len(title_low), 1)
        score = 0.78 + (0.08 if boundary else 0.0) + min(0.10, coverage * 0.12)
    elif proc_stem and q in proc_stem:
        score = 0.76
    else:
        q_tokens = _tokenize_identifier(q)
        if not q_tokens:
            return 0.0
        alias_stems: set[str] = set()
        for tok in q_tokens:
            alias_stems.update(_APP_PROCESS_ALIASES.get(tok, set()))
        if proc_stem and proc_stem in alias_stems:
            score = max(score, 0.82)

        hay_tokens = set(_tokenize_identifier(title_low))
        if proc_stem:
            hay_tokens.add(proc_stem)
            hay_tokens.update(_tokenize_identifier(proc_stem))
        if hay_tokens:
            matched = sum(1 for t in q_tokens if t in hay_tokens or any(h.startswith(t) for h in hay_tokens if len(t) >= 3))
            recall = matched / len(q_tokens)
            if recall > 0:
                score = max(score, 0.35 + recall * 0.45)

    if score <= 0.0:
        return 0.0

    # Gentle tie-breakers favoring visible, active, frontmost windows
    if not win.is_minimized:
        score += 0.03
    if win.is_foreground:
        score += 0.015
    score -= min(20, max(0, win.z_order)) * 0.0015
    return score


def find_window(
    query: str,
    *,
    include_minimized: bool = True,
    windows: list[WindowInfo] | None = None,
) -> WindowInfo | None:
    """Finds the best-matching open window by smart title + process-name scoring."""
    q = (query or "").strip()
    if not q:
        return None
    candidates = windows if windows is not None else list_open_windows(include_minimized=include_minimized)
    if not include_minimized:
        candidates = [w for w in candidates if not w.is_minimized]
    best_win: WindowInfo | None = None
    best_score = 0.0
    for win in candidates:
        s = _score_window_match(q, win)
        if s > best_score:
            best_score = s
            best_win = win
    return best_win if best_score >= 0.45 else None


def _parse_file_query(raw_query: str) -> tuple[str, str, set[str], bool]:
    """Parses a file query into `(raw_name, clean_stem, requested_exts, has_explicit_ext_or_type)`.

    Examples:
      - `"report.pdf"` -> `("report.pdf", "report", {".pdf"}, True)`
      - `"report PDF file"` -> `("report PDF file", "report", {".pdf"}, True)`
      - `"report"` -> `("report", "report", set(), False)`
    """
    cleaned = raw_query.strip().strip('"').strip("'")
    base_name = Path(cleaned).name if ("/" in cleaned or "\\" in cleaned) else cleaned
    low_name = base_name.lower().strip()

    # Check for an explicit `.ext` suffix (1..8 alphanumeric chars)
    m_ext = re.search(r"(\.[a-z0-9]{1,8})$", low_name)
    if m_ext:
        ext = m_ext.group(1)
        stem = low_name[: -len(ext)].strip()
        # Handle compound extensions like .tar.gz gracefully
        if stem.endswith(".tar") and ext in (".gz", ".bz2", ".xz"):
            ext = ".tar" + ext
            stem = stem[:-4].strip()
        return base_name, stem, {ext}, True

    # Otherwise check trailing/standalone type qualifiers like "report pdf" or "budget excel file"
    words = [w for w in re.split(r"\s+", low_name) if w]
    req_exts: set[str] = set()
    kept_words: list[str] = []
    # Scan from the right so qualifiers like "pdf file" are peeled cleanly without corrupting stem words
    trailing = True
    for w in reversed(words):
        w_clean = w.strip(".,;:()[]{}")
        if trailing and w_clean in _FILE_QUALIFIER_NOISE:
            continue
        if trailing and w_clean in _FILE_TYPE_GROUPS:
            req_exts.update(_FILE_TYPE_GROUPS[w_clean])
            continue
        trailing = False
        kept_words.append(w)

    kept_words.reverse()
    stem = " ".join(kept_words).strip() or low_name
    return base_name, stem, req_exts, bool(req_exts)


def _default_file_search_dirs() -> list[Path]:
    home = Path.home()
    raw_dirs = [
        home / "Downloads",
        home / "OneDrive" / "Downloads",
        home / "Desktop",
        home / "OneDrive" / "Desktop",
        home / "Documents",
        home / "OneDrive" / "Documents",
        home / "Pictures",
        home / "OneDrive" / "Pictures",
        home / "Videos",
    ]
    seen: set[str] = set()
    existing: list[Path] = []
    for d in raw_dirs:
        try:
            if d.exists() and d.is_dir():
                key = str(d.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    existing.append(d)
        except OSError:
            continue
    return existing


def _score_file_candidate(
    cand: Path,
    raw_name: str,
    req_stem: str,
    req_exts: set[str],
    has_explicit_type: bool,
    dir_priority: int,
    depth: int,
) -> float:
    cand_name = cand.name.lower()
    cand_ext = cand.suffix.lower()
    cand_stem = cand.stem.lower()
    if cand_name.endswith(".tar.gz"):
        cand_ext = ".tar.gz"
        cand_stem = cand_name[:-7]

    # Strict extension guard: when user explicitly requested an extension/type, reject wrong types!
    if has_explicit_type and req_exts and cand_ext not in req_exts:
        return -100.0

    # Exact filename match (e.g. "report.pdf" == "report.pdf")
    if cand_name == raw_name.lower():
        return 120.0 - dir_priority * 0.5 - depth * 1.5

    req_norm = re.sub(r"[^a-z0-9]+", "", req_stem.lower())
    cand_norm = re.sub(r"[^a-z0-9]+", "", cand_stem)
    req_tokens = _tokenize_identifier(req_stem)
    cand_tokens = _tokenize_identifier(cand_stem)

    if not req_tokens and not req_norm:
        return -100.0

    score = 0.0
    if cand_stem == req_stem.lower():
        score = 92.0
    elif req_norm and cand_norm == req_norm:
        score = 86.0
    else:
        req_set = set(req_tokens)
        cand_set = set(cand_tokens)
        matched = len(req_set & cand_set)
        missing = len(req_set - cand_set)
        extra = len(cand_set - req_set)

        if req_tokens and matched == len(req_set):
            # All query tokens matched, but heavily penalize extra suffix tokens
            # (so "report-2025-archive-cropped" loses decisively to "report").
            score = 72.0 - min(42.0, extra * 12.0)
        elif req_norm and req_norm in cand_norm:
            extra_chars = max(0, len(cand_norm) - len(req_norm))
            score = 62.0 - min(38.0, extra * 11.0 + extra_chars * 0.4)
        elif req_tokens and matched > 0:
            recall = matched / len(req_set)
            score = (recall * 58.0) - (missing * 16.0) - min(35.0, extra * 10.0)
        else:
            return -100.0

    if has_explicit_type and req_exts and cand_ext in req_exts:
        score += 22.0

    # Gentle tie-breakers for directory priority & depth
    score -= dir_priority * 0.5
    score -= depth * 1.5
    return score


def resolve_local_file(
    file_name_or_path: str,
    *,
    search_dirs: list[str] | None = None,
) -> Path | None:
    """Resolves an exact path OR searches user directories prioritizing exact stem + extension.

    Never confuses similarly prefixed files with extra suffix tokens or mismatched extensions
    (e.g., `"report.pdf"` will never resolve to `"report-final-backup.zip"`).
    """
    raw = (file_name_or_path or "").strip().strip('"').strip("'")
    if not raw:
        return None

    direct = Path(raw).expanduser()
    try:
        if direct.exists() and direct.is_file():
            return direct.resolve()
    except OSError:
        pass

    if search_dirs is not None:
        dirs = [Path(d).expanduser() for d in search_dirs if str(d).strip()]
        dirs = [d for d in dirs if d.exists() and d.is_dir()]
    else:
        dirs = _default_file_search_dirs()

    if not dirs:
        return None

    raw_name, req_stem, req_exts, has_explicit_type = _parse_file_query(raw)
    best_path: Path | None = None
    best_key: tuple[float, float] = (-1e9, -1e9)
    scanned = 0
    max_scan = 2500

    for dir_idx, root in enumerate(dirs):
        # Depth 0 (direct children) + Depth 1 (immediate subdirectories)
        queue: list[tuple[Path, int]] = [(root, 0)]
        while queue and scanned < max_scan:
            cur_dir, depth = queue.pop(0)
            try:
                entries = list(cur_dir.iterdir())
            except OSError:
                continue
            for entry in entries:
                if scanned >= max_scan:
                    break
                try:
                    if entry.is_dir():
                        if depth == 0 and entry.name.lower() not in _SKIP_SEARCH_DIRS and not entry.name.startswith("."):
                            queue.append((entry, 1))
                        continue
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                scanned += 1
                score = _score_file_candidate(
                    entry,
                    raw_name,
                    req_stem,
                    req_exts,
                    has_explicit_type,
                    dir_idx,
                    depth,
                )
                if score < 45.0:
                    continue
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    mtime = 0.0
                cand_key = (round(score, 4), mtime)
                if cand_key > best_key:
                    best_key = cand_key
                    best_path = entry

    return best_path.resolve() if best_path is not None else None


# ---------------------------------------------------------------------------
# Win32 API Layer (Strictly guarded by sys.platform == "win32")
# ---------------------------------------------------------------------------
def _get_win32_apis() -> dict[str, Any] | None:
    """Lazily loads & configures Win64-safe Win32 DLL prototypes (Windows only)."""
    global _win32_apis_cache
    if sys.platform != "win32":
        return None
    if _win32_apis_cache is not None:
        return _win32_apis_cache

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        dwmapi = None
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:
        shcore = None

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", wintypes.POINT),
            ("ptMaxPosition", wintypes.POINT),
            ("rcNormalPosition", wintypes.RECT),
        ]

    class DROPFILES(ctypes.Structure):
        _fields_ = [
            ("pFiles", wintypes.DWORD),
            ("pt", wintypes.POINT),
            ("fNC", wintypes.BOOL),
            ("fWide", wintypes.BOOL),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("_u",)
        _fields_ = [
            ("type", wintypes.DWORD),
            ("_u", INPUT_UNION),
        ]

    MonitorEnumProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.RECT),
        ctypes.c_ssize_t,
    )

    # Configure exact Win64-safe prototypes
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    user32.EnumDisplayMonitors.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        MonitorEnumProc,
        ctypes.c_ssize_t,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = ctypes.c_void_p

    user32.GetTopWindow.argtypes = [wintypes.HWND]
    user32.GetTopWindow.restype = wintypes.HWND

    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL

    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL

    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int

    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int

    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.GetWindowPlacement.restype = wintypes.BOOL

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND

    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND

    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL

    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL

    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL

    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    if hasattr(user32, "SetProcessDpiAwarenessContext"):
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = ctypes.c_void_p

    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = wintypes.BOOL

    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p

    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p

    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    if dwmapi is not None:
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    if shcore is not None:
        if hasattr(shcore, "SetProcessDpiAwareness"):
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if hasattr(shcore, "GetDpiForMonitor"):
            shcore.GetDpiForMonitor.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.UINT),
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long

    _win32_apis_cache = {
        "wintypes": wintypes,
        "user32": user32,
        "kernel32": kernel32,
        "dwmapi": dwmapi,
        "shcore": shcore,
        "MONITORINFOEXW": MONITORINFOEXW,
        "WINDOWPLACEMENT": WINDOWPLACEMENT,
        "DROPFILES": DROPFILES,
        "MOUSEINPUT": MOUSEINPUT,
        "KEYBDINPUT": KEYBDINPUT,
        "HARDWAREINPUT": HARDWAREINPUT,
        "INPUT": INPUT,
        "MonitorEnumProc": MonitorEnumProc,
    }
    return _win32_apis_cache


def ensure_dpi_awareness() -> bool:
    """Enables Per-Monitor V2 DPI awareness once on Windows so all APIs share physical pixels."""
    global _dpi_initialized
    if sys.platform != "win32":
        return False
    if _dpi_initialized:
        return True
    api = _get_win32_apis()
    if api is None:
        return False
    user32 = api["user32"]
    shcore = api["shcore"]
    try:
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            )
            _dpi_initialized = True
            return True
    except Exception:
        pass
    if shcore is not None and hasattr(shcore, "SetProcessDpiAwareness"):
        try:
            shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
            _dpi_initialized = True
            return True
        except Exception:
            pass
    _dpi_initialized = True
    return False


# ---------------------------------------------------------------------------
# Monitors & Virtual Desktop
# ---------------------------------------------------------------------------
def _list_monitors_with_handles() -> tuple[list[MonitorInfo], dict[int, int]]:
    """Returns `(monitors, {hmonitor_int: monitor_index})` with primary monitor at index 1."""
    hmon_map: dict[int, int] = {}
    if sys.platform == "win32":
        ensure_dpi_awareness()
        api = _get_win32_apis()
        if api is not None:
            wintypes = api["wintypes"]
            user32 = api["user32"]
            shcore = api["shcore"]
            MONITORINFOEXW = api["MONITORINFOEXW"]
            MonitorEnumProc = api["MonitorEnumProc"]

            raw_items: list[tuple[int, bool, int, int, int, int, float, str]] = []

            def _cb(hmon: int, _hdc: int, _lprect: Any, _lparam: int) -> bool:
                mi = MONITORINFOEXW()
                mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
                if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    return True
                rc = mi.rcMonitor
                w = int(rc.right - rc.left)
                h = int(rc.bottom - rc.top)
                if w <= 0 or h <= 0:
                    return True
                is_primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
                scale = 1.0
                if shcore is not None and hasattr(shcore, "GetDpiForMonitor"):
                    try:
                        dpi_x = wintypes.UINT(96)
                        dpi_y = wintypes.UINT(96)
                        if shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                            if dpi_x.value > 0:
                                scale = round(dpi_x.value / 96.0, 4)
                    except Exception:
                        pass
                raw_items.append(
                    (
                        int(hmon or 0),
                        is_primary,
                        int(rc.left),
                        int(rc.top),
                        w,
                        h,
                        scale,
                        str(mi.szDevice or "").strip(),
                    )
                )
                return True

            try:
                cb = MonitorEnumProc(_cb)
                user32.EnumDisplayMonitors(None, None, cb, 0)
            except Exception:
                raw_items = []

            if raw_items:
                # Primary monitor is always index 1; secondary monitors follow deterministically by (x, y)
                raw_items.sort(key=lambda item: (0 if item[1] else 1, item[2], item[3]))
                monitors: list[MonitorInfo] = []
                for idx, (hmon_val, is_pri, mx, my, mw, mh, scale, dev_name) in enumerate(raw_items, start=1):
                    monitors.append(
                        MonitorInfo(
                            index=idx,
                            is_primary=is_pri,
                            x=mx,
                            y=my,
                            width=mw,
                            height=mh,
                            scale_factor=scale,
                            name=dev_name or f"Display {idx}",
                        )
                    )
                    if hmon_val:
                        hmon_map[hmon_val] = idx
                return monitors, hmon_map

    # Cross-platform / fallback via mss
    try:
        import mss  # type: ignore

        sct_factory = getattr(mss, "MSS", mss.mss)
        with sct_factory() as sct:
            raw_mons = list(sct.monitors[1:])
            if raw_mons:
                parsed: list[tuple[bool, int, int, int, int, str]] = []
                for i, m in enumerate(raw_mons):
                    mx = int(m.get("left", 0))
                    my = int(m.get("top", 0))
                    mw = int(m.get("width", 1920))
                    mh = int(m.get("height", 1080))
                    is_pri = bool(m.get("is_primary", (mx == 0 and my == 0) or i == 0))
                    name = str(m.get("name") or f"Display {i + 1}")
                    parsed.append((is_pri, mx, my, mw, mh, name))
                parsed.sort(key=lambda item: (0 if item[0] else 1, item[1], item[2]))
                monitors = [
                    MonitorInfo(
                        index=idx,
                        is_primary=is_pri,
                        x=mx,
                        y=my,
                        width=mw,
                        height=mh,
                        scale_factor=1.0,
                        name=name,
                    )
                    for idx, (is_pri, mx, my, mw, mh, name) in enumerate(parsed, start=1)
                ]
                return monitors, hmon_map
    except Exception:
        pass

    return [
        MonitorInfo(
            index=1,
            is_primary=True,
            x=0,
            y=0,
            width=1920,
            height=1080,
            scale_factor=1.0,
            name="Primary",
        )
    ], hmon_map


def list_monitors() -> list[MonitorInfo]:
    """Lists all attached display monitors with physical coordinates and DPI scale factors."""
    monitors, _ = _list_monitors_with_handles()
    return monitors


def get_virtual_desktop_bounds() -> VirtualDesktopBounds:
    """Returns the unified virtual desktop bounds spanning all monitors (supports negative origins)."""
    monitors = list_monitors()
    if sys.platform == "win32":
        ensure_dpi_awareness()
        api = _get_win32_apis()
        if api is not None:
            user32 = api["user32"]
            try:
                vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
                vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
                vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
                vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
                if vw > 0 and vh > 0:
                    return VirtualDesktopBounds(x=vx, y=vy, width=vw, height=vh, monitors=monitors)
            except Exception:
                pass

    if monitors:
        min_x = min(m.x for m in monitors)
        min_y = min(m.y for m in monitors)
        max_x = max(m.x + m.width for m in monitors)
        max_y = max(m.y + m.height for m in monitors)
        return VirtualDesktopBounds(
            x=min_x,
            y=min_y,
            width=max(1, max_x - min_x),
            height=max(1, max_y - min_y),
            monitors=monitors,
        )
    return VirtualDesktopBounds(x=0, y=0, width=1920, height=1080, monitors=[])


# ---------------------------------------------------------------------------
# Window Enumeration, Query & Focus
# ---------------------------------------------------------------------------
def _read_process_name_win32(api: dict[str, Any], hwnd: int) -> str:
    wintypes = api["wintypes"]
    user32 = api["user32"]
    kernel32 = api["kernel32"]
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return ""
    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def _read_window_rect_win32(api: dict[str, Any], hwnd: int, is_minimized: bool) -> tuple[int, int, int, int]:
    wintypes = api["wintypes"]
    user32 = api["user32"]
    dwmapi = api["dwmapi"]
    WINDOWPLACEMENT = api["WINDOWPLACEMENT"]

    if is_minimized:
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            rc = wp.rcNormalPosition
            w = int(rc.right - rc.left)
            h = int(rc.bottom - rc.top)
            if w > 0 and h > 0:
                return int(rc.left), int(rc.top), w, h
        return 0, 0, 0, 0

    rect = wintypes.RECT()
    got = False
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0 and (rect.right - rect.left) > 0 and (rect.bottom - rect.top) > 0:
                got = True
        except Exception:
            pass
    if not got:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return 0, 0, 0, 0
    return (
        int(rect.left),
        int(rect.top),
        max(0, int(rect.right - rect.left)),
        max(0, int(rect.bottom - rect.top)),
    )


def _is_window_cloaked_win32(api: dict[str, Any], hwnd: int) -> bool:
    dwmapi = api["dwmapi"]
    if dwmapi is None:
        return False
    wintypes = api["wintypes"]
    cloaked = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _read_window_title_win32(api: dict[str, Any], hwnd: int) -> str:
    user32 = api["user32"]
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 2)
    user32.GetWindowTextW(hwnd, buf, length + 2)
    return buf.value.strip()


def _resolve_monitor_index_for_hwnd(
    api: dict[str, Any],
    hwnd: int,
    x: int,
    y: int,
    width: int,
    height: int,
    monitors: list[MonitorInfo],
    hmon_map: dict[int, int],
) -> int:
    user32 = api["user32"]
    try:
        hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if hmon and int(hmon) in hmon_map:
            return hmon_map[int(hmon)]
    except Exception:
        pass
    if monitors:
        vd = VirtualDesktopBounds(x=0, y=0, width=1, height=1, monitors=monitors)
        mon = vd.monitor_for_point(x + width // 2, y + height // 2)
        if mon is not None:
            return mon.index
    return 1


def get_foreground_window_hwnd() -> int:
    """Returns the current foreground HWND on Windows (0 on non-Windows)."""
    if sys.platform != "win32":
        return 0
    api = _get_win32_apis()
    if api is None:
        return 0
    try:
        return int(api["user32"].GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_foreground_window_title() -> str:
    """Returns the current foreground window title on Windows (empty string otherwise)."""
    if sys.platform != "win32":
        return ""
    api = _get_win32_apis()
    if api is None:
        return ""
    try:
        hwnd = api["user32"].GetForegroundWindow()
        return _read_window_title_win32(api, hwnd) if hwnd else ""
    except Exception:
        return ""


def get_window_info(hwnd: int) -> WindowInfo | None:
    """Fetches live `WindowInfo` metadata for a specific HWND on Windows."""
    if sys.platform != "win32" or not hwnd:
        return None
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return None
    user32 = api["user32"]
    if not user32.IsWindow(hwnd):
        return None
    monitors, hmon_map = _list_monitors_with_handles()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    title = _read_window_title_win32(api, hwnd)
    is_minimized = bool(user32.IsIconic(hwnd))
    x, y, w, h = _read_window_rect_win32(api, hwnd, is_minimized)
    proc_name = _read_process_name_win32(api, hwnd)
    mon_idx = _resolve_monitor_index_for_hwnd(api, hwnd, x, y, w, h, monitors, hmon_map)
    return WindowInfo(
        hwnd=int(hwnd),
        title=title,
        process_name=proc_name,
        x=x,
        y=y,
        width=w,
        height=h,
        monitor_index=mon_idx,
        is_minimized=is_minimized,
        is_foreground=(int(hwnd) == fg_hwnd),
        z_order=0 if int(hwnd) == fg_hwnd else 1,
    )


def list_open_windows(include_minimized: bool = True) -> list[WindowInfo]:
    """Enumerates all visible, non-cloaked top-level application windows in strict Z-order (front-to-back).

    Filters out cloaked UWP shells, other Virtual Desktops, empty/tiny tool windows,
    Windows desktop shells, and Strata's own overlay window.
    """
    if sys.platform != "win32":
        return []
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return []

    user32 = api["user32"]
    monitors, hmon_map = _list_monitors_with_handles()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)

    results: list[WindowInfo] = []
    visited: set[int] = set()
    class_buf = ctypes.create_unicode_buffer(256)

    hwnd = user32.GetTopWindow(None)
    steps = 0
    while hwnd and steps < 2500:
        steps += 1
        hwnd_int = int(hwnd)
        if hwnd_int in visited:
            break
        visited.add(hwnd_int)

        next_hwnd = user32.GetWindow(hwnd, GW_HWNDNEXT)
        try:
            if not user32.IsWindowVisible(hwnd):
                hwnd = next_hwnd
                continue
            if _is_window_cloaked_win32(api, hwnd):
                hwnd = next_hwnd
                continue

            title = _read_window_title_win32(api, hwnd)
            if not title:
                hwnd = next_hwnd
                continue
            title_low = title.lower()
            if "strata desktop overlay" in title_low or title_low in _IGNORED_WINDOW_TITLES:
                hwnd = next_hwnd
                continue

            user32.GetClassNameW(hwnd, class_buf, 256)
            cls_name = class_buf.value
            if cls_name in _IGNORED_WINDOW_CLASSES:
                hwnd = next_hwnd
                continue

            ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
            if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                hwnd = next_hwnd
                continue

            is_minimized = bool(user32.IsIconic(hwnd))
            if is_minimized and not include_minimized:
                hwnd = next_hwnd
                continue

            x, y, w, h = _read_window_rect_win32(api, hwnd, is_minimized)
            if not is_minimized and (w < 40 or h < 40):
                hwnd = next_hwnd
                continue

            proc_name = _read_process_name_win32(api, hwnd)
            mon_idx = _resolve_monitor_index_for_hwnd(api, hwnd, x, y, w, h, monitors, hmon_map)

            results.append(
                WindowInfo(
                    hwnd=hwnd_int,
                    title=title,
                    process_name=proc_name,
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    monitor_index=mon_idx,
                    is_minimized=is_minimized,
                    is_foreground=(hwnd_int == fg_hwnd),
                    z_order=len(results),
                )
            )
        except Exception:
            pass
        hwnd = next_hwnd

    return results


def _send_alt_tap_win32(api: dict[str, Any]) -> None:
    """Sends a synthetic VK_MENU tap via SendInput to satisfy Windows foreground lock heuristics."""
    user32 = api["user32"]
    INPUT = api["INPUT"]
    inp_arr = (INPUT * 2)()
    inp_arr[0].type = INPUT_KEYBOARD
    inp_arr[0].ki.wVk = VK_MENU
    inp_arr[0].ki.dwFlags = 0
    inp_arr[1].type = INPUT_KEYBOARD
    inp_arr[1].ki.wVk = VK_MENU
    inp_arr[1].ki.dwFlags = KEYEVENTF_KEYUP
    user32.SendInput(2, inp_arr, ctypes.sizeof(INPUT))


def focus_window(target: int | str) -> dict[str, Any]:
    """Restores (if minimized) and reliably brings a window to the foreground by HWND or query."""
    if sys.platform != "win32":
        return {
            "ok": False,
            "hwnd": 0,
            "title": "",
            "process_name": "",
            "monitor_index": 1,
            "was_minimized": False,
            "rect": None,
            "message": "Window focusing is only supported on Windows.",
        }

    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return {
            "ok": False,
            "hwnd": 0,
            "title": "",
            "process_name": "",
            "monitor_index": 1,
            "was_minimized": False,
            "rect": None,
            "message": "Win32 APIs unavailable.",
        }

    user32 = api["user32"]
    kernel32 = api["kernel32"]

    win: WindowInfo | None = None
    hwnd = 0
    if isinstance(target, int) and not isinstance(target, bool):
        hwnd = int(target)
        win = get_window_info(hwnd)
        if win is None:
            return {
                "ok": False,
                "hwnd": hwnd,
                "title": "",
                "process_name": "",
                "monitor_index": 1,
                "was_minimized": False,
                "rect": None,
                "message": f"Window handle {hwnd} is no longer valid.",
            }
    else:
        query = str(target or "").strip()
        all_windows = list_open_windows(include_minimized=True)
        win = find_window(query, include_minimized=True, windows=all_windows)
        if win is None:
            sample = [w.title for w in all_windows[:8]]
            return {
                "ok": False,
                "hwnd": 0,
                "title": "",
                "process_name": "",
                "monitor_index": 1,
                "was_minimized": False,
                "rect": None,
                "available_windows": sample,
                "message": f"No open window matching '{query}' was found.",
            }
        hwnd = win.hwnd

    was_minimized = bool(user32.IsIconic(hwnd))
    if was_minimized:
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.05)

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    activated = fg_hwnd == hwnd

    if not activated:
        my_tid = int(kernel32.GetCurrentThreadId())
        fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
        target_tid = int(user32.GetWindowThreadProcessId(hwnd, None))
        attached_fg = False
        attached_target = False
        try:
            if fg_tid and fg_tid != my_tid:
                attached_fg = bool(user32.AttachThreadInput(my_tid, fg_tid, True))
            if target_tid and target_tid != my_tid and target_tid != fg_tid:
                attached_target = bool(user32.AttachThreadInput(my_tid, target_tid, True))
            user32.BringWindowToTop(hwnd)
            activated = bool(user32.SetForegroundWindow(hwnd))
            if not activated:
                _send_alt_tap_win32(api)
                user32.BringWindowToTop(hwnd)
                activated = bool(user32.SetForegroundWindow(hwnd))
        finally:
            if attached_target:
                user32.AttachThreadInput(my_tid, target_tid, False)
            if attached_fg:
                user32.AttachThreadInput(my_tid, fg_tid, False)

    time.sleep(0.03)
    refreshed = get_window_info(hwnd) or win
    is_now_fg = int(user32.GetForegroundWindow() or 0) == hwnd
    ok = bool(activated or is_now_fg)
    action_verb = "Restored and focused" if was_minimized else "Focused"
    return {
        "ok": ok,
        "hwnd": refreshed.hwnd,
        "title": refreshed.title,
        "process_name": refreshed.process_name,
        "monitor_index": refreshed.monitor_index,
        "was_minimized": was_minimized,
        "rect": refreshed.rect,
        "message": (
            f"{action_verb} '{refreshed.title}' (Monitor {refreshed.monitor_index})."
            if ok
            else f"Attempted to focus '{refreshed.title}', but Windows kept another foreground window."
        ),
    }


# ---------------------------------------------------------------------------
# Clipboard File Copy (CF_HDROP + Preferred DropEffect = COPY)
# ---------------------------------------------------------------------------
def _set_clipboard_files_win32(abs_paths: list[str]) -> tuple[bool, str]:
    """Places local file path(s) onto the Windows clipboard as CF_HDROP + Preferred DropEffect."""
    if sys.platform != "win32":
        return False, "CF_HDROP clipboard copy requires Windows."
    api = _get_win32_apis()
    if api is None:
        return False, "Win32 APIs unavailable."

    user32 = api["user32"]
    kernel32 = api["kernel32"]
    DROPFILES = api["DROPFILES"]

    df = DROPFILES()
    df.pFiles = ctypes.sizeof(DROPFILES)  # 20 bytes
    df.pt.x = 0
    df.pt.y = 0
    df.fNC = 0
    df.fWide = 1

    files_blob = ("\0".join(abs_paths) + "\0\0").encode("utf-16-le")
    payload = bytes(df) + files_blob

    opened = False
    for _ in range(6):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.04)

    if not opened:
        err = ctypes.get_last_error()
        return False, f"Could not open Windows clipboard (Win32 error {err})."

    try:
        if not user32.EmptyClipboard():
            err = ctypes.get_last_error()
            return False, f"EmptyClipboard failed (Win32 error {err})."

        h_drop = kernel32.GlobalAlloc(GHND, len(payload))
        if not h_drop:
            return False, "GlobalAlloc failed for CF_HDROP payload."

        ptr = kernel32.GlobalLock(h_drop)
        if not ptr:
            kernel32.GlobalFree(h_drop)
            return False, "GlobalLock failed for CF_HDROP payload."
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(h_drop)

        res = user32.SetClipboardData(CF_HDROP, h_drop)
        if not res:
            err = ctypes.get_last_error()
            # Ownership remains with caller on failure -> must free.
            kernel32.GlobalFree(h_drop)
            return False, f"SetClipboardData(CF_HDROP) failed (Win32 error {err})."
        # On success, the OS owns h_drop — NEVER call GlobalFree(h_drop)!

        # Also publish Preferred DropEffect = DROPEFFECT_COPY (1) so apps copy rather than cut.
        fmt_effect = user32.RegisterClipboardFormatW("Preferred DropEffect")
        if fmt_effect:
            effect_bytes = struct.pack("<I", DROPEFFECT_COPY)
            h_eff = kernel32.GlobalAlloc(GHND, len(effect_bytes))
            if h_eff:
                eptr = kernel32.GlobalLock(h_eff)
                if eptr:
                    try:
                        ctypes.memmove(eptr, effect_bytes, len(effect_bytes))
                    finally:
                        kernel32.GlobalUnlock(h_eff)
                    if not user32.SetClipboardData(fmt_effect, h_eff):
                        kernel32.GlobalFree(h_eff)
                else:
                    kernel32.GlobalFree(h_eff)

        return True, f"Copied '{os.path.basename(abs_paths[0])}' to Windows clipboard (CF_HDROP)."
    finally:
        user32.CloseClipboard()


def copy_file_to_clipboard(
    file_name_or_path: str,
    *,
    search_dirs: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Resolves a local file (prioritizing exact stem + requested extension) and places it onto
    the Windows clipboard as `CF_HDROP` (`DROPFILES`) so `Ctrl+V` pastes the actual file into
    any chat, email, or web application.

    When `dry_run=True` (used in headless/test mode), resolves and validates the file without
    modifying the OS clipboard.
    """
    resolved = resolve_local_file(file_name_or_path, search_dirs=search_dirs)
    if resolved is None:
        return {
            "ok": False,
            "resolved": False,
            "copied": False,
            "simulated": bool(dry_run),
            "path": "",
            "file_name": "",
            "size_bytes": 0,
            "message": f"Could not find a matching local file for '{file_name_or_path}'.",
        }

    abs_path = str(resolved)
    try:
        size_bytes = int(resolved.stat().st_size)
    except OSError:
        size_bytes = 0

    if dry_run:
        return {
            "ok": True,
            "resolved": True,
            "copied": False,
            "simulated": True,
            "path": abs_path,
            "file_name": resolved.name,
            "size_bytes": size_bytes,
            "message": f"Resolved '{resolved.name}' at {abs_path} [dry-run/headless clipboard].",
        }

    if sys.platform != "win32":
        return {
            "ok": False,
            "resolved": True,
            "copied": False,
            "simulated": False,
            "path": abs_path,
            "file_name": resolved.name,
            "size_bytes": size_bytes,
            "message": f"Resolved '{resolved.name}' at {abs_path}, but CF_HDROP clipboard copy requires Windows.",
        }

    ok, msg = _set_clipboard_files_win32([abs_path])
    return {
        "ok": ok,
        "resolved": True,
        "copied": ok,
        "simulated": False,
        "path": abs_path,
        "file_name": resolved.name,
        "size_bytes": size_bytes,
        "message": msg,
    }


# ---------------------------------------------------------------------------
# Virtual-Desktop-Safe Win32 SendInput Mouse & OLE Drag Execution
# ---------------------------------------------------------------------------
def get_cursor_pos() -> tuple[int, int]:
    """Returns current physical cursor `(x, y)` in virtual desktop coordinates."""
    if sys.platform != "win32":
        return 0, 0
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return 0, 0
    pt = api["wintypes"].POINT()
    if api["user32"].GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def set_cursor_pos(x: int, y: int) -> bool:
    """Restores or sets the physical cursor position in virtual desktop coordinates."""
    if sys.platform != "win32":
        return False
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return False
    return bool(api["user32"].SetCursorPos(int(x), int(y)))


def get_root_window_at_point(x: int, y: int) -> int:
    """Returns the top-level root HWND (`GA_ROOT`) beneath virtual-desktop point `(x, y)`."""
    if sys.platform != "win32":
        return 0
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return 0
    pt = api["wintypes"].POINT(int(x), int(y))
    hwnd = api["user32"].WindowFromPoint(pt)
    if not hwnd:
        return 0
    root = api["user32"].GetAncestor(hwnd, GA_ROOT)
    return int(root or hwnd)


def get_drag_thresholds() -> tuple[int, int]:
    """Returns Windows `(SM_CXDRAG, SM_CYDRAG)` pixel thresholds for OLE drag initiation."""
    if sys.platform != "win32":
        return 4, 4
    api = _get_win32_apis()
    if api is None:
        return 4, 4
    try:
        cx = max(2, int(api["user32"].GetSystemMetrics(SM_CXDRAG)))
        cy = max(2, int(api["user32"].GetSystemMetrics(SM_CYDRAG)))
        return cx, cy
    except Exception:
        return 4, 4


def send_mouse_input(
    x: int,
    y: int,
    flags: int = 0,
    *,
    bounds: VirtualDesktopBounds | None = None,
    mouse_data: int = 0,
) -> bool:
    """Dispatches a single virtual-desktop-safe Win32 `SendInput` mouse event.

    Always sets `MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`
    so coordinates on Monitor 1, Monitor 2, and negative-origin displays map identically.
    """
    if sys.platform != "win32":
        return False
    ensure_dpi_awareness()
    api = _get_win32_apis()
    if api is None:
        return False

    vd = bounds if bounds is not None else get_virtual_desktop_bounds()
    dx, dy = virtual_desktop_to_sendinput_abs(x, y, vd)

    INPUT = api["INPUT"]
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = dx
    inp.mi.dy = dy
    inp.mi.mouseData = int(mouse_data)
    inp.mi.dwFlags = int(flags) | MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    inp.mi.time = 0
    inp.mi.dwExtraInfo = 0
    sent = api["user32"].SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    return sent == 1


def send_mouse_click(
    x: int,
    y: int,
    *,
    button: str = "left",
    clicks: int = 1,
    bounds: VirtualDesktopBounds | None = None,
) -> bool:
    """Executes a virtual-desktop-safe click/double-click/right-click via Win32 `SendInput`."""
    if sys.platform != "win32":
        return False
    vd = bounds if bounds is not None else get_virtual_desktop_bounds()
    if button == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    if not send_mouse_input(x, y, 0, bounds=vd):
        return False
    time.sleep(0.015)

    for i in range(max(1, int(clicks))):
        if not send_mouse_input(x, y, down_flag, bounds=vd):
            return False
        time.sleep(0.02)
        if not send_mouse_input(x, y, up_flag, bounds=vd):
            return False
        if i + 1 < clicks:
            time.sleep(0.04)
    time.sleep(0.015)
    return True


def execute_ole_drag(
    from_x: int,
    from_y: int,
    to_x: int,
    to_y: int,
    *,
    bounds: VirtualDesktopBounds | None = None,
    should_abort: Callable[[], bool] | None = None,
    fast: bool = False,
) -> dict[str, Any]:
    """Executes Windows virtual-desktop drag-and-drop (full 5-step OLE or fast same-window canvas drag).

    Safely activates an unfocused source window without deselecting items, exceeds `SM_CXDRAG`
    when `fast=False` to engage Explorer's OLE `DoDragDrop()` loop, smoothly glides across monitor
    boundaries, and guarantees `LEFTUP` on abort so the mouse button never sticks.
    """
    if sys.platform != "win32":
        return {"ok": False, "aborted": False, "steps_executed": 0, "message": "OLE drag requires Windows."}

    ensure_dpi_awareness()
    vd = bounds if bounds is not None else get_virtual_desktop_bounds()

    # Step 1: Activate unfocused source window under (from_x, from_y) cleanly via SetForegroundWindow
    src_root = get_root_window_at_point(from_x, from_y)
    fg_hwnd = get_foreground_window_hwnd()
    if src_root and src_root != fg_hwnd:
        src_info = get_window_info(src_root)
        src_title = (src_info.title if src_info else "").lower()
        if "strata desktop overlay" not in src_title:
            focus_window(src_root)
            time.sleep(0.05 if fast else 0.10)

    cx_drag, cy_drag = get_drag_thresholds()
    plan = build_ole_drag_plan(from_x, from_y, to_x, to_y, cx_drag=cx_drag, cy_drag=cy_drag, fast=fast)

    button_held = False
    steps_executed = 0
    aborted = False
    last_x, last_y = int(from_x), int(from_y)

    try:
        for step in plan:
            if should_abort is not None and should_abort():
                aborted = True
                break
            phase = step["phase"]
            sx, sy = int(step["x"]), int(step["y"])
            delay_s = max(0.0, float(step.get("delay_ms", 0)) / 1000.0)
            last_x, last_y = sx, sy

            if phase == "left_down":
                send_mouse_input(sx, sy, MOUSEEVENTF_LEFTDOWN, bounds=vd)
                button_held = True
            elif phase == "left_up":
                send_mouse_input(sx, sy, MOUSEEVENTF_LEFTUP, bounds=vd)
                button_held = False
            else:
                send_mouse_input(sx, sy, 0, bounds=vd)

            steps_executed += 1
            if delay_s > 0:
                time.sleep(delay_s)
    finally:
        if button_held:
            send_mouse_input(last_x, last_y, MOUSEEVENTF_LEFTUP, bounds=vd)

    return {
        "ok": not aborted,
        "aborted": aborted,
        "steps_executed": steps_executed,
        "message": (
            f"Aborted OLE drag safely after {steps_executed} steps."
            if aborted
            else f"Completed OLE cross-window drag ({from_x},{from_y}) -> ({to_x},{to_y})."
        ),
    }


def send_mouse_stroke(
    plan: list[tuple[str, int, int]],
    *,
    bounds: VirtualDesktopBounds | None = None,
    spacing_ms: int = 8,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Executes a pure stroke plan (`down`/`move`/`up` events) via Win32 `SendInput`.

    Coordinates are global virtual-desktop pixels; `send_mouse_input` normalizes them with
    `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`. Guarantees `LEFTUP` in `finally` so
    the mouse button never sticks when aborted by a physical pause or hard stop.

    Returns `{ok, events_sent, aborted, reason}`. `reason` is `unsupported-platform`,
    `empty-plan`, `send-input-failed`, or `aborted` (empty on success).
    """
    if sys.platform != "win32":
        return {"ok": False, "events_sent": 0, "aborted": False, "reason": "unsupported-platform"}
    if not plan:
        return {"ok": False, "events_sent": 0, "aborted": False, "reason": "empty-plan"}

    ensure_dpi_awareness()
    vd = bounds if bounds is not None else get_virtual_desktop_bounds()
    delay_s = max(0.002, min(0.04, float(spacing_ms) / 1000.0))
    events_sent = 0
    aborted = False
    button_held = False
    last_x, last_y = int(plan[0][1]), int(plan[0][2])

    try:
        for phase, x, y in plan:
            if should_abort is not None and should_abort():
                aborted = True
                break
            sx, sy = int(x), int(y)
            last_x, last_y = sx, sy
            if phase == "down":
                ok = send_mouse_input(sx, sy, MOUSEEVENTF_LEFTDOWN, bounds=vd)
                button_held = bool(ok)
            elif phase == "up":
                ok = send_mouse_input(sx, sy, MOUSEEVENTF_LEFTUP, bounds=vd)
                button_held = False
            else:
                ok = send_mouse_input(sx, sy, 0, bounds=vd)
            if not ok:
                return {
                    "ok": False,
                    "events_sent": events_sent,
                    "aborted": aborted,
                    "reason": "send-input-failed",
                }
            events_sent += 1
            if delay_s > 0:
                time.sleep(delay_s)
    finally:
        if button_held:
            send_mouse_input(last_x, last_y, MOUSEEVENTF_LEFTUP, bounds=vd)

    return {
        "ok": not aborted,
        "events_sent": events_sent,
        "aborted": aborted,
        "reason": "aborted" if aborted else "",
    }
