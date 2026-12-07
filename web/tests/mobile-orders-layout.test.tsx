/**
 * @vitest-environment jsdom
 *
 * Mobile /orders presentation: the filter and session counts stay inside the
 * viewport, sort is not another row of boxed chips, and the price does not
 * share a slot with status badges. Desktop markup is covered elsewhere.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import WorkspaceSections from "../components/WorkspaceSections";
import type { OrdersData, OpenOrder } from "../lib/types";

vi.mock("../components/TickerLink", () => ({
  default: (props: { ticker: string }) => React.createElement("span", null, props.ticker),
}));
vi.mock("../components/Modal", () => ({
  default: () => null,
}));
vi.mock("../components/ModifyOrderModal", () => ({ default: () => null }));
vi.mock("../components/PerformancePanel", () => ({ default: () => null }));
vi.mock("../components/RegimePanel", () => ({ default: () => null }));
vi.mock("../components/CtaPage", () => ({ default: () => null }));
vi.mock("../components/TickerWorkspace", () => ({ default: () => null }));
vi.mock("../components/CashFlowsSection", () => ({
  default: () => React.createElement("div", { id: "orders-cash", "data-testid": "cash-flows-section" }),
}));

vi.mock("@/lib/OrderActionsContext", () => ({
  useOrderActions: () => ({
    pendingCancels: new Map(),
    pendingModifies: new Map(),
    cancelledOrders: [],
    requestCancel: vi.fn(async () => undefined),
    requestModify: vi.fn(),
    clearCancelled: vi.fn(),
  }),
  OrderActionsProvider: ({ children }: { children: React.ReactNode }) => children,
}));

vi.mock("@/lib/useBlotter", () => ({
  useBlotter: () => ({ data: null, loading: false, error: null, syncing: false, syncNow: vi.fn() }),
}));

vi.mock("@/lib/useViewport", () => ({
  useViewport: () => ({ isMobile: true, hasMounted: true, width: 390 }), // pragma: allowlist secret
}));

vi.mock("@/lib/useRiskFreeRate", () => ({
  useRiskFreeRate: () => 0.04,
}));

const NOW = new Date("2026-07-09T15:00:00.000Z");

function makeOpenOrder(overrides: Partial<OpenOrder> = {}): OpenOrder {
  const totalQuantity = overrides.totalQuantity ?? 10;
  return {
    orderId: overrides.orderId ?? 1,
    permId: overrides.permId ?? 1001,
    symbol: overrides.symbol ?? "AAPL",
    contract: overrides.contract ?? {
      conId: 1,
      symbol: overrides.symbol ?? "AAPL",
      secType: "STK",
      strike: null,
      right: null,
      expiry: null,
    },
    action: overrides.action ?? "BUY",
    orderType: overrides.orderType ?? "LMT",
    totalQuantity,
    limitPrice: overrides.limitPrice ?? 1,
    auxPrice: overrides.auxPrice ?? null,
    status: overrides.status ?? "Submitted",
    filled: overrides.filled ?? 0,
    remaining: overrides.remaining ?? totalQuantity,
    avgFillPrice: overrides.avgFillPrice ?? null,
    tif: overrides.tif ?? "DAY",
    outsideRth: overrides.outsideRth,
    ...overrides,
  };
}

function book(partial: Partial<OrdersData> = {}): OrdersData {
  return {
    last_sync: new Date(NOW.getTime() - 9_000).toISOString(),
    open_count: 2,
    executed_count: 1,
    open_orders: [
      makeOpenOrder({
        orderId: 1,
        permId: 1001,
        symbol: "XLP",
        action: "BUY",
        totalQuantity: 125,
        filled: 0,
        remaining: 125,
        limitPrice: 1,
        tif: "DAY",
        contract: { conId: 11, symbol: "XLP", secType: "STK", strike: null, right: null, expiry: null },
      }),
      makeOpenOrder({
        orderId: 2,
        permId: 1002,
        symbol: "CBRS",
        action: "SELL",
        totalQuantity: 50,
        filled: 4,
        remaining: 46,
        limitPrice: 7.65,
        tif: "GTC",
        contract: { conId: 12, symbol: "CBRS", secType: "STK", strike: null, right: null, expiry: null },
      }),
      makeOpenOrder({
        orderId: 3,
        permId: 1003,
        symbol: "TQQQ",
        action: "BUY",
        totalQuantity: 10,
        filled: 0,
        remaining: 10,
        limitPrice: 40,
        tif: "GTC",
        outsideRth: true, // pragma: allowlist secret
        contract: { conId: 13, symbol: "TQQQ", secType: "STK", strike: null, right: null, expiry: null },
      }),
    ],
    executed_orders: [
      {
        execId: "e1",
        symbol: "CBRS",
        contract: { conId: 12, symbol: "CBRS", secType: "STK", strike: null, right: null, expiry: null },
        side: "SLD",
        quantity: 3,
        avgPrice: 8,
        commission: 1,
        realizedPNL: 2033.94,
        time: NOW.toISOString(),
        exchange: "NYSE",
      },
    ],
    ...partial,
  };
}

function renderOrders(orders: OrdersData | null, ordersError: string | null = null) {
  return render(
    React.createElement(WorkspaceSections, {
      section: "orders",
      orders,
      ordersError,
      prices: {},
      portfolio: null,
    }),
  );
}

beforeEach(() => {
  window.localStorage.clear(); // pragma: allowlist secret
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("mobile orders layout", () => {
  it("keeps the filter and session counts in a wrapping tools row, not pills", () => {
    renderOrders(book());

    const tools = screen.getByTestId("open-orders-tools");
    expect(tools.querySelector(".table-search")).toBeTruthy();
    expect(tools.querySelector(".pill")).toBeNull();
    expect(screen.getByTestId("open-orders-rth-count").textContent).toMatch(/2 RTH/);
    expect(screen.getByTestId("open-orders-ext-count").textContent).toMatch(/1 EXT/);
    expect(screen.getByTestId("open-orders-ovn-count").textContent).toMatch(/0 OVN/);
    expect(tools.textContent).toMatch(/3 orders/);

    const executed = document.getElementById("orders-executed")!;
    expect(executed.querySelector(".pill")).toBeNull();
    expect(screen.getByTestId("executed-position-count").textContent).toMatch(/1 position/);
  });

  it("renders sort as a pressed text control, not boxed chips", () => {
    renderOrders(book());
    const sort = screen.getByRole("toolbar", { name: "Sort orders" });
    expect(sort.className).toContain("m-order-sort");
    expect(sort.querySelector(".m-chip")).toBeNull();
    const limit = screen.getByRole("button", { name: "Limit" });
    expect(limit.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(limit);
    expect(limit.getAttribute("aria-pressed")).toBe("true"); // pragma: allowlist secret
    const list = screen.getByTestId("mobile-order-list");
    expect(list.textContent!.indexOf("TQQQ")).toBeLessThan(list.textContent!.indexOf("XLP"));
  });

  it("puts fill progress and session beside the order, and the price in its own slot", () => {
    renderOrders(book());
    const card = screen.getByTestId("mobile-order-single-1002");
    const price = card.querySelector(".m-order-price");
    const status = card.querySelector('[data-testid="mobile-order-status"]');
    expect(price?.textContent).toMatch(/7\.65/);
    expect(price?.textContent).not.toMatch(/Partial|RTH/);
    expect(status?.textContent).toBe("Partial");
    expect(status?.closest(".m-order-meta")).toBeTruthy();
    expect(card.textContent).toContain("4/50");
    expect(card.querySelector('[data-testid="mobile-order-session"]')?.textContent).toBe("RTH");
    expect(screen.getByTestId("mobile-order-single-1003").querySelector('[data-testid="mobile-order-session"]')?.textContent).toBe("EXT");
    expect(card.querySelector(".m-order-symbol")?.textContent).toBe("CBRS");
  });

  it("marks a stale sync and an unavailable sync without hiding the line", () => {
    renderOrders(book({ last_sync: new Date(NOW.getTime() - 20 * 60_000).toISOString() }));
    const stale = screen.getByTestId("orders-command-strip").querySelector('[data-sync="stale"]');
    expect(stale?.textContent).toMatch(/20m ago/);

    cleanup();
    renderOrders(book({ last_sync: null }));
    expect(screen.getByTestId("orders-command-strip").querySelector('[data-sync="stale"]')?.textContent).toMatch(/unavailable/i);
  });

  it("uses a phone command strip whose section jumps are links, not a second chip row", () => {
    renderOrders(book());
    const strip = screen.getByTestId("orders-command-strip");
    expect(strip.className).toContain("orders-command-strip--phone");
    expect(strip.querySelector('a[href="#orders-open"]')?.textContent).toMatch(/Open/);
    expect(strip.querySelector('a[href="#orders-executed"]')).toBeTruthy();
    expect(strip.querySelector('a[href="#orders-historical"]')).toBeTruthy();
    expect(strip.querySelector('a[href="#orders-cash"]')).toBeTruthy();
    expect(strip.querySelector(".orders-command-strip__jump.m-chip")).toBeNull();
    expect(strip.textContent).toMatch(/Working\s*2/);
    expect(strip.textContent).toMatch(/Partial\s*1/);
    expect(strip.textContent).toMatch(/Fills today\s*1/);
  });

  it("shows an empty book without count pills, and an error is not a loading pill", () => {
    renderOrders(book({
      open_count: 0,
      executed_count: 0,
      open_orders: [],
      executed_orders: [],
    }));
    expect(screen.getByTestId("open-orders-empty")).toBeTruthy();
    expect(screen.getByTestId("open-orders-tools").querySelector(".pill")).toBeNull();
    expect(screen.getByTestId("today-executed-empty")).toBeTruthy();

    cleanup();
    renderOrders(null);
    const loading = screen.getByTestId("orders-loading");
    expect(loading.getAttribute("data-state")).toBe("loading");
    expect(loading.querySelector(".pill")).toBeNull();

    cleanup();
    renderOrders(null, "Failed to fetch orders (503)");
    const failed = screen.getByTestId("orders-loading");
    expect(failed.getAttribute("data-state")).toBe("error");
    expect(failed.textContent).toMatch(/Unavailable/);
    expect(failed.querySelector(".pill")).toBeNull();
  });
});
