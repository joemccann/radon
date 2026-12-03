/**
 * T-619: POST /api/orders/modify owns the FastAPI call. Dropping `overnight`
 * from that body, or treating a cancel-and-replace as an unconfirmed price
 * modify, left the related route tests green.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockRadonFetch = vi.fn();
const mockReadOrders = vi.fn();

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

vi.mock("@clerk/nextjs/server", () => ({
  auth: vi.fn().mockResolvedValue({
    userId: "user_test",
    getToken: vi.fn().mockResolvedValue(null),
  }),
}));

vi.mock("@/lib/orders/readOrdersFromDb", () => ({
  EMPTY_ORDERS: {
    last_sync: "",
    open_orders: [],
    executed_orders: [],
    open_count: 0,
    executed_count: 0,
  },
  readOrdersSnapshotFromDb: mockReadOrders,
}));

process.env.ALLOWED_USER_IDS = "user_test";

const GONE = {
  last_sync: "2026-12-02T01:00:00Z",
  open_orders: [],
  executed_orders: [],
  open_count: 0,
  executed_count: 0,
};

function post(body: Record<string, unknown>) {
  return new Request("http://localhost/api/orders/modify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function modifyCall() {
  const call = mockRadonFetch.mock.calls.find((c) => c[0] === "/orders/modify");
  expect(call, "expected POST /orders/modify").toBeTruthy();
  return JSON.parse(String(call![1].body)) as Record<string, unknown>;
}

beforeEach(() => {
  vi.resetModules();
  mockRadonFetch.mockReset();
  mockReadOrders.mockReset().mockResolvedValue(GONE);
  mockRadonFetch.mockImplementation(async (url: string) => {
    if (url === "/orders/modify") {
      return {
        status: "ok",
        replaced: true,
        replacement: "cancel-and-replace",
        message: "Cancelled and replaced. Quantity, limit, and TIF kept.",
        orderId: 77,
        permId: 7700,
        priorOrderId: 9,
        priorPermId: 9009,
      };
    }
    return {};
  });
});

describe("POST /api/orders/modify overnight wire", () => {
  it("forwards overnight true and returns the replacement instead of a 502", async () => {
    const { POST } = await import("../app/api/orders/modify/route");
    const res = await POST(post({ orderId: 9, permId: 9009, overnight: true }));
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.replaced).toBe(true);
    expect(body.orderId).toBe(77);
    expect(body.permId).toBe(7700);
    expect(body.priorOrderId).toBe(9);
    expect(modifyCall()).toEqual({
      orderId: 9,
      permId: 9009,
      overnight: true,
    });
  });

  it("forwards an explicit overnight false", async () => {
    const { POST } = await import("../app/api/orders/modify/route");
    const res = await POST(post({ orderId: 9, permId: 9009, overnight: false }));
    expect(res.status).toBe(200);
    expect(modifyCall().overnight).toBe(false);
  });

  it("treats includeOvernight as the same flag", async () => {
    const { POST } = await import("../app/api/orders/modify/route");
    const res = await POST(post({ orderId: 9, permId: 9009, includeOvernight: true }));
    expect(res.status).toBe(200);
    expect(modifyCall().overnight).toBe(true);
  });
});
