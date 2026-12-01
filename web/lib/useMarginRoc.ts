"use client";

import { useSyncHook, type UseSyncReturn } from "./useSyncHook";
import type { MarginRocData } from "./marginRoc";

// The balances update when radon-margin-debt.timer rewrites the snapshot.
// Hourly poll of a monthly series. No POST.
const MARGIN_ROC_SYNC_CONFIG = {
  endpoint: "/api/margin-roc",
  interval: 60 * 60_000,
  hasPost: false,
  extractTimestamp: (d: MarginRocData) => d.scan_time || null,
};

export function useMarginRoc(): UseSyncReturn<MarginRocData> {
  return useSyncHook<MarginRocData>(MARGIN_ROC_SYNC_CONFIG, true);
}
