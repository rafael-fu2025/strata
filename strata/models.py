"""Shared Pydantic data models for Strata."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def short_id(prefix: str = "") -> str:
    uid = uuid4().hex[:10]
    return f"{prefix}_{uid}" if prefix else uid


class ScreenElement(BaseModel):
    id: str
    label: str
    role: str = "button"
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    window_title: str = ""


class DecisionReport(BaseModel):
    backend: str
    latency_ms: float
    selected_element_id: str | None = None
    selected_element_label: str | None = None
    element_probabilities: dict[str, float] = Field(default_factory=dict)
    destructive_or_spend_prob: float = 0.0
    prompt_injection_prob: float = 0.0
    prev_step_succeeded_prob: float = 1.0
    target_clarity_score: int = 3  # 0..3
    approved: bool = True
    block_reason: str | None = None


class ActionStep(BaseModel):
    id: str = Field(default_factory=lambda: short_id("step"))
    kind: Literal[
        "instant_command",
        "desktop_click",
        "desktop_type",
        "desktop_key",
        "cli_tool",
        "mcp_tool",
        "research",
        "studio_generate",
        "studio_adjust",
        "workflow_replay",
        "memory_write",
        "memory_read",
        "voice_switch",
        "chat_reply",
    ]
    description: str
    params: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "awaiting_confirmation", "running", "completed", "blocked", "paused", "stopped", "error"] = "pending"
    result: str = ""
    latency_ms: float = 0.0
    decision: DecisionReport | None = None
    timestamp: str = Field(default_factory=utc_now_iso)


class WorkflowSkill(BaseModel):
    id: str = Field(default_factory=lambda: short_id("wf"))
    name: str
    slug: str
    description: str
    triggers: list[str] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    use_count: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class MemoryItem(BaseModel):
    id: str = Field(default_factory=lambda: short_id("mem"))
    key: str
    content: str
    category: Literal["reminder", "fact", "preference", "workflow_note"] = "fact"
    due_at: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class StudioAdjustments(BaseModel):
    warmth: float = 0.0       # -1.0 to +1.0
    exposure: float = 0.0     # -1.0 to +1.0
    contrast: float = 0.0     # -1.0 to +1.0
    saturation: float = 0.0   # -1.0 to +1.0
    sharpness: float = 0.0    # -1.0 to +1.0


class StudioAsset(BaseModel):
    id: str = Field(default_factory=lambda: short_id("img"))
    prompt: str
    provider: str
    original_path: str
    rendered_path: str
    adjustments: StudioAdjustments = Field(default_factory=StudioAdjustments)
    width: int = 1024
    height: int = 576
    created_at: str = Field(default_factory=utc_now_iso)


class ResearchDocument(BaseModel):
    id: str = Field(default_factory=lambda: short_id("res"))
    query: str
    title: str
    url: str
    markdown: str
    source: str = "firecrawl"
    created_at: str = Field(default_factory=utc_now_iso)


class AgentTurnResult(BaseModel):
    turn_id: str = Field(default_factory=lambda: short_id("turn"))
    user_input: str
    route: str
    reply: str
    steps: list[ActionStep] = Field(default_factory=list)
    matched_workflow: str | None = None
    studio_asset: StudioAsset | None = None
    research_docs: list[ResearchDocument] = Field(default_factory=list)
    awaiting_confirmation: bool = False
    confirmation_token: str | None = None
    latency_ms: float = 0.0
    timestamp: str = Field(default_factory=utc_now_iso)
