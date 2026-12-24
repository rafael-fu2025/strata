"""Persistent configuration and runtime settings for Strata."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


DEFAULT_PRIVACY_EXCLUDED_WINDOWS = [
    "InPrivate",
    "Incognito",
    "Private Browsing",
    "1Password",
    "Bitwarden",
    "KeePass",
    "Keychain Access",
]


class ProviderSecrets(BaseModel):
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    fish_api_key: str = ""
    firecrawl_api_key: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"


class VoiceProfile(BaseModel):
    id: str
    name: str
    provider: Literal["fish-live-3", "fish-realtime", "gemini-live", "browser"]
    voice_id: str = ""
    cloned: bool = False
    sample_count: int = 0


class StrataConfig(BaseModel):
    # Primary reasoning/planning model ("provider:model" or CLI subscription)
    active_provider: str = "local:heuristic"
    active_model: str = "auto"

    # Fast decision layer
    decision_backend: Literal["gemini-decision-2", "openai-decision", "local"] = "gemini-decision-2"
    decision_risk_threshold: float = 0.45
    decision_injection_threshold: float = 0.50

    # Execution safety & privacy
    mode: Literal["safety", "yolo"] = "safety"
    pause_on_user_input: bool = True
    double_escape_hard_stop: bool = True
    privacy_excluded_windows: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PRIVACY_EXCLUDED_WINDOWS)
    )
    allow_uncensored_local: bool = True

    # Real-time voice
    voice_provider: Literal["fish-live-3", "fish-realtime", "gemini-live", "browser"] = "fish-live-3"
    active_voice_id: str = "default"
    voice_profiles: list[VoiceProfile] = Field(
        default_factory=lambda: [
            VoiceProfile(
                id="default",
                name="Strata Default",
                provider="fish-live-3",
                voice_id="default",
                cloned=False,
            ),
            VoiceProfile(
                id="gemini-duplex",
                name="Gemini Live Duplex",
                provider="gemini-live",
                voice_id="Aoede",
                cloned=False,
            ),
        ]
    )

    # Research & Studio
    research_provider: Literal["firecrawl", "direct"] = "firecrawl"
    studio_provider: Literal["nano-banana", "local-canvas"] = "nano-banana"

    # Server
    host: str = "127.0.0.1"
    port: int = 7742

    # Secrets (hydrated from env if empty)
    secrets: ProviderSecrets = Field(default_factory=ProviderSecrets)

    def resolve_secret(self, field_name: str, env_var: str) -> str:
        val = getattr(self.secrets, field_name, "") or ""
        return val.strip() or os.environ.get(env_var, "").strip()

    def masked_dict(self) -> dict:
        data = self.model_dump()
        masked_secrets = {}
        env_map = {
            "openai_api_key": "OPENAI_API_KEY",
            "anthropic_api_key": "ANTHROPIC_API_KEY",
            "gemini_api_key": "GEMINI_API_KEY",
            "openrouter_api_key": "OPENROUTER_API_KEY",
            "fish_api_key": "FISH_API_KEY",
            "firecrawl_api_key": "FIRECRAWL_API_KEY",
        }
        for key, env_var in env_map.items():
            resolved = self.resolve_secret(key, env_var)
            masked_secrets[key] = (
                f"{resolved[:4]}...{resolved[-4:]}" if len(resolved) > 10 else ("configured" if resolved else "")
            )
            masked_secrets[f"{key}_set"] = bool(resolved)
        masked_secrets["ollama_base_url"] = (
            self.secrets.ollama_base_url or os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        )
        data["secrets"] = masked_secrets
        return data


def get_data_dir(custom_dir: str | Path | None = None) -> Path:
    if custom_dir:
        path = Path(custom_dir).expanduser().resolve()
    elif os.environ.get("STRATA_DATA_DIR"):
        path = Path(os.environ["STRATA_DATA_DIR"]).expanduser().resolve()
    else:
        path = Path.home() / ".strata"
    path.mkdir(parents=True, exist_ok=True)
    (path / "workflows").mkdir(parents=True, exist_ok=True)
    (path / "studio").mkdir(parents=True, exist_ok=True)
    return path


def load_config(data_dir: Path | None = None) -> StrataConfig:
    root = get_data_dir(data_dir)
    cfg_path = root / "config.json"
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg = StrataConfig.model_validate(raw)
        except Exception:
            cfg = StrataConfig()
    else:
        cfg = StrataConfig()

    # Apply environment overrides when present
    if os.environ.get("STRATA_MODE") in ("safety", "yolo"):
        cfg.mode = os.environ["STRATA_MODE"]  # type: ignore[assignment]
    if os.environ.get("STRATA_DECISION_BACKEND") in ("gemini-decision-2", "openai-decision", "local"):
        cfg.decision_backend = os.environ["STRATA_DECISION_BACKEND"]  # type: ignore[assignment]
    if os.environ.get("STRATA_VOICE_PROVIDER") in ("fish-live-3", "fish-realtime", "gemini-live", "browser"):
        cfg.voice_provider = os.environ["STRATA_VOICE_PROVIDER"]  # type: ignore[assignment]
    if os.environ.get("STRATA_HOST"):
        cfg.host = os.environ["STRATA_HOST"]
    if os.environ.get("STRATA_PORT"):
        try:
            cfg.port = int(os.environ["STRATA_PORT"])
        except ValueError:
            pass
    if os.environ.get("FISH_VOICE_ID") and cfg.active_voice_id == "default":
        cfg.active_voice_id = os.environ["FISH_VOICE_ID"]

    return cfg


def save_config(cfg: StrataConfig, data_dir: Path | None = None) -> Path:
    root = get_data_dir(data_dir)
    cfg_path = root / "config.json"
    cfg_path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    return cfg_path
