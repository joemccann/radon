/**
 * Mobile /orders layout at phone widths. Fixtures only: no broker calls.
 */
import { test, expect, type Page } from "@playwright/test";

const NOW = new Date("2026-07-09T15:00:00.000Z");

const PORTFOLIO_EMPTY = {
  bankroll: 1_000_000,
  peak_value: 1_000_000,
  last_sync: NOW.toISOString(),
  total_deployed_pct: 0,
  total_deployed_dollars: 0,
  remaining_capacity_pct: 100,
  position_count: 0,
  defined_risk_count: 0,
  undefined_risk_count: 0,
  avg_kelly_optimal: null,
  exposure: {},
  violations: [],
  account_summary: {
    net_liquidation: 1_000_000,
    daily_pnl: 0,
    unrealized_pnl: 0,
    realized_pnl: 0,
    settled_cash: 100_000,
    maintenance_margin: 0,
    excess_liquidity: 100_000,
    buying_power: 400_000,
    dividends: 0,
  },
  positions: [],
};

function stock(overrides: Record<string, unknown>) {
  const symbol = String(overrides.symbol ?? "XLP");
  const totalQuantity = (overrides.totalQuantity as number | undefined) ?? 10;
  return {
    orderId: 1,
    permId: 1001,
    symbol,
    contract: { conId: 1, symbol, secType: "STK", strike: null, right: null, expiry: null },
    action: "BUY",
    orderType: "LMT",
    totalQuantity,
    limitPrice: 1,
    auxPrice: null,
    status: "Submitted",
    filled: 0,
    remaining: totalQuantity,
    avgFillPrice: null,
    tif: "DAY",
    ...overrides,
  };
}

const POPULATED = {
  last_sync: NOW.toISOString(),
  open_count: 3,
  executed_count: 1,
  open_orders: [
    stock({ orderId: 1, permId: 1001, symbol: "XLP", totalQuantity: 125, limitPrice: 1, tif: "DAY" }),
    stock({
      orderId: 2,
      permId: 1002,
      symbol: "CBRS",
      action: "SELL",
      totalQuantity: 50,
      filled: 4,
      remaining: 46,
      limitPrice: 7.65,
      tif: "GTC",
    }),
    stock({
      orderId: 3,
      permId: 1003,
      symbol: "TQQQ",
      totalQuantity: 10,
      limitPrice: 40,
      tif: "GTC",
      outsideRth: true, // pragma: allowlist secret
    }),
  ],
  executed_orders: [
    {
      execId: "e1",
      symbol: "CBRS",
      contract: { conId: 12, symbol: "CBRS", secType: "STK", strike: null, right: null, expiry: null },
      side: "SLD",
      quantity: 3,
      avgPrice: 8,
      commission: 1,
      realizedPNL: 2033.94,
      time: NOW.toISOString(),
      exchange: "NYSE",
    },
  ],
};

async function stub(page: Page, orders: unknown) {
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await page.route("**/api/**", (route) => route.fulfill({ status: 503, json: { error: "Unmocked test endpoint" } }));
  await page.route("**/api/portfolio**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(PORTFOLIO_EMPTY) }),
  );
  await page.route("**/api/orders**", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(orders) }),
  );
  await page.route("**/api/flex-token", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: true, days_until_expiry: 14 }) }), // pragma: allowlist secret
  );
  await page.route("**/api/blotter**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ as_of: NOW.toISOString(), summary: { realized_pnl: 0 }, closed_trades: [], open_trades: [] }),
    }),
  );
  await page.route("**/api/cash-flows**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ rows: [], count: 0, from_date: "2026-04-10", summary: { deposits: 0, withdrawals: 0, dividends: 0, net: 0 }, last_synced_at: null }),
    }),
  );
  await page.route("**/api/prices**", (route) => route.abort());
  await page.route("**/api/ib-status", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ connected: false }) }),
  );
}

async function fits(page: Page, testId: string) {
  const box = await page.getByTestId(testId).boundingBox();
  const width = page.viewportSize()?.width ?? 0;
  expect(box).not.toBeNull();
  if (!box) return;
  expect(box.x).toBeGreaterThanOrEqual(-1);
  expect(box.x + box.width).toBeLessThanOrEqual(width + 1);
}

test.describe("mobile orders layout", () => {
  for (const width of [375, 390, 430]) {
    test(`filter, counts, and price stay inside ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.clock.install({ time: NOW });
      await stub(page, POPULATED);
      await page.goto("/orders");
      await expect(page.getByTestId("mobile-order-list")).toBeVisible();

      const tools = page.getByTestId("open-orders-tools");
      const overflow = await tools.evaluate((el) => el.scrollWidth > el.clientWidth + 1);
      expect(overflow).toBe(false);
      await fits(page, "open-orders-rth-count");
      await fits(page, "open-orders-ext-count");
      await fits(page, "open-orders-ovn-count");

      const card = page.getByTestId("mobile-order-single-1002");
      await expect(card.getByTestId("mobile-order-status")).toHaveText("Partial");
      await expect(card.getByTestId("mobile-order-session")).toHaveText("RTH");
      await expect(page.getByTestId("mobile-order-single-1003").getByTestId("mobile-order-session")).toHaveText("EXT");
      const priceBox = await card.locator(".m-order-price").boundingBox();
      const statusBox = await card.getByTestId("mobile-order-status").boundingBox();
      expect(priceBox && statusBox && priceBox.y + priceBox.height <= statusBox.y + 2).toBe(true); // pragma: allowlist secret

      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      const nav = page.locator(".mobile-tab-bar");
      const cash = page.locator("#orders-cash");
      await expect(nav).toBeVisible();
      const navBox = await nav.boundingBox();
      const cashBox = await cash.boundingBox();
      expect(navBox && cashBox).toBeTruthy();
      if (navBox && cashBox) {
        expect(cashBox.y + cashBox.height).toBeLessThanOrEqual(navBox.y + 1);
      }
    });
  }
});
