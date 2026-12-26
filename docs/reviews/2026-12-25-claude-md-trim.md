# CLAUDE.md trim proposal

Status: **proposed, nothing removed.** Sizes are bytes on `main` at `e8357b551`.
Targets are estimates.

## Problem

Instruction files total about 329 KB, counting `AGENTS.md` mirrors. Three load the
most text into a session:

| File | Now | Target | When it loads |
|---|---:|---:|---|
| `cloud/CLAUDE.md` | 83.8 KB | about 25 KB | Working under `cloud/` |
| `web/CLAUDE.md` | 69.1 KB | about 25 KB | Working under `web/` |
| `CLAUDE.md` | 22.0 KB | about 14 KB | Every session |

## Test for keeping a line

Keep it if removing it would let an agent cause harm or repeat a known mistake, and no
test, lint rule or error message would stop them. Move how-it-works and history to the
owner doc and link it. Delete text that a linked owner already says.

Moves are copies first: a sentence leaves `CLAUDE.md` only once its owner doc has it.

## Proposed cuts

### 1. `cloud/CLAUDE.md`

| Section | Now | Proposal |
|---|---:|---|
| Runtime Planes | 14.8 KB | Keep the three planes, "`radon` is not in group `docker`", and "root installs only verified `main`". Move the shim, compose, seccomp and provision-store mechanics to `docs/operations.md` |
| Systemd And Drift | 13.9 KB | Most paragraphs describe one timer and already link its spec. Replace them with the install and hash-bump rule and one pointer to `docs/operations.md` |
| Deployment Contract | 10.6 KB | Keep the ordered steps, one line each. Move incident history and edge cases to `docs/cloud-services.md` |
| Per-feature sampling and schedule sections | about 4.7 KB | Move to each indicator's spec |

### 2. `web/CLAUDE.md`

| Section | Now | Proposal |
|---|---:|---|
| Component Cheat Sheet | 12.9 KB | Move each row to its feature doc. Keep a short list of traps that no test covers. Dashboard, Lightbox and Cash Flows are the three largest rows |
| Order-Risk Chokepoint | 11.4 KB | Keep the rules: render `<OrderRiskGate>`, no hand-built summary, disable submit unless `okToSubmit`, closes work both ways. Move the rest to a new `docs/order-risk.md` |
| L2 Order Book, Daily Change % | 8.0 KB | Keep the rules, move the derivations |

### 3. `CLAUDE.md`

- Data source order appears in Mandatory Rule 7, its own section and
  `scripts/CLAUDE.md`. Keep one full copy and one line in the root.
- Test-first appears in Mandatory Rule 2 and the Testing section. Keep one.
- Move Clerk MFA and secret-store detail to `docs/operations.md`.
- Move retired-file history (`replica.db`, old JSON files) to `docs/cloud-services.md`.
- Keep unchanged: the gates, pull request completion, commit hygiene, response format.

## Not proposed

- The order placement and authentication contracts (`scripts/CLAUDE.md`,
  `scripts/api/CLAUDE.md`). A missed rule there can move money or expose the account.
- Deleting every `CLAUDE.md`, which the source thread suggests trying. Radon trades a
  live account, so cut in steps and watch for repeated mistakes.

## Constraints

- Four tests read text from `cloud/CLAUDE.md`: `test_grok_upgrade_setup.py`,
  `test_knowledge_eval_setup.py`, `test_model_disk_admission.py` and
  `test_p2_host_paths.py`. Move each assertion with its text.
- `docs/owners.json` names a `CLAUDE.md` as owner in five rules. Update a rule when its
  content moves.
- `AGENTS.md` files mirror these for Codex and need the same review.

## Order of work

One pull request per file: `cloud/`, then `web/`, then the root. Each lists every
removed rule with its new location, so the operator can check nothing was lost.
Afterwards, compare `/context` in a fresh session before and after.
