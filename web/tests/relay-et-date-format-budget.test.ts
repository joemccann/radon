/**
 * PERF-079: option ticks must not construct an Intl.DateTimeFormat per prune.
 *
 * onTickPrice calls updateOptionCloseCache, then hydrateAndBroadcast, which
 * calls applyCachedClose. Both call pruneCloseCache, and pruneCloseCache calls
 * etDateString. Each call built a new formatter. One thousand option tickPrice
 * events therefore built two thousand formatters.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const projectRoot = resolve(fileURLToPath(import.meta.url), "../../..");
const source = readFileSync(resolve(projectRoot, "scripts", "ib_realtime_server.js"), "utf8");

const TICKS = 1000;
const FORMATTER_BUDGET = 1;

function extractFunction(name: string): string {
  const match = source.match(new RegExp(`^function ${name}\\([\\s\\S]*?^\\}`, "m"));
  if (!match) throw new Error(`missing ${name} in scripts/ib_realtime_server.js`);
  return match[0];
}

type ClosePath = {
  etDateString: (date?: Date) => string;
  updateOptionCloseCache: (symbol: string, closePrice: number) => void;
  applyCachedClose: (data: { symbol: string; close?: number | null }) => void;
};

function loadRelayClosePath(): ClosePath {
  const cacheLets = source.match(
    /^let etDateFormat = null;\nlet etDateMinute = Number\.NaN;\nlet etDateValue = "";\n/m,
  );
  const body = [
    "const optionCloseCache = new Map();",
    "let closeCachePrunedOn = null;",
    "function scheduleCloseCachePersist() {}",
    cacheLets ? cacheLets[0] : "",
    extractFunction("closeCacheExpiry"),
    extractFunction("pruneCloseCache"),
    extractFunction("updateOptionCloseCache"),
    extractFunction("applyCachedClose"),
    extractFunction("etDateString"),
    "return { etDateString, updateOptionCloseCache, applyCachedClose };",
  ].join("\n");
  return new Function(body)() as ClosePath;
}

function countFormatters(run: () => void): number {
  const Real = Intl.DateTimeFormat;
  let constructions = 0;
  function CountingDateTimeFormat(
    this: unknown,
    ...args: ConstructorParameters<typeof Intl.DateTimeFormat>
  ) {
    constructions += 1;
    return Reflect.construct(Real, args, Real);
  }
  const previous = Object.getOwnPropertyDescriptor(Intl, "DateTimeFormat");
  Object.defineProperty(Intl, "DateTimeFormat", {
    configurable: true,
    writable: true,
    value: CountingDateTimeFormat,
  });
  try {
    run();
    return constructions;
  } finally {
    if (previous) Object.defineProperty(Intl, "DateTimeFormat", previous);
  }
}

describe("PERF-079 relay Eastern date formatter budget", () => {
  it("builds at most one formatter for 1000 option tickPrice prunes in one minute", () => {
    const constructions = countFormatters(() => {
      const api = loadRelayClosePath();
      const data = { symbol: "SPY_20261218_740_C", close: 1.25 };
      for (let i = 0; i < TICKS; i++) {
        api.updateOptionCloseCache(data.symbol, data.close);
        api.applyCachedClose(data);
      }
    });
    expect(constructions).toBe(FORMATTER_BUDGET);
  });

  it("keeps the Eastern calendar date across a UTC minute boundary", () => {
    const { etDateString } = loadRelayClosePath();
    expect(etDateString(new Date("2026-12-03T15:00:00Z"))).toBe("2026-12-03");
    expect(etDateString(new Date("2026-12-04T04:59:00Z"))).toBe("2026-12-03");
    expect(etDateString(new Date("2026-12-04T05:00:00Z"))).toBe("2026-12-04");
    expect(etDateString(new Date("2026-07-04T03:59:00Z"))).toBe("2026-07-03");
    expect(etDateString(new Date("2026-07-04T04:00:00Z"))).toBe("2026-07-04");
    expect(etDateString(new Date("2026-12-04T04:59:30Z"))).toBe("2026-12-03");
  });
});
