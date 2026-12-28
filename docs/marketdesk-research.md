# MarketDesk research ingest

## Article-first publication and deferred PDF archive (2026-10-27)

The newsfeed publishes from the accessible MarketDesk article summary and chart images. Source bullets are input facts, never an appended list in the feed or reader. The model writes connected prose in Joe's voice, preserves source qualifications, and prefixes grounded security tickers with `$` before the final Humanizer review. Source identity, equity-research eligibility, fidelity, novelty and >=90 Humanizer gates remain mandatory. Company-focused equity research is limited to current portfolio/watchlist subjects.

PDF retrieval is not a publication dependency. New provenance uses `evidenceKind: article`, the exact MarketDesk article URL, no PDF page numbers, and a SHA-256 digest of the canonical article inputs. A later archived PDF adds a separate `pdfUrl`/`pdfHash` pair without changing article copy or its identity. Legacy PDF-backed posts remain supported; their raw summary lists no longer render.

Private editorial records live under `$RADON_RESEARCH_DIR/marketdesk/humanizer/<post-id>/<run-id>.json`. Each atomic snapshot retains the exact title/body, findings, deductions, qualitative checks, score and status for every rewrite attempt before further model I/O. Runs survive retries separately; final records bind the normalized `$` copy to its certificate hash. Directories are 0700, files 0600, and storage failures park the article without publishing or spending an attempt. These records never enter public post provenance.

Every discovered article is persisted before slow processing. Pending rows replay fairly from Turso even after leaving the latest-25 provider listing or the discovery lookback. Oversized source bullets fail explicitly instead of silently dropping a final qualification.

PDF archiving uses the authenticated JSON operation `GET /files/<id>/blob` on
https://marketdesk.ai; only the separate archive follows its authorized file redirect.
The independent [PDF archive service](marketdesk-pdf-archive.md) applies stricter PDF-only book/relevance selection and an adaptive account pace (starts at 900 seconds and batch 1, floor 300 seconds or `MARKETDESK_PDF_MIN_INTERVAL_SECONDS` when that is higher, batch grows after 8 clean cycles up to 6, rolling caps `MARKETDESK_PDF_DAILY_CAP` default 400 per day and `MARKETDESK_PDF_HOURLY_CAP` default 12 per hour; after a quota signal the interval still doubles, the batch resets to 1, every 4 clean cycles halve it toward the floor, and that file waits one extra interval; an interval already above 900 seconds arms that halving even when `last_error` is clear, and the next admission moves forward to the shorter interval. An expired download lease is reclaimed on the next claim, ahead of newest-published admission, up to a 24h ceiling on quota. Passing rows older than `MARKETDESK_PDF_MAX_AGE_DAYS` (default 7, counted from queue entry when a report queues late, at most 13 days after publication) retire as exhausted/aged_out) before retrying provider-authorized PDF access. The provider currently reports previews unavailable and downloads available, but no separate working download route has been verified. Its normal authenticated PDF operation can remain quota-blocked while newsfeed publication continues. No provider allowance is bypassed. A persisted `preview_quota` or `download_quota` deferral keeps the `marketdesk-pdf` error row and the archive oneshot exits 0. A Turso wire failure while seeding, selecting, or acknowledging a PDF does the same: the error row stays and the oneshot exits 0 so the next timer can retry. The classifier uses the chained exception type, including a timeout, a connection reset, and HTTP 502, 503, or 504. A statement error, including a missing table, still exits 1. A persisted provider `http_5xx` deferral keeps the error row, prints the public code, and the oneshot exits 0. `http_transport` (a download transport error, or a sign-in read timeout) keeps the error row and the oneshot exits 0. A sign-in read timeout is `login_transport`, or a Firebase transport timeout with no rejection in the same message. It does not double the account pace. A persisted `unauthenticated` backoff keeps that error row and exits 0 so later timer fires do not page while the throttle holds. A fresh blob `unauthenticated` still exits 1. `not_pdf`, `http_404`, and other non-5xx download failures still exit 1. A report that fails on its own (such as a provider `http_500` for one file) backs off per item and loses priority after three such failures, so it cannot starve the backlog. The one exception is the provider's 500 `Cannot read properties of null (reading 'path')` on `/files/<id>/blob`, which means marketdesk.ai has no bytes for that file: the session maps it to `file_missing`, the row is retired at once (`disposition_reason=file_missing`), and the cycle stays ok. An aged eligible backlog that is still being admitted reports `warn` (never pages); it reports `error` when the depth grows while, at the claim instant, the rolling daily cap has room and the account clock is due, nothing was admitted for 6 hours, or the oldest row passes 14 days ([backlog health](marketdesk-pdf-archive.md)).


`radon-marketdesk.timer` replaced the shared-folder Dropbox watcher
(`radon-research.service`, retired 2026-10-26) as the research feed's source.
Every 5 minutes it signs in to https://marketdesk.ai, lists the latest
library items, and for each new item reads MarketDesk's bullet summary and chart
images, stores charts as private research assets, and applies source, identity,
equity-research eligibility and duplicate safety. Every eligible report proceeds to copy in Joe's voice
through the shared model ladder and publishes one operator-only research post. Independently archived PDFs are
then copied into the operator's own Dropbox under `/Radon/MarketDesk`, mirroring
the library's folder layout. New PDF downloads require publication plus the
archive's separate portfolio/watchlist and relevance policy. Article publication
independently enforces the company-equity-research restriction. Previously archived assets keep their existing outbox behavior. No browser runs.

Existing research posts, assets and `research_post_sources` rows from the old
watcher stay served. MarketDesk retains separate topic/relevance admission from Dropbox intake v2,
but both enforce the same hard company-equity eligibility rule. GROUND, FIGURE MATCH and VERIFY calls are
not run. The copy is a voice rewrite
from MarketDesk's source title, bullet-summary facts and images, guarded by a
numeric firewall (below).

## Admission: portfolio/watchlist equity research only

**Research holds removed (Joe McCann, 2026-12-15).** Nothing is written as held any
more. An unknown publisher, an unresolved or mixed equity subject, and missing,
stale or partial book data now publish, including at the final-copy and
publication checks. A resolved issuer that is not in the current book is still
dropped, and so are duplicates. An item with no source text is dropped
(SOURCE_MATERIAL_MISSING), because there is nothing to ground copy on; a crash
heal whose published post is no longer visible is dropped
(EXISTING_POST_NOT_VISIBLE). At the start of each scrape, before the 24h expiry sweep, each cycle reopens up to 500 articles that are
still held (marketdesk_store.requeue_held), and they go through admission again,
so they publish or drop. Joe McCann, 2026-12-15 1:59 PM PT: holds that expired at or
after the fixed cutoff 2026-12-13T22:00:00Z (2:00 PM PT Dec 13) are replayed too, as a
one-time catch-up; holds that expired before it stay as they are. Replaying clears
expired_at and HELD_EXPIRED on the outcome row. The 24h expiry sweep skips MarketDesk
rows whose ledger status is still held or pending, so a cycle stopped before the replay
cannot expire items waiting to be replayed; it stays for any other held outcome row.

The operator clarified the standing restriction on 2026-10-28: company-focused
equity research is eligible only when every primary subject is in the current
portfolio or watchlist. The earlier interpretation that broad MarketDesk
admission allowed off-book company reports was incorrect. Macro, FX, rates,
commodities, broad index strategy, flows and positioning remain eligible.
Company names used as market context do not by themselves make a report issuer
research; off-book stock ratings, price targets, valuation theses and separate
issuer-research sections cannot be admitted under a broad desk-note title.

1. Identity: `research.identify` on the article title, summary, folders, and any
   publisher, institution, or sender already on the article. Layer order is the
   [shared resolver](dropbox-research.md). A topic bucket (`nuclear`, `other`)
   is not a publisher. Publication does not download a PDF to name the firm.
   The alias table is `research.publishers`.
2. Source facts must be present. Without them the item is dropped
   (`SOURCE_MATERIAL_MISSING`). An unknown publisher does not hold; admission
   continues and the audit records `PUBLISHER_UNKNOWN`. Holds that expired
   before 2026-12-13T22:00:00Z stay held. `python3 scripts/research/backfill_publisher_unknown.py`
   is dry-run and reads only that leftover held ledger. `--apply` is
   operator-approved and returns a named row to pending.
3. Shared `research.equity_admission` runs before copy/image models. A resolved
   issuer must be in `research.book.current_tickers`. Incidental references to
   watched peers do not qualify an off-book issuer. A usable book is the
   canonical watchlist plus an IB snapshot whose `last_sync` is within 15
   minutes. Missing, stale or partial book data publishes. Local JSON fallbacks
   are not consulted. A resolved off-book issuer is dropped
   (`EQUITY_RESEARCH_NOT_IN_BOOK`). An unresolved subject publishes. Every
   issuer in a resolved recommendation list must qualify. Always-publish desks
   (The Flow Show, a BofA Fund Manager Survey, a note authored by Hartnett, or
   Citadel Rubner GMI) and Deutsche Bank positioning stay on this gate when
   Gemini would otherwise skip it. A resolved off-book issuer still drops.
   Desk force-inclusion and operator notes cannot override that drop. The 24h
   expiry sweep still skips an always-publish held outcome.
4. Novelty drops `DUPLICATE_OF_PUBLISHED`, retaining the existing cross-publisher
   always-publish desk exception. This exception does not override eligibility.
   Duplicate detection stays on `research.novelty` fingerprints; a content score
   cannot see duplicates.
5. When `RADON_GEMINI_DECISIONS` is not `off`, `research.gemini_decisions`
   asks the model gateway (`decisions`) for Gemini Decision 2 (`gemini-decision-2`)
   answers:
   publisher, whether the publisher is identifiable, whether the note is about
   a named company, scope, and a logged `publish_worthy` score, in one call.
   Cheap skips (empty source, duplicates, non-PDF bytes) never call the API.
   Results cache by model + question-set version + `pdf_sha256` or the article
   `content_hash` in    `$RADON_RESEARCH_DIR/gemini_decisions.json`. Daily spend is stored in
   `gemini_decisions_spend.json` so a corrupt cache cannot reset the
   cap. Article-first MarketDesk admission sends extracted title
   plus excerpt plus pages 1-2, not PDF bytes. When PDF bytes are passed, the
   input is the first two pages (trial mean 12,145 tokens / 6.7 pages for a
   full file; a 2-page slice is an estimated ~3,626 tokens, about 70 percent
   cheaper, about $0.00036/doc at $0.10 per 1M input tokens). A confident
   publisher overlays `research.identify`, and only when the answer is one of
   the options its question offered: a document reaches the model with its own
   text, so an answer naming a firm no question listed is discarded rather
   than written onto the article. A present, confident
   not-named-company macro/strategy answer skips the equity regex, except
   always-publish desks and Deutsche Bank positioning, which stay on
   `equity_admission`. A scope the question did not offer is a rejection, not
   a missing scope, and does not skip that regex. Off-book drops stay on that regex; Gemini does not
   choose a ticker. `publish_worthy` is logged only. Missing key, kill switch,
   daily USD cap (default $1, `RADON_GEMINI_DECISIONS_DAILY_USD`, 0 is
   unlimited), HTTP timeout 15s with SDK retries off, a 20s per-doc / 60s
   per-cycle budget, or 429/5xx after three bounded outer retries fall back to
   identify plus equity_admission, including a missing gateway key or an
   unreachable gateway. Cycle JSON prints `gemini_calls`,
   `gemini_cached`, `gemini_skipped`, `gemini_input_tokens`,
   `gemini_cost_usd`, and `gemini_spend_corrupt` when the spend file cannot
   be read; `research_outcomes.context_json` mirrors the same blob.
   `GEMINI_API_KEY` is set on `radon-model-gateway.service` via `/etc/radon/env`.
   The model ladder is unchanged.
6. The source summary and images proceed to grounded copy generation without
   a generic model relevance SELECT. The final generated title, body and rendered figure captions are checked for
   equity eligibility again. A resolved off-book issuer drops. An unresolved
   subject or a missing book publishes. The copy then passes the existing numerical/ticker/source
   validation and exact-copy Humanizer certification. Source bullet lists are
   input facts and are never appended to the article.
7. The shared `research.publish` boundary checks the exact certified final copy
   against the current canonical book immediately before its database write.
   A resolved off-book issuer drops at this write too. An unresolved subject
   or a missing book publishes. A
   saved certificate or queued payload cannot retain eligibility after an issuer
   leaves the book. MarketDesk records a terminal eligibility outcome; the legacy
   Dropbox outbox parks the affected batch with payload/history preserved.
   Ordinary retries cannot republish it; explicit re-review reruns the gates.

Each cycle applies operator feedback first, preserving an actionable vote's
note before automatic replay can move that item to pending. Then
`marketdesk_store.requeue_suitable(limit=5)` atomically reopens
at most five held/dropped ledger rows carrying only retired relevance codes:
`DOC_TYPE_FX_PAIR_NOTE`, `SERIES_DENYLIST`,
`RULE_DOC_TYPE`, `RULE_PUBLISHER`, `NO_CANDIDATES`, `INVALID_CANDIDATE`.
The last code referred to an invalid preliminary SELECT candidate, not a
failed copy certificate. Current and legacy off-book equity decisions are not retired-policy replay candidates.
Source/identity/duplicate decisions and all failed,
published or already-pending rows are excluded. Each reopened row leaves the
eligible set, so retries never reset a live lease or its attempt budget.
Metadata, stored assets, Dropbox outbox state and operator notes survive.
The durable pending queue processes these references even outside the latest
listing/lookback, applying all current source and editorial gates again.
No global status reset or manual replay command is needed after deployment.

Outcomes remain mirrored to `research_outcomes` for Held-tab/history support.
Feedback sync still records preferences for the separate intake, and an
explicit "should have published" vote can reopen held/dropped MarketDesk work.
Its note is retained in the private review, but cannot override source,
identity, equity eligibility or duplicate safety. A "want more" vote on a published MarketDesk
post remains handled without revising the existing article.

## marketdesk.ai API (captured signed in, 2026-10-26)

The web app is a thin client over a cookie-authenticated JSON API. Real
responses are the test fixtures in `scripts/tests/fixtures/marketdesk/api_*.json`.

| Call | Returns |
|---|---|
| `POST /api/user/login {F: <Firebase ID token>}` | `{success: true}` and the httpOnly session cookie `A` (about 60 days). |
| `POST /api/mobile/latest/latest {institutions: []}` | The 25 newest item ids, newest first. |
| `POST /api/mobile/items/provision {pathIds: [...]}` | Per item: `name`, `t` (unix seconds), `type`, `institution`. |
| `GET /api/mobile/items/<id>/extra` | `summary` (markdown bullets `- **Head**: text`) and `images` (`iid`, `page`). Empty, or a `**Document Missing**` placeholder, until MarketDesk has processed the item. |
| `GET /api/mobile/items/<id>/path` | Folder chain: `Current / 2026 / October / Oct 26 / <bank> / <desk>...`. |
| `GET /files/<id>/blob` | The PDF bytes. `/standalone/<id>` is a pdf.js viewer over this URL. |

Signed out, an API call answers HTTP 200 `{"success": false}` and `/files/*`
answers 302; the session re-logs in once and retries. Chart images are public
objects at `https://box1.nyc3.cdn.digitaloceanspaces.com/charts/<id>/<iid>`,
fetched with a cookie-less opener that never follows redirects.

## Components

| Module | Role |
|---|---|
| `scripts/research/marketdesk_job.py` | One cycle: held-expiry sweep, operator feedback, policy replay, scrape, admission, publish, Dropbox outbox, health. Timer entry point, run by path. |
| `scripts/research/marketdesk_filter.py` | MarketDesk source, issuer eligibility and novelty admission before grounded copy. |
| `scripts/research/gemini_decisions.py` | Optional Gemini Decision 2 overlay on publisher and named-company gates after cheap skips. Calls the model gateway `decisions` operation; never holds the SDK or `GEMINI_API_KEY`. |
| `scripts/research/marketdesk_auth.py` | Firebase refresh-token exchange, password fallback, `POST /api/user/login`, cookie session with one re-login on a signed-out answer. |
| `scripts/research/marketdesk_bootstrap.py` | Laptop only. `--from-cdp` reads the Firebase refresh token from a signed-in marketdesk.ai tab in Chrome; `--check` exchanges it, logs in and lists. Never run in a unit. |
| `scripts/research/marketdesk_scrape.py` | JSON API client: latest listing, summary, chart images, folder chain, PDF blob, PNG re-encode. |
| `scripts/research/marketdesk_copy.py` | System prompt (voice doc plus humanize rules), em-dash scrub, `copy_problems` validator, model ladder call. |
| `scripts/research/marketdesk_store.py` | Turso ledger `marketdesk_articles` (claim, status, admission decision, bounded policy replay, re-queue, upload outbox) and `marketdesk_feedback_handled`. `claim` is one `/v2/pipeline` POST (PERF-045). |
| `scripts/research/dropbox_writer.py` | Write-scoped Dropbox client: identity check, idempotent upload, mirrored library path. Reuses one HTTP/1.1 socket per origin (PERF-047). |
| `scripts/research/publish.py` | `kind: "marketdesk"` provenance branch beside the unchanged `dropbox` branch. |
| `scripts/db/migrations/0102_marketdesk_articles.sql` | Ledger table; deletes the retired `dropbox-research` health row. |

## Claim pipeline (PERF-045)

`research.marketdesk_store.claim` sends insert, interrupted-lease accounting, attempt retirement, status read, and the new lease in one `/v2/pipeline` POST. The lease `UPDATE` repeats `attempts < MAX_ATTEMPTS` so a spent row cannot be leased if an earlier step errors. `hrana_execute_many` refuses a non-Linux host before it opens a request (R-749 / REL-338), matching `hrana_execute`; `claim` still calls the same gate itself. Budget: `scripts/tests/test_marketdesk_claim_pipeline_budget.py`.

## Dropbox write HTTP keep-alive (PERF-047)

`research.dropbox_writer.DropboxWriter` reuses one HTTP/1.1 socket per origin (`api.dropboxapi.com` for token refresh and RPC, `content.dropboxapi.com` for `files/upload`). Idle sockets retire after five seconds, measured from a complete successful response. Failed, oversized, or non-200 responses close the socket. A reused socket that dies before a status line is retried once on a fresh connection, except `oauth2/token`, which is never replayed. Tests that replace `urllib.request.urlopen` still take that seam. Budget: `scripts/tests/test_research_dropbox_writer_keepalive.py`.

## One cycle

1. Drain the Dropbox upload outbox (up to 10 published, held or dropped rows whose upload is
   missing, skipped or failed). It runs before the scrape so a slow or killed
   scrape can never starve uploads.
2. Sync feedback and re-queue actionable votes, retaining their notes first.
   Then reopen up to five retired relevance decisions (see Admission), then
   reopen up to 500 still-held rows (`requeue_held`) before any expiry sweep.
   A feedback fetch failure changes no vote state; automatic replay still runs.
3. Sign in: refresh-token exchange (else the THEMARKETEAR password fallback),
   then `POST /api/user/login`. An auth failure fails the cycle
   (`marketdesk-research` error).
4. List the 25 newest items. Items whose institution is The Market Ear or
   ZeroHedge are excluded (radon-newsfeed already carries that feed). Keep items
   inside `MARKETDESK_LOOKBACK_HOURS` (default 48) that the ledger has not
   published, held, dropped or failed out. Persist every new reference before
   processing. Do not scan PDF eligibility here. A pending row cannot enter
   the archive queue, and a Turso read timeout on that scan used to abort the
   oneshot before any article was published. Replay all durable pending rows with operator re-queues first
   and least-recently-attempted rows next, even outside that listing/lookback. If the oldest listed item is newer than the newest
   article the ledger knows, the cycle still publishes and then reports
   `listing_gap`: items between them may have been missed.
5. Per item, inside its own try: claim and lease the ledger row, heal a crash
   between publish and ledger write (`research_post_sources` already has the
   post id), read the summary and folder chain, run source/identity/equity-eligibility/novelty admission (a dropped item stops here,
   counted against `MARKETDESK_MAX_PER_CYCLE`), store up to 40 images. Up to 12
   are attached to the copy request when their file bytes sum to at most 9,000,000.
   That stays under the gateway's 10,000,000 byte decoded limit. Charts past
   that budget stay extra images and are not sent to the model.
   Write grounded prose from the original
   source facts, certify the exact final copy, publish, record. After the ledger
   write (including a crash heal that records an already published post), ask
   the archive to queue that article. A failure on that queue write, including
   `TimeoutError: The read operation timed out`, is logged and the article
   stays published. The PDF timer seeds any miss. A stop during that call still
   ends the cycle. An item MarketDesk has not summarised yet is parked as
   `summary_pending` (no attempt spent, not a failure, not counted against
   `MARKETDESK_MAX_PER_CYCLE`, default 5) and fails as `no_summary` once older
   than `MARKETDESK_SUMMARY_WAIT_HOURS` (default 6). A retry cannot change that
   outcome, so the deadline retires the row to `failed` at once (every attempt
   spent), writes one `marketdesk-research` warn row (provider-side, not
   actionable, so it stays out of the error digest), and the oneshot exits 0.
   The next cycle is green again. One other bad item never aborts the rest of the cycle. No new item
   starts after 150 seconds of the cycle; the rest wait for the next one.
6. Drain the outbox again when something was just published or dropped and write the
   `marketdesk-dropbox` row (the worse of the two outbox runs).
7. `publish.expire_stale_held()` runs after the scrape returns or fails, best
   effort. A kill during the scrape has not run the sweep. `requeue_held` runs
   at the start of the scrape, before listing. The sweep skips MarketDesk rows
   whose ledger status is still held or pending, and it skips an always-publish
   held outcome. Other held outcome rows still expire, which is why the sweep
   stayed after the retired watcher. A failure is logged and does not fail the
   cycle.

Publication comes before the Dropbox upload: freshness first. The Dropbox status
lives in the ledger, not in post provenance, because the upload can complete in a
later cycle.

## Idempotency (Turso-first)

- The post id is a pure function of the article id:
  `stable_post_id("marketdesk:" + article_id, "article")`.
- The post `timestamp` is the article's own publication time, so even an
  accidental re-publish never bumps the feed.
- `marketdesk_articles` rows are `pending`, `published`, `held`, `dropped` or
  `failed`. Each cycle reopens up to 500 still-held rows, including holds that
  expired at or after 2026-12-13T22:00:00Z. Holds that expired before that
  cutoff stay held. Dropped rows return through an operator re-queue, or
  through the retired-relevance batch of five. A
  `pending` row is retried until 5 attempts, then flips to `failed` and is
  never retried.
- Only article content verdicts spend an attempt (`no_summary`, `summary_too_large`,
  `bad_response`, every ladder rung rejecting the copy, HTTP 4xx). Outages are
  parked with no attempt spent: a ladder outage (HTTP, timeout, quota, no keyed
  rung), HTTP 5xx or 429, a transport error, and a session that stays signed
  out after one re-login (which also stops the cycle).
  Parked articles remain durably replayable after they leave the discovery lookback.
- The article cycle does not enqueue a PDF while discovering. It asks the
  archive to queue an article only after that article is recorded `published`
  (a new post or a crash heal). A Turso read timeout on that queue write is
  logged and the oneshot still exits 0. The PDF timer's `seed_missing` retries
  a miss. A read timeout on the article's own ledger or publish statements
  still fails the oneshot. A stop during the queue write still exits 143.
- PDF provider denials belong exclusively to the separate archive service. A
  `preview_quota` response persists an independent retry/backoff and an error
  health row; it does not park or stop article publication. No reset time is
  assumed. Existing pending article rows from the former PDF-first path replay
  automatically under the article-only flow.
- `claim` writes a lease before the slow work. A run killed mid-article
  (`TimeoutStartSec`, SIGTERM) leaves it, and the next claim counts that
  attempt, so an article that always overruns retires after 5 kills.
- A SIGTERM exits 143 and the unit maps it with `SuccessExitStatus=143`: a
  deploy's `stop-clean` lands on this 5-minute oneshot often and must not leave
  it `failed`. A hung cycle still fails as `Result=timeout`, and the
  `marketdesk-research` health row still records the SIGTERM as `error`. Not
  75: `radon-app-runtime run` exits 75 for a surviving orphan container.
- A cycle whose only article failures are `no_summary` keeps that error row
  and exits 0. The row is the P2 signal. Exit 1 made every 5-minute timer
  fire a new `InactiveEnterTimestamp` and a P1 page. A parked outage, a
  listing gap, a copy or transport failure, and any mix of those with
  `no_summary` still exit 1. Do not `reset-failed` for the deadline. The
  deadline retires the row to `failed` in that one cycle; an operator re-queue
  revives it. Retrying spent four more red cycles on the same verdict
  (`Z9DQGZqmzRy`, 2026-11-11: MarketDesk's summarizer answered "The document
  content was not provided" instead of bullets).
- A cycle-level socket failure (a bare `TimeoutError` or connection reset, or
  `DbHttpError` whose message starts with `TimeoutError:`,
  `ConnectionResetError:`, `RemoteDisconnected:`, `IncompleteRead:` or
  `research transaction transport failed: <one of those>`) keeps the
  `service_cycle` error row, logs `cycle deferred: transport ...` and exits 0;
  the next timer fire retries. One Hrana read timeout at 2026-11-15 05:34 UTC
  latched the unit failed and paged although the next four cycles were clean.
  A Turso statement error, missing credentials, and per-article failures
  (the `no_summary` rule above) are unchanged.
  Managed cancellation bypasses provider exception handlers, so interrupted
  requests do not advance the model ladder; cleanup and the error heartbeat
  still run before exit 143.
- `TimeoutStopSec=40` (this unit and `radon-marketdesk-pdf.service`): a cycle
  that does not exit on SIGTERM is SIGKILLed before the deploy helper's 60s
  stop wait ends. The 90s default outlived that wait on 2026-10-27 and the
  deploy exited 71 with every radon service stopped. Pinned by
  `cloud/tests/test_systemd_services.py::TestMarketdeskStopFitsTheDeployWait`.
- The private research store holds the rotated refresh token
  (`$RADON_RESEARCH_DIR/marketdesk/firebase.json`, mode 0600), image/PDF assets
  and editorial audits. The per-cycle temp workdir is deleted at cycle end;
  the session cookie lives in memory for one cycle. Article status, archive
  admission and published provenance remain canonical in Turso.

## Copy rules

The system prompt is Joe's voice (`docs/joe-mccann-social-voice.md`) with the
humanize rules ported in. Em dashes are scrubbed in code before validation and
never burn a ladder rung. `copy_problems` rejects a draft (the ladder moves to the
next rung) for: a number that does not appear verbatim in the scraped source
text, any Market Ear or ZeroHedge mention, banned AI phrases, markdown, emoji,
caption keys that do not match the attached images, structural humanize tells
(`underscores`, a sentence-opening `Additionally,`, `serves as` / `stands as`,
`not just` / `not only ... but`, a trailing `, highlighting` style clause), or
length limits. The figures are attached to the request
(`complete_multimodal_json`), so captions are read off the images. Each attached
PNG is at most 3,750,000 bytes, and the attached set sums to at most 9,000,000
bytes. The gateway rejects a decoded set over 10,000,000 bytes as
`request_too_large` before any provider runs. Overflow charts stay extra images. Ladder
exhaustion leaves the article unpublished (see the attempt rules above). The
ladder is `scripts/clients/model_ladder.py`. Image and text copy use that
shared order, grok included. NVIDIA and Cerebras stay paused at the gateway.
A reply the caller's `accept` rejects resumes the next rung. Each later live
rung then gets 60 seconds, so a rejected draft can run past the 120 second
copy timeout. An accepted draft does not. The short `copy_problems` codes are
stored on `marketdesk_articles.last_error` (truncated, no draft body) and are
included in the `marketdesk-research` health error. An incomplete provider reply is a rung failure: the gateway tries the next
live provider before the article stops. A gateway envelope that is still
incomplete or invalid after that failover raises `ModelResponseError` and
stops the article (`CopyUnavailable`). The figure-bearing copy call asks for
`COPY_MAX_TOKENS` (8000) output tokens. At 3000, `claude-haiku-5-5` returned an
incomplete reply with 12 figures attached (live probe, 2026-12-20); the
text-only Humanizer calls keep 3000. Captions obey the same
numeric rule as the content (system rule 26), since chart values are not in
the source text.

`research.publish` refuses any research post without a valid Humanizer
certificate (`scripts/research/humanizer.py`), so `marketdesk_copy.certify` runs
the shared Humanizer review over the accepted title and content through
`complete_text_json`. A rewrite it requests is accepted only when it still passes
`copy_problems` against the same source text and needs no em-dash or quote scrub.
Each review and rewrite reply goes through `humanizer.reply_ok` as the ladder's
accept hook, so a rung that misquotes the copy falls to the next rung instead of
failing the article (`malformed_review`). A review the ladder cannot reach parks
the article; a failed review spends an attempt. The certificate is stripped from `research_post_sources` on publish.

Source bullets are bounded input only: up to 20 items, at most 3000 characters
per item. Oversized input is rejected explicitly rather than silently losing
a trailing qualification. Markdown bold markers are stripped during parsing.
Source bullets are never appended to the article or reader. Actual security
ticker symbols receive `$` before the final Humanizer score and certificate;
an overlapping symbol needs an explicit source security marker and stock
context at that occurrence. Ordinary AI spending, country/currency labels
and compound index labels stay plain. Unclear bare security mentions fail
validation and must be clarified before certification. The publisher is the bank folder of the library chain (`Goldman Sachs`,
not the `S&T` desk label), else the item's institution. The `MARKETDESK` tag is
always first.

## Dropbox layout

Uploads go to the operator's own Dropbox (personal account, home namespace),
mirroring the marketdesk.ai library chain, which is the shared folder's layout,
and keeping the library item name:

```text
/Radon/MarketDesk/<YYYY>/<Month>/<Mon> <D>/<bank>[/<desk>...]/<item name>.pdf
/Radon/MarketDesk/2026/October/Oct 26/Goldman Sachs/S&T/GS Molavi Ruminations Macro, Micro, Markets 26 Oct 2026.pdf
```

The chain is stored in the post provenance (`folders`, `fileName`) and in the
ledger (`folders_json`, `file_name`, for held and dropped items) so the outbox
can upload in a later cycle. Separators, colons and control characters in a name
become spaces; leading and trailing dots and spaces are trimmed. A post without a
dated chain falls back to `/<YYYY>/<Month>/<Mon> <DD>/<slug>-<article_id>.pdf` on
the America/New_York date. Uploads use `mode=add`, `autorename=false`; a 409
conflict whose content hash matches is success, and a same-name conflict with
different bytes retries once as `<item name> (<article_id>).pdf`. The returned path
is compared in Unicode NFC form: Dropbox composes accented letters that
marketdesk.ai may send decomposed. The existing
`DROPBOX_*` reader credentials are read-only by contract and are never used for
writes.

## Credentials and environment

All optional; each is read with a default. Documented in `cloud/.env.example`,
none in `cloud/config/required-env.txt`.

| Name | Effect when unset |
|---|---|
| `MARKETDESK_FIREBASE_REFRESH_TOKEN` | No session seed. The rotated token in `firebase.json` wins once present; otherwise the password fallback runs. |
| `THEMARKETEAR_EMAIL` / `THEMARKETEAR_PASSWORD` | Already required for the newsfeed. Fallback only; the account has no password sign-in method today. |
| `MARKETDESK_MAX_PER_CYCLE` / `MARKETDESK_LOOKBACK_HOURS` | 5 / 48. |
| `MARKETDESK_SUMMARY_WAIT_HOURS` | 6: an unsummarised item fails as `no_summary` after 6 hours. |
| `MARKETDESK_ASSET_HOSTS` | Only the MarketDesk chart CDN serves images. |
| `DROPBOX_WRITE_APP_KEY` / `DROPBOX_WRITE_REFRESH_TOKEN` / `DROPBOX_WRITE_ACCOUNT_ID` | Uploads skipped; posts still publish; `marketdesk-dropbox` reads `paused`. |
| `DROPBOX_WRITE_ROOT_NAMESPACE_ID` | Namespace check skipped. |
| `DROPBOX_WRITE_ROOT` | `/Radon/MarketDesk`. |

## Runtime

`cloud/services/radon-marketdesk.service` is a `Type=oneshot`, `User=radon`,
`UMask=0077` unit, `TimeoutStartSec=270` (under the 300s cadence),
`StartLimitIntervalSec=1800` with `StartLimitBurst=10` (6 healthy starts per
window). `radon-marketdesk.timer` fires `*:04/5:41`, `AccuracySec=1s`,
`Persistent=false`.

Its `runtime-container.conf` drop-in (control plane) runs the job in the Python
app image through `radon-app-runtime`:

- the private research bind `/var/lib/radon-private/research` read-write at
  `/var/lib/radon/research`, and no data, media or 2FA lease binds;
- an isolated bridge network, the vendored seccomp profile
  (`/etc/radon/seccomp/chromium.json`, refused if missing or untrusted) and a
  512m `/dev/shm`, the same isolation as the newsfeed. The job no longer runs a
  browser; the isolation stays because it still parses third-party content;
- an env allowlist: Turso, `THEMARKETEAR_*`, `MARKETDESK_*` and
  `DROPBOX_WRITE_*`. The read-only `DROPBOX_*` reader, B2, IB, Clerk secrets,
  provider tokens and model API keys never enter the container;
- the private inference socket, read-only, with `RADON_MODEL_GATEWAY_REQUIRED=1`.
  No subscription grant directory is mounted here. Antigravity isolation runs
  inside `radon-model-gateway`, which owns the canonical grants. See
  [the model gateway](model-gateway.md).

The radon-api container keeps its read-only research bind, so existing and new
research assets are served by the same authenticated route.

### Installation contract

`setup-vps.sh` inventories `radon-marketdesk.{service,timer}` and
`enable_services` enables the timer: every 5 minutes (`*:04/5:41`), the
marketdesk.ai research ingest that replaced the shared-folder watcher. Its
Type=oneshot `runtime-container.conf` drop-in (control plane, in the
bootstrap, helper and manifest lists) runs `scripts/research/marketdesk_job.py`
in the Python image as a research unit (rw private research bind, no data,
media or lease binds) with the newsfeed's Chromium isolation: bridge network,
the seccomp profile (start refused without it), 512m `/dev/shm`, an env
allowlist and the read-only inference socket. Provider grants stay on the
model gateway. Heartbeats `marketdesk-research` and
`marketdesk-dropbox` (15m). `radon-research.service` is retired:
`restart-managed` and `recover` run `retire_research_watcher` (disable --now an
enabled watcher, stop a hand-started one, then delete the installed unit file
and drop-in and `daemon-reload`; never fatal). The unit and its code are no
longer in the repository.

## Health

| Row | Writer | Window | States |
|---|---|---|---|
| `marketdesk-research` | `service_cycle`, continuous bucket | 15m | `ok` every completed cycle (including one with no new article, and one whose only extra failure is the post-publish PDF queue write); `error` on auth, listing or Turso failure, a SIGTERM, a `listing_gap`, a cycle where articles failed or parked and none published, or any article retired to `failed`. Error text is the first line only, bounded. An item waiting for its summary is not an error. A `no_summary` deadline still writes this error row, and the oneshot exits 0. A Turso read timeout while queueing an already published article does not write this error row. A chained wire timeout that the cycle stores and re-raises still writes this error row, and the oneshot exits 0. A cause-less statement error still exits 1. |
| `marketdesk-dropbox` | `record_service_health`, continuous bucket | 15m | `ok` after a cycle with write credentials and no upload failure; `paused` when all three write credentials are absent (a warning, never the error bucket); `error` when an upload failed (retried next cycle) or when only some write credentials are set. It never reports the PDF archive backlog; that is the `marketdesk-pdf` row alone. |

Both rows are registered in `scripts/watchdog/services.py` and
`web/lib/serviceHealthWindows.ts`, and both map to `radon-marketdesk.service` in
`scripts/api/service_log_units.json` for the admin log view.

A stored `dropbox-research` row is not one of these writers. Readers mark it
retired and the watchdog does not page it. The operator stop is
[retired dropbox research health](incident-runbook.md#retired-dropbox-research-health).

## Operator steps before enabling in production

1. Sign in to marketdesk.ai with Google in a Chrome started with
   `--remote-debugging-port=9222`, then run
   `python scripts/research/marketdesk_bootstrap.py --from-cdp http://127.0.0.1:9222`.
   Copy the token from the 0600 file it writes (it prints no secret) into
   `/etc/radon/env` as `MARKETDESK_FIREBASE_REFRESH_TOKEN`. `--check` exchanges
   it, logs in and lists the latest items, then reports `ok` or `failed`.
2. Create a full Dropbox (not App Folder) scoped app on the operator's personal
   account with `account_info.read`, `files.metadata.read` and
   `files.content.write`; mint an offline PKCE refresh token and set
   `DROPBOX_WRITE_*`. Done 2026-10-26: app `radon-marketdesk-writer`, personal
   account; the values are in the laptop `.env`.
3. After a green deploy, confirm the retired watcher is gone and the timer is
   live, then that the first ledger row and post landed in Turso:

```bash
systemctl cat radon-research.service             # fails: no such unit (deploys uninstall it)
systemctl list-timers radon-marketdesk.timer
journalctl -u radon-marketdesk.service -n 50
```

## Runbook

- **Symptom:** `radon-marketdesk.service` is `Result=exit-code` and the
  `marketdesk-research` message is `TimeoutError: The read operation timed out`,
  while `marketdesk-dropbox` is `ok` in the same cycle and sibling Turso
  writers are `ok`. The scrape stored a chained wire error, then the cycle
  re-raised it in a way that dropped the cause, so the oneshot treated it as
  a statement error. The job keeps that cause. The error row stays, and the
  oneshot exits 0. A cause-less statement error still exits 1. Do not
  `reset-failed` as the fix. The next timer after deploy retries.
- **Symptom:** `radon-marketdesk.service` is `Result=exit-code` and the
  `marketdesk-research` message ends in `Gateway returned an incomplete or invalid model response`,
  the oneshot span is about 9 seconds, and a text JSON canary succeeds. The
  article's charts sum past the gateway image budget. The job keeps the
  attached set at or under 9,000,000 file bytes. Overflow
  charts stay extra images and the article still publishes. Do not `reset-failed`
  as the fix. The next timer after deploy retries the pending row.
- **Symptom:** `radon-marketdesk.service` is `Result=exit-code` and the
  `marketdesk-research` message is `N of N articles failed; last error: no_summary`.
  The provider still had no bullet summary after `MARKETDESK_SUMMARY_WAIT_HOURS`
  (default 6). The ledger row is `failed` with `last_error` `no_summary`, all
  attempts spent, so only that one cycle is red. The oneshot exits 0 and the
  error row remains the signal. Other article failures still exit 1. Do not
  `reset-failed` as the fix. A summary that arrives later needs an operator
  re-queue to publish.
- **Symptom:** `marketdesk-research` is `error` or stale.
  - Read `journalctl -u radon-marketdesk.service -n 100`. `MarketDeskAuthError`
    means the refresh token and the password fallback both failed: rerun the
    laptop bootstrap and replace `MARKETDESK_FIREBASE_REFRESH_TOKEN`.
  - A unit in `start-limit-hit` is parked by the crash-loop brake:
    `systemctl reset-failed radon-marketdesk.service` after fixing the cause.
  - `bad_response` or HTTP 4xx on every item after a marketdesk.ai change is an
    API change: recapture the `api_*.json` fixtures signed in and update
    `marketdesk_scrape.py`.
- **Symptom:** `marketdesk-dropbox` is `paused`. Write credentials are absent.
  Posts are still publishing; set `DROPBOX_WRITE_*` and the outbox uploads the
  backlog on the next cycles.
- **Symptom:** `marketdesk-dropbox` is `error`. An upload failed (conflict with
  different content, token, account or namespace mismatch). The row is retried
  every cycle; the ledger's `last_error` names the article.
- **Rollback:** `systemctl disable --now radon-marketdesk.timer` stops new posts.
  Published rows stay. The retired watcher is not a rollback target: deploys
  disable it on every `restart-managed` and `recover`.

## Generated-copy editorial admission

Every generated title, body and figure caption passes the shared Humanizer
review before publication. The exact-copy certificate includes captions and the
current rubric version. Deterministic structural checks reject negative
parallelisms, including comma and sentence-split variants, even when a model
reports no findings. A score of at least 90 and no qualitative findings are
required. Rewrites retain source numbers, attribution, direction and conditions;
a separate semantic check precedes the last editorial review. Failed captions
hold the article for regeneration. Stale outbox certificates require re-review.

The cross-service contract and share/cache behavior are documented in
[Generated-copy Humanizer gate](generated-copy-humanizer.md). Existing published
rows require separate reviewed corrections; deploying this gate does not rewrite
article history.

## Requested PDF backlog precedence

The archive can reserve download slots for an operator-requested cohort using
`marketdesk_pdf_store.prioritize(article_ids)` after migration 105. Preference is
stored in the shared queue and survives workers/restarts. It changes neither
article admission/copy nor provider retry/account clocks. Current publication,
source and strict PDF relevance checks remain mandatory. See
[PDF archive priority](marketdesk-pdf-archive.md#requested-backlog-priority) for
activation, eligibility, deadline and rollback behavior.
