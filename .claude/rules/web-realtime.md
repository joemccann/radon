---
paths:
  - "web/lib/{usePrices,pricesProtocol,useAutoSyncOnStale,autoSyncClaim,accountPollBudget,usePortfolio,useOrders,boundedShutdown,realtimeSocketAuth,reconnectStrategy}.ts"
  - "web/lib/{RealtimePricesContext,RealtimeAuthContext}.tsx"
  - "web/lib/book/**"
  - "web/instrumentation.ts"
  - "web/components/{WorkspaceShell,TickerDetailContent,Providers}.tsx"
  - "web/components/ticker-detail/*Book*"
  - "web/app/api/{portfolio,orders}/route.ts"
  - "scripts/ib_realtime_server.js"
  - "scripts/ib_tick_handler.js"
  - "scripts/lib/**"
---

# Live data: sockets, depth, sync and shutdown

Moved from `web/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `web/`.

## WebSocket State (`usePrices.ts`)

**Ownership (2026-09-01): the ONE `usePrices` instance lives in `RealtimePricesProvider` (`lib/RealtimePricesContext.tsx`, mounted in root `Providers`) — never in the per-page `WorkspaceShell`.** App Router remounts pages on every navigation, so a shell-owned socket died on each route change: close → fresh ws-ticket → reconnect → full resubscribe → snapshot resync (the mobile "every page change lags" bug). Shells publish their desired set via `publishSubscriptions`: content-diffed (publishers hand fresh array identities every render; identity-diffing loops provider setState → consumer re-render), last-write-wins, deliberately NO effect cleanup (a page swap must never empty the set mid-swap). Growth applies immediately; shrinks commit after a 5s linger (`SUBSCRIPTION_SHRINK_LINGER_MS`) so a remounting shell whose portfolio/orders are still re-resolving can't unsubscribe held symbols and resync them a second later; depth subjects pass through exactly (scarce ~3-ticket relay resource). `TickerSearch` connects on first focus, not on mount, for the same reason (the Header remounts per page and stays mounted-but-hidden on mobile). Ownership pin: `tests/realtime-socket-ownership-contract.test.ts`; behavior: `tests/realtime-prices-navigation-persistence.test.tsx`, `tests/ticker-search-lazy-connect.test.tsx`.

State machine: `idle → connecting → open → closed`. `connStateRef` prevents duplicate connects; `socketGenRef` ignores stale events. Subscription diffs and bounded reconnect backoff belong to `usePrices.ts`. Relay recovery and mode-specific Gateway restart delegation are owned by [Gateway recovery](../../docs/ib-gateway-recovery.md#relay-recovery).

## L2 Order Book (depth-of-book) — `BookTab`

Depth montage / ladder + Time & Sales in the ticker Book tab. Plan + full design: `tasks/archive/l2-orderbook-implementation-plan.md`.

- **Feature flag.** Gated end-to-end on `RADON_DEPTH_ENABLED` (relay reads `process.env`). OFF (default) → relay opens NO `reqMktDepth` tickets, registers no depth handlers, stays on delayed-frozen (`reqMarketDataType(4)`); the UI shows the existing `<L1OrderBook>`. ON → relay flips the connection to realtime (`reqMarketDataType(1)`) — depth + tick-by-tick require realtime. A dedicated realtime depth client is the production follow-up; today the shared relay connection flips while depth is active.
- **IB lib.** The relay uses **`@stoqey/ib`** (migrated from the dead `ib@0.2.9`) — events via the `EventName` enum, contracts as plain object literals, `error` is positional `(error, code, reqId)` with a `reqId>=0` guard. `reqMktDepth(id, contract, numRows, isSmartDepth)`: `isSmartDepth=true` equity/option (SMART-aggregated montage, `marketMaker`=exchange), `false` futures (`updateMktDepth`, no MM → price-level ladder). **Depth ticket budget ~3 concurrent** → relay enforces a cap + LRU recycle keyed to the focused symbol.
- **Entitlements (confirmed live).** Account is realtime-entitled with L2 depth on NASDAQ/BATS/ARCA/BEX/NYSE/IEX. Error `10089` (no depth entitlement) → relay cancels the ticket + emits `depth-unavailable`, UI degrades to L1; never latches a fault.
- **Per-instrument context fields are subject-owned.** `depthSymbols`, `depthFutureExpiry`, and `focusedBookKey` are written by the SUBJECT (`TickerDetailContent`, `FuturesOrderForm`): the effect that publishes a value publishes the empty value in its cleanup, keyed on ticker. `setActiveTicker` must never reset them on a ticker change: React runs child passive effects before the parent's, so a reset inside the shell's ticker-sync lands AFTER the new subject's publish and wins — `usePrices` never sent `subscribe-depth` and client-side navigation degraded to a single-row "L1 BBO" book with an empty tape while a hard load looked fine (2026-08-24). The `!ticker` branch (leaving detail) may still clear everything. Tests: `ticker-detail-context-depth-symbols-race.test.tsx`, `ticker-detail-content-focused-book-key-clears.test.tsx`.
- **WS protocol.** `subscribe-depth` / `unsubscribe-depth` take a **single** symbol — scarce resource, only the focused subject subscribes (distinct from the array `subscribe`). Types + message shapes live in `pricesProtocol.ts`; pure derivations in `web/lib/book/depthDerivations.ts`.
- **A crossed SMART stock book is a stale session, not a market (2026-11-11).** IB keeps a closed session's frozen book in SMART depth: overnight, ARCA's regular-session levels sit beside live IBEOS/OVERNIGHT quotes; before the open, stale IBEOS rows can sit beside live lit venues. Asks sort ascending, so 40 stale asks below the live price fill the whole row budget (NVDA: ask 158.80 under bid 163.14, no IBEOS asks at all). `liveStockBook` keeps the uncrossed session that agrees with L1, seeds a crowded-out side from L1, else shows L1 alone. BookTab feeds that one book to the montage, head and microstructure strip; `deriveBookHeader` reads it too. Never derive book stats from the raw composite. Tests: `book-overnight-stale-venues.test.tsx`.
- **Verification.** Depth rows + the tape only populate during **market hours (RTH)** — empty off-hours is correct, not a bug. A populated ladder needs an RTH chrome-cdp check. Phase 1 ships an empty `Trade[]` tape; the dedicated tape feed is Phase 3.

## Bounded shutdown (`instrumentation.ts` → `lib/boundedShutdown.ts`)

Next's own SIGTERM handler runs `server.close()`, which waits for every open
connection; in RTH those include `radonFetch` calls with 130 s timeouts against
a FastAPI the deploy has already stopped, so `radon-nextjs` sat in
`final-sigterm` until systemd's 90 s SIGKILL while the deploy waits 60 s
(three rollbacks on 2026-08-24). `installBoundedShutdown()` lets Next's
cleanup run and force-exits after `SHUTDOWN_GRACE_MS` (10 s). Never raise the
grace above the deploy's `STATE_WAIT_SECONDS`. Test: `tests/bounded-shutdown.test.ts`.

## Auto-sync is per-user rate-limited; tabs must not race it

`POST /api/portfolio` (`portfolio-sync`) and `POST /api/orders` (`orders-refresh`)
are limited to 4/min **per user** (`lib/routeAccess.ts`), shared by every tab
and device. `useAutoSyncOnStale` therefore takes its cooldown through
`lib/autoSyncClaim.ts` under a Web Lock (`navigator.locks`, one holder per
origin) so the read-then-write is atomic across tabs; without locks it degrades
to the synchronous claim. A 429 on the sync POST is **coalescence** (a sibling
already synced this window): `usePortfolio.doSync` / `useOrders.triggerSync`
keep the snapshot and never put the body text into `error`; the GET poll is
not backed off by a POST 429 (separate `portfolio:route` bucket). A 429 on the
cached GET honours `Retry-After` and keeps the snapshot on screen; only a cold
tab with nothing to show reports it (2026-08-24: 963 "Too Many Requests"
banners from five aligned tabs).
While the equity session is `MarketState.OPEN`, `WorkspaceShell` polls cached
portfolio and orders GETs every 2 seconds. Extended and closed sessions stay
on the hook default of 30 seconds. An unchanged poll body keeps the portfolio
and orders object identity (PERF-096, PERF-097). A changed body, a new or
cleared warning, a manual sync, and an order-action update still apply. `GET /api/portfolio` admits 2000 requests
per 60 seconds on `portfolio:route`. One open tab at that pace stays inside
that budget. `GET /api/orders` is not on that bucket. A failed portfolio read
retries on the 30-second hook constant and does not keep the 2-second pace.
A failed orders read waits the hook constant times 2 to the failure streak
after the streak increments, so the first failure waits 60 seconds, and the
wait caps at 5 minutes. It does not adopt the 2-second interval.
Tests: `tests/auto-sync-claim.test.ts`, `tests/use-portfolio-sync-429.test.ts`,
`tests/use-orders-sync-429.test.ts`.

## Requested market-data health (NF-3 / REL-318)

Relay status carries `market_data_degraded` independently of `ib_connected`.
The relay derives it from the same requested L1 subjects and 45s freshness
window as its stale-data owner; off-hours and zero demand remain idle.
Connected degradation/recovery edges are broadcast on the existing 5s status
cadence. Both browser socket owners consume it: telemetry reads degraded,
and every order owner requires relay, broker and non-degraded market data
before its existing quote-age and risk gates. Missing fields support older
relays during rolling updates; no instantaneous individual-farm verdict is
claimed. Do not add another recovery action or relax the quote-age gate.
