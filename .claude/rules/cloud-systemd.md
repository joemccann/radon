---
paths:
  - "cloud/services/**"
  - "cloud/config/{installed-units.sha256,auto-sync-units.txt,drift-allowlist.conf}"
  - "cloud/scripts/setup-vps.sh"
  - "cloud/scripts/{drift_audit,disk_cleanup}.py"
  - "cloud/tests/*{systemd,drift,setup,timer,unit}*"
---

# Units, timers and drift

Moved from `cloud/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `cloud/`.

## VIX model spread schedule

`radon-vix-model-spread.service` and `.timer` are included in setup's
`SERVICE_FILES` and `config/installed-units.sha256`; the normal green deploy
installs them and enables the timer without an operator root install. The
personal-use collector samples every 5 minutes 09:00-16:55 ET Mon-Fri (a
provisional current-session row in the `vix-model-spread:live` snapshot) and
daily at 16:01 ET (13:01 PT), with no randomized delay. Migration 0098, payload/storage and operator-only access
are defined in [the indicator spec](../../docs/indicators/vix-model-spread.md).

## Taiwan and Korea export sampling

`radon-asia-export-lead.service` and `.timer` are included in setup's
`SERVICE_FILES` and `config/installed-units.sha256`; a normal green deploy
installs both and enables the daily 09:40 UTC timer. The collector uses free
official monthly total USD export histories, with attribution, and needs no
additional credentials or operator installation. Migration 0099 creates
`asia_export_lead_history`; the `asia-export-lead` snapshot and heartbeat
share a 26-hour freshness window. Source failures retain the last good
snapshot. See [the indicator specification](../../docs/indicators/exports.md).
The MSCI forward-EPS comparison remains unavailable pending licensed access.

## NYSE common-stock High-Low sampling

`radon-high-low-line.service` and `.timer` are setup-listed and manifest-pinned;
normal deploy installs both and enables daily 00:30 UTC sampling, weekends included,
with a 300-second service deadline. Approved StockCharts `!NEWHINYC`/`!NEWLONYC`
history is fetched with honest `radon/2.0` HTTP, no new credentials. Migration 0101
stores daily and weekly rows; snapshot/health key `high-low-line` has a 26-hour
window. Published fractional readings are preserved, cumulative baseline is zero
before 2003-01-02, and errors preserve the last good snapshot. Source lag is a
payload condition separate from writer health. API use is operator-only; no demo
mirror. Contract: [High-Low Line](../../docs/indicators/high-low.md).

## MarketDesk deferred PDF archive

`radon-marketdesk-pdf.service`, `.timer` and its runtime drop-in are setup-listed
and manifest-pinned. Normal green deployment installs and enables them at
`*:02/5:17`, independently of article publication. The Python container runs
as the application UID with a private research bind and an allowlist limited
to Turso and MarketDesk login, without model, broker or Dropbox grants.
Migration 0103 supplies the durable queue. Migration 0113 resets the live
admission row to 900 seconds and batch 1 so the controller ramps, with a
rolling cap of 400 PDFs per 24 hours (`MARKETDESK_PDF_DAILY_CAP`, 0 off).
Migration 0114 adds a rolling hourly cap (`MARKETDESK_PDF_HOURLY_CAP`, default
12, 0 off) in that same lease, a per-row cooldown after quota, and a halving
recovery toward the floor after a quota signal. Passing rows older than
`MARKETDESK_PDF_MAX_AGE_DAYS` (default 7, 0 off), measured from `published_at`,
retire as `exhausted` / `aged_out`. Preferred-desk and book rows are a higher
claim tier and are not aged out while an ordinary row inside the window is
still pending. Health `oldest_h` uses `published_at`.
Provider quota still doubles
the interval and resets the batch to 1. Deployment
rollback restores the installed unit/drop-in state. See
[archive operations](../../docs/marketdesk-pdf-archive.md).

## Systemd And Drift

`setup-vps.sh` includes the `radon-credit-vix`, `radon-aa-frontier-refresh`, `radon-ai-cycle-backfill`,
`radon-ai-cycle`, `radon-liquidcompute`, `radon-subscription-tokens` and
`radon-panic-index` service/timer pairs in the full-host installation inventory.
Setup installs those pairs and enables only their timers; existing hosts receive
them through the hash-pinned `install-units` path. Historical collection resumes
at 05:30 UTC, the frontier timer updates the fixed Artificial Analysis cohort at
07:00 UTC, current collection runs at 07:15 UTC, and the Liquid Compute public
GPU index ticker runs at 07:30 UTC, each with up to five minutes of jitter. Provider credentials are optional source
entitlements; missing keys leave those measurements unavailable. Collection,
reviewed disclosures and source limits are documented in
[`docs/ai-infrastructure-operations.md`](../../docs/ai-infrastructure-operations.md).
Setup still derives the root-private `/etc/radon/subscription-tokens/env`
before installing units, and each ordinary deploy refreshes it through
`publish-subscription-env` after environment preflight and the job's pinned
control-plane sync. Prestage precedes that sync and skips this publisher.
The timer does not load that file. The gateway container reads the keeper
token from its filtered copy of `/etc/radon/env`. Lifecycle and rollback:
[`docs/subscription-tokens.md`](../../docs/subscription-tokens.md#service-environment-lifecycle).

`radon-subscription-tokens.timer` runs every 30 minutes UTC (`Persistent=true`).
Its oneshot only requests and polls a gateway-owned refresh job. Native probes,
rotation and sealing run inside the gateway image. A dead codex or grok grant
still pages a one-tap login link. Runbook:
[`docs/subscription-tokens.md`](../../docs/subscription-tokens.md).

**Secret-store key units (DS-2026-10-05-05).** Every unit that loads
`radon-secret-store-key` runs through `radon-app-runtime`: `radon-api`, the
control-plane `radon-subscription-vault.service` (base unit and drop-in), and
the `Type=oneshot` drop-ins for `radon-ai-cycle`, `radon-ai-cycle-backfill`
and `radon-aa-frontier-refresh`. Both drop-in gates therefore accept
`Type=simple|notify|oneshot`. `radon-subscription-tokens` stays `User=radon`
with no key. Its `InaccessiblePaths` include the vault socket, and it does not
`Wants=` the broker. `radon-model-gateway` wants the broker and is the process
that mounts `/run/radon-subscription-vault/vault.sock`.
`install-units` never enables a `.service`, so an existing host needs one
`systemctl enable radon-subscription-vault.service` for boot start. Host
cutover (removing the plaintext seed key): `docs/operations.md` "Secret-store
key cutover". Contract: `cloud/tests/test_ds_secret_store_key_units.py`.
The Python image carries integrity-pinned `claude`, `codex`, `grok` and `agy`
(`docker/app/vendor-clis/`). Only `radon-model-gateway` mounts the provider
grant directories, read-write, with `HOME=/home/radon`. Do not mount those
directories into `radon-api` or `radon-research`. Root `prepare_private_dir` pins
every ancestor with `O_NOFOLLOW`, and an unverifiable `id -nG radon` refuses
every key-bearing start. Contract: `cloud/tests/test_secret_jobs_runtime.py`.

`radon-tv-alerts.timer` runs every 5 minutes, 24/7 (`Persistent=false`), and
drains TradingView webhook rows into one digest Pushover per cycle. Caddy bounds
`/api/webhooks/tradingview/*` to TradingView's four sender IPs and a 16KB body.
Spec: [`docs/tradingview-integration.md`](../../docs/tradingview-integration.md).

`setup-vps.sh` also inventories `radon-slm-tagger.service` plus
`radon-slm-tagger-monitor.{service,timer}` so a fresh host has the unit files.
`enable_services` skips all three. The rung is unwired and
`RADON_SLM_TAGGER_MODE` is ignored; do not enable the units. Spec:
[`docs/ml/newsfeed-slm-tagger.md`](../../docs/ml/newsfeed-slm-tagger.md).

`setup-vps.sh` also inventories `radon-knowledge-eval.{service,timer}` so a
fresh host has the unit files. `enable_services` skips both on every setup.
It does not inspect the baseline file. Leave that skip until a human reviews
the draft golden set. The repo ships an initial live baseline in
`scripts/knowledge/golden_eval_baseline.json`; enabling the timer before
that review would page on a draft gate. The unit
writes no `service_health` row (`EXEMPT_UNITS` `gap:`); a failed run pages
via the unit watchdog. Drift ack: `not-installed:radon-knowledge-eval.*`.
Auto-sync stays off. `cloud/tests/test_knowledge_eval_setup.py` pins
the inventory-and-skip. Contract:
[`docs/knowledge-embeddings.md`](../../docs/knowledge-embeddings.md).

`setup-vps.sh` inventories `radon-grok-upgrade.{service,timer}` for exact
rollback and never enables the mutable updater. Successful gateway/client
promotion retires loaded legacy upgrade timers. Model CLI versions come from
the CI-verified immutable gateway image, with version/hash receipts under
`/opt/radon-model-clients`; provider authentication remains in the gateway.
The retired scheduled health rows are removed rather than reporting fake
upgrade success. `cloud/tests/test_grok_upgrade_setup.py` pins retirement.

The optional isolated responder is prepared through
`cloud/scripts/setup-grok-responder-account.sh` from a root-only provision
stage. Nested `services/responder-domain/` units remain outside automatic fleet
installation. Its code bundle is installed root-owned by setup and deploy;
model requests use the inference-only gateway group and fixed managed client
paths. Gateway readiness and pickup checks precede transactional timer
handover. Neither default nor optional setup invokes a vendor installer,
native login, or independent grant probe. The existing keeper timer requests
gateway-owned refresh. Legacy updater bodies remain rollback artifacts,
guarded off once the managed manifest exists. The responder domain no longer
installs the upgrade controller or the `radon-grok-responder-upgrade` pair;
its refresh retires a leftover pair. Migration details remain in
[`docs/grok-page-responder.md`](../../docs/grok-page-responder.md).

DS-2026-10-29-01: the legacy radon-UID `radon-grok-page-responder.{service,timer}`
is not in `installed-units.sha256`, `auto-sync-units.txt` or the `setup-vps.sh`
inventory. No installer removes an installed copy, so the deploy is safe while
it still pages; finalization moves timer ownership. Its committed bodies are
frozen rollback sources (`ROLLBACK_RETAINED` in
`tests/test_unit_install_acknowledgment.py`, `ROLLBACK_RETAINED_UNITS` in
`scripts/drift_audit.py`: present copies are compared, absence is not drift).

`setup-vps.sh` inventories `radon-research-archive.{service,timer}` and
`enable_services` enables the timer: Sunday 04:20 UTC, moves
settled private research `evidence/` to B2 (`research/` prefix), verifies,
then prunes. Its Type=oneshot `runtime-container.conf` drop-in (control
plane) runs it in the Python image with only the private research bind,
since host radon cannot traverse `/var/lib/radon-private`. Heartbeat
`research-archive` (9d). Runbook: `docs/operations.md` "Research evidence
archive".

`setup-vps.sh` inventories `radon-research-asset-archive.{service,timer}`
and `enable_services` enables the timer: daily 03:40 UTC, uploads private
research `assets/` and cached `downloads/` to B2 (`research/assets/`,
`research/downloads/`), HEAD-confirms, then prunes copies past a 30-day hot
window and downloads identical to a confirmed asset. Files unfinished
MarketDesk or research work references are kept at any age; a failed
reference lookup prunes nothing. `read_asset` reads a pruned asset back
from B2. Same drop-in shape as the evidence archive.
Heartbeat `research-asset-archive` (48h). Runbook: `docs/operations.md`
"Research asset archive".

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
longer in the repository. Spec:
[`docs/marketdesk-research.md`](../../docs/marketdesk-research.md).

`setup-vps.sh` inventories `radon-market-calendar.{service,timer}` and
`enable_services` enables the timer; existing hosts get it from the deploy's
`install-units` (new timer, `enable --now`). Weekly `Sun 22:00 UTC`, oneshot
`scripts/fetch_market_calendar.py` (IBKR SPY liquidHours into
`data/market_calendar.json`, the same script `POST /market-calendar/refresh`
runs). Heartbeat `market-calendar` (8d, requires IB).

`setup-vps.sh` inventories `radon-rsi-oversold.{service,timer}` and
`enable_services` enables the timer. Daily 16:40 ET, twenty minutes
after `radon-ma-ratio`. Oneshot `scripts/rsi_oversold_scan.py`,
`TimeoutStartSec=2100`. Heartbeat `rsi-oversold` (26h). Spec:
[`docs/indicators/rsi-oversold.md`](../../docs/indicators/rsi-oversold.md).


Canonical unit files are copied root-owned to `/etc/systemd/system`; they are
not symlinked from the checkout.

Bootstrap installs only the control-plane units. Every other unit
(the timer-owned scans and their timers) is installed by the CI deploy:
after the promote and before `restart-managed`, `deploy.sh` runs
`radon-deploy-root install-units`, which copies each unit whose
`cloud/services/` content hashes to its entry in
`config/installed-units.sha256`, daemon-reloads once, and `enable --now`s
NEW timers only (never a timer-owned `.service`). New indicator pairs such as
`radon-vix-pc.{service,timer}` ship the same way. The manifest digest is the
review gate: editing a unit in `services/` and bumping its hash in the same
commit is the whole procedure -- no root SSH. An edit whose hash is NOT
bumped is left uninstalled (the drift audit then flags it), so the
drift-allowlist acknowledgment (read from the main-tip blob, never the host
checkout) still covers a deliberate pending window;
`tests/test_unit_install_acknowledgment.py` fails CI otherwise. A unit
absent from the manifest is never installed. `install-units` journals what
it promoted under `/var/lib/radon-deploy`; a rollback runs
`radon-deploy-root revert-units` after the checkout restore and before
`recover`, which disables and removes the units the failed release added and
restores the bodies it replaced. `commit-transition` closes the journal.

Allowlisted units (`config/auto-sync-units.txt`) get a second, tighter
publish after a green deploy: `radon-deploy-root sync-scheduled-units`
reads git objects at the GitHub `joemccann/radon` main tip (not the
radon-writable checkout), requires the blob SHA-256 to match the
manifest, installs `0644 root:root`, and `daemon-reload`s. It never
starts, stops, or enables units.

After promote, `deploy.sh` runs `radon-deploy-root refresh-control-plane`
(unit-class diffs only: `services/*` at `0644 root:root`, one
`daemon-reload`). It does not start, stop, or restart Gateway. Privileged
diffs (`scripts/*`, `config/*`) fail closed unless the installed sudoers
grants `refresh-control-plane-privileged`; then preflight warns and the
deploy applies the hashed privileged refresh. The SHA that *adds* that
sudoers verb still needs one `bootstrap-control-plane.sh`. After that
verb is installed, helper/sudoers/polkit edits deploy without root SSH.

The drift audit runs from `/home/radon/radon/cloud` and compares live Caddy,
Compose, systemd, polkit, sudoers, and installed helpers with this source; on
`RADON_HOST_ROLE=app` the Compose and `ib-gateway-control` surfaces are
role-skipped because Gateway runtime surfaces are absent by design there. It
must never read or report `.env*` contents. Checkout artifacts are read
through `_read_repo`: descriptor-relative `O_NOFOLLOW|O_NONBLOCK` opens, then
an `fstat` gate that admits only a regular file of at most
`MAX_REPO_ARTIFACT_BYTES` (1 MiB); anything else is a missing repo artifact
(drift), never a blocking read. There is no beta carve-out: beta
host artifacts were removed 2026-10-11, so a live `radon-beta*` unit or
sudoers fragment is `config-drift` (`tests/test_beta_sunset.py`).

Host swap is `/swapfile` (2G, `/etc/fstab`) from `setup-vps.sh:ensure_swapfile`;
idempotent, refuses a symlinked path. Runbook: `docs/operations.md` "Host swap".

`setup-vps.sh` inventories `radon-control.service` and `enable_services`
enables it: the host control socket the containerised radon-api uses for the
`/admin` Service controls (`/run/radon-control`, bind-mounted by
`radon-app-runtime` into radon-api only; runs `sudo -n /usr/local/bin/radon`
under the existing `radon-ops` grant). Existing hosts get the body through the
`installed-units.sha256` pin; being a `.service` it is never enabled by
`install-units`, so the app host needs one `systemctl enable --now
radon-control.service`. `operator-radon.sh` excludes it from `radon
stop|start|restart`. Contract: `docs/operations.md` "Host control socket".

`radon-health.service` remains runtime-isolated from the trading cascade: no
Gateway `Requires=` or `After=` dependency. Coordinated release restart and
schema validation do not change that zero-shared-fate runtime design.
