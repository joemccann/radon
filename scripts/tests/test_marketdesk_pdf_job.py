"""A separately throttled archive cannot hold article publication hostage."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import RemoteDisconnected
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from textwrap import dedent
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from api.db_http import DbHttpError
from research import marketdesk_pdf_job as job
from research.marketdesk_auth import MarketDeskError

NOW = datetime(2026, 10, 27, 17, tzinfo=timezone.utc)


@contextmanager
def cycle(*args, **kwargs):
    yield SimpleNamespace(finished_at=None)


class Queue:
    def __init__(self):
        self.work = SimpleNamespace(article_id="ABCdef12345", token="lease")
        self.downloads = []
        self.retries = []
        self.claims = []
    def seed_missing(self, **kwargs):
        return 35
    def attach_downloads(self, **kwargs):
        return 0
    def claim_next(self, **kwargs):
        self.claims.append(kwargs)
        work, self.work = self.work, None
        return work
    def record_download(self, work, url, digest, **kwargs):
        self.downloads.append((work.article_id, url, digest))
        return True
    def retry(self, work, code, **kwargs):
        self.retries.append((code, kwargs))
    def blocked(self):
        return self.retries[-1][0] if self.retries else None


def deps(tmp_path, *, download=None):
    queue = Queue()
    asset = "/api/newsfeed/research/files/" + hashlib.sha256(b"%PDF-fake").hexdigest() + ".pdf"
    return SimpleNamespace(store=queue, open_session=lambda env: object(),
                           download=download or (lambda session, key: b"%PDF-fake"),
                           store_asset=lambda path: asset, read_asset=lambda name: b"%PDF-fake",
                           service_cycle=cycle, root=lambda: tmp_path, now=lambda: NOW)


def test_one_attempt_per_cycle_and_persisted_admission(tmp_path):
    dependency = deps(tmp_path)
    counts = job.run_cycle(env={"MARKETDESK_PDF_MIN_INTERVAL_SECONDS": "1801"}, deps=dependency)
    assert counts == {"seeded": 35, "attached": 0, "downloaded": 1, "throttled": 0}
    assert len(dependency.store.claims) == len(dependency.store.downloads) == 1
    assert dependency.store.claims[0]["interval_seconds"] == 1801
    assert (tmp_path / "jobs/marketdesk-pdfs/state.json").is_file()
    assert (tmp_path / "jobs/marketdesk-pdfs/findings.jsonl").is_file()
    assert (tmp_path / "jobs/marketdesk-pdfs/SUMMARY.md").is_file()


def test_no_work_does_not_authenticate_or_download(tmp_path):
    dependency = deps(tmp_path)
    dependency.store.work = None
    dependency.open_session = lambda env: pytest.fail("throttle must happen before sign in")
    assert job.run_cycle(env={}, deps=dependency)["throttled"] == 1


@pytest.mark.parametrize("code", ["preview_quota", "download_quota"])
def test_persisted_allowance_backoff_keeps_error_and_exits_zero(tmp_path, monkeypatch, capsys, code):
    """A durable provider allowance is already the error row. Exit 1 pages P1."""
    recorded = []

    @contextmanager
    def recording(*args, **kwargs):
        try:
            yield SimpleNamespace(finished_at=None)
        except BaseException as exc:
            recorded.append(str(exc))
            raise

    dependency = deps(tmp_path)
    dependency.service_cycle = recording
    dependency.store.work = None
    dependency.store.blocked = lambda: code
    dependency.open_session = lambda env: pytest.fail("persisted allowance must not sign in")
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert recorded == ["PDF archive deferred: " + code]
    assert "PDF archive deferred: " + code in capsys.readouterr().err


def test_preview_quota_download_exits_zero_after_durable_retry(tmp_path, monkeypatch):
    def fail(session, key):
        raise MarketDeskError("preview_quota")

    dependency = deps(tmp_path, download=fail)
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert dependency.store.retries[0][0] == "preview_quota"
    assert dependency.store.retries[0][1]["backoff_seconds"] == 900
    assert not dependency.store.downloads


@pytest.mark.parametrize("code", ["http_500", "http_503"])
def test_persisted_provider_5xx_backoff_keeps_error_and_exits_zero(tmp_path, monkeypatch, capsys, code):
    """A durable provider 5xx is already the error row. Exit 1 pages P1."""
    recorded = []

    @contextmanager
    def recording(*args, **kwargs):
        try:
            yield SimpleNamespace(finished_at=None)
        except BaseException as exc:
            recorded.append(str(exc))
            raise

    dependency = deps(tmp_path)
    dependency.service_cycle = recording
    dependency.store.work = None
    dependency.store.blocked = lambda: code
    dependency.open_session = lambda env: pytest.fail("persisted provider 5xx must not sign in")
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert recorded == ["PDF archive deferred: " + code]
    assert "PDF archive deferred: " + code in capsys.readouterr().err


def test_http_500_download_exits_zero_after_durable_retry(tmp_path, monkeypatch):
    def fail(session, key):
        raise MarketDeskError("http_500")

    dependency = deps(tmp_path, download=fail)
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert dependency.store.retries[0][0] == "http_500"
    assert 900 <= dependency.store.retries[0][1]["backoff_seconds"] < 21600
    assert not dependency.store.downloads


@pytest.mark.parametrize("code", ["not_pdf", "http_404"])
def test_non_allowance_deferral_still_fails_the_oneshot(tmp_path, monkeypatch, code):
    dependency = deps(tmp_path)
    dependency.store.work = None
    dependency.store.blocked = lambda: code
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 1


def test_persisted_unauthenticated_backoff_keeps_error_and_exits_zero(tmp_path, monkeypatch, capsys):
    """A stored unauthenticated throttle is already the error row. Exit 1 pages every timer fire."""
    recorded = []

    @contextmanager
    def recording(*args, **kwargs):
        try:
            yield SimpleNamespace(finished_at=None)
        except BaseException as exc:
            recorded.append(str(exc))
            raise

    dependency = deps(tmp_path)
    dependency.service_cycle = recording
    dependency.store.work = None
    dependency.store.blocked = lambda: "unauthenticated"
    dependency.open_session = lambda env: pytest.fail("persisted unauthenticated must not sign in")
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert recorded == ["PDF archive deferred: unauthenticated"]
    assert "PDF archive deferred: unauthenticated" in capsys.readouterr().err


def test_blob_unauthenticated_still_fails_the_oneshot(tmp_path, monkeypatch):
    def fail(session, key):
        raise MarketDeskError("unauthenticated")

    dependency = deps(tmp_path, download=fail)
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 1
    assert dependency.store.retries[0][0] == "unauthenticated"
    assert dependency.store.retries[0][1]["backoff_seconds"] == 3600


@pytest.mark.parametrize("message", [
    "login_transport",
    "Firebase transport unavailable or timed out",
    "MarketDesk sign-in failed: Firebase transport unavailable or timed out",
    "MarketDesk sign-in failed: Firebase transport unavailable or timed out; Firebase transport unavailable or timed out",
])
def test_sign_in_transport_is_not_an_account_suspension(tmp_path, monkeypatch, capsys, message):
    """A sign-in read timeout is not an account refusal. Exit 1 pages P1 and doubles the pace."""
    from research.marketdesk_auth import MarketDeskAuthError

    dependency = deps(tmp_path)
    calls = []
    released = []
    first = SimpleNamespace(article_id="ABCdef12345", token="lease-1")
    second = SimpleNamespace(article_id="ABCdef12346", token="lease-2")
    dependency.store.claim_batch = lambda **kwargs: [first, second]
    dependency.store.release = lambda work, **kwargs: released.append(work.article_id)

    def open_session(env):
        calls.append(message)
        raise MarketDeskAuthError(message)

    dependency.open_session = open_session
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert calls == [message]
    assert released == ["ABCdef12346"]
    assert dependency.store.retries[0][0] == "http_transport"
    assert dependency.store.retries[0][1]["backoff_seconds"] == 900
    assert "PDF archive deferred: http_transport" in capsys.readouterr().err


@pytest.mark.parametrize("message", [
    "refresh token rejected (HTTP 400)",
    "MarketDesk sign-in failed: refresh token rejected (HTTP 400)",
    "MarketDesk sign-in failed: refresh token rejected (HTTP 400); Firebase transport unavailable or timed out",
    "login rejected (HTTP 401)",
    "no MarketDesk credentials configured",
])
def test_auth_rejection_still_fails_the_oneshot(tmp_path, monkeypatch, message):
    from research.marketdesk_auth import MarketDeskAuthError

    dependency = deps(tmp_path)

    def open_session(env):
        raise MarketDeskAuthError(message)

    dependency.open_session = open_session
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 1
    assert dependency.store.retries[0][0] == "unauthenticated"
    assert dependency.store.retries[0][1]["backoff_seconds"] == 3600


def test_unexpected_cycle_error_still_fails_the_oneshot(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(job, "run_cycle", boom)
    assert job.main([]) == 1


def _chained(message, cause):
    error = DbHttpError(message)
    error.__cause__ = cause
    return error


def _raising_cycle(tmp_path, monkeypatch, error):
    recorded = []

    @contextmanager
    def recording(*args, **kwargs):
        try:
            yield SimpleNamespace(finished_at=None)
        except BaseException as exc:
            recorded.append(str(exc))
            raise

    dependency = deps(tmp_path)

    def seed_missing(**kwargs):
        raise error

    dependency.store.seed_missing = seed_missing
    dependency.service_cycle = recording
    dependency.open_session = lambda env: pytest.fail("a database failure must not sign in")
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    return recorded


@pytest.mark.parametrize("cause", [
    TimeoutError("The read operation timed out"),
    RemoteDisconnected("Remote end closed connection without response"),
    URLError("timed out"),
])
def test_db_transport_blip_keeps_error_and_exits_zero(tmp_path, monkeypatch, capsys, cause):
    """A chained Turso wire error is already the error row. Exit 1 pages P1."""
    error = _chained("research transaction transport failed: " + type(cause).__name__, cause)
    recorded = _raising_cycle(tmp_path, monkeypatch, error)
    assert job.main([]) == 0
    assert recorded == ["research transaction transport failed: " + type(cause).__name__]
    assert "cycle transport non-fatal: " + type(cause).__name__ in capsys.readouterr().err


def test_transport_message_without_cause_still_fails_the_oneshot(tmp_path, monkeypatch):
    error = DbHttpError("research transaction transport failed: TimeoutError")
    _raising_cycle(tmp_path, monkeypatch, error)
    assert job.main([]) == 1


def test_statement_db_error_still_fails_the_oneshot(tmp_path, monkeypatch):
    _raising_cycle(tmp_path, monkeypatch, DbHttpError("no such table"))
    assert job.main([]) == 1


def test_runtime_error_chained_from_timeout_still_fails_the_oneshot(tmp_path, monkeypatch):
    error = RuntimeError("db down")
    error.__cause__ = TimeoutError("The read operation timed out")
    _raising_cycle(tmp_path, monkeypatch, error)
    assert job.main([]) == 1


@pytest.mark.parametrize("code", ["download_quota", "preview_quota", "http_429"])
def test_provider_failure_backoff_is_visible_and_durable(tmp_path, code):
    def fail(session, key):
        raise MarketDeskError(code)
    dependency = deps(tmp_path, download=fail)
    with pytest.raises(job.DownloadDeferred, match=code):
        job.run_cycle(env={}, deps=dependency)
    assert dependency.store.retries[0][0] == code
    assert dependency.store.retries[0][1]["backoff_seconds"] >= 900
    assert not dependency.store.downloads


def test_restart_heals_receipt_without_consuming_second_download(tmp_path):
    dependency = deps(tmp_path)
    original = dependency.store.record_download
    dependency.store.record_download = lambda *args, **kwargs: (_ for _ in ()).throw(ConnectionError("db down"))
    with pytest.raises(ConnectionError):
        job.run_cycle(env={}, deps=dependency)
    dependency.store.record_download = original
    dependency.store.work = SimpleNamespace(article_id="ABCdef12345", token="newlease")
    dependency.download = lambda *args: pytest.fail("PDF already durably saved")
    dependency.open_session = lambda env: pytest.fail("receipt recovery is local")
    assert job.run_cycle(env={}, deps=dependency)["downloaded"] == 1


def test_pdf_content_is_verified_before_asset_commit(tmp_path):
    dependency = deps(tmp_path, download=lambda *args: b"<html>login</html>")
    dependency.store_asset = lambda path: pytest.fail("HTML must not be stored as PDF")
    with pytest.raises(job.DownloadDeferred, match="not_pdf"):
        job.run_cycle(env={}, deps=dependency)


def test_default_download_uses_existing_authorized_pdf_transport():
    class Session:
        def previews_available(self):
            return True
        def blob(self, path, *, limit):
            assert path == "/files/ABCdef12345/blob"
            assert limit == job.MAX_PDF_BYTES
            return b"%PDF-real", "application/pdf"
    assert job.download_pdf(Session(), "ABCdef12345") == b"%PDF-real"


def test_default_download_preserves_provider_allowance_denial():
    class Session:
        def previews_available(self):
            return True
        def blob(self, path, *, limit):
            assert path == "/files/ABCdef12345/blob"
            raise MarketDeskError("preview_quota")
    with pytest.raises(MarketDeskError, match="preview_quota"):
        job.download_pdf(Session(), "ABCdef12345")


@pytest.mark.parametrize("stage", ["receipt", "wal", "database"])
def test_sigkill_at_each_ack_boundary_resumes_without_second_download(tmp_path, stage):
    """Three actual SIGKILLs cover the receipt/WAL/DB acknowledgement windows."""
    worker = tmp_path / "worker.py"
    worker.write_text(dedent('''
        from contextlib import contextmanager
        from datetime import datetime,timezone
        import hashlib,os,sys,time
        from pathlib import Path
        from types import SimpleNamespace
        from research import marketdesk_pdf_job as job
        root=Path(sys.argv[1]); stage=sys.argv[2]
        def boundary(name):
            if stage==name:
                (root/'ready').write_text(name)
                while True: time.sleep(.05)
        @contextmanager
        def cycle(*a,**k): yield SimpleNamespace(finished_at=None)
        class Store:
            def seed_missing(self,**k): return 0
            def attach_downloads(self,**k): return 0
            def claim_next(self,**k):
                return None if (root/'ack').exists() else SimpleNamespace(article_id='ABCdef12345',token='new')
            def record_download(self,*a,**k):
                (root/'ack').write_text('1'); boundary('database'); return True
            def retry(self,*a,**k): raise AssertionError('unexpected retry')
            def blocked(self): return None
        def download(*a):
            with (root/'requests').open('a') as out: out.write('download\\n'); out.flush(); os.fsync(out.fileno())
            return b'%PDF-real'
        def asset(path):
            data=path.read_bytes(); digest=hashlib.sha256(data).hexdigest()
            (root/(digest+'.pdf')).write_bytes(data)
            return job.ASSET_PREFIX+digest+'.pdf'
        save=job.atomic_save
        def save_receipt(*a,**k):
            result=save(*a,**k); boundary('receipt'); return result
        job.atomic_save=save_receipt
        record=job.CheckpointedJob.record_finding
        def record_wal(self,*a,**k):
            result=record(self,*a,**k); boundary('wal'); return result
        job.CheckpointedJob.record_finding=record_wal
        deps=SimpleNamespace(store=Store(),open_session=lambda env: object(),download=download,store_asset=asset,
            read_asset=lambda name:(root/name).read_bytes(),service_cycle=cycle,root=lambda:root,
            now=lambda:datetime.now(timezone.utc))
        job.run_cycle(env={},deps=deps)
    '''))
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    child = subprocess.Popen([sys.executable, str(worker), str(tmp_path), stage], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "ready").exists() and time.monotonic() < deadline and child.poll() is None:
            time.sleep(.01)
        assert (tmp_path / "ready").exists(), child.communicate(timeout=1)
        os.kill(child.pid, signal.SIGKILL)
        child.communicate(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)
    resumed = subprocess.run([sys.executable, str(worker), str(tmp_path), "resume"], env=env,
                             capture_output=True, text=True, timeout=10)
    assert resumed.returncode == 0, resumed.stderr
    assert (tmp_path / "requests").read_text().splitlines() == ["download"]
    assert (tmp_path / "ack").read_text() == "1"
    wal = (tmp_path / "jobs/marketdesk-pdfs/findings.jsonl").read_text().splitlines()
    assert len(wal) == 1
    assert json.loads(wal[0])["asset"].endswith(".pdf")


@pytest.mark.parametrize("value,expected", [(None, 300), ("300", 300), ("1", 300), ("garbage", 300), ("1800", 1800), ("900", 900)])
def test_min_interval_env_is_a_floor(value, expected):
    env = {} if value is None else {"MARKETDESK_PDF_MIN_INTERVAL_SECONDS": value}
    assert job._interval(env) == expected


@pytest.mark.parametrize("code", ["preview_quota", "download_quota", "http_429"])
def test_account_limit_refusals_request_at_least_six_hour_backoff(tmp_path, code):
    def fail(session, key):
        raise MarketDeskError(code)
    dependency = deps(tmp_path, download=fail)
    with pytest.raises(job.DownloadDeferred):
        job.run_cycle(env={}, deps=dependency)
    assert dependency.store.retries[0][1]["backoff_seconds"] == 900


def test_exhausted_account_is_checked_before_any_pdf_request():
    class Session:
        def previews_available(self):
            return False
        def blob(self, *args, **kwargs):
            pytest.fail("exhausted account must not request PDF bytes")
    with pytest.raises(MarketDeskError, match="preview_quota"):
        job.download_pdf(Session(), "ABCdef12345")


@pytest.mark.parametrize("value,expected", [("3600", 3600), ("999999", 86400)])
def test_min_interval_env_cannot_exceed_the_ceiling(value, expected):
    assert job._interval({"MARKETDESK_PDF_MIN_INTERVAL_SECONDS": value}) == expected


def test_missing_book_context_never_authenticates_or_downloads(tmp_path):
    dependency = deps(tmp_path)
    dependency.store.claim_next = lambda **kw: (_ for _ in ()).throw(job.SelectionUnavailable("book_unavailable"))
    dependency.open_session = lambda env: pytest.fail("unknown selection must not authenticate")
    with pytest.raises(job.DownloadDeferred, match="book_unavailable"):
        job.run_cycle(env={}, deps=dependency)


def test_deferred_account_error_remains_visible_without_retrying_network(tmp_path):
    dependency = deps(tmp_path)
    dependency.store.work = None
    dependency.store.retries = [("preview_quota", {})]
    dependency.open_session = lambda env: pytest.fail("persisted cooldown must not authenticate")
    with pytest.raises(job.DownloadDeferred, match="preview_quota"):
        job.run_cycle(env={}, deps=dependency)


def test_invalid_id_is_rejected_before_allowance_query():
    with pytest.raises(MarketDeskError, match="bad_ref"):
        job.download_pdf(object(), "../private")


def test_default_dependencies_are_the_managed_archive_components():
    dependency = job.default_deps()
    from research import marketdesk_pdf_store
    assert dependency.store is marketdesk_pdf_store
    assert dependency.download is job.download_pdf


@pytest.mark.parametrize("failure", ["too_large", "digest_mismatch"])
def test_uncommitted_pdf_assets_cannot_be_acknowledged(tmp_path, monkeypatch, failure):
    dependency = deps(tmp_path)
    if failure == "too_large":
        monkeypatch.setattr(job, "MAX_PDF_BYTES", 4)
    else:
        dependency.store_asset = lambda path: "/api/newsfeed/research/files/" + "0"*64 + ".pdf"
    with pytest.raises(job.DownloadDeferred):
        job.run_cycle(env={}, deps=dependency)
    assert not dependency.store.downloads
    assert not list((tmp_path/'marketdesk/pdf-receipts').glob('pdf-*'))


@pytest.mark.parametrize("corruption", ["oversized", "wrong_asset", "wrong_bytes", "read_error", "non_object", "symlink"])
def test_corrupt_receipts_do_not_suppress_a_real_download(tmp_path, corruption):
    dependency = deps(tmp_path)
    root = job._receipts_root(tmp_path)
    receipt = root / 'ABCdef12345.json'
    digest = hashlib.sha256(b'%PDF-fake').hexdigest()
    record = {"asset":job.ASSET_PREFIX+digest+'.pdf',"digest":digest}
    if corruption == "oversized":
        receipt.write_text('x'*4097)
    elif corruption == "symlink":
        receipt.symlink_to(tmp_path/'elsewhere')
    else:
        if corruption == "wrong_asset":
            record['asset'] = '/elsewhere'
        if corruption == "non_object":
            receipt.write_text('[]')
        else:
            job.atomic_save(str(receipt), record)
        if corruption == "wrong_bytes":
            dependency.read_asset = lambda name:b'%PDF-changed'
        if corruption == "read_error":
            dependency.read_asset = lambda name: (_ for _ in ()).throw(OSError('unavailable'))
    assert job._receipt(receipt, dependency) is None


def test_receipt_directories_reject_symlink_escape(tmp_path):
    (tmp_path/'marketdesk').symlink_to(tmp_path/'outside')
    with pytest.raises(ValueError, match="receipt directory"):
        job._receipts_root(tmp_path)


@pytest.mark.parametrize("outcome", ["success", "deferred", "unexpected", "terminated"])
def test_command_exit_and_sanitized_errors_restore_signal_handler(monkeypatch, capsys, outcome):
    previous = signal.getsignal(signal.SIGTERM)
    def run():
        if outcome == "deferred":
            raise job.DownloadDeferred('PDF archive deferred: not_pdf')
        if outcome == "unexpected":
            raise RuntimeError('signed private secret')
        if outcome == "terminated":
            os.kill(os.getpid(),signal.SIGTERM)
        return {'downloaded':1}
    monkeypatch.setattr(job, "run_cycle", run)
    assert job.main([]) == {'success':0,'deferred':1,'unexpected':1,'terminated':143}[outcome]
    assert signal.getsignal(signal.SIGTERM) == previous
    out = capsys.readouterr()
    assert 'signed private secret' not in out.err + out.out


def test_file_missing_retires_the_item_without_an_error_row_or_failed_oneshot(tmp_path, monkeypatch, capsys):
    """marketdesk.ai answers 500 "Cannot read properties of null (reading 'path')" for a file it has
    no bytes for. That is terminal for the item, not a provider outage: no deferral, no error row."""
    recorded = []

    @contextmanager
    def recording(*args, **kwargs):
        try:
            yield SimpleNamespace(finished_at=None)
        except BaseException as exc:
            recorded.append(str(exc))
            raise

    def fail(session, key):
        raise MarketDeskError("file_missing")

    dependency = deps(tmp_path, download=fail)
    dependency.service_cycle = recording
    dependency.store.blocked = lambda: None
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert recorded == []
    assert dependency.store.retries[0][0] == "file_missing"
    assert not dependency.store.downloads
    assert "ABCdef12345 retired: file_missing" in capsys.readouterr().err


def test_file_missing_does_not_hide_a_real_failure_in_the_same_batch(tmp_path):
    class Batch(Queue):
        def claim_batch(self, **kwargs):
            return [SimpleNamespace(article_id="ABCdef12345", token="a"),
                    SimpleNamespace(article_id="XYZabc12345", token="b")]

    def fail(session, key):
        raise MarketDeskError("file_missing" if key == "ABCdef12345" else "not_pdf")

    dependency = deps(tmp_path, download=fail)
    dependency.store = Batch()
    with pytest.raises(job.DownloadDeferred, match="not_pdf"):
        job.run_cycle(env={}, deps=dependency)
    assert [code for code, _ in dependency.store.retries] == ["file_missing", "not_pdf"]


def _breach_cycle(breach):
    rows = []

    class Store(Queue):
        def claim_batch(self, **kwargs):
            return []
        def backlog_breach(self, **kwargs):
            return breach

    @contextmanager
    def recording(*args, **kwargs):
        handle = SimpleNamespace(finished_at=None, warning=None)
        try:
            yield handle
        except BaseException as exc:
            rows.append(("error", str(exc)))
            raise
        rows.append(("warn", handle.warning, handle.finished_at) if handle.warning else ("ok", handle.finished_at))

    dependency = deps(Path("/nonexistent"))
    dependency.store = Store()
    dependency.service_cycle = recording
    return dependency, rows


def test_draining_backlog_reports_warn_and_exits_zero(monkeypatch):
    from research.marketdesk_pdf_store import BacklogBreach
    message = "PDF archive backlog: pending=588 oldest_h=258 growing=0 stalled=0"
    dependency, rows = _breach_cycle(BacklogBreach(message, paging=False))
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    assert job.main([]) == 0
    assert rows == [("warn", message, NOW.isoformat())]


def test_growing_backlog_still_records_error(monkeypatch):
    from research.marketdesk_pdf_store import BacklogBreach
    message = "PDF archive backlog: pending=900 oldest_h=30 growing=1 stalled=0"
    dependency, rows = _breach_cycle(BacklogBreach(message, paging=True))
    monkeypatch.setattr(job, "default_deps", lambda: dependency)
    job.main([])
    assert rows == [("error", message)]


@pytest.mark.parametrize("has_work", [False, True])
def test_backlog_uses_claim_timestamp_on_both_cycle_paths(tmp_path, has_work):
    from datetime import timedelta

    dependency = deps(tmp_path)
    claimed = []
    checked = []
    work = dependency.store.work
    dependency.store.claim_batch = lambda **kwargs: claimed.append(kwargs["now"]) or ([work] if has_work else [])
    dependency.store.backlog_breach = lambda **kwargs: checked.append(kwargs["now"])
    ticks = iter(NOW + timedelta(seconds=i) for i in range(20))
    dependency.now = lambda: next(ticks)
    counts = job.run_cycle(env={}, deps=dependency)
    assert counts["downloaded"] == int(has_work)
    assert checked == claimed == [NOW + timedelta(seconds=2)]
