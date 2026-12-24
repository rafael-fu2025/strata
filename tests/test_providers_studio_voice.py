"""Tests for ModelRouter, Voice mid-sentence corrections, Studio adjustments, and Research client."""

import asyncio
from pathlib import Path

from PIL import Image

from strata.config import StrataConfig
from strata.providers import ModelRouter
from strata.research import ResearchClient
from strata.studio import StudioEngine
from strata.voice import VoiceEngine, resolve_mid_sentence_correction


def test_provider_detection_includes_cli_and_local() -> None:
    router = ModelRouter(StrataConfig())
    ids = {p["id"] for p in router.detect_providers()}
    assert {"cli:claude", "cli:codex", "cli:gemini", "ollama:llama3.2", "local:heuristic"} <= ids


def test_mid_sentence_correction_resolution() -> None:
    resolved, corrected = resolve_mid_sentence_correction(
        "Save a quick reminder: upload the Strata video tomorrow actually wait change that to Friday at noon"
    )
    assert corrected is True
    assert "Friday at noon" in resolved
    assert "tomorrow" not in resolved.lower()

    resolved2, corrected2 = resolve_mid_sentence_correction(
        "Tell me a story never mind open Studio and generate an infographic"
    )
    assert corrected2 is True
    assert "open Studio" in resolved2


def test_studio_generate_and_non_destructive_warmth(tmp_path: Path) -> None:
    engine = StudioEngine(StrataConfig(studio_provider="local-canvas"), data_dir=tmp_path)
    asset = asyncio.run(engine.generate("Infographic explaining Strata architecture"))
    assert Path(asset.original_path).exists()
    assert Path(asset.rendered_path).exists()

    orig_px = Image.open(asset.original_path).getpixel((100, 100))
    updated = engine.adjust(asset, {"warmth": 0.6}, relative=False)
    assert updated.adjustments.warmth == 0.6

    # Rendered image should be warmer (higher R relative to B) while original remains untouched
    warm_px = Image.open(updated.rendered_path).getpixel((100, 100))
    still_orig_px = Image.open(updated.original_path).getpixel((100, 100))
    assert still_orig_px == orig_px
    assert (warm_px[0] - warm_px[2]) >= (orig_px[0] - orig_px[2])


def test_voice_clone_registration_and_research_fallback(tmp_path: Path) -> None:
    cfg = StrataConfig()
    voice = VoiceEngine(cfg)
    desc = voice.get_session_descriptor()
    assert desc["provider"] == "fish-live-3"
    assert desc["ws_url"] == "wss://api.fish.audio/v1/duplex/converse"

    research = ResearchClient(cfg)
    docs = asyncio.run(research.search("open-source Skydive alternatives"))
    assert len(docs) == 1
    assert "open-source Skydive alternatives" in docs[0].title
