#!/usr/bin/env python3
"""Cold-archive portfolio_snapshots older than the hot-retention window.

Tiered storage. Only the newest portfolio_snapshots row is ever read at
runtime (ORDER BY taken_at DESC LIMIT 1), but the full intraday history is
worth keeping. So: keep ~30 days live in Turso and move everything older into
append-only, gzip'd, monthly JSONL partitions
(``archive/portfolio_snapshots/YYYY-MM.jsonl.gz``), each uploaded to **Backblaze
B2** (S3-compatible via boto3), then deleted from Turso.

Production dependency: ``RADON_ARCHIVE_S3_*`` pointing at B2 bucket
``radon-archive`` (see root ``.env.example``). Cloudflare R2 is not used.
``radon-portfolio-archive.service`` fails closed without these vars.

Mirrors db_backup.py conventions: stdlib gzip, keyset paging + month-chunk
streaming (never ``list``/fetchall the fat table into memory), bounded stdlib
``service_health`` heartbeat (the libsql client is never used for liveness),
standalone oneshot whose real wall bound is the unit's ``TimeoutStartSec``.

Crash-safe ordering — a crash never loses a row:
  1. cutoff = now - RETENTION_DAYS. Rows are only ever inserted at "now", so
     nothing new ever lands < cutoff after this instant.
  2. Stream pages WHERE taken_at < cutoff (keyset), chunk by month with a
     bounded in-flight buffer (``batch_size`` rows max — never the full table).
  3. Merge each chunk into its monthly .jsonl.gz, deduped + sorted by
     taken_at, written atomically (temp + os.replace).
  4. Upload each touched partition off-box to B2 (REQUIRED unless
     --allow-delete-without-upload — emergency/dev only).
  5. Verify every streamed taken_at is present in its on-disk partition.
  6. DELETE FROM portfolio_snapshots WHERE taken_at < cutoff
     (``delete_portfolio_snapshots_before`` — batched, payload-free).

A crash after step 3 but before step 6 simply leaves the rows in BOTH places;
re-running re-archives them (dedup makes the merge a no-op) and proceeds.

``--delete-only`` skips steps 2–5 and only runs the Turso DELETE. Use when
monthly partitions are already on disk and verified on B2 (e.g. after an OOM
or timeout during the delete phase, or after a manual re-export). Assumes
archive already done — does not re-verify partitions.

Usage::

    archive_portfolio_snapshots.py [--retention-days 30] [--archive-dir DIR]
        [--batch-size 500] [--dry-run] [--no-delete] [--delete-only]
        [--allow-delete-without-upload]

Off-box upload is configured entirely via environment
(``RADON_ARCHIVE_S3_*`` → Backblaze B2); see ``s3_config_from_env``.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

SERVICE_NAME = "portfolio-archive"
RETENTION_DAYS = 30
BATCH_SIZE = 500
TURSO_TIMEOUT = 10
SUMMARY_CAP = 300

DEFAULT_ARCHIVE_DIR = Path(
    os.environ.get(
        "RADON_ARCHIVE_DIR",
        "/home/radon/radon-cloud/archive/portfolio_snapshots",
    )
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# Pure helpers (unit-tested in scripts/tests/test_archive_portfolio_snapshots.py)
def compute_cutoff_iso(now: datetime, retention_days: int) -> str:
    """ISO timestamp ``retention_days`` before ``now``, in the ``taken_at``
    format (``YYYY-MM-DDTHH:MM:SS.ffffffZ``) so the string compare against the
    TEXT PK is a correct chronological range."""
    cutoff = now.astimezone(timezone.utc) - timedelta(days=retention_days)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def month_key(taken_at: str) -> str:
    """``2026-05`` partition key from a ``taken_at`` timestamp string."""
    return taken_at[:7]


def group_by_month(rows: Iterable[tuple[str, str]]) -> dict[str, list[tuple[str, str]]]:
    """Group ``(taken_at, payload)`` rows by ``YYYY-MM``."""
    grouped: dict[str, list[tuple[str, str]]] = {}
    for taken_at, payload in rows:
        grouped.setdefault(month_key(taken_at), []).append((taken_at, payload))
    return grouped


def stream_month_chunks(
    rows: Iterable[tuple[str, str]],
    max_chunk: int,
) -> Iterator[tuple[str, list[tuple[str, str]]]]:
    """Yield ``(YYYY-MM, rows_chunk)`` from ASC-sorted ``(taken_at, payload)``.

    Chunks break on month boundary or when ``max_chunk`` is reached so callers
    never hold more than ``max_chunk`` fat rows in memory. Input must be
    ordered by ``taken_at`` ascending (keyset page order).
    """
    if max_chunk < 1:
        raise ValueError("max_chunk must be >= 1")
    current_month: str | None = None
    chunk: list[tuple[str, str]] = []
    for taken_at, payload in rows:
        mk = month_key(taken_at)
        if current_month is not None and (mk != current_month or len(chunk) >= max_chunk):
            yield current_month, chunk
            chunk = []
        current_month = mk
        chunk.append((taken_at, payload))
    if current_month is not None and chunk:
        yield current_month, chunk


def _payload_to_jsonable(payload: str) -> Any:
    """Embed the stored payload as parsed JSON for a clean, queryable archive;
    fall back to the raw string if it isn't valid JSON (lossless either way)."""
    try:
        return json.loads(payload)
    except (TypeError, ValueError):
        return payload


def rows_to_jsonl_bytes(rows: Iterable[tuple[str, str]]) -> bytes:
    """Serialize ``(taken_at, payload)`` rows to newline-delimited JSON bytes,
    one object per line: ``{"taken_at": ..., "payload": <parsed>}``."""
    buf = io.StringIO()
    for taken_at, payload in rows:
        json.dump({"taken_at": taken_at, "payload": _payload_to_jsonable(payload)}, buf)
        buf.write("\n")
    return buf.getvalue().encode("utf-8")


def read_partition_rows(path: Path) -> dict[str, str]:
    """Read an existing ``.jsonl.gz`` partition into ``{taken_at: line_json}``.

    Returns the raw JSON text per row keyed by taken_at, so a merge can dedup
    by key without re-parsing payloads. Missing file -> empty dict.
    """
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                taken_at = json.loads(line)["taken_at"]
            except (ValueError, KeyError, TypeError):
                continue
            out[taken_at] = line
    return out


def merge_partition_bytes(existing: dict[str, str], new_rows: Iterable[tuple[str, str]]) -> bytes:
    """Merge ``new_rows`` into an existing ``{taken_at: line}`` map (new rows
    win on conflict), returning gzip-ready, taken_at-sorted JSONL bytes."""
    merged = dict(existing)
    for taken_at, payload in new_rows:
        line = json.dumps(
            {"taken_at": taken_at, "payload": _payload_to_jsonable(payload)}
        )
        merged[taken_at] = line
    ordered = "\n".join(merged[k] for k in sorted(merged))
    return (ordered + "\n").encode("utf-8") if ordered else b""


def s3_config_from_env(env: dict[str, str] | None = None) -> dict[str, str] | None:
    """Off-box object-storage config from ``RADON_ARCHIVE_S3_*``.

    Returns ``None`` when the required keys are absent (upload disabled).
    Required: ENDPOINT, BUCKET, ACCESS_KEY_ID, SECRET_ACCESS_KEY.
    Optional: REGION (default ``auto`` for R2), PREFIX (default
    ``portfolio_snapshots/``).
    """
    env = env if env is not None else dict(os.environ)
    required = {
        "endpoint_url": env.get("RADON_ARCHIVE_S3_ENDPOINT", ""),
        "bucket": env.get("RADON_ARCHIVE_S3_BUCKET", ""),
        "access_key": env.get("RADON_ARCHIVE_S3_ACCESS_KEY_ID", ""),
        "secret_key": env.get("RADON_ARCHIVE_S3_SECRET_ACCESS_KEY", ""),
    }
    if not all(required.values()):
        return None
    # B2 console often copies host-only; boto3 requires a scheme.
    ep = required["endpoint_url"].strip()
    if ep and not ep.startswith(("http://", "https://")):
        required["endpoint_url"] = "https://" + ep
    required["region"] = env.get("RADON_ARCHIVE_S3_REGION", "auto")
    required["prefix"] = env.get("RADON_ARCHIVE_S3_PREFIX", "portfolio_snapshots/")
    return required


# Side-effecting layer (DB / disk / S3) — integration-tested with mocks
def fetch_archivable_rows(db, cutoff: str, batch_size: int) -> Iterator[tuple[str, str]]:
    """Yield ``(taken_at, payload)`` for rows with ``taken_at < cutoff`` in
    bounded, keyset-paginated pages (no OFFSET drift, no fat fetchall)."""
    last = ""
    while True:
        page = _fetch_rows(
            db.execute(
                """
                SELECT taken_at, payload FROM portfolio_snapshots
                WHERE taken_at < ? AND taken_at > ?
                ORDER BY taken_at ASC LIMIT ?
                """,
                (cutoff, last, batch_size),
            )
        )
        if not page:
            return
        for taken_at, payload in page:
            yield taken_at, payload
        last = page[-1][0]
        if len(page) < batch_size:
            return


def _fetch_rows(result) -> list:
    rows = getattr(result, "rows", None)
    if rows is not None:
        return list(rows)
    return result.fetchall()


def write_partition_atomic(path: Path, data: bytes) -> None:
    """Atomically write gzip'd ``data`` to ``path`` (temp + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def _s3_client(cfg: dict[str, str]):
    import boto3  # lazy: unit tests and disk-only runs never import it

    return boto3.client(
        "s3",
        endpoint_url=cfg["endpoint_url"],
        aws_access_key_id=cfg["access_key"],
        aws_secret_access_key=cfg["secret_key"],
        region_name=cfg["region"],
    )


def upload_partition(path: Path, key: str, cfg: dict[str, str]) -> None:
    """Upload one partition file to S3-compatible storage (lazy boto3)."""
    _s3_client(cfg).upload_file(str(path), cfg["bucket"], key)


def download_partition(path: Path, key: str, cfg: dict[str, str]) -> bool:
    """Fetch the remote partition object into ``path``.

    Returns ``False`` when the key does not exist (a fresh month). Any other
    failure raises: the remote object may be the only copy of rows already
    pruned from Turso, so a partition that cannot be read is never overwritten.
    """
    from botocore.exceptions import ClientError

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".remote")
    try:
        _s3_client(cfg).download_file(cfg["bucket"], key, str(tmp))
    except ClientError as exc:
        tmp.unlink(missing_ok=True)
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise
    os.replace(tmp, path)
    return True


# service_health heartbeat — bounded stdlib libSQL HTTP pipeline (no libsql)
_UPSERT_SQL = (
    "INSERT INTO service_health (service, state, last_attempt_started_at, "
    "last_attempt_finished_at, last_error, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(service) DO UPDATE SET state = excluded.state, "
    "last_attempt_started_at = COALESCE(excluded.last_attempt_started_at, service_health.last_attempt_started_at), "
    "last_attempt_finished_at = COALESCE(excluded.last_attempt_finished_at, service_health.last_attempt_finished_at), "
    "last_error = excluded.last_error, "
    "updated_at = excluded.updated_at"
)


def _http_url_from_libsql(url: str) -> str:
    if url.startswith("libsql://"):
        return "https://" + url[len("libsql://") :]
    if url.startswith("wss://"):
        return "https://" + url[len("wss://") :]
    return url


def _hrana_arg(value):
    return {"type": "null"} if value is None else {"type": "text", "value": value}


def write_service_health(state: str, detail: dict | None, started_at: str) -> None:
    db_url = os.environ.get("TURSO_DB_URL", "")
    token = os.environ.get("TURSO_AUTH_TOKEN", "")
    origin = _http_url_from_libsql(db_url)
    if not origin or not token:
        return
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(
        {
            "requests": [
                {
                    "type": "execute",
                    "stmt": {
                        "sql": _UPSERT_SQL,
                        "args": [
                            _hrana_arg(SERVICE_NAME),
                            _hrana_arg(state),
                            _hrana_arg(started_at),
                            _hrana_arg(now),
                            _hrana_arg(json.dumps(detail) if detail else None),
                            _hrana_arg(now),
                        ],
                    },
                },
                {"type": "close"},
            ]
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        origin.rstrip("/") + "/v2/pipeline",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    try:
        with urllib.request.urlopen(req, timeout=TURSO_TIMEOUT) as resp:
            resp.read(1_048_576)
    except Exception as exc:  # liveness write must never crash the archive run
        print(f"  service_health heartbeat failed: {exc}", file=sys.stderr)


def _require_delete_safety(
    s3_cfg: dict[str, str] | None,
    allow_delete_without_upload: bool,
) -> None:
    if s3_cfg is None and not allow_delete_without_upload:
        raise RuntimeError(
            "refusing to delete: off-box upload not configured "
            "(set RADON_ARCHIVE_S3_* or pass --allow-delete-without-upload)"
        )


_TAKEN_AT_PREFIX = '{"taken_at": "'


class _UnsortedPartition(Exception):
    """Existing partition is not taken_at-sorted; caller falls back to a full load."""


def _taken_at_from_line(line: str) -> str | None:
    """Read ``taken_at`` without parsing the fat payload object."""
    if line.startswith(_TAKEN_AT_PREFIX):
        end = line.find('"', len(_TAKEN_AT_PREFIX))
        if end > len(_TAKEN_AT_PREFIX):
            return line[len(_TAKEN_AT_PREFIX):end]
    try:
        taken_at = json.loads(line)["taken_at"]
    except (ValueError, KeyError, TypeError):
        return None
    return taken_at if isinstance(taken_at, str) else None


def _iter_partition_lines(path: Path) -> Iterator[tuple[str, str]]:
    """Yield ``(taken_at, line)`` from a gzip JSONL partition, one line at a time."""
    if not path.exists():
        return
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            taken_at = _taken_at_from_line(line)
            if taken_at is None:
                continue
            yield taken_at, line


def _encode_row_line(taken_at: str, payload: str) -> bytes:
    line = json.dumps(
        {"taken_at": taken_at, "payload": _payload_to_jsonable(payload)}
    )
    return (line + "\n").encode("utf-8")


def _collapsed_existing(path: Path) -> Iterator[tuple[str, str]]:
    """Yield existing lines in order, keeping the last line of a duplicate key.

    Matches ``read_partition_rows`` (later line overwrites). Raises
    ``_UnsortedPartition`` when a key goes backwards.
    """
    prev: tuple[str, str] | None = None
    for item in _iter_partition_lines(path):
        if prev is not None and item[0] < prev[0]:
            raise _UnsortedPartition
        if prev is not None and prev[0] != item[0]:
            yield prev
        prev = item
    if prev is not None:
        yield prev


def _stream_merge_partition(
    path: Path,
    tmp: Path,
    new_by_key: dict[str, str],
) -> None:
    """Write a taken_at-sorted merge of ``path`` and ``new_by_key`` to ``tmp``.

    Holds one existing line plus the bounded new chunk. New rows win on
    conflict. Raises ``_UnsortedPartition`` if ``path`` is not sorted.
    """
    new_keys = sorted(new_by_key)
    existing = _collapsed_existing(path)
    try:
        cur = next(existing, None)
        index = 0
        with gzip.open(tmp, "wb") as out:
            while cur is not None or index < len(new_keys):
                if cur is None or (index < len(new_keys) and new_keys[index] <= cur[0]):
                    key = new_keys[index]
                    out.write(_encode_row_line(key, new_by_key[key]))
                    if cur is not None and cur[0] == key:
                        cur = next(existing, None)
                    index += 1
                else:
                    out.write((cur[1] + "\n").encode("utf-8"))
                    cur = next(existing, None)
    finally:
        existing.close()


def merge_chunk_into_partition(path: Path, chunk: list[tuple[str, str]]) -> None:
    """Merge ``chunk`` into ``path`` without residenting the existing partition.

    A partition this writer produced is taken_at-sorted, so the hot path is a
    streaming merge. An unsorted file falls back to the in-memory merge so a
    hand-edited partition still dedups.
    """
    new_by_key: dict[str, str] = {}
    for taken_at, payload in chunk:
        new_by_key[taken_at] = payload
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        try:
            _stream_merge_partition(path, tmp, new_by_key)
        except _UnsortedPartition:
            tmp.unlink(missing_ok=True)
            write_partition_atomic(path, merge_partition_bytes(read_partition_rows(path), chunk))
            return
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _missing_partition_keys(path: Path, wanted: set[str]) -> set[str]:
    """Return wanted keys absent from ``path``, scanning one line at a time."""
    missing = set(wanted)
    if not missing or not path.exists():
        return missing
    lines = _iter_partition_lines(path)
    try:
        for taken_at, _line in lines:
            missing.discard(taken_at)
            if not missing:
                break
    finally:
        lines.close()
    return missing


def _partition_key(month: str, s3_cfg: dict[str, str]) -> str:
    return s3_cfg["prefix"].lstrip("/") + f"{month}.jsonl.gz"


def _write_and_verify_chunk(
    archive_dir: Path,
    month: str,
    chunk: list[tuple[str, str]],
    s3_cfg: dict[str, str] | None = None,
) -> Path:
    """Merge ``chunk`` into the month partition and verify keys on disk.

    Returns the partition path. Upload is deferred until the month is fully
    flushed so B2 receives the complete merge (not a partial mid-month chunk).
    The merge streams the existing gzip partition; it does not load it.

    A month whose local partition is absent is seeded from the remote object
    first: the host-local archive directory is ephemeral across deploys, and
    the earlier rows of that month are already deleted from Turso, so a merge
    into an empty file would upload a partial month over the only full copy.
    """
    path = archive_dir / f"{month}.jsonl.gz"
    if s3_cfg is not None and not path.exists():
        download_partition(path, _partition_key(month, s3_cfg), s3_cfg)
    merge_chunk_into_partition(path, chunk)
    missing = _missing_partition_keys(path, {ta for ta, _ in chunk})
    if missing:
        raise RuntimeError(
            f"archive verify failed for {month}: {len(missing)} rows missing on disk"
        )
    return path


def _upload_month(
    archive_dir: Path,
    month: str,
    s3_cfg: dict[str, str],
) -> None:
    path = archive_dir / f"{month}.jsonl.gz"
    upload_partition(path, _partition_key(month, s3_cfg), s3_cfg)


def run_archive(
    db,
    *,
    cutoff: str,
    archive_dir: Path,
    batch_size: int,
    s3_cfg: dict[str, str] | None,
    do_delete: bool,
    allow_delete_without_upload: bool,
    delete_fn,
    delete_only: bool = False,
) -> dict:
    """Archive + (optionally) delete rows older than ``cutoff``. Returns a
    summary dict. ``delete_fn(cutoff) -> int`` performs the Turso DELETE.

    Streams archivable rows in bounded month chunks (never materializes the
    full fat table). ``delete_only=True`` skips export/upload/verify and only
    runs the DELETE — operator asserts archive is already on disk + B2.
    """
    if delete_only:
        if not do_delete:
            return {
                "archived": 0,
                "months": [],
                "uploaded": 0,
                "deleted": 0,
                "delete_only": True,
            }
        _require_delete_safety(s3_cfg, allow_delete_without_upload)
        deleted = delete_fn(cutoff)
        return {
            "archived": 0,
            "months": [],
            "uploaded": 0,
            "deleted": deleted,
            "delete_only": True,
        }

    archived = 0
    months_written: list[str] = []
    months_seen: set[str] = set()
    uploaded = 0
    prev_month: str | None = None

    for month, chunk in stream_month_chunks(
        fetch_archivable_rows(db, cutoff, batch_size),
        max_chunk=batch_size,
    ):
        # Upload the previous month only after its last chunk is on disk.
        if prev_month is not None and month != prev_month:
            if s3_cfg is not None:
                _upload_month(archive_dir, prev_month, s3_cfg)
                uploaded += 1
        _write_and_verify_chunk(archive_dir, month, chunk, s3_cfg)
        archived += len(chunk)
        if month not in months_seen:
            months_seen.add(month)
            months_written.append(month)
        prev_month = month

    if prev_month is not None and s3_cfg is not None:
        _upload_month(archive_dir, prev_month, s3_cfg)
        uploaded += 1

    if archived == 0:
        return {"archived": 0, "months": [], "uploaded": 0, "deleted": 0}

    if not do_delete:
        return {
            "archived": archived,
            "months": months_written,
            "uploaded": uploaded,
            "deleted": 0,
        }

    _require_delete_safety(s3_cfg, allow_delete_without_upload)
    deleted = delete_fn(cutoff)
    return {
        "archived": archived,
        "months": months_written,
        "uploaded": uploaded,
        "deleted": deleted,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retention-days", type=int, default=RETENTION_DAYS)
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    parser.add_argument("--dry-run", action="store_true", help="report what would be archived; touch nothing")
    parser.add_argument("--no-delete", action="store_true", help="archive + upload but keep rows in Turso")
    parser.add_argument(
        "--delete-only",
        action="store_true",
        help=(
            "skip re-export/upload; only run Turso DELETE for rows older than "
            "cutoff. Use when monthly partitions are already on disk and B2 "
            "(catch-up after OOM/timeout during delete phase)."
        ),
    )
    parser.add_argument("--allow-delete-without-upload", action="store_true")
    args = parser.parse_args(argv)
    if args.delete_only and args.no_delete:
        parser.error("--delete-only and --no-delete are mutually exclusive")

    sys.path.insert(0, str(REPO_ROOT))
    started_at = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    cutoff = compute_cutoff_iso(datetime.now(timezone.utc), args.retention_days)

    from scripts.db.client import get_db
    from scripts.db.writer import delete_portfolio_snapshots_before

    db = get_db()

    if args.dry_run:
        # Cheap indexed aggregate — never materialize the (fat) payloads.
        counts = _fetch_rows(
            db.execute(
                """
                SELECT substr(taken_at, 1, 7) AS m, COUNT(*)
                FROM portfolio_snapshots WHERE taken_at < ?
                GROUP BY m ORDER BY m
                """,
                (cutoff,),
            )
        )
        months = {m: c for m, c in counts}
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "cutoff": cutoff,
                    "archivable": sum(months.values()),
                    "months": months,
                    "s3_configured": s3_config_from_env() is not None,
                },
                indent=2,
            )
        )
        return 0

    try:
        summary = run_archive(
            db,
            cutoff=cutoff,
            archive_dir=args.archive_dir,
            batch_size=args.batch_size,
            s3_cfg=s3_config_from_env(),
            do_delete=not args.no_delete,
            allow_delete_without_upload=args.allow_delete_without_upload,
            delete_fn=delete_portfolio_snapshots_before,
            delete_only=args.delete_only,
        )
    except Exception as exc:
        detail = {"cutoff": cutoff, "error": str(exc)[:SUMMARY_CAP]}
        write_service_health("error", detail, started_at)
        print(json.dumps({"ok": False, **detail}), file=sys.stderr)
        raise

    summary["cutoff"] = cutoff
    summary["elapsed_s"] = round(time.monotonic() - t0, 2)
    write_service_health("ok", summary, started_at)
    print(json.dumps({"ok": True, **summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
