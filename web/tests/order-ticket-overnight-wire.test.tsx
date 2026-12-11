/**
 * @vitest-environment jsdom
 *
 * T-618: the overnight checkbox is frozen at mount, and the place body omits
 * the flag when that frozen value still matches. After 20:00 or 03:50 the
 * place route applies the live session to an omitted flag, so an unchecked
 * box becomes an overnight order (and a checked box becomes a day order).
 * These tests render the components that own POST /api/orders/place and
 * assert the body.
 */
import React, { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";

import SingleLegOrderTicket from "../components/SingleLegOrderTicket";
import OrderTab from "@/components/ticker-detail/OrderTab";
import { OrderActionsProvider } from "@/lib/OrderActionsContext";
import type { LinearOrderRiskInput } from "@/lib/order";
import type { PortfolioData } from "@/lib/types";
import type { PriceData } from "@/lib/pricesProtocol";

vi.mock("@/lib/RealtimePricesContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/RealtimePricesContext")>();
  return {
    ...actual,
    useRealtimePrices: () => ({
      ...actual.useRealtimePrices(),
      connected: true,
      ibConnected: true,
      marketDataDegraded: false,
    }),
  };
});

vi.mock("@/lib/useRiskFreeRate", () => ({ useRiskFreeRate: () => 0 }));
vi.mock("@/components/research/ResearchTicketContext", () => ({ default: () => null }));
vi.mock("../components/Modal", () => ({
  default: ({ open, title, children }: { open?: boolean; title?: string; children: React.ReactNode }) =>
    open === false ? null : <div role="dialog" aria-label={title}>{children}</div>,
}));

const BEFORE_OPEN = new Date("2026-06-18T23:59:00.000Z"); // Thu 19:59 ET
const AFTER_OPEN = new Date("2026-06-19T00:01:00.000Z"); // Thu 20:01 ET
const BEFORE_CLOSE = new Date("2026-06-18T07:48:00.000Z"); // Thu 03:48 ET
const AFTER_CLOSE = new Date("2026-06-18T07:51:00.000Z"); // Thu 03:51 ET
const RTH = new Date("2026-06-18T15:00:00.000Z"); // Thu 11:00 ET

type Sent = { url: string; method: string; body: Record<string, unknown> };
const sent: Sent[] = [];

function price(at: Date): PriceData {
  return {
    symbol: "AAPL", last: 100, lastIsCalculated: false, bid: 99, ask: 101,
    bidSize: 1, askSize: 1, volume: 1, high: null, low: null, open: null, close: null,
    week52High: null, week52Low: null, avgVolume: null, delta: null, gamma: null,
    theta: null, vega: null, impliedVol: null, undPrice: null,
    timestamp: at.toISOString(),
  };
}

beforeEach(() => {
  sent.length = 0;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (method !== "GET") {
        sent.push({
          url: String(input),
          method,
          body: JSON.parse(String(init?.body)) as Record<string, unknown>,
        });
      }
      return new Response(JSON.stringify({ status: "Submitted" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const EMPTY_PORTFOLIO = { positions: [], bankroll: 1_000_000 } as unknown as PortfolioData;

function StockTicket({ defaultTif = "DAY" }: { defaultTif?: "DAY" | "GTC" } = {}) {
  const [quantity, setQuantity] = useState("10");
  const [limitPrice, setLimitPrice] = useState("100");
  const qty = parseInt(quantity, 10);
  const px = parseFloat(limitPrice);
  const riskInput: LinearOrderRiskInput | null =
    qty > 0 && px > 0
      ? {
          type: "linear",
          ticker: "AAPL",
          instrument: "stock",
          action: "BUY",
          quantity: qty,
          limitPrice: px,
          multiplier: 1,
          heldQuantity: 0,
          heldShortQuantity: 0,
          description: `BUY ${qty} AAPL`,
        }
      : null;
  return (
    <SingleLegOrderTicket
      defaultAction="BUY"
      defaultTif={defaultTif}
      quantity={quantity}
      onQuantityChange={setQuantity}
      quantityPlaceholder="Shares"
      bid={99}
      mid={100}
      ask={101}
      priceData={price(new Date())}
      feedConnected
      showOvernight
      isValid={qty > 0 && px > 0}
      limitPrice={limitPrice}
      onLimitPriceChange={setLimitPrice}
      riskInput={riskInput}
      portfolio={EMPTY_PORTFOLIO}
      riskSurface="t618-ticket"
      buildPayload={({ action, quantity: q, limitPrice: px, tif, overnight }) => ({
        type: "stock",
        symbol: "AAPL",
        action,
        quantity: q,
        limitPrice: px,
        tif,
        ...(typeof overnight === "boolean" ? { overnight } : {}),
      })}
      buildSuccessMessage={() => "placed"}
    />
  );
}

async function confirmPlace(buttonName: RegExp | string = /place order/i) {
  fireEvent.click(screen.getByRole("button", { name: buttonName }));
  const confirm = screen.getByRole("button", { name: /confirm order/i });
  await act(async () => {
    fireEvent.click(confirm);
  });
}

function placeBodies() {
  return sent.filter((call) => call.url === "/api/orders/place");
}

describe("SingleLegOrderTicket overnight flag matches the checkbox at send time", () => {
  it("sends overnight false when the box was left unchecked and the session then opens", async () => {
    vi.setSystemTime(BEFORE_OPEN);
    render(<StockTicket />);
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);
    vi.setSystemTime(AFTER_OPEN);

    await confirmPlace();

    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body.overnight).toBe(false);
  });

  it("sends overnight true when the box was left checked and the session then closes", async () => {
    vi.setSystemTime(BEFORE_CLOSE);
    render(<StockTicket />);
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", true);
    vi.setSystemTime(AFTER_CLOSE);

    await confirmPlace();

    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body.overnight).toBe(true);
  });

  it("omits the flag when the untouched box still matches the live session", async () => {
    vi.setSystemTime(RTH);
    render(<StockTicket />);
    await confirmPlace();
    expect(placeBodies()).toHaveLength(1);
    expect("overnight" in placeBodies()[0].body).toBe(false);
  });

  it("sends overnight false when the operator unchecks the box during the session", async () => {
    vi.setSystemTime(AFTER_OPEN);
    render(<StockTicket />);
    fireEvent.click(screen.getByTestId("overnight-toggle"));
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);

    await confirmPlace();

    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body.overnight).toBe(false);
  });
});

describe("SingleLegOrderTicket overnight is DAY only (IBEOS refuses GTC)", () => {
  it("starts unchecked in the session when the ticket defaults to GTC", async () => {
    vi.setSystemTime(AFTER_OPEN);
    render(<StockTicket defaultTif="GTC" />);
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);

    await confirmPlace();

    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body).toMatchObject({ tif: "GTC", overnight: false });
  });

  it("checking overnight on a GTC ticket switches TIF to DAY on the wire", async () => {
    vi.setSystemTime(RTH);
    render(<StockTicket defaultTif="GTC" />);
    fireEvent.click(screen.getByTestId("overnight-toggle"));

    await confirmPlace();

    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].url).toBe("/api/orders/place");
    expect(placeBodies()[0].method).toBe("POST");
    expect(placeBodies()[0].body).toMatchObject({ tif: "DAY", overnight: true });
  });

  it("choosing GTC clears the overnight box", async () => {
    vi.setSystemTime(AFTER_OPEN);
    render(<StockTicket />);
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", true);
    fireEvent.click(screen.getByRole("button", { name: "GTC" }));
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);

    await confirmPlace();

    expect(placeBodies()[0].body).toMatchObject({ tif: "GTC", overnight: false });
  });
});

describe("OrderTab overnight flag matches the checkbox at send time", () => {
  function renderTab() {
    render(
      <OrderActionsProvider>
        <OrderTab ticker="AAPL" position={null} portfolio={EMPTY_PORTFOLIO} prices={{}} openOrders={[]} />
      </OrderActionsProvider>,
    );
  }

  function arm() {
    fireEvent.change(screen.getByPlaceholderText("Shares"), { target: { value: "10" } });
    const limit = document.querySelectorAll<HTMLInputElement>("input.modify-price-input");
    fireEvent.change(limit[limit.length - 1], { target: { value: "170.00" } });
    fireEvent.click(screen.getByRole("button", { name: "Place Order" }));
    return screen.getByRole("button", { name: "Confirm Order" });
  }

  it("sends overnight false when the box was left unchecked and the session then opens", async () => {
    vi.setSystemTime(BEFORE_OPEN);
    renderTab();
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);
    vi.setSystemTime(AFTER_OPEN);
    const confirm = arm();
    await act(async () => {
      fireEvent.click(confirm);
    });
    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body.overnight).toBe(false);
  });

  it("sends overnight true when the box was left checked and the session then closes", async () => {
    vi.setSystemTime(BEFORE_CLOSE);
    renderTab();
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", true);
    vi.setSystemTime(AFTER_CLOSE);
    const confirm = arm();
    await act(async () => {
      fireEvent.click(confirm);
    });
    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body.overnight).toBe(true);
  });

  it("checking overnight after choosing GTC sends TIF DAY", async () => {
    vi.setSystemTime(RTH);
    renderTab();
    fireEvent.click(screen.getByRole("button", { name: "GTC" }));
    fireEvent.click(screen.getByTestId("overnight-toggle"));
    const confirm = arm();
    await act(async () => {
      fireEvent.click(confirm);
    });
    expect(placeBodies()).toHaveLength(1);
    expect(placeBodies()[0].body).toMatchObject({ tif: "DAY", overnight: true });
  });

  it("choosing GTC clears a checked overnight box", async () => {
    vi.setSystemTime(AFTER_OPEN);
    renderTab();
    fireEvent.click(screen.getByRole("button", { name: "GTC" }));
    expect(screen.getByTestId("overnight-toggle")).toHaveProperty("checked", false);
    const confirm = arm();
    await act(async () => {
      fireEvent.click(confirm);
    });
    expect(placeBodies()[0].body).toMatchObject({ tif: "GTC", overnight: false });
  });
});
