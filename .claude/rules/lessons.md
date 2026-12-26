# Lessons that apply everywhere

Distilled from `tasks/lessons.md`, which holds the dated incident behind each rule. Before changing a subsystem, search that file for its name. After a correction, record the incident there; add a rule here only when it applies beyond one subsystem. `scripts/tests/test_claude_context_budget.py` caps this file's size.

## Diagnosing

- Read the journal at `paged_at`. A unit's current `Result` is its latest run, not the one that paged.
- Check the underlying data before chasing a red alert. Health rows latch and go stale.
- `/health` returning 200 proves transport only. Read the nested states.
- A signed-out 404 on a protected page is the auth perimeter. Test liveness on `/sign-in`.
- `tailscale ping` succeeds when an ACL blocks every port. Test the port itself.
- Before blaming Turso, time the exact SQL and run `EXPLAIN QUERY PLAN`.
- A green suite says nothing about wall-clock budgets. Measure a timeout-bounded path once against the real service.

## Timeouts and health

- Order the deadlines: transport first, then caller, then wrapper.
- Never make a blocking libsql call on the FastAPI event loop.
- A failed health write must not fail a job whose work succeeded.
- A successful poll clears an earlier transport warning even when the data did not change.
- Browser GETs read snapshots. They never call IB.

## Money

- Read multi-leg risk from the complete payoff, and net an order's own legs before using held positions as cover.
- Percent return on credit and undefined-risk positions uses risk capital, never the premium received.

## Security and data

- Behind Caddy every client looks like `127.0.0.1`. Local trust needs loopback and no forwarding headers.
- A public file route needs an exact filename allowlist. A directory check is not access control.
- This repository is public. Never commit provider captures; use synthetic fixtures.
- A new credential goes in the credential registry and the Profile credentials tab in the same change.

## Working in this repo

- Never `git stash pop` in a shared checkout. It can take another session's work.
- Fetch before calling a PR ready. A green PR can still be behind `main`.
- Run focused tests locally and let CI run the full suites.
- `rtk` rewrites `git diff > file` into a summary. Use `rtk proxy git diff` when the bytes matter.
- An audit that finds nothing worth fixing opens no PR.
- Retiring a subsystem includes its health rows and alerts. Never bring back something the operator withdrew.

## Published copy

- Research covers a single company only when it is in the portfolio or watchlist.
- Social copy never names The Market Ear or ZeroHedge.
- The assistant calls itself Radon, never a model name.
