"""Real-time full-duplex voice layer: Fish Audio Live 3, Fish Realtime, Gemini Live & Cloned Voices.

Endpoints (Dec 2026 specs):
- Fish Audio Live 3 (full-duplex): wss://api.fish.audio/v1/duplex/converse  (~186ms latency)
- Fish Realtime (speech-to-speech): wss://api.fish.audio/v1/realtime       (model: realtime-1-mini)
- Gemini Live (full-duplex): wss://generativelanguage.googleapis.com/ws/... (gemini-live-duplex-1)

Includes mid-sentence correction resolution (e.g. "upload the video tomorrow — actually wait,
change that to Friday at noon") and instant live voice switching to cloned Fish Audio voice IDs.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from strata.config import StrataConfig, VoiceProfile, save_config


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
        "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
    )

    def __init__(self, config: StrataConfig, data_dir: Path | None = None) -> None:
        self.config = config
        self.data_dir = data_dir
        self.speaking: bool = False
        self.interrupted_count: int = 0

    def get_session_descriptor(self) -> dict[str, Any]:
        """Returns the live WebSocket connection descriptor for the active voice provider."""
        provider = self.config.voice_provider
        active_profile = self.get_active_profile()

        if provider == "fish-live-3":
            has_key = bool(self.config.resolve_secret("fish_api_key", "FISH_API_KEY"))
            return {
                "provider": "fish-live-3",
                "model": "live-3",
                "ws_url": self.FISH_DUPLEX_WS,
                "full_duplex": True,
                "target_latency_ms": 186,
                "voice_id": active_profile.voice_id if active_profile else self.config.active_voice_id,
                "voice_name": active_profile.name if active_profile else "Default",
                "ready": has_key,
                "fallback": "browser-web-speech",
            }
        if provider == "fish-realtime":
            has_key = bool(self.config.resolve_secret("fish_api_key", "FISH_API_KEY"))
            return {
                "provider": "fish-realtime",
                "model": "realtime-1-mini",
                "ws_url": self.FISH_REALTIME_WS,
                "full_duplex": True,
                "target_latency_ms": 195,
                "voice_id": active_profile.voice_id if active_profile else self.config.active_voice_id,
                "voice_name": active_profile.name if active_profile else "Default",
                "ready": has_key,
                "fallback": "browser-web-speech",
            }
        if provider == "gemini-live":
            has_key = bool(self.config.resolve_secret("gemini_api_key", "GEMINI_API_KEY"))
            return {
                "provider": "gemini-live",
                "model": "gemini-live-duplex-1",
                "ws_url": self.GEMINI_LIVE_WS,
                "full_duplex": True,
                "target_latency_ms": 210,
                "voice_id": active_profile.voice_id if active_profile else "Aoede",
                "voice_name": active_profile.name if active_profile else "Gemini Live Duplex",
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
        for vp in self.config.voice_profiles:
            if vp.id == self.config.active_voice_id or vp.voice_id == self.config.active_voice_id:
                return vp
        return self.config.voice_profiles[0] if self.config.voice_profiles else None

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
