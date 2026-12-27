# Radon Scripts — CLAUDE.md

Python conventions shared across the script tree. Loaded automatically when cwd is anywhere under `scripts/`. Subsystem-specific rules live one level deeper (`scripts/api/`, `scripts/monitor_daemon/`, `scripts/watchdog/`, `scripts/newsfeed/`).

## Data Source Priority

Full owner of the source order; the root `CLAUDE.md` keeps one line.

1. Interactive Brokers (TWS / Gateway) — real-time
2. Robinhood (official trading MCP, READ-ONLY; tokens in the 0600 file `$ROBINHOOD_MCP_TOKEN_FILE`, auto-refreshed — access tokens expire ~3 days) — primary after IB for commodity price data (daily closes, quotes, chains) so UW calls go to its unique endpoints; retail-crowding overlay. Never above IB; execution stays on IB. No dark pool, OTC, sweeps, GEX, or vol surface; options are NBBO/last + prior-close only.
3. Unusual Whales (`$UW_TOKEN`) — dark pool, sweeps, alerts
4. Cboe official index feeds — COR1M dashboard history, official VIX/VVIX daily closes. Other specialized official feeds (Treasury, FINRA) rank here when a script documents them as the source for that metric.
5. Yahoo Finance — **ABSOLUTE LAST RESORT**
6. Web scrape — after Yahoo

Never make Yahoo the scheduled, primary, or only source for a series IB or UW can serve. Try IB every cycle. Skip the IB socket only when `/health` `auth_state` is set and not `authenticated`; then Robinhood (skipped cleanly when unconfigured); then UW; then Yahoo. Specialized official feeds (Cboe, Treasury, FINRA) may sit ahead of Yahoo when a script documents them as the source for that metric — the full order is IB > Robinhood > UW > Cboe > Yahoo. Clients live in `scripts/clients/`.

Robinhood client: `scripts/clients/robinhood_client.py`, skipped cleanly when no credentials (access or refresh token) are configured. 2FA / unattended timers / "historical needs a gateway" do not skip IB or UW. Execution stays on IB — never call a place_*/cancel_* Robinhood tool.

---

## Client ID Ranges

| Range | Usage |
|---|---|
| 0–9 | FastAPI IBPool (sync=3, orders=4, data=5) |
| 10–19 | WS relay |
| 20–49 | Subprocess scripts AND monitor_daemon handlers — **always `client_id="auto"`** |
| 50–69 | Scanners — fixed IDs: CRI 50–61, breadth 62–66, RV-ratio 67–68 (`rv_ratio_scan.py:RV_RATIO_IB_CLIENT_IDS`), credit-spread 56+69 (`fetch_credit_spread.py:CREDIT_IB_HISTORY_CLIENT_IDS`; shared with iei-hyg and credit-vix — the 21:45/21:55/22:25 gaps are NOT the mutex, `RandomizedDelaySec=300` on the timers can close them, so those units serialize on `flock /run/lock/radon-ib-history-5669.lock`, R-127) |
| 90–99 | CLI |

**Never hardcode in 20–49.** As of 2026-05-20 daemon handlers (`fill_monitor`, `journal_sync`) also use `client_id="auto"` — prior hardcoded 70/71/72 left them one CLOSE_WAIT away from stuck "client id already in use". Auto-allocator: `scripts/clients/ib_client.py:_connect_auto_allocate`.

---

## Turso Hrana I/O Bounding

Three production incidents in one week (knowledge ingest reads 2026-07-19,
knowledge ingest writes 2026-07-19, rv-ratio backfill writes 2026-07-21) — same
root cause: unbounded I/O over the direct-to-cloud HTTP pipeline. Rules:

1. **Paginate large reads on an id cursor** (`WHERE id > ? ORDER BY id LIMIT 200`).
   One SELECT of thousands of rows with text payloads 502s ("upstream forward
   failed") and, once degraded, keeps 502ing for hours. If no index covers
   `(filter, id)`, page ids first (`WHERE id IN (SELECT id ... ORDER BY id
   LIMIT ?)`): otherwise SQLite sorts every matching full row per page
   (knowledge newsfeed: 25s vs 0.08s, 2026-09-28).
2. **`executemany` is one round-trip PER ROW over Hrana.** Bulk writes must be
   chunked multi-row `INSERT ... VALUES (...), (...)` statements (~400 rows,
   params well under the variable limit). Exemplar:
   `scripts/db/writer.py:upsert_price_history_rows`.
3. **Fresh connection per long phase.** A stream that idles through minutes of
   API work (LLM calls, fetch chains) dies server-side and poisons every
   statement after it ("stream not found"). Acquire per batch / per source;
   exemplar: `scripts/knowledge/ingest.py` (`db_factory`).
4. **Bound total statements per stream.** Thousands of rapid sequential
   statements on one connection 502 even when each is small.

---

## IB Request Bounding

`ib_insync` has no per-request timeout. When IB Gateway is logged in but awaiting 2FA, `qualifyContractsAsync` / `reqHistoricalDataAsync` / `reqMktData` block forever.

Scripts importing `ib_insync` directly **must**:
1. Wrap every IB await in `asyncio.wait_for(..., timeout=15)`.
2. Pre-check FastAPI `/health` for `auth_state == "authenticated"` before constructing `IB()`.

See `scripts/cri_scan.py:_fetch_ib` for the canonical pattern. Background in `feedback_ib_insync_no_request_timeouts.md`.

---

## High-Throughput Architecture

500+ symbols, <500ms signal-to-order.

- **Parallel scanning:** `scanner.py` (15 workers), `discover.py` (10 workers). `UWRateLimitError` skips ticker.
- **Atomic state:** `scripts/utils/atomic_io.py` — `atomic_save()` (temp + `os.replace()` + SHA-256), `verified_load()`.
- **Batched WS relay:** per-client last-write-wins, 100ms flush. 5000 msg/s → 10 batched/s.
- **Stale tick recovery:** the [Gateway recovery owner](../docs/ib-gateway-recovery.md#relay-recovery) defines mode-specific escalation and operator gates; thresholds and retry bounds live in `scripts/lib/staleDataMachine.js`.
- **Vectorized:** `kelly_size_batch()` (NumPy). Cross-validated to 10⁻¹².
- **IBClient resilience:** NO in-client auto-reconnect (REL-014 — deleted; recovery lives at higher layers: pool acquire-time reconnect, per-cycle daemon reconnects, relay stale-tick ladder); pacing (162/366: per-reqId retry count, cap 3); invalid contracts (200/354: no retry, `_failed_contracts`).

---

## Evaluation Pipeline (7 milestones)

Quick reference; full methodology in `docs/evaluation.md`.

1. Validate ticker → `scripts/fetch_ticker.py` (1B Seasonality · 1C Analyst · 1D News)
2. Dark pool flow → `scripts/fetch_flow.py` (intraday interpolation)
3. Options flow → `scripts/fetch_options.py` (3B OI changes → `fetch_oi_changes.py`, REQUIRED)
4. **Edge decision — PASS/FAIL** (FAIL = stop)
5. Structure — convex (R:R < 2:1 = stop)
6. Kelly sizing — enforce 2.5% cap
7. Log → Turso `journal` table (executed) or `docs/status.md` (NO_TRADE)

Reports at milestone 5 are mandatory — see `docs/reports.md` for templates.

---

## Cancel / Modify (scripts side)

Mirror of the rule in `web/CLAUDE.md`:
1. Use subprocess with original `clientId`. Master (0) sees all orders but can't modify (Error 10147/103). `ib_order_manage.py` reconnects as original.
2. Clear VOL fields before modify. Reset `volatility` / `volatilityType` to IB sentinels (`1.7976931348623157e+308` / `2147483647`) to avoid Error 321.
3. Preserve upstream error detail — never collapse to 500.
4. **A permId names the order.** When `permId` is sent, `find_modify_trade` does not fall back to orderId. `/orders/modify` resolves the snapshot the same way and returns 422 `ORDER_MODIFY_IDENTITY_MISMATCH` when the two ids name different working orders. Nothing is transmitted.
5. **A vanished working order is not a confirmed cancel.** `classify_cancel` names `cancelOutcome` from executions. `/orders/replace` places only when that value is `cancelled`; filled, partial, unknown, or still-working raises `CANCEL_NOT_CONFIRMED`.
6. **An overnight cancel-and-replace is sized from the settled fill** (R-750 / REL-339). The pre-cancel snapshot is only the floor. A fill that lands while the cancel is in flight, including a `Cancelled` row still on the open-order snapshot, reduces the replacement. An unreadable execution book does not transmit. A full fill transmits nothing.

Browser-side regression tests live in `web/`; this side has unit + route coverage.

**Overnight routing on a live stock order is a cancel and a new order.** ib_insync 0.9.86 cannot set `includeOvernight`, and IB will not change a live order's exchange. Turning that routing on or off cancels the working order and places a new stock limit. A price or quantity edit that leaves the route alone stays in place. The in-place rule that transmits a new total including fills does not apply to this replacement. If the replacement is not confirmed, the working order may already be cancelled: check open orders before placing again. Tests: `scripts/tests/test_ib_order_manage.py`.

---

## Order Placement Contract (`ib_place_order.py`)

Every IB-placing subprocess MUST follow these acknowledgement and reconciliation rules.

1. **Acknowledge either IB callback and preserve unknown outcomes.** `ib_place_order.py` polls for up to **12s on combo orders** and **6s on single-leg orders**. `ib_insync` updates `trade.order.permId` from `openOrder`, but updates `trade.orderStatus.permId` from `orderStatus`; either nonzero broker ID establishes identity regardless of callback order. Terminal-failed states (`Rejected`/`Cancelled`/`ApiCancelled`/`Inactive`) return an error. If both IDs remain zero and status is `PendingSubmit`, `ApiPending`, or `Unknown` at the deadline, return `status:"error"`, `indeterminate:true`, `orderRef`, `orderId`, `permId`, and `initialStatus`. The bounded subprocess cleanup disconnects; that does not prove IB discarded or rejected the order. Reconcile open orders and executions before any new submission.

2. **stdout is reserved for the result JSON.** Every progress / debug print MUST go to stderr. A list literal anywhere in stdout (e.g. `f"ratios={[1, 1]}"`) trips the FastAPI bridge's JSON extractor because the first `[` or `{` is consumed by `json.loads` and the real result becomes "Extra data: line 2 column 1 (char 7)". The wrapper has a defensive last-line scan now but the script-side discipline is still the primary rule.

3. **A timeout is not a routing diagnosis.** Historical EWY/MU probes (2026-05-27) observed different outcomes by structure, but do not establish a universal bearish-risk-reversal limitation or explain later failures in bullish reversals and call spreads. Preserve the actual broker code/text when present; otherwise report the unknown outcome. Never advise splitting legs or automatically retry a transmitted order whose acceptance remains unresolved. Order-scoped `399` (generic order message) and `2109` callbacks are retained as nonblocking `ib_warnings` entries containing `code` and `message` on acknowledged, rejected, and indeterminate results. Keep at most eight distinct messages, scrub credentials before truncating each to 512 characters, and exclude other request IDs and farm notifications. `ib_insync` does not add these warnings to `Trade.log`, and successful subprocess exit discards stderr; structured result retention is required. These diagnostics do not establish the cause of an unresolved order or change retry policy.

4. **Live testing without paper sandbox = orders fill.** When probing order placement against a live IBKR account (no paper-trading available in current setup), use limit prices ≥ 50% away from the market for SELL probes (or ≤ 50% for BUY probes) so they cannot reasonably fill before the cancel call lands. Better: place the order, immediately cancel, do NOT call `client.sleep()` between place and cancel. Even then, races happen — budget for accidental fills.

5. **IB Gateway will auto-restart under heavy subprocess load.** Hammering `place_order` / `qualify_contracts` from many fresh clients in rapid succession can trigger an IB Gateway 2FA-renewal cycle (~30s downtime + pool clients reset). Each probe should reuse a single `IBClient` connection across all test cases rather than connect-disconnect per case.

6. **The type is canonicalized before any guard.** `place_order` lowercases `type` and accepts only `stock`, `option`, `combo`, and `future`. Any other value returns an error whose message contains `unsupported order type` and does not open a broker client. A missing type stays a stock order. Matching the spelling exactly and building a stock for anything else transmits a combo the guards already bounded as a combo.

7. **A combo `limitPrice` is a SIGNED net price — negative = net credit.** Only single-leg orders are bounded to `> 0`; a BAG's limit carries the credit/debit sign (IB's own convention, and what the chain builder sends as `signedLimitPrice`). Zero is the only invalid combo price. A blanket `limitPrice <= 0` refusal at this funnel made every net-credit combo unplaceable even though `/api/orders/place` already allowed the sign (NVDA calendar spread, 2026-08-12). Tests: `test_ib_place_order_input_bounds.py::TestComboSignedLimitPrice`. A combo STP does not transmit `limitPrice` (`StopOrder` carries `stopPrice` only). The loss cap must not book that discarded field as credit (REL-328 / R-739).

8. **The Next place route fills in overnight for a stock limit.** `POST /api/orders/place` sets `overnight` when the caller omits both `overnight` and `includeOvernight`, the order is a stock limit with TIF DAY, and `isEquityOvernightEt` is true (20:00-03:50 ET, Sunday evening when Monday is a session day, Saturday morning when Friday was, and no full-closure holiday). An explicit true or false wins. `overnight` wins when both flags are present. A true flag on a stop, option, combo, future, or any TIF but DAY (GTC included) is refused before FastAPI. Direct `ib_place_order.py` and FastAPI `POST /orders/place` do not apply that clock: an omitted flag is not requested. This client has no `Order.includeOvernight` field, so a requested overnight stock limit is qualified on SMART and sent with contract exchange `IBEOS`, IB's overnight venue. Exchange `OVERNIGHT` is IB error 200 (no security definition) for every stock, and IBEOS refuses GTC with error 201 (verified by what-if on AAPL and ANTQ, 2026-12-10). Open orders on either string read as overnight. The tickets keep the box and TIF consistent: checking overnight selects DAY, choosing GTC clears the box. Tests: `web/tests/order-place-overnight.test.ts`.

FastAPI timeouts now match the script deadlines: `/orders/place` is 25s subprocess + 30s `radonFetch`.

---

## Operator Preferences Contract (`app_preferences.py`)

The profile Preferences tab (`/profile?tab=preferences`; `/preferences` redirects there) makes the order-limit caps and scanner worker counts
tunable at runtime. `order_limits.py` keeps its public functions but delegates
every lookup here. Rules that must not be relaxed:

1. **A stored value can never widen a cap.** Resolution is DB row > env var >
   code default, with one asymmetry that is the whole point: an env value
   outside the registry band is CLAMPED into it, a DB value outside the band is
   **DISCARDED** (falls through to env/default, `db_rejected: true`). The check
   lives on the READ path, not just the write path, so editing the Turso row
   directly cannot raise `RADON_MAX_ORDER_NOTIONAL` past its declared ceiling.
   Verified live 2026-08-11: a hand-written `99000000.0` row resolved to the
   250,000 default.
2. **The order path never does inline I/O.** `resolve()` / `get_*()` read a
   process-local snapshot and never block, never raise. A dead Turso resolves to
   env/default. The one blocking read is `refresh_snapshot()`.
3. **Background refresh is opt-in** (`enable_background_refresh(True)`, set only
   in the radon-api lifespan). `ib_place_order.py` is a fresh interpreter per
   order: it must resolve from the inherited environment overlay, never open a
   Turso socket it abandons at exit.
4. **`bootstrap()` runs in the FastAPI lifespan** and exports stored values into
   `os.environ`, which is what makes subprocesses inherit the operator's caps.
   Without it a restart silently reverts the placement funnel to env/defaults.
5. **Every mutation is audited before it is applied.** `set_value`/`clear_value`
   write `app_preference_events` FIRST; a failed audit write refuses the change.
   The actor is derived server-side from the authenticated principal in
   `routes/preferences.py:_actor`, never from the request body.
6. **Adding a key means proving something reads it.** The five keys dropped
   during review were consumed only by standalone systemd units with their own
   `EnvironmentFile`, which never inherit radon-api's environment — a control
   surface whose described effect is false is worse than no control.
   `test_app_preferences.py::TestRegistryIsHonest` pins this.

Migration `0046_app_preferences.sql`. Hard bands live in the registry and are
deliberately a small multiple of each default; widening one is a code change.

---

## Position Cache Refresh Contract (`ib_sync.py`)

`ib_insync.positions()` returns an in-memory cache. TWS push updates `pos.position` immediately but `pos.avgCost` lags while TWS recomputes VWAP server-side. `IBClient.get_positions()` calls the blocking `reqPositions()` (its normal return is the `positionEnd` marker; the pinned ib_insync 0.9.86 exposes no `positionEndEvent`, DS-2026-11-20-01) then waits for finite `avgCost` on every row (1s cap) BEFORE reading. Do not return on the first `positionEvent` — size can arrive before VWAP. Opt out via `get_positions(refresh=False)` for tight read loops. Try/except so gateway hiccups fall back to cache. Tests: `test_ib_client.py::TestPortfolioOperations`, `test_ib_event_waits.py`. Added 2026-05-20 (commit 5d10def); event wait 2026-08-22.

The close re-admission (REL-331 / R-742) does not treat a lapsed wait as a book. `read_broker_book` admits a close only when both `positionEnd` and `openOrderEnd` arrived. A resting BAG with no legs is unprovable. Other callers still receive the cache.

---

## Journal Lot-Matched Basis

`scripts/ib_sync.py:build_journal_basis_lookup` calls `compute_open_basis_and_net_qty_for_tickers`, and `fetch_positions` uses that lookup to override IB's drifting VWAP with the basis of the lot still open. Options are keyed `TICKER|YYYYMMDD|R|STRIKE` and prefer a persisted `open_basis` (`journal_rehydrate.py` since 4c85847), recomputing only for older rows and rows written by the real-time daemon. Stocks are keyed `TICKER|STK`, recompute the shares still open, and do not keep a persisted `open_basis` from a closed round trip. `compute_open_basis_for_ticker` is the option-only helper: it does not take `stock_tickers`.

Full convention (per-contract vs per-share `avg_cost`) lives in `web/CLAUDE.md` since the display layer is where the bug surfaces.

**Basis precedence (per leg), MOST → LEAST trusted:** (1) journal open basis (`fetch_positions`: options keyed by strike/right/expiry, stocks keyed `TICKER|STK` and reset when the lot goes flat) and same-session fills (`build_fill_basis`, stocks at multiplier 1, each lot includes its commission: buys add the fee, shorts subtract it so IB's `(mark - avgCost) * signed size` shows the fee as a loss). (2) **Same-side basis carry-forward** (`convert_to_portfolio_format` via `_basis_carry_key`): a partial close must NOT change the remaining per-unit basis, but IB drifts `pos.avgCost` on a reduce (folds the closed units' realised P&L into the residual VWAP) and assignment-originated stock (a short from an assigned call) has no journal opener. When a single-leg position is NOT larger than the prior snapshot on the SAME side AND the prior per-unit basis still differs from IB's avgCost, carry the prior basis forward. Size-not-increased + basis-differs makes it **sticky** — corrects the reduce and holds the pin across later unchanged syncs, never freezing an add/grow, a direction flip, or a position IB and the snapshot already agree on. A flat gap does not carry: the contract absent between two snapshots that held it, or fills that show a flat with a lot on both sides even when that flat closed before the previous snapshot. Size-independent key (new stock `structure` is `Stock`; older snapshots embed the share count and collapse to the same key). The 32-row lookback (`read_recent_portfolio_snapshots`) projects those keys in one statement. It does not ship marks, notes, account summary, or the risk report (PERF-086). (3) IB `pos.avgCost` (last resort). Invariant: a partial close (same direction, |qty| decreased) with no flat gap MUST NOT change remaining per-unit basis.

---

## Entry-Date Resolution Contract

Strict ordered fallback in `ib_sync.py:fetch_positions`, MOST → LEAST specific. Test: `scripts/tests/test_combo_entry_date.py`. Full rule in `web/CLAUDE.md` §Entry-Date Resolution — Python-side implementation must match the order documented there.

## Option close cache expiry (REL-021b / R-034)

The relay prunes expired contract closes at startup and on the first cache
access/write of each Eastern day, then persists the reduced cache. Today's
expiry remains available through the session. Late ticks cannot resurrect
expired keys; expiry comparison uses Eastern dates, not the host timezone.
The Eastern date for that comparison is formatted once per UTC minute.
Midnight Eastern is a UTC minute boundary in both standard and daylight time,
so the cached date cannot span two sessions. Quote timestamps are not taken
from this cache.

## Prior-close rollover (relay)

IB reports the prior close when a market-data line opens, not when the trading
day rolls. A line held across the rollover keeps the close from two sessions
back, which flips Day Chg and Today P&L (ANTQ 2026-12-16: 8.54 held, 7.67
actual). `scripts/lib/closeRollover.js` names the 04:05 and 09:25 ET
boundaries; the relay re-requests every line opened before the latest one on
its stale-check timer. Test: `web/tests/relay-close-rollover.test.ts`.

## Final broker halt admission (REL-304 / R-723)

`IBClient.place_order` and `modify_order` recheck the trading halt after caller
preflight and before wire admission. Corrupt halt state refuses both. Modification
refusal precedes field mutation; cancellation stays available during a halt.
All tests use temporary halt files and fake broker calls.

CI cross-tree contracts (REL-108 / R-315 / R-316): changes to the shared OG theme or CTA image admission run their offline Python acceptance modules even for web-only PRs. The brand tree also arms Python because the export theme acceptance reads the maintained accessibility kit. The newsfeed posts route SQL budget (`scripts/tests/test_newsfeed_posts_feedback_vm_budget.py`) runs on a web-only edit of `web/app/api/newsfeed/posts/route.ts` (PERF-089). Keep `scripts/ci/path_filter.py` and its tree-derived routing tests in sync when adding cross-tree readers.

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
