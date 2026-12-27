# Radon Web — CLAUDE.md

Rules for the Next.js app under `web/`; the root `CLAUDE.md` covers cross-cutting rules. Detail, derivations and incident history live in [order risk](../docs/order-risk.md), [position math](../docs/position-math.md) and [web components and runtime](../docs/web-components.md). Read the linked section before changing the code it covers.

## Error presentation

Request, refresh, broker, validation and action errors use `RequestError` / `ErrorToast` (or the shared toast system), never inline banners. Preserve retry and retained-data guidance. Exceptions: fatal framework fallbacks, financial risk conditions and stored diagnostic records ([decision](../docs/reviews/2026-09-17-toast-errors.md)).

## Sortable Tables

Every product `<table>` uses `SortTh` + `useSort`. Structural exceptions set `data-sortable-exempt` to one of: `chain-layout`, `matrix`, `markdown`, `chrome`, `kit-demo`. Contract: `web/tests/sortable-table-contract.test.ts`.

## UI Taste

New or redesigned screens follow `.claude/skills/no-slop-app/SKILL.md` (tells, process, and which taste-skill rules Radon rejects). Generated-UI copy (AI cliches, "Oops", Lorem ipsum, placeholder names) is banned in `web/` and `site/` source. Contract: `web/tests/ui-copy-slop-contract.test.ts`.

## Production Build Constraint

Next.js 16 prerender crashes on `/_global-error` + `/_not-found` (root ClerkProvider not materialised in workers). `web/package.json` build uses `next build --experimental-build-mode=compile`. `app/error.tsx`, `app/[ticker]/not-found.tsx`, `app/global-error.tsx` use plain `<a>` + pure JSX (no `next/link`, no `useEffect`, no `globals.css`).

---

## ⚠️ Cache Contract — Snapshot Routes

Every Next.js GET handler reading live snapshot state **MUST** export `dynamic = "force-dynamic"`. Every client fetch hitting these routes **MUST** pass `cache: "no-store"`.

The covered route + hook set is pinned by the contract test: `web/tests/api-routes-no-cache-contract.test.ts`.

## Disk removed: Turso, then last-in-memory (2026-11-06)

API routes do not read snapshot state from `data/`. Sources of truth are Turso and IB. Snapshot routes read through `dbFirstRead` (`lib/dbFirstRead.ts`); when Turso fails or is degraded it serves the last good entry from memory (`source: "memory"`), never disk.

- `fresh` is always computed from the served read's own timestamp. Memory never makes dead data look current.
- A per-ticker read must put the ticker in its `label`. The key also carries the demo scope and DB URL, so a demo caller never receives operator memory.
- Contract and reasoned allowlist: `tests/api-routes-no-disk-snapshot-contract.test.ts`. [Detail](../docs/web-components.md#snapshot-reads-and-offline-fallback).

**Offline-fallback exception (service worker only).** Cache Storage is read ONLY when `fetch()` rejects, never on `res.ok === false` and never as a race or timeout. `force-dynamic` + `no-store` stay mandatory. Bump `SW_VERSION` in `web/public/sw-decisions.js` to invalidate. HTTP 4xx/5xx are not offline signals. In tests, settle every dispatched SW handler. [Detail](../docs/web-components.md#offline-service-worker).

## Assistant catalog pin

Every `web/app/api/**/route.ts(x)` must `export const radonCapability` (`read` | `read.spawn` | `mutate.workspace` | `mutate.trading` | `admin` | `internal`, or a method map of those). A callable pin (`read` / `read.spawn` / `mutate.workspace`) auto-exposes the route to chat `call_api`: **pin `internal`, `admin`, or `mutate.trading` when chat must never call the route.** Do not add a third handwritten catalog. Next-only routes need a static loader in `web/lib/assistant/nextLoaders.ts`. [Detail](../docs/web-components.md#assistant-catalog).

---

## Combo / BAG Order Guardrails

1. **Never map combo `Order.action` from debit vs credit.** IB combo legs define structure. SELL envelope reverses legs. For entry: keep envelope BUY, preserve per-leg actions.
2. **`ComboLeg.action` = structure, not direction.** Always `LONG → BUY`, `SHORT → SELL`. Flipping causes IB error 201.
3. **Structure change → invalidate manual net price.** Recompute from normalized combo quote on single-leg ↔ combo transitions.
4. **Combo natural market uses cross-fields:** BUY combo pays ASK on BUY legs, BID on SELL legs; SELL combo receives BID on BUY legs, ASK on SELL legs. Impls: `computeNetOptionQuote()`, `ComboOrderForm.netPrices`, `resolveOrderPriceData()`.
5. **Trace path before fixing:** chain builder → `/api/orders/place` → FastAPI bridge → `scripts/ib_place_order.py`.
6. **Required regressions:** unit (action/ratio/net-price), browser (displayed net + submitted payload).
7. **Closing-trade detection.** `OrderRiskLeg.coveringLongContracts` is how many contracts of the exact same option are held LONG. SELL with `coveringLongContracts >= effectiveContracts` short-circuits to `maxLoss: 0`; below that, only the excess (M−N) is naked. `useOrderRisk` owns it; surfaces don't construct it by hand. [Detail](../docs/order-risk.md#closing-trade-detection)
8. **Order placement must await IB acknowledgement.** An unacknowledged order returns `indeterminate: true` and FastAPI returns 504 `ORDER_INDETERMINATE`. Next.js retains the idempotency key for that response and for transport aborts. Check open orders before re-placing. Budgets: script poll 12s combo / 6s single-leg, FastAPI 25s, `radonFetch` 30s. [Detail](../docs/order-risk.md#broker-acknowledgement)
9. **Do not infer a routing limitation from `PendingSubmit`.** It proves neither rejection nor an IBKR defect. Never advise splitting a spread into individual legs solely from a confirmation timeout.
10. **3-leg seagull labels.** `detectStructure` names only the two same-expiry seagulls; other 3-leg shapes stay "3-Leg Combo". [Detail](../docs/order-risk.md#seagull-labels)
11. **Quote-staleness submit gate (REL-236).** `lib/order/quoteSubmitGate.ts` disarms transmit when the quote is older than `QUOTE_SUBMIT_MAX_AGE_MS` (5m) or `feedConnected === false`; a missing or unparseable timestamp leaves the gate open. It applies on top of `okToSubmit` and the unbounded-loss acknowledgement. [Detail](../docs/order-risk.md#quote-staleness-gate)

### Order-Risk Chokepoint (2026-05-26)

[Why this exists, and full detail](../docs/order-risk.md#why-the-chokepoint-exists).

1. **Every order surface MUST render `<OrderRiskGate>`** from `@/lib/order/risk`, wired with `input` (an `OrderRiskInput`) + `portfolio` + `surface` (kebab-case tag).
2. **`<OrderConfirmSummary>` only accepts `AugmentedOrderSummary`**, a branded type produced ONLY by `useOrderRisk`. Never hand-build one or cast with `as`.
3. **`computeOrderRisk` and `augmentOrderLegsWithPortfolioCoverage` are module-private** under `web/lib/order/risk/internal/`. ESLint blocks direct imports; tests use `web/lib/order/risk/__test_only__.ts`.
4. **Pending UX is mandatory.** `portfolio === undefined` is `"pending"`; `null` is `"no-portfolio"`. Both render the "Coverage indeterminate" skeleton. **Parent surface MUST disable submit when `state.okToSubmit !== true`** (never `!== false`: null must fail closed).
   - `okToSubmit` gates on coverage resolution ONLY. An UNBOUNDED verdict stays submittable with the Gate 1 warning rendered, because Gate 4 is disabled.
   - **Acknowledgement.** The chain ticket and the mobile ticket add an ack ON TOP of `okToSubmit`: when `summary.maxLossUnbounded` is true, transmit stays disabled until the operator ticks it. It never loosens `okToSubmit` and never blocks a bounded order. Enforce it in the submit handler as well as on the button, and reset it when the operator leaves review or changes price / quantity / structure / legs. [Detail](../docs/order-risk.md#pending-coverage-and-acknowledgement)
5. **Close-out branch.** Pass `closeOut: { entryCostDollars }` to report proceeds + realized P&L with max loss / max gain 0. The hook owns the cost-basis convention; surfaces hand over the dollar number. [Detail](../docs/order-risk.md#close-out-branch)
   - **A close is BOTH directions.** SELL-closes-a-LONG: proceeds positive, `entryCostDollars` positive. BUY-closes-a-SHORT: proceeds negative (a debit), `entryCostDollars` negative (the original credit), so `pnl = proceeds − entryCost = credit − debit`. `lib/order/positionTrade.ts` is canonical; `OrderTab` must keep both `isClosingLong` and `isClosingShort`.
   - The realized-P&L percentage is SIGNED and computed off `|entryCostDollars|`.
   - A mixed-basis combo still realizes (`resolveClosingBasis`); it is null only when a leg has no measured basis. Capital, average entry and return still refuse mixed basis.
   - **ModifyOrderModal combo SELL must use the same closeOut path** when the BAG matches a held combo (structure legs + ratios, qty ≤ held units), or a subset of a larger grouped position (`findHeldSubsetForClose`). Without it the modify shows phantom opening risk.
   - A chain ticket without `closeOut` is still a close when `inferHeldContractCloseOut` matches one leg to the exact held contract and quantity is at most the held count. Quantity above the holding is not split: the whole order stays on the opening path. Realised P&L is withheld when matched legs disagree on `basis_source` or any `avg_cost` is not finite.
6. **Order-internal netting BEFORE held coverage.** The order's own BUY contracts net against its SELL legs per right+expiry FIRST; held options/stock cover only the naked residue. Strike-agnostic on purpose. Skipping it yields a phantom "Max Gain: UNBOUNDED". [Detail](../docs/order-risk.md#order-internal-netting)
7. **Covered calls.** A single-leg SELL C fully covered by held stock gets `marginImpact.requirement: 0` and a `summary.coverageNote` chip. Partial cover deliberately stays on the naked path. [Detail](../docs/order-risk.md#covered-calls)

**`OrderRiskInput` variants.** `OptionOrderRiskInput` (absent `type` means options) and `LinearOrderRiskInput` for stock and futures. SHORT linear is UNBOUNDED + Gate 1; LONG linear is bounded by price-to-zero × multiplier × qty; SELL against held LONG or BUY against held SHORT takes the close-out branch. [Detail](../docs/order-risk.md#risk-input-variants)

**Selected-leg closes.** `TradeTarget { kind: "legs", indices }` is close-only and uses original held leg indices, not sorted ones. One leg routes as OPT; several route as BAG with original structure actions and a SELL envelope. Unresolved orders or incomplete same-ticker option identities disable the close, and a broker change to contract identity or quantity invalidates the selection and ticket. The risk gate still receives the complete portfolio and must block newly uncovered retained shorts. [Detail](../docs/order-risk.md#selected-leg-closes)

**IB what-if margin** (`NEXT_PUBLIC_WHATIF_MARGIN_ENABLED`, default OFF) is informational only and never flips `okToSubmit`. `useOrderRisk` stays a pure sync `useMemo`; the async layer lives ONLY in `OrderRiskGate`. Merge through `mergeWhatIfMargin`, never an `as`-cast `marginImpact`. Verify live against an authenticated gateway in market hours before flipping the flag. [Detail](../docs/order-risk.md#what-if-margin)

### IB Error Message Rendering

IBKR rejection text embeds literal `<br>` tokens. `web/lib/orderError.ts:formatOrderError` normalises every variant to `\n` BEFORE prefix-stripping. `.order-error-detail` in `globals.css` uses `white-space: pre-line`. Never use `dangerouslySetInnerHTML` for IB text.

## Cancel / Modify Failure Propagation

1. **Use subprocess with original clientId.** Master (0) sees all orders but can't modify (Error 10147/103). `ib_order_manage.py` reconnects as original.
2. **Clear VOL fields before modify.** Reset `volatility`/`volatilityType` to IB sentinels (`1.7976931348623157e+308` / `2147483647`) to avoid Error 321.
3. **Confirm against refreshed open-order snapshot**, not stale `Trade`. Absence from open orders is not a cancel: filled orders drop off too. Only `cancelOutcome=cancelled` (named by `classify_cancel` from executions) means gone with no execution, and `/orders/replace` places the replacement only for that outcome; anything else raises `CANCEL_NOT_CONFIRMED`. IB error 202 on a combo replace is the cancel acknowledgement, not a reject. See [detail](../docs/order-risk.md#cancel-and-modify-detail) and the [202 incident](../docs/incident-runbook.md#combo-replace-ib-202-cancel).
4. **Preserve upstream error detail.** Subprocess JSON → FastAPI `detail` → Next.js. Never collapse to 500.
5. **Required regressions:** unit, route, browser.
6. **A permId names the order.** When `permId` is sent, `find_modify_trade` does not fall back to orderId. `/orders/modify` returns 422 `ORDER_MODIFY_IDENTITY_MISMATCH` when the two ids name different working orders, and nothing is transmitted.
7. **Partially filled orders are edited in REMAINING quantity, transmitted as NEW TOTAL** (filled + remaining). `web/lib/orders/modifyQuantity.ts` owns the translation; sending the remaining figure straight through silently shrinks the order. Turning overnight routing on or off is a cancel and a new order, not this edit: [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#cancel--modify-scripts-side).

---

## Calculations — Correctness Rules

Worked examples, test pins and the incidents behind these rules: [position math](../docs/position-math.md).

### Limit-priced max gain / max loss
The ticket limit is the fill. Do not subtract quoted half-spread or estimated exit from structural max. A short put's max gain is the credit at the limit. `roundTripCost` is for mid-fill backtests only.

### Sign Convention
Credits negative, debits positive. **Never `Math.abs()` on option prices without approval.** Preserve sign through entire display pipeline.

**Avg Entry / Initial Value sign is scoped by leg count AND instrument (`getAvgEntry` / `getInitialValue`), identically for both columns.** Sign comes from `leg.direction`, not `entry_cost` (stored as a positive magnitude).

| Row | Sign |
|---|---|
| Multi-leg COMBO | Net credit/debit; a credit combo reads NEGATIVE |
| Single-leg stock, long or short | `Math.abs` (a per-instrument PRICE) |
| Single-leg short option | NEGATIVE (premium credit) |
| Single-leg long option | Positive (debit paid) |
| Expanded SHORT option leg: Avg Entry, Last Price, Implied | NEGATIVE |
| Expanded stock legs; Entry Cost / Initial Value / MV leg cells | Positive magnitudes |

Don't re-add `Math.abs` on the `pos.legs.length > 1` path. [Detail](../docs/position-math.md#sign-scoping)

### Daily Change %
```
Day Chg % = Daily P&L / |Yesterday's Close Value| × 100   (NEVER entry cost)
```
Per-leg: `sign × (last - close) × contracts × 100`. Impl: `getOptionDailyChg()`.

- **Same-day exception:** `entry_date == today (ET)` → Day Chg + Today P&L use the entry-cost baseline, so Today P&L = Total P&L = `MV − EC`, and `ib_daily_pnl` is ignored. **It covers STOCKS as well as options.** `PositionTable` and `MobilePositionList` must both call `getTodayPnlDollars`; never add an inline copy. [Detail](../docs/position-math.md#same-day-positions)
- **Mixed-age combos (`basis_source: mixed`) are not same-day.** Today P&L is per-leg: overnight vs prior close, `session_fills` vs fill. Prefer `ib_daily_pnl` when IB already mixed-lot summed. Without that total, any leg missing a usable mark or baseline makes Today P&L unavailable, never a partial sum. [Detail](../docs/position-math.md#mixed-age-combos)
- **Untraded option = no day move.** An overnight position with an option leg that has volume 0 and no two-sided book renders Day Chg and Today P&L as `—` and drops out of the Day Move breakdown, even when `ib_daily_pnl` is present. Unknown volume or a missing quote does not trigger it. [Detail](../docs/position-math.md#untraded-options)
- **Day Move breakdown modal** describes option rows by NET per-unit quote (credits negative), never by the first leg. [Detail](../docs/position-math.md#day-move-breakdown-modal)
- **ONE market value per position.** `resolveRealtimeMarketValue()` in `lib/positionUtils.ts` is the only real-time market-value walk. Every surface calls it and falls back with `?? resolveMarketValue(pos)`; none re-walks `pos.legs`. Lib-level property tests do not catch a violation. [Detail](../docs/position-math.md#one-market-value-per-position)

### Entry-Date Resolution (`ib_sync.py`)

Strict ordered fallback, MOST → LEAST specific:
0. **session fills covering the WHOLE live position** (net signed session-fill qty == live size; outranks the journal, which keeps the EARLIEST date per contract)
1. **per-leg** blotter / fill / prev-contract dates (min); incomplete coverage still wins when any date is overnight
2. trade_log (`ticker|structure`)
3. prev portfolio (`ticker|structure|expiry`, excluding today)
4. **today** ← brand-new positions land here

Journal OCC tickers normalize to the underlying root before the contract key is written. **Never use per-ticker blotter fallback.** Tests: `test_combo_entry_date.py`, `test_session_open_entry_date.py`. [Detail](../docs/position-math.md#entry-dates)

### Position Cache Refresh

`pos.avgCost` lags `pos.position` after a fill. Contract: [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#position-cache-refresh-contract-ib_syncpy). [Detail](../docs/position-math.md#position-cache-refresh).

### Per-Contract avg_cost (CRITICAL)

`PortfolioLeg.avg_cost` is **per-contract for options (already × 100), per-share for stocks.** The display layer divides by 100 to render per-share.

Per-contract cost basis uses `leg.avg_cost` directly — NEVER `leg.avg_cost × 100` or `leg.avg_cost × multiplier`:

```typescript
// CORRECT — options:
const costBasis = parsedQty * onlyLeg.avg_cost;  // 65 × $102 = $6,630
// WRONG — options: parsedQty * onlyLeg.avg_cost * multiplier  (100× over)
// Stocks: multiplier=1, so dropping × multiplier is a no-op.
```

Regression test: `web/tests/order-tab-close-realized-pnl.test.tsx`. [Detail](../docs/position-math.md#per-contract-avg_cost)

### Journal Lot-Matched Basis (`scripts/clients/journal_basis.py`)

IB's `pos.avgCost` drifts off the opening basis on partial closes, so a journal lot match sets `entry_cost`; otherwise the leg uses `pos.avgCost × position`. The raw IB value stays on `leg.ib_avg_cost`. Opening fills are identified by net quantity sign, not the journal `action` label. Which source wins, including a flat gap that must not carry the closed lot, is the basis precedence in [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#journal-lot-matched-basis). [Detail](../docs/position-math.md#journal-lot-matched-basis)

### Per-Leg P&L
Dollar leg P&L is `marketValue - entryValue` (`resolveLegPnl`), each side `sign × |amount|`, so the legs sum to position P&L. The per-leg percentage divides by the leg's absolute opening value; it is not return on risk capital.

### Open-position Return %
`getPnlPct` is `(MV − EC) / verified risk capital × 100`. The denominator is exact positive `max_risk` for defined-risk; else broker-observed opening margin with full provenance; debit paid only when it is demonstrably the full maximum loss (including long stock). Without that basis it stays null. Never divide an opening credit by its absolute premium. Gate 3 and close-out math keep this basis.

The Return column calls `getDisplayReturnPct`. Without a verified basis, only a multi-leg combo with an unblended, positive signed net entry debit shows a figure, labelled `Return on net entry debit`; everything else stays blank. That debit is not risk capital. [Detail](../docs/position-math.md#open-position-return)

### Unrealized P&L modal total
The modal's header and TOTAL are `sumUnrealizedBreakdown`, the sum of its rows. The account card keeps IB's `unrealized_pnl`; `describeAccountDifference` names the gap. [Detail](../docs/position-math.md#unrealized-pl-modal-total)

### Price Resolution

| Context | Source |
|---|---|
| Stock | `prices[ticker].last` |
| Single-leg option | `prices[optionKey(...)].last` |
| Multi-leg spread | Net from each leg's `prices[legPriceKey(...)]` |
| BAG order | `resolveOrderLastPrice()` / `resolveOrderPriceData()` |
| PriceBar | `resolvePriceBar()` — option for single-leg, underlying for multi-leg |
| Underlying (option position) | `resolveUnderlyingSpot(ticker, expiry, prices)` |

**Never show underlying where user expects option/spread. Show "---" if unavailable.**

- **A one-sided book still bounds an option mark.** Never show a remembered mark above a live ask or below a live bid; `resolveRealtimePrice` falls back to the sync (IB portfolio) mark.
- **A non-positive `last` is not a price.** A mark that fell back to the previous close carries `isPreviousClose: true` and must render visibly marked as such, never as a live last.
- **Forward-priced indices (VIX).** VIX options settle against the VIX FUTURE for their OWN expiry. NEVER resolve a VIX option's underlying as plain `prices[ticker].last`; use `resolveUnderlyingSpot()` (`fwdCurve[YYYYMMDD]` → front-month `fwd` → cash `.last`). SPX/NDX/RUT are cash-settled.

[Detail](../docs/position-math.md#price-resolution)

### Exposure Delta Sign
Normalize provider option delta to canonical option delta first, then apply position direction. LONG Call -> +, SHORT Call -> -, LONG Put -> -, SHORT Put -> +. Positive provider put deltas may be call-equivalent; convert with `delta - 1` before applying LONG/SHORT. Impl: `web/lib/exposureBreakdown.ts`.

### Implied (Black-Scholes) Value
Combo: signed sum across legs. Input source order: [implied value](../docs/position-math.md#implied-value).

### Position Structure (`detect_structure_type()`)
Short Call/Put, Synthetic and Risk Reversal are undefined risk; unrecognized is complex (→Undefined Risk table). Full mapping, including the mixed-direction all-option combo rule: [position structure](../docs/position-math.md#position-structure).

### Data Normalization
JSON: `"ticker"`. IB contracts: `"symbol"`. Read defensively: `t.get("ticker") or t.get("symbol")`.

### Margin Warning Thresholds (`web/lib/marginWarning.ts`)

```
critical:  excess_liquidity ≤ 0                              (active margin call)
critical:  cushion < 0.01                                    (imminent)
warning:   cushion < 0.05                                    (approaching)
warning:   equity_with_loan_value ≤ maint_margin_req × 1.10  (IBKR rule)
none:      otherwise

cushion = excess_liquidity / net_liquidation
```

`assessMargin()` is pure. The toast fires only on transition to a higher rank. **Never auto-dismiss** (`addToast(..., 0)`). [Detail](../docs/position-math.md#margin-warning)

---

## Component Cheat Sheet

Files, cadence and tests per component: [web components](../docs/web-components.md#components). Traps to know before editing:

- **GEX:** UW `put_gex` arrives negative, so `net = call_gex + put_gex` (no negation).
- **RV Ratio:** freshness is relative to the last COMPLETED ET session. Never mark a snapshot stale for lacking today's in-progress candle.
- **Regime market-closed:** use `data.{vix,vvix,spy}` only; `liveCri / intradayRvol = null`; don't update VIX/VVIX timestamps.
- **Regime day-change:** compare WS `last` with the previous SESSION close (`resolvePreviousSessionClose()`), never `data.{vix,vvix,spy}`, which is the scan-time SPOT.
- **Options chain sticky header:** needs all three CSS rules in the [detail](../docs/web-components.md#options-chain-sticky-header). An unknown `src` must stay `PREFILLED FROM LINK`, never a scanner's name.
- **Fill toasts:** the `onNewFills` → `portfolioSyncNow` wiring in `WorkspaceShell` is load-bearing; removing it leaves the portfolio stale after a fill.
- **Cash Flows:** don't manually retry a throttled Flex request; it pushes the reset further out. 1025 is a token lockout: recover with `--from-file` ([runbook](../docs/ib-flex-transfers-runbook.md#cash-flows-panel-on-orders)).
- **Newsfeed PDF:** MarketDesk is never named or linked. The scraper must not honour JSON-LD `schema.image` when the article DOM has no `<img>` ([reader](../docs/newsfeed-article-reader.md#web-implementation-notes)).
- **Mobile:** branch on `isMobile && hasMounted`, and reuse all P&L/combo math. The service worker never touches `/ws`, `/health`, `/_next/data`, non-GET or non-allowlisted `/api`.

---

## Theme System

Selected design: A / Clear (`DESIGN_MEMORY.md`, `app/globals.css`, `app/clear.css`). It supersedes older visual descriptions, not functional contracts. [Detail](../docs/web-components.md#theme-system)

- **Single source of truth:** `web/lib/ThemeContext.tsx` (`useTheme()`). Never duplicate theme state. `ThemeBootstrap.tsx` paints `data-theme` before hydration; do not hardcode it in JSX.
- **SSR theme pinned to `"dark"`** (`SSR_THEME`). Never read localStorage/matchMedia/`data-theme` during first render, or React #418 fires for every light-theme user.
- **Token alpha via `color-mix(in srgb, var(--token) X%, transparent)`**, never raw `rgba(...)`. Tailwind `green-500`/`red-500` are NOT brand: use `var(--positive)`/`var(--negative)`.
- **`<meta name="theme-color">`** is owned by Next.js `viewport.themeColor`. Do NOT mutate from client code.
- **IB Gateway status** comes from `IBStatusContext.displayStatus` on every surface.

---

## LLM auth: subscriptions only (2026-09-18, absolute since 2026-10-26)

All production model requests go through `web/lib/llm/provider.ts` to authenticated FastAPI `/model-gateway/chat`. Direct vendor HTTP requests, provider SDKs, model subprocesses and credential-file readers are forbidden in Next.js, which never reads or sends a prepaid console key. Explicit model selections never bypass capability or authentication gates. Keep structured messages, tools, images, total deadlines and cancellation intact. `ASSISTANT_MOCK` is the local test seam. Full contract: [Next.js adapter](../docs/model-gateway.md#nextjs-adapter).

## Auth (Next.js side)

- `web/middleware.ts` enforces Clerk JWT, on localhost too. `RADON_AUTHLESS_TEST=1` is for Playwright, never a live-Clerk deployment (R-666 fails the boot).
- **Clerk Frontend API proxy stays off** (`frontendApiProxy: { enabled: false }`). The default breaks sign-in on the demo Vercel host.
- **Mutating `/api` calls must be same-origin.** `sameOriginMutationResponse` and `requireRouteAccess` accept only `Sec-Fetch-Site: same-origin`, or an allowlisted `Origin` when that header is absent. A headerless caller is refused unless the function exempts it.
- WebSocket auth uses `scripts/api/ws_ticket.py` (30s TTL).
- Auth-exempt at FastAPI: `/health`, `/ws-ticket/validate`, `/demo/trial-expiry`, all `*/share` routes.
- **Public `*/share/content` routes serve ONLY `tweet-<type>-<date>[-card-N].html` from directly inside `data/share_cards/`.** They are unauthenticated. Never widen to arbitrary paths; serving `reports/` leaked portfolio reports.
- Middleware runs in Edge runtime: no `node:*` imports. Vitest passes in Node and won't catch it.
- **MFA is operator-scoped, not instance-wide** (see root `CLAUDE.md`). Clerk enforces it before minting a session JWT, so no MFA-specific code is needed. Do NOT flip the policy to "required for all users". [Auth detail](../docs/web-components.md#auth-detail)

---

## WebSocket State (`usePrices.ts`)

**The ONE `usePrices` instance lives in `RealtimePricesProvider` (root `Providers`), never in the per-page `WorkspaceShell`.** A shell-owned socket reconnects on every route change. Shells publish through `publishSubscriptions`, deliberately with NO effect cleanup. `TickerSearch` connects on first focus, not on mount. [Detail](../docs/web-components.md#realtime-socket-ownership). Relay recovery and Gateway restart delegation are owned by [Gateway recovery](../docs/ib-gateway-recovery.md#relay-recovery).

## L2 Order Book (depth-of-book) — `BookTab`

Gated on `RADON_DEPTH_ENABLED` (default OFF; the UI shows `<L1OrderBook>`). [Detail](../docs/web-components.md#l2-order-book)

- **Depth ticket budget is about 3 concurrent.** `subscribe-depth` takes a single symbol; only the focused subject subscribes.
- **`depthSymbols`, `depthFutureExpiry` and `focusedBookKey` are subject-owned.** The effect that publishes a value clears it in its cleanup, keyed on ticker. `setActiveTicker` must never reset them on a ticker change: the reset lands after the new subject's publish and wins.
- **A crossed SMART stock book is a stale session, not a market.** Never derive book stats from the raw composite; use `liveStockBook`.
- Error `10089` (no entitlement) degrades to L1 and never latches a fault. Empty depth off-hours is correct; verify a populated ladder in RTH.

## Bounded shutdown (`instrumentation.ts` → `lib/boundedShutdown.ts`)

`installBoundedShutdown()` force-exits after `SHUTDOWN_GRACE_MS` (10 s). Never raise the grace above the deploy's `STATE_WAIT_SECONDS`. [Detail](../docs/web-components.md#bounded-shutdown)

## Auto-sync is per-user rate-limited; tabs must not race it

`POST /api/portfolio` and `POST /api/orders` are limited to 4/min **per user**, shared by every tab and device. `useAutoSyncOnStale` takes its cooldown through `lib/autoSyncClaim.ts` under a Web Lock. A 429 on the sync POST is **coalescence**: keep the snapshot, never put the body text into `error`, and do not back off the GET poll. A 429 on the cached GET honours `Retry-After` and keeps the snapshot on screen. Poll cadence, budgets and retry backoff: [detail](../docs/web-components.md#auto-sync-and-polling).

## Requested market-data health (NF-3 / REL-318)

Relay status carries `market_data_degraded` independently of `ib_connected`. Every order owner requires relay, broker and non-degraded market data before its existing quote-age and risk gates. Do not add another recovery action or relax the quote-age gate. [Detail](../docs/web-components.md#requested-market-data-health)
