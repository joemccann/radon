"use client";

import { useEffect, useMemo, useState } from "react";
import ChartPanel from "@/components/charts/ChartPanel";
import InfoTooltip from "@/components/InfoTooltip";
import SortTh from "@/components/SortTh";
import { chartSeriesFallback } from "@/lib/chartSystem";
import type { SpoolEvalPayload, SpoolMarketRow } from "@/lib/spoolEval";
import { formatSpoolPtTime } from "@/lib/spoolEvalFormat";
import { useSort } from "@/lib/useSort";
import styles from "./SpoolEvalPanel.module.css";

const HELP = {
  question: "The Polymarket contract question captured for this run.",
  midpoint: "Polymarket YES midpoint at capture, already on a 0 to 1 scale.",
  swarm: "Average of Spool swarm YES votes after converting 0-100 percentages to 0-1.",
  solo: "Average of Spool solo review votes, the same agents answering without peer messages.",
  baseline: "Matched-compute baseline: one model sampled until it spends the swarm token budget.",
  outcome: "Resolved result. 1 means Yes, 0 means No. Blank until the host job scores the market.",
  status: "captured means odds only. inferred means Spool votes exist. scored means a resolved outcome and Brier scores exist.",
  mode: "dry-run means capture only. infer means the scheduled or manual job ran Spool inference.",
  brier: "Brier score is the squared gap between a probability and the outcome. Lower is better. A perfect call scores 0.",
  counts: "Every saved market is scored, pending settlement, or in error. Errors include markets that settled without a usable forecast. They are missing from the Brier comparison.",
  runtime: "Wall-clock seconds for that method on the scored runs.",
  tokens: "Prompt plus completion tokens used by that method.",
  spread: "Vote spread counts swarm YES votes in ten bands from 0 to 100. A tight pile means agents agreed. A wide spread means they did not.",
  leader: "Who is winning so far is the method with the lowest mean Brier score on resolved markets.",
};

function pct(value: number | null): string {
  if (value === null) return "---";
  return `${(value * 100).toFixed(1)}%`;
}

function num(value: number | null, digits = 3): string {
  if (value === null) return "---";
  return value.toFixed(digits);
}

const SLATE = chartSeriesFallback("comparison");
const BRIER_SERIES = [
  ["Swarm", "swarm", chartSeriesFallback("primary")], // pragma: allowlist secret
  ["Solo review", "solo", SLATE],
  ["Matched compute", "matched_compute", `color-mix(in srgb, ${SLATE} 78%, #e2e8f0)`],
  ["Polymarket", "polymarket", `color-mix(in srgb, ${SLATE} 52%, #e2e8f0)`],
] as const;

function labelFor(leader: SpoolEvalPayload["summary"]["leader"]): string {
  if (leader === "swarm") return "Swarm";
  if (leader === "solo") return "Solo review";
  if (leader === "matched_compute") return "Matched-compute baseline";
  if (leader === "polymarket") return "Polymarket midpoint";
  return "No scored method yet";
}

export default function SpoolEvalPanel({ payload: initial }: { payload?: SpoolEvalPayload }) {
  const [payload, setPayload] = useState<SpoolEvalPayload | null>(initial ?? null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (initial) return;
    let cancelled = false;
    fetch("/api/research/spool", { cache: "no-store" })
      .then(async (response) => {
        if (!response.ok) throw new Error("Spool results could not be read");
        return response.json() as Promise<SpoolEvalPayload>;
      })
      .then((data) => {
        if (!cancelled) setPayload(data);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Spool results could not be read");
      });
    return () => {
      cancelled = true; // pragma: allowlist secret
    };
  }, [initial]);

  const rows = useMemo(
    () => (payload?.runs ?? []).flatMap((run) => run.markets.map((market) => ({ ...market, runId: run.id, mode: run.mode }))),
    [payload],
  );
  const sort = useSort(rows, (row, key) => {
    if (key === "question") return row.question;
    if (key === "status") return row.status;
    if (key === "mode") return row.mode;
    return row[key as keyof SpoolMarketRow] as number | null;
  });
  const sorted = sort.sorted;

  if (error) {
    return (
      <div className={styles.page} data-testid="spool-eval">
        <p className={styles.note}>{error}</p>
      </div>
    );
  }
  if (!payload) {
    return (
      <div className={styles.page} data-testid="spool-eval">
        <p className={styles.note}>Reading saved Spool runs.</p>
      </div>
    );
  }

  const brier = payload.summary.brier;
  const maxBrier = Math.max(0.01, ...[brier.swarm, brier.solo, brier.matched_compute, brier.polymarket].filter((v): v is number => v !== null));

  return (
    <div className={styles.page} data-testid="spool-eval">
      <section className={styles.intro}>
        <h2>What this is</h2>
        <p>
          Spool is a separate research swarm. Each agent reads one Polymarket snapshot and returns a YES probability.
          This page is an offline experiment. It is not wired into trading, sizing, or the model gateway.
        </p>
        <p>
          The host job captures candidate stock contracts, runs Spool with 16 agents, runs a matched-compute baseline,
          checks Polymarket for resolutions, and scores the results. A Brier score is the squared miss between a
          probability and the resolved outcome. Lower is better.
        </p>
        <p>
          The matched-compute baseline matters because an untrained vote swarm can look better than one model until both
          spend the same tokens. The s3 paper, arXiv 2611.08615, reports that independent-vote swarms often lose that
          edge once compute is matched.
        </p>
        <p>
          Vote spread is the histogram of swarm YES votes. A narrow pile means the agents agreed. A wide spread means
          the average hides disagreement.
        </p>
      </section>

      <p className={styles.health} data-testid="spool-eval-health">
        Last run {formatSpoolPtTime(payload.job.lastRunAt)}. Next run {formatSpoolPtTime(payload.job.nextRunAt, "not scheduled on this host")}.
        Job state {payload.job.state}
        {payload.job.error ? `. ${payload.job.error}` : "."}
        <InfoTooltip text="Last run, next scheduled run, and job health come from status.json written by the host job." />
      </p>

      {payload.job.counts ? (
        <p className={styles.health} data-testid="spool-eval-counts">
          Captured {payload.job.counts.captured}. Scored {payload.job.counts.scored}. Pending {payload.job.counts.pending}.
          Errors {payload.job.counts.error}.
          <InfoTooltip text={HELP.counts} />
        </p>
      ) : null}

      {payload.empty ? (
        <section className={styles.empty} data-testid="spool-eval-empty">
          <h2>No Spool runs on disk yet</h2>
          <p>Runs are automatic on the app host. This page fills in after the scheduled job writes a capture.</p>
        </section>
      ) : (
        <>
          {payload.summary.leader ? (
            <p className={styles.leader} data-testid="spool-eval-leader">
              {labelFor(payload.summary.leader)} is winning so far on {payload.summary.resolved} resolved market
              {payload.summary.resolved === 1 ? "" : "s"}.
              <InfoTooltip text={HELP.leader} />
            </p>
          ) : null}
          {payload.summary.resolved < 10 ? (
            <p className={styles.warn} data-testid="spool-eval-sample">
              {payload.summary.sampleWarning}
            </p>
          ) : null}

            <ChartPanel family="distribution-bar" title="Brier scores" dataTestId="spool-eval-brier" className={styles.chartScope}>
            <div className={styles.bars}>
              {BRIER_SERIES.map(([label, key, color]) => {
                const value = brier[key];
                return (
                <div key={label} className={styles.barRow}>
                  <span>
                    {label}
                    <InfoTooltip text={HELP.brier} />
                  </span>
                  <span className={styles.track}>
                    <span
                      className={styles.fill}
                      data-series={key}
                      style={{
                        width: `${value === null ? 0 : (value / maxBrier) * 100}%`,
                        background: color,
                      }}
                    />
                  </span>
                  <span className={styles.mono}>{num(value)}</span>
                </div>
                );
              })}
            </div>
            <p className={styles.note}>
              Runtime seconds: swarm {num(payload.summary.runtime_s.swarm, 1)}, baseline{" "}
              {num(payload.summary.runtime_s.matched_compute, 1)}.
              <InfoTooltip text={HELP.runtime} /> Tokens: swarm {num(payload.summary.tokens.swarm, 0)}, baseline{" "}
              {num(payload.summary.tokens.matched_compute, 0)}.
              <InfoTooltip text={HELP.tokens} />
            </p>
          </ChartPanel>

          <div className={styles.tableWrap}>
            <table data-testid="spool-eval-table">
              <thead>
                <tr>
                  <SortTh label="Question" sortKey="question" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.question} />
                  <SortTh label="Midpoint" sortKey="midpoint" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.midpoint} />
                  <SortTh label="Swarm" sortKey="swarm" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.swarm} />
                  <SortTh label="Solo" sortKey="solo" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.solo} />
                  <SortTh label="Baseline" sortKey="baseline" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.baseline} />
                  <SortTh label="Outcome" sortKey="outcome" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.outcome} />
                  <SortTh label="Status" sortKey="status" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.status} />
                  <SortTh label="Mode" sortKey="mode" activeKey={sort.sort.key} direction={sort.sort.direction} onToggle={sort.toggle} helpText={HELP.mode} />
                </tr>
              </thead>
              <tbody>
                {sorted.map((row) => (
                  <tr key={`${row.runId}-${row.id}`}>
                    <td>{row.question}</td>
                    <td className={styles.mono}>{pct(row.midpoint)}</td>
                    <td className={styles.mono}>{pct(row.swarm)}</td>
                    <td className={styles.mono}>{pct(row.solo)}</td>
                    <td className={styles.mono}>{pct(row.baseline)}</td>
                    <td className={styles.mono}>{row.outcome === null ? "---" : row.outcome === 1 ? "Yes" : "No"}</td>
                    <td>{row.status}</td>
                    <td>{row.mode ?? "---"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {rows[0] ? (
            <ChartPanel family="distribution-bar" title="Vote spread" dataTestId="spool-eval-histogram" className={styles.chartScope}>
              <div className={styles.hist}>
                {rows[0].histogram.map((count, index) => (
                  <div key={index} className={styles.histCol}>
                    <span
                      className={styles.histBar}
                      style={{
                        height: `${Math.max(4, count * 18)}px`,
                        background: chartSeriesFallback("primary"), // pragma: allowlist secret
                      }}
                    />
                    <span className={styles.tick}>{index * 10}</span>
                  </div>
                ))}
              </div>
              <p className={styles.note}>
                Swarm YES votes by band.
                <InfoTooltip text={HELP.spread} />
              </p>
            </ChartPanel>
          ) : null}
        </>
      )}
    </div>
  );
}
