/** @vitest-environment jsdom */
/**
 * PERF-091: a regime price tick re-renders the mounted history panel with a
 * new `series` array, a new `referenceLevels` array, and a new tick formatter.
 * CriHistoryChart's d3 effect treated those identities as a data change and
 * wiped the SVG. A year of sessions must not append nodes on that tick.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";
import CriHistoryChart, { type ChartSeries } from "../components/CriHistoryChart";

const POINTS = 252;

type Row = { date: string; value: number };

function history(): Row[] {
  return Array.from({ length: POINTS }, (_, index) => ({
    date: new Date(Date.UTC(2024, 0, 1 + index)).toISOString().slice(0, 10),
    value: 10 + (index % 17) * 0.25,
  }));
}

function series(): ChartSeries<Row> {
  return {
    key: "value",
    label: "Value",
    axis: "left",
    color: "var(--positive)",
    format: (value) => value.toFixed(2),
    axisFormat: (value) => value.toFixed(1),
  };
}

function tickFormat(date: Date): string {
  return date.toISOString().slice(5, 10);
}

function levels() {
  return [{ value: 12, label: "GUIDE", color: "var(--text-secondary)" }];
}

describe("CriHistoryChart redraw budget", () => {
  beforeEach(() => {
    vi.stubGlobal("ResizeObserver", class {
      observe() {}
      disconnect() {}
    });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
      width: 800, height: 440, x: 0, y: 0, top: 0, bottom: 440, left: 0, right: 800, toJSON() {},
    });
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("does not rebuild a 252-session SVG when only prop identity changes", () => {
    const rows = history();
    const { container, rerender } = render(
      <CriHistoryChart
        history={rows}
        series={[series()]}
        title="Budget"
        xTickFormat={tickFormat}
        referenceLevels={levels()}
        liveValues={{ value: rows[rows.length - 1].value }}
      />,
    );
    const drawn = container.querySelectorAll("circle.dot-value").length;
    expect(drawn).toBe(POINTS);

    let svgNodes = 0;
    const originalAppend = Element.prototype.appendChild;
    const originalInsert = Element.prototype.insertBefore;
    function isSvg(parent: Element, node: Node): boolean {
      return node.namespaceURI === "http://www.w3.org/2000/svg" || parent.namespaceURI === "http://www.w3.org/2000/svg";
    }
    Element.prototype.appendChild = function appendChild<T extends Node>(node: T): T {
      if (isSvg(this, node)) svgNodes += 1;
      return originalAppend.call(this, node) as T;
    };
    Element.prototype.insertBefore = function insertBefore<T extends Node>(node: T, child: Node | null): T {
      if (isSvg(this, node)) svgNodes += 1;
      return originalInsert.call(this, node, child) as T;
    };
    try {
      rerender(
        <CriHistoryChart
          history={rows}
          series={[series()]}
          title="Budget"
          xTickFormat={(date) => tickFormat(date)}
          referenceLevels={levels()}
          liveValues={{ value: rows[rows.length - 1].value }}
        />,
      );
    } finally {
      Element.prototype.appendChild = originalAppend;
      Element.prototype.insertBefore = originalInsert;
    }

    expect(svgNodes, `identity tick inserted ${svgNodes} SVG nodes`).toBe(0);
    expect(container.querySelectorAll("circle.dot-value")).toHaveLength(POINTS);
  });

  it("still rebuilds when a plotted value changes", () => {
    const rows = history();
    const { container, rerender } = render(
      <CriHistoryChart history={rows} series={[series()]} title="Budget" />,
    );
    expect(container.querySelectorAll("circle.dot-value")).toHaveLength(POINTS);

    let appends = 0;
    const original = Element.prototype.appendChild;
    Element.prototype.appendChild = function appendChild<T extends Node>(node: T): T {
      appends += 1;
      return original.call(this, node) as T;
    };
    const changed = rows.map((row, index) => index === 3 ? { ...row, value: row.value + 1 } : row);
    try {
      rerender(<CriHistoryChart history={changed} series={[series()]} title="Budget" />);
    } finally {
      Element.prototype.appendChild = original;
    }
    expect(appends).toBeGreaterThan(0);
  });
});
