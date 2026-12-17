import { requireRouteAccess } from "@/lib/routeAccess";

import { NextResponse } from "next/server";
import { dbExecute } from "@/lib/dbExecute";
import { cachedRead } from "@/lib/dbCache";
import {
  journalRowsToBlotter,
  type BlotterPayload,
  type JournalRow,
} from "@/lib/blotter/fromJournal";
import { getRequestId, setNoStoreResponseHeaders } from "@/lib/apiContracts";
// Disable Next.js static caching: this handler reads live journal state.
export const dynamic = "force-dynamic";

export const runtime = "nodejs";

// The /orders blotter polls this 5000-row journal scan — by far the heaviest
// single read in the app. The journal only changes on a fill, so a longer TTL
// is invisible and coalesces the dashboard polls; staleWhileError keeps the
// blotter rendering through a brief Turso stall. Throws on a real DB error so
// the cache + caller can distinguish that from a genuinely empty journal.
const JOURNAL_CACHE_TTL_MS = 10_000;

export function parseJournalRows(
  rawRows: Array<{ payload: unknown; filled_at?: unknown }>,
): JournalRow[] {
  const parsed: JournalRow[] = [];
  for (const row of rawRows) {
    try {
      const payload = typeof row.payload === "string" ? JSON.parse(row.payload) : row.payload;
      if (!payload || typeof payload !== "object" || Array.isArray(payload)) continue;
      parsed.push({
        payload: payload as JournalRow["payload"],
        filled_at: typeof row.filled_at === "string" ? row.filled_at : null,
      });
    } catch {
      // Quarantine this row while preserving other authoritative rows.
    }
  }
  if (rawRows.length > 0 && parsed.length === 0) {
    throw new Error("Journal contains no trustworthy rows");
  }
  return parsed;
}

// Rehydrate persists fill_breakdown, gross_fill_breakdown, open_basis,
// decision, and ib_codes for lot matching and realized P&L. The blotter
// deriver does not read them. Strip those keys in SQL so this 5000-row poll
// does not ship them. json_valid leaves a malformed payload untouched so
// parseJournalRows can still quarantine that row instead of failing the scan.
const BLOTTER_JOURNAL_SQL = `SELECT CASE
  WHEN json_valid(payload) THEN json_remove(
    payload,
    '$.fill_breakdown',
    '$.gross_fill_breakdown',
    '$.open_basis',
    '$.decision',
    '$.ib_codes'
  )
  ELSE payload
END AS payload, filled_at
FROM journal
ORDER BY filled_at DESC
LIMIT 5000`;

export async function readJournalRows(): Promise<JournalRow[] | null> {
  // 5000-row scan can legitimately run past the default 3s; give it more
  // headroom but still bound it so a stalled pool can't hang the blotter.
  const result = await dbExecute({
    sql: BLOTTER_JOURNAL_SQL,
    args: [],
  }, { label: "blotter", timeoutMs: 6_000 });
  if (result.rows.length === 0) return null;
  return parseJournalRows(result.rows as unknown as Array<{ payload: unknown; filled_at?: unknown }>);
}

function emptyBlotter(): BlotterPayload {
  return {
    as_of: "",
    summary: { closed_trades: 0, open_trades: 0, total_commissions: 0, realized_pnl: 0 },
    closed_trades: [],
    open_trades: [],
  };
}

async function buildFromJournal(): Promise<BlotterPayload | null> {
  const rows = await cachedRead("blotter:journalRows", JOURNAL_CACHE_TTL_MS, readJournalRows, {
    staleWhileError: true,
  });
  if (rows && rows.length > 0) return journalRowsToBlotter(rows);
  return null;
}

export const radonCapability = { GET: "read", POST: "mutate.workspace" };

export async function GET(): Promise<Response> {
  const access = await requireRouteAccess(undefined, { rate: { key: "blotter:route", limit: 20, windowMs: 60_000 }, durableRateTier: "A" });
  if (!access.ok) return access.response;
  const requestId = getRequestId();
  try {
    const blotter = await buildFromJournal();
    if (blotter) return setNoStoreResponseHeaders(NextResponse.json(blotter), requestId);
    // A journal read that returned ZERO rows is not a flat book. A replica
    // pointed at the wrong database, or a journal not yet rehydrated, was
    // indistinguishable from a genuinely empty one: `realized_pnl: 0` served
    // as authoritative with `as_of: ""`, which `useBlotter` maps to null so
    // no timestamp contradicted it, and POST returns 404 so the operator
    // could not force a rebuild. R-375.
    const response = setNoStoreResponseHeaders(
      NextResponse.json({ ...emptyBlotter(), missing: true as const }),
      requestId,
    );
    response.headers.set("X-Radon-Stale", "1");
    return response;
  } catch {
    return setNoStoreResponseHeaders(
      NextResponse.json({ error: "Blotter data unavailable" }, { status: 503 }),
      requestId,
    );
  }
}

export async function POST(): Promise<Response> {
  const access = await requireRouteAccess(undefined, {
    operatorOnly: true,
    rate: { key: "blotter-rehydrate", limit: 2, windowMs: 60_000 },
    durableRateTier: "C",
  });
  if (!access.ok) return access.response;
  const requestId = getRequestId();
  return setNoStoreResponseHeaders(
    NextResponse.json(
      { error: "Blotter rehydrate is file-ingest only. GET reads journal_sync." },
      { status: 404 },
    ),
    requestId,
  );
}
