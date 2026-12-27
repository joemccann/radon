# Latent crowding diagnostic

Run from the repository root with Radon's Python 3.13 environment and configured database.

```sh
python3.13 scripts/latent_crowding.py
python3.13 scripts/crowding_replay.py /path/to/returns.csv
python3.13 -m pytest -q scripts/tests/test_latent_crowding.py scripts/tests/test_portfolio_risk.py
```

The first command reads the latest IB snapshot and existing Gate 3 close history. It disables network backfills, makes no portfolio changes, submits no orders and leaves the sync timer and risk gates untouched. Its JSON describes shared **gross underlying** exposure. A put and a stock on the same ticker count toward the same gross weight. Direction, Greeks, leverage, liquidity, holder identity and broker margin are outside the model.

## In the app

Each IB sync computes the same report from the closes Gate 3 already loaded and stores it as `latent_crowding` in the portfolio snapshot, beside `risk_budget` (`scripts/ib_sync.py:attach_correlation_risk_report`). A failed fit stores `null` and leaves the Gate 3 report intact. The order ticket's Correlation Risk Budget module prints one sentence from it (`web/lib/correlationRiskBanner.ts:latentCrowdingLine`). The sentence appears only inside a module that Gate 3 already shows. It never raises the module, changes its level or gates an order.

## Read the report

1. Check `status`, `last_sync`, `as_of`, `excluded` and `known_exposure_coverage` first. The snapshot must be timestamped, no older than the latest completed US trading date and no later than now. The history must include 64 consecutive completed session closes for each measured name. No interpolation. Price history follows Gate 3's split-adjusted close convention and legacy cache fallback. Calendar coverage matters.
2. `snapshot_unavailable` and `insufficient_data` suppress the score. At least four nonconstant names with positive exposures are required. A `partial` score relates to the included subset only. Unknown dollar weights cannot enter the coverage denominator.
3. Compare `overlap` with signed average `correlation`. Read `top_pairs` in descending weighted contribution order. A score of 0.6 means an average 60% shared profile mass across exposure-weighted distinct pairs. It is neither a 60% loss probability nor an estimate of common securities held.
4. Inspect `in_sample_r2` for weak fits. `memberships` splits each name across the three latent profiles. `profile_shares` aggregates those memberships by exposure. Profiles can reorder or rotate between dates. Never compare profile indexes across windows without realignment.

## Model

Inspired by [Lakhani and Lakhani, Similar Returns, Similar Holdings?](https://arxiv.org/abs/2612.41277). The study evaluated monthly mutual fund returns against subsequent holdings. Radon uses a deterministic regularized approximation on daily standardized returns and has no ownership labels or Bayesian posterior. The paper's accuracy does not transfer to this application.

For the last 63 returns, center and scale each series independently. Fit the matrix X of return paths with three signed profiles P and nonnegative memberships W whose rows sum to one. Minimize the squared reconstruction error plus the squared Frobenius norm of P. Alternate ridge profile updates with projected gradient steps on W for up to 100 sweeps. Stop early if the largest weight change is below 1e-6. The solution can depend on initialization. Even unrelated series can have positive overlap under compression.

Pair overlap is the sum of componentwise minima of the two membership vectors. Average over distinct pairs with weights proportional to the product of their gross Gate 3 dollar exposures. This excludes self-pairs. A single large position can still dominate a book with low overlap. Keep separate single-name and sector limits.

## Replay contract

Supply one row per trading session in increasing order, including at least 328 rows. Example header:

```csv
date,book,factor:SPY,factor:MTUM,asset:A,asset:B,asset:C,asset:D,weight:A,weight:B,weight:C,weight:D,liquidation
```

- Use ISO dates and finite decimal simple returns for the realized book, each factor and each stock or strategy. Use after-cost, cash-flow-adjusted book returns. Factor regressions include an intercept. Keep factors linearly independent.
- Provide all gross weights as known at the forecast close, or omit all for equal weights. A zero removes the name for that forecast. Keep complete trailing histories for the panel, including newly active names. Validate the upstream session calendar, corporate actions, data vintage and coverage. CSV parsing cannot detect an omitted trading day or a survivorship-biased universe.
- Supply `liquidation` only for verified daily forced-sale events (1) and verified non-events (0). Never substitute a loss threshold. Omission yields `no_labels`. A single class in the evaluation period yields `insufficient_event_variation`.

At close t the baseline uses the last 63 returns for gross-weighted pair correlation, realized book volatility and OLS book factor betas. The challenger adds only overlap. Both train on expanding samples with training-only standardization, ridge penalty 1, unpenalized intercept and predictions clipped to [0,1]. Use the first 52 complete five-session blocks as warm-up. Forecast non-overlapping t+1 through t+5 blocks. Drawdown starts from wealth at t and is scored by mean absolute error. Any observed liquidation in the block is scored by Brier loss.

Negative delta favors adding overlap. With at least 30 forecasts the report includes a descriptive 95% paired circular block-bootstrap interval (2,000 draws, four forecast blocks per resampling block). This conditions on the fitted forecasts. Rare events and regime changes can make intervals unreliable. No trade, sizing or loss-reduction benefit follows from a forecast improvement alone.

## Historical smoke test

Using [skfolio 1.18.4 bundled example data](https://skfolio.org/user_guide/datasets.html), intersect the dates of the 20-stock sample, five factor ETFs and S&P 500 index before taking daily percentage changes. Use daily equal-weight stock returns for the book and all six factor/index returns as controls. No costs. The fixed survivor panel is for testing only.

The 2014-01-02 through 2022-12-28 sample gave 388 forecasts. Five-session drawdown MAE was 112.62 bp for the baseline and 112.79 bp with overlap. The difference was +0.17 bp (95% interval -0.14 to +0.50 bp). No demonstrated improvement. No observed liquidation labels were available. Validate on point-in-time Radon books before considering policy changes.

To reproduce with the optional example package in a research environment:

```python
import pandas as pd
from skfolio.datasets import load_factors_dataset, load_sp500_dataset, load_sp500_index

stocks = load_sp500_dataset().add_prefix("asset:")
factors = load_factors_dataset().add_prefix("factor:")
index = load_sp500_index().squeeze().rename("factor:SP500")
prices = pd.concat([stocks, factors, index], axis=1, join="inner").sort_index()
panel = prices.pct_change(fill_method=None).iloc[1:].copy()
panel["book"] = panel[stocks.columns].mean(axis=1)
panel.to_csv("returns.csv", index_label="date", date_format="%Y-%m-%d")
```
