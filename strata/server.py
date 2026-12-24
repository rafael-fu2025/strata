"""FastAPI + WebSocket local server for Strata Floating Bar and Full Console."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from strata.agent import StrataAgent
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
