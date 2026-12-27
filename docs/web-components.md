# Web components and runtime

Component notes, runtime behaviour and incident history for the Next.js app. The binding
rules are in [`web/CLAUDE.md`](../web/CLAUDE.md); this file holds the detail behind them.
A feature with its own spec is listed here only as a link.

## Components

| Component | Owner |
|---|---|
| VOL CONE | [VOL CONE spec](indicators/vol-cone.md#ui) |
| Newsfeed lightbox and PDF export | [Article reader](newsfeed-article-reader.md#web-implementation-notes) |
| Cash Flows on `/orders` | [Flex transfers runbook](ib-flex-transfers-runbook.md#cash-flows-panel-on-orders) |
| VCG, LEAP and CRI signal thresholds | [Strategies](strategies.md) |
| Order tickets | [Order risk](order-risk.md) |

### VCG

Files: `useVcg.ts`, `vcg_scan.py`, `data/vcg.json`

RO: VIX>28 + VCG>2.5. EDR: VIX>25 + VCG 2.0–2.5. BOUNCE: VCG<-3.5. VVIX = amplifier, not gate. `POST /vcg/{scan,share}`; scan admission via `SCAN_GATES` (120s cooldown serves cache, 60s failure backoff returns 429). Autonomous 5-min via `radon-vcg-refresh.timer`. 15min banner window.

### GEX

Files: `useGex.ts`, `gex_scan.py`, `data/gex.json`

UW: `call_gex` positive, `put_gex` negative, `net = call_gex + put_gex` (no negation). Levels: GEX Flip, Max Magnet, Max Accelerator, Put/Call Wall. Bias: BULL/CAUTIOUS_BULL/NEUTRAL/CAUTIOUS_BEAR/BEAR.

### RV Ratio

Context: `/options/rv-ratio`

Files: `useRvRatio.ts`, `rv_ratio_scan.py`, Turso `rv_ratio_snapshots`

Per-asset 252-session realized vol ÷ SPY with ±1σ band + divergence regime (`in_band/elevated/decoupled/compressed`). GET is Turso-first (`dbFirstRead`); a missing/stale snapshot fires exactly ONE synchronous scan POST (600s FastAPI cooldown, no polling). Freshness is session-relative to the **last COMPLETED ET session** (`lastCompletedSessionDate`, 16:00 ET boundary) — intraday, yesterday's close is current; never mark a snapshot stale for lacking today's in-progress candle. Plan: `tasks/archive/rv-ratio-indicator-plan.md`.

### CRI and Regime

Files: `criStaleness.ts`, `regime` route triggers `cri_scan.py`

Stale if `data.date != today` OR (market_open AND mtime>60s). CRI `history` carries ~251 days; chart slices for display; statistical windows are explicit constants.

### Regime share cards

Files: `regimeShareReading.ts`, `ShareReportModal` `shareBody`, `scripts/api/regime_share.py`

Share to X posts the live CRI the page shows (`{live}`); FastAPI validates it and `generate_regime_share.py --live-overlay` lays it over the scan snapshot. No live reading = snapshot cards.

### Regime market-closed

Files: `RegimePanel`

Use `data.{vix,vvix,spy}` only. `activeCorr = data.cor1m`. `liveCri / intradayRvol = null`. Don't update VIX/VVIX timestamps. COR1M = DAILY.

### Regime day-change

Files: `.regime-strip-day-chg`

VIX/VVIX/SPY: WS `last` vs the previous SESSION close, resolved by `resolvePreviousSessionClose()` off `data.history` and anchored to `lastCompletedSessionDate()`; the WS `close` is the fallback only when the payload has no history. Never `data.{vix,vvix,spy}` — that is the scan-time SPOT, and using it rendered VIX -11.35% on a +1.65% day (2026-08-28). A history too old to reach the session yields no baseline (R-200). RVOL: `intradayRvol - data.realized_vol`. COR1M: `data.cor1m_5d_change`. Arrow right of change via `display: flex; gap: 4px`.

### Regime history

Files: `CriHistoryChart.tsx`

20 sessions, 440px, dual axis: VIX + VVIX left, RVOL + COR1M right. A new series, formatter, or guide-line identity does not rebuild the SVG when plotted values are unchanged (PERF-091). A changed value still rebuilds.

### CRI spread zoom

Files: `RegimeRelationshipView.tsx`, `regimeRelationships.ts`

"Correlation Risk Premium" on `/regime/cri`: presets (`1M/3M/6M/1Y/All`, default `1Y`) + brush minimap (hand-built pointer events, no `d3.brushX`). `Z_SCORE_WINDOW=20` scoped to full history, not visible slice. Brand tokens, 4px radius.

### Options chain sticky header

Files: `OptionsChainTab.tsx`

Three required CSS rules: `background: var(--bg-panel-raised)` on `.chain-header`+`.chain-side-label`; `position: sticky; top: 0`/`top: 24px`; `.chain-grid thead { position: relative; z-index: 10 }`. `prefillLabelForSource` maps `src`: `vol-cone` -> `PREFILLED FROM VOL CONE`, `leap` -> `PREFILLED FROM LEAP SCAN`, `theta`/`theta-harvester` -> `PREFILLED FROM THETA HARVESTER`, anything else -> `PREFILLED FROM LINK`. The neutral fallback is deliberate (R-414): the old default attributed an ABSENT or misspelled `src` to Theta Harvester, so a hand-edited or shared `?legs=` URL carried a scanner verdict no scanner produced - `thetaOrderHref` therefore now emits `src=theta` to keep its own label. The label only renders when the URL also carries `legs`, so the ticker-level scanner links (`src=flow|discover|strength|garch`) never reach it - those payloads name no contract, so they open the chain ladder with an empty ticket.

### Column visibility

Files: `useColumnVisibility(tableId, defaults)`

`localStorage` keyed `radon:columns:<tableId>`. Buckets: `positions-{defined,undefined,equity}`, `orders-open`, `options-chain`. `<ColumnsToggle />` left of filter input. Chain columns live in `lib/chainColumns.ts` (one map, puts mirrored, Bid→Mid→Ask kept in reading order); entries with `group` get All/None; `floating` pins the menu `position: fixed` because the cockpit toolbar scrolls horizontally. Greeks, IV, bid/ask IV, model price come from the relay's `applyOptionComputation` (`scripts/ib_tick_handler.js`); rho is Black-Scholes (`bsRho`) since IB publishes none.

### Fill toasts

Files: `lib/fillToasts.ts` (pure), `lib/useFillToasts.ts`, mounted in `WorkspaceShell`

Toasts are COALESCED per order via `upsertToast` (one running toast per order group, message updated in place — not one toast per execution); the `onNewFills` callback wired in `WorkspaceShell` to `portfolioSyncNow` is a load-bearing seam — removing it leaves the portfolio stale after a fill (88dd94ab, aad3e06b; tests `use-toast-upsert.test.tsx`, `fill-driven-portfolio-refresh.test.tsx`). Dedupe key strips IB execId correction suffix; first payload of a browser session primes silently (no load storm); seen set persists to sessionStorage; route-nav remounts restore the baseline and DIFF their first payload so mid-navigation fills still toast. Demo suppressed. sessionStorage access is SecurityError-safe. Tests: `fill-toasts*.test.*`.

### Company tab short stats

Context: 2026-07-21

Files: `CompanyTab.tsx`, `useShortAvailability` (60s module TTL cache), `app/api/ticker/info/route.ts`

Three KEY STATISTICS cells: Shortable Shares (IB tick 89) + Borrow Fee (UW fee_rate) via `/api/short-availability` (probe gated on Info deck open, never for indexes); Public Float from UW `shorts/{t}/interest-float/v2` folded into the info-route cache with `short_float_checked_at` (24h recheck; structurally-empty tickers don't refetch per HIT). Missing data renders "---". ETFs keep borrow cells, drop float; indexes get none.

### Margin warning toast

Files: `marginWarning.ts`, `WorkspaceShell.tsx`

Stage 1 — threshold-derived from `portfolio.account_summary`. Persistent toast, fires only on transition to worse rank.

### Dashboard

Context: overhauled 2026-08-09 from the Claude Design mock

Files: `dashboard/DashboardSurface.tsx` + sibling components; lib `clearOverview.ts`

**KPI strip + 1.2fr/1fr grid.** Strip: Net Liq / Today P&L / Buying Power (bar = available_funds/EWL) / Margin Used (maint/NLV, tone via `assessMargin`). Left: `DashboardNewsFeed` (paginated list, tag bar, lightbox, bookmarks) on ALL viewports — sticky with internal scroll (static/unclamped ≤1280px and on mobile shell). A FeedPanel featured-story variant shipped and was reverted same-day (operator prefers the plain list). Right: `ScannerHero` theta/vol-cone pill tabs (theta is kept fresh by `radon-signals-refresh.timer` — 15min during ET trading hours — and the cone by `radon-vol-cone{,-intraday}.timer`; `formatScanSample` dates any sample not from today so a stale scan can't read as fresh; only active tab polls; other scans on `/scanner`; the cone tab lists `hits` only — cheap wings / cheap ATM — with the score bar filled from `coneFillPct` so the p10 floor reads full, and the expiry track is `minmax(0,108px)` — the shrink absorber, or WING %ILE/REGIME overflow the panel) above the quadrants: `CatalystsQuadrant` (category groups in operator order ECONOMIC DATA / EARNINGS / FDA / remainder, with progressive disclosure: only the leading category opens, headers toggle, a category past 6 rows previews behind SHOW ALL and then scrolls inside a 320px box; held tickers survive at any distance, lead their category and carry a HELD flag) and `EngineStatePanel` (CRI · MARKOV · VCG · GEX, real payload-derived readings; missing data = `P ---`, never fault). Section ids `feed/signals/catalysts/engine`; DashboardSurface takes `marketState`, orders prop removed.

### LEAP tab

Context: in OpportunitiesCard

Files: `scripts/leap_scanner_uw.py --json`, `data/leap.json`, `app/api/leap/route.ts`, `useLeap.ts`

GET-only route reads Turso `scan_snapshots` (service `leap-scan`); `POST /api/leap/scan` triggers the script via FastAPI (600s cooldown); output mirrored to `reports/leap-scan-uw.json` too. `radon-leap.timer` fires Mon-Fri 14:00 UTC.

### LLM Token Index

Context: on `/regime/llm`

Files: `scripts/llm_token_index.py`, `useLlmTokenIndex.ts`, `radon-llm-index.{service,timer}`

Artificial Analysis API pull once daily 06:30 UTC (basket + blend weights live in the script). Missing models skip. Normalised to 1.0 on first persisted UTC date. 25h service-health window.

### Mobile shell

Context: PWA, 393×852

Files: `useViewport.ts`, `components/mobile/`, `PwaRegister.tsx`, `public/{manifest.webmanifest,sw.js}`

`useViewport()` (≤640 / 641-1023 / ≥1024) drives `<MobileShell>` from `WorkspaceShell` when `isMobile && hasMounted`. Sets `body[data-mobile="true"]`. Manifest standalone, Clear dark theme #101714. Hand-written SW is network-first with offline fallback (`sw-decisions.js` allowlist); `/ws`, `/health`, `/_next/data`, non-GET and non-allowlisted `/api` stay untouched.

### Mobile variants

Files: `mobile/Mobile*.tsx` list/ticket components

Branched via `isMobile && hasMounted`. All P&L/combo math reused. Chain ladder 2-col, tap → BottomSheet detail with Greeks. Pending strip → `MobileOrderTicket` posts `/api/orders/place` with same body shape.

### Mobile tests

Files: `tests/{use-viewport,mobile-bottom-sheet}.test.*`; `e2e/mobile-*.spec.ts` (393×852)

`PLAYWRIGHT_PORT=3033 npx playwright test --project=mobile`. E2E stubs API + skips WS prices.

### ETF Company tab filter

**ETF Company tab filter** — `CompanyTab.tsx` hides equity-only stats (Market Cap, P/E, EPS, Next Earnings) when `uw_info.issue_type` matches `ETF|ETN|FUND|MUTUAL|REIT`. Drops Div Yield too for `INDEX|IDX`. Short stats scoping (2026-07-21): Shortable Shares + Borrow Fee render for stocks AND funds (real borrow markets), Public Float is equities-only, indexes get none and never fire the IB probe.

### P&L share timing

`orders/stockEntryTime.ts` matches stock executions by broker conId, consuming earlier closes before pairing the target close with opening lots. Fully matched history supplies the earliest consumed timestamp independently of existing price/P&L math. Missing identity/history remains unknown. `/api/share/pnl` derives duration from timestamps, preserves timestamp-only rows, and labels Pacific time with its actual PST/PDT offset; same-day date-only entries never invent intraday duration. Regression: `share-pnl-stock-timing.test.ts`, `share-pnl-timing-render.test.ts`, and the pictured TQQQ case in `mobile-executed-journal.spec.ts`.

## Snapshot reads and offline fallback

API routes do not read snapshot state from `data/`. Sources of truth are Turso and IB. Snapshot routes read through `dbFirstRead` (`lib/dbFirstRead.ts`): a valid, non-degraded DB row is served and remembered under its `label`; a failed, timed-out, absent, future-dated or degraded read serves the last good entry (`source: "memory"`). `fresh` is always computed from the served read's own timestamp, so memory keeps a panel rendering through an outage and never makes dead data look current. A per-ticker read must put the ticker in its `label`. The key also carries the demo scope and DB URL, so a demo-scoped caller never receives memory stored for the operator. Memory starts empty on restart: that outage serves the route's missing state, never disk. Python keeps writing the JSON files for Python readers. Contract and reasoned allowlist: `tests/api-routes-no-disk-snapshot-contract.test.ts`.

`GET /api/ticker/news` tries Unusual Whales first. The Yahoo fallback is one search GET. The chart host does not carry headlines and is not called (PERF-085). Budget: `tests/ticker-news-yahoo-budget.test.ts`.

### Offline service worker

**Offline-fallback exception (SW only, shipped 2026-07-22).** The service worker intercepts HTML navigations plus an allowlisted `/api` GET set NETWORK-FIRST. Cache Storage (a separate store from the HTTP cache the contract targets) is written on ok responses with real payloads and read ONLY when `fetch()` rejects (network failure) — never on `res.ok === false`, never as a race/timeout. Offline-served responses carry `X-Radon-Offline: 1` + `X-Radon-Cached-At`. Online behavior is byte-identical; `force-dynamic` + `no-store` remain mandatory and untouched. Decision logic lives in `web/public/sw-decisions.js`, pinned by `web/tests/sw-decisions.test.ts` + `web/tests/sw-smoke.test.ts`. Details that bite:

- Degraded 200s never enter the cache: `missing: true` bodies and per-route `API_BODY_VALIDATORS` (scanner needs `scan_time`, ticker-info needs non-empty `uw_info`) protect last-known-good from being overwritten by a 200-shaped failure.
- Cache schema version is folded into the pages/api cache NAMES (`radon-{pages,api}-<SW_VERSION>`); bump `SW_VERSION` in `sw-decisions.js` to invalidate. `radon-static-v1` is deliberately unversioned (cached offline HTML must keep finding its old hashed chunks) and bounded by `MAX_STATIC_ENTRIES` with the precache protected.
- Sign-out purges pages+api caches: `SignOutCachePurge` (mounted in `Providers`, needs Clerk context) posts `radon-clear-caches`.
- UX: `OfflineBanner` in WorkspaceShell ("OFFLINE · showing last known data · as of HH:MM:SS"); pure reducer in `lib/offline/offlineStatus.ts` — navigator events AND SW offline-served responses share a 2s enter debounce, 2 fetch failures in 45s trip, any success clears instantly. While offline: degraded banner suppressed (`deriveLiveDataError`), sidebar reads OFFLINE (not RELAY OFFLINE), mobile chip OFF. Hooks emit signals via `lib/offline/offlineSignals.ts` — HTTP 4xx/5xx are NOT offline signals (server reachable = online).
- Harness rule: settle every dispatched SW handler in tests — an un-awaited handler promise becomes an unhandled rejection that fails CI with all tests green (2026-07-22 repro).

## Assistant catalog

Every `web/app/api/**/route.ts(x)` must `export const radonCapability` (`read` | `read.spawn` | `mutate.workspace` | `mutate.trading` | `admin` | `internal`, or a method map of those). Unclassified routes fail `web/tests/assistant-catalog-pin.test.ts`. New GET indicator routes are usually `"read"`. Chat `list_apis` / `call_api` are derived from those pins plus `scripts/api/assistant_catalog.py` (freshness: `web/tests/assistant-catalog-freshness.test.ts`). Do not add a third handwritten catalog. FastAPI twins (example: `/api/streaks` vs `/streaks/{ticker}`) are advertised as the FastAPI path. Next-only routes need a static loader in `web/lib/assistant/nextLoaders.ts`. A callable pin (`read` / `read.spawn` / `mutate.workspace`) auto-exposes the route to chat `call_api`: the only exclusion is `DENY_PREFIXES` in `web/lib/assistant/catalogBuild.ts`, and FastAPI `mutate.workspace` pins are operator-gated automatically (`isOperatorOnly`). Pin `internal`, `admin`, or `mutate.trading` when chat must never call the route.

## Auth detail

- **Middleware** at `web/middleware.ts` enforces Clerk JWT. Clerk is enforced on localhost too. `RADON_AUTHLESS_TEST=1` for Playwright — but never on a live-Clerk deployment: `assertAuthlessTestFlagAbsentInProduction` (R-666) throws at middleware module load when the flag is set alongside a `pk_live_` Clerk key, failing the deploy at boot.
- **Clerk Frontend API proxy stays off.** `@clerk/nextjs` turns `frontendApiProxy` on by itself when the request host ends with `.vercel.app` and the key is live. This instance rejects those hosts, so middleware passes `frontendApiProxy: { enabled: false }`. Leaving the default on answers `/__clerk/*` with 400 `host_invalid` and breaks sign-in on the demo Vercel host. Pin: `web/tests/clerk-vercel-auto-proxy.test.ts`.
- **Mutating `/api` calls must be same-origin.** `web/middleware.ts` calls `sameOriginMutationResponse` before the session gate, and `requireRouteAccess` calls `decideSameOriginMutation` (`web/lib/sameOrigin.ts`). A browser mutation is accepted only when `Sec-Fetch-Site` is `same-origin`. `none` is rejected. When that header is absent, `Origin` has to match the allowlist in that module. A headerless caller is refused unless the function exempts it. Pin: `web/tests/same-origin-mutation.test.ts`.
- **WebSocket auth** via `scripts/api/ws_ticket.py` (30s TTL).
- **Auth-exempt at FastAPI** (also reachable from Next.js): `/health`, `/ws-ticket/validate`, `/demo/trial-expiry`, all `*/share` routes. (`/docs` + `/openapi.json` are trusted-local only since the 2026-06-28 audit — public callers get 401.)
- **Public `*/share/content` routes serve ONLY `tweet-<type>-<date>[-card-N].html` from directly inside `data/share_cards/`** (validator `web/lib/shareReportPath.ts`; writer dir `scripts/utils/share_cards.py`, the one checkout path both app containers can write). They are unauthenticated (link-preview exemption). Serving from `reports/` leaked portfolio/eval reports. Never widen to arbitrary paths.
- The middleware runs in Edge runtime — no `node:*` imports. Vitest passes in Node and won't catch it. See `feedback_middleware_edge_runtime.md` for the regression that pulled `node:crypto` in and crashed production with "Native module not found".
- **MFA is operator-scoped, not instance-wide** (see root `CLAUDE.md` § Credentials) — Clerk policy is "available/optional"; the operator account has TOTP enrolled so Clerk challenges it on every sign-in, while demo users sign in with the first factor only. Clerk enforces this server-side before minting a session JWT, so middleware (`userId` gate) and FastAPI Bearer auth need no MFA-specific code. Do NOT flip the policy to "required for all users".

## Theme system

- **Selected web design (2026-09-05): A / Clear.** The user explicitly replaced the prior web visual constraints. `DESIGN_MEMORY.md`, `app/globals.css` and `app/clear.css` define the white/evergreen system, quiet dark counterpart, horizontal desktop navigation, four-destination mobile navigation, Inter hierarchy, 12px metadata floor and restrained 6/8/10px corners. Existing trading, authentication and realtime invariants are unchanged. The dashboard is account-first with a risk/research rail; all previous market-intelligence sections and visibility controls remain below. This rule supersedes older visual/dashboard descriptions above, not functional contracts.

- **Single source of truth:** `web/lib/ThemeContext.tsx` (`useTheme()`). Never duplicate theme state.
- **Pre-paint bootstrap:** `ThemeBootstrap.tsx` mounts in `<head>` and synchronously sets `data-theme` on `<html>` from `localStorage.theme` or `prefers-color-scheme` BEFORE React hydrates. Eliminates FOWT.
- **SSR theme pinned to `"dark"`** in `ThemeContext.tsx:SSR_THEME`. Provider's initial `useState` MUST return this constant — never read localStorage/matchMedia/`data-theme` during first render, or React #418 hydration mismatch fires for every light-theme user. Post-mount `useEffect` reconciles via `readClientTheme()`. Commit 68c6e57 + `tests/theme-provider-hydration.test.tsx`.
- **Brand tokens via `color-mix(in srgb, var(--token) X%, transparent)`** — never bake raw `rgba(R,G,B,α)`. Raw rgba doesn't shift between light/dark CSS vars; `color-mix` does. Tailwind `green-500`/`red-500` are NOT brand — replace with `var(--positive)`/`var(--negative)`.
- **`<meta name="theme-color">` owned by Next.js viewport metadata** — declare light/dark variants via `viewport.themeColor`. Do NOT mutate from client code.
- **`<head>` and `data-theme`** — root layout sets `suppressHydrationWarning` on `<html>`; `ThemeBootstrap` paints the attribute. Do not hardcode `data-theme="dark"` in JSX.
- **IB Gateway status display** — `IBStatusContext.displayStatus`: `connected | awaiting_2fa | unhealthy | unreachable | ib_offline | relay_offline`, derived from WS-relay + `/api/admin/health` (15s poll). Sidebar footer + MobileAppBar chip both read this. Amber `.status-dot-warn` for `awaiting_2fa`.

## Realtime socket ownership

**Ownership (2026-09-01): the ONE `usePrices` instance lives in `RealtimePricesProvider` (`lib/RealtimePricesContext.tsx`, mounted in root `Providers`) — never in the per-page `WorkspaceShell`.** App Router remounts pages on every navigation, so a shell-owned socket died on each route change: close → fresh ws-ticket → reconnect → full resubscribe → snapshot resync (the mobile "every page change lags" bug). Shells publish their desired set via `publishSubscriptions`: content-diffed (publishers hand fresh array identities every render; identity-diffing loops provider setState → consumer re-render), last-write-wins, deliberately NO effect cleanup (a page swap must never empty the set mid-swap). Growth applies immediately; shrinks commit after a 5s linger (`SUBSCRIPTION_SHRINK_LINGER_MS`) so a remounting shell whose portfolio/orders are still re-resolving can't unsubscribe held symbols and resync them a second later; depth subjects pass through exactly (scarce ~3-ticket relay resource). `TickerSearch` connects on first focus, not on mount, for the same reason (the Header remounts per page and stays mounted-but-hidden on mobile). Ownership pin: `tests/realtime-socket-ownership-contract.test.ts`; behavior: `tests/realtime-prices-navigation-persistence.test.tsx`, `tests/ticker-search-lazy-connect.test.tsx`.

State machine: `idle → connecting → open → closed`. `connStateRef` prevents duplicate connects; `socketGenRef` ignores stale events. Subscription diffs and bounded reconnect backoff belong to `usePrices.ts`. Relay recovery and mode-specific Gateway restart delegation are owned by [Gateway recovery](ib-gateway-recovery.md#relay-recovery).

## L2 order book

Depth montage / ladder + Time & Sales in the ticker Book tab. Plan + full design: `tasks/archive/l2-orderbook-implementation-plan.md`.

- **Feature flag.** Gated end-to-end on `RADON_DEPTH_ENABLED` (relay reads `process.env`). OFF (default) → relay opens NO `reqMktDepth` tickets, registers no depth handlers, stays on delayed-frozen (`reqMarketDataType(4)`); the UI shows the existing `<L1OrderBook>`. ON → relay flips the connection to realtime (`reqMarketDataType(1)`) — depth + tick-by-tick require realtime. A dedicated realtime depth client is the production follow-up; today the shared relay connection flips while depth is active.
- **IB lib.** The relay uses **`@stoqey/ib`** (migrated from the dead `ib@0.2.9`) — events via the `EventName` enum, contracts as plain object literals, `error` is positional `(error, code, reqId)` with a `reqId>=0` guard. `reqMktDepth(id, contract, numRows, isSmartDepth)`: `isSmartDepth=true` equity/option (SMART-aggregated montage, `marketMaker`=exchange), `false` futures (`updateMktDepth`, no MM → price-level ladder). **Depth ticket budget ~3 concurrent** → relay enforces a cap + LRU recycle keyed to the focused symbol.
- **Entitlements (confirmed live).** Account is realtime-entitled with L2 depth on NASDAQ/BATS/ARCA/BEX/NYSE/IEX. Error `10089` (no depth entitlement) → relay cancels the ticket + emits `depth-unavailable`, UI degrades to L1; never latches a fault.
- **Per-instrument context fields are subject-owned.** `depthSymbols`, `depthFutureExpiry`, and `focusedBookKey` are written by the SUBJECT (`TickerDetailContent`, `FuturesOrderForm`): the effect that publishes a value publishes the empty value in its cleanup, keyed on ticker. `setActiveTicker` must never reset them on a ticker change: React runs child passive effects before the parent's, so a reset inside the shell's ticker-sync lands AFTER the new subject's publish and wins — `usePrices` never sent `subscribe-depth` and client-side navigation degraded to a single-row "L1 BBO" book with an empty tape while a hard load looked fine (2026-08-24). The `!ticker` branch (leaving detail) may still clear everything. Tests: `ticker-detail-context-depth-symbols-race.test.tsx`, `ticker-detail-content-focused-book-key-clears.test.tsx`.
- **WS protocol.** `subscribe-depth` / `unsubscribe-depth` take a **single** symbol — scarce resource, only the focused subject subscribes (distinct from the array `subscribe`). Types + message shapes live in `pricesProtocol.ts`; pure derivations in `web/lib/book/depthDerivations.ts`.
- **A crossed SMART stock book is a stale session, not a market (2026-11-11).** IB keeps a closed session's frozen book in SMART depth: overnight, ARCA's regular-session levels sit beside live IBEOS/OVERNIGHT quotes; before the open, stale IBEOS rows can sit beside live lit venues. Asks sort ascending, so 40 stale asks below the live price fill the whole row budget (NVDA: ask 158.80 under bid 163.14, no IBEOS asks at all). `liveStockBook` keeps the uncrossed session that agrees with L1, seeds a crowded-out side from L1, else shows L1 alone. BookTab feeds that one book to the montage, head and microstructure strip; `deriveBookHeader` reads it too. Never derive book stats from the raw composite. Tests: `book-overnight-stale-venues.test.tsx`.
- **Verification.** Depth rows + the tape only populate during **market hours (RTH)** — empty off-hours is correct, not a bug. A populated ladder needs an RTH chrome-cdp check. Phase 1 ships an empty `Trade[]` tape; the dedicated tape feed is Phase 3.

## Bounded shutdown

Next's own SIGTERM handler runs `server.close()`, which waits for every open
connection; in RTH those include `radonFetch` calls with 130 s timeouts against
a FastAPI the deploy has already stopped, so `radon-nextjs` sat in
`final-sigterm` until systemd's 90 s SIGKILL while the deploy waits 60 s
(three rollbacks on 2026-08-24). `installBoundedShutdown()` lets Next's
cleanup run and force-exits after `SHUTDOWN_GRACE_MS` (10 s). Never raise the
grace above the deploy's `STATE_WAIT_SECONDS`. Test: `tests/bounded-shutdown.test.ts`.

## Auto-sync and polling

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

## Requested market-data health

Relay status carries `market_data_degraded` independently of `ib_connected`.
The relay derives it from the same requested L1 subjects and 45s freshness
window as its stale-data owner; off-hours and zero demand remain idle.
Connected degradation/recovery edges are broadcast on the existing 5s status
cadence. Both browser socket owners consume it: telemetry reads degraded,
and every order owner requires relay, broker and non-degraded market data
before its existing quote-age and risk gates. Missing fields support older
relays during rolling updates; no instantaneous individual-farm verdict is
claimed. Do not add another recovery action or relax the quote-age gate.
