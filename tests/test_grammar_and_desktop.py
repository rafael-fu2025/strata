"""Tests for instant command grammar, granular privacy window exclusion, and physical Esc x2 guardrails."""

from strata.config import StrataConfig
from strata.desktop import DesktopController, parse_instant_command


def test_instant_command_grammar_and_repeat() -> None:
    c1 = parse_instant_command("scroll down")
    assert c1 is not None and c1.action == "scroll" and c1.params["direction"] == "down"

    c2 = parse_instant_command("again", last_command=c1)
    assert c2 is not None and c2.action == "scroll"

    c3 = parse_instant_command("press ctrl+shift+t")
    assert c3 is not None and c3.params["keys"] == ["ctrl", "shift", "t"]

    c4 = parse_instant_command("type hello strata")
    assert c4 is not None and c4.params["text"] == "hello strata"

    assert parse_instant_command("explain quantum computing") is None


def test_privacy_window_exclusion_blocks_incognito_capture() -> None:
    ctrl = DesktopController(StrataConfig(), headless=True)
    assert ctrl.is_window_excluded("Google Chrome — Incognito") is True
    assert ctrl.is_window_excluded("1Password Vault") is True
    assert ctrl.is_window_excluded("VS Code — strata") is False

    _, redacted = ctrl.capture_screen("Chrome - Incognito")
    assert redacted is True
    assert ctrl.list_visible_elements("Chrome - Incognito") == []

    _, not_redacted = ctrl.capture_screen("VS Code — strata")
    assert not_redacted is False
    assert len(ctrl.list_visible_elements("VS Code — strata")) > 0


def test_physical_safety_pause_and_double_escape_hard_stop() -> None:
    ctrl = DesktopController(StrataConfig(), headless=True)
    ctrl.safety.on_user_mouse_or_key("mouse")
    assert ctrl.safety.paused is True
    assert "Paused" in ctrl.execute_action("click", {"x": 10, "y": 10})

    ctrl.safety.resume()
    assert "Executed" in ctrl.execute_action("click", {"x": 10, "y": 10})

    # First Escape does not hard-stop; second Escape within 600ms does
    assert ctrl.safety.on_escape_pressed(now=100.0) is False
    assert ctrl.safety.hard_stopped is False
    assert ctrl.safety.on_escape_pressed(now=100.25) is True
    assert ctrl.safety.hard_stopped is True
    assert "hard-stopped" in ctrl.execute_action("click", {"x": 10, "y": 10}).lower()
