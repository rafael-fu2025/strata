"""Multi-key pool rotation, automatic cooldown, and failover execution for Strata providers."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

import httpx

from strata.config import ApiKeyEntry, KEY_POOL_PROVIDERS, StrataConfig, save_config


T = TypeVar("T")

_PROVIDER_ENV_MAP: dict[str, tuple[str, str]] = {
    "gemini": ("gemini_api_key", "GEMINI_API_KEY"),
    "openai": ("openai_api_key", "OPENAI_API_KEY"),
    "anthropic": ("anthropic_api_key", "ANTHROPIC_API_KEY"),
    "openrouter": ("openrouter_api_key", "OPENROUTER_API_KEY"),
    "fish": ("fish_api_key", "FISH_API_KEY"),
    "firecrawl": ("firecrawl_api_key", "FIRECRAWL_API_KEY"),
}


class KeyPoolManager:
    """Manages multiple API keys per provider (built-in or custom) with failover and cooldown."""

    def __init__(self, config: StrataConfig, data_dir: Path | None = None) -> None:
        self.config = config
        self.data_dir = data_dir
        self._rr_cursors: dict[str, int] = {}

    def normalize_provider(self, provider: str) -> str:
        low = provider.strip().lower()
        if low in KEY_POOL_PROVIDERS:
            return low
        cp = self.config.get_custom_provider(low)
        if cp is not None:
            return cp.pool_key
        known = ", ".join(self.config.all_key_pool_providers())
        raise ValueError(f"Unsupported key pool provider '{provider}'. Choose from: {known}")

    def list_pools(self) -> dict[str, list[dict[str, Any]]]:
        now = time.time()
        return {
            prov: [entry.masked(now=now) for entry in self.config.key_pools.get(prov, [])]
            for prov in self.config.all_key_pool_providers()
        }

    def add_keys(self, provider: str, raw_keys: str, label: str = "") -> list[ApiKeyEntry]:
        """Adds one or more keys (separated by newlines or commas) to a provider's pool."""
        prov = self.normalize_provider(provider)
        tokens = [k.strip() for k in re.split(r"[\r\n,]+", raw_keys) if k.strip()]
        if not tokens:
            raise ValueError("No non-empty API keys provided.")

        pool = self.config.key_pools.setdefault(prov, [])
        existing_values = {e.key.strip() for e in pool}
        added: list[ApiKeyEntry] = []

        for idx, tok in enumerate(tokens, start=1):
            if tok in existing_values:
                continue
            entry_label = (
                f"{label} #{idx}" if label and len(tokens) > 1 else (label or f"Key {len(pool) + 1}")
            )
            entry = ApiKeyEntry(label=entry_label, key=tok, enabled=True)
            pool.append(entry)
            existing_values.add(tok)
            added.append(entry)

        save_config(self.config, self.data_dir)
        return added

    def update_key(
        self,
        provider: str,
        key_id: str,
        *,
        enabled: bool | None = None,
        label: str | None = None,
        reset_cooldown: bool = False,
    ) -> ApiKeyEntry | None:
        prov = self.normalize_provider(provider)
        for entry in self.config.key_pools.get(prov, []):
            if entry.id == key_id:
                if enabled is not None:
                    entry.enabled = enabled
                if label is not None and label.strip():
                    entry.label = label.strip()
                if reset_cooldown:
                    entry.cooldown_until = 0.0
                    entry.last_error = ""
                save_config(self.config, self.data_dir)
                return entry
        return None

    def remove_key(self, provider: str, key_id: str) -> bool:
        prov = self.normalize_provider(provider)
        pool = self.config.key_pools.get(prov, [])
        before = len(pool)
        self.config.key_pools[prov] = [e for e in pool if e.id != key_id]
        changed = len(self.config.key_pools[prov]) < before
        if changed:
            save_config(self.config, self.data_dir)
        return changed

    def get_candidates(self, provider: str, now: float | None = None) -> list[tuple[str, ApiKeyEntry | None]]:
        """Returns ordered (api_key, entry_or_None) candidates for failover execution.

        Respects `round_robin` vs `priority_failover`, skips disabled or cooling-down keys,
        and falls back to legacy single-key secrets or env vars (`<PROVIDER>_API_KEYS` / `<PROVIDER>_API_KEY`).
        """
        prov = self.normalize_provider(provider)
        ts = now if now is not None else time.time()
        pool = self.config.key_pools.get(prov, [])

        healthy = [e for e in pool if e.enabled and e.key.strip() and e.cooldown_until <= ts]
        if healthy:
            if self.config.key_rotation_strategy == "round_robin" and len(healthy) > 1:
                cursor = self._rr_cursors.get(prov, 0) % len(healthy)
                self._rr_cursors[prov] = (cursor + 1) % len(healthy)
                ordered = healthy[cursor:] + healthy[:cursor]
            else:
                ordered = list(healthy)
            return [(e.key.strip(), e) for e in ordered]

        # Fallback: plural env var, legacy single secret, or singular env var
        out: list[tuple[str, ApiKeyEntry | None]] = []
        seen: set[str] = set()

        if prov in _PROVIDER_ENV_MAP:
            field_name, env_var = _PROVIDER_ENV_MAP[prov]
            plural_env = os.environ.get(f"{env_var}S", "").strip()
            for tok in [k.strip() for k in plural_env.split(",") if k.strip()]:
                if tok not in seen:
                    out.append((tok, None))
                    seen.add(tok)

            legacy = (getattr(self.config.secrets, field_name, "") or "").strip()
            if legacy and legacy not in seen:
                out.append((legacy, None))
                seen.add(legacy)

            singular_env = os.environ.get(env_var, "").strip()
            if singular_env and singular_env not in seen:
                out.append((singular_env, None))
                seen.add(singular_env)
        elif prov.startswith("custom:"):
            slug_env = re.sub(r"[^A-Z0-9]+", "_", prov.split(":", 1)[1].upper()).strip("_")
            for env_name in (
                f"CUSTOM_{slug_env}_API_KEYS",
                f"{slug_env}_API_KEYS",
                f"CUSTOM_{slug_env}_API_KEY",
                f"{slug_env}_API_KEY",
            ):
                val = os.environ.get(env_name, "").strip()
                if not val:
                    continue
                for tok in [k.strip() for k in val.split(",") if k.strip()]:
                    if tok not in seen:
                        out.append((tok, None))
                        seen.add(tok)

        return out

    def has_any_key(self, provider: str) -> bool:
        return len(self.get_candidates(provider)) > 0

    def report_success(self, entry: ApiKeyEntry | None) -> None:
        if entry is None:
            return
        entry.success_count += 1
        entry.last_error = ""
        entry.cooldown_until = 0.0
        save_config(self.config, self.data_dir)

    def report_failure(self, entry: ApiKeyEntry | None, status_code: int | None, error_msg: str) -> None:
        if entry is None:
            return
        entry.failure_count += 1
        entry.last_error = error_msg[:180]
        now = time.time()
        if status_code == 429:
            entry.cooldown_until = now + 60.0
        elif status_code in (401, 403):
            entry.cooldown_until = now + 300.0
        elif status_code in (500, 502, 503, 504):
            entry.cooldown_until = now + 15.0
        save_config(self.config, self.data_dir)

    async def execute_with_failover(
        self,
        provider: str,
        fn: Callable[[str], Awaitable[T]],
    ) -> T:
        """Executes an async provider call, automatically failing over across keys on 429/401/403/5xx."""
        candidates = self.get_candidates(provider)
        if not candidates:
            raise RuntimeError(f"No API keys configured for '{provider}'. Add one or more keys in Providers.")

        last_exc: Exception | None = None
        for api_key, entry in candidates:
            try:
                result = await fn(api_key)
                self.report_success(entry)
                return result
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                self.report_failure(entry, code, f"HTTP {code}")
                last_exc = exc
                if code in (401, 403, 429, 500, 502, 503, 504):
                    continue
                raise
            except Exception as exc:
                self.report_failure(entry, None, str(exc))
                last_exc = exc
                continue

        assert last_exc is not None
        raise last_exc
