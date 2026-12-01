"use client";

import RequestError from "@/components/RequestError";

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type Ref, type UIEvent } from "react";
import { useSearchParams } from "next/navigation";
import { Crosshair } from "lucide-react";
import styles from "./ChainFirst.module.css";
import type { PriceData, OptionContract } from "@/lib/pricesProtocol";
import { optionKey, normalizeOptionExpiry } from "@/lib/pricesProtocol";
import type { PortfolioData, PortfolioPosition } from "@/lib/types";
import { fmtPrice } from "@/lib/positionUtils";
import OrderErrorBanner from "@/components/OrderErrorBanner";
import SpectralLoader from "@/components/SpectralLoader";
import { useOrderActionsOptional } from "@/lib/OrderActionsContext";
import { useTickerDetail } from "@/lib/TickerDetailContext";
import { useChainPrefetch } from "@/lib/useChainPrefetch";
import { useChainUrlState, parseSideParam, parseStrikesParam, type SideFilter } from "@/lib/useChainUrlState";
import { computeLegImpliedValue, type ImpliedValueResult } from "@/lib/impliedValue";
import { bsRho } from "@/lib/blackScholes";
import { useColumnVisibility } from "@/lib/useColumnVisibility";
import { ColumnsToggle } from "@/components/ColumnsToggle";
import {
  CHAIN_COLUMNS,
  CHAIN_COLUMN_DEFAULTS,
  CHAIN_COLUMNS_TABLE_ID,
  visibleChainColumns,
  type ChainColumn,
} from "@/lib/chainColumns";
import { useRiskFreeRate } from "@/lib/useRiskFreeRate";
import {
  type OrderLeg,
  formatExpiry,
  daysToExpiry,
  detectStructure,
  computeNetPrice,
  computeNetOptionQuote,
  getComboEntryAction,
  getOrderBuilderStructureKey,
  normalizeComboOrder,
  findAtmStrike,
  getVisibleStrikes,
  ALL_STRIKES,
} from "@/lib/optionsChainUtils";
import {
  OrderPriceStrip,
  OrderRiskGate,
  useOrderRisk,
  type OrderQuoteSide,
  type OrderRiskInput,
} from "@/lib/order";
import { OrderQuoteTelemetry } from "@/components/QuoteTelemetry";
import { comboQuotePriceData } from "@/lib/quoteTelemetry";
import { useViewport } from "@/lib/useViewport";
import MobileChainLadder from "@/components/mobile/MobileChainLadder";
import ComboSkewPanel from "@/components/ComboSkewPanel";
import TicketRiskBlock from "@/components/ticker-detail/TicketRiskBlock";
import { netPremiumForPayoff, payoffAtExpiry, payoffCurve } from "@/lib/order/payoff";
import { placeOrderFeedback } from "@/lib/orders/placeOrderFeedback";
import { canonicalPayloadKey, useArmedConfirm } from "@/lib/orders/useArmedConfirm";
import { useChainAnchor } from "@/lib/useChainAnchor";
import ChainSpotBar from "@/components/ChainSpotBar";

type OptionsChainTabProps = {
  ticker: string;
  prices: Record<string, PriceData>;
  tickerPriceData: PriceData | null;
  focusPosition?: PortfolioPosition | null;
  focusPositionRequested?: boolean;
  /**
   * Full portfolio snapshot. Used by the chain `OrderBuilder` so SELL legs at
   * a different strike than a held LONG (same ticker / expiry / right) compose
   * to a vertical spread instead of flagging "uncovered short".
   */
  portfolio?: PortfolioData | null;
};

type ChainStrike = {
  strike: number;
  callKey: string;
  putKey: string;
};

function optionFetchErrorMessage(data: Record<string, unknown>, fallback: string): string {
  const error = typeof data.error === "string" ? data.error : fallback;
  const detail = typeof data.detail === "string" ? data.detail : "";
  return detail && detail !== error ? `${error}: ${detail}` : error;
}

/** Names the scanner that seeded `?legs=`.
 *
 *  The `default` fired for an ABSENT, misspelled or future-seeder `src`, so a
 *  hand-edited or shared `?legs=SELL:1x100P` URL was stamped PREFILLED FROM
 *  THETA HARVESTER — a scanner verdict asserted over a contract no scanner
 *  produced. Theta now has its own case and the fallback is neutral. R-414. */
function prefillLabelForSource(src: string | null | undefined): string {
  switch (src) {
    case "vol-cone":
      return "PREFILLED FROM VOL CONE";
    case "leap":
      return "PREFILLED FROM LEAP SCAN";
    case "bounce":
      return "PREFILLED FROM BOUNCE SETUP";
    case "theta":
    case "theta-harvester":
      return "PREFILLED FROM THETA HARVESTER";
    default:
      return "PREFILLED FROM LINK";
  }
}

const StrikeRow = memo(function StrikeRow({
  ticker,
  expiry,
  strike,
  callKey,
  putKey,
  callData,
  putData,
  tickerData,
  isAtm,
  onClickCall,
  onClickPut,
  atmRef,
  sideFilter,
  riskFreeRate,
  staged,
  currentPrice,
  callColumns,
  putColumns,
}: {
  ticker: string;
  expiry: string;
  strike: number;
  callKey: string;
  putKey: string;
  callData: PriceData | undefined;
  putData: PriceData | undefined;
  tickerData: PriceData | undefined;
  isAtm: boolean;
  onClickCall: (strike: number, action: "BUY" | "SELL") => void;
  onClickPut: (strike: number, action: "BUY" | "SELL") => void;
  atmRef?: React.Ref<HTMLTableRowElement>;
  sideFilter: "both" | "calls" | "puts";
  riskFreeRate: number;
  /** Which sides of THIS strike are staged in the ticket. */
  staged?: { call: boolean; put: boolean };
  currentPrice: number | null;
  callColumns: readonly ChainColumn[];
  putColumns: readonly ChainColumn[];
}) {
  // Black-Scholes implied (theoretical) per-share price. Reuses the same
  // resolver the dashboard PositionTable uses — same S, σ, K, T, r precedence.
  // contracts is set to 1 because we display per-share, not notional. Its
  // inputs also price rho, which IB does not publish. Deps are the PriceData
  // entries this leg actually reads so a tick on another strike does not
  // reprice the rest of the ladder (PERF-032).
  const tickerKey = ticker.toUpperCase();
  const callBs = useMemo(
    () =>
      computeLegImpliedValue(
        { ticker, expiry, strike, type: "Call", direction: "LONG", contracts: 1 },
        {
          ...(tickerData ? { [tickerKey]: tickerData } : {}),
          ...(callData ? { [callKey]: callData } : {}),
        },
        { riskFreeRate },
      ),
    [ticker, tickerKey, expiry, strike, callKey, callData, tickerData, riskFreeRate],
  );
  const putBs = useMemo(
    () =>
      computeLegImpliedValue(
        { ticker, expiry, strike, type: "Put", direction: "LONG", contracts: 1 },
        {
          ...(tickerData ? { [tickerKey]: tickerData } : {}),
          ...(putData ? { [putKey]: putData } : {}),
        },
        { riskFreeRate },
      ),
    [ticker, tickerKey, expiry, strike, putKey, putData, tickerData, riskFreeRate],
  );

  // Bidirectional reference: a leg staged in the ticket stays visible in the
  // chain row it came from, per side.
  const callTint = staged?.call ? " chain-cell--staged-call" : currentPrice != null && strike < currentPrice ? " chain-cell--itm" : "";
  const putTint = staged?.put ? " chain-cell--staged-put" : currentPrice != null && strike > currentPrice ? " chain-cell--itm" : "";
  const rowClass = `chain-row ${isAtm ? "chain-row-atm" : ""}`;
  const showCalls = sideFilter !== "puts";
  const showPuts = sideFilter !== "calls";

  return (
    <tr className={rowClass} ref={atmRef} data-strike={strike}>
      {/* Call side */}
      {showCalls && callColumns.map((col) => (
        <ChainCell
          key={col.key}
          col={col}
          side="call"
          strike={strike}
          data={callData ?? null}
          bs={callBs}
          tint={callTint}
          onClick={onClickCall}
        />
      ))}

      {/* Strike */}
      <td className={`chain-cell chain-strike ${isAtm ? "chain-strike-atm" : ""}`}>
        {fmtPrice(strike)}
      </td>

      {/* Put side */}
      {showPuts && putColumns.map((col) => (
        <ChainCell
          key={col.key}
          col={col}
          side="put"
          strike={strike}
          data={putData ?? null}
          bs={putBs}
          tint={putTint}
          onClick={onClickPut}
        />
      ))}
    </tr>
  );
});

const fmtFixed = (v: number | null | undefined, digits: number) => (v != null ? v.toFixed(digits) : "");
const fmtVolPct = (v: number | null | undefined) => (v != null ? (v * 100).toFixed(1) : "");
const fmtOptPrice = (v: number | null | undefined) => (v != null ? fmtPrice(v) : "");

function ChainCell({
  col,
  side,
  strike,
  data,
  bs,
  tint,
  onClick,
}: {
  col: ChainColumn;
  side: "call" | "put";
  strike: number;
  data: PriceData | null;
  bs: ImpliedValueResult;
  tint: string;
  onClick: (strike: number, action: "BUY" | "SELL") => void;
}) {
  const sideLabel = side === "call" ? "call" : "put";
  const base = { "data-col": `${side}-${col.key}` };
  const bid = data?.bid;
  const ask = data?.ask;

  switch (col.key) {
    case "bid":
    case "mid":
    case "ask": {
      const value = col.key === "bid" ? bid : col.key === "ask" ? ask : bid != null && ask != null ? (bid + ask) / 2 : null;
      const action = col.key === "bid" ? "SELL" : "BUY";
      return (
        <td
          {...base}
          className={`chain-cell chain-${col.key} chain-clickable${tint}`}
          data-testid={col.key === "mid" && side === "call" ? `chain-call-mid-${strike}` : undefined}
          onClick={() => onClick(strike, action)}
          title={`${action === "SELL" ? "Sell" : "Buy"} ${sideLabel}`}
        >
          {value != null ? fmtPrice(value) : "---"}
        </td>
      );
    }
    case "implied":
      return (
        <td {...base} className={`chain-cell chain-implied${tint}`} title={col.title}>
          {fmtOptPrice(bs.perContract)}
        </td>
      );
    case "rho": {
      const rho = bs.inputs ? bsRho({ ...bs.inputs, type: side === "call" ? "Call" : "Put" }) : null;
      return <td {...base} className={`chain-cell chain-greek${tint}`}>{fmtFixed(rho, 3)}</td>;
    }
    case "delta":
      return <td {...base} className={`chain-cell chain-greek${tint}`}>{fmtFixed(data?.delta, 2)}</td>;
    case "gamma":
      return <td {...base} className={`chain-cell chain-greek${tint}`}>{fmtFixed(data?.gamma, 4)}</td>;
    case "theta":
      return <td {...base} className={`chain-cell chain-greek${tint}`}>{fmtFixed(data?.theta, 3)}</td>;
    case "vega":
      return <td {...base} className={`chain-cell chain-greek${tint}`}>{fmtFixed(data?.vega, 3)}</td>;
    case "iv":
      return <td {...base} className={`chain-cell chain-iv${tint}`}>{fmtVolPct(data?.impliedVol)}</td>;
    case "bidIv":
      return <td {...base} className={`chain-cell chain-iv${tint}`}>{fmtVolPct(data?.bidIv)}</td>;
    case "askIv":
      return <td {...base} className={`chain-cell chain-iv${tint}`}>{fmtVolPct(data?.askIv)}</td>;
    case "model":
      return <td {...base} className={`chain-cell chain-implied${tint}`}>{fmtOptPrice(data?.optPrice)}</td>;
    case "volume":
      return <td {...base} className={`chain-cell chain-vol${tint}`}>{data?.volume != null ? data.volume.toLocaleString() : ""}</td>;
    case "last":
      return <td {...base} className={`chain-cell chain-last${tint}`}>{fmtOptPrice(data?.last)}</td>;
  }
}

function ChainColgroup({ callCount, putCount, sideFilter }: { callCount: number; putCount: number; sideFilter: SideFilter }) {
  return (
    <colgroup>
      {sideFilter !== "puts" && Array.from({ length: callCount }, (_, index) => <col key={`call-${index}`} />)}
      <col className="chain-anchor-strike-col" />
      {sideFilter !== "calls" && Array.from({ length: putCount }, (_, index) => <col key={`put-${index}`} />)}
    </colgroup>
  );
}

export function chainOrderSubmitPermitted(
  isValidPrice: boolean,
  riskState: { okToSubmit: boolean } | null,
  isCombo: boolean,
  isDebit: boolean | null,
): boolean {
  return isValidPrice
    && riskState?.okToSubmit === true
    && (!isCombo || isDebit !== null);
}

function OrderBuilder({
  ticker,
  legs,
  prices,
  spot,
  riskFreeRate,
  portfolio,
  builderRef,
  prefillLabel,
  onRemoveLeg,
  onUpdateLeg,
  onClearLegs,
}: {
  ticker: string;
  legs: OrderLeg[];
  prices: Record<string, PriceData>;
  spot?: number | null;
  riskFreeRate?: number;
  portfolio?: PortfolioData | null;
  builderRef?: Ref<HTMLDivElement>;
  prefillLabel?: string | null;
  onRemoveLeg: (id: string) => void;
  onUpdateLeg: (id: string, updates: Partial<OrderLeg>) => void;
  onClearLegs: () => void;
}) {
  const [tif, setTif] = useState<"DAY" | "GTC">("DAY");
  const [limitPrice, setLimitPrice] = useState("");
  const [priceManuallySet, setPriceManuallySet] = useState(false);
  const [loading, setLoading] = useState(false);
  const inFlightRef = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const orderActions = useOrderActionsOptional();

  const isCombo = legs.length > 1;
  const normalizedOrder = useMemo(() => (isCombo ? normalizeComboOrder(legs) : null), [isCombo, legs]);
  const pricingLegs = normalizedOrder?.legs ?? legs;
  const structureKey = useMemo(() => getOrderBuilderStructureKey(legs), [legs]);
  const lastStructureKeyRef = useRef("");
  const structure = detectStructure(legs);
  const netPrice = computeNetPrice(pricingLegs, prices);
  const isDebit = netPrice != null ? netPrice > 0 : null;
  const totalQty = normalizedOrder?.quantity ?? (legs.length > 0 ? legs[0].quantity : 1);

  const parsedPrice = parseFloat(limitPrice);
  const isValidPrice = !isNaN(parsedPrice) && (isCombo ? parsedPrice !== 0 : parsedPrice > 0);
  const signedLimitPrice = Number.isFinite(parsedPrice)
    ? isDebit === null
      ? parsedPrice
      : isDebit
        ? Math.abs(parsedPrice)
        : -Math.abs(parsedPrice)
    : NaN;

  // The exact request Transmit would send right now. Verify arms for ITS key;
  // a quote tick, a leg added / flipped / removed by the chain, a URL
  // prefill, a TIF or price edit all change the key and disarm (§1 #8).
  const orderBody = useMemo(() => {
    if (legs.length === 0 || !isValidPrice) return null;
    if (isCombo) {
      const comboOrder = normalizedOrder ?? normalizeComboOrder(legs);
      return {
        type: "combo",
        symbol: ticker,
        action: getComboEntryAction(comboOrder.legs),
        quantity: totalQty,
        limitPrice: signedLimitPrice,
        tif,
        legs: comboOrder.legs.map((l) => ({
          symbol: ticker,
          secType: "OPT",
          expiry: normalizeOptionExpiry(l.expiry) ?? l.expiry,
          strike: l.strike,
          right: l.right === "C" ? "CALL" : "PUT",
          action: l.action,
          ratio: l.quantity,
          ...(l.limitPrice != null ? { limitPrice: l.limitPrice } : {}),
        })),
      };
    }
    return {
      type: "option",
      symbol: ticker,
      action: legs[0].action,
      quantity: legs[0].quantity,
      limitPrice: parsedPrice,
      tif,
      expiry: normalizeOptionExpiry(legs[0].expiry) ?? legs[0].expiry,
      strike: legs[0].strike,
      right: legs[0].right === "C" ? "CALL" : "PUT",
    };
  }, [legs, isValidPrice, isCombo, normalizedOrder, ticker, totalQty, signedLimitPrice, tif, parsedPrice]);
  const payloadKey = useMemo(
    () => (orderBody == null ? null : canonicalPayloadKey({ url: "/api/orders/place", body: orderBody })),
    [orderBody],
  );
  const confirm = useArmedConfirm(payloadKey);
  const confirmStep = confirm.armed;
  const { arm, disarm } = confirm;

  // For BID/MID/ASK quote, always use ratio-normalized legs (quantity=1 for single leg)
  // so the quote shows per-unit price, not aggregate (e.g. $1.46 not $73.00 for 50 contracts)
  const quotingLegs = useMemo(() => {
    if (legs.length === 0) return legs;
    return normalizeComboOrder(legs).legs;
  }, [legs]);

  // Compute net BID / ASK / MID from leg WS prices
  const netPrices = useMemo(() => {
    return computeNetOptionQuote(quotingLegs, prices, ticker);
  }, [quotingLegs, prices, ticker]);

  const signedNetPrice = useCallback((value: number | null) => {
    if (value == null) return null;
    // Single-leg orders carry a positive premium (the price you pay/receive
    // for that one option). Sign-flipping is a combo-only concept for
    // expressing net debit/credit. Forcing positive here keeps BID/MID/ASK
    // quote buttons positive, the auto-populated limit positive, and the
    // `isValidPrice` (parsedPrice > 0) check satisfied.
    if (!isCombo) return Math.abs(value);
    return value;
  }, [isCombo]);

  const signedNetPrices = useMemo(() => {
    return {
      // A single SELL leg's net book is -ask/-bid. Restore the contract's
      // native bid/ask sides before making its per-option premium positive.
      bid: signedNetPrice(!isCombo && legs[0]?.action === "SELL" ? netPrices.ask : netPrices.bid),
      mid: signedNetPrice(netPrices.mid),
      ask: signedNetPrice(!isCombo && legs[0]?.action === "SELL" ? netPrices.bid : netPrices.ask),
    };
  }, [netPrices.bid, netPrices.mid, netPrices.ask, signedNetPrice, isCombo, legs]);

  // One quote for whatever is being ticketed: the contract's own book for a
  // single leg, the net combo book wrapped as a PriceData for a spread. Both
  // feed the same shared quote-telemetry model.
  const quotePriceData = useMemo((): PriceData | null => {
    if (legs.length === 0) return null;
    if (isCombo) {
      const { bid, ask, mid } = signedNetPrices;
      if (bid == null || ask == null) return null;
      return comboQuotePriceData({ symbol: ticker, bid, ask, last: mid, timestamp: netPrices.asOf });
    }
    const leg = legs[0];
    return prices[optionKey({
      symbol: ticker,
      expiry: leg.expiry,
      strike: leg.strike,
      right: leg.right,
    })] ?? null;
  }, [legs, isCombo, signedNetPrices, netPrices.asOf, prices, ticker]);

  const quoteLabel = useMemo(() => {
    if (legs.length === 0) return "";
    if (isCombo) return `${ticker}${structure ? ` ${structure}` : ""} NET`;
    const leg = legs[0];
    return `${ticker} ${formatExpiry(leg.expiry)} $${leg.strike} ${leg.right === "C" ? "Call" : "Put"}`;
  }, [legs, isCombo, ticker, structure]);

  useEffect(() => {
    if (structureKey === lastStructureKeyRef.current) return;
    lastStructureKeyRef.current = structureKey;
    setPriceManuallySet(false);
    if (!structureKey) {
      setLimitPrice("");
    }
  }, [structureKey]);

  // Auto-populate limit price to mid when prices first become available.
  // Frozen while armed: the reviewed price is the one that goes out.
  useEffect(() => {
    if (confirmStep) return;
    if (!priceManuallySet && signedNetPrices.mid != null) {
      setLimitPrice(signedNetPrices.mid.toFixed(2));
    }
  }, [signedNetPrices.mid, priceManuallySet, structureKey, confirmStep]);

  // Build the chokepoint input. All risk math + portfolio augmentation now
  // lives in `useOrderRisk` (called by `<OrderRiskGate>` below). The chain
  // hands raw user-entered legs in; the gate folds coverage, fixes per-combo
  // ratios, applies `netPremiumAdjustment` for stock-backed covered calls.
  // The old in-line augmentation + computeOrderRisk has moved behind
  // `@/lib/order/risk` and is ESLint-banned at every call site outside that
  // module. See `tasks/order-risk-chokepoint-refactor.md`.
  const riskInput: OrderRiskInput | null = useMemo(() => {
    if (!isValidPrice) return null;
    const totalCost = parsedPrice * totalQty * 100;
    const description = `${structure || "Option"} @ ${fmtPrice(parsedPrice)}`;
    // Single-leg orders: debit/credit is STRUCTURALLY determined by action,
    // not by the WS net-price probe. SELL → receive premium → credit;
    // BUY → pay premium → debit. Falling back on `isDebit` (computed from
    // `computeNetPrice` on live WS quotes) breaks on weekends / off-hours
    // when bid/ask are null and `isDebit` is `null` — the old code then
    // defaulted to treating the order as a debit and the resulting risk
    // numbers came out with a flipped credit sign (Max Loss = abs(credit)
    // instead of $0). For multi-leg combos `isDebit` is still meaningful
    // because structure determines the sign.
    const isCredit = isCombo
      ? isDebit === false
      : legs[0]?.action === "SELL";
    const netPremium = isCredit ? -Math.abs(parsedPrice) : parsedPrice;
    // `ChainOrderLeg.quantity` MUST be the raw user-entered contract count
    // (see `augmentOrderLegsWithPortfolioCoverage`'s docblock). The augmenter
    // computes the per-combo ratio itself via `gcd(quantities)`.
    //
    // Regression 2026-05-27 (VIX bull call spread): passing `normalizedOrder.legs`
    // here handed in ratio quantities (e.g. 1/1 for a 500/500 spread). The
    // augmenter then computed `comboQuantity = gcd(1, 1) = 1`, collapsing the
    // 500-contract aggregate into per-combo dollars ($880 / $120 instead of
    // $440k / $60k). Always source from raw `legs`. Multi-leg fuzz property
    // P3b in `tests/fuzz/order-risk.fuzz.test.ts` pins the contract going
    // forward.
    const chainLegs = legs.map((l) => ({
      action: l.action,
      right: l.right,
      strike: l.strike,
      expiry: l.expiry,
      quantity: Math.max(1, Math.trunc(l.quantity)),
    }));
    return {
      ticker,
      chainLegs,
      netPremium,
      description,
      totalCost: isCredit ? -totalCost : totalCost,
      // Live net quote travels with the input; `useOrderRisk` must not haircut
      // limit-priced max-gain/max-loss with the quoted spread.
      quote: { bid: netPrices.bid, ask: netPrices.ask },
      // Phase-1 margin estimate: thread the already-resolved underlying spot so
      // a naked single-leg short surfaces a Reg-T requirement (not maxLoss).
      underlyingSpot: spot ?? null,
    };
  }, [isValidPrice, parsedPrice, totalQty, structure, isCombo, isDebit, legs, ticker, netPrices.bid, netPrices.ask, spot]);

  // Pull the resolved state for the coverage chip + (later) submit gating.
  // Calling `useOrderRisk` directly here is equivalent to the gate; the gate
  // wraps both the hook and the summary render below.
  // Per-combo legs for the exact expiry payoff. Ratio-normalised so the curve
  // describes ONE combo. Breakevens are price levels, so they are the same
  // at any lot size; the panel's dollar cells are order totals.
  const payoffLegs = useMemo(
    () =>
      quotingLegs.map((leg) => ({
        action: leg.action as "BUY" | "SELL",
        right: leg.right as "C" | "P",
        strike: leg.strike,
        quantity: leg.quantity,
      })),
    [quotingLegs],
  );

  const riskState = useOrderRisk(riskInput, portfolio);
  const closeOutAction = riskState?.summary.closeOutAction ?? null;
  const transmitLabel =
    closeOutAction === "SELL" ? "Sell to Close"
    : closeOutAction === "BUY" ? "Buy to Close"
    : structure || "Order";
  const submitPermitted = chainOrderSubmitPermitted(isValidPrice, riskState, isCombo, isDebit);

  /**
   * The acknowledgement an operator gives is specific to the order in front of
   * them: it belongs to the armed payload key, so leaving review or changing
   * any part of the order drops it. A quote tick no longer does.
   */
  const riskAcknowledged = confirm.acknowledged;
  const setRiskAcknowledged = confirm.setAcknowledged;

  /**
   * Real figures for the acknowledgement, from the same exact payoff the risk
   * block draws — where the position turns loss-making, and what it costs if
   * the underlying goes to zero. Boilerplate would be easier to ignore.
   */
  const unboundedLoss = useMemo(() => {
    if (riskState?.summary.maxLossUnbounded !== true) return null;
    const premium = netPremiumForPayoff(payoffLegs, isCombo, signedLimitPrice);
    const curve = payoffCurve(payoffLegs, premium, { spot: spot ?? 0 });
    const turn = curve.breakevens.length > 0 ? curve.breakevens[curve.breakevens.length - 1] : null;
    const atZero = payoffAtExpiry(payoffLegs, premium, 0) * 100 * (totalQty || 1);
    const parts: string[] = [];
    if (turn != null) parts.push(`Loss grows without limit beyond ${turn.toFixed(2)}`);
    if (Number.isFinite(atZero) && atZero < 0) {
      parts.push(`and reaches ${fmtPrice(Math.abs(atZero))} at zero`);
    }
    return { sentence: parts.length > 0 ? `${parts.join(" ")}.` : "Loss grows without limit." };
  }, [riskState, payoffLegs, isCombo, signedLimitPrice, spot, totalQty]);

  /** Bounded risk needs no acknowledgement; unbounded risk needs an explicit one. */
  const transmitArmed = unboundedLoss == null || riskAcknowledged;

  const handlePlace = useCallback(async () => {
    if (!confirmStep) {
      if (!submitPermitted) return;
      arm();
      return;
    }
    if (!submitPermitted || orderBody == null) return;
    // Defence in depth: the disabled button is UI, this is the actual gate.
    // An unbounded-risk order never reaches the wire unacknowledged.
    if (!transmitArmed) return;
    // `loading` is state, so it is not visible to a second call in the same
    // tick; the ref is what actually stops a double-send (R-281).
    if (inFlightRef.current) return;
    inFlightRef.current = true;

    setLoading(true);
    setError(null);

    try {
      const res = await fetch("/api/orders/place", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(orderBody),
      });
      const json = await res.json();
      if (!res.ok) {
        setError(json.error || "Order placement failed");
      } else {
        const feedback = placeOrderFeedback(json, `Order placed: ${structure || "Option"} on ${ticker}`);
        orderActions?.pushNotification({ type: feedback.tone, message: feedback.message });
        disarm();
      }
    } catch {
      setError("Network error placing order");
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  }, [
    confirmStep,
    arm,
    disarm,
    orderActions,
    ticker,
    orderBody,
    structure,
    submitPermitted,
    transmitArmed,
  ]);

  // OrderPriceStrip prices (combo) or single-leg signed mid
  const stripPrices = useMemo(() => {
    const { bid, ask, mid } = signedNetPrices;
    if (bid == null || ask == null || mid == null) {
      return { bid: null, mid: null, ask: null, spread: null, spreadPct: null, available: false };
    }
    const spread = ask - bid;
    const midAbs = Math.abs(mid);
    const spreadPct = midAbs > 0 ? (Math.abs(spread) / midAbs) * 100 : null;
    return { bid, mid, ask, spread, spreadPct, available: true };
  }, [signedNetPrices]);

  const selectedQuoteSide = useMemo((): OrderQuoteSide | null => {
    if (!isValidPrice || !Number.isFinite(signedLimitPrice)) return null;
    const sides: OrderQuoteSide[] = ["bid", "mid", "ask"];
    for (const side of sides) {
      const v = signedNetPrices[side];
      if (v != null && Math.abs(v - signedLimitPrice) < 0.005) return side;
    }
    return null;
  }, [isValidPrice, signedLimitPrice, signedNetPrices]);

  const applyQuoteSide = useCallback(
    (side: OrderQuoteSide, value: number) => {
      setLimitPrice(value.toFixed(2));
      setPriceManuallySet(true);
      disarm();
    },
    [disarm],
  );

  const riskTeaser = useMemo(() => {
    if (!isValidPrice || riskState == null) return null;
    const s = riskState.summary;
    const creditDebit =
      isDebit === false
        ? `credit ${fmtPrice(Math.abs(signedLimitPrice))}`
        : isDebit === true
          ? `debit ${fmtPrice(Math.abs(signedLimitPrice))}`
          : fmtPrice(signedLimitPrice);
    const notional = fmtPrice(signedLimitPrice * totalQty * 100);
    let maxPart: string;
    if (s.maxLossUnbounded) {
      maxPart = "max loss UNBOUNDED";
    } else if (s.maxLoss != null && Number.isFinite(s.maxLoss)) {
      maxPart = `max loss ${fmtPrice(s.maxLoss)}`;
    } else if (riskState.coverageStatus === "pending") {
      maxPart = "coverage pending";
    } else {
      maxPart = "max loss --";
    }
    return `${creditDebit} · notional ${notional} · ${maxPart}`;
  }, [isValidPrice, riskState, isDebit, signedLimitPrice, totalQty]);

  if (legs.length === 0) return null;

  return (
    <div
      className="order-builder order-builder--rail"
      ref={builderRef}
      data-prefilled={prefillLabel ? "true" : undefined}
    >
      <div className="order-builder-section order-builder-section--structure">
        <div className="order-builder-header">
          <span className="order-builder-title">
            ORDER BUILDER{closeOutAction != null ? ` : ${transmitLabel}` : structure ? ` : ${structure}` : ""}
          </span>
          <button
            type="button"
            className="btn-secondary order-builder-clear"
            onClick={() => {
              onClearLegs();
              disarm();
              setLimitPrice("");
              setPriceManuallySet(false);
              setError(null);
            }}
          >
            Clear
          </button>
        </div>

        {prefillLabel && (
          <div className="order-builder-prefill order-builder-prefill--chip" role="status">
            {prefillLabel}
          </div>
        )}

        {riskState != null && riskState.coveringLegs.length > 0 && (
          <div className="order-builder-coverage" data-testid="order-builder-coverage">
            COVERED BY HELD{" "}
            {riskState.coveringLegs
              .map((l) =>
                l.type === "Option"
                  ? `LONG ${l.contracts}× $${l.strike} ${l.right === "C" ? "Call" : "Put"}`
                  : `${l.shares.toLocaleString()} shares @ $${l.avgCost.toFixed(2)}`,
              )
              .join(" + ")}
          </div>
        )}

      </div>

      {/* Market: full quote telemetry above the tappable quote surface */}
      {(quotePriceData != null || (isCombo && stripPrices.available)) && (
        <div className="order-builder-section order-builder-section--market">
          <OrderQuoteTelemetry
            priceData={quotePriceData}
            label={quoteLabel}
            density="tight"
          />
          {isCombo && stripPrices.available && (
            <OrderPriceStrip
              prices={stripPrices}
              selected={selectedQuoteSide}
              onSelect={applyQuoteSide}
            />
          )}
        </div>
      )}

      <div className="order-builder-section order-builder-section--analytics">
        <ComboSkewPanel
          ticker={ticker}
          legs={legs}
          prices={prices}
          spot={spot}
          riskFreeRate={riskFreeRate}
          compact
        />
      </div>

      {/* Legs: single editable list (no redundant pills) */}
      <div className="order-builder-section order-builder-section--legs">
        <div className="order-builder-section-label">LEGS</div>
        <div className="order-builder-legs">
          {legs.map((leg) => {
            const key = optionKey({
              symbol: ticker,
              expiry: leg.expiry,
              strike: leg.strike,
              right: leg.right,
            });
            const pd = prices[key];
            const mid = pd?.bid != null && pd?.ask != null ? (pd.bid + pd.ask) / 2 : null;
            const legPrice = leg.priceManuallySet || mid == null ? leg.limitPrice : mid;

            return (
              <div key={leg.id} className="order-builder-leg" data-testid="order-builder-leg">
                <button
                  type="button"
                  className={`order-builder-leg-action ${leg.action === "BUY" ? "order-builder-leg-action--buy" : "order-builder-leg-action--sell"}`}
                  onClick={() => {
                    onUpdateLeg(leg.id, { action: leg.action === "BUY" ? "SELL" : "BUY" });
                    disarm();
                  }}
                  title="Toggle buy/sell"
                >
                  {leg.action}
                </button>
                <span
                  className="order-builder-leg-contract"
                  title={`${ticker} ${formatExpiry(leg.expiry)} ${leg.quantity}x $${leg.strike} ${leg.right === "C" ? "Call" : "Put"}`}
                >
                  {leg.quantity}x ${leg.strike} {leg.right === "C" ? "Call" : "Put"}
                </span>
                <span className="order-builder-leg-expiry">{formatExpiry(leg.expiry)}</span>
                <span className="order-builder-leg-mid" title="Leg mid">
                  {mid != null ? fmtPrice(mid) : "--"}
                </span>
                <input
                  className="order-input order-builder-leg-qty"
                  type="number"
                  min="1"
                  step="1"
                  value={leg.quantity}
                  aria-label="Quantity"
                  onChange={(e) => {
                    const v = parseInt(e.target.value, 10);
                    if (v > 0) {
                      onUpdateLeg(leg.id, { quantity: v });
                      disarm();
                    }
                  }}
                />
                {isCombo && (
                  <div className="order-builder-leg-limit">
                    <span className="order-builder-leg-limit-prefix">$</span>
                    <input
                      className="order-input"
                      type="number"
                      min="0.01"
                      step="0.01"
                      value={legPrice == null ? "" : legPrice}
                      aria-label="Leg limit"
                      onChange={(e) => {
                        const v = parseFloat(e.target.value);
                        onUpdateLeg(leg.id, {
                          limitPrice: Number.isFinite(v) ? v : null,
                          priceManuallySet: true,
                        });
                        setPriceManuallySet(true);
                        disarm();
                      }}
                    />
                  </div>
                )}
                <button
                  type="button"
                  className="order-builder-leg-remove"
                  onClick={() => {
                    onRemoveLeg(leg.id);
                    disarm();
                  }}
                  title="Remove leg"
                >
                  ×
                </button>
              </div>
            );
          })}
        </div>
      </div>

      {/* Ticket: limit, TIF, risk teaser, submit */}
      <div className="order-builder-section order-builder-section--ticket">
        <div className="order-builder-net">
          <div className="order-field order-builder-limit-field">
            <label className="order-label">
              Limit price ({isDebit ? "net debit" : "net credit"})
            </label>
            <div className="modify-price-input-row">
              <span className="modify-price-prefix">$</span>
              <input
                className="modify-price-input"
                type="number"
                step="0.01"
                min={isCombo ? "-100000" : "0.01"}
                value={limitPrice}
                onChange={(e) => {
                  setLimitPrice(e.target.value);
                  setPriceManuallySet(true);
                  disarm();
                }}
                placeholder="0.00"
              />
            </div>
            {/* Single-leg: no top strip; keep compact quote chips */}
            {!isCombo && (
              <div className="modify-quick-buttons">
                <button
                  type="button"
                  className="btn-quick"
                  disabled={signedNetPrices.bid == null}
                  onClick={() => {
                    if (signedNetPrices.bid != null) applyQuoteSide("bid", signedNetPrices.bid);
                  }}
                >
                  BID{signedNetPrices.bid != null ? ` ${signedNetPrices.bid.toFixed(2)}` : ""}
                </button>
                <button
                  type="button"
                  className="btn-quick"
                  disabled={signedNetPrices.mid == null}
                  onClick={() => {
                    if (signedNetPrices.mid != null) applyQuoteSide("mid", signedNetPrices.mid);
                  }}
                >
                  MID{signedNetPrices.mid != null ? ` ${signedNetPrices.mid.toFixed(2)}` : ""}
                </button>
                <button
                  type="button"
                  className="btn-quick"
                  disabled={signedNetPrices.ask == null}
                  onClick={() => {
                    if (signedNetPrices.ask != null) applyQuoteSide("ask", signedNetPrices.ask);
                  }}
                >
                  ASK{signedNetPrices.ask != null ? ` ${signedNetPrices.ask.toFixed(2)}` : ""}
                </button>
              </div>
            )}
            {isValidPrice && (
              <span className="order-builder-notional">
                {fmtPrice(signedLimitPrice * totalQty * 100)} notional
              </span>
            )}
          </div>
        </div>

        <div className="order-field order-builder-tif">
          <label className="order-label">Time in force</label>
          <div className="order-builder-tif-seg" role="group" aria-label="Time in force">
            <button
              type="button"
              className={`order-builder-tif-btn${tif === "DAY" ? " order-builder-tif-btn--active" : ""}`}
              onClick={() => setTif("DAY")}
            >
              DAY
            </button>
            <button
              type="button"
              className={`order-builder-tif-btn${tif === "GTC" ? " order-builder-tif-btn--active" : ""}`}
              onClick={() => setTif("GTC")}
            >
              GTC
            </button>
          </div>
        </div>

        <OrderErrorBanner error={error} />

        {/* Risk sits ABOVE the CTA so unbounded loss is read before the button,
            not after it. Presentation only — the gate below remains the
            chokepoint that decides whether the order may be submitted. */}
        {riskState && (
          <TicketRiskBlock
            legs={payoffLegs}
            netPremium={netPremiumForPayoff(payoffLegs, isCombo, signedLimitPrice)}
            spot={spot ?? 0}
            maxGain={riskState.summary.maxGain ?? null}
            maxLoss={riskState.summary.maxLoss ?? null}
            maxLossUnbounded={riskState.summary.maxLossUnbounded === true}
            marginRequirement={riskState.summary.marginImpact?.requirement ?? null}
            fundsAfter={riskState.summary.marginImpact?.availableAfter ?? null}
            total={riskState.summary.totalCost ?? null}
            totalLabel={riskState.summary.totalLabel ?? "TOTAL"}
            isCredit={netPremiumForPayoff(payoffLegs, isCombo, signedLimitPrice) < 0}
            withHeldLegs={riskState.summary.withHeldLegs ?? null}
          />
        )}

        {confirmStep && (
          <OrderRiskGate
            input={riskInput}
            portfolio={portfolio}
            surface="chain-builder"
            variant="info"
          />
        )}

        {!confirmStep && riskTeaser && (
          <div className="order-builder-risk-teaser" data-testid="order-builder-risk-teaser">
            {riskTeaser}
          </div>
        )}

        {/* Unbounded risk must be acknowledged before transmit arms. This only
            ever ADDS a condition on top of `submitPermitted` — the risk gate
            stays the chokepoint and this can never loosen it. */}
        {confirmStep && unboundedLoss && (
          <div className="ticket-unbounded" data-testid="ticket-unbounded-warning">
            <label className="ticket-unbounded-row">
              <input
                type="checkbox"
                data-testid="ticket-unbounded-ack"
                checked={riskAcknowledged}
                onChange={(e) => setRiskAcknowledged(e.target.checked)}
              />
              <span>
                MAX LOSS UNBOUNDED. {unboundedLoss.sentence} Acknowledge to enable transmit.
              </span>
            </label>
          </div>
        )}

        <div className="order-submit order-builder-submit">
          {confirmStep ? (
            <div className="order-confirm-row">
              <button
                type="button"
                className="btn-secondary"
                data-testid="ticket-back"
                onClick={disarm}
                disabled={loading}
              >
                Back
              </button>
              <button
                type="button"
                className={`btn-primary ${isDebit === false ? "btn-danger" : ""}`}
                data-testid="ticket-transmit"
                onClick={handlePlace}
                disabled={loading || !submitPermitted || !transmitArmed}
              >
                {loading
                  ? "Transmitting..."
                  : transmitArmed
                    ? `Transmit ${transmitLabel}`
                    : "Transmit: awaiting acknowledgement"}
              </button>
            </div>
          ) : (
            <>
              <button
                type="button"
                className="btn-primary order-builder-place"
                data-testid="ticket-verify"
                onClick={handlePlace}
                disabled={!submitPermitted}
              >
                Verify order →
              </button>
              <div className="ticket-step-hint">
                <span>STEP 1 OF 2 · TRANSMIT FOLLOWS REVIEW</span>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export default function OptionsChainTab({
  ticker,
  prices,
  tickerPriceData,
  focusPosition = null,
  focusPositionRequested = false,
  portfolio = null,
}: OptionsChainTabProps) {
  const [expirations, setExpirations] = useState<string[]>([]);
  const [selectedExpiry, setSelectedExpiry] = useState<string | null>(null);
  const [strikes, setStrikes] = useState<number[]>([]);
  const [loadingExpiries, setLoadingExpiries] = useState(false);
  const [loadingStrikes, setLoadingStrikes] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [orderLegs, setOrderLegs] = useState<OrderLeg[]>([]);

  /**
   * Strikes staged in the ticket, per side. Drives the chain tint so the
   * operator can see which contracts are in the order without reading the
   * ticket back. Keyed by strike; a call and a put at the same strike are
   * tracked separately.
   */
  const stagedSides = useMemo(() => {
    const map = new Map<number, { call: boolean; put: boolean }>();
    for (const leg of orderLegs) {
      const current = map.get(leg.strike) ?? { call: false, put: false };
      if (leg.right === "C") current.call = true;
      if (leg.right === "P") current.put = true;
      map.set(leg.strike, current);
    }
    return map;
  }, [orderLegs]);

  // Filter state is deep-linked into the URL (?expiry=&side=&strikes=) — seed
  // from the URL on mount, write back on change. See useChainUrlState.
  const chainUrl = useChainUrlState();
  const searchParams = useSearchParams();
  const [strikesPerSide, setStrikesPerSide] = useState(() => chainUrl.initialStrikes);
  const [sideFilter, setSideFilter] = useState<SideFilter>(() => chainUrl.initialSide);
  const chainColumnVisibility = useColumnVisibility(CHAIN_COLUMNS_TABLE_ID, CHAIN_COLUMN_DEFAULTS);
  const callColumns = useMemo(() => visibleChainColumns(chainColumnVisibility.visible, "call"), [chainColumnVisibility.visible]);
  const putColumns = useMemo(() => visibleChainColumns(chainColumnVisibility.visible, "put"), [chainColumnVisibility.visible]);
  const chainColumnCount = (sideFilter !== "puts" ? callColumns.length : 0) + (sideFilter !== "calls" ? putColumns.length : 0);
  const { isMobile, hasMounted } = useViewport();
  const showMobileChain = isMobile && hasMounted;
  const riskFreeRate = useRiskFreeRate();
  const upperPaneRef = useRef<HTMLDivElement>(null);
  const lowerPaneRef = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLDivElement>(null);
  const initialFocusAppliedRef = useRef(false);
  const appliedLegsParamRef = useRef<string | null>(null);
  const orderBuilderRef = useRef<HTMLDivElement>(null);
  const [prefillLabel, setPrefillLabel] = useState<string | null>(null);
  // Set when a deep link named a contract the chain cannot serve. The operator
  // sees why the ticket is empty instead of a silently different ticket.
  const [prefillUnavailable, setPrefillUnavailable] = useState<string | null>(null);

  const focusedExpiry = useMemo(
    // Stock snapshots have no expiry. Only an actual option date may focus
    // the chain; a held equity keeps the usual available-expiry selection.
    () => (typeof focusPosition?.expiry === "string" ? normalizeOptionExpiry(focusPosition.expiry) : null),
    [focusPosition],
  );

  // Background prefetch of all expirations for instant switching
  const { cacheStrikes, getCachedStrikes } = useChainPrefetch(
    ticker,
    expirations,
    selectedExpiry,
  );

  // Fetch expirations on mount
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 15_000);
    initialFocusAppliedRef.current = false;
    appliedLegsParamRef.current = null;
    setPrefillLabel(null);
    setPrefillUnavailable(null);
    setLoadingExpiries(true);
    setError(null);

    fetch(`/api/options/expirations?symbol=${encodeURIComponent(ticker)}`, {
      cache: "no-store",
      signal: controller.signal,
    })
      .then((res) => res.json())
      .then((data) => {
        if (cancelled) return;
        if (data.error) {
          setError(optionFetchErrorMessage(data, "Option expirations unavailable"));
          setLoadingExpiries(false);
          return;
        }
        const exps: string[] = data.expirations ?? [];
        setExpirations(exps);
        setLoadingExpiries(false);
      })
      .catch(() => {
        if (!cancelled) {
          setError("Failed to fetch expirations");
          setLoadingExpiries(false);
        }
      })
      .finally(() => {
        clearTimeout(timeoutId);
      });

    return () => {
      cancelled = true;
      clearTimeout(timeoutId);
      controller.abort();
    };
  }, [ticker]);

  useEffect(() => {
    if (initialFocusAppliedRef.current) return;
    if (expirations.length === 0) return;
    // A requested position may still be loading. Once a stock snapshot is
    // present, its absent option expiry must not block the available chain.
    if (focusPositionRequested && !focusPosition) return;

    // Priority: explicit URL deep-link > focused position > first >=7 DTE > first.
    // URL expiry arrives dashed (2026-07-17); compare in compact internal form.
    const urlExpiryCompact = chainUrl.urlExpiry ? normalizeOptionExpiry(chainUrl.urlExpiry) : null;
    const nextExpiry =
      (urlExpiryCompact && expirations.includes(urlExpiryCompact) ? urlExpiryCompact : null) ??
      (focusedExpiry && expirations.includes(focusedExpiry) ? focusedExpiry : null) ??
      expirations.find((expiry) => daysToExpiry(expiry) >= 7) ??
      expirations[0] ??
      null;

    if (nextExpiry) {
      setSelectedExpiry(nextExpiry);
    }
    initialFocusAppliedRef.current = true;
  }, [expirations, focusPosition, focusPositionRequested, focusedExpiry, chainUrl.urlExpiry]);

  useEffect(() => {
    const signature = chainUrl.legsParamRaw ?? "";
    if (!selectedExpiry || !signature || chainUrl.urlLegs.length === 0) return;
    if (appliedLegsParamRef.current === signature) return;

    const requestedExpiry = chainUrl.urlExpiry ? normalizeOptionExpiry(chainUrl.urlExpiry) : null;
    if (requestedExpiry && requestedExpiry !== selectedExpiry) {
      // R-378: the requested expiry is not what the chain resolved to. BURN the
      // signature — leaving it unconsumed lets this same prefill apply on a later
      // render, once syncUrl has rewritten ?expiry to the fallback and the
      // mismatch test above passes against an expiry the link never named.
      appliedLegsParamRef.current = signature;
      setPrefillUnavailable(
        `PREFILL CONTRACT UNAVAILABLE: ${formatExpiry(requestedExpiry)} IS NOT LISTED FOR ${ticker}`,
      );
      return;
    }

    // R-413: a strike the venue does not list renders a phantom leg with no
    // quote. Wait for the chain to load, then require every requested strike.
    if (strikes.length === 0) return;
    const missing = chainUrl.urlLegs
      .filter((leg) => !strikes.includes(leg.strike))
      .map((leg) => leg.strike);
    if (missing.length > 0) {
      appliedLegsParamRef.current = signature;
      setPrefillUnavailable(
        `PREFILL CONTRACT UNAVAILABLE: STRIKE ${missing.join(", ")} NOT LISTED FOR ${formatExpiry(selectedExpiry)}`,
      );
      return;
    }

    const nextLegs: OrderLeg[] = chainUrl.urlLegs.map((leg) => ({
      id: `${ticker}_${selectedExpiry}_${leg.strike}_${leg.right}`,
      action: leg.action,
      right: leg.right,
      strike: leg.strike,
      expiry: selectedExpiry,
      quantity: leg.quantity,
      limitPrice: null,
      priceManuallySet: false,
    }));

    setOrderLegs(nextLegs);
    setPrefillLabel(prefillLabelForSource(searchParams?.get("src")));
    setPrefillUnavailable(null);
    appliedLegsParamRef.current = signature;
  }, [ticker, selectedExpiry, strikes, chainUrl.legsParamRaw, chainUrl.urlExpiry, chainUrl.urlLegs, searchParams]);

  useEffect(() => {
    if (!prefillLabel || orderLegs.length === 0) return;
    const scrollToBuilder = () => {
      orderBuilderRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    };
    if (typeof window.requestAnimationFrame !== "function") {
      scrollToBuilder();
      return;
    }
    const raf = window.requestAnimationFrame(scrollToBuilder);
    return () => window.cancelAnimationFrame(raf);
  }, [prefillLabel, orderLegs.length]);

  // Write filter state → URL after commit (preserves tab + other params).
  // Gated until the initial expiry has been resolved so we don't strip a
  // deep-linked ?expiry before it's been validated against the expiry list.
  useEffect(() => {
    if (!initialFocusAppliedRef.current) return;
    chainUrl.syncUrl({ selectedExpiry, side: sideFilter, strikes: strikesPerSide });
    // Depend on the memoized `chainUrl.syncUrl`, NOT the whole `chainUrl` object
    // (recreated every render — would run this effect each render). syncUrl is
    // stable except when the URL/router actually changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedExpiry, sideFilter, strikesPerSide, chainUrl.syncUrl]);

  // Reconcile from external URL changes (back/forward, manual edit) for the
  // mount-seeded filters, mirroring useNewsfeedTagFilter. setState to the same
  // value is a no-op, so this never loops with the write effect above.
  useEffect(() => {
    setSideFilter(parseSideParam(chainUrl.sideParamRaw));
  }, [chainUrl.sideParamRaw]);
  useEffect(() => {
    setStrikesPerSide(parseStrikesParam(chainUrl.strikesParamRaw));
  }, [chainUrl.strikesParamRaw]);

  // Fetch strikes when expiry changes — check prefetch cache first
  useEffect(() => {
    if (!selectedExpiry) return;
    setError(null);

    // Use cached strikes if available (from background prefetch)
    const cached = getCachedStrikes(selectedExpiry);
    if (cached) {
      setStrikes(cached);
      setLoadingStrikes(false);
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 15_000);
    setLoadingStrikes(true);

    fetch(`/api/options/chain?symbol=${encodeURIComponent(ticker)}&expiry=${selectedExpiry}`, {
      cache: "no-store",
      signal: controller.signal,
    })
      .then((res) => res.json())
      .then((data) => {
        if (cancelled) return;
        if (data.error) {
          setError(optionFetchErrorMessage(data, "Option chain unavailable"));
          setLoadingStrikes(false);
          return;
        }
        const fetchedStrikes: number[] = data.strikes ?? [];
        setStrikes(fetchedStrikes);
        cacheStrikes(selectedExpiry, fetchedStrikes);
        setLoadingStrikes(false);
      })
      .catch(() => {
        if (!cancelled) {
          setError("Failed to fetch strikes");
          setLoadingStrikes(false);
        }
      })
      .finally(() => {
        clearTimeout(timeoutId);
      });

    return () => {
      cancelled = true;
      clearTimeout(timeoutId);
      controller.abort();
    };
    // getCachedStrikes and cacheStrikes are stable refs — omit from deps
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker, selectedExpiry]);

  // Fetch actual previous close when WS last is unavailable (market closed).
  // IB's close tick is the PREVIOUS session's close and can be 2+ days stale
  // on weekends, so we fetch from UW/Yahoo via the previous-close API instead.
  const [prevClose, setPrevClose] = useState<number | null>(null);
  useEffect(() => {
    if (tickerPriceData?.last != null) {
      setPrevClose(null); // live price available, don't need prev close
      return;
    }
    let cancelled = false;
    fetch("/api/previous-close", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols: [ticker] }),
    })
      .then((r) => r.json())
      .then((d) => {
        if (!cancelled && d.closes?.[ticker] != null) {
          setPrevClose(d.closes[ticker]);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [ticker, tickerPriceData?.last]);

  // Determine ATM strike
  const rawCurrentPrice = tickerPriceData?.last ?? prevClose ?? null;
  const currentPrice = rawCurrentPrice != null && Number.isFinite(rawCurrentPrice) ? rawCurrentPrice : null;
  const priceIsClose = tickerPriceData?.last == null && prevClose != null;
  const atmStrike = useMemo(() => {
    if (currentPrice == null) return null;
    return findAtmStrike(strikes, currentPrice);
  }, [currentPrice, strikes]);

  const focusedStrike = useMemo(() => {
    if (!focusPosition || !focusedExpiry || focusedExpiry !== selectedExpiry) return null;
    const positionStrikes = focusPosition.legs
      .map((leg) => leg.strike)
      .filter((strike): strike is number => strike != null && Number.isFinite(strike) && strike > 0);
    if (positionStrikes.length === 0) return null;
    if (currentPrice == null) return positionStrikes[0];

    return positionStrikes.reduce((closest, strike) => (
      Math.abs(strike - currentPrice) < Math.abs(closest - currentPrice) ? strike : closest
    ));
  }, [focusPosition, focusedExpiry, selectedExpiry, currentPrice]);

  const focusKey = JSON.stringify([focusedExpiry, focusPosition?.legs.map(leg => [leg.strike, leg.type, leg.direction]) ?? []]);
  const chainAnchor = useChainAnchor({
    ticker,
    expiry: selectedExpiry,
    strikes,
    currentPrice,
    strikesPerSide,
    focusKey,
    focusStrike: focusedStrike,
  });
  const { anchorPrice, anchorStrike, revision: anchorRevision, markBrowsing, recenter } = chainAnchor;

  // Filter strikes around ATM
  const visibleStrikes = useMemo<ChainStrike[]>(() => {
    if (!selectedExpiry || strikes.length === 0) return [];
    const visible = getVisibleStrikes(strikes, anchorStrike, strikesPerSide);
    return visible.map((strike) => ({
      strike,
      callKey: optionKey({ symbol: ticker, expiry: selectedExpiry, strike, right: "C" }),
      putKey: optionKey({ symbol: ticker, expiry: selectedExpiry, strike, right: "P" }),
    }));
  }, [ticker, selectedExpiry, strikes, anchorStrike, strikesPerSide]);

  const upperStrikes = useMemo(() => visibleStrikes.filter(row => anchorPrice != null && row.strike < anchorPrice), [visibleStrikes, anchorPrice]);
  const lowerStrikes = useMemo(() => visibleStrikes.filter(row => anchorPrice == null || row.strike >= anchorPrice), [visibleStrikes, anchorPrice]);
  const spotMoved = anchorPrice != null && currentPrice != null
    && strikes.findIndex(strike => strike >= anchorPrice) !== strikes.findIndex(strike => strike >= currentPrice);

  // Subscribe visible chain contracts for WS price streaming
  const { setChainContracts } = useTickerDetail();
  useEffect(() => {
    if (!selectedExpiry || visibleStrikes.length === 0) {
      setChainContracts([]);
      return;
    }
    // When showing all strikes, cap WS subscriptions to ±50 around ATM to
    // avoid overwhelming the relay with hundreds of simultaneous ticks.
    const WS_CAP = 50;
    const strikesToStream =
      strikesPerSide === ALL_STRIKES
        ? getVisibleStrikes(strikes, anchorStrike, WS_CAP)
        : visibleStrikes.map((r) => r.strike);
    const streamSet = new Set(strikesToStream);
    const contracts: OptionContract[] = [];
    for (const row of visibleStrikes) {
      if (!streamSet.has(row.strike)) continue;
      contracts.push({ symbol: ticker, expiry: selectedExpiry, strike: row.strike, right: "C" });
      contracts.push({ symbol: ticker, expiry: selectedExpiry, strike: row.strike, right: "P" });
    }
    setChainContracts(contracts);
    return () => setChainContracts([]);
  }, [ticker, selectedExpiry, visibleStrikes, strikesPerSide, strikes, anchorStrike, setChainContracts]);

  const panesReady = !loadingStrikes && !loadingExpiries && !showMobileChain;
  const paneStrikesKey = visibleStrikes.map(row => row.strike).join(",");
  useLayoutEffect(() => {
    if (!panesReady) return;
    if (upperPaneRef.current) upperPaneRef.current.scrollTop = upperPaneRef.current.scrollHeight;
    if (lowerPaneRef.current) lowerPaneRef.current.scrollTop = 0;
  }, [anchorRevision, panesReady, paneStrikesKey]);

  const syncChainScroll = useCallback((event: UIEvent<HTMLDivElement>) => {
    const source = event.currentTarget;
    for (const pane of [upperPaneRef.current, lowerPaneRef.current, headerRef.current]) {
      if (pane && pane !== source && pane.scrollLeft !== source.scrollLeft) pane.scrollLeft = source.scrollLeft;
    }
  }, []);

  // Add leg from chain click
  const handleAddLeg = useCallback(
    (strike: number, right: "C" | "P", action: "BUY" | "SELL") => {
      if (!selectedExpiry) return;
      const id = `${ticker}_${selectedExpiry}_${strike}_${right}`;
      // Toggle: if same leg exists with same action, remove it
      const existing = orderLegs.find((l) => l.id === id);
      if (existing) {
        if (existing.action === action) {
          setOrderLegs((prev) => prev.filter((l) => l.id !== id));
          return;
        }
        // Flip action
        setOrderLegs((prev) =>
          prev.map((l) => (l.id === id ? { ...l, action } : l)),
        );
        return;
      }

      const key = optionKey({ symbol: ticker, expiry: selectedExpiry, strike, right });
      const pd = prices[key];
      const mid = pd?.bid != null && pd?.ask != null ? (pd.bid + pd.ask) / 2 : null;

      setOrderLegs((prev) => [
        ...prev,
        {
          id,
          action,
          right,
          strike,
          expiry: selectedExpiry,
          quantity: 1,
          limitPrice: mid,
          priceManuallySet: false,
        },
      ]);
    },
    [ticker, selectedExpiry, orderLegs, prices],
  );

  const handleCallClick = useCallback(
    (strike: number, action: "BUY" | "SELL") => handleAddLeg(strike, "C", action),
    [handleAddLeg],
  );

  const handlePutClick = useCallback(
    (strike: number, action: "BUY" | "SELL") => handleAddLeg(strike, "P", action),
    [handleAddLeg],
  );

  const handleRemoveLeg = useCallback((id: string) => {
    setOrderLegs((prev) => prev.filter((l) => l.id !== id));
  }, []);

  const handleUpdateLeg = useCallback((id: string, updates: Partial<OrderLeg>) => {
    setOrderLegs((prev) =>
      prev.map((l) => (l.id === id ? { ...l, ...updates } : l)),
    );
  }, []);

  const handleClearLegs = useCallback(() => {
    setOrderLegs([]);
    setPrefillLabel(null);
  }, []);

  // Collect option keys the chain needs subscribed
  // (The parent usePrices hook subscribes based on contracts — we'd need
  //  to lift these up. For now the chain shows WS data if already subscribed.)

  if (loadingExpiries) {
    return (
      <div className="chain-expiry-loading">
        <SpectralLoader label="Loading expirations" />
      </div>
    );
  }

  if (error && expirations.length === 0) {
    return (
      <div style={{ padding: "24px 0", textAlign: "center" }}>
        <RequestError error={error} fallback="The options chain could not be loaded. Try again." />
      </div>
    );
  }

  if (showMobileChain) {
    return (
      <>
      <RequestError error={error} fallback="The options chain could not be loaded. Try again." />
      {prefillUnavailable && (
        <div className="chain-prefill-unavailable" role="status" data-testid="prefill-unavailable">
          {prefillUnavailable}
        </div>
      )}
      <MobileChainLadder
        ticker={ticker}
        expirations={expirations}
        selectedExpiry={selectedExpiry}
        onSelectExpiry={(expiry) => setSelectedExpiry(expiry)}
        visibleStrikes={visibleStrikes}
        atmStrike={atmStrike}
        prices={prices}
        currentPrice={currentPrice}
        anchorPrice={anchorPrice}
        anchorRevision={anchorRevision}
        onRecenter={recenter}
        onBrowse={markBrowsing}
        priceIsClose={priceIsClose}
        loading={loadingStrikes}
        sideFilter={sideFilter}
        onSideFilterChange={setSideFilter}
        strikesPerSide={strikesPerSide}
        onStrikesPerSideChange={setStrikesPerSide}
        orderLegs={orderLegs}
        riskFreeRate={riskFreeRate}
        onAddLeg={handleAddLeg}
        onRemoveLeg={handleRemoveLeg}
        onUpdateLeg={handleUpdateLeg}
        onClearLegs={handleClearLegs}
        portfolio={portfolio ?? null}
      />
      </>
    );
  }

  return (
    <div className={`chain-tab ${styles.chainFirst}`}>
      <RequestError error={error} fallback="The options chain could not be loaded. Try again." />
      {/* Chain column + docked ticket rail. The rail owns the whole deck
          height: the toolbar, chain and hint ride in the left column so the
          ticket starts level with them instead of below a full-width bar. */}
      <div className="chain-rail" data-docked={orderLegs.length > 0 ? "true" : "false"}>
      {/* One grid child per column: toolbar, chain and hint travel together,
          otherwise the hint becomes a third child and wraps the dock below. */}
      <div className="chain-rail-main">
      {prefillUnavailable && (
        <div className="chain-prefill-unavailable" role="status" data-testid="prefill-unavailable">
          {prefillUnavailable}
        </div>
      )}
      {/* Expiry selector */}
      <div className="chain-expiry-bar chain-first-toolbar" data-testid="chain-first-toolbar">
        <span className={styles.title}>Options chain</span>
        <label
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "10px",
            textTransform: "uppercase",
            letterSpacing: "0.05em",
            color: "var(--text-secondary)",
          }}
        >
          EXPIRY
        </label>
        <select
          className="chain-expiry-select"
          aria-label="Options expiry"
          value={selectedExpiry ?? ""}
          // Browsing expiries must NOT wipe the builder — legs carry their own
          // expiry through to the combo payload (calendars are legitimate).
          // CLEAR is the only thing that empties it.
          onChange={(e) => setSelectedExpiry(e.target.value || null)}
        >
          {expirations.map((exp) => (
            <option key={exp} value={exp}>
              {formatExpiry(exp)} ({daysToExpiry(exp)}d)
            </option>
          ))}
        </select>
        <div className="chain-first-toolbar-controls" style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: "8px" }}>
          <ColumnsToggle
            columns={CHAIN_COLUMNS}
            visible={chainColumnVisibility.visible}
            onToggle={chainColumnVisibility.toggle}
            onReset={chainColumnVisibility.reset}
            floating
          />
          <div className="chain-side-toggle">
            {(["both", "calls", "puts"] as const).map((val) => (
              <button
                key={val}
                className={`chain-side-toggle-btn ${sideFilter === val ? "active" : ""}`}
                aria-pressed={sideFilter === val}
                onClick={() => setSideFilter(val)}
              >
                {val === "both" ? "ALL" : val.toUpperCase()}
              </button>
            ))}
          </div>
          <label style={{ fontFamily: "var(--font-mono)", fontSize: "10px", color: "var(--text-secondary)" }}>
            STRIKES
          </label>
          <select
            className="chain-expiry-select"
            aria-label="Strikes per side"
            value={strikesPerSide}
            onChange={(e) => setStrikesPerSide(Number(e.target.value))}
            style={{ width: "56px" }}
          >
            <option value={10}>±10</option>
            <option value={15}>±15</option>
            <option value={25}>±25</option>
            <option value={50}>±50</option>
            <option value={100}>±100</option>
            <option value={ALL_STRIKES}>All</option>
          </select>
          <button
            type="button"
            className={`chain-first-recenter ${styles.recenter}`}
            onClick={recenter}
            disabled={currentPrice == null || !Number.isFinite(currentPrice)}
            aria-label="Recenter chain view"
          >
            <Crosshair size={16} aria-hidden="true" />
            Recenter
          </button>
        </div>
      </div>

        <div
          className="chain-grid-wrapper chain-anchor-panes"
          data-side={sideFilter}
          style={{ "--chain-data-cols": chainColumnCount } as React.CSSProperties}
        >
          <div className="chain-anchor-header" ref={headerRef} onScroll={syncChainScroll}>
          <table className="chain-grid" data-sortable-exempt="chain-layout" aria-label="Options chain columns">
            <ChainColgroup callCount={callColumns.length} putCount={putColumns.length} sideFilter={sideFilter} />
            <thead data-testid="chain-columns-header">
              <tr>
                {sideFilter !== "puts" && callColumns.map((col) => (
                  <th key={col.key} className={`chain-header${col.key === "mid" ? " chain-header-mid" : ""}`} title={col.title}>
                    {col.header}
                  </th>
                ))}
                <th className="chain-header chain-header-strike">Strike</th>
                {sideFilter !== "calls" && putColumns.map((col) => (
                  <th key={col.key} className={`chain-header${col.key === "mid" ? " chain-header-mid" : ""}`} title={col.title}>
                    {col.header}
                  </th>
                ))}
              </tr>
              <tr>
                {sideFilter !== "puts" && callColumns.length > 0 && (
                  <th className="chain-side-label" colSpan={callColumns.length}>CALLS</th>
                )}
                <th className="chain-side-label" />
                {sideFilter !== "calls" && putColumns.length > 0 && (
                  <th className="chain-side-label" colSpan={putColumns.length}>PUTS</th>
                )}
              </tr>
            </thead>
          </table>
          </div>
          {(["upper", "lower"] as const).map((side) => (
            <div className="chain-anchor-section" key={side}>
              {side === "lower" && (
                <ChainSpotBar
                  ticker={ticker}
                  currentPrice={currentPrice}
                  anchorPrice={anchorPrice}
                  priceIsClose={priceIsClose}
                  spotMoved={spotMoved}
                  onRecenter={recenter}
                />
              )}
              <div
                ref={side === "upper" ? upperPaneRef : lowerPaneRef}
                className={`chain-anchor-pane chain-anchor-pane--${side}`}
                data-testid={`chain-${side}-pane`}
                role="region"
                aria-label={side === "upper" ? "Lower strikes" : "Higher strikes"}
                tabIndex={0}
                onScroll={syncChainScroll}
                onPointerDown={markBrowsing}
                onWheel={markBrowsing}
                onTouchStart={markBrowsing}
                onKeyDown={markBrowsing}
              >
                {loadingStrikes ? <div className="chain-anchor-empty"><SpectralLoader label="Loading chain" /></div> : (
                  <table className="chain-grid" data-sortable-exempt="chain-layout" aria-label={`${side === "upper" ? "Lower" : "Higher"} strikes, calls and puts`}>
                    <ChainColgroup callCount={callColumns.length} putCount={putColumns.length} sideFilter={sideFilter} />
                    <tbody>
              {(side === "upper" ? upperStrikes : lowerStrikes).map((row) => {
                const isAtm = row.strike === atmStrike;
                return (
                  <StrikeRow
                    key={row.strike}
                    ticker={ticker}
                    expiry={selectedExpiry!}
                    strike={row.strike}
                    callKey={row.callKey}
                    putKey={row.putKey}
                    callData={prices[row.callKey]}
                    putData={prices[row.putKey]}
                    tickerData={prices[ticker.toUpperCase()]}
                    isAtm={isAtm}
                    onClickCall={handleCallClick}
                    onClickPut={handlePutClick}
                    sideFilter={sideFilter}
                    riskFreeRate={riskFreeRate}
                    staged={stagedSides.get(row.strike)}
                    currentPrice={currentPrice}
                    callColumns={callColumns}
                    putColumns={putColumns}
                  />
                );
              })}
                    </tbody>
                  </table>
                )}
                {!loadingStrikes && (side === "upper" ? upperStrikes : lowerStrikes).length === 0 && (
                  <div className="chain-anchor-empty">No listed strikes in this range.</div>
                )}
              </div>
            </div>
          ))}
        </div>

      {orderLegs.length > 0 && (
        <div className="chain-rail-hint">
          <span>CLICK BID/ASK → ADDS LEG TO TICKET</span>
          <span>SELECTED LEGS HIGHLIGHTED IN CHAIN</span>
        </div>
      )}
      </div>

      {/* Order Builder — the dock */}
      <OrderBuilder
        ticker={ticker}
        legs={orderLegs}
        prices={prices}
        spot={currentPrice}
        riskFreeRate={riskFreeRate}
        portfolio={portfolio}
        builderRef={orderBuilderRef}
        prefillLabel={prefillLabel}
        onRemoveLeg={handleRemoveLeg}
        onUpdateLeg={handleUpdateLeg}
        onClearLegs={handleClearLegs}
      />
      </div>
    </div>
  );
}
