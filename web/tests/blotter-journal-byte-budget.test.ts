/**
 * PERF-092: the orders blotter must not ship rehydrate bookkeeping on the
 * 5000-row journal poll.
 *
 * journal_rehydrate.py persists fill_breakdown, gross_fill_breakdown,
 * open_basis, decision, and ib_codes for lot matching and realized P&L.
 * web/lib/blotter/fromJournal.ts does not read them. Selecting payload
 * ships them on every cache miss. A read that selects payload again fails
 * this cap. A malformed row must still be quarantined, not fail the scan.
 */
import { createClient, type Client } from "@libsql/client";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ dbExecute: vi.fn() }));
vi.mock("@/lib/dbExecute", () => ({ dbExecute: mocks.dbExecute }));

import { parseJournalRows, readJournalRows } from "@/app/api/blotter/route";
import { journalRowsToBlotter } from "@/lib/blotter/fromJournal";

const N_CLOSED = 70;
const N_MULTIDAY = 10;
// Same harness: stored payloads are 51032 bytes, projected cells are 32143.
// The cap sits between those counts so selecting payload again fails.
const BYTE_BUDGET = 36_000;

function day(index: number): string {
  const date = new Date(Date.UTC(2026, 0, 2 + (index % 40)));
  return date.toISOString().slice(0, 10);
}

function closedOption(i: number): Record<string, unknown> {
  const filled = day(i);
  return {
    id: i + 1,
    date: filled,
    ticker: `T${i % 12}`,
    structure: `Long Call ${100 + i}C 2026-12-18`,
    decision: "IB_AUTO_IMPORT",
    action: "CLOSED",
    fill_price: 2.5 + (i % 5) * 0.25,
    total_cost: 1075 + i,
    commission: 2.5,
    ib_exec_id: `B${i}+S${i}`,
    notes: "Rehydrated from IB Flex Query on 2026-12-16",
    cost_basis: 1075 + i,
    proceeds: 1700 + i,
    realized_pnl: 620 + i * 0.25,
    realized_quantity: 5,
    open_basis: 0,
    total_round_trip_quantity: 5,
    contracts: 5,
    strike: 100 + i,
    right: "C",
    expiry: "20261218",
    fill_breakdown: [{ date: filled, qty: 5 }],
    gross_fill_breakdown: [{ date: filled, qty: 5 }, { date: filled, qty: -5 }],
  };
}

function multidayStock(i: number): Record<string, unknown> {
  const days = Array.from({ length: 8 }, (_, d) => day(d));
  return {
    id: 1000 + i,
    date: days[0],
    ticker: "MSFT",
    structure: "Long Stock (STK)",
    decision: "IB_AUTO_IMPORT",
    action: "BUY",
    fill_price: 404.5,
    total_cost: 404510,
    commission: 10,
    ib_exec_id: Array.from({ length: 8 }, (_, d) => `STK${i}-${d}`).join("+"),
    notes: "Rehydrated from IB Flex Query on 2026-12-16",
    cost_basis: 404510,
    proceeds: 0,
    realized_pnl: 0,
    realized_quantity: 0,
    open_basis: 404510,
    total_round_trip_quantity: 800,
    shares: 800,
    fill_breakdown: days.map((date) => ({ date, qty: 100 })),
    gross_fill_breakdown: days.map((date) => ({ date, qty: 100 })),
    ib_codes: "A",
  };
}

function flipRow(): Record<string, unknown> {
  return {
    id: 2000,
    date: "2026-06-01",
    ticker: "AMD",
    structure: "Long Call 180C 2026-09-18",
    decision: "IB_AUTO_IMPORT",
    action: "SELL_OPTION",
    fill_price: 3.25,
    total_cost: 3250,
    commission: 1.3,
    contracts: 10,
    strike: 180,
    right: "C",
    expiry: "20260918",
    ib_exec_id: "FLIP1",
    notes: "Rehydrated from IB Flex Query on 2026-12-16",
    cost_basis: 2000,
    proceeds: 3250,
    realized_pnl: 1240,
    realized_quantity: 6,
    open_basis: 800,
    flip_open_qty: 4,
    fill_breakdown: [{ date: "2026-06-01", qty: -6 }],
    gross_fill_breakdown: [{ date: "2026-06-01", qty: -10 }],
    ib_codes: "Ex",
  };
}

function legacyOpen(): Record<string, unknown> {
  return {
    id: 2001,
    date: "2026-02-02",
    ticker: "QQQ",
    action: "BUY",
    fill_price: 500,
    total_cost: 50000,
    shares: 100,
    commission: 1,
    ib_exec_id: "LEGACY1",
    decision: "MANUAL",
    fill_breakdown: [{ date: "2026-02-02", qty: 100 }],
  };
}

type SeedRow = { tradeId: string; payload: string; filledAt: string };

function seedRows(): SeedRow[] {
  const rows: SeedRow[] = [];
  for (let i = 0; i < N_CLOSED; i++) {
    const body = closedOption(i);
    rows.push({
      tradeId: `closed-${i}`,
      payload: JSON.stringify(body),
      filledAt: `${body.date}T15:00:${String(i % 60).padStart(2, "0")}Z`,
    });
  }
  for (let i = 0; i < N_MULTIDAY; i++) {
    const body = multidayStock(i);
    rows.push({
      tradeId: `stock-${i}`,
      payload: JSON.stringify(body),
      filledAt: `2026-03-${String(1 + i).padStart(2, "0")}T15:00:00Z`,
    });
  }
  rows.push({
    tradeId: "flip",
    payload: JSON.stringify(flipRow()),
    filledAt: "2026-06-01T15:00:00Z",
  });
  rows.push({
    tradeId: "legacy",
    payload: JSON.stringify(legacyOpen()),
    filledAt: "2026-02-02T15:00:00Z",
  });
  rows.push({
    tradeId: "bad",
    payload: "{bad",
    filledAt: "2026-07-01T15:00:00Z",
  });
  return rows;
}

async function seed(): Promise<Client> {
  const db = createClient({ url: ":memory:" });
  await db.execute(
    "CREATE TABLE journal (trade_id TEXT PRIMARY KEY, payload TEXT NOT NULL, filled_at TEXT)",
  );
  for (const row of seedRows()) {
    await db.execute({
      sql: "INSERT INTO journal (trade_id, payload, filled_at) VALUES (?, ?, ?)",
      args: [row.tradeId, row.payload, row.filledAt],
    });
  }
  return db;
}

describe("PERF-092 blotter journal byte budget", () => {
  let db: Client | null = null;

  afterEach(() => {
    db?.close();
    db = null;
  });

  it("ships blotter keys, not rehydrate bookkeeping, and still quarantines a bad row", async () => {
    db = await seed();
    const stored = seedRows().filter((row) => row.tradeId !== "bad");
    const counter = { bytes: 0, statements: 0 };
    mocks.dbExecute.mockImplementation(async (statement: { sql: string; args?: unknown[] }, options?: { timeoutMs?: number; label?: string }) => {
      counter.statements += 1;
      expect(options).toMatchObject({ timeoutMs: 6_000, label: "blotter" });
      const result = await db!.execute(statement);
      for (const row of result.rows) {
        const cell = row.payload;
        if (typeof cell === "string") counter.bytes += cell.length;
      }
      return result;
    });

    const rows = await readJournalRows();
    const fullRows = parseJournalRows(
      [...stored].sort((a, b) => (a.filledAt < b.filledAt ? 1 : a.filledAt > b.filledAt ? -1 : 0))
        .map((row) => ({ payload: row.payload, filled_at: row.filledAt })),
    );

    expect(counter.statements).toBe(1);
    expect(rows).not.toBeNull();
    expect(counter.bytes).toBeLessThanOrEqual(BYTE_BUDGET);
    expect(journalRowsToBlotter(rows!)).toEqual(journalRowsToBlotter(fullRows));
    expect(rows!.some((row) => JSON.stringify(row.payload).includes("fill_breakdown"))).toBe(false);
  });
});
