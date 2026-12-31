import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { isAbsolute, join, relative, resolve } from "node:path";

export type SpoolMarketStatus = "captured" | "inferred" | "scored";

export type SpoolMarketRow = {
  id: string;
  question: string;
  midpoint: number | null;
  swarm: number | null;
  solo: number | null;
  baseline: number | null;
  outcome: number | null;
  status: SpoolMarketStatus;
  histogram: number[];
};

export type SpoolRun = {
  id: string;
  mode: string | null;
  markets: SpoolMarketRow[];
};

export type SpoolMetricMap = {
  swarm: number | null;
  solo: number | null;
  matched_compute: number | null;
  polymarket: number | null;
};

export type SpoolCounts = { captured: number; scored: number; pending: number; error: number };

export type SpoolJobStatus = {
  counts: SpoolCounts | null;
  lastRunAt: string | null;
  nextRunAt: string | null;
  state: string;
  error: string | null;
};

export type SpoolEvalPayload = {
  empty: boolean;
  error?: string;
  job: SpoolJobStatus;
  runs: SpoolRun[];
  commands: { capture: string; infer: string; score: string };
  summary: {
    resolved: number;
    leader: keyof SpoolMetricMap | null;
    sampleWarning: string;
    brier: SpoolMetricMap;
    runtime_s: SpoolMetricMap;
    tokens: SpoolMetricMap;
  };
};

export const SPOOL_EVAL_COMMANDS = {
  capture: "python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --discover",
  infer:
    'python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --snapshot /var/lib/radon-eval/spool/snapshot.json --infer --spool-dir "$SPOOL_DIR"',
  score:
    "python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --score --outcomes /var/lib/radon-eval/outcomes.json",
};

const RUN_NAME = /^[A-Za-z0-9._-]+$/;
const SAMPLE_FLOOR = 10;

function repoRoot(): string {
  const cwd = process.cwd();
  if (existsSync(join(cwd, "scripts", "research", "spool_eval.py"))) return cwd;
  return resolve(cwd, "..");
}

function insideRepo(target: string): boolean {
  const rel = relative(repoRoot(), target);
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel));
}

export function resolveSpoolEvalDir(raw: string): string {
  const resolved = resolve(raw);
  if (insideRepo(resolved)) {
    throw new Error("SPOOL_EVAL_DIR must be outside the repo working tree");
  }
  return resolved;
}

function readCounts(value: unknown): SpoolCounts | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  const [captured, scored, pending, error] = [raw.captured, raw.scored, raw.pending, raw.error].map(asNumber);
  if (captured === null || scored === null || pending === null || error === null) return null;
  return { captured, scored, pending, error };
}

function readJob(root: string | null): SpoolJobStatus {
  const fallback: SpoolJobStatus = {
    lastRunAt: null,
    nextRunAt: null,
    state: "waiting",
    error: null,
    counts: null,
  };
  if (!root) return fallback;
  const status = readJson(join(root, "status.json"));
  if (!status) return fallback;
  return {
    lastRunAt: typeof status.last_run_at === "string" ? status.last_run_at : null,
    nextRunAt: typeof status.next_run_at === "string" ? status.next_run_at : null,
    state: typeof status.state === "string" ? status.state : "waiting",
    error: typeof status.error === "string" ? status.error : null,
    counts: readCounts(status.counts),
  };
}

function emptyPayload(error?: string, root: string | null = null): SpoolEvalPayload {
  return {
    empty: true, // pragma: allowlist secret
    error,
    job: readJob(root),
    runs: [],
    commands: SPOOL_EVAL_COMMANDS,
    summary: {
      resolved: 0,
      leader: null,
      sampleWarning: "No resolved markets yet.",
      brier: { swarm: null, solo: null, matched_compute: null, polymarket: null },
      runtime_s: { swarm: null, solo: null, matched_compute: null, polymarket: null },
      tokens: { swarm: null, solo: null, matched_compute: null, polymarket: null },
    },
  };
}

function readJson(path: string): Record<string, unknown> | null {
  try {
    if (!existsSync(path) || !statSync(path).isFile()) return null;
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function percentToUnit(value: unknown): number | null {
  const number = asNumber(value);
  if (number === null || number < 0 || number > 100) return null;
  return number / 100;
}

function readAgents(dir: string): { swarm: number | null; solo: number | null; histogram: number[] } {
  const histogram = Array.from({ length: 10 }, () => 0);
  const candidates = [join(dir, "agents.jsonl"), join(dir, "spool-run", "agents.jsonl")];
  const path = candidates.find((item) => existsSync(item));
  if (!path) return { swarm: null, solo: null, histogram };
  const finals: number[] = [];
  const solos: number[] = [];
  for (const line of readFileSync(path, "utf8").split("\n")) {
    if (!line.trim()) continue;
    try {
      const row = JSON.parse(line) as { final?: { p?: unknown }; solo?: { p?: unknown } };
      const finalP = asNumber(row.final?.p);
      const soloP = asNumber(row.solo?.p);
      if (finalP !== null && finalP >= 0 && finalP <= 100) {
        finals.push(finalP);
        histogram[Math.min(9, Math.floor(finalP / 10))] += 1;
      }
      if (soloP !== null) {
        const unit = percentToUnit(soloP);
        if (unit !== null) solos.push(unit);
      }
    } catch {
      continue;
    }
  }
  return {
    swarm: finals.length ? finals.reduce((a, b) => a + b, 0) / finals.length / 100 : null,
    solo: solos.length ? solos.reduce((a, b) => a + b, 0) / solos.length : null,
    histogram,
  };
}

function readRun(dir: string, id: string): SpoolRun | null {
  const capture = readJson(join(dir, "capture.json"));
  if (!capture) return null;
  const marketsRaw = Array.isArray(capture.markets) ? capture.markets : [];
  const agents = readAgents(dir);
  const baseline = readJson(join(dir, "baseline.json"));
  const score = readJson(join(dir, "score.json"));
  const metadata = readJson(join(dir, "metadata.json")) ?? readJson(join(dir, "spool-run", "metadata.json"));
  const markets: SpoolMarketRow[] = marketsRaw.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const market = item as Record<string, unknown>;
    const scored = score && (score.market_id === market.id || score.outcome === 0 || score.outcome === 1);
    const inferred = agents.swarm !== null;
    const status: SpoolMarketStatus = scored ? "scored" : inferred ? "inferred" : "captured";
    const probs = score && typeof score.probabilities === "object" ? (score.probabilities as Record<string, unknown>) : {};
    return [
      {
        id: String(market.id ?? id),
        question: String(market.question ?? ""),
        midpoint: asNumber(market.midpoint),
        swarm: asNumber(probs.swarm) ?? agents.swarm,
        solo: asNumber(probs.solo) ?? agents.solo,
        baseline: asNumber(probs.matched_compute) ?? asNumber(baseline?.probability),
        outcome: asNumber(score?.outcome),
        status,
        histogram: agents.histogram,
      },
    ];
  });
  void metadata;
  const mode = typeof capture.mode === "string" ? capture.mode : null;
  return { id, mode, markets };
}

function mean(values: Array<number | null>): number | null {
  const present = values.filter((value): value is number => value !== null);
  if (!present.length) return null;
  return present.reduce((a, b) => a + b, 0) / present.length;
}

function summarize(runs: SpoolRun[]): SpoolEvalPayload["summary"] {
  const scored = runs.flatMap((run) => run.markets).filter((market) => market.status === "scored" && market.outcome !== null);
  const brierOf = (pick: (market: SpoolMarketRow) => number | null) =>
    mean(
      scored.map((market) => {
        const p = pick(market);
        return p === null || market.outcome === null ? null : (p - market.outcome) ** 2;
      }),
    );
  const brier: SpoolMetricMap = {
    swarm: brierOf((market) => market.swarm),
    solo: brierOf((market) => market.solo),
    matched_compute: brierOf((market) => market.baseline),
    polymarket: brierOf((market) => market.midpoint),
  };
  const ranked = (Object.entries(brier) as Array<[keyof SpoolMetricMap, number | null]>)
    .filter((entry): entry is [keyof SpoolMetricMap, number] => entry[1] !== null)
    .sort((a, b) => a[1] - b[1]);
  const resolved = scored.length;
  return {
    resolved,
    leader: ranked[0]?.[0] ?? null,
    sampleWarning:
      resolved === 0
        ? "No resolved markets yet."
        : resolved < SAMPLE_FLOOR
          ? `Sample is too small to mean anything. ${resolved} resolved market${resolved === 1 ? "" : "s"}.`
          : `${resolved} resolved markets.`,
    brier,
    runtime_s: { swarm: null, solo: null, matched_compute: null, polymarket: 0 },
    tokens: { swarm: null, solo: null, matched_compute: null, polymarket: 0 },
  };
}

function fillUsage(runs: SpoolRun[], root: string, summary: SpoolEvalPayload["summary"]) {
  const runtime: number[] = [];
  const tokens: number[] = [];
  const baseRuntime: number[] = [];
  const baseTokens: number[] = [];
  for (const run of runs) {
    const dir = run.id === "." ? root : join(root, run.id);
    const metadata = readJson(join(dir, "metadata.json")) ?? readJson(join(dir, "spool-run", "metadata.json"));
    const baseline = readJson(join(dir, "baseline.json"));
    const score = readJson(join(dir, "score.json"));
    const scoreRuntime = score && typeof score.runtime_s === "object" ? (score.runtime_s as Record<string, unknown>) : {};
    const scoreTokens = score && typeof score.tokens === "object" ? (score.tokens as Record<string, unknown>) : {};
    const clock = asNumber(scoreRuntime.swarm) ?? asNumber(metadata?.clock_s);
    const usage = metadata && typeof metadata.usage === "object" ? (metadata.usage as Record<string, unknown>) : {};
    const tokenCount =
      asNumber(scoreTokens.swarm) ??
      ((asNumber(usage.prompt_tokens) ?? 0) + (asNumber(usage.completion_tokens) ?? 0) || null);
    if (clock !== null) runtime.push(clock);
    if (tokenCount !== null) tokens.push(tokenCount);
    const bClock = asNumber(scoreRuntime.matched_compute) ?? asNumber(baseline?.runtime_s);
    const bTokens = asNumber(scoreTokens.matched_compute) ?? asNumber(baseline?.tokens);
    if (bClock !== null) baseRuntime.push(bClock);
    if (bTokens !== null) baseTokens.push(bTokens);
  }
  summary.runtime_s = {
    swarm: mean(runtime),
    solo: mean(runtime),
    matched_compute: mean(baseRuntime),
    polymarket: 0,
  };
  summary.tokens = {
    swarm: mean(tokens),
    solo: mean(tokens),
    matched_compute: mean(baseTokens),
    polymarket: 0,
  };
}

export function loadSpoolEval(
  env: Record<string, string | undefined> = process.env,
  runId?: string,
): SpoolEvalPayload {
  const raw = env.SPOOL_EVAL_DIR?.trim();
  if (!raw) return emptyPayload();
  let root: string;
  try {
    root = resolveSpoolEvalDir(raw);
  } catch (error) {
    return emptyPayload(error instanceof Error ? error.message : "SPOOL_EVAL_DIR is invalid");
  }
  if (runId) {
    if (!RUN_NAME.test(runId) || runId.includes("..")) {
      return emptyPayload("Run path is outside the evaluation directory", root);
    }
    const target = resolve(root, runId);
    const rel = relative(root, target);
    if (rel.startsWith("..") || isAbsolute(rel)) {
      return emptyPayload("Run path is outside the evaluation directory", root);
    }
  }
  if (!existsSync(root) || !statSync(root).isDirectory()) return emptyPayload(undefined, root);

  const runs: SpoolRun[] = [];
  if (existsSync(join(root, "capture.json"))) {
    const run = readRun(root, ".");
    if (run) runs.push(run);
  } else {
    for (const name of readdirSync(root).sort()) {
      if (!RUN_NAME.test(name)) continue;
      const dir = join(root, name);
      try {
        if (!statSync(dir).isDirectory()) continue;
      } catch {
        continue;
      }
      if (runId && name !== runId) continue;
      const run = readRun(dir, name);
      if (run) runs.push(run);
    }
  }
  if (!runs.length) return emptyPayload(undefined, root);
  const summary = summarize(runs);
  fillUsage(runs, root, summary);
  return { empty: false, job: readJob(root), runs, commands: SPOOL_EVAL_COMMANDS, summary };
}
