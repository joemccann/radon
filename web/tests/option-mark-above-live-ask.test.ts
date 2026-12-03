/**
 * A restored option mark must not cross the live side of a one-sided book.
 *
 * Live 2026-12-03 11:55 ET: IWO 18 Dec 2026 380 call rendered C$2.50
 * (MV $75,000, Day Chg +900%) while UW NBBO was 0 / 0.75 with no trades
 * today and IB's portfolio mark was 0.537 ($16,120 for 300 contracts).
 * The relay had remembered an earlier wide two-sided book, the bid then fell
 * to 0, and it restored that stale mid above the live 0.75 ask.
 */
import { describe, it, expect } from "vitest";
import { resolveRealtimePrice } from "../lib/positionUtils";
import type { PriceData } from "../lib/pricesProtocol";

const handlerPath = new URL("../../scripts/ib_tick_handler.js", import.meta.url).pathname;
const { createPriceData, updatePriceFromTickPrice, seedOptionSessionMark } = await import(handlerPath);

const TICK = { BID: 1, ASK: 2, CLOSE: 9 };
const IWO = "IWO_20261218_380_C";
const IB_MARK = 0.5373;

function makePriceData(overrides: Partial<PriceData> = {}): PriceData {
  return {
    symbol: IWO, last: null, lastIsCalculated: false,
    bid: null, ask: null, bidSize: null, askSize: null,
    volume: null, high: null, low: null, open: null, close: null,
    delta: null, gamma: null, theta: null, vega: null, impliedVol: null, undPrice: null,
    timestamp: new Date().toISOString(),
    ...overrides,
  };
}

describe("tick handler — restored mark vs live one-sided book", () => {
  it("does not restore a stale wide mid above the live ask", () => {
    const d = createPriceData(IWO);
    updatePriceFromTickPrice(d, TICK.CLOSE, 0.25);
    updatePriceFromTickPrice(d, TICK.BID, 0.25);
    updatePriceFromTickPrice(d, TICK.ASK, 4.75);
    expect(d.last).toBe(2.5);

    updatePriceFromTickPrice(d, TICK.BID, 0);
    updatePriceFromTickPrice(d, TICK.ASK, 0.75);

    expect(d.ask).toBe(0.75);
    expect(d.last).toBeNull();
  });

  it("does not restore a stale mid below the live bid", () => {
    const d = createPriceData(IWO);
    updatePriceFromTickPrice(d, TICK.BID, 0.4);
    updatePriceFromTickPrice(d, TICK.ASK, 0.6);
    updatePriceFromTickPrice(d, TICK.ASK, 0);
    updatePriceFromTickPrice(d, TICK.BID, 1.2);

    expect(d.bid).toBe(1.2);
    expect(d.last).toBeNull();
  });

  it("does not seed a cached mark above the live ask", () => {
    const d = createPriceData(IWO);
    updatePriceFromTickPrice(d, TICK.ASK, 0.75);
    seedOptionSessionMark(d, { bid: 0.25, ask: 4.75 });
    expect(d.last).toBeNull();
  });

  it("still restores a stale mid that sits inside the live side", () => {
    const d = createPriceData(IWO);
    updatePriceFromTickPrice(d, TICK.BID, 0.4);
    updatePriceFromTickPrice(d, TICK.ASK, 0.6);
    updatePriceFromTickPrice(d, TICK.BID, 0);
    expect(d.ask).toBe(0.6);
    expect(d.last).toBe(0.5);
    expect(d.lastIsCalculated).toBe(true);
  });
});

describe("resolveRealtimePrice — option mark crossing a one-sided book", () => {
  it("drops a mark above the live ask and uses the sync mark", () => {
    const result = resolveRealtimePrice(
      makePriceData({ last: 2.5, lastIsCalculated: true, bid: null, ask: 0.75, close: 0.25 }),
      IB_MARK,
      false,
    );
    expect(result.price).toBe(IB_MARK);
  });

  it("drops a mark below the live bid and uses the sync mark", () => {
    const result = resolveRealtimePrice(
      makePriceData({ last: 0.2, bid: 0.5, ask: null }),
      IB_MARK,
      false,
    );
    expect(result.price).toBe(IB_MARK);
  });

  it("keeps a mark inside the live side", () => {
    const result = resolveRealtimePrice(
      makePriceData({ last: 0.6, bid: null, ask: 0.75 }),
      IB_MARK,
      false,
    );
    expect(result.price).toBe(0.6);
  });
});
