"""PERF-083: index-options chain files must not grow without a cap.

Listed books are one JSON file per symbol and expiry. A successful live
write never deleted an older file, so DATA_DIR kept every expiry forever.
The price-history cache already prunes at 500. This route must keep the
newest 500 `index_options_chain_*.json` files and leave every other name
alone. A same-day hit must not scan or delete (PERF-058).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from scripts.api import server


_MAX_FILES = 500
_SEEDED = 520
_LIVE_EXPIRY = "20260616"
_MTIME_BASE = 1_700_000_000.0


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "is_trusted_local_request", lambda request: True)
    monkeypatch.setattr(server, "test_mode", False)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    return TestClient(server.app, raise_server_exceptions=False)


def _today_et_str() -> str:
    return datetime.now(timezone.utc).astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def _live_payload() -> dict:
    return {
        "symbol": "VIX",
        "exchange": "CBOE",
        "tradingClass": "VIX",
        "expiry": _LIVE_EXPIRY,
        "expirations": [_LIVE_EXPIRY],
        "contracts": [
            {
                "conId": 1,
                "strike": 20.0,
                "right": "C",
                "lastTradeDateOrContractMonth": _LIVE_EXPIRY,
            }
        ],
        "count": 1,
    }


def _seed_chain_files(tmp_path) -> list:
    paths = []
    for i in range(_SEEDED):
        expiry = f"{20200101 + i:08d}"
        path = tmp_path / f"index_options_chain_VIX_{expiry}.json"
        path.write_text("{}")
        stamp = _MTIME_BASE + i
        os.utime(path, (stamp, stamp))
        paths.append(path)
    return paths


def _seed_decoys(tmp_path) -> list:
    decoys = [
        tmp_path / "skew.json",
        tmp_path / "index_options_chain_notes.txt",
        tmp_path / "not_index_options_chain_VIX_20200101.json",
    ]
    for path in decoys:
        path.write_text("{}")
    return decoys


def _chain_files(tmp_path) -> list:
    return sorted(
        path
        for path in tmp_path.iterdir()
        if path.name.startswith("index_options_chain_") and path.name.endswith(".json")
    )


def test_live_write_keeps_newest_500_chain_files(client, monkeypatch, tmp_path):
    seeded = _seed_chain_files(tmp_path)
    decoys = _seed_decoys(tmp_path)
    runner = AsyncMock(
        return_value=server.ScriptResult(
            ok=True, data=_live_payload(), error=None, exit_code=0
        )
    )
    monkeypatch.setattr(server, "run_script", runner)

    response = client.get(f"/index-options/chain?symbol=VIX&expiry={_LIVE_EXPIRY}")

    assert response.status_code == 200, response.text
    kept = _chain_files(tmp_path)
    assert len(kept) <= _MAX_FILES, (
        f"index_options_chain files {len(kept)} "
        f"(want <= {_MAX_FILES} after a live write onto {_SEEDED} seeded files)"
    )
    written = tmp_path / f"index_options_chain_VIX_{_LIVE_EXPIRY}.json"
    assert written.is_file()
    assert json.loads(written.read_text())["count"] == 1
    for path in seeded[: _SEEDED + 1 - _MAX_FILES]:
        assert not path.exists(), path.name
    for path in seeded[_SEEDED + 1 - _MAX_FILES :]:
        assert path.is_file(), path.name
    for path in decoys:
        assert path.is_file(), path.name


def test_same_day_hit_does_not_prune_chain_files(client, monkeypatch, tmp_path):
    seeded = _seed_chain_files(tmp_path)
    fresh = {
        **_live_payload(),
        "as_of_date": _today_et_str(),
        "stale": False,
    }
    fresh_path = tmp_path / f"index_options_chain_VIX_{_LIVE_EXPIRY}.json"
    fresh_path.write_text(json.dumps(fresh))
    runner = AsyncMock(
        return_value=server.ScriptResult(ok=True, data=fresh, error=None, exit_code=0)
    )
    monkeypatch.setattr(server, "run_script", runner)

    response = client.get(f"/index-options/chain?symbol=VIX&expiry={_LIVE_EXPIRY}")

    assert response.status_code == 200, response.text
    assert runner.await_count == 0
    assert len(_chain_files(tmp_path)) == _SEEDED + 1
    assert all(path.is_file() for path in seeded)
    assert fresh_path.is_file()
