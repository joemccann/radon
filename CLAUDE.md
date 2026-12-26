# RADON — CLAUDE.md

**Radon** = market-structure reconstruction. Surfaces convex opportunities from dark pool / OTC flow, vol surfaces, cross-asset positioning. **Flow signal or nothing.**

Brand: `docs/brand-identity.md` · Structures: `docs/options-structures.{json,md}` · UW spec: `docs/unusual_whales_api.md` · Cloud runbook: `docs/cloud-services.md`

---

## Subsystem-specific rules — loaded on cwd

Sub-directory CLAUDE.md files auto-load when cwd is anywhere under that subtree. Only the relevant subset is in context for any given session.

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

Index: `docs/README.md`. Product, design, threat model: `docs/PRODUCT.md`, `docs/DESIGN.md`, `docs/SECURITY.md`. Review scope: `REVIEW.md`. Evaluation: `docs/evaluation.md`. Reports and P&L cards: `docs/reports.md`. Gateway / 2FA: `docs/ib-gateway-recovery.md`. P1 auto-fix: `docs/grok-page-responder.md`. Systematic sleeve (outside the Four Gates): `docs/quant-strategies.md`. Faux product UI: `.agents/skills/stageshow/SKILL.md`.

---

## Behavioral Guidelines

Full text: [CONTRIBUTING.md](CONTRIBUTING.md#behavioral-guidelines).

- **Think first.** State assumptions and tradeoffs. Ask when unclear; never pick silently between interpretations.
- **Simplicity first.** Minimum code that solves the problem. Nothing speculative.
- **Surgical changes.** Every changed line traces to the request. Match existing style. Remove only orphans you created.
- **Goal-driven.** Turn tasks into verifiable goals; give a brief plan for multi-step work.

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
2. **Red/green TDD always.** See §Testing & Verification. Target 95% coverage.
3. **E2E browser verification for all UI work.** Primary `chrome-cdp`, fallback Playwright (`web/playwright.config.ts`).
4. **API keys** in `.env` files. Never `~/.zshrc` unless fallback.
5. **No raw hex in UI.** Use brand tokens. 4px max border-radius on panels.
6. **No em dashes in user-facing copy.**
7. **Yahoo is last resort.** See §Data Source Priority.

## ⛔ Four Gates — Sequential, No Exceptions

| Gate | Rule |
|---|---|
| 1. Convexity | Gain ≥ 2× loss. Defined-risk only. |
| 2. Edge | Specific, data-backed dark-pool / OTC signal that hasn't moved price. |
| 3. Risk | Half Kelly (0.5) default, 0.25 optional stricter, full Kelly banned. Hard cap 2.5% bankroll / position. |
| 4. ~~No naked shorts~~ | **DISABLED 2026-04-30.** Logic preserved as `_*Impl`. Re-enable: `docs/naked-short-reenable.md`. |

Any gate fails → stop. Name the gate.

## Testing & Verification (TDD is the default)

Full rules and reference tests: [docs/testing.md](docs/testing.md).

- Write the failing test BEFORE the fix. Vitest / pytest (unit), chrome-cdp / Playwright (E2E).
- After any UI change, verify live in the browser and capture a screenshot; passing tests alone are not proof.
- Inconsistent results: re-run the suspect file in isolation before blaming your change. Confirm `pwd` before vitest/pytest.
- Never run pytest and vitest at the same time on the laptop ([worker budget](docs/testing.md#worker-budget)).
- **A gated action is tested at the wire, not at the button.** Click the ARMED control, assert the full request (exact URL, method, payload), and assert nothing fired while the gate was closed. Render the component that owns the `fetch` ([how](docs/testing.md#gated-actions)).
- **`react-hooks/exhaustive-deps` only warns in CI.** A `useCallback` whose deps omit a guard or state value it reads is a defect: fix on sight.

## UI Copy Rules

- Never hardcode freshness/cadence copy (e.g. 'Refreshes 5m', 'Updated hourly'). Derive it from the actual job schedule or data timestamp, and grep the whole repo for existing instances of the string before shipping related changes.

## Data Source Priority

**IB > Robinhood > UW > Cboe > Yahoo**, then web scrape. Try IB every cycle; skip its socket only when `/health` `auth_state` is set and not `authenticated`. 2FA, unattended timers and "historical needs a gateway" do not skip IB or UW. Never make Yahoo the scheduled, primary, or only source for a series IB or UW can serve. A documented official feed (Cboe, Treasury, FINRA) may be a metric's source. Robinhood is READ-ONLY; execution stays on IB. Per-source limits: [scripts/CLAUDE.md](scripts/CLAUDE.md#data-source-priority).

## Credentials

Files and contents: [docs/operations.md](docs/operations.md#credential-files). Hetzner env and Flex query ids: [cloud/CLAUDE.md](cloud/CLAUDE.md#environment-handling).

- **The [encrypted store](docs/operations.md#encrypted-credential-store-profile-credentials-tab) wins over `.env`** for registry names. Losing `secret_store.key` = unrecoverable ciphertext.
- Anthropic / OpenAI / xAI: CLI subscription grants only, never prepaid keys. Only the model gateway reads `GEMINI_API_KEY`.
- **Never set Clerk MFA to "required for all users"**: it breaks demo signup ([why](docs/operations.md#clerk-mfa-operator-scoped)).
- Single-quote `.env` values with `$` ([why](docs/operations.md#quoting-env-values)).

---

## Architecture

- The laptop is a thin client: `scripts/cloud.sh` runs Next.js only, attached to the VPS ([contract](docs/cloud-services.md#mode-switch)). Production hosts own every other process and schedule.
- Next.js calls FastAPI via `radonFetch()` (`web/lib/radonApi.ts`). **No `spawn()` from Next.js.**
- Production Linux processes share one Turso DB, direct-to-cloud. Non-Linux writers are refused; `RADON_MODE` is not a permit ([why](docs/cloud-services.md#architecture-tldr)).
- **Push to main auto-deploys** after the CI gate, no manual approval. Confirm: `gh run list --workflow=ci.yml --limit 1`. Contract: [cloud/CLAUDE.md](cloud/CLAUDE.md#deployment-contract).

## Data Persistence

Owner: [docs/cloud-services.md](docs/cloud-services.md#data-persistence-and-retired-local-stores).

- Scanner, indicator and journal writes go through Turso, never host-local disk (lost on deploy). Routes never read disk.
- New persisted table: add a migration and verify the row lands in production Turso before calling it done.
- Turso `journal` is canonical for trades, `portfolio_snapshots` for positions, bankroll and exposure. Never read the [retired JSON files](docs/cloud-services.md#retired-json-files) (`portfolio`, `trade_log`, `orders`, `blotter`, `reconciliation`).
- `data/replica.db` must [not exist](docs/cloud-services.md#retired-embedded-replica) on any host.
- Never commit `data/tag_taxonomy.json`: [drift blocks deploys](docs/cloud-services.md#runtime-owned-and-cache-files-in-data).

## Commit Hygiene

- NEVER use `git add -A`, `git add .`, or whole-file/whole-directory staging. Stage only the specific files you edited (`git add path/to/file`), and run `git status` before every commit to confirm no untracked WIP (journals, scratch files, notebooks) was swept in.
- Before pushing, wait for the previous deploy to finish. Do not push rapid-fire commits — cancelled in-flight deploys have corrupted the Next.js build and caused a production outage.
- **Remove a worktree once its work is finished.** When its PR merges or the work is abandoned, run `git -C <worktree> status --short` (commit, push or confirm disposable anything listed), then `git worktree remove <worktree>` and `git worktree prune`. Applies to `.claude/worktrees/`, swarm/agent worktrees and any other `git worktree add`. Never leave stale worktrees behind; never `--force` over changes you have not inspected.

---

## Commands

`scan`, `discover`, `evaluate [TICKER]`, `portfolio`, `sync`, `blotter`, `blotter-history`, `leap-scan`, `garch-convergence`, `seasonal`, `analyst-ratings [TICKERS]`, `vcg-scan`, `cri-scan`, `gex-scan`, `menthorq-{cta,dashboard,screener,forex,summary,quin}`. Actions: [docs/scripts-reference.md](docs/scripts-reference.md).

---

## Startup Checklist

Run `scripts/cloud.sh`, then `curl http://radon-app:8321/health` must show `ib_gateway.auth_state: authenticated` ([full checklist](docs/cloud-services.md#startup-checklist)). VPS timers own reconciliation and CRI; exits are placed by hand. Market hours: 9:30–16:00 ET, Mon–Fri.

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

Causes: [DEVELOPMENT.md](DEVELOPMENT.md#laptop-environment-notes).

- zsh: quote variables, no bare `for f in $(...)`; use `while IFS= read -r`.
- A daemon moves files out of ~/Downloads: search its destination folders before reporting one missing.
- One Chrome instance for automation; check which is attached before driving the UI.
- PDFs: headless Chrome, not WeasyPrint or md-to-pdf.
