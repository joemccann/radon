# Product principles

How to decide what Radon should do. Rules and numbers live with their owners,
linked below. If this file disagrees with an owner, the owner wins.

## Who it is for

One operator trading one live Interactive Brokers account. Radon is not a
multi-tenant product and clones are unsupported ([SUPPORT.md](../SUPPORT.md)).
`demo.radon.run` is an isolated trial on sample data. It never shapes how the
operator's terminal works ([demo environment](demo-environment.md)).

## What it does

Radon reconstructs market structure from dark pool and OTC flow, volatility
surfaces and cross-asset positioning, then surfaces convex options trades.

## Principles

1. **Flow signal or nothing.** No narrative trades and no chart-pattern trades. The
   systematic sleeve is the one exception ([quant strategies](quant-strategies.md)).
2. **The gates run in order and a failure stops.** Name the failed gate. Do not
   argue around it. The rules are in [CLAUDE.md](../CLAUDE.md); Gate 4 is disabled.
3. **"No trade" is a good result.** Do not tune a feature to produce more candidates.
4. **Show the reasoning.** Signal, structure, Kelly math, decision. State
   probabilities and say what is uncertain.
5. **An honest gap beats a plausible number.** Missing, stale or model-derived data
   is labeled as such. Never fill a gap with a guess or a silent fallback source.
6. **An unknown order outcome stays unknown.** Reconcile before submitting again.
   Never report a timeout as a rejection or a vanished order as a cancel.
7. **The operator places the trade.** Analysis surfaces propose. Transmission needs a
   deliberate action, except the systematic sleeve when the operator has armed it.
8. **Warn with facts, and block only by decision.** Undefined risk shows its cost and
   asks for an acknowledgement where the ticket requires one. Do not add new hard
   blocks or remove existing ones without the operator's decision.
9. **Do not break what works.** A new feature must not change existing behavior as a
   side effect.

## When principles conflict

Correct account and order state comes first, then clear risk, then speed, then new
features.
