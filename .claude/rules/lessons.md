# Lessons that apply everywhere

Distilled from `tasks/lessons.md`, which holds the dated incidents behind each rule. Before changing a subsystem, search that file for its name. After a correction from the operator, add the incident there; add a rule here only when it would have prevented more than one mistake. Keep this file under 60 lines.

## Diagnosing

- Read the journal at `paged_at`. A unit's current `Result` is its latest run, not the one that paged.
- Check the underlying data before chasing a red alert. Health rows latch and go stale.
- `/health` returning 200 proves transport only, and an open port does not prove the IB API works. Read the nested states.
- A signed-out 404 on a protected page is the auth perimeter. Test liveness on `/sign-in`.
- `tailscale ping` succeeds when an ACL blocks every port. Test the port itself.
- Before blaming Turso, time the exact SQL and run `EXPLAIN QUERY PLAN`.
- A green suite says nothing about wall-clock budgets. Measure a timeout-bounded path once against the real service.

## Timeouts, retries, health

- Order the deadlines: transport, then caller, then wrapper. A wrapper that gives up first kills its own child.
- Never tear down a shared client or pool on one caller's failure. Test resets with other requests in flight.
- Never make a blocking libsql call on the FastAPI event loop.
- A failed health write must not fail a job whose work succeeded. A provider's 429 is a skipped cycle, not a crash.
- A successful poll clears an earlier transport warning even when the data did not change.
- Browser GETs read snapshots. They never call IB.
- Judge freshness by the data's own date, not by whether the market is open.

## Money

- Net an order's own legs before using held positions as cover, and read risk from the whole structure's payoff.
- Compute combo P&L per leg, each with its own quantity, sign, multiplier and basis. If a leg's baseline is missing, show the total as unavailable.
- Percent return on credit and undefined-risk positions uses risk capital, never the premium received.

## Security and data

- Behind Caddy every client looks like `127.0.0.1`. Local trust needs loopback and no forwarding headers.
- A public file route needs an exact filename allowlist. A directory check is not access control.
- This repository is public. Never commit provider captures; use synthetic fixtures. Deleting a file later does not remove it from history.
- A new credential goes in the credential registry and the Profile credentials tab in the same change.
- Never let a missing local file delete shared rows.
- Two migrations with the same number: the second is silently skipped.

## Working in this repo

- Never `git stash pop` in a shared checkout. It can take another session's work.
- Fetch before calling `main` current or a PR ready. Both move while you work.
- Run focused tests locally and full suites in CI.
- `rtk` rewrites `git diff > file` into a summary. Use `rtk proxy git diff` when the bytes matter.
- An audit that finds nothing worth fixing opens no PR.
- Retiring a subsystem includes its health rows, alerts, setup and docs. Never bring back something the operator withdrew.

## Published copy

- Research covers a single company only when it is in the portfolio or watchlist.
- Social copy uses Joe's voice from `docs/joe-mccann-social-voice.md`, and never names The Market Ear or ZeroHedge.
- The assistant calls itself Radon, never a model name. Write "AI Industry" with both capitals.
