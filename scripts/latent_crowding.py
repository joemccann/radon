"""Read-only latent exposure diagnostic for Radon's most recent IB snapshot.

This is an underlying co-movement proxy, not evidence of common ownership,
directional portfolio P&L, liquidity or forced selling. See docs/latent-crowding.md.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from itertools import combinations
from zoneinfo import ZoneInfo

import numpy as np

WINDOW = 63
PROFILES = 3


def _simplex(rows):
    """Euclidean projection of each row onto nonnegative weights summing to one."""
    ordered = np.sort(rows, axis=1)[:, ::-1]
    thresholds = (ordered.cumsum(axis=1) - 1) / np.arange(1, rows.shape[1] + 1)
    return np.maximum(rows - thresholds.max(axis=1, keepdims=True), 0)


def fit(returns, exposure):
    """Fit regularized partial memberships on a sessions x names matrix.

    Minimize ||X - W P||² + ||P||² over simplex W and signed profiles P.
    X contains demeaned, unit-variance return paths (names x sessions).
    Each sweep solves P exactly, then takes a projected gradient step in W.
    """
    x = np.asarray(returns, dtype=float).T
    w = np.asarray(exposure, dtype=float)
    if x.ndim != 2 or len(x) <= PROFILES or x.shape[1] < WINDOW or not np.isfinite(x).all():
        raise ValueError("need at least four complete series and 63 returns")
    if w.shape != (len(x),) or not np.isfinite(w).all() or (w <= 0).any():
        raise ValueError("one positive gross exposure per series required")
    if np.any(x.std(axis=1) < 1e-10):
        raise ValueError("constant return series")
    w = w / w.sum()
    x = (x - x.mean(axis=1, keepdims=True)) / x.std(axis=1, keepdims=True)
    corr = np.clip(x @ x.T / x.shape[1], -1, 1)
    # Farthest pair, then the name least correlated with its closest seed.
    seeds = list(np.unravel_index(corr.argmin(), corr.shape))
    seeds.append(corr[:, seeds].max(axis=1).argmin())
    members = np.eye(PROFILES)[corr[:, seeds].argmax(axis=1)]
    for _ in range(100):
        profiles = np.linalg.solve(members.T @ members + np.eye(PROFILES), members.T @ x)
        gram = profiles @ profiles.T
        gradient = members @ gram - x @ profiles.T
        updated = _simplex(members - gradient / max(np.linalg.eigvalsh(gram)[-1], 1e-12))
        delta = np.max(np.abs(updated - members))
        members = updated
        if delta < 1e-6:
            break

    profiles = np.linalg.solve(members.T @ members + np.eye(PROFILES), members.T @ x)
    error = np.mean((x - members @ profiles) ** 2, axis=1)
    overlap = np.minimum(members[:, None, :], members[None, :, :]).sum(axis=2)
    pair_weight = np.outer(w, w)
    np.fill_diagonal(pair_weight, 0)
    pair_weight /= pair_weight.sum()
    return {
        "overlap": float((overlap * pair_weight).sum()),
        "correlation": float((corr * pair_weight).sum()),
        "in_sample_r2": float(1 - w @ error),
        "profile_shares": (w @ members).tolist(),
        "memberships": members,
        "pair_overlap": overlap,
        "pair_correlation": corr,
        "pair_weight": pair_weight,
    }


def report(weights, closes, sessions):
    """Use the same completed sessions for every name. Never bridge missing bars."""
    included, excluded, panel = {}, {}, []
    for name, weight in sorted(weights.items()):
        prices = np.array([closes.get(name, {}).get(day, np.nan) for day in sessions], dtype=float)
        if not np.isfinite(weight) or weight <= 0:
            excluded[name] = "unmeasured_exposure"
        elif not np.isfinite(prices).all() or (prices <= 0).any():
            excluded[name] = "missing_or_invalid_close"
        else:
            returns = np.diff(prices) / prices[:-1]
            if returns.std() < 1e-10:
                excluded[name] = "constant_returns"
            else:
                included[name] = weight
                panel.append(returns)
    total = sum(v for v in weights.values() if np.isfinite(v) and v > 0)
    result = {
        "status": "insufficient_data",
        "scope": "gross_underlying_proxy",
        "as_of": sessions[-1],
        "returns": len(sessions) - 1,
        "min_names": PROFILES + 1,
        "included": list(included),
        "excluded": excluded,
        "known_exposure_coverage": sum(included.values()) / total if total else None,
    }
    if len(included) <= PROFILES or len(sessions) <= WINDOW:
        return result

    model = fit(np.array(panel).T, list(included.values()))
    names = list(included)
    pairs = []
    for i, j in combinations(range(len(names)), 2):
        score = float(model["pair_overlap"][i, j])
        pairs.append(
            {
                "names": [names[i], names[j]],
                "overlap": score,
                "correlation": float(model["pair_correlation"][i, j]),
                "contribution": float(2 * model["pair_weight"][i, j] * score),
            }
        )
    result.update(
        status="partial" if excluded else "ok",
        overlap=model["overlap"],
        correlation=model["correlation"],
        in_sample_r2=model["in_sample_r2"],
        profile_shares=model["profile_shares"],
        memberships=dict(zip(names, model["memberships"].tolist(), strict=True)),
        top_pairs=sorted(pairs, key=lambda p: -p["contribution"])[:10],
    )
    return result


def _sessions(now=None):
    from utils.market_calendar import get_last_n_trading_days

    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    return now, get_last_n_trading_days(WINDOW + 1, from_date=now)[::-1]


def snapshot_report(portfolio, closes, now=None):
    """Report for a snapshot being built now, from closes the caller already loaded."""
    from portfolio_risk import _weights_by_underlying

    return report(_weights_by_underlying(portfolio), closes, _sessions(now)[1])


def run(now=None, db=None):
    from db.readers import read_latest_portfolio_snapshot
    from portfolio_risk import _weights_by_underlying, load_price_series_for_portfolio

    et = ZoneInfo("America/New_York")
    now, sessions = _sessions(now)
    portfolio = read_latest_portfolio_snapshot(db=db) or {}
    stamp = portfolio.get("last_sync")
    try:
        synced = datetime.fromisoformat(str(stamp))
    except ValueError:
        synced = None
    if not synced or not synced.tzinfo or synced > now or synced.astimezone(et).date().isoformat() < sessions[-1]:
        return {"status": "snapshot_unavailable", "last_sync": stamp, "as_of": sessions[-1]}
    closes = load_price_series_for_portfolio(portfolio, db=db, allow_backfill=False)
    return {"last_sync": stamp, **report(_weights_by_underlying(portfolio), closes, sessions)}


if __name__ == "__main__":
    print(json.dumps(run(), allow_nan=False, indent=2))
