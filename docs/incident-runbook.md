# Incident Runbook

Documented production failure modes, backfilled from git history and postmortems.
Incident JSON artifacts are produced by `scripts/incident_watchdog` (see bottom);
each artifact's `case_id` anchors into this file. Triage them with the
`/incident <path>` slash command, which follows
`.claude/skills/incident-response/SKILL.md`.

**Global rules that apply to every case:**

- HTTP 200 is transport truth only. `/api/service-health`, `/api/probe/freshness`,
  and `:8330/status` all return 200 during real outages — judge the BODY.
- Journal freshness on `/api/probe/freshness` during RTH is pipeline liveness:
  `journal-sync` still ok inside its open window, and no live `journal-gap-sli`
  row with `missing_exec_id_count>0`. Last-fill `age_secs` is informational.
  One error cycle, a gap-sli self-error, or a stale gap-sli heartbeat does
  not page. A missing row still fails the leg.
- An anonymous 401/404 on a protected route is the auth perimeter, not an outage.
  Liveness curls use the public `/sign-in` route only.
- A bounded-probe timeout is `unknown`, never `down`. Off-hours quiet is normal
  for RTH writers. "Off-hours" includes exchange holidays and the afternoon of
  a half day: the classifier asks `utils/market_calendar.is_market_open_et`.
- `radon restart` cycles the IB Gateway (a 2FA push). App-tier-only work uses
  `radon unit restart <unit>`. The wrapper takes the full unit name with its
  `.service` or `.timer` suffix and exits 2 on a bare name
  (`cloud/scripts/operator-radon.sh`).

---

## newsfeed-explain-chart-post

- **Detection:** Explain on a research card returns the red toast "Could not explain this post. Try again." The post has several chart images. Retry repeats the same toast. The SSE error event is that sentence with status 502, or the request never reaches the model (400).
- **Mechanism:** Research posts publish up to 12 figures. Explain treated more than 4 image URLs, or a body over 12,000 characters, as an invalid request and the client replaced every server sentence with the same toast. Charts that did load could still fail the whole call: a wide PNG under the old 2MB cap is rejected by the model gateway on pixel count, two chart payloads can 413, and the draft plus the Humanizer review shared one 90s abort with no retry. The review fails closed on an em dash, a curly quote, or malformed reviewer JSON, so a usable draft was thrown away. None of those failures were cached, so the next tap repeated them. Earlier fixes (disclaimer strip, admitted-host image fetch, parallel fetches, Humanizer publication) never changed the 4-URL rejection or the fail-closed review.
- **Discriminating check:** `POST /api/newsfeed/explain` with 6 `https://media.radon.run/...` URLs and a long Morgan Stanley-style body. 400 means this case. A 200 stream whose `result.explanation` is non-empty is the fixed path, including `hasImage: false` when the charts were dropped. The log line is `[newsfeed/explain] code=image_degraded` or `code=review_degraded`, not a bare 502.
- **Fix:** truncate instead of rejecting, drop oversized or over-pixel charts, retry transient gateway failures, explain from text when vision fails, publish a locally checked draft when the reviewer fails, and never write a failure sentence. Regression: `web/tests/newsfeed-explain-resilience.test.ts`.
- **Do not:** add a visible "not investment advice" line. That guard stays in the prompt. Do not cache the toast text.

## off-book-equity-research-publication

- **Detection:** research feed cards contain company earnings previews, stock
  ratings, price targets or valuation theses whose primary issuers are absent
  from the current portfolio and watchlist. A Humanizer certificate establishes
  copy review, not publication eligibility.
- **Mechanism:** the MarketDesk all-suitable policy bypassed the book gate;
  Dropbox desk/operator overrides could bypass its older single-stock triage.
  A broad source title could also produce a company-focused final rewrite;
  certified outbox payloads could bypass intake checks on later publication.
  Title/body-only checks also missed issuer ratings in figure captions. Adding
  generated captions after editorial certification invalidated the digest and
  could repeatedly return the payload to source review.
- **Discriminating check:** freeze actual served/published rows and original
  source titles, read the canonical watchlist, and verify current portfolio
  underlyings with `scripts/ib_sync.py`. Compare primary issuers, not incidental
  watched peers. Preserve macro, fixed-income, FX, flows and broad strategy;
  stock-picking sections inside macro wrappers require separate eligibility.
- **Containment:** pause only `radon-marketdesk.timer` and its active oneshot
  through `radon unit stop` while the gate is being repaired. Preserve the feed
  and original source assets. Reversibly quarantine independently reviewed
  violations with complete original row/provenance/ledger backups, fresh book
  evidence, atomic compare-and-swap writes and durable readback receipts.
  Never classify these as retired relevance holds that auto-replay.
- **Remediation:** shared primary-subject eligibility before copy/image models and again
  on the final title, body and rendered figure captions. Require all primary issuers in a complete canonical
  book with a portfolio sync no older than 15 minutes. Unknown subject/scope or
  unavailable book remains held. The shared publisher repeats the check against
  the exact certified copy and fresh book immediately before writing. Outbox
  refusals preserve payloads/history and stop ordinary replay. No desk or
  feedback override bypasses it. Added generated-chart captions receive a fresh
  final Humanizer assessment; optional visual failure restores the exact
  certified pre-chart article, while a new prose finding holds publication.
- **Regression:** `scripts/tests/test_research_equity_admission.py` covers
  international symbols, named-only companies, peer mentions, mixed issuer
  lists, stale/partial books, macro/credit preservation and pre-publication
  enforcement. Record the exact failing/green results and production scope in
  the PR and private operation audit.

## test-created-operator-hold-page

- **Detection:** a Pushover `IB Gateway HELD` page names actor `test` and
  reason `operator web login`, while the broker hold file remains cleared.
- **Mechanism:** `test_ib_watchdog_operator_hold.py` isolated hold/lock/audit
  files but called the real `_page_operator`; inherited or dotenv-loaded
  Pushover credentials could turn the fake hold into an operator page.
  Cloud RED at `1cdf8f37` reproduced one attempted delivery with a fake sender.
  The exact execution that emitted the reported October 18 page is unconfirmed.
- **Discriminating check:** compare the broker's hold file and hold audit with
  existing watchdog journal samples around the page timestamp. The reported
  `2026-10-18T04:51:24Z` test hold was absent from broker state; adjacent journal
  samples reported `healthy:reachable/authenticated`. A message alone does not
  establish that the broker is held; do not resume or restart it on that basis.
- **Remediation:** root `conftest.py` removes inherited Pushover credentials
  before collection/worker spawn and per test, strips them after dotenv loads,
  and blocks real urllib/requests delivery and cancellation to Pushover. A
  recorded transport attempt fails teardown even if a notifier catches the
  exception. Notification tests explicitly set synthetic credentials and fake
  the sender/HTTP boundary. Hold-cycle tests default to a fake `_page_operator`;
  paging semantics tests supply their own observable sender. Production
  notification, hold and Gateway recovery code is unchanged.
- **Regression:** `scripts/tests/test_pushover_test_isolation.py` exercises
  root/API/cloud subtrees, dotenv reloads, delivery/cancellation, both clients
  and swallowed exceptions. The hold regression exercises the actual cycle.
  Every RED probe replaces the last transport boundary, so reproducing the
  defect never sends a real page.

## prestage-subscription-publisher-upgrade

- **Detection:** first-upgrade prestage reports `Subscription service environment
  publication failed` or `Cannot open production deploy lock`, while ordinary
  deployment can still synchronize its control plane and complete.
- **Mechanism:** prestage precedes the job's pinned synchronization. The incoming
  runner may require a publisher action/grant or canonical lock inode that the
  installed control plane does not provide until that synchronization.
- **Discriminating check:** `cloud/tests/test_subscription_service_env.py`
  exercises real publication/main paths; `cloud/tests/test_deploy_lock_migration.py`
  exercises the real outer entrypoint with isolated filesystem authority and
  command sensors. Stage must skip subscription publication and may defer
  without work only for proven canonical first-bootstrap absence. Unsafe or
  uncertain paths must refuse; normal deploy must require publication/locks.
- **Remediation:** preserve recover-only, pinned control-plane sync, then ordinary
  deploy. Prestage's lock readiness check reads trusted directory metadata and
  never creates a lock, starts a deployment child/privileged helper, changes a
  journal or publishes an environment file. Existing canonical directory authority, exact parent mode
  and group must validate before missing-leaf deferral. Custom overrides,
  recovery compatibility and normal required locks/publication remain unchanged.
  Do not relax grants or alter rollback journals. A failed-job rerun may also
  rerun dependent deployment jobs; observe the entire run before proceeding.

## control-plane-isolation-admission

- **Detection:** `radon-deploy-root sync-control-plane` exits 76 with
  `control-plane interpreter isolation is missing` before candidate bootstrap.
  A missing fixed helper is also an admission failure, not a service outage.
- **Discriminating check:** run `cloud/tests/test_root_python_isolation.py`;
  the isolated validator fixture must ignore caller module paths and accept
  the actual five helpers. Alternate unisolated interpreter spellings and
  missing-helper fixtures in `test_sync_control_plane.py` must refuse bootstrap.
- **Fix:** preserve `-I` on inline Python in `deploy-root-helper.sh`,
  `bootstrap-control-plane.sh`, `operator-radon.sh`, `ib-gateway-control.sh`
  and `radon-app-runtime.sh`. Repair the reviewed source rather than bypassing
  admission. Stage only immutable approved source under root ownership and
  run the role-specific bootstrap transaction; verify the installed manifest
  with `radon-deploy-root verify-control-plane` and retain its receipt.
  Control-plane reconciliation does not restart services; verify service
  identities remain unchanged before retrying the normal deployment.

## combo-replace-ib-202-cancel

**Combo modify cancel-replace treats IB error 202 as a failed cancel and never
places the replacement.** Peak incident: 2026-09-04, `/orders` modify of a
working BAG. Toast: `Replacement incomplete during cancellation` /
`Cancelled: none reported` / `IB error 202: Order Canceled - reason:`. IBKR
Mobile later pushed that the original was cancelled.

- **Mechanism:** Combo modify always cancel-then-places. `ib_order_manage.cancel_order`
  waits 5s for the order to leave the book. IB 202 ("Order Canceled - reason:")
  is the cancel confirmation, not a reject. If the BAG stays `PendingCancel`
  past the poll, the subprocess exits 1. `_extract_error_message` prefers the
  last stderr line (`IB error 202: …`) over the JSON timeout. `/orders/replace`
  then wraps that as `REPLACE_PARTIAL` / `phase=cancellation` with
  `cancelled=[]` and skips `_orders_place_after_rate_reservation`. Original
  gone at IB; replacement never transmitted.
- **Detection:** `/orders` error toast with `replacementOrderRef=radon-replace-`
  plus `IB error 202`; IBKR push "order cancelled"; open-order snapshot missing
  the row and no new working replacement.
- **Discriminating check:** `cancel_order` with errorEvent 202 while the
  snapshot is still `PendingCancel` is `acked` for `classify_cancel`, then named
  from executions. `POST /orders/replace` places only when `cancelOutcome` is
  `cancelled`. A 201, filled, partial, unknown, or still-working cancel must not
  place (`CANCEL_NOT_CONFIRMED`).
- **Fix:** treat 202 as cancel acknowledgement in `ib_order_manage.cancel_order`;
  `classify_cancel` names the outcome from executions. `/orders/replace` places
  only when `cancelOutcome` is `cancelled`. Filled, partial, unknown, and
  still-working raise `CANCEL_NOT_CONFIRMED`.
- **Regression:**
  `scripts/tests/test_ib_order_manage.py::TestCancelOrder::test_cancel_succeeds_when_ib_202_arrives_while_order_still_working`,
  `scripts/api/tests/test_order_replace_state_machine.py::test_replace_treats_ib_202_cancel_as_confirmed_and_places`.
- **Code:** `scripts/ib_order_manage.py`, `scripts/api/server.py`
  (`_cancel_already_confirmed`, `_orders_replace_after_rate_reservation`).

## turso-destroy-storm

**undici Agent destroy storm / Turso per-IP socket exhaustion.**
Peak incident: 2026-07-02 21:32–23:37 UTC, P1, every DB-backed Next.js route dark.

- **Mechanism (layered):**
  - L0 (`fad048a7`): the long-lived Next.js process caches one libsql client whose
    undici keep-alive pool goes stale; a reused dead socket hangs every query at
    its 3000 ms deadline simultaneously.
  - L1 (`e640b532`): hung keep-alive connections accumulated (59 at peak) until
    Turso stopped servicing new requests from the VPS IP.
  - L2 (`4fcd835b`, THE storm): the L1 fix made `resetDb()` destroy the shared
    undici Agent on every failure from every caller. `Agent.destroy()` aborts all
    in-flight requests (`TypeError: fetch failed`, cause `UND_ERR_DESTROYED`);
    each aborted request's catch called `resetDb()` again — a self-sustaining loop
    only a process restart could quiesce.
  - L3 (`a1fd22da`): isolated tail-latency timeouts were still tearing the pool
    down; teardown now requires a second reset inside a 10 s cluster window.
- **Detection:** `/api/service-health` returns 200 with a single synthetic
  `turso-db` error row + `warning`; journald bursts of
  `[dbExecute:<label>] fetch failed` / `read timed out after 3000ms` across
  unrelated routes at once; `UND_ERR_DESTROYED` in `err.cause` = self-inflicted,
  `ECONNRESET`/`ETIMEDOUT` = real network. TCP probe on :3000 stays green.
- **Discriminating canary:** a Python Turso read from the same host in the same
  minute. Canary succeeds ⇒ Node-local wedge, `radon unit restart radon-nextjs.service`
  helps. Both fail ⇒ upstream Turso — do NOT restart-flap; stand down and probe
  from a second network (`feedback_turso_http_pipeline_incident_signature`).
- **2026-08-13, 401 is not a wedge.** `/api/service-health` stays Clerk-protected.
  The loopback watchdog sends `Authorization: Bearer $RADON_PROBE_FRESHNESS_TOKEN`.
  HTTP 401/403, a missing token, or any non-200 without a `turso-db` error row
  is `unknown`: no wedge count, no restart, no `nextjs-db-read` error row.
  A real wedge is HTTP 200 with a synthetic `turso-db` error row, or a
  transport failure to :3000.
- **2026-08-06 recurrence — feature-detection vs the retired replica.**
  `syncDb()` guarded with `"sync" in db`, but @libsql/client's HTTP client
  DEFINES `sync()` and throws `SYNC_NOT_SUPPORTED`. The guard passed, the call
  threw, and `readOrdersFromDb`'s catch armed a pool teardown on EVERY
  `/orders` read; two arms inside the 10 s cluster window escalated to a real
  `Agent.destroy()` that aborted unrelated in-flight requests — 503s on
  watchlist/profile/portfolio while Turso itself was healthy (Python canary
  76 ms). Fixed by gating `syncDb` on the replica being ENABLED, never on
  method presence. Lesson: after retiring a subsystem, audit its
  feature-detection guards — a method that exists and throws is not absence.
  Diagnosis required instrumentation: the teardown path logged nothing, so
  journald showed only collateral. Every teardown now logs its trigger label.
- **Standing defenses:** 8-conn bounded Agent, 5 s destroy cooldown,
  10 s failure-cluster gate, transport timeout 2750 ms < 3 s caller deadline,
  routes 503 `DB_UNAVAILABLE` (never 500), `radon-nextjs-db-watchdog.timer`
  (K=3 wedge cycles, 10 min cooldown).
- **Fix commits:** `fad048a7`, `c105cbef`, `e640b532`, `4fcd835b`, `6593dc30`,
  `a1fd22da`. Regression suites: `web/tests/db-destroy-storm.test.ts`,
  `db-pool-bounded.test.ts`, `db-timeout-self-heal.test.ts`,
  `db-stall-diagnostics.test.ts`, `routes-db-unavailable-503.test.ts`.
- **Code:** `web/lib/db.ts`, `web/lib/dbExecute.ts`, `web/lib/dbKeepAlive.ts`,
  `web/instrumentation.ts`, `cloud/scripts/nextjs_db_watchdog.py`.
  Watchdog units load `EnvironmentFile=/etc/radon/env`.

---

## host-local-disk-persistence

**Data written to host-local disk instead of Turso — silently lost after deploys
or invisible cross-host.** P2 class; no error surface, just wrong/empty data.

- **Mechanism:** a producer persisted only to `data/*.json` or host-local SQLite
  on whichever host ran it, and the Next.js route read that same host-local file.
  Correct only while producer host == web host. The VPS checkout is rewritten by
  every deploy, so host-local files are ephemeral. Inverted variant
  (`359f8120`): a host-local file source that derives DELETE authority from local
  presence pruned 177 shared knowledge docs on its first VPS run.
- **Detection:** a scanner page shows zero candidates or a stale universe right
  after a successful scan, HTTP 200, no banner; Turso snapshot table frozen while
  the producer's service_health row is `ok`; a `None` entry in
  `scripts/db/scan_mirror.py:SNAPSHOT_UPSERTS` (heartbeat-only = no mirror);
  shared-table row count drops right after a new host's first timer run.
- **Remediation:** add a migration + writer upsert (`scripts/db/writer.py`), wire
  into `scan_mirror`, flip the GET route to Turso-first via
  `web/lib/dbFirstRead.ts`, then verify the row lands in LIVE Turso — green tests
  are not verification (`feedback_verify_against_turso_not_json_fallback`).
  Never give a file-backed source prune authority over a shared store.
- **Fix commits:** `487f2870` (theta), `b0b0f5e2` (strength), `5cbe564d`
  (generic `scan_snapshots`, migration 0026), `359f8120` (prune authority).
- **Codified:** CLAUDE.md §Data Persistence.

---

## cancelled-deploy-corrupt-next-build

**Cancelled in-flight deploy corrupts the Next.js build — all pages 500.**
Incident: 2026-07-08, P1.

- **Mechanism:** workflow-level `cancel-in-progress: true` let a rapid second
  push cancel the in-flight run INCLUDING the SSH deploy job, after production
  units were stopped and while release artifacts (`web/.next`, `node_modules`)
  were mid-promotion → torn build. Compounding: the successor run mistook Git
  HEAD equality for a completed release (the killed deploy had already
  fast-forwarded the checkout) and skipped the rebuild.
- **Detection:** every page 500 while `/sign-in` should be 200; journald ENOENT
  on `.next/server/...` chunks or missing BUILD_ID; `gh run list
  --workflow=ci.yml` shows a cancelled run or a seconds-long "already green"
  no-op; **the definitive tell:** VPS `git rev-parse HEAD` == target SHA but
  `/home/radon/.radon-last-green-deploy` != that SHA. The `service_health`
  `deploy` row stores the last green SHA in `last_error`.
- **Classifier (P1 vs P2):** `/sign-in` HTTP 500 is P1 regardless of CI
  observability. Marker != HEAD is P2 only when CI is a positively observed
  `completed` run and the transition journal is absent (`in_flight` false).
  `ci=None` is unknown, never settled. On the VPS `gh` is absent so CI is
  always None; the journal covers promote-verify only, not the multi-minute
  staged build. Marker mismatch with unobservable CI is not an incident.
- **Remediation:** re-run the deploy (empty commit or re-run the job) — the
  marker-mismatch resume path forces a full build/restart/gate. Never bypass a
  control-plane mismatch with `RADON_DEPLOY_NO_GATE=1` except for a wedge class
  that kills `/health/lite` itself.
- **Standing defenses (`218da845`, `65213d97`):** workflow-level cancellation
  forbidden (standing comment in ci.yml); deploy job has its own
  `deploy-production` non-canceling lock; green marker required in addition to
  HEAD equality; staged build in a detached worktree; TERM/INT/HUP recovery trap.
- **Codified:** CLAUDE.md §Commit Hygiene — push once, wait for the deploy.

---

## tv-alerts-start-limit-healthy-drain

**`radon-tv-alerts.service` oneshot pages P1 `Result=start-limit-hit`
(`NRestarts=0`) while every drain that ran exited 0.** Peak: 2026-09-19
20:05Z, page `8750de94…`. Recurs every ~30 min until Burst is raised.

- **Mechanism:** `radon-tv-alerts.timer` fires every 5 minutes
  (`OnCalendar=*:02/5:23`). The service copied the DUR-02 brake as
  `StartLimitBurst=5` / `StartLimitIntervalSec=1800` under the comment
  that 5 starts in 1800s meant half an hour of failures. systemd
  StartLimit counts successful Type=oneshot starts. Six healthy fires
  fit in 1800s, so the 6th is refused (`elapsed > interval` is false at
  exactly 1800s, so two slots miss). The unit parks `failed` /
  `start-limit-hit` and does not auto-recover until the window elapses.
  The drain script is unused in the failure (`processed: 0` on the five
  successes). IB unused. Edge and `:8321/health/lite` stay up.
- **Detection:** journal five `[tv-alerts-drain] {"processed": 0, …}`
  lines then a 10-minute gap; `systemctl show` during the gap →
  `Result=start-limit-hit` / `NRestarts=0`; next fire 10 min later
  succeeds and the pattern repeats. Watchdog unit bucket pages P1
  because start-limit-hit never auto-recovers inside the window.
- **Discriminating check:** StartLimitBurst <= timer fires in
  StartLimitIntervalSec (here 5 <= 6). Script exit 0 on every run that
  was allowed. `Result=signal` is deploy stop-clean. `Result=exit-code`
  is a real drain failure (Pushover/Turso), a different class. If
  `/health/lite` is down too → API, stand down.
- **Remediation (code):** `StartLimitBurst=10` (ib-watchdog /
  host-metrics / skew). Do not `reset-failed` as the fix; the next
  timer already unparks when the window elapses, and the 30-min page
  loop returns until the unit file is installed. After deploy,
  `install-units` / `sync-scheduled-units` publishes the body.
- **Regression:**
  `test_systemd_services.py::TestRepeatingTimerStartLimitHeadroom`
  (`test_every_repeating_timer_has_start_limit_headroom`,
  `test_tv_alerts_five_minute_cadence_has_headroom`).
- **Code:** `cloud/services/radon-tv-alerts.service`
  (`StartLimitBurst=10`).

---

## tv-alerts-hrana-read-timeout

**`radon-tv-alerts.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) on a single hrana read timeout.** Peak: 2026-09-28
21:30Z, page `01374b995572a545deb4ce62905c643c`. Next timer (21:32)
exited 0 (`processed: 0`).

- **Mechanism:** `Type=oneshot`, no `Restart=`. At 21:27:27Z `run()`
  raised `HranaHttpError: TimeoutError: The read operation timed out`
  (`HRANA_TIMEOUT_S=4`). The error heartbeat at 21:27:31Z timed out the
  same way, so `main` returned 1. Sibling writers in that minute
  (trin, host-metrics, nextjs-db-watchdog, grok heartbeat,
  knowledge-ingest) logged the same timeout and stayed up, because
  they already treat it as non-fatal or retry. `requires_ib` is false.
  Edge and `:8321/health/lite` stayed authenticated. The 21:28 host
  snapshot shows this unit `active_state=failed` and nothing else in
  the radon set failed. Current unit is `Result=success`.
- **Detection:** journal `[tv-alerts-drain] cycle failed: TimeoutError:
  The read operation timed out` then `health write failed: TimeoutError:
  The read operation timed out`. `systemctl show` on that invocation
  is `exit-code` / `NRestarts=0` / `ExecMainStatus=1`. Exec span is
  about 8s (two hrana budgets), not `TimeoutStartSec=120`. Prior and
  next cycles log `{"processed": 0, ...}`.
- **Discriminating check:** Python Turso canary `SELECT 1` succeeds
  (64 ms at diagnosis). Canary fail → Turso platform, stand down. Do
  not restart-flap. Same-minute sibling timeout lines that say
  `non-fatal` / `heartbeat failed` / `retrying` confirm the stall is
  the shared read, not this script's SQL. `Result=start-limit-hit` is
  `tv-alerts-start-limit-healthy-drain`. `Result=signal` or exit 143
  inside a deploy window is `deploy-stop-clean-oneshot-signal`.
  `/health/lite` down → API, stand down. A statement error (not a
  read timeout) still fails the oneshot on purpose.
- **Remediation (code):** a read timeout logs
  `cycle read timeout non-fatal` and exits 0. No ok heartbeat and no
  error heartbeat, so a standing outage still goes stale inside the
  20-minute `tv-alerts-drain` window. Unprocessed rows stay
  unprocessed for the next 5-minute fire. Other exceptions still
  record error health and exit 1. Do not `reset-failed`. The unit is
  not on `RERUNNABLE_ONESHOT_UNITS`. After deploy, the next timer is
  enough. The 21:32 fire already recovered this page.
- **Regression:**
  `scripts/tests/test_tv_alerts_drain.py::test_empty_poll_read_timeout_does_not_fail_the_oneshot`,
  `test_ok_heartbeat_read_timeout_does_not_fail_the_oneshot`,
  `test_hrana_statement_error_still_fails_the_oneshot`.
- **Code:** `scripts/tv_alerts_drain.py` (`_read_timeout`, `main`).

---

## deploy-stop-clean-oneshot-signal

**`Type=oneshot` scan units page P1 `Result=signal` when deploy
`stop-clean` SIGTERMs an in-flight run.** Known class:
`feedback_deploy_stop_clean_fails_inflight_scan_oneshots`.

- **Mechanism:** `deploy.sh` stop-clean stops every `radon-*` unit,
  including long `Type=oneshot` writers (`radon-bpi` TimeoutStartSec=6900,
  weekday sweep 35-105 min). systemd records `Result=signal`,
  `NRestarts=0`. The unit recovers on its next timer fire. The
  continuous units watchdog used to page that as a P1 outage.
- **2026-08-05:** kill and `radon-deploy-root stop-clean` in the same
  second. Fix `deba568a`: downgrade `Result=signal` to P3 when the
  kill sits inside a deploy window (20 min before green-marker mtime,
  or while the transition journal exists).
- **2026-08-14 23:30Z:** three deploys stacked (`a173289` 22:51,
  `ba6ec0d` 23:03, `bf3e73c` 23:25, green 23:27). BPI killed at
  22:52:36Z by the first stop-clean. 34 min later the last green
  exceeded the 20-min single-deploy budget; between deploys the
  journal was gone and the previous green (20:25Z) sat *before* the
  kill, so the classifier paged P1 at 23:20/23:25/23:30. Edge and
  `:8321/health/lite` stayed up. Next timer (23:30) restarted the
  scan.
- **2026-08-15 01:35Z:** Friday 23:30 catch-up still running when
  deploy `68f7aac` stop-cleaned BPI at 00:34:41Z (green 00:35:59Z,
  78s later). The oneshot stayed `failed` until Sat 11:00. A
  now-to-kill 60-min cap flipped P3 to P1 at 01:35 (3619s after the
  kill) even though kill-to-marker was 78s. Edge and
  `:8321/health/lite` stayed up. Classifier now measures
  kill-before-green against the marker, not `now`.
- **2026-08-20 02:45Z:** page `b76d4a52`. a231 stop-cleaned BPI at
  00:04:23Z (green 00:05:39Z, kill-to-marker 76s → P3). Four more
  deploys stacked; 0f7d greened at 02:42:18Z and overwrote the
  marker. Kill-to-latest-marker became 158 min, so the 60-min
  kill-before-green bound flipped P3 to P1. Edge and
  `:8321/health/lite` stayed up; BPI recovered on a later timer
  (`Result=success`). Kill-before-green and in_flight now use the
  24h oneshot recovery horizon against any post-kill green.
- **2026-08-25 16:20Z:** page `a70a393e`. BPI stop-cleaned at
  12:41:04Z; green `78a9e353` at 15:14:53Z (kill-to-marker ~2.5h →
  P3). Successor deploy at 16:19 wrote a fresh transition journal;
  `in_flight` short-circuited past kill-before-green so the 60-min
  age cap re-paged the latched oneshot as P1. Edge and
  `:8321/health/lite` stayed up. Classifier now evaluates
  kill-before-green before the in_flight branch.
- **2026-09-01 23:50Z:** page `e741ed1a`. Deploy `e5285945`
  stop-cleaned BPI at 23:48:27Z mid-RUT. `bpi_scan.install_sigterm_unwind`
  caught SIGTERM and `SystemExit(143)`, so systemd recorded
  `Result=exit-code` / `ExecMainStatus=143` (not `signal`). Green
  23:49:29Z. Classifier only matched `Result=signal`, so the first
  sight paged P1. Edge and `:8321/health/lite` stayed up. Classifier
  now treats exit-code 143 as graceful-SIGTERM collateral inside a
  deploy window; other exit-codes still stay P1.
- **2026-09-22 00:05Z:** page `9964f6e0`. Deploy stop-clean SIGTERM'd BPI
  at 00:00:09Z during SPX chart fallback (NDX already upserted). The
  handler logged `received signal 15; unwinding` and raised SystemExit,
  but `ThreadPoolExecutor.shutdown(wait=True)` joined Yahoo workers that
  did not return. TimeoutStopSec=90s later systemd SIGKILL'd
  (ExecMainStatus=9, InactiveEnter 00:01:39Z) and recorded
  `Result=timeout`, which this case does not downgrade. Sibling
  long-running units restarted in that same minute. Edge stayed up.
  Next BPI timer was 11:01Z. Handler now `os._exit(143)` so the join
  cannot outlive the stop timeout. Do not widen the classifier to
  `Result=timeout`: a real start-budget kill has the same Result and
  must stay P1.
- **Discriminating check:** `InactiveEnterTimestamp` before a later
  green-marker mtime (within the 24h oneshot horizon) or within
  60 min after the last green (cancelled stack / not-yet-green);
  sibling oneshots often fail the same second; `Result=timeout` /
  non-143 `exit-code` is a different class (do not downgrade).
  `Result=exit-code` + `ExecMainStatus=143` is graceful SIGTERM
  unwind (same class as `signal`). A fresh successor journal does
  not override kill-before-green.
- **Remediation:** classifier downgrades `signal` and exit 143 only.
  A chart-fallback hang that would have been `Result=timeout` exits
  143 via `os._exit` before TimeoutStopSec. Do not restart. Non-143
  exit-code, `Result=timeout`, and start-limit-hit stay P1.
- **Regression:** `test_units.py::TestDeployCollateralSignalKill`
  (`test_stacked_deploy_signal_kill_34min_before_green_is_p3`,
  `test_signal_kill_after_last_green_during_cancelled_stack_is_p3`,
  `test_oneshot_still_failed_61min_after_stop_clean_is_p3`,
  `test_stacked_successor_green_158min_after_kill_is_p3`,
  `test_latched_kill_before_green_not_repaged_by_successor_inflight_journal`,
  `test_graceful_sigterm_exit_143_before_green_is_p3`,
  `test_graceful_sigterm_exit_143_without_deploy_evidence_stays_p1`),
  `test_bpi_truncated_sweep.py::TestSigtermDuringChartFallbackExits`
  (`test_sigterm_during_stuck_chart_fetch_exits_143`).
- **Code:** `scripts/watchdog/units.py` (`DEPLOY_COLLATERAL_WINDOW_SECS=3600`,
  `KILL_BEFORE_GREEN_FROZEN_CAP_SECS=86400`, `GRACEFUL_SIGTERM_EXIT_STATUS=143`),
  `scripts/bpi_scan.py` (`install_sigterm_unwind`).

---

## deploy-restart-window-edge-502

**Every page 502s for a few seconds during a deploy promote.**
Reported 2026-08-25 as "502 on https://app.radon.run/admin".

- **Mechanism:** `restart-managed` stops `radon-nextjs` and `radon-api` before
  the new ones listen. `reverse_proxy` defaults to zero retries, so Caddy
  turned each `dial tcp [::1]:3000: connect: connection refused` into a raw
  502 the instant the dial failed. Deploy #89 promoted at 12:31 UTC and the
  edge served 502s from 12:31:29 to 12:31:36 — `/admin` and its RSC prefetches,
  plus 64 `/api/ib/ws-ticket`, `/api/portfolio`, `/api/orders`. Nothing was
  broken: the release was green and `/admin` answered 307 → `/sign-in` again
  the moment `next start` bound the port.
- **Detection:** transient — a 502 that clears on reload. `journalctl -u caddy`
  shows `connection refused` to `:3000`/`:8321`, `/var/log/caddy/radon.log` has
  a `"status":502` burst confined to one minute, and that minute matches the
  deploy's `[gate] Next.js HTTP responding` line. `curl -sI` after the fact
  returns the normal 307.
- **Discriminating check:** compare the 502 timestamps with
  `systemctl show radon-nextjs -p ActiveEnterTimestamp` and
  `/home/radon/.radon-last-green-deploy`. Inside the restart window it is this
  case. Persisting 502s after the unit is active are a different failure
  (check `.next/BUILD_ID` and `cancelled-deploy-corrupt-next-build`).
- **Fix (`cloud/caddy/Caddyfile`):** `lb_try_duration 15s` /
  `lb_try_interval 250ms` on the `:3000` and `:8321` upstreams. The window
  outlasts the bounded 10 s Next.js SIGTERM drain
  (`web/lib/boundedShutdown.ts`) plus the restart, so requests wait out the gap
  instead of failing. Never add `fail_duration`: marking the single upstream
  down removes the retry loop and restores the instant 502. The edge health
  floor (`:8330`) deliberately keeps zero retries so probes stay fast.
- **Publishing:** the Caddyfile is NOT shipped by the CI deploy. After merge,
  on the VPS as `radon`:
  `sudo -n /usr/local/sbin/radon-deploy-root publish-caddy` (stages, validates,
  installs atomically, bounded reload, rolls back on failure). Until then the
  drift audit flags `/etc/caddy/Caddyfile`.
- **Regression:** `cloud/tests/test_caddyfile.py::TestUpstreamRestartWindow`
  (retry window ≥ drain + start on both app upstreams, none on the health
  floor) and `::TestRestartWindowMechanism`, which runs a real caddy against a
  dead port and asserts the request is served once the upstream returns
  (`RADON_CADDY_BIN=<path>` to run it; skipped when no binary is present).

---

## relay-stop-sigterm-holds-the-tier

**The edge 502s for about 90s during a deploy, then the deploy rolls back.**
Reported 2026-09-21 19:25Z as production network timeouts on `/portfolio`.

- **Mechanism:** `stop-clean` stops every app unit, then waits up to 60s for
  each to go inactive. `radon-nextjs` and `radon-api` die on SIGTERM in about
  a second. The relay's SIGINT listener cancelled market data and called
  `ib.disconnect()` before `process.exit`, so the process stayed in
  `stop-sigterm`. systemd's default `TimeoutStopSec` is 90s. Journal at
  19:25:54Z: `unable to signal init: permission denied` (SIGCONT, AppArmor,
  logged on every deploy, including the ones that stop in the same second),
  then `State 'stop-sigterm' timed out` and SIGKILL of `node` at 19:27:24Z.
  The helper aborted at 60s (`timed out waiting for radon-relay.service to
  become inactive`, exit 71) and restored `761f57c`. Next.js was down
  19:25:55Z to 19:27:26Z. The browser showed 502s on `/api/portfolio`,
  `/api/admin/health`, and `/api/risk-free-rate`, plus the Chrome
  `AbortSignal.timeout` toast. A same-day successful promote
  (19:16:24Z to 19:18:26Z) held the tier down for two minutes inside
  `activate_staged_release`; that window is not this case.
- **Detection:** `journalctl -u radon-relay` shows `stop-sigterm timed out`
  and `code=killed, status=9/KILL` about 90s after `Stopping`. Next.js
  `Stopped` is within a second of the same `Stopping` line. Deploy log:
  `timed out waiting for radon-relay.service to become inactive`.
- **Discriminating check:** other app units `Stopped` in the same second
  while the relay does not. A 502 burst that ends when `radon-nextjs`
  reaches `active` and whose length matches `TimeoutStopSec` is this case.
  A few-second burst on a relay that `Stopped` immediately is
  `deploy-restart-window-edge-502`.
- **Fix:** delete the relay SIGTERM/SIGINT listener so Node's default exit
  runs. `TimeoutStopSec=10` on `radon-relay.service` SIGKILLs a wedged loop
  before the 60s deploy wait and inside Caddy's 15s `lb_try_duration`.
- **Regression:** `scripts/lib/relayStop.test.js`,
  `cloud/tests/test_relay_container_watchdog.py::test_relay_stop_timeout_is_inside_the_deploy_wait`.

---

## app-container-sigterm-not-delivered

**A deploy rolls back on `timed out waiting for radon-<unit>.service to
become inactive` (exit 71) about 64s after "Promoting staged artifacts".**
Hung stops: 2026-09-23 19:39 (nextjs), 2026-09-24 13:20 (monitor), 16:20 (nextjs),
2026-09-25 02:58 (monitor), 03:01 and 03:06 (newsfeed).

- **Mechanism:** systemd's stop signalled only the foreground `podman run`
  client, which proxies SIGTERM into the container. In the hung stops the
  app never logged its SIGTERM handler and kept working (newsfeed ran a
  scrape cycle at 03:05:36, 5s after `Stopping`; nextjs ran CRI/VCG scans
  for 40s), until `State 'stop-sigterm' timed out` and SIGKILL at 90s, past
  the helper's 60s wait. In the fast stops of the same deploys the app
  logged SIGTERM in the same second.
- **Not the discriminator:** `unable to signal init: permission denied` and
  `forwarding signal 18` appear on every stop, fast or hung (AppArmor denies
  SIGCONT from the podman peer; the kernel audit line says `signal=cont`).
- **Detection:** `journalctl -u radon-<unit>` around `Stopping` has no app
  shutdown line (`SIGTERM received`, `[newsfeed] received SIGTERM`) and
  later shows `stop-sigterm timed out`.
- **Fix:** each app drop-in runs `ExecStop=radon-app-runtime halt %n
  <grace>` (engine `stop --time`), so delivery no longer depends on the
  client proxy. Grace + 5s fits `TimeoutStopSec` and the helper wait.
- **Regression:** `cloud/tests/test_container_stop_delivery.py`.

---

## caddy-health-floor-pages-aggregate-invalid

**Off-box observer pages P1 `aggregate_invalid` while ping and `/sign-in`
stay 200.** Peak: 2026-08-29 23:05Z, page `1b0b049c…`. GitHub probe
failed 23:03:36–23:03:56Z; deploy runner `1b2a82db` materialized 23:05Z
(the first release that ships `cloud/caddy/Caddyfile`).

- **Mechanism:** `/edge-health/ping` is Caddy-static 200. `/edge-health/status`
  reverse-proxies `:8330`. The never-502 floor rewrites healthd 5xx and
  dial-refused (healthd stopped during deploy `stop-clean`) to HTTP 200
  `{"reachable":false,"observer":"caddy"}`. `classify_probes` treated that
  opaque 200 as `aggregate_invalid`. Deploy-window suppression only matched
  `(ping|status)_http_5xx`, so the rewritten 502 paged P1. Local
  `:8330/status` was schema-v2 `up`; `/sign-in` 200. Not IB, not Turso.
- **Detection:** Turso `external_probe.detail=aggregate_invalid` with
  `http_status=200`; GitHub `external-health-probe.yml` FAILURE in the
  same minute; ping 200; serving-path units up. After healthd binds,
  the next off-box cycle writes `edge_ok`.
- **Discriminating check:** the public `/edge-health/status` body (or the
  Caddyfile literal) is `{"reachable":false,"observer":"caddy"}` while
  loopback `:8330/status` is schema-v2, OR the sample sits inside a
  deploy window with serving path up. A real schema contradiction
  (`ok` vs `overall_state`) is still `aggregate_invalid` and still P1.
  `status_http_502` is the pre-floor form of the same restart
  (`deploy-restart-window-edge-502` / page `d98c3364`).
- **Remediation (code):** classify the Caddy observer body as
  `status_unreachable:caddy`. Suppress that reason inside the deploy
  window when the local serving path is up, same arm as 5xx. Real
  healthd-down outside a deploy still pages. Do not local-clear
  perimeter unreachability.
- **2026-11-01 03:36Z follow-on:** page `f888f629a07b14aeae3fbc2087c5f814`.
  Deploy via SSH for `bd81dd9ebb` ran 03:34:23Z-03:38:07Z. The 03:35
  off-box probe recorded `status_unreachable:caddy` and exited 2. The
  deadman paged at 03:36:46Z. The next probe (03:40Z) succeeded.
  stop-clean stops `radon-health`, so the serving-path read of `:8330`
  cannot succeed during the floor it exists to cover, and the old gate
  paged that stop. A fresh transition journal plus an unread local
  aggregate now suppresses only `status_unreachable:caddy`. A raw 502
  with healthd unread still pages. Outside the journal, healthd-down
  still pages.
- **2026-11-03 23:30Z follow-on:** page `e531039d6de89f132404215a5b4586d7`.
  Deploy via SSH for `02122a81ec` ran 23:28:12Z-23:32:37Z
  (https://github.com/joemccann/radon/actions/runs/41738841697). The 23:28 off-box probe recorded
  `status_unreachable:caddy` and exited 2 (https://github.com/joemccann/radon/actions/runs/41739482360). The
  deadman paged at 23:30:23Z. The next probe (23:34Z, https://github.com/joemccann/radon/actions/runs/41740162060)
  succeeded. restart-managed brings healthd back before the serving path
  is up, so the watchdog read a readable `overall_state=down` aggregate
  while the latest off-box row was still the floor. The unread-aggregate
  gate did not match, and the page fired. The same hole paged at 21:00Z
  (page `265877bef7b69a66940bb1f6d8073683`) during deploy run
  https://github.com/joemccann/radon/actions/runs/41715871037. A fresh transition journal now suppresses only
  `status_unreachable:caddy` for that restart window, including a
  readable aggregate that is not yet serving-path-ok. A raw 502 still
  pages. A stranded journal still does not suppress. Outside the
  journal, a readable down aggregate still pages.
- **2026-11-14 20:40Z follow-on:** page `1f7d0c4e3b198cdecc4ed6e4743f93d9`.
  Deploy via SSH for `a5cdd5f1c6` failed 20:34:06Z-20:37:07Z
  (https://github.com/joemccann/radon/actions/runs/43637794090). stop-clean
  dropped `radon-health` at 20:36:34Z and recover brought it back at
  20:37:00Z. The 20:36 off-box probe recorded `status_unreachable:caddy`
  and exited 2 (https://github.com/joemccann/radon/actions/runs/43638399676).
  commit-transition then removed the journal and left the previous green
  marker (19:18:31Z, `1a4d5bd84c`) in place. The deadman at 20:40:02Z saw
  the floor outside both artifacts and paged. The next probe (20:41:50Z,
  https://github.com/joemccann/radon/actions/runs/43638836857) was
  `edge_ok`. A Caddy floor whose sample overlaps both the deploy-root
  lock and `radon-health` ActiveEnterTimestamp is that failed restart
  when the serving path is already up. A raw 502 still pages. A lock
  touch without a healthd restart still pages. A healthd restart without
  a deploy-root action still pages. Serving-path down still pages.
- **Regression:**
  `test_health_probe.py::TestClassifyProbes::test_caddy_never_502_floor_is_status_unreachable_not_aggregate_invalid`,
  `test_external_probe_deadman.py::test_deploy_window_caddy_status_unreachable_is_suppressed`,
  `test_deploy_stop_clean_caddy_floor_with_healthd_down_is_suppressed`,
  `test_caddy_floor_with_healthd_down_outside_deploy_still_pages`,
  `test_caddy_floor_with_readable_down_aggregate_during_fresh_journal_is_suppressed`,
  `test_caddy_floor_with_readable_down_aggregate_outside_journal_still_pages`,
  `test_caddy_floor_with_readable_down_aggregate_and_stranded_journal_still_pages`,
  `test_raw_502_with_healthd_down_during_deploy_still_pages`,
  `test_caddy_status_unreachable_outside_deploy_window_pages`,
  `test_parse_systemctl_timestamp_accepts_healthd_active_enter`,
  `test_failed_deploy_cleared_journal_caddy_floor_is_suppressed`,
  `test_caddy_floor_without_deploy_root_lock_still_pages`,
  `test_caddy_floor_healthd_restart_far_from_deploy_lock_still_pages`,
  `test_raw_502_after_failed_deploy_restart_still_pages`,
  `test_caddy_floor_failed_deploy_with_serving_path_down_still_pages`,
  `test_aggregate_invalid_inside_deploy_window_still_pages`.
- **Code:** `scripts/health_probe/probe.py` (`classify_probes`),
  `scripts/watchdog/external_probe.py` (`_caddy_floor_during_fresh_transition`,
  `_failed_deploy_restart_explains_caddy_floor`),
  `cloud/caddy/Caddyfile` (`handle_response` / `handle_errors`).

---

## assistant-turn-edge-504

**A chat turn dies with `Assistant service returned an error.` and DevTools
shows `POST /api/assistant -> 504` after tens of seconds.** Reported
2026-08-29 after the operator pasted a chart and asked how it related to
their TLT position.

- **Mechanism:** `/api/assistant` rode the catch-all `handle` in
  `cloud/caddy/Caddyfile`, whose R-219 guard abandons a request after
  `response_header_timeout 30s`. The route is NON-STREAMING: it runs the whole
  multi-round `runAssistantLoop` and writes its JSON only at the end, so a turn
  emits no response header at all until it has finished, and it declares
  `maxDuration = 300`. Any turn slower than 30 s therefore reached the operator
  as a 504 while radon-nextjs was still working on it. The edge's 504 body is
  not JSON, so `payload.error` in `requestAssistantTurn` was null and the chat
  fell through to the generic string.
- **Detection:** the browser gets a 504 on `POST /api/assistant`, but
  `journalctl -u radon-nextjs | grep '\[assistant\] done'` shows the SAME turn
  with `outcome=answered` and `ms=` above 30000. The answer existed; nobody
  received it. `/var/log/caddy/radon.log` (root-readable only) carries the
  matching `"status":504` with a ~30 s `duration`.
- **Discriminating check:** an `outcome=error` journal line means the loop
  itself failed and this is NOT the case (read the error). An `outcome=answered`
  line whose `ms` exceeds the path's `response_header_timeout`, or no journal
  line at all with the request still counted at the edge, is this case.
- **Fix (`cloud/caddy/Caddyfile`):** a dedicated `handle /api/assistant*` with
  `response_header_timeout 180s` and no `lb_try_duration` (POST-only path with
  no idempotency key: a retry would replay a billed vision turn). Do NOT raise
  the guard globally; R-219 needs the catch-all short so a wedged upstream
  still becomes an observable 5xx.
- **Durable fix (shipped after the bump):** the route STREAMS. It answers
  `text/event-stream` and writes `event: start` before `runAssistantLoop` is
  awaited, then a `heartbeat` every 10 s, a `tool` frame per completed tool
  call, and a terminal `done` (or `error`) frame. The response header therefore
  exists within milliseconds of the request no matter how long the turn takes,
  so no header guard anywhere can abandon a running turn.
  `flush_interval -1` on the assistant handle states that every frame is
  forwarded as written. Two consequences worth knowing at 3am:
  - Once the header is flushed there is no status left to set. A mid-turn
    failure is an `error` FRAME on a **200**, not a 502. Every rejection that
    still carries a status (`requireRouteAccess`, `enforceDemoAiQuota`, the
    empty-turn guard) runs BEFORE the stream opens.
  - A stream that ends with no `done` frame is a failure. The client renders
    "The connection dropped and the turn did not finish." — never an empty
    assistant bubble.
- **Publishing:** as with every edge change, the Caddyfile is NOT shipped by
  the CI deploy. After merge, on the VPS as `radon`:
  `sudo -n /usr/local/sbin/radon-deploy-root publish-caddy`.
- **Regression:** `cloud/tests/test_caddy_edge_timeouts.py::TestTheAssistantTurnOutlivesTheGenericGuard`
  (the assistant handle exists, outlasts the longest observed answered turn,
  stays inside the route's own `maxDuration`, never retries, and the generic
  30 s guard is untouched), `::TestTheAssistantHandleStatesItStreams` and
  `::TestTheAssistantStreamMechanism` (a real caddy carries a streaming turn's
  first byte through in well under the guard, with the site's `encode` in
  front of it), `web/tests/assistant-stream-route.test.ts` (start flushed
  before the loop resolves; heartbeats; error-as-frame; pre-stream statuses
  intact), `web/tests/assistant-stream-client.test.ts` (a truncated stream is
  an error, never an empty bubble) and `web/tests/assistant-timeout-copy.test.ts`
  (a 504 or 408 names the timeout instead of the generic error).

---

## orders-modify-edge-504

**Symptom:** the orders screen says the modify status is unknown, or the browser records a non-JSON 502 or 504 on `POST /api/orders/modify`.
**Prerequisites:** read-only access to the open-order book. Caddy's access log is root-readable at `/var/log/caddy/radon.log`. Do not send another modify in order to diagnose this.
**Blast radius:** a combo modify cancels the working order and then places a replacement. The broker may already have accepted that replacement when the browser gave up. Sending it again cancels the new working order and places another one.
**Diagnosis:** an empty non-JSON 502 or 504 does not prove the broker rejected the change. `handle /api/orders/modify` in [`cloud/caddy/Caddyfile`](../cloud/caddy/Caddyfile) is its own edge handle and is declared ahead of the catch-all, so the catch-all header timeout is not the bound for this path. The route writes no response header until the replace and the fresh orders sync both return. The seconds are pinned by `TestModifyRouteOutlivesTheCatchAll` in [`cloud/tests/test_caddy_edge_timeouts.py`](../cloud/tests/test_caddy_edge_timeouts.py), not by this page.
**Stop:** do not send the modify again until the open-order book has been checked. The screen copy is `Check the order before sending it again.`
**Verification:** the open book shows the intended working order, and no second modify request was sent while the status was unknown.
**Rollback:** putting this path back on the catch-all alone returns the empty 504 while the broker is still working. Leave the dedicated handle in place.
**Escalation:** when the book and the broker disagree, escalate with the request time and the open-order rows. Do not attach account identifiers.

---

## trin-health-heartbeat-turso-timeout

**`radon-trin.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after a successful no-new-rows cycle when the Turso health upsert times out.**
Page `3b8b2267`, 2026-09-07 16:30Z.

- **Mechanism:** 5-minute RTH oneshot samples TRIN-NYSE. On a cycle that
  adds no new samples and no new daily rows it still heartbeats `ok`
  (feedback_service_health_heartbeat) and refreshes the JSON fallback.
  `persist_result` called `writer.record_service_health` bare. A transient
  Hrana `TimeoutError` on that upsert aborted the process after the sample
  work finished, so systemd recorded `Result=exit-code` / `ExecMainStatus=1`.
  Sibling fetchers (`fetch_ivrank`, `fetch_vol_cone`, `service_cycle._record`)
  already treat the heartbeat as best-effort.
- **Detection:** journal
  `db.hrana_http.HranaHttpError: TimeoutError: The read operation timed out`
  at `fetch_trin.persist_result` → `writer.record_service_health`; prior
  5-minute cycles OK; only `radon-trin.service` failed; `:8321/health/lite`
  authenticated; Python Turso canary succeeds in the same minute.
- **Discriminating check:** traceback is the health upsert after a
  no-new-rows (or post-snapshot) path, not a row/sample write. Canary
  `hrana_execute('select 1')` succeeds ⇒ not a Turso platform outage
  (stand down only when the canary also fails). `Result=signal` /
  exit-code 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`.
- **Remediation (code):** wrap the heartbeat in try/except
  (`_record_health`); log `[trin] service_health heartbeat failed` and still write
  `data/trin.json`. Do not restart for the blip; the next timer recovers
  the latched unit once the fixed binary is live.
- **Regression:**
  `test_trin_persist_no_rows.py::TestNoNewRowsIsNotAFreshScan::test_turso_timeout_on_ok_heartbeat_does_not_fail_the_oneshot`.
- **Code:** `scripts/fetch_trin.py` (`_record_health`).

---

## signals-refresh-curl-timeout-pages-p1

**`radon-signals-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) on the hourly ET timer.** Recurs every RTH hour while
the unit stays failed.

- **Mechanism:** `run_signals_refresh.sh` POSTs `/theta-harvester/scan`
  then `/strength-confirmation/scan`. FastAPI `run_script` budgets are
  420s / 480s. BUG-013 set curl `-m 200` and treated any non-connect
  failure (curl 28, HTTP 502) as `return 1` with no fallback. Curl abort
  disconnects the request; Starlette cancels it; `run_script` SIGKILLs
  the scanner. The wrapper then starts the second scan. `Type=oneshot`
  has no `Restart=`, so `NRestarts=0` and `ActiveState=failed` until
  the next timer. Unit watchdog pages P1. Next hourly fire repeats.
- **Detection:** journal `FastAPI outcome indeterminate (curl=28, http=000)`
  then `Signals refresh finished with N failed scan(s)`;
  `systemctl show radon-signals-refresh.service -p Result,NRestarts`
  → `exit-code` / `0`. Edge and `:8321/health/lite` stay up.
- **Discriminating check:** curl 28 with http 000 on the first attempt,
  with no completed HTTP response before it (this case). A completed
  `curl=0 http=502` at the FastAPI child budget, then curl 28 on the
  retry, is `signals-refresh-script-timeout-retry`. Instant
  HTTP 502 with `Subprocess capacity exhausted` is
  `signals-refresh-capacity-502` (retry, `6093c087`). HTTP 502 with a
  scanner traceback is a real scan failure, still P1. `Result=signal`
  is deploy stop-clean. 09:00 ET skip (`Market closed`) is exit 0.
- **Remediation (code):** the 1050s unit exports `RADON_SIGNALS_SCAN_TIMEOUT=490`
  (curl `-m` >= max FastAPI child). Wrapper default stays 200 so an
  un-upgraded `TimeoutStartSec=450` host does not SIGTERM a live scan.
  After one `bootstrap-control-plane.sh` publishes the
  `sync-scheduled-units` verb, the next green CI deploy (or a same-SHA
  re-run) installs the unit. Then
  `systemctl reset-failed radon-signals-refresh.service`.
  Do not restart-flap; next timer after the sync.
- **Regression:**
  `test_run_signals_refresh_wrapper.py::test_wrapper_curl_deadline_covers_fastapi_scan_children`,
  `test_systemd_services.py::TestSignalsRefresh::test_oneshot_with_timeout`.
- **Code:** `scripts/run_signals_refresh.sh`
  (`RADON_SIGNALS_SCAN_TIMEOUT`, default 200),
  `cloud/services/radon-signals-refresh.service` (`TimeoutStartSec=1050`,
  `Environment=RADON_SIGNALS_SCAN_TIMEOUT=490`).

---

## signals-refresh-script-timeout-retry

**`radon-signals-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a FastAPI script-timeout 502 is retried inside the
leftover scan wall.** Peak: 2026-10-28 18:15Z, page
`65b3441ed2bb1ad22398bc0479cc3e76`. The 19:05Z timer exited 0.

- **Mechanism:** the unit exports `RADON_SIGNALS_SCAN_TIMEOUT=490`, and
  that value is the whole scan's wall, not a fresh curl budget per
  attempt. Theta's `run_script` timeout is 420s. A child that hits that
  deadline returns HTTP 502 with detail `Script timed out after 420s`
  (`curl=0`). The wrapper treated every 502 as a capacity shed and
  retried. 420s plus the 8s retry sleep leaves about 62s. The retry
  POST is accepted and still running when curl `-m` expires (`curl=28`,
  `http=000`, 0 bytes). Starlette cancels that second scan. The wrapper
  logs `outcome indeterminate` and exits 1. Strength in the same fire
  still runs. `Type=oneshot` has no `Restart=`, so the unit stays
  `failed` until the next timer. The 3-hour `theta-harvester` freshness
  window does not page a single missed hour.
- **Detection:** journal `FastAPI transient (curl=0 http=502)` one child
  budget after the POST (theta: 420s, strength: 480s), then
  `curl: (28) Operation timed out after N milliseconds with 0 bytes
  received` where N is the leftover wall, then
  `outcome indeterminate (curl=28, http=000)`, then
  `Signals refresh finished with 1 failed scan(s)`. The other scan in
  the same fire can still log `complete (OK)`. `:8321/health/lite`
  stays authenticated.
- **Discriminating check:** the first response is `curl=0` and `http=502`
  at the child budget, and the retry is `curl=28` / `http=000`. An
  instant 502 whose body is `Subprocess capacity exhausted` is
  `signals-refresh-capacity-502`. Curl 28 on the first attempt, with no
  completed HTTP response, is `signals-refresh-curl-timeout-pages-p1`.
  A 502 whose body is a scanner traceback is still a real failure and
  must exit 1. `Result=signal` is deploy stop-clean. If `/health/lite`
  is down, or the database dependency is not `up`, stand down.
- **Remediation (code):** a 502/503 body containing `script timed out`
  is not retried and does not launch the direct scanner. The wrapper
  exits 0 after logging `script budget exhausted` so the sibling scan
  still runs and the next hourly timer retries. Instant non-timeout
  502/503 retries are unchanged. Do not `reset-failed`. The 19:05Z fire
  already recovered this page. After deploy, the next timer is enough.
- **Regression:**
  `scripts/tests/test_run_signals_refresh_wrapper.py::test_script_timeout_502_does_not_retry_into_a_curl_28`.
- **Code:** `scripts/run_signals_refresh.sh` (`_is_script_timeout`,
  `SCRIPT_BUDGET_EXIT`).

---

## cta-sync-fetch-timeout-expired

**`radon-cta-sync.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when hung Playwright raises `TimeoutExpired`.** Peak:
2026-09-17 20:18Z, page `1e8d20a132ac2b56c844757d031309ef`. Next timer
21:32 UTC.

- **Mechanism:** `cta_sync_service.run_cta_sync` isolates
  `fetch_menthorq_cta.py` in a subprocess (Playwright event-loop
  isolation). `subprocess.run(..., timeout=300)` raised
  `TimeoutExpired` uncaught. The retry loop never saw it (`timeout` is
  retryable). `write_final_status` never ran, so
  `cta-sync-latest.json` stayed `state=syncing` with
  `last_attempt_finished_at=null`. `Type=oneshot` has no `Restart=`.
  Unit `TimeoutStartSec=1800` was raised in CTA-02 because a cold
  Playwright session takes 8-12 min; the Python timeout stayed 300s.
  IB unused (`requires_ib: False`). Edge and `:8321/health/lite` stayed
  up.
- **Detection:** journal `subprocess.TimeoutExpired: Command '[...
  fetch_menthorq_cta.py ...]' timed out after 300 seconds` then `CTA
  sync runtime failed (exit 1)`; ExecMainStart to InactiveEnter is
  exactly 300s; `systemctl show` → `exit-code` / `0`. Health row
  `cta-sync` may still be `ok` from the prior skip/success.
- **Discriminating check:** `TimeoutExpired` / `timed out after Ns` at
  `cta_sync_service.run_cta_sync` with N matching the fetch timeout
  (not `TimeoutStartSec`). `vision_cascade_exhausted` is ops_only
  (whole cascade missed). `Result=signal` is deploy stop-clean. If
  `/health/lite` is down too → API, stand down.
- **Remediation (code):** `FETCH_TIMEOUT_S=720` (12 min cold session).
  Catch `TimeoutExpired`, classify as `timeout`, retry once after 120s
  (envelope 1560s < 1800s). Persistent hang writes `degraded` and exits
  1. Do not restart-flap; next timer (21:30 UTC) or one
  `radon unit restart radon-cta-sync.service` after the fix deploys.
  Unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `test_cta_sync_service.py::TestFetchTimeoutEnvelope`
  (`test_timeout_expired_retries_then_succeeds`,
  `test_persistent_timeout_expired_writes_degraded_not_traceback`,
  `test_service_timeout_covers_retry_envelope`),
  `test_cta_sync_health.py::test_classify_subprocess_timeout_expired`.
- **Code:** `scripts/cta_sync_service.py` (`FETCH_TIMEOUT_S`,
  `TimeoutExpired` handler), `scripts/utils/cta_sync_health.py`
  (`TIMEOUT_RETRY_BACKOFFS_SECONDS`).

---

## cta-sync-missing-table-key-pages-p1

**`radon-cta-sync.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a completed fetch omits a required table key.**
Peak: 2026-11-10 21:35Z, page `dad9b416b06e15f4889bb3ce4d573d7c`. Next
timer 2026-11-11 18:17Z.

- **Mechanism:** `fetch_menthorq_cta.py` logged `No img src found for
  card slug: cta_index`, fell back from S3 to screenshots, cached
  `cta_2026-11-10.json`, and printed `Completed in 56.8s` (child exit
  0). `validate_cta_payload` accepts an empty required table and rejects
  a missing key. The child omitted `index`. The parent classified the
  S3 warning as `unexpected_failure` (not retryable), wrote no Turso
  `cta-sync` heartbeat, and exited 1. Wall clock was 58s
  (21:34:05Z to 21:35:03Z), not `FETCH_TIMEOUT_S`. `menthorq-cta` still
  heartbeated `ok` at 21:35:03Z because the child records extraction
  health before the parent validates. The cache then makes a same-day
  rerun skip and dual-write the missing-key payload. IB unused
  (`requires_ib: False`). `:8321/health/lite` stayed up.
- **Detection:** journal has the S3 miss, `falling back to card
  screenshots`, `Cached:`, `Completed in`, then `CTA sync runtime
  failed (exit 1)`. ExecMainStart to InactiveEnter is about one minute,
  not 720s. `systemctl show` is `exit-code` / `NRestarts=0`. Health row
  `cta-sync` can still be `ok` from the prior skip. `menthorq-cta` can
  be `ok` from the same fire.
- **Discriminating check:** child stderr contains `Completed in` and
  the parent exits 1, with no `TimeoutExpired` and no
  `vision_cascade_exhausted`. `Result=signal` is deploy stop-clean. If
  `/health/lite` is down too, stand down (API). A whole-cascade miss
  is `vision_cascade_exhausted` (ops_only). A 300s or 720s hang is
  `cta-sync-fetch-timeout-expired`.
- **Remediation (code):** fill omitted required keys with `[]` before
  validation and before cache. An all-empty extraction still exits 1.
  A readable cache that only lacked those keys is normalized and
  rewritten on the skip path so a post-deploy restart does not publish
  the raw shape. Do not restart-flap on the old code. After this fix
  deploys, one `radon unit restart radon-cta-sync.service` clears the
  failed oneshot and normalizes the 2026-11-10 cache. The unit is not
  on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `test_cta_sync_service.py::TestCompletedFetchMissingTableKey`
  (`test_completed_fetch_missing_index_key_does_not_exit_1`,
  `test_cached_missing_index_is_normalized_before_dual_write`,
  `test_completed_fetch_with_no_rows_still_exits_1`).
- **Code:** `scripts/utils/cta_sync_health.py`
  (`fill_missing_cta_tables`), `scripts/cta_sync_service.py` (accept
  and skip paths), `scripts/fetch_menthorq_cta.py` (fill before cache).

---

## divyield-yahoo-sweep-timeout

**`radon-divyield.service` oneshot pages P1 `Result=timeout` (`NRestarts=0`)
on the daily 22:40 UTC timer.** Peak: 2026-08-23 23:57Z, page `c52496dd…`.

- **Mechanism:** `fetch_divyield.py` sweeps ~503 S&P 500 Yahoo v8 charts
  with `ThreadPoolExecutor.map` (6 workers, 30s/request). The spec's
  healthy-path measurement was 15.7s, so `TimeoutStartSec=900` looked
  like slack. A slow Yahoo night (~20s/chart) needs ~28 min
  (`503/6*20`). `map()` waited out the tarpit; systemd SIGTERM'd at
  900s (`ExecMainStatus=15`). Nothing persisted. `Type=oneshot` has no
  `Restart=`, so `NRestarts=0` and `ActiveState=failed` until the next
  calendar fire (~22h). Unit watchdog pages P1. IB unused; weekend
  gateway-down is coincidental.
- **Detection:** journal `[div-yield] constituents: 503 tickers via
  github-datasets` then silence until systemd timeout;
  `systemctl show radon-divyield.service -p Result,NRestarts` →
  `timeout` / `0`; ExecMainStart to InactiveEnter is exactly
  `TimeoutStartSec`. Edge and `:8321/health/lite` stay up.
  `service_health.div-yield` may still be `ok` from an earlier
  same-day catch-up.
- **Discriminating check:** `Result=timeout` with a constituents log
  and no `quote sweep 100/503` (or a late one) in the same run. Yahoo
  chart latency on the host in the tens of seconds. `Result=signal` is
  deploy stop-clean (do not raise the budget). Zero constituents is a
  different class. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** wall-clock `SWEEP_BUDGET_S=1800` with
  `wait(..., FIRST_COMPLETED)` so the process exits before systemd
  kills it; unfinished tickers count as `quote_errors` (the 80%
  degenerate guard still refuses a thin sweep). `TimeoutStartSec=2100`
  covers the budget plus one in-flight `FETCH_TIMEOUT_S`. Do not
  restart-flap on the hung code; after the fix deploys, one
  `radon unit restart radon-divyield.service`. Polkit cannot gain a new
  rerun grant in the same release (control-plane preflight).
- **Regression:**
  `test_divyield.py::TestSweepBudget::test_tarpitted_yahoo_stops_inside_the_wall_clock_budget`,
  `test_systemd_services.py::TestDivyieldScanBudget`,
  `test_page_responder.py::test_timeout_reruns_when_a_fix_deployed_after_the_failure`.
- **Code:** `scripts/fetch_divyield.py` (`SWEEP_BUDGET_S`, `sweep_yields`),
  `cloud/services/radon-divyield.service` (`TimeoutStartSec=2100`).

---

## equibles-ats-sweep-timeout

**`radon-equibles-ats.service` oneshot pages P1 `Result=timeout`
(`NRestarts=0`) on the weekly Tue 09:15 UTC fire.** Peak: 2026-09-01
09:35Z, page `239247ed…`.

- **Mechanism:** `fetch_equibles_ats_venue_share.py` walks the Turso
  watchlist sequentially (off-exchange + short-volume + prices pages per
  ticker). Equibles HTTPS tarpitted the shared `requests.Session`: idle-read
  `timeout=30` never fired (slow-drip TLS), CPU stayed under 1s, and
  systemd SIGTERM'd at `TimeoutStartSec=900` (09:16:04Z start →
  InactiveEnter 09:31:04Z, `ExecMainStatus=15`). `Type=oneshot` has no
  `Restart=`, so `NRestarts=0`. No `service_health` row was written (kill
  sat inside the fetch loop). Unit watchdog pages P1; `Result=timeout` is
  **not** on the exit-code latch, so the same InactiveEnter re-pages every
  cycle until reset or the next Tuesday. Sibling
  `radon-equibles-short-crowding` hung the same way on `:443` during triage.
  IB unused; `/health/lite` stayed up.
- **Detection:** `systemctl show radon-equibles-ats.service -p
  Result,NRestarts,ExecMainStartTimestamp,InactiveEnterTimestamp` →
  `timeout` / `0` / span exactly `TimeoutStartSec`; process `wchan` in
  `do_poll` on Equibles `:443`; edge and `:8321/health/lite` up.
  `service_health.equibles-ats-venue-share` may still be `ok` from an
  earlier week.
- **Discriminating check:** `Result=timeout` with ExecMainStart→Inactive
  equal to `TimeoutStartSec` and low CPU. `Result=signal` is deploy
  stop-clean (do not raise the budget). Auth/quota abort is
  `Result=exit-code` with a health `error` row. If `/health/lite` is down
  too → API, stand down.
- **Remediation (code):** wall-clock `SWEEP_BUDGET_S=780` with per-ticker
  `TICKER_FETCH_BUDGET_S=90` via daemon `thread.join(timeout=)` so a
  tarpitted request is abandoned. The hung Session is replaced and the
  walk continues; one tarpit must not mark the rest of the watchlist
  `budget` and zero the week. Empty-cycle `last_error.message` includes
  the `codes` so a timeout is not read as a missing series.
  `TimeoutStartSec` stays 900. Do not restart-flap the hung run; after the
  fix deploys, one `radon unit restart radon-equibles-ats.service` (next
  timer is 7d out). Unattended, that is `reset-failed` + start (unit is on
  `RERUNNABLE_ONESHOT_UNITS`); polkit grants those two verbs and never
  `restart`.
- **Follow-on (2026-09-01 11:36Z, still showing 2026-09-07):** the
  post-timeout rerun heartbeated `no ticker produced a series /
  requested=33 / failed=33` with no `codes`. Duration matched
  `TICKER_FETCH_BUDGET_S` (scan_time 11:35:09Z, updated 11:36:39Z).
  Equibles recovered (siblings `ok` 2026-09-05..07; live
  `/off-exchange-volume` AAPL 0.94s) but the Tuesday timer is the only
  retry once the oneshot exits 0. Health row is that single cycle, not a
  daily re-fail.
- **Follow-on (2026-09-22 09:31Z, page `a3d843f9…`):** the sweep budget
  worked (`wall-clock budget spent (849/2487)` at 09:29:37Z, T+780 from
  09:16:37Z) and then sync libsql persist was still running at
  InactiveEnter 09:31:37Z. `Result=timeout`, `NRestarts=0`,
  `ExecMainStatus=15`, CPU ~20s. `/health/lite` stayed up. JSON cache
  mtime stayed 2026-09-15 (write never reached). Do not wrap `get_db()`
  in a thread join: it holds the GIL. Persist is hrana, chunked, and
  stops at `PERSIST_BUDGET_S=100`. `TimeoutStartSec` stays 900.
- **Regression:**
  `test_equibles_ats_venue_share.py::TestSweepBudget`
  (`test_tarpitted_equibles_stops_inside_the_wall_clock_budget`,
  `test_tickers_finished_before_the_deadline_are_kept`,
  `test_timeout_on_one_ticker_does_not_budget_skip_the_rest`,
  `test_sweep_budget_fits_inside_unit_start_timeout`),
  `test_equibles_ats_venue_share.py::TestPersistBudget`,
  `test_systemd_services.py::TestEquiblesAtsScanBudget`.
- **Code:** `scripts/fetch_equibles_ats_venue_share.py` (`SWEEP_BUDGET_S`,
  `TICKER_FETCH_BUDGET_S`, `PERSIST_BUDGET_S`, `_fetch_ticker_bounded`,
  `_replace_wedged_client`, `_write_db_cache`),
  `cloud/services/radon-equibles-ats.service` (`TimeoutStartSec=900`).

---

## equibles-filings-sweep-timeout

**`radon-equibles-filings.service` oneshot pages P1 `Result=timeout`
(`NRestarts=0`) on the daily 10:00 UTC fire.** Peak: 2026-09-01
10:20Z, page `ba499c69…`.

- **Mechanism:** `fetch_equibles_filing_forensics.py` walks the going-concern
  screener then the Turso watchlist sequentially (4 filing endpoints per
  ticker). Equibles HTTPS tarpitted the shared `requests.Session`: idle-read
  `timeout=30` never fired (slow-drip TLS), and systemd SIGTERM'd at
  `TimeoutStartSec=900` (10:03:53Z start → InactiveEnter 10:18:54Z,
  `ExecMainStatus=15`). `Type=oneshot` has no `Restart=`, so `NRestarts=0`.
  No `FILING FORENSICS` summary and no `service_health` row (kill sat inside
  the fetch loop). Unit watchdog pages P1; `Result=timeout` is **not** on
  the exit-code latch, so the same InactiveEnter re-pages every cycle until
  reset or the next 10:00 UTC fire. Sibling `radon-equibles-ats` hung the
  same way 09:16–09:31Z. IB unused; `/health/lite` stayed up.
- **Detection:** `systemctl show radon-equibles-filings.service -p
  Result,NRestarts,ExecMainStartTimestamp,InactiveEnterTimestamp` →
  `timeout` / `0` / span exactly `TimeoutStartSec`; edge and
  `:8321/health/lite` up. `service_health.equibles-filing-forensics` may
  still be `ok` from an earlier day.
- **Discriminating check:** `Result=timeout` with ExecMainStart→Inactive
  equal to `TimeoutStartSec` and no today's `FILING FORENSICS` summary.
  `Result=signal` is deploy stop-clean (do not raise the budget). Auth/quota
  abort is `Result=exit-code` with a health `error` row. If `/health/lite`
  is down too → API, stand down.
- **Remediation (code):** wall-clock `SWEEP_BUDGET_S=780` with per-call
  `TICKER_FETCH_BUDGET_S=90` via daemon `thread.join(timeout=)` so a
  tarpitted request is abandoned and the process exits, heartbeats `error`,
  and leaves unfinished tickers for the next daily fire.
  `TimeoutStartSec` stays 900. Do not restart-flap the hung run; after the
  fix deploys, one `radon unit restart radon-equibles-filings.service`
  (next timer is 24h out). Unattended, that is `reset-failed` + start (unit
  is on `RERUNNABLE_ONESHOT_UNITS`); polkit grants those two verbs and
  never `restart`.
- **Regression:**
  `test_equibles_filing_forensics.py::TestSweepBudget`
  (`test_tarpitted_equibles_stops_inside_the_wall_clock_budget`,
  `test_tarpitted_going_concern_stops_inside_the_wall_clock_budget`,
  `test_tickers_finished_before_the_deadline_are_kept`,
  `test_sweep_budget_fits_inside_unit_start_timeout`),
  `test_systemd_services.py::TestEquiblesFilingsScanBudget`.
- **Code:** `scripts/fetch_equibles_filing_forensics.py` (`SWEEP_BUDGET_S`,
  `TICKER_FETCH_BUDGET_S`, `_call_bounded`),
  `cloud/services/radon-equibles-filings.service` (`TimeoutStartSec=900`).

---

## bpi-yahoo-sweep-timeout

**`radon-bpi.service` oneshot pages P1 `Result=timeout` (`NRestarts=0`)
on the weekday 21:30 UTC fire.** Peak: 2026-08-24 23:30Z, page `bbaa065b…`.

- **Mechanism:** `bpi_scan.py --index all` spark-batches NDX/SPX/RUT
  member closes (20 symbols/chunk, sequential). Weekday 21:30 is a
  full-universe refetch. 2026-08-24: NDX 8 min, SPX 22 min, then RUT
  1996 members (~100 chunks at ~60s) still running when systemd
  SIGTERM'd at `TimeoutStartSec=6900` (21:31:31Z start → InactiveEnter
  23:26:31Z). `Type=oneshot` has no `Restart=`, so `NRestarts=0`.
  Unit watchdog pages P1. NDX+SPX had already upserted; RUT did not.
  Heartbeat sits outside the kill, so `bpi-scan` stays on the prior
  cycle. R-071 sized 6900 to unstick the 23:30 catch-up; that fire
  did start. Raising `TimeoutStartSec` would swallow it again.
- **Detection:** journal `history: 1996 members, fetching 1996` then
  silence until systemd timeout; `systemctl show radon-bpi.service
  -p Result,NRestarts` → `timeout` / `0`; ExecMainStart to
  InactiveEnter is exactly `TimeoutStartSec`. Edge and
  `:8321/health/lite` stay up. `service_health.bpi-scan` may still
  be `ok` from an earlier catch-up.
- **Discriminating check:** `Result=timeout` after an NDX/SPX persist
  and a RUT `fetching NNNN` line with no `spark wall-clock budget
  spent` / `RUT: Turso history`. `Result=signal` is deploy stop-clean
  (do not raise the budget). If `/health/lite` is down too → API,
  stand down.
- **Remediation (code):** process-wide `bpi_scan.SWEEP_BUDGET_S` shared
  across NDX+SPX+RUT. Spark chunks and chart-fallback
  `wait(..., FIRST_COMPLETED)` stop submitting at the deadline so the
  process exits, heartbeats, and leaves unfinished members to the
  23:30 / 11:00 catch-up. `TimeoutStartSec` stays 6900 (R-071).
  Do not restart-flap the hung run; after the fix deploys, one
  `radon unit restart radon-bpi.service` if the next timer is >12h out.
- **Regression:**
  `test_bpi_scan.py::TestSweepBudget`
  (`test_tarpitted_spark_stops_inside_the_wall_clock_budget`,
  `test_tarpitted_chart_fallback_stops_inside_the_wall_clock_budget`,
  `test_run_scan_passes_one_shared_deadline_to_every_index`,
  `test_sweep_budget_fits_inside_unit_start_timeout`).
- **Code:** `scripts/bpi_scan.py` (`SWEEP_BUDGET_S`,
  `_fetch_members_spark`, `_fetch_members`),
  `cloud/services/radon-bpi.service` (`TimeoutStartSec=6900`).

---

## leap-partial-ticker-exit-pages-p1

**`radon-leap.service` oneshot pages P1 `Result=exit-code` after a successful
largecaps scan.** Peak: 2026-08-20 14:15Z, page `99554c7a…`. Recurred
2026-08-18 and 2026-08-19 at the same 14:00 UTC timer.

- **Mechanism:** `leap_scanner_uw.py` treats `scan_ticker` returning `None`
  (no LEAP contracts, missing vol) and per-ticker exceptions as
  `failed_tickers`. A 518-name `largecaps` run routinely leaves ~170 of
  those. `main()` still wrote `data/leap.json`, mirrored the snapshot, and
  heartbeated `leap-scan` `ok`, then `return 1 if failed_tickers else 0`.
  FastAPI `run_script` mapped exit 1 to HTTP 502. The wrapper logged
  `FastAPI unreachable`, ran the scanner again, and the oneshot failed
  (`NRestarts=0`).
- **Detection:** journal `SCAN COMPLETE` + `Dashboard cache saved` +
  `LEAP fallback refresh FAILED (exit 1)` in the same second; radon-api
  `Script leap_scanner_uw.py failed (code 1)` then `POST /leap/scan` 502;
  `leap.json` has both `results` and `failed_tickers`; `leap-scan` health
  row is `ok`. Edge and `:8321/health/lite` stay up.
- **Discriminating check:** cache `len(results) > 0` and unit
  `Result=exit-code`. Zero results (empty cache preserved) is HB-013, still
  exit 1. `Result=signal` is deploy stop-clean. UW daily-quota text is the
  oi-changes class. If `/health/lite` is down too → API/IB, stand down.
- **Remediation (code):** exit 0 when at least one ticker produced a valid
  result; keep `failed_tickers` on the payload. Do not restart-flap; next
  timer or one `radon unit restart radon-leap.service` after the fix deploys.
- **Regression:**
  `test_leap_scanner.py::test_partial_ticker_failures_write_cache_and_exit_zero`,
  `test_all_provider_failures_preserve_cache_and_fail_health`.
- **Code:** `scripts/leap_scanner_uw.py` (`main` exit).

---

## leap-admission-window-exhaustion

**`radon-leap.service` fails with provider exhaustion after a shared UW embargo.**
Observed 2026-10-22 14:04:27Z: HTTP 502, `502 provider failures vs 7 results`,
`data/leap.json` status `degraded`; API health remained `ok` and authenticated.
The account admission ledger retained a short 429 embargo ending 14:05:07Z;
AAPL IV/contracts and a bounded AAPL scan subsequently succeeded. Exact original
per-ticker errors were not retained by the API's stderr-only failure log;
transient admission is the reproduced failure mechanism, not proof that every
one of the 502 failures had that cause.

- **Mechanism:** each typed UW request used the interactive-sized five-second
  admission deadline, and the governor capped even explicit waits at ten
  seconds. A sixty-second embargo or exhausted rolling minute refused all
  queued ticker requests before HTTP, rapidly converting a healthy provider
  into an exhausted scan. Do not bypass the governor, raise unverified rate
  limits, or change the exhaustion success threshold.
- **Discriminating checks:** read `leap.json` status/result/provider-failure
  counts, the API journal and `utils.uw_governor.snapshot()` metadata. Low daily
  usage with a short embargo/minute pressure differs from daily/provider quota
  exhaustion. One ticker canary after the window is sufficient; do not loop
  reruns or overlap a pending `/leap/scan` child.
- **Remediation:** LEAP explicitly waits up to 120 seconds for typed client
  admission; the governor releases its DB lock while waiting. The cache singleflight wait also respects that explicit ceiling. Normal clients
  retain five seconds, explicit request deadlines override the client default,
  and hard budgets/long embargoes still fail closed. After deploy, confirm no
  active scan or production deploy and perform one guarded unit start through
  the existing operator control. Verify `Result=success`, fresh `leap.json`
  status `ok`, restored coverage, healthy `leap-scan`, and watchdog resolution.
- **Regressions:** `scripts/tests/test_leap_admission_window.py` exercises real
  SQLite admission and synthetic HTTP with a virtual clock, the scanner client
  policy, full ticker retention, fast defaults, explicit overrides, hard caps
  and long embargo refusal.

---

## leap-reports-permission-502

**`radon-leap.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after a mid-scan FastAPI 502 whose body is `PermissionError: … 'reports'`.**
Peak: 2026-09-14 14:02:25Z, page `2ff864f6…`. Same shape 2026-09-11 14:01:33Z.

- **Mechanism:** `/leap/scan` always passes `--json` with default
  `--output reports/leap-scan-uw.html`. The radon-api image ships
  `/home/radon/radon` root-owned and no `reports/` dir (only `data/` is the
  writable bind mount). `main()` wrote the HTML report *before*
  `data/leap.json`, so `mkdir(reports)` raised `PermissionError` after UW
  work had already succeeded. FastAPI mapped the traceback to HTTP 502.
  The wrapper (R-144 / R-221) saw a non-capacity 502, logged
  `LEAP FastAPI outcome indeterminate (curl=0, http=502)`, refused the
  direct fallback, and exited 1. `leap-scan` health and `leap.json` stayed
  on the prior success (2026-09-08). Sibling GARCH in the same minute
  completed OK because `--json` skips its HTML path.
- **Detection:** unit journal indeterminate 502 after ~60–120s (not
  instant); POST `/leap/scan?tickers=SPY` returns
  `{"detail":"PermissionError: [Errno 13] Permission denied: 'reports'"}`;
  container `ls` shows no `reports/` under root-owned `/home/radon/radon`;
  `/health/lite` 200 / authenticated; UW cache writes during the window.
- **Discriminating check:** 502 body contains `PermissionError` +
  `reports` (this case). Instant capacity-exhausted body is
  `leap-capacity-502`. Cache `len(results) > 0` with exit 1 is
  `leap-partial-ticker-exit-pages-p1`. Zero results with cache preserved
  is HB-013. If `/health/lite` is down too → API/IB, stand down.
- **Remediation (code):** write `data/leap.json` + `leap-scan` health
  first; treat the HTML / sidecar JSON under `--output` as best-effort
  (`OSError` → stderr warning, exit still 0 when results exist). After
  deploy, `reset-failed` + start (unit is on `RERUNNABLE_ONESHOT_UNITS`)
  or wait for the next timer.
- **Regression:**
  `test_leap_scanner.py::test_unwritable_html_report_still_writes_cache_and_exits_zero`.
- **Code:** `scripts/leap_scanner_uw.py` (`main` write order).

---

## leap-capacity-502

**`radon-leap.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on an instant FastAPI 502 capacity shed at the 10:00 ET timer.** Peak:
2026-08-27 14:00:20Z, page `4e9ebc66…`.

- **Mechanism:** daily timer POSTs `/leap/scan?preset=largecaps`. At the
  top of the hour peer scanners fill the shared `run_script` lanes
  (hard cap 4 / lane cap 3). The POST returned instant HTTP 502 with
  journal `Subprocess capacity exhausted for leap_scanner_uw.py
  (3 active, lane cap 3, hard cap 4)`. `/health/lite` stayed 200 /
  authenticated. The wrapper (R-144) treated any non-exit-7 response as
  indeterminate, refused the direct fallback, and exited 1 once.
  `Type=oneshot` has no `Restart=`, so `NRestarts=0`. Next timer ~24h;
  `leap.json` stayed on the prior day. Same window's GARCH POST at
  14:02:02Z completed OK — the lane cleared within ~2 minutes.
- **Detection:** unit journal `LEAP FastAPI capacity shed (curl=0
  http=502) - retry N in Ds`, then on give-up `LEAP shed for subprocess
  capacity (http=502) after N retries`; radon-api `Subprocess capacity
  exhausted for leap_scanner_uw.py`; `/health/lite` 200. Since the R-221
  retry landed, `LEAP FastAPI outcome indeterminate (curl=0, http=502)`
  means the body did NOT match the capacity marker — a different case,
  not this one. (The 2026-08-27 page predates the retry and shows the
  indeterminate line.)
- **Discriminating check:** instant 502 with the capacity-exhausted
  body (this case). A ~60–120s run whose 502 body is `PermissionError`
  on `reports` is `leap-reports-permission-502`. A long run that ends
  `Script leap_scanner_uw.py failed (code 1)` after `SCAN COMPLETE` is
  `leap-partial-ticker-exit-pages-p1`. A ~3 minute run that writes
  `leap.json` with `status` `degraded` and a sibling
  `UW admission is busy` line is `leap-admission-busy-exhausted`.
  `Result=signal` is deploy stop-clean. If `/health/lite` is down too
  → API/IB, stand down.
- **Remediation (code):** wait/retry HTTP 502/503 only when the body
  matches `subprocess capacity exhausted` (R-221), charged against
  `RADON_LEAP_SHED_WAIT_SECS` default 240 (fits under
  `TimeoutStartSec=3900` with the 3610s scan curl). Keep the
  no-duplicate rule for every other non-exit-7 outcome. Persistent shed
  after the wait still exits 1 (daily; next slot is tomorrow). After
  deploy, `reset-failed` + start (unit is on `RERUNNABLE_ONESHOT_UNITS`)
  or wait for the next timer.
- **Regression:**
  `test_leap_capacity_shed_retry.py::test_capacity_502_then_ok_retries_without_direct_fallback`,
  `test_script_failed_502_does_not_retry_as_shed`,
  `test_persistent_capacity_shed_no_duplicate_still_fails`.
- **Code:** `scripts/run_leap_refresh.sh`
  (`RADON_LEAP_SHED_WAIT_SECS`, `CAPACITY_SHED_MARKER`).

---

## leap-admission-busy-exhausted

**`radon-leap.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when a short UW governor embargo is counted as a provider wipeout.**
Peak: 2026-10-22 14:05:00Z, page `dd71d822b3bc9870a24ec1804a82cea4`.

- **Mechanism:** the 10:00 ET largecaps timer POSTs `/leap/scan`. Peer
  traffic fills the shared minute window, and `reserve()` raises
  `UW admission is busy; retry after the current window` before a row
  is inserted. `scan_ticker` re-raises that `UWRateLimitError`.
  `scan_universe` counted every name as a provider failure on the first
  try. With 7 results and 502 provider failures the ratio exceeded 25%
  (R-095), `leap.json` was written `status=degraded`, `main()` returned
  1, and FastAPI returned HTTP 502. The wrapper logged
  `LEAP FastAPI outcome indeterminate (curl=0, http=502)` because the
  body was not the capacity marker. The oneshot had already run about
  172s (serial IB plus instant admission refusals). The governor embargo
  was about a minute (until 14:05:07Z), not the 20:00 ET daily reset.
  The daily tally was a few hundred, not 40000. `/health/lite` stayed
  authenticated.
- **Detection:** unit journal POST `/leap/scan?preset=largecaps&min_gap=10`,
  then about three minutes later the indeterminate 502 line.
  `systemctl show` is `Result=exit-code`, `ExecMainStatus=1`,
  `NRestarts=0`. `data/leap.json` has `status` `degraded`, nonempty
  `results`, and `provider_failures` above 25% of
  results plus provider failures. A sibling log in the same minute quotes
  `UW admission is busy; retry after the current window`.
- **Discriminating check:** governor `embargo_until` is seconds to about
  a minute ahead, `auth_status` 200, and `uw_budget.json` count is far
  below 40000. The 502 is not instant and the body is not
  `subprocess capacity exhausted` (`leap-capacity-502`). It is not
  `PermissionError` on `reports` (`leap-reports-permission-502`).
  Cache `status` `ok` with exit 1 is
  `leap-partial-ticker-exit-pages-p1`. Zero results with the previous
  cache kept is HB-013. `Result=signal` is deploy stop-clean. A
  multi-hour embargo or daily-quota text is a real wipeout and must
  still exit 1. If `/health/lite` is down, stand down.
- **Remediation (code):** on `admission is busy`, sleep once until the
  governor embargo lifts when that remainder is at most 70s, then scan
  the ticker once more. Waits overlap across the worker pool, so a
  minute-scale embargo on 518 names stays inside the 3610s curl budget.
  Quota exhaustion, `budget is reserved`, and an embargo longer than
  70s still count as provider failures and the oneshot still exits 1
  when the ratio exceeds 25%. A second busy reply does not loop. Do
  not `reset-failed` as the fix. The next timer after deploy, or one
  `reset-failed` plus start once the unit is on a newer green deploy
  (`RERUNNABLE_ONESHOT_UNITS`), reruns the scan.
- **Regression:**
  `scripts/tests/test_leap_scanner.py::test_short_admission_embargo_is_retried_and_does_not_fail_the_oneshot`,
  `test_admission_busy_second_try_still_exhausts_the_oneshot`,
  `test_quota_exhaustion_does_not_wait_out_the_embargo`,
  `test_multi_hour_embargo_does_not_wait`.
- **Code:** `scripts/leap_scanner_uw.py` (`_scan_ticker_after_admission`).

---

## leap-preset-timeout-before-cache-write

**`radon-leap.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when the largecaps child is killed at the FastAPI preset timeout before
`data/leap.json` is written.** Peak: 2026-10-26 15:00:51Z, page
`4e016615cccd64a9b515b6e02513cecf`.

- **Mechanism:** the 10:00 ET timer POSTs `/leap/scan?preset=largecaps`.
  `scan_universe` opens one IB session and `_LockedIB` serializes
  `get_historical_data` (default timeout 15s, plus up to 5s of cancel
  grace) across every name before UW. A 518-name run that pays several
  seconds per name does not finish inside `LEAP_PRESET_TIMEOUT_S` (3600).
  FastAPI returns HTTP 502 `Script timed out after 3600s`. The wrapper
  does not treat that body as a capacity shed, logs
  `LEAP FastAPI outcome indeterminate (curl=0, http=502)`, and exits 1.
  The cache write in `main()` never runs. `Type=oneshot` has no
  `Restart=`, so `NRestarts=0`. Sibling GARCH largecaps in the same
  hour can still finish: it is a smaller critical section, not proof
  the gateway is down.
- **Detection:** unit journal is only the POST line at 14:00:51Z and,
  exactly 3600s later, the indeterminate 502 line. `systemctl show` is
  `Result=exit-code`, `ExecMainStatus=1`, `NRestarts=0`, and
  `ExecMainExitTimestamp` minus `ExecMainStartTimestamp` is 3600s.
  `data/leap.json` `scan_time` stays on the previous success.
  `/health/lite` stays authenticated. UW cache files keep landing for
  ohlc, iv-rank, and option-contracts through the hour, so the child
  was still scanning when it was killed.
- **Discriminating check:** span is the preset timeout, not an instant
  502 (`leap-capacity-502`), not a ~60–120s `PermissionError` on
  `reports` (`leap-reports-permission-502`), and not a ~3 minute run
  that writes `leap.json` with `status` `degraded`
  (`leap-admission-busy-exhausted` / `leap-admission-window-exhaustion`).
  Cache `status` `ok` with exit 1 after `SCAN COMPLETE` is
  `leap-partial-ticker-exit-pages-p1`. A fresh cache with `status`
  `degraded`, `scan_budget_spent`, and `deferred_tickers`, plus exit 1,
  is the budget stop below: the names that finished are on disk and the
  heartbeat is not `ok`. `Result=signal` is deploy
  stop-clean. If `/health/lite` is down, or the gateway is unauthenticated
  or unreachable, stand down. Do not raise `LEAP_PRESET_TIMEOUT_S` or
  `TimeoutStartSec` to hide the serialized history lock.
- **Remediation (code):** `LEAP_SCAN_BUDGET_S` (3300) stops the pool
  before the 3600s kill, leaving one in-flight 120s admission wait plus
  one 70s retry for the cache write. Names still queued are
  `deferred_tickers`, not provider failures. The partial file is still
  written. `status` is `degraded`, the `leap-scan` heartbeat class is
  `scan_budget_spent`, and the process exits 1. A nonempty result with
  only `failed_tickers` (no deferred names) exits 0. Leap passes
  `LEAP_IB_HISTORY_TIMEOUT_S` (3) into the
  serialized historical call so a paced name falls through to
  Robinhood, then UW, instead of holding the lock for 15s. Do not
  `reset-failed` to clear a budget stop. The next timer after deploy, or one
  `reset-failed` plus start once the unit is on a newer green deploy
  (`RERUNNABLE_ONESHOT_UNITS`), reruns the scan.
- **Regression:**
  `scripts/tests/test_leap_scanner.py::test_leap_history_bounds_serialized_ib_timeout`,
  `test_scan_budget_returns_before_the_preset_subprocess_kill`,
  `test_scan_universe_stops_at_the_wall_clock_budget`,
  `test_budget_truncated_scan_does_not_heartbeat_ok`,
  `test_budget_truncated_scan_still_writes_the_partial_cache`,
  `scripts/tests/test_uw_surface.py::test_fetch_daily_closes_forwards_explicit_ib_timeout`.
- **Code:** `scripts/leap_scanner_uw.py` (`LEAP_SCAN_BUDGET_S`,
  `LEAP_IB_HISTORY_TIMEOUT_S`, `scan_universe`),
  `scripts/utils/uw_surface.py` (`fetch_daily_closes` `ib_timeout`).

---

## garch-capacity-502

**`radon-garch.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on an instant FastAPI 502 capacity shed at the 14:00 UTC timer.** Peak:
2026-09-01 14:00:12Z, page `776ea756…`. Sibling of `leap-capacity-502`.

- **Mechanism:** 3x/RTH timer POSTs `/garch-convergence/scan?preset=largecaps`.
  At 14:00 UTC peer scanners fill the shared `run_script` lanes (hard cap 4 /
  lane cap 3). The POST returned instant HTTP 502 (`curl=0, http=502`).
  `/health/lite` stayed 200 / authenticated. The wrapper (R-144) treated any
  non-exit-7 response as indeterminate, refused the direct fallback, and
  exited 1 once. `Type=oneshot` has no `Restart=`, so `NRestarts=0`. Next
  timer ~3h (17:00 UTC). Same window's LEAP POST at 14:01:16Z completed OK
  at 14:02:33Z — the lane cleared within ~2 minutes. Leap already retried
  sheds (2026-08-27); garch did not.
- **Detection:** unit journal `GARCH FastAPI capacity shed (curl=0
  http=502) - retry N in Ds`, then on give-up `GARCH shed for subprocess
  capacity (http=502) after N retries`; `/health/lite` 200. Since the
  R-221 retry landed, `GARCH FastAPI outcome indeterminate (curl=0,
  http=502)` means the body did NOT match the capacity marker — a
  different case, not this one. (The 2026-09-01 page predates the retry
  and shows the indeterminate line.)
- **Discriminating check:** instant 502 (this case). A long run that ends
  `Script garch_convergence.py failed` is a scanner defect. `Result=signal`
  is deploy stop-clean. If `/health/lite` is down too → API/IB, stand down.
- **Remediation (code):** wait/retry HTTP 502/503 only when the body
  matches `subprocess capacity exhausted` (R-221), charged against
  `RADON_GARCH_SHED_WAIT_SECS` default 240 (fits under
  `TimeoutStartSec=3900` with the 3610s scan curl). Keep the
  no-duplicate rule for every other non-exit-7 outcome. Persistent shed
  after the wait still exits 1 (next slot is the 17:00/20:00 timer).
  After deploy, `reset-failed` + start (unit is on
  `RERUNNABLE_ONESHOT_UNITS`) or wait for the next timer.
- **Regression:**
  `test_garch_capacity_shed_retry.py::test_capacity_502_then_ok_retries_without_direct_fallback`,
  `test_script_failed_502_does_not_retry_as_shed`,
  `test_persistent_capacity_shed_no_duplicate_still_fails`.
- **Code:** `scripts/run_garch_refresh.sh`
  (`RADON_GARCH_SHED_WAIT_SECS`, `CAPACITY_SHED_MARKER`).

---

## knowledge-ingest-sqlite-busy

**`radon-knowledge.service` oneshot exits `Result=exit-code` on a single
transient Turso `SQLITE_BUSY` during the newsfeed (or other) source.**
Incident: 2026-08-15 00:24Z, P1 page `34ab3e3c…`.

- **Mechanism:** hourly `Type=oneshot` runs `ingest.py --source all`.
  Newsfeed paginates ~4.7k `posts` rows while concurrent writers
  (newsfeed-scraper, demo-newsfeed-mirror, other knowledge sources'
  upserts) hold Turso locks. One `database is locked` / `SQLITE_BUSY`
  aborted the source; `main()` raised `knowledge ingest failed for:
  newsfeed` and the unit failed with `NRestarts=0`. Other sources in
  the same run often succeeded. Python Turso canary stayed healthy
  (~600 ms) — not a platform outage.
- **Detection:** journald
  `[knowledge-ingest] newsfeed failed: Hrana: … SQLITE_BUSY`;
  `systemctl status radon-knowledge.service` → `Result=exit-code`;
  `service_health.knowledge-ingest` error row with
  `knowledge ingest failed for: newsfeed`. Edge and
  `:8321/health/lite` stay up.
- **Discriminating check:** Turso canary `SELECT 1` succeeds from the
  same host; journal shows only one source failed with lock/busy (not
  every source, not `stream not found` cascade after a dead singleton).
  If the canary fails too → Turso platform; stand down.
- **Remediation (code):** bounded retries per source on transient
  lock/stream markers, with a fresh connection per attempt (the historical
  process singleton made per-source `get_db()` a no-op). Do not restart-flap; next timer or
  one `radon unit restart radon-knowledge.service` after the fix deploys.
- **2026-08-21 17:22Z recurrence (page `e3268a38…`):** `_SOURCE_ATTEMPTS=2`
  retried newsfeed once; both attempts SQLITE_BUSY; incidents in the
  same run succeeded 6s later; Turso canary `SELECT 1` ~961 ms. Budget
  raised to 4. Persistent busy after the budget still fails the unit.
- **2026-09-25 catch-up:** after restoring the disabled hourly timer,
  a busy journal write replayed minutes of optional enrichment and a
  200-chunk embedding call peaked at 4.3 GiB. Persistence now retries the
  prepared batch on at most four fresh connections, without re-distilling
  or re-embedding. An exhausted write fails that source without another
  source-wide retry; committed earlier batches remain durable. Upsert and
  prune acquire `BEGIN IMMEDIATE` before reading, avoiding deferred read
  snapshot upgrades under concurrent writers. Embedding inference uses
  batches of 16 instead of fastembed's default 256, preserving every row.
  The `committed N prepared chunks` stderr line is a durable checkpoint;
  an interrupted run is not a successful heartbeat. Do not widen the
  systemd deadline or fabricate health. After deploy, restore the normal
  timer and verify a complete ingest plus its actual health timestamp.
- **2026-09-25 native transport stall:** the bounded-memory recovery still
  stopped advancing during newsfeed: CPU and TLS application counters stayed
  fixed while independent HTTP queries succeeded. The CLI now uses
  `knowledge.http_db.Connection`, with 4-second read/cleanup socket timeouts,
  response deadline checks and an 8 MiB response ceiling. Atomic document
  writes queue BEGIN, dependent statements, COMMIT/rollback and close in one
  request; their receipt allowance is separately bounded at 30 seconds. Unexpected stream closure or ambiguous transport failure
  poisons the handle; prepared batches retry on fresh handles. A lost COMMIT
  receipt may already have committed; content-hash idempotency makes replay
  safe. Cleanup is bounded and does not replace the original failure.
  Never wrap native calls in a thread timeout or bypass transaction integrity.
- **2026-09-25 shared writer occupancy:** after transport was bounded,
  a 200-chunk write transaction still delayed unrelated heartbeat writers.
  Reads took 44–67ms while one cleanup-bearing BEGIN/ROLLBACK probe timed out
  at 4.040s. Preparation remains batched, but persistence now commits one
  complete authoritative document at a time. All its chunks, FTS entries
  and trailing-chunk pruning remain atomic; an oversized document stays
  intact rather than dropping or independently publishing chunks. A later
  failed document preserves earlier commits and retries only its prepared
  payload. Read-only prefiltering in `--no-distill` mode skips unchanged raw
  documents with embeddings even if their optional summaries are absent;
  normal runs still backfill missing summaries. Never raise timeouts to hide
  writer starvation or retry the full pipeline while the writer is blocked.
- **2026-09-25 ambiguous receipt recurrence:** document-level commits
  preserved progress, but a timed-out rotating-baton response could still
  leave the client unable to close the server transaction: it only retained
  the previous baton. The initiating slow operation remains unknown. A real
  error heartbeat appeared in storage despite its client reporting timeout,
  confirming ambiguous write receipts. Knowledge HTTP writes now queue one
  conditional Hrana batch (`BEGIN IMMEDIATE`, dependent SQL, guarded `COMMIT`,
  rollback on failure) followed by unconditional stream close. Cleanup is
  delivered before waiting for any receipt; source disappearance pruning uses
  the same path. Counts require complete SQL/COMMIT/close receipts. Lost
  receipts replay the complete idempotent document; no individual write is
  retried. Existing FTS mirrors do not churn on skips or embedding backfills;
  a missing mirror is repaired without changing the canonical row. Whole
  documents are never split: over 4096 transaction steps or 8 MiB request size
  fails before network I/O. Regression covers 205 embedded chunks in one
  request, actual writer release after a lost receipt, and rollback on a
  failed middle statement. See the [Hrana HTTP v2 protocol](https://github.com/tursodatabase/libsql/blob/main/docs/HTTP_V2_SPEC.md).
- **Recovery:** if optional enrichment providers are unavailable, one bounded
  canonical `ingest.py --source all --no-distill` catch-up preserves raw
  content and local embeddings. It does not attest provider recovery. Restore
  the canonical hourly timer for normal enrichment after actual completion;
  retain failed/interrupted health until a real successful ingest finishes.
- **2026-09-25 atomic receipt allowance:** a normal enrichment cycle exhausted
  four receipts after whole-document batching reused the old 4-second
  per-statement allowance. A 158-chunk embedded document queues 638 steps.
  Atomic requests now use a separate 30-second socket/elapsed allowance;
  source reads and cleanup remain at 4 seconds. Socket reads begun before
  the elapsed limit may finish later, so this is not a hard 30-second wall.
  Server-queued close, four fresh whole-document attempts, process ceiling,
  and fail-closed health remain unchanged. Retry diagnostics identify the
  scrubbed document key, chunk count and statement count, never document
  content or SQL. A lost receipt still does not prove rollback or failure to
  commit; validate the complete canonical cycle before clearing the incident.
- **Transport regressions:** `scripts/tests/test_knowledge_http.py` covers
  native-path exclusion, rotating/error batons, safe routing, SQL error
  classification, atomic document/FTS rollback, typed row IDs, missing receipts,
  timeout poisoning and response bounds.
- **Additional regressions:** `TestPreparedBatchRetry`,
  `test_write_lock_precedes_read_snapshot`, and
  `test_large_corpus_uses_bounded_inference_batches_without_dropping_rows`.
- **Regression:** `test_knowledge_pipeline.py::TestTransientDbRetry`
  (`test_source_retries_once_on_sqlite_busy`,
  `test_two_consecutive_sqlite_busy_then_success_exits_zero`,
  `test_exhausted_sqlite_busy_still_fails`,
  `test_sqlite_busy_is_classified_transient`,
  `test_non_transient_source_error_is_not_retried`).
- **Code:** `scripts/knowledge/ingest.py` (`_is_transient_db_error`,
  `_fresh_db`, `_SOURCE_ATTEMPTS=4`).

---

## ai-cycle-raw-archive-resend-timeout

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when daily `import_raw_archive` re-POSTs every on-disk raw blob to Turso.**
Peak: 2026-09-17 07:22Z, page `1e842638…`. Timer next ~24h.

- **Mechanism:** end of `--record` calls `store.import_raw_archive` over
  `~/.radon/ai-cycle/raw` (1117 files / ~97MB that day). Each file became an
  `INSERT OR IGNORE INTO ai_cycle_raw` of the full base64+zlib payload under
  `HRANA_TIMEOUT_S=4`, even when the hash was already present (1105/1117).
  One `HranaHttpError: TimeoutError` aborted before `persist_api_snapshot`.
  Exception-path `_write_health` then also timed out and replaced the raised
  error via "During handling". Observations for the day had already landed;
  API snapshot stayed on the earlier backfill stamp. `Type=oneshot` has no
  `Restart=`. Edge and `:8321/health/lite` stayed up; Python Turso canary
  81 ms after the page.
- **Detection:** journal stack at `store.import_raw_archive` /
  `archive_raw` / `hrana_execute` with `TimeoutError: The read operation
  timed out`; `systemctl show` → `exit-code` / `0`; ExecMainStart to
  InactiveEnter minutes (collection + import), not the 1200s start budget;
  `ai_cycle_observations` for today populated while `ai_cycle_api_snapshot`
  `generated_at` is still the backfill time.
- **Discriminating check:** Turso canary `SELECT 1` succeeds; failure is on
  raw-archive INSERT (or the secondary health write), not provider fetch;
  `SELECT COUNT(*) FROM ai_cycle_raw` already near on-disk file count.
  Canary fail too → Turso platform, stand down. `Result=signal` is deploy
  stop-clean. IB `/health/lite` down → API/IB, stand down.
- **Remediation (code):** `import_raw_archive` SELECTs existing hashes once
  and skips them; only missing digests INSERT. `_write_health` is
  best-effort (log `[ai-cycle] service_health write failed`, do not raise).
  Do not restart-flap before the skip-existing fix is live — a rerun still
  re-sends every payload. After deploy, `radon unit restart
  radon-ai-cycle.service` (or the next 07:15 UTC timer) recovers the
  snapshot.
- **Regression:**
  `test_ai_cycle_core.py::test_import_raw_archive_does_not_resend_existing_payloads`,
  `test_ai_cycle_collectors.py::test_production_health_write_timeout_does_not_mask_collection_failure`.
- **Code:** `scripts/ai_cycle/store.py` (`import_raw_archive`),
  `scripts/ai_cycle/collect.py` (`_write_health`).

---

## ai-cycle-eia-read-timeout

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when the EIA read stalls once inside the 25s publisher timeout.** Peak:
2026-10-15 07:27Z, page `0752354faa78835308a16641748d9b6c`. Timer next ~24h.

- **Mechanism:** Daily `--record` walks publishers, then writes the API
  snapshot. `Transport._download` used one `requests` read timeout of 25s
  and mapped `RequestException` to `Publisher transport failed` with no
  second attempt. EIA's completed-week window often spends most of that
  budget streaming (archive gaps of 16s to 36s on prior days; 2026-10-14
  landed a 23744-byte body at a 25.0s gap). On 2026-10-15 the read produced
  no bytes. `checked_at` 07:19:18Z and the next source (vast) at 07:19:44Z
  match that budget. Status `error` makes `main` return 1 after
  `persist_api_snapshot`. `Type=oneshot` has no `Restart=`. Sibling
  sources stayed `available`. Snapshot `generated_at` is
  2026-10-15T07:27:01Z. EIA `observed_through` stayed 2026-10-13. No daily
  EIA raw file was archived (yesterday's file is the 23744-byte body).
  ExecMain 07:17:34Z to 07:27:04Z, `ExecMainStatus=1`, CPU about 38s, under
  `TimeoutStartSec=1200`. `:8321/health/lite` stayed authenticated and
  `database=up`. `GET /ai-cycle` returned the new snapshot. A keyless
  probe of `api.eia.gov` returned HTTP 403 in 82ms, so the host could
  reach the publisher. Not IB. Not a Turso platform outage.
- **Detection:** `systemctl show` → `exit-code` / `NRestarts=0`. Live
  `/ai-cycle` `sources` has `eia.status=error` and
  `reason=Publisher transport failed`, with other enabled publishers
  `available` and `generated_at` in the same run. Journal is root-only
  (`User=root` via `radon-app-runtime`).
- **Discriminating check:** the EIA attempt's wall gap to the next source
  is about 25s, and the daily raw archive has no new EIA body. A second
  stall, an HTTP status, or a schema error still fails the oneshot on
  purpose (`Publisher returned HTTP` other than one GET 500/502/503/504,
  `EIA geography`, missing
  `EIA_API_KEY` is `unavailable`, not this case). A single GET 5xx is
  `ai-cycle-openrouter-http-500`. Canary fail on
  `SELECT 1` or `/ai-cycle` 503 → Turso, stand down. `Result=signal` or
  exit 143 is deploy stop-clean. `/health/lite` down → API, stand down.
  Do not `reset-failed` and start before this retry is live: the same
  single stall still exits 1.
- **Remediation (code):** retry the publisher download once after
  `requests.RequestException` while the 500s run deadline remains. Reserve
  each actual OpenRouter GET attempt and enforce the remaining request budget. Do not retry POSTs with unknown outcomes or non-transient HTTP status errors. A second stall still records `error` and exits 1. A GET 500/502/503/504 is retried once; see `ai-cycle-openrouter-http-500`.
  After deploy, the next 07:15 UTC timer collects the missed window.
  Inserts are append-only, and the snapshot from the failed run is
  already stored.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_eia_read_timeout_retries_once_and_the_daily_record_exits_zero`,
  `test_eia_read_timeout_still_fails_the_oneshot_when_the_retry_stalls`,
  `test_publisher_http_error_is_not_retried`.
- **Code:** `scripts/ai_cycle/collectors.py` (`Transport._download`).

---

## ai-cycle-noaa-address-walk

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when a NOAA GET walks every resolved address at the full connect timeout.**
Peak: 2026-11-04 07:34Z, page `857674e1ee976821f058b1b5a8157557`. Timer next ~24h.

- **Mechanism:** Daily `--record` fetched OpenRouter through Vast, then NOAA.
  `www.ncei.noaa.gov` resolves to 12 SOCK_STREAM addresses (6 IPv6, then 6
  IPv4). `Transport._download` passed a 25s requests timeout. urllib3 applies
  that timeout to each address inside one `session.request`, and the 500s run
  deadline is checked only between attempts and between body chunks. A
  blackholed route burned 12 * 25s = 300s for the first GET. The deadline
  still had about 107s left, so the GET retry started a second 300s walk.
  NOAA `checked_at` 07:17:41.675Z to the next source 07:27:42.202Z is 600.5s.
  Status `error` / `Publisher transport failed`. Ramp then recorded
  `Per-run time budget exhausted` and the loop stopped, so open-design-arena,
  liquidcompute, and epoch kept the previous day's status.
  `persist_api_snapshot` still ran (`generated_at`
  2026-11-04T07:34:01.807457Z). `main` returned 1. `Type=oneshot` has no
  `Restart=`. ExecMain 07:16:06Z to 07:34:03Z, `ExecMainStatus=1`, CPU
  42.468s, under `TimeoutStartSec=1200`. The report counted 32 requests.
  `:8321/health/lite` stayed authenticated with `database=up`. Edge
  `/edge-health/status` was `ok`. A later keyless NOAA GET from this host
  returned 4826 bytes in 1.18s, so the publisher was reachable again after
  the page. Not IB. Not a Turso platform outage.
- **Detection:** `systemctl show` is `exit-code` / `NRestarts=0`. Live
  `/ai-cycle` `sources` has `noaa.status=error` and
  `reason=Publisher transport failed`, with `checked_at` about 600s before
  the next source in the same run. Journal is root-only (`User=root` via
  `radon-app-runtime`); localhost `GET /admin/logs?unit=radon-ai-cycle.service`
  shows the same report.
- **Discriminating check:** the NOAA wall gap to the next source is about
  600s (12 addresses times 25s times 2 attempts), not about 50s. Sibling
  sources before NOAA are `available`. A source row of
  `Observation persistence failed` is the insert case, not this one.
  Canary fail on `SELECT 1` or `/ai-cycle` 503 means Turso, stand down.
  `Result=signal` or exit 143 is deploy stop-clean. `/health/lite` down
  means API, stand down. Do not `reset-failed` and start before this wall
  is live: the same blackhole still exits 1, and it still spends the run
  budget on the address walk.
- **Remediation (code):** each publisher attempt shrinks every connect to
  the time left in that attempt, so a multi-address blackhole cannot
  outlive the 25s timeout. The GET retry still runs once when the run
  deadline remains. A second stall still records `error` and exits 1.
  After deploy, the next 07:15 UTC timer collects the missed window.
  Inserts are append-only, and the snapshot from the failed run is already
  stored.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_blackholed_noaa_address_walk_does_not_consume_the_daily_deadline`.
- **Code:** `scripts/ai_cycle/collectors.py`
  (`Transport._request_within_attempt_wall`).

---

## ai-cycle-openrouter-http-500

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when the first OpenRouter GET returns one HTTP 500.** Peak: 2026-12-02
07:25Z, page `48044693f2378642dd713c3508d131b1`. Timer next ~24h.

- **Mechanism:** Daily `--record` starts with OpenRouter rankings-daily.
  `Transport._download` retried GET transport errors and left HTTP status
  errors fatal. One `Publisher returned HTTP 500` at
  `checked_at` 2026-12-02T07:15:37.390902Z (container start 07:15:37Z)
  recorded `openrouter.status=error`. Vercel through epoch in the same
  run stayed `available` or the standing `unavailable` rows. 3909
  observations from the other publishers still landed.
  `persist_api_snapshot` ran (`generated_at`
  2026-12-02T07:24:20.613453Z). `main` returned 1. `Type=oneshot` has no
  `Restart=`. ExecMain 07:15:35Z to 07:24:21Z, `ExecMainStatus=1`, CPU
  about 64s, under `TimeoutStartSec=1200`. `:8321/health/lite` stayed
  authenticated with `database=up`. A keyless GET of the same rankings
  URL returned HTTP 401 in the minute after the page, and
  `https://openrouter.ai/api/v1/models` returned HTTP 200. Not IB. Not
  a Turso platform outage. Not the EIA stall (wall gap was under a
  second, not 25s) and not the NOAA address walk.
- **Detection:** `systemctl show` is `exit-code` / `NRestarts=0`. Live
  `/ai-cycle` `sources` has `openrouter.status=error` and
  `reason=Publisher returned HTTP 500`, with sibling enabled publishers
  `available` and `generated_at` in the same run. Journal is root-only
  (`User=root` via `radon-app-runtime`); localhost
  `GET /admin/logs?unit=radon-ai-cycle.service` shows the report.
- **Discriminating check:** the OpenRouter wall gap to the next source
  is about 12s, not about 25s or 600s, and the reason is exactly
  `Publisher returned HTTP 500`. A keyless rankings GET is HTTP 401, not
  500, so the host can still reach the publisher. A second 500, a 401,
  a 403, a 404, or a POST 500 still fails the oneshot on purpose.
  `Observation persistence failed` is the insert case. Canary fail on
  `SELECT 1` or `/ai-cycle` 503 means Turso, stand down.
  `Result=signal` or exit 143 is deploy stop-clean. `/health/lite` down
  means API, stand down. Do not `reset-failed` and start before this
  retry is live: the same single 500 still exits 1.
- **Remediation (code):** retry an idempotent GET once on HTTP
  500/502/503/504 while the run and request budgets remain. Each
  OpenRouter attempt still reserves the local quota ledger. Do not
  retry POSTs. Do not retry other HTTP statuses. A second 5xx still
  records `error` and exits 1. After deploy, the next 07:15 UTC timer
  collects the missed window. Inserts are append-only, and the snapshot
  from the failed run is already stored.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_openrouter_http_500_retries_once_and_the_daily_record_exits_zero`,
  `test_openrouter_http_500_still_fails_the_oneshot_when_the_retry_is_500`,
  `test_publisher_http_error_is_not_retried`,
  `test_publisher_post_http_500_is_not_retried`.
- **Code:** `scripts/ai_cycle/collectors.py` (`Transport._download`).

---

## ai-cycle-observation-insert-http-503

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when the first cloud observation insert gets one pooled HTTP 503.** Peak:
2026-10-17 07:18Z, page `436c91e12b8bc7a7a6f5de7a2168f899`. The unit's later
`Result` is a newer run. Timer next ~24h.

- **Mechanism:** `--record` archives OpenRouter (one model file plus seven
  app-ranking days), then `append_observations` sends `INSERT OR IGNORE`.
  Pooled Hrana turns a non-200 into `HttpStatusError` (`HTTP 503`). At this
  page the pool still raised `OSError("HTTP 503")`. `hrana_execute` wraps
  that as `HranaHttpError` with the status as `__cause__`. The store's
  retry markers look for urllib's `HTTP Error 5`, so the text `HTTP 503`
  was not transient. The insert was not retried. `HranaHttpError` is not
  in the per-source catch list, so `main` wrote
  `Collection failed; inspect sanitized source statuses` and re-raised.
  No `ai_cycle_source_status` row and no observation `available_at` landed
  for that minute. Health `finished_at` was 07:18:20.076Z, the same second
  as the last raw file. `Type=oneshot` has no `Restart=`. A later same-day
  run reached `service_health[ai-cycle]=ok` at 20:29:56Z. The payloads
  parse and insert in local SQLite. Python Turso canary `SELECT 1`
  succeeded after the page. `:8321/health/lite` stayed authenticated with
  `database=up`.
- **Detection:** `service_health_events` for `ai-cycle` at the page minute
  is that sanitized uncaught message, not
  `Enabled publisher collection failed`. `systemctl show` on a later day
  shows the newer run. Journal is root-only (`User=root` via
  `radon-app-runtime`); the 300-line tail does not reach this crash once
  a later run prints its report.
- **Discriminating check:** OpenRouter raw files for the run exist and
  parse, and `ai_cycle_source_status` has no row in that minute. Canary
  `SELECT 1` succeeds. A source row with `Publisher transport failed` is
  the EIA or NOAA case, not this one. Canary fail too means Turso
  platform, stand down. `Result=signal` or exit 143 is deploy stop-clean.
  `/health/lite` down means API, stand down. Do not `reset-failed` and
  start on a binary that still treats `HTTP 503` as fatal: the same blip
  exits 1 again.
- **Remediation (code):** classify a cloud write as transient when
  `is_transport_error` says so (HTTP 502/503/504, reset, broken pipe),
  and keep the timeout string markers. Retry the idempotent insert up to
  three attempts. A statement error still fails on the first attempt. A
  503 that survives the budget still exits 1. After deploy, the next
  07:15 UTC timer collects the day. Inserts are `INSERT OR IGNORE`.
- **Regression:**
  `test_ai_cycle_core.py::test_cloud_observation_insert_retries_a_pooled_http_503`,
  `test_cloud_observation_insert_still_fails_when_http_503_persists`,
  `test_cloud_writes_fail_fast_on_statement_errors`.
- **Code:** `scripts/ai_cycle/store.py` (`_is_transient_hrana`, `_execute`).

## ai-cycle-observation-insert-lock

**`radon-ai-cycle.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when the first publisher's observation insert hits a Turso writer lock.**
Peak: 2026-10-17 07:20Z, page `436c91e12b8bc7a7a6f5de7a2168f899`. Timer next ~24h.

- **Mechanism:** Daily `--record` fetched OpenRouter and archived eight new
  raw files from 07:18:05Z to 07:18:20Z. `append_observations` then failed
  before any `ai_cycle_observations` row committed and before
  `record_source_status`. `HranaHttpError` is outside the source handler,
  so vercel onward never ran and `persist_api_snapshot` never ran. Host
  metrics show the unit `activating` at 07:18:17Z and `failed` at
  07:19:17Z. `SQLITE_BUSY` / `database is locked` was not retried. The
  timeout backoff (0.25s, then 1s) also sits inside Turso's 10s
  idle-transaction reap. `Type=oneshot` has no `Restart=`. A later 20:13Z
  run collected the same window. Edge stayed up.
- **Detection:** `systemctl show` is `exit-code` / `NRestarts=0`. No
  `ai_cycle_source_status` row and no `ai_cycle_observations` row for
  that morning, while `~/.radon/ai-cycle/raw` has new OpenRouter bodies
  from the same minute. Journal is root-only (`User=root` via
  `radon-app-runtime`).
- **Discriminating check:** Python Turso `SELECT 1` succeeds (40 ms at
  diagnosis; `:8321/health/lite` `database=up`). The 05:38Z backfill wrote
  source statuses. Replaying the archived rankings through
  `parse_openrouter` and a local SQLite append succeeds (357 rows). A
  source status of `Publisher transport failed` is the EIA or NOAA case,
  not this one. Canary failure means Turso platform, stand down.
  `Result=signal` or exit 143 is deploy stop-clean.
- **Remediation (code):** cloud writes retry a writer lock at 12s then
  24s, past the 10s reap, and fail on the third attempt. A statement
  constraint still fails immediately. A timeout keeps the short backoff
  and the batch split. If the lock budget is exhausted, that source is
  recorded as `error` / `Observation persistence failed` and later
  publishers still collect. The driver text stays out of the status row.
  The snapshot still runs. The oneshot still exits 1 when any source is
  `error`. Do not `reset-failed` before this retry is live: the same lock
  still aborts the run. After deploy, the next 07:15 UTC timer covers
  the 7-day OpenRouter window.
- **Regression:**
  `test_ai_cycle_core.py::test_cloud_writes_retry_a_turso_writer_lock_past_the_idle_reap`,
  `test_cloud_writes_stop_after_the_lock_retry_budget`,
  `test_ai_cycle_collectors.py::test_locked_observation_insert_does_not_skip_later_publishers`.
- **Code:** `scripts/ai_cycle/store.py` (`_execute`),
  `scripts/ai_cycle/collect.py` (source handler).

---

## ai-cycle-backfill-snapshot-vintage-budget

**`radon-ai-cycle-backfill.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when `persist_api_snapshot` counts every appended revision
toward the snapshot row cap.** Peak: 2026-09-23 05:42Z, page `b0417cf0…`.
Timer next ~24h. The 07:15 UTC `radon-ai-cycle.service` reader is the same
function and fails the same way until this fix is deployed.

- **Mechanism:** `--backfill` commits windows, then `build_snapshot` calls
  `read_snapshot_observations`. Refetches append a new fingerprint because
  `fetched_at` is inside the payload hash. The reader kept every revision in
  a list and raised `AI snapshot history exceeds bounded read budget` once
  that list hit `_SNAPSHOT_MAX_ROWS` (500000), before later winning vintages
  were read. Live Turso at the page: `COUNT(*)=507455`,
  `COUNT(DISTINCT identity)=99524`. `latest_vintages` already discards the
  older revisions. `Type=oneshot` has no `Restart=`. ExecMain 05:32:44Z to
  05:42:07Z, `ExecMainStatus=1`, under `TimeoutStartSec=1200` and under the
  900s read deadline. Edge and `:8321/health/lite` stayed up. Python Turso
  canary `SELECT 1` 232 ms.
- **Detection:** journal `RuntimeError: AI snapshot history exceeds bounded
  read budget` at `store.read_snapshot_observations` via
  `snapshot.persist_api_snapshot`. `systemctl show` → `exit-code` / `0`.
- **Discriminating check:** Turso canary `SELECT 1` succeeds;
  `COUNT(*) FROM ai_cycle_observations` is above 500000 while
  `COUNT(DISTINCT identity)` is well below it. Canary fail too → Turso
  platform, stand down. `Result=signal` is deploy stop-clean. IB
  `/health/lite` down → API/IB, stand down. Do not `reset-failed` + start
  before this reader is live: the same cap still raises.
- **Remediation (code):** keep the winning vintage per identity
  (`vintage_rank`) and apply the row cap to distinct identities. The time
  deadline still bounds the scan. After deploy, the next 05:30 UTC backfill
  or one `radon unit restart radon-ai-cycle-backfill.service` rebuilds the
  snapshot. The 07:15 UTC daily unit needs the same deploy.
- **Regression:**
  `test_ai_cycle_core.py::test_snapshot_read_keeps_latest_vintage_past_the_retained_row_budget`,
  `test_snapshot_read_still_bounds_distinct_identities`.
- **Code:** `scripts/ai_cycle/store.py` (`read_snapshot_observations`).

---

## ai-cycle-backfill-sec-append-timeout

**`radon-ai-cycle-backfill.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a 100-row SEC observation insert exceeds the 4s Hrana
budget on every retry.** Peak: 2026-10-08 05:38Z, page `9d9445d6…`.
Timer next ~24h. Edge and `:8321/health/lite` stayed up.

- **Mechanism:** `--backfill` walks windows, then `append_observations`
  sends 100-row `INSERT OR IGNORE` statements (~190KB). SEC companyfacts
  for the moved end date is one window (`sec:2006-12-31:<yesterday>`), so
  the key misses the checkpoint every day and the full history is inserted
  again. Vercel and gpu-rental committed. SEC landed through part of MU
  (ids about 878500-888418, `fetched_at` 05:35:54Z-05:35:56Z). A later
  batch timed out three times under `HRANA_TIMEOUT_S=4`. `HranaHttpError`
  is not in the window handler's catch list, so `_write_health` recorded
  `Collection failed; inspect sanitized source statuses` and the process
  exited 1 before the checkpoint rename. `Type=oneshot` has no `Restart=`.
  ExecMain 05:32:05Z-05:38:15Z, `ExecMainStatus=1`, under
  `TimeoutStartSec=1200`. Python Turso canary `SELECT 1` 46 ms. Replay of
  the same 106 batches saw tails of 4.4s and 6.0s (one timeout plus a
  retry that succeeded). This is not the 2026-09-23 snapshot row cap:
  distinct identities were 107407, under `_SNAPSHOT_MAX_ROWS`.
- **Detection:** journal is root-only (`User=root` via
  `radon-app-runtime`). `service_health[ai-cycle-backfill]` is `error`
  with that sanitized message. No `sec:…:<yesterday>` line in
  `backfill-checkpoint.json`. New `ai_cycle_observations` rows with
  `source_id=sec` and today's `fetched_at` stop before TSM.
- **Discriminating check:** Turso canary `SELECT 1` succeeds. A timed
  100-row SEC insert exceeds or hugs 4s. Canary fail too means Turso
  platform, stand down. `Result=signal` is deploy stop-clean. IB
  `/health/lite` down means API/IB, stand down. Do not `reset-failed`
  and start before this writer is live: the same 100-row statement still
  exhausts the retry budget.
- **Remediation (code):** after the 4s retry budget, halve the batch and
  insert each half. Stop at 25 rows so a dead Turso is not turned into
  one-row retries. After deploy, the next 05:30 UTC backfill (or one
  `radon unit restart radon-ai-cycle-backfill.service`) finishes the
  window. Inserts are `INSERT OR IGNORE`, so the rows already committed
  are kept.
- **Regression:**
  `test_ai_cycle_core.py::test_cloud_observation_append_splits_when_the_hrana_batch_times_out`.
- **Code:** `scripts/ai_cycle/store.py` (`_insert_observations`).

---

## ai-cycle-backfill-deadline-transport-label

**`radon-ai-cycle-backfill.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a publisher GET times out on the 500s run deadline
and is labeled `Publisher transport failed`.** Peak: 2026-11-12 05:45Z,
page `2c07f973eb1b9f9a11295462e868007b`. Timer next ~24h.

- **Mechanism:** `--backfill` walks vercel, gpu-rental, sec, and eia before
  NOAA. Those windows include yesterday, so the checkpoint key misses and
  the long SEC and gpu-rental refetches run again. `Transport.deadline` is
  500s from init. NOAA started at 05:38:34Z with about 3s left. The attempt
  timeout shrinks to that remainder. The GET raised a requests timeout as
  the deadline passed. The handler treated that as a reason to stop
  retrying and raised `Publisher transport failed`. That status is
  `error`, so `main` returned 1. Openrouter then recorded
  `Per-run time budget exhausted` (`unavailable`). The snapshot still ran
  (`generated_at` 2026-11-12T05:45:57Z). `Type=oneshot` has no `Restart=`.
  ExecMain 05:30:16Z to 05:45:58Z, `ExecMainStatus=1`, CPU 51.388s, under
  `TimeoutStartSec=1200`. `:8321/health/lite` stayed authenticated with
  `database=up`. `GET /ai-cycle` returned 200. NOAA TCP and TLS succeeded
  from this host after the page. A one-day daily-summaries body did not
  return within 25s. That upstream hang is not this page: the wall gap
  was 3.9s, not 50s and not 600s.
- **Detection:** journal report `noaa.status=error` and
  `reason=Publisher transport failed`, with `checked_at` a few seconds
  before the next source's `Per-run time budget exhausted`.
  `systemctl show` is `exit-code` / `NRestarts=0`. Localhost
  `GET /admin/logs?unit=radon-ai-cycle-backfill.service` shows the report.
  Journal is root-only (`User=root` via `radon-app-runtime`).
- **Discriminating check:** NOAA start to the next source is a few seconds,
  and that next source is the budget stop. A gap of about 50s (two 25s
  attempts) with time remaining on a window of seven days or less is the
  EIA stall and still exits 1. The same 50s gap on a backfill window longer
  than seven days is `ai-cycle-backfill-eia-window-timeout`. A gap
  of about 600s is the address-walk case. `Observation persistence failed`
  is the insert case. An ExecMain of about 1s with exit 2 and
  `Backfill is bounded to twenty years per invocation` is
  `ai-cycle-backfill-twenty-year-cliff`. `/ai-cycle` 503, or `database`
  not `up`, means Turso: stand down. `Result=signal` is deploy
  stop-clean. `/health/lite` down means API/IB, stand down. Do not
  `reset-failed` and start before this label is live: the same clipped
  GET still exits 1.
- **Remediation (code):** a request error at or after the run deadline is
  `Per-run time budget exhausted` (`unavailable`, exit 0). A second stall
  with time remaining is still `Publisher transport failed` and exits 1.
  After deploy, the next 05:30 UTC backfill records the budget stop
  instead of paging. NOAA still needs leftover budget to finish. The
  checkpoint still skips only successful windows.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_backfill_deadline_during_publisher_get_exits_zero`.
- **Code:** `scripts/ai_cycle/collectors.py` (`Transport._download`).

---

## ai-cycle-backfill-eia-window-timeout

**`radon-ai-cycle-backfill.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when the trailing EIA window is one hourly GET longer than
the 25s attempt budget.** Peak: 2026-12-30 05:51Z, page
`d8f1425935062dc105070dcbbde7fa1d`. Timer next ~24h.

- **Mechanism:** `--backfill` walks vercel, gpu-rental, and sec before EIA.
  EIA history is checkpointed in 90-day keys. The last key ends 2026-11-19,
  so the open window is 2026-11-20 through yesterday (40 days on this page).
  That key changes every day, so the whole window is fetched again.
  `length=5000` holds the hours in one GET. `Transport` allows two attempts
  of 25s. A completed week already uses most of that budget. Both attempts
  timed out. Status `error` / `Publisher transport failed`. NOAA and
  openrouter still collected. `persist_api_snapshot` still ran
  (`generated_at` 2026-12-30T05:51:30Z). `main` returned 1.
  `Type=oneshot` has no `Restart=`. ExecMain 05:34:13Z to 05:51:32Z,
  `ExecMainStatus=1`, CPU 1min 30s, under `TimeoutStartSec=1200`. The EIA
  `checked_at` 05:40:20Z to NOAA `checked_at` 05:41:10Z is 50s, with about
  134s of the 500s run deadline still left. `:8321/health/lite` stayed
  authenticated with `database=up`. `GET /ai-cycle` returned 200. A keyless
  EIA GET returned HTTP 403 in 162ms. Not IB. Not a Turso platform outage.
- **Detection:** journal report `eia.status=error` and
  `reason=Publisher transport failed`, with `start`/`end` spanning more
  than seven days, and the next source `available` about 50s later.
  `systemctl show` is `exit-code` / `NRestarts=0`. Localhost
  `GET /admin/logs?unit=radon-ai-cycle-backfill.service` shows the report.
  Journal is root-only (`User=root` via `radon-app-runtime`).
  `service_health[ai-cycle-backfill]` is `error` with
  `Enabled publisher collection failed; inspect source statuses`.
- **Discriminating check:** the EIA wall gap to the next source is about
  50s (two 25s attempts), the reported window is longer than seven days,
  and a keyless EIA GET is HTTP 403 in well under a second. A seven-day
  window that stalls twice is still `Publisher transport failed` and still
  exits 1. A gap of a few seconds into `Per-run time budget exhausted` is
  `ai-cycle-backfill-deadline-transport-label`. A gap of about 600s is the
  address-walk case. `Observation persistence failed` is the insert case.
  An ExecMain of about 1s with exit 2 and
  `Backfill is bounded to twenty years per invocation` is
  `ai-cycle-backfill-twenty-year-cliff`. `/ai-cycle` 503, or `database`
  not `up`, means Turso: stand down.
  `Result=signal` or exit 143 is deploy stop-clean. `/health/lite` down
  means API/IB, stand down. Do not `reset-failed` and start before this
  window split is live: the same 40-day GET still exits 1.
- **Remediation (code):** EIA backfill windows are seven days, the size the
  daily record already completes inside one attempt. Checkpointed ranges,
  including the old 90-day keys, stay covered, so the smaller window does
  not re-walk history. A hole between committed keys is still fetched.
  A second stall on a seven-day window still records `error` and exits 1.
  After deploy, the next 05:30 UTC backfill (or one
  `radon unit restart radon-ai-cycle-backfill.service`) fetches only the
  uncovered days. Inserts are `INSERT OR IGNORE`.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_backfill_eia_trailing_window_does_not_time_out_the_oneshot`,
  `test_eia_backfill_keeps_a_checkpointed_hole_and_does_not_resize_noaa`,
  `test_backfill_eia_seven_day_window_still_fails_when_both_attempts_stall`.
- **Code:** `scripts/ai_cycle/collect.py` (`EIA_BACKFILL_WINDOW_DAYS`,
  `source_windows`).

---

## ai-cycle-backfill-twenty-year-cliff

**`radon-ai-cycle-backfill.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when yesterday moves the pinned SEC floor past the
7305-day cap.** Peak: 2027-01-02 05:32Z, page
`5e56a1d78258f8e5856f84459a5ace61`. Timer next ~24h.

- **Mechanism:** the unit always runs `--backfill --start 2006-12-31` and
  omits `--end`, so end is yesterday. `7305` is twenty 365-day years plus
  the five leap days from that floor through 2026-12-31. On 2027-01-02
  yesterday is 2027-01-01, 7306 days later. argparse exits 2 with
  `Backfill is bounded to twenty years per invocation` before the
  checkpoint or any publisher. `Type=oneshot` has no `Restart=`.
  ExecMain 05:32:03Z to 05:32:04Z, `ExecMainStatus=2`, CPU 808ms, under
  `TimeoutStartSec=1200`. The registry probe printed that the local
  python image was used; the container still started. `:8321/health/lite`
  stayed authenticated with `database=up`. `GET /ai-cycle` returned 200.
  Not IB. Not a Turso platform outage. Not a publisher stall: no source
  `checked_at` gap.
- **Detection:** journal `collect.py: error: Backfill is bounded to twenty
  years per invocation` and `status=2/INVALIDARGUMENT`. `systemctl show`
  is `exit-code` / `NRestarts=0` with ExecMain under 2s. Localhost
  `GET /admin/logs?unit=radon-ai-cycle-backfill.service` shows the usage
  error. Journal is root-only (`User=root` via `radon-app-runtime`).
- **Discriminating check:** the usage line is that twenty-year bound, and
  ExecMain is about 1s with exit 2. A multi-minute exit 1 with
  `Publisher transport failed` is the EIA, NOAA, or deadline case. A gap
  of about 50s is `ai-cycle-backfill-eia-window-timeout`. A gap of a few
  seconds into `Per-run time budget exhausted` is
  `ai-cycle-backfill-deadline-transport-label`. A gap of about 600s is
  the address-walk case. `Observation persistence failed` is the insert
  case. `/ai-cycle` 503, or `database` not `up`, means Turso: stand down.
  `Result=signal` or exit 143 is deploy stop-clean. `/health/lite` down
  means API/IB, stand down. Do not `reset-failed` and start before this
  exemption is live: the same pinned start still exits 2.
- **Remediation (code):** a backfill that names the SEC history floor
  (`2006-12-31`) may run through yesterday. That start keeps the SEC
  checkpoint key stable. A start other than the floor still fails when
  the span exceeds 7305 days. After deploy, the next 05:30 UTC backfill
  (or one `radon unit restart radon-ai-cycle-backfill.service`) resumes
  from the checkpoint. Inserts are `INSERT OR IGNORE`.
- **Regression:**
  `scripts/tests/test_ai_cycle_collectors.py::test_scheduled_backfill_accepts_the_sec_floor_after_the_twenty_year_day_count`,
  `test_backfill_before_the_sec_floor_still_rejects_a_span_over_twenty_years`.
- **Code:** `scripts/ai_cycle/collect.py` (`backfill_span_exceeds_budget`).

---

## liquidcompute-ticker-snapshot-timeout

**`radon-liquidcompute.service` oneshot pages P1 `Result=timeout`
(`NRestarts=0`) when `--record` rebuilds the full AI-cycle snapshot
inside `TimeoutStartSec=180`.** Peak: 2026-09-25 07:36:40Z, page
`63159d4c84441ca6cab89350e01f73ba`. Timer next ~24h.

- **Mechanism:** the dedicated ticker unit calls
  `python -m scripts.ai_cycle.liquidcompute --record`. After the
  homepage upsert it hashed every file in `~/.radon/ai-cycle/raw`
  (`import_raw_archive`, 164MB / 1329 files) and called
  `persist_api_snapshot`, whose read deadline is 900s. The oneshot
  budget is 180s. ExecMain 07:33:40Z to 07:36:40Z, exactly
  `TimeoutStartSec`, `ExecMainStatus=15` (SIGTERM), CPU 15.672s.
  `Type=oneshot` has no `Restart=`. The five `liquidcompute_index`
  rows and observation ids 573563-573567 (asOf 2026-09-24,
  `fetched_at` 07:33:40Z) were already committed. Health was not:
  `service_health[liquidcompute]` stayed `ok` at 2026-09-24T07:34:21Z
  because `_write_health` runs after the scan. Yesterday's dedicated
  run finished (fetch 07:32:02Z, health 07:34:21Z). The 05:30Z backfill
  grew `ai_cycle_observations` to 572017 rows and pushed the same scan
  past 180s.
- **Detection:** `systemctl show radon-liquidcompute.service` →
  `Result=timeout`, `NRestarts=0`, ExecMainStart to InactiveEnter
  equal to `TimeoutStartSec`. No journal line is required: the index
  `fetched_at` matches ExecMainStart and the process is
  `code=killed, signal=TERM`.
- **Discriminating check:** Turso canary `SELECT 1` succeeds (41 ms at
  the page). `ai_cycle_api_snapshot.generated_at` is the earlier
  `radon-ai-cycle` finish (2026-09-25T07:23:42Z, that unit
  `Result=success` 07:18:58Z-07:23:43Z), and that payload already
  contains `liquidcompute` through 2026-09-24. Source status at
  07:20:38Z is `available`, `5 observations`. `:8321/health/lite` stays
  `auth_state=authenticated`. Canary fail too → Turso platform, stand
  down. `Result=signal` during a deploy stop is deploy-stop-clean, not
  this case. IB `/health/lite` down → API/IB, stand down. Do not
  `reset-failed` and start the unrepaired unit: the same two calls
  still exceed 180s.
- **Remediation (code):** dedicated `--record` persists the host-tagged
  ticker only, then writes the `liquidcompute` heartbeat. Raw-archive
  import and `persist_api_snapshot` stay on `radon-ai-cycle`
  (`TimeoutStartSec=1200`), which already collects this source. After
  deploy, the next 07:30 UTC timer recovers the unit. A restart before
  that deploy times out again.
- **Regression:**
  `scripts/tests/test_liquidcompute.py::test_dedicated_record_does_not_rescan_history_inside_the_unit_budget`.
- **Code:** `scripts/ai_cycle/liquidcompute.py` (`main`).

---

## trin-health-heartbeat-timeout

**`radon-trin.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on a Turso heartbeat timeout while the cycle added no new rows.** Peak:
2026-09-15 13:22Z, page `e7d4d053…`. Next timer (13:27) succeeded.

- **Mechanism:** pre-RTH 5-minute fire takes the no-new-samples path
  (`persist_result` line that only heartbeats). `record_service_health`
  uses bounded Hrana HTTP (`HRANA_TIMEOUT_S=4`). Concurrent
  `radon-knowledge` ingest (13:21:13–13:23:37) held Turso; the 4s read
  timed out; `HranaHttpError` was uncaught; `Type=oneshot` has no
  `Restart=`. Sibling `fetch_ivrank._write_db` and `service_cycle._record`
  already treat heartbeat as best-effort. Edge and `:8321/health/lite`
  stayed up; Python Turso canary 78 ms after the page.
- **Detection:** journal `HranaHttpError: TimeoutError: The read
  operation timed out` at `fetch_trin.persist_result` /
  `writer.record_service_health`; `systemctl show` → `exit-code` / `0`;
  ExecMainStart to InactiveEnter ≈ 4s (the hrana budget, not
  `TimeoutStartSec=240`); prior cycles that hour logged `no new samples
  or daily rows` and exited 0.
- **Discriminating check:** Turso canary `SELECT 1` succeeds from the
  same host; journal stack is the heartbeat, not sample/daily upsert;
  sibling oneshots (breadth, skew, knowledge) succeed in the same
  minute. Canary fail too → Turso platform, stand down. `Result=signal`
  is deploy stop-clean. IB `/health/lite` down → API/IB, stand down.
- **Remediation (code):** `_record_health` catches heartbeat failures,
  logs `[trin] service_health heartbeat failed`, writes the JSON
  fallback, exits 0. Sample/daily/snapshot upserts still raise. Do not
  restart-flap; next 5-minute timer recovers the unit. After deploy the
  same timer is enough.
- **Regression:**
  `test_trin_persist_no_rows.py::test_hrana_timeout_on_the_no_new_rows_heartbeat_does_not_fail_the_oneshot`,
  `test_main_exits_zero_when_the_no_new_rows_heartbeat_times_out`.
- **Code:** `scripts/fetch_trin.py` (`_record_health`).
- **Blast radius:** `fetch_hyad.persist_result` still calls
  `record_service_health` uncaught on the unchanged-day path.

---

## stale-market-data-freshness

**Market data stops being fresh while everything looks alive.**

- **(a) Relay stale-tick:** IB Gateway control plane alive, data plane dead (all
  `reqMktData` return nan). Ladder in `scripts/lib/staleDataMachine.js`: 45 s
  no-tick during RTH → resubscribe → K=3 reconnects → escalate. Escalation
  writes the `ib-realtime-relay` error row and the relay requests lock-held
  `POST /ib/restart`. A relay-only restart does not fix a gateway-side
  farm-down. Do not also `radon restart`: that stacks a 2FA push on a restart
  the relay already requested.
  [Relay recovery](ib-gateway-recovery.md#relay-recovery).
- **(a2) Held prior close, live last:** Day Chg or Today P&L flipped while last
  prices are still ticking. This is not mode (a). IB reports the prior close
  when a line opens, not when the day rolls. The relay re-requests lines opened
  before the latest close epoch on its stale-check timer. Epoch boundaries:
  [Prior-close rollover](../scripts/CLAUDE.md#prior-close-rollover-relay).
  - **Symptom:** Day Chg or Today P&L uses a close from two sessions back; last, bid, and ask are current.
  - **Prerequisites:** relay connected; the line was opened before the latest close epoch.
  - **Blast radius:** displayed Day Chg and Today P&L for lines held across that epoch. Not the broker book and not working orders.
  - **Safe diagnosis:** `journalctl -u radon-relay` contains `[close-rollover] re-requesting`. Do not print credentials. Do not open a second market-data socket.
  - **Stop conditions:** do not `radon restart`. Do not restart IB Gateway. Do not place, modify, or cancel an order to correct the display.
  - **Verification:** after that log line, the close matches a line opened in the current epoch.
  - **Rollback:** no operator rollback. The re-request is the recovery.
  - **Escalation:** if the re-request logged and the close is still two sessions back, treat it as a relay defect, not a Gateway farm-down. Do not stack a 2FA push.
- **(b) Heartbeat clobbers the error row (2026-06-18):** an `ok` tick heartbeat
  landing after an `error` escalation hid a dead data plane behind a green row
  whose own payload said `tick_age_secs: 195`. `decideHealthWrite()` now decides
  both from one snapshot; the anti-pattern to test for is `state=ok` while the
  row's own detail reports a stale tick age.
- **(c) False-positive staleness windows:** weekend/holiday/open-bell window bugs
  (`cd9f552c`, `75c65196`, `e7c6a538`). Rules: widen closed/extended windows to
  the longest legit quiet period; open-bell grace caps age at seconds-since-open;
  `health=None` (never written) is a deploy artifact, not a window bug; a `×N`
  latched daily handler means N watchdog cycles since latch, not N failures.
- **(d) Delayed, not stale:** the relay defaulted to `reqMarketDataType(4)`;
  prior close matches reference exactly but LAST lags; delayed tick fields 66-76.
  Fresh tick timestamps do NOT prove realtime.
- **(e) Idle / leftover farm-down false stale (2026-08-13):** zero
  subscriptions is healthy unless the IB socket is down. Leftover
  2103/2105/2108 must not silence the 60s idle heartbeat; drain and
  farm-OK-while-idle clear `lastFarmStateCode`. `evaluateRelayTick` uses the
  same `isStale` open-bell grace as other RTH_ONLY writers
  (`ib-realtime-relay`). A dead process or a latched error row is still
  `fresh=false`.
- **(f) UW daily quota silence (2026-08-14, `skew`):** the 1-minute RTH
  writer raised `UWRateLimitError` ("daily request limit of 40000")
  uncaught, wrote no `service_health` row, and paged stale after the 5m
  open window (14m silent at 15:45Z). Discriminating check: VPS
  `journalctl -u radon-skew` shows the daily-limit message and the
  timer is still firing. Not IB, not Turso. Fix: catch the daily cap,
  write `error` with `next_attempt_at` = 20:00 ET (UW reset), keep the
  last snapshot, persist a local embargo so later minutes do not call
  UW, and refresh the error heartbeat so `_check_stale` cannot re-page
  on `updated_at` age. Other 429s keep a 5-minute embargo.
  Regression: `test_skew.py::TestRunIncremental::test_uw_daily_quota_keeps_last_snapshot_and_embargoes_until_reset`.
  - **(f2) UW daily quota on a oneshot (`oi-changes`, 2026-08-14 20:00Z):**
    same 40k cap, but `fetch_oi_changes.py --market` printed the error and
    `sys.exit(1)`. `Type=oneshot` + NRestarts=0 → unit watchdog P1.
    Discriminating check: journal `FAILED (exit 1)` in the same second as
    the start line; `logs/oi_changes.err.log` has the daily-limit text.
    14:01Z the same day was OK. Not IB, not Turso. Fix: catch the daily
    cap on the market-wide path, write `error` with `next_attempt_at` =
    20:00 ET, persist `data/oi_changes_uw_embargo.json`, keep the last
    snapshot, exit 0 so the unit does not page. Ticker eval lookups still
    exit 1. A burst or admission-busy 429 on this oneshot is
    `oi-changes-admission-429-pages-p1`, not this daily-cap case.
    Regression: `test_fetch_oi_changes.py::test_market_uw_daily_quota_exits_zero_and_embargoes_until_reset`.
- **(g) data-refresh soft-fail silence (2026-08-28, `cri-scan`):**
  `radon-refresh.timer` runs `scripts.data_refresh` every 15m. `cri_scan.py`
  only heartbeats `service_health[cri-scan]` at successful completion. When
  the parent kills the child at the budget, no row is written; two consecutive
  kills freeze `updated_at` past the 35m open window and page stale
  (`silent for 43m`, page `441a4316…`, last ok 14:31Z, timeouts 14:45/15:00Z).
  Neighbouring cycles finished in 63-103s against the old 120s ceiling; IB
  pool stayed connected and vcg/gex completed in seconds. Discriminating
  check: journal `cri_scan.py timed out after Ns — keeping existing cri.json`
  with `Data refresh complete (cri: FAIL, …)` while `/health` `ib_pool` is
  connected. Not IB 2FA, not Turso. Fix: raise cri budget to 180s (still
  fits `TimeoutStartSec=480` with vcg/gex at 120s) and parent-heartbeat
  `error` + `next_attempt_at` on every soft-fail so `_check_stale` cannot
  page silence. Regression: `test_data_refresh.py::test_run_scan_timeout_heartbeats_cri_scan_error`,
  `test_cri_scan_budget_exceeds_observed_slow_path`.
  Two other `cri-scan` shapes live in the same file: a `ScanLockError`
  (`cannot open/flock scan lock …`) is a broken lock PATH, not contention —
  `data/` ownership drift after the lock moved into the bind mount. It
  heartbeats `error` and pages; the fix is `chown`, not a restart. And the
  flock LOSER serves `data/cri.json` marked `served_from_cache: true`, but
  refuses it past `LOSER_CACHE_MAX_AGE_S` (3 days) — beyond that the cache
  is a different market regime, not an answer.
- **Detection:** `GET /api/probe/freshness` (bearer `RADON_PROBE_FRESHNESS_TOKEN`,
  always 200) — `all_fresh: false` with the failing `checks` named; it is already
  market-state aware, so `all_fresh: null` off-hours is normal.
- **Registration contract:** a new scheduled writer lands in FOUR places:
  `web/lib/serviceHealthWindows.ts`, `scripts/watchdog/services.py`, the right
  watchdog bucket, and a heartbeat on every run INCLUDING skip paths.

---

## oi-changes-admission-429-pages-p1

**`radon-oi-changes.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after a market-path UW 429.** Peak: 2026-11-04 17:05Z, page
`4a285d2b1d422f4c5c8073aec86a1aec`. Alert text was the generic unit line
`systemd unit failed (Result=exit-code, NRestarts=0)`.

- **Mechanism:** the 14:00 / 17:00 / 20:00 UTC fires share the minute with
  `radon-garch` and the 5-minute UW writers. `fetch_oi_changes.py --market`
  waits 120s for admission. A burst 429 or `UW admission is busy` after that
  wait is not the daily-cap string, so `_handle_market_uw_limit` wrote the
  error heartbeat and `sys.exit(1)`. `Type=oneshot` has no `Restart=`. Exit 1
  does not retry before the next timer. It only pages. Governor text
  `UW provider quota is exhausted` took the same exit-1 path because it is
  not the HTTP sentence `daily request limit of 40000`.
- **Detection:** unit journal `OI-changes refresh FAILED (exit 1)` in the
  same minute as the timer; `logs/oi_changes.err.log` has `admission is busy`,
  `429`, or `quota is exhausted`. `service_health[oi-changes].last_attempt_finished_at`
  matches that fire. Success mirrors pass `finished_at=None` (the payload has
  no `scan_time`), so a later ok run clears `last_error` and moves
  `updated_at` without moving `finished_at`. `:8321/health/lite` stays up.
- **Discriminating check:** `finished_at` set on that fire means the rate-limit
  heartbeat ran (`UwEmbargo.record_error`). A generic exception prints
  `Error:` and exits 1 without stamping `finished_at`. Daily-cap text is
  case (f2) above and already exits 0. `Result=signal` is deploy stop-clean.
  If `/health/lite` is down too, stand down.
- **Remediation (code):** market-path `UWRateLimitError` exits 0, keeps the
  last snapshot, and heartbeats `error`. Daily-cap family (HTTP daily limit,
  quota exhausted, budget reserved) still arms `data/oi_changes_uw_embargo.json`
  until 20:00 ET. Burst and admission-busy do not arm it. Their
  `next_attempt_at` is 15 minutes after the next weekday 14:00 / 17:00 / 20:00
  UTC slot, so the hourly error bucket stays quiet until that fire. Ticker
  eval lookups still exit 1. Do not restart-flap. The next timer recovers
  the unit.
- **Regression:**
  `test_fetch_oi_changes.py::test_market_admission_busy_does_not_page_the_oneshot`,
  `test_market_transient_429_exits_zero_until_next_timer`,
  `test_market_provider_quota_exhausted_exits_zero_and_embargoes`,
  `test_market_non_rate_limit_error_still_exits_nonzero`.
- **Code:** `scripts/fetch_oi_changes.py` (`_handle_market_uw_limit`).

---

## gex-scan-missed-cycle-stale

**`gex-scan` pages P1 `stale` during RTH after one missed 15-minute
refresh, while the driver and the sibling scans stay quiet.** Peak:
2026-10-09 18:40Z, page `eeef09595a01893b4e31abd5cbda352e`. Alert text:
`silent for 23m (window 15m) market open`.

- **Mechanism:** `radon-refresh.timer` fires every 15 minutes and runs
  cri, then vcg, then `gex_scan.py --no-mq` last. gex heartbeats only
  when that child finishes. R-422 copied vcg-scan's 15-minute open
  window. vcg also has a 5-minute timer, so 15 minutes is three missed
  cycles there. gex has no timer of its own, so 15 minutes is zero
  missed cycles. `data-refresh` and `cri-scan` already use 35 minutes
  (two missed fires). At 18:16:14Z the 18:15 cycle logged
  `gex_scan.py complete`. The 18:30 cycle finished cri and vcg, logged
  `Running gex_scan.py` at 18:30:41Z, and took SIGTERM at 18:30:42Z
  (`ExecMainCode=2`, `ExecMainStatus=15`, `Result=success`). The green
  marker is 18:31:55Z, so this was deploy stop-clean, not a gex
  failure. The 18:40 intraday check saw a 23m46s old ok row and paged.
  The next timer was 18:45Z.
- **Detection:** journal `Running gex_scan.py` with no `gex_scan.py
  complete` on that fire; `systemctl show radon-refresh.service` has
  `ExecMainCode=2` / `ExecMainStatus=15` inside a minute of
  `/home/radon/.radon-last-green-deploy`. Neighbouring cycles log
  `Data refresh complete (cri: OK, vcg: OK, gex: OK)`. `:8321/health/lite`
  stays authenticated. That historical page named window 15m. A later
  page names the current open window, 35 minutes, which is two missed fires.
- **Discriminating check:** last ok gex line is one timer slot back,
  and the killed slot's cri and vcg lines completed. A gex `failed` /
  `timed out` line with an error heartbeat is a real scan failure
  (the soft-fail path already refreshes `updated_at`). `Result=signal`
  or exit 143 on the unit is `deploy-stop-clean-oneshot-signal` (a
  different page kind). Python Turso `SELECT 1` failing in the same
  minute is a platform outage: stand down. If `/health/lite` is down
  too, stand down.
- **Remediation (code):** gex-scan open window is 35 minutes, the same
  budget as `data-refresh`. One missed fire stays healthy. Two missed
  fires still page P1. Do not restart the gateway. Do not
  `reset-failed` the refresh unit when `Result=success`. The next
  timer rewrites the row.
- **Regression:**
  `scripts/tests/test_watchdog/test_gex_scan_missed_cycle.py`
  (`test_one_missed_refresh_cycle_does_not_page`,
  `test_two_missed_refresh_cycles_still_page_p1`,
  `test_gex_open_window_matches_the_15_minute_driver_not_vcg`),
  `web/tests/probe-freshness.test.ts` (one missed cycle fresh, the
  next not).
- **Code:** `scripts/watchdog/services.py`, `web/lib/serviceHealthWindows.ts`.

**Symptom:** `gex-scan` is stale during regular hours while the refresh driver and the sibling scans stayed quiet.
**Prerequisites:** read-only journal for `radon-refresh.service` and the `gex-scan` health row. Do not restart the Gateway to collect them.
**Blast radius:** gamma freshness only. Treating one missed fire as a failure restarts work the next timer rewrites. Ignoring two missed fires leaves the gamma row stale through the session.
**Diagnosis:** one missed 15-minute fire stays inside the 35 minute open window and does not page. Two missed fires still page. The 2026-10-09 page named window 15m because the window had been copied from `vcg-scan`.
**Stop:** do not restart the Gateway. Do not `reset-failed` `radon-refresh.service` when `Result=success`. If `/health/lite` is down, or a Turso `SELECT 1` fails in the same minute, stand down.
**Verification:** the next timer logs `gex_scan.py complete` and the ok row is inside the open window.
**Rollback:** the window lives in `scripts/watchdog/services.py` and `web/lib/serviceHealthWindows.ts`. Reverting those lines restores the false page on one missed fire.
**Escalation:** a gex `failed` or `timed out` line with an error heartbeat is a real scan failure. Give the operator that line and the sibling cri and vcg lines.

---

## menthorq-dashboard-session-expiry

### 2026-09-09: discriminate payload rejection before reminting

- **Observed:** `/options/exposure/SNDK` returned 503 in 2.95s with
  `Options exposure data is unavailable`. Session exchange and both gateway
  endpoints returned 200 for SNDK and SPX. The dashboard jar was current.
- **Mechanism:** live EOD cubes had `spot_price: null`, with 5,413 SNDK cells
  and 12,424 SPX cells. `_normalize` required a numeric positive spot and
  rejected the entire exposure cube. This was not a credential failure.
- **Discriminating check:** compare the sanitized FastAPI detail with direct
  session/gateway statuses, then run `_normalize` on the actual cube. Never
  log tokens, cookies, passwords or raw transport exceptions.
- **Fix:** preserve explicit null spot as a partial measurement. The table and
  PNG export show `SPOT UNAVAILABLE`, all strikes and no spot marker. Invalid
  non-null prices, mismatched symbols and malformed arrays remain errors.
- **Auth defenses tested separately:** durable Auth.js expiry governs ahead of
  ephemeral Cognito expiry; an ambient token rejected by either data endpoint
  gets one recovery attempt; both legs are refetched. Explicit tokens remain
  caller-owned. Process-local serialized resolution bounds concurrent cold
  logins. Jar revision/config changes bypass the prior failure's embargo, so
  an atomic remint no longer requires an API restart. Session writes use
  private atomic replacement; browser/storage faults retain their own types.
- **Budgets:** auth queue, session exchange, login and retry share 40 seconds;
  each data call uses the remaining 45-second request allowance. These bound
  admission/per-operation waits, not an absolute OS/DNS/cleanup wall time.
  Do not widen the 50-second proxy to hide auth failures.
- **Regression:** `scripts/tests/test_menthorq_auth_recovery.py`,
  `scripts/tests/test_menthorq_dashboard_client.py`,
  `scripts/api/tests/test_options_exposure.py`,
  `web/tests/options-exposure-{transform,panel,missing-spot-export}.test.*`,
  `web/e2e/options-exposure.spec.ts`.
- **Availability limit:** no software retry can guarantee fresh third-party
  data through provider outages, account revocation or interactive challenges.
  Do not substitute another provider's GEX or invent a spot price.

**A third-party session died and nothing noticed for 11 days.** 2026-08-07, P2.

- **Mechanism:** `/options/net-gex` → `/api/options/exposure` → FastAPI
  `/options/exposure/{symbol}` → `MenthorQDashboardClient`. Its dedicated
  Playwright cookie jar
  (`data/menthorq_dashboard/menthorq_dashboard_storage_state.json`) had a
  `cognito` cookie that expired 2026-07-27 while the `authjs.session-token`
  cookies stayed valid to 08-26 — so the jar *looked* healthy. Every request
  then launched chromium twice (stale-jar read, then re-login) before 503ing
  after ~28 s. Symbol-independent: SPY failed identically.
- **Detection:** UI sits on "SAMPLING OPTIONS EXPOSURE" (that is the pending
  state, not a hang — it flips to MEASUREMENT FAULT after the proxy timeout);
  FastAPI logs `503 "Options exposure authentication is unavailable"`.
- **Why no test caught it:** every exposure test mocks the provider — by
  construction they cannot see an expired live credential. `cta-sync` kept
  working throughout (separate jar, separate login), proving creds/host/WAF
  were fine and isolating it to the dashboard jar.
- **OIDC consent is not a stand-down:** MenthorQ's WordPress→Cognito
  redirect keeps `client_id=aws_cognito_client_id` in the query and stays
  on `wp-login.php` with an **Authorize** submit (`input[name=authorize]`).
  Headless used to wait for `dashboard.menthorq.io` and time out. Click
  Authorize, then wait for landing. Regression:
  `test_menthorq_dashboard_bootstrap.py::test_clicks_oidc_authorize_consent_before_waiting_for_the_dashboard`
  (`d2d595e7`). A headed browser on that consent page is a valid remint,
  not proof the chain is unfixable.
- **Standing defense:** `menthorq-session` daily writer
  (`scripts/monitor_daemon/handlers/menthorq_session_check.py`) reads the
  jar's own auth-cookie expiries — no browser, no network — and publishes a
  `service_health` row so the daily watchdog bucket pages. Warns at ≤3 days.
  Registered in all four places (TS windows, Python SCHEDULED_SERVICES, daily
  bucket, daemon). `_storage_state_expired()` also short-circuits the client
  so a provably dead jar fails in milliseconds instead of ~28 s.
- **Lesson:** on-demand third-party integrations need a credential-liveness
  monitor exactly like `flex-token-check`. Mocked unit tests prove code
  behavior; only a live monitor proves the credential still works.
- **2026-08-20 recurrence, different operator-visible failure (HTTP 504):**
  `menthorq-session` stayed ok (authjs cookies not expired) while
  `menthorq-login-probe` latched error at 06:03Z after ~65s:
  `Options exposure authentication is unavailable`. The probe's 90s
  read timeout can see FastAPI's 503. Next.js `OPTIONS_PROXY_TIMEOUT_MS`
  is 50s and `DEFAULT_LOGIN_TIMEOUT_SECONDS` was 60s, so `/options/net-gex`
  504'd (MEASUREMENT FAULT) before the 503 arrived. `_storage_state_expired`
  does not fire on a live-looking unspendable jar, so every Retry relaunched
  chromium then the 60s bootstrap. Fix: cap request-path login at 25s
  (`REQUEST_PATH_AUTH_BUDGET_SECONDS` 40s, still under the 50s proxy) and a
  process-wide 300s auth-failure embargo so a new FastAPI client per request
  cannot re-pay the budget. First call still bootstraps (self-heal).
  Discriminating check: probe 503 in ~60s + session ok + UI 504 in 50s.
  The 503 body names the case: `authentication embargoed after a recent
  failure` is the deliberate 300s backoff (transient, no remint needed);
  `authentication is unavailable` is a broken credential chain.
  Timeout/embargo stop the 504; they do not restore the ladder. Remint is
  the Authorize click (or a headed export of the jar to
  `data/menthorq_dashboard/menthorq_dashboard_storage_state.json` on the
  VPS, then restart `radon-api` to clear the 300s embargo). Regression:
  `test_menthorq_dashboard_client.py::test_request_path_auth_budget_fits_inside_next_proxy`
  and `TestAuthFailureEmbargo`.
- **2026-08-20 remint (headed Chrome):** VPS headless filled WordPress then
  timed out on `wp-login.php?client_id=aws_cognito_client_id`. Chrome Debug
  was already on OIDC consent ("Do you want to log in to Quin By MenthorQ").
  Click Authorize → `dashboard.menthorq.io/en/options/exposure`. Export
  cookies to the dashboard jar (mode 0600), install on the VPS, restart
  `radon-api`. Live check: `GET /options/exposure/GLD?frequency=eod` 200
  with `complete: true`. CTA jar (`data/menthorq_cache/`) is a different
  login; do not copy it over the dashboard jar.

---

## cri-query-plan-read-stall

**A query-plan regression that impersonated a network outage.** 2026-07-12.

- **Mechanism:** latest-CRI query `ORDER BY taken_at DESC LIMIT 1` had no
  matching index → SQLite scanned 14,924 rows of ~47 KB payloads → 6.8–7.6 s
  reads → the 3 s caller deadlines expired first, reset the shared client, and
  produced collateral failures across unrelated routes.
- **Fix (`ea24c66c`):** `ORDER BY date DESC, taken_at DESC` to use
  `idx_cri_latest`; after: p50 8.3 ms. Also `DB_TRANSPORT_TIMEOUT_MS=2750` and
  keepalive relaxed 3 s → 30 s.
- **Diagnosis order for recurrence:** (1) EXPLAIN QUERY PLAN the exact hot SQL in
  production; (2) measure fresh `SELECT 1` reads from the VPS to separate
  provider latency from query cost; (3) inspect pool running/queued before
  blaming saturation; (4) confirm `nextjs-db-read` refreshes after deploy.
- **Related class:** Turso Hrana I/O bounding (three incidents in one week) —
  signature `upstream forward failed` 502s / `stream not found`. Rules in
  `scripts/CLAUDE.md` §Turso Hrana I/O Bounding.

---

## ib-gateway-wedge

**IB Gateway wedge classes** (full state machine: `docs/ib-gateway-recovery.md`).

- **JVM/API-listener wedge:** `auth_state=authenticated` + `port_listening=true`
  BUT `upstream_dead=true`; socat floods "Connection reset by peer". The 15×
  restart loop happened because the watchdog misread `upstream_dead` as
  awaiting-2FA. Rule (`6af999d`): `upstream_dead=true` is ALWAYS api-hang (one
  bounded restart); stuck-2FA recovery requires `upstream_dead=false`; ≤2
  stuck-2FA restarts/hour.
- **2FA push stacking:** stacked pushes reject all approvals; every restart path
  goes through `ib_2fa_lock.py` (`/var/lib/radon/ib-lease/ib-2fa-push-lock.json`). Use the
  lock-held `POST /ib/restart`, never a raw `radon restart` alongside the
  watchdog.
- **False awaiting-2FA after deploy:** fresh radon-api reports `awaiting_2fa` for
  ~10-20 s during pool warmup; suppressed when `ActiveEnterTimestamp` < 180 s.
- **Stuck pool after 2FA:** pool clients `connected=false` with empty
  managed_accounts while a throwaway-clientId probe succeeds → level-triggered
  `recover_stuck_pool` restarts radon-api only (`46ba1e1`).
- **Pager hygiene:** tag Pushover emergencies + `cancel_by_tag` on recovery
  (`660cda91`); one page per condition-transition (`0286a396`).
- **Weekend clean exit → false "edge unhealthy" (2026-08-09):** IBKR's weekend
  session shutdown exits the gateway container cleanly (`Exited (0)`, "IBC
  returned exit status 0", JTS ShutdownTask in `docker logs`); IBC auto-restart
  is disabled by doctrine and the ib-watchdog freezes restarts off-hours, so
  the gateway stays down until the quiet window lifts or an operator restarts
  it. Discriminating check: `docker ps -a` Exited(0) + market closed + public
  edge serving 2xx fast → NOT an edge outage. The health aggregate now reports
  this as `overall_state="degraded"` (ok=false) instead of "down", and the
  off-box prober writes `ok=1, detail=edge_ok:aggregate_degraded` — the broker
  dependency alerts through on-box paths only. Operational recovery: the unit
  is a RemainAfterExit oneshot, so `systemctl start` is a NO-OP while it shows
  active(exited) — use `systemctl restart radon-ib-gateway.service` (or the
  admin panel), then approve the 2FA push. Regression tests:
  `test_health_service.py::TestStatusResponse::test_gateway_only_down_degrades_instead_of_down`,
  `test_health_probe.py::TestClassifyProbes::test_schema_v2_degraded_keeps_edge_ok`.
- **Weekend dwell escalation → false `aggregate_down` (2026-08-30, page
  `a45d6410`):** R-382 applied the 900s sidecar dwell to every
  `DEPENDENCY_UNIT`, including `radon-ib-gateway`. Weekend clean-exit
  (`inactive`/`dead`, `Result=success` at 20:28Z) plus a 21:41 deploy
  that reset healthd's in-process dwell: at t+15m the aggregate flipped
  `degraded` → `down` and off-box paged P1 while ping and `/sign-in`
  stayed 200 and api/relay/nextjs stayed `up`. Discriminating check:
  market closed + serving path up + gateway `Result=success` +
  `ConnectionRefusedError` → stay `degraded`. Dwell still escalates
  newsfeed/monitor. Regression:
  `test_rel135_dependency_dwell.py::test_broker_weekend_clean_exit_does_not_escalate_past_dwell`.
- **Weekend vol-cone "outage" banner (2026-08-31, `e7323e4e`):** `/api/vol-cone`
  carried a private 48h `MAX_AGE_MS` while both vol-cone writers are Mon-Fri
  only, so from Sunday ~20:45 UTC Friday's healthy EOD snapshot collapsed to
  `missing:true` and the tab rendered the R-245 outage banner; the watchdog's
  own `vol-cone` window still read the writer as `ok`. Discriminating check:
  newest `scan_snapshots` row for `vol-cone` is Friday 20:45 UTC and
  `service_health` `vol-cone` is `ok` → not an outage. Fix pattern (R-450):
  the route shares `getFreshnessWindowMs("vol-cone", "closed")` (4d) with the
  watchdog catalog; a session-gated writer never gets a route-private budget.
  Regression: `web/tests/vol-cone-api.test.ts` "serves a weekend-aged snapshot
  (60h) instead of collapsing to missing".
- **Weekend deploy → false `status_http_502` P1 (2026-08-29, page
  `d98c3364`):** off-box sampled `/edge-health/status` HTTP 502 at
  16:45Z while user_path + freshness stayed green; deploy runners were
  active 16:42–16:52 (healthd restart collateral). Aggregate was
  `degraded` (IB weekend clean-exit). Deploy-window 5xx suppression
  required `_local_aggregate_is_healthy` (`overall_state=up`), so the
  weekend degraded state re-armed P1. Discriminating check: probe
  history `status_http_502` with sibling user_path/freshness ok +
  deploy-runner mtime inside the sample window + local serving path
  up (api/relay/nextjs) → suppress, do not restart. Fix: suppression
  now uses `_local_aggregate_serving_path_ok` (up OR dependency-only
  degraded). Regression:
  `test_deploy_window_5xx_with_dependency_only_degraded_is_suppressed`.
- **Sidecar unit flap → false "edge unhealthy" (2026-08-29, page
  `0b7726f8`):** `radon-newsfeed.service` Restart=always flaps
  (`NRestarts` in the dozens; `InactiveEnterTimestamp` within the same
  minute as the page) while api/relay/nextjs stay up. Newsfeed and monitor
  were counted as serving-path units, so the aggregate went `down`, the
  off-box row wrote `aggregate_down`, and continuous paged P1 edge
  unhealthy alongside the correct newsfeed unit page. Discriminating
  check: `https://app.radon.run/edge-health/ping` 200 + `/sign-in` 200 +
  `:8330/status` probes for api/relay/nextjs `up` + only
  `radon-newsfeed.service` / `radon-monitor.service` downish → NOT an edge
  outage. Those units are now `DEPENDENCY_UNITS` (degraded, not down);
  on-box continuous still pages the sidecar itself. Regression:
  `test_newsfeed_only_unit_down_degrades_instead_of_down`,
  `test_monitor_only_unit_down_degrades_instead_of_down`,
  `test_newsfeed_unit_down_payload_keeps_edge_ok`.
- **Sidecar activating → false aggregate_down (2026-08-29, page
  `344f0592`):** same newsfeed Restart=always storm (NRestarts=105,
  InactiveEnter 06:49:29Z) but sampled in `activating` ("starting"),
  not `down`. 35071d85 only reclassified sidecar *down*; the starting
  check still scanned every unit, so the aggregate stayed `starting`
  and the off-box probe mapped that to `aggregate_down` while
  api/relay/nextjs and the public edge (`/edge-health/ping` 200,
  `/sign-in` 200) stayed up. Sidecar-only starting is now `degraded`
  (same as sidecar down). Serving-path starting stays `starting`.
  Local watchdog recovery from a stale off-box `aggregate_down` now
  accepts schema-v2 `degraded` as well as `up`. Regression:
  `test_newsfeed_only_unit_starting_degrades_instead_of_starting`,
  `test_monitor_only_unit_starting_degrades_instead_of_starting`,
  `test_nextjs_unit_starting_stays_starting`,
  `test_newsfeed_unit_starting_payload_keeps_edge_ok`,
  `test_local_degraded_aggregate_clears_fresh_aggregate_down`.
- **App-host remote broker down → false `aggregate_down` (2026-09-15,
  page `3a6de316`):** REL-243 expired the app-role gateway exclusion
  whenever nested `radon-api:broker` was not up past the 900s dwell,
  including a true app host whose local unit is `UnitFileState=disabled`
  `Result=success` (absent since the 2026-08-30 two-host split). Tuesday
  19:50 ET is still inside the 04:00-20:00 EXT window, so dwell then
  collapsed the aggregate to `down`. Off-box paged P1 while ping and
  `/sign-in` stayed 200 and api/relay/nextjs stayed `up`. Nested broker
  unreachable is already `radon-api:broker` (degraded). Discriminating
  check: `host_role=app` + local gateway `Result=success` + serving path
  up + `role_suppression_expired=true` → stay `degraded`, keep
  `not_applicable`. A local crash (`Result=exit-code`) still expires
  and pages. Do not restart the disabled app-host unit (2FA).
  Regression:
  `test_rel243_role_suppression_precondition.py::test_true_app_host_clean_absent_gateway_stays_degraded_when_broker_is_down`.

---

## newsfeed-container-playwright-missing

**`radon-newsfeed.service` crash-loops `Result=exit-code` after the
container cutover because Chromium is not at the path Playwright
expects.** Peak: 2026-08-29 08:45Z, page `3e952746…`, NRestarts=21.

- **Mechanism:** the runtime-container drop-in `docker run`s
  `node scripts/newsfeed/index.js` from the node image. Image ENV is
  `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`. `Dockerfile.node` ran
  `bun x playwright install` from WORKDIR `web/`, which is not the
  repo-root `playwright@1.59.1` the scraper imports
  (`scripts/newsfeed/browser.js`). Runtime launch looked up
  `/ms-playwright/chromium_headless_shell-1217/...` and threw
  `Executable doesn't exist`. `runForever` exits after 3 consecutive
  cycle failures; `Restart=on-failure` / `RestartSec=30` loops every
  ~5 min and never hits `StartLimitBurst=5`. Host cache already had
  revision 1217 at `/home/radon/.cache/ms-playwright`. Sibling app
  units stayed `NRestarts=0`. Edge and `:8321/health/lite` stayed up.
- **Detection:** unit `NRestarts` climbing, `SubState=auto-restart` in
  two consecutive watchdog cycles; Turso `newsfeed-scraper` error
  `newsfeed pre-cycle failure: browserType.launch: Executable doesn't
  exist at /ms-playwright/chromium_headless_shell-1217/...`;
  `posts.json` frozen at the last host-runtime cycle.
- **Discriminating check:** health row names `/ms-playwright` and
  `Executable doesn't exist`; host
  `~/.cache/ms-playwright/chromium_headless_shell-1217` is present;
  `/health/lite` authenticated. `Result=signal` is deploy stop-clean.
  A themarketear `page.goto` timeout is a different class (cycle
  error, not launch). If `/health/lite` is down too → API/IB, stand
  down.
- **Remediation (code):** wrapper bind-mounts the host Playwright
  cache onto `/ms-playwright` and overlays `scripts/newsfeed` from the
  live checkout so `--no-sandbox` applies before the next image.
  Dockerfile installs via `./node_modules/.bin/playwright` from
  `/home/radon/radon`. After deploy, `refresh-control-plane` updates
  the wrapper; the unit picks up the mount on the next RestartSec.
- **Regression:**
  `test_app_runtime.py::test_run_newsfeed_mounts_host_playwright_browsers`,
  `test_app_images.py::TestNodeImage::test_playwright_install_uses_repo_root_binary`,
  `web/tests/newsfeed-scraper.test.ts` (`launches chromium without a
  sandbox when PLAYWRIGHT_CHROMIUM_SANDBOX=0`).
- **Code:** `cloud/scripts/radon-app-runtime.sh`,
  `docker/app/Dockerfile.node`, `scripts/newsfeed/browser.js`.

---

## portfolio-sync-unit-502

**`radon-portfolio-sync.service` oneshot pages P1 on a single transient 502
while FastAPI and IB are up.** Peak: 2026-08-14 17:00:00Z, RTH, exit 22.

- **Mechanism:** the every-minute wrapper POSTs `/portfolio/sync`. FastAPI
  caps concurrent `run_script` at 4. Top-of-hour scanners (theta, vcg,
  regime, strength, breadth, gex, cri) claim the slots first. The next
  claim returns `Subprocess capacity exhausted` with no journal line;
  `/portfolio/sync` maps that to HTTP 502 instantly (`/health` stays 200).
  `curl -f` exits 22. The wrapper only retried curl exit 7 (connection
  refused), so the oneshot failed and the unit watchdog paged. NRestarts=0
  is normal for `Type=oneshot`.
- **Discriminating check:** journal `POST /portfolio/sync` 502 in the same
  second as the POST, `/health` 200, no `radon.subprocess WARNING Script
  ib_sync.py failed`, other :00 scans 200 a few seconds later. Curl err
  `The requested URL returned error: 502`. A real IB miss logs a
  subprocess warning and takes ~6–10 s. Deploy `stop-clean` is a different
  class (API inactive, exit 7 after retries).
- **Remediation:** retry HTTP 502/503 with the same bounded budget as exit
  7 (`scripts/run_portfolio_refresh.sh`). Log the slot-cap reject so the
  next page is diagnosable. Persistent 502 still fails the unit.
- **Regression:** `test_run_portfolio_refresh_retry.py::TestDeployWindowRetry::test_http_502_then_ok_retries`,
  `test_http_503_then_ok_retries`, `test_http_400_does_not_retry`,
  `test_persistent_502_still_fails_with_exit_22`;
  `test_route_abuse_controls.py::test_subprocess_budget_logs_exhaustion`.

---

## portfolio-sync-miss-stale

**`portfolio-sync` pages P1 `kind=stale` during the open session when
`POST /portfolio/sync` fails before `service_cycle` and nothing heartbeats.**
Peak: 2026-10-14 16:10Z, page `1e269d9f…`, 15m silent (window 10m) while
market open.

- **Mechanism:** `radon-portfolio-sync.timer` runs
  `scripts/run_portfolio_refresh.sh`, which POSTs `/portfolio/sync`.
  `service_cycle("portfolio-sync")` lives inside `ib_sync.save_portfolio`.
  A 502 from cooldown, a script miss, or capacity shed never enters that
  block, so `service_health` stays `state=ok` and `updated_at` freezes.
  The wrapper retries HTTP 502/503 (see `portfolio-sync-unit-502`) and
  still exits 22 when every attempt fails. Two watchdog cycles later the
  10-minute open window pages silence. `/health` stays authenticated.
  Sibling IB writers (orders-sync, fill-monitor, relay) stay fresh, so
  grouping does not fire.
- **Discriminating check:** only `portfolio-sync` stale; `/health/lite`
  authenticated; orders-sync and the other intraday names fresh; user
  journal `FastAPI transient (curl=22 http=502)` then
  `Portfolio refresh FAILED (exit 22)` once a minute; snapshot gap in
  `portfolio_snapshots.taken_at`. An instant 502 with no script warning
  is `portfolio-sync-unit-502` (capacity). `Result=signal` is deploy
  stop-clean. `auth_state` `awaiting_2fa` or `unreachable`, or two or
  more IB services stale together, is `ib-gateway-grouped`. Turso
  platform failure takes the siblings down too.
- **Remediation (code):** on `POST /portfolio/sync` failure, heartbeat
  `error` (never `ok`) when the gateway probe is up and auth is not
  `awaiting_2fa` or `unreachable`, so `_check_stale` cannot page silence
  and the error bucket names the scrubbed miss. Gateway down,
  `upstream_dead`, 2FA, and unreachable stay silent so grouping can
  still page stale. Do not restart the gateway for this page.
- **Regression:**
  `scripts/api/tests/test_portfolio_sync_miss_heartbeat.py::test_portfolio_sync_miss_heartbeats_error_when_gateway_up`,
  `test_portfolio_sync_miss_stays_silent_when_grouping_should_page`,
  `test_portfolio_sync_probe_failure_still_heartbeats`,
  `test_portfolio_sync_success_does_not_stamp_error`.
- **Code:** `scripts/api/server.py` (`portfolio_sync`,
  `_heartbeat_portfolio_sync_miss`).

---

## demo-mirror-scan-snapshots-502

**`radon-demo-mirror.service` oneshot pages P1 `Result=exit-code` on a single
transient Turso HTTP 502 reading `scan_snapshots`.** Peak: 2026-08-21
21:45:00Z, page `ba86fe0a…`.

- **Mechanism:** weekday 21:45 UTC oneshot mirrors market-analytics tables
  prod → demo. The `scan_snapshots` per-service window
  (`ROW_NUMBER() OVER (PARTITION BY service …)`) is the slowest source read
  (~30 s on a healthy host). A single Turso `SERVER_ERROR: … HTTP status 502`
  during that read was logged as `SKIP scan_snapshots` and treated as a
  required-table failure; sibling tables (scanner, gex, cri, breadth, …)
  mirrored fine in the same run. `NRestarts=0` is normal for `Type=oneshot`.
  Edge and `:8321/health/lite` stayed up; Turso canary / other table reads
  succeeded — not a platform outage.
- **Discriminating check:** journal
  `SKIP scan_snapshots (source read failed: SERVER_ERROR: Server returned
  HTTP status 502)` then `FAILED: required table failures: scan_snapshots`;
  other `[mirror] <table>: N row(s)` lines in the same run; canary
  `SELECT count(*) FROM scan_snapshots` succeeds from the same host.
  Deploy stop-clean is `Result=signal`. Full-DB canary failure → Turso
  platform; stand down.
- **Remediation (code):** bounded retries on transient Turso source/dest
  errors (`MIRROR_MAX_ATTEMPTS`, default 3), same class as the newsfeed
  demo mirror. Persistent 502 still fails the unit. Do not restart-flap.
  The timer fires every day at 21:45 UTC and retries at 23:30 UTC, weekends
  included. After the fix deploys, one `radon unit restart
  radon-demo-mirror.service`. A bare name exits 2.
- **Regression:** `scripts/lib/demoMirrorReliability.test.js` market suite
  (`retries a transient scan_snapshots source 502 then mirrors`,
  `still fails the unit when scan_snapshots 502 persists past the budget`,
  `does not retry non-transient SQL errors`);
  `test_demo_seed_guard.py::test_market_mirror_retries_transient_turso_502`.
- **Code:** `scripts/db/mirror_market_snapshots_to_demo.js`
  (`isTransientTursoError`, `runMarketMirror`).

---

## media-backup-b2-connection-closed

**`radon-media-backup.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) on a single B2 `ConnectionClosedError` during PUT.** Peak:
2026-08-29 10:17Z, page `02ccb70e…`.

- **Mechanism:** daily 10:15 UTC oneshot walks `/var/lib/radon/media` and
  uploads size-new files to B2 prefix `media/`. `_s3_client` had no botocore
  timeouts or retries (unlike `db_backup.py` on the same bucket). One
  `ConnectionClosedError` on PUT of a single PNG aborted the loop; remaining
  planned files were never attempted. `Type=oneshot` has no `Restart=`, so
  `NRestarts=0` until the next calendar fire (~24h). Unit watchdog pages P1.
  Same-host `radon-db-backup` had already uploaded 31 dumps to that bucket
  ~1h earlier; credentials exist. Not fail-closed (missing `RADON_ARCHIVE_S3_*`).
- **Detection:** journal
  `media-backup failed: ConnectionClosedError: Connection was closed before
  we received a valid response from endpoint URL:
  "https://s3.us-west-004.backblazeb2.com/radon-archive/media/<file>.png"`;
  `systemctl show … -p Result,NRestarts` → `exit-code` / `0`; ExecMainStart
  to InactiveEnter is a few seconds. Edge and `:8321/health/lite` stay up.
  Prior nights `ok: true` with `uploaded` in the dozens.
- **Discriminating check:** `ConnectionClosedError` / `connection was closed`
  on a PUT URL under `media/` (this case). Fail-closed missing-creds text is
  ops (secret). `Result=signal` is deploy stop-clean. If `/health/lite` is
  down too → API, stand down. B2 platform outage (every object, db-backup
  also red) → stand down.
- **Remediation (code):** botocore `Config` with
  `connect_timeout=30` / `read_timeout=300` / `retries max_attempts=3 mode=standard`
  plus application-level retry on transient transport errors so an injected
  client (and a client whose retries are already spent) still retries the
  file and continues the rest of the plan. Persistent closed-connection
  still exits 1. Do not restart-flap; next timer (10:15 UTC) or one
  `radon unit restart radon-media-backup.service` after the fix deploys. Unit is
  not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `cloud/tests/test_media_backup.py::TestTransientB2UploadRetry`
  (`test_connection_closed_on_first_png_retries_and_uploads_the_rest`,
  `test_persistent_connection_closed_still_fails_the_unit`,
  `test_non_transient_upload_error_is_not_retried`,
  `test_s3_client_uses_bounded_standard_retries`).
- **Code:** `cloud/scripts/media_backup.py`
  (`_s3_client`, `call_s3_with_retry`, `is_transient_s3_error`, `upload_file`).

---

## db-backup-b2-connection-closed

**`radon-db-backup.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) on a single B2 `ConnectionClosedError` during PUT of a
~576 MB dump.** Peak: 2026-08-29 20:35Z, page `29c8a560…`. Recurred
20:28Z and 20:34Z; a third start at 20:41Z uploaded 3/3.

- **Mechanism:** daily 09:00 UTC oneshot dumps Turso then uploads
  missing `*.sql.gz` to B2 prefix `db_backups/`. `_s3_client` already
  had botocore `Config` retries (`max_attempts=3`). `sync_offbox`
  called `upload_file` once with no application-level retry, so a
  spent-retry `ConnectionClosedError` on a 576 MB multipart PUT aborted
  the off-box leg. Local gzip had already landed. `Type=oneshot` has no
  `Restart=`, so `NRestarts=0` until the next calendar fire (~12h at
  page time). Unit watchdog pages P1. Credentials exist; later same-hour
  run uploaded three dumps. Not fail-closed (missing `RADON_ARCHIVE_S3_*`).
- **Detection:** journal
  `db-backup: dumped 100 tables / …; b2 FAILED: ConnectionClosedError:
  Connection was closed before we received a valid response from
  endpoint URL: "https://s3.us-west-004.backblazeb2.com/radon-archive/db_bac…"`
  then `service_health row written: db-backup = error`;
  `systemctl show … -p Result,NRestarts` → `exit-code` / `0`. Edge and
  `:8321/health/lite` stay up.
- **Discriminating check:** `ConnectionClosedError` / `connection was
  closed` on a PUT URL under `db_backups/` (this case) after a dump line
  with table/row counts. Fail-closed missing-creds text is ops (secret).
  `Result=signal` is deploy stop-clean. If `/health/lite` is down too →
  API, stand down. B2 platform outage (every object, media-backup also
  red) → stand down.
- **Remediation (code):** application-level retry on transient transport
  errors around LIST / PUT / HEAD / DELETE so an injected client (and a
  client whose botocore retries are already spent) still retries the
  dump and continues the rest of the plan. Persistent closed-connection
  still exits 1. Local dump remains the critical path. Do not
  restart-flap; next timer (09:00 UTC) or one
  `radon unit restart radon-db-backup.service` after the fix deploys. Unit is
  not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `cloud/tests/test_db_backup_offbox.py::TestTransientB2UploadRetry`
  (`test_connection_closed_on_first_dump_retries_and_uploads_the_rest`,
  `test_persistent_connection_closed_still_fails_the_unit`,
  `test_non_transient_upload_error_is_not_retried`).
- **Code:** `cloud/scripts/db_backup.py`
  (`call_s3_with_retry`, `is_transient_s3_error`, `sync_offbox`).

---

## db-backup-hrana-stream-not-found

**`radon-db-backup.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when Turso 404s the Hrana stream mid-dump.** Peak:
2026-09-28 09:21:56Z, page `4076d7d9…`.

- **Mechanism:** daily 09:00 UTC oneshot reads every user table through
  one `get_db()` singleton (`BEGIN` held for the whole dump). After
  about 10 minutes Turso answers `stream not found: b4866f02:2ef17`
  on the next page. This run died on the page after
  `research_post_sources` (`ai_cycle_observations`, 648071 rows).
  Fetched rows stayed in the `.tmp` and were not promoted.
  `Type=oneshot` has no `Restart=`, so `NRestarts=0`. Yesterday's run
  finished that table (625406 rows in 129.9s) and uploaded. Not the
  B2 case (that journal says `b2 FAILED: ConnectionClosedError` after
  `dumped N tables`). Not a platform outage: `SELECT 1` from this host
  succeeded, `/health/lite` stayed authenticated, and the only fresh
  `service_health` error was `db-backup`.
- **Detection:** journal `backup failed: ValueError: Hrana: ... status=404
  ... stream not found` after per-table `name: N rows` lines and no
  `db-backup: dumped` summary. `systemctl show` is `exit-code` / `0`.
  Edge and `:8321/health/lite` stay up.
- **Discriminating check:** canary `SELECT 1` succeeds and the journal
  shows a partial table list then the 404. `b2 FAILED` is
  `db-backup-b2-connection-closed`. Missing `RADON_ARCHIVE_S3_*` is
  ops (secret). Canary fails too: Turso platform, stand down.
  `Result=signal` is deploy stop-clean. A deploy may replay this
  oneshot; the replay's `exit-code` is this case, not the signal.
  If `/health/lite` is down too: API, stand down.
- **Remediation (code):** on `stream not found` or `upstream forward
  failed`, `reset_connection()` and resume the same `rowid` cursor on
  a fresh connection. Three tries per page, budget resets after a
  successful page, so a 20-25 min dump can outlive one stream.
  Emitted rows are not replayed. A persistent 404 still exits 1.
  Do not restart-flap; next timer (09:00 UTC) or one
  `radon unit restart radon-db-backup.service` after the fix deploys.
  Unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `cloud/tests/test_db_backup.py::TestTransientHranaStreamRetry`
  (`test_stream_not_found_mid_table_resumes_on_a_fresh_connection`,
  `test_later_pages_get_a_fresh_attempt_budget`,
  `test_persistent_stream_not_found_still_fails_without_replaying_rows`,
  `test_non_transient_page_error_is_not_retried`,
  `test_run_backup_resumes_through_reopen_cloud_db`);
  `test_reopen_cloud_db_resets_the_singleton_before_connecting`.
- **Code:** `cloud/scripts/db_backup.py`
  (`is_transient_db_error`, `iter_table_rows`, `_reopen_cloud_db`).

---

## demo-mirror-schema-lag

**`radon-demo-mirror.service` oneshot pages P1 `Result=exit-code` with
`no such table` on a newly mirrored market table.** Peak: 2026-08-26
21:46:08Z, page `01b4bac1…`.

- **Mechanism:** weekday 21:45 UTC oneshot mirrors market-analytics tables
  prod → demo. Prod schema advances via `radon-api` `ExecStartPre=migrate.py`.
  The demo Turso is a separate DB and was never on that path, so it stayed at
  `schema_migrations` max=26 while prod reached 57. Commit `3b2945b7` added
  `equibles_13f_snapshots` + `equibles_filing_forensics` to `PER_KEY`; the
  dest write failed with `SQLITE_UNKNOWN: no such table`, sibling tables
  (scanner, gex, cri, breadth, …) mirrored fine, unit exited 1 /
  `NRestarts=0`. Edge and `:8321/health/lite` stayed up — not a Turso
  platform outage.
- **Discriminating check:** journal
  `FAIL equibles_* (dest write failed: … no such table: equibles_*)` then
  `FAILED: required table failures: equibles_13f_snapshots,
  equibles_filing_forensics`; other `[mirror] <table>: N row(s)` lines in
  the same run; demo canary
  `SELECT MAX(version) FROM schema_migrations` far behind prod / missing
  the new table. Transient Turso 502 is
  `demo-mirror-scan-snapshots-502`. Deploy stop-clean is `Result=signal`.
- **Remediation (code):** `migrate.py --demo` applies
  `scripts/db/migrations` to `TURSO_DEMO_*` (refuses the prod marker;
  requires `radon-demo`). `radon-demo-mirror.service` runs it as
  `ExecStartPre` before the Node mirror. The unit is not on
  `RERUNNABLE_ONESHOT_UNITS`. The page responder does not
  `reset-failed` or `start` it, because that `ExecStartPre` applies
  migrations ([`grok-page-responder.md`](grok-page-responder.md)). The timer
  fires every day at 21:45 UTC and retries at 23:30 UTC, weekends included.
  After the fix deploys, one `radon unit restart radon-demo-mirror.service`.
  A bare name exits 2. That restart runs the unit's `ExecStartPre`, including
  `migrate.py --demo`.
- **Regression:** `test_migrate.py::TestMigrateDemoTarget`;
  `test_systemd_services.py::TestDemoMirrorSchemaGate`.
- **Code:** `scripts/db/migrate.py` (`resolve_target`,
  `apply_pending_migrations`, `--demo`);
  `cloud/services/radon-demo-mirror.service`.

---

## calm-streak-shadowed-migration

**`radon-calm-streak.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) with `no such table: calm_streak_history`.** Peak:
2026-09-16 14:30Z, page `f6dc051e…`. Recurred 2026-09-17 14:31Z, page
`b4a46e16…`.

- **Mechanism:** two files shared version 74. `e4c76d9b` applied
  `0074_liquidcompute_index` at 17:53Z (`schema_migrations` row 74,
  `liquidcompute_index` present). `52b5c89e` / merge `95fd0430` later
  added `0074_calm_streak.sql`. `apply_pending_migrations` skips any
  file whose version is already in `schema_migrations`, so the
  calm-streak table was never created. The 14:30 UTC oneshot probed
  max(date) (non-fatal), then `upsert_calm_streak_rows` raised
  `SQLITE_UNKNOWN: no such table`. `Type=oneshot` has no `Restart=`,
  `NRestarts=0`. Edge and `:8321/health/lite` stayed up. Re-running
  `migrate.py` is a no-op (version 74 already recorded). By the
  2026-09-17 recurrence, `0075_vol_skew_mr_snapshots` had also landed
  (max=75), so the free version became 76.
- **Detection:** journal
  `stored max-date probe non-fatal: ... no such table: calm_streak_history`
  then `run failed:` same error;
  `systemctl show` → `exit-code` / `0`.
- **Discriminating check:** Turso canary `SELECT 1` succeeds;
  `SELECT MAX(version) FROM schema_migrations` is 74+ with
  `liquidcompute_index` present and `calm_streak_history` absent; two
  files `0074_*.sql` in `scripts/db/migrations` on the failing SHA.
  Canary fail too → Turso platform, stand down. `Result=signal` is
  deploy stop-clean. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** give calm-streak the next free version
  (0076 after vol-skew-mr took 75). `_list_migrations` aborts on a
  duplicate version prefix so a collision fails ExecStartPre instead
  of shipping a timer against a missing table. After deploy,
  `radon-api` ExecStartPre applies 0076. Then
  `systemctl reset-failed radon-calm-streak.service` and start, or
  wait for the 02:40 UTC timer. Unit is not on
  `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `test_migrate.py::TestListMigrations::test_real_migration_version_prefixes_are_unique`,
  `test_a_second_file_reusing_an_applied_version_aborts_instead_of_skipping`,
  `test_calm_streak.py::TestStorage::test_migration_registers_version_76_and_reruns`.
- **Code:** `scripts/db/migrations/0076_calm_streak.sql`,
  `scripts/db/migrate.py` (`_list_migrations`).

---

## calm-streak-hrana-read-timeout

**`radon-calm-streak.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when the ok heartbeat's hrana read times out.** Peak:
2026-10-09 14:30Z, page `4d8870f0ead060af734f223e7e2c1f03`.

- **Mechanism:** `Type=oneshot`, no `Restart=`. The 14:30 UTC timer
  started at 14:30:42Z and Python exited 1 at 14:30:48Z
  (`ExecMainStatus=1`). That span is one `HRANA_TIMEOUT_S=4` plus a
  short Cboe GET, not `FETCH_TIMEOUT_S=30` and not
  `TimeoutStartSec=300`. `persist_result` calls
  `record_service_health("ok")` through hrana after the row and
  snapshot writes. The bare call raised
  `TimeoutError: The read operation timed out`, so `main` printed
  `run failed` and the JSON mirror stayed on the 02:41Z success
  (`data_date` 2026-10-08, streak 13). `requires_ib` is false. The
  same second, `radon-vol-cone` logged
  `[vol-cone] intraday health row non-fatal: TimeoutError: The read
  operation timed out` and stayed up. Host-metrics `wrote_db` true at
  14:30:17Z and 14:32:17Z. `:8321/health/lite` stayed authenticated
  with `database=up`. This is not `calm-streak-shadowed-migration`
  (no `no such table`).
- **Detection:** journal `[calm-streak] run failed: TimeoutError: The
  read operation timed out`; `systemctl show` → `exit-code` / `0` /
  `1`. Exec span about 6s. No `stored max-date probe non-fatal` line
  and no `source unchanged (304)` line on this fire. Prior 02:40Z
  cycle logged `streak=13 rows_upserted=1`.
- **Discriminating check:** a same-minute sibling line that says
  `non-fatal` / `heartbeat failed` for the same `TimeoutError`, plus
  `/health/lite` `database=up`. Python Turso canary `SELECT 1`
  succeeding confirms it. Canary fail, or host-metrics unable to
  write, is a Turso platform outage: stand down, do not
  restart-flap. `no such table: calm_streak_history` is
  `calm-streak-shadowed-migration`. `Result=signal` or exit 143
  inside a deploy window is `deploy-stop-clean-oneshot-signal`.
  `Result=timeout` with Exec span equal to `TimeoutStartSec` is a
  sync-libsql hang, a different class. A statement error (not a read
  timeout) on the history upsert still fails the oneshot.
  `Expecting value: line 1 column 1 (char 0)` on an empty Cboe body is
  `calm-streak-empty-cboe-body`. `HTTP Error 403: Forbidden` on the
  historical JSON, cleared by `Referer: https://www.cboe.com/`, is
  `calm-streak-cloudflare-referer`.
- **Remediation (code):** `_record_ok_heartbeat` catches the ok
  heartbeat, logs `service_health heartbeat failed`, and still writes
  `data/calm_streak.json`. The oneshot exits 0. No ok heartbeat is
  written on the stall, so a standing Turso outage still goes stale
  inside the 26-hour `calm-streak` window. Row and snapshot failures
  still raise and `main` still exits 1. Do not `reset-failed` as the
  fix. The unit is not on `RERUNNABLE_ONESHOT_UNITS`. After deploy,
  the next timer (02:40 or 14:30 UTC) clears the latch.
- **Regression:**
  `scripts/tests/test_calm_streak.py::TestHeartbeatTimeout::test_main_exits_zero_when_the_ok_heartbeat_times_out`,
  `test_row_upsert_failure_still_fails_the_oneshot`.
- **Code:** `scripts/fetch_calm_streak.py` (`_record_ok_heartbeat`).

---

## calm-streak-empty-cboe-body

**`radon-calm-streak.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when Cboe returns an empty `_SPX.json` body.** Peak:
2026-10-10 14:30Z, page `2fbaca4f629c975ab1fe0dbe5bc6f825`.

- **Mechanism:** `Type=oneshot`, no `Restart=`. The 14:30 UTC timer
  started and Python exited 1 in the same second
  (`ExecMainStatus=1`, CPU about 90ms). That span is one tiny GET,
  not `FETCH_TIMEOUT_S=30` and not `TimeoutStartSec=300`.
  `cdn.cboe.com/.../historical/_SPX.json` answers HTTP 307 to
  `https://cdn-api.cboe.com/api/global/delayed_quotes/charts/historical/_SPX.json`.
  The new object is HTTP 200 `application/json` with
  `content-length: 0`, etag `d41d8cd98f00b204e9800998ecf8427e` (the
  empty file), `Last-Modified: Sat, 10 Oct 2026 12:04:00 GMT`.
  `json.load` raises `Expecting value: line 1 column 1 (char 0)`.
  `main` prints `run failed` and exits 1. The 02:40Z cycle had
  already stored Friday's session (`data_date` 2026-10-09, streak
  14, `source_last_modified` `Sat, 10 Oct 2026 02:02:01 GMT`).
  `requires_ib` is false. `:8321/health/lite` stayed authenticated
  with `database=up`. Sibling `_COR1M.json` on the same host was a
  normal 652 KB body. `SPX_History.csv` still has closes through
  2026-10-09 but has no high/low, so it cannot compute the band.
  This is not `calm-streak-hrana-read-timeout` (no `TimeoutError`,
  exec span is not one hrana budget). This is not
  `calm-streak-shadowed-migration` (no `no such table`).
- **Detection:** journal `[calm-streak] run failed: Expecting value:
  line 1 column 1 (char 0)`; `systemctl show` → `exit-code` / `0` /
  `1`. Exec span is the same second. Prior cycle the same UTC day
  logged `streak=14 rows_upserted=1`. A direct GET of the redirected
  URL is `content-length: 0`.
- **Discriminating check:** reproduce with urllib (it follows the
  307) and with `curl -L`. Both get a 200 whose body is empty, with
  and without `If-Modified-Since`. An unconditional GET is empty
  too, so a second fetch is not the fix. Python Turso is not on
  this path: `/health/lite` `database=up` and the process never
  reaches the row upsert. Canary failure or `/health/lite` down is
  a different outage: stand down. `TimeoutError: The read operation
  timed out` is `calm-streak-hrana-read-timeout`. `no such table:
  calm_streak_history` is `calm-streak-shadowed-migration`.
  `HTTP Error 403: Forbidden` on the historical JSON, while the same
  GET with `Referer: https://www.cboe.com/` is HTTP 200, is
  `calm-streak-cloudflare-referer`.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. A statement error on the
  history upsert still fails the oneshot. HTTP 5xx still fails the
  oneshot. An empty body with no last-good cache still fails.
- **Remediation (code):** `JSONDecodeError` with a last-good cache
  logs `source body unusable; keeping last-good` and `main` exits 0.
  No ok heartbeat and no error heartbeat, so a standing empty origin
  still goes stale inside the 26-hour `calm-streak` window. The JSON
  mirror is left on the previous success. Do not `reset-failed`.
  The unit is not on `RERUNNABLE_ONESHOT_UNITS`. After deploy, the
  next timer (02:40 or 14:30 UTC) clears the latch even if the
  object is still empty.
- **Regression:**
  `scripts/tests/test_calm_streak.py::TestEmptySourceBody::test_empty_cboe_200_keeps_last_good_and_exits_zero`,
  `test_empty_body_without_a_cache_still_fails`,
  `test_http_error_still_fails_the_oneshot`.
- **Code:** `scripts/fetch_calm_streak.py` (`run`).

---

## calm-streak-cloudflare-referer

**`radon-calm-streak.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when Cloudflare 403s `_SPX.json` for a request with
no Referer.** Peak: 2026-11-20 02:40Z, page
`5061ba0b8fb9030ac87d717e218a2892`.

- **Mechanism:** `Type=oneshot`, no `Restart=`. The 02:40 UTC timer
  started at 02:40:34Z and Python exited 1 in the same second
  (`ExecMainStatus=1`, `CPUUsageNSec` about 118ms). That span is one
  rejected GET, not `FETCH_TIMEOUT_S=30` and not
  `TimeoutStartSec=300`.
  `cdn.cboe.com/.../historical/_SPX.json` returns HTTP 403
  `text/html` (Cloudflare "Sorry, you have been blocked") for
  User-Agent `radon/2.0`, a browser UA, and curl, with or without
  `Origin`. The same GET with `Referer: https://www.cboe.com/` and
  UA `radon/2.0` is HTTP 200 `application/json`, about 1.7 MB,
  `Last-Modified: Fri, 20 Nov 2026 02:09:40 GMT`, last row
  `2026-11-19`. A conditional GET with that stamp is 304.
  `SPX_History.csv` is HTTP 200 but `DATE,SPX` only, so it cannot
  compute the band. `_fetch_source` sent User-Agent and Accept only.
  urllib raised `HTTP Error 403: Forbidden`. `main` printed
  `run failed` and exited 1. The responder account cannot read the
  journal; the exception is the live reproduction of that GET.
  `requires_ib` is false. `:8321/health/lite` answered 401 to an
  anonymous GET, so the API process was up. Sibling `radon-vixcor`
  (CSV) exited 0 at 02:35Z. This is not
  `calm-streak-empty-cboe-body` (no `JSONDecodeError`; the body is
  an HTML 403). This is not `calm-streak-hrana-read-timeout` (no
  `TimeoutError`). This is not `calm-streak-shadowed-migration`
  (the fetch never reaches the table).
- **Detection:** `systemctl show` → `exit-code` / `0` / `1`. Exec
  span is the same second. CPU under 200ms. A direct urllib GET of
  the historical URL is `HTTP Error 403: Forbidden`. The same GET
  with the Cboe Referer is 200 JSON.
- **Discriminating check:** urllib (and `curl` without a Referer)
  get HTTP 403 HTML. Adding `Referer: https://www.cboe.com/` while
  keeping UA `radon/2.0` gets HTTP 200 whose last `date` is a
  completed session, and `If-Modified-Since` of that
  `Last-Modified` gets 304. A CSV 200 does not clear this case.
  A 403 that remains after the Referer is set still fails the
  oneshot. Do not keep last-good for it, and do not impersonate a
  browser User-Agent. `Expecting value: line 1 column 1 (char 0)`
  on an empty 200 is `calm-streak-empty-cboe-body`.
  `TimeoutError: The read operation timed out` is
  `calm-streak-hrana-read-timeout`. `no such table:
  calm_streak_history` is `calm-streak-shadowed-migration`.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. `/health/lite` down, or a
  Turso canary failure, is a different outage: stand down.
- **Remediation (code):** send `Referer: https://www.cboe.com/` on
  the historical JSON GET. Keep UA `radon/2.0`. HTTP 403 and 5xx
  still fail the oneshot. Do not `reset-failed` as the fix. The
  unit is not on `RERUNNABLE_ONESHOT_UNITS`. After deploy, the next
  timer (02:40 or 14:30 UTC) clears the latch.
- **Regression:**
  `scripts/tests/test_calm_streak.py::TestCloudflareReferer::test_historical_json_403_without_cboe_referer_still_exits_zero`,
  `test_http_403_still_fails_when_the_referer_does_not_clear_it`.
- **Code:** `scripts/fetch_calm_streak.py` (`_fetch_source`,
  `CBOE_REFERER`).

---

## signals-refresh-capacity-502

**`radon-signals-refresh.service` oneshot pages P1 `Result=exit-code` when
both Top-candidates scans hit the FastAPI subprocess slot cap.** Peak:
2026-08-21 14:00:00Z, page `11e2b093…`.

- **Mechanism:** hourly ET timer POSTs `/theta-harvester/scan` then
  `/strength-confirmation/scan`. At `:00` many scanners claim the shared
  `run_script` lanes (hard cap 4 / lane cap 3). Both POSTs returned
  instant HTTP 502 with journal
  `Subprocess capacity exhausted … (3 active, lane cap 3, hard cap 4)`.
  `/health/lite` stayed 200 / authenticated. The wrapper treated any
  non-exit-7 response as indeterminate (BUG-013: no duplicate direct
  scan) and exited 1 with `NRestarts=0`. A manual POST ~90s later
  succeeded and refreshed `theta_harvester.json`.
- **Discriminating check:** unit journal
  `FastAPI outcome indeterminate (curl=0, http=502)` for both labels in
  the same second; radon-api
  `Subprocess capacity exhausted for theta_harvester_scanner.py` /
  `strength_confirmation_scanner.py`; `/health/lite` 200. Script-failed
  502 (leap / UW quota) logs `Script … failed (code 1)` and takes
  seconds. Deploy stop-clean is `Result=signal`.
- **Remediation (code):** retry HTTP 502/503 with the same bounded budget
  as portfolio-sync (`RADON_SIGNALS_REFRESH_RETRIES`, default 2,
  `RADON_SIGNALS_REFRESH_RETRY_DELAY_SECS` default 8). Keep the no-duplicate
  rule after the budget. Persistent 502 still fails the unit.
- **Regression:**
  `test_run_signals_refresh_wrapper.py::test_http_502_then_ok_retries_without_direct_fallback`,
  `test_http_503_then_ok_retries`, `test_http_500_does_not_retry`,
  `test_persistent_502_still_fails_without_direct_fallback`.
- **Code:** `scripts/run_signals_refresh.sh`.

---

## flow-refresh-capacity-502

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code` when
all three flow-tab POSTs hit the FastAPI subprocess slot cap.** Peak:
2026-08-24 19:00:00Z, page `304b0d7f…`.

- **Mechanism:** hourly ET `:00` timer POSTs `/scan?force=true`,
  `/flow-analysis?force=true`, `/discover?force=true`. At the top of the
  hour peer scanners (breadth, portfolio-sync, vcg, regime) claim the
  shared `run_script` lanes (hard cap 4 / lane cap 3). All three POSTs
  returned instant HTTP 502 with journal
  `Subprocess capacity exhausted … (3 active, lane cap 3, hard cap 4)`.
  `/health/lite` stayed 200 / authenticated. The wrapper treated any
  non-exit-7 response as indeterminate (BUG-013: no duplicate direct
  scan) and exited 1 with `NRestarts=0`. Capacity cleared ~26s later.
- **Discriminating check:** unit journal
  `FastAPI outcome indeterminate (curl=0, http=502)` for scanner /
  flow-analysis / discover in the same second; radon-api
  `Subprocess capacity exhausted for scanner.py` /
  `flow_analysis.py` / `discover.py`; `/health/lite` 200. Script-failed
  502 logs `Script … failed (code 1)` and takes seconds. Deploy
  stop-clean is `Result=signal`. Market-closed skip is exit 0.
- **Remediation (code):** same class as `signals-refresh-capacity-502`
  / R-170. Retry HTTP 502/503
  (`RADON_FLOW_REFRESH_RETRIES` default 2,
  `RADON_FLOW_REFRESH_RETRY_DELAY_SECS` default 8) charged against the
  per-scan wall budget. Persistent shed exits 0 (`SHED_EXIT=75`) so the
  unit watchdog does not page P1 hourly for a full lane; the next slot
  retries. Keep the no-duplicate rule. Real failures still exit 1.
  `SuccessExitStatus=75` on the oneshot makes a leaked 75 inactive, not
  failed (R-067). The unit watchdog pages P1 once per
  `InactiveEnterTimestamp` for Type=oneshot `Result=exit-code`; the same
  timestamp is P3 digest (next timer retries). Type=simple failed stays P1.
- **Regression:**
  `test_run_flow_refresh_wrapper.py::test_http_502_then_ok_retries_without_direct_fallback`,
  `test_http_503_then_ok_retries`, `test_http_500_does_not_retry`,
  `test_persistent_502_sheds_without_direct_fallback`,
  `test_flow_refresh_oneshot_contract.py`,
  `test_watchdog/test_units.py::TestOneshotExitCodeLatch`.
- **Code:** `scripts/run_flow_refresh.sh`,
  `cloud/services/radon-flow-refresh.service`, `scripts/watchdog/units.py`.
- **Host:** CI deploy `install-units` (hash bumped). No control-plane
  bootstrap. `reset-failed` is not required after this SHA: a shed no
  longer enters failed, and a leftover latch is digest-only.

---

## flow-refresh-analysis-timeout

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code` when
`POST /flow-analysis` hits the FastAPI script timeout while scanner and
discover succeed.** Peak: 2026-09-15 20:00:00Z, page `8e4a8285…`.
Prior: 2026-09-11 20:00Z (same ~120s kill, no shed).

- **Mechanism:** wrapper `SCAN_TIMEOUT` default is 180s and the unit
  comment budgets three 180s POSTs inside `TimeoutStartSec=600`.
  `/discover` already used `timeout=180`, but `/flow-analysis` stayed at
  `timeout=120`. At the close, after an optional capacity-shed retry
  (instant 502 + 8s sleep), `flow_analysis.py` ran to the 120s API kill.
  FastAPI returned HTTP 502 `Script timed out after 120s` (no capacity
  marker). The wrapper logged
  `flow-analysis FastAPI outcome indeterminate (curl=0, http=502)` and
  exited 1. `/health/lite` stayed authenticated; discover still OK.
- **Discriminating check:** unit journal shows one flow-analysis POST
  then indeterminate 502 ~120–128s later (optional
  `FastAPI transient … retry 1/2` first); scanner OK; discover OK or
  shed; radon-api `Script flow_analysis.py timed out after 120s`; not
  `Subprocess capacity exhausted` on the final attempt. Deploy
  stop-clean is `Result=signal`. Pure capacity shed is
  `flow-refresh-capacity-502`. `curl: (28)` with `http=000` and 0 bytes
  at the 180s curl deadline is `flow-refresh-analysis-admission-wait`.
- **Remediation (code):** raise `/flow-analysis` `run_script` timeout to
  180 so it matches the wrapper SCAN_TIMEOUT default and `/discover`.
  Keep capacity-shed classification on the body marker; a real timeout
  still exits 1.
- **Regression:**
  `scripts/api/tests/test_flow_tab_cooldown.py::test_flow_analysis_timeout_matches_wrapper_scan_budget`.
- **Code:** `scripts/api/server.py` (`flow_analysis`).

---

## flow-refresh-analysis-admission-wait

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when portfolio `flow_analysis.py` borrows the
single-ticker report's 120s UW admission wait and the wrapper curl
deadline fires first.** Peak: 2026-10-27 14:03:20Z, page
`b4b738d721319188c666ece444eed378`. Scanner in the same fire exited OK
after one curl-7 retry. Discover then shed a short UW rate limit.

- **Mechanism:** `fetch_flow` defaults `retry_transient=True`, which
  builds `UWClient(admission_timeout=FLOW_ADMISSION_WAIT_S)` (120s).
  That wait is for `flow_report.py` behind `POST /flow-analysis/{ticker}`
  (300s subprocess budget). The hourly book calls the same function
  for every open position and only opts out of history backfill.
  At the top of the hour the shared governor is saturated. The first
  name can sit in admission for up to 120s. Two such waits are 240s.
  The wrapper `SCAN_TIMEOUT` is 180s and `/flow-analysis` uses the same
  180s `run_script` timeout, so curl `-m` expires first:
  `curl: (28) Operation timed out after 180002 milliseconds with 0
  bytes received`, then
  `flow-analysis FastAPI outcome indeterminate (curl=28, http=000)`.
  The disconnect cancels the in-flight script (BUG-013: no direct
  fallback). The oneshot exits 1. Later hours in the same session can
  still finish (about 125s to 132s) while one wait still fits, which
  leaves `Result=success` on the unit by the time the page is read.
  `/health/lite` stayed authenticated.
- **Detection:** unit journal scanner OK, then one flow-analysis POST,
  then `curl: (28)` at about 180s with `http=000`, then discover may
  shed or succeed, then `Flow refresh finished with 1 failed scan(s)`.
  `systemctl show` on the failed invocation is `exit-code` /
  `ExecMainStatus=1` / `NRestarts=0`. The next timer can already be
  `Result=success`. Read the journal at `paged_at`.
- **Discriminating check:** `curl=28` and `http=000` with 0 bytes at
  the wrapper curl deadline, not `curl=0` and `http=502`. A body of
  `Script flow_analysis.py timed out after 120s` is
  `flow-refresh-analysis-timeout`. Instant
  `Subprocess capacity exhausted` is `flow-refresh-capacity-502`.
  `curl: (7)` then fallback is `flow-refresh-connect-refused`.
  Discover HTTP 400 `discover rate limit shed` is
  `flow-refresh-discover-rate-limit-shed` and is not this page when
  flow-analysis already returned OK. Discover `curl=28` / `http=000`
  at the 180s deadline, after flow-analysis OK, is
  `flow-refresh-discover-budget-timeout`. `Result=signal` is deploy
  stop-clean. If `/health/lite` is down, or a Turso `SELECT 1` fails
  in the same minute, stand down.
- **Remediation (code):** the portfolio scan passes
  `retry_transient=False`, the same fail-fast client scanner and
  discover use (5s default admission, no client retry ladder). A
  rate-limited name is caught per ticker and the book still prints
  JSON inside the 180s budget. A report invoked without a history
  budget keeps `FLOW_ADMISSION_WAIT_S` (120s). `POST /flow-analysis/{ticker}`
  passes `--deadline-epoch`, and that walk waits
  `FLOW_BUDGETED_ADMISSION_WAIT_S` (60s) per page. Do not raise `SCAN_TIMEOUT` to hide the wait, and do not
  shorten `FLOW_ADMISSION_WAIT_S`. Do not `reset-failed`. The next
  timer after deploy is enough.
- **Regression:**
  `scripts/tests/test_flow_analysis.py::test_portfolio_scan_does_not_use_the_report_admission_wait`.
- **Code:** `scripts/flow_analysis.py` (`run_analysis`).

---

## flow-refresh-connect-refused

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code` when
the hourly fire hits a deploy listener gap and the direct fallback dies
on Turso's connection cap.** Peak: 2026-09-25 20:00:19Z, page `c11fbc4a…`.

- **Mechanism:** from 19:56:35Z to 20:01:00Z nothing accepted on `:8321`
  (portfolio-sync `curl=7`, a deploy prestage lock from 19:55Z). The
  20:00Z wrapper treated curl 7 as immediate direct fallback.
  `scanner.py` and `flow_analysis.py` exited in the same second with
  `Database connections limit exceeded, try to reduce concurrency`.
  `discover.py` fallback still completed. `/health/lite` was back and
  authenticated by 20:01:25Z. A Python Hrana canary from this host
  succeeded after the gap (150 ms), so this was not a Turso wedge.
- **Discriminating check:** unit journal `curl: (7)` then
  `FastAPI unavailable, fallback` for scanner and flow-analysis in the
  same second, and `logs/flow_refresh.err.log` shows the Hrana
  connection-cap `ValueError` on both. Discover may still say
  `fallback refresh complete`. Portfolio-sync in the same minute logs
  `curl=7` and a later `complete (OK)`. Not `Subprocess capacity
  exhausted` (`flow-refresh-capacity-502`). Not a 120s/180s script
  timeout (`flow-refresh-analysis-timeout`). Deploy stop-clean is
  `Result=signal`.
- **Remediation (code):** retry curl 7 inside
  `RADON_FLOW_REFRESH_CONNECT_WAIT_SECS` (default 75), charged against
  the per-scan deadline, then fall back with the time that remains.
  75s covers the observed ~60s gap and leaves the POST room. Three
  scans still fit in `TimeoutStartSec=600`. A timeout or other HTTP
  status still refuses the duplicate direct scan (BUG-013). A listener
  that stays down still falls back.
- **Regression:**
  `test_run_flow_refresh_wrapper.py::test_connection_refused_then_up_retries_without_direct_fallback`,
  `test_the_direct_fallback_runs_the_cheap_discover_scan` (connect wait 0).
- **Code:** `scripts/run_flow_refresh.sh` (`refresh_scan`).

---

## flow-refresh-discover-partial-400

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when discover scores candidates and one darkpool
ticker raises `UWAPIError`.** Peak: 2026-10-02 14:02:26Z, page
`b224647c0c4bb160c0be3aae3f182dff`. Scanner and flow-analysis in the
same fire exited OK.

- **Mechanism:** hourly `POST /discover?force=true` runs
  `discover.py --min-alerts 3 --dp-pages 2`. Any
  `provider_failures` entry, including a single darkpool skip,
  stamped top-level `error: required provider data unavailable`
  on a payload that also had `candidates`. `_run_flow_tab` maps
  that key to HTTP 400 and does not write `data/discover.json`.
  The wrapper treats non-2xx that is not a capacity shed as
  indeterminate and exits 1. `Type=oneshot` has no `Restart=`,
  so `NRestarts=0`. Darkpool caches for the scored names are
  already on disk. Mirror and alerts stay skipped
  (`degraded`). `/health/lite` stays authenticated.
- **Detection:** unit journal scanner OK, flow-analysis OK, then
  `discover FastAPI outcome indeterminate (curl=0, http=400)`
  about 30s after the discover POST (not instant, not ~120s).
  `data/discover.json` mtime stays on the previous clean run.
  `data/darkpool_cache/*` mtimes fall inside the POST window.
  `systemctl show` is `exit-code` / `ExecMainStatus=1` /
  `NRestarts=0`.
- **Discriminating check:** HTTP 400, not 502. Body detail is
  `required provider data unavailable`. Darkpool cache writes
  during the POST mean the options-flow fetch worked and at
  least one ticker was scored. Instant `Subprocess capacity
  exhausted` is `flow-refresh-capacity-502`. A ~120s flow-analysis
  502 is `flow-refresh-analysis-timeout`. `curl: (7)` then
  fallback is `flow-refresh-connect-refused`. `Result=signal`
  or exit 143 is deploy stop-clean. Options-flow itself raising
  `UWAPIError` (no darkpool writes, empty candidates) stays a
  hard 400 on purpose, except a fail-fast page timeout
  (`candidates_found` 0, `skipped` 1, about 31s), which is
  `flow-refresh-discover-page-timeout`. If `/health/lite` is down too, stand down.
- **Remediation (code):** keep `degraded` and `provider_failures`
  when any ticker is skipped, and set the hard `error` only when
  `candidates` is empty. The API then returns 200 and writes the
  disk cache. `main` still does not mirror or alert on
  `degraded`, so a partial book is not published to Turso and
  does not heartbeat `discover` `ok`. A total miss still 400s
  and the oneshot still exits 1. Do not `reset-failed`. The next
  timer after deploy is enough. The unit is not on
  `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `scripts/tests/test_discover.py::test_partial_darkpool_skip_keeps_scored_candidates_without_a_hard_error`,
  `test_partial_darkpool_skip_does_not_mirror_or_alert`,
  `test_every_darkpool_miss_still_sets_the_hard_error`,
  `scripts/api/tests/test_flow_tab_cooldown.py::test_scored_discover_with_one_provider_skip_is_cached_not_http_400`,
  `test_discover_with_no_candidates_and_a_hard_error_stays_http_400`.
- **Code:** `scripts/discover.py` (`_apply_provider_failures`).

---

## flow-refresh-discover-admission-busy

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when market-wide options flow hits a short UW governor
embargo.** Peak: 2026-10-21 18:00:41Z, page
`72cdada6f65595cfd32c1885c614ed75`. Scanner and flow-analysis in the
same fire exited OK. Flow-analysis spent two instant HTTP 502 capacity
retries, then completed.

- **Mechanism:** the top-of-hour burst leaves a governor embargo (this
  fire: until 18:01:02.411Z, about 23s after the discover POST).
  `reserve()` refuses immediately when the embargo is longer than its
  10s wait cap, so the options-flow fetch makes no reservation.
  `fetch_flow` retries that 429 once after 2s, which is still inside
  the embargo. `discover()` mapped the `UWRateLimitError` to a hard
  `error` with empty candidates. `_run_flow_tab` returned HTTP 400 in
  about 2s. The wrapper does not retry 400, so the oneshot exited 1.
  No darkpool cache writes. `discover.json` stayed on the previous
  clean run. `/health/lite` stayed authenticated.
- **Detection:** unit journal scanner OK, flow-analysis OK (optional
  capacity retries), then
  `discover FastAPI outcome indeterminate (curl=0, http=400)` about 2s
  after the discover POST. `systemctl show` is `exit-code` /
  `ExecMainStatus=1` / `NRestarts=0`. `uw_governor` `requests` has no
  row in that second, and `policy.embargo` is still in the future.
- **Discriminating check:** HTTP 400 in about 2s, not ~30s and not
  instant 502. No darkpool cache writes during the POST. Governor
  embargo remaining is under the 70s options-flow wait budget, and
  `auth_status` is still 200. A scored scan with one darkpool skip
  (HTTP 400 after ~30s, cache writes) is
  `flow-refresh-discover-partial-400`. Options-flow itself raising
  `UWAPIError` with no short embargo, or an embargo longer than 70s
  (daily reset), stays a hard 400. Instant `Subprocess capacity
  exhausted` is `flow-refresh-capacity-502`. A ~120s flow-analysis
  502 is `flow-refresh-analysis-timeout`. `curl: (7)` then fallback
  is `flow-refresh-connect-refused`. `Result=signal` is deploy
  stop-clean. If `/health/lite` is down, or a Turso `SELECT 1` fails
  in the same minute, stand down.
- **Remediation (code):** on `UW admission is busy`, sleep once until
  the governor embargo lifts when that remainder is at most 70s, then
  fetch options flow once more. A second short rate limit sheds
  (`flow-refresh-discover-rate-limit-shed`). Quota exhaustion, a
  longer embargo, and any other provider error still set the hard
  `error` and the oneshot still exits 1. Do not `reset-failed`. The
  next timer after deploy is enough.
- **Regression:**
  `scripts/tests/test_discover.py::test_options_flow_admission_busy_waits_out_the_short_embargo_then_scores`,
  `test_options_flow_admission_busy_retries_once_then_sheds`,
  `test_options_flow_still_busy_after_the_wait_sheds_the_oneshot`,
  `test_options_flow_admission_busy_past_the_wait_budget_stays_a_hard_error`,
  `test_options_flow_quota_exhausted_does_not_wait`.
- **Code:** `scripts/discover.py` (`_fetch_options_flow_after_admission`).

---

## flow-refresh-discover-rate-limit-shed

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when discover's one admission wait still lands in a
short UW rate limit.** Peak: 2026-10-22 20:01:26Z, page
`9d06ddf8616c14c31c1fcabca8d29369`. Scanner and flow-analysis in the
same fire exited OK. Flow-analysis spent two instant HTTP 502 capacity
retries, then completed.

- **Mechanism:** the top-of-hour burst leaves a short governor embargo.
  Discover waits once (remainder at most 70s) and fetches options flow
  again. The retry is still a short 429, either `admission is busy` or
  the provider `Too Many Requests` reply. The same stampede can also
  fetch options flow and then skip every darkpool ticker on a transient
  rate limit, so `candidates` stays empty. Either way discover used to
  set `error: required provider data unavailable`. `_run_flow_tab`
  returned HTTP 400. The wrapper does not retry 400, so the oneshot
  exited 1. No successful darkpool cache write is required. The next
  hour can still score. `/health/lite` stayed authenticated.
- **Detection:** unit journal scanner OK, flow-analysis OK (optional
  capacity retries), then
  `discover FastAPI outcome indeterminate (curl=0, http=400)` about
  45s to 70s after the discover POST. `systemctl show` is `exit-code`
  / `ExecMainStatus=1` / `NRestarts=0`. A 4s 400 with no governor
  request in that second is still the over-budget embargo in
  `flow-refresh-discover-admission-busy`.
- **Discriminating check:** HTTP 400 about a minute after the discover
  POST, not about 2s and not instant 502. Body detail was
  `required provider data unavailable` before this fix, and
  `discover rate limit shed` after it. `/health/lite` authenticated.
  A scored scan with one darkpool skip (HTTP 200, degraded) is
  `flow-refresh-discover-partial-400`. An embargo longer than 70s, or
  quota text, stays a hard 400 and the oneshot still exits 1. Instant
  `Subprocess capacity exhausted` is `flow-refresh-capacity-502`. A
  ~120s flow-analysis 502 is `flow-refresh-analysis-timeout`.
  `curl: (7)` then fallback is `flow-refresh-connect-refused`.
  `Result=signal` is deploy stop-clean. If `/health/lite` is down, or
  a Turso `SELECT 1` fails in the same minute, stand down.
- **Remediation (code):** when the only miss is a short rate limit,
  set `error` to `discover rate limit shed`. The wrapper returns exit
  75 and the oneshot exits 0 with a warn health row. It does not retry
  the POST and does not launch a direct `discover.py`. The previous
  `discover.json` stays, because HTTP 400 is not cached. Quota
  exhaustion, a longer embargo, and any non-rate-limit provider error
  still set the hard error and the oneshot still exits 1. Do not
  `reset-failed`. The next timer after deploy is enough.
- **Regression:**
  `scripts/tests/test_discover.py::test_options_flow_still_busy_after_the_wait_sheds_the_oneshot`,
  `test_every_darkpool_rate_limit_sheds_instead_of_failing_the_oneshot`,
  `test_darkpool_rate_limit_past_the_wait_budget_stays_a_hard_error`,
  `test_darkpool_outage_mixed_with_a_rate_limit_stays_a_hard_error`,
  `scripts/tests/test_run_flow_refresh_wrapper.py::test_discover_rate_limit_400_sheds_without_retry_or_fallback`,
  `test_discover_provider_outage_400_still_fails_the_unit`.
- **Code:** `scripts/discover.py` (`_provider_error_key`,
  `_apply_provider_failures`), `scripts/run_flow_refresh.sh`
  (`_is_admission_shed`).

---

## flow-refresh-discover-budget-timeout

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when the market-wide discover walk is admitted and
outlives the wrapper curl deadline.** Peak: 2026-11-04 21:03:52Z,
page `9b494e21badd31a9ff5cbef6a2532940`. Scanner and flow-analysis in
the same fire exited OK. Earlier hours that session shed discover on
a short UW rate limit in a few seconds.

- **Mechanism:** the wrapper `SCAN_TIMEOUT` and `POST /discover`
  `run_script` timeout are both 180s and start together. A walk that
  is still running at that instant never writes an HTTP body. The
  journal is `curl: (28) Operation timed out after 180002 milliseconds
  with 0 bytes received`, then
  `discover FastAPI outcome indeterminate (curl=28, http=000)`. The
  wrapper does not launch a direct `discover.py` (BUG-013) and exits 1.
  `fetch_options_flow` walked up to `FLOW_ALERTS_MAX_PAGES` (25) with
  no deadline, and darkpool scoring submitted every candidate at once.
  The UW client retry ladder (3 extra 30s attempts) can add another
  full curl budget onto one page. Hours that hit a short embargo
  return HTTP 400 in seconds and do not page. The close fire was the
  one that got a lane and ran the tape. `/health/lite` stayed
  authenticated. Database stayed up.
- **Detection:** unit journal scanner OK, flow-analysis OK, then one
  discover POST, then `curl: (28)` at 180s with 0 bytes and
  `http=000`, then `Flow refresh finished with 1 failed scan(s)`.
  `systemctl show` is `exit-code` / `ExecMainStatus=1` /
  `NRestarts=0`. Duration from the discover POST is the curl budget,
  not ~2s and not ~30-70s.
- **Discriminating check:** `curl=28` and `http=000` with 0 bytes on
  the discover POST, after flow-analysis already returned OK. A
  flow-analysis `curl=28` is `flow-refresh-analysis-admission-wait`.
  Instant `Subprocess capacity exhausted` is
  `flow-refresh-capacity-502`. HTTP 400 `discover rate limit shed`
  is `flow-refresh-discover-rate-limit-shed`. HTTP 400
  `required provider data unavailable` after a scored walk is
  `flow-refresh-discover-partial-400`. `curl: (7)` then fallback is
  `flow-refresh-connect-refused`. `Result=signal` is deploy
  stop-clean. HTTP 400 in about 31s with `candidates_found` 0 and
  `skipped` 1 is `flow-refresh-discover-page-timeout`, not this case.
  If `/health/lite` is down, or a Turso `SELECT 1` fails
  in the same minute, stand down.
- **Remediation (code):** the market-wide scan uses a fail-fast client
  (`max_retries=0`, 30s page timeout, 5s admission) and stops new UW
  work `DISCOVER_POST_BUDGET_S` before the curl deadline, leaving one
  in-flight page plus the JSON response. A short admission wait that
  would start after that budget is already gone is not started. A tape that does not finish,
  with nothing scored, sets `error` to `discover budget shed`. The
  wrapper returns exit 75 and the oneshot exits 0 with a warn health
  row. It does not retry the POST and does not launch a direct
  `discover.py`. Scored names still return 200. Quota exhaustion and
  any non-rate-limit provider error still set the hard error and the
  oneshot still exits 1. Do not `reset-failed`. The next timer after
  deploy is enough.
- **Regression:**
  `scripts/tests/test_discover.py::test_market_wide_walk_returns_before_the_wrapper_curl_budget`,
  `test_late_admission_busy_does_not_sleep_past_the_curl_budget`,
  `scripts/tests/test_run_flow_refresh_wrapper.py::test_discover_budget_400_sheds_without_retry_or_fallback`,
  `test_discover_provider_outage_400_still_fails_the_unit`.
- **Code:** `scripts/discover.py` (`discover`, `fetch_options_flow`,
  `fetch_darkpool_multi`), `scripts/run_flow_refresh.sh`
  (`_is_budget_shed`).

---

## flow-refresh-discover-page-timeout

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when one fail-fast UW page times out and discover
returns a hard provider error.** Peak: 2026-11-16 21:01:21Z, page
`10df476c07a56f38742297bbfd70e677`. Same shape at 15:01:05Z the same
session (page `828cc039f1e141e5b026ffcf66f29e2c`). Scanner and
flow-analysis in both fires exited OK. Later hours completed or shed
a short rate limit.

- **Mechanism:** the market-wide client is fail-fast
  (`max_retries=0`, 30s page timeout, 5s admission). One
  `requests.Timeout` becomes
  `UWAPIError: UW connection failed after 1 attempts`. discover mapped
  every non-rate-limit `UWAPIError` to
  `required provider data unavailable`. `_run_flow_tab` returned HTTP
  400. The wrapper does not retry that body and does not launch a
  direct `discover.py`, so the oneshot exited 1. The 21:00 discover
  POST lasted 31.2s, one page timeout plus overhead. The 15:00 POST
  lasted 38s, the same timeout after a short preceding call.
  `service_health[discover]` updated in the failure second with
  `candidates_found` 0 and `skipped` 1. Successful discovers that
  session took 55s to 62s. `/health/lite` stayed authenticated.
  Database stayed up. Not a deploy (`Result=exit-code`, API up since
  the previous day).
- **Detection:** unit journal scanner OK, flow-analysis OK, then one
  discover POST, then
  `discover FastAPI outcome indeterminate (curl=0, http=400)` about
  31s to 38s later, then
  `Flow refresh finished with 1 failed scan(s)`. `systemctl show` is
  `exit-code` / `ExecMainStatus=1` / `NRestarts=0`. The discover
  health row's `updated_at` matches that second and `last_error` is
  `required provider data unavailable` with `skipped` 1 and
  `candidates_found` 0.
- **Discriminating check:** `curl=0` and `http=400` about one page
  timeout after the discover POST, not instant and not 180s.
  `candidates_found` is 0. A scored walk with one darkpool skip is
  `flow-refresh-discover-partial-400`. HTTP 400 in about 2s is
  `flow-refresh-discover-admission-busy`. HTTP 400 about 45s to 70s
  with `discover rate limit shed` is
  `flow-refresh-discover-rate-limit-shed`. `curl=28` / `http=000` at
  180s is `flow-refresh-discover-budget-timeout`. Instant
  `Subprocess capacity exhausted` is `flow-refresh-capacity-502`.
  `curl: (7)` then fallback is `flow-refresh-connect-refused`.
  `Result=signal` is deploy stop-clean. A UW 5xx
  (`error_type` `UWServerError`, about 49s) is
  `flow-refresh-discover-server-error`. Quota text and any other
  completed provider HTTP error stay a hard 400. If `/health/lite` is
  down, or a Turso `SELECT 1` fails in the same minute, stand down.
- **Remediation (code):** when the only miss is that transport
  failure and nothing was scored, set `error` to
  `discover transport shed`. The wrapper returns exit 75 and the
  oneshot exits 0 with a warn health row. It does not retry the POST
  and does not launch a direct `discover.py`. A scored name still
  returns 200. Quota exhaustion, auth failure, and any non-5xx
  provider error still set the hard error and the oneshot still
  exits 1. A lone UW 5xx is `flow-refresh-discover-server-error`.
  Do not `reset-failed`. The next timer after deploy is enough.
- **Regression:**
  `scripts/tests/test_discover.py::test_options_flow_page_timeout_sheds_instead_of_failing_the_oneshot`,
  `test_only_darkpool_page_timeout_sheds_instead_of_failing_the_oneshot`,
  `test_page_timeout_mixed_with_a_provider_outage_stays_a_hard_error`,
  `scripts/tests/test_run_flow_refresh_wrapper.py::test_discover_transport_400_sheds_without_retry_or_fallback`,
  `test_discover_provider_outage_400_still_fails_the_unit`.
- **Code:** `scripts/discover.py` (`_provider_error_key`,
  `_apply_provider_failures`), `scripts/run_flow_refresh.sh`
  (`_is_transport_shed`).

---

## flow-refresh-discover-server-error

**`radon-flow-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when one fail-fast UW 5xx hits options flow and
discover returns a hard provider error.** Peak: 2026-11-18 15:01:10Z,
page `c7372befae094ca3f8540413238e81ab`. Scanner in the same fire
exited OK. Flow-analysis spent one instant HTTP 502 capacity retry,
then completed.

- **Mechanism:** the market-wide client is fail-fast
  (`max_retries=0`, 30s page timeout, 5s admission). One HTTP status
  >= 500 becomes `UWServerError`. discover mapped every non-rate-limit,
  non-timeout `UWAPIError` to `required provider data unavailable`.
  `_run_flow_tab` returned HTTP 400. The wrapper does not retry that
  body and does not launch a direct `discover.py`, so the oneshot
  exited 1. The 15:00 discover POST lasted 48.6s, one slow 5xx plus
  overhead. `service_health[discover]` updated in the failure second
  with `candidates_found` 0, `skipped` 1, and
  `provider_failures` `options_flow` / `UWServerError`. Successful
  discovers the previous session took about 48s to 54s and returned
  OK. `/health/lite` stayed authenticated. Database stayed up. Other
  UW consumers in the same minute stayed OK. Not a deploy
  (`Result=exit-code`, API up since the previous day).
- **Detection:** unit journal scanner OK, flow-analysis OK (optional
  instant capacity retry), then one discover POST, then
  `discover FastAPI outcome indeterminate (curl=0, http=400)` about
  49s later, then
  `Flow refresh finished with 1 failed scan(s)`. `systemctl show` is
  `exit-code` / `ExecMainStatus=1` / `NRestarts=0`. The discover
  health row's `updated_at` matches that second and `last_error` is
  `required provider data unavailable` with `skipped` 1,
  `candidates_found` 0, and `error_type` `UWServerError`.
- **Discriminating check:** `curl=0` and `http=400` about one slow
  page after the discover POST, and the health row names
  `UWServerError`, not `UWAPIError`. A page timeout is
  `error_type` `UWAPIError` and the message prefix
  `UW connection failed after 1 attempts`
  (`flow-refresh-discover-page-timeout`). HTTP 400 in about 2s is
  `flow-refresh-discover-admission-busy`. HTTP 400 about 45s to 70s
  with `UWRateLimitError` is
  `flow-refresh-discover-rate-limit-shed`. A scored walk with one
  darkpool skip is `flow-refresh-discover-partial-400`.
  `curl=28` / `http=000` at 180s is
  `flow-refresh-discover-budget-timeout`. Instant
  `Subprocess capacity exhausted` is `flow-refresh-capacity-502`.
  `curl: (7)` then fallback is `flow-refresh-connect-refused`.
  `Result=signal` is deploy stop-clean. Auth failure, quota text,
  and any non-5xx completed provider error stay a hard 400. If
  `/health/lite` is down, or a Turso `SELECT 1` fails in the same
  minute, stand down.
- **Remediation (code):** when the only miss is that 5xx and nothing
  was scored, set `error` to `discover server shed`. The wrapper
  returns exit 75 and the oneshot exits 0 with a warn health row. It
  does not retry the POST and does not launch a direct `discover.py`.
  A scored name still returns 200. Quota exhaustion, auth failure,
  and any non-5xx provider error still set the hard error and the
  oneshot still exits 1. Do not `reset-failed`. The next timer after
  deploy is enough.
- **Regression:**
  `scripts/tests/test_discover.py::test_options_flow_server_error_sheds_instead_of_failing_the_oneshot`,
  `test_only_darkpool_server_error_sheds_instead_of_failing_the_oneshot`,
  `test_server_error_mixed_with_a_provider_outage_stays_a_hard_error`,
  `scripts/tests/test_run_flow_refresh_wrapper.py::test_discover_server_400_sheds_without_retry_or_fallback`,
  `test_discover_provider_outage_400_still_fails_the_unit`.
- **Code:** `scripts/discover.py` (`_provider_error_key`,
  `_is_server_failure`, `_apply_provider_failures`),
  `scripts/run_flow_refresh.sh` (`_is_server_shed`).

---

## orders-sync-capacity-shed-stale

**Autonomous `orders-sync` loop pages P1 `kind=stale` during RTH when
`ib_orders.py` is refused by the general subprocess lane and never
heartbeats.** Peak: 2026-08-24 19:30Z, page `60096761…`, 19m silent
(window 10m) while market open.

- **Mechanism:** FastAPI's 5-min `_orders_sync_loop` spawns
  `ib_orders.py --sync` (general lane, cap 3). Scan storms (gex, vcg,
  cri, breadth, portfolio-sync) pin all 3 slots. The tick logs
  `Subprocess capacity exhausted` and returns; `service_cycle` lives
  inside the unspawned script, so `updated_at` freezes. Two consecutive
  sheds trip the 10-min stale window. `/health/lite` stays 200 /
  authenticated. `ib_orders.py` is not on the reserved order lane
  (R-048 is kill-switch / place / manage / cancel only).
- **Discriminating check:** radon-api journal
  `orders-sync loop: running ib_orders.py --sync` then
  `Subprocess capacity exhausted for ib_orders.py (3 active, lane cap 3,
  hard cap 4)` at 5-min cadence; `service_health.orders-sync` `state=ok`
  with `updated_at` older than 10m; `/health/lite` authenticated;
  fill-monitor / portfolio-sync / relay still fresh. Grouped IB 2FA /
  unreachable is a different class. Deploy stop-clean is
  `Result=signal` on units, not this loop.
- **Remediation (code):** retry capacity shed
  (`ORDERS_SYNC_SHED_RETRIES=2`, `ORDERS_SYNC_SHED_RETRY_DELAY_SECS=8`).
  Persistent shed heartbeats `warn` over `api.db_http` (R-170: lane full
  is not a writer fault; R-216: never `ok`) so `_check_stale` cannot page;
  the next 5-min tick retries the sync. Real misses heartbeat `error`
  (not `ok`) so silence cannot page. Do not put `ib_orders.py` on the
  reserved order lane.
- **Regression:**
  `test_orders_sync_loop.py::test_orders_sync_tick_retries_capacity_shed_then_succeeds`,
  `test_orders_sync_tick_capacity_shed_heartbeats_without_claiming_ok`,
  `test_orders_sync_tick_real_failure_does_not_stamp_ok`.
- **Code:** `scripts/api/server.py` (`_orders_sync_tick`,
  `_heartbeat_orders_sync_skip`).

---

## orders-sync-miss-stale

**Autonomous `orders-sync` loop pages P1 `kind=stale` during RTH when
`ib_orders.py --sync` fails or the FastAPI pool is down while the
gateway stays up, and the tick never heartbeats.** Peak: 2026-09-04
16:35Z, page `99dad5ec…`, 15m silent (window 10m) while market open.

- **Mechanism:** `_orders_sync_tick` only heartbeated capacity shed.
  `service_cycle("orders-sync")` lives inside `ib_orders.py`, so a
  30s subprocess timeout, a non-shed script miss, or a skip because
  `_pool_has_any_connection()` is false writes nothing. Two 5-min
  ticks freeze `updated_at` past the 10-min open window. `/health/lite`
  stays 200 / authenticated; fill-monitor / portfolio-sync / relay stay
  fresh; grouping does not fire (`auth_state` is not `awaiting_2fa` /
  `unreachable`).
- **Discriminating check:** only `orders-sync` stale; `/health/lite`
  authenticated; sibling IB writers fresh; radon-api journal
  `orders-sync loop: sync failed:` (timeout or script error) or
  `pool disconnected` with the gateway TCP probe still listening.
  Capacity-shed lines are the sibling case. Grouped IB 2FA /
  unreachable is a different class. Deploy stop-clean is
  `Result=signal` on units, not this loop.
- **Remediation (code):** heartbeat `error` (never `ok`) on a non-shed
  miss and on a pool skip while the gateway TCP probe is up, so
  `_check_stale` cannot page silence and the error bucket names the
  miss. Gateway down / `upstream_dead` stays silent so IB-outage
  grouping can still page stale. Do not restart-flap.
- **Regression:**
  `test_orders_sync_loop.py::test_orders_sync_tick_script_timeout_heartbeats_error`,
  `test_orders_sync_tick_pool_disconnected_gateway_up_heartbeats`,
  `test_orders_sync_tick_skips_when_pool_disconnected`,
  `test_orders_sync_tick_real_failure_does_not_stamp_ok`.
- **Code:** `scripts/api/server.py` (`_orders_sync_tick`,
  `_heartbeat_orders_sync_skip`).

---

## orders-sync-cloud-gateway-down-stale

**Autonomous `orders-sync` pages P1 `kind=stale` during an operator hold
when the last heartbeat is the cloud-mode gateway-down string.** Peak:
2026-10-16 18:50Z, page `0607c7011bbec0468c17fef4ec2f0585`, silent for 16m
(window 10m) while the market was open.

- **Mechanism:** `_run_ib_script_with_recovery` rewrites a connection
  failure in cloud mode to `IB Gateway is not responding (cloud mode).
  Check remote host and Tailscale.` `_orders_sync_tick` heartbeated that
  as `sync-failed` / `state=error` at 18:33:41Z. The pool then dropped.
  Later ticks took the gateway-down skip and wrote nothing, so
  `updated_at` froze. `_IB_SHAPED_PATTERNS` did not contain that phrase,
  so the stale row was not IB-caused. Operator hold (set 18:40:20Z,
  `held: true`, `auth_state=unreachable`, `port_listening=false`) only
  absorbs IB-caused failures, and the per-service P1 fired at 18:50Z.
  `portfolio-sync` was stale with no `last_error` and would have grouped.
  `ib-watchdog` stayed `ok` and named the hold. `:8321/health/lite`
  database stayed `up`.
- **Detection:** `service_health.orders-sync` `state=error`, `updated_at`
  older than 10m, `last_error.message` contains `IB Gateway is not
  responding`. `/health` `ib_gateway.operator_hold.held` is true, or
  `auth_state` is `unreachable` with `port_listening` false. Intraday
  bucket shows `orders-sync stale fired=True` after one hysteresis cycle.
- **Discriminating check:** the latched text is the cloud-mode or
  lock-aware "not responding" string, not a timeout and not an execution
  fact conflict. A timeout while the gateway TCP probe is up and
  `/health/lite` is authenticated is `orders-sync-miss-stale`. Capacity
  shed lines are `orders-sync-capacity-shed-stale`. Do not `radon restart`
  during a hold.
- **Remediation (code):** a confirmed gateway-down sync result stays
  silent (no heartbeat), same as the pool-disconnected gateway-down skip.
  The same phrases count as IB-shaped, so a row that already latched
  them is absorbed during an operator hold and grouped with other IB
  failures otherwise. A real miss while the gateway is up still
  heartbeats `error`.
- **Regression:**
  `test_orders_sync_loop.py::test_orders_sync_tick_confirmed_gateway_down_stays_silent`,
  `test_grouping_operator_hold.py::test_cloud_gateway_down_stale_is_absorbed_during_a_hold`,
  `test_grouping_operator_hold.py::test_execution_fact_conflict_still_pages_during_a_hold`,
  `test_grouping.py::TestUnreachableCopyAndNonIbDiscriminator::test_cloud_mode_not_responding_groups_when_unreachable`.
- **Code:** `scripts/api/server.py` (`_orders_sync_failure_is_gateway_down`,
  `_orders_sync_tick`), `scripts/watchdog/grouping.py`
  (`_IB_SHAPED_PATTERNS`).

---

## flow-report-ticker-capacity-502

**Operator `/flow-analysis/{TICKER}` ANALYZE returns instant HTTP 502
`Subprocess capacity exhausted` while the hero stays on ANALYZING.** Peak:
2026-08-27, JOBY.

- **Mechanism:** `POST /flow-analysis/{ticker}` runs `flow_report.py` on the
  general `run_script` lane (hard cap 4 / lane cap 3). Hourly scans and the
  sibling `GET /informed-flow/{ticker}` spawn pin the lane. `_claim_subprocess_slot`
  is fail-fast, so ANALYZE 502s in milliseconds. `/health/lite` stays 200.
  The ticker hook then sets `status=error` with no cached report; SignalBadge
  treated error-without-verdict as ANALYZING and rendered the raw
  `Radon API 502: …` string.
- **Discriminating check:** UI `Radon API 502: Subprocess capacity exhausted`
  under an ANALYZING hero; radon-api
  `Subprocess capacity exhausted for flow_report.py (3 active, lane cap 3,
  hard cap 4)`; informed-flow panel still populated; `/health/lite` 200.
  Script-failed 502 logs `Script flow_report.py failed (code 1)` and takes
  seconds. Portfolio-tab `POST /flow-analysis` cooldown path is
  `flow-refresh-capacity-502`.
- **Remediation (code):** retry capacity shed on the ticker POST
  (`FLOW_REPORT_SHED_RETRIES` is 12,
  `FLOW_REPORT_SHED_RETRY_DELAY_SECS` is 5 seconds, backoff capped at
  20 seconds). That chain is not the orders-sync pair
  (`ORDERS_SYNC_SHED_RETRIES` 2, `ORDERS_SYNC_SHED_RETRY_DELAY_SECS` 8
  seconds). Paging stops at `--deadline-epoch` so a shed retry cannot
  start a new full budget. Persistent shed still 502. UI maps the capacity string to
  operator copy and shows `Scan failed` instead of ANALYZING.
- **Regression:**
  `test_flow_report_capacity_shed.py::test_flow_report_retries_capacity_shed_then_succeeds`,
  `test_flow_report_persistent_capacity_shed_still_502`,
  `test_flow_report_real_script_failure_does_not_retry`,
  `web/tests/flow-report-capacity-error.test.tsx`,
  `web/e2e/flow-analysis-ticker.spec.ts` (`capacity 502 shows scan failed`).
- **Code:** `scripts/api/server.py` (`_run_script_retrying_capacity`,
  `run_flow_report`); `web/lib/flowReportError.ts`;
  `web/components/flow-analysis/TickerFlowReport.tsx`.

---

## flow-analysis-truncated-scoring-cache

**`/flow-analysis/{TICKER}` shows a fresh `fetched_at` / `cache_meta.is_stale:
false` while Daily Dark Pool History mixes ~900-print days with ~19k-print
days.** Peak: 2026-09-10, SNDK. Cache TTL is not the failure; the immutable
dark-pool rows are truncated.

- **Mechanism:** `discover.DISCOVER_DARKPOOL_MAX_PAGES = 2` walks UW and
  wrote the sample as schema-v2 complete. `fetch_flow` treats closed days
  as immutable and never re-fetches a hit, so the ticker report freezes
  the scoring sample as the session.
- **Discriminating check:** a closed day with `num_prints` in 500..1000
  beside a 40-page-cap day (~19k) on the same ticker; on-disk
  `data/darkpool_cache/{TICKER}_{date}.json` has `schema: 2` and no
  `complete: true` (or `complete: false`).
- **Remediation (code):** persist `complete`; flow consumers
  `require_complete=True`; legacy 500..1000 v2 rows miss; discover may
  reuse incomplete samples.
- **Regression:**
  `test_darkpool_cache.py::TestScoringWalkIsNotAFullDay`,
  `TestFetchFlowUsesCache::test_legacy_two_page_cache_is_refetched`,
  `test_fetch_flow.py::TestDarkpoolPagination::test_two_page_scoring_walk_is_not_cacheable`,
  `test_discover.py::test_capped_scoring_walk_is_not_served_as_a_full_day`.
- **Code:** `scripts/utils/darkpool_cache.py`; `scripts/fetch_flow.py`
  (`walk_darkpool`); `scripts/discover.py` (`fetch_darkpool_multi`).

---

## mktnews-upstream-ws-refused

**Symptom:** the headline tape keeps printing while the `service_health` row
`mktnews-hub` is `error` (banner, `/api/service-health`). Not a contradiction:
`radon-mktnews.service` (`scripts/mktnews/hub.js`) polls the vendor's flash
REST lane every `FLASH_POLL_MS` (60s) while the upstream WebSocket is down,
and keeps the row `error` on purpose because the WS outage still needs an
operator. 2026-08-30: the VPS dial was refused for 16+ minutes at the vendor's
Cloudflare edge while other networks connected fine.

**Discriminate** before touching the unit:
`journalctl -u radon-mktnews.service --since -30min | grep -E 'close|reconnect attempt|error|flash poll|idle'`

- `close <code>` + `reconnect attempt=N` repeating and `flash poll fed N
  print(s)` present → WS lane refused, REST lane alive. Vendor edge or VPS
  egress-IP problem, not the hub.
- No `flash poll` lines and no frames → both lanes down. Compare reachability
  of the vendor host from the VPS and from the laptop.
- `idle: no upstream frame for` → the socket was accepted but went silent;
  the hub terminates and redials by itself.

**Action:** a restart does not fix a refused dial (same egress IP, same edge).
Confirm the vendor is reachable off-net. If only the VPS is blocked the fix is
on the vendor-edge or egress-IP side, which is operator-only (external
console); nothing in the repo changes it. The row clears itself on
`upstream open`. Do not raise the `mktnews-hub` window to hide the state.

**Regression:** `scripts/mktnews/upstream-down-fallback.test.js` ("flash poll
fallback while the upstream WS is down", "clients admitted during an outage
are told the upstream is down"); `scripts/mktnews/rel155-upstream-liveness.test.js`.

---

## service-health-degraded / service-down (generic cases)

`service-health-degraded`: `/api/service-health` body lists failing rows (error,
or stale scheduled). Cross-check `scripts/watchdog` cooldowns before paging —
this class is usually one writer, not an outage. Remember: a row's state is the
WRITER's health, never the content of the last event it dispatched.

Discriminate **registration-gap** vs **writer-down** before restarting a unit.
Python cannot write `state=stale`; `/api/service-health` only coerces an `ok`
row past its freshness window. So:

- **registration-gap:** coerced `stale` + raw DB `state=ok` + `last_error` null
  + `updated_at` matching the last timer fire. The writer ran. The name is
  missing from `SERVICE_FRESHNESS_WINDOWS` (or the window is the 1h default).
  Register the cadence. Do not restart the unit.
- **writer-down:** raw DB `state=error`, non-null `last_error`, or `updated_at`
  never / far past the real cadence. Inspect the unit and logs.
- **retired watcher:** raw DB `service=dropbox-research` with `state=error` is
  not writer-down. See [retired dropbox research health](#retired-dropbox-research-health).

The classifier suppresses EXPECTED states (2026-08-04 false-P2): `stale` rows
while the market is closed (RTH-only writers quiet off-hours), and `error` rows
whose own `last_error.next_attempt_at` circuit-breaker embargo is still in the
future (e.g. the cash-flow-sync 24h Flex embargo). Suppressed rows travel in
the incident evidence as `suppressed_expected`. Errors without embargo metadata
classify at any hour; an expired embargo classifies again.
Related guard: `cash_flow_sync` caps soft-failure retries at 3 SendRequests per
ET day (`MAX_SOFT_ATTEMPTS_PER_ET_DAY`) so a timing-out Flex service cannot
burn the sliding-window budget all evening.

The PAGING watchdog (`scripts/watchdog/check.py:_check_error`) applies the same
embargo rule independently of the incident classifier: an `error` row whose
`last_error.next_attempt_at` is in the future fires through hysteresis (so the
operator learns about it once) and then stays quiet until the deadline passes.
Without this, a 24h Flex breaker produced one digest entry per hourly cycle —
`cash-flow-sync ×21` on 2026-08-06 — because `notify._enqueue_digest` batches
every fired outcome while `cooldown_allows_fire` only gates Pushover. A `×N`
count on a latched daily handler is cycles-since-latch, never N incidents.

`service-down`: `:8321/health/lite` connection-refused. Check
`systemctl status radon-api` and journald; remember: a cleanly stopped unit
will NOT `Restart=always` back (`radon restart` respects the 2FA lock). A
Gateway stop or 2FA cycle does not take radon-api down (no `PartOf=` since
44e89e1b, `After=` ordering only), so api connection-refused after a Gateway
cycle is its own fault, not a cascade.

---

## flex-sftp-connection-storm

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) with `kex_exchange_identification: read: Connection reset
by peer` on the tail of a multi-file pull.** Peak: 2026-09-11 12:30Z,
page `c24fb393…`. Equity Summary at 07:30 ET had already ingested.

- **Mechanism:** IBKR never removes files from `outgoing`, so every timer
  fire re-lists a growing directory. `pull_gpg` opened one OpenSSH sFTP
  session per file. Around ~20 files IBKR rate-limits the SSH handshake and
  resets kex on the tail gets; the oneshot heartbeats
  `one or more files rejected` and exits 1. TCP :22 stays up. A single
  `sftp -b` batch with every `get` in one session pulls the same set
  cleanly (~10s for 20 files). A `cd outgoing` + `get outgoing/<name>`
  doubles the remote path (`/joemcc/outgoing/outgoing/... not found`) —
  batch gets must keep the login-cwd relative path the old single get used.
- **Detection:** journald `sftp_get_failed:…kex_exchange_identification`
  / `Connection reset by 64.190.196.110 port 22` on the newest
  Trade_History / Equity names; earlier files in the same run land in
  `/var/lib/radon/flex-inbox`; `systemctl status radon-flex-pull` →
  `Result=exit-code`; edge and `:8321/health/lite` stay up. Cash-flow
  path may already be `ok` from the 07:30 fire.
- **Discriminating check:** `flex_sftp_pull.py --list-only` succeeds;
  a one-session batch of every listed `get` succeeds; the same set pulled
  one-file-per-session reproduces the kex reset on the tail. If even a
  single `ls` resets kex → upstream IBKR lockout, stand down and wait.
- **Remediation (code):** `pull_gpg_batch` — one sFTP session for every
  get, transient kex/reset retries with backoff, `SFTP_TIMEOUT_SECS=90`.
  Do not SendRequest. After deploy: `radon unit restart radon-flex-pull.service`.
- **Regression:**
  `test_flex_sftp_pull.py::test_multi_file_delivery_uses_one_sftp_get_session`,
  `test_flex_sftp_pull.py::test_transient_kex_reset_retries_batch_get`.
- **Code:** `scripts/flex_sftp_pull.py` (`pull_gpg_batch`, `_is_transient_sftp`).

---

## flex-pull-ingest-timeout

**`radon-flex-pull.service` oneshot pages P1 `Result=timeout` (`NRestarts=0`)
on the Tue..Sat 07:30 ET fire.** Peak: 2026-09-15 11:35Z, page `68388b70…`.

- **Mechanism:** IBKR never removes deliveries from `outgoing`, so a morning
  ls returns the full history (24 `.pgp` files on 2026-09-15: 12 Equity_Summary
  + 12 Trade_History). The puller walked alphabetical oldest-first, re-pulled
  duplicates, then ran NEW statement ingest (each `perf_twr` ~60s).
  `TimeoutStartSec=120` SIGTERM'd mid-second Equity_Summary
  (11:30:01Z → 11:32:01Z, `ExecMainStatus=15`). `Type=oneshot` has no
  `Restart=`, so `NRestarts=0`. No `flex-pull` heartbeat (kill sat inside
  ingest; prior row stayed 2026-09-12). IB unused; `/health/lite` stayed up.
- **Detection:** `systemctl show radon-flex-pull.service -p
  Result,NRestarts,ExecMainStartTimestamp,InactiveEnterTimestamp` →
  `timeout` / `0` / span exactly `TimeoutStartSec`; journal shows
  `[perf_twr] Wrote` then a second statement-shape WARN with no run-end
  heartbeat; edge and `:8321/health/lite` up. `service_health.flex-pull`
  may still be an older `error`/`ok` row.
- **Discriminating check:** `Result=timeout` with ExecMainStart→Inactive
  equal to `TimeoutStartSec` and mid-ingest journal (perf_twr / statement
  shape) with no `[flex-pull]` terminal heartbeat. `Result=signal` is deploy
  stop-clean (do not raise the budget). sFTP auth/host-key abort is
  `Result=exit-code` with a health `error` row. kex / connection-reset GET
  failures on leftover history after a same-morning applied delivery is
  `flex-pull-sftp-get-reset`. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** wall-clock `SWEEP_BUDGET_S=780` with newest-first
  ordering so a budget stop still lands today's statement; SIGTERM→SystemExit
  unwind heartbeats `class=timeout`. `TimeoutStartSec=900` covers the budget
  plus one in-flight `INGEST_HEADROOM_S=90`. `FLEX_CLAIM_STALE_AFTER_S` raised
  to 20 min so it stays above the start timeout and below the 07:30→08:30
  gap. Do not restart-flap the hung run; the 08:30 ET timer retries. After
  the fix deploys, `systemctl reset-failed radon-flex-pull.service` clears
  the sticky timeout latch if the retry has not yet fired.
- **Regression:**
  `test_flex_pull_ingest_timeout.py::TestSweepBudget`,
  `test_flex_pull_ingest_timeout.py::TestSigtermHeartbeat`,
  `test_systemd_services.py::TestFlexPullScanBudget`.
- **Code:** `scripts/flex_sftp_pull.py` (`SWEEP_BUDGET_S`, `order_for_ingest`,
  `install_sigterm_unwind`), `cloud/services/radon-flex-pull.service`,
  `scripts/db/writer.py` (`FLEX_CLAIM_STALE_AFTER_S`).

---

## flex-pull-sftp-get-reset

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on the 08:30 ET retry after leftover `outgoing` GETs RST.** Peak: 2026-09-17
12:35Z, page `e8da0c53…`. Next timer ~24h.

- **Mechanism:** IBKR never removes deliveries from `outgoing`. 07:30 ET
  applied today's Equity_Summary + Trade_History (`flex_deliveries` `applied`
  11:30Z). 08:30 ET is the empty-dir list-dir retry, so it re-GETs the full
  history. After the current statements (cash-flow-sync `ok` 12:30:39Z)
  OpenSSH RST'd the tail (`sftp_get_failed` /
  `kex_exchange_identification: read: Connection reset by peer` on
  20260903..20260828). Each GET exception set `failed=True`; the oneshot
  heartbeated `one or more files rejected` and exited 1. `Type=oneshot` has
  no `Restart=`. Edge and `:8321/health/lite` stayed up; Python Turso canary
  52 ms.
- **Detection:** `systemctl show radon-flex-pull.service -p
  Result,NRestarts,ExecMainStartTimestamp,InactiveEnterTimestamp` →
  `exit-code` / `0` / span tens of seconds (not `TimeoutStartSec`); journal
  `[flex-pull] … sftp_get_failed:…kex_exchange_identification`;
  `service_health.flex-pull` error `one or more files rejected`. Today's
  `flex_deliveries` rows stay `applied` from 07:30.
- **Discriminating check:** `Result=exit-code` with kex / connection-reset
  GET failures on files older than the last completed session, after a
  same-morning applied delivery. Host-key / auth abort is still fail-closed.
  `Result=timeout` with ExecMainStart→Inactive equal to `TimeoutStartSec` is
  `flex-pull-ingest-timeout`. If `/health/lite` is down too → API, stand down.
- **Recovery decision:** use the [canonical Flex delivery coverage rule](cloud-services.md#flex-sftp-pull-radon-flex-pulltimer)
  before standing down a historical GET failure. A same-morning success alone
  is insufficient: a different query or missing/unparseable delivery date is
  not covered. Host-key, auth, decrypt and ingest failures remain errors.
  Do not restart-flap; the next timer retries. After a verified repair deploy,
  `reset-failed` clears the latch if the retry has not fired (the unit is not
  on `RERUNNABLE_ONESHOT_UNITS`).
- **Regression:**
  `test_flex_pull_sftp_get_reset.py::test_current_duplicate_then_kex_reset_on_history_exits_zero`,
  `test_kex_reset_on_every_get_without_a_current_statement_still_errors`,
  `test_host_key_failure_on_get_still_fails_closed`,
  `test_kex_reset_classifier_matches_the_unit_journal`.
- **Code:** `scripts/flex_sftp_pull.py` (`_covered_historical_delivery`, `_run`).

---

## flex-pull-twr-degraded-exit

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on the Tue..Sat 07:30 ET fire after today's Activity statement is applied.**
Peak: 2026-09-16 11:35Z, page `5a2eb828…`.

- **Mechanism:** newest-first ingest of `Equity_Summary_in_Base.20260915`
  ran `cash_flow_sync --from-file` (exit 0) then
  `perf_twr_builder.build_and_persist`. TWR persisted and returned
  `status=degraded`. `ingest_xml` treated any TWR status other than
  `ok`/`stale` as `ok: False`, released the claim, and
  `flex_sftp_pull` raised `ingest_failed`. IBKR then RST'd kex on older
  `outgoing` files (`sftp_get_failed` / `Connection reset by peer`);
  any file error fails the oneshot. `Type=oneshot` has no `Restart=`,
  so `NRestarts=0`. `radon-perf-twr` published `status=ok` three
  minutes later. Edge and `:8321/health/lite` stayed up.
- **Detection:** journal `[flex-pull] … ingest_failed:{… 'cash_exit': 0,
  'twr_status': 'degraded' …}` then `sftp_get_failed` /
  `kex_exchange_identification`; `systemctl show` → `exit-code` / `0`;
  ExecMainStart→Inactive ~2 min, not `TimeoutStartSec`.
- **Discriminating check:** `cash_exit=0` with `twr_status=degraded`
  (this case). `Result=timeout` with no terminal heartbeat is
  `flex-pull-ingest-timeout`. `ingest_failed` with
  `outcome=coverage_unverified` and `classified_as=trades` is
  `flex-pull-trade-coverage`. Host-key / auth abort is still
  `Result=exit-code` with no ingest. If `/health/lite` is down too →
  API, stand down.
- **Remediation (code):** activity ingest is `ok` after cash exit 0;
  TWR status is reported, not a delivery failure (REL-220; TWR
  exceptions still release the claim). Transient `sftp_get_failed`
  (kex RST / connection reset / timed out) does not fail the oneshot
  only when a strictly newer statement from the same account and query
  was applied or confirmed duplicate in this sweep. Newest-file RST still
  fails. A reset on a different query is not covered by this one. Do not restart-flap; the 08:30 ET timer retries. After
  deploy, `systemctl reset-failed radon-flex-pull.service` if the
  retry has not yet fired.
- **Regression:**
  `test_flex_delivery_ingest_atomicity.py::TestActivityShortCircuit::test_degraded_twr_after_cash_success_still_applies_the_claim`,
  `test_flex_sftp_pull.py::test_historical_sftp_rst_after_newest_ingest_does_not_fail_the_oneshot`,
  `test_flex_sftp_pull.py::test_historical_sftp_rst_after_duplicate_newest_does_not_fail_the_oneshot`,
  `test_flex_sftp_pull.py::test_sftp_rst_on_the_newest_statement_still_fails_the_oneshot`.
- **Code:** `scripts/flex_delivery_ingest.py` (`_apply_classified`),
  `scripts/flex_sftp_pull.py` (`_is_transient_sftp_get`).

---

## flex-pull-coverage-keepalive-reset

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when an applied Trade_History coverage read hits a stale Hrana keep-alive.**
Peak: 2026-10-16 11:35Z, page `c9633615…`. ExecMain 11:30:00Z to 11:31:10Z,
about 70s, not `TimeoutStartSec`. Next timer is the 08:30 ET retry.

- **Mechanism:** the activity statement's cash-flow heartbeat is the thread's
  first Hrana call (`record_service_health` → `scripts/db/hrana_http.py`).
  `perf_twr` then runs on libsql for tens of seconds, and the peer drops the
  idle keep-alive. The next file is an already-applied Trade_History
  duplicate. `delivery_rows_present` reuses that socket. `getresponse`
  raises `RemoteDisconnected: Remote end closed connection without response`
  because `_pooled_open` retried a dead socket only when `request()` itself
  raised. `ingest_xml` maps any coverage-read exception to
  `coverage_unverified` and does not replay the claim. The oneshot exits 1.
  The activity cash-flow sync in the same run still finishes `ok`.
  `:8321/health/lite` stays up.
- **Detection:** journal `[flex-ingest] duplicate coverage unavailable:
  RemoteDisconnected: Remote end closed connection without response` then
  `ingest_failed` with `outcome=coverage_unverified` and
  `classified_as=trades`. No `Flex aggregate disagrees` line.
  `systemctl show` → `exit-code` / `NRestarts=0` / `ExecMainStatus=1`.
- **Discriminating check:** the coverage read raises `RemoteDisconnected`
  (connection closed before a status line) and Turso answered other calls
  in the same run, or a same-minute Python `SELECT 1` / `:8321/health/lite`
  `database=up` succeeds. That is this case. A real row gap
  (`delivery_rows_present` false, quantity or exec-id mismatch) is
  `flex-pull-trade-coverage`, `flex-pull-bag-envelope-as-stock`, or
  `flex-pull-live-exec-id`. `Result=timeout` is
  `flex-pull-ingest-timeout`. kex / connection-reset on GET is
  `flex-pull-sftp-get-reset`. If `/health/lite` is down too → API, stand
  down. If the Turso canary fails too → platform, stand down.
- **Remediation (code):** `getresponse` connection reset on a reused socket
  closes the pool and retries an explicit SELECT-only pipeline once on a fresh socket. Writes, mixed pipelines and unparsed SQL are never replayed after an unknown outcome. A fresh
  socket that dies still raises. A reset while reading a body that already
  started is not retried. Do not replay the delivery. Do not restart-flap;
  the 08:30 ET timer retries. After deploy,
  `systemctl reset-failed radon-flex-pull.service` if that retry has not
  yet fired. The API sister `scripts/api/db_http.py` retains its separate transport. This page used the oneshot transport.
- **Regression:**
  `scripts/tests/test_hrana_http_keepalive.py::test_reused_socket_closed_before_status_retries_once`,
  `test_fresh_socket_closed_before_status_does_not_open_another`,
  `test_reused_close_and_fresh_retry_close_raises_once`.
- **Code:** `scripts/db/hrana_http.py` (`_pooled_open`).

---

## flex-pull-coverage-unread

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
when a duplicate coverage read drops the Turso connection.** Peak:
2026-10-16 11:35Z, page `c96336153e8157df025f71943e1824c9`. The 07:30 ET
fire. The 08:30 ET retry exited 0 in about 38s. Span of the failed fire
was minutes, not `TimeoutStartSec`. `:8321/health/lite` stayed
authenticated and `database` up. This page predates the one-retry
contract. Ingest does not return `coverage_unread`. A transport line
that is still unread after that retry is
`flex-pull-coverage-read-disconnect`.

- **Mechanism:** newest-first applied today's activity statement
  (`perf_twr` wrote and mirrored). An already-applied Trade_History
  duplicate then called `delivery_rows_present`. Hrana raised
  `RemoteDisconnected: Remote end closed connection without response`.
  `ingest_xml` caught every verification exception and returned
  `coverage_unverified` with
  `applied delivery lacks verified persisted-row coverage; operator
  reconciliation required`. The puller treats `ok: False` as
  `ingest_failed`, heartbeats `one or more files rejected`, and exits 1.
  `Type=oneshot` has no `Restart=`, so `NRestarts=0`. The claim stays
  `applied`. The read never saw the journal, so this is not a row gap.
- **Detection:** journal `[flex-ingest] duplicate coverage unavailable:
  RemoteDisconnected: Remote end closed connection without response`
  then `[flex-pull] … ingest_failed:{… 'outcome': 'coverage_unverified',
  'classified_as': 'trades' …}`. `systemctl show` on that invocation is
  `exit-code` / `NRestarts=0`. The next timer is `Result=success`.
- **Discriminating check:** the coverage exception is a transport blip
  (`RemoteDisconnected`, hrana `TimeoutError: The read operation timed
  out`, connection reset) on an applied duplicate. Python Turso canary
  succeeds, or a same-minute sibling write (here `perf_twr` mirrored)
  succeeded, and `/health/lite` `database` is `up`. Canary fail is a
  Turso platform outage: stand down, do not restart-flap.
  `delivery_rows_present` returning false, a statement error (`no such
  column`), or `duplicate coverage verification budget exhausted` stays
  `coverage_unverified` (`flex-pull-trade-coverage` or operator
  reconciliation). `twr_status=degraded` is `flex-pull-twr-degraded-exit`.
  `Result=timeout` is `flex-pull-ingest-timeout`.
- **Remediation (code), superseded by bounded retries:** retry a dropped
  coverage read once and require actual persisted-row confirmation. A
  recovered read returns `outcome=duplicate` and can report an ok cycle.
  Persistent unread coverage remains `coverage_unverified` and exits 1.
  Claims remain applied and cash/journal ingestion is never replayed.
  This replaces the earlier nonfatal `coverage_unread` policy; see
  `flex-pull-coverage-read-disconnect` for the current retry contract.
- **Regression:**
  `scripts/tests/test_flex_pull_coverage_unread.py`.
- **Code:** `scripts/flex_delivery_ingest.py` (`_is_transient_coverage_read`,
  `ingest_xml`), `scripts/flex_sftp_pull.py` (`coverage_unread`).

---

## flex-pull-trade-coverage

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after today's Activity statement is applied, on a historical Trade_History
duplicate.** Peak: 2026-09-22 11:35Z, page `e1297eea…`.

- **Mechanism:** newest-first applied the 2026-09-21 Equity_Summary
  (`perf_twr` wrote, cash exit 0). `Trade_History.20260904` was already
  an applied claim. `delivery_rows_present` required every Flex tradeID
  in `journal.payload.ib_exec_id`. 106 of 127 matched. The other 21 were
  absent because rehydrate's individual-fill path books nothing when
  those fills already match the contract-day quantity and notional, and
  the claim was still marked applied. `ingest_xml` returned
  `coverage_unverified`, the puller exited 1, and older files then hit
  IBKR kex RST. `Type=oneshot` has no `Restart=`, so `NRestarts=0`.
  Span was about 3 min, not `TimeoutStartSec`. `:8321/health/lite` stayed up.
- **Detection:** journal `ingest_failed:{… 'outcome': 'coverage_unverified',
  'classified_as': 'trades' …}` then historical `sftp_get_failed` /
  `kex_exchange_identification`. `systemctl show` → `exit-code` / `0`.
- **Discriminating check:** `classified_as=trades` and
  `outcome=coverage_unverified` on an applied duplicate whose missing
  Flex tradeIDs are covered by individual IB fills (this case).
  A preceding `[flex-ingest] duplicate coverage unavailable:` line
  (`RemoteDisconnected`, a read timeout, or a connection reset) means
  the coverage read never compared rows. That is
  `flex-pull-coverage-read-disconnect`: the read was already retried
  once, the oneshot still exits 1, and it is not a missing-row gap.
  Do not reconcile from that line and do not replay the delivery.
  A Flex `ibExecID` that is the live five-part `ib_exec_id` minus the
  trailing `.01` is `flex-pull-live-exec-id`.
  `twr_status=degraded` is `flex-pull-twr-degraded-exit`.
  `classified_as=activity` with `outcome=coverage_unverified` is
  `flex-pull-activity-nav`.
  `Result=timeout` is `flex-pull-ingest-timeout`. A quantity gap equal
  to same-day BAG envelopes (`right='?'` or a Spread/BAG structure, no
  strike) is `flex-pull-bag-envelope-as-stock`. An uncovered exec, or a
  quantity or notional disagreement that remains after those envelopes
  are excluded, stays unverified and is operator reconciliation, not
  this fix. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** after the bounded journal walk exhausts, pending
  Flex executions are covered when individual-fill reconciliation returns
  no uncovered executions and no disagreements. Disagreements and truly
  missing execs still fail the oneshot. Do not replay the delivery. Do not
  restart-flap; the 08:30 ET timer retries. After deploy,
  `systemctl reset-failed radon-flex-pull.service` if that retry has not
  yet fired.
- **Regression:**
  `test_rel226_delivery_coverage.py::test_applied_trade_duplicate_covered_by_individual_fills_is_confirmed`,
  `test_rel226_delivery_coverage.py::test_trade_duplicate_disagreement_stays_unverified`,
  `test_rel226_delivery_coverage.py::test_trade_duplicate_uncovered_day_stays_unverified`.
- **Code:** `scripts/flex_delivery_ingest.py` (`delivery_rows_present`).

---

## flex-pull-bag-envelope-as-stock

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after a stock assignment whose Flex quantity matches the stock fill, because
same-day BAG envelopes were summed as stock.** Peak: 2026-09-29 12:35Z,
page `a7d2483d17687fb7f327d2e22fe1b0bc`. Same file failed again 2026-09-30
11:31Z and 12:30Z. Span about 50s, not `TimeoutStartSec`. `:8321/health/lite`
stayed authenticated.

- **Mechanism:** `Trade_History.20260925` is an applied duplicate. Flex
  trade `1000000001` is SPCX stock, 1000 shares at $149
  (notional 149,000), the 149-put assignment. The journal stock row
  matches that fill (`0000abcd.00000001.02.01`). Four combo envelopes
  the same day (`right='?'`, structure `Long Spread (BAG)`, 50+20+19+11
  contracts, net prices -0.15/-0.41) have no strike, so `_fill_contract`
  maps them to `SPCX|STK`. Signed qty becomes 1100 and notional
  148,972 ($28 light, the envelopes' net debit). `rehydrate_from_executions`
  flags a disagreement, `delivery_rows_present` returns false, and the
  oneshot exits 1 on `coverage_unverified` / `classified_as=trades`.
  The option legs (puts and calls with strike and right) stay on their
  own contract keys and are not the gap. `Type=oneshot` has no `Restart=`.
- **Detection:** journal `Flex aggregate disagrees with individual fills`
  for `SPCX|STK` with `flex_qty=1000`, `fills_qty=1100`,
  `flex_notional=149000`, `fills_notional=148972`,
  `flex_exec_ids=['1000000001']`, then
  `ingest_failed` `outcome=coverage_unverified` `classified_as=trades`
  on `U0000000.Trade_History.20260925.20260925.xml.pgp`.
  `systemctl show` → `exit-code` / `NRestarts=0`. The 07:30 ET run and
  the 08:30 ET retry both log it.
- **Discriminating check:** the qty gap equals the same-day BAG contract
  count (here 100) and the notional gap equals those envelopes' signed
  debit (here $28), while the stock fill alone matches Flex. A remaining
  gap after envelopes are excluded is still operator reconciliation
  (`flex-pull-trade-coverage`). A Flex id that is the live five-part
  exec id minus `.01` is `flex-pull-live-exec-id`. `Result=timeout` is
  `flex-pull-ingest-timeout`. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** skip a combo envelope in the individual-fill
  totals when it has no option bucket. Real stock shares still disagree.
  Do not replay the delivery. Do not restart-flap; the next timer
  retries. After deploy, `systemctl reset-failed radon-flex-pull.service`
  if that retry has not yet fired.
- **Regression:**
  `test_journal_rehydrate.py::TestFlexAggregateNeverOverridesIndividualFills::test_bag_combo_envelope_is_not_extra_stock_on_an_assignment`,
  `test_real_extra_stock_shares_still_disagree_with_flex`.
- **Code:** `scripts/journal_rehydrate.py` (`_is_combo_envelope`,
  `_individual_fill_totals`).

## flex-pull-live-exec-id

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after today's Activity statement is applied, on applied Trade_History
duplicates whose live fills use a five-part exec id.** Peak: 2026-09-25
11:35Z, page `722f1b39…`. Span about 80s, not `TimeoutStartSec`. The next
timer is the 08:30 ET retry.

- **Mechanism:** Flex `ibExecID` is four parts
  (`0000f126.6ab14023.03.01`). The live journal row is that id plus one
  trailing segment (`….03.01.01`). `symbol` on the Trade row is the OCC
  local symbol, while the journal ticker is the underlying, so the
  individual-fill contract key misses too. `rehydrate_from_executions`
  then reports the fill as a new import. The claim is already `applied`.
  The oneshot exits 1. `Type=oneshot` has no `Restart=`. `:8321/health/lite`
  stays up.
- **Detection:** journal `ingest_failed:{… 'outcome': 'coverage_unverified',
  'classified_as': 'trades' …}` on several `Trade_History` files, not one;
  `systemctl show` → `exit-code` / `0`; ExecMain span well under
  `TimeoutStartSec`.
- **Discriminating check:** for a failing sha, the Flex `ibExecID` plus
  `.01` is an `ib_exec_id` already in `journal`, and the other leg index
  (`.02` vs `.03`) is a different fill. That is this case. A Flex id with
  no live row and no matching contract-day fills stays unverified
  (`flex-pull-trade-coverage`: uncovered exec or a real qty/notional
  disagreement is operator reconciliation, not this fix). `Result=timeout`
  is `flex-pull-ingest-timeout`. If `/health/lite` is down too → API,
  stand down.
- **Remediation (code):** the journal exec-id set also contains the Flex
  form of a five-part live id. One segment only. Do not replay the
  delivery. Do not restart-flap; the 08:30 ET timer retries. After deploy,
  `systemctl reset-failed radon-flex-pull.service` if that retry has not
  yet fired.
- **Regression:**
  `test_rel226_delivery_coverage.py::test_live_five_part_exec_id_covers_flex_ib_exec_id`,
  `test_rel226_delivery_coverage.py::test_live_exec_id_alias_does_not_cover_the_other_leg`.
- **Code:** `scripts/utils/exec_ids.py` (`flex_ib_exec_id`),
  `scripts/journal_rehydrate.py` (`_existing_exec_ids`).

---

## flex-pull-activity-nav

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
on the Tue..Sat 08:30 ET retry after today's Activity statement was applied.**
Peak: 2026-09-22 12:35Z, page `d3b66eaf…`.

- **Mechanism:** the 07:30 ET run applied `Equity_Summary_in_Base.20260921`
  and `20260918` (cash exit 0). The 20260921 build merged stored NAV through
  2026-09-17 with a statement date outside `FlexStatement` from/to.
  `_extend_statement_flows` treated that date as historical, found no
  `twr_subperiods` row, and returned `historical_flow_coverage_unverified`.
  The suppressed payload keeps `series` empty, so `_nav_snapshot_rows` wrote
  nothing. `nav_snapshots` stayed at 2026-09-17 while `nav_as_of` was
  2026-09-21 (`n_nav_observations` 189). Claims were marked `applied`
  (REL-220). The 08:30 retry's duplicate check required those NAV dates,
  returned `coverage_unverified` / `classified_as=activity`, and the oneshot
  exited 1. Span was about 51s, not `TimeoutStartSec`. `:8321/health/lite`
  stayed up.
- **Detection:** journal `[flex-pull] … ingest_failed:{… 'outcome':
  'coverage_unverified', 'classified_as': 'activity' …}` on
  `Equity_Summary_in_Base` files; `systemctl show` → `exit-code` / `0`;
  `nav_snapshots` max report_date older than the applied `period_to`.
- **Discriminating check:** `classified_as=activity` and
  `outcome=coverage_unverified` on an applied claim whose cash ids are
  present (or the statement has no cash rows) and whose NAV dates are
  absent from `nav_snapshots` (this case). `classified_as=trades` is
  `flex-pull-trade-coverage`. `twr_status=degraded` on the first apply,
  with no `coverage_unverified`, is `flex-pull-twr-degraded-exit`. A cash
  id that is actually missing stays unverified and is operator
  reconciliation, not this fix. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** a suppressed TWR payload still mirrors
  `nav_points` into `nav_snapshots`. An applied activity duplicate whose
  cash ids are present inserts only the missing NAV dates
  (`ON CONFLICT DO NOTHING`, no cash replay). Do not restart-flap; the
  next timer retries. After deploy, `systemctl reset-failed
  radon-flex-pull.service` if that retry has not yet fired.
- **Regression:**
  `test_rel226_delivery_coverage.py::test_applied_activity_duplicate_inserts_missing_nav_without_reapply`,
  `test_rel226_delivery_coverage.py::test_activity_duplicate_does_not_insert_nav_when_cash_is_missing`,
  `test_flex_from_file.py::test_suppressed_statement_still_records_nav_points`.
- **Code:** `scripts/flex_delivery_ingest.py` (`_repair_unmirrored_activity_nav`),
  `scripts/perf_twr_builder.py` (`nav_points`, `_nav_snapshot_rows`).

---

## flex-pull-coverage-read-disconnect

**`radon-flex-pull.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when an applied Trade_History duplicate's coverage read
dies on one Turso disconnect.** Peak: 2026-10-16 11:35Z, page
`c96336153e8157df025f71943e1824c9`. The 08:30 ET retry (12:30Z) exited 0.

- **Mechanism:** newest-first applied today's Equity_Summary (cash exit 0,
  `perf_twr` mirrored). `Trade_History.20261014` was already an applied
  claim. `delivery_rows_present` reused the hrana keep-alive socket and
  raised `HranaHttpError: RemoteDisconnected: Remote end closed connection
  without response`. The except treated every read exception as
  `coverage_unverified` / `operator reconciliation required`. The puller
  exited 1. `Type=oneshot` has no `Restart=`, so `NRestarts=0`. The claim
  stayed applied. At diagnosis `:8321/health/lite` returned HTTP 200 and
  Python Turso canary `SELECT 1` succeeded (71 ms). The 12:30 retry exited 0.
- **Detection:** journal `[flex-ingest] duplicate coverage unavailable:
  RemoteDisconnected` then `[flex-pull] … ingest_failed:{… 'outcome':
  'coverage_unverified', 'classified_as': 'trades' …}` on an applied
  Trade_History. `systemctl show` at page time is `exit-code` / `0`.
  A later same-day timer can already be `Result=success`.
- **Discriminating check:** the coverage read itself raised a transport
  error (`RemoteDisconnected`, connection reset, read timed out). Turso
  canary `SELECT 1` succeeds, and a same-morning sibling write (perf_twr
  mirror, cash sync) succeeded in that run. Canary fail is a Turso
  platform outage: stand down, do not restart-flap. `classified_as=trades`
  with `coverage_unverified` and no transport line is
  `flex-pull-trade-coverage` (real missing rows or a quantity gap).
  `Result=timeout` is `flex-pull-ingest-timeout`. If `/health/lite` is
  down too, the API is the incident. Stand down.
- **Remediation (code):** retry one transient coverage read. hrana closes
  the dead socket before raising, so the retry opens a new connection.
  A confirmed duplicate returns `outcome=duplicate`. A statement error,
  a verification-budget timeout, or a second transport failure still
  returns `coverage_unverified` and the oneshot exits 1. Do not replay
  the delivery. Do not restart-flap. The 08:30 ET timer retries. After
  deploy, `systemctl reset-failed radon-flex-pull.service` only if that
  retry has not already exited 0.
- **Regression:**
  `scripts/tests/test_rel226_delivery_coverage.py::test_trade_duplicate_remote_disconnect_retries_and_confirms`,
  `test_persistent_trade_coverage_disconnect_stays_unverified`,
  `test_nontransient_coverage_error_does_not_retry`,
  `test_coverage_budget_exhaustion_does_not_retry`.
- **Code:** `scripts/flex_delivery_ingest.py` (`_is_transient_coverage_read`,
  the coverage-read loop in `ingest_xml`).

---

## flex-pull-twr-gap

**`/performance` stays `FLOWS_FETCH_FAILED` for days; every nightly build
returns `historical_flow_coverage_unverified`.** 2026-09-18..24, healed by hand.

- **Mechanism:** a from-file build extends a statement only when every
  EARLIER stored NAV session has a `twr_subperiods` row. One failed build
  writes no subperiods, so every later statement fails the same gate. The
  weekday `radon-perf-twr` timer chains only through `MAX(twr_subperiods)`
  and cannot heal it; re-ingest is fingerprint-gated as a duplicate.
- **Self-heal (code):** after the normal ingest, flex-pull lists NAV
  sessions inside `TWR_GAP_LOOKBACK` (45 days before the newest activity
  statement) with no subperiod, maps each to a delivered activity statement
  still in `outgoing`, and replays those oldest-first through
  `build_and_persist(from_file=..., persist=True)` only. No cash_flow_sync
  or journal writer runs. It shares the sweep's wall-clock budget.
- **Detection:** the `flex-pull` ok row carries a note: `twr_gap_healed`
  (replayed), `twr_gap_unhealed` (replay ran, sessions still uncovered, or
  deferred by budget), `twr_gap_unhealable` (no delivered statement for a
  session; later sessions are `blocked` and never zero-filled).
- **Remediation:** `twr_gap_unhealable` needs the missing statement from
  IBKR; replay it with `build_and_persist(from_file=..., persist=True)`
  under the flex-pull unit env, then let the next flex-pull finish the tail.
- **Regression:** `scripts/tests/test_flex_pull_twr_gap_heal.py`.
- **Code:** `scripts/flex_sftp_pull.py` (`heal_twr_coverage_gaps`,
  `plan_gap_replay`), `scripts/perf_twr_builder.py`
  (`load_uncovered_nav_sessions`).

---

## flex-1025-lockout

**IBKR Flex code 1025 is a token lockout.** Routine ingest is sFTP
(`docs/flex-sftp-setup.md`). Do not SendRequest to recover. Use
`--from-file` or wait for `radon-flex-pull`. A persisted `class=permanent`
row plus a missing sidecar used to SendRequest at the next 08:00 ET window.

- **Mechanism:** 1025 is undocumented ("Too many failed attempts"), earned by
  retrying 1001. `75ded753` classified new 1025s as lockout (exit 15, 7-day
  sidecar). The live 2026-08-21 13:58Z row predates that commit
  (`class=permanent`, `next_attempt_at=2026-08-24T12:00:00Z`).
  `flex_embargo.active_until` used to read only `data/flex_token_embargo.json`,
  which a deploy wipes and which `record_lockout` never wrote for that row.
  `CashFlowSyncHandler.is_due` honored `daemon_state` `blocked_until` (the
  Monday 08:00 window). `/orders` POST `/api/blotter` → `journal_rehydrate`
  shares the token. Looking at the lozenge was itself a SendRequest.
- **Detection:** a `service_health.cash-flow-sync` error row is now written
  only by the sFTP ingest and carries `cash_flow_sync --from-file failed
  (exit N)`, never a Flex code. A live 1025 surfaces on the SendRequest
  consumers (`perf_twr_builder`, `journal_rehydrate`) and in
  `utils.flex_embargo`: read the sidecar, not the cash-flow row. Lozenge
  `Do not retry`; `last_synced_at` days old; sidecar file absent on the host.
- **Discriminating check:** do NOT SendRequest. Read the row and the sidecar.

```
python3.13 -c "from utils.flex_embargo import active_until, is_blocked; print(is_blocked(), active_until())"
```

  Blocked through `last_attempt_finished_at + 7d` (2026-08-28T13:58:28Z for
  the 2026-08-21 row) even if `next_attempt_at` is the next 08:00 ET window.
  A 1012/config permanent row must not reconstruct as a 7-day lockout.
- **Remediation:** reconstruct the sidecar from Turso; do not probe Flex.
  Recover with `--from-file` or the sFTP inbox. Portal Run on `1442520` only.
  Do not set `IB_FLEX_FLOWS_QUERY_ID`.
- **Fix commits:** `75ded753` (new 1025s), plus the reconstruction commit
  that made a missing sidecar + `class=permanent` 1025 fail closed through
  `last_attempt+7d`.
- **Regression:** `scripts/tests/test_flex_token_embargo.py`
  (`test_missing_sidecar_reconstructs_live_1025_permanent_from_turso`),
  `scripts/tests/test_monitor_daemon/test_cash_flow_sync_exit_codes.py`
  (`TestLockoutReconstructedFromTurso`),
  `scripts/tests/test_cash_flows_route_last_synced.py`
  (`test_live_permanent_1025_next_attempt_is_lockout_deadline_not_monday`),
  `web/tests/cash-flows-sync-lozenge.test.tsx` (no `retry tomorrow` on lockout).

---

## watchdog-probe-dead

**The watchdog's own freshness probe answered definitively wrong** —
`RADON_PROBE_FRESHNESS_TOKEN` unset or rotated, a 401/403, or the
`/api/probe/freshness` route removed. Unlike a probe timeout (transient,
indeterminate, never an incident) this cannot self-heal, and while it persists
the watchdog is blind to market-data staleness.

**Fix:** restore the bearer token in the watchdog host's environment (or the
route), then confirm the next `--once` cycle reports `"freshness": "up"` —
the incident auto-resolves on that cycle. Incident resolution is scoped
per-incident to the probes that bear on it (`probes` in the incident JSON),
so open incidents observed by OTHER probes keep resolving while this one is
open (R-065: a dead probe must not latch the whole incident directory).

---

## Incident watchdog operation

```
python3.13 -m scripts.incident_watchdog --once            # timer mode
python3.13 -m scripts.incident_watchdog --interval 300    # loop mode (dev)
```

Probes (all bounded, three-valued): `/sign-in` liveness, `/api/service-health`
body, `:8321/health/lite`, `:8330/status`, `/api/probe/freshness` (bearer), and
deploy status (`gh run list` + green-marker vs HEAD where the marker exists).
Findings classify into the cases above (`scripts/incident_watchdog/classify.py`)
and land as `data/incidents/incident-<ts>-<case>.json` — deduped by fingerprint
while open, auto-resolved on a clean cycle. Exit code 2 while a P1 is open (for
a systemd `OnFailure=` hook). Env: `INCIDENT_WATCHDOG_{NEXTJS,API,HEALTH}_BASE`,
`INCIDENT_WATCHDOG_DIR`, `INCIDENT_WATCHDOG_GREEN_MARKER`,
`INCIDENT_WATCHDOG_REPO_DIR`, `RADON_PROBE_FRESHNESS_TOKEN`.

The `--once` (timer) path wraps its cycle in `service_cycle("incident-watchdog",
market_hours_class="continuous")`, so the prober itself is staleness-checked on
the `continuous` bucket and in `web/lib/serviceHealthWindows.ts` (15 min open
and closed, matching the 5-minute timer). It previously wrote no
`service_health` row at all and sat in neither catalog, so a wedged prober was
silent by nature (R-325). The heartbeat closes `ok` BEFORE the exit code is
set: an open P1 is a FINDING, not a watchdog failure, and recording `error`
whenever the tool did its job would make the row useless.

`__main__.py` prepends `scripts/` to `sys.path` (same as
`scripts/watchdog/__main__.py`) so the systemd `-m` invocation can resolve
`from db.service_cycle`. Without that, R-325 parks the oneshot
`Result=exit-code` every 5 minutes (`incident-watchdog-db-import-exit`).

It intentionally does NOT restart anything and does NOT page — remediation
stays with the dedicated units (`feedback_ib_auto_recovery_conservative`,
`feedback_watchdog_works_dont_deploy_autoheal`), and paging stays with
`scripts/watchdog`. This tool's job is evidence: a structured artifact a human
or `/incident` can act on.

---

## incident-watchdog-db-import-exit

**`radon-incident-watchdog.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) on the 5-minute timer after R-325.** Peak: 2026-08-28
16:05Z, page `05511a4f…`.

- **Mechanism:** R-325 wrapped `--once` in
  `from db.service_cycle import service_cycle`. systemd ExecStart is
  `python -m scripts.incident_watchdog --once` with
  `WorkingDirectory` = repo root and no `PYTHONPATH`. That puts the repo
  root on `sys.path`, not `scripts/`, so `db` is not a top-level package.
  `Type=oneshot` has no `Restart=`, so `NRestarts=0`. The 16:00 cycle
  still ran the pre-R-325 body (exit 0); the checkout fast-forwarded
  02133f8b at 16:02Z; 16:05 crashed. `scripts/watchdog/__main__.py`
  already documents this exact `-m` topology.
- **Detection:** journal
  `ModuleNotFoundError: No module named 'db'` at
  `scripts/incident_watchdog/__main__.py` `from db.service_cycle`;
  `systemctl show … -p Result,NRestarts` → `exit-code` / `0`. Edge and
  `:8321/health/lite` stay up. Prior cycle 5 min earlier was OK JSON.
- **Discriminating check:** traceback is ImportError on `db` at process
  start (ExecMainStart equals InactiveEnter). A probe/classify exception
  after a JSON summary is a different class. `Result=signal` is deploy
  stop-clean. If `/health/lite` is down too → API, stand down.
- **Remediation (code):** prepend `scripts/` to `sys.path` in
  `__main__.py` before the `db.service_cycle` import, same as
  `scripts/watchdog/__main__.py`. Do not add a unit `PYTHONPATH` as the
  only fix — the `-m` entry point must be self-contained. After deploy,
  next timer (5 min) recovers; `reset-failed` is not required once the
  next fire exits 0.
- **Regression:**
  `test_incident_watchdog.py::TestSystemdDashMImport::test_dash_m_once_resolves_db_without_pythonpath`.
- **Code:** `scripts/incident_watchdog/__main__.py`.

## Laptop responder + pending-diagnoses session hook

`scripts/incident_responder.py` (launchd `com.radon.incident-responder`, 10 min)
mirrors the VPS incident dir to `data/incidents_remote/`, runs
`/incident <file> --analyze-only` via headless Claude Code on open incidents
older than 12 min, writes `<incident_id>.diagnosis.md` and
`<incident_id>.incident.html` beside the mirror, and fires a macOS
notification whose body is the incident title (failing services, not a
filename). Click opens the HTML card. Analyze-only by design — shipping a
fix is human-gated. The analysis session's tool surface is an allowlist
(`--tools Read Grep Glob --strict-mcp-config`): no MCP server or other
built-in tool is loaded, and the deny rules remain a second layer.

The dedup state lives inside that mirror, so its name and every name derived
from it arrive from the remote host on each sync. `load_state` opens
`O_NOFOLLOW` and `save_state` creates its temp file with `tempfile.mkstemp`
(`O_CREAT|O_EXCL`, unguessable name) before renaming it over the state, so a
responder write stays inside the mirror even when the remote planted a link
at that name. Regression:
`test_incident_responder.py::TestState::test_state_write_never_follows_a_planted_symlink`.

Do not post via `osascript -e 'display notification'`. That banner is owned
by Script Editor, so a click opens an empty Untitled document. Delivery
order in `scripts/incident_notify.py`: `terminal-notifier -open file://card`
(already on the operator laptop), else a compiled `RadonIncidentNotify.app`
applet (`scripts/macos/RadonIncidentNotify.applescript`), else osascript
with subtitle (banner still has the description; click stays broken).

A persistent Native SDK or Tauri app is the wrong runtime for a 10-minute
launchd job. Native SDK (`vercel-labs/native`) notifications are
`Cmd.showNotification` inside a running Zig/TS desktop app; there is no
documented click-to-open path for a fire-and-forget helper. Tauri's
notification plugin can post a body, but desktop actions are not supported
(actions are mobile-only) and a click only focuses a running Tauri window.
Either would add a signed always-on tray app to solve a sender-identity
bug. Revisit only if Radon grows a real operator desktop shell.

## evening-execution-sweep-dual-slot

**Evening execution sweep has two fire slots (20:30 ET and 23:45 ET) with independent retry budgets.**

- **Mechanism:** `scripts/monitor_daemon/handlers/evening_execution_sweep.py` runs twice per ET trading day:
  - Early slot: 20:30 ET (after cash close)
  - Late slot: 23:45 ET (captures expiry assignment prints that land after 20:30)
  Each slot has its own 3-attempt soft-failure budget (5-min embargo per attempt). A burned early-slot budget does not consume the late slot. The handler pulls IB fills, imports missing exec_ids via `JournalSyncHandler.import_fills`, mirrors to `executed_orders` (Turso), and recovers carried-over gaps from `executed_orders` for days whose sweep never succeeded.
- **Detection:** `service_health` row for `execution-sweep` shows `error` with `next_attempt_at` in the future; `logs/monitor-daemon.log` shows `[evening_execution_sweep] soft failure` with the error message. If both slots exhaust their budgets, the day's after-hours fills stay missing until manual `backfill_journal_from_executed_orders.py` or the next trading day's early slot.
- **Discriminating check:** `systemctl show radon-monitor` is `active`; `journalctl -u radon-monitor` shows the handler's `started_at` and `error` payload. The 20:30 and 23:45 runs are distinct `slot` values in the handler state (`early` / `late`). A gateway outage at 20:30 that recovers by 23:45 will succeed on the late slot.
- **Operator action:** If both slots fail for a trading day, run `python3.13 scripts/backfill_journal_from_executed_orders.py --window-days 7 --dry-run false` on a host with Turso credentials. This recovers the same gap the sweep's carried-over recovery would. Do not restart the daemon to "force" a retry — the soft-failure embargo is intentional.
- **Regression:** `scripts/tests/test_evening_execution_sweep.py` covers dual-slot cadence, per-slot retry budget, and carried-over gap recovery.
- **Code:** `scripts/monitor_daemon/handlers/evening_execution_sweep.py`, `scripts/backfill_journal_from_executed_orders.py`.

---

## preferences-operator-403

**Operator Save on the profile Preferences tab (`/profile?tab=preferences`, formerly the `/preferences` page) returns 403 `Operator authorization required`.**
Peak incident: 2026-08-15, operator signed in as joemccann on app.radon.run,
`PUT /api/preferences` (`RADON_MAX_ORDER_NOTIONAL` → 1_000_000) 403.

- **Mechanism:** PUT/DELETE called the demo-trial admin helper
  (`DEMO_ADMIN_USER_IDS`). That env is unset on the operator deployment and
  default-denies everyone, including the `ALLOWED_USER_IDS` operator. GET
  still worked (signed-in check only), so the page rendered and Save failed.
- **Detection:** DevTools `preferences` request 403
  `{error: "Operator authorization required", code: "FORBIDDEN"}`. UI banner
  "Operator authorization required" under the edited row.
- **Discriminating check:** source of `web/app/api/preferences/route.ts`
  must contain `requireRouteAccess` + `operatorOnly: true` and must not
  import the demo-trial admin helper. Operator is in `ALLOWED_USER_IDS`.
- **Fix:** gate mutations on `ALLOWED_USER_IDS` via
  `requireRouteAccess({ operatorOnly: true })`. Demo-user management stays
  on the demo-trial admin helper.
- **Regression:** `web/tests/preferences-api.test.ts` production topology
  (allowlisted operator, blank demo-admin env), `web/tests/admin-page-gate.test.ts`,
  `web/tests/route-local-authz-matrix.test.ts`.

## performance-twr-payload-length

**`/performance` route error boundary: `TypeError: Cannot read properties of undefined (reading 'length')`.**
2026-08-15, app.radon.run/performance. TWR builder snapshots in Turso omit reconstruction-only arrays.

- **Mechanism:** `perf_twr_builder.py` writes `performance_snapshots` without `contracts_missing_history` (and often without `trades_source` / `price_sources`). Next.js GET serves that row. `PerformancePanel` / `MobilePerformancePanel` read `data.contracts_missing_history.length` after `warnings` is empty, then `trades_source.toUpperCase()`. Route error boundary.
- **Detection:** console `[radon] route error boundary: TypeError ... 'length'`; workspace "RUNTIME ERROR" on `/performance` only.
- **Discriminating check:** latest Turso `performance_snapshots.payload` has `methodology.curve_type == twr_modified_dietz_daily` and no `contracts_missing_history`. Reconstruction fixtures with that array still render.
- **Fix:** `normalizePerformanceData` fills missing arrays and derives NAV equity before either panel reads the payload. Builder now emits the same keys on new writes. Existing Turso rows stay valid through the adapter.
- **Regression:** `web/tests/performance-panel-twr-payload.test.tsx`, `web/tests/performance-twr.test.ts` normalize case, `web/e2e/performance-twr-payload.spec.ts`, `tests/test_portfolio_performance.py`.

## performance-twr-statement-replaces-history

**`/performance` shows a window of a few days (`Since first NAV <recent date>`, `N=1`).**
2026-09-15, app.radon.run/performance: `2026-09-11 to 2026-09-14`, every gated metric blank.

- **Mechanism:** `flex_delivery_ingest.py` calls `perf_twr_builder.build_and_persist(from_file=...)` with the nightly sFTP Activity statement, which covers one or a few sessions. The from-file path used that statement as the whole NAV series, so the payload's `period_start` jumped to the statement's first date. The persist guard only refuses an OLDER `nav_as_of`, so the shorter, newer tape overwrote the full one the weekday build had published an hour earlier.
- **Detection:** `data/performance.json` has `nav_source: flex_from_file` and a recent `period_start`; `radon-flex-pull` journal shows `period_from == period_to` for the source statement while `radon-perf-twr` logged `period=2025-12-31..` earlier the same morning.
- **Fix:** the from-file build merges the statement over the stored series from `get_nav_snapshots(sendrequest=False)` (statement wins on overlapping dates).
- **Recovery:** after deploy, the next weekday `radon-perf-twr` run or the next sFTP ingest republishes the full window; no data was lost (Turso `nav_history` / disk cache untouched).
- **Regression:** `scripts/tests/test_flex_from_file.py::test_twr_from_file_keeps_stored_nav_history`.

## ma-ratio-heartbeat-timeout

**`radon-ma-ratio.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`)
after rows and the snapshot have committed, when the ok heartbeat times out.**
Peak: 2026-09-26 22:58:12Z, page `265f8e2e…`.

- **Mechanism:** Saturday 22:47 UTC fire. `/health/lite` `auth_state=unreachable`
  (`upstream_dead=true`, port listening). The job logged
  `IB skipped — gateway auth_state=unreachable` and continued on stored
  member history (503 constituents). `upsert_ma_ratio_rows` and
  `upsert_scan_snapshot` committed (`recorded_at` / `scan_time`
  `2026-09-26T22:47:38`). `record_service_health("ok")` goes through
  hrana (`HRANA_TIMEOUT_S=4`) and raised
  `HranaHttpError: TimeoutError: The read operation timed out`.
  `persist_result` did not catch it, so `data/ma_ratio.json` stayed on
  the 2026-09-25 success. `main` called `record_failed_cycle`, whose
  error heartbeat also timed out on the client; the applied statement
  left `service_health` `state=error` with `finished_at` coalesced to
  the ok attempt (`2026-09-26T22:58:04+00:00`). `Type=oneshot` has no
  `Restart=`, so `NRestarts=0`. `requires_ib` is false. Same-window
  sibling heartbeats also logged the read timeout; the Python canary
  later succeeded, so this page is the uncaught heartbeat, not a
  standing Turso outage.
- **Detection:** journal `[ma-ratio] service_health heartbeat failed:
  TimeoutError: The read operation timed out` then
  `MA RATIO — failed: TimeoutError: The read operation timed out`.
  `systemctl show radon-ma-ratio.service -p Result,NRestarts,ExecMainStatus`
  → `exit-code` / `0` / `1`. Exec span is minutes, not
  `TimeoutStartSec=2100`. Snapshot row for this `scan_time` exists.
  JSON mtime stays on the previous success.
- **Discriminating check:** Turso canary `SELECT 1` succeeds and the
  snapshot / `ma_ratio_history.recorded_at` match this fire. Canary
  fail → Turso platform, stand down. No snapshot row → the raise was
  the row or snapshot write; do not treat that as this case.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. `/health/lite` down → API, stand
  down. The IB skip line plus a later `members:` line means the gateway
  was unreachable and the sweep still finished; that is not the exit
  cause (`requires_ib` is false, not `ib-gateway-grouped`).
- **Remediation (code):** `_record_ok_heartbeat` catches the ok
  heartbeat, logs, and still writes the JSON fallback. The oneshot
  exits 0. Row and snapshot failures still raise and still land an
  error heartbeat via `record_failed_cycle`. Do not restart-flap while
  the canary is failing. The unit is not on
  `RERUNNABLE_ONESHOT_UNITS`. After the fix deploys, the next 22:45 UTC
  timer recovers it.
- **Regression:**
  `scripts/tests/test_ma_ratio.py::TestHeartbeatTimeout::test_main_exits_zero_when_the_ok_heartbeat_times_out`,
  `test_row_upsert_failure_still_fails_the_oneshot`.
- **Code:** `scripts/ma_ratio_scan.py` (`_record_ok_heartbeat`).

## iv-spread-snapshot-libsql-timeout

**`radon-iv-spread.service` oneshot pages P1 `Result=timeout` (`NRestarts=0`)
after the IB-skip path has already chosen the cached payload.** Peak:
2026-09-26 22:25Z, page `6cd1a278…`.

- **Mechanism:** Saturday 22:15 UTC, `/health/lite` `auth_state=unreachable`
  (`upstream_dead=true`, port listening). The job printed
  `IB skipped: gateway auth_state=unreachable` and
  `re-serving cached payload through 2026-09-25` at 22:15:54Z, then
  `writer.upsert_scan_snapshot` blocked in sync libsql. That client has
  no socket timeout and holds the GIL, so the process cannot abandon the
  call. systemd SIGTERM'd at `TimeoutStartSec=300` (22:20:53Z,
  `ExecMainStatus=15`, `Result=timeout`). `Type=oneshot` has no
  `Restart=`, so `NRestarts=0`. `Result=timeout` is not on the exit-code
  latch, so the same InactiveEnter re-pages until reset or the next
  22:15 UTC fire. No `service_health` row and no JSON refresh: both stayed
  on the 2026-09-25 22:15Z success. Dispersion wrote `ok` at 23:20Z, so
  this was not a Turso platform outage. Gateway unreachable is why the
  skip ran; the page is the unbounded snapshot after that decision.
- **Detection:** `systemctl show radon-iv-spread.service -p
  Result,NRestarts,ExecMainStartTimestamp,InactiveEnterTimestamp,ExecMainStatus`
  shows `timeout` / `0` / span exactly `TimeoutStartSec` / `15`. Journal
  has the two skip lines and then silence. `data/iv_spread.json` mtime
  stays on the previous success.
- **Discriminating check:** skip lines present and the next line never
  arrives, span equal to `TimeoutStartSec`. A real IB hang never prints
  the skip line. `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal` (do not treat as this case). If
  `/health/lite` is down too, stand down as API. If a same-minute Python
  Turso canary fails, stand down as Turso.
- **Remediation (code):** `_persist_snapshot` writes `scan_snapshots`
  over hrana with `PERSIST_BUDGET_S=30` (each statement
  `min(HRANA_TIMEOUT_S, remaining)`). `TimeoutStartSec` stays 300. The
  heartbeat stays a separate try. Do not wrap `get_db()` in a thread
  join. Do not restart-flap the hung run while the gateway is
  unreachable; after the fix deploys, one `reset-failed` + start (the
  unit is not on `RERUNNABLE_ONESHOT_UNITS`).
- **Regression:**
  `scripts/tests/test_iv_spread.py::TestSnapshotPersistBudget`
  (`test_unreachable_skip_does_not_block_on_sync_libsql`,
  `test_persist_budget_fits_inside_unit_start_timeout`).
- **Code:** `scripts/fetch_iv_spread.py` (`PERSIST_BUDGET_S`,
  `_persist_snapshot`), `cloud/services/radon-iv-spread.service`
  (`TimeoutStartSec=300`).

## grok-page-responder-ledger-timeout

**`radon-grok-page-responder.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a watchdog_pages ledger read times out.** Peak:
2026-09-27 00:15:04Z, page `a1c550c1…`.

- **Mechanism:** `Type=oneshot` poller, no `Restart=`. Between 00:13:22Z
  and 00:17:17Z, hrana (`HRANA_TIMEOUT_S=4`) raised
  `HranaHttpError: TimeoutError: The read operation timed out` inside
  `complete_page` (00:13:22Z) and `claim_page` (00:17:17Z). `run_cycle`
  only caught that on the heartbeat path (`grok page heartbeat
  non-fatal`). The ledger raise skipped the ok heartbeat and escaped,
  so the interpreter exited 1 and systemd recorded `Result=exit-code`,
  `NRestarts=0`. The watchdog then paged this unit about itself.
  `requires_ib` is false. Later cycles in the same hour logged
  `pending: 0` and exited 0, including cycles whose heartbeat timed out
  and was already non-fatal. `{"sync": "ff-failed"}` in the same journal
  is a dirty or diverged clone; that path logs and continues.
- **Detection:** journal traceback ends at
  `db.hrana_http.HranaHttpError: TimeoutError: The read operation timed out`
  with `grok_page_responder.py` `run_cycle` calling `claim_page` or
  `complete_page`. `systemctl show radon-grok-page-responder.service -p
  Result,NRestarts` → `exit-code` / `0` on that invocation. Exec span is
  seconds, not `TimeoutStartSec=3900`.
- **Discriminating check:** Python Turso canary `SELECT 1` succeeds
  (45 ms at diagnosis). Canary fail → Turso platform, stand down. Do not
  restart-flap. `/health/lite` `auth_state=unreachable` is not this exit
  (`requires_ib` is false, not `ib-gateway-grouped`).
  `/api/service-health` 401 without the probe token is anonymous, not
  this case. No `/home/radon/.radon-deploy-transition.json`.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. A ledger statement error (not a
  read timeout) still fails the oneshot on purpose. A
  `RemoteDisconnected` on the same ledger calls is
  `grok-page-responder-ledger-disconnect`. Connection reset,
  broken pipe, SSL EOF, URLError, HTTP 502/503/504, and follow-up
  recovery after a lost write are
  `grok-page-responder-ledger-transport`.
- **Remediation (code):** a ledger `TimeoutError` logs
  `grok page ledger non-fatal`, skips the ok heartbeat, releases the
  lock, and exits 0. The timer starts the next cycle in 30s. A claim
  the server already applied stays until `STALE_CLAIM_SECS` (2h); a
  claim that never landed is eligible on that next cycle. A statement
  error still propagates. The unit is not on
  `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `scripts/tests/test_grok_page_ledger_timeout.py::TestLedgerReadTimeout`.
- **Code:** `scripts/grok_page_responder.py` (`_ledger_transport_error`).

## grok-page-responder-ledger-transport

**`radon-grok-page-responder.service` oneshot must not exit 1 on a Turso
wire blip, and must not drop a follow-up when `complete_page` committed.**
Peak family: 2026-09-27 ledger timeout (`a1c550c1`) and 2026-10-17
`RemoteDisconnected` on `complete_page` (`eaaaff8194`). Follow-up to
`grok-page-responder-ledger-timeout` and PR #1113.

- **Mechanism:** `Type=oneshot`, no `Restart=`. `claim_page` /
  `complete_page` ride the thread-local Hrana keep-alive. The peer can
  reset, break the pipe, send SSL EOF, raise `URLError`, or answer
  HTTP 502/503/504. `_pooled_open` does not replay a write. A statement
  error (`no such table`) is a different failure and still exits 1.
- **Detection:** journal JSON
  `{"event":"grok_page_ledger_transport",...}` or stderr
  `grok page ledger transport` / `grok page ledger non-fatal`. systemd
  Result stays `success` (exit 0). Discriminate from a statement error
  traceback that still fails the oneshot.
- **Discriminating check:** Python Turso `SELECT 1` succeeds. Canary
  fail is a Turso platform outage: stand down, do not restart-flap. A
  `RemoteDisconnected` after a long grok run is also
  `grok-page-responder-ledger-disconnect` (same classifier, peak
  incident write-up). A `FileNotFoundError` on `GROK_BIN` is
  `grok-page-responder-missing-binary`. `Result=signal` or exit 143
  inside a deploy window is `deploy-stop-clean-oneshot-signal`.
- **Remediation (code):** `hrana_http.is_transport_error` classifies by
  exception type (`TimeoutError`, `RemoteDisconnected`,
  `ConnectionResetError`, `BrokenPipeError`, `SSLEOFError`, `URLError`,
  `HttpStatusError` 502/503/504). `claim_page` reads back the token on a
  fresh connection and retries once if still pending. `complete_page`
  applies only while this run holds `claim_token`; a lost response
  retries once, then `get_page`, and still sends the priority-0
  follow-up if the row is `done`. Unrecovered skips the ok heartbeat so
  a standing outage goes stale. Recovered cycles heartbeat `ok` with
  `last_error.class=ledger_transport` (not `state=error`). Do not
  restart-flap. The unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `scripts/tests/test_grok_page_ledger_transport.py`.
- **Code:** `scripts/db/hrana_http.py` (`is_transport_error`,
  `HttpStatusError`), `scripts/watchdog/pages.py` (`claim_page`,
  `complete_page`), `scripts/grok_page_responder.py`
  (`_complete_page_with_followup`).

## grok-page-responder-ledger-disconnect

**`radon-grok-page-responder.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when `complete_page` hits `RemoteDisconnected` after a
long grok run.** Peak: 2026-10-17 06:54:48Z, page
`eaaaff8194a0fb8086edc8f55bb438ed`, paged 06:55:00Z. Same class at
02:59:39Z (`0bd43c03976d2cb9b20ce3e5724fc667`, also 03:13:21Z,
03:33:21Z, 04:55:14Z) and 05:31:17Z / 05:47:30Z.

- **Symptom:** oneshot exits 1. systemd records `Result=exit-code`,
  `NRestarts=0`. The watchdog pages this unit about itself. Journal
  traceback ends at
  `db.hrana_http.HranaHttpError: RemoteDisconnected: Remote end closed connection without response`
  with `grok_page_responder.py` `run_cycle` calling `complete_page`.
  Exec span is the grok run (minutes), not `TimeoutStartSec=3900`.
  The line before the traceback on a long cycle may be
  `failed at incident time; retrying last-known-good`.
- **Root cause:** `claim_page` opens the thread-local Hrana keep-alive.
  Grok then runs for minutes. The peer closes that idle socket.
  `complete_page`'s UPDATE is sent on it. `getresponse` raises
  `RemoteDisconnected`. The pool does not replay a write (the peer may
  already have committed). `_ledger_read_timeout` matched only
  `TimeoutError`, so the exception escaped `run_cycle`. Main
  `af773f0f` now retires sockets idle for 5s or more in
  `scripts/db/hrana_http.py` (`_KEEPALIVE_IDLE_S`) before the next send.
  This branch still drops the idle socket after grok returns
  (`_drop_idle_hrana_socket`) so the UPDATE is the first send on a new
  connection even if the pool reuse path is skipped.
- **Detection:** `systemctl show radon-grok-page-responder.service -p
  Result,NRestarts` → `exit-code` / `0` on that invocation.
  InactiveEnter on the 06:54Z page is 2026-10-17 06:54:48Z.
- **Discriminating check:** Python Turso canary `SELECT 1` succeeds
  (58-651 ms at diagnosis). Canary fail is a Turso platform outage:
  stand down, do not restart-flap. Sibling `service_health` rows in the
  same minute, and later `pending: 0` cycles that never held a socket
  across grok, confirm a single dropped keep-alive. A `TimeoutError`
  on `claim_page` or `complete_page` is
  `grok-page-responder-ledger-timeout`. A statement error (`no such
  table`) or a missing credential still fails the oneshot.
  `FileNotFoundError` on `GROK_BIN` is
  `grok-page-responder-missing-binary`. `Result=signal` or exit 143
  inside a deploy window is `deploy-stop-clean-oneshot-signal`.
  `/health/lite` `database=down` with a successful canary is the 0.35s
  dependency deadline, not this exit. Anonymous `/api/service-health`
  401 is not this exit. `requires_ib` is false, so this is not the
  grouped IB outage. No `/home/radon/.radon-deploy-transition.json`.
- **Remediation (code):** `_ledger_transport_error` classifies
  `RemoteDisconnected` by type via `hrana_http.is_transport_error`
  (not message text). After grok returns, drop the idle keep-alive
  (`_drop_idle_hrana_socket`) before `record_attempt_failure` or
  `complete_page`. If that write still raises, `_complete_page_with_followup`
  retries once on a fresh socket, then `get_page`. A `done` row still
  sends the priority-0 follow-up. Unconfirmed writes log
  `grok page ledger non-fatal`, skip the ok heartbeat, release the
  lock, and exit 0. A claim the server already applied stays until
  `STALE_CLAIM_SECS` (2h). The next timer is 30s. A statement error
  still propagates. The unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Operator action:** do not `reset-failed` as the fix. Do not
  restart-flap the unit. Confirm the canary, then wait for this deploy.
  A page whose `complete_page` response was lost stays claimed until
  the 2h stale window. After deploy, the next cycle exits 0 on the same
  transport drop.
- **Regression:**
  `scripts/tests/test_grok_page_ledger_timeout.py::TestLedgerRemoteDisconnect`.
- **Code:** `scripts/grok_page_responder.py` (`_ledger_transport_error`,
  `_drop_idle_hrana_socket`, `_complete_page_with_followup`). Pool
  expiry: `scripts/db/hrana_http.py` (`_KEEPALIVE_IDLE_S`, `af773f0f`,
  `is_transport_error`).

## grok-page-responder-missing-binary

**`radon-grok-page-responder.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when `GROK_BIN` is not on disk.** Peak: 2026-09-30
00:05:00Z, page `3b990bb8496e24785a14a4df32e79a4e`.

- **Mechanism:** `Type=oneshot`, no `Restart=`. The UTC-day action cap
  skipped every cycle from 23:40Z through midnight (`actioned_today: 6`),
  so the poller never exec'd grok while the cap held. At 00:00Z the cap
  reset and an actionable page was waiting. `run_cycle` probed with
  `subprocess.run([GROK_BIN, "--version"])`. `/home/radon/.local/bin/grok`
  was absent. `FileNotFoundError` is not `GrokRuntimeError`, so
  `resolve_latest` never refused and never read LKG. The exception
  escaped `run_cycle` (`except BaseException: raise`) and the interpreter
  exited 1. systemd recorded `Result=exit-code`, `NRestarts=0`. The same
  traceback repeated every ~30s (about 114 lines an hour) from 00:00:12Z
  until 17:31:53Z. The symlink and `/var/lib/radon/grok_lkg.json` both
  have mtime 17:32Z (`grok 1.0.44`). The watchdog paged this unit about
  itself. `requires_ib` is false. Exec span is milliseconds, not
  `TimeoutStartSec`.
- **Detection:** journal traceback ends at
  `FileNotFoundError: [Errno 2] No such file or directory: '/home/radon/.local/bin/grok'`
  in `_default_grok_runner` ← `grok_runtime._run` ← `probe_cli` ←
  `resolve_latest` ← `_runtime_from_track`. Cycles before midnight the
  same evening log `skipped: daily_action_cap` and exit 0.
- **Discriminating check:** `ls` of `GROK_BIN` fails at the crash and
  the next line is not `skipped: grok_runtime`. A hrana
  `TimeoutError` at `claim_page` / `complete_page` is
  `grok-page-responder-ledger-timeout`. `grok --version` exiting
  nonzero is already `GrokRuntimeError` and already refuses. `Result=signal`
  or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. `/health/lite` down is the API,
  stand down. Anonymous `/api/service-health` 401 is not this exit.
  Not `ib-gateway-grouped`. A `PermissionError` on a present binary
  still fails the oneshot.
- **Remediation (code):** `_run` turns `FileNotFoundError` into
  `GrokRuntimeError`. No trusted LKG refuses the cycle: exit 0, page left
  pending, no fallback pushover, and heartbeat `error` with the reason so
  the watchdog error bucket still pages once (`paused` never alerts and
  would hide the outage). An LKG is used only when
  `grok_runtime.lkg_binary_problem` passes: absolute, present, regular,
  executable, not world-writable, owned by root or the unit user, and not
  under `/tmp`, `/var/tmp`, `/dev/shm`, the system temp dir, a
  `pytest-of-*` basetemp, or the responder clone. A rejected LKG logs
  `grok last-known-good binary rejected (<reason>)` and counts as no LKG.
  Do not restart-flap. Installing the CLI is the upgrader.
  This page's binary was already on disk at 17:32Z. The unit is not
  on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:**
  `scripts/tests/test_grok_page_missing_binary.py::TestMissingGrokBinary`,
  `::TestLkgBinaryIsTrusted`.
- **Code:** `scripts/grok_runtime.py` (`_run`, `lkg_binary_problem`),
  `scripts/grok_page_responder.py` (`_load_trusted_lkg`; `error` row and
  no pin warning on a refuse).

## grok-responder-deploy-journal-eacces

**`radon-grok-responder.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when a rerunnable unit page is actionable and the deploy
transition journal cannot be stat'd.** Peak: 2026-11-07 16:02:22Z, page
`afc05cfe50243228a5be2fbdecfb9b82`, paged 16:05:00Z. The same traceback
repeated at 16:03:59Z and 16:04:31Z. InactiveEnter on the paged invocation
is 16:04:31Z.

- **Mechanism:** `Type=oneshot`, no `Restart=`. The isolated unit runs as
  `radon-responder` with `ProtectHome=yes`, so `/home/radon` is not
  searchable. `attempt_oneshot_rerun` calls
  `DEPLOY_TRANSITION_JOURNAL.exists()` before any grok launch.
  `Path.exists()` stats the path and raises `PermissionError` on EACCES
  (it only swallows ENOENT). The exception is not `HranaHttpError`, so
  `run_cycle` re-raises and the interpreter exits 1. systemd records
  `Result=exit-code`, `NRestarts=0`. The watchdog then pages this unit
  about itself. Cycles with no actionable rerunnable page still log
  `pending: 0` and exit 0. `requires_ib` is false. Exec span is about
  2 seconds, not `TimeoutStartSec=3900`.
- **Detection:** journal traceback ends at
  `PermissionError: [Errno 13] Permission denied: '/home/radon/.radon-deploy-transition.json'`
  in `attempt_oneshot_rerun` ← `run_cycle`. `systemctl show
  radon-grok-responder.service -p Result,NRestarts,ExecMainStatus` on
  that invocation is `exit-code` / `0` / `1`.
- **Discriminating check:** the traceback names that path and
  `Path.exists`, not a missing `GROK_BIN` (`grok-page-responder-missing-binary`)
  and not a hrana `TimeoutError` or `RemoteDisconnected`
  (`grok-page-responder-ledger-timeout`,
  `grok-page-responder-ledger-disconnect`). A readable journal that
  exists still skips the rerun and falls through to grok. A readable
  absent journal still allows a rerun. Python Turso `SELECT 1` is not
  this exit. `/health/lite` down is the API, stand down. Not
  `ib-gateway-grouped`. `Result=signal` or exit 143 inside a deploy
  window is `deploy-stop-clean-oneshot-signal`.
- **Remediation (code):** an unreadable journal fails closed the same
  way a present journal does: skip the oneshot rerun, do not start the
  unit, and continue the cycle so grok still triages the page. Do not
  restart-flap. The unit is not on `RERUNNABLE_ONESHOT_UNITS`. A page
  already claimed by a crashing cycle stays claimed until
  `STALE_CLAIM_SECS` (2h).
- **Regression:**
  `scripts/tests/test_watchdog/test_page_responder.py::TestSignalKilledOneshotRerun::test_unreadable_deploy_journal_does_not_fail_the_oneshot`.
- **Code:** `scripts/grok_page_responder.py`
  (`_deploy_transition_blocks_rerun`, `attempt_oneshot_rerun`).

## grok-upgrade-update-rejects-no-auto-update

**`radon-grok-upgrade.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when the daily track-latest install calls `grok update`
with a flag that subcommand does not accept.** Peak: 2026-09-29
07:43:31Z, page `a57b867dba07bd932da040bf13804a1e`, paged 07:45:01Z.

- **Mechanism:** `Type=oneshot`, no `Restart=`. Exec span was 1s, not
  `TimeoutStartSec=1200`. `/var/lib/radon/grok_lkg.json` was absent, so
  `decide_upgrade` treated the live default (`grok-4.7`) as a model
  change. `grok update --check --json` on CLI 1.0.3 returned
  `currentVersion` / `latestVersion` (`1.0.3` -> `1.0.44`,
  `updateAvailable: true`). `parse_update_check` only read `current` /
  `latest`, so `cli_version` stayed empty and the install argv was
  `grok update --no-auto-update`. That flag is valid on the incident
  and smoke `grok` invocation, not on `grok update`. The CLI exited 1
  with `error: unexpected argument '--no-auto-update' found`. The
  failure heartbeat then called `write_service_health_http(...,
  last_error=...)`, which does not take that keyword
  (`error=` is a dict). The oneshot still exited 1. `requires_ib` is
  false. Edge and `:8321/health/lite` stayed up
  (`auth_state=authenticated`).
- **Detection:** journal line `candidate grok update failed: error:
  unexpected argument '--no-auto-update' found` plus
  `grok upgrade heartbeat non-fatal: write_service_health_http() got
  an unexpected keyword argument 'last_error'`. `systemctl show
  radon-grok-upgrade.service -p Result,NRestarts,ExecMainStatus` →
  `exit-code` / `0` / `1`.
- **Discriminating check:** `grok update --help` has `--check`,
  `--json`, `--version`, and no `--no-auto-update`. `grok update
  --check --json` uses `currentVersion` and `latestVersion`. Python
  Turso canary is not this exit (the process died before a ledger
  read). `/api/service-health` 401 without the probe token is
  anonymous. No `/home/radon/.radon-deploy-transition.json`.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. Not `ib-gateway-grouped`.
- **Remediation (code):** parse `currentVersion` / `latestVersion`
  (old keys still work). Call `grok update` or `grok update --version
  <latest>` with no `--no-auto-update`. Pass the failure string as
  `error={"message": ...}`. Do not restart-flap; the unit is not on
  `RERUNNABLE_ONESHOT_UNITS`. The timer resolves its candidate at run time;
  verify the smoke/promotion result and LKG record using
  [binary recovery](grok-page-responder.md#binary-recovery). Do not infer
  the installed version or LKG availability from this historical incident.
- **Regression:** `scripts/tests/test_grok_upgrade.py`
  (`test_parse_update_check_grok_103_version_keys`,
  `test_update_argv_omits_flag_grok_update_rejects`,
  `test_pins_latest_version_and_promotes`,
  `test_failure_passes_error_dict_not_last_error`).
- **Code:** `scripts/grok_upgrade.py` (`parse_update_check`,
  `install_candidate_cli`, `_record_health`).

## grok-upgrade-update-rollback-needs-symlink

**`radon-grok-upgrade.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) when `grok update` cannot `readlink` the candidate
binary.** Peak: 2026-10-01 07:41:52Z, page
`2e9419cb9d0d15abc107af4f2bb97ee4`, paged 07:45:01Z. Exec span was about
3s, not `TimeoutStartSec=1200`. Exit status 1.

- **Mechanism:** `Type=oneshot`, no `Restart=`. LKG was CLI 1.0.44 /
  `grok-4.7`. `decide_upgrade` asked for 1.0.46. `install_candidate_cli`
  `copy2`'d the resolved live ELF onto
  `$GROK_HOME/bin/grok` (a regular file) and ran
  `grok update --version 1.0.46` with `HOME` and `GROK_HOME` set to the
  candidate. CLI 1.0.44 captures rollback with `readlink` of that path.
  A regular file returns `EINVAL`. The CLI exited 1 with
  `Error: Auto-update failed: capturing rollback state for
  <candidate>/bin/grok: reading prior symlink target
  <candidate>/bin/grok: Invalid argument (os error 22)`. The upgrader
  slices stderr to 300 characters before the heartbeat, so the journal
  line ends at `Invalid arg`. Live symlinks and
  `/var/lib/radon/grok_lkg.json` stayed on 1.0.44 (mtime 2026-09-30
  17:32Z). `requires_ib` is false. `/health/lite` stayed
  `auth_state=authenticated`. The unpromoted candidate directory was
  removed.
- **Detection:** journal line `candidate grok update failed: Installing
  Grok 1.0.46 (current: 1.0.44)...` and `reading prior symlink target`.
  `systemctl show radon-grok-upgrade.service -p
  Result,NRestarts,ExecMainStatus` → `exit-code` / `0` / `1`.
- **Discriminating check:** stage a private copy two ways and run
  `grok update --version 1.0.46` with `HOME` and `GROK_HOME` on that
  tree only. A regular file at `bin/grok` reproduces os error 22. A
  relative symlink `bin/grok -> ../downloads/grok-linux-x86_64` (payload
  is a distinct copy of the ELF) installs 1.0.46 and retargets the
  symlink at `../downloads/grok-1.0.46-linux-x86_64`. Confirm the live
  inode and mtime of `/home/radon/.grok/downloads/grok-linux-x86_64`,
  `/home/radon/.grok/bin/grok`, and `/home/radon/.local/bin/grok` do
  not change. Python Turso canary is not this exit (no ledger read).
  `/api/service-health` 401 without the probe token is anonymous. No
  `/home/radon/.radon-deploy-transition.json`. `Result=signal` or exit
  143 inside a deploy window is `deploy-stop-clean-oneshot-signal`.
  A `pytest-of-` target on the live symlink is
  `grok-live-binary-relinked-by-pytest`. `unexpected argument
  '--no-auto-update'` is `grok-upgrade-update-rejects-no-auto-update`.
  Not `ib-gateway-grouped`.
- **Remediation (code):** copy the resolved CLI to
  `<candidate>/downloads/grok-linux-x86_64` and symlink
  `<candidate>/bin/grok` to `../downloads/grok-linux-x86_64` before
  `grok update`. Do not point that symlink at the live ELF. Do not
  restart-flap. The unit is not on `RERUNNABLE_ONESHOT_UNITS`. The
  next 07:40 UTC timer installs 1.0.46 after this deploys. Live stays
  on 1.0.44 until that promote.
- **Regression:** `scripts/tests/test_grok_upgrade.py`
  (`test_update_readlink_needs_installer_symlink`).
- **Code:** `scripts/grok_upgrade.py` (`_stage_candidate_binary`,
  `install_candidate_cli`).

## grok-live-binary-relinked-by-pytest

**`radon-grok-upgrade.service` and `radon-grok-page-responder.service`
fail with `FileNotFoundError: /home/radon/.local/bin/grok`.** First seen
2026-09-29 07:51Z.

- **Mechanism:** `/home/radon/.local/bin/grok` links to
  `/home/radon/.grok/bin/grok`, and that link pointed into
  `/tmp/pytest-of-radon/.../scratch/candidate/bin/grok`. A pytest run in
  the responder clone (a Grok fix session) ran
  `test_pins_latest_version_and_promotes`. `promote_live_symlink` then
  relinked `Path.home()/.grok/bin/grok` whenever that directory existed,
  so the real installer entry was repointed at the test candidate. Pytest
  pruned its old basetemp and the link dangled.
- **Discriminating check:** `readlink -f /home/radon/.local/bin/grok` and
  `readlink /home/radon/.grok/bin/grok` show a `pytest-of-` path. A
  promote by the timer points only into `/var/lib/radon/grok-upgrade`.
- **Remediation (ops):** follow the canonical
  [binary recovery procedure](grok-page-responder.md#binary-recovery),
  including target validation, runtime-lock exclusion, verification and
  rollback. An existing LKG record alone does not authorize relinking or
  executing its target.
- **Remediation (code):** the upgrader moves only `--live-bin` and an
  explicit `--alias-bin` (the unit passes `/home/radon/.grok/bin/grok`),
  and refuses a candidate outside `--scratch`. Upgrade tests fake HOME,
  and `scripts/tests/conftest.py` fails any test that changes the host's
  real `~/.grok/bin/grok` or `~/.local/bin/grok`.
- **Regression:** `scripts/tests/test_grok_upgrade.py`
  (`fake_home`, `TestPromoteTouchesOnlyGivenPaths`),
  `cloud/tests/test_grok_upgrade_setup.py`
  (`test_upgrade_unit_names_every_link_it_may_move`).
- **Code:** `scripts/grok_upgrade.py` (`promote_live_symlink`, `main`),
  `cloud/services/radon-grok-upgrade.service`.

## api-unit-restart-operator-timeout

**`radon unit restart radon-api.service` exits 70 while the API restart
succeeds, and the caller unit pages P1 `Result=exit-code` (`NRestarts=0`).**
Peak: 2026-10-06 20:15Z, page `77becdbdfc506a32c447c10283efe6b4`. Transient
unit `radon-trusted-peers-restart.service` (not in the repo), description
"Restart radon-api after close to load RADON_TRUSTED_TAILNET_PEERS".

- **Mechanism:** ExecStart was `/usr/local/bin/radon unit restart radon-api.service`.
  `UNIT_ACTION_TIMEOUT_SECS` defaulted to 20, and the `unit` verb's deploy-lock
  wrapper defaulted to 40. `run_systemctl_bounded` treats systemctl exit 124
  or 137 as exit 70 (`REFUSING unit action: systemctl timed out`). The API
  container stops through `radon-app-runtime halt` with a 30s grace, then
  starts again. This run exited 70 at 20.5s (20:10:00Z to 20:10:20Z).
  `radon-api` went inactive at 20:10:27Z and active at 20:11:03Z
  (`Result=success`). The transient unit stayed `failed`. It is `Type=simple`,
  so the oneshot exit-code latch does not downgrade the re-page. IB was
  unused. `/health/lite` stayed authenticated and `:8330` `overall_state`
  stayed `up`.
- **Detection:** `systemctl show` on the caller is `exit-code` / `NRestarts=0`
  / `ExecMainStatus=70` / `Transient=yes`, ExecStart is `radon unit restart`,
  and the target unit's `ActiveEnterTimestamp` is after the caller's
  `ExecMainExitTimestamp` with `Result=success`.
- **Discriminating check:** exit 70 plus a target that becomes active. A
  target that stays inactive is a real stop/start failure, still P1.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. If `/health/lite` is down too, stand
  down and treat it as the API, not this wrapper. Do not `radon restart`
  (that cycles Gateway).
- **Remediation (code):** the `unit` verb waits `UNIT_VERB_TIMEOUT_SECS`
  (225s: longest app-unit `TimeoutStopSec` 120 plus default `TimeoutStartSec`
  90 plus 15s slack). The lock wrapper for that verb is 240s so it does not
  SIGTERM the child first. Other verbs keep their shorter bounds. Do not
  restart the API again; it is already up. `systemctl reset-failed` on the
  transient caller clears the latched failed unit. The control daemon's
  panel restart cap (`UNIT_TIMEOUT_S` 60s) is a separate caller.
- **Regression:**
  `cloud/tests/test_operator_unit_restart_budget.py`
  (`test_unit_verb_budget_covers_stop_then_start`,
  `test_unit_restart_that_outlives_its_bound_exits_70`).
- **Code:** `cloud/scripts/operator-radon.sh` (`UNIT_VERB_TIMEOUT_SECS`,
  `unit` verb `ACTION_TIMEOUT_SECS`).

## Grok auto-response on iPhone P1 pages

Canonical: [`grok-page-responder.md`](grok-page-responder.md).

The same watchdog send that buzzes Pushover on the iPhone writes a
`watchdog_pages` row (sanitized excerpt, one ticket per service/kind/UTC
hour). After [finalization](grok-page-responder.md#finalize-and-verify),
VPS `radon-grok-responder.timer` claims the row as the isolated
`radon-responder` account. Until then, and after a rollback, the legacy
`radon-grok-page-responder.timer` (`scripts/grok_page_responder.py`,
dedicated clone `/home/radon/radon-page-responder`) claims it. The live
unit runs headless Grok with this playbook: diagnose, stand down when this
runbook says so, otherwise TDD and ship. A normal-priority `radon grok:`
follow-up reports the disposition. After a `fix/**` push,
`scripts/ir_ensure_pr.py` opens a PR against `main` (never merges). Joe
or Mac Mini `gh` merges after CI green. Then a green live gate,
`deploy_notify.py` sends `radon deploy live`. Neither follow-up is P1.

Laptop launchd is off. Kill switches: `GROK_PAGE_RESPONDER=0`,
`GROK_PAGE_AUTOSHIP=0` (diagnose only), `GROK_PAGE_AUTOPUSH=0`.
Install: `docs/grok-page-responder.md`.

The Grok page responder owns open diagnoses. No session-start hook surfaces
`data/incidents_remote/*.diagnosis.md`; read them on demand.

## performance-twr-nightly-flow-history

**`/performance` retains the full NAV window but shows `-- TWR`, `INFERRED_FLOW_CANDIDATE`, and `SUBPERIOD_SUSPECT` after nightly Activity ingestion.**

- **Incident:** 2026-09-16, a one-day September 15 statement produced 185 NAV observations, 182 included returns and two suspect sessions. The January 13 and February 6 external flows remained in the verified ledger but were absent from the new payload.
- **Mechanism:** extending the saved NAV series without extending its corresponding flow history treated the short statement's empty flow section as zero flows for the entire account history.
- **Repair:** reconcile statement-covered flows with verified historical flow coverage alongside the NAV extension. The statement owns its covered interval, including explicit zero-flow corrections. Missing ledger or coverage evidence must still suppress publication; never apply the suggested NAV residual as a deposit.
- **Recovery:** use the existing no-SendRequest performance rebuild against retained NAV and flow mirrors after checking their coverage. Confirm `n_suspect=0`, correct external-flow totals, full period bounds and non-null TWR in both the disk payload and served snapshot. The nightly ingest repair is still required to prevent recurrence.
- **Regression:** `scripts/tests/test_flex_from_file.py` covers historical deposits with a short empty-flow statement; browser coverage preserves degraded gating and verifies a corrected payload restores the full-period TWR.

## newsfeed-share-missing-subscription-502

**Status:** historical incident. Newsfeed voice rewriting was retired on
2026-10-29. Share now uses sanitized original article copy and Compose on X is
available independently of media generation.

- **Prerequisites:** operator access to the Share panel. The retained `POST /api/newsfeed/share` endpoint still enforces operator access and rate controls.
- **Blast radius:** the retirement covers Newsfeed Share rewriting. Explain and research-pipeline editorial review retain their existing behavior.
- **Diagnosis:** authorized requests to the retired endpoint return `410` JSON with `Cache-Control: no-store`. A share panel calling this endpoint is a stale client.
- **Stop:** do not repair subscriptions, change billing, or restore a rewrite service to recover sharing. Credential binding for remaining consumers belongs to [the credential runtime owner](operations.md#encrypted-credential-store-profile-credentials-tab).
- **Verify:** opening Share must provide original copy and an enabled Compose on X control while the preview prepares. No rewrite request or model call should occur. The retired endpoint contract is pinned by [`newsfeed-share-api.test.ts`](../web/tests/newsfeed-share-api.test.ts).
- **Rollback:** use the [deployment and rollback owner](../cloud/CLAUDE.md#deployment-contract) for a stale client deployment. Preserve the retirement behavior.
- **Escalate:** provide the client revision, request time and sanitized endpoint status. Never attach grants, cookies or the container environment.

---

## aa-frontier-ok-heartbeat-exit

**`radon-aa-frontier-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`) after the basket is already current, when the ok
service_health write raises.** Peak: 2026-10-08 22:14Z, page
`57803bcca18b6fcfe4630c1d8b0bd82e`. The next start (22:22Z) exited 0.

- **Mechanism:** Daily 07:00 UTC timer. `Type=oneshot`, no `Restart=`.
  The 07:00 run wrote `~/.radon/ai-cycle/aa-frontier-refresh.json`
  (`completed_date=2026-10-08`) and left `aa-frontier-basket` ok. A
  later start the same UTC day takes the already-current short circuit
  and does not rewrite that file. `main` then called `_write_health("ok")`
  inside the same `try` that maps every non-`CatalogError` to exit 1 and
  an error health row. The stored detail was exactly
  `{"message": "Artificial Analysis frontier refresh failed"}` at
  22:14:39Z. Host metrics showed the service `failed` from 22:15:43Z
  until a start at 22:22:16Z exited 0 (health ok 22:22:18Z, state file
  still 07:00:50Z). `NRestarts=0`. Edge and `:8321/health/lite` stayed
  up. Not IB. The error row itself was written, so Turso was accepting
  writes in that second.
- **Detection:** journal stdout
  `{"status": "error", "reason": "Artificial Analysis frontier refresh failed"}`
  with no catalog sentence (`HTTP`, `transport failed`, `incomplete`,
  `No eligible`). `systemctl show` on that invocation is `exit-code` /
  `NRestarts=0` / `ExecMainStatus=1`. State file `checked_at` stays on
  the earlier success. `service_health_events` for `aa-frontier-basket`
  goes ok to error with that generic message, then ok on the next
  successful start.
- **Discriminating check:** detail message is the generic string, not a
  `CatalogError` sentence, and the state file was not rewritten in the
  failed run. A `CatalogError` (HTTP status, transport, incomplete
  catalog, missing provider, read-back mismatch) still exits 1 on
  purpose. `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. Python Turso `SELECT 1` failing
  in the same minute is a platform outage: stand down, do not
  restart-flap. If `/health/lite` is down too, stand down.
- **Remediation (code):** the ok heartbeat is best-effort. A failure
  there logs `service_health heartbeat failed` and the oneshot still
  exits 0, without writing an error row. Refresh failures still record
  error health, include the exception class, and exit 1. Do not
  `reset-failed` as the fix. The unit is not on
  `RERUNNABLE_ONESHOT_UNITS`. The 22:22 start already cleared this
  page. The next timer is 07:00 UTC.
- **Regression:**
  `scripts/tests/test_aa_frontier_refresh.py::test_ok_heartbeat_timeout_does_not_fail_the_oneshot`,
  `test_refresh_failure_still_exits_one_and_names_the_exception_class`.
- **Code:** `scripts/aa_frontier_refresh.py` (`_record_ok_health`, `main`).

## aa-frontier-preview-display-name

**`radon-aa-frontier-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`, `ExecMainStatus=1`) on the 07:00 UTC timer when the only
scored Mistral row is a stable slug whose display name says Preview.**
Peak: 2026-10-28 07:04Z, page `20e25092fdae5b3e816ca688ed48c54d`. State
file stayed on `completed_date=2026-10-27`. Health row `aa-frontier-basket`
stored `No eligible frontier model for provider mistral`.

- **Mechanism:** The selector treated `\bpreview\b` on the display name
  the same as a preview slug. `mistral-large-4` ("Mistral Large 4 Preview",
  released 2026-10-06, priced, intelligence index present) was excluded.
  On 2026-10-28 the publisher no longer returned a positive intelligence
  index for the other Mistral rows, so the provider had zero candidates.
  `select_frontier_models` raised `CatalogError`, `main` wrote the error
  health row and exited 1. OpenAI through Alibaba still had eligible
  rows. The run was about three seconds, so this was not the 30s
  transport timeout. Edge and `/health` stayed up. Not IB. Turso accepted
  the error write. Not the 2026-10-08 ok-heartbeat case: the state file
  was not already current, and the detail is a `CatalogError` sentence.
- **Detection:** `service_health` detail
  `No eligible frontier model for provider mistral`. Journal stdout
  `{"status": "error", "reason": "No eligible frontier model for provider mistral"}`.
  `systemctl show` is `exit-code` / `NRestarts=0` / `ExecMainStatus=1`.
  State `checked_at` stays on the previous success.
- **Discriminating check:** the catalog still contains `mistral-large-4`
  with positive input and output prices and a positive intelligence
  index, and every other Mistral row fails the score or price check.
  A slug that itself contains `preview`, `experimental`, `alpha`, `beta`,
  or an `exp` token must still fail closed. A specialist name
  (`vision`, `code`, and the rest of that list) must still fail closed.
  `Result=signal` or exit 143 inside a deploy window is
  `deploy-stop-clean-oneshot-signal`. Python Turso `SELECT 1` failing
  in the same minute is a platform outage: stand down.
- **Remediation (code):** judge unstable-release tokens on the slug
  only. Keep specialist tokens on the slug and the display name. Do not
  `reset-failed` as the fix. The next timer is 07:00 UTC. A manual
  start after the deploy picks up `mistral-large-4` and rewrites the
  state file.
- **Regression:**
  `scripts/tests/test_aa_frontier_refresh.py::test_stable_slug_survives_preview_display_name_when_it_is_the_only_scored_row`,
  `test_unstable_slug_still_rejects_the_only_scored_row`,
  `test_specialist_display_name_still_rejects_a_stable_slug`,
  `test_preview_display_name_outside_the_frontier_band_does_not_replace_the_leader`.
  On 2026-10-29 a preview slug that is the only scored row is kept. See
  `aa-frontier-preview-slug-rename`. Experimental, alpha, beta, and exp
  slugs still fail closed.
- **Code:** `scripts/aa_frontier_refresh.py` (`_UNSTABLE_RELEASE_SLUG`,
  `_PREVIEW_SLUG`, `_SPECIALIST_MODEL`, `_candidate`).

## aa-frontier-preview-slug-rename

**`radon-aa-frontier-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`, `ExecMainStatus=1`) on the 07:00 UTC timer when the only
scored Mistral row is the shipping model renamed onto a preview slug.**
Peak: 2026-10-29 07:03Z, page `ca76efea59ce98d37e851b9b96cf1494`. State
file stayed on `completed_date=2026-10-27`. Health and journal reason:
`No eligible frontier model for provider mistral`. Image
`ghcr.io/joemccann/radon-python:e3b7788145d5c9e19fe71d5d926b5638b1a7f4a9`
already contained the 2026-10-28 display-name fix.

- **Mechanism:** The 2026-10-28 07:17 catalog still had slug
  `mistral-large-4` ("Mistral Large 4 Preview", released 2026-10-06,
  priced, intelligence index about 25.3) and the current selector kept
  it. By the 2026-10-29 07:03 run the public model list had renamed that
  slug to `mistral-large-4-preview` and dropped `mistral-large-4`. The
  07:20 ai-cycle raw catalog (716 rows) matches that: positive prices,
  intelligence index 25.3, zero stable Mistral candidates, and no
  `mistral-large-4` row. The
  slug check treated `preview` as an unstable release, every other
  Mistral row still failed the score or price check, and
  `select_frontier_models` raised `CatalogError`. OpenAI through Alibaba
  still had eligible rows, so the exception named mistral. The run was
  about one second, so this was not the 30s transport timeout. Edge and
  `/health/lite` stayed up (`database: up`). Not IB. Not the 2026-10-08
  ok-heartbeat case: the state file was not already current, and the
  detail is a `CatalogError` sentence.
- **Detection:** `service_health` detail
  `No eligible frontier model for provider mistral`. Journal stdout
  `{"status": "error", "reason": "No eligible frontier model for provider mistral"}`.
  `systemctl show` is `exit-code` / `NRestarts=0` / `ExecMainStatus=1`.
  State `checked_at` stays on the previous success.
- **Discriminating check:** rename the prior catalog's
  `mistral-large-4` slug to `mistral-large-4-preview` and the selector
  raises the same `CatalogError`. The public model page for
  `mistral-large-4` is gone and `mistral-large-4-preview` is the scored,
  priced row. A stable scored sibling must still win, and a preview slug
  must not set the frontier floor. An experimental, alpha, beta, or exp
  slug that is the only scored row must still fail closed. A specialist
  name must still fail closed. `Result=signal` or exit 143 inside a
  deploy window is `deploy-stop-clean-oneshot-signal`. Python Turso
  `SELECT 1` failing in the same minute is a platform outage: stand down.
- **Remediation (code):** keep preview slugs out of the candidate pool
  while any stable candidate remains. If that pool is empty, select the
  preview slug instead of failing the oneshot. Do not `reset-failed` as
  the fix. The next timer is 07:00 UTC. A manual start after the deploy
  rewrites the state file.
- **Regression:**
  `scripts/tests/test_aa_frontier_refresh.py::test_renamed_preview_slug_is_kept_when_it_is_the_only_scored_row`,
  `test_unstable_slug_still_rejects_the_only_scored_row`,
  `test_selects_highest_scoring_current_text_model_per_provider`.
- **Code:** `scripts/aa_frontier_refresh.py` (`_PREVIEW_SLUG`,
  `_candidate`, `select_frontier_models`).

## aa-frontier-catalog-410

**`radon-aa-frontier-refresh.service` oneshot pages P1 `Result=exit-code`
(`NRestarts=0`, `ExecMainStatus=1`) on the 07:00 UTC timer, and the
07:16 ai-cycle start repeats it, when the catalog URL returns HTTP 410.**
Peak: 2026-11-06 07:16Z, page `9734adb77f1e50445f2c0ec402aaba14`. Health
row `aa-frontier-basket` stored
`Artificial Analysis catalog returned HTTP 410`. The same minute
`ai-cycle` stored `Enabled publisher collection failed; inspect source statuses`.

- **Mechanism:** Daily 07:00 UTC timer, then `radon-ai-cycle.service`
  `Wants=` the same oneshot at 07:16. Both callers GET
  `https://artificialanalysis.ai/api/v2/data/llms/models`. That path
  returned HTTP 410 with `The legacy /api/v2/data/* endpoints were
  retired on Wed, 04 Nov 2026 23:59:59 GMT`. The run was under a second
  of container time, so this was not the 30s transport timeout. The
  error row was written. `/health/lite` stayed `database: up`. Not IB.
  Not the 2026-10-08 ok-heartbeat case and not a missing-provider
  `CatalogError`: the detail is the HTTP status sentence.
- **Detection:** journal stdout
  `{"status": "error", "reason": "Artificial Analysis catalog returned HTTP 410"}`.
  `systemctl show` is `exit-code` / `NRestarts=0` / `ExecMainStatus=1`.
  An unauthenticated GET of the legacy path returns the same 410 JSON
  and names `https://artificialanalysis.ai/data-api/migrate-v2-data`.
- **Discriminating check:** the legacy path is HTTP 410 even with a
  dummy key. `GET /api/v2/language/models/free` is 401 without a key
  and 401 for a dummy key, not 410. Python Turso `SELECT 1` failing in
  the same minute is a platform outage: stand down. `Result=signal` or
  exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`.
- **Remediation (code):** call the free language-model list, which
  accepts any valid key and still has slug, creator id, release date,
  input and output prices, and the intelligence index. Follow `page`
  until `has_more` is false. A page loop past 25 pages fails closed.
  Do not `reset-failed` as the fix. The next timer is 07:00 UTC. A
  manual start after the deploy rewrites the state file.
- **Regression:**
  `scripts/tests/test_aa_frontier_refresh.py::test_retired_data_endpoint_410_follows_paginated_free_catalog`,
  `test_catalog_pagination_bound_fails_closed_without_a_partial_basket`,
  `scripts/tests/test_ai_cycle_collectors.py::test_aa_collection_follows_paginated_free_catalog_after_data_endpoint_410`.
- **Code:** `scripts/ai_cycle/aa_catalog.py`, `scripts/aa_frontier_refresh.py`
  (`fetch_catalog`), `scripts/ai_cycle/collectors.py` (`_collect_aa_catalog`),
  `scripts/credential_validators.py`, `scripts/llm_token_index.py`.

## pnl-story-stock-entry-timing

**A realized stock P&L story shows entry price and exit timestamp but omits entry timestamp and hold duration.**

- **Observed artifact:** 2026-10-13 TQQQ, 10,000 shares, realized P&L $11,435.65. Canonical `executed_orders` contains ten opening fills at 15:46:31–32Z and ten closing fills at 16:30:30Z; the rendered story contained no ENTRY timestamp or HELD row.
- **Mechanism:** `positionGroupShareData` matched only OPT opening fills, while the fully closed stock had no remaining portfolio position. The realized-P&L identity recovered the entry price but no time; the per-ticker latest journal date was the same-day opening date and was intentionally rejected as an imprecise intraday source. The export route also required prices to render timestamps, trusted a client-supplied duration, and appended PST during daylight time.
- **Discriminating check:** read the affected stock's canonical executed fills and inspect the actual story request. If fully matching opening executions precede the close but `entryTime` is absent, run `share-pnl-stock-timing.test.ts`. Missing opening history is unknown data, not authority to synthesize midnight or an estimated holding period.
- **Repair:** `orders/stockEntryTime.ts` replays stock executions by conId, consumes preceding closes, and requires full target quantity matching. Its output adds timing without changing P&L/entry-price arithmetic. Precise execution time outranks the date-only portfolio fallback. `/api/share/pnl` derives measured hold duration, preserves timestamp-only rows, and uses seasonal Pacific zone labels.
- **Verification:** the sanitized twenty-fill fixture reproduces the supplied artifact; `share-pnl-timing-render.test.ts` asserts actual export tree content, and the pictured TQQQ case in `mobile-executed-journal.spec.ts` exercises the real 1080×1920 PNG route and saves a browser preview. Inspect ENTRY at 8:46 AM PDT, HELD 44 minutes and EXIT at 9:30 AM PDT.
- **Rollback:** revert this focused fix through the normal CI-gated deployment path; no journal updates, broker actions or migrations are needed.

2026-10-16 ordered-merge verification: CI38968359522 / job117200713229 reproduced three retry-control regressions (3031 other tests passed). Each GET retry now consumes the remaining per-run and OpenRouter budgets; POSTs with lost responses are not replayed. No local suites.

2026-10-16 ordered-merge verification: CI38968332478 / job117200674258 reproduced all four lost-write-response regressions (645 other tests passed). Retry only proven SELECT pipelines and retain all preceding cap, closure and pool-retirement defenses. A lost status line is never evidence that a write did not commit.

2026-10-16 ordered-merge reconciliation: combined head08540ee2, CI38968880813 / job117208493390 reproduced four legacy nonfatal-read assertions (1599 other tests passed). Preserve the later stricter policy: a recovered check must prove persisted coverage; repeated disconnects/timeouts remain unverified and fail. Keep no-replay, real-gap, statement-error and exhausted-budget controls. Existing activity NAV repair remains an idempotent saved-statement repair, not cash/journal replay.


## retired-dropbox-research-health

**A stored `dropbox-research` error is the retired shared-folder watcher, not a live database incident.**

- **Symptom:** Turso `service_health` still has `dropbox-research` in `error`, often with an old `DbHttpError`. A knowledge note may repeat that stored text. The row is not a page.
- **Prerequisites:** read-only checks. Do not start units, write Turso, clear stage health, or requeue research work.
- **Blast radius:** starting `radon-research.service` runs the retired Dropbox watcher and can publish from the old queue. `State.requeue_with_note` spends model review on a feed that is no longer the source. The unit watchdog does not page that unit, so a running watcher can stay silent.
- **Safe diagnosis:** compare the stored row with the presented row. `build_status` runs `present_service_health_section` before `/status` returns `service_health`. A leftover `dropbox-research` row is copied with `state` `retired`, `retired` true, `last_error` null, `unit` `radon-research.service`, and `succeeded_by` `marketdesk-research` and `marketdesk-pdf`. Its `review_stage.runs_on` is empty. `/api/service-health` drops the row from applicable services and sets `research.review_stage.retired` with `runs_on` empty. `is_service_monitored("dropbox-research")` is false, and the unit check skips `radon-research.service`. Live research health is `marketdesk-research` and `marketdesk-pdf`.
- **Stop conditions:** do not `systemctl start` or enable `radon-research.service`. Do not clear `health-review.json` as a repair. Do not call `State.requeue_with_note`. Do not treat the stored `DbHttpError` as a current Turso outage. If `systemctl is-active radon-research.service` is `active`, stop and use the retire path in [Private Dropbox research runtime](operations.md#private-dropbox-research-runtime). If `marketdesk-research` or `marketdesk-pdf` is `error`, use that row's own runbook.
- **Verification:** the presented `/status` row is `retired` with `last_error` null, and the two live research rows are the ones evaluated. A raw stored error with no presented `retired` marker means this reader is not the build that marks it.
- **Rollback:** none. This is a read of the retired-row presentation. Do not re-enable the watcher to make the stored row look current.
- **Escalation:** if `/status` still shows `dropbox-research` as `error` with a non-null `last_error` on a build that contains `scripts/health_service/retired.py`, stop. Do not start the unit while that result is unknown.

## research-idle-review-stale-db-error

**Do not execute this repair.** `radon-research.service` is retired. A leftover review-health `DbHttpError` is [retired dropbox research health](#retired-dropbox-research-health). The steps below record the 2026-10-17 incident only.

**Research review remains red after database recovery; database failures exhaust document attempts.**

- **Observed 2026-10-17:** production `c1ea5501` was active with no automatic research restarts. The review health file still carried `DbHttpError` from 2026-10-15T20:02:02Z, although the same-host API transport `SELECT 1` succeeded in 41 ms and the authenticated service-health route had no synthetic Turso error. Three completed Oct 14 documents had six attempts, `held/DbHttpError` results and no review artifact.
- **Mechanism:** an empty review queue returns before updating stage health, while aggregation republishes the old error with fresh discovery timestamps indefinitely. Separately, a database read failure before model review consumes the document's evidence-failure budget and eventually completes the document as held. Editorial HELD_EXPIRED outcomes are a separate 24-hour mirror transition, not proof of database failure.
- **Discriminating checks:** compare `health-review.json.updated_at` with discovery timestamps; run `api.db_http.hrana_execute('SELECT 1', timeout=2)` inside the live research container; inspect authenticated `/api/service-health` body; join local work to ingestion and distinguish current ready work from superseded revisions. Never infer current database outage from an old stage error alone.
- **Repair:** verify idle database access with a read-only, two-second canary no more than once per minute. Clear review health only after the expected result. Park database failures without spending document attempts; retain independent source, numeric, date and image verification.
- **Recovery:** snapshot exact affected keys/revisions/results, check the retained Dropbox PDF content hash and sealed cached evidence, exclude superseded/deleted revisions and existing outbox publications, then use `State.requeue_with_note(key, None)` for infrastructure-failed completed work only. Do not inject a `publish` feedback note. Let the normal daemon review and publish through its outbox; verify canonical posts and provenance afterward. Preserve prior artifacts before rerunning.
- **Non-recoverable by queue reset:** no-candidate, verification/crop/publisher holds and the 1..100-page extraction guard require their own source evidence. On this incident, the eleven generic extraction errors were all over 100 pages; two pending rows were superseded. Do not bulk-reset attempts or raise the page limit as an incident shortcut.
- **Regression (deleted 2026-11-11 with the watcher code):** `scripts/tests/test_research_ingestion.py` exercised idle failure/recovery, invalid canaries, probe rate limits and real database exceptions before/during review at both ends of the attempt budget. Regression-only head `00d6e601`; GitHub results and deployment evidence are recorded on PR #1119.

- **API transport follow-up (#1120):** API Hrana was a separate implementation from shared `db.hrana_http`. Its reused-socket `getresponse()` disconnect had no read retry, while its request-error branch could replay a write whose outcome was unknown. `test_hrana_http_keepalive.py` now exercises both transports with real HTTP peers, including post-receipt send failures and lost status lines. Regression-only `c1dead71`, GitHub run `39044128899`, job `117429409148`: 16 failed, 678 passed. Port the shared SELECT-only payload classifier and one-fresh-connection policy; retire sockets on every failed fresh attempt and never replay ambiguous writes. An observed `DbHttpError` alone does not identify its underlying exception.

## research-codex-subscription-retired-model

**Research review parks after provider exhaustion and Codex returns an unsupported-model error.**

- **Observed 2026-10-17:** normal review replay reached the Codex subscription fallback, which returned HTTP400 for the checked-in GPT-5.5 default. [OpenAI's retirement notice](https://learn.chatgpt.com/docs/models) retires that model from ChatGPT sign-in on October 14; API-key sessions are unaffected. This is separate from a database failure or an editorial rejection.
- **Discriminating checks:** inspect the authentication kind and resolved model without logging credentials. The existing account completed one bounded, tool-free, two-synthetic-image request with `gpt-6.1-sol`: HTTP200, terminal `response.completed`, exact values from both images, 2,790 ms. The public model catalog returned403 for this existing token flow, so a bundled or cached catalog alone cannot establish current entitlement.
- **Repair:** choose the proven replacement only for default subscription requests. Preserve API-key defaults, explicit `OPENAI_MODEL` choices, the existing endpoint and credential handling. Requests with attached research images honor `OPENAI_VISION_MODEL` before `OPENAI_MODEL`; text-only requests retain the generic override. Do not silently redirect subscription failures to prepaid OpenAI credentials.
- **Recovery:** provider outages park normal review work without spending document attempts. Let the daemon retry through independent source, date, numeric, crop and image verification. Do not inject publication feedback, reset editorial holds or weaken the PDF page limit. Token renewal, billing failures and upstream timeouts require their own evidence; this repair does not assert they are resolved.
- **Regression:** `scripts/tests/test_model_ladder.py` covers subscription versus API-key selection across text, research images and vision extraction, override precedence, request routing and prepaid policy. Exact red/green CI evidence is recorded on PR #1121.

## research-decorative-assets-block-text-only

**A measured text finding is rejected because its cited pages contain a photo, logo or prose crop.**

- **Observed 2026-10-17:** all 23 expired review decisions completed before the persisted database error. Visual inspection of three rejected source assets found a stock photograph, a prose page and a skyline photograph with prose. One valid text-only RESELECT response was rejected unconditionally, despite the prompt explicitly permitting it when no figure supports the finding. Two selected non-data crops were rejected before the normal text verification and generated-chart path.
- **Discriminating checks:** inspect retained review reason codes, exact cited-page catalogue IDs and original crop pixels. Catalogue titles, raster/vector labels and the SELECT model's assertion do not establish whether an asset is a chart. Unsupported numerical claims, transposed values, duplicate findings and unresolved publisher evidence remain separate holds.
- **Repair:** reuse the independent visual figure-matching request. Permit text-only routing only when its structured result accounts exactly once for every cited-page catalogue asset and explicitly identifies every asset as non-data decoration or prose. Missing, duplicate, untyped, unknown or uninspected IDs fail closed; real charts, tables and chart fragments remain in the existing matching/completeness path. Never exceed the image-review cap or infer that an omitted asset is harmless.
- **Verification:** the ordinary claim/source/number/novelty checks still run after non-data clearance. Decorative PNGs are never published as charts. Generated charts still require grounded data, accurate publisher attribution and a separate agent's rendered-PNG review. Provider outages propagate for normal queue parking.
- **Recovery:** only individually audited current revisions affected by this routing defect may be retried after deployment. Verify live Dropbox identity/content hash, sealed cached evidence, absence of prior publications/outbox/operator feedback, and exact original review state; preserve every original review/crop/PDF in a checksummed backup. Atomically requeue with a unique recovery ledger, without publication feedback. Existing editorial decisions and the PDF page limit remain in force.
- **Regression (deleted 2026-11-11 with the watcher code):** `scripts/tests/test_research_intake.py` covered photo/prose clearance, exact all-assets coverage and image caps, malformed IDs/reselection, real/incomplete charts, provider failures, retained claim gates and separate generated-PNG verification. GitHub regression-only integration `96512183`, run39046492003/job117436193779: 27 failed, 2606 passed. Final green evidence belongs to PR #1121.

## research-recovery-consumes-busy-feedback

**An operator vote is acknowledged while its document is still pending or processing, without applying its instruction.**

- **Mechanism:** `feedback.apply` marked every actionable vote handled even when `State.requeue_with_note` refused busy work. File-based votes could select an older finished revision while the current revision was busy, or resurrect retained published history after the latest revision was deleted. The queue update and handled marker also committed separately, so marker failure could leave an instruction applied without its durable acknowledgment.
- **Repair:** resolve the latest file revision before checking whether it is live, preserve refused votes for live targets and acknowledge successful queue changes in the same SQLite transaction as their note. Guard the mutation against an already-handled ID inside the write transaction. Unknown, deleted and superseded direct targets retain their existing terminal handling; non-feedback requeues retain their two-argument interface.
- **Recovery fence:** perform network preflight before acquiring a short SQLite write fence. Revalidate exact completed rows and immutable evidence under the fence, then back up, hash, fsync and atomically insert the recovery ledger with the queue transition. No network calls belong inside the fence. Source/image/release hashes must prove the full tested repair is deployed first. Do not stop unrelated services or inject publication feedback.
- **Delivery bound:** busy votes remain durably unhandled; the existing 14-day, oldest-2000-row feedback polling window is unchanged. This repair does not promise unbounded eventual delivery beyond that window.
- **Regression:** `scripts/tests/test_research_feedback_actions.py` exercises pending/processing votes, latest revision lookup, completion during refusal, stale handled snapshots, terminal targets and a real SQLite trigger that aborts marker insertion. GitHub regression-only `f6b173ee`, run39047098441/job117437942440: 8 failed, 2651 passed; all decorative-routing regressions passed in that run. A real Dropbox deletion/revision fixture at `db555b91`, run39047623586/job117439480262 reproduced one failure with 2660 passing tests before the final latest-row correction.


## research-fresh-intake-starves-ready-retries

- **Observed 2026-10-17:** production `20d0843d` had 109 eligible ready documents, 94 first attempts and 15 retries. Three recovered Oct14 PDFs were the oldest eligible rows but ranked 107–109. In the prior 60 minutes, 19 first attempts completed, zero retries completed and 13 publications were mirrored; database and stage health were healthy.
- **Discriminating check:** inspect the live `State.ready` ORDER BY, join pending work to ready ingestion, compare not-before times, latest revision and feedback, and count completed first/retry attempts. Healthy throughput alone does not establish fair retry progress.
- **Mechanism:** the `attempts>0` sort key plus descending folder/row order admits an unbounded stream of fresh documents before old retries. Removing only the attempts key leaves newer folders ahead.
- **Repair:** durable one-in-four aged retry admission, oldest eligible insertion order first; preserve operator notes, eligibility, backoff and transactional claim accounting. Never reset individual attempts, set forced publication feedback or bump the affected keys.
- **Regression (deleted 2026-11-11 with the watcher code):** `scripts/tests/test_research_ingestion.py` covered continuous fresh arrivals, restart durability, failed/read-only claims, operator precedence, due/ingestion/revision gates and zero-attempt infrastructure parks. Regression-only `751170a3` and exact GitHub red/green evidence are recorded on PR #1136. A second production-derived checkpoint `e1af5ce2` reproduced two FIFO failures when newer interrupted rows carried zero not-before timestamps: run39071561404/job117510130414, two failed and2774 passed. Eligible retry order uses insertion row ID, not a backoff deadline or zero restart sentinel.
- **Verification:** normal final decisions, canonical/outbox/provenance and every resulting production source PDF/PNG must be verified. Metadata-only restoration of a Held reason uses exact canonical CAS and preserves every decision/expiry clock.

## subscription-antigravity-native-auth

- **Mechanism:** the shared subscription daemon imposed its raw-bearer forty-minute lead on AGY, whose consumers use only the native CLI. A valid native probe then fell through to an unsupported Google refresh request and returned `400 invalid_request` requiring client configuration.
- **Detection:** AGY `error` with a successful native probe and an unchanged, nonexpired canonical grant inside forty minutes. This does not establish a dead login.
- **Discriminating check:** inspect the daemon's native probe result and canonical expiry after the probe, without printing credential bytes. Actual native authentication rejection is `needs_reauth`; timeout, missing CLI, malformed file and failure to clear AGY's five-minute native renewal window are `error`.
- **Repair:** native authentication owns AGY lifecycle. Require successful native proof, current canonical reread and vault seal, and more than five minutes of actual remaining life; classify only a real expiry advance as `refreshed`. Other providers retain the forty-minute lead. See [subscription tokens](subscription-tokens.md#antigravity-native-authentication-ownership-2026-10-17).
- **Regressions:** `scripts/tests/test_subscription_tokens.py` covers valid in-skew native login, exact 300/301-second boundaries, post-probe clock advancement, native failure after rotation, missing/malformed canonical files, sealing failure and read-only proof freshness.


## research-incomplete-response-missing-terminal-evidence

**Initial SELECT fails before a fresh checkpoint, retaining only a generic incomplete-response message.**

- **Observed 2026-10-17:** after PR1136 restored retry admission, Wilson, BTIG and Goldman each received normal reserved retries. All three retained the same incomplete-response error. Their selection artifacts existed but predated the latest figure crops; no fresh selection/review checkpoint, terminal reason or token usage was retained. Database SELECT1 and API lite health remained healthy. This is not evidence of renewed starvation or a database outage.
- **Discriminating check:** inspect current work attempts/error, exact release hashes, latest figure-crop and selection timestamps, and normal retry eligibility. Require actual terminal reason/usage before diagnosing output exhaustion; stale completed selections and a 6000-token request cap alone do not establish the cause.
- **Diagnostic repair:** append only a fixed terminal-reason allowlist or missing/other and exact bounded integer input/output token counts or unknown to the existing safe incomplete-response error. Preserve its code and generic prefix; never persist arbitrary provider text, response content, prompts, IDs or other usage fields. Non-integer values (including booleans), negative counts and counts above one billion become unknown.
- **Recovery:** keep require_end_turn, terminal within-call behavior, model/request limits, normal backoff and all publication gates unchanged. Observe the next ordinary attempt. Do not accept partial JSON, bump an individual priority, reset attempts, change credentials or infer max_tokens without the new evidence. Any subsequent stage-specific remedy needs its own red/green regression.
- **Regression:** PR1139 regression-only c8ba51f8, CI39073806724: model-ladder job117516745135 reproduced19 missing-diagnostic failures with1369 tests passing. Research propagation job117516745172 reproduced1 failure with2805 passing tests at the same safe-error boundary. Exact final green and production evidence are tracked on the PR.

### Research SELECT output ceiling

For an incomplete SELECT, use the recorded allowlisted stop reason and bounded token usage rather than inferring a cause from the generic prefix. A verified normal Goldman attempt on release200e recorded `max_tokens` with21,433 input and6,000 output tokens. All `Reviewer.ask_text()` calls now allow10,000 output tokens, including SELECT/re-SELECT and the independent chart-planning producer. This raises the planning maximum too; it adds no calls. Multimodal `ask()` requests, including image verification, remain6,000. The120s/2MB bounds, complete-response rejection, provider order, document lease and source/image/publication gates remain intact. A still-truncated response must fail closed and return to the normal durable retry policy. Never reset attempts, prioritize a target, accept partial JSON or force a publication to demonstrate recovery.

Cloud regression73f93735/run39077076334/job117526378112 reproduced2 failures with2833 passes before the allowance change. Synthetic protocol fixtures verify request/terminal handling, not actual provider tokenization or completion; final exact-head CI and observed normal production decisions are separate evidence.


## research-raster-title-attaches-body-paragraph

**A native raster table is complete but its PNG includes a large preceding paragraph.**

- **Observed 2026-10-17:** normal Goldman attempt6 on d3e7c493 published one source-supported article. Its final native f4 catalogue classified five lines/709 characters of preceding article prose as an external title. Independent visual review blocked the PNG composition even though table values, credits, canonical/outbox consistency and HTTP hashes passed.
- **Discriminating checks:** inspect final canonical figure mapping and exact PNG, rather than initial selection IDs. Compare the raw raster object bounds with `_attach()` title bounds. Pure raster already bypasses `_grow_text()`, but title attachment can still union nearby prose into its crop.
- **Repair:** suppress only pure-raster external title blocks exceeding three physical lines or160 whitespace-normalized characters. Keep the complete raster image, compact external titles/subtitles/units, source/notes and margins. Vector/mixed behavior is unchanged. A legitimate unusually long external title may no longer extend the crop; source/image verification remains required before publication.
- **Regression:** public PDF detection fixtures cover four short prose lines, five paragraph lines and one overlong extracted line, plus compact two/three-line external titles and units for raster/vector/mixed figures. Regression-only72753f7e, GitHub39079499672/job117533421676:3failed2842passed; failures are the three false-title cases. No local suites. Final green, source preview and deployed image evidence belong to PR1142.
- **Recovery:** render the exact original PDF through the deployed source, visually verify all table rows/title/credits, then use an exact guarded same-ID publication correction preserving canonical/outbox identity and clocks. Never requeue the source or accept a mechanical browser pass as visual approval.


## runner-perf-probe-launchd-and-host-schema

The isolated Mac performance collector can fail at two independent boundaries.
A launchd job running as `_radonprobe` cannot create its fixed stdout/stderr
file in root-owned `/var/log`. Its status is `spawn failed`, exit `78: EX_CONFIG`,
with `Unable to open stdout path ... Permission denied`; Python never ran.
After startup is repaired, the canonical schema-1 producer replaces its initial
`host` hostname with a metrics object when that section succeeds. A consumer
that requires only a hostname string rejects that valid snapshot.

Discriminating checks: inspect the matching launchd state and unified-log
message before changing SSH grants. Resolve the actual target through its
pinned host key: the performance target is the app host, so a file missing on
the Gateway broker is not evidence that the forced command is broken. Validate
the canonical `cloud/scripts/perf_probe.py` output, including its successful
host metrics and its hostname fallback on section failure.

Provision the fixed log as a regular, single-link file owned by the helper's
dedicated uid and read group, mode `0600`, beneath the protected system log
directory. Refuse symlinks, FIFOs, directories, wrong owners, extra links and
unsafe modes without changing their targets. Preserve valid existing log bytes.
The consumer accepts a nonempty host metrics object or hostname fallback;
SSH, byte, freshness, finite-number and ownership restrictions stay in force.

Regressions live in `scripts/tests/test_runner_perf_probe_helper.py`: canonical
producer output and real root-to-unprivileged log access in an isolated Linux
filesystem root, including adversarial log objects. The isolated root preserves
the installer's refusal of sticky writable ancestors.

For a partial operator handover, preserve the existing key pair, grant proof
and acknowledgement. Continue that exact grant only after a fresh collection
and permission proof. A startup attempt does not justify retiring the old key.
Rollback preserves the separate account and protected key boundary; revert the
source change or leave collection unavailable while investigating.

## newsfeed-share-panel-horizontal-overflow

- **Signal:** opening Share in a mobile feed item or lightbox clips the preview,
  progress bar, caption or export controls past the article's right edge.
- **Discriminating check:** compare `getBoundingClientRect()` for the share
  region, its article/action row and the layout viewport, then compare
  `scrollWidth` with `clientWidth`. A visually clipped page can still have a
  viewport-sized document because an ancestor hides horizontal overflow.
- **Mechanism:** the shared action row gives the share root `flex: 0 0 auto`.
  An open panel's intrinsic width became the root's non-shrinking flex basis.
- **Repair:** cap the root at 100% and make an open root use the full row;
  allow the panel's text and actions grid to shrink. Keep controls visible
  instead of hiding overflow. See `NewsfeedShare.module.css` and
  `docs/mobile-newsfeed-layout.md`.
- **Regression:** `web/e2e/newsfeed-sharing.spec.ts`, eight containment cases:
  feed/lightbox at 320/393/640/1440px, pending/ready, long caption and PNG
  download. The 393px pre-fix failure measured right=612px, allowed<=318px.

## grok-page-responder-identical-fallback

**Symptom:** `radon grok: last-known-good fallback` names the same model and
CLI on both sides, and repeats work after the first Grok session completed.
Observed 2026-10-21 18:18:13Z for page `72cdada6f65595cfd32c1885c614ed75`.

- **Evidence:** the first CLI session ended `completed` at 18:18:12Z and its
  last assistant message contained `RESULT: code_fix`; it had already made
  commit `5a5bf2b9`. The parent launched a second session at 18:18:13Z.
  `/home/radon/.local/bin/grok` and the LKG binary both resolved to the
  same installed CLI 1.0.62 payload. The second run finished at 18:22:35Z.
- **Mechanism:** `should_retry_lkg` searched the entire stdout/stderr blob
  for the independent substrings `model` and `unavailab`, even after a
  successful `RESULT:`. Its fallback guard compared path strings, so a
  symlink to the LKG executable counted as a different runtime. First-run
  stdout/stderr were overwritten on retry; the original trigger cannot be
  reconstructed from the parent journal alone. Regressions reproduce both
  false-positive classification and duplicate alias execution.
- **Discriminating checks:** compare the CLI session's final assistant result
  with the parent journal; resolve the live path and LKG path and compare
  file identity. Equal version labels alone do not prove equal executables.
  A nonzero exit, timeout, missing result or a different installed executable
  remains a real failure/fallback candidate. Do not reauthenticate or restart
  the Gateway based on this notification.
- **Remediation:** validate only the assistant result in zero-exit plain/JSON
  output. Compare resolved executable identity, model and reasoning effort
  before retry. Record `grok_runtime_attempt` with bounded, redacted diagnostics
  before overwriting the first outcome; do not log raw agent stdout.
- **Verification:** `scripts/tests/test_grok_fallback_identity.py` covers
  successful diagnosis text, JSON metadata, unrelated stderr, malformed
  results, symlink/hard-link/PATH identity, timeout and nonzero-exit cycles.
  Existing responder tests retain genuine different-model fallback coverage.
- **Rollout:** the legacy responder executes its own clone. Preserve any
  incident branches and untracked files; deployment of the app alone does
  not prove that clone advanced. Verify the next poll's source and outcome.
  The production clone also had untracked root/web dependency directories:
  a missing newline had commented out `node_modules/` in `.gitignore`.
  Restore that ignore rule so generated dependencies cannot hold clone sync
  in `dirty` forever. Preserve actual untracked work and incident branches.
  Rollback reverts this code change; no runtime pin or credential changes.


## MarketDesk articles blocked behind PDF preview access

Signal: MarketDesk has new article summaries/images while the feed's PDF research timestamps stop; `marketdesk_articles` has pending `preview_quota` rows. Check the canonical ledger, provider article metadata and `/api/user/limits` separately from the Commentary scraper. A green process exit is not evidence of new publication.

The article path must not request a PDF. It persists every discovered reference and replays pending rows outside the latest-25 listing, then uses summary facts and source images under the existing selection/copy/Humanizer gates. Original bullets stay input-only. Article evidence is labeled with its source URL, not fabricated PDF pages. The separate `radon-marketdesk-pdf.timer` archives one authorized PDF per persisted admission interval; denied PDF access backs off independently. Verify both live stored provenance and the rendered feed before closing. Regression files: `test_marketdesk_job.py`, `test_marketdesk_pdf_job.py`, `test_marketdesk_copy.py`, and `newsfeed-research-media.spec.ts`.

## marketdesk-pdf-allowance-oneshot

**`radon-marketdesk-pdf.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) during a persisted provider allowance backoff.**

- **Observed:** page `ba78cd1c2481fb685978eec0c3f37e11` at 2026-10-27T18:35:00Z. The same oneshot was still `failed` at 2026-10-28 02:17:17Z, `ExecMainStatus=1`, about four seconds, `NRestarts=0`. `marketdesk-pdf` `last_error` was `PDF archive deferred: preview_quota`. `marketdesk-research` and `marketdesk-dropbox` stayed `ok`. Edge `/status` was `up`. The health write succeeded, so this was not a Turso platform outage and not IB. The same loop paged `cf427722febf0786a82ff8443a606f10` at 2026-10-27T19:45:00Z. PR 1319 carried that later page and failed the docs owner contract because `docs/marketdesk-research.md` was unchanged.
- **Mechanism:** `preview_quota` and `download_quota` persist a 6-hour backoff, then 12 and 24 hours. Later timer fires find no admitted work, `blocked()` returns that code, and `run_cycle` raises `DownloadDeferred`. `service_cycle` records the error row, then `main` returned 1. The timer is `*:02/5:17`, so each fire is a new `InactiveEnterTimestamp`. The unit watchdog treats that as a fresh P1. The error row is the designed visibility signal. The P2 error bucket fires through hysteresis, then stays quiet while `next_attempt_at` is in the future.
- **Discriminating check:** the stderr and health message are exactly `PDF archive deferred: preview_quota` or `PDF archive deferred: download_quota`, article rows stay `ok`, and the oneshot is `Result=exit-code` rather than `signal` or exit 143. `not_pdf`, `http_404`, and a fresh blob `unauthenticated` still exit 1. A persisted `unauthenticated` backoff is `marketdesk-pdf-auth-transport-oneshot`. A Turso `SELECT 1` failure in the same minute is a platform outage: stand down, do not restart-flap. Do not invent a download URL or bypass the provider refusal.
- **Remediation (code):** those two allowance deferrals still print the public code and keep the error row, and the oneshot exits 0. A persisted provider `http_5xx` is `marketdesk-pdf-provider-5xx-oneshot`, not this case. Other deferrals and non-transport exceptions still exit 1. A Turso wire blip is `marketdesk-pdf-transaction-transport`, not this case. Do not `reset-failed` as the fix. The provider quota itself remains until the provider allows the existing blob route.
- **Regression:** `scripts/tests/test_marketdesk_pdf_job.py::test_persisted_allowance_backoff_keeps_error_and_exits_zero`, `test_preview_quota_download_exits_zero_after_durable_retry`, `test_non_allowance_deferral_still_fails_the_oneshot`, `test_unexpected_cycle_error_still_fails_the_oneshot`.
- **Code:** `scripts/research/marketdesk_pdf_job.py` (`ALLOWANCE_DEFERRALS`, `main`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-pdf-provider-5xx-oneshot

**`radon-marketdesk-pdf.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) during a persisted provider HTTP 5xx backoff.**

- **Observed:** page `8d1840d3769f04c5fa2714d180f5e411` at 2026-11-01T08:20:01.859181Z. The oneshot was activating at 2026-11-01T08:17:17Z and `failed` by 08:18:17Z, `n_restarts=0`. `marketdesk-pdf` entered `error` at 2026-11-01T08:17:21.622729Z with `PDF archive deferred: http_500` and `next_attempt_at` 2026-11-01T08:22:21.543487Z. The same hour's queue update was one pending row with `last_error=http_500` and `attempts=1`. Later `*:02/5:17` fires stayed `failed` until the 08:47:21Z cycle wrote `ok` and a downloaded row. `marketdesk-research` and `marketdesk-dropbox` had no state transition in that window. At triage on 2026-11-03, edge `/status` was `up`, `:8321/health/lite` was authenticated with `database=up`, and `/sign-in` was HTTP 200. A Turso `SELECT 1` succeeded. Journal text was not readable from this account. `radon-deploy.service` was inactive and no transition journal was present. This was not IB. The same loop paged `bb7440f1724f9260f7227250da61eea7` at 2026-10-31T05:45:00Z and `c1bfa3305540d347eba86d8e25d777ff` at 2026-10-30T05:40:00Z. Those local commits stayed off main, so production still exited 1. The 08:47Z timer already recovered this page.
- **Mechanism:** a provider HTTP 500 on the existing blob route becomes `MarketDeskError` `http_500`. `run_cycle` stores a 900-second retry and raises `DownloadDeferred`. While `claim_next` admits nothing, `blocked()` returns the persisted throttle code and raises the same deferral. `service_cycle` keeps the `marketdesk-pdf` error row. `main` returned 0 only for `preview_quota` and `download_quota`, so `http_500` exited 1. `Type=oneshot` has no `Restart=`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. The error row is the visibility signal. The state trigger does not emit a new event while the row stays `error`.
- **Discriminating check:** the health message is `PDF archive deferred: http_500` or another `http_5xx` code, not `preview_quota`, `download_quota`, or `research transaction transport failed:`. Article and dropbox rows are not this unit. `Result=exit-code`, not `signal` or exit 143. `not_pdf`, `http_404`, a fresh blob `unauthenticated`, and a statement error still exit 1. A persisted `unauthenticated` backoff is `marketdesk-pdf-auth-transport-oneshot`. A Turso `SELECT 1` failure in the same minute is a platform outage: stand down, do not restart-flap. Do not invent a download URL or bypass the provider refusal.
- **Remediation (code):** a persisted `http_5xx` deferral still prints the public code and keeps the error row, and the oneshot exits 0. The 900-second retry stays. Do not `reset-failed` as the fix. The provider response itself remains until the existing blob route succeeds.
- **Regression:** `scripts/tests/test_marketdesk_pdf_job.py::test_persisted_provider_5xx_backoff_keeps_error_and_exits_zero`, `test_http_500_download_exits_zero_after_durable_retry`, `test_non_allowance_deferral_still_fails_the_oneshot`.
- **Code:** `scripts/research/marketdesk_pdf_job.py` (`PROVIDER_5XX`, `_quiet_oneshot`, `main`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-pdf-transaction-transport

**`radon-marketdesk-pdf.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when one Turso transaction times out.**

- **Observed:** page `a0c98ced717a45377c20e872ed7c2315` at 2026-10-29T05:35:00Z. The oneshot started 2026-10-29T05:32:17Z and exited 2026-10-29T05:32:26Z, `ExecMainStatus=1`, `NRestarts=0`. `marketdesk-pdf` `last_error` was `research transaction transport failed: TimeoutError`, with `next_attempt_at` about five minutes later. The 05:22 cycle had already set `finished_at`. `marketdesk-dropbox` stayed `ok`. `marketdesk-research` recorded `TimeoutError: The read operation timed out` on its 05:34 cycle. Edge `/status` was `up` and `/health/lite` stayed authenticated. The 05:37 PDF timer exited 0 and wrote `marketdesk-pdf` `state=ok` with `last_error` cleared. This was not IB. The API `database=down` probe uses a 0.35s deadline and flapped in the same window; that probe is not this exit.
- **Mechanism:** `seed_missing`, selection refresh, attachment, and download acknowledgement use `api.db_http.hrana_transaction` or `hrana_execute` with `HRANA_TIMEOUT_S=4`. A `TimeoutError` becomes `DbHttpError("research transaction transport failed: TimeoutError")` chained from the timeout. `service_cycle` writes the error row and re-raises. `main` treated every non-allowance exception as exit 1. `Type=oneshot` has no `Restart=`, so each `*:02/5:17` fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. The error row is the visibility signal. The next successful cycle clears it.
- **Discriminating check:** the health message is `research transaction transport failed: TimeoutError` (or the same wrapper with another transport type), not `PDF archive deferred: preview_quota` or `PDF archive deferred: download_quota`. Article and dropbox rows are not this unit. `Result=exit-code`, not `signal` or exit 143. A statement error such as `no such table`, or a `DbHttpError` whose text mentions a timeout but has no chained transport cause, still exits 1. `/health/lite` `database=down` alone is the 0.35s dependency deadline. A Python Turso `SELECT 1` failure in the same minute is a platform outage: stand down, do not restart-flap. This host could not read `/etc/radon/env` or the API process environment; the 05:37 cycle completing through the same worker is the substitute canary.
- **Remediation (code):** a chained Turso wire error (`TimeoutError`, reset, broken pipe, SSL EOF, `URLError`, `RemoteDisconnected`, HTTP 502/503/504) still keeps the error row and the oneshot exits 0. Stderr prints `cycle transport non-fatal` and the cause type only. The next timer retries. Do not retry the ambiguous transaction inside the failed process. Do not `reset-failed` as the fix. The 05:37 timer already recovered this page.
- **Regression:** `scripts/tests/test_marketdesk_pdf_job.py::test_db_transport_blip_keeps_error_and_exits_zero`, `test_transport_message_without_cause_still_fails_the_oneshot`, `test_statement_db_error_still_fails_the_oneshot`, `test_runtime_error_chained_from_timeout_still_fails_the_oneshot`.
- **Code:** `scripts/research/marketdesk_pdf_job.py` (`_is_db_transport`, `main`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-pdf-auth-transport-oneshot

**`radon-marketdesk-pdf.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when a sign-in read timeout, or a stored `unauthenticated` throttle, is treated as a fresh account refusal.**

- **Observed:** page `0acbd1cf4dd36faa294be8c0baed0693` at 2026-12-28T00:15:00.318181Z. The oneshot started 2026-12-28T00:12:17Z and went inactive at 2026-12-28T00:12:40Z, `ExecMainStatus=1`, about 23 seconds, `NRestarts=0`. `marketdesk-pdf` `last_error` was `PDF archive deferred: unauthenticated`, with `next_attempt_at` 2026-12-28T00:17:39.768594Z. The 00:17:17Z fire exited 1 at 00:17:20Z (about 3 seconds) and wrote the same message, `next_attempt_at` 2026-12-28T00:22:20.637246Z. The 00:22:17Z fire exited 1 at 00:22:22Z (about 5 seconds), `next_attempt_at` 2026-12-28T00:27:21.735317Z. `marketdesk-research` was `ok` at 2026-12-28T00:14:51Z and again at 2026-12-28T00:24:43Z, so the shared sign-in succeeded in the same window. `marketdesk-dropbox` was `ok` for those article cycles. `nextjs-db-read` was `ok`. Edge `/status` was `up` except for `radon-api:broker`. `:8321/health/lite` was `database=up`. `/sign-in` was HTTP 200. Anonymous `/api/service-health` was 401, which is the auth perimeter. IB gateway was inactive and `not_applicable`. `radon-deploy.service` was inactive. The deploy row was `ok` at 2026-12-27T19:27:02.789085Z, marker `41b462e960009403a89023b54d895b0c4a3098b5`. Journal text was not readable from this account. This was not a Turso platform outage and not IB.
- **Mechanism:** `Type=oneshot` has no `Restart=`. `_code` maps every `MarketDeskAuthError` to `unauthenticated`, including `login_transport` and `Firebase transport unavailable or timed out`. That code is an account suspension (interval doubles, batch resets to 1, item wait 3600 seconds) and is not a quiet oneshot, so `main` returns 1. The timer is `*:02/5:17`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. While the throttle holds, `claim` admits nothing and `blocked()` returns the stored code without signing in. Those later fires are a few seconds, not `TimeoutStartSec=240`. The error row is the visibility signal. A 23-second first span matches one `TIMEOUT=20` sign-in attempt plus the queue reads. The article job calls the same `open_session` and stayed `ok`, so the refresh token was not missing.
- **Discriminating check:** the health message is `PDF archive deferred: unauthenticated`, `marketdesk-research` is `ok` in the same window, and a follow-up fire is a few seconds rather than another 20-second sign-in. A missing secret fails the article oneshot too: stand down, do not restart-flap, and do not print the token. `preview_quota` and `download_quota` are `marketdesk-pdf-allowance-oneshot`. `http_5xx` is `marketdesk-pdf-provider-5xx-oneshot`. `research transaction transport failed:` is `marketdesk-pdf-transaction-transport`. A fresh blob `unauthenticated` still exits 1. `not_pdf`, `http_404`, and a statement error still exit 1. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down. Do not `reset-failed` as the fix. Do not invent a download URL.
- **Remediation (code):** a sign-in read timeout is `http_transport`. The error row stays, the oneshot exits 0, the rest of the batch is released, and the account pace is not doubled. A rejection in the same sign-in message stays `unauthenticated` and still exits 1. A persisted `unauthenticated` backoff keeps the error row and exits 0, so later empty claims do not page. A fresh blob `unauthenticated` still exits 1. Do not `reset-failed`. After deploy, the next timer is enough.
- **Regression:** `scripts/tests/test_marketdesk_pdf_job.py::test_persisted_unauthenticated_backoff_keeps_error_and_exits_zero`, `test_sign_in_transport_is_not_an_account_suspension`, `test_auth_rejection_still_fails_the_oneshot`, `test_blob_unauthenticated_still_fails_the_oneshot`.
- **Code:** `scripts/research/marketdesk_pdf_job.py` (`_is_auth_transport`, `_quiet_oneshot`, `run_cycle`). The owner doc is `docs/marketdesk-research.md`.

---

## uw-research-rate-limit-oneshot

**`radon-uw-research.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when every section of a finished cycle is `rate_limited`.**

- **Observed:** page `0c27f461b3c55272cbe1825fa1c97a7a` at 2026-10-28T15:10:00Z. The hourly timer is `OnCalendar=*-*-* *:07:00` plus up to 120s delay. The 15:07:41Z AAPL archive is `status=unavailable`, `request_count=5`, and every default section is `stale` / `rate_limited`. The 14:07 archive was `partial` (company and seasonality still `ok`). 16:07 through 20:07 repeated the same unavailable rate-limit archive. 21:08 recovered `ok`. The live unit later showed `Result=success` from the 23:08 fire. Journald was not readable from this user (`sudo` is blocked by no-new-privileges). Edge `/api/service-health` and `:8321/health/lite` returned anonymous 401, which is the auth perimeter. `requires_ib` is false. This is not a Turso platform outage: the local snapshot was written.
- **Mechanism:** `Type=oneshot` has no `Restart=`. `main` returns 0 for `ok` and `partial`, and 1 for `unavailable`. `_status` is `unavailable` only when zero sections are `ok` or `empty`. Short-TTL sections refresh every hour. Company and seasonality last 86400s, so they expire together about a day after the last good collect. On that hour a provider 429 on every call marks each section `stale` with `error_code=rate_limited`, keeps the prior payload and `observed_at`, and persists the snapshot. The process then exits 1. Each later fire has a new `InactiveEnterTimestamp`, so the unit watchdog treats it as a fresh P1 until a cycle exits 0. The non-ok health row is the designed P2 signal.
- **Discriminating check:** the archive for that fire has `status=unavailable` and every section `error_code=rate_limited`. A `partial` archive (at least one `ok` or `empty` section) already exits 0. `configuration_or_schema_invalid`, `entitlement_denied`, `authentication_required`, `request_budget_exhausted`, and `upstream_unavailable` still exit 1, including when mixed with `rate_limited`. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A Python Turso `SELECT 1` failure in the same minute is a platform outage: stand down, do not restart-flap. Do not print or copy provider error bodies.
- **Remediation (code):** a finished scheduled cycle whose every section failed only as `rate_limited` still prints the unavailable snapshot, still records the non-ok health row, and exits 0. A `--ticker` refresh, including `POST /uw/research/refresh`, still exits 1 on that cycle. Other section failures and exceptions still exit 1. Do not `reset-failed` as the fix. The provider quota itself remains until the next successful collect.
- **Regression:** `scripts/tests/test_uw_advanced_research.py::test_scheduled_rate_limit_keeps_observations_and_exits_zero`, `test_ticker_refresh_stays_failed_when_every_section_is_rate_limited`, `test_scheduled_schema_failure_with_retained_rows_still_exits_one`, `test_scheduled_mixed_rate_limit_and_schema_failure_still_exits_one`.
- **Code:** `scripts/uw_research.py` (`_rate_limit_only`, `_scheduled_cycle_ok`, `main`). The owner doc is `docs/uw-advanced-research.md`.

## uw-research-incomplete-dataset

**`uw-research` stays `error` for two hourly runs (`runs=2`, `error_age_h=1`) when a finished cycle is not a complete dataset.**

- **Observed:** service `uw-research`, kind `uw_incomplete`, state `error`, counts `runs=2` and `error_age_h=1`. The health message is the fixed incomplete sentence. No provider body is stored on the row.
- **Mechanism:** the hourly timer refreshes short-TTL sections every fire. Volatility context returns the document itself. The adapter required a `data` key, so that 200 became `configuration_or_schema_invalid` and the section stayed stale. The default universe is two funds. A company profile 404 became `upstream_unavailable` with no retained rows, so the section never reached `ok` or `empty`. Either condition makes `_health_complete` false, and `_record_health` writes `error`. Two fires cross the issue threshold. Rate-limit-only cycles still write the non-ok row. A 403 stays incomplete.
- **Discriminating check:** the snapshot section for volatility is `ok` with the document fields and no `error_code`. A company section with `error_code=not_found` and null data does not by itself write writer `error`. `entitlement_denied`, `configuration_or_schema_invalid`, `rate_limited`, and unavailable legs still do. Do not copy provider bodies into the issue.
- **Remediation (code):** accept a non-empty 200 that is not an error envelope. Map 404 to `not_found`. Writer health treats a company `not_found` with no retained rows as absence. Other failures stay `error`.
- **Regression:** `scripts/tests/test_uw_advanced_research.py::test_scheduled_volatility_document_is_a_complete_dataset`, `test_scheduled_missing_company_profile_does_not_fail_the_writer`, `test_scheduled_lost_company_profile_stays_incomplete`, `test_scheduled_pulse_not_found_stays_incomplete`, `test_scheduled_profile_denial_stays_incomplete`, `test_malformed_200_is_not_empty_success`.
- **Code:** `scripts/uw_research.py` (`_require_observation`, `_health_complete`). The owner doc is `docs/uw-advanced-research.md`.

---

## marketdesk-summary-deadline-oneshot

**`radon-marketdesk.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when the only article failure is `no_summary`.**

- **Observed:** page `d1d7c1bdcd60158b96f79b87ea3d82f1` at 2026-10-29T09:00:00Z. The oneshot started 2026-10-29T08:59:41Z and went inactive at 2026-10-29T08:59:47Z, `ExecMainStatus=1`, `NRestarts=0`. `marketdesk-research` `last_error` was `1 of 1 articles failed; last error: no_summary`. `marketdesk-dropbox` stayed `ok`. `marketdesk-pdf` was `ok` on its 09:02Z fire. Edge `/status` was `up` and `/sign-in` was HTTP 200. The health read succeeded, so this was not a Turso platform outage. IB gateway was down and is unused by this job. No deploy was in progress: the green marker was `e3b7788145d5c9e19fe71d5d926b5638b1a7f4a9` at 02:11Z. Journal text was not readable from this account. The pending row's provider time was 2026-10-29T02:55:14Z, first seen 02:59Z, and this was attempt 1, just past the 6 hour wait. A newer sibling was still `summary_pending` with zero attempts. The 09:04Z and 09:09Z fires failed the same way. At 09:09:48Z the health message was `2 of 2 articles failed; last error: no_summary`, with attempts 3 and 2. Both rows were still `pending`.
- **Mechanism:** an item with an empty summary is parked as `summary_pending` and spends no attempt. After `MARKETDESK_SUMMARY_WAIT_HOURS` (default 6) it is `no_summary`, spends an attempt, and `ArticlesFailed` is raised when nothing else published. `service_cycle` writes the error row, then `main` returned 1. The timer is `*:04/5:41`, so each fire is a new `InactiveEnterTimestamp`. The unit watchdog treats that as a fresh P1. The error row is the designed visibility signal. The P2 error bucket fires through hysteresis. Five attempts retire the row to `failed`.
- **Discriminating check:** the health message ends in `last error: no_summary`, the oneshot span is a few seconds rather than `TimeoutStartSec`, and `marketdesk-dropbox` is `ok`. A younger item still on `summary_pending` is the same provider delay and is not an error. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A copy failure, transport error, listing gap, parked outage, or a mix of those with `no_summary` still exits 1. A Turso read failure in the same minute is a platform outage: stand down, do not restart-flap.
- **Remediation (code):** a cycle whose only article failures are `no_summary` still logs the message and keeps the error row, and the oneshot exits 0. Other failures still exit 1. Do not `reset-failed` as the fix. The provider summary itself is unchanged. Since 2026-11-11 the deadline retires the ledger row to `failed` in that one cycle (all attempts spent), so the writer is red for one cycle, not five. Since 2026-11-21 that cycle writes a `warn` row instead of the error row, so it no longer reaches the P2 digest.
- **Regression:** `scripts/tests/test_marketdesk_job.py::test_summary_deadline_keeps_error_and_exits_zero`, `test_repeated_summary_deadline_exits_zero_until_retired`, `test_copy_failure_still_fails_the_oneshot`, `test_summary_deadline_does_not_hide_another_article_failure`, `test_listing_gap_still_fails_the_oneshot_beside_a_summary_deadline`.
- **Code:** `scripts/research/marketdesk_job.py` (`SUMMARY_DEADLINE`, `_summary_deadline_only`, `main`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-research-read-timeout-oneshot

**`radon-marketdesk.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when a Turso read timeout hits the PDF eligibility scan before publication.**

- **Observed:** page `07cacba3b3fc743db3c8af19e6243ab3` at 2026-10-30T13:25:00Z. The oneshot started 2026-10-30T13:24:41Z and went inactive at 2026-10-30T13:24:57Z, `ExecMainStatus=1`, about 16 seconds, `NRestarts=0`. `marketdesk-research` `last_error` was `TimeoutError: The read operation timed out`, `finished_at` stayed 2026-10-30T12:43:22Z, and `next_attempt_at` was about five minutes later. `marketdesk-dropbox` was `ok` for that same cycle. The 13:29:41Z fire exited 1 again at 13:30:44Z (about 63 seconds) with the same message and the same `finished_at`. Host-metrics showed the unit activating then failed on every fire from 12:48Z. `marketdesk-pdf` was a separate `PDF archive deferred: http_500` error. Other Turso writers in the same minute stayed `ok`. Edge `/status` was `up` and `/sign-in` was HTTP 200. `/health/lite` returned the auth perimeter. IB gateway had been inactive for weeks and this job does not use it. No deploy was in the window: the green marker was `3cb47c7c5abe01c33be6f1f2cbd78b3178c3f964` at 2026-10-29 20:18Z. Journal text and the container stdout were not readable from this account.
- **Mechanism:** `unseen` treats pending rows as still in the listing. Every cycle called `enqueue_pdf` for those rows before the article loop. `enqueue` runs `ELIGIBLE_IDS`, a posts and provenance join that a pending row cannot match, through `hrana_execute` (`HRANA_TIMEOUT_S=4`). A fresh-socket `TimeoutError` becomes `DbHttpError("TimeoutError: The read operation timed out")`. That is not the transaction wrapper `research transaction transport failed:`. `_scrape` let it escape, `service_cycle` wrote the error row, and `main` returned 1. `Type=oneshot` has no `Restart=`. The timer is `*:04/5:41`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. Nothing published, so the rows stayed pending and the next fire scanned them again. The error-bucket page stays quiet while `next_attempt_at` is in the future.
- **Discriminating check:** the health message is exactly `TimeoutError: The read operation timed out`, `marketdesk-dropbox` is `ok` in the same cycle, and other Turso writers are `ok`. `marketdesk-pdf` `http_500` or `PDF archive deferred: preview_quota` / `download_quota` is the archive unit, not this one. A message of `research transaction transport failed:` is `marketdesk-pdf-transaction-transport` when it is on the PDF unit. A cycle whose only article failure is `no_summary` is `marketdesk-summary-deadline-oneshot` and already exits 0. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A Turso `SELECT 1` failure in the same minute, or this same timeout on the article ledger after the queue scan is gone, is still a oneshot failure: do not exit 0 while heartbeating `ok`. A platform-wide Turso outage is stand down. Do not `reset-failed` as the fix. A stored re-raise that drops the wire cause is `marketdesk-stored-transport-cause`: keep the error row and exit 0. A cause-less statement error still exits 1.
- **Remediation (code):** discovery only persists references. The archive queue runs after `record_published` (new post or crash heal). A queue-write failure is logged and the article stays published. The PDF timer's `seed_missing` retries. `CycleTerminated` during that call still ends the cycle. A read timeout on the article's own statements still exits 1. Do not retry `claim` or `record_failure`. Do not change the shared Hrana fresh-socket rule.
- **Regression:** `scripts/tests/test_marketdesk_job.py::test_pdf_enqueue_read_timeout_still_publishes`, `test_unpublished_article_does_not_enqueue_pdf`, `test_pdf_enqueue_stop_still_ends_the_cycle_after_publish`, `test_article_ledger_read_timeout_still_fails_the_cycle`, `test_crash_heal_enqueues_pdf_only_after_publish`.
- **Code:** `scripts/research/marketdesk_job.py` (`_enqueue_published_pdf`, `_process`, `_scrape`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-model-provider-exhaustion

**MarketDesk reports provider spending limits or malformed model JSON while other ladder rungs remain available.**

- **Observed 2026-10-30:** `radon-marketdesk.service` logged Anthropic unparseable replies and Grok HTTP 402 spending-limit refusals. Separately, some cycles failed on `RemoteDisconnected` database transport errors; missing source summaries and factual-verification rejections also remained distinct outcomes.
- **Discriminating checks:** run `api.db_http.hrana_execute('SELECT 1', timeout=2)` and inspect `/health/lite` inside the managed API container as UID 1000. Inspect `clients.model_ladder.MODEL_LADDER_ORDER` and run a harmless JSON canary with the default ladder. A single provider refusal does not prove full-ladder exhaustion; database transport failures do not establish a model failure. Never print grants or the container environment.
- **Model policy:** text JSON starts with Antigravity, then Anthropic, Grok, Cursor, Codex, NVIDIA and Cerebras. Quota refusals and malformed JSON advance through available rungs. Antigravity is text-only in this integration; MarketDesk image copy retains its images and skips Antigravity and the existing slow Grok image path. Preserve subscription-only credentials, independent factual verification and the final Humanizer certificate.
- **Regression:** `test_model_ladder.py` covers Antigravity preference, quota/unavailable fallback and Grok HTTP 402 followed by successful Codex, NVIDIA or Cerebras responses. `test_marketdesk_copy.py` verifies image requests retain images and only use capable providers.
- **Worker isolation:** application and pipeline workers receive only the private inference socket, with no provider grant directories or model secrets. The standalone gateway owns canonical grants and renewal. Antigravity inference uses a disposable private HOME/XDG/TMP and a copy of only the regular bounded token file; canonical grants remain unchanged by inference. Inspect the separate gateway and credential-broker health before changing any worker; see `docs/model-gateway.md`.
- **Recovery:** verify the deployed order, successful default JSON response and actual MarketDesk publication with canonical source provenance. A healthy canary alone does not clear missing-source, database or rejected-content failures. Do not reset held articles, provider throttles or the separate PDF queue.


## gemini-decisions-client-closed

**MarketDesk Gemini Decision 2 records `skipped error` / `api_error` with `gemini_input_tokens` 0 after `GEMINI_API_KEY` is present.**

- **Observed:** 2026-12-16, after PR #1795 (`d4037f08`) and after the gateway key was added. Cycle JSON showed `gemini_calls` 3, `gemini_input_tokens` 0, and `research_outcomes` recorded `skipped error` / `api_error`. Before the key, the same path recorded `missing_key` / `missing_credentials`.
- **Mechanism:** `create` called `_client(key).decisions.create(...)`. `google.genai` `Client.decisions` returns a resource that holds the API client, not the Client wrapper. The wrapper is a temporary, so `Client.__del__` runs at attribute lookup and closes the HTTP session. httpx then raises `RuntimeError: Cannot send a request, as the client has been closed.` No request leaves the host. `_wrap` maps that to `GatewayError` `api_error` 502. The caller retries that status up to 3 times.
- **Discriminating check:** the call fails in under a second, the cause is that `RuntimeError`, and nothing is posted to the decisions URL. Holding the Client in a variable and calling `client.decisions.create` sends the request. `missing_credentials` 503 is the absent-key path. Do not print `GEMINI_API_KEY`.
- **Remediation:** keep the Client referenced until `decisions.create` returns. Do not collapse that call back to a temporary. Timeouts, SDK retries, the cache, and the daily cap stay as they are.
- **Recovery:** the deploy restarts the gateway. Documents already cached as failures stay skipped until `FAIL_TTL_S` (3600s). Do not clear that cache as the fix.
- **Regression:** `scripts/tests/test_model_gateway_specialized.py::test_decisions_keeps_the_client_open_until_the_request_is_sent`.
- **Code:** `scripts/model_gateway/_decisions_backend.py` (`create`). The owner doc is `docs/model-gateway.md`.

## model-gateway-preparation-mainpid

**The gateway answers its health probe, then systemd stops it during the first gateway release.**

- **Observed 2026-10-31:** main `705c4ca224d9aad95ba20294f6d4b019f88dbff0`, deploy run `41167569790`, failed after preparatory Podman cache migration published its short-lived conmon as systemd's MAINPID. A disposable Ubuntu/systemd/Podman reproduction confirmed that removing the child's inherited `NOTIFY_SOCKET` keeps the foreground service active.
- **Discriminating checks:** compare `systemctl show radon-model-gateway.service -p MainPID,Result,SubState` with the foreground gateway and migration conmon process identities. A successful socket health reply followed by a missing main process differs from failed provider authentication. Never print provider grants or environments.
- **Remediation:** cache migration and Linux/Darwin CLI exports discard `NOTIFY_SOCKET` only in their child environments. The foreground runtime retains its filtered notification proxy and normal systemd supervision.
- **First-cutover recovery:** validate the root-owned receipt against pinned main and exact previous Git blobs. Read application HEAD as UID 1000; retain the independent privileged floor unchanged. Seal only the exact root-owned sticky `root:1000` `/etc/radon` directory through its pinned FD while restoring allowlisted files, then restore its mode. Preserve canonical legacy units omitted from the previous manifest only after owner, mode and previous-Git verification. Reload systemd before the old helper's recovery. Retain pending receipts through failure; archive only after serving-release and complete baseline proof on the next capture.
- **Operator recovery evidence:** the failed attempt was restored to `885f068aec9c1304892781f06e162c7178440c00`; `verify-restored` and recovery-only journal cleanup passed. The old receipt with an incorrect keeper-absence entry was preserved in a unique root-owned target-named archive after that verification. The broker, throttle clocks and control-plane floor were untouched.
- **Regression:** `cloud/tests/test_model_prepare_notifications.py` exercises actual Unix datagram notification isolation and parent-environment preservation. `cloud/tests/test_model_gateway_rollback.py` covers UID-specific Git, pinned-target/committed/floor guards, sticky-directory success and failure paths, legacy manifest omissions and receipt lifecycle. A healthy old release is recovery evidence, not deployment of the new gateway.

## model-gateway-preparation-disk-exhaustion

**Gateway preparation exits 78 before the server starts, and rollback cannot rewrite the previous checkout.**

- **Observed:** main deployment `dbc6145f3e841fdb969c90beea6f044aeeaa331e`, CI run `41171095402`, failed on 2026-10-31 at 05:12 UTC. The 05:11 preparation attempts failed writing cache references; UID1000 had zero available bytes although root still had reserved blocks. The failed Git reset left two recovery scripts empty. This attempt never started the gateway server and is distinct from the preceding notification incident.
- **Discriminating checks:** inspect the gateway preparation journal for the safe exception type and errno; read `f_bavail` and `f_favail` on each fixed client, export, model-cache and application filesystem. `df` root-reserved capacity is not writable model capacity. Check the durable transition journal and exact app/container SHAs before retrying. Do not print provider grants or environment files.
- **Remediation:** the fixed root-owned, no-argument `check-model-space` action admits bounded sequential archive/tree peaks per device, pinned model assets, member metadata, inode counts and explicit runtime/recovery reserves. It runs before staging, after the final image pull, immediately before teardown and again before client promotion writes. Refusal must retain exit 78 through the image-build predicate, never become a host-build fallback. Optional prestage alone may defer without creating a worktree or marker when the previous control plane lacks the new fixed sudo grant; mandatory deploy rechecks after trusted sync, and actual capacity refusal still fails. Recovery reuses exact existing immutable Linux and Darwin artifacts after receipt, owner, mode and digest verification; it does not allocate fresh bundles or run deployment admission. A missing or corrupt recovery payload fails closed. Cache-reference write/fsync/replace failures remove their temporary files and retain the verified cache and original errno.
- **Bounded recovery evidence:** obsolete failed public CLI caches were backed up off-host with SHA-256 before fixed-path reclaim. Four unused staging worktrees were separately backed up and removed through Git as UID1000 after lock, cohort and live-reference checks. The exact prior Git blobs restored the two empty recovery scripts; normal recovery-only then restored `885f068aec9c1304892781f06e162c7178440c00`. Both health routes returned HTTP 200, all five app units were active, `verify-restored` exited 0, and the transition journal was absent. Provider clocks, source data, the broker and the independent control-plane floor were unchanged. This is prior-release recovery evidence, not proof the new service deployed.
- **Regression:** `cloud/tests/test_model_disk_admission.py` covers root reserve exclusion, byte/inode exhaustion, shared and separate device peaks, unknown metadata, no-write refusal, prestage refusal and no fallback compile. `cloud/tests/test_model_clients_recovery.py` covers verified allocation-free reuse, corruption refusal, Linux reselection and commit-only Darwin activation. `cloud/tests/test_model_cache_migration.py` covers cache-reference failure cleanup and safe errno reporting.


## marketdesk-publication-idle-hrana

**MarketDesk generates copy but publication loses the database response after an idle model call.**

- **Observed 2026-10-31:** normal cycles at 06:55, 07:00 and 07:04 UTC failed with `research transaction transport failed: RemoteDisconnected`; the 07:04 cycle finished at 07:05:02 UTC. The shared model service passed real inference, embedding, forecast and exact native-model checks.
- **Discriminating check:** in the unchanged managed API container as UID 1000, SELECT 1 succeeded, then an 18-second idle below the API pool's 30-second retirement threshold preceded a failing read-only `BEGIN DEFERRED / SELECT 1 / ROLLBACK` transaction. A fresh SELECT 1 immediately succeeded. The canonical publisher imports `api.db_http.hrana_transaction`; `db.hrana_http` is a separate transport and already has a 5-second retirement threshold. Never import application code as host root.
- **Mechanism:** the publication batch reused a socket closed by the peer during copy generation. It is not a full database outage, model-ladder exhaustion or PDF allowance refusal. A failed response leaves a write outcome uncertain; do not retry the transaction blindly.
- **Remediation:** retire existing API-pool connections before every request not proven to contain only SELECT statements. Keep read pooling and its single safe retry. Send each write or atomic batch once on a fresh connection. This adds a handshake to mutations while retaining the health-poll read optimization.
- **Verification:** regression coverage must reproduce connection-specific stale reuse, successful fresh atomic publication and a lost write acknowledgement with one side effect and no resend. Confirm an actual new publication with post/source identity, saved image bytes and the existing editorial certificate after the gated deployment. Preserve article policy, leases, retry deadlines, PDF pacing, provider grants and the broker.

## credit-vix-persist-transport

**`radon-credit-vix.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when one Turso history write gets HTTP 502.**

- **Observed:** page `28fd447deac29fbff195ecb6ed898218` at 2026-11-02T22:30:00Z. The timer started 2026-11-02T22:26:32Z. IB returned 251 bars for SHY, HYG, and VIX. Rehydrate logged the same 502 as non-fatal. `upsert_credit_vix_rows` then raised `ValueError: Hrana: api error: status=502 Bad Gateway, body={"error":"connect to upstream failed"}`. The oneshot exited 1. `dispersion` had persisted at 22:22:40Z and `yield-curve` persisted at 22:33:56Z, so this was not a platform outage. The 2026-11-03 22:29 timer exited 0. `:8321/health/lite` stayed authenticated with `database=up`. This was not IB 2FA and not exit 75 lock contention (`SuccessExitStatus=75`).
- **Mechanism:** `Type=oneshot` has no `Restart=`. libsql raises a bare `ValueError` for a gateway 502. `load_cached_series` already treats that as non-fatal and falls back to JSON. `persist_result` does not. `run` records `cycle_failed` and re-raises. `main` let the exception escape, so systemd recorded `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. The error row is the visibility signal. The next successful cycle clears it.
- **Discriminating check:** the journal shows a successful three-leg fetch, `turso rehydrate non-fatal` with `status=502`, then the traceback in `upsert_credit_vix_rows`. Sibling writers in the surrounding minutes succeed. A SQLite statement error (`no such table`, `SQLite error`) still exits 1. Empty sources with no cache still exit 1. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down, do not restart-flap. Do not `reset-failed` as the fix. The unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Remediation (code):** a libsql `ValueError` whose text is HTTP 502, 503, or 504, or `connect to upstream failed` / `upstream forward failed`, still keeps the error row and the oneshot exits 0. Stderr prints `cycle transport non-fatal` and the exception type only. Do not retry the uncertain insert in the failed process. The next timer retries. Statement errors still exit 1.
- **Regression:** `scripts/tests/test_credit_vix_persist_transport.py::test_hrana_502_on_history_upsert_exits_zero`, `test_sqlite_statement_error_on_upsert_still_fails`.
- **Code:** `scripts/fetch_credit_vix.py` (`_is_persist_transport`, `main`).

## record-high-breadth-publication-lag

**`radon-record-high-breadth.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when the 18:15 ET pass has not yet joined the expected session.**

- **Observed:** page `b7c7322e70246c12439794a51524a3f6` at 2026-11-19T23:20:02Z. The timer started 2026-11-19T23:15:43Z and exited 1 at 23:15:48Z. Journal: `latest expected session is incomplete; retained observations are degraded`. The snapshot was persisted before the raise. `:8321/health/lite` stayed up (`database=up`, IB authenticated). Sibling `radon-imbalance.service` collected session 2026-11-19 at 23:26:08Z and exited 0, so this was not a TradingView auth failure or a platform outage.
- **Mechanism:** `Type=oneshot` has no `Restart=`. `last_completed_session_date(now - 2h)` at 18:15 ET is today. `run` persisted the lagging snapshot, then raised, so `main` returned 1. systemd recorded `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. The 18:15 calendar is not a finality guarantee, and there was no same-evening retry, so a few minutes of unpublished breadth became a latched failed unit until the next day.
- **Discriminating check:** stderr is the incomplete-session sentence, not `TV_NOT_CONFIGURED`, `TV_AUTH_FAILED`, or a Turso/statement error. `persist_result` already ran (a missing join raises `no aligned completed-session observations` instead). A sibling TradingView collector in the same half hour that exits 0 means the OAuth store is fine. A hole older than one session, or the same one-session gap at or after 20:00 ET, still exits 1. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down, do not restart-flap. Missing credentials remain an operator secret fix, not this case.
- **Remediation (code):** a one-session gap before 20:00 ET records a warning, keeps the retained snapshot, and exits 0. The 20:15 ET calendar retries. That pass still exits 1 if the expected session is missing, as does any hole older than one session. Do not `reset-failed` as the fix.
- **Regression:** `scripts/tests/test_record_high_breadth.py::test_18_15_et_single_session_lag_does_not_fail_the_oneshot`, `test_20_15_et_single_session_lag_still_fails`, `test_multi_session_hole_fails_at_18_15_et`.
- **Code:** `scripts/record_high_breadth_scan.py` (`single_session_publication_lag`, `run`), `cloud/services/radon-record-high-breadth.timer`.

## marketdesk-incomplete-rung-aborts-ladder

**`radon-marketdesk.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when one provider returns an incomplete model reply and the ladder never tries the next live rung.**

- **Observed:** page `58ebcea2da2e002401a126012a0ae34a` at 2026-11-24T21:45:00.853824Z. The oneshot started 2026-11-24T21:44:41Z and went inactive at 2026-11-24T21:44:59Z, `ExecMainStatus=1`, about 18 seconds, `NRestarts=0`. `marketdesk-research` `last_error` was `1 of 1 articles failed; last error: Gateway returned an incomplete or invalid model response`, with `next_attempt_at` 2026-11-24T21:49:59Z. `marketdesk-dropbox` was `ok` at that same second. `marketdesk-pdf` was `ok` from 21:42Z. Edge `/status` was `up`. `/sign-in` was HTTP 200. `:8321/health/lite` returned the auth perimeter. `nextjs-db-read` was `ok`. The model gateway status was `ok` with providers `antigravity`, `anthropic`, `grok`, and `codex`. IB gateway was inactive and `not_applicable`. `radon-deploy.service` was inactive. Journal text was not readable from this account. This was not a Turso platform outage and not IB.
- **Mechanism:** MarketDesk copy and Humanizer set `require_end_turn`. An Anthropic reply whose `stop_reason` is not `end_turn` raises `ModelResponseError` code `incomplete`. `_run_ladder` re-raised that error before grok or codex ran. The gateway mapped it to code `incomplete`. The client turned that into `Gateway returned an incomplete or invalid model response`. `write_copy` and `certify` treat `ModelResponseError` as `CopyUnavailable`, which spends an attempt. Nothing published, so `ArticlesFailed` made `main` return 1. `Type=oneshot` has no `Restart=`. The timer is `*:04/5:41`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. An 18-second span is one rung, not a full ladder. A stream over the byte cap (`response_too_large`) aborted the same way.
- **Discriminating check:** the health message is exactly that gateway sentence, `marketdesk-dropbox` is `ok` in the same cycle, the oneshot span is seconds rather than `TimeoutStartSec=270`, and the gateway status lists a later live provider. A cycle whose only article failure is `no_summary` is `marketdesk-summary-deadline-oneshot`. A health message of exactly `TimeoutError: The read operation timed out` is `marketdesk-research-read-timeout-oneshot`. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A gateway status that is not `ok`, or a Turso `SELECT 1` failure in the same minute with siblings also failing, is a platform outage: stand down, do not restart-flap. A sole keyed provider that returns incomplete still fails closed. Do not `reset-failed` as the fix. A repeated ~9 second failure with no `humanizer:` prefix, while a text JSON canary succeeds, is `marketdesk-image-budget-oneshot`: the chart set never reached the ladder.
- **Remediation (code):** `incomplete` and `response_too_large` are recorded on that rung and the next live rung runs. Cancellation and a spent request deadline still abort. If every tried rung fails only that way, the original `ModelResponseError` is still raised, so partial JSON is not accepted. The article still spends an attempt and the oneshot still exits 1 when the gateway returns that error after failover. Do not `reset-failed`. After deploy, the next timer retries the pending article.
- **Regression:** `scripts/tests/test_model_ladder.py::TestMultimodalReviewFailover::test_incomplete_anthropic_falls_through_to_the_next_live_rung`, `test_oversized_anthropic_stream_falls_through_to_the_next_live_rung`. The sole-provider incomplete and oversized tests still raise `ModelResponseError`.
- **Code:** `scripts/model_gateway/engine.py` (`_RUNG_RESPONSE_CODES`, `_run_ladder`). The owner docs are `docs/model-gateway.md` and `docs/marketdesk-research.md`.

## yield-curve-treasury-archive-csv

**`radon-yield-curve.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when the retired Drupal Treasury CSV path returns 404.**

- **Observed:** page `f2896cad4861d23192278ff28018f9db` at 2026-12-01T20:50:00.713303Z. The early weekday timer started 2026-12-01T20:47:39Z and exited 1 at 20:47:40Z (`ExecMainStatus=1`, CPU about 138ms, `NRestarts=0`). Journal: `[yield-curve] fetching 2026` then `requests.exceptions.HTTPError: 404 Client Error: Not Found` for `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&_format=csv`. The prior night (2026-11-30T22:35:05Z) the same URL exited 0 with latest session 2026-11-30. `yield-curve` service_health stayed `ok` from 2026-11-30T22:35:04Z because the crash happened before `persist_result`. `:8321/health/lite` was `database=up`, `market_data=up`, IB `auth_state=authenticated`. No deploy unit was activating. This was not IB 2FA, not a Turso platform outage, and not exit 75 lock contention.
- **Mechanism:** `Type=oneshot` has no `Restart=`. `fetch_year_csv` calls `raise_for_status()` on the Drupal CSV URL. After the DFU publisher cutover (`/api/rates/manifest.json` `published_at` 2026-12-01T20:46:43.083Z, `effective_date` 2026-12-01) that path returns an HTML 404 for 2024, 2025, and 2026. `main` lets the `HTTPError` escape, so systemd records `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. The TextView HTML page stays HTTP 200; the download button no longer points at the Drupal CSV.
- **Discriminating check:** the journal line is a Treasury `404` for `daily-treasury-rates.csv/{year}/all`, not a Hrana/Turso error and not a timeout (`TimeoutStartSec=300`, this failure was under one second). `GET` the replacement `daily-treasury-rate-archives/par-yield-curve-rates-{year}.csv` and confirm HTTP 200 with a `Date` header and `2 Yr` / `10 Yr` columns. A 404 on that archive file, or a Treasury HTML 404 on both URLs, is an upstream outage: stand down, do not rewrite the parser. A 404 only on the new calendar year's archive, while the previous year's archive is HTTP 200 and ends on the last session before that year's first trading day, and the clock is still before 22:30 UTC on that first trading day, is `yield-curve-unpublished-year-archive`, not this outage. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. Do not `reset-failed` as the fix.
- **Remediation (code):** daily and per-year fetches use `par-yield-curve-rates-{year}.csv`. The parser is unchanged: the 2024+ archive files still use `Date`, `3 Mo`, `2 Yr`, and `10 Yr`. Do not point daily ingest at `par-yield-curve-rates-1990-2023.csv`; that bundle uses lowercase headers (`date`, `2 yr`) and `parse_treasury_csv` raises `KeyError` on `Date`. The next timer after deploy retries.
- **Regression:** `scripts/tests/test_yield_curve.py::TestTreasuryArchiveCsv::test_current_year_fetch_uses_archive_after_drupal_path_404`.
- **Code:** `scripts/fetch_yield_curve.py` (`TREASURY_CSV_URL`). Owner doc: `docs/indicators/curve.md`.

## quant-targets-empty-heartbeat-timeout

**`radon-quant-targets.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when `RADON_QUANT_STRATEGIES` is empty and the ok heartbeat read times out.**

- **Observed:** page `f7eb24087604af4db6d4c64f22341740` at 2026-12-02T21:30:00Z. The weekday timer started 2026-12-02T21:25:14Z and exited 1 at 21:25:18Z (`ExecMainStatus=1`, CPU about 246ms, `NRestarts=0`). Journal: `RADON_QUANT_STRATEGIES is empty; nothing to do` then `db.hrana_http.HranaHttpError: TimeoutError: The read operation timed out` from `run_scheduled` calling `heartbeat("ok")`. `quant-targets` service_health stayed `ok` with `finished_at` 2026-12-02T21:25:14.412256Z, so the upsert committed and the client timed out reading the response. `:8321/health/lite` was `database=up`. No main CI deploy was in progress. This was not IB 2FA and not a Turso platform outage.
- **Mechanism:** `Type=oneshot` has no `Restart=`. An empty `RADON_QUANT_STRATEGIES` is a clean no-op. `run_scheduled` still wrote the ok heartbeat, and that call was outside any `try`. A Hrana read timeout escaped, so systemd recorded `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. The same uncaught ok heartbeat sits after a successful persist.
- **Discriminating check:** the journal line is `RADON_QUANT_STRATEGIES is empty; nothing to do` followed by `HranaHttpError: TimeoutError: The read operation timed out` on the ok heartbeat, and the span is about 4 seconds, not `TimeoutStartSec=900`. A strategy name in the journal before the traceback is a real target failure: that path still exits 1. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down, do not restart-flap. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. Do not `reset-failed` as the fix.
- **Remediation (code):** the ok heartbeat is best-effort. A failure there logs `quant-targets service_health heartbeat failed` and the oneshot still exits 0, without writing an error row. Strategy failures still record error health and exit 1. The next timer after deploy is the retry. The unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Regression:** `scripts/tests/test_quant_run.py::TestScheduled::test_empty_strategies_ok_heartbeat_timeout_does_not_fail_the_oneshot`, `test_successful_scheduled_ok_heartbeat_timeout_still_exits_zero`.
- **Code:** `scripts/quant_run.py` (`_heartbeat_ok`, `run_scheduled`). Owner doc: `docs/quant-strategies.md`.

## marketdesk-image-budget-oneshot

**`radon-marketdesk.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when attached charts exceed the gateway image budget.**

- **Observed:** page `18e8cf57821bc2f0af97899d4439850d` at 2026-12-12T08:30:00.359017Z. The oneshot started 2026-12-12T08:29:41Z and went inactive at 2026-12-12T08:29:51Z, `ExecMainStatus=1`, about 10 seconds, `NRestarts=0`. `marketdesk-research` `last_error` was `1 of 1 articles failed; last error: Gateway returned an incomplete or invalid model response`, with `next_attempt_at` 2026-12-12T08:34:50.846154Z. `finished_at` stayed 2026-12-12T08:27:12.145400Z. `marketdesk-dropbox` was `ok` for that same cycle. The 08:34:41Z fire failed the same way at 08:34:50Z. `marketdesk-pdf` was a separate backlog warn. Edge `/status` was `up`. `/sign-in` was HTTP 200. `:8321/health/lite` was `database=up` and authenticated. `nextjs-db-read` was `ok`. The model gateway status was `ok` with providers `antigravity`, `anthropic`, `grok`, and `codex`, version `043d7a2f6bc4634fe8b92f2c5063ecaf26c2ef06`. A text JSON canary returned `antigravity:ok` in 4.32 seconds. IB gateway was inactive and `not_applicable`. `radon-deploy.service` was inactive. The green marker was `9c321bd8c3a2b24db8669183fb71b2f4182ae115` at 2026-12-11T19:57:26Z. Journal text was not readable from this account. This was not a Turso platform outage and not IB.
- **Mechanism:** `write_copy` attaches up to 12 charts, each at most 3,750,000 bytes. The gateway rejects a JSON image set before any provider runs when decoded bytes sum over 10,000,000, or when the request body exceeds 16 MiB. `clients.model_ladder` maps `request_too_large` to `Gateway returned an incomplete or invalid model response`. That is the same sentence as an incomplete rung, and it has no `humanizer:` prefix, so it is the copy call. `CopyUnavailable` spends an attempt. Nothing published, so `ArticlesFailed` made `main` return 1. `Type=oneshot` has no `Restart=`. The timer is `*:04/5:41`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. A 9 second span is image download plus the local rejection, not a grok image rung. Image requests skip antigravity, so a successful text canary does not prove the chart set reached anthropic.
- **Discriminating check:** the health message is that gateway sentence with no `humanizer:` prefix, `marketdesk-dropbox` is `ok`, the oneshot span is about 9 seconds, and the next timer repeats it while `finished_at` stays on the previous success. A text JSON canary succeeds. A health message of exactly `TimeoutError: The read operation timed out` is `marketdesk-research-read-timeout-oneshot`. A cycle whose only article failure is `no_summary` is `marketdesk-summary-deadline-oneshot`. An 18 second span while the ladder aborts on the first incomplete reply is `marketdesk-incomplete-rung-aborts-ladder`. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A gateway status that is not `ok`, or a Turso `SELECT 1` failure in the same minute with siblings also failing, is a platform outage: stand down, do not restart-flap. Do not `reset-failed` as the fix.
- **Remediation (code):** attach the earliest charts whose file bytes still sum to at most 9,000,000, under the gateway's 10,000,000 decoded-byte limit. Charts past that budget stay extra images and are not sent to the gateway. The copy request still runs, so the article can publish. Other article failures still exit 1. Do not `reset-failed`. After deploy, the next timer retries the pending article.
- **Regression:** `scripts/tests/test_marketdesk_job.py::test_chart_set_over_the_gateway_image_budget_still_publishes`.
- **Code:** `scripts/research/marketdesk_job.py` (`GATEWAY_IMAGE_SUM_BYTES`, `_figures_for_copy`). The owner doc is `docs/marketdesk-research.md`.

## marketdesk-stored-transport-cause

**`radon-marketdesk.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when a stored Turso wire timeout is re-raised without its cause.**

- **Observed:** page `1fb859c9b8d936b224bd2338ba7a7e3a` at 2026-12-22T07:25:00.452854Z. The oneshot started 2026-12-22T07:24:41Z and went inactive at 2026-12-22T07:24:51Z, `ExecMainStatus=1`, about 10 seconds, `NRestarts=0`. `marketdesk-research` `last_error` was `TimeoutError: The read operation timed out`, with `next_attempt_at` 2026-12-22T07:29:51.123183Z. `finished_at` stayed 2026-12-22T07:17:45.394357Z. `marketdesk-dropbox` was `ok` for that same cycle (started 2026-12-22T07:24:42.060704Z, finished 2026-12-22T07:24:50.954823Z). `marketdesk-pdf` was a separate backlog warn. Edge `/status` was `up`. `/sign-in` was HTTP 200. `:8321/health/lite` returned the auth perimeter. The status aggregate showed `database=up` and `nextjs-db-read` `ok` at 2026-12-22T07:25:00Z. IB gateway was inactive and `not_applicable`. `radon-deploy.service` was inactive. The deploy row finished 2026-12-21T17:55:16.209959Z at `5c33909f2e20c9734dc76eb2fd55c05bb3f8b278`. Journal text was not readable from this account. This was not a Turso platform outage and not IB.
- **Mechanism:** `api.db_http.hrana_execute` raises `DbHttpError("TimeoutError: The read operation timed out")` from the `TimeoutError`. `_scrape` lets that escape. `run_cycle` stores it, writes the `marketdesk-dropbox` row, then re-raised with `from None`. That clears `__cause__`. `service_cycle` records the message and re-raises. `main` only treats a `DbHttpError` as a wire blip when the cause is a transport error, so the cause-less object exited 1. `Type=oneshot` has no `Restart=`. The timer is `*:04/5:41`, so each fire is a new `InactiveEnterTimestamp` and the unit watchdog pages P1. The error row is the visibility signal. A direct `main` injection of the chained error already exited 0; the stored re-raise was the path that dropped the cause.
- **Discriminating check:** the health message is exactly `TimeoutError: The read operation timed out`, `marketdesk-dropbox` is `ok` in the same cycle, the oneshot span is about 10 seconds rather than `TimeoutStartSec=270`, and other Turso writers in that minute are `ok`. A cause-less statement error still exits 1. A message of `research transaction transport failed:` on the PDF unit is `marketdesk-pdf-transaction-transport`. A cycle whose only article failure is `no_summary` is `marketdesk-summary-deadline-oneshot`. A timeout that used to hit the PDF eligibility scan before publication is `marketdesk-research-read-timeout-oneshot`; that queue now runs after publish. `Result=signal` or exit 143 inside a deploy window is `deploy-stop-clean-oneshot-signal`. A Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down, do not restart-flap. Do not `reset-failed` as the fix.
- **Remediation (code):** the stored re-raise keeps the wire cause and still suppresses the rest of the context. A multi-line message is still reduced to its first line. `main` treats that chained error, and a sanitized wrapper whose cause is a wire error, as a transport blip: the error row stays and the oneshot exits 0. A statement error, including one whose text mentions a timeout, still exits 1. Do not `reset-failed`. After deploy, the next timer retries.
- **Regression:** `scripts/tests/test_marketdesk_job.py::test_stored_listing_transport_keeps_its_cause_and_exits_zero`, `test_stored_multiline_transport_keeps_the_first_line_and_exits_zero`, `test_stored_listing_statement_error_still_fails_the_oneshot`, `test_stored_listing_chained_statement_error_still_fails_the_oneshot`.
- **Code:** `scripts/research/marketdesk_job.py` (`_reraise_stored`, `_is_transport_blip`). The owner doc is `docs/marketdesk-research.md`.

## high-low-line-early-close-label

**`radon-high-low-line.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when StockCharts stamps an NYSE early close at 13:00 ET.**

- **Observed:** page `d32f349aff7c09f6f74c1d6d35a2c086` at 2026-12-25T00:35:01.461864Z. The timer started 2026-12-25T00:30:00Z and exited 1 at 2026-12-25T00:30:02Z (`ExecMainStatus=1`, CPU about 495ms, `NRestarts=0`). `high-low-line` `last_error` was `{"class":"high_low_line_failed","message":"Daily breadth OHLC or close label changed"}`. Journal text was not readable from this account. `:8321/health/lite` was `database=up`, `market_data=idle`, `auth_state=authenticated`. `nextjs-db-read` was `ok` at 2026-12-25T00:37:00Z. `credit-vix`, `yield-curve`, `trin`, `ma-ratio`, and `dispersion` were `ok`. This was the only failed `radon-*.service`. `radon-deploy.service` was inactive. The deploy row was `ok` at 2026-12-24T22:24:27.179360Z, marker `e8357b551d5dd83a058188a45908dc709dc6692c`. This was not IB 2FA and not a Turso platform outage.
- **Mechanism:** `Type=oneshot` has no `Restart=`. `parse_stockcharts_history` required every equal-OHLC `SQL_DAILY` bar to end at 16:00 ET. StockCharts now stamps some NYSE 13:00 early closes at 13:00, including historical bars back to 2018-07-03, while other sessions and some early closes (2026-07-02) stay at 16:00. The first 13:00 bar raised `ValueError`. `main` wrote the error heartbeat and returned 1, so systemd recorded `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. Nothing new was persisted.
- **Discriminating check:** the health message is exactly `Daily breadth OHLC or close label changed`, and the span is about 2 seconds, not `TimeoutStartSec=300`. Both approved symbols return HTTP 200 with the documented names. End clocks are only 16:00 and 13:00, and open, high, low, and close are equal on those bars. A 15:00 clock, or unequal OHLC, still exits 1. `StockCharts HTTP` / `StockCharts connection retries exhausted` is a source outage: stand down, do not rewrite the parser. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage: stand down, do not restart-flap. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. Do not `reset-failed` as the fix. The unit is not on `RERUNNABLE_ONESHOT_UNITS`.
- **Remediation (code):** equal-OHLC `SQL_DAILY` bars may end at 16:00 or 13:00 ET. The 18:00 ET completion gate is unchanged, so a same-day 13:00 stamp before 18:00 ET is still omitted. Other clocks and unequal OHLC still exit 1. Do not `reset-failed`. After deploy, the next 00:30 UTC timer retries.
- **Regression:** `scripts/tests/test_high_low_line_edges.py::test_sql_daily_13_00_close_label_is_a_completed_observation`, `test_13_00_label_before_18_et_is_not_completed`, `test_other_close_clock_still_fails`, `test_unequal_ohlc_at_13_00_still_fails`.
- **Code:** `scripts/fetch_high_low_line.py` (`_DAILY_CLOSE_LABELS`, `parse_stockcharts_history`). Owner doc: `docs/indicators/high-low.md`.

## record-high-breadth-placeholder-count

**`radon-record-high-breadth.service` fails at 20:15 ET with `latest expected session is incomplete` although TradingView published the session.**

- **Observed:** exit 1 at 2026-12-27T01:15:34Z (expected 2026-12-24, latest 2026-12-23). The same failure hit sessions 2026-11-27, 12-10, 12-16 and 12-22, and repeated nightly until a later session was complete.
- **Mechanism:** TradingView closes `INDEX:MAHP` or `INDEX:MALP` at 0.01 on some sessions. `_number` rejects a fractional count, so the session never joins and every retry fails the same way.
- **Discriminating check:** the latest `scan_snapshots` payload has `source.invalid_observations` with `raw_value` 0.01 for the missing field. Since the fix this cannot occur for a count. If the bar itself is absent, use `record-high-breadth-publication-lag`.
- **Remediation (code):** a 0.01 `MAHP`/`MALP` close is read as zero (operator decision 2026-12-26), so the session completes and history fills on the next run. PR #1879 first made the gap a warning; that rule was removed. Any other fractional count is still missing.
- **Regression:** `scripts/tests/test_record_high_breadth.py::test_20_15_et_zero_count_session_completes`, `test_provider_zero_count_reads_as_zero`, `test_other_fractional_count_is_a_gap_never_rounded`.
- **Code:** `scripts/record_high_breadth_scan.py` (`ZERO_PLACEHOLDER`, `normalize_source`).

## yield-curve-unpublished-year-archive

**`radon-yield-curve.service` oneshot pages P1 `Result=exit-code` (`NRestarts=0`) when the new calendar year's Treasury archive does not exist yet.**

- **Observed:** page `2ab4b5f9b3b1f1321e2a740a162f9af6` at 2027-01-01T20:50:02.710683Z. The early weekday timer started 2027-01-01T20:47:53Z and exited 1 in the same second (`ExecMainCode=1`, `ExecMainStatus=1`, `NRestarts=0`). Journal text was not readable from this account. `GET` `par-yield-curve-rates-2027.csv` returned HTML 404. `GET` `par-yield-curve-rates-2026.csv` returned HTTP 200 `text/csv` with a `Date` header and `2 Yr` / `10 Yr` columns, latest session 2026-12-31. The retired Drupal path for 2027 was also HTML 404. `:8321/health/lite` and `/api/service-health` returned the auth perimeter (anonymous 401). Sibling `radon-trin.service` exited 0 at 2027-01-01T20:47:01Z. `credit-vix`, `dispersion`, `divyield`, `ma-ratio`, and `high-low-line` were `Result=success`. `radon-deploy.service` was inactive. `gh` had no token on this host, so GitHub Actions was not listed. This was not IB 2FA, not a Turso platform outage, and not exit 75 lock contention. It is not `yield-curve-treasury-archive-csv`: that case is a 404 on the retired Drupal path, or a 404 on an archive file that should already exist.
- **Mechanism:** `Type=oneshot` has no `Restart=`. Daily `run` fetches only `datetime.now(timezone.utc).year`. On 2027-01-01 that is 2027. Treasury creates `par-yield-curve-rates-{year}.csv` when the first session of the year is published. NYSE was closed (holiday Friday, then the weekend); the first trading day is 2027-01-04, and the 22:30 UTC catch-all is the first pass that should see the file. `fetch_year_csv` calls `raise_for_status()` on the 404. `main` lets the `HTTPError` escape, so systemd records `Result=exit-code` / `NRestarts=0`. The unit watchdog pages that first `InactiveEnterTimestamp` as P1. The crash is before `persist_result`, so the prior ok heartbeat is left in place. The timer comment already treats an early no-new-rows run as a cheap heartbeat. The same 404 repeats on every fire until the file exists, including the same-day 22:30 UTC catch-all.
- **Discriminating check:** the span is under one second (`TimeoutStartSec=300`), and a direct `GET` of `par-yield-curve-rates-{current}.csv` is HTML 404 while `par-yield-curve-rates-{current-1}.csv` is HTTP 200 with `Date`, `2 Yr`, and `10 Yr`, ending on the last trading day before the new year's first session (2026-12-31 for this page). The clock is before 22:30 UTC on that first trading day (2027-01-04T22:30:00Z). A 404 at or after that deadline, a 404 whose prior year is also missing or ends earlier than that session, a 5xx, or a timeout still exits 1: stand down, do not rewrite the parser. A 404 on `daily-treasury-rates.csv/{year}/all` while the archive file is HTTP 200 is `yield-curve-treasury-archive-csv`. A Python Turso `SELECT 1` failure in the same minute, with siblings also failing, is a platform outage. `Result=signal` or exit 143 inside a deploy window is deploy stop-clean. The unit is on `RERUNNABLE_ONESHOT_UNITS`, but the next timer was inside the 12h rerun horizon, so pre-triage did not restart it. A restart before this fix deploys fails the same 404. Do not `reset-failed` as the fix.
- **Remediation (code):** a current-year archive 404 before 22:30 UTC on the first trading day, confirmed by the previous year archive ending on that last session, logs `archive not published yet` and continues. The cached series is merged, the snapshot and ok heartbeat refresh, and the oneshot exits 0. No new row upsert when the cache already has that session. The HTML body is not printed. A 404 after the deadline, a historical-year 404, a truncated prior year, a 5xx, and a timeout still raise. Do not `reset-failed`. After deploy, the next timer retries. Until then the 22:30 UTC fire pages the same way.
- **Regression:** `scripts/tests/test_yield_curve.py::TestUnpublishedYearArchive::test_new_year_archive_404_keeps_prior_session_and_heartbeats`, `test_archive_404_after_first_session_catchall_still_fails`, `test_archive_404_when_prior_year_is_also_missing_still_fails`, `test_truncated_prior_year_still_fails`, `test_current_year_500_still_fails`, `test_historical_archive_404_still_fails`, `test_timeout_still_fails`, `test_backfill_skips_unpublished_current_year_when_prior_rows_close`.
- **Code:** `scripts/fetch_yield_curve.py` (`_unpublished_current_year`, `_fetch_years`). Owner doc: `docs/indicators/curve.md`.
