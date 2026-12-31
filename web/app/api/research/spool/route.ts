import { NextResponse } from "next/server";
import { requireRouteAccess } from "@/lib/routeAccess";
import { loadSpoolEval } from "@/lib/spoolEval";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const radonCapability = "internal";

export async function GET(request: Request) {
  const access = await requireRouteAccess(request, { operatorOnly: true }); // pragma: allowlist secret
  if (!access.ok) return access.response;
  const run = new URL(request.url).searchParams.get("run") ?? undefined;
  return NextResponse.json(loadSpoolEval(process.env, run), {
    headers: {
      "Cache-Control": "private, no-store",
      Vary: "Cookie, Authorization",
    },
  });
}
