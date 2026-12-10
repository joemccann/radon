/**
 * PERF-087: assistant realized P&L must not ship full portfolio snapshots
 * to recover a stock average cost.
 *
 * `get_realized_pnl` calls `fetchPortfolioStockBasis` on every P&L question.
 * The reader only needs the snapshot time, the account, the ticker, and a
 * stock leg's avg_cost. Marks, notes, option legs, the account summary, and
 * the risk report are not read. Selecting `payload` ships them for up to
 * 5000 rows.
 */
import { createClient, type Client } from "@libsql/client";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ dbExecute: vi.fn() }));
vi.mock("@/lib/dbExecute", () => ({ dbExecute: mocks.dbExecute }));

import { fetchPortfolioStockBasis } from "@/lib/portfolio/stockBasisDb";

const N_SNAPSHOTS = 40;
const N_POSITIONS = 8;
const UNUSED_NOTE = "n".repeat(400);
const UNUSED_LEG = "u".repeat(200);
const ACCOUNT_BLOB = "a".repeat(800);
// Projected stock legs for this fixture are about 2 KB. The stored payloads
// are about 336 KB. A read that selects payload again fails this cap.
const BYTE_BUDGET = 8_000;

function position(
  n: number,
  ticker: string,
  leg: { type: "Stock" | "Call"; avgCost: number },
  account?: { account_id?: string; account?: string },
) {
  return {
    ticker,
    ...account,
    structure: leg.type === "Stock" ? `Stock (${100 + n}.0 shares)` : "Call",
    expiry: leg.type === "Stock" ? "N/A" : "20261218",
    contracts: 100 + n,
    direction: "LONG",
    entry_cost: 1000.5 + n,
    entry_date: "2026-12-01",
    market_value: 150000.25,
    note: UNUSED_NOTE,
    legs: [{
      type: leg.type,
      strike: leg.type === "Stock" ? 0 : 12.5,
      avg_cost: leg.avgCost,
      market_value: 150000.25,
      unused: UNUSED_LEG,
    }],
  };
}

function payload(i: number): string {
  const positions = [];
  if (i % 2 === 0) {
    positions.push(position(0, "MSFT", { type: "Stock", avgCost: 400 + i }, { account_id: "U1234567" }));
  } else {
    positions.push(position(0, "MSFT", { type: "Call", avgCost: 2.5 }, { account_id: "U1234567" }));
  }
  if (i === 2) {
    positions.push(position(1, "ANTQ", { type: "Stock", avgCost: -10.5 }, { account: "U9" }));
  }
  if (i === 4) {
    positions.push(position(1, "ZZZ", { type: "Stock", avgCost: 0 }, { account_id: "U1" }));
  }
  for (let n = positions.length; n < N_POSITIONS; n++) {
    positions.push(position(n, `T${n}`, { type: "Call", avgCost: 1.25 }, { account_id: "U1234567" }));
  }
  return JSON.stringify({
    last_sync: `2026-08-01T${String(i % 24).padStart(2, "0")}:00:00+00:00`,
    positions,
    account_summary: { blob: ACCOUNT_BLOB },
    risk_budget: { note: "r".repeat(400) },
  });
}

function takenAt(i: number): string {
  return `2026-08-${String(1 + (i % 28)).padStart(2, "0")}T${String(Math.floor(i / 28)).padStart(2, "0")}:${String(i).padStart(2, "0")}:00Z`;
}

async function seed(): Promise<Client> {
  const db = createClient({ url: ":memory:" });
  await db.execute(
    "CREATE TABLE portfolio_snapshots (taken_at TEXT PRIMARY KEY, payload TEXT NOT NULL)",
  );
  for (let i = 0; i < N_SNAPSHOTS; i++) {
    await db.execute({
      sql: "INSERT INTO portfolio_snapshots (taken_at, payload) VALUES (?, ?)",
      args: [takenAt(i), payload(i)],
    });
  }
  await db.execute({
    sql: "INSERT INTO portfolio_snapshots (taken_at, payload) VALUES (?, ?)",
    args: ["2026-07-01T00:00:00Z", "not-json"],
  });
  return db;
}

describe("PERF-087 stock basis snapshot byte budget", () => {
  let db: Client | null = null;

  afterEach(() => {
    db?.close();
    db = null;
  });

  it("ships stock avg_cost keys, not stored snapshot payloads", async () => {
    db = await seed();
    const counter = { bytes: 0, statements: 0 };
    mocks.dbExecute.mockImplementation(async (statement: { sql: string; args?: unknown[] }) => {
      counter.statements += 1;
      const result = await db!.execute(statement);
      for (const row of result.rows) {
        const cell = row.payload;
        if (typeof cell === "string") counter.bytes += cell.length;
      }
      return result;
    });

    const history = await fetchPortfolioStockBasis();

    expect(counter.statements).toBe(1);
    expect(mocks.dbExecute.mock.calls[0][1]).toMatchObject({
      timeoutMs: 3_000,
      label: "portfolio stock basis",
    });
    expect(counter.bytes).toBeLessThanOrEqual(BYTE_BUDGET);

    const msft = history["U1234567|MSFT"];
    const stockIndexes = Array.from({ length: N_SNAPSHOTS }, (_, i) => i).filter((i) => i % 2 === 0);
    expect(msft).toHaveLength(stockIndexes.length);
    expect(msft.map((point) => point.takenAt)).toEqual(
      [...stockIndexes].sort((a, b) => takenAt(a).localeCompare(takenAt(b))).map(takenAt),
    );
    expect(msft.map((point) => point.avgCost)).toEqual(
      [...stockIndexes].sort((a, b) => takenAt(a).localeCompare(takenAt(b))).map((i) => 400 + i),
    );
    expect(msft.every((point, index) => index === 0 || msft[index - 1].takenAt <= point.takenAt)).toBe(true);
    expect(history.MSFT).toBe(msft);

    expect(history["U9|ANTQ"]).toEqual([{ takenAt: takenAt(2), avgCost: 10.5 }]);
    expect(history.ANTQ).toBe(history["U9|ANTQ"]);
    expect(history["U1|ZZZ"]).toBeUndefined();
    expect(history.ZZZ).toBeUndefined();
    expect(Object.keys(history).some((key) => key.endsWith("|T1"))).toBe(false);
  });

  it("keeps sibling stock basis when a snapshot element is not an object", async () => {
    // T-631: json_each + json_extract throws SQLITE_ERROR: malformed JSON
    // on a string (or object) element inside positions or legs. The throw
    // aborts the whole history, and tools.ts substitutes {}, so every
    // assignment basis is lost. A double-encoded legs string must not be
    // reparsed into a basis the JS reader would skip.
    db = createClient({ url: ":memory:" });
    await db.execute(
      "CREATE TABLE portfolio_snapshots (taken_at TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    );
    const rows: Array<[string, unknown]> = [
      ["2026-08-01T00:00:00Z", { positions: [{ ticker: "MSFT", account_id: "U1", legs: [{ type: "Stock", avg_cost: 463.498 }] }] }],
      ["2026-08-02T00:00:00Z", { positions: ["x", { ticker: "AAPL", account_id: "U1", legs: [{ type: "Stock", avg_cost: 11 }] }] }],
      ["2026-08-03T00:00:00Z", { positions: [{ ticker: "MSFT", account_id: "U1", legs: ["nope", { type: "Stock", avg_cost: 5 }] }] }],
      ["2026-08-04T00:00:00Z", { positions: [{ ticker: "MSFT", account_id: "U1", legs: JSON.stringify([{ type: "Stock", avg_cost: 9 }]) }] }],
      ["2026-08-05T00:00:00Z", { positions: { MSFT: { ticker: "MSFT", account_id: "U1", legs: [{ type: "Stock", avg_cost: 4 }] } } }],
      ["2026-08-06T00:00:00Z", { positions: [{ ticker: "MSFT", account_id: "U1", legs: { type: "Stock", avg_cost: 4 } }] }],
      ["2026-08-07T00:00:00Z", { positions: [{ ticker: "MSFT", account_id: "U1", legs: [{ type: "Stock", avg_cost: "400" }] }] }],
      ["2026-08-08T00:00:00Z", { positions: [{ ticker: "ZZZ", account_id: "U1", legs: [{ type: "Stock", avg_cost: 0 }] }] }],
    ];
    for (const [takenAt, body] of rows) {
      await db.execute({
        sql: "INSERT INTO portfolio_snapshots (taken_at, payload) VALUES (?, ?)",
        args: [takenAt, JSON.stringify(body)],
      });
    }
    await db.execute({
      sql: "INSERT INTO portfolio_snapshots (taken_at, payload) VALUES (?, ?)",
      args: ["2026-07-01T00:00:00Z", "not-json"],
    });
    mocks.dbExecute.mockImplementation(async (statement: { sql: string; args?: unknown[] }) => db!.execute(statement));

    const history = await fetchPortfolioStockBasis();

    expect(history["U1|MSFT"]).toEqual([
      { takenAt: "2026-08-01T00:00:00Z", avgCost: 463.498 },
      { takenAt: "2026-08-03T00:00:00Z", avgCost: 5 },
    ]);
    expect(history["U1|AAPL"]).toEqual([{ takenAt: "2026-08-02T00:00:00Z", avgCost: 11 }]);
    expect(history["U1|MSFT"].some((point) => point.avgCost === 9 || point.avgCost === 400 || point.avgCost === 4)).toBe(false);
    expect(history["U1|ZZZ"]).toBeUndefined();
  });
});
