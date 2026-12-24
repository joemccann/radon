---
paths:
  - "cloud/scripts/{deploy,deploy-root-helper,bootstrap-control-plane,sync-control-plane,setup-vps}.sh"
  - "cloud/scripts/{deploy-journal,post_deploy,prune-deploy-runners}.py"
  - "cloud/post_deploy/**"
  - ".github/workflows/{ci,app-images,app-images-pr}.yml"
  - "cloud/tests/*{deploy,bootstrap,control_plane}*"
---

# Deploy, post-deploy hooks and bootstrap

Moved from `cloud/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `cloud/`.

## Deployment Contract

Pushes to `main` run the root CI workflow. Every ssh-action step that reaches
the app host pins `fingerprint: ${{ secrets.VPS_SSH_FINGERPRINT }}` (Production
environment). drone-ssh negotiates the host's ECDSA key, not ed25519, so the
secret is `ssh-keyscan -t ecdsa <host> | ssh-keygen -lf - -E sha256`'s
`SHA256:...` value; a rebuilt host needs the secret updated before the next
push or every deploy step fails the handshake. The deploy job:

1. Fetches the exact tested SHA.
2. Before the root readiness marker exists, uses the known legacy runner,
   explicitly restarts `radon-health`, and validates only the `/status` schema
   (`ok` plus `overall_state`). Broker health is advisory and cannot fail this
   compatibility check.
3. After privileged bootstrap, extracts `cloud/` from the exact SHA into a
   retained immutable runner. It never rewrites live `cloud/` before the deploy
   lock is held.
4. Holds an activity lock through deploy, then on success keeps the current
   runner plus the four newest other runners and prunes only inactive older
   bundles under the serialized runner index lock.
5. Validates the external secret file and Compose render without copying
   secrets into the checkout.
6. Verifies the installed root control plane against the root-written manifest
   before any dependency build, service stop, or transition journal write.
7. Prepares target-SHA artifacts before teardown. The
   [deploy source](../../cloud/scripts/deploy.sh) owns frozen build, prestage and verified
   image-reuse admission. `prepare_python_wheels` and `install_target_python_env`
   run pip from the release dir: `requirements.txt` carries
   `fastembed @ file:./vendor/fastembed-0.8.0-py3-none-any.whl` (materialized by
   `scripts/deps/materialize_fastembed_pillow13.py` into the release's gitignored
   `vendor/`), and pip resolves a relative `file:` URL against its working
   directory, not the requirements file (the `9d91faf30` deploy refused with
   `FileNotFoundError: ./vendor/...whl` from the runner's directory). Pinned by
   `cloud/tests/test_deploy_corrections.py::TestFrozenArtifacts`. The parallel prepull job is an optimization; deploy
   still requires the exact-SHA app image pair locally before teardown and
   refuses if its pull fails. A bounded database preflight also refuses teardown
   when Turso does not answer, leaving the current release serving. Then
   `apply_target_migrations` runs the staged release's `migrate.py` under
   `RADON_DEPLOY_MIGRATE_TIMEOUT` (300s) and refuses teardown on failure, so
   radon-api's 20s boot apply finds nothing pending (0112 outran it and rolled
   back two deploys, 2026-11-14). Automatic migrations must be additive.
8. Fsyncs a durable transition journal, snapshots active services and timers,
   promotes artifacts, restores the prior topology, and runs code-controlled
   gates.
9. Commits the topology transition and green marker only after verification.

Prestage runs before the normal job's pinned control-plane synchronization.
If the selected canonical deploy lock or its immediate parent is genuinely
unprovisioned, a read-only check of the fixed root-owned directory authority
allows prestage to defer before a deployment child, publisher, privileged
helper or journal work.
Existing writable, foreign-owned, symlinked, unreadable or uncertain paths
refuse deferral; the existing canonical parent must retain its `0750` mode and
`radon` group. Custom lock overrides and recovery-only behavior retain their
existing policy. Ordinary deployment still requires its provisioned locks and
subscription environment publication after synchronization, including an
already-green release. Rollback journals and service recovery are unchanged.

The journal helper is loaded from the immutable runner so rollback to a commit
that predates `cloud/` cannot delete its own recovery implementation. Root
topology state is durable across reboot under `/var/lib/radon-deploy`.
The operator writes every byte of the saved unit list before fsync and atomic
rename; a partial write or persistence error refuses service teardown and retains
the prior topology file.

**Interrupted backups.** The release snapshot includes an active or activating
`radon-db-backup.service`. Stop it before replacing code, then asynchronously
resume that exact replay-safe oneshot during `restart-managed` / `recover`.
Do not replay other oneshots or start a backup that was dormant. Another
snapshotted oneshot that stop-clean SIGTERMed (`failed`, `Result=signal`) is
`reset-failed`, not started, so the deploy's own stop does not page; an
exit-code failure stays visible. Once restore
is recorded, repeated recovery does not restart the dump, including after an
off-box failure. A second `recover` with nothing left to start is a finished
restore: the helper's child is `/bin/bash`, and on bash 3.2 an empty
`services` or `timers` list is an unbound variable under `set -u`, so those
walks use `${arr[@]+"${arr[@]}"}`. A rejected start submission fails recovery before the restore
marker is written and can be retried. Once accepted, the eventual dump/upload
result belongs to backup health, not application rollback. Deploy does not
manufacture a healthy heartbeat.

**Auto-deploy mechanics (moved from root `CLAUDE.md`).** `.github/workflows/ci.yml` runs the Vitest + pytest gate (including `cloud/tests`) then deploys on green: its three host jobs join Tailscale as ephemeral `tag:ci` nodes before key-authenticated SSH to the app tailnet address (public app SSH is closed; [network trust](../../docs/operations.md#ci-deploy-over-the-tailnet) owns enrollment and recovery). The final deploy job materializes an immutable `cloud/` runner from the release SHA under `~/.radon-deploy-runners/`, and runs that runner's `deploy.sh '$SHA'`. The deploy job remains bound to the GitHub Environment `Production` for deployment history, URL metadata, environment-scoped configuration, and a main-only deployment branch policy; it has no required-reviewer rule, so no manual approval is needed after the automated gates pass. Host secrets remain outside the checkout; [Environment Handling](#environment-handling) owns canonical and compatibility paths. After root bootstrap publishes `/var/lib/radon/control-plane-ready`, legacy dual-checkout deploy is retired for new releases; pre-ready SHAs still use the compatibility path. The SSH script first waits a bounded time (`RADON_DEPLOY_LOCK_WAIT_SECS`, default 480s) for a still-finishing previous release to free `/var/lib/radon-lock/deploy.lock` and the retained compatibility inode `~/.radon-deploy.lock`, so back-to-back green merges queue instead of failing on the lock (2026-09-19, run 35463319654); `deploy.sh` itself stays non-blocking and still refuses with exit 75 if the lock is held after the wait. Before `deploy.sh`, the deploy job runs `cloud/scripts/sync-control-plane.sh` → `radon-deploy-root sync-control-plane`, which installs the GitHub-main-tip control-plane bundle (helper, sudoers, polkit, control-plane units, drop-ins) via that tip's own bootstrap, so control-plane edits and root hot-patches need no manual bootstrap (R-430, 2026-08-29). Confirm: `gh run list --workflow=ci.yml --limit 1`. Migration/rollback: `docs/monorepo-cloud-migration.md`. `deploy.sh` then `publish-caddy`: stage, `caddy validate`, atomic install, `systemctl reload caddy` (30s), then `systemctl restart caddy` (60s) if reload is TERMed. The helper supervisor budget for publish-caddy is 300s so reload+restart both fit; 180s was consumed by a wedged reload and restart never ran (`11a0575d`, `868ee0f2`). Checked-in Caddy configuration provides HTTPS with an HTTP redirect for the dedicated MCP host; follow the [hosted-MCP owner](../../docs/cloud-services.md#hosted-mcp-radon-mcpservice-issue-232-chunk-1) for operator TLS verification before changing the published consumer URL. Do not add a new `/var/log/caddy/*.log` path: root `caddy validate` creates that file as root:root and the caddy user cannot start (`mcp.log` took the edge down on 8628705d). Cutover lessons: `tasks/lessons.md` (2026-07-11). The deploy health-gates the relay restart: before tearing services down (while the current radon-api still serves `/health`), `wait_for_gateway_ready` confirms the IB gateway is authenticated + port_listening (bounded 60s, warn-and-proceed). The relay self-heals on reconnect and raises a `service_health` row (`ib-realtime-relay`) instead of looping silently on no-ticks.

The root helper normally polls service state for 60 seconds. Production stops
of a leftover installed copy of the retired `radon-research.service` (now only
ever stopped, then uninstalled, by `retire_research_watcher`) instead allow 150
seconds: its last shipped unit had `TimeoutStopSec=120`, followed by container
cleanup in `ExecStopPost`. Research
startup and all other state waits keep their original bounds. The root mutation
supervisor still caps the complete action at 180 seconds and fails closed into
recovery if shutdown does not complete. `cloud/tests/test_research_deploy.py`
pins these nested budgets and exercises delayed shutdown with a simulated clock.

A failed batched stop retries loaded units, tolerating a retired inventory entry
only when successful probes report `LoadState=not-found`, `ActiveState=inactive`
and an empty `FragmentPath`. Unknown states, probe errors and loaded-unit stop
failures remain fatal. Recovery preserves the inventory and active snapshot.
Transient `radon-*` units (`systemd-run`, `Transient=yes`) never enter the
inventory: systemd discards one once stopped, so a transition that stopped it
could not restore it (2026-09-28, `radon-forktest.timer` failed a deploy and its
rollback). One batched `systemctl show` decides; a failed query keeps every unit.
The Python image keeps application source root-owned and provisions only
`/home/radon/radon/logs` for the runtime user; its non-root build smoke verifies
log creation, writing and rotation while source directories remain unwritable.

When `payload_paths_changed` is false, `restart_services` keeps units up,
sets `RADON_DEPLOY_KEEP_LIVE_VENV=1`, and runs `radon-deploy-root
promote-in-place` instead of `stop-clean` / `restart-managed`. That verb
clears the previous release's commit receipt and exports model clients for
the new SHA without stopping anything. Do not write the receipt by hand.
`cloud/tests/test_deploy_inplace_promotion.py` pins the sudoers grant and
the no-restart path. `scripts/runner/*` (the Mac agent-loop runner, never run
on the VPS) is non-runtime alongside docs and tests; a diff that also touches a
runtime path still restarts.

## Post-deploy hooks

Host work that a PR would otherwise leave under "Operator Next Steps" is
code: a reviewed hook in `post_deploy/hooks/` plus an entry in
`post_deploy/manifest.json`. The deploy supervisor calls
`scripts/post_deploy.py run` from the immutable runner after the inner deploy
exits 0 (a fresh deploy or an already-green rerun), the green marker and HEAD
both name the SHA, and the supervisor has released the deploy lock: `radon
unit restart` refuses while that lock is held. Prestage and failed deploys run
nothing. It returns 0 either way; nothing here can roll back a verified
release.

Hooks:

- File `hooks/NNNN-lower-kebab.sh` (bash) or `.py` (release venv python),
  manifest entry `{"id", "sha256", "description", "timeout_seconds"?, "idempotent"?}`
  (default 120s, max 300s; all hooks share a 300s budget per deploy).
  `"idempotent"` is a boolean; omit or `false` means a mid-run crash will
  not retry. Pin with `shasum -a 256`. `python3 cloud/scripts/post_deploy.py
  check --root cloud/post_deploy` validates the tree;
  `cloud/tests/test_post_deploy_hooks.py` runs it on the repo copy.
- Runs pending hooks in numeric order, as `radon` (the runner refuses root
  and any user other than `--expect-user`), cwd `/home/radon/radon`, with a
  minimal env: `RADON_DIR`, `RADON_DEPLOY_SHA`, `RADON_ENV_FILE`,
  `RADON_PYTHON`, `RADON_POST_DEPLOY_HOOK_ID`, `PYTHONPATH`, fixed `PATH`.
  Nothing else is inherited; a hook that needs Turso reads `RADON_ENV_FILE`
  itself. Root work goes through the existing sudoers grants, for example
  `sudo -n /usr/local/bin/radon unit restart radon-model-gateway.service`.
- State is `/home/radon/.radon-post-deploy-state.json` (`0600`, fsynced
  temp+rename, `.lock` flock). A hook is marked `running` before it starts
  and `done` after exit 0. A `done` hook never reruns; editing one pages
  "changed after it completed". Add a new number instead. Delete retired
  hooks and their manifest entries freely; state keeps the record.
- Failure or timeout (process group killed) leaves the hook pending, stops
  the hooks after it, pages P1, and retries on the next deploy or CI rerun.
- A runner that dies mid-hook leaves `running`. The next run holds the
  lock, so that record belongs to a dead process. If the manifest declares
  `"idempotent": true`, it reruns. Otherwise it marks the hook
  `interrupted`, pages P1, and later hooks wait on every deploy until a
  reviewed manifest change sets `"idempotent": true` or retires the hook.
  Check the hook's effect on the host before declaring it idempotent.
- Refused before anything runs, and paged: a file in `hooks/` the manifest
  does not list, a SHA-256 mismatch, a symlink, a group/world-writable file
  or directory, a foreign owner (runner files are `radon`-owned `a-w`), a
  malformed id, a duplicate number, unknown manifest keys, a corrupt or
  symlinked state file, a concurrent runner. The runner never reads PR text,
  never builds a shell string and never takes a command from the environment.
- Not hookable: `/etc/radon/env` edits, secrets, 2FA, Gateway actions.
  `radon` cannot write the env file, and secret values never enter the repo.
  Those remain operator steps.

Verification (`verify` in the manifest, read-only, every deploy, 150s budget):

- `{"type": "unit_active", "unit": "radon-*.service|.timer"}`:
  `systemctl is-active --quiet`.
- `{"type": "journal", "unit": "radon-*.service", "pattern": <regex>,
  "expect": "present"|"absent", "since_minutes": 1-60}`: reads
  `sudo -n /usr/local/bin/radon logs <unit>` (the fixed 300-line JSON tail;
  `radon` is not in `systemd-journal`). The window never starts before this
  deploy began, so an old release's error cannot fail it. A busy unit can
  push older lines out of 300.
- `{"type": "http", "url": "http://localhost:PORT/path"|"http://127.0.0.1:...",
  "expect_status"?, "contains"?, "timeout_seconds"? (max 10)}`: GET only.
- Every check needs `id` and `description`; optional `wait_seconds` (max
  120) polls a present/active/http check until it passes, and holds an
  absent check open for that long before deciding.

Failures page through `scripts.watchdog.notify.send_direct_page` (P1, tag
`radon-post-deploy`) with only `PUSHOVER_USER` and `PUSHOVER_TOKEN` read
from the env file. Delivery failure is logged in the deploy output.

## Privileged Bootstrap

`scripts/bootstrap-control-plane.sh` is the only live-host upgrade path for the
root-owned control-plane bundle. Run it as root from the exact target cloud
source. It acquires the deploy lock, refuses pending app or Gateway transitions,
validates candidates, atomically installs helpers/policies/changed units,
performs one `systemctl daemon-reload`, verifies hashes, and publishes the
readiness marker.

First-time cutover must preseed staged shell helpers at their final paths
before `systemd-analyze verify` (units reference absolute ExecStart paths that
do not exist yet). Remove only those seeds if verification fails. After any
live hot-patch of an installed control-plane file, re-run bootstrap so the
readiness manifest hashes match the next release.

### Automated control-plane sync (2026-08-29, R-430)

The deploy job runs `cloud/scripts/sync-control-plane.sh` (as `radon`, from
the immutable runner) before `deploy.sh`. It calls the sudoers verb
`radon-deploy-root sync-control-plane`: root resolves the GitHub main tip,
extracts `cloud/` at that commit from the root provision store into a
root-only staging tree under `/opt/radon-provision/`, and runs that tip's own
`bootstrap-control-plane.sh` (deploy lock, transition refusal, validation,
atomic install, manifest rewrite). A bundle that is already current is a
no-op. Helper, sudoers, polkit, control-plane unit and drop-in edits, and
root hot-patches of installed drop-ins, therefore reconcile on the next green
push without root SSH. The verb's only argument is an expected 40-hex SHA:
radon cannot hand root a tree, only ask it to converge on GitHub main, and
pinning the tested commit makes root refuse when main has moved past it.
Prestage skips (does not fail)
when the bundle is not ready. The manual sequence below remains the recovery
path when the verb itself is not yet granted or GitHub is unreachable.

Exit semantics (R-437, R-440): 75 (deploy lock held, pending transition) is
retried and then handed to `deploy.sh`. Any other failure, a bootstrap
rejection or the helper's 300s deadline (124), fails the deploy job and is
recorded in `/home/radon/.radon-control-plane-rejected`; while that file
exists `deploy.sh`'s preflight refuses to apply a differing bundle "after
promote" (the every-deploy `refresh_install_file` path now carries
bootstrap's full validator table anyway). A bootstrap TERMed after its
`daemon-reload` restores the previous readiness marker with the previous
bundle; only a reload systemd refused leaves readiness withdrawn. A missing
marker on a host whose units carry `runtime-container.conf` drop-ins makes
the deploy job refuse (exit 78) instead of using the legacy runner.

### Safe control-plane refresh (2026-07-18)

Bootstrap refuses a cloud root any account other than root can write, so it
never runs from the radon-owned `/home/radon/radon/cloud`. When the tested
release is the GitHub main tip (the normal case), converge on it as root:

```bash
# as root; converges on the GitHub main tip via root's own clone
/usr/local/sbin/radon-deploy-root sync-control-plane
```

For an exact older SHA, or with GitHub unreachable, use the root provision
store recovery above.

Do not restart Gateway during this sequence, and do not bypass the installed
control-plane manifest preflight. Re-run the CI deploy for the same tested SHA
after bootstrap, wait for it to finish, then verify `/status` reports schema
v2 with `ok=true` and `overall_state=up` and that API, Next.js, relay, monitor,
newsfeed, and health services are active.

Operational evidence: target `20c4b14b` initially appeared current while the
VPS checkout was stale; the fast-forward precondition corrected it. Bootstrap
then installed and verified 20 artifacts. CI rerun `29630430683` deployed
successfully, and the stated schema and core-service checks were green.

It must not start, stop, restart, or enable Radon services, Docker, IB Gateway,
Caddy, polkit, or journald. Do not use the full `setup-vps.sh` as a live upgrade
shortcut; setup also provisions packages, firewall, Caddy, and service state.
Host Node.js is the NodeSource package `22.24.0` (`nodejs=22.24.0-1nodesource1`). `install_node22` keeps the binary only when `node --version` is exactly `v22.24.0`. App and chart images pin `node:22.23.4-bookworm-slim` by digest in `docker/app/Dockerfile.node` and `docker/app/Dockerfile.python`, then overlay the upstream `node-v22.24.0-linux-x64.tar.xz` tarball. Re-run `setup-vps.sh` on a host still on an older binary.

Its `open_firewall` RESETS ufw to the declared app ruleset (byte-for-byte
mirror of `scripts/host-firewall.sh`, pinned by `tests/test_host_firewall.py`):
no blanket `tailscale0` allow, 8321 only from `10.0.0.4` and
`RADON_FW_OPERATOR_SOURCES`. Live hosts change through `host-firewall.sh`
(dry run by default), never deploy; runbook `docs/operations.md` "Host firewalls". R-728 / REL-309 snapshots the prior ufw configuration and enabled state before reset; command failure or TERM/INT restores it. Success removes the root-only snapshot; failed rollback or SIGKILL/power loss retains the printed backup for the explicit root recovery sequence in that runbook. Both entrypoints share the identical recovery function, with isolated executable parity and fault tests. The destructive wipe removes retired ingress snapshots while retaining the active ufw policy.


Setup clones the public app repo over anonymous HTTPS and mints no GitHub SSH
key for `radon` (the host holds no GitHub credential; DS-2026-09-30-02).
Setup pins GitHub's published ed25519 SSH host key (no first-contact keyscan),
provisions the secret-store credential as 32 raw bytes, and prepares the
radon-replaceable media directory with create-then-verify + `chown
--no-dereference` rather than a check-then-install pair.
Setup stages root-installed artifacts from committed git blobs read from
the root provision store, never from working-tree files or the checkout's
object store. The commit is the checkout's HEAD when the store proves it is
an ancestor of the trust anchor, else the anchor itself: the
`refs/heads/main` SHA root reads with `git ls-remote` from the pinned
`PROVENANCE_REMOTE_URL`, never the radon-writable `origin/main`, remote URL
or config. The working-tree copy must match that blob byte for byte. It
fails closed when the remote is unreachable or the fetch does not carry the
anchor (`RADON_PROVISION_ROOT` overrides the store path for tests). It
also publishes `mcp.env` only through a regular-file destination via temp-write +
atomic `mv -T` rename, so a destination swapped after the check is replaced,
not entered (contract: `cloud/tests/test_setup_vps_privileged_paths.py`).
`install_caddy` skips reinstall only when the installed dpkg version already
matches the pinned `CADDY_VERSION`, not merely on `command -v caddy`
(2026-09-22), so a rerun on a host with a stale Caddy converges it.
