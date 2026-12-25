"""Real-time full-duplex voice layer: Fish Audio Live 3, Fish Realtime, Gemini Live & Cloned Voices.

Endpoints (Dec 2026 specs):
- Fish Audio Live 3 (full-duplex): wss://api.fish.audio/v1/duplex/converse  (~186ms latency)
- Fish Realtime (speech-to-speech): wss://api.fish.audio/v1/realtime       (model: realtime-1-mini)
- Gemini Live (BidiGenerateContent): wss://generativelanguage.googleapis.com/ws/... (default: gemini-4-live)

Includes mid-sentence correction resolution (e.g. "upload the video tomorrow — actually wait,
change that to Friday at noon") and instant live voice switching to cloned Fish Audio voice IDs.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from strata.config import StrataConfig, VoiceProfile, save_config
from strata.providers.keys import KeyPoolManager


CORRECTION_PATTERN = re.compile(
    r"(?P<before>.+?)\s*(?:,?\s*(?:actually\s+wait|wait\s+no|no\s+wait|scratch\s+that|never\s+mind|change\s+that\s+to|make\s+that))\s*,?\s*(?P<after>.+)$",
    re.IGNORECASE,
)


def resolve_mid_sentence_correction(transcript: str) -> tuple[str, bool]:
    """Resolves barge-in / mid-sentence self-corrections in live voice transcripts."""
    match = CORRECTION_PATTERN.search(transcript.strip())
    if not match:
        return transcript.strip(), False

    before = match.group("before").strip(" ,.-")
    after = match.group("after").strip(" ,.-")
    after = re.sub(r"^(?:change\s+(?:it|that)\s+to|make\s+(?:it|that))\s+", "", after, flags=re.I).strip()

    time_tail = re.compile(
        r"\b(today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next\s+\w+|at\s+\d+(?::\d+)?\s*(?:am|pm)?)\b.*$",
        re.IGNORECASE,
    )
    if time_tail.search(before):
        merged = time_tail.sub(after, before).strip()
        return merged, True

    if re.search(r"\bnever\s*mind\b|\bscratch\s+that\b", transcript, re.I):
        return after, True

    return f"{before} — {after}", True


class VoiceEngine:
    """Manages full-duplex voice provider configuration, WebSocket specs, and cloned voice profiles."""

    FISH_DUPLEX_WS = "wss://api.fish.audio/v1/duplex/converse"
    FISH_REALTIME_WS = "wss://api.fish.audio/v1/realtime"
    GEMINI_LIVE_WS = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    )
    GEMINI_LIVE_PRESETS = ("Aoede", "Puck", "Charon", "Kore", "Fenrir", "Zephyr")
    GEMINI_LIVE_MODELS = (
        "gemini-4-live",
        "gemini-transcribe-live-1",
        "gemini-4-live-translate",
        "gemini-3.8-live",
        "gemini-3.8-live-extended-thinking",
        "gemini-3.5-transcribe-live",
        "gemini-3.5-live-translate-preview",
        "gemini-3.1-flash-live-preview",
        "gemini-2.5-flash-native-audio-preview-12-2025",
    )

    def __init__(
        self,
        config: StrataConfig,
        data_dir: Path | None = None,
        key_pool: KeyPoolManager | None = None,
    ) -> None:
        self.config = config
        self.data_dir = data_dir
        self.key_pool = key_pool or KeyPoolManager(config, data_dir)
        self.speaking: bool = False
        self.interrupted_count: int = 0

    def get_session_descriptor(self) -> dict[str, Any]:
        """Returns the live WebSocket connection descriptor for the active voice provider."""
        provider = self.config.voice_provider
        active_profile = self.get_active_profile()
        active_id = (self.config.active_voice_id or "").strip()

        if provider in ("fish-live-3", "fish-realtime"):
            has_key = self.key_pool.has_any_key("fish")
            if active_profile is not None:
                voice_id = active_profile.voice_id or active_profile.id
                voice_name = active_profile.name
            else:
                non_fish_match = any(
                    vp.provider not in ("fish-live-3", "fish-realtime")
                    and (vp.id == active_id or vp.voice_id == active_id)
                    for vp in self.config.voice_profiles
                )
                is_gemini_preset = active_id in self.GEMINI_LIVE_PRESETS
                fish_fallback = next(
                    (vp for vp in self.config.voice_profiles if vp.provider in ("fish-live-3", "fish-realtime")),
                    None,
                )
                if not active_id or non_fish_match or is_gemini_preset:
                    voice_id = (fish_fallback.voice_id or fish_fallback.id) if fish_fallback else "default"
                    voice_name = fish_fallback.name if fish_fallback else "Default"
                else:
                    voice_id = active_id
                    voice_name = fish_fallback.name if fish_fallback else "Default"

            if provider == "fish-live-3":
                return {
                    "provider": "fish-live-3",
                    "model": "live-3",
                    "ws_url": self.FISH_DUPLEX_WS,
                    "full_duplex": True,
                    "target_latency_ms": 186,
                    "voice_id": voice_id,
                    "voice_name": voice_name,
                    "ready": has_key,
                    "fallback": "browser-web-speech",
                }
            return {
                "provider": "fish-realtime",
                "model": "realtime-1-mini",
                "ws_url": self.FISH_REALTIME_WS,
                "full_duplex": True,
                "target_latency_ms": 195,
                "voice_id": voice_id,
                "voice_name": voice_name,
                "ready": has_key,
                "fallback": "browser-web-speech",
            }
        if provider == "gemini-live":
            has_key = self.key_pool.has_any_key("gemini")
            gemini_profiles = [vp for vp in self.config.voice_profiles if vp.provider == "gemini-live"]
            matched_gemini = next(
                (vp for vp in gemini_profiles if vp.id == active_id or vp.voice_id == active_id),
                None,
            )
            belongs_to_other = any(
                vp.provider != "gemini-live" and (vp.id == active_id or vp.voice_id == active_id)
                for vp in self.config.voice_profiles
            )
            if matched_gemini is not None:
                voice_id = matched_gemini.voice_id or "Aoede"
                voice_name = matched_gemini.name or "Gemini Live Duplex"
            elif active_id and not belongs_to_other:
                voice_id = active_id
                voice_name = active_profile.name if active_profile else "Gemini Live Duplex"
            else:
                voice_id = (active_profile.voice_id or "Aoede") if active_profile else "Aoede"
                voice_name = active_profile.name if active_profile else "Gemini Live Duplex"
            live_model = (getattr(self.config, "gemini_live_model", "") or "gemini-4-live").strip()
            return {
                "provider": "gemini-live",
                "model": live_model,
                "ws_url": self.GEMINI_LIVE_WS,
                "full_duplex": True,
                "target_latency_ms": 210,
                "voice_id": voice_id,
                "voice_name": voice_name,
                "ready": has_key,
                "fallback": "browser-web-speech",
            }
        return {
            "provider": "browser",
            "model": "web-speech-duplex",
            "ws_url": None,
            "full_duplex": True,
            "target_latency_ms": 90,
            "voice_id": "browser-default",
            "voice_name": "Browser Speech",
            "ready": True,
            "fallback": None,
        }

    def get_active_profile(self) -> VoiceProfile | None:
        provider_profiles = [
            vp for vp in self.config.voice_profiles if vp.provider == self.config.voice_provider
        ]
        for vp in provider_profiles:
            if vp.id == self.config.active_voice_id or vp.voice_id == self.config.active_voice_id:
                return vp
        return provider_profiles[0] if provider_profiles else None

    def register_cloned_voice(
        self,
        name: str,
        voice_id: str,
        provider: str = "fish-live-3",
        sample_count: int = 10,
        set_default: bool = True,
    ) -> VoiceProfile:
        profile_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "cloned-voice"
        profile = VoiceProfile(
            id=profile_id,
            name=name,
            provider=provider,  # type: ignore[arg-type]
            voice_id=voice_id,
            cloned=True,
            sample_count=sample_count,
        )
        self.config.voice_profiles = [vp for vp in self.config.voice_profiles if vp.id != profile_id]
        self.config.voice_profiles.append(profile)
        if set_default:
            self.config.active_voice_id = profile.id
            self.config.voice_provider = profile.provider
        save_config(self.config, self.data_dir)
        return profile

    def switch_voice(self, query: str) -> VoiceProfile | None:
        low = query.lower()
        for vp in self.config.voice_profiles:
            if vp.id.lower() in low or vp.name.lower() in low or (vp.cloned and "cloned" in low):
                self.config.active_voice_id = vp.id
                self.config.voice_provider = vp.provider
                save_config(self.config, self.data_dir)
                return vp
        if "cloned" in low or "fish" in low:
            return self.register_cloned_voice(
                name="My Cloned Voice (Fish)",
                voice_id=self.config.active_voice_id or "fish-cloned-default",
                provider="fish-live-3",
                sample_count=10,
                set_default=True,
            )
        return None

    def trigger_barge_in(self) -> dict[str, Any]:
        """Interrupts active speech output immediately (full-duplex barge-in)."""
        was_speaking = self.speaking
        self.speaking = False
        self.interrupted_count += 1
        return {"interrupted": True, "was_speaking": was_speaking, "total_interruptions": self.interrupted_count}
