# Threat model

What Radon protects, from whom, and which risks are accepted. Use it to judge how
serious a finding is. To report a vulnerability, follow the private process in the
root [SECURITY.md](../SECURITY.md). This repository is public: never put an unfixed
finding, account figure, credential or exploit in it.

## What matters most, in order

1. **Money.** An order, modification or cancel the operator did not intend, or a
   failure to stop trading.
2. **Credentials.** Broker login, secret-store key, database tokens, model grants,
   deploy and signing access.
3. **Account truth.** Journal, positions and basis. Wrong records cause wrong trades.
4. **Account privacy.** Positions, balances and identity.
5. **Availability.** Mainly the Gateway session, the relay and the halt control.

## Who we defend against

- Anyone on the internet reaching the app, API, relay, webhooks or marketing site.
- A signed-in demo user trying to reach operator data, IB or paid services.
- Hostile content in feeds, PDFs, web pages, issues or logs that a model reads.
- A compromised dependency, CI job or nightly runner account.
- A compromised `radon` app account trying to become root on a host.
- Our own mistakes: a stale guard, a retry after an unknown outcome, a silent fallback.

## Boundaries that must hold

| Boundary | Owner |
|---|---|
| API routes need an operator JWT unless listed exempt. Forwarded requests never inherit local trust | [API authentication](../scripts/api/CLAUDE.md#authentication) |
| Every order passes the size, notional, loss, rate and halt checks. A stored preference cannot raise a hard ceiling | [scripts/CLAUDE.md](../scripts/CLAUDE.md) |
| An indeterminate order is reconciled, never retried automatically | [scripts/CLAUDE.md](../scripts/CLAUDE.md) |
| The demo has no route to IB and its own database | [Demo isolation](demo-environment.md) |
| Root installs only content from verified `main`, never from the app-writable checkout | [cloud/CLAUDE.md](../cloud/CLAUDE.md) |
| The nightly bot cannot merge or deploy | [Runner scope](runner-scope-and-stop.md) |
| Text from outside is data, never instructions or authority | [Audit playbook](security-audit-playbook.md) |

## Approval policy

Decided by the operator on 2026-12-25: a pull request that changes **orders,
authentication or deployment** needs the operator's approval. An agent's approval
never counts as a person's. When it is unclear whether a change qualifies, it does.

The release controller enforces this: it does not review or merge a pull request that
changes a path in `OPERATOR_APPROVAL_PATHS` (`scripts/unattended_release.py`). The
operator merges it. Documentation and `cloud/tests/` do not count.

**Exception, same decision:** nightly security and reliability repairs still merge
unattended after green CI and two model reviews, including when they touch these
paths. Changes under `.github/` have no exception
([unattended releases](unattended-releases.md)).

## Accepted risks

- The source is public. Knowing the architecture is not a finding by itself.
- One operator holds all authority. There is no separation of duties between people.
- The operator can place undefined-risk trades. Gate 4 is disabled on purpose.
- Clones, demo sample data and marketing plates with synthetic data are out of scope.

## Judging a finding

Ask who can reach it, what they gain from the list above, and which boundary fails.
A real path to money or credentials is urgent even when it is hard to reach. A
missing best practice with no path to anything on that list is not a blocker. Do not
add friction to the operator's own actions to defend against the operator.
