"""R-753 / REL-342: a fact that matches two correction-root chunks is one fact.

Portfolio sync refuses observed return capital when a correction root has
more than one execution fact. The range read fetches a longer dotted id
through every requested ancestor whose range contains it. Across the
80-root statement split that row is counted again, so an uncorrected
execution looks corrected and the measured basis is dropped.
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

DIGEST = "a" * 64


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    migration = _SCRIPTS / "db" / "migrations" / "0037_position_return_capital.sql"
    conn.executescript(migration.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def _fact(conn: sqlite3.Connection, exec_id: str, revision: int = 1) -> None:
    conn.execute(
        "INSERT INTO position_execution_facts (account_id, exec_id, revision, payload_sha256, "
        "con_id, side, quantity, price, multiplier, currency, filled_at, payload, ingested_at) "
        "VALUES ('U1', ?, ?, ?, 101, 'BOT', 10, 4.25, 100, 'USD', ?, ?, ?)",
        (
            exec_id,
            revision,
            DIGEST,
            "2026-08-07T16:00:30Z",
            json.dumps({"exec_id": exec_id, "revision": revision}),
            "2026-08-07T16:00:31Z",
        ),
    )


def test_a_fact_fetched_by_two_chunks_counts_once():
    """One uncorrected id must stay at count 1 when two chunks both return it.

    Chunk 0 requests ancestor ``R0000``. Chunk 1 requests ``R0000.01``.
    The only fact for that child root also falls in the ancestor range.
    A real correction (``.01`` and ``.02``) and a second revision of one
    id still count as two.
    """
    conn = _db()
    _fact(conn, "R0000.01.02")
    _fact(conn, "CORRECT.01")
    _fact(conn, "CORRECT.02")
    _fact(conn, "REV.01", revision=1)
    _fact(conn, "REV.01", revision=2)
    conn.commit()

    readers = importlib.import_module("db.readers")
    assert readers._CORRECTION_ROOT_CHUNK == 80
    pairs = [("U1", f"FILL{index:04d}") for index in range(79)]
    pairs.append(("U1", "R0000"))
    pairs.append(("U1", "R0000.01"))
    pairs.append(("U1", "CORRECT"))
    pairs.append(("U1", "REV"))

    counts = readers._correction_counts_for_roots(conn, pairs)

    assert counts.get(("U1", "R0000.01")) == 1
    assert counts.get(("U1", "CORRECT")) == 2
    assert counts.get(("U1", "REV")) == 2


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
    })


def _instance(conn: sqlite3.Connection, instance_id: str, exec_id: str) -> None:
    conn.execute(
        "INSERT INTO position_instances (instance_id, account_id, strategy_key, episode, "
        "opened_at, opening_exec_id, created_at) VALUES (?, 'U1', ?, 1, ?, ?, ?)",
        (instance_id, instance_id, "2026-08-01T15:00:00Z", exec_id, "2026-08-01T15:00:00Z"),
    )
    event_id = f"EV-{instance_id}"
    conn.execute(
        "INSERT INTO position_instance_events (event_id, instance_id, kind, transaction_key, "
        "effective_at, before_legs, after_legs, exec_ids, source_digest, recorded_at) "
        "VALUES (?, ?, 'OPEN', ?, ?, '{}', ?, ?, ?, ?)",
        (
            event_id,
            instance_id,
            f"txn-{instance_id}",
            "2026-08-07T16:00:00Z",
            json.dumps({"101": 10.0}),
            json.dumps([exec_id]),
            DIGEST,
            "2026-08-07T16:00:01Z",
        ),
    )
    conn.execute(
        "INSERT INTO position_capital_observations (observation_id, instance_id, through_event_id, "
        "status, method, quality, amount, currency, source, evidence, idempotency_key, recorded_at) "
        "VALUES (?, ?, ?, 'VALID', 'OBSERVED_INIT_MARGIN_DELTA', 'observed', 27000, 'USD', 'ib', ?, ?, ?)",
        (
            f"OB-{instance_id}",
            instance_id,
            event_id,
            _evidence(exec_id),
            f"idem-{instance_id}",
            "2026-08-07T17:00:00Z",
        ),
    )


def test_uncorrected_basis_survives_a_statement_split(monkeypatch):
    """The sync must still attach a basis whose only fact matches two roots.

    Each root is its own statement, the same split the 80-root budget makes
    once the book is larger than one chunk. The corrected sibling stays off.
    """
    conn = _db()
    _instance(conn, "PI-nested", "R0000.01.02")
    _fact(conn, "R0000.01.02")
    _instance(conn, "PI-ancestor", "R0000.01")
    _fact(conn, "R0000.01")
    _instance(conn, "PI-corrected", "CORRECT.01")
    _fact(conn, "CORRECT.01")
    _fact(conn, "CORRECT.02")
    conn.commit()

    readers = importlib.import_module("db.readers")
    monkeypatch.setattr(readers, "_CORRECTION_ROOT_CHUNK", 1)
    bases = readers.read_active_position_return_capital(conn)
    attached = {item["instance_id"] for item in bases}

    assert "PI-nested" in attached
    assert "PI-ancestor" in attached
    assert "PI-corrected" not in attached
