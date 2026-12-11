/**
 * @vitest-environment jsdom
 *
 * OVERNIGHT on a stock limit modify. Ticking it is a real field on the
 * confirm payload. The provider puts that field on POST /api/orders/modify
 * and surfaces a cancel-and-replace response.
 */
import React from "react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import type { OpenOrder, PortfolioData } from "@/lib/types";
import ModifyOrderModal from "@/components/ModifyOrderModal";
import { OrderActionsProvider, useOrderActions } from "@/lib/OrderActionsContext";

vi.mock("@/lib/useRiskFreeRate", () => ({
  useRiskFreeRate: () => 0,
}));

vi.mock("@/components/Modal", () => ({
  default: ({ open, children }: { open: boolean; children: React.ReactNode }) =>
    open ? React.createElement("div", { className: "mock-modal" }, children) : null,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

function stockOrder(overrides: Partial<OpenOrder> = {}): OpenOrder {
  return {
    orderId: 9,
    permId: 9009,
    symbol: "SQQQ",
    contract: {
      conId: 20,
      symbol: "SQQQ",
      secType: "STK",
      strike: null,
      right: null,
      expiry: null,
      exchange: "SMART",
    },
    action: "SELL",
    orderType: "LMT",
    totalQuantity: 100,
    limitPrice: 18.5,
    auxPrice: null,
    status: "Submitted",
    filled: 0,
    remaining: 100,
    avgFillPrice: null,
    tif: "DAY",
    outsideRth: true,
    ...overrides,
  };
}

const PORTFOLIO = { positions: [], bankroll: 100_000 } as unknown as PortfolioData;

function renderModal(order: OpenOrder, onConfirm = vi.fn()) {
  render(
    <ModifyOrderModal
      order={order}
      loading={false}
      portfolio={PORTFOLIO}
      onConfirm={onConfirm}
      onClose={() => {}}
    />,
  );
  return onConfirm;
}

const overnightBox = () =>
  screen.getByRole("checkbox", { name: /OVERNIGHT/i }) as HTMLInputElement;

describe("ModifyOrderModal overnight", () => {
  it("starts unchecked on a SMART stock and sends overnight true", () => {
    const onConfirm = renderModal(stockOrder());
    const box = overnightBox();
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: /Modify Order/i }));
    expect(onConfirm).toHaveBeenCalledWith({ overnight: true });
  });

  it("starts checked when the contract exchange is OVERNIGHT", () => {
    renderModal(stockOrder({
      contract: {
        conId: 20, symbol: "SQQQ", secType: "STK", strike: null, right: null, expiry: null,
        exchange: "OVERNIGHT",
      },
    }));
    expect(overnightBox().checked).toBe(true);
  });

  it("starts checked when the contract exchange is IBEOS", () => {
    renderModal(stockOrder({
      contract: {
        conId: 20, symbol: "ANTQ", secType: "STK", strike: null, right: null, expiry: null,
        exchange: "IBEOS",
      },
    }));
    expect(overnightBox().checked).toBe(true);
  });

  it("disables adding overnight to a GTC order (IBEOS is DAY only)", () => {
    renderModal(stockOrder({ tif: "GTC" }));
    const box = overnightBox();
    expect(box.checked).toBe(false);
    expect(box.disabled).toBe(true);
    expect(screen.getByText(/Not available for a GTC order/)).toBeTruthy();
  });

  it("hides the toggle on an option", () => {
    renderModal(stockOrder({
      contract: {
        conId: 21, symbol: "SQQQ", secType: "OPT", strike: 20, right: "P", expiry: "2026-12-18",
      },
    }));
    expect(screen.queryByRole("checkbox", { name: /OVERNIGHT/i })).toBeNull();
  });
});

describe("requestModify overnight wire", () => {
  function wrapper({ children }: { children: ReactNode }) {
    return <OrderActionsProvider>{children}</OrderActionsProvider>;
  }

  it("POSTs overnight true and shows the cancel-and-replace message", async () => {
    const notes: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        return new Response(JSON.stringify({
          status: "ok",
          replaced: true,
          message: "Cancelled and replaced. IB cannot change routing on a live order. Quantity, limit, and TIF kept.",
        }), { status: 200, headers: { "Content-Type": "application/json" } });
      }),
    );
    const { result } = renderHook(() => useOrderActions(), { wrapper });
    const stop = result.current.subscribeNotifications((n) => notes.push(n.message));
    await act(async () => {
      await result.current.requestModify(stockOrder(), { overnight: true });
    });
    stop();
    const fetchMock = vi.mocked(fetch);
    const init = fetchMock.mock.calls[0][1];
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/orders/modify");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({
      orderId: 9,
      permId: 9009,
      overnight: true,
    });
    expect(notes[0]).toMatch(/Cancelled and replaced/);
    expect(notes[0]).toMatch(/Quantity, limit, and TIF kept/);
    expect(result.current.pendingModifies.size).toBe(0);
  });
});
