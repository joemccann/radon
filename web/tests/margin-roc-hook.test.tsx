/**
 * @vitest-environment jsdom
 *
 * useMarginRoc() — GET-only polling hook over /api/margin-roc (useSyncHook).
 * The series is monthly. radon-margin-debt.timer owns the snapshot, so the
 * poll is hourly and there is no scan POST. T-616.
 *
 * Spec: docs/indicators/margin-roc.md.
 */
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const SCAN_TIME = "2026-11-21T13:10:00Z";

function payload() {
  return {
    scan_time: SCAN_TIME,
    missing: false,
    published_through: "2026-09",
    as_of: "2026-09-30",
    stale: false,
    count: 1,
    current: {
      date: "2026-09",
      roc15_pct: 46.83643513985165,
      zone: null,
      zone_label: null,
      level: 1_480_054,
    },
    series: [],
    crossings: [],
    forward_returns: null,
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("useMarginRoc", () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.useRealTimers();
    global.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("GETs /api/margin-roc with cache no-store and does not POST", async () => {
    const fetchSpy = vi.fn(async () => jsonResponse(payload()));
    global.fetch = fetchSpy as typeof fetch;
    const { useMarginRoc } = await import("@/lib/useMarginRoc");

    const { result } = renderHook(() => useMarginRoc());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/margin-roc",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    );
    expect(result.current.data?.current?.roc15_pct).toBeCloseTo(46.83643513985165, 8);
    expect(result.current.error).toBeNull();
  });

  it("polls hourly: nothing at 30 minutes, one more GET at 60", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchSpy = vi.fn(async () => jsonResponse(payload()));
    global.fetch = fetchSpy as typeof fetch;
    const { useMarginRoc } = await import("@/lib/useMarginRoc");

    const { result } = renderHook(() => useMarginRoc());
    await waitFor(() => expect(result.current.loading).toBe(false));
    const afterMount = fetchSpy.mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30 * 60_000);
    });
    expect(fetchSpy.mock.calls.length).toBe(afterMount);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30 * 60_000);
    });
    expect(fetchSpy.mock.calls.length).toBe(afterMount + 1);
    expect(fetchSpy.mock.calls.every((call) => call[0] === "/api/margin-roc")).toBe(true);
    expect(fetchSpy.mock.calls.every((call) => call[1]?.method === "GET")).toBe(true);
  });
});
