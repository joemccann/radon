# Radon Web — CLAUDE.md

Frontend rules and correctness invariants for the Next.js app. Loaded automatically when cwd is anywhere under `web/`. The project root `CLAUDE.md` covers cross-cutting rules + the operator surface; this file covers everything UI-specific.

---

## Error presentation

P&L share timing: `orders/stockEntryTime.ts` matches stock executions by broker conId, consuming earlier closes before pairing the target close with opening lots. Fully matched history supplies the earliest consumed timestamp independently of existing price/P&L math. Missing identity/history remains unknown. `/api/share/pnl` derives duration from timestamps, preserves timestamp-only rows, and labels Pacific time with its actual PST/PDT offset; same-day date-only entries never invent intraday duration. Regression: `share-pnl-stock-timing.test.ts`, `share-pnl-timing-render.test.ts`, and the pictured TQQQ case in `mobile-executed-journal.spec.ts`.

Request, refresh, broker, validation and action errors use `RequestError` / `ErrorToast` (or the shared toast system), never inline banners. Preserve retry and retained-data guidance. Fatal framework fallbacks, financial risk conditions and stored diagnostic records are explicit exceptions; see `docs/reviews/2026-09-17-toast-errors.md`.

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

API routes do not read snapshot state from `data/`. Sources of truth are Turso and IB. Snapshot routes read through `dbFirstRead` (`lib/dbFirstRead.ts`): a valid, non-degraded DB row is served and remembered under its `label`; a failed, timed-out, absent, future-dated or degraded read serves the last good entry (`source: "memory"`). `fresh` is always computed from the served read's own timestamp, so memory keeps a panel rendering through an outage and never makes dead data look current. A per-ticker read must put the ticker in its `label`. The key also carries the demo scope and DB URL, so a demo-scoped caller never receives memory stored for the operator. Memory starts empty on restart: that outage serves the route's missing state, never disk. Python keeps writing the JSON files for Python readers. Contract and reasoned allowlist: `tests/api-routes-no-disk-snapshot-contract.test.ts`.

`GET /api/ticker/news` tries Unusual Whales first. The Yahoo fallback is one search GET. The chart host does not carry headlines and is not called (PERF-085). Budget: `tests/ticker-news-yahoo-budget.test.ts`.

## Assistant catalog pin

Every `web/app/api/**/route.ts(x)` must `export const radonCapability` (`read` | `read.spawn` | `mutate.workspace` | `mutate.trading` | `admin` | `internal`, or a method map of those). Unclassified routes fail `web/tests/assistant-catalog-pin.test.ts`. New GET indicator routes are usually `"read"`. Chat `list_apis` / `call_api` are derived from those pins plus `scripts/api/assistant_catalog.py` (freshness: `web/tests/assistant-catalog-freshness.test.ts`). Do not add a third handwritten catalog. FastAPI twins (example: `/api/streaks` vs `/streaks/{ticker}`) are advertised as the FastAPI path. Next-only routes need a static loader in `web/lib/assistant/nextLoaders.ts`. A callable pin (`read` / `read.spawn` / `mutate.workspace`) auto-exposes the route to chat `call_api`: the only exclusion is `DENY_PREFIXES` in `web/lib/assistant/catalogBuild.ts`, and FastAPI `mutate.workspace` pins are operator-gated automatically (`isOperatorOnly`). Pin `internal`, `admin`, or `mutate.trading` when chat must never call the route.

**Offline-fallback exception (SW only, shipped 2026-07-22).** The service worker intercepts HTML navigations plus an allowlisted `/api` GET set NETWORK-FIRST. Cache Storage (a separate store from the HTTP cache the contract targets) is written on ok responses with real payloads and read ONLY when `fetch()` rejects (network failure) — never on `res.ok === false`, never as a race/timeout. Offline-served responses carry `X-Radon-Offline: 1` + `X-Radon-Cached-At`. Online behavior is byte-identical; `force-dynamic` + `no-store` remain mandatory and untouched. Decision logic lives in `web/public/sw-decisions.js`, pinned by `web/tests/sw-decisions.test.ts` + `web/tests/sw-smoke.test.ts`. Details that bite:

- Degraded 200s never enter the cache: `missing: true` bodies and per-route `API_BODY_VALIDATORS` (scanner needs `scan_time`, ticker-info needs non-empty `uw_info`) protect last-known-good from being overwritten by a 200-shaped failure.
- Cache schema version is folded into the pages/api cache NAMES (`radon-{pages,api}-<SW_VERSION>`); bump `SW_VERSION` in `sw-decisions.js` to invalidate. `radon-static-v1` is deliberately unversioned (cached offline HTML must keep finding its old hashed chunks) and bounded by `MAX_STATIC_ENTRIES` with the precache protected.
- Sign-out purges pages+api caches: `SignOutCachePurge` (mounted in `Providers`, needs Clerk context) posts `radon-clear-caches`.
- UX: `OfflineBanner` in WorkspaceShell ("OFFLINE · showing last known data · as of HH:MM:SS"); pure reducer in `lib/offline/offlineStatus.ts` — navigator events AND SW offline-served responses share a 2s enter debounce, 2 fetch failures in 45s trip, any success clears instantly. While offline: degraded banner suppressed (`deriveLiveDataError`), sidebar reads OFFLINE (not RELAY OFFLINE), mobile chip OFF. Hooks emit signals via `lib/offline/offlineSignals.ts` — HTTP 4xx/5xx are NOT offline signals (server reachable = online).
- Harness rule: settle every dispatched SW handler in tests — an un-awaited handler promise becomes an unhandled rejection that fails CI with all tests green (2026-07-22 repro).

---

## Combo / BAG Order Guardrails

1. **Never map combo `Order.action` from debit vs credit.** IB combo legs define structure. SELL envelope reverses legs. For entry: keep envelope BUY, preserve per-leg actions.
2. **`ComboLeg.action` = structure, not direction.** Always `LONG → BUY`, `SHORT → SELL`. Flipping causes IB error 201.
3. **Structure change → invalidate manual net price.** Recompute from normalized combo quote on single-leg ↔ combo transitions.
4. **Combo natural market uses cross-fields:** BUY combo pays ASK on BUY legs, BID on SELL legs; SELL combo receives BID on BUY legs, ASK on SELL legs. Impls: `computeNetOptionQuote()`, `ComboOrderForm.netPrices`, `resolveOrderPriceData()`.
5. **Trace path before fixing:** chain builder → `/api/orders/place` → FastAPI bridge → `scripts/ib_place_order.py`.
6. **Required regressions:** unit (action/ratio/net-price), browser (displayed net + submitted payload).
7. **Closing-trade detection (2026-05-20).** `OrderRiskLeg.coveringLongContracts` tells risk model how many contracts of the exact same option are held LONG. SELL with `coveringLongContracts >= effectiveContracts` short-circuits to `maxLoss: 0`. SELL with `coveringLongContracts < effectiveContracts` flags only excess (M−N) as naked. Without this, every SELL-to-close of a long call triggered false "Uncovered short call". Now consumed internally by `useOrderRisk`; surfaces don't construct it by hand.
8. **Order placement must await IB acknowledgement.** `scripts/ib_place_order.py` polls the order/status permanent ID and broker status for up to 12s on combo orders (6s on single-leg). An unacknowledged order returns `indeterminate: true`; FastAPI preserves its identity and returns 504 `ORDER_INDETERMINATE`. Next.js retains the idempotency key for both this structured response and transport aborts, including the reconciliation detail on duplicate responses. Check open orders before re-placing. FastAPI placement budget is 25s; Next.js `radonFetch` budget is 30s.
9. **Do not infer a routing limitation from `PendingSubmit`.** No acknowledgement proves neither rejection nor a structure-specific IBKR defect. Preserve the observed status, permanent ID and broker error details; never advise splitting a spread into individual legs solely from a confirmation timeout.
10. **3-leg seagull labels (2026-07-22).** `detectStructure` (`lib/optionsChainUtils.ts`) names the same-expiry seagulls: SELL put + bull call spread → "Risk Reversal Call Spread"; SELL call + bear put spread → "Risk Reversal Put Spread". Leg order independent. Any other 3-leg shape (mixed expiries, long financing leg, wrong-direction vertical) keeps the generic "3-Leg Combo". The label flows to the builder title, confirm description, and `/orders` combo rows (`openOrderCombos` exact-matches the 2-leg "Risk Reversal" only — the new names don't collide).
11. **Quote-staleness submit gate (REL-236).** `lib/order/quoteSubmitGate.ts` disarms transmit when the quote timestamp is older than `QUOTE_SUBMIT_MAX_AGE_MS` (5m, matching the telemetry CLOSE relabel) or `feedConnected === false`; a missing or unparseable timestamp leaves the gate open. Wired into `SingleLegOrderTicket` and `ModifyOrderModal`, on top of `okToSubmit` and the unbounded-loss acknowledgement — a surface passing those two can still be disarmed here.

### Order-Risk Chokepoint (2026-05-26)

Three production bugs in eight days (AAOI risk reversal, WULF bull call spread, RR covered call) shipped wrong risk math at the portfolio/order seam — each fix surgical to one surface, each followed by the next surface re-discovering the same gap. The chokepoint pattern eliminates the bug class structurally.

1. **Every order surface MUST render `<OrderRiskGate>`** from `@/lib/order/risk`. The gate owns `useOrderRisk` + `<OrderConfirmSummary>` + (future) telemetry. Wire it with `input` (an `OrderRiskInput`) + `portfolio` + `surface` (kebab-case tag for the telemetry buffer).
2. **`<OrderConfirmSummary>` only accepts `AugmentedOrderSummary`** — a branded type that can be produced ONLY by `useOrderRisk`. Plain literals fail typecheck; `as` casts trip a dev-mode runtime assertion.
3. **`computeOrderRisk` and `augmentOrderLegsWithPortfolioCoverage` are module-private** under `web/lib/order/risk/internal/`. ESLint blocks direct imports (`no-restricted-imports`). Tests reach them through `web/lib/order/risk/__test_only__.ts`, which is exempt via the global `tests/**` + `e2e/**` ignore.
4. **Pending UX is mandatory.** `portfolio === undefined` → `coverageStatus: "pending"` → skeleton "Coverage indeterminate — portfolio resolving". `portfolio === null` → `coverageStatus: "no-portfolio"` → skeleton "Coverage indeterminate — portfolio not in scope". Parent surface MUST disable submit when `state.okToSubmit !== true`. `okToSubmit` gates on coverage resolution ONLY (2026-07-21): an UNBOUNDED / undefined-risk verdict stays submittable with the Gate 1 warning rendered — Gate 4 (no naked shorts) was disabled 2026-04-30, and desktop surfaces never hard-blocked it. **Ticket-rail acknowledgement (2026-08-26).** The chain ticket and the mobile ticket add a client-side acknowledgement ON TOP of `okToSubmit`: when `summary.maxLossUnbounded` is true, transmit stays disabled until the operator ticks an ack that names where the position turns loss-making and what it costs at zero (figures from `lib/order/payoff.ts`, exact intrinsic arithmetic). This never loosens `okToSubmit` and never blocks a bounded order; it is enforced in the submit handler as well as on the button, and resets whenever the operator leaves review or changes price / quantity / structure / legs. Tests: `chain-transmit-gate.test.tsx`, `mobile-ticket-transmit-gate.test.tsx`.
5. **Close-out branch.** Pass `closeOut: { entryCostDollars }` on the input to short-circuit max-loss/max-gain (both 0 by construction; the order adds no new exposure) and surface proceeds + realized P&L instead. The hook owns the cost-basis convention (`avg_cost` is per-contract for options, per-share for stocks); surfaces just hand the dollar number. **A close is BOTH directions:** SELL-closes-a-LONG (proceeds positive, `entryCostDollars` positive) AND BUY-closes-a-SHORT (proceeds negative = a debit, `entryCostDollars` negative = the original credit, so `pnl = proceeds − entryCost = credit − debit`). `lib/order/positionTrade.ts` is the canonical single-leg/combo implementation of both. `OrderTab` re-invents single-leg detection inline (`isClosingLong` + `isClosingShort`) — keep both branches; a missing short branch makes a buy-to-close show OPENING risk (commit d0c8122 fixed exactly that for a VIX/short-put close). The confirm summary also renders a SIGNED realized-P&L percentage computed off the ABSOLUTE entry basis (`|entryCostDollars|`), with short-cover polarity handled so covering a short reports the credit-vs-debit result, not a sign-flipped one (7407dda3). **Mixed-basis combos still realize** (2026-10-16): `resolveClosingBasis` sums each leg's signed measured basis, so a combo whose legs disagree on `basis_source` (T-315) reports Est. Realized P&L on close; it is null only when a leg has no measured basis. T-315's refusal still governs capital, average entry and return. **ModifyOrderModal combo SELL must use the same closeOut path** when the BAG matches a held combo (structure legs + ratios, qty ≤ held units). Without it, covering the short call with the held long call of a risk reversal reports phantom Max Gain ≈ put-strike notional and Max Loss = round-trip cost (CBRS 2026-08-21: $1,035,835 / $4,165). A SELL BAG that is only a subset of a larger grouped position takes the same close-out path: `findHeldSubsetForClose` matches the order's exact contracts and ratios, reserves only those legs' remaining working quantity, and passes that subset's signed basis. Whole-position matching alone leaves the modify on the opening-risk preview. A chain ticket that omits `closeOut` is still that close when `inferHeldContractCloseOut` matches one option leg to the exact held contract: SELL against held LONG, or BUY against held SHORT, and the order quantity is at most the held count. Quantity above the holding is not split into a close plus an opening excess; the whole order stays on the opening path. Realised P&L uses per-contract `avg_cost` (already times 100), signed negative when covering a short, and is withheld when matched legs disagree on `basis_source` or any `avg_cost` is not finite. The inferred path turns the chain's signed `totalCost` into proceeds by negating it. `summary.closeOutAction` is the leg action, and the chain header and transmit button read Sell to Close or Buy to Close. `resolveCorrelationOrderContext` uses the resolved `closeOutAction` as well as a declared `closeOut` to classify the trade as reducing exposure, so an inferred close does not show the add warning on a breached cluster.
6. **Order-internal netting BEFORE held coverage (2026-07-22).** `augmentOrderLegsWithPortfolioCoverage` pass 0 pools the order's own BUY contracts per right+expiry and nets them against the order's SELL legs FIRST; held options/stock cover only the naked residue. Without this, a self-contained bull call spread built while ALSO holding a long call of the same expiry got the held long injected on top of its own cover → net-long-calls synthetic → phantom "Max Gain: UNBOUNDED" (SPCX repro). Strike-agnostic on purpose: any 1:1 long-vs-short of the same right/expiry cancels the tail slope.
7. **Covered-call presentation (2026-07-21).** A single-leg SELL C fully covered by held stock gets `marginImpact.requirement: 0` (margin kind `stock-covered-call` — the shares are the already-margined collateral; the buy-write's maxLoss is pre-existing stock risk, NOT margin consumed by the order) and a `summary.coverageNote` ("COVERED CALL: 25 short calls covered by 2,500 held shares @ $169.86 …"), rendered by `<OrderConfirmSummary>` as an `.order-confirm-coverage` chip on every gated surface. Partial cover deliberately stays on the naked path (unbounded + Reg-T naked estimate). Tests: `covered-call-order-summary.test.tsx`.

**Surfaces wired:** every order-entry surface in the app routes through `<OrderRiskGate>` (grep for the component to enumerate). Telemetry: per-render traces in `sessionStorage` under `radon:order-risk-traces`; inspect via `dumpOrderRiskTraces()` in DevTools.

**`OrderRiskInput` discriminated union (2026-05-26).** Two variants:

- `OptionOrderRiskInput` — `chainLegs`, `netPremium`, augmentation pipeline, stock-cover folding. Six surfaces use this (chain, OrderTab×2, InstrumentDetailModal, IndexOptionOrderForm, ModifyOrderModal, mobile ticket). `type: "options"` is optional for backwards compatibility — absent means options.
- `LinearOrderRiskInput` — `action`, `quantity`, `limitPrice`, `multiplier`, `instrument: "stock" | "future"`, optional `heldQuantity` (LONG) / `heldShortQuantity` (SHORT). Two surfaces (`FuturesOrderForm`, `BookTab.StockOrderForm`). SHORT linear → UNBOUNDED + Gate-1; LONG linear → bounded by price-to-zero × multiplier × qty; SELL-against-held-LONG or BUY-against-held-SHORT → close-out branch with realised P&L. Routes through `computeLinearRisk` in `lib/order/risk/internal/`.

**Selected-leg closes (2026-10-12).** `PositionTab` checkboxes address original held leg indices independent of table sorting. `TradeTarget { kind: "legs", indices }` is close-only: `resolvePositionTradeTarget` validates the subset, reduces its contracts by GCD, and derives signed selected-leg basis with provenance (unknown/mixed remains unavailable). One selected leg routes as OPT, multiple legs as BAG with original structure actions and a SELL envelope. `PositionTradeTicket` quotes only the subset with ratio-weighted cross-fields and previews both closing and retained legs. `selectedLegReservations` subtracts matching economic close contracts from working OPT/BAG orders using remaining quantities; unresolved orders or incomplete same-ticker option identities disable the selected close. The risk gate still receives the complete portfolio and exact economic closing legs, allowing unchanged preexisting exposure but blocking newly uncovered retained shorts. Broker changes to contract identity or quantity invalidate the selection and ticket. Confirmation requires the root relay and broker to be connected without market-data degradation; the canonical quote-age gate checks the oldest selected quote again at the request. Tests: `position-trade-selected-legs.test.ts`, `selected-leg-reservations.test.ts`, `position-tab-selected-legs.test.tsx`, desktop/mobile `selected-leg-close` E2E.

**Phase-2 IB what-if margin (2026-06-29, ships behind `NEXT_PUBLIC_WHATIF_MARGIN_ENABLED`, default OFF).** `useOrderRisk` stays a pure sync `useMemo`; the async layer lives ONLY in `OrderRiskGate`, which calls `useWhatIfMargin(input, state, enabled)`. The hook fires a real IB `whatIfOrder` round-trip ONLY for a genuine undefined-risk multi-leg combo whose client-side Reg-T estimate came back null (the "UNAVAILABLE — IB what-if required" case): predicate is `coverageStatus==='resolved' && marginImpact!=null && marginImpact.requirement===null && !linear && !closeOut && chainLegs.length>1`. Debounced ~400ms on a STRUCTURAL key (`internal/whatIfKey.ts`) that EXCLUDES price, abort-on-change, `useRef` success cache → one round-trip per confirm, not per keystroke. Path: `/api/orders/whatif` → FastAPI `POST /orders/whatif` (authenticated, not exempt) → `ib_place_order.py --whatif` → `IBClient.what_if_order` (bounded `asyncio.wait_for` timeout=8). Success merges via `mergeWhatIfMargin` (brand-preserving spread — NEVER `as`-cast a hand-built `marginImpact` elsewhere) into `source:'ib-whatif'`, rendered with an "IB margin" tag; loading shows "Calculating IB margin…"; error/withheld reverts to the existing UNAVAILABLE text. **Informational only — never flips `okToSubmit` (which gates on coverage resolution only; Gate 1 renders as an advisory warning).** Live verification needs an authenticated gateway during market hours before the flag is flipped. Plan: `tasks/ib-whatif-margin-plan.md`.

**Property-based fuzz suite (`web/tests/fuzz/`).** `fast-check`-powered. Five properties pin the seam: P1 (long calls cover short calls → bounded), P2 (long stock covers short calls → bounded + finite), P3 (single-leg quantity linearity — `maxLoss(N) = N × maxLoss(1)`), P4 (coverage monotonicity — adding LONG cover never increases maxLoss), P5 (null portfolio ≡ empty portfolio). Seed `42` in CI, `RADON_FUZZ_RANDOM=1` for local exploratory runs. Full plan: `tasks/order-risk-chokepoint-refactor.md`.

### IB Error Message Rendering

IBKR rejection text embeds literal `<br>` tokens. `web/lib/orderError.ts:formatOrderError` normalises every variant to `\n` BEFORE prefix-stripping. `.order-error-detail` in `globals.css` uses `white-space: pre-line`. Never use `dangerouslySetInnerHTML` for IB text.

## Cancel / Modify Failure Propagation

1. **Use subprocess with original clientId.** Master (0) sees all orders but can't modify (Error 10147/103). `ib_order_manage.py` reconnects as original.
2. **Clear VOL fields before modify.** Reset `volatility`/`volatilityType` to IB sentinels (`1.7976931348623157e+308` / `2147483647`) to avoid Error 321.
3. **Confirm against refreshed open-order snapshot**, not stale `Trade`. Absence from open orders is not a cancel: ib_insync also drops Filled orders. `classify_cancel` names the outcome from executions matched by permId (orderId + clientId fallback). Only `cancelOutcome=cancelled` means gone with no execution. `/orders/replace` places the replacement only for that outcome; filled, partial, unknown, or still-working raises `CANCEL_NOT_CONFIRMED`. **IB error 202 on a combo replace is the cancel acknowledgement, not a reject** (4c34bc02): it is `acked` for `classify_cancel`, then named from executions. See `docs/incident-runbook.md#combo-replace-ib-202-cancel`.
4. **Preserve upstream error detail.** Subprocess JSON → FastAPI `detail` → Next.js. Never collapse to 500.
5. **Required regressions:** unit, route, browser.
6. **A permId names the order.** When `permId` is sent, `find_modify_trade` does not fall back to orderId. `/orders/modify` returns 422 `ORDER_MODIFY_IDENTITY_MISMATCH` when the two ids name different working orders, and nothing is transmitted.
7. **Partially filled orders are edited in REMAINING quantity, transmitted as NEW TOTAL.** The operator edits the remaining (working) quantity — that's what the ticket prices and previews — but IB's modify takes the new TOTAL, which includes contracts already filled. `web/lib/orders/modifyQuantity.ts` (`filledQuantity`/`remainingQuantity`/`toIbTotalQuantity`) owns the translation; sending the remaining figure straight through silently shrinks the order by everything already filled. Tests: `modify-partial-fill-quantity.test.tsx`. Turning overnight routing on or off is not this in-place edit. That path cancels the working order and places a new one. The rule is in [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#cancel--modify-scripts-side).

---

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

`ib_insync.positions()` returns in-memory cache. TWS push updates `pos.position` immediately but `pos.avgCost` lags while TWS recomputes VWAP server-side. `IBClient.get_positions()` calls the blocking `reqPositions()` (its return is the positionEnd marker; the pinned ib_insync 0.9.86 has no `positionEndEvent`) then waits for finite `avgCost` on every row (1s cap) BEFORE reading. The client contract is [Position Cache Refresh](../scripts/CLAUDE.md#position-cache-refresh-contract-ib_syncpy). Do not return on the first `positionEvent` — size can arrive before VWAP. Without this, portfolio syncs in seconds after a fill wrote mismatched `(size_new, avg_old)`. Opt out via `get_positions(refresh=False)` for tight read loops. Try/except so gateway hiccups fall back to cache. Tests: `test_ib_client.py::TestPortfolioOperations`, `test_ib_event_waits.py`.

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

IB recomputes `pos.avgCost` server-side on every fill including partial closes, so a position that fills in tranches across sessions drifts off its opening basis. `fetch_positions` uses the lookup from `build_journal_basis_lookup`: open-lot dollars keyed `ticker|YYYYMMDD|R|STRIKE` for options and `TICKER|STK` for stocks. A match sets `entry_cost`; otherwise the leg uses `pos.avgCost × position`. The raw IB value stays on `leg.ib_avg_cost`. Options prefer a persisted `open_basis` (written by `journal_rehydrate.py` since 4c85847) and recompute only for older rows and rows the real-time daemon wrote. Opening fills are identified by net quantity sign, not the journal `action` label. AAOI risk reversal, 2026-05-21: closing 50 of 75 contracts left IB's VWAP at $1.34/contract while the journal lot stayed at the original open. A stock recomputes the shares still open and does not keep a persisted `open_basis` from a closed round trip. Which source wins, including a flat gap that must not carry the closed lot, is the basis precedence in [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#journal-lot-matched-basis).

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

---

## Component Cheat Sheet

| Tab | Key Files | Notes |
|---|---|---|
| **VCG** | `useVcg.ts`, `vcg_scan.py`, `data/vcg.json` | RO: VIX>28 + VCG>2.5. EDR: VIX>25 + VCG 2.0–2.5. BOUNCE: VCG<-3.5. VVIX = amplifier, not gate. `POST /vcg/{scan,share}`; scan admission via `SCAN_GATES` (120s cooldown serves cache, 60s failure backoff returns 429). Autonomous 5-min via `radon-vcg-refresh.timer`. 15min banner window. |
| **GEX** | `useGex.ts`, `gex_scan.py`, `data/gex.json` | UW: `call_gex` positive, `put_gex` negative, `net = call_gex + put_gex` (no negation). Levels: GEX Flip, Max Magnet, Max Accelerator, Put/Call Wall. Bias: BULL/CAUTIOUS_BULL/NEUTRAL/CAUTIOUS_BEAR/BEAR. |
| **RV Ratio** (`/options/rv-ratio`) | `useRvRatio.ts`, `rv_ratio_scan.py`, Turso `rv_ratio_snapshots` | Per-asset 252-session realized vol ÷ SPY with ±1σ band + divergence regime (`in_band/elevated/decoupled/compressed`). GET is Turso-first (`dbFirstRead`); a missing/stale snapshot fires exactly ONE synchronous scan POST (600s FastAPI cooldown, no polling). Freshness is session-relative to the **last COMPLETED ET session** (`lastCompletedSessionDate`, 16:00 ET boundary) — intraday, yesterday's close is current; never mark a snapshot stale for lacking today's in-progress candle. Plan: `tasks/archive/rv-ratio-indicator-plan.md`. |
| **CRI / Regime** | `criStaleness.ts`, `regime` route triggers `cri_scan.py` | Stale if `data.date != today` OR (market_open AND mtime>60s). CRI `history` carries ~251 days; chart slices for display; statistical windows are explicit constants. |
| **Regime share cards** | `regimeShareReading.ts`, `ShareReportModal` `shareBody`, `scripts/api/regime_share.py` | Share to X posts the live CRI the page shows (`{live}`); FastAPI validates it and `generate_regime_share.py --live-overlay` lays it over the scan snapshot. No live reading = snapshot cards. |
| **Regime market-closed** | `RegimePanel` | Use `data.{vix,vvix,spy}` only. `activeCorr = data.cor1m`. `liveCri / intradayRvol = null`. Don't update VIX/VVIX timestamps. COR1M = DAILY. |
| **Regime day-change** | `.regime-strip-day-chg` | VIX/VVIX/SPY: WS `last` vs the previous SESSION close, resolved by `resolvePreviousSessionClose()` off `data.history` and anchored to `lastCompletedSessionDate()`; the WS `close` is the fallback only when the payload has no history. Never `data.{vix,vvix,spy}` — that is the scan-time SPOT, and using it rendered VIX -11.35% on a +1.65% day (2026-08-28). A history too old to reach the session yields no baseline (R-200). RVOL: `intradayRvol - data.realized_vol`. COR1M: `data.cor1m_5d_change`. Arrow right of change via `display: flex; gap: 4px`. |
| **Regime history** | `CriHistoryChart.tsx` | 20 sessions, 440px, dual axis: VIX + VVIX left, RVOL + COR1M right. A new series, formatter, or guide-line identity does not rebuild the SVG when plotted values are unchanged (PERF-091). A changed value still rebuilds. |
| **CRI spread zoom** | `RegimeRelationshipView.tsx`, `regimeRelationships.ts` | "Correlation Risk Premium" on `/regime/cri`: presets (`1M/3M/6M/1Y/All`, default `1Y`) + brush minimap (hand-built pointer events, no `d3.brushX`). `Z_SCORE_WINDOW=20` scoped to full history, not visible slice. Brand tokens, 4px radius. |
| **Options Chain sticky header** | `OptionsChainTab.tsx` | Three required CSS rules: `background: var(--bg-panel-raised)` on `.chain-header`+`.chain-side-label`; `position: sticky; top: 0`/`top: 24px`; `.chain-grid thead { position: relative; z-index: 10 }`. `prefillLabelForSource` maps `src`: `vol-cone` -> `PREFILLED FROM VOL CONE`, `leap` -> `PREFILLED FROM LEAP SCAN`, `theta`/`theta-harvester` -> `PREFILLED FROM THETA HARVESTER`, anything else -> `PREFILLED FROM LINK`. The neutral fallback is deliberate (R-414): the old default attributed an ABSENT or misspelled `src` to Theta Harvester, so a hand-edited or shared `?legs=` URL carried a scanner verdict no scanner produced - `thetaOrderHref` therefore now emits `src=theta` to keep its own label. The label only renders when the URL also carries `legs`, so the ticker-level scanner links (`src=flow|discover|strength|garch`) never reach it - those payloads name no contract, so they open the chain ladder with an empty ticket. |
| **VOL CONE** | `VolConePanel.tsx`, `lib/volCone.ts` | Selected-name analysis; ticker / OPEN TRADE open the listed long strangle or ATM straddle via `volConeOrderHref`. |
| **Column visibility** | `useColumnVisibility(tableId, defaults)` | `localStorage` keyed `radon:columns:<tableId>`. Buckets: `positions-{defined,undefined,equity}`, `orders-open`, `options-chain`. `<ColumnsToggle />` left of filter input. Chain columns live in `lib/chainColumns.ts` (one map, puts mirrored, Bid→Mid→Ask kept in reading order); entries with `group` get All/None; `floating` pins the menu `position: fixed` because the cockpit toolbar scrolls horizontally. Greeks, IV, bid/ask IV, model price come from the relay's `applyOptionComputation` (`scripts/ib_tick_handler.js`); rho is Black-Scholes (`bsRho`) since IB publishes none. |
| **Fill Toasts** | `lib/fillToasts.ts` (pure), `lib/useFillToasts.ts`, mounted in `WorkspaceShell` | Toasts are COALESCED per order via `upsertToast` (one running toast per order group, message updated in place — not one toast per execution); the `onNewFills` callback wired in `WorkspaceShell` to `portfolioSyncNow` is a load-bearing seam — removing it leaves the portfolio stale after a fill (88dd94ab, aad3e06b; tests `use-toast-upsert.test.tsx`, `fill-driven-portfolio-refresh.test.tsx`). Dedupe key strips IB execId correction suffix; first payload of a browser session primes silently (no load storm); seen set persists to sessionStorage; route-nav remounts restore the baseline and DIFF their first payload so mid-navigation fills still toast. Demo suppressed. sessionStorage access is SecurityError-safe. Tests: `fill-toasts*.test.*`. |
| **Company tab short stats** (2026-07-21) | `CompanyTab.tsx`, `useShortAvailability` (60s module TTL cache), `app/api/ticker/info/route.ts` | Three KEY STATISTICS cells: Shortable Shares (IB tick 89) + Borrow Fee (UW fee_rate) via `/api/short-availability` (probe gated on Info deck open, never for indexes); Public Float from UW `shorts/{t}/interest-float/v2` folded into the info-route cache with `short_float_checked_at` (24h recheck; structurally-empty tickers don't refetch per HIT). Missing data renders "---". ETFs keep borrow cells, drop float; indexes get none. |
| **Margin Warning Toast** | `marginWarning.ts`, `WorkspaceShell.tsx` | Stage 1 — threshold-derived from `portfolio.account_summary`. Persistent toast, fires only on transition to worse rank. |
| **Cash Flows** (on `/orders`) | `scripts/cash_flow_sync.py`, `useCashFlows.ts` | IBKR `CashTransaction` rows (deposits/withdrawals/dividends/interest/fees/withholding). Reads `IB_FLEX_NAV_QUERY_ID`. Idempotent on `transactionID`. **Cadence: the sFTP-delivered Activity statement, `radon-flex-pull.timer` Tue..Sat 07:30 ET -> `flex_delivery_ingest` -> `cash_flow_sync --from-file`, the only path that writes `cash_flows`. The monitor daemon's `CashFlowSyncHandler` is NOT registered since 2026-09-02 (a weekday SendRequest is off by policy).** Throttle backoff on Flex 1018 only (90s→5m→15m→1h capped); 1001/1009 take the bounded soft lane, 1019 is not-ready. **Sync lozenge**: route surfaces `last_synced_at` + `sync_status` from `service_health.cash-flow-sync`, written by that ingest (`ok` after a successful `--from-file` run or an already-applied duplicate statement, `error` with the exit code when it fails); amber when `is_throttled`, red `--fault` for other errors, calm `--ok` when healthy. Don't manually retry — every Flex request during throttle pushes the reset further out. **1025** ("Too many failed attempts") is an undocumented token lockout, not 1018: exit 15, 7-day shared sidecar (`utils.flex_embargo`), TWR and `/performance/background` must not SendRequest. Recover with `--from-file`. |
| **Dashboard** (overhauled 2026-08-09 from the Claude Design mock) | `dashboard/DashboardSurface.tsx` + sibling components; lib `clearOverview.ts` | **KPI strip + 1.2fr/1fr grid.** Strip: Net Liq / Today P&L / Buying Power (bar = available_funds/EWL) / Margin Used (maint/NLV, tone via `assessMargin`). Left: `DashboardNewsFeed` (paginated list, tag bar, lightbox, bookmarks) on ALL viewports — sticky with internal scroll (static/unclamped ≤1280px and on mobile shell). A FeedPanel featured-story variant shipped and was reverted same-day (operator prefers the plain list). Right: `ScannerHero` theta/vol-cone pill tabs (theta is kept fresh by `radon-signals-refresh.timer` — 15min during ET trading hours — and the cone by `radon-vol-cone{,-intraday}.timer`; `formatScanSample` dates any sample not from today so a stale scan can't read as fresh; only active tab polls; other scans on `/scanner`; the cone tab lists `hits` only — cheap wings / cheap ATM — with the score bar filled from `coneFillPct` so the p10 floor reads full, and the expiry track is `minmax(0,108px)` — the shrink absorber, or WING %ILE/REGIME overflow the panel) above the quadrants: `CatalystsQuadrant` (category groups in operator order ECONOMIC DATA / EARNINGS / FDA / remainder, with progressive disclosure: only the leading category opens, headers toggle, a category past 6 rows previews behind SHOW ALL and then scrolls inside a 320px box; held tickers survive at any distance, lead their category and carry a HELD flag) and `EngineStatePanel` (CRI · MARKOV · VCG · GEX, real payload-derived readings; missing data = `P ---`, never fault). Section ids `feed/signals/catalysts/engine`; DashboardSurface takes `marketState`, orders prop removed. |
| **Newsfeed Lightbox** (`NewsfeedLightbox.tsx`) | `createPortal` to `document.body` z-index 9999 to escape the rail's stacking context. | Viewport-bounded centered frame with persistent article toolbar. `NewsfeedGallery.tsx` owns all article images, captions, thumbnails, swipe and enlarge/zoom. **Keyboard:** gallery-focused ←/→ and Home/End select images without crossing articles; outside the gallery ←/→ cycle `navigablePosts` (text-only skipped), except text inputs. Escape returns from enlargement first, then dismisses; Close and scrim also dismiss. Desktop copy scrolls independently; mobile uses one scroll document beneath the toolbar. Source/Save/Explain/Share/PDF remain available. **PDF export** (`NewsfeedPdfExport.tsx`, `lib/newsfeedPdf.ts`, lazy `jspdf`): Letter, light paper, Radon masthead, every `articleFigures` image as JPEG; an unloadable chart is named in place, never fails the export. MarketDesk is never named or linked in the PDF (`toPdfText` scrubs name + marketdesk.ai links; MARKETDESK tags and marketdesk source links are dropped). `lib/savePdfFile.ts`: touch + `canShare({files})` → share sheet (Save to Files, works in the installed PWA where blob downloads are unreliable); else anchor download; `NotAllowedError` (gesture lost during build) → reuse the built file on a second tap labelled Save PDF. Tests: `newsfeed-gallery.test.tsx`, `newsfeed-research-media.spec.ts`, `newsfeed-pdf*.test.ts*`, `newsfeed-pdf-export.spec.ts`. Image-attribution gotcha: scraper must not honour JSON-LD `schema.image` when article DOM has no `<img>` (themarketear inserts `generic.png` placeholder). |
| **LEAP tab** (in OpportunitiesCard) | `scripts/leap_scanner_uw.py --json`, `data/leap.json`, `app/api/leap/route.ts`, `useLeap.ts` | GET-only route reads Turso `scan_snapshots` (service `leap-scan`); `POST /api/leap/scan` triggers the script via FastAPI (600s cooldown); output mirrored to `reports/leap-scan-uw.json` too. `radon-leap.timer` fires Mon-Fri 14:00 UTC. |
| **LLM Token Index** (on `/regime/llm`) | `scripts/llm_token_index.py`, `useLlmTokenIndex.ts`, `radon-llm-index.{service,timer}` | Artificial Analysis API pull once daily 06:30 UTC (basket + blend weights live in the script). Missing models skip. Normalised to 1.0 on first persisted UTC date. 25h service-health window. |
| **Mobile shell** (PWA, 393×852) | `useViewport.ts`, `components/mobile/`, `PwaRegister.tsx`, `public/{manifest.webmanifest,sw.js}` | `useViewport()` (≤640 / 641-1023 / ≥1024) drives `<MobileShell>` from `WorkspaceShell` when `isMobile && hasMounted`. Sets `body[data-mobile="true"]`. Manifest standalone, Clear dark theme #101714. Hand-written SW is network-first with offline fallback (`sw-decisions.js` allowlist); `/ws`, `/health`, `/_next/data`, non-GET and non-allowlisted `/api` stay untouched. |
| **Mobile variants** | `mobile/Mobile*.tsx` list/ticket components | Branched via `isMobile && hasMounted`. All P&L/combo math reused. Chain ladder 2-col, tap → BottomSheet detail with Greeks. Pending strip → `MobileOrderTicket` posts `/api/orders/place` with same body shape. |
| **Mobile tests** | `tests/{use-viewport,mobile-bottom-sheet}.test.*`; `e2e/mobile-*.spec.ts` (393×852) | `PLAYWRIGHT_PORT=3033 npx playwright test --project=mobile`. E2E stubs API + skips WS prices. |

---

## Theme System

- **Selected web design (2026-09-05): A / Clear.** The user explicitly replaced the prior web visual constraints. `DESIGN_MEMORY.md`, `app/globals.css` and `app/clear.css` define the white/evergreen system, quiet dark counterpart, horizontal desktop navigation, four-destination mobile navigation, Inter hierarchy, 12px metadata floor and restrained 6/8/10px corners. Existing trading, authentication and realtime invariants are unchanged. The dashboard is account-first with a risk/research rail; all previous market-intelligence sections and visibility controls remain below. This rule supersedes older visual/dashboard descriptions above, not functional contracts.

- **Single source of truth:** `web/lib/ThemeContext.tsx` (`useTheme()`). Never duplicate theme state.
- **Pre-paint bootstrap:** `ThemeBootstrap.tsx` mounts in `<head>` and synchronously sets `data-theme` on `<html>` from `localStorage.theme` or `prefers-color-scheme` BEFORE React hydrates. Eliminates FOWT.
- **SSR theme pinned to `"dark"`** in `ThemeContext.tsx:SSR_THEME`. Provider's initial `useState` MUST return this constant — never read localStorage/matchMedia/`data-theme` during first render, or React #418 hydration mismatch fires for every light-theme user. Post-mount `useEffect` reconciles via `readClientTheme()`. Commit 68c6e57 + `tests/theme-provider-hydration.test.tsx`.
- **Brand tokens via `color-mix(in srgb, var(--token) X%, transparent)`** — never bake raw `rgba(R,G,B,α)`. Raw rgba doesn't shift between light/dark CSS vars; `color-mix` does. Tailwind `green-500`/`red-500` are NOT brand — replace with `var(--positive)`/`var(--negative)`.
- **`<meta name="theme-color">` owned by Next.js viewport metadata** — declare light/dark variants via `viewport.themeColor`. Do NOT mutate from client code.
- **`<head>` and `data-theme`** — root layout sets `suppressHydrationWarning` on `<html>`; `ThemeBootstrap` paints the attribute. Do not hardcode `data-theme="dark"` in JSX.
- **IB Gateway status display** — `IBStatusContext.displayStatus`: `connected | awaiting_2fa | unhealthy | unreachable | ib_offline | relay_offline`, derived from WS-relay + `/api/admin/health` (15s poll). Sidebar footer + MobileAppBar chip both read this. Amber `.status-dot-warn` for `awaiting_2fa`.
- **ETF Company tab filter** — `CompanyTab.tsx` hides equity-only stats (Market Cap, P/E, EPS, Next Earnings) when `uw_info.issue_type` matches `ETF|ETN|FUND|MUTUAL|REIT`. Drops Div Yield too for `INDEX|IDX`. Short stats scoping (2026-07-21): Shortable Shares + Borrow Fee render for stocks AND funds (real borrow markets), Public Float is equities-only, indexes get none and never fire the IB probe.

---

## LLM auth: subscriptions only (2026-09-18, absolute since 2026-10-26)

`web/lib/llm/provider.ts` is a credential-free adapter to the private standalone model gateway through authenticated FastAPI `/model-gateway/chat`. All production model requests use this interface; direct vendor HTTP requests, provider SDKs, model subprocesses and credential-file readers are forbidden in Next.js. The gateway owns the Antigravity-first default, capability filtering, model catalog, provider fallback, subscription authentication and refresh. Next.js never reads or sends a prepaid console key. The shared ladder does not read `GEMINI_API_KEY`. Gemini Decision 2 reads that key on the model gateway only ([external services](../docs/external-services.md)). Credential-returning web exports and `subscriptionAuth.ts` were retired on 2026-10-30.

Keep structured messages, tools, images, total request deadlines and cancellation intact. Antigravity is text-only; the gateway selects a capable provider for image or native-tool requests. `/api/models` reads the same service catalog and never manufactures local provider availability. Explicit selections are service-validated preferences, never a way to bypass capability or authentication gates. `ASSISTANT_MOCK` remains a deterministic local test seam. Seasonality retrieves only a fixed EquityClock image URL with redirects disabled and a 5 MB streaming limit, then submits base64 image bytes through `chat`. Explain and Humanizer keep their publication checks while using service-owned routing. Tests: `model-gateway-transport.test.ts`, `llm-provider.test.ts`, `llm-model-catalog.test.ts`, `llm-subscriptions-only.test.ts`.

## Auth (Next.js side)

- **Middleware** at `web/middleware.ts` enforces Clerk JWT. Clerk is enforced on localhost too. `RADON_AUTHLESS_TEST=1` for Playwright — but never on a live-Clerk deployment: `assertAuthlessTestFlagAbsentInProduction` (R-666) throws at middleware module load when the flag is set alongside a `pk_live_` Clerk key, failing the deploy at boot.
- **Clerk Frontend API proxy stays off.** `@clerk/nextjs` turns `frontendApiProxy` on by itself when the request host ends with `.vercel.app` and the key is live. This instance rejects those hosts, so middleware passes `frontendApiProxy: { enabled: false }`. Leaving the default on answers `/__clerk/*` with 400 `host_invalid` and breaks sign-in on the demo Vercel host. Pin: `web/tests/clerk-vercel-auto-proxy.test.ts`.
- **Mutating `/api` calls must be same-origin.** `web/middleware.ts` calls `sameOriginMutationResponse` before the session gate, and `requireRouteAccess` calls `decideSameOriginMutation` (`web/lib/sameOrigin.ts`). A browser mutation is accepted only when `Sec-Fetch-Site` is `same-origin`. `none` is rejected. When that header is absent, `Origin` has to match the allowlist in that module. A headerless caller is refused unless the function exempts it. Pin: `web/tests/same-origin-mutation.test.ts`.
- **WebSocket auth** via `scripts/api/ws_ticket.py` (30s TTL).
- **Auth-exempt at FastAPI** (also reachable from Next.js): `/health`, `/ws-ticket/validate`, `/demo/trial-expiry`, all `*/share` routes. (`/docs` + `/openapi.json` are trusted-local only since the 2026-06-28 audit — public callers get 401.)
- **Public `*/share/content` routes serve ONLY `tweet-<type>-<date>[-card-N].html` from directly inside `data/share_cards/`** (validator `web/lib/shareReportPath.ts`; writer dir `scripts/utils/share_cards.py`, the one checkout path both app containers can write). They are unauthenticated (link-preview exemption). Serving from `reports/` leaked portfolio/eval reports. Never widen to arbitrary paths.
- The middleware runs in Edge runtime — no `node:*` imports. Vitest passes in Node and won't catch it. See `feedback_middleware_edge_runtime.md` for the regression that pulled `node:crypto` in and crashed production with "Native module not found".
- **MFA is operator-scoped, not instance-wide** (see root `CLAUDE.md` § Credentials) — Clerk policy is "available/optional"; the operator account has TOTP enrolled so Clerk challenges it on every sign-in, while demo users sign in with the first factor only. Clerk enforces this server-side before minting a session JWT, so middleware (`userId` gate) and FastAPI Bearer auth need no MFA-specific code. Do NOT flip the policy to "required for all users".

---

## WebSocket State (`usePrices.ts`)

**Ownership (2026-09-01): the ONE `usePrices` instance lives in `RealtimePricesProvider` (`lib/RealtimePricesContext.tsx`, mounted in root `Providers`) — never in the per-page `WorkspaceShell`.** App Router remounts pages on every navigation, so a shell-owned socket died on each route change: close → fresh ws-ticket → reconnect → full resubscribe → snapshot resync (the mobile "every page change lags" bug). Shells publish their desired set via `publishSubscriptions`: content-diffed (publishers hand fresh array identities every render; identity-diffing loops provider setState → consumer re-render), last-write-wins, deliberately NO effect cleanup (a page swap must never empty the set mid-swap). Growth applies immediately; shrinks commit after a 5s linger (`SUBSCRIPTION_SHRINK_LINGER_MS`) so a remounting shell whose portfolio/orders are still re-resolving can't unsubscribe held symbols and resync them a second later; depth subjects pass through exactly (scarce ~3-ticket relay resource). `TickerSearch` connects on first focus, not on mount, for the same reason (the Header remounts per page and stays mounted-but-hidden on mobile). Ownership pin: `tests/realtime-socket-ownership-contract.test.ts`; behavior: `tests/realtime-prices-navigation-persistence.test.tsx`, `tests/ticker-search-lazy-connect.test.tsx`.

State machine: `idle → connecting → open → closed`. `connStateRef` prevents duplicate connects; `socketGenRef` ignores stale events. Subscription diffs and bounded reconnect backoff belong to `usePrices.ts`. Relay recovery and mode-specific Gateway restart delegation are owned by [Gateway recovery](../docs/ib-gateway-recovery.md#relay-recovery).

---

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
