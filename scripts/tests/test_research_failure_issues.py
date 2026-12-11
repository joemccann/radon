"""Research failure issues: thresholds, counts-only text, and GitHub transitions."""
from __future__ import annotations

import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from research import cut_report, failure_issues as fi

NOW = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
REPO = fi.DEFAULT_REPO
WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/research-failure-issues.yml"
CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_PYTHON_SHA = "5fda3b95a4ea91299a34e894583c3862153e4b97"
SECRET = "https://marketdesk.ai/library/abcd1234ef567890 Desk Note.pdf article The Fed Cuts"
HOSTILE = f"listing_gap: missed rows {SECRET}"


def _at(minutes: int) -> datetime:
    return NOW - timedelta(minutes=minutes)


def _row(service, state, message, *, age_min=0, finished_min=0):
    start = _at(age_min)
    return fi.HealthRow(service, state, message, NOW, start, start + timedelta(minutes=finished_min))


def _event(service, state, message, age_min):
    return fi.HealthEvent(service, state, message, _at(age_min))


def _snap(**kwargs):
    base = dict(health={}, events=[], no_summary_today=0, no_summary_newest=None,
                pending=0, due=0, oldest_pending_at=None)
    base.update(kwargs)
    return fi.Snapshot(**base)


def _findings(snapshot, **kwargs):
    return {(item.service, item.kind): item for item in fi.build_findings(snapshot, NOW, **kwargs)}


def _issue(number, service, kind, *, state="open", signature=None, closed_hours_ago=None, comments=None, body=None):
    fp = f"<!-- radon-research-fp: research-failure:{service}:{kind} -->"
    counts = f"<!-- radon-research-counts: {signature} -->" if signature else ""
    closed_at = None if closed_hours_ago is None else NOW - timedelta(hours=closed_hours_ago)
    return fi.Issue(
        number=number,
        state=state,
        body=body if body is not None else f"Service: {service}\n{fp}\n{counts}\n",
        comments=list(comments or []),
        closed_at=closed_at,
    )


def _ops(actions):
    return {(action.op, action.service, action.kind): action for action in actions}


class FakeGithub:
    def __init__(self, issues=None):
        self.issues = list(issues or [])
        self.writes = []

    def load_issues(self, now):
        return self.issues

    def ensure_labels(self):
        self.writes.append(("labels",))

    def perform(self, action):
        self.writes.append((action.op, action.number, action.title, action.body, tuple(action.labels)))


def _patch_runtime(monkeypatch, snapshot, github=None):
    monkeypatch.setattr(fi, "now_utc", lambda: NOW)
    monkeypatch.setattr(fi, "load_snapshot", lambda now: snapshot)
    monkeypatch.setattr(fi, "connect_github", lambda repo: github)


def _public(actions):
    return "\n".join(action.title + "\n" + action.body for action in actions)


def test_statements_are_select_only_and_carry_no_identity_columns():
    for sql in fi.SQL_STATEMENTS:
        fi.assert_select(sql)
        assert fi._IDENTITY_COLUMN.search(sql) is None
    with pytest.raises(ValueError):
        fi.assert_select("DELETE FROM service_health")
    with pytest.raises(ValueError):
        fi.assert_select("SELECT 1; DELETE FROM service_health")
    with pytest.raises(ValueError):
        fi.assert_select("UPDATE service_health SET state = 'ok'")


def test_non_select_never_calls_turso(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("turso called")

    monkeypatch.setattr(cut_report.urllib.request, "urlopen", boom)
    with pytest.raises(ValueError):
        fi.query_turso("libsql://db.invalid", "token", "INSERT INTO service_health VALUES ('x')", ())


@pytest.mark.parametrize("service,state,message,kind,label", [
    ("uw-research", "error", "Research datasets incomplete; retained observations remain available", "uw_incomplete", "autofix-candidate"),
    ("marketdesk-research", "error", "listing_gap: the library listing does not reach the newest known article", "listing_gap", "autofix-candidate"),
    ("marketdesk-pdf", "error", "research transaction transport failed: TimeoutError", "transaction_timeout", "autofix-candidate"),
    ("marketdesk-pdf", "error", "PDF archive backlog: pending=80 oldest_h=30 growing=1 stalled=1 capped=0", "backlog", "autofix-candidate"),
    ("marketdesk-pdf", "warn", "PDF archive backlog: pending=80 oldest_h=30 growing=1 stalled=0 capped=1", "backlog_capped", "ops-transient"),
    ("marketdesk-pdf", "error", "PDF archive deferred: http_500", "pdf_http_500", "ops-transient"),
    ("marketdesk-research", "error", "terminated by SIGTERM: the cycle exceeded its time budget or was stopped", "time_budget_sigterm", "ops-transient"),
    ("marketdesk-research", "error", "Model gateway unavailable", "gateway_unavailable", "ops-transient"),
    ("marketdesk-research", "error", "Gateway returned an incomplete or invalid model response", "gateway_invalid_response", "ops-transient"),
    ("marketdesk-research", "error", "Model ladder exhausted. tried=none", "ladder_exhausted", "ops-transient"),
    ("marketdesk-research", "warn", "3 of 3 articles failed; last error: no_summary", None, None),
    ("marketdesk-pdf", "ok", "PDF archive backlog: pending=1 oldest_h=1 growing=0 stalled=0 capped=0", None, None),
])
def test_classify_kinds_and_labels(service, state, message, kind, label):
    assert fi.classify(service, state, message) == kind
    if kind:
        assert fi.issue_label(kind) == label


def test_unknown_payload_is_not_a_finding():
    snapshot = _snap(health={
        "marketdesk-research": _row("marketdesk-research", "error", f"boom {SECRET}", age_min=300),
    }, events=[_event("marketdesk-research", "error", f"boom {SECRET}", 300)])
    findings = _findings(snapshot)
    assert all(not item.active for item in findings.values())
    assert SECRET not in _public(fi.plan(list(findings.values()), [], NOW))


def test_uw_persistence_two_runs_or_ninety_minutes():
    one = _snap(health={"uw-research": _row("uw-research", "error", "incomplete", age_min=30, finished_min=0)},
                events=[_event("uw-research", "error", "incomplete", 30)])
    assert _findings(one)[("uw-research", "uw_incomplete")].active is False

    boundary = _snap(health={"uw-research": _row("uw-research", "error", "incomplete", age_min=89, finished_min=0)},
                     events=[_event("uw-research", "error", "incomplete", 89)])
    assert _findings(boundary)[("uw-research", "uw_incomplete")].active is False

    aged = _snap(health={"uw-research": _row("uw-research", "error", "incomplete", age_min=90, finished_min=0)},
                 events=[_event("uw-research", "error", "incomplete", 90)])
    assert _findings(aged)[("uw-research", "uw_incomplete")].active is True # pragma: allowlist secret

    second = _snap(
        health={"uw-research": _row("uw-research", "error", "incomplete", age_min=60, finished_min=60)},
        events=[_event("uw-research", "error", "incomplete", 60)],
    )
    found = _findings(second)[("uw-research", "uw_incomplete")]
    assert found.active is True # pragma: allowlist secret
    assert found.label == "autofix-candidate"
    assert found.counts["runs"] == 2


def test_pdf_backlog_error_warn_and_cap():
    error = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "error",
                                        "PDF archive backlog: pending=80 oldest_h=40 growing=1 stalled=1 capped=0",
                                        age_min=5)},
        events=[_event("marketdesk-pdf", "error",
                       "PDF archive backlog: pending=80 oldest_h=40 growing=1 stalled=1 capped=0", 5)],
        pending=80, due=12, oldest_pending_at=_at(40 * 60),
    )
    found = _findings(error)[("marketdesk-pdf", "backlog")]
    assert found.active is True and found.label == "autofix-candidate" # pragma: allowlist secret
    assert found.counts["pending"] == 80 and found.counts["due"] == 12
    assert found.counts["oldest_pending_h"] == 40

    short_warn = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "warn",
                                        "PDF archive backlog: pending=50 oldest_h=25 growing=0 stalled=0 capped=0",
                                        age_min=5 * 60)},
        events=[_event("marketdesk-pdf", "warn",
                       "PDF archive backlog: pending=50 oldest_h=25 growing=0 stalled=0 capped=0", 5 * 60)],
    )
    assert _findings(short_warn)[("marketdesk-pdf", "backlog")].active is False

    long_warn = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "warn",
                                        "PDF archive backlog: pending=50 oldest_h=25 growing=0 stalled=0 capped=0",
                                        age_min=6 * 60)},
        events=[_event("marketdesk-pdf", "warn",
                       "PDF archive backlog: pending=50 oldest_h=25 growing=0 stalled=0 capped=0", 6 * 60)],
    )
    assert _findings(long_warn)[("marketdesk-pdf", "backlog")].active is True # pragma: allowlist secret

    capped = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "warn",
                                        "PDF archive backlog: pending=90 oldest_h=30 growing=1 stalled=0 capped=1",
                                        age_min=6 * 60)},
        events=[_event("marketdesk-pdf", "warn",
                       "PDF archive backlog: pending=90 oldest_h=30 growing=1 stalled=0 capped=1", 6 * 60)],
    )
    capped_found = _findings(capped)[("marketdesk-pdf", "backlog_capped")]
    assert capped_found.active is True and capped_found.label == "ops-transient" # pragma: allowlist secret
    assert _findings(capped)[("marketdesk-pdf", "backlog")].active is False


def test_timeouts_need_three_in_24h_and_listing_gap_persists():
    message = "research transaction transport failed: TimeoutError"
    two = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "error", message, age_min=30)},
        events=[_event("marketdesk-pdf", "error", message, 30), _event("marketdesk-pdf", "ok", "", 20),
                _event("marketdesk-pdf", "error", message, 10)],
    )
    assert _findings(two)[("marketdesk-pdf", "transaction_timeout")].active is False

    three = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "error", message, age_min=10)},
        events=[
            _event("marketdesk-pdf", "error", message, 180),
            _event("marketdesk-pdf", "ok", "", 170),
            _event("marketdesk-pdf", "error", message, 60),
            _event("marketdesk-pdf", "ok", "", 50),
            _event("marketdesk-pdf", "error", message, 10),
        ],
    )
    timeout = _findings(three)[("marketdesk-pdf", "transaction_timeout")]
    assert timeout.active is True and timeout.counts["events_24h"] == 3 # pragma: allowlist secret
    assert timeout.label == "autofix-candidate"

    stale = _snap(events=[
        _event("marketdesk-pdf", "error", message, 20 * 60),
        _event("marketdesk-pdf", "ok", "", 19 * 60),
        _event("marketdesk-pdf", "error", message, 18 * 60),
        _event("marketdesk-pdf", "ok", "", 17 * 60),
        _event("marketdesk-pdf", "error", message, 10 * 60),
        _event("marketdesk-pdf", "ok", "", 9 * 60),
    ])
    assert _findings(stale)[("marketdesk-pdf", "transaction_timeout")].active is False

    brief = _snap(
        health={"marketdesk-research": _row("marketdesk-research", "error", "listing_gap: gap", age_min=20)},
        events=[_event("marketdesk-research", "error", "listing_gap: gap", 20)],
    )
    assert _findings(brief)[("marketdesk-research", "listing_gap")].active is False
    held = _snap(
        health={"marketdesk-research": _row("marketdesk-research", "error", "listing_gap: gap", age_min=90)},
        events=[_event("marketdesk-research", "error", "listing_gap: gap", 90)],
    )
    gap = _findings(held)[("marketdesk-research", "listing_gap")]
    assert gap.active is True and gap.label == "autofix-candidate" # pragma: allowlist secret


def test_no_summary_is_one_rolling_issue_at_the_threshold():
    under = _findings(_snap(no_summary_today=4, no_summary_newest=_at(30)))
    assert under[("marketdesk-research", "no_summary")].active is False
    over = _findings(_snap(no_summary_today=5, no_summary_newest=_at(30)))
    found = over[("marketdesk-research", "no_summary")]
    assert found.active is True and found.label == "ops-transient" # pragma: allowlist secret
    assert found.counts["threshold"] == 5
    actions = fi.plan([found], [], NOW)
    assert len(actions) == 1 and actions[0].op == "open"
    assert actions[0].title == "research-failure: marketdesk-research no_summary"


def test_rendered_text_keeps_only_counts(monkeypatch, capsys):
    snapshot = _snap(
        health={"marketdesk-research": _row("marketdesk-research", "error", HOSTILE, age_min=120, finished_min=0)},
        events=[_event("marketdesk-research", "error", HOSTILE, 120)],
        no_summary_today=6,
        no_summary_newest=_at(15),
    )
    findings = list(_findings(snapshot).values())
    actions = fi.plan(findings, [], NOW)
    text = _public(actions)
    for banned in ("marketdesk.ai", "abcd1234ef567890", "Desk Note", ".pdf", "https://", "The Fed", "listing_gap:"):
        assert banned not in text
    assert "listing_gap" in text and "no_summary" in text
    assert "—" not in text
    github = FakeGithub()
    _patch_runtime(monkeypatch, snapshot, github)
    assert fi.main(["--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "marketdesk.ai" not in printed and "Desk Note" not in printed
    assert json.loads(printed)["mode"] == "dry-run"
    assert github.writes == []


def test_dedup_comments_only_when_counts_change():
    snapshot = _snap(
        health={"uw-research": _row("uw-research", "error", "incomplete", age_min=180, finished_min=120)},
        events=[_event("uw-research", "error", "incomplete", 180)],
    )
    finding = _findings(snapshot)[("uw-research", "uw_incomplete")]
    issue = _issue(77, "uw-research", "uw_incomplete", signature=fi.signature(finding))
    assert fi.plan([finding], [issue], NOW) == []

    issue.comments.append(
        "<!-- radon-research-counts: state=error,pending=0,due=0,oldest_bucket=0,events_24h=0,no_summary_today=0,runs=1 -->"
    )
    comment = _ops(fi.plan([finding], [issue], NOW))[("comment", "uw-research", "uw_incomplete")]
    assert comment.number == 77
    assert "Update:" in comment.body

    pdf = _snap(
        health={"marketdesk-pdf": _row("marketdesk-pdf", "error",
                                        "PDF archive backlog: pending=4 oldest_h=3 growing=1 stalled=1 capped=0",
                                        age_min=30)},
        events=[_event("marketdesk-pdf", "error",
                       "PDF archive backlog: pending=4 oldest_h=3 growing=1 stalled=1 capped=0", 30)],
        pending=4, due=1, oldest_pending_at=_at(3 * 60),
    )
    quiet = _findings(pdf)[("marketdesk-pdf", "backlog")]
    same = _issue(12, "marketdesk-pdf", "backlog", signature=fi.signature(quiet))
    assert fi.plan([quiet], [same], NOW) == []
    pdf.pending = 11
    changed = _findings(pdf)[("marketdesk-pdf", "backlog")]
    assert _ops(fi.plan([changed], [same], NOW))[("comment", "marketdesk-pdf", "backlog")].number == 12
    pdf.pending = 4
    pdf.oldest_pending_at = _at(5 * 60)
    assert fi.plan([_findings(pdf)[("marketdesk-pdf", "backlog")]], [same], NOW) == []
    pdf.oldest_pending_at = _at(6 * 60)
    assert ("comment", "marketdesk-pdf", "backlog") in _ops(
        fi.plan([_findings(pdf)[("marketdesk-pdf", "backlog")]], [same], NOW)
    )


def test_reopen_within_14_days_and_open_after_that():
    snapshot = _snap(no_summary_today=7, no_summary_newest=_at(10))
    finding = _findings(snapshot)[("marketdesk-research", "no_summary")]
    recent = _issue(15, "marketdesk-research", "no_summary", state="closed", closed_hours_ago=24)
    reopen = _ops(fi.plan([finding], [recent], NOW))[("reopen", "marketdesk-research", "no_summary")]
    assert reopen.number == 15 and "Reopen:" in reopen.body

    stale = _issue(16, "marketdesk-research", "no_summary", state="closed", closed_hours_ago=24 * 15)
    opened = _ops(fi.plan([finding], [stale], NOW))[("open", "marketdesk-research", "no_summary")]
    assert opened.number is None
    assert "research-failure:marketdesk-research:no_summary" in opened.body


def test_auto_close_after_cooldown_and_not_before():
    recent = _snap(no_summary_today=2, no_summary_newest=_at(5 * 60))
    finding = _findings(recent)[("marketdesk-research", "no_summary")]
    issue = _issue(21, "marketdesk-research", "no_summary")
    assert fi.plan([finding], [issue], NOW) == []

    clear = _snap(no_summary_today=0, no_summary_newest=_at(7 * 60))
    closed = _ops(fi.plan([_findings(clear)[("marketdesk-research", "no_summary")]], [issue], NOW))
    action = closed[("close", "marketdesk-research", "no_summary")]
    assert action.number == 21
    assert "Verification:" in action.body and "7 h" in action.body

    never = _snap()
    gone = _ops(fi.plan(
        [_findings(never)[("uw-research", "uw_incomplete")]],
        [_issue(22, "uw-research", "uw_incomplete")],
        NOW,
    ))
    assert gone[("close", "uw-research", "uw_incomplete")].body.startswith("Verification:")


def test_protected_issues_are_never_actions_and_do_not_block_a_new_one():
    snapshot = _snap(no_summary_today=9, no_summary_newest=_at(10))
    finding = _findings(snapshot)[("marketdesk-research", "no_summary")]
    protected = [
        _issue(204, "marketdesk-research", "no_summary", signature="state=clear,pending=0,due=0,oldest_bucket=0,events_24h=0,no_summary_today=0,runs=0"),
        _issue(538, "marketdesk-research", "no_summary", state="closed", closed_hours_ago=2),
    ]
    actions = fi.plan([finding], protected, NOW)
    assert [action.number for action in actions] == [None]
    assert actions[0].op == "open"
    assert 204 not in fi.PROTECTED_ISSUES or all(action.number not in fi.PROTECTED_ISSUES for action in actions)

    class Guarded(FakeGithub):
        def perform(self, action):
            if action.number in fi.PROTECTED_ISSUES:
                raise AssertionError("protected issue touched")
            super().perform(action)

    github = Guarded()
    poisoned = fi.Action("comment", 204, "marketdesk-research", "no_summary", "research-failure: marketdesk-research no_summary", "Counts:\n- no_summary_today: 1\n", ["research-failure", "ops-transient"])
    with pytest.raises(RuntimeError, match="protected"):
        fi.apply_actions([poisoned], github)
    assert github.writes == [("labels",)]


def test_dry_run_does_not_write_and_apply_does(monkeypatch, capsys):
    snapshot = _snap(
        health={"uw-research": _row("uw-research", "error", "incomplete", age_min=120, finished_min=60)},
        events=[_event("uw-research", "error", "incomplete", 120)],
    )
    github = FakeGithub()
    _patch_runtime(monkeypatch, snapshot, github)
    assert fi.main([]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["mode"] == "dry-run" and dry["actions"][0]["op"] == "open"
    assert github.writes == []

    assert fi.main(["--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["mode"] == "apply"
    assert github.writes[0] == ("labels",)
    assert github.writes[1][0] == "open"
    assert github.writes[1][3].count("research-failure") >= 1


def test_apply_without_a_token_exits_before_a_write(monkeypatch, capsys):
    snapshot = _snap(no_summary_today=8, no_summary_newest=_at(5))
    _patch_runtime(monkeypatch, snapshot, None)
    assert fi.main(["--apply"]) == 2
    err = capsys.readouterr().err
    assert "GH_TOKEN" in err
    assert "no_summary" not in err


def test_both_modes_rejected():
    with pytest.raises(SystemExit):
        fi.main(["--dry-run", "--apply"])


def test_fetch_snapshot_is_query_only_and_falls_back_without_disposition(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.execute("""CREATE TABLE service_health (
        service TEXT, state TEXT, last_error TEXT, updated_at TEXT,
        last_attempt_started_at TEXT, last_attempt_finished_at TEXT)""")
    db.execute("""CREATE TABLE service_health_events (
        service TEXT, state TEXT, detail TEXT, created_at TEXT)""")
    db.execute("""CREATE TABLE marketdesk_articles (
        status TEXT, last_error TEXT, updated_at TEXT)""")
    db.execute("""CREATE TABLE marketdesk_pdf_queue (
        status TEXT, next_attempt_at TEXT, published_at TEXT, disposition TEXT)""")
    db.execute("INSERT INTO service_health VALUES ('uw-research', 'error', ?, ?, ?, ?)", (
        json.dumps({"message": "incomplete " + SECRET}),
        "2026-12-11T16:00:00Z", "2026-12-11T14:00:00Z", "2026-12-11T16:00:00Z",
    ))
    db.execute("INSERT INTO service_health_events VALUES ('uw-research', 'error', ?, '2026-12-11T14:00:00Z')",
               (json.dumps({"message": SECRET}),))
    db.execute("INSERT INTO marketdesk_articles VALUES ('failed', 'no_summary', '2026-12-11T17:00:00Z')")
    db.execute("INSERT INTO marketdesk_articles VALUES ('failed', 'no_summary', '2026-12-10T17:00:00Z')")
    db.execute("INSERT INTO marketdesk_articles VALUES ('published', 'no_summary', '2026-12-11T17:00:00Z')")
    db.execute("INSERT INTO marketdesk_pdf_queue VALUES ('pending', '2026-12-11T17:00:00Z', '2026-12-10T12:00:00Z', 'active')")
    db.execute("INSERT INTO marketdesk_pdf_queue VALUES ('pending', '2026-12-12T17:00:00Z', '2026-12-11T12:00:00Z', 'active')")
    db.execute("INSERT INTO marketdesk_pdf_queue VALUES ('pending', '2026-12-11T17:00:00Z', '2026-12-09T12:00:00Z', 'exhausted')")
    calls = []

    def open_request(request, timeout):
        body = json.loads(request.data)
        calls.append(body["requests"][0]["stmt"]["sql"])
        assert request.full_url == "https://db.invalid/v2/pipeline"
        assert request.get_header("Authorization") == "Bearer synthetic-token"
        db.execute("PRAGMA query_only=ON")
        try:
            cursor = db.execute(body["requests"][0]["stmt"]["sql"],
                                [cell.get("value") for cell in body["requests"][0]["stmt"]["args"]])
            rows = cursor.fetchall()
            cols = [{"name": col[0]} for col in cursor.description]
            result = {"type": "ok", "response": {"result": {
                "cols": cols,
                "rows": [[{"type": "null"} if value is None else {"type": "text", "value": str(value)} for value in row] for row in rows],
            }}}
        except sqlite3.Error as exc:
            result = {"type": "error", "error": {"message": str(exc)}}
        return io.BytesIO(json.dumps({"results": [result, {"type": "ok"}]}).encode())

    monkeypatch.setattr(cut_report.urllib.request, "urlopen", open_request)
    snapshot = fi.fetch_snapshot(
        lambda sql, args=(): fi.query_turso("libsql://db.invalid", "synthetic-token", sql, args),
        NOW,
    )
    assert all(sql.strip().upper().startswith("SELECT") for sql in calls)
    assert snapshot.no_summary_today == 1
    assert snapshot.pending == 2 and snapshot.due == 1
    assert snapshot.oldest_pending_at == datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    uw = _findings(snapshot)[("uw-research", "uw_incomplete")]
    assert uw.active is True # pragma: allowlist secret
    assert SECRET not in _public(fi.plan([uw], [], NOW))

    db.execute("PRAGMA query_only=OFF")
    db.execute("ALTER TABLE marketdesk_pdf_queue DROP COLUMN disposition")
    calls.clear()
    legacy = fi.fetch_snapshot(
        lambda sql, args=(): fi.query_turso("libsql://db.invalid", "synthetic-token", sql, args),
        NOW,
    )
    assert any("disposition" not in sql for sql in calls)
    assert legacy.pending == 3
    db.close()


def test_github_client_reads_labeled_issues_and_writes_only_on_perform(monkeypatch):
    seen = []

    def open_request(request, timeout):
        seen.append((request.get_method(), request.full_url, request.data))
        if request.get_method() == "GET" and "/comments" in request.full_url:
            payload = [{"body": "<!-- radon-research-counts: state=error,pending=0,due=0,oldest_bucket=0,events_24h=1,no_summary_today=0,runs=0 -->"}]
        elif request.get_method() == "GET" and "state=open" in request.full_url:
            payload = [
                {"number": 204, "state": "open", "body": "keep", "pull_request": {"url": "x"}},
                {"number": 538, "state": "open", "body": "<!-- radon-research-fp: research-failure:uw-research:uw_incomplete -->"},
                {"number": 9, "state": "open", "body": "<!-- radon-research-fp: research-failure:uw-research:uw_incomplete -->"},
            ]
        elif request.get_method() == "GET":
            payload = []
        else:
            payload = {"ok": True} # pragma: allowlist secret
        return io.BytesIO(json.dumps(payload).encode())

    github = fi.Github("synthetic-gh-token", REPO, opener=open_request)
    issues = github.load_issues(NOW)
    assert [issue.number for issue in issues] == [9]
    assert issues[0].comments
    assert all(method == "GET" for method, _url, _data in seen)
    assert not any("/issues/204" in url or "/issues/538" in url for _method, url, _data in seen)

    finding = _findings(_snap(
        health={"uw-research": _row("uw-research", "error", "incomplete", age_min=120, finished_min=60)},
        events=[_event("uw-research", "error", "incomplete", 120)],
    ))[("uw-research", "uw_incomplete")]
    action = fi.plan([finding], issues, NOW)[0]
    assert action.op == "comment" and action.number == 9
    seen.clear()
    github.perform(action)
    methods = [method for method, _url, _data in seen]
    assert methods == ["POST"]
    body = json.loads(seen[0][2].decode())
    assert "https://" not in body["body"]
    assert seen[0][1].endswith("/issues/9/comments")


def test_workflow_is_main_only_dry_run_and_sha_pinned():
    text = WORKFLOW.read_text()
    wf = yaml.load(text, Loader=yaml.BaseLoader)
    on = wf.get("on", wf.get(True, {})) # pragma: allowlist secret
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["workflow_dispatch"]["inputs"]["apply"]["default"] == "false"
    assert on["workflow_dispatch"]["inputs"]["apply"]["type"] == "boolean"
    assert on["schedule"][0]["cron"] == "17 */2 * * *"
    job = wf["jobs"]["track"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["environment"] == "research-cut"
    assert wf["permissions"] == {"contents": "read", "issues": "write"}
    uses = [step["uses"] for step in job["steps"] if "uses" in step]
    assert f"actions/checkout@{CHECKOUT_SHA}" in uses
    assert f"actions/setup-python@{SETUP_PYTHON_SHA}" in uses
    assert all(__import__("re").search(r"@[0-9a-f]{40}", item) for item in uses)
    assert "research.failure_issues" in text
    assert "--dry-run" in text and "--apply" in text
    assert '[ "$APPLY" = "true" ]' in text # pragma: allowlist secret
    assert "github.event_name == 'workflow_dispatch' && inputs.apply && 'true' || 'false'" in text # pragma: allowlist secret
    assert "TURSO_DB_URL" in text and "TURSO_AUTH_TOKEN" in text
    assert "INSERT " not in text and "UPDATE " not in text
    assert "204" not in text and "538" not in text
