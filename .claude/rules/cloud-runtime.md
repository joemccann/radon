---
paths:
  - "cloud/scripts/{radon-app-runtime,radon-docker-gw,ib-gateway-control,ib-operator-hold,setup-vps,post-setup,deploy-root-helper,bootstrap-control-plane}.sh"
  - "cloud/scripts/{check-env,media_publish,radon-ib-gateway-credential,run_with_env}.py"
  - "cloud/config/**"
  - "cloud/caddy/**"
  - "cloud/docker-compose.yml"
  - "cloud/services/*.d/**"
  - "cloud/tests/*{runtime,env,compose,gateway,host_paths,provision}*"
---

# Runtime planes, host paths, privilege and environment

Moved from `cloud/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `cloud/`.

## Runtime Planes

Production is three planes. Do not collapse them.

- **Host plane** (never container): systemd, journald (drop-in `journald.conf.d/zz-radon.conf`: 1G cap, no syslog copy), polkit, sudoers,
  Caddy, Tailscale, Docker engine, `radon-health` on `127.0.0.1:8330`,
  `/usr/local/sbin/radon-deploy-root`, `/usr/local/bin/radon-ib-gateway-control`.
- **Broker plane** (already Docker): digest-pinned IB Gateway in
  `cloud/docker-compose.yml`. App images have a separate release boundary.
- **App plane:** Next.js, FastAPI, relay, monitor, newsfeed and timer-owned
  oneshots. The installed per-unit `runtime-container.conf` determines container
  execution; the host environment default alone does not identify the running
  plane. `setup-vps.sh` installs those per-service drop-ins itself
  (`install_container_dropins`, staged root-owned through
  `stage_from_checkout`) BEFORE `enable_services` and `start_services`, so a
  fresh host never starts a unit carrying `LoadCredentialEncrypted` while it
  still has the base `User=radon` `ExecStart`; waiting for the first
  control-plane refresh to supply the drop-in handed `radon` the decrypted
  secret-store master key for that window. `install_fleet_dropin` still
  installs only `common.conf`. Every control-plane refresh and bootstrap
  (app and combined roles) also reinstalls `common.conf` through
  `CONTROL_PLANE_SOURCES`, and refuses a drop-in carrying anything but
  `[Service]`, `Environment=` and `UnsetEnvironment=`, so it cannot drift
  after first boot. [The runtime owner](../../docs/cloud-services.md#runtime-planes)
  and checked-in `docker/app` plus unit drop-ins own the configuration.
  `/usr/local/sbin/radon-app-runtime` is the root wrapper (`pull`, no-argument `prune`, the argumentless disk headroom guard `reclaim-locked` and `prune-locked <sha>` via sudoers;
  `run` is systemd-only and does not take the deploy lock). Do not put
  `User=radon` on `docker run`. App containers must not own Gateway, Caddy,
  health or the Docker engine socket.
  The root [CI workflow](../../.github/workflows/ci.yml) makes `app-images` a required
  deploy dependency; [image admission tests](../../cloud/tests/test_ci_deploy_image_reuse.py)
  pin the gate and exact-SHA pair proof. The build-only workflow does not replace it.

After `radon-deploy-root refresh-control-plane` is installed (helper +
sudoers), a unit-only push does not need root SSH. The SHA that *adds*
that sudoers verb still needs one root `bootstrap-control-plane.sh`.
Refresh copies changed control-plane units and `daemon-reload`s; it does
not start, stop, or restart Gateway. Since R-430 the deploy job also runs
`radon-deploy-root sync-control-plane` first, so privileged diffs (helper,
sudoers, polkit) converge on GitHub main without root SSH too.

**`radon` is not in group `docker`.** That group is root-equivalent: a member
mounts the host into a container and walks out as root. The account held it
only to drive the `ib-gateway` container, and that now goes through
`/usr/local/sbin/radon-docker-gw` — root-owned, a fixed verb set
(`compose-up`, `compose-down`, `inspect-running`, `pgrep-jvm`, `pgrep-java`,
`thread-dump <pid>`, `logs`, `stats`, `ps`) against a pinned container, each
verb listed in full in `sudoers.d/radon-ops` with no wildcard. Callers:
`ib-gateway-control.sh` (still `User=radon`, so the 2FA lease and guard files
under `/var/lib/radon` keep their ownership) and `scripts/jvm_forensics.py`.

`compose-up` refuses with exit 73 while the IBKR operator hold
(`/var/lib/radon/ib-operator-hold.json`) is set, and a root-only `kill` verb
(not in sudoers) backs `radon ib release`. `setup-vps.sh install_ib_hold`
installs that command root-owned as `/usr/local/sbin/radon-ib-hold`, and the
stdlib hold CLI it runs (`python3.13 -I`) as `/usr/local/lib/radon/ib_operator_hold.py`,
never the radon-owned checkout copy; runbook
in `docs/ib-gateway-recovery.md`. The compose body pins
`EXISTING_SESSION_DETECTED_ACTION=primaryoverride`, outside the env file, so a
logged-in Gateway yields to the operator's own IBKR login. A changed compose
body reaches the broker only through a manual reinstall of
`/etc/radon/ib-gateway-compose.yml` and a container recreate, which is one login.

The compose body it runs lives at `/etc/radon/ib-gateway-compose.yml`, a
control-plane artifact, NOT `cloud/docker-compose.yml` in the checkout: root
acting on a file its caller can rewrite is the same escalation with extra
steps. The shim refuses a symlinked or non-root-owned body, and likewise refuses
`/etc/radon/env` when it is a symlink, not root-owned, or group/other-writable
(`require_trusted_env_file`, REL-234 — both refusals exit 78; an exit 78 from
`ib-gateway-control.sh` during recovery means fix the file's ownership/perms,
not the Gateway), and
`--project-name cloud` is pinned so the `cloud_ib-config` volume — the
Gateway's Jts settings and 2FA state — survives the move.

The container does NOT inherit `/etc/radon/env`. `compose-up` and
`compose-down` set `RADON_COMPOSE_ENV_FILE` (the body's `env_file:`) to
`/etc/radon/ib-gateway/gateway.env` and keep `/etc/radon/env` only as the
`--env-file` interpolation source; `config-check` keeps `/etc/radon/env` for
both, so the app host's deploy preflight needs no Gateway file. The shim
refuses a symlinked, non-root or group/other-accessible `gateway.env` with
exit 78 (`require_trusted_gateway_env_file`), and a missing one too once
`/etc/radon/env` no longer carries `TWS_PASSWORD`. Before that (the window
between the automatic broker sync and `migrate`) a missing `gateway.env`
falls back to `/etc/radon/env` with a WARNING. One-time ordered cutover:
`docs/spof-host-split.md` "Gateway env split cutover (one time)". Build it with
`/usr/local/sbin/radon-ib-gateway-credential migrate` (root, idempotent,
copies only `GATEWAY_ENV_KEYS`, keeps a rotated password); re-run it after
changing a Gateway setting such as `TRADING_MODE` in `/etc/radon/env`. The
web app rotates `TWS_PASSWORD` through the same writer's `write` verb
(`docs/spof-host-split.md`, rotate-password).

The newsfeed Chromium seccomp profile is the same kind of artifact:
`cloud/config/seccomp/chromium.json` installs root-owned at
`/etc/radon/seccomp/chromium.json` (bootstrap kind `seccomp`, refresh arm
`*/radon/seccomp/*.json`, `setup-vps.sh:install_app_runtime`, drift pair
`chromium-seccomp`). Every install path refuses a body that does not parse or
does not deny by default (`defaultAction` `SCMP_ACT_ERRNO`), and
`radon-app-runtime` refuses to start `radon-newsfeed.service` without it.
`/etc/radon` is radon-writable, so every install path also refuses a target
directory that is a symlink or not root-owned; recovery is removing that
directory as root and rerunning the install.

`config-check` is `deploy.sh`'s preflight compose render. It takes no
env-file argument on purpose — a caller-supplied path is the one thing the
shim refuses — and pins the same `/etc/radon/env` the deploy's
`ENV_FILE_DEFAULT` resolves to in production. When the shim refuses (or for a
dev/test invocation against some other env file), `preflight_env` falls back to
a direct `docker compose config` — including in production, where a shim
refusal that the direct render covers emits the countable journal line
`[preflight] compose-render: shim refused (exit N), direct render covered`
(R-647/REL-242: the fallback deliberately does not abort the deploy, because
the shim's sudoers verb arrives with the release being promoted). A compose
body that fails both paths still fails preflight: preferring one path
would deadlock the deploy across the sudoers-verb / docker-group transition,
since whichever mechanism the current host lacks would abort the promote that
installs it (`deploy.sh:204-231`, bd7d7e4c). Note the
narrowing: preflight now renders the INSTALLED compose body, not the incoming
release's. The incoming body is gated at install time instead, by provenance
(git blob at the deployed commit, read from the root provision store and
reachable from the main commit root reads from the pinned GitHub URL - a
local-only commit is refused, as is an unreachable remote) plus
`compose_body_is_valid`.

**`publish-caddy` stages from the trusted tip too.** The edge config decides
which proxy and fetch-metadata headers survive on the way to the API's
local-trust check, and `radon` both owns the checkout copy and holds a NOPASSWD
grant for the verb. `caddy validate` proves the candidate parses and nothing
about what it does, so `stage_caddy_candidate` reads the blob at the commit the
remote reports for the release branch (`resolve_fetched_main_tip`) rather than
the working tree - the same anchor the control-plane refresh uses. A
checkout-only edit never reaches the live configuration.

That validator's deny-list refuses EVERY host-namespace join, not only
`pid:` — `ipc:`, `userns_mode:`, `uts:` and `cgroup:` widen the container's
runtime the same way (R-668/REL-249), and the deny greps match quoted values
too (`privileged: "true"` / `'true'` — the bare-`true` grep alone waved the
quoted form through until T-441 caught it). `deploy-root-helper.sh` additionally refuses
`RADON_DEPLOY_HELPER_TEST_MODE=1` outright when its effective uid is 0, ahead
of the first `RADON_TEST_*` expansion: the mode substitutes systemctl, rm,
sync, the session python and setpriv from the environment, and the helper is
a NOPASSWD root chokepoint. The three copies
(deploy-root-helper, bootstrap-control-plane, setup-vps) stay byte-identical;
a parity test in `cloud/tests/test_rel234_compose_gate.py` pins them. Their
body predicates consume here-strings, never `printf | grep -q` or another
early-exit producer pipeline: under `pipefail`, SIGPIPE can reject a safe body
or bypass a forbidden match. Large-body regressions exercise both outcomes
in all three copies.

**The broker uses a separate bundle.** `radon-deploy-root sync-control-plane`
reads its `broker` role from the host environment file and invokes the trusted
bootstrap with that role. The broker installs only the deploy helper, Gateway
control helpers, the existing root-owned operator hold CLI, the Gateway
credential writer (`/usr/local/sbin/radon-ib-gateway-credential`, 14 artifacts
in all), compose and broker units. It installs no app runtime, sudoers, polkit, app units or container
drop-ins, and requires neither Node nor visudo. It does not restart Gateway.
Initial provisioning uses root SSH and a root-owned archive of the tested
commit; subsequent syncs use the pinned root provision store. Root release
controllers may pass `sync-control-plane <sha>`: the exact SHA must still be
the pinned remote main tip at admission and immediately before bootstrap.
Success prints `installed_sha=<sha> host_role=<role>` after the transaction
and floor record succeed. The deploy job passes the tested SHA (DS-2026-10-18-01):
without it the three expected-SHA guards were dead code and a green run
installed whatever main was at that instant, so a commit whose own checks were
still pending could install its root sudoers and deploy helper. The sudoers
grant therefore also admits `sync-control-plane [0-9a-f]*`, following the
existing `radon-app-runtime pull [0-9a-f]*` shape. That argument only NARROWS
what root will install: it cannot name a tree, and a SHA that is not the
pinned remote main tip is refused. The no-argument verb and its grant are
unchanged, and the wrapper falls back to it while a host still carries the
older policy. Root hold CLI
source is `scripts/utils/ib_operator_hold.py`; the manifest marks repository
sources with `repo/` and the archive includes that one dependency alongside
`cloud/`.

`inspect-running` passes docker's stdout, stderr and exit code through
untouched: `gateway_state()` tells `missing` from `unknown` by matching
"No such object" on stderr, and swallowing it wedges the watchdog's restart
ladder at `unknown`.

**Refresh installs git blobs, never the working tree.** The sources it copies
into `/etc/sudoers.d`, `/usr/local/sbin`, `/etc/polkit-1` and the unit
directory come from `git cat-file blob` at the deployed commit, read from the
root provision store (below) and staged root-owned under
`/opt/radon-provision/control-plane-src.*`. That commit is the local HEAD,
and it must be reachable from the GitHub main tip -- an ancestor, so a
rollback still installs its own release's control plane, but never a commit
main has not contained. `/home/radon/radon` is writable by `radon`, which
holds a NOPASSWD verb for `refresh-control-plane-privileged`; reading the
checkout there made those bytes a root install with only syntax validation in
front of them. Same rule `install-units` has always followed (R-084).
Privileged files (helpers, sudoers, polkit, runtime, compose, seccomp) never
move backwards: `/opt/radon-provision/control-plane-floor` records the last
main commit whose privileged set root installed (`sync-control-plane`,
`refresh-control-plane-privileged`, `setup-vps.sh`), and a privileged diff
from a HEAD that does not descend from it fails with 76. An older HEAD still
rolls back its unit files. A missing record accepts any main commit; an
unreadable one refuses every privileged diff.

**Root provision store.** Every root install of a privileged artifact
(`sync-control-plane`, `refresh-control-plane[-privileged]`, `install-units`,
`sync-scheduled-units`, `publish-caddy`, and `setup-vps.sh`) reads git objects
from `/opt/radon-provision/radon.git`: a bare clone, `root:root` `0755`, that
only root writes. Root fetches it from the pinned
`https://github.com/joemccann/radon.git` with `fetch.fsckObjects` and
`transfer.fsckObjects`, `GIT_CONFIG_NOSYSTEM=1` and
`GIT_CONFIG_GLOBAL=/dev/null`, bounded at 120s, and only when the commit
`git ls-remote` just reported is not already there, so a deploy pays at most
one incremental fetch. It never reads objects from `/home/radon/radon/.git`,
whose object files and alternates radon can rewrite and whose reads git does
not re-hash; that store supplies the HEAD commit id alone, which root then
proves is main history. An unreachable remote, a fetch without the verified
commit, or a store that is not root-only fails closed (69 / 74). First use
creates the store; nothing grants radon write to it. Recovery for an exact
older SHA or with GitHub down, as root, when the store already has it:

```bash
SHA=<exact-sha>
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
STORE=/opt/radon-provision/radon.git
git --git-dir="$STORE" cat-file -e "${SHA}^{commit}"
STAGE="$(mktemp -d /opt/radon-provision/manual.XXXXXX)"
git --git-dir="$STORE" -c tar.umask=022 archive "$SHA" cloud scripts/utils/ib_operator_hold.py | tar -x -C "$STAGE"
RADON_BOOTSTRAP_CLOUD_ROOT="$STAGE/cloud" bash "$STAGE/cloud/scripts/bootstrap-control-plane.sh"
rm -rf "$STAGE"
# only when deliberately pinning an older privileged set:
printf '%s\n' "$SHA" > /opt/radon-provision/control-plane-floor
```

Deploy, bootstrap, operator, Gateway control and app runtime inline Python run with `-I`. Their
stdlib validators and process supervisors ignore caller working directories,
`PYTHONPATH`, and user site packages. Keep isolation when adding Python calls
to these entrypoints. Automatic sync checks all five candidate scripts before
executing the candidate bootstrap; a missing helper or isolation flag refuses
admission. The fixed-source admission check covers variable expansions, literal
Python paths and continued commands; source review remains required. See
[the admission runbook](../../docs/incident-runbook.md#control-plane-isolation-admission).
Privileged refresh applies the same check before installing shell helpers.
These checks also reject older bundles that omit interpreter isolation.

The five app-plane drop-ins run the container with the systemd notify
socket proxied: `radon-app-runtime run` spawns `notify-proxy` inside the
unit cgroup and mounts ITS socket as the container's `NOTIFY_SOCKET`. A
datagram sent from the container's own PIDs (in `system.slice/docker-*.scope`)
is dropped by systemd regardless of `NotifyAccess=`, so `Type=notify` +
`WatchdogSec=` work only through the proxy (R-429).

## Canonical Host Paths

`radon-nextjs.service` starts `/usr/local/bin/next-clerk-guard` inside its
container. The guard requires an exact publishable-key token in the baked
client assets before executing `bun run start`; an environment key that is
only a prefix of a baked key is rejected.

- Monorepo checkout: `/home/radon/radon`
- Cloud source: `/home/radon/radon/cloud`
- Immutable deploy support: `/home/radon/.radon-deploy-runners/<sha>.<run>/cloud`
- Canonical secrets: `/etc/radon/env` (regular file, mode `0640`, owner `root:radon`). Production loads env only from this file. `/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files in that directory.
- Seeding `/etc/radon/env` never reads a source the service account can
  replace. `post-setup.sh` sends the bytes on the ssh connection's stdin and
  installs them from a root-only `mktemp -d /root/...` staging directory, and
  the advice `setup-vps.sh` prints when the file is missing stages the
  template the same way. Never `install` or `scp` straight out of
  `/home/radon/radon` or `/tmp`: both follow the source.
- Staging media: `/var/lib/radon/media` (owner `radon:radon-media`; caddy is not in group `radon`). Root changes its mode only through an `O_NOFOLLOW` fd (`chmod_dir_nofollow`); ACL changes inside it, including recursive `-R -P` walks, run as `radon` via `setpriv`
- Control-plane rollback state (manifest, ready marker) in radon-owned `/var/lib/radon`: root restores it only through a pinned `O_NOFOLLOW` directory fd, writing a fresh `O_EXCL` temp then renaming it over the target (`restore_target`); never a by-name `rm` then `cp`
- Private research: `/var/lib/radon-private` is a root-owned `0700` anchor;
  its `research` child is radon-owned `0700`. The worker mounts that child
  read-write and API read-only at `/var/lib/radon/research`. Seed through the
  container mount; host user radon cannot traverse the anchor.
- Protected served media: `/var/lib/radon-public/media` (`root:caddy`, directory `0750`, files `0640`). No app bind mounts. The credential-free root-owned `media_publish.py` plus `radon-media-publish.service` and `.timer` publish bounded raster snapshots: the first deadline is 15 seconds after boot (immediate when enabled after that deadline), then 15 seconds after service inactivity. Runtime, timer accuracy and deferred batches also affect visibility. The legacy `.path` remains installed for rollback but stopped and disabled; setup and upgrades retire it before backfill and enable only the timer. On a host where systemd has already garbage-collected that unit, `reset-failed` on the absent `.path` is tolerated and only the `.service` gates `publish-caddy`; before 2026-10-23 that failure returned 75 on every deploy and left the live Caddyfile stale. Initial migration drains before the Caddy root switches; retries use a protected metadata cache. Every supported staging leaf is preserved regardless of age; source cleanup owns retention. More than 5,000 supported leaves fails before mutation. Actual source deletions mirror only after a complete scan; prior valid bytes survive rejected updates. See [public media publication](../../docs/operations.md#public-media-publication).
- Compatibility media symlink: `/home/radon/radon-cloud/media` -> `/var/lib/radon/media`
- Durable privileged deploy state: `/var/lib/radon-deploy` (root `0700` under root-owned `/var/lib`; never a child of radon-owned `/var/lib/radon`). The helper moves a transition journaled at the pre-move `/var/lib/radon/deploy` once, through a pinned `O_NOFOLLOW` fd, and bootstrap refuses while either holds one
- Root provision store (root's clone of the pinned remote):
  `/opt/radon-provision/radon.git`
- Control-plane manifest/readiness:
  `/var/lib/radon/control-plane-manifest.sha256` and
  `/var/lib/radon/control-plane-ready`

The legacy directory is not a code source. Do not symlink the whole
`/home/radon/radon-cloud` directory. Code paths, working directories, Compose,
drift audit, helpers, and units use the monorepo cloud path. Units load
`EnvironmentFile=/etc/radon/env`; the exception is `radon-mcp.service`, which
loads the stripped `/etc/radon/mcp.env` that `deploy.sh:write_mcp_env` derives
from it.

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
- Compose interpolation and service `env_file` both receive `/etc/radon/env`
  through `RADON_COMPOSE_ENV_FILE`.
- [Runtime planes](#runtime-planes) owns execution mode and required release
  image admission; per-unit drop-ins own the runtime overlay.
- `web/.env` contains only `NEXT_PUBLIC_*` build values and is mode `0600`.
  Never copy the complete production env into the web tree.
- Setup validates the stable env before dependency installation or builds.
- Host needs Bun 1.4.4 on radon PATH for staged Next builds (`deploy.sh` and `setup-vps.sh` `BUN_VERSION`).

**IB Flex / Gateway env (Hetzner `/etc/radon/env` mode `0640`, owner `root:radon`; moved from root `CLAUDE.md`):** `IB_FLEX_TOKEN`, `IB_FLEX_QUERY_ID=1422766` (blotter), `IB_FLEX_NAV_QUERY_ID=1442520` (Activity query "Equity Summary in Base"; carries THREE sections: NAV in Base, Cash Transactions and Transfers; don't repurpose for trade pulls), `IB_GATEWAY_MODE=cloud` (production; FastAPI must not own Compose; deploy preflight only), `RADON_MODE=hetzner`. The helper runs `/etc/radon/ib-gateway-compose.yml`, not a checkout compose path.

**Verify Flex query ids against the real env before trusting one written down anywhere** — a stale id documented here once pointed the runbook at a query that does not exist for this account. `IB_FLEX_FLOWS_QUERY_ID` is deliberately unset: `_flows_query_id()` falls back to the NAV id and `resolve_flows` reuses the one fetched document, so a run makes ONE Flex request. Setting it to a second id doubles the request rate against a token that has already taken a 24h-to-168h throttle embargo.

**Backblaze B2 (portfolio cold-archive, production required):** `RADON_ARCHIVE_S3_ENDPOINT`, `RADON_ARCHIVE_S3_BUCKET`, `RADON_ARCHIVE_S3_ACCESS_KEY_ID`, `RADON_ARCHIVE_S3_SECRET_ACCESS_KEY`, `RADON_ARCHIVE_S3_REGION` (+ optional `RADON_ARCHIVE_S3_PREFIX`). S3-compatible API to bucket `radon-archive`. Used by `radon-portfolio-archive.service` / `scripts/archive_portfolio_snapshots.py`. Not Cloudflare R2. Full contract: root `.env.example`, `docs/cloud-services.md` "Portfolio archive".

**Cloudflare Workers AI (Clairic report dates, optional, off by default):** `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` live in `/etc/radon/env` (root:radon `0640`, unquoted `KEY=value`), the gateway-only filtered model environment. Consumer services receive only the nonsecret feature flags. They take effect at the next gateway start. They are not in `cloud/config/required-env.txt` (a missing required key fails deploy preflight). The token is a Workers AI token with Read and Edit only. `CLAIRIC_DATES_ENABLED` and `CLAIRIC_DATE_SANITY_ENABLED` also default off; set `CLAIRIC_DATES_ENABLED=1` (and optionally `CLAIRIC_DATE_SANITY_ENABLED=1`) in that file, then restart `radon-model-gateway.service` or deploy. Behavior: [Dropbox research](../../docs/dropbox-research.md#clairic-report-dates-off-by-default).

They are intentionally left out of `mcp.env` (`deploy.sh` `MCP_ENV_KEYS` is the Clerk keys, including `CLERK_AUTHORIZED_PARTIES`, `ALLOWED_USER_IDS` and `RADON_MCP_*` only) and out of the newsfeed allowlist in `radon-app-runtime.sh` `render_env_file`.

Provisioning (app host, as root). Append via stdin. Never pass the token as a command argument:

```bash
cp -p /etc/radon/env /etc/radon/env.pre-clairic
cat >> /etc/radon/env
stat -c '%U:%G %a' /etc/radon/env    # root:radon 640
grep -c '^CLOUDFLARE_' /etc/radon/env  # 2
```

`cat` reads the two unquoted lines (`CLOUDFLARE_ACCOUNT_ID=...` and `CLOUDFLARE_API_TOKEN=...`) from stdin until EOF. Rotation: create a new token, replace the `CLOUDFLARE_API_TOKEN` line, restart `radon-model-gateway.service`, then revoke the old token.
