"""One marketdesk cycle end to end: real ledger + publish SQL on sqlite, fakes for session, scrape, copy, Dropbox."""
from __future__ import annotations

import json
import hashlib
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.client import RemoteDisconnected
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from api.db_http import DbHttpError  # noqa: E402
from db import writer as db_writer  # noqa: E402
from db.service_cycle import service_cycle  # noqa: E402
from research import marketdesk_job as job  # noqa: E402
from research import marketdesk_store as store  # noqa: E402
from research import publish  # noqa: E402
from research.assets import read_asset, store_asset  # noqa: E402

ROOT = SCRIPTS / "db/migrations"
CHARTS = "https://box1.nyc3.cdn.digitaloceanspaces.com/charts/"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


@dataclass(frozen=True)
class Ref:
    article_id: str
    url: str
    published_at: datetime
    title: str
    institution: str | None = None


@dataclass(frozen=True)
class Upload:
    path_lower: str
    id: str
    rev: str
    content_hash: str
    already_present: bool = False


def make_ref(article_id, hours_ago=1.0, title=None, institution="Acme"):
    return Ref(article_id, "https://marketdesk.ai/library/browse/" + article_id,
               NOW - timedelta(hours=hours_ago), title or f"Title {article_id}", institution)


class CopyUnavailable(RuntimeError):
    pass


class CopyOutage(CopyUnavailable):
    transient = True


class Killed(job.CycleTerminated):
    pass


@dataclass
class World:
    """Scriptable fake site + collaborators. Every call is logged for wire-level assertions."""
    tmp: Path
    refs: list = field(default_factory=list)
    no_pdf: set = field(default_factory=set)
    copy_fail: set = field(default_factory=set)
    copy_outage: set = field(default_factory=set)
    review_outage: set = field(default_factory=set)
    killed: set = field(default_factory=set)
    fetch_errors: dict = field(default_factory=dict)
    summary: list | None = None
    writer_error: Exception | None = None
    clock: list = field(default_factory=list)
    images: int = 2
    image_pad: int = 0
    publisher: str | None = "Acme Research"
    auth_error: Exception | None = None
    list_error: Exception | None = None
    writer_present: bool = True
    upload_error: Exception | None = None
    upload_conflicts: int = 0
    connect_error: Exception | None = None
    folders: list | None = field(default_factory=lambda: ["2026", "October", "Oct 26", "Acme Research"])
    calls: list = field(default_factory=list)
    health: list = field(default_factory=list)
    uploads: list = field(default_factory=list)
    published: list = field(default_factory=list)
    dests: list = field(default_factory=list)
    sessions: list = field(default_factory=list)
    pages: dict = field(default_factory=dict)            # article id -> {page: text}
    outcomes: list = field(default_factory=list)
    feedback: list = field(default_factory=list)
    root: Path | None = None


class FakeWriter:
    def __init__(self, world):
        self.world = world

    def connect(self):
        self.world.calls.append(("connect",))
        if self.world.connect_error:
            raise self.world.connect_error

    def upload(self, local, remote):
        from research.dropbox_writer import DropboxError
        data = Path(local).read_bytes()
        assert data.startswith(b"%PDF-")
        self.world.uploads.append((remote, data))
        if self.world.upload_error:
            raise self.world.upload_error
        if self.world.upload_conflicts:
            self.world.upload_conflicts -= 1
            raise DropboxError("Dropbox upload conflict", status=409)
        return Upload(remote.lower(), "id:" + Path(remote).stem, "rev1", "h" * 64)


def build_deps(world: World):
    def open_session(env):
        world.calls.append(("open_session",))
        if world.auth_error:
            raise world.auth_error
        session = SimpleNamespace(kind="session")
        world.sessions.append(session)
        return session

    def list_latest(session):
        assert session is world.sessions[-1]
        world.calls.append(("list_latest",))
        if world.list_error:
            raise world.list_error
        return list(world.refs)

    def fetch_article(session, ref):
        assert session is world.sessions[-1]
        world.calls.append(("fetch_article", ref.article_id))
        if ref.article_id in world.fetch_errors:
            raise world.fetch_errors[ref.article_id]
        summary = ["Fed priced two cuts — curve steepened", "x" * 700] if world.summary is None else world.summary
        return SimpleNamespace(ref=ref, title=ref.title, publisher=world.publisher, summary=summary,
                               image_urls=[CHARTS + "a.png"], folders=world.folders)

    def download_pdf(session, article, dest):
        assert session is world.sessions[-1]
        world.calls.append(("download_pdf", article.ref.article_id))
        world.dests.append(Path(dest))
        if article.ref.article_id in world.no_pdf:
            raise RuntimeError("no_pdf")
        Path(dest).mkdir(parents=True, exist_ok=True)
        path = Path(dest) / "source.pdf"
        path.write_bytes(b"%PDF-1.7 " + article.ref.article_id.encode())
        return path

    def download_images(session, article, dest, *, limit=40):
        world.dests.append(Path(dest))
        Path(dest).mkdir(parents=True, exist_ok=True)
        paths = []
        for index in range(min(world.images, limit)):
            path = Path(dest) / f"img{index}.png"
            payload = b"\x89PNG\r\n\x1a\n" + f"{article.ref.article_id}-{index}".encode()
            if world.image_pad:
                payload += b"\x00" * world.image_pad
            path.write_bytes(payload)
            paths.append(path)
        world.calls.append(("download_images", limit))
        return paths

    def write_copy(*, title, publisher, summary, body_text, images, finding=None):
        image_ids = [label for label, _ in images]
        world.calls.append(("copy_finding", (finding or {}).get("title")))
        # The live client maps GatewayError request_too_large to this sentence
        # before any provider runs. A chart set over 10_000_000 decoded bytes
        # is that rejection (2026-12-12).
        if sum(Path(path).stat().st_size for _, path in images) > 10_000_000:
            raise CopyUnavailable("Gateway returned an incomplete or invalid model response")
        assert all(Path(path).read_bytes().startswith(b"\x89PNG") for _, path in images)
        world.calls.append(("write_copy", title, publisher, tuple(image_ids)))
        world.calls.append(("copy_summary", tuple(summary)))
        world.calls.append(("copy_body", body_text))
        if title in world.killed:
            raise Killed("SIGTERM")
        if title in world.copy_fail:
            raise CopyUnavailable("ladder exhausted")
        if title in world.copy_outage:
            raise CopyOutage("Model ladder exhausted after trying every keyed provider. tried=anthropic:http_529")
        return SimpleNamespace(title="Voice " + title, content="Two cuts priced, curve up 12bp.",
                               captions={i: f"caption {i}" for i in image_ids}, tags=["RATES", "MARKETDESK", "FED"],
                               provider="fake", model="fake-1", source_text="Two cuts priced, curve up 12bp.",
                               image_ids=tuple(image_ids))

    def certify(post, copy):
        from clients.model_ladder import LadderResult, ModelLadderExhausted
        from research import marketdesk_copy
        world.calls.append(("certify", post["id"]))

        def complete(instruction, **kwargs):
            if post["title"] in world.review_outage:
                raise ModelLadderExhausted("Model ladder exhausted. tried=anthropic:http_529")
            return LadderResult(data={"findings": [], "qualitative": []}, text="{}", provider="fake", model="fake-1")

        return marketdesk_copy.certify(post, copy, complete=complete)

    def real_publish(post):
        world.published.append(post)
        return publish.publish(post)

    def marketdesk_path(published_at, title, article_id, root="/Radon/MarketDesk", folders=None, suffix_id=False):
        name = title + (f" ({article_id})" if suffix_id else "")
        if folders:
            return "/".join([root, *folders, name + ".pdf"])
        return f"{root}/{published_at:%Y}/{article_id}.pdf"

    def record_health(service, state, *, started_at=None, finished_at=None, error=None):
        world.health.append((service, state, error))

    def expire():
        world.calls.append(("expire_stale_held",))
        return 0

    def writer_from_env(env):
        if world.writer_error:
            raise world.writer_error
        return FakeWriter(world) if world.writer_present else None

    def clock():
        return world.clock.pop(0) if world.clock else 0.0

    def pdf_pages(path):
        data = Path(path).read_bytes()
        assert data.startswith(b"%PDF-")
        world.calls.append(("pdf_pages", Path(path).name))
        article_id = data[len(b"%PDF-1.7 "):].decode()
        return world.pages.get(article_id, {1: "PDF text: EBITDA $13.80B, curve up 12bp."}), None

    def record_outcome(work, review):
        world.outcomes.append((work, review))
        return publish.record_outcome(work, review)

    return job.Deps(
        store=store, publish=real_publish, store_asset=store_asset, read_asset=read_asset,
        expire_stale_held=expire, open_session=open_session, list_latest=list_latest, fetch_article=fetch_article,
        download_images=download_images, write_copy=write_copy,
        certify=certify, writer_from_env=writer_from_env,
        book_tickers=lambda: None, record_outcome=record_outcome,
        feedback_rows=lambda: list(world.feedback), research_root=lambda: world.root or world.tmp / "research",
        marketdesk_path=marketdesk_path, service_cycle=service_cycle, record_health=record_health,
        clock=clock,
    )


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.setenv("RADON_RESEARCH_DIR", str(tmp_path / "research"))
    conn = sqlite3.connect(":memory:", isolation_level=None)
    for name in ("0001_init.sql", "0071_research_post_sources.sql", "0078_research_feedback.sql",
                 "0079_research_outcomes.sql", "0080_research_rule_proposals.sql", "0082_research_outcomes_context.sql",
                 "0091_research_outcomes_hold_times.sql", "0102_marketdesk_articles.sql"):
        conn.executescript((ROOT / name).read_text())

    def execute(sql, args=(), timeout=4.0):
        return [tuple(r) for r in conn.execute(sql, tuple(args)).fetchall()]

    def execute_many(statements, timeout=4.0):
        return [execute(sql, args, timeout) for sql, args in statements]

    def transaction(statements, timeout=4.0):
        conn.execute("BEGIN")
        try:
            for sql, args in statements:
                conn.execute(sql, tuple(args))
        except Exception:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    monkeypatch.setattr(store, "hrana_execute", execute)
    monkeypatch.setattr(store, "hrana_execute_many", execute_many)
    monkeypatch.setattr(publish, "hrana_transaction", transaction)
    monkeypatch.setattr(publish, "hrana_execute", execute)
    from api import db_http
    monkeypatch.setattr(db_http, "hrana_execute", execute)  # research.learn.sync resolves it at call time
    monkeypatch.setattr(db_http, "hrana_execute_many", execute_many)
    yield conn
    conn.close()


@pytest.fixture
def world(tmp_path, monkeypatch, db):
    w = World(tmp=tmp_path)
    monkeypatch.setattr(db_writer, "record_service_health",
                        lambda service, state, **kw: w.health.append((service, state, kw.get("error"))))
    return w


# The decisions overlay is on by default. This suite is not that contract:
# a missing gateway is retryable, and the 0.5s + 1.0s backoff serialized
# ~150s onto scripts-jm (run 49991217293). test_gemini_decisions.py owns
# the live retry path. Kill the overlay here the same way the filter suite does.
ENV = {
    "MARKETDESK_MAX_PER_CYCLE": "5",
    "MARKETDESK_LOOKBACK_HOURS": "48",
    "RADON_GEMINI_DECISIONS": "off",
}


def run(world, env=None):
    return job.run_cycle(env={**ENV, **(env or {})}, deps=build_deps(world))


def test_job_harness_does_not_call_the_live_gemini_gateway(world, db, monkeypatch):
    """Admission tests must not pay the decisions retry backoff.

    scripts-jm on run 49991217293 spent 200.19s in pytest; junit attributed
    156.7s to this module (2.4s on run 49659804867). Each article now calls
    Gemini Decision 2, the CI runner has no gateway, and the retryable miss
    sleeps 0.5s + 1.0s. The overlay's own suite owns that path.
    """
    calls = []

    def boom(*_args, **_kwargs):
        calls.append(1)
        raise AssertionError("job harness called the live decisions gateway")

    monkeypatch.setattr("research.gemini_decisions._gateway_request", boom)
    world.refs = [make_ref("Gem0000001", title="Vol digest")]
    counts = run(world)
    assert calls == []
    assert counts["published"] == 1
    assert counts["gemini_calls"] == 0
    assert counts["gemini_skipped"] >= 1
    assert ENV.get("RADON_GEMINI_DECISIONS") == "off"
    assert counts["published"] == 1
    assert counts["gemini_calls"] == 0
    assert counts["gemini_skipped"] >= 1


def ledger(db, article_id):
    cur = db.execute("SELECT * FROM marketdesk_articles WHERE article_id=?", (article_id,))
    values = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], values)) if values else None


def preseed_stored_pdf(world, db, ref):
    """An independent downloader has stored the real asset; discovery itself must not fabricate one."""
    store.discover([ref])
    data = b"%PDF-1.7 " + ref.article_id.encode()
    path = world.tmp / (ref.article_id + ".pdf")
    path.write_bytes(data)
    url = store_asset(path)
    sha = hashlib.sha256(data).hexdigest()
    db.execute("UPDATE marketdesk_articles SET pdf_asset=?,pdf_sha256=? WHERE article_id=?",
               (url, sha, ref.article_id))
    return url, sha


def health_for(world, service):
    return [h for h in world.health if h[0] == service]


def test_new_article_published_once_with_article_timestamp(world, db):
    ref = make_ref("4AJs5Adl2Yp", hours_ago=2, title="Fed cuts")
    world.refs = [ref]
    counts = run(world)
    assert counts["published"] == 1 and counts["uploaded"] == 0
    post_id = publish.stable_post_id("marketdesk:4AJs5Adl2Yp", "article")
    row = db.execute("SELECT id, title, content, timestamp, images, tags FROM posts").fetchone()
    assert row[0] == post_id and row[1] == "Voice Fed cuts"
    assert datetime.fromisoformat(row[3]) == ref.published_at
    tags = json.loads(row[5])
    assert tags == ["MARKETDESK", "RATES", "FED"]
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert source["kind"] == "marketdesk" and source["articleId"] == "4AJs5Adl2Yp"
    assert source["articleUrl"] == "https://marketdesk.ai/library/browse/4AJs5Adl2Yp"
    assert source["publisher"] == "Acme Research"
    assert source["url"] == ref.url and source["evidenceKind"] == "article"
    assert len(source["contentHash"]) == 64 and source["pages"] == []
    assert [f["caption"] for f in source["figures"]] == ["caption i1", "caption i2"]
    assert json.loads(row[4]) == [f["url"] for f in source["figures"]]
    assert source["extraImages"] == []
    assert "summary" not in source
    saved = ledger(db, "4AJs5Adl2Yp")
    assert saved["status"] == "published" and saved["post_id"] == post_id
    assert saved["pdf_asset"] is None and saved["pdf_sha256"] is None
    assert saved["dropbox_status"] is None and world.uploads == []
    assert not [c for c in world.calls if c[0] in ("download_pdf", "pdf_pages")]
    assert source["folders"] == ["2026", "October", "Oct 26", "Acme Research"]
    assert source["fileName"] == "Fed cuts"
    assert ("write_copy", "Fed cuts", "Acme Research", ("i1", "i2")) in world.calls
    assert ("marketdesk-research", "ok", None) in world.health
    assert ("marketdesk-dropbox", "ok", None) in world.health
    assert ("expire_stale_held",) in world.calls

    world.calls.clear()
    world.uploads.clear()
    world.published.clear()
    counts = run(world)
    assert counts["published"] == 0
    assert world.published == [] and world.uploads == []
    assert not [c for c in world.calls if c[0] == "fetch_article"]
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 1


def test_chart_set_over_the_gateway_image_budget_still_publishes(world, db):
    """Four charts under the per-image cap still exceed the gateway sum.

    2026-12-12 08:29Z and 08:34Z: radon-marketdesk.service exited 1 in about
    9 seconds. marketdesk-research last_error ended in
    "Gateway returned an incomplete or invalid model response". A text canary
    succeeded, so this was not a ladder abort. The client maps
    request_too_large to that sentence before any later provider runs.
    Overflow charts stay extra images. The article still publishes.
    """
    world.refs = [make_ref("Imgbudget1", title="Four charts")]
    world.images = 4
    world.image_pad = 3_000_000
    counts = run(world)
    assert counts["published"] == 1
    attached = [c for c in world.calls if c[0] == "write_copy"][0][3]
    assert attached == ("i1", "i2")
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert len(source["figures"]) == 2
    assert len(source["extraImages"]) == 2
    assert ("marketdesk-research", "ok", None) in world.health
    assert ledger(db, "Imgbudget1")["last_error"] is None


def test_images_beyond_twelve_become_extra_images(world, db):
    world.refs = [make_ref("Bbbbbbbb22")]
    world.images = 15
    run(world)
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert len(source["figures"]) == 12 and len(source["extraImages"]) == 3
    assert ("download_images", 40) in world.calls
    assert [c for c in world.calls if c[0] == "write_copy"][0][3] == tuple(f"i{n}" for n in range(1, 13))


def test_forbidden_or_missing_publisher_falls_back_to_marketdesk(world, db):
    world.refs = [make_ref("Cccccccc33")]
    world.publisher = "The Market Ear"
    run(world)
    world.publisher = None
    world.refs = [make_ref("Dddddddd44")]
    run(world)
    publishers = [json.loads(r[0])["publisher"] for r in db.execute("SELECT provenance_json FROM research_post_sources")]
    assert publishers == ["MarketDesk", "MarketDesk"]
    assert [c[2] for c in world.calls if c[0] == "write_copy"] == [None, None]


def test_crash_heal_records_without_republishing(world, db):
    ref = make_ref("Eeeeeeee55")
    world.refs = [ref]
    run(world)
    db.execute("UPDATE marketdesk_articles SET status='pending', post_id=NULL, pdf_asset=NULL, pdf_sha256=NULL, "
               "dropbox_status=NULL WHERE article_id=?", (ref.article_id,))
    world.published.clear(); world.calls.clear(); world.uploads.clear()
    counts = run(world)
    assert counts["healed"] == 1 and counts["published"] == 0
    assert world.published == []
    assert not [c for c in world.calls if c[0] in ("fetch_article", "write_copy")]
    saved = ledger(db, ref.article_id)
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert saved["status"] == "published" and saved["pdf_asset"] is None
    assert saved["pdf_sha256"] is None and source["evidenceKind"] == "article"
    assert world.uploads == []


def test_legacy_pdf_crash_heal_recovers_real_stored_asset_and_drains_outbox(world, db):
    ref = make_ref("Legacyheal1")
    world.refs = [ref]
    run(world)
    pdf_url, pdf_sha = preseed_stored_pdf(world, db, ref)
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    source.pop("evidenceKind")
    source.update(url=pdf_url, contentHash=pdf_sha, pages=[1])
    db.execute("UPDATE research_post_sources SET provenance_json=?", (json.dumps(source),))
    db.execute("UPDATE marketdesk_articles SET status='pending',post_id=NULL,pdf_asset=NULL,pdf_sha256=NULL,"
               "dropbox_status=NULL WHERE article_id=?", (ref.article_id,))
    world.calls.clear(); world.uploads.clear(); world.published.clear()
    counts = run(world)
    saved = ledger(db, ref.article_id)
    assert counts["healed"] == 1 and counts["published"] == 0 and counts["uploaded"] == 1
    assert saved["pdf_asset"] == pdf_url and saved["pdf_sha256"] == pdf_sha
    assert not [call for call in world.calls if call[0] in ("fetch_article", "write_copy", "download_pdf")]
    assert world.published == [] and world.uploads[0][1] == read_asset(pdf_url.rsplit("/", 1)[1])


def test_missing_pdf_does_not_spend_attempts_or_block_publication(world, db):
    world.refs = [make_ref("Ffffffff66")]
    world.no_pdf = {"Ffffffff66"}
    assert run(world)["published"] == 1
    saved = ledger(db, "Ffffffff66")
    assert saved["status"] == "published" and saved["attempts"] == 0 and saved["last_error"] is None
    assert not [c for c in world.calls if c[0] in ("download_pdf", "pdf_pages")]
    world.calls.clear()
    world.health.clear()
    run(world)
    assert not [c for c in world.calls if c[0] == "fetch_article"]
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 1
    assert ("marketdesk-research", "ok", None) in world.health


def test_one_bad_article_does_not_block_others(world, db):
    world.refs = [make_ref("Gggggggg77", title="Bad"), make_ref("Hhhhhhhh88", title="Good")]
    world.copy_fail = {"Bad"}
    counts = run(world)
    assert counts == {**counts, "published": 1, "failed": 1}
    assert ledger(db, "Gggggggg77")["last_error"] == "ladder exhausted"
    assert ledger(db, "Hhhhhhhh88")["status"] == "published"


def test_writer_absent_publishes_skips_upload_and_pauses_health(world, db):
    world.refs = [make_ref("Iiiiiiii99")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.writer_present = False
    counts = run(world)
    assert counts["published"] == 1 and counts["upload_skipped"] == 1
    assert ledger(db, "Iiiiiiii99")["dropbox_status"] == "skipped_no_creds"
    dropbox = health_for(world, "marketdesk-dropbox")
    assert dropbox == [("marketdesk-dropbox", "paused",
                        {"message": "Dropbox write credentials absent; uploads skipped"})]
    # Creds arrive later: the skipped row is retried.
    world.writer_present = True
    world.health.clear()
    counts = run(world)
    assert counts["uploaded"] == 1 and ledger(db, "Iiiiiiii99")["dropbox_status"] == "uploaded"
    assert health_for(world, "marketdesk-dropbox") == [("marketdesk-dropbox", "ok", None)]


def test_upload_failure_errors_health_and_retries_next_cycle(world, db):
    from research.dropbox_writer import DropboxError
    world.refs = [make_ref("Jjjjjjjj10")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.upload_error = DropboxError("Dropbox request failed (503)")
    counts = run(world)
    assert counts["published"] == 1 and counts["upload_failed"] == 1
    saved = ledger(db, "Jjjjjjjj10")
    assert saved["dropbox_status"] == "failed" and "503" in saved["last_error"]
    service, state, error = health_for(world, "marketdesk-dropbox")[0]
    assert state == "error" and "1 upload" in error["message"]
    assert ("marketdesk-research", "ok", None) in world.health
    world.upload_error = None
    world.health.clear()
    counts = run(world)
    assert counts["uploaded"] == 1 and ledger(db, "Jjjjjjjj10")["dropbox_status"] == "uploaded"
    assert health_for(world, "marketdesk-dropbox")[0][1] == "ok"


def test_connect_failure_leaves_rows_and_errors_health(world, db):
    from research.dropbox_writer import DropboxError
    world.refs = [make_ref("Kkkkkkkk11")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.connect_error = DropboxError("Dropbox account mismatch")
    run(world)
    assert ledger(db, "Kkkkkkkk11")["dropbox_status"] is None
    assert health_for(world, "marketdesk-dropbox")[0][1] == "error"
    assert world.uploads == []


def test_auth_failure_error_row_and_reraise_but_outbox_still_runs(world, db):
    world.refs = [make_ref("Llllllll12")]
    preseed_stored_pdf(world, db, world.refs[0])
    run(world)
    db.execute("UPDATE marketdesk_articles SET dropbox_status=NULL")
    world.auth_error = RuntimeError("marketdesk session expired")
    world.health.clear(); world.uploads.clear()
    with pytest.raises(RuntimeError, match="session expired"):
        run(world)
    research = health_for(world, "marketdesk-research")
    assert research[0][1] == "error" and "session expired" in research[0][2]["message"]
    assert len(world.uploads) == 1
    assert health_for(world, "marketdesk-dropbox")[0][1] == "ok"


def test_listing_failure_raises(world, db):
    world.list_error = RuntimeError("library selector missing")
    with pytest.raises(RuntimeError):
        run(world)
    assert health_for(world, "marketdesk-research")[0][1] == "error"


def test_per_cycle_cap_and_lookback(world, db):
    world.refs = [make_ref(f"Mmmmmmm{n:03d}", hours_ago=n / 10) for n in range(1, 8)]
    world.refs.append(make_ref("Oldoldold1", hours_ago=72))
    counts = run(world, {"MARKETDESK_MAX_PER_CYCLE": "3"})
    assert counts["published"] == 3
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 3
    run(world, {"MARKETDESK_MAX_PER_CYCLE": "3"})
    run(world, {"MARKETDESK_MAX_PER_CYCLE": "3"})
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 7
    assert ledger(db, "Oldoldold1") is None


def test_invalid_env_bounds_fall_back_to_defaults(world, db):
    world.refs = [make_ref(f"Nnnnnnn{n:03d}") for n in range(1, 8)]
    counts = run(world, {"MARKETDESK_MAX_PER_CYCLE": "lots", "MARKETDESK_LOOKBACK_HOURS": "-1"})
    assert counts["published"] == 5


def test_expire_stale_held_failure_is_best_effort(world, db):
    deps = build_deps(world)
    deps.expire_stale_held = lambda: (_ for _ in ()).throw(RuntimeError("turso slow"))
    world.refs = [make_ref("Pppppppp13")]
    counts = job.run_cycle(env=ENV, deps=deps)
    assert counts["published"] == 1


def test_workdir_removed_and_one_session_per_cycle(world, db):
    world.refs = [make_ref("Qqqqqqqq14"), make_ref("Qqqqqqqq15")]
    run(world)
    assert world.dests and all(not d.exists() for d in world.dests)
    assert [c for c in world.calls if c[0] == "open_session"] == [("open_session",)]
    world.refs = []
    assert run(world)["published"] == 0
    assert len(world.sessions) == 2


def test_workdir_removed_even_when_cycle_raises(world, db, monkeypatch):
    created = []
    real = job.tempfile.mkdtemp
    monkeypatch.setattr(job.tempfile, "mkdtemp", lambda **kw: created.append(real(**kw)) or created[-1])
    world.auth_error = RuntimeError("expired")
    with pytest.raises(RuntimeError):
        run(world)
    assert created and not Path(created[0]).exists()


def test_main_returns_nonzero_on_failure_and_zero_on_success(monkeypatch, capsys):
    monkeypatch.setattr(job, "run_cycle", lambda **kw: {"published": 2})
    assert job.main() == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["published"] == 2
    monkeypatch.setattr(job, "run_cycle", lambda **kw: (_ for _ in ()).throw(RuntimeError("x")))
    assert job.main() == 1


@pytest.mark.parametrize("exc", [
    TimeoutError("The read operation timed out"),
    ConnectionResetError("Connection reset by peer"),
])
def test_main_exits_zero_on_a_transport_timeout(monkeypatch, capsys, exc):
    # 2026-11-15 05:34:52 UTC: one Hrana read timeout exited 1, latched the unit failed and paged
    # (radon-marketdesk.service Result=exit-code). service_cycle already wrote the P2 error row;
    # the next 5-minute fire retried cleanly. A transport blip is the error row, not a unit failure.
    monkeypatch.setattr(job, "run_cycle", lambda **kw: (_ for _ in ()).throw(exc))
    assert job.main() == 0
    assert "cycle deferred: transport" in capsys.readouterr().err


@pytest.mark.parametrize("exc", [
    DbHttpError("no such column: lane"),
    DbHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured"),
    ValueError("TimeoutError: looks like transport but is not"),
])
def test_main_still_fails_on_non_transport_errors(monkeypatch, exc):
    monkeypatch.setattr(job, "run_cycle", lambda **kw: (_ for _ in ()).throw(exc))
    assert job.main() == 1


def _chained_db_error(message, cause):
    error = DbHttpError(message)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize("cause", [
    TimeoutError("The read operation timed out"),
    ConnectionResetError("Connection reset by peer"),
    RemoteDisconnected("Remote end closed connection without response"),
    URLError("timed out"),
])
def test_chained_db_http_transport_exits_zero(monkeypatch, capsys, cause):
    """db_http wraps the wire error with `from exc`. The cause is the contract."""
    error = _chained_db_error(
        f"{type(cause).__name__}: {cause}", cause)
    monkeypatch.setattr(job, "run_cycle", lambda **kw: (_ for _ in ()).throw(error))
    assert job.main() == 0
    assert "cycle deferred: transport" in capsys.readouterr().err


def test_transport_message_without_cause_still_fails_the_oneshot(monkeypatch):
    """A statement error can carry TimeoutError in the text. Cause is required."""
    monkeypatch.setattr(
        job, "run_cycle",
        lambda **kw: (_ for _ in ()).throw(
            DbHttpError("TimeoutError: The read operation timed out")),
    )
    assert job.main() == 1


@pytest.mark.parametrize("cause", [
    TimeoutError("The read operation timed out"),
    ConnectionResetError("Connection reset by peer"),
    RemoteDisconnected("Remote end closed connection without response"),
    URLError("timed out"),
])
def test_stored_listing_transport_keeps_its_cause_and_exits_zero(world, db, monkeypatch, capsys, cause):
    """A scrape timeout is stored, then re-raised after the outbox health write.

    2026-12-22 07:24Z: that re-raise used ``from None``, which cleared the
    chained wire cause. main() treated the DbHttpError as a statement error
    and exited 1. The error row is the signal. The oneshot must not latch.
    """
    error = _chained_db_error(f"{type(cause).__name__}: {cause}", cause)
    world.list_error = error
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main() == 0
    assert "cycle deferred: transport" in capsys.readouterr().err
    research = [row for row in world.health if row[0] == "marketdesk-research"]
    assert research[-1][1] == "error"
    assert str(research[-1][2]["message"]).startswith(f"{type(cause).__name__}:")
    assert error.__cause__ is cause


def test_stored_multiline_transport_keeps_the_first_line_and_exits_zero(world, db, monkeypatch, capsys):
    """A multi-line wire error is sanitized, and the wrapper still counts as a blip."""
    cause = TimeoutError("The read operation timed out")
    error = _chained_db_error(
        "TimeoutError: The read operation timed out\nHost: db.example", cause)
    world.list_error = error
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main() == 0
    assert "cycle deferred: transport" in capsys.readouterr().err
    research = [row for row in world.health if row[0] == "marketdesk-research"]
    assert research[-1][2]["message"] == "TimeoutError: The read operation timed out"
    assert "Host:" not in research[-1][2]["message"]


def test_stored_listing_statement_error_still_fails_the_oneshot(world, db, monkeypatch):
    """The same stored re-raise must not treat a cause-less statement error as a blip."""
    world.list_error = DbHttpError("no such column: lane")
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main() == 1


def test_stored_listing_chained_statement_error_still_fails_the_oneshot(world, db, monkeypatch):
    cause = ValueError("no such column: lane")
    world.list_error = _chained_db_error("no such column: lane", cause)
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main() == 1


def test_main_exits_tempfail_when_sigterm_stops_the_cycle(monkeypatch, capsys):
    # A deploy's stop-clean SIGTERMs an in-flight oneshot (2026-10-27 14:14 UTC). Exit 1 latched the
    # unit failed and paged. 143 (128+SIGTERM) + SuccessExitStatus=143 keeps a stop out of `failed`; a
    # TimeoutStartSec kill is still Result=timeout in systemd whatever the exit code.
    monkeypatch.setattr(job, "run_cycle", lambda **kw: job._terminate(15, None))
    assert job.main() == 143
    assert "cycle stopped: terminated by SIGTERM" in capsys.readouterr().err


@pytest.mark.parametrize("phase", ["request", "stream"])
def test_sigterm_during_real_model_transport_never_advances_ladder(world, db, monkeypatch, phase):
    """Production stop: the HTTP catch must not relabel cancellation as a network error."""
    import signal
    from model_gateway import engine as model_ladder

    world.refs = [make_ref("StopHttp001", title="Stop during model I/O")]
    deps = build_deps(world)
    calls, closed = [], []
    monkeypatch.setattr(model_ladder, "_auth_for", lambda *args: model_ladder.AuthMaterial(
        token="fake-unit-grant", kind="subscription", mechanism="unit-test"))

    class Stream:
        status_code = 200
        def iter_content(self, size):
            signal.raise_signal(signal.SIGTERM)
            yield b"unreachable"
        def close(self):
            closed.append(True)

    def transport(url, **kwargs):
        calls.append(url)
        if "anthropic" in url:
            if phase == "request":
                signal.raise_signal(signal.SIGTERM)
            return Stream()
        payload = {"choices": [{"message": {"content": '{"done":true}'}}]}
        return SimpleNamespace(status_code=200, text=json.dumps(payload), json=lambda: payload)

    def generate(**kwargs):
        model_ladder.complete_multimodal_json(
            "fake unit prompt", env={}, post=transport, providers=("anthropic", "grok"))
        raise RuntimeError("a stopped cycle resumed model work")

    deps.write_copy = generate
    real_cycle = job.run_cycle
    monkeypatch.setattr(job, "run_cycle", lambda **kwargs: real_cycle(env=ENV, deps=deps))
    previous = signal.getsignal(signal.SIGTERM)
    assert job.main() == 143
    assert signal.getsignal(signal.SIGTERM) is previous
    assert len(calls) == 1 and "anthropic" in calls[0]
    assert closed == ([True] if phase == "stream" else [])
    saved = ledger(db, "StopHttp001")
    assert saved["status"] == "pending" and saved["attempts"] == 0 and saved["last_error"] == store.LEASE
    assert world.published == []
    assert world.dests and all(not path.exists() for path in world.dests)
    assert any("terminated by SIGTERM" in error for error in research_errors(world))
    assert any(service == job.DROPBOX_SERVICE for service, *_ in world.health)


def test_runnable_by_path_imports_without_side_effects():
    code = ("import runpy, sys; sys.argv=['marketdesk_job.py','--help'];"
            f"runpy.run_path({str(SCRIPTS / 'research/marketdesk_job.py')!r}, run_name='not_main')")
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_pdf_enqueue_read_timeout_still_publishes(world, db):
    """A Turso read timeout on the archive queue must not fail the oneshot.

    Production wrapped that timeout as DbHttpError and exited 1 before the
    article was published. The queue write is only valid after publication,
    and the PDF timer seeds a miss.
    """
    from api.db_http import DbHttpError

    world.refs = [make_ref("EnqueueTO01", title="Rates note")]
    deps = build_deps(world)
    calls = []

    def enqueue(ref):
        row = ledger(db, ref.article_id)
        calls.append((ref.article_id, None if row is None else row["status"]))
        raise DbHttpError("TimeoutError: The read operation timed out")

    deps.enqueue_pdf = enqueue
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts["published"] == 1
    assert calls == [("EnqueueTO01", "published")]
    assert ledger(db, "EnqueueTO01")["status"] == "published"
    assert health_for(world, "marketdesk-research")[-1][1] == "ok"


def test_unpublished_article_does_not_enqueue_pdf(world, db):
    world.refs = [make_ref("NoEnqueue01", title="Waiting", hours_ago=1)]
    world.summary = []
    deps = build_deps(world)
    calls = []
    deps.enqueue_pdf = lambda ref: calls.append(ref.article_id)
    counts = job.run_cycle(env={**ENV, "MARKETDESK_SUMMARY_WAIT_HOURS": "6"}, deps=deps)
    assert counts["published"] == 0 and counts["pending"] == 1
    assert calls == []
    assert ledger(db, "NoEnqueue01")["last_error"] == "summary_pending"


def test_pdf_enqueue_stop_still_ends_the_cycle_after_publish(world, db):
    world.refs = [make_ref("EnqueueStop1", title="Rates note")]
    deps = build_deps(world)

    def enqueue(ref):
        assert ledger(db, ref.article_id)["status"] == "published"
        raise job.CycleTerminated("terminated by SIGTERM: the cycle exceeded its time budget or was stopped")

    deps.enqueue_pdf = enqueue
    with pytest.raises(job.CycleTerminated):
        job.run_cycle(env=dict(ENV), deps=deps)
    assert ledger(db, "EnqueueStop1")["status"] == "published"
    assert world.published


def test_article_ledger_read_timeout_still_fails_the_cycle(world, db, monkeypatch):
    from api.db_http import DbHttpError

    world.refs = [make_ref("LedgerTO0001", title="Rates note")]

    def boom():
        raise DbHttpError("TimeoutError: The read operation timed out")

    monkeypatch.setattr(store, "published_fingerprints", boom)
    with pytest.raises(DbHttpError, match="read operation timed out"):
        run(world)
    saved = ledger(db, "LedgerTO0001")
    assert saved["status"] == "pending"
    assert health_for(world, "marketdesk-research")[-1][1] == "error"


def test_crash_heal_enqueues_pdf_only_after_publish(world, db):
    ref = make_ref("HealEnq0001")
    world.refs = [ref]
    deps = build_deps(world)
    calls = []
    deps.enqueue_pdf = lambda item: calls.append((item.article_id, ledger(db, item.article_id)["status"]))
    job.run_cycle(env=dict(ENV), deps=deps)
    assert calls == [(ref.article_id, "published")]
    db.execute("UPDATE marketdesk_articles SET status='pending', post_id=NULL WHERE article_id=?", (ref.article_id,))
    calls.clear()
    world.published.clear()
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts["healed"] == 1 and counts["published"] == 0
    assert calls == [(ref.article_id, "published")]
    assert world.published == []


def test_default_deps_wire_real_modules():
    deps = job.default_deps()
    from research import dropbox_writer, marketdesk_auth, marketdesk_copy, marketdesk_scrape
    assert deps.store is store and deps.publish is publish.publish
    assert deps.open_session is marketdesk_auth.open_session
    assert deps.fetch_article is marketdesk_scrape.fetch_article
    from research import book, marketdesk_pdf_store
    assert not hasattr(deps, "pdf_pages") and not hasattr(deps, "download_pdf")
    assert deps.enqueue_pdf is marketdesk_pdf_store.enqueue
    assert deps.book_tickers is book.current_tickers and deps.record_outcome is publish.record_outcome
    assert deps.list_latest is marketdesk_scrape.list_latest
    assert deps.write_copy is marketdesk_copy.write_copy
    assert callable(deps.certify)
    assert deps.writer_from_env({}) is None
    assert deps.marketdesk_path is dropbox_writer.marketdesk_path


def test_dropbox_row_does_not_report_the_pdf_archive_backlog(world, db, monkeypatch):
    """marketdesk-pdf owns the backlog breach. A second caller also overwrote the
    archive's observed_pending sample minutes apart, so growth compared two writers."""
    from research import marketdesk_pdf_store
    calls = []
    monkeypatch.setattr(marketdesk_pdf_store, "backlog_breach",
                        lambda **_k: calls.append(1) or "PDF archive backlog: pending=597 oldest_h=254 growing=0")
    assert "pdf_backlog" not in job.Deps.__dataclass_fields__
    assert not hasattr(job.default_deps(), "pdf_backlog")
    world.refs = [make_ref("Bbbbbbbb77")]
    preseed_stored_pdf(world, db, world.refs[0])
    run(world)
    assert health_for(world, "marketdesk-dropbox") == [("marketdesk-dropbox", "ok", None)]
    assert calls == []


def test_default_certifier_wires_private_audit_to_research_root(monkeypatch, tmp_path):
    from research import marketdesk_copy
    monkeypatch.setenv("RADON_RESEARCH_DIR", str(tmp_path / "private-research"))
    seen = {}
    def certify(post, copy, **kwargs):
        seen.update(kwargs)
        return post
    monkeypatch.setattr(marketdesk_copy, "certify", certify)
    deps = job.default_deps()
    post = {"id": "research-" + "a" * 32}
    assert deps.certify(post, object()) is post
    assert seen == {"audit_root": tmp_path / "private-research"}


# ---- review fixes: transient parking, lease, health, gap, summary, budget, secrets ------------

def research_errors(world):
    return [h[2]["message"] for h in health_for(world, "marketdesk-research") if h[1] == "error"]


def test_every_article_failing_turns_cycle_health_red(world, db):
    world.refs = [make_ref("Rrrrrrrr01", title="A"), make_ref("Rrrrrrrr02", title="B")]
    world.copy_fail = {"A", "B"}
    with pytest.raises(job.ArticlesFailed, match="2 of 2 articles failed"):
        run(world)
    assert research_errors(world) and "ladder exhausted" in research_errors(world)[0]
    assert health_for(world, "marketdesk-dropbox")[0][1] == "ok"


def test_retirement_turns_health_red_even_when_another_article_publishes(world, db):
    bad = make_ref("Ssssssss01", title="Bad")
    world.refs = [bad]
    world.copy_fail = {"Bad"}
    for _ in range(4):
        with pytest.raises(job.ArticlesFailed):
            run(world)
    world.refs = [bad, make_ref("Ssssssss02", title="Good")]
    with pytest.raises(job.ArticlesFailed, match="retired"):
        run(world)
    assert ledger(db, "Ssssssss02")["status"] == "published"
    assert ledger(db, bad.article_id)["status"] == "failed"


def test_model_outage_parks_without_spending_attempts(world, db):
    world.refs = [make_ref("Tttttttt01", title="Outage")]
    world.copy_outage = {"Outage"}
    for _ in range(8):
        with pytest.raises(job.ArticlesFailed):
            run(world)
    saved = ledger(db, "Tttttttt01")
    assert saved["status"] == "pending" and saved["attempts"] == 0
    assert "ladder exhausted" in saved["last_error"]
    world.copy_outage = set()
    world.health.clear()
    assert run(world)["published"] == 1
    assert ("marketdesk-research", "ok", None) in world.health


@pytest.mark.parametrize("code", ["http_503", "http_429", "http_transport", "http_500"])
def test_transient_scrape_errors_park(world, db, code):
    from research.marketdesk_scrape import ScrapeError
    world.refs = [make_ref("Uuuuuuuu01")]
    world.fetch_errors = {"Uuuuuuuu01": ScrapeError(code)}
    for _ in range(6):
        with pytest.raises(job.ArticlesFailed):
            run(world)
    saved = ledger(db, "Uuuuuuuu01")
    assert saved["status"] == "pending" and saved["attempts"] == 0 and saved["last_error"] == code


def test_session_expiry_mid_cycle_parks_and_fails_the_cycle(world, db):
    from research.marketdesk_scrape import ScrapeError
    world.refs = [make_ref("Vvvvvvvv01", hours_ago=1), make_ref("Vvvvvvvv02", hours_ago=2)]
    world.fetch_errors = {"Vvvvvvvv02": ScrapeError("unauthenticated")}
    with pytest.raises(ScrapeError, match="unauthenticated"):
        run(world)
    assert ledger(db, "Vvvvvvvv02")["attempts"] == 0
    newer = ledger(db, "Vvvvvvvv01")
    assert newer["status"] == "pending" and newer["attempts"] == 0 and newer["last_error"] is None
    assert ("fetch_article", "Vvvvvvvv01") not in world.calls
    assert research_errors(world)


def test_killed_article_spends_an_attempt_and_outbox_still_drains(world, db):
    world.refs = [make_ref("Wwwwwwww01", hours_ago=3, title="Done")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.writer_present = False
    run(world)
    world.writer_present = True
    poison = make_ref("Wwwwwwww02", hours_ago=1, title="Poison")
    world.refs = [poison]
    world.killed = {"Poison"}
    world.health.clear()
    with pytest.raises(job.CycleTerminated):
        run(world)
    assert ledger(db, "Wwwwwwww01")["dropbox_status"] == "uploaded"  # outbox ran before the scrape
    assert health_for(world, "marketdesk-dropbox")[0][1] == "ok"
    assert research_errors(world)
    assert ledger(db, poison.article_id)["attempts"] == 0  # leased, counted at the next claim
    for _ in range(4):
        with pytest.raises(job.CycleTerminated):
            run(world)
    assert ledger(db, poison.article_id)["attempts"] == 4
    run(world)
    saved = ledger(db, poison.article_id)
    assert saved["status"] == "failed" and saved["attempts"] == 5 and "interrupted" in saved["last_error"]


def test_article_start_budget_defers_remaining_articles(world, db):
    world.refs = [make_ref(f"Xxxxxxx{n:03d}", hours_ago=n / 10) for n in range(1, 4)]
    world.clock = [0.0, 1.0, job.ARTICLE_START_BUDGET_SECONDS + 1, job.ARTICLE_START_BUDGET_SECONDS + 2]
    counts = run(world)
    assert counts["published"] == 1 and counts["deferred"] == 2
    assert ledger(db, "Xxxxxxx002")["status"] == "pending"
    assert ledger(db, "Xxxxxxx002")["attempts"] == 0
    assert ledger(db, "Xxxxxxx002")["last_error"] is None


def test_listing_gap_is_reported_and_self_clears(world, db):
    world.refs = [make_ref("Yyyyyyyy01", hours_ago=10)]
    run(world)
    world.refs = [make_ref("Yyyyyyyy02", hours_ago=2), make_ref("Yyyyyyyy03", hours_ago=1)]
    with pytest.raises(job.ListingGap):
        run(world)
    assert ledger(db, "Yyyyyyyy02")["status"] == "published"
    assert any("listing_gap" in m for m in research_errors(world))
    world.health.clear()
    run(world)
    assert ("marketdesk-research", "ok", None) in world.health


def test_unprocessed_article_waits_for_its_summary_without_spending_attempts(world, db):
    world.refs = [make_ref("Zzzzzzzz01", hours_ago=0.2)]
    world.summary = []
    for _ in range(3):
        counts = run(world)
        assert counts["pending"] == 1 and counts["published"] == 0
    saved = ledger(db, "Zzzzzzzz01")
    assert saved["status"] == "pending" and saved["attempts"] == 0 and saved["last_error"] == "summary_pending"
    assert world.dests == [] and not [c for c in world.calls if c[0] == "write_copy"]
    assert all(h[1] == "ok" for h in health_for(world, "marketdesk-research"))
    world.summary = None  # MarketDesk finished processing it
    assert run(world)["published"] == 1


def research_warnings(world):
    return [h[2]["message"] for h in health_for(world, "marketdesk-research") if h[1] == "warn"]


def test_summary_that_never_arrives_fails_after_the_wait(world, db):
    world.refs = [make_ref("Zzzzzzzz07", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1)]
    world.summary = []
    assert run(world)["failed"] == 1
    assert ledger(db, "Zzzzzzzz07")["last_error"] == "no_summary"
    assert world.dests == []


def test_summary_deadline_writes_a_warn_row_and_exits_zero(world, db, monkeypatch, capsys):
    """MarketDesk never summarising an item is provider-side and not actionable:
    a warn row, not the P2 error row the daily digest pages on (27 in 7 days, 2026-11-21)."""
    world.refs = [make_ref("SummDead01", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1)]
    world.summary = []
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main([]) == 0
    saved = ledger(db, "SummDead01")
    assert saved["status"] == "failed" and saved["attempts"] == store.MAX_ATTEMPTS
    assert saved["last_error"] == "no_summary"
    assert research_errors(world) == []
    assert any("no_summary" in message for message in research_warnings(world))
    assert "no_summary" in capsys.readouterr().err


def test_summary_deadline_retires_the_article_on_its_first_error_cycle(world, db, monkeypatch):
    """Past the wait the outcome is fixed (MarketDesk's summarizer replied with an apology, 2026-11-11):
    one warn row, then the writer is green again instead of red for MAX_ATTEMPTS cycles."""
    world.refs = [make_ref("SummDead04", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1)]
    world.summary = []
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    for _ in range(3):
        assert job.main([]) == 0
    saved = ledger(db, "SummDead04")
    assert saved["status"] == "failed" and saved["attempts"] == store.MAX_ATTEMPTS
    assert saved["last_error"] == "no_summary"
    assert research_errors(world) == [] and len(research_warnings(world)) == 1
    assert [c for c in world.calls if c == ("fetch_article", "SummDead04")] == [("fetch_article", "SummDead04")]
    assert health_for(world, "marketdesk-research")[-1][1] == "ok"


def test_summary_deadline_retirement_is_reported_in_the_warn_row(world, db):
    world.refs = [make_ref("SummDead05", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1)]
    world.summary = []
    run(world)
    [message] = research_warnings(world)
    assert "1 retired" in message and "no_summary" in message


def test_copy_failure_still_fails_the_oneshot(world, monkeypatch):
    world.refs = [make_ref("CopyFail01", title="Broken copy")]
    world.copy_fail = {"Broken copy"}
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main([]) == 1
    assert any("ladder exhausted" in message for message in research_errors(world))


def test_summary_deadline_does_not_hide_another_article_failure(world, db, monkeypatch):
    world.refs = [
        make_ref("SummDead02", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1),
        make_ref("OthrFail01", hours_ago=2),
    ]
    world.summary = []
    world.fetch_errors = {"OthrFail01": RuntimeError("bad_response")}
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main([]) == 1
    assert ledger(db, "SummDead02")["last_error"] == "no_summary"
    assert ledger(db, "OthrFail01")["last_error"] == "bad_response"


def test_listing_gap_still_fails_the_oneshot_beside_a_summary_deadline(world, db, monkeypatch):
    known = make_ref("KnownOld01", hours_ago=40)
    store.discover([known])
    db.execute("UPDATE marketdesk_articles SET status='published' WHERE article_id=?", (known.article_id,))
    world.refs = [make_ref("SummDead03", hours_ago=job.DEFAULT_SUMMARY_WAIT_HOURS + 1)]
    world.summary = []
    monkeypatch.setattr(job, "default_deps", lambda: build_deps(world))
    assert job.main([]) == 1
    assert ledger(db, "SummDead03")["last_error"] == "no_summary"


def test_pending_articles_do_not_use_up_the_per_cycle_cap(world, db):
    world.refs = [make_ref(f"Pend{n:07d}", hours_ago=4) for n in range(4)]
    world.refs += [make_ref("Ready000001", hours_ago=2), make_ref("Ready000002", hours_ago=3)]
    pending = {r.article_id for r in world.refs[:4]}
    original = build_deps

    def deps_with_pending(w):
        deps = original(w)
        fetch = deps.fetch_article

        def fetch_article(session, ref):
            article = fetch(session, ref)
            return SimpleNamespace(**{**vars(article), "summary": [] if ref.article_id in pending else article.summary})

        deps.fetch_article = fetch_article
        return deps

    counts = job.run_cycle(env={**ENV, "MARKETDESK_MAX_PER_CYCLE": "2"}, deps=deps_with_pending(world))
    assert counts["pending"] == 4 and counts["published"] == 2


def test_market_ear_items_are_excluded_before_any_claim(world, db):
    world.refs = [make_ref("Earearear01", institution="The Market Ear"), make_ref("Okokokok01")]
    counts = run(world)
    assert counts["excluded"] == 1 and counts["published"] == 1
    assert ledger(db, "Earearear01") is None
    assert ("fetch_article", "Earearear01") not in world.calls


def test_dropbox_name_collision_retries_once_with_the_article_id(world, db):
    world.refs = [make_ref("Coll000001", title="Tesla Oct 26")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.upload_conflicts = 1
    counts = run(world)
    assert counts["uploaded"] == 1
    assert [u[0] for u in world.uploads] == [
        "/Radon/MarketDesk/2026/October/Oct 26/Acme Research/Tesla Oct 26.pdf",
        "/Radon/MarketDesk/2026/October/Oct 26/Acme Research/Tesla Oct 26 (Coll000001).pdf"]


def test_outbox_falls_back_to_the_dated_layout_without_folders(world, db):
    world.refs = [make_ref("Nofold0001")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.folders = []
    run(world)
    assert world.uploads[0][0].endswith("/Nofold0001.pdf")


def test_summary_bullets_are_input_facts_never_a_published_output_section(world, db):
    world.refs = [make_ref("Zzzzzzzz02")]
    world.summary = [
        "The Market Ear flags CTA selling of $30bn",
        "Per ZeroHedge, desks are short",
        "See https://example.com/x for the chart",
        "Positioning \u201ctight\u201d \u2014 gamma short",
        "In conclusion, it remains to be seen",
        "Gamma flips at 5800",
    ]
    run(world)
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert "summary" not in source
    facts = next(c[1] for c in world.calls if c[0] == "copy_summary")
    assert facts == ("The Market Ear flags CTA selling of $30bn", "Per ZeroHedge, desks are short",
                     "See https://example.com/x for the chart", 'Positioning "tight", gamma short',
                     "In conclusion, it remains to be seen", "Gamma flips at 5800")
    post = world.published[0]
    assert all(bullet not in post["content"] for bullet in world.summary)


def test_summary_input_preserves_long_bullets_and_their_trailing_hedge(world, db):
    world.refs = [make_ref("Zzzzzzzz03", title="Macro estimate")]
    world.summary = ["a" * 499 + "\U0001F4C8" + "b" * 10 + "; this estimate is preliminary"]
    run(world)
    bullet = next(c[1][0] for c in world.calls if c[0] == "copy_summary")
    assert bullet == world.summary[0] and bullet.endswith("this estimate is preliminary")
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert "summary" not in source


def test_oversized_summary_fails_explicitly_without_truncating_or_publishing(world, db):
    world.refs = [make_ref("Oversized01")]
    world.summary = ["a" * 3001 + "; this estimate is preliminary"]
    with pytest.raises(job.ArticlesFailed, match="summary_too_large"):
        run(world)
    assert ledger(db, "Oversized01")["last_error"] == "summary_too_large"
    assert not [call for call in world.calls if call[0] == "write_copy"]
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 0


def test_excess_summary_bullets_fail_instead_of_dropping_the_final_qualifier(world, db):
    world.refs = [make_ref("TooMany001")]
    world.summary = [f"Source observation {n}" for n in range(20)] + ["All estimates are preliminary."]
    with pytest.raises(job.ArticlesFailed, match="summary_too_large"):
        run(world)
    assert ledger(db, "TooMany001")["last_error"] == "summary_too_large"
    assert not [call for call in world.calls if call[0] == "write_copy"]


def test_copy_is_grounded_in_the_source_summary_without_pdf_claims(world, db):
    world.refs = [make_ref("Pdftext001", title="Credit curve update")]
    world.summary = ["EBITDA $13.80B, curve up 12bp."]
    run(world)
    assert not [c for c in world.calls if c[0] in ("pdf_pages", "download_pdf")]
    assert ("copy_body", "Credit curve update\nEBITDA $13.80B, curve up 12bp.") in world.calls


def test_copy_sees_the_figure_images(world, db):
    world.refs = [make_ref("Zzzzzzzz04")]
    world.images = 3
    run(world)
    assert [c for c in world.calls if c[0] == "write_copy"][0][3] == ("i1", "i2", "i3")


def test_incomplete_dropbox_creds_error_health_without_touching_rows(world, db):
    from research.dropbox_writer import DropboxError
    world.refs = [make_ref("Zzzzzzzz05")]
    preseed_stored_pdf(world, db, world.refs[0])
    world.writer_error = DropboxError("Dropbox write credentials incomplete: missing DROPBOX_WRITE_ACCOUNT_ID")
    counts = run(world)
    assert counts["published"] == 1
    assert ledger(db, "Zzzzzzzz05")["dropbox_status"] is None
    state, error = health_for(world, "marketdesk-dropbox")[0][1:]
    assert state == "error" and "incomplete" in error["message"]
    assert ("marketdesk-research", "ok", None) in world.health


SECRET_LOG = ("APIRequestContext.post: Timeout 2000ms exceeded.\nCall log:\n  - -> POST https://marketdesk.ai/x\n"
              "  - cookie: __session=OLDSECRET\n  - <- 200 OK\n    - set-cookie: session=NEWSECRET")


def test_cycle_error_never_carries_a_playwright_call_log(world, db):
    world.auth_error = RuntimeError(SECRET_LOG)
    with pytest.raises(RuntimeError) as info:
        run(world)
    assert "SECRET" not in str(info.value)
    assert research_errors(world) and all("SECRET" not in m and "Call log" not in m for m in research_errors(world))


def test_article_error_never_stores_a_playwright_call_log(world, db):
    world.refs = [make_ref("Zzzzzzzz06")]
    world.fetch_errors = {"Zzzzzzzz06": RuntimeError(SECRET_LOG)}
    with pytest.raises(job.ArticlesFailed) as info:
        run(world)
    assert "SECRET" not in ledger(db, "Zzzzzzzz06")["last_error"]
    assert "SECRET" not in str(info.value)


def test_main_installs_a_sigterm_handler_for_the_cycle(monkeypatch):
    import signal
    seen = {}

    def fake_cycle(**kw):
        handler = signal.getsignal(signal.SIGTERM)
        seen["handler"] = handler
        with pytest.raises(job.CycleTerminated):
            handler(signal.SIGTERM, None)
        return {}

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(job, "run_cycle", fake_cycle)
    assert job.main() == 0
    assert callable(seen["handler"]) and seen["handler"] is not before
    assert signal.getsignal(signal.SIGTERM) is before


# ---- Humanizer certificate (research.publish refuses research posts without one) -------------

def test_published_post_carries_humanizer_certificate_kept_out_of_provenance(world, db):
    from research import humanizer
    world.refs = [make_ref("Hhhhhhhh01", title="Certified")]
    assert run(world)["published"] == 1
    post = world.published[0]
    humanizer.validate_certificate(post)
    assert ("certify", post["id"]) in world.calls
    source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert "humanizer" not in source


def test_published_article_keeps_its_editorial_audit_only_in_private_storage(world, db):
    from clients.model_ladder import LadderResult
    from research import humanizer, marketdesk_copy
    from utils.atomic_io import verified_load
    world.refs = [make_ref("AuditPost01", title="Certified")]
    deps = build_deps(world)
    root = world.tmp / "private-research"
    def complete(instruction, **kwargs):
        return LadderResult(data={"findings": [], "qualitative": []}, text="{}", provider="fake", model="fake")
    deps.certify = lambda post, copy: marketdesk_copy.certify(post, copy, complete=complete, audit_root=root)
    assert job.run_cycle(env=ENV, deps=deps)["published"] == 1
    post = world.published[0]
    paths = list((root / "marketdesk" / "humanizer" / post["id"]).glob("*.json"))
    assert len(paths) == 1
    audit = verified_load(str(paths[0]))
    assert audit["humanizer"]["attempts"][-1]["copy_sha256"] == humanizer.copy_digest(post)
    assert audit["humanizer"]["final"]["score"] >= humanizer.MIN_SCORE
    public_source = json.loads(db.execute("SELECT provenance_json FROM research_post_sources").fetchone()[0])
    assert not {"humanizer", "audit", "attempts", "findings"}.intersection(public_source)
    assert str(root) not in json.dumps(public_source)


def test_private_editorial_audit_storage_outage_parks_before_publish(world, db, monkeypatch):
    from clients.model_ladder import LadderResult
    from research import marketdesk_copy
    world.refs = [make_ref("AuditFail01", title="Certified")]
    deps = build_deps(world)
    model_calls = []
    def complete(instruction, **kwargs):
        model_calls.append(instruction)
        return LadderResult(data={"findings": [], "qualitative": []}, text="{}", provider="fake", model="fake")
    def unavailable(*args, **kwargs):
        raise OSError("private audit storage unavailable")
    monkeypatch.setattr(marketdesk_copy, "atomic_save", unavailable)
    deps.certify = lambda post, copy: marketdesk_copy.certify(
        post, copy, complete=complete, audit_root=world.tmp / "private-research")
    with pytest.raises(job.ArticlesFailed, match="humanizer_audit_unavailable"):
        job.run_cycle(env=ENV, deps=deps)
    saved = ledger(db, "AuditFail01")
    assert saved["attempts"] == 0 and saved["status"] == "pending"
    assert saved["last_error"] == "humanizer_audit_unavailable"
    assert model_calls == [] and world.published == []
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 0


def test_humanizer_review_outage_parks_without_spending_attempts(world, db):
    world.refs = [make_ref("Hhhhhhhh02", title="Reviewless")]
    world.review_outage = {"Voice Reviewless"}
    with pytest.raises(job.ArticlesFailed):
        run(world)
    saved = ledger(db, "Hhhhhhhh02")
    assert saved["status"] == "pending" and saved["attempts"] == 0
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 0


# ---- relevance filter: the intake v2 gates before any copy call ------------------------------------------

def outcome_row(db, article_id):
    cur = db.execute("SELECT * FROM research_outcomes WHERE work_key=?", ("marketdesk:" + article_id,))
    values = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], values)) if values else None


def test_unknown_identity_publishes_and_independently_stored_pdf_uploads(world, db):
    # Joe McCann, Dec 15 2026: research holds are removed; an unknown publisher publishes.
    world.refs = [make_ref("Held000001", title="Routine recap")]
    pdf_url, _ = preseed_stored_pdf(world, db, world.refs[0])
    world.folders = ["2026", "October", "Oct 26"]
    counts = run(world)
    assert counts["held"] == 0 and counts["published"] == 1
    saved = ledger(db, "Held000001")
    assert saved["status"] == "published" and saved["reason_code"] is None
    assert saved["dropbox_status"] == "uploaded"
    assert world.uploads[0][0] == "/Radon/MarketDesk/2026/October/Oct 26/Routine recap.pdf"
    out = outcome_row(db, "Held000001")
    assert out["outcome"] == "published"
    assert out["pipeline"] == "marketdesk" and out["publisher"] == "unknown"
    assert out["file_id"] == "Held000001" and out["file_name"] == "Routine recap.pdf"
    context = json.loads(out["context_json"])
    assert context["sourceUrl"] == world.refs[0].url and saved["pdf_asset"] == pdf_url
    assert ("marketdesk-research", "ok", None) in world.health
    assert run(world)["published"] == 0  # terminal: never re-reviewed from the listing


def test_unknown_publisher_without_stored_pdf_publishes_and_does_not_download_one(world, db):
    world.refs = [make_ref("HeldNoPDF1", title="Routine recap")]
    world.folders = ["2026", "October", "Oct 26"]
    counts = run(world)
    saved = ledger(db, "HeldNoPDF1")
    assert counts["held"] == 0 and counts["published"] == 1 and counts["uploaded"] == 0
    assert saved["status"] == "published" and saved["pdf_asset"] is None and saved["pdf_sha256"] is None
    assert world.uploads == []
    assert not [call for call in world.calls if call[0] in ("download_pdf", "pdf_pages")]
    context = json.loads(outcome_row(db, "HeldNoPDF1")["context_json"])
    assert context["sourceUrl"] == world.refs[0].url


def test_fx_report_enters_grounded_copy_without_relevance_selection(world, db):
    world.refs = [make_ref('Drop000001', title='EURUSD note')]
    world.summary = ['# EURUSD: Range trade into the ECB']
    counts = run(world)
    assert counts['published'] == 1 and counts['dropped'] == 0
    assert ('copy_finding', None) in world.calls
    assert ledger(db, 'Drop000001')['status'] == 'published'

def test_unknown_publisher_publishes(world, db):
    world.refs = [make_ref("Unkn000001", title="Anon note")]
    world.folders = ["2026", "October", "Oct 26"]
    counts = run(world)
    assert counts["held"] == 0 and counts["published"] == 1
    assert ledger(db, "Unkn000001")["status"] == "published"


def test_duplicate_of_a_published_article_is_dropped(world, db):
    text = " ".join(f"word{n} flows positioning" for n in range(60))
    world.refs = [make_ref("Dupe000001", title="First", hours_ago=2), make_ref("Dupe000002", title="Second", hours_ago=1)]
    world.summary = [text]
    counts = run(world)
    assert counts["published"] == 1 and counts["dropped"] == 1
    assert ledger(db, "Dupe000002")["reason_code"] == "DUPLICATE_OF_PUBLISHED"
    assert ledger(db, "Dupe000001")["fingerprint"]


def test_full_source_reaches_copy_without_model_filter_and_published_outcome_is_recorded(world, db):
    world.refs = [make_ref("Pub0000001", title="Vol digest")]
    counts = run(world)
    assert counts["published"] == 1
    assert ("copy_finding", None) in world.calls
    calls = [c[0] for c in world.calls]
    assert "pdf_pages" not in calls and "download_pdf" not in calls
    assert calls.index("fetch_article") < calls.index("download_images") < calls.index("write_copy")
    out = outcome_row(db, "Pub0000001")
    assert out["outcome"] == "published" and out["posts"] == 1
    saved = ledger(db, "Pub0000001")
    assert saved["status"] == "published" and json.loads(saved["folders_json"])[-1] == "Acme Research"


def test_filtered_articles_count_against_the_per_cycle_cap(world, db):
    world.refs = [make_ref(f"Capd00000{n}", title=f"Recap {n}", hours_ago=n) for n in range(1, 5)]
    world.folders = ["2026", "October", "Oct 26"]
    counts = run(world, env={"MARKETDESK_MAX_PER_CYCLE": "2"})
    assert counts["published"] == 2 and counts["held"] == 0


def held_vote(article_id, vote_id="v1", comment="should be in the feed"):
    return (vote_id, "held", None, "marketdesk:" + article_id, article_id, "up", "[]", comment,
            json.dumps({"title": "Routine recap", "publisher": "Acme Research"}), "2026-10-26T15:00:00+00:00")


def test_should_have_published_vote_requeues_with_the_operator_note(world, db):
    old = make_ref("Vote000001", title="Routine recap", hours_ago=72)  # outside the lookback and off the listing
    world.refs = [make_ref("Vote000001", title="Routine recap", hours_ago=1)]
    world.folders = ["2026", "October", "Oct 26"]
    run(world)
    # Holds are removed (Joe McCann, Dec 15 2026), so seed the legacy held state this vote reopens.
    assert ledger(db, "Vote000001")["status"] == "published"
    db.execute("UPDATE marketdesk_articles SET status='held',reason_code='PUBLISHER_UNKNOWN' WHERE article_id='Vote000001'")
    db.execute("DELETE FROM research_post_sources")
    db.execute("DELETE FROM posts")
    world.refs = []
    world.feedback = [held_vote("Vote000001")]
    world.folders = ["2026", "October", "Oct 26", "Acme Research"]
    counts = run(world)
    assert counts["requeued"] == 1 and counts["published"] == 1
    assert world.outcomes[-1][1]["operator_note"]["comment"] == "should be in the feed"
    assert ledger(db, "Vote000001")["status"] == "published" and ledger(db, "Vote000001")["note"] is None
    assert store.feedback_handled() == {"v1"}
    assert run(world)["requeued"] == 0  # handled once
    assert old.article_id == "Vote000001"


def test_feedback_sync_preserves_examples_without_relevance_veto(world, db, tmp_path):
    world.root = tmp_path / "root"
    world.root.mkdir()
    world.feedback = [("v9", "post", "research-" + "a" * 32, None, "", "down", '["not_relevant"]', "too routine",
                       json.dumps({"title": "Acme recap", "publisher": "Acme Research", "series": "vol digest"}),
                       "2026-10-26T15:00:00+00:00")]
    world.refs = [make_ref("Lern000001", title="Vol digest")]
    run(world)
    from research import learn
    assert "too routine" in (world.root / learn.EXAMPLES).read_text()
    assert len(world.published) == 1


def test_feedback_fetch_failure_never_fails_the_cycle(world, db):
    def boom():
        raise RuntimeError("turso down")

    world.refs = [make_ref("Fbck000001", title="Vol digest")]
    deps = build_deps(world)
    deps.feedback_rows = boom
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts["published"] == 1


def test_spent_preview_quota_defers_without_failing_the_cycle(world, db):
    """marketdesk.ai's PDF preview allowance ran out (2026-10-27): wait for the reset, never fail the unit."""
    from research.marketdesk_scrape import ScrapeError
    world.refs = [make_ref("Qqqqqqqq01", hours_ago=1), make_ref("Qqqqqqqq02", hours_ago=2)]
    world.fetch_errors = {"Qqqqqqqq02": ScrapeError("preview_quota")}
    counts = run(world)
    assert counts["quota_deferred"] == 2 and counts["parked"] == 0 and counts["failed"] == 0
    saved = ledger(db, "Qqqqqqqq02")
    assert saved["status"] == "pending" and saved["attempts"] == 0 and saved["last_error"] == "preview_quota"
    waiting = ledger(db, "Qqqqqqqq01")
    assert waiting["status"] == "pending" and waiting["attempts"] == 0
    # A parked legacy error goes behind untried work, so it cannot starve other articles.
    counts = run(world)
    assert counts["published"] == 1 and counts["quota_deferred"] == 1 and counts["failed"] == 0
    assert ledger(db, "Qqqqqqqq01")["status"] == "published"
    assert run(world)["quota_deferred"] == 1
    assert ("marketdesk-research", "ok", None) in world.health
    world.fetch_errors = {}
    assert run(world)["published"] == 1
    assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 2


def test_article_publishes_from_summary_images_without_pdf(world, db):
    ref = make_ref("NEWPDFLESS1", title="Fed cuts")
    world.refs = [ref]
    world.no_pdf.add(ref.article_id)
    counts = run(world)
    assert counts["published"] == 1
    post = world.published[0]
    assert post["source"]["evidenceKind"] == "article"
    assert post["source"]["url"] == ref.url
    assert post["source"]["pages"] == []
    assert "summary" not in post["source"]
    assert post["images"]
    assert not any(c[0] == "pdf_pages" for c in world.calls)
    assert ledger(db, ref.article_id)["pdf_asset"] is None
    assert counts["uploaded"] == 0


def test_discovery_persists_every_listed_article_before_cycle_budget(world, db):
    world.refs = [make_ref(f"BACKLOG{i:04d}", title=f"Article {i}") for i in range(4)]
    run(world, {"MARKETDESK_MAX_PER_CYCLE": "1"})
    assert db.execute("SELECT count(*) FROM marketdesk_articles").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM marketdesk_articles WHERE status='pending'").fetchone()[0] == 3


def test_pending_backlog_runs_after_it_leaves_latest_listing(world, db):
    old = make_ref("OLDQUEUE001", hours_ago=100, title="Old backlog")
    store.claim(old)
    store.park(old.article_id, "preview_quota")
    world.refs = []
    counts = run(world)
    assert counts["published"] == 1
    assert ledger(db, old.article_id)["status"] == "published"


def test_hartnett_flow_show_publishes_when_the_copy_keeps_equity_words(world, db):
    macro = "Michael Hartnett. Hyperscaler capex leaves the index undervalued on an FCF valuation."
    world.refs = [make_ref("Hartnett0001", title="The Flow Show")]
    world.folders = ["2026", "November", "Nov 21", "BofA"]
    world.publisher = "BofA"
    world.summary = [macro]
    deps = build_deps(world)

    def write_copy(*, title, publisher, summary, body_text, images, finding=None):
        image_ids = [label for label, _ in images]
        return SimpleNamespace(title="Voice " + title, content=macro,
                               captions={i: f"caption {i}" for i in image_ids},
                               tags=["RATES", "MARKETDESK", "FED"],
                               provider="fake", model="fake-1", source_text=macro,
                               image_ids=tuple(image_ids))

    deps.write_copy = write_copy
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts["published"] == 1 and counts["held"] == 0
    assert ledger(db, "Hartnett0001")["status"] == "published"
    assert world.published[0]["source"]["publisher"] == "BofA"
    assert world.published[0]["source"]["fileName"] == "The Flow Show"


def test_bofa_single_stock_without_a_ticker_publishes_in_the_cycle(world, db):
    text = "Acme looks undervalued on an FCF valuation after hyperscaler capex."
    world.refs = [make_ref("BofaStock001", title="Acme initiation of coverage")]
    world.folders = ["2026", "November", "Nov 21", "BofA"]
    world.publisher = "BofA"
    world.summary = [text]
    counts = run(world)
    saved = ledger(db, "BofaStock001")
    assert counts["published"] == 1 and counts["held"] == 0 and saved["status"] == "published"


@pytest.mark.parametrize('members', [frozenset({'MU'}), None])
def test_unresolved_single_name_publishes_now_that_holds_are_removed(world, db, members):
    # This note's subject is unresolved: it was held before, and publishes since holds were removed.
    world.refs = [make_ref('Offbook001', title='Acme Corp (ACME) initiation')]
    world.summary = ['Acme Corp (ACME) Rating: BUY Price Target $50']
    deps = build_deps(world)
    deps.book_tickers = lambda: members
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    saved = ledger(db, 'Offbook001')
    assert counts['published'] == 1 and counts['held'] == 0 and saved['status'] == 'published'


def test_resolved_off_book_single_name_still_drops_before_images_copy_and_certification(world, db):
    world.refs = [make_ref('Offbook002', title='Robinhood (HOOD) earnings')]
    world.summary = ['Robinhood (HOOD) Rating: BUY Price Target $150']
    deps = build_deps(world)
    deps.book_tickers = lambda: frozenset({'MU'})
    def forbidden(*a, **kw):
        raise AssertionError('Ineligible issuer must stop before image or model work')
    deps.download_images = forbidden
    deps.write_copy = forbidden
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    saved = ledger(db, 'Offbook002')
    assert counts['published'] == 0 and counts['dropped'] == 1
    assert saved['status'] == 'dropped' and saved['reason_code'] == 'EQUITY_RESEARCH_NOT_IN_BOOK'
    assert not any(c[0] == 'certify' for c in world.calls)


def test_retired_relevance_holds_replay_automatically_outside_listing_once(world, db):
    old = make_ref('Replay0001', title='FX source report', hours_ago=100)
    store.discover([old])
    db.execute("UPDATE marketdesk_articles SET status='held',reason_code='NO_CANDIDATES',attempts=3 WHERE article_id=?", (old.article_id,))
    world.refs = []
    counts = run(world)
    assert counts['requeued'] == 1 and counts['published'] == 1
    assert ledger(db, old.article_id)['status'] == 'published'
    assert run(world)['requeued'] == 0 and len(world.published) == 1


def _seed_held(db, ref, reason, *, expired=False):
    store.discover([ref])
    db.execute("UPDATE marketdesk_articles SET status='held',reason_code=?,attempts=0 WHERE article_id=?",
               (reason, ref.article_id))
    db.execute("INSERT INTO research_outcomes (work_key,file_id,file_name,publisher,outcome,reason_codes,updated_at,held_at,expired_at) "
               "VALUES (?,?,?,?,?,?,?,?,?)",
               ("marketdesk:" + ref.article_id, ref.article_id, ref.title + ".pdf", "Acme Research",
                "dropped" if expired else "held", json.dumps([reason] + (["HELD_EXPIRED"] if expired else [])),
                "2026-12-14T10:00:00+00:00", "2026-12-14T10:00:00+00:00",
                "2026-12-15T10:00:00+00:00" if expired else None))


def test_currently_held_articles_replay_and_publish_once_holds_are_removed(world, db):
    held = make_ref('HeldNow001', title='Routine recap', hours_ago=3)
    _seed_held(db, held, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED')
    unknown = make_ref('HeldNow002', title='Anon recap', hours_ago=4)
    _seed_held(db, unknown, 'PUBLISHER_UNKNOWN')
    world.refs = []
    counts = run(world)
    assert counts['requeued'] == 2 and counts['published'] == 2 and counts['held'] == 0
    assert ledger(db, 'HeldNow001')['status'] == 'published'
    assert ledger(db, 'HeldNow002')['status'] == 'published'
    assert outcome_row(db, 'HeldNow001')['outcome'] == 'published'
    assert run(world)['requeued'] == 0 and len(world.published) == 2


def test_holds_expired_before_the_cutoff_are_not_replayed(world, db):
    old = make_ref('HeldOld001', title='Routine recap', hours_ago=80)
    _seed_held(db, old, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED', expired=True)
    db.execute("UPDATE research_outcomes SET expired_at='2026-12-13T21:59:59+00:00'")
    world.refs = []
    counts = run(world)
    assert counts['requeued'] == 0 and counts['published'] == 0
    assert ledger(db, 'HeldOld001')['status'] == 'held'


def test_replayed_hold_that_resolves_off_book_is_dropped_not_published(world, db):
    ref = make_ref('HeldBook01', title='Robinhood (HOOD) earnings', hours_ago=3)
    world.summary = ['Robinhood (HOOD) Rating: BUY Price Target $150']
    _seed_held(db, ref, 'EQUITY_RESEARCH_BOOK_UNAVAILABLE')
    world.refs = []
    deps = build_deps(world)
    deps.book_tickers = lambda: frozenset({'MU'})
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts['requeued'] == 1 and counts['published'] == 0 and counts['dropped'] == 1
    saved = ledger(db, 'HeldBook01')
    assert saved['status'] == 'dropped' and saved['reason_code'] == 'EQUITY_RESEARCH_NOT_IN_BOOK'


def test_hold_past_24h_but_not_yet_expired_is_replayed_before_the_expiry_sweep(world, db):
    from research import publish
    ref = make_ref('HeldDue001', title='Routine recap', hours_ago=30)
    _seed_held(db, ref, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED')
    db.execute("UPDATE research_outcomes SET held_at='2026-12-01T00:00:00+00:00', updated_at='2026-12-01T00:00:00+00:00'")
    world.refs = []
    deps = build_deps(world)
    deps.expire_stale_held = publish.expire_stale_held
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts['requeued'] == 1 and counts['published'] == 1
    assert ledger(db, 'HeldDue001')['status'] == 'published'
    assert outcome_row(db, 'HeldDue001')['outcome'] == 'published'


def _expire_outcome(db, article_id, expired_at):
    db.execute("UPDATE research_outcomes SET outcome='dropped', expired_at=?, "
               "reason_codes=json_insert(reason_codes, '$[#]', 'HELD_EXPIRED') WHERE work_key=?",
               (expired_at, 'marketdesk:' + article_id))


def _outcome_fields(db, article_id):
    row = db.execute("SELECT outcome, reason_codes, expired_at FROM research_outcomes WHERE work_key=?",
                     ('marketdesk:' + article_id,)).fetchone()
    return row[0], json.loads(row[1]), row[2]


@pytest.mark.parametrize('expired_at,replayed', [
    ('2026-12-13T21:59:59+00:00', False),
    ('2026-12-13T22:00:00+00:00', True),  # cutoff 2026-12-13T22:00:00Z is inclusive
    ('2026-12-13T14:00:00-08:00', True),  # same instant written with an offset
    ('2026-12-14T09:30:00Z', True),
])
def test_recently_expired_hold_cutoff_boundary(world, db, expired_at, replayed):
    ref = make_ref('HeldCut001', title='Routine recap', hours_ago=50)
    _seed_held(db, ref, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED')
    _expire_outcome(db, 'HeldCut001', expired_at)
    world.refs = []
    counts = run(world)
    if replayed:
        assert counts['requeued'] == 1 and counts['published'] == 1
        assert ledger(db, 'HeldCut001')['status'] == 'published'
        outcome, codes, expired = _outcome_fields(db, 'HeldCut001')
        assert outcome == 'published' and expired is None and 'HELD_EXPIRED' not in codes
    else:
        assert counts['requeued'] == 0 and counts['published'] == 0
        assert ledger(db, 'HeldCut001')['status'] == 'held'
        outcome, codes, expired = _outcome_fields(db, 'HeldCut001')
        assert outcome == 'dropped' and expired == expired_at and 'HELD_EXPIRED' in codes


def test_replaying_a_recently_expired_hold_clears_the_expired_fields(db):
    ref = make_ref('HeldClr001', title='Routine recap', hours_ago=50)
    _seed_held(db, ref, 'PUBLISHER_UNKNOWN')
    _expire_outcome(db, 'HeldClr001', '2026-12-14T12:00:00+00:00')
    before = _outcome_fields(db, 'HeldClr001')
    assert before[2] is not None and 'HELD_EXPIRED' in before[1]
    assert store.requeue_held() == 1
    assert ledger(db, 'HeldClr001')['status'] == 'pending'
    outcome, codes, expired = _outcome_fields(db, 'HeldClr001')
    assert expired is None and 'HELD_EXPIRED' not in codes and codes == ['PUBLISHER_UNKNOWN']
    assert store.requeue_held() == 0


def test_stop_during_the_first_pass_does_not_expire_holds_waiting_for_replay(world, db):
    from research import publish
    waiting = make_ref('HeldStop01', title='Routine recap', hours_ago=30)
    _seed_held(db, waiting, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED')
    db.execute("UPDATE research_outcomes SET held_at='2026-12-01T00:00:00+00:00', updated_at='2026-12-01T00:00:00+00:00'")
    recent = make_ref('HeldStop02', title='Routine recap', hours_ago=50)
    _seed_held(db, recent, 'PUBLISHER_UNKNOWN')
    _expire_outcome(db, 'HeldStop02', '2026-12-14T12:00:00+00:00')
    world.refs = []
    deps = build_deps(world)
    deps.expire_stale_held = publish.expire_stale_held

    def stopped(*args, **kwargs):
        raise job.CycleTerminated('terminated by SIGTERM')
    deps.writer_from_env = stopped  # stopped in the first Dropbox outbox drain, before the scrape
    with pytest.raises(job.CycleTerminated):
        job.run_cycle(env=dict(ENV), deps=deps)
    assert ledger(db, 'HeldStop01')['status'] == 'held'
    assert _outcome_fields(db, 'HeldStop01')[0] == 'held' and _outcome_fields(db, 'HeldStop01')[2] is None
    counts = run(world)
    assert counts['requeued'] == 2 and counts['published'] == 2
    assert ledger(db, 'HeldStop01')['status'] == 'published'
    assert ledger(db, 'HeldStop02')['status'] == 'published'


def test_replayed_hold_waiting_as_pending_is_not_expired_before_it_is_processed(db):
    from research import publish
    ref = make_ref('HeldPend01', title='Routine recap', hours_ago=30)
    _seed_held(db, ref, 'EQUITY_RESEARCH_SUBJECT_UNRESOLVED')
    db.execute("UPDATE research_outcomes SET held_at='2026-12-01T00:00:00+00:00', updated_at='2026-12-01T00:00:00+00:00'")
    assert store.requeue_held() == 1
    publish.expire_stale_held()
    assert _outcome_fields(db, 'HeldPend01')[0] == 'held' and _outcome_fields(db, 'HeldPend01')[2] is None


def test_copy_rejection_reasons_reach_the_ledger_and_research_health(world, db):
    from clients.model_ladder import ModelLadderExhausted
    from research import marketdesk_copy
    world.refs = [make_ref("Reject001", title="EURUSD source report")]
    world.summary = ["The curve moved 12bp."]
    deps = build_deps(world)
    secret = "sk-" + "n" * 24
    marker = "UNIQUE_DRAFT_BODY_" + secret

    def rejecting(**kwargs):
        def complete(prompt, **options):
            draft = {
                "title": "Rates source",
                "content": "The curve moved 999bp.\n\n" + marker,
                "captions": {key: "Curve positioning" for key, _ in kwargs["images"]},
                "tags": ["RATES"],
                "tickers": [],
            }
            assert options["accept"](draft) is False
            raise ModelLadderExhausted(
                "Model ladder exhausted. tried=anthropic:unparseable grok:network:ReadTimeout codex:http_429;"
            )
        return marketdesk_copy.write_copy(**kwargs, complete=complete)

    deps.write_copy = rejecting
    with pytest.raises(job.ArticlesFailed) as info:
        job.run_cycle(env=dict(ENV), deps=deps)
    saved = ledger(db, "Reject001")
    assert saved["status"] == "pending" and saved["attempts"] == 0
    assert "unsupported_number" in saved["last_error"] and "999" in saved["last_error"]
    assert secret not in saved["last_error"] and "UNIQUE_DRAFT_BODY" not in saved["last_error"]
    assert len(saved["last_error"]) <= 300
    health = research_errors(world)
    assert health and "unsupported_number" in health[0]
    assert secret not in health[0] and "UNIQUE_DRAFT_BODY" not in health[0]
    assert "unsupported_number" in str(info.value)


def test_all_suitable_policy_still_blocks_unsupported_generated_numbers(world, db):
    from research import marketdesk_copy
    world.refs = [make_ref('Factual001', title='EURUSD source report')]
    deps = build_deps(world)
    from clients.model_ladder import LadderResult
    def unsupported(**kwargs):
        def complete(prompt, **options):
            draft = {'title': 'Rates source', 'content': 'The curve moved 999bp.\n\nThat is the measured change.',
                     'captions': {key: 'Curve positioning' for key, _ in kwargs['images']},
                     'tags': ['RATES'], 'tickers': []}
            return LadderResult(data=draft, text='{}', provider='fake', model='fake')
        return marketdesk_copy.write_copy(**kwargs, complete=complete)
    deps.write_copy = unsupported
    with pytest.raises(job.ArticlesFailed):
        job.run_cycle(env=dict(ENV), deps=deps)
    saved = ledger(db, 'Factual001')
    assert saved['status'] == 'pending' and saved['attempts'] == 1
    assert world.published == []
    assert 'numeric' in saved['last_error'] or 'number' in saved['last_error']


def test_same_cycle_operator_vote_retains_note_before_automatic_policy_replay(world, db):
    ref = make_ref('VoteReplay1', title='FX source report', hours_ago=100)
    store.discover([ref])
    db.execute("UPDATE marketdesk_articles SET status='held',reason_code='NO_CANDIDATES',attempts=3 WHERE article_id=?", (ref.article_id,))
    world.refs = []
    world.feedback = [held_vote(ref.article_id, vote_id='same-cycle-vote', comment='Keep the hedge explicit')]
    counts = run(world)
    assert counts['requeued'] == 1 and counts['published'] == 1
    review = world.outcomes[-1][1]
    assert review['operator_note'] == {'kind': 'publish', 'comment': 'Keep the hedge explicit', 'feedback_id': 'same-cycle-vote'}
    assert store.feedback_handled() == {'same-cycle-vote'}
    assert ledger(db, ref.article_id)['status'] == 'published'
    assert len([c for c in world.calls if c[0] == 'fetch_article']) == 1
    assert run(world)['requeued'] == 0 and len(world.published) == 1


def test_broad_source_cannot_publish_generated_off_book_company_research(world,db):
    world.refs=[make_ref('BroadName1',title='Global macro strategy')]
    deps=build_deps(world)
    deps.book_tickers=lambda:frozenset({'MU'})
    deps.write_copy=lambda **kw:SimpleNamespace(title='TransUnion (TRU) earnings beat',content='Revenue rose 10%.',captions={},tags=[])
    deps.certify=lambda *a:pytest.fail('off-book draft must stop before Humanizer')
    counts=job.run_cycle(env=dict(ENV),deps=deps)
    assert counts['published']==0 and counts['dropped']==1
    assert ledger(db,'BroadName1')['reason_code']=='EQUITY_RESEARCH_NOT_IN_BOOK'


def test_crash_heal_does_not_restore_quarantined_provenance_without_live_copy(world,db):
    world.refs=[make_ref('NoLive001')]
    run(world)
    db.execute("UPDATE marketdesk_articles SET status='pending',post_id=NULL")
    db.execute('PRAGMA foreign_keys=OFF')
    db.execute('DELETE FROM posts')
    db.execute('PRAGMA foreign_keys=ON')
    counts=run(world)
    assert counts['healed']==0 and counts['published']==0
    assert ledger(db,'NoLive001')['status']=='dropped'


def test_crash_heal_rechecks_issuer_eligibility(world,db):
    world.refs=[make_ref('HealName1')]
    run(world)
    db.execute("UPDATE marketdesk_articles SET status='pending',post_id=NULL")
    db.execute("UPDATE posts SET title='TransUnion (TRU) earnings',content='Revenue rose 10%.'")
    deps=build_deps(world);deps.book_tickers=lambda:frozenset({'MU'})
    counts=job.run_cycle(env=dict(ENV),deps=deps)
    assert counts['healed']==0 and counts['published']==0
    assert ledger(db,'HealName1')['status']=='dropped'



def test_commit_time_admission_block_is_terminal_not_a_provider_retry(world,db):
    from research.publish import PublicationAdmissionError
    world.refs=[make_ref('LateBook1')]
    deps=build_deps(world)
    def blocked(post):
        raise PublicationAdmissionError('held','EQUITY_RESEARCH_BOOK_UNAVAILABLE',('HOOD',))
    deps.publish=blocked
    counts=job.run_cycle(env=dict(ENV),deps=deps)
    assert counts['published']==0 and counts['held']==1 and counts['failed']==0
    saved=ledger(db,'LateBook1')
    assert saved['status']=='held' and saved['reason_code']=='EQUITY_RESEARCH_BOOK_UNAVAILABLE'
    assert world.outcomes[-1][1]['publication_admission']['subjects']==['HOOD']
    assert world.published==[]


@pytest.mark.parametrize('stage', ['draft', 'certified', 'crash_heal'])
def test_caption_only_off_book_recommendation_is_blocked_at_each_final_boundary(world, db, stage):
    import json
    caption = 'Meta (META): Buy, price target $850.'
    world.refs = [make_ref('Caption01', title='Global macro strategy')]
    deps = build_deps(world)
    deps.book_tickers = lambda: frozenset({'HOOD'})
    if stage == 'crash_heal':
        job.run_cycle(env=dict(ENV), deps=deps)
        row = db.execute('SELECT post_id,provenance_json FROM research_post_sources').fetchone()
        source = json.loads(row[1])
        source['figures'][0]['caption'] = caption
        db.execute('UPDATE research_post_sources SET provenance_json=? WHERE post_id=?', (json.dumps(source), row[0]))
        db.execute("UPDATE marketdesk_articles SET status='pending',post_id=NULL")
    else:
        write = deps.write_copy
        def copied(**kwargs):
            copy = write(**kwargs)
            if stage == 'draft':
                copy.captions['i1'] = caption
            return copy
        deps.write_copy = copied
        certify = deps.certify
        def certified(post, copy):
            if stage == 'draft':
                pytest.fail('Off-book caption must stop before Humanizer')
            result = certify(post, copy)
            result['source']['figures'][0]['caption'] = caption
            return result
        deps.certify = certified
    counts = job.run_cycle(env=dict(ENV), deps=deps)
    assert counts['published'] == 0 and counts['healed'] == 0 and counts['dropped'] == 1
    assert ledger(db, 'Caption01')['reason_code'] == 'EQUITY_RESEARCH_NOT_IN_BOOK'
