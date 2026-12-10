# Radon Scripts — Codex Instructions

Applies under `scripts/`. Mirrors `scripts/CLAUDE.md`; prefer the Claude file if newer or more specific.

## Data Source Priority

Yahoo Finance is **ABSOLUTE LAST RESORT**. Never make Yahoo the scheduled, primary, or only source for a series IB or UW can serve. Try IB every cycle (skip the socket only when `/health` `auth_state` is set and not `authenticated`), then Robinhood (`scripts/clients/robinhood_client.py` — official trading MCP, READ-ONLY, skipped cleanly when no credentials (access or refresh token) are configured; access tokens expire ~3 days, refreshed automatically via the 0600 token file `ROBINHOOD_MCP_TOKEN_FILE`), then UW, then Yahoo. Full order: IB > Robinhood > UW > Cboe > Yahoo. 2FA / unattended timers / "historical needs a gateway" do not skip IB or UW. Execution stays on IB — never call a place_*/cancel_* Robinhood tool.

## Python / IB Basics

- Use `python3.13` for project commands unless an existing script explicitly requires another interpreter.
- In subprocess code, use `sys.executable` instead of hardcoded `python3`.
- Client ID ranges:
  - `0-9`: FastAPI IBPool (`sync=3`, `orders=4`, `data=5`)
  - `10-19`: WS relay
  - `20-49`: subprocess scripts and monitor daemon handlers, always `client_id="auto"`
  - `50-69`: scanners
  - `90-99`: CLI
- Never hardcode IDs in `20-49`; use `scripts/clients/ib_client.py:_connect_auto_allocate`.
- Scripts importing `ib_insync` directly must wrap every IB await in `asyncio.wait_for(..., timeout=15)` and pre-check FastAPI `/health` for `auth_state == "authenticated"` before constructing `IB()`.
- Use `requests` for Unusual Whales API calls. `urllib.request` has returned 403.

## Evaluation Pipeline

- Evaluation commands must call `python3.13 scripts/evaluate.py [TICKER]`.
- Do not manually call `fetch_flow.py`, `fetch_options.py`, `fetch_oi_changes.py`, `fetch_news.py`, or `kelly.py` during an evaluation; `evaluate.py` orchestrates them.
- Milestones: ticker, seasonality/analyst/news context, dark pool flow, options flow, OI changes, edge decision, structure, Kelly, log.
- M3B OI changes are required. Large OI with no flow alert can be the signal.
- Every milestone must fetch fresh data and include today's data. Print a Data Freshness line and flag stale data.
- Intraday dark-pool interpolation is automatic in `fetch_flow.py`; use interpolated aggregate for edge while showing actual and interpolated values with confidence.
- Reports are mandatory at structure milestone; see `docs/reports.md`.

## Order Placement Contract

- Prefer `scripts/ib_execute.py` for real execution; it places, monitors, and logs.
- `ib_place_order.py` recognizes a broker permanent ID from either `trade.order.permId` or `trade.orderStatus.permId`; the IB callbacks may arrive in either order.
- Wait up to 12s for combo orders and 6s for single-leg orders before disconnecting.
- Without a broker permanent ID, `PendingSubmit`, `ApiPending`, or `Unknown` after the deadline returns `status:"error"`, `indeterminate:true`, and `orderRef` plus the broker IDs. Disconnecting does not prove rejection; reconcile open orders and executions before any retry.
- stdout is reserved for result JSON. Every progress/debug print goes to stderr.
- Preserve order-scoped `399` and `2109` callbacks as nonblocking `ib_warnings` diagnostics (up to 8 distinct messages, credential-scrubbed and capped at 512 characters each). Unrelated request IDs and farm messages are excluded. A warning alone never changes acceptance, proves rejection, or authorizes a retry.
- A timeout alone does not establish a routing limitation, missing permissions, or rejection. Preserve broker evidence; never recommend replacement legs while the original submission has an unknown outcome.
- Live probes can fill. Use qty 1 max, far-away limit, immediate cancel, and verify open orders.
- Heavy connect/disconnect subprocess load can trigger IB Gateway 2FA renewal; reuse one `IBClient` for multi-case probes.

## Cancel / Modify

- Cancel/modify must reconnect as the original placing `clientId`.
- Master client can see all orders but cannot cancel/modify them.
- Confirm against refreshed open-order snapshot; disappearance after cancel = success.
- Clear VOL fields before modify: `volatility=1.7976931348623157e+308`, `volatilityType=2147483647`.
- Preserve upstream error detail; do not collapse to 500.

## Portfolio / Basis

- IB is the only current portfolio source. Verify with `python3.13 scripts/ib_sync.py`.
- `ib_insync.positions()` is cached; `IBClient.get_positions()` calls the blocking `reqPositions()` (its return is the positionEnd marker; the pinned client has no `positionEndEvent`) then waits for finite `avgCost` (1s cap) before reading. Full contract: `scripts/CLAUDE.md` Position Cache Refresh.
- `scripts/clients/journal_basis.py` computes lot-matched open basis from raw journal rows and overrides IB's drifting VWAP in `ib_sync.py`.
- `PortfolioLeg.avg_cost` convention is per-contract for options and per-share for stocks; web display divides option cost by 100 when needed.
- Entry-date fallback in `ib_sync.py` must match web docs: blotter per-contract -> trade_log ticker/structure -> IB fills -> previous portfolio ticker/structure/expiry -> today.

## High-Throughput / State

- Use `scripts/utils/atomic_io.py` for atomic state writes.
- Scanner/discover use parallel workers and skip tickers on `UWRateLimitError`.
- WS relay batches last-write-wins updates with 100ms flush.
- Stale tick detection restarts Gateway only through the documented recovery path.

## Option close cache expiry (REL-021b / R-034)

The relay prunes expired contract closes at startup and on the first cache
access/write of each Eastern day, then persists the reduced cache. Today's
expiry remains available through the session. Late ticks cannot resurrect
expired keys; expiry comparison uses Eastern dates, not the host timezone.

## Relay recovery

Mode-specific escalation and operator gates are owned by
[Gateway recovery](../docs/ib-gateway-recovery.md#relay-recovery).

## Relay subscription admission (R-036 / REL-021b)

Each WebSocket client may hold at most 512 distinct L1 subjects across stocks,
options, indexes and successive messages. Duplicates remain admissible; an
unsubscribe or disconnect frees capacity. Refusal emits `SUBSCRIPTION_LIMIT`
before state allocation, futures resolution or a broker request. Resolution
rechecks subject ownership before allocating a line. Each subject can require
one internal forward line. One browser tab is one client carrying every
page's subjects (the all-strikes chain alone streams up to 202 contracts), so
the cap bounds runaway growth; it is not a fleet-wide line reservation.
`test_quota_admits_one_workspace_tab` pins it above a full workspace's demand.
