"""Synthetic memberships, SQLite integration and chronological forecast checks."""

import io
import json
import runpy
import sqlite3
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import crowding_replay as replay
import latent_crowding as crowd
import numpy as np
import pytest

from utils.market_calendar import get_last_n_trading_days


def series():
    a, b, c = np.random.default_rng(21).normal(0, 0.01, (3, 63))
    return np.column_stack((a, a, b, b, c, c))


def test_recovers_shared_exposures_without_double_counting():
    x = series()
    w = np.array([5, 5, 1, 1, 1, 1])
    result = crowd.fit(x, w)
    assert result["pair_overlap"][0, 1] == pytest.approx(1)
    assert result["pair_overlap"][0, 2] == pytest.approx(0)
    assert result["overlap"] == pytest.approx((25 + 1 + 1) / (25 + 40 + 6))
    np.testing.assert_allclose(result["memberships"].sum(axis=1), 1)
    assert result["memberships"].min() >= 0
    assert sum(result["profile_shares"]) == pytest.approx(1)
    assert result["overlap"] == pytest.approx(crowd.fit(100 * x, w / 100)["overlap"])
    assert crowd.fit(x, np.ones(6))["overlap"] < result["overlap"]
    np.testing.assert_allclose(result["pair_correlation"], np.corrcoef(x.T))


def test_mixed_name_has_partial_membership():
    x = series()
    mix = (x[:, 0] + x[:, 2]) / 2
    model = crowd.fit(np.column_stack((x, mix)), np.ones(7))
    assert 0.2 < model["pair_overlap"][0, -1] < 0.8
    assert 0.2 < model["pair_overlap"][2, -1] < 0.8


@pytest.mark.parametrize(
    "x,w",
    [
        (series()[:-1], np.ones(6)),
        (series()[:, :3], np.ones(3)),
        (series(), [-1] * 6),
        (series(), np.ones(5)),
        (series() * np.nan, np.ones(6)),
        (series() * 0, np.ones(6)),
    ],
)
def test_bad_fit(x, w):
    with pytest.raises(ValueError):
        crowd.fit(x, w)


def test_missing_bars_never_bridge_and_unmeasured_never_means_safe():
    dates = list(range(64))
    prices = 100 * np.cumprod(np.vstack([np.ones(6), 1 + series()]), axis=0)
    names = "ABCDEF"
    closes = {k: dict(zip(dates, p, strict=True)) for k, p in zip(names, prices.T, strict=True)}
    del closes["A"][5]
    closes["B"] = dict.fromkeys(dates, 10)
    result = crowd.report(dict.fromkeys(names, 1) | {"G": 0}, closes, dates)
    assert result["status"] == "partial"
    assert result["known_exposure_coverage"] == pytest.approx(4 / 6)
    assert set(result["excluded"]) == set("ABG")
    assert sum(p["contribution"] for p in result["top_pairs"]) == pytest.approx(result["overlap"])
    assert json.dumps(result, allow_nan=False)
    closes["C"][63] = -1
    unavailable = crowd.report(dict.fromkeys(names, 1), closes, dates)
    assert unavailable["status"] == "insufficient_data"
    assert "overlap" not in unavailable
    assert crowd.report({}, {}, dates)["known_exposure_coverage"] is None


def test_snapshot_and_price_reader_end_to_end(monkeypatch):
    import portfolio_risk

    # Use a fixed clock for both the existing history loader and the session cut.
    now = datetime(2026, 12, 22, 12, tzinfo=ZoneInfo("America/New_York"))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(portfolio_risk, "datetime", Clock)
    monkeypatch.setattr(portfolio_risk, "backfill_price_history", lambda *_: pytest.fail("unexpected write"))
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE portfolio_snapshots (taken_at int, payload text)")
    db.execute("CREATE TABLE price_history_daily (symbol text, date text, close real)")
    assert crowd.run(now, db)["status"] == "snapshot_unavailable"
    for i, stamp in enumerate(["bad", "2026-12-18T11:00:00-05:00", "2026-12-23T10:00:00Z"]):
        db.execute("INSERT INTO portfolio_snapshots VALUES (?,?)", (i, json.dumps({"last_sync": stamp})))
        assert crowd.run(now, db)["status"] == "snapshot_unavailable"
    book = {
        "last_sync": now.isoformat(),
        "positions": [{"ticker": k, "market_value": 1} for k in "ABCDEF"]
        + [{"symbol": "A", "risk_profile": "defined", "max_risk": 4, "market_value": 500}],
    }
    db.execute("INSERT INTO portfolio_snapshots VALUES (4,?)", (json.dumps(book),))
    days = get_last_n_trading_days(64, from_date=now)[::-1]
    for k, r in zip("ABCDEF", series().T, strict=True):
        prices = np.cumprod(np.r_[1, 1 + r])
        db.executemany(
            "INSERT INTO price_history_daily VALUES (?,?,?)",
            [(k, d, float(p)) for d, p in zip(days, prices, strict=True)],
        )
    db.execute("INSERT INTO price_history_daily VALUES ('A','2026-12-22',123)")
    db.execute("PRAGMA query_only=ON")
    result = crowd.run(now, db)
    db.close()
    assert result["status"] == "ok"
    assert result["as_of"] == "2026-12-21"
    assert result["overlap"] == pytest.approx(crowd.fit(series(), [5, 1, 1, 1, 1, 1])["overlap"])


def fixture(n=480, labels=True, weights=False, first_return=None):
    rng = np.random.default_rng(3)
    values = rng.normal(0, 0.01, (n, 6))
    if first_return is not None:
        values[0, 0] = first_return
    header = "date,book,factor:M,asset:A,asset:B,asset:C,asset:D"
    if labels:
        header += ",liquidation"
        values = np.column_stack((values, np.arange(n) % 19 == 0))
    if weights:
        header += ",weight:A,weight:B,weight:C,weight:D"
        values = np.column_stack((values, np.ones((n, 4))))
    lines = [header]
    for i, row in enumerate(values):
        day = date(2019, 1, 1) + timedelta(days=i)
        lines.append(f"{day}," + ",".join(map(str, row)))
    return "\n".join(lines)


def test_no_lookahead_and_first_day_loss():
    panel = replay.load_panel(io.StringIO(fixture()))
    before = next(replay.observations(*panel))
    for matrix in panel[1:3]:
        matrix[63:] *= -100
    panel[3][63:68] = [-0.1, 0.2, 0, 0, 0]
    panel[4][63] = 1
    after = next(replay.observations(*panel))
    assert after["baseline"] == before["baseline"]
    assert after["overlap"] == before["overlap"]
    assert after["drawdown"] == pytest.approx(0.1)
    assert after["liquidation"] == 1
    panel[2][:] = 0
    with pytest.raises(ValueError, match="rank deficient"):
        next(replay.observations(*panel))


def test_paired_walk_forward_and_labels():
    r = replay.replay(io.StringIO(fixture(weights=True)))
    assert r["weighting"] == "as_of_gross"
    assert r["forecasts"] == 31
    for key in ("drawdown", "liquidation"):
        metric = r[key]
        assert metric["status"] == "scored"
        assert metric["delta"] == pytest.approx(metric["with_overlap"] - metric["baseline"])
        assert len(metric["delta_ci95"]) == 2
    short = replay.replay(io.StringIO(fixture(330, labels=False)))
    assert short["liquidation"]["status"] == "no_labels"
    assert short["drawdown"]["status"] == "short_sample"
    assert replay._compare([{"liquidation": 0}] * 60, "liquidation")["status"] == "insufficient_event_variation"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "date,book,asset:A",
        fixture(20),
        fixture().replace("2019-01-02", "2019-01-01"),
        fixture().replace(",1.0\n", ",nan\n", 1),
        fixture().replace(",1.0\n", ",2.0\n", 1),
        fixture().replace("liquidation", "flag"),
        fixture(first_return=-2),
        fixture(weights=True).replace(",1.0\n", ",-1.0\n", 1),
    ],
    ids=["empty", "columns", "short", "duplicate", "nan", "event", "unknown", "loss", "negative_weight"],
)
def test_invalid_panel(bad):
    with pytest.raises(ValueError):
        replay.load_panel(io.StringIO(bad))


def test_report_cli_missing_snapshot(monkeypatch, capsys):
    from db import readers

    monkeypatch.setattr(readers, "read_latest_portfolio_snapshot", lambda db: None)
    runpy.run_path(crowd.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out)["status"] == "snapshot_unavailable"


def test_replay_cli(tmp_path, monkeypatch, capsys):
    path = tmp_path / "observations.csv"
    path.write_text(fixture(340), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["crowding_replay.py", str(path)])
    runpy.run_path(replay.__file__, run_name="__main__")
    assert json.loads(capsys.readouterr().out)["forecasts"] == 3


def test_replay_uses_only_current_weights():
    panel = replay.load_panel(io.StringIO(fixture(weights=True)))
    expected = next(replay.observations(*panel))
    panel[-1][63:, 0] = 1000
    assert next(replay.observations(*panel)) == expected
    panel[-1][62, 0] = 0
    with pytest.raises(ValueError, match="four complete"):
        next(replay.observations(*panel))


def test_paired_losses_detect_incremental_signal_in_synthetic_control():
    rows = [{"overlap": i % 2, "baseline": [1.0], "liquidation": i % 2} for i in range(100)]
    result = replay._compare(rows, "liquidation")
    assert result["events"] == 24
    assert result["baseline"] >= 0.25
    assert result["with_overlap"] < 0.001
    assert result["delta_ci95"][1] < 0


def test_full_iteration_budget_has_valid_simplex():
    panel = np.random.default_rng(5).normal(size=(63, 28))
    result = crowd.fit(panel, np.ones(28))
    np.testing.assert_allclose(result["memberships"].sum(axis=1), 1)
    assert 0 <= result["overlap"] <= 1


def test_snapshot_report_measures_a_live_book_without_reading_the_database():
    now = datetime(2026, 12, 22, 12, tzinfo=ZoneInfo("America/New_York"))
    days = get_last_n_trading_days(64, from_date=now)[::-1]
    closes = {
        k: dict(zip(days, np.cumprod(np.r_[1, 1 + r]).tolist(), strict=True))
        for k, r in zip("ABCDEF", series().T, strict=True)
    }
    book = {"positions": [{"ticker": k, "market_value": 1} for k in "ABCDEF"]}
    result = crowd.snapshot_report(book, closes, now)
    assert result["status"] == "ok"
    assert result["as_of"] == "2026-12-21"
    assert 0 <= result["overlap"] <= 1
    thin = crowd.snapshot_report({"positions": book["positions"][:3]}, closes, now)
    assert thin["status"] == "insufficient_data"
    assert "overlap" not in thin
