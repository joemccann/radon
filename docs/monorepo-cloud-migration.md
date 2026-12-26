# Monorepo migration: fold `radon-cloud` into `radon/cloud`

**Date:** 2026-07-10  
**Status:** Phase 2 cutover complete on production (2026-07-11). Pre-cloud rollback drill still open.
**Goal:** One git SHA for app + production infra so deploy tooling, systemd, Compose, and application code cannot drift.
**Production green SHA at cutover close:** `06e683e5` (control-plane ready, schema-v2 `ok=true`, IB authenticated).

---

## Why

- CI deploys **app** from `radon` but runs **`deploy.sh` from a separate VPS checkout** of `radon-cloud` that is not auto-updated by that deploy.
- Dual IB Gateway compose files, dual Bun pins, dual service lists, dual control-plane contracts.
- Single-operator product: multi-repo overhead without multi-team isolation benefit.

---

## Target layout

```text
radon/                          # sole product repo
  web/
  scripts/
  docker/                       # local/dev IB Gateway recipes
  cloud/                        # former radon-cloud (production infra)
    services/
    scripts/deploy.sh
    docker-compose.yml
    caddy/
    config/
    tests/
  .github/workflows/ci.yml      # tests app + cloud; deploys one SHA
```

**VPS (after cutover):**

| Path | Role |
|---|---|
| `/home/radon/radon` | Monorepo checkout (app + `cloud/`) |
| `/home/radon/radon/cloud` | Infra + deploy scripts (same SHA as app) |
| `/home/radon/.radon-deploy-runners/<sha>.<run>/cloud` | Immutable support bundle; current plus four newest inactive bundles retained |
| `/etc/radon/env` | Canonical host secrets (`0640`, `root:radon`). `/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files in that directory |
| `/var/lib/radon-deploy` | Reboot-durable root topology transition state |
| `/var/lib/radon/control-plane-ready` | Root-published compatibility marker for monorepo deploys |

---

## Deployment transport after migration

The monorepo path and immutable-runner contract below are unchanged by the
private-network cutover. The three CI host jobs use Tailscale before OpenSSH;
public app SSH is closed. Enrollment, Production secrets, host-key pinning,
and recovery are owned by [CI deploy over the tailnet](operations.md#ci-deploy-over-the-tailnet).
The app/broker/demo boundaries are shown in the [network overview](spof-host-split.md#deployed-topology-and-access).

## Phases

### Phase 1 — Import (this change)

1. Copy `radon-cloud` tree into `radon/cloud/` (exclude `.git`, `.venv`, caches, `media/`, `state/`, secrets, and `security-archive/` which remains only in the legacy cloud history).
2. Detect monorepo layout in `cloud/scripts/deploy.sh` defaults.
3. CI contains a readiness-gated monorepo deploy path. The legacy runner
   remains active until root bootstrap publishes compatibility. The secret
   file this phase kept at `~/radon-cloud/.env` is retired; production loads
   `/etc/radon/env`.
4. CI runs `cloud/` pytest alongside app tests.
5. Document; do **not** delete the `radon-cloud` GitHub repo yet.

### Phase 2 — VPS cutover (operator, post-green deploy)

1. Let the readiness-gated compatibility deploy land `cloud/` and restart the
   isolated health producer. It uses the legacy runner only while the root
   readiness marker is absent, then validates that `/status` publishes `ok`
   and `overall_state` without requiring the broker to be healthy.
2. First verify the VPS checkout is the exact tested target SHA and
   fast-forward it as `radon` if it is behind. Bootstrap hashes that checkout,
   not an immutable runner. Then, from a root session, install the exact target
   control-plane bundle without restarting any service or IB Gateway:
   ```bash
   # today: bootstrap refuses the radon-owned checkout; converge as root via
   # root's own clone of the pinned remote (docs/cloud-control-plane.md)
   /usr/local/sbin/radon-deploy-root sync-control-plane
   ```
   Preserve the manifest preflight. The script acquires the deploy lock, refuses pending app/Gateway
   transitions, validates and atomically installs root-owned helpers, policies,
   and changed units, performs `systemctl daemon-reload`, verifies hashes, and
   only then publishes `/var/lib/radon/control-plane-ready`.
3. Verify `/usr/local/bin/radon-ib-gateway-control` uses
   `/home/radon/radon/cloud` and the external env path. Do not restart Gateway
   during cutover; a restart can trigger IB 2FA.
4. Confirm the next deploy uses an immutable exact-SHA runner and passes the
   installed-control-plane manifest preflight.
5. Archive `radon-cloud` as read-only only after rollback and probe checks are
   green.

### Phase 3 — Contract collapse (follow-up)

1. Shared image-digest pin tested once for `docker/ib-gateway` + `cloud/docker-compose.yml`.
2. Remove legacy dual-path docs and dead env defaults.

---

## Rollback

### A. Code rollback (before or after push)

```bash
# On a bad monorepo commit:
git revert <monorepo-merge-sha>   # or reset --hard pre-merge if not shared
git push origin main
```

Before the root readiness marker exists, CI falls back to:

```bash
cd ~/radon-cloud && bash scripts/deploy.sh '$SHA'
```

The compatibility wrapper then explicitly restarts `radon-health` and validates
the aggregate payload schema. It never gates on IB/broker state. After root
bootstrap publishes readiness, CI refuses new releases whose SHA predates
`cloud/`; rollback inside an in-flight immutable runner retains a compatibility
copy of `cloud/` so canonical installed unit paths remain valid.

### B. VPS rollback (if monorepo deploy path misbehaves)

1. Do not deploy from `~/radon-cloud` once
   `/var/lib/radon/control-plane-ready` exists, and do not treat
   `~/radon-cloud/.env` as a secret file. That path is retired.
2. Recover an exact older SHA from the root provision store. The procedure
   is in [the root provision store section](cloud-control-plane.md#root-provision-store). It keeps
   the exact-SHA and control-plane checks. It does not read the retired home
   env file.
3. If the app tree was hard-reset badly, restore from the green marker and
   release artifacts per `docs/operations.md`. Deploy journal operations run
   from the retained immutable runner, so recovery remains available even when
   the previous commit has no `cloud/` tree.

Successful deploys serialize runner retention with extraction, hold an activity
lock on the current runner, keep it plus the four newest other runners, and
remove only inactive older runners. Failed deploys do not prune recovery
evidence; the next successful deploy performs bounded cleanup.

### C. Do not

- Do not keep editing `~/radon-cloud/.env`. It is retired. Move it with the procedure in [Deployment](operations.md#deployment). Production loads `/etc/radon/env` only.
- Do not symlink the whole `~/radon-cloud` path to the monorepo while `.env`
  lives inside the legacy directory.
- Do not `rm -rf ~/radon-cloud` until at least one readiness-gated monorepo
  deploy and a pre-cloud rollback exercise are green.
- Do not run full `setup-vps.sh` as a live control-plane upgrade; it mutates
  packages, Caddy, firewall, and service state.
- Do not force-push monorepo history rewrites to `main` after the first production deploy from it.

---

## Success criteria

- [x] `cloud/` present in radon with deploy, services, tests
- [x] CI deploy script monorepo-aware with legacy fallback
- [x] Documented rollback path
- [x] Full app pytest + web vitest + cloud pytest green (4054 / 4082 / 556)
- [x] Compatibility deploy publishes the new health schema
- [x] Root bootstrap publishes a verified readiness marker without a Gateway restart
- [x] First immutable-runner deploy succeeds (CI `29157182912`, SHA `06e683e5`)
- [ ] Forced rollback to a pre-cloud SHA restores artifacts and clears its journal

---

## Live cutover notes (2026-07-11)

> **Completed; retained for rollback.** The cutover finished 2026-07-11.
> The checklist below is historical record plus the reference sequence for a
> rollback or host rebuild — it is not an active procedure to run.

### Order of operations that worked

1. Deploy a readiness-gated release so `cloud/` and schema-v2 `radon-health` land (broker health advisory).
2. As root: `/usr/local/sbin/radon-deploy-root sync-control-plane` (no Gateway restart; bootstrap now refuses the radon-owned checkout as its source).
3. Recover IBKR 2FA via `/usr/local/bin/radon-ib-gateway-control` only.
4. Confirm `/status` `schema_version=3 ok=true overall_state=up` and pool 3/3 connected.
5. Subsequent deploys use immutable runners under `~/.radon-deploy-runners/` and start automatically after the required CI jobs pass; the non-blocking Production environment retains its main-only deployment policy.

### Production env contract after cutover

| Key | Value |
|---|---|
| Secrets file | `/etc/radon/env` mode `0640` `root:radon` |
| `IB_GATEWAY_MODE` | `cloud` |
| `RADON_MODE` | `hetzner` |
| Gateway compose body | `/etc/radon/ib-gateway-compose.yml` |
| Readiness marker | `/var/lib/radon/control-plane-ready` |
| Green deploy marker | `/home/radon/.radon-last-green-deploy` |

### Defects that only appeared on the live host

Documented fully in `tasks/lessons.md` (2026-07-11). Short list:

- Bootstrap must preseed shell helpers before `systemd-analyze verify`.
- Gateway control root demotion must `cd` to a radon-readable home; `/root` cwd breaks Compose.
- Deploy preflight must not require radon-readable installed sudoers; root helper owns that contract.
- Output-trace excludes for host `data/**` are mandatory on disk-fallback API routes (VPS data >> local).
- Host needs Bun 1.4.4 on radon PATH; prune must chmod u+w before deleting a-w runners.

## Control-plane refresh evidence (2026-07-18)

`bootstrap-control-plane.sh` verifies the contents of the current
`/home/radon/radon/cloud` checkout, but cannot establish that the checkout is
the CI-tested release. The safe refresh sequence is therefore:

1. Set the tested target SHA, fetch, compare the current VPS commit, and
   fast-forward as `radon` if it differs. Do not reset, force checkout, or run
   bootstrap until the checkout equals the target.
   ```bash
   TARGET_SHA=<exact-tested-sha>
   sudo -u radon -H git -C /home/radon/radon fetch --prune origin
   TARGET_COMMIT="$(sudo -u radon -H git -C /home/radon/radon rev-parse "${TARGET_SHA}^{commit}")"
   CURRENT_COMMIT="$(sudo -u radon -H git -C /home/radon/radon rev-parse HEAD)"
   if [ "$CURRENT_COMMIT" != "$TARGET_COMMIT" ]; then
     sudo -u radon -H git -C /home/radon/radon merge --ff-only "$TARGET_COMMIT"
   fi
   test "$(sudo -u radon -H git -C /home/radon/radon rev-parse HEAD)" = "$TARGET_COMMIT"
   ```
2. As root, run only the non-restarting bootstrap. It now reads root's own
   clone of the pinned remote, never the checkout (`docs/cloud-control-plane.md`,
   "Root provision store"):
   ```bash
   /usr/local/sbin/radon-deploy-root sync-control-plane
   ```
   Preserve the installed-control-plane manifest preflight. Do not restart
   Gateway, which can trigger IB 2FA.
3. Re-run CI deploy for that tested SHA, wait for it to finish, and verify
   `/status` reports schema v2 with `ok=true` and `overall_state=up`; API,
   Next.js, relay, monitor, newsfeed, and health must be active.

On 2026-07-18, target `20c4b14b` exposed a stale-checkout false-current
condition. After the `radon` fast-forward, bootstrap installed and verified 20
artifacts. CI rerun `29630430683` deployed successfully, and the schema-v2
status and named core-service checks were green.

---

## Runtime planes

Production is three planes. Do not collapse them into one Compose project.

| Plane | Runtime | Owns |
|---|---|---|
| Host | never container | systemd, journald, polkit, sudoers, Caddy, Tailscale, Docker engine, `radon-health` `:8330`, `radon-deploy-root`, `radon-ib-gateway-control` |
| Broker | Docker | digest-pinned IB Gateway in `cloud/docker-compose.yml` |
| App | per-unit containers active | Next.js, FastAPI, relay, monitor, and newsfeed run through installed `runtime-container.conf` drop-ins; timer-owned oneshots remain host systemd |

App-plane images live under `docker/app`. Main CI builds the Python and Node images in parallel, gates deploy on both exact-SHA tags, and pre-pulls the pair concurrently with release prestaging. The deploy retries a missing pull before teardown and refuses a moving `latest` fallback. The images must not own Gateway, Caddy, health, timer-owned oneshots, or the Docker engine socket. `radon-app-runtime` pulls/runs them as root and does not take the deploy lock.

After `radon-deploy-root refresh-control-plane` is installed (helper + sudoers), a unit-only push does not need root SSH. The SHA that *adds* that sudoers verb still needs one root `bootstrap-control-plane.sh`. Control-plane `.service` files stay bootstrap/refresh-owned; allowlisted timer-owned oneshots publish via `sync-scheduled-units` (`daemon-reload` only, no start/stop).

---

## Out of scope for Phase 1

- Deleting the `radon-cloud` remote
- Rewriting all historical docs links
- Merging local vs production Compose into one file
- Rotating credentials (T8)
