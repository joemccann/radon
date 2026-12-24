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

## VIX model spread schedule

Setup-listed and manifest-pinned; a green deploy installs it.

Full rules: [`.claude/rules/cloud-systemd.md`](../.claude/rules/cloud-systemd.md)

## Taiwan and Korea export sampling

Setup-listed and manifest-pinned; a green deploy installs it.

Full rules: [`.claude/rules/cloud-systemd.md`](../.claude/rules/cloud-systemd.md)

## NYSE common-stock High-Low sampling

Setup-listed and manifest-pinned; a green deploy installs it.

Full rules: [`.claude/rules/cloud-systemd.md`](../.claude/rules/cloud-systemd.md)

## Private model gateway

`radon-model-gateway.service` is the only production inference and provider-credential boundary, on a private Unix socket. Consumers fail closed; they never load vendor credentials.

Full rules: [`.claude/rules/cloud-model-gateway.md`](../.claude/rules/cloud-model-gateway.md)

## MarketDesk deferred PDF archive

Runs independently of article publication. Provider quota slows it; never work around the quota.

Full rules: [`.claude/rules/cloud-systemd.md`](../.claude/rules/cloud-systemd.md)

## Runtime Planes

Host, broker and app. Do not collapse them.

- App containers never own Gateway, Caddy, health or the Docker socket. `radon` is not in group `docker`.
- Root installs privileged files from git blobs in its own store, never from the `radon`-writable checkout.
- Every new inline Python call in a privileged script runs with `-I`.

Full rules: [`.claude/rules/cloud-runtime.md`](../.claude/rules/cloud-runtime.md)

## Canonical Host Paths

- Checkout `/home/radon/radon`. Secrets `/etc/radon/env`: regular file, mode `0640`, owner `root:radon`.
- `/home/radon/radon-cloud` is retired and is not a code source.

Full rules: [`.claude/rules/cloud-runtime.md`](../.claude/rules/cloud-runtime.md)

## Deployment Contract

- A green push to `main` deploys that exact SHA with no approval step.
- Migrations run before teardown and must be additive.
- Never write the release receipt, marker or journal by hand.

Full rules: [`.claude/rules/cloud-deploy.md`](../.claude/rules/cloud-deploy.md)

## Post-deploy hooks

Host work after a deploy is a reviewed hook in `post_deploy/hooks/` with a manifest entry, not an operator step. A hook cannot roll back a release.

Full rules: [`.claude/rules/cloud-deploy.md`](../.claude/rules/cloud-deploy.md)

## Privileged Bootstrap

`scripts/bootstrap-control-plane.sh` is the only live-host upgrade path for the root bundle. Rerun it after any live hot-patch.

Full rules: [`.claude/rules/cloud-deploy.md`](../.claude/rules/cloud-deploy.md)

## Privilege Boundary

Never add a second Gateway restart owner. Sudoers grants exact helper calls, never `systemctl`, Docker or a shell.

Full rules: [`.claude/rules/cloud-runtime.md`](../.claude/rules/cloud-runtime.md)

## Environment Handling

`config/required-env.txt` is the required-key contract. `web/.env` holds only `NEXT_PUBLIC_*` values on the host. Verify a Flex query id against the live env before trusting a written one.

Full rules: [`.claude/rules/cloud-runtime.md`](../.claude/rules/cloud-runtime.md)

## Systemd And Drift

A new unit needs `SERVICE_FILES` in `setup-vps.sh`, a hash in `config/installed-units.sha256`, and a decision on whether setup enables its timer.

Full rules: [`.claude/rules/cloud-systemd.md`](../.claude/rules/cloud-systemd.md)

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

Image pre-pull skips the second layer fetch when the exact SHA set is already local unless a registry digest confirms a rebuilt tag. Podman probes with `manifest inspect`; docker uses `buildx imagetools`. An unreachable registry is not a rebuild. `pull` from `deploy.sh` runs under the deploy lock. The CI prepull job runs `pull` without that lock. `pull <sha>` prunes before it fetches layers. Inside the deploy lock, the supervisor runs `radon-app-runtime prune-locked <sha>` with its held FD 9 as stdin before the inner deploy builds, pulls or runs model disk admission, so a refused deploy's images cannot ratchet the disk. `deploy.sh` calls `radon-app-runtime prune` after a green or failed deploy and never after prestage, which runs beside prepull, once the supervisor has closed the lock fd. Every `pull` holds a shared pull lock until it exits; every prune skips while another pull holds it. Which tags either verb may delete is the [app image prune](../docs/operations.md#app-image-prune) procedure. Runtime starts still allow the exact local image during registry outages.

### SPX breadth scheduled comparison

`setup-vps.sh` inventories `radon-record-high-breadth.{service,timer}` and enables the timer on full-host setup. The bounded auto-sync manifest installs both files on existing app-plane hosts. The daily 18:15 and 20:15 America/New_York runs reconcile TradingView MCP source history, write `record-high-breadth` service health, and retain prior data on authentication failure. A one-session gap at 18:15 is a warning. The 20:15 run fails the oneshot if that session is still incomplete. Its 26h freshness budget also covers weekend heartbeat runs. Provision the production OAuth store through explicit consent and configure `TRADINGVIEW_MCP_TOKEN_FILE`; setup does not install or copy account credentials. This provider-coherent comparison does not change generic commodity-price failover. Source-universe and history limits are documented in `docs/indicators/record-high-breadth-source-parity.md`.

### ASK-BID imbalance scheduled comparison

`setup-vps.sh` inventories `radon-imbalance.{service,timer}` and enables the timer on full-host setup. The bounded auto-sync manifest installs both files on existing app-plane hosts. The Mon..Fri 18:45 America/New_York run (after the 18:00 ET session cutoff) reads `USI:TRDS.ASK.US` and `USI:TRDS.BID.US` through the same official TradingView MCP client, writes `imbalance` service health, and retains prior data on authentication failure. Units are trade counts, not share volume. BATD is a parity check only. Missing ASK or BID stays null. Provision the production OAuth store through explicit consent and configure `TRADINGVIEW_MCP_TOKEN_FILE`; setup does not install or copy account credentials. Spec: `docs/indicators/imbalance.md`.

### Unusual Whales Advanced collectors

The root-owned bootstrap manifest includes `radon-uw-stream.service`,
`radon-uw-research.service`, `radon-uw-research.timer`, and their runtime
container drop-ins. `setup-vps.sh` installs these through the existing
control-plane path. Collection requires explicit `RADON_UW_STREAM_ENABLED=1`
admission and a configured UW token; installation alone must not enable an
unverified feed. Runtime credential grants and filtered environment staging
must remain consistent with the collector commands.

Deployment discovers an already active UW stream only after lock, control-plane,
and environment admission. The optional process then participates in restart
and rollback with the core services. Sourcing deploy.sh or refusing a prestage
lock must not invoke systemctl. Account settings and request admission are
documented in `docs/operations.md` and `docs/uw-rest-governance.md`.

## Pinned operator clients

Model clients come from the exact gateway image under `/opt/radon-model-clients/<SHA>`. No mutable updater, no host installer.

Full rules: [`.claude/rules/cloud-model-gateway.md`](../.claude/rules/cloud-model-gateway.md)
