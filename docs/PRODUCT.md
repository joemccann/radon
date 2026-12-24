# Product principles

How to decide what Radon should do and what to build next. Rules for how to build it live in [`CLAUDE.md`](../CLAUDE.md). Every principle here was already written in the source named beside it, except the items under "Open", which need the operator's decision.

## What Radon is for

One operator, trading one live Interactive Brokers account, who wants convex options trades found in dark-pool and OTC flow, the volatility surface and cross-asset positioning. **Flow signal or nothing**: no narrative trades, no chart-pattern trades ([README](../README.md)).

The demo at `demo.radon.run` is isolated and synthetic. It never shapes a decision about the operator's terminal ([demo environment](demo-environment.md)).

## Principles

1. **The gates outrank the idea.** Convexity, edge, risk, in that order. Any gate fails, no trade, and the product names the gate ([`CLAUDE.md`](../CLAUDE.md)).
2. **Never show a number we cannot stand behind.** Missing, stale or partial data reads as unavailable, with the reason. A placeholder zero or a partial sum is a defect ([operator design](../web/OPERATOR_DESIGN_PLAN.md), [`web/CLAUDE.md`](../web/CLAUDE.md)).
3. **One figure, one owner.** A position has one market value and one P&L on every surface, desktop, mobile and shared cards.
4. **A trading action is never ambiguous.** Risk is visible before submit, an unknown outcome is reported as unknown, and nothing resubmits itself.
5. **Best source first.** IB, then Robinhood, Unusual Whales, Cboe, and Yahoo only as the last resort.
6. **Portfolio first.** The account and its exceptions come before market intelligence, on mobile too ([design memory](../web/DESIGN_MEMORY.md)).
7. **Recovery is always in reach.** Controls for the gateway and services stay visible when everything is healthy.
8. **Research must be about the book.** Company research covers holdings and watchlist names only ([lessons](../tasks/lessons.md)).

## Choosing what to work on

In order:

1. Anything that can lose money or misstate it: orders, P&L, risk, data integrity.
2. Something the operator asked for.
3. A new or better signal that can pass the three gates.
4. Speed of the pages used to trade: `/portfolio`, `/orders`, the chain.
5. Maintenance that one of the items above is waiting on.

Maintenance nobody is waiting on is not a reason to open a PR.

## Not building

- Yahoo-sourced signals, narrative screens or chart-pattern alerts.
- Order entry anywhere but IB. The Robinhood connection is read-only.
- A second Gateway restart owner, a laptop backend, or a local copy of production state.

## Open

The operator has not confirmed these. Do not treat them as decided.

- The order of the list under "Choosing what to work on".
- The page-speed target. The performance loop proposes p95 under 500 ms.
- Whether Radon stays single-operator, or the demo is a step toward other users.
