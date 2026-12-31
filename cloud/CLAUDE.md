# Radon Cloud

Production infrastructure for Radon lives in the main `radon` monorepo under
`cloud/`. The standalone `radon-cloud` repository and checkout are migration
compatibility only. Application code and production infrastructure must be
tested at one Git SHA.

## Layout

```text
cloud/
  caddy/                     # public edge and reverse proxy
  config/                    # sudoers, polkit, required env contract
  scripts/
    bootstrap-control-plane.sh
    deploy.sh
    deploy-root-helper.sh
    host-firewall.sh         # operator-run ufw rulesets (app/broker), never on deploy
    ib-gateway-control.sh
    setup-vps.sh
  services/                  # canonical systemd units and timers
  tests/                     # cloud configuration and recovery tests
  docker-compose.yml         # production IB Gateway container
```

Rules live here; mechanics, edge cases and incident history live in
[the control-plane doc](../docs/cloud-control-plane.md). Read the linked section
before changing that area.

## Feature schedules and unit contracts

Each unit's schedule, heartbeat and limits are in its spec:
[VIX model spread](../docs/indicators/vix-model-spread.md#production-installation-and-schedule),
[Taiwan and Korea exports](../docs/indicators/exports.md#production-installation-and-schedule),
[High-Low Line](../docs/indicators/high-low.md#production-installation-and-schedule),
[RSI oversold](../docs/indicators/rsi-oversold.md#production-installation-and-schedule),
[SPX breadth](../docs/indicators/record-high-breadth-source-parity.md#production-installation-and-schedule),
[ASK-BID imbalance](../docs/indicators/imbalance.md#production-installation-and-schedule),
[AI infrastructure](../docs/ai-infrastructure-operations.md#production-installation-and-schedule),
[MarketDesk](../docs/marketdesk-research.md#installation-contract) and its
[PDF archive](../docs/marketdesk-pdf-archive.md#installation-contract),
[subscription tokens](../docs/subscription-tokens.md#installation-and-cadence),
[TradingView alerts](../docs/tradingview-integration.md#timer-and-edge-summary),
[research archives](../docs/cloud-control-plane.md#research-archives),
[market calendar](../docs/cloud-control-plane.md#market-calendar).

Do not enable these:

- `radon-slm-tagger.service` and `radon-slm-tagger-monitor.*`: the rung is
  [unwired](../docs/ml/newsfeed-slm-tagger.md#unit-inventory-never-enabled).
- `radon-knowledge-eval.*`: off until a human reviews the
  [draft golden set](../docs/knowledge-embeddings.md#nightly-unit-inventory-never-enabled).
- `radon-grok-upgrade.*` and the legacy `radon-grok-page-responder.*`: frozen
  [rollback artifacts](../docs/grok-page-responder.md#setup-inventory-contract).
- The [UW stream](../docs/uw-rest-governance.md#advanced-collectors-installation-and-admission)
  needs explicit `RADON_UW_STREAM_ENABLED=1`; installing it must not enable it.
- `radon-spool-eval.*` stays off until Joe McCann approves the install.
  `setup-vps.sh` lists the units; the drift allowlist keeps them `not-installed`.
  Schedule and disable steps: [Spool evaluation](../docs/spool-eval.md).

Setup never installs or copies TradingView OAuth or other account credentials.

## Private model gateway

Mechanics: [private model gateway](../docs/cloud-control-plane.md#private-model-gateway).

- `radon-model-gateway.service` is the only production inference and provider
  credential boundary. It serves HTTP only on the private UID1000 socket
  `/run/radon-model-gateway/gateway.sock`. Never add a Caddy or public TCP route.
- The management socket `/run/radon-model-control/control.sock` goes only to the
  gateway, privileged API credential validation and keeper/catalog jobs.
- Only the gateway gets provider grant directories, model API keys and the
  bounded vault socket. It never gets the store master key or application,
  research or broker data. Consumers mount only the inference socket directory,
  read-only, and fail closed rather than loading vendor credentials.
- The dedicated model-only SSH UID never joins group `radon`.
- CLI and model upgrades are pinned source changes through CI. No runtime
  auto-updater, vendor installer or provider login on the host.
- Never discard a pending cutover receipt under
  `/opt/radon-provision/model-gateway-cutover`.

## Runtime Planes

Production is three planes. Do not collapse them.

- **Host plane** (never container): systemd, journald, polkit, sudoers, Caddy,
  Tailscale, Docker engine, `radon-health` on `127.0.0.1:8330`,
  `/usr/local/sbin/radon-deploy-root`, `/usr/local/bin/radon-ib-gateway-control`.
- **Broker plane** (Docker): digest-pinned IB Gateway in
  `cloud/docker-compose.yml`, with a release boundary separate from app images.
- **App plane:** Next.js, FastAPI, relay, monitor, newsfeed and timer-owned
  oneshots. The installed per-unit `runtime-container.conf` decides container
  execution, not the host environment default.

App containers must not own Gateway, Caddy, health or the Docker engine socket.
Do not put `User=radon` on `docker run`. `radon-app-runtime` is the root wrapper;
its `run` is systemd-only. `setup-vps.sh` must install the per-service drop-ins
before `enable_services` and `start_services`: a unit started without its drop-in
hands `radon` the decrypted master key
([planes and drop-ins](../docs/cloud-control-plane.md#planes-and-drop-ins)).

**`radon` is not in group `docker`.** That group is root-equivalent. Gateway
container work goes through root-owned `/usr/local/sbin/radon-docker-gw`: a fixed
verb set against a pinned container, each verb listed in full in
`sudoers.d/radon-ops` with no wildcard
([shim](../docs/cloud-control-plane.md#docker-gateway-shim)).

**Root never acts on a file `radon` can rewrite.** Reading the checkout is a root
escalation. Every rule here follows from that:

- Root installs only git blobs from its own clone,
  `/opt/radon-provision/radon.git`, at a commit reachable from the GitHub `main`
  tip. Never the working tree, the checkout's object store or `origin/main`.
  Unreachable remote or missing commit fails closed (69 / 74). Exact-SHA or
  GitHub-down recovery: [root provision store](../docs/cloud-control-plane.md#root-provision-store).
- Privileged files never move backwards past
  `/opt/radon-provision/control-plane-floor` (exit 76). Edit that record only
  when deliberately pinning an older privileged set
  ([refresh](../docs/cloud-control-plane.md#refresh-installs-git-blobs)).
- The live compose body is `/etc/radon/ib-gateway-compose.yml`, not
  `cloud/docker-compose.yml`. A changed body reaches the broker only through a
  manual reinstall and container recreate, which is one login. Exit 78 from
  `ib-gateway-control.sh` means fix the ownership or mode of the compose or env
  file, not the Gateway ([compose body](../docs/cloud-control-plane.md#installed-compose-body)).
- Keep `--project-name cloud`: it pins the `cloud_ib-config` volume holding the
  Gateway's settings and 2FA state.
- The Gateway container reads `/etc/radon/ib-gateway/gateway.env`, not
  `/etc/radon/env`. After changing a Gateway setting such as `TRADING_MODE`, run
  `/usr/local/sbin/radon-ib-gateway-credential migrate` as root
  ([env split](../docs/cloud-control-plane.md#gateway-env-split)).
- `publish-caddy` also stages from the trusted main tip; a checkout-only edit
  never goes live ([Caddy source](../docs/cloud-control-plane.md#caddy-publish-source)).
- The newsfeed must not start without the root-owned deny-by-default
  [seccomp profile](../docs/cloud-control-plane.md#chromium-seccomp-profile).
- A `sync-control-plane` SHA argument only narrows what root installs. Never add
  a verb or argument that lets `radon` name a tree or an env file.

**Operator hold.** `compose-up` exits 73 while
`/var/lib/radon/ib-operator-hold.json` is set. Never bypass it; release is
`radon ib release` ([hold](../docs/cloud-control-plane.md#operator-hold),
[runbook](../docs/ib-gateway-recovery.md)).

When editing these scripts:

- The compose validator refuses every host-namespace join and quoted
  `privileged`. Its three copies (`deploy-root-helper.sh`,
  `bootstrap-control-plane.sh`, `setup-vps.sh`) stay byte-identical. Body
  predicates use here-strings, never `printf | grep -q`: under `pipefail`,
  SIGPIPE can bypass a forbidden match
  ([validator](../docs/cloud-control-plane.md#compose-body-validator)).
- `RADON_DEPLOY_HELPER_TEST_MODE=1` stays refused at effective uid 0, before any
  `RADON_TEST_*` expansion.
- Keep `-I` on inline Python in deploy, bootstrap, operator, Gateway control and
  app runtime scripts ([isolation](../docs/cloud-control-plane.md#interpreter-isolation)).
- `inspect-running` passes docker's stdout, stderr and exit code through
  untouched; swallowing stderr wedges the watchdog's restart ladder
  ([state probe](../docs/cloud-control-plane.md#gateway-state-probe)).
- Preflight compose render keeps its direct-render fallback; removing it
  deadlocks the deploy that installs the shim's sudoers verb
  ([preflight](../docs/cloud-control-plane.md#compose-preflight-render)).
- Container `Type=notify` works only through the runtime's
  [notify proxy](../docs/cloud-control-plane.md#notify-proxy).
- The broker gets a [separate bundle](../docs/cloud-control-plane.md#broker-bundle):
  no app runtime, sudoers, polkit or app units, and no Gateway restart.

## Canonical Host Paths

- Monorepo checkout: `/home/radon/radon`
- Cloud source: `/home/radon/radon/cloud`
- Immutable deploy support: `/home/radon/.radon-deploy-runners/<sha>.<run>/cloud`
- Canonical secrets: `/etc/radon/env` (regular file, mode `0640`, owner `root:radon`). Production loads env only from this file. `/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files in that directory.
- Never `install` or `scp` a secret or root file straight out of
  `/home/radon/radon` or `/tmp`: both follow a source `radon` can replace. Stage
  through a root-only `mktemp -d /root/...` directory.
- Staging media: `/var/lib/radon/media` (`radon:radon-media`; caddy is not in
  group `radon`). Root changes modes there only through an `O_NOFOLLOW` fd; ACL
  walks run as `radon`.
- Private research: `/var/lib/radon-private` is a root-owned `0700` anchor; its
  `research` child is radon-owned `0700`. Seed through the container mount.
- Protected served media: `/var/lib/radon-public/media` (`root:caddy`, `0750`,
  files `0640`). No app bind mounts. Published by `radon-media-publish.timer`;
  the legacy `.path` unit stays stopped and disabled.
- Compatibility media symlink: `/home/radon/radon-cloud/media` -> `/var/lib/radon/media`
- Durable privileged deploy state: `/var/lib/radon-deploy` (root `0700`; never a
  child of radon-owned `/var/lib/radon`)
- Root provision store (root's clone of the pinned remote):
  `/opt/radon-provision/radon.git`
- Control-plane manifest/readiness:
  `/var/lib/radon/control-plane-manifest.sha256` and
  `/var/lib/radon/control-plane-ready`

The legacy directory is not a code source. Do not symlink the whole
`/home/radon/radon-cloud` directory. Units load
`EnvironmentFile=/etc/radon/env`, except `radon-mcp.service`, which loads the
stripped `/etc/radon/mcp.env`. Media, Clerk-guard and rollback-state detail:
[host path mechanics](../docs/cloud-control-plane.md#host-path-mechanics).

## Deployment Contract

A push to `main` runs CI, then deploys on green with no manual approval. Order
([full steps](../docs/cloud-control-plane.md#ordered-steps),
[auto-deploy flow](../docs/cloud-control-plane.md#auto-deploy-flow)):

1. Fetch the exact tested SHA; extract its `cloud/` into an immutable runner.
2. Sync the root control plane from the GitHub `main` tip.
3. Hold the deploy lock; validate the env file and Compose render without
   copying secrets into the checkout.
4. Verify the installed control plane against the root-written manifest.
5. Build or pull target artifacts and apply migrations while the old release
   still serves. Refuse teardown if the exact-SHA image pair, Turso, model disk
   space or migrations fail. Automatic migrations must be additive.
6. Fsync a transition journal, snapshot active units, promote, restore the prior
   topology and run the gates.
7. Commit the transition and green marker only after verification.

Rules:

- Never bypass the manifest preflight, write a commit receipt by hand, or treat
  broker health as a deploy gate.
- Every ssh-action step pins `VPS_SSH_FINGERPRINT`, the host's **ECDSA** key. A
  rebuilt host needs that secret updated before the next push.
- Run pip from the release directory: the vendored `file:./vendor/...` URL
  resolves against the working directory.
- Do not add a new `/var/log/caddy/*.log` path. Root `caddy validate` creates it
  root-owned and Caddy then cannot start.
- Rollback runs from the immutable runner. A partial topology write refuses
  teardown ([journal](../docs/cloud-control-plane.md#transition-journal)).
- Stop an active `radon-db-backup.service` before replacing code and resume only
  that oneshot. Do not replay other oneshots or start a dormant backup
  ([backups](../docs/cloud-control-plane.md#interrupted-backups)).
- Prestage may defer only when the lock is genuinely unprovisioned; writable,
  foreign-owned, symlinked or uncertain paths refuse
  ([prestage](../docs/cloud-control-plane.md#prestage-deferral)).
- Unknown unit states, probe errors and loaded-unit stop failures are fatal.
  Transient `radon-*` units never enter the inventory
  ([budgets](../docs/cloud-control-plane.md#service-state-budgets)).
- When `payload_paths_changed` is false the deploy promotes in place, with no
  restarts ([in-place promotion](../docs/cloud-control-plane.md#in-place-promotion)).
- Every prune skips while a pull holds the shared pull lock; never prune from
  prestage, which runs beside prepull ([image prune](../docs/cloud-control-plane.md#image-pre-pull-and-prune)).

## Post-deploy hooks

Host work a PR would otherwise leave under "Operator Next Steps" is code: a
reviewed hook in `post_deploy/hooks/` plus an entry in
`post_deploy/manifest.json`. Hooks run as `radon` after a verified deploy and
cannot roll it back. Fields, states, limits and `verify` checks:
[post-deploy hooks](../docs/cloud-control-plane.md#post-deploy-hooks).

- Name `hooks/NNNN-lower-kebab.sh` or `.py`; pin it with `shasum -a 256`; check
  with `python3 cloud/scripts/post_deploy.py check --root cloud/post_deploy`.
- Never edit a hook that has completed; add a new number.
- Set `"idempotent": true` only after checking the hook's effect on the host. An
  `interrupted` hook blocks later hooks until that reviewed change.
- Not hookable: `/etc/radon/env` edits, secrets, 2FA, Gateway actions. Those stay
  operator steps. Secret values never enter the repo.

## Privileged Bootstrap

`scripts/bootstrap-control-plane.sh` is the only live-host upgrade path for the
root-owned control-plane bundle
([detail](../docs/cloud-control-plane.md#privileged-bootstrap)). It must not
start, stop, restart, or enable Radon services, Docker, IB Gateway, Caddy, polkit,
or journald. Never use the full `setup-vps.sh` as a live upgrade shortcut: it also
provisions packages, firewall, Caddy and service state.

### Automated control-plane sync (2026-08-29, R-430)

The deploy job runs `radon-deploy-root sync-control-plane` before `deploy.sh`, so
helper, sudoers, polkit, unit and drop-in edits converge without root SSH. Exit 75
(lock held, pending transition) is retried; any other failure fails the deploy and
writes `/home/radon/.radon-control-plane-rejected`. While that file
exists, deploy preflight refuses a differing bundle
([exit semantics](../docs/cloud-control-plane.md#automated-control-plane-sync)).
A SHA that *adds* a sudoers verb still needs one root bootstrap.

### Safe control-plane refresh (2026-07-18)

Bootstrap refuses a cloud root any account other than root can write, so never run
it from `/home/radon/radon/cloud`. Converge on the GitHub main tip as root:

```bash
/usr/local/sbin/radon-deploy-root sync-control-plane
```

Do not restart Gateway during this sequence, and do not bypass the installed
manifest preflight. Afterwards re-run the CI deploy for the same tested SHA, then
verify `/status` and the core services
([steps](../docs/cloud-control-plane.md#safe-control-plane-refresh)). After any
live hot-patch of an installed control-plane file, re-run bootstrap.

Live firewalls change only through `host-firewall.sh` (dry run by default), never
deploy; `setup-vps.sh` `open_firewall` RESETS ufw
([setup firewall](../docs/cloud-control-plane.md#setup-firewall)). Setup holds no
GitHub credential and stages root artifacts only from the root provision store
([provenance](../docs/cloud-control-plane.md#setup-provenance)).

## Privilege Boundary

- `/usr/local/sbin/radon-deploy-root` owns fixed deploy lifecycle actions.
- `/usr/local/bin/radon-ib-gateway-control` is the single Gateway container
  lifecycle path and holds the deploy/control lock.
- `/usr/local/bin/radon` is the root-owned validating operator.
- Sudoers permits exact helper/operator invocations, not arbitrary
  `systemctl`, Docker, shell, or file mutation.
- The watchdog may start only the fixed preheld Gateway restart adapter through
  the scoped polkit rule.

Never add a second Gateway restart owner. Docker restart policy remains `no`;
IBC self-restart knobs remain disabled; deploys exclude Gateway-owned units.

Root demotion of gateway control must run with a radon-readable cwd
(`HOME=/home/radon` and `cd /home/radon`). Demoting while cwd is `/root` makes
Compose fail with `stat .: permission denied` and can leave
`/var/lib/radon/ib-gateway-transition.json` stuck.

Deploy preflight runs as `radon`. Installed `0440` sudoers are not
radon-readable; source-to-manifest matching is non-privileged, and installed
target existence/hash/mode is verified only by
`sudo -n /usr/local/sbin/radon-deploy-root verify-control-plane`.

Immutable runners under `~/.radon-deploy-runners/` are extracted `a-w`.
`prune-deploy-runners.py` must restore write bits before deletion.

## Environment Handling

- `config/required-env.txt` is the shared required-key contract.
- `scripts/check-env.py` validates names, permissions, literal values, and mode
  consistency without sourcing secrets.
- Production invariants on Hetzner monorepo hosts:
  `IB_GATEWAY_MODE=cloud`, `RADON_MODE=hetzner`, `NODE_ENV=production`.
  `IB_GATEWAY_HOST=127.0.0.1` on `RADON_HOST_ROLE=combined` (default) and
  `broker`. App-role hosts must use an RFC1918 address, never Tailscale
  CGNAT and never a public NIC. See `docs/spof-host-split.md`.
- Canonical secrets path: `/etc/radon/env`; service units load it through
  `EnvironmentFile=`. `/home/radon/radon-cloud/.env` is retired, including
  any `.env.bak-*` files in that directory. `deploy.sh` uses `/etc/radon/env`
  and fails when that regular file is missing. `setup-vps.sh`
  `create_etc_radon_dir` creates `/etc/radon` and the media directory. It
  does not create `/home/radon/radon-cloud/.env`.
- `RADON_COMPOSE_ENV_FILE` is the compose body's `env_file`: `/etc/radon/env` for
  `config-check`, `gateway.env` for `compose-up` and `compose-down`
  ([env split](../docs/cloud-control-plane.md#gateway-env-split)).
- [Runtime planes](#runtime-planes) owns execution mode and required release
  image admission; per-unit drop-ins own the runtime overlay.
- `web/.env` contains only `NEXT_PUBLIC_*` build values and is mode `0600`.
  Never copy the complete production env into the web tree.
- Setup validates the stable env before dependency installation or builds.
- Host needs Bun 1.4.4 on radon PATH for staged Next builds (`deploy.sh` and `setup-vps.sh` `BUN_VERSION`).

**IB Flex / Gateway env (Hetzner `/etc/radon/env` mode `0640`, owner `root:radon`; moved from root `CLAUDE.md`):** `IB_FLEX_TOKEN`, `IB_FLEX_QUERY_ID=1422766` (blotter), `IB_FLEX_NAV_QUERY_ID=1442520` (Activity query "Equity Summary in Base"; carries THREE sections: NAV in Base, Cash Transactions and Transfers; don't repurpose for trade pulls), `IB_GATEWAY_MODE=cloud` (production; FastAPI must not own Compose; deploy preflight only), `RADON_MODE=hetzner`. The helper runs `/etc/radon/ib-gateway-compose.yml`, not a checkout compose path.

**Verify Flex query ids against the real env before trusting one written down anywhere** — a stale id documented here once pointed the runbook at a query that does not exist for this account. `IB_FLEX_FLOWS_QUERY_ID` is deliberately unset: `_flows_query_id()` falls back to the NAV id and `resolve_flows` reuses the one fetched document, so a run makes ONE Flex request. Setting it to a second id doubles the request rate against a token that has already taken a 24h-to-168h throttle embargo.

**Backblaze B2 (portfolio cold-archive, production required):** `RADON_ARCHIVE_S3_ENDPOINT`, `RADON_ARCHIVE_S3_BUCKET`, `RADON_ARCHIVE_S3_ACCESS_KEY_ID`, `RADON_ARCHIVE_S3_SECRET_ACCESS_KEY`, `RADON_ARCHIVE_S3_REGION` (+ optional `RADON_ARCHIVE_S3_PREFIX`). S3-compatible API to bucket `radon-archive`. Used by `radon-portfolio-archive.service` / `scripts/archive_portfolio_snapshots.py`. Not Cloudflare R2. Full contract: root `.env.example`, `docs/cloud-services.md` "Portfolio archive".

**Cloudflare Workers AI (Clairic, optional, off by default):** keys live in
`/etc/radon/env` and reach only the model gateway. Never pass the token as a
command argument, and never add it to `required-env.txt`, `mcp.env` or the
newsfeed allowlist. Provisioning and rotation:
[Clairic credentials](../docs/cloud-control-plane.md#clairic-credentials).

## Systemd And Drift

Canonical unit files are copied root-owned to `/etc/systemd/system`; they are not
symlinked from the checkout. Mechanics:
[unit installation and drift](../docs/cloud-control-plane.md#unit-installation-and-drift).

- To add or edit a unit: change it in `services/` and bump its hash in
  `config/installed-units.sha256` in the same commit. The green deploy installs
  it. An unbumped hash is left uninstalled and flagged as drift; a unit absent
  from the manifest is never installed.
- `install-units` enables NEW timers only. A new boot-start `.service` needs one
  `systemctl enable` on an existing host.
- New units also go in the `setup-vps.sh` inventory so a fresh host has them.
- `config/auto-sync-units.txt` units sync after a green deploy; that never starts,
  stops or enables them.
- The drift audit must never read or report `.env*` contents.
- Every unit that loads `radon-secret-store-key` runs through `radon-app-runtime`.
  `radon-subscription-tokens` stays `User=radon` with no key. Never mount provider
  grant directories into `radon-api` or `radon-research`
  ([key units](../docs/cloud-control-plane.md#secret-store-key-units)).
- `radon-health.service` has no Gateway `Requires=` or `After=`; keep that
  zero-shared-fate isolation.
- `radon-control.service` is the `/admin` host control socket, mounted into
  `radon-api` only
  ([socket and swap](../docs/cloud-control-plane.md#host-swap-and-control-socket)).

## Verification

Run from the monorepo root:

```bash
python3.13 -m pytest -q cloud/tests
bash -n cloud/scripts/*.sh
RADON_COMPOSE_ENV_FILE=/path/to/test.env \
  docker compose --env-file /path/to/test.env \
  -f cloud/docker-compose.yml config --quiet
gitleaks detect --source . --config cloud/.gitleaks.toml --redact --no-banner
git diff --check
```

Deployment, rollback, locking, bootstrap, and unit-path changes require
adversarial regression coverage. Tests must use isolated roots and must never
write host `/etc`, `/usr/local`, `/var/lib`, production data, or real secrets.

## Pinned operator clients

Mechanics: [pinned operator clients](../docs/cloud-control-plane.md#pinned-operator-clients),
[model gateway](../docs/model-gateway.md).

- Consumers use `/opt/radon-model-clients/current/bin`. They never run a vendor
  installer or change the selected payload.
- Reuse only verified bytes: a missing, malformed or different digest or label is
  a miss and exports again. A refused export fails the deployment.
- `check-model-space` takes no caller paths, thresholds or bypass. A capacity
  refusal never falls through to a host build
  ([disk admission](../docs/cloud-control-plane.md#model-disk-admission)).
- Recovery uses `recover-model-clients`; missing or corrupt bytes fail closed.
- Mac transport payloads are part of the fixed privileged manifest. Personal
  operator credentials and SSH keys must remain untouched
  ([transport](../docs/cloud-control-plane.md#root-export-and-mac-model-transport)).
