/**
 * Per-share stock basis from portfolio snapshot history.
 *
 * IB's per-share avg_cost lives on the snapshot's stock legs even when the
 * shares' opening trades predate the journal corpus (e.g. delivered by an
 * assignment before rehydrate captured such rows). `get_realized_pnl` passes
 * this map to `computeRealizedPnl` as `stockBasisFallback` so an
 * assignment/exercise-coded delivery still realizes share P&L.
 *
 * The stored payload also carries marks, notes, option legs, the account
 * summary, and the risk report. Project the keys this reader uses so a P&L
 * question does not ship those for up to 5000 rows (PERF-087). One statement,
 * primary-key order, same LIMIT as before.
 */

import { dbExecute } from "@/lib/dbExecute";

const SNAPSHOT_TIMEOUT_MS = 3_000;

// json_each + json_extract throws SQLITE_ERROR on a non-object element, and
// that aborts the whole history. Walk only real arrays, and extract a value
// only after its element type is 'object'. Path-form json_type does not
// reparse a double-encoded legs string as an array (the one-arg form does).
export const STOCK_BASIS_HISTORY_SQL = `
SELECT taken_at,
  json_object(
    'positions',
    json((
      SELECT json_group_array(json_object(
        'ticker', CASE WHEN pos.type = 'object' THEN json_extract(pos.value, '$.ticker') END,
        'account_id', CASE WHEN pos.type = 'object' THEN json_extract(pos.value, '$.account_id') END,
        'account', CASE WHEN pos.type = 'object' THEN json_extract(pos.value, '$.account') END,
        'legs', json((
          SELECT json_group_array(json_object(
            'type', 'Stock',
            'avg_cost', json_extract(leg.value, '$.avg_cost')
          ))
          FROM json_each(
            CASE
              WHEN pos.type = 'object' AND json_type(pos.value, '$.legs') = 'array'
              THEN json_extract(pos.value, '$.legs')
              ELSE json('[]')
            END
          ) AS leg
          WHERE leg.type = 'object'
            AND json_extract(leg.value, '$.type') = 'Stock'
            AND json_type(leg.value, '$.avg_cost') IN ('integer', 'real')
            AND json_extract(leg.value, '$.avg_cost') != 0
        ))
      ))
      FROM json_each(
        CASE
          WHEN json_type(payload, '$.positions') = 'array'
          THEN json_extract(payload, '$.positions')
          ELSE json('[]')
        END
      ) AS pos
      WHERE pos.type = 'object'
        AND EXISTS (
          SELECT 1
          FROM json_each(
            CASE
              WHEN json_type(pos.value, '$.legs') = 'array'
              THEN json_extract(pos.value, '$.legs')
              ELSE json('[]')
            END
          ) AS leg
          WHERE leg.type = 'object'
            AND json_extract(leg.value, '$.type') = 'Stock'
            AND json_type(leg.value, '$.avg_cost') IN ('integer', 'real')
            AND json_extract(leg.value, '$.avg_cost') != 0
        )
    ))
  ) AS payload
FROM portfolio_snapshots
WHERE json_valid(payload)
  AND json_type(payload, '$.positions') = 'array'
  AND EXISTS (
    SELECT 1
    FROM json_each(json_extract(payload, '$.positions')) AS pos,
         json_each(
           CASE
             WHEN pos.type = 'object' AND json_type(pos.value, '$.legs') = 'array'
             THEN json_extract(pos.value, '$.legs')
             ELSE json('[]')
           END
         ) AS leg
    WHERE pos.type = 'object'
      AND leg.type = 'object'
      AND json_extract(leg.value, '$.type') = 'Stock'
      AND json_type(leg.value, '$.avg_cost') IN ('integer', 'real')
      AND json_extract(leg.value, '$.avg_cost') != 0
  )
ORDER BY taken_at ASC
LIMIT ?
`;

export type StockBasisPoint = { takenAt: string; avgCost: number };
export type StockBasisHistory = Record<string, StockBasisPoint[]>;

function stockLegBasis(position: unknown): { ticker: string; avgCost: number; accountId: string | null } | null {
  if (!position || typeof position !== "object") return null;
  const ticker = String((position as { ticker?: unknown }).ticker ?? "").toUpperCase();
  if (!ticker) return null;
  const legs = (position as { legs?: unknown }).legs;
  if (!Array.isArray(legs)) return null;
  for (const leg of legs) {
    if (!leg || typeof leg !== "object") continue;
    if ((leg as { type?: unknown }).type !== "Stock") continue;
    const avgCost = (leg as { avg_cost?: unknown }).avg_cost;
    if (typeof avgCost === "number" && Number.isFinite(avgCost) && avgCost !== 0) {
      const rawAccount = (position as { account_id?: unknown; account?: unknown }).account_id
        ?? (position as { account?: unknown }).account;
      const accountId = typeof rawAccount === "string" && rawAccount.trim() ? rawAccount.trim() : null;
      return { ticker, avgCost: Math.abs(avgCost), accountId };
    }
  }
  return null;
}

export async function fetchPortfolioStockBasis(): Promise<StockBasisHistory> {
  const result = await dbExecute(
    {
      sql: STOCK_BASIS_HISTORY_SQL,
      args: [5000],
    },
    { label: "portfolio stock basis", timeoutMs: SNAPSHOT_TIMEOUT_MS },
  );
  const basis: StockBasisHistory = {};
  const accountsByTicker = new Map<string, Set<string>>();
  for (const rawRow of result.rows) {
    const row = rawRow as unknown as { taken_at?: unknown; payload?: unknown };
    if (typeof row.payload !== "string" || typeof row.taken_at !== "string") continue;
    let snapshot: unknown;
    try {
      snapshot = JSON.parse(row.payload);
    } catch {
      continue;
    }
    const positions = (snapshot as { positions?: unknown })?.positions;
    if (!Array.isArray(positions)) continue;
    for (const position of positions) {
      const stock = stockLegBasis(position);
      if (!stock) continue;
      const accountKey = stock.accountId ?? "";
      const key = `${accountKey}|${stock.ticker}`;
      (basis[key] ??= []).push({ takenAt: row.taken_at, avgCost: stock.avgCost });
      const accounts = accountsByTicker.get(stock.ticker) ?? new Set<string>();
      accounts.add(accountKey);
      accountsByTicker.set(stock.ticker, accounts);
    }
  }
  for (const [ticker, accounts] of accountsByTicker) {
    if (accounts.size === 1) {
      const [account] = accounts;
      basis[ticker] = basis[`${account}|${ticker}`];
    }
  }
  return basis;
}
