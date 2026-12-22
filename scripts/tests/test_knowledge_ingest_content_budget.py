"""PERF-095: a warm knowledge ingest must not ship stored document bodies.

``radon-knowledge`` loads every stored chunk before it decides a document is
unchanged. The skip compares connector content, title, and metadata. Title
and metadata are small. Content is the hourly memory spike (the unit peaked
near 1.4 GB). A digest remembered from the previous run, keyed by the stored
content hash, answers the content comparison without selecting the body.
A changed document still ships its own body.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import libsql_experimental as libsql

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from knowledge import ingest as ingest_mod  # noqa: E402
from knowledge.embed import EMBEDDING_DIM, EMBEDDING_DIM_V2  # noqa: E402
from knowledge.schema import KnowledgeDoc  # noqa: E402
from knowledge.store import upsert_documents  # noqa: E402

_MIGRATION = _SCRIPTS / "db" / "migrations" / "0028_knowledge.sql"
_MIGRATION_V2 = _SCRIPTS / "db" / "migrations" / "0087_knowledge_embedding_v2.sql"
_BOOTSTRAP = (
    "CREATE TABLE IF NOT EXISTS schema_migrations "
    "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
)
N_DOCS = 8
BODY_BYTES = 4096
# Second pass over an unchanged corpus. Before the cache this was N_DOCS * BODY_BYTES.
CONTENT_BUDGET = 0


def _split(sql: str) -> list[str]:
    stripped = "\n".join(re.sub(r"^\s*--.*$", "", line) for line in sql.splitlines())
    return [part.strip() for part in re.split(r";\s*$", stripped, flags=re.MULTILINE) if part.strip()]


class _Replay:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


def _content_index(sql: str) -> int | None:
    if not isinstance(sql, str) or not sql.lstrip().upper().startswith("SELECT"):
        return None
    head = re.split(r"\bFROM\b", sql, maxsplit=1, flags=re.I)[0]
    head = re.sub(r"^\s*SELECT\s+", "", head, flags=re.I)
    head = re.sub(r"content_hash", "HASH_COL", head, flags=re.I)
    for index, part in enumerate(head.split(",")):
        if re.search(r"\bcontent\b", part, flags=re.I):
            return index
    return None


class _ContentCounter:
    """Counts bytes of the knowledge content column returned to the caller."""

    def __init__(self, inner):
        self.inner = inner
        self.content_bytes = 0
        self.content_selects = 0

    def execute(self, sql, *args):
        result = self.inner.execute(sql, *args)
        index = _content_index(sql)
        if index is None:
            return result
        rows = result.fetchall()
        self.content_selects += 1
        for row in rows:
            if index < len(row) and isinstance(row[index], str):
                self.content_bytes += len(row[index].encode("utf-8"))
        return _Replay(rows)

    def commit(self):
        self.inner.commit()

    def rollback(self):
        self.inner.rollback()


def _db():
    conn = libsql.connect(":memory:")
    conn.execute(_BOOTSTRAP)
    for stmt in _split(_MIGRATION.read_text(encoding="utf-8")):
        conn.execute(stmt)
    for stmt in _split(_MIGRATION_V2.read_text(encoding="utf-8")):
        conn.execute(stmt)
    conn.commit()
    return conn


def _body(index: int, *, changed: bool = False) -> str:
    marker = f"{index:04d}" if not changed else f"Z{index:03d}"
    return "n" * (BODY_BYTES - len(marker)) + marker


def _doc(index: int, *, content: str | None = None) -> KnowledgeDoc:
    return KnowledgeDoc(
        source="newsfeed",
        scope="research",
        doc_key=f"post-{index}",
        chunk_ix=0,
        title=f"Title {index}",
        summary=f"summary {index}",
        content=content if content is not None else _body(index),
        metadata={"tags": ["NVDA"]},
        embedding=[0.1] * EMBEDDING_DIM,
        embedding_v2=[0.2] * EMBEDDING_DIM_V2,
    )


def _module(docs):
    from types import SimpleNamespace

    return SimpleNamespace(SOURCE="newsfeed", SCOPE="research", fetch=lambda _db: iter(docs))


def _ingest(db, docs, cache, monkeypatch):
    monkeypatch.setattr(
        ingest_mod, "get_embedder",
        lambda: (lambda texts: (_ for _ in ()).throw(AssertionError("re-embedded"))),
    )
    monkeypatch.setattr(
        ingest_mod, "embed_passages",
        lambda texts: (_ for _ in ()).throw(AssertionError("re-embedded v2")),
    )
    return ingest_mod.ingest_source(
        db, _module(docs), distill_enabled=True, embed_enabled=True, skip_cache=cache,
    )


def test_warm_unchanged_corpus_ships_no_content(tmp_path, monkeypatch):
    docs = [_doc(i) for i in range(N_DOCS)]
    conn = _db()
    upsert_documents(conn, docs)
    cache = tmp_path / "knowledge-skip.sqlite"
    _ingest(conn, docs, cache, monkeypatch)

    counter = _ContentCounter(conn)
    result = _ingest(counter, docs, cache, monkeypatch)

    assert result["skipped_docs"] == N_DOCS
    assert result["embedded"] == 0
    assert counter.content_bytes <= CONTENT_BUDGET, (
        f"shipped {counter.content_bytes} content bytes across {counter.content_selects} selects"
    )
    assert counter.content_selects == 0


def test_warm_cache_still_ships_a_changed_document(tmp_path, monkeypatch):
    stored = [_doc(i) for i in range(N_DOCS)]
    conn = _db()
    upsert_documents(conn, stored)
    cache = tmp_path / "knowledge-skip.sqlite"
    _ingest(conn, stored, cache, monkeypatch)

    fetched = []
    for index in range(N_DOCS):
        doc = _doc(index, content=_body(index, changed=True) if index == 3 else None)
        doc.embedding = None
        doc.embedding_v2 = None
        doc.summary = None
        fetched.append(doc)
    counter = _ContentCounter(conn)
    monkeypatch.setattr(ingest_mod, "get_embedder", lambda: None)
    result = ingest_mod.ingest_source(
        counter, _module(fetched), distill_enabled=False, embed_enabled=False, skip_cache=cache,
    )

    assert result["skipped_docs"] == N_DOCS - 1
    assert counter.content_bytes == BODY_BYTES


def test_warm_cache_still_sees_a_title_change(tmp_path, monkeypatch):
    stored = [_doc(i) for i in range(N_DOCS)]
    conn = _db()
    upsert_documents(conn, stored)
    cache = tmp_path / "knowledge-skip.sqlite"
    _ingest(conn, stored, cache, monkeypatch)

    fetched = [_doc(i) for i in range(N_DOCS)]
    fetched[3] = _doc(3)
    fetched[3].title = "Renamed title"
    fetched[3].embedding = None
    fetched[3].embedding_v2 = None
    fetched[3].summary = None
    monkeypatch.setattr(ingest_mod, "get_embedder", lambda: None)
    result = ingest_mod.ingest_source(
        conn, _module(fetched), distill_enabled=False, embed_enabled=False, skip_cache=cache,
    )

    assert result["skipped_docs"] == N_DOCS - 1


def test_hourly_entry_passes_the_skip_cache_and_honors_the_disable(tmp_path, monkeypatch):
    """The budget cases inject ``skip_cache``. Production does not.

    ``main`` opens ``RADON_KNOWLEDGE_SKIP_CACHE`` and passes that object into
    ``ingest_source``. Dropping the argument leaves this file's byte budget
    green and the hourly oneshot ships every body. Empty, ``0``, and ``off``
    disable the cache. A path whose parent is not a directory falls open.
    """
    import contextlib
    from types import SimpleNamespace

    from db import service_cycle
    from knowledge import sources

    seen: list = []

    def fake_ingest(_db, module, **kwargs):
        seen.append(kwargs.get("skip_cache", "MISSING"))
        return {"source": module.SOURCE}

    monkeypatch.setattr(ingest_mod, "ingest_source", fake_ingest)
    monkeypatch.setattr(ingest_mod, "_fresh_db", lambda: object())
    monkeypatch.setattr(ingest_mod, "_load_dotenv_if_present", lambda: None)
    monkeypatch.setattr(service_cycle, "service_cycle", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr(sources, "ALL_SOURCES", {
        "newsfeed": SimpleNamespace(SOURCE="newsfeed"),
    })
    argv = ["--source", "newsfeed", "--no-distill", "--no-embed"]

    cache = tmp_path / "skip.sqlite"
    monkeypatch.setenv("RADON_KNOWLEDGE_SKIP_CACHE", str(cache))
    assert ingest_mod.main(argv) == 0
    assert seen[-1] != "MISSING"
    assert type(seen[-1]).__name__ == "_SkipCache"
    assert cache.is_file()

    for disabled in ("", "0", "off"):
        monkeypatch.setenv("RADON_KNOWLEDGE_SKIP_CACHE", disabled)
        assert ingest_mod.main(argv) == 0
        assert seen[-1] is None, disabled

    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setenv("RADON_KNOWLEDGE_SKIP_CACHE", str(blocked / "skip.sqlite"))
    assert ingest_mod.main(argv) == 0
    assert seen[-1] is None
