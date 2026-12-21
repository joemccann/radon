/** @vitest-environment jsdom */
/**
 * PERF-097: WorkspaceShell polls GET /api/orders every 2s while the equity
 * session is open. The producer publishes the Turso snapshot every 5 minutes
 * (ORDERS_SYNC_INTERVAL_SECS), so most polls are the same JSON. useOrders
 * always parsed that body and replaced state, which rebuilds the blotter
 * (WorkspaceSections openOrderRows depends on the orders reference). An
 * unchanged poll must not replace the book. A changed body, a new warning,
 * and updateData still apply.
 */
import { createElement, useRef, type ReactNode } from "react";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useOrders } from "../lib/useOrders";
import type { OpenOrder, OrdersData } from "../lib/types";

const OPEN_ORDERS = 8;
const POLL_MS = 2_000;

function book(openCount = OPEN_ORDERS): OrdersData {
  return {
    last_sync: "2026-12-20T15:00:00Z",
    open_orders: Array.from({ length: openCount }, (_, index) => ({
      orderId: index + 1,
      permId: 1000 + index,
      symbol: `T${index}`,
      action: "BUY",
      orderType: "LMT",
      totalQuantity: 1,
      status: "Submitted",
    })) as OpenOrder[],
    executed_orders: [],
    open_count: openCount,
    executed_count: 0,
  };
}

function response(body: OrdersData, warning?: string): Response {
  const headers = new Headers({ "Content-Type": "application/json" });
  if (warning) headers.set("X-Sync-Warning", warning);
  return new Response(JSON.stringify(body), { status: 200, headers });
}

async function advance(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function Book({ onRender }: { onRender: () => void }) {
  const { data, error, updateData } = useOrders(true, POLL_MS);
  const seen = useRef<OrdersData | null>(null);
  if (data && data !== seen.current) {
    seen.current = data;
    onRender();
  }
  return createElement(
    "span",
    {
      "data-testid": "book",
      "data-error": error ?? "",
      "data-count": String(data?.open_count ?? 0),
    },
    data?.open_orders.length ?? 0,
    createElement("button", {
      type: "button",
      "data-testid": "push",
      onClick: () => updateData(book(OPEN_ORDERS + 1)),
    }),
  );
}

describe("orders poll identity budget", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-20T15:00:00Z"));
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });
    fetchMock = vi.fn(async () => response(book()));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("does not replace an 8-order book when the next poll body is unchanged", async () => {
    let renders = 0;
    render(createElement(Book, { onRender: () => { renders += 1; } }));
    await advance(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(renders).toBe(1);

    await advance(POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(renders).toBe(1);
  });

  it("replaces the book when the poll body changes", async () => {
    let renders = 0;
    const { getByTestId } = render(createElement(Book, { onRender: () => { renders += 1; } }));
    await advance(0);
    expect(renders).toBe(1);

    fetchMock.mockImplementation(async () => response(book(3)));
    await advance(POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(renders).toBe(2);
    expect(getByTestId("book").getAttribute("data-count")).toBe("3");
  });

  it("applies a new warning without replacing the book", async () => {
    let renders = 0;
    const { getByTestId } = render(createElement(Book, { onRender: () => { renders += 1; } }));
    await advance(0);
    expect(renders).toBe(1);
    expect(getByTestId("book").getAttribute("data-error")).toBe("");

    fetchMock.mockImplementation(async () => response(book(), "snapshot is stale"));
    await advance(POLL_MS);
    expect(renders).toBe(1);
    expect(getByTestId("book").getAttribute("data-error")).toBe("snapshot is stale");
  });

  it("still replaces the book when updateData pushes a new snapshot", async () => {
    let renders = 0;
    const { getByTestId } = render(createElement(Book, { onRender: () => { renders += 1; } }));
    await advance(0);
    expect(renders).toBe(1);

    await act(async () => {
      getByTestId("push").click();
    });
    expect(renders).toBe(2);
    expect(getByTestId("book").getAttribute("data-count")).toBe(String(OPEN_ORDERS + 1));
  });
});
