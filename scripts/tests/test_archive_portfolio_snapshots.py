"""Unit + integration tests for the portfolio_snapshots cold-archive pipeline."""
from __future__ import annotations

import gzip
import json
import sqlite3
import sys
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import archive_portfolio_snapshots as arch  # noqa: E402


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------
def test_compute_cutoff_iso_format_and_value():
    now = datetime(2026, 6, 28, 12, 0, 0, tzinfo=timezone.utc)
    cutoff = arch.compute_cutoff_iso(now, 30)
    assert cutoff == "2026-05-29T12:00:00.000000Z"
    # Lexicographically comparable with taken_at-style strings.
    assert "2026-05-03T06:10:41.235168Z" < cutoff
    assert "2026-06-10T00:00:00.000000Z" > cutoff


def test_month_key():
    assert arch.month_key("2026-05-03T06:10:41.235168Z") == "2026-05"


def test_group_by_month():
    rows = [
        ("2026-05-03T00:00:00Z", "{}"),
        ("2026-05-09T00:00:00Z", "{}"),
        ("2026-06-01T00:00:00Z", "{}"),
    ]
    grouped = arch.group_by_month(rows)
    assert set(grouped) == {"2026-05", "2026-06"}
    assert len(grouped["2026-05"]) == 2
    assert len(grouped["2026-06"]) == 1


def test_stream_month_chunks_breaks_on_month_and_max_chunk():
    """ASC rows yield (month, chunk) without ever holding more than max_chunk."""
    rows = [
        ("2026-05-01T00:00:00Z", "a"),
        ("2026-05-02T00:00:00Z", "b"),
        ("2026-05-03T00:00:00Z", "c"),
        ("2026-06-01T00:00:00Z", "d"),
        ("2026-06-02T00:00:00Z", "e"),
    ]
    chunks = list(arch.stream_month_chunks(rows, max_chunk=2))
    assert chunks == [
        ("2026-05", [("2026-05-01T00:00:00Z", "a"), ("2026-05-02T00:00:00Z", "b")]),
        ("2026-05", [("2026-05-03T00:00:00Z", "c")]),
        ("2026-06", [("2026-06-01T00:00:00Z", "d"), ("2026-06-02T00:00:00Z", "e")]),
    ]
    assert all(len(chunk) <= 2 for _, chunk in chunks)


def test_stream_month_chunks_empty():
    assert list(arch.stream_month_chunks([], max_chunk=10)) == []


def test_stream_month_chunks_single_row():
    rows = [("2026-05-01T00:00:00Z", "{}")]
    assert list(arch.stream_month_chunks(rows, max_chunk=500)) == [
        ("2026-05", [("2026-05-01T00:00:00Z", "{}")]),
    ]


def test_rows_to_jsonl_bytes_parses_payload():
    rows = [("2026-05-03T00:00:00Z", '{"nav": 100}')]
    out = arch.rows_to_jsonl_bytes(rows).decode()
    obj = json.loads(out.strip())
    assert obj["taken_at"] == "2026-05-03T00:00:00Z"
    assert obj["payload"] == {"nav": 100}


def test_rows_to_jsonl_bytes_raw_fallback_for_bad_json():
    rows = [("2026-05-03T00:00:00Z", "not json")]
    obj = json.loads(arch.rows_to_jsonl_bytes(rows).decode().strip())
    assert obj["payload"] == "not json"


def test_partition_roundtrip(tmp_path):
    path = tmp_path / "2026-05.jsonl.gz"
    data = arch.rows_to_jsonl_bytes([("2026-05-03T00:00:00Z", '{"a": 1}')])
    arch.write_partition_atomic(path, data)
    assert path.exists()
    rows = arch.read_partition_rows(path)
    assert set(rows) == {"2026-05-03T00:00:00Z"}


def test_read_partition_missing_file_is_empty(tmp_path):
    assert arch.read_partition_rows(tmp_path / "nope.jsonl.gz") == {}


def test_merge_partition_dedups_and_sorts():
    existing = {
        "2026-05-09T00:00:00Z": json.dumps({"taken_at": "2026-05-09T00:00:00Z", "payload": {"old": 1}}),
    }
    new_rows = [
        ("2026-05-03T00:00:00Z", '{"new": 2}'),
        ("2026-05-09T00:00:00Z", '{"new": 3}'),  # conflict: new wins
    ]
    merged = arch.merge_partition_bytes(existing, new_rows).decode()
    lines = [json.loads(l) for l in merged.strip().split("\n")]
    # Sorted by taken_at.
    assert [l["taken_at"] for l in lines] == ["2026-05-03T00:00:00Z", "2026-05-09T00:00:00Z"]
    # New row won the conflict.
    assert lines[1]["payload"] == {"new": 3}


def test_merge_partition_empty():
    assert arch.merge_partition_bytes({}, []) == b""


def test_s3_config_none_when_missing():
    assert arch.s3_config_from_env({}) is None
    assert arch.s3_config_from_env({"RADON_ARCHIVE_S3_ENDPOINT": "x"}) is None


def test_s3_config_complete_with_defaults():
    cfg = arch.s3_config_from_env(
        {
            "RADON_ARCHIVE_S3_ENDPOINT": "https://acct.r2.cloudflarestorage.com",
            "RADON_ARCHIVE_S3_BUCKET": "radon-archive",
            "RADON_ARCHIVE_S3_ACCESS_KEY_ID": "AK",
            "RADON_ARCHIVE_S3_SECRET_ACCESS_KEY": "SK",
        }
    )
    assert cfg["bucket"] == "radon-archive"
    assert cfg["region"] == "auto"
    assert cfg["prefix"] == "portfolio_snapshots/"


# --------------------------------------------------------------------------
# Integration: fetch_archivable_rows + run_archive over an in-memory sqlite
# --------------------------------------------------------------------------
@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE portfolio_snapshots (taken_at TEXT PRIMARY KEY, payload TEXT)"
    )
    rows = [
        ("2026-05-03T00:00:00.000000Z", '{"nav": 1}'),
        ("2026-05-20T00:00:00.000000Z", '{"nav": 2}'),
        ("2026-06-01T00:00:00.000000Z", '{"nav": 3}'),
        ("2026-06-27T00:00:00.000000Z", '{"nav": 4}'),  # recent, inside window
    ]
    conn.executemany("INSERT INTO portfolio_snapshots VALUES (?, ?)", rows)
    conn.commit()
    return conn


def _delete_fn(conn):
    def delete(cutoff: str) -> int:
        cur = conn.execute("DELETE FROM portfolio_snapshots WHERE taken_at < ?", (cutoff,))
        conn.commit()
        return cur.rowcount

    return delete


def test_fetch_archivable_rows_keyset_pages(db):
    cutoff = "2026-06-26T00:00:00.000000Z"
    rows = list(arch.fetch_archivable_rows(db, cutoff, batch_size=2))
    taken_ats = [r[0] for r in rows]
    assert taken_ats == [
        "2026-05-03T00:00:00.000000Z",
        "2026-05-20T00:00:00.000000Z",
        "2026-06-01T00:00:00.000000Z",
    ]


def test_run_archive_no_rows_returns_zeros(db, tmp_path):
    summary = arch.run_archive(
        db,
        cutoff="2026-01-01T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=None,
        do_delete=True,
        allow_delete_without_upload=True,
        delete_fn=_delete_fn(db),
    )
    assert summary["archived"] == 0
    assert summary["deleted"] == 0


def test_run_archive_writes_partitions_and_deletes(db, tmp_path):
    cutoff = "2026-06-26T00:00:00.000000Z"
    summary = arch.run_archive(
        db,
        cutoff=cutoff,
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=None,
        do_delete=True,
        allow_delete_without_upload=True,
        delete_fn=_delete_fn(db),
    )
    assert summary["archived"] == 3
    assert summary["months"] == ["2026-05", "2026-06"]
    assert summary["deleted"] == 3
    # Files exist + contain the archived rows.
    assert arch.read_partition_rows(tmp_path / "2026-05.jsonl.gz").keys() == {
        "2026-05-03T00:00:00.000000Z",
        "2026-05-20T00:00:00.000000Z",
    }
    # Only the recent row survives in the DB.
    remaining = db.execute("SELECT taken_at FROM portfolio_snapshots").fetchall()
    assert remaining == [("2026-06-27T00:00:00.000000Z",)]


def test_run_archive_refuses_delete_without_upload(db, tmp_path):
    with pytest.raises(RuntimeError, match="off-box upload not configured"):
        arch.run_archive(
            db,
            cutoff="2026-06-26T00:00:00.000000Z",
            archive_dir=tmp_path,
            batch_size=500,
            s3_cfg=None,
            do_delete=True,
            allow_delete_without_upload=False,
            delete_fn=_delete_fn(db),
        )
    # Nothing deleted on refusal.
    assert db.execute("SELECT COUNT(*) FROM portfolio_snapshots").fetchone()[0] == 4


def test_run_archive_no_delete_keeps_rows(db, tmp_path):
    summary = arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=None,
        do_delete=False,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
    )
    assert summary["archived"] == 3
    assert summary["deleted"] == 0
    assert db.execute("SELECT COUNT(*) FROM portfolio_snapshots").fetchone()[0] == 4


def test_run_archive_uploads_each_month(db, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(arch, "upload_partition", lambda path, key, cfg: calls.append(key))
    monkeypatch.setattr(arch, "download_partition", lambda path, key, cfg: False)
    cfg = {
        "endpoint_url": "https://x",
        "bucket": "b",
        "access_key": "a",
        "secret_key": "s",
        "region": "auto",
        "prefix": "portfolio_snapshots/",
    }
    summary = arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=cfg,
        do_delete=True,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
    )
    assert summary["uploaded"] == 2
    assert calls == [
        "portfolio_snapshots/2026-05.jsonl.gz",
        "portfolio_snapshots/2026-06.jsonl.gz",
    ]
    assert summary["deleted"] == 3


def test_run_archive_is_idempotent_dedup(db, tmp_path):
    cutoff = "2026-06-26T00:00:00.000000Z"
    common = dict(
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=None,
        do_delete=False,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
    )
    arch.run_archive(db, cutoff=cutoff, **common)
    # Re-run: same rows still in DB (no delete), archive must not duplicate.
    arch.run_archive(db, cutoff=cutoff, **common)
    may = arch.read_partition_rows(tmp_path / "2026-05.jsonl.gz")
    assert len(may) == 2  # not 4


def test_run_archive_streams_without_materializing_all_rows(db, tmp_path, monkeypatch):
    """Peak in-flight payload buffer must stay at batch_size, never full table."""
    peaks: list[int] = []
    real_stream = arch.stream_month_chunks

    def tracking_stream(rows, max_chunk):
        for month, chunk in real_stream(rows, max_chunk):
            peaks.append(len(chunk))
            yield month, chunk

    monkeypatch.setattr(arch, "stream_month_chunks", tracking_stream)
    summary = arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=1,
        s3_cfg=None,
        do_delete=False,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
    )
    assert summary["archived"] == 3
    assert peaks == [1, 1, 1]
    assert max(peaks) == 1
    assert arch.read_partition_rows(tmp_path / "2026-05.jsonl.gz").keys() == {
        "2026-05-03T00:00:00.000000Z",
        "2026-05-20T00:00:00.000000Z",
    }


def test_run_archive_delete_only_skips_export(db, tmp_path, monkeypatch):
    """--delete-only: no partition writes / uploads; only DELETE catch-up."""
    writes: list[Path] = []
    monkeypatch.setattr(
        arch,
        "write_partition_atomic",
        lambda path, data: writes.append(path),
    )
    uploads: list[str] = []
    monkeypatch.setattr(
        arch, "upload_partition", lambda path, key, cfg: uploads.append(key)
    )
    # Pre-seed partitions so operator assumption "already archived" holds for
    # local inspection; delete-only must not re-read or rewrite them.
    (tmp_path / "2026-05.jsonl.gz").write_bytes(b"pre-existing")

    summary = arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg={
            "endpoint_url": "https://x",
            "bucket": "b",
            "access_key": "a",
            "secret_key": "s",
            "region": "auto",
            "prefix": "portfolio_snapshots/",
        },
        do_delete=True,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
        delete_only=True,
    )
    assert summary["archived"] == 0
    assert summary["months"] == []
    assert summary["uploaded"] == 0
    assert summary["deleted"] == 3
    assert summary["delete_only"] is True
    assert writes == []
    assert uploads == []
    remaining = db.execute("SELECT taken_at FROM portfolio_snapshots").fetchall()
    assert remaining == [("2026-06-27T00:00:00.000000Z",)]
    # Pre-existing partition untouched.
    assert (tmp_path / "2026-05.jsonl.gz").read_bytes() == b"pre-existing"


def test_run_archive_delete_only_refuses_without_upload(db, tmp_path):
    with pytest.raises(RuntimeError, match="off-box upload not configured"):
        arch.run_archive(
            db,
            cutoff="2026-06-26T00:00:00.000000Z",
            archive_dir=tmp_path,
            batch_size=500,
            s3_cfg=None,
            do_delete=True,
            allow_delete_without_upload=False,
            delete_fn=_delete_fn(db),
            delete_only=True,
        )
    assert db.execute("SELECT COUNT(*) FROM portfolio_snapshots").fetchone()[0] == 4


def test_run_archive_delete_only_with_allow_flag(db, tmp_path):
    summary = arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=None,
        do_delete=True,
        allow_delete_without_upload=True,
        delete_fn=_delete_fn(db),
        delete_only=True,
    )
    assert summary["deleted"] == 3
    assert summary["archived"] == 0


# Same harness, 600-line partition (678_600 uncompressed bytes):
# before 2_804_300 resident bytes, after 413_608. Peak does not grow with the
# partition (415_362 at 1_200 lines).
CHUNK_MERGE_PEAK_BYTES = 1_000_000


def test_chunk_merge_does_not_resident_the_month_partition(tmp_path):
    """A one-day merge must not hold the existing month partition in memory."""
    payload = json.dumps({"positions": [{"s": "SPY", "q": 10, "note": "x" * 1024}]})
    n = 600
    rows = []
    for i in range(n):
        hh, rem = divmod(i, 3600)
        mm, ss = divmod(rem, 60)
        taken_at = f"2026-05-01T{hh:02d}:{mm:02d}:{ss:02d}.000000Z"
        rows.append((taken_at, payload))
    partition = arch.rows_to_jsonl_bytes(rows)
    arch.write_partition_atomic(tmp_path / "2026-05.jsonl.gz", partition)

    replaced = rows[0][0]
    fresh = "2026-05-02T00:00:00.000000Z"
    replacement = json.dumps({"positions": [{"s": "QQQ", "q": 1}]})
    tracemalloc.start()
    arch._write_and_verify_chunk(
        tmp_path,
        "2026-05",
        [(fresh, replacement), (replaced, replacement)],
    )
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak <= CHUNK_MERGE_PEAK_BYTES

    stored = arch.read_partition_rows(tmp_path / "2026-05.jsonl.gz")
    assert list(stored) == sorted(stored)
    assert len(stored) == n + 1
    assert fresh in stored
    assert json.loads(stored[replaced])["payload"] == {"positions": [{"s": "QQQ", "q": 1}]}
    assert json.loads(stored[rows[1][0]])["payload"]["positions"][0]["s"] == "SPY"


def test_unsorted_partition_merge_still_dedups_and_sorts(tmp_path):
    """A hand-edited partition still merges; the hot path stays the sorted stream."""
    path = tmp_path / "2026-05.jsonl.gz"
    lines = [
        json.dumps({"taken_at": "2026-05-09T00:00:00Z", "payload": {"old": 1}}),
        json.dumps({"taken_at": "2026-05-03T00:00:00Z", "payload": {"old": 2}}),
    ]
    arch.write_partition_atomic(path, ("\n".join(lines) + "\n").encode())
    arch._write_and_verify_chunk(
        tmp_path,
        "2026-05",
        [("2026-05-09T00:00:00Z", '{"new": 3}'), ("2026-05-01T00:00:00Z", '{"new": 4}')],
    )
    stored = arch.read_partition_rows(path)
    assert list(stored) == [
        "2026-05-01T00:00:00Z",
        "2026-05-03T00:00:00Z",
        "2026-05-09T00:00:00Z",
    ]
    assert json.loads(stored["2026-05-09T00:00:00Z"])["payload"] == {"new": 3}


# --------------------------------------------------------------------------
# A month partition rebuilt after the host-local archive directory is lost
# must never shrink the remote object (the rows are already pruned from Turso)
# --------------------------------------------------------------------------
class _FakeS3:
    """In-memory S3 client: ``upload_file``/``download_file`` over ``{key: bytes}``."""

    def __init__(self, objects=None, *, download_error=None):
        self.objects = dict(objects or {})
        self.downloads: list[str] = []
        self.download_error = download_error

    def upload_file(self, filename, bucket, key):
        self.objects[key] = Path(filename).read_bytes()

    def download_file(self, bucket, key, filename):
        from botocore.exceptions import ClientError

        self.downloads.append(key)
        if self.download_error is not None:
            raise ClientError({"Error": {"Code": self.download_error}}, "GetObject")
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        Path(filename).write_bytes(self.objects[key])


_S3_CFG = {
    "endpoint_url": "https://x",
    "bucket": "b",
    "access_key": "a",
    "secret_key": "s",
    "region": "auto",
    "prefix": "portfolio_snapshots/",
}
_MAY_KEY = "portfolio_snapshots/2026-05.jsonl.gz"
_JUNE_KEY = "portfolio_snapshots/2026-06.jsonl.gz"


def _remote_keys(fake: _FakeS3, key: str) -> list[str]:
    text = gzip.decompress(fake.objects[key]).decode("utf-8")
    return sorted(json.loads(line)["taken_at"] for line in text.splitlines() if line)


def _run(db, tmp_path):
    return arch.run_archive(
        db,
        cutoff="2026-06-26T00:00:00.000000Z",
        archive_dir=tmp_path,
        batch_size=500,
        s3_cfg=_S3_CFG,
        do_delete=True,
        allow_delete_without_upload=False,
        delete_fn=_delete_fn(db),
    )


def test_rebuilt_partition_merges_the_remote_object_before_upload(db, tmp_path, monkeypatch):
    fake = _FakeS3()
    monkeypatch.setattr(arch, "_s3_client", lambda cfg: fake)
    assert _run(db, tmp_path)["deleted"] == 3
    assert _remote_keys(fake, _MAY_KEY) == [
        "2026-05-03T00:00:00.000000Z",
        "2026-05-20T00:00:00.000000Z",
    ]
    # The host-local partition is gone (ephemeral disk across deploys) and a
    # late row for the same month arrives; the remote object is the only copy
    # of the two rows already pruned from Turso.
    (tmp_path / "2026-05.jsonl.gz").unlink()
    db.execute(
        "INSERT INTO portfolio_snapshots VALUES (?, ?)",
        ("2026-05-25T00:00:00.000000Z", '{"nav": 5}'),
    )
    db.commit()
    seen = len(fake.downloads)
    assert _run(db, tmp_path)["deleted"] == 1
    assert _remote_keys(fake, _MAY_KEY) == [
        "2026-05-03T00:00:00.000000Z",
        "2026-05-20T00:00:00.000000Z",
        "2026-05-25T00:00:00.000000Z",
    ]
    assert fake.downloads[seen:] == [_MAY_KEY]


def test_an_absent_remote_partition_is_a_fresh_month_not_an_error(db, tmp_path, monkeypatch):
    fake = _FakeS3()
    monkeypatch.setattr(arch, "_s3_client", lambda cfg: fake)
    summary = _run(db, tmp_path)
    assert summary["uploaded"] == 2 and summary["deleted"] == 3
    assert fake.downloads == [_MAY_KEY, _JUNE_KEY]
    assert sorted(fake.objects) == [_MAY_KEY, _JUNE_KEY]


def test_an_unreadable_remote_partition_stops_before_upload_and_delete(db, tmp_path, monkeypatch):
    from botocore.exceptions import ClientError

    fake = _FakeS3(download_error="403")
    monkeypatch.setattr(arch, "_s3_client", lambda cfg: fake)
    with pytest.raises(ClientError):
        _run(db, tmp_path)
    assert fake.objects == {}
    assert db.execute("SELECT COUNT(*) FROM portfolio_snapshots").fetchone()[0] == 4
    assert not (tmp_path / "2026-05.jsonl.gz").exists()


def test_a_present_local_partition_is_not_refetched(db, tmp_path, monkeypatch):
    fake = _FakeS3()
    monkeypatch.setattr(arch, "_s3_client", lambda cfg: fake)
    _run(db, tmp_path)
    fake.downloads.clear()
    db.execute(
        "INSERT INTO portfolio_snapshots VALUES (?, ?)",
        ("2026-05-25T00:00:00.000000Z", '{"nav": 5}'),
    )
    db.commit()
    assert _run(db, tmp_path)["deleted"] == 1
    assert fake.downloads == []
    assert len(_remote_keys(fake, _MAY_KEY)) == 3
