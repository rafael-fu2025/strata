"""Comprehensive unit, API, and generalization tests for Strata v2 Upgrades.

Covers all 8 user upgrades:
1. CustomAIAnalyst structured 2-stage visual reasoning, self-critique, custom endpoint routing,
   Privacy Shield, and headless/offline fallback.
2. ScreenChangeWatcher perceptual thumbnail diffing, settle debouncing, transient-revert filtering,
   agent-action self-suppression, cooldown, continuous-video guard, and window switching.
3. Persistent memory recall_relevant, auto_extract_memory (dedupe/supersede/reject),
   build_live_context_block, and fuzzy/scored automatic workflow triggering (match_workflow_scored).
4. Generalized assess_live_action_risk (window close -> Close Tab Instead safer alternative,
   delete/payment/send guards, safe allowlist) + /api/confirm/{id} REST & voice resolution flow.
5. Server-side LiveTurnBudget & fuzzy duplicate-response suppression (blocking 3x similar repeats).
6. Overlay & Web Console confirmation/brain/screen-watch assets + proactive_screen_watch config
   persistence via /api/state and PATCH /api/config + generalization/non-regression guards.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from strata.brain import BrainAnalysisResult, CustomAIAnalyst
from strata.brain.analyst import _parse_analysis_payload
from strata.config import (
    ApiKeyEntry,
    CustomModelOption,
    CustomProvider,
    StrataConfig,
    load_config,
)
from strata.decision.engine import ActionRiskAssessment, assess_live_action_risk
from strata.desktop.controller import DesktopController
from strata.desktop.screen_watcher import ScreenChangeEvent, ScreenChangeWatcher
from strata.memory.store import StrataMemoryStore
from strata.providers.keys import KeyPoolManager
from strata.server import (
    LiveTurnBudget,
    compute_phrase_similarity,
    create_app,
    is_similar_recent_response,
    is_workflow_management_request,
    normalize_spoken_phrase,
    parse_voice_confirmation_decision,
)


def _make_jpeg(
    color: tuple[int, int, int] = (30, 35, 45),
    *,
    size: tuple[int, int] = (320, 180),
    rect: tuple[int, int, int, int] | None = None,
    rect_color: tuple[int, int, int] = (235, 240, 245),
) -> bytes:
    """Builds a synthetic JPEG frame in memory for deterministic headless testing."""
    img = Image.new("RGB", size, color)
    if rect is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle(rect, fill=rect_color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_custom_config(
    *,
    api_format: str = "openai_compatible",
    provider_id: str = "deepseek-proxy",
    provider_name: str = "DeepSeek Proxy",
    model_id: str = "deepseek-v4.1-flash",
    display_name: str = "DeepSeek V4.1 Flash",
    base_url: str = "https://mock.custom.local/v1",
    api_key: str = "sk-custom-test-key",
    requires_api_key: bool = True,
    data_dir: Path | None = None,
) -> tuple[StrataConfig, KeyPoolManager]:
    cp = CustomProvider(
        id=provider_id,
        name=provider_name,
        base_url=base_url,
        default_model=model_id,
        models=[CustomModelOption(id=model_id, display_name=display_name)],
        api_format=api_format,  # type: ignore[arg-type]
        requires_api_key=requires_api_key,
        extra_headers={"X-Strata-Test": "1"},
        enabled=True,
    )
    cfg = StrataConfig(
        active_provider=f"custom:{provider_id}:{model_id}",
        custom_providers=[cp],
        key_pools={f"custom:{provider_id}": [ApiKeyEntry(label="Primary", key=api_key, enabled=True)]}
        if api_key
        else {},
    )
    return cfg, KeyPoolManager(cfg, data_dir=data_dir)


# =============================================================================
# 1. CustomAIAnalyst — Structured 2-Stage Verification & Custom Endpoint Routing
# =============================================================================


def test_brain_structured_json_parsing_and_verification_consistency() -> None:
    raw_wrapped = (
        "<think>Checking coordinates and visible controls carefully.</think>\n"
        "```json\n"
        + json.dumps(
            {
                "observed_state": "Toolbar shows Export button at top right; modal is closed.",
                "candidate_action": {
                    "kind": "annotate",
                    "target": "Export button",
                    "to_target": "",
                    "note": "Click Export",
                    "shape": "circle",
                },
                "verification": {
                    "origin_exists_as_described": True,
                    "target_valid_and_unobstructed": True,
                    "consistent_with_user_hint": True,
                    "discrepancies": [],
                    "verified": True,
                    "verification_note": "Export button label is clearly visible and unobstructed.",
                },
                "answer": "Click the Export button in the top-right toolbar to download your document.",
                "detailed_reasoning": "Export is enabled and no dialog blocks it.",
                "confidence": 0.94,
            }
        )
        + "\n```"
    )
    res, discrepancies = _parse_analysis_payload(
        raw_wrapped,
        model_used="DeepSeek V4.1 Flash",
        provider_name="DeepSeek Proxy",
        latency_ms=420.5,
    )
    assert isinstance(res, BrainAnalysisResult)
    assert res.ok is True
    assert res.verified is True
    assert discrepancies == []
    assert res.confidence == 0.94
    assert res.recommended_action is not None
    assert res.recommended_action["kind"] == "annotate"
    assert res.recommended_action["target"] == "Export button"
    assert res.recommended_action["to_target"] == ""
    assert res.recommended_action["shape"] == "circle"
    assert len(res.answer.split()) <= 25

    # Consistency enforcement: failed sub-check or discrepancy forces verified=False
    inconsistent_json = json.dumps(
        {
            "observed_state": "Target cell is occupied.",
            "candidate_action": {"kind": "drag", "target": "Item A", "to_target": "Slot B"},
            "verification": {
                "origin_exists_as_described": True,
                "target_valid_and_unobstructed": False,
                "consistent_with_user_hint": True,
                "discrepancies": ["Slot B is occupied"],
                "verified": True,
                "verification_note": "Blocked slot.",
            },
            "answer": "Move Item A to Slot B.",
            "confidence": 0.88,
        }
    )
    res2, disc2 = _parse_analysis_payload(
        inconsistent_json,
        model_used="DeepSeek V4.1 Flash",
        provider_name="DeepSeek Proxy",
        latency_ms=310.0,
    )
    assert res2.verified is False
    assert "Slot B is occupied" in disc2


def test_custom_ai_analyst_openai_compat_routing_and_stage2_critique(monkeypatch) -> None:
    cfg, key_pool = _make_custom_config(api_format="openai_compatible")
    desktop = DesktopController(cfg, headless=True)
    desktop.get_active_window_title = lambda: "Workspace Editor"  # type: ignore[method-assign]
    desktop.capture_screen_jpeg = lambda *a, **kw: (_make_jpeg(), False, 1280, 720)  # type: ignore[method-assign]

    calls: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    stage_replies = [
        # Stage 1: unverified + discrepancy -> must trigger Stage 2 critique at temperature=0.0
        json.dumps(
            {
                "observed_state": "Two adjacent cards on canvas.",
                "candidate_action": {"kind": "drag", "target": "Card 1", "to_target": "Column B"},
                "verification": {
                    "origin_exists_as_described": True,
                    "target_valid_and_unobstructed": False,
                    "consistent_with_user_hint": False,
                    "discrepancies": ["Column B is locked"],
                    "verified": False,
                    "verification_note": "Column B shows lock icon.",
                },
                "answer": "Drag Card 1 to Column B.",
                "detailed_reasoning": "Initial guess.",
                "confidence": 0.52,
            }
        ),
        # Stage 2: corrected & strictly verified
        json.dumps(
            {
                "observed_state": "Column B is locked; Column C is open.",
                "candidate_action": {
                    "kind": "annotate",
                    "target": "Card 1",
                    "to_target": "Column C",
                    "note": "Drop in open Column C",
                    "shape": "arrow",
                },
                "verification": {
                    "origin_exists_as_described": True,
                    "target_valid_and_unobstructed": True,
                    "consistent_with_user_hint": True,
                    "discrepancies": [],
                    "verified": True,
                    "verification_note": "Card 1 exists and Column C is open and unobstructed.",
                },
                "answer": "Move Card 1 into open Column C instead of locked Column B.",
                "detailed_reasoning": "Re-checked lock icon on Column B and confirmed Column C is open.",
                "confidence": 0.95,
            }
        ),
    ]

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str] | None = None, json: dict[str, Any] | None = None) -> _FakeResp:
            calls.append({"url": url, "headers": headers or {}, "body": json or {}})
            reply_text = stage_replies[min(len(calls) - 1, len(stage_replies) - 1)]
            return _FakeResp({"choices": [{"message": {"content": reply_text}}]})

    monkeypatch.setattr("strata.brain.analyst.httpx.AsyncClient", _FakeAsyncClient)

    analyst = CustomAIAnalyst(cfg)
    prov_name, model_disp, spec = analyst.resolve_active_model(cfg, key_pool)
    assert prov_name == "DeepSeek Proxy"
    assert model_disp == "DeepSeek V4.1 Flash"
    assert spec == "custom:deepseek-proxy:deepseek-v4.1-flash"

    result = asyncio.run(
        analyst.analyze_screen(
            "Where should I drag Card 1?",
            desktop=desktop,
            key_pool=key_pool,
            user_hint="Avoid locked columns",
            include_grid=True,
            task_mode="tutor",
        )
    )
    assert len(calls) == 2
    assert calls[0]["url"] == "https://mock.custom.local/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-custom-test-key"
    assert calls[0]["headers"]["X-Strata-Test"] == "1"
    assert calls[0]["body"]["model"] == "deepseek-v4.1-flash"
    assert calls[0]["body"]["temperature"] == 0.1
    assert calls[1]["body"]["temperature"] == 0.0
    assert "STAGE-2 STRICT VISUAL AUDIT" in calls[1]["body"]["messages"][1]["content"][1]["text"]

    assert result.ok is True
    assert result.verified is True
    assert "Stage-2 verified:" in result.verification_note
    assert result.model_used == "DeepSeek V4.1 Flash"
    assert result.provider_name == "DeepSeek Proxy"
    assert result.recommended_action is not None
    assert result.recommended_action["kind"] == "annotate"
    assert result.recommended_action["to_target"] == "Column C"


def test_custom_ai_analyst_anthropic_compat_and_privacy_and_offline(monkeypatch, tmp_path: Path) -> None:
    cfg, key_pool = _make_custom_config(
        api_format="anthropic_compatible",
        provider_id="claude-proxy",
        provider_name="Anthropic Gateway",
        model_id="claude-sonnet-4-5",
        display_name="Claude Sonnet 4.5",
        base_url="https://mock.anthropic.local",
        api_key="sk-ant-test",
        data_dir=tmp_path,
    )
    desktop = DesktopController(cfg, headless=True)
    desktop.get_active_window_title = lambda: "Design Canvas"  # type: ignore[method-assign]
    desktop.capture_screen_jpeg = lambda *a, **kw: (_make_jpeg(), False, 1280, 720)  # type: ignore[method-assign]

    seen: list[dict[str, Any]] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "observed_state": "Publish button visible.",
                                "candidate_action": {"kind": "none"},
                                "verification": {"verified": True, "discrepancies": [], "verification_note": "Checked."},
                                "answer": "Everything looks aligned on the canvas.",
                                "confidence": 0.91,
                            }
                        ),
                    }
                ]
            }

    class _FakeClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str] | None = None, json: dict[str, Any] | None = None) -> _FakeResp:
            seen.append({"url": url, "headers": headers or {}, "body": json or {}})
            return _FakeResp()

    monkeypatch.setattr("strata.brain.analyst.httpx.AsyncClient", _FakeClient)
    analyst = CustomAIAnalyst(cfg)
    res = asyncio.run(
        analyst.review_screen_change(
            "User updated canvas layout",
            desktop=desktop,
            key_pool=key_pool,
            tutor_mode=False,
            window_title="Design Canvas",
        )
    )
    # Single Stage-1 call (already verified & high confidence)
    assert len(seen) == 1
    assert seen[0]["url"] == "https://mock.anthropic.local/v1/messages"
    assert seen[0]["headers"]["x-api-key"] == "sk-ant-test"
    assert seen[0]["body"]["messages"][0]["content"][0]["type"] == "image"
    assert res.ok is True and res.verified is True
    assert res.recommended_action is None

    # Privacy Shield blocks excluded windows completely
    desktop.get_active_window_title = lambda: "1Password — Vault"  # type: ignore[method-assign]
    priv_res = asyncio.run(analyst.analyze_screen("Read screen", desktop=desktop, key_pool=key_pool))
    assert priv_res.ok is False
    assert priv_res.verified is False
    assert "Privacy Shield" in priv_res.answer
    assert len(seen) == 1  # No network call attempted

    # Offline local fallback runs cleanly headless
    local_cfg = StrataConfig(active_provider="local:heuristic")
    local_kp = KeyPoolManager(local_cfg, data_dir=tmp_path)
    local_desktop = DesktopController(local_cfg, headless=True)
    local_desktop.get_active_window_title = lambda: "Notepad"  # type: ignore[method-assign]
    local_analyst = CustomAIAnalyst(local_cfg)
    off_res = asyncio.run(local_analyst.analyze_screen("Summarize window", desktop=local_desktop, key_pool=local_kp))
    assert off_res.ok is True
    assert off_res.verified is False
    assert off_res.provider_name == "Strata Local"


# =============================================================================
# 2. ScreenChangeWatcher — Perceptual Diff, Settle Debounce, Suppression, Cooldown
# =============================================================================


def test_screen_watcher_diff_settle_debounce_and_hover_revert() -> None:
    cfg = StrataConfig()
    desktop = DesktopController(cfg, headless=True)
    watcher = ScreenChangeWatcher(
        desktop,
        change_ratio_threshold=0.018,
        motion_ratio_threshold=0.008,
        net_change_ratio_threshold=0.012,
        settle_seconds=0.9,
        cooldown_seconds=3.5,
        agent_suppression_seconds=2.2,
    )

    frame_base = _make_jpeg((25, 28, 34))
    frame_jitter = _make_jpeg((25, 28, 34), rect=(0, 0, 2, 2), rect_color=(250, 250, 250))
    frame_mid = _make_jpeg((25, 28, 34), rect=(40, 20, 180, 130), rect_color=(220, 225, 230))
    frame_final = _make_jpeg((25, 28, 34), rect=(80, 30, 280, 160), rect_color=(240, 240, 240))

    # Sanity check perceptual diff metrics
    jitter_ratio, _ = watcher.compute_frame_delta(frame_base, frame_jitter)
    final_ratio, _ = watcher.compute_frame_delta(frame_base, frame_final)
    assert jitter_ratio < 0.018
    assert final_ratio > 0.15

    # Baseline frame establishes reference without emitting
    assert watcher.check_frame(frame_base, "Notes", now=10.0) is None
    assert watcher.state == "idle"

    # Tiny jitter ignored
    assert watcher.check_frame(frame_jitter, "Notes", now=10.4) is None
    assert watcher.state == "idle"

    # Transient hover that reverts before settle completes must NOT emit
    assert watcher.check_frame(frame_mid, "Notes", now=11.0) is None
    assert watcher.state == "settling"
    assert watcher.check_frame(frame_base, "Notes", now=11.3) is None
    assert watcher.check_frame(frame_base, "Notes", now=12.4) is None
    assert watcher.state == "idle"

    # Real multi-step motion: mid -> final -> hold still < 0.9s -> hold still >= 0.9s -> emits ONCE
    assert watcher.check_frame(frame_mid, "Notes", now=20.0) is None
    assert watcher.state == "settling"
    assert watcher.check_frame(frame_final, "Notes", now=20.4) is None
    assert watcher.check_frame(frame_final, "Notes", now=21.0) is None  # only 0.6s settled
    ev = watcher.check_frame(frame_final, "Notes", now=21.4)  # 1.0s settled >= 0.9s
    assert isinstance(ev, ScreenChangeEvent)
    assert ev.kind == "visual_change"
    assert ev.window_title == "Notes"
    assert ev.change_ratio >= 0.15
    assert watcher.state == "idle"

    # Cooldown suppresses rapid follow-up within 3.5s
    assert watcher.check_frame(frame_base, "Notes", now=22.0) is None
    assert watcher.check_frame(frame_base, "Notes", now=23.2) is None  # 1.8s since last emit < 3.5s

    # After cooldown (> 3.5s since 21.4 -> t >= 24.9), new settled change emits cleanly
    assert watcher.check_frame(frame_final, "Notes", now=26.0) is None
    ev2 = watcher.check_frame(frame_final, "Notes", now=27.0)
    assert ev2 is not None
    assert ev2.kind == "visual_change"


def test_screen_watcher_self_suppression_overlay_privacy_window_and_video() -> None:
    cfg = StrataConfig()
    desktop = DesktopController(cfg, headless=True)
    watcher = ScreenChangeWatcher(
        desktop,
        settle_seconds=0.9,
        cooldown_seconds=3.5,
        agent_suppression_seconds=2.2,
        max_pending_seconds=3.0,
        video_cooldown_seconds=10.0,
    )

    frame_a = _make_jpeg((20, 20, 20))
    frame_b = _make_jpeg((230, 230, 230))

    assert watcher.check_frame(frame_a, "Browser", now=1.0) is None

    # Strata overlay & Privacy Shield excluded windows are ignored
    assert watcher.check_frame(frame_b, "Strata Desktop Overlay", now=1.5) is None
    assert watcher.check_frame(frame_b, "1Password — Unlock", now=2.0) is None
    assert watcher.state == "idle"

    # Agent self-action suppression (~2.2s) absorbs Strata's own clicks/annotations into baseline
    watcher.mark_agent_action(now=5.0)
    assert watcher.check_frame(frame_b, "Browser", now=5.5) is None
    assert watcher.check_frame(frame_b, "Browser", now=6.8) is None
    # Once suppression ends (t=7.5), frame_b is now the baseline so no false event fires
    assert watcher.check_frame(frame_b, "Browser", now=7.5) is None
    assert watcher.check_frame(frame_b, "Browser", now=8.6) is None

    # Window switch emits window_and_visual once settled
    assert watcher.check_frame(frame_a, "Terminal", now=12.0) is None
    ev_win = watcher.check_frame(frame_a, "Terminal", now=13.0)
    assert ev_win is not None
    assert ev_win.kind == "window_and_visual"
    assert ev_win.prev_window_title == "Browser"
    assert ev_win.window_title == "Terminal"

    # Continuous video playback (alternating motion > max_pending_seconds) does NOT spam
    t = 20.0
    for idx in range(12):
        f = frame_a if idx % 2 == 0 else frame_b
        assert watcher.check_frame(f, "Terminal", now=t + idx * 0.4) is None
    # Immediately after video guard resets baseline, even settling during video cooldown is quiet
    assert watcher.check_frame(frame_b, "Terminal", now=26.0) is None
    assert watcher.check_frame(frame_b, "Terminal", now=27.2) is None


# =============================================================================
# 3. Persistent Memory & Fuzzy/Scored Automatic Workflow Triggering
# =============================================================================


def test_memory_auto_extract_dedupe_recall_and_live_context_block(tmp_path: Path) -> None:
    store = StrataMemoryStore(tmp_path)
    assert store.build_live_context_block() == ""

    # Questions and management intents must NOT auto-extract
    assert store.auto_extract_memory("What is my favorite editor?") is None
    assert store.auto_extract_memory("Can you open the browser?") is None
    assert store.auto_extract_memory("Delete my morning workflow") is None
    assert store.auto_extract_memory("Forget my name") is None

    # Natural declarative cues auto-extract cleanly
    m_name1 = store.auto_extract_memory("My name is Alex.")
    assert m_name1 is not None and m_name1.key == "user-name"
    # Updating name supersedes canonical key in-place (no duplicate rows)
    m_name2 = store.auto_extract_memory("Call me Jordan from now on.")
    assert m_name2 is not None and m_name2.key == "user-name"
    assert "Jordan" in m_name2.content
    assert len([m for m in store.list_memories() if m.key == "user-name"]) == 1

    m_pref = store.auto_extract_memory("Remember that I prefer concise bullet answers.")
    assert m_pref is not None and m_pref.category == "preference"

    # Near-duplicate preference supersedes in-place via Jaccard >= 0.55
    before_count = len(store.list_memories())
    m_pref2 = store.auto_extract_memory("I prefer concise bullet answers always.")
    assert m_pref2 is not None
    assert len(store.list_memories()) == before_count

    m_corr = store.auto_extract_memory("Actually, use Firefox instead of Chrome.")
    assert m_corr is not None and m_corr.key.startswith("correction-")

    m_rem = store.auto_extract_memory("Remind me to deploy the release Friday at 5pm.")
    assert m_rem is not None and m_rem.category == "reminder"

    # Rephrased recall works across slots, stems, & overlapping tokens
    name_hits = store.recall_relevant("what should you call me")
    assert name_hits and name_hits[0].key == "user-name"

    corr_hits = store.recall_relevant("should we use Chrome for this task")
    assert any("Firefox" in m.content for m in corr_hits)

    style_hits = store.recall_relevant("how should answers be formatted concisely")
    assert any("bullet" in m.content for m in style_hits)

    due_hits = store.recall_relevant("when is the release deployment")
    assert any("Friday" in m.content for m in due_hits)

    meta_hits = store.recall_relevant("what do you remember about me?")
    assert len(meta_hits) >= 3

    # Build compact live context block containing memories, workflows, and recent chat
    store.save_workflow(
        name="Morning Workspace",
        description="Open email, calendar, and project board tabs",
        steps=[{"kind": "press_keys", "description": "Open new tab", "params": {"keys": ["ctrl", "t"]}}],
        triggers=["morning workspace", "start my morning setup"],
    )
    store.append_chat("user", "Set up my desk", route="voice")
    store.append_chat("assistant", "Opened your morning workspace.", route="gemini-live")

    block = store.build_live_context_block(max_memories=10, max_workflows=10, max_recent_turns=6)
    assert "[User Memories & Preferences]" in block
    assert "Jordan" in block
    assert "[Saved Workflows]" in block
    assert "Morning Workspace" in block
    assert "[Recent Conversation]" in block
    assert "Set up my desk" in block


def test_workflow_fuzzy_scored_matching_and_negative_intent_guard(tmp_path: Path) -> None:
    store = StrataMemoryStore(tmp_path)
    wf = store.save_workflow(
        name="Daily Standup Prep",
        description="Open issue tracker, pull requests, and release notes",
        steps=[
            {"kind": "instruction", "description": "Open pull requests tab", "params": {"command": "open pull requests"}},
            {"kind": "instruction", "description": "Open release notes", "params": {"command": "open release notes"}},
        ],
        triggers=["daily standup prep", "prepare for standup"],
    )

    # Exact & natural rephrasing score >= 0.72 without mutating use_count
    matched_exact, sc_exact = store.match_workflow_scored("Daily Standup Prep")
    assert matched_exact is not None and matched_exact.id == wf.id
    assert sc_exact >= 0.95

    matched_natural, sc_natural = store.match_workflow_scored("could you get ready and prepare for standup please")
    assert matched_natural is not None and matched_natural.id == wf.id
    assert sc_natural >= 0.72

    matched_desc, sc_desc = store.match_workflow_scored("open my pull requests and release notes")
    assert matched_desc is not None and matched_desc.id == wf.id
    assert sc_desc >= 0.65

    # Read-only guarantee: match_workflow_scored never mutates use_count
    assert store.list_workflows()[0].use_count == 0

    # Negative-intent guard: management commands NEVER trigger replay
    for mgmt_cmd in (
        "delete my daily standup prep workflow",
        "save this workflow as daily standup prep",
        "rename the daily standup prep workflow",
        "list all saved workflows",
    ):
        m_none, s_zero = store.match_workflow_scored(mgmt_cmd)
        assert m_none is None and s_zero == 0.0

    # Unrelated command stays well below auto-trigger threshold
    _m_unrel, s_unrel = store.match_workflow_scored("scroll down the weather page")
    assert s_unrel < 0.72

    # Backwards-compatible match_workflow increments use_count
    hit = store.match_workflow("please run daily standup prep")
    assert hit is not None and hit.use_count == 1


# =============================================================================
# 4. Generalized Action Risk Guard & /api/confirm/{id} REST + Voice Resolution
# =============================================================================


def test_assess_live_action_risk_generalized_matrix() -> None:
    # 1. Window close on tabbed app -> requires confirmation + Close Tab Instead (Ctrl+W)
    r_alt_f4 = assess_live_action_risk(
        "press_keys", keys=["alt", "f4"], window_title="Google Chrome — Docs", mode="safety"
    )
    assert isinstance(r_alt_f4, ActionRiskAssessment)
    assert r_alt_f4.requires_confirmation is True
    assert r_alt_f4.risk_level == "high"
    assert r_alt_f4.title == "Close Window?"
    assert r_alt_f4.safer_alternative is not None
    assert "Close Tab Instead" in r_alt_f4.safer_alternative["label"]
    assert r_alt_f4.safer_alternative["keys"] == ["ctrl", "w"]

    r_close_btn = assess_live_action_risk(
        "click_ui", target="Close", window_title="Visual Studio Code — main.py", mode="safety"
    )
    assert r_close_btn.requires_confirmation is True
    assert r_close_btn.safer_alternative is not None
    assert r_close_btn.safer_alternative["keys"] == ["ctrl", "w"]

    # Window close on non-tabbed app -> requires confirmation, NO Close Tab alternative
    r_calc = assess_live_action_risk("press_keys", keys=["alt", "f4"], window_title="Calculator", mode="safety")
    assert r_calc.requires_confirmation is True
    assert r_calc.safer_alternative is None

    # 2. Delete / Payment / External Send / Power -> requires confirmation
    r_shift_del = assess_live_action_risk("press_keys", keys=["shift", "delete"], window_title="File Explorer")
    assert r_shift_del.requires_confirmation is True
    assert r_shift_del.risk_level == "critical"
    assert r_shift_del.safer_alternative is not None
    assert r_shift_del.safer_alternative["keys"] == ["delete"]

    r_del = assess_live_action_risk("click_ui", target="Delete Project", window_title="Browser")
    assert r_del.requires_confirmation is True

    r_pay = assess_live_action_risk("click_ui", target="Pay Now", window_title="Storefront — Chrome", mode="yolo")
    assert r_pay.requires_confirmation is True  # Critical payment guarded even in YOLO
    assert r_pay.risk_level == "critical"

    r_send = assess_live_action_risk("click_ui", target="Send Email", window_title="Mail")
    assert r_send.requires_confirmation is True

    r_drag_trash = assess_live_action_risk("drag_ui", target="Contract.pdf", to_target="Recycle Bin", window_title="Desktop")
    assert r_drag_trash.requires_confirmation is True

    # 3. Safe routine actions -> NEVER require confirmation
    safe_cases = [
        ("scroll_screen", {"target": "down"}),
        ("draw_annotation", {"target": "Submit"}),
        ("click_ui", {"target": "New Tab", "window_title": "Chrome"}),
        ("click_ui", {"target": "Close Tab", "window_title": "Chrome"}),
        ("click_ui", {"target": "Minimize", "window_title": "Chrome"}),
        ("click_ui", {"target": "Order History", "window_title": "Shop"}),
        ("press_keys", {"keys": ["ctrl", "t"], "window_title": "Chrome"}),
        ("press_keys", {"keys": ["ctrl", "w"], "window_title": "Chrome"}),
    ]
    for kind, kwargs in safe_cases:
        res = assess_live_action_risk(kind, mode="safety", **kwargs)
        assert res.requires_confirmation is False, f"Expected safe action for {kind} {kwargs}, got {res}"


def test_live_confirm_api_approve_deny_alternative_and_voice_parser(tmp_path: Path) -> None:
    # Voice confirmation parser prioritizes alternative -> deny -> approve
    assert parse_voice_confirmation_decision("close just the tab instead", has_alternative=True, alternative_label="Close Tab Instead (Ctrl+W)") == "alternative"
    assert parse_voice_confirmation_decision("no cancel that", has_alternative=True) == "deny"
    assert parse_voice_confirmation_decision("yes go ahead", has_alternative=True) == "approve"
    assert parse_voice_confirmation_decision("what time is it", has_alternative=True) is None

    async def _exercise_api() -> None:
        app = create_app(data_dir=tmp_path, headless=True)
        events: list[dict[str, Any]] = []

        async def _listener(ev: dict[str, Any]) -> None:
            events.append(ev)

        app.state.agent.add_event_listener(_listener)
        executed: list[str] = []

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Approve flow
            async def _exec_approve(choice: str) -> str:
                executed.append(f"run1:{choice}")
                return "ran original"

            cid1 = await app.state.register_live_confirmation(
                action_kind="press_keys",
                action_params={"keys": ["alt", "f4"]},
                title="Close Window?",
                detail="Alt+F4 on Chrome",
                reason="Closes entire window.",
                risk_level="high",
                safer_alternative={"label": "Close Tab Instead (Ctrl+W)", "action_kind": "press_keys", "keys": ["ctrl", "w"]},
                execute_fn=_exec_approve,
            )
            assert any(e["type"] == "confirmation_required" and e["data"]["confirm_id"] == cid1 for e in events)
            r1 = await client.post(f"/api/confirm/{cid1}", json={"decision": "approve"})
            assert r1.status_code == 200
            assert r1.json()["ok"] is True
            assert r1.json()["decision"] == "approve"
            assert executed == ["run1:approve"]
            assert any(
                e["type"] == "confirmation_resolved"
                and e["data"]["confirm_id"] == cid1
                and e["data"]["decision"] == "approve"
                for e in events
            )

            # 2. Deny flow
            async def _exec_deny(choice: str) -> str:
                executed.append(f"run2:{choice}")
                return "should not run"

            cid2 = await app.state.register_live_confirmation(
                action_kind="click_ui",
                action_params={"target": "Delete"},
                title="Confirm Deletion?",
                detail="Click 'Delete'",
                reason="Deletes item.",
                risk_level="high",
                safer_alternative=None,
                execute_fn=_exec_deny,
            )
            # Requesting alternative when none exists returns 400
            r_bad_alt = await client.post(f"/api/confirm/{cid2}", json={"decision": "alternative"})
            assert r_bad_alt.status_code == 400

            r2 = await client.post(f"/api/confirm/{cid2}", json={"decision": "deny"})
            assert r2.status_code == 200
            assert r2.json()["decision"] == "deny"
            assert "run2:deny" not in executed
            assert "run2:approve" not in executed

            # 3. Safer alternative flow
            async def _exec_alt(choice: str) -> str:
                executed.append(f"run3:{choice}")
                return "closed tab"

            cid3 = await app.state.register_live_confirmation(
                action_kind="press_keys",
                action_params={"keys": ["alt", "f4"]},
                title="Close Window?",
                detail="Alt+F4 on Chrome",
                reason="Closes entire window.",
                risk_level="high",
                safer_alternative={"label": "Close Tab Instead (Ctrl+W)", "action_kind": "press_keys", "keys": ["ctrl", "w"]},
                execute_fn=_exec_alt,
            )
            r3 = await client.post(f"/api/confirm/{cid3}", json={"decision": "alternative"})
            assert r3.status_code == 200
            assert r3.json()["decision"] == "alternative"
            assert "Close Tab Instead" in r3.json()["message"]
            assert executed[-1] == "run3:alternative"

            # 4. Unknown / already-resolved confirm_id returns 404
            r404 = await client.post(f"/api/confirm/{cid3}", json={"decision": "approve"})
            assert r404.status_code == 404

    asyncio.run(_exercise_api())


# =============================================================================
# 5. Server-Side Turn Budget & Fuzzy Duplicate-Response Suppression
# =============================================================================


def test_turn_budget_and_fuzzy_duplicate_suppression_blocks_3x_repeats() -> None:
    budget = LiveTurnBudget()

    # Without user speech, unsolicited ghost turn is immediately suppressed
    assert budget.on_model_output_start(now=1.0) is False
    assert budget.suppress_current_turn is True
    was_sup, should_rec = budget.on_turn_complete("Unsolicited chatter.", now=1.5)
    assert was_sup is True and should_rec is False

    # Genuine user speech grants budget=1
    assert budget.on_user_speech("a") is False  # < 2 alnum chars ignored
    assert budget.on_user_speech("open settings") is True
    assert budget.turn_budget == 1

    # Turn 1 succeeds and consumes budget
    assert budget.on_model_output_start(now=10.0) is True
    budget.mark_model_output()
    assert budget.check_duplicate_and_maybe_suppress("Opened the Settings menu for you.", now=10.2) is False
    was_sup1, rec1 = budget.on_turn_complete("Opened the Settings menu for you.", now=10.5)
    assert was_sup1 is False and rec1 is True
    assert budget.turn_budget == 0

    # Ghost turns 2 and 3 without new user speech are blocked by turn_budget == 0
    assert budget.on_model_output_start(now=11.0) is False
    was_sup2, rec2 = budget.on_turn_complete("I opened the Settings menu for you.", now=11.4)
    assert was_sup2 is True and rec2 is False

    assert budget.on_model_output_start(now=12.0) is False
    was_sup3, rec3 = budget.on_turn_complete("Settings menu is open now.", now=12.4)
    assert was_sup3 is True and rec3 is False

    # Even if budget IS re-granted within 12s, fuzzy duplicate check catches paraphrased repeats
    budget.grant(1)
    assert budget.on_model_output_start(now=14.0) is True
    assert budget.check_duplicate_and_maybe_suppress("I have opened the Settings menu for you now.", now=14.2) is True
    was_sup_dup, rec_dup = budget.on_turn_complete("I have opened the Settings menu for you now.", now=14.5)
    assert was_sup_dup is True and rec_dup is False

    # Unrelated fresh answer within window is allowed
    budget.grant(1)
    assert budget.on_model_output_start(now=15.0) is True
    assert budget.check_duplicate_and_maybe_suppress("Your calendar shows two meetings this afternoon.", now=15.1) is False
    was_sup_ok, rec_ok = budget.on_turn_complete("Your calendar shows two meetings this afternoon.", now=15.3)
    assert was_sup_ok is False and rec_ok is True

    # Direct helper checks
    assert normalize_spoken_phrase("  Hello, World!! ") == "hello world"
    sim = compute_phrase_similarity(
        "Opened the Settings menu for you.",
        "I have opened the Settings menu for you now.",
    )
    assert sim >= 0.60
    recent = [(normalize_spoken_phrase("Opened the Settings menu for you."), 100.0)]
    assert is_similar_recent_response("I opened the settings menu for you.", recent, now=106.0) is True
    assert is_similar_recent_response("I opened the settings menu for you.", recent, now=113.0) is False  # > 12s window
    assert is_workflow_management_request("delete my morning workflow") is True
    assert is_workflow_management_request("run my morning workflow") is False


# =============================================================================
# 6. Overlay Confirmation UI, Config Toggle Persistence & Generalization Guard
# =============================================================================


def test_proactive_screen_watch_config_persistence_via_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    st0 = client.get("/api/state")
    assert st0.status_code == 200
    assert st0.json()["config"]["proactive_screen_watch"] is True

    patch_off = client.patch("/api/config", json={"proactive_screen_watch": False})
    assert patch_off.status_code == 200
    assert patch_off.json()["config"]["proactive_screen_watch"] is False
    assert load_config(tmp_path).proactive_screen_watch is False

    # Re-create app from persisted data_dir to verify real disk persistence
    app2 = create_app(data_dir=tmp_path, headless=True)
    client2 = TestClient(app2)
    assert client2.get("/api/state").json()["config"]["proactive_screen_watch"] is False

    patch_on = client2.patch("/api/config", json={"proactive_screen_watch": True})
    assert patch_on.status_code == 200
    assert patch_on.json()["config"]["proactive_screen_watch"] is True
    assert load_config(tmp_path).proactive_screen_watch is True


def test_overlay_and_console_confirmation_brain_ui_contracts_and_generalization(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    web_dir = Path(__file__).resolve().parent.parent / "strata" / "web"

    ov_resp = client.get("/overlay")
    assert ov_resp.status_code == 200
    ov_html = ov_resp.text
    for token in (
        "strataConfirmCard",
        "strata-confirm-card",
        "strataConfirmAltBtn",
        "strataConfirmDenyBtn",
        "strataConfirmApproveBtn",
        "reportInteractiveRects",
        "confirmation_required",
        "confirmation_resolved",
        "brain_activity",
    ):
        assert token in ov_html, f"Missing '{token}' in overlay.html"

    idx_resp = client.get("/")
    assert idx_resp.status_code == 200
    idx_html = idx_resp.text
    for token in (
        "liveConfirmCard",
        "liveConfirmAltBtn",
        "liveConfirmDenyBtn",
        "liveConfirmApproveBtn",
        "brainActivityPill",
        "screenWatchBtn",
        "glProactiveScreenWatch",
    ):
        assert token in idx_html, f"Missing '{token}' in index.html"

    overlay_css = (web_dir / "overlay.css").read_text(encoding="utf-8")
    assert ".strata-confirm-card" in overlay_css
    assert ".di-brain-dot" in overlay_css

    di_js = (web_dir / "dynamic-island.js").read_text(encoding="utf-8")
    for token in ("showConfirmation", "resolveConfirmation", "updateBrainActivity", "toggleScreenWatch", "/api/confirm/"):
        assert token in di_js, f"Missing '{token}' in dynamic-island.js"

    app_js = (web_dir / "app.js").read_text(encoding="utf-8")
    for token in ("showLiveConfirmation", "resolveLiveConfirmation", "renderBrainActivity", "setProactiveScreenWatch", "/api/confirm/"):
        assert token in app_js, f"Missing '{token}' in app.js"

    live_js = (web_dir / "gemini-live-client.js").read_text(encoding="utf-8")
    for token in ("suppress_turn", "flush_audio", "config_sync", "proactive_screen_watch"):
        assert token in live_js, f"Missing '{token}' in gemini-live-client.js"

    # Non-regression: ZERO Ollama UI references across web UI files
    for ui_file in ("overlay.html", "overlay.css", "dynamic-island.js", "index.html", "styles.css", "app.js", "gemini-live-client.js"):
        text_low = (web_dir / ui_file).read_text(encoding="utf-8").lower()
        assert "ollama" not in text_low, f"Unexpected 'ollama' UI reference in {ui_file}"

    # Generalization guard: ZERO chess/app-specific hardcoded hacks in core upgrade modules
    root = Path(__file__).resolve().parent.parent / "strata"
    for py_rel in (
        "brain/analyst.py",
        "desktop/screen_watcher.py",
        "memory/store.py",
        "decision/engine.py",
        "server.py",
    ):
        src_low = (root / py_rel).read_text(encoding="utf-8").lower()
        for forbidden in ("lichess", "chess.com", "checkmate", "en passant", "castling", "gemini-2.5-flash"):
            assert forbidden not in src_low, f"Forbidden hardcoded term '{forbidden}' found in strata/{py_rel}"
