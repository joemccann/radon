"""PERF-080: portfolio sync must not ship full journal payloads for entry dates.

``read_journal_entry_date_maps`` runs on every ``radon-portfolio-sync`` minute
during the extended session. It only needs ticker, date, structure, and the
contract key. Selecting ``payload`` ships the notes, costs, and IB identity
on every row.
"""
from __future__ import annotations

import importlib
import json
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_MIGRATIONS = [
    _SCRIPTS / "db" / "migrations" / "0001_init.sql",
    _SCRIPTS / "db" / "migrations" / "0025_journal_effective_at_index.sql",
]
# 40 fills, each carrying a 1_500-byte note the entry-date maps never read.
N_ROWS = 40
UNUSED_NOTE = "x" * 1500
# Extracted columns for this fixture are a few hundred bytes per row.
BYTE_BUDGET = 8_000


def _split(sql: str) -> list[str]:
    stripped = "\n".join(re.sub(r"^\s*--.*$", "", line) for line in sql.splitlines())
    return [part.strip() for part in re.split(r";\s*$", stripped, flags=re.MULTILINE) if part.strip()]


class _Replay:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _ByteCounter:
    """Counts bytes of cells a journal SELECT returns to the caller."""

    def __init__(self, inner: sqlite3.Connection):
        self.inner = inner
        self.bytes = 0
        self.rows = 0

    def execute(self, sql, params=()):
        result = self.inner.execute(sql, params)
        if not isinstance(sql, str) or not sql.lstrip().upper().startswith("SELECT"):
            return result
        if "journal" not in sql.lower():
            return result
        rows = result.fetchall()
        self.rows += len(rows)
        for row in rows:
            for cell in row:
                if cell is None:
                    continue
                self.bytes += len(cell.encode("utf-8")) if isinstance(cell, str) else len(str(cell))
        return _Replay(rows)

    def commit(self):
        self.inner.commit()


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for path in _MIGRATIONS:
        for stmt in _split(path.read_text(encoding="utf-8")):
            conn.execute(stmt)
    conn.commit()
    return conn


def _day(index: int) -> str:
    return (date(2024, 1, 1) + timedelta(days=index)).isoformat()


def _payload(index: int) -> dict:
    return {
        "id": index,
        "ticker": "MU",
        "date": _day(index),
        "structure": "Long Put $800",
        "expiry": "20260717",
        "right": "P",
        "strike": 800,
        "action": "BUY_OPTION",
        "contracts": 5,
        "fill_price": 12.3456,
        "total_cost": 6172.8,
        "commission": 1.05,
        "ib_exec_id": f"0000{index:04d}.6a19d5a9.01.01",
        "notes": UNUSED_NOTE,
        "cost_basis": 6172.8,
        "proceeds": 0,
        "realized_pnl": 0,
        "open_basis": 6172.8,
    }


def test_entry_date_maps_do_not_ship_unused_journal_payload_bytes():
    conn = _db()
    for index in range(N_ROWS):
        payload = _payload(index)
        conn.execute(
            "INSERT INTO journal (trade_id, payload, filled_at, written_at) VALUES (?, ?, ?, ?)",
            (f"trade-{index}", json.dumps(payload), payload["date"], f"{payload['date']}T15:30:00Z"),
        )
    conn.commit()
    readers = importlib.import_module("db.readers")
    counted = _ByteCounter(conn)

    structure_dates, contract_dates = readers.read_journal_entry_date_maps(counted)

    assert counted.rows == N_ROWS
    assert counted.bytes <= BYTE_BUDGET, counted.bytes
    assert structure_dates["MU"] == _day(N_ROWS - 1)
    assert structure_dates["MU|Long Put $800"] == _day(N_ROWS - 1)
    assert contract_dates["MU|2026-07-17|P|800.0"] == _day(0)


def test_entry_date_extract_keeps_nested_contract_and_symbol_fallback():
    """A Flex row may stash the contract on a nested object, and a stock row
    may name the ticker only as symbol. The column extract must still see both."""
    conn = _db()
    conn.execute(
        "INSERT INTO journal (trade_id, payload, filled_at, written_at) VALUES (?, ?, ?, ?)",
        (
            "nested",
            json.dumps({
                "symbol": "SPY",
                "time": "2026-05-01T14:30:00Z",
                "structure": "Long Put $740",
                "contract": {"right": "P", "lastTradeDateOrContractMonth": "20260918", "strike": 740},
            }),
            None,
            "2026-05-01T14:30:00Z",
        ),
    )
    conn.commit()
    readers = importlib.import_module("db.readers")
    structure_dates, contract_dates = readers.read_journal_entry_date_maps(conn)
    assert structure_dates["SPY|Long Put $740"] == "2026-05-01"
    assert contract_dates["SPY|2026-09-18|P|740.0"] == "2026-05-01"


def test_entry_date_order_still_uses_effective_time_index():
    conn = _db()
    readers = importlib.import_module("db.readers")
    plan = " ".join(
        str(row[-1])
        for row in conn.execute(
            "EXPLAIN QUERY PLAN "
            + readers.JOURNAL_ENTRY_DATE_SQL
        ).fetchall()
    )
    assert "idx_journal_effective_at" in plan
    assert "TEMP B-TREE" not in plan
