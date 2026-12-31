# Operations Runbook

Live-trading operational concerns: IB Gateway connection modes, background services, watchdogs, deploy flow. The authoritative developer runbook is [`CLAUDE.md`](../CLAUDE.md). The cloud-services architecture deep dive is [`docs/cloud-services.md`](cloud-services.md).

## Environment Variables

### Credential files

| File | Loaded by | Contains |
|---|---|---|
| `.env` (root) | python-dotenv | MenthorQ creds, Clerk JWKS / issuer / allowlist, optional local archive keys |
| `web/.env` | Next.js | `UW_TOKEN`, `EXA_API_KEY`, `CEREBRAS_API_KEY`, Clerk keys. Anthropic / OpenAI / xAI: CLI subscription grants only; their prepaid keys are never read. This file does not hold `GEMINI_API_KEY`. Gemini Decision 2 reads that key on the model gateway only ([docs/external-services.md](external-services.md)) |
| `~/.radon/secrets.db` + `secret_store.key` (host-local, never Turso) | FastAPI lifespan export — **store wins over `.env`** for registry names | Profile Credentials tab keys. Key loss = unrecoverable ciphertext. Runbook: [Encrypted credential store](#encrypted-credential-store-profile-credentials-tab) |

**API keys** live in `.env` files. Never `~/.zshrc` unless fallback.

### Clerk MFA (operator-scoped)

Clerk's MFA policy is "available/optional"; the operator account has TOTP enrolled, so Clerk challenges it on every sign-in, while demo trial users (same instance, no enrolled factor) sign in with the first factor only. Clerk enforces this server-side before minting a session JWT, so Next.js middleware and FastAPI Bearer auth need no MFA-specific code. Do NOT flip the instance policy to "required for all users" — that would force every demo signup through second-factor enrollment.

### Quoting `.env` values

**`.env` values with `$` need single-quoting.** Bash `set -a; . file; set +a` shell-expands `$VAR` under `set -u` and aborts silently from systemd. Single-quote (`PASS='RX$abc!xyz'`) or use systemd `EnvironmentFile=` / `python-dotenv`. See `feedback_env_file_shell_expansion.md`.

### Web app (`web/.env`)

```bash
# No Anthropic / xAI / OpenAI key: subscriptions only (absolute since
# 2026-10-26). The CLI grants under ~/.claude, ~/.grok, ~/.codex are the meter.
UW_TOKEN=
EXA_API_KEY=
CEREBRAS_API_KEY=                       # optional, last-rung model ladder

# Clerk authentication
# MFA is scoped to the operator account (Clerk policy "optional" + operator has TOTP enrolled),
# NOT required instance-wide. Clerk challenges any user with an enrolled factor, so the operator
# is MFA-gated while demo users (same instance, no enrolled factor) stay frictionless.
# Do NOT set the Clerk policy to "required for all users" — it would force MFA on every demo signup.
NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=pk_...
CLERK_SECRET_KEY=sk_...
NEXT_PUBLIC_CLERK_SIGN_IN_URL=/sign-in
NEXT_PUBLIC_CLERK_SIGN_UP_URL=/sign-up
```

### Root `.env`

The variable inventory is owned by the example files, not by this page:
[`.env.example`](../.env.example) (laptop and combined-host root),
[`cloud/.env.example`](../cloud/.env.example) (template for Hetzner
`/etc/radon/env`, including `RADON_HOST_ROLE` and the split-topology
`RADON_IB_REMOTE_*` block) and
[`cloud/config/required-env.txt`](../cloud/config/required-env.txt) (what the
deploy preflight refuses without). Production values: `IB_GATEWAY_MODE=cloud`,
`RADON_MODE=hetzner`;
`IB_GATEWAY_HOST` is loopback on a combined or broker host and the broker's
`10.0.0.4` on an app host. Read Flex query ids from the live env, never from a
doc ([environment owner](../cloud/CLAUDE.md#environment-handling)).

Seed `/etc/radon/env` through `cloud/scripts/post-setup.sh`, which stages the
bytes in a root-only temporary directory before installing them `0640
root:radon`. Do not hand root an `install`, `cp` or `scp` whose source sits in
the service account's checkout or in `/tmp`; all three follow the source, so a
link planted at either place turns the seeding into an arbitrary-file read or
write. `setup-vps.sh` prints the staged form when the file is missing.

**Host Node.js (2026-12-09).** `setup-vps.sh` installs NodeSource `22.24.0` exactly (`nodejs=22.24.0-1nodesource1`) and fails validation on any other `node --version`. A host that already had another Node build stays on that binary until setup is re-run, or until `apt install nodejs=22.24.0-1nodesource1`. The app and chart images keep the digest-pinned `node:22.23.4-bookworm-slim` OS base and overlay the upstream `node-v22.24.0-linux-x64.tar.xz` tarball (sha256 `d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2`). That runtime moves with the image deploy, separate from the host package.

**Host Bun (2026-10-22).** `setup-vps.sh` and `deploy.sh` require Bun `1.4.4` exactly (`BUN_VERSION`). Setup installs `bun@1.4.4` with npm when `bun --version` differs, and validation fails on any other version. `deploy.sh` `build_nextjs_at` refuses the release before teardown when the radon PATH is not that version. The production app container copies Bun from the digest-pinned `oven/bun:1.4.4` image and moves with the image deploy, separate from the host package. An existing host stays on its current Bun until setup is re-run or `npm install --global bun@1.4.4` lands on the deploy PATH. Claude Code's bundled Bun is a separate binary and is not this pin.


**Robinhood token file.** `ROBINHOOD_MCP_TOKEN_FILE` (production `/var/lib/radon/rh-mcp/rh-mcp.json`, `0600`, radon-owned, in a `0700` radon-owned dir that `radon-app-runtime.sh` binds read-write into the radon-api container and points the container's `ROBINHOOD_MCP_TOKEN_FILE` at; host timers and the API share this one store, so the rotating refresh token is never split) holds `access_token` / `refresh_token` / `client_id` / `expires_at`; the env vars `ROBINHOOD_MCP_TOKEN`, `ROBINHOOD_MCP_REFRESH_TOKEN`, `ROBINHOOD_MCP_CLIENT_ID` only bootstrap it on first run. The file is rewritten atomically by the client's refresh against `https://api.robinhood.com/oauth2/token/` — it cannot live inside the read-only env file, and it must never be committed. Access tokens expire ~3 days; with no credentials at all every ladder skips Robinhood and falls through to Yahoo.

`scripts/cta_sync_service.py` and `scripts/run_cta_sync.sh` parse `.env` values literally instead of shell-sourcing them, so unquoted secrets containing shell metacharacters (`$`, backticks, etc.) survive the scheduled CTA path.

**Service token.** `RADON_SERVICE_TOKEN` is the shared Next.js to FastAPI bearer. When set, `radonFetch` (`web/lib/radonApi.ts`) sends it as `X-Radon-Service-Token` and `is_trusted_service_request` (`scripts/api/auth.py`) admits the caller as a trusted service. It is set only on the demo deployment (Vercel `radon-demo` project plus the demo VM `.env`, same value in both; see `docs/demo-environment.md`). Leave it unset on prod: there the header is never sent and the API stays loopback/Clerk JWT gated.

### Read-only env capture and retention writes

`scripts/phase0_capture.sh` inspects `/etc/radon/env` before the retired
home env files in its env, database and client-ID sections. Secret-pattern
values remain redacted. Run the capture on the host through the operator
channel; do not publish unreviewed diagnostic output.

`db.retention.apply_policy_http` refuses non-Linux production writes before
credential lookup or HTTP, including margin-sample `DELETE ... RETURNING`
batches. The daily VPS timer remains the retention owner. Do not run a
production retention sweep from a laptop.

### Encrypted credential store (profile Credentials tab)

**The store wins over `.env`.** Keys entered in the profile Credentials tab
are AES-256-GCM-encrypted rows in a host-local SQLite file. Host mode defaults
to `~/.radon/secrets.db`; the production container pins
`/home/radon/radon/data/secret_store/secrets.db` on its persistent data bind
(`0600`, override `RADON_SECRET_STORE_PATH`). The store never leaves the host —
deliberately NOT Turso, so plaintext and ciphertext stay on the machine that
uses them (operator decision 2026-09-01, PR #125; no migration planned).
`radon-app-runtime` creates the `data/secret_store/` directory without
following symlinks (`0700`, owned by the app user) and exits 78 if the path
is a symlink or unusable.
Before Uvicorn starts, `scripts/db/migrate.py --boot` applies pending Turso
migrations in a killable child bounded at 20s. A real migration error blocks
startup. A Turso stall boots only when `data/schema_version.prod` shows the
schema is already at the release's newest migration; unverified schema fails
closed (exit 75) and systemd retries.
Then `scripts/secret_store.py` opens the configured store and
authenticates every encrypted row; a missing, replaced, or malformed key fails
the unit instead of starting credential-degraded. After that preflight, every
stored registry name is exported into `os.environ` over the deployed `.env`
value (`bootstrap_exported_names()` in
`scripts/api/routes/credentials.py`), and subprocesses inherit it. Rotating a
key in `.env` alone does nothing while a
stored value exists: rotate in the Credentials tab, or delete the stored
value first. The IB Gateway password is a rotation, not a plain save:
change it on the IBKR website first, then save it in the tab. FastAPI sends
it once over mTLS to the broker daemon (`POST /rotate-password`), which
writes `/etc/radon/ib-gateway/gateway.env` through the root writer
`radon-ib-gateway-credential` and restarts the Gateway once (one IBKR Mobile
push). The app store is updated only after the broker replies that it
wrote the file. If that store write then fails, the reply is 503
`CREDENTIAL_STORE_UNAVAILABLE`: the Gateway file already has the new
password and the store does not. Do not resubmit until the store is fixed.
A 409
(cooldown, 2FA lease, rotation running) saves nothing; an operator hold or
IBKR login throttle writes the file and defers the restart. Runbook:
`docs/spof-host-split.md` (rotate-password); the one-time broker cutover
that must precede the first rotation is its "Gateway env split cutover
(one time)" section.
The Next.js process that proxies a save also applies the per-request web keys
(`UW_TOKEN`, `CEREBRAS_API_KEY`, `EXA_API_KEY`; `LIVE_WEB_ENV_KEYS` in
`web/lib/setup/envFiles.ts`) to its own
`process.env` and `web/.env`, so they take effect without a restart. Another
Next.js instance (laptop vs Hetzner) still picks a change up only at its next
restart, and the boot-read Clerk / Turso keys always need one.
The tab also refuses a `TURSO_DB_URL` that is not `libsql://` or `https://`,
whose host is not under `*.turso.io`, or whose host differs from the
`TURSO_DB_URL` already in the environment;
point a deployment at a different Turso database by editing `.env` and
restarting, not from the tab. Deleting a stored secret does not unset the
already-exported value in the running process — it takes effect at the next
FastAPI restart.

The LLM regime collector runs as a non-root container dispatched by the
root-owned `radon-app-runtime`. Its systemd unit loads the encrypted master
key for protected staging, never for host checkout or virtualenv execution.
Its Profile group exposes OpenRouter, Artificial Analysis (including the fixed
model basket), Vast.ai, EIA and the SEC contact user agent. Stored values win
over `/etc/radon/env` on the collector's next run. The Artificial Analysis key
check in `scripts/credential_validators.py` calls the same free language-model
list as the collector, `/api/v2/language/models/free`, because the legacy
`/api/v2/data/*` paths return HTTP 410.

The subscription-token vault reuses this same store rather than adding a second
crypto system. `scripts/subscription_tokens.py` seals each agent CLI's OAuth
credential file verbatim under the registry names
`SUBSCRIPTION_TOKEN_ANTHROPIC`, `SUBSCRIPTION_TOKEN_CODEX`,
`SUBSCRIPTION_TOKEN_GROK` and `SUBSCRIPTION_TOKEN_ANTIGRAVITY`, and restores or
refreshes them on a timer. A store that fails to open is reported as
`store_unavailable` (exit 78), never as an empty vault. Runbook:
[`docs/subscription-tokens.md`](subscription-tokens.md).

**An unopenable store is reported, never silently skipped.** A store that fails to open after the preflight used to fall back to the deployed `.env` values without a word, so a rotated credential kept serving the stale one. `bootstrap_exported_names()` now surfaces the failure instead of degrading quietly. The setup flow's two env files (`web/lib/setup/envFiles.ts`) are written as a pair that rolls back, so an interrupted save can no longer leave one file updated and the other stale, and the setup token now expires after `SETUP_TOKEN_TTL_MS` (1h from first use, `web/lib/setup/setupToken.ts`), so an abandoned wizard cannot leave a credential-writing token alive for the process lifetime.

The first container cutover is a one-time migration: before any restart, copy
the live container's `~/.radon/secrets.db` and its exact matching key into
`data/secret_store/`, verify every row decrypts there, and only then install the
encrypted credential and restart. Never let the `--rm` container disappear
first. Both host and container units pin the same persistent database path so
runtime-mode rollback cannot select a different store. Production rejects a
different `RADON_SECRET_STORE_PATH` while `RADON_MODE=hetzner`, and the
container wrapper checks that invariant before removing the running container.
`data/secret_store/` and the repo-root operator recovery key are gitignored.

Failure modes (REL-217/REL-218, 2026-09-03): any store-constructor failure —
`SecretStoreError` or OSError-class (key-file path is a directory, permission
denied) — surfaces as HTTP 503 `CREDENTIAL_STORE_UNAVAILABLE`, never a raw
500. The setup wizard's `.env` materialization (`web/lib/setup/envFiles.ts`)
is quote-continuation aware: multiline quoted values already in the file are
preserved verbatim, and a value neither dotenv dialect can encode is dropped
from the env write and reported as an `env_refused` outcome while setup still
completes (the encrypted store keeps the value; REL-216).

**FastAPI keep-alive.** `radon-app-runtime` launches the radon-api container's uvicorn with `--timeout-keep-alive 75` so the API outlasts the Next.js fetch pool's idle sockets; a shorter server idle timeout closes sockets Next.js still reuses, which surfaces as intermittent 502s. `cloud/tests/test_keepalive_ordering.py` pins the ordering across Caddy, Next.js and uvicorn.

**Master key.** Resolution order: systemd credential
`radon-secret-store-key` in `$CREDENTIALS_DIRECTORY`, then the key file at
`$RADON_SECRET_STORE_KEY_FILE` (default `~/.radon/secret_store.key`,
auto-generated 0600 on first use). Production loads
`/etc/credstore.encrypted/radon-secret-store-key` with
`LoadCredentialEncrypted=` in exactly five units, each run through
`radon-app-runtime` by its `runtime-container.conf` drop-in: `radon-api`,
`radon-subscription-vault`, `radon-ai-cycle`, `radon-ai-cycle-backfill` and
`radon-aa-frontier-refresh` (DS-2026-10-05-05). The root container wrapper
validates the decrypted value is a regular, non-symlink 32-byte file, stages a
copy under `/run/radon-app-runtime/credentials/<unit>/`, and mounts only that
directory read-only into that unit's container. The four store jobs get
`data/secret_store` and their own state (`~/.radon/ai-cycle`, or the broker
socket directory `/run/radon-subscription-vault`), never the rest of `data/`,
media, the 2FA lease or any CLI grant. `radon-subscription-tokens` runs the
agy, grok and codex CLIs as `radon` and holds no key: it reaches the four CLI
credential slots through the `radon-subscription-vault` broker socket, and the
broker serves nothing else from the store.
`cloud/tests/test_ds_secret_store_key_units.py` fails CI if any unit loads the
key without the root wrapper. The key is never passed through Docker
arguments or environment values; the staged plaintext is removed by
`ExecStopPost` after the container stops. The wrapper runs the container
with Podman (`--cgroups=split`, so it lives in the unit's own cgroup) when
`/usr/bin/podman` exists, and falls back to Docker otherwise or when
`RADON_CONTAINER_ENGINE=docker`; credential staging is identical on both
(REL-087).

**Container environment rendering (REL-158 / R-438).** Before an app
container starts, the wrapper renders a private temporary environment copy,
checks rendering and newsfeed allowlist-filter errors, and atomically publishes
the complete 0600 file. Failure exits 71 without starting the container or
overwriting its previous rendered copy. An empty successful newsfeed allowlist
is permitted; a failed filter is not.

The container notify proxy accepts only `READY=1`, `WATCHDOG=1` and `STATUS=`
notices (REL-158 / R-439). It drops lifecycle, PID and timeout-control fields,
including those mixed into an otherwise valid datagram. The proxy socket stays
0600 and is owned by the container user.

Gateway status receives `RADON_DEPLOY_SHA` only from the managed runtime
after validating the already-selected gateway image repository and full SHA.
Its reported version must match that immutable image; caller/host dotenv values
and a later checkout lookup cannot replace the identity.

Preparatory model-cache migration and CLI-export containers remove inherited
`NOTIFY_SOCKET`; they cannot replace the service's main PID with a short-lived
Podman conmon. The foreground runtime retains its filtered notify proxy.
Before prestage allocation, after exact image pulls and just before teardown,
`sudo /usr/local/sbin/radon-app-runtime check-model-space` checks fixed destination
filesystems using UID1000-available bytes (`f_bavail`) and available inodes.
Root-reserved blocks do not count. The shared 4KiB-volume budget is
5352789888 bytes/3209 inodes, including archive/tree peaks from the pinned
per-release CLI bounds (enforced at export and CI-checked against the exact
image), pinned model-cache assets not already present at their digest (+545128448
bytes when absent) and an explicit 1GiB/1024-inode runtime/recovery margin.
Unchanged client payloads are hardlinked into the new SHA; retention keeps the
selected release plus the previous one once older releases age past two hours.
No threshold override or data pruning occurs; insufficient or unknown capacity
refuses before stopping consumers and never triggers a fallback host build.
Promotion repeats the capacity check. Recovery instead hash-verifies existing
immutable clients/exports, without allocating another payload or applying the
fresh-install threshold. Missing/corrupt recovery artifacts fail closed.
Cache-ref failures remove temporary files, preserve canonical refs and report
a safe errno name with exit78; they never reset provider pacing state.

Optional prestage defers without worktree allocation or a prestage marker when
the old control plane lacks the exact read-only disk-check sudo grant. Normal
deployment remains mandatory after trusted control-plane sync; an available
checker refusing capacity returns78 and cannot become a fallback build.

First-cutover model rollback preserves the independent privileged floor,
canonical legacy files omitted from the old manifest, and pending recovery
receipts. Temporary `/etc/radon` hardening has a root-owned, fsynced permission
intent so kill/reboot retries recover its exact original mode without widening
unrelated directories. See [model gateway rollback](model-gateway.md#upgrades-and-rollback).

**Container stop (2026-09-25).** Each app drop-in runs
`ExecStop=radon-app-runtime halt %n <grace>`, which stops the container by
name through the engine (`stop --time <grace>`: SIGTERM to the container
init, SIGKILL after the grace) before systemd signals the foreground
`podman run` client. Stops previously relied on that client proxying
SIGTERM; it intermittently never arrived (app logged no SIGTERM, kept
working until the 90s SIGKILL), and the deploy helper's 60s inactive wait
rolled six deploys back. Graces: 30s for api, nextjs, monitor and newsfeed,
5s for relay (`TimeoutStopSec=10`), 110s for research (150s helper wait).
`cloud/tests/test_container_stop_delivery.py` pins grace + 5s inside both
the unit's `TimeoutStopSec` and the helper wait. A missing container is
success (ExecStop also runs after a crash); one that survives a failed stop
exits 75. `ExecStopPost` still reaps.

**Bind-source identity.** Before the engine mounts a host directory,
`radon-app-runtime` records its device, inode, and inode generation
(`FS_IOC_GETVERSION` when the filesystem provides it) and re-resolves that
identity as the last step before the engine starts. ext4 reissues a just-freed
inode to the next mkdir, so device and inode alone would accept a directory
replaced after validation. A symlink, an unexpected owner, or a generation
mismatch exits 78 and does not start the container. A filesystem that does not
implement the ioctl keeps the device and inode check.

**Subscription credential binds.** Only `radon-model-gateway` receives the
operator CLI grant directories, and only when each directory exists:
`/home/radon/.grok`, `/home/radon/.codex`, `/home/radon/.claude`,
`/home/radon/.gemini/antigravity-cli` and `/home/radon/.gemini/config`.
Those binds are read-write inside the gateway. `HOME=/home/radon` stays pinned.
`radon-api`, `radon-newsfeed`, `radon-research`, `radon-nextjs` and
`radon-marketdesk` do not mount provider grants. They receive the private
inference socket read-only and `RADON_MODEL_GATEWAY_REQUIRED=1`. `radon-api`
also receives the management socket read-only. Do not mount provider grants
into a consumer to repair a model failure. Next.js still hosts
`/api/newsfeed/explain` and `/api/assistant`, which call the gateway. The
retired `/api/newsfeed/share` route returns `410` without a model call.
Never the whole home directory, and never into the relay. Provider CLIs are
the gateway image's pinned binaries, not a host `~/.local/bin` mount. The
retired Gemini CLI `oauth_creds.json` is not a mounted grant.
The shared model ladder must never fall back to a prepaid key: the opt-in flag was removed,
and `radon-app-runtime` strips prepaid Anthropic, xAI and OpenAI keys from
every container. It also strips provider tokens and model API keys from every
container except the gateway. Funding a prepaid wallet does not recover a
missing subscription. Billing policy stays in
[the subscription auth owner](oauth-subscription-auth.md#radon-http-model-ladder-server).
The gateway keeps the grant files live
([subscription-tokens.md](subscription-tokens.md),
[model-gateway.md](model-gateway.md)).

The staged copy is `root:radon-secrets 0040` in a `root:radon-secrets 0050`
directory, and the container is granted that gid at start with
`--group-add` (R-619). The containers run `--user radon`, so a copy owned
by uid `radon` would be readable by anything else that account can start; the
owner bits are empty and only root can grant `radon-secrets`, so the delivery
channel is one the `radon` account cannot open for itself. `radon` is never a
member: `setup-vps.sh` creates the system group and refuses to continue if it
finds the account in it, and `radon-app-runtime` exits 78 before staging
anything if the group is missing or `radon` has joined it. Adding the
`radon-panic-index` service/timer pair to the setup-vps inventory does not
change this staging path, the `radon-secrets` group, or docker-group stripping.

R-619 scope, stated narrowly: the staging channel protects the key from the
host `radon` account only while nothing else hands that account the same 32
bytes. Two things still do, and neither is closed by this channel. First, a
plaintext copy of the master key at
`/home/radon/radon/data/secret_store/secret_store.key`, owned by `radon`, named
by `RADON_SECRET_STORE_KEY_FILE` in `/etc/radon/env` (the seed the credstore
was encrypted from). Remove it with the cutover below. The writable Antigravity
grant no longer shares the API container that holds the key group. That grant
is on `radon-model-gateway`, which does not receive the secret-store master key.
The vault broker remains the key holder. Do not put the Antigravity directory
back on `radon-api`.

**Secret-store key cutover (operator, once, after 16:00 ET and only once the
DS-2026-10-05-05 deploy is green).** Before that deploy the four units still
receive the key as `User=radon`, so removing the file would close nothing. No
unit needs the file: every key-loading unit resolves the systemd credential
first. After the env line is gone, a `radon` shell that opens the store falls
back to `~/.radon/secret_store.key`, which is a different key, so never open
the production store from a shell (the rule in
[subscription-tokens.md](subscription-tokens.md#sealing-a-freshly-created-credential)).

```bash
# as root on the app host
systemctl cat radon-ai-cycle.service radon-ai-cycle-backfill.service \
  radon-aa-frontier-refresh.service radon-subscription-vault.service \
  | grep -c '^ExecStart=/usr/local/sbin/radon-app-runtime run %n$'   # expect 4
systemctl enable --now radon-subscription-vault.service
systemctl is-active radon-subscription-vault.service                # active
systemctl start --no-block radon-subscription-tokens.service
# after it finishes (minutes; it probes each CLI):
journalctl -u radon-subscription-tokens.service -n 20 --no-pager   # no store_unavailable
# the plaintext seed copy of the master key, and the env line that names it
shred -u /home/radon/radon/data/secret_store/secret_store.key
cp -p /etc/radon/env /etc/radon/env.pre-ds0505
sed -i '/^RADON_SECRET_STORE_KEY_FILE=/d' /etc/radon/env
grep -c '^RADON_SECRET_STORE_KEY_FILE=' /etc/radon/env               # expect 0
stat -c '%U:%G %a' /etc/radon/env                                    # root:radon 640
systemctl start radon-aa-frontier-refresh.service
journalctl -u radon-aa-frontier-refresh.service -n 20 --no-pager     # exits 0
shred -u /etc/radon/env.pre-ds0505
```

Verification: `curl -fsS http://127.0.0.1:8321/health` answers and the Profile
Credentials tab lists its keys; `radon-subscription-tokens` reports no `store_unavailable`;
`ls /home/radon/radon/data/secret_store/` shows `secrets.db` only. Rollback:
the master key is still in `/etc/credstore.encrypted/radon-secret-store-key`,
so no key is lost. If a unit needs the host fallback back, recreate the file
from it as root (`systemd-creds decrypt --name=radon-secret-store-key
/etc/credstore.encrypted/radon-secret-store-key
/home/radon/radon/data/secret_store/secret_store.key`, owned `radon:radon`,
owner-only) and restore the env line from `/etc/radon/env.pre-ds0505`.
Doing that reopens the gap. `/home/radon/.radon/secret_store.key` is a
different key for an unrelated legacy store; this cutover does not touch it.

`radon` is deliberately NOT in group `docker` (root-equivalent on this
host): `setup-vps.sh` never adds it and strips a membership left by an
older provision (`gpasswd -d radon docker`); Gateway compose calls go
through the root-owned `radon-docker-gw` shim instead. **Operator (live
hosts provisioned before this change):** run `sudo gpasswd -d radon docker`,
then verify with `id -nG radon` (no `docker` in the output).

**No GitHub credential on the VPS (2026-10-03).** `setup-vps.sh` clones the public repo over anonymous HTTPS and never generates `/home/radon/.ssh/id_ed25519`; the old unregistered key was deleted. Do not add a GitHub SSH or deploy key for `radon`.

**The MCP env is published by root (2026-10-18).** `/etc/radon/mcp.env` is
the public MCP auth boundary: `radon-mcp.service` terminates anonymous
internet traffic and loads it for the Clerk verification inputs and the
operator allowlist. It is now `root:radon` `0640` at both writers.
`setup-vps.sh` publishes that ownership directly; every deploy republishes it
through `sudo -n /usr/local/sbin/radon-deploy-root publish-mcp-env`, whose
source (`/etc/radon/env`) and destination are root-side constants the caller
cannot supply, and which refuses a symlinked or group-writable canonical env
and a destination that is not a regular file. The sudoers grant for that verb
ships in the bundle the control-plane sync installs, so the first deploy after
this release still takes `deploy.sh`'s unprivileged write; every later one
uses the verb and refuses rather than falling back. Recovery after a hand-edit
of `/etc/radon/env`: run the verb as root. Contract:
`cloud/tests/test_mcp_env_ownership.py`.

### Public media publication

The newsfeed writes staging files under
`/var/lib/radon/media`; application mounts keep their existing paths and modes.
Caddy serves independent snapshots under `/var/lib/radon-public/media`, owned
by `root:caddy` with directory mode `0750` and file mode `0640`. No application
container mounts that tree. The credential-free, root-owned
`radon-media-publish.service` copies canonical PNG leaves, never links or
subdirectories. It pins directory and file descriptors, verifies source ownership
and a stable single-link regular file, bounds file/count/byte work, and replaces
each destination atomically. Existing filenames and `https://media.radon.run/`
URLs are preserved. Private research media continues through its existing
subscriber API and is independent of this public tree.

The timer's first deadline is 15 seconds after boot, so enabling it after that
deadline starts publication immediately. Later runs wait 15 seconds after the
service becomes inactive, handling incomplete writes and deferred batches
without burst-triggered starts. Visibility also depends on publisher runtime,
timer accuracy and deferred batches.
The legacy `.path` artifact remains installed for rollback but is stopped and
disabled; fresh setup and upgrades do not enable it. If systemd has already
garbage-collected it, the backfill tolerates `reset-failed` failing on the
absent `.path` and gates only on the `.service`. A protected index avoids
rereading unchanged image bytes. Each batch reserves at most 256 MiB for attempted
source and destination reads, including failed reads and one-byte growth sentinels; each image
at most 80 MiB, and source enumeration stops at 20,000 entries. Initially oversized files are rejected before opening. The producer in
`scripts/newsfeed/media.js` decodes and re-encodes source formats as single-frame
PNG under a 16,000,000-pixel bound. The publisher independently checks PNG
chunk framing, CRCs, IHDR dimensions and terminal IEND with no trailing bytes;
it does not decode image pixels as root. Non-PNG extensions and malformed or
oversized PNGs are rejected, with prior published bytes retained. The publisher
preserves every supported leaf still present in staging, including older files.
Staging cleanup alone owns its 90-day/5,000-file retention policy. More than
5,000 supported source leaves fails before any public copy or removal rather
than selecting a subset of existing URLs. Only actual staging removals are
mirrored, after a complete successful scan. Invalid replacements
retain the previous approved bytes; an unavailable or replaced staging directory
never triggers deletion. Images that remain deferred are retried on the next fire.
Failures are visible through systemd and the existing unit watchdog; this root
service has no production database credentials and writes no service-health row.

Rollout installs the publisher and service/path/timer through the verified
control-plane bundle. Before the new Caddy root can become live, `publish-caddy`
stops and disables the legacy path, synchronously drains up to 20 cached batches,
clears prior service/path failures, and enables only the timer.
A failed or incomplete initial migration leaves the previous Caddy configuration
active. A large backlog can be advanced by running the installed publisher as
root; exit 75 means another bounded batch is needed. Fresh-host setup uses the
same drain-before-switch order. Source compatibility paths and legacy reader
ACLs remain available during this rollout.

Rollback restores the reviewed previous Caddy configuration through the standard
release rollback, then root may stop and disable `radon-media-publish.path` and
`radon-media-publish.timer` after confirming the old root is serving. Keep both
the staging and protected trees intact during rollback. Do not point the producer
at the protected tree or recursively change ownership of staging. B2 backup keeps
using staging; restored files return there and pass through publication again.
Contract: `cloud/tests/test_media_publication.py`.

**Privileged file-op hardening (2026-09-20).** `setup-vps.sh` stages
root-installed artifacts from committed git blobs (`git cat-file`) rather
than the working tree, and refuses to publish `mcp.env` through a
non-regular destination (writes to a temp file, then atomic rename). The
security loops' post-run hook (`scripts/runner/hooks/security_post.sh`)
refuses a symlink at the phase report path and at its private scratch before
reading them, and pins GitHub's known host key in a fresh `mktemp` file for
every push. Contracts:
`cloud/tests/test_setup_vps_privileged_paths.py`,
`scripts/tests/test_runner_security_hooks.py`.

**Provisioning provenance.** Follow the [setup provenance owner](cloud-control-plane.md#setup-provenance)
for the trusted-release prerequisite, provenance refusal conditions, and the
boundary between provisioning and live control-plane refresh. Setup and the
root helper read installed bytes from root's own clone of the pinned remote,
`/opt/radon-provision/radon.git`, never the radon-owned checkout store.
Both refuse a privileged install from a commit older than the one recorded in
`/opt/radon-provision/control-plane-floor`.

**Isolated responder code (DS-2026-10-17-16).** `setup-vps.sh` and every
`install-units` publish `/usr/local/lib/radon/grok-responder` from that same
provision store. The optional unit executes that root-owned tree. The account
clone stays the writable worktree. A host that already finalized the responder
still runs the old unit until root reruns
`setup-grok-responder-account.sh` from a trusted stage of the deployed commit.
The `ready` marker selects that refresh. Procedure:
[`docs/grok-page-responder.md`](grok-page-responder.md#root-owned-responder-code-ds-2026-10-17-16).

**Newsfeed least privilege.** `radon-newsfeed.service` runs Chromium against
third-party web content. Chromium keeps its own sandbox: the container runs
under `--security-opt seccomp=/etc/radon/seccomp/chromium.json` (source
`cloud/config/seccomp/chromium.json`: the engine default from moby/profiles
plus `clone`/`unshare`/`setns`/`chroot` for the namespace sandbox, the
addition jessfraz's `chrome.json` makes), without host IPC, with a 512m
private `/dev/shm`. The runtime refuses to start the unit (exit 78) if the
profile is missing, and the same exit when its directory or the profile
itself is a symlink, is not owned by root, or is writable by group or other:
`/etc/radon` is radon-writable (`root:radon` 1770), so the profile directory
is the component an unprivileged account could plant. If a legitimate
install leaves either one group-writable, re-run
`cloud/scripts/setup-vps.sh` rather than loosening the check.
If the host still refuses the sandbox at launch,
`scripts/newsfeed/browser.js` retries with `--no-sandbox` and logs
`chromium sandbox unavailable`; `PLAYWRIGHT_CHROMIUM_SANDBOX=0` in
`/etc/radon/env` forces that mode. Also,
`radon-app-runtime` hands it a filtered env file — only the keys the
newsfeed code reads (`NODE_ENV`, Turso, media, `PLAYWRIGHT_CHROMIUM_SANDBOX`,
and `RADON_NEWSFEED_*`), never provider tokens or model API
keys and never the full production secret set, and starts its
container on an isolated bridge network (egress only) instead of the host
stack every other unit uses. Adding an env var the newsfeed needs means
extending the allowlist in `render_env_file`; the contract tests in
`cloud/tests/test_app_runtime.py` pin both behaviors.
The exact `MARKETDESK_FIREBASE_REFRESH_TOKEN` seed also enters this unit for
TheMarketEar renewal, bound to `THEMARKETEAR_EMAIL` and the shared Firebase
project. The newsfeed owns a separate 0600 rotated grant in
`data/newsfeed-firebase.json`; no research-private mount is added. Chromium
receives none of these credentials in its environment. The six-hour renewal
requires an advanced product-cookie expiry and real premium content; see
[the authentication owner](cloud-services.md#newsfeed-themarketearcom--self-contained-headless-flow).

**App startup and rollback images.** The nextjs container starts through
`next-clerk-guard`, which requires the runtime Clerk publishable key to match
an entire key token in the baked client bundle before starting Next.js.

Pre-pull skips the second layer fetch when the exact SHA set (python, node,
gateway) is already local unless a registry digest confirms a rebuilt tag.
An unreachable registry is not a rebuild. Which tags a prune may delete is the
[app image prune](#app-image-prune) procedure.

There is no escrow, and `secrets.db` is
bound to its key by fingerprint (`key_binding` table): with rows present and
the key file missing, the store refuses to open rather than minting a new key
over them, and a replaced key refuses writes. Every `/credentials` route then
answers 503 `CREDENTIAL_STORE_UNAVAILABLE`. Recovery is to restore the
original key, or delete the configured `secrets.db` and re-enter every
credential. Back up the exact key together with `secrets.db`; any local
recovery copy must be mode `0600` and gitignored. Field inventory:
`scripts/credentials_registry.py`. Implementation: `scripts/secret_store.py`.

**Validation is throttled.** Saving (`PUT /credentials/{service}`) and the
dry-run check (`POST /credentials/{service}/validate`) both run the vendor
validator, which can hold a thread for up to `SLOW_LOGIN_TIMEOUT_S` (90s on
the browser-login services). The route bounds it: at most
`VALIDATOR_CONCURRENCY` (2) validators in flight per process, and one run per
service per `VALIDATOR_COOLDOWN_S` (5s). A request inside the window gets
`429` with `Retry-After` and code `VALIDATION_COOLDOWN`, and makes no vendor
call; on the PUT path nothing is stored. Constants and the chokepoint
(`_run_validator`) live in `scripts/api/routes/credentials.py`. Vast.ai returns
HTTP 404 with `error=auth_error` for a rejected bearer key; its validator
classifies that explicit provider response as invalid so Profile blocks the
save, while unrelated 404 and transport failures remain retryable errors.

**A validator diagnostic is scrubbed whole, then bounded.** Browser-login
validators return the child process's own output, which can quote a
credential. `_safe_detail` in `scripts/credential_validators.py` substitutes
the values that run passed the child by exact match, then runs the shared
pattern scrub, and only then trims the message to its last 200 characters.
The order matters: trimming first can cut away the `KEY=` or provider prefix
every pattern keys on while leaving the secret's tail, so nothing matches
what remains, and the result reaches the authenticated credentials response
and the unit journal. The exact-match pass covers the case no pattern can --
a third-party exception quoting a bare password with no assignment shape.
Both the success and the failure branch go through that one helper.

**Values are validated at the persist chokepoint.** `PUT
/credentials/{service}` rejects values the process environment cannot hold
(NUL bytes, unencodable text) before anything is written, and both env-export
sites skip-and-log a bad stored row the same way the undecryptable-row path
does, so a legacy row can never abort the FastAPI lifespan bootstrap
(`scripts/api/routes/credentials.py`).

### First-run setup wizard (`/setup`)

Setup token, credential validation, registry/backend and completion failures appear in persistent dismissible toasts. Correct the values and retry with the wizard controls; dismissing a toast does not change validation or enable completion. Successful validation and stored credential outcomes remain in the wizard.

With NO Clerk key configured and no completion latch, the whole app collapses
to `/setup` plus its API: other pages redirect there and other APIs return
503 `SETUP_MODE` (`web/middleware.ts`, `web/lib/setup/setupMode.ts`). The
wizard is gated by a one-shot token printed to the console that launched
Radon (`RADON_SETUP_TOKEN` overrides it for automation; only read while no
Clerk key is set); `POST /api/setup/complete` consumes it, so a replay is
rejected. It writes collected values into the secret store AND materializes
root `.env` / `web/.env` (`web/lib/setup/envFiles.ts`: Next.js and
python-dotenv need real files at boot). Values are quoted per consumer,
python-dotenv dialect for the root `.env` and `@next/env` dialect for
`web/.env`; a value neither dialect can encode (a newline, or a quote or
backslash mixed with `$`) is refused with an error instead of being written,
so enter it in the Credentials tab or by hand. Writes are temp-file + rename
(never truncate-in-place) and every duplicate occurrence of a managed key is
rewritten. Only the web subset (`WEB_ENV_KEYS` in `envFiles.ts`: the Clerk
keys, Turso, and the model and data API keys) reaches `web/.env`.

**Completion latch.** Completion writes `<repo root>/.radon/setup-complete`
(0600, gitignored) and sets `RADON_SETUP_COMPLETE=1` in the running process;
`web/instrumentation.ts` re-promotes the marker into that flag at every Node
boot (Edge middleware reads only the flag). Setup mode ends the moment the
latch is set, not at restart: until the stack is restarted with the Clerk
keys loaded, every page and API answers 503 `AUTH_MISCONFIGURED` ("Restart
the stack") and the setup APIs answer 403 `SETUP_ALREADY_COMPLETE`. After that
restart the setup surface hard-refuses with 404. Completion returns 500
`SETUP_REPO_ROOT_INVALID` unless the directory above `web/` holds both
`package.json` and `web/package.json`. To re-run the wizard, delete the
marker and unset `RADON_SETUP_COMPLETE` while the Clerk keys are still
absent. The wizard can never activate while any Clerk key exists, so
production is untouched.

## IB Gateway

`IB_GATEWAY_MODE=cloud` is the only deployed mode: lifecycle is owned by `/usr/local/bin/radon-ib-gateway-control` on the broker; FastAPI performs TCP/API health checks only and reports `service_state=reachable`; a local restart returns 503. FastAPI has no other Gateway mode and no longer reads `IB_GATEWAY_MODE`; the deploy preflight still refuses any value but `cloud`.

**2FA-aware restart.** After every restart, IB Gateway sits at the IBKR Mobile push prompt with the API socket already open, so port probes alone falsely report success. FastAPI never cycles the Gateway, so it has no restart ladder. `/health` exposes `auth_state` (`authenticated | awaiting_2fa | unreachable | unknown | remote`), `service_state` (`healthy | unhealthy | starting | reachable | unknown`), `upstream_dead`, and `restart_backoff` (push lock holder/TTL, `applicable: false`). Schema-v2 `/status` treats nested broker degradation (`awaiting_2fa`, `upstream_dead`, unhealthy service) as aggregate-down even when FastAPI returns HTTP 200, and treats cloud-mode `reachable` as healthy. `POST /ib/reset-backoff` is the operator escape hatch after manually approving 2FA. **Watchdog stuck-2FA self-heal (2026-05-20):** after 3 consecutive `auth_state=awaiting_2fa` cycles with no active push or scheduled retry, the watchdog acquires the cross-process lease and invokes the fixed `radon-ib-gateway-preheld-restart.service` adapter. The adapter consumes that exact lease once and calls `/usr/local/bin/radon-ib-gateway-control`; boot, admin, operator, and laptop cloud starts use the same helper. Never run raw Docker or unmanaged `systemctl restart radon-ib-gateway.service` when the helper is installed.

**IBKR operator hold.** The Gateway shares the operator's IBKR username, so it kicks any operator login. On the broker as root, `radon ib release` (installed by `setup-vps.sh install_ib_hold` as `/usr/local/sbin/radon-ib-hold`, with the hold CLI it runs staged root-owned at `/usr/local/lib/radon/ib_operator_hold.py`) holds the Gateway logged out until `radon ib resume`. Every start path refuses while it is held. Runbook: `docs/ib-gateway-recovery.md`.

**Hetzner control boundary.** `radon-ib-gateway.service`, the watchdog adapter, admin controls, boot, and operator commands all call the installed monorepo helper at `/usr/local/bin/radon-ib-gateway-control` (sourced from `/home/radon/radon/cloud`). FastAPI runs with `IB_GATEWAY_MODE=cloud` and must not inspect or mutate the production Compose project directly. The compose body the helper runs is the control-plane artifact `/etc/radon/ib-gateway-compose.yml`. Secrets are loaded from `/etc/radon/env` (`0640` root:radon); the IB Gateway container alone reads the root-only `/etc/radon/ib-gateway/gateway.env` (built by `radon-ib-gateway-credential migrate`). `/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files in that directory. Root demotion of the helper must run from a radon-readable cwd (never leave cwd as `/root`). <!-- pragma: allowlist secret -->

Caddy is not in group `radon` (that gid reads the env file). `media.radon.run` serves protected snapshots from `/var/lib/radon-public/media` via group `caddy`. Legacy `radon-media` staging read ACLs remain during rollout and rollback; publication never changes source ownership or permissions. For permission errors, inspect the publisher unit and the affected leaf rather than recursively changing staging ownership.

**ib_insync request bounding.** `ib_insync` has no built-in timeout on its async API calls — `qualifyContractsAsync`, `reqHistoricalDataAsync`, and `reqMktData` will block forever when the gateway is logged in but the user session isn't authenticated (the 2FA-pending state). Any script that imports `ib_insync` directly must wrap each await in `asyncio.wait_for(..., timeout=15)` and pre-check `auth_state == "authenticated"` against FastAPI `/health` before instantiating `IB()`. `cri_scan.py` is the reference implementation.

**Client ID ranges.**

| Range | Usage |
|-------|-------|
| 0–9 | FastAPI IBPool (sync=3, orders=4, data=5) |
| 10–19 | WS relay |
| 20–49 | Subprocess scripts AND monitor_daemon handlers — always `client_id="auto"` |
| 50–69 | Scanners |
| 90–99 | CLI |

As of 2026-05-20 monitor_daemon handlers (`fill_monitor`, `journal_sync`) use `client_id="auto"` too — the prior 70/71/72 hardcoded daemon range left them one CLOSE_WAIT socket away from "client id already in use" on every transient gateway hiccup. The auto-allocator rotates around in-use IDs.

**Troubleshooting.**

```bash
# Health (from the laptop over the tailnet)
curl -s http://radon-app:8321/health | python3.13 -m json.tool
# Gateway reachable from the app host?
ssh root@radon-app "bash -c 'echo > /dev/tcp/10.0.0.4/4001' && echo OK"
# Connections on the broker
ssh root@radon-broker "ss -tnp | grep 4001"
```

Operator Gateway control is `ssh root@radon-broker radon ib status|release|resume` and the admin panel; see [Gateway recovery](ib-gateway-recovery.md).

Connection troubleshooting lives in [`docs/ib-connection-troubleshooting.md`](ib-connection-troubleshooting.md).

## Background Services

Knowledge golden eval (`radon-knowledge-eval.timer`) is a nightly VPS oneshot
that is **not enabled**. `setup-vps.sh` skips it on every run. The checked-in
baseline is already a live snapshot (`placeholder: false`). Leave the timer
off while `scripts/knowledge/golden_set.json` is `draft: true`. Dated JSON
lands in `/var/lib/radon/knowledge-eval`. A hit@5 or MRR regression fails the
unit. Enable steps: [`cloud-services.md`](cloud-services.md#knowledge-golden-eval-radon-knowledge-evaltimer).
Contract: [`knowledge-embeddings.md`](knowledge-embeddings.md).

Hetzner host systemd is the production surface. Laptop plists in `config/` are ops-only (pull from or watch the VPS); no laptop plist runs a collector. VPS `radon-flow-refresh.timer` owns hourly scanner/discover/flow during ET RTH.

**Nightly agent loops on the Mac mini.** All seven nightly agent loops (reliability, testing, ci-performance, performance, documentation, security, security-deepsec) run on the one-file runner: `scripts/runner/run_loop.sh <loop>` with `scripts/runner/loops/<loop>.env`, installed root-owned in `/usr/local/radon-runner` by `scripts/runner/install.sh` as the LaunchDaemon `com.radon.runner.<loop>`, which runs as the hidden unprivileged user `_radonbot` ([docs/runner.md](runner.md)). Each night the runner deletes and re-clones `main` into `/Users/_radonbot/radon-runner/work/<loop>`, runs the agent with the loop's prompt from `.claude/runner-prompts/<loop>.md`, and pages Pushover. The per-loop wrappers (`scripts/<loop>_nightly.sh`, `~/radon-weekend/<clone>`, `.weekend-runner.lock`, `.radon-<loop>-runner` markers, split gitdirs, per-loop venvs) are retired. The `Fires` column is each loop env's `SCHEDULE_HOUR:SCHEDULE_MINUTE`. A loop that sets `SCHEDULE_WEEKDAYS` (launchd weekday, Sunday is 0) also lists those days; the others fire every day.

| Loop | Fires (local) | Clone | Runner / daemon | Issue label |
|---|---|---|---|---|
| reliability | 00:00 | `/Users/_radonbot/radon-runner/work/reliability` | `scripts/runner/run_loop.sh reliability` / `com.radon.runner.reliability` LaunchDaemon | `reliability-nightly` |
| testing | 00:10 Sat | `/Users/_radonbot/radon-runner/work/testing` | `scripts/runner/run_loop.sh testing` / `com.radon.runner.testing` LaunchDaemon | `testing-nightly` |
| ci-performance | 00:20 | `/Users/_radonbot/radon-runner/work/ci-performance` | `scripts/runner/run_loop.sh ci-performance` / `com.radon.runner.ci-performance` LaunchDaemon | `ci-performance-nightly` |
| security | 00:40 Sun/Tue/Thu/Sat | `/Users/_radonbot/radon-runner/work/security` | `scripts/runner/run_loop.sh security` / `com.radon.runner.security` LaunchDaemon | `security-nightly` |
| security-deepsec | 00:50 Mon/Wed/Fri | `/Users/_radonbot/radon-runner/work/security-deepsec` | `scripts/runner/run_loop.sh security-deepsec` / `com.radon.runner.security-deepsec` LaunchDaemon | `security-deepsec` |
| performance | 22:00 Fri | `/Users/_radonbot/radon-runner/work/performance` | `scripts/runner/run_loop.sh performance` / `com.radon.runner.performance` LaunchDaemon | `performance-nightly` |
| documentation | 03:00 Sun | `/Users/_radonbot/radon-runner/work/documentation` | `scripts/runner/run_loop.sh documentation` / `com.radon.runner.documentation` LaunchDaemon | `documentation-nightly` |

`security` and `security-deepsec` are the only Claude-only loops, and they share one Claude login. Their three phase caps run in sequence (8h, 6h, 3h) and each phase also runs a pre-run and a post-run hook, so one fire's ceiling is longer than half a day. They take different weekdays, and `run_loop.sh` holds `subscription-claude.lock` for the whole fire. A fire whose peer still holds that lock exits 0 and does not clone. Sunday stays on `security` so the monthly full-repository refresh still runs there.

**Unattended release and toolchain maintenance.** The separate operator-owned
`com.radon.operator-releases` controller accepts only its installed maintenance
policy, complete exact-head CI, independent Sol/Luna reviews and strict
administrator-enforced main protection. It reconciles both host roles after
successful production deployment, including changes merged by other actors.
P1 candidates use private validation rather than terminal-written release
markers; the nightly bot retains no merge or production SSH authority.
See [Unattended maintenance releases](unattended-releases.md).

`nightly_toolchain_update.py` stages compatible DeepSec and bundled Codex
CLI/SDK releases, verifies the existing subscription with a real SDK smoke,
and retains rollback state. That smoke drives the reviewer's own wire path, a
streaming Responses turn on the pinned agent model, not only the model
service's chat route: the two resolve to different providers, and readiness
reads the reply from output-text deltas of a completed turn, so a reviewer
that cannot answer no longer reports ready. The probe also carries the pinned
agent's own tool set, because a provider route can serve a bare prompt while
refusing the local-shell element the agent sends on every turn; readiness then
fails closed instead of handing the audit a reviewer that fails every batch. The reviewed manifest in
`scripts/runner/toolchain/` is the pin of record: staging accepts the security
overrides it carries beyond the policy's own pins, provided each one is an
exact version, and a resolved newer candidate carries those overrides forward
instead of regenerating them away. The fresh DeepSec prompt repairs its private tree
before reviewing source. Installed loop wrappers hold a shared maintenance
lock; the root updater checks deployed main and waits for all seven jobs to be
idle before refreshing installed copies. One legitimate administrator bootstrap
is required on an existing Mini; subsequent refreshes are scheduled. Operator
and vendor application updates retain independent activity checks. See
[Nightly toolchain maintenance](nightly-toolchain-updates.md).

**The security loops on the runner.** `security` and `security-deepsec` use the runner's optional knobs (all in their root-owned loop env, docs/runner.md "Loop config"):

- **Three phases, one session each.** `PHASES="audit:<secs> remediate:21600 deliver:10800"` (audit 8h for both: security needs it for the monthly full-repository Claude Security refresh, DeepSec runs `deepsec process` / `revalidate` / `export` in-session). Every phase runs whatever the earlier one returned; each gets its own header (`Phase:`, `State:`), timeout and page. The runner exits 75 when any phase is not OK and 2 when one was refused.
- **Claude only, never fable.** `ALLOWED_AGENTS=claude` refuses any other rung (exit 2, one page, before cloning). `AGENTS_RESOLVER=lib/security_claude_ladder.py` lists the bot's `claude models`, skips the newest tier and prints `claude:<model>` rungs; empty or failed output keeps `AGENTS="claude:claude-opus-5 claude:claude-sonnet-5"` and is logged. Every claude launch passes `--model <rung> --effort medium`, `--disallowedTools ScheduleWakeup Monitor CronCreate` and `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`, and exports `RADON_RUNNER_MODEL` so the prompt's nested Stage 4 `claude` uses the same model.
- **Subscription only.** `AGENT_UNSET` lists every API-key / auth-token / base-URL / Bedrock / Vertex / Foundry / gateway name the installed Claude Code honors (the per-name review is in [security-approved-tools.md](security-approved-tools.md)), plus `OPENAI_API_KEY`, `CODEX_API_KEY` and `PW_TEST_CONNECT_WS_ENDPOINT`. The runner unsets each and logs `IGNORING: <NAME>`, never the value. `AGENT_ENV` sets `RADON_LADDER_NO_AUTH_FILES=1` and `RADON_WEEKEND_BROWSER_HOST=unavailable:disabled`. The daemon's environment also carries `DISABLE_AUTOUPDATER=1` (rail 8).
- **Pre-run hook** (`scripts/runner/hooks/security_pre.sh`, root-owned): asserts the phase runs in `~/radon-runner/work/<loop>` with `origin` = the loop's repository; `REFUSED`s (exit 2, no agent) a credential file (`.env`, `web/.env`, the retired IB-mode overlay) and what `unset` cannot reach: a key line in `.env.local`, `.env.*.local` or any `.deepsec/**/.env*`, or an `apiKeyHelper` / reroute `env` entry in the bot's `~/.claude/settings.json`, `.claude/settings*.json` or the managed settings. Flag names count only when truthy (1/true/yes). The `refused=` reason names the class only (the public issue gets exit 2 and not the reason); the offending file goes to the private runner log. Then it runs `claude_cli_env_drift.py --notify` against the bot's claude (non-fatal; one page per CLI version with unreviewed env names), fetches, detaches at the newest CI-green `main` from `nightly_green_base.py` (REL-187), `git clean`s everything but `KEEP_PATHS` and `.venv`, keeps the bare `$LOOP_STATE/held.git`, writes `audit-context.md` for the audit phase and arms the branch-only deliver record before deliver (R-611). Every hook git call pins `core.hooksPath=/dev/null` and `core.fsmonitor=false`.
- **Post-run hook** (`scripts/runner/hooks/security_post.sh`): the phase is `OK` only with a column-0 `SECURITY-NIGHTLY PHASE COMPLETE:` / `SECURITY-DEEPSEC PHASE COMPLETE:` line in this phase's own log slice (R-535; a recital does not count, nor does a line inside a fenced code block or one still carrying the `<run-id>` placeholder); an audit posts `audited-through` only when the private `last-audited.json` checkpoint names the pinned head; agent exit 75 is `INCOMPLETE (exit 75)`; `TRUNCATED` on the background-ceiling marker, `TIMEOUT` on rc 124, `FAILED (exit N)` otherwise, `INCOMPLETE (exit 0 without the phase-completion marker)` without the stamp. Deliver additionally needs its verdict: the durable record `$LOOP_STATE/.<loop>-deliver/record.json` first (R-613), then the slice's `NIGHTLY DELIVER READY:` / `NIGHTLY DELIVER INCOMPLETE:` line, and every URL must be a same-repo OPEN PR on the loop's prefix (`gh pr view -R joemccann/radon`). A branch-only `launched` record falls through to the verdict line. It then publishes the private report and posts the dead-man.
- **Private operator reports.** At the end of every phase the agent writes `$RADON_RUNNER_LOOP_STATE/scratch/latest-report-<phase>.md`. The post-run hook (never the agent) takes it only if it is newer than the phase start and not a symlink, redacts known secret shapes, and pushes it to the PRIVATE repository `joemccann/radon-security-reports` at `reports/<loop>/<YYYY-MM-DD>/<phase>.md` from a fresh `mktemp` clone, over `ssh -i ~/.radon-runner-reports-key -o IdentitiesOnly=yes` with GitHub's published ed25519 host key pinned in a `mktemp` known-hosts file (`StrictHostKeyChecking=yes`). The key is the bot's, outside every clone, never exported and named only in that hook. The page links it as `url` / `url_title` "Open private report"; a page without it says `(no private report this phase)`. If the agent left no report newer than the phase start, the hook writes a harness failure report (exit, phase, clock, sanitized log tail) and publishes that. A symlink is not replaced. Yesterday's text is not republished. A claude rung that exits non-zero, other than the 124 cap, is tried once more; a second failure whose run-record checkpointed progress this phase scores INCOMPLETE (75) so the next fire resumes. 124 is not retried. The public rolling issue never carries the link or the content (rail 7). Never make that repository public.
- **Dead-man reporting.** Each phase posts one public comment that is only the machine-readable phase line (`<!-- radon-phase loop=<loop> phase=<phase> exit=<n> ... -->`, the same fields on the next line, and `audited-through: <sha>` only for an audit that exited 0, then a counts-only `unreviewed: <n> commits since <date>, reason <token>` line whenever `origin/main` is ahead of the loop's private `last-audited.json` checkpoint, so a scanner rc 75 or an audit that never advanced the checkpoint shows publicly as a growing count; see `docs/runner.md` § Phase status line) on the rolling issue labelled `security-nightly` or `security-deepsec`, creating the issue if absent, and one Pushover. Finding text, PR numbers, paths, secrets and the refusal class do not go on that issue. The harness writes the exit from the process status, including when the phase is killed. Older comments are pruned with `nightly_issue_prune.py` only after the new comment's post is confirmed and its numeric id is kept (R-612, R-657). The prune keeps the latest marker for each phase, the latest `audited-through` checkpoint, and that just-posted line, so a failed audit with no cursor still leaves its marker beside remediate and deliver. The agent never writes an issue: the root-owned `gh` guard (`GH_GUARD=1`, `/usr/local/radon-runner/guard/<loop>/gh`, loop name and real `gh` baked in) routes every `pr` / `api` / `issue` / `alias` call through `nightly_pr_guard.py`, which refuses merges, aliases, unguarded PR creation and, for these two loops, any issue write. A missing daily comment means the runner did not fire. Each phase line also carries `state` (`ran-changed`, `ran-no-change`, `skipped` with a reason token, or `failed`). A line with no `state` is an older comment and still counts. A phase with no line is FAILED (exit 1) when that loop posted nothing, and INCOMPLETE (exit 75) when another phase of the loop did post. # pragma: allowlist secret
- **Killed mid-phase.** On SIGTERM (a bootout, launchd's `ExitTimeOut` of 60, a reboot) the runner kills the agent's process group, reaps leftovers, pages `KILLED` first, then gives the post-run hook 10 seconds for the dead-man, and exits 143.
- **Leftover processes.** After every agent the runner kills the process group, then every bot-owned process whose cwd is under the loop's clone or state, plus pids the agent listed in `$RADON_RUNNER_PIDFILE` that started during the phase. Other loops have their own clone and state, so they are never touched.
- **Night-to-night state.** `$RADON_RUNNER_LOOP_STATE` (`/Users/_radonbot/radon-runner/state/<loop>`, mode 700) is never deleted by the runner: `scratch/` (run-records, `last-audited.json`, reports, `rclone.conf` for the private archive), `.<loop>-deliver/`, `held.git` (unreleased P0/P1 branches, never pushed to origin), `keep/` and the drift-page stamps. The post-run hook prunes `scratch/` run dirs older than 30 days. Releasing a held P0/P1 is still an operator-written `released: <finding-id>` line in the private run-record (docs/runner.md). DeepSec `last-audited.json` also holds a durable `closed_queue`. Before any operator-only item is listed in a PR Next section, `scripts/nightly_deepsec_queue.py reverify` checks it against evidence (`open` / `closed` / `unverifiable`) and the committed ledger `docs/security-deepsec-closed.json` (sanitized IDs only). Closed items stay in private state and are not re-listed in Next; they appear once in that night's deliver report as closed tonight. Confirm `DS-2026-09-20-03` on the next fire: it is seeded `closed` (PR #689, `e5c4e627`, `cloud/scripts/setup-vps.sh` L39-47) and must show in closed tonight once, then only in `closed_queue`. To stop an operator-only item from repeating nightly without fixing it, add a row to `docs/security-accepted-risks.json` by PR (id, `reason`, `accepted_at`, `expires_at` at most 90 days later, `accepted_by`); it drops out of Next until it expires, then returns marked `re-decide`. Next shows at most three items plus a counts line; the rest are in the private report.
- **DeepSec workspace.** `KEEP_PATHS=".deepsec data/radon"` moves the operator-bootstrapped `.deepsec/` workspace and DeepSec's incremental `data/radon/` state aside before the re-clone and back after it, at the same clone path, so DeepSec's recorded `rootPath` stays valid. DeepSec itself stays operator-bootstrapped (rail 8): a missing or mis-pinned `.deepsec/` workspace is `OPERATOR_REQUIRED`, never an install trigger. Run from the clone root, DeepSec's reviewer is its vendored Codex SDK on the bot's own `codex` login. A `failed` DeepSec status is operator-only: first confirm the job with `sudo launchctl print system/com.radon.runner.security-deepsec`. Do not bootstrap or restart DeepSec from a nightly run.

**Cycle shape (security and DeepSec).** `audit` records verified findings; `remediate` implements EVERY verified source-actionable finding as root-cause commits on one dated branch `<loop>/<YYYY-MM-DD>`; `deliver` formats ONE substantive PR via `scripts/github_pr_output.py`, publishes through `scripts/nightly_publish.py`, polls CI with `scripts/nightly_deliver.py watch` (which expects every unconditional pull-request job from the workflow files, but not a job gated on a PR label: an unlabeled PR reports that job as one skipped row under its unexpanded matrix name), fixes red checks on the branch (PR bodies pass `nightly_issue_format.sanitize`, which shares its run-identifier rules with the publication gate through `scripts/credential_redaction.py` so the two cannot drift, also redacts multi-line private-key blocks, complete or cut off, quoted values containing an escaped quote, YAML block-scalar values and triple-delimited values that span lines, matches a credential key name from the credential WORD onward so no prefix length evades it, and keeps the quota ladder's `claude.ai/settings/usage` page only when sentence punctuation alone follows it, redacting the whole token otherwise), and ends by printing the verdict line the post-run hook turns into the phase's final notification. Deliver runs even when remediate exited non-zero (committed fixes are durable; CI decides). The loop never merges: the operator merges from the Pushover / issue line. An INCOMPLETE deliver records branch + PR number outside the clone (`$RADON_RUNNER_LOOP_STATE/.<loop>-deliver/record.json`, via `RADON_WEEKEND_ROOT`; the security loops also mirror it in their private run-record) and the next fire resumes that branch and PR before opening a new one. A green deliver records the head SHA it watched (`record --status green --head-sha <sha>`); only a green carries one, and the post-run hook re-reads that PR's live head and check rollup before it reports anything ready to merge, so a push after the watch step, a rollup that is not wholly successful, a rollup with no entries at all, a rollup missing any check name the workflow files promise (`scripts/nightly_deliver.py expected-checks --root <clone>`, the same set `watch` requires; the PR-body check alone is not a green suite), or a green with no recorded SHA all read as INCOMPLETE.

**Substantive publication gate.** Security, DeepSec and deterministic codemap refresh use `scripts/nightly_publish.py`; the runner prompts for testing and reliability run its `check` before opening a PR. `python3.13 scripts/nightly_publish.py check --base origin/main --head HEAD` returns JSON and exits **0** for substantive changes, **3** for no substantive changes, or **1** for an error. Classification alone does not certify phase completion. Classification compares the effective merged tree against the base, so empty, reverted, already-merged and bookkeeping-only changes do not qualify. The exclusions are `tasks/`, named root audit/status ledgers and timestamp-only codemap refreshes; product documentation, reports, financial data, source, tests and CI changes remain eligible. A real CI experiment may qualify while its measurement status is `VALIDATING` or `INSUFFICIENT_SAMPLE`.

For security, DeepSec and codemap, publication must use `python3.13 scripts/nightly_publish.py publish --base main --head <branch> --title <title> --body-file <path>`. The body file must follow `.github/pull_request_template.md` (Summary, What changed, Test plan, Risk and rollback, Operator Next Steps, Checklist): the publisher refuses any other shape before pushing, the runner's gh guard refuses a `gh pr create` whose `--body`/`--body-file` does not pass `scripts/ci/check_pr_body.py`, and the `PR body template` CI check fails the PR. `scripts/github_pr_output.py` (security loops) and `scripts/codemap_nightly.sh` emit that shape. The publisher refreshes the base, classifies the committed changes, owns the push and PR creation/reuse, and reports the actual PR URL and head SHA (exit 0); no-op exits 3 before push or PR creation, and errors exit 1. The security loops' `gh` guard classifies argv the way gh does (any non-bool flag consumes the next token, so a flag value is never read as a subcommand or `api` endpoint). That shim is accident prevention, not a security sandbox; the shared publisher is the publication gate, and the `main-review` ruleset blocks a direct merge by the bot's Write-role token. For security and DeepSec, resume an existing substantive PR before declaring nothing to ship. With none to resume, record `--branch "" --status green` through `scripts/nightly_deliver.py record`, omit PR identifiers and URLs, then print `NIGHTLY DELIVER READY: loop=<slug> prs=0`.

**No-op checkpoints survive disposable clones.** The runner loops (reliability, testing, ci-performance, documentation) read the latest complete rolling-issue checkpoint before any local ledger, because their clone is re-cloned every night. They read it from `$LOOP_STATE/scratch/audit-context.md`, which the loop's pre-run hook (`scripts/runner/hooks/checkpoint_pre.sh`, `performance_pre.sh`) writes with `scripts/nightly_audit_context.py`: only owner, member and collaborator comments count, and a machine line that is not an audit exit 0 does not move the cursor (the helper puts its own directory on `sys.path` so that filter still loads under the installed `python -I` invocation). No prompt reads the public issue's comments itself. Each successful audit posts `audited-through: <verified-origin-main-sha>` and carries forward every still-open finding, evidence, acceptance criterion and blocked/operator action, including on a zero-delta audit; resolved findings require closure evidence. Incomplete audits do not advance the cursor. Security preserves its checkpoint and findings in its private state and archive and publishes only sanitized health. Issue pruning retains the newest valid audit checkpoint and latest operator report, so a no-PR night cannot erase unfinished work.

Documentation reads the newest #202 `audited-through:` checkpoint (48-hour fallback when none) and posts one rolling comment every night, as specified in [its prompt](../.claude/runner-prompts/documentation.md). Inspect its `RESULT:` line and exact-head PR checks using the [runner completion check](runner.md#9-smoke-test-bot-shell).

**Codemap refresh (02:00, not an agent loop).** `scripts/codemap_nightly.sh` / `config/com.radon.codemap-nightly.plist` runs in `~/radon-weekend/radon-codemap`: regenerates `tools/codemap/*` from `origin/main`, verifies the regenerated artifacts against the live import graph (`CODEMAP_NIGHTLY=1` unskips `TestCommittedArtifacts::test_matches_live_graph`; CI skips it because committed maps trail main between refreshes), then checks the staged tree with `nightly_publish.py check --base HEAD --index`. Timestamp-only refreshes exit without a commit or PR; substantive graph changes are committed and published through the shared publisher as a `codemap/<date>` PR that supersedes older refresh PRs and waits for the operator to merge (the `main-review` ruleset requires an approving review; the job never merges). Feature branches never commit those artifacts. Install: `bash scripts/setup_codemap_nightly.sh`.

Stable fx path (2026-09-26). `com.radon.fx-stable-sync` (installed by `bash scripts/setup_fx_stable_sync.sh`) runs `scripts/fx_stable_sync.sh` from an installed copy at load, whenever `~/.local/bin` changes, and daily at 23:45. It copies `~/.local/bin/fx` to `~/.local/share/radon/fx-stable/fx` (APFS clone) only after `/usr/bin/codesign --verify --strict` passes against Vercel's designated requirement (`com.vercel.fx`, team `JW6Y669B67`). The launchd job does not set `RADON_FX_CODESIGN`; that variable exists so a test can supply a signature double without relaxing the requirement. No nightly loop reads that copy any more: the runner's agents run as `_radonbot` from its own `~/.local/bin`.

**ci-performance time-saving delivers.** When that loop (now on the runner, `.claude/runner-prompts/ci-performance.md`) fixes or delivers a CI-time issue, its PR body must include `| Job | Before | After | % change |` from `python3.13 scripts/nightly_issue_format.py ci-time-savings`. `% change = (after - before) / before * 100` (negative = faster). Times come from cited Actions runs; do not invent them. After still `VALIDATING` / `INSUFFICIENT_SAMPLE` prints pending and `TBD until` N samples.

| Service | Cadence | Purpose |
|---------|---------|---------|
| `radon-ib-gateway` | always-on | Broker session for live quotes, execution, reports |
| `radon-api` | always-on | FastAPI on `:8321` |
| `radon-relay` | always-on | IB realtime WebSocket relay on `:8765` |
| `radon-nextjs` | always-on | Next.js terminal at `app.radon.run` |
| `radon-newsfeed` | 120s loop | Headless Playwright scraper for The Market Ear |
| `radon-monitor` | 30s loop | Fills, journal sync, cash flow handler |
| `radon-health` | always-on | **Isolated** stdlib health daemon on `:8330` (see Health monitoring below). NO dependency on `radon-ib-gateway`; a Gateway stop never touches it. |
| `radon-aa-frontier-refresh.timer` | Daily 07:00 UTC, up to 5 min jitter | Refreshes the Artificial Analysis frontier basket atomically; failures retain the last-known-good cohort. |
| `radon-ai-cycle-backfill.timer` | Daily 05:30 UTC, up to 5 min jitter | Resumes bounded publisher-floor history ingestion from its durable checkpoint; `ai-cycle-backfill` heartbeat has a 26h freshness budget. [Coverage limits](ai-infrastructure-operations.md#history-and-request-bounds). |
| `radon-ai-cycle.timer` | Daily 07:15 UTC, up to 5 min jitter | Versioned AI infrastructure observations. Partial provider access is explicit; `ai-cycle` heartbeat has a 26h freshness budget. [Collection and source configuration](ai-infrastructure-operations.md). |
| `radon-liquidcompute.timer` | Daily 07:30 UTC, up to 5 min jitter | Liquid Compute homepage GPU index ticker. Host-tagged `liquidcompute` rows, C5 on `/regime/llm`. Third venue versus the rental book; methodology opaque until licensed. Heartbeat `liquidcompute` (26h). Enable: `systemctl enable --now radon-liquidcompute.timer`. |
| `radon-slm-tagger-monitor.timer` | Daily 07:10 UTC, up to 5 min jitter | Unwired. The newsfeed SLM tagger rung failed every gate; `RADON_SLM_TAGGER_MODE` is ignored and tagging uses the model ladder. Units remain until a follow-up deletion. Do not enable the sidecar or treat a monitor page as a live tagging incident. Spec: [`ml/newsfeed-slm-tagger.md`](ml/newsfeed-slm-tagger.md). |
| `radon-record-high-breadth.timer` | Daily 18:15 and 20:15 America/New_York, up to 60s jitter | TradingView provider-coherent SPX breadth comparison; `record-high-breadth` heartbeat 26h. [Source parity and gaps](indicators/record-high-breadth-source-parity.md). The 18:15 pass keeps a one-session gap as a warning and exits 0. The 20:15 pass fails the oneshot if that session is still incomplete. Requires explicit-consent owned 0600 OAuth store configured via `TRADINGVIEW_MCP_TOKEN_FILE`; missing credentials fail clearly and retain the previous snapshot. |
| `radon-imbalance.timer` | Mon..Fri 18:45 America/New_York, up to 60s jitter | TradingView USI ASK minus BID **trade counts** (not share volume) with EMA(10) and SPX comparison; `imbalance` heartbeat 26h, aged on trading days only. Spec: [`indicators/imbalance.md`](indicators/imbalance.md). Same explicit-consent 0600 OAuth store as record-high-breadth (`TRADINGVIEW_MCP_TOKEN_FILE`). BATD is a parity check only. Missing ASK or BID stays null, never zero. Runs after the 18:00 ET session cutoff so it publishes that day's session, and between record-high-breadth (18:15 / 20:15 ET) so the two jobs do not share one TV OAuth refresh. |
| `radon-quant-targets.timer` | Mon..Fri 16:25 America/New_York | Systematic sleeve target weights into `quant_targets` for every key in `RADON_QUANT_STRATEGIES`. Heartbeat `quant-targets` (74h). Spec: [`quant-strategies.md`](quant-strategies.md). |
| `radon-quant-execute.timer` | Mon..Fri 09:35 America/New_York | Sleeve IB stock orders from a `rebalance_today` session, only when `RADON_QUANT_EXECUTE=1`; otherwise it logs the plan. Heartbeat `quant-execute` (74h, IB-dependent). Spec: [`quant-strategies.md`](quant-strategies.md). |
| `radon-refresh.timer` | [Unit schedule](../cloud/services/radon-refresh.timer) | Schedules data-refresh sweeps, including `gex-scan` on the 15-minute RTH driver |
| `radon-flow-refresh.timer` | Mon-Fri 09:00-16:00 ET hourly | Scanner, flow-analysis and discover via FastAPI (`scripts/run_flow_refresh.sh`). Heartbeats `scanner`, `discover`, `flow-analysis` (4d). Cases: [`incident-runbook.md`](incident-runbook.md) |
| `radon-vcg-refresh.timer` | Mon-Fri 13-21 UTC every 5 min | Autonomous VCG scan |
| `radon-portfolio-sync.timer` | Mon-Fri 04:00-19:59 ET every 60s | Autonomous portfolio sync. Window matches `fill_monitor`'s `session_window=equity_ext` (04:00-20:00 ET) so outsideRth fills reach the positions table instead of waiting for the next cash open; `run_portfolio_refresh.sh` re-checks `is_equity_ext_session_et()` and exits 0 on holidays and outside the session. |
| `radon-cta-sync.timer` | Mon-Fri 18:15 / 19:00 / 21:30 UTC | MenthorQ CTA refresh. Vision cascade: antigravity -> anthropic -> grok -> cursor -> codex -> nvidia -> cerebras |
| `radon-bpi.timer` | Mon-Fri 21:30 / 23:30 UTC; Tue-Sat 11:00 UTC | BPI after the close, same-evening Yahoo catch-up, morning catch-up |
| `radon-ma-ratio.timer` | daily 16:20 ET | SPX pct above 50d MA over pct above 200d MA (20 min after the close, across DST). Spec: [`indicators/ma-ratio.md`](indicators/ma-ratio.md) |
| `radon-rsi-oversold.timer` | daily 16:40 ET | SPX pct of members with Wilder RSI(14) strictly below 30 (40 min after the close; 20 min behind ma-ratio so the shared member-close store is already fresh). Spec: [`indicators/rsi-oversold.md`](indicators/rsi-oversold.md) |
| `radon-calm-streak.timer` | daily 02:40 + 14:30 UTC | Consecutive SPX sessions without a >1% intraday band, from Cboe `_SPX.json` (conditional GET; unchanged runs are heartbeats). Spec: [`indicators/calm-streak.md`](indicators/calm-streak.md) |
| `radon-high-low-line.timer` | daily 00:30 UTC including weekends, no jitter | Approved StockCharts NYSE common-stock-only highs/lows; fractional values preserved, daily and weekly derived histories. Migration 0101, 26-hour writer health, 300-second deadline, no new credentials. Both units are manifest-pinned for automatic installation and enablement. Operator-only; no demo mirror. Spec: [`indicators/high-low.md`](indicators/high-low.md) |
| `radon-asia-export-lead.timer` | daily 09:40 UTC, no jitter | Official Taiwan MOF and Korea KCS monthly total USD exports; equal-weight YoY with trailing three-month mean. Migration 0099, 26-hour health window, no new credentials or paid data licence; source attribution is displayed. Both units are manifest-pinned for automatic installation and enablement. Spec: [`indicators/exports.md`](indicators/exports.md) |
| `radon-vix-model-spread.timer` | every 5 min 09:00-16:55 ET Mon-Fri + daily 16:01 ET | Personal-use VIX minus sqrt(COR1M/100) * VIXEQ; intraday fires write a provisional current-session row (IB when it covers VIXEQ, else Cboe 15-minute delayed quotes) to the small `vix-model-spread:live` snapshot; operator-only `/regime/vix-model-spread`, migration 0098, same-session Cboe history and 20/252-session bands. Both units are manifest-pinned for automatic installation. Spec: [`indicators/vix-model-spread.md`](indicators/vix-model-spread.md) |
| `radon-bounce-setup.timer` | Mon..Fri 21:10 UTC | BOUNCE SETUP scanner: stretch rank from Turso closes (largecaps), then UW fixed-strike put vol and 25-delta skew on the top 30. Writes `data/bounce_setup.json` + `scan_snapshots` service `bounce-setup`. Spec: [`bounce-setup.md`](bounce-setup.md). |
| `radon-iv-spread.timer` | every 5 min 09:00-16:55 ET Mon-Fri + daily 22:15 / 23:15 UTC | NDX minus SPX 1M ATM implied vol spread from IB (after the close; between ivrank and dispersion). Spec: [`indicators/iv-spread.md`](indicators/iv-spread.md) |
| `radon-watchdog-{intraday,continuous,daily,error}.timer` | varies | Service-health alerting (Pushover) |
| `radon-host-metrics.timer` | every 1 min | Host CPU, memory, loop lag. Details: [`cloud-services.md`](cloud-services.md#host-metrics-dur-12) |
| `radon-tv-alerts.timer` | every 5 min | TradingView alert digest (one Pushover per cycle), 180-day prune. Details: [`cloud-services.md`](cloud-services.md#tradingview-alerts) |
| `radon-marketdesk.timer` | every 5 min (`*:04/5:41`) | marketdesk.ai article-first ingest: summaries and chart images become operator-only voice articles; source bullets are inputs only. Ready archived PDFs are copied to `/Radon/MarketDesk` in the operator's Dropbox. Heartbeats `marketdesk-research` and `marketdesk-dropbox` (15m). Spec: [`marketdesk-research.md`](marketdesk-research.md) |
| `radon-marketdesk-pdf.timer` | every 5 min (`*:02/5:17`) | Independent private PDF archive. Ramps from 900s and batch 1. Rolling caps: 400/day (`MARKETDESK_PDF_DAILY_CAP`, 0 off) and 12/hour (`MARKETDESK_PDF_HOURLY_CAP`, 0 off). Ordinary passing rows older than 7 days (`MARKETDESK_PDF_MAX_AGE_DAYS`, 0 off) retire as `exhausted` / `aged_out`. Preferred-desk and book rows are claimed first and stay while an ordinary row inside the window is pending. Migration 0114, heartbeat `marketdesk-pdf` (15m). Spec: [`marketdesk-pdf-archive.md`](marketdesk-pdf-archive.md) |
| `radon-equibles-{13f,ats,cot,filings,short-crowding}.timer` | daily / weekly | 13F, ATS, COT, filings, short crowding. Spec: [`equibles-api.md`](equibles-api.md) |
| `radon-vol-cone.timer` | Mon-Fri 20:45 UTC | Completed-session cheap-wing cone (16:45 ET, after the close grace). Spec: [`indicators/vol-cone.md`](indicators/vol-cone.md) |
| `radon-vol-cone-intraday.timer` | Mon-Fri 09:00-16:30 ET every 15 min | Live sample ranked against that stored cone, so the tab is tradeable during the session instead of a day stale. Holds without spending a UW request outside market hours or under a nearly-spent daily budget, and a held pass no longer republishes the shared `vol-cone` snapshot. The 16:45 ET slot is deliberately absent: in EDT it is 20:45 UTC, the EOD writer's own minute (R-128). |
| `radon-straddle.timer` | daily 03:25 UTC | SPX realized vs implied 1-day straddle ratio from Cboe SPX + VIX1D CSVs. Moved from 02:15 on 2026-11-20: Cboe stamps `SPX_History.csv` as late as 02:31 UTC in EST. Spec: [`indicators/straddle.md`](indicators/straddle.md) |
| `radon-vixcor.timer` | every 5 min 09:00-15:55 ET Mon-Fri + daily 02:35 UTC | VIX x COR3M 20-session correlation, 15 min behind `radon-cor`. Intraday ticks refresh the provisional `vixcor:live` session; 02:35 UTC writes the official close. Spec: [`indicators/vixcor.md`](indicators/vixcor.md) |
| `radon-msr.timer` | daily 03:00 UTC | Move Surprise Ratio for SPX, NDX and RUT. Spec: [`indicators/msr.md`](indicators/msr.md) |
| `radon-vix-pc.timer` | every 5 min 09:00-16:55 ET Mon-Fri + daily 02:00 UTC | 5-session cumulative VIX put/call from UW options volume (in-progress session row intraday). Heartbeat `vix-pc` (26h). Spec: [`indicators/vix-pc.md`](indicators/vix-pc.md) |
| `radon-panic-index.timer` | every 5 min 09:00-16:55 ET Mon-Fri + daily 16:01 ET + 13:15 UTC (provisional row in `panic-index:live`, never alerts) | Panic Proxy (not Goldman's index): equal-weight mean of 252-session z-scores of Cboe VIX, VVIX, VIX/VIX3M, SKEW. First production run `--no-alert`. Spec: [`indicators/panic-index.md`](indicators/panic-index.md) |
| `radon-credit-spread.timer` | daily 21:45 UTC | HYG vs SPX credit-equity series. IB first, then Robinhood (when configured), then UW, then Yahoo. Spec: [`indicators/credit.md`](indicators/credit.md). |
| `radon-iei-hyg.timer` | daily 21:55 UTC | IEI/HYG duration-vs-credit ratio. Spec: [`indicators/iei-hyg.md`](indicators/iei-hyg.md) |
| `radon-credit-vix.timer` | daily 22:25 UTC | SHY minus HYG credit proxy vs VIX. Spec: [`indicators/credit-vix.md`](indicators/credit-vix.md) |
| `radon-leap.timer` | Mon-Fri 10:00 ET | LEAP IV-mispricing scan via FastAPI. Capacity-shed case: [`incident-runbook.md`](incident-runbook.md) |
| `radon-garch.timer` | Mon-Fri 14:00 / 17:00 / 20:00 UTC | GARCH convergence scan via FastAPI, 3x per RTH session. Capacity-shed case: [`incident-runbook.md`](incident-runbook.md) |
| `radon-incident-watchdog.timer` | every 5 min | Writes `data/incidents/`. Cases: [`incident-runbook.md`](incident-runbook.md) |
| `radon-grok-responder.timer` | 30s after last cycle | Isolated `radon-responder` Grok auto-fix. Operator-installed; a source deploy does not enable it. Live after [finalization](grok-page-responder.md#finalize-and-verify). Spec: [`grok-page-responder.md`](grok-page-responder.md) |
| `radon-grok-page-responder.timer` | 30s after last cycle | Legacy radon-UID Grok auto-fix. Live until the isolated `radon-grok-responder.timer` is finalized, then the rollback target only. Not installed by `setup-vps.sh` or any deploy (DS-2026-10-29-01). Spec: [`grok-page-responder.md`](grok-page-responder.md) |
| `radon-grok-upgrade.timer` | daily 07:40 UTC, disabled | Inventories for rollback. Setup never enables it; a successful client replacement disables a leftover copy. Read-only gateway readiness only. Spec: [`grok-page-responder.md`](grok-page-responder.md) |

The autonomous timers retired Radon's previous "data only refreshes when a browser tab is open" failure mode. Browser POSTs still run `scanner`, `discover`, `flow-analysis` and `gex-scan`; those writers are scheduled (`radon-flow-refresh.timer` and the 15-minute `radon-refresh.timer` driver). `analyst-ratings` and `orders-read-compare` stay on-demand.

**Operator CLI.** `/usr/local/bin/radon` wraps every loaded `radon-*` unit **except `radon-health`**. Auto-enumerates via `systemctl list-units 'radon-*'` (then filters out `radon-health.service`), so new timers don't require script edits. `radon-health` is deliberately excluded so the health daemon keeps reporting while `radon stop|restart` cycles the trading stack — manage it explicitly with `systemctl restart radon-health`.

```bash
radon stop      # stop IB + all radon-* units
radon start     # start them all (IB Gateway first)
radon restart
radon status
```

From the laptop: `ssh root@radon-app radon stop`. The operator CLI is installed from the monorepo [`cloud/scripts/operator-radon.sh`](../cloud/scripts/operator-radon.sh) control-plane source. `radon stop|start|restart` also never touches `radon-control.service` (below).

### Host control socket (`radon-control.service`)

The `/admin` Service controls modal runs on the app host, where `radon-api` is a container with every capability dropped, `no-new-privileges`, and no `systemctl` or `sudo`. `radon-control.service` ([`scripts/control_service/serve.py`](../scripts/control_service/serve.py), stdlib only) is its one path to unit control:

- **Transport.** A unix socket at `/run/radon-control/control.sock` (systemd `RuntimeDirectory`, dir `0700`, socket `0600`, owner `radon`, kept across restarts). No TCP port. `radon-app-runtime run radon-api.service` pre-creates that directory symlink-safe and bind-mounts it into the radon-api container only, with `RADON_CONTROL_SOCKET`. No other container mounts it, and it is a path socket, not an abstract one, so the host-network containers cannot reach it through the shared netns.
- **Peer and no token.** `SO_PEERCRED` must be the daemon's own uid (`radon`) or root. No shared secret: every principal that can open the socket is already uid `radon`, which holds the same `sudoers.d/radon-ops` grant, so a token would gate nothing new. No new group; the only sudoers line added for it is the read-only `radon logs radon-*.service` below.
- **Allowlist.** One JSON line per request. Ops are `ping`, `status`, `unit`, `stack-restart` and `logs`; unknown fields are refused. A unit must be in the live `systemctl list-units 'radon-*'` registry, match `radon-NAME.{service,timer}` and the API's `is_valid_unit`, and not be the Gateway, its adapters, a beta unit, or `radon-control` itself. Verbs are `start|stop|restart`.
- **Execution.** Exactly `sudo -n /usr/local/bin/radon unit <verb> <unit>` or `sudo -n /usr/local/bin/radon restart`, argv list, no shell. The operator CLI holds the deploy lock; a held lock comes back as exit 74 and the API answers 409.
- **Logs (read-only).** `{"op":"logs","unit":"radon-NAME.service"}` runs exactly `sudo -n /usr/local/bin/radon logs <unit>` (15s) for a loaded, `is_valid_unit`, non-beta `.service`. The operator takes no deploy lock, accepts exactly one argument matching `^radon-[a-z0-9-]+\.service$`, and runs a fixed `journalctl -u <unit> -n 300 --no-pager -q -o json --output-fields=MESSAGE,PRIORITY` under a 10s bound; sudoers grants `radon logs radon-*.service` and still no `journalctl`. The daemon replies with `{ts, priority, message}` entries, oldest first, messages capped at 2000 chars with bearer/basic credentials, JWTs, URL passwords, `key`/`token`/`secret`/`password` values (`=` or `:` form), `sk-` keys and long hex/base64 tokens redacted, and the oldest entries dropped (`truncated: true`) when the reply would pass the 2 MiB socket cap ([`scripts/api/journal_entries.py`](../scripts/api/journal_entries.py)). `GET /admin/logs?service=<service_health name>` or `?unit=radon-NAME.{service,timer}` serves it: a timer reads its service's journal, and a writer whose unit is not `radon-<name>.service` maps through [`scripts/api/service_log_units.json`](../scripts/api/service_log_units.json) (`null` means no unit owns it). Socket first, then local `journalctl`. When neither can return lines, the route is still 200 with `available: false` and a reason. A malformed query is 400. On `/admin`, a unit row opens this journal only when its verdict is negative, and a writer row only when its state is error or the row is past its freshness window. Audited only on refusal or failure, like `status`.
- **Self-protection.** `radon-api` and `radon-nextjs` serve the panel: Stop is refused (`allowed_actions` is `["restart"]`, so the button is disarmed), and Restart, like Restart All, is answered first and runs about 1s later, detached, after a deploy-lock check. One detached action at a time. The operator CLI excludes `radon-control` from `radon stop|start|restart`, because the stack restart runs inside its cgroup.
- **Audit.** Each request writes a `radon-control audit {json}` journald line (actor from the API, peer uid, op, unit, verb, result, rc). FastAPI also logs `admin service action actor=... unit=... action=... ok=... rc=...`. Read with `journalctl -u radon-control -u radon-api | grep -E 'radon-control audit|admin service action'`.

`/admin/services` reports `status_source` once (`systemd`, `host-control`, `host-health`, `unavailable`) instead of repeating it per row. With the socket missing or the daemon down, rows fall back to `radon-health` and controls stay disarmed. Install path: `installed-units.sha256` pin, so `install-units` copies the unit on deploy; as a `.service` it is not enabled automatically (one-time `systemctl enable --now radon-control.service` on the app host; `setup-vps.sh` enables it on a fresh host).

## Network trust (Ops Plane step 2)

Changes to the checked-in declarations ship inert. Deploy never applies a
tailnet policy, a host firewall or a Hetzner Cloud Firewall; each is an operator
step below. Retain a working tailnet session and provider console access for
the app; retain recovery-IP SSH or the console for broker/demo until fresh
allowed and denied connections are verified.

The operator-applied cutover was verified on 2026-10-18: CI uses the app
private address, the app public SSH rule is absent, and broker/demo public SSH
is restricted to the configured recovery IPv4 `/32`. The final
[merged-policy deployment](https://github.com/joemccann/radon/actions/runs/39166228188)
passed all three Tailscale-before-SSH host jobs. Provider rules were fully
applied to their intended servers; broker/demo UFW remained inactive.
The generated [topology overview](radon-network-topology.svg) describes the
declarations, not a live firewall inventory. Recheck attachments and fresh
connections after any later change.

### Tailnet policy (`cloud/tailscale/policy.hujson`)

The [checked-in policy](../cloud/tailscale/policy.hujson) owns grants, tags and
access tests. [Offline policy tests](../cloud/tests/test_tailnet_policy.py)
pin its boundaries; neither proves which policy or tags are installed live.

The policy has no `ssh` rules: Tailscale SSH authenticates the source node,
not the local user, so a rule for `group:operator` also admits every other
user on an operator-owned node such as the shared Mac mini. The app and broker
run plain sshd with key auth and Tailscale SSH off
(`tailscale set --ssh=false`); the `tcp:22` grant reaches that sshd on the
tailnet address.

CI deploy jobs join as ephemeral `tag:ci` nodes and SSH to the app host's
tailnet address (`secrets.VPS_TAILNET_HOST`, `100.112.32.16`). The checked-in
policy owns that grant; apply it before the first tailnet deploy:

```json
"tagOwners": {
  "tag:ci": ["group:operator"]
}
```

```json
{
  "src": ["tag:ci"],
  "dst": ["tag:radon-app"],
  "ip":  ["tcp:22"]
}
```

That is SSH only: no 8321, no broker, no ops. The policy `tests` block asserts
`tag:ci` accepts `tag:radon-app:22` and denies the other service ports.
Creating the OAuth client, saving this grant live, and adding GitHub secrets
are operator steps (see [CI deploy over the tailnet](#ci-deploy-over-the-tailnet));
merging the file does not apply them.

**Symptom:** peer access is broader than the declared policy, or a required
operator path fails after a policy change.
**Prerequisites:** operator access to the Tailscale admin console, a saved live
policy, provider console access for the app, and verified recovery-IP SSH
to broker where applicable. Demo is outside this tailnet procedure. Schedule
changes outside regular trading hours.
**Blast radius:** saving a policy changes access for the whole tailnet; tagging
a server changes which grants match it. It does not restart Gateway.
**Safe diagnosis:** inspect the live policy and machine tags in the console
and compare them with the checked-in policy. Review device ownership from
current inventory; a dated list is not grounds to remove a device or log a
host back in.

1. Save the current console editor contents privately as `policy.before.hujson`
   and record the current machine tags before changing them.
2. Replace `__OPERATOR_LOGIN__` in a local copy of the checked-in policy with
   the operator's tailnet login. Add its `tagOwners` to the live policy first,
   keeping existing grants, then assign the matching tags to the intended
   machines. Enroll a host only if live inspection confirms it needs enrollment.
3. From the app provider console or a retained working session, run `tailscale set --ssh=false`
   so tailnet port 22 reaches sshd. Validate the rendered policy in the
   console, require its access tests to pass, then save it. Stop on any failed test or uncertain host identity.
4. **Verification:** open fresh SSH connections from the operator device to
   the app and broker while retaining their applicable recovery paths. Connect to
   each host's tailnet address: an SSH config alias can point at the public IP
   and pass without touching the tailnet. Confirm the
   app's direct `/health/lite` response is available from the operator device;
   check the declared denied paths from their intended source roles. An
   existing SSH session does not prove new connections work.

**Stop conditions:** do not close recovery access or remove devices until
required paths and denied paths are verified. If validation or access fails,
stop the rollout.
**Rollback:** restore `policy.before.hujson` in the console and undo tag changes
using the saved live inventory; verify fresh SSH access before continuing.
**Escalation:** use the retained working session or provider console and involve the
operator with tailnet administration access if policy restoration fails.

### Tailnet trust narrowing (`scripts/api/auth.py`)

The [auth implementation](../scripts/api/auth.py) owns peer parsing and mode
selection; [offline auth tests](../scripts/api/tests/test_tailnet_trust_narrowing.py)
pin them. `RADON_TRUSTED_TAILNET_PEERS` selects peers eligible for FastAPI's
JWT bypass. With `RADON_TAILNET_TRUST_MODE` unset or `log`, unlisted tailnet
peers still receive that bypass and produce `would refuse (log-only)` logs.
`enforce` withdraws it from unlisted peers. An empty usable list in enforcement
leaves only loopback trusted; unknown mode values enforce too. Forwarded and
cross-origin browser requests do not inherit peer trust. The private-net
health probe scope is unchanged.

**Symptom:** log-only warnings identify unlisted callers, or cloud-thin API
access fails after enforcement.
**Prerequisites:** operator access to the app host's `/etc/radon/env`, known
server-to-server callers, a private record of the prior settings and recovery
SSH. Verify the host role before changing configuration.
**Blast radius:** bypass changes affect all FastAPI routes. Reload only the
API with `radon unit restart radon-api.service`, supported by the
[operator dispatcher](../cloud/scripts/operator-radon.sh); this interrupts API
requests and pool connections but does not cycle Gateway or restart schedulers.
**Safe diagnosis:** inspect `journalctl -u radon-api --since -7d` for `tailnet peer`
lines and identify each caller before granting bypass. Absence of warnings
does not prove the caller inventory is complete.

1. Set `RADON_TRUSTED_TAILNET_PEERS` to the reviewed caller addresses in the
   host env; retain log mode and reload only the API as above.
2. Exercise required caller paths and account for every unlisted-peer warning.
   Do not add a peer merely to suppress its warning.
3. Set `RADON_TAILNET_TRUST_MODE=enforce` and reload only the API.
4. **Verification:** from a listed caller, request direct `/health/lite` without
   credentials and require its coarse IB-state payload. From an unlisted peer
   with network access to the API, the same request without credentials must
   return 401. A network refusal alone cannot prove API auth. HTTP 200 from
   `/health` alone also cannot prove bypass: untrusted callers receive only
   `{"status":"ok"}`. Confirm required cloud-thin reads still work.

**Stop conditions:** stop if caller identity, reload outcome or allow/deny
verification is uncertain; do not widen the list or alter Gateway holds to
make a probe pass.
**Rollback:** restore the saved peer list and mode, then reload only the API
and repeat verification. Returning to log mode restores broad tailnet bypass;
use it only as the deliberate prior configuration.
**Escalation:** retain sanitized refusal and unit-status evidence and involve
the operator if required callers remain blocked or an unlisted caller retains
bypass under enforcement.

### Weekly live drift check (`scripts/security_live_drift.py`)

The security loops review code only, and the policy and trust tests above are
offline. This weekly job compares the repo with what is live. It makes no
model calls and only reads: one Tailscale API GET, one BatchMode ssh command,
`gh api` GETs. Expected state lives in
[the live baseline](security-live-baseline.json); change it in the same PR as
the reviewed live change it records. [Tests](../scripts/tests/test_security_live_drift.py)
pin the parsing, the exit codes and the redaction.

| Check | Live source | Expected |
|---|---|---|
| `tailnet_policy` | `GET /api/v2/tailnet/-/acl` | `cloud/tailscale/policy.hujson`, order-insensitive, `__OPERATOR_LOGIN__` bound from live `group:operator` |
| `tailnet_trust` | `ssh -o BatchMode=yes root@radon-app` with a fixed command that prints only `PRESENT`/`ABSENT` and `LOG`/`ENFORCING` tokens for `RADON_TAILNET_TRUST_MODE` in `/etc/radon/env` | enforcing, per the narrowing runbook above |
| `github:<repo>:*` | rulesets, `main` protection, deploy keys (id, title, read_only only), `security_and_analysis`, for `joemccann/radon` and `joemccann/radon-security-reports` | the baseline |

It runs as the `com.radon.security-live-drift` LaunchAgent in the operator's
account on the Mac mini, Sunday 15:17 local. Not the `_radonbot` runner:
the check needs the operator's admin `gh` login and root ssh to the app host,
and every nightly agent can read the bot's home. Install or refresh it from a
reviewed clone of `main` (no sudo); re-run after changing the policy or the
baseline, since the job reads its installed snapshot:

```bash
python3.13 scripts/install_security_live_drift.py --activate
```

**Credentials the operator provisions** (paths are in the plist, values never are):

1. **Tailscale.** An OAuth client with only the `policy_file:read` scope,
   stored as `client_id=` and `client_secret=` lines in
   `~/.local/share/radon-security-live-drift/tailscale-oauth.env`, mode 0600,
   owned by the operator. Absent or group-readable: `operator_required`.
2. **GitHub.** None while the operator's own `gh` login is admin on both
   repos. For least privilege, put a fine-grained token with Administration:
   read and Metadata: read on both repos in `github-token` (0600) in the same
   directory; the job then uses it instead of the `gh` login.
3. **ssh.** The operator's existing BatchMode root ssh to `radon-app` (the
   release coordinator uses the same path). Nothing new.

**Output.** The private report (the [report template](security-report-template.md)
rules, summary table first, a Coverage limits row) is written 0600 to
`~/.local/share/radon-security-live-drift/reports/live-drift-<date>.md`. It is
not pushed to `joemccann/radon-security-reports`: that path uses the bot's
write deploy key, and this job stays read-only. `launchd.log` beside it holds
only the public line,
`radon-live-drift ts=<utc> ok=N drift=N operator_required=N error=N`, which never
carries names, ids, ACL contents, hostnames or values.

**Exit codes:** 0 all ok, 1 drift, 75 operator required or incomplete, 2 usage.
**Manual run:** `python3.13 -I ~/.local/share/radon-security-live-drift/current/scripts/security_live_drift.py --repo-root ~/.local/share/radon-security-live-drift/current --checks github --out /tmp/drift.md`.
**Stop conditions:** the job changes nothing. A drift row is reconciled by the
owning runbook (policy, trust narrowing, branch protection), never by editing
the baseline to match without review.
**Rollback:** `launchctl bootout gui/$(id -u)/com.radon.security-live-drift`
and remove its plist.

### IBC trusted API clients

Nothing in deploy, setup or compose sets IBC `TrustedTwsApiClientIPs`; the old reference file `cloud/ibc-overrides/trusted-ips.txt` was deleted as unread. The gnzsnz image relays `4003 -> 127.0.0.1:4001` with socat inside the container, so every API client reaches the Gateway as `127.0.0.1`. Who can open `4001` is decided by the compose bind address and the host and Hetzner firewalls below, not by IBC. If a Gateway is ever run without the socat relay, set `TrustedTwsApiClientIPs=127.0.0.1,10.0.0.2` in its IBC `config.ini` and restart it (one 2FA).

### Host firewalls (`cloud/scripts/host-firewall.sh`)

Declared ufw rulesets, operator-run only. Deploy (`deploy.sh`, the root helper, `ci.yml`) never calls it; `setup-vps.sh` `open_firewall` applies the same app set at bootstrap (`cloud/tests/test_host_firewall.py` pins the parity and the no-deploy fact). Default is a dry run that prints the exact `ufw` commands; `--apply` (root) runs `ufw --force reset`, the rules, `ufw --force enable`.

Sources are env, IPv4 `/32` only (anything wider is refused): `RADON_FW_OPERATOR_SOURCES` (laptop `100.98.36.17`, Mac mini `100.87.184.89`, phone `100.113.204.20`, plus a public recovery address) and `RADON_FW_OPS_SOURCES` (future ops hosts; leave empty until they exist). Each ops `/32` gets `allow 8341/tcp` then `deny` everything else, ahead of every broad allow (ufw is first-match).

- **App:** 22/tcp any (CI now SSHes over the tailnet; this ufw allow still matches `tailscale0`. Do not narrow it in this cutover. Public SSH is the Hetzner Cloud Firewall rule below), 80/443 any, 41641/udp, 8321 from operator `/32`s and from `10.0.0.4` (broker watchdog). The blanket `allow in on tailscale0` and the `10.0.0.0/16` 8321 rule are gone.
- **Broker** (ufw inactive today): 22 from operator `/32`s only (refuses to run with none), 4001 and 8340 from `10.0.0.2`, 41641/udp, deny else.
- **Docker caveat:** ports Docker publishes (broker `10.0.0.4:4001`) are DNAT'd before ufw's INPUT chain, so the 4001 rule documents intent but does not filter. 4001 is protected by its bind address: `10.0.0.4` is reachable only from radon-private, whose only other member is the app.

Rollout, one host at a time, off RTH, with a second SSH session open:

1. `RADON_FW_OPERATOR_SOURCES='100.98.36.17 100.87.184.89 100.113.204.20 <recovery-ip>' bash cloud/scripts/host-firewall.sh --role broker` and read the output.
2. Same command with `--apply` as root on the broker. Verify: `ssh radon-broker true` from the laptop; from the app, `curl --cacert ... https://10.0.0.4:8340/healthz` (spof-host-split.md) and `/health` `auth_state=authenticated`.
3. Repeat with `--role app` on the app host. Verify `curl -fsS https://app.radon.run/health`, the broker watchdog's `GET http://10.0.0.2:8321/health`, and a CI deploy (`gh run list --workflow=ci.yml --limit 1`).

R-728 / REL-309: before reset, both entrypoints snapshot `/etc/ufw` and `/etc/default/ufw` under a root-only `/etc/radon-ufw-rollback.*` directory. Command failure or TERM/INT restores the prior policy and its enabled/disabled state. Successful replacement or rollback removes the snapshot. Failed rollback retains the directory and prints its path; SIGKILL/power loss also requires manual recovery from the printed snapshot. The destructive `wipe-vps.sh` decommission removes these retired snapshots while retaining active firewall rules; complete any required rollback before wiping.

As root, set `BACKUP=<printed /etc/radon-ufw-rollback.* path>`, then run `cp -a "$BACKUP/ufw/." /etc/ufw/ && cp -a "$BACKUP/default-ufw" /etc/default/ufw`. Run `ufw --force enable` when the restored file says `ENABLED=yes`, otherwise `ufw --force disable` for `ENABLED=no`; refuse an unknown value. Verify access through the second session before removing the backup.

### Hetzner Cloud Firewalls (`cloud/hetzner/firewalls/`)

`fw-radon-app.json`, `fw-radon-broker.json`, `fw-radon-demo.json`, `fw-radon-ops.json` are `hcloud firewall replace-rules` rule files, inbound only (anything not listed is dropped; outbound is open). `hcloud_firewalls.py` renders `__OPERATOR_RECOVERY_IP__/32` from `--recovery-ip` (one public IPv4) and prints the commands; `--apply` runs them with your own `hcloud` context. Deploy never calls it (`cloud/tests/test_hetzner_firewalls.py` pins the shapes and that fact).

- **fw-radon-app:** 80/443 any; 41641/udp any. Public tcp/22 is closed in the declared rules. CI SSH uses the tailnet, and recovery uses the Hetzner web console; see [CI deploy over the tailnet](#ci-deploy-over-the-tailnet).
- **fw-radon-broker:** 22 from the recovery `/32`; 41641/udp any. No web ports.
- **fw-radon-demo:** 22 from the recovery `/32`; 80/443 any. No Tailscale UDP rule: demo has no Tailscale interface and no IB connection. The FastAPI `8321` and Caddy admin `2019` ports remain container-only.
- **fw-radon-ops:** 22 from the recovery `/32`; 80, 443 any; 41641/udp any.
- No 4001/8340 rules: Hetzner Cloud Firewalls filter the public interface only, so the app-to-broker private-net path (`10.0.0.2` -> `10.0.0.4:4001/8340`) never passes them. The deployed path is constrained by private/loopback binds and the broker's app-only 8340 filter; the UFW rules above are a separate declaration, not proof that UFW is active.

**Symptom:** firewall apply fails, reports an unavailable inventory, or times
out while replacing rules or attaching a firewall.
**Prerequisites:** the operator's intended `hcloud` context, independently
confirmed provider server identity, a saved copy of the prior rules and
attachment, and a second recovery SSH session. Provider server names are not
Tailscale hostnames; verify the app provider name `radon-app` against its public `5.78.148.38` and private `10.0.0.2` addresses.
**Blast radius:** replacement or attachment changes public access to the selected
server; a partial apply can leave its rules or attachment changed.
**Diagnosis:** inspect the [tool](../cloud/hetzner/firewalls/hcloud_firewalls.py)
and its [offline refusal tests](../cloud/tests/test_hcloud_firewall_faults.py).
An unavailable or malformed inventory refuses before mutation. A mutation timeout
is indeterminate, not proof that the provider rejected it: inspect live
rules and attachment before another apply. Do not infer absence from an error.

Rollout, one server at a time:

1. Dry run: `python3 cloud/hetzner/firewalls/hcloud_firewalls.py --firewall fw-radon-broker --server radon-broker --recovery-ip <your public ip>`.
2. Same with `--apply`, only after reviewing the rendered rules and target. Verify fresh broker SSH both over the tailnet and over public IPv4 from the recovery `/32`; public IPv6 SSH and an independent public IPv4 source must be denied. Confirm a direct Tailscale UDP path still works. From the app verify private `10.0.0.4:4001`, the broker's 8340 `/healthz`, and authenticated readiness through the [host-split owner](spof-host-split.md).
3. For `--firewall fw-radon-app --server radon-app`, first confirm a green tailnet CI deploy and fresh tailnet SSH, and retain that session plus Hetzner console access. The app rules remove public tcp/22 and retain 80/443 and 41641/udp. Review the dry run before applying; verify fresh tailnet SSH, blocked public tcp/22, `https://app.radon.run/edge-health/ping`, and another successful CI deploy through the [deployment owner](../cloud/CLAUDE.md#deployment-contract).
4. For demo, dry run `python3 cloud/hetzner/firewalls/hcloud_firewalls.py --firewall fw-radon-demo --server radon-demo --recovery-ip <your public ip>`. Retain a public SSH recovery session and Hetzner console access, confirm the recovery IPv4 from the server-observed SSH source, then apply only to provider server `radon-demo` (`5.78.181.75`). Verify a fresh SSH connection from that `/32`, denied public IPv6 SSH and SSH from an independent IPv4 source, HTTP/HTTPS over both families, and `https://demo-api.radon.run/health` returning 200. Demo has no tailnet recovery path.
5. Apply `fw-radon-ops` only after independently identifying its server.

**Stop:** stop on any refusal, timeout, unexpected rules/attachment or failed
fresh-access check. Never replay an uncertain mutation to discover its outcome.
**Verification:** compare the installed rules and attached server against the
reviewed dry run; successful command exit alone does not establish reachability.
**Rollback:** restore the saved prior rules and attachment after inspecting the
actual outcome. `hcloud firewall remove-from-resource <fw> --type server --server <name>`
removes an attachment only; it does not restore replaced rules. Detach only when
that matches the saved prior state and the recovery path is verified.
**Escalation:** preserve sanitized failure and target evidence, keep the second
session open, and involve the operator with provider access if state or recovery
access cannot be established. Do not continue to the next server.

Protection (once, both servers): `hcloud server enable-protection radon-app delete rebuild` and `hcloud server enable-protection radon-broker delete rebuild`. Verify `hcloud server describe <name> -o json | jq .protection` shows `delete` and `rebuild` true. Disable with `disable-protection` before a deliberate rebuild (spof-host-split.md "Never").

### Recovery IP changes and roaming

**Use:** update broker/demo public SSH when the operator changes networks or
the ISP changes its public IPv4. Devices behind the same home NAT usually
share that IPv4; a laptop on another network does not. Operator OpenSSH over
Tailscale to app/broker is independent of this public address. Demo has no
tailnet path. The app has no public SSH rule to update.

**Prerequisites:** authenticated Hetzner access with console recovery, the
intended new public IPv4 independently confirmed, and a private copy of the
existing rules and attachments. Keep an old working session if available.
The checked-in placeholder is deliberate: do not commit the operator's real
recovery address or broaden it to a subnet to accommodate roaming.

1. In Hetzner, verify `fw-radon-broker` is attached only to broker and
   `fw-radon-demo` only to demo. Change the source of the existing inbound
   TCP22 rule to the new public IPv4 `/32`, one firewall at a time. Preserve
   the other rules and outbound behavior; do not edit `fw-radon-app`.
2. A CLI update is also possible using the existing renderer with the new
   bare IPv4 in `--recovery-ip`. Review the dry run first: `--apply` replaces
   the complete rule set, not just the SSH source. If live rules have other
   approved changes, reconcile them before using full replacement.
3. Verify a **fresh** SSH connection from the new network to that host.
   Test an independent non-allowlisted IPv4 source and public IPv6: both
   must fail. An existing session is not evidence that a new login works.
4. Confirm demo HTTP/HTTPS over both families, or broker tailnet SSH/direct
   UDP and app-to-broker private health, as applicable. Only then update the
   other firewall. No repository edit or application deploy is needed for an
   address-only change.

**Stop:** do not change the second host if the first fails fresh access or
expected denials. Use the authenticated provider console to inspect/correct
that one source. Do not open SSH to all IPv4/IPv6 as a diagnostic shortcut.
**Reversal:** restore the saved previous `/32` on that host and verify from
that network, or correct the new `/32` using console access. Restoring a source
rule does not alter SSH keys, tailnet ACLs or service state.
**Escalation:** if provider console access is unavailable, involve the Hetzner
account owner; neither a repository revert nor changing an SSH hostname can
undo an installed provider firewall.

### CI deploy over the tailnet

`stage-release`, `prepull-images`, and `deploy` in `.github/workflows/ci.yml`
check out this repo, then join the tailnet with the in-repo composite
`.github/actions/connect-tailscale` (OAuth client, `tags: tag:ci`) then SSH
to `secrets.VPS_TAILNET_HOST` (`100.112.32.16`) with `secrets.VPS_SSH_KEY`
and host-key `secrets.VPS_SSH_FINGERPRINT`. They no longer use
`secrets.VPS_HOST`. The public address secret stays defined for anything
that still needs it; these three jobs do not read it.

`tailscale/github-action` is not on the joemccann/radon Actions allowlist
(GitHub-owned, `appleboy/ssh-action`, `astral-sh/setup-uv`, the two Docker
build actions, `oven-sh/setup-bun`; every third-party pin is a full commit
SHA). A `uses:` of a disallowed action fails the whole workflow at parse
time, including PR runs whose deploy jobs are skipped. The composite
installs pinned Tailscale `1.94.2` (sha256 literal in the action) and
calls `tailscale up --authkey=${TS_OAUTH_SECRET}?preauthorized=true&ephemeral=true`
with `--advertise-tags=tag:ci`, matching that official action's OAuth path.

Hetzner Cloud Firewalls filter the public NIC only. Tailnet SSH to port 22
does not traverse `fw-radon-app`. Closing public 22 is safe only after a
green deploy has used the tailnet path.

The cutover is complete; the sequence below is for a new installation or a
reviewed recovery, not work that deploy performs. Do not reorder it:

1. **Create the Tailscale OAuth client and ACL.** In the Tailscale admin
   console, add `tag:ci` to tagOwners (`group:operator`), save the grant
   above (`src tag:ci` -> `dst tag:radon-app` `tcp:22`), and require the
   policy tests to pass. Create an OAuth client whose tags are exactly
   `tag:ci` with the `auth_keys` write scope (the GitHub Action mints an
   ephemeral auth key; every tag on the client must match `tags: tag:ci`).
   Add these secrets to the GitHub **Production** environment (same place as
   `VPS_SSH_KEY`, main-only):
   - `TS_OAUTH_CLIENT_ID`
   - `TS_OAUTH_SECRET`
   - `VPS_TAILNET_HOST` = `100.112.32.16` (set 2026-10-18)
   - `VPS_SSH_FINGERPRINT` = SHA256 fingerprint of the app host's **ECDSA**
     key (set 2026-10-18; `ssh-keyscan -t ecdsa 100.112.32.16 | ssh-keygen
     -lf - -E sha256`, store the `SHA256:...` value). Not ed25519: drone-ssh
     1.8.2, which `appleboy/ssh-action` v1.2.5 runs, negotiates ECDSA first,
     and an ed25519 fingerprint fails every step with `host key fingerprint
     mismatch`. The same key answers on the public and tailnet addresses.
2. **Merge, then confirm one successful deploy over the tailnet.** Watch
   `gh run list --workflow=ci.yml --limit 1` on the first main push after
   merge. The three host jobs must Connect Tailscale then SSH. Do not touch
   `fw-radon-app` until that run is green.
3. **Only then** apply the declared `cloud/hetzner/firewalls/fw-radon-app.json`
   rules to Hetzner firewall `fw-radon-app` with `hcloud_firewalls.py`.
   They omit public tcp/22 and retain 80/443 and 41641/udp. Keep the
   operator tailnet SSH session and Hetzner console access available.
   Verify fresh tailnet SSH, blocked public tcp/22,
   `https://app.radon.run/edge-health/ping`, and a subsequent successful CI deploy.
4. **Recovery** after public 22 is closed is the Hetzner web console
   (not public SSH). Keep a tailnet SSH session from an operator device
   while applying the firewall change. Use console access to restore the
   last working tailnet/sshd configuration and verify fresh tailnet SSH;
   public app SSH remains closed.

**Stop:** stop if the OAuth client cannot mint a tagged key, if Connect
Tailscale or SSH fails, or if a deploy after closing public 22 fails.
Keep the provider firewall in place and diagnose from a retained tailnet
session or the Hetzner console. A failed tailnet join is not evidence that
public SSH must be opened.
**Verification:** one green `ci.yml` deploy whose SSH target was the
tailnet address, then (only after step 3) a public `nc` to port 22 on the
app's public IP fails while tailnet SSH still works.
**Rollback:** restore the reviewed last-working client/ACL or SSH
configuration through the admin/provider consoles, preserving the app's
closed public SSH boundary. Reverting `ci.yml` alone to `secrets.VPS_HOST`
cannot restore access while the provider blocks public22. Any broader network
rollback is a separate operator-reviewed change; a deploy never applies it.

## Health monitoring (isolated daemon + edge surface)

The health surface is **decoupled from the trading stack** so it keeps reporting precisely when the stack is down. Two layers plus an off-box witness:

- **`radon-health.service`** (`scripts/health_service/`, stdlib-only) — a standalone daemon on `127.0.0.1:8330` with **no `Requires=`/`After=radon-ib-gateway`**. (Since 44e89e1b no app unit is `PartOf=` the Gateway either: `radon-api`, `radon-relay`, `radon-monitor` carry `After=` ordering only, so a Gateway stop or 2FA restart leaves the app plane running. A unit that IS cleanly stopped does not `Restart=always` back; use `radon restart`.) `Restart=always` + `StartLimitIntervalSec=60`/`StartLimitBurst=5` so a crash-loop parks as `failed`, not an invisible hot-loop. Imports **nothing** from the trading stack (enforced by a subprocess isolation test).
  - `GET /healthz` — zero-I/O static `200` (liveness pin).
  - `GET /status` — **always `200`**; concurrent live probes (`radon-api` via `/health/lite`, relay/Next.js/IB-gateway TCP) + cached `systemctl` unit states (`active(exited)` reads `up`) + the Turso `service_health` table (read over stdlib libSQL HTTP — no libsql import; degrades to `unknown` on any failure). Degraded sources are body fields, never error codes.
- **Caddy edge** (`app.radon.run`): `GET /edge-health/ping` — static `respond "ok" 200`, the **never-502 floor** (depends only on Caddy). `GET /edge-health/status` → `reverse_proxy 127.0.0.1:8330`. **Caveat:** every failure mode of `/edge-health/status` is ALSO `200`: an upstream 5xx (`handle_response @down`) and a dial-refused daemon (`handle_errors`, the Caddy-synthesized 502) are both rewritten to `{"reachable":false,"observer":"caddy"}`, i.e. `200` with `reachable:false` and no `ok` field. A status-code-only uptime monitor therefore reads UP in every state except Caddy dead: pin the external monitor on the body (`ok` is a boolean and `overall_state` is `up`), never on the status code. The repo prober already does (`scripts/health_probe/probe.py` `_classify_status_payload` treats the synthetic body as `invalid`). `/edge-health/ping` is the guaranteed floor.
- **Off-box prober (Tier-3):** `.github/workflows/external-health-probe.yml` hits the public edge from off the VPS and UPSERTs to the Turso `external_probe` table (`scripts/health_probe/`), so a whole-box outage is still recorded externally. `scripts/health_probe/reader.py` flags a stale `external_probe` row after two hours (`STALE_AFTER_SECONDS`). The workflow cron is `1-56/5 * * * *` (every five minutes, off the top of the hour). GitHub's scheduler had stretched those runs to 2-5 hour gaps by 2026-09-26, past that window, so the Mac mini dispatches the same workflow every 300 seconds and the cron is the fallback while the mini is down. Credential placement, installation and verification are owned by [External probe dispatch](#external-probe-dispatch).

**Consumers:** the always-on IB status chip (`web/lib/IBStatusContext.tsx`) reads `/edge-health/status` in prod (falls back to `/api/admin/health` in dev / as a prod safety net). The admin panel stays on `/api/admin/health` (needs `managed_accounts`). The `/health` payload itself is **trust-scoped**: public/proxied callers get `{"status":"ok"}` plus `revision` when `<repo>/REVISION` is one lowercase 40-hex sha (the demo VM deploy writes that file; production does not). Account and IB state go to trusted peers only (loopback, tailnet `100.64.0.0/10`, Hetzner private net `10.0.0.0/16`; never a request carrying reverse-proxy forwarding headers). Any watchdog or off-box probe that needs the full payload must originate from one of those peers, not via Caddy. See `scripts/api/CLAUDE.md` and `scripts/health_service/CLAUDE.md`. The demo drift check is owned by [`demo-environment.md`](demo-environment.md).

**Recovery heartbeat:** the `awaiting_2fa → authenticated` pool reconnect (`pool.reconnect_all`) is driven server-side by a FastAPI lifespan task (`_ib_recovery_heartbeat_loop`, 15s) — independent of any browser poll, since the chip is now a read-only consumer. The every-minute `radon-ib-watchdog` `/health` curl is the slower backstop.

### External probe dispatch

The Mac mini launchd agent asks GitHub to run the Tier-3 probe when the hosted cron slips. It does not probe the edge itself and it does not restart any trading service.

**Install** on the mini, from any checkout of this repo:

```bash
bash scripts/setup_external_probe_dispatch.sh
```

`scripts/setup_external_probe_dispatch.sh` copies `config/com.radon.external-probe-dispatch.plist` to `~/Library/LaunchAgents/com.radon.external-probe-dispatch.plist`, substitutes `__HOME__` with `$HOME`, lints the plist, then `launchctl bootout`, `bootstrap`, and `enable` for `gui/$(id -u)/com.radon.external-probe-dispatch`. `StartInterval` is 300 seconds and the job runs at load. Each fire is `gh workflow run external-health-probe.yml -R joemccann/radon --ref main`. The probe job runs only when `github.ref` is `refs/heads/main`, so a dispatch on another ref is skipped and never receives the Turso or freshness secrets. The workflow reads `TURSO_DB_URL`, `TURSO_AUTH_TOKEN` and `RADON_PROBE_FRESHNESS_TOKEN` from the `health-probe` GitHub Environment, which requires a `main`-only deployment branch policy. Store them there, not in repository secrets; the research cut reads a read-only Turso token from the `research-cut` Environment. With that Environment policy enforced, a branch cut from an older, unguarded commit gets no production database credential. Missing the freshness token fails the probe while the market is open. The workflow concurrency group `external-health-probe` queues at most one run and does not cancel an in-flight probe, so a mini dispatch cannot cut a cron run short.

**Prerequisite.** `gh auth status` must succeed on the mini. The script still loads the agent when it does not, prints a warning, and the next interval retries. A dispatch with no `gh` login writes the stderr log and does not change Turso.

**Logs.**

- `$HOME/radon-weekend/logs/external-probe-dispatch.log`
- `$HOME/radon-weekend/logs/external-probe-dispatch.err`

**Verify** (read-only). `launchctl print "gui/$(id -u)/com.radon.external-probe-dispatch"` shows the label and the 300-second interval. The stdout log should show a `gh` dispatch rather than a traceback. A green workflow run is not proof a row landed: `scripts/health_probe/reader.py` still flags a stale `external_probe` row after two hours whichever trigger wrote it.

**Stop conditions and escalation.** If GitHub authentication fails or completed runs leave the probe stale, stop reinstalling the dispatcher. The operator should inspect the existing workflow failure and its Environment configuration; do not move credentials into repository secrets to bypass an Environment refusal.

**Stop / rollback.** `launchctl bootout "gui/$(id -u)/com.radon.external-probe-dispatch"` removes the mini dispatch. Leave `.github/workflows/external-health-probe.yml` in place: its cron is the fallback while the mini is down.

**IVRank snapshot heartbeat (2026-09-26).** `scripts/fetch_ivrank.py` writes a heartbeat to the `service_health` table on every cycle. Previously, a Turso read timeout on the snapshot write (`upsert_scan_snapshot`) would skip the heartbeat entirely, leaving the previous day's `ok` row in place while the snapshot JSON advanced — the admin panel read "overdue" with no error to explain it. Now both the row upsert and the snapshot write are bounded independently and their failures are **folded into the heartbeat** instead of silencing it. When either write fails, the cycle records an `error` heartbeat with:
- `class: "db_write_failed"`
- `message` containing the underlying exception text (e.g., `"ivrank snapshot write failed: <error>"` or `"ivrank row upsert failed: <error>"`)

An on-call engineer seeing an `ivrank` row with `status: "error"` and `class: "db_write_failed"` now knows the root cause immediately — the write path is blocked, not the data source. The JSON fallback at `data/ivrank.json` still advances on every run, so the API surface remains available even when the DB write is degraded.

## Service Health & Watchdogs

Every dual-write service writes a row to the `service_health` Turso table on every cycle, including no-op short-circuits. The Next.js `<ServiceHealthBanner />` reads the latest row per service and renders a category-aware banner.

| Category | Stale state |
|----------|-------------|
| `scheduled` | Red — banner alerts; treated as outage |
| `on-demand` | Amber — dormant chip; suppressed from alerts |

Staleness windows live in `web/lib/serviceHealthWindows.ts`. Cycle-driven writers (`newsfeed-scraper`, `journal-sync`, `cri-scan`) use tight windows (~cadence × 3). Event-driven writers (`watchdog-alerts`) use 24h windows because "no event" is the healthy state. Equibles writers are registered there: daily 26h (`equibles-short-crowding`, `equibles-filing-forensics`), weekly 8d (`equibles-13f`, `equibles-ats-venue-share`, `equibles-cot-positioning`). An `ok` row with null `last_error` that still renders stale is a registration gap, not a dead writer.

**A row that NEVER appears is worse than a stale one.** A registered service whose row was never written renders as an outage the banner cannot explain and the watchdog cannot attribute. All five Equibles producers hit exactly that: `EquiblesClient()` raises `EquiblesAuthError` at construction when `EQUIBLES_API_KEY` is unset or rejected, and the construction sat OUTSIDE the block that owns health reporting, so each oneshot died before any `_record_health` call. No `service_health` row was written at all — not even an error row — and with the key then missing from `cloud/config/required-env.txt` the deploy preflight passed happily. Every producer must construct its client, resolve its ticker universe, and take its `parser.error(...)` exits INSIDE the health-reporting block, so an auth failure, an exhausted allowance, or an empty watchlist all leave an `error` row before the process exits. `EQUIBLES_API_KEY` is in `cloud/config/required-env.txt` as of PR #104, so the deploy preflight gates on it and the per-producer `error` heartbeat is the second layer that catches a key the API rejects at run time. `scripts/tests/test_service_registration_completeness.py` enforces the construction rule statically. The units and operator checks are in [`cloud-services.md`](cloud-services.md) §Equibles.

**A partial cycle is not a healthy cycle (R-294 / R-295).** Both `fetch_equibles_ats_venue_share` and `fetch_equibles_short_crowding` used a write gate that passes on ONE ticker: `payload_has_data` / `is_payload_valid` only test that the row list is non-empty. A run that served 3 of 40 tickers and then hit the daily allowance therefore wrote `ok` AND replaced the complete snapshot underneath it, and looked identical to a full cycle in `service_health` and on the panel. Both now apply a coverage gate — below `MIN_COVERAGE_RATIO` (60%) of the resolved universe the cycle records `error`, keeps the previous snapshot, and persists `requested` / `covered` / `failed` in the health row (including on the abort path, since a failure at ticker 3 and one at ticker 39 are different operational facts). The ratio is scoped to universes of `MIN_UNIVERSE_FOR_RATIO` (5) or more: one failure out of two is 50%, and a two-ticker run is a deliberate `--tickers` override rather than the scheduled sweep.

**A wall-clock budget abort is a third class, and it is not an allowance failure.** `fetch_equibles_ats_venue_share` and `fetch_equibles_filing_forensics` each bound the whole sweep with `SWEEP_BUDGET_S` and each call with `TICKER_FETCH_BUDGET_S`, so a tarpitted Equibles endpoint no longer runs into the unit's `TimeoutStartSec`. A per-ticker timeout replaces the shared Session and continues the walk; only a spent sweep budget stops. ATS scores coverage against portfolio ∪ watchlist, not the rotating Nasdaq-100 / Russell 2000 / S&P 500 tail, so an unreached index name is not a thin cycle. An empty-cycle `message` includes `codes` so a timeout is not read as a missing series. Raising `TimeoutStartSec` is the wrong move ([`incident-runbook.md`](incident-runbook.md) `equibles-ats-sweep-timeout`). The budget values live in the two scripts and are pinned against their units by `test_sweep_budget_fits_inside_unit_start_timeout`.

**A suppression window needs a cause (R-615 / R-616).** `fetch_equibles_ats_venue_share` stamped `next_attempt_at` with the next weekly fire on EVERY error branch, and the watchdog suppresses re-pages until that deadline — so a revoked key or a wedged client bought one page and then seven days of silence. The embargo is now written only for a cadence-bound failure (`EquiblesRateLimitError`); every other failure keeps paging until an operator acts. The same handler also normalises a naive `now`, so the error path can no longer raise a `TypeError` and exit with no `service_health` row at all.

**A rate limit is cycle-fatal, not a ticker gap.** `EquiblesRateLimitError` and `EquiblesAuthError` both subclass `EquiblesAPIError`, which is what the per-ticker handlers caught. Once the allowance is exhausted every remaining ticker fails for the same reason, so the loop recorded 37 individual "errors" for one condition and still finished. Both now propagate out of the per-ticker handler; a rejected key is tried once, not once per ticker. A genuine per-ticker condition (a 404 on a delisted name) still isolates.

**Ticker scope.** Both producers refresh only the Turso `watchlist` table, while `/api/equibles-smart-money-13f` and `/api/equibles-filing-forensics` accept any ticker. An off-watchlist ticker has no row, and both routes serve `missing: true` — the same shape a watchlist ticker gets when no institution has filed.

**Incident artifacts.** `scripts/incident_watchdog` writes `data/incidents/incident-*.json`. Laptop `com.radon.incident-responder` (`scripts/incident_responder.py`, 10 min) mirrors to `data/incidents_remote/` and analyzes open files older than 12 min. Cases: [`incident-runbook.md`](incident-runbook.md). Triage: `/incident <path>`.

**Grok P1 responder (VPS clone).** A delivered watchdog P1 also inserts `watchdog_pages`. After [finalization](grok-page-responder.md#finalize-and-verify), `radon-grok-responder.timer` claims them as the isolated `radon-responder` account. Until then, and after a rollback, the legacy `radon-grok-page-responder.timer` claims them from `/home/radon/radon-page-responder`. Laptop launchd is off. Unless the runbook says stand down, the live unit TDD-ships. After the live deploy gate, `scripts/deploy_notify.py` sends `radon deploy live` (priority 0). Spec: [`grok-page-responder.md`](grok-page-responder.md).

**Probe bearer.** `/api/service-health` is Clerk-protected. The loopback nextjs-db-watchdog sends `Authorization: Bearer $RADON_PROBE_FRESHNESS_TOKEN`. HTTP 401/403 is unknown (auth perimeter), never a Turso wedge. Do not add the route to `isPublicRoute`.

**Watchdog** (`scripts/watchdog/`) runs in four buckets (`intraday`, `continuous`, `daily`, `error`), each with its own timer. Alerts route to Pushover (P1 only) with per-service cooldown and hysteresis, plus an always-on `watchdog-alerts` row in `service_health` so the dashboard banner reflects fires even without an external channel. A delivered P1 also inserts `watchdog_pages` for the VPS responder above. Laptop launchd is off. After a release passes the live deploy gate, `scripts/deploy_notify.py` sends a normal-priority Pushover (`radon deploy live`, never P1). Ack with `python -m scripts.watchdog ack <service>`. The `error` bucket explicitly skips `watchdog-alerts` itself to avoid recursive alerting. (Discord support was removed 2026-05-19.)

**Banner humanization.** `service_health.last_error` JSON payloads are rewritten into operator-friendly copy before render (`humanizeServiceHealthError` in `web/lib/serviceHealthError.ts`).

**Database access pattern (post-2026-05-20):** production processes go direct-to-cloud. No DB client can open a replica and no setting turns one on. The libsql embedded-replica architecture (`data/replica.db`) was retired after multi-writer WAL contention and then single-writer frame conflicts between the replica owner and direct-cloud writers. Reads cost +30–60 ms per cloud round-trip, absorbed by SWR caching. The `replica_watchdog` handler was deleted with the replica; `data/replica.db` must not exist on any host. See `feedback_libsql_replica_one_writer.md`.

**Market-hours gate.** Handlers tagged `requires_market_hours=True` (`fill_monitor`, `journal_sync`) only run during their session window: 09:30-16:00 ET by default, or 04:00-20:00 ET for `fill_monitor` (`session_window = "equity_ext"`, so outsideRth stock fills reach `/orders` after the cash close). The FastAPI orders-sync tick uses that window and also 20:00-03:50 ET (Sunday 20:00 through Saturday 03:50) so overnight stock fills reach `/orders` instead of waiting until 04:00. Portfolio sync stays on the equity_ext window. Confirm the `orders-sync` heartbeat directly during that overnight window: the intraday watchdog timer does not fire then ([`radon-watchdog-intraday.timer`](../cloud/services/radon-watchdog-intraday.timer)). The daemon converts UTC to ET via `zoneinfo.ZoneInfo("America/New_York")` so DST is handled automatically; a fail-open UTC-5 fallback fires only if the host is missing `tzdata`. Never hardcode a fixed offset for ET — it silently shifts the window 1h every DST season.

## Cash Flows

`scripts/cash_flow_sync.py` parses `CashTransaction` rows from an IBKR Flex Activity statement and upserts into the `cash_flows` Turso table. Surfaces on `/orders` via `web/components/CashFlowsSection.tsx`.

**Cadence:** the sFTP-delivered Activity statement: `radon-flex-pull.timer` (Tue..Sat 07:30 ET) -> `scripts/flex_delivery_ingest.py` -> `cash_flow_sync --from-file`. That ingest is the only path that writes `cash_flows` and it owns the `cash-flow-sync` service-health row (`ok` after a successful run or an already-applied duplicate statement, `error` with the exit code when the run fails). The row reports the batch's worst outcome: once any file in a run heartbeats `error`, later `ok` heartbeats in the same process are suppressed (REL-210, `scripts/flex_delivery_ingest.py`), because the sftp listing is unsorted and a stale duplicate routinely sorts after a failing new statement. The monitor daemon's `CashFlowSyncHandler` is not registered (2026-09-02); a weekday SendRequest is off by policy. Query ids and the pull unit: [`cloud-services.md`](cloud-services.md) "Flex sFTP pull".

**Throttle backoff.** Only Flex code 1018 is a rate limit; the breaker ladder is 90s -> 5m -> 15m -> 1h. 1001/1009 take the soft lane; 1019 on a poll is not an error. Detail: `scripts/monitor_daemon/CLAUDE.md`.

## Legacy Flex aggregate gross coverage

For operator-only rebuilding from saved execution-level statements, follow the
[Flex recovery procedure](cloud-services.md#legacy-flex-aggregate-cleanup),
including backup, review, stop conditions and post-commit recovery.

## Deployment

`git push origin main` triggers `.github/workflows/ci.yml`. Superseded test jobs
may cancel independently, but the production deploy job uses a non-canceling
`deploy-production` concurrency group. It joins the tailnet as `tag:ci` and
SSHes to the app host tailnet address as `radon`, extracts
`cloud/` from the tested `${{ github.sha }}` into an immutable support runner at
`/home/radon/.radon-deploy-runners/<sha>.<run>/cloud`, and invokes that runner's
deploy script. The monorepo [`cloud/`](../cloud/) directory is the canonical
source for deploy code, systemd units, Caddy, and the IB Gateway Compose
project. Host env is loaded only from `/etc/radon/env` (`0640` root:radon).
`/home/radon/radon-cloud/.env` is retired, including any `.env.bak-*` files
in that directory. `setup-vps.sh` `create_etc_radon_dir` does not create
that retired file.

After this release's deploy finishes, reinstall the units, run the drift
audit once, then move the retired file and its backups into a root-only
directory. Do not print those files.

```bash
sudo /usr/local/sbin/radon-deploy-root install-units
sudo systemctl start radon-drift-audit.service
sudo install -d -m 0700 -o root -g root /root/radon-retired-env
sudo mv /home/radon/radon-cloud/.env /root/radon-retired-env/
sudo bash -c 'shopt -s nullglob; mv /home/radon/radon-cloud/.env.bak-* /root/radon-retired-env/'
```

`install-units` copies the hashed unit bodies and reloads systemd. The audit
run is the check that `radon-drift-audit.service` is reading `/etc/radon/env`.

The deploy holds its activity lock, validates the external env and target SHA,
then verifies the installed root control plane against its manifest **before**
any dependency build, service stop, or transition journal mutation. It builds
in a detached target-SHA worktree, journals and restores the active topology,
and gates FastAPI `/health/lite`, Next.js HTTP, relay TCP/HTTP, and stable core
service restart counts. IB state remains advisory.

### Control-plane reconciliation

Root control-plane helpers invoke inline Python in isolated mode. Bootstrap
and sync select the app or broker artifact contract from the host role; app
hosts do not acquire broker units, and broker hosts do not require app Node,
polkit or sudoers artifacts. The root sync verb accepts an optional expected
40-character main SHA, rejects a stale or unisolated candidate before bootstrap,
and prints `installed_sha` plus `host_role` only after manifest verification.

### App image prune

`pull <sha>`, the no-argument `prune` and `prune-locked [<sha>]` delete different tags. `pull <sha>` and `prune` take the deploy lock without blocking and skip when they cannot. `prune-locked` runs inside a deploy-lock holder and takes the caller's held lock descriptor as stdin instead (a second open of the lock conflicts with that hold, which is why the old in-deploy prune skipped every time, #1012). It skips with `image prune skipped: stdin is not the held deploy lock` or `deploy lock is held by another process` otherwise. Every prune skips when rollback state is invalid or when no running app container is using a managed image. A tag a running app container still references is kept.

Every `pull` holds the pull lock (`/run/radon-app-runtime/image-pull.lock`, shared) from before the first layer fetch until the verb exits, past pair verification. Every prune takes that lock exclusively without blocking and print `image prune skipped: app image pull in progress` while another pull holds it. A no-argument prune started while prepull is pulling therefore skips instead of deleting the pair prepull is fetching. A pull waits up to 300 seconds for a running prune, then exits 75. Neither lock waits on the other, so a pull under the deploy lock cannot deadlock.

`pull <sha>` prunes before it fetches any layer, then pulls. It protects that SHA. When the transition journal exists it also protects both journal SHAs and does not read the green marker. When the journal is absent it protects green-marker line 1 and does not add green-marker line 2. `pull` from `deploy.sh` holds the deploy lock, so this prune skips. The CI prepull job runs `pull` without the deploy lock, so this prune runs unless prestage holds the lock.

`prune-locked <sha>` protects that SHA, green-marker line 1 and line 2 when line 2 is valid, or the SHA plus both journal SHAs while a journal exists. `deploy.sh`'s supervisor calls it with FD 9 as stdin after it takes the deploy lock and recovers any pending transition, before the inner deploy builds, pulls or runs model disk admission (prestage included; an ungranted call is skipped with a warning). Deploy order: `prune-locked`, then admission and build (or a loaded prestage), `pull <sha>` (its own prune skips under the deploy lock), admission, `stage-model-clients <sha>` (best-effort, exports the target's operator clients before teardown; see `docs/model-gateway.md`), teardown admission. Root's weekly `disk_cleanup.py` calls `prune-locked` with no SHA and its own held lock; that form keeps the no-argument `prune` keep-set below. Right after `prune-locked`, the supervisor runs `reclaim-locked` (no argument, same FD 9 as stdin): `disk_cleanup.py --deploy-locked` exits at once when `/` has at least `HEADROOM_THRESHOLD_BYTES` free, and otherwise reclaims every non-image category and heartbeats `disk-cleanup` (`ok` with a `headroom_short` note when headroom is still short: the target set is already on disk and admission is the gate). Ungranted or failed, it is skipped with a warning and admission decides as before.

The no-argument `prune` protects green-marker line 1 and line 2, or both journal SHAs while a journal exists. It skips when line 2 is missing. `deploy.sh` calls it after the supervisor closes the lock fd, after a green deploy and after a failed one (a failed deploy leaves the green marker alone, so its target set goes), and not when `RADON_DEPLOY_STAGE=1` (prestage runs beside prepull). A skipped or failed prune does not fail the deploy.

- **Symptom:** the app disk fills with `ghcr.io/joemccann/radon-python` and `radon-node` SHA tags, or prepull reports `exact release image set is incomplete after pull`.
- **Prerequisites:** the deploy lock is a regular file, rollback state parses, and a running app container is present. Otherwise the verb skips.
- **Blast radius:** `rmi` of SHA tags outside the keep-set above. Gateway images are outside this sweep. A skip leaves the extra tags on disk.
- **Safe diagnosis:** name the verb before deleting anything. `pull <sha>`, `prune-locked` and no-argument `prune` do not protect the same lines.
- **Stop conditions:** do not run the no-argument prune from prestage. A prune that skips with `app image pull in progress` is working as designed; do not retry it until prepull exits.
- **Verification:** the command prints removed tags or `image prune skipped`, and the running pair plus green-marker line 2 are still local. `cloud/tests/test_app_runtime.py` and `cloud/tests/test_sync_control_plane.py` pin the keep-set.
- **Rollback:** line 2 is the previous pair. If a `pull <sha>` already removed it, do not invent a local image from a deleted tag. Follow the deploy rollback in [`cloud/CLAUDE.md`](../cloud/CLAUDE.md).
- **Escalation:** a pull that exits 75 on the pull lock is a failed prepull, not a failed production deploy. The deploy job pulls the pair again under the deploy lock.

Manual run, as radon, only when no deploy lock is held: `sudo -n /usr/local/sbin/radon-app-runtime prune`. It skips on its own while a pull holds the pull lock. Never run `prune-locked` by hand during a deploy: hand it only a lock descriptor you hold.

The deploy job is capped at 60 minutes and SSH at 55 minutes. The inner deploy
gets 900 seconds plus a 30-second kill window. Root mutation actions get 180
seconds, verify/commit actions get 30 seconds, and lifecycle-lock contention may
consume 190 seconds once per recovery. The tested double-recovery bound is
2,150 seconds, leaving at least ten minutes inside SSH for file restoration and
gate overhead.

Git HEAD equality alone is not success. Confirm the durable release with
`gh run list --workflow=ci.yml --limit 1`. The app version tag is `v` plus
the shared build identity from `scripts/release_version.py --ci-version
--expected-sha "$GITHUB_SHA"`. Both image selection and `release-tag` validate
canonical semver and the exact checkout SHA; selector failure stops the step
before output or tagging. The tag job runs after deployment succeeds, including
when earlier test jobs were skipped, and never moves an existing tag.

The 0.7.0 history baseline is pinned to `6f31eec6`, that commit's SHA on current
main. When the baseline is missing or disconnected after a history rewrite,
`--ci-version` fails, which stops the image build and the tag. Repin `BASE_SHA`
to the rewritten commit. Only local builds fall back to the web `package.json`.
The exact SHA remains the deployment identity. For the exact privileged bootstrap,
recovery, and rollback sequence, follow [the control-plane doc](cloud-control-plane.md#privileged-bootstrap)
and [`docs/monorepo-cloud-migration.md`](monorepo-cloud-migration.md) rather
than duplicating commands in this runbook.

## Private Dropbox research runtime

**Retired 2026-10-26.** `radon-research.service` (the shared-folder watcher)
is replaced by `radon-marketdesk.timer`
([MarketDesk research](marketdesk-research.md)). `radon-deploy-root
restart-managed` and `recover` now run `retire_research_watcher`: an enabled
watcher is `disable --now`ed, a hand-started one is stopped, and either
outcome is non-fatal. Once the watcher is inactive the same step deletes the
installed unit file and drop-in and runs `daemon-reload`, so the drift audit
never reports an untracked unit. The unit, its code and the Dropbox reader keys
were deleted from the repository on 2026-11-11; the 150s research stop wait and
the read-only API research bind stay. The unit cannot be re-enabled. Current app
containers do not receive those grant directories. Only `radon-model-gateway` does.
Do not `systemctl start` or enable `radon-research.service`. Live research
ingest is [MarketDesk research](marketdesk-research.md). Remaining shared
contracts for publish, assets, Clairic and the archives: [Dropbox research](dropbox-research.md).

### MarketDesk research ingest

`radon-marketdesk.timer` fires every 5 minutes (`*:04/5:41`, `AccuracySec=1s`,
`Persistent=false`). Its Type=oneshot `runtime-container.conf` drop-in runs
`scripts/research/marketdesk_job.py` in the Python image through
`radon-app-runtime` with the read/write private research bind and nothing else
of the host state (no data, media or lease binds), plus the newsfeed's
isolation (the job reads the marketdesk.ai JSON API over HTTPS, no
browser): bridge network, `/etc/radon/seccomp/chromium.json` (start refused
without it), `--shm-size 512m`, an env allowlist (Turso, `THEMARKETEAR_*`,
`MARKETDESK_*`, `DROPBOX_WRITE_*`, `RADON_GEMINI_DECISIONS`,
`RADON_GEMINI_DECISIONS_DAILY_USD`) and the read-only inference socket.
Provider grants and model-ladder API keys stay on the gateway.
`GEMINI_API_KEY` is Decision 2 classification only on
`radon-model-gateway.service` (`/etc/radon/env`); MarketDesk never receives
it. Unset keeps identify plus equity_admission. Spec: [MarketDesk research](marketdesk-research.md).
`TimeoutStartSec=270`, `StartLimitBurst=10` per 1800s. Heartbeats
`marketdesk-research` (`service_cycle`) and `marketdesk-dropbox` (`ok`, `paused`
when write credentials are absent, `error`), both 15 minutes. Runbook:
[MarketDesk research](marketdesk-research.md#runbook).

```bash
systemctl start radon-marketdesk.service        # run one cycle now
journalctl -u radon-marketdesk.service -n 50
```

The article job never waits for PDF retrieval. It persists discovery and retries
pending items outside the current latest listing, uses source bullets and chart
images as evidence, and publishes prose with grounded `$` tickers after the
final Humanizer review. The source link says **Source article** until a private
PDF is attached; raw provider bullet lists are never appended to the article.

`radon-marketdesk-pdf.timer` runs separately at `*:02/5:17`. Its root-owned
runtime drop-in admits only Turso, MarketDesk authentication and the private
research bind to an immutable application-UID container. It has no model,
broker or Dropbox credentials. Normal deploy installs and enables the timer.
The durable Turso queue and global throttle survive restarts; one attempt per
cycle, minimum 300 seconds, and a one-hour provider refusal backoff. A blocked
archive reports its own `marketdesk-pdf` heartbeat without holding article
publication. See [archive limits and recovery](marketdesk-pdf-archive.md).

### Research evidence archive

`radon-research-archive.timer` fires every Sunday at 04:20 UTC, after the 03:20 disk-cleanup pass (`RandomizedDelaySec=900`, `Persistent=true`). It was monthly until 2026-10-21, when a month of evidence (about 0.5G a day) filled the 75G app host disk mid-deploy. Its `runtime-container.conf` drop-in runs `scripts/research/archive.py` through `radon-app-runtime` with the same read/write private research bind as the worker and nothing else (no data, media, lease or subscription binds), so it needs no new host grant. It uploads `evidence/<key>/` directories to the `RADON_ARCHIVE_S3_*` bucket under `research/evidence/<YYYY-MM>/<key>/`. `RADON_RESEARCH_ARCHIVE_PREFIX` overrides `research/`. The job does not use `RADON_ARCHIVE_S3_PREFIX`. Each object is stored with `Content-MD5` and the SHA-256 in object metadata, then HEAD-verifies size and SHA-256. A directory is pruned only when every file verified, its `state.sqlite` work row is still settled (or absent), and each file is unchanged since verification. Candidates are at least 7 days old (a rolling cutoff, not the month start); pending or processing work is skipped. `assets/` (served to subscribers) and `downloads/` (cached PDFs that queued reviews hash-check) are never touched here; the daily [research asset archive](#research-asset-archive) owns them. Per-run ceilings: 20 GiB, 20,000 directories. The run also stops opening new directories after 3 hours, inside the 4-hour unit timeout, so the process can exit and heartbeat before systemd kills it. Heartbeat `research-archive` (9-day window). An ok heartbeat does not mean the backlog is empty: the JSON summary can count remaining directories in `skipped.deadline` or `skipped.budget`, and those directories stay on disk for the next run. Missing B2 credentials fail closed with no deletes.

Operator commands (app host, as root):

```bash
systemctl start radon-research-archive.service        # run now
journalctl -u radon-research-archive.service -n 50    # JSON summary line
```

A dry run (no B2 calls, no deletes) needs the private bind, so run it inside the research container: `python scripts/research/archive.py --dry-run`. Restore an archived document by copying its `research/evidence/<YYYY-MM>/<key>/` prefix back into `evidence/<key>/` through the container bind; the offline harness reads restored evidence unchanged.

- **Symptom:** the `research-archive` row is error, or an ok row still has `skipped.deadline` or `skipped.budget` above zero while evidence directories remain.
- **Prerequisites:** the private research bind and complete `RADON_ARCHIVE_S3_*` credentials. The portfolio prefix is not one of them.
- **Blast radius:** only verified `evidence/<key>/` directories are removed locally. `assets/` and `downloads/` stay. Unverified directories stay.
- **Safe diagnosis:** read the JSON summary in the unit journal. Do not treat an ok heartbeat as a finished copy.
- **Stop conditions:** missing credentials exit 2 and delete nothing. A directory that fails verification stays on disk and the heartbeat is error.
- **Verification:** `pruned_dirs` counts only directories removed after HEAD verification. `skipped.deadline` and `skipped.budget` are still local.
- **Rollback:** copy the `research/evidence/<YYYY-MM>/<key>/` objects back into `evidence/<key>/` through the container bind.
- **Escalation:** a stale 9-day heartbeat or a repeating error is a backup gap. Do not delete evidence by hand to clear it.

### Spool evaluation

`radon-spool-eval.timer` is installed and enabled. The schedule is daily at 06:20 UTC. `radon-nextjs` bind-mounts `/var/lib/radon/spool-eval` read-only. The container runs as the radon uid, so a `radon:radon` directory at `0700` or `0750` is readable. Install, resource limits, and disable steps are in `docs/spool-eval.md`.

### Research asset archive

`radon-research-asset-archive.timer` fires daily at 03:40 UTC (`RandomizedDelaySec=600`, `Persistent=true`). Daily, not weekly: on 2026-10-31 `assets/` held 17,590 files (6.5G) and grew about 0.14G a day on a 75G app host disk at 92%. After the first backfill a run is one HEAD per local asset plus the day's new uploads. Its `runtime-container.conf` drop-in is byte-identical to the evidence archive's: `scripts/research/asset_archive.py` runs through `radon-app-runtime` with only the read/write private research bind, so it needs no new host grant.

- **Assets.** Every `assets/<sha256>.<ext>` is uploaded to `research/assets/<name>` with `Content-MD5` and its SHA-256 in object metadata, then HEAD-confirmed: size equal, SHA-256 equal to the name. A confirmed object is not re-read or re-uploaded. A local copy is unlinked only when it confirmed in that run, its last use (newer of mtime and atime, read before the job opens it) is more than `HOT_WINDOW_DAYS` (30) old, and its size and mtime are unchanged. The job reads with `O_NOATIME`, so it never keeps a file warm. Reads through the API's read-only bind do not update atime either; only research-container reads do.
- **Read-through.** `research.assets.read_asset` is the only asset reader (FastAPI `/newsfeed/research/files/{asset}` and `/newsfeed/research/evidence/{asset}`, publication validation, MarketDesk jobs, `store_asset`). On a local miss it GETs `research/assets/<name>` with a 5-second connect timeout and a 20-second whole-transfer deadline (inside the web proxy's 30 seconds), checks size, format and SHA-256, and re-caches the file when the bind is writable. The API bind is read-only, so the API serves from memory. Missing credentials, a missing object or a digest mismatch is a 404. The MarketDesk units do not receive B2 credentials, so the pruner never removes what they still need (next bullet).
- **Pending references.** Before pruning, the job loads the SHA-256 of every file unfinished work points at and keeps it at any age (`skipped.referenced`): from Turso, `marketdesk_articles` rows not yet terminal or still in the Dropbox upload outbox (the `pending_uploads` predicate), and `marketdesk_pdf_queue` rows not downloaded or not yet attached to their post; locally, MarketDesk PDF receipts and `pending` research outbox payloads. If any lookup fails (Turso down, unreadable `state.sqlite`), the run still uploads and confirms, deletes nothing, and heartbeats error.
- **Downloads.** `downloads/*.pdf` are Dropbox-reader caches. A file that `pending` or `processing` work still needs (the `sha256(path_lower + "\0" + rev)` download name, or that work's `ingestion.pdf` path) is never touched; neither is one younger than an hour. A file byte-identical to an asset confirmed in that run, or already confirmed in B2, is unlinked. A unique file past the hot window is uploaded to `research/downloads/<name>`, confirmed, then unlinked. The in-flight set is re-read just before deleting. Without `state.sqlite`, downloads are left alone (`skipped.no_state`).
- **First run.** Measured read-only on 2026-10-31: 1.89G of assets past the window (3,260 files by mtime and atime), 4.19G of downloads identical to an asset (4,726 files), and 0.62G of unique downloads older than 30 days (689 files). No work row was pending or processing. Expected reclaim is about 6.7G after uploading about 7.2G, less whatever unfinished MarketDesk work references (not measured).

Per-run ceilings: 20 GiB of uploads and a 2-hour deadline inside the 3-hour unit timeout. Heartbeat `research-asset-archive` (48-hour window) is ok or error and carries `uploaded_bytes`, `pruned_bytes`, the file counts and `skipped`. An ok heartbeat can still leave work in `skipped.deadline` or `skipped.budget`. `RADON_RESEARCH_ARCHIVE_PREFIX` overrides `research/` for both jobs. Missing B2 credentials fail closed with no deletes.

Operator commands (app host, as root):

```bash
systemctl start radon-research-asset-archive.service        # run now
journalctl -u radon-research-asset-archive.service -n 50    # JSON summary line
```

A dry run (no B2 calls, no deletes) runs inside the research container: `python scripts/research/asset_archive.py --dry-run`. `--no-prune` uploads and confirms without deleting.

- **Symptom:** the `research-asset-archive` row is error or stale, the research volume grows again, or old research documents 404.
- **Prerequisites:** the private research bind and complete `RADON_ARCHIVE_S3_*` credentials, also present in the API container for read-through.
- **Blast radius:** only B2-confirmed assets past the window, downloads identical to a confirmed asset, and archived unique downloads are removed locally. Pending or processing work keeps its download.
- **Safe diagnosis:** read the JSON summary; `errors` lists the first 20 files. A 404 on an old document with credentials present means the object is missing from `research/assets/`.
- **Stop conditions:** missing credentials exit 2 and delete nothing. A failed pending-reference lookup deletes nothing that run. A file that fails upload or confirmation stays on disk and the heartbeat is error.
- **Verification:** `pruned_assets` and `pruned_downloads` count only files removed after confirmation in B2.
- **Rollback:** disable the timer. To restore locally, copy `research/assets/<name>` objects back into `assets/` through the container bind; reads re-cache on demand anyway.
- **Escalation:** a stale 48-hour heartbeat or a repeating error is a backup gap. Do not delete assets by hand.

## Host swap

- **Owner:** `cloud/scripts/setup-vps.sh:ensure_swapfile`. `/swapfile`, 2G, one `/swapfile none swap sw 0 0` line in `/etc/fstab`.
- **Sizing:** the app host has 7.6G RAM and ran ~150M of swap on the retired 4G beta swapfile (removed 2026-10-11). 2G is headroom.
- **Existing host:** as root, `bash -c 'RADON_SETUP_SOURCE_ONLY=1 source cloud/scripts/setup-vps.sh && ensure_swapfile'`. Idempotent; refuses a symlinked path. Verify with `swapon --show`.
- **Resize:** add the new file and `swapon` it before `swapoff` of the old one, so the host is never without swap.

## Production Build Constraint

Next.js 16 prerender crashes on `/_global-error` and `/_not-found` because the root ClerkProvider context isn't materialised in isolated workers. `web/package.json` build pins `next build --experimental-build-mode=compile`. The error and not-found shells (`app/error.tsx`, `app/[ticker]/not-found.tsx`, `app/global-error.tsx`) use plain `<a>` and pure JSX (no `next/link`, `useEffect`, or `globals.css`) for the same reason.

### User-facing request errors

Page and setup failures use the shared safe error presentation boundary (`web/lib/userError.ts`). UI messages explain the failure and recovery without exposing JSON envelopes, HTML, backend paths or stack traces. Scanner retries preserve prior results and requested tickers; unconfirmed order requests instruct the operator to check order status first. HTTP statuses and server diagnostic bodies remain unchanged. The route-family review is recorded in [the page error audit](audits/page-error-audit-20260917.md).

### SPX breadth OAuth deployment

The SPX breadth timer reads the configured TradingView OAuth store on the host.
Follow the explicit local consent procedure in [TradingView MCP](tradingview-mcp-client.md), using the production account and the configured owned 0600 file inside an owned private directory.
Unattended collection refreshes existing credentials and never opens consent.
The timer inventory adds no credentials to `/etc/radon/env`; configure only the token-file path there, keeping rotating credentials in the private store.
Do not commit the store or copy a developer account token during deployment.
Missing or rejected credentials produce an error heartbeat while preserving previously stored observations.

## NVIDIA model settings in the restricted newsfeed runtime

The runtime renderer passes `NVIDIA_TEXT_MODEL`, `NVIDIA_VISION_MODEL`, and `NVIDIA_MODEL` into `radon-model-gateway`; arbitrary other `NVIDIA_*` keys stay excluded, and those three names do not reach `radon-newsfeed.service`. After an approved model-setting change, regenerate the runtime environment through the normal deployment procedure and restart `radon-model-gateway.service`. Existing processes do not reload host environment edits automatically. An explicit `NVIDIA_TEXT_MODEL`, `NVIDIA_VISION_MODEL`, or `NVIDIA_MODEL` overrides the catalog policy in [model-gateway.md](model-gateway.md#latest-model). Removing the variable returns to that policy. NVIDIA stays paused until its name is removed from `engine.PAUSED_BY_DEFAULT`. The [Super VL pilot](nemotron-super-vl-pilot.md) gates whether an operator sets `NVIDIA_VISION_MODEL` to that id.


## Subscription keeper environment publication

`setup-vps.sh` installs the root-owned subscription environment publisher and seeds
`/etc/radon/subscription-tokens/env` before activating units. Each deploy
refreshes that allowlist through `radon-deploy-root publish-subscription-env` after
canonical environment validation and before builds or service changes. Publication
failure aborts the deploy. The derived directory is root-private; see
[subscription token operations](subscription-tokens.md) for its supported inputs
and rollback. The timer and the gateway container do not load this derived file.
The gateway's filtered copy of `/etc/radon/env` supplies the keeper token.

### Deploy lock transition

The protected deploy lock is `/var/lib/radon-lock/deploy.lock`, provisioned
root:radon `0640` under a root:radon `0750` directory by trusted control-plane
bootstrap or initial setup. The fixed tmpfiles contract preserves those
permissions across boot. Consumers open the existing inode without replacing
it. A missing primary refuses normal deployment and operator mutation.

During transition, updated deploy, operator, Gateway, admin-control, cleanup
and image-prune consumers acquire the protected lock first and then the existing
`/home/radon/.radon-deploy.lock`. The compatibility inode is retained unchanged
for older installed consumers. Do not delete either lock to clear contention.
The supervisor alone holds both descriptors; bounded children cannot retain
them after it exits.

The first upgraded CI runner may perform its recovery-only pass under the
existing compatibility lock before trusted bootstrap provisions the primary.
This exception cannot run a normal deployment. Subsequent recovery uses both
locks. The observer checks both generations and permits an absent primary only
so the first trusted provisioning step remains reachable. Rollback retains both
inodes, allowing older consumers to serialize against updated consumers without
changing ownership or splitting the lock domain. No Gateway restart is part of
lock provisioning.

An explicit `RADON_DEPLOY_LOCK_FILE=/var/lib/radon-lock/deploy.lock` keeps the
same two-lock transition as the default configuration. A noncanonical isolated
lock override uses only that path unless `RADON_DEPLOY_LEGACY_LOCK_FILE` is
supplied as well.


### Unusual Whales Advanced collection and admission

All REST collection uses `scripts/clients/uw_client.py` and the shared SQLite
admission ledger described in [UW REST governance](uw-rest-governance.md).
The credential store owns `UW_TOKEN` and the optional `RADON_UW_*` account
settings. Credential validation reserves one request before the provider probe;
changing a credential does not reset the account allowance. Leave limit
verification disabled until account-specific limits have been confirmed.

`radon-uw-stream.service` and `radon-uw-research.timer` are optional collectors.
Collection remains disabled without explicit stream admission and credentials.
The timer invokes the bounded research service; failed refreshes retain prior
research data and report collection health. The root-owned control-plane bundle
installs their units and runtime drop-ins. Environment staging filters UW
collector settings; treat any secret-store mount as access to the credentials
it contains, and review grants before activation.

The internal REST proxy invokes `scripts/uw_admitted_request.py` in a child
process with a hard deadline and a four MiB response ceiling. It shares admission
with scheduled collectors; it does not expose arbitrary provider URLs.

### Public share preview request limits

The six explicit `PUBLIC_SHARE_API_ROUTES` remain public for X, Slack and
iMessage link previews. Their GET and HEAD requests share a 60-request,
60-second budget per client IP in Next middleware. This runs before preview
rendering or the API bridge; changing card type or spoofing the left side of
`X-Forwarded-For` does not obtain a new bucket. Excess requests receive 429,
`Retry-After` and no-store headers. Generator writes remain authenticated.

This uses the existing bounded in-memory limiter (4,000 keys) and the rightmost
peer appended by the single trusted Caddy proxy. It is a per-instance bound,
not a distributed or network-layer DDoS limit; restart resets the window.
Revisit shared edge storage before adding independently scaled Next instances.
No Caddy plugin, Redis credential or new paid service is required.
