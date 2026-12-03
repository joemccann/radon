import type {
  PortfolioPosition,
  PositionReturnCapitalPayloadV2,
} from "@/lib/types";
import type { PriceData } from "@/lib/pricesProtocol";
import { oldestQuoteTimestamp, optionKey } from "@/lib/pricesProtocol";

function normalizeRoundedZero(n: number, fractionDigits: number): number {
  const threshold = 0.5 / (10 ** fractionDigits);
  return Math.abs(n) < threshold ? 0 : n;
}

export const fmtUsd = (n: number) => `$${normalizeRoundedZero(n, 0).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
export const fmtPrice = (n: number) => `$${normalizeRoundedZero(n, 2).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
export const fmtPriceOrCalculated = (n: number, isCalculated: boolean) => isCalculated ? `C${fmtPrice(n)}` : fmtPrice(n);

type ResolvedRealtimePrice = {
  price: number | null;
  isCalculated: boolean;
  /**
   * R-608: true only when the price came from the previous-session close.
   * `isCalculated` covers that case AND a live bid/ask midpoint, and both
   * render with the same `C` prefix — so a mark built entirely from stale
   * closes was indistinguishable from a live mid.
   */
  isPreviousClose: boolean;
};

function isPositiveNumber(value: number | null | undefined): value is number {
  return value != null && Number.isFinite(value) && value > 0;
}

export function resolveRealtimePrice(
  priceData?: PriceData | null,
  fallbackPrice?: number | null,
  fallbackIsCalculated = false,
): ResolvedRealtimePrice {
  const last = isPositiveNumber(priceData?.last) ? priceData.last : null;
  const bid = isPositiveNumber(priceData?.bid) ? priceData.bid : null;
  const ask = isPositiveNumber(priceData?.ask) ? priceData.ask : null;

  const isOption = Boolean(priceData?.symbol?.includes("_"));
  const lastCrossesOneSidedBook = last != null && isOption && (bid == null) !== (ask == null)
    && ((ask != null && last > ask) || (bid != null && last < bid));

  if (last != null && !lastCrossesOneSidedBook) {
    // For options (symbol contains "_"): when last is outside the bid-ask
    // spread, the last trade is stale and the live bid/ask better reflects
    // current value. Use mid instead. This catches cases like IWM weeklies
    // where last=3.24 but bid=3.49/ask=3.53 — displaying 3.24 is misleading.
    if (isOption && bid != null && ask != null) {
      const lo = Math.min(bid, ask);
      const hi = Math.max(bid, ask);
      const mid = Number(((bid + ask) / 2).toFixed(4));
      // Case 1: last is outside the bid-ask spread (clearly stale)
      if (last < lo || last > hi) {
        return { price: mid, isCalculated: true, isPreviousClose: false };
      }
      // Case 2: last is inside but spread is wide (>10% of mid) and last
      // diverges >5% from mid. Wide spreads make last unreliable — the mid
      // better represents current value. Example: BTU $39P with bid=2.76,
      // ask=3.35, last=2.85 has a 19% spread; last sits near the bottom.
      const spreadPct = (hi - lo) / mid;
      const lastDivergence = Math.abs(last - mid) / mid;
      if (spreadPct > 0.10 && lastDivergence > 0.05) {
        return { price: mid, isCalculated: true, isPreviousClose: false };
      }
    }
    return {
      price: last,
      isCalculated: Boolean(priceData?.lastIsCalculated),
      isPreviousClose: false,
    };
  }

  if (bid != null && ask != null) {
    return {
      price: Number(((bid + ask) / 2).toFixed(4)),
      isCalculated: true,
      isPreviousClose: false,
    };
  }

  if (isPositiveNumber(fallbackPrice)) {
    return {
      price: fallbackPrice,
      isCalculated: fallbackIsCalculated,
      isPreviousClose: false,
    };
  }

  // Options: IB's CLOSE tick stays on the previous session after 16:00 ET
  // (META 16 Oct 2026 665P: CLOSE 26.70 vs last print 8.10). That is not a
  // last trade or a last bid/offer. Stocks and cash indexes still use close.
  if (isOption) {
    return { price: null, isCalculated: false, isPreviousClose: false };
  }

  // Final fallback: previous-session close. WS broadcasts close on every tick
  // (with disk-cache backfill in scripts/ib_realtime_server.js), so even on a
  // dead market or a sync that fetched no live quote we still surface the most
  // recent known price instead of "—".
  const close = isPositiveNumber(priceData?.close) ? priceData.close : null;
  if (close != null) {
    return { price: close, isCalculated: true, isPreviousClose: true };
  }

  return { price: null, isCalculated: false, isPreviousClose: false };
}

export function resolveMarketValue(pos: PortfolioPosition): number | null {
  // For multi-leg positions, always recompute sign-aware from legs
  if (pos.legs.length > 1) {
    if (pos.legs.some((leg) => leg.market_value == null || !Number.isFinite(leg.market_value))) return null;
    return pos.legs.reduce((s, l) => {
      const sign = l.direction === "LONG" ? 1 : -1;
      return s + sign * Math.abs(l.market_value!);
    }, 0);
  }
  if (pos.market_value != null) return pos.market_value;
  const single = pos.legs[0];
  return single?.market_value ?? null;
}

/**
 * The contract multiplier for ONE leg.
 *
 * `ib_sync.fetch_positions` persists IB's own `multiplier` per leg, so prefer
 * it: a futures leg is neither 1 nor 100 (ES is 50, MES 5, NQ 20) and the old
 * two-way Stock/option split valued every one of them at 100x. The type
 * default is only the fallback for rows written before the field existed.
 */
export function getLegMultiplier(leg: { type: string; multiplier?: string | number | null }): number {
  const persisted = Number(leg.multiplier);
  if (Number.isFinite(persisted) && persisted > 0) return persisted;
  return leg.type === "Stock" ? 1 : 100;
}

export function getMultiplier(pos: PortfolioPosition): number {
  return pos.structure_type === "Stock" || pos.legs.some((leg) => leg.type === "Stock") ? 1 : 100;
}

/** Tooltip for any cell suppressed by `hasBlendedLegBasis`. */
export const MIXED_BASIS_TITLE =
  "No aggregate basis: some legs were filled this session and others carry IB's prior avgCost.";

/**
 * T-253: `basis_source: "mixed"` means SOME legs carry this session's fill
 * VWAP while others still carry IB's lagged avgCost — roll the short leg of a
 * debit vertical intraday and hold the long leg overnight and that is what
 * ships. Any aggregate over those legs is the basis of a trade that was never
 * placed, so `ib_sync.collapse_positions` publishes `entry_cost` and
 * `max_risk` as `null` and every cell that would present one renders no value.
 */
export function hasBlendedLegBasis(pos: PortfolioPosition): boolean {
  return pos.basis_source === "mixed";
}

/**
 * Signed aggregate basis, or `null` when the legs disagree about their basis
 * source (T-315): the blend is the basis of a trade that was never placed, so
 * capital, average-entry, return, and close-ticket calculations must not use it.
 */
export function resolveEntryCost(pos: PortfolioPosition): number | null {
  if (hasBlendedLegBasis(pos)) return null;
  if (pos.legs.length > 1) {
    return pos.legs.reduce((s, l) => {
      const sign = l.direction === "LONG" ? 1 : -1;
      return s + sign * Math.abs(l.entry_cost);
    }, 0);
  }
  // Only a multi-leg position can be `mixed` (one leg cannot disagree with
  // itself), so a single leg always has a published aggregate.
  return pos.entry_cost ?? 0;
}

/**
 * The signed basis a pure combo close of `quantity` of `comboUnits` held
 * units retires, for the ticket's realised P&L. Realised P&L is additive per
 * leg, so legs measured from different sources (T-315) still retire their
 * own basis; only a leg with no measured basis leaves the figure unavailable.
 */
export function resolveClosingBasis(
  pos: PortfolioPosition,
  quantity: number,
  comboUnits: number,
): number | null {
  const entryCost = pos.legs.length > 0 ? signedLegBasis(pos.legs) : resolveEntryCost(pos);
  return entryCost == null ? null : entryCost * (quantity / comboUnits);
}

function signedLegBasis(legs: PortfolioPosition["legs"]): number | null {
  if (legs.some((l) => !Number.isFinite(l.entry_cost))) return null;
  return legs.reduce((s, l) => s + (l.direction === "LONG" ? 1 : -1) * Math.abs(l.entry_cost), 0);
}

export function getAvgEntry(pos: PortfolioPosition): number | null {
  const mult = getMultiplier(pos);
  const raw = resolveEntryCost(pos);
  if (raw == null) return null;
  const denom = Math.abs(pos.contracts) * mult;
  // A multi-leg combo carries the net credit/debit sign (credit → negative),
  // per the "credits negative" convention. `Math.abs(pos.contracts)` keeps a
  // short's contract count from re-flipping the premium sign.
  if (pos.legs.length > 1) return raw / denom;

  // Single-leg. A SHORT option's entry is a premium CREDIT → negative, matching
  // the signed LAST PRICE mark (a short META $625 call at $1.74 shows −$1.74).
  // A stock avg entry is a per-instrument PRICE and stays positive regardless of
  // direction (daca786: a short stock at $1,134.97/sh shows +$1,134.97, not −).
  const magnitude = Math.abs(raw) / denom;
  const onlyLeg = pos.legs[0];
  const isStock = pos.structure_type === "Stock" || onlyLeg?.type === "Stock";
  if (isStock) return magnitude;
  const isShort = (onlyLeg?.direction ?? pos.direction) === "SHORT";
  return isShort ? -magnitude : magnitude;
}

export function getInitialValue(pos: PortfolioPosition): number | null {
  const raw = resolveEntryCost(pos);
  if (raw == null) return null;
  // A multi-leg combo carries the net credit/debit sign (credit → negative).
  if (pos.legs.length > 1) return raw;
  // Single-leg: mirror getAvgEntry. A SHORT option's initial value is a premium
  // CREDIT → negative; a stock stays a positive per-instrument notional; a long
  // option is a debit paid (positive). Sign from leg.direction, not entry_cost
  // (stored as a positive magnitude).
  const magnitude = Math.abs(raw);
  const onlyLeg = pos.legs[0];
  const isStock = pos.structure_type === "Stock" || onlyLeg?.type === "Stock";
  if (isStock) return magnitude;
  const isShort = (onlyLeg?.direction ?? pos.direction) === "SHORT";
  return isShort ? -magnitude : magnitude;
}

export type ReturnCapitalBasis =
  | {
      amount: number;
      kind: "max-risk";
      source: "position.max_risk";
      asOf: null;
      quality: "exact";
    }
  | {
      amount: number;
      kind: "opening-margin";
      source: string;
      asOf: string;
      quality: "exact" | "observed";
    }
  | {
      amount: number;
      kind: "debit-paid";
      source: "position.entry_cost";
      asOf: string | null;
      quality: "exact";
    };

function normalizedRiskProfile(pos: PortfolioPosition): string {
  return String(pos.risk_profile ?? "").trim().toLowerCase();
}

function isVerifiedReturnCapitalV2(
  pos: PortfolioPosition,
  payload: PositionReturnCapitalPayloadV2 | null | undefined,
): payload is PositionReturnCapitalPayloadV2 & {
  linkage: Extract<PositionReturnCapitalPayloadV2["linkage"], { state: "linked" }>;
} {
  if (payload?.version !== 2
      || !Number.isFinite(payload.amount)
      || payload.amount <= 0
      || typeof payload.currency !== "string"
      || payload.currency.trim().length === 0
      || payload.linkage.state !== "linked") return false;

  const linkage = payload.linkage;
  if (!pos.position_instance_id
      || linkage.position_instance_id !== pos.position_instance_id
      || !linkage.account_id
      || (pos.account_id != null && linkage.account_id !== pos.account_id)
      || linkage.exec_ids.length === 0
      || linkage.con_ids.length === 0
      || (linkage.order_refs.length === 0 && linkage.perm_ids.length === 0)
      || linkage.legs.length !== linkage.con_ids.length) return false;

  const uniqueConIds = new Set(linkage.con_ids);
  if (uniqueConIds.size !== linkage.con_ids.length
      || linkage.exec_ids.some((id) => typeof id !== "string" || id.trim().length === 0)
      || linkage.legs.some((leg) => !Number.isInteger(leg.con_id)
        || !uniqueConIds.has(leg.con_id)
        || !Number.isFinite(leg.multiplier)
        || leg.multiplier <= 0
        || leg.currency !== payload.currency)) return false;

  const positionConIds = pos.legs.map((leg) => leg.con_id).filter((id): id is number => Number.isInteger(id));
  if (positionConIds.length !== pos.legs.length
      || positionConIds.length !== linkage.con_ids.length
      || positionConIds.some((id) => !uniqueConIds.has(id))) return false;

  const measuredAt = payload.measurement.measured_at;
  if (!measuredAt || !Number.isFinite(Date.parse(measuredAt))) return false;
  if (payload.measurement.quality === "estimated") return false;
  if (payload.measurement.quality === "observed") {
    const measurement = payload.measurement;
    return measurement.method === "isolated-account-margin-delta"
      && measurement.isolation === "isolated"
      && measurement.observation_id.trim().length > 0
      && measurement.before_sample_id.trim().length > 0
      && measurement.after_sample_id.trim().length > 0
      && measurement.before_sample_id !== measurement.after_sample_id
      && Number.isFinite(measurement.window_seconds)
      && measurement.window_seconds > 0
      && measurement.window_seconds <= 120
      && measurement.concurrent_exec_ids.length === 0;
  }
  return payload.measurement.quality === "exact";
}

/**
 * True when every SHORT option leg is covered by a same-right LONG leg.
 *
 * R-146: `isNetDebitPaid` replaced `isFullLossDebit` without carrying over
 * any risk check, so a 1x2 call ratio (buy 1 @ $10, sell 2 @ $4.50) — net
 * debit +$100, UNBOUNDED upside risk — got a $100 denominator and published
 * a four-digit "Return on debit paid · exact". The debit bounds the loss
 * only while the shorts are covered; strike-agnostic on purpose, matching
 * the order-risk netting rule (web/CLAUDE.md §6).
 */
function shortsAreCovered(pos: PortfolioPosition): boolean {
  const longsByRight = new Map<string, number>();
  const shortsByRight = new Map<string, number>();
  for (const leg of pos.legs ?? []) {
    if (leg.type !== "Call" && leg.type !== "Put") continue; // stock covers separately
    const contracts = Math.abs(Number(leg.contracts) || 0);
    const bucket = leg.direction === "SHORT" ? shortsByRight : longsByRight;
    bucket.set(leg.type, (bucket.get(leg.type) ?? 0) + contracts);
  }
  for (const [right, short] of shortsByRight) {
    if (short > (longsByRight.get(right) ?? 0)) return false;
  }
  return true;
}

function isNetDebitPaid(pos: PortfolioPosition, entryCost: number): boolean {
  if (!Number.isFinite(entryCost) || entryCost <= 0) return false;
  // Single-leg shorts store entry_cost as a magnitude. That is a credit, not
  // capital paid. Multi-leg nets are already signed by resolveEntryCost.
  if (pos.legs.length === 1 && pos.legs[0]?.direction === "SHORT") return false;
  return shortsAreCovered(pos);
}

/**
 * Resolve the economically valid denominator for an open-position return.
 *
 * Defined-risk max loss wins. Any position without exact max loss may use a
 * positive, isolated broker-observed opening-margin record with complete v2
 * provenance. A projected what-if number is never accepted. A net debit paid
 * (entry_cost > 0) is a valid denominator only while every short option leg
 * is covered by a same-right long — the debit bounds the loss exactly then,
 * and not at all otherwise (R-146). Opening credits stay unavailable.
 */
export function resolveReturnCapital(pos: PortfolioPosition): ReturnCapitalBasis | null {
  // Custom display groups have no inherited risk measurement. Their signed
  // basis can support a labeled entry-value return, not an exact loss bound.
  if (pos.strategy_group_capital_verified === false) return null;
  // A blended leg basis is not a denominator. Gate 3 sizes the 2.5% bankroll
  // cap off this amount, and neither the max risk nor the net debit of a
  // partially rolled structure was ever actually paid (T-253).
  if (hasBlendedLegBasis(pos)) return null;

  if (normalizedRiskProfile(pos) === "defined") {
    const maxRisk = pos.max_risk;
    if (maxRisk != null && Number.isFinite(maxRisk) && maxRisk > 0) {
      return {
        amount: maxRisk,
        kind: "max-risk",
        source: "position.max_risk",
        asOf: null,
        quality: "exact",
      };
    }
  }

  const candidate = pos.return_capital
    && "version" in pos.return_capital
    && pos.return_capital.version === 2
    ? pos.return_capital
    : null;
  if (isVerifiedReturnCapitalV2(pos, candidate)) {
    const observed = candidate.measurement.quality === "observed";
    return {
      amount: candidate.amount,
      kind: "opening-margin",
      source: observed ? "ib-account-margin-delta" : candidate.measurement.method,
      asOf: candidate.measurement.measured_at,
      quality: observed ? "observed" : "exact",
    };
  }

  const entryCost = resolveEntryCost(pos);
  if (entryCost != null && isNetDebitPaid(pos, entryCost)) {
    const entryDate = String(pos.entry_date ?? "").trim();
    return {
      amount: entryCost,
      kind: "debit-paid",
      source: "position.entry_cost",
      asOf: entryDate && entryDate !== "unknown" ? entryDate : null,
      quality: "exact",
    };
  }

  return null;
}

/** Compatibility scalar for callers that only need the denominator amount. */
export function getPnlCapital(pos: PortfolioPosition): number | null {
  return resolveReturnCapital(pos)?.amount ?? null;
}

export function describeReturnCapital(basis: ReturnCapitalBasis | null): string {
  if (!basis) return "Return unavailable: no verified capital basis";
  const amount = fmtUsd(basis.amount);
  if (basis.kind === "max-risk") return `Return on max risk · ${amount} · exact`;
  if (basis.kind === "debit-paid") {
    return `Return on debit paid · ${amount} · exact${basis.asOf ? ` · as of ${basis.asOf}` : ""}`;
  }
  if (basis.quality === "observed") {
    return `Return on isolated broker-observed opening margin · ${amount} · as of ${basis.asOf}`;
  }
  return `Return on exact opening capital · ${amount} · as of ${basis.asOf}`;
}

/** Signed sum of leg entry values, available even when their sources differ. */
function resolveLegPnlBasis(pos: PortfolioPosition): number | null {
  if (pos.legs.length < 2) return resolveEntryCost(pos);
  if (pos.legs.some((leg) => !Number.isFinite(leg.entry_cost))) return null;
  return pos.legs.reduce((sum, leg) => {
    const sign = leg.direction === "LONG" ? 1 : -1;
    return sum + sign * Math.abs(leg.entry_cost);
  }, 0);
}

/**
 * Unrealized P&L $ = the signed sum of every leg's market value minus entry
 * value. A mixed-provenance combo still has measurable per-leg P&L even though
 * its aggregate basis remains unavailable for Return %, risk, and close-outs.
 */
export function getPnlDollars(
  pos: PortfolioPosition,
  marketValue?: number | null,
): number | null {
  const mv = marketValue !== undefined ? marketValue : resolveMarketValue(pos);
  const entryCost = resolveLegPnlBasis(pos);
  if (mv == null || entryCost == null) return null;
  return mv - entryCost;
}

/**
 * Open-position return = P&L $ / verified risk capital × 100.
 */
export function getPnlPct(
  pos: PortfolioPosition,
  marketValue?: number | null,
): number | null {
  const pnl = getPnlDollars(pos, marketValue);
  const basis = resolveReturnCapital(pos);
  if (pnl == null || basis == null) return null;
  return (pnl / basis.amount) * 100;
}

/** Display-only denominator. Entry debit is a measured opening value,
 * not risk capital; Gate 3 and close-out math continue to use ReturnCapitalBasis.
 */
export type DisplayReturnBasis = ReturnCapitalBasis | {
  amount: number;
  kind: "net-entry-debit";
  source: "position.legs.entry_cost";
};

/** Prefer verified capital; otherwise measure a complete combo's net debit. */
export function resolveDisplayReturnBasis(pos: PortfolioPosition): DisplayReturnBasis | null {
  const verified = resolveReturnCapital(pos);
  if (verified) return verified;
  if (hasBlendedLegBasis(pos) || pos.legs.length < 2) return null;
  const amount = resolveLegPnlBasis(pos);
  if (amount == null || !Number.isFinite(amount) || amount <= 0) return null;
  return { amount, kind: "net-entry-debit", source: "position.legs.entry_cost" };
}

export function describeDisplayReturnBasis(basis: DisplayReturnBasis | null): string {
  if (basis?.kind === "net-entry-debit") {
    return `Return on net entry debit · ${fmtUsd(basis.amount)}`;
  }
  return describeReturnCapital(basis);
}

/** Display return uses its labeled basis without changing risk-capital math. */
export function getDisplayReturnPct(
  pos: PortfolioPosition,
  marketValue?: number | null,
): number | null {
  const pnl = getPnlDollars(pos, marketValue);
  const basis = resolveDisplayReturnBasis(pos);
  if (pnl == null || !Number.isFinite(pnl) || basis == null) return null;
  const pct = (pnl / basis.amount) * 100;
  return Number.isFinite(pct) ? pct : null;
}

export function getLastPrice(pos: PortfolioPosition): number | null {
  const mv = resolveMarketValue(pos);
  if (mv == null) return null;
  const mult = getMultiplier(pos);
  return mv / (pos.contracts * mult);
}

export function getLastPriceIsCalculated(pos: PortfolioPosition): boolean {
  if (pos.market_price_is_calculated != null) return pos.market_price_is_calculated;
  if (pos.legs.length === 1) {
    return Boolean(pos.legs[0]?.market_price_is_calculated);
  }
  return pos.legs.some((leg) => Boolean(leg.market_price_is_calculated));
}

/**
 * Build a composite price key for a leg within a position.
 * Returns null for Stock legs or missing data.
 */
export function legPriceKey(
  ticker: string,
  expiry: string,
  leg: { type: string; strike: number | null; expiry?: string | null },
): string | null {
  if (leg.type === "Stock") return null;
  if (leg.strike == null || leg.strike === 0) return null;
  const effectiveExpiry = leg.expiry ?? expiry;
  if (!effectiveExpiry || effectiveExpiry === "N/A") return null;
  const right = leg.type === "Call" ? "C" : leg.type === "Put" ? "P" : null;
  if (!right) return null;
  const expiryClean = effectiveExpiry.replace(/-/g, "");
  if (expiryClean.length !== 8) return null;
  return optionKey({ symbol: ticker.toUpperCase(), expiry: expiryClean, strike: leg.strike, right });
}

/** Quote-map keys a position's mark, implied value, and underlying read. */
export function positionPriceKeys(pos: PortfolioPosition): string[] {
  const keys = new Set<string>();
  keys.add(pos.ticker);
  const upper = pos.ticker.toUpperCase();
  keys.add(upper);
  for (const leg of pos.legs) {
    const key = legPriceKey(pos.ticker, pos.expiry, leg);
    if (key) keys.add(key);
  }
  return [...keys];
}

/** True when every quote this row reads is the same object as last render. */
export function positionPricesUnchanged(
  pos: PortfolioPosition,
  prev?: Record<string, PriceData>,
  next?: Record<string, PriceData>,
): boolean {
  if (prev === next) return true;
  if (prev == null || next == null) return prev === next;
  for (const key of positionPriceKeys(pos)) {
    if (prev[key] !== next[key]) return false;
  }
  return true;
}

function integerGcd(a: number, b: number): number {
  while (b !== 0) [a, b] = [b, a % b];
  return a;
}

function netPositionLegs(
  ticker: string,
  position: PortfolioPosition,
): Array<[key: string, signedContracts: number]> | null {
  const signedByKey = new Map<string, number>();
  for (const leg of position.legs) {
    if (!Number.isInteger(leg.contracts) || leg.contracts <= 0) return null;
    const key = leg.type === "Stock" ? ticker : legPriceKey(ticker, position.expiry, leg);
    if (!key) return null;
    const signed = leg.contracts * (leg.direction === "LONG" ? 1 : -1);
    signedByKey.set(key, (signedByKey.get(key) ?? 0) + signed);
  }
  const netLegs = [...signedByKey.entries()].filter(([, signed]) => signed !== 0);
  return netLegs.length >= 2 ? netLegs : null;
}

/**
 * Scale between one executable integer-ratio BAG and one reporting contract.
 *
 * IB requires BAG ratios reduced by GCD, but portfolio `contracts` is the
 * display denominator used by Avg Entry / Last. A nearly balanced 500x499
 * holding is therefore one enormous executable BAG yet 500 reporting units.
 */
export function positionSpreadQuoteScale(
  ticker: string,
  position: PortfolioPosition,
): number | null {
  const netLegs = netPositionLegs(ticker, position);
  const displayContracts = Math.abs(position.contracts);
  if (!netLegs || !Number.isInteger(displayContracts) || displayContracts <= 0) return null;
  const bagUnits = netLegs.map(([, signed]) => Math.abs(signed)).reduce(integerGcd);
  const scale = displayContracts / bagUnits;
  return Number.isFinite(scale) && scale > 0 ? scale : null;
}

/** Natural executable spread market from cross-sided leg quotes. */
export function resolveNaturalSpreadQuote(
  ticker: string,
  position: PortfolioPosition,
  prices: Record<string, PriceData>,
): { bid: number; ask: number; mid: number; asOf?: string } | null {
  if (position.legs.length < 2) return null;
  const netLegs = netPositionLegs(ticker, position);
  if (!netLegs) return null;
  const divisor = netLegs.map(([, signed]) => Math.abs(signed)).reduce(integerGcd);
  let bid = 0;
  let ask = 0;
  // The spread is only as fresh as its stalest leg.
  const legQuotes: PriceData[] = [];
  for (const [key, signed] of netLegs) {
    const quote = prices[key];
    if (!quote || quote.bid == null || quote.ask == null) return null;
    legQuotes.push(quote);
    const ratio = Math.abs(signed) / divisor;
    if (signed > 0) {
      bid += ratio * quote.bid;
      ask += ratio * quote.ask;
    } else {
      bid -= ratio * quote.ask;
      ask -= ratio * quote.bid;
    }
  }
  if (bid > ask) return null;
  return { bid, ask, mid: (bid + ask) / 2, asOf: oldestQuoteTimestamp(legQuotes) };
}

/**
 * Compute synthetic PriceData for a multi-leg spread from per-leg WS prices.
 * Returns null for single-leg, stock positions, or when leg prices are unavailable.
 */
export function resolveSpreadPriceData(
  ticker: string,
  position: PortfolioPosition,
  prices: Record<string, PriceData>,
): PriceData | null {
  if (position.structure_type === "Stock") return null;
  if (position.legs.length < 2) return null;

  const natural = resolveNaturalSpreadQuote(ticker, position, prices);
  if (!natural) return null;
  const displayScale = positionSpreadQuoteScale(ticker, position) ?? 1;
  const lo = Math.round((natural.bid / displayScale) * 100) / 100;
  const hi = Math.round((natural.ask / displayScale) * 100) / 100;
  const mid = Number((((lo + hi) / 2)).toFixed(2));

  return {
    symbol: ticker,
    last: mid,
    lastIsCalculated: true,
    bid: lo,
    ask: hi,
    bidSize: null,
    askSize: null,
    volume: null,
    high: null,
    low: null,
    open: null,
    close: null,
    week52High: null,
    week52Low: null,
    avgVolume: null,
    delta: null,
    gamma: null,
    theta: null,
    vega: null,
    impliedVol: null,
    undPrice: null,
    // Never the wall clock: the spread carries its stalest leg's age (T-217,
    // the same defect T-158 closed in `comboQuotePriceData`). An empty string
    // (no leg freshness available) parses to NaN, so the header reports the
    // spread as not live instead of passing a stale quote off as current.
    timestamp: natural.asOf ?? "",
  };
}

/** Return today's date in ET (YYYY-MM-DD). */
function todayInET(): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  const get = (type: string) => parts.find((p) => p.type === type)!.value;
  return `${get("year")}-${get("month")}-${get("day")}`;
}

/** True when the position was opened today. Yesterday's close is
 *  meaningless as a baseline because the position didn't exist. */
function parseDateOnly(rawDate: string | undefined): string | null {
  if (!rawDate) return null;
  const trimmed = rawDate.trim();
  const inlineMatch = trimmed.match(/^(\d{4}-\d{2}-\d{2})/);
  if (inlineMatch) return inlineMatch[1];

  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) return null;
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(parsed);
  const get = (type: string) => parts.find((p) => p.type === type)!.value;
  return `${get("year")}-${get("month")}-${get("day")}`;
}

/**
 * Overnight leg plus a same-session add (roll, hedge, convert to spread).
 * Position-level `entry_date` is often stamped today when the new leg fills,
 * but yesterday's close is still the overnight leg's baseline.
 */
export function isMixedAgeCombo(pos: PortfolioPosition): boolean {
  return pos.strategy_group_mixed_age === true || hasBlendedLegBasis(pos);
}

/** True when the position was opened today. Yesterday's close is
 *  meaningless as a baseline because the position didn't exist. */
export function isSameDay(pos: PortfolioPosition): boolean {
  if (isMixedAgeCombo(pos)) return false;
  const entryDate = parseDateOnly(pos.entry_date);
  return entryDate != null && entryDate === todayInET();
}

/** Compute real-time market value from WS prices for a stock position.
 *  Sign-aware: `pos.contracts` is a positive magnitude, so a SHORT's market
 *  value must read negative for `mv − entry_cost` to be a signed P&L. */
function computeStockRtMv(pos: PortfolioPosition, prices?: Record<string, PriceData>): number | null {
  const last = (prices?.[pos.ticker] ?? prices?.[pos.ticker.toUpperCase()])?.last;
  if (last == null || last <= 0) return null;
  return positionDirectionSign(pos) * last * Math.abs(pos.contracts);
}

/** Compute real-time market value from WS prices for option positions. */
function computeRtMv(pos: PortfolioPosition, prices?: Record<string, PriceData>): number | null {
  if (pos.structure_type === "Stock" || !prices) return null;
  let rtMv = 0;
  let contributed = false;
  for (const leg of pos.legs) {
    // Preserve the legacy zero-contract fallback when there are no holdings.
    if (!Number.isFinite(leg.contracts) || leg.contracts <= 0) continue;
    // Single-leg snapshots keep the published position value authoritative
    // when no mark resolves. Hybrid per-leg snapshot fallback is combo-only.
    if (pos.legs.length === 1 && resolvedLegMark(pos, leg, prices) == null) return null;
    const marketValue = resolveLegPnl(pos, leg, prices).marketValue;
    if (marketValue == null) return null;
    rtMv += marketValue;
    contributed = true;
  }
  return contributed ? rtMv : null;
}

/**
 * THE real-time market value of a position — the only one.
 *
 * Every surface that renders a market value, a P&L, or a Today P&L must take
 * it from here. A second walk of the same legs is not a duplicate helper, it
 * is a second market value: on 2026-08-26 the mobile card priced a same-day
 * META short put off the raw `last` while `getTodayPnlDollars` priced it off
 * the `resolveRealtimePrice` mid, and the card published +$1,097 total against
 * -$103 today for a position that had no yesterday. Callers fall back with
 * `?? resolveMarketValue(pos)` when nothing resolves; they do not re-walk.
 */
export function resolveRealtimeMarketValue(
  pos: PortfolioPosition,
  prices?: Record<string, PriceData>,
): number | null {
  return pos.structure_type === "Stock"
    ? computeStockRtMv(pos, prices)
    : computeRtMv(pos, prices);
}

export function getOptionDailyChg(pos: PortfolioPosition, prices?: Record<string, PriceData>): number | null {
  if (pos.structure_type === "Stock" || !prices) return null;

  // Same-day position: the position didn't exist yesterday, so yesterday's
  // close is meaningless. Use entry cost as baseline and denominator.
  // Ignore IB daily P&L for same-day positions, which can be stale/inaccurate
  // when the entire position was opened today.
  if (isSameDay(pos)) {
    const ec = resolveEntryCost(pos);
    if (ec == null || ec === 0) return null;
    const rtMv = computeRtMv(pos, prices);
    const mv = rtMv ?? resolveMarketValue(pos);
    if (mv == null) return null;
    return ((mv - ec) / Math.abs(ec)) * 100;
  }

  // A daily percentage requires a usable baseline for every leg, even when
  // IB supplies the dollar total. Never divide by a partial close value.
  let closeValue = 0;
  if (pos.legs.length === 0) return null;
  for (const leg of pos.legs) {
    const part = resolveLegPnl(pos, leg, prices);
    if (part.todayPnl == null) return null;
    const baseline = part.todayBasis === "entry"
      ? part.entryValue
      : resolvedLegPreviousCloseValue(pos, leg, prices);
    if (baseline == null) return null;
    closeValue += baseline;
  }
  if (closeValue === 0) return null;
  const effectivePnl = getTodayPnlDollars(pos, prices);
  return effectivePnl == null ? null : (effectivePnl / Math.abs(closeValue)) * 100;
}

/**
 * Day Chg % for an equity position.
 *
 * Overnight: the instrument's own move off yesterday's close.
 * Same-day: yesterday's close is meaningless (the position didn't exist), so
 * the entry cost is the baseline and the reading becomes the position's return
 * since entry — matching the same-day rule already applied to options.
 */
export function getStockDailyChg(pos: PortfolioPosition, prices?: Record<string, PriceData>): number | null {
  if (pos.structure_type !== "Stock") return null;

  if (isSameDay(pos)) {
    const entryCost = resolveEntryCost(pos);
    if (entryCost == null || entryCost === 0) return null;
    const todayPnl = getTodayPnlDollars(pos, prices);
    if (todayPnl == null) return null;
    return (todayPnl / Math.abs(entryCost)) * 100;
  }

  const p = prices?.[pos.ticker];
  if (!p || p.last == null || p.last <= 0 || p.close == null || p.close <= 0) return null;
  return ((p.last - p.close) / p.close) * 100;
}

/** Direction sign for a position: +1 long, -1 short. A stock's direction lives
 *  on the position/leg, NOT in `pos.contracts` (which is a positive magnitude),
 *  so any `price × contracts` value MUST be multiplied by this to be
 *  sign-correct. Without it a short reads with long's sign — e.g. a short whose
 *  price ROSE shows a gain instead of a loss. Defaults to +1 (long) unless the
 *  direction explicitly reads SHORT, so a long is never mis-signed. */
export function positionDirectionSign(pos: PortfolioPosition): number {
  const dir = (pos.legs[0]?.direction ?? pos.direction ?? "").toUpperCase();
  return dir === "SHORT" ? -1 : 1;
}

/* ─── Today's P&L (dollars) ──────────────────────────────── */

function legDirectionSign(leg: { direction: string }): number {
  return leg.direction === "LONG" ? 1 : -1;
}

function resolvedLegMark(
  pos: PortfolioPosition,
  leg: PortfolioPosition["legs"][number],
  prices?: Record<string, PriceData>,
): number | null {
  const key = legPriceKey(pos.ticker, pos.expiry, leg);
  const lp = key
    ? prices?.[key] ?? null
    : leg.type === "Stock"
      ? prices?.[pos.ticker] ?? prices?.[pos.ticker.toUpperCase()] ?? null
      : null;
  const fallbackMark = leg.market_price != null && Number.isFinite(leg.market_price)
    ? Math.abs(leg.market_price) : null;
  return resolveRealtimePrice(lp, fallbackMark, Boolean(leg.market_price_is_calculated)).price;
}

function resolvedLegPreviousCloseValue(
  pos: PortfolioPosition,
  leg: PortfolioPosition["legs"][number],
  prices?: Record<string, PriceData>,
): number | null {
  const key = leg.type === "Stock" ? pos.ticker : legPriceKey(pos.ticker, pos.expiry, leg);
  const quote = key ? prices?.[key] ?? prices?.[key.toUpperCase()] : null;
  const close = quote?.close;
  if (!isPositiveNumber(close) || !Number.isFinite(leg.contracts) || leg.contracts <= 0) return null;
  return legDirectionSign(leg) * close * leg.contracts * getLegMultiplier(leg);
}

export type LegPnl = {
  /** Signed dollars; shorts are liabilities/entry credits. */
  marketValue: number | null;
  entryValue: number | null;
  pnl: number | null;
  /** P&L as a percentage of this leg's absolute opening value, not risk capital. */
  pnlPct: number | null;
  todayPnl: number | null;
  todayBasis: "entry" | "previous-close" | null;
};

/**
 * Value an actual held leg independently of the combo's reporting quantity.
 * Entry cost is already total contract dollars; avg_cost is never multiplied
 * again. A broker aggregate daily total cannot be allocated to individual legs.
 */
export function resolveLegPnl(
  pos: PortfolioPosition,
  leg: PortfolioPosition["legs"][number],
  prices?: Record<string, PriceData>,
): LegPnl {
  const sign = legDirectionSign(leg);
  const current = resolvedLegMark(pos, leg, prices);
  const validQuantity = Number.isFinite(leg.contracts) && leg.contracts > 0;
  const markedValue = current != null && validQuantity
    ? sign * current * leg.contracts * getLegMultiplier(leg)
    : null;
  const currentValue = markedValue != null && Number.isFinite(markedValue) ? markedValue : null;
  const syncedValue = leg.market_value != null && Number.isFinite(leg.market_value)
    ? sign * Math.abs(leg.market_value)
    : null;
  const marketValue = currentValue ?? syncedValue;
  const entryValue = Number.isFinite(leg.entry_cost) ? sign * Math.abs(leg.entry_cost) : null;
  const measuredPnl = marketValue != null && entryValue != null ? marketValue - entryValue : null;
  const pnl = measuredPnl != null && Number.isFinite(measuredPnl) ? measuredPnl : null;
  const openingValue = entryValue == null ? null : Math.abs(entryValue);
  const measuredPct = pnl != null && openingValue != null && openingValue > 0
    ? (pnl / openingValue) * 100
    : null;
  const pnlPct = measuredPct != null && Number.isFinite(measuredPct) ? measuredPct : null;
  const useEntry = isSameDay(pos) || (isMixedAgeCombo(pos) && leg.basis_source === "session_fills");
  const previousClose = useEntry ? null : resolvedLegPreviousCloseValue(pos, leg, prices);
  // Daily moves need a usable current mark. A synced dollar-only snapshot has
  // no quote context with which to measure an overnight change.
  const todayPnl = useEntry
    ? isSameDay(pos)
      ? pnl
      : currentValue != null && entryValue != null ? currentValue - entryValue : null
    : currentValue != null && previousClose != null ? currentValue - previousClose : null;
  return {
    marketValue, entryValue, pnl, pnlPct, todayPnl,
    todayBasis: todayPnl == null ? null : useEntry ? "entry" : "previous-close",
  };
}

function mixedAgeTodayPnl(
  pos: PortfolioPosition,
  prices?: Record<string, PriceData>,
): number | null {
  // IB reqPnLSingle is per-conId: overnight legs vs close, same-day vs fill.
  if (pos.ib_daily_pnl != null && Number.isFinite(pos.ib_daily_pnl)) return pos.ib_daily_pnl;
  let pnl = 0;
  if (pos.legs.length === 0) return null;
  for (const leg of pos.legs) {
    const part = resolveLegPnl(pos, leg, prices).todayPnl;
    // A partial or non-finite leg sum is not a measurable position-level Today P&L.
    if (part == null || !Number.isFinite(part)) return null;
    pnl += part;
  }
  return pnl;
}

/**
 * An option leg that has not traded today and has no two-sided book is marked
 * by the broker's model at both ends of the day, so its day move is model
 * noise, not a market move (IWO 380C 2026-12-03: IB daily +$9,597 on a +0.4%
 * underlying). Mirrors the sync's broker-mark rule (`option_session_mark.py`):
 * unknown volume or a missing quote is not evidence of no market.
 */
export const NO_MARKET_DAY_MOVE_TITLE =
  "No market: an option leg has not traded today and has no bid, so the day move would compare broker model marks";

export function hasUnmarketableOptionLeg(
  pos: PortfolioPosition,
  prices?: Record<string, PriceData>,
): boolean {
  if (pos.structure_type === "Stock" || !prices) return false;
  return pos.legs.some((leg) => {
    if (leg.type === "Stock") return false;
    const key = legPriceKey(pos.ticker, pos.expiry, leg);
    const quote = key ? prices[key] : null;
    if (!quote) return false;
    const bookLive = isPositiveNumber(quote.bid) && isPositiveNumber(quote.ask);
    return !bookLive && quote.volume === 0;
  });
}

export function getTodayPnlDollars(pos: PortfolioPosition, prices?: Record<string, PriceData>): number | null {
  if (pos.structure_type === "Stock") {
    // Same-day position: Today's P&L = Total P&L (the shares didn't exist
    // yesterday, so the pre-entry move belongs to the market, not the operator).
    if (isSameDay(pos)) {
      const mv = computeStockRtMv(pos, prices) ?? resolveMarketValue(pos);
      return getPnlDollars(pos, mv);
    }
    const p = prices?.[pos.ticker];
    if (!p || p.last == null || p.last <= 0 || p.close == null || p.close <= 0) return null;
    // Sign-aware: a SHORT loses when price rises. `pos.contracts` is a positive
    // magnitude, so apply the direction sign (long stays +; short flips).
    return positionDirectionSign(pos) * (p.last - p.close) * Math.abs(pos.contracts);
  }

  // Mixed-age combo: overnight legs vs close, same-session legs vs fill.
  // Do not apply the same-day MV − EC identity to the whole structure.
  if (isMixedAgeCombo(pos)) {
    return mixedAgeTodayPnl(pos, prices);
  }

  // Same-day position: Today's P&L = Total P&L (position didn't exist yesterday)
  if (isSameDay(pos)) {
    const rtMv = computeRtMv(pos, prices);
    const mv = rtMv ?? resolveMarketValue(pos);
    return getPnlDollars(pos, mv);
  }

  if (hasUnmarketableOptionLeg(pos, prices)) return null;

  // Broker totals remain authoritative for overnight holdings. Individual
  // legs still disclose unavailable baselines rather than invent allocations.
  if (pos.ib_daily_pnl != null && Number.isFinite(pos.ib_daily_pnl)) return pos.ib_daily_pnl;

  if (pos.legs.length === 0) return null;
  let pnl = 0;
  for (const leg of pos.legs) {
    const part = resolveLegPnl(pos, leg, prices).todayPnl;
    if (part == null || !Number.isFinite(part)) return null;
    pnl += part;
  }
  return pnl;
}
