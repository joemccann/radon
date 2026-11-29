#!/usr/bin/env python3
"""Re-resolve held MarketDesk articles whose publisher is unknown.

Dry-run by default. Prints how many held rows would move off publisher
unknown, and which evidence layer would name the firm. ``--apply`` writes
that publisher and returns the row to pending so the next cycle re-admits
it. Do not pass ``--apply`` against production until an operator approves.

    python3 scripts/research/backfill_publisher_unknown.py
    python3 scripts/research/backfill_publisher_unknown.py --input held.json
    python3 scripts/research/backfill_publisher_unknown.py --apply

The database read is the held ``publisher_unknown`` ledger only. Stored
publisher ``unknown`` is not treated as evidence. Title, library folders,
filename and a saved excerpt are.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research import identify  # noqa: E402
from research.marketdesk_filter import _metadata  # noqa: E402

FETCH_SQL = (
    "SELECT a.article_id, a.title, a.publisher, a.folders_json, a.file_name, a.reason_code, "
    "json_extract(o.context_json, '$.excerpt') "
    "FROM marketdesk_articles a "
    "LEFT JOIN research_outcomes o ON o.work_key = 'marketdesk:' || a.article_id "
    "WHERE a.status = 'held' "
    "AND (a.reason_code = 'PUBLISHER_UNKNOWN' OR lower(coalesce(a.publisher, '')) = 'unknown') "
    "ORDER BY a.updated_at, a.article_id LIMIT 2000"
)
UPDATE_SQL = (
    "UPDATE marketdesk_articles SET publisher=?, status='pending', reason_code=NULL, attempts=0, "
    "last_error=NULL, updated_at=? WHERE article_id=? AND status='held' "
    "AND (reason_code='PUBLISHER_UNKNOWN' OR lower(coalesce(publisher, ''))='unknown')"
)
_NOT_EVIDENCE = {"unknown", "unidentified", "unverified", "none", "null"}


def _folders(row) -> list:
    raw = row.get("folders")
    if raw is None and row.get("folders_json"):
        try:
            raw = json.loads(row.get("folders_json") or "[]")
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str)]


def _pdf_name(value, fallback):
    name = str(value or fallback or "note").strip() or "note"
    return name if name.casefold().endswith(".pdf") else name + ".pdf"


def classify(row: dict) -> dict:
    """Re-resolve one held row. Does not write."""
    title = str(row.get("title") or row.get("file_name") or row.get("article_id") or "").strip()
    meta = _metadata(str(row.get("article_id") or "held"), title, _folders(row))
    meta["title"] = title
    meta["name"] = _pdf_name(row.get("file_name"), title)
    institution = row.get("institution")
    if isinstance(institution, str) and institution.strip() and institution.strip().casefold() not in _NOT_EVIDENCE:
        meta["institution"] = institution.strip()
    sender = row.get("sender")
    if isinstance(sender, str) and sender.strip():
        meta["sender"] = sender.strip()
    excerpt = row.get("excerpt") if isinstance(row.get("excerpt"), str) else ""
    ident = identify.identify({1: excerpt or title}, meta, "2026-11-28")
    old = " ".join(str(row.get("publisher") or "unknown").split()) or "unknown"
    return {"article_id": str(row.get("article_id") or ""), "title": title, "old": old,
            "new": ident.publisher, "layer": ident.publisher_source}


def plan(rows) -> dict:
    """Counts only. ``changes`` includes every row; ``action`` is resolve, still_unknown or unchanged."""
    changes = []
    still = unchanged = 0
    for row in rows or []:
        item = classify(row if isinstance(row, dict) else {})
        old_key = " ".join(item["old"].casefold().split())
        new_key = " ".join(str(item["new"]).casefold().split())
        if item["new"] == "unknown":
            item["action"] = "still_unknown"
            still += 1
        elif old_key == new_key and old_key not in _NOT_EVIDENCE:
            item["action"] = "unchanged"
            unchanged += 1
        else:
            item["action"] = "resolve"
        changes.append(item)
    return {"held": len(changes), "would_resolve": sum(item["action"] == "resolve" for item in changes),
            "still_unknown": still, "unchanged": unchanged, "changes": changes}


def render(result, *, apply=False) -> str:
    lines = [f"mode={'apply' if apply else 'dry-run'}",
             f"held={result['held']}", f"would_resolve={result['would_resolve']}",
             f"still_unknown={result['still_unknown']}", f"unchanged={result['unchanged']}"]
    for item in result["changes"]:
        if item["action"] == "unchanged":
            continue
        verb = "RESOLVE" if item["action"] == "resolve" else "UNKNOWN"
        lines.append(f"{verb}\t{item['article_id']}\t{item['old']}\t{item['new']}\t{item['layer']}\t{item['title']}")
    return "\n".join(lines)


def row_from_sql(row) -> dict:
    article_id, title, publisher, folders_json, file_name, reason_code, excerpt = row
    return {"article_id": article_id, "title": title, "publisher": publisher, "folders_json": folders_json,
            "file_name": file_name, "reason_code": reason_code, "excerpt": excerpt}


def fetch_held(*, execute=None) -> list:
    if execute is None:
        from api.db_http import hrana_execute as execute
    return [row_from_sql(row) for row in execute(FETCH_SQL, ())]


def apply_updates(changes, *, execute=None, now=None) -> int:
    """Write resolved publishers and requeue those rows. No other rows are touched."""
    if execute is None:
        from api.db_http import hrana_execute as execute
    stamp = now or datetime.now(timezone.utc).isoformat()
    wrote = 0
    for item in changes:
        if item.get("action") != "resolve" or not item.get("article_id") or item.get("new") in (None, "unknown"):
            continue
        execute(UPDATE_SQL, (item["new"], stamp, item["article_id"]))
        wrote += 1
    return wrote


def load_input(path: str) -> list:
    payload = json.loads(Path(path).read_text())
    if not isinstance(payload, list):
        raise SystemExit("input must be a JSON list of article rows")
    return payload


def main(argv=None, *, fetch=None, write=None, stdout=None) -> dict:
    parser = argparse.ArgumentParser(description="Re-resolve held publisher-unknown MarketDesk articles")
    parser.add_argument("--apply", action="store_true",
                        help="write the canonical publisher and requeue the row to pending")
    parser.add_argument("--input", help="JSON list of rows; skips the database")
    args = parser.parse_args(argv)
    rows = load_input(args.input) if args.input else (fetch or fetch_held)()
    result = plan(rows)
    text = render(result, apply=args.apply)
    (stdout or sys.stdout).write(text + "\n")
    if args.apply:
        (write or apply_updates)(result["changes"])
    return result


if __name__ == "__main__":
    main()
