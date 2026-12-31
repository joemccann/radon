# Cloud Services — Operator Runbook

This document covers Radon's production topology on Hetzner. The laptop is a thin client: `localhost:3000` (Next.js via `scripts/cloud.sh`) reads the same VPS FastAPI and relays as `app.radon.run`.

## Architecture (TL;DR)

Production host boundaries are owned by [the host-split runbook](spof-host-split.md).
The laptop runs only Next.js ([attach contract](#mode-switch)).

- **Database**: Turso (libSQL). Production processes talk **directly** to the cloud DB for both reads and writes. A non-Linux process cannot make that write, whatever `RADON_MODE` is (`RADON_MODE` is not a permit): `db.hrana_http.hrana_execute`, `api.db_http.hrana_execute`, and `api.db_http.hrana_transaction` raise `ProductionWriterRefused` before any socket, `db.client.get_db` refuses to open the connection, and `scripts/monitor_daemon/run.py` exits 78. No DB client can open an embedded replica and no setting turns one on. The embedded-replica architecture (`data/replica.db`) was retired 2026-05-20 after two same-day incidents: multi-writer WAL checkpoint contention (radon-cloud `741cfc6`) followed by single-writer frame conflicts between the replica owner and direct-cloud writers (radon-cloud `2c46232`). The libsql embedded-replica model only works when ONE host has exactly ONE writer; Radon's split between Node and Python writers can't satisfy that constraint. Reads cost +30–60 ms cloud round-trip, absorbed by SWR caching. See `feedback_libsql_replica_one_writer.md` for the full failure-mode catalog.
- **Media**: Hetzner-hosted Caddy serves `https://media.radon.run`. The production scraper writes to the local media mount.
- **Schedulers**: Hetzner host systemd only; no laptop plist runs a collector. Installed per-unit drop-ins run Next.js, FastAPI, relay, monitor, and newsfeed in exact-SHA app containers; timer-owned oneshots remain on the host. Unit sources live in `/home/radon/radon/cloud/services/` and are installed through the reviewed control-plane path. The former `docker/services/` tree was deleted as decoy units in `40cfff2a` and is not a scheduler alternative.
- **Self-contained**: themarketear.com newsfeed scraper is a headless Playwright flow that runs on Hetzner. The laptop does not run it. No magic-link or Chrome Debug.app dependency.

## Newsfeed (`themarketear.com`) — Self-contained headless flow

The production scraper runs in `radon-newsfeed.service`. Every six hours it renews
TheMarketEar's product cookie through the provider's Firebase token exchange,
including while the current cookie still works. This supports the configured
Google-only account without automating Google sign-in.

**Renewal credentials and private state:**

- `THEMARKETEAR_EMAIL` binds the refresh grant to the configured account.
- `MARKETDESK_FIREBASE_REFRESH_TOKEN` is the existing same-account seed. Both
  products publish the same `zerohedge-prod` Firebase project configuration.
  Only this exact additional key enters the newsfeed container; the research
  private directory is not mounted there.
- The newsfeed owns its rotated grant in `data/newsfeed-firebase.json` (0600),
  separate from MarketDesk's rotated grant file. Storage state remains
  `data/newsfeed-storage.json` (0600), containing cookies and localStorage.
- `THEMARKETEAR_PASSWORD` remains an optional legacy fallback for accounts that
  support password sign-in; routine renewal does not require it.

**Renewal verification and recovery:**

1. Exchange the stored grant, then a replacement seed if rejected, using the
   fixed Google HTTPS endpoint with redirects disabled and a 20-second timeout.
2. Require the returned token's account email, project audience, issuer and expiry
   to match the configured identity. Persist rotation before requesting a product
   cookie, so a transient product failure cannot discard a rotated grant.
3. POST the token to TheMarketEar's observed `/api/token` route. Require the `U`
   cookie's expiry to advance and remain more than six hours away. Navigate to
   `/newsfeed` and require actual premium article bodies before persisting state.
4. A temporary renewal failure preserves an already-valid premium session. A
   revoked grant or withdrawn entitlement still requires provider-authorized
   recovery; the pipeline does not bypass Google MFA or premium access checks.

The normal green deploy supplies the already-configured seed and activates this
path. No scheduled browser sign-in, laptop keeper, manual cookie copying, or
November 1 renewal appointment is required for normal token expiry. The scraper
never runs on the laptop. A one-shot production diagnostic remains
`node scripts/newsfeed/index.js --once`; do not run a concurrent collector beside
its managed unit. Login failures save a gitignored debug screenshot under `data/`.

**Chromium sandbox (production container).** The newsfeed container runs under the root-owned seccomp profile `/etc/radon/seccomp/chromium.json` (source `cloud/config/seccomp/chromium.json`), without host IPC, with a 512m `/dev/shm`, and Chromium launches with its own sandbox. The config-drift audit compares the installed profile against the GitHub main-tip blob (drift id `file-mismatch:chromium-seccomp`). Check after a deploy: `journalctl -u radon-newsfeed --since -1h | grep 'chromium sandbox unavailable'` should print nothing; a hit means the host refused the sandbox and the scraper is on the `--no-sandbox` fallback. Full contract: `docs/operations.md` "Newsfeed least privilege".

**Hetzner first-time setup:**

1. Use the reviewed deploy transaction to prepare the browser cache before
   the newsfeed service starts. The [Node app image](../docker/app/Dockerfile.node)
   owns the container's Chromium libraries and build-time browser installation.
2. For `error while loading shared libraries`, inspect the deployed app image
   and effective browser mount in
   [`radon-app-runtime.sh`](../cloud/scripts/radon-app-runtime.sh).
   Follow the [deployment recovery contract](../cloud/CLAUDE.md) for image repair
   or rollback; the container's dependencies belong in its image.
3. Configure newsfeed credentials through the [production environment owner](external-services.md).
4. **Hetzner runs the scraper as `radon-newsfeed.service`**. The [unit](../cloud/services/radon-newsfeed.service) owns its restart and environment settings; the installed app-container drop-in and environment rendering are described in [operations](operations.md). Tail logs:
   ```bash
   ssh root@radon-app "journalctl -u radon-newsfeed -f"
   ```
   For a missing or changed unit, use the reviewed root control-plane procedure
   from [the control-plane doc](cloud-control-plane.md#privileged-bootstrap); do not copy a unit from an
   obsolete containerized-services path.
5. **`RADON_MEDIA_REMOTE` is a local fs path on Hetzner** — `/var/lib/radon/media/` (no `host:` prefix, no SSH). `/home/radon/radon-cloud/media` is a compatibility symlink.
6. **Closing the laptop after the cutover does not break `app.radon.run`** — the newsfeed now runs entirely on Hetzner. No chrome-cdp, no Chrome Debug.app, no Tailscale dependency for new posts.

The [network-trust runbook](operations.md#network-trust-ops-plane-step-2)
owns console recovery and access verification.

## Realtime relay admission

The relay admits at most 512 distinct L1 subjects per WebSocket client across
stock, option and index subscriptions (R-036 / REL-021b). Admission reserves
capacity before asynchronous futures resolution and refuses excess subjects
with `SUBSCRIPTION_LIMIT` before broker or state allocation. Repeating an
existing subject remains allowed; unsubscribe and disconnect free its slot.
A client leaving during resolution cannot open an orphan broker line.
One browser tab is one client carrying every page's subjects (the
all-strikes chain alone streams up to 202 contracts), so the cap bounds
runaway growth without refusing a legitimate workspace; it is not a
fleet-wide line reservation.
Snapshot queue saturation and cancellation retain their independent bounds.

## Mode switch

Historic name; there is one laptop mode. `scripts/cloud.sh` selects
`RADON_DEV_PROFILE=cloud-thin`: the laptop runs only Next.js. FastAPI, relay,
headlines hub, newsfeed and every scheduler stay on Hetzner.

**Env contract** (exported by the launcher before `exec next dev`):

- `RADON_API_URL=http://radon-app:8321`
- `IB_REALTIME_WS_URL` / `NEXT_PUBLIC_IB_REALTIME_WS_URL=wss://app.radon.run/ws`
- `HEADLINES_WS_URL` / `NEXT_PUBLIC_HEADLINES_WS_URL=wss://app.radon.run/ws-headlines`
- `ALLOWED_USER_IDS` in `web/.env` (the operator signs in with Clerk on localhost)

**Prerequisites:** Tailscale up; the laptop is admitted by
`RADON_TAILNET_TRUST_MODE` unset or `log`, or by its `/32` listed in
`RADON_TRUSTED_TAILNET_PEERS`; WS tickets are minted on radon-app.
**Probe:** `curl http://radon-app:8321/health/lite`.
**Stop conditions:** a VPN preflight refusal, a busy `:3000`, or a 401 from
trust enforcement; do not start a laptop backend to work around them.
**Rollback:** the launcher never touches Docker, ssh, launchd or a Gateway;
nothing persists, so there is no rollback. **Escalate** failed Gateway
authentication through the [Gateway recovery owner](ib-gateway-recovery.md).

`scripts/cloud.sh` runs a Step 0 preflight that scans the IPv4 routing table for a non-Tailscale tunnel interface (`utun*`, `ipsec*`, `ppp*`, `tun*`) owning a `default`, `0/1`, or `128.0/1` route — the signature of a third-party VPN (NordVPN, ProtonVPN, WireGuard, Cisco AnyConnect, Cloudflare WARP, OpenVPN, IKEv2, …) hijacking traffic. If found, the script bails before the TCP probe so the failure mode is named, not "Tailscale not running?". Tailscale's own interface is identified by its 100.64/10 IP and excluded, so `--exit-node` users don't false-positive. Interface-scoped routes (flag `I`, gateway `link#N`) are skipped too: macOS keeps one per point-to-point interface, including the idle `ipsec0-2` pairs Continuity creates with the host's own LAN address, and they never carry traffic (2026-10-23 false positive).

### Startup checklist

- [ ] `scripts/cloud.sh` (VPN preflight, probes radon-app:8321, exports VPS URLs, runs `next dev`)
- [ ] `curl http://radon-app:8321/health` → `ib_gateway.auth_state: authenticated`; verify [readiness](ib-gateway-recovery.md#readiness-verification)
- [ ] VPS timers own reconciliation and CRI (`ssh root@radon-app radon status`); exits are placed by hand
- [ ] Market hours: `TZ=America/New_York date +"%A %H:%M"` (9:30–16:00 ET, Mon–Fri)

`scripts/dev` is the `bun run dev` wrapper and accepts only the `cloud-thin` profile.

## Deployment

### Production layout on Hetzner

The [host-split runbook](spof-host-split.md) owns production topology.
[Operations](operations.md) owns app-container mounts, credential staging and
the installed operator CLI; [the cloud deployment contract](../cloud/CLAUDE.md)
owns provisioning and exact-SHA release/rollback gates. The legacy
`radon-cloud` directory is not a deploy source. Do not use a whole-stack
restart to repair an app-only failure; it can affect Gateway authentication.

### Day-to-day deploys

The deploy job is bound to the **`Production` GitHub Environment** (added
2026-07-03; its required-reviewer rule was removed on 2026-07-15 at the
operator's request, so a green push deploys automatically). The environment
remains for deployment history, URL metadata, environment-scoped configuration,
and a custom branch policy that allows only `main`. Re-adding a required-reviewers
rule in repo Settings > Environments would re-enable the gate without any YAML
change. On green, CI extracts `cloud/` from the exact tested SHA into an
immutable runner under `/home/radon/.radon-deploy-runners/<sha>.<run>/cloud`.
Before builds, teardown, or transition-journal writes, the runner verifies the
installed root control plane against its manifest. The canonical lifecycle and
recovery procedure is [deploy mechanics](cloud-control-plane.md#deploy-mechanics); do not invoke a
legacy `radon-cloud/scripts/deploy.sh` path manually.

#### Post-deploy gate (DUR-05, 2026-06-12)

The gate measures only what the deployed code controls — it must never fail (or hang) for IB-side reasons. On 2026-06-11 the old gate curled the full `/health` of the freshly restarted radon-api; a wedged event loop hung the probe, the GitHub Actions step SIGTERMed at ~3min, and the deploy rolled back the fix for the very wedge being measured.

Layers, in order:

1. `systemctl is-active` on every restarted unit (`SERVICES` array) — instant.
2. `:8321/health/lite` — process-up probe, no IB probing. Bounded: 6 attempts × (5s curl timeout + 5s wait) = 60s worst case.
3. `:8330/status` (isolated health daemon) — **advisory log only**, never a rollback trigger: its verdict includes IB-gateway state. `:8330/healthz` is deliberately unused (vacuous zero-I/O 200).

The full `/health` (IB auth state) is used only by the pre-teardown `wait_for_gateway_ready`. Worst-case gate time ≈ 65s — well inside the CI step budget.

#### Post-deploy hooks and verification

Host work a PR used to list under "Operator Next Steps" (restart a unit,
requeue Turso rows, run a prepare script, watch a unit's journal) ships as a
reviewed hook in `cloud/post_deploy/hooks/`, pinned by SHA-256 in
`cloud/post_deploy/manifest.json`. After the live gate passes, `deploy.sh`
runs each pending hook once, in numeric order, as `radon`, and records
completion in `/home/radon/.radon-post-deploy-state.json`. A failed hook pages
P1 and is retried on the next deploy. A hook whose runner died mid-run
(`running`) is retried only when its manifest entry declares `"idempotent":
true`; otherwise it is marked `interrupted`, pages P1, and later hooks wait
until a reviewed manifest change declares it idempotent or retires it. The
manifest's `verify` checks (unit
active, journal pattern present or absent, localhost HTTP) run read-only after
every deploy and page on failure. Neither can roll back a verified release.
Root-only work (editing `/etc/radon/env`, secrets, 2FA) stays an operator step.
Format and limits: [post-deploy hooks](cloud-control-plane.md#post-deploy-hooks).

#### Escape hatches

| Env var | Effect |
|---|---|
| `RADON_DEPLOY_SKIP_PREFLIGHT=1` | Skips the required-env-var preflight only. |
| `RADON_DEPLOY_NO_GATE=1` | Still **runs** every gate layer and logs results loudly, but skips rollback-on-failure. Use to force-deploy a fix for a wedge class that kills `/health/lite` itself. |

#### Manual server-only deploy (when CI is unusable)

A control-plane edit no longer needs this: the deploy job runs
`radon-deploy-root sync-control-plane` before `deploy.sh` and installs the
GitHub-main-tip bundle itself (R-430). When Actions is down or a deploy
requires privileged recovery, preserve the manifest boundary: compare `/home/radon/radon` to the exact tested SHA,
fast-forward as `radon` if it is behind, run the root bootstrap from that
checkout, then rerun CI. The command sequence and live verification contract
are maintained in [the control-plane doc](cloud-control-plane.md#safe-control-plane-refresh) and
[`docs/monorepo-cloud-migration.md`](monorepo-cloud-migration.md). Do not use
`RADON_DEPLOY_NO_GATE` or a legacy `radon-cloud/scripts/deploy.sh` invocation
to bypass a control-plane mismatch.

Related: `scripts/db/migrate.py` (radon-api `ExecStartPre`) retries transport-class Turso failures (Hrana / dns / timeout / connection) with 2s/5s/15s backoff before failing startup — a transient DNS blip hard-failed radon-api on 2026-06-12. SQL/schema errors still fail immediately.

`deploy.sh` applies the target release's pending migrations before teardown (`apply_target_migrations`, after the Turso probe, `RADON_DEPLOY_MIGRATE_TIMEOUT` default 300s) while the current release serves; a failure aborts the deploy with nothing stopped and no rollback. The boot apply keeps its 20s deadline and normally finds nothing pending. A Hrana transport error mid-file (`stream not found`) reconnects and replays that file. Automatic migrations must be additive because the serving release runs on the new schema until promotion; destructive DDL goes in a `-- radon-migrate: manual` file. Two deploys rolled back on 2026-11-14 when 0112 outran the 20s boot deadline.

### Build constraint

`web/package.json` runs `next build --experimental-build-mode=compile` because Next.js 16's standard build crashes during prerender of `/_global-error` and `/_not-found` (the root ClerkProvider context isn't materialised in isolated workers — `useContext` returns null). Compile mode skips prerender entirely; every page is `force-dynamic` already so the runtime behavior is unchanged. If a future Next.js patch fixes the underlying issue, drop the flag and the build returns to the standard pipeline.

### Runtime planes

Production is three planes: host, broker, and app. IB Gateway runs from the control-plane artifact `/etc/radon/ib-gateway-compose.yml` via the root-owned `radon-docker-gw` shim (installed from `cloud/docker-compose.yml` by `bootstrap-control-plane.sh`/`setup-vps.sh` at the deployed commit — the checkout copy is the source, not what runs); the five long-lived app services run from exact-SHA `docker/app` images through installed per-unit `runtime-container.conf` drop-ins; timer-owned oneshots remain host systemd. Main CI gates deploy on both app images, pre-pulls them in parallel with prestage, and the runtime refuses `latest`. Do not install the fleet `radon-.service.d` example because it would override Gateway and health. The former `docker/services/` tree was deleted as decoy units in `40cfff2a` and is not a scheduler alternative.

The retired private research worker (`radon-research.service`) and its chart
renderer were deleted on 2026-11-11; deploys disable and uninstall any leftover
copy. The research source is the `radon-marketdesk.timer` oneshot in the Python
image ([MarketDesk research](#marketdesk-research)). The image still carries
the locked D3 runtime in
[`docker/app/chart-runtime/`](../docker/app/chart-runtime/package.json) at
`/opt/radon-charts`: that stage also supplies the image's `node` binary and is a
model-client payload input, so it is removed separately.

## Trades — single source of truth

The Turso `journal` table is the canonical store for executed trades. Both
the `/journal` and `/orders` pages derive their view from the same rows:

- `web/app/api/journal/route.ts` reads `journal` directly (one row per
  execution-grouped action) and returns it as `{ trades: [...] }`.
- `web/app/api/blotter/route.ts` reads the same rows and passes them through
  `web/lib/blotter/fromJournal.ts:journalRowsToBlotter()` into the
  historical-trades shape that `WorkspaceSections.HistoricalTradesSection`
  consumes (closed/open arrays, executions, cost basis, proceeds).
- Writers: `scripts/journal_rehydrate.py` (Flex Query 1442520, working,
  ≤365d backfill) and `scripts/monitor_daemon/handlers/journal_sync.py`
  (live IB session fills via `client.get_fills()`). Both write the `journal`
  table and use `ib_exec_id` for idempotent dedupe.
- Gap sensors (alert-only, pure Turso): daily `journal-reconcile`
  (monitor daemon, 26h window) and continuous `journal-gap-sli` (every
  5m; `service_health.last_error` carries structured
  `missing_exec_id_count` + sample `gap_exec_ids` over the same 7d
  rolling window, with a 10m min-age so live fills racing
  `journal_sync` do not false-positive). Repair with
  `scripts/backfill_journal_from_executed_orders.py`.

`blotter.json` and `trade_log.json` are retired. A post-deploy hook archived
the production copies under `~/retired-json/`.

## Data persistence and retired local stores

The production database is `libsql://radon-joemccann.aws-us-west-2.turso.io`.
Every production Linux process reads and writes that same Turso DB direct-to-cloud.

- All scanner/indicator/journal writes must go through Turso, not host-local disk. Reads should be Turso-first. Host-local SQLite files are ephemeral on the VPS and will silently lose data after deploys.
- When adding a new persisted table, include a migration and verify the row lands in Turso in production before calling the task done.
- Schema: `scripts/db/migrations/0001_init.sql`. Writers: `scripts/db/writer.{js,py}`. Routes read Turso, then the last good read held in memory; never disk ([`web/CLAUDE.md`](../web/CLAUDE.md)).
- JSON files in `data/` are written alongside for Python readers; Next.js routes do not read them.
- Media posts use absolute `https://media.radon.run` URLs. `radon-newsfeed` writes the staging tree `/var/lib/radon/media/`; [publication](operations.md#public-media-publication) copies approved leaves to the tree Caddy serves.

### Retired embedded replica

`data/replica.db` (libsql embedded replica) decommissioned 2026-05-20. Must NOT exist on any Radon host. Safe to delete if it appears. The libsql embedded replica was retired after WAL conflicts between multi-writer-per-host and direct-cloud writers. No DB client can open a replica and no setting turns one on. Reads +30–60 ms (absorbed by SWR); WAL contention structurally impossible. See `feedback_libsql_replica_one_writer.md` and the database bullet under [Architecture](#architecture-tldr).

### Retired JSON files

Open positions, bankroll and exposure live in Turso `portfolio_snapshots`; trades in Turso `journal`. `portfolio.json`, `trade_log.json`, `orders.json`, `blotter.json` and `reconciliation.json` are retired: nothing may read them (`scripts/tests/test_legacy_json_source_truth.py`).

### Runtime-owned and cache files in `data/`

| File | Purpose |
|---|---|
| `data/watchlist.json` | Surveillance tickers |
| `data/tag_taxonomy.json` | Auto-growing UPPERCASE tag list (gitignored, runtime-owned by newsfeed; canonical tags in Turso `tag_taxonomy`). Untracked 2026-07-15 — was force-tracked, but runtime mutation drifted it and tripped `deploy.sh`'s tracked-drift guard, blocking deploys. |
| `data/{vcg,gex}.json` | Scan caches |
| `data/leap.json` | LEAP IV-mispricing cache |
| `data/price_history_cache/` | Auto-pruned at 500 |

## Bootstrap & disaster recovery

| Scenario | Recovery |
|----------|----------|
| Cold-start a new laptop | Clone the repo, `bun install`, set the attach env in `web/.env` (`ALLOWED_USER_IDS` and the Clerk keys), then `scripts/cloud.sh`. Do not run `bun run db:migrate` against the shared database from the laptop. `radon-api` applies `scripts/db/migrate.py` on the VPS before start. No replica file to seed. |
| Cold-start a new VPS | Run `cloud/scripts/setup-vps.sh`, configure the production `.env`, then use `/usr/local/bin/radon start`. Setup installs the lease-aware Gateway helper and every `radon-*.service`; no raw Compose start is permitted. |
| Stale `data/replica.db` from a pre-2026-05-20 host | `rm data/replica.db*` — nothing reads from it anymore. The libsql client opens cloud connections regardless of whether the file exists. |
| Turso outage | Next.js snapshot routes serve the last good in-memory read (`source: "memory"`); they never fall through to retired JSON. Memory starts empty on restart. Kelly and evaluate treat a Turso miss as unknown bankroll, not a file. |
| Hetzner outage | No laptop fallback: the laptop cannot hold an IB socket (broker 4001 binds `10.0.0.4`/loopback, ACL-denied). Recover the hosts per [cloud/README.md](../cloud/README.md) and [Gateway recovery](ib-gateway-recovery.md). |

## Health & observability

```bash
# Laptop (Next.js only; FastAPI stays on the VPS)
curl -sS http://radon-app:8321/health/lite

# On the VPS: read service_health. A laptop process is not a production writer.
ssh radon@radon-app 'cd /home/radon/radon && PYTHONPATH=scripts python3.13 -c "from db.client import get_db; print(get_db().execute(\"SELECT service, state, updated_at FROM service_health\").rows)"'

# Hetzner
ssh radon@radon-app 'systemctl list-units "radon-*"'
ssh radon@radon-app 'journalctl -u radon-api --since "1 hour ago"'
```

Service health for every dual-writing scheduler lands in the `service_health` table; the dashboard's status strip can render this without scraping logs.

### Next.js DB-read deep probe (2026-07-03)

The health daemon's `radon-nextjs` probe is TCP-liveness only, so a process
that is alive but cannot read Turso (the 2026-07-02 destroy-storm class)
looked healthy to every monitoring layer. `radon-nextjs-db-watchdog.timer`
(`cloud/services/`, 60s, 24/7) closes the gap: it GETs
`localhost:3000/api/service-health` with
`Authorization: Bearer $RADON_PROBE_FRESHNESS_TOKEN` (the route is not
public) and judges the **body**. HTTP 200 with a synthetic `turso-db`
error row is a wedge. HTTP 401/403 or a missing token is unknown: stand
down, do not restart. K=3 consecutive
wedge cycles plus a Python-side canary read (proving Turso itself is fine,
so a restart will actually help) → solo `systemctl restart radon-nextjs`
(no PartOf/BindsTo — no cascade), 10 min restart cooldown. Heartbeats the
`nextjs-db-read` service_health row every clean cycle; state in
`/home/radon/radon-cloud/state/nextjs-db-watchdog.json` (legacy state dir,
still the script's default). Script: `cloud/scripts/nextjs_db_watchdog.py`.

### CRI read-stall incident (2026-07-12)

Repeated Next.js Turso timeouts were caused by a query-plan regression, not a
Turso outage or the VPS network path. The latest-CRI query used
`ORDER BY taken_at DESC LIMIT 1`; `cri_snapshots` has no index beginning with
`taken_at`, so SQLite scanned 14,924 rows and built a temporary sort over rows
whose payload averaged roughly 47 KB. Production latency was 6.8-7.6 seconds.
The route's 2.5-3 second caller deadlines expired first, reset the shared
undici/libSQL client, and created collateral portfolio, internals, gamma, and
service-health read failures.

The durable query is:

```sql
SELECT taken_at, payload
FROM cri_snapshots
ORDER BY date DESC, taken_at DESC
LIMIT 1;
```

This uses the existing `idx_cri_latest(date DESC, taken_at DESC)` index. After
deploying `ea24c66c1e337cbd4e2c28bd66142f9c936f8e42`, `EXPLAIN QUERY PLAN`
reported `SCAN cri_snapshots USING INDEX idx_cri_latest`; 20 live reads measured
p50 8.3 ms, p95 28.1 ms, and max 29.7 ms.

Transport containment is intentionally aligned with caller behavior:
`DB_TRANSPORT_TIMEOUT_MS=2750` aborts and releases the socket before the common
3-second route deadline, while the keepalive runs every 30 seconds with a
40-second idle-socket window. Do not set a transport timeout longer than its
caller deadline: a timed-out caller otherwise leaves the pool slot occupied and
turns one slow query into queue amplification. Do not respond to every isolated
timeout by destroying the shared Agent; the cooldown/evidence rules from the
2026-07-02 incident remain mandatory.

Diagnosis order for a recurrence:

1. Measure the exact hot SQL and run `EXPLAIN QUERY PLAN` against production.
2. Measure fresh native-libSQL and Hrana `SELECT 1` reads from the VPS to
   separate provider/network latency from query cost.
3. Inspect pool running/queued counts before attributing the event to pool
   saturation.
4. Confirm `nextjs-db-read` refreshes cleanly after deployment; TCP or HTTP
   liveness alone does not prove the application can read Turso.

The portfolio snapshot warning seen during this incident had a separate writer
failure: IB connection timeout prevented the scheduled refresh. The shell
wrapper also captured `$?` after an `if`, falsely printing `FAILED (exit 0)` and
returning success. `scripts/run_portfolio_refresh.sh` now preserves curl's exit
status and returns 22 for non-2xx responses. A stale snapshot with “live sync was
not requested” means the cache-only GET path deliberately did not contact IB; it
does not mean Turso necessarily failed.

### Host metrics (DUR-12)

`scripts/host_metrics_sampler.py` (main repo, stdlib-only) runs every minute on the VPS via `radon-host-metrics.timer` (`cloud/services/`) and writes one row per run to the Turso `host_metrics` table (migration 0012): CPU % from a 1s `/proc/stat` delta, memory + swap from `/proc/meminfo`, `load1`, per-`radon-*`-unit ActiveState/NRestarts, and the FastAPI event-loop lag exposed as `loop_lag_ms` on `/health/lite`. Writes ride the bounded hrana path (`scripts/db/hrana_http.py`) with a capped JSONL fallback at `data/host_metrics_fallback.jsonl`; every run heartbeats `service_health[host-metrics]` (10-min freshness window). Retention is 14 days, pruned hourly by the sampler. The `/admin` page renders the latest values + 1h sparkline via `GET /api/admin/host-metrics`.

Core operation counters (REL-320 / R-027) are separate structured `operation_metrics` log samples from `scripts/utils/outcome_metrics.py`. Broker submission and modification calls, observed fill deltas, removed orders with execution evidence, journal upserts, bounded database calls and watchdog Pushover delivery attempts report cumulative success/error/skipped counts, error ratios and successes per monotonic process second. Inspect them with `journalctl -u radon-monitor.service -u radon-api.service -u 'radon-watchdog-*.service' --grep operation_metrics`. Samples are bounded to one per minute per operation; the monitor also flushes quiet pending samples, and normal process exit flushes the final sample. Each sample carries its process ID and start timestamp: counters reset at restart, and rates are process-lifetime averages. Skipped notifications are excluded from delivery/error denominators. Submission success means the broker call returned, not acknowledgement or fill; fill deltas and execution-confirmed order removals are separate observations and must not be summed as unique executions. These are diagnostic logs, not an execution ledger or a new service-health writer; native libSQL and other notification implementations are outside this bounded core instrumentation.

### TradingView alerts

TradingView alert fires `POST` to `app.radon.run/api/webhooks/tradingview/<TV_WEBHOOK_PATH_TOKEN>`. Caddy admits only TradingView's four sender IPs and caps the body at 16KB. The route checks the path token in constant time. A body `secret` (`TV_WEBHOOK_SECRET`) is checked the same way when the message carries one; TradingView's default crossing text has none and is still stored. The row is persisted under the [sanitized-body retention and migration contract](tradingview-integration.md#storage). `scripts/tv_alerts_drain.py` runs every 5 minutes via `radon-tv-alerts.timer`. It resolves tickers, marks 5-second exact repeats in `duplicate_of`, sends one normal-priority Pushover digest per cycle (none when there are no new rows), prunes rows older than 180 days, and heartbeats `service_health[tv-alerts-drain]` (20-min window). Both secrets live in `/etc/radon/env`. Spec: [`tradingview-integration.md`](tradingview-integration.md).

### MarketDesk research

`scripts/research/marketdesk_job.py` runs every 5 minutes via `radon-marketdesk.timer` (`*:04/5:41`, `Persistent=false`). Its `runtime-container.conf` drop-in (control plane, pinned in `config/installed-units.sha256` with the unit and timer) runs it in the Python app image: rw private research bind, bridge network, Chromium seccomp profile, 512m `/dev/shm`, env allowlist, and the read-only inference socket. Provider grants stay on the model gateway. It publishes operator-only research posts (Turso-first, idempotent per article through the `marketdesk_articles` ledger) and uploads each PDF to the operator's own Dropbox under `/Radon/MarketDesk/`, mirroring the library chain (`<YYYY>/<Month>/<Mon> <D>/<bank>/...`). Absent `DROPBOX_WRITE_*` credentials skip uploads and record `service_health[marketdesk-dropbox]` as `paused`; the cycle itself heartbeats `marketdesk-research` (15-min windows). Spec: [`marketdesk-research.md`](marketdesk-research.md).

### Bounded vs process-bound Turso writes (R5 partial)

`libsql_experimental` has **no client timeouts** and holds the GIL while blocked. Prefer `scripts/db/hrana_http.py` (`http.client` keep-alive, one socket per thread, real socket timeout) for hang-risk writers; leave bulk/oneshot scan writers on sync libsql under process supervision. Full inventory: module docstring of `scripts/db/client.py`.

| Path | Transport | Why |
|---|---|---|
| `record_service_health` (daemon / service_cycle / scan_mirror) | hrana (`write_service_health_http` + `service_health_sql`) | Long-lived + frequent heartbeats |
| `upsert_journal_entry` (fill_monitor / journal_sync) | hrana | Daemon fill path |
| `upsert_portfolio_snapshot` | hrana | High-volume single-row dual-write |
| portfolio DELETE / retention sweep / host_metrics / ib_watchdog | hrana | Already migrated |
| FastAPI Turso I/O | `api.db_http` only | Sync libsql banned in process |
| Other scan/snapshot upserts, cash_flows, prunes | sync libsql | Process-bound: `run_script` timeout / `TimeoutStartSec` / `RuntimeMaxSec` |

### Log shipping (DUR-12)

journald on the VPS is on-box only (capped at 1G) and the only copy: `ForwardToSyslog=no` in `/etc/systemd/journald.conf.d/zz-radon.conf` (from `cloud/services/journald-radon.conf`; the `zz-` name sorts after Ubuntu's vendor `syslog.conf`, which sets it back to `yes`). Read VPS logs with `journalctl`, not `/var/log/syslog`. A laptop launchd job (`~/Library/LaunchAgents/com.radon.journal-pull.plist`, daily + RunAtLoad) runs `scripts/journal_pull.sh`, which ssh-pulls `journalctl --since yesterday -o export | gzip` into `data/journal_archive/` (gitignored) and prunes local snapshots older than 30 days. Laptop-initiated by design — VPS-push to a sleeping laptop fails silently (media-rsync precedent). Inspect a snapshot with `zcat <file> | journalctl --file=- ...` or `gunzip` + `journalctl --root` import tooling.

### Grok P1 responder (dedicated VPS clone)

After [finalization](grok-page-responder.md#finalize-and-verify),
`radon-grok-responder.timer` claims `watchdog_pages` as the isolated
`radon-responder` account. Until then, and after a rollback, the legacy
`radon-grok-page-responder.timer` claims them from
`/home/radon/radon-page-responder` with a stripped env
(`/home/radon/radon-page-responder.env`). Nothing provisions that legacy pair
(DS-2026-10-29-01); an existing host keeps its copy only as the rollback target. It must not use
`/home/radon/radon` or `/home/radon/radon-cloud/.env`. Laptop launchd is
off. A `code_fix` + AUTOPUSH ships a `fix/**` branch and
`scripts/ir_ensure_pr.py` opens a PR against `main` (never merges).
Spec: [`grok-page-responder.md`](grok-page-responder.md).
`radon-grok-upgrade.timer` stays disabled. Setup never enables it, and a
successful client replacement disables a leftover copy. The service name is
a read-only gateway readiness check. Spec: [`grok-page-responder.md`](grok-page-responder.md#ci-managed-upgrades).
Do not install this on any nightly runner clone under `/Users/_radonbot/radon-runner/work/` (each loop deletes and re-clones its own every night; table in [`operations.md`](operations.md#background-services)).

### Error tracking — Sentry (not wired; recommended next step)

No Sentry SDK is installed (no DSN exists; an unconfigured SDK is dead-weight). When ready, the free tier (5k errors/mo) is plenty for a solo operator:

1. Create a Sentry org + two projects: `radon-api` (Python) and `radon-web` (Next.js). Copy each DSN.
2. Put DSNs in `/etc/radon/env` (`SENTRY_DSN_API`) and `web/.env` (`NEXT_PUBLIC_SENTRY_DSN`); never in the repo. `/home/radon/radon-cloud/.env` is retired.
3. FastAPI: `pip install sentry-sdk`, then in `scripts/api/server.py` startup gate on the env var — `sentry_sdk.init(dsn, traces_sample_rate=0)` (errors only; tracing would duplicate what host_metrics already covers). The asyncio + FastAPI integrations are automatic.
4. Next.js: `@sentry/nextjs` via the wizard, but keep `tracesSampleRate: 0` and disable session replay — error capture only. Mind the Edge-runtime middleware constraint (`feedback_middleware_edge_runtime`): do not import Sentry helpers into `web/middleware.ts`.
5. Set both projects' alert rule to "new issue" → the existing Pushover webhook, so paging stays single-channel.

Until then, errors surface via `service_health` rows (the watchdog buckets page on them) and the journald snapshots above.

## Rollback

The migration was implemented as dual-write at every step — every prior JSON read path is still valid as a fallback. To revert:

1. Comment out the `getDb()` calls in the relevant route (`web/app/api/<route>/route.ts`).
2. Comment out the `upsert_*` calls in the corresponding scheduler (`scripts/<script>.py`).
3. Restart Next.js + FastAPI.

The `data/*.json` files keep advancing on every cycle, so reverting is a no-data-loss change.

## Hosted MCP (`radon-mcp.service`, issue #232 chunk 1)

Public read-only MCP at **`https://app.radon.run/mcp`** (Streamable HTTP
JSON-RPC), documented for consumers at radon.run `/developers/mcp`.

- **Process**: `radon-mcp.service` runs `python -m scripts.mcp_hosted.serve`
  (module invocation — a path invocation fails on import; FastMCP, stateless,
  loopback `127.0.0.1:8334`). Deliberately a DEDICATED
  process — never a mount on `scripts/api/server.py` — so an anonymous MCP
  caller can never reach the FastAPI `/docs` / operator `/openapi.json`
  surface. Caddy intercepts `handle /mcp*` before the Next.js catch-all
  (same pattern as `/api/ib/*`).
- **Auth rungs** (`scripts/mcp_hosted/auth.py`, default deny): anonymous →
  `radon_identity` / `radon_docs` / `radon_health` only; Clerk demo-trial
  token (`metadata.demoRole`) → `demo_*` reads proxied to demo.radon.run
  with the caller's own token; allowlisted operator token (the same
  `ALLOWED_USER_IDS` FastAPI enforces, failing CLOSED when empty) →
  `operator_*` reads proxied to the local Next.js routes with the caller's
  own token. When `CLERK_AUTHORIZED_PARTIES` is set, the operator rung also
  requires the token's `azp` to be listed (or absent), the same app binding
  FastAPI and the Next.js middleware apply; demo-trial tokens are unaffected.
  No write tools; no `kb_*` corpus tools (operator journal/P&L
  stays on the checkout-only radon-kb stdio server); no service tokens.
  JWKS lookups are capped at `MAX_JWKS_INFLIGHT` (4) concurrent verifications;
  a caller past the cap gets a retryable `503 authentication unavailable`
  rather than queueing, and a kid that fails verification is negatively cached
  for `JWKS_NEGATIVE_TTL_SECONDS` so a bad token cannot drive repeated
  upstream fetches. Only a PyJWT-class signature failure is a VERDICT that
  gets negatively cached; a JWKS upstream outage (timeout/5xx) returns a
  retryable `503 authentication temporarily unavailable` and leaves the kid
  re-probeable, with refetches rate-limited per kid by
  `JWKS_REFRESH_COOLDOWN_SECONDS` (`scripts/mcp_hosted/auth.py`, R-606,
  398c8636). A kid already present in the cached key set is served without
  taking the refresh gate, so a slow or contended JWKS refresh cannot stall
  verification of tokens signed by an already-known key.
  With PyJWT 2.15, both hosted MCP and FastAPI clients explicitly set
  `cooldown_duration=0`: Radon's per-kid bounds own refresh throttling.
  The library's global cooldown must not deny a newly rotated Clerk key
  after another kid's fetch; negative caches, concurrency caps and timeout
  controls remain in place.
  Neither client sets `cache_keys`: it installs a non-expiring `lru_cache` in
  front of `get_signing_key`, which would keep honouring a signing key the
  operator has removed from the JWKS for the life of the worker. Revocation
  takes effect when the expiring key-set cache lapses
  (`scripts/tests/test_jwks_revocation_cache.py`).
- **Env**: `CLERK_JWKS_URL` / `CLERK_ISSUER` / `ALLOWED_USER_IDS` from
  `/etc/radon/mcp.env`, a stripped file `deploy.sh:write_mcp_env` (and
  `setup-vps.sh`) derives from `/etc/radon/env` on every deploy; the unit
  never loads the full secret set and runs with `/etc/radon/env`
  inaccessible. Optional overrides `RADON_MCP_{HOST,PORT,SITE_BASE,EDGE_BASE,APP_BASE,DEMO_BASE}`
  `RADON_MCP_ALLOWED_HOSTS` (comma list; default
  `app.radon.run,app.radon.run:*,mcp.radon.run,mcp.radon.run:*,127.0.0.1:*,localhost:*`
  — the SDK's DNS-rebinding protection 421s any Host not on it), and
  `RADON_MCP_ALLOWED_ORIGINS` (default
  `https://app.radon.run,https://mcp.radon.run`) are copied through when
  present in `/etc/radon/env`.
- **First enable** (install-units only auto-enables new timers):
  `sudo systemctl enable --now radon-mcp.service`, then
  `curl -s -X POST https://app.radon.run/mcp -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`.
- **Dedicated host `mcp.radon.run`**: Vercel A record to the same VPS as
  `app.radon.run`. Caddy site block proxies only `/mcp*` (and `/` rewritten
  to `/mcp`) to `127.0.0.1:8334` — no Next.js, no FastAPI. The published
  consumer URL remains `https://app.radon.run/mcp` until TLS on the dedicated
  host is verified.

## MenthorQ Playwright session refresh

When MenthorQ's session cookie rotates, the headless Playwright run will fail. To re-establish the session:

- On radon-app as `radon`: run `python3.13 scripts/cta_sync_service.py --interactive` inside the app container via `radon-app-runtime` (see cloud/CLAUDE.md § Runtime planes); Playwright opens a VNC-visible Chrome for the one-time MFA approval. Session persists to a named volume.

## Security

- **Turso auth token** — single shared token between laptop and Hetzner. Rotate via `turso db tokens create radon-joemccann`. Update both `.env` files.
- **Caddy admin API** — listens on localhost only. The canonical source is `/home/radon/radon/cloud/caddy/Caddyfile`; apply changes through the reviewed control-plane path, not a legacy `~/radon-cloud/caddy` checkout.
- **media.radon.run** — public reads, no upload endpoint. If you ever gate access, swap the `file_server` block for `auth_request` calling Clerk-issued JWTs.

## DB backup & restore (DUR-13)

The Turso `journal` table is the canonical trade store; the JSON mirrors
in `data/` are frequently stale and are NOT a disaster-recovery story.
Nightly full-database dumps are the recovery story for the whole DB.
Portfolio snapshot **history** older than ~30d is additionally cold-archived
to **Backblaze B2** (see Portfolio archive below) so the hot Turso table stays
bounded.

### Architecture

| Piece | Where | What |
|---|---|---|
| `radon-db-backup.timer` | VPS | Nightly **09:00 UTC** (after archive 05:40 + retention 08:10), `Persistent=true` |
| `radon-db-backup.service` | VPS | Oneshot, `User=radon`, `TimeoutStartSec=19500` (7,500s lock wait plus 12,000s work budget) |
| `radon-cloud/scripts/db_backup.py` / monorepo `cloud/scripts/db_backup.py` | VPS | Iterates `sqlite_master` — the ENTIRE DB, no hand-picked table list, so new migration tables are captured automatically. Paged `SELECT`s (500 rows/page). Emits portable SQL (schema + INSERTs), gzip'd to `/home/radon/radon-cloud/backups/db/radon-<UTC>.sql.gz`. Prunes dumps older than `RETENTION_DAYS` (2) in-script, and only those present in B2 once the off-box leg has run (R-445). |
| `service_health` heartbeat | row `db-backup` | Written on EVERY run — `ok` with `{size_bytes, duration_secs, tables, rows, pruned}` detail, `error` with the failure summary. 48h freshness window. |
| `com.radon.db-backup-pull` | laptop launchd | Daily rsync of dump dir over Tailscale into `data/db_backups/` (no `--delete`). |

A deployment quiesces an in-flight backup before changing its code. If the
backup was present in the deployment's active-unit snapshot, recovery starts
it asynchronously after restoring the application and timers. Only
`radon-db-backup.service` has this replay exception; dormant backups and all
other oneshots remain untouched. Repeated recovery does not start another
dump once restoration is recorded. A rejected start submission prevents the
restore marker from being committed and can be retried. Once systemd accepts
the job, later dump or off-box failures remain backup-health failures without
rolling back the application. A fresh `db-backup` heartbeat still requires the
real dump and off-box work to finish; restarting the unit does not mark it
healthy.

A dump that reconnects after a lost Hrana stream resumes after the last
emitted rowid in a **new read transaction** (`dump_database` in
[`db_backup.py`](../cloud/scripts/db_backup.py)). It avoids replaying an
emitted page, but it is not a single point-in-time snapshot across that
reconnection. A successful dump or scratch integrity check does not prove
cross-table consistency. Review the backup journal for `transient turso
stream error` and reconcile trade identities and dependent rows before
choosing it for recovery. Use the platform recovery path below when a
specific transaction boundary is required, after checking its availability.

### Restore runbook

**Symptom and prerequisites:** use this procedure for lost/corrupt database
state or to inspect a candidate backup. Retain the original dump and incident
logs, identify the last known-good data boundary, and use a host with gzip,
sqlite3, sufficient private scratch space, and authorized recovery access.
Scratch diagnosis is local only. A URL swap affects every reader and writer
using that database, including schedulers and the API's subprocesses.
Before activation, coordinate a maintenance window, quiesce those writers,
and preserve the old configuration and any recoverable post-backup rows.
Do not restart IB Gateway as part of database recovery.

**1. Scratch restore (verify a dump / inspect old data)** — plain sqlite3,
no Turso involved:

```bash
(
  set -eu
  umask 077
  dump="data/db_backups/radon-<stamp>.sql.gz"
  restore_dir="$(mktemp -d "${TMPDIR:-/tmp}/radon-restore.XXXXXX")"
  gzip -t "$dump"
  gzip -dc "$dump" > "$restore_dir/dump.sql"
  sqlite3 -bail "$restore_dir/restore.db" < "$restore_dir/dump.sql"
  sqlite3 -bail "$restore_dir/restore.db" "PRAGMA integrity_check; SELECT COUNT(*) FROM journal; SELECT COUNT(*) FROM service_health;"
  printf 'Scratch restore: %s/restore.db\n' "$restore_dir"
)
```

Run the scratch drill after changes to the backup format.
Every invocation allocates a fresh private directory. Stop on a gzip or SQL
error, an integrity result other than `ok`, missing expected tables, or
unexplained differences in journal identities, amounts, or related records.
Row counts alone are insufficient. Keep the printed scratch path for the
comparison; do not import a second dump over an existing scratch database.

**2. Full restore to a NEW Turso DB + URL swap** (DB lost/corrupted):

```bash
turso auth login                                   # CLI: /opt/homebrew/bin/turso (laptop)
turso db create radon-restore-$(date +%Y%m%d)
gunzip -c data/db_backups/radon-<stamp>.sql.gz | turso db shell radon-restore-<date>
turso db tokens create radon-restore-<date>
turso db show radon-restore-<date> --url
```

Validate the new database before repointing any process. The production
runtime reads `/etc/radon/env`; follow the [environment
contract](monorepo-cloud-migration.md#production-env-contract-after-cutover)
for its permissions and compatibility path. Update the paired
`TURSO_DB_URL` and `TURSO_AUTH_TOKEN` in the actual configuration of every
participating host and process, including laptop root `.env` and `web/.env`
when used. Resolve any stored Turso values under the [encrypted credential
store contract](operations.md#encrypted-credential-store-profile-credentials-tab)
before restarting: stored values override the API environment, and the
Credentials tab refuses a different database host. Never print tokens or
assume that editing the compatibility file switches all consumers.

Resume the app through the [deployment and recovery
contract](../cloud/CLAUDE.md#deployment-contract), retaining its exact-SHA
and health gates. Verify the restored schema, journal reconciliation,
effective database identity of each consumer, application health, and a
fresh successful writer heartbeat before ending maintenance. Do not
repoint by editing the old database in place.

**Stop, rollback, escalation:** stop if the target identity, schema, writer
quiescence, or reconciliation cannot be proved. Before writes resume,
rollback means restoring the saved URL/token configuration and credential
store selection, then repeating the app health checks. After writes resume,
preserve both databases and reconcile new activity before any reversal;
blindly swapping back can lose trades. Escalate unresolved data differences
to the operator through the [incident runbook](incident-runbook.md), keeping
writers quiesced and secrets out of logs and reports.

**3. Partial-table surgery** (bad rows written to one table — the
2026-05-14 MagicMock incident wrote garbage contracts to the prod
`journal` and recovery was manual row surgery):

```bash
# Restore the last-good dump into a scratch DB (step 1), then diff:
sqlite3 -readonly "<scratch-path>/restore.db" "SELECT ib_exec_id FROM journal"
# Delete only the poisoned rows from prod via get_db(), keyed on ib_exec_id
# (or INSERT the good rows back). NEVER DROP/replace the prod table wholesale —
# retain unrelated rows and quiesce affected writers before applying repairs.
```

**4. Platform PITR (Turso Point-in-Time Recovery)**

```bash
turso auth login          # browser OAuth once
turso plan show           # org plan + quotas (not `turso org show`)
turso db list             # radon / radon-demo
turso db show radon
```

Verify the current account's recovery entitlement and retained timestamps
before selecting this path. Historical plan names, quotas and storage sizes
are not recovery evidence. Stop if the requested timestamp is unavailable.

Restore creates a **new** database (does not rewrite live in place):

```bash
turso db create radon-pitr-$(date +%Y%m%d) \
  --from-db radon \
  --timestamp 2026-07-12T16:00:00Z
turso db tokens create radon-pitr-$(date +%Y%m%d)
turso db show radon-pitr-$(date +%Y%m%d) --url
```

Then inspect read-only or swap `TURSO_DB_URL` / `TURSO_AUTH_TOKEN` like full-restore step 2. Docs: [PITR](https://docs.turso.tech/features/point-in-time-recovery).

The recoverable boundary is the timestamp and content actually verified in
the selected restore, not the length of the platform's retention window.
Retain logical dumps and off-box copies even when platform recovery is
available; portfolio and media archives cover only their respective data.

## Portfolio archive + snapshot retention (R1 / R2)

### Nightly schedule (do not overlap on Turso writes)

| Piece | When (UTC) | What |
|---|---|---|
| `radon-portfolio-archive.timer` | **05:40** | Cold-archive `portfolio_snapshots` older than 30d → local monthly `jsonl.gz` → **Backblaze B2** upload → DELETE from Turso. Heartbeat: `portfolio-archive`. `TimeoutStartSec=7200`. |
| `radon-db-retention.timer` | **08:10** | Keep-latest prune on append-only scan tables (gex/vcg/scanner/…), and delete `account_margin_samples` older than `MARGIN_SAMPLES_KEEP_DAYS` in [`scripts/db/retention.py`](../scripts/db/retention.py). A sample cited by `position_capital_observations` stays, as does a sample inside `MARGIN_SAMPLES_BRACKET_WINDOW_S` of a fill that no VALID observation covers. Never touches journal or portfolio. Heartbeat: `db-retention`. |
| `radon-db-backup.timer` | **09:00** | Full Turso dump after archive + retention. |
| `radon-media-backup.timer` | **10:15** | Mirror `media.radon.run` tree (`/home/radon/radon-cloud/media`) → B2 prefix `media/`. Heartbeat: `media-backup`. `TimeoutStartSec=3600`. |
| `radon-research-asset-archive.timer` | **03:40** daily | Research `assets/` and cached `downloads/` → **Backblaze B2** `research/assets/` and `research/downloads/`, HEAD-confirm, then prune local copies past the 30-day hot window (downloads identical to an asset go at once; files unfinished MarketDesk or research work references stay at any age, and a failed reference lookup prunes nothing). Readers fetch pruned assets back from B2. Heartbeat: `research-asset-archive` (48h). `TimeoutStartSec=10800`. Runbook: [operations](operations.md#research-asset-archive). |

## Subscription tokens (agent CLIs)

`radon-subscription-tokens.timer` fires every 30 minutes (explicit UTC, `Persistent=true`, `RandomizedDelaySec=60`). Its secret-free host client submits and polls a bounded refresh job on the private model gateway. The managed gateway owns native credential probes, refresh, restoration, provider grants and pinned CLIs; it reaches only the provider-scoped slots through the separate subscription-vault broker, never the store master key. The existing `subscription-tokens` health row, safe re-authentication prompts and original refresh-lock/run budgets remain authoritative. Runbook: [subscription-tokens.md](subscription-tokens.md).

---

## Disk cleanup (weekly)

2026-08-27: the watchdog `root-disk-usage` check paged P1 at 98% of the 75G
root filesystem (1.7 GiB free). Nothing on the box pruned the per-SHA
`ghcr.io/joemccann/radon-{node,python}` image pairs (~5.8G per deploy), and
`deploy.sh`'s best-effort `cleanup_staged_release_path` had leaked seven
`stage.`/`backup.` worktrees under `/home/radon/.radon-releases` going back to
Jul 11. `radon-disk-cleanup` automates the manual reclaim.

| Piece | Where | What |
|---|---|---|
| `radon-disk-cleanup.timer` | VPS | Weekly sweep **Sun 03:20 UTC** plus an hourly **:50 UTC** headroom guard, `RandomizedDelaySec=300`, no `Persistent=` (R-369). The sweep slot is clear of portfolio-archive (05:40), db-retention (08:10) and db-backup (09:00). Every timer firing outside Sunday 03:00-03:44 UTC is the guard: it exits at once while free space on `/` is at or above `HEADROOM_THRESHOLD_BYTES` (12 GiB: ~8.3G model admission plus ~3.4G of next-release layers), never waits on a deploy, and otherwise runs every category. A manual `systemctl start` is always the full sweep. |
| `radon-disk-cleanup.service` | VPS | Oneshot, `User=root` (root-only container engines + journald vacuum), `TimeoutStartSec=900`. Runs the control-plane copy at `/usr/local/lib/radon/disk_cleanup.py` under `python3 -I`, never the radon-writable checkout. |
| `cloud/scripts/disk_cleanup.py` | VPS | Five categories: `app-images` (delegated to `radon-app-runtime prune-locked` with the job's held deploy lock as stdin, on whichever engine the runtime uses), `dangling-images` (`image prune -f` on podman and docker when installed), leaked release worktrees, npm/pip caches, journald, `rotated-logs` (numbered logrotate rotations such as `syslog.2.gz` older than 7 days, only in root-owned directories under `/var/log`, never `/var/log/journal`). `--deploy-locked` is the guard `deploy.sh`'s supervisor runs through `radon-app-runtime reclaim-locked` with its held deploy lock as stdin, after `prune-locked <sha>` and before the inner deploy; it skips `app-images`. Never touches `/var/lib/radon/media` or any DB/data tree. |

### Demo mirror (`radon-demo-mirror.timer`)

| Piece | Where | What |
|---|---|---|
| `radon-demo-mirror.timer` | VPS | Daily **21:45 UTC** plus a **23:30 UTC** retry slot, weekends included, `Persistent=true`. A weekday-only schedule aged demo snapshots past the regime routes' 48h budget every weekend, and a pass a deploy SIGTERMed was never re-run. |
| `radon-demo-mirror.service` | VPS | Oneshot: `migrate.py --demo`, then `demo_seed.py` (re-anchors the synthetic book's expiries to the run date; refuses any non `radon-demo` URL), then `mirror_market_snapshots_to_demo.js`. Heartbeat: `demo-mirror` (26h). Contract: [`demo-environment.md`](demo-environment.md). |
| `service_health` heartbeat | row `disk-cleanup` | Written on every run that reclaims (the weekly sweep always does; a guard that finds headroom writes nothing) — `ok` with per-category bytes plus free-space before/after, `error` naming the failing categories. A run that ends below `HEADROOM_THRESHOLD_BYTES` reports `headroom` as a failed category, which the watchdog error bucket pages; the `--deploy-locked` run records the shortfall as `headroom_short` instead, because model disk admission gates the deploy next. 8-day freshness window. |

Retention constants (`cloud/scripts/disk_cleanup.py`):

- App images: no constant here. The keep-set is the runtime's
  [app image prune](operations.md#app-image-prune) (green lines 1 and 2, journal
  SHAs, any image a running container uses).
- `RELEASE_MAX_AGE_DAYS = 3` — removes `stage.<sha>.XXXXXX` / `backup.<sha>.XXXXXX`
  worktrees older than that, then drops their stale `.git/worktrees/<name>`
  records by filesystem op (root never runs `git` inside a repo the radon
  account can configure).
- `JOURNAL_VACUUM_SIZE = "200M"`.
- `ROTATED_LOG_MAX_AGE_DAYS = 7`, `MAX_ROTATED_LOGS = 500`.
- `HEADROOM_THRESHOLD_BYTES = 12 GiB` — the guard and deploy reclaim trigger, and the post-run headroom check.

Never touched: the running `ghcr.io/gnzsnz/ib-gateway` and
`willfarrell/autoheal` images, `/home/radon/radon` (the live tree),
`~/.cache/{ms-playwright,huggingface,fastembed,radon-wheels}`, and
`/home/radon/radon-cloud/backups` — DB backup retention is `db_backup.py`'s
`RETENTION_DAYS = 2` (operator call 2026-10-31; was 7, and 30 before 2026-08-29) and changing it is an operator policy call.

A category that finds nothing is a normal run. A category that RAISES flips
the heartbeat to `error` but does not fail the unit: a wedged docker daemon
must not also park the timer.

Both units are **control-plane**, so `install-units` skips them by design and
the root `bootstrap-control-plane.sh` run is what installs them and clears
their `config/installed-units.sha256` entries.

### radon-api keep-alive (pending unit install)

`radon-api.service`'s base `ExecStart` carries `--timeout-keep-alive 75` (PR #965) to match the `radon-app-runtime` container launch that production actually runs. `config/installed-units.sha256` pins the new hash so `install-units` promotes it; core units never take a `unit-mismatch` allowlist ack (`test_rel138_dropin_supervision_and_drift.py`).

### CREDIT spread (`radon-credit-spread.timer`)

Daily `21:45 UTC` (`RandomizedDelaySec=300`), oneshot
`scripts/fetch_credit_spread.py`. IB daily closes for HYG + SPX, then UW, then
Robinhood (HYG only, when configured), then Yahoo. Both units share IB client IDs 56/69 and therefore serialize on `flock -w <peer budget> -E 75 /run/lock/radon-ib-history-5669.lock`: the 21:45/21:55 gap is not a mutex once `RandomizedDelaySec=300` applies to both. The lock loser exits 75 (`SuccessExitStatus=75`) and defers to its next slot instead of entering `failed` (R-127).
Heartbeat `credit-spread`. Installed by the deploy's `install-units` verb
from `installed-units.sha256` (units on `auto-sync-units.txt`). Spec:
[`indicators/credit.md`](indicators/credit.md).

### IEI/HYG ratio (`radon-iei-hyg.timer`)

Daily `21:55 UTC` (`RandomizedDelaySec=300`), oneshot
`scripts/fetch_iei_hyg.py`. IB daily closes for IEI + HYG (SMART) and the ICE
dollar index (`DX`, NYBOT), then UW (IEI/HYG, regular-session rows only), then
Robinhood (IEI/HYG only, when configured), then Yahoo (`DX-Y.NYB` for DXY).
Serialized against `radon-credit-spread` on the
shared IB client IDs (see above). Heartbeat `iei-hyg`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/iei-hyg.md`](indicators/iei-hyg.md).

### CREDIT/VIX (`radon-credit-vix.timer`)

Daily `22:25 UTC` (`RandomizedDelaySec=300`), oneshot
`scripts/fetch_credit_vix.py`. SHY + HYG via the iei-hyg equity cascade
(IB Stock → Robinhood → UW → Yahoo). VIX via IB `Index('VIX','CBOE')` →
Cboe CDN → Yahoo `^VIX` (never the equity cascade). Serialized against
`radon-credit-spread` and `radon-iei-hyg` on the shared IB client IDs 56/69
(see above). Heartbeat `credit-vix`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/credit-vix.md`](indicators/credit-vix.md).

### TRIN (`radon-trin.timer`)

Every 5 minutes `Mon..Fri 13:02-21:57 UTC` (2 min offset from
`radon-breadth` so the two IB snapshot jobs never collide), oneshot
`scripts/fetch_trin.py`, `TimeoutStartSec=240`. During RTH (ET, calendar-gated
at runtime, `/health` auth-gated) it snapshots IB `TRIN-NYSE` plus `AD-NYSE` /
`VOL-NYSE` into Turso `trin_samples`; hourly bars and MA(10) are derived at
read time. The StockCharts `$TRIN` daily series (`trin_daily`) is scraped
only when the last closed session is missing from the cache (R-121: it used to
scrape on all 108 cycles a day for at most one new row); every run heartbeats,
so off-hours runs are heartbeat-only.
Heartbeat `trin`. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec: [`indicators/trin.md`](indicators/trin.md).

### DIV YIELD (`radon-divyield.timer`)

Daily `22:40 UTC` (`RandomizedDelaySec=300`, offset from `radon-yield-curve`'s
22:30 pass so the day's `y10` row lands first), oneshot
`scripts/fetch_divyield.py`, `TimeoutStartSec=2100`. Percent of S&P 500
constituents whose trailing-12M dividend yield exceeds the 10Y Treasury yield:
constituents from the github-datasets CSV (Wikipedia parse API, then the
`index_constituents` cache/seed chain as fallbacks), per-ticker trailing yields
from Yahoo v8 charts (6 workers), `y10` read from Turso `yield_curve_history`.
Rows in `divyield_history` (monthly pre-cutover rows are a survivorship-biased
approximation, `approximate=1`). Weekend runs are unchanged-day heartbeats.
Heartbeat `div-yield`. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec: [`indicators/divyield.md`](indicators/divyield.md).

### MA RATIO (`radon-ma-ratio.timer`)

Daily `16:20 America/New_York` (`RandomizedDelaySec=300`, twenty minutes
after the close across DST, clear of the other SPX constituent sweeps),
oneshot `scripts/ma_ratio_scan.py`, `TimeoutStartSec=2100`.
Percent of S&P 500 members whose close is strictly above their own 50-day
SMA, over the percent strictly above their own 200-day SMA (the StockCharts
`$SPXA50R:$SPXA200R` construction, computed from constituent closes, never
a vendor series). Member closes ride the shared Turso `price_history_daily`
store via `bpi_scan.ensure_member_history`. Weekend and holiday runs are
unchanged-data heartbeats. Heartbeat `ma-ratio`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/ma-ratio.md`](indicators/ma-ratio.md).

### RSI OVERSOLD (`radon-rsi-oversold.timer`)

Daily `16:40 America/New_York` (`RandomizedDelaySec=300`, twenty minutes
behind `radon-ma-ratio`'s 16:20 pass so the shared SPX member-close store is
already fresh), oneshot `scripts/rsi_oversold_scan.py`,
`TimeoutStartSec=2100`. Percent of current S&P 500 members whose own
14-day Wilder RSI closed strictly below 30. Member closes ride the
shared Turso `price_history_daily` store via
`bpi_scan.ensure_member_history`. The 10% line is an oversold-cluster
threshold (level condition only). Weekend and holiday runs are
unchanged-data heartbeats. Heartbeat `rsi-oversold`. Installed by the
deploy's `install-units` verb from `installed-units.sha256`. Spec:
[`indicators/rsi-oversold.md`](indicators/rsi-oversold.md).

### CALM STREAK (`radon-calm-streak.timer`)

Daily `02:40 UTC` and `14:30 UTC` (`RandomizedDelaySec=120`), oneshot
`scripts/fetch_calm_streak.py`, `TimeoutStartSec=300`. Pulls Cboe's official
`_SPX.json` daily OHLC history with a conditional GET. The GET sends
`Referer: https://www.cboe.com/` and keeps User-Agent `radon/2.0`, because
Cloudflare 403s that JSON when Referer is absent. Counts consecutive
completed sessions whose `(high - low) / prior close` stays at or under 1%,
and writes `calm_streak_history` (only new sessions; an empty table backfills
from 1985) plus the `calm-streak` snapshot. The regeneration time of the Cboe
file is not published, so the evening slot and the morning slot (after the
observed ~13:02 UTC regeneration) both run; unchanged runs are 304
heartbeats. Heartbeat `calm-streak`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/calm-streak.md`](indicators/calm-streak.md).

### SPX breadth (`radon-record-high-breadth.timer`)

Post-close TradingView comparison on the app host. Cadence and the OAuth store are the [operations timer row](operations.md). The 18:15 ET pass warns on a one-session gap. The 20:15 ET pass fails if that session is still incomplete. Formula and source gaps are [source parity](indicators/record-high-breadth-source-parity.md). This unit does not install account credentials.

### ASK-BID imbalance (`radon-imbalance.timer`)

Post-close TradingView USI comparison on the app host. Cadence and the OAuth store are the [operations timer row](operations.md). Formula, units (`trade_count`, verified), BATD parity, and unverified universe/session/tick-rule coverage are [the indicator spec](indicators/imbalance.md). This unit does not install account credentials. Missing ASK or BID is a gap, never a zero. Share-volume siblings `USI:VOL.ASK.US` / `USI:BAVD.US` are unused.

### BOUNCE SETUP (`radon-bounce-setup.timer`)

`Mon..Fri 21:10 UTC` (`RandomizedDelaySec=120`, `Persistent=true`), oneshot
`scripts/bounce_setup_scanner.py --preset largecaps` on the venv python,
`RADON_UW_CALLER=bounce-setup`, `TimeoutStartSec=900`. Stage 1 ranks the
universe from Turso `price_history_daily` (no UW calls); stage 2 reads UW
fixed-strike put vol and 25-delta skew for the 30 most stretched names.
Writes `data/bounce_setup.json` plus the `scan_snapshots` row for service
`bounce-setup`. A UW budget block or coverage failure records a degraded
`bounce-setup` heartbeat and keeps the last good cache. Heartbeat
`bounce-setup` (74h window: Friday's run covers the weekend). Installed by
the deploy's `install-units` verb from `installed-units.sha256`. Spec:
[`bounce-setup.md`](bounce-setup.md).

### QUANT SLEEVE (`radon-quant-targets.timer`, `radon-quant-execute.timer`)

`radon-quant-targets.timer` runs `scripts/quant_run.py --scheduled` Mon..Fri
16:25 America/New_York: for every key in `RADON_QUANT_STRATEGIES` it reads
Turso closes (IB backfill when thin or stale), persists `quant_targets` with
`notional = weight x RADON_QUANT_SLEEVE_PCT x net liquidation`, and heartbeats
`quant-targets` (74h window). `radon-quant-execute.timer` runs
`scripts/quant_execute.py --scheduled` Mon..Fri 09:35 America/New_York: it
trades only a `rebalance_today` session, once, through `ib_place_order.py`
with `orderRef quant:<strategy>`, and only when `RADON_QUANT_EXECUTE=1`;
otherwise it logs the plan. Heartbeat `quant-execute` (74h, IB-dependent).
Spec and env contract: `docs/quant-strategies.md` §8. Installed by
`install-units` from the manifest like every other unit pair.

### HY AD (`radon-hyad.timer`)

`Tue..Sat 11:00 UTC` (`RandomizedDelaySec=300`), oneshot `scripts/fetch_hyad.py`,
`TimeoutStartSec=300`. High yield corporate bond cumulative advance-decline line
from FINRA TRACE end-of-day market breadth (public dynarep reporting endpoint,
UA `radon/2.0`, self-minted double-submit XSRF pair): HY column summed over
CORP + CORP_144A, rolling 10-day window each run (self-healing over bond-market
holidays), cumulative line and 21/50-day MAs derived at payload build, SPX
overlay joined from `credit_spread_history`. Rows in `hyad_history` (2018+).
Heartbeat `hy-ad`. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec: [`indicators/hyad.md`](indicators/hyad.md).

### HH LEV (`radon-hhlev.timer`)

Daily `18:20 UTC` (`RandomizedDelaySec=300`, after FRED mirrors the noon-ET
Z.1 release), oneshot `scripts/fetch_hhlev.py`, `TimeoutStartSec=300`. US
household leverage: Z.1 household liabilities as a percent of net worth
(`TLBSHNO`/`TNWBSHNO`) from the keyless FRED fredgraph CSV (UA must be
`radon/2.0 (+https://radon.run)`; the bare token is reset by FRED's edge),
keyed FRED API fallback via `FRED_API_KEY`. Quarterly source (~10 week lag,
releases Mar/Jun/Sep/Dec); the daily run re-upserts the full revised series
into `hhlev_history` and heartbeats `hhlev` regardless. Installed by the
deploy's `install-units` verb from `installed-units.sha256`. Spec:
[`indicators/hhlev.md`](indicators/hhlev.md).

### VIX P/C (`radon-vix-pc.timer`)

Every 5 minutes 09:00-16:55 ET Mon-Fri, plus daily `02:00 UTC` for the final
row (`RandomizedDelaySec=120`), oneshot `scripts/fetch_vix_pc.py`,
`TimeoutStartSec=300`. Five-session cumulative VIX put/call ratio from
Unusual Whales `GET /api/stock/VIX/options-volume?limit=500`, which serves the
in-progress session row intraday (verified 2026-11-11 15:54 ET). IB has no
historical VIX put versus call volume split. 02:00 UTC is after the 16:00 ET
close year-round. Runs every calendar day; weekend and holiday runs are
unchanged-data heartbeats that keep `vix-pc` inside its 26h window. A UW
failure re-serves the cached payload as `stale_source` with an `error`
heartbeat. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec: [`indicators/vix-pc.md`](indicators/vix-pc.md).

### VIX TS (`radon-vixts.timer`)

Every 5 minutes 09:00-16:55 ET Mon-Fri plus daily `16:01 ET` (13:01 PT),
no randomized delay, oneshot `scripts/fetch_vixts.py`,
`TimeoutStartSec=300`. VIX / VIX3M term-structure ratio: below 1.00 the curve
is in contango, above it is in backwardation. Three Cboe CDN files
(`VIX_History.csv`, `VIX3M_History.csv`, `SPX_History.csv`) pulled through the
shared `CboeClient` with per-file `If-Modified-Since`; when all three return
304 the run reuses the cached payload and refreshes only the snapshot and
heartbeat. The official session row lands on the first fire after Cboe
stamps it (VIX ~01:50 UTC, VIX3M ~22:00 UTC). Every run also builds a provisional current-session row from one live source for all inputs (IB pool daily bars when `/health` is not non-authenticated, else Cboe 15-minute delayed quotes, `scripts/utils/index_live.py`) and writes it only to the small `vixts:live` snapshot, which the API appends with a `provisional` marker when it is newer than the official `data_date`. An unchanged-source live tick heartbeats without rewriting the official snapshot unless it is over 12h old. Runs every calendar day; weekend and holiday runs are 304
heartbeats that keep `vixts` inside its 26h window. Single-source, so a
plausibility guard raises rather than latching `ok` over a truncated or
implausible series. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec: [`indicators/vixts.md`](indicators/vixts.md).

### VIX-COR (`radon-vixcor.timer`)

Every 5 minutes 09:00-15:55 ET Mon-Fri plus daily `02:35 UTC` (after
`radon-cor` at 02:20), no randomized delay, oneshot `scripts/fetch_vixcor.py`,
`TimeoutStartSec=300`. The 02:35 run joins Cboe `VIX_History.csv` with Turso
`cor_history.cor3m` into the official `vixcor` snapshot. Every run also reads
live VIX and COR3M through `scripts/utils/index_live.py` (IB pool daily bars,
else Cboe 15-minute delayed quotes) and, when that session is the next one
after the official `as_of`, writes the recomputed 20-session reading only to
the small `vixcor:live` snapshot, which `/api/vixcor` appends with a
`provisional` marker. An unchanged-source tick heartbeats without rewriting the
official snapshot unless it is over 12h old. Intraday slots stop at 15:55 so
none is expected to carry the official close. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/vixcor.md`](indicators/vixcor.md).

### Panic Proxy (`radon-panic-index.timer`)

Every 5 minutes 09:00-16:55 ET Mon-Fri, plus `16:01 ET` (13:01 PT) and
`13:15 UTC` daily, no randomized delay, oneshot
`scripts/fetch_panic_index.py`, `TimeoutStartSec=300`. Equal-weight mean of
252-session z-scores of Cboe VIX, VVIX, VIX/VIX3M and SKEW. This is Radon's
reconstruction of the four inputs Goldman names for its Panic Index; it is
not the Goldman index and is not scaled to match it. Four Cboe CDN files
pulled through the shared `CboeClient` with per-file `If-Modified-Since`;
when all four return 304 the run restates the cached payload and refreshes
only the snapshot and heartbeat. UW 25d skew is an overlay only. Every run also builds a provisional current-session row from one live source for all inputs (IB pool daily bars when `/health` is not non-authenticated, else Cboe 15-minute delayed quotes, `scripts/utils/index_live.py`) and writes it only to the small `panic-index:live` snapshot, which the API appends with a `provisional` marker when it is newer than the official `data_date`. An unchanged-source live tick heartbeats without rewriting the official snapshot unless it is over 12h old. The live row never alerts and carries no 25d overlay. 13:15 is kept pending a three-session VVIX/SKEW append
measurement (only 2026-09-18 was observable at spec time: VIX/VIX3M 01:51,
VVIX 12:01, SKEW 21:01, last row still 09/17). Runs every calendar day;
weekend and holiday runs are 304 heartbeats that keep `panic-index` inside
its 26h window. Installed by the deploy's `install-units` verb from
`installed-units.sha256`. Spec:
[`indicators/panic-index.md`](indicators/panic-index.md). First production
run after merge must use `--no-alert`.

### DISPERSION (`radon-dispersion.timer`)

Daily `22:20 UTC`, with a `23:20 UTC` recovery if a deploy killed the first run (`RandomizedDelaySec=120`), oneshot `scripts/fetch_dispersion.py`,
`TimeoutStartSec=900`. VIX close, the 95th-minus-5th percentile spread of daily
single-stock returns across the S&P 500 seed, and the same spread across the 11
Select Sector SPDRs, each rolled to a 60-session mean and z-scored over the full
sample since 2017. IB daily `TRADES` bars for every symbol (`IBClient` auto client
id, `asyncio.gather` under 8 slots, `1 M` incremental / `10 Y` `--backfill`), then
Yahoo for whatever IB left empty (spark batches of 20 incrementally, per-symbol
chart on backfill); UW is skipped so the 515-symbol sweep never spends the shared
daily cap. Only raw per-session rows land in `dispersion_history`; the means and
z-scores are rebuilt from every stored row each run. 22:20 clears the EST close
and sits between iv-spread 22:15 and yield-curve 22:30. Runs every calendar day;
weekend and holiday runs find no new completed session, make no IB or Yahoo
requests, and refresh only the snapshot + heartbeat that keep `dispersion` inside
its 26h window. The 23:20 slot does the same when 22:20 already wrote the session. An empty VIX or a thin cross-section re-serves the stored series
as `stale_source` with an `error` heartbeat and exits non-zero; a gap wider than
the incremental window raises and asks for `--backfill`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/dispersion.md`](indicators/dispersion.md).

### Liquid Compute GPU index (`radon-liquidcompute.timer`)

Daily `07:30 UTC` (`RandomizedDelaySec=300`), oneshot
`python -m scripts.ai_cycle.liquidcompute --record`, `TimeoutStartSec=180`.
Fetches the public homepage GPU index ticker
(`GET https://liquidcompute.com/api/market/ticker`), identifies as Radon,
and backs off on non-200. Host-tagged rows land in Turso/SQLite
`liquidcompute_index` (`source=liquidcompute`, `series_id` = index id,
`date`/`vintage` = publisher `asOf`, `unit=usd_per_gpu_per_hr`), idempotent
on `(source, series_id, asOf)`. Compute pane `C5` on `/regime/llm`. Third
venue versus the rental book; methodology opaque until licensed. Never
spliced onto gpurentalprices or Silicon Data. robots.txt Disallows `/api/`
but the public homepage loads this ticker; do not scrape `/auth/` or
`/ingest/`. Heartbeat `liquidcompute`. Enable:
`systemctl enable --now radon-liquidcompute.timer`. The same source is also
collected by `radon-ai-cycle.timer`.

### Knowledge golden eval (`radon-knowledge-eval.timer`)

Nightly `06:00 UTC` (`RandomizedDelaySec=300`), oneshot
`.venv/bin/python scripts/knowledge/eval_golden.py --mode all --baseline scripts/knowledge/golden_eval_baseline.json --write-results /var/lib/radon/knowledge-eval`,
`TimeoutStartSec=1800`. Scores hybrid / vector / keyword against the draft
v2 golden set. A hit@5 or MRR drop past 0.03 fails the unit so the existing
watchdog pages. **Not enabled.** The repo now has an initial live baseline
at `scripts/knowledge/golden_eval_baseline.json` (`placeholder: false`).
`enable_services` skips both units on every setup and does not read that file.
Keep the `not-installed:` drift ack until a human reviews the draft set
(`scripts/knowledge/golden_set.json` `draft: true`). The ack reason is that
review.
After that review:

```
install -d -o radon -g radon /var/lib/radon/knowledge-eval
.venv/bin/python scripts/knowledge/eval_golden.py --mode all \
  --write-baseline scripts/knowledge/golden_eval_baseline.json
# then enable the timer; do not enable before a human reviews the draft set
systemctl enable --now radon-knowledge-eval.timer
```

Contract: [`knowledge-embeddings.md`](knowledge-embeddings.md).

### SLM tagger monitor (`radon-slm-tagger-monitor.timer`)

Unwired. The newsfeed SLM tagger rung failed every gate, so the gateway
refuses `slm-tagger` and `RADON_SLM_TAGGER_MODE` is ignored. Tagging uses
the model ladder. The monitor oneshot and sidecar unit files remain until
a follow-up deletion; `enable_services` still skips them. Do not enable
either unit or treat a monitor page as a live tagging incident. Spec:
[`ml/newsfeed-slm-tagger.md`](ml/newsfeed-slm-tagger.md).

For `config-drift`, inspect `journalctl -u radon-drift-audit` for the actual
findings. An `error` heartbeat can report detected configuration differences
with a successful database write. The obsolete Flex hotfix
`radon-flex-pull.service.d/write-performance-data.conf` should be archived
outside systemd's unit directories once the canonical base unit supplies the
same data-directory write grant and journal/portfolio read-only restrictions.
Do not recreate that drop-in. After reconciling configuration, run
`systemctl daemon-reload` and `systemctl start radon-drift-audit.service` to
publish a fresh audit verdict. The audit reads `cloud/config/drift-allowlist.conf`
from the GitHub main-tip blob, not the host checkout, so an acknowledgment
takes effect only once it is merged; an unreadable blob suppresses nothing.
Checkout artifacts the audit compares are read only as regular files of at
most 1 MiB through a non-blocking `O_NOFOLLOW` open; a checkout entry that
is anything else is reported as a missing repo artifact (`repo-missing:*`)
instead of stalling the audit to its 180s deadline.
On the broker it also compares `/usr/local/sbin/radon-ib-gateway-credential`
(the IB Gateway password writer) against `cloud/scripts/radon-ib-gateway-credential.py`
(drift id `file-mismatch:ib-gateway-credential`); app-role hosts report it as
`role-skipped:ib-gateway-credential`.

### MSR (`radon-msr.timer`)

Daily `03:00 UTC` (`RandomizedDelaySec=300`), oneshot `scripts/fetch_msr.py`,
`TimeoutStartSec=900`. Move Surprise Ratio for SPX, NDX and RUT: absolute
1-day % move over the prior close's VIX, VXN or RVX. SPX, VIX, VXN and RVX
come from the Cboe CDN through the shared `CboeClient` with per-file
`If-Modified-Since`. NDX and RUT closes live in the shared
`price_history_daily` table: IB first every cycle, then Cboe (RUT only), then
Yahoo as last resort; the first run seeds back to 2009-09-11, which is why the
timeout is 900s. 03:00 clears Cboe's last row (RUT, ~21:31 ET) in both DST
regimes. Runs every calendar day; weekend and holiday runs are 304 heartbeats
that keep `msr` inside its 26h window. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/msr.md`](indicators/msr.md).

### Model catalog (`radon-model-catalog.timer`)

Daily `03:10 UTC` (`RandomizedDelaySec=300`), oneshot
`scripts/refresh_model_catalog.py`, `TimeoutStartSec=300`. Picks ONE frontier
chat model per LLM provider whose subscription grant is present on the host
(the Claude Max grant in `~/.claude/.credentials.json` and the SuperGrok grant
in `~/.grok/auth.json`, both kept live by `radon-subscription-tokens`; OpenAI
is never polled, because the ChatGPT grant cannot list models and prepaid keys
are never read) by listing that
provider's own models endpoint and applying a deterministic filter, sort, head:
dated snapshots lose to the undated alias they pin, cheap and preview tiers and
non-chat modalities are dropped, and versions are compared as floats so
`grok-4.20` reads as 4.2 rather than beating `grok-4.6`. A provider with no key
is skipped silently, so the chat model picker lists exactly what this
deployment can call. A provider that errors, times out or rate-limits keeps its
existing row (seeded from Turso, JSON cache second); a run that resolves no
provider at all writes only the heartbeat, so a bad poll never blanks a good
catalog. Any carried-forward keyed provider makes that heartbeat `error`
(`class: provider_carry_forward`, naming the providers), a crash before the
write leaves an `error` row (`class: cycle_failed`) and exit 1, each provider
poll has its own 60s wall-clock budget and the Anthropic cursor walk is capped
at 10 pages, so the 26h alarm reports content staleness rather than an `ok`
with today's `finished_at` (R-455/R-456/R-458). Per-provider operator overrides
(`ANTHROPIC_MODEL`, `OPENAI_MODEL`, `XAI_MODEL` / `GROK_MODEL` — the same
variables `web/lib/llm/provider.ts` reads) win over discovery, so a bad
heuristic is recoverable without a deploy. Rows in `llm_model_catalog`, payload
in `scan_snapshots`, heartbeat `model-catalog`, JSON fallback
`data/llm_models.json`. A key added to `/etc/radon/env` only becomes visible to
the picker after `systemctl restart radon-nextjs` — `write_web_env()` rewrites
`web/.env` on every deploy with `NEXT_PUBLIC_*` only, so provider keys must
live in the unit env, never in `web/.env` on the host. Installed by the
deploy's `install-units` verb from `installed-units.sha256`.

### IV RANK (`radon-ivrank.timer`)

Every 5 min 09:00-16:55 ET Mon-Fri (in-progress session bar) plus daily
`22:10 UTC` final (`RandomizedDelaySec=120`), oneshot
`scripts/fetch_ivrank.py`. SPY 30-day implied vol from IB
(`OPTION_IMPLIED_VOLATILITY` daily bars, health-gated), UW iv-rank fallback,
ranked over the trailing 252 sessions. Heartbeat `ivrank`. Installed by the
deploy's `install-units` verb from `installed-units.sha256`. Spec:
[`indicators/ivrank.md`](indicators/ivrank.md).

### IV SPREAD (`radon-iv-spread.timer`)

Every 5 minutes 09:00-16:55 ET Mon-Fri (the in-progress session bar), plus
daily `22:15 UTC` (final restatement) and a `23:15 UTC` recovery slot
(`RandomizedDelaySec=120`), oneshot `scripts/fetch_iv_spread.py`. A gateway
that is not authenticated is re-probed for up to 180s before the cache
fallback (`GATEWAY_RECHECK_DELAYS_S`). NDX and SPX 30-day implied vol from IB
(`OPTION_IMPLIED_VOLATILITY` daily bars on both index legs, health-gated),
spread in volatility points against its full stored history. IB is the only
feed: an IB outage re-serves the cached payload as `stale_source` with an
`error` heartbeat. Heartbeat `iv-spread`. Installed by the deploy's
`install-units` verb from `installed-units.sha256`. Spec:
[`indicators/iv-spread.md`](indicators/iv-spread.md).

### Market calendar (`radon-market-calendar.timer`)

Weekly `Sun 22:00 UTC` (`RandomizedDelaySec=120`, `Persistent=true`),
oneshot `scripts/fetch_market_calendar.py`, the same script
`POST /market-calendar/refresh` runs. Pulls SPY `liquidHours` from IB (about
six days ahead) and merges it into `data/market_calendar.json`, the cache
the relay and `market_state()` read, so the coming week's holidays and
early closes land before Monday. A row with hours outside 09:30-16:00 ET
is ignored on write and on read, and the static calendar decides that date.
IB is the only source; an unauthenticated
Gateway exits 1 and the cache keeps its last days. Heartbeat
`market-calendar` (8-day window, `requires_ib`), written by the route path
too. Installed and enabled by the
deploy's `install-units` verb from `installed-units.sha256`.

### Flex sFTP pull (`radon-flex-pull.timer`)

Install dependency: IBKR-hosted sFTP, not Flex Web Service. Full recipe:
[`flex-sftp-setup.md`](flex-sftp-setup.md).

`Tue..Sat 07:30 ET` plus `08:30 ET` empty-dir retry. Oneshot
`scripts/flex_sftp_pull.py`, `TimeoutStartSec=900` (script self-limits at
`SWEEP_BUDGET_S=780` with newest-first ordering and SIGTERM unwind; must stay
under the 07:30→08:30 ET gap). A budget stop after at least one ingest
heartbeats `flex-pull` `ok` with `class=budget` and leaves the rest for the
08:30 retry. A stop with nothing ingested heartbeats `error`. Gets run in one sFTP
session (`pull_gpg_batch`, `SFTP_TIMEOUT_SECS=90`) so a per-file SSH storm
does not reset kex on the tail. The effective
`ssh_config` is validated before
connecting: global directives above the first `Host` block count toward the
alias (first-match-wins), and `Include` / `Match` — which pull in
configuration the validator cannot see — fail closed
(`validate_ssh_config`). Heartbeats `flex-pull` (the delivery signal)
and, from the Activity branch of `flex_delivery_ingest`, `cash-flow-sync`
(`ok` when `cash_flow_sync --from-file` succeeds or an already-applied
statement is re-pulled, `error` with the exit code when it fails; a
duplicate-only run is a stale-remote `error` on `flex-pull` only when the
newest statement period is more than `MAX_DELIVERY_LAG_DAYS` (1) behind the
last session AND an empty remote is not expected for the date, R-389 + R-448;
never on `cash-flow-sync`; once any file heartbeats `error`, later `ok`
heartbeats in the same run are suppressed, so the row reports the batch's
worst outcome, REL-210). Transient sFTP GET failures (`kex_exchange_identification`, connection reset, connection timed out; `_is_transient_sftp_get`) record `class=sftp_transient` and do not fail the run only when a strictly newer statement from the same account and query was applied or confirmed duplicate in this sweep. Missing or unparseable delivery dates are not suppressed. A reset on a different query is not covered. Host-key, decrypt, and ingest rejects remain fail-closed. Failures name the affected query/account keys in the final error heartbeat, including on repeated runs.

**Budget exhaustion visibility (REL-257/R-678).** The script tracks consecutive budget-exhausted runs that still made progress (ingested at least one file). After `BUDGET_DEGRADED_THRESHOLD` (2) consecutive such runs, the heartbeat class escalates from `budget` to `budget_degraded` and the state becomes `degraded`, making repeated budget pressure visible and pageable. The counter persists in `.flex_budget_state.json` in the inbox and resets on a complete (non-budget) run or a budget run with zero progress.

**TWR gap healing on budget (REL-289/R-679).** `heal_twr_coverage_gaps` now runs for all Activity statements processed *before* budget exhaustion, not only on complete runs. The deadline bounds the heal runtime. This ensures TWR coverage gaps from delivered statements are healed even when the sweep hits its wall-clock budget.

A TWR build that returns `degraded` / `unavailable` after the cash-flow persist is not an ingest failure (perf-twr owns that page), page 5a2eb828, 2026-09-16. After the ingest, `heal_twr_coverage_gaps` replays delivered Activity statements for stored NAV sessions with no `twr_subperiods` row (`TWR_GAP_LOOKBACK` 45 days before the newest statement), oldest-first through `build_and_persist(from_file=...)` only, never the cash or journal writers, inside the same sweep budget. The `ok` row notes `twr_gap_healed`, `twr_gap_unhealed`, or `twr_gap_unhealable` (no delivered statement; that session and later ones stay unchained, never zero-filled). Runbook `flex-pull-twr-gap`. Stripped env
`/var/lib/radon/flex-secrets/env` (no `TWS_PASSWORD`). Units on
`auto-sync-units.txt`.

Queries: `1442520` SOD (NAV + cash + transfers), `1422766` EOD (trades).
Period Last Business Day, XML, PGP. Empty `outgoing` through 2026-08-31 is
ok skip; from 2026-09-01 empty is error. Miss does not SendRequest.

Same-day blotter is Gateway `journal_sync`. This timer is T+1 recon.

### TWR performance builder (`radon-perf-twr.timer`)

`Tue..Sat 07:30 ET` (`RandomizedDelaySec=300`), oneshot
`scripts/perf_twr_builder.py`, heartbeat via the `performance_snapshots`
mirror. Rebuilds the `/performance` payload: NAV + external flows → TWR.

**Run the morning AFTER a session, never the same evening.** IBKR Flex serves
through its last *finalized* statement date. Measured 2026-08-17: a live Flex
pull at 20:57 ET Monday still returned NAV through Friday 08-14, and a
statement generated Sunday 08-16 came back with `toDate="20260814"`. The unit
originally ran `Mon..Fri 20:45 ET` and could only ever republish the previous
session. `Tue..Sat` covers all five sessions — Tuesday picks up Monday,
Saturday picks up Friday and carries the correct NAV across the weekend.

`/performance` is therefore always **T+1**: on Monday it shows Friday. One
session behind is inside `NAV_STALENESS_BUDGET_SESSIONS: 2`, so the page
correctly renders no amber warning.

**Both units must be in `cloud/config/installed-units.sha256`** or the install
step silently skips them. They were absent until 2026-08-17, so the timer was
never installed on the VPS (`systemctl is-enabled` → `not-found`) and nothing
rebuilt the payload on a schedule at all; the only refreshes came from the
page's own SWR trigger.

**A Flex outage must not blank the page.** NAV resolves `flex` (only with
`--sendrequest`) → the fresher of the disk cache and Turso (a tie stays on
disk; "disk then Turso" served an 18-day-old cache after the sFTP ingest had
mirrored newer NAV into Turso, 2026-09-02). Flows come from a statement
already in hand (the file ingest, or the NAV fetch this run) with no
`IB_FLEX_TOKEN` required, then degrade `flex → turso external_flows` via
`load_flows_from_turso()`. Before that fallback existed, one `fetch_flex_xml`
exception produced `FlowSet.failed`, which suppresses TWR, Max DD, Sharpe and
the equity curve — so the page flipped between +90.81% and `--` depending on
whether the last run happened to reach Flex. Flows for closed sessions are
settled facts and are safe to reserve from the mirror. An **empty** mirror is
still `FAILED`: absence of evidence is not a verified zero, and inventing a
zero flow set is what produced the +951% TWR.

A weekday mirror must not clip Turso NAV to a lagging `covered_through` and
overwrite a newer published tape. Newer NAV stays on the series; sessions
past coverage are skipped, not chained as implicit zeros. `persist_payload`
refuses an incoming `nav_as_of` older than the tape already on disk.

Flex codes seen on this path: `1001` (statement not generatable right now),
`1018` (the only real rate limit), `1019` (generation in progress),
`1025` (too many failed attempts — a lockout earned by repeated failures).

### Backblaze B2 dependency (production required)

Off-box store for cold portfolio history. **Not** Cloudflare R2 (account billing/R2 enablement blocked). Uses S3-compatible API via `boto3`.

| | |
|---|---|
| Provider | [Backblaze B2](https://secure.backblaze.com) |
| Bucket | `radon-archive` (private) |
| Object prefix | `portfolio_snapshots/` (monthly `YYYY-MM.jsonl.gz`) |
| Local mirror | `/home/radon/radon-cloud/archive/portfolio_snapshots/` |
| Script | `scripts/archive_portfolio_snapshots.py` |
| Unit | `radon-portfolio-archive.service` — **fails closed** if B2 env is unset |
| Env contract | root `.env.example`, `cloud/.env.example`, `cloud/config/required-env.txt` |
| VPS secrets | `/etc/radon/env` only (root:radon, mode 0640). `/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files in that directory. |

Required vars (all five keys + region; endpoint must include `https://`):

```bash
RADON_ARCHIVE_S3_ENDPOINT=https://s3.us-west-004.backblazeb2.com
RADON_ARCHIVE_S3_BUCKET=radon-archive
RADON_ARCHIVE_S3_ACCESS_KEY_ID=...
RADON_ARCHIVE_S3_SECRET_ACCESS_KEY=...
RADON_ARCHIVE_S3_REGION=us-west-004
RADON_ARCHIVE_S3_PREFIX=portfolio_snapshots/
```

Smoke: `python3 scripts/archive_portfolio_snapshots.py --dry-run` must print `"s3_configured": true` when env is loaded.

Research evidence in this bucket is a separate job. Its prefix and the meaning of an ok heartbeat are in [Research evidence archive](operations.md#research-evidence-archive).

Export streams keyset pages into monthly partitions (bounded `batch_size` in-flight
payloads, never the full fat table). Each chunk is stream-merged into the existing
month gzip, so a one-day update does not resident the partition. Crash-safe order
is always archive + verify + B2 upload, then `delete_portfolio_snapshots_before`.

**Catch-up DELETE only** (archive already on disk + B2 — e.g. unit OOM’d during
the Turso prune phase):

```bash
python3 scripts/archive_portfolio_snapshots.py --delete-only
```

Skips re-export/upload; only runs the batched payload-free DELETE for rows older
than the retention cutoff. Do not use unless partitions for those months are
already verified off-box.

### Recovering cold portfolio history from B2

```bash
# list (needs AWS CLI or B2 S3-compatible client with the same endpoint/keys)
aws --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" s3 ls "s3://${RADON_ARCHIVE_S3_BUCKET}/portfolio_snapshots/"
# download a month
aws --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" s3 cp \
  "s3://${RADON_ARCHIVE_S3_BUCKET}/portfolio_snapshots/2026-06.jsonl.gz" /tmp/
gunzip -c /tmp/2026-06.jsonl.gz | head
```

## Media backup (media.radon.run → B2)

Nightly off-box mirror of the newsfeed staging tree. The protected publisher independently copies approved leaves into Caddy’s served tree for `media.radon.run`; restores return to staging and pass through publication.

| | |
|---|---|
| Local root | `/var/lib/radon/media` staging (`~/radon-cloud/media` compatibility symlink); the publisher copies approved leaves into Caddy’s `/var/lib/radon-public/media` |
| Object store | Same Backblaze B2 bucket as portfolio archive (`radon-archive`) |
| Object prefix | `media/` (override with `RADON_MEDIA_BACKUP_PREFIX`) |
| Script | `cloud/scripts/media_backup.py` |
| Unit | `radon-media-backup.service` + `.timer` (**10:15 UTC**, after db-backup) |
| Heartbeat | `service_health` row `media-backup` (48h freshness window) |
| Credentials | Reuses `RADON_ARCHIVE_S3_*`; optional full override via `RADON_MEDIA_BACKUP_S3_*` |
| Fail-closed | Missing credentials → unit exit 1 + `error` heartbeat (never silent green) |

```bash
# smoke (no upload): credentials must still be present in env
python3 cloud/scripts/media_backup.py --dry-run
# list remote
aws --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" s3 ls "s3://${RADON_ARCHIVE_S3_BUCKET}/media/"
# restore one file
aws --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" s3 cp \
  "s3://${RADON_ARCHIVE_S3_BUCKET}/media/<file>.png" /tmp/
# full restore into a staging dir
aws --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" s3 sync \
  "s3://${RADON_ARCHIVE_S3_BUCKET}/media/" /tmp/media-restore/
```

Enable on VPS. The CI deploy never installs unit files -- copy them as root
first (and bump `cloud/config/installed-units.sha256` in the matching commit):

```bash
sudo install -m 0644 /home/radon/radon/cloud/services/radon-media-backup.service \
  /home/radon/radon/cloud/services/radon-media-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now radon-media-backup.timer
sudo systemctl start radon-media-backup.service   # optional immediate run
journalctl -u radon-media-backup -n 50 --no-pager
```

## Equibles (`EQUIBLES_API_KEY` — production required)

Five oneshot timers pull the Equibles REST surface. All of them construct
`EquiblesClient` (`scripts/clients/equibles_client.py`), which raises
`EquiblesAuthError` at construction when `EQUIBLES_API_KEY` is unset or
rejected. No IB dependency; the Equibles API is the only source.

| Unit | When (UTC) | Script | Heartbeat | Freshness window |
|---|---|---|---|---|
| `radon-equibles-short-crowding.timer` | daily **09:30** | `scripts/fetch_equibles_short_crowding.py` | `equibles-short-crowding` | 26h |
| `radon-equibles-13f.timer` | **Mon 09:45** | `scripts/fetch_equibles_smart_money_13f.py` | `equibles-13f` | 8d |
| `radon-equibles-filings.timer` | daily **10:00** | `scripts/fetch_equibles_filing_forensics.py` | `equibles-filing-forensics` | 26h |
| `radon-equibles-ats.timer` | **Tue 09:15** | `scripts/fetch_equibles_ats_venue_share.py` | `equibles-ats-venue-share` | 8d |
| `radon-equibles-cot.timer` | **Sat 01:00** | `scripts/fetch_equibles_cot_positioning.py` | `equibles-cot-positioning` | 8d |

Windows are registered in `scripts/watchdog/services.py` and
`web/lib/serviceHealthWindows.ts`. All five are in the watchdog's
`freshness` + `error` alert buckets.

| | |
|---|---|
| Provider | [Equibles](https://api.equibles.com/v1) — Bearer key |
| Allowance | Pro plan 100,000 requests/day, shared REST + MCP, resets 00:00 UTC. Every paginated page bills separately, so `max_pages` is bounded in the client. |
| Env contract | root `.env.example`, `cloud/.env.example`, `cloud/config/required-env.txt` |
| VPS secrets | `/etc/radon/env` (`EnvironmentFile=` on every unit) |
| Ticker scope | `fetch_equibles_smart_money_13f.py` and `fetch_equibles_filing_forensics.py` read the Turso `watchlist` table. A ticker off the watchlist has no row, and both API routes serve `missing: true` for it. `fetch_equibles_ats_venue_share.py` walks portfolio, then watchlist, then Nasdaq-100, Russell 2000, S&P 500. |
| Tables | `equibles_13f_snapshots` (the route's only read), `equibles_13f_holders` (write-only depth), `equibles_filing_forensics`, `equibles_short_interest` + `equibles_squeeze_scores`, `equibles_ats_venue_share`, `cot_positioning` |
| Demo mirror | `equibles_13f_snapshots` + `equibles_filing_forensics` are mirrored per ticker by `scripts/db/mirror_market_snapshots_to_demo.js`. `equibles_13f_holders` is not — nothing reads it. |

**Fail-closed:** `EQUIBLES_API_KEY` is in
`cloud/config/required-env.txt`, so `cloud/scripts/check-env.py` gates the
deploy preflight on it and a host without the key fails the deploy instead of
shipping five units that die on every fire. The key was added to that contract
on 2026-08-25, taken back out on 2026-08-26, and restored the same day by
PR #104. A second guard sits per producer. All five build their Equibles client
inside the block that owns health reporting, so a construction failure, a
rejected key, an exhausted allowance, and an empty watchlist each leave an
`error` heartbeat before the process exits. The preflight catches an unset key
at deploy time; that heartbeat catches a key the API rejects later. Until
2026-08-25 the construction sat outside that block and the oneshots died
writing no `service_health` row at all.

Read-only operator checks on the VPS:

```bash
# is the key present (name only, never the value)
sudo grep -c '^EQUIBLES_API_KEY=' /etc/radon/env
# has any Equibles timer ever succeeded
systemctl list-timers 'radon-equibles-*' --all --no-pager
for u in short-crowding 13f filings ats cot; do
  systemctl show "radon-equibles-$u.service" \
    -p Result -p ExecMainStatus -p ActiveEnterTimestamp --no-pager
done
journalctl -u radon-equibles-13f -u radon-equibles-filings -n 100 --no-pager
```

Heartbeat rows (a row that never appears is the failure mode above):

```sql
SELECT service, state, finished_at FROM service_health
WHERE service LIKE 'equibles-%' ORDER BY finished_at DESC;
```

## Spool evaluation timer

`radon-spool-eval.timer` is installed and enabled. The unit is daily at 06:20 UTC. It writes results under `/var/lib/radon/spool-eval` and starts loopback llama.cpp only for the run. The drift allowlist no longer marks these units `not-installed`; `installed-units.sha256` records the installed hashes. `radon-nextjs` mounts the results directory read-only. Setup, limits, and disable steps are in `docs/spool-eval.md`.

## Retired: beta.radon.run (2026-08-20)

The staging clone was never finished. Repo copies of `deploy/beta/`, the
Caddy `beta.radon.run` site, and `cloud/config/sudoers.d/radon-beta` are
gone. Host leftovers were removed on 2026-10-11: the `radon-beta-*` units,
`/home/radon/radon-beta`, and the 4G beta swapfile. The drift audit no longer
carves out `radon-beta*`. A reappearing unit or sudoers fragment is
`config-drift`. `unit_is_excluded` in `cloud/scripts/deploy-root-helper.sh`
still matches `radon-beta-*`, so the next deploy does not stop that unit.
`radon unit` refuses the name, and stack stop, start, and restart skip it.
The control socket allows no actions on it. Do not recreate.
`cloud/tests/test_beta_sunset.py` pins the drift half.

Host swap is `/swapfile` (2G, `/etc/fstab`), provisioned by
`setup-vps.sh:ensure_swapfile`. The app host has 7.6G RAM and ran ~150M of
swap, so 2G is headroom, not working set.

Operator-only remnants outside the host: DNS A for `beta.radon.run`, the
Clerk satellite, and the Turso DB `radon-beta`.

## Known gaps

| # | Item | Owner |
|---|------|-------|
| 1 | ~~Nightly retention sweep on snapshot tables~~ | **Done** — `radon-portfolio-archive` + `radon-db-retention` |
| 2 | ~~restic backup of `radon_media` volume to B2~~ | **Done** — `radon-media-backup` (boto3/S3 to B2 prefix `media/`, 2026-07-13); restic not required at solo-operator scale |
| 3 | ~~systemd timer for `oi_changes` (currently on-demand only)~~ | **Done** — `radon-oi-changes.timer` 3x/RTH day (14/17/20 UTC Mon-Fri) via `run_oi_changes_refresh.sh` |
| 4 | ~~Vercel Edge replica for a public read-only dashboard~~ | **Resolved** — public product surface is `demo.radon.run` (synthetic data, separate Turso); marketing site `radon.run` on Vercel. No Edge replica of **prod** Turso (PII / account figures). See `docs/demo-environment.md`. |
| 5 | ~~Verify Turso plan PITR~~ | **Verified 2026-07-13** — org Pro, **90d PITR**; `turso plan show` (not `org show`) |
| 6 | ~~Off-box portfolio archive (`RADON_ARCHIVE_S3_*`)~~ | **Done** — Backblaze B2 `radon-archive` (2026-07-13) |
| 7 | Continuous journal-gap SLI | **Done** — `journal-gap-sli` monitor handler (5m) |

## DB backup off-box copy (B2 `db_backups/`)

Closes the single-copy risk in "DB backup & restore" above: until 2026-08-27
the only copy of the nightly Turso dumps lived on the VPS root filesystem
(`/home/radon/radon-cloud/backups/db`, 13G and growing ~55%/month at
`RETENTION_DAYS = 30`), on the same 75G disk that hit 98% that night.
`scripts/db_backup_pull.sh` is a manual laptop-initiated rsync pull, not an
automated off-box push, and is not a backup strategy.

| Piece | Value |
|---|---|
| Owner | `cloud/scripts/db_backup.py` — the SAME oneshot that writes the dump. No new systemd unit, no new `service_health` row. |
| Unit | Unchanged `radon-db-backup.service` + `.timer` (09:00 UTC). `TimeoutStartSec=19500` already covers dump + upload. |
| Target | S3-compatible API to the existing B2 bucket `radon-archive`, prefix **`db_backups/`** (never collides with `portfolio_snapshots/` or `media/`). |
| Credentials | `RADON_ARCHIVE_S3_*` from `/etc/radon/env` (already required-env). Optional per-field overrides `RADON_DB_BACKUP_S3_{ENDPOINT,BUCKET,ACCESS_KEY_ID,SECRET_ACCESS_KEY,REGION}` and `RADON_DB_BACKUP_PREFIX`, same shape as `RADON_MEDIA_BACKUP_S3_*`. |
| Local retention | `RETENTION_DAYS = 2` since 2026-10-31 (7 from 2026-08-29, 30 at cutover), operator policy; B2 is the archive. The off-box leg runs BEFORE the local prune and a dump past the window is unlinked only when it is present in B2 (already listed, or uploaded and size-confirmed tonight); a failed or budget-deferred upload keeps the local copy, so a red `db-backup` row is also a disk-growth signal. Without any B2 config the prune is age-only. |
| Remote retention | `REMOTE_RETENTION_DAYS = 365`. Off-boxing only the local window would buy nothing; a year of nightly dumps is ~190 GB in B2 at current sizes. |
| Transport bound | Multipart at 64 MB chunks, 4 threads, botocore `connect_timeout=30` / `read_timeout=300` / 3 attempts, plus a `UPLOAD_BUDGET_SECS = 3600` wall-clock ceiling. |
| Heartbeat | Existing `db-backup` row, extended detail: `offbox_bucket`, `offbox_prefix`, `offbox_uploaded`, `offbox_bytes_uploaded`, `offbox_deferred`, `offbox_remote_pruned`, and `offbox_error`. Summary gains `; b2 <uploaded>/<planned> (<bytes> B), deferred N, remote pruned N`. |

### Fail-degraded, deliberately

`media_backup.py` fails **closed** — no credentials, unit fails, nothing
written. `db_backup.py` is the opposite by design and says so in its
docstring: the local gzip is the critical path and the upload is not. A
wedged, misconfigured, or credential-less B2 never deletes, truncates, or
skips the on-box dump. The run still writes the file, then reports the
upload failure to the journal and flips the `db-backup` heartbeat to
`error` (exit 1). A red `db-backup` row therefore means "check whether the
dump or only the upload failed" — `offbox_error` in the detail distinguishes
them, and `size_bytes` is still populated when the dump itself was fine.

### Idempotent, resumable, and the first-run backfill

Each run lists `db_backups/` once and uploads only dumps that are absent
remotely or present at a different size. Uploads run **newest first**, so
tonight's dump always goes before any backfill of the older window.

The first run after deploy therefore backfills the whole local retention
window (~30 dumps, ~13 GB) rather than only that night's file. If the
`UPLOAD_BUDGET_SECS` ceiling is reached the remainder is reported as
`offbox_deferred` and the next night resumes exactly where this one
stopped — no re-upload of what already landed. Expect the backlog to clear
over the first one to three nights; steady state is one ~530 MB object per
night.

### Verify

```bash
journalctl -u radon-db-backup -n 50 --no-pager | grep ' b2 '
# object listing (from a host with the B2 credentials)
aws s3 ls "s3://radon-archive/db_backups/" --endpoint-url "$RADON_ARCHIVE_S3_ENDPOINT" | tail
```

Restore is unchanged: pull the object, then follow the "Restore runbook"
above against the downloaded `radon-<stamp>.sql.gz`.

A duplicate Flex ingest verifies cash-flow IDs and NAV dates, or journal execution coverage, through bounded Hrana reads before reporting persistence. An applied activity duplicate with all expected cash-flow IDs present can insert missing NAV dates from the saved statement; this retry is not read-only. It never overwrites existing NAV corrections and never replays cash. See the [activity NAV incident diagnosis](incident-runbook.md#flex-pull-activity-nav) and the [ingest implementation](../scripts/flex_delivery_ingest.py). Flex trade IDs that were not stored because individual IB fills already match that contract-day's quantity and gross notional count as covered. A quantity or notional disagreement does not. Missing cash or coverage still unverified after the NAV repair retains the applied claim, returns an error, and requires operator reconciliation; the puller rejects duplicate results without explicit confirmation. A dropped connection or read timeout retries the bounded coverage check once. Only a confirmed duplicate reports persistence and an ok cycle; a second transport failure, a statement error or an exhausted local verification budget remains `coverage_unverified` and fails the pull. The applied claim is retained throughout. This stricter retry policy supersedes the earlier nonfatal `coverage_unread` behavior. It never replays an applied delivery.


## Legacy Flex aggregate cleanup

For the journal reconciliation operator investigating legacy aggregate rows
alongside individual fills, use
[`cleanup_legacy_flex_aggregates.py`](../scripts/cleanup_legacy_flex_aggregates.py)
only after reviewing authoritative execution history. Contract, account,
execution identity, date and gross quantity coverage must prove an exclusive
duplicate; similar quantities across Flex and API execution-ID namespaces do
not prove equivalence. Partial or ambiguous coverage is left for reconciliation.

This is operator-only database maintenance. Before any production run, confirm
the target database, arrange a maintenance window without concurrent journal
writers, retain the affected rows and a fresh backup, and verify that backup
in scratch using the [restore runbook](#restore-runbook). Stop if a recoverable
backup or stable input cannot be established.

1. Inspect `python3.13 -m scripts.cleanup_legacy_flex_aggregates --help` locally;
   help does not connect. Running without `--help` connects to the configured
   database even though it defaults to dry-run.
2. The authorized operator runs the dry-run without `--apply` and reviews
   every proposed deletion against authoritative constituent executions and
   the backup. Stop on unproven identity, overlapping claims, inconsistent
   gross coverage or an unexpected target. Escalate unreconstructable rows
   to journal reconciliation; do not force a metadata repair or replay an
   already-applied Flex delivery.
3. Only after approval, the operator may repeat with `--apply`. It recomputes
   the plan and can delete journal rows; it is not an apply of a saved plan
   and has no built-in rollback. Keep inputs stable between review and apply.
4. Compare remaining constituent rows and lot-matched journal basis with the
   reviewed plan and authoritative history, then repeat the dry-run to check
   that no approved duplicate remains. On an unexpected result, stop further
   maintenance and use the restore runbook's scratch comparison and
   partial-table recovery procedure with the retained rows. Do not overwrite
   unrelated post-backup activity with a blind full restore.

The cleanup's isolated tests own the exact matching behavior; this sequence
supplies the backup, stop and recovery decisions that CLI help cannot prove.

### Rebuild missing gross coverage

For a legacy aggregate whose gross coverage cannot be recovered from journal
rows, the journal reconciliation operator can use
[`rebuild_flex_gross_breakdown.py`](../scripts/rebuild_flex_gross_breakdown.py)
with stable saved execution-level Flex trade statements. This helper does not
call the Flex Web Service or delete rows; it stamps only `gross_fill_breakdown`
when the statements prove the aggregate's recorded totals. Its source and
[isolated tests](../scripts/tests/test_rebuild_flex_gross_breakdown.py) own the
exact matching and refusal rules.

The operator-only target database, maintenance window, retained affected rows
and scratch-verified backup prerequisites above apply to this repair too.
Keep the saved statements unchanged and prevent concurrent journal writers
through review, apply and verification. Stop if the target, input provenance,
exclusive maintenance window or recoverable pre-change rows cannot be verified.

1. Inspect `python3.13 -m scripts.rebuild_flex_gross_breakdown --help` locally;
   help is offline. A normal dry-run with `--xml` connects to the configured
   database, so only the authorized operator may run it against production.
2. Review every planned stamp, refused row and row reported as out of statement period
   against the saved authoritative executions and retained rows. An out-of-period
   row is not evidence of a successful repair. Stop on unexpected coverage,
   identity or totals. Escalate unresolved refusals to journal reconciliation
   rather than forcing metadata or replaying an applied delivery.
3. Only after approving that review, the operator may repeat with `--apply`.
   Each invocation recomputes the plan; it does not apply a saved plan. The plan
   freezes the complete journal snapshot. Apply acquires a write transaction
   before checking that snapshot and refuses any intervening row change,
   insertion or deletion, including competing aggregate claims. Per-row guards
   roll back the entire batch on conflict; rebuild the plan after a refusal. If the
   statements or journal changed, stop and repeat backup and dry-run review.
   The helper commits updates before re-reading them: post-commit verification
   is not rollback, and a verification failure can leave committed changes.
4. Require the reported stamped and verified counts to agree, compare each
   stamped row's dated gross coverage with authoritative executions, and rerun
   the dry-run to confirm approved rows are already stamped. A zero exit code
   alone does not resolve refused or out-of-period rows. On an unexpected result,
   stop further maintenance and reconcile with the retained pre-change rows
   using the [restore runbook](#restore-runbook)'s scratch comparison and
   partial-table recovery. Do not perform a blind full restore over newer
   journal activity; escalate recovery decisions to the database operator.


## Optional responder account units

The separate responder account uses the opt-in unit inventory under
`/etc/radon/grok-responder/installed-units.sha256`. Root preparation validates
the nested `radon-grok-responder.{service,timer}` pair and owns that inventory
before drift audit includes it. An absent inventory preserves the existing
fleet; malformed, unsafe or incomplete opt-in inventory reports drift. The
responder remains unstarted until the explicit handover in
[responder operations](grok-page-responder.md). The
`radon-grok-responder-upgrade.{service,timer}` pair left the inventory on
2026-11-11: the next refresh disables and removes it, and until then drift
audit also accepts the older inventory that lists the complete pair. Rollback
restores the previous timers through the same recorded handover procedure.


### Private model gateway

`radon-model-gateway.service` serves HTTP only through the UID1000 Unix socket
`/run/radon-model-gateway/gateway.sock` (0700 directory, 0600 socket by default).
Management uses a separate `/run/radon-model-control/control.sock`, exposed only
to keeper/catalog jobs and the privileged API. An optional dedicated SSH tunnel
UID/GID may access allowlisted inference via a 0710 directory and 0660 socket;
it receives neither management nor vault access. Application
containers receive only a read-only socket-directory bind; isolated browser
workers retain bridge networks. Host timer jobs use the same private interface.
Provider credentials terminate at the gateway, which has a model-only filtered
environment and no application data, broker grants or secret-store master key.
Its separate encrypted vault broker remains the only persistence-key holder.

The gateway joins startup ordering and normal deploy readiness, stability,
restart and rollback checks. A gateway-only image target preserves the existing
optional CPU Chronos capability without adding Torch to the ordinary API image.
All three exact-release images must pass CI and pre-pull admission. CLI upgrades
remain pinned source changes and immutable image deployments. Model weights and
embedding assets persist only in the private gateway cache.
