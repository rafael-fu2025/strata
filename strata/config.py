"""Persistent configuration and runtime settings for Strata."""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


DEFAULT_PRIVACY_EXCLUDED_WINDOWS = [
    "InPrivate",
    "Incognito",
    "Private Browsing",
    "1Password",
    "Bitwarden",
    "KeePass",
    "Keychain Access",
]

KEY_POOL_PROVIDERS = ("gemini", "fish", "firecrawl", "openai", "anthropic", "openrouter")


def slugify_provider_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    return slug or f"provider-{uuid4().hex[:6]}"


_MODEL_BRAND_TOKENS: dict[str, str] = {
    "gpt": "GPT",
    "openai": "OpenAI",
    "deepseek": "DeepSeek",
    "minimax": "MiniMax",
    "qwen": "Qwen",
    "claude": "Claude",
    "gemini": "Gemini",
    "llama": "Llama",
    "mistral": "Mistral",
    "mixtral": "Mixtral",
    "gemma": "Gemma",
    "phi": "Phi",
    "yi": "Yi",
    "glm": "GLM",
    "kimi": "Kimi",
    "llm": "LLM",
    "ai": "AI",
    "vl": "VL",
    "tts": "TTS",
    "ocr": "OCR",
    "hd": "HD",
    "xl": "XL",
    "xxl": "XXL",
    "fp8": "FP8",
    "fp16": "FP16",
    "gguf": "GGUF",
    "r1": "R1",
    "v2": "V2",
    "v3": "V3",
    "v4": "V4",
    "m1": "M1",
    "m2": "M2",
    "4o": "4o",
    "o1": "o1",
    "o3": "o3",
    "o4": "o4",
}


def format_model_display_name(model_id: str) -> str:
    """Generates a clean human-readable display name from a raw model ID."""
    raw = model_id.strip()
    if not raw:
        return ""
    # Strip vendor namespace prefix like "meta-llama/" or "openai/"
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1].strip() or raw
    # Strip trailing 8-digit release date suffix like "-20241022"
    stripped = re.sub(r"[-_]20\d{6}$", "", raw)
    if stripped:
        raw = stripped

    tokens = [t for t in re.split(r"[-_\s]+", raw) if t]
    if not tokens:
        return model_id.strip()

    formatted: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in _MODEL_BRAND_TOKENS:
            formatted.append(_MODEL_BRAND_TOKENS[low])
        elif re.fullmatch(r"\d+(?:\.\d+)?[bmk]", low):
            formatted.append(tok[:-1] + tok[-1].upper())
        elif m := re.fullmatch(r"qwen(\d+(?:\.\d+)?)", low):
            formatted.append(f"Qwen {m.group(1)}")
        elif re.fullmatch(r"[vr]\d+(?:\.\d+)?", low):
            formatted.append(tok.upper())
        elif re.fullmatch(r"\d+(?:\.\d+)*", tok):
            formatted.append(tok)
        elif any(c.isupper() for c in tok[1:]):
            # Preserve intentional CamelCase like MiniMax or DeepSeek
            formatted.append(tok)
        else:
            formatted.append(tok.capitalize())

    # Join "GPT" + version token with hyphen ("GPT-4o Mini", "GPT-5.2")
    merged: list[str] = []
    i = 0
    while i < len(formatted):
        if (
            formatted[i] == "GPT"
            and i + 1 < len(formatted)
            and re.match(r"^\d", formatted[i + 1])
        ):
            merged.append(f"GPT-{formatted[i + 1]}")
            i += 2
        else:
            merged.append(formatted[i])
            i += 1
    return " ".join(merged)


class CustomModelOption(BaseModel):
    id: str
    display_name: str = ""

    @field_validator("id", "display_name")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class CustomProvider(BaseModel):
    id: str
    name: str
    base_url: str
    api_format: Literal["openai_compatible", "anthropic_compatible"] = "openai_compatible"
    default_model: str = ""
    models: list[CustomModelOption] = Field(default_factory=list)
    requires_api_key: bool = True
    extra_headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True

    @model_validator(mode="after")
    def _normalize_models(self) -> "CustomProvider":
        deduped: list[CustomModelOption] = []
        seen: dict[str, int] = {}
        for item in self.models:
            mid = item.id.strip()
            if not mid:
                continue
            dname = item.display_name.strip()
            if mid in seen:
                if dname and not deduped[seen[mid]].display_name:
                    deduped[seen[mid]].display_name = dname
                continue
            seen[mid] = len(deduped)
            deduped.append(CustomModelOption(id=mid, display_name=dname))

        default_clean = self.default_model.strip()
        if not deduped and default_clean:
            deduped = [CustomModelOption(id=default_clean, display_name="")]
        elif deduped:
            if not default_clean or default_clean not in seen:
                default_clean = deduped[0].id

        self.models = deduped
        self.default_model = default_clean
        return self

    def effective_models(self) -> list[CustomModelOption]:
        if self.models:
            return list(self.models)
        if self.default_model.strip():
            return [CustomModelOption(id=self.default_model.strip())]
        return []

    def get_model_option(self, model_id: str) -> CustomModelOption | None:
        target = model_id.strip()
        for m in self.effective_models():
            if m.id == target:
                return m
        return None

    @property
    def pool_key(self) -> str:
        return f"custom:{self.id}"

    @property
    def provider_spec(self) -> str:
        return f"custom:{self.id}:{self.default_model}"


class ApiKeyEntry(BaseModel):
    id: str = Field(default_factory=lambda: f"key_{uuid4().hex[:8]}")
    label: str = "Primary"
    key: str
    enabled: bool = True
    cooldown_until: float = 0.0
    success_count: int = 0
    failure_count: int = 0
    last_error: str = ""

    def masked(self, now: float | None = None) -> dict:
        import time

        ts = now if now is not None else time.time()
        raw = self.key.strip()
        preview = f"{raw[:4]}…{raw[-4:]}" if len(raw) > 10 else ("••••" if raw else "")
        cooldown_rem = max(0, int(round(self.cooldown_until - ts)))
        status = "disabled" if not self.enabled else ("cooldown" if cooldown_rem > 0 else "active")
        return {
            "id": self.id,
            "label": self.label,
            "preview": preview,
            "enabled": self.enabled,
            "status": status,
            "cooldown_remaining_s": cooldown_rem,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "last_error": self.last_error,
        }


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
    # Primary reasoning/planning model ("provider:model", "custom:<id>:<model>", or CLI subscription)
    active_provider: str = "local:heuristic"
    active_model: str = "auto"

    # Fast decision layer
    decision_backend: Literal["gemini-decision-2", "openai-decision", "local"] = "gemini-decision-2"
    decision_risk_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    decision_injection_threshold: float = Field(default=0.50, ge=0.0, le=1.0)

    @field_validator("decision_risk_threshold", "decision_injection_threshold")
    @classmethod
    def _validate_finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Decision threshold must be a finite number between 0.0 and 1.0")
        return value

    # Execution safety & privacy
    mode: Literal["safety", "yolo"] = "safety"
    tutor_mode: bool = False
    proactive_screen_watch: bool = True
    cursor_speed: Literal["slow", "normal", "fast"] = "normal"
    pause_on_user_input: bool = True
    double_escape_hard_stop: bool = True
    privacy_excluded_windows: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PRIVACY_EXCLUDED_WINDOWS)
    )
    allow_uncensored_local: bool = True

    # Real-time voice
    voice_provider: Literal["fish-live-3", "fish-realtime", "gemini-live", "browser"] = "fish-live-3"
    gemini_live_model: str = "gemini-4-live"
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

    # Custom OpenAI-compatible & Anthropic-compatible providers
    custom_providers: list[CustomProvider] = Field(default_factory=list)

    # Multi-key rotation & failover
    key_rotation_strategy: Literal["round_robin", "priority_failover"] = "round_robin"
    key_pools: dict[str, list[ApiKeyEntry]] = Field(
        default_factory=lambda: {p: [] for p in KEY_POOL_PROVIDERS}
    )

    # Server
    host: str = "127.0.0.1"
    port: int = 7742

    # Legacy single-key secrets (also hydrated from env)
    secrets: ProviderSecrets = Field(default_factory=ProviderSecrets)

    def get_custom_provider(self, provider_id: str) -> CustomProvider | None:
        clean = provider_id.strip().lower()
        if clean.startswith("custom:"):
            clean = clean.split(":", 1)[1]
        for cp in self.custom_providers:
            if cp.id.lower() == clean:
                return cp
        return None

    def all_key_pool_providers(self) -> list[str]:
        return list(KEY_POOL_PROVIDERS) + [cp.pool_key for cp in self.custom_providers]

    def resolve_secret(self, field_name: str, env_var: str) -> str:
        # Check multi-key pool first
        provider = field_name.replace("_api_key", "")
        pool = self.key_pools.get(provider) or []
        for entry in pool:
            if entry.enabled and entry.key.strip():
                return entry.key.strip()

        val = getattr(self.secrets, field_name, "") or ""
        if val.strip():
            return val.strip()

        # Check plural env var (e.g., GEMINI_API_KEYS="k1,k2") then singular
        plural = os.environ.get(f"{env_var}S", "").strip()
        if plural:
            first = [k.strip() for k in plural.split(",") if k.strip()]
            if first:
                return first[0]
        return os.environ.get(env_var, "").strip()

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
                f"{resolved[:4]}…{resolved[-4:]}" if len(resolved) > 10 else ("configured" if resolved else "")
            )
            masked_secrets[f"{key}_set"] = bool(resolved)
        masked_secrets["ollama_base_url"] = (
            self.secrets.ollama_base_url or os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        )
        data["secrets"] = masked_secrets
        data["key_pools"] = {
            prov: [entry.masked() for entry in self.key_pools.get(prov, [])]
            for prov in self.all_key_pool_providers()
        }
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
    bak_path = root / "config.json.bak"
    cfg: StrataConfig | None = None
    for candidate in (cfg_path, bak_path):
        if candidate.exists():
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                cfg = StrataConfig.model_validate(raw)
                break
            except Exception:
                continue
    if cfg is None:
        cfg = StrataConfig()

    # Ensure all known and custom providers exist in key_pools
    for prov in cfg.all_key_pool_providers():
        cfg.key_pools.setdefault(prov, [])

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
    bak_path = root / "config.json.bak"
    tmp_path = root / "config.json.tmp"
    payload = cfg.model_dump_json(indent=2)
    if cfg_path.exists():
        try:
            existing = cfg_path.read_text(encoding="utf-8")
            if existing.strip():
                bak_path.write_text(existing, encoding="utf-8")
        except Exception:
            pass
    tmp_path.write_text(payload, encoding="utf-8")
    tmp_path.replace(cfg_path)
    return cfg_path
