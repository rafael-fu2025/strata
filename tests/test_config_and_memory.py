"""Unit tests for StrataConfig and StrataMemoryStore."""

from pathlib import Path

from strata.config import StrataConfig, load_config, save_config
from strata.memory import StrataMemoryStore


def test_config_roundtrip_and_secret_masking(tmp_path: Path) -> None:
    cfg = StrataConfig(mode="yolo", active_provider="cli:claude")
    cfg.secrets.gemini_api_key = "AIzaSyTestSecretKey123456789"
    save_config(cfg, tmp_path)

    loaded = load_config(tmp_path)
    assert loaded.mode == "yolo"
    assert loaded.active_provider == "cli:claude"
    masked = loaded.masked_dict()
    assert masked["secrets"]["gemini_api_key_set"] is True
    assert "TestSecretKey" not in masked["secrets"]["gemini_api_key"]


def test_workflow_save_markdown_export_and_match(tmp_path: Path) -> None:
    store = StrataMemoryStore(tmp_path)
    wf = store.save_workflow(
        name="TechCrunch Top Headlines",
        description="Open top 5 headlines in new tabs",
        steps=[{"kind": "desktop_click", "description": "Open top 5 links"}],
        triggers=["techcrunch top headlines", "open techcrunch headlines"],
    )
    assert (tmp_path / "workflows" / f"{wf.slug}.md").exists()

    matched = store.match_workflow("please run TechCrunch top headlines now")
    assert matched is not None
    assert matched.id == wf.id
    assert matched.use_count == 1

    assert store.delete_workflow(wf.id) is True
    assert not (tmp_path / "workflows" / f"{wf.slug}.md").exists()


def test_memory_upsert_search_and_delete(tmp_path: Path) -> None:
    store = StrataMemoryStore(tmp_path)
    item = store.upsert_memory("strata-video", "Upload the Strata video Friday at noon", category="reminder", due_at="Friday at noon")
    hits = store.search_memories("what time is the strata video")
    assert len(hits) >= 1
    assert hits[0].due_at == "Friday at noon"

    assert store.delete_memory(item.id) is True
    assert store.list_memories() == []
