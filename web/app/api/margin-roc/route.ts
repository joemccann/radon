import { NextResponse } from "next/server";
import { getRequestId, setCacheResponseHeaders } from "@/lib/apiContracts";
import { getDb } from "@/lib/db";
import { contentTimestampMs, dbFirstRead, type TimestampedRead } from "@/lib/dbFirstRead";
import { buildMarginRocPayload, missingMarginRoc, type MarginLevelRow } from "@/lib/marginRoc";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const radonCapability = "read";

// Same writer as /api/margin-debt: daily timer, monthly file. A snapshot
// older than two days means that writer is down.
const MARGIN_ROC_MAX_AGE_MS = 48 * 60 * 60_000;

async function readMarginDebtFromDb(): Promise<TimestampedRead<Record<string, unknown>> | null> {
  const db = getDb();
  const result = await db.execute({
    sql: `SELECT scan_time, payload FROM scan_snapshots
          WHERE service = 'margin-debt' ORDER BY scan_time DESC LIMIT 1`,
    args: [],
  });
  if (result.rows.length === 0) return null;
  const row = result.rows[0] as unknown as { scan_time: string; payload: string };
  return {
    data: JSON.parse(row.payload) as Record<string, unknown>,
    timestampMs: contentTimestampMs(row.scan_time),
  };
}

export async function GET(): Promise<Response> {
  const requestId = getRequestId();
  const result = await dbFirstRead({
    fromDb: readMarginDebtFromDb,
    maxAgeMs: MARGIN_ROC_MAX_AGE_MS,
    label: "margin-roc",
  });
  const body = result.ok
    ? buildMarginRocPayload({
        scan_time: (result.data.scan_time as string | null) ?? null,
        source_last_modified: (result.data.source_last_modified as string | null) ?? null,
        series: (result.data.series as MarginLevelRow[] | null) ?? [],
      })
    : missingMarginRoc();
  const response = NextResponse.json(body);
  return setCacheResponseHeaders(response, {
    maxAgeSeconds: 300,
    staleWhileRevalidateSeconds: 3600,
    requestId,
    cacheState: "HIT",
    tags: ["margin-roc"],
  });
}
