"use client";

import { useSyncHook, type UseSyncReturn } from "./useSyncHook";
import type { BounceSetupData } from "./bounceSetup";

const config = {
  endpoint: "/api/scanner/bounce",
  hasPost: false,
  extractTimestamp: (d: BounceSetupData) => d.scan_time || null,
  loadWhenInactive: false,
};

export function useBounceSetup(active: boolean): UseSyncReturn<BounceSetupData> {
  return useSyncHook<BounceSetupData>(config, active);
}
