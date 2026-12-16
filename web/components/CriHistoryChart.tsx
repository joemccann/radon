"use client";

import { useRef, useEffect, useMemo, useState } from "react";
import * as d3 from "d3";
import ChartPanel from "./charts/ChartPanel";
import { buildChartXAxisTickIndices, buildTimeXAxisTickValues, chartXAxisTickAnchor } from "@/lib/chartXAxis";

export interface CriHistoryEntry {
  date: string;
  vix: number;
  vvix: number;
  spy: number;
  cor1m?: number;
  realized_vol?: number | null;
  spx_vs_ma_pct: number;
  vix_5d_roc: number;
}

// The chart was originally CRI-only. The internals are key-driven via d3
// and never reference CRI-specific fields, so we expose it as a generic
// time-series chart over any `{ date: string }` entry. The CRI usage in
// RegimePanel keeps inferring `T = CriHistoryEntry` with zero code change;
// VcgPanel now drives the same component with `T = VcgHistoryEntry`.
export interface ChartSeries<T = CriHistoryEntry> {
  key: keyof T;
  label: string;
  color: string;
  axis: "left" | "right";
  format?: (v: number) => string;
  /** Compact tick labels when tooltip values include units. */
  axisFormat?: (v: number) => string;
  /** Y-scale for this series; log domains clamp to the smallest positive value. */
  scaleType?: "log" | "linear";
  /** Sparse periodic measurements can retain a zero-based bar representation. */
  renderAs?: "line" | "bar" | "points";
  /** Fixed numeric bounds for bounded indicators such as raw StochRSI. */
  yDomain?: [number, number];
  /** Keep connected lines clear while preserving observations isolated by gaps. */
  pointMarkers?: "all" | "isolated";
}

interface TooltipState<T> {
  visible: boolean;
  x: number;
  y: number;
  d: T | null;
}

export interface ReferenceLevel {
  value: number;
  label: string;
  color?: string;
}

export interface ReferenceBand {
  from: number;
  to: number;
  label: string;
  color?: string;
  /** Which y-scale the band belongs to; its bounds fold into that scale's domain. */
  axis: "left" | "right";
}

interface CriHistoryChartProps<T extends { date: string }> {
  history: T[];
  series: [ChartSeries<T>, ChartSeries<T>?];
  title: string;
  /** Plot both series on ONE y-scale (built from the union of their values
   *  and any reference levels) — for an indicator and its moving average. */
  sharedAxis?: boolean;
  /** Dashed horizontal guide lines on the left scale (e.g. signal zones);
   *  their values are folded into the scale domain so they are always visible. */
  referenceLevels?: ReferenceLevel[];
  /** Shaded horizontal zones (e.g. the MA RATIO 0.25-0.5 signal zone), each
   *  drawn on the scale of its declared axis and folded into that domain. */
  referenceBands?: ReferenceBand[];
  /** Override for today's live values — keys match the entry type fields */
  liveValues?: Partial<Record<keyof T, number>>;
  /** X-axis tick label override; defaults to "%b %-d" (e.g. "Mar 5"). */
  xTickFormat?: (d: Date) => string;
  /** Minimum rendered distance between x-axis labels. Increase for long labels. */
  xTickMinSpacing?: number;
  /** Do not connect observations separated by a known collection gap. */
  maxGapMs?: number;
  /** "time" spaces rows by elapsed calendar time; "session" spaces each row
   *  one slot apart, so weekends and holidays take no width. */
  xAxis?: "time" | "session";
}

const MARGIN = { top: 20, right: 56, bottom: 44, left: 48 };
const HEIGHT = 440;

/** Picture key for the d3 effect. Parents hand a new `series` array on every
 * price tick; object identity is not a data change. */
function chartDrawKey<T extends { date: string }>(input: {
  chartData: T[];
  width: number;
  series: ReadonlyArray<ChartSeries<T> | undefined>;
  xAxis: "time" | "session";
  sharedAxis: boolean;
  maxGapMs?: number;
  xTickMinSpacing?: number;
  xTickFormat?: (date: Date) => string;
  referenceLevels?: ReferenceLevel[];
  referenceBands?: ReferenceBand[];
  live: boolean;
}): string {
  const chunks: string[] = [
    String(input.width),
    input.xAxis,
    input.sharedAxis ? "1" : "0",
    String(input.maxGapMs ?? ""),
    String(input.xTickMinSpacing ?? ""),
    input.live ? "1" : "0",
    String(input.chartData.length),
  ];
  for (const item of input.series) {
    if (!item) {
      chunks.push("-");
      continue;
    }
    let sample = "";
    let axisSample = "";
    for (const row of input.chartData) {
      const value = row[item.key] as unknown;
      if (typeof value === "number" && Number.isFinite(value)) {
        sample = item.format ? item.format(value) : "";
        axisSample = item.axisFormat ? item.axisFormat(value) : "";
        break;
      }
    }
    chunks.push(
      String(item.key),
      item.label,
      item.color,
      item.axis,
      item.scaleType ?? "",
      item.renderAs ?? "",
      item.pointMarkers ?? "",
      item.yDomain ? `${item.yDomain[0]},${item.yDomain[1]}` : "",
      sample,
      axisSample,
    );
  }
  for (const row of input.chartData) {
    chunks.push(row.date);
    if (input.xTickFormat) chunks.push(input.xTickFormat(new Date(row.date)));
    for (const item of input.series) {
      if (!item) continue;
      const value = row[item.key] as unknown;
      chunks.push(typeof value === "number" && Number.isFinite(value) ? String(value) : "");
    }
  }
  for (const level of input.referenceLevels ?? []) {
    chunks.push(String(level.value), level.label, level.color ?? "");
  }
  for (const band of input.referenceBands ?? []) {
    chunks.push(String(band.from), String(band.to), band.label, band.color ?? "", band.axis);
  }
  return chunks.join("\u001f");
}
const CHART_GRID = "var(--chart-grid, var(--border-dim))";
const CHART_AXIS = "var(--chart-axis, var(--border-dim))";
const CHART_AXIS_MUTED = "var(--chart-axis-muted, var(--text-secondary))";
const CHART_SURFACE = "var(--chart-surface, var(--bg-panel))";

function defaultFormat(v: number): string {
  return v.toFixed(2);
}

export default function CriHistoryChart<T extends { date: string }>({
  history,
  series,
  title,
  liveValues,
  xTickFormat,
  xTickMinSpacing,
  maxGapMs,
  xAxis = "time",
  sharedAxis = false,
  referenceLevels,
  referenceBands,
}: CriHistoryChartProps<T>) {
  const svgRef = useRef<SVGSVGElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const drawnKeyRef = useRef("");
  const [tooltip, setTooltip] = useState<TooltipState<T>>({
    visible: false,
    x: 0,
    y: 0,
    d: null,
  });
  const [width, setWidth] = useState(400);

  // ResizeObserver for responsive width
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) setWidth(entry.contentRect.width);
    });
    ro.observe(el);
    setWidth(el.getBoundingClientRect().width);
    return () => ro.disconnect();
  }, []);

  // Merge live values into the last data point
  const chartData = useMemo<T[]>(() => {
    if (!history || history.length === 0) return [];
    if (!liveValues || Object.keys(liveValues).length === 0) return history;
    const result = [...history];
    const last = { ...result[result.length - 1] };
    for (const [k, v] of Object.entries(liveValues)) {
      if (v != null) {
        (last as Record<string, unknown>)[k] = v;
      }
    }
    result[result.length - 1] = last;
    return result;
  }, [history, liveValues]);

  const [leftSeries, rightSeries] = series;

  useEffect(() => {
    const host = svgRef.current;
    if (!host) return;
    const drawKey = chartDrawKey({
      chartData,
      width,
      series,
      xAxis,
      sharedAxis,
      maxGapMs,
      xTickMinSpacing,
      xTickFormat,
      referenceLevels,
      referenceBands,
      live: Boolean(liveValues && Object.keys(liveValues).length > 0),
    });
    if (drawKey === drawnKeyRef.current) return;
    const svg = d3.select(host);
    svg.selectAll("*").remove();

    if (!chartData || chartData.length < 2) {
      drawnKeyRef.current = drawKey;
      return;
    }

    const innerW = width - MARGIN.left - MARGIN.right;
    const innerH = HEIGHT - MARGIN.top - MARGIN.bottom;

    const g = svg
      .attr("width", width)
      .attr("height", HEIGHT)
      .append("g")
      .attr("transform", `translate(${MARGIN.left},${MARGIN.top})`);

    // Parse dates
    const dates = chartData.map((d) => new Date(d.date));

    // Scales
    const isSessionAxis = xAxis === "session";
    const xScale = d3
      .scaleTime()
      .domain(d3.extent(dates) as [Date, Date])
      .range([0, innerW]);
    const sessionScale = d3.scaleLinear().domain([0, chartData.length - 1]).range([0, innerW]);
    const rowIndex = new Map(chartData.map((d, i) => [d, i] as const));
    const xOf = (d: T) => isSessionAxis ? sessionScale(rowIndex.get(d) ?? 0) : xScale(new Date(d.date));

    // A value is plottable on a series' scale — log scales reject <= 0.
    function isPlottable(s: ChartSeries<T>, v: number | null | undefined): v is number {
      if (v == null || !Number.isFinite(v)) return false;
      return s.scaleType !== "log" || v > 0;
    }

    // Helper: build Y scale for a series (or, on a shared axis, for both
    // series plus the reference levels).
    function buildYScale(s: ChartSeries<T>): d3.ScaleContinuousNumeric<number, number> {
      const sources = sharedAxis ? series.filter((item): item is ChartSeries<T> => item != null) : [s];
      const vals = sources
        .flatMap((src) => chartData.map((d) => d[src.key] as number | null | undefined))
        .filter((v): v is number => isPlottable(s, v));
      // Reference levels draw on the LEFT scale, so they fold into the left
      // domain only (or the shared one). Folding them into an independent
      // right scale dragged a percent axis to a vol-point guide (IV SPREAD:
      // SPX 1M IV read 0..600% against the 5.32 AVG line).
      for (const level of referenceLevels ?? []) {
        if (s.axis !== "left" && !sharedAxis) break;
        if (isPlottable(s, level.value)) vals.push(level.value);
      }
      for (const band of referenceBands ?? []) {
        if (band.axis !== s.axis && !sharedAxis) continue;
        if (isPlottable(s, band.from)) vals.push(band.from);
        if (isPlottable(s, band.to)) vals.push(band.to);
      }
      if (s.yDomain && s.yDomain.every(Number.isFinite) && s.yDomain[0] < s.yDomain[1]) return d3.scaleLinear().domain(s.yDomain).range([innerH, 0]);
      if (vals.length === 0) return d3.scaleLinear().domain([0, 100]).range([innerH, 0]);
      if (s.renderAs === "bar") vals.push(0);
      const ext = d3.extent(vals) as [number, number];
      if (s.scaleType === "log") {
        // `vals` is clamped to strictly positive, so ext[0] is the smallest
        // positive value; multiplicative padding keeps the domain positive.
        return d3.scaleLog().domain([ext[0] / 1.1, ext[1] * 1.1]).range([innerH, 0]);
      }
      const pad = (ext[1] - ext[0]) * 0.15 || 2;
      return d3.scaleLinear().domain([s.renderAs === "bar" && ext[0] >= 0 ? 0 : ext[0] - pad, ext[1] + pad]).range([innerH, 0]);
    }

    // Axis/grid tick values — d3's log ticks explode into every mantissa step
    // across multi-decade domains, so use five geometric stops instead.
    function buildYTickValues(
      s: ChartSeries<T>,
      scale: d3.ScaleContinuousNumeric<number, number>,
    ): number[] {
      if (s.scaleType !== "log") return scale.ticks(5);
      const [lo, hi] = scale.domain();
      return d3.range(5).map((i) => lo * Math.pow(hi / lo, i / 4));
    }

    const yLeft = buildYScale(leftSeries);
    const yRight = sharedAxis || !rightSeries ? yLeft : buildYScale(rightSeries);
    const leftTickValues = buildYTickValues(leftSeries, yLeft);
    const rightTickValues = rightSeries ? buildYTickValues(rightSeries, yRight) : [];

    // Grid lines (based on left axis)
    const gridLines = leftTickValues;
    g.append("g")
      .selectAll("line")
      .data(gridLines)
      .enter()
      .append("line")
      .attr("x1", 0)
      .attr("x2", innerW)
      .attr("y1", (d) => yLeft(d))
      .attr("y2", (d) => yLeft(d))
      .attr("stroke", CHART_GRID)
      .attr("stroke-width", 1);

    // Draw a line series
    function drawLine(
      s: ChartSeries<T>,
      yScale: d3.ScaleContinuousNumeric<number, number>,
    ) {
      const validData = chartData.filter((d) =>
        isPlottable(s, d[s.key] as number | null | undefined),
      );
      if (validData.length < 1) return;
      if (s.renderAs === "bar") {
        const barWidth = Math.min(32, innerW / Math.max(chartData.length, 1) * 0.5);
        g.selectAll(`.bar-${String(s.key)}`).data(validData).enter().append("rect")
          .attr("class", "history-bar")
          .attr("x", d => Math.max(0, Math.min(innerW - barWidth, xOf(d) - barWidth / 2)))
          .attr("y", d => yScale(Math.max(0, d[s.key] as number)))
          .attr("width", barWidth)
          .attr("height", d => Math.abs(yScale(d[s.key] as number) - yScale(0)))
          .attr("fill", s.color);
        return;
      }
      if (s.renderAs === "points") {
        g.selectAll(`.dot-${String(s.key)}`).data(validData).enter().append("circle")
          .attr("class", `dot-${String(s.key)}`)
          .attr("cx", d => xOf(d))
          .attr("cy", d => yScale(d[s.key] as number))
          .attr("r", 2).attr("fill", s.color);
        return;
      }
      if (validData.length < 2) return;

      const line = d3
        .line<T>()
        .x((d) => xOf(d))
        .y((d) => yScale(d[s.key] as number))
        .curve(d3.curveMonotoneX);

      const segments: T[][] = [];
      for (const entry of chartData) {
        if (!isPlottable(s, entry[s.key] as number | null | undefined)) {
          segments.push([]);
          continue;
        }
        const current = segments.at(-1);
        const previous = current?.at(-1);
        if (!current || (previous && maxGapMs != null && Date.parse(entry.date) - Date.parse(previous.date) > maxGapMs)) segments.push([entry]);
        else current.push(entry);
      }
      for (const segment of segments) {
        if (segment.length < 2) continue;
        g.append("path").datum(segment).attr("fill", "none").attr("stroke", s.color).attr("stroke-width", 2).attr("d", line);
      }

      const markerData = s.pointMarkers === "isolated"
        ? segments.flatMap(segment => segment.length === 1 ? segment : [])
        : validData;
      g.selectAll(`.dot-${String(s.key)}`)
        .data(markerData)
        .enter()
        .append("circle")
        .attr("class", `dot-${String(s.key)}`)
        .attr("cx", (d) => xOf(d))
        .attr("cy", (d) => yScale(d[s.key] as number))
        .attr("r", 2)
        .attr("fill", s.color)
        .attr("stroke", CHART_SURFACE)
        .attr("stroke-width", 1);

      // Highlight the last dot (live) with a larger radius and a pulse ring
      const lastValid = validData[validData.length - 1];
      if (liveValues && Object.keys(liveValues).length > 0 && lastValid) {
        g.append("circle")
          .attr("cx", xOf(lastValid))
          .attr("cy", yScale(lastValid[s.key] as number))
          .attr("r", 4)
          .attr("fill", s.color)
          .attr("stroke", s.color)
          .attr("stroke-width", 1)
          .attr("opacity", 0.5);
      }
    }

    // Reference bands: shaded zones under the data lines, on the scale of
    // their declared axis, with dashed edge guides and a right-edge label.
    for (const band of referenceBands ?? []) {
      const scale = band.axis === "left" || sharedAxis ? yLeft : yRight;
      const bandSeries = band.axis === "left" ? leftSeries : rightSeries;
      if (!bandSeries || !isPlottable(bandSeries, band.from) || !isPlottable(bandSeries, band.to)) continue;
      const color = band.color ?? CHART_AXIS_MUTED;
      const yTop = scale(Math.max(band.from, band.to));
      const yBottom = scale(Math.min(band.from, band.to));
      g.append("rect")
        .attr("class", "reference-band")
        .attr("data-testid", "chart-reference-band")
        .attr("x", 0)
        .attr("width", innerW)
        .attr("y", yTop)
        .attr("height", Math.max(0, yBottom - yTop))
        .attr("fill", `color-mix(in srgb, ${color} 12%, transparent)`);
      for (const edge of [band.from, band.to]) {
        g.append("line")
          .attr("class", "reference-band-edge")
          .attr("x1", 0)
          .attr("x2", innerW)
          .attr("y1", scale(edge))
          .attr("y2", scale(edge))
          .attr("stroke", color)
          .attr("stroke-width", 1)
          .attr("stroke-dasharray", "4 4");
      }
      g.append("text")
        .attr("x", innerW - 4)
        .attr("y", yTop - 4)
        .attr("text-anchor", "end")
        .attr("fill", color)
        .attr("font-size", "var(--text-meta)")
        .attr("font-family", "var(--font-mono)")
        .text(band.label);
    }

    // Reference levels: dashed guides under the data lines, labelled at the
    // right edge so they read as zones rather than as a third series.
    for (const level of referenceLevels ?? []) {
      if (!isPlottable(leftSeries, level.value)) continue;
      const y = yLeft(level.value);
      const color = level.color ?? CHART_AXIS_MUTED;
      g.append("line")
        .attr("class", "reference-level")
        .attr("x1", 0)
        .attr("x2", innerW)
        .attr("y1", y)
        .attr("y2", y)
        .attr("stroke", color)
        .attr("stroke-width", 1)
        .attr("stroke-dasharray", "4 4");
      g.append("text")
        .attr("x", innerW - 4)
        .attr("y", y - 4)
        .attr("text-anchor", "end")
        .attr("fill", color)
        .attr("font-size", "var(--text-meta)")
        .attr("font-family", "var(--font-mono)")
        .text(level.label);
    }

    drawLine(leftSeries, yLeft);
    if (rightSeries) drawLine(rightSeries, yRight);

    // Left Y-axis
    const leftFormat = leftSeries.axisFormat ?? leftSeries.format ?? defaultFormat;
    g.append("g")
      .call(
        d3
          .axisLeft(yLeft)
          .tickValues(leftTickValues)
          .tickFormat((d) => leftFormat(d as number)),
      )
      .call((axis) => {
        axis.select(".domain").remove();
        axis.selectAll(".tick line").attr("stroke", CHART_GRID);
        axis
          .selectAll(".tick text")
          .attr("fill", leftSeries.color)
          .attr("font-size", "var(--text-meta)")
          .attr("font-family", "IBM Plex Mono, monospace");
      });

    // Right Y-axis
    if (rightSeries) {
    const rightFormat = rightSeries.axisFormat ?? rightSeries.format ?? defaultFormat;
    g.append("g")
      .attr("transform", `translate(${innerW},0)`)
      .call(
        d3
          .axisRight(yRight)
          .tickValues(rightTickValues)
          .tickFormat((d) => rightFormat(d as number)),
      )
      .call((axis) => {
        axis.select(".domain").remove();
        axis.selectAll(".tick line").attr("stroke", CHART_GRID);
        axis
          .selectAll(".tick text")
          .attr("fill", rightSeries.color)
          .attr("font-size", "var(--text-meta)")
          .attr("font-family", "IBM Plex Mono, monospace");
      });

    }

    // X-axis — use explicit sparse ticks so labels stay legible on 20-session charts
    const xAxisGenerator = isSessionAxis
      ? d3.axisBottom(sessionScale)
        .tickValues(buildChartXAxisTickIndices(chartData.length, innerW, xTickMinSpacing))
        .tickFormat((i) => (xTickFormat ?? d3.utcFormat("%b %-d"))(dates[i as number]))
      : d3.axisBottom(xScale)
        .tickValues(buildTimeXAxisTickValues(dates, innerW, xTickMinSpacing))
        .tickFormat((d) => (xTickFormat ?? d3.timeFormat("%b %-d"))(d as Date));

    g.append("g")
      .attr("data-testid", "chart-x-axis")
      .attr("transform", `translate(0,${innerH})`)
      .call(xAxisGenerator as d3.Axis<d3.NumberValue | Date>)
      .call((axis) => {
        axis.select(".domain").attr("stroke", CHART_AXIS);
        axis.selectAll(".tick line").attr("stroke", CHART_GRID);
        axis
          .selectAll(".tick text")
          .attr("fill", CHART_AXIS_MUTED)
          .attr("font-size", "var(--text-meta)")
          .attr("font-family", "IBM Plex Mono, monospace")
          .attr("text-anchor", (_d, index, nodes) => chartXAxisTickAnchor(index, nodes.length))
          .attr("dx", "0")
          .attr("dy", "0.9em");
      });

    // Invisible overlay for tooltip — supports both mouse hover and touch drag.
    const nearestRowIndex = (mx: number): number => {
      if (isSessionAxis) return Math.max(0, Math.min(chartData.length - 1, Math.round(sessionScale.invert(mx))));
      const hoveredDate = xScale.invert(mx);
      const bisect = d3.bisector((d: T) => new Date(d.date)).left;
      let idx = bisect(chartData, hoveredDate);
      idx = Math.max(0, Math.min(chartData.length - 1, idx));
      if (idx > 0) {
        const before = chartData[idx - 1];
        const after = chartData[idx];
        const tBefore = Math.abs(new Date(before.date).getTime() - hoveredDate.getTime());
        const tAfter = Math.abs(new Date(after.date).getTime() - hoveredDate.getTime());
        if (tBefore < tAfter) idx = idx - 1;
      }
      return idx;
    };
    const updateTooltip = (clientX: number, clientY: number, mx: number) => {
      const entry = chartData[nearestRowIndex(mx)];
      const svgRect = svgRef.current?.getBoundingClientRect();
      const ex = clientX - (svgRect?.left ?? 0);
      const ey = clientY - (svgRect?.top ?? 0);
      setTooltip({ visible: true, x: ex, y: ey, d: entry });
    };

    g.append("rect")
      .attr("width", innerW)
      .attr("height", innerH)
      .attr("fill", "transparent")
      .style("touch-action", "pan-y")
      .on("mousemove", function (event: MouseEvent) {
        const [mx] = d3.pointer(event, this);
        updateTooltip(event.clientX, event.clientY, mx);
      })
      .on("mouseleave", function () {
        setTooltip({ visible: false, x: 0, y: 0, d: null });
      })
      .on("touchstart touchmove", function (event: TouchEvent) {
        if (event.touches.length === 0) return;
        event.preventDefault();
        const [mx] = d3.pointer(event.touches[0], this);
        const t = event.touches[0];
        updateTooltip(t.clientX, t.clientY, mx);
      })
      .on("touchend touchcancel", function () {
        setTooltip({ visible: false, x: 0, y: 0, d: null });
      });
    drawnKeyRef.current = drawKey;
  }, [chartData, width, series, leftSeries, rightSeries, liveValues, xTickFormat, xTickMinSpacing, sharedAxis, referenceLevels, referenceBands, maxGapMs, xAxis]);

  const showEmpty = !chartData || chartData.length < 2;
  const tooltipSideStyle =
    tooltip.x > width / 2
      ? { right: width - tooltip.x + 12 }
      : { left: tooltip.x + 12 };

  return (
    <ChartPanel
      family="analytical-time-series"
      title={title}
      legend={series.filter((item): item is ChartSeries<T> => item != null).map((item) => ({ label: item.label, color: item.color }))}
      className="chart-panel-inline"
      bodyClassName="cri-history-chart-panel"
      contentClassName="cri-history-chart-content"
      dataTestId="cri-history-chart"
    >
      <div ref={containerRef} className="cri-history-chart-shell">
        <div className="chart-surface cri-history-chart-surface"
          role={showEmpty ? undefined : "slider"}
          tabIndex={showEmpty ? undefined : 0}
          aria-label={`Inspect ${title} history`}
          aria-valuemin={showEmpty ? undefined : 0}
          aria-valuemax={showEmpty ? undefined : chartData.length - 1}
          aria-valuenow={showEmpty ? undefined : Math.max(0, tooltip.d ? chartData.indexOf(tooltip.d) : chartData.length - 1)}
          aria-valuetext={tooltip.d ? `${tooltip.d.date}: ${series.filter((s): s is ChartSeries<T> => s != null).map(s => `${s.label} ${tooltip.d![s.key] != null && Number.isFinite(tooltip.d![s.key] as number) ? (s.format ?? defaultFormat)(tooltip.d![s.key] as number) : "---"}`).join(", ")}` : undefined}
          onKeyDown={event => {
            if (showEmpty || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
            event.preventDefault();
            const current = tooltip.d ? chartData.indexOf(tooltip.d) : chartData.length - 1;
            const index = event.key === "Home" ? 0 : event.key === "End" ? chartData.length - 1 : Math.max(0, Math.min(chartData.length - 1, current + (event.key === "ArrowRight" ? 1 : -1)));
            setTooltip({ visible: true, x: width / 2, y: 25, d: chartData[index] });
          }} onBlur={() => setTooltip(t => ({ ...t, visible: false }))}>
          {showEmpty ? (
            <div className="chart-empty-state cri-history-chart-empty">
              NO HISTORY AVAILABLE
            </div>
          ) : (
            <svg ref={svgRef} className="cri-history-chart-svg" />
          )}
        </div>

        {tooltip.visible && tooltip.d && (
          <div
            className="chart-tooltip"
            style={{
              ...tooltipSideStyle,
              top: tooltip.y - 10,
            }}
          >
            <div className="chart-tooltip-date">{tooltip.d.date}</div>
            {series.filter((item): item is ChartSeries<T> => item != null).map((s) => {
              const val = tooltip.d![s.key];
              const fmt = s.format ?? defaultFormat;
              return (
                <div key={String(s.key)} className="chart-tooltip-row">
                  <span className="chart-tooltip-label">{s.label}</span>
                  <span className="chart-tooltip-value" style={{ color: s.color }}>
                    {val != null && Number.isFinite(val as number)
                      ? fmt(val as number)
                      : "---"}
                  </span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </ChartPanel>
  );
}
