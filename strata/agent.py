"""Core Strata Agent Orchestrator.

Coordinates:
1. Mid-sentence voice correction resolution
2. Physical safety watchdog checks (pause on user input, Esc x2 hard stop)
3. Instant local command grammar (<1ms, zero LLM tokens)
4. Distilled workflow skill matching & replay
5. Path-of-least-resistance routing (Studio, Firecrawl Research, Memory, Voice Switch, Decision 2 Vision, LLM/BYO CLI)
6. Safety Mode confirmation flow vs. YOLO Mode execution
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Callable, Coroutine

from strata.config import ApiKeyEntry, StrataConfig, get_data_dir, load_config, save_config
from strata.decision import DecisionEngine
from strata.desktop import DesktopController, InstantCommand, parse_instant_command
from strata.memory import StrataMemoryStore
from strata.models import (
    ActionStep,
    AgentTurnResult,
    ScreenElement,
    StudioAsset,
    short_id,
)
from strata.providers import KeyPoolManager, ModelRouter
from strata.research import ResearchClient
from strata.studio import StudioEngine
from strata.tools import classify_intent
from strata.voice import VoiceEngine, resolve_mid_sentence_correction


EventCallback = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class StrataAgent:
    """Main Strata runtime orchestrator."""

    def __init__(
        self,
        config: StrataConfig | None = None,
        data_dir: Path | None = None,
        headless: bool | None = None,
    ) -> None:
        self.data_dir = get_data_dir(data_dir)
        self.config = config or load_config(self.data_dir)
        self.memory = StrataMemoryStore(self.data_dir)
        self.key_pool = KeyPoolManager(self.config, self.data_dir)
        self.providers = ModelRouter(self.config, self.key_pool)
        self.decision = DecisionEngine(self.config, self.key_pool)
        self.desktop = DesktopController(self.config, headless=headless)
        self.voice = VoiceEngine(self.config, self.data_dir, key_pool=self.key_pool)
        self.research = ResearchClient(self.config, self.key_pool)
        self.studio = StudioEngine(self.config, self.data_dir, self.key_pool)

        self._last_instant_cmd: InstantCommand | None = None
        self._last_successful_steps: list[dict[str, Any]] = []
        self._last_action_summary: str = ""
        self._pending_confirmations: dict[str, dict[str, Any]] = {}
        self._event_listeners: list[EventCallback] = []

    def add_event_listener(self, cb: EventCallback) -> None:
        self._event_listeners.append(cb)

    def remove_event_listener(self, cb: EventCallback) -> None:
        if cb in self._event_listeners:
            self._event_listeners.remove(cb)

    async def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"type": event_type, "data": payload}
        for cb in list(self._event_listeners):
            try:
                await cb(msg)
            except Exception:
                pass

    def update_config(self, patch: dict[str, Any]) -> StrataConfig:
        current = self.config.model_dump()
        new_gemini_key = ""
        if "secrets" in patch and isinstance(patch["secrets"], dict):
            sec = current.get("secrets", {})
            for k, v in patch["secrets"].items():
                if v is not None and (not isinstance(v, str) or v.strip() != ""):
                    cleaned = v.strip() if isinstance(v, str) else v
                    sec[k] = cleaned
                    if k == "gemini_api_key" and isinstance(cleaned, str) and cleaned:
                        new_gemini_key = cleaned
            current["secrets"] = sec
            patch = {k: v for k, v in patch.items() if k != "secrets"}
        current.update(patch)
        self.config = StrataConfig.model_validate(current)

        if new_gemini_key:
            pool = self.config.key_pools.setdefault("gemini", [])
            existing_idx = next(
                (i for i, entry in enumerate(pool) if entry.key.strip() == new_gemini_key),
                None,
            )
            if existing_idx is not None:
                entry = pool.pop(existing_idx)
                entry.enabled = True
                entry.cooldown_until = 0.0
                entry.last_error = ""
                pool.insert(0, entry)
            else:
                pool.insert(0, ApiKeyEntry(label="Primary (Setup)", key=new_gemini_key, enabled=True))

        # Keep sub-engines synchronized with updated config reference
        self.key_pool.config = self.config
        self.providers.config = self.config
        self.decision.config = self.config
        self.desktop.config = self.config
        self.voice.config = self.config
        self.voice.key_pool.config = self.config
        self.research.config = self.config
        self.studio.config = self.config
        save_config(self.config, self.data_dir)
        return self.config

    async def run_turn(
        self,
        user_input: str,
        *,
        active_window_title: str = "Desktop",
        screen_text: str = "",
        elements: list[ScreenElement] | None = None,
        is_voice: bool = False,
    ) -> AgentTurnResult:
        t0 = time.perf_counter()
        raw_input = user_input.strip()

        # Resolve mid-sentence barge-in / self-corrections
        resolved_input, was_corrected = resolve_mid_sentence_correction(raw_input)
        self.memory.append_chat("user", raw_input, metadata={"is_voice": is_voice, "resolved": resolved_input})
        await self._emit("turn_started", {"input": raw_input, "resolved": resolved_input, "corrected": was_corrected})

        # 0. Check physical safety watchdog
        if self.desktop.safety.hard_stopped:
            reply = "Strata is hard-stopped (double-Escape). Resume from the floating bar or Console to continue."
            return self._finish_turn(raw_input, "safety_stopped", reply, [], t0)
        if self.desktop.safety.paused:
            reply = f"Strata is paused ({self.desktop.safety.last_reason or 'user input detected'}). Resume to continue."
            return self._finish_turn(raw_input, "safety_paused", reply, [], t0)

        # 1. Instant local command grammar (<1ms, zero tokens)
        instant = parse_instant_command(resolved_input, last_command=self._last_instant_cmd)
        if instant is not None:
            self._last_instant_cmd = instant
            step_t0 = time.perf_counter()
            out = self.desktop.execute_action(instant.action, instant.params)
            step = ActionStep(
                kind="instant_command",
                description=instant.description,
                params=instant.params,
                status="completed",
                result=out,
                latency_ms=round((time.perf_counter() - step_t0) * 1000.0, 2),
            )
            self._record_trace([step])
            cursor_payload: dict[str, Any] = {
                "action": "click" if instant.action in ("open_url", "open_app") else "navigate",
                "x": 0.50 if instant.action in ("open_url", "open_app") else 0.50,
                "y": 0.08 if instant.action == "open_url" else (0.50 if instant.action == "open_app" else 0.55),
                "label": instant.action,
                "caption": instant.description,
                "ts": time.time(),
            }
            await self._emit("cursor_event", cursor_payload)
            await self._emit("step_completed", step.model_dump())
            reply_msg = out if instant.action in ("open_url", "open_app") and not self.desktop.headless else f"{instant.description}."
            return self._finish_turn(raw_input, "instant_command", reply_msg, [step], t0)

        # 2. Classify intent via Path-of-Least-Resistance Router
        intent = classify_intent(resolved_input)

        # 2a. Save workflow ("save this workflow as ...", "remember how you did that")
        if intent.route == "save_workflow":
            wf_name = intent.params["name"]
            steps_to_save = self._last_successful_steps or [
                {"kind": "desktop_click", "description": f"Execute {wf_name}", "params": {}}
            ]
            skill = self.memory.save_workflow(
                name=wf_name,
                description=f"Distilled workflow blueprint saved from Strata session ({len(steps_to_save)} step(s)).",
                steps=steps_to_save,
                triggers=[wf_name.lower()],
            )
            step = ActionStep(
                kind="memory_write",
                description=f"Saved workflow '{skill.name}' ({skill.slug}.md)",
                params={"workflow_id": skill.id, "slug": skill.slug},
                status="completed",
                result=f"Saved {len(skill.steps)} step(s)",
            )
            await self._emit("workflow_saved", skill.model_dump())
            return self._finish_turn(raw_input, "save_workflow", f"Workflow saved as \"{skill.name}\".", [step], t0)

        # 2b. Check saved workflows BEFORE waking main LLM (only for action/chat routes)
        if intent.route in ("desktop_vision", "chat"):
            matched = self.memory.match_workflow(resolved_input)
            if matched is not None:
                replay_steps: list[ActionStep] = []
                for raw_step in matched.steps:
                    st0 = time.perf_counter()
                    res = self.desktop.execute_action(
                        raw_step.get("action", "workflow_step"),
                        raw_step.get("params", {}),
                    )
                    replay_steps.append(
                        ActionStep(
                            kind="workflow_replay",
                            description=raw_step.get("description", matched.name),
                            params=raw_step.get("params", {}),
                            status="completed",
                            result=res,
                            latency_ms=round((time.perf_counter() - st0) * 1000.0, 2),
                        )
                    )
                reply = f"Replayed saved workflow \"{matched.name}\" ({len(replay_steps)} step(s), zero planner tokens)."
                return self._finish_turn(
                    raw_input, "workflow_replay", reply, replay_steps, t0, matched_workflow=matched.name
                )

        # 2c. Voice switching (cloned Fish voice / Gemini Live)
        if intent.route == "voice_switch":
            vp = self.voice.switch_voice(resolved_input)
            if vp:
                step = ActionStep(
                    kind="voice_switch",
                    description=f"Switched voice to {vp.name} ({vp.provider})",
                    params={"voice_id": vp.voice_id, "provider": vp.provider},
                    status="completed",
                    result="Voice switched and saved as default",
                )
                await self._emit("voice_switched", vp.model_dump())
                return self._finish_turn(
                    raw_input, "voice_switch", f"Voice switched to {vp.name} and saved as default.", [step], t0
                )

        # 2d. Persistent memory / reminders
        if intent.route == "memory_write":
            cleaned_reminder = re.sub(
                r"^(?:save\s+(?:a\s+)?(?:quick\s+)?reminder(?:\s+to\s+memory)?|remind\s+me\s+to|remember\s+that)\s*[:,-]?\s*",
                "",
                resolved_input,
                flags=re.I,
            ).strip()
            due_match = re.search(
                r"\b((?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday)(?:\s+at\s+\d+(?::\d+)?\s*(?:am|pm|noon|midnight)?|\s+at\s+noon)?)\b",
                cleaned_reminder,
                re.I,
            )
            due_at = due_match.group(1) if due_match else None
            key = cleaned_reminder[:40] or "reminder"
            item = self.memory.upsert_memory(key=key, content=cleaned_reminder, category="reminder", due_at=due_at)
            step = ActionStep(
                kind="memory_write",
                description=f"Saved reminder: {item.content}",
                params={"memory_id": item.id, "due_at": item.due_at},
                status="completed",
                result="Saved to SQLite memory",
            )
            await self._emit("memory_updated", item.model_dump())
            return self._finish_turn(raw_input, "memory_write", f"Saved: {item.content}.", [step], t0)

        if intent.route == "memory_read":
            hits = self.memory.search_memories(resolved_input)
            if not hits:
                hits = self.memory.list_memories()[:5]
            if hits:
                top = hits[0]
                reply = (
                    f"{top.due_at} — {top.content}"
                    if top.due_at
                    else "; ".join(f"{m.content}" for m in hits[:3])
                )
            else:
                reply = "No saved reminders or memories found yet."
            step = ActionStep(
                kind="memory_read",
                description="Queried Strata persistent memory",
                params={"matches": len(hits)},
                status="completed",
                result=reply,
            )
            return self._finish_turn(raw_input, "memory_read", reply, [step], t0)

        # 2e. Studio generation (Nano Banana / local architectural canvas)
        if intent.route == "studio_generate":
            st0 = time.perf_counter()
            asset = await self.studio.generate(resolved_input)
            self.memory.save_studio_asset(asset)
            step = ActionStep(
                kind="studio_generate",
                description=f"Generated Studio image via {asset.provider}",
                params={"asset_id": asset.id, "provider": asset.provider},
                status="completed",
                result=asset.rendered_path,
                latency_ms=round((time.perf_counter() - st0) * 1000.0, 2),
            )
            self._record_trace([step])
            await self._emit("studio_updated", asset.model_dump())
            return self._finish_turn(
                raw_input, "studio_generate", "Your image is ready in Studio.", [step], t0, studio_asset=asset
            )

        # 2f. Studio non-destructive adjustments (warmth, exposure, contrast, etc.)
        if intent.route == "studio_adjust":
            assets = self.memory.list_studio_assets(limit=1)
            if not assets:
                return self._finish_turn(
                    raw_input,
                    "studio_adjust",
                    "No image in Studio yet. Generate an image first and I'll adjust it.",
                    [],
                    t0,
                )
            st0 = time.perf_counter()
            updated = self.studio.adjust(assets[0], intent.params["updates"], relative=True)
            self.memory.save_studio_asset(updated)
            changed_keys = ", ".join(f"{k}={getattr(updated.adjustments, k):+.2f}" for k in intent.params["updates"])
            step = ActionStep(
                kind="studio_adjust",
                description=f"Adjusted Studio controls ({changed_keys})",
                params=intent.params["updates"],
                status="completed",
                result=changed_keys,
                latency_ms=round((time.perf_counter() - st0) * 1000.0, 2),
            )
            self._record_trace([step])
            await self._emit("studio_updated", updated.model_dump())
            return self._finish_turn(
                raw_input,
                "studio_adjust",
                f"Updated your Studio image with {changed_keys}.",
                [step],
                t0,
                studio_asset=updated,
            )

        # 2g. Firecrawl Deep Research (URL or Query)
        if intent.route in ("research_search", "research_url"):
            st0 = time.perf_counter()
            if intent.route == "research_url":
                docs = [await self.research.scrape_url(intent.params["url"])]
            else:
                docs = await self.research.search(intent.params["query"], limit=3)
            for d in docs:
                self.memory.save_research_doc(d)
            step = ActionStep(
                kind="research",
                description=f"Pulled {len(docs)} clean Markdown page(s) via {docs[0].source if docs else 'firecrawl'}",
                params={"count": len(docs)},
                status="completed",
                result=", ".join(d.title for d in docs),
                latency_ms=round((time.perf_counter() - st0) * 1000.0, 2),
            )
            self._record_trace([step])
            await self._emit("research_updated", {"docs": [d.model_dump() for d in docs]})
            titles = ", ".join(d.title for d in docs[:3])
            return self._finish_turn(
                raw_input,
                intent.route,
                f"Research ready in the Research tab ({len(docs)} source(s): {titles}).",
                [step],
                t0,
                research_docs=docs,
            )

        # 2h. Desktop Vision + Gemini Decision 2 5-question verification gate
        if intent.route == "desktop_vision":
            screenshot, was_redacted = self.desktop.capture_screen(active_window_title)
            if was_redacted:
                step = ActionStep(
                    kind="desktop_click",
                    description=f"Privacy Shield blocked capture of '{active_window_title}'",
                    status="blocked",
                    result="Window is on privacy_excluded_windows denylist.",
                )
                return self._finish_turn(
                    raw_input,
                    "privacy_blocked",
                    f"Privacy Shield is active: '{active_window_title}' is excluded from screen capture.",
                    [step],
                    t0,
                )

            visible_elements = elements if elements is not None else self.desktop.list_visible_elements(active_window_title)
            decision = await self.decision.evaluate_click(
                goal=resolved_input,
                elements=visible_elements,
                screen_text=screen_text,
                screenshot_bytes=screenshot,
                previous_action=self._last_action_summary,
            )

            target_el = next((e for e in visible_elements if e.id == decision.selected_element_id), None)
            if not decision.approved:
                token = short_id("confirm")
                self._pending_confirmations[token] = {
                    "goal": resolved_input,
                    "element": target_el.model_dump() if target_el else None,
                    "decision": decision.model_dump(),
                }
                step = ActionStep(
                    kind="desktop_click",
                    description=f"Decision gate held action: {resolved_input}",
                    params={"element_id": decision.selected_element_id},
                    status="awaiting_confirmation" if decision.prompt_injection_prob < self.config.decision_injection_threshold else "blocked",
                    result=decision.block_reason or "Blocked by Decision 2 gate",
                    latency_ms=decision.latency_ms,
                    decision=decision,
                )
                await self._emit(
                    "cursor_event",
                    {
                        "action": "move",
                        "x": float(target_el.x) if target_el else None,
                        "y": float(target_el.y) if target_el else None,
                        "label": target_el.label if target_el else resolved_input,
                        "caption": f"Held: {target_el.label if target_el else resolved_input}",
                        "ts": time.time(),
                    },
                )
                await self._emit("decision_blocked", step.model_dump())
                return self._finish_turn(
                    raw_input,
                    "desktop_vision",
                    decision.block_reason or "Action held by safety gate.",
                    [step],
                    t0,
                    awaiting_confirmation=(decision.prompt_injection_prob < self.config.decision_injection_threshold),
                    confirmation_token=token if decision.prompt_injection_prob < self.config.decision_injection_threshold else None,
                )

            # Approved — execute click!
            click_params = (
                {"x": target_el.x, "y": target_el.y, "label": target_el.label}
                if target_el
                else {"goal": resolved_input}
            )
            exec_res = self.desktop.execute_action("click", click_params)
            step = ActionStep(
                kind="desktop_click",
                description=f"Clicked '{target_el.label if target_el else resolved_input}' (verified by {decision.backend})",
                params=click_params,
                status="completed",
                result=exec_res,
                latency_ms=decision.latency_ms,
                decision=decision,
            )
            self._record_trace([step])
            await self._emit(
                "cursor_event",
                {
                    "action": "click",
                    "x": float(target_el.x) if target_el else None,
                    "y": float(target_el.y) if target_el else None,
                    "label": target_el.label if target_el else resolved_input,
                    "caption": f"Click: {target_el.label if target_el else resolved_input}",
                    "ts": time.time(),
                },
            )
            await self._emit("step_completed", step.model_dump())
            return self._finish_turn(
                raw_input,
                "desktop_vision",
                f"Done — clicked {target_el.label if target_el else 'target'} ({decision.latency_ms:.0f}ms via {decision.backend}).",
                [step],
                t0,
            )

        # 3. Default: Primary LLM / BYO CLI Subscription Chat
        st0 = time.perf_counter()
        reply = await self.providers.complete(resolved_input)
        step = ActionStep(
            kind="chat_reply",
            description=f"Responded via {self.config.active_provider}",
            params={"provider": self.config.active_provider},
            status="completed",
            result=reply[:240],
            latency_ms=round((time.perf_counter() - st0) * 1000.0, 2),
        )
        return self._finish_turn(raw_input, "chat", reply, [step], t0)

    async def confirm_pending(self, token: str, approve: bool) -> AgentTurnResult:
        t0 = time.perf_counter()
        pending = self._pending_confirmations.pop(token, None)
        if not pending:
            return self._finish_turn(token, "confirm", "Confirmation token expired or not found.", [], t0)
        if not approve:
            return self._finish_turn(pending["goal"], "confirm", "Action cancelled.", [], t0)

        el = pending.get("element") or {}
        exec_res = self.desktop.execute_action("click", {"x": el.get("x", 0), "y": el.get("y", 0), "label": el.get("label", pending["goal"])})
        step = ActionStep(
            kind="desktop_click",
            description=f"Confirmed & executed: {pending['goal']}",
            params=el,
            status="completed",
            result=exec_res,
        )
        self._record_trace([step])
        await self._emit(
            "cursor_event",
            {
                "action": "click",
                "x": float(el["x"]) if el.get("x") is not None else None,
                "y": float(el["y"]) if el.get("y") is not None else None,
                "label": el.get("label", pending["goal"]),
                "caption": f"Confirmed: {el.get('label', pending['goal'])}",
                "ts": time.time(),
            },
        )
        return self._finish_turn(pending["goal"], "confirm", f"Confirmed and executed: {pending['goal']}.", [step], t0)

    def _record_trace(self, steps: list[ActionStep]) -> None:
        self._last_successful_steps = [
            {"kind": s.kind, "action": s.kind, "description": s.description, "params": s.params}
            for s in steps
            if s.status == "completed"
        ]
        if steps:
            self._last_action_summary = steps[-1].description

    def _finish_turn(
        self,
        user_input: str,
        route: str,
        reply: str,
        steps: list[ActionStep],
        t0: float,
        *,
        matched_workflow: str | None = None,
        studio_asset: StudioAsset | None = None,
        research_docs: list | None = None,
        awaiting_confirmation: bool = False,
        confirmation_token: str | None = None,
    ) -> AgentTurnResult:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.memory.append_chat("assistant", reply, route=route, metadata={"latency_ms": latency_ms})
        result = AgentTurnResult(
            user_input=user_input,
            route=route,
            reply=reply,
            steps=steps,
            matched_workflow=matched_workflow,
            studio_asset=studio_asset,
            research_docs=research_docs or [],
            awaiting_confirmation=awaiting_confirmation,
            confirmation_token=confirmation_token,
            latency_ms=latency_ms,
        )
        return result
