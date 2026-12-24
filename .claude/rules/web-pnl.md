---
paths:
  - "web/lib/{positionUtils,dayMoveBreakdown,unrealizedBreakdown,exposureBreakdown,realized-pnl,impliedValue,blackScholes,marginWarning,entryDates,ibDailyPnlSession,holdTime,sharePnlHero}.ts"
  - "web/lib/{portfolio,blotter,journal}/**"
  - "web/components/{PositionTable,PortfolioSections,PositionStrategyGrouping,PnlBreakdownModal,ExposureBreakdownModal,MetricCards,AccountMetricModal,SharePnlButton}.tsx"
  - "web/components/{ticker-detail,mobile,dashboard}/**"
  - "web/tests/*{pnl,position,day-move,market-value,entry}*"
  - "web/e2e/*{pnl,position,day-move}*"
  - "scripts/ib_sync.py"
  - "scripts/clients/journal_basis.py"
---

# Positions and P&L: correctness rules

Moved from `web/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `web/`.

## Calculations — Correctness Rules

### Limit-priced max gain / max loss
The ticket limit is the fill. Do not subtract quoted half-spread or estimated exit from structural max. A short put's max gain is the credit at the limit (CBRS 40× $182.5 put @ $4 → $16,000, not $12,248). Round-trip cost stays on `computeOrderRisk(..., { roundTripCost })` for mid-fill backtests only. Tests: `order-cost-quotes.test.tsx`, `short-put-limit-max-gain.test.tsx`.

### Sign Convention
Credits negative, debits positive. **Never `Math.abs()` on option prices without approval.** Preserve sign through entire display pipeline.

**Avg Entry / Initial Value sign is scoped by leg count AND instrument (`getAvgEntry` / `getInitialValue`), identically for both columns.** Multi-leg COMBO → net credit/debit sign (a credit combo reads NEGATIVE). Single-leg **stock** → `Math.abs` (Avg Entry is a per-instrument PRICE; a short stock shows +$1,134.97). Single-leg **short option** → NEGATIVE (premium CREDIT, matching the signed LAST PRICE mark). Single-leg **long option** → positive (debit paid). Sign comes from `leg.direction`, not `entry_cost` (stored as a positive magnitude). Expanded `LegRow`s follow the same scoping (2026-08-23): a SHORT option leg's Avg Entry, Last Price, and Implied render NEGATIVE (premium credits); stock legs and the Entry Cost / Initial Value / MV leg cells stay positive magnitudes. Don't re-add `Math.abs` on the `pos.legs.length > 1` path citing a "non-negative" rule — that's the EWY credit-combo bug (2026-06-23). Tests: `position-table-short-stock-avg-entry.test.tsx`, `position-table-credit-combo-sign.test.tsx`.

### Daily Change %
```
Day Chg % = Daily P&L / |Yesterday's Close Value| × 100   (NEVER entry cost)
```
Per-leg: `sign × (last - close) × contracts × 100`. Impl: `getOptionDailyChg()`.

**Day Move breakdown modal (2026-10-21).** `computeDayMoveBreakdown` (`lib/dayMoveBreakdown.ts`) describes every option row by its NET per-unit quote (Σ sign × leg price × leg ratio, credits negative), never by its first leg; a leg without a live mark and prior close drops the quote labels to `IB daily` / `reqPnLSingle`. The % column is the row's P&L over the absolute net close value for stocks and options alike. When IB's reqPnLSingle daily and the quoted move disagree in sign the row carries `pnlFlag` (`IB≠QUOTE`, title explains both figures), rendered by `PnlBreakdownModal` as `.pb-quote-flag`. Tests: `day-move-breakdown-net-combo.test.tsx`, `e2e/day-move-breakdown-net-combo.spec.ts`.

**Untraded option = no day move (2026-12-03).** An overnight option position with a leg that has volume 0 and no two-sided book (`hasUnmarketableOptionLeg`) renders Day Chg and Today P&L as `—` with `NO_MARKET_DAY_MOVE_TITLE`, and drops out of the Day Move breakdown, even when `ib_daily_pnl` is present: both ends of that day are broker model marks (IWO 380C: IB daily +$9,597 on a +0.4% underlying). Unknown volume or a missing quote does not trigger it. Tests: `untraded-option-day-move*.test.ts*`.

**Same-day exception:** `entry_date == today (ET)` → yesterday's close meaningless. Day Chg + Today P&L use entry-cost baseline → Today P&L = Total P&L = `MV − EC`. `ib_daily_pnl` ignored same-day.

**Mixed-age combos are not same-day** (2026-09-17). Overnight long + same-session short (SPY 740P held since May, 760P sold today → bull put spread) stamps `basis_source: mixed` and often `entry_date=today`. The same-day identity then prints the overnight leg's entire accumulated P&L as Today P&L (−$162k). `isSameDay` is false for mixed; Today P&L is per-leg: overnight vs prior close, `session_fills` vs fill. Prefer `ib_daily_pnl` when IB already mixed-lot summed. Without that total, require a usable mark and baseline for every leg; any missing contribution makes Today P&L unavailable, never a partial sum. Tests: `mixed-age-combo-today-pnl.test.ts`.

**The exception covers STOCKS as well as options** (2026-08-11). It shipped options-only, so equities opened today kept the close baseline and reported a Today P&L that contradicted their own P&L (QQQ 666 sh @ $717.83, last $718.46: P&L +$421, Today P&L −$1,605). Impls: `getStockDailyChg()` + the stock branch of `getTodayPnlDollars()`, and the `isSameDay` branch in `computeDayMoveBreakdown` (which feeds the Day P&L card — a stock-only carve-out there makes the card disagree with the column it summarises). IB's own `reqPnLSingle` daily P&L for a same-day equity equals `MV − EC` to the cent, so the broker is the tiebreaker. Never reintroduce a stock-only inline copy of Today P&L in `PositionTable` / `MobilePositionList`; both must call `getTodayPnlDollars`. Tests: `same-day-stock-pnl.test.ts`, `e2e/portfolio-same-day-equity-pnl.spec.ts`.

**ONE market value per position (2026-08-26).** `resolveRealtimeMarketValue()` in `lib/positionUtils.ts` is the only real-time market-value walk. Every surface calls it and falls back with `?? resolveMarketValue(pos)`; none re-walks `pos.legs` to accumulate its own. Calling `getTodayPnlDollars` is not enough — the same-day identity is `todayPnl === mv − ec`, so a surface that derives `mv` its own way publishes a Today P&L that contradicts its own total even with the shared helper on the other half. That is what happened to a META 40x short $580 put opened that morning: the mobile card walked the legs off raw `prices[k].last` while `getTodayPnlDollars` resolved the same leg through `resolveRealtimePrice`, which prefers the mid on a wide spread — +$1,097 total against −$103 today. `PositionTab` carried a third walk (unsigned for short stock) and `PositionTable` a fourth. Pinned by `market-value-single-source-contract.test.ts` (no surface accumulates a market value), `same-day-pnl-surface-parity.test.tsx`, and the rendered-DOM property suite `fuzz/same-day-pnl-surfaces.fuzz.test.tsx` — lib-level properties do NOT catch this class, because the lib was self-consistent through both regressions.

### Entry-Date Resolution (`ib_sync.py`)

Strict ordered fallback, MOST → LEAST specific:
0. **session fills covering the WHOLE live position** — net signed session-fill qty == live size means the contract was flat at the session open, so nothing older can be this lot's entry
1. **per-leg** blotter / fill / prev-contract dates (min). Incomplete coverage still wins when any date is overnight, so adding a same-day short to an overnight long does not stamp the combo today
2. trade_log (`ticker|structure`)
3. prev portfolio (`ticker|structure|expiry`, excluding today)
4. **today** ← brand-new positions land here

Journal OCC tickers (`SPY   260918P00740000`) normalize to the underlying root before the contract key is written. **Never use per-ticker blotter fallback.** Test: `test_combo_entry_date.py`.

Step 0 outranks the journal because the journal keeps the EARLIEST date per contract and hands back a prior round-trip's date when a contract is reopened. META 575C 2026-08-28 was closed 2026-08-26, reopened 2026-08-27, and rendered Today P&L -$9,425 against a -$1,750 total. Test: `test_session_open_entry_date.py`.

### Position Cache Refresh

`ib_insync.positions()` returns in-memory cache. TWS push updates `pos.position` immediately but `pos.avgCost` lags while TWS recomputes VWAP server-side. `IBClient.get_positions()` calls the blocking `reqPositions()` (its return is the positionEnd marker; the pinned ib_insync 0.9.86 has no `positionEndEvent`) then waits for finite `avgCost` on every row (1s cap) BEFORE reading. The client contract is [Position Cache Refresh](../../scripts/CLAUDE.md#position-cache-refresh-contract-ib_syncpy). Do not return on the first `positionEvent` — size can arrive before VWAP. Without this, portfolio syncs in seconds after a fill wrote mismatched `(size_new, avg_old)`. Opt out via `get_positions(refresh=False)` for tight read loops. Try/except so gateway hiccups fall back to cache. Tests: `test_ib_client.py::TestPortfolioOperations`, `test_ib_event_waits.py`.

### Per-Contract avg_cost (CRITICAL)

`PortfolioLeg.avg_cost` is **per-contract for options (already × 100), per-share for stocks.** Set by `scripts/ib_sync.py:fetch_positions` from `pos.avgCost` (IB's native per-contract value for OPT) or from the journal lot-matcher's `open_basis / |position_size|`. Both produce the same per-contract unit. The display layer divides by 100 to render per-share.

Code that needs per-contract cost basis must use `leg.avg_cost` directly — NEVER `leg.avg_cost × 100` or `leg.avg_cost × multiplier`:

```typescript
// CORRECT — options:
const costBasis = parsedQty * onlyLeg.avg_cost;  // 65 × $102 = $6,630

// WRONG — options:
const costBasis = parsedQty * onlyLeg.avg_cost * multiplier;  // 65 × $102 × 100 = $663,000 (100× over)

// CORRECT — stocks: multiplier=1, dropping × multiplier is a no-op.
```

Production repro 2026-05-22: USAX 65× Call $45 @ avg $1.02/share = $102/contract, SELL @ $4.00. Pre-fix Est. Realized P&L: −$635,055. Post-fix: +$19,389.45. Regression test: `web/tests/order-tab-close-realized-pnl.test.tsx`.

### Journal Lot-Matched Basis (`scripts/clients/journal_basis.py`)

IB recomputes `pos.avgCost` server-side on every fill including partial closes, so a position that fills in tranches across sessions drifts off its opening basis. `fetch_positions` uses the lookup from `build_journal_basis_lookup`: open-lot dollars keyed `ticker|YYYYMMDD|R|STRIKE` for options and `TICKER|STK` for stocks. A match sets `entry_cost`; otherwise the leg uses `pos.avgCost × position`. The raw IB value stays on `leg.ib_avg_cost`. Options prefer a persisted `open_basis` (written by `journal_rehydrate.py` since 4c85847) and recompute only for older rows and rows the real-time daemon wrote. Opening fills are identified by net quantity sign, not the journal `action` label. AAOI risk reversal, 2026-05-21: closing 50 of 75 contracts left IB's VWAP at $1.34/contract while the journal lot stayed at the original open. A stock recomputes the shares still open and does not keep a persisted `open_basis` from a closed round trip. Which source wins, including a flat gap that must not carry the closed lot, is the basis precedence in [`scripts/CLAUDE.md`](../../scripts/CLAUDE.md#journal-lot-matched-basis).

### Per-Leg P&L
Dollar leg P&L is `marketValue - entryValue` from `resolveLegPnl`. Each side is `sign × |amount|`, so a short's credit and liability stay signed, and the legs sum to position P&L. The Return column's per-leg percentage is that dollar P&L divided by the leg's absolute opening value. It is not return on risk capital. Impl: `LegRow` in `PositionTable.tsx`.

### Open-position Return %
Risk-capital return (`getPnlPct`, `resolveReturnCapital`) is `(MV − EC) / verified risk capital × 100`. The denominator is exact positive `max_risk` for defined-risk; else broker-observed opening margin with full provenance (a bare projected what-if is invalid); debit paid only when it is demonstrably the full maximum loss (including long stock). Without that basis `getPnlPct` stays null. Never divide an opening credit by its absolute premium. Gate 3 and close-out math keep this basis.

The Return column calls `getDisplayReturnPct`. It uses the verified basis when one exists. A multi-leg combo with no verified basis, no blended basis, and a positive signed net entry debit (`resolveLegPnlBasis`) shows return on that debit and labels it `Return on net entry debit`. A single leg, a nonpositive net debit, a missing leg entry, or a blended basis stays blank. That debit is measured opening value, not risk capital.

### Unrealized P&L modal total
The modal's header and TOTAL are `sumUnrealizedBreakdown`, the sum of its rows. The account card keeps IB's `unrealized_pnl`, and `describeAccountDifference` names that figure and the gap under the modal total, because rows use Radon marks and journal basis while IB uses its own marks and VWAP. On the sync side, an option with no two-sided book and an IB-reported volume of 0 takes IB's portfolio mark (`poll_contract_mark`), so a cached last cannot hold it at an old print (IWO 380C, 2026-11-06: 1.95 against IB's 0.8927, $31.7k). Tests: `unrealized-modal-reconciles-rows.test.tsx`, `test_option_untraded_broker_mark.py`.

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

**A one-sided book still bounds an option mark.** The relay will not restore a remembered session mark above a live ask or below a live bid, and `resolveRealtimePrice` drops an option last that crosses a one-sided book in favour of the sync (IB portfolio) mark (IWO 380C 2026-12-03: stale mid C$2.50 against a live 0.75 ask, $75k vs IB's $16k). Test: `option-mark-above-live-ask.test.ts`.

**A non-positive `last` is not a price.** `resolveSingleLegLastPrice` (`web/lib/orders/orderDisplay.ts`) rejects zero/negative lasts instead of rendering them; a mark that fell back to the previous session's close carries `isPreviousClose: true` and must render visibly marked as such, never as a live last (06b77c64, R-607/R-608).

**Forward-priced indices (VIX) underlying.** VIX options settle against the VIX FUTURE for their OWN expiry, not cash spot — so an underlying/spot for a VIX option position must come from `resolveUnderlyingSpot()` (`lib/impliedValue.ts`): `prices[ticker].fwdCurve[YYYYMMDD]` → front-month `fwd` → cash `.last`, gated on `isForwardPricedIndex()` (only `VIX`; SPX/NDX/RUT are cash-settled). NEVER resolve a VIX option's underlying as plain `prices[ticker].last` — that shows spot (~15) for an August spread whose real underlying is the August future. The relay publishes the per-held-expiry curve in `prices[ticker].fwdCurve`; `resolveSpot()` already prices BS legs off it. Commit e02f4bd.

### Exposure Delta Sign
Normalize provider option delta to canonical option delta first, then apply position direction. LONG Call -> +, SHORT Call -> -, LONG Put -> -, SHORT Put -> +. Positive provider put deltas may be call-equivalent; convert with `delta - 1` before applying LONG/SHORT. Impl: `web/lib/exposureBreakdown.ts`.

### Implied (Black-Scholes) Value
TS port of `scripts/scenario_analysis.py:192-226`, verified to 4-decimal Python parity.

| Input | Source order |
|---|---|
| **S** | `prices[ticker].last` → `prices[optionKey].undPrice` → `(bid+ask)/2` |
| **σ** | `prices[optionKey].impliedVol` → bisection on `close` (T_yest = T+1/365) |
| **K** | `leg.strike` |
| **T** | `(expiry@16:00 ET − now) / 365 days` |
| **r** | `useRiskFreeRate()` → FRED DFF, 24h cache, fallback 0.0 |

Combo: signed sum across legs. Files: `web/lib/blackScholes.ts`, `impliedValue.ts`, `useRiskFreeRate.ts`. Columns gated on `positions.some(p => p.structure_type !== "Stock")`.

### Position Structure (`detect_structure_type()`)
Stock→equity. Long Call/Put→defined. Short Call/Put→undefined. Spreads→defined. Synthetic/Risk Reversal→undefined. Long Straddle→defined. Covered Call→defined. All-long combo→defined. Mixed-direction all-option combo where, per right, long qty ≥ short qty→defined, with exact expiry max loss from `_defined_option_combo_max_risk` (piecewise-linear evaluation at spot 0 and every strike; `scripts/ib_sync.py`, ca853a3c). Unrecognized→complex (→Undefined Risk table).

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

`assessMargin()` is pure — derives on client from `portfolio.account_summary`. Toast in `WorkspaceShell.tsx`; `prevMarginLevelRef` fires only on transition to higher rank (`none < warning < critical`). Dismiss via `×`. **Never auto-dismiss** (`addToast(..., 0)`). Tests: `web/tests/margin-warning.test.ts` (12), `web/e2e/margin-warning-toast.spec.ts` (6).
