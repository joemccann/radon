# Indicators

Owner specs for regime tabs and the cheap-wing scanner. Add a row here when a spec ships. Do not copy signal math into the root README.

Scheduled indicator units load `EnvironmentFile=/etc/radon/env`. `/home/radon/radon-cloud/.env` is retired.

A spec's "Production installation and schedule" section owns its unit install, timer and heartbeat contract, where it has one. `cloud/CLAUDE.md` only links there.

A Next indicator route reads Turso through `dbFirstRead`, then the last good in-memory snapshot for that label. The writer's JSON file is not that read. When a spec's API section names that file as the route read, this sentence wins.

| Slug | Route | Service | Spec |
|---|---|---|---|
| vol-cone | `/scanner?mode=vol-cone` | `vol-cone`, `vol-cone-intraday` | [vol-cone.md](vol-cone.md) |
| vol-skew-mr | `/scanner?mode=vol-skew-mr` | `vol-skew-mr` (on-demand) | [vol-skew-mr.md](vol-skew-mr.md) |
| skew | `/regime/skew` | `skew` | [skew.md](skew.md) |
| skew2d | `/regime/skew2d` | `skew2d` | [skew2d.md](skew2d.md) |
| straddle | `/regime/straddle` | `straddle` | [straddle.md](straddle.md) (daily 03:25 UTC, after Cboe's EST SPX publish; LIVE measures from the prior session's close) |
| msr | `/regime/msr` | `msr` | [msr.md](msr.md) |
| cor | `/regime/cor` | `cor` | [cor.md](cor.md) |
| vixcor | `/regime/vixcor` | `vixcor`, `vixcor:live` | [vixcor.md](vixcor.md) (provisional current session every 5 min 09:00-15:55 ET + 02:35 UTC official) |
| ivrank | `/regime/ivrank` | `ivrank` | [ivrank.md](ivrank.md) (every 5 min in ET trading hours + 22:10 UTC final) |
| iv-spread | `/regime/iv-spread` | `iv-spread` | [iv-spread.md](iv-spread.md) (snapshot write is hrana-bounded by `PERSIST_BUDGET_S`; timer every 5 min 09:00-16:55 ET Mon-Fri for the in-progress session, final 22:15 UTC between ivrank 22:10 and dispersion 22:20, recovery 23:15 UTC; gateway blips re-probed via `GATEWAY_RECHECK_DELAYS_S`) |
| curve | `/regime/curve` | `yield-curve` | [curve.md](curve.md) (a missing current-year archive before 22:30 UTC on the first trading day keeps the prior session and exits 0) |
| credit | `/regime/credit` | `credit-spread` | [credit.md](credit.md) |
| iei-hyg | `/regime/iei-hyg` | `iei-hyg` | [iei-hyg.md](iei-hyg.md) (tab renamed TSY/HY 2026-08-23) |
| credit-vix | `/regime/credit-vix` | `credit-vix` | [credit-vix.md](credit-vix.md) (SHY minus HYG vs VIX; diagnostic I/O limits; a Turso 502/503/504 history write keeps the error row and exits 0) |
| trin | `/regime/trin` | `trin` | [trin.md](trin.md) (spec; build in flight) |
| divyield | `/regime/divyield` | `div-yield` | [divyield.md](divyield.md) |
| ma-ratio | `/regime/ma-ratio` | `ma-ratio` | [ma-ratio.md](ma-ratio.md) (timer 16:20 ET, close-anchored across DST) |
| rsi-oversold | `/regime/rsi-oversold` | `rsi-oversold` | [rsi-oversold.md](rsi-oversold.md) (timer 16:40 ET, 20 min behind ma-ratio) |
| calm-streak | `/regime/calm-streak` | `calm-streak` | [calm-streak.md](calm-streak.md) (migration renumbered 0074 to 0076 2026-09-17; `migrate.py` now refuses duplicate version numbers; an empty Cboe SPX body keeps last-good, 2026-10-10; historical JSON sends `Referer: https://www.cboe.com/` so Cloudflare does not 403, 2026-11-20) |
| record-high-breadth | `/regime/record-high-breadth` | `record-high-breadth` | [Implementation](record-high-breadth-validation.md), [source parity](record-high-breadth-source-parity.md) (TradingView variant; a 0.01 count is read as zero; formula suite is `scripts/tests/test_record_high_breadth.py`) |
| imbalance | `/regime/imbalance` | `imbalance` | [imbalance.md](imbalance.md) (TradingView USI trade-count ASK-BID; timer Mon..Fri 18:45 ET) |
| hyad | `/regime/hyad` | `hy-ad` | [hyad.md](hyad.md) (SPX history uses stored Cboe closes for dates absent from credit history) |
| hhlev | `/regime/hhlev` | `hhlev` | [hhlev.md](hhlev.md) |
| margin-roc | `/regime/margin-roc` | reads `margin-debt` | [margin-roc.md](margin-roc.md) (no new timer; 15-month rate of change of the existing FINRA debit-balance snapshot) |
| vixts | `/regime/vixts` | `vixts` | [vixts.md](vixts.md); provisional current-session row every 5 minutes in ET trading hours |
| vix-pc | `/regime/vix-pc` | `vix-pc` | [vix-pc.md](vix-pc.md) (migration `0097_vix_pc.sql` is version 97); 5-minute refresh in ET trading hours |
| high-low | `/regime/high-low` | `high-low-line` | [high-low.md](high-low.md); operator-only common-stock breadth, Daily/Weekly StochRSI and SAR. Daily bars may end at 16:00 or, on an early close, 13:00 ET. The spec is the only procedure and cites no path outside this repo. |
| exports | `/regime/exports` | `asia-export-lead` | [Specification](exports.md); official total exports, three-month mean, optional six-month display alignment; licensed EPS comparison deferred |
| vix-model-spread | `/regime/vix-model-spread` | `vix-model-spread` | [Specification](vix-model-spread.md), [source research](vix-model-spread-source-research.md); personal operator use, 20/252-session bands; provisional current-session row every 5 minutes in ET trading hours |
| panic-index | `/regime/panic-index` | `panic-index` | [panic-index.md](panic-index.md) (shipped. Radon proxy of the GS S&T Panic Index, not the GS index); provisional current-session row every 5 minutes in ET trading hours, SKEW held at its last official close until Cboe posts it |
| dispersion | `/regime/dispersion` | `dispersion` | [dispersion.md](dispersion.md) (22:20 UTC sweep, 23:20 UTC if a deploy killed the first run) |
| streaks | `/regime/streaks` | on-demand, no timer | [streaks.md](streaks.md) (FastAPI bounds concurrent vendor ladders with a 429, 2026-11-30) |
| quant | `/regime/quant` | `quant-targets`, `quant-execute` | [quant-strategies.md](../quant-strategies.md) (systematic sleeve, outside the Four Gates) |

`divyield` oneshot `TimeoutStartSec=2100` covers a tarpitted Yahoo constituent sweep (`SWEEP_BUDGET_S=1800` plus one in-flight fetch). 900s SIGTERM'd the 2026-08-24 run.

`vol-cone` is the only indicator with two writers: an EOD run that stores the completed session and a 15m live pass that re-ranks today's chain against it (`is_intraday`), so the tab is tradeable during the session rather than a day stale.

`/regime/vol-cone` redirects to the scanner. Pattern for a new indicator: `.claude/skills/new-indicator/SKILL.md`.

`vol-cone` is the only indicator that deep-links into the ORDER BUILDER: a
`CHEAP_WINGS` / `CHEAP_ATM` row links to
`/{TICKER}?deck=c&expiry=…&src=vol-cone&legs=…`, and the chain labels the
builder `PREFILLED FROM VOL CONE` off that `src`. Any other `src` falls back to
`PREFILLED FROM THETA HARVESTER`, so a new indicator that prefills the builder
must add its own `src` value rather than reuse one.

A price-series indicator whose every source (IB, Robinhood when configured, UW, Yahoo) fails must re-serve
its cache as `status: "stale_source"` with an `error` heartbeat, never a fresh `ok`
over unconfirmed data: the watchdog gates purely on the 26h heartbeat window, so an
`ok` here pins it open through a permanent outage. Pattern: `fetch_ivrank._serve_cached`,
mirrored by [ivrank.md](ivrank.md), [credit.md](credit.md) and [iei-hyg.md](iei-hyg.md).

A daily cycle that asks IB for 1Y and merges over the store never grows the store
past a year. A store shallower than the series' depth target deep-seeds IB 20Y until
it reaches that target, then returns to 1Y. Pattern: `fetch_msr._needs_deep_seed`,
`fetch_iei_hyg.needs_deep_seed` (target: HYG inception, 2007-04-11).
When IB's own depth stops short of the target, the older dates fill from the
next rungs only (`fetch_iei_hyg.deepen_shallow_tickers`).

A derived indicator must tell an explained parent lag apart from a broken
parent, or a spent UW daily cap fails its unit and pages a P1 every run. See
[skew2d.md](skew2d.md) "Parent lag — stale vs embargoed".

Every UW-backed indicator shares one daily-cap breaker,
`scripts/utils/uw_embargo.py`. Give a new writer its own sidecar file through
`UwEmbargo(service, path_source)`; do not re-implement the reset arithmetic.

The Vol/Skew MR scanner measures 25-delta put-minus-call IV history for one listed expiry nearest 30 DTE. Missing history is shown explicitly and cannot satisfy the skew gate; see [source and comparability rules](vol-skew-mr.md#data-sources-per-ticker). The per-ticker flow report (`/flow-analysis/<TICKER>`) embeds the same snapshot as its `skew` block; see [shared skew snapshot](vol-skew-mr.md#shared-skew-snapshot).

CREDIT/VIX unavailable-source behavior is documented in
[credit-vix.md](credit-vix.md#unavailable-aligned-data): a missing three-leg
date intersection preserves history but cannot publish a current regime.
