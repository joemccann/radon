"use client";

import { useMemo, useState } from "react";
import { TrendingUp } from "lucide-react";
import BrushMinimap from "./BrushMinimap";
import CriHistoryChart, { type ChartSeries, type ReferenceLevel } from "./CriHistoryChart";
import FreshnessRail from "./FreshnessRail";
import InfoTooltip from "./InfoTooltip";
import MetricCell from "./mobile/MetricCell";
import SectionEmptyState from "./SectionEmptyState";
import SpectralLoader from "./SpectralLoader";
import { RegimeStrip, RegimeStripCell } from "./RegimeStrip";
import { chartSeriesColor } from "@/lib/chartSystem";
import { formatMonthTick, formatSourceDate, MARGIN_RANGE_PRESETS, marginPresetRange, type MarginRangeSlug } from "@/lib/marginDebt";
import {
  CROSSING_LABEL,
  formatHorizon,
  formatRoc,
  monthEnd,
  ROC_HORIZONS,
  ZONE_LABEL,
  type MarginRocData,
  type MarginRocPoint,
} from "@/lib/marginRoc";
import { MARGIN_DEBT_REFRESH } from "@/lib/refreshSchedule";
import { useMarginRoc } from "@/lib/useMarginRoc";
import { useViewport } from "@/lib/useViewport";

const TOOLTIP =
  "FINRA debit balances in customers' securities margin accounts, month-end, compared with the month 15 months earlier. A month that falls below 48% is marked Crossed below 48%. A month that rises above -21% is marked Crossed above -21%. Above 48% is excessive speculation. At or below -21% is oversold. FINRA revises the file, so a later release can move a reading. The threshold reading follows Finom Group.";

const FOOTNOTE =
  "Source: FINRA margin statistics. NYSE member-firm balances from 1959 are included when both months of the window share that source. A window that crosses January 1997 is left blank. S&P 500 averages use month-end closes from January 1985. Idea: Finom Group.";

const REFERENCE_LEVELS: ReferenceLevel[] = [
  { value: 48, label: "Excessive speculation", color: "var(--warning)" },
  { value: -21, label: "Oversold", color: "var(--text-secondary)" },
];

interface ChartRow {
  date: string;
  roc: number | null;
  spx: number | null;
}

function chartRows(series: readonly MarginRocPoint[]): ChartRow[] {
  return series.map((point) => ({
    date: monthEnd(point.date) ?? point.date,
    roc: point.roc15_pct,
    spx: point.spx_close,
  }));
}

export default function MarginRocPanel() {
  const { data, loading, syncing } = useMarginRoc();
  const { isMobile, hasMounted } = useViewport();
  const compact = hasMounted && isMobile;
  const [activeRange, setActiveRange] = useState<MarginRangeSlug | "custom">("all");
  const [customRange, setCustomRange] = useState<[number, number] | null>(null);

  const series = data?.series ?? [];
  const total = series.length;
  const chartRange = useMemo<[number, number]>(() => {
    if (total < 2) return [0, Math.max(total - 1, 0)];
    if (activeRange === "custom" && customRange) {
      const max = total - 1;
      const end = Math.min(customRange[1], max);
      const start = Math.max(0, Math.min(customRange[0], end));
      return [start, end];
    }
    return marginPresetRange(activeRange === "custom" ? "all" : activeRange, total);
  }, [activeRange, customRange, total]);

  if ((loading || syncing) && !data) {
    return <SpectralLoader label="Loading margin debt 15-month rate of change" />;
  }

  if (!data || data.missing || !data.current || series.length === 0) {
    return (
      <SectionEmptyState
        icon={TrendingUp}
        headline="No margin debt series yet"
        secondary="The margin-debt refresh timer loads FINRA debit balances. This rate of change is computed from that series."
      />
    );
  }

  return (
    <MarginRocBody
      data={data}
      compact={compact}
      activeRange={activeRange}
      chartRange={chartRange}
      onPreset={(slug) => {
        setCustomRange(null);
        setActiveRange(slug);
      }}
      onBrush={(range) => setCustomRange(range)}
      onCustom={() => setActiveRange("custom")}
    />
  );
}

function MarginRocBody({
  data,
  compact,
  activeRange,
  chartRange,
  onPreset,
  onBrush,
  onCustom,
}: {
  data: MarginRocData;
  compact: boolean;
  activeRange: MarginRangeSlug | "custom";
  chartRange: [number, number];
  onPreset: (slug: MarginRangeSlug) => void;
  onBrush: (range: [number, number]) => void;
  onCustom: () => void;
}) {
  const series = data.series;
  const total = series.length;
  const current = data.current!;
  const rows = chartRows(series);
  const [start, end] = chartRange;
  const slice = rows.slice(start, end + 1);
  const hasSpx = series.some((point) => point.spx_close != null && Number.isFinite(point.spx_close));
  const rocSeries: ChartSeries<ChartRow> = {
    key: "roc",
    label: "15-MONTH RATE OF CHANGE",
    color: chartSeriesColor("primary"),
    axis: "left",
    scaleType: "linear",
    format: (value: number) => formatRoc(value),
  };
  const spxSeries: ChartSeries<ChartRow> = {
    key: "spx",
    label: "S&P 500",
    color: chartSeriesColor("comparison"),
    axis: "right",
    scaleType: "log",
    format: (value: number) => value.toFixed(0),
  };
  const recent = [...data.crossings].reverse().slice(0, 8);
  const zone = current.zone_label ?? "Between the lines";

  return (
    <>
      <div className="section">
        <div className="section-header">
          <div className="section-title">
            <TrendingUp size={14} />
            Margin debt 15-month rate of change
            <InfoTooltip text={TOOLTIP} />
          </div>
        </div>

        {compact ? (
          <div className="m-regime-grid2x2" data-testid="margin-roc-mobile-grid">
            <MetricCell label="ROC 15M" value={formatRoc(current.roc15_pct)} />
            <MetricCell label="ZONE" value={zone} />
            <MetricCell label="MONTH" value={current.date} />
            <MetricCell label="LAST CROSSING" value={recent[0]?.label ?? "---"} />
          </div>
        ) : (
          <RegimeStrip>
            <RegimeStripCell
              testId="margin-roc-strip-roc"
              label="ROC 15M"
              value={<span data-testid="margin-roc-value">{formatRoc(current.roc15_pct)}</span>}
              sub={
                <>
                  <span data-testid="margin-roc-strip-month">{current.date}</span>
                  {" "}
                  <span data-testid="margin-roc-strip-source">{formatSourceDate(data.source_last_modified)}</span>
                </>
              }
            />
            <RegimeStripCell testId="margin-roc-strip-zone" label="ZONE" value={zone} />
            <RegimeStripCell
              testId="margin-roc-strip-crossing"
              label="LAST CROSSING"
              value={recent[0]?.label ?? "---"}
              sub={recent[0]?.date ?? ""}
            />
          </RegimeStrip>
        )}

        <FreshnessRail
          schedule={MARGIN_DEBT_REFRESH}
          asOf={data.as_of}
          testId="margin-roc-freshness-rail"
          asOfTestId="margin-roc-strip-asof"
          model="release"
        />
        {data.stale ? (
          <p className="section-footnote" data-testid="margin-roc-stale">
            The latest month in the FINRA file is {data.published_through}. A month is usually in the file by the 21st of the next month.
          </p>
        ) : null}
      </div>

      <div className="breadth-history-block" data-testid="margin-roc-chart-section">
        <nav className="history-range-chips" aria-label="Margin rate of change range" data-testid="margin-roc-range-chips">
          {MARGIN_RANGE_PRESETS.filter((preset) => preset.months <= total || preset.slug === "all").map((preset) => (
            <button
              key={preset.slug}
              type="button"
              className={`history-range-chip${activeRange === preset.slug ? " is-active" : ""}`}
              aria-pressed={activeRange === preset.slug}
              onClick={() => onPreset(preset.slug)}
            >
              {preset.label}
            </button>
          ))}
          {activeRange === "custom" ? (
            <span className="history-range-chip is-active history-range-chip-custom" aria-label="Custom range from brush selection">
              Custom
            </span>
          ) : null}
        </nav>
        <CriHistoryChart
          history={slice}
          series={hasSpx ? [rocSeries, spxSeries] : [rocSeries]}
          title="MARGIN DEBT 15-MONTH RATE OF CHANGE"
          xTickFormat={formatMonthTick}
          xTickMinSpacing={72}
          maxGapMs={40 * 24 * 60 * 60 * 1000}
          referenceLevels={REFERENCE_LEVELS}
        />
        {total >= 2 ? (
          <BrushMinimap
            values={series.map((point) => point.roc15_pct)}
            range={chartRange}
            onRangeChange={onBrush}
            onCustom={onCustom}
            testIdPrefix="margin-roc-brush"
            ariaLabel="Margin rate of change range brush"
          />
        ) : null}
        <div className="section-footnote">{FOOTNOTE}</div>
      </div>

      <div className="section" data-testid="margin-roc-crossings">
        <div className="section-header">
          <div className="section-title">Crossings</div>
        </div>
        {recent.length === 0 ? (
          <p className="section-footnote">No crossing in this series.</p>
        ) : (
          <ul className="section-footnote" data-testid="margin-roc-crossing-list">
            {recent.map((item) => (
              <li key={`${item.date}-${item.kind}`}>
                {item.date} {item.label} {formatRoc(item.roc15_pct)}
              </li>
            ))}
          </ul>
        )}
        {data.crossings.length > recent.length ? (
          <p className="section-footnote" data-testid="margin-roc-crossing-count">
            Showing {recent.length} of {data.crossings.length}
          </p>
        ) : null}
      </div>

      <ForwardReturns data={data} />
    </>
  );
}

function ForwardReturns({ data }: { data: MarginRocData }) {
  const stats = data.forward_returns;
  if (!stats) {
    return (
      <p className="section-footnote" data-testid="margin-roc-forward-missing">
        S&P 500 month-end closes are not on this series, so the horizon averages are omitted.
      </p>
    );
  }
  const sides = [stats.below_48, stats.above_neg21];
  return (
    <div className="section" data-testid="margin-roc-forward">
      <div className="section-header">
        <div className="section-title">S&P 500 change after crossings</div>
      </div>
      {sides.map((side) => (
        <div key={side.label} data-testid={`margin-roc-forward-${side.label === CROSSING_LABEL.below_48 ? "below" : "above"}`}>
          <p className="section-footnote">{side.label}</p>
          <div className="m-regime-grid2x2">
            {ROC_HORIZONS.map((months) => {
              const cell = side.horizons[String(months)];
              return (
                <MetricCell
                  key={months}
                  label={`${months} MO`}
                  value={`${formatHorizon(cell?.avg_pct)} n=${cell?.n ?? 0}`}
                />
              );
            })}
          </div>
        </div>
      ))}
      <p className="section-footnote">
        Average percent change in the month-end close, from {stats.spx_close_from}. A horizon with no close is left out.
      </p>
    </div>
  );
}

export { ZONE_LABEL };
