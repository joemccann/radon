"""PERF-077: a daily AI-cycle import must not re-read raw files already stored.

``radon-ai-cycle`` and ``radon-ai-cycle-backfill`` call
``import_raw_archive`` at the end of every ``--record`` run. The on-disk
name is the SHA-256. Hashes already in ``ai_cycle_raw`` were still read
and hashed again (2026-09-17 archive: 1117 files, about 97MB, and the
backfill unit still does this walk). The skip only needs the filename.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from scripts.ai_cycle.store import ObservationStore

STORED_FILES = 8
STORED_FILE_BYTES = 64 * 1024


def _write_named(root: Path, raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    (root / f"{digest}.json").write_bytes(raw)
    return digest


def test_import_does_not_reread_already_stored_raw_files(tmp_path, monkeypatch):
    store = ObservationStore(":memory:")
    stored = []
    for index in range(STORED_FILES):
        raw = b"stored-raw-" + bytes([index]) * STORED_FILE_BYTES
        digest = _write_named(tmp_path, raw)
        store.archive_raw(raw)
        stored.append(digest)
    fresh = b'{"publisher":"sec","rows":[1]}'
    fresh_digest = _write_named(tmp_path, fresh)
    # A name that is not a content hash must still be opened and rejected.
    (tmp_path / "not-a-digest.json").write_bytes(b"{}")

    read_bytes = {"stored": 0, "fresh": 0, "other": 0}
    real_read = Path.read_bytes

    def counting_read(self: Path) -> bytes:
        data = real_read(self)
        if self.name in {f"{digest}.json" for digest in stored}:
            read_bytes["stored"] += len(data)
        elif self.name == f"{fresh_digest}.json":
            read_bytes["fresh"] += len(data)
        elif self.parent == tmp_path:
            read_bytes["other"] += len(data)
        return data

    monkeypatch.setattr(Path, "read_bytes", counting_read)
    assert store.import_raw_archive(tmp_path) == STORED_FILES + 1
    assert read_bytes["stored"] == 0
    assert read_bytes["fresh"] == len(fresh)
    assert read_bytes["other"] == 2
    assert store._query("SELECT hash FROM ai_cycle_raw WHERE hash=?", (fresh_digest,))[0][0] == fresh_digest
    assert store._query("SELECT COUNT(*) FROM ai_cycle_raw")[0][0] == STORED_FILES + 1
