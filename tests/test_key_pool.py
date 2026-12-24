"""Tests for multi-key pool rotation, automatic 429 failover/cooldown, and /api/keys CRUD."""

import asyncio
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from strata.config import StrataConfig
from strata.providers.keys import KeyPoolManager
from strata.server import create_app


def test_round_robin_and_priority_failover_ordering(tmp_path: Path) -> None:
    cfg = StrataConfig(key_rotation_strategy="round_robin")
    mgr = KeyPoolManager(cfg, tmp_path)
    added = mgr.add_keys("gemini", "AIzaKeyOne11111, AIzaKeyTwo22222\nAIzaKeyThree33333", label="Studio")
    assert len(added) == 3

    c1 = [k for k, _ in mgr.get_candidates("gemini")]
    c2 = [k for k, _ in mgr.get_candidates("gemini")]
    assert c1[0] == "AIzaKeyOne11111"
    assert c2[0] == "AIzaKeyTwo22222"

    cfg.key_rotation_strategy = "priority_failover"
    p1 = [k for k, _ in mgr.get_candidates("gemini")]
    p2 = [k for k, _ in mgr.get_candidates("gemini")]
    assert p1[0] == "AIzaKeyOne11111"
    assert p2[0] == "AIzaKeyOne11111"


def test_automatic_429_cooldown_and_failover(tmp_path: Path) -> None:
    cfg = StrataConfig(key_rotation_strategy="priority_failover")
    mgr = KeyPoolManager(cfg, tmp_path)
    mgr.add_keys("gemini", "AIzaRateLimitedKey111, AIzaHealthyBackupKey222")

    attempted: list[str] = []

    async def flaky_call(api_key: str) -> str:
        attempted.append(api_key)
        if api_key == "AIzaRateLimitedKey111":
            req = httpx.Request("POST", "https://example.com")
            resp = httpx.Response(429, request=req)
            raise httpx.HTTPStatusError("Too Many Requests", request=req, response=resp)
        return f"ok:{api_key}"

    result = asyncio.run(mgr.execute_with_failover("gemini", flaky_call))
    assert result == "ok:AIzaHealthyBackupKey222"
    assert attempted == ["AIzaRateLimitedKey111", "AIzaHealthyBackupKey222"]

    # First key should now be in cooldown and skipped on the next call
    next_keys = [k for k, _ in mgr.get_candidates("gemini")]
    assert next_keys == ["AIzaHealthyBackupKey222"]

    pools = mgr.list_pools()["gemini"]
    assert pools[0]["status"] == "cooldown"
    assert pools[0]["failure_count"] == 1
    assert pools[1]["success_count"] == 1


def test_keys_rest_api_crud(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, headless=True)
    client = TestClient(app)

    add = client.post("/api/keys", json={"provider": "gemini", "keys": "AIzaFirstKey00001, AIzaSecondKey00002", "label": "Prod"})
    assert add.status_code == 200
    assert len(add.json()["added"]) == 2
    key_id = add.json()["added"][0]["id"]

    # Secret must be masked in API response
    assert "FirstKey" not in add.json()["added"][0]["preview"]

    patch = client.patch(f"/api/keys/gemini/{key_id}", json={"enabled": False})
    assert patch.status_code == 200
    assert patch.json()["key"]["status"] == "disabled"

    delete = client.delete(f"/api/keys/gemini/{key_id}")
    assert delete.status_code == 200
    assert len(delete.json()["pools"]["gemini"]) == 1
