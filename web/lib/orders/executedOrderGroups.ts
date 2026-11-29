import type { BlotterTrade, ExecutedOrder, PortfolioPosition } from "@/lib/types";
import type { SharePnlData } from "@/components/SharePnlButton";
import { blotterFillPrice } from "@/lib/blotter/fillPrice";
import { isEarlierLocalDay } from "@/lib/holdTime";
import { buildExecutedGroupDescription, findPortfolioLegDirection } from "@/lib/openOrderCombos";
import { resolveStockEntryTime } from "@/lib/orders/stockEntryTime";

/** Build a human-readable description from an ExecutedOrder.
 *  e.g. "Long AAOI 2026-04-17 Call $45.00" */
/** Build a human-readable description from an ExecutedOrder.
 *  When realizedPNL is present (closing trade), show the ORIGINAL position
 *  direction: BOT closing = was Short, SLD closing = was Long.
 *  When no realizedPNL (opening trade): BOT = Long, SLD = Short. */
function execOrderDescription(e: ExecutedOrder): string {
  const c = e.contract;
  const isClosing = e.realizedPNL != null;
  const side = e.side === "BOT"
    ? (isClosing ? "Short" : "Long")
    : e.side === "SLD"
      ? (isClosing ? "Long" : "Short")
      : e.side;
  if (c.secType === "OPT" && c.strike != null && c.right && c.expiry) {
    const right = c.right === "C" || c.right === "CALL" ? "Call" : c.right === "P" || c.right === "PUT" ? "Put" : c.right;
    return `${side} ${c.symbol} ${c.expiry} ${right} $${c.strike.toFixed(2)}`;
  }
  return `${side} ${c.symbol}`;
}

export function execOrderShareData(e: ExecutedOrder): SharePnlData {
  return {
    description: execOrderDescription(e),
    // NOT `?? 0` — see SharePnlData.pnl. R-249.
    pnl: e.realizedPNL ?? null,
    pnlPct: e.realizedPNL != null && e.avgPrice != null && e.avgPrice > 0
      ? (e.realizedPNL / (e.avgPrice * e.quantity * (e.contract.secType === "OPT" ? 100 : 1))) * 100
      : null,
    commission: e.commission,
    fillPrice: e.avgPrice,
    entryPrice: null,
    exitPrice: null,
    entryTime: null,
    exitTime: null,
    time: e.time ? new Date(e.time).toLocaleString() : "",
  };
}

function executedOptionContractKey(fill: ExecutedOrder): string | null {
  if (fill.contract.secType !== "OPT") return null;
  if (fill.contract.conId != null) return `conid:${fill.contract.conId}`;

  const symbol = fill.contract.symbol?.toUpperCase();
  const expiry = fill.contract.expiry?.replace(/-/g, "");
  const strike = fill.contract.strike;
  const rightRaw = fill.contract.right;
  const right = rightRaw === "CALL" ? "C" : rightRaw === "PUT" ? "P" : rightRaw;

  if (!symbol || !expiry || !right || strike == null) return null;
  return `${symbol}|${expiry}|${right}|${strike}`;
}

/** Earliest per-contract opening-fill date across a group's option legs, from
 *  the `contract_open_dates` map (keyed `SYMBOL|EXPIRY|RIGHT|STRIKE`, the
 *  conId-free form the journal can key on). The earliest fill of any contract
 *  is by definition its opening fill, so this is the position's true entry day
 *  even after it is fully closed and gone from the portfolio. Null when no leg
 *  has a known open date. */
function groupEarliestOpenDate(
  group: PositionFillGroup,
  contractOpenDates: Record<string, string> | undefined,
): string | null {
  if (!contractOpenDates) return null;
  let earliest: string | null = null;
  for (const fill of group.fills) {
    if (fill.contract.secType !== "OPT") continue;
    const symbol = fill.contract.symbol?.toUpperCase();
    const expiry = fill.contract.expiry?.replace(/-/g, "");
    const strike = fill.contract.strike;
    const rightRaw = fill.contract.right;
    const right = rightRaw === "CALL" ? "C" : rightRaw === "PUT" ? "P" : rightRaw;
    if (!symbol || !expiry || !right || strike == null) continue;
    const opened = contractOpenDates[`${symbol}|${expiry}|${right}|${strike}`];
    if (opened && (earliest == null || opened < earliest)) earliest = opened;
  }
  return earliest;
}

function resolveOpeningLegBasis(
  group: PositionFillGroup,
  allGroups?: PositionFillGroup[],
): { entryPrice: number | null; entryNotional: number; entryTime: string | null } {
  if (!allGroups) return { entryPrice: null, entryNotional: 0, entryTime: null };

  const closeOptFills = group.fills.filter((fill) => fill.contract.secType === "OPT");
  if (closeOptFills.length === 0) return { entryPrice: null, entryNotional: 0, entryTime: null };

  const requiredByContract = new Map<string, number>();
  for (const fill of closeOptFills) {
    const key = executedOptionContractKey(fill);
    if (!key) continue;
    requiredByContract.set(key, (requiredByContract.get(key) ?? 0) + Math.abs(fill.quantity));
  }
  if (requiredByContract.size === 0) return { entryPrice: null, entryNotional: 0, entryTime: null };

  const closeTime = Date.parse(group.time);
  const candidateOpenFills = allGroups
    .filter((candidateGroup) => !candidateGroup.isClosing && candidateGroup.symbol === group.symbol)
    .flatMap((candidateGroup) => candidateGroup.fills.filter((fill) => fill.contract.secType === "OPT"))
    .filter((fill) => {
      const key = executedOptionContractKey(fill);
      if (!key || !requiredByContract.has(key)) return false;
      const openTime = Date.parse(fill.time);
      if (!Number.isNaN(closeTime) && !Number.isNaN(openTime) && openTime > closeTime) return false;
      return true;
    })
    .sort((a, b) => {
      const aTime = Date.parse(a.time);
      const bTime = Date.parse(b.time);
      if (Number.isNaN(aTime) && Number.isNaN(bTime)) return 0;
      if (Number.isNaN(aTime)) return 1;
      if (Number.isNaN(bTime)) return -1;
      return bTime - aTime;
    });

  const remainingByContract = new Map(requiredByContract);
  let matchedQty = 0;
  let netCash = 0;
  let earliestEntryTime: string | null = null;

  for (const fill of candidateOpenFills) {
    const key = executedOptionContractKey(fill);
    if (!key) continue;

    const remainingQty = remainingByContract.get(key) ?? 0;
    if (remainingQty <= 0) continue;
    if (fill.avgPrice == null || !Number.isFinite(fill.avgPrice)) continue;

    const takeQty = Math.min(remainingQty, Math.abs(fill.quantity));
    if (takeQty <= 0) continue;

    const cashSign = fill.side === "SLD" || fill.side === "SELL"
      ? 1
      : fill.side === "BOT" || fill.side === "BUY"
        ? -1
        : 0;
    if (cashSign === 0) continue;

    netCash += cashSign * fill.avgPrice * takeQty;
    matchedQty += takeQty;
    remainingByContract.set(key, remainingQty - takeQty);

    // Track earliest entry time among matched fills
    if (fill.time) {
      if (!earliestEntryTime) {
        earliestEntryTime = fill.time;
      } else {
        const fillTime = Date.parse(fill.time);
        const currentEarliest = Date.parse(earliestEntryTime);
        if (!Number.isNaN(fillTime) && !Number.isNaN(currentEarliest) && fillTime < currentEarliest) {
          earliestEntryTime = fill.time;
        }
      }
    }
  }

  const fullyMatched = [...remainingByContract.values()].every((remainingQty) => remainingQty <= 0);
  if (!fullyMatched || matchedQty <= 0) return { entryPrice: null, entryNotional: 0, entryTime: null };

  const comboUnits = Math.max(group.totalQuantity, 1);
  return {
    entryPrice: -(netCash / comboUnits),
    entryNotional: Math.abs(netCash) * 100,
    entryTime: earliestEntryTime,
  };
}

/** Net cash received by a group's closing fills in dollars
 *  (SLD positive, BOT negative). Options use the ×100 multiplier, stocks ×1.
 *  Null when any fill is unpriced or sideless. */
function closedGroupCloseCash(group: PositionFillGroup): number | null {
  let priced = group.fills.filter(
    (f) => f.contract.secType === "OPT" || f.contract.secType === "STK",
  );
  // REL-219 (R-582): a mixed group (same-day opening BUYs + a partial close)
  // must sum CLOSING cash only, or the P&L identity below derives an entry
  // basis from mixed open+close cash and the return % is fabricated. The
  // realizedPNL-bearing fills are exactly the ones group.totalPnL came from.
  const closing = priced.filter(
    (f) => f.realizedPNL != null && Math.abs(f.realizedPNL) > 0.01,
  );
  if (closing.length > 0 && closing.length < priced.length) priced = closing;
  if (priced.length === 0) return null;
  let closeCash = 0;
  for (const fill of priced) {
    if (fill.avgPrice == null || !Number.isFinite(fill.avgPrice)) return null;
    const cashSign = fill.side === "SLD" || fill.side === "SELL"
      ? 1
      : fill.side === "BOT" || fill.side === "BUY"
        ? -1
        : 0;
    if (cashSign === 0) return null;
    const multiplier = fill.contract.secType === "OPT" ? 100 : 1;
    closeCash += cashSign * fill.avgPrice * Math.abs(fill.quantity) * multiplier;
  }
  return closeCash;
}

/** Entry cash implied by the realized-P&L identity openCash = pnl − closeCash,
 *  in dollars (credit positive, debit negative). Sign-correct for both long
 *  (debit) and short (credit) entries — a buy-to-close ADDS the cover cost to
 *  the basis instead of subtracting it. */
function closedGroupOpenCash(group: PositionFillGroup): number | null {
  if (group.totalPnL == null) return null;
  const closeCash = closedGroupCloseCash(group);
  if (closeCash == null) return null;
  const openCash = group.totalPnL - closeCash;
  return Math.abs(openCash) < 0.01 ? null : openCash;
}

/** Return on risk % for a closed fill group: realized P&L over the entry basis
 *  implied by the P&L identity. Shared by the Executed Orders table cell and
 *  the share-card fallback so both surfaces always agree. */
export function closedGroupReturnPct(group: PositionFillGroup): number | null {
  const openCash = closedGroupOpenCash(group);
  if (openCash == null || group.totalPnL == null) return null;
  return (group.totalPnL / Math.abs(openCash)) * 100;
}

/** Build share data for a position group (aggregated fills).
 *  For BAG/combo closing groups, uses the matching opening group's net combo
 *  price as cost basis for accurate P&L % (e.g. risk reversal opened at $0.25
 *  credit, closed at $2.50 = +900%, not the misleading ~21% from leg notionals).
 *
 *  @param group - The position fill group to build share data for
 *  @param allGroups - All position groups (for finding matching opening fills)
 *  @param portfolioPositions - Portfolio positions (fallback for entry data when opening fills not in allGroups)
 */
export function positionGroupShareData(
  group: PositionFillGroup,
  allGroups?: PositionFillGroup[],
  portfolioPositions?: readonly PortfolioPosition[],
  tradeLogDates?: Record<string, string>,
  contractOpenDates?: Record<string, string>,
): SharePnlData {
  let pnlPct: number | null = null;
  let entryPrice: number | null = null;
  let entryTime: string | null = resolveStockEntryTime(group, allGroups);

  if (group.totalPnL != null && group.isClosing) {
    const hasBagFills = group.fills.some((f) => f.contract.secType === "BAG");
    let entryNotional = 0;

    if (hasBagFills && allGroups) {
      const openingBasis = resolveOpeningLegBasis(group, allGroups);
      entryPrice = openingBasis.entryPrice;
      entryNotional = openingBasis.entryNotional;
      entryTime = openingBasis.entryTime;
    }

    // Fallback for non-BAG closing groups: find matching opening fills
    if (!hasBagFills && allGroups) {
      const openingBasis = resolveOpeningLegBasis(group, allGroups);
      if (openingBasis.entryPrice != null) {
        entryPrice = openingBasis.entryPrice;
        entryTime = openingBasis.entryTime;
        if (entryNotional === 0) {
          entryNotional = openingBasis.entryNotional;
        }
      }
    }

    // Fallback to portfolio position data if we couldn't find opening fills
    // (happens when position was opened on a previous day)
    if (entryPrice == null && portfolioPositions) {
      // Match by ticker AND structure to avoid picking up a different position
      // on the same underlying (e.g., new PLTR Bull Call Spread vs closed PLTR Long Call).
      // Extract key structure words from the group description for fuzzy matching.
      const descWords = group.description.replace(/[()$,]/g, " ").toLowerCase().split(/\s+/).filter(Boolean);
      const closeStrikes = new Set(
        group.fills
          .filter((f) => f.contract.secType === "OPT")
          .map((f) => f.contract.strike)
          .filter((s): s is number => s != null),
      );
      const matchingPosition = portfolioPositions.find((p) => {
        if (p.ticker !== group.symbol) return false;
        // Every strike in the closed group must exist on the candidate's legs —
        // word overlap alone matched a closed MU $1000 Call to a live $1050 Call.
        if (closeStrikes.size > 0) {
          const legStrikes = new Set(p.legs.map((l) => l.strike).filter((s): s is number => s != null));
          if (![...closeStrikes].every((strike) => legStrikes.has(strike))) return false;
        }
        const posWords = p.structure.replace(/[()$,]/g, " ").toLowerCase().split(/\s+/).filter(Boolean);
        // At least 2 key words must overlap (e.g., "long" + "call", or "bull" + "spread")
        const overlap = posWords.filter((w) => descWords.includes(w));
        return overlap.length >= 2;
      });
      if (matchingPosition) {
        // PortfolioLeg.avg_cost is per-contract for options (already × 100) and per-share for stocks.
        // entryPrice + entryNotional in this function follow the per-share convention,
        // so divide by the leg's multiplier when constructing entryPrice from avg_cost.
        const legMultiplier = (leg: typeof matchingPosition.legs[number]) => (leg.type === "Stock" ? 1 : 100);
        if (matchingPosition.legs.length === 1) {
          const onlyLeg = matchingPosition.legs[0];
          entryPrice = onlyLeg.avg_cost / legMultiplier(onlyLeg);
        } else if (matchingPosition.legs.length > 1 && matchingPosition.contracts > 0) {
          // Debit positive / credit negative — same polarity as
          // resolveOpeningLegBasis and closedGroupOpenCash. avg_cost may already
          // be signed on shorts, so take magnitude and apply direction.
          const netCost = matchingPosition.legs.reduce((sum, leg) => {
            const premium = Math.abs(leg.avg_cost) / legMultiplier(leg);
            const sign = leg.direction === "LONG" ? 1 : -1;
            return sum + sign * premium;
          }, 0);
          entryPrice = netCost;
        }
        // Use entry_date from portfolio (date only, no time)
        if (entryTime == null && matchingPosition.entry_date) {
          entryTime = matchingPosition.entry_date;
        }
        // Calculate notional for P&L %
        if (entryNotional === 0 && entryPrice != null) {
          const positionMultiplier = matchingPosition.legs.some((leg) => leg.type !== "Stock") ? 100 : 1;
          entryNotional = Math.abs(entryPrice) * (matchingPosition.contracts || group.totalQuantity) * positionMultiplier;
        }
      }
    }

    // Fallback for fully-closed positions no longer in portfolio: derive the
    // entry basis from the realized-P&L identity (openCash = pnl − closeCash),
    // which is sign-correct for both debit (long) and credit (short) entries.
    if (entryPrice == null) {
      const openCash = closedGroupOpenCash(group);
      if (openCash != null) {
        const comboUnits = Math.max(group.totalQuantity, 1);
        // Per-group multiplier: ×100 only when the group carries an option
        // (OPT/BAG) fill; a stock-only group's basis is already per share.
        const groupMultiplier = group.fills.some(
          (f) => f.contract.secType === "OPT" || f.contract.secType === "BAG",
        ) ? 100 : 1;
        entryPrice = -(openCash / groupMultiplier) / comboUnits;
        if (entryNotional === 0) {
          entryNotional = Math.abs(openCash);
        }
      }
    }

    if (entryNotional > 0) {
      pnlPct = (group.totalPnL / entryNotional) * 100;
    } else {
      pnlPct = closedGroupReturnPct(group);
    }
  }

  // Exit time is the closing group's time
  const exitTime = group.isClosing ? group.time : null;

  // Per-contract opening-fill date: the last honest entry source for a
  // position opened days ago and fully closed today. It is gone from the
  // portfolio, its opening fills are outside the executed-orders lookback, and
  // the per-ticker trade_log_dates map below carries only the close date. The
  // realized-P&L identity above recovers the entry PRICE but no time, so
  // without this the share card silently loses its hold duration. Guard so a
  // stale/bad open date can never post-date the exit.
  if (entryTime == null && contractOpenDates) {
    const opened = groupEarliestOpenDate(group, contractOpenDates);
    if (opened && (exitTime == null || isEarlierLocalDay(opened, exitTime))) {
      entryTime = opened;
    }
  }

  // Fallback entry time from trade_log for fully-closed positions. The map
  // holds each ticker's LATEST journal date, so once the closing fill is
  // journaled the value is the close date itself — only a date from an
  // earlier day can be a real entry.
  if (entryTime == null && tradeLogDates?.[group.symbol]) {
    const candidate = tradeLogDates[group.symbol];
    if (exitTime == null || isEarlierLocalDay(candidate, exitTime)) {
      entryTime = candidate;
    }
  }

  return {
    description: group.description,
    pnl: group.totalPnL ?? null,
    pnlPct,
    commission: group.totalCommission,
    fillPrice: group.netPrice,
    entryPrice,
    exitPrice: group.isClosing ? group.netPrice : null,
    entryTime,
    exitTime,
    time: group.time ? new Date(group.time).toLocaleString() : "",
  };
}

/* ─── Executed Orders: Position Grouping ───────────────────────────────────
 * Groups individual IB fills into position-level rows (opening / closing).
 * BAG fills are the combo order envelope; OPT fills are the individual legs.
 * Fills within 60s of each other for the same underlying are one position group.
 */
export type PositionFillGroup = {
  id: string;
  symbol: string;
  description: string;
  isClosing: boolean;
  totalQuantity: number;
  netPrice: number | null;
  totalCommission: number;
  totalPnL: number | null;
  time: string;
  fills: ExecutedOrder[];
};

function deriveGroupDescription(
  fills: ExecutedOrder[],
  isClosing: boolean,
  portfolioPositions?: readonly PortfolioPosition[],
): string {
  return buildExecutedGroupDescription(fills, isClosing, portfolioPositions);
}

export function groupExecutedOrders(
  fills: ExecutedOrder[],
  portfolioPositions?: readonly PortfolioPosition[],
): PositionFillGroup[] {
  if (fills.length === 0) return [];

  // Separate cancelled orders (keep as-is, ungrouped)
  const cancelled = fills.filter((f) => f.side === "CANCELLED");
  const real = fills.filter((f) => f.side !== "CANCELLED");

  // IB's commission report (which carries realizedPNL) arrives async,
  // sometimes seconds after the execution event. When it hasn't landed yet
  // realizedPNL is null on the fill, and the naive "realizedPNL > 0" check
  // mis-classifies a buy-to-close on a short put as opening a new long put.
  // Fall back to portfolio context: if the fill direction opposes an existing
  // leg, the trade reduces (closes) that leg.
  const fillNormalizedRight = (
    fill: ExecutedOrder,
  ): "C" | "P" | null => {
    const r = fill.contract.right;
    if (r === "C" || r === "CALL") return "C";
    if (r === "P" || r === "PUT") return "P";
    return null;
  };

  const portfolioLegBasisFor = (
    fill: ExecutedOrder,
  ): { direction: "LONG" | "SHORT"; avgCost: number } | null => {
    if (fill.contract.secType !== "OPT") return null;
    const right = fillNormalizedRight(fill);
    if (!right || fill.contract.expiry == null || fill.contract.strike == null) return null;
    const dir = findPortfolioLegDirection(
      portfolioPositions,
      fill.contract.symbol,
      fill.contract.expiry,
      fill.contract.strike,
      right,
    );
    if (!dir) return null;
    if (!portfolioPositions) return null;
    const targetExpiry = fill.contract.expiry?.replace(/-/g, "") ?? "";
    const target = portfolioPositions.find(
      (p) => p.ticker.toUpperCase() === fill.contract.symbol.toUpperCase()
        && p.expiry.replace(/-/g, "") === targetExpiry,
    );
    const leg = target?.legs.find(
      (l) => l.type === (right === "C" ? "Call" : "Put") && l.strike === fill.contract.strike,
    );
    return { direction: dir, avgCost: leg?.avg_cost != null ? Math.abs(leg.avg_cost) : 0 };
  };

  const isClosingFill = (fill: ExecutedOrder): boolean => {
    // Primary signal: IB populated realizedPNL on the commission report.
    // Applies to every sec type — a stock (or future) SELL-to-close / BUY-to-cover
    // carries realizedPNL just as an option close does.
    if (fill.realizedPNL != null && Math.abs(fill.realizedPNL) > 0.01) return true;
    // Fallback (options only): this fill closes against an existing portfolio leg.
    if (fill.contract.secType !== "OPT") return false;
    // BOT against a SHORT leg, or SLD against a LONG leg = reduces the position.
    const basis = portfolioLegBasisFor(fill);
    if (!basis) return false;
    if ((fill.side === "BOT" || fill.side === "BUY") && basis.direction === "SHORT") return true;
    if ((fill.side === "SLD" || fill.side === "SELL") && basis.direction === "LONG") return true;
    return false;
  };

  // For a detected close where IB hasn't returned realizedPNL yet, compute
  // P&L from the portfolio leg's avg_cost (per-contract, already × multiplier
  // per IB convention). Returns null when no basis is available (fully-closed
  // position whose original open was in a prior session).
  const fallbackPnlFor = (fill: ExecutedOrder): number | null => {
    if (fill.realizedPNL != null && Math.abs(fill.realizedPNL) > 0.01) return null;
    const basis = portfolioLegBasisFor(fill);
    if (!basis || basis.avgCost <= 0) return null;
    if (fill.avgPrice == null || !Number.isFinite(fill.avgPrice)) return null;
    const closePerContract = fill.avgPrice * 100;
    const qty = Math.abs(fill.quantity);
    if (basis.direction === "LONG") {
      // Closed long: profit when close price > entry premium
      return (closePerContract - basis.avgCost) * qty;
    }
    // Closed short: profit when entry premium > close price (paid less to buy back)
    return (basis.avgCost - closePerContract) * qty;
  };

  type MinuteBucket = {
    symbol: string;
    correlation: string | null;
    latestMs: number | null;
    opens: ExecutedOrder[];
    closes: ExecutedOrder[];
    bags: ExecutedOrder[];
  };

  const buckets: MinuteBucket[] = [];
  const durableCorrelation = (fill: ExecutedOrder): string | null => {
    if (typeof fill.orderRef === "string" && fill.orderRef.trim()) return `ref:${fill.orderRef.trim()}`;
    if (typeof fill.permId === "number" && Number.isFinite(fill.permId) && fill.permId > 0) return `perm:${fill.permId}`;
    if (typeof fill.orderId === "number" && Number.isFinite(fill.orderId) && fill.orderId > 0) return `order:${fill.orderId}`;
    return null;
  };
  const sortedReal = [...real].sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
  for (const fill of sortedReal) {
    const sym = fill.contract.symbol;
    const correlation = durableCorrelation(fill);
    const fillMs = Date.parse(fill.time);
    let target = correlation
      ? buckets.find((bucket) => bucket.symbol === sym && bucket.correlation === correlation)
      : [...buckets].reverse().find((bucket) => (
          bucket.symbol === sym
          && bucket.correlation === null
          && bucket.latestMs != null
          && Number.isFinite(fillMs)
          && Math.abs(fillMs - bucket.latestMs) <= 60_000
        ));
    if (!target) {
      target = {
        symbol: sym,
        correlation,
        latestMs: Number.isFinite(fillMs) ? fillMs : null,
        opens: [],
        closes: [],
        bags: [],
      };
      buckets.push(target);
    }
    if (Number.isFinite(fillMs)) target.latestMs = Math.max(target.latestMs ?? fillMs, fillMs);

    if (fill.contract.secType === "BAG") {
      target.bags.push(fill);
    } else if (isClosingFill(fill)) {
      target.closes.push(fill);
    } else {
      target.opens.push(fill);
    }
  }

  const assignBagToBucket = (
    bag: ExecutedOrder,
    bucketSideFills: ExecutedOrder[],
    fallback: ExecutedOrder[],
  ): ExecutedOrder[] => {
    if (bucketSideFills.length === 0) return [...fallback];
    const bagTime = Date.parse(bag.time);
    const safeBagTime = Number.isNaN(bagTime) ? null : bagTime;
    let bestSide: ExecutedOrder[] = [];
    let bestDistance = Number.POSITIVE_INFINITY;

    for (const targetFill of bucketSideFills) {
      const targetTime = Date.parse(targetFill.time);
      if (Number.isNaN(targetTime) || safeBagTime == null) continue;
      const delta = Math.abs(targetTime - safeBagTime);
      if (delta < bestDistance) {
        bestDistance = delta;
        bestSide = [targetFill];
      }
    }

    if (!Number.isFinite(bestDistance)) return [...fallback];
    return bestSide;
  };

  const makeGroup = (
    groupFills: ExecutedOrder[],
    isClosing: boolean,
  ): PositionFillGroup => {
    const optFills = groupFills.filter((f) => f.contract.secType !== "BAG");
    const sym = groupFills[0].contract.symbol;
    const bagFills = groupFills.filter((f) => f.contract.secType === "BAG");
    const totalQty = bagFills.length > 0
      ? bagFills.reduce((sum, f) => sum + f.quantity, 0)
      : optFills.reduce((sum, f) => sum + f.quantity, 0);

    // Net price: BAG fill has the combo price, single-leg uses weighted avg
    let netPrice: number | null = null;
    if (bagFills.length > 0) {
      const complete = bagFills.every((fill) => (
        fill.avgPrice != null && Number.isFinite(fill.avgPrice) && Number.isFinite(fill.quantity) && fill.quantity > 0
      ));
      if (complete) {
        const bagQty = bagFills.reduce((sum, fill) => sum + fill.quantity, 0);
        netPrice = bagQty > 0
          ? Number((bagFills.reduce((sum, fill) => sum + fill.avgPrice! * fill.quantity, 0) / bagQty).toFixed(4))
          : null;
      }
    } else if (optFills.length > 0) {
      const totalQty = optFills.reduce((s, f) => s + f.quantity, 0);
      const weightedSum = optFills.reduce((s, f) => s + (f.avgPrice ?? 0) * f.quantity, 0);
      netPrice = totalQty > 0 ? Number((weightedSum / totalQty).toFixed(4)) : null;
    }

    const totalCommission = optFills.reduce((sum, f) => sum + (f.commission ?? 0), 0);
    let totalPnL: number | null = null;
    if (isClosing) {
      totalPnL = optFills.reduce((sum, f) => {
        if (f.realizedPNL != null && Math.abs(f.realizedPNL) > 0.01) return sum + f.realizedPNL;
        // realizedPNL not delivered (commission report still in flight or
        // session restart lost it). Fall back to portfolio basis for the leg.
        const fallback = fallbackPnlFor(f);
        return sum + (fallback ?? 0);
      }, 0);
      // If every fill in the group failed both signals, surface null instead
      // of a misleading $0.
      const anySignal = optFills.some(
        (f) => (f.realizedPNL != null && Math.abs(f.realizedPNL) > 0.01) || fallbackPnlFor(f) != null,
      );
      if (!anySignal) totalPnL = null;
    }

    const latestTime = groupFills.reduce((maxTime, f) => {
      const current = Date.parse(f.time);
      const previous = Date.parse(maxTime);
      if (Number.isNaN(current)) return maxTime;
      if (Number.isNaN(previous)) return f.time;
      return current > previous ? f.time : maxTime;
    }, groupFills[0].time);

    return {
      id: `${sym}_${Date.parse(groupFills[0].time).toString()}`,
      symbol: sym,
      description: deriveGroupDescription(groupFills, isClosing, portfolioPositions),
      isClosing,
      totalQuantity: totalQty,
      netPrice,
      totalCommission,
      totalPnL,
      time: latestTime,
      fills: groupFills,
    };
  };

  const nextId = (() => {
    let id = 0;
    return () => {
      id += 1;
      return `position-group-${id}`;
    };
  })();

  const result: PositionFillGroup[] = [];
  for (const bucket of buckets) {
    const { opens, closes, bags } = bucket;
    if (opens.length > 0 && closes.length > 0) {
      const closeBuckets: ExecutedOrder[] = [];
      const openBuckets: ExecutedOrder[] = [];

      for (const bag of bags) {
        const closeDistances = assignBagToBucket(bag, closes, closes);
        const openDistances = assignBagToBucket(bag, opens, opens);
        if (closeDistances.length > 0 && openDistances.length > 0) {
          // If both have valid distances, pick the nearer side.
          const bagTime = Date.parse(bag.time);
          const closeDist = closeDistances.map((f) => Math.abs(Date.parse(f.time) - bagTime))[0];
          const openDist = openDistances.map((f) => Math.abs(Date.parse(f.time) - bagTime))[0];
          if (closeDist <= openDist) closeBuckets.push(bag);
          else openBuckets.push(bag);
        } else if (closeDistances.length > 0) {
          closeBuckets.push(bag);
        } else {
          openBuckets.push(bag);
        }
      }

      const closeGroupFills = [...closes, ...closeBuckets];
      const openGroupFills = [...opens, ...openBuckets];

      if (closeGroupFills.length > 0) {
        result.push({ ...makeGroup(closeGroupFills, true), id: `${nextId()}-close` });
      }
      if (openGroupFills.length > 0) {
        result.push({ ...makeGroup(openGroupFills, false), id: `${nextId()}-open` });
      }
      continue;
    }

    if (closes.length > 0) {
      result.push({ ...makeGroup([...closes, ...bags], true), id: `${nextId()}-close` });
    } else if (opens.length > 0) {
      result.push({ ...makeGroup([...opens, ...bags], false), id: `${nextId()}-open` });
    } else if (bags.length > 0) {
      result.push({ ...makeGroup(bags, false), id: `${nextId()}-open` });
    }
  }

  // Add cancelled orders as individual groups
  for (const c of cancelled) {
    result.push({
      id: c.execId,
      symbol: c.contract.symbol || c.symbol,
      description: `Cancelled ${c.symbol}`,
      isClosing: false,
      totalQuantity: c.quantity,
      netPrice: c.avgPrice,
      totalCommission: 0,
      totalPnL: null,
      time: c.time,
      fills: [c],
    });
  }

  // Sort by latest execution time descending
  result.sort((a, b) => {
    const bMs = Date.parse(b.time);
    const aMs = Date.parse(a.time);
    if (Number.isNaN(aMs) && Number.isNaN(bMs)) return 0;
    if (Number.isNaN(aMs)) return 1;
    if (Number.isNaN(bMs)) return -1;
    return bMs - aMs;
  });
  return result;
}

export function blotterShareData(t: BlotterTrade): SharePnlData {
  const lastExec = t.executions.length > 0 ? t.executions[t.executions.length - 1] : null;
  const realizedPnl = t.realized_pnl ?? null;
  const realizedBasisRaw = t.realized_cost_basis ?? t.cost_basis;
  const realizedBasis = realizedBasisRaw != null ? Math.abs(realizedBasisRaw) : 0;
  const pnlPct = realizedPnl != null && realizedBasis > 0
    ? (realizedPnl / realizedBasis) * 100
    : null;
  // Derive per-unit entry/exit from execution prices (weighted average)
  let entryPrice: number | null = null;
  let exitPrice: number | null = null;
  if (t.executions.length >= 2) {
    const firstSide = t.executions[0].side;
    const openExecs = t.executions.filter((e) => e.side === firstSide);
    const closeExecs = t.executions.filter((e) => e.side !== firstSide);
    if (openExecs.length > 0) {
      const fill = blotterFillPrice({ executions: openExecs });
      entryPrice = fill.aggregated ? null : fill.price;
    }
    if (closeExecs.length > 0) {
      const fill = blotterFillPrice({ executions: closeExecs });
      exitPrice = fill.aggregated ? null : fill.price;
    }
  }
  // Derive entry and exit times from executions
  let entryTime: string | null = null;
  let exitTime: string | null = null;
  if (t.executions.length >= 2) {
    const firstSide = t.executions[0].side;
    const openExecs = t.executions.filter((e) => e.side === firstSide);
    const closeExecs = t.executions.filter((e) => e.side !== firstSide);
    if (openExecs.length > 0 && openExecs[0].time) {
      // Use earliest opening execution time
      entryTime = openExecs.reduce((earliest, e) => {
        if (!e.time) return earliest;
        if (!earliest) return e.time;
        return Date.parse(e.time) < Date.parse(earliest) ? e.time : earliest;
      }, null as string | null);
    }
    if (closeExecs.length > 0 && closeExecs[closeExecs.length - 1].time) {
      // Use latest closing execution time
      exitTime = closeExecs.reduce((latest, e) => {
        if (!e.time) return latest;
        if (!latest) return e.time;
        return Date.parse(e.time) > Date.parse(latest) ? e.time : latest;
      }, null as string | null);
    }
  }

  return {
    description: t.contract_desc || t.symbol,
    pnl: realizedPnl,
    pnlPct,
    commission: t.total_commission,
    fillPrice: lastExec?.price ?? null,
    entryPrice,
    exitPrice,
    entryTime,
    exitTime,
    time: lastExec?.time ? new Date(lastExec.time).toLocaleString() : "",
  };
}
