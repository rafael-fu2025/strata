"""Microsoft Word ink preparation via pywin32 COM (Windows only, best effort).

Word only accepts ink strokes when the document is in **Print Layout** view and a pen is
active on the **Draw** tab. This module attaches to a running Word instance through COM,
ensures Print Layout, and reports readiness. It never fabricates ink strokes itself -
actual strokes are injected as OS pointer input by ``windows.send_mouse_stroke``.

All functions are defensive: missing pywin32, COM errors, or non-Windows platforms return
plain dicts / tuples and never raise into callers.
"""

from __future__ import annotations

import sys
from typing import Any

WD_PRINT_VIEW = 3


def _com_client() -> Any:
    try:
        import win32com.client  # type: ignore

        return win32com.client
    except Exception:
        return None


def attach_word() -> tuple[Any | None, str]:
    """Attaches to a *running* Word instance via COM (GetActiveObject).

    Deliberately does not call ``Dispatch`` so a mere capability check never launches
    Word as a side effect. Returns ``(app, reason)`` where ``reason`` is one of
    ``not-windows``, ``pywin32-not-installed``, ``word-not-running``, or a short
    ``word-com-error: ...``.
    """
    if sys.platform != "win32":
        return None, "not-windows"
    client = _com_client()
    if client is None:
        return None, "pywin32-not-installed"
    try:
        app = client.GetActiveObject("Word.Application")
    except Exception as exc:
        return None, f"word-not-running: {str(exc)[:100]}"
    if app is None:
        return None, "word-not-running"
    return app, ""


def ensure_print_layout(app: Any) -> tuple[bool, str]:
    """Ensures Word's active window uses Print Layout view (required for ink)."""
    try:
        active_window = app.ActiveWindow
        view = active_window.View
    except Exception as exc:
        return False, f"could-not-access-word-view: {str(exc)[:120]}"
    try:
        current: int | None = int(view.Type)
    except Exception:
        current = None
    if current != WD_PRINT_VIEW:
        try:
            view.Type = WD_PRINT_VIEW
        except Exception as exc:
            return False, f"could-not-set-print-layout: {str(exc)[:120]}"
    return True, ""


def prepare_word_for_ink(window_title: str = "") -> dict[str, Any]:
    """Best-effort Word preparation before OS ink strokes.

    Returns ``{available, ready, engine, message, reason}``:
    - ``available``: COM and Word are reachable.
    - ``ready``: Print Layout is confirmed, so OS strokes may be injected.
    - ``message``: user-facing guidance when Word needs attention (e.g. Print Layout).
    """
    app, reason = attach_word()
    if app is None:
        return {
            "available": False,
            "ready": False,
            "engine": "os_input",
            "message": "",
            "reason": reason,
        }
    ok, layout_msg = ensure_print_layout(app)
    if not ok:
        return {
            "available": True,
            "ready": False,
            "engine": "os_input",
            "message": (
                "Switch Word to Print Layout view (View > Print Layout) and select a pen on the "
                "Draw tab, then ask again."
            ),
            "reason": layout_msg,
        }
    return {
        "available": True,
        "ready": True,
        "engine": "word_com+os_input",
        "message": "Word Print Layout confirmed. Select a pen on the Draw tab if ink does not appear.",
        "reason": "",
    }
