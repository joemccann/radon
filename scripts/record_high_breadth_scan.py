#!/usr/bin/env python3
"""Descriptive TradingView SPX breadth variant; not exact StockCharts parity.

S5TH is published directly. Net highs/lows is explicitly normalized per
500, an unverified denominator. See docs/indicators/record-high-breadth-source-parity.md.
No historical analogues, all-time-high claims, or binary trading signals.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _SCRIPT_DIR.parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clients.tradingview_client import TradingViewClient
from db import writer
from db.service_cycle import service_cycle
from utils.atomic_io import atomic_save
from utils.market_calendar import last_completed_session_date

SERVICE = "record-high-breadth"
CACHE_PATH = _PROJECT_DIR / "data" / "record_high_breadth.json"
SYMBOLS = {"spx_close": "SP:SPX", "above_200_pct": "INDEX:S5TH",
           "new_highs": "INDEX:MAHP", "new_lows": "INDEX:MALP"}
NY = ZoneInfo("America/New_York")
MAX_BARS = 5000
COLLECTION_TIMEOUT = 180
NORMALIZATION_BASE = 500
# 18:15 ET is not provider finality. A one-session gap before this hour is a
# warning so the oneshot does not page. The 20:15 ET calendar is the retry
# that still fails if the expected session is missing.
PUBLICATION_LAG_DEADLINE_HOUR_ET = 20
# TradingView closes MAHP/MALP at 0.01 on some sessions and never at 0. Its
# meaning is undocumented, so the count stays missing, but the session is
# published and no retry can complete it.
PLACEHOLDER_COUNT = 0.01


def _number(value, *, count=False, percentage=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("breadth source must contain finite numeric closes")
    if value < 0 or (count and value != int(value)) or (percentage and value > 100):
        raise ValueError("breadth close has invalid count or percentage units")
    return int(value) if count else float(value)


def session_date(timestamp):
    """Keep the provider's session anchor while joining on New York dates."""
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or timestamp != int(timestamp):
        raise ValueError("invalid provider timestamp")
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone(NY).date().isoformat()


def normalize_source(payload, field, now, invalid_observations=None):
    if payload.get("symbol") != SYMBOLS[field] or payload.get("interval") != "1D":
        raise ValueError("unexpected breadth source identity or interval")
    bars = payload.get("bars")
    if not isinstance(bars, list) or not bars or len(bars) > MAX_BARS:
        raise ValueError("missing or oversized breadth history")
    today = now.astimezone(NY)
    rows = {}
    for bar in bars:
        day = session_date(bar["timestamp"])
        value = None
        try:
            value = _number(bar["close"], count=field in {"new_highs", "new_lows"},
                            percentage=field == "above_200_pct")
        except ValueError as exc:
            if invalid_observations is not None:
                raw = bar.get("close")
                invalid_observations.append({"date": day, "field": field,
                    "timestamp": int(bar["timestamp"]),
                    "raw_value": raw if isinstance(raw, (int, float)) and math.isfinite(raw) else repr(raw),
                    "reason": str(exc)})
        if day > today.date().isoformat():
            raise ValueError("future source session")
        # Conservative availability guard, not a claim of provider finality.
        if day == today.date().isoformat() and today.hour < 18:
            continue
        if day in rows:
            raise ValueError("duplicate source session")
        rows[day] = {"value": value, "timestamp": int(bar["timestamp"])}
    return rows


def build_output(sources, *, now):
    if now.tzinfo is None:
        raise ValueError("collection time must be timezone-aware")
    invalid_observations = []
    normalized = {key: normalize_source(sources[key], key, now, invalid_observations) for key in SYMBOLS}
    dates = sorted(set().union(*(set(rows) for rows in normalized.values())))
    series = []
    joined = []
    missing_sessions = []
    for day in dates:
        point = {"date": day}
        timestamps = {}
        missing = []
        for field, values in normalized.items():
            row = values.get(day)
            point[field] = row["value"] if row else None
            timestamps[field] = row["timestamp"] if row else None
            if row is None or row["value"] is None:
                missing.append(field)
        point["source_timestamps"] = timestamps
        point["net_high_low_per_500"] = (
            100.0 * (point["new_highs"] - point["new_lows"]) / NORMALIZATION_BASE
            if point["new_highs"] is not None and point["new_lows"] is not None else None
        )
        series.append(point)
        if missing:
            missing_sessions.append({"date": day, "fields": missing})
        else:
            joined.append(point)
    coverage = {}
    for field, rows in normalized.items():
        days = sorted(rows)
        coverage[field] = {"symbol": SYMBOLS[field], "first_date": days[0] if days else None,
                           "last_date": days[-1] if days else None,
                           "returned_count": len(sources[field]["bars"]),
                           "accepted_count": sum(row["value"] is not None for row in rows.values()),
                           "fetched_at": sources[field].get("fetched_at")}
    reference = {"spx_close": 7650.50, "above_200_pct": 52.0, "net_high_low_pct": -4.4}
    reference_point = next((point for point in joined if point["date"] == "2026-09-18"), None)
    observed = ({field: reference_point[field] for field in ("spx_close", "above_200_pct", "net_high_low_per_500")}
                if reference_point else None)
    parity_status = ("readings_match" if observed and observed["spx_close"] == reference["spx_close"]
                     and observed["above_200_pct"] == reference["above_200_pct"]
                     and observed["net_high_low_per_500"] == reference["net_high_low_pct"]
                     else "mismatch" if observed else "unavailable")
    expected = last_completed_session_date(now - timedelta(hours=2))
    lagging = not joined or joined[-1]["date"] < expected
    return {
        "degraded": lagging,
        "schema_version": 1, "scan_time": now.astimezone(timezone.utc).isoformat(),
        "data_date": joined[-1]["date"] if joined else None,
        "current": joined[-1] if joined else None, "series": series, "missing": not joined,
        "source": {"provider": "tradingview", "symbols": dict(SYMBOLS),
                   "history_complete": False, "denominator": NORMALIZATION_BASE,
                   "denominator_verified": False, "source_finality": "unverified",
                   "session_cutoff": "18:00 America/New_York", "coverage": coverage,
                   "latest_observed_date": dates[-1] if dates else None,
                   "expected_session_date": expected, "lagging": lagging,
                   "missing_sessions": missing_sessions,
                   "invalid_observations": invalid_observations,
                   "parity": {"status": parity_status, "reference_date": "2026-09-18",
                              "reference": reference, "tradingview": observed,
                              "count_universe_verified": False,
                              "receipt": "docs/indicators/record-high-breadth-source-probe.json"}},
    }


async def collect(client=None, *, now=None):
    client = client or TradingViewClient()
    now = now or datetime.now(timezone.utc)
    # Sequential calls avoid concurrent OAuth refresh and credential writes.
    sources = {}
    async with asyncio.timeout(COLLECTION_TIMEOUT):
        for field, symbol in SYMBOLS.items():
            sources[field] = await client.get_ohlcv(symbol, interval="1D", count=MAX_BARS)
    return build_output(sources, now=now)


def persist_result(payload):
    if payload["missing"]:
        raise RuntimeError("no aligned completed-session observations; retaining prior snapshot")
    complete_rows = [row for row in payload["series"] if all(row[field] is not None for field in SYMBOLS)]
    writer.upsert_record_high_breadth_rows(complete_rows, recorded_at=payload["scan_time"])
    writer.upsert_scan_snapshot(SERVICE, payload["scan_time"], payload)
    atomic_save(str(CACHE_PATH), payload)


def _previous_trading_session(date_iso):
    probe = datetime.fromisoformat(date_iso).replace(hour=9, minute=0, tzinfo=NY)
    return last_completed_session_date(probe)


def incomplete_session_message(payload):
    source = payload.get("source") or {}
    return (
        "latest expected session is incomplete; retained observations are degraded"
        f" (expected {source.get('expected_session_date')}, latest {payload.get('data_date')})"
    )


def single_session_publication_lag(payload):
    """True when the only gap is the session the 18:15 ET pass is too early to require."""
    if not payload.get("degraded"):
        return False
    source = payload.get("source") or {}
    expected = source.get("expected_session_date")
    latest = payload.get("data_date")
    scan_time = payload.get("scan_time")
    if not isinstance(expected, str) or not isinstance(latest, str) or not isinstance(scan_time, str):
        return False
    if latest != _previous_trading_session(expected):
        return False
    collected = datetime.fromisoformat(scan_time)
    if collected.tzinfo is None:
        return False
    return collected.astimezone(NY).hour < PUBLICATION_LAG_DEADLINE_HOUR_ET


def placeholder_count_gap(payload):
    """True when every session after the latest complete one was published and
    lacks only counts the provider closed at ``PLACEHOLDER_COUNT``."""
    source = payload.get("source") or {}
    day, latest = source.get("expected_session_date"), payload.get("data_date")
    if not payload.get("degraded") or not isinstance(day, str) or not isinstance(latest, str) or day <= latest:
        return False
    missing = {row["date"]: set(row["fields"]) for row in source.get("missing_sessions") or []}
    placeholders = {(row["date"], row["field"]) for row in source.get("invalid_observations") or []
                    if row["raw_value"] == PLACEHOLDER_COUNT}
    while day > latest:
        fields = missing.get(day)
        if not fields or any((day, field) not in placeholders for field in fields):
            return False
        day = _previous_trading_session(day)
    return True


def run(*, client=None):
    with service_cycle(SERVICE, market_hours_class="daily") as cycle:
        payload = asyncio.run(collect(client))
        persist_result(payload)
        cycle.finished_at = payload["scan_time"]
        if payload["degraded"]:
            message = incomplete_session_message(payload)
            placeholder = placeholder_count_gap(payload)
            if placeholder:
                message += "; provider published a 0.01 placeholder count"
            if placeholder or single_session_publication_lag(payload):
                cycle.warning = message
                print(f"[{SERVICE}] {message}", file=sys.stderr)
                return payload
            raise RuntimeError(message)
        return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        payload = run()
    except Exception as exc:
        print(f"[{SERVICE}] {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload))
    else:
        print(f"[{SERVICE}] {payload['data_date']}: {len(payload['series'])} sessions; parity {payload['source']['parity']['status']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
