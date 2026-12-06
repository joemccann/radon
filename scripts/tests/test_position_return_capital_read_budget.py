"""PERF-081: portfolio sync must not ship position-capital history.

``read_active_position_return_capital`` runs on every portfolio sync minute.
It only needs the latest event and the latest valid observation per instance,
plus execution facts for those observations' exec roots. A full-table read
grows with every fill.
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

N_INSTANCES = 8
EVENTS_PER = 25
OBS_PER = 10
EXTRA_FACTS = 192
DIGEST = "a" * 64


class _Replay:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _RowCounter:
    def __init__(self, inner: sqlite3.Connection):
        self.inner = inner
        self.event_rows = 0
        self.observation_rows = 0
        self.fact_rows = 0

    def execute(self, sql, params=()):
        result = self.inner.execute(sql, params)
        if not isinstance(sql, str) or not sql.lstrip().upper().startswith("SELECT"):
            return result
        rows = result.fetchall()
        text = sql.lower()
        if "position_instance_events" in text:
            self.event_rows += len(rows)
        elif "position_capital_observations" in text:
            self.observation_rows += len(rows)
        elif "position_execution_facts" in text:
            self.fact_rows += len(rows)
        return _Replay(rows)


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    migration = _SCRIPTS / "db" / "migrations" / "0037_position_return_capital.sql"
    conn.executescript(migration.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def _evidence(exec_id: str) -> str:
    return json.dumps({
        "exec_ids": [exec_id],
        "perm_ids": [9001],
        "order_refs": ["radon-1"],
        "multipliers": {"101": 100},
        "observed_at": "2026-08-07T16:01:00Z",
        "before_sample_id": "before",
        "after_sample_id": "after",
        "window_seconds": 60,
        "history_blob": "y" * 400,
    })


def _seed(conn: sqlite3.Connection) -> None:
    for index in range(N_INSTANCES):
        instance_id = f"PI-{index}"
        exec_id = f"E{index}"
        conn.execute(
            "INSERT INTO position_instances (instance_id, account_id, strategy_key, episode, "
            "opened_at, opening_exec_id, created_at) VALUES (?, 'U1', ?, 1, ?, ?, ?)",
            (instance_id, f"strat-{index}", "2026-08-01T15:00:00Z", exec_id, "2026-08-01T15:00:00Z"),
        )
        latest_event = None
        for event_ix in range(EVENTS_PER):
            event_id = f"EV-{index}-{event_ix}"
            latest_event = event_id
            legs = {"101": 10.0} if event_ix == EVENTS_PER - 1 else {"101": float(event_ix + 1)}
            conn.execute(
                "INSERT INTO position_instance_events (event_id, instance_id, kind, transaction_key, "
                "effective_at, before_legs, after_legs, exec_ids, source_digest, recorded_at) "
                "VALUES (?, ?, 'ADD', ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    instance_id,
                    f"txn-{index}-{event_ix}",
                    f"2026-08-07T16:{event_ix:02d}:00Z",
                    "{}",
                    json.dumps(legs),
                    json.dumps([exec_id]),
                    DIGEST,
                    f"2026-08-07T16:{event_ix:02d}:01Z",
                ),
            )
        for obs_ix in range(OBS_PER):
            is_latest = obs_ix == OBS_PER - 1
            conn.execute(
                "INSERT INTO position_capital_observations (observation_id, instance_id, through_event_id, "
                "status, method, quality, amount, currency, source, evidence, idempotency_key, recorded_at) "
                "VALUES (?, ?, ?, 'VALID', 'OBSERVED_INIT_MARGIN_DELTA', 'observed', ?, 'USD', 'ib', ?, ?, ?)",
                (
                    f"OB-{index}-{obs_ix}",
                    instance_id,
                    latest_event if is_latest else f"EV-{index}-0",
                    27000.0,
                    _evidence(exec_id),
                    f"idem-{index}-{obs_ix}",
                    f"2026-08-07T17:{obs_ix:02d}:00Z",
                ),
            )
        conn.execute(
            "INSERT INTO position_execution_facts (account_id, exec_id, revision, payload_sha256, "
            "con_id, side, quantity, price, multiplier, currency, filled_at, payload, ingested_at) "
            "VALUES ('U1', ?, 1, ?, 101, 'BOT', 10, 4.25, 100, 'USD', ?, ?, ?)",
            (exec_id, DIGEST, "2026-08-07T16:00:30Z", json.dumps({"exec_id": exec_id}), "2026-08-07T16:00:31Z"),
        )
    for extra in range(EXTRA_FACTS):
        exec_id = f"OLD-{extra}"
        conn.execute(
            "INSERT INTO position_execution_facts (account_id, exec_id, revision, payload_sha256, "
            "con_id, side, quantity, price, multiplier, currency, filled_at, payload, ingested_at) "
            "VALUES ('U1', ?, 1, ?, 101, 'BOT', 1, 1, 100, 'USD', ?, ?, ?)",
            (exec_id, DIGEST, "2026-01-01T00:00:00Z", json.dumps({"exec_id": exec_id}), "2026-01-01T00:00:01Z"),
        )
    conn.commit()


def test_active_return_capital_does_not_ship_history():
    conn = _db()
    _seed(conn)
    readers = importlib.import_module("db.readers")
    counted = _RowCounter(conn)

    bases = readers.read_active_position_return_capital(counted)

    assert len(bases) == N_INSTANCES
    assert {item["instance_id"] for item in bases} == {f"PI-{index}" for index in range(N_INSTANCES)}
    assert counted.event_rows <= N_INSTANCES, counted.event_rows
    assert counted.observation_rows <= N_INSTANCES, counted.observation_rows
    assert counted.fact_rows <= N_INSTANCES, counted.fact_rows

    event_plan = "\n".join(
        row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + readers.LATEST_POSITION_EVENT_SQL)
    )
    observation_plan = "\n".join(
        row[3]
        for row in conn.execute("EXPLAIN QUERY PLAN " + readers.LATEST_POSITION_OBSERVATION_SQL)
    )
    assert "idx_position_instance_events_latest" in event_plan
    assert "SCAN position_instance_events" not in event_plan
    assert "idx_position_capital_observations_latest" in observation_plan
    assert "SCAN position_capital_observations" not in observation_plan
