"""Daily ingestion and resumable bounded historical collection.

Examples: python -m scripts.ai_cycle --verify --sources vercel,gpu-rental
          python -m scripts.ai_cycle --record --database /tmp/ai-cycle.db
          python -m scripts.ai_cycle --record --backfill --start 2026-01-01
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .collectors import (
    SourceError,
    Transport,
    archive_raw,
    collect_source,
    now_iso,
    parse_disclosures,
    parse_opendesi,
    parse_ramp_curated,
)

SOURCES = (
    "openrouter",
    "vercel",
    "gpu-rental",
    "artificial-analysis",
    "sec",
    "eia",
    "vast",
    "noaa",
    "portkey",
    "ramp",
    "open-design-arena",
    "liquidcompute",
    "epoch",
    "issuer-disclosures",
    "lambda",
)
KEYS = ("OPENROUTER_API_KEY", "ARTIFICIAL_ANALYSIS_API_KEY", "SEC_USER_AGENT", "EIA_API_KEY", "VAST_API_KEY")
OPERATOR_FIELDS = (*KEYS, "RADON_AI_CYCLE_AA_BASKET")
HEALTH_SERVICE = "ai-cycle"
BACKFILL_HEALTH_SERVICE = "ai-cycle-backfill"
SOURCE_HISTORY_STARTS = {
    "sec": "2006-12-31",
    "noaa": "2018-07-01",
    "eia": "2019-01-01",
    "openrouter": "2025-01-01",
    "vercel": "2025-10-01",
    "gpu-rental": "2026-07-05",
    "ramp": "2025-01-01",
}
# A completed EIA week already streams for most of the 25s GET attempt
# (2026-10-15). The trailing backfill window is refetched every day because
# its end is yesterday, and a 40-day hourly GET cannot finish in two attempts
# (2026-12-30 radon-ai-cycle-backfill). Seven days matches the daily record.
EIA_BACKFILL_WINDOW_DAYS = 7
SOURCE_WINDOW_DAYS = {
    "openrouter": 7,
    "vercel": 90,
    "eia": EIA_BACKFILL_WINDOW_DAYS,
    "noaa": 90,
}


def windows(start, end, days=28):
    current, last = date.fromisoformat(start), date.fromisoformat(end)
    if current > last or not 1 <= days <= 90:
        raise ValueError("Invalid collection window")
    while current <= last:
        stop = min(current + timedelta(days=days - 1), last)
        yield current.isoformat(), stop.isoformat()
        current = stop + timedelta(days=1)


def _checkpoint_ranges(completed, source):
    """Inclusive date ranges already committed for ``source``.

    Malformed keys are ignored. Adjacent or overlapping keys merge so a later
    window cannot hide a hole in an earlier one.
    """
    ranges = []
    for key in completed or ():
        if not isinstance(key, str):
            continue
        source_id, sep, rest = key.partition(":")
        if sep != ":" or source_id != source:
            continue
        start_text, sep, end_text = rest.partition(":")
        if sep != ":":
            continue
        try:
            covered_start = date.fromisoformat(start_text)
            covered_end = date.fromisoformat(end_text)
        except ValueError:
            continue
        if covered_start <= covered_end:
            ranges.append((covered_start, covered_end))
    ranges.sort()
    merged = []
    for covered_start, covered_end in ranges:
        if merged and covered_start <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], covered_end))
        else:
            merged.append((covered_start, covered_end))
    return merged


def _uncovered_ranges(start, end, covered):
    """Dates in ``start``..``end`` that no checkpoint range already committed."""
    cursor = date.fromisoformat(start)
    last = date.fromisoformat(end)
    gaps = []
    for covered_start, covered_end in covered:
        if covered_end < cursor:
            continue
        if covered_start > last:
            break
        if covered_start > cursor:
            gaps.append((cursor, min(covered_start - timedelta(days=1), last)))
        cursor = max(cursor, covered_end + timedelta(days=1))
        if cursor > last:
            return gaps
    if cursor <= last:
        gaps.append((cursor, last))
    return gaps


def backfill_span_exceeds_budget(start, end, *, backfill):
    """True when one invocation would walk more than twenty years.

    The scheduled unit names the SEC history floor so checkpoint keys stay
    ``sec:2006-12-31:<yesterday>``. That span crossed 7305 days on
    2027-01-01. Rejecting it aborts the oneshot before the checkpoint and
    the per-source windows run. A start other than that floor still hits
    the day cap.
    """
    requested = date.fromisoformat(start)
    if (end - requested).days <= 7305:
        return False
    return not (backfill and requested == date.fromisoformat(SOURCE_HISTORY_STARTS["sec"]))


def source_windows(source, start, end, *, backfill, completed=()):
    """Return only windows the originating publisher can actually reconstruct."""
    if not backfill:
        return [(start, end)]
    floor = SOURCE_HISTORY_STARTS.get(source)
    if not floor:
        return []
    first = max(date.fromisoformat(start), date.fromisoformat(floor)).isoformat()
    if date.fromisoformat(first) > date.fromisoformat(end):
        return []
    if source in ("sec", "gpu-rental", "ramp"):
        return [(first, end)]
    if source == "eia":
        gaps = _uncovered_ranges(first, end, _checkpoint_ranges(completed, source))
        result = []
        for gap_start, gap_end in gaps:
            result.extend(windows(gap_start.isoformat(), gap_end.isoformat(), SOURCE_WINDOW_DAYS[source]))
        return result
    return list(windows(first, end, SOURCE_WINDOW_DAYS[source]))


def environment(env_file=None):
    result = {key: os.environ[key] for key in OPERATOR_FIELDS if os.environ.get(key)}
    if env_file:
        from dotenv import dotenv_values

        values = dotenv_values(env_file)
        for key in OPERATOR_FIELDS:
            if key not in result and values.get(key):
                result[key] = values[key]
    # The Profile credential store is the operator source of truth. Scheduled
    # collectors are separate processes, so they must read it explicitly
    # rather than relying on the FastAPI process's in-memory environment.
    if os.environ.get("RADON_SECRET_STORE_PATH"):
        from scripts.secret_store import SecretStore

        store = SecretStore()
        for key in OPERATOR_FIELDS:
            stored = store.get_secret(key)
            if stored:
                result[key] = stored
    return result


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true", help="Append observations to selected storage")
    mode.add_argument("--verify", action="store_true", help="Probe without database writes (default)")
    parser.add_argument("--database", help="Isolated SQLite path; omitted uses production only with --record")
    parser.add_argument("--archive", default=str(Path.home() / ".radon/ai-cycle/raw"))
    parser.add_argument("--env-file", help="Load only named provider keys; never print secrets")
    parser.add_argument("--sources", default=",".join(SOURCES))
    parser.add_argument("--start")
    parser.add_argument("--end", default=(datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat())
    parser.add_argument("--backfill", action="store_true")
    parser.add_argument(
        "--checkpoint", help="Resume completed source windows; only records successful committed windows"
    )
    parser.add_argument("--max-requests", type=int, default=100)
    parser.add_argument(
        "--basket",
        default="",
        help="Comma-separated verified AA model slugs; immutable across a cohort",
    )
    parser.add_argument("--import-disclosures", help="Verified issuer observations JSON")
    parser.add_argument(
        "--import-ramp",
        help="Explicit offline Ramp AI Index import; default fetches live publisher tables",
    )
    opendesi_mode = parser.add_mutually_exclusive_group()
    opendesi_mode.add_argument(
        "--import-opendesi", help="Explicit offline OpenDesign Arena HTML import; requires --opendesi-captured-at"
    )
    opendesi_mode.add_argument(
        "--live-opendesi", action="store_true", help="Fetch the live OpenDesign Arena page (the default)"
    )
    parser.add_argument("--opendesi-captured-at", help="Verified capture timestamp with timezone for offline HTML")
    parser.add_argument(
        "--persist-snapshot",
        action="store_true",
        help="Rebuild the compact API snapshot from stored observations without provider calls",
    )
    args = parser.parse_args(argv)
    if bool(args.import_opendesi) != bool(args.opendesi_captured_at):
        parser.error("--import-opendesi and --opendesi-captured-at must be supplied together")
    if args.opendesi_captured_at:
        try:
            captured = datetime.fromisoformat(args.opendesi_captured_at.replace("Z", "+00:00"))
            if captured.tzinfo is None or captured > datetime.now(timezone.utc):
                raise ValueError("Capture timestamp must have a timezone and cannot be in the future")
            args.opendesi_captured_at = captured.astimezone(timezone.utc).isoformat()
        except ValueError:
            parser.error("--opendesi-captured-at must be a valid, nonfuture timestamp with timezone")
    selected = args.sources.split(",")
    if args.persist_snapshot and not args.record:
        from .snapshot import persist_api_snapshot
        from .store import ObservationStore

        store = ObservationStore(args.database)
        store.initialize()
        persist_api_snapshot(store)
        imported = store.import_raw_archive(Path(args.archive))
        print(json.dumps({"mode": "persist-snapshot", "imported_raw": imported}))
        return 0
    if any(source not in SOURCES for source in selected):
        parser.error("Unknown source")
    if not 1 <= args.max_requests <= 400:
        parser.error("--max-requests must be 1..400")
    end = date.fromisoformat(args.end)
    if end >= datetime.now(timezone.utc).date():
        parser.error("--end must be a completed UTC date")
    start = args.start or (end - timedelta(days=6)).isoformat()
    if args.backfill and not args.start:
        parser.error("--backfill requires --start")
    if backfill_span_exceeds_budget(start, end, backfill=args.backfill):
        parser.error("Backfill is bounded to twenty years per invocation")
    if date.fromisoformat(start) > end:
        parser.error("--start must precede --end")
    if not args.backfill and (end - date.fromisoformat(start)).days > 89:
        parser.error("Use --backfill for windows longer than 90 days")
    transport = Transport(Path(args.archive), max_requests=args.max_requests)
    env = environment(args.env_file)
    basket = args.basket or env.get("RADON_AI_CYCLE_AA_BASKET", "")
    store = None
    if args.record:
        from .store import ObservationStore

        store = ObservationStore(args.database)
        store.initialize()
    checkpoint = Path(args.checkpoint) if args.checkpoint else None
    completed = set(json.loads(checkpoint.read_text())) if checkpoint and checkpoint.exists() else set()
    from scripts.db.hrana_http import HranaHttpError

    report, row_count, budget_exhausted = [], 0, False
    for source in selected:
        # Event-only disclosures have no provider check without an explicit import.
        # Preserve their last reviewed status and publication vintage on daily runs.
        if source == "issuer-disclosures" and not args.import_disclosures:
            continue
        for first, last in source_windows(
            source, start, args.end, backfill=args.backfill, completed=completed
        ):
            key = f"{source}:{first}:{last}"
            if key in completed:
                continue
            checked = now_iso()
            try:
                if source == "issuer-disclosures" and args.import_disclosures:
                    raw = Path(args.import_disclosures).read_bytes()
                    digest = archive_raw(Path(args.archive), raw)
                    rows = parse_disclosures(json.loads(raw), digest, checked)
                elif source == "ramp" and args.import_ramp:
                    ramp_path = Path(args.import_ramp)
                    raw = ramp_path.read_bytes()
                    digest = archive_raw(Path(args.archive), raw)
                    rows = parse_ramp_curated(json.loads(raw), digest, checked)
                elif source == "open-design-arena" and args.import_opendesi:
                    page = Path(args.import_opendesi)
                    raw = page.read_bytes()
                    digest = archive_raw(Path(args.archive), raw)
                    rows = parse_opendesi(
                        raw.decode("utf-8"), digest, checked, captured_at=args.opendesi_captured_at
                    )
                else:
                    effective_start = (
                        (end - timedelta(days=800)).isoformat() if source == "sec" and not args.start else first
                    )
                    rows = collect_source(
                        source,
                        transport,
                        effective_start,
                        last,
                        env=env,
                        basket=tuple(filter(None, basket.split(","))),
                        full_history=args.backfill,
                    )
                status = dict(
                    source_id=source,
                    status="available" if rows else "unavailable",
                    reason=f"{len(rows)} observations; source schema validated"
                    if rows
                    else "No observations in completed window",
                    checked_at=checked,
                )
                if store:
                    if source == "liquidcompute":
                        from .liquidcompute import persist_ticker

                        persist_ticker(store, rows)
                    else:
                        store.append_observations(rows)
                    completed.add(key)
                    if checkpoint:
                        checkpoint.parent.mkdir(parents=True, exist_ok=True)
                        temp = checkpoint.with_suffix(".tmp")
                        temp.write_text(json.dumps(sorted(completed)))
                        temp.replace(checkpoint)
                row_count += len(rows)
            except (SourceError, KeyError, TypeError, ValueError, OSError, HranaHttpError) as exc:
                if isinstance(exc, HranaHttpError):
                    # Driver text can include a host or SQL. Keep the status row fixed.
                    reason = "Observation persistence failed"
                    budget_exhausted = False
                    state = "error"
                else:
                    reason = (
                        str(exc) if isinstance(exc, SourceError) else "Source schema or local archive validation failed"
                    )
                    budget_exhausted = reason in (
                        "Per-run time budget exhausted",
                        "Per-run request budget exhausted",
                        "Local OpenRouter daily request reserve reached; retry tomorrow",
                    )
                    state = (
                        "restricted"
                        if "HTTP 401" in reason or "HTTP 403" in reason
                        else (
                            "error"
                            if "HTTP " in reason or "transport failed" in reason or "validation failed" in reason
                            else "unavailable"
                        )
                    )
                status = dict(source_id=source, status=state, reason=reason, checked_at=checked)
            if store:
                try:
                    store.record_source_status(status)
                except HranaHttpError:
                    print("[ai-cycle] source status write failed", file=sys.stderr)
            report.append({**status, "start": first, "end": last})
            if budget_exhausted:
                break
        if budget_exhausted:
            break
    if store:
        from .snapshot import persist_api_snapshot

        store.import_raw_archive(Path(args.archive))
        persist_api_snapshot(store)
    print(
        json.dumps(
            {
                "mode": "record" if args.record else "verify",
                "observations": row_count,
                "requests": transport.requests,
                "sources": report,
            },
            indent=2,
        )
    )
    return int(any(item["status"] == "error" for item in report))


def main(argv=None):
    import sys

    flags = list(sys.argv[1:] if argv is None else argv)
    backfill = "--backfill" in flags
    production = (
        ("--record" in flags or "--persist-snapshot" in flags)
        and not any(flag == "--database" or flag.startswith("--database=") for flag in flags)
        and not os.environ.get("RADON_AI_CYCLE_DB_PATH")
    )
    started = now_iso()
    try:
        code = _main(flags)
    except BaseException:
        if production:
            _write_health(
                backfill,
                "error",
                started,
                {"message": "Collection failed; inspect sanitized source statuses"},
            )
        raise
    if production:
        _write_health(
            backfill,
            "ok" if code == 0 else "error",
            started,
            None if code == 0 else {"message": "Enabled publisher collection failed; inspect source statuses"},
        )
    return code


def _write_health(backfill, state, started, error):
    """Best-effort heartbeat. A Turso timeout must not mask collection failure
    (2026-09-17 07:22Z radon-ai-cycle: archive import timed out, then this
    write also timed out and became the oneshot's raised error). Matches trin.
    """
    from scripts.db.hrana_http import write_service_health_http

    kwargs = dict(started_at=started, finished_at=now_iso(), error=error, timeout=8)
    try:
        if backfill:
            write_service_health_http(BACKFILL_HEALTH_SERVICE, state, **kwargs)
        else:
            write_service_health_http(HEALTH_SERVICE, state, **kwargs)
    except Exception as exc:  # noqa: BLE001 — heartbeat is telemetry
        print(f"[ai-cycle] service_health write failed: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
