# Radon Web — CLAUDE.md

Frontend rules and correctness invariants for the Next.js app. Loaded automatically when cwd is anywhere under `web/`. The project root `CLAUDE.md` covers cross-cutting rules + the operator surface; this file covers everything UI-specific.

---

## Error presentation

P&L share timing: `orders/stockEntryTime.ts` matches stock executions by broker conId, consuming earlier closes before pairing the target close with opening lots. Fully matched history supplies the earliest consumed timestamp independently of existing price/P&L math. Missing identity/history remains unknown. `/api/share/pnl` derives duration from timestamps, preserves timestamp-only rows, and labels Pacific time with its actual PST/PDT offset; same-day date-only entries never invent intraday duration. Regression: `share-pnl-stock-timing.test.ts`, `share-pnl-timing-render.test.ts`, and the pictured TQQQ case in `mobile-executed-journal.spec.ts`.

Request, refresh, broker, validation and action errors use `RequestError` / `ErrorToast` (or the shared toast system), never inline banners. Preserve retry and retained-data guidance. Fatal framework fallbacks, financial risk conditions and stored diagnostic records are explicit exceptions; see `docs/reviews/2026-09-17-toast-errors.md`.

## Sortable Tables

Every product `<table>` uses `SortTh` + `useSort`. Structural exceptions set `data-sortable-exempt` to one of: `chain-layout`, `matrix`, `markdown`, `chrome`, `kit-demo`. Contract: `web/tests/sortable-table-contract.test.ts`.

## UI Taste

New or redesigned screens follow `.claude/skills/no-slop-app/SKILL.md` (tells, process, and which taste-skill rules Radon rejects). Generated-UI copy (AI cliches, "Oops", Lorem ipsum, placeholder names) is banned in `web/` and `site/` source. Contract: `web/tests/ui-copy-slop-contract.test.ts`.

## Production Build Constraint

Next.js 16 prerender crashes on `/_global-error` + `/_not-found` (root ClerkProvider not materialised in workers). `web/package.json` build uses `next build --experimental-build-mode=compile`. `app/error.tsx`, `app/[ticker]/not-found.tsx`, `app/global-error.tsx` use plain `<a>` + pure JSX (no `next/link`, no `useEffect`, no `globals.css`).

---

## ⚠️ Cache Contract — Snapshot Routes

Every Next.js GET handler reading live snapshot state **MUST** export `dynamic = "force-dynamic"`. Every client fetch hitting these routes **MUST** pass `cache: "no-store"`.

The covered route + hook set is pinned by the contract test: `web/tests/api-routes-no-cache-contract.test.ts`.

## Disk removed: Turso, then last-in-memory (2026-11-06)

API routes do not read snapshot state from `data/`. Sources of truth are Turso and IB. Snapshot routes read through `dbFirstRead` (`lib/dbFirstRead.ts`): a valid, non-degraded DB row is served and remembered under its `label`; a failed, timed-out, absent, future-dated or degraded read serves the last good entry (`source: "memory"`). `fresh` is always computed from the served read's own timestamp, so memory keeps a panel rendering through an outage and never makes dead data look current. A per-ticker read must put the ticker in its `label`. The key also carries the demo scope and DB URL, so a demo-scoped caller never receives memory stored for the operator. Memory starts empty on restart: that outage serves the route's missing state, never disk. Python keeps writing the JSON files for Python readers. Contract and reasoned allowlist: `tests/api-routes-no-disk-snapshot-contract.test.ts`.

`GET /api/ticker/news` tries Unusual Whales first. The Yahoo fallback is one search GET. The chart host does not carry headlines and is not called (PERF-085). Budget: `tests/ticker-news-yahoo-budget.test.ts`.

## Assistant catalog pin

Every `web/app/api/**/route.ts(x)` must `export const radonCapability` (`read` | `read.spawn` | `mutate.workspace` | `mutate.trading` | `admin` | `internal`, or a method map of those). Unclassified routes fail `web/tests/assistant-catalog-pin.test.ts`. New GET indicator routes are usually `"read"`. Chat `list_apis` / `call_api` are derived from those pins plus `scripts/api/assistant_catalog.py` (freshness: `web/tests/assistant-catalog-freshness.test.ts`). Do not add a third handwritten catalog. FastAPI twins (example: `/api/streaks` vs `/streaks/{ticker}`) are advertised as the FastAPI path. Next-only routes need a static loader in `web/lib/assistant/nextLoaders.ts`. A callable pin (`read` / `read.spawn` / `mutate.workspace`) auto-exposes the route to chat `call_api`: the only exclusion is `DENY_PREFIXES` in `web/lib/assistant/catalogBuild.ts`, and FastAPI `mutate.workspace` pins are operator-gated automatically (`isOperatorOnly`). Pin `internal`, `admin`, or `mutate.trading` when chat must never call the route.

**Offline-fallback exception (SW only, shipped 2026-07-22).** The service worker intercepts HTML navigations plus an allowlisted `/api` GET set NETWORK-FIRST. Cache Storage (a separate store from the HTTP cache the contract targets) is written on ok responses with real payloads and read ONLY when `fetch()` rejects (network failure) — never on `res.ok === false`, never as a race/timeout. Offline-served responses carry `X-Radon-Offline: 1` + `X-Radon-Cached-At`. Online behavior is byte-identical; `force-dynamic` + `no-store` remain mandatory and untouched. Decision logic lives in `web/public/sw-decisions.js`, pinned by `web/tests/sw-decisions.test.ts` + `web/tests/sw-smoke.test.ts`. Details that bite:

- Degraded 200s never enter the cache: `missing: true` bodies and per-route `API_BODY_VALIDATORS` (scanner needs `scan_time`, ticker-info needs non-empty `uw_info`) protect last-known-good from being overwritten by a 200-shaped failure.
- Cache schema version is folded into the pages/api cache NAMES (`radon-{pages,api}-<SW_VERSION>`); bump `SW_VERSION` in `sw-decisions.js` to invalidate. `radon-static-v1` is deliberately unversioned (cached offline HTML must keep finding its old hashed chunks) and bounded by `MAX_STATIC_ENTRIES` with the precache protected.
- Sign-out purges pages+api caches: `SignOutCachePurge` (mounted in `Providers`, needs Clerk context) posts `radon-clear-caches`.
- UX: `OfflineBanner` in WorkspaceShell ("OFFLINE · showing last known data · as of HH:MM:SS"); pure reducer in `lib/offline/offlineStatus.ts` — navigator events AND SW offline-served responses share a 2s enter debounce, 2 fetch failures in 45s trip, any success clears instantly. While offline: degraded banner suppressed (`deriveLiveDataError`), sidebar reads OFFLINE (not RELAY OFFLINE), mobile chip OFF. Hooks emit signals via `lib/offline/offlineSignals.ts` — HTTP 4xx/5xx are NOT offline signals (server reachable = online).
- Harness rule: settle every dispatched SW handler in tests — an un-awaited handler promise becomes an unhandled rejection that fails CI with all tests green (2026-07-22 repro).

---

## Combo / BAG Order Guardrails

- `ComboLeg.action` is structure: `LONG` is `BUY`, `SHORT` is `SELL`. Never derive the envelope action from debit or credit; entry keeps the envelope on BUY.
- A combo limit is a signed net price. Never `Math.abs()` it.
- Every order surface renders `<OrderRiskGate>`. Submit stays disabled unless `state.okToSubmit === true`.
- An unacknowledged order is `indeterminate`: check open orders before placing again. Never retry it automatically.

Full rules: [`.claude/rules/web-orders.md`](../.claude/rules/web-orders.md)

## Cancel / Modify Failure Propagation

- Absence from open orders is not a cancel. Only `cancelOutcome=cancelled` allows a replacement.
- A `permId` names the order. Never fall back to `orderId` when it is sent.
- Partial fills are edited in remaining quantity and transmitted as the new total.

Full rules: [`.claude/rules/web-orders.md`](../.claude/rules/web-orders.md)

## Calculations — Correctness Rules

- Credits negative, debits positive, through the whole display pipeline.
- `PortfolioLeg.avg_cost` is per contract for options (already x 100) and per share for stocks. Never multiply it by the multiplier.
- `resolveRealtimeMarketValue()` is the only live market-value walk, and `getTodayPnlDollars()` the only Today P&L. Never inline a copy.
- Day Chg % divides by yesterday's close value, never entry cost. A position opened today uses entry cost as its baseline.

Full rules: [`.claude/rules/web-pnl.md`](../.claude/rules/web-pnl.md)

## Component Cheat Sheet

One row per tab or component: key files, thresholds and the seams that broke before. Read the row before changing that component.

Full rules: [`.claude/rules/web-components.md`](../.claude/rules/web-components.md)

## Theme System

- **Selected web design (2026-09-05): A / Clear.** The user explicitly replaced the prior web visual constraints. `DESIGN_MEMORY.md`, `app/globals.css` and `app/clear.css` define the white/evergreen system, quiet dark counterpart, horizontal desktop navigation, four-destination mobile navigation, Inter hierarchy, 12px metadata floor and restrained 6/8/10px corners. Existing trading, authentication and realtime invariants are unchanged. The dashboard is account-first with a risk/research rail; all previous market-intelligence sections and visibility controls remain below. This rule supersedes older visual/dashboard descriptions above, not functional contracts.

- **Single source of truth:** `web/lib/ThemeContext.tsx` (`useTheme()`). Never duplicate theme state.
- **Pre-paint bootstrap:** `ThemeBootstrap.tsx` mounts in `<head>` and synchronously sets `data-theme` on `<html>` from `localStorage.theme` or `prefers-color-scheme` BEFORE React hydrates. Eliminates FOWT.
- **SSR theme pinned to `"dark"`** in `ThemeContext.tsx:SSR_THEME`. Provider's initial `useState` MUST return this constant — never read localStorage/matchMedia/`data-theme` during first render, or React #418 hydration mismatch fires for every light-theme user. Post-mount `useEffect` reconciles via `readClientTheme()`. Commit 68c6e57 + `tests/theme-provider-hydration.test.tsx`.
- **Brand tokens via `color-mix(in srgb, var(--token) X%, transparent)`** — never bake raw `rgba(R,G,B,α)`. Raw rgba doesn't shift between light/dark CSS vars; `color-mix` does. Tailwind `green-500`/`red-500` are NOT brand — replace with `var(--positive)`/`var(--negative)`.
- **`<meta name="theme-color">` owned by Next.js viewport metadata** — declare light/dark variants via `viewport.themeColor`. Do NOT mutate from client code.
- **`<head>` and `data-theme`** — root layout sets `suppressHydrationWarning` on `<html>`; `ThemeBootstrap` paints the attribute. Do not hardcode `data-theme="dark"` in JSX.
- **IB Gateway status display** — `IBStatusContext.displayStatus`: `connected | awaiting_2fa | unhealthy | unreachable | ib_offline | relay_offline`, derived from WS-relay + `/api/admin/health` (15s poll). Sidebar footer + MobileAppBar chip both read this. Amber `.status-dot-warn` for `awaiting_2fa`.
- **ETF Company tab filter** — `CompanyTab.tsx` hides equity-only stats (Market Cap, P/E, EPS, Next Earnings) when `uw_info.issue_type` matches `ETF|ETN|FUND|MUTUAL|REIT`. Drops Div Yield too for `INDEX|IDX`. Short stats scoping (2026-07-21): Shortable Shares + Borrow Fee render for stocks AND funds (real borrow markets), Public Float is equities-only, indexes get none and never fire the IB probe.

---

## LLM auth: subscriptions only (2026-09-18, absolute since 2026-10-26)

`web/lib/llm/provider.ts` is a credential-free adapter to the private standalone model gateway through authenticated FastAPI `/model-gateway/chat`. All production model requests use this interface; direct vendor HTTP requests, provider SDKs, model subprocesses and credential-file readers are forbidden in Next.js. The gateway owns the Antigravity-first default, capability filtering, model catalog, provider fallback, subscription authentication and refresh. Next.js never reads or sends a prepaid console key. The shared ladder does not read `GEMINI_API_KEY`. Gemini Decision 2 reads that key on the model gateway only ([external services](../docs/external-services.md)). Credential-returning web exports and `subscriptionAuth.ts` were retired on 2026-10-30.

Keep structured messages, tools, images, total request deadlines and cancellation intact. Antigravity is text-only; the gateway selects a capable provider for image or native-tool requests. `/api/models` reads the same service catalog and never manufactures local provider availability. Explicit selections are service-validated preferences, never a way to bypass capability or authentication gates. `ASSISTANT_MOCK` remains a deterministic local test seam. Seasonality retrieves only a fixed EquityClock image URL with redirects disabled and a 5 MB streaming limit, then submits base64 image bytes through `chat`. Explain and Humanizer keep their publication checks while using service-owned routing. Tests: `model-gateway-transport.test.ts`, `llm-provider.test.ts`, `llm-model-catalog.test.ts`, `llm-subscriptions-only.test.ts`.

## Auth (Next.js side)

- **Middleware** at `web/middleware.ts` enforces Clerk JWT. Clerk is enforced on localhost too. `RADON_AUTHLESS_TEST=1` for Playwright — but never on a live-Clerk deployment: `assertAuthlessTestFlagAbsentInProduction` (R-666) throws at middleware module load when the flag is set alongside a `pk_live_` Clerk key, failing the deploy at boot.
- **Clerk Frontend API proxy stays off.** `@clerk/nextjs` turns `frontendApiProxy` on by itself when the request host ends with `.vercel.app` and the key is live. This instance rejects those hosts, so middleware passes `frontendApiProxy: { enabled: false }`. Leaving the default on answers `/__clerk/*` with 400 `host_invalid` and breaks sign-in on the demo Vercel host. Pin: `web/tests/clerk-vercel-auto-proxy.test.ts`.
- **Mutating `/api` calls must be same-origin.** `web/middleware.ts` calls `sameOriginMutationResponse` before the session gate, and `requireRouteAccess` calls `decideSameOriginMutation` (`web/lib/sameOrigin.ts`). A browser mutation is accepted only when `Sec-Fetch-Site` is `same-origin`. `none` is rejected. When that header is absent, `Origin` has to match the allowlist in that module. A headerless caller is refused unless the function exempts it. Pin: `web/tests/same-origin-mutation.test.ts`.
- **WebSocket auth** via `scripts/api/ws_ticket.py` (30s TTL).
- **Auth-exempt at FastAPI** (also reachable from Next.js): `/health`, `/ws-ticket/validate`, `/demo/trial-expiry`, all `*/share` routes. (`/docs` + `/openapi.json` are trusted-local only since the 2026-06-28 audit — public callers get 401.)
- **Public `*/share/content` routes serve ONLY `tweet-<type>-<date>[-card-N].html` from directly inside `data/share_cards/`** (validator `web/lib/shareReportPath.ts`; writer dir `scripts/utils/share_cards.py`, the one checkout path both app containers can write). They are unauthenticated (link-preview exemption). Serving from `reports/` leaked portfolio/eval reports. Never widen to arbitrary paths.
- The middleware runs in Edge runtime — no `node:*` imports. Vitest passes in Node and won't catch it. See `feedback_middleware_edge_runtime.md` for the regression that pulled `node:crypto` in and crashed production with "Native module not found".
- **MFA is operator-scoped, not instance-wide** (see root `CLAUDE.md` § Credentials) — Clerk policy is "available/optional"; the operator account has TOTP enrolled so Clerk challenges it on every sign-in, while demo users sign in with the first factor only. Clerk enforces this server-side before minting a session JWT, so middleware (`userId` gate) and FastAPI Bearer auth need no MFA-specific code. Do NOT flip the policy to "required for all users".

---

## WebSocket State (`usePrices.ts`)

One `usePrices` instance, owned by `RealtimePricesProvider` in root `Providers`. Never mount it per page.

Full rules: [`.claude/rules/web-realtime.md`](../.claude/rules/web-realtime.md)

## L2 Order Book (depth-of-book) — `BookTab`

Gated on `RADON_DEPTH_ENABLED`, about three concurrent depth tickets. Only the focused subject subscribes.

Full rules: [`.claude/rules/web-realtime.md`](../.claude/rules/web-realtime.md)

## Bounded shutdown (`instrumentation.ts` → `lib/boundedShutdown.ts`)

Never raise `SHUTDOWN_GRACE_MS` (10 s) above the deploy's `STATE_WAIT_SECONDS`.

Full rules: [`.claude/rules/web-realtime.md`](../.claude/rules/web-realtime.md)

## Auto-sync is per-user rate-limited; tabs must not race it

Take the cooldown through `lib/autoSyncClaim.ts`. A 429 on a sync POST is coalescence, not an error to show.

Full rules: [`.claude/rules/web-realtime.md`](../.claude/rules/web-realtime.md)

## Requested market-data health (NF-3 / REL-318)

Order owners require relay, broker and non-degraded market data before the quote-age and risk gates. Never relax the quote-age gate.

Full rules: [`.claude/rules/web-realtime.md`](../.claude/rules/web-realtime.md)
