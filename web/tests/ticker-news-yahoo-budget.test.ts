/**
 * PERF-085: a Yahoo news fallback must not GET the chart host.
 *
 * query1.finance.yahoo.com/v8/finance/chart does not carry headlines.
 * fetchYahoo used to request it and then ignore the body, success or
 * failure, before the search call that actually returns news. UW stays
 * first. The fallback is one search GET.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/routeAccess", () => ({
  requireRouteAccess: async () => ({ ok: true, principal: { kind: "operator", userId: "operator" } }),
}));

vi.mock("@/lib/uwCountedFetch", () => ({
  countedUwFetch: (input: string | URL, init?: RequestInit) => globalThis.fetch(input, init),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe("PERF-085 ticker news Yahoo round-trip budget", () => {
  it("uses one Yahoo GET on the UW miss path and never calls the chart host", async () => {
    const urls: string[] = [];
    const fetchMock = vi.fn(async (input: string | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("unusualwhales.com")) {
        return new Response(JSON.stringify({}), { status: 503 });
      }
      if (url.includes("query2.finance.yahoo.com/v1/finance/search")) {
        return new Response(JSON.stringify({
          news: [{
            title: "Desk note",
            publisher: "Wire",
            providerPublishTime: 1741176000,
            link: "https://example.com/desk-note",
          }],
        }), { status: 200, headers: { "content-type": "application/json" } });
      }
      return new Response("chart body is not news", { status: 200, headers: { "content-type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { GET } = await import("../app/api/ticker/news/route");
    const res = await GET(new Request("http://localhost/api/ticker/news?ticker=AAPL"));
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.source).toBe("yahoo");
    expect(body.data).toHaveLength(1);

    const yahooCalls = urls.filter((url) => url.includes("finance.yahoo.com"));
    const chartCalls = urls.filter((url) => url.includes("/v8/finance/chart/"));
    expect(chartCalls).toEqual([]);
    expect(yahooCalls).toHaveLength(1);
    expect(yahooCalls[0]).toContain("query2.finance.yahoo.com/v1/finance/search");
  });
});
