"""Append-only vintages with isolated SQLite or bounded production Turso I/O."""

from __future__ import annotations

import json
import os
import sqlite3
import time

from .model import available_at, canonical, digest, response_group, utc, validate_observation

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS ai_cycle_observations (id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT NOT NULL UNIQUE, available_at TEXT NOT NULL, period_end TEXT NOT NULL, identity TEXT NOT NULL, payload TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS ai_cycle_observations_available ON ai_cycle_observations(available_at)",
    "CREATE INDEX IF NOT EXISTS ai_cycle_observations_identity ON ai_cycle_observations(identity,available_at,period_end)",
    "CREATE TABLE IF NOT EXISTS ai_cycle_source_status (id INTEGER PRIMARY KEY AUTOINCREMENT, checked_at TEXT NOT NULL, payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS ai_cycle_raw (hash TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS ai_cycle_api_snapshot (id INTEGER PRIMARY KEY CHECK (id = 1), generated_at TEXT NOT NULL, payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS liquidcompute_index (date TEXT NOT NULL, source TEXT NOT NULL, series_id TEXT NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL, vintage TEXT NOT NULL, label TEXT, fetched_at TEXT NOT NULL, raw_hash TEXT NOT NULL, PRIMARY KEY (source, series_id, date))",
)

_TRANSIENT_HRANA_MARKERS = (
    "TimeoutError:",
    "timed out",
    "URLError:",
    "ConnectionResetError:",
    "RemoteDisconnected:",
    "HTTP Error 429",
    "HTTP Error 5",
)


def _is_transient_hrana(exc: BaseException) -> bool:
    """True when an idempotent cloud write may be sent again.

    Pooled Hrana wraps HTTP 502/503/504 as HttpStatusError ("HTTP 503"),
    not urllib's "HTTP Error 503". The markers above miss that text, so
    one fast 503 aborted radon-ai-cycle before any source status
    (2026-10-17 07:18Z). Type classification covers the wrapped status.
    Timeout strings with no cause stay transient. A statement error has
    neither, and fails on the first attempt.
    """
    from scripts.db.hrana_http import is_transport_error

    if is_transport_error(exc):
        return True
    text = str(exc)
    return any(marker in text for marker in _TRANSIENT_HRANA_MARKERS)


# A writer lock is not a statement that is too large, so it is not a reason
# to split the batch. Turso reaps an abandoned idle transaction after 10s
# (knowledge ingest, 2026-09-26). The 0.25s/1s timeout backoff stays inside
# that window and the daily oneshot exits before later publishers run.
_LOCK_MARKERS = (
    "sqlite_busy",
    "database is locked",
    "stream not found",
    "upstream forward failed",
)
_LOCK_RETRY_DELAYS = (12.0, 24.0)
_CLOUD_WRITE_RETRY_DELAYS = (0.25, 1.0)
_SNAPSHOT_PAGE_SIZE = 500
# Pre-2018 rows stay in the snapshot only for these indicators. The id is
# the first element of identity, so the page filter does not parse payload
# (PERF-100). The trailing comma stops a longer id from matching a shorter one.
_SNAPSHOT_OLD_PERIOD_INDICATORS = ("F1", "F2", "H1", "H2", "P2")


def _identity_indicator_prefix(indicator_id: str) -> str:
    """Start of ``canonical([indicator_id, ...])``, including the comma."""
    encoded = json.dumps([indicator_id], separators=(",", ":"))
    return encoded[:-1] + ","


def _snapshot_page_sql() -> str:
    checks = " OR ".join(
        "substr(identity, 1, ?) = ?" for _ in _SNAPSHOT_OLD_PERIOD_INDICATORS
    )
    return (
        "SELECT id,payload FROM ai_cycle_observations WHERE id > ? "
        "AND available_at <= ? AND period_end >= ? "
        f"AND (period_end >= ? OR {checks}) "
        f"ORDER BY id LIMIT {_SNAPSHOT_PAGE_SIZE}"
    )


def _snapshot_page_args(cursor: int, at: str, cutoff: str, daily_cutoff: str) -> tuple:
    prefixes = tuple(
        item
        for indicator_id in _SNAPSHOT_OLD_PERIOD_INDICATORS
        for item in (
            len(_identity_indicator_prefix(indicator_id)),
            _identity_indicator_prefix(indicator_id),
        )
    )
    return (cursor, at, cutoff, daily_cutoff, *prefixes)


_SNAPSHOT_PERSIST_DEADLINE_SECONDS = 900
_SNAPSHOT_MAX_ROWS = 500_000
_SNAPSHOT_READ_DEADLINE_SECONDS = _SNAPSHOT_PERSIST_DEADLINE_SECONDS
# 100-row SEC inserts are ~190KB and can exceed HRANA_TIMEOUT_S=4 on every
# retry (2026-10-08 backfill). Halve until the statement fits; do not walk
# down to single rows when Turso itself is not answering.
_OBSERVATION_WRITE_BATCH = 100
_OBSERVATION_BATCH_FLOOR = 25


class ObservationStore:
    def __init__(self, path=None):
        path = path if path is not None else os.environ.get("RADON_AI_CYCLE_DB_PATH")
        self.connection = sqlite3.connect(str(path)) if path is not None else None
        self._initialized = False

    def _execute(self, sql, args=()):
        if self.connection is not None:
            result = self.connection.execute(sql, args)
            self.connection.commit()
            return result
        from scripts.db.hrana_http import HranaHttpError, hrana_execute

        for attempt in range(len(_CLOUD_WRITE_RETRY_DELAYS) + 1):
            try:
                return hrana_execute(sql, args)
            except HranaHttpError as exc:
                locked = any(marker in str(exc).lower() for marker in _LOCK_MARKERS)
                transient = locked or _is_transient_hrana(exc)
                if not transient or attempt == len(_CLOUD_WRITE_RETRY_DELAYS):
                    raise
                delays = _LOCK_RETRY_DELAYS if locked else _CLOUD_WRITE_RETRY_DELAYS
                time.sleep(delays[attempt])

    def _query(self, sql, args=()):
        if self.connection is not None:
            return self.connection.execute(sql, args).fetchall()
        from scripts.db.hrana_http import hrana_query

        return hrana_query(sql, args)

    def initialize(self):
        if not self._initialized:
            for sql in SCHEMA:
                self._execute(sql)
            self._initialized = True

    def append_observations(self, rows):
        validated = [validate_observation(row) for row in rows]
        response_members = {}
        for row in validated:
            group = response_group(row)
            if group is not None:
                key = (group, row["fetched_at"], row["raw_hash"])
                response_members.setdefault(key, set()).add((row["series_id"], row["period_start"], row["period_end"]))
        for row in validated:
            group = response_group(row)
            if group is not None:
                expected = len(response_members[(group, row["fetched_at"], row["raw_hash"])])
                row["metadata"] = {**row["metadata"], "response_group": group, "response_row_count": expected}
        self.initialize()
        for offset in range(0, len(validated), _OBSERVATION_WRITE_BATCH):
            self._insert_observations(validated[offset : offset + _OBSERVATION_WRITE_BATCH])
        return len(validated)

    def _insert_observations(self, batch):
        args = []
        for row in batch:
            payload = canonical(row)
            identity = canonical(
                [
                    row[key]
                    for key in (
                        "indicator_id",
                        "series_id",
                        "source_id",
                        "period_start",
                        "period_end",
                        "methodology_version",
                        "cohort_version",
                    )
                ]
            )
            args.extend((digest(payload.encode()), available_at(row), row["period_end"], identity, payload))
        from scripts.db.hrana_http import HranaHttpError

        try:
            self._execute(
                "INSERT OR IGNORE INTO ai_cycle_observations (fingerprint,available_at,period_end,identity,payload) VALUES "
                + ",".join("(?,?,?,?,?)" for _ in batch),
                args,
            )
        except HranaHttpError as exc:
            transient = _is_transient_hrana(exc)
            if not transient or len(batch) <= _OBSERVATION_BATCH_FLOOR:
                raise
            mid = len(batch) // 2
            self._insert_observations(batch[:mid])
            self._insert_observations(batch[mid:])

    def upsert_observations_by_identity(self, rows):
        """REL-257 / R-678: replace identities in one all-or-nothing batch.

        Delete and insert share the same transaction on both SQLite and Hrana.
        The bounded HTTP transport sends conditional commit/rollback and close
        with the writes, so losing a receipt cannot strand an open transaction.
        """
        validated = [validate_observation(row) for row in rows]
        if not validated:
            return 0
        self.initialize()
        statements = []
        for row in validated:
            payload = canonical(row)
            identity = canonical([
                row[key] for key in (
                    "indicator_id", "series_id", "source_id", "period_start",
                    "period_end", "methodology_version", "cohort_version",
                )
            ])
            statements.append(("DELETE FROM ai_cycle_observations WHERE identity=?", (identity,)))
            statements.append((
                "INSERT INTO ai_cycle_observations (fingerprint,available_at,period_end,identity,payload) VALUES (?,?,?,?,?)",
                (digest(payload.encode()), available_at(row), row["period_end"], identity, payload),
            ))
        if self.connection is not None:
            with self.connection:
                for sql, args in statements:
                    self.connection.execute(sql, args)
        else:
            # Reuse the existing bounded, conditional Hrana batch transport;
            # Connection itself issues no knowledge-specific SQL.
            try:
                from knowledge.http_db import Connection
            except ImportError:  # python -m scripts.ai_cycle.liquidcompute
                from scripts.knowledge.http_db import Connection

            connection = Connection()
            try:
                connection.execute_transaction(statements)
            finally:
                connection.close()
        return len(validated)

    def upsert_liquidcompute(self, rows):
        """Idempotent host-tagged ticker rows keyed on (source, series_id, date)."""
        self.initialize()
        for row in rows:
            if row.get("source") != "liquidcompute" or row.get("unit") != "usd_per_gpu_per_hr":
                raise ValueError("Liquid Compute store rows must stay host-tagged")
            if row.get("date") != row.get("vintage"):
                raise ValueError("Liquid Compute date and vintage must both be publisher asOf")
            self._execute(
                "INSERT INTO liquidcompute_index (date,source,series_id,value,unit,vintage,label,fetched_at,raw_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(source, series_id, date) DO UPDATE SET "
                "value=excluded.value, unit=excluded.unit, vintage=excluded.vintage, "
                "label=excluded.label, fetched_at=excluded.fetched_at, raw_hash=excluded.raw_hash",
                (
                    row["date"],
                    row["source"],
                    row["series_id"],
                    float(row["value"]),
                    row["unit"],
                    row["vintage"],
                    row.get("label"),
                    row["fetched_at"],
                    row["raw_hash"],
                ),
            )
        return len(rows)

    def read_liquidcompute(self):
        self.initialize()
        try:
            rows = self._query(
                "SELECT date,source,series_id,value,unit,vintage,label,fetched_at,raw_hash "
                "FROM liquidcompute_index ORDER BY date, series_id"
            )
        except Exception as exc:
            if "no such table: liquidcompute_index" in str(exc):
                return []
            raise
        keys = ("date", "source", "series_id", "value", "unit", "vintage", "label", "fetched_at", "raw_hash")
        return [dict(zip(keys, row)) for row in rows]

    def archive_raw(self, payload: bytes):
        import base64
        import zlib

        if len(payload) > 20 * 1024 * 1024:
            raise ValueError("Raw response exceeds archive bound")
        self.initialize()
        key = digest(payload)
        self._execute(
            "INSERT OR IGNORE INTO ai_cycle_raw(hash,payload) VALUES (?,?)",
            (key, base64.b64encode(zlib.compress(payload)).decode()),
        )
        return key

    def import_raw_archive(self, archive):
        from pathlib import Path

        root = Path(archive)
        imported = 0
        if not root.is_dir():
            return 0
        self.initialize()
        # Skip hashes already in Turso/SQLite. Re-sending every on-disk payload
        # via INSERT OR IGNORE still posts the full blob under HRANA_TIMEOUT_S
        # and failed the 2026-09-17 daily oneshot after ~1117 local files.
        # The filename is that SHA-256, written only after digest verification,
        # so a known hash does not need another full read either.
        existing = {row[0] for row in self._query("SELECT hash FROM ai_cycle_raw")}
        for path in root.iterdir():
            if path.suffix != ".json" or path.name.startswith("."):
                continue
            if path.stem in existing:
                imported += 1
                continue
            raw = path.read_bytes()
            if digest(raw) != path.stem:
                continue
            self.archive_raw(raw)
            existing.add(path.stem)
            imported += 1
        return imported

    def write_api_snapshot(self, snapshot):
        payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self.initialize()
        self._execute(
            "INSERT INTO ai_cycle_api_snapshot(id,generated_at,payload) VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET generated_at=excluded.generated_at, payload=excluded.payload",
            (snapshot.get("generated_at") or utc(), payload),
        )

    def read_api_snapshot(self):
        try:
            rows = self._query("SELECT payload FROM ai_cycle_api_snapshot WHERE id=1")
        except Exception as exc:
            if "no such table: ai_cycle_api_snapshot" in str(exc):
                return None
            raise
        if not rows:
            return None
        payload = json.loads(rows[0][0])
        if payload.get("version") != 1:
            raise RuntimeError("AI API snapshot is incompatible")
        return payload

    def record_source_status(self, status):
        from .registry import SOURCES

        status = dict(status)
        if status.get("source_id") not in SOURCES or status.get("status") not in (
            "available",
            "unavailable",
            "error",
            "restricted",
            "experimental",
        ):
            raise ValueError("Invalid source status")
        status["checked_at"] = utc(status["checked_at"])
        # Only collector-defined reasons belong here, never response bodies or exception URLs.
        status["reason"] = str(status.get("reason", ""))[:500]
        self.initialize()
        payload = canonical(status)
        self._execute(
            "INSERT INTO ai_cycle_source_status(checked_at,payload) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM ai_cycle_source_status WHERE checked_at=? AND payload=?)",
            (status["checked_at"], payload, status["checked_at"], payload),
        )

    def _read(self, table, time_column, as_of):
        rows, cursor = [], 0
        deadline = time.monotonic() + 12
        while True:
            if time.monotonic() > deadline or len(rows) >= 100_000:
                raise RuntimeError("AI observation read exceeds bounded snapshot budget")
            try:
                page = self._query(
                    f"SELECT id,payload FROM {table} WHERE id > ? AND {time_column} <= ? ORDER BY id LIMIT 200",
                    (cursor, utc(as_of)),
                )
            except Exception as exc:
                if "no such table: " + table in str(exc):
                    return []
                raise
            rows.extend(json.loads(row[1]) for row in page)
            if len(page) < 200:
                return rows
            cursor = int(page[-1][0])

    def read_observations(self, as_of=None):
        return self._read("ai_cycle_observations", "available_at", as_of)

    def read_snapshot_observations(self, as_of=None):
        from .snapshot import vintage_rank

        at = utc(as_of)
        # SEC XBRL includes comparative periods before the 2009 mandate; the
        # oldest continuous operational series (EIA/NOAA) begins in July 2018.
        # Keep these stable instead of silently moving the chart window forward.
        # Refetches append a new fingerprint. The snapshot keeps one winning
        # vintage per identity; counting every revision trips the row cap
        # before later winning rows are read (2026-09-23 backfill).
        # Exception ids are the identity prefix. Parsing payload to name them
        # read every discarded comparative body (PERF-100).
        cutoff = utc("2006-12-31T00:00:00Z")
        daily_cutoff = utc("2018-07-01T00:00:00Z")
        latest, cursor = {}, 0
        deadline = time.monotonic() + _SNAPSHOT_READ_DEADLINE_SECONDS
        while True:
            if time.monotonic() > deadline:
                raise RuntimeError("AI snapshot history exceeds bounded read budget")
            try:
                page = self._query(
                    _snapshot_page_sql(),
                    _snapshot_page_args(cursor, at, cutoff, daily_cutoff),
                )
            except Exception as exc:
                if "no such table: ai_cycle_observations" in str(exc):
                    return []
                raise
            for payload in (row[1] for row in page):
                row = json.loads(payload)
                identity = (
                    row["indicator_id"],
                    row["series_id"],
                    row["source_id"],
                    row["period_start"],
                    row["period_end"],
                    row["methodology_version"],
                    row["cohort_version"],
                )
                current = latest.get(identity)
                if current is None:
                    if len(latest) >= _SNAPSHOT_MAX_ROWS:
                        raise RuntimeError("AI snapshot history exceeds bounded read budget")
                    latest[identity] = row
                elif vintage_rank(row) > vintage_rank(current):
                    latest[identity] = row
            if len(page) < _SNAPSHOT_PAGE_SIZE:
                return list(latest.values())
            cursor = int(page[-1][0])

    def read_source_statuses(self, as_of=None):
        try:
            rows = self._query(
                "SELECT payload FROM (SELECT payload, ROW_NUMBER() OVER (PARTITION BY json_extract(payload, '$.source_id') ORDER BY checked_at DESC, id DESC) AS rank FROM ai_cycle_source_status WHERE checked_at <= ?) WHERE rank=1",
                (utc(as_of),),
            )
        except Exception as exc:
            if "no such table: ai_cycle_source_status" in str(exc):
                return []
            raise
        return [json.loads(row[0]) for row in rows]

    def close(self):
        if self.connection is not None:
            self.connection.close()
