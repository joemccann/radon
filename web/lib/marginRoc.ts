/**
 * Margin debt 15-month rate of change.
 *
 * Computed from the levels already on the margin-debt snapshot. The Python
 * twin is scripts/margin_roc15.py. Threshold checks use the cross-multiply
 * `(level - prior) * 100 ? threshold * prior` so an integer balance that is
 * exactly 48% or -21% stays on the boundary.
 */

export const ROC_UPPER_PCT = 48;
export const ROC_LOWER_PCT = -21;
export const ROC_LOOKBACK_MONTHS = 15;
export const ROC_HORIZONS = [3, 6, 9, 12, 18] as const;
/** Month-end closes. Earlier snapshot closes are Shiller monthly averages. */
export const ROC_SPX_CLOSE_FROM = "1985-01";
export const ROC_PUBLICATION_DUE_DAY = 21;

export const CROSSING_LABEL = {
  below_48: "Crossed below 48%",
  above_neg21: "Crossed above -21%",
} as const;

export const ZONE_LABEL = {
  excessive_speculation: "Excessive speculation",
  oversold: "Oversold",
} as const;

export type RocZone = keyof typeof ZONE_LABEL;
export type CrossingKind = keyof typeof CROSSING_LABEL;

export interface MarginLevelRow {
  date: string;
  level: number | null;
  source?: string | null;
  spx_close?: number | null;
}

export interface MarginRocPoint {
  date: string;
  level: number | null;
  source: string | null;
  spx_close: number | null;
  roc15_pct: number | null;
  zone: RocZone | null;
  zone_label: string | null;
}

export interface MarginRocCrossing {
  date: string;
  kind: CrossingKind;
  label: string;
  roc15_pct: number;
  from_roc15_pct: number;
}

export interface HorizonStat {
  avg_pct: number | null;
  n: number;
}

export interface ForwardReturnSide {
  label: string;
  horizons: Record<string, HorizonStat>;
}

export interface MarginRocForwardReturns {
  spx_close_from: string;
  below_48: ForwardReturnSide;
  above_neg21: ForwardReturnSide;
}

export interface MarginRocCurrent {
  date: string;
  roc15_pct: number | null;
  zone: RocZone | null;
  zone_label: string | null;
  level: number | null;
}

export interface MarginRocData {
  missing?: boolean;
  scan_time: string | null;
  source_last_modified?: string | null;
  published_through: string | null;
  as_of: string | null;
  stale: boolean;
  count: number;
  thresholds: { upper: number; lower: number };
  current: MarginRocCurrent | null;
  series: MarginRocPoint[];
  crossings: MarginRocCrossing[];
  forward_returns: MarginRocForwardReturns | null;
  credit: { source: string; idea: string };
}

interface WorkingPoint extends MarginRocPoint {
  prior_level: number | null;
}

const CREDIT = { source: "FINRA", idea: "Finom Group" };

export function shiftMonth(monthKey: string, delta: number): string | null {
  if (typeof monthKey !== "string" || monthKey.length !== 7 || monthKey[4] !== "-") return null;
  const year = Number(monthKey.slice(0, 4));
  const month = Number(monthKey.slice(5, 7));
  if (!Number.isInteger(year) || !Number.isInteger(month) || month < 1 || month > 12) return null;
  const index = year * 12 + (month - 1) + delta;
  if (index < 0) return null;
  const y = Math.floor(index / 12);
  const m = (index % 12) + 1;
  return `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}`;
}

export function monthEnd(monthKey: string): string | null {
  const nxt = shiftMonth(monthKey, 1);
  if (!nxt) return null;
  const year = Number(nxt.slice(0, 4));
  const month = Number(nxt.slice(5, 7));
  const end = new Date(Date.UTC(year, month - 1, 0));
  return end.toISOString().slice(0, 10);
}

function positiveLevel(value: unknown): number | null {
  const number = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(number) || number <= 0) return null;
  return number;
}

function sameSource(left: MarginLevelRow, right: MarginLevelRow): boolean {
  const a = left.source ?? null;
  const b = right.source ?? null;
  if (a == null && b == null) return true;
  return a != null && a === b;
}

export function cmpRoc(level: number, prior: number, threshold: number): -1 | 0 | 1 {
  const num = (level - prior) * 100 - threshold * prior;
  if (num < 0) return -1;
  if (num > 0) return 1;
  return 0;
}

function zoneFor(level: number, prior: number): RocZone | null {
  if (cmpRoc(level, prior, ROC_UPPER_PCT) >= 0) return "excessive_speculation";
  if (cmpRoc(level, prior, ROC_LOWER_PCT) <= 0) return "oversold";
  return null;
}

export function computePoints(rows: readonly MarginLevelRow[]): WorkingPoint[] {
  const byDate = new Map<string, MarginLevelRow>();
  for (const row of rows) {
    if (shiftMonth(row.date, 0) == null) continue;
    byDate.set(row.date, row);
  }
  const points: WorkingPoint[] = [];
  for (const key of [...byDate.keys()].sort()) {
    const row = byDate.get(key)!;
    const level = positiveLevel(row.level);
    const priorKey = shiftMonth(key, -ROC_LOOKBACK_MONTHS);
    const priorRow = priorKey ? byDate.get(priorKey) : undefined;
    const priorLevel = priorRow ? positiveLevel(priorRow.level) : null;
    let roc: number | null = null;
    let zone: RocZone | null = null;
    if (level != null && priorLevel != null && priorRow && sameSource(row, priorRow)) {
      roc = (level / priorLevel - 1) * 100;
      zone = zoneFor(level, priorLevel);
    }
    const spxRaw = row.spx_close;
    const spx = typeof spxRaw === "number" && Number.isFinite(spxRaw) ? spxRaw : null;
    points.push({
      date: key,
      level: level ?? (typeof row.level === "number" ? row.level : null),
      source: row.source ?? null,
      spx_close: spx,
      roc15_pct: roc,
      zone,
      zone_label: zone ? ZONE_LABEL[zone] : null,
      prior_level: roc != null ? priorLevel : null,
    });
  }
  return points;
}

function comparable(point: WorkingPoint): boolean {
  return point.roc15_pct != null && point.prior_level != null && positiveLevel(point.level) != null;
}

export function detectCrossings(points: readonly WorkingPoint[]): MarginRocCrossing[] {
  const crossings: MarginRocCrossing[] = [];
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1];
    const cur = points[i];
    if (shiftMonth(prev.date, 1) !== cur.date) continue;
    if (!comparable(prev) || !comparable(cur)) continue;
    const prevLevel = prev.level as number;
    const prevPrior = prev.prior_level as number;
    const curLevel = cur.level as number;
    const curPrior = cur.prior_level as number;
    if (cmpRoc(prevLevel, prevPrior, ROC_UPPER_PCT) >= 0 && cmpRoc(curLevel, curPrior, ROC_UPPER_PCT) < 0) {
      crossings.push(crossing(cur, prev, "below_48"));
    }
    if (cmpRoc(prevLevel, prevPrior, ROC_LOWER_PCT) <= 0 && cmpRoc(curLevel, curPrior, ROC_LOWER_PCT) > 0) {
      crossings.push(crossing(cur, prev, "above_neg21"));
    }
  }
  return crossings;
}

function crossing(cur: WorkingPoint, prev: WorkingPoint, kind: CrossingKind): MarginRocCrossing {
  return {
    date: cur.date,
    kind,
    label: CROSSING_LABEL[kind],
    roc15_pct: cur.roc15_pct as number,
    from_roc15_pct: prev.roc15_pct as number,
  };
}

function usableSpx(point: WorkingPoint): number | null {
  if (point.spx_close == null || point.date < ROC_SPX_CLOSE_FROM) return null;
  if (!Number.isFinite(point.spx_close) || point.spx_close <= 0) return null;
  return point.spx_close;
}

export function forwardReturns(
  points: readonly WorkingPoint[],
  crossings: readonly MarginRocCrossing[],
): MarginRocForwardReturns | null {
  if (!points.some((point) => usableSpx(point) != null)) return null;
  const byDate = new Map(points.map((point) => [point.date, point]));

  const side = (kind: CrossingKind): ForwardReturnSide => {
    const horizons: Record<string, HorizonStat> = {};
    for (const months of ROC_HORIZONS) {
      const rets: number[] = [];
      for (const item of crossings) {
        if (item.kind !== kind) continue;
        const endKey = shiftMonth(item.date, months);
        const start = byDate.get(item.date);
        const end = endKey ? byDate.get(endKey) : undefined;
        if (!start || !end) continue;
        if (start.date < ROC_SPX_CLOSE_FROM || end.date < ROC_SPX_CLOSE_FROM) continue;
        const a = usableSpx(start);
        const b = usableSpx(end);
        if (a == null || b == null) continue;
        rets.push((b / a - 1) * 100);
      }
      horizons[String(months)] = {
        avg_pct: rets.length ? rets.reduce((sum, value) => sum + value, 0) / rets.length : null,
        n: rets.length,
      };
    }
    return { label: CROSSING_LABEL[kind], horizons };
  };

  return {
    spx_close_from: ROC_SPX_CLOSE_FROM,
    below_48: side("below_48"),
    above_neg21: side("above_neg21"),
  };
}

export function etDateParts(now: Date): { year: number; month: number; day: number } {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const pick = (type: string) => Number(parts.find((part) => part.type === type)?.value);
  return { year: pick("year"), month: pick("month"), day: pick("day") };
}

export function expectedPublishedMonth(year: number, month: number, day: number): string {
  const shift = day >= ROC_PUBLICATION_DUE_DAY ? 1 : 2;
  const key = shiftMonth(`${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}`, -shift);
  if (!key) throw new Error(`cannot resolve publication month for ${year}-${month}-${day}`);
  return key;
}

export function isPublicationStale(latestMonth: string, now: Date): boolean {
  const { year, month, day } = etDateParts(now);
  return latestMonth < expectedPublishedMonth(year, month, day);
}

function publish(point: WorkingPoint): MarginRocPoint {
  return {
    date: point.date,
    level: point.level,
    source: point.source,
    spx_close: point.spx_close,
    roc15_pct: point.roc15_pct,
    zone: point.zone,
    zone_label: point.zone_label,
  };
}

export function missingMarginRoc(): MarginRocData {
  return {
    missing: true,
    scan_time: null,
    source_last_modified: null,
    published_through: null,
    as_of: null,
    stale: false,
    count: 0,
    thresholds: { upper: ROC_UPPER_PCT, lower: ROC_LOWER_PCT },
    current: null,
    series: [],
    crossings: [],
    forward_returns: null,
    credit: CREDIT,
  };
}

export function buildMarginRocPayload(
  snapshot: {
    scan_time?: string | null;
    source_last_modified?: string | null;
    series?: MarginLevelRow[] | null;
  },
  now: Date = new Date(),
): MarginRocData {
  const points = computePoints(snapshot.series ?? []);
  if (points.length === 0) return missingMarginRoc();
  const crossings = detectCrossings(points);
  const latest = points[points.length - 1];
  return {
    scan_time: snapshot.scan_time ?? null,
    source_last_modified: snapshot.source_last_modified ?? null,
    published_through: latest.date,
    as_of: monthEnd(latest.date),
    stale: isPublicationStale(latest.date, now),
    count: points.length,
    thresholds: { upper: ROC_UPPER_PCT, lower: ROC_LOWER_PCT },
    current: {
      date: latest.date,
      roc15_pct: latest.roc15_pct,
      zone: latest.zone,
      zone_label: latest.zone_label,
      level: latest.level,
    },
    series: points.map(publish),
    crossings,
    forward_returns: forwardReturns(points, crossings),
    credit: CREDIT,
  };
}

export function formatRoc(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "---";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(1)}%`;
}

export function formatHorizon(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "---";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}
