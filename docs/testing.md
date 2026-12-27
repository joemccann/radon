# Testing and verification

Owner of the full test rules. The one-line versions live in the root
[`CLAUDE.md`](../CLAUDE.md#testing--verification-tdd-is-the-default).
Commands: the README "Tests" section. CI gate: [`CONTRIBUTING.md`](../CONTRIBUTING.md#ci-and-deploy).

## Red/green and suite hygiene

**Red/green TDD always.** Vitest (unit), chrome-cdp / Playwright (E2E). Target 95% coverage.

- Write a failing test that reproduces the bug BEFORE fixing it, then make it pass.
- After any UI change, verify live in the browser (Playwright or claude-in-chrome) and capture a screenshot as evidence — do not claim a fix works based on tests alone.
- If tests pass/fail inconsistently, re-run the suspect test file in isolation before concluding your change caused it; test-ordering pollution and pre-existing flake are common in this repo.
- Always confirm `pwd` before running vitest/pytest — cwd drift has repeatedly produced bogus failures.

## Worker budget

**Local suites are worker-budgeted.** `pytest -n auto` resolves to half the cores and an explicit `-n N` above that is clamped to it (root `conftest.py`); vitest runs `maxWorkers: 50%` (`vitest.workers.ts`). CI keeps every core. Never run pytest and vitest at the same time on the laptop. Overrides: `PYTEST_XDIST_AUTO_NUM_WORKERS` (lifts the pytest budget), `VITEST_MAX_WORKERS`.

## Gated actions

**A gated action is tested at the wire, not at the button.** Any control that fires a network call from behind a guard (a `disabled` prop, an acknowledgement, a confirm step, an `okToSubmit` / `permitted` / `armed` flag) needs a test that clicks it in its ARMED state and asserts the REQUEST — full URL string, method, payload shape — plus a paired assertion that nothing fired while the gate was still closed. Stub `fetch` and render the component that OWNS the fetch, not a presentational child: a test that stops at a `vi.fn()` prop, at `button.disabled === false`, at label text, or at dialog visibility has verified the gate and nothing on the wire. Match the full path (`"/api/admin/services/radon-api.service/stop"`), never `url.includes("/api/…")`, so a wrong unit, action, or endpoint fails. Reference: `web/tests/admin-action-request-assertions.test.tsx`, `web/tests/chain-transmit-gate.test.tsx`.

**`react-hooks/exhaustive-deps` is a WARNING here and does not block CI.** Treat a `useCallback` handler whose dep array omits a guard or state value its body reads as a defect to fix on sight — that is exactly how an armed Transmit button shipped closed over a stale acknowledgement and silently sent no order (2026-08-27).
