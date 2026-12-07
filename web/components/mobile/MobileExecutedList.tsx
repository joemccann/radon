"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight, History, XCircle } from "lucide-react";
import type { PositionFillGroup } from "@/lib/orders/executedOrderGroups";
import { formatExecutedFillTime } from "@/lib/orders/executedToday";
import { fmtPrice } from "@/lib/positionUtils";
import Card from "./Card";
import BuySellRow from "./BuySellRow";
import SectionEmptyState from "../SectionEmptyState";
import { SharePnlPanel, type SharePnlData } from "../SharePnlButton";

type MobileExecutedListProps = {
  groups: PositionFillGroup[];
  /** Share payload for a closed group with realized P&L; null hides sharing. */
  shareDataFor?: (group: PositionFillGroup) => SharePnlData | null;
};

function fmtPnl(value: number | null | undefined): { text: string; tone: "positive" | "negative" | "muted" } {
  if (value == null || !Number.isFinite(value)) return { text: "--", tone: "muted" };
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return {
    text: `${sign}${fmtPrice(Math.abs(value))}`,
    tone: value > 0 ? "positive" : value < 0 ? "negative" : "muted",
  };
}

function fillSide(raw: string): "BUY" | "SELL" | null {
  if (raw === "BOT") return "BUY";
  if (raw === "SLD") return "SELL";
  if (raw === "BUY") return "BUY";
  if (raw === "SELL") return "SELL";
  return null;
}

function fillContractLabel(fill: PositionFillGroup["fills"][number]): string {
  if (fill.contract.secType === "OPT" && fill.contract.strike) {
    return `${fill.contract.right ?? ""} $${fill.contract.strike}`;
  }
  return fill.contract.secType;
}

export default function MobileExecutedList({ groups, shareDataFor }: MobileExecutedListProps) {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  if (groups.length === 0) {
    return (
      <SectionEmptyState
        icon={History}
        headline="No fills today"
        secondary="Today's executions will appear here as orders fill."
        variant="compact"
        testId="mobile-executed-list-empty"
      />
    );
  }

  return (
    <div className="mobile-card-list orders-mobile-list" data-testid="mobile-executed-list">
      {groups.map((group) => {
        const isCancelled = group.fills[0]?.side === "CANCELLED";
        const pnl = fmtPnl(group.totalPnL);
        const cardTone = isCancelled ? "warning" : pnl.tone === "positive" ? "positive" : pnl.tone === "negative" ? "negative" : "default";
        const isExpanded = expandedId === group.id;
        const shareData = shareDataFor?.(group) ?? null;
        const hasFillDetail = group.fills.length > 1;
        const canExpand = hasFillDetail || shareData != null;
        const cleanDescription = group.description.replace(/^(Opened|Closed)\s+\w+\s*/, "");
        const intentLabel = isCancelled ? "Cancelled" : group.isClosing ? "Close" : "Open";

        return (
          <div key={group.id}>
            <div className={canExpand ? "m-card-press" : undefined}>
            <Card
              tone={cardTone}
              testId={`mobile-executed-${group.id}`}
              ariaLabel={`${group.symbol} ${intentLabel}`}
              onClick={canExpand ? () => setExpandedId(isExpanded ? null : group.id) : undefined}
              ariaExpanded={canExpand ? isExpanded : undefined}
            >
              <div className="m-order-row">
                <div className="m-order-main">
                  <span className="m-order-symbol">{group.symbol}</span>
                  <span className={`m-order-intent${isCancelled ? " m-order-intent--cancelled" : group.isClosing ? " m-order-intent--close" : ""}`}>{intentLabel}</span>
                  {isCancelled ? <XCircle size={12} className="cancelled-icon" /> : null}
                </div>
                <div className={`m-order-price mobile-card-row__value--${pnl.tone}`}>{pnl.text}</div>
              </div>

              {cleanDescription ? (
                <div className="m-order-note">{cleanDescription}</div>
              ) : null}

              <div className="m-order-meta">
                <span className="m-order-fill">{group.totalQuantity}</span>
                <span>{group.netPrice != null ? fmtPrice(group.netPrice) : "--"} net</span>
                <span>{group.totalCommission !== 0 ? fmtPrice(group.totalCommission) : "--"} comm</span>
                <span>{formatExecutedFillTime(group.time)}</span>
                {canExpand ? (
                  <span className="mobile-card__chevron" aria-hidden>
                    {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  </span>
                ) : null}
              </div>

            </Card>
            </div>
            {isExpanded && (shareData || hasFillDetail) ? (
              <div className="mobile-executed-expand">
                {shareData ? (
                  // Outside the pressable card: its press scale moves a tall
                  // fill list far enough that the Story tap never lands.
                  <div className="mobile-card__share" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                    <SharePnlPanel data={shareData} testId={`mobile-executed-${group.id}-share`} />
                  </div>
                ) : null}
                {hasFillDetail ? (
                  <div className="mobile-card__detail" data-testid={`mobile-executed-${group.id}-fills`}>
                    {group.fills.map((fill, idx) => {
                      const side = fillSide(fill.side);
                      const label = `${fill.quantity}x ${fillContractLabel(fill)}`;
                      const price = fill.avgPrice != null ? fmtPrice(fill.avgPrice) : "--";
                      const sub = formatExecutedFillTime(fill.time);

                      if (side) {
                        return (
                          <BuySellRow
                            key={`${fill.execId}-${idx}`}
                            side={side}
                            label={label}
                            price={price}
                            sub={sub}
                          />
                        );
                      }

                      // Fallback for unrecognised sides (e.g. CANCELLED sub-fills)
                      return (
                        <div key={`${fill.execId}-${idx}`} className="mobile-card__leg-row">
                          <div className="mobile-card__leg-desc">
                            {fill.side} {fill.quantity}x {fillContractLabel(fill)}
                          </div>
                          <div className="mobile-card__leg-metrics">
                            <span className="mobile-card__leg-meta">{price}</span>
                            <span className="mobile-card__leg-meta">{sub}</span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
