---
name: verify
description: "Check a Radon change end to end by running the real code path and trying to break it. Use before shipping any change to app, API, script or relay behavior, but not for docs or tests alone."
user-invocable: true
---

Run everything from the root of the checkout that holds the change. Confirm `pwd` first.

## Never touch the live account

`scripts/cloud.sh` attaches local Next.js to the production FastAPI and a live IB
account. On that stack, reading pages is fine. Never submit, modify or cancel an
order, change a preference or credential, or use an admin control. Exercise those
only through stubbed Playwright specs or tests with fake broker calls.

## Steps

1. **Focused tests.** Never run pytest and Vitest at the same time.
   - Python: `.venv/bin/python scripts/run_pytest_affected.py --base "$(git merge-base origin/main HEAD)"`.
     Without `--base` it skips committed changes. In a worktree, use the main checkout's
     `.venv` by path. It covers `scripts/tests` only; run `cloud/tests` in its own pytest call.
   - Web: in a new worktree, `cd web && bun install --frozen-lockfile` first. Then
     `cd web && bun run typecheck`, and from the root
     `NODE_ENV=test ASSISTANT_MOCK=1 web/node_modules/.bin/vitest run --config vitest.config.ts <test files>`
2. **Run it for real.**
   - Web: `cd web && PLAYWRIGHT_PORT=3033 npx playwright test --config playwright.config.ts --project=chromium e2e/<spec>`.
     It starts its own authless server. Use a free port: a busy one is reused, so you
     would test another checkout. Mobile specs use `--project=mobile`.
   - `ERR_CONNECTION_REFUSED` on every test means `next dev` exited, not that the change
     failed. Read the server output with `DEBUG=pw:webserver`, then rerun.
   - `next dev` rewrites a heading in `web/AGENTS.md`. Check `git diff web/AGENTS.md`
     and restore it if that heading is the only change.
   - No spec covers the change: write one with stubbed APIs. For a read-only look at
     live data, run `scripts/cloud.sh` and use chrome-cdp. Take a screenshot.
   - API: call the route through FastAPI's test client, not `radon-app:8321`.
   - Script: run it with its dry-run or fixture mode. If it only writes to Turso or
     IB, stop at its tests and say so.
3. **Find edge cases and try to break it.** When the user runs this skill, or the change
   touches orders, authentication or risk math, use a workflow of at most 10 agents.
   Otherwise try them yourself. Pick the cases that fit the change:
   - missing, stale or empty payload; IB waiting on 2FA; upstream 429, 502 or timeout
   - market closed, holiday, the ET date boundary
   - short, credit and mixed-basis positions; zero and partial quantity
   - a guarded control clicked while closed (no request) and armed (exact URL, method, body)
   - double submit, Escape halfway, a second tab
   - dark and light theme, 393px wide
4. **Say what you ran and what it showed.** Give commands, counts and the screenshot
   path. If it did not build or start, give the error. Name anything you did not check.

If a step here is wrong or a shortcut was tempting, fix this file in the same PR.
