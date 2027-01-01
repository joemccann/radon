/** @vitest-environment jsdom */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import SpoolEvalPanel from "@/components/research/SpoolEvalPanel";
import type { SpoolEvalPayload } from "@/lib/spoolEval";

const commands = {
  capture: "python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --discover",
  infer: "python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --snapshot /var/lib/radon-eval/spool/snapshot.json --infer --spool-dir \"$SPOOL_DIR\"",
  score: "python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --score --outcomes /var/lib/radon-eval/outcomes.json",
};

const job = {
  lastRunAt: "2026-12-31T06:20:00Z",
  nextRunAt: "2027-01-01T06:20:00Z",
  state: "ok",
  error: null,
  counts: { captured: 6, scored: 1, pending: 3, error: 2 },
};

const empty: SpoolEvalPayload = {
  empty: true, // pragma: allowlist secret
  job: { lastRunAt: null, nextRunAt: "2027-01-01T06:20:00Z", state: "waiting", error: null, counts: null },
  runs: [],
  commands,
  summary: {
    resolved: 0,
    leader: null,
    sampleWarning: "No resolved markets yet.",
    brier: { swarm: null, solo: null, matched_compute: null, polymarket: null },
    runtime_s: { swarm: null, solo: null, matched_compute: null, polymarket: null },
    tokens: { swarm: null, solo: null, matched_compute: null, polymarket: null },
  },
};

const full: SpoolEvalPayload = {
  empty: false,
  job,
  commands,
  runs: [
    {
      id: "run-a",
      mode: "infer",
      markets: [
        {
          id: "m1",
          question: "Will the fixture contract resolve Yes?",
          midpoint: 0.51,
          swarm: 0.7,
          solo: 0.4,
          baseline: 0.65,
          outcome: 1,
          status: "scored",
          histogram: [0, 0, 0, 0, 0, 0, 1, 0, 1, 0],
        },
      ],
    },
  ],
  summary: {
    resolved: 1,
    leader: "swarm",
    sampleWarning: "Sample is too small to mean anything. 1 resolved market.",
    brier: { swarm: 0.09, solo: 0.36, matched_compute: 0.1225, polymarket: 0.2401 },
    runtime_s: { swarm: 12.5, solo: 12.5, matched_compute: 3, polymarket: 0 },
    tokens: { swarm: 120, solo: 120, matched_compute: 120, polymarket: 0 },
  },
};

const partial: SpoolEvalPayload = {
  ...empty,
  empty: false,
  runs: [
    {
      id: "capture-only",
      mode: "dry-run",
      markets: [
        {
          id: "m2",
          question: "Will the partial fixture stay open?",
          midpoint: 0.42,
          swarm: null,
          solo: null,
          baseline: null,
          outcome: null,
          status: "captured",
          histogram: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        },
      ],
    },
  ],
};

describe("SpoolEvalPanel", () => {
  it("shows capture, infer, and score commands when empty", () => {
    render(<SpoolEvalPanel payload={empty} />);
    expect(screen.getByTestId("spool-eval")).toBeTruthy();
    expect(screen.getByText(/What this is/i)).toBeTruthy();
    expect(screen.getByText(/automatic/i)).toBeTruthy();
    expect(screen.queryByText(commands.capture)).toBeNull();
  });

  it("renders scored market metrics, histogram, and Brier summary", () => {
    render(<SpoolEvalPanel payload={full} />);
    expect(screen.getByText("Will the fixture contract resolve Yes?")).toBeTruthy();
    expect(screen.getByText("scored")).toBeTruthy();
    expect(screen.getByText("infer")).toBeTruthy();
    expect(screen.getByTestId("spool-eval-histogram")).toBeTruthy();
    expect(screen.getByTestId("spool-eval-brier")).toBeTruthy();
    expect(screen.getByTestId("spool-eval-leader").textContent).toMatch(/Swarm is winning/);
    expect(screen.getByText(/too small/i)).toBeTruthy();
    expect(screen.getByTestId("spool-eval-health").textContent).toContain("Dec 30, 10:20 PM PT");
    expect(screen.getByTestId("spool-eval-health").textContent).toContain("Dec 31, 10:20 PM PT");
    expect(screen.getByTestId("spool-eval-health").textContent).not.toContain("2026-12-31T06:20:00Z");
    expect(screen.getAllByLabelText("More information").length).toBeGreaterThan(5);
    const fills = screen.getByTestId("spool-eval-brier").querySelectorAll("[data-series]");
    const colors = Object.fromEntries(
      [...fills].map((node) => [node.getAttribute("data-series"), (node as HTMLElement).style.background]),
    );
    expect(colors.swarm).toBe("rgb(5, 173, 152)");
    expect(colors.solo.replace(/\s/g, "")).toBe("rgba(148,163,184,0.72)");
    expect(colors.matched_compute).not.toBe(colors.solo);
    expect(colors.polymarket).not.toBe(colors.solo);
    expect(colors.polymarket).not.toBe(colors.matched_compute);
    expect(Object.values(colors).join(" ")).not.toMatch(/#F5A623|warning/i);
    expect(screen.getByTestId("spool-eval-sample").className).toMatch(/warn/);
  });

  it("reports saved-market counts before the Brier leader", () => {
    render(<SpoolEvalPanel payload={full} />);
    const counts = screen.getByTestId("spool-eval-counts");
    expect(counts.textContent).toMatch(/Captured 6\. Scored 1\. Pending 3\.\s*Errors 2\./);
    const leader = screen.getByTestId("spool-eval-leader");
    expect(counts.compareDocumentPosition(leader) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("names no leader before any market resolves", () => {
    render(<SpoolEvalPanel payload={partial} />);
    expect(screen.queryByTestId("spool-eval-leader")).toBeNull();
    expect(screen.getByTestId("spool-eval-sample").textContent).toBe("No resolved markets yet.");
  });

  it("keeps the page root visible when the results request fails", async () => {
    const original = globalThis.fetch;
    globalThis.fetch = (async () => new Response("no", { status: 503 })) as typeof fetch;
    try {
      render(<SpoolEvalPanel />);
      expect(await screen.findByTestId("spool-eval")).toBeTruthy();
      expect(screen.getByText(/could not be read/i)).toBeTruthy();
    } finally {
      globalThis.fetch = original;
    }
  });

  it("renders a captured market without inventing inference results", () => {
    render(<SpoolEvalPanel payload={partial} />);
    expect(screen.getByText("Will the partial fixture stay open?")).toBeTruthy();
    expect(screen.getByText("captured")).toBeTruthy();
    expect(screen.getByText("dry-run")).toBeTruthy();
    expect(screen.queryByText("scored")).toBeNull();
  });
});
