"""Open, update, reopen, and close research-pipeline failure issues.

Read-only against Turso. GitHub writes happen only with ``--apply``.
The default is ``--dry-run``.

Public repository: issue titles, bodies, and comments carry service names,
failure kinds, counts, ages, and timestamps only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from research.cut_report import PT, _hrana, _pt_bounds

PROTECTED_ISSUES = frozenset({204, 538})
DEFAULT_REPO = "joemccann/radon"
DEFAULT_THRESHOLD = 5
DEFAULT_COOLDOWN = timedelta(hours=6)
UW_PERSIST = timedelta(minutes=90)
WARN_PERSIST = timedelta(hours=6)
REPEAT_WINDOW = timedelta(hours=24)
REPEAT_COUNT = 3
REOPEN_WINDOW = timedelta(days=14)
EVENT_LOOKBACK = timedelta(days=14)
HOURLY = timedelta(hours=1)

SERVICES = ("uw-research", "marketdesk-pdf", "marketdesk-research")
AUTOFIX_KINDS = frozenset({
    "uw_incomplete",
    "listing_gap",
    "transaction_timeout",
    "backlog",
})
OPS_KINDS = frozenset({
    "no_summary",
    "gateway_unavailable",
    "gateway_invalid_response",
    "time_budget_sigterm",
    "backlog_capped",
    "pdf_http_500",
    "ladder_exhausted",
})
TRACKED = (
    ("uw-research", "uw_incomplete"),
    ("marketdesk-pdf", "backlog"),
    ("marketdesk-pdf", "backlog_capped"),
    ("marketdesk-pdf", "transaction_timeout"),
    ("marketdesk-pdf", "pdf_http_500"),
    ("marketdesk-pdf", "time_budget_sigterm"),
    ("marketdesk-research", "listing_gap"),
    ("marketdesk-research", "transaction_timeout"),
    ("marketdesk-research", "time_budget_sigterm"),
    ("marketdesk-research", "gateway_unavailable"),
    ("marketdesk-research", "gateway_invalid_response"),
    ("marketdesk-research", "ladder_exhausted"),
    ("marketdesk-research", "no_summary"),
)
SLOW_KINDS = frozenset({
    "listing_gap",
    "pdf_http_500",
    "time_budget_sigterm",
    "gateway_unavailable",
    "gateway_invalid_response",
    "ladder_exhausted",
})
DISPLAY_KEYS = {
    "uw_incomplete": ("runs", "error_age_h"),
    "backlog": ("pending", "due", "oldest_pending_h", "error_age_h", "warn_age_h"),
    "backlog_capped": ("pending", "due", "oldest_pending_h", "warn_age_h"),
    "transaction_timeout": ("events_24h",),
    "pdf_http_500": ("events_24h", "error_age_h", "pending", "due", "oldest_pending_h"),
    "time_budget_sigterm": ("events_24h", "error_age_h"),
    "listing_gap": ("events_24h", "error_age_h"),
    "gateway_unavailable": ("events_24h", "error_age_h"),
    "gateway_invalid_response": ("events_24h", "error_age_h"),
    "ladder_exhausted": ("events_24h", "error_age_h"),
    "no_summary": ("no_summary_today", "threshold"),
}

LABELS = {
    "research-failure": ("5319e7", "Research pipeline failure, counts only"),
    "autofix-candidate": ("fbca04", "Code or config class for a pull request"),
    "ops-transient": ("c5def5", "Provider or operations class"),
}

HEALTH_SQL = """SELECT service, state, last_error, updated_at, last_attempt_started_at, last_attempt_finished_at
FROM service_health
WHERE service IN ('uw-research', 'marketdesk-pdf', 'marketdesk-research')"""

EVENTS_SQL = """SELECT service, state, detail, created_at
FROM service_health_events
WHERE service IN ('uw-research', 'marketdesk-pdf', 'marketdesk-research')
  AND datetime(replace(created_at, 'Z', '')) >= datetime(?)
ORDER BY created_at ASC"""

NO_SUMMARY_COUNT_SQL = """SELECT COUNT(*) AS n
FROM marketdesk_articles
WHERE status = 'failed' AND last_error = 'no_summary'
  AND datetime(replace(updated_at, 'Z', '')) >= datetime(?)
  AND datetime(replace(updated_at, 'Z', '')) < datetime(?)"""

NO_SUMMARY_NEWEST_SQL = """SELECT MAX(updated_at) AS newest
FROM marketdesk_articles
WHERE status = 'failed' AND last_error = 'no_summary'"""

QUEUE_SQL = """SELECT
  COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_n,
  COALESCE(SUM(CASE WHEN status = 'pending' AND datetime(replace(next_attempt_at, 'Z', '')) <= datetime(?) THEN 1 ELSE 0 END), 0) AS due_n,
  MIN(CASE WHEN status = 'pending' THEN published_at END) AS oldest_published_at
FROM marketdesk_pdf_queue
WHERE status = 'pending' AND disposition = 'active'"""

QUEUE_SQL_LEGACY = """SELECT
  COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_n,
  COALESCE(SUM(CASE WHEN status = 'pending' AND datetime(replace(next_attempt_at, 'Z', '')) <= datetime(?) THEN 1 ELSE 0 END), 0) AS due_n,
  MIN(CASE WHEN status = 'pending' THEN published_at END) AS oldest_published_at
FROM marketdesk_pdf_queue
WHERE status = 'pending'"""

SQL_STATEMENTS = (
    HEALTH_SQL,
    EVENTS_SQL,
    NO_SUMMARY_COUNT_SQL,
    NO_SUMMARY_NEWEST_SQL,
    QUEUE_SQL,
    QUEUE_SQL_LEGACY,
)

_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|BEGIN|COMMIT|ROLLBACK)\b|\bREPLACE\s+INTO\b",
    re.I,
)
_IDENTITY_COLUMN = re.compile(
    r"\b(article_id|article_url|file_name|pdf_asset|pdf_sha256|dropbox_path|work_key|title)\b",
    re.I,
)
_LEAK = re.compile(r"https?://|\.pdf\b|\barticle_id\b|\bfile_name\b|\b[0-9a-f]{16,}\b", re.I)
_FP_RE = re.compile(
    r"<!-- radon-research-fp: research-failure:([a-z0-9-]+):([a-z0-9_]+) -->"
)
_COUNTS_RE = re.compile(r"<!-- radon-research-counts: ([^<>]+) -->")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def assert_select(sql: str) -> None:
    text = sql.strip()
    if not text.upper().startswith("SELECT") or ";" in text or _FORBIDDEN_SQL.search(text):
        raise ValueError("refusing non-SELECT Turso statement")


def assert_public_text(text: str) -> None:
    if _LEAK.search(text):
        raise ValueError("refusing to publish a research failure note that is not counts-only")


def issue_label(kind: str) -> str:
    if kind in AUTOFIX_KINDS:
        return "autofix-candidate"
    if kind in OPS_KINDS:
        return "ops-transient"
    raise ValueError(f"unknown failure kind {kind}")


def _message(raw) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        return str(raw.get("message") or "")
    text = str(raw)
    try:
        parsed = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return text
    if isinstance(parsed, dict):
        return str(parsed.get("message") or "")
    return text


def _flag(text: str, name: str) -> int:
    match = re.search(rf"\b{name}=([01])\b", text)
    return int(match.group(1)) if match else 0


def classify(service: str, state: str, message: str) -> str | None:
    """Map a health row onto a failure kind. The raw message is not returned."""
    if state not in {"error", "warn"}:
        return None
    if service == "uw-research" and state == "error":
        return "uw_incomplete"
    text = message or ""
    low = text.lower()
    if "listing_gap" in low:
        return "listing_gap"
    if "time budget" in low or "sigterm" in low or "time_budget_sigterm" in low:
        return "time_budget_sigterm"
    if "pdf archive backlog:" in low:
        if state == "warn" and _flag(text, "capped") == 1:
            return "backlog_capped"
        return "backlog"
    if re.search(r"\bhttp_500\b", low) or "pdf_http_500" in low:
        return "pdf_http_500"
    if "timeout" in low or "timed out" in low:
        return "transaction_timeout"
    if "invalid_response" in low or "invalid model" in low or "gateway_invalid_response" in low:
        return "gateway_invalid_response"
    if "gateway unavailable" in low or "gateway_unavailable" in low:
        return "gateway_unavailable"
    if "ladder exhausted" in low or "ladder_exhausted" in low:
        return "ladder_exhausted"
    return None


def parse_time(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        instant = datetime.fromisoformat(text)
    except ValueError:
        return None
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc)


def _int(value) -> int:
    if value is None or value == "":
        return 0
    return int(value)


def _stamp(instant: datetime) -> str:
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def format_stamps(instant: datetime) -> str:
    utc = instant.astimezone(timezone.utc)
    pt = instant.astimezone(PT)
    return f"{pt.strftime('%Y-%m-%d %H:%M')} PT ({utc.strftime('%Y-%m-%d %H:%M')} UTC)"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class HealthRow:
    service: str
    state: str
    message: str
    updated_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None


@dataclass
class HealthEvent:
    service: str
    state: str
    message: str
    created_at: datetime | None


@dataclass
class Snapshot:
    health: dict[str, HealthRow]
    events: list[HealthEvent]
    no_summary_today: int = 0
    no_summary_newest: datetime | None = None
    pending: int = 0
    due: int = 0
    oldest_pending_at: datetime | None = None

    @classmethod
    def empty(cls) -> Snapshot:
        return cls(health={}, events=[])


@dataclass
class Finding:
    service: str
    kind: str
    label: str
    active: bool
    last_active_at: datetime | None
    health_state: str
    counts: dict[str, int]


@dataclass
class Issue:
    number: int
    state: str
    body: str
    comments: list[str] = field(default_factory=list)
    closed_at: datetime | None = None


@dataclass
class Action:
    op: str
    number: int | None
    service: str
    kind: str
    title: str
    body: str
    labels: list[str]

    def as_dict(self) -> dict:
        return {
            "op": self.op,
            "number": self.number,
            "service": self.service,
            "kind": self.kind,
            "labels": list(self.labels),
            "title": self.title,
            "body": self.body,
        }


def _guard_statements() -> None:
    for sql in SQL_STATEMENTS:
        assert_select(sql)
        if _IDENTITY_COLUMN.search(sql):
            raise RuntimeError("research failure query selects an identity column")


_guard_statements()


def query_turso(url: str, token: str, sql: str, args: tuple = ()) -> list[dict]:
    assert_select(sql)
    return _hrana(url, token, sql, tuple(args))


def _row_value(rows: list[dict], key: str):
    if not rows:
        return None
    return rows[0].get(key)


def fetch_snapshot(query, now: datetime) -> Snapshot:
    health_rows = query(HEALTH_SQL, ())
    since = _stamp(now - EVENT_LOOKBACK)
    event_rows = query(EVENTS_SQL, (since,))
    start, end = _pt_bounds(now.astimezone(PT).date().isoformat())
    count_rows = query(NO_SUMMARY_COUNT_SQL, (start, end))
    newest_rows = query(NO_SUMMARY_NEWEST_SQL, ())
    due_at = _stamp(now)
    try:
        queue_rows = query(QUEUE_SQL, (due_at,))
    except RuntimeError as exc:
        if "no such column" not in str(exc).lower():
            raise
        queue_rows = query(QUEUE_SQL_LEGACY, (due_at,))
    health = {}
    for row in health_rows:
        service = str(row.get("service") or "")
        if service not in SERVICES:
            continue
        health[service] = HealthRow(
            service=service,
            state=str(row.get("state") or ""),
            message=_message(row.get("last_error")),
            updated_at=parse_time(row.get("updated_at")),
            started_at=parse_time(row.get("last_attempt_started_at")),
            finished_at=parse_time(row.get("last_attempt_finished_at")),
        )
    events = []
    for row in event_rows:
        service = str(row.get("service") or "")
        if service not in SERVICES:
            continue
        events.append(HealthEvent(
            service=service,
            state=str(row.get("state") or ""),
            message=_message(row.get("detail")),
            created_at=parse_time(row.get("created_at")),
        ))
    return Snapshot(
        health=health,
        events=events,
        no_summary_today=_int(_row_value(count_rows, "n")),
        no_summary_newest=parse_time(_row_value(newest_rows, "newest")),
        pending=_int(_row_value(queue_rows, "pending_n")),
        due=_int(_row_value(queue_rows, "due_n")),
        oldest_pending_at=parse_time(_row_value(queue_rows, "oldest_published_at")),
    )


def load_snapshot(now: datetime) -> Snapshot:
    url = os.environ.get("TURSO_DB_URL") or ""
    token = os.environ.get("TURSO_AUTH_TOKEN") or ""
    if not url or not token:
        raise SystemExit("TURSO_DB_URL and TURSO_AUTH_TOKEN are required")
    return fetch_snapshot(lambda sql, args=(): query_turso(url, token, sql, args), now)


def _matching(snapshot: Snapshot, service: str, kind: str) -> list[HealthEvent]:
    return [
        event for event in snapshot.events
        if event.service == service and event.created_at and classify(event.service, event.state, event.message) == kind
    ]


def _episode_start(snapshot: Snapshot, service: str, state: str):
    rows = sorted(
        (event for event in snapshot.events if event.service == service and event.created_at),
        key=lambda event: event.created_at,
    )
    if not rows:
        return "missing"
    if rows[-1].state != state:
        return "mismatch"
    return rows[-1].created_at


def _episode_age(snapshot: Snapshot, service: str, row: HealthRow | None, now: datetime) -> timedelta | None:
    if row is None:
        return None
    start = _episode_start(snapshot, service, row.state)
    if start == "missing":
        return EVENT_LOOKBACK
    if start == "mismatch":
        return timedelta(0)
    return now - start


def _runs(age: timedelta | None, row: HealthRow | None, now: datetime) -> int:
    if age is None or row is None:
        return 0
    start = now - age
    end = row.finished_at or row.updated_at or now
    if end < start:
        end = start
    return 1 + int((end - start).total_seconds() // HOURLY.total_seconds())


def _last_end(snapshot: Snapshot, service: str, kind: str, current: bool, now: datetime) -> datetime | None:
    if current:
        return now
    matches = sorted(_matching(snapshot, service, kind), key=lambda event: event.created_at)
    if not matches:
        return None
    last = matches[-1]
    later = sorted(
        (
            event for event in snapshot.events
            if event.service == service and event.created_at and event.created_at > last.created_at
        ),
        key=lambda event: event.created_at,
    )
    if later:
        return later[0].created_at
    return last.created_at


def _count_since(snapshot: Snapshot, service: str, kind: str, since: datetime) -> int:
    return sum(1 for event in _matching(snapshot, service, kind) if event.created_at >= since)


def _blank_counts() -> dict[str, int]:
    return {
        "pending": 0,
        "due": 0,
        "oldest_pending_h": 0,
        "error_age_h": 0,
        "warn_age_h": 0,
        "runs": 0,
        "events_24h": 0,
        "no_summary_today": 0,
        "threshold": 0,
    }


def _queue_counts(snapshot: Snapshot, now: datetime) -> dict[str, int]:
    oldest = 0
    if snapshot.oldest_pending_at is not None:
        oldest = max(0, int((now - snapshot.oldest_pending_at).total_seconds() // 3600))
    return {"pending": snapshot.pending, "due": snapshot.due, "oldest_pending_h": oldest}


def build_findings(snapshot: Snapshot, now: datetime, *, threshold: int = DEFAULT_THRESHOLD,
                   cooldown: timedelta = DEFAULT_COOLDOWN) -> list[Finding]:
    findings = []
    queue = _queue_counts(snapshot, now)
    for service, kind in TRACKED:
        counts = _blank_counts()
        if service == "marketdesk-pdf":
            counts.update(queue)
        if kind == "no_summary":
            counts["no_summary_today"] = snapshot.no_summary_today
            counts["threshold"] = threshold
            active = snapshot.no_summary_today >= threshold
            findings.append(Finding(
                service=service,
                kind=kind,
                label=issue_label(kind),
                active=active,
                last_active_at=now if active else snapshot.no_summary_newest,
                health_state="error" if active else "clear",
                counts=counts,
            ))
            continue
        row = snapshot.health.get(service)
        current = bool(row and classify(service, row.state, row.message) == kind)
        age = _episode_age(snapshot, service, row, now) if current else None
        events_24h = _count_since(snapshot, service, kind, now - REPEAT_WINDOW)
        last_end = _last_end(snapshot, service, kind, current, now)
        hot = last_end is not None and (now - last_end) < cooldown
        runs = _runs(age, row, now) if current else 0
        if kind == "uw_incomplete":
            active = bool(current and age is not None and (runs >= 2 or age >= UW_PERSIST))
        elif kind in {"backlog", "backlog_capped"}:
            if not current or row is None:
                active = False
            elif row.state == "error" and kind == "backlog":
                active = True # pragma: allowlist secret
            elif row.state == "warn":
                active = bool(age is not None and age >= WARN_PERSIST)
            else:
                active = False
        elif kind == "transaction_timeout":
            active = events_24h >= REPEAT_COUNT and (current or hot)
        elif kind in SLOW_KINDS:
            persistent = bool(current and row and row.state == "error" and age is not None and age >= UW_PERSIST)
            repeated = events_24h >= REPEAT_COUNT and (current or hot)
            active = persistent or repeated
        else:
            active = False
        if current and row and row.state == "error" and age is not None:
            counts["error_age_h"] = int(age.total_seconds() // 3600)
        if current and row and row.state == "warn" and age is not None:
            counts["warn_age_h"] = int(age.total_seconds() // 3600)
        counts["runs"] = runs
        counts["events_24h"] = events_24h
        if current and row:
            health_state = row.state
        elif active:
            health_state = "error"
        else:
            health_state = "clear"
        findings.append(Finding(
            service=service,
            kind=kind,
            label=issue_label(kind),
            active=active,
            last_active_at=last_end,
            health_state=health_state,
            counts=counts,
        ))
    return findings


def signature(finding: Finding) -> str:
    """Counts that gate a comment. Six-hour age buckets and a run cap skip clock-only drift."""
    counts = finding.counts
    runs_bucket = min(counts["runs"], 3)
    oldest_bucket = counts["oldest_pending_h"] // 6
    return (
        f"state={finding.health_state},pending={counts['pending']},due={counts['due']},"
        f"oldest_bucket={oldest_bucket},events_24h={counts['events_24h']},"
        f"no_summary_today={counts['no_summary_today']},runs={runs_bucket}"
    )


def _fingerprint(finding: Finding) -> str:
    return f"<!-- radon-research-fp: research-failure:{finding.service}:{finding.kind} -->"


def _counts_comment(finding: Finding) -> str:
    return f"<!-- radon-research-counts: {signature(finding)} -->"


def _count_lines(finding: Finding) -> list[str]:
    lines = []
    for key in DISPLAY_KEYS[finding.kind]:
        lines.append(f"- {key}: {finding.counts[key]}")
    return lines


def _remediation(label: str) -> str:
    if label == "autofix-candidate":
        return (
            "Remediation: code or config class. Open a pull request that changes the service or its config. "
            "Keep review notes to service names, kinds, and counts."
        )
    return (
        "Remediation: provider or operations class. The next cycle retries. "
        "An operator checks the service health row and the timer. A code change is not implied."
    )


def _render(lines: list[str]) -> str:
    text = "\n".join(lines).rstrip() + "\n"
    assert_public_text(text)
    return text


def render_open(finding: Finding, now: datetime) -> tuple[str, str]:
    title = f"research-failure: {finding.service} {finding.kind}"
    body = _render([
        f"Service: {finding.service}",
        f"Kind: {finding.kind}",
        f"Class: {finding.label}",
        f"State: {finding.health_state}",
        f"Observed: {format_stamps(now)}",
        "",
        "Counts:",
        *_count_lines(finding),
        "",
        _remediation(finding.label),
        "",
        _fingerprint(finding),
        _counts_comment(finding),
    ])
    assert_public_text(title)
    return title, body


def render_update(finding: Finding, now: datetime) -> str:
    return _render([
        f"Update: {finding.service} {finding.kind} is still past the threshold.",
        f"State: {finding.health_state}",
        f"Observed: {format_stamps(now)}",
        "",
        "Counts:",
        *_count_lines(finding),
        "",
        _fingerprint(finding),
        _counts_comment(finding),
    ])


def render_reopen(finding: Finding, now: datetime) -> str:
    return _render([
        f"Reopen: {finding.service} {finding.kind} is past the threshold again.",
        f"State: {finding.health_state}",
        f"Observed: {format_stamps(now)}",
        "",
        "Counts:",
        *_count_lines(finding),
        "",
        _fingerprint(finding),
        _counts_comment(finding),
    ])


def render_close(finding: Finding, now: datetime) -> str:
    if finding.last_active_at is None:
        lead = f"Verification: {finding.service} {finding.kind} has no matching failure in the 14 day lookback."
    else:
        hours = int((now - finding.last_active_at).total_seconds() // 3600)
        lead = (
            f"Verification: {finding.service} {finding.kind} has stayed below the threshold for {hours} h."
        )
    return _render([
        lead,
        f"State: {finding.health_state}",
        f"Observed: {format_stamps(now)}",
        "",
        "Counts:",
        *_count_lines(finding),
        "",
        _fingerprint(finding),
        _counts_comment(finding),
    ])


def latest_signature(issue: Issue) -> str | None:
    found = _COUNTS_RE.findall(issue.body or "")
    for comment in issue.comments:
        found.extend(_COUNTS_RE.findall(comment or ""))
    return found[-1] if found else None


def _recently_closed(issue: Issue, now: datetime) -> bool:
    if issue.state != "closed" or issue.closed_at is None:
        return False
    return now - issue.closed_at <= REOPEN_WINDOW


def _prefer(candidate: Issue, incumbent: Issue) -> bool:
    if candidate.state == "open" and incumbent.state != "open":
        return True # pragma: allowlist secret
    if incumbent.state == "open" and candidate.state != "open":
        return False
    candidate_at = candidate.closed_at or datetime.min.replace(tzinfo=timezone.utc)
    incumbent_at = incumbent.closed_at or datetime.min.replace(tzinfo=timezone.utc)
    return candidate_at > incumbent_at


def index_issues(issues: list[Issue]) -> dict[tuple[str, str], Issue]:
    chosen: dict[tuple[str, str], Issue] = {}
    for issue in issues:
        if issue.number in PROTECTED_ISSUES:
            continue
        match = _FP_RE.search(issue.body or "")
        if not match:
            continue
        key = (match.group(1), match.group(2))
        current = chosen.get(key)
        if current is None or _prefer(issue, current):
            chosen[key] = issue
    return chosen


def ready_to_close(finding: Finding, now: datetime, cooldown: timedelta) -> bool:
    if finding.active:
        return False
    if finding.last_active_at is None:
        return True # pragma: allowlist secret
    return now - finding.last_active_at >= cooldown


def plan(findings: list[Finding], issues: list[Issue], now: datetime,
         cooldown: timedelta = DEFAULT_COOLDOWN) -> list[Action]:
    indexed = index_issues(issues)
    actions = []
    for finding in findings:
        issue = indexed.get((finding.service, finding.kind))
        labels = ["research-failure", finding.label]
        if finding.active:
            title, body = render_open(finding, now)
            if issue is None or (issue.state == "closed" and not _recently_closed(issue, now)):
                actions.append(Action("open", None, finding.service, finding.kind, title, body, labels))
                continue
            if issue.state == "closed":
                actions.append(Action(
                    "reopen", issue.number, finding.service, finding.kind, title,
                    render_reopen(finding, now), labels,
                ))
                continue
            if latest_signature(issue) != signature(finding):
                actions.append(Action(
                    "comment", issue.number, finding.service, finding.kind, title,
                    render_update(finding, now), labels,
                ))
            continue
        if issue and issue.state == "open" and ready_to_close(finding, now, cooldown):
            title, _body = render_open(finding, now)
            actions.append(Action(
                "close", issue.number, finding.service, finding.kind, title,
                render_close(finding, now), labels,
            ))
    return actions


def apply_actions(actions: list[Action], github) -> None:
    if not actions:
        return
    github.ensure_labels()
    for action in actions:
        if action.number in PROTECTED_ISSUES:
            raise RuntimeError("refusing to touch a protected issue")
        assert_public_text(action.title)
        assert_public_text(action.body)
        github.perform(action)


class Github:
    def __init__(self, token: str, repo: str, opener=None):
        if not _REPO_RE.fullmatch(repo):
            raise ValueError("invalid repository")
        self.token = token
        self.repo = repo
        self.opener = opener or urllib.request.urlopen

    def _request(self, method: str, path: str, payload: dict | None = None, *, existing_ok: bool = False):
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            "https://api.github.com" + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "radon-research-failure-issues",
                "Content-Type": "application/json",
            },
        )
        try:
            with self.opener(req, timeout=30) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            if existing_ok and exc.code == 422 and "already_exists" in body:
                return None
            raise RuntimeError(f"github {method} {path} failed with HTTP {exc.code}") from None

    def _list(self, state: str, since: str | None) -> list[dict]:
        rows = []
        for page in range(1, 6):
            query = {"state": state, "labels": "research-failure", "per_page": "100", "page": str(page)}
            if since:
                query["since"] = since
            path = f"/repos/{self.repo}/issues?{urllib.parse.urlencode(query)}"
            batch = self._request("GET", path) or []
            rows.extend(batch)
            if len(batch) < 100:
                break
        return rows

    def list_comments(self, number: int) -> list[str]:
        if number in PROTECTED_ISSUES:
            return []
        path = f"/repos/{self.repo}/issues/{number}/comments?per_page=100"
        rows = self._request("GET", path) or []
        return [str(row.get("body") or "") for row in rows]

    def load_issues(self, now: datetime) -> list[Issue]:
        since = _stamp(now - REOPEN_WINDOW)
        rows = self._list("open", None) + self._list("closed", since)
        issues = []
        for item in rows:
            if "pull_request" in item:
                continue
            number = int(item["number"])
            if number in PROTECTED_ISSUES:
                continue
            state = str(item.get("state") or "")
            comments = self.list_comments(number) if state == "open" else []
            issues.append(Issue(
                number=number,
                state=state,
                body=str(item.get("body") or ""),
                comments=comments,
                closed_at=parse_time(item.get("closed_at")),
            ))
        return issues

    def ensure_labels(self) -> None:
        for name, (color, description) in LABELS.items():
            self._request("POST", f"/repos/{self.repo}/labels", {
                "name": name,
                "color": color,
                "description": description,
            }, existing_ok=True) # pragma: allowlist secret

    def perform(self, action: Action) -> None:
        if action.number in PROTECTED_ISSUES:
            raise RuntimeError("refusing to touch a protected issue")
        assert_public_text(action.title)
        assert_public_text(action.body)
        if action.op == "open":
            self._request("POST", f"/repos/{self.repo}/issues", {
                "title": action.title,
                "body": action.body,
                "labels": list(action.labels),
            })
            return
        if action.number is None:
            raise ValueError("missing issue number")
        if action.op == "comment":
            self._request("POST", f"/repos/{self.repo}/issues/{action.number}/comments", {"body": action.body})
            return
        if action.op == "reopen":
            self._request("POST", f"/repos/{self.repo}/issues/{action.number}/comments", {"body": action.body})
            self._request("PATCH", f"/repos/{self.repo}/issues/{action.number}", {"state": "open"})
            return
        if action.op == "close":
            self._request("POST", f"/repos/{self.repo}/issues/{action.number}/comments", {"body": action.body})
            self._request("PATCH", f"/repos/{self.repo}/issues/{action.number}", {"state": "closed"})
            return
        raise ValueError(action.op)


def connect_github(repo: str) -> Github | None:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        return None
    return Github(token, repo)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the plan and do not write GitHub issues") # pragma: allowlist secret
    parser.add_argument("--apply", action="store_true", help="write GitHub issues, comments, and state changes") # pragma: allowlist secret
    parser.add_argument("--no-summary-threshold", type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument("--cooldown-hours", type=float, default=DEFAULT_COOLDOWN.total_seconds() / 3600)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO)
    return parser


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.dry_run and args.apply:
        parser.error("choose one of --dry-run or --apply")
    if args.no_summary_threshold < 1:
        parser.error("--no-summary-threshold must be >= 1")
    if not _REPO_RE.fullmatch(args.repo):
        parser.error("invalid repository")
    apply = bool(args.apply)
    cooldown = timedelta(hours=args.cooldown_hours)
    now = now_utc()
    snapshot = load_snapshot(now)
    findings = build_findings(
        snapshot, now, threshold=args.no_summary_threshold, cooldown=cooldown,
    )
    github = connect_github(args.repo)
    issues = github.load_issues(now) if github else []
    actions = plan(findings, issues, now, cooldown)
    for action in actions:
        assert_public_text(action.title)
        assert_public_text(action.body)
    if apply:
        if actions and github is None:
            print("GH_TOKEN is required with --apply", file=sys.stderr)
            return 2
        if github is not None:
            apply_actions(actions, github)
    payload = {
        "mode": "apply" if apply else "dry-run",
        "actions": [action.as_dict() for action in actions],
    }
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
