# Radon Newsfeed Scraper — CLAUDE.md

Headless Playwright scraper for themarketear.com → dashboard newsfeed. Loaded when cwd is under `scripts/newsfeed/`.

Module split: `paths`, `browser`, `auth`, `authGate` (renewal window + failure backoff), `cdp`, `extract`, `media`, `store`, `tagger`, `vision_tagger`, `taxonomy`, `scheduler`, `index`. Output shape locked by `web/components/DashboardNewsFeed.tsx` (`MarketEarPost`).

---

## Key Behaviors

- **Headless Playwright** replaces chrome-cdp. Every 6h renew the product cookie through the same-account Firebase seed `MARKETDESK_FIREBASE_REFRESH_TOKEN`, bound to `THEMARKETEAR_EMAIL`; `THEMARKETEAR_PASSWORD` is optional legacy fallback. Cookie/localStorage state is `data/newsfeed-storage.json`; own rotated grant is `data/newsfeed-firebase.json` (both 0600). Require advanced expiry and real premium content. `cdp.js` is a back-compat shim.
- **IPv4 forced** for `themarketear.com` CDN (model networking is gateway-owned) — AAAA-unreachable from residential IPv6.
- **Cookie-gated images:** `media.js` accepts a `getCookieHeader` callback; Playwright `context.cookies()` follows `/images/<hash>.png` 301 → digitaloceanspaces. A download whose URLs are already cached does not call that callback (PERF-084). A miss still resolves the jar once per `download()` and sends it. A failed fetch is not cached.
- **Rollover** at 500 KB → archive + keep ⌈N × 0.2⌉. `mergePosts` preserves `tags`.
- A clean scrape upserts only the posts that scrape, image hydration, or tagging changed. A failed Turso write still retries the stored feed, because that recovery does not know which rows landed.

---

## Tagging Pipeline

Router: vision tagger for posts with images; text tagger otherwise.

- **Vision tagger:** sends bounded local image bytes and captions to the standalone gateway, which selects an image-capable provider.
- **Text tagger:** same private gateway JSON interface with `purpose: newsfeed-tags`; the service owns Antigravity-first routing, authentication and refresh. Soft-fail when the gateway cannot complete.
- The `slm-tagger` experiment is unwired (its verdict failed every gate). No request path imports `scripts/newsfeed/slm`, the gateway refuses the `slm-tagger` provider, and `RADON_SLM_TAGGER_MODE` is ignored. The package, admin page and units are removed in a follow-up PR.
- Exactly **3 tags per post**, free-form on the ladder.
- **Naming** (`__normaliseTags`): UPPERCASE, multi-word `UPPERCASE-KEBAB-CASE` (`PUT-CALL-RATIO`), allowed `A-Z 0-9 - &`, case-insensitive dedup.
- `hydrateTags` skips posts with `tags.length >= 3` unless `force=true`.
- `data/tag_taxonomy.json` is untracked and runtime-owned (Turso `tag_taxonomy` is canonical). Filter chips on the dashboard auto-derive from it.
- Any keyed ladder provider is sufficient for text tagging.

---

## Image Attribution Bug (2026-05-22)

themarketear inserts `assets/images/generic.png` as JSON-LD `schema.image` for image-less posts. The scraper used to honour `schema.image` even when the article DOM had no `<img>`, downloading and caching the generic.png bytes (which happened to be the EMB candlestick chart). Every subsequent text-only post inherited that file.

Fixes:
- `scripts/newsfeed/extract.js` no longer reads `schema.image` unconditionally.
- `scripts/newsfeed/media.js:hydrateLocalImages` clears stale images on empty re-scrape.

Commit b405267.

---

## Backfill + Re-tag

- `scripts/newsfeed/backfill_tags.js`. `--retag` re-tags all posts. Throttles to ~24 req/min.
- `concurrently` env quirk: `index.js` explicitly loads `web/.env` + root `.env` via `dotenv`.

---

## Env Overrides

`RADON_NEWSFEED_DATA_DIR`, `RADON_NEWSFEED_POSTS_FILE`, `RADON_NEWSFEED_ARCHIVE_DIR`, `RADON_NEWSFEED_MEDIA_DIR`, `RADON_NEWSFEED_PUBLIC_ROOT`, `CDP_CLI`.

---

## Filter UI Contract

Per-post chips with AND-semantics when ≥2 are active. Active filters render as a top bar with `×` per chip + "Clear all". Deep-link: `/dashboard?tags=BTC,vol`. URL writes happen in a post-commit `useEffect`.

---

## Tests

64 cases across `newsfeed-{scraper,tagger,taxonomy,time}`, `dashboard-newsfeed-{pagination,tag-filter}`.

---

## Hetzner Resident

Newsfeed runs on the VPS, not laptop. Session at `data/newsfeed-storage.json` (gitignored). On Hetzner `RADON_MEDIA_REMOTE=/var/lib/radon/media/` (compat symlink `~/radon-cloud/media`). Service: `radon-newsfeed.service` (`Restart=on-failure`).

For local one-shot debug: `node scripts/newsfeed/index.js --once`.

## Bounded shutdown

SIGTERM/SIGINT go through `scheduler.js:createShutdown`: abort the loop, then
`process.exit(0)` after `SHUTDOWN_GRACE_MS` (10 s) if the run has not settled.
A Playwright scrape mid-flight does not observe the abort; before this the unit
lived until systemd's 90 s SIGKILL, longer than the deploy waits for it to go
inactive, and three releases rolled back on 2026-08-24. Test:
`web/tests/newsfeed-shutdown.test.ts`.

Both taggers retain exactly three normalized tags. Rejected normalized results continue only with a service-issued traversal token; caller code never iterates providers or resets the service budget. The shared Node client bounds request/response bytes and total time and forwards cancellation.
