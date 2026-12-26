# Order risk

Detail, rationale and incident history behind the order rules in
[`web/CLAUDE.md`](../web/CLAUDE.md#combo--bag-order-guardrails). The short rules there
are binding; this file explains them. Broker-side placement and cancel rules live in
[`scripts/CLAUDE.md`](../scripts/CLAUDE.md#order-placement-contract-ib_place_orderpy).

## Closing-trade detection

**Closing-trade detection (2026-05-20).** `OrderRiskLeg.coveringLongContracts` tells risk model how many contracts of the exact same option are held LONG. SELL with `coveringLongContracts >= effectiveContracts` short-circuits to `maxLoss: 0`. SELL with `coveringLongContracts < effectiveContracts` flags only excess (M−N) as naked. Without this, every SELL-to-close of a long call triggered false "Uncovered short call". Now consumed internally by `useOrderRisk`; surfaces don't construct it by hand.

## Broker acknowledgement

**Order placement must await IB acknowledgement.** `scripts/ib_place_order.py` polls the order/status permanent ID and broker status for up to 12s on combo orders (6s on single-leg). An unacknowledged order returns `indeterminate: true`; FastAPI preserves its identity and returns 504 `ORDER_INDETERMINATE`. Next.js retains the idempotency key for both this structured response and transport aborts, including the reconciliation detail on duplicate responses. Check open orders before re-placing. FastAPI placement budget is 25s; Next.js `radonFetch` budget is 30s.

**Do not infer a routing limitation from `PendingSubmit`.** No acknowledgement proves neither rejection nor a structure-specific IBKR defect. Preserve the observed status, permanent ID and broker error details; never advise splitting a spread into individual legs solely from a confirmation timeout.

## Seagull labels

**3-leg seagull labels (2026-07-22).** `detectStructure` (`lib/optionsChainUtils.ts`) names the same-expiry seagulls: SELL put + bull call spread → "Risk Reversal Call Spread"; SELL call + bear put spread → "Risk Reversal Put Spread". Leg order independent. Any other 3-leg shape (mixed expiries, long financing leg, wrong-direction vertical) keeps the generic "3-Leg Combo". The label flows to the builder title, confirm description, and `/orders` combo rows (`openOrderCombos` exact-matches the 2-leg "Risk Reversal" only — the new names don't collide).

## Quote-staleness gate

**Quote-staleness submit gate (REL-236).** `lib/order/quoteSubmitGate.ts` disarms transmit when the quote timestamp is older than `QUOTE_SUBMIT_MAX_AGE_MS` (5m, matching the telemetry CLOSE relabel) or `feedConnected === false`; a missing or unparseable timestamp leaves the gate open. Wired into `SingleLegOrderTicket` and `ModifyOrderModal`, on top of `okToSubmit` and the unbounded-loss acknowledgement — a surface passing those two can still be disarmed here.

## Why the chokepoint exists

Three production bugs in eight days (AAOI risk reversal, WULF bull call spread, RR covered call) shipped wrong risk math at the portfolio/order seam — each fix surgical to one surface, each followed by the next surface re-discovering the same gap. The chokepoint pattern eliminates the bug class structurally.

## Gate wiring and the branded summary

- **Every order surface MUST render `<OrderRiskGate>`** from `@/lib/order/risk`. The gate owns `useOrderRisk` + `<OrderConfirmSummary>` + (future) telemetry. Wire it with `input` (an `OrderRiskInput`) + `portfolio` + `surface` (kebab-case tag for the telemetry buffer).
- **`<OrderConfirmSummary>` only accepts `AugmentedOrderSummary`** — a branded type that can be produced ONLY by `useOrderRisk`. Plain literals fail typecheck; `as` casts trip a dev-mode runtime assertion.
- **`computeOrderRisk` and `augmentOrderLegsWithPortfolioCoverage` are module-private** under `web/lib/order/risk/internal/`. ESLint blocks direct imports (`no-restricted-imports`). Tests reach them through `web/lib/order/risk/__test_only__.ts`, which is exempt via the global `tests/**` + `e2e/**` ignore.

**Surfaces wired:** every order-entry surface in the app routes through `<OrderRiskGate>` (grep for the component to enumerate). Telemetry: per-render traces in `sessionStorage` under `radon:order-risk-traces`; inspect via `dumpOrderRiskTraces()` in DevTools.

## Pending coverage and acknowledgement

**Pending UX is mandatory.** `portfolio === undefined` → `coverageStatus: "pending"` → skeleton "Coverage indeterminate — portfolio resolving". `portfolio === null` → `coverageStatus: "no-portfolio"` → skeleton "Coverage indeterminate — portfolio not in scope". Parent surface MUST disable submit when `state.okToSubmit !== true`.

`okToSubmit` gates on coverage resolution ONLY (2026-07-21): an UNBOUNDED / undefined-risk verdict stays submittable with the Gate 1 warning rendered — Gate 4 (no naked shorts) was disabled 2026-04-30, and desktop surfaces never hard-blocked it.

**Ticket-rail acknowledgement (2026-08-26).** The chain ticket and the mobile ticket add a client-side acknowledgement ON TOP of `okToSubmit`: when `summary.maxLossUnbounded` is true, transmit stays disabled until the operator ticks an ack that names where the position turns loss-making and what it costs at zero (figures from `lib/order/payoff.ts`, exact intrinsic arithmetic). This never loosens `okToSubmit` and never blocks a bounded order; it is enforced in the submit handler as well as on the button, and resets whenever the operator leaves review or changes price / quantity / structure / legs. Tests: `chain-transmit-gate.test.tsx`, `mobile-ticket-transmit-gate.test.tsx`.

## Close-out branch

**Close-out branch.** Pass `closeOut: { entryCostDollars }` on the input to short-circuit max-loss/max-gain (both 0 by construction; the order adds no new exposure) and surface proceeds + realized P&L instead. The hook owns the cost-basis convention (`avg_cost` is per-contract for options, per-share for stocks); surfaces just hand the dollar number.

**A close is BOTH directions:** SELL-closes-a-LONG (proceeds positive, `entryCostDollars` positive) AND BUY-closes-a-SHORT (proceeds negative = a debit, `entryCostDollars` negative = the original credit, so `pnl = proceeds − entryCost = credit − debit`). `lib/order/positionTrade.ts` is the canonical single-leg/combo implementation of both.

`OrderTab` re-invents single-leg detection inline (`isClosingLong` + `isClosingShort`) — keep both branches; a missing short branch makes a buy-to-close show OPENING risk (commit d0c8122 fixed exactly that for a VIX/short-put close).

The confirm summary also renders a SIGNED realized-P&L percentage computed off the ABSOLUTE entry basis (`|entryCostDollars|`), with short-cover polarity handled so covering a short reports the credit-vs-debit result, not a sign-flipped one (7407dda3).

**Mixed-basis combos still realize** (2026-10-16): `resolveClosingBasis` sums each leg's signed measured basis, so a combo whose legs disagree on `basis_source` (T-315) reports Est. Realized P&L on close; it is null only when a leg has no measured basis. T-315's refusal still governs capital, average entry and return.

**ModifyOrderModal combo SELL must use the same closeOut path** when the BAG matches a held combo (structure legs + ratios, qty ≤ held units). Without it, covering the short call with the held long call of a risk reversal reports phantom Max Gain ≈ put-strike notional and Max Loss = round-trip cost (CBRS 2026-08-21: $1,035,835 / $4,165).

A SELL BAG that is only a subset of a larger grouped position takes the same close-out path: `findHeldSubsetForClose` matches the order's exact contracts and ratios, reserves only those legs' remaining working quantity, and passes that subset's signed basis. Whole-position matching alone leaves the modify on the opening-risk preview.

A chain ticket that omits `closeOut` is still that close when `inferHeldContractCloseOut` matches one option leg to the exact held contract: SELL against held LONG, or BUY against held SHORT, and the order quantity is at most the held count. Quantity above the holding is not split into a close plus an opening excess; the whole order stays on the opening path. Realised P&L uses per-contract `avg_cost` (already times 100), signed negative when covering a short, and is withheld when matched legs disagree on `basis_source` or any `avg_cost` is not finite. The inferred path turns the chain's signed `totalCost` into proceeds by negating it. `summary.closeOutAction` is the leg action, and the chain header and transmit button read Sell to Close or Buy to Close.

`resolveCorrelationOrderContext` uses the resolved `closeOutAction` as well as a declared `closeOut` to classify the trade as reducing exposure, so an inferred close does not show the add warning on a breached cluster.

## Order-internal netting

**Order-internal netting BEFORE held coverage (2026-07-22).** `augmentOrderLegsWithPortfolioCoverage` pass 0 pools the order's own BUY contracts per right+expiry and nets them against the order's SELL legs FIRST; held options/stock cover only the naked residue. Without this, a self-contained bull call spread built while ALSO holding a long call of the same expiry got the held long injected on top of its own cover → net-long-calls synthetic → phantom "Max Gain: UNBOUNDED" (SPCX repro). Strike-agnostic on purpose: any 1:1 long-vs-short of the same right/expiry cancels the tail slope.

## Covered calls

**Covered-call presentation (2026-07-21).** A single-leg SELL C fully covered by held stock gets `marginImpact.requirement: 0` (margin kind `stock-covered-call` — the shares are the already-margined collateral; the buy-write's maxLoss is pre-existing stock risk, NOT margin consumed by the order) and a `summary.coverageNote` ("COVERED CALL: 25 short calls covered by 2,500 held shares @ $169.86 …"), rendered by `<OrderConfirmSummary>` as an `.order-confirm-coverage` chip on every gated surface. Partial cover deliberately stays on the naked path (unbounded + Reg-T naked estimate). Tests: `covered-call-order-summary.test.tsx`.

## Risk input variants

**`OrderRiskInput` discriminated union (2026-05-26).** Two variants:

- `OptionOrderRiskInput` — `chainLegs`, `netPremium`, augmentation pipeline, stock-cover folding. Six surfaces use this (chain, OrderTab×2, InstrumentDetailModal, IndexOptionOrderForm, ModifyOrderModal, mobile ticket). `type: "options"` is optional for backwards compatibility — absent means options.
- `LinearOrderRiskInput` — `action`, `quantity`, `limitPrice`, `multiplier`, `instrument: "stock" | "future"`, optional `heldQuantity` (LONG) / `heldShortQuantity` (SHORT). Two surfaces (`FuturesOrderForm`, `BookTab.StockOrderForm`). SHORT linear → UNBOUNDED + Gate-1; LONG linear → bounded by price-to-zero × multiplier × qty; SELL-against-held-LONG or BUY-against-held-SHORT → close-out branch with realised P&L. Routes through `computeLinearRisk` in `lib/order/risk/internal/`.

## Selected-leg closes

**Selected-leg closes (2026-10-12).** `PositionTab` checkboxes address original held leg indices independent of table sorting. `TradeTarget { kind: "legs", indices }` is close-only: `resolvePositionTradeTarget` validates the subset, reduces its contracts by GCD, and derives signed selected-leg basis with provenance (unknown/mixed remains unavailable). One selected leg routes as OPT, multiple legs as BAG with original structure actions and a SELL envelope. `PositionTradeTicket` quotes only the subset with ratio-weighted cross-fields and previews both closing and retained legs. `selectedLegReservations` subtracts matching economic close contracts from working OPT/BAG orders using remaining quantities; unresolved orders or incomplete same-ticker option identities disable the selected close. The risk gate still receives the complete portfolio and exact economic closing legs, allowing unchanged preexisting exposure but blocking newly uncovered retained shorts. Broker changes to contract identity or quantity invalidate the selection and ticket. Confirmation requires the root relay and broker to be connected without market-data degradation; the canonical quote-age gate checks the oldest selected quote again at the request. Tests: `position-trade-selected-legs.test.ts`, `selected-leg-reservations.test.ts`, `position-tab-selected-legs.test.tsx`, desktop/mobile `selected-leg-close` E2E.

## What-if margin

**Phase-2 IB what-if margin (2026-06-29, ships behind `NEXT_PUBLIC_WHATIF_MARGIN_ENABLED`, default OFF).** `useOrderRisk` stays a pure sync `useMemo`; the async layer lives ONLY in `OrderRiskGate`, which calls `useWhatIfMargin(input, state, enabled)`. The hook fires a real IB `whatIfOrder` round-trip ONLY for a genuine undefined-risk multi-leg combo whose client-side Reg-T estimate came back null (the "UNAVAILABLE — IB what-if required" case): predicate is `coverageStatus==='resolved' && marginImpact!=null && marginImpact.requirement===null && !linear && !closeOut && chainLegs.length>1`. Debounced ~400ms on a STRUCTURAL key (`internal/whatIfKey.ts`) that EXCLUDES price, abort-on-change, `useRef` success cache → one round-trip per confirm, not per keystroke. Path: `/api/orders/whatif` → FastAPI `POST /orders/whatif` (authenticated, not exempt) → `ib_place_order.py --whatif` → `IBClient.what_if_order` (bounded `asyncio.wait_for` timeout=8). Success merges via `mergeWhatIfMargin` (brand-preserving spread — NEVER `as`-cast a hand-built `marginImpact` elsewhere) into `source:'ib-whatif'`, rendered with an "IB margin" tag; loading shows "Calculating IB margin…"; error/withheld reverts to the existing UNAVAILABLE text. **Informational only — never flips `okToSubmit` (which gates on coverage resolution only; Gate 1 renders as an advisory warning).** Live verification needs an authenticated gateway during market hours before the flag is flipped. Plan: `tasks/ib-whatif-margin-plan.md`.

## Property-based fuzz suite

**Property-based fuzz suite (`web/tests/fuzz/`).** `fast-check`-powered. Five properties pin the seam: P1 (long calls cover short calls → bounded), P2 (long stock covers short calls → bounded + finite), P3 (single-leg quantity linearity — `maxLoss(N) = N × maxLoss(1)`), P4 (coverage monotonicity — adding LONG cover never increases maxLoss), P5 (null portfolio ≡ empty portfolio). Seed `42` in CI, `RADON_FUZZ_RANDOM=1` for local exploratory runs. Full plan: `tasks/order-risk-chokepoint-refactor.md`.

## Cancel and modify detail

- **Confirm against refreshed open-order snapshot**, not stale `Trade`. Absence from open orders is not a cancel: ib_insync also drops Filled orders. `classify_cancel` names the outcome from executions matched by permId (orderId + clientId fallback). Only `cancelOutcome=cancelled` means gone with no execution. `/orders/replace` places the replacement only for that outcome; filled, partial, unknown, or still-working raises `CANCEL_NOT_CONFIRMED`. **IB error 202 on a combo replace is the cancel acknowledgement, not a reject** (4c34bc02): it is `acked` for `classify_cancel`, then named from executions. See `docs/incident-runbook.md#combo-replace-ib-202-cancel`.
- **Partially filled orders are edited in REMAINING quantity, transmitted as NEW TOTAL.** The operator edits the remaining (working) quantity — that's what the ticket prices and previews — but IB's modify takes the new TOTAL, which includes contracts already filled. `web/lib/orders/modifyQuantity.ts` (`filledQuantity`/`remainingQuantity`/`toIbTotalQuantity`) owns the translation; sending the remaining figure straight through silently shrinks the order by everything already filled. Tests: `modify-partial-fill-quantity.test.tsx`. Turning overnight routing on or off is not this in-place edit. That path cancels the working order and places a new one. The rule is in [`scripts/CLAUDE.md`](../scripts/CLAUDE.md#cancel--modify-scripts-side).
