# Subscription tokens (`radon-subscription-tokens`)

Four agent CLIs authenticate against the operator's subscriptions rather than
metered API keys: Claude Code (anthropic), OpenAI Codex, xAI Grok and Google
Antigravity (`agy`, provider row `antigravity`). Each keeps an OAuth credential file in the `radon` home
directory on the app VPS. Missing or unusable subscription credentials can make
a ladder rung unavailable. Billing and fallback policy belong to the
[model authentication owner](oauth-subscription-auth.md#radon-http-model-ladder-server).

`scripts/subscription_tokens` still evaluates each provider, but the timer does
not run it. `radon-subscription-tokens.service` runs
`python -m scripts.model_gateway.refresh_cli`. That client posts `refresh`
mode `once` to the management socket and polls until the gateway job finishes.
The gateway then refreshes what it can refresh, restores what it can restore
from the vault, proves raw-bearer logins once a day and AGY through its
authenticated native CLI on every run, and when a grant is truly dead starts
the CLI's own login and pages the operator the link. The timer has no provider
grants. Its `InaccessiblePaths` hide `/etc/radon/env`,
`/etc/radon/subscription-tokens/env`, the vault socket and the host grant
directories. It does not open the vault.

Timer, unit files and heartbeat row: see [cloud-services.md](cloud-services.md).
Protocol background for the OAuth flows: see
[oauth-subscription-auth.md](oauth-subscription-auth.md).

---

## Per-provider contract

Every row was verified against the real binary on the VPS, run against a
throwaway home so no live credential was touched.

| Provider row | Credential file | Expiry read from | Refresh path | Keepalive probe | Re-auth |
|---|---|---|---|---|---|
| anthropic | `~/.claude/.credentials.json` (`CLAUDE_CONFIG_DIR`) | `claudeAiOauth.expiresAt` | `claude -p`, then token endpoint with the public client id | `claude -p ... --max-turns 1` | paste-code: `claude auth login --claudeai` over SSH |
| codex | `~/.codex/auth.json` (`CODEX_HOME`) | `exp` claim of the access-token JWT (ten days) | `codex exec`, then token endpoint with the public client id | `codex exec --skip-git-repo-check ...` | **push**: device code |
| grok | `~/.grok/auth.json` | `expires_at` (earliest entry) | `grok -p`, then OIDC-discovered token endpoint | `grok -p ...` | **push**: device code |
| antigravity (`agy`) | `~/.gemini/antigravity-cli/antigravity-oauth-token` | `token.expiry` | `agy models` only; native CLI owns authentication and renewal | `agy models` (authenticated, not a model call) | paste-code: `agy -p ok` over SSH, 60s window |

Production probes use the gateway image's pinned CLIs. The timer `PATH` is
`/usr/local/bin:/usr/bin:/bin` and does not run `~/.local/bin`.

### Antigravity native authentication ownership (2026-10-17)

All production Google subscription consumers invoke `agy`; they do not read its
bearer token into a Radon HTTP request. Native AGY owns authentication and renews
on use. Google's [CLI 1.1.23 release notes](https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md)
document a five-minute proactive renewal window. The installed 1.4.0 CLI also
completed a normal native refresh on 2026-10-17 without operator reauthentication.

Every `--once` requires an installed `agy` and a successful authenticated
`agy models` probe, then rereads and seals the actual canonical credential.
`live` requires a refreshable credential with expiry more than five minutes
ahead **after** the probe. Only a real expiry advance is `refreshed`; an
unchanged valid login between five and forty minutes remains `live`.
At exactly five minutes or less, failure to clear the native renewal window is
`error`, including when the probe exits successfully. Missing CLI, timeout,
inconclusive probe, malformed file and seal failure also remain `error`.
Only native authentication rejection or a missing refresh grant justifies
`needs_reauth`.

`--check` never invokes the CLI or writes state. It reuses only a healthy,
less-than-24-hour native proof whose expiry and sealed credential still match
the current file, with more than five minutes remaining. Without that evidence
it reports `expiring`; explicit `--seal`/`--restore` do not create such proof.

The former direct Google refresh fallback failed with `400 invalid_request`
requiring client configuration that Radon does not own. It is not used.
No vendor secret, fabricated expiry, secondary refresh scheduler or new timer
is needed. The forty-minute lead remains unchanged for raw-bearer providers.

---

## What the daemon does

1. Resolves each provider's credential file, honouring the provider's own env
   override before the default path.
2. Seals the current known-good bytes into the encrypted secret store
   (`scripts/secret_store.py`) whenever they differ from the vault copy, and
   always before it overwrites a file that parses.
   The value is the exact bytes of the credential file, so a re-seal round
   trips byte for byte and a field Radon does not model is never lost.
3. Refreshes an expiring raw-bearer access token (Anthropic, Codex and Grok).
   Expiring means remaining life is at
   most 40 minutes (`EXPIRY_SKEW_SECONDS = 2400`). That lead is longer than
   the 30-minute timer plus its 60-second delay, so a one-hour token is
   refreshed on the run before it can expire between fires. The 30-minute
   cadence alone does not provide that lead. The provider's own CLI goes first,
   because the CLI is the authority on its own file format: one real model call
   makes it refresh its own file. Otherwise the refresh goes to the provider's
   token endpoint with `grant_type=refresh_token` and the provider's public
   OAuth `client_id`. AGY follows its separate native contract above and never
   enters this token-endpoint path.
4. Writes the result atomically (temp file in the same directory, `fsync`,
   `os.replace`, mode 0600) and re-seals it. It never adds a key the vendor did
   not write into the vendor's own file.
5. **Keepalive.** Once per `KEEPALIVE_INTERVAL` (24h) a credential that looks
   live is proven with one real call through its own CLI (a one-word model
   reply). AGY instead requires its authenticated `agy models` on every run.
   An expiry field in the future says nothing about a revoked grant or a lapsed
   subscription, and an unexercised refresh token is what goes stale: Codex's
   own guidance is a weekly exercise, Google retires a refresh token after six
   idle months, grok defaults to a 30-day credential. Daily is inside all three.
6. Writes one `service_health` heartbeat under the row `subscription-tokens`
   carrying the worst provider state, plus a per-provider JSON sidecar at
   `/var/lib/radon/subscription-tokens/state.json` (state, expiry,
   `last_refresh_at`, `last_probe_at`, error streak, page cooldowns).

### The CLI environment is an allowlist

`/etc/radon/env` may still carry prepaid `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or
`XAI_API_KEY` (Radon never reads them since 2026-10-26; remove them). Each one
**outranks** the subscription login inside its CLI, so a
probe that inherited them would bill the metered key and prove nothing about the
login. It also carries every other Radon secret. A provider CLI therefore runs
with `HOME`, a `PATH`, locale, proxy and XDG variables plus that provider's own
config-dir override, and nothing else. It runs in an empty temporary directory,
in its own process group, with stdin closed, and is killed as a group on timeout.

### Service environment lifecycle

The timer does not read `/etc/radon/subscription-tokens/env`. Deploy still
publishes that root-owned `0600` file in a root-owned `0700` directory. The
gateway container takes `TURSO_SUBSCRIPTION_KEEPER_AUTH_TOKEN` from
`/etc/radon/env` and presents it as `TURSO_AUTH_TOKEN` in its filtered
environment. The trusted publisher selects
`TURSO_DB_URL`, `PUSHOVER_USER`, `PUSHOVER_TOKEN` and the optional
`CLAUDE_CONFIG_DIR` / `CODEX_HOME` directory overrides. The derived file's
`TURSO_AUTH_TOKEN` is `TURSO_SUBSCRIPTION_KEEPER_AUTH_TOKEN` from
`/etc/radon/env`: a table-scoped Turso token for `service_health`
(`data_read`, `data_add`, `data_update`) and `service_health_events`
(`data_add`). The operator `TURSO_AUTH_TOKEN` is never copied into that file. No current unit loads it. The gateway refresh reads the remapped keeper token from its
filtered container environment, rebuilt from `/etc/radon/env` when
`radon-model-gateway.service` starts. Other containers keep the operator
`TURSO_AUTH_TOKEN` and drop `TURSO_SUBSCRIPTION_KEEPER_AUTH_TOKEN`. Editing
the derived file does not change a running refresh.

Write `TURSO_SUBSCRIPTION_KEEPER_AUTH_TOKEN` in `/etc/radon/env` before the
next deploy. The next deploy stops if that variable is missing or its
value equals `TURSO_AUTH_TOKEN`. Mint the scoped token with:

```bash
turso db tokens create <DB> -p service_health:data_read,data_add,data_update -p service_health_events:data_add
```

The normal deploy job recovers pending transitions, synchronizes the pinned
control plane, then invokes deploy to derive the file. Ordinary deploys
republish after canonical environment validation, including already-green
releases, and before any scheduled unit activation. Prestage runs before that
sync and does not invoke the subscription publisher or require its new grant.
Initial setup publishes before installing units.
Rotations therefore replace the entire selected set. Missing required inputs,
or a keeper token equal to the operator token, leave the previous complete
file intact and stop that publication/deploy.
The publisher follows no directory or file links and publishes by descriptor
into its private directory. It never logs or prints token values.

For an explicit refresh after editing `/etc/radon/env`, publish with
`sudo -n /usr/local/sbin/radon-deploy-root publish-subscription-env`, then
restart `radon-model-gateway.service`. Publication alone does not reload the
gateway. Do not point the timer unit at either environment file. Retain the
derived file and trusted publisher when rolling application code back; no native
login, vault credential, or CLI credential file is copied or replaced. The
publisher narrows the derived file's inputs. It does not change host UID isolation.

Contract: `cloud/tests/test_subscription_service_env.py`.

Registry names in the vault:

    SUBSCRIPTION_TOKEN_ANTHROPIC
    SUBSCRIPTION_TOKEN_CODEX
    SUBSCRIPTION_TOKEN_GROK
    SUBSCRIPTION_TOKEN_ANTIGRAVITY

The store validates registry names against `^[A-Z][A-Z0-9_]{0,63}$`, so these
are upper case.

---

### Installation and cadence

Setup still derives the root-private `/etc/radon/subscription-tokens/env`
before installing units, and each ordinary deploy refreshes it through
`publish-subscription-env` after environment preflight and the job's pinned
control-plane sync. Prestage precedes that sync and skips this publisher.
The timer does not load that file. The gateway container reads the keeper
token from its filtered copy of `/etc/radon/env`. Lifecycle and rollback:
[service environment lifecycle](#service-environment-lifecycle).

`radon-subscription-tokens.timer` runs every 30 minutes UTC (`Persistent=true`).
Its oneshot only requests and polls a gateway-owned refresh job. Native probes,
rotation and sealing run inside the gateway image. A dead codex or grok grant
still pages a one-tap login link.

## States

Evaluated per provider, every run.

| State | Meaning | Pages |
|---|---|---|
| `live` | Raw-bearer credential: expiry more than 40 minutes ahead, with daily keepalive. AGY: successful native proof, refreshable canonical credential sealed, expiry more than five minutes after the probe. | no |
| `refreshed` | Was expiring or expired, the refresh succeeded, the file was rewritten. | no |
| `restored` | File missing or corrupt, the vault had a copy, it was written back and re-evaluated. | no |
| `unbootstrapped` | No file and no vault copy. Nobody has ever logged this provider in on this host. Not an error. | no |
| `needs_reauth` | The grant is dead: the token endpoint answered `invalid_grant` / 401 / a `token_expired` family code, the keepalive probe got the CLI's own "not logged in" answer, or there is no refresh token at all. | yes, with a login link when the provider has a push login |
| `store_unavailable` | The vault could not be opened. Never reported as an empty store. | yes |
| `error` | Anything else: network, exhausted 5xx retries, an unparsable response, **or a 4xx that is not a dead grant** (a malformed request is a bug here, not the operator's problem). | on the 3rd consecutive run |
| `expiring` | `--check` only. The token is missing, past its provider margin, or lacks fresh matching native proof; `--check` changes nothing. `--once` never reports it. | no |

For raw-bearer providers, a keepalive probe that fails for a reason other than the login (a usage cap, a
vendor outage, a timeout) is **inconclusive**: the provider stays `live`,
`last_error` says `keepalive probe inconclusive`, `last_probe_at` is not
stamped, and the next run asks again. Whatever the probe reported, the file is
re-read and re-sealed afterwards, because a CLI can rotate its refresh token and
then fail the model call. A login that every probe has left unproven for
`KEEPALIVE_UNPROVEN_LIMIT` (72h, tracked as `unproven_since` in the sidecar)
becomes `error`: a vendor rewording its auth message must not read as `live`
forever. The probe only runs where the provider's CLI is installed.

Two things that look like a dead login and are not, both `error`: OIDC discovery
not answering (an issuer outage), and a token endpoint rejecting the **client**
(`invalid_client` / `unauthorized_client`, fixed in the provider table, never by
logging in again). A dead grant is never presented a second time.

The page formatter adds sign-in links, device codes and native login commands
only for `needs_reauth`. For `error` and `store_unavailable`, it discards any
stale login prompt and preserves the provider state and diagnostic. A diagnostic
may itself contain a failure-specific recovery command, such as the fallback
from an explicitly requested unsupported push login. Paging thresholds and
cooldowns still apply.

The aggregate `service_health` state is the worst provider state of the run. The gateway pass stamps `last_attempt_finished_at` on every write, and an `error` detail names each provider that needs attention (`anthropic=needs_reauth`).

Exit codes: `0` when every provider is `live`, `refreshed`, `restored` or
`unbootstrapped`; `1` when at least one is `needs_reauth`, `error` or
(under `--check`) `expiring`; `78` on
`store_unavailable`.

---

## Operator re-auth runbook

**Symptom:** a provider reports `needs_reauth` or lacks a usable credential.
**Prerequisites:** subscription-account access; SSH for paste-code flows. Sealing and restoring require the unit's vault credential.
**Blast radius:** login replaces that provider's credential file; the daemon can refresh and seal other configured providers in the same run.
**Diagnosis:** use `--check` to inspect states without refreshing, probing, logging in or paging.
**Stop:** resolve `store_unavailable` before vault operations. A usage cap or inconclusive probe is not proof that login is dead.
**Verification:** check unit status and the provider's sidecar state and successful keepalive evidence after login and sealing.
**Rollback:** follow the restore procedure below; do not force an older vault copy over a newly authenticated file.
**Escalation:** vault failures go to the [credential-store recovery owner](operations.md#encrypted-credential-store-profile-credentials-tab); client or token-endpoint errors need maintainer diagnosis.

### codex, grok: tap the link

When one of these reports `needs_reauth`, the daemon starts the CLI's own device
login on the VPS (`codex login --device-auth`, `grok login --device-auth`),
reads the sign-in link and one-time code out of its output, and sends them as
the Pushover page. Tap the link on any device, sign in, enter the code. The CLI
on the VPS writes its own credential file, the daemon re-evaluates the provider,
probes it, and seals it. No SSH, no file copy.

- The link is accepted only when the raw string is exactly
  `https://auth.openai.com` or `https://accounts.x.ai`, or starts with that
  origin plus `/`. A parsed hostname is not enough: a backslash, userinfo, or
  a second scheme is dropped, and `urlsplit` must agree with the raw prefix.
  CLI output is not a trusted source of links for the operator's phone.
- One login per timer run, held for at most 10 minutes. The link is sent once
  per 12h page cooldown. Codex and grok codes last about 15 minutes. A second
  dead provider is not paged that run; it gets the login slot on the next one.
- Codex device login must be switched on once in ChatGPT Security Settings
  (or by the workspace admin). `codex` is installed on the VPS
  (2026-09-18, `npm i -g @openai/codex`); `grok` is at `~/.local/bin/grok`.
- A one-time device code is not token material: it is useless without the
  operator's own signed-in approval, and it only ever authorises this VPS.

Retry on demand, ignoring the cooldown. This needs no vault, so a bare shell is
fine; the next timer run seals the new file:

```bash
ssh radon@radon-app 'cd /home/radon/radon && .venv/bin/python -m scripts.subscription_tokens --reauth codex'
```

Every link page also carries the interactive fallback:

```bash
ssh -t radon@radon-app 'codex login --device-auth'
ssh -t radon@radon-app '~/.local/bin/grok login --device-auth'
```

### anthropic (Claude Code): paste-code over SSH

```bash
ssh -t radon@radon-app 'claude auth login --claudeai'
```

Follow the printed URL in a browser, approve, and paste the code back. This
writes `~/.claude/.credentials.json` (verified 2026-09-18 on claude 2.1.140;
`claude setup-token` prints a one-year token for `CLAUDE_CODE_OAUTH_TOKEN` and
does NOT write the file). Claude's login wants the code typed back into the
CLI, which no push can do. With the refresh grant fixed and the daily keepalive
it should be rare.

### antigravity (`agy`): paste-code over SSH

The `antigravity` provider row reads the Antigravity CLI (`agy`) token from
`~/.gemini/antigravity-cli` (Google's fixed path). `agy` is
installed on the VPS at `~/.local/bin/agy` via
`curl -fsSL https://antigravity.google/cli/install.sh | bash`.
It has no login subcommand: any first run prints a Google OAuth URL and waits
60 seconds for the pasted code, so open the URL before running it.

```bash
ssh -t radon@radon-app '~/.local/bin/agy -p ok'
```

Like claude, that pasted code is why there is no push login for it. The daemon
refreshes and proves the grant through `agy models` (a sub-second authenticated
call, not a model call). A missing `agy` is `error` (`native CLI unavailable`).
There is no Google token-endpoint fallback.

Until a provider has ever been logged in on this host it reports
`unbootstrapped`, which is the honest answer and does not page.

---

## Sealing a freshly created credential

After any login, put the bytes in the vault so the next wipe or partial write is
recoverable without a human. A push login seals by itself. Otherwise start the
unit: a run seals every credential file that parses, including one that is still
live, so no separate step is needed.

```bash
ssh radon@radon-app 'sudo systemctl start radon-subscription-tokens.service'
ssh radon@radon-app 'systemctl status radon-subscription-tokens.service'
```

Run sealing and restoration by starting the timer unit, which only submits the
gateway job. The timer never holds the decrypted key. The timer journal shows
`subscription refresh: completed` and does not open the vault.
`radon-model-gateway` wants `radon-subscription-vault.service`. The broker
runs inside `radon-app-runtime`, opens the configured database with the key
staged for its container, and serves only the four CLI credential slots. Provider probe output
is on `radon-model-gateway.service`. A bare SSH shell does not inherit that
context and can open a different store or fail key validation. Do not run
`--seal` or `--restore` from that shell.

If a credential file is missing, start the same unit above: its normal run
restores the vault copy when available and re-evaluates it. Check the unit and
provider sidecar outcome; `unbootstrapped` means there was no vault copy, so
use the re-auth procedure. Stop on `store_unavailable` and follow the
[credential-store recovery owner](operations.md#encrypted-credential-store-profile-credentials-tab).

Explicit `--seal` and `--restore` modes require that same unit credential and
database context. `--restore` refuses when the file already on disk is newer than the vault copy,
or does not parse, and exits 1 saying so. That is the case where you have just
re-authenticated: seal the new file instead. Only pass `--force` when you mean
to discard the on-disk credential and install the vault copy over it.

Every mode takes an exclusive lock on `/var/lib/radon/subscription-tokens/run.lock`,
so a manual command that lands while the 30-minute timer is running prints
`skipped: another run holds the lock` and exits 0. Re-run it.
The service's existing `StateDirectory=radon` provisions the writable parent.
Lock setup or acquisition errors other than contention refuse all credential
work, report an error heartbeat, and exit 78. Repair state-directory ownership
or filesystem availability before rerunning; no refresh, seal, restore or login
is attempted without serialization.

Report without changing anything, in either human or machine form. `--check`
never refreshes, probes, logs in or pages:

```bash
ssh radon@radon-app 'cd /home/radon/radon && .venv/bin/python -m scripts.subscription_tokens --check'
ssh radon@radon-app 'cd /home/radon/radon && .venv/bin/python -m scripts.subscription_tokens --check --json'
```

`--once` is the mode the gateway refresh job runs inside the image: evaluate,
heal and (when due) probe every provider, then exit. The timer only submits
that job. The job starts no CLI work it cannot finish inside
`RUN_BUDGET_SECONDS` (1500s). The timer's `TimeoutStartSec=1700` bounds the
client wait, so a slow run still ends with a sidecar and a heartbeat.

---

## The honest limit

A refresh token that the provider has revoked, or that has itself expired,
cannot be recovered by any daemon. OAuth requires an interactive browser login
to mint a new one. That case is exactly what `needs_reauth` means. For codex
and grok the daemon reduces it to one tap on a page; for claude and agy, whose
logins want a code pasted back into the CLI, it is one SSH command.

Everything short of that is handled without a human: an expired access token, a
deleted file, a truncated file, a fresh home directory after host maintenance, a
grant that would otherwise have gone stale from disuse.

---

## Secret hygiene

No token, refresh token, client secret or Authorization header value is ever
logged, put in an exception message, written to the sidecar, sent to Pushover,
or recorded in `service_health`. Token material is rendered as
`<redacted len=N>`. CLI output is classified and discarded, never logged. The
OAuth client ids in the provider table are the vendors' published public-client
ids, not secrets. The vault is the existing encrypted secret store, so there is no second crypto
system to rotate or back up. Its key is delivered by systemd
`LoadCredentialEncrypted` to the `radon-subscription-vault` broker container
only. The gateway refresh reaches that broker over its socket and never holds
the key. The timer does not open the socket.
