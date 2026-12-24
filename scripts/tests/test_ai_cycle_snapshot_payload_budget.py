"""PERF-100: the AI snapshot filter must not parse discarded observation payloads.

``radon-ai-cycle`` and ``radon-ai-cycle-backfill`` page
``read_snapshot_observations``. Pre-2018 rows are kept only for F1, F2, H1,
H2 and P2. Those ids already lead the identity column. ``json_extract`` on
``payload`` parses every other old body, including SEC comparative periods
the page then drops.
"""
from __future__ import annotations

import json

from scripts.ai_cycle.store import ObservationStore
from scripts.tests.test_ai_cycle_core import observation

DISCARDED = 8
PAYLOAD_PAD = 4096


def _row(indicator_id: str, source_id: str, lineage: str, period_end: str, series_id: str, pad: str):
    row = observation()
    row.update(
        indicator_id=indicator_id,
        source_id=source_id,
        lineage_group=lineage,
        source_url="https://www.sec.gov/edgar" if source_id == "sec" else "https://openrouter.ai/",
        period_start="2000-01-01",
        period_end=period_end,
        series_id=series_id,
        raw_hash=f"{abs(hash(series_id)) % (16**16):016x}" + "ab" * 24,
        metadata={"pad": pad},
    )
    return row


def _parsed_payload_bytes(store: ObservationStore, sql_calls: list[tuple]) -> int:
    """Bytes ``json_extract`` would read from payload on the SQL this read issued."""
    parsed = 0
    for sql, args in sql_calls:
        if "json_extract(payload" not in sql:
            continue
        counting = {"n": 0}

        def counting_extract(payload, _path, _counting=counting):
            _counting["n"] += len(payload or "")
            try:
                return json.loads(payload).get("indicator_id")
            except (TypeError, ValueError):
                return None

        store.connection.create_function("counting_extract", 2, counting_extract)
        measured = sql.replace("json_extract(", "counting_extract(", 1)
        store.connection.execute(measured, args).fetchall()
        parsed += counting["n"]
    return parsed


def test_snapshot_filter_does_not_parse_discarded_payloads():
    store = ObservationStore(":memory:")
    pad = "x" * PAYLOAD_PAD
    rows = []
    for index in range(DISCARDED):
        rows.append(_row("D1", "openrouter", "openrouter", "2010-06-01", f"old-d1-{index}", pad))
    rows.append(_row("F1", "sec", "sec", "2010-06-01", "old-f1", pad))
    rows.append(_row("D1", "openrouter", "openrouter", "2024-06-01", "new-d1", ""))
    rows.append(_row("D1", "openrouter", "openrouter", "2005-01-01", "before-cutoff", pad))
    store.append_observations(rows)

    issued: list[tuple] = []
    real_query = store._query

    def recording_query(sql, args=()):
        issued.append((sql, args))
        return real_query(sql, args)

    store._query = recording_query
    kept = {
        (row["indicator_id"], row["series_id"])
        for row in store.read_snapshot_observations("2026-12-01T00:00:00Z")
    }
    assert kept == {("F1", "old-f1"), ("D1", "new-d1")}
    assert _parsed_payload_bytes(store, issued) == 0


def test_snapshot_filter_keeps_every_old_period_exception():
    """Dropping F2, H1, or P2 from the exception tuple must fail. P1 is not an exception."""
    store = ObservationStore(":memory:")
    specs = (
        ("F1", "sec", "sec"),
        ("F2", "sec", "sec"),
        ("H1", "sec", "sec"),
        ("H2", "sec", "sec"),
        ("P2", "issuer-disclosures", "issuer-disclosures"),
        ("P1", "eia", "eia"),
    )
    store.append_observations([
        _row(indicator_id, source_id, lineage, "2010-06-01", f"old-{indicator_id.lower()}", "x")
        for indicator_id, source_id, lineage in specs
    ])
    kept = {
        row["indicator_id"]
        for row in store.read_snapshot_observations("2026-12-01T00:00:00Z")
    }
    assert kept == {"F1", "F2", "H1", "H2", "P2"}
