"""Model-agnostic LLM, Custom Endpoint & BYO-Subscription CLI Router with Multi-Key Failover."""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from typing import Any

import httpx

from strata.config import CustomProvider, StrataConfig, format_model_display_name
from strata.providers.keys import KeyPoolManager


class ProviderInfo:
    def __init__(
        self,
        id: str,
        label: str,
        kind: str,
        available: bool,
        detail: str = "",
        *,
        model_id: str = "",
        display_name: str = "",
        provider_name: str = "",
        custom_id: str = "",
        is_default: bool = True,
    ) -> None:
        self.id = id
        self.label = label
        self.kind = kind
        self.available = available
        self.detail = detail
        self.model_id = model_id
        self.display_name = display_name or label
        self.provider_name = provider_name
        self.custom_id = custom_id
        self.is_default = is_default

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "available": self.available,
            "detail": self.detail,
            "model_id": self.model_id,
            "display_name": self.display_name,
            "provider_name": self.provider_name,
            "custom_id": self.custom_id,
            "is_default": self.is_default,
        }


class ModelRouter:
    """Routes planning and chat completions across direct APIs, custom providers, Ollama, and BYO CLIs."""

    def __init__(self, config: StrataConfig, key_pool: KeyPoolManager | None = None) -> None:
        self.config = config
        self.key_pool = key_pool or KeyPoolManager(config)

    def detect_providers(self) -> list[dict[str, Any]]:
        """Reports which custom, API, local, and BYO-subscription CLI providers are currently ready."""
        providers: list[ProviderInfo] = []

        # Custom OpenAI-compatible & Anthropic-compatible endpoints first for quick selection
        for cp in self.config.custom_providers:
            if not cp.enabled:
                continue
            ready = (not cp.requires_api_key) or self.key_pool.has_any_key(cp.pool_key)
            fmt = "OpenAI-compat" if cp.api_format == "openai_compatible" else "Anthropic-compat"
            for model_opt in cp.effective_models():
                display = model_opt.display_name.strip() or model_opt.id
                providers.append(
                    ProviderInfo(
                        f"custom:{cp.id}:{model_opt.id}",
                        display,
                        "custom",
                        ready,
                        f"{cp.name} · {fmt} · {cp.base_url}",
                        model_id=model_opt.id,
                        display_name=display,
                        provider_name=cp.name,
                        custom_id=cp.id,
                        is_default=(model_opt.id == cp.default_model),
                    )
                )

        providers.extend(
            [
                ProviderInfo(
                    "cli:claude",
                    "Claude Code CLI (BYO Subscription)",
                    "cli_subscription",
                    bool(shutil.which("claude")),
                    "Uses your authenticated `claude` CLI plan with zero API billing",
                    model_id="claude",
                    display_name="Claude Code CLI",
                    provider_name="Claude CLI",
                ),
                ProviderInfo(
                    "cli:codex",
                    "OpenAI Codex CLI (BYO Subscription)",
                    "cli_subscription",
                    bool(shutil.which("codex")),
                    "Uses your authenticated `codex` CLI ChatGPT plan",
                    model_id="codex",
                    display_name="OpenAI Codex CLI",
                    provider_name="Codex CLI",
                ),
                ProviderInfo(
                    "cli:gemini",
                    "Gemini CLI (BYO Subscription)",
                    "cli_subscription",
                    bool(shutil.which("gemini")),
                    "Uses your authenticated `gemini` CLI / Google Ultra credits",
                    model_id="gemini",
                    display_name="Gemini CLI",
                    provider_name="Gemini CLI",
                ),
                ProviderInfo(
                    "gemini:gemini-4-carbon",
                    "Google Gemini API",
                    "api",
                    self.key_pool.has_any_key("gemini"),
                    "Direct Gemini API (multi-key failover supported)",
                    model_id="gemini-4-carbon",
                    display_name="Gemini 4 Carbon",
                    provider_name="Google Gemini",
                ),
                ProviderInfo(
                    "openai:gpt-5.2",
                    "OpenAI API",
                    "api",
                    self.key_pool.has_any_key("openai"),
                    "Direct OpenAI Chat Completions API (multi-key failover supported)",
                    model_id="gpt-5.2",
                    display_name="GPT-5.2",
                    provider_name="OpenAI",
                ),
                ProviderInfo(
                    "anthropic:claude-sonnet-4-5",
                    "Anthropic API",
                    "api",
                    self.key_pool.has_any_key("anthropic"),
                    "Direct Anthropic Messages API (multi-key failover supported)",
                    model_id="claude-sonnet-4-5",
                    display_name="Claude Sonnet 4.5",
                    provider_name="Anthropic",
                ),
                ProviderInfo(
                    "openrouter:auto",
                    "OpenRouter API",
                    "api",
                    self.key_pool.has_any_key("openrouter"),
                    "Multi-model routing via OpenRouter (multi-key failover supported)",
                    model_id="auto",
                    display_name="OpenRouter Auto",
                    provider_name="OpenRouter",
                ),
                ProviderInfo(
                    "ollama:llama3.2",
                    "Ollama / Local (incl. Uncensored)",
                    "local",
                    True,
                    f"Local endpoint {self.config.secrets.ollama_base_url}",
                    model_id="llama3.2",
                    display_name="Llama 3.2 (Local)",
                    provider_name="Ollama",
                ),
                ProviderInfo(
                    "local:heuristic",
                    "Strata Offline Core",
                    "local",
                    True,
                    "Zero-key deterministic local planner for offline operation & testing",
                    model_id="heuristic",
                    display_name="Strata Offline Core",
                    provider_name="Strata Local",
                ),
            ]
        )
        return [p.to_dict() for p in providers]

    async def complete(
        self,
        prompt: str,
        system: str = "You are Strata, a concise, capable desktop AI agent.",
        provider_spec: str | None = None,
        timeout: float = 30.0,
    ) -> str:
        spec = (provider_spec or self.config.active_provider or "local:heuristic").strip()
        if ":" in spec:
            vendor, model = spec.split(":", 1)
        else:
            vendor, model = spec, self.config.active_model

        vendor = vendor.lower()
        try:
            if vendor == "custom":
                return await self._call_custom_provider(model, prompt, system, timeout)
            if vendor == "cli":
                return await self._call_cli(model, prompt, system, timeout)
            if vendor == "gemini":
                return await self.key_pool.execute_with_failover(
                    "gemini",
                    lambda key: self._call_gemini(key, model or "gemini-4-carbon", prompt, system, timeout),
                )
            if vendor == "openai":
                return await self.key_pool.execute_with_failover(
                    "openai",
                    lambda key: self._call_openai_compat(
                        "https://api.openai.com/v1", key, model or "gpt-4o-mini", prompt, system, timeout
                    ),
                )
            if vendor == "openrouter":
                return await self.key_pool.execute_with_failover(
                    "openrouter",
                    lambda key: self._call_openai_compat(
                        "https://openrouter.ai/api/v1", key, model or "openai/gpt-4o-mini", prompt, system, timeout
                    ),
                )
            if vendor == "anthropic":
                return await self.key_pool.execute_with_failover(
                    "anthropic",
                    lambda key: self._call_anthropic_compat(
                        "https://api.anthropic.com/v1", key, model or "claude-sonnet-4-5", prompt, system, timeout
                    ),
                )
            if vendor == "ollama":
                return await self._call_ollama(model or "llama3.2", prompt, system, timeout)
        except Exception as exc:
            return f"[Strata {spec} fallback] {self._offline_reply(prompt)} (provider note: {exc})"

        return self._offline_reply(prompt)

    async def _call_custom_provider(
        self,
        remainder: str,
        prompt: str,
        system: str,
        timeout: float,
    ) -> str:
        if ":" in remainder:
            cp_id, chosen_model = remainder.split(":", 1)
        else:
            cp_id, chosen_model = remainder, ""

        cp = self.config.get_custom_provider(cp_id)
        if cp is None:
            raise RuntimeError(f"Custom provider '{cp_id}' not found.")
        if not cp.enabled:
            raise RuntimeError(f"Custom provider '{cp.name}' is disabled.")

        chosen = chosen_model.strip() or cp.default_model
        if not chosen:
            effective = cp.effective_models()
            chosen = effective[0].id if effective else ""
        if not chosen:
            raise RuntimeError(f"Custom provider '{cp.name}' has no model configured.")

        return await self._invoke_custom(cp, chosen, prompt, system, timeout)

    async def _invoke_custom(
        self,
        cp: CustomProvider,
        model: str,
        prompt: str,
        system: str,
        timeout: float,
    ) -> str:
        async def _call(api_key: str) -> str:
            if cp.api_format == "anthropic_compatible":
                return await self._call_anthropic_compat(
                    cp.base_url,
                    api_key,
                    model,
                    prompt,
                    system,
                    timeout,
                    extra_headers=cp.extra_headers,
                )
            return await self._call_openai_compat(
                cp.base_url,
                api_key,
                model,
                prompt,
                system,
                timeout,
                extra_headers=cp.extra_headers,
            )

        if cp.requires_api_key or self.key_pool.has_any_key(cp.pool_key):
            return await self.key_pool.execute_with_failover(cp.pool_key, _call)
        return await _call("")

    async def test_custom_provider(self, provider_id: str, timeout: float = 12.0) -> dict[str, Any]:
        cp = self.config.get_custom_provider(provider_id)
        if cp is None:
            raise ValueError(f"Custom provider '{provider_id}' not found.")
        t0 = time.perf_counter()
        try:
            reply = await self._invoke_custom(
                cp,
                cp.default_model,
                "Reply with OK.",
                "You are a connectivity check. Reply concisely with OK.",
                timeout,
            )
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {"ok": True, "latency_ms": ms, "reply": reply[:160], "error": ""}
        except Exception as exc:
            ms = int(round((time.perf_counter() - t0) * 1000))
            return {"ok": False, "latency_ms": ms, "reply": "", "error": str(exc)[:240]}

    async def fetch_custom_models(
        self,
        base_url: str,
        api_format: str = "openai_compatible",
        api_keys: str | list[str] = "",
        provider_id: str | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Fetches available models from an OpenAI-compatible or Anthropic-compatible endpoint."""
        clean_base = base_url.strip().rstrip("/")
        if not clean_base or not re.match(r"^https?://", clean_base, re.IGNORECASE):
            return {
                "ok": False,
                "models": [],
                "error": "Base URL must start with http:// or https://",
            }

        if api_format == "anthropic_compatible":
            if clean_base.endswith("/messages"):
                url = f"{clean_base[:-len('/messages')]}/models"
            elif clean_base.endswith("/models"):
                url = clean_base
            elif clean_base.endswith("/v1"):
                url = f"{clean_base}/models"
            else:
                url = f"{clean_base}/v1/models"
        else:
            if clean_base.endswith("/chat/completions"):
                url = f"{clean_base[:-len('/chat/completions')]}/models"
            elif clean_base.endswith("/models"):
                url = clean_base
            else:
                url = f"{clean_base}/models"

        merged_headers: dict[str, str] = {}
        candidate_keys: list[str] = []
        if isinstance(api_keys, list):
            candidate_keys = [str(k).strip() for k in api_keys if str(k).strip()]
        elif isinstance(api_keys, str) and api_keys.strip():
            candidate_keys = [k.strip() for k in re.split(r"[\r\n,]+", api_keys) if k.strip()]

        if provider_id:
            cp = self.config.get_custom_provider(provider_id)
            if cp is not None:
                merged_headers.update(cp.extra_headers)
                if not candidate_keys:
                    candidate_keys = [k for k, _ in self.key_pool.get_candidates(cp.pool_key)]

        if extra_headers:
            merged_headers.update(extra_headers)

        keys_to_try = candidate_keys or [""]
        last_error = ""

        async with httpx.AsyncClient(timeout=timeout) as client:
            for idx, api_key in enumerate(keys_to_try):
                headers: dict[str, str] = {"Accept": "application/json"}
                if api_format == "anthropic_compatible":
                    headers["anthropic-version"] = "2023-06-01"
                    if api_key:
                        headers["x-api-key"] = api_key
                else:
                    if api_key:
                        headers["Authorization"] = f"Bearer {api_key}"
                headers.update(merged_headers)

                try:
                    resp = await client.get(url, headers=headers)
                except httpx.TimeoutException:
                    return {
                        "ok": False,
                        "models": [],
                        "error": f"Request to {url} timed out after {int(timeout)}s.",
                    }
                except httpx.HTTPError as exc:
                    return {
                        "ok": False,
                        "models": [],
                        "error": f"Could not connect to {url}: {str(exc)[:180]}",
                    }

                if resp.status_code in (401, 403, 429) and idx + 1 < len(keys_to_try):
                    last_error = f"HTTP {resp.status_code}"
                    continue

                if resp.status_code >= 400:
                    detail = ""
                    try:
                        err_json = resp.json()
                        if isinstance(err_json, dict):
                            err_obj = err_json.get("error")
                            if isinstance(err_obj, dict):
                                detail = str(err_obj.get("message") or "")
                            elif isinstance(err_obj, str):
                                detail = err_obj
                            elif err_json.get("detail"):
                                detail = str(err_json.get("detail"))
                    except Exception:
                        detail = resp.text[:160].strip()
                    suffix = f": {detail[:180]}" if detail else ""
                    return {
                        "ok": False,
                        "models": [],
                        "error": f"Endpoint returned HTTP {resp.status_code}{suffix}",
                    }

                try:
                    payload = resp.json()
                except Exception:
                    return {
                        "ok": False,
                        "models": [],
                        "error": "Endpoint returned a non-JSON response for /models.",
                    }

                raw_items: list[Any] = []
                if isinstance(payload, dict):
                    if isinstance(payload.get("data"), list):
                        raw_items = payload["data"]
                    elif isinstance(payload.get("models"), list):
                        raw_items = payload["models"]
                elif isinstance(payload, list):
                    raw_items = payload

                models: list[dict[str, str]] = []
                seen_ids: set[str] = set()
                for item in raw_items:
                    if isinstance(item, str):
                        mid = item.strip()
                        upstream_name = ""
                    elif isinstance(item, dict):
                        mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
                        upstream_name = str(
                            item.get("display_name") or item.get("displayName") or ""
                        ).strip()
                        if not upstream_name:
                            raw_name = str(item.get("name") or "").strip()
                            if raw_name and raw_name != mid:
                                upstream_name = raw_name
                    else:
                        continue

                    if not mid or mid in seen_ids:
                        continue
                    seen_ids.add(mid)
                    models.append(
                        {
                            "id": mid,
                            "display_name": upstream_name or format_model_display_name(mid),
                        }
                    )

                return {"ok": True, "models": models}

        return {
            "ok": False,
            "models": [],
            "error": last_error or "Failed to fetch models from endpoint.",
        }

    async def _call_cli(self, cli_name: str, prompt: str, system: str, timeout: float) -> str:
        binary = shutil.which(cli_name)
        if not binary:
            raise RuntimeError(f"CLI '{cli_name}' is not installed on PATH")

        full_prompt = f"{system}\n\nUser: {prompt}"
        if cli_name == "claude":
            args = [binary, "-p", full_prompt]
        elif cli_name == "codex":
            args = [binary, "exec", full_prompt]
        elif cli_name == "gemini":
            args = [binary, "-p", full_prompt]
        else:
            args = [binary, full_prompt]

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"CLI '{cli_name}' timed out after {timeout}s")

        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"CLI '{cli_name}' exited with {proc.returncode}: {err[:200]}")
        return stdout.decode("utf-8", errors="replace").strip()

    async def _call_gemini(self, api_key: str, model: str, prompt: str, system: str, timeout: float) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, params={"key": api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates") or []
        parts = (candidates[0].get("content", {}).get("parts") or []) if candidates else []
        return "".join(p.get("text", "") for p in parts).strip()

    async def _call_openai_compat(
        self,
        base_url: str,
        api_key: str,
        model: str,
        prompt: str,
        system: str,
        timeout: float,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        clean_base = base_url.rstrip("/")
        url = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"
        if extra_headers:
            headers.update(extra_headers)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url,
                headers=headers,
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"].strip()

    async def _call_anthropic_compat(
        self,
        base_url: str,
        api_key: str,
        model: str,
        prompt: str,
        system: str,
        timeout: float,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        clean_base = base_url.rstrip("/")
        if clean_base.endswith("/messages"):
            url = clean_base
        elif clean_base.endswith("/v1"):
            url = f"{clean_base}/messages"
        else:
            url = f"{clean_base}/v1/messages"
        headers: dict[str, str] = {
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        if api_key.strip():
            headers["x-api-key"] = api_key.strip()
        if extra_headers:
            headers.update(extra_headers)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url,
                headers=headers,
                json={
                    "model": model,
                    "max_tokens": 1024,
                    "system": system,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()

    async def _call_ollama(self, model: str, prompt: str, system: str, timeout: float) -> str:
        base_url = (self.config.secrets.ollama_base_url or "http://127.0.0.1:11434").rstrip("/")
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url}/api/chat",
                json={
                    "model": model,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return data.get("message", {}).get("content", "").strip()

    @staticmethod
    def _offline_reply(prompt: str) -> str:
        clean = prompt.strip()
        return (
            f"Processed locally via Strata Offline Core: \"{clean}\". "
            "Connect a custom endpoint, local Ollama model, BYO CLI, or API keys in Providers for generative reasoning."
        )
