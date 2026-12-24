"""Model-agnostic LLM & BYO-Subscription CLI Router for Strata.

Supports:
- Direct HTTP APIs (thin httpx clients, zero heavy vendor SDKs):
  - openai:<model>
  - anthropic:<model>
  - gemini:<model>
  - openrouter:<model>
  - ollama:<model> (including uncensored local models)
- BYO Subscriptions via installed CLIs (T3 Code / Orca IDE / Freefall pattern):
  - cli:claude  (Claude Code CLI)
  - cli:codex   (OpenAI Codex CLI)
  - cli:gemini  (Gemini CLI)
- Offline local heuristic fallback:
  - local:heuristic
"""

from __future__ import annotations

import asyncio
import shutil
from typing import Any

import httpx

from strata.config import StrataConfig


class ProviderInfo:
    def __init__(self, id: str, label: str, kind: str, available: bool, detail: str = "") -> None:
        self.id = id
        self.label = label
        self.kind = kind
        self.available = available
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "available": self.available,
            "detail": self.detail,
        }


class ModelRouter:
    """Routes planning and chat completions across direct APIs, local Ollama, and BYO CLI subscriptions."""

    def __init__(self, config: StrataConfig) -> None:
        self.config = config

    def detect_providers(self) -> list[dict[str, Any]]:
        """Reports which API, local, and BYO-subscription CLI providers are currently ready."""
        providers = [
            ProviderInfo(
                "cli:claude",
                "Claude Code CLI (BYO Subscription)",
                "cli_subscription",
                bool(shutil.which("claude")),
                "Uses your authenticated `claude` CLI plan with zero API billing",
            ),
            ProviderInfo(
                "cli:codex",
                "OpenAI Codex CLI (BYO Subscription)",
                "cli_subscription",
                bool(shutil.which("codex")),
                "Uses your authenticated `codex` CLI ChatGPT plan",
            ),
            ProviderInfo(
                "cli:gemini",
                "Gemini CLI (BYO Subscription)",
                "cli_subscription",
                bool(shutil.which("gemini")),
                "Uses your authenticated `gemini` CLI / Google Ultra credits",
            ),
            ProviderInfo(
                "gemini:gemini-4-carbon",
                "Google Gemini API",
                "api",
                bool(self.config.resolve_secret("gemini_api_key", "GEMINI_API_KEY")),
                "Direct Gemini API (gemini-4-carbon / gemini-4-neon)",
            ),
            ProviderInfo(
                "openai:gpt-5.2",
                "OpenAI API",
                "api",
                bool(self.config.resolve_secret("openai_api_key", "OPENAI_API_KEY")),
                "Direct OpenAI Chat Completions API",
            ),
            ProviderInfo(
                "anthropic:claude-sonnet-4-5",
                "Anthropic API",
                "api",
                bool(self.config.resolve_secret("anthropic_api_key", "ANTHROPIC_API_KEY")),
                "Direct Anthropic Messages API",
            ),
            ProviderInfo(
                "openrouter:auto",
                "OpenRouter API",
                "api",
                bool(self.config.resolve_secret("openrouter_api_key", "OPENROUTER_API_KEY")),
                "Multi-model routing via OpenRouter",
            ),
            ProviderInfo(
                "ollama:llama3.2",
                "Ollama / Local (incl. Uncensored)",
                "local",
                True,
                f"Local endpoint {self.config.secrets.ollama_base_url}",
            ),
            ProviderInfo(
                "local:heuristic",
                "Strata Offline Core",
                "local",
                True,
                "Zero-key deterministic local planner for offline operation & testing",
            ),
        ]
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
            if vendor == "cli":
                return await self._call_cli(model, prompt, system, timeout)
            if vendor == "gemini":
                return await self._call_gemini(model or "gemini-4-carbon", prompt, system, timeout)
            if vendor == "openai":
                return await self._call_openai_compat(
                    base_url="https://api.openai.com/v1",
                    api_key=self.config.resolve_secret("openai_api_key", "OPENAI_API_KEY"),
                    model=model or "gpt-4o-mini",
                    prompt=prompt,
                    system=system,
                    timeout=timeout,
                )
            if vendor == "openrouter":
                return await self._call_openai_compat(
                    base_url="https://openrouter.ai/api/v1",
                    api_key=self.config.resolve_secret("openrouter_api_key", "OPENROUTER_API_KEY"),
                    model=model or "openai/gpt-4o-mini",
                    prompt=prompt,
                    system=system,
                    timeout=timeout,
                )
            if vendor == "anthropic":
                return await self._call_anthropic(model or "claude-sonnet-4-5", prompt, system, timeout)
            if vendor == "ollama":
                return await self._call_ollama(model or "llama3.2", prompt, system, timeout)
        except Exception as exc:
            return f"[Strata {spec} fallback] {self._offline_reply(prompt)} (provider note: {exc})"

        return self._offline_reply(prompt)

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

    async def _call_gemini(self, model: str, prompt: str, system: str, timeout: float) -> str:
        api_key = self.config.resolve_secret("gemini_api_key", "GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not configured")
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
    ) -> str:
        if not api_key:
            raise RuntimeError("API key not configured")
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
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

    async def _call_anthropic(self, model: str, prompt: str, system: str, timeout: float) -> str:
        api_key = self.config.resolve_secret("anthropic_api_key", "ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not configured")
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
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
            "Connect a BYO CLI subscription (claude/codex/gemini), local Ollama model, or API key in Providers for generative reasoning."
        )
