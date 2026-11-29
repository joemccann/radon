"use client";

import { useSyncHook, type UseSyncReturn } from "./useSyncHook";
import type { DiscoverData } from "./types";

const config = {
  endpoint: "/api/discover",
  extractTimestamp: (d: DiscoverData) => d.discovery_time || null,
  loadWhenInactive: false,
  interval: 0,
};

export function useDiscover(active: boolean): UseSyncReturn<DiscoverData> {
  return useSyncHook<DiscoverData>(config, active);
}
