"""High-Speed Native Windows IUIAutomation (`FindAllBuildCache`) Grounding Engine.

Uses `UIAutomationCore.dll` directly via `comtypes` with `IUIAutomationCacheRequest` and
`FindAllBuildCache(TreeScope_Descendants, interactive_condition, cache_request)`:
- Fetches `Name`, `AutomationId`, `ClassName`, `ControlType`, `HelpText`, `ItemType`,
  `ItemStatus`, `Value`, `BoundingRectangle`, and `IsOffscreen` for every interactive
  element in a window in ONE cross-process C++ COM call (~15-60ms warm).
- Searches across ALL visible non-minimized, non-overlay top-level windows across ALL
  monitors (supporting negative secondary-monitor virtual desktop coordinates!), plus
  Taskbar (`Shell_TrayWnd` / `Shell_SecondaryTrayWnd`) and Desktop icons (`SysListView32`),
  with exact file-name + file-type disambiguation and draggable Explorer filename hitboxes.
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
from typing import Any, Callable

import httpx
from PIL import Image, ImageDraw, ImageFont

from strata.desktop.controller import DesktopController
from strata.desktop.windows import (
    MonitorInfo,
    VirtualDesktopBounds,
    WindowInfo,
    find_window as win_find_window,
    get_virtual_desktop_bounds,
    list_open_windows,
)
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

# UIA Property IDs (verified against Windows UIAutomationCore.dll)
_UIA_BOUNDING_RECTANGLE = 30001
_UIA_CONTROL_TYPE = 30003
_UIA_NAME = 30005
_UIA_AUTOMATION_ID = 30011
_UIA_CLASS_NAME = 30012
_UIA_HELP_TEXT = 30013
_UIA_ITEM_TYPE = 30021
_UIA_IS_OFFSCREEN = 30022
_UIA_ITEM_STATUS = 30026
_UIA_VALUE_VALUE = 30045

# File Explorer Details-view metadata column AutomationIds (not standalone click targets)
_EXPLORER_METADATA_AUTO_IDS = {
    "System.ItemTypeText",
    "System.DateModified",
    "System.Size",
    "System.DateCreated",
    "System.ItemDate",
    "System.ItemFolderPathDisplay",
}

# Generalized extension -> canonical file-type family map (zero app/filename hardcoding)
_EXT_TO_FAMILY: dict[str, str] = {
    "pdf": "pdf",
    "zip": "archive",
    "rar": "archive",
    "7z": "archive",
    "tar": "archive",
    "gz": "archive",
    "tgz": "archive",
    "bz2": "archive",
    "xz": "archive",
    "cab": "archive",
    "png": "image",
    "jpg": "image",
    "jpeg": "image",
    "gif": "image",
    "webp": "image",
    "bmp": "image",
    "svg": "image",
    "ico": "image",
    "tif": "image",
    "tiff": "image",
    "heic": "image",
    "avif": "image",
    "doc": "word",
    "docx": "word",
    "rtf": "word",
    "odt": "word",
    "xls": "excel",
    "xlsx": "excel",
    "xlsm": "excel",
    "ods": "excel",
    "csv": "csv",
    "tsv": "csv",
    "ppt": "powerpoint",
    "pptx": "powerpoint",
    "odp": "powerpoint",
    "key": "powerpoint",
    "mp4": "video",
    "mkv": "video",
    "mov": "video",
    "avi": "video",
    "webm": "video",
    "wmv": "video",
    "flv": "video",
    "m4v": "video",
    "mp3": "audio",
    "wav": "audio",
    "flac": "audio",
    "aac": "audio",
    "ogg": "audio",
    "m4a": "audio",
    "wma": "audio",
    "txt": "text",
    "md": "text",
    "markdown": "text",
    "log": "text",
    "ini": "text",
    "cfg": "text",
    "json": "json",
    "jsonl": "json",
    "yaml": "json",
    "yml": "json",
    "xml": "json",
    "toml": "json",
    "py": "code",
    "js": "code",
    "ts": "code",
    "tsx": "code",
    "jsx": "code",
    "html": "code",
    "htm": "code",
    "css": "code",
    "java": "code",
    "cpp": "code",
    "rs": "code",
    "go": "code",
    "sh": "code",
    "ps1": "code",
    "bat": "code",
    "sql": "code",
    "exe": "executable",
    "msi": "executable",
}

# Standalone query qualifier words -> canonical file-type family
_WORD_TO_FAMILY: dict[str, str] = {
    **{ext: fam for ext, fam in _EXT_TO_FAMILY.items() if len(ext) >= 2},
    "zipped": "archive",
    "archive": "archive",
    "compressed": "archive",
    "folder": "folder",
    "directory": "folder",
    "dir": "folder",
    "image": "image",
    "photo": "image",
    "picture": "image",
    "img": "image",
    "screenshot": "image",
    "word": "word",
    "excel": "excel",
    "spreadsheet": "excel",
    "workbook": "excel",
    "powerpoint": "powerpoint",
    "presentation": "powerpoint",
    "slides": "powerpoint",
    "deck": "powerpoint",
    "video": "video",
    "movie": "video",
    "clip": "video",
    "audio": "audio",
    "sound": "audio",
    "text": "text",
    "python": "code",
    "javascript": "code",
    "typescript": "code",
    "script": "code",
    "installer": "executable",
    "executable": "executable",
}

# Priority-ordered metadata rules: archive BEFORE folder ("Compressed (zipped) Folder"),
# csv BEFORE excel ("Microsoft Excel Comma Separated Values File").
_TYPE_METADATA_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("archive", ("compressed", "zipped", "zip file", "zip archive", ".zip", "winrar", "rar file", "7-zip", "7z file", "archive", "tar ", "gzip")),
    ("pdf", ("pdf", "portable document", "acrobat document")),
    ("csv", ("comma separated", "csv", "tab separated", "tsv")),
    ("excel", ("excel", "xlsx", "xls ", "worksheet", "spreadsheet", "workbook", "opendocument spreadsheet")),
    ("word", ("microsoft word", "word document", "docx", "doc file", "rich text", "opendocument text", "wordpad")),
    ("powerpoint", ("powerpoint", "pptx", "ppt ", "presentation", "opendocument presentation")),
    ("image", ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "tiff", "heic", "avif", "image", "picture", "photo", "bitmap")),
    ("video", ("mp4", "mkv", "mov", "avi", "webm", "wmv", "video", "movie", "media clip")),
    ("audio", ("mp3", "wav", "flac", "aac", "ogg", "m4a", "audio", "sound")),
    ("json", ("json", "yaml", "yml", "xml", "toml")),
    ("code", ("python", "javascript", "typescript", "html document", "cascading style", "source file", "powershell", "batch file", "sql file", "shell script")),
    ("text", ("text document", "plain text", "txt file", "markdown", "log file")),
    ("folder", ("file folder", "folder", "directory")),
    ("executable", ("windows installer", "application", "executable")),
)

# Specific-extension synonyms within multi-extension families (for .png vs .jpg, .py vs .js, etc.)
_SPECIFIC_EXT_ALIASES: dict[str, tuple[str, ...]] = {
    "jpg": ("jpg", "jpeg"),
    "jpeg": ("jpg", "jpeg"),
    "tif": ("tif", "tiff"),
    "tiff": ("tif", "tiff"),
    "htm": ("htm", "html"),
    "html": ("htm", "html"),
    "yml": ("yml", "yaml"),
    "yaml": ("yml", "yaml"),
    "md": ("md", "markdown"),
    "markdown": ("md", "markdown"),
    "py": ("py", "python"),
    "js": ("js", "javascript"),
    "ts": ("ts", "typescript"),
    "doc": ("doc", "docx", "word"),
    "docx": ("doc", "docx", "word"),
    "xls": ("xls", "xlsx", "excel"),
    "xlsx": ("xls", "xlsx", "excel"),
    "ppt": ("ppt", "pptx", "powerpoint"),
    "pptx": ("ppt", "pptx", "powerpoint"),
}

_FILE_WRAPPER_WORDS = {"file", "document", "doc", "called", "named", "drag", "select", "choose", "pick"}

_WINDOW_HINT_ALIASES: dict[str, tuple[str, ...]] = {
    "explorer": ("explorer", "file explorer", "windows explorer"),
    "file explorer": ("explorer", "file explorer", "windows explorer"),
    "chrome": ("chrome", "google chrome"),
    "google chrome": ("chrome", "google chrome"),
    "edge": ("msedge", "edge", "microsoft edge"),
    "microsoft edge": ("msedge", "edge", "microsoft edge"),
    "firefox": ("firefox", "mozilla firefox"),
    "brave": ("brave",),
    "vscode": ("code", "visual studio code", "vs code"),
    "vs code": ("code", "visual studio code", "vs code"),
    "terminal": ("windowsterminal", "wt", "powershell", "cmd", "terminal"),
    "notepad": ("notepad",),
}

_MAX_MULTI_WINDOW_SCAN = 10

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
    screen_origin_x: int = 0
    screen_origin_y: int = 0
    monitor_index: int = 1
    window_hwnd: int = 0
    window_title: str = ""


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
            _UIA_CLASS_NAME,
            _UIA_HELP_TEXT,
            _UIA_ITEM_TYPE,
            _UIA_IS_OFFSCREEN,
            _UIA_ITEM_STATUS,
            _UIA_VALUE_VALUE,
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


def _split_slug_tokens(text: str) -> list[str]:
    """Splits filenames, slugs, and UI labels on whitespace/dots/hyphens/underscores."""
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t]


def _split_candidate_ext(cand_low: str) -> tuple[str, str, str]:
    """Splits a candidate name into `(stem, ext, family)` if it ends with a known file extension."""
    clean = cand_low.strip()
    if "." in clean:
        stem, maybe_ext = clean.rsplit(".", 1)
        if stem and maybe_ext in _EXT_TO_FAMILY:
            return stem.strip(), maybe_ext, _EXT_TO_FAMILY[maybe_ext]
    return clean, "", ""


def _parse_file_query(raw_query: str) -> tuple[str, str, str, str]:
    """Extracts `(raw_phrase, stem, req_ext, req_family)` from a user target query.

    100% generalized across all file extensions and type qualifiers:
    - 'quarterly-report.pdf' -> stem='quarterly-report', req_ext='pdf', req_family='pdf'
    - 'report pdf file' -> stem='report', req_ext='pdf', req_family='pdf'
    - 'archive-2026 zip folder' -> stem='archive-2026', req_ext='zip', req_family='archive'
    - 'Extract PDF Pages' -> stays non-file UI query (req_ext='', req_family='')
    """
    raw_low = (raw_query or "").strip().lower()
    if not raw_low:
        return "", "", "", ""

    phrase, _tokens, _scope = _clean_query(raw_low)
    base_phrase = phrase or raw_low

    # 1. Explicit `.ext` attached to a filename token (highest-confidence file signal)
    ext_match = None
    for m in re.finditer(r"(?P<stem>[^\s/\\:\"<>|?*]+)\.(?P<ext>[a-z0-9]{1,8})(?=$|[\s,;)\"'])", raw_low):
        ext_cand = m.group("ext").lower()
        if ext_cand in _EXT_TO_FAMILY:
            ext_match = (m.group("stem").strip(), ext_cand, _EXT_TO_FAMILY[ext_cand])
            break
    if ext_match is not None:
        stem_part, req_ext, req_family = ext_match
        # Remove surrounding wrapper words if user wrote e.g. "file quarterly-report.pdf"
        stem_clean = stem_part.strip(" '\"`()[]")
        return base_phrase, stem_clean, req_ext, req_family

    # 2. Leading or trailing standalone file-type qualifier word (only if non-qualifier stem remains)
    words = [w for w in re.findall(r"[a-z0-9._-]+", base_phrase) if w]
    if len(words) < 2:
        return base_phrase, "", "", ""

    trimmed = list(words)
    # Strip trailing generic wrapper ("file", "document") while tracking qualifier words
    while len(trimmed) > 1 and trimmed[-1] in ("file", "document"):
        trimmed.pop()
    while len(trimmed) > 1 and trimmed[0] in _FILE_WRAPPER_WORDS:
        trimmed.pop(0)

    req_ext = ""
    req_family = ""
    # Check trailing qualifier(s) (handles "... zip folder", "... pdf", "... png", "... folder")
    if len(trimmed) >= 2 and trimmed[-1] in _WORD_TO_FAMILY:
        last_w = trimmed[-1]
        if last_w in ("folder", "directory", "dir") and len(trimmed) >= 3 and trimmed[-2] in ("zip", "zipped", "compressed", "archive"):
            req_ext = "zip" if trimmed[-2] in ("zip", "zipped") else ""
            req_family = "archive"
            trimmed = trimmed[:-2]
        else:
            req_family = _WORD_TO_FAMILY[last_w]
            req_ext = last_w if last_w in _EXT_TO_FAMILY else ""
            trimmed = trimmed[:-1]
    # Check leading qualifier (handles "pdf quarterly-report", "folder downloads")
    elif len(trimmed) >= 2 and trimmed[0] in _WORD_TO_FAMILY:
        first_w = trimmed[0]
        req_family = _WORD_TO_FAMILY[first_w]
        req_ext = first_w if first_w in _EXT_TO_FAMILY else ""
        trimmed = trimmed[1:]

    # Strip remaining wrapper words on the edge of the stem
    while len(trimmed) > 1 and trimmed[-1] in _FILE_WRAPPER_WORDS:
        trimmed.pop()
    while len(trimmed) > 1 and trimmed[0] in _FILE_WRAPPER_WORDS:
        trimmed.pop(0)

    if req_family and trimmed:
        return base_phrase, " ".join(trimmed).strip(), req_ext, req_family
    return base_phrase, "", "", ""


def _detect_family_in_text(meta_low: str) -> str:
    """Classifies OS file-type metadata strings (e.g. 'PDF File', 'Compressed (zipped) Folder')."""
    if not meta_low:
        return ""
    for family, patterns in _TYPE_METADATA_RULES:
        for pat in patterns:
            if len(pat) <= 3:
                if re.search(rf"\b{re.escape(pat.strip())}\b", meta_low):
                    return family
            elif pat in meta_low:
                return family
    return ""


def _detect_candidate_file_type(
    cand_ext: str,
    item_type: str = "",
    item_status: str = "",
    help_text: str = "",
) -> tuple[str, str]:
    """Detects `(family, combined_meta_low)` from authoritative UIA file metadata + extension."""
    it_low = (item_type or "").strip().lower()
    st_low = (item_status or "").strip().lower()
    ht_low = (help_text or "").strip().lower()
    combined_meta = " ".join(p for p in (it_low, cand_ext, st_low, ht_low) if p)

    # 1. Explicit UIA ItemType (authoritative OS file type — even catches `foo.pdf.zip` with hidden `.zip`)
    fam = _detect_family_in_text(it_low)
    if fam:
        return fam, combined_meta
    # 2. Explicit visible extension on candidate name
    if cand_ext and cand_ext in _EXT_TO_FAMILY:
        return _EXT_TO_FAMILY[cand_ext], combined_meta
    # 3. ItemStatus and HelpText tooltips (e.g. "Type: Microsoft Edge PDF Document")
    fam = _detect_family_in_text(f"{st_low} {ht_low}".strip())
    if fam:
        return fam, combined_meta
    return "", combined_meta


def _specific_ext_conflicts(req_ext: str, req_family: str, cand_ext: str, meta_low: str) -> bool:
    """Checks for explicit same-family extension conflict (e.g. asked `.png`, candidate is `.jpg`)."""
    if not req_ext or req_family not in ("image", "video", "audio", "code", "text", "json", "archive"):
        return False
    req_aliases = _SPECIFIC_EXT_ALIASES.get(req_ext, (req_ext,))
    # If candidate matches requested extension (or synonym), no conflict
    if cand_ext and cand_ext in req_aliases:
        return False
    if any(re.search(rf"\b{re.escape(a)}\b", meta_low) for a in req_aliases):
        return False
    # Check if candidate explicitly declares a DIFFERENT extension within the same family
    if cand_ext and _EXT_TO_FAMILY.get(cand_ext) == req_family and cand_ext not in req_aliases:
        return True
    for other_ext, other_fam in _EXT_TO_FAMILY.items():
        if other_fam != req_family or other_ext in req_aliases or len(other_ext) < 2:
            continue
        if re.search(rf"\b{re.escape(other_ext)}\b", meta_low):
            return True
    return False


def _score_single_label(
    cand_raw: str,
    raw_phrase: str,
    raw_tokens: list[str],
    stem: str,
    req_ext: str,
    req_family: str,
    item_type: str,
    item_status: str,
    help_text: str,
    control_type: int,
    is_text_node: bool,
) -> float:
    """Scores one candidate label against parsed query + file-type metadata (0.0 .. 1.0)."""
    cand = (cand_raw or "").strip().lower()
    if not cand or not raw_phrase:
        return 0.0

    cand_stem, cand_ext, _cand_ext_fam = _split_candidate_ext(cand)
    has_file_qualifier = bool(req_family or req_ext)
    cand_family, meta_low = _detect_candidate_file_type(cand_ext, item_type, item_status, help_text)

    def _eval_target(target_phrase: str, target_tokens: list[str], *, hidden_ext_stem_match: bool) -> float:
        if not target_phrase:
            return 0.0
        target_slug = _split_slug_tokens(target_phrase)
        cand_cmp = cand_stem if hidden_ext_stem_match else cand
        cand_slug = _split_slug_tokens(cand_cmp)

        if cand_cmp == target_phrase:
            # Exact stem match with hidden extension leaves room for +0.22 type boost (while still >= 0.78 alone)
            if hidden_ext_stem_match and has_file_qualifier and not (req_ext and cand_ext == req_ext):
                return 0.86
            return 1.0

        # Passive UIA Text nodes that are long sentences/logs/chat messages should not hijack UI queries
        if is_text_node and len(cand_cmp) > max(int(len(target_phrase) * 2.2), len(target_phrase) + 24):
            return 0.0

        base = 0.0
        if target_phrase in cand_cmp:
            ratio = len(target_phrase) / max(len(cand_cmp), 1)
            if is_text_node and ratio < 0.45:
                return 0.0
            base = 0.85 + 0.14 * ratio
        else:
            min_cover = max(4, int(len(target_phrase) * 0.6))
            if not is_text_node and len(cand_cmp) >= min_cover and re.search(rf"\b{re.escape(cand_cmp)}\b", target_phrase):
                base = 0.86
            elif not is_text_node and cand_cmp in target_phrase and len(cand_cmp) >= min_cover:
                base = 0.78
            else:
                # Token-level comparison using both raw tokens and slug tokens
                toks = target_slug or target_tokens
                if toks:
                    cand_tok_set = set(cand_slug) | set(re.findall(r"[a-z0-9.+_-]+", cand_cmp))
                    if is_text_node and len(cand_slug) > len(toks) + 3:
                        return 0.0
                    matched = sum(1 for t in toks if t in cand_tok_set or (len(t) >= 4 and t in cand_cmp))
                    if matched == len(toks):
                        base = 0.88 if not is_text_node else 0.84
                    elif matched > 0 and not is_text_node:
                        cov = matched / len(toks)
                        base = cov * 0.75 if cov >= 0.67 else 0.0

        if base <= 0.0:
            return 0.0

        # Penalize extra unmatched suffix/words (heavy for files/list items & hyphen/underscore slugs)
        target_slug_set = set(target_slug)
        extra_tokens = sum(1 for t in cand_slug if t not in target_slug_set)
        if extra_tokens > 0:
            is_file_like = bool(
                has_file_qualifier
                or item_type
                or cand_ext
                or control_type in (50007, 50029)
                or cand_cmp.startswith(target_phrase + "-")
                or cand_cmp.startswith(target_phrase + "_")
            )
            if is_file_like:
                base -= min(0.36, 0.12 * extra_tokens)
            else:
                base -= min(0.14, 0.04 * extra_tokens)

        return max(0.0, base)

    # Evaluate raw phrase match (handles regular UI controls like "New Tab" or "Save as PDF")
    score = _eval_target(raw_phrase, raw_tokens, hidden_ext_stem_match=False)

    # Also evaluate file-stem match against extension-less Explorer names (e.g. "quarterly-report.pdf" -> "quarterly-report")
    if has_file_qualifier and stem:
        stem_tokens = _split_slug_tokens(stem)
        stem_score = _eval_target(stem, stem_tokens, hidden_ext_stem_match=True)
        if stem_score > score:
            score = stem_score

    if score <= 0.0:
        return 0.0

    # Cross-check requested file type against candidate's item_type / help_text / item_status / extension
    if has_file_qualifier and cand_family:
        if cand_family == req_family:
            if _specific_ext_conflicts(req_ext, req_family, cand_ext, meta_low):
                score -= 0.25
            else:
                score += 0.22
        else:
            score -= 0.38

    return max(0.0, min(1.0, round(score, 4)))


def _score_name_match(
    query: str,
    name: str,
    help_text: str | list[str] = "",
    item_type: str = "",
    item_status: str = "",
    control_type: int = 0,
    *,
    is_text_node: bool = False,
) -> float:
    """Scores how well an accessibility element matches the requested target (0.0 .. 1.0).

    Supports both:
    - New signature: `_score_name_match(query, name, help_text="", item_type="", item_status="", control_type=0)`
    - Legacy signature: `_score_name_match(candidate_name, phrase, tokens, is_text_node=False)`
    """
    explicit_tokens: list[str] | None = None
    if isinstance(help_text, (list, tuple)):
        # Legacy call: (candidate_name, phrase, tokens, *, is_text_node=...)
        cand_name = query
        raw_query = name
        explicit_tokens = [str(t) for t in help_text]
        help_str = ""
    else:
        raw_query = query
        cand_name = name
        help_str = str(help_text or "")

    eff_is_text = bool(is_text_node or control_type == 50020)
    raw_phrase, stem, req_ext, req_family = _parse_file_query(raw_query)
    if not raw_phrase:
        return 0.0

    if explicit_tokens is not None:
        raw_tokens = explicit_tokens
    else:
        _, raw_tokens, _ = _clean_query(raw_query)

    best = 0.0
    if cand_name and cand_name.strip():
        best = _score_single_label(
            cand_name,
            raw_phrase,
            raw_tokens,
            stem,
            req_ext,
            req_family,
            item_type,
            item_status,
            help_str,
            control_type,
            eff_is_text,
        )

    # Also check HelpText for icon buttons whose accessible label lives only in HelpText
    if help_str.strip():
        h_score = (
            _score_single_label(
                help_str,
                raw_phrase,
                raw_tokens,
                stem,
                req_ext,
                req_family,
                item_type,
                item_status,
                help_str,
                control_type,
                eff_is_text,
            )
            * 0.94
        )
        if h_score > best:
            best = h_score

    return max(0.0, min(1.0, round(best, 4)))


def _extract_rect_ltrb(rect: Any) -> tuple[int, int, int, int] | None:
    """Extracts `(left, top, right, bottom)` from a Win32 RECT, UIA rect, or dict."""
    if rect is None:
        return None
    if isinstance(rect, dict):
        try:
            if all(k in rect for k in ("left", "top", "right", "bottom")):
                return int(rect["left"]), int(rect["top"]), int(rect["right"]), int(rect["bottom"])
            if all(k in rect for k in ("x", "y", "width", "height")):
                x0, y0 = int(rect["x"]), int(rect["y"])
                return x0, y0, x0 + int(rect["width"]), y0 + int(rect["height"])
        except Exception:
            return None
        return None
    try:
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None


def _rect_center(
    rect: Any,
    sw_or_bounds: int | Any = 1920,
    sh: int | None = None,
    vw_pos: int | None = None,
    vh_pos: int | None = None,
    *,
    vx: int | None = None,
    vy: int | None = None,
    vw: int | None = None,
    vh: int | None = None,
    monitor_width: int | None = None,
    monitor_height: int | None = None,
) -> tuple[int, int, dict[str, int]] | None:
    """Validates and computes element center + rect against full virtual desktop bounds.

    Accepts:
    - `_rect_center(rect, sw, sh)` (legacy primary-screen bounds `0..sw, 0..sh`)
    - `_rect_center(rect, virtual_bounds)` (`VirtualDesktopBounds` with negative origins!)
    - `_rect_center(rect, vx, vy, vw, vh)` (4 positional virtual-desktop bounds)
    - `_rect_center(rect, vx=..., vy=..., vw=..., vh=...)` (keyword virtual-desktop bounds)
    """
    ltrb = _extract_rect_ltrb(rect)
    if ltrb is None:
        return None
    left, top, right, bottom = ltrb
    w = right - left
    h = bottom - top

    vbounds_obj: Any = None
    if hasattr(sw_or_bounds, "width") and hasattr(sw_or_bounds, "height") and hasattr(sw_or_bounds, "x"):
        vbounds_obj = sw_or_bounds
        b_vx = int(vbounds_obj.x)
        b_vy = int(vbounds_obj.y)
        b_vw = max(1, int(vbounds_obj.width))
        b_vh = max(1, int(vbounds_obj.height))
    elif isinstance(sw_or_bounds, (tuple, list)) and len(sw_or_bounds) == 4:
        b_vx, b_vy, b_vw, b_vh = (
            int(sw_or_bounds[0]),
            int(sw_or_bounds[1]),
            max(1, int(sw_or_bounds[2])),
            max(1, int(sw_or_bounds[3])),
        )
    elif vw_pos is not None and vh_pos is not None and sh is not None:
        # 4-arg virtual bounds: _rect_center(rect, vx, vy, vw, vh)
        b_vx = int(sw_or_bounds)
        b_vy = int(sh)
        b_vw = max(1, int(vw_pos))
        b_vh = max(1, int(vh_pos))
    else:
        b_vx = 0
        b_vy = 0
        b_vw = max(1, int(sw_or_bounds)) if sw_or_bounds is not None else 1920
        b_vh = max(1, int(sh)) if sh is not None else 1080

    if vx is not None:
        b_vx = int(vx)
    if vy is not None:
        b_vy = int(vy)
    if vw is not None:
        b_vw = max(1, int(vw))
    if vh is not None:
        b_vh = max(1, int(vh))

    v_left = b_vx
    v_top = b_vy
    v_right = b_vx + b_vw
    v_bottom = b_vy + b_vh

    if w <= 2 or h <= 2 or right <= v_left or bottom <= v_top or left >= v_right or top >= v_bottom:
        return None

    # Oversized-container rejection uses the target monitor's dimensions (not full multi-monitor span)
    ref_w = monitor_width
    ref_h = monitor_height
    if (ref_w is None or ref_h is None) and vbounds_obj is not None and hasattr(vbounds_obj, "monitor_for_point"):
        mon = vbounds_obj.monitor_for_point((left + right) // 2, (top + bottom) // 2)
        if mon is not None:
            ref_w = ref_w or max(1, int(mon.width))
            ref_h = ref_h or max(1, int(mon.height))
    ref_w = max(1, int(ref_w or b_vw))
    ref_h = max(1, int(ref_h or b_vh))

    if (w > ref_w * 0.60 and h > ref_h * 0.45) or (w * h > ref_w * ref_h * 0.25):
        return None

    clamped_l = max(v_left, min(v_right - 1, left))
    clamped_t = max(v_top, min(v_bottom - 1, top))
    clamped_r = max(clamped_l + 2, min(v_right, right))
    clamped_b = max(clamped_t + 2, min(v_bottom, bottom))
    cx = max(v_left + 1, min(v_right - 1, (clamped_l + clamped_r) // 2))
    cy = max(v_top + 1, min(v_bottom - 1, (clamped_t + clamped_b) // 2))
    return cx, cy, {
        "x": clamped_l,
        "y": clamped_t,
        "width": clamped_r - clamped_l,
        "height": clamped_b - clamped_t,
    }


def _safe_cached_str(el: Any, attr: str) -> str:
    try:
        val = getattr(el, attr, None)
        return val.strip() if isinstance(val, str) else ""
    except Exception:
        return ""


def _safe_cached_value_str(el: Any) -> str:
    """Safely reads UIA_ValueValuePropertyId (30045) via GetCachedPropertyValue (no CachedValue attr)."""
    try:
        val = el.GetCachedPropertyValue(_UIA_VALUE_VALUE)
        return val.strip() if isinstance(val, str) else ""
    except Exception:
        return ""


def _match_window_hint_score(win: WindowInfo, hint: str) -> float:
    """Scores how well a visible window matches a caller-provided `window_hint` (0.0 .. 1.0)."""
    q = (hint or "").strip().lower()
    if not q:
        return 0.0
    title_low = (win.title or "").strip().lower()
    proc_low = (win.process_name or "").strip().lower()
    proc_stem = proc_low[:-4] if proc_low.endswith(".exe") else proc_low

    if q == title_low or q == proc_low or q == proc_stem:
        return 1.0
    if q in title_low:
        return 0.92
    for alias in _WINDOW_HINT_ALIASES.get(q, ()):
        if alias == proc_stem or alias in title_low or alias in proc_low:
            return 0.90
    if proc_stem and (q in proc_stem or proc_stem in q):
        return 0.84

    q_tokens = [t for t in _split_slug_tokens(q) if t not in ("window", "app", "application", "the")]
    if not q_tokens:
        return 0.0
    win_tokens = set(_split_slug_tokens(f"{title_low} {proc_stem}"))
    matched = sum(1 for t in q_tokens if t in win_tokens or (len(t) >= 3 and (t in title_low or t in proc_stem)))
    if matched == len(q_tokens):
        return 0.85
    if matched > 0 and (matched / len(q_tokens)) >= 0.6:
        return 0.72 * (matched / len(q_tokens))
    return 0.0


def _scan_hwnd_cached(
    hwnd: int,
    tree_scope: int,
    cond: Any,
    target_query: str,
    vbounds: VirtualDesktopBounds,
    bonus: float,
    uia: Any,
    cr: Any,
    best: tuple[float, int, int, str, dict[str, int], int, str] | None,
    *,
    window_title: str = "",
    spatial_visual: bool = False,
) -> tuple[float, int, int, str, dict[str, int], int, str] | None:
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

        # Pass 1: Extract cached properties once & index Explorer Details-view column sub-cells
        # (System.ItemTypeText for hidden-extension file types; System.ItemNameDisplay for exact draggable hitbox)
        items: list[dict[str, Any]] = []
        type_cells: list[tuple[int, int, str]] = []
        name_cells: list[tuple[int, int, tuple[int, int, int, int], str, int]] = []

        for i in range(count):
            el = arr.GetElement(i)
            try:
                if el.CachedIsOffscreen:
                    continue
                ctype = int(el.CachedControlType or 0)
                auto_id = _safe_cached_str(el, "CachedAutomationId")
                ltrb = _extract_rect_ltrb(el.CachedBoundingRectangle)
                if ltrb is None:
                    continue
                left, top, right, bottom = ltrb
                raw_cx = (left + right) // 2
                raw_cy = (top + bottom) // 2
                val_str = _safe_cached_value_str(el)

                if auto_id == "System.ItemTypeText":
                    if val_str:
                        type_cells.append((raw_cx, raw_cy, val_str))
                    continue
                if auto_id in _EXPLORER_METADATA_AUTO_IDS and ctype == 50004:
                    continue

                item_idx = len(items)
                if auto_id == "System.ItemNameDisplay":
                    name_cells.append((raw_cx, raw_cy, ltrb, val_str, item_idx))

                items.append(
                    {
                        "ctype": ctype,
                        "name": _safe_cached_str(el, "CachedName"),
                        "auto_id": auto_id,
                        "class_name": _safe_cached_str(el, "CachedClassName"),
                        "help_text": _safe_cached_str(el, "CachedHelpText"),
                        "item_type": _safe_cached_str(el, "CachedItemType"),
                        "item_status": _safe_cached_str(el, "CachedItemStatus"),
                        "val_str": val_str,
                        "ltrb": ltrb,
                    }
                )
            except Exception:
                continue

        # Track System.ItemNameDisplay sub-cells claimed by an enclosing ListItem/DataItem
        claimed_name_indices: set[int] = set()
        enriched_rows: dict[int, tuple[str, tuple[int, int, int, int] | None, str]] = {}

        if type_cells or name_cells:
            for idx, item in enumerate(items):
                if item["ctype"] not in (50007, 50029):
                    continue
                left, top, right, bottom = item["ltrb"]
                extra_types: list[str] = []
                for tcx, tcy, tval in type_cells:
                    if left <= tcx <= right and top <= tcy <= bottom:
                        extra_types.append(tval)
                name_rect: tuple[int, int, int, int] | None = None
                name_val = ""
                for ncx, ncy, nltrb, nval, nidx in name_cells:
                    if left <= ncx <= right and top <= ncy <= bottom:
                        name_rect = nltrb
                        name_val = nval
                        claimed_name_indices.add(nidx)
                        break
                if extra_types or name_rect is not None or name_val:
                    enriched_rows[idx] = (" ".join(extra_types), name_rect, name_val)

        # Pass 2: Score every candidate with enriched file-type metadata and draggable hitboxes
        _, _stem, req_ext, req_family = _parse_file_query(target_query)
        has_file_qualifier = bool(req_family or req_ext)

        for idx, item in enumerate(items):
            if idx in claimed_name_indices:
                continue
            ctype = item["ctype"]
            is_primary = ctype in _PRIMARY_INTERACTIVE_TYPES
            is_text_node = ctype == 50020
            if spatial_visual and not is_primary:
                continue

            name = item["name"]
            auto_id = item["auto_id"]
            class_name = item["class_name"]
            help_text = item["help_text"]
            item_type = item["item_type"]
            item_status = item["item_status"]
            val_str = item["val_str"]
            ltrb = item["ltrb"]
            hitbox_ltrb = ltrb

            if idx in enriched_rows:
                extra_type, name_rect, name_val = enriched_rows[idx]
                if extra_type:
                    item_type = f"{item_type} {extra_type}".strip() if item_type else extra_type
                if not name and name_val:
                    name = name_val
                row_w = ltrb[2] - ltrb[0]
                if row_w > 260:
                    if name_rect is not None:
                        hitbox_ltrb = name_rect
                    elif class_name == "UIItem":
                        fallback_r = min(ltrb[2], ltrb[0] + max(120, min(200, row_w // 3)))
                        hitbox_ltrb = (ltrb[0], ltrb[1], fallback_r, ltrb[3])
            elif ctype in (50007, 50029) and class_name == "UIItem":
                row_w = ltrb[2] - ltrb[0]
                if row_w > 260:
                    fallback_r = min(ltrb[2], ltrb[0] + max(120, min(200, row_w // 3)))
                    hitbox_ltrb = (ltrb[0], ltrb[1], fallback_r, ltrb[3])

            if not name and not auto_id and not help_text and not val_str:
                continue

            score = _score_name_match(
                target_query,
                name,
                help_text,
                item_type,
                item_status,
                ctype,
                is_text_node=is_text_node,
            )
            if val_str and val_str != name and not auto_id.startswith("System."):
                v_score = (
                    _score_name_match(
                        target_query,
                        val_str,
                        help_text,
                        item_type,
                        item_status,
                        ctype,
                        is_text_node=is_text_node,
                    )
                    * 0.94
                )
                if v_score > score:
                    score = v_score
            if auto_id and not auto_id.startswith("System."):
                id_score = (
                    _score_name_match(
                        target_query,
                        auto_id,
                        "",
                        item_type,
                        item_status,
                        ctype,
                        is_text_node=is_text_node,
                    )
                    * 0.92
                )
                if id_score > score:
                    score = id_score

            if score <= 0.0:
                continue
            if spatial_visual and score < 0.98:
                continue

            hb_dict = {
                "left": hitbox_ltrb[0],
                "top": hitbox_ltrb[1],
                "right": hitbox_ltrb[2],
                "bottom": hitbox_ltrb[3],
            }
            center = _rect_center(hb_dict, vbounds)
            if center is None:
                continue

            ctype_adj = 0.03 if is_primary else (-0.10 if is_text_node else -0.04)
            total = score + bonus + ctype_adj
            if best is None or total > best[0]:
                display_lbl = name or help_text or val_str or auto_id
                best = (total, center[0], center[1], display_lbl, center[2], hwnd, window_title)
                # Early exit ONLY on a near-perfect primary match (and type-verified if file-qualified)
                if is_primary and score >= 0.995 and (not has_file_qualifier or bool(item_type)):
                    return best
    except Exception:
        pass
    return best


def _find_secondary_taskbar_hwnds() -> list[int]:
    """Finds secondary-monitor Windows taskbars (`Shell_SecondaryTrayWnd`)."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    hwnds: list[int] = []
    cur = 0
    for _ in range(8):
        cur = int(user32.FindWindowExW(0, cur, "Shell_SecondaryTrayWnd", None) or 0)
        if not cur:
            break
        hwnds.append(cur)
    return hwnds


def _target_monitor_metadata(
    x: int,
    y: int,
    vbounds: VirtualDesktopBounds,
    fallback_sw: int,
    fallback_sh: int,
) -> tuple[int, int, int, int, int]:
    """Returns `(origin_x, origin_y, width, height, monitor_index)` for global point `(x, y)`."""
    mon = vbounds.monitor_for_point(x, y) if vbounds is not None else None
    if mon is not None:
        return mon.x, mon.y, mon.width, mon.height, mon.index
    return 0, 0, fallback_sw, fallback_sh, 1


def _ground_via_uia_cache_sync(
    target_description: str,
    sw: int,
    sh: int,
    *,
    window_hint: str = "",
    virtual_bounds: VirtualDesktopBounds | None = None,
    open_windows: list[WindowInfo] | None = None,
    excluded_check: Callable[[str], bool] | None = None,
) -> GroundedTarget:
    """Multi-window, multi-monitor cached IUIAutomation search across all visible top-level windows."""
    t0 = time.perf_counter()
    vbounds = virtual_bounds or get_virtual_desktop_bounds()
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
    _phrase, _tokens, scope = _clean_query(target_description)
    spatial_visual = _is_spatial_visual_query(target_description)
    best: tuple[float, int, int, str, dict[str, int], int, str] | None = None

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    tb_hwnd = int(user32.FindWindowW("Shell_TrayWnd", None) or 0)
    sec_tb_hwnds = _find_secondary_taskbar_hwnds()
    desktop_lv_hwnd = _find_desktop_listview_hwnd()

    # Enumerate visible non-minimized top-level windows across ALL monitors in Z-order
    visible_windows = (
        list(open_windows)
        if open_windows is not None
        else list_open_windows(include_minimized=False)
    )
    if excluded_check is not None:
        visible_windows = [w for w in visible_windows if not excluded_check(w.title)]

    # Build window lookup & hint matches
    win_by_hwnd: dict[int, WindowInfo] = {w.hwnd: w for w in visible_windows}
    hint_clean = (window_hint or "").strip()
    hinted_windows: list[WindowInfo] = []
    if hint_clean:
        scored_hints = [
            (_match_window_hint_score(w, hint_clean), -w.z_order, w)
            for w in visible_windows
        ]
        scored_hints = [item for item in scored_hints if item[0] >= 0.45]
        scored_hints.sort(key=lambda item: (item[0], item[1]), reverse=True)
        hinted_windows = [item[2] for item in scored_hints[:4]]

    def _scan_window_with_popups(hwnd: int, title: str, win_bonus: float, popup_bonus: float) -> None:
        nonlocal best
        if not hwnd:
            return
        if "strata desktop overlay" in title.lower():
            return
        if excluded_check is not None and excluded_check(title):
            return
        for popup_hwnd in _find_foreground_popup_hwnds(hwnd):
            best = _scan_hwnd_cached(
                popup_hwnd,
                uia_mod.TreeScope_Descendants,
                interactive_cond,
                target_description,
                vbounds,
                popup_bonus,
                uia,
                cr,
                best,
                window_title=title,
                spatial_visual=spatial_visual,
            )
            if best is not None and best[0] >= (0.995 + popup_bonus + 0.025):
                return
        best = _scan_hwnd_cached(
            hwnd,
            uia_mod.TreeScope_Descendants,
            interactive_cond,
            target_description,
            vbounds,
            win_bonus,
            uia,
            cr,
            best,
            window_title=title,
            spatial_visual=spatial_visual,
        )

    def do_foreground() -> None:
        if not fg_hwnd:
            return
        win_obj = win_by_hwnd.get(fg_hwnd)
        if win_obj is not None:
            fg_title = win_obj.title
        else:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(fg_hwnd, buf, 256)
            fg_title = buf.value
        _scan_window_with_popups(
            fg_hwnd,
            fg_title,
            0.05 if scope == "window" else 0.0,
            0.08 if scope == "window" else 0.04,
        )

    def do_other_visible_windows(already_scanned: set[int]) -> None:
        scanned_count = len(already_scanned)
        for win in visible_windows:
            if scanned_count >= _MAX_MULTI_WINDOW_SCAN:
                break
            if win.hwnd in already_scanned or win.is_minimized:
                continue
            already_scanned.add(win.hwnd)
            scanned_count += 1
            _scan_window_with_popups(win.hwnd, win.title, 0.0, 0.03)
            if best is not None and best[0] >= 1.02:
                return

    def do_taskbar() -> None:
        nonlocal best
        tb_list = [h for h in [tb_hwnd, *sec_tb_hwnds] if h]
        for h_tb in tb_list:
            best = _scan_hwnd_cached(
                h_tb,
                uia_mod.TreeScope_Descendants,
                interactive_cond,
                target_description,
                vbounds,
                0.05 if scope == "taskbar" else 0.0,
                uia,
                cr,
                best,
                window_title="Taskbar",
                spatial_visual=spatial_visual,
            )

    def do_desktop() -> None:
        nonlocal best
        best = _scan_hwnd_cached(
            desktop_lv_hwnd,
            uia_mod.TreeScope_Children,
            listitem_cond,
            target_description,
            vbounds,
            0.06 if scope == "desktop" else 0.0,
            uia,
            cr,
            best,
            window_title="Desktop",
            spatial_visual=spatial_visual,
        )

    # Priority routing:
    # 1. Explicit `window_hint` matched visible window(s) -> stay strictly scoped to those window(s)
    #    so misses fall through to window-scoped Vision instead of clicking a different window!
    if hinted_windows:
        for hwin in hinted_windows:
            _scan_window_with_popups(hwin.hwnd, hwin.title, 0.12, 0.14)
            if best is not None and best[0] >= 1.10:
                break
    elif hint_clean and hint_clean.lower() in ("desktop", "wallpaper"):
        do_desktop()
    elif hint_clean and hint_clean.lower() in ("taskbar", "system tray"):
        do_taskbar()
    elif scope == "desktop":
        do_desktop()
        if best is None or best[0] < 0.85:
            do_taskbar()
    elif scope == "taskbar":
        do_taskbar()
        if best is None or best[0] < 0.85:
            do_foreground()
    else:
        scanned: set[int] = set()
        if fg_hwnd:
            do_foreground()
            scanned.add(fg_hwnd)
        # Scan side-by-side & secondary-monitor windows whenever foreground has no near-exact match
        if best is None or best[0] < 0.98:
            do_other_visible_windows(scanned)
        if not spatial_visual:
            if best is None or best[0] < 0.85:
                do_taskbar()
            if best is None or best[0] < 0.85:
                do_desktop()

    elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
    if best is None or best[0] < 0.78:
        hint_note = f" in '{hint_clean}'" if hint_clean else ""
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason=f"'{target_description}' not found in cached Windows UIA tree{hint_note} ({elapsed}ms).",
            model="win-uia-cache",
            latency_ms=elapsed,
        )

    bx, by = best[1], best[2]
    ox, oy, mw, mh, midx = _target_monitor_metadata(bx, by, vbounds, sw, sh)
    return GroundedTarget(
        found=True,
        x=bx,
        y=by,
        rect=best[4],
        screen_width=mw,
        screen_height=mh,
        label=best[3],
        reason=f"Windows UIA CacheRequest match ({elapsed}ms)",
        model="win-uia-cache",
        latency_ms=elapsed,
        screen_origin_x=ox,
        screen_origin_y=oy,
        monitor_index=midx,
        window_hwnd=best[5],
        window_title=best[6],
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
    cap_w: int,
    cap_h: int,
    display_label: str,
    elapsed_ms: float,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    virtual_bounds: VirtualDesktopBounds | None = None,
    window_hwnd: int = 0,
    window_title: str = "",
) -> GroundedTarget:
    if not isinstance(entry, dict):
        return GroundedTarget(
            found=False,
            screen_width=cap_w,
            screen_height=cap_h,
            screen_origin_x=origin_x,
            screen_origin_y=origin_y,
            label=query,
            reason=f"'{query}' omitted from vision response ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
            window_hwnd=window_hwnd,
            window_title=window_title,
        )

    found_val = entry.get("found")
    has_xy = entry.get("x") is not None and entry.get("y") is not None
    is_found = bool(found_val) if found_val is not None else has_xy
    if not is_found or not has_xy:
        return GroundedTarget(
            found=False,
            screen_width=cap_w,
            screen_height=cap_h,
            screen_origin_x=origin_x,
            screen_origin_y=origin_y,
            label=str(entry.get("label") or query),
            reason=f"'{query}' not visible ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
            window_hwnd=window_hwnd,
            window_title=window_title,
        )

    try:
        nx = max(0.0, min(1000.0, float(entry["x"])))
        ny = max(0.0, min(1000.0, float(entry["y"])))
        nw = max(16.0, min(400.0, float(entry.get("width") or 40)))
        nh = max(16.0, min(400.0, float(entry.get("height") or 40)))
    except (TypeError, ValueError):
        return GroundedTarget(
            found=False,
            screen_width=cap_w,
            screen_height=cap_h,
            screen_origin_x=origin_x,
            screen_origin_y=origin_y,
            label=query,
            reason=f"Invalid coordinates for '{query}' ({display_label}, {elapsed_ms}ms).",
            model=f"custom:{display_label}",
            latency_ms=elapsed_ms,
            window_hwnd=window_hwnd,
            window_title=window_title,
        )

    local_cx = max(0, min(max(1, cap_w) - 1, int(round((nx / 1000.0) * cap_w))))
    local_cy = max(0, min(max(1, cap_h) - 1, int(round((ny / 1000.0) * cap_h))))
    rw = max(20, min(max(20, cap_w), int(round((nw / 1000.0) * cap_w))))
    rh = max(20, min(max(20, cap_h), int(round((nh / 1000.0) * cap_h))))
    local_rx = max(0, min(max(0, cap_w - rw), local_cx - rw // 2))
    local_ry = max(0, min(max(0, cap_h - rh), local_cy - rh // 2))

    # Offset capture-local pixels into global virtual desktop coordinates
    gx = origin_x + local_cx
    gy = origin_y + local_cy
    rx = origin_x + local_rx
    ry = origin_y + local_ry

    # Resolve target monitor metadata so overlay coordinate mapping `(x - originX) / mw` stays exact
    mon = virtual_bounds.monitor_for_point(gx, gy) if virtual_bounds is not None else None
    mon_ox = mon.x if mon is not None else origin_x
    mon_oy = mon.y if mon is not None else origin_y
    mon_w = mon.width if mon is not None else cap_w
    mon_h = mon.height if mon is not None else cap_h
    mon_idx = mon.index if mon is not None else 1

    box_2d = [
        max(0, int(round(ny - nh / 2.0))),
        max(0, int(round(nx - nw / 2.0))),
        min(1000, int(round(ny + nh / 2.0))),
        min(1000, int(round(nx + nw / 2.0))),
    ]
    return GroundedTarget(
        found=True,
        x=gx,
        y=gy,
        rect={"x": rx, "y": ry, "width": rw, "height": rh},
        screen_width=mon_w,
        screen_height=mon_h,
        box_2d=box_2d,
        label=str(entry.get("label") or query),
        reason=f"{display_label} grid-vision ({elapsed_ms}ms)",
        model=f"custom:{display_label}",
        latency_ms=elapsed_ms,
        screen_origin_x=mon_ox,
        screen_origin_y=mon_oy,
        monitor_index=mon_idx,
        window_hwnd=window_hwnd,
        window_title=window_title,
    )


def _parse_batch_vision_response(
    raw_text: str,
    targets: list[str],
    sw: int,
    sh: int,
    display_label: str,
    elapsed_ms: float,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    virtual_bounds: VirtualDesktopBounds | None = None,
    window_hwnd: int = 0,
    window_title: str = "",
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
        results.append(
            _coerce_item_to_grounded(
                entry,
                target_desc,
                sw,
                sh,
                display_label,
                elapsed_ms,
                origin_x=origin_x,
                origin_y=origin_y,
                virtual_bounds=virtual_bounds,
                window_hwnd=window_hwnd,
                window_title=window_title,
            )
        )
    return results


async def _ground_batch_via_custom_endpoint(
    targets: list[str],
    desktop: DesktopController,
    key_pool: KeyPoolManager,
    *,
    window_hint: str = "",
) -> list[GroundedTarget]:
    """Tier 2 single-shot batch fallback: window-scoped or multi-monitor screenshot + 0..1000 grid."""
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

    # Resolve virtual desktop & optional target window for crisp window-scoped / multi-monitor capture
    vbounds: VirtualDesktopBounds
    try:
        vbounds = await asyncio.to_thread(desktop.get_virtual_desktop)
    except Exception:
        vbounds = VirtualDesktopBounds(
            x=0,
            y=0,
            width=sw,
            height=sh,
            monitors=[MonitorInfo(1, True, 0, 0, sw, sh)],
        )

    hint_clean = (window_hint or "").strip()
    hinted_win: WindowInfo | None = None
    if hint_clean:
        try:
            hinted_win = await asyncio.to_thread(
                desktop.find_window, hint_clean, include_minimized=False
            )
        except Exception:
            hinted_win = None

    cap_ox, cap_oy = 0, 0
    cap_w, cap_h = sw, sh
    hint_hwnd = 0
    hint_title = ""

    if hinted_win is not None and not hinted_win.is_minimized:
        if desktop.is_window_excluded(hinted_win.title):
            return [
                GroundedTarget(
                    found=False,
                    screen_width=sw,
                    screen_height=sh,
                    label=t,
                    reason=f"Blocked by Privacy Shield ('{hinted_win.title}' is excluded).",
                    model=f"custom:{display_label}",
                )
                for t in targets
            ]
        jpeg_bytes, was_redacted, cap_ox, cap_oy, cap_w, cap_h = await asyncio.to_thread(
            desktop.capture_window_jpeg, hinted_win.hwnd, max_width=1440, quality=85, draw_grid=False
        )
        hint_hwnd = hinted_win.hwnd
        hint_title = hinted_win.title
        scope_label = f"window '{hinted_win.title}' ({cap_w}x{cap_h})"
    elif len(vbounds.monitors) > 1 and hasattr(desktop, "capture_all_monitors_jpeg"):
        jpeg_bytes, was_redacted, cap_ox, cap_oy, cap_w, cap_h = await asyncio.to_thread(
            desktop.capture_all_monitors_jpeg, max_width=1920, quality=82, draw_grid=False
        )
        scope_label = f"all {len(vbounds.monitors)} monitors ({cap_w}x{cap_h} virtual desktop)"
    else:
        jpeg_bytes, was_redacted, cap_w, cap_h = await asyncio.to_thread(
            desktop.capture_screen_jpeg, None, max_width=1440, quality=85, draw_grid=False
        )
        cap_ox, cap_oy = 0, 0
        scope_label = f"{cap_w}x{cap_h} screen"

    if was_redacted:
        return [
            GroundedTarget(
                found=False,
                screen_width=cap_w,
                screen_height=cap_h,
                screen_origin_x=cap_ox,
                screen_origin_y=cap_oy,
                label=t,
                reason="Blocked by Privacy Shield (excluded window is visible).",
                model=f"custom:{display_label}",
            )
            for t in targets
        ]

    # Overlay crisp 0..1000 coordinate ruler in-memory (never shown to the user)
    gridded_jpeg = await asyncio.to_thread(render_coordinate_grid_jpeg, jpeg_bytes, quality=84)
    b64_img = base64.b64encode(gridded_jpeg).decode("ascii")

    numbered_targets = "\n".join(f'{idx}. "{t}"' for idx, t in enumerate(targets))
    prompt = (
        f"You are locating {len(targets)} visual target(s) in this {scope_label}.\n"
        "A cyan 0..1000 normalized coordinate ruler grid is overlaid on the image:\n"
        "- Major lines every 100 units (labeled on all 4 edges: 0..1000).\n"
        "- Minor lines every 50 units.\n"
        "- Yellow interior anchor tags show exact (x,y) intersections.\n"
        "FILE & ICON PRECISION RULE:\n"
        "- When a target is a file or folder (or specifies a file extension/type such as .pdf, .zip, "
        ".png, .docx, folder), carefully verify BOTH the exact filename text (do NOT pick a longer "
        "filename with extra suffix words when an exact stem exists), any visible Type column, AND "
        "the file icon badge (e.g. PDF document icon vs zipped folder icon with zipper vs plain folder "
        "icon). Point directly to the file's icon or filename text, never empty row whitespace.\n"
        "Read the nearest grid lines and ruler numbers to find the EXACT visual center (x, y) "
        "on the 0..1000 scale (0,0 = top-left; 1000,1000 = bottom-right) for EVERY target below:\n"
        f"{numbered_targets}\n\n"
        "Return ONLY valid JSON with no prose:\n"
        '{"targets": [{"index": 0, "query": "<exact target>", "found": true, '
        '"x": <0..1000>, "y": <0..1000>, "width": <0..1000>, "height": <0..1000>, '
        '"confidence": <0.0..1.0>, "label": "<short name>"}]}\n'
        "Set found=false only if a target is genuinely not visible in the image."
    )

    api_key = ""
    key_entry = None
    if cp.requires_api_key:
        cands = key_pool.get_candidates(cp.pool_key)
        if not cands:
            return [
                GroundedTarget(
                    found=False,
                    screen_width=cap_w,
                    screen_height=cap_h,
                    screen_origin_x=cap_ox,
                    screen_origin_y=cap_oy,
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
        return _parse_batch_vision_response(
            raw_text,
            targets,
            cap_w,
            cap_h,
            display_label,
            elapsed,
            origin_x=cap_ox,
            origin_y=cap_oy,
            virtual_bounds=vbounds,
            window_hwnd=hint_hwnd,
            window_title=hint_title,
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        return [
            GroundedTarget(
                found=False,
                screen_width=cap_w,
                screen_height=cap_h,
                screen_origin_x=cap_ox,
                screen_origin_y=cap_oy,
                label=t,
                reason=f"{display_label} vision error: {exc}",
                model=f"custom:{display_label}",
                latency_ms=elapsed,
                window_hwnd=hint_hwnd,
                window_title=hint_title,
            )
            for t in targets
        ]


async def _ground_via_custom_endpoint(
    target_description: str,
    desktop: DesktopController,
    key_pool: KeyPoolManager,
    *,
    window_hint: str = "",
) -> GroundedTarget:
    """Tier 2 fallback: uses the user's active configured Custom Endpoint vision model with 0..1000 coordinate grid."""
    results = await _ground_batch_via_custom_endpoint(
        [target_description], desktop, key_pool, window_hint=window_hint
    )
    return results[0]


async def ground_batch(
    targets: list[str],
    desktop: DesktopController,
    key_pool: KeyPoolManager,
    *,
    prefer_vision: bool = False,
    window_hint: str = "",
) -> list[GroundedTarget]:
    """2-Tier Batch Grounding: Tier 1 Multi-Window UIA -> single-shot Tier 2 Custom Endpoint vision."""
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
                    window_title=window_hint,
                )
            )
        return out

    hint_clean = (window_hint or "").strip()
    active_title = desktop.get_active_window_title()
    if not hint_clean and desktop.is_window_excluded(active_title):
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

    if hint_clean:
        try:
            hw = await asyncio.to_thread(desktop.find_window, hint_clean, include_minimized=False)
            if hw is not None and desktop.is_window_excluded(hw.title):
                return [
                    GroundedTarget(
                        found=False,
                        screen_width=sw,
                        screen_height=sh,
                        label=t,
                        reason=f"Blocked by Privacy Shield ('{hw.title}' is excluded).",
                        model="win-uia-cache",
                    )
                    for t in targets
                ]
        except Exception:
            pass

    results: list[GroundedTarget | None] = [None] * len(targets)
    missed_indices: list[int] = []
    missed_queries: list[str] = []

    if not prefer_vision:
        def _uia_batch_sync() -> list[GroundedTarget]:
            vbounds = desktop.get_virtual_desktop()
            open_wins = desktop.list_windows(include_minimized=False)
            return [
                _ground_via_uia_cache_sync(
                    t,
                    sw,
                    sh,
                    window_hint=hint_clean,
                    virtual_bounds=vbounds,
                    open_windows=open_wins,
                    excluded_check=desktop.is_window_excluded,
                )
                for t in targets
            ]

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
        vision_hits = await _ground_batch_via_custom_endpoint(
            missed_queries, desktop, key_pool, window_hint=hint_clean
        )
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
    from_window: str = "",
    to_window: str = "",
) -> tuple[GroundedTarget, GroundedTarget]:
    """Grounds directional arrow / drag endpoints, supporting both same-window and cross-window pairs."""
    fw = (from_window or "").strip()
    tw = (to_window or "").strip()
    if desktop.headless:
        results = await ground_batch([from_target, to_target], desktop, key_pool, window_hint=fw)
        results[0].window_title = fw
        results[1].window_title = tw
        return results[0], results[1]
    if fw.lower() == tw.lower():
        results = await ground_batch([from_target, to_target], desktop, key_pool, window_hint=fw)
        return results[0], results[1]
    g_src, g_dst = await asyncio.gather(
        ground_ui_target(from_target, desktop, key_pool, window_hint=fw),
        ground_ui_target(to_target, desktop, key_pool, window_hint=tw),
    )
    return g_src, g_dst


async def ground_ui_target(
    target_description: str,
    desktop: DesktopController,
    key_pool: KeyPoolManager,
    window_hint: str = "",
) -> GroundedTarget:
    """2-Tier Grounding: Native Multi-Window UIA (~35-100ms) -> Window/Multi-Monitor Custom Vision."""
    sw, sh = desktop.get_screen_size()
    hint_clean = (window_hint or "").strip()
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
            window_title=hint_clean,
        )

    active_title = desktop.get_active_window_title()
    if not hint_clean and desktop.is_window_excluded(active_title):
        return GroundedTarget(
            found=False,
            screen_width=sw,
            screen_height=sh,
            label=target_description,
            reason=f"Blocked by Privacy Shield ('{active_title}' is excluded).",
            model="win-uia-cache",
        )

    if hint_clean:
        try:
            hw = await asyncio.to_thread(desktop.find_window, hint_clean, include_minimized=False)
            if hw is not None and desktop.is_window_excluded(hw.title):
                return GroundedTarget(
                    found=False,
                    screen_width=sw,
                    screen_height=sh,
                    label=target_description,
                    reason=f"Blocked by Privacy Shield ('{hw.title}' is excluded).",
                    model="win-uia-cache",
                )
        except Exception:
            pass

    # Tier 1: Fast native Windows Multi-Window UIA FindAllBuildCache (~35-100ms)
    def _tier1_sync() -> GroundedTarget:
        vbounds = desktop.get_virtual_desktop()
        open_wins = desktop.list_windows(include_minimized=False)
        return _ground_via_uia_cache_sync(
            target_description,
            sw,
            sh,
            window_hint=hint_clean,
            virtual_bounds=vbounds,
            open_windows=open_wins,
            excluded_check=desktop.is_window_excluded,
        )

    uia_hit = await asyncio.to_thread(_tier1_sync)
    if uia_hit.found:
        return uia_hit

    # Tier 2: Active Custom Endpoint Vision with 0..1000 coordinate ruler grid
    return await _ground_via_custom_endpoint(
        target_description, desktop, key_pool, window_hint=hint_clean
    )


def _list_visible_elements_sync(
    sw: int,
    sh: int,
    limit: int = 40,
    *,
    window_hint: str = "",
    virtual_bounds: VirtualDesktopBounds | None = None,
    open_windows: list[WindowInfo] | None = None,
    excluded_check: Callable[[str], bool] | None = None,
) -> list[dict[str, Any]]:
    """Lists distinct visible interactive UIA elements across foreground and side-by-side windows.

    Uses per-monitor spatial region bucketing (top bar, left sidebar, center main canvas, right panel)
    so long sidebars or chat lists never starve main-canvas controls across any monitor.
    """
    ctx = _get_uia_ctx()
    if ctx is None:
        return []
    uia_mod, uia, cr, interactive_cond, _listitem_cond = ctx
    vbounds = virtual_bounds or get_virtual_desktop_bounds()
    user32 = ctypes.windll.user32
    fg_hwnd = int(user32.GetForegroundWindow() or 0)

    visible_windows = (
        list(open_windows)
        if open_windows is not None
        else list_open_windows(include_minimized=False)
    )
    if excluded_check is not None:
        visible_windows = [w for w in visible_windows if not excluded_check(w.title)]

    hint_clean = (window_hint or "").strip()
    target_windows: list[tuple[int, str]] = []
    if hint_clean:
        scored = [(_match_window_hint_score(w, hint_clean), -w.z_order, w) for w in visible_windows]
        scored = [item for item in scored if item[0] >= 0.45]
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _sc, _z, w in scored[:2]:
            target_windows.append((w.hwnd, w.title))
    else:
        seen_hw: set[int] = set()
        if fg_hwnd:
            fg_win = next((w for w in visible_windows if w.hwnd == fg_hwnd), None)
            if fg_win is not None:
                target_windows.append((fg_win.hwnd, fg_win.title))
                seen_hw.add(fg_win.hwnd)
            else:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(fg_hwnd, buf, 256)
                fg_title = buf.value
                if (
                    fg_title
                    and "strata desktop overlay" not in fg_title.lower()
                    and (excluded_check is None or not excluded_check(fg_title))
                ):
                    target_windows.append((fg_hwnd, fg_title))
                    seen_hw.add(fg_hwnd)
        # Include visible side-by-side / secondary-monitor windows (up to 4 total windows)
        for w in visible_windows:
            if len(target_windows) >= 4:
                break
            if w.hwnd not in seen_hw and not w.is_minimized:
                target_windows.append((w.hwnd, w.title))
                seen_hw.add(w.hwnd)

    if not target_windows:
        return []

    buckets: dict[str, list[dict[str, Any]]] = {
        "top": [],
        "center": [],
        "right": [],
        "left": [],
    }
    seen_keys: set[tuple[str, int, int]] = set()
    bucket_caps = {
        "top": max(8, limit // 4),
        "center": max(16, limit // 2),
        "right": max(8, limit // 4),
        "left": max(8, limit // 4),
    }

    for win_hwnd, win_title in target_windows:
        scan_hwnds = _find_foreground_popup_hwnds(win_hwnd) + [win_hwnd]
        for hwnd in scan_hwnds:
            try:
                root = uia.ElementFromHandle(hwnd)
                if root is None:
                    continue
                arr = root.FindAllBuildCache(uia_mod.TreeScope_Descendants, interactive_cond, cr)
                if arr is None:
                    continue

                # Collect Explorer System.ItemTypeText cells to annotate listed file types
                type_cells: list[tuple[int, int, str]] = []
                raw_elems: list[tuple[Any, str, str, int, str, tuple[int, int, int, int]]] = []
                for i in range(arr.Length):
                    el = arr.GetElement(i)
                    try:
                        if el.CachedIsOffscreen:
                            continue
                        auto_id = _safe_cached_str(el, "CachedAutomationId")
                        ctype = int(el.CachedControlType or 0)
                        ltrb = _extract_rect_ltrb(el.CachedBoundingRectangle)
                        if ltrb is None:
                            continue
                        if auto_id == "System.ItemTypeText":
                            v = _safe_cached_value_str(el)
                            if v:
                                type_cells.append(((ltrb[0] + ltrb[2]) // 2, (ltrb[1] + ltrb[3]) // 2, v))
                            continue
                        if auto_id in _EXPLORER_METADATA_AUTO_IDS and ctype == 50004:
                            continue
                        name = _safe_cached_str(el, "CachedName") or _safe_cached_str(el, "CachedHelpText")
                        if not name or len(name) > 60:
                            continue
                        item_type = _safe_cached_str(el, "CachedItemType")
                        raw_elems.append((el, name, item_type, ctype, auto_id, ltrb))
                    except Exception:
                        continue

                for _el, name, item_type, ctype, _auto_id, ltrb in raw_elems:
                    if ctype in (50007, 50029) and type_cells:
                        left, top, right, bottom = ltrb
                        for tcx, tcy, tval in type_cells:
                            if left <= tcx <= right and top <= tcy <= bottom:
                                item_type = f"{item_type} {tval}".strip() if item_type else tval
                                break
                    center = _rect_center(
                        {"left": ltrb[0], "top": ltrb[1], "right": ltrb[2], "bottom": ltrb[3]},
                        vbounds,
                    )
                    if center is None:
                        continue
                    cx, cy, rect = center
                    key = (name.lower(), cx // 20, cy // 20)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)

                    ox, oy, mw, mh, midx = _target_monitor_metadata(cx, cy, vbounds, sw, sh)
                    rel_x = (cx - ox) / max(1, mw)
                    rel_y = (cy - oy) / max(1, mh)
                    if rel_y < 0.13:
                        region = "top"
                    elif rel_x < 0.22:
                        region = "left"
                    elif rel_x > 0.78:
                        region = "right"
                    else:
                        region = "center"

                    if len(buckets[region]) < bucket_caps[region]:
                        entry: dict[str, Any] = {
                            "name": name,
                            "control_type": ctype,
                            "region": region,
                            "x": cx,
                            "y": cy,
                            "rect": rect,
                            "window_hwnd": win_hwnd,
                            "window_title": win_title,
                            "monitor_index": midx,
                        }
                        if item_type:
                            entry["item_type"] = item_type
                        buckets[region].append(entry)
            except Exception:
                continue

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


async def list_visible_ui_elements(
    desktop: DesktopController,
    limit: int = 40,
    window_hint: str = "",
) -> list[dict[str, Any]]:
    """Returns up to `limit` real visible UIA elements across foreground / side-by-side windows."""
    sw, sh = desktop.get_screen_size()
    if desktop.headless:
        return []
    hint_clean = (window_hint or "").strip()
    active_title = desktop.get_active_window_title()
    if not hint_clean and desktop.is_window_excluded(active_title):
        return []

    def _run_sync() -> list[dict[str, Any]]:
        vbounds = desktop.get_virtual_desktop()
        open_wins = desktop.list_windows(include_minimized=False)
        return _list_visible_elements_sync(
            sw,
            sh,
            limit,
            window_hint=hint_clean,
            virtual_bounds=vbounds,
            open_windows=open_wins,
            excluded_check=desktop.is_window_excluded,
        )

    return await asyncio.to_thread(_run_sync)
