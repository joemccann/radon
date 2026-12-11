"""PERF-089: the newsfeed feed must not walk the append-only vote table.

``GET /api/newsfeed/posts`` is the heaviest read in the app and runs on every
30s cache miss. ``research_feedback`` is append-only. The derived-table join
visited every post-target row to attach one latest vote. The budget is
SQLite virtual-machine steps on a 500-post feed with 8_000 post votes and
4_000 held votes that must not change which vote wins.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_ROUTE = Path(__file__).resolve().parents[2] / "web" / "app" / "api" / "newsfeed" / "posts" / "route.ts"
# 500 posts is the route's LIMIT. 8_000 post votes plus 4_000 held votes is
# the append-only growth the old join walked. Measured on SQLite 3.55.0:
# 401_301 steps before the rewrite.
N_POSTS = 500
N_POST_VOTES = 8_000
N_HELD_VOTES = 4_000
VM_STEP_BUDGET = 80_000

_SCHEMA = """
CREATE TABLE posts (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  content TEXT,
  timestamp TEXT NOT NULL,
  images TEXT,
  raw_images TEXT,
  tags TEXT,
  tags_text TEXT,
  tags_vision TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  image_sources TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_posts_timestamp ON posts(timestamp DESC);
CREATE TABLE research_post_sources (
  post_id TEXT PRIMARY KEY,
  provenance_json TEXT NOT NULL
);
CREATE TABLE research_feedback (
  id TEXT PRIMARY KEY,
  target TEXT NOT NULL,
  post_id TEXT,
  work_key TEXT,
  file_id TEXT,
  vote TEXT NOT NULL,
  reasons TEXT NOT NULL DEFAULT '[]',
  comment TEXT NOT NULL DEFAULT '',
  actor TEXT NOT NULL,
  snapshot_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX idx_research_feedback_post ON research_feedback (post_id, created_at DESC);
"""


def _posts_sql() -> str:
    text = _ROUTE.read_text()
    match = re.search(r"const POSTS_WITH_FEEDBACK_SQL = `([^`]+)`", text)
    assert match, "POSTS_WITH_FEEDBACK_SQL missing from the newsfeed posts route"
    return match.group(1)


def _seed(conn: sqlite3.Connection) -> dict[str, tuple[str, str, str]]:
    conn.executescript(_SCHEMA)
    conn.executemany(
        "INSERT INTO posts (id, title, content, timestamp, images, raw_images, tags, "
        "tags_text, tags_vision, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                f"p{i:04d}",
                f"title {i}",
                "x" * 80,
                f"2026-06-{(i % 28) + 1:02d}T{i % 24:02d}:{i % 60:02d}:{i % 60:02d}Z",
                "[]",
                "[]",
                "[]",
                "[]",
                "[]",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
            )
            for i in range(N_POSTS)
        ],
    )
    # created_at is not rowid order, and every 11th vote ties the previous
    # created_at so rowid DESC is the tie-break the route documents.
    votes = []
    expected: dict[str, tuple[str, str, str, tuple[str, int]]] = {}
    for i in range(N_POST_VOTES):
        post_id = f"p{i % N_POSTS:04d}"
        created_at = f"2026-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}T{i % 24:02d}:{i % 60:02d}:00Z"
        if i % 11 == 0 and i:
            created_at = votes[-1][8]
        vote = "down" if i % 7 == 0 else "up"
        reasons = '["stale"]' if vote == "down" else "[]"
        comment = f"note-{i}"
        votes.append((f"f{i}", "post", post_id, vote, reasons, comment, "op", "{}", created_at))
    conn.executemany(
        "INSERT INTO research_feedback (id, target, post_id, vote, reasons, comment, actor, "
        "snapshot_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        votes,
    )
    held = [
        (f"h{i}", "held", f"work-{i}", "down", "[]", "held-note", "op", "{}", "2026-10-01T00:00:00Z")
        for i in range(N_HELD_VOTES)
    ]
    conn.executemany(
        "INSERT INTO research_feedback (id, target, work_key, vote, reasons, comment, actor, "
        "snapshot_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        held,
    )
    for row in conn.execute(
        "SELECT post_id, vote, reasons, comment, created_at, rowid FROM research_feedback "
        "WHERE target = 'post'"
    ):
        post_id, vote, reasons, comment, created_at, rowid = row
        rank = (created_at, rowid)
        current = expected.get(post_id)
        if current is None or rank > current[3]:
            expected[post_id] = (vote, reasons, comment, rank)
    conn.executemany(
        "INSERT INTO research_post_sources (post_id, provenance_json) VALUES (?, ?)",
        [(f"p{i:04d}", '{"kind":"dropbox"}') for i in range(0, N_POSTS, 10)],
    )
    conn.commit()
    return {post_id: values[:3] for post_id, values in expected.items()}


def _vm_steps(conn: sqlite3.Connection, sql: str) -> tuple[int, list[tuple]]:
    steps = {"n": 0}

    def handler() -> int:
        steps["n"] += 1
        return 0

    conn.set_progress_handler(handler, 1)
    try:
        rows = conn.execute(sql).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return steps["n"], rows


def test_posts_feedback_join_stays_under_the_vm_step_budget():
    conn = sqlite3.connect(":memory:")
    expected = _seed(conn)
    sql = _posts_sql()
    steps, rows = _vm_steps(conn, sql)
    assert steps <= VM_STEP_BUDGET, (
        f"newsfeed posts feedback join took {steps} VM steps (want <= {VM_STEP_BUDGET})"
    )
    assert len(rows) == N_POSTS
    # p.* is 12 columns, then provenance, vote, reasons, comment.
    for row in rows:
        post_id = row[0]
        provenance = row[12]
        vote, reasons, comment = row[13], row[14], row[15]
        assert (vote, reasons, comment) == expected[post_id]
        if int(post_id[1:]) % 10 == 0:
            assert provenance == '{"kind":"dropbox"}'
        else:
            assert provenance is None
        assert comment != "held-note"
    conn.close()
