/**
 * @vitest-environment node
 *
 * GET /api/margin-roc reads the margin-debt snapshot and computes the
 * 15-month rate of change. It does not write.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { createClient, type Client } from "@libsql/client";

let db: Client;
const mockGetDb = vi.fn(() => db);
vi.mock("@/lib/db", () => ({
  resetDb: () => {},
  getDb: mockGetDb,
}));

async function seedSchema(client: Client): Promise<void> {
  await client.execute(`CREATE TABLE scan_snapshots (
    service TEXT NOT NULL,
    scan_time TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (service, scan_time))`);
}

function levels(rows: Array<[string, number]>) {
  return rows.map(([date, level]) => ({ date, level, source: "finra", spx_close: 5000 }));
}

beforeEach(async () => {
  vi.resetModules();
  db = createClient({ url: ":memory:" });
  await seedSchema(db);
  mockGetDb.mockReturnValue(db);
  vi.spyOn(console, "warn").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  db.close();
  vi.restoreAllMocks();
});

describe("GET /api/margin-roc", () => {
  it("is a dynamic read of the margin-debt snapshot", async () => {
    const { GET, dynamic, radonCapability } = await import("../app/api/margin-roc/route");
    expect(dynamic).toBe("force-dynamic");
    expect(radonCapability).toBe("read");
    expect(GET).toBeTypeOf("function");
  });

  it("returns the missing contract at 200 when no snapshot exists", async () => {
    const { GET } = await import("../app/api/margin-roc/route");
    const res = await GET();
    expect(res.status).toBe(200);
    const json = await res.json();
    expect(json).toMatchObject({
      missing: true,
      scan_time: null,
      count: 0,
      current: null,
      series: [],
      crossings: [],
      forward_returns: null,
    });
  });

  it("computes Sep 2026 from the stored debit balances and ignores other services", async () => {
    const series = levels([
      ["2025-06", 1_007_961],
      ["2026-08", 1_453_832],
      ["2026-09", 1_480_054],
    ]);
    // 2026-08 needs its own lookback or the crossing pair is incomplete.
    series.unshift({ date: "2025-05", level: 920_960, source: "finra", spx_close: 5000 });
    const payload = {
      scan_time: new Date().toISOString(),
      source_last_modified: "Fri, 13 Nov 2026 20:59:22 GMT",
      series,
    };
    await db.execute({
      sql: `INSERT INTO scan_snapshots (service, scan_time, payload) VALUES ('other', ?, ?)`,
      args: [payload.scan_time, JSON.stringify({ series: [{ date: "2026-09", level: 1, source: "finra" }] })],
    });
    await db.execute({
      sql: `INSERT INTO scan_snapshots (service, scan_time, payload) VALUES ('margin-debt', ?, ?)`,
      args: [payload.scan_time, JSON.stringify(payload)],
    });
    const { GET } = await import("../app/api/margin-roc/route");
    const res = await GET();
    expect(res.status).toBe(200);
    const json = await res.json();
    expect(json.missing).toBeUndefined();
    expect(json.current.date).toBe("2026-09");
    expect(json.current.roc15_pct).toBeCloseTo(46.83643513985165, 8);
    expect(Math.round(json.current.roc15_pct * 10) / 10).toBe(46.8);
    expect(json.current.zone).toBeNull();
    expect(json.series.map((row: { date: string }) => row.date)).not.toContain("1990-01");
    const sep = json.crossings.find((row: { date: string }) => row.date === "2026-09");
    expect(sep.label).toBe("Crossed below 48%");
  });

  it("a revised level in the newest snapshot removes a crossing", async () => {
    const base = [
      ["2020-01", 100],
      ["2020-02", 100],
      ["2021-04", 148],
      ["2021-05", 145],
    ] as Array<[string, number]>;
    const scan = new Date(Date.now() - 3_600_000).toISOString();
    await db.execute({
      sql: `INSERT INTO scan_snapshots (service, scan_time, payload) VALUES ('margin-debt', ?, ?)`,
      args: [scan, JSON.stringify({ scan_time: scan, series: levels(base) })],
    });
    const { GET } = await import("../app/api/margin-roc/route");
    const first = await (await GET()).json();
    expect(first.crossings.map((row: { date: string }) => row.date)).toContain("2021-05");

    const revised = levels(base.map(([date, level]) => [date, date === "2021-05" ? 148 : level] as [string, number]));
    const later = new Date().toISOString();
    await db.execute({
      sql: `INSERT INTO scan_snapshots (service, scan_time, payload) VALUES ('margin-debt', ?, ?)`,
      args: [later, JSON.stringify({ scan_time: later, series: revised })],
    });
    vi.resetModules();
    const { GET: GET2 } = await import("../app/api/margin-roc/route");
    const second = await (await GET2()).json();
    expect(second.crossings.map((row: { date: string }) => row.date)).not.toContain("2021-05");
    expect(second.current.roc15_pct).toBeCloseTo(48, 6);
  });
});
