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

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Strata Desktop Overlay")
    app.setQuitOnLastWindowClosed(True)

    class _OverlayBridge(QObject):
        def __init__(self, on_rects: Callable[[str], None], on_open_console: Callable[[], None], on_close: Callable[[], None]) -> None:
            super().__init__()
            self._on_rects = on_rects
            self._on_open_console = on_open_console
            self._on_close = on_close

        @Slot(str)
        def setInteractiveRects(self, rects_json: str) -> None:
            self._on_rects(rects_json)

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
            )
            self._channel.registerObject("strataNative", self._bridge)
            self._page.setWebChannel(self._channel)
            self._install_bridge_scripts()

            self._view.loadFinished.connect(self._on_load_finished)
            self._sync_screen_geometry()

            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                screen.geometryChanged.connect(lambda _g: self._sync_screen_geometry())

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

        def _sync_screen_geometry(self) -> None:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            geom = screen.geometry()
            self.setGeometry(geom)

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

    window = StrataDesktopOverlayWindow()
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

    return int(app.exec())
