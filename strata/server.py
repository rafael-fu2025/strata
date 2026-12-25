"""FastAPI + WebSocket local server for Strata Floating Bar and Full Console."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import difflib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from strata.agent import StrataAgent
from strata.config import CustomModelOption, CustomProvider, save_config, slugify_provider_id
from strata.desktop_overlay import OverlayProcessManager
from strata.models import ScreenElement
from strata.testing import run_voice_test_suite


class TurnRequest(BaseModel):
    input: str
    active_window_title: str = "Desktop"
    screen_text: str = ""
    elements: list[ScreenElement] | None = None
    is_voice: bool = False


class ConfirmRequest(BaseModel):
    token: str
    approve: bool = True


class LiveConfirmDecisionRequest(BaseModel):
    decision: Literal["approve", "deny", "alternative"]


# --- Generalized Live Turn-Budget, Fuzzy Duplicate Breaker & Voice Confirmation Helpers ---

_DUPLICATE_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "be", "been", "to", "of",
        "in", "on", "at", "for", "it", "i", "you", "that", "this", "and", "or",
        "just", "now", "have", "has", "ive", "im", "your", "my", "its", "so",
        "very", "really", "please", "here", "there", "all", "already", "now",
    }
)

_WORKFLOW_MANAGE_FWD_RE = re.compile(
    r"\b(?:save|create|record|store|delete|remove|rename|edit|modify|update|list|show|forget)\b"
    r".{0,28}\b(?:workflow|workflows|macro|macros|routine|routines|skill|skills)\b",
    re.I,
)
_WORKFLOW_MANAGE_REV_RE = re.compile(
    r"\b(?:workflow|workflows|macro|macros|routine|routines|skill|skills)\b"
    r".{0,28}\b(?:save|create|record|delete|remove|rename|edit|modify|update|list|show|forget)\b",
    re.I,
)

_VOICE_CONFIRM_ALT_RE = re.compile(
    r"\b(?:instead|alternative|safer|just\s+(?:the\s+)?tab|only\s+(?:the\s+)?tab|"
    r"close\s+(?:just\s+|only\s+)?(?:the\s+)?tab|tab\s+only|recycle\s+bin|move\s+to\s+trash)\b",
    re.I,
)
_VOICE_CONFIRM_DENY_RE = re.compile(
    r"\b(?:no|nope|nah|cancel|stop|abort|never\s*mind|nevermind|don'?t|do\s+not|"
    r"deny|reject|skip|keep\s+it|leave\s+it|wait|hold\s+on)\b",
    re.I,
)
_VOICE_CONFIRM_APPROVE_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|confirm|do\s+it|proceed|go\s+ahead|approve|"
    r"ok|okay|affirmative|go\s+for\s+it|close\s+(?:the\s+)?window|delete\s+it|send\s+it)\b",
    re.I,
)


def normalize_spoken_phrase(text: str) -> str:
    """Normalizes spoken text for duplicate comparison."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())).strip()


def _content_tokens(text: str) -> set[str]:
    norm = normalize_spoken_phrase(text)
    return {t for t in norm.split() if len(t) >= 2 and t not in _DUPLICATE_STOPWORDS}


def compute_phrase_similarity(a: str, b: str) -> float:
    """Computes combined SequenceMatcher + content-token Jaccard similarity in [0.0, 1.0]."""
    norm_a = normalize_spoken_phrase(a)
    norm_b = normalize_spoken_phrase(b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0

    seq_ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    toks_a = _content_tokens(norm_a)
    toks_b = _content_tokens(norm_b)
    jaccard = (len(toks_a & toks_b) / len(toks_a | toks_b)) if (toks_a and toks_b) else 0.0
    score = max(seq_ratio, jaccard)

    # Catch partial streaming prefixes/substrings of an already-spoken utterance
    shorter, longer = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
    if len(shorter) >= 16 and shorter in longer:
        score = max(score, 0.85)
    return min(1.0, max(0.0, score))


def is_similar_recent_response(
    candidate: str,
    recent_utterances: list[tuple[str, float]],
    *,
    now: float | None = None,
    window_s: float = 12.0,
    threshold: float = 0.60,
) -> bool:
    """Returns True if `candidate` matches or paraphrases a recent assistant turn within `window_s`."""
    norm_cand = normalize_spoken_phrase(candidate)
    if not norm_cand or not recent_utterances:
        return False
    ts = now if now is not None else time.monotonic()
    cand_tokens = _content_tokens(norm_cand)
    allow_fuzzy = len(norm_cand) >= 12 or len(cand_tokens) >= 3

    for prev_norm, prev_ts in recent_utterances:
        if (ts - prev_ts) > window_s:
            continue
        if not prev_norm:
            continue
        if norm_cand == prev_norm:
            return True
        if allow_fuzzy and compute_phrase_similarity(norm_cand, prev_norm) >= threshold:
            return True
    return False


@dataclass
class LiveTurnBudget:
    """Server-side turn budget and fuzzy-duplicate guard preventing unsolicited ghost turns."""

    turn_budget: int = 0
    turn_had_tool_call: bool = False
    turn_had_model_output: bool = False
    tool_in_flight: bool = False
    model_responding: bool = False
    model_responding_since: float = 0.0
    suppress_current_turn: bool = False
    recent_assistant_phrases: list[tuple[str, float]] = field(default_factory=list)

    def grant(self, count: int = 1) -> None:
        """Grants response budget on genuine user speech, text input, settled screen change, or wait."""
        self.turn_budget = max(self.turn_budget, max(0, count))
        self.suppress_current_turn = False

    def on_user_speech(self, text: str) -> bool:
        """Grants budget=1 only when input contains meaningful speech (>=2 alnum chars)."""
        alnum = re.sub(r"[^a-zA-Z0-9]+", "", text or "")
        if len(alnum) < 2:
            return False
        self.grant(1)
        return True

    def on_tool_call_start(self) -> None:
        self.tool_in_flight = True
        self.turn_had_tool_call = True
        if self.turn_budget <= 0:
            self.turn_budget = 1
        self.suppress_current_turn = False

    def on_tool_response_sent(self) -> None:
        """Prepares for exactly one post-tool confirmation turn, blocking ghost turns afterward."""
        self.tool_in_flight = False
        self.turn_had_tool_call = False
        self.turn_had_model_output = False
        self.model_responding = False
        self.suppress_current_turn = False
        self.turn_budget = max(self.turn_budget, 1)

    def on_model_output_start(self, *, now: float | None = None) -> bool:
        """Marks model output active. Returns True if allowed, False if suppressed as a ghost turn."""
        ts = now if now is not None else time.monotonic()
        if not self.model_responding:
            self.model_responding = True
            self.model_responding_since = ts
            if self.turn_budget <= 0 and not self.tool_in_flight:
                self.suppress_current_turn = True
        return not self.suppress_current_turn

    def mark_model_output(self) -> None:
        self.turn_had_model_output = True

    def check_duplicate_and_maybe_suppress(
        self,
        spoken_so_far: str,
        *,
        now: float | None = None,
        window_s: float = 12.0,
        threshold: float = 0.60,
    ) -> bool:
        """Suppresses current turn if spoken_so_far paraphrases a recent turn within `window_s`."""
        if self.suppress_current_turn:
            return True
        if is_similar_recent_response(
            spoken_so_far,
            self.recent_assistant_phrases,
            now=now,
            window_s=window_s,
            threshold=threshold,
        ):
            self.suppress_current_turn = True
            return True
        return False

    def on_interrupted(self) -> None:
        self.model_responding = False
        self.suppress_current_turn = False
        self.turn_had_model_output = False
        self.turn_had_tool_call = False
        self.turn_budget = max(self.turn_budget, 1)

    def on_turn_complete(
        self,
        final_spoken: str = "",
        *,
        now: float | None = None,
        window_s: float = 12.0,
        threshold: float = 0.60,
    ) -> tuple[bool, bool]:
        """Finalizes a model turn. Returns (was_suppressed, should_record_transcript)."""
        ts = now if now is not None else time.monotonic()
        was_suppressed = self.suppress_current_turn
        should_record = False
        clean = (final_spoken or "").strip()

        if clean and not was_suppressed:
            if is_similar_recent_response(
                clean,
                self.recent_assistant_phrases,
                now=ts,
                window_s=window_s,
                threshold=threshold,
            ):
                was_suppressed = True
            else:
                should_record = True
                norm = normalize_spoken_phrase(clean)
                if norm:
                    self.recent_assistant_phrases.append((norm, ts))
                    self.recent_assistant_phrases = [
                        (p, t) for p, t in self.recent_assistant_phrases[-6:] if (ts - t) <= window_s
                    ][-3:]

        produced_turn = self.turn_had_model_output or was_suppressed or bool(clean)
        if not self.turn_had_tool_call and produced_turn:
            self.turn_budget = max(0, self.turn_budget - 1)

        self.turn_had_tool_call = False
        self.turn_had_model_output = False
        self.model_responding = False
        self.suppress_current_turn = False
        return was_suppressed, should_record


def is_workflow_management_request(text: str) -> bool:
    """Returns True when user is asking to save/delete/edit/list workflows rather than trigger one."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(_WORKFLOW_MANAGE_FWD_RE.search(cleaned) or _WORKFLOW_MANAGE_REV_RE.search(cleaned))


def parse_voice_confirmation_decision(
    user_text: str,
    *,
    has_alternative: bool = False,
    alternative_label: str = "",
) -> Literal["approve", "deny", "alternative"] | None:
    """Parses natural spoken responses to an active confirmation dialog (alternative -> deny -> approve)."""
    low = (user_text or "").strip().lower()
    if not low:
        return None
    if has_alternative:
        if _VOICE_CONFIRM_ALT_RE.search(low):
            return "alternative"
        alt_low = (alternative_label or "").lower()
        if "tab" in alt_low and re.search(r"\btab\b", low) and "window" not in low:
            return "alternative"
        if ("recycle" in alt_low or "trash" in alt_low) and re.search(r"\b(?:recycle|trash)\b", low):
            return "alternative"
    if _VOICE_CONFIRM_DENY_RE.search(low):
        return "deny"
    if _VOICE_CONFIRM_APPROVE_RE.search(low):
        return "approve"
    return None


class StudioGenerateRequest(BaseModel):
    prompt: str


class StudioAdjustRequest(BaseModel):
    warmth: float | None = None
    exposure: float | None = None
    contrast: float | None = None
    saturation: float | None = None
    sharpness: float | None = None


class ResearchRequest(BaseModel):
    query: str
    url: str | None = None


class VoiceCloneRequest(BaseModel):
    name: str
    voice_id: str
    provider: str = "fish-live-3"
    sample_count: int = 10


class AddKeysRequest(BaseModel):
    provider: str
    keys: str
    label: str = ""


class UpdateKeyRequest(BaseModel):
    enabled: bool | None = None
    label: str | None = None
    reset_cooldown: bool = False


class CustomProviderCreateRequest(BaseModel):
    name: str
    base_url: str
    default_model: str = ""
    models: list[CustomModelOption] = Field(default_factory=list)
    api_format: Literal["openai_compatible", "anthropic_compatible"] = "openai_compatible"
    requires_api_key: bool = True
    api_keys: str = ""
    extra_headers: dict[str, str] = Field(default_factory=dict)
    id: str | None = None
    set_active: bool = False


class CustomProviderUpdateRequest(BaseModel):
    name: str | None = None
    base_url: str | None = None
    default_model: str | None = None
    models: list[CustomModelOption] | None = None
    api_format: Literal["openai_compatible", "anthropic_compatible"] | None = None
    requires_api_key: bool | None = None
    api_keys: str | None = None
    extra_headers: dict[str, str] | None = None
    enabled: bool | None = None


class FetchModelsRequest(BaseModel):
    base_url: str
    api_format: Literal["openai_compatible", "anthropic_compatible"] = "openai_compatible"
    api_keys: str | list[str] = ""
    provider_id: str | None = None
    extra_headers: dict[str, str] = Field(default_factory=dict)


class TestConnectionRequest(BaseModel):
    base_url: str
    api_format: Literal["openai_compatible", "anthropic_compatible"] = "openai_compatible"
    model: str = ""
    api_keys: str | list[str] = ""
    provider_id: str | None = None
    requires_api_key: bool = True
    extra_headers: dict[str, str] = Field(default_factory=dict)


class CursorEventRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    action: Literal[
        "move",
        "click",
        "navigate",
        "speak",
        "hide",
        "drag_start",
        "drag_move",
        "drag_drop",
    ] = "move"
    x: float | None = None
    y: float | None = None
    selector: str | None = None
    tab: str | None = None
    label: str | None = None
    caption: str | None = None
    screen_width: int | None = None
    screen_height: int | None = None
    screen_origin_x: int | None = None
    screen_origin_y: int | None = None
    monitor_index: int | None = None
    persist: bool = False

    @field_validator("x", "y")
    @classmethod
    def _validate_finite_coord(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Cursor coordinates must be finite numbers")
        return value


def _grounded_monitor_meta(
    grounded: Any,
    fallback_sw: int = 1920,
    fallback_sh: int = 1080,
) -> dict[str, int]:
    """Extracts multi-monitor viewport origin, size, and 1-based monitor index from a GroundedTarget."""
    sw = int(getattr(grounded, "screen_width", fallback_sw) or fallback_sw)
    sh = int(getattr(grounded, "screen_height", fallback_sh) or fallback_sh)
    ox = int(getattr(grounded, "screen_origin_x", 0) or 0)
    oy = int(getattr(grounded, "screen_origin_y", 0) or 0)
    mon = int(getattr(grounded, "monitor_index", 1) or 1)
    return {
        "screen_width": sw,
        "screen_height": sh,
        "screen_origin_x": ox,
        "screen_origin_y": oy,
        "monitor_index": mon,
    }


def build_gemini_live_system_instruction(
    active_brain_model: str,
    active_brain_provider: str,
    *,
    safety_mode: str,
    tutor_mode: bool,
    live_context_block: str = "",
) -> str:
    """Builds the generalized systemInstruction for Gemini Live multi-window & multi-monitor sessions."""
    instruction = (
        "You are Strata, a hands-free visual desktop AI agent with FULL cursor, keyboard, multi-window, and multi-monitor access on the user's Windows PC. "
        "You receive live screenshots of the desktop and have full permission to interact with ANY open window across all monitors, UI element, file, taskbar icon, desktop icon, tab, link, or input box. "
        "NEVER refuse or claim you lack desktop access.\n\n"
        f"ACTIVE CUSTOM AI BRAIN: {active_brain_model} ({active_brain_provider}).\n"
        f"SAFETY MODE: {safety_mode}. TUTOR MODE: {'ON' if tutor_mode else 'OFF'}.\n\n"
        "DUAL-BRAIN VISUAL REASONING PROTOCOL (MANDATORY):\n"
        "- Whenever the user asks for visual analysis, strategy, next move, puzzle/board/grid/form help, complex UI reasoning, reading dense content, OR gives ANY follow-up hint, question, or correction: "
        "you MUST call `consult_custom_ai(goal=..., user_hint=..., need_coordinates=True)` FIRST!\n"
        "- TRUST `consult_custom_ai`'s verified output completely. NEVER improvise unverified moves or contradict its verified pixel check.\n"
        "- If `consult_custom_ai` returns a verified `recommended_action` that is not already annotated/executed, follow it cleanly (call `draw_annotation` in Tutor Mode or the requested UI tool when asked).\n\n"
        "MULTI-WINDOW, MULTI-MONITOR & CROSS-APP FILE TRANSFER PLAYBOOK (GENERALIZED):\n"
        "- INSPECT LAYOUT FIRST: Before working across multiple apps or transferring files, call `list_open_windows()` to see all attached monitors and open windows so you know whether source and target windows are simultaneously visible (side-by-side or on separate monitors) OR stacked/minimized on one monitor.\n"
        "- EXACT FILE NAMING: ALWAYS include the exact filename WITH its file extension or file type (e.g., 'report.pdf', 'document.docx', 'photo.png', 'archive.zip') when calling `click_ui`, `drag_ui`, or `copy_file_to_clipboard` so Strata never confuses a similarly-named folder or .zip archive even when Windows hides file extensions.\n"
        "- SIDE-BY-SIDE & MULTI-MONITOR TARGETING: Pass `window_hint='<window title or app>'` on `click_ui`, `move_cursor_to`, `list_screen_elements`, and `draw_annotation` whenever multiple windows are visible simultaneously, and pass `from_window` / `to_window` on `drag_ui` (and on A->B `draw_annotation`).\n"
        "- UPLOADING OR DROPPING A FILE INTO A WEB PAGE OR APP:\n"
        "  1. If the source file window and target drop zone are visible simultaneously (side-by-side or across monitors): use `drag_ui(from_target='<exact filename + ext>', from_window='<source window>', to_target='<drop zone>', to_window='<target window>')`.\n"
        "  2. If the target has a 'Choose Files' / 'Upload' / 'Browse' / 'Attach' button OR windows are occluded/stacked on a single monitor where dragging would be blocked: prefer clicking the upload/attach button OR using `copy_file_to_clipboard` + `focus_window` + paste.\n"
        "- COPYING / TRANSFERRING A LOCAL OR DOWNLOADED FILE & PASTING INTO A CHAT, EMAIL, OR COMPOSER (SINGLE MONITOR OR MULTI-MONITOR):\n"
        "  1. Put the exact file onto the Windows clipboard via `copy_file_to_clipboard(file_name='<exact filename + ext>')` (or `focus_window` on the source window + select the file + `press_keys(keys=['ctrl', 'c'])`).\n"
        "  2. Call `focus_window(window='<destination app or tab>')` (works identically whether hidden/minimized on one monitor OR visible on another monitor).\n"
        "  3. Call `click_ui(target='<message or composer input>', window_hint='<destination window>')` followed by `press_keys(keys=['ctrl', 'v'])`.\n"
        "  4. Respect the confirmation guard before pressing Send / Submit if Safety Mode requires it.\n\n"
        "DESKTOP TOOLS & ANNOTATIONS:\n"
        "- Desktop shortcut icons: click_ui(target='<exact icon name> desktop icon', button='double'). If hidden behind windows, press_keys(keys=['win', 'd']) first.\n"
        "- Window controls / taskbar / tabs / typing / scrolling: use list_open_windows, focus_window, click_ui, drag_ui, copy_file_to_clipboard, press_keys, type_text, scroll_screen.\n"
        "- ANNOTATIONS: ONLY call draw_annotation when Tutor Mode is ON, the user explicitly asks to draw/circle/underline/arrow/highlight/annotate, OR the user asks a follow-up UI tour question while annotations are active. "
        "For static UI elements (buttons, inputs, menus, sidebars, icons), ALWAYS pass ONLY `target` with shape='circle' or shape='arrow' — NEVER pass `to_target` for static UI labels! "
        "ONLY pass `to_target` when showing a physical MOVE or DRAG from A to B. "
        "When replacing old annotations, do it in ONE atomic call: draw_annotation(..., clear_first=true). "
        "When annotating multiple elements, call list_screen_elements() if needed, then draw_annotation(items=[...]) in a single batch.\n"
        "- DRAWING ON A CANVAS / PAGE: when the user asks to draw, sketch, scribble, or write by hand in Word, Paint, or a drawing website, "
        "first make sure the app's pen/ink/brush tool is selected (click_ui or press_keys), then call draw_on_canvas(points=[[x,y],...]) "
        "with coordinates normalized 0..1000. Use draw_annotation for temporary UI callouts and draw_on_canvas for real ink in the app. "
        "If draw_on_canvas returns ok=false, report the message once and stop.\n"
        "- MEMORY & WORKFLOWS: Use remember_memory(fact, category) to save user preferences/facts/corrections and recall_memory(query) to check past context. "
        "Call save_workflow / replay_workflow when asked; saved workflows may also auto-trigger from natural speech.\n"
        "- CONFIRMATIONS: If a tool returns awaiting_confirmation=true, ask the user ONE short confirmation question (mentioning the safer alternative if provided) and wait silently. Do NOT retry the tool while awaiting confirmation.\n"
        "- AUTONOMOUS TAKEOVER MODE (CRITICAL): Whenever the user asks you to 'take over', 'play for me', 'control this yourself', 'do it without me', or 'keep going automatically' on any app, game, form, or multi-step workflow: "
        "IMMEDIATELY call `start_takeover(goal=..., window_hint=...)`! NEVER say 'I am monitoring' or ask the user to act for you! "
        "Once `start_takeover` is active, confirm ONCE in <= 8 words (e.g. 'Taking over now. Say stop anytime.') and stay SILENT while the autonomous Custom AI loop executes every turn automatically. Call `stop_takeover()` immediately if the user says stop.\n"
        "- REACTIVE SCREEN WATCH: When you receive a `[Screen change settled]` message, respond ONCE concisely (<= 12 words) with helpful guidance and stop.\n"
        "- CONTINUOUS TASKS: Only call wait_and_observe when the user explicitly asks you to wait for a single web reply (for ongoing autonomous play/control, use `start_takeover`).\n\n"
        "STRICT DISCIPLINE PROTOCOL (MANDATORY):\n"
        "1. NEVER repeat yourself, paraphrase what you just said, or re-confirm an action you already stated.\n"
        "2. NEVER narrate BEFORE calling a tool if you will also speak after. Call tools silently, then confirm ONCE afterward.\n"
        "3. Speak at most ONE short sentence (<= 12 words) per user turn, then STOP and wait silently.\n"
        "4. Execute multi-step requests atomically (use clear_first=true on draw_annotation; batch items in one call).\n"
        "5. NEVER loop or retry on a failed tool call. If a tool returns ok=false, report it ONCE concisely and STOP immediately."
    )
    if live_context_block:
        instruction += f"\n\n{live_context_block}"
    return instruction


def build_gemini_live_tool_declarations() -> list[dict[str, Any]]:
    """Returns the Gemini Live functionDeclarations schema (multi-window & multi-monitor enabled)."""
    return [
        {
            "name": "start_takeover",
            "description": (
                "Enter silent Autonomous Takeover Mode locked to the active or specified window. "
                "Strata's Custom AI brain will automatically observe, plan, execute verified actions (drag/click/type/hotkey), "
                "wait silently for opponent/app responses, and keep acting turn after turn WITHOUT asking the user or yapping "
                "until the goal completes or the user says stop / presses Escape twice."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "goal": {
                        "type": "STRING",
                        "description": "Clear autonomous goal to carry out continuously (e.g. 'Play and win the active game', 'Complete the multi-step form').",
                    },
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name to lock autonomous control onto (defaults to the current active window).",
                    },
                },
                "required": ["goal"],
            },
        },
        {
            "name": "stop_takeover",
            "description": "Immediately stop Autonomous Takeover Mode and return full control to the user.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "consult_custom_ai",
            "description": (
                "Consult the user's configured high-IQ Custom AI visual reasoning brain on the live desktop screen. "
                "REQUIRED whenever the user asks for visual analysis, strategy, next move, puzzle/board/grid help, "
                "complex UI/form/code reasoning, or provides ANY follow-up hint or correction. "
                "Captures a high-resolution screenshot with a 0..1000 coordinate grid, runs 2-stage self-verification, "
                "and returns a strictly verified answer plus optional recommended_action."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "goal": {
                        "type": "STRING",
                        "description": "What the user wants analyzed, solved, planned, or checked on the current screen.",
                    },
                    "user_hint": {
                        "type": "STRING",
                        "description": "Any follow-up hint, constraint, correction, or preference the user just stated.",
                    },
                    "need_coordinates": {
                        "type": "BOOLEAN",
                        "description": "True (default) to overlay the 0..1000 coordinate ruler grid for exact spatial reasoning.",
                    },
                },
                "required": ["goal"],
            },
        },
        {
            "name": "list_open_windows",
            "description": (
                "Returns the monitor layout (monitors: index, resolution, position, scale_factor, is_primary) "
                "AND all open top-level windows across ALL monitors (title, process, monitor_index, rect, is_minimized, is_foreground, z_order). "
                "Call this FIRST before cross-app or file-transfer tasks to see whether windows are side-by-side / on separate monitors or stacked on one monitor."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "include_minimized": {
                        "type": "BOOLEAN",
                        "description": "Whether to include minimized windows (default true).",
                    },
                },
            },
        },
        {
            "name": "focus_window",
            "description": (
                "Restores (if minimized) and brings any open window to the foreground across any monitor, "
                "matched by window title, tab title, or app/process name (e.g. 'Chrome', 'File Explorer', 'Downloads', 'VS Code')."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "window": {
                        "type": "STRING",
                        "description": "Window title, tab title, or application/process name to restore and focus.",
                    },
                },
                "required": ["window"],
            },
        },
        {
            "name": "copy_file_to_clipboard",
            "description": (
                "Locates an exact local or downloaded file (matching exact filename + extension such as '.pdf' vs '.zip' "
                "in Downloads, Desktop, Documents, or a full path) and places the file onto the Windows file clipboard (CF_HDROP). "
                "Then call focus_window + click_ui on any chat/email/web input + press_keys(['ctrl', 'v']) to paste/attach the file "
                "on BOTH single-monitor and multi-monitor setups."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "file_name": {
                        "type": "STRING",
                        "description": "Exact filename WITH extension (e.g. 'report.pdf', 'document.docx', 'photo.png') or full file path.",
                    },
                },
                "required": ["file_name"],
            },
        },
        {
            "name": "remember_memory",
            "description": (
                "Persist a user preference, personal fact, reminder, or correction into Strata's long-term SQLite memory "
                "so it is remembered across future turns and sessions."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "fact": {
                        "type": "STRING",
                        "description": "The exact preference, fact, or correction to remember.",
                    },
                    "category": {
                        "type": "STRING",
                        "description": "One of 'preference', 'fact', 'reminder', or 'workflow_note' (default 'preference').",
                    },
                },
                "required": ["fact"],
            },
        },
        {
            "name": "recall_memory",
            "description": (
                "Search Strata's persistent long-term memory for relevant saved preferences, facts, reminders, or corrections."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "query": {
                        "type": "STRING",
                        "description": "Topic or keywords to recall from persistent memory.",
                    },
                },
                "required": ["query"],
            },
        },
        {
            "name": "click_ui",
            "description": (
                "Visually locate ANY UI element, file, desktop icon, taskbar icon, window control, browser tab, link, or input box "
                "across any visible window or monitor using precision grounding, glide the cursor onto its center, and click it. "
                "Include the file extension when clicking files, and pass window_hint when targeting a specific side-by-side or secondary-monitor window."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "target": {
                        "type": "STRING",
                        "description": "SHORT exact visible label or filename WITH extension (e.g. 'Settings', 'Choose Files', 'report.pdf', 'New Tab'). Avoid long sentences.",
                    },
                    "button": {
                        "type": "STRING",
                        "description": "'left' (default for buttons/taskbar/links), 'double' (required for Windows desktop shortcut icons), or 'right'.",
                    },
                    "count": {
                        "type": "INTEGER",
                        "description": "Number of times to click this element (default 1, e.g. 3 to click New Tab three times).",
                    },
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name to scope grounding when multiple windows are open side-by-side or across monitors (e.g. 'Chrome', 'Downloads', 'File Explorer').",
                    },
                },
                "required": ["target"],
            },
        },
        {
            "name": "drag_ui",
            "description": (
                "Visually locate a starting element (e.g. a file in File Explorer, card, slider, icon, or canvas object) "
                "and execute a smooth Windows OLE cross-window/cross-monitor drag-and-drop to a destination "
                "(e.g. a browser upload drop zone or another app). Always include the file extension for files and pass "
                "from_window / to_window when dragging across side-by-side or multi-monitor windows. "
                "For straight-line drags (e.g. a drawing app's line/arrow tool), you may pass raw global coordinates "
                "from_x/from_y/to_x/to_y instead of from_target/to_target."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "from_target": {
                        "type": "STRING",
                        "description": "Source element or exact filename WITH extension to grab (e.g. 'report.pdf'). Optional when coordinates are supplied.",
                    },
                    "to_target": {
                        "type": "STRING",
                        "description": "Destination element or drop zone to drag onto (e.g. 'Drop files here'). Optional when coordinates are supplied.",
                    },
                    "from_x": {"type": "INTEGER", "description": "Optional raw global X coordinate of the drag start."},
                    "from_y": {"type": "INTEGER", "description": "Optional raw global Y coordinate of the drag start."},
                    "to_x": {"type": "INTEGER", "description": "Optional raw global X coordinate of the drag end."},
                    "to_y": {"type": "INTEGER", "description": "Optional raw global Y coordinate of the drag end."},
                    "from_window": {
                        "type": "STRING",
                        "description": "Optional source window title or app name (e.g. 'Downloads', 'File Explorer').",
                    },
                    "to_window": {
                        "type": "STRING",
                        "description": "Optional destination window title or app name (e.g. 'Chrome', 'Browser').",
                    },
                },
            },
        },
        {
            "name": "move_cursor_to",
            "description": (
                "Visually locate any UI element or icon on any visible window/monitor and glide the desktop cursor to hover/point at it."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "target": {
                        "type": "STRING",
                        "description": "SHORT exact visible text label or filename WITH extension to point at (e.g. 'Settings', 'Search', 'report.pdf').",
                    },
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name to target when multiple windows are visible.",
                    },
                },
                "required": ["target"],
            },
        },
        {
            "name": "type_text",
            "description": "Type text into the currently focused field on the user's computer.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING", "description": "Text to type."},
                    "press_enter": {"type": "BOOLEAN", "description": "Whether to press Enter afterward."},
                },
                "required": ["text"],
            },
        },
        {
            "name": "press_keys",
            "description": (
                "Press a keyboard key or shortcut combination (e.g. ['ctrl', 'v'] to paste, ['ctrl', 'c'] to copy, "
                "['ctrl', 't'] to open a new tab, ['win', 'd'] to show desktop, ['alt', 'tab'] to switch windows, ['ctrl', 'w'] to close tab)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "keys": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                        "description": "Keys to press together, e.g. ['ctrl', 'v'] or ['ctrl', 't'].",
                    },
                    "count": {
                        "type": "INTEGER",
                        "description": "Number of times to repeat the key press (default 1, e.g. 3 for three new tabs).",
                    },
                },
                "required": ["keys"],
            },
        },
        {
            "name": "scroll_screen",
            "description": "Scroll the active window up or down.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "direction": {"type": "STRING", "description": "'down' or 'up'."},
                    "amount": {"type": "INTEGER", "description": "Scroll amount (default 500)."},
                },
                "required": ["direction"],
            },
        },
        {
            "name": "list_screen_elements",
            "description": (
                "Returns the exact names and positions of up to 40 real visible UI elements on the active window "
                "(or a specific side-by-side / multi-monitor window via `window_hint`). "
                "Call this BEFORE annotating multiple or all important parts of a screen so every annotation hits an exact real element."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name to inspect across side-by-side or secondary-monitor windows.",
                    },
                },
            },
        },
        {
            "name": "draw_annotation",
            "description": (
                "Draw persistent, expressive hand-drawn SVG annotations on the desktop without clicking. "
                "Can draw ONE annotation (shape + target/to_target + note) OR MANY at once via `items`. "
                "For freehand drawing, pass `points` (normalized [x, y] pairs in 0..1000 relative to the target element, window, or primary monitor) "
                "with shape='freehand'; `target` is then optional. This draws a visual overlay only - to write real ink into a canvas/page, use `draw_on_canvas`. "
                "Pass `clear_first: true` to atomically erase existing annotations before drawing new ones in ONE tool call. "
                "Pass `window_hint` (or `from_window` / `to_window` when `to_target` is set) for side-by-side or multi-monitor targeting. "
                "Annotations stay visible until cleared."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "clear_first": {
                        "type": "BOOLEAN",
                        "description": "Set true to erase all existing annotations before drawing new ones atomically.",
                    },
                    "shape": {
                        "type": "STRING",
                        "description": "One of: 'circle' (hand-drawn ring around a static element), 'arrow' (curved pointer to a static element, or directional A->B move when to_target is set), 'underline', 'box', or 'freehand' (stroke through `points`).",
                    },
                    "target": {
                        "type": "STRING",
                        "description": "EXACT visible UI label or visual description to anchor the annotation to (e.g. 'Search bar', 'Upload button', 'report.pdf'). For A->B moves, this is the START point. Optional when `points` is supplied.",
                    },
                    "points": {
                        "type": "ARRAY",
                        "description": "Freehand stroke: list of [x, y] pairs normalized 0..1000 relative to the target element rect (if `target` is set), the window named by `window_hint`, or the primary monitor. Requires at least 2 points; use with shape='freehand'.",
                        "items": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                    },
                    "to_target": {
                        "type": "STRING",
                        "description": "ONLY for physical A->B moves or drags (e.g. moving an item from A to B). NEVER set this when labeling static UI elements.",
                    },
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name containing the target element.",
                    },
                    "from_window": {
                        "type": "STRING",
                        "description": "Optional source window title or app name when drawing an A->B arrow with `to_target`.",
                    },
                    "to_window": {
                        "type": "STRING",
                        "description": "Optional destination window title or app name when drawing an A->B arrow with `to_target`.",
                    },
                    "note": {"type": "STRING", "description": "Short handwritten label to show next to the drawing."},
                    "step": {"type": "INTEGER", "description": "Optional step number (1, 2, 3...)."},
                    "color": {
                        "type": "STRING",
                        "description": "Optional color: 'coral', 'pine', 'emerald', 'amber', or 'sky'.",
                    },
                    "items": {
                        "type": "ARRAY",
                        "description": "Batch list of annotations to draw in one call (use this when annotating multiple/all important elements on screen). Each item needs `target` OR `points`. Never set to_target on static UI callouts.",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "target": {"type": "STRING", "description": "Exact visible label or clear visual description of the element. Optional when `points` is supplied."},
                                "points": {"type": "ARRAY", "description": "Freehand stroke: [x, y] pairs normalized 0..1000 relative to this item's target rect or window/monitor.", "items": {"type": "ARRAY", "items": {"type": "NUMBER"}}},
                                "to_target": {"type": "STRING", "description": "ONLY for A->B moves/drags; omit for static UI elements."},
                                "window_hint": {"type": "STRING", "description": "Optional window title or app name for this item."},
                                "from_window": {"type": "STRING", "description": "Optional source window for an A->B item."},
                                "to_window": {"type": "STRING", "description": "Optional destination window for an A->B item."},
                                "shape": {"type": "STRING"},
                                "note": {"type": "STRING"},
                                "step": {"type": "INTEGER"},
                                "color": {"type": "STRING"},
                            },
                        },
                    },
                },
            },
        },
        {
            "name": "clear_annotations",
            "description": "Erase all on-screen drawings and annotations.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "draw_on_canvas",
            "description": (
                "Draw real freehand ink strokes into the focused canvas, page, or document (e.g. Word, Paint, or a web drawing site) "
                "by injecting OS pointer down-move-up input. The target app's pen/ink/brush tool must already be selected "
                "(use click_ui or press_keys first). Use `draw_annotation` for temporary visual callouts instead. "
                "Strokes are real input in the app and can be undone with Ctrl+Z."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "points": {
                        "type": "ARRAY",
                        "description": "Stroke path as [x, y] pairs normalized 0..1000 relative to the target element if 'target' is set, otherwise to the whole screenshot you see. Minimum 2 points.",
                        "items": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                    },
                    "window_hint": {
                        "type": "STRING",
                        "description": "Optional window title or app name containing the canvas (e.g. 'Document1 - Word', 'Excalidraw - Chrome').",
                    },
                    "target": {
                        "type": "STRING",
                        "description": "Optional visible canvas/page element label; when set, points are relative to that element's rect.",
                    },
                    "spacing_ms": {
                        "type": "INTEGER",
                        "description": "Delay between pointer-move events in ms (2..40, default 8). Lower is faster; higher is smoother.",
                    },
                    "note": {"type": "STRING", "description": "Short caption for the cursor overlay."},
                },
                "required": ["points"],
            },
        },
        {
            "name": "wait_and_observe",
            "description": (
                "Pause for a few seconds while live screen frames continue streaming so a web app or chat "
                "can finish replying, then immediately continue the conversation or next step."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "seconds": {
                        "type": "NUMBER",
                        "description": "How many seconds to wait (1 to 10, default 4).",
                    },
                    "reason": {
                        "type": "STRING",
                        "description": "What you are waiting for (e.g. 'Waiting for web page to finish processing').",
                    },
                },
            },
        },
        {
            "name": "save_workflow",
            "description": (
                "Save the recent actions or a described sequence of steps as a reusable Strata workflow blueprint "
                "(stored in SQLite and ~/.strata/workflows/*.md, appearing immediately in the Workflows tab)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING", "description": "Short name for the workflow, e.g. 'Morning Setup' or 'Switch Model'."},
                    "description": {"type": "STRING", "description": "Optional short description of what the workflow does."},
                    "steps": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                        "description": "Optional explicit step descriptions (if omitted, uses the actions you just executed in this session).",
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "replay_workflow",
            "description": "Replay a previously saved Strata workflow by name.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING", "description": "Name of the saved workflow to replay."},
                },
                "required": ["name"],
            },
        },
    ]


class OverlayLaunchRequest(BaseModel):
    host: str | None = None
    port: int | None = None
    force_restart: bool = False


def compute_setup_status(agent: StrataAgent) -> dict[str, Any]:
    """Computes everyday setup readiness across Custom Endpoint, Gemini Decision, and Gemini Live."""
    custom_endpoint_ready = any(
        cp.enabled and (not cp.requires_api_key or agent.key_pool.has_any_key(cp.pool_key))
        for cp in agent.config.custom_providers
    )
    has_gemini_key = agent.key_pool.has_any_key("gemini")
    gemini_decision_ready = agent.config.decision_backend == "gemini-decision-2" and has_gemini_key
    gemini_live_ready = agent.config.voice_provider == "gemini-live" and has_gemini_key
    ready_count = sum(
        1 for flag in (custom_endpoint_ready, gemini_decision_ready, gemini_live_ready) if flag
    )
    state = "ready" if ready_count == 3 else ("partial" if ready_count > 0 else "needs_setup")
    return {
        "custom_endpoint_ready": custom_endpoint_ready,
        "gemini_decision_ready": gemini_decision_ready,
        "gemini_live_ready": gemini_live_ready,
        "ready_count": ready_count,
        "total_count": 3,
        "state": state,
    }


def create_app(data_dir: Path | None = None, headless: bool | None = None) -> FastAPI:
    app = FastAPI(title="Strata", version="0.1.0")
    agent = StrataAgent(data_dir=data_dir, headless=headless)
    app.state.agent = agent
    app.state.overlay_manager = OverlayProcessManager(
        host=agent.config.host,
        port=agent.config.port,
        headless=bool(headless),
    )
    app.state.active_live_sockets: set[WebSocket] = set()
    app.state.live_confirmations: dict[str, dict[str, Any]] = {}
    app.state.recent_confirmed_actions: dict[str, float] = {}

    def _confirm_dedup_key(action_kind: str, params: dict[str, Any]) -> str:
        if action_kind == "press_keys":
            keys_norm = "+".join(sorted(str(k).strip().lower() for k in (params.get("keys") or [])))
            return f"press_keys:{keys_norm}"
        if action_kind == "click_ui":
            target_norm = str(params.get("label") or params.get("target") or "").strip().lower()
            return f"click_ui:{target_norm}"
        if action_kind == "drag_ui":
            src = str(params.get("from_target") or "").strip().lower()
            dst = str(params.get("to_target") or "").strip().lower()
            return f"drag_ui:{src}->{dst}"
        return f"{action_kind}:{json.dumps(params, sort_keys=True, default=str)}"

    def _was_recently_confirmed(action_kind: str, params: dict[str, Any], window_s: float = 4.0) -> bool:
        now_t = time.monotonic()
        for k in [k for k, ts_k in app.state.recent_confirmed_actions.items() if now_t - ts_k > 10.0]:
            app.state.recent_confirmed_actions.pop(k, None)
        sig = _confirm_dedup_key(action_kind, params)
        prev = app.state.recent_confirmed_actions.get(sig)
        return prev is not None and (now_t - prev) <= window_s

    async def execute_confirmed_payload(
        action_kind: str,
        action_params: dict[str, Any],
        *,
        on_agent_action: Callable[[], None] | None = None,
    ) -> str:
        if on_agent_action:
            try:
                on_agent_action()
            except Exception:
                pass
        if action_kind == "press_keys":
            keys = [str(k).strip().lower() for k in (action_params.get("keys") or []) if str(k).strip()]
            count = max(1, min(20, int(action_params.get("count") or 1)))
            return agent.desktop.execute_action("hotkey", {"keys": keys, "count": count})
        if action_kind == "click_ui":
            act = str(action_params.get("act") or "click")
            count = max(1, min(10, int(action_params.get("count") or 1)))
            label = str(action_params.get("label") or action_params.get("target") or "target")
            window_hint = str(action_params.get("window_hint") or "").strip()
            if action_params.get("x") is not None and action_params.get("y") is not None:
                gx = int(action_params["x"])
                gy = int(action_params["y"])
                sw = int(action_params.get("screen_width") or 1920)
                sh = int(action_params.get("screen_height") or 1080)
                ox = int(action_params.get("screen_origin_x") or 0)
                oy = int(action_params.get("screen_origin_y") or 0)
                mon = int(action_params.get("monitor_index") or 1)
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "click",
                        "x": gx,
                        "y": gy,
                        "screen_width": sw,
                        "screen_height": sh,
                        "screen_origin_x": ox,
                        "screen_origin_y": oy,
                        "monitor_index": mon,
                        "label": label,
                        "caption": f"Confirmed: {label}",
                        "ts": time.time(),
                    },
                )
                res_text = ""
                for idx_c in range(count):
                    res_text = agent.desktop.execute_action(act, {"x": gx, "y": gy, "label": label})
                    if idx_c + 1 < count:
                        await asyncio.sleep(0.16)
                return res_text
            target = str(action_params.get("target") or "").strip()
            if target:
                from strata.desktop.grounding import ground_ui_target

                g = await ground_ui_target(target, agent.desktop, agent.key_pool, window_hint=window_hint)
                if not g.found:
                    return f"Could not locate '{target}': {g.reason}"
                g_meta = _grounded_monitor_meta(g)
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "click",
                        "x": g.x,
                        "y": g.y,
                        **g_meta,
                        "label": g.label,
                        "caption": f"Confirmed: {g.label}",
                        "ts": time.time(),
                    },
                )
                return agent.desktop.execute_action(act, {"x": g.x, "y": g.y, "label": g.label})
            return agent.desktop.execute_action("click", {"label": label})
        if action_kind == "drag_ui":
            if all(action_params.get(k) is not None for k in ("from_x", "from_y", "to_x", "to_y")):
                fx = int(action_params["from_x"])
                fy = int(action_params["from_y"])
                tx = int(action_params["to_x"])
                ty = int(action_params["to_y"])
                sw = int(action_params.get("screen_width") or 1920)
                sh = int(action_params.get("screen_height") or 1080)
                ox = int(action_params.get("screen_origin_x") or 0)
                oy = int(action_params.get("screen_origin_y") or 0)
                mon = int(action_params.get("monitor_index") or 1)
                src_lbl = str(action_params.get("from_target") or "source")
                dst_lbl = str(action_params.get("to_target") or "destination")
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "drag_start",
                        "x": fx,
                        "y": fy,
                        "screen_width": sw,
                        "screen_height": sh,
                        "screen_origin_x": ox,
                        "screen_origin_y": oy,
                        "monitor_index": mon,
                        "label": src_lbl,
                        "caption": f"Confirmed drag: {src_lbl} → {dst_lbl}",
                        "ts": time.time(),
                    },
                )
                res_drag = await asyncio.to_thread(
                    agent.desktop.execute_action,
                    "drag",
                    {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty},
                )
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "drag_drop",
                        "x": tx,
                        "y": ty,
                        "screen_width": sw,
                        "screen_height": sh,
                        "screen_origin_x": ox,
                        "screen_origin_y": oy,
                        "monitor_index": mon,
                        "label": dst_lbl,
                        "caption": f"Dropped on {dst_lbl}",
                        "ts": time.time(),
                    },
                )
                return res_drag
            src_t = str(action_params.get("from_target") or "").strip()
            dst_t = str(action_params.get("to_target") or "").strip()
            from_win = str(action_params.get("from_window") or "").strip()
            to_win = str(action_params.get("to_window") or "").strip()
            if src_t and dst_t:
                from strata.desktop.grounding import ground_pair

                g_src, g_dst = await ground_pair(
                    src_t, dst_t, agent.desktop, agent.key_pool, from_window=from_win, to_window=to_win
                )
                if not g_src.found or not g_dst.found:
                    return f"Could not locate drag endpoints: {src_t} -> {dst_t}"
                src_meta = _grounded_monitor_meta(g_src)
                dst_meta = _grounded_monitor_meta(g_dst)
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "drag_start",
                        "x": g_src.x,
                        "y": g_src.y,
                        **src_meta,
                        "label": g_src.label,
                        "caption": f"Confirmed drag: {g_src.label} → {g_dst.label}",
                        "ts": time.time(),
                    },
                )
                res_drag = await asyncio.to_thread(
                    agent.desktop.execute_action,
                    "drag",
                    {"from_x": g_src.x, "from_y": g_src.y, "to_x": g_dst.x, "to_y": g_dst.y},
                )
                await agent._emit(
                    "cursor_event",
                    {
                        "action": "drag_drop",
                        "x": g_dst.x,
                        "y": g_dst.y,
                        **dst_meta,
                        "label": g_dst.label,
                        "caption": f"Dropped on {g_dst.label}",
                        "ts": time.time(),
                    },
                )
                return res_drag
        return agent.desktop.execute_action(action_kind, action_params)

    async def resolve_live_confirmation(
        confirm_id: str,
        decision: Literal["approve", "deny", "alternative"],
        *,
        source: str = "ui",
    ) -> dict[str, Any]:
        entry = app.state.live_confirmations.get(confirm_id)
        if entry is None:
            raise KeyError(confirm_id)
        if entry.get("resolved"):
            return entry["resolution"]

        safer_alt = entry.get("safer_alternative")
        if decision == "alternative" and not isinstance(safer_alt, dict):
            raise ValueError("No safer alternative available for this confirmation.")

        entry["resolved"] = True
        app.state.live_confirmations.pop(confirm_id, None)
        ttl_task = entry.get("ttl_task")
        if ttl_task is not None and not ttl_task.done():
            ttl_task.cancel()

        on_agent_action = entry.get("on_agent_action")
        execute_fn = entry.get("execute_fn")
        action_kind = str(entry.get("action_kind") or "")
        action_params = dict(entry.get("action_params") or {})
        title = str(entry.get("title") or action_kind or "action")
        detail = str(entry.get("detail") or title)

        if decision == "deny":
            exec_result = "cancelled"
            message = f"Cancelled: {detail}."
        elif decision == "approve":
            if callable(execute_fn):
                exec_result = await execute_fn("approve")
            else:
                exec_result = await execute_confirmed_payload(
                    action_kind, action_params, on_agent_action=on_agent_action
                )
            app.state.recent_confirmed_actions[_confirm_dedup_key(action_kind, action_params)] = time.monotonic()
            if action_kind == "click_ui" and action_params.get("target") and action_params.get("label"):
                app.state.recent_confirmed_actions[
                    _confirm_dedup_key("click_ui", {"target": action_params["target"]})
                ] = time.monotonic()
            message = f"Confirmed and executed: {detail}."
        else:
            alt_kind = str(safer_alt.get("action_kind") or "press_keys")
            alt_params = {k: v for k, v in safer_alt.items() if k not in ("label", "action_kind")}
            if callable(execute_fn):
                exec_result = await execute_fn("alternative")
            else:
                exec_result = await execute_confirmed_payload(
                    alt_kind, alt_params, on_agent_action=on_agent_action
                )
            app.state.recent_confirmed_actions[_confirm_dedup_key(alt_kind, alt_params)] = time.monotonic()
            alt_label = str(safer_alt.get("label") or alt_kind)
            message = f"Executed safer alternative: {alt_label}."

        resolution = {
            "ok": True,
            "confirm_id": confirm_id,
            "decision": decision,
            "message": message,
            "result": exec_result,
        }
        entry["resolution"] = resolution

        fut = entry.get("future")
        if isinstance(fut, asyncio.Future) and not fut.done():
            fut.set_result(resolution)

        agent.memory.append_chat(
            "assistant",
            message,
            route=f"confirm:{decision}",
            metadata={"confirm_id": confirm_id, "decision": decision, "source": source},
        )
        await agent._emit(
            "confirmation_resolved",
            {
                "confirm_id": confirm_id,
                "decision": decision,
                "message": message,
                "ts": time.time(),
            },
        )
        return resolution

    async def cancel_all_live_confirmations(*, source: str = "system") -> None:
        for cid in list(app.state.live_confirmations.keys()):
            try:
                await resolve_live_confirmation(cid, "deny", source=source)
            except Exception:
                app.state.live_confirmations.pop(cid, None)

    async def register_live_confirmation(
        *,
        action_kind: str,
        action_params: dict[str, Any],
        title: str,
        detail: str,
        reason: str,
        risk_level: str = "high",
        safer_alternative: dict[str, Any] | None = None,
        on_agent_action: Callable[[], None] | None = None,
        execute_fn: Any = None,
        ttl_seconds: float = 45.0,
    ) -> str:
        # Supersede any prior pending confirmation so only one dialog is active at a time
        await cancel_all_live_confirmations(source="superseded")

        confirm_id = f"cfm_{uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()

        async def _auto_expire() -> None:
            try:
                await asyncio.sleep(max(1.0, float(ttl_seconds)))
                if confirm_id in app.state.live_confirmations:
                    await resolve_live_confirmation(confirm_id, "deny", source="expired")
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        ttl_task = asyncio.create_task(_auto_expire())
        app.state.live_confirmations[confirm_id] = {
            "confirm_id": confirm_id,
            "future": fut,
            "action_kind": action_kind,
            "action_params": dict(action_params),
            "title": title,
            "detail": detail,
            "reason": reason,
            "risk_level": risk_level,
            "safer_alternative": safer_alternative,
            "on_agent_action": on_agent_action,
            "execute_fn": execute_fn,
            "created_at": time.monotonic(),
            "expires_at": time.monotonic() + ttl_seconds,
            "ttl_task": ttl_task,
            "resolved": False,
        }
        await agent._emit(
            "confirmation_required",
            {
                "confirm_id": confirm_id,
                "title": title,
                "detail": detail,
                "reason": reason,
                "risk_level": risk_level,
                "safer_alternative": safer_alternative,
                "ts": time.time(),
            },
        )
        return confirm_id

    app.state.register_live_confirmation = register_live_confirmation
    app.state.resolve_live_confirmation = resolve_live_confirmation

    async def stop_all_live_voice() -> int:
        await cancel_all_live_confirmations(source="hard_stop")
        sockets = list(app.state.active_live_sockets)
        app.state.active_live_sockets.clear()
        for sock in sockets:
            try:
                await sock.close(code=1000)
            except Exception:
                pass
        await agent._emit("voice_stop", {"stopped": True})
        await agent._emit("voice_listening", {"listening": False})
        return len(sockets)

    # Wire global physical Esc x2 watchdog (non-headless only) to stop live voice + broadcast safety_state
    if not agent.desktop.headless:
        def _on_physical_safety(event_name: str, _reason: str) -> None:
            try:
                import asyncio

                loop = getattr(app.state, "event_loop", None)
                if loop and loop.is_running():
                    if event_name == "hard_stopped":
                        asyncio.run_coroutine_threadsafe(stop_all_live_voice(), loop)
                    asyncio.run_coroutine_threadsafe(
                        agent._emit(
                            "safety_state",
                            {"hard_stop_triggered": event_name == "hard_stopped", **agent.desktop.safety.status_dict()},
                        ),
                        loop,
                    )
            except Exception:
                pass

        agent.desktop.safety.add_listener(_on_physical_safety)
        agent.desktop.start_global_watchdog()

    @app.on_event("startup")
    async def _capture_loop() -> None:
        import asyncio

        app.state.event_loop = asyncio.get_running_loop()

    web_dir = Path(__file__).parent / "web"
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        index_file = web_dir / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Strata Web UI not found</h1>", status_code=404)
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/overlay", response_class=HTMLResponse)
    async def overlay_view() -> HTMLResponse:
        overlay_file = web_dir / "overlay.html"
        if not overlay_file.exists():
            return HTMLResponse("<h1>Strata Desktop Overlay view not found</h1>", status_code=404)
        return HTMLResponse(overlay_file.read_text(encoding="utf-8"))

    @app.get("/api/overlay/status")
    async def overlay_status() -> dict[str, Any]:
        return app.state.overlay_manager.status()

    @app.post("/api/overlay/launch")
    async def overlay_launch(req: OverlayLaunchRequest | None = None) -> dict[str, Any]:
        payload = req or OverlayLaunchRequest()
        return app.state.overlay_manager.launch(
            host=payload.host,
            port=payload.port,
            force_restart=payload.force_restart,
        )

    @app.post("/api/overlay/stop")
    async def overlay_stop() -> dict[str, Any]:
        return app.state.overlay_manager.stop()

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": "0.1.0", "mode": agent.config.mode}

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return {
            "config": agent.config.masked_dict(),
            "providers": agent.providers.detect_providers(),
            "custom_providers": [cp.model_dump() for cp in agent.config.custom_providers],
            "key_pools": agent.key_pool.list_pools(),
            "voice_session": agent.voice.get_session_descriptor(),
            "setup_status": compute_setup_status(agent),
            "safety": agent.desktop.safety.status_dict(),
            "workflows": [w.model_dump() for w in agent.memory.list_workflows()],
            "memories": [m.model_dump() for m in agent.memory.list_memories()],
            "research": [r.model_dump() for r in agent.memory.list_research_docs()],
            "studio": [s.model_dump() for s in agent.memory.list_studio_assets()],
            "history": agent.memory.get_chat_history(limit=40),
        }

    @app.post("/api/turn")
    async def post_turn(req: TurnRequest) -> dict[str, Any]:
        result = await agent.run_turn(
            req.input,
            active_window_title=req.active_window_title,
            screen_text=req.screen_text,
            elements=req.elements,
            is_voice=req.is_voice,
        )
        return result.model_dump()

    @app.post("/api/confirm")
    async def post_confirm(req: ConfirmRequest) -> dict[str, Any]:
        result = await agent.confirm_pending(req.token, req.approve)
        return result.model_dump()

    @app.post("/api/confirm/{confirm_id}")
    async def post_live_confirm(confirm_id: str, req: LiveConfirmDecisionRequest) -> dict[str, Any]:
        try:
            return await resolve_live_confirmation(confirm_id, req.decision, source="ui")
        except KeyError:
            raise HTTPException(status_code=404, detail="Confirmation not found or expired")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.patch("/api/config")
    async def patch_config(patch: dict[str, Any]) -> dict[str, Any]:
        try:
            updated = agent.update_config(patch)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        config_masked = updated.masked_dict()
        providers = agent.providers.detect_providers()
        voice_session = agent.voice.get_session_descriptor()
        setup_status = compute_setup_status(agent)
        await agent._emit(
            "config_updated",
            {
                "config": config_masked,
                "providers": providers,
                "voice_session": voice_session,
                "setup_status": setup_status,
            },
        )
        # Sync proactive_screen_watch to any active Gemini Live websocket clients
        for sock in list(app.state.active_live_sockets):
            try:
                await sock.send_json(
                    {
                        "type": "config_sync",
                        "proactive_screen_watch": bool(updated.proactive_screen_watch),
                    }
                )
            except Exception:
                pass
        return {
            "config": config_masked,
            "providers": providers,
            "custom_providers": [cp.model_dump() for cp in updated.custom_providers],
            "voice_session": voice_session,
            "setup_status": setup_status,
        }

    @app.post("/api/cursor/event")
    async def post_cursor_event(req: CursorEventRequest) -> dict[str, Any]:
        event_data = req.model_dump(exclude_none=True)
        event_data["ts"] = time.time()
        await agent._emit("cursor_event", event_data)
        return {"ok": True, "event": event_data}

    # --- Physical Safety Watchdog Endpoints ---

    @app.post("/api/safety/pause")
    async def safety_pause() -> dict[str, Any]:
        agent.desktop.safety.on_user_mouse_or_key("manual")
        return agent.desktop.safety.status_dict()

    @app.post("/api/safety/escape")
    async def safety_escape() -> dict[str, Any]:
        triggered = agent.desktop.safety.on_escape_pressed()
        if triggered:
            await stop_all_live_voice()
        status = {"hard_stop_triggered": triggered, **agent.desktop.safety.status_dict()}
        await agent._emit("safety_state", status)
        return status

    @app.post("/api/safety/resume")
    async def safety_resume() -> dict[str, Any]:
        agent.desktop.safety.resume()
        return agent.desktop.safety.status_dict()

    # --- Workflows & Memory ---

    @app.post("/api/workflows")
    async def create_workflow(payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Workflow name is required")
        description = str(payload.get("description") or "").strip()
        raw_steps = payload.get("steps")
        steps: list[dict[str, Any]] = []
        if isinstance(raw_steps, list):
            for s in raw_steps:
                if isinstance(s, dict):
                    steps.append(s)
                elif isinstance(s, str) and s.strip():
                    steps.append({"kind": "instruction", "description": s.strip(), "params": {"command": s.strip()}})
        elif isinstance(raw_steps, str) and raw_steps.strip():
            for line in raw_steps.splitlines():
                if line.strip():
                    steps.append({"kind": "instruction", "description": line.strip(), "params": {"command": line.strip()}})
        if not steps:
            steps = list(agent._last_successful_steps) or [
                {"kind": "instruction", "description": f"Run {name}", "params": {}}
            ]
        skill = agent.memory.save_workflow(
            name=name,
            description=description or f"Saved workflow ({len(steps)} step(s)).",
            steps=steps,
            triggers=[name.lower()],
        )
        await agent._emit("workflow_saved", skill.model_dump())
        return {"workflow": skill.model_dump(), "workflows": [w.model_dump() for w in agent.memory.list_workflows()]}

    @app.delete("/api/workflows/{workflow_id}")
    async def delete_workflow(workflow_id: str) -> dict[str, Any]:
        ok = agent.memory.delete_workflow(workflow_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Workflow not found")
        return {"deleted": True}

    @app.delete("/api/memories/{memory_id}")
    async def delete_memory(memory_id: str) -> dict[str, Any]:
        ok = agent.memory.delete_memory(memory_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Memory not found")
        return {"deleted": True}

    # --- Studio ---

    @app.post("/api/studio/generate")
    async def studio_generate(req: StudioGenerateRequest) -> dict[str, Any]:
        asset = await agent.studio.generate(req.prompt)
        agent.memory.save_studio_asset(asset)
        return asset.model_dump()

    @app.post("/api/studio/{asset_id}/adjust")
    async def studio_adjust(asset_id: str, req: StudioAdjustRequest) -> dict[str, Any]:
        asset = agent.memory.get_studio_asset(asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Studio asset not found")
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        updated = agent.studio.adjust(asset, updates, relative=False)
        agent.memory.save_studio_asset(updated)
        return updated.model_dump()

    @app.get("/api/studio/{asset_id}/image")
    async def studio_image(asset_id: str) -> FileResponse:
        asset = agent.memory.get_studio_asset(asset_id)
        if not asset or not Path(asset.rendered_path).exists():
            raise HTTPException(status_code=404, detail="Studio image not found")
        return FileResponse(asset.rendered_path, media_type="image/png")

    # --- Research ---

    @app.post("/api/research")
    async def run_research(req: ResearchRequest) -> dict[str, Any]:
        if req.url:
            docs = [await agent.research.scrape_url(req.url)]
        else:
            docs = await agent.research.search(req.query, limit=3)
        for d in docs:
            agent.memory.save_research_doc(d)
        return {"docs": [d.model_dump() for d in docs]}

    # --- Custom Providers ---

    @app.post("/api/custom-providers/fetch-models")
    async def fetch_custom_provider_models(req: FetchModelsRequest) -> dict[str, Any]:
        return await agent.providers.fetch_custom_models(
            base_url=req.base_url,
            api_format=req.api_format,
            api_keys=req.api_keys,
            provider_id=req.provider_id,
            extra_headers=req.extra_headers,
        )

    @app.post("/api/custom-providers/test-connection")
    async def test_custom_provider_connection(req: TestConnectionRequest) -> dict[str, Any]:
        """Verifies a working completion using the currently entered (possibly unsaved) settings."""
        return await agent.providers.test_connection(
            base_url=req.base_url,
            api_format=req.api_format,
            model=req.model,
            api_keys=req.api_keys,
            provider_id=req.provider_id,
            requires_api_key=req.requires_api_key,
            extra_headers=req.extra_headers,
        )

    @app.get("/api/custom-providers")
    async def list_custom_providers() -> dict[str, Any]:
        return {
            "custom_providers": [cp.model_dump() for cp in agent.config.custom_providers],
            "providers": agent.providers.detect_providers(),
        }

    @app.post("/api/custom-providers")
    async def create_custom_provider(req: CustomProviderCreateRequest) -> dict[str, Any]:
        has_model = bool(req.default_model.strip()) or any(m.id.strip() for m in req.models)
        if not req.name.strip() or not req.base_url.strip() or not has_model:
            raise HTTPException(
                status_code=400,
                detail="Name, base_url, and at least one model (default_model or models) are required.",
            )
        cp_id = slugify_provider_id(req.id or req.name)
        if agent.config.get_custom_provider(cp_id) is not None:
            raise HTTPException(status_code=409, detail=f"Custom provider '{cp_id}' already exists.")

        cp = CustomProvider(
            id=cp_id,
            name=req.name.strip(),
            base_url=req.base_url.strip().rstrip("/"),
            api_format=req.api_format,
            default_model=req.default_model.strip(),
            models=req.models,
            requires_api_key=req.requires_api_key,
            extra_headers=req.extra_headers,
            enabled=True,
        )
        agent.config.custom_providers.append(cp)
        agent.config.key_pools.setdefault(cp.pool_key, [])

        if req.api_keys.strip():
            agent.key_pool.add_keys(cp.pool_key, req.api_keys.strip(), label=cp.name)

        if req.set_active:
            agent.config.active_provider = cp.provider_spec

        save_config(agent.config, agent.data_dir)
        providers = agent.providers.detect_providers()
        await agent._emit(
            "config_updated",
            {
                "config": agent.config.masked_dict(),
                "providers": providers,
                "voice_session": agent.voice.get_session_descriptor(),
                "setup_status": compute_setup_status(agent),
            },
        )
        return {
            "provider": cp.model_dump(),
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": providers,
            "key_pools": agent.key_pool.list_pools(),
        }

    @app.patch("/api/custom-providers/{provider_id}")
    async def update_custom_provider(provider_id: str, req: CustomProviderUpdateRequest) -> dict[str, Any]:
        cp = agent.config.get_custom_provider(provider_id)
        if cp is None:
            raise HTTPException(status_code=404, detail="Custom provider not found")
        if req.name is not None and req.name.strip():
            cp.name = req.name.strip()
        if req.base_url is not None and req.base_url.strip():
            cp.base_url = req.base_url.strip().rstrip("/")
        if req.api_format is not None:
            cp.api_format = req.api_format
        if req.requires_api_key is not None:
            cp.requires_api_key = req.requires_api_key
        if req.extra_headers is not None:
            cp.extra_headers = req.extra_headers
        if req.enabled is not None:
            cp.enabled = req.enabled

        if req.models is not None:
            cleaned: list[CustomModelOption] = []
            seen: dict[str, int] = {}
            for item in req.models:
                mid = item.id.strip()
                if not mid:
                    continue
                dname = item.display_name.strip()
                if mid in seen:
                    if dname and not cleaned[seen[mid]].display_name:
                        cleaned[seen[mid]].display_name = dname
                    continue
                seen[mid] = len(cleaned)
                cleaned.append(CustomModelOption(id=mid, display_name=dname))

            req_default = req.default_model.strip() if req.default_model is not None else ""
            if not cleaned and req_default:
                cleaned = [CustomModelOption(id=req_default, display_name="")]
                seen[req_default] = 0
            if not cleaned:
                raise HTTPException(status_code=400, detail="At least one model must be configured.")

            if req_default:
                if req_default not in seen:
                    cleaned.append(CustomModelOption(id=req_default, display_name=""))
                cp.default_model = req_default
            elif cp.default_model not in seen:
                cp.default_model = cleaned[0].id
            cp.models = cleaned
        elif req.default_model is not None and req.default_model.strip():
            new_default = req.default_model.strip()
            cp.default_model = new_default
            if not any(m.id == new_default for m in cp.models):
                cp.models.append(CustomModelOption(id=new_default, display_name=""))

        if req.api_keys is not None and req.api_keys.strip():
            agent.key_pool.add_keys(cp.pool_key, req.api_keys.strip(), label=cp.name)

        # Keep active_provider valid if the currently selected model was removed
        prefix = f"custom:{cp.id}:"
        if agent.config.active_provider.startswith(prefix):
            active_mid = agent.config.active_provider[len(prefix):]
            if not any(m.id == active_mid for m in cp.models):
                agent.config.active_provider = cp.provider_spec

        save_config(agent.config, agent.data_dir)
        providers = agent.providers.detect_providers()
        await agent._emit(
            "config_updated",
            {
                "config": agent.config.masked_dict(),
                "providers": providers,
                "voice_session": agent.voice.get_session_descriptor(),
                "setup_status": compute_setup_status(agent),
            },
        )
        return {
            "provider": cp.model_dump(),
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": providers,
            "key_pools": agent.key_pool.list_pools(),
        }

    @app.delete("/api/custom-providers/{provider_id}")
    async def delete_custom_provider(provider_id: str) -> dict[str, Any]:
        cp = agent.config.get_custom_provider(provider_id)
        if cp is None:
            raise HTTPException(status_code=404, detail="Custom provider not found")
        agent.config.custom_providers = [c for c in agent.config.custom_providers if c.id != cp.id]
        agent.config.key_pools.pop(cp.pool_key, None)
        if agent.config.active_provider.startswith(f"custom:{cp.id}"):
            agent.config.active_provider = "local:heuristic"
        save_config(agent.config, agent.data_dir)
        providers = agent.providers.detect_providers()
        await agent._emit(
            "config_updated",
            {
                "config": agent.config.masked_dict(),
                "providers": providers,
                "voice_session": agent.voice.get_session_descriptor(),
                "setup_status": compute_setup_status(agent),
            },
        )
        return {
            "deleted": True,
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": providers,
            "key_pools": agent.key_pool.list_pools(),
        }

    @app.post("/api/custom-providers/{provider_id}/test")
    async def test_custom_provider(provider_id: str) -> dict[str, Any]:
        try:
            return await agent.providers.test_custom_provider(provider_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    # --- Multi-Key Pool Management ---

    @app.get("/api/keys")
    async def list_keys() -> dict[str, Any]:
        return {
            "strategy": agent.config.key_rotation_strategy,
            "pools": agent.key_pool.list_pools(),
        }

    @app.post("/api/keys")
    async def add_keys(req: AddKeysRequest) -> dict[str, Any]:
        try:
            added = agent.key_pool.add_keys(req.provider, req.keys, label=req.label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "added": [e.masked() for e in added],
            "pools": agent.key_pool.list_pools(),
        }

    @app.patch("/api/keys/{provider}/{key_id}")
    async def update_key(provider: str, key_id: str, req: UpdateKeyRequest) -> dict[str, Any]:
        try:
            updated = agent.key_pool.update_key(
                provider,
                key_id,
                enabled=req.enabled,
                label=req.label,
                reset_cooldown=req.reset_cooldown,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not updated:
            raise HTTPException(status_code=404, detail="Key not found")
        return {"key": updated.masked(), "pools": agent.key_pool.list_pools()}

    @app.delete("/api/keys/{provider}/{key_id}")
    async def delete_key(provider: str, key_id: str) -> dict[str, Any]:
        try:
            ok = agent.key_pool.remove_key(provider, key_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=404, detail="Key not found")
        return {"deleted": True, "pools": agent.key_pool.list_pools()}

    # --- Voice & Cloned Voices ---

    @app.post("/api/voice/clone")
    async def register_cloned_voice(req: VoiceCloneRequest) -> dict[str, Any]:
        profile = agent.voice.register_cloned_voice(
            name=req.name,
            voice_id=req.voice_id,
            provider=req.provider,
            sample_count=req.sample_count,
            set_default=True,
        )
        return {"profile": profile.model_dump(), "voice_session": agent.voice.get_session_descriptor()}

    @app.post("/api/voice/barge-in")
    async def voice_barge_in() -> dict[str, Any]:
        return agent.voice.trigger_barge_in()

    @app.post("/api/voice/stop")
    async def voice_stop() -> dict[str, Any]:
        closed = await stop_all_live_voice()
        return {"stopped": True, "closed_sessions": closed}

    # --- Autonomous Voice Self-Testing Lab ---

    @app.post("/api/voice-lab/run")
    async def run_voice_lab(play_audio: bool = False) -> dict[str, Any]:
        return await run_voice_test_suite(agent, play_audio=play_audio)

    # --- Real-Time Event & Voice WebSocket ---

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()

        async def forward(event: dict[str, Any]) -> None:
            payload = json.dumps(event, allow_nan=False)
            await websocket.send_text(payload)

        agent.add_event_listener(forward)
        try:
            await websocket.send_json({"type": "connected", "data": {"mode": agent.config.mode}})
            while True:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == "turn":
                    res = await agent.run_turn(
                        msg.get("input", ""),
                        active_window_title=msg.get("active_window_title", "Desktop"),
                        is_voice=bool(msg.get("is_voice", False)),
                    )
                    await websocket.send_json({"type": "turn_result", "data": res.model_dump()})
                elif mtype == "barge_in":
                    info = agent.voice.trigger_barge_in()
                    await websocket.send_json({"type": "barge_in_ack", "data": info})
                elif mtype == "escape":
                    triggered = agent.desktop.safety.on_escape_pressed()
                    await websocket.send_json(
                        {"type": "safety_state", "data": {"hard_stop_triggered": triggered, **agent.desktop.safety.status_dict()}}
                    )
                elif mtype == "cursor_event":
                    raw_data = msg.get("data")
                    if isinstance(raw_data, dict):
                        try:
                            validated = CursorEventRequest.model_validate(raw_data)
                        except ValidationError:
                            continue
                        event_data = validated.model_dump(exclude_none=True)
                        event_data["ts"] = time.time()
                        await agent._emit("cursor_event", event_data)
        except WebSocketDisconnect:
            pass
        finally:
            agent.remove_event_listener(forward)

    @app.websocket("/ws/gemini-live")
    async def ws_gemini_live(websocket: WebSocket) -> None:
        """Full-duplex audio bridge between browser/overlay mic and Gemini Live BidiGenerateContent (v1beta)."""
        await websocket.accept()
        import websockets
        from strata.brain import CustomAIAnalyst
        from strata.decision.engine import assess_live_action_risk
        from strata.desktop.screen_watcher import ScreenChangeWatcher

        candidates = agent.key_pool.get_candidates("gemini")
        if not candidates:
            await websocket.send_json(
                {"type": "error", "message": "Gemini API key not configured. Add it in Providers → Gemini Live."}
            )
            await websocket.close(code=4001)
            return
        api_key, key_entry = candidates[0]

        session_desc = agent.voice.get_session_descriptor()
        model_name = (agent.config.gemini_live_model or "gemini-4-live").strip()
        if not model_name.startswith("models/"):
            model_ref = f"models/{model_name}"
        else:
            model_ref = model_name
        voice_name = session_desc.get("voice_id") or "Aoede"
        if voice_name not in agent.voice.GEMINI_LIVE_PRESETS:
            voice_name = "Aoede"

        custom_analyst = CustomAIAnalyst(agent.config, agent.providers)
        active_brain_provider, active_brain_model, _active_brain_spec = custom_analyst.resolve_active_model(
            agent.config
        )
        screen_watcher = ScreenChangeWatcher(agent.desktop)

        live_context_block = ""
        try:
            live_context_block = agent.memory.build_live_context_block(
                max_memories=12, max_workflows=12, max_recent_turns=8
            )
        except Exception:
            live_context_block = ""

        system_instruction_text = build_gemini_live_system_instruction(
            active_brain_model,
            active_brain_provider,
            safety_mode=agent.config.mode,
            tutor_mode=bool(agent.config.tutor_mode),
            live_context_block=live_context_block,
        )

        ws_url = f"{agent.voice.GEMINI_LIVE_WS}?key={api_key.strip()}"
        setup_payload = {
            "setup": {
                "model": model_ref,
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name}
                        }
                    },
                },
                "realtimeInputConfig": {
                    "automaticActivityDetection": {
                        "disabled": False,
                        "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
                        "endOfSpeechSensitivity": "END_SENSITIVITY_LOW",
                        "prefixPaddingMs": 100,
                        "silenceDurationMs": 700,
                    },
                    "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
                    "turnCoverage": "TURN_INCLUDES_ONLY_ACTIVITY",
                },
                "systemInstruction": {
                    "parts": [
                        {
                            "text": system_instruction_text
                        }
                    ]
                },
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "tools": [
                    {
                        "functionDeclarations": build_gemini_live_tool_declarations(),
                    }
                ],
            }
        }

        # Enforce single active live voice session to prevent duplicate responses / echo
        if app.state.active_live_sockets:
            for prev_sock in list(app.state.active_live_sockets):
                app.state.active_live_sockets.discard(prev_sock)
                try:
                    await prev_sock.close(code=1000)
                except Exception:
                    pass
        app.state.active_live_sockets.add(websocket)
        await agent._emit("voice_listening", {"listening": True, "model": model_name, "voice": voice_name})
        try:
            async with websockets.connect(
                ws_url,
                max_size=16 * 1024 * 1024,
                open_timeout=15,
                ping_interval=20,
                ping_timeout=20,
            ) as upstream:
                await upstream.send(json.dumps(setup_payload))
                agent.key_pool.report_success(key_entry)
                setup_ready_event = asyncio.Event()
                upstream_send_lock = asyncio.Lock()
                live_budget = LiveTurnBudget()
                live_recorded_steps: list[dict[str, Any]] = []
                recent_auto_workflows: dict[str, float] = {}
                last_brain_badge: dict[str, Any] = {"data": None, "ts": 0.0}
                pending_post_turn_directives: list[str] = []
                takeover_state: dict[str, Any] = {
                    "active": False,
                    "goal": "",
                    "target_hwnd": 0,
                    "target_title": "",
                    "step_history": [],
                    "last_attempt_note": "",
                    "needs_immediate_step": False,
                    "last_frame": None,
                    "last_change_ts": 0.0,
                    "motion_seen": False,
                    "steps_count": 0,
                    "consecutive_waits": 0,
                    "consecutive_errors": 0,
                }

                def _capture_takeover_snapshot(target_hwnd: int = 0) -> bytes | None:
                    if agent.desktop.headless:
                        return None
                    try:
                        if target_hwnd and hasattr(agent.desktop, "capture_window_jpeg"):
                            jb, was_red, _ox, _oy, _w, _h = agent.desktop.capture_window_jpeg(
                                target_hwnd, max_width=480, quality=60, draw_grid=False
                            )
                            return None if was_red else jb
                        jb, was_red, _sw, _sh = agent.desktop.capture_screen_jpeg(
                            None, max_width=480, quality=60, draw_grid=False
                        )
                        return None if was_red else jb
                    except Exception:
                        return None

                async def _execute_verified_drag(
                    fx: int,
                    fy: int,
                    tx: int,
                    ty: int,
                    *,
                    same_window: bool = False,
                    target_hwnd: int = 0,
                ) -> tuple[str, bool, str]:
                    """Executes fast same-window drag (or full OLE cross-window drag) and verifies visual effect.

                    On same-window canvases/boards where drag registers zero pixel change, automatically
                    falls back to `click_pair` (`click(from) -> click(to)`) so moves register reliably.
                    """
                    before_snap = None
                    if same_window and not agent.desktop.headless:
                        before_snap = await asyncio.to_thread(_capture_takeover_snapshot, target_hwnd)

                    res_text = await asyncio.to_thread(
                        agent.desktop.execute_action,
                        "drag",
                        {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty, "fast": same_window},
                    )
                    if not same_window or agent.desktop.headless or not before_snap:
                        return res_text, True, "drag"

                    await asyncio.sleep(0.14)
                    after_snap = await asyncio.to_thread(_capture_takeover_snapshot, target_hwnd)
                    if after_snap:
                        delta, _mad = screen_watcher.compute_frame_delta(before_snap, after_snap)
                        if delta >= 0.0025:
                            return res_text, True, "fast_drag"

                    # Zero visible change after same-window drag -> automatic click-from -> click-to fallback
                    screen_watcher.mark_agent_action(1.0)
                    res_pair = await asyncio.to_thread(
                        agent.desktop.execute_action,
                        "click_pair",
                        {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty},
                    )
                    await asyncio.sleep(0.12)
                    after_pair = await asyncio.to_thread(_capture_takeover_snapshot, target_hwnd)
                    if after_pair:
                        delta2, _mad2 = screen_watcher.compute_frame_delta(before_snap, after_pair)
                        if delta2 >= 0.0025:
                            return f"{res_pair} (click-to-move fallback succeeded)", True, "click_pair_fallback"
                    return f"{res_text}; click fallback also produced no visible change", False, "no_change"

                async def _send_upstream(payload: dict[str, Any]) -> None:
                    async with upstream_send_lock:
                        await upstream.send(json.dumps(payload))

                def _active_brain_extra() -> dict[str, Any]:
                    info = last_brain_badge.get("data")
                    if isinstance(info, dict) and (time.monotonic() - float(last_brain_badge.get("ts") or 0.0)) <= 15.0:
                        return dict(info)
                    return {}

                def _capture_live_frame_sync(max_width: int = 1024, quality: int = 65) -> tuple[bytes, bool]:
                    try:
                        monitors = agent.desktop.get_monitors()
                    except Exception:
                        monitors = []
                    if len(monitors) > 1:
                        jb, was_red, _ox, _oy, _w, _h = agent.desktop.capture_all_monitors_jpeg(
                            max_width=max(max_width, 1280), quality=quality, draw_grid=False
                        )
                        return jb, was_red
                    jb, was_red, _sw, _sh = agent.desktop.capture_screen_jpeg(
                        None, max_width=max_width, quality=quality, draw_grid=False
                    )
                    return jb, was_red

                async def _draw_annotation_items(draw_args: dict[str, Any]) -> tuple[list[str], list[str], bool]:
                    from strata.desktop import ink as ink_geom
                    from strata.desktop.grounding import ground_batch, ground_pair, ground_ui_target

                    screen_watcher.mark_agent_action()
                    clear_first = bool(draw_args.get("clear_first", False))
                    if clear_first:
                        await agent._emit("annotation_event", {"action": "clear", "ts": time.time()})

                    batch_items = (
                        draw_args.get("items")
                        if isinstance(draw_args.get("items"), list) and draw_args.get("items")
                        else [draw_args]
                    )
                    default_window_hint = str(draw_args.get("window_hint") or "").strip()
                    default_from_window = str(draw_args.get("from_window") or default_window_hint).strip()
                    default_to_window = str(draw_args.get("to_window") or default_window_hint).strip()

                    sw, sh = agent.desktop.get_screen_size()
                    palette = ("coral", "emerald", "sky", "amber", "pine")
                    drawn_summary: list[str] = []
                    missed_summary: list[str] = []
                    last_cx, last_cy, last_label = sw // 2, sh // 2, ""
                    last_meta: dict[str, int] = {
                        "screen_width": sw,
                        "screen_height": sh,
                        "screen_origin_x": 0,
                        "screen_origin_y": 0,
                        "monitor_index": 1,
                    }

                    def _monitors() -> list[Any]:
                        try:
                            return list(agent.desktop.get_monitors())
                        except Exception:
                            return []

                    def _monitor_by_index(index: int) -> Any:
                        mons = _monitors()
                        if not mons:
                            return None
                        return next(
                            (m for m in mons if int(getattr(m, "index", 0) or 0) == int(index)),
                            mons[0],
                        )

                    def _primary_monitor() -> Any:
                        mons = _monitors()
                        if not mons:
                            return None
                        return next((m for m in mons if getattr(m, "is_primary", False)), mons[0])

                    # Group single-target batch items by window_hint so multi-window batches preserve window scoping
                    single_groups: dict[str, list[tuple[int, str]]] = {}
                    for idx, item in enumerate(batch_items):
                        if not isinstance(item, dict):
                            continue
                        t_d = str(item.get("target") or "").strip()
                        to_d = str(item.get("to_target") or "").strip()
                        raw_pts = item.get("points") if item.get("points") is not None else draw_args.get("points")
                        has_pts = bool(ink_geom.normalize_points(raw_pts)) if raw_pts is not None else False
                        if t_d and not to_d and not has_pts:
                            item_wh = str(item.get("window_hint") or default_window_hint).strip()
                            single_groups.setdefault(item_wh, []).append((idx, t_d))

                    batch_grounded_map: dict[int, Any] = {}
                    for grp_wh, grp_items in single_groups.items():
                        if len(grp_items) > 1:
                            batch_res = await ground_batch(
                                [t for _, t in grp_items],
                                agent.desktop,
                                agent.key_pool,
                                window_hint=grp_wh,
                            )
                            for (idx, _), g_item in zip(grp_items, batch_res):
                                batch_grounded_map[idx] = g_item

                    for idx, item in enumerate(batch_items):
                        if not isinstance(item, dict):
                            continue
                        raw_shape = str(item.get("shape") or draw_args.get("shape") or "arrow").lower().strip()
                        target_desc = str(item.get("target") or "").strip()
                        to_target_desc = str(item.get("to_target") or "").strip()
                        item_wh = str(item.get("window_hint") or default_window_hint).strip()
                        item_from_win = str(item.get("from_window") or item.get("window_hint") or default_from_window).strip()
                        item_to_win = str(item.get("to_window") or default_to_window).strip()
                        note = str(
                            item.get("note")
                            or (f"{target_desc} → {to_target_desc}" if to_target_desc else target_desc)
                        ).strip()
                        step_num = item.get("step")
                        color = str(
                            item.get("color") or draw_args.get("color") or palette[idx % len(palette)]
                        ).lower().strip()
                        shape = ink_geom.sanitize_annotation_shape(
                            raw_shape, has_to_target=bool(to_target_desc)
                        )
                        raw_points = item.get("points") if item.get("points") is not None else draw_args.get("points")
                        freehand_pts = ink_geom.normalize_points(raw_points) if raw_points is not None else []

                        rect_out: dict[str, int] | None = None
                        pts_px: list[list[int]] | None = None
                        cx, cy = sw // 2, sh // 2
                        label_out = target_desc or shape
                        ann_meta: dict[str, int] = dict(last_meta)
                        cursor_meta: dict[str, int] = dict(last_meta)

                        if freehand_pts:
                            freehand_bounds: dict[str, Any] | None = None
                            freehand_viewport: dict[str, int] = dict(last_meta)
                            if target_desc:
                                grounded = (
                                    batch_grounded_map[idx]
                                    if idx in batch_grounded_map
                                    else await ground_ui_target(
                                        target_desc, agent.desktop, agent.key_pool, window_hint=item_wh
                                    )
                                )
                                if not grounded.found:
                                    missed_summary.append(target_desc)
                                    continue
                                freehand_bounds = ink_geom.resolve_canvas_bounds(grounded=grounded)
                                freehand_viewport = _grounded_monitor_meta(grounded, sw, sh)
                            elif item_wh:
                                win = None
                                try:
                                    win = await asyncio.to_thread(
                                        agent.desktop.find_window, item_wh, include_minimized=False
                                    )
                                except Exception:
                                    win = None
                                if win is not None:
                                    freehand_bounds = ink_geom.resolve_canvas_bounds(window=win)
                                    mon = _monitor_by_index(int(getattr(win, "monitor_index", 1) or 1))
                                    if mon is not None:
                                        freehand_viewport = ink_geom.monitor_viewport_meta(monitor=mon)
                            if freehand_bounds is None:
                                mon = _primary_monitor()
                                freehand_bounds = ink_geom.resolve_canvas_bounds(monitor=mon)
                                if mon is not None:
                                    freehand_viewport = ink_geom.monitor_viewport_meta(monitor=mon)
                            pts_px = ink_geom.points_to_screen_px(freehand_pts, freehand_bounds)
                            shape = "freehand"
                            rect_out = None
                            label_out = target_desc or note or "freehand"
                            cx, cy = pts_px[-1]
                            ann_meta = freehand_viewport
                            cursor_meta = dict(freehand_viewport)
                        elif target_desc and to_target_desc:
                            g_from, g_to = await ground_pair(
                                target_desc,
                                to_target_desc,
                                agent.desktop,
                                agent.key_pool,
                                from_window=item_from_win,
                                to_window=item_to_win,
                            )
                            if not g_from.found or not g_to.found:
                                missed_summary.append(f"{target_desc} -> {to_target_desc}")
                                continue
                            ann_meta = _grounded_monitor_meta(g_from, sw, sh)
                            cursor_meta = _grounded_monitor_meta(g_to, sw, sh)
                            pts_px = [[g_from.x, g_from.y], [g_to.x, g_to.y]]
                            cx, cy = g_to.x, g_to.y
                            label_out = f"{g_from.label} → {g_to.label}"
                            shape = "arrow"
                        elif target_desc:
                            grounded = (
                                batch_grounded_map[idx]
                                if idx in batch_grounded_map
                                else await ground_ui_target(
                                    target_desc, agent.desktop, agent.key_pool, window_hint=item_wh
                                )
                            )
                            if not grounded.found:
                                missed_summary.append(target_desc)
                                continue
                            ann_meta = _grounded_monitor_meta(grounded, sw, sh)
                            cursor_meta = dict(ann_meta)
                            cx, cy = grounded.x, grounded.y
                            label_out = grounded.label
                            rect_out = grounded.rect or {
                                "x": cx - 24,
                                "y": cy - 18,
                                "width": 48,
                                "height": 36,
                            }
                        else:
                            missed_summary.append(note or "unnamed target")
                            continue

                        payload = ink_geom.build_annotation_payload(
                            shape=shape,
                            viewport=ann_meta,
                            label=label_out,
                            note=note,
                            color=color,
                            step=int(step_num) if step_num is not None else None,
                            rect=rect_out,
                            points=pts_px,
                        )
                        payload["ts"] = time.time()
                        await agent._emit("annotation_event", payload)
                        drawn_summary.append(label_out)
                        last_cx, last_cy, last_label = cx, cy, label_out
                        last_meta = cursor_meta

                    if drawn_summary:
                        screen_watcher.mark_agent_action()
                        await agent._emit(
                            "cursor_event",
                            {
                                "action": "move",
                                "x": last_cx,
                                "y": last_cy,
                                **last_meta,
                                "label": last_label,
                                "caption": (
                                    f"Annotated {len(drawn_summary)} item(s)"
                                    if len(drawn_summary) > 1
                                    else f"Annotated {last_label}"
                                ),
                                "ts": time.time(),
                            },
                        )
                    return drawn_summary, missed_summary, clear_first

                async def _draw_on_canvas(draw_args: dict[str, Any]) -> dict[str, Any]:
                    from strata.desktop import ink as ink_geom
                    from strata.desktop.grounding import ground_ui_target

                    norm_points = ink_geom.normalize_points(draw_args.get("points"))
                    if not norm_points:
                        return {
                            "ok": False,
                            "error": "points must contain at least 2 [x, y] pairs normalized 0..1000.",
                        }

                    window_hint = str(draw_args.get("window_hint") or "").strip()
                    target_desc = str(draw_args.get("target") or "").strip()
                    note = str(draw_args.get("note") or "").strip()
                    try:
                        spacing_ms = max(2, min(40, int(draw_args.get("spacing_ms", 8) or 8)))
                    except (TypeError, ValueError):
                        spacing_ms = 8

                    sw, sh = agent.desktop.get_screen_size()
                    try:
                        mons = list(agent.desktop.get_monitors())
                    except Exception:
                        mons = []
                    primary = next(
                        (m for m in mons if getattr(m, "is_primary", False)),
                        mons[0] if mons else None,
                    )
                    cursor_meta: dict[str, int] = {
                        "screen_width": sw,
                        "screen_height": sh,
                        "screen_origin_x": 0,
                        "screen_origin_y": 0,
                        "monitor_index": 1,
                    }

                    bounds: dict[str, Any] | None = None
                    grounded = None
                    win_info = None
                    win_title = window_hint
                    if target_desc:
                        grounded = await ground_ui_target(
                            target_desc, agent.desktop, agent.key_pool, window_hint=window_hint
                        )
                        if not grounded.found:
                            return {
                                "ok": False,
                                "error": grounded.reason or f"Could not locate canvas '{target_desc}'.",
                            }
                        bounds = ink_geom.resolve_canvas_bounds(grounded=grounded)
                        cursor_meta = _grounded_monitor_meta(grounded, sw, sh)
                        win_title = str(getattr(grounded, "window_title", "") or window_hint)
                    elif window_hint:
                        try:
                            win_info = await asyncio.to_thread(
                                agent.desktop.find_window, window_hint, include_minimized=False
                            )
                        except Exception:
                            win_info = None
                        if win_info is not None:
                            win_title = str(getattr(win_info, "title", "") or window_hint)
                    if bounds is None:
                        # Without a grounded target, points refer to the screenshot the model was sent
                        if len(mons) > 1:
                            vd = agent.desktop.get_virtual_desktop()
                            bounds = ink_geom.resolve_canvas_bounds(monitor=vd)
                        else:
                            bounds = ink_geom.resolve_canvas_bounds(monitor=primary)
                        if primary is not None:
                            cursor_meta = ink_geom.monitor_viewport_meta(monitor=primary)
                    if not win_title:
                        try:
                            win_title = agent.desktop.get_active_window_title()
                        except Exception:
                            win_title = ""

                    engine = "os_input"
                    word_note = ""
                    is_word = "word" in (win_title or "").lower() or (
                        win_info is not None
                        and "winword" in str(getattr(win_info, "process_name", "")).lower()
                    )
                    if is_word:
                        try:
                            from strata.desktop.word_ink import prepare_word_for_ink

                            prep = await asyncio.to_thread(prepare_word_for_ink, win_title)
                            if prep.get("available") and prep.get("ready"):
                                engine = "word_com+os_input"
                            elif prep.get("available"):
                                word_note = str(prep.get("message") or "")
                        except Exception:
                            word_note = ""

                    risk = assess_live_action_risk(
                        "draw_on_canvas",
                        target=target_desc,
                        window_title=win_title,
                        mode=agent.config.mode,
                    )
                    px_points = ink_geom.points_to_screen_px(norm_points, bounds)
                    plan = ink_geom.build_stroke_plan(norm_points, bounds)
                    if not plan:
                        return {"ok": False, "error": "Stroke plan is empty."}
                    label = note or target_desc or "draw"
                    stroke_params = {"plan": plan, "spacing_ms": spacing_ms, "label": label}

                    async def _run_stroke(_decision: str = "approve") -> str:
                        screen_watcher.mark_agent_action()
                        try:
                            return str(
                                await asyncio.to_thread(
                                    agent.desktop.execute_action, "draw_stroke", stroke_params
                                )
                            )
                        finally:
                            screen_watcher.mark_agent_action()

                    if risk.requires_confirmation:
                        cid = await register_live_confirmation(
                            action_kind="draw_on_canvas",
                            action_params=stroke_params,
                            title=risk.title or "Draw on canvas?",
                            detail=risk.detail
                            or f"Draw a {len(norm_points)}-point stroke on '{win_title or 'active window'}'",
                            reason=risk.reason,
                            risk_level=risk.risk_level,
                            safer_alternative=risk.safer_alternative,
                            on_agent_action=screen_watcher.mark_agent_action,
                            execute_fn=_run_stroke,
                        )
                        return {
                            "ok": False,
                            "awaiting_confirmation": True,
                            "confirm_id": cid,
                            "title": risk.title,
                            "reason": risk.reason,
                            "instruction": "Ask ONE short confirmation question and wait.",
                        }

                    if agent.desktop.safety.hard_stopped or agent.desktop.safety.paused:
                        status = agent.desktop.safety.status_dict()
                        return {
                            "ok": False,
                            "error": status.get("last_reason") or "Strata is paused or hard-stopped.",
                        }

                    await agent._emit(
                        "cursor_event",
                        {
                            "action": "drag_start",
                            "x": px_points[0][0],
                            "y": px_points[0][1],
                            **cursor_meta,
                            "label": label,
                            "caption": f"Drawing {len(norm_points)}-point stroke",
                            "ts": time.time(),
                        },
                    )
                    res_text = await _run_stroke()
                    await agent._emit(
                        "cursor_event",
                        {
                            "action": "drag_drop",
                            "x": px_points[-1][0],
                            "y": px_points[-1][1],
                            **cursor_meta,
                            "label": label,
                            "caption": f"Finished stroke ({len(plan)} events)",
                            "ts": time.time(),
                        },
                    )
                    low = res_text.lower()
                    ok_flag = (
                        "not executed" not in low
                        and "nothing to draw" not in low
                        and "blocked:" not in low
                        and "paused:" not in low
                        and "aborted safely" not in low
                    )
                    if ok_flag:
                        live_recorded_steps.append(
                            {
                                "kind": "draw_on_canvas",
                                "action": "draw_stroke",
                                "description": f"Draw stroke on {win_title or 'active window'}",
                                "params": {"points": norm_points, "window_hint": window_hint},
                            }
                        )
                    message = res_text + (f" {word_note}" if word_note else "")
                    return {
                        "ok": bool(ok_flag),
                        "points_sent": len(px_points),
                        "events": len(plan),
                        "bounds": bounds,
                        "engine": engine,
                        "message": message,
                        "undo_hint": "Press Ctrl+Z in the app to undo.",
                    }

                async def _replay_workflow_skill(matched: Any) -> list[str]:
                    from strata.desktop.grounding import ground_pair, ground_ui_target

                    replayed: list[str] = []
                    for raw_step in matched.steps:
                        kind = str(raw_step.get("kind") or "").strip().lower()
                        params = dict(raw_step.get("params") or {})
                        screen_watcher.mark_agent_action()
                        if kind == "click_ui" and params.get("target"):
                            g = await ground_ui_target(
                                str(params["target"]),
                                agent.desktop,
                                agent.key_pool,
                                window_hint=str(params.get("window_hint") or ""),
                            )
                            if g.found:
                                g_meta = _grounded_monitor_meta(g)
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "click",
                                        "x": g.x,
                                        "y": g.y,
                                        **g_meta,
                                        "label": g.label,
                                        "caption": f"Replay: {g.label}",
                                        "ts": time.time(),
                                    },
                                )
                                await asyncio.sleep(0.28)
                                agent.desktop.execute_action(
                                    raw_step.get("action", "click"),
                                    {"x": g.x, "y": g.y, "label": g.label},
                                )
                                replayed.append(f"Clicked {g.label}")
                        elif kind == "drag_ui" and params.get("from_target") and params.get("to_target"):
                            g_src, g_dst = await ground_pair(
                                str(params["from_target"]),
                                str(params["to_target"]),
                                agent.desktop,
                                agent.key_pool,
                                from_window=str(params.get("from_window") or ""),
                                to_window=str(params.get("to_window") or ""),
                            )
                            if g_src.found and g_dst.found:
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "drag_start",
                                        "x": g_src.x,
                                        "y": g_src.y,
                                        **_grounded_monitor_meta(g_src),
                                        "label": g_src.label,
                                        "caption": f"Replay drag: {g_src.label} → {g_dst.label}",
                                        "ts": time.time(),
                                    },
                                )
                                await asyncio.sleep(0.16)
                                await asyncio.to_thread(
                                    agent.desktop.execute_action,
                                    "drag",
                                    {"from_x": g_src.x, "from_y": g_src.y, "to_x": g_dst.x, "to_y": g_dst.y},
                                )
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "drag_drop",
                                        "x": g_dst.x,
                                        "y": g_dst.y,
                                        **_grounded_monitor_meta(g_dst),
                                        "label": g_dst.label,
                                        "caption": f"Replay dropped on {g_dst.label}",
                                        "ts": time.time(),
                                    },
                                )
                                replayed.append(f"Dragged {g_src.label} to {g_dst.label}")
                        elif kind == "focus_window" and params.get("window"):
                            f_res = await asyncio.to_thread(agent.desktop.focus_window, str(params["window"]))
                            if f_res.get("ok"):
                                replayed.append(f"Focused {f_res.get('title') or params['window']}")
                        elif kind == "copy_file_to_clipboard" and (params.get("file_name") or params.get("path")):
                            c_res = await asyncio.to_thread(
                                agent.desktop.copy_file_to_clipboard,
                                str(params.get("path") or params.get("file_name") or ""),
                            )
                            if c_res.get("ok"):
                                replayed.append(f"Copied {c_res.get('file_name') or params.get('file_name')}")
                        elif kind in ("press_keys", "hotkey") and params.get("keys"):
                            agent.desktop.execute_action(
                                "hotkey",
                                {"keys": params.get("keys") or [], "count": int(params.get("count") or 1)},
                            )
                            replayed.append(raw_step.get("description") or f"Pressed {'+'.join(params.get('keys') or [])}")
                        elif kind == "type_text" and params.get("text"):
                            agent.desktop.execute_action(
                                "type_text",
                                {"text": str(params["text"]), "press_enter": bool(params.get("press_enter", False))},
                            )
                            replayed.append(raw_step.get("description") or f"Typed '{params['text']}'")
                        elif raw_step.get("action"):
                            agent.desktop.execute_action(str(raw_step["action"]), params)
                            replayed.append(str(raw_step.get("description") or raw_step["action"]))
                        elif params.get("command"):
                            # Support natural-language saved workflow steps via instant command grammar
                            from strata.desktop.grammar import parse_instant_command

                            inst = parse_instant_command(str(params["command"]))
                            if inst is not None:
                                agent.desktop.execute_action(inst.action, inst.params)
                                replayed.append(inst.description)
                            else:
                                replayed.append(str(raw_step.get("description") or params["command"]))
                    agent.memory.record_workflow_use(matched.id)
                    return replayed

                async def screen_vision_loop() -> None:
                    """Streams 1 FPS resized JPEG desktop frames to Gemini Live (paused mid-turn & mid-tool)."""
                    await setup_ready_event.wait()
                    while True:
                        now_v = time.monotonic()
                        # Auto-recover if turnComplete was ever missed
                        if live_budget.model_responding and (now_v - live_budget.model_responding_since) > 12.0:
                            live_budget.model_responding = False
                            live_budget.suppress_current_turn = False
                        should_send_frame = (
                            not agent.desktop.headless
                            and not agent.desktop.safety.hard_stopped
                            and not live_budget.model_responding
                            and not live_budget.tool_in_flight
                        )
                        if should_send_frame:
                            try:
                                jpeg_bytes, _redacted = await asyncio.to_thread(
                                    _capture_live_frame_sync, 1024, 65
                                )
                                if jpeg_bytes and not live_budget.model_responding and not live_budget.tool_in_flight:
                                    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
                                    await _send_upstream(
                                        {
                                            "realtimeInput": {
                                                "video": {
                                                    "mimeType": "image/jpeg",
                                                    "data": b64,
                                                }
                                            }
                                        }
                                    )
                            except Exception:
                                pass
                        await asyncio.sleep(1.0)

                async def takeover_loop() -> None:
                    """Silent, low-latency autonomous Observe -> Plan -> Act -> Verify loop for Takeover Mode."""
                    await setup_ready_event.wait()
                    from strata.desktop.grounding import ground_pair, ground_ui_target

                    while True:
                        await asyncio.sleep(0.18)
                        if not takeover_state["active"]:
                            continue
                        if (
                            agent.desktop.safety.hard_stopped
                            or agent.desktop.safety.paused
                            or bool(app.state.live_confirmations)
                        ):
                            continue

                        # Resolve / check target window — pause silently if user glances at another window
                        t_hwnd = int(takeover_state.get("target_hwnd") or 0)
                        t_title = str(takeover_state.get("target_title") or "")
                        fg_title = await asyncio.to_thread(agent.desktop.get_active_window_title)
                        fg_low = (fg_title or "").lower()
                        if "strata" in fg_low and "desktop ai agent" in fg_low:
                            continue
                        if "strata desktop overlay" in fg_low:
                            continue
                        if t_title and fg_title and t_title.lower() not in fg_low and fg_low not in t_title.lower():
                            # Check if target window is still visible side-by-side; if minimized/hidden, wait silently
                            if t_hwnd and hasattr(agent.desktop, "find_window"):
                                win_obj = await asyncio.to_thread(
                                    agent.desktop.find_window, t_title, include_minimized=True
                                )
                                if win_obj is None or win_obj.is_minimized:
                                    continue

                        now_t = time.monotonic()
                        should_step = bool(takeover_state["needs_immediate_step"])
                        if not should_step:
                            cur_snap = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                            prev_snap = takeover_state.get("last_frame")
                            if cur_snap is not None:
                                if prev_snap is None:
                                    takeover_state["last_frame"] = cur_snap
                                    should_step = True
                                else:
                                    delta, _mad = screen_watcher.compute_frame_delta(prev_snap, cur_snap)
                                    if delta >= 0.005:
                                        takeover_state["last_frame"] = cur_snap
                                        takeover_state["last_change_ts"] = now_t
                                        takeover_state["motion_seen"] = True
                                    elif takeover_state["motion_seen"] and (now_t - float(takeover_state["last_change_ts"])) >= 0.35:
                                        takeover_state["motion_seen"] = False
                                        should_step = True
                            elif (now_t - float(takeover_state["last_change_ts"])) >= 1.5:
                                should_step = True

                        if not should_step:
                            continue
                        takeover_state["needs_immediate_step"] = False

                        if int(takeover_state["steps_count"]) >= 60:
                            takeover_state["active"] = False
                            live_budget.grant(1)
                            await _send_upstream(
                                {
                                    "clientContent": {
                                        "turns": [{"role": "user", "parts": [{"text": "[Takeover reached step limit. Tell the user once in <= 8 words and stop.]"}]}],
                                        "turnComplete": True,
                                    }
                                }
                            )
                            continue

                        prov_n, mod_d, _ = custom_analyst.resolve_active_model(agent.config)
                        await agent._emit(
                            "brain_activity",
                            {
                                "active": True,
                                "model": mod_d,
                                "provider": prov_n,
                                "status": f"Takeover · {mod_d}...",
                                "verified": None,
                                "latency_ms": None,
                                "ts": time.time(),
                            },
                        )
                        plan = None
                        plan_exc_msg = ""
                        try:
                            mem_list = [m.content for m in agent.memory.recall_relevant(takeover_state["goal"], limit=4)]
                            plan = await custom_analyst.plan_takeover_step(
                                takeover_state["goal"],
                                desktop=agent.desktop,
                                key_pool=agent.key_pool,
                                target_hwnd=t_hwnd,
                                target_window_title=t_title or fg_title,
                                step_history=list(takeover_state["step_history"]),
                                last_attempt_note=str(takeover_state["last_attempt_note"]),
                                memories=mem_list,
                            )
                        except Exception as exc:
                            plan = None
                            plan_exc_msg = str(exc)[:120]
                        finally:
                            p_model = (plan.model_used if plan and plan.model_used else mod_d)
                            p_prov = (plan.provider_name if plan and plan.provider_name else prov_n)
                            p_ver = bool(plan.verified) if (plan and plan.ok) else False
                            p_lat = round(float(plan.latency_ms), 1) if plan else 0.0
                            if plan and plan.ok and plan.answer:
                                p_status = f"Takeover · {plan.answer[:36]}"
                            else:
                                err_hint = (
                                    (plan.error if plan and plan.error else "")
                                    or plan_exc_msg
                                    or (plan.answer if plan and plan.answer else "No action returned")
                                )
                                p_status = f"Takeover err: {err_hint[:36]}"
                            await agent._emit(
                                "brain_activity",
                                {
                                    "active": False,
                                    "model": p_model,
                                    "provider": p_prov,
                                    "status": p_status,
                                    "verified": p_ver,
                                    "latency_ms": p_lat,
                                    "ts": time.time(),
                                },
                            )

                        if not takeover_state["active"]:
                            continue
                        if plan is None or not plan.ok or not isinstance(plan.recommended_action, dict):
                            err_detail = (
                                (plan.error if plan and plan.error else "")
                                or plan_exc_msg
                                or (plan.answer if plan and plan.answer else "Previous analysis failed.")
                            )
                            takeover_state["consecutive_errors"] = int(takeover_state["consecutive_errors"]) + 1
                            takeover_state["last_attempt_note"] = err_detail
                            takeover_state["last_change_ts"] = time.monotonic()
                            if int(takeover_state["consecutive_errors"]) >= 3:
                                takeover_state["active"] = False
                                agent.memory.append_chat(
                                    "assistant",
                                    f"Takeover stopped after 3 failed planning steps: {err_detail}",
                                    route=f"takeover · {p_model}",
                                )
                                live_budget.grant(1)
                                await _send_upstream(
                                    {
                                        "clientContent": {
                                            "turns": [{"role": "user", "parts": [{"text": f"[Takeover paused after repeated errors: {err_detail[:60]}. Tell the user once briefly and stop.]"}]}],
                                            "turnComplete": True,
                                        }
                                    }
                                )
                                continue
                            await asyncio.sleep(0.5)
                            continue
                        takeover_state["consecutive_errors"] = 0

                        rec = plan.recommended_action
                        kind = str(rec.get("kind") or "wait").lower().strip()
                        if kind == "done":
                            takeover_state["active"] = False
                            done_msg = plan.answer or "Goal complete."
                            agent.memory.append_chat(
                                "assistant",
                                f"Takeover finished: {done_msg}",
                                route=f"takeover · {plan.model_used or mod_d}",
                            )
                            live_budget.grant(1)
                            await _send_upstream(
                                {
                                    "clientContent": {
                                        "turns": [{"role": "user", "parts": [{"text": f"[Takeover complete: {done_msg}. Confirm once in <= 8 words.]"}]}],
                                        "turnComplete": True,
                                    }
                                }
                            )
                            continue

                        if kind == "wait":
                            takeover_state["consecutive_waits"] = int(takeover_state["consecutive_waits"]) + 1
                            takeover_state["last_frame"] = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                            takeover_state["last_change_ts"] = time.monotonic()
                            continue

                        takeover_state["consecutive_waits"] = 0

                        # Never act on a plan that failed the model's own self-check
                        if not plan.verified:
                            rejected = int(takeover_state.get("unverified_count") or 0) + 1
                            takeover_state["unverified_count"] = rejected
                            takeover_state["last_attempt_note"] = (
                                "Previous plan was NOT executed because it failed verification: "
                                f"{plan.verification_note or 'unverified'}. Look again and choose a different action."
                            )
                            if rejected >= 3:
                                takeover_state["active"] = False
                                takeover_state["unverified_count"] = 0
                                live_budget.grant(1)
                                await _send_upstream(
                                    {
                                        "clientContent": {
                                            "turns": [{"role": "user", "parts": [{"text": "[Takeover stopped: could not verify a safe move. Tell the user once in <= 8 words.]"}]}],
                                            "turnComplete": True,
                                        }
                                    }
                                )
                            else:
                                takeover_state["needs_immediate_step"] = True
                            continue
                        takeover_state["unverified_count"] = 0
                        cap_ox = int(rec.get("capture_origin_x") or 0)
                        cap_oy = int(rec.get("capture_origin_y") or 0)
                        cap_w = max(1, int(rec.get("capture_width") or 1920))
                        cap_h = max(1, int(rec.get("capture_height") or 1080))

                        def _norm_to_px(xy: Any) -> tuple[int, int] | None:
                            if isinstance(xy, (list, tuple)) and len(xy) >= 2:
                                try:
                                    nx = max(0.0, min(1000.0, float(xy[0])))
                                    ny = max(0.0, min(1000.0, float(xy[1])))
                                    return (
                                        cap_ox + int(round((nx / 1000.0) * cap_w)),
                                        cap_oy + int(round((ny / 1000.0) * cap_h)),
                                    )
                                except (TypeError, ValueError):
                                    return None
                            return None

                        # Honor Safety Mode confirmation guard even during Takeover
                        risk_t = assess_live_action_risk(
                            "drag_ui" if kind in ("drag", "click_pair") else ("press_keys" if kind == "hotkey" else "click_ui"),
                            target=str(rec.get("target") or ""),
                            to_target=str(rec.get("to_target") or ""),
                            keys=rec.get("keys") if isinstance(rec.get("keys"), list) else None,
                            window_title=t_title or fg_title,
                            mode=agent.config.mode,
                        )
                        if risk_t.requires_confirmation:
                            takeover_state["active"] = False
                            await register_live_confirmation(
                                action_kind="press_keys" if kind == "hotkey" else ("drag_ui" if kind in ("drag", "click_pair") else "click_ui"),
                                action_params=dict(rec),
                                title=risk_t.title,
                                detail=risk_t.detail or str(rec.get("target") or ""),
                                reason=risk_t.reason,
                                risk_level=risk_t.risk_level,
                                safer_alternative=risk_t.safer_alternative,
                                on_agent_action=screen_watcher.mark_agent_action,
                            )
                            live_budget.grant(1)
                            await _send_upstream(
                                {
                                    "clientContent": {
                                        "turns": [{"role": "user", "parts": [{"text": f"[Takeover paused for safety confirmation: {risk_t.title}. Ask user once in <= 10 words.]"}]}],
                                        "turnComplete": True,
                                    }
                                }
                            )
                            continue

                        sw_p, sh_p = agent.desktop.get_screen_size()
                        action_summary = plan.answer or f"{kind} {rec.get('target', '')} -> {rec.get('to_target', '')}".strip()

                        if kind in ("drag", "click_pair"):
                            src_pt = _norm_to_px(rec.get("from_xy"))
                            dst_pt = _norm_to_px(rec.get("to_xy"))
                            if src_pt is None or dst_pt is None:
                                g_src, g_dst = await ground_pair(
                                    str(rec.get("target") or ""),
                                    str(rec.get("to_target") or ""),
                                    agent.desktop,
                                    agent.key_pool,
                                    from_window=t_title,
                                    to_window=t_title,
                                )
                                if g_src.found and g_dst.found:
                                    src_pt = (g_src.x, g_src.y)
                                    dst_pt = (g_dst.x, g_dst.y)
                            if src_pt is not None and dst_pt is not None:
                                fx, fy = src_pt
                                tx, ty = dst_pt
                                screen_watcher.mark_agent_action(0.9)
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "drag_start",
                                        "x": fx,
                                        "y": fy,
                                        "screen_width": sw_p,
                                        "screen_height": sh_p,
                                        "screen_origin_x": 0,
                                        "screen_origin_y": 0,
                                        "monitor_index": 1,
                                        "label": str(rec.get("target") or "piece"),
                                        "caption": action_summary[:48],
                                        "ts": time.time(),
                                    },
                                )
                                if kind == "click_pair":
                                    before_s = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                                    await asyncio.to_thread(
                                        agent.desktop.execute_action,
                                        "click_pair",
                                        {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty},
                                    )
                                    await asyncio.sleep(0.14)
                                    after_s = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                                    changed = True
                                    if before_s and after_s:
                                        changed = screen_watcher.compute_frame_delta(before_s, after_s)[0] >= 0.0025
                                    method_used = "click_pair"
                                else:
                                    _rt, changed, method_used = await _execute_verified_drag(
                                        fx, fy, tx, ty, same_window=True, target_hwnd=t_hwnd
                                    )
                                screen_watcher.mark_agent_action(0.8)
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "drag_drop",
                                        "x": tx,
                                        "y": ty,
                                        "screen_width": sw_p,
                                        "screen_height": sh_p,
                                        "screen_origin_x": 0,
                                        "screen_origin_y": 0,
                                        "monitor_index": 1,
                                        "label": str(rec.get("to_target") or "target"),
                                        "caption": action_summary[:48],
                                        "ts": time.time(),
                                    },
                                )
                                takeover_state["steps_count"] = int(takeover_state["steps_count"]) + 1
                                if changed:
                                    takeover_state["step_history"].append(f"{action_summary} ({method_used})")
                                    takeover_state["last_attempt_note"] = ""
                                else:
                                    takeover_state["last_attempt_note"] = (
                                        f"Action '{action_summary}' at ({fx},{fy})->({tx},{ty}) produced NO visible change on screen. "
                                        "Re-check coordinates and legality, then pick a valid move."
                                    )
                                    takeover_state["needs_immediate_step"] = True
                                takeover_state["last_frame"] = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                                takeover_state["last_change_ts"] = time.monotonic()
                        elif kind == "click":
                            pt = _norm_to_px(rec.get("from_xy"))
                            if pt is None and rec.get("target"):
                                g_hit = await ground_ui_target(str(rec["target"]), agent.desktop, agent.key_pool, window_hint=t_title)
                                if g_hit.found:
                                    pt = (g_hit.x, g_hit.y)
                            if pt is not None:
                                screen_watcher.mark_agent_action(0.8)
                                await agent._emit(
                                    "cursor_event",
                                    {
                                        "action": "click",
                                        "x": pt[0],
                                        "y": pt[1],
                                        "screen_width": sw_p,
                                        "screen_height": sh_p,
                                        "label": str(rec.get("target") or "click"),
                                        "caption": action_summary[:48],
                                        "ts": time.time(),
                                    },
                                )
                                await asyncio.to_thread(agent.desktop.execute_action, "click", {"x": pt[0], "y": pt[1]})
                                takeover_state["steps_count"] = int(takeover_state["steps_count"]) + 1
                                takeover_state["step_history"].append(action_summary)
                                takeover_state["last_attempt_note"] = ""
                                await asyncio.sleep(0.14)
                                takeover_state["last_frame"] = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                                takeover_state["last_change_ts"] = time.monotonic()
                        elif kind == "type" and rec.get("text"):
                            screen_watcher.mark_agent_action(0.8)
                            await asyncio.to_thread(
                                agent.desktop.execute_action,
                                "type_text",
                                {"text": str(rec["text"]), "press_enter": bool(rec.get("press_enter", False))},
                            )
                            takeover_state["steps_count"] = int(takeover_state["steps_count"]) + 1
                            takeover_state["step_history"].append(action_summary)
                            takeover_state["last_attempt_note"] = ""
                            takeover_state["last_frame"] = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                            takeover_state["last_change_ts"] = time.monotonic()
                        elif kind == "hotkey" and rec.get("keys"):
                            screen_watcher.mark_agent_action(0.8)
                            await asyncio.to_thread(
                                agent.desktop.execute_action,
                                "hotkey",
                                {"keys": list(rec["keys"]), "count": 1},
                            )
                            takeover_state["steps_count"] = int(takeover_state["steps_count"]) + 1
                            takeover_state["step_history"].append(action_summary)
                            takeover_state["last_attempt_note"] = ""
                            takeover_state["last_frame"] = await asyncio.to_thread(_capture_takeover_snapshot, t_hwnd)
                            takeover_state["last_change_ts"] = time.monotonic()

                async def screen_watch_loop() -> None:
                    """Watches for settled user-initiated screen changes and reacts once when Tutor Mode is active."""
                    await setup_ready_event.wait()
                    was_enabled = bool(agent.config.proactive_screen_watch)
                    poll_s = float(getattr(screen_watcher, "poll_interval_seconds", 0.35) or 0.35)
                    while True:
                        await asyncio.sleep(poll_s)
                        if takeover_state["active"]:
                            continue
                        enabled = bool(agent.config.proactive_screen_watch)
                        if not enabled:
                            was_enabled = False
                            continue
                        if not was_enabled:
                            screen_watcher.reset()
                            was_enabled = True
                            continue
                        # Never yap unprompted narration on routine window switches when not in Tutor Mode
                        if not agent.config.tutor_mode:
                            continue
                        if (
                            agent.desktop.headless
                            or agent.desktop.safety.hard_stopped
                            or live_budget.model_responding
                            or live_budget.tool_in_flight
                            or bool(app.state.live_confirmations)
                        ):
                            continue
                        try:
                            event = await screen_watcher.poll_once_async()
                        except Exception:
                            event = None
                        if event is None:
                            continue
                        # Ignore Strata's own web console so checking Settings/Models never causes yapping
                        ev_win_low = (event.window_title or "").lower()
                        if "strata" in ev_win_low and ("desktop ai agent" in ev_win_low or "overlay" in ev_win_low):
                            continue
                        if (
                            not agent.config.proactive_screen_watch
                            or live_budget.model_responding
                            or live_budget.tool_in_flight
                            or bool(app.state.live_confirmations)
                        ):
                            continue

                        try:
                            jpeg_bytes, was_redacted = await asyncio.to_thread(
                                _capture_live_frame_sync, 1024, 70
                            )
                        except Exception:
                            continue
                        if not jpeg_bytes or was_redacted:
                            continue

                        directive_text = (
                            f"[Screen change settled] {event.summary}. "
                            "React ONCE in at most ONE short sentence (<= 12 words) with helpful guidance, then stop."
                        )

                        if agent.config.tutor_mode:
                            prov_n, mod_d, _ = custom_analyst.resolve_active_model(agent.config)
                            await agent._emit(
                                "brain_activity",
                                {
                                    "active": True,
                                    "model": mod_d,
                                    "provider": prov_n,
                                    "status": f"{mod_d} reviewing screen change...",
                                    "verified": None,
                                    "latency_ms": None,
                                    "ts": time.time(),
                                },
                            )
                            review = None
                            try:
                                recent_h = [
                                    {"role": h["role"], "content": str(h["content"])[:240]}
                                    for h in agent.memory.get_chat_history(limit=6)
                                ]
                                mem_l = [m.content for m in agent.memory.recall_relevant(event.summary, limit=4)]
                                review = await custom_analyst.review_screen_change(
                                    event.summary,
                                    desktop=agent.desktop,
                                    key_pool=agent.key_pool,
                                    recent_history=recent_h,
                                    memories=mem_l,
                                    tutor_mode=True,
                                    window_title=event.window_title,
                                    include_grid=True,
                                )
                            except Exception:
                                review = None
                            finally:
                                r_model = (review.model_used if review and review.model_used else mod_d)
                                r_prov = (review.provider_name if review and review.provider_name else prov_n)
                                r_ver = bool(review.verified) if (review and review.ok) else False
                                r_lat = round(float(review.latency_ms), 1) if review else 0.0
                                await agent._emit(
                                    "brain_activity",
                                    {
                                        "active": False,
                                        "model": r_model,
                                        "provider": r_prov,
                                        "status": f"Verified · {r_model}" if r_ver else f"Reviewed · {r_model}",
                                        "verified": r_ver,
                                        "latency_ms": r_lat,
                                        "ts": time.time(),
                                    },
                                )
                            if review and review.ok and review.answer:
                                last_brain_badge["data"] = {
                                    "brain_model": review.model_used or mod_d,
                                    "brain_provider": review.provider_name or prov_n,
                                    "brain_verified": bool(review.verified),
                                    "brain_latency_ms": round(float(review.latency_ms), 1),
                                }
                                last_brain_badge["ts"] = time.monotonic()
                                rec = review.recommended_action if isinstance(review.recommended_action, dict) else None
                                drew_tutor = False
                                if (
                                    review.verified
                                    and rec
                                    and str(rec.get("kind") or "").lower() == "annotate"
                                    and rec.get("target")
                                ):
                                    drawn_s, _missed_s, _cf = await _draw_annotation_items(
                                        {**rec, "clear_first": True}
                                    )
                                    drew_tutor = bool(drawn_s)
                                directive_text = (
                                    f"[Screen change settled] {event.summary}. "
                                    f"Verified Tutor guidance from {review.model_used or mod_d}: {review.answer}"
                                    + (" (Updated directional annotation already drawn on screen.)" if drew_tutor else "")
                                    + " Speak this concise guidance ONCE in <= 12 words without calling extra tools."
                                )

                        # Re-check idle right before injecting in case user spoke during review
                        if (
                            not agent.config.proactive_screen_watch
                            or live_budget.model_responding
                            or live_budget.tool_in_flight
                            or bool(app.state.live_confirmations)
                        ):
                            continue

                        live_budget.grant(1)
                        try:
                            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
                            await _send_upstream(
                                {
                                    "realtimeInput": {
                                        "video": {"mimeType": "image/jpeg", "data": b64}
                                    }
                                }
                            )
                            await _send_upstream(
                                {
                                    "clientContent": {
                                        "turns": [
                                            {"role": "user", "parts": [{"text": directive_text}]}
                                        ],
                                        "turnComplete": True,
                                    }
                                }
                            )
                        except Exception:
                            pass

                async def client_to_upstream() -> None:
                    while True:
                        raw = await websocket.receive_text()
                        try:
                            msg = json.loads(raw)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if not isinstance(msg, dict):
                            continue
                        mtype = msg.get("type")
                        if mtype == "audio" and msg.get("data"):
                            await _send_upstream(
                                {
                                    "realtimeInput": {
                                        "audio": {
                                            "mimeType": msg.get("mimeType") or "audio/pcm;rate=16000",
                                            "data": msg["data"],
                                        }
                                    }
                                }
                            )
                        elif mtype == "config" and "proactive_screen_watch" in msg:
                            try:
                                updated_cfg = agent.update_config(
                                    {"proactive_screen_watch": bool(msg["proactive_screen_watch"])}
                                )
                                await agent._emit(
                                    "config_updated",
                                    {
                                        "config": updated_cfg.masked_dict(),
                                        "providers": agent.providers.detect_providers(),
                                        "voice_session": agent.voice.get_session_descriptor(),
                                        "setup_status": compute_setup_status(agent),
                                    },
                                )
                            except Exception:
                                pass
                        elif mtype == "text" and msg.get("text"):
                            txt = str(msg["text"]).strip()
                            if not txt:
                                continue
                            live_budget.grant(1)
                            await _send_upstream(
                                {
                                    "clientContent": {
                                        "turns": [
                                            {
                                                "role": "user",
                                                "parts": [{"text": txt}],
                                            }
                                        ],
                                        "turnComplete": True,
                                    }
                                }
                            )

                async def upstream_to_client() -> None:
                    user_spoken_buf = ""
                    spoken_buf = ""
                    recent_tool_calls: dict[str, float] = {}
                    recent_failed_tools: dict[str, tuple[int, float]] = {}
                    sent_suppress_for_turn = False

                    async def _send_suppress_once(reason: str) -> None:
                        nonlocal sent_suppress_for_turn
                        if not sent_suppress_for_turn:
                            sent_suppress_for_turn = True
                            await websocket.send_json({"type": "suppress_turn", "reason": reason})
                            await websocket.send_json({"type": "flush_audio", "reason": reason})

                    async def finalize_user_transcript(*, model_starting: bool = False) -> dict[str, Any]:
                        nonlocal user_spoken_buf
                        clean_user = user_spoken_buf.strip()
                        if not clean_user:
                            return {"handled": False}
                        user_spoken_buf = ""
                        agent.memory.append_chat("user", clean_user, route="voice", metadata={"is_voice": True})
                        await agent._emit(
                            "voice_transcript",
                            {"role": "user", "text": clean_user, "final": True, "route": "voice"},
                        )

                        # 0. Instant voice abort if Autonomous Takeover Mode is running
                        if takeover_state["active"]:
                            low_u = re.sub(r"[^a-z0-9\s']+", " ", clean_user.lower()).strip()
                            stop_phrases = (
                                "stop",
                                "pause",
                                "cancel",
                                "stop playing",
                                "stop takeover",
                                "hand it back",
                                "my turn",
                                "i ll take over",
                                "i'll take over",
                                "enough",
                            )
                            if low_u in stop_phrases or any(low_u.startswith(p + " ") for p in ("stop", "pause", "cancel")):
                                takeover_state["active"] = False
                                await agent._emit(
                                    "brain_activity",
                                    {
                                        "active": False,
                                        "model": "Takeover",
                                        "provider": "Strata",
                                        "status": "Takeover stopped",
                                        "verified": None,
                                        "latency_ms": 0.0,
                                        "ts": time.time(),
                                    },
                                )
                                return {"handled": True, "kind": "takeover_stop"}

                        # 1. Check active confirmation dialog for instant voice confirm/cancel/alternative
                        if app.state.live_confirmations:
                            active_cid = next(reversed(app.state.live_confirmations))
                            c_entry = app.state.live_confirmations.get(active_cid)
                            if c_entry and not c_entry.get("resolved"):
                                alt = c_entry.get("safer_alternative")
                                alt_label = str(alt.get("label") or "") if isinstance(alt, dict) else ""
                                decision = parse_voice_confirmation_decision(
                                    clean_user,
                                    has_alternative=isinstance(alt, dict),
                                    alternative_label=alt_label,
                                )
                                if decision is not None:
                                    try:
                                        res = await resolve_live_confirmation(active_cid, decision, source="voice")
                                        return {"handled": True, "kind": "confirmation", "decision": decision, "result": res}
                                    except Exception:
                                        pass

                        # 2. Automatic persistent memory extraction (preferences, facts, corrections)
                        try:
                            extracted = agent.memory.auto_extract_memory(clean_user)
                            if extracted is not None:
                                await agent._emit("memory_updated", extracted.model_dump())
                        except Exception:
                            pass

                        # 3. Automatic saved workflow recognition & triggering (>= 0.72 confidence)
                        if not is_workflow_management_request(clean_user):
                            try:
                                matched_wf, wf_score = agent.memory.match_workflow_scored(clean_user)
                            except Exception:
                                matched_wf, wf_score = None, 0.0
                            if matched_wf is not None and wf_score >= 0.72:
                                now_wf = time.monotonic()
                                prev_wf_ts = recent_auto_workflows.get(matched_wf.id, 0.0)
                                if (now_wf - prev_wf_ts) >= 6.0:
                                    recent_auto_workflows[matched_wf.id] = now_wf
                                    replayed = await _replay_workflow_skill(matched_wf)
                                    summary_str = ", ".join(replayed[:4]) if replayed else f"{len(matched_wf.steps)} step(s)"
                                    agent.memory.append_chat(
                                        "assistant",
                                        f"Auto-triggered saved workflow \"{matched_wf.name}\" ({summary_str}).",
                                        route=f"workflow · {matched_wf.name}",
                                        metadata={"workflow_id": matched_wf.id, "score": round(wf_score, 3), "auto_triggered": True},
                                    )
                                    await agent._emit(
                                        "workflow_triggered",
                                        {
                                            "workflow": matched_wf.name,
                                            "workflow_id": matched_wf.id,
                                            "score": round(wf_score, 3),
                                            "replayed": replayed,
                                            "ts": time.time(),
                                        },
                                    )
                                    await websocket.send_json(
                                        {
                                            "type": "tool_result",
                                            "command": f"Auto-workflow: {matched_wf.name}",
                                            "reply": f"Replayed {matched_wf.name} ({summary_str})",
                                            "route": f"workflow · {matched_wf.name}",
                                        }
                                    )
                                    directive = (
                                        f"[System: Automatically triggered and completed saved workflow '{matched_wf.name}' "
                                        f"({summary_str}). Confirm completion once in <= 8 words without calling any tools.]"
                                    )
                                    if model_starting:
                                        live_budget.suppress_current_turn = True
                                        await _send_suppress_once("workflow_auto_triggered")
                                        pending_post_turn_directives.append(directive)
                                    else:
                                        live_budget.grant(1)
                                        await _send_upstream(
                                            {
                                                "clientContent": {
                                                    "turns": [{"role": "user", "parts": [{"text": directive}]}],
                                                    "turnComplete": True,
                                                }
                                            }
                                        )
                                    return {"handled": True, "kind": "workflow", "workflow": matched_wf.name}
                        return {"handled": False}

                    async for raw in upstream:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="ignore")
                        try:
                            data = json.loads(raw)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if not isinstance(data, dict):
                            continue

                        if "setupComplete" in data:
                            setup_ready_event.set()
                            await websocket.send_json(
                                {
                                    "type": "ready",
                                    "model": model_name,
                                    "voice": voice_name,
                                    "vision": not agent.desktop.headless,
                                    "proactive_screen_watch": bool(agent.config.proactive_screen_watch),
                                }
                            )
                            continue

                        server_content = data.get("serverContent")
                        if isinstance(server_content, dict):
                            if server_content.get("interrupted"):
                                clean_spoken = spoken_buf.strip()
                                if clean_spoken and not live_budget.suppress_current_turn:
                                    extra_b = _active_brain_extra()
                                    agent.memory.append_chat(
                                        "assistant",
                                        clean_spoken,
                                        route=f"gemini-live · {model_name}",
                                        metadata={"is_voice": True, "interrupted": True, **extra_b},
                                    )
                                    await agent._emit(
                                        "voice_transcript",
                                        {
                                            "role": "assistant",
                                            "text": clean_spoken,
                                            "final": True,
                                            "route": f"gemini-live · {model_name}",
                                            **extra_b,
                                        },
                                    )
                                spoken_buf = ""
                                sent_suppress_for_turn = False
                                live_budget.on_interrupted()
                                agent.voice.trigger_barge_in()
                                await websocket.send_json({"type": "interrupted"})

                            in_tr = server_content.get("inputTranscription")
                            if isinstance(in_tr, dict) and in_tr.get("text"):
                                u_chunk = str(in_tr["text"])
                                user_spoken_buf += u_chunk
                                live_budget.on_user_speech(user_spoken_buf)
                                await websocket.send_json(
                                    {"type": "transcript", "role": "user", "text": u_chunk}
                                )
                                clean_user = user_spoken_buf.strip()
                                if clean_user:
                                    await agent._emit(
                                        "voice_transcript",
                                        {"role": "user", "text": clean_user, "final": False, "route": "voice"},
                                    )

                            out_tr = server_content.get("outputTranscription")
                            if isinstance(out_tr, dict) and out_tr.get("text"):
                                await finalize_user_transcript(model_starting=True)
                                allowed = live_budget.on_model_output_start()
                                live_budget.mark_model_output()
                                chunk_text = str(out_tr["text"])
                                spoken_buf += chunk_text
                                clean_spoken = spoken_buf.strip()
                                if not allowed:
                                    await _send_suppress_once("turn_budget_exhausted")
                                elif live_budget.check_duplicate_and_maybe_suppress(clean_spoken):
                                    await _send_suppress_once("fuzzy_duplicate")
                                else:
                                    extra_b = _active_brain_extra()
                                    await websocket.send_json(
                                        {"type": "transcript", "role": "assistant", "text": chunk_text}
                                    )
                                    if clean_spoken:
                                        await agent._emit(
                                            "voice_transcript",
                                            {
                                                "role": "assistant",
                                                "text": clean_spoken,
                                                "final": False,
                                                "route": f"gemini-live · {model_name}",
                                                **extra_b,
                                            },
                                        )
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "speak",
                                                "caption": clean_spoken[-280:],
                                                "ts": time.time(),
                                            },
                                        )

                            model_turn = server_content.get("modelTurn")
                            if isinstance(model_turn, dict):
                                await finalize_user_transcript(model_starting=True)
                                allowed = live_budget.on_model_output_start()
                                for part in model_turn.get("parts") or []:
                                    inline = part.get("inlineData") if isinstance(part, dict) else None
                                    if isinstance(inline, dict) and inline.get("data"):
                                        live_budget.mark_model_output()
                                        if allowed and not live_budget.suppress_current_turn:
                                            await websocket.send_json(
                                                {
                                                    "type": "audio",
                                                    "mimeType": inline.get("mimeType") or "audio/pcm;rate=24000",
                                                    "data": inline["data"],
                                                }
                                            )
                                        else:
                                            await _send_suppress_once("turn_budget_exhausted")
                                    elif isinstance(part, dict) and part.get("text"):
                                        live_budget.mark_model_output()
                                        chunk_text = str(part["text"])
                                        spoken_buf += chunk_text
                                        clean_spoken = spoken_buf.strip()
                                        if not allowed:
                                            await _send_suppress_once("turn_budget_exhausted")
                                        elif live_budget.check_duplicate_and_maybe_suppress(clean_spoken):
                                            await _send_suppress_once("fuzzy_duplicate")
                                        else:
                                            extra_b = _active_brain_extra()
                                            await websocket.send_json(
                                                {"type": "transcript", "role": "assistant", "text": chunk_text}
                                            )
                                            if clean_spoken:
                                                await agent._emit(
                                                    "voice_transcript",
                                                    {
                                                        "role": "assistant",
                                                        "text": clean_spoken,
                                                        "final": False,
                                                        "route": f"gemini-live · {model_name}",
                                                        **extra_b,
                                                    },
                                                )
                                                await agent._emit(
                                                    "cursor_event",
                                                    {
                                                        "action": "speak",
                                                        "caption": clean_spoken[-280:],
                                                        "ts": time.time(),
                                                    },
                                                )

                            if server_content.get("turnComplete"):
                                await finalize_user_transcript(model_starting=False)
                                clean_spoken = spoken_buf.strip()
                                was_suppressed, should_record = live_budget.on_turn_complete(clean_spoken)
                                if should_record and clean_spoken:
                                    extra_b = _active_brain_extra()
                                    agent.memory.append_chat(
                                        "assistant",
                                        clean_spoken,
                                        route=f"gemini-live · {model_name}",
                                        metadata={"is_voice": True, **extra_b},
                                    )
                                    await agent._emit(
                                        "voice_transcript",
                                        {
                                            "role": "assistant",
                                            "text": clean_spoken,
                                            "final": True,
                                            "route": f"gemini-live · {model_name}",
                                            **extra_b,
                                        },
                                    )
                                elif was_suppressed:
                                    await websocket.send_json({"type": "flush_audio", "reason": "turn_suppressed"})
                                spoken_buf = ""
                                sent_suppress_for_turn = False
                                await websocket.send_json({"type": "turn_complete"})

                                if pending_post_turn_directives and not live_budget.tool_in_flight:
                                    next_dir = pending_post_turn_directives.pop(0)
                                    live_budget.grant(1)
                                    await _send_upstream(
                                        {
                                            "clientContent": {
                                                "turns": [{"role": "user", "parts": [{"text": next_dir}]}],
                                                "turnComplete": True,
                                            }
                                        }
                                    )

                        tool_call = data.get("toolCall")
                        if isinstance(tool_call, dict):
                            await finalize_user_transcript(model_starting=False)
                            live_budget.on_tool_call_start()
                            fn_calls = tool_call.get("functionCalls") or []
                            responses: list[dict[str, Any]] = []
                            try:
                              for fc in fn_calls:
                                if not isinstance(fc, dict):
                                    continue
                                fc_id = fc.get("id", "")
                                fc_name = fc.get("name", "")
                                args = fc.get("args") or {}
                                # Duplicate tool-call circuit breaker (suppress identical call within 4.0s)
                                now_tc = time.monotonic()
                                for stale_k in [k for k, ts_k in recent_tool_calls.items() if now_tc - ts_k > 8.0]:
                                    recent_tool_calls.pop(stale_k, None)
                                if fc_name not in ("wait_and_observe", "consult_custom_ai", "list_open_windows"):
                                    try:
                                        tc_sig = f"{fc_name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                                    except Exception:
                                        tc_sig = f"{fc_name}:{str(args)}"
                                    prev_ts = recent_tool_calls.get(tc_sig)
                                    if prev_ts is not None and (now_tc - prev_ts) < 4.0:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "deduplicated": True,
                                                    "note": "Already executed moments ago. Do not retry or repeat confirmation.",
                                                },
                                            }
                                        )
                                        continue
                                    recent_tool_calls[tc_sig] = now_tc

                                if fc_name == "start_takeover":
                                    t_goal = str(args.get("goal") or "Complete the active task autonomously").strip()
                                    t_hint = str(args.get("window_hint") or "").strip()
                                    resolved_hwnd = 0
                                    resolved_title = t_hint
                                    if t_hint:
                                        win_hit = await asyncio.to_thread(
                                            agent.desktop.find_window, t_hint, include_minimized=True
                                        )
                                        if win_hit is not None:
                                            resolved_hwnd = win_hit.hwnd
                                            resolved_title = win_hit.title
                                            if win_hit.is_minimized or not win_hit.is_foreground:
                                                screen_watcher.mark_agent_action()
                                                await asyncio.to_thread(agent.desktop.focus_window, win_hit.hwnd)
                                    else:
                                        cur_wins = await asyncio.to_thread(agent.desktop.list_windows, False)
                                        fg_win = next(
                                            (
                                                w
                                                for w in cur_wins
                                                if w.is_foreground and "strata" not in w.title.lower()
                                            ),
                                            None,
                                        ) or next(
                                            (w for w in cur_wins if "strata" not in w.title.lower()),
                                            None,
                                        )
                                        if fg_win is not None:
                                            resolved_hwnd = fg_win.hwnd
                                            resolved_title = fg_win.title
                                    takeover_state.update(
                                        {
                                            "active": True,
                                            "goal": t_goal,
                                            "target_hwnd": resolved_hwnd,
                                            "target_title": resolved_title,
                                            "step_history": [],
                                            "last_attempt_note": "",
                                            "needs_immediate_step": True,
                                            "last_frame": None,
                                            "last_change_ts": time.monotonic(),
                                            "motion_seen": False,
                                            "steps_count": 0,
                                            "consecutive_waits": 0,
                                            "consecutive_errors": 0,
                                        }
                                    )
                                    agent.memory.append_chat(
                                        "assistant",
                                        f"Autonomous Takeover started on '{resolved_title or 'active window'}': {t_goal}",
                                        route="takeover",
                                    )
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "takeover_active": True,
                                                "target_window": resolved_title or "active window",
                                                "note": "Autonomous Takeover loop is now running silently. Confirm once in <= 7 words and stay silent.",
                                            },
                                        }
                                    )
                                elif fc_name == "stop_takeover":
                                    takeover_state["active"] = False
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {"ok": True, "takeover_active": False, "note": "Takeover stopped."},
                                        }
                                    )
                                elif fc_name == "consult_custom_ai":
                                    goal_text = str(args.get("goal") or "").strip() or "Analyze the current screen."
                                    user_hint_text = str(args.get("user_hint") or "").strip()
                                    need_coords = bool(args.get("need_coordinates", True))
                                    prov_name, model_disp, _spec = custom_analyst.resolve_active_model(agent.config)
                                    await agent._emit(
                                        "brain_activity",
                                        {
                                            "active": True,
                                            "model": model_disp,
                                            "provider": prov_name,
                                            "status": f"{model_disp} thinking...",
                                            "verified": None,
                                            "latency_ms": None,
                                            "ts": time.time(),
                                        },
                                    )
                                    analysis = None
                                    try:
                                        recent_hist = [
                                            {"role": h["role"], "content": str(h["content"])[:260]}
                                            for h in agent.memory.get_chat_history(limit=8)
                                        ]
                                        mem_hits = agent.memory.recall_relevant(
                                            f"{goal_text} {user_hint_text}".strip(), limit=6
                                        )
                                        mem_texts = [m.content for m in mem_hits]
                                        analysis = await custom_analyst.analyze_screen(
                                            goal_text,
                                            desktop=agent.desktop,
                                            key_pool=agent.key_pool,
                                            recent_history=recent_hist,
                                            memories=mem_texts,
                                            user_hint=user_hint_text,
                                            include_grid=need_coords,
                                            task_mode="tutor" if agent.config.tutor_mode else "assist",
                                        )
                                    except Exception as brain_exc:
                                        from strata.brain import BrainAnalysisResult

                                        analysis = BrainAnalysisResult(
                                            ok=False,
                                            answer="",
                                            detailed_reasoning="",
                                            verified=False,
                                            verification_note="",
                                            recommended_action=None,
                                            confidence=0.0,
                                            model_used=model_disp,
                                            provider_name=prov_name,
                                            latency_ms=0.0,
                                            error=str(brain_exc),
                                        )
                                    finally:
                                        a_model = (analysis.model_used if analysis and analysis.model_used else model_disp)
                                        a_prov = (analysis.provider_name if analysis and analysis.provider_name else prov_name)
                                        a_ver = bool(analysis.verified) if (analysis and analysis.ok) else False
                                        a_lat = round(float(analysis.latency_ms), 1) if analysis else 0.0
                                        a_status = (
                                            f"Verified · {a_model}"
                                            if (analysis and analysis.ok and analysis.verified)
                                            else (f"Unverified · {a_model}" if (analysis and analysis.ok) else f"Error · {a_model}")
                                        )
                                        await agent._emit(
                                            "brain_activity",
                                            {
                                                "active": False,
                                                "model": a_model,
                                                "provider": a_prov,
                                                "status": a_status,
                                                "verified": a_ver,
                                                "latency_ms": a_lat,
                                                "ts": time.time(),
                                            },
                                        )

                                    used_model = analysis.model_used or model_disp
                                    used_prov = analysis.provider_name or prov_name
                                    lat_val = round(float(analysis.latency_ms), 1)
                                    brain_meta = {
                                        "is_voice": True,
                                        "tool": "consult_custom_ai",
                                        "brain_model": used_model,
                                        "brain_provider": used_prov,
                                        "brain_verified": bool(analysis.verified),
                                        "brain_latency_ms": lat_val,
                                        "confidence": analysis.confidence,
                                    }
                                    last_brain_badge["data"] = {
                                        "brain_model": used_model,
                                        "brain_provider": used_prov,
                                        "brain_verified": bool(analysis.verified),
                                        "brain_latency_ms": lat_val,
                                    }
                                    last_brain_badge["ts"] = time.monotonic()

                                    agent.memory.append_chat(
                                        "assistant",
                                        analysis.answer or analysis.error or "Custom AI analysis complete.",
                                        route=f"custom-ai · {used_model}",
                                        metadata=brain_meta,
                                    )
                                    await websocket.send_json(
                                        {
                                            "type": "tool_result",
                                            "command": f"Custom AI ({used_model}): {goal_text[:60]}",
                                            "reply": analysis.answer or analysis.error or "",
                                            "route": f"custom-ai · {used_model}",
                                        }
                                    )

                                    already_annotated = False
                                    rec_act = analysis.recommended_action if isinstance(analysis.recommended_action, dict) else None
                                    if (
                                        agent.config.tutor_mode
                                        and analysis.ok
                                        and analysis.verified
                                        and rec_act
                                        and str(rec_act.get("kind") or "").lower() == "annotate"
                                        and rec_act.get("target")
                                    ):
                                        drawn_s, _missed_s, _cf = await _draw_annotation_items(
                                            {**rec_act, "clear_first": True}
                                        )
                                        already_annotated = bool(drawn_s)

                                    resp_payload: dict[str, Any] = {
                                        "ok": bool(analysis.ok),
                                        "answer": analysis.answer,
                                        "verified": bool(analysis.verified),
                                        "verification_note": analysis.verification_note,
                                        "recommended_action": rec_act,
                                        "already_annotated": already_annotated,
                                        "confidence": analysis.confidence,
                                        "model_used": used_model,
                                        "provider_name": used_prov,
                                        "latency_ms": lat_val,
                                    }
                                    if analysis.error:
                                        resp_payload["error"] = analysis.error
                                    if already_annotated:
                                        resp_payload["note"] = (
                                            "Verified visual annotation is already drawn on screen. "
                                            "Speak the concise answer once without calling draw_annotation again."
                                        )
                                    responses.append({"id": fc_id, "name": fc_name, "response": resp_payload})
                                elif fc_name == "remember_memory":
                                    fact_text = str(args.get("fact") or "").strip()
                                    raw_cat = str(args.get("category") or "preference").strip().lower()
                                    safe_cat = {
                                        "preference": "preference",
                                        "fact": "fact",
                                        "reminder": "reminder",
                                        "workflow_note": "workflow_note",
                                        "correction": "preference",
                                        "rule": "preference",
                                        "note": "fact",
                                    }.get(raw_cat, "preference")
                                    if not fact_text:
                                        responses.append(
                                            {"id": fc_id, "name": fc_name, "response": {"ok": False, "error": "Memory fact is empty."}}
                                        )
                                    else:
                                        mem_key = fact_text[:48]
                                        item = agent.memory.upsert_memory(key=mem_key, content=fact_text, category=safe_cat)
                                        await agent._emit("memory_updated", item.model_dump())
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, "id": item.id, "content": item.content, "category": item.category},
                                            }
                                        )
                                elif fc_name == "recall_memory":
                                    q_text = str(args.get("query") or "").strip()
                                    hits = agent.memory.recall_relevant(q_text, limit=6)
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "count": len(hits),
                                                "memories": [
                                                    {"content": m.content, "category": m.category, "due_at": m.due_at}
                                                    for m in hits
                                                ],
                                            },
                                        }
                                    )
                                elif fc_name == "list_open_windows":
                                    include_min = bool(args.get("include_minimized", True))
                                    vd_bounds = await asyncio.to_thread(agent.desktop.get_virtual_desktop)
                                    windows = await asyncio.to_thread(agent.desktop.list_windows, include_min)
                                    monitors_out = [
                                        {
                                            "index": m.index,
                                            "is_primary": m.is_primary,
                                            "x": m.x,
                                            "y": m.y,
                                            "width": m.width,
                                            "height": m.height,
                                            "resolution": f"{m.width}x{m.height}",
                                            "position": {"x": m.x, "y": m.y},
                                            "scale_factor": m.scale_factor,
                                            "name": m.name,
                                        }
                                        for m in vd_bounds.monitors
                                    ]
                                    windows_out = [
                                        {
                                            "hwnd": w.hwnd,
                                            "title": w.title,
                                            "process": w.process_name,
                                            "process_name": w.process_name,
                                            "monitor_index": w.monitor_index,
                                            "rect": w.rect,
                                            "is_minimized": w.is_minimized,
                                            "is_foreground": w.is_foreground,
                                            "z_order": w.z_order,
                                        }
                                        for w in windows
                                    ]
                                    fg_title = next((w["title"] for w in windows_out if w["is_foreground"]), "")
                                    vis_count = sum(1 for w in windows_out if not w["is_minimized"])
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "monitor_count": len(monitors_out),
                                                "monitors": monitors_out,
                                                "virtual_desktop": {
                                                    "x": vd_bounds.x,
                                                    "y": vd_bounds.y,
                                                    "width": vd_bounds.width,
                                                    "height": vd_bounds.height,
                                                },
                                                "window_count": len(windows_out),
                                                "visible_window_count": vis_count,
                                                "foreground_window": fg_title,
                                                "windows": windows_out,
                                            },
                                        }
                                    )
                                elif fc_name == "focus_window":
                                    win_query = str(args.get("window") or "").strip()
                                    if not win_query:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": False, "error": "window parameter is required."},
                                            }
                                        )
                                        continue
                                    screen_watcher.mark_agent_action()
                                    focus_res = await asyncio.to_thread(agent.desktop.focus_window, win_query)
                                    screen_watcher.mark_agent_action()
                                    if focus_res.get("ok"):
                                        focused_title = str(focus_res.get("title") or win_query)
                                        live_recorded_steps.append(
                                            {
                                                "kind": "focus_window",
                                                "action": "focus_window",
                                                "description": f"Focus {focused_title}",
                                                "params": {"window": focused_title},
                                            }
                                        )
                                        await websocket.send_json(
                                            {
                                                "type": "tool_result",
                                                "command": f"Focus {focused_title}",
                                                "reply": str(focus_res.get("message") or f"Focused {focused_title}"),
                                                "route": "window_manager",
                                            }
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, **focus_res},
                                            }
                                        )
                                    else:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": False,
                                                    "error": str(
                                                        focus_res.get("message")
                                                        or f"Could not find or focus window '{win_query}'."
                                                    ),
                                                },
                                            }
                                        )
                                elif fc_name == "copy_file_to_clipboard":
                                    file_name = str(args.get("file_name") or "").strip()
                                    if not file_name:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": False, "error": "file_name parameter is required."},
                                            }
                                        )
                                        continue
                                    screen_watcher.mark_agent_action()
                                    clip_res = await asyncio.to_thread(agent.desktop.copy_file_to_clipboard, file_name)
                                    if clip_res.get("ok"):
                                        resolved_name = str(clip_res.get("file_name") or file_name)
                                        live_recorded_steps.append(
                                            {
                                                "kind": "copy_file_to_clipboard",
                                                "action": "copy_file_to_clipboard",
                                                "description": f"Copy file '{resolved_name}' to clipboard",
                                                "params": {
                                                    "file_name": resolved_name,
                                                    "path": str(clip_res.get("path") or ""),
                                                },
                                            }
                                        )
                                        await websocket.send_json(
                                            {
                                                "type": "tool_result",
                                                "command": f"Copy file {resolved_name}",
                                                "reply": str(
                                                    clip_res.get("message") or f"Copied '{resolved_name}' to clipboard"
                                                ),
                                                "route": "clipboard_file",
                                            }
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, **clip_res},
                                            }
                                        )
                                    else:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": False,
                                                    "error": str(
                                                        clip_res.get("message")
                                                        or f"Could not locate or copy file '{file_name}'."
                                                    ),
                                                },
                                            }
                                        )
                                elif fc_name == "click_ui":
                                    from strata.desktop.grounding import ground_ui_target

                                    target_desc = str(args.get("target") or "").strip()
                                    btn = str(args.get("button") or "left").lower().strip()
                                    act = "double_click" if btn == "double" else ("right_click" if btn == "right" else "click")
                                    click_count = max(1, min(10, int(args.get("count") or 1)))
                                    window_hint = str(args.get("window_hint") or "").strip()
                                    if _was_recently_confirmed("click_ui", {"target": target_desc, "label": target_desc}):
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "already_executed_by_confirmation": True,
                                                    "note": "Already executed via user confirmation. Confirm briefly in <= 6 words.",
                                                },
                                            }
                                        )
                                        continue
                                    win_title = window_hint or agent.desktop.get_active_window_title()
                                    if not agent.config.tutor_mode:
                                        risk_pre = assess_live_action_risk(
                                            "click_ui",
                                            target=target_desc,
                                            window_title=win_title,
                                            mode=agent.config.mode,
                                        )
                                        if risk_pre.requires_confirmation:
                                            cid = await register_live_confirmation(
                                                action_kind="click_ui",
                                                action_params={
                                                    "target": target_desc,
                                                    "act": act,
                                                    "btn": btn,
                                                    "count": click_count,
                                                    "window_hint": window_hint,
                                                },
                                                title=risk_pre.title,
                                                detail=risk_pre.detail or target_desc,
                                                reason=risk_pre.reason,
                                                risk_level=risk_pre.risk_level,
                                                safer_alternative=risk_pre.safer_alternative,
                                                on_agent_action=screen_watcher.mark_agent_action,
                                            )
                                            alt_lbl = (
                                                risk_pre.safer_alternative.get("label")
                                                if isinstance(risk_pre.safer_alternative, dict)
                                                else None
                                            )
                                            prompt_hint = (
                                                f"Ask ONE short confirmation question: proceed with '{risk_pre.title}', or choose '{alt_lbl}'?"
                                                if alt_lbl
                                                else f"Ask ONE short confirmation question for '{risk_pre.title}' and wait."
                                            )
                                            responses.append(
                                                {
                                                    "id": fc_id,
                                                    "name": fc_name,
                                                    "response": {
                                                        "ok": False,
                                                        "awaiting_confirmation": True,
                                                        "confirm_id": cid,
                                                        "title": risk_pre.title,
                                                        "reason": risk_pre.reason,
                                                        "safer_alternative": alt_lbl,
                                                        "instruction": prompt_hint,
                                                    },
                                                }
                                            )
                                            continue

                                    grounded = await ground_ui_target(
                                        target_desc, agent.desktop, agent.key_pool, window_hint=window_hint
                                    )
                                    g_meta = _grounded_monitor_meta(grounded)
                                    g_win_title = str(getattr(grounded, "window_title", "") or "")
                                    tier_tag = (
                                        "UIA"
                                        if grounded.model.startswith("win-uia")
                                        else (grounded.model.split(":", 1)[1] if grounded.model.startswith("custom:") else grounded.model or "Vision")
                                    )
                                    ms_str = f"{int(round(grounded.latency_ms))}ms" if grounded.latency_ms else ""
                                    tier_badge = f"{tier_tag} {ms_str}".strip()
                                    if not grounded.found:
                                        agent.memory.append_chat(
                                            "assistant",
                                            f"Could not locate '{target_desc}': {grounded.reason}",
                                            route=f"miss:{tier_badge}",
                                            metadata={"target": target_desc, "window_hint": window_hint, "model": grounded.model, "latency_ms": grounded.latency_ms},
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": False, "error": grounded.reason},
                                            }
                                        )
                                    else:
                                        verb = "Double-click" if act == "double_click" else ("Right-click" if act == "right_click" else "Click")
                                        if not agent.config.tutor_mode:
                                            risk_post = assess_live_action_risk(
                                                "click_ui",
                                                target=grounded.label or target_desc,
                                                window_title=g_win_title or win_title,
                                                mode=agent.config.mode,
                                            )
                                            if risk_post.requires_confirmation:
                                                cid = await register_live_confirmation(
                                                    action_kind="click_ui",
                                                    action_params={
                                                        "x": grounded.x,
                                                        "y": grounded.y,
                                                        **g_meta,
                                                        "label": grounded.label,
                                                        "target": target_desc,
                                                        "window_hint": window_hint,
                                                        "act": act,
                                                        "count": click_count,
                                                    },
                                                    title=risk_post.title,
                                                    detail=risk_post.detail or grounded.label,
                                                    reason=risk_post.reason,
                                                    risk_level=risk_post.risk_level,
                                                    safer_alternative=risk_post.safer_alternative,
                                                    on_agent_action=screen_watcher.mark_agent_action,
                                                )
                                                alt_lbl = (
                                                    risk_post.safer_alternative.get("label")
                                                    if isinstance(risk_post.safer_alternative, dict)
                                                    else None
                                                )
                                                prompt_hint = (
                                                    f"Ask ONE short confirmation question: proceed with '{risk_post.title}', or choose '{alt_lbl}'?"
                                                    if alt_lbl
                                                    else f"Ask ONE short confirmation question for '{risk_post.title}' and wait."
                                                )
                                                responses.append(
                                                    {
                                                        "id": fc_id,
                                                        "name": fc_name,
                                                        "response": {
                                                            "ok": False,
                                                            "awaiting_confirmation": True,
                                                            "confirm_id": cid,
                                                            "title": risk_post.title,
                                                            "reason": risk_post.reason,
                                                            "safer_alternative": alt_lbl,
                                                            "instruction": prompt_hint,
                                                        },
                                                    }
                                                )
                                                continue

                                        # In Tutor Mode, highlight the target instead of clicking it
                                        if agent.config.tutor_mode:
                                            screen_watcher.mark_agent_action()
                                            caption = f"Tutor: {verb} {grounded.label} · {tier_badge}"
                                            await agent._emit(
                                                "annotation_event",
                                                {
                                                    "action": "add",
                                                    "rect": grounded.rect or {"x": grounded.x - 24, "y": grounded.y - 24, "width": 48, "height": 48},
                                                    **g_meta,
                                                    "label": grounded.label,
                                                    "note": f"{verb} here",
                                                    "duration_ms": 0,
                                                    "ts": time.time(),
                                                },
                                            )
                                            await agent._emit(
                                                "cursor_event",
                                                {
                                                    "action": "move",
                                                    "x": grounded.x,
                                                    "y": grounded.y,
                                                    **g_meta,
                                                    "label": grounded.label,
                                                    "caption": caption,
                                                    "ts": time.time(),
                                                },
                                            )
                                            responses.append(
                                                {
                                                    "id": fc_id,
                                                    "name": fc_name,
                                                    "response": {
                                                        "ok": True,
                                                        "tutor_mode": True,
                                                        "monitor_index": g_meta["monitor_index"],
                                                        "window_title": g_win_title,
                                                        "result": f"Highlighted '{grounded.label}' in Tutor Mode (did not click).",
                                                    },
                                                }
                                            )
                                            continue

                                        screen_watcher.mark_agent_action()
                                        caption = f"{verb} {grounded.label} · {tier_badge}"
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "click",
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                **g_meta,
                                                "label": grounded.label,
                                                "caption": caption,
                                                "ts": time.time(),
                                            },
                                        )
                                        await asyncio.sleep(0.06)
                                        res_text = ""
                                        for c_idx in range(click_count):
                                            screen_watcher.mark_agent_action()
                                            res_text = agent.desktop.execute_action(
                                                act, {"x": grounded.x, "y": grounded.y, "label": grounded.label}
                                            )
                                            if c_idx + 1 < click_count:
                                                await asyncio.sleep(0.08)
                                        click_step_params: dict[str, Any] = {
                                            "target": grounded.label,
                                            "button": btn,
                                            "count": click_count,
                                        }
                                        if window_hint:
                                            click_step_params["window_hint"] = window_hint
                                        live_recorded_steps.append(
                                            {
                                                "kind": "click_ui",
                                                "action": act,
                                                "description": f"{verb} {grounded.label}",
                                                "params": click_step_params,
                                            }
                                        )
                                        route_label = f"{tier_tag} · {ms_str}" if ms_str else tier_tag
                                        agent.memory.append_chat(
                                            "user",
                                            f"{verb} {target_desc}",
                                            metadata={"is_voice": True, "tool": "click_ui"},
                                        )
                                        agent.memory.append_chat(
                                            "assistant",
                                            f"{caption} at ({grounded.x}, {grounded.y}) — {res_text}",
                                            route=route_label,
                                            metadata={
                                                "model": grounded.model,
                                                "tier": tier_tag,
                                                "latency_ms": grounded.latency_ms,
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                "monitor_index": g_meta["monitor_index"],
                                                "window_title": g_win_title,
                                            },
                                        )
                                        await websocket.send_json(
                                            {
                                                "type": "tool_result",
                                                "command": f"{verb} {grounded.label} ({grounded.x}, {grounded.y})",
                                                "reply": f"{caption} — {res_text}",
                                                "route": route_label,
                                            }
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "result": res_text,
                                                    "x": grounded.x,
                                                    "y": grounded.y,
                                                    "monitor_index": g_meta["monitor_index"],
                                                    "window_title": g_win_title,
                                                    "model": grounded.model,
                                                    "tier": tier_tag,
                                                    "latency_ms": grounded.latency_ms,
                                                },
                                            }
                                        )
                                elif fc_name == "drag_ui":
                                    from strata.desktop.grounding import ground_pair

                                    src_desc = str(args.get("from_target") or "").strip()
                                    dst_desc = str(args.get("to_target") or "").strip()
                                    from_win = str(args.get("from_window") or "").strip()
                                    to_win = str(args.get("to_window") or "").strip()
                                    has_drag_coords = all(
                                        args.get(k) is not None for k in ("from_x", "from_y", "to_x", "to_y")
                                    )
                                    if has_drag_coords and not (src_desc and dst_desc):
                                        from strata.desktop import ink as ink_geom

                                        try:
                                            fx, fy = int(args["from_x"]), int(args["from_y"])
                                            tx, ty = int(args["to_x"]), int(args["to_y"])
                                        except (TypeError, ValueError):
                                            responses.append(
                                                {
                                                    "id": fc_id,
                                                    "name": fc_name,
                                                    "response": {"ok": False, "error": "Invalid drag coordinates."},
                                                }
                                            )
                                            continue
                                        coord_params = {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty}
                                        win_title_c = str(args.get("window_hint") or "").strip() or agent.desktop.get_active_window_title()
                                        risk_coord = assess_live_action_risk(
                                            "drag_ui",
                                            target=f"({fx},{fy})",
                                            to_target=f"({tx},{ty})",
                                            window_title=win_title_c,
                                            mode=agent.config.mode,
                                        )
                                        if risk_coord.requires_confirmation and not _was_recently_confirmed(
                                            "drag_ui", coord_params
                                        ):
                                            cid = await register_live_confirmation(
                                                action_kind="drag_ui",
                                                action_params=coord_params,
                                                title=risk_coord.title or "Confirm Drag?",
                                                detail=risk_coord.detail or f"Drag ({fx},{fy}) -> ({tx},{ty})",
                                                reason=risk_coord.reason,
                                                risk_level=risk_coord.risk_level,
                                                safer_alternative=risk_coord.safer_alternative,
                                                on_agent_action=screen_watcher.mark_agent_action,
                                            )
                                            responses.append(
                                                {
                                                    "id": fc_id,
                                                    "name": fc_name,
                                                    "response": {
                                                        "ok": False,
                                                        "awaiting_confirmation": True,
                                                        "confirm_id": cid,
                                                        "title": risk_coord.title,
                                                        "reason": risk_coord.reason,
                                                        "instruction": f"Ask ONE short confirmation question for '{risk_coord.title}' and wait.",
                                                    },
                                                }
                                            )
                                            continue
                                        try:
                                            mons_c = list(agent.desktop.get_monitors())
                                        except Exception:
                                            mons_c = []
                                        mon_c = next(
                                            (
                                                m
                                                for m in mons_c
                                                if int(getattr(m, "x", 0)) <= fx < int(getattr(m, "x", 0)) + int(getattr(m, "width", 0))
                                                and int(getattr(m, "y", 0)) <= fy < int(getattr(m, "y", 0)) + int(getattr(m, "height", 0))
                                            ),
                                            None,
                                        )
                                        coord_meta = ink_geom.monitor_viewport_meta(monitor=mon_c) if mon_c is not None else {}
                                        screen_watcher.mark_agent_action()
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "drag_start",
                                                "x": fx,
                                                "y": fy,
                                                **coord_meta,
                                                "label": "drag",
                                                "caption": f"Drag ({fx},{fy}) -> ({tx},{ty})",
                                                "ts": time.time(),
                                            },
                                        )
                                        coord_res = await asyncio.to_thread(
                                            agent.desktop.execute_action,
                                            "drag",
                                            {"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty},
                                        )
                                        screen_watcher.mark_agent_action()
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "drag_drop",
                                                "x": tx,
                                                "y": ty,
                                                **coord_meta,
                                                "label": "drag",
                                                "caption": f"Dropped at ({tx},{ty})",
                                                "ts": time.time(),
                                            },
                                        )
                                        live_recorded_steps.append(
                                            {
                                                "kind": "drag_ui",
                                                "action": "drag",
                                                "description": f"Drag ({fx},{fy}) -> ({tx},{ty})",
                                                "params": coord_params,
                                            }
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "result": str(coord_res),
                                                    "from": [fx, fy],
                                                    "to": [tx, ty],
                                                    "method": "coordinates",
                                                },
                                            }
                                        )
                                        continue
                                    if _was_recently_confirmed("drag_ui", {"from_target": src_desc, "to_target": dst_desc}):
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "already_executed_by_confirmation": True,
                                                    "note": "Already executed via user confirmation. Confirm briefly in <= 6 words.",
                                                },
                                            }
                                        )
                                        continue
                                    win_title = to_win or from_win or agent.desktop.get_active_window_title()
                                    risk_drag = assess_live_action_risk(
                                        "drag_ui",
                                        target=src_desc,
                                        to_target=dst_desc,
                                        window_title=win_title,
                                        mode=agent.config.mode,
                                    )
                                    if risk_drag.requires_confirmation:
                                        cid = await register_live_confirmation(
                                            action_kind="drag_ui",
                                            action_params={
                                                "from_target": src_desc,
                                                "to_target": dst_desc,
                                                "from_window": from_win,
                                                "to_window": to_win,
                                            },
                                            title=risk_drag.title,
                                            detail=risk_drag.detail or f"{src_desc} → {dst_desc}",
                                            reason=risk_drag.reason,
                                            risk_level=risk_drag.risk_level,
                                            safer_alternative=risk_drag.safer_alternative,
                                            on_agent_action=screen_watcher.mark_agent_action,
                                        )
                                        alt_lbl = (
                                            risk_drag.safer_alternative.get("label")
                                            if isinstance(risk_drag.safer_alternative, dict)
                                            else None
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": False,
                                                    "awaiting_confirmation": True,
                                                    "confirm_id": cid,
                                                    "title": risk_drag.title,
                                                    "reason": risk_drag.reason,
                                                    "safer_alternative": alt_lbl,
                                                    "instruction": (
                                                        f"Ask ONE short confirmation question: proceed with '{risk_drag.title}', or choose '{alt_lbl}'?"
                                                        if alt_lbl
                                                        else f"Ask ONE short confirmation question for '{risk_drag.title}' and wait."
                                                    ),
                                                },
                                            }
                                        )
                                        continue

                                    g_src, g_dst = await ground_pair(
                                        src_desc,
                                        dst_desc,
                                        agent.desktop,
                                        agent.key_pool,
                                        from_window=from_win,
                                        to_window=to_win,
                                    )
                                    if not g_src.found or not g_dst.found:
                                        err = g_src.reason if not g_src.found else g_dst.reason
                                        responses.append({"id": fc_id, "name": fc_name, "response": {"ok": False, "error": err}})
                                    else:
                                        src_meta = _grounded_monitor_meta(g_src)
                                        dst_meta = _grounded_monitor_meta(g_dst)
                                        screen_watcher.mark_agent_action()
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "drag_start",
                                                "x": g_src.x,
                                                "y": g_src.y,
                                                **src_meta,
                                                "label": g_src.label,
                                                "caption": f"Drag {g_src.label} → {g_dst.label}",
                                                "ts": time.time(),
                                            },
                                        )
                                        same_win = bool(
                                            (g_src.window_hwnd and g_dst.window_hwnd and g_src.window_hwnd == g_dst.window_hwnd)
                                            or (not from_win and not to_win and g_src.monitor_index == g_dst.monitor_index and g_src.window_hwnd == g_dst.window_hwnd)
                                        )
                                        await asyncio.sleep(0.06 if same_win else 0.14)
                                        screen_watcher.mark_agent_action()
                                        res_text, drag_changed, drag_method = await _execute_verified_drag(
                                            g_src.x,
                                            g_src.y,
                                            g_dst.x,
                                            g_dst.y,
                                            same_window=same_win,
                                            target_hwnd=int(g_src.window_hwnd or 0),
                                        )
                                        screen_watcher.mark_agent_action()
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "drag_drop",
                                                "x": g_dst.x,
                                                "y": g_dst.y,
                                                **dst_meta,
                                                "label": g_dst.label,
                                                "caption": f"Dropped {g_src.label} → {g_dst.label}",
                                                "ts": time.time(),
                                            },
                                        )
                                        drag_step_params: dict[str, Any] = {
                                            "from_target": g_src.label,
                                            "to_target": g_dst.label,
                                        }
                                        if from_win:
                                            drag_step_params["from_window"] = from_win
                                        if to_win:
                                            drag_step_params["to_window"] = to_win
                                        live_recorded_steps.append(
                                            {
                                                "kind": "drag_ui",
                                                "action": "drag",
                                                "description": f"Drag {g_src.label} to {g_dst.label}",
                                                "params": drag_step_params,
                                            }
                                        )
                                        await websocket.send_json(
                                            {
                                                "type": "tool_result",
                                                "command": f"Drag {g_src.label} → {g_dst.label}",
                                                "reply": res_text,
                                                "route": drag_method,
                                            }
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": bool(drag_changed),
                                                    "verified_changed": bool(drag_changed),
                                                    "method": drag_method,
                                                    "result": res_text,
                                                    "result": res_text,
                                                    "from": [g_src.x, g_src.y],
                                                    "to": [g_dst.x, g_dst.y],
                                                    "from_label": g_src.label,
                                                    "to_label": g_dst.label,
                                                    "from_monitor": src_meta["monitor_index"],
                                                    "to_monitor": dst_meta["monitor_index"],
                                                },
                                            }
                                        )
                                elif fc_name == "move_cursor_to":
                                    from strata.desktop.grounding import ground_ui_target

                                    target_desc = str(args.get("target") or "").strip()
                                    window_hint = str(args.get("window_hint") or "").strip()
                                    grounded = await ground_ui_target(
                                        target_desc, agent.desktop, agent.key_pool, window_hint=window_hint
                                    )
                                    g_meta = _grounded_monitor_meta(grounded)
                                    g_win_title = str(getattr(grounded, "window_title", "") or "")
                                    tier_tag = (
                                        "UIA"
                                        if grounded.model.startswith("win-uia")
                                        else (grounded.model.split(":", 1)[1] if grounded.model.startswith("custom:") else grounded.model or "Vision")
                                    )
                                    ms_str = f"{int(round(grounded.latency_ms))}ms" if grounded.latency_ms else ""
                                    tier_badge = f"{tier_tag} {ms_str}".strip()
                                    if not grounded.found:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": False, "error": grounded.reason},
                                            }
                                        )
                                    else:
                                        screen_watcher.mark_agent_action()
                                        caption = f"{grounded.label} · {tier_badge}"
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "move",
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                **g_meta,
                                                "label": grounded.label,
                                                "caption": caption,
                                                "ts": time.time(),
                                            },
                                        )
                                        res_text = agent.desktop.execute_action(
                                            "move_cursor", {"x": grounded.x, "y": grounded.y}
                                        )
                                        agent.memory.append_chat(
                                            "assistant",
                                            f"Pointed to {caption} at ({grounded.x}, {grounded.y})",
                                            route=f"{tier_tag} · {ms_str}" if ms_str else tier_tag,
                                            metadata={
                                                "model": grounded.model,
                                                "tier": tier_tag,
                                                "latency_ms": grounded.latency_ms,
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                "monitor_index": g_meta["monitor_index"],
                                                "window_title": g_win_title,
                                            },
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "result": res_text,
                                                    "x": grounded.x,
                                                    "y": grounded.y,
                                                    "monitor_index": g_meta["monitor_index"],
                                                    "window_title": g_win_title,
                                                    "tier": tier_tag,
                                                    "latency_ms": grounded.latency_ms,
                                                },
                                            }
                                        )
                                elif fc_name == "press_keys":
                                    keys = [str(k).strip().lower() for k in (args.get("keys") or []) if str(k).strip()]
                                    count = max(1, min(20, int(args.get("count") or 1)))
                                    if _was_recently_confirmed("press_keys", {"keys": keys}):
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "already_executed_by_confirmation": True,
                                                    "note": "Already executed via user confirmation. Confirm briefly in <= 6 words.",
                                                },
                                            }
                                        )
                                        continue
                                    win_title = agent.desktop.get_active_window_title()
                                    risk_keys = assess_live_action_risk(
                                        "press_keys",
                                        keys=keys,
                                        window_title=win_title,
                                        mode=agent.config.mode,
                                    )
                                    if risk_keys.requires_confirmation:
                                        cid = await register_live_confirmation(
                                            action_kind="press_keys",
                                            action_params={"keys": keys, "count": count},
                                            title=risk_keys.title,
                                            detail=risk_keys.detail or "+".join(keys),
                                            reason=risk_keys.reason,
                                            risk_level=risk_keys.risk_level,
                                            safer_alternative=risk_keys.safer_alternative,
                                            on_agent_action=screen_watcher.mark_agent_action,
                                        )
                                        alt_lbl = (
                                            risk_keys.safer_alternative.get("label")
                                            if isinstance(risk_keys.safer_alternative, dict)
                                            else None
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": False,
                                                    "awaiting_confirmation": True,
                                                    "confirm_id": cid,
                                                    "title": risk_keys.title,
                                                    "reason": risk_keys.reason,
                                                    "safer_alternative": alt_lbl,
                                                    "instruction": (
                                                        f"Ask ONE short confirmation question: proceed with '{risk_keys.title}', or choose '{alt_lbl}'?"
                                                        if alt_lbl
                                                        else f"Ask ONE short confirmation question for '{risk_keys.title}' and wait."
                                                    ),
                                                },
                                            }
                                        )
                                        continue

                                    screen_watcher.mark_agent_action()
                                    res_text = agent.desktop.execute_action("hotkey", {"keys": keys, "count": count})
                                    live_recorded_steps.append(
                                        {
                                            "kind": "press_keys",
                                            "action": "hotkey",
                                            "description": f"Press {'+'.join(keys)}" + (f" ×{count}" if count > 1 else ""),
                                            "params": {"keys": keys, "count": count},
                                        }
                                    )
                                    await websocket.send_json(
                                        {
                                            "type": "tool_result",
                                            "command": f"press {'+'.join(keys)}" + (f" ×{count}" if count > 1 else ""),
                                            "reply": res_text,
                                            "route": "instant_command",
                                        }
                                    )
                                    responses.append(
                                        {"id": fc_id, "name": fc_name, "response": {"ok": True, "result": res_text}}
                                    )
                                elif fc_name == "list_screen_elements":
                                    from strata.desktop.grounding import list_visible_ui_elements

                                    window_hint = str(args.get("window_hint") or "").strip()
                                    elems = await list_visible_ui_elements(
                                        agent.desktop, limit=40, window_hint=window_hint
                                    )
                                    win_title = window_hint or agent.desktop.get_active_window_title()
                                    out_elems: list[dict[str, Any]] = []
                                    for e in elems:
                                        item_d: dict[str, Any] = {
                                            "name": e["name"],
                                            "region": e.get("region", "center"),
                                            "x": e["x"],
                                            "y": e["y"],
                                        }
                                        if e.get("window_title"):
                                            item_d["window_title"] = e["window_title"]
                                        if e.get("monitor_index") is not None:
                                            item_d["monitor_index"] = e["monitor_index"]
                                        if e.get("item_type"):
                                            item_d["item_type"] = e["item_type"]
                                        out_elems.append(item_d)
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "window_hint": window_hint,
                                                "window_title": win_title,
                                                "count": len(out_elems),
                                                "elements": out_elems,
                                            },
                                        }
                                    )
                                elif fc_name in ("draw_annotation", "annotate_ui"):
                                    drawn_summary, missed_summary, clear_first = await _draw_annotation_items(args)
                                    draw_ok = len(drawn_summary) > 0
                                    draw_resp: dict[str, Any] = {
                                        "ok": draw_ok,
                                        "cleared_first": clear_first,
                                        "drawn": drawn_summary,
                                        "missed": missed_summary,
                                    }
                                    if not draw_ok:
                                        draw_resp["note"] = "Target not found. Do not retry; tell the user once in <=8 words and stop."
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": draw_resp,
                                        }
                                    )
                                elif fc_name == "draw_on_canvas":
                                    canvas_resp = await _draw_on_canvas(args)
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": canvas_resp,
                                        }
                                    )
                                    if canvas_resp.get("ok"):
                                        await websocket.send_json(
                                            {
                                                "type": "tool_result",
                                                "command": "Draw on canvas",
                                                "reply": str(canvas_resp.get("message") or "Stroke drawn."),
                                                "route": str(canvas_resp.get("engine") or "draw_on_canvas"),
                                            }
                                        )
                                elif fc_name == "save_workflow":
                                    wf_name = str(args.get("name") or "").strip() or "Saved Workflow"
                                    wf_desc = str(args.get("description") or "").strip()
                                    explicit_steps = args.get("steps")
                                    steps_to_save: list[dict[str, Any]] = []
                                    if isinstance(explicit_steps, list) and explicit_steps:
                                        for s in explicit_steps:
                                            if isinstance(s, str) and s.strip():
                                                steps_to_save.append(
                                                    {"kind": "instruction", "description": s.strip(), "params": {"command": s.strip()}}
                                                )
                                    elif live_recorded_steps:
                                        steps_to_save = list(live_recorded_steps[-15:])
                                    elif agent._last_successful_steps:
                                        steps_to_save = list(agent._last_successful_steps)
                                    else:
                                        steps_to_save = [{"kind": "instruction", "description": f"Execute {wf_name}", "params": {}}]

                                    skill = agent.memory.save_workflow(
                                        name=wf_name,
                                        description=wf_desc or f"Distilled from Strata live session ({len(steps_to_save)} step(s)).",
                                        steps=steps_to_save,
                                        triggers=[wf_name.lower()],
                                    )
                                    await agent._emit("workflow_saved", skill.model_dump())
                                    agent.memory.append_chat(
                                        "assistant",
                                        f"Saved workflow \"{skill.name}\" ({len(skill.steps)} step(s)).",
                                        route="save_workflow",
                                    )
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {"ok": True, "workflow": skill.name, "steps": len(skill.steps)},
                                        }
                                    )
                                elif fc_name == "replay_workflow":
                                    wf_query = str(args.get("name") or "").strip()
                                    matched, _wf_sc = agent.memory.match_workflow_scored(wf_query)
                                    if matched is None:
                                        matched = agent.memory.match_workflow(wf_query)
                                    if matched is None:
                                        responses.append(
                                            {"id": fc_id, "name": fc_name, "response": {"ok": False, "error": f"No saved workflow matching '{wf_query}'."}}
                                        )
                                    elif (time.monotonic() - recent_auto_workflows.get(matched.id, 0.0)) < 6.0:
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {
                                                    "ok": True,
                                                    "deduplicated": True,
                                                    "workflow": matched.name,
                                                    "note": "Already auto-triggered and completed moments ago. Confirm once in <= 8 words.",
                                                },
                                            }
                                        )
                                    else:
                                        replayed = await _replay_workflow_skill(matched)
                                        recent_auto_workflows[matched.id] = time.monotonic()
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, "workflow": matched.name, "replayed": replayed},
                                            }
                                        )
                                elif fc_name == "clear_annotations":
                                    screen_watcher.mark_agent_action()
                                    await agent._emit("annotation_event", {"action": "clear", "ts": time.time()})
                                    responses.append({"id": fc_id, "name": fc_name, "response": {"ok": True}})
                                elif fc_name == "wait_and_observe":
                                    wait_s = max(1.0, min(10.0, float(args.get("seconds") or 4.0)))
                                    reason = str(args.get("reason") or "Observing screen...").strip()
                                    await agent._emit(
                                        "cursor_event",
                                        {"action": "speak", "caption": f"{reason} ({wait_s:.0f}s)", "ts": time.time()},
                                    )
                                    await asyncio.sleep(wait_s)
                                    # Push one fresh full-res frame right before returning so Gemini sees the latest reply
                                    if not agent.desktop.headless and not agent.desktop.safety.hard_stopped:
                                        try:
                                            jb, _red = await asyncio.to_thread(
                                                _capture_live_frame_sync, 1280, 72
                                            )
                                            if jb:
                                                await _send_upstream(
                                                    {
                                                        "realtimeInput": {
                                                            "video": {
                                                                "mimeType": "image/jpeg",
                                                                "data": base64.b64encode(jb).decode("ascii"),
                                                            }
                                                        }
                                                    }
                                                )
                                        except Exception:
                                            pass
                                    live_budget.grant(1)
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "waited_seconds": wait_s,
                                                "note": "Fresh screen frame sent. Read the latest response on screen and continue.",
                                            },
                                        }
                                    )
                                elif fc_name == "scroll_screen":
                                    screen_watcher.mark_agent_action()
                                    direction = str(args.get("direction") or "down").lower().strip()
                                    amount = int(args.get("amount") or 500)
                                    res_text = agent.desktop.execute_action(
                                        "scroll", {"direction": direction, "amount": amount}
                                    )
                                    responses.append(
                                        {"id": fc_id, "name": fc_name, "response": {"ok": True, "result": res_text}}
                                    )
                                elif fc_name == "type_text":
                                    screen_watcher.mark_agent_action()
                                    text_to_type = str(args.get("text") or "")
                                    press_enter = bool(args.get("press_enter", False))
                                    res_text = agent.desktop.execute_action(
                                        "type_text", {"text": text_to_type, "press_enter": press_enter}
                                    )
                                    live_recorded_steps.append(
                                        {
                                            "kind": "type_text",
                                            "action": "type_text",
                                            "description": f"Type '{text_to_type}'",
                                            "params": {"text": text_to_type, "press_enter": press_enter},
                                        }
                                    )
                                    await websocket.send_json(
                                        {
                                            "type": "tool_result",
                                            "command": f"type '{text_to_type}'",
                                            "reply": res_text,
                                            "route": "instant_command",
                                        }
                                    )
                                    responses.append(
                                        {"id": fc_id, "name": fc_name, "response": {"ok": True, "result": res_text}}
                                    )
                                else:
                                    responses.append(
                                        {"id": fc_id, "name": fc_name, "response": {"ok": False, "error": f"Unknown tool: {fc_name}"}}
                                    )
                            finally:
                                live_budget.on_tool_response_sent()
                            if responses:
                                # Track repeated tool failures to stop retry loops
                                now_fail = time.monotonic()
                                for resp_item in responses:
                                    r_body = resp_item.get("response")
                                    r_name = str(resp_item.get("name") or "")
                                    if (
                                        isinstance(r_body, dict)
                                        and r_body.get("ok") is False
                                        and not r_body.get("awaiting_confirmation")
                                    ):
                                        prev_cnt, prev_ts = recent_failed_tools.get(r_name, (0, 0.0))
                                        cnt = prev_cnt + 1 if (now_fail - prev_ts) < 8.0 else 1
                                        recent_failed_tools[r_name] = (cnt, now_fail)
                                        if cnt >= 2:
                                            r_body["stop_retrying"] = True
                                            r_body["note"] = "Stop retrying. Report once in <=8 words and wait."
                                await _send_upstream({"toolResponse": {"functionResponses": responses}})

                task_in = asyncio.create_task(client_to_upstream())
                task_out = asyncio.create_task(upstream_to_client())
                task_vision = asyncio.create_task(screen_vision_loop())
                task_watch = asyncio.create_task(screen_watch_loop())
                task_takeover = asyncio.create_task(takeover_loop())
                done, pending = await asyncio.wait(
                    {task_in, task_out, task_vision, task_watch, task_takeover}, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
                for d in done:
                    exc = d.exception()
                    if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                        raise exc
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            err_msg = str(exc) or "Gemini Live connection failed"
            agent.key_pool.report_failure(key_entry, None, err_msg)
            try:
                await websocket.send_json({"type": "error", "message": err_msg})
            except Exception:
                pass
        finally:
            app.state.active_live_sockets.discard(websocket)
            await agent._emit("voice_listening", {"listening": False, "model": model_name, "voice": voice_name})
            try:
                await websocket.close()
            except Exception:
                pass

    return app
