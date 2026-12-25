"""FastAPI + WebSocket local server for Strata Floating Bar and Full Console."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Literal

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


class CursorEventRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    action: Literal["move", "click", "navigate", "speak", "hide"] = "move"
    x: float | None = None
    y: float | None = None
    selector: str | None = None
    tab: str | None = None
    label: str | None = None
    caption: str | None = None
    screen_width: int | None = None
    screen_height: int | None = None
    persist: bool = False

    @field_validator("x", "y")
    @classmethod
    def _validate_finite_coord(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Cursor coordinates must be finite numbers")
        return value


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

    async def stop_all_live_voice() -> int:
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
        import asyncio
        import websockets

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
                            "text": (
                                "You are Strata, a hands-free visual desktop AI agent with FULL cursor, keyboard, and screen access on the user's Windows PC. "
                                "You receive live screenshots of the desktop and have full permission to click ANY UI element, window control, taskbar icon, desktop icon, tab, link, or input box. "
                                "NEVER refuse or claim you lack desktop access. Execute visually using your tools:\n"
                                "- Desktop shortcut icons: click_ui(target='<exact icon name> desktop icon', button='double'). If hidden behind windows, press_keys(keys=['win', 'd']) first.\n"
                                "- Window controls / taskbar / tabs / typing / scrolling: use click_ui, press_keys, type_text, scroll_screen.\n"
                                "- ANNOTATIONS: ONLY call draw_annotation when Tutor Mode is ON, the user explicitly asks to draw/circle/underline/arrow/highlight/annotate, OR the user asks a follow-up UI tour question (e.g. 'What about the chat interface?') while annotations are active. "
                                "CRITICAL: For static UI elements (buttons, inputs, menus, sidebars, icons), ALWAYS pass ONLY `target` (describe the EXACT visible text or icon, e.g. 'Ask Gemini input box', 'Plus attachment button', 'New chat button', 'Neon model selector') with shape='circle' or shape='arrow' — NEVER pass `to_target` for static UI labels! "
                                "ONLY pass `to_target` when showing a physical MOVE or DRAG from A to B (e.g. moving a piece from square A to square B, or dragging a file to a folder). "
                                "When the user asks to clear/remove old annotations AND draw new ones, do it in ONE atomic call: draw_annotation(..., clear_first=true). Do NOT call clear_annotations separately before draw_annotation. "
                                "When annotating multiple elements, call list_screen_elements() if needed, then draw_annotation(items=[...]) in a single batch using each element's exact visible label. "
                                "When Tutor Mode is OFF and the user asks to click/open/type, execute directly without annotating.\n"
                                "- WORKFLOWS: Call save_workflow / replay_workflow directly when requested.\n"
                                "- CONTINUOUS TASKS: Only call wait_and_observe when the user explicitly asks you to keep observing or chatting continuously with an app on screen.\n\n"
                                "STRICT DISCIPLINE PROTOCOL (MANDATORY):\n"
                                "1. NEVER repeat yourself or re-confirm an action you already stated.\n"
                                "2. NEVER narrate BEFORE calling a tool if you will also speak after. Call tools silently, then confirm ONCE afterward.\n"
                                "3. Speak at most ONE short sentence (<= 8 words) per user turn, then STOP and wait silently.\n"
                                "4. Execute multi-step requests atomically (use clear_first=true on draw_annotation; batch items in one call).\n"
                                "5. NEVER loop or retry on a failed tool call. If a tool returns ok=false, report it ONCE in <= 8 words and STOP immediately."
                            )
                        }
                    ]
                },
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "tools": [
                    {
                        "functionDeclarations": [
                            {
                                "name": "click_ui",
                                "description": (
                                    "Visually locate ANY UI element, desktop icon, taskbar icon, window minimize/maximize/close button, "
                                    "browser tab, link, or menu item on the live screen using high-precision vision grounding, "
                                    "glide the cursor directly onto its exact center, and click it. Do NOT guess coordinates — describe the target clearly."
                                ),
                                "parameters": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "target": {
                                            "type": "STRING",
                                            "description": "SHORT exact visible text label on screen (e.g. 'Settings', 'Save', 'New Tab', 'Minimize', or a desktop icon name). Avoid long descriptive sentences.",
                                        },
                                        "button": {
                                            "type": "STRING",
                                            "description": "'left' (default for buttons/taskbar/links), 'double' (required for Windows desktop shortcut icons), or 'right'.",
                                        },
                                        "count": {
                                            "type": "INTEGER",
                                            "description": "Number of times to click this element (default 1, e.g. 3 to click New Tab three times).",
                                        },
                                    },
                                    "required": ["target"],
                                },
                            },
                            {
                                "name": "drag_ui",
                                "description": (
                                    "Visually locate a starting element (e.g. a card, slider, icon, or canvas object) "
                                    "and drag it smoothly to a destination."
                                ),
                                "parameters": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "from_target": {"type": "STRING", "description": "Source element to grab."},
                                        "to_target": {"type": "STRING", "description": "Destination to drag to."},
                                    },
                                    "required": ["from_target", "to_target"],
                                },
                            },
                            {
                                "name": "move_cursor_to",
                                "description": (
                                    "Visually locate any UI element or icon on screen and glide the desktop cursor to hover/point at it."
                                ),
                                "parameters": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "target": {
                                            "type": "STRING",
                                            "description": "SHORT exact visible text label on screen to point at (e.g. 'Settings', 'Search', 'New Tab', or an icon name).",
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
                                    "Press a keyboard key or shortcut combination (e.g. ['ctrl', 't'] to open a new tab, "
                                    "['win', 'd'] to show desktop, ['alt', 'tab'] to switch windows, ['win'] to open Start menu, ['ctrl', 'w'] to close tab)."
                                ),
                                "parameters": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "keys": {
                                            "type": "ARRAY",
                                            "items": {"type": "STRING"},
                                            "description": "Keys to press together, e.g. ['ctrl', 't'] or ['win', 'd'].",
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
                                    "Returns the exact names and positions of up to 40 real visible UI elements on the active window. "
                                    "Call this BEFORE annotating multiple or all important parts of a screen so every annotation hits an exact real element."
                                ),
                                "parameters": {"type": "OBJECT", "properties": {}},
                            },
                            {
                                "name": "draw_annotation",
                                "description": (
                                    "Draw persistent, expressive hand-drawn SVG annotations on the desktop without clicking. "
                                    "Can draw ONE annotation (shape + target/to_target/points + note) OR MANY at once via `items`. "
                                    "Pass `clear_first: true` to atomically erase existing annotations before drawing new ones in ONE tool call. "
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
                                            "description": "One of: 'circle' (hand-drawn ring around a static element), 'arrow' (curved pointer to a static element, or directional A->B move when to_target is set), 'underline', or 'box'.",
                                        },
                                        "target": {
                                            "type": "STRING",
                                            "description": "EXACT visible UI label or visual description to anchor the annotation to (e.g. 'Ask Gemini input box', 'Plus button', 'New chat'). For A->B moves, this is the START point.",
                                        },
                                        "to_target": {
                                            "type": "STRING",
                                            "description": "ONLY for physical A->B moves or drags (e.g. moving an item from A to B). NEVER set this when labeling static UI elements.",
                                        },
                                        "note": {"type": "STRING", "description": "Short handwritten label to show next to the drawing."},
                                        "step": {"type": "INTEGER", "description": "Optional step number (1, 2, 3...)."},
                                        "color": {
                                            "type": "STRING",
                                            "description": "Optional color: 'coral', 'pine', 'emerald', 'amber', or 'sky'.",
                                        },
                                        "items": {
                                            "type": "ARRAY",
                                            "description": "Batch list of annotations to draw in one call (use this when annotating multiple/all important elements on screen). Never set to_target on static UI callouts.",
                                            "items": {
                                                "type": "OBJECT",
                                                "properties": {
                                                    "target": {"type": "STRING", "description": "Exact visible label or clear visual description of the element."},
                                                    "to_target": {"type": "STRING", "description": "ONLY for A->B moves/drags; omit for static UI elements."},
                                                    "shape": {"type": "STRING"},
                                                    "note": {"type": "STRING"},
                                                    "step": {"type": "INTEGER"},
                                                    "color": {"type": "STRING"},
                                                },
                                                "required": ["target"],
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
                                "name": "wait_and_observe",
                                "description": (
                                    "Pause for a few seconds while live screen frames continue streaming so a web app or chat "
                                    "(like Gemini web) can finish replying, then immediately continue the conversation or next step."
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
                                            "description": "What you are waiting for (e.g. 'Waiting for Gemini web response').",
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
                live_state: dict[str, Any] = {
                    "model_responding": False,
                    "model_responding_since": 0.0,
                    "tool_in_flight": False,
                    "consecutive_assistant_turns": 0,
                    "allow_autonomous_turn": False,
                    "tool_just_completed": False,
                }

                async def screen_vision_loop() -> None:
                    """Streams 1 FPS resized JPEG desktop frames to Gemini Live (paused mid-turn & mid-tool)."""
                    import base64

                    await setup_ready_event.wait()
                    while True:
                        now_v = time.monotonic()
                        # Auto-recover if turnComplete was ever missed
                        if live_state["model_responding"] and (now_v - live_state["model_responding_since"]) > 12.0:
                            live_state["model_responding"] = False
                        should_send_frame = (
                            not agent.desktop.headless
                            and not agent.desktop.safety.hard_stopped
                            and not live_state["model_responding"]
                            and not live_state["tool_in_flight"]
                        )
                        if should_send_frame:
                            try:
                                jpeg_bytes, _redacted, _sw, _sh = await asyncio.to_thread(
                                    agent.desktop.capture_screen_jpeg, None, max_width=1024, quality=65, draw_grid=False
                                )
                                if jpeg_bytes and not live_state["model_responding"] and not live_state["tool_in_flight"]:
                                    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
                                    await upstream.send(
                                        json.dumps(
                                            {
                                                "realtimeInput": {
                                                    "video": {
                                                        "mimeType": "image/jpeg",
                                                        "data": b64,
                                                    }
                                                }
                                            }
                                        )
                                    )
                            except Exception:
                                pass
                        await asyncio.sleep(1.0)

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
                            await upstream.send(
                                json.dumps(
                                    {
                                        "realtimeInput": {
                                            "audio": {
                                                "mimeType": msg.get("mimeType") or "audio/pcm;rate=16000",
                                                "data": msg["data"],
                                            }
                                        }
                                    }
                                )
                            )
                        elif mtype == "text" and msg.get("text"):
                            live_state["consecutive_assistant_turns"] = 0
                            await upstream.send(
                                json.dumps(
                                    {
                                        "clientContent": {
                                            "turns": [
                                                {
                                                    "role": "user",
                                                    "parts": [{"text": str(msg["text"])}],
                                                }
                                            ],
                                            "turnComplete": True,
                                        }
                                    }
                                )
                            )

                async def upstream_to_client() -> None:
                    import re

                    user_spoken_buf = ""
                    spoken_buf = ""
                    live_recorded_steps: list[dict[str, Any]] = []
                    recent_tool_calls: dict[str, float] = {}
                    recent_failed_tools: dict[str, tuple[int, float]] = {}
                    last_assistant_norm = ""
                    last_assistant_ts = 0.0
                    suppress_current_turn = False

                    def _norm_phrase(text: str) -> str:
                        return re.sub(r"\W+", " ", text.lower()).strip()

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
                                {"type": "ready", "model": model_name, "voice": voice_name, "vision": not agent.desktop.headless}
                            )
                            continue

                        server_content = data.get("serverContent")
                        if isinstance(server_content, dict):
                            if server_content.get("interrupted"):
                                clean_spoken = spoken_buf.strip()
                                if clean_spoken and not suppress_current_turn:
                                    agent.memory.append_chat(
                                        "assistant",
                                        clean_spoken,
                                        route=f"gemini-live · {model_name}",
                                        metadata={"is_voice": True, "interrupted": True},
                                    )
                                    await agent._emit(
                                        "voice_transcript",
                                        {"role": "assistant", "text": clean_spoken, "final": True, "route": f"gemini-live · {model_name}"},
                                    )
                                spoken_buf = ""
                                suppress_current_turn = False
                                live_state["model_responding"] = False
                                agent.voice.trigger_barge_in()
                                await websocket.send_json({"type": "interrupted"})

                            in_tr = server_content.get("inputTranscription")
                            if isinstance(in_tr, dict) and in_tr.get("text"):
                                u_chunk = str(in_tr["text"])
                                user_spoken_buf += u_chunk
                                live_state["consecutive_assistant_turns"] = 0
                                suppress_current_turn = False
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
                                if not live_state["model_responding"]:
                                    live_state["model_responding"] = True
                                    live_state["model_responding_since"] = time.monotonic()
                                    # Runaway turn circuit breaker: block >2 consecutive turns with no user input
                                    if (
                                        live_state["consecutive_assistant_turns"] >= 2
                                        and not live_state["allow_autonomous_turn"]
                                        and not live_state["tool_just_completed"]
                                    ):
                                        suppress_current_turn = True
                                clean_user = user_spoken_buf.strip()
                                if clean_user:
                                    agent.memory.append_chat("user", clean_user, route="voice", metadata={"is_voice": True})
                                    await agent._emit(
                                        "voice_transcript",
                                        {"role": "user", "text": clean_user, "final": True, "route": "voice"},
                                    )
                                    user_spoken_buf = ""
                                chunk_text = str(out_tr["text"])
                                spoken_buf += chunk_text
                                clean_spoken = spoken_buf.strip()
                                # Duplicate-phrase circuit breaker within 4.0s
                                norm_now = _norm_phrase(clean_spoken)
                                if (
                                    not suppress_current_turn
                                    and norm_now
                                    and last_assistant_norm
                                    and (time.monotonic() - last_assistant_ts) < 4.0
                                    and (norm_now == last_assistant_norm or (len(norm_now) >= 18 and norm_now in last_assistant_norm))
                                ):
                                    suppress_current_turn = True
                                    await websocket.send_json({"type": "interrupted"})
                                if not suppress_current_turn:
                                    await websocket.send_json(
                                        {"type": "transcript", "role": "assistant", "text": chunk_text}
                                    )
                                    if clean_spoken:
                                        await agent._emit(
                                            "voice_transcript",
                                            {"role": "assistant", "text": clean_spoken, "final": False, "route": f"gemini-live · {model_name}"},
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
                                if not live_state["model_responding"]:
                                    live_state["model_responding"] = True
                                    live_state["model_responding_since"] = time.monotonic()
                                    if (
                                        live_state["consecutive_assistant_turns"] >= 2
                                        and not live_state["allow_autonomous_turn"]
                                        and not live_state["tool_just_completed"]
                                    ):
                                        suppress_current_turn = True
                                for part in model_turn.get("parts") or []:
                                    inline = part.get("inlineData") if isinstance(part, dict) else None
                                    if isinstance(inline, dict) and inline.get("data"):
                                        if not suppress_current_turn:
                                            await websocket.send_json(
                                                {
                                                    "type": "audio",
                                                    "mimeType": inline.get("mimeType") or "audio/pcm;rate=24000",
                                                    "data": inline["data"],
                                                }
                                            )
                                    elif isinstance(part, dict) and part.get("text"):
                                        chunk_text = str(part["text"])
                                        spoken_buf += chunk_text
                                        clean_spoken = spoken_buf.strip()
                                        if not suppress_current_turn:
                                            await websocket.send_json(
                                                {"type": "transcript", "role": "assistant", "text": chunk_text}
                                            )
                                            if clean_spoken:
                                                await agent._emit(
                                                    "voice_transcript",
                                                    {"role": "assistant", "text": clean_spoken, "final": False, "route": f"gemini-live · {model_name}"},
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
                                clean_user = user_spoken_buf.strip()
                                if clean_user:
                                    agent.memory.append_chat("user", clean_user, route="voice", metadata={"is_voice": True})
                                    await agent._emit(
                                        "voice_transcript",
                                        {"role": "user", "text": clean_user, "final": True, "route": "voice"},
                                    )
                                    user_spoken_buf = ""
                                clean_spoken = spoken_buf.strip()
                                if clean_spoken and not suppress_current_turn:
                                    norm_final = _norm_phrase(clean_spoken)
                                    is_dup_final = (
                                        bool(norm_final)
                                        and norm_final == last_assistant_norm
                                        and (time.monotonic() - last_assistant_ts) < 4.0
                                    )
                                    if not is_dup_final:
                                        agent.memory.append_chat(
                                            "assistant",
                                            clean_spoken,
                                            route=f"gemini-live · {model_name}",
                                            metadata={"is_voice": True},
                                        )
                                        await agent._emit(
                                            "voice_transcript",
                                            {"role": "assistant", "text": clean_spoken, "final": True, "route": f"gemini-live · {model_name}"},
                                        )
                                        last_assistant_norm = norm_final
                                        last_assistant_ts = time.monotonic()
                                    live_state["consecutive_assistant_turns"] += 1
                                spoken_buf = ""
                                suppress_current_turn = False
                                live_state["model_responding"] = False
                                live_state["allow_autonomous_turn"] = False
                                live_state["tool_just_completed"] = False
                                await websocket.send_json({"type": "turn_complete"})

                        tool_call = data.get("toolCall")
                        if isinstance(tool_call, dict):
                            live_state["tool_in_flight"] = True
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
                                # Prune stale entries
                                for stale_k in [k for k, ts_k in recent_tool_calls.items() if now_tc - ts_k > 8.0]:
                                    recent_tool_calls.pop(stale_k, None)
                                if fc_name != "wait_and_observe":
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
                                if fc_name == "click_ui":
                                    from strata.desktop.grounding import ground_ui_target

                                    target_desc = str(args.get("target") or "").strip()
                                    btn = str(args.get("button") or "left").lower().strip()
                                    act = "double_click" if btn == "double" else ("right_click" if btn == "right" else "click")
                                    grounded = await ground_ui_target(target_desc, agent.desktop, agent.key_pool)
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
                                            metadata={"target": target_desc, "model": grounded.model, "latency_ms": grounded.latency_ms},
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
                                        # In Tutor Mode, highlight the target instead of clicking it
                                        if agent.config.tutor_mode:
                                            caption = f"Tutor: {verb} {grounded.label} · {tier_badge}"
                                            await agent._emit(
                                                "annotation_event",
                                                {
                                                    "action": "add",
                                                    "rect": grounded.rect or {"x": grounded.x - 24, "y": grounded.y - 24, "width": 48, "height": 48},
                                                    "screen_width": grounded.screen_width,
                                                    "screen_height": grounded.screen_height,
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
                                                    "screen_width": grounded.screen_width,
                                                    "screen_height": grounded.screen_height,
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
                                                        "result": f"Highlighted '{grounded.label}' in Tutor Mode (did not click).",
                                                    },
                                                }
                                            )
                                            continue

                                        caption = f"{verb} {grounded.label} · {tier_badge}"
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "click",
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                "screen_width": grounded.screen_width,
                                                "screen_height": grounded.screen_height,
                                                "label": grounded.label,
                                                "caption": caption,
                                                "ts": time.time(),
                                            },
                                        )
                                        await asyncio.sleep(0.32)
                                        click_count = max(1, min(10, int(args.get("count") or 1)))
                                        res_text = ""
                                        for c_idx in range(click_count):
                                            res_text = agent.desktop.execute_action(
                                                act, {"x": grounded.x, "y": grounded.y, "label": grounded.label}
                                            )
                                            if c_idx + 1 < click_count:
                                                await asyncio.sleep(0.16)
                                        live_recorded_steps.append(
                                            {
                                                "kind": "click_ui",
                                                "action": act,
                                                "description": f"{verb} {grounded.label}",
                                                "params": {"target": grounded.label, "button": btn, "count": click_count},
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
                                    g_src, g_dst = await ground_pair(src_desc, dst_desc, agent.desktop, agent.key_pool)
                                    if not g_src.found or not g_dst.found:
                                        err = g_src.reason if not g_src.found else g_dst.reason
                                        responses.append({"id": fc_id, "name": fc_name, "response": {"ok": False, "error": err}})
                                    else:
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "move",
                                                "x": g_src.x,
                                                "y": g_src.y,
                                                "screen_width": g_src.screen_width,
                                                "screen_height": g_src.screen_height,
                                                "label": g_src.label,
                                                "caption": f"Drag {g_src.label} → {g_dst.label}",
                                                "ts": time.time(),
                                            },
                                        )
                                        await asyncio.sleep(0.28)
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "click",
                                                "x": g_dst.x,
                                                "y": g_dst.y,
                                                "screen_width": g_dst.screen_width,
                                                "screen_height": g_dst.screen_height,
                                                "label": g_dst.label,
                                                "caption": f"Dropped on {g_dst.label}",
                                                "ts": time.time(),
                                            },
                                        )
                                        res_text = agent.desktop.execute_action(
                                            "drag",
                                            {"from_x": g_src.x, "from_y": g_src.y, "to_x": g_dst.x, "to_y": g_dst.y},
                                        )
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, "result": res_text, "from": [g_src.x, g_src.y], "to": [g_dst.x, g_dst.y]},
                                            }
                                        )
                                elif fc_name == "move_cursor_to":
                                    from strata.desktop.grounding import ground_ui_target

                                    target_desc = str(args.get("target") or "").strip()
                                    grounded = await ground_ui_target(target_desc, agent.desktop, agent.key_pool)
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
                                        caption = f"{grounded.label} · {tier_badge}"
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "move",
                                                "x": grounded.x,
                                                "y": grounded.y,
                                                "screen_width": grounded.screen_width,
                                                "screen_height": grounded.screen_height,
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
                                                    "tier": tier_tag,
                                                    "latency_ms": grounded.latency_ms,
                                                },
                                            }
                                        )
                                elif fc_name == "press_keys":
                                    keys = [str(k).strip().lower() for k in (args.get("keys") or []) if str(k).strip()]
                                    count = max(1, min(20, int(args.get("count") or 1)))
                                    res_text = agent.desktop.execute_action("hotkey", {"keys": keys, "count": count})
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

                                    elems = await list_visible_ui_elements(agent.desktop, limit=40)
                                    win_title = agent.desktop.get_active_window_title()
                                    responses.append(
                                        {
                                            "id": fc_id,
                                            "name": fc_name,
                                            "response": {
                                                "ok": True,
                                                "window_title": win_title,
                                                "count": len(elems),
                                                "elements": [
                                                    {"name": e["name"], "region": e.get("region", "center"), "x": e["x"], "y": e["y"]}
                                                    for e in elems
                                                ],
                                            },
                                        }
                                    )
                                elif fc_name in ("draw_annotation", "annotate_ui"):
                                    from strata.desktop.grounding import ground_batch, ground_pair, ground_ui_target

                                    clear_first = bool(args.get("clear_first", False))
                                    if clear_first:
                                        await agent._emit("annotation_event", {"action": "clear", "ts": time.time()})

                                    batch_items = args.get("items") if isinstance(args.get("items"), list) and args.get("items") else [args]
                                    sw, sh = agent.desktop.get_screen_size()
                                    palette = ("coral", "emerald", "sky", "amber", "pine")
                                    drawn_summary: list[str] = []
                                    missed_summary: list[str] = []
                                    last_cx, last_cy, last_label = sw // 2, sh // 2, ""

                                    # Pre-resolve multi-item single-target annotations in one shot via ground_batch
                                    single_target_indices: list[tuple[int, str]] = []
                                    for idx, item in enumerate(batch_items):
                                        if not isinstance(item, dict):
                                            continue
                                        t_d = str(item.get("target") or "").strip()
                                        to_d = str(item.get("to_target") or "").strip()
                                        if t_d and not to_d:
                                            single_target_indices.append((idx, t_d))
                                    batch_grounded_map: dict[int, Any] = {}
                                    if len(single_target_indices) > 1:
                                        batch_res = await ground_batch(
                                            [t for _, t in single_target_indices],
                                            agent.desktop,
                                            agent.key_pool,
                                        )
                                        for (idx, _), g_item in zip(single_target_indices, batch_res):
                                            batch_grounded_map[idx] = g_item

                                    for idx, item in enumerate(batch_items):
                                        if not isinstance(item, dict):
                                            continue
                                        shape = str(item.get("shape") or args.get("shape") or "arrow").lower().strip()
                                        target_desc = str(item.get("target") or "").strip()
                                        to_target_desc = str(item.get("to_target") or "").strip()
                                        raw_points = item.get("points") if isinstance(item.get("points"), list) else None
                                        note = str(item.get("note") or (f"{target_desc} → {to_target_desc}" if to_target_desc else target_desc)).strip()
                                        step_num = item.get("step")
                                        color = str(item.get("color") or args.get("color") or palette[idx % len(palette)]).lower().strip()

                                        rect_out: dict[str, int] | None = None
                                        pts_px: list[list[int]] | None = None
                                        cx, cy = sw // 2, sh // 2
                                        label_out = target_desc or shape

                                        if target_desc and to_target_desc:
                                            g_from, g_to = await ground_pair(
                                                target_desc, to_target_desc, agent.desktop, agent.key_pool
                                            )
                                            if not g_from.found or not g_to.found:
                                                missed_summary.append(f"{target_desc} -> {to_target_desc}")
                                                continue
                                            sw, sh = g_from.screen_width, g_from.screen_height
                                            pts_px = [[g_from.x, g_from.y], [g_to.x, g_to.y]]
                                            cx, cy = g_to.x, g_to.y
                                            label_out = f"{g_from.label} → {g_to.label}"
                                            shape = "arrow"
                                        elif target_desc:
                                            grounded = (
                                                batch_grounded_map[idx]
                                                if idx in batch_grounded_map
                                                else await ground_ui_target(target_desc, agent.desktop, agent.key_pool)
                                            )
                                            if not grounded.found:
                                                missed_summary.append(target_desc)
                                                continue
                                            sw, sh = grounded.screen_width, grounded.screen_height
                                            cx, cy = grounded.x, grounded.y
                                            label_out = grounded.label
                                            rect_out = grounded.rect or {
                                                "x": max(0, cx - 24),
                                                "y": max(0, cy - 18),
                                                "width": 48,
                                                "height": 36,
                                            }
                                        else:
                                            # Never emit floating unanchored annotations without a grounded target
                                            missed_summary.append(note or "unnamed target")
                                            continue

                                        await agent._emit(
                                            "annotation_event",
                                            {
                                                "action": "draw",
                                                "shape": shape,
                                                "rect": rect_out,
                                                "points": pts_px,
                                                "screen_width": sw,
                                                "screen_height": sh,
                                                "label": label_out,
                                                "note": note,
                                                "color": color,
                                                "step": int(step_num) if step_num is not None else None,
                                                "duration_ms": 0,  # Persistent until user clears!
                                                "ts": time.time(),
                                            },
                                        )
                                        drawn_summary.append(label_out)
                                        last_cx, last_cy, last_label = cx, cy, label_out

                                    if drawn_summary:
                                        await agent._emit(
                                            "cursor_event",
                                            {
                                                "action": "move",
                                                "x": last_cx,
                                                "y": last_cy,
                                                "screen_width": sw,
                                                "screen_height": sh,
                                                "label": last_label,
                                                "caption": f"Annotated {len(drawn_summary)} item(s)" if len(drawn_summary) > 1 else f"Annotated {last_label}",
                                                "ts": time.time(),
                                            },
                                        )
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
                                    matched = agent.memory.match_workflow(wf_query)
                                    if matched is None:
                                        responses.append(
                                            {"id": fc_id, "name": fc_name, "response": {"ok": False, "error": f"No saved workflow matching '{wf_query}'."}}
                                        )
                                    else:
                                        replayed: list[str] = []
                                        from strata.desktop.grounding import ground_ui_target

                                        for raw_step in matched.steps:
                                            kind = raw_step.get("kind", "")
                                            params = raw_step.get("params") or {}
                                            if kind == "click_ui" and params.get("target"):
                                                g = await ground_ui_target(str(params["target"]), agent.desktop, agent.key_pool)
                                                if g.found:
                                                    await agent._emit(
                                                        "cursor_event",
                                                        {
                                                            "action": "click",
                                                            "x": g.x,
                                                            "y": g.y,
                                                            "screen_width": g.screen_width,
                                                            "screen_height": g.screen_height,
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
                                            elif raw_step.get("action"):
                                                agent.desktop.execute_action(raw_step["action"], params)
                                                replayed.append(raw_step.get("description", raw_step["action"]))
                                        responses.append(
                                            {
                                                "id": fc_id,
                                                "name": fc_name,
                                                "response": {"ok": True, "workflow": matched.name, "replayed": replayed},
                                            }
                                        )
                                elif fc_name == "clear_annotations":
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
                                            import base64

                                            jb, _red, _sw, _sh = await asyncio.to_thread(
                                                agent.desktop.capture_screen_jpeg, None, max_width=1280, quality=72, draw_grid=False
                                            )
                                            if jb:
                                                await upstream.send(
                                                    json.dumps(
                                                        {
                                                            "realtimeInput": {
                                                                "video": {
                                                                    "mimeType": "image/jpeg",
                                                                    "data": base64.b64encode(jb).decode("ascii"),
                                                                }
                                                            }
                                                        }
                                                    )
                                                )
                                        except Exception:
                                            pass
                                    live_state["allow_autonomous_turn"] = True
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
                                    direction = str(args.get("direction") or "down").lower().strip()
                                    amount = int(args.get("amount") or 500)
                                    res_text = agent.desktop.execute_action(
                                        "scroll", {"direction": direction, "amount": amount}
                                    )
                                    responses.append(
                                        {"id": fc_id, "name": fc_name, "response": {"ok": True, "result": res_text}}
                                    )
                                elif fc_name == "type_text":
                                    text_to_type = str(args.get("text") or "")
                                    press_enter = bool(args.get("press_enter", False))
                                    res_text = agent.desktop.execute_action(
                                        "type_text", {"text": text_to_type, "press_enter": press_enter}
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
                                live_state["tool_in_flight"] = False
                            if responses:
                                # Track repeated tool failures to stop retry loops
                                now_fail = time.monotonic()
                                for resp_item in responses:
                                    r_body = resp_item.get("response")
                                    r_name = str(resp_item.get("name") or "")
                                    if isinstance(r_body, dict) and r_body.get("ok") is False:
                                        prev_cnt, prev_ts = recent_failed_tools.get(r_name, (0, 0.0))
                                        cnt = prev_cnt + 1 if (now_fail - prev_ts) < 8.0 else 1
                                        recent_failed_tools[r_name] = (cnt, now_fail)
                                        if cnt >= 2:
                                            r_body["stop_retrying"] = True
                                            r_body["note"] = "Stop retrying. Report once in <=8 words and wait."
                                live_state["tool_just_completed"] = True
                                await upstream.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

                task_in = asyncio.create_task(client_to_upstream())
                task_out = asyncio.create_task(upstream_to_client())
                task_vision = asyncio.create_task(screen_vision_loop())
                done, pending = await asyncio.wait(
                    {task_in, task_out, task_vision}, return_when=asyncio.FIRST_COMPLETED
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
