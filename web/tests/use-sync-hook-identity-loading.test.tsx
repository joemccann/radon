// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { useSyncHook } from "@/lib/useSyncHook";
import { purgeReturnCaches } from "@/lib/returnCache";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("useSyncHook identity change during the first read", () => {
  it("clears loading and drops the payload when the return-cache generation moves", async () => {
    let release: (response: Response) => void = () => {};
    const fetch = vi.fn(() => new Promise<Response>((resolve) => {
      release = resolve;
    }));
    vi.stubGlobal("fetch", fetch);

    const { result } = renderHook(() => useSyncHook({
      endpoint: "/api/gex",
      hasPost: false,
      extractTimestamp: (data: { scan_time: string }) => data.scan_time,
    }, true));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(result.current.loading).toBe(true);

    purgeReturnCaches();
    await act(async () => {
      release(new Response(JSON.stringify({
        scan_time: "2026-11-30T15:00:00Z",
        results: [{ ticker: "SPY" }],
      }), { headers: { "content-type": "application/json" } }));
    });

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toBeNull();
    expect(result.current.error).toBeNull();
  });
});
