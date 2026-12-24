"""Sub-millisecond local instant command grammar (zero LLM tokens).

Inspired by Freefall's instant command grammar: common desktop actions like
"scroll down", "next tab", "close tab", "zoom in", "press ctrl+t", "type hello",
or "again" execute in <1ms without waking the primary LLM, while still passing
through Strata's safety gate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass
class InstantCommand:
    action: str
    params: dict[str, Any]
    description: str


_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(r"^(?:scroll\s+down|page\s+down)$", re.I),
        lambda m: InstantCommand("scroll", {"direction": "down", "amount": 500}, "Scroll down"),
    ),
    (
        re.compile(r"^(?:scroll\s+up|page\s+up)$", re.I),
        lambda m: InstantCommand("scroll", {"direction": "up", "amount": 500}, "Scroll up"),
    ),
    (
        re.compile(r"^(?:next\s+tab|switch\s+tab)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "tab"]}, "Switch to next tab"),
    ),
    (
        re.compile(r"^(?:previous\s+tab|prev\s+tab)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "shift", "tab"]}, "Switch to previous tab"),
    ),
    (
        re.compile(r"^(?:new\s+tab)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "t"]}, "Open a new tab"),
    ),
    (
        re.compile(r"^(?:close\s+(?:this\s+)?tab)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "w"]}, "Close active tab"),
    ),
    (
        re.compile(r"^(?:close\s+all(?:\s+the)?\s+tabs(?:\s+now)?)$", re.I),
        lambda m: InstantCommand("close_all_tabs", {}, "Close all open browser tabs"),
    ),
    (
        re.compile(r"^(?:zoom\s+in)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "+"]}, "Zoom in"),
    ),
    (
        re.compile(r"^(?:zoom\s+out)$", re.I),
        lambda m: InstantCommand("hotkey", {"keys": ["ctrl", "-"]}, "Zoom out"),
    ),
    (
        re.compile(r"^press\s+([a-z0-9_+ -]+)$", re.I),
        lambda m: InstantCommand(
            "hotkey",
            {"keys": [k.strip().lower() for k in re.split(r"[+\s]+", m.group(1).strip()) if k.strip()]},
            f"Press {m.group(1).strip()}",
        ),
    ),
    (
        re.compile(r"^type\s+(.+)$", re.I),
        lambda m: InstantCommand("type_text", {"text": m.group(1).strip()}, f"Type '{m.group(1).strip()}'"),
    ),
]


def parse_instant_command(text: str, last_command: InstantCommand | None = None) -> InstantCommand | None:
    """Parses a direct desktop command in <1ms, or returns None to route to the agent."""
    cleaned = text.strip().rstrip(".!?")
    if not cleaned:
        return None

    if cleaned.lower() in ("again", "a little more", "repeat that") and last_command is not None:
        return InstantCommand(
            action=last_command.action,
            params=dict(last_command.params),
            description=f"Repeat: {last_command.description}",
        )

    for pattern, builder in _PATTERNS:
        match = pattern.match(cleaned)
        if match:
            return builder(match)
    return None
