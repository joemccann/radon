# Short Locate / Borrow Playbook

Written 2026-06-12 after the SPCX (SpaceX IPO-day) short rejection. Covers: pre-short checks,
every IB locate/borrow surface, IPO-specific behavior, what "Order Inactive" means in Radon,
and borrow-cost math.

---

## 1. Pre-short checklist (run BEFORE submitting a SELL with no position)

1. **Shortable tier** — IB tick 46 (generic tick 236). Documented bands (code against bands, not literals):
   - `> 2.5` (in practice 3.0): easy to borrow, ≥1000 shares available
   - `> 1.5` (in practice 2.0): **locate required** (hard-to-borrow) — API shorts will likely reject
   - `≤ 1.5` (in practice 1.0): not shortable
2. **Shortable shares** — tick 89 (same generic tick 236, TWS Build 974+). `NaN`/never-ticks = IB publishing zero inventory.
3. **Fee/rebate rate** — NOT available via the TWS API. Sources: Client Portal SLB tool, TWS SLB Rates window, the shortstock FTP file, or UW `/api/shorts/{ticker}/data` (mirrors the IB file). Validate freshness AND instrument name — recycled tickers serve stale rows (SPCX returned 2026-04-07 data for a defunct SPAC ETF).
4. **SSR (Rule 201)** — only triggers on a −10% intraday drop vs prior close; restricts to above-bid pricing that day + next. Irrelevant for day-one IPOs (no prior close) and for stocks trading up.
5. **Carry math** — see §5. A 100% APR borrow costs ~1.4%/week; the trade needs to outrun that.

## 2. Where to check locate/borrow at IB

| Surface | How | Gives |
|---|---|---|
| Client Portal | Get Help (?) → "Short Securities (SLB) Availability" | qty available, # lenders, indicative borrow rate, history, bulk lookup |
| TWS | Mosaic → New Window → "SLB Rates" (Classic: Analytical Tools → SLB Rates); also "Shortable"/"Fee Rate" columns | charted daily rate history, intraday loan time & sales |
| Shortstock file | `ftp://shortstock:@ftp3.interactivebrokers.com/usa.txt` (FTP port 21, ~15-min updates) | `#SYM\|CUR\|NAME\|CON\|ISIN\|REBATERATE\|FEERATE\|AVAILABLE\|` |
| TWS API | `reqMktData(contract, "236", snapshot=False)` — streaming ONLY, never snapshot+generic (commit d6cc6ce) | tick 46 (difficulty), tick 89 (shares). **No fee-rate tick exists.** |
| UW mirror | `uw_client.get_short_data(ticker)` (`scripts/clients/uw_client.py:676`) | IB file fields (`short_shares_available`, `fee_rate`, `rebate_rate`) — check timestamp + name |

Caveat (checked 2026-06-12): FTP port 21 to ftp3/ftp2.interactivebrokers.com timed out from both
the laptop and the Hetzner VPS. Treat that file as a fallback. Fee and rebate in the
short-availability route come from a fresh `get_short_data` row when IB has no tick.
After a reject, use section 4. Do not open a second `reqMktData` socket beside that route.

## 3. IPO-day rules of thumb

- **Day one: assume no borrow.** Reg SHO 203(b)(1) bars a broker from accepting a short without a
  locate; IPO allocations (priced after 4:30 pm ET) settle T+2, so no shares have reached custodial
  accounts and no lender holds them. The underwriting syndicate is itself net short via the
  greenshoe. IB marks the name non-shortable until its SLB system shows real inventory.
- **Borrow appears** days-to-weeks post-IPO: settlement + custodian enrollment into lending
  programs; flipped shares landing in margin accounts become lendable first.
- **Early fee is extreme** — scarcity pricing, routinely tens-of-percent to triple-digit APR for hot
  deals; eases as supply enrolls, spikes again into lockup expiry.
- Day-one shorting you see on the tape is 203(b)(2)-exempt market makers and negotiated
  institutional borrows, not locate-based retail/API shorts.
- Synthetic alternative: options usually list a few days post-IPO; puts embed the same borrow cost.

## 4. "Order Inactive": where the reason lives

**Symptom:** a short sale comes back `Inactive`, or place returns an error, and the broker reason is needed before any decision about borrow.

**Prerequisites:** read access to the `radon-api` journal, and an authenticated call to `GET /api/short-availability/{ticker}`. This diagnosis does not place, cancel, or modify an order.

**Blast radius:** reading the journal and that route does not submit an order. Re-placing a rejected short can create a second live order. A separate market-data socket is outside this path: the route already uses the data-pool streaming probe, and snapshot generic ticks do not return ticks 46 and 89.

**IB semantics:** `Inactive` means the order was received and is not working (rejected or held). The reason arrives as a separate async error, classically code 201. `whyHeld` is essentially never populated on 201 rejects. [OrderStatus Values](ib_tws_api.md#orderstatus-values) covers both an outside-hours hold and a short-sale rejection.

**Safe diagnosis:**

1. Search the `radon-api` journal for `orders/place rejected by IB`. After a terminal failure, `POST /orders/place` logs the action, quantity, symbol, message, and `ib_error_code`, then returns HTTP 502 with that structured detail. Gateway logs stay encrypted (`.ibgzenc`) and are not the reason store.
2. The place script waits about 1.5 seconds (five polls of 0.3 seconds), then scans the trade log. When a reason arrives, the message names the IB error code and text, and the journal line carries `ib_error_code`. When that window misses it, the message is `Order {status} (no IB reason received)`.
3. Read borrow from authenticated `GET /api/short-availability/{ticker}` (it proxies to `GET /short-availability/{ticker}`). Use `difficulty` and `shortable_shares`. Bands are in section 1. `fee_rate` and `rebate_rate` are filled from a fresh UW row when that source has one.
4. `missing: true` means no source, a ticker shape the route refuses, or the web proxy failed the fetch. It is not a locate and not easy to borrow. The API and the proxy both return HTTP 200 for that payload.

**Stop conditions:** do not re-place. Do not treat a missing 201 as proof the order is working. Do not open a raw `reqMktData` socket. If place says the outcome is indeterminate (`ORDER_INDETERMINATE`, no permId), reconcile open orders before any new submission.

**Verification:** the journal line names the symbol and `ib_error_code`, or the message says no IB reason was received. The short-availability body has `difficulty` or `shortable_shares` when `source` is `ib`, or fee fields when `source` is `uw`.

**Rollback:** none. This diagnosis is read-only.

**Escalation:** if there is no rejection line and the order may still be working, reconcile open orders before any new submission.

**SPCX case (2026-06-12), historical:** SELL 1 @ 170.81 DAY, permId 52686244, final state `Cancelled`, zero filled. The probe then read tick 46 = 2.0 (locate required) and tick 89 never published. The UW mirror had only stale rows for the prior SPCX instrument. That place path checked the error buffer once and did not write the reason to the journal, so the literal 201 text was not on disk. The grace wait and the journal line above postdate that case.

## 5. Borrow-cost math (IB methodology)

- Collateral = prior settlement price × 1.02, **rounded UP to the whole dollar**, × shares.
- Daily fee = (Collateral × Fee Rate APR) / 360, accrued every calendar day. Short-proceeds rebate
  (often negative for HTB) is on top.

Example — 100 sh of a $170.29 HTB name at 100% APR, held 5 days:
- Mark: 170.29 × 1.02 = 173.70 → round up → $174 → collateral $17,400
- Daily: 17,400 × 1.00 / 360 = **$48.33/day** → 5 days ≈ **$242** = ~1.4% of the $17,029 position
  per week. A 100% APR borrow needs ~74% annualized price decline just to cover carry.
- The round-up rule penalizes low-priced HTB names proportionally more.

Pre-borrow program (Portfolio Margin only, TWS SLB page, orders 6:45–14:45 ET): locks the borrow
the day you submit instead of at settlement; you pay fees on pre-borrowed shares in excess of your
short. It cannot conjure supply — useless on IPO day.
