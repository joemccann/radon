# MARGIN ROC — debit-balance 15-month rate of change

Route `/regime/margin-roc` · component `MarginRocPanel` · tab label `MARGIN ROC`

Derived from the existing `margin-debt` snapshot. No second FINRA fetch, no new
table, no new timer. `radon-margin-debt.timer` (`*-*-* 13:10:00 UTC`) remains
the sampler. The freshness rail uses `MARGIN_DEBT_REFRESH`.

## Signal

FINRA debit balances in customers' securities margin accounts, month-end,
$ millions. Same series the margin tab already stores (`level` on each
`margin_debt_history` / snapshot row).

```
roc15_pct = (level_t / level_{t-15 calendar months} - 1) * 100
```

`t-15` is a calendar key (`2026-09` looks at `2025-06`), not "15 rows back".
The value is null when that month is absent, the prior balance is not a
positive finite number, or the two months do not share a `source`. The
January 1997 NYSE-to-FINRA splice is the only source change. Windows that
stay inside `nyse_legacy` (1959-01 onward in `data/margin_debt_legacy.csv`)
are computed. Windows that stay inside `finra` (1997-01 onward) are computed.
Nothing before 1959 is invented. FINRA does not publish a pre-1997 workbook;
the NYSE member-firm pages are the linked history, already spliced by
`fetch_margin_debt.py`.

Thresholds, compared without dividing so an integer balance that is exactly
48% or -21% stays on the boundary (`(level - prior) * 100` against
`threshold * prior`):

| Condition | Zone | Crossing |
|---|---|---|
| roc >= 48 | Excessive speculation | |
| roc <= -21 | Oversold | |
| month falls below 48 from a prior month at or above 48 | | Crossed below 48% |
| month rises above -21 from a prior month at or below -21 | | Crossed above -21% |

A reading that lands on 48 has not crossed below it. A reading that lands on
-21 has not crossed above it. The prior month must be the previous calendar
month and both months must have a value. A gap does not borrow the month
before the gap. A second dip counts only after the series has been back on
the other side. FINRA revises the workbook in place. This route recomputes
from the levels in the latest `margin-debt` snapshot, so a revision moves
the rate and can add or remove a crossing. Crossings are not a stored ledger.

Publication lag is about three weeks. A month is treated as late when it is
still missing on the 21st of the following month, America/New_York. That is
a file-contents check. Writer health stays on the margin-debt timer.

## S&P 500 horizons

When the snapshot rows carry `spx_close`, the payload reports the average
percent change in that close 3, 6, 9, 12 and 18 calendar months after each
crossing type. A horizon with no close is left out of that average. Closes
before 1985-01 are the Shiller monthly average already documented on the
margin job, not a month-end close, and are left out. The margin job is the
only SPX fetch (Yahoo, because IB and Unusual Whales do not serve this
monthly history). This indicator does not call Yahoo itself.

## API

`GET /api/margin-roc` reads `scan_snapshots` service `margin-debt` through
`dbFirstRead` (48h, same writer budget as `/api/margin-debt`) and returns
200 with `missing: true` when that snapshot is absent. It does not write.

## Copy

Visible text names the crossings "Crossed below 48%" and "Crossed above -21%"
and the zones "Excessive speculation" and "Oversold". It does not say buy or
sell. Source line credits FINRA and the threshold reading to Finom Group.
