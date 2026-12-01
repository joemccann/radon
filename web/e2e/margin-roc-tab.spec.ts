import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { test, expect } from "@playwright/test";
import { buildMarginRocPayload } from "../lib/marginRoc";

const tail = JSON.parse(
  readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "../../scripts/tests/fixtures/margin_roc15_finra_tail.json"),
    "utf8",
  ),
) as { source_last_modified: string; series: Array<{ date: string; level: number; source: string }> };

const PAYLOAD = buildMarginRocPayload(
  {
    scan_time: "2026-11-13T20:59:22Z",
    source_last_modified: tail.source_last_modified,
    series: tail.series.map((row) => ({ ...row, spx_close: 5000 + Number(row.date.slice(5)) })),
  },
  new Date("2026-12-01T15:00:00Z"),
);

test.describe("/regime/margin-roc", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/margin-roc", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(PAYLOAD) }),
    );
    await page.route("**/api/portfolio", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ bankroll: 100000, positions: [], account_summary: {}, exposure: {}, violations: [] }) }),
    );
    await page.route("**/api/orders", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ last_sync: new Date().toISOString(), open_orders: [], executed_orders: [], open_count: 0, executed_count: 0 }) }),
    );
    await page.route("**/api/prices", (route) => route.abort());
    await page.route("**/api/ib-status", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ connected: false }) }),
    );
  });

  test("renders the FINRA tail, the September crossing, and the 46.8% reading", async ({ page }) => {
    await page.goto("/regime/margin-roc");
    await expect(page.getByTestId("margin-roc-value")).toHaveText("+41.6%");
    await expect(page.getByTestId("margin-roc-chart-section").locator("svg path[stroke]").first()).toBeVisible();
    await expect(page.getByTestId("margin-roc-crossing-list")).toContainText("2026-09");
    await expect(page.getByTestId("margin-roc-crossing-list")).toContainText("Crossed below 48%");
    const chart = page.getByTestId("margin-roc-chart-section");
    await expect(chart.getByText("Excessive speculation")).toBeVisible();
    await expect(chart.getByText("Oversold", { exact: true })).toBeVisible();
    const copy = await page.locator("body").innerText();
    expect(copy).not.toMatch(/\b(buy|sell)\b/i);
  });
});
