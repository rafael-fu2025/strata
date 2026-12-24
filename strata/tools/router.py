"""Path-of-Least-Resistance Router: chooses Instant Grammar, Workflow Replay, Studio, Firecrawl,
Memory, Voice Switch, CLI/MCP, or Desktop Vision + Decision 2.

Directly addresses the core Skydive inefficiency: never burn tokens clicking through a browser
when a local instant command, saved workflow skill, Firecrawl scrape, CLI, or MCP tool can solve
it in a fraction of the time and cost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass
class RouteDecision:
    route: str
    reason: str
    params: dict[str, Any]


def classify_intent(user_text: str) -> RouteDecision:
    """Deterministic zero-latency intent router (runs before waking the main LLM)."""
    text = user_text.strip()
    low = text.lower()

    # 1. Save workflow ("save this workflow as ...", "remember how you did that")
    wf_match = re.search(
        r"(?:save\s+(?:this\s+)?workflow\s+as|remember\s+how\s+you\s+did\s+that(?:\s+as)?)\s*[\"']?([^\"'.!?]+)",
        text,
        re.I,
    )
    if wf_match or "remember how you did that" in low:
        name = wf_match.group(1).strip() if wf_match and wf_match.group(1).strip() else "Saved Workflow"
        return RouteDecision("save_workflow", "Distill last successful trace into a reusable skill", {"name": name})

    # 2. Switch voice / cloned voice
    if re.search(r"\b(switch\s+(?:to\s+)?(?:my\s+)?(?:cloned\s+)?voice|use\s+(?:my\s+)?(?:cloned|fish|gemini)\s+voice)\b", low):
        return RouteDecision("voice_switch", "Switch active real-time voice profile", {"query": text})

    # 3. Memory & Reminders (save / recall)
    if re.search(r"\b(save\s+(?:a\s+)?(?:quick\s+)?reminder|remind\s+me\s+to|remember\s+that)\b", low):
        return RouteDecision("memory_write", "Store persistent reminder or fact in Strata memory", {"text": text})
    if re.search(
        r"\b(what\s+(?:[\w\s]{0,24})did\s+you\s+(?:end\s+up\s+)?sav(?:e|ing)|what\s+(?:did\s+i|is\s+my)\s+reminder|recall\b|check\s+my\s+reminders|list\s+memories)\b",
        low,
    ):
        return RouteDecision("memory_read", "Query persistent Strata memory", {"query": text})

    # 4. Studio adjustments (warmth, exposure, contrast, saturation, sharpness)
    if re.search(r"\b(warmer|cooler|brighter|darker|more\s+contrast|less\s+contrast|more\s+saturated|sharper|studio\s+adjustment)\b", low):
        updates: dict[str, float] = {}
        if "warmer" in low:
            updates["warmth"] = 0.35
        if "cooler" in low:
            updates["warmth"] = -0.35
        if "brighter" in low:
            updates["exposure"] = 0.25
        if "darker" in low:
            updates["exposure"] = -0.25
        if "more contrast" in low:
            updates["contrast"] = 0.25
        if "less contrast" in low:
            updates["contrast"] = -0.25
        if "more saturated" in low:
            updates["saturation"] = 0.3
        if "sharper" in low:
            updates["sharpness"] = 0.35
        if not updates:
            updates["warmth"] = 0.25
        return RouteDecision("studio_adjust", "Apply non-destructive Pillow Studio adjustments", {"updates": updates})

    # 5. Studio image generation
    if re.search(r"\b(generate|create|make)\s+(?:an?\s+|one\s+more\s+)?(infographic|image|diagram|illustration|visual)\b", low):
        return RouteDecision("studio_generate", "Generate image in Strata Studio (Nano Banana / local)", {"prompt": text})

    # 6. Research (Firecrawl / direct URL scrape)
    url_match = re.search(r"https?://\S+", text)
    if url_match and re.search(r"\b(scrape|read|summarize|research|fetch|pull)\b", low):
        return RouteDecision("research_url", "Scrape URL via Firecrawl (skipping cookie banners)", {"url": url_match.group(0)})
    if re.search(r"\b(do\s+(?:some\s+)?research|research\s+on|deep\s+research|find\s+open[- ]?source|alternatives\s+to)\b", low):
        return RouteDecision("research_search", "Run Firecrawl clean web search", {"query": text})

    # 7. Desktop UI control (click, open tabs, submit, delete, purchase)
    if re.search(r"\b(click|open\s+all|open\s+the|press\s+the|tap|select\s+button|checkout|delete|purchase|submit)\b", low):
        return RouteDecision("desktop_vision", "Verify target via Gemini Decision 2 5-question gate", {"goal": text})

    # 8. Default: Primary LLM / BYO CLI subscription chat
    return RouteDecision("chat", "Route to configured LLM / BYO CLI subscription", {"prompt": text})
