"""PERF-086: portfolio sync must not ship full snapshot payloads for basis carry.

``read_recent_portfolio_snapshots`` runs on every ``radon-portfolio-sync``
minute during the extended session. The flat-gap check needs position
identity. The newest row also needs size, entry cost, direction, entry date,
last_sync, and option leg type and strike. Marks, notes, account summary,
and the risk report are not read.
"""
from __future__ import annotations

import importlib
import json
import sqlite3
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

N_SNAPSHOTS = 32
N_POSITIONS = 8
UNUSED_NOTE = "n" * 400
UNUSED_LEG = "u" * 200
ACCOUNT_BLOB = "a" * 800
# Projected keys for this fixture are about 43 KB. The stored payloads are
# about 236 KB. A read that selects payload again fails this cap.
BYTE_BUDGET = 50_000


class _Replay:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _ByteCounter:
    """Counts bytes and statements a portfolio_snapshots SELECT returns."""

    def __init__(self, inner: sqlite3.Connection):
        self.inner = inner
        self.bytes = 0
        self.statements = 0

    def execute(self, sql, params=()):
        result = self.inner.execute(sql, params)
        if not isinstance(sql, str) or not sql.lstrip().upper().startswith("SELECT"):
            return result
        if "portfolio_snapshots" not in sql.lower():
            return result
        rows = result.fetchall()
        self.statements += 1
        for row in rows:
            for cell in row:
                if cell is None:
                    continue
                self.bytes += len(cell.encode("utf-8")) if isinstance(cell, str) else len(str(cell))
        return _Replay(rows)


def _position(n: int, *, ticker: str) -> dict:
    return {
        "ticker": ticker,
        "structure": f"Stock ({100 + n}.0 shares)",
        "expiry": "N/A",
        "contracts": 100 + n,
        "direction": "LONG",
        "entry_cost": 1000.5 + n,
        "entry_date": "2026-12-01",
        "market_value": 150000.25,
        "note": UNUSED_NOTE,
        "legs": [{
            "type": "Call" if n == 3 else "Stock",
            "strike": 12.5 if n == 3 else 0,
            "market_value": 150000.25,
            "unused": UNUSED_LEG,
        }],
    }


def _payload(i: int) -> str:
    # Newest and an older row hold ANTQ. The rows between do not, so the
    # lookback is a flat gap. MSFT is on every row.
    hold_antq = i == N_SNAPSHOTS - 1 or i == 4
    positions = [_position(0, ticker="MSFT")]
    if hold_antq:
        positions.append(_position(1, ticker="ANTQ"))
    positions.extend(_position(n, ticker=f"T{n}") for n in range(2, N_POSITIONS))
    return json.dumps({
        "last_sync": f"2026-12-07T{i % 24:02d}:{i % 60:02d}:00+00:00",
        "positions": positions,
        "account_summary": {"blob": ACCOUNT_BLOB},
        "risk_budget": {"note": "r" * 400},
    }, separators=(",", ":"))


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE portfolio_snapshots (taken_at TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )
    for i in range(N_SNAPSHOTS):
        conn.execute(
            "INSERT INTO portfolio_snapshots (taken_at, payload) VALUES (?, ?)",
            (f"2026-12-07T{i:02d}:00:00Z", _payload(i)),
        )
    conn.commit()
    return conn


def test_carry_lookback_ships_projected_keys_not_stored_payloads():
    readers = importlib.import_module("db.readers")
    counter = _ByteCounter(_db())

    history = readers.read_recent_portfolio_snapshots(limit=N_SNAPSHOTS, db=counter)

    assert counter.statements == 1
    assert counter.bytes <= BYTE_BUDGET
    assert len(history) == N_SNAPSHOTS
    newest = history[0]
    assert newest["last_sync"].startswith("2026-12-07T")
    antq = next(pos for pos in newest["positions"] if pos["ticker"] == "ANTQ")
    assert antq["contracts"] == 101
    assert antq["direction"] == "LONG"
    assert antq["entry_date"] == "2026-12-01"
    assert antq["entry_cost"] == 1001.5
    assert antq["legs"] == [{"type": "Stock", "strike": 0}]
    assert "note" not in antq
    assert "market_value" not in antq
    assert "account_summary" not in newest
    call = next(pos for pos in newest["positions"] if pos["ticker"] == "T3")
    assert call["legs"] == [{"type": "Call", "strike": 12.5}]


def test_projected_lookback_still_sees_a_flat_gap():
    readers = importlib.import_module("db.readers")
    ib_sync = importlib.import_module("ib_sync")
    history = readers.read_recent_portfolio_snapshots(limit=N_SNAPSHOTS, db=_db())

    antq = ib_sync._basis_carry_key("ANTQ", "Stock (100.0 shares)", "N/A")
    msft = ib_sync._basis_carry_key("MSFT", "Stock (10.0 shares)", "N/A")
    assert ib_sync._flat_gap_between_snapshots(history, antq) is True
    assert ib_sync._flat_gap_between_snapshots(history, msft) is False
