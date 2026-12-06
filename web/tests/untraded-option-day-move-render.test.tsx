/**
 * @vitest-environment jsdom
 *
 * IWO 380C 2026-12-03: an untraded option with a one-sided book renders
 * Today P&L as "—" with the no-market flag, not IB's model-mark +$9,597.
 */
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import PositionTable, { POSITION_COLUMN_DEFAULTS, type PositionColumnVisibility } from "../components/PositionTable";
import { NO_MARKET_DAY_MOVE_TITLE } from "../lib/positionUtils";
import { optionKey, type PriceData } from "../lib/pricesProtocol";
import type { PortfolioPosition } from "../lib/types";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("../components/InstrumentDetailModal", () => ({ default: () => null }));
afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

// PositionTable masks ib_daily_pnl off a US trading day. Pin Wednesday so the
// traded-contract assertion does not follow the weekend wall clock.
const TRADING_DAY_ISO = "2026-08-26T16:32:06Z";

function onTradingDay(): void {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(TRADING_DAY_ISO));
}

const KEY = optionKey({ symbol: "IWO", expiry: "20261218", strike: 380, right: "C" });
const iwo: PortfolioPosition = {
  id: 3, ticker: "IWO", structure: "Long Call $380.0", structure_type: "Option",
  risk_profile: "defined", expiry: "2026-12-18", contracts: 300, direction: "LONG",
  entry_cost: 70254.9, max_risk: 70254.9, market_value: 16949.76, ib_daily_pnl: 9596.76,
  kelly_optimal: null, target: null, stop: null, entry_date: "2026-10-21",
  legs: [{
    direction: "LONG" as const, contracts: 300, type: "Call" as const, strike: 380,
    entry_cost: 70254.9, avg_cost: 234.18, market_price: 0.56499215,
    market_price_is_calculated: true, market_value: 16949.76,
  }],
};

function quote(overrides: Partial<PriceData> = {}): PriceData {
  return {
    symbol: KEY, last: null, lastIsCalculated: false, bid: null, ask: 4.9,
    bidSize: null, askSize: null, volume: 0, high: null, low: null, open: null, close: 0.245,
    delta: null, gamma: null, theta: null, vega: null, impliedVol: null, undPrice: null,
    timestamp: new Date().toISOString(), ...overrides,
  };
}

const columns = { ...POSITION_COLUMN_DEFAULTS, today_pnl: true, daily_chg: true } as PositionColumnVisibility;

describe("PositionTable — untraded option day move", () => {
  it("renders — with the no-market flag", () => {
    onTradingDay();
    render(<PositionTable positions={[iwo]} prices={{ [KEY]: quote() }} columnVisibility={columns} />);
    const cell = screen.getByTestId("position-cell-today-pnl");
    expect(cell.textContent).toBe("—");
    expect(cell.getAttribute("title")).toBe(NO_MARKET_DAY_MOVE_TITLE);
  });

  it("a traded contract renders IB's daily P&L without the flag", () => {
    onTradingDay();
    render(<PositionTable positions={[iwo]} prices={{ [KEY]: quote({ volume: 5 }) }} columnVisibility={columns} />);
    const cell = screen.getByTestId("position-cell-today-pnl");
    expect(cell.textContent).toBe("+$9,597");
    expect(cell.getAttribute("title")).toBeNull();
  });
});
