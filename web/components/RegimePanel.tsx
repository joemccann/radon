"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { usePathname, useRouter } from "next/navigation";
import { AlertTriangle, Check, Shield, X, Zap } from "lucide-react";
import { useViewport } from "@/lib/useViewport";
import InstrumentSkeleton from "@/components/ui/InstrumentSkeleton";
import MetricCell from "./mobile/MetricCell";
import CriHistoryChart from "./CriHistoryChart";
import RegimeRelationshipView from "./RegimeRelationshipView";
import SpectralLoader from "./SpectralLoader";
import SectionEmptyState from "./SectionEmptyState";
import { DayChange, LiveBadge, PointChange, RegimeStrip, RegimeStripCell } from "./RegimeStrip";
import ShareReportModal from "./ShareReportModal";
import type { ChartSeries, CriHistoryEntry } from "./CriHistoryChart";
import InfoTooltip from "./InfoTooltip";
import type { PriceData } from "@/lib/pricesProtocol";
import { chartSeriesColor } from "@/lib/chartSystem";
import {
  CRASH_TRIGGER_CORRELATION_THRESHOLD,
  resolveCrashTriggerState,
  resolveCriDisplay,
  resolveRegimeStripLiveState,
} from "@/lib/regimeLiveStrip";
import { useRegime } from "@/lib/useRegime";
import FreshnessRail from "./FreshnessRail";
import { CRI_REFRESH } from "@/lib/refreshSchedule";
import { useVcg } from "@/lib/useVcg";
import { useGex } from "@/lib/useGex";
import { useDispersion } from "@/lib/useDispersion";
import { SECTION_TOOLTIPS } from "@/lib/sectionTooltips";
import { computeCri, type CriLevel, type CriResult } from "@/lib/criCalc";
import { MarketState } from "@/lib/useMarketHours";
import RegimeRail from "./RegimeRail";
import { buildRegimeShareReading, type RegimeShareReading } from "@/lib/regimeShareReading";
import { buildRailStatuses, REGIME_TABS, REGIME_TAB_LABEL, type RegimeTab } from "@/lib/regimeRail";

function RegimeTabSkeleton() {
  return <InstrumentSkeleton testId="regime-tab-skeleton" />;
}

const VcgPanel = dynamic(() => import("./VcgPanel"), { loading: RegimeTabSkeleton });
const GexPanel = dynamic(() => import("./GexPanel"), { loading: RegimeTabSkeleton });
const BreadthPanel = dynamic(() => import("./BreadthPanel"), { loading: RegimeTabSkeleton });
const BpiPanel = dynamic(() => import("./BpiPanel"), { loading: RegimeTabSkeleton });
const HighLowLinePanel = dynamic(() => import("./HighLowLinePanel"), { loading: RegimeTabSkeleton });
const MarginDebtPanel = dynamic(() => import("./MarginDebtPanel"), { loading: RegimeTabSkeleton });
const MarginRocPanel = dynamic(() => import("./MarginRocPanel"), { loading: RegimeTabSkeleton });
const AsiaExportLeadPanel = dynamic(() => import("./AsiaExportLeadPanel"), { loading: RegimeTabSkeleton });
const StraddlePanel = dynamic(() => import("./StraddlePanel"), { loading: RegimeTabSkeleton });
const MsrPanel = dynamic(() => import("./MsrPanel"), { loading: RegimeTabSkeleton });
const CorPanel = dynamic(() => import("./CorPanel"), { loading: RegimeTabSkeleton });
const VixCorPanel = dynamic(() => import("./VixCorPanel"), { loading: RegimeTabSkeleton });
const VixTsPanel = dynamic(() => import("./VixTsPanel"), { loading: RegimeTabSkeleton });
const VixPcPanel = dynamic(() => import("./VixPcPanel"), { loading: RegimeTabSkeleton });
const VixModelSpreadPanel = dynamic(() => import("./VixModelSpreadPanel"), { loading: RegimeTabSkeleton });
const PanicIndexPanel = dynamic(() => import("./PanicIndexPanel"), { loading: RegimeTabSkeleton });
const DispersionPanel = dynamic(() => import("./DispersionPanel"), { loading: RegimeTabSkeleton });
const IvRankPanel = dynamic(() => import("./IvRankPanel"), { loading: RegimeTabSkeleton });
const IvSpreadPanel = dynamic(() => import("./IvSpreadPanel"), { loading: RegimeTabSkeleton });
const SkewPanel = dynamic(() => import("./SkewPanel"), { loading: RegimeTabSkeleton });
const Skew2dPanel = dynamic(() => import("./Skew2dPanel"), { loading: RegimeTabSkeleton });
const YieldCurvePanel = dynamic(() => import("./YieldCurvePanel"), { loading: RegimeTabSkeleton });
const CreditSpreadPanel = dynamic(() => import("./CreditSpreadPanel"), { loading: RegimeTabSkeleton });
const IeiHygPanel = dynamic(() => import("./IeiHygPanel"), { loading: RegimeTabSkeleton });
const CreditVixPanel = dynamic(() => import("./CreditVixPanel"), { loading: RegimeTabSkeleton });
const TrinPanel = dynamic(() => import("./TrinPanel"), { loading: RegimeTabSkeleton });
const DivYieldPanel = dynamic(() => import("./DivYieldPanel"), { loading: RegimeTabSkeleton });
const MaRatioPanel = dynamic(() => import("./MaRatioPanel"), { loading: RegimeTabSkeleton });
const RsiOversoldPanel = dynamic(() => import("./RsiOversoldPanel"), { loading: RegimeTabSkeleton });
const CalmStreakPanel = dynamic(() => import("./CalmStreakPanel"), { loading: RegimeTabSkeleton });
const RecordHighBreadthPanel = dynamic(() => import("./RecordHighBreadthPanel"), { loading: RegimeTabSkeleton });
const ImbalancePanel = dynamic(() => import("./ImbalancePanel"), { loading: RegimeTabSkeleton });
const HyAdPanel = dynamic(() => import("./HyAdPanel"), { loading: RegimeTabSkeleton });
const HhLevPanel = dynamic(() => import("./HhLevPanel"), { loading: RegimeTabSkeleton });
const QuantPanel = dynamic(() => import("./QuantPanel"), { loading: RegimeTabSkeleton });
const EquiblesCotPanel = dynamic(() => import("./equibles-cot/EquiblesCotPanel"), { loading: RegimeTabSkeleton });
const AtsVenueSharePanel = dynamic(() => import("./equibles-ats-venue-share/AtsVenueSharePanel"), { loading: RegimeTabSkeleton });
const EquiblesShortCrowdingPanel = dynamic(() => import("./equibles/EquiblesShortCrowdingPanel"), { loading: RegimeTabSkeleton });
const GammaRotationPanel = dynamic(() => import("./GammaRotationPanel"), { loading: RegimeTabSkeleton });
const StreaksPanel = dynamic(() => import("./StreaksPanel"), { loading: RegimeTabSkeleton });
const AiInfrastructurePanel = dynamic(() => import("./AiInfrastructurePanel"), { loading: RegimeTabSkeleton });
const BacktestPanel = dynamic(() => import("./BacktestPanel"), { loading: RegimeTabSkeleton });

const MOBILE_TAB_LABEL: Partial<Record<RegimeTab, string>> = {
  "high-low": "HIGH LOW",
  exports: "EXPORTS",
  skew2d: "SKEW 2D",
  vixcor: "VIX-COR",
  vixts: "VIX TS",
  "vix-pc": "VIX P/C",
  "vix-model-spread": "VIX MODEL",
  "panic-index": "PANIC",
  dispersion: "DISPERSION",
  ivrank: "IV RANK",
  "iv-spread": "IV SPREAD",
  "iei-hyg": "TSY/HY",
  "credit-vix": "CREDIT/VIX",
  trin: "TRIN",
  divyield: "DIV YIELD",
  "ma-ratio": "MA RATIO",
  "rsi-oversold": "RSI < 30",
  "calm-streak": "CALM",
  hyad: "HY AD",
  hhlev: "HH LEV",
  "margin-roc": "MD ROC",
};

/** Extract the tab segment from /regime/<tab>; defaults to "cri". */
function tabFromPathname(pathname: string | null): RegimeTab {
  if (!pathname) return "cri";
  // Longest prefix first within each family: skew2d before skew, vixcor before cor.
  const match = pathname.match(/^\/regime\/(cri|vcg|gex|grg|record-high-breadth|imbalance|high-low|breadth|bpi|ma-ratio|rsi-oversold|calm-streak|margin-roc|margin|straddle|msr|streaks|vixcor|vixts|vix-pc|vix-model-spread|panic-index|dispersion|iv-spread|ivrank|cor|skew2d|skew|curve|credit-vix|credit|iei-hyg|trin|divyield|hyad|hhlev|cot|ats|short|llm|exports|backtest|quant)(?:\/|$)/);
  if (match && (REGIME_TABS as readonly string[]).includes(match[1])) {
    return match[1] as RegimeTab;
  }
  return "cri";
}

type RegimePanelProps = {
  prices: Record<string, PriceData>;
  dataEndpoint?: string;
  shareEndpoint?: string;
  shareContentEndpoint?: string;
  shareModalTitle?: string;
  shareButtonTitle?: string;
  shareContentTitle?: string;
  marketState?: MarketState;
};

function levelColor(level: CriLevel): string {
  switch (level) {
    case "LOW": return "var(--positive)";
    case "ELEVATED": return "var(--warning)";
    case "HIGH": return "var(--negative)";
    case "CRITICAL": return "var(--negative)";
  }
}

function fmt(v: number | null | undefined, decimals = 2): string {
  if (v == null || !Number.isFinite(v)) return "---";
  return v.toFixed(decimals);
}

function fmtPct(v: number | null | undefined, decimals = 2): string {
  if (v == null || !Number.isFinite(v)) return "---";
  return `${v >= 0 ? "+" : ""}${v.toFixed(decimals)}%`;
}

function fmtSigned(v: number | null | undefined, decimals = 2): string {
  if (v == null || !Number.isFinite(v)) return "---";
  return `${v >= 0 ? "+" : ""}${v.toFixed(decimals)}`;
}

const COMPONENT_TOOLTIPS: Record<string, string> = {
  VIX: "CBOE Volatility Index: 30-day implied vol of SPX. Score rises as VIX exceeds 20 (elevated) and 30 (high). Extreme spikes indicate tail-risk hedging by institutional players.",
  VVIX: "Vol-of-VIX measures expected volatility of VIX itself. Score rises with absolute level and VVIX/VIX ratio >5, signalling second-order stress and unstable vol regimes.",
  CORRELATION: "Cboe 1-Month Implied Correlation Index (COR1M). High COR1M (>60) means the market expects the largest S&P 500 stocks to move together, reducing diversification and signalling herding risk.",
  MOMENTUM: "SPX distance below 100-day MA combined with VIX 5-day rate of change. Captures both price trend stress and velocity of volatility acceleration.",
};

function ComponentBar({ label, score, live }: { label: string; score: number; live: boolean }) {
  const pct = (score / 25) * 100;
  const barColor = score < 8 ? "var(--positive)" : score > 16 ? "var(--negative)" : "var(--warning)";
  const tooltip = COMPONENT_TOOLTIPS[label];
  return (
    <div className="regime-component-bar">
      <div className="regime-component-label">
        <span style={{ flex: 1 }}>{label}</span>
        {tooltip && <InfoTooltip text={tooltip} />}
        <LiveBadge live={live} />
      </div>
      <div className="regime-bar-track">
        <div className="regime-bar-fill" style={{ transform: `scaleX(${Math.max(0, Math.min(1, pct / 100))})`, transformOrigin: "left center", background: barColor }} />
      </div>
      <div className="regime-component-score">{score.toFixed(1)}/25</div>
    </div>
  );
}

function TriggerRow({ label, met, value, live }: { label: string; met: boolean; value: string; live: boolean }) {
  return (
    <div className="regime-trigger-row">
      <div className="regime-trigger-icon">
        {met ? <Check size={14} color="var(--positive)" /> : <X size={14} color="var(--negative)" />}
      </div>
      <div className="regime-trigger-label">{label}</div>
      <div className="regime-trigger-value">{value}</div>
      <LiveBadge live={live} />
    </div>
  );
}

export default function RegimePanel({
  prices,
  dataEndpoint,
  shareEndpoint,
  shareContentEndpoint,
  shareModalTitle = "REGIME REPORT: SHARE TO X",
  shareButtonTitle = "Share Regime report to X",
  shareContentTitle = "Regime Share Preview",
  marketState,
}: RegimePanelProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { isMobile, hasMounted } = useViewport();
  const compact = hasMounted && isMobile;
  const activeTab = tabFromPathname(pathname);
  const goToTab = (tab: RegimeTab) => router.push(`/regime/${tab}`);
  const { data, loading, syncing, lastSync } = useRegime(marketState, { endpoint: dataEndpoint });
  // Rail telemetry only — GET-polled cached scans; passive GEX never triggers
  // a POST scan on top of GexPanel's own trigger.
  const { data: railVcgData } = useVcg(marketState);
  const { data: railGexData } = useGex(marketState, { passive: true });
  const { data: railDispersionData } = useDispersion();
  const shareReadingRef = useRef<RegimeShareReading | null>(null);
  const readShareReading = useCallback(() => shareReadingRef.current, []);
  const shareModal = shareEndpoint ? (
    <ShareReportModal
      modalTitle={shareModalTitle}
      shareEndpoint={shareEndpoint}
      contentEndpoint={shareContentEndpoint}
      buttonTitle={shareButtonTitle}
      iconSize={11}
      shareContentTitle={shareContentTitle}
      shareBody={readShareReading}
    />
  ) : (
    <ShareReportModal
      modalTitle={shareModalTitle}
      shareEndpoint="/api/regime/share"
      contentEndpoint={shareContentEndpoint}
      buttonTitle={shareButtonTitle}
      iconSize={11}
      shareContentTitle={shareContentTitle}
      shareBody={readShareReading}
    />
  );

  // market_open flag from CRI data — controls session-close display and
  // whether intraday realized-vol is computed from live SPY ticks.
  // Default true (live) until the first CRI payload arrives.
  const marketOpen = data?.market_open ?? true;

  const stripState = useMemo(
    () => resolveRegimeStripLiveState({ prices, data, marketOpen }),
    [prices, data, marketOpen],
  );
  const {
    liveVix,
    liveVvix,
    liveSpy,
    liveCor1m,
    hasLiveVix,
    hasLiveVvix,
    hasLiveSpy,
    hasLiveCor1m,
    vixValue: vixVal,
    vvixValue: vvixVal,
    spyValue: spyVal,
    cor1mValue: activeCorr,
    vixClose,
    vvixClose,
    spyClose,
    cor1mPreviousClose,
    corr5dChange,
    vvixVixRatio,
    spxDistancePct: spxDistPct,
  } = stripState;
  const hasLive = hasLiveVix || hasLiveVvix || hasLiveSpy || hasLiveCor1m;

  // When market is closed, IB still reports Friday's close as "last" for
  // indices (VIX, VVIX).  The WS relay pushes those stale values, making
  // hasLiveVix etc. true even on weekends.  Gate all display-level "live"
  // indicators on the actual market state so badges read DAILY, not LIVE.
  const effectiveHasLiveVix = marketOpen && hasLiveVix;
  const effectiveHasLiveVvix = marketOpen && hasLiveVvix;
  const effectiveHasLiveSpy = marketOpen && hasLiveSpy;
  const effectiveHasLiveCor1m = marketOpen && hasLiveCor1m;
  const effectiveHasLive = marketOpen && hasLive;

  // Timestamps for last live VIX / VVIX value received
  const [vixLastTs, setVixLastTs] = useState<string | null>(null);
  const [vvixLastTs, setVvixLastTs] = useState<string | null>(null);

  useEffect(() => {
    if (liveVix == null) {
      setVixLastTs(null);
      return;
    }
    setVixLastTs(new Date().toLocaleTimeString());
  }, [liveVix]);

  useEffect(() => {
    if (liveVvix == null) {
      setVvixLastTs(null);
      return;
    }
    setVvixLastTs(new Date().toLocaleTimeString());
  }, [liveVvix]);

  // Replace today's last close in the 21-day SPY series with the live price,
  // then recompute: std(log_returns) * sqrt(252) * 100  (same as cri_scan.py).
  // When the market is closed, skip live computation — use data?.realized_vol.
  const intradayRvol = useMemo(() => {
    if (!marketOpen) return null;
    if (liveSpy == null || !data?.spy_closes?.length) return null;
    const closes = data.spy_closes;
    // Need at least 21 prices to get 20 log-returns.
    if (closes.length < 21) return null;
    // Replace the last historical close with the live price.
    const series = [...closes.slice(0, -1), liveSpy];
    const n = series.length;
    const logReturns: number[] = [];
    for (let i = 1; i < n; i++) {
      if (series[i - 1] > 0) logReturns.push(Math.log(series[i] / series[i - 1]));
    }
    if (logReturns.length < 2) return null;
    const mean = logReturns.reduce((s, r) => s + r, 0) / logReturns.length;
    const variance = logReturns.reduce((s, r) => s + (r - mean) ** 2, 0) / (logReturns.length - 1);
    return Math.sqrt(variance) * Math.sqrt(252) * 100;
  }, [marketOpen, liveSpy, data?.spy_closes]);

  const hasIntradayRvol = intradayRvol != null;
  const activeRvol = intradayRvol ?? data?.realized_vol ?? null;
  const nqSkew = data?.nq_skew ?? data?.nasdaq_skew ?? null;
  const formattedNqSkew = fmtSigned(nqSkew, 3);

  const activeCorrChange = corr5dChange ?? 0;
  const safeActiveCorr = activeCorr ?? 0;

  // Merge live + cached into CRI inputs. If any live values are present,
  // recompute CRI from them to avoid waiting for the scan loop.
  const liveCri: CriResult | null = useMemo(() => {
    if (!data) return null;
    if (!effectiveHasLive) return null;

    const vix = liveVix ?? data.vix;
    const vvix = liveVvix ?? data.vvix;
    const spy = liveSpy ?? data.spy;
    const vvixVixRatio = vix > 0 ? vvix / vix : data.vvix_vix_ratio ?? 0;
    const ma = data.spx_100d_ma;
    const spxDistancePct = ma && ma > 0 ? ((spy / ma) - 1) * 100 : data.spx_distance_pct;

    return computeCri({
      vix,
      vix5dRoc: data.vix_5d_roc,
      vvix,
      vvixVixRatio,
      corr: safeActiveCorr,
      corr5dChange: activeCorrChange,
      spxDistancePct,
    });
  }, [data, effectiveHasLive, liveVix, liveVvix, liveSpy, activeCorrChange, safeActiveCorr]);

  const criDisplay = resolveCriDisplay(data, liveCri);
  const cri = criDisplay.cri
    ? { ...criDisplay.cri, level: criDisplay.cri.level as CriLevel }
    : null;
  const color = levelColor(cri?.level ?? ("LOW" as CriLevel));
  const ma = data?.spx_100d_ma;
  const spxBelowMa = ma && spyVal != null
    ? spyVal < ma
    : data?.crash_trigger?.conditions.spx_below_100d_ma ?? false;
  const realizedVolTriggerMet = data?.crash_trigger?.conditions.realized_vol_gt_25 ?? false;
  const crashTrigger = resolveCrashTriggerState({
    liveCorrelation: effectiveHasLiveCor1m,
    correlation: activeCorr,
    cachedCorrelationMet: data?.crash_trigger?.conditions.cor1m_gt_60 ?? false,
    spxBelowMa: Boolean(spxBelowMa),
    realizedVolMet: realizedVolTriggerMet,
  });

  const shareReading = buildRegimeShareReading({
    liveCri,
    vix: vixVal,
    vvix: vvixVal,
    spy: spyVal,
    cor1m: activeCorr,
    cor1m5dChange: corr5dChange,
    vvixVixRatio,
    spxDistancePct: spxDistPct,
    realizedVol: activeRvol,
    spxBelowMa: Boolean(spxBelowMa),
    cor1mAboveThreshold: crashTrigger.correlationMet,
  });
  useEffect(() => {
    shareReadingRef.current = shareReading;
  });

  const railStatuses = useMemo(
    () =>
      buildRailStatuses({
        cri: cri ? { score: cri.score, level: cri.level } : null,
        cor1m: activeCorr,
        vcg: railVcgData,
        gex: railGexData,
        dispersion: railDispersionData,
      }),
    [cri?.score, cri?.level, activeCorr, railVcgData, railGexData, railDispersionData],
  );

  const mobileTabsRef = useRef<HTMLDivElement>(null);
  const tabStripRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const scrollHorizontal = (container: HTMLElement | null, selector: string) => {
      if (!container) return;
      const activeEl = container.querySelector<HTMLElement>(selector);
      if (!activeEl) return;
      const targetLeft =
        activeEl.offsetLeft - container.clientWidth / 2 + activeEl.clientWidth / 2;
      if (typeof container.scrollTo === "function") {
        container.scrollTo({ left: Math.max(0, targetLeft), behavior: "smooth" });
      } else {
        container.scrollLeft = Math.max(0, targetLeft);
      }
    };

    const frame = requestAnimationFrame(() => {
      scrollHorizontal(mobileTabsRef.current, ".m-chip--active");
      scrollHorizontal(tabStripRef.current, ".ticker-tab.active");
    });
    return () => cancelAnimationFrame(frame);
  }, [activeTab, compact]);

  const tabBar = compact ? (
    <div className="m-regime-tabs" ref={mobileTabsRef} role="tablist" aria-label="Regime tabs">
      {(["cri", "vcg", "gex", "grg", "breadth", "high-low", "record-high-breadth", "imbalance", "ma-ratio", "rsi-oversold", "trin", "divyield", "hyad", "bpi", "margin", "margin-roc", "hhlev", "credit", "iei-hyg", "credit-vix", "straddle", "msr", "cor", "streaks", "vixcor", "vixts", "vix-pc", "vix-model-spread", "panic-index", "dispersion", "ivrank", "iv-spread", "skew", "skew2d", "curve", "calm-streak", "cot", "ats", "short", "exports", "backtest", "quant"] as RegimeTab[]).map((t) => (
        <button
          key={t}
          type="button"
          role="tab"
          aria-selected={activeTab === t}
          className={`m-chip${activeTab === t ? " m-chip--active" : ""}`}
          onClick={() => goToTab(t)}
        >
          {MOBILE_TAB_LABEL[t] ?? t.toUpperCase()}
        </button>
      ))}
    </div>
  ) : (
    <>
      <RegimeRail activeTab={activeTab} onSelect={goToTab} statuses={railStatuses} />
      {/* Narrow-desktop fallback (<1100px): the flat strip, CSS-toggled against the rail. */}
      <div className="ticker-tabs regime-tab-strip" ref={tabStripRef} style={{ marginBottom: "16px" }}>
        {REGIME_TABS.map((t) => (
          <button key={t} className={`ticker-tab ${activeTab === t ? "active" : ""}`} onClick={() => goToTab(t)}>
            {REGIME_TAB_LABEL[t]}
          </button>
        ))}
      </div>
    </>
  );

  const shellClass = compact ? "regime-panel" : "regime-panel regime-panel--rail";
  const renderShell = (content: ReactNode) => (
    <div className={shellClass}>
      {tabBar}
      <div className="regime-detail-pane">{content}</div>
    </div>
  );

  if (activeTab === "backtest") {
    return renderShell(<BacktestPanel />);
  }

  if (activeTab === "vcg") {
    return renderShell(<VcgPanel prices={prices} marketState={marketState} />);
  }

  if (activeTab === "gex") {
    return renderShell(<GexPanel marketState={marketState} />);
  }

  if (activeTab === "grg") {
    return renderShell(<GammaRotationPanel marketState={marketState} />);
  }

  if (activeTab === "high-low") {
    return renderShell(<HighLowLinePanel />);
  }

  if (activeTab === "breadth") {
    return renderShell(<BreadthPanel marketState={marketState} />);
  }

  if (activeTab === "bpi") {
    return renderShell(<BpiPanel />);
  }

  if (activeTab === "exports") {
    return renderShell(<AsiaExportLeadPanel />);
  }

  if (activeTab === "margin") {
    return renderShell(<MarginDebtPanel />);
  }

  if (activeTab === "margin-roc") {
    return renderShell(<MarginRocPanel />);
  }

  if (activeTab === "quant") {
    return renderShell(<QuantPanel />);
  }

  if (activeTab === "straddle") {
    return renderShell(<StraddlePanel prices={prices} />);
  }

  if (activeTab === "msr") {
    return renderShell(<MsrPanel />);
  }

  if (activeTab === "streaks") {
    return renderShell(<StreaksPanel />);
  }

  if (activeTab === "cor") {
    return renderShell(<CorPanel />);
  }

  if (activeTab === "vixcor") {
    return renderShell(<VixCorPanel />);
  }

  if (activeTab === "vixts") {
    return renderShell(<VixTsPanel />);
  }

  if (activeTab === "vix-model-spread") {
    return renderShell(<VixModelSpreadPanel />);
  }

  if (activeTab === "vix-pc") {
    return renderShell(<VixPcPanel />);
  }

  if (activeTab === "panic-index") {
    return renderShell(<PanicIndexPanel />);
  }

  if (activeTab === "dispersion") {
    return renderShell(<DispersionPanel />);
  }

  if (activeTab === "ivrank") {
    return renderShell(<IvRankPanel />);
  }

  if (activeTab === "iv-spread") {
    return renderShell(<IvSpreadPanel />);
  }

  if (activeTab === "skew") {
    return renderShell(<SkewPanel marketState={marketState} />);
  }

  if (activeTab === "skew2d") {
    return renderShell(<Skew2dPanel marketState={marketState} />);
  }

  if (activeTab === "curve") {
    return renderShell(<YieldCurvePanel />);
  }

  if (activeTab === "credit") {
    return renderShell(<CreditSpreadPanel />);
  }

  if (activeTab === "iei-hyg") {
    return renderShell(<IeiHygPanel />);
  }

  if (activeTab === "credit-vix") {
    return renderShell(<CreditVixPanel />);
  }

  if (activeTab === "trin") {
    return renderShell(<TrinPanel />);
  }

  if (activeTab === "divyield") {
    return renderShell(<DivYieldPanel />);
  }

  if (activeTab === "calm-streak") {
    return renderShell(<CalmStreakPanel />);
  }

  if (activeTab === "ma-ratio") {
    return renderShell(<MaRatioPanel />);
  }

  if (activeTab === "rsi-oversold") {
    return renderShell(<RsiOversoldPanel />);
  }

  if (activeTab === "record-high-breadth") {
    return renderShell(<RecordHighBreadthPanel />);
  }

  if (activeTab === "imbalance") {
    return renderShell(<ImbalancePanel />);
  }

  if (activeTab === "hyad") {
    return renderShell(<HyAdPanel />);
  }

  if (activeTab === "hhlev") {
    return renderShell(<HhLevPanel />);
  }

  if (activeTab === "cot") {
    return renderShell(<EquiblesCotPanel />);
  }

  if (activeTab === "ats") {
    return renderShell(<AtsVenueSharePanel />);
  }

  if (activeTab === "short") {
    return renderShell(<EquiblesShortCrowdingPanel />);
  }

  if (activeTab === "llm") {
    return renderShell(<AiInfrastructurePanel />);
  }

  // While the first payload is being fetched OR an explicit sync is running,
  // show the spectral loader — consistent with the GRG/VCG/GEX tabs (which gate
  // on `loading && !data`). The text empty state below is reserved for the
  // settled no-data case (fetch finished, genuinely nothing to show).
  if ((loading || syncing) && !data) {
    return renderShell(<SpectralLoader label="Running crash-risk regime scan" />);
  }

  if (!data) {
    return renderShell(
      <SectionEmptyState
        icon={Shield}
        headline="No crash-risk data yet"
        secondary="Run Sync Now in the header to compute the current crash-risk regime."
      />,
    );
  }

  if (!cri) {
    // Every CRI source was unreachable and no live quote can stand in. Drawing
    // the hero here would show 0 /100 LOW with four green component bars — the
    // calmest possible reading — for a feed that is dead. R-200.
    return renderShell(
      <SectionEmptyState
        icon={Shield}
        headline="Crash-risk feed unavailable"
        secondary="The last read reached neither the database nor the on-disk cache, so there is no crash-risk reading to show. Run Sync Now to retry."
      />,
    );
  }

  /* ── Mobile: vix day-change tone helper ─── */
  function vixDayChangeTone(last: number | null, close: number | null): "pos" | "neg" | "mut" {
    if (last == null || close == null || close <= 0) return "mut";
    const change = last - close;
    // VIX rising = bearish (neg tone), falling = bullish (pos tone)
    return change > 0 ? "neg" : change < 0 ? "pos" : "mut";
  }

  function spyDayChangeTone(last: number | null, close: number | null): "pos" | "neg" | "mut" {
    if (last == null || close == null || close <= 0) return "mut";
    const change = last - close;
    return change >= 0 ? "pos" : "neg";
  }

  function fmtDayChg(last: number | null, close: number | null, prefix = ""): string {
    if (last == null || close == null || close <= 0) return "---";
    const change = last - close;
    const sign = change >= 0 ? "+" : "";
    return `${prefix}${sign}${change.toFixed(2)}`;
  }

  return (
    <div className={shellClass}>
      {tabBar}
      <div className="regime-detail-pane">

      {compact ? (
        <>
          <h2 className="clear-risk-title">Crash risk index</h2>
          {/* Headline: score inline with level badge */}
          <div className="m-regime-headline" data-testid="regime-hero">
            <span
              className="m-regime-score"
              style={{ color }}
            >
              {cri.score.toFixed(0)}
              <span className="m-regime-score__max">/100</span>
            </span>
            <span
              className="regime-level-badge pill--solid m-regime-level"
              style={{ background: color, color: "var(--text-on-accent)" }}
            >
              {cri.level}
            </span>
            <span className="regime-live-dot" style={{ background: effectiveHasLive ? "var(--positive)" : "var(--text-muted)" }} aria-hidden />
            <span className="regime-hero-label">{effectiveHasLive ? "LIVE" : "CACHED"}</span>
            <span style={{ marginLeft: "auto" }}>{shareModal}</span>
          </div>

          {/* Progress bar */}
          <div className="regime-hero-bar" style={{ margin: "0 0 4px" }}>
            <div className="regime-hero-bar-fill" style={{ transform: `scaleX(${Math.max(0, Math.min(1, cri.score / 100))})`, transformOrigin: "left center", background: color }} />
          </div>
          <div className="regime-hero-scale" style={{ marginBottom: "8px" }}>
            <span>LOW</span><span>ELEVATED</span><span>HIGH</span><span>CRITICAL</span>
          </div>

          {/* Market closed banner */}
          {!marketOpen && (
            <div
              data-testid="market-closed-indicator"
              style={{
                display: "flex",
                alignItems: "center",
                gap: "8px",
                padding: "6px 12px",
                background: "color-mix(in srgb, var(--warning) 12%, transparent)",
                color: "var(--warn-text)",
                fontSize: "var(--text-meta)",
                fontFamily: "var(--font-mono, monospace)",
                letterSpacing: "0.08em",
                fontWeight: 600,
                borderLeft: "2px solid var(--warning)",
                marginBottom: "8px",
              }}
            >
              MARKET CLOSED - END OF DAY VALUES
            </div>
          )}

          {/* 2x2 ticker grid */}
          <div className="m-regime-grid2x2" data-testid="regime-strip">
            <div data-testid="strip-vix">
              <MetricCell
                label="VIX"
                value={fmt(vixVal)}
                tone={vixDayChangeTone(liveVix, vixClose)}
              />
              <span className="m-regime-sub">{fmtDayChg(liveVix, vixClose)}</span>
            </div>
            <div data-testid="strip-vvix">
              <MetricCell
                label="VVIX"
                value={fmt(vvixVal)}
                tone={vixDayChangeTone(liveVvix, vvixClose)}
              />
              <span className="m-regime-sub">{fmtDayChg(liveVvix, vvixClose)}</span>
            </div>
            <div data-testid="strip-spy">
              <MetricCell
                label="SPY"
                value={`$${fmt(spyVal)}`}
                tone={spyDayChangeTone(liveSpy, spyClose)}
              />
              <span className="m-regime-sub">{fmtDayChg(liveSpy, spyClose, "$")}</span>
            </div>
            <div data-testid="strip-cor1m">
              <MetricCell
                label="COR1M"
                value={fmt(activeCorr, 2)}
                tone={(activeCorr ?? 0) > 60 ? "neg" : (activeCorr ?? 0) > 40 ? "warn" : "pos"}
              />
              <span className="m-regime-sub">{corr5dChange != null ? `${fmtSigned(corr5dChange)} 5d` : "---"}</span>
            </div>
          </div>

          <FreshnessRail schedule={CRI_REFRESH} asOf={data?.date ?? null} testId="cri-freshness-rail" />

          {/* Component scores 2x2 grid */}
          <div className="m-regime-components-grid">
            <MetricCell
              label="VIX"
              value={`${cri.components.vix.toFixed(1)}/25`}
              tone={cri.components.vix < 8 ? "pos" : cri.components.vix > 16 ? "neg" : "warn"}
            />
            <MetricCell
              label="VVIX"
              value={`${cri.components.vvix.toFixed(1)}/25`}
              tone={cri.components.vvix < 8 ? "pos" : cri.components.vvix > 16 ? "neg" : "warn"}
            />
            <MetricCell
              label="CORR"
              value={`${cri.components.correlation.toFixed(1)}/25`}
              tone={cri.components.correlation < 8 ? "pos" : cri.components.correlation > 16 ? "neg" : "warn"}
            />
            <MetricCell
              label="MOM"
              value={`${cri.components.momentum.toFixed(1)}/25`}
              tone={cri.components.momentum < 8 ? "pos" : cri.components.momentum > 16 ? "neg" : "warn"}
            />
          </div>
        </>
      ) : (
        <>
          {/* ── Row 1: CRI Score Hero ──────────────────── */}
          <div className="regime-hero">
            <div className="regime-hero-score" style={{ color }}>
              {cri.score.toFixed(0)}
              <span className="regime-hero-max">/100</span>
            </div>
            <div className="regime-hero-meta">
              <span className="regime-level-badge pill--solid" style={{ background: color, color: "var(--text-on-accent)" }}>
                {cri.level}
              </span>
              <span className="regime-live-dot" style={{ background: effectiveHasLive ? "var(--positive)" : "var(--text-muted)" }} />
              <span className="regime-hero-label">{effectiveHasLive ? "LIVE" : "CACHED"}</span>
              {lastSync && (
                <span className="regime-hero-timestamp">
                  Last scan: {new Date(lastSync).toLocaleTimeString()}
                </span>
              )}
              {shareModal}
            </div>
            <div className="regime-hero-bar">
              <div className="regime-hero-bar-fill" style={{ transform: `scaleX(${Math.max(0, Math.min(1, cri.score / 100))})`, transformOrigin: "left center", background: color }} />
            </div>
            <div className="regime-hero-scale">
              <span>LOW</span><span>ELEVATED</span><span>HIGH</span><span>CRITICAL</span>
            </div>
          </div>

          {!marketOpen && (
            <div
              data-testid="market-closed-indicator"
              style={{
                display: "flex",
                alignItems: "center",
                gap: "8px",
                padding: "6px 12px",
                background: "color-mix(in srgb, var(--warning) 12%, transparent)",
                color: "var(--warning, #F5A623)",
                fontSize: "var(--text-meta)",
                fontFamily: "var(--font-mono, monospace)",
                letterSpacing: "0.08em",
                fontWeight: 600,
                borderLeft: "2px solid var(--warning, #F5A623)",
              }}
            >
              MARKET CLOSED: END OF DAY VALUES
            </div>
          )}

          {/* ── Row 2: Live Tickers Strip ─────────────── */}
          <RegimeStrip cadence={marketOpen ? undefined : "daily"}>
            <RegimeStripCell
              testId="strip-vix"
              label={<>VIX <LiveBadge live={effectiveHasLiveVix} /></>}
              value={fmt(vixVal)}
              change={<DayChange last={liveVix} close={vixClose} />}
              sub={<>5d RoC: {fmtPct(data?.vix_5d_roc, 1)}</>}
              timestamp={vixLastTs ?? undefined}
            />
            <RegimeStripCell
              testId="strip-vvix"
              label={<>VVIX <LiveBadge live={effectiveHasLiveVvix} /></>}
              value={fmt(vvixVal)}
              change={<DayChange last={liveVvix} close={vvixClose} />}
              sub={<>VVIX/VIX: {fmt(vvixVixRatio)}</>}
              timestamp={vvixLastTs ?? undefined}
            />
            <RegimeStripCell
              testId="strip-cor1m"
              label={<>COR1M <LiveBadge live={effectiveHasLiveCor1m} /></>}
              value={fmt(activeCorr, 2)}
              change={<DayChange last={liveCor1m} close={cor1mPreviousClose} />}
              sub={<>{`5d chg: ${corr5dChange != null ? `${fmtSigned(corr5dChange)} pts` : "---"}`}</>}
            />
            <RegimeStripCell
              testId="strip-rvol"
              label={(
                <>
                  <span className="regime-strip-label-text-full">REALIZED VOL</span>
                  <span className="regime-strip-label-text-short">RVOL</span>
                  <LiveBadge live={hasIntradayRvol} />
                </>
              )}
              value={activeRvol != null ? `${fmt(activeRvol)}%` : "---"}
              change={<PointChange change={intradayRvol != null && data?.realized_vol != null ? intradayRvol - data.realized_vol : null} suffix="%" label="intraday" />}
              sub={<>20d annualized</>}
            />
            <RegimeStripCell
              testId="strip-spy"
              label={<>SPY <LiveBadge live={effectiveHasLiveSpy} /></>}
              value={`$${fmt(spyVal)}`}
              change={<DayChange last={liveSpy} close={spyClose} prefix="$" />}
              sub={<>vs 100d MA: {fmtPct(spxDistPct)}</>}
            />
            {nqSkew != null ? (
              <RegimeStripCell
                testId="strip-nq-skew"
                label={<>NQ SKEW <LiveBadge live={false} /></>}
                value={`${formattedNqSkew}`}
                change={null}
                sub={<>NQ - SPX</>}
              />
            ) : null}
          </RegimeStrip>

          <FreshnessRail schedule={CRI_REFRESH} asOf={data?.date ?? null} testId="cri-freshness-rail" />

          {/* ── Row 3+4: Components + Crash Trigger side by side ── */}
          <div className="regime-detail-grid">
            <div className="regime-components">
              <div className="regime-panel-title">
                <Zap size={12} />
                CRI COMPONENTS
                <InfoTooltip text={SECTION_TOOLTIPS["CRI COMPONENTS"]} />
              </div>
              <ComponentBar label="VIX" score={cri.components.vix} live={effectiveHasLiveVix} />
              <ComponentBar label="VVIX" score={cri.components.vvix} live={effectiveHasLiveVvix} />
              <ComponentBar label="CORRELATION" score={cri.components.correlation} live={effectiveHasLiveCor1m} />
              <ComponentBar label="MOMENTUM" score={cri.components.momentum} live={effectiveHasLiveSpy} />
            </div>
            <div className="regime-triggers">
              <div className="regime-panel-title">
                <AlertTriangle size={12} />
                CRASH TRIGGER CONDITIONS
                <InfoTooltip text={SECTION_TOOLTIPS["CRASH TRIGGER CONDITIONS"]} />
              </div>
              <div className={`regime-trigger-status ${crashTrigger.triggered ? "regime-triggered" : ""}`}>
                {crashTrigger.triggered ? "TRIGGERED" : "INACTIVE"}
              </div>
              <TriggerRow
                label="SPX < 100d MA"
                met={spxBelowMa}
                value={`${fmtPct(spxDistPct)} (MA: $${fmt(ma)})`}
                live={effectiveHasLiveSpy}
              />
              <TriggerRow
                label="Realized Vol > 25%"
                met={realizedVolTriggerMet}
                value={data?.realized_vol != null ? `${fmt(data.realized_vol)}%` : "---"}
                live={false}
              />
              <TriggerRow
                label={`COR1M > ${CRASH_TRIGGER_CORRELATION_THRESHOLD}`}
                met={crashTrigger.correlationMet}
                value={fmt(activeCorr, 2)}
                live={effectiveHasLiveCor1m}
              />
            </div>
          </div>
        </>
      )}

      {/* ── Row 5: 20-Session History Charts (full-width stack) ── */}

      {data?.history && data.history.length > 0 && (() => {
        const vixVvixSeries: [ChartSeries, ChartSeries] = [
          { key: "vix", label: "VIX", color: chartSeriesColor("primary"), axis: "left", format: (v: number) => v.toFixed(1) },
          { key: "vvix", label: "VVIX", color: chartSeriesColor("extreme"), axis: "right", format: (v: number) => v.toFixed(0) },
        ];
        const rvolCorrSeries: [ChartSeries, ChartSeries] = [
          { key: "realized_vol", label: "RVOL", color: chartSeriesColor("caution"), axis: "left", format: (v: number) => `${v.toFixed(1)}%` },
          { key: "cor1m", label: "COR1M", color: chartSeriesColor("dislocation"), axis: "right", format: (v: number) => v.toFixed(1) },
        ];
        // Live values for today's data point (VIX/VVIX chart)
        // Only inject live overlays when market is actually open.
        const vixVvixLive: Partial<Record<keyof CriHistoryEntry, number>> = {};
        if (marketOpen && liveVix != null) vixVvixLive.vix = liveVix;
        if (marketOpen && liveVvix != null) vixVvixLive.vvix = liveVvix;
        // Live values for today's data point (RVOL/COR1M chart)
        const rvolCorrLive: Partial<Record<keyof CriHistoryEntry, number>> = {};
        if (intradayRvol != null) rvolCorrLive.realized_vol = intradayRvol;
        if (marketOpen && liveCor1m != null) rvolCorrLive.cor1m = liveCor1m;

        return (
          <>
            <div className="section-header" data-testid="regime-history-header">
              <div className="section-title" data-testid="regime-history-title">
                <span data-testid="regime-history-title-text">20-SESSION HISTORY</span>
                <InfoTooltip
                  text={SECTION_TOOLTIPS["20-SESSION HISTORY"]}
                  ariaLabel="Explain the 20-session history charts"
                  triggerTestId="regime-history-tooltip-trigger"
                  contentTestId="regime-history-tooltip-bubble"
                />
              </div>
              {effectiveHasLive && (
                <span className="regime-badge" style={{ background: "var(--chart-live-badge-bg)", color: "var(--chart-live-badge-text)" }}>LIVE</span>
              )}
            </div>
            <div className="regime-history-grid" data-testid="regime-history-grid">
              <div data-testid="regime-history-chart-vix-vvix">
                <CriHistoryChart
                  history={data.history}
                  series={vixVvixSeries}
                  title="VIX / VVIX"
                  liveValues={Object.keys(vixVvixLive).length > 0 ? vixVvixLive : undefined}
                />
              </div>
              <div data-testid="regime-history-chart-rvol-cor1m">
                <CriHistoryChart
                  history={data.history}
                  series={rvolCorrSeries}
                  title="REALIZED VOL / COR1M"
                  liveValues={Object.keys(rvolCorrLive).length > 0 ? rvolCorrLive : undefined}
                />
              </div>
            </div>
            <RegimeRelationshipView
              history={data.history}
              liveValues={{
                realized_vol: activeRvol ?? undefined,
                cor1m: activeCorr ?? undefined,
              }}
            />
          </>
        );
      })()}

      </div>
    </div>
  );
}
