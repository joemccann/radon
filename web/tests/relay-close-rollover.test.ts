import { readFileSync } from "node:fs";
import { createContext, runInContext } from "node:vm";
import ts from "typescript";
import { describe, expect, it, vi } from "vitest";

import { updatePriceFromTickPrice, createPriceData } from "../../scripts/ib_tick_handler.js";
import { closeEpoch } from "../../scripts/lib/closeRollover.js";

const source = readFileSync(new URL("../../scripts/ib_realtime_server.js", import.meta.url), "utf8");
const ast = ts.createSourceFile("relay.js", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
const at = (iso: string) => Date.parse(iso);

describe("closeEpoch", () => {
  it("changes at 04:05 and 09:25 ET and nowhere else in the day", () => {
    const overnight = closeEpoch(at("2026-12-16T06:00:54Z")); // 01:00 ET
    expect(closeEpoch(at("2026-12-16T02:00:00Z"))).toBe(overnight); // 21:00 ET the evening before
    expect(closeEpoch(at("2026-12-16T09:04:59Z"))).toBe(overnight);
    const preMarket = closeEpoch(at("2026-12-16T09:05:00Z"));
    expect(preMarket).not.toBe(overnight);
    expect(closeEpoch(at("2026-12-16T14:24:59Z"))).toBe(preMarket);
    const session = closeEpoch(at("2026-12-16T14:25:00Z"));
    expect(session).not.toBe(preMarket);
    expect(closeEpoch(at("2026-12-16T21:00:00Z"))).toBe(session);
    expect(closeEpoch(at("2026-12-17T09:04:59Z"))).toBe(session);
    expect(closeEpoch(at("2026-12-17T09:05:00Z"))).not.toBe(session);
  });

  it("follows daylight time", () => {
    expect(closeEpoch(at("2026-07-15T08:04:59Z"))).not.toBe(closeEpoch(at("2026-07-15T08:05:00Z")));
    expect(closeEpoch(at("2026-07-15T13:24:59Z"))).not.toBe(closeEpoch(at("2026-07-15T13:25:00Z")));
  });
});

/** The relay's real subscription functions against a fake IB whose close rolls
 *  overnight and, like the live Gateway, only reports it to a new request. */
function relay(startIso: string) {
  let now = at(startIso);
  let ibClose = 8.54;
  let tick: () => void = () => { throw new Error("stale timer was not registered"); };
  const names = new Set(["ensureSymbolState", "startLiveSubscription", "resubscribeAfterCloseRollover"]);
  const nodes = ast.statements.filter((node) =>
    (ts.isFunctionDeclaration(node) && node.name != null && names.has(node.name.text))
    || (ts.isExpressionStatement(node) && ts.isBinaryExpression(node.expression)
      && node.expression.left.getText(ast) === "staleCheckTimer"));
  expect(nodes).toHaveLength(names.size + 1);

  const symbolStates = new Map<string, { tickerId: number | null; data: ReturnType<typeof createPriceData> }>();
  const requestIdToSymbol = new Map<number, string>();
  const ib = {
    cancelMktData: vi.fn(),
    reqMktData: vi.fn((id: number) => {
      queueMicrotask(() => {
        const data = symbolStates.get(requestIdToSymbol.get(id)!)!.data;
        updatePriceFromTickPrice(data, 9, ibClose);
      });
    }),
  };
  const context = createContext({
    closeEpoch, createPriceData, ib, symbolStates, requestIdToSymbol,
    Date: { now: () => now },
    nowIso: () => new Date(now).toISOString(),
    ibConnected: true, nextRequestId: 0, shuttingDown: false, ibGatewayRestarting: false,
    optionSessionCache: new Map(), seedOptionSessionMark() {}, requestFundamentals() {},
    symbolSubscribers: new Map(), console: { log() {}, warn() {}, error() {} },
    // Off-hours recovery ladder: idle.
    isUSMarketHours: () => false,
    summarizeSubscriptionFreshness: () => ({ activeSubscriptions: 1, subscribedSymbols: 1, lastTickAt: now }),
    decideHealthWrite: () => ({}), applyOperatorHold: () => ({ action: "none" }),
    staleReconnectCycles: 0, lastFarmStateCode: null, lastEscalationAt: null, relayHealthInError: false,
    lastTickHeartbeatAt: 0, ibDisconnectedSinceAt: null, operatorHoldActive: false, lastTickTimestamp: null,
    setInterval: (fn: () => void) => { tick = fn; return 1; },
    STALE_CHECK_INTERVAL_MS: 30_000,
  });
  runInContext(nodes.map((node) => node.getText(ast)).join("\n"), context);
  return {
    ib, symbolStates, context,
    subscribe: (key: string) => runInContext(`startLiveSubscription(${JSON.stringify(key)}, { symbol: ${JSON.stringify(key)} })`, context),
    rollClose: (close: number) => { ibClose = close; },
    tickAt: async (iso: string) => { now = at(iso); tick(); await Promise.resolve(); },
  };
}

describe("relay refreshes the prior close after it rolls", () => {
  it("replaces the two-sessions-old close on a line opened at 01:00 ET (ANTQ 2026-12-16)", async () => {
    const r = relay("2026-12-16T06:00:54Z");
    r.subscribe("ANTQ");
    await Promise.resolve();
    expect(r.symbolStates.get("ANTQ")!.data.close).toBe(8.54);

    r.rollClose(7.67);
    await r.tickAt("2026-12-16T09:00:00Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(1);

    await r.tickAt("2026-12-16T09:05:10Z");
    expect(r.symbolStates.get("ANTQ")!.data.close).toBe(7.67);
    expect(r.ib.cancelMktData).toHaveBeenCalledExactlyOnceWith(1);

    await r.tickAt("2026-12-16T09:05:40Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(2);
    await r.tickAt("2026-12-16T14:25:10Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(3);
    await r.tickAt("2026-12-16T20:00:00Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(3);
  });

  it("waits for the socket and skips lines IB already cancelled", async () => {
    const r = relay("2026-12-16T06:00:54Z");
    r.subscribe("ANTQ");
    r.subscribe("DEAD");
    r.symbolStates.get("DEAD")!.tickerId = null;
    r.context.ibConnected = false;
    await r.tickAt("2026-12-16T09:05:10Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(2);
    r.context.ibConnected = true;
    await r.tickAt("2026-12-16T09:05:40Z");
    expect(r.ib.reqMktData).toHaveBeenCalledTimes(3);
    expect(r.symbolStates.get("DEAD")!.tickerId).toBeNull();
  });
});

describe("option close cache at startup", () => {
  it("loads without touching the Eastern date cache before it is initialized", () => {
    // Real source order from the cache section through the date helper.
    const begin = source.indexOf("const optionCloseCache");
    const call = source.indexOf("\nloadCloseCache();");
    const dateState = source.indexOf("\nlet etDateFormat = null;");
    const stop = source.indexOf("async function loadSessionCache");
    const start = Math.min(begin, dateState);
    expect(call).toBeGreaterThan(0);
    const warn = vi.fn();
    const context = createContext({
      CLOSE_CACHE_PATH: "x", warn, Intl, Date,
      fs: { existsSync: () => true, readFileSync: () => '{"SPY_20990115_500_C": 4}' },
      console: { log() {}, warn }, setTimeout() {}, verbose() {},
    });
    runInContext(source.slice(start, stop).replace(/^const CLOSE_CACHE_PATH.*$/m, ""), context);
    expect(warn).not.toHaveBeenCalled();
    expect(runInContext("optionCloseCache.get('SPY_20990115_500_C')", context)).toBe(4);
  });
});
