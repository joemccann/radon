"""Walk forward on point-in-time returns and optional observed liquidation flags."""

from __future__ import annotations

import argparse
import csv
import json
from datetime import date

import numpy as np
from latent_crowding import WINDOW, fit

HORIZON = 5
WARMUP = 52


def load_panel(stream):
    """Require a complete panel. No forward fills or retrospective weight inference."""
    reader = csv.reader(stream)
    header = next(reader, [])
    if len(set(header)) != len(header) or "date" not in header or "book" not in header:
        raise ValueError("expected unique columns including date and book")
    assets = sorted(k[6:] for k in header if k.startswith("asset:"))
    factors = sorted(k for k in header if k.startswith("factor:"))
    weights = sorted(k[7:] for k in header if k.startswith("weight:"))
    if len(assets) < 4 or not factors or (weights and weights != assets):
        raise ValueError("need four assets, factor returns and either all weights or none")
    if any(
        k not in {"date", "book", "liquidation"}
        and (not k.startswith(("asset:", "factor:", "weight:")) or not k.split(":", 1)[1].strip())
        for k in header
    ):
        raise ValueError("unknown or empty column name")
    columns = [k for k in header if k != "date"]
    dates, rows = [], []
    for row in reader:
        record = dict(zip(header, row, strict=True))
        day = date.fromisoformat(record["date"])
        if dates and day <= dates[-1]:
            raise ValueError("dates must increase strictly")
        dates.append(day)
        rows.append([float(record[k]) for k in columns])
    if len(rows) < WINDOW + HORIZON * (WARMUP + 1):
        raise ValueError("not enough history for walk-forward evaluation")
    values = np.array(rows)
    if not np.isfinite(values).all():
        raise ValueError("all observations must be finite")
    data = dict(zip(columns, values.T, strict=True))
    events = data.get("liquidation")
    if events is not None and not np.isin(events, [0, 1]).all():
        raise ValueError("liquidation must be observed 0 or 1")
    if (data["book"] < -1).any():
        raise ValueError("invalid book return")
    if any((data["weight:" + w] < 0).any() for w in weights):
        raise ValueError("gross weights must be nonnegative")
    return (
        dates,
        np.column_stack([data["asset:" + a] for a in assets]),
        np.column_stack([data[f] for f in factors]),
        data["book"],
        events,
        np.column_stack([data["weight:" + w] for w in weights]) if weights else None,
    )


def observations(dates, assets, factors, book, events, weights):
    """Each label spans t+1..t+5. Prior labels are fully observable at t."""
    for end in range(WINDOW, len(dates) - HORIZON + 1, HORIZON):
        past = slice(end - WINDOW, end)
        future = slice(end, end + HORIZON)
        gross = weights[end - 1] if weights is not None else np.ones(assets.shape[1])
        active = gross > 0
        model = fit(assets[past][:, active], gross[active])
        design = np.column_stack((np.ones(WINDOW), factors[past]))
        betas, _, rank, _ = np.linalg.lstsq(design, book[past], rcond=None)
        if rank < design.shape[1]:
            raise ValueError("factor window is rank deficient")
        wealth = np.cumprod(np.r_[1.0, 1.0 + book[future]])
        yield {
            "date": dates[end - 1].isoformat(),
            "baseline": [model["correlation"], float(book[past].std()), *betas[1:].tolist()],
            "overlap": model["overlap"],
            "drawdown": float(np.max(1 - wealth / np.maximum.accumulate(wealth))),
            "liquidation": int(events[future].max()) if events is not None else None,
        }


def _predict(x, y):
    """Expanding ridge with train-only scaling, unpenalized intercept and bounded output."""
    train = x[:-1]
    z = (x - train.mean(axis=0)) / np.maximum(train.std(axis=0), 1e-8)
    gram = z[:-1].T @ z[:-1]
    coef = np.linalg.solve(gram + np.eye(len(gram)), z[:-1].T @ (y - y.mean()))
    return float(np.clip(y.mean() + z[-1] @ coef, 0, 1))


def _compare(rows, target):
    """Negative paired loss difference favors including latent overlap."""
    if rows[0][target] is None:
        return {"status": "no_labels"}
    actual = np.array([r[target] for r in rows])
    binary = target == "liquidation"
    if binary and len(np.unique(actual[WARMUP:])) < 2:
        return {"status": "insufficient_event_variation", "events": int(actual[WARMUP:].sum())}
    x = np.array([r["baseline"] + [r["overlap"]] for r in rows])
    predictions = np.array(
        [[_predict(x[: i + 1, :stop], actual[:i]) for stop in (-1, None)] for i in range(WARMUP, len(rows))]
    )
    loss = np.abs(predictions - actual[WARMUP:, None])
    if binary:
        loss **= 2
    delta = loss[:, 1] - loss[:, 0]
    result = {
        "metric": "brier" if binary else "drawdown_mae",
        "baseline": float(loss[:, 0].mean()),
        "with_overlap": float(loss[:, 1].mean()),
        "delta": float(delta.mean()),
        "status": "short_sample",
    }
    if binary:
        result["events"] = int(actual[WARMUP:].sum())
    if len(delta) >= 30:
        # Resample paired losses in circular blocks of four forecast periods.
        rng = np.random.default_rng(73)
        starts = rng.integers(len(delta), size=(2000, (len(delta) + 3) // 4, 1))
        index = (starts + np.arange(4)).reshape(2000, -1)[:, : len(delta)] % len(delta)
        lo, hi = np.quantile(delta[index].mean(axis=1), [0.025, 0.975])
        result.update(delta_ci95=[float(lo), float(hi)], status="scored")
    return result


def replay(stream):
    panel = load_panel(stream)
    rows = list(observations(*panel))
    return {
        "window": WINDOW,
        "horizon": HORIZON,
        "weighting": "equal" if panel[-1] is None else "as_of_gross",
        "first_forecast": rows[WARMUP]["date"],
        "last_forecast": rows[-1]["date"],
        "forecasts": len(rows) - WARMUP,
        "drawdown": _compare(rows, "drawdown"),
        "liquidation": _compare(rows, "liquidation"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path")
    args = parser.parse_args()
    with open(args.csv_path, newline="", encoding="utf-8") as stream:
        print(json.dumps(replay(stream), indent=2, allow_nan=False))
