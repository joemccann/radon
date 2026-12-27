/**
 * @vitest-environment jsdom
 *
 * T-628: a failed orders read must reach the phone panel through WorkspaceShell.
 *
 * mobile-orders-layout.test.tsx renders WorkspaceSections and passes
 * ordersError itself. Dropping the prop at the shell leaves that file green
 * while the phone keeps the loading pill and hides the failed book.
 */
import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const NOW = new Date("2026-12-08T15:00:00.000Z");

vi.mock("next/navigation", () => ({ usePathname: () => "/orders" }));
vi.mock("next/dynamic", () => {
  const React = require("react") as typeof import("react");
  return {
    default: (loader: () => Promise<{ default: React.ComponentType<Record<string, unknown>> }>) => {
      function Dynamic(props: Record<string, unknown>) {
        const [Comp, setComp] = React.useState<React.ComponentType<Record<string, unknown>> | null>(null);
        React.useEffect(() => {
          let live = true;
          void loader().then((mod) => {
            if (live) setComp(() => mod.default);
          });
          return () => {
            live = false;
          };
        }, []);
        return Comp ? React.createElement(Comp, props) : null;
      }
      return Dynamic;
    },
  };
});
vi.mock("@/lib/ThemeContext", () => ({ useTheme: () => ({ theme: "dark", toggleTheme: vi.fn() }) }));
vi.mock("@/lib/useViewport", () => ({
  useViewport: () => ({ isMobile: true, hasMounted: true, width: 390 }),
}));
vi.mock("@/lib/usePortfolio", () => ({
  usePortfolio: () => ({
    data: { positions: [], bankroll: 1_000_000, last_sync: NOW.toISOString() },
    loading: false,
    syncing: false,
    error: null,
    lastSync: NOW.toISOString(),
    syncNow: vi.fn(),
  }),
}));
vi.mock("@/lib/useOrders", () => ({
  useOrders: () => ({
    data: null,
    loading: false,
    syncing: false,
    error: "orders read failed",
    lastSync: null,
    syncNow: vi.fn(),
    updateData: vi.fn(),
  }),
}));
vi.mock("@/lib/useMarketHours", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/useMarketHours")>();
  return { ...actual, useMarketHours: () => actual.MarketState.CLOSED };
});
vi.mock("@/lib/useAutoSyncOnStale", () => ({ useAutoSyncOnStale: () => {} }));
vi.mock("@/lib/useSnapshotStaleness", () => ({
  SNAPSHOT_STALE_THRESHOLD_MS: 60_000,
  PORTFOLIO_SNAPSHOT_STALE_THRESHOLD_MS: 150_000,
  ORDERS_SNAPSHOT_STALE_THRESHOLD_MS: 480_000,
  useSnapshotStaleness: () => ({ isStale: false, state: "fresh", staleAgeMinutes: 0, tick: 0 }),
}));
vi.mock("@/lib/OrderActionsContext", () => ({
  useOrderActions: () => ({
    pendingCancels: new Map(),
    pendingModifies: new Map(),
    cancelledOrders: [],
    requestCancel: vi.fn(),
    requestModify: vi.fn(),
    pushNotification: vi.fn(),
    drainNotifications: () => [],
    subscribeNotifications: () => () => {},
    setOrdersUpdater: () => {},
    clearCancelled: vi.fn(),
  }),
  OrderActionsProvider: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock("@/lib/RealtimePricesContext", () => ({
  useRealtimePrices: () => ({
    prices: {},
    fundamentals: {},
    depths: {},
    tape: {},
    connected: false,
    ibConnected: true,
    ibIssue: null,
    ibStatusMessage: null,
    marketDataDegraded: false,
    error: null,
    publishSubscriptions: () => {},
  }),
}));
vi.mock("@/lib/useIndexQuoteFallback", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/useIndexQuoteFallback")>();
  return { ...actual, useIndexQuoteFallback: () => ({}) };
});
vi.mock("@/lib/useFuturesQuoteFallback", () => ({ useFuturesQuoteFallback: () => ({}) }));
vi.mock("@/lib/usePreviousClose", () => ({
  usePreviousClose: (p: Record<string, unknown>) => p,
}));
vi.mock("@/lib/futuresSession", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/futuresSession")>();
  return { ...actual, useGlobexOpen: () => false };
});
vi.mock("@/lib/useWatchlist", () => ({ useWatchlist: () => ({ watchlist: [] }) }));
vi.mock("@/lib/useRiskFreeRate", () => ({ useRiskFreeRate: () => 0.04 }));
vi.mock("@/lib/TickerDetailContext", () => ({
  useTickerDetail: () => ({
    chainContracts: [],
    depthSymbol: null,
    depthSymbols: [],
    depthFutureExpiry: null,
    setActiveTicker: () => {},
    setPrices: () => {},
    setFundamentals: () => {},
    setPortfolio: () => {},
    setOrders: () => {},
    setDepths: () => {},
    setTape: () => {},
  }),
}));
vi.mock("@/lib/offline/OfflineStatusContext", () => ({ useOfflineStatus: () => ({ offline: false }) }));
vi.mock("@/components/Sidebar", () => ({ default: () => null }));
vi.mock("@/components/Header", () => ({ default: () => null }));
vi.mock("@/components/MetricCards", () => ({ default: () => null }));
vi.mock("@/components/dashboard/DashboardSurface", () => ({ default: () => null }));
vi.mock("@/components/ChatLauncher", () => ({ default: () => null }));
vi.mock("@/components/DemoWelcomeModal", () => ({ default: () => null }));
vi.mock("@/components/mobile/MobileShell", () => ({ default: () => null }));
vi.mock("@/components/FooterTelemetryStrip", () => ({ default: () => null }));
vi.mock("@/components/OfflineBanner", () => ({ default: () => null }));
vi.mock("@/components/FuturesStrip", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/FuturesStrip")>();
  return { ...actual, default: () => null };
});
vi.mock("@/components/ui/InstrumentSkeleton", () => ({ default: () => null }));

import WorkspaceShell from "@/components/WorkspaceShell";
// The shell loads this chunk dynamically. Load it here, or its import time counts
// against the one-second findBy wait and the test times out on a busy runner.
import "@/components/WorkspaceSections";

afterEach(() => {
  cleanup();
});

describe("WorkspaceShell orders error wire", () => {
  it("shows the failed book on the phone instead of a loading pill", async () => {
    render(<WorkspaceShell section="orders" />);
    const failed = await screen.findByTestId("orders-loading");
    expect(failed.getAttribute("data-state")).toBe("error");
    expect(screen.getByTestId("orders-mobile-error")).toBeTruthy();
    expect(failed.textContent).toMatch(/Unavailable/);
    expect(failed.textContent).not.toMatch(/Loading orders/);
  });
});
