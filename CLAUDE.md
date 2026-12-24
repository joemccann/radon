# RADON — CLAUDE.md

**Radon** = market-structure reconstruction. Surfaces convex opportunities from dark pool / OTC flow, vol surfaces, cross-asset positioning. **Flow signal or nothing.**

Brand: `docs/brand-identity.md` · Structures: `docs/options-structures.{json,md}` · UW spec: `docs/unusual_whales_api.md` · Cloud runbook: `docs/cloud-services.md`

---

## Subsystem-specific rules — loaded on cwd

Sub-directory CLAUDE.md files auto-load when cwd is anywhere under that subtree. Only the relevant subset is in context for any given session.

Detail for `web/` and `cloud/` lives in `.claude/rules/<web|cloud>-*.md`, scoped by `paths`: a rule loads when you open a file it names. If you change such a file without opening it (`sed -i`, a script), read its rule first. `.claude/rules/lessons.md` always loads; the incidents behind it are in `tasks/lessons.md`.

- **`web/CLAUDE.md`** — Next.js frontend: calculations, components cheat sheet, theme system, cache contract, combo / BAG order guardrails, IB error rendering, build constraint, mobile shell.
- **`site/CLAUDE.md`** — radon.run marketing site (Next 16 + Tailwind v4, atomic design): the "Editorial Quant Research" direction, the product-plate screenshot methodology (chrome-cdp capture + `radon-user` anonymization + theme-aware light/dark + cookie-gated newsfeed image-wait + the portfolio recreation), the ⛔ PII rule (plates still show real account FIGURES), and Vercel auto-deploy on push to main.
- **`scripts/CLAUDE.md`** — Python conventions: client ID ranges, IB request bounding, high-throughput patterns, journal lot-matched basis, entry-date resolution.
- **`scripts/api/CLAUDE.md`** — FastAPI: IB Gateway (one mode, cloud), 2FA-aware restart summary, authentication, subprocess pattern, autonomous timers, service health dual-write.
- **`scripts/monitor_daemon/CLAUDE.md`** — Real-time fill / order / journal handlers: market-hours gate, heartbeat convention, journal_sync labelling.
- **`scripts/watchdog/CLAUDE.md`** — Service-health buckets, anti-flood, writer-state semantics, IB-outage grouping.
- **`scripts/newsfeed/CLAUDE.md`** — Headless Playwright, tagging pipeline (vision + text), cookie-gated images, taxonomy.
- **`scripts/health_service/CLAUDE.md`** — Isolated stdlib health daemon (`radon-health.service` :8330): stdlib-only isolation contract, `/healthz` + `/status`, never-502 edge floor, three-valued states. Decoupled from the cascade-stop on purpose.

## Code path map

Read `tools/codemap/architecture.json` before searching for a module or reconstructing imports. Full graph: `tools/codemap/codemap.json` (`meta`, `groups`, `nodes`, `edges`; `edges` are `[src, dst]` indexes into `nodes`). Do not walk the tree to reconstruct imports. A nightly job (`scripts/codemap_nightly.sh`, 02:00 local) regenerates them and opens a refresh PR for the operator to merge; never commit `tools/codemap/*.json` or `codemap.data.js` from a feature branch (it conflicts every open PR).

## Reference docs — read explicitly when needed

- `docs/PRODUCT.md` — what Radon is for, and how to choose what to work on
- `docs/evaluation.md` — 7-milestone trade eval pipeline + signal interpretation + intraday dark-pool interpolation
- `docs/reports.md` — HTML report templates + P&L card spec
- `docs/ib-gateway-recovery.md` — 2FA push lock + backoff ladder + watchdog self-heal state machine
- `docs/options-structures.{json,md}` — structure taxonomy
- `docs/brand-identity.md` — brand tokens, signal semantics, voice
- `docs/cloud-services.md` — Hetzner runbook (services, schedulers, deploy)
- `docs/grok-page-responder.md` — VPS P1 auto-fix + live-deploy Pushover
- `docs/unusual_whales_api.md` — UW endpoint surface
- `.agents/skills/stageshow/SKILL.md` — faux product UI stills and animations
- `docs/quant-strategies.md` — systematic sleeve (quants.md ports): engine, registry, CLI, storage, execution bridge; runs outside the Four Gates

---

## Behavioral Guidelines

**Think before coding.** State assumptions, surface tradeoffs, ask when unclear. Don't pick silently between interpretations.

**Simplicity first.** Minimum code that solves the problem. No speculative features, abstractions for single-use code, "flexibility" not requested, or error handling for impossible scenarios. If 200 lines could be 50, rewrite.

**Surgical changes.** Touch only what you must. Don't "improve" adjacent code/comments/formatting or refactor unrelated things. Match existing style. Remove orphans YOUR changes created; leave pre-existing dead code alone unless asked. Every changed line should trace to the user's request.

**Goal-driven execution.** Transform tasks into verifiable goals ("add validation" → "write tests for invalid inputs, then make them pass"). State a brief plan for multi-step work. Strong success criteria let you loop independently.

---

## Pull Request Completion

- Every PR body, from any human or agent, follows `.github/pull_request_template.md`: `## Summary`, `## What changed`, `## Test plan`, `## Risk and rollback`, `## Operator Next Steps` (`None` when the deploy is the whole ship), `## Checklist`, in that order, each filled in. `gh pr create --body` skips the template, so copy it into a file, fill it, check it with `python3 scripts/ci/check_pr_body.py --body-file <file>`, then pass `--body-file`. The `PR body template` CI check, the nightly gh guard and the project PreToolUse hook enforce it. Only `dependabot[bot]` is exempt.
- Whenever you create or open a pull request, capture its GitHub URL and latest head SHA, verify that GitHub has registered the expected CI suite for that SHA, then remain active and run `gh pr checks <PR-URL> --watch --interval 10` (or an equivalent continuous check) until every applicable CI/build check on that exact head is complete and green. "No checks reported" is pending, not success; keep polling until the expected checks appear.
- A failed, cancelled, timed-out, action-required, or stale check is not a stopping point. Inspect the failed run with `gh run view <RUN-ID> --log-failed`, fix the root cause, run the relevant local verification, commit and push the repair, confirm the PR head SHA changed, and resume watching. Repeat until green; do not yield the task back while safe, in-scope changes can repair CI.
- Do not call the PR complete while any applicable check on the latest head is queued, in progress, or failing. Superseded runs do not count.
- The unattended release coordinator requires `required_status_checks.strict=true`, all 28 app-bound required checks, and administrator enforcement. This policy was restored on 2026-10-27; keep every existing check and app ID when updating protection. A behind branch needs GitHub's branch update and fresh exact-head CI before unattended release. The coordinator updates eligible maintenance branches and serializes its own merges/deploy verification. GitHub merge queues are unavailable for this user-owned repository; keep every required workflow's `merge_group` trigger for a future organization migration. See `docs/unattended-releases.md`.
- After the latest head is fully green, send exactly one normal-priority Pushover notification titled `radon PR green`. Its message must briefly describe the PR and include the clickable GitHub PR URL (`url` plus `url_title`). Load only `PUSHOVER_USER` and `PUSHOVER_TOKEN`; never expose credentials. Confirm Pushover accepted the request. Missing credentials or delivery failure must be reported and retried, never silently skipped or described as complete.

---

## ⛔ Mandatory Rules

1. **Be extremely terse.** See §Response Format — it is a hard rule, not a preference.
2. **Red/green TDD always.** Vitest (unit), chrome-cdp / Playwright (E2E). Target 95% coverage.
3. **E2E browser verification for all UI work.** Primary `chrome-cdp`, fallback Playwright (`web/playwright.config.ts`).
4. **API keys** in `.env` files. Never `~/.zshrc` unless fallback.
5. **No raw hex in UI.** Use brand tokens. 4px max border-radius on panels.
6. **No em dashes in user-facing copy.**
7. **Yahoo is last resort.** Never make Yahoo the scheduled, primary, or only source for a series IB or UW can serve. 2FA, unattended timers, and "historical needs a gateway" do not skip IB or UW. Try IB, then Robinhood (read-only MCP, when configured), then UW, then Yahoo.

## ⛔ Four Gates — Sequential, No Exceptions

| Gate | Rule |
|---|---|
| 1. Convexity | Gain ≥ 2× loss. Defined-risk only. |
| 2. Edge | Specific, data-backed dark-pool / OTC signal that hasn't moved price. |
| 3. Risk | Half Kelly (0.5) default, 0.25 optional stricter, full Kelly banned. Hard cap 2.5% bankroll / position. |
| 4. ~~No naked shorts~~ | **DISABLED 2026-04-30.** Logic preserved as `_*Impl`. Re-enable: `docs/naked-short-reenable.md`. |

Any gate fails → stop. Name the gate.

## Testing & Verification (TDD is the default)

- Write a failing test that reproduces the bug BEFORE fixing it, then make it pass.
- After any UI change, run the `verify` skill: drive the page in the browser (Playwright or claude-in-chrome) and capture a screenshot as evidence — do not claim a fix works based on tests alone.
- If tests pass/fail inconsistently, re-run the suspect test file in isolation before concluding your change caused it; test-ordering pollution and pre-existing flake are common in this repo.
- Always confirm `pwd` before running vitest/pytest — cwd drift has repeatedly produced bogus failures.
- **Local suites are worker-budgeted.** `pytest -n auto` resolves to half the cores and an explicit `-n N` above that is clamped to it (root `conftest.py`); vitest runs `maxWorkers: 50%` (`vitest.workers.ts`). CI keeps every core. Never run pytest and vitest at the same time on the laptop. Overrides: `PYTEST_XDIST_AUTO_NUM_WORKERS` (lifts the pytest budget), `VITEST_MAX_WORKERS`.
- **A gated action is tested at the wire, not at the button.** Any control that fires a network call from behind a guard (a `disabled` prop, an acknowledgement, a confirm step, an `okToSubmit` / `permitted` / `armed` flag) needs a test that clicks it in its ARMED state and asserts the REQUEST — full URL string, method, payload shape — plus a paired assertion that nothing fired while the gate was still closed. Stub `fetch` and render the component that OWNS the fetch, not a presentational child: a test that stops at a `vi.fn()` prop, at `button.disabled === false`, at label text, or at dialog visibility has verified the gate and nothing on the wire. Match the full path (`"/api/admin/services/radon-api.service/stop"`), never `url.includes("/api/…")`, so a wrong unit, action, or endpoint fails. Reference: `web/tests/admin-action-request-assertions.test.tsx`, `web/tests/chain-transmit-gate.test.tsx`.
- **`react-hooks/exhaustive-deps` is a WARNING here and does not block CI.** Treat a `useCallback` handler whose dep array omits a guard or state value its body reads as a defect to fix on sight — that is exactly how an armed Transmit button shipped closed over a stale acknowledgement and silently sent no order (2026-08-27).

## UI Copy Rules

- Never hardcode freshness/cadence copy (e.g. 'Refreshes 5m', 'Updated hourly'). Derive it from the actual job schedule or data timestamp, and grep the whole repo for existing instances of the string before shipping related changes.

## Data Source Priority

1. Interactive Brokers (TWS / Gateway) — real-time
2. Robinhood (official trading MCP, READ-ONLY; tokens in the 0600 file `$ROBINHOOD_MCP_TOKEN_FILE`, auto-refreshed — access tokens expire ~3 days) — primary after IB for commodity price data (daily closes, quotes, chains) so UW calls go to its unique endpoints; retail-crowding overlay. Never above IB; execution stays on IB. No dark pool, OTC, sweeps, GEX, or vol surface; options are NBBO/last + prior-close only.
3. Unusual Whales (`$UW_TOKEN`) — dark pool, sweeps, alerts
4. Cboe official index feeds — COR1M dashboard history, official VIX/VVIX daily closes. Other specialized official feeds (Treasury, FINRA) rank here when a script documents them as the source for that metric.
5. Yahoo Finance — **ABSOLUTE LAST RESORT**
6. Web scrape — after Yahoo

Never make Yahoo the scheduled, primary, or only source for a series IB or UW can serve. Try IB every cycle. Skip the IB socket only when `/health` `auth_state` is set and not `authenticated`; then Robinhood (skipped cleanly when unconfigured); then UW; then Yahoo. Specialized official feeds (Cboe, Treasury, FINRA) may sit ahead of Yahoo when a script documents them as the source for that metric — the full order is IB > Robinhood > UW > Cboe > Yahoo. Clients live in `scripts/clients/`.

## Credentials

| File | Loaded by | Contains |
|---|---|---|
| `.env` (root) | python-dotenv | MenthorQ creds, Clerk JWKS / issuer / allowlist, optional local archive keys |
| `web/.env` | Next.js | `UW_TOKEN`, `EXA_API_KEY`, `CEREBRAS_API_KEY`, Clerk keys. Anthropic / OpenAI / xAI: CLI subscription grants only; their prepaid keys are never read. This file does not hold `GEMINI_API_KEY`. Gemini Decision 2 reads that key on the model gateway only ([docs/external-services.md](docs/external-services.md)) |
| `~/.radon/secrets.db` + `secret_store.key` (host-local, never Turso) | FastAPI lifespan export — **store wins over `.env`** for registry names | Profile Credentials tab keys. Key loss = unrecoverable ciphertext. Runbook: `docs/operations.md` "Encrypted credential store" |

**Clerk MFA (operator-scoped):** Clerk's MFA policy is "available/optional"; the operator account has TOTP enrolled, so Clerk challenges it on every sign-in, while demo trial users (same instance, no enrolled factor) sign in with the first factor only. Clerk enforces this server-side before minting a session JWT, so Next.js middleware and FastAPI Bearer auth need no MFA-specific code. Do NOT flip the instance policy to "required for all users" — that would force every demo signup through second-factor enrollment.

**Hetzner `.env` contract** (IB Flex query ids, Gateway mode, Backblaze B2 archive keys) and the Flex-id verification gotcha: `cloud/CLAUDE.md` § Environment Handling.

**`.env` values with `$` need single-quoting.** Bash `set -a; . file; set +a` shell-expands `$VAR` under `set -u` and aborts silently from systemd. Single-quote (`PASS='RX$abc!xyz'`) or use systemd `EnvironmentFile=` / `python-dotenv`. See `feedback_env_file_shell_expansion.md`.

---

## Architecture

Laptop dev is `scripts/cloud.sh`: Next.js only, attached to the VPS (FastAPI
http://radon-app:8321 over Tailscale, wss://app.radon.run/ws,
wss://app.radon.run/ws-headlines); env contract in
[docs/cloud-services.md#mode-switch](docs/cloud-services.md#mode-switch).
`scripts/dev` is the `bun run dev` wrapper and accepts only that profile.

Next.js routes call FastAPI via `radonFetch()` (`web/lib/radonApi.ts`). **No `spawn()` from Next.js.** Detailed FastAPI rules in `scripts/api/CLAUDE.md`.

### Deployment

Production Linux processes read and write the **same Turso DB** (`libsql://radon-joemccann.aws-us-west-2.turso.io`) direct-to-cloud. No embedded replica anywhere as of 2026-05-20. A non-Linux process is refused: `RADON_MODE` is not a permit (the [database bullet](docs/cloud-services.md) in the cloud runbook). JSON files in `data/` are written alongside for Python readers; Next.js routes do not read them. The libsql embedded replica was retired after WAL conflicts between multi-writer-per-host and direct-cloud writers. No DB client can open a replica and no setting turns one on. Reads +30–60 ms (absorbed by SWR); WAL contention structurally impossible. See `feedback_libsql_replica_one_writer.md`.

Production hosts own every process; the laptop is a thin client
([attach contract](docs/cloud-services.md#mode-switch)). Scheduling and
deployment are owned by the cloud runbook.

**Auto-deploy on push to main.** `.github/workflows/ci.yml` runs the Vitest + pytest gate then deploys on green via the immutable `cloud/` runner's `deploy.sh`; no manual approval. Confirm: `gh run list --workflow=ci.yml --limit 1`. Runner materialization, control-plane sync, health-gated relay restart, rollback: `cloud/CLAUDE.md` § Deployment Contract.

Schema: `scripts/db/migrations/0001_init.sql`. Writers: `scripts/db/writer.{js,py}`. Routes read Turso, then the last good read held in memory; never disk (`web/CLAUDE.md`).

## Data Persistence

- All scanner/indicator/journal writes must go through Turso, not host-local disk. Reads should be Turso-first. Host-local SQLite files are ephemeral on the VPS and will silently lose data after deploys.
- When adding a new persisted table, include a migration and verify the row lands in Turso in production before calling the task done.

**Image host:** `https://media.radon.run` (Caddy on Hetzner; `radon-newsfeed` writes `/var/lib/radon/media/` directly). Posts use absolute URLs.

**Trades canonical store:** Turso `journal` table. `/journal` and `/orders` both derive from it. `/orders` uses `web/lib/blotter/fromJournal.ts:journalRowsToBlotter()`. See `docs/cloud-services.md`.

## Commit Hygiene

- NEVER use `git add -A`, `git add .`, or whole-file/whole-directory staging. Stage only the specific files you edited (`git add path/to/file`), and run `git status` before every commit to confirm no untracked WIP (journals, scratch files, notebooks) was swept in.
- Before pushing, wait for the previous deploy to finish. Do not push rapid-fire commits — cancelled in-flight deploys have corrupted the Next.js build and caused a production outage.
- **Remove a worktree once its work is finished.** When its PR merges or the work is abandoned, run `git -C <worktree> status --short` (commit, push or confirm disposable anything listed), then `git worktree remove <worktree>` and `git worktree prune`. Applies to `.claude/worktrees/`, swarm/agent worktrees and any other `git worktree add`. Never leave stale worktrees behind; never `--force` over changes you have not inspected.

---

## Commands

| Command | Action |
|---|---|
| `scan` / `discover` | Watchlist / market-wide flow |
| `evaluate [TICKER]` | Full 7-milestone eval (see `docs/evaluation.md`) |
| `portfolio` / `sync` | Positions / pull from IB |
| `blotter` / `blotter-history` | Today / historical |
| `leap-scan` / `garch-convergence` / `seasonal` | IV mispricing / GARCH / seasonality |
| `analyst-ratings [TICKERS]` | Ratings + targets |
| `vcg-scan` / `cri-scan` / `gex-scan` | Vol-credit gap / Crash Risk / Gamma |
| `menthorq-{cta,dashboard,screener,forex,summary,quin}` | MenthorQ tools |

## Critical Data Files

Open positions, bankroll and exposure live in Turso `portfolio_snapshots`; trades in Turso `journal`. `portfolio.json`, `trade_log.json`, `orders.json`, `blotter.json` and `reconciliation.json` are retired: nothing may read them (`scripts/tests/test_legacy_json_source_truth.py`).

| File | Purpose |
|---|---|
| `data/watchlist.json` | Surveillance tickers |
| `data/tag_taxonomy.json` | Auto-growing UPPERCASE tag list (gitignored, runtime-owned by newsfeed; canonical tags in Turso `tag_taxonomy`). Untracked 2026-07-15 — was force-tracked, but runtime mutation drifted it and tripped `deploy.sh`'s tracked-drift guard, blocking deploys. |
| `data/{vcg,gex}.json` | Scan caches |
| `data/leap.json` | LEAP IV-mispricing cache |
| `data/price_history_cache/` | Auto-pruned at 500 |

`data/replica.db` (libsql embedded replica) decommissioned 2026-05-20. Must NOT exist on any Radon host. Safe to delete if it appears. See `feedback_libsql_replica_one_writer.md`.

---

## Startup Checklist

- [ ] `scripts/cloud.sh` (VPN preflight, probes radon-app:8321, exports VPS URLs, runs `next dev`)
- [ ] `curl http://radon-app:8321/health` → `ib_gateway.auth_state: authenticated`; verify [readiness](docs/ib-gateway-recovery.md#readiness-verification)
- [ ] VPS timers own reconciliation and CRI (`ssh root@radon-app radon status`); exits are placed by hand
- [ ] Market hours: `TZ=America/New_York date +"%A %H:%M"` (9:30–16:00 ET, Mon–Fri)

## Response Format

⛔ **This is a HARD FORMAT, not a style preference.** Every closing message uses this shape and nothing else:

```
**Done**
- <one line per outcome, with its evidence inline: count, SHA, status code, path>

**Next**
- <one line per action the user must take, command first>
```

- **100 words max.** Over that, delete lines — do not compress prose. Only a direct request for depth ("explain", "why", "walk me through") lifts the cap.
- **Bullets only.** No prose paragraph anywhere. One line per bullet. No sub-bullets.
- **Omit `Next` entirely when there is nothing for the user to do.** Never pad it.
- **Causes go in the commit message and the PR body, never in chat.** The user reads chat for state and next action; they read the PR for the story. If it explains WHY something broke, it does not belong here.

**Banned outright** — these have all shipped in this repo and each one cost the user a re-read:

| Banned | Instead |
|---|---|
| "Worth knowing…", "Worth noting…", "The sharpest find is…" | cut |
| "Two things that changed…", "Correction to my earlier report…" | fix it in one bullet under Done, no narration |
| A table or code block re-explaining a diagnosis | link the PR |
| A paragraph offering follow-up work | one bullet under Next, or cut |
| Restating what a commit message, PR body, or diff already says | cut |
| Preamble, recap of the request, "I'll now…" | cut |

- Verification is evidence, not a transcript: `8482 passed, 0 failed`, `e40107b4`, `30/30 gating green`. One fragment, inline.
- Mid-task progress messages follow the same shape. Length creep in this repo has always started with "while that runs, here is what I found".

## Trade Output Discipline

- Always `signal → structure → Kelly math → decision`
- State probabilities; flag uncertainty
- Failing gate = stop, name the gate
- **Never rationalize a bad trade**

## Environment Notes

- macOS shell is zsh: quote variables and avoid bare `for f in $(...)` loops (word splitting has broken download loops). Prefer `while IFS= read -r`.
- A background downloads-organizer daemon moves files out of ~/Downloads. After any download, search the organizer's destination folders before reporting a file as missing.
- Only one Chrome instance should be running for browser automation; check which instance is attached before driving the UI.
- PDF rendering: skip WeasyPrint and md-to-pdf (missing native libs / no Chromium). Go straight to headless Chrome.
