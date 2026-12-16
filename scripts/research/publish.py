"""Atomic canonical posts + provenance publication; never writes posts.json."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import hashlib
import json
import re
import time

from api.db_http import HRANA_TIMEOUT_S, hrana_execute, hrana_transaction
from research.assets import ASSET_RE, URL_PREFIX, read_asset, store_asset
from research import book, equity_admission, force_include, humanizer, rendered_copy



class HumanizerCertificateError(ValueError):
    """An unpublished payload must return to source review, never bypass editorial admission."""


PT = ZoneInfo("America/Los_Angeles")
HELD_TTL_HOURS = 24
HELD_EXPIRY_PAGE_SIZE = 200
HELD_EXPIRY_BUDGET_S = 30.0
SELECTOR_REASON_MAX_CHARS = 4096
SELECTOR_REASON_BOUNDARY_LOOKBACK = 256
_SELECTOR_REASON_WHITESPACE = " \t\n\r\f\v"
# Product clock is America/Los_Angeles. Age from held_at (fallback updated_at for
# legacy rows). Do not overwrite updated_at; that stays the review/decision time.
_EXPIRE_SQL = """UPDATE research_outcomes
SET outcome = 'dropped',
    reason_codes = CASE
      WHEN instr(COALESCE(reason_codes, ''), 'HELD_EXPIRED') > 0 THEN reason_codes
      ELSE json_insert(COALESCE(nullif(reason_codes, ''), '[]'), '$[#]', 'HELD_EXPIRED')
    END,
    expired_at = ?
WHERE outcome = 'held'
  AND datetime(replace(COALESCE(held_at, updated_at), 'Z', '')) < datetime(replace(?, 'Z', ''))
  AND NOT EXISTS (SELECT 1 FROM marketdesk_articles a
    WHERE research_outcomes.work_key = 'marketdesk:' || a.article_id
    AND a.status IN ('held', 'pending'))
RETURNING work_key"""

_EXPIRE_SELECT_SQL = """SELECT rowid, work_key, publisher, series, file_name, context_json
FROM research_outcomes
WHERE rowid IN (
  SELECT rowid FROM research_outcomes WHERE outcome = 'held'
  AND rowid > ?
  AND datetime(replace(COALESCE(held_at, updated_at), 'Z', '')) < datetime(replace(?, 'Z', ''))
  AND NOT EXISTS (SELECT 1 FROM marketdesk_articles a
    WHERE research_outcomes.work_key = 'marketdesk:' || a.article_id
    AND a.status IN ('held', 'pending'))
  ORDER BY rowid LIMIT ?
)
ORDER BY rowid"""

_EXPIRE_KEYS_SQL = """UPDATE research_outcomes
SET outcome = 'dropped',
    reason_codes = CASE
      WHEN instr(COALESCE(reason_codes, ''), 'HELD_EXPIRED') > 0 THEN reason_codes
      ELSE json_insert(COALESCE(nullif(reason_codes, ''), '[]'), '$[#]', 'HELD_EXPIRED')
    END,
    expired_at = ?
WHERE outcome = 'held'
  AND work_key IN ({keys})
  AND datetime(replace(COALESCE(held_at, updated_at), 'Z', '')) < datetime(replace(?, 'Z', ''))
  AND NOT EXISTS (SELECT 1 FROM marketdesk_articles a
    WHERE research_outcomes.work_key = 'marketdesk:' || a.article_id
    AND a.status IN ('held', 'pending'))
RETURNING work_key"""


def held_cutoff(now=None, max_age_hours=HELD_TTL_HOURS):
    """now in America/Los_Angeles minus max_age_hours, returned as UTC."""
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return (instant.astimezone(PT) - timedelta(hours=max_age_hours)).astimezone(timezone.utc)


def _held_is_always_publish(row):
    publisher = row[1] if len(row) > 1 else ''
    series = row[2] if len(row) > 2 else ''
    file_name = row[3] if len(row) > 3 else ''
    raw = row[4] if len(row) > 4 else '{}'
    try:
        ctx = json.loads(raw or '{}')
    except (TypeError, ValueError):
        ctx = {}
    if not isinstance(ctx, dict):
        ctx = {}
    if ctx.get('alwaysPublish'):
        return True
    identity = SimpleNamespace(publisher=publisher or '', series=series or '', publisher_folder='')
    return force_include.always_publish(identity, filename=file_name, page_text=ctx.get('excerpt') or '')


def expire_stale_held(max_age_hours=HELD_TTL_HOURS, now=None) -> int:
    """R-726 / REL-307: bounded TTL pages; completed updates are replay-safe.

    Never publishes or requeues. A later failure propagates with prior pages
    committed; the next cycle resumes eligibility without duplicating reasons.
    """
    cutoff = held_cutoff(now, max_age_hours).isoformat()
    stamp = datetime.now(timezone.utc).isoformat()
    deadline = time.monotonic() + HELD_EXPIRY_BUDGET_S

    def remaining_timeout():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('held expiry deadline exhausted')
        return min(HRANA_TIMEOUT_S, remaining)

    cursor, expired = 0, 0
    while True:
        rows = hrana_execute(_EXPIRE_SELECT_SQL, (cursor, cutoff, HELD_EXPIRY_PAGE_SIZE),
                             timeout=remaining_timeout())
        remaining_timeout()
        if not rows:
            return expired
        next_cursor = int(rows[-1][0])
        if next_cursor <= cursor:
            raise ValueError('held expiry cursor did not advance')
        expire_keys = [row[1] for row in rows if row[1] and not _held_is_always_publish(row[1:])]
        if expire_keys:
            placeholders = ','.join('?' * len(expire_keys))
            expired += len(hrana_execute(_EXPIRE_KEYS_SQL.format(keys=placeholders),
                                        (stamp, *expire_keys, cutoff), timeout=remaining_timeout()))
        cursor = next_cursor
        if len(rows) < HELD_EXPIRY_PAGE_SIZE:
            return expired


def stable_post_id(file_id: str, finding_key: str) -> str:
    """A finding retains its ID across retries and corrected document revisions."""
    if not file_id or not finding_key:
        raise ValueError("file ID and stable finding key are required")
    return "research-" + hashlib.sha256(json.dumps([file_id, finding_key]).encode()).hexdigest()[:32]


def _bounded_selector_reason(value) -> str:
    """Keep complete selector notes when possible; visibly bound oversized notes."""
    reason = str(value or "")
    if len(reason) <= SELECTOR_REASON_MAX_CHARS:
        return reason
    prefix = reason[:SELECTOR_REASON_MAX_CHARS - 1]
    boundary_start = max(0, len(prefix) - SELECTOR_REASON_BOUNDARY_LOOKBACK)
    boundary = max((index for index in range(boundary_start, len(prefix))
                    if prefix[index] in _SELECTOR_REASON_WHITESPACE), default=-1)
    if boundary >= 0:
        return prefix[:boundary].rstrip(_SELECTOR_REASON_WHITESPACE) + "…"
    return prefix + "…"


def _asset_url(value: str, extension: str | None = None) -> str:
    if not isinstance(value, str) or not value.startswith(URL_PREFIX):
        raise ValueError("research media must use authenticated asset URLs")
    name = value[len(URL_PREFIX):].split("#", 1)[0]
    if not ASSET_RE.fullmatch(name) or (extension and not name.endswith("." + extension)):
        raise ValueError("invalid research asset URL")
    read_asset(name)  # Do not publish broken or tampered evidence.
    return value


def _validate_dropbox(source, post: dict) -> list:
    """Shared-folder Dropbox provenance (unchanged contract)."""
    if not isinstance(source, dict) or source.get("kind") != "dropbox":
        raise ValueError("Dropbox provenance required")
    for key in ("publisher", "fileId", "revision", "contentHash", "documentDate", "folderDate"):
        if not isinstance(source.get(key), str) or not source[key].strip():
            raise ValueError(f"source {key} required")
    for key in ("documentDate", "folderDate"):
        datetime.strptime(source[key], "%Y-%m-%d")
    if not re.fullmatch(r"[a-f0-9]{64}", source["contentHash"]):
        raise ValueError("source content hash must be Dropbox SHA-256")
    pages = source.get("pages")
    if not isinstance(pages, list) or not pages or any(type(p) is not int or p < 1 for p in pages):
        raise ValueError("one-based source pages required")
    _asset_url(source.get("url"), "pdf")
    if "evidenceUrl" in source:
        _asset_url(source["evidenceUrl"], "json")
        manifest_name = source["evidenceUrl"][len(URL_PREFIX):].split("#", 1)[0]
        manifest = json.loads(read_asset(manifest_name))
        pdf_name = source["url"][len(URL_PREFIX):].split("#", 1)[0]
        if manifest["source_sha256"] != pdf_name.removesuffix(".pdf"):
            raise ValueError("evidence manifest must cite the original source PDF")
        if any(page > len(manifest["pages"]) for page in pages):
            raise ValueError("source pages exceed evidence manifest")
    images = post.get("images", [])
    figures = source.get("figures", [])
    if not isinstance(images, list) or len(images) > 12 or not isinstance(figures, list):
        raise ValueError("invalid images or figures")
    for url in images:
        _asset_url(url, "png")
    for figure in figures:
        if not isinstance(figure, dict) or type(figure.get("page")) is not int or figure.get("page") not in pages or not isinstance(figure.get("caption"), str):
            raise ValueError("every figure needs a cited page and caption")
        _asset_url(figure.get("url"), "png")
    if images != [figure["url"] for figure in figures]:
        raise ValueError("images must match ordered source figures")
    return images


MARKETDESK_ARTICLE_URL = "https://marketdesk.ai/library/browse/"
MARKETDESK_ARTICLE_ID = re.compile(r"[A-Za-z0-9]{8,16}")
MARKETDESK_MAX_FIGURES = 12
MARKETDESK_MAX_EXTRA_IMAGES = 40
MARKETDESK_MAX_SUMMARY = 20
MARKETDESK_MAX_SUMMARY_CHARS = 500


def _validate_marketdesk(source: dict, images) -> list:
    """MarketDesk article provenance (SPEC 4.6): the stored PDF is the article's own source document."""
    for key in ("publisher", "articleId", "articleUrl", "contentHash", "documentDate", "folderDate"):
        if not isinstance(source.get(key), str) or not source[key].strip():
            raise ValueError(f"source {key} required")
    if not MARKETDESK_ARTICLE_ID.fullmatch(source["articleId"]):
        raise ValueError("invalid MarketDesk article ID")
    if source["articleUrl"] != MARKETDESK_ARTICLE_URL + source["articleId"]:
        raise ValueError("MarketDesk article URL must match the article ID")
    for key in ("documentDate", "folderDate"):
        datetime.strptime(source[key], "%Y-%m-%d")
    if not re.fullmatch(r"[a-f0-9]{64}", source["contentHash"]):
        raise ValueError("source content hash must be SHA-256")
    pages = source.get("pages")
    if source.get("evidenceKind") == "article":
        if pages != [] or source.get("url") != source["articleUrl"] or "summary" in source:
            raise ValueError("article evidence needs its exact source URL, no PDF pages or rendered source bullets")
    else:
        if source.get("evidenceKind") not in (None, "pdf"):
            raise ValueError("invalid MarketDesk evidence kind")
        if not isinstance(pages, list) or len(pages) != 1 or type(pages[0]) is not int or pages[0] != 1:
            raise ValueError("MarketDesk source pages must be [1]")
        _asset_url(source.get("url"), "pdf")
        if source["url"][len(URL_PREFIX):].split("#", 1)[0] != source["contentHash"] + ".pdf":
            raise ValueError("content hash must name the stored source PDF")
    if "pdfUrl" in source or "pdfHash" in source:
        if not isinstance(source.get("pdfHash"), str) or not re.fullmatch(r"[a-f0-9]{64}", source["pdfHash"]):
            raise ValueError("downloaded PDF hash required")
        if source.get("pdfUrl") != URL_PREFIX + source["pdfHash"] + ".pdf":
            raise ValueError("downloaded PDF hash must name its private asset")
        _asset_url(source.get("pdfUrl"), "pdf")
    figures = source.get("figures", [])
    if not isinstance(images, list) or not isinstance(figures, list) or len(figures) > MARKETDESK_MAX_FIGURES:
        raise ValueError("invalid images or figures")
    for figure in figures:
        if not isinstance(figure, dict) or not isinstance(figure.get("caption"), str):
            raise ValueError("every figure needs a caption")
        _asset_url(figure.get("url"), "png")
    if images != [figure["url"] for figure in figures]:
        raise ValueError("images must match ordered source figures")
    summary = source.get("summary", [])
    if (not isinstance(summary, list) or len(summary) > MARKETDESK_MAX_SUMMARY
            or any(not isinstance(item, str) or len(item) > MARKETDESK_MAX_SUMMARY_CHARS for item in summary)):
        raise ValueError("invalid MarketDesk summary")
    extra = source.get("extraImages", [])
    if not isinstance(extra, list) or len(extra) > MARKETDESK_MAX_EXTRA_IMAGES:
        raise ValueError("invalid MarketDesk extra images")
    for url in extra:
        _asset_url(url, "png")
    return images


class PublicationAdmissionError(ValueError):
    """A final publication is ineligible; preserve its payload for review."""
    def __init__(self, outcome, reason_code, subjects):
        self.outcome = outcome
        self.reason_code = reason_code
        self.subjects = subjects
        super().__init__(reason_code)


def publish(post: dict) -> str:
    """Validate and commit one normalized post. Outbox owns retries."""
    post_id = post.get("id", "")
    if not re.fullmatch(r"research-[a-f0-9]{32,64}", post_id):
        raise ValueError("research post ID must use the reserved stable namespace")
    title, content = post.get("title"), post.get("content")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("research title required")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("research body required")
    stamp = datetime.fromisoformat(post["timestamp"].replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("publication timestamp must include timezone")
    source = post.get("source", {})
    if isinstance(source, dict) and source.get("kind") == "marketdesk":
        images = _validate_marketdesk(source, post.get("images", []))
    else:
        images = _validate_dropbox(source, post)
    tags = post.get("tags", [])
    if not isinstance(tags, list) or not tags or len(tags) > 12 or any(not isinstance(tag, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9&-]{0,63}", tag) for tag in tags):
        raise ValueError("normalized research tags required")
    try:
        humanizer.validate_certificate(post)
    except ValueError as error:
        raise HumanizerCertificateError(str(error)) from error
    outcome, reason, subjects = equity_admission.decide(title, rendered_copy.content(post), book_tickers=book.current_tickers)
    if outcome != 'publish' and not force_include.skips_unresolved_subject_hold(post, outcome, reason):
        raise PublicationAdmissionError(outcome, reason, subjects)
    now = datetime.now(timezone.utc).isoformat()
    sql = """INSERT INTO posts (id,title,content,timestamp,images,raw_images,tags,tags_text,tags_vision,created_at,updated_at)
      VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
      title=excluded.title,content=excluded.content,timestamp=excluded.timestamp,images=excluded.images,
      tags=excluded.tags,updated_at=excluded.updated_at"""
    args = (post_id, title, content, stamp.astimezone(timezone.utc).isoformat(), json.dumps(images), "[]",
            json.dumps(tags), json.dumps(tags), "[]", now, now)
    hrana_transaction([(sql, args),
                       ("INSERT INTO research_post_sources(post_id,provenance_json) VALUES (?,?) "
                        "ON CONFLICT(post_id) DO UPDATE SET provenance_json=excluded.provenance_json",
                        (post_id, json.dumps({k: v for k, v in source.items() if k != "humanizer"}, separators=(",", ":"))))])
    return post_id


def outcome_row(work: dict, review: dict) -> dict:
    """One row per reviewed document for the operator's Held review: what happened and why, plus the rejected drafts."""
    identity = review.get("identity") or {}
    posts = review.get("posts") or []
    audit = [entry for entry in review.get("audit") or [] if isinstance(entry, dict) and entry.get("held")]
    candidates = {c.get("claim_key"): c for c in ((review.get("selection") or {}).get("candidates") or []) if isinstance(c, dict)}
    if review.get("outcome") == "dropped":
        outcome, codes = "dropped", [review.get("reason_code") or "DROPPED"]
    elif posts:
        outcome, codes = "published", sorted({entry["held"] for entry in audit})
    else:
        # A later admission block records its reason on the review, not in the audit;
        # keep that reason instead of the retired selector's NO_CANDIDATES label.
        recorded = review.get("reason_code")
        outcome, codes = "held", sorted({entry["held"] for entry in audit}) or (
            [recorded] if isinstance(recorded, str) and recorded else ["NO_CANDIDATES"])
    extra = []
    if review.get("always_publish_fallback"):
        extra.append("ALWAYS_PUBLISH_FALLBACK")
    for entry in review.get("audit") or []:
        if isinstance(entry, dict) and entry.get("reason_code") == "ALWAYS_PUBLISH_FALLBACK":
            extra.append("ALWAYS_PUBLISH_FALLBACK")
    codes = sorted(set(list(codes) + extra))
    drafts = []
    for entry in audit[:8]:
        candidate = candidates.get(entry.get("claim_key")) or entry.get("candidate") or {}
        missing = ", ".join(str(token.get("token")) for token in entry.get("missing") or [] if isinstance(token, dict))
        verdict = entry.get("verification") if isinstance(entry.get("verification"), dict) else {}
        drafts.append({"title": str(candidate.get("title") or "")[:300], "content": str(candidate.get("content") or "").strip()[:600],
                       "held": entry["held"], "detail": (missing or str(verdict.get("reason") or entry.get("error") or ""))[:400]})
    metadata = work.get("metadata") or {}
    document = review.get("document") or {}
    context = {"pageCount": document.get("page_count"), "figureCount": len(review.get("figures") or []),
               "dateSource": identity.get("date_source") or "", "excerpt": str(document.get("excerpt") or "")[:900],
               "selectorReason": _bounded_selector_reason(((review.get("selection") or {}).get("reason"))),
               "sourceUrl": document.get("source_url") or ""}
    if identity.get("date_flag"):
        context["date_flag"] = identity["date_flag"]
    if review.get("always_publish"):
        context["alwaysPublish"] = True
    gemini = review.get("gemini")
    if isinstance(gemini, dict) and gemini:
        context["gemini"] = {k: gemini[k] for k in
                             ("model", "sha256", "cached", "calls", "input_tokens", "cost_usd", "input",
                              "publisher", "scope", "about_named_company", "publish_worthy",
                              "subject_ticker", "skipped", "error") if k in gemini}
    return {"context_json": json.dumps(context), "work_key": work["key"], "file_id": metadata.get("id") or "", "file_name": metadata.get("name") or "",
            "publisher": identity.get("publisher") or "unknown", "series": identity.get("series") or "",
            "doc_type": identity.get("doc_type") or "", "folder_date": work.get("folder_date") or "",
            "document_date": identity.get("date") or "", "outcome": outcome, "reason_codes": json.dumps(codes),
            "drafts_json": json.dumps(drafts), "posts": len(posts), "pipeline": review.get("pipeline") or "v1"}


_OUTCOME_COLUMNS = ("work_key", "file_id", "file_name", "publisher", "series", "doc_type", "folder_date", "document_date",
                    "outcome", "reason_codes", "drafts_json", "posts", "pipeline", "context_json")


def record_outcome(work: dict, review: dict) -> None:
    row = outcome_row(work, review)
    updates = ",".join(f"{c}=excluded.{c}" for c in _OUTCOME_COLUMNS[1:])
    now = datetime.now(timezone.utc).isoformat()
    held_at = now if row["outcome"] == "held" else None
    hrana_execute(
        f"INSERT INTO research_outcomes ({','.join(_OUTCOME_COLUMNS)},updated_at,held_at) "
        f"VALUES ({','.join('?' * len(_OUTCOME_COLUMNS))},?,?) "
        f"ON CONFLICT(work_key) DO UPDATE SET {updates},updated_at=excluded.updated_at,"
        f"held_at=CASE WHEN excluded.outcome='held' THEN CASE "
        f"WHEN research_outcomes.outcome='held' AND research_outcomes.expired_at IS NULL "
        f"THEN COALESCE(research_outcomes.held_at, excluded.held_at) ELSE excluded.held_at END "
        f"ELSE research_outcomes.held_at END,expired_at=NULL",
        (*[row[c] for c in _OUTCOME_COLUMNS], now, held_at))


def record_publication_block(work_key, post, outcome, reason_code, published_count):
    """Correct dispatch telemetry without replacing source metadata or prior drafts."""
    now = datetime.now(timezone.utc).isoformat()
    final_outcome = 'published' if published_count else outcome
    decision = {'postId': post.get('id'), 'outcome': outcome, 'reason_code': reason_code}
    draft = {'publicationId': post.get('id'), 'title': str(post.get('title') or '')[:300],
             'content': str(post.get('content') or '')[:600], 'held': reason_code,
             'detail': 'Publication refused by current research admission policy.'}
    hrana_execute("""UPDATE research_outcomes SET outcome=?, posts=?,
        reason_codes=CASE WHEN EXISTS(SELECT 1 FROM json_each(reason_codes) WHERE value=?)
            THEN reason_codes ELSE json_insert(reason_codes,'$[#]',?) END,
        drafts_json=CASE WHEN EXISTS(SELECT 1 FROM json_each(drafts_json)
            WHERE json_extract(value,'$.publicationId')=?) THEN drafts_json
            ELSE json_insert(drafts_json,'$[#]',json(?)) END,
        context_json=json_set(COALESCE(context_json,'{}'),'$.publicationAdmission',json(?)),
        held_at=CASE WHEN ?='held' THEN CASE WHEN outcome='held' AND expired_at IS NULL
            THEN COALESCE(held_at,?) ELSE ? END ELSE held_at END,expired_at=NULL,updated_at=?
        WHERE work_key=?""",
        (final_outcome, published_count, reason_code, reason_code, post.get('id'), json.dumps(draft),
         json.dumps(decision), final_outcome, now, now, now, work_key), timeout=min(HRANA_TIMEOUT_S, 5.0))


def recent_posts(days: int = 90) -> list[dict]:
    """Bounded keyset reads; incomplete novelty history is an error, never silence."""
    if type(days) is not int or not 1 <= days <= 90:
        raise ValueError("novelty lookback must be 1..90 days")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    cursor, posts = "", []
    for _ in range(100):
        rows = hrana_execute("SELECT id,title,content,timestamp,tags FROM posts WHERE timestamp>=? AND id>? ORDER BY id LIMIT 200", (cutoff, cursor))
        if not rows:
            return posts
        for row in rows:
            posts.append(dict(zip(("id", "title", "content", "timestamp", "tags"), row)))
            posts[-1]["tags"] = json.loads(posts[-1]["tags"] or "[]")
        cursor = rows[-1][0]
    raise RuntimeError("novelty history exceeds bounded pagination")
