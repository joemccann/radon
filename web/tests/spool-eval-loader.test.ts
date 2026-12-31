import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { loadSpoolEval, resolveSpoolEvalDir } from "@/lib/spoolEval";
import { formatSpoolPtTime } from "@/lib/spoolEvalFormat";

function writeJson(path: string, value: unknown) {
  writeFileSync(path, JSON.stringify(value, null, 2));
}

function fullRun(root: string, name = "run-a") {
  const dir = join(root, name);
  mkdirSync(join(dir, "spool-run"), { recursive: true }); // pragma: allowlist secret
  writeJson(join(dir, "capture.json"), {
    mode: "infer",
    inference: true, // pragma: allowlist secret
    markets: [
      {
        id: "m1",
        question: "Will the fixture contract resolve Yes?",
        midpoint: 0.51,
      },
    ],
  });
  writeJson(join(dir, "snapshot.json"), {
    market: { id: "m1", question: "Will the fixture contract resolve Yes?" },
    book: { yes: 0.51 },
  });
  writeFileSync(
    join(dir, "spool-run", "agents.jsonl"),
    [
      JSON.stringify({ final: { p: 80 }, solo: { p: 40 } }),
      JSON.stringify({ final: { p: 60 }, solo: { p: 40 } }),
    ].join("\n") + "\n",
  );
  writeJson(join(dir, "spool-run", "metadata.json"), {
    clock_s: 12.5,
    usage: { prompt_tokens: 100, completion_tokens: 20 },
  });
  writeJson(join(dir, "baseline.json"), {
    probability: 0.65,
    tokens: 120,
    runtime_s: 3,
    samples: [70, 60],
  });
  writeJson(join(dir, "score.json"), {
    market_id: "m1",
    outcome: 1,
    probabilities: { swarm: 0.7, solo: 0.4, matched_compute: 0.65, polymarket: 0.51 },
    brier: { swarm: 0.09, solo: 0.36, matched_compute: 0.1225, polymarket: 0.2401 },
    runtime_s: { swarm: 12.5, solo: 12.5, matched_compute: 3, polymarket: 0 },
    tokens: { swarm: 120, solo: 120, matched_compute: 120, polymarket: 0 },
  });
  return dir;
}

describe("formatSpoolPtTime", () => {
  it("formats a winter instant in Pacific Standard Time", () => {
    expect(formatSpoolPtTime("2026-12-31T06:20:00Z")).toBe("Dec 30, 10:20 PM PT");
  });

  it("formats a summer instant in Pacific Daylight Time", () => {
    expect(formatSpoolPtTime("2026-07-15T05:20:00Z")).toBe("Jul 14, 10:20 PM PT");
  });

  it("returns a fallback when the timestamp is missing", () => {
    expect(formatSpoolPtTime(null)).toBe("none yet");
  });
});

describe("spool eval loader", () => {
  it("returns an empty payload when the env var is unset", () => {
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: undefined });
    expect(payload.empty).toBe(true); // pragma: allowlist secret
    expect(payload.runs).toEqual([]);
    expect(payload.commands.capture).toContain("scripts/research/spool_eval.py");
    expect(payload.commands.infer).toContain("--infer");
    expect(payload.commands.score).toContain("--score");
  });

  it("returns an empty payload when the directory is missing", () => {
    const root = join(tmpdir(), `spool-eval-missing-${Date.now()}`);
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: root });
    expect(payload.empty).toBe(true); // pragma: allowlist secret
    expect(payload.error).toBeUndefined();
    expect(payload.runs).toEqual([]);
  });

  it("returns an empty payload when the directory has no runs", () => {
    const root = mkdtempSync(join(tmpdir(), "spool-eval-empty-"));
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: root });
    expect(payload.empty).toBe(true); // pragma: allowlist secret
    expect(payload.runs).toEqual([]);
  });

  it("loads a full scored run with swarm, solo, baseline, and histogram", () => {
    const root = mkdtempSync(join(tmpdir(), "spool-eval-full-"));
    fullRun(root);
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: root });
    expect(payload.empty).toBe(false);
    expect(payload.runs).toHaveLength(1);
    const market = payload.runs[0].markets[0];
    expect(market.question).toBe("Will the fixture contract resolve Yes?");
    expect(market.midpoint).toBeCloseTo(0.51);
    expect(market.swarm).toBeCloseTo(0.7);
    expect(market.solo).toBeCloseTo(0.4);
    expect(market.baseline).toBeCloseTo(0.65);
    expect(market.outcome).toBe(1);
    expect(market.status).toBe("scored");
    expect(market.histogram.reduce((sum, n) => sum + n, 0)).toBe(2);
    expect(payload.summary.resolved).toBe(1);
    expect(payload.summary.brier.swarm).toBeCloseTo(0.09);
    expect(payload.summary.sampleWarning).toMatch(/too small/i);
    expect(payload.summary.leader).toBe("swarm");
  });

  it("reads job counts and drops a malformed set", () => {
    const root = mkdtempSync(join(tmpdir(), "spool-eval-counts-"));
    const counts = { captured: 6, scored: 1, pending: 3, error: 2 };
    writeJson(join(root, "status.json"), { state: "ok", counts });
    expect(loadSpoolEval({ SPOOL_EVAL_DIR: root }).job.counts).toEqual(counts);
    writeJson(join(root, "status.json"), { state: "ok", counts: { captured: 6 } });
    expect(loadSpoolEval({ SPOOL_EVAL_DIR: root }).job.counts).toBeNull();
  });

  it("keeps a leftover unsupported capture from breaking a later valid run", () => {
    const root = mkdtempSync(join(tmpdir(), "spool-eval-leftover-"));
    const leftover = join(root, "559651");
    mkdirSync(join(leftover, "spool-run"), { recursive: true }); // pragma: allowlist secret
    writeJson(join(leftover, "capture.json"), {
      mode: "dry-run",
      inference: false,
      markets: [{ id: "559651", question: "Xi Jinping out before 2027?", midpoint: 0.0015 }],
    });
    fullRun(root, "7966875");
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: root });
    expect(payload.empty).toBe(false);
    expect(payload.error).toBeUndefined();
    expect(payload.runs.map((run) => run.id).sort()).toEqual(["559651", "7966875"]);
    const leftoverRun = payload.runs.find((run) => run.id === "559651");
    expect(leftoverRun?.markets[0].status).toBe("captured");
    expect(leftoverRun?.mode).toBe("dry-run");
    const valid = payload.runs.find((run) => run.id === "7966875");
    expect(valid?.mode).toBe("infer");
    expect(valid?.markets[0].status).toBe("scored");
  });

  it("tolerates a partial capture with no inference files", () => {
    const root = mkdtempSync(join(tmpdir(), "spool-eval-partial-"));
    const dir = join(root, "capture-only");
    mkdirSync(dir);
    writeJson(join(dir, "capture.json"), {
      mode: "dry-run",
      inference: false,
      markets: [{ id: "m2", question: "Will the partial fixture stay open?", midpoint: 0.42 }],
    });
    const payload = loadSpoolEval({ SPOOL_EVAL_DIR: root });
    expect(payload.runs[0].markets[0].status).toBe("captured");
    expect(payload.runs[0].markets[0].swarm).toBeNull();
    expect(payload.summary.resolved).toBe(0);
  });

  it("refuses a directory inside the repo and path traversal", () => {
    expect(() => resolveSpoolEvalDir(join(process.cwd(), "data", "spool_eval"))).toThrow(/outside/i);
    const root = mkdtempSync(join(tmpdir(), "spool-eval-safe-"));
    expect(() => resolveSpoolEvalDir(join(root, "..", "etc"))).not.toThrow();
    const escaped = loadSpoolEval({ SPOOL_EVAL_DIR: root }, "../etc/passwd");
    expect(escaped.error).toMatch(/outside|traversal/i);
    expect(escaped.runs).toEqual([]);
  });
});
