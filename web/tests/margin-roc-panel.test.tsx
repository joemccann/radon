/**
 * @vitest-environment jsdom
 */
import React from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import {
  buildMarginRocPayload,
  cmpRoc,
  computePoints,
  detectCrossings,
  formatRoc,
  type MarginRocData,
} from "@/lib/marginRoc";

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === "undefined") {
    class StubResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    (globalThis as unknown as { ResizeObserver: typeof StubResizeObserver }).ResizeObserver = StubResizeObserver;
  }
});

const mockUseMarginRoc = vi.fn();
vi.mock("@/lib/useMarginRoc", () => ({
  useMarginRoc: () => mockUseMarginRoc(),
}));

import MarginRocPanel from "../components/MarginRocPanel";

afterEach(() => {
  cleanup();
  mockUseMarginRoc.mockReset();
  vi.useRealTimers();
});

function row(date: string, level: number, source = "finra", spx: number | null = null) {
  return { date, level, source, spx_close: spx };
}

function handRows() {
  const rows = [];
  for (let month = 1; month <= 12; month++) {
    rows.push(row(`2020-${String(month).padStart(2, "0")}`, month === 4 ? 200 : 100));
  }
  for (let month = 1; month <= 3; month++) rows.push(row(`2021-${String(month).padStart(2, "0")}`, 100));
  const specials: Record<string, number> = {
    "2021-04": 148,
    "2021-05": 148,
    "2021-06": 145,
    "2021-07": 300,
    "2021-08": 140,
    "2021-09": 79,
    "2021-10": 75,
    "2021-11": 85,
    "2021-12": 75,
    "2022-01": 90,
  };
  for (const [date, level] of Object.entries(specials)) rows.push(row(date, level, "finra", 4000));
  return rows;
}

describe("margin ROC math", () => {
  it("keeps an exact 48 and an exact -21 on the boundary", () => {
    expect(cmpRoc(148, 100, 48)).toBe(0);
    expect(cmpRoc(79, 100, -21)).toBe(0);
    const points = computePoints(handRows());
    expect(points.find((point) => point.date === "2021-03")?.roc15_pct).toBeNull();
    expect(points.find((point) => point.date === "2021-04")?.zone).toBe("excessive_speculation");
    expect(points.find((point) => point.date === "2021-09")?.zone).toBe("oversold");
    expect(detectCrossings(points).map((item) => [item.date, item.kind])).toEqual([
      ["2021-06", "below_48"],
      ["2021-08", "below_48"],
      ["2021-11", "above_neg21"],
      ["2022-01", "above_neg21"],
    ]);
  });

  it("does not cross on a touch, a gap, or a revised print that returns to 48", () => {
    const dropped = handRows().filter((item) => item.date !== "2021-10");
    const dates = detectCrossings(computePoints(dropped)).map((item) => item.date);
    expect(dates).not.toContain("2021-11");
    const revised = handRows().map((item) => item.date === "2021-06" ? { ...item, level: 148 } : item);
    expect(detectCrossings(computePoints(revised)).some((item) => item.date === "2021-06")).toBe(false);
  });

  it("blanks a window that crosses the 1997 source seam", () => {
    const points = computePoints([
      row("1995-10", 100, "nyse_legacy"),
      row("1997-01", 148, "finra"),
    ]);
    expect(points.find((point) => point.date === "1997-01")?.roc15_pct).toBeNull();
  });

  it("formats without a buy or sell word", () => {
    expect(formatRoc(46.83643513985165)).toBe("+46.8%");
    expect(formatRoc(-21)).toBe("-21.0%");
    expect(formatRoc(null)).toBe("---");
  });
});

function renderPanel(data: MarginRocData | null, extra: { loading?: boolean; syncing?: boolean } = {}) {
  mockUseMarginRoc.mockReturnValue({
    data,
    loading: extra.loading ?? false,
    syncing: extra.syncing ?? false,
    error: null,
    lastSync: null,
    syncNow: vi.fn(),
  });
  return render(<MarginRocPanel />);
}

describe("MarginRocPanel", () => {
  it("shows the loader, then the empty state", () => {
    renderPanel(null, { loading: true });
    expect(screen.getByText("Loading margin debt 15-month rate of change")).toBeTruthy();
    cleanup();
    renderPanel(buildMarginRocPayload({ series: [] }, new Date("2026-12-01T15:00:00Z")));
    expect(screen.getByText("No margin debt series yet")).toBeTruthy();
  });

  it("renders the rate, zone names, crossing labels, and no trade instruction", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-08-26T10:00:00Z"));
    const data = buildMarginRocPayload(
      {
        scan_time: "2026-08-26T09:00:00Z",
        source_last_modified: "Tue, 16 Jun 2026 14:52:10 GMT",
        series: handRows(),
      },
      new Date("2026-08-26T10:00:00Z"),
    );
    renderPanel(data);
    act(() => {
      vi.advanceTimersByTime(0);
    });
    expect(screen.getByTestId("margin-roc-value").textContent).toBe("-10.0%");
    expect(screen.getByTestId("margin-roc-strip-zone").textContent).toContain("Between the lines");
    expect(screen.getByText("MARGIN DEBT 15-MONTH RATE OF CHANGE")).toBeTruthy();
    expect(screen.getByText("Excessive speculation")).toBeTruthy();
    expect(screen.getByText("Oversold")).toBeTruthy();
    expect(screen.getByTestId("margin-roc-crossing-list").textContent).toContain("Crossed below 48%");
    expect(screen.getByTestId("margin-roc-crossing-list").textContent).toContain("Crossed above -21%");
    expect(screen.getByTestId("margin-roc-forward")).toBeTruthy();
    const rail = screen.getByTestId("margin-roc-freshness-rail");
    expect(rail.textContent).toContain("As of");
    expect(rail.textContent).toContain("2022-01-31");
    expect(screen.getByTestId("margin-roc-freshness-rail-countdown").textContent).toBe("3h 10m");
    expect(rail.textContent).toContain("Next check");
    const copy = document.body.textContent ?? "";
    expect(copy).not.toMatch(/\b(buy|sell)\b/i);
    expect(copy.toLowerCase()).not.toContain("not investment advice");
    expect(copy).not.toContain("\u2014");
    const paths = document.querySelectorAll("path");
    for (const path of Array.from(paths)) {
      expect(path.getAttribute("d") ?? "").not.toContain("NaN");
    }
  });

  it("says when the S&P closes are absent", () => {
    const data = buildMarginRocPayload({
      series: [row("2020-01", 100), row("2021-04", 148)],
    }, new Date("2026-12-01T15:00:00Z"));
    renderPanel(data);
    expect(screen.getByTestId("margin-roc-forward-missing")).toBeTruthy();
    expect(screen.getByTestId("margin-roc-strip-zone").textContent).toContain("Excessive speculation");
  });
});
