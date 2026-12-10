import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * POST /api/orders/place auto-enables `overnight` for stock limit orders during
 * the IBKR overnight session (20:00-03:50 ET). An explicit caller value wins.
 * Stops, options, and other TIFs are rejected before FastAPI.
 */
const mockRadonFetch = vi.fn();
const mockReadDataFile = vi.fn();
const mockReadOrdersSnapshotFromDb = vi.fn();
const mockMarketState = vi.fn();

vi.mock("@/lib/radonApi", () => ({
  radonFetch: mockRadonFetch,
  RadonApiError: class extends Error {
    status = 0;
    detail = "";
    constructor(status: number, detail: string) {
      super(detail);
      this.status = status;
      this.detail = detail;
    }
  },
}));
vi.mock("@tools/data-reader", () => ({ readDataFile: mockReadDataFile }));
vi.mock("@tools/schemas/ib-orders", () => ({ OrdersData: {} }));
vi.mock("@/lib/orders/readOrdersFromDb", () => ({
  readOrdersSnapshotFromDb: mockReadOrdersSnapshotFromDb,
}));
vi.mock("@/lib/serviceHealthWindows", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/serviceHealthWindows")>()),
  getMarketStateFromDate: mockMarketState,
}));

const OVERNIGHT = new Date("2026-08-28T01:00:00.000Z"); // 21:00 ET Thursday
const RTH = new Date("2026-07-09T15:00:00.000Z"); // 11:00 ET Thursday

async function place(body: Record<string, unknown>) {
  const { POST } = await import("../app/api/orders/place/route");
  return POST(
    new Request("http://localhost/api/orders/place", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}

function forwarded(): Record<string, unknown> {
  const body = mockRadonFetch.mock.calls[0]?.[1]?.body as string;
  return JSON.parse(body);
}

const ORDER = { type: "stock", symbol: "SQQQ", action: "BUY", quantity: 10, limitPrice: 18.5, tif: "DAY" };

describe("POST /api/orders/place — overnight session", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.useFakeTimers();
    mockRadonFetch.mockReset().mockResolvedValue({ status: "ok", permId: 1, orderId: 1 });
    mockReadDataFile.mockReset().mockResolvedValue({ ok: true, data: { positions: [] } });
    mockReadOrdersSnapshotFromDb.mockReset().mockResolvedValue({
      last_sync: "2026-08-28T01:00:00Z",
      open_orders: [],
      executed_orders: [],
      open_count: 0,
      executed_count: 0,
    });
    mockMarketState.mockReset().mockReturnValue("closed");
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("auto-enables overnight for a stock limit during the overnight window", async () => {
    vi.setSystemTime(OVERNIGHT);
    await place(ORDER);
    expect(forwarded().overnight).toBe(true);
  });

  it("keeps overnight false during RTH when the caller omits it", async () => {
    vi.setSystemTime(RTH);
    mockMarketState.mockReturnValue("open");
    await place(ORDER);
    expect(forwarded().overnight).toBe(false);
  });

  it("respects an explicit false during the overnight window", async () => {
    vi.setSystemTime(OVERNIGHT);
    await place({ ...ORDER, overnight: false });
    expect(forwarded().overnight).toBe(false);
  });

  it("accepts includeOvernight as the same explicit flag", async () => {
    vi.setSystemTime(RTH);
    mockMarketState.mockReturnValue("open");
    await place({ ...ORDER, includeOvernight: true });
    expect(forwarded().overnight).toBe(true);
  });

  it("rejects an explicit overnight GTC before FastAPI (IBEOS is DAY only)", async () => {
    vi.setSystemTime(RTH);
    mockMarketState.mockReturnValue("extended");
    const res = await place({ ...ORDER, tif: "GTC", overnight: true });
    expect(res.status).toBe(400);
    const body = await res.json();
    expect(body.error).toMatch(/TIF DAY only/);
    expect(mockRadonFetch).not.toHaveBeenCalled();
  });

  it("does not auto-route a GTC stock limit overnight during the window", async () => {
    vi.setSystemTime(OVERNIGHT);
    const res = await place({ ...ORDER, tif: "GTC" });
    expect(res.status).toBe(200);
    expect(mockRadonFetch).toHaveBeenCalledWith(
      "/orders/place",
      expect.objectContaining({ method: "POST" }),
    );
    expect(forwarded().overnight).toBe(false);
    expect(forwarded().tif).toBe("GTC");
  });

  it("rejects overnight on a stop", async () => {
    vi.setSystemTime(OVERNIGHT);
    const res = await place({ ...ORDER, orderType: "STP", stopPrice: 19, overnight: true });
    expect(res.status).toBe(400);
    const body = await res.json();
    expect(body.error).toMatch(/limit \(LMT\) stock/i);
    expect(mockRadonFetch).not.toHaveBeenCalled();
  });

  it("rejects overnight on an option", async () => {
    vi.setSystemTime(RTH);
    const res = await place({
      type: "option",
      symbol: "SQQQ",
      action: "BUY",
      quantity: 1,
      limitPrice: 1.2,
      tif: "DAY",
      expiry: "20261218",
      strike: 20,
      right: "C",
      overnight: true,
    });
    expect(res.status).toBe(400);
    expect(mockRadonFetch).not.toHaveBeenCalled();
  });
});
