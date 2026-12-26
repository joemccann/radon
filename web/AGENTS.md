# Radon Web — Codex Instructions

Applies under `web/`. Mirrors `web/CLAUDE.md`; prefer the Claude file if it is newer or more specific. Detail and incident history: [order risk](../docs/order-risk.md), [position math](../docs/position-math.md), [web components and runtime](../docs/web-components.md).

## Build / Cache / Auth

- Next.js 16 build uses `next build --experimental-build-mode=compile`.
- `app/error.tsx`, `app/[ticker]/not-found.tsx`, and `app/global-error.tsx` must stay pure JSX with plain `<a>` links, no `next/link`, no `useEffect`, and no `globals.css`.
- Every GET handler reading live disk state (`data/*.json`, `data/menthorq_cache/`) must export `dynamic = "force-dynamic"`.
- New `app/api/**/route.ts(x)` files must `export const radonCapability` (usually GET `"read"`). Pin: `web/tests/assistant-catalog-pin.test.ts`. Chat catalog is derived from that pin plus `scripts/api/assistant_catalog.py`; freshness: `web/tests/assistant-catalog-freshness.test.ts`. Next-only routes also need `web/lib/assistant/nextLoaders.ts`.
- Every client fetch hitting those routes must use `cache: "no-store"`. Contract test: `web/tests/api-routes-no-cache-contract.test.ts`.
- Middleware runs in Edge runtime; no `node:*` imports in `web/middleware.ts`.
- Use `RADON_AUTHLESS_TEST=1` for Playwright.
- WebSocket auth uses FastAPI tickets from `scripts/api/ws_ticket.py`.

## Brand / Theme

- Clear (direction A, selected 2026-09-05) supersedes the previous web visual rules. Reference `DESIGN_MEMORY.md`, `app/globals.css` tokens and `app/clear.css`; use tokens, not raw hex except at token definitions. Shared marketing/export assets retain their own scoped identity.
- Clear uses white/evergreen, a quiet dark counterpart, Inter hierarchy, tabular financial values, 12px minimum metadata and restrained 6/8/10px radii. Navigation is horizontal on desktop and four primary destinations plus a complete menu on mobile. Preserve all financial/auth/realtime rules below.
- Single theme source: `web/lib/ThemeContext.tsx`.
- `ThemeBootstrap.tsx` owns pre-paint `data-theme`; do not duplicate theme state.
- SSR theme is pinned to `dark`; do not read localStorage/matchMedia during first render.
- Do not hardcode `data-theme="dark"` in JSX.
- Do not mutate `<meta name="theme-color">` from client code; Next viewport metadata owns it.
- Use `color-mix(in srgb, var(--token) X%, transparent)` for token alpha. Do not bake raw `rgba(...)`.

## UI Verification

- Request, refresh, broker, validation and action errors use `RequestError` / `ErrorToast` (or the shared toast system), never inline banners. Preserve retry and retained-data guidance. Fatal framework fallbacks, financial risk conditions and stored diagnostic records are explicit exceptions; see `docs/reviews/2026-09-17-toast-errors.md`.

- UI changes need focused Vitest plus Playwright E2E when behavior changes.
- Visually verify rendered UI before done. Use `chrome-cdp` if available; otherwise Playwright screenshots.
- Do not click live submit/place buttons during UI verification. If unavoidable, qty 1 max, far-away limit, immediate cancel, then verify IB open orders.

## Combo / BAG Guardrails

- Never map combo `Order.action` from debit vs credit. Entry/open combo envelope stays `BUY`; per-leg actions define structure.
- `ComboLeg.action` = structure, not direction: LONG -> BUY, SHORT -> SELL. Flipping causes IB error 201.
- Structure change invalidates manual net price; recompute from normalized combo quote.
- Natural market uses cross-fields: BUY combo pays ASK on BUY legs and receives BID on SELL legs; SELL combo receives BID on BUY legs and pays ASK on SELL legs.
- Trace before fixing: chain builder -> `/api/orders/place` -> FastAPI bridge -> `scripts/ib_place_order.py`.
- Required regressions: unit payload/ratio/net-price semantics plus browser displayed net and submitted payload.
- Unacknowledged BAG orders have an unknown outcome, not a proven router rejection. Preserve `ORDER_INDETERMINATE`, broker order identity and the idempotency hold through the API; check open orders before re-placing. Never recommend splitting legs from an acknowledgement timeout alone.

**Selected-leg closes (2026-10-12).** `PositionTab` checkboxes address original held leg indices independent of table sorting. `TradeTarget { kind: "legs", indices }` is close-only: `resolvePositionTradeTarget` validates the subset, reduces its contracts by GCD, and derives signed selected-leg basis with provenance (unknown/mixed remains unavailable). One selected leg routes as OPT, multiple legs as BAG with original structure actions and a SELL envelope. `PositionTradeTicket` quotes only the subset with ratio-weighted cross-fields and previews both closing and retained legs. `selectedLegReservations` subtracts matching economic close contracts from working OPT/BAG orders using remaining quantities; unresolved orders or incomplete same-ticker option identities disable the selected close. The risk gate still receives the complete portfolio and exact economic closing legs, allowing unchanged preexisting exposure but blocking newly uncovered retained shorts. Broker changes to contract identity or quantity invalidate the selection and ticket. Confirmation requires the root relay and broker to be connected without market-data degradation; the canonical quote-age gate checks the oldest selected quote again at the request. Tests: `position-trade-selected-legs.test.ts`, `selected-leg-reservations.test.ts`, `position-tab-selected-legs.test.tsx`, desktop/mobile `selected-leg-close` E2E.

## Order-Risk Chokepoint

- Every order surface must render `<OrderRiskGate>` from `@/lib/order/risk`.
- `<OrderConfirmSummary>` accepts only `AugmentedOrderSummary`, produced by `useOrderRisk`.
- Do not hand-build summary literals or cast around the brand.
- `computeOrderRisk` and `augmentOrderLegsWithPortfolioCoverage` are module-private under `web/lib/order/risk/internal/`; production imports are forbidden.
- `portfolio === undefined` means pending coverage; disable submit.
- `portfolio === null` means no portfolio in scope; disable submit unless `state.okToSubmit === true`.
- Close paths pass `closeOut: { entryCostDollars }`; the hook owns cost-basis and realized P&L convention.
- Fuzz suite under `web/tests/fuzz/` protects coverage monotonicity, quantity linearity, stock-cover floor, and null/empty portfolio equivalence.

## Order Errors / Cancel / Modify

- IB rejection text may contain literal `<br>` tokens. Normalize to `\n` before prefix stripping in `web/lib/orderError.ts`.
- Never use `dangerouslySetInnerHTML` for broker text.
- Preserve upstream status/detail from FastAPI through Next routes; do not collapse broker errors to 500.
- Cancel/modify must use subprocess with original clientId; master client can see but cannot cancel/modify.
- Confirm against refreshed open-order snapshots. Disappearance is not a confirmed cancel: filled orders drop off too. Only `cancelOutcome=cancelled` means gone with no execution (`web/CLAUDE.md`, Cancel / Modify).
- Clear VOL fields before modify by resetting `volatility` / `volatilityType` to IB sentinels.

## Calculation Invariants

- Preserve credit/debit signs end to end. Never `Math.abs()` option values where sign matters.
- Limit-priced ticket max-gain / max-loss are structural at the limit. Do not subtract quoted half-spread or estimated exit. A short put's max gain is the credit.
- Daily change percent = Daily P&L / `|yesterday close value|`; never entry cost.
- Same-day positions use entry-cost baseline: Today P&L = Total P&L = `MV - EC`; ignore `ib_daily_pnl`. Mixed-age combos (`basis_source: mixed`, overnight + session_fills legs) are not same-day: overnight vs close, session vs fill. Without an IB total, every leg must have a usable mark and baseline; otherwise Today P&L is unavailable, never a partial sum.
- Entry-date fallback: blotter per-contract -> trade_log ticker/structure -> IB fills -> previous portfolio ticker/structure/expiry -> today. Never per-ticker blotter fallback.
- `PortfolioLeg.avg_cost` is per-contract for options and per-share for stocks. Do not multiply option `avg_cost` by 100 again.
- Journal lot-matched basis overrides IB's drifting VWAP; raw IB value is diagnostic.
- Per-leg P&L = `sign * (|MV| - |EC|)`. Position P&L is the sum.
- Open-position Return % = `(MV - EC) / verified risk capital * 100`: exact positive `max_risk` for defined risk; positive isolated broker-observed opening margin with v2 execution and sample provenance when exact max loss is unavailable; debit paid only when it is demonstrably the full max loss, including long stock. Estimated, legacy, or unlinked capital renders unavailable. Never divide an opening credit by its absolute premium.
- Price resolution: stock `prices[ticker].last`; single option `prices[optionKey].last`; spreads from signed leg prices; BAG via `resolveOrderLastPrice()` / `resolveOrderPriceData()`. Show `---` if unavailable.
- Exposure delta sign: normalize provider option delta to canonical option delta first, then apply position direction. LONG Call +, SHORT Call -, LONG Put -, SHORT Put +. Positive provider put deltas may be call-equivalent; convert with `delta - 1` before applying LONG/SHORT.
- Margin warning thresholds live in `web/lib/marginWarning.ts`; toasts are persistent and fire only on transition to worse rank.

## Key Component Notes

- P&L share timing: `orders/stockEntryTime.ts` matches stock executions by broker conId, consuming earlier closes before pairing the target close with opening lots. Fully matched history supplies the earliest consumed timestamp independently of existing price/P&L math. Missing identity/history remains unknown. `/api/share/pnl` derives duration from timestamps, preserves timestamp-only rows, and labels Pacific time with its actual PST/PDT offset; same-day date-only entries never invent intraday duration. Regression: `share-pnl-stock-timing.test.ts`, `share-pnl-timing-render.test.ts`, and the pictured TQQQ case in `mobile-executed-journal.spec.ts`.

- Every product `<table>` uses `SortTh` + `useSort`. Structural exceptions need `data-sortable-exempt` (`chain-layout` | `matrix` | `markdown` | `chrome` | `kit-demo`). Contract: `web/tests/sortable-table-contract.test.ts`.
- Options chain sticky header requires separate borders, sticky header backgrounds, and z-index on `thead`.
- Column visibility persists under `localStorage` key `radon:columns:<tableId>`.
- Dashboard uses the Clear account overview and quiet risk/research rail; the complete newsfeed, scanner, catalysts and engine sections remain below it with existing visibility controls.
- Mobile shell activates at `<=640px`; PWA service worker must bypass `/api`, `/_next/data`, and `/ws`.
- The realtime prices socket is owned by `RealtimePricesProvider` in root `Providers`, never by the per-page `WorkspaceShell` (App Router remounts pages on navigation; a shell-owned socket reconnects and re-tickets on every route change). Shells publish subscriptions via `publishSubscriptions`; do not call `usePrices` from page-level components. `TickerSearch` connects on first focus, not on mount. Pins: `web/tests/realtime-socket-ownership-contract.test.ts`, `web/tests/realtime-prices-navigation-persistence.test.tsx`.

<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## Relay recovery

Mode-specific escalation and operator gates are owned by
[Gateway recovery](../docs/ib-gateway-recovery.md#relay-recovery).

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

## News article reader

`NewsfeedLightbox` uses a centered viewport-bounded frame and persistent Close/article controls. `NewsfeedGallery` owns image navigation, source captions, thumbnails, swipe and enlarge/zoom. Gallery keyboard navigation must never advance articles; text inputs retain arrow keys. Escape exits enlargement before dismissing. Desktop copy scrolls independently; mobile uses one scroll document under the toolbar. Preserve source, bookmark, Explain and Share. Regression: `newsfeed-gallery.test.tsx`, `newsfeed-research-media.spec.ts`.

## Shared model gateway

All production model inference uses `lib/llm/provider.ts`, which calls authenticated FastAPI `/model-gateway/chat`. The standalone model service owns provider ordering, capability filtering, catalog, subscription credentials and refresh. Next.js must not read provider grants, contact model vendors or spawn inference processes. Preserve images, native tool history, total deadlines, cancellation and publication checks. `/api/models` reflects the live service catalog. Local `ASSISTANT_MOCK` is the offline test seam. See [Next.js adapter](../docs/model-gateway.md#nextjs-adapter) for the complete contract.
