/** @vitest-environment jsdom */
/**
 * PERF-096: WorkspaceShell polls GET /api/portfolio every 2s while the equity
 * session is open. The stored snapshot is published once a minute, so most
 * polls are the same JSON. usePortfolio always parsed that body and replaced
 * state, and PositionRow bails out only when `pos` keeps its reference
 * (PositionTable positionRowPropsEqual). An unchanged poll must not render
 * the book again. A changed body still replaces it.
 */
import { createElement, useRef, type ReactNode } from "react";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { usePortfolio } from "../lib/usePortfolio";
import { RouteRefreshContext } from "../lib/RouteRefreshContext";
import type { PortfolioData, PortfolioPosition } from "../lib/types";

const POSITIONS = 8;
const POLL_MS = 2_000;

function book(bankroll = 100_000): PortfolioData {
  return {
    bankroll,
    peak_value: bankroll,
    last_sync: "2026-12-20T15:00:00Z",
    positions: Array.from({ length: POSITIONS }, (_, index) => ({
      id: index + 1,
      ticker: `T${index}`,
    })) as PortfolioPosition[],
    total_deployed_pct: 0,
    total_deployed_dollars: 0,
    remaining_capacity_pct: 100,
    position_count: POSITIONS,
    defined_risk_count: 0,
    undefined_risk_count: 0,
    avg_kelly_optimal: null,
  };
}

function response(body: PortfolioData, warning?: string): Response {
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
  const { data, error } = usePortfolio(true, { pollIntervalMs: POLL_MS });
  const seen = useRef<PortfolioData | null>(null);
  if (data && data !== seen.current) {
    seen.current = data;
    onRender();
  }
  return createElement(
    "span",
    { "data-testid": "book", "data-error": error ?? "" },
    data?.positions.length ?? 0,
  );
}

function wrapper({ children }: { children: ReactNode }) {
  return createElement(RouteRefreshContext.Provider, { value: "budget" }, children);
}

describe("portfolio poll identity budget", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-20T15:00:00Z"));
    fetchMock = vi.fn(async () => response(book()));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("does not render an 8-position book again when the next poll body is unchanged", async () => {
    let renders = 0;
    render(createElement(Book, { onRender: () => { renders += 1; } }), { wrapper });
    await advance(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(renders).toBe(1);

    await advance(POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(renders).toBe(1);
  });

  it("renders again when the poll body changes", async () => {
    let renders = 0;
    const { getByTestId } = render(
      createElement(Book, { onRender: () => { renders += 1; } }),
      { wrapper },
    );
    await advance(0);
    expect(renders).toBe(1);

    fetchMock.mockImplementation(async () => response(book(101_000)));
    await advance(POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(renders).toBe(2);
    expect(getByTestId("book").textContent).toBe(String(POSITIONS));
  });

  it("applies a new warning without replacing the book", async () => {
    let renders = 0;
    const { getByTestId } = render(
      createElement(Book, { onRender: () => { renders += 1; } }),
      { wrapper },
    );
    await advance(0);
    expect(renders).toBe(1);
    expect(getByTestId("book").getAttribute("data-error")).toBe("");

    fetchMock.mockImplementation(async () => response(book(), "snapshot is stale"));
    await advance(POLL_MS);
    expect(renders).toBe(1);
    expect(getByTestId("book").getAttribute("data-error")).toBe("snapshot is stale");
  });
});
