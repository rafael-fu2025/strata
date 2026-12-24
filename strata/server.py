"""FastAPI + WebSocket local server for Strata Floating Bar and Full Console."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from strata.agent import StrataAgent
from strata.config import CustomProvider, save_config, slugify_provider_id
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
    default_model: str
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
    api_format: Literal["openai_compatible", "anthropic_compatible"] | None = None
    requires_api_key: bool | None = None
    extra_headers: dict[str, str] | None = None
    enabled: bool | None = None


def create_app(data_dir: Path | None = None, headless: bool | None = None) -> FastAPI:
    app = FastAPI(title="Strata", version="0.1.0")
    agent = StrataAgent(data_dir=data_dir, headless=headless)
    app.state.agent = agent

    web_dir = Path(__file__).parent / "web"
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        index_file = web_dir / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Strata Web UI not found</h1>", status_code=404)
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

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
        updated = agent.update_config(patch)
        return {
            "config": updated.masked_dict(),
            "providers": agent.providers.detect_providers(),
            "custom_providers": [cp.model_dump() for cp in updated.custom_providers],
            "voice_session": agent.voice.get_session_descriptor(),
        }

    # --- Physical Safety Watchdog Endpoints ---

    @app.post("/api/safety/pause")
    async def safety_pause() -> dict[str, Any]:
        agent.desktop.safety.on_user_mouse_or_key("manual")
        return agent.desktop.safety.status_dict()

    @app.post("/api/safety/escape")
    async def safety_escape() -> dict[str, Any]:
        triggered = agent.desktop.safety.on_escape_pressed()
        return {"hard_stop_triggered": triggered, **agent.desktop.safety.status_dict()}

    @app.post("/api/safety/resume")
    async def safety_resume() -> dict[str, Any]:
        agent.desktop.safety.resume()
        return agent.desktop.safety.status_dict()

    # --- Workflows & Memory ---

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

    @app.get("/api/custom-providers")
    async def list_custom_providers() -> dict[str, Any]:
        return {
            "custom_providers": [cp.model_dump() for cp in agent.config.custom_providers],
            "providers": agent.providers.detect_providers(),
        }

    @app.post("/api/custom-providers")
    async def create_custom_provider(req: CustomProviderCreateRequest) -> dict[str, Any]:
        if not req.name.strip() or not req.base_url.strip() or not req.default_model.strip():
            raise HTTPException(status_code=400, detail="Name, base_url, and default_model are required.")
        cp_id = slugify_provider_id(req.id or req.name)
        if agent.config.get_custom_provider(cp_id) is not None:
            raise HTTPException(status_code=409, detail=f"Custom provider '{cp_id}' already exists.")

        cp = CustomProvider(
            id=cp_id,
            name=req.name.strip(),
            base_url=req.base_url.strip().rstrip("/"),
            api_format=req.api_format,
            default_model=req.default_model.strip(),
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
        return {
            "provider": cp.model_dump(),
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": agent.providers.detect_providers(),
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
        if req.default_model is not None and req.default_model.strip():
            cp.default_model = req.default_model.strip()
        if req.api_format is not None:
            cp.api_format = req.api_format
        if req.requires_api_key is not None:
            cp.requires_api_key = req.requires_api_key
        if req.extra_headers is not None:
            cp.extra_headers = req.extra_headers
        if req.enabled is not None:
            cp.enabled = req.enabled

        save_config(agent.config, agent.data_dir)
        return {
            "provider": cp.model_dump(),
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": agent.providers.detect_providers(),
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
        return {
            "deleted": True,
            "custom_providers": [c.model_dump() for c in agent.config.custom_providers],
            "providers": agent.providers.detect_providers(),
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

    # --- Autonomous Voice Self-Testing Lab ---

    @app.post("/api/voice-lab/run")
    async def run_voice_lab(play_audio: bool = False) -> dict[str, Any]:
        return await run_voice_test_suite(agent, play_audio=play_audio)

    # --- Real-Time Event & Voice WebSocket ---

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()

        async def forward(event: dict[str, Any]) -> None:
            await websocket.send_json(event)

        agent.add_event_listener(forward)
        try:
            await websocket.send_json({"type": "connected", "data": {"mode": agent.config.mode}})
            while True:
                msg = await websocket.receive_json()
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
        except WebSocketDisconnect:
            pass
        finally:
            agent.remove_event_listener(forward)

    return app
