"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { OrdersData } from "./types";
import { readOfflineMeta } from "./offline/offlineStatus";
import {
  reportFetchFailure,
  reportFetchSuccess,
  reportOfflineServed,
} from "./offline/offlineSignals";
import { useRouteRefreshKey } from "./RouteRefreshContext";
import {
  BROWSER_PRODUCER_SYNC_TIMEOUT_MS,
  EDGE_PENDING_MESSAGE,
  GET_FETCH_TIMEOUT_MS,
  POLL_INTERVAL_MS,
  SYNC_PENDING_REPOLL_MS,
  isOpaqueEdgeTimeout,
} from "./edgeBudget";

/** Ceiling for the failure backoff. R-263. */
const MAX_POLL_INTERVAL_MS = 5 * 60_000;

/**
 * What one cached read means for the poll cadence. Only `failed` walks the
 * backoff ladder: a sync warning or the edge-pending notice is shown in
 * `error` but is not a failed read, and a read that was skipped or superseded
 * by a newer sync observed nothing.
 */
type ReadOutcome = "ok" | "warning" | "failed" | "skipped";

type UseOrdersReturn = {
  data: OrdersData | null;
  loading: boolean;
  syncing: boolean;
  error: string | null;
  lastSync: string | null;
  syncNow: () => void;
  updateData: (data: OrdersData) => void;
};

export function useOrders(
  active: boolean = true,
  pollIntervalMs: number = POLL_INTERVAL_MS,
): UseOrdersReturn {
  const [data, setData] = useState<OrdersData | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastSync, setLastSync] = useState<string | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const syncingRef = useRef(false);
  const readingRef = useRef(false);
  const dataGenerationRef = useRef(0);
  const pollCachedRef = useRef<() => Promise<void>>(async () => {});
  const initialLoadStartedRef = useRef(false);
  const previousActiveRef = useRef(active);
  const mountedRef = useRef(true);
  /** Consecutive failed polls, for the backoff ladder. R-263. */
  const failureStreakRef = useRef(0);
  const activeRef = useRef(active);
  const pollIntervalRef = useRef(pollIntervalMs);
  const failureRetryUntilRef = useRef(0);
  // The open-market poll is 2s; orders-sync publishes every 5 minutes.
  // An identical body must not replace order identity (PERF-097).
  const lastPollBodyRef = useRef<string | null>(null);
  const routeKey = useRouteRefreshKey();
  const lastRouteKeyRef = useRef(routeKey);
  activeRef.current = active;
  pollIntervalRef.current = pollIntervalMs;

  const fetchOrders = useCallback(async (): Promise<ReadOutcome> => {
    if (readingRef.current) return "skipped";
    readingRef.current = true;
    const generation = dataGenerationRef.current;
    let networkResolved = false;
    try {
      const res = await fetch("/api/orders", {
        cache: "no-store",
        signal: AbortSignal.timeout(GET_FETCH_TIMEOUT_MS),
      });
      networkResolved = true;
      const meta = readOfflineMeta(res.headers);
      if (meta.servedOffline) reportOfflineServed(meta.cachedAt);
      else reportFetchSuccess();
      if (!res.ok) throw new Error(`Failed to fetch orders (${res.status})`);
      // Real responses compare the exact bytes. A test double that only
      // implements json() still has to paint the snapshot.
      const body = typeof res.text === "function"
        ? await res.text()
        : JSON.stringify(await res.json());
      const warning = typeof res.headers?.get === "function"
        ? res.headers.get("X-Sync-Warning")
        : null;
      if (!mountedRef.current || generation !== dataGenerationRef.current) return "skipped";
      if (lastPollBodyRef.current !== null && body === lastPollBodyRef.current) {
        // Same string bails out. A cleared or new warning still lands.
        setError(warning);
        return warning ? "warning" : "ok";
      }
      const json = JSON.parse(body) as OrdersData;
      lastPollBodyRef.current = body;
      setData(json);
      setLastSync(json.last_sync || null);
      setError(warning);
      return warning ? "warning" : "ok";
    } catch (err) {
      if (!networkResolved) reportFetchFailure();
      if (mountedRef.current && generation === dataGenerationRef.current) {
        setError(err instanceof Error ? err.message : "Unknown error");
        return "failed";
      }
      return "skipped";
    } finally {
      readingRef.current = false;
      if (mountedRef.current) setLoading(false);
    }
  }, []);

  const scheduleNext = useCallback((delay: number) => {
    if (!mountedRef.current || !activeRef.current) return;
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      void pollCachedRef.current();
    }, Math.max(delay, failureRetryUntilRef.current - Date.now()));
  }, []);

  const pollCached = useCallback(async () => {
    // Skip the network entirely while the tab is hidden. Without this a
    // backgrounded tab left on the orders surface issued a no-store GET —
    // a live Turso read — every 30s through the night and the weekend, when
    // the open-order snapshot cannot change. `active` reflects route/panel
    // selection, not visibility. R-263.
    const hidden = typeof document !== "undefined" && document.visibilityState === "hidden";
    if (hidden) {
      // No request was issued, so this tick is neither a success nor a
      // failure. It used to fall through to the `errorRef` check below, which
      // walked `failureStreakRef` up every 30s while backgrounded, so the
      // first real failure after the tab returned jumped straight to the
      // 5-minute ceiling instead of the first rung. R-263.
      if (mountedRef.current && activeRef.current) scheduleNext(pollIntervalRef.current);
      return;
    }
    let outcome: ReadOutcome;
    try {
      outcome = await fetchOrders();
    } catch {
      outcome = "failed";
    }
    // Only a failed read is a failure. `error` also carries sync warnings and
    // the edge-pending notice; reading it here backed successes off to 5 min.
    // A skipped read observed nothing and leaves the streak where it was.
    const failed = outcome === "failed";
    if (failed) failureStreakRef.current += 1;
    else if (outcome !== "skipped") failureStreakRef.current = 0;
    // And back off on failure. The route answers a Turso outage with 503 by
    // design, and the next poll was still exactly 30s later, forever. R-263.
    const delay = failed
      ? Math.min(MAX_POLL_INTERVAL_MS, POLL_INTERVAL_MS * 2 ** failureStreakRef.current)
      : pollIntervalRef.current;
    if (failed) failureRetryUntilRef.current = Date.now() + delay;
    else if (outcome !== "skipped") failureRetryUntilRef.current = 0;
    if (mountedRef.current && activeRef.current) scheduleNext(delay);
  }, [fetchOrders, scheduleNext]);
  pollCachedRef.current = pollCached;

  const triggerSync = useCallback(async () => {
    // Demo snapshots are read-only and the producer POST is operatorOnly, so a
    // manual sync re-reads the sample snapshot instead (useSyncHook contract).
    if (process.env.NEXT_PUBLIC_RADON_DEMO === "1") {
      await fetchOrders();
      return;
    }
    if (syncingRef.current) return;
    syncingRef.current = true;
    const syncGeneration = ++dataGenerationRef.current;
    if (mountedRef.current) setSyncing(true);
    try {
      const res = await fetch("/api/orders", {
        method: "POST",
        cache: "no-store",
        signal: AbortSignal.timeout(BROWSER_PRODUCER_SYNC_TIMEOUT_MS),
      });
      // A sibling tab or device already spent this window's producer budget;
      // its snapshot arrives on the next poll. Coalescence, not degradation.
      if (res.status === 429) return;
      if (isOpaqueEdgeTimeout(res)) {
        if (mountedRef.current) setError(EDGE_PENDING_MESSAGE);
        scheduleNext(SYNC_PENDING_REPOLL_MS);
        return;
      }
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error((body as { error?: string }).error ?? "Sync failed");
      }
      const json = (await res.json()) as OrdersData;
      if (!mountedRef.current || syncGeneration !== dataGenerationRef.current) return;
      dataGenerationRef.current += 1;
      // The POST body is not the next GET's bytes. The following poll applies
      // the stored snapshot instead of treating it as already seen.
      lastPollBodyRef.current = null;
      setData(json);
      setLastSync(json.last_sync || null);
      const warning = res.headers.get("X-Sync-Warning");
      setError(warning ?? null);
      if (res.headers.get("X-Sync-Pending") === "1") scheduleNext(SYNC_PENDING_REPOLL_MS);
    } catch (err) {
      if (mountedRef.current) setError(err instanceof Error ? err.message : "Sync failed");
    } finally {
      syncingRef.current = false;
      if (mountedRef.current) setSyncing(false);
    }
  }, [fetchOrders, scheduleNext]);

  const syncNow = useCallback(() => {
    void triggerSync();
  }, [triggerSync]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (initialLoadStartedRef.current) return;
    initialLoadStartedRef.current = true;
    void fetchOrders();
  }, [fetchOrders]);

  useEffect(() => {
    if (!routeKey || routeKey === lastRouteKeyRef.current) return;
    lastRouteKeyRef.current = routeKey;
    void fetchOrders();
  }, [routeKey, fetchOrders]);

  useEffect(() => {
    const becameActive = active && !previousActiveRef.current;
    previousActiveRef.current = active;

    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (active) scheduleNext(becameActive ? 500 : pollIntervalMs);

    return () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [active, pollIntervalMs, scheduleNext]);

  const updateData = useCallback((newData: OrdersData) => {
    dataGenerationRef.current += 1;
    lastPollBodyRef.current = null;
    setData(newData);
    setLastSync(newData.last_sync || null);
    setError(null);
  }, []);

  return { data, loading, syncing, error, lastSync, syncNow, updateData };
}
