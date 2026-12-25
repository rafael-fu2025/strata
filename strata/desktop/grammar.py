"""Sub-millisecond local instant command grammar (zero LLM tokens).

Inspired by Freefall's instant command grammar: common desktop actions like
"scroll down", "next tab", "close tab", "zoom in", "press ctrl+t", "type hello",
or "again" execute in <1ms without waking the primary LLM, while still passing
through Strata's safety gate.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any


@dataclass
class InstantCommand:
    action: str
    params: dict[str, Any]
    description: str


_KNOWN_SITES: dict[str, tuple[str, str]] = {
    "google": ("https://www.google.com", "Google"),
    "youtube": ("https://www.youtube.com", "YouTube"),
    "gmail": ("https://mail.google.com", "Gmail"),
    "github": ("https://github.com", "GitHub"),
    "reddit": ("https://www.reddit.com", "Reddit"),
    "twitter": ("https://x.com", "X"),
    "x": ("https://x.com", "X"),
    "chatgpt": ("https://chatgpt.com", "ChatGPT"),
    "claude": ("https://claude.ai", "Claude"),
    "gemini": ("https://gemini.google.com", "Gemini"),
    "ai studio": ("https://aistudio.google.com", "Google AI Studio"),
    "notion": ("https://www.notion.so", "Notion"),
    "figma": ("https://www.figma.com", "Figma"),
    "spotify": ("https://open.spotify.com", "Spotify"),
    "discord": ("https://discord.com/app", "Discord"),
    "netflix": ("https://www.netflix.com", "Netflix"),
    "linkedin": ("https://www.linkedin.com", "LinkedIn"),
    "amazon": ("https://www.amazon.com", "Amazon"),
    "stackoverflow": ("https://stackoverflow.com", "Stack Overflow"),
    "stack overflow": ("https://stackoverflow.com", "Stack Overflow"),
    "wikipedia": ("https://www.wikipedia.org", "Wikipedia"),
}

_KNOWN_APPS: set[str] = {
    "notepad",
    "calculator",
    "calc",
    "terminal",
    "powershell",
    "cmd",
    "command prompt",
    "vscode",
    "vs code",
    "code",
    "chrome",
    "google chrome",
    "edge",
    "microsoft edge",
    "firefox",
    "brave",
    "explorer",
    "file explorer",
    "settings",
    "paint",
    "task manager",
    "spotify app",
}


def _parse_open_target(raw_target: str) -> InstantCommand | None:
    target = raw_target.strip().strip("\"'.,!?")
    if not target:
        return None
    low = target.lower()
    # Ignore phrases meant for desktop vision / UI clicking
    if low.startswith(("all ", "the ", "this ", "that ", "my ")) and low not in _KNOWN_SITES:
        return None
    # Explicit URL
    if re.match(r"^https?://\S+$", target, re.I):
        return InstantCommand("open_url", {"url": target, "target": target}, f"Open {target}")
    # Bare domain like example.com or docs.python.org
    if re.match(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", target, re.I):
        url = f"https://{target}"
        return InstantCommand("open_url", {"url": url, "target": target}, f"Open {target}")
    # Known site name ("open google", "open youtube", etc.)
    if low in _KNOWN_SITES:
        url, label = _KNOWN_SITES[low]
        return InstantCommand("open_url", {"url": url, "target": label}, f"Open {label}")
    # Known desktop app ("open notepad", "open chrome", etc.)
    if low in _KNOWN_APPS:
        return InstantCommand("open_app", {"app": low}, f"Open {target}")
    # Fallback: launch as desktop app/URL target if short 1-3 words
    if len(target.split()) <= 3:
        return InstantCommand("open_app", {"app": target}, f"Open {target}")
    return None


def _build_search_command(query: str) -> InstantCommand:
    cleaned = query.strip().strip("\"'")
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(cleaned)}"
    return InstantCommand("open_url", {"url": url, "query": cleaned}, f"Search Google for '{cleaned}'")


_NON_WINDOW_SWITCH_RE = re.compile(
    r"\b(?:tab|tabs|voice|mode|model|provider|theme|profile|account|language|workflow|macro)\b",
    re.I,
)
_MULTI_CLAUSE_RE = re.compile(
    r"\b(?:and|then|to\s+paste|to\s+click|to\s+send|to\s+upload|to\s+drag|to\s+copy)\b",
    re.I,
)


def _parse_focus_target(raw_target: str) -> InstantCommand | None:
    target = raw_target.strip().strip("\"'.,!?")
    if not target:
        return None
    low = target.lower()
    if low in ("window", "windows") or low.startswith(("my ", "this ", "that ")):
        return None
    if _NON_WINDOW_SWITCH_RE.search(low) or _MULTI_CLAUSE_RE.search(low):
        return None
    cleaned = re.sub(r"\s+window$", "", target, flags=re.I).strip()
    if not cleaned or len(cleaned.split()) > 4:
        return None
    return InstantCommand("focus_window", {"window": cleaned}, f"Focus {cleaned}")


_NUMBER_WORDS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


def _parse_count(token: str | None) -> int:
    if not token:
        return 1
    low = token.strip().lower()
    if low.isdigit():
        return max(1, min(20, int(low)))
    return _NUMBER_WORDS.get(low, 1)


def _build_tabs_command(action_word: str, count_token: str | None) -> InstantCommand:
    count = _parse_count(count_token)
    if action_word.lower() == "close":
        label = f"Close {count} tab{'s' if count != 1 else ''}"
        return InstantCommand("hotkey", {"keys": ["ctrl", "w"], "count": count}, label)
    label = f"Open {count} new tab{'s' if count != 1 else ''}"
    return InstantCommand("hotkey", {"keys": ["ctrl", "t"], "count": count}, label)


_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(
            r"^(?:open|add|create)\s+(?:(?:new\s+)?(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:new\s+)?)?tabs?$",
            re.I,
        ),
        lambda m: _build_tabs_command("open", m.group(1)),
    ),
    (
        re.compile(
            r"^close\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+tabs?$",
            re.I,
        ),
        lambda m: _build_tabs_command("close", m.group(1)),
    ),
    (
        re.compile(r"^(?:search\s+(?:google\s+)?for|google\s+search|google)\s+(.+)$", re.I),
        lambda m: _build_search_command(m.group(1)),
    ),
    (
        re.compile(r"^(?:open|launch|go\s+to|navigate\s+to)\s+(.+)$", re.I),
        lambda m: _parse_open_target(m.group(1)),
    ),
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
        re.compile(r"^(?:switch\s+to|focus(?:\s+on)?(?:\s+window)?|bring\s+up)\s+(.+)$", re.I),
        lambda m: _parse_focus_target(m.group(1)),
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
            cmd = builder(match)
            if cmd is not None:
                return cmd
    return None
