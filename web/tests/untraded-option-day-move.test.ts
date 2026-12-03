/**
 * An untraded option with a one-sided book has no measurable day move.
 *
 * Live 2026-12-03: IWO 18 Dec 2026 380C (300 long, held since 2026-10-21)
 * showed Day Chg +127.96% / Today P&L +$9,597. Volume 0 for weeks, NBBO
 * 0 / 4.90. IB's reqPnLSingle (ib_daily_pnl +9,596.76) and its CLOSE tick
 * (0.245) are both model marks against today's model mark 0.565, while the
 * underlying moved +0.4% (355.04 -> 356.5). Operator decision: render
 * "—" with a flag instead of a model-mark difference.
 */
import { describe, it, expect } from "vitest";
import { optionKey } from "../lib/pricesProtocol";
import type { PriceData } from "../lib/pricesProtocol";
import type { PortfolioData, PortfolioPosition } from "../lib/types";
import {
  getOptionDailyChg,
  getTodayPnlDollars,
  hasUnmarketableOptionLeg,
} from "../lib/positionUtils";
import { computeDayMoveBreakdown } from "../lib/dayMoveBreakdown";

const KEY = optionKey({ symbol: "IWO", expiry: "20261218", strike: 380, right: "C" });

function quote(overrides: Partial<PriceData> = {}): PriceData {
  return {
    symbol: KEY, last: null, lastIsCalculated: false,
    bid: null, ask: 4.9, bidSize: null, askSize: null,
    volume: 0, high: null, low: null, open: null, close: 0.245,
    delta: null, gamma: null, theta: null, vega: null, impliedVol: null, undPrice: null,
    timestamp: new Date().toISOString(),
    ...overrides,
  };
}

const iwo: PortfolioPosition = {
  id: 3,
  ticker: "IWO",
  structure: "Long Call $380.0",
  structure_type: "Option",
  risk_profile: "defined",
  expiry: "2026-12-18",
  contracts: 300,
  direction: "LONG",
  entry_cost: 70254.9,
  max_risk: 70254.9,
  market_value: 16949.76,
  ib_daily_pnl: 9596.76,
  kelly_optimal: null,
  target: null,
  stop: null,
  entry_date: "2026-10-21",
  legs: [{
    direction: "LONG" as const,
    contracts: 300,
    type: "Call" as const,
    strike: 380,
    entry_cost: 70254.9,
    avg_cost: 234.18,
    market_price: 0.56499215,
    market_price_is_calculated: true,
    market_value: 16949.76,
  }],
};

describe("untraded option with a one-sided book", () => {
  it("is flagged as having no market", () => {
    expect(hasUnmarketableOptionLeg(iwo, { [KEY]: quote() })).toBe(true);
  });

  it("Today P&L is unavailable even with IB's daily P&L present", () => {
    expect(getTodayPnlDollars(iwo, { [KEY]: quote() })).toBeNull();
  });

  it("Day Chg is unavailable", () => {
    expect(getOptionDailyChg(iwo, { [KEY]: quote() })).toBeNull();
  });

  it("is excluded from the Day Move breakdown", () => {
    const portfolio = { positions: [iwo] } as unknown as PortfolioData;
    const { rows, total } = computeDayMoveBreakdown(portfolio, { [KEY]: quote() });
    expect(rows).toHaveLength(0);
    expect(total).toBe(0);
  });

  it("a traded contract keeps IB's daily P&L", () => {
    const prices = { [KEY]: quote({ volume: 12 }) };
    expect(hasUnmarketableOptionLeg(iwo, prices)).toBe(false);
    expect(getTodayPnlDollars(iwo, prices)).toBe(9596.76);
  });

  it("a two-sided book keeps IB's daily P&L", () => {
    const prices = { [KEY]: quote({ bid: 0.5, ask: 0.6 }) };
    expect(hasUnmarketableOptionLeg(iwo, prices)).toBe(false);
    expect(getTodayPnlDollars(iwo, prices)).toBe(9596.76);
  });

  it("unknown volume is not treated as untraded", () => {
    const prices = { [KEY]: quote({ volume: null }) };
    expect(hasUnmarketableOptionLeg(iwo, prices)).toBe(false);
  });

  it("no quote at all is not treated as untraded", () => {
    expect(hasUnmarketableOptionLeg(iwo, {})).toBe(false);
    expect(getTodayPnlDollars(iwo, {})).toBe(9596.76);
  });
});
