"""PERF-074: margin-debt history upserts must be chunked, not one statement per month.

`upsert_margin_debt_rows` issued one `execute` per month. Over Hrana that is
one HTTP round-trip per row. A changed FINRA file passes the full spliced
series (809 months, the length named in `fetch_margin_debt._write_db_cache`).
Bulk writes must be chunked multi-row INSERTs of about 400 rows.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from db import writer

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "0027_margin_debt_history.sql"
N_MONTHS = 809
RECORDED_AT = "2026-11-28T06:00:00Z"


class _CountDb:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.execute_calls = 0

    def execute(self, sql, args=()):
        self.execute_calls += 1
        return self._conn.execute(sql, args)

    def commit(self) -> None:
        self._conn.commit()


def _rows(n: int = N_MONTHS) -> list[dict]:
    rows = []
    for i in range(n):
        year = 1959 + i // 12
        month = i % 12 + 1
        rows.append(
            {
                "date": f"{year:04d}-{month:02d}",
                "level": 1000.0 + i,
                "level_yoy_pct": None if i < 12 else 1.5,
                "free_credit_cash": 10.0,
                "free_credit_margin": 20.0,
                "source": "nyse_legacy" if year < 1997 else "finra",
            }
        )
    return rows


def _open_db() -> _CountDb:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)")
    conn.executescript(MIGRATION.read_text())
    return _CountDb(conn)


def test_eight_hundred_nine_months_are_three_statements(monkeypatch):
    db = _open_db()
    monkeypatch.setattr(writer, "get_db", lambda: db)

    writer.upsert_margin_debt_rows(_rows(), recorded_at=RECORDED_AT)

    assert db.execute_calls <= 3, (
        f"Turso statements {db.execute_calls} "
        f"(want at most 3 multi-row INSERTs for {N_MONTHS} months)"
    )
    stored = db._conn.execute(
        "SELECT date, level, source, recorded_at FROM margin_debt_history ORDER BY date"
    ).fetchall()
    assert len(stored) == N_MONTHS
    assert stored[0] == ("1959-01", 1000.0, "nyse_legacy", RECORDED_AT)
    assert stored[-1] == ("2026-05", 1000.0 + N_MONTHS - 1, "finra", RECORDED_AT)

    writer.upsert_margin_debt_rows(
        [{"date": "2026-05", "level": 9.0, "source": "finra"}],
        recorded_at="2026-11-29T00:00:00Z",
    )
    updated = db._conn.execute(
        "SELECT level, recorded_at FROM margin_debt_history WHERE date = '2026-05'"
    ).fetchone()
    assert updated == (9.0, "2026-11-29T00:00:00Z")
    assert db.execute_calls == 4


def test_duplicate_month_last_write_wins_in_one_statement(monkeypatch):
    db = _open_db()
    monkeypatch.setattr(writer, "get_db", lambda: db)
    rows = _rows(2)
    rows.append({**rows[0], "level": 4242.0})

    writer.upsert_margin_debt_rows(rows, recorded_at=RECORDED_AT)

    stored = db._conn.execute(
        "SELECT date, level FROM margin_debt_history ORDER BY date"
    ).fetchall()
    assert stored == [("1959-01", 4242.0), ("1959-02", 1001.0)]
    assert db.execute_calls == 1, (
        f"Turso statements {db.execute_calls} "
        "(want 1 multi-row INSERT after last-write-wins dedupe)"
    )
