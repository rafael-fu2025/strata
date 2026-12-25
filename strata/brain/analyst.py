"""Primary Custom AI Visual Reasoning & 2-Stage Self-Verification Brain for Strata.

Routes visual analysis, strategy, UI reasoning, follow-up hints/corrections, and
reactive screen-change coaching to the user's active configured Custom AI provider
and model (Anthropic-compatible or OpenAI-compatible vision endpoints), with clean
fallback to built-in vision APIs and `ModelRouter`.

100% generalized across all Windows applications, canvases, forms, grids, and UIs —
zero app-specific or domain-specific hardcoded rules.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from strata.config import CustomProvider, StrataConfig, format_model_display_name
from strata.desktop.controller import DesktopController
from strata.desktop.grounding import (
    _resolve_active_custom_vision_provider,
    _strip_model_json_wrappers,
    render_coordinate_grid_jpeg,
)
from strata.providers.keys import KeyPoolManager
from strata.providers.router import ModelRouter


_VALID_ACTION_KINDS = {"click", "click_pair", "drag", "annotate", "draw", "hotkey", "type", "wait", "done"}
_VALID_ANNOTATION_SHAPES = {"arrow", "circle", "box", "underline", "freehand"}


def _coerce_norm_points(raw: Any) -> list[list[float]]:
    """Validates a freehand stroke as a list of normalized 0..1000 `[x, y]` pairs (>= 2 points)."""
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
        if x != x or y != y:
            continue
        out.append([round(max(0.0, min(1000.0, x)), 1), round(max(0.0, min(1000.0, y)), 1)])
    return out if len(out) >= 2 else []


def _coerce_norm_xy(raw: Any) -> list[float] | None:
    """Validates a `[x, y]` normalized 0..1000 coordinate pair."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    try:
        x = float(raw[0])
        y = float(raw[1])
    except (TypeError, ValueError):
        return None
    if x != x or y != y:
        return None
    return [round(max(0.0, min(1000.0, x)), 1), round(max(0.0, min(1000.0, y)), 1)]


@dataclass
class BrainAnalysisResult:
    """Structured result from the Custom AI visual reasoning & self-verification brain."""

    ok: bool
    answer: str
    detailed_reasoning: str = ""
    verified: bool = False
    verification_note: str = ""
    recommended_action: dict[str, Any] | None = None
    confidence: float = 0.0
    model_used: str = ""
    provider_name: str = ""
    latency_ms: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "answer": self.answer,
            "detailed_reasoning": self.detailed_reasoning,
            "verified": self.verified,
            "verification_note": self.verification_note,
            "recommended_action": self.recommended_action,
            "confidence": self.confidence,
            "model_used": self.model_used,
            "provider_name": self.provider_name,
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


def _condense_voice_answer(text: str, max_words: int = 25) -> str:
    """Normalizes and caps a spoken answer cleanly at `max_words` words."""
    clean = re.sub(r"[`*_#]+", "", text or "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return ""
    words = clean.split()
    if len(words) <= max_words:
        return clean
    # Prefer the first complete sentence if it fits comfortably.
    first_sent = re.split(r"(?<=[.!?])\s+", clean, maxsplit=1)[0].strip()
    if first_sent and len(first_sent.split()) <= max_words:
        return first_sent
    trimmed = " ".join(words[:max_words]).rstrip(",;:-")
    if trimmed and trimmed[-1] not in ".!?":
        trimmed += "."
    return trimmed


def _clamp_confidence(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN guard
        return default
    if num > 1.0 and num <= 100.0:
        num = num / 100.0
    return round(max(0.0, min(1.0, num)), 3)


def _normalize_recommended_action(raw: Any) -> dict[str, Any] | None:
    """Normalizes candidate/recommended action payload; returns None when kind is none/invalid."""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "none").strip().lower()
    if kind in ("", "none", "null", "noop"):
        return None
    if kind not in _VALID_ACTION_KINDS:
        return None

    target = str(raw.get("target") or "").strip()
    to_target = str(raw.get("to_target") or "").strip()
    note = str(raw.get("note") or "").strip()
    shape = str(raw.get("shape") or "").strip().lower()
    points = _coerce_norm_points(raw.get("points"))
    if shape and shape not in _VALID_ANNOTATION_SHAPES:
        shape = "arrow" if to_target else "circle"
    if kind == "annotate" and not shape:
        shape = "freehand" if points else ("arrow" if to_target else "circle")
    if kind == "draw" and not shape:
        shape = "freehand"

    action: dict[str, Any] = {
        "kind": kind,
        "target": target,
        "to_target": to_target,
        "note": note,
        "shape": shape,
        "points": points,
    }
    if kind == "hotkey":
        raw_keys = raw.get("keys")
        if isinstance(raw_keys, list):
            keys = [str(k).strip().lower() for k in raw_keys if str(k).strip()]
            if keys:
                action["keys"] = keys
        elif isinstance(raw_keys, str) and raw_keys.strip():
            action["keys"] = [k.strip().lower() for k in re.split(r"[+,\s]+", raw_keys) if k.strip()]
    elif kind == "type":
        text_val = raw.get("text")
        if text_val is not None:
            action["text"] = str(text_val)
        if "press_enter" in raw:
            action["press_enter"] = bool(raw.get("press_enter"))
    if raw.get("color"):
        action["color"] = str(raw["color"]).strip().lower()
    for win_key in ("window_hint", "from_window", "to_window"):
        wval = str(raw.get(win_key) or "").strip()
        if wval:
            action[win_key] = wval
    from_xy = _coerce_norm_xy(raw.get("from_xy") or raw.get("xy"))
    to_xy = _coerce_norm_xy(raw.get("to_xy"))
    if from_xy is not None:
        action["from_xy"] = from_xy
    if to_xy is not None:
        action["to_xy"] = to_xy

    # Validate minimum required payload for the chosen action kind
    if kind in ("wait", "done"):
        return action
    if kind in ("click", "annotate") and not target and from_xy is None and not points:
        return None
    if kind == "draw" and not points:
        return None
    if kind in ("drag", "click_pair") and ((not target or not to_target) and (from_xy is None or to_xy is None)):
        return None
    if kind == "hotkey" and not action.get("keys") and not target:
        return None
    if kind == "type" and not action.get("text") and not target:
        return None
    return action


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Robustly extracts a JSON object from model output (stripping think tags & code fences)."""
    cleaned = _strip_model_json_wrappers(raw_text)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Balanced brace scan to find the first valid JSON object in mixed prose/JSON replies
    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(cleaned)):
            ch = cleaned[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidate = cleaned[start : idx + 1]
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict):
                                return parsed
                        except json.JSONDecodeError:
                            break
        start = cleaned.find("{", start + 1)
    return None


def _parse_analysis_payload(
    raw_text: str,
    *,
    model_used: str,
    provider_name: str,
    latency_ms: float,
    max_answer_words: int = 25,
) -> tuple[BrainAnalysisResult, list[str]]:
    """Parses structured 2-stage JSON (or flat schema / plain-text fallback) into BrainAnalysisResult."""
    stripped_raw = (raw_text or "").lstrip()
    if stripped_raw.startswith("Processed locally via Strata Offline Core:") or (
        stripped_raw.startswith("[Strata ") and "fallback]" in stripped_raw[:120]
    ):
        return (
            BrainAnalysisResult(
                ok=True,
                answer="Offline core active. Configure a Custom AI provider for visual analysis.",
                detailed_reasoning=stripped_raw[:400],
                verified=False,
                verification_note="Offline/fallback router response (no live vision model).",
                recommended_action=None,
                confidence=0.25,
                model_used=model_used,
                provider_name=provider_name,
                latency_ms=latency_ms,
            ),
            ["offline_fallback"],
        )

    data = _extract_json_object(raw_text)
    if data is None:
        fallback_clean = _strip_model_json_wrappers(raw_text)
        answer = _condense_voice_answer(fallback_clean, max_words=max_answer_words) or "Unable to parse screen analysis."
        return (
            BrainAnalysisResult(
                ok=bool(fallback_clean),
                answer=answer,
                detailed_reasoning=fallback_clean[:1200],
                verified=False,
                verification_note="Unstructured response; could not verify structured self-check fields.",
                recommended_action=None,
                confidence=0.35 if fallback_clean else 0.0,
                model_used=model_used,
                provider_name=provider_name,
                latency_ms=latency_ms,
                error="" if fallback_clean else "Empty model response.",
            ),
            ["unstructured_response"],
        )

    observed = str(data.get("observed_state") or "").strip()
    detailed = str(data.get("detailed_reasoning") or "").strip()
    if observed and observed not in detailed:
        detailed = f"Observed: {observed}\n{detailed}".strip() if detailed else f"Observed: {observed}"

    raw_action = data.get("recommended_action")
    if raw_action is None:
        raw_action = data.get("candidate_action")
    recommended_action = _normalize_recommended_action(raw_action)

    ver_block = data.get("verification") if isinstance(data.get("verification"), dict) else {}
    raw_discrepancies = ver_block.get("discrepancies")
    if raw_discrepancies is None:
        raw_discrepancies = data.get("discrepancies")
    discrepancies: list[str] = []
    if isinstance(raw_discrepancies, list):
        discrepancies = [str(d).strip() for d in raw_discrepancies if str(d).strip()]
    elif isinstance(raw_discrepancies, str) and raw_discrepancies.strip():
        discrepancies = [raw_discrepancies.strip()]

    # Determine verification status strictly from nested verification block or top-level flag
    if "verified" in ver_block:
        verified = bool(ver_block.get("verified"))
    elif "verified" in data:
        verified = bool(data.get("verified"))
    else:
        verified = False

    # Enforce consistency: if any explicit sub-check failed or discrepancies remain, verified must be False
    for check_key in ("origin_exists_as_described", "target_valid_and_unobstructed", "consistent_with_user_hint"):
        if check_key in ver_block and ver_block[check_key] is False:
            verified = False
            if check_key not in discrepancies:
                discrepancies.append(f"{check_key}=false")
    if discrepancies:
        verified = False

    verification_note = str(
        ver_block.get("verification_note")
        or data.get("verification_note")
        or ("; ".join(discrepancies) if discrepancies else ("Verified against visible screen." if verified else ""))
    ).strip()

    raw_answer = str(data.get("answer") or "").strip()
    if not raw_answer and detailed:
        raw_answer = detailed
    answer = _condense_voice_answer(raw_answer, max_words=max_answer_words) or "Analyzed the current screen."

    confidence = _clamp_confidence(
        data.get("confidence", ver_block.get("confidence")),
        default=0.85 if verified else 0.45,
    )

    return (
        BrainAnalysisResult(
            ok=True,
            answer=answer,
            detailed_reasoning=detailed,
            verified=verified,
            verification_note=verification_note,
            recommended_action=recommended_action,
            confidence=confidence,
            model_used=model_used,
            provider_name=provider_name,
            latency_ms=latency_ms,
        ),
        discrepancies,
    )


def _format_desktop_layout_summary(
    monitors: list[Any] | None,
    open_windows: list[Any] | None,
    *,
    multi_monitor_capture: bool = False,
) -> str:
    """Formats a compact, generalized multi-monitor + open-windows layout summary for the vision brain."""
    lines: list[str] = []
    if monitors:
        mon_parts: list[str] = []
        for m in monitors:
            idx = getattr(m, "index", 1)
            is_prim = bool(getattr(m, "is_primary", idx == 1))
            mx = int(getattr(m, "x", 0))
            my = int(getattr(m, "y", 0))
            mw = int(getattr(m, "width", 1920))
            mh = int(getattr(m, "height", 1080))
            scale = float(getattr(m, "scale_factor", 1.0) or 1.0)
            prim_tag = " primary" if is_prim else ""
            mon_parts.append(f"Monitor {idx}{prim_tag}: {mw}x{mh} at ({mx},{my}) {int(round(scale * 100))}%")
        cap_note = (
            " (attached screenshot spans ALL monitors with top-corner Monitor badges)"
            if multi_monitor_capture and len(monitors) > 1
            else ""
        )
        lines.append(f"Monitors ({len(monitors)}){cap_note}: " + "; ".join(mon_parts))

    if open_windows:
        win_lines: list[str] = []
        for w in open_windows[:12]:
            title = str(getattr(w, "title", "") or "").strip()
            if not title:
                continue
            proc = str(getattr(w, "process_name", "") or "").strip()
            midx = int(getattr(w, "monitor_index", 1))
            if getattr(w, "is_minimized", False):
                state = "minimized"
            elif getattr(w, "is_foreground", False):
                state = "active"
            else:
                state = "visible"
            wx = int(getattr(w, "x", 0))
            wy = int(getattr(w, "y", 0))
            ww = int(getattr(w, "width", 0))
            wh = int(getattr(w, "height", 0))
            proc_tag = f" ({proc})" if proc else ""
            rect_tag = f" rect=({wx},{wy},{ww}x{wh})" if not getattr(w, "is_minimized", False) and ww > 0 else ""
            win_lines.append(f"- [M{midx}, {state}] {title[:90]}{proc_tag}{rect_tag}")
        if win_lines:
            lines.append("Open windows (front-to-back Z-order):\n" + "\n".join(win_lines))

    return "\n".join(lines).strip()


def _format_context_sections(
    *,
    window_title: str,
    screen_width: int,
    screen_height: int,
    include_grid: bool,
    task_mode: str,
    user_hint: str,
    recent_history: list[dict[str, str]] | None,
    memories: list[str] | None,
    monitors: list[Any] | None = None,
    open_windows: list[Any] | None = None,
    multi_monitor_capture: bool = False,
) -> str:
    parts: list[str] = [
        f"Active window: {window_title or 'Unknown'} ({screen_width}x{screen_height}).",
        f"Task mode: {task_mode}.",
    ]
    layout_summary = _format_desktop_layout_summary(
        monitors, open_windows, multi_monitor_capture=multi_monitor_capture
    )
    if layout_summary:
        parts.append("Desktop layout:\n" + layout_summary)
    if include_grid:
        parts.append(
            "Image coordinate ruler: A cyan 0..1000 normalized grid is overlaid on this screenshot "
            "(major ticks every 100 units on all 4 edges, minor lines every 50, yellow interior anchors). "
            "Use the visible pixels and ruler anchors to verify exact locations, alignments, and spatial relationships."
        )
    if user_hint.strip():
        parts.append(f"USER HINT / CORRECTION (HIGH PRIORITY — verify and honor strictly): {user_hint.strip()}")
    if memories:
        clean_mem = [str(m).strip() for m in memories if str(m).strip()][:8]
        if clean_mem:
            parts.append("Relevant user memories/preferences:\n" + "\n".join(f"- {m}" for m in clean_mem))
    if recent_history:
        turns: list[str] = []
        for item in recent_history[-8:]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user").strip()
            content = str(item.get("content") or item.get("text") or "").strip()
            if content:
                turns.append(f"- {role}: {content[:180]}")
        if turns:
            parts.append("Recent conversation context:\n" + "\n".join(turns))
    return "\n\n".join(parts)


_SYSTEM_PROMPT = (
    "You are Strata's primary high-IQ visual reasoning and verification brain for any Windows application, "
    "website, tool, form, document, canvas, diagram, or game. "
    "You MUST follow a strict 2-stage visual grounding protocol before giving any answer or action:\n"
    "STAGE 1 (OBSERVE): Carefully read the exact visible state from the pixels — labels, text, UI controls, "
    "objects, positions, occupied vs empty slots, active selections, paths, and any visible rules or constraints, "
    "plus any user hint or correction.\n"
    "STAGE 2 (VERIFY): Before recommending any move, click, drag, annotation, shortcut, or factual answer, "
    "explicitly audit your candidate against the visible pixels:\n"
    "  1. Does the starting object/element actually exist at the described location and match its visible identity?\n"
    "  2. Is the target location/element valid, unobstructed, and strictly legal under all visible rules/constraints?\n"
    "  3. Does the recommendation respect the user's goal and any user hint/correction without hallucinating?\n"
    "If any check fails, revise until strictly legal and verified — or set candidate_action.kind='none' and "
    "set verification.verified=false with the discrepancy clearly noted.\n\n"
    "ACTION RULES:\n"
    "- For static UI callouts (buttons, inputs, menus, icons), set candidate_action.target to the exact visible "
    "label and leave to_target=''. NEVER set to_target for static UI elements.\n"
    "- Set to_target ONLY for physical A->B moves, drags, or directional arrows from an origin to a destination.\n"
    "- When working with files or folders, ALWAYS specify the exact filename AND file extension/type (e.g. "
    "'.pdf', '.zip', '.png', 'folder') and inspect icon badges/Type columns so similarly-named files are never confused.\n"
    "- When multiple windows or monitors are visible, include optional `window_hint` (or `from_window`/`to_window` "
    "for cross-window actions) in candidate_action so grounding targets the exact window.\n"
    "- In task_mode='tutor', prefer kind='annotate' (shape='arrow' for A->B moves, 'circle' for single targets, "
    "or shape='freehand' with `points` [[x,y],...] normalized 0..1000 for a stroke) instead of clicking or dragging directly.\n"
    "- Keep `answer` strictly <= 25 words, natural for voice readout, grounded ONLY in verified visible facts.\n"
    "Return ONLY valid JSON matching the requested schema, with no markdown fences or extra prose."
)


_SCHEMA_INSTRUCTION = (
    "Return ONLY one JSON object with fields in this exact order:\n"
    "{\n"
    '  "observed_state": "<exact visible objects, labels, positions, occupied vs empty spots, constraints>",\n'
    '  "candidate_action": {\n'
    '    "kind": "none|click|drag|annotate|draw|hotkey|type",\n'
    '    "target": "<exact visible label or spatial visual description of origin/target>",\n'
    '    "to_target": "<ONLY for A->B move/drag/directional arrow; empty string otherwise>",\n'
    '    "window_hint": "<optional window title/app name when targeting a specific window>",\n'
    '    "from_window": "<optional source window title/app name for cross-window drag/arrow>",\n'
    '    "to_window": "<optional destination window title/app name for cross-window drag/arrow>",\n'
    '    "note": "<short label for on-screen annotation>",\n'
    '    "shape": "arrow|circle|box|underline|freehand",\n'
    '    "points": [],\n'
    '    "keys": [],\n'
    '    "text": ""\n'
    "  },\n"
    '  "verification": {\n'
    '    "origin_exists_as_described": true,\n'
    '    "target_valid_and_unobstructed": true,\n'
    '    "consistent_with_user_hint": true,\n'
    '    "discrepancies": [],\n'
    '    "verified": true,\n'
    '    "verification_note": "<concise proof against visible pixels>"\n'
    "  },\n"
    '  "answer": "<concise <= 25 words spoken reply grounded strictly in verified pixels>",\n'
    '  "detailed_reasoning": "<concise step-by-step observation and verification reasoning>",\n'
    '  "confidence": 0.92\n'
    "}"
)


def _build_openai_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    return clean if clean.endswith("/chat/completions") else f"{clean}/chat/completions"


def _build_anthropic_url(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if clean.endswith("/messages"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/messages"
    return f"{clean}/v1/messages"


class CustomAIAnalyst:
    """High-IQ visual reasoning & self-verifying brain powered by the user's configured Custom AI."""

    def __init__(
        self,
        config: StrataConfig | None = None,
        router: ModelRouter | None = None,
        *,
        provider_router: ModelRouter | None = None,
        timeout: float = 28.0,
        enable_self_critique: bool = True,
    ) -> None:
        self.config = config
        self.router = router or provider_router
        self.timeout = timeout
        self.enable_self_critique = enable_self_critique

    def resolve_active_model(
        self,
        cfg: StrataConfig | None = None,
        key_pool: KeyPoolManager | None = None,
    ) -> tuple[str, str, str]:
        """Returns `(provider_name, model_display, provider_spec)` for the active brain backend."""
        target_cfg = cfg or self.config
        if target_cfg is None:
            return "Strata Local", "Strata Offline Core", "local:heuristic"

        active_spec = (getattr(target_cfg, "active_provider", "") or "").strip()

        # 1. Explicit custom provider selected as active_provider
        if active_spec.startswith("custom:"):
            cp, model_id, display_label = _resolve_active_custom_vision_provider(target_cfg)
            if cp is not None:
                return cp.name, display_label, f"custom:{cp.id}:{model_id}"

        # 2. Explicit non-local built-in provider (openai/anthropic/gemini/openrouter/cli/ollama)
        if active_spec and active_spec != "local:heuristic" and ":" in active_spec:
            vendor, model = active_spec.split(":", 1)
            vendor_low = vendor.lower()
            model_clean = model.strip() or getattr(target_cfg, "active_model", "") or "auto"
            has_creds = True
            if key_pool is not None and vendor_low in ("openai", "anthropic", "gemini", "openrouter"):
                has_creds = key_pool.has_any_key(vendor_low)
            if has_creds:
                vendor_names = {
                    "openai": "OpenAI",
                    "anthropic": "Anthropic",
                    "gemini": "Google Gemini",
                    "openrouter": "OpenRouter",
                    "ollama": "Ollama",
                    "cli": f"{model_clean.capitalize()} CLI",
                }
                return (
                    vendor_names.get(vendor_low, vendor_low.capitalize()),
                    format_model_display_name(model_clean) or model_clean,
                    active_spec,
                )

        # 3. Any enabled Custom Provider configured (even if active_provider is still local:heuristic)
        cp, model_id, display_label = _resolve_active_custom_vision_provider(target_cfg)
        if cp is not None:
            return cp.name, display_label, f"custom:{cp.id}:{model_id}"

        return "Strata Local", "Strata Offline Core", active_spec or "local:heuristic"

    def _resolve_custom_endpoint(
        self,
        cfg: StrataConfig,
        key_pool: KeyPoolManager,
    ) -> tuple[CustomProvider | None, str, str]:
        """Resolves a usable CustomProvider when active_provider is custom or falls back to custom."""
        active_spec = (getattr(cfg, "active_provider", "") or "").strip()
        if active_spec.startswith("custom:"):
            cp, model_id, display = _resolve_active_custom_vision_provider(cfg)
            return cp, model_id, display

        # Respect explicit built-in providers when their keys/runtime are ready
        if active_spec and active_spec != "local:heuristic" and ":" in active_spec:
            vendor = active_spec.split(":", 1)[0].lower()
            if vendor in ("cli", "ollama"):
                return None, "", ""
            if vendor in ("openai", "anthropic", "gemini", "openrouter") and key_pool.has_any_key(vendor):
                return None, "", ""

        cp, model_id, display = _resolve_active_custom_vision_provider(cfg)
        return cp, model_id, display

    _NO_THINK_UNSUPPORTED: set[tuple[str, str]] = set()

    async def _call_openai_vision(
        self,
        base_url: str,
        api_key: str,
        model_id: str,
        b64_img: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 3072,
        extra_headers: dict[str, str] | None = None,
        no_thinking: bool = True,
    ) -> str:
        url = _build_openai_url(base_url)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"
        if extra_headers:
            headers.update(extra_headers)
        body: dict[str, Any] = {
            "model": model_id,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                        },
                        {"type": "text", "text": user_prompt},
                    ],
                },
            ],
        }
        cache_key = (url, model_id)
        added_no_think = False
        if no_thinking and cache_key not in self._NO_THINK_UNSUPPORTED:
            body["reasoning_effort"] = "none"
            added_no_think = True

        def _extract_choice_text(payload_data: dict[str, Any]) -> tuple[str, str, bool]:
            ch_list = payload_data.get("choices") or []
            if not ch_list:
                return "", "", False
            ch0 = ch_list[0] or {}
            msg0 = ch0.get("message") or {}
            raw_c = msg0.get("content", "")
            if isinstance(raw_c, list):
                txt = "".join(
                    str(part.get("text", "")) for part in raw_c if isinstance(part, dict)
                ).strip()
            else:
                txt = str(raw_c or "").strip()
            has_reasoning = bool(msg0.get("reasoning_content"))
            return txt, str(ch0.get("finish_reason") or ""), has_reasoning

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(url, headers=headers, json=body)
            if added_no_think and getattr(resp, "status_code", 200) in (400, 422):
                self._NO_THINK_UNSUPPORTED.add(cache_key)
                body.pop("reasoning_effort", None)
                resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
            text_out, finish_reason, has_reasoning = _extract_choice_text(data)
            # Some proxies treat reasoning_effort="none" as thinking or exhaust max_tokens inside reasoning_content
            if added_no_think and not text_out and (has_reasoning or finish_reason == "length"):
                self._NO_THINK_UNSUPPORTED.add(cache_key)
                body.pop("reasoning_effort", None)
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
                text_out, _fr2, _hr2 = _extract_choice_text(data)
        return text_out

    async def _call_anthropic_vision(
        self,
        base_url: str,
        api_key: str,
        model_id: str,
        b64_img: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 3072,
        extra_headers: dict[str, str] | None = None,
        no_thinking: bool = True,
    ) -> str:
        url = _build_anthropic_url(base_url)
        headers: dict[str, str] = {
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        if api_key.strip():
            headers["x-api-key"] = api_key.strip()
        if extra_headers:
            headers.update(extra_headers)
        body: dict[str, Any] = {
            "model": model_id,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": b64_img,
                            },
                        },
                        {"type": "text", "text": user_prompt},
                    ],
                }
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        blocks = data.get("content") or []
        return "".join(
            str(blk.get("text", ""))
            for blk in blocks
            if isinstance(blk, dict) and blk.get("type", "text") == "text"
        ).strip()

    async def _call_gemini_vision(
        self,
        api_key: str,
        model_id: str,
        b64_img: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 3072,
        no_thinking: bool = True,
    ) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        gen_cfg: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        cache_key = (url, model_id)
        added_no_think = False
        if no_thinking and cache_key not in self._NO_THINK_UNSUPPORTED:
            low_mid = model_id.lower()
            if "2.5" in low_mid:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            else:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
            added_no_think = True
        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "generationConfig": gen_cfg,
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                        {"text": user_prompt},
                    ],
                }
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(url, params={"key": api_key.strip()}, json=payload)
            if added_no_think and getattr(resp, "status_code", 200) in (400, 422):
                self._NO_THINK_UNSUPPORTED.add(cache_key)
                gen_cfg.pop("thinkingConfig", None)
                resp = await client.post(url, params={"key": api_key.strip()}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates") or []
        parts = (candidates[0].get("content", {}).get("parts") or []) if candidates else []
        return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()

    async def _invoke_vision_model(
        self,
        cfg: StrataConfig,
        key_pool: KeyPoolManager,
        b64_img: str,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 3072,
        no_thinking: bool = True,
    ) -> tuple[str, str, str, bool]:
        """Invokes the best multimodal provider, returning `(raw_text, model_used, provider_name, used_vision)`."""
        cp, model_id, display_label = self._resolve_custom_endpoint(cfg, key_pool)
        if cp is not None:
            chosen_model = model_id or cp.default_model
            async def _call_custom(api_key: str) -> str:
                if cp.api_format == "anthropic_compatible":
                    return await self._call_anthropic_vision(
                        cp.base_url,
                        api_key,
                        chosen_model,
                        b64_img,
                        system_prompt,
                        user_prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        extra_headers=cp.extra_headers,
                        no_thinking=no_thinking,
                    )
                return await self._call_openai_vision(
                    cp.base_url,
                    api_key,
                    chosen_model,
                    b64_img,
                    system_prompt,
                    user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra_headers=cp.extra_headers,
                    no_thinking=no_thinking,
                )

            if cp.requires_api_key or key_pool.has_any_key(cp.pool_key):
                raw_text = await key_pool.execute_with_failover(cp.pool_key, _call_custom)
            else:
                raw_text = await _call_custom("")
            return raw_text, display_label or chosen_model, cp.name, True

        # Built-in vision APIs when configured as active_provider
        active_spec = (getattr(cfg, "active_provider", "") or "").strip()
        if ":" in active_spec:
            vendor, model_part = active_spec.split(":", 1)
            vendor_low = vendor.lower()
            model_clean = model_part.strip()
            if vendor_low == "openai" and key_pool.has_any_key("openai"):
                mid = model_clean or "gpt-5.2"
                raw_text = await key_pool.execute_with_failover(
                    "openai",
                    lambda key: self._call_openai_vision(
                        "https://api.openai.com/v1",
                        key,
                        mid,
                        b64_img,
                        system_prompt,
                        user_prompt,
                        temperature=temperature,
                    ),
                )
                return raw_text, format_model_display_name(mid) or mid, "OpenAI", True
            if vendor_low == "openrouter" and key_pool.has_any_key("openrouter"):
                mid = model_clean or "auto"
                raw_text = await key_pool.execute_with_failover(
                    "openrouter",
                    lambda key: self._call_openai_vision(
                        "https://openrouter.ai/api/v1",
                        key,
                        mid,
                        b64_img,
                        system_prompt,
                        user_prompt,
                        temperature=temperature,
                    ),
                )
                return raw_text, format_model_display_name(mid) or mid, "OpenRouter", True
            if vendor_low == "anthropic" and key_pool.has_any_key("anthropic"):
                mid = model_clean or "claude-sonnet-4-5"
                raw_text = await key_pool.execute_with_failover(
                    "anthropic",
                    lambda key: self._call_anthropic_vision(
                        "https://api.anthropic.com/v1",
                        key,
                        mid,
                        b64_img,
                        system_prompt,
                        user_prompt,
                        temperature=temperature,
                    ),
                )
                return raw_text, format_model_display_name(mid) or mid, "Anthropic", True
            if vendor_low == "gemini" and key_pool.has_any_key("gemini"):
                mid = model_clean or "gemini-4-carbon"
                raw_text = await key_pool.execute_with_failover(
                    "gemini",
                    lambda key: self._call_gemini_vision(
                        key,
                        mid,
                        b64_img,
                        system_prompt,
                        user_prompt,
                        temperature=temperature,
                    ),
                )
                return raw_text, format_model_display_name(mid) or mid, "Google Gemini", True

        # Clean fallback to ModelRouter (CLI subscriptions, Ollama, or offline heuristic)
        router = self.router or ModelRouter(cfg, key_pool)
        provider_name, model_display, _spec = self.resolve_active_model(cfg, key_pool)
        raw_text = await router.complete(
            user_prompt,
            system=system_prompt,
            provider_spec=active_spec or None,
            timeout=self.timeout,
        )
        return raw_text, model_display, provider_name, False

    async def analyze_screen(
        self,
        user_goal: str,
        *,
        desktop: DesktopController,
        key_pool: KeyPoolManager,
        recent_history: list[dict[str, str]] | None = None,
        memories: list[str] | None = None,
        user_hint: str = "",
        include_grid: bool = True,
        task_mode: str = "assist",
    ) -> BrainAnalysisResult:
        """Captures the live screen (respecting Privacy Shield) and runs 2-stage verified visual reasoning."""
        t0 = time.perf_counter()
        cfg = desktop.config or self.config or StrataConfig()
        provider_name, model_display, _spec = self.resolve_active_model(cfg, key_pool)

        window_title = await asyncio.to_thread(desktop.get_active_window_title)
        if desktop.is_window_excluded(window_title):
            elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
            return BrainAnalysisResult(
                ok=False,
                answer="Privacy Shield is active on this window.",
                detailed_reasoning=f"Capture blocked because '{window_title}' is in privacy_excluded_windows.",
                verified=False,
                verification_note=f"Blocked by Privacy Shield ('{window_title}').",
                recommended_action=None,
                confidence=0.0,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=elapsed,
                error="Blocked by Privacy Shield.",
            )

        # Gather live multi-monitor & open-windows layout (filtering out privacy-excluded windows)
        monitors: list[Any] = []
        open_windows: list[Any] = []
        try:
            if hasattr(desktop, "get_monitors"):
                monitors = await asyncio.to_thread(desktop.get_monitors)
        except Exception:
            monitors = []
        try:
            if hasattr(desktop, "list_windows"):
                raw_windows = await asyncio.to_thread(desktop.list_windows, True)
                open_windows = [
                    w for w in raw_windows if not desktop.is_window_excluded(str(getattr(w, "title", "") or ""))
                ]
        except Exception:
            open_windows = []

        multi_monitor_capture = len(monitors) > 1 and hasattr(desktop, "capture_all_monitors_jpeg")
        if multi_monitor_capture:
            jpeg_bytes, was_redacted, _ox, _oy, sw, sh = await asyncio.to_thread(
                desktop.capture_all_monitors_jpeg,
                max_width=1920,
                quality=82,
                draw_grid=False,
            )
        else:
            jpeg_bytes, was_redacted, sw, sh = await asyncio.to_thread(
                desktop.capture_screen_jpeg,
                window_title,
                max_width=1440,
                quality=84,
                draw_grid=False,
            )
        if was_redacted:
            elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
            return BrainAnalysisResult(
                ok=False,
                answer="Privacy Shield is active on this window.",
                detailed_reasoning=f"Screen frame redacted by Privacy Shield for '{window_title}'.",
                verified=False,
                verification_note="Blocked by Privacy Shield.",
                recommended_action=None,
                confidence=0.0,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=elapsed,
                error="Blocked by Privacy Shield.",
            )

        if include_grid:
            image_bytes = await asyncio.to_thread(render_coordinate_grid_jpeg, jpeg_bytes, quality=84)
        else:
            image_bytes = jpeg_bytes
        b64_img = base64.b64encode(image_bytes).decode("ascii")

        context_block = _format_context_sections(
            window_title=window_title,
            screen_width=sw,
            screen_height=sh,
            include_grid=include_grid,
            task_mode=task_mode,
            user_hint=user_hint,
            recent_history=recent_history,
            memories=memories,
            monitors=monitors,
            open_windows=open_windows,
            multi_monitor_capture=multi_monitor_capture,
        )
        mode_guidance = ""
        if task_mode == "tutor":
            mode_guidance = (
                "TUTOR MODE IS ACTIVE: Do not ask to execute clicks/drags directly; instead recommend "
                "kind='annotate' with the exact target (and to_target ONLY for a physical A->B move) "
                "and give ONE crisp coaching instruction."
            )
        elif task_mode == "reactive":
            mode_guidance = (
                "REACTIVE SCREEN-CHANGE MODE: The user just performed an on-screen action. "
                "Keep `answer` ultra-concise (<= 18 words). Only recommend an action if clearly helpful right now."
            )

        user_prompt = (
            f"USER GOAL: {user_goal.strip() or 'Analyze what is currently visible on screen.'}\n\n"
            f"{context_block}\n\n"
            f"{mode_guidance}\n\n"
            f"{_SCHEMA_INSTRUCTION}"
        ).strip()

        max_words = 18 if task_mode == "reactive" else 25

        try:
            raw_text, used_model, used_provider, used_vision = await self._invoke_vision_model(
                cfg,
                key_pool,
                b64_img,
                _SYSTEM_PROMPT,
                user_prompt,
                temperature=0.1,
            )
        except Exception as exc:
            elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
            return BrainAnalysisResult(
                ok=False,
                answer="Custom AI brain request failed.",
                detailed_reasoning=str(exc),
                verified=False,
                verification_note=f"Provider error: {str(exc)[:180]}",
                recommended_action=None,
                confidence=0.0,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=elapsed,
                error=str(exc)[:240],
            )

        elapsed_stage1 = round((time.perf_counter() - t0) * 1000.0, 1)
        result, discrepancies = _parse_analysis_payload(
            raw_text,
            model_used=used_model,
            provider_name=used_provider,
            latency_ms=elapsed_stage1,
            max_answer_words=max_words,
        )

        # Adaptive Stage-2 Self-Critique Pass: run ONLY when vision was used and Stage 1
        # flagged unverified status, discrepancies, or low confidence (< 0.72).
        needs_critique = (
            self.enable_self_critique
            and used_vision
            and (not result.verified or bool(discrepancies) or result.confidence < 0.72)
        )
        if needs_critique:
            critique_prompt = (
                "STAGE-2 STRICT VISUAL AUDIT.\n"
                f"Original user goal: {user_goal.strip()}\n"
                + (f"User hint / correction: {user_hint.strip()}\n" if user_hint.strip() else "")
                + f"Previous Stage-1 analysis JSON:\n{raw_text[:2400]}\n\n"
                "Re-examine the attached screenshot pixel by pixel. Audit every claim in observed_state, "
                "candidate_action, and answer:\n"
                "- Confirm the starting object/control exists exactly where claimed.\n"
                "- Confirm the target/path is strictly legal, unobstructed, and honors all visible constraints and user hints.\n"
                "- If Stage-1 had any error, hallucination, or discrepancy, replace it with a strictly verified "
                "correction (or set candidate_action.kind='none' and honestly note what is unclear).\n\n"
                f"{_SCHEMA_INSTRUCTION}"
            )
            try:
                raw_stage2, used_model2, used_provider2, _ = await self._invoke_vision_model(
                    cfg,
                    key_pool,
                    b64_img,
                    _SYSTEM_PROMPT,
                    critique_prompt,
                    temperature=0.0,
                )
                elapsed_total = round((time.perf_counter() - t0) * 1000.0, 1)
                result2, _disc2 = _parse_analysis_payload(
                    raw_stage2,
                    model_used=used_model2,
                    provider_name=used_provider2,
                    latency_ms=elapsed_total,
                    max_answer_words=max_words,
                )
                if result2.ok:
                    if result2.verification_note and "stage-2" not in result2.verification_note.lower():
                        result2.verification_note = f"Stage-2 verified: {result2.verification_note}"
                    return result2
            except Exception:
                # Preserve Stage-1 result cleanly if Stage-2 critique fails transiently
                result.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        return result

    async def plan_takeover_step(
        self,
        goal: str,
        *,
        desktop: DesktopController,
        key_pool: KeyPoolManager,
        target_hwnd: int = 0,
        target_window_title: str = "",
        step_history: list[str] | None = None,
        last_attempt_note: str = "",
        memories: list[str] | None = None,
    ) -> BrainAnalysisResult:
        """Single-shot low-latency visual planner for silent Autonomous Takeover Mode.

        Captures the target window directly with a 0..1000 coordinate ruler grid and returns
        both the verified next action AND exact normalized `from_xy`/`to_xy` coordinates in ONE
        vision call (model reasoning left on) (eliminating any second grounding LLM round-trip).
        """
        t0 = time.perf_counter()
        cfg = desktop.config or self.config or StrataConfig()
        provider_name, model_display, _spec = self.resolve_active_model(cfg, key_pool)

        win_title = target_window_title or await asyncio.to_thread(desktop.get_active_window_title)
        if desktop.is_window_excluded(win_title):
            return BrainAnalysisResult(
                ok=False,
                answer="Privacy Shield active.",
                verified=False,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                error="Blocked by Privacy Shield.",
            )

        origin_x, origin_y = 0, 0
        if target_hwnd and hasattr(desktop, "capture_window_jpeg"):
            jpeg_bytes, was_redacted, origin_x, origin_y, sw, sh = await asyncio.to_thread(
                desktop.capture_window_jpeg,
                target_hwnd,
                max_width=1024,
                quality=76,
                draw_grid=False,
            )
        else:
            jpeg_bytes, was_redacted, sw, sh = await asyncio.to_thread(
                desktop.capture_screen_jpeg,
                win_title,
                max_width=1024,
                quality=76,
                draw_grid=False,
            )

        if was_redacted:
            return BrainAnalysisResult(
                ok=False,
                answer="Privacy Shield active.",
                verified=False,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                error="Blocked by Privacy Shield.",
            )

        gridded = await asyncio.to_thread(render_coordinate_grid_jpeg, jpeg_bytes, quality=76)
        b64_img = base64.b64encode(gridded).decode("ascii")

        hist_txt = "\n".join(f"- {s}" for s in (step_history or [])[-5:]) or "(none yet)"
        mem_txt = "\n".join(f"- {m}" for m in (memories or [])[:4])
        takeover_prompt = (
            f"AUTONOMOUS TAKEOVER GOAL: {goal.strip()}\n"
            f"TARGET WINDOW: {win_title} ({sw}x{sh})\n"
            f"RECENT ACTIONS EXECUTED:\n{hist_txt}\n"
            + (f"LAST ACTION FEEDBACK: {last_attempt_note}\n" if last_attempt_note else "")
            + (f"USER PREFERENCES:\n{mem_txt}\n" if mem_txt else "")
            + "\nA cyan 0..1000 coordinate ruler grid is overlaid (0,0 = top-left; 1000,1000 = bottom-right).\n"
            "Inspect the pixels carefully and decide the SINGLE NEXT ACTION right now:\n"
            "- If the goal is completely finished (e.g. task submitted, game ended, confirmation shown), set candidate_action.kind='done'.\n"
            "- If it is currently NOT our turn / waiting for another party, opponent, or page load, set candidate_action.kind='wait'.\n"
            "- Otherwise pick ONE strictly legal, valid, unobstructed action ('drag', 'click', 'click_pair', 'type', or 'hotkey') "
            "and read the EXACT visual center coordinates `from_xy: [x, y]` (and `to_xy: [x, y]` for drag/click_pair) directly from the 0..1000 grid!\n"
            "- Double-check every constraint/rule visible on screen (starting item exists at from_xy, destination to_xy is valid/legal, never repeat an action that failed unless corrected).\n\n"
            "Return ONLY compact valid JSON (no markdown, no prose):\n"
            '{"observed_state":"brief visible state",'
            '"candidate_action":{"kind":"drag|click|click_pair|type|hotkey|wait|done","target":"short start label","to_target":"short dest label",'
            '"from_xy":[x,y],"to_xy":[x,y],"text":"","keys":[],"press_enter":false},'
            '"verification":{"origin_exists_as_described":true,"target_valid_and_unobstructed":true,"consistent_with_user_hint":true,"discrepancies":[],"verified":true,"verification_note":"brief check"},'
            '"answer":"<=10 word status","confidence":0.95}'
        )

        try:
            raw_text, used_model, used_provider, _ = await self._invoke_vision_model(
                cfg,
                key_pool,
                b64_img,
                _SYSTEM_PROMPT,
                takeover_prompt,
                temperature=0.0,
                max_tokens=6000,
                # Board and canvas moves need reasoning; accuracy matters more than latency here.
                no_thinking=False,
            )
        except Exception as exc:
            return BrainAnalysisResult(
                ok=False,
                answer="Custom AI brain request failed.",
                detailed_reasoning=str(exc),
                verified=False,
                verification_note=f"Provider error: {str(exc)[:180]}",
                recommended_action=None,
                confidence=0.0,
                model_used=model_display,
                provider_name=provider_name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                error=str(exc)[:240],
            )

        elapsed = round((time.perf_counter() - t0) * 1000.0, 1)
        result, _disc = _parse_analysis_payload(
            raw_text,
            model_used=used_model,
            provider_name=used_provider,
            latency_ms=elapsed,
            max_answer_words=12,
        )
        if isinstance(result.recommended_action, dict):
            result.recommended_action["capture_origin_x"] = int(origin_x)
            result.recommended_action["capture_origin_y"] = int(origin_y)
            result.recommended_action["capture_width"] = int(sw)
            result.recommended_action["capture_height"] = int(sh)
        return result

    async def review_screen_change(
        self,
        change_summary: str,
        *,
        desktop: DesktopController,
        key_pool: KeyPoolManager,
        recent_history: list[dict[str, str]] | None = None,
        memories: list[str] | None = None,
        tutor_mode: bool = False,
        window_title: str = "",
        include_grid: bool = True,
    ) -> BrainAnalysisResult:
        """Concise reactive visual review after the user completes an on-screen action."""
        ctx_win = f" (active window: {window_title})" if window_title else ""
        if tutor_mode:
            goal = (
                f"The user just performed an on-screen action: {change_summary}{ctx_win}. "
                "Inspect the updated screen state relative to recent context and give ONE strictly "
                "verified next-step coaching hint plus an `annotate` action if a clear next step exists."
            )
        else:
            goal = (
                f"The user just performed an on-screen action: {change_summary}{ctx_win}. "
                "Briefly review the updated screen state relative to recent context and offer ONE "
                "concise, genuinely helpful observation or next suggestion."
            )
        return await self.analyze_screen(
            goal,
            desktop=desktop,
            key_pool=key_pool,
            recent_history=recent_history,
            memories=memories,
            include_grid=include_grid,
            task_mode="tutor" if tutor_mode else "reactive",
        )
