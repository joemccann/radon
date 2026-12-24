---
name: verify
description: Prove a Radon change works end to end before calling it done. Launches the app, drives the affected flow in a real browser, captures screenshots, and checks production after a deploy. Use after any UI, API, order, P&L or job change, and whenever a fix has only been proven by unit tests.
---

# Verify a Radon change

Green unit tests are not proof. Run the change the way the operator meets it, and report only what you saw.

## Never

- Never transmit a real order. Stub the order routes with `page.route`, or stop at the confirm step. Production talks to a live IBKR account and there is no paper account.
- Never type the operator's password or MFA code, and never ask for them. Never weaken Clerk to get in.
- Never claim a check that did not run. Say what was skipped and why.

## 1. Pick the surface

| Changed | Proof |
|---|---|
| `web/` UI | Browser flow below, desktop and mobile, light and dark |
| Order ticket, modify, cancel | Browser flow, plus the request body asserted at the wire (URL, method, payload) |
| P&L, positions | Browser flow with a fixture whose totals you worked out by hand |
| `scripts/api/` | Focused pytest, then the page that calls the route |
| Scheduled job, collector | One run against fakes, then after deploy its Turso row and heartbeat |
| `cloud/` | `python3 -m pytest cloud/tests/<file>`, then section 4 |

## 2. Launch

**No Tailscale (cloud session, CI-like).** Playwright starts the server and signs in with a test token. No Clerk account, IB, Turso or network is needed.

```bash
bun install --frozen-lockfile && (cd web && bun install --frozen-lockfile)
cd web
export CI=1 RADON_AUTHLESS_TEST=1 NEXT_PUBLIC_RADON_AUTHLESS_TEST=1 PLAYWRIGHT_BASE_HOST=127.0.0.1
export NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=pk_test_Y2xlcmsuZXhhbXBsZS5jb20k   # gitleaks:allow
export CLERK_SECRET_KEY=sk_test_radon_ci_e2e_smoke_dummy                    # gitleaks:allow
export PLAYWRIGHT_WEBSERVER_CMD="npx next start -H 0.0.0.0 -p 3000"
bun run build
npx playwright test --project=chromium e2e/<spec>.spec.ts
npx playwright test --project=mobile e2e/mobile-<spec>.spec.ts
```

Set the variables in the same shell as the command. Without `PLAYWRIGHT_BASE_HOST` the pages fail with `ERR_CONNECTION_REFUSED`. Rebuild after every source change: `next start` serves the last build.

**Operator's Mac.** `scripts/cloud.sh` attaches Next.js to production data over Tailscale. Everything you see is live. Look, do not submit. Use the already signed-in Chrome, one instance, and reset any viewport or device override before you leave.

## 3. Drive the flow

Use the spec that covers the page. If none does, write one: that is the regression test.

| Flow | Specs to start from |
|---|---|
| Portfolio and metric cards | `account-metric-cards`, `portfolio-same-day-combo-pnl` |
| Chain to ticket to confirm | `chain-first-layout`, `order-combo` |
| Modify and close | `modify-combo-subset-close`, `selected-leg-close` |
| Orders and history | `orders-session-window`, `historical-trades-filter` |
| Regime and scanners | the `*-tab` spec for that tab |
| Mobile (393x852) | `mobile-orders-session`, `mobile-selected-leg-close` |

Then go past the happy path: missing data, a stale quote, a failed request, long numbers, an empty list. Save a screenshot of each state you changed (`await page.screenshot({ path: "test-results/<name>.png" })`) and open it. Look for clipped text, wrong signs and overflow; an assertion does not see those.

## 4. After the deploy

1. `gh run list --workflow=ci.yml --branch main --limit 1`: the run for your SHA, with its deploy job green.
2. `curl -sS -o /dev/null -w '%{http_code}' https://app.radon.run/sign-in` returns 200. A 404 on a protected page while signed out is the auth perimeter, not an outage.
3. Load the changed page in the signed-in browser, or read the Turso row the job wrote. HTTP 200 on `/health` proves transport only: read the nested states.

## 5. Report

One line per check with its evidence: spec and count, screenshot path, SHA, status code, row timestamp. Put them in the PR's Test plan.
