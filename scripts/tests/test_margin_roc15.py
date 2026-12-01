"""15-month margin-debt rate of change.

Hand series (integer balances, source finra unless noted):

    2020-01..2020-03 and 2020-05..2021-03 = 100
    2020-04 = 200
    2021-04 = 148  -> 48% exactly (2020-01)
    2021-05 = 148  -> 48% exactly
    2021-06 = 145  -> 45%
    2021-07 = 300  -> 50% (lookback 200)
    2021-08 = 140  -> 40%
    2021-09 = 79   -> -21% exactly
    2021-10 = 75   -> -25%
    2021-11 = 85   -> -15%
    2021-12 = 75   -> -25%
    2022-01 = 90   -> -10%

Sep 2026 levels are the FINRA workbook with Last-Modified Fri, 13 Nov 2026
20:59:22 GMT (debit balances, $ millions): 2026-09 = 1,480,054 and
2025-06 = 1,007,961.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from margin_roc15 import (
    build_payload,
    cmp_roc,
    compute_points,
    detect_crossings,
    expected_published_month,
    forward_returns,
    is_publication_stale,
    month_end,
    roc_pct,
    shift_month,
)

FINRA_2026_09 = 1_480_054.0
FINRA_2025_06 = 1_007_961.0


def _month(key: str, level: float, source: str = "finra", spx: float | None = None) -> dict:
    return {"date": key, "level": level, "source": source, "spx_close": spx}


def hand_rows() -> list[dict]:
    rows = []
    for month in range(1, 13):
        key = f"2020-{month:02d}"
        level = 200.0 if month == 4 else 100.0
        rows.append(_month(key, level))
    for month in range(1, 4):
        rows.append(_month(f"2021-{month:02d}", 100.0))
    specials = {
        "2021-04": 148.0,
        "2021-05": 148.0,
        "2021-06": 145.0,
        "2021-07": 300.0,
        "2021-08": 140.0,
        "2021-09": 79.0,
        "2021-10": 75.0,
        "2021-11": 85.0,
        "2021-12": 75.0,
        "2022-01": 90.0,
    }
    for key, level in specials.items():
        rows.append(_month(key, level))
    return rows


def _roc(points, key):
    return next(point["roc15_pct"] for point in points if point["date"] == key)


def test_calendar_lookback_not_row_count():
    assert shift_month("2026-09", -15) == "2025-06"
    assert shift_month("2020-02", -15) == "2018-11"
    assert month_end("2026-09") == "2026-09-30"
    assert month_end("2024-02") == "2024-02-29"


def test_hand_series_rates_and_exact_boundaries():
    points = compute_points(hand_rows())
    assert _roc(points, "2021-03") is None
    assert cmp_roc(148, 100, 48) == 0
    assert cmp_roc(79, 100, -21) == 0
    assert _roc(points, "2021-04") == pytest.approx(48.0)
    assert _roc(points, "2021-06") == pytest.approx(45.0)
    assert _roc(points, "2021-07") == pytest.approx(50.0)
    assert next(p for p in points if p["date"] == "2021-04")["zone"] == "excessive_speculation"
    assert next(p for p in points if p["date"] == "2021-05")["zone"] == "excessive_speculation"
    assert next(p for p in points if p["date"] == "2021-09")["zone"] == "oversold"
    assert next(p for p in points if p["date"] == "2021-06")["zone"] is None


def test_crossings_touch_repeat_and_ignore_the_other_direction():
    crossings = detect_crossings(compute_points(hand_rows()))
    assert [(c["date"], c["kind"]) for c in crossings] == [
        ("2021-06", "below_48"),
        ("2021-08", "below_48"),
        ("2021-11", "above_neg21"),
        ("2022-01", "above_neg21"),
    ]
    # Landing on 48 is not a fall through it. Landing on -21 is not a rise through it.
    assert "2021-05" not in {c["date"] for c in crossings}
    assert "2021-09" not in {c["date"] for c in crossings}


def test_exact_minus_21_then_above_is_a_crossing():
    rows = [
        _month("2019-01", 100),
        _month("2019-02", 100),
        _month("2020-04", 79),
        _month("2020-05", 85),
    ]
    crossings = detect_crossings(compute_points(rows))
    assert [(c["date"], c["kind"]) for c in crossings] == [("2020-05", "above_neg21")]


def test_missing_lookback_and_calendar_gap_do_not_invent_a_crossing():
    rows = [row for row in hand_rows() if row["date"] != "2020-06"]
    points = compute_points(rows)
    assert _roc(points, "2021-09") is None
    kinds = {(c["date"], c["kind"]) for c in detect_crossings(points)}
    assert ("2021-10", "above_neg21") not in kinds
    assert ("2021-11", "above_neg21") in kinds

    gapped = [row for row in hand_rows() if row["date"] != "2021-10"]
    # 2021-09 is exactly -21 and 2021-11 is -15. Adjacent, that would cross.
    # The missing month blocks it.
    gapped_dates = {(c["date"], c["kind"]) for c in detect_crossings(compute_points(gapped))}
    assert ("2021-11", "above_neg21") not in gapped_dates


def test_source_seam_is_blank_and_legacy_to_legacy_is_not():
    rows = [
        _month("1995-10", 100, source="nyse_legacy"),
        _month("1997-01", 148, source="finra"),
    ]
    assert _roc(compute_points(rows), "1997-01") is None
    legacy = [
        _month("1959-01", 100, source="nyse_legacy"),
        _month("1960-04", 80, source="nyse_legacy"),
    ]
    assert _roc(compute_points(legacy), "1960-04") == pytest.approx(-20.0)


def test_zero_or_missing_prior_is_blank():
    rows = [_month("2020-01", 0), _month("2021-04", 148)]
    assert _roc(compute_points(rows), "2021-04") is None
    rows[0]["level"] = None
    assert _roc(compute_points(rows), "2021-04") is None


def test_revision_of_the_current_month_removes_the_crossing():
    original = compute_points(hand_rows())
    assert any(c["date"] == "2021-06" and c["kind"] == "below_48" for c in detect_crossings(original))
    revised = []
    for row in hand_rows():
        if row["date"] == "2021-06":
            revised.append({**row, "level": 148.0})
        else:
            revised.append(row)
    points = compute_points(revised)
    assert cmp_roc(148, 100, 48) == 0
    assert _roc(points, "2021-06") == pytest.approx(48.0)
    assert not any(c["date"] == "2021-06" for c in detect_crossings(points))


def test_revision_of_the_lookback_month_moves_the_later_rate():
    revised = []
    for row in hand_rows():
        if row["date"] == "2020-03":
            revised.append({**row, "level": 200.0})
        else:
            revised.append(row)
    # 145 / 200 - 1 = -27.5. Still a fall from 48, and now also oversold.
    point = next(p for p in compute_points(revised) if p["date"] == "2021-06")
    assert point["roc15_pct"] == pytest.approx(-27.5)
    assert point["zone"] == "oversold"
    assert any(
        c["date"] == "2021-06" and c["kind"] == "below_48"
        for c in detect_crossings(compute_points(revised))
    )


def test_duplicate_date_keeps_the_later_row():
    rows = hand_rows() + [_month("2021-06", 160.0)]
    assert _roc(compute_points(rows), "2021-06") == pytest.approx(60.0)


def test_forward_returns_skip_missing_horizons_and_pre_1985_averages():
    rows = hand_rows()
    for row in rows:
        if row["date"] == "2021-06":
            row["spx_close"] = 100.0
        elif row["date"] == "2021-09":
            row["spx_close"] = 110.0
        elif row["date"] == "2021-08":
            row["spx_close"] = 200.0
        elif row["date"] == "2021-11":
            row["spx_close"] = 180.0
    points = compute_points(rows)
    crossings = detect_crossings(points)
    stats = forward_returns(points, crossings)
    assert stats is not None
    three = stats["below_48"]["horizons"]["3"]
    assert three["n"] == 2
    assert three["avg_pct"] == pytest.approx(0.0)
    assert stats["below_48"]["horizons"]["18"]["n"] == 0
    assert stats["below_48"]["horizons"]["18"]["avg_pct"] is None
    assert stats["above_neg21"]["horizons"]["3"]["n"] == 0

    early = []
    for month in range(1, 13):
        early.append(_month(f"1983-{month:02d}", 100, spx=100))
    early.append(_month("1984-12", 160, spx=100))
    early.append(_month("1985-01", 140, spx=110))
    early.append(_month("1985-04", 140, spx=150))
    points = compute_points(early)
    crossings = detect_crossings(points)
    # 1984-12 is 60% (excessive). 1985-01 is 40%, a fall below 48, but the
    # signal month is 1985-01 which is allowed. 1984-12 itself is not a
    # crossing (first point). Horizon +3 from 1985-01 is 1985-04.
    stats = forward_returns(points, crossings)
    assert stats["below_48"]["horizons"]["3"]["n"] == 1
    assert stats["below_48"]["horizons"]["3"]["avg_pct"] == pytest.approx((150 / 110 - 1) * 100)

    pre = [
        _month("1970-01", 100, spx=80),
        _month("1971-04", 160, spx=90),
        _month("1971-05", 120, spx=70),
        _month("1971-08", 120, spx=70),
    ]
    stats = forward_returns(compute_points(pre), detect_crossings(compute_points(pre)))
    assert stats is None


def test_publication_lag_uses_the_21st_in_eastern_time():
    assert expected_published_month(date(2026, 12, 1)) == "2026-10"
    assert expected_published_month(date(2026, 11, 21)) == "2026-10"
    assert expected_published_month(date(2026, 11, 20)) == "2026-09"
    assert is_publication_stale("2026-09", date(2026, 12, 1)) is True
    assert is_publication_stale("2026-10", date(2026, 12, 1)) is False
    # 2026-12-01 03:00 UTC is still 2026-11-30 in New York (day 30, due day passed).
    from margin_roc15 import et_date

    assert et_date(datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)) == date(2026, 11, 30)
    assert expected_published_month(date(2026, 11, 30)) == "2026-10"


def test_finra_tail_fixture_last_six_months():
    """Captured workbook tail. Last-Modified Fri, 13 Nov 2026 20:59:22 GMT."""
    import json
    from pathlib import Path

    blob = json.loads(
        (Path(__file__).parent / "fixtures" / "margin_roc15_finra_tail.json").read_text()
    )
    by_level = {row["date"]: row["level"] for row in blob["series"]}
    assert by_level["2026-09"] == 1_480_054
    assert by_level["2025-06"] == 1_007_961
    points = {p["date"]: p for p in compute_points(blob["series"])}

    def hand(month: str) -> float:
        year, mon = map(int, month.split("-"))
        index = year * 12 + (mon - 1) - 15
        prior = f"{index // 12:04d}-{(index % 12) + 1:02d}"
        return (by_level[month] / by_level[prior] - 1.0) * 100.0

    rounded = {
        "2026-05": 54.2,
        "2026-06": 70.6,
        "2026-07": 66.6,
        "2026-08": 57.9,
        "2026-09": 46.8,
        "2026-10": 41.6,
    }
    for key, shown in rounded.items():
        assert points[key]["roc15_pct"] == pytest.approx(hand(key))
        assert round(points[key]["roc15_pct"], 1) == shown
    # Oct 2025 through Oct 2026: one fall through 48, in September 2026.
    window = [p for p in compute_points(blob["series"]) if "2025-09" <= p["date"] <= "2026-10"]
    kinds = [(c["date"], c["kind"]) for c in detect_crossings(window)]
    assert ("2026-09", "below_48") in kinds


def test_sep_2026_matches_the_finra_workbook():
    rows = [
        _month("2025-06", FINRA_2025_06),
        _month("2026-09", FINRA_2026_09),
    ]
    point = next(p for p in compute_points(rows) if p["date"] == "2026-09")
    assert point["roc15_pct"] == pytest.approx(46.83643513985165)
    assert round(point["roc15_pct"], 1) == 46.8
    assert roc_pct(FINRA_2026_09, FINRA_2025_06) == pytest.approx(46.83643513985165)
    assert point["zone"] is None
    assert cmp_roc(FINRA_2026_09, FINRA_2025_06, 48) < 0


def test_payload_does_not_mutate_the_snapshot_and_reports_the_latest_month():
    snapshot = {
        "scan_time": "2026-11-13T20:59:22Z",
        "source_last_modified": "Fri, 13 Nov 2026 20:59:22 GMT",
        "series": hand_rows(),
    }
    payload = build_payload(snapshot, date(2022, 2, 1))
    assert "roc15_pct" not in snapshot["series"][-1]
    assert payload["current"]["date"] == "2022-01"
    assert payload["published_through"] == "2022-01"
    assert payload["as_of"] == "2022-01-31"
    # 1 Feb still allows December. By 21 Mar the file should already hold February.
    assert payload["stale"] is False
    assert build_payload(snapshot, date(2022, 3, 21))["stale"] is True
    assert len(payload["crossings"]) == 4
    assert payload["credit"] == {"source": "FINRA", "idea": "Finom Group"}


def test_empty_snapshot_is_the_missing_contract():
    payload = build_payload({"series": []}, date(2026, 12, 1))
    assert payload["missing"] is True
    assert payload["series"] == []
    assert payload["crossings"] == []
    assert payload["current"] is None
    assert payload["forward_returns"] is None
