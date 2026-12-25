"""Global pytest fixtures ensuring tests NEVER touch the user's real ~/.strata data directory."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_strata_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect STRATA_DATA_DIR to a per-test temporary folder so tests never overwrite real user config/DB."""
    isolated = tmp_path / "strata_isolated_data"
    isolated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STRATA_DATA_DIR", str(isolated))
