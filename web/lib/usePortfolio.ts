"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { PortfolioData, PortfolioSnapshotSeed } from "./types";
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

export { SYNC_PENDING_REPOLL_MS } from "./edgeBudget";

const MAX_RATE_LIMIT_BACKOFF_MS = 15 * 60_000;

/**
 * The hook's error sources, one slot each, so clearing one cannot erase
 * another. `read`: the cached GET failed. `warning`: the snapshot on screen
 * carries X-Sync-Warning. `sync`: the operator's manual sync failed, or the
 * edge gave up while it kept running; it stays until the snapshot it failed
 * to replace is superseded or the next manual sync settles.
 */
export type PortfolioErrorState = {
  read: string | null;
  warning: string | null;
  sync: { kind: "failed" | "pending"; message: string; snapshotAt: string | null } | null;
};

export type PortfolioErrorEvent =
  | { type: "read-failed"; message: string }
  /** A snapshot was applied, from the cached GET or (`fromSync`) the sync POST. */
  | { type: "snapshot"; lastSync: string | null; warning: string | null; fromSync: boolean }
  | { type: "sync-failed"; message: string; snapshotAt: string | null }
  | { type: "sync-pending"; message: string; snapshotAt: string | null };

export function portfolioErrorTransition(
  state: PortfolioErrorState,
  event: PortfolioErrorEvent,
): PortfolioErrorState {
  switch (event.type) {
    case "read-failed":
      return { ...state, read: event.message };
    case "snapshot": {
      const superseded = event.fromSync
        || (state.sync !== null && event.lastSync !== null && event.lastSync !== state.sync.snapshotAt);
      return { read: null, warning: event.warning, sync: superseded ? null : state.sync };
    }
    case "sync-failed":
      return { ...state, sync: { kind: "failed", message: event.message, snapshotAt: event.snapshotAt } };
    case "sync-pending":
      return { ...state, sync: { kind: "pending", message: event.message, snapshotAt: event.snapshotAt } };
  }
}

/** The single `error` string the hook exposes: the operator's own action
 *  first, then the snapshot's warning, then the read failure. */
export function portfolioErrorMessage(state: PortfolioErrorState): string | null {
  return state.sync?.message ?? state.warning ?? state.read;
}

type UsePortfolioReturn = {
  data: PortfolioData | null;
  loading: boolean;
  syncing: boolean;
  error: string | null;
  lastSync: string | null;
  syncNow: () => void;
};

type UsePortfolioOptions = {
  initialSnapshot?: PortfolioSnapshotSeed;
  includeEntryDates?: boolean;
  pollIntervalMs?: number;
};

export function usePortfolio(
  active: boolean = true,
  options: UsePortfolioOptions = {},
): UsePortfolioReturn {
  const { initialSnapshot, includeEntryDates = false, pollIntervalMs = POLL_INTERVAL_MS } = options;
  const endpoint = includeEntryDates
    ? "/api/portfolio?include=entry-dates"
    : "/api/portfolio";
  const [data, setData] = useState<PortfolioData | null>(() => initialSnapshot?.data ?? null);
  const [loading, setLoading] = useState(() => initialSnapshot === undefined);
  const [syncing, setSyncing] = useState(false);
  const [errors, setErrors] = useState<PortfolioErrorState>(() => ({
    read: null,
    warning: initialSnapshot?.warning ?? null,
    sync: null,
  }));
  const dispatchError = useCallback((event: PortfolioErrorEvent) => {
    setErrors((prev) => portfolioErrorTransition(prev, event));
  }, []);
  const error = portfolioErrorMessage(errors);
  const [lastSync, setLastSync] = useState<string | null>(() => initialSnapshot?.data.last_sync ?? null);
  const lastSyncRef = useRef<string | null>(initialSnapshot?.data.last_sync ?? null);
  // The open-market poll is 2s; the stored snapshot is published once a minute.
  // An identical body must not replace position object identity (PERF-096).
  const lastPollBodyRef = useRef<string | null>(null);
  const lastPollWarningRef = useRef<string | null>(initialSnapshot?.warning ?? null);
  const syncingRef = useRef(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollCachedRef = useRef<() => Promise<void>>(async () => {});
  const dataGenerationRef = useRef(0);
  const readingEndpointRef = useRef<string | null>(null);
  const latestReadIdRef = useRef(0);
  const currentEndpointRef = useRef(endpoint);
  const lastReadAtRef = useRef(0);
  const rateLimitedUntilRef = useRef(0);
  const failureRetryUntilRef = useRef(0);
  const pollIntervalRef = useRef(pollIntervalMs);
  const hasDataRef = useRef(initialSnapshot !== undefined);
  const initialLoadStartedRef = useRef(initialSnapshot !== undefined);
  const previousActiveRef = useRef(active);
  const mountedRef = useRef(true);
  const activeRef = useRef(active);
  const routeKey = useRouteRefreshKey();
  const lastRouteKeyRef = useRef(routeKey);
  const lastEndpointRef = useRef(endpoint);
  activeRef.current = active;
  pollIntervalRef.current = pollIntervalMs;
  currentEndpointRef.current = endpoint;

  const fetchPortfolio = useCallback(async (): Promise<number | null> => {
    const pendingRateLimitMs = rateLimitedUntilRef.current - Date.now();
    if (pendingRateLimitMs > 0) return pendingRateLimitMs;
    // Deduplicate only an identical read. A route transition from the base
    // snapshot to the /orders entry-date variant must start immediately even
    // if the old endpoint is still resolving.
    if (readingEndpointRef.current === endpoint) return null;
    const readId = latestReadIdRef.current + 1;
    latestReadIdRef.current = readId;
    readingEndpointRef.current = endpoint;
    const generation = dataGenerationRef.current;
    let networkResolved = false;
    let retryDelayMs: number | null = null;
    try {
      const res = await fetch(endpoint, {
        cache: "no-store",
        signal: AbortSignal.timeout(GET_FETCH_TIMEOUT_MS),
      });
      networkResolved = true;
      if (
        readId !== latestReadIdRef.current
        || endpoint !== currentEndpointRef.current
      ) return retryDelayMs;
      if (res.status === 429) {
        retryDelayMs = POLL_INTERVAL_MS;
        const retryAfterSeconds = Number(res.headers.get("Retry-After"));
        if (Number.isFinite(retryAfterSeconds) && retryAfterSeconds > 0) {
          retryDelayMs = Math.min(
            MAX_RATE_LIMIT_BACKOFF_MS,
            Math.max(POLL_INTERVAL_MS, Math.ceil(retryAfterSeconds * 1_000)),
          );
        }
        rateLimitedUntilRef.current = Date.now() + retryDelayMs;
        // A limited cached read is not degradation while a snapshot is on
        // screen; only a cold tab with nothing to show reports it.
        if (hasDataRef.current) return retryDelayMs;
      }
      const meta = readOfflineMeta(res.headers);
      if (meta.servedOffline) reportOfflineServed(meta.cachedAt);
      else reportFetchSuccess();
      if (!res.ok) throw new Error(`Failed to fetch portfolio (${res.status})`);
      // Real responses compare the exact bytes. A test double that only
      // implements json() still has to paint the snapshot.
      const body = typeof res.text === "function"
        ? await res.text()
        : JSON.stringify(await res.json());
      const warning = typeof res.headers?.get === "function"
        ? res.headers.get("X-Sync-Warning")
        : null;
      const unchanged = hasDataRef.current && body === lastPollBodyRef.current;
      const json = unchanged ? null : JSON.parse(body) as PortfolioData;
      if (
        !mountedRef.current
        || readId !== latestReadIdRef.current
        || endpoint !== currentEndpointRef.current
        || generation !== dataGenerationRef.current
      ) return retryDelayMs;
      hasDataRef.current = true;
      failureRetryUntilRef.current = 0;
      if (unchanged) {
        if (warning !== lastPollWarningRef.current) {
          lastPollWarningRef.current = warning;
          dispatchError({ type: "snapshot", lastSync: lastSyncRef.current, warning, fromSync: false });
        }
      } else {
        const next = json as PortfolioData;
        lastPollBodyRef.current = body;
        lastPollWarningRef.current = warning;
        setData(next);
        setLastSync(next.last_sync);
        lastSyncRef.current = next.last_sync;
        dispatchError({ type: "snapshot", lastSync: next.last_sync, warning, fromSync: false });
      }
      if (warning) {
        return retryDelayMs;
      }
      rateLimitedUntilRef.current = 0;
    } catch (err) {
      const isCurrentRead = readId === latestReadIdRef.current
        && endpoint === currentEndpointRef.current;
      if (!networkResolved && isCurrentRead) reportFetchFailure();
      if (
        mountedRef.current
        && isCurrentRead
        && generation === dataGenerationRef.current
      ) {
        retryDelayMs = retryDelayMs ?? POLL_INTERVAL_MS;
        failureRetryUntilRef.current = Date.now() + retryDelayMs;
        dispatchError({ type: "read-failed", message: err instanceof Error ? err.message : "Unknown error" });
      }
    } finally {
      if (readId === latestReadIdRef.current) {
        readingEndpointRef.current = null;
        lastReadAtRef.current = Date.now();
        if (mountedRef.current && endpoint === currentEndpointRef.current) {
          setLoading(false);
        }
      }
    }
    return retryDelayMs;
  }, [endpoint, dispatchError]);

  const scheduleNext = useCallback((delay: number) => {
    if (!mountedRef.current || !activeRef.current) return;
    if (timerRef.current) clearTimeout(timerRef.current);
    // Interval changes must not shorten an outstanding retry deadline.
    const retryDelay = Math.max(
      0,
      rateLimitedUntilRef.current - Date.now(),
      failureRetryUntilRef.current - Date.now(),
    );
    timerRef.current = setTimeout(() => {
      void pollCachedRef.current();
    }, Math.max(delay, retryDelay));
  }, []);

  const pollCached = useCallback(async () => {
    const retryDelayMs = await fetchPortfolio();
    if (mountedRef.current && activeRef.current) {
      scheduleNext(retryDelayMs ?? pollIntervalRef.current);
    }
  }, [fetchPortfolio, scheduleNext]);
  pollCachedRef.current = pollCached;

  const doSync = useCallback(async () => {
    // Demo snapshots are read-only and the producer POST is operatorOnly, so a
    // manual sync re-reads the sample snapshot instead (useSyncHook contract).
    if (process.env.NEXT_PUBLIC_RADON_DEMO === "1") {
      await fetchPortfolio();
      return;
    }
    if (syncingRef.current) return;
    syncingRef.current = true;
    const syncGeneration = ++dataGenerationRef.current;
    if (mountedRef.current) setSyncing(true);
    try {
      const res = await fetch("/api/portfolio", {
        method: "POST",
        cache: "no-store",
        signal: AbortSignal.timeout(BROWSER_PRODUCER_SYNC_TIMEOUT_MS),
      });
      // A sibling tab or device already spent this window's producer budget;
      // its snapshot arrives on the next poll (a separate, unlimited-so-far
      // read bucket, so the poll is deliberately NOT backed off here).
      if (res.status === 429) return;
      if (isOpaqueEdgeTimeout(res)) {
        if (mountedRef.current) {
          dispatchError({ type: "sync-pending", message: EDGE_PENDING_MESSAGE, snapshotAt: lastSyncRef.current });
        }
        scheduleNext(SYNC_PENDING_REPOLL_MS);
        return;
      }
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error((body as { error?: string }).error ?? "Sync failed");
      }
      const json = (await res.json()) as PortfolioData;
      if (!mountedRef.current || syncGeneration !== dataGenerationRef.current) return;
      dataGenerationRef.current += 1;
      hasDataRef.current = true;
      setData((current) => includeEntryDates
        ? {
            ...json,
            trade_log_dates: current?.trade_log_dates,
            contract_open_dates: current?.contract_open_dates,
          }
        : json);
      setLastSync(json.last_sync);
      lastSyncRef.current = json.last_sync;
      const warning = res.headers.get("X-Sync-Warning");
      dispatchError({ type: "snapshot", lastSync: json.last_sync, warning, fromSync: true });
      if (res.headers.get("X-Sync-Pending") === "1") scheduleNext(SYNC_PENDING_REPOLL_MS);
    } catch (err) {
      if (mountedRef.current) {
        dispatchError({
          type: "sync-failed",
          message: err instanceof Error ? err.message : "Sync failed",
          snapshotAt: lastSyncRef.current,
        });
      }
    } finally {
      syncingRef.current = false;
      if (mountedRef.current) setSyncing(false);
    }
  }, [fetchPortfolio, includeEntryDates, scheduleNext, dispatchError]);

  const syncNow = useCallback(() => {
    void doSync();
  }, [doSync]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Cached snapshot reads are safe to fan out across browser tabs. Live IB
  // synchronization is deliberately reserved for syncNow and server timers.
  useEffect(() => {
    if (initialLoadStartedRef.current) return;
    initialLoadStartedRef.current = true;
    void fetchPortfolio().then((retryDelayMs) => {
      if (retryDelayMs !== null && activeRef.current) scheduleNext(retryDelayMs);
    });
  }, [fetchPortfolio, scheduleNext]);

  // `WorkspaceShell` survives client navigation. The endpoint changes when
  // entering or leaving /orders even if the hook instance does not remount;
  // fetch that exact variant immediately and let the request-id guard discard
  // any older base response still in flight.
  useEffect(() => {
    if (endpoint === lastEndpointRef.current) return;
    lastEndpointRef.current = endpoint;
    void fetchPortfolio().then((retryDelayMs) => {
      if (retryDelayMs !== null && activeRef.current) scheduleNext(retryDelayMs);
    });
  }, [endpoint, fetchPortfolio, scheduleNext]);

  // Client navigations often keep this hook mounted (same shell instance).
  // The mount GET never re-runs, so without a pathname trigger the next
  // snapshot waits for the 30s poll — the latent delay on every route change.
  useEffect(() => {
    if (!routeKey || routeKey === lastRouteKeyRef.current) return;
    lastRouteKeyRef.current = routeKey;
    void fetchPortfolio().then((retryDelayMs) => {
      if (retryDelayMs !== null && activeRef.current) scheduleNext(retryDelayMs);
    });
  }, [routeKey, fetchPortfolio, scheduleNext]);

  useEffect(() => {
    const becameActive = active && !previousActiveRef.current;
    previousActiveRef.current = active;

    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (active) {
      const freshReadInFlight = readingEndpointRef.current !== null;
      const recentlyRead = Date.now() - lastReadAtRef.current < pollIntervalMs;
      scheduleNext(becameActive && !freshReadInFlight && !recentlyRead ? 500 : pollIntervalMs);
    }

    return () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [active, pollIntervalMs, scheduleNext]);

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      if (Date.now() - lastReadAtRef.current < pollIntervalMs) return;
      if (active) scheduleNext(500);
      else void fetchPortfolio();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [scheduleNext, active, fetchPortfolio, pollIntervalMs]);

  return { data, loading, syncing, error, lastSync, syncNow };
}
