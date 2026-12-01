/**
 * @vitest-environment jsdom
 *
 * Each regime tab is its own route:
 *   /regime/cri  /regime/vcg  /regime/gex  /regime/grg
 * The bare /regime route redirects to /regime/cri, the sidebar nav points at
 * /regime/cri, and clicking a tab inside RegimePanel pushes the matching URL
 * (state lives in the URL, not in component state).
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { readFileSync, existsSync } from "fs";
import { join } from "path";
import React from "react";
import { render, cleanup, within } from "@testing-library/react";

const ROOT = join(__dirname, "..");
const read = (rel: string) => readFileSync(join(ROOT, rel), "utf-8");

// Each subroute page is INVOKED below, not grepped: a page that imports
// WorkspaceShell but returns null (or notFound()) has to fail here.
const { shellProps } = vi.hoisted(() => ({ shellProps: [] as Array<{ section?: string }> }));
vi.mock("@/components/WorkspaceShell", () => ({
  default: (props: { section?: string }) => {
    shellProps.push(props);
    return <div data-testid="workspace-shell-stub" data-section={props.section} />;
  },
}));

/* ─── 1. Sidebar / nav ─────────────────────────────────── */

describe("navItems — regime href targets the cri tab", () => {
  it("regime entry links to /regime/cri so users land on a real subroute", async () => {
    const { navItems } = await import("../lib/data");
    const regime = navItems.find((n) => n.route === "regime");
    expect(regime).toBeDefined();
    expect(regime!.href).toBe("/regime/cri");
  });
});

/* ─── 2. /regime root → /regime/cri redirect ───────────── */

describe.each([
  ["app/regime/page.tsx", "../app/regime/page", "/regime/cri"],
  ["app/regime/vol-cone/page.tsx", "../app/regime/vol-cone/page", "/scanner?mode=vol-cone"],
])("%s — invoking the page redirects", (_rel, mod, target) => {
  it(`calls redirect("${target}")`, async () => {
    const { redirect } = await import("next/navigation");
    vi.mocked(redirect).mockClear();
    const { default: Page } = await import(mod);
    Page({});
    expect(redirect).toHaveBeenCalledWith(target);
  });
});

/* ─── 3. Subroute pages render WorkspaceShell ──────────── */

describe.each([
  ["cri", "app/regime/cri/page.tsx"],
  ["vcg", "app/regime/vcg/page.tsx"],
  ["gex", "app/regime/gex/page.tsx"],
  ["grg", "app/regime/grg/page.tsx"],
  ["breadth", "app/regime/breadth/page.tsx"],
  ["high-low", "app/regime/high-low/page.tsx"],
  ["bpi", "app/regime/bpi/page.tsx"],
  ["margin", "app/regime/margin/page.tsx"],
  ["margin-roc", "app/regime/margin-roc/page.tsx"],
  ["quant", "app/regime/quant/page.tsx"],
  ["exports", "app/regime/exports/page.tsx"],
  ["straddle", "app/regime/straddle/page.tsx"],
  ["msr", "app/regime/msr/page.tsx"],
  ["cor", "app/regime/cor/page.tsx"],
  ["skew", "app/regime/skew/page.tsx"],
  ["skew2d", "app/regime/skew2d/page.tsx"],
  ["curve", "app/regime/curve/page.tsx"],
  ["credit", "app/regime/credit/page.tsx"],
  ["iei-hyg", "app/regime/iei-hyg/page.tsx"],
  ["credit-vix", "app/regime/credit-vix/page.tsx"],
  ["trin", "app/regime/trin/page.tsx"],
  ["divyield", "app/regime/divyield/page.tsx"],
  ["ma-ratio", "app/regime/ma-ratio/page.tsx"],
  ["rsi-oversold", "app/regime/rsi-oversold/page.tsx"],
  ["calm-streak", "app/regime/calm-streak/page.tsx"],
  ["hyad", "app/regime/hyad/page.tsx"],
  ["hhlev", "app/regime/hhlev/page.tsx"],
  ["cot", "app/regime/cot/page.tsx"],
  ["ats", "app/regime/ats/page.tsx"],
  ["short", "app/regime/short/page.tsx"],
  ["ivrank", "app/regime/ivrank/page.tsx"],
  ["iv-spread", "app/regime/iv-spread/page.tsx"],
  ["vixts", "app/regime/vixts/page.tsx"],
  ["vix-pc", "app/regime/vix-pc/page.tsx"],
  ["vix-model-spread", "app/regime/vix-model-spread/page.tsx"],
  ["panic-index", "app/regime/panic-index/page.tsx"],
  ["dispersion", "app/regime/dispersion/page.tsx"],
  ["streaks", "app/regime/streaks/page.tsx"],
  ["imbalance", "app/regime/imbalance/page.tsx"],
])("app/regime/%s/page.tsx exists and mounts WorkspaceShell", (tab, rel) => {
  it(`file ${rel} exists`, () => {
    expect(existsSync(join(ROOT, rel))).toBe(true);
  });

  it("renders a WorkspaceShell with section='regime'", async () => {
    shellProps.length = 0;
    const { default: Page } = await import(`../app/regime/${tab}/page`);
    const { container } = render(<Page />);
    expect(shellProps).toHaveLength(1);
    expect(shellProps[0].section).toBe("regime");
    expect(within(container).getByTestId("workspace-shell-stub")).toBeTruthy();
    cleanup();
  });
});

/* ─── 4. RegimePanel reads tab from URL + pushes on click ─ */

const pushSpy = vi.fn();
let mockedPathname = "/regime/cri";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: pushSpy, replace: vi.fn(), back: vi.fn(), forward: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => mockedPathname,
  useSearchParams: () => new URLSearchParams(),
  redirect: vi.fn(),
}));

// Heavy descendants render real DOM trees and pull in network/WS clients —
// stub them. We only care that RegimePanel selects the right child.
vi.mock("../components/VcgPanel", () => ({
  default: () => <div data-testid="vcg-panel-stub" />,
}));
vi.mock("../components/GexPanel", () => ({
  default: () => <div data-testid="gex-panel-stub" />,
}));
vi.mock("../components/GammaRotationPanel", () => ({
  default: () => <div data-testid="grg-panel-stub" />,
}));
vi.mock("../components/BreadthPanel", () => ({
  default: () => <div data-testid="breadth-panel-stub" />,
}));
vi.mock("../components/HighLowLinePanel", () => ({ default: () => <div data-testid="high-low-panel-stub" /> }));
vi.mock("../components/BpiPanel", () => ({
  default: () => <div data-testid="bpi-panel-stub" />,
}));
vi.mock("../components/AsiaExportLeadPanel", () => ({
  default: () => <div data-testid="exports-panel-stub" />,
}));
vi.mock("../components/MarginDebtPanel", () => ({
  default: () => <div data-testid="margin-panel-stub" />,
}));
vi.mock("../components/MarginRocPanel", () => ({
  default: () => <div data-testid="margin-roc-panel-stub" />,
}));
vi.mock("../components/QuantPanel", () => ({
  default: () => <div data-testid="quant-panel-stub" />,
}));
vi.mock("../components/StraddlePanel", () => ({
  default: () => <div data-testid="straddle-panel-stub" />,
}));
vi.mock("../components/MsrPanel", () => ({
  default: () => <div data-testid="msr-panel-stub" />,
}));
vi.mock("../components/CorPanel", () => ({
  default: () => <div data-testid="cor-panel-stub" />,
}));
vi.mock("../components/SkewPanel", () => ({
  default: () => <div data-testid="skew-panel-stub" />,
}));
vi.mock("../components/Skew2dPanel", () => ({
  default: () => <div data-testid="skew2d-panel-stub" />,
}));
vi.mock("../components/YieldCurvePanel", () => ({
  default: () => <div data-testid="curve-panel-stub" />,
}));
vi.mock("../components/CreditSpreadPanel", () => ({
  default: () => <div data-testid="credit-panel-stub" />,
}));
vi.mock("../components/IeiHygPanel", () => ({
  default: () => <div data-testid="iei-hyg-panel-stub" />,
}));
vi.mock("../components/CreditVixPanel", () => ({
  default: () => <div data-testid="credit-vix-panel-stub" />,
}));
vi.mock("../components/TrinPanel", () => ({
  default: () => <div data-testid="trin-panel-stub" />,
}));
vi.mock("../components/DivYieldPanel", () => ({
  default: () => <div data-testid="divyield-panel-stub" />,
}));
vi.mock("../components/MaRatioPanel", () => ({
  default: () => <div data-testid="ma-ratio-panel-stub" />,
}));
vi.mock("../components/RsiOversoldPanel", () => ({
  default: () => <div data-testid="rsi-oversold-panel-stub" />,
}));
vi.mock("../components/CalmStreakPanel", () => ({
  default: () => <div data-testid="calm-streak-panel-stub" />,
}));
vi.mock("../components/HyAdPanel", () => ({
  default: () => <div data-testid="hyad-panel-stub" />,
}));
vi.mock("../components/HhLevPanel", () => ({
  default: () => <div data-testid="hhlev-panel-stub" />,
}));
vi.mock("../components/equibles-cot/EquiblesCotPanel", () => ({
  default: () => <div data-testid="cot-panel-stub" />,
}));
vi.mock("../components/equibles-ats-venue-share/AtsVenueSharePanel", () => ({
  default: () => <div data-testid="ats-panel-stub" />,
}));
vi.mock("../components/equibles/EquiblesShortCrowdingPanel", () => ({
  default: () => <div data-testid="short-panel-stub" />
}));
vi.mock("../components/IvRankPanel", () => ({
  default: () => <div data-testid="ivrank-panel-stub" />,
}));
vi.mock("../components/IvSpreadPanel", () => ({
  default: () => <div data-testid="iv-spread-panel-stub" />,
}));
vi.mock("../components/VixTsPanel", () => ({
  default: () => <div data-testid="vixts-panel-stub" />,
}));
vi.mock("../components/VixModelSpreadPanel", () => ({
  default: () => <div data-testid="vix-model-spread-panel-stub" />,
}));
vi.mock("../components/VixPcPanel", () => ({
  default: () => <div data-testid="vix-pc-panel-stub" />,
}));
vi.mock("../components/PanicIndexPanel", () => ({
  default: () => <div data-testid="panic-index-panel-stub" />,
}));
vi.mock("../components/DispersionPanel", () => ({
  default: () => <div data-testid="dispersion-panel-stub" />,
}));
vi.mock("../components/StreaksPanel", () => ({
  default: () => <div data-testid="streaks-panel-stub" />,
}));
vi.mock("../components/ImbalancePanel", () => ({
  default: () => <div data-testid="imbalance-panel-stub" />,
}));
vi.mock("../components/CriHistoryChart", () => ({ default: () => null }));
vi.mock("../components/RegimeRelationshipView", () => ({ default: () => null }));
vi.mock("../components/ShareReportModal", () => ({ default: () => null }));
vi.mock("../lib/useRegime", () => ({
  useRegime: () => ({ data: null, syncing: false, lastSync: null, error: null, syncNow: vi.fn() }),
}));

// PERF-050: tab panels load through next/dynamic. Resolve the loader to
// the already-mocked panel so URL-driven selection stays a sync assertion.
vi.mock("next/dynamic", async () => {
  const React = await import("react");
  return {
    default: (loader: () => Promise<{ default: React.ComponentType }>) => {
      return function DynamicPanel(props: Record<string, unknown>) {
        const [Comp, setComp] = React.useState<React.ComponentType | null>(null);
        React.useEffect(() => {
          let cancelled = false;
          void Promise.resolve(loader()).then((mod) => {
            if (!cancelled) setComp(() => mod.default);
          });
          return () => {
            cancelled = true;
          };
        }, []);
        if (!Comp) return React.createElement("div", { "data-testid": "regime-tab-skeleton" });
        return React.createElement(Comp, props);
      };
    },
  };
});

import RegimePanel from "../components/RegimePanel";

describe("RegimePanel — tab is URL-driven", () => {
  beforeEach(() => {
    pushSpy.mockClear();
  });
  afterEach(() => {
    cleanup();
  });

  it("renders the CRI view when pathname is /regime/cri", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("gex-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("grg-panel-stub")).toBeNull();
  });

  it("renders the VCG panel when pathname is /regime/vcg", async () => {
    mockedPathname = "/regime/vcg";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("vcg-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("gex-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("grg-panel-stub")).toBeNull();
  });

  it("renders the GEX panel when pathname is /regime/gex", async () => {
    mockedPathname = "/regime/gex";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("gex-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("grg-panel-stub")).toBeNull();
  });

  it("renders the GRG panel when pathname is /regime/grg", async () => {
    mockedPathname = "/regime/grg";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("grg-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("gex-panel-stub")).toBeNull();
  });

  it("falls back to CRI for an unknown subpath", () => {
    mockedPathname = "/regime/bogus";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("gex-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("grg-panel-stub")).toBeNull();
  });

  it("clicking VCG tab pushes /regime/vcg", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^VCG$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/vcg");
  });

  it("clicking GEX tab pushes /regime/gex", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^GEX$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/gex");
  });

  it("clicking GRG tab pushes /regime/grg", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^GRG$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/grg");
  });

  it("renders the Breadth panel when pathname is /regime/breadth", async () => {
    mockedPathname = "/regime/breadth";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("breadth-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
  });

  it("clicking BREADTH tab pushes /regime/breadth", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^BREADTH$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/breadth");
  });

  it("renders the BPI panel when pathname is /regime/bpi", async () => {
    mockedPathname = "/regime/bpi";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("bpi-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("breadth-panel-stub")).toBeNull();
  });

  it("clicking BULLISH % tab pushes /regime/bpi", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^BULLISH %$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/bpi");
  });

  it("renders the margin ROC panel when pathname is /regime/margin-roc", async () => {
    mockedPathname = "/regime/margin-roc";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("margin-roc-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("margin-panel-stub")).toBeNull();
  });

  it("clicking MARGIN ROC tab pushes /regime/margin-roc", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^MARGIN ROC$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/margin-roc");
  });

  it("renders the Margin panel when pathname is /regime/margin", async () => {
    mockedPathname = "/regime/margin";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("margin-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("breadth-panel-stub")).toBeNull();
  });

  it("clicking MARGIN tab pushes /regime/margin", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^MARGIN$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/margin");
  });

  it("renders the Quant panel when pathname is /regime/quant", async () => {
    mockedPathname = "/regime/quant";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("quant-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("margin-panel-stub")).toBeNull();
  });

  it("clicking QUANT tab pushes /regime/quant", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^QUANT$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/quant");
  });

  it("renders the Straddle panel when pathname is /regime/straddle", async () => {
    mockedPathname = "/regime/straddle";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("straddle-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("margin-panel-stub")).toBeNull();
  });

  it("clicking STRADDLE tab pushes /regime/straddle", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^STRADDLE$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/straddle");
  });

  it("renders the MSR panel when pathname is /regime/msr", async () => {
    mockedPathname = "/regime/msr";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("msr-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("straddle-panel-stub")).toBeNull();
  });

  it("clicking MSR tab pushes /regime/msr", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^MSR$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/msr");
  });

  it("renders the Cor panel when pathname is /regime/cor", async () => {
    mockedPathname = "/regime/cor";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("cor-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("straddle-panel-stub")).toBeNull();
  });

  it("clicking COR tab pushes /regime/cor", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^COR$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/cor");
  });

  it("renders the Skew panel when pathname is /regime/skew", async () => {
    mockedPathname = "/regime/skew";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("skew-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("straddle-panel-stub")).toBeNull();
  });

  it("clicking SKEW tab pushes /regime/skew", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^SKEW$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/skew");
  });

  it("renders the Skew2d panel when pathname is /regime/skew2d", async () => {
    mockedPathname = "/regime/skew2d";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("skew2d-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("skew-panel-stub")).toBeNull();
  });

  it("clicking SKEW 2D tab pushes /regime/skew2d", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^SKEW 2D$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/skew2d");
  });

  it("renders the Yield Curve panel when pathname is /regime/curve", async () => {
    mockedPathname = "/regime/curve";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("curve-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("margin-panel-stub")).toBeNull();
  });

  it("clicking CURVE tab pushes /regime/curve", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^CURVE$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/curve");
  });

  it("renders the Credit Spread panel when pathname is /regime/credit", async () => {
    mockedPathname = "/regime/credit";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("credit-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("curve-panel-stub")).toBeNull();
  });

  it("clicking CREDIT tab pushes /regime/credit", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^CREDIT$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/credit");
  });

  it("renders the IEI/HYG panel when pathname is /regime/iei-hyg", async () => {
    mockedPathname = "/regime/iei-hyg";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("iei-hyg-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("credit-panel-stub")).toBeNull();
  });

  it("clicking TSY/HY tab pushes /regime/iei-hyg", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^TSY\/HY$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/iei-hyg");
  });

  it("renders the CREDIT/VIX panel when pathname is /regime/credit-vix", async () => {
    mockedPathname = "/regime/credit-vix";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("credit-vix-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("iei-hyg-panel-stub")).toBeNull();
    expect(within(container).queryByTestId("credit-panel-stub")).toBeNull();
  });

  it("clicking CREDIT/VIX tab pushes /regime/credit-vix", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^CREDIT\/VIX$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/credit-vix");
  });

  it("renders the TRIN panel when pathname is /regime/trin", async () => {
    mockedPathname = "/regime/trin";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("trin-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("iei-hyg-panel-stub")).toBeNull();
  });

  it("clicking TRIN tab pushes /regime/trin", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^TRIN$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/trin");
  });

  it("renders the DIV YIELD panel when pathname is /regime/divyield", async () => {
    mockedPathname = "/regime/divyield";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("divyield-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("trin-panel-stub")).toBeNull();
  });

  it("clicking DIV YIELD tab pushes /regime/divyield", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^DIV YIELD$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/divyield");
  });

  it("renders the MA RATIO panel when pathname is /regime/ma-ratio", async () => {
    mockedPathname = "/regime/ma-ratio";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("ma-ratio-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("divyield-panel-stub")).toBeNull();
    // "ma-ratio" must not be swallowed by the "margin" alternation.
    expect(within(container).queryByTestId("margin-panel-stub")).toBeNull();
  });

  it("clicking MA RATIO tab pushes /regime/ma-ratio", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^MA RATIO$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/ma-ratio");
  });

  it("renders the RSI OVERSOLD panel when pathname is /regime/rsi-oversold", async () => {
    mockedPathname = "/regime/rsi-oversold";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("rsi-oversold-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("ma-ratio-panel-stub")).toBeNull();
  });

  it("clicking RSI OVERSOLD tab pushes /regime/rsi-oversold", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^RSI OVERSOLD$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/rsi-oversold");
  });

  it("renders the CALM STREAK panel when pathname is /regime/calm-streak", async () => {
    mockedPathname = "/regime/calm-streak";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("calm-streak-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("ma-ratio-panel-stub")).toBeNull();
  });

  it("clicking CALM STREAK tab pushes /regime/calm-streak", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^CALM STREAK$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/calm-streak");
  });

  it("renders the HY AD panel when pathname is /regime/hyad", async () => {
    mockedPathname = "/regime/hyad";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("hyad-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("divyield-panel-stub")).toBeNull();
  });

  it("clicking HY AD tab pushes /regime/hyad", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^HY AD$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/hyad");
  });

  it("renders the HH LEV panel when pathname is /regime/hhlev", async () => {
    mockedPathname = "/regime/hhlev";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("hhlev-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("hyad-panel-stub")).toBeNull();
  });

  it("clicking HH LEV tab pushes /regime/hhlev", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^HH LEV$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/hhlev");
  });

  it("does not expose a VOL CONE regime tab", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(within(container).queryByRole("button", { name: /^VOL CONE$/ })).toBeNull();
  });

  it("renders the COT panel when pathname is /regime/cot", async () => {
    mockedPathname = "/regime/cot";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("cot-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("curve-panel-stub")).toBeNull();
  });

  it("clicking COT tab pushes /regime/cot", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^COT$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/cot");
  });

  it("renders the ATS venue-share panel when pathname is /regime/ats", async () => {
    mockedPathname = "/regime/ats";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("ats-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("cot-panel-stub")).toBeNull();
  });

  it("clicking ATS tab pushes /regime/ats", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^ATS$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/ats");
  });

  it("renders the short-crowding panel when pathname is /regime/short", async () => {
    mockedPathname = "/regime/short";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("short-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("ats-panel-stub")).toBeNull();
  });

  it("clicking SHORT tab pushes /regime/short", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^SHORT$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/short");
  });

  it("renders the IV Rank panel when pathname is /regime/ivrank", async () => {
    mockedPathname = "/regime/ivrank";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("ivrank-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("short-panel-stub")).toBeNull();
  });

  it("clicking IV RANK tab pushes /regime/ivrank", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^IV RANK$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/ivrank");
  });

  it("renders the IV SPREAD panel when pathname is /regime/iv-spread", async () => {
    mockedPathname = "/regime/iv-spread";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("iv-spread-panel-stub")).toBeTruthy();
    // "iv-spread" shares a prefix with "ivrank": neither may swallow the other.
    expect(within(container).queryByTestId("ivrank-panel-stub")).toBeNull();
  });

  it("clicking IV SPREAD tab pushes /regime/iv-spread", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^IV SPREAD$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/iv-spread");
  });

  it("renders the VIX TS panel when pathname is /regime/vixts", async () => {
    mockedPathname = "/regime/vixts";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("vixts-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("ivrank-panel-stub")).toBeNull();
  });

  it("clicking VIX TS tab pushes /regime/vixts", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^VIX TS$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/vixts");
  });

  it("renders and navigates to the VIX model panel", async () => {
    mockedPathname = "/regime/vix-model-spread";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("vix-model-spread-panel-stub")).toBeTruthy();
    within(container).getByRole("button", { name: /^VIX MODEL$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/vix-model-spread");
  });

  it("renders the VIX P/C panel when pathname is /regime/vix-pc", async () => {
    mockedPathname = "/regime/vix-pc";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("vix-pc-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vixts-panel-stub")).toBeNull();
  });

  it("clicking VIX P/C tab pushes /regime/vix-pc", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^VIX P\/C$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/vix-pc");
  });

  it("renders the Panic Proxy panel when pathname is /regime/panic-index", async () => {
    mockedPathname = "/regime/panic-index";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("panic-index-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vixts-panel-stub")).toBeNull();
  });

  it("clicking PANIC tab pushes /regime/panic-index", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^PANIC$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/panic-index");
  });

  it("renders the DISPERSION panel when pathname is /regime/dispersion", async () => {
    mockedPathname = "/regime/dispersion";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("dispersion-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("vixts-panel-stub")).toBeNull();
  });

  it("clicking DISPERSION tab pushes /regime/dispersion", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^DISPERSION$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/dispersion");
  });

  it("renders the STREAKS panel when pathname is /regime/streaks", async () => {
    mockedPathname = "/regime/streaks";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("streaks-panel-stub")).toBeTruthy();
    expect(within(container).queryByTestId("straddle-panel-stub")).toBeNull();
  });

  it("clicking STREAKS tab pushes /regime/streaks", () => {
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^STREAKS$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/streaks");
  });

  it("clicking CRI from VCG pushes /regime/cri", () => {
    mockedPathname = "/regime/vcg";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^CRI$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/cri");
  });
});

/* ─── 5. RegimePanel no longer owns tab state ──────────── */

describe("RegimePanel — the URL, not component state, owns the active tab", () => {
  afterEach(() => cleanup());

  it("clicking a tab does not switch the view while the pathname is unchanged", () => {
    // If the panel kept its own activeTab state, clicking VCG would render the
    // VCG stub immediately. The URL is the single source of truth, so the view
    // must not move until the router lands on the new pathname.
    mockedPathname = "/regime/cri";
    const { container } = render(<RegimePanel prices={{}} />);
    within(container).getByRole("button", { name: /^VCG$/ }).click();

    expect(pushSpy).toHaveBeenCalledWith("/regime/vcg");
    expect(within(container).queryByTestId("vcg-panel-stub")).toBeNull();
  });
});

describe("export lead route", () => {
  it("registers exports under Models with its desktop label", async () => {
    const { REGIME_RAIL_GROUPS, REGIME_TAB_LABEL, FLAGGABLE_REGIME_TABS } = await import("../lib/regimeRail");
    expect(REGIME_RAIL_GROUPS.find((group) => group.label === "Models")?.tabs).toContain("exports");
    expect(REGIME_TAB_LABEL.exports).toBe("EXPORT LEAD");
    expect(FLAGGABLE_REGIME_TABS).not.toContain("exports");
  });
  afterEach(() => cleanup());
  it("mounts the export panel and navigates through the Models rail", async () => {
    mockedPathname = "/regime/exports";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("exports-panel-stub")).toBeTruthy();
    within(container).getByRole("button", { name: /^EXPORT LEAD$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/exports");
  });
});

 describe("High-Low route", () => {
  afterEach(() => cleanup());
  it("renders and navigates through the breadth rail", async () => {
    mockedPathname = "/regime/high-low";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("high-low-panel-stub")).toBeTruthy();
    within(container).getByRole("button", { name: /^HIGH LOW$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/high-low");
  });
 });

 describe("Imbalance route", () => {
  afterEach(() => cleanup());
  it("renders and navigates through the breadth rail", async () => {
    mockedPathname = "/regime/imbalance";
    const { container } = render(<RegimePanel prices={{}} />);
    expect(await within(container).findByTestId("imbalance-panel-stub")).toBeTruthy();
    within(container).getByRole("button", { name: /^IMBALANCE$/ }).click();
    expect(pushSpy).toHaveBeenCalledWith("/regime/imbalance");
  });
 });
