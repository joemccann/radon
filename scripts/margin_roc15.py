"""15-month rate of change of FINRA (and NYSE legacy) margin debit balances.

The balances already live on the margin-debt snapshot. This module only
transforms them. Calendar lookback, exact threshold comparisons, crossings,
publication lag, and optional S&P horizon averages.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

UPPER_PCT = 48.0
LOWER_PCT = -21.0
LOOKBACK_MONTHS = 15
HORIZONS = (3, 6, 9, 12, 18)
# Yahoo month-end bars begin here. Earlier spx_close values on the margin
# snapshot are Shiller monthly averages and stay out of the horizon averages.
SPX_CLOSE_FROM = "1985-01"
PUBLICATION_DUE_DAY = 21
ET = ZoneInfo("America/New_York")

CROSSING_LABEL = {
    "below_48": "Crossed below 48%",
    "above_neg21": "Crossed above -21%",
}
ZONE_LABEL = {
    "excessive_speculation": "Excessive speculation",
    "oversold": "Oversold",
}


def shift_month(month_key: str, delta: int) -> Optional[str]:
    """Move a YYYY-MM key by `delta` calendar months. None if the key is bad."""
    if not isinstance(month_key, str) or len(month_key) != 7 or month_key[4] != "-":
        return None
    try:
        year = int(month_key[:4])
        month = int(month_key[5:7])
    except ValueError:
        return None
    if month < 1 or month > 12:
        return None
    index = year * 12 + (month - 1) + delta
    if index < 0:
        return None
    return f"{index // 12:04d}-{(index % 12) + 1:02d}"


def month_end(month_key: str) -> Optional[str]:
    nxt = shift_month(month_key, 1)
    if nxt is None:
        return None
    year, month = int(nxt[:4]), int(nxt[5:7])
    last = date(year, month, 1).toordinal() - 1
    end = date.fromordinal(last)
    return end.isoformat()


def _positive_level(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _same_source(left: dict[str, Any], right: dict[str, Any]) -> bool:
    a = left.get("source")
    b = right.get("source")
    if a is None and b is None:
        return True
    return a is not None and a == b


def cmp_roc(level: float, prior: float, threshold: float) -> int:
    """Sign of roc - threshold without dividing.

    Integer balances that land on 48 or -21 compare equal. The equivalent
    division `(level / prior - 1) * 100` is not exact at -21 for 79/100.
    """
    num = (level - prior) * 100.0 - threshold * prior
    if num < 0:
        return -1
    if num > 0:
        return 1
    return 0


def roc_pct(level: float, prior: float) -> float:
    return (level / prior - 1.0) * 100.0


def zone_for(level: float, prior: float) -> Optional[str]:
    if cmp_roc(level, prior, UPPER_PCT) >= 0:
        return "excessive_speculation"
    if cmp_roc(level, prior, LOWER_PCT) <= 0:
        return "oversold"
    return None


def compute_points(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One point per month. Later duplicate dates replace earlier ones."""
    by_date: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row.get("date")
        if shift_month(key, 0) is None:
            continue
        by_date[key] = row
    points: list[dict[str, Any]] = []
    for key in sorted(by_date):
        row = by_date[key]
        level = _positive_level(row.get("level"))
        prior_key = shift_month(key, -LOOKBACK_MONTHS)
        prior_row = by_date.get(prior_key) if prior_key else None
        prior_level = _positive_level(prior_row.get("level")) if prior_row else None
        roc = None
        zone = None
        if (
            level is not None
            and prior_level is not None
            and prior_row is not None
            and _same_source(row, prior_row)
        ):
            roc = roc_pct(level, prior_level)
            zone = zone_for(level, prior_level)
        spx = row.get("spx_close")
        try:
            spx_num = float(spx) if spx is not None else None
        except (TypeError, ValueError):
            spx_num = None
        if spx_num is not None and not math.isfinite(spx_num):
            spx_num = None
        points.append(
            {
                "date": key,
                "level": level if level is not None else row.get("level"),
                "source": row.get("source"),
                "spx_close": spx_num,
                "roc15_pct": roc,
                "zone": zone,
                "prior_level": prior_level if roc is not None else None,
            }
        )
    return points


def _comparable(point: dict[str, Any]) -> bool:
    return (
        point.get("roc15_pct") is not None
        and point.get("prior_level") is not None
        and _positive_level(point.get("level")) is not None
    )


def detect_crossings(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    crossings: list[dict[str, Any]] = []
    for prev, cur in zip(points, points[1:]):
        if shift_month(prev["date"], 1) != cur["date"]:
            continue
        if not _comparable(prev) or not _comparable(cur):
            continue
        prev_level = float(prev["level"])
        prev_prior = float(prev["prior_level"])
        cur_level = float(cur["level"])
        cur_prior = float(cur["prior_level"])
        if cmp_roc(prev_level, prev_prior, UPPER_PCT) >= 0 and cmp_roc(cur_level, cur_prior, UPPER_PCT) < 0:
            crossings.append(_crossing(cur, prev, "below_48"))
        if cmp_roc(prev_level, prev_prior, LOWER_PCT) <= 0 and cmp_roc(cur_level, cur_prior, LOWER_PCT) > 0:
            crossings.append(_crossing(cur, prev, "above_neg21"))
    return crossings


def _crossing(cur: dict[str, Any], prev: dict[str, Any], kind: str) -> dict[str, Any]:
    return {
        "date": cur["date"],
        "kind": kind,
        "label": CROSSING_LABEL[kind],
        "roc15_pct": cur["roc15_pct"],
        "from_roc15_pct": prev["roc15_pct"],
    }


def _usable_spx(point: dict[str, Any]) -> Optional[float]:
    value = point.get("spx_close")
    if value is None or point["date"] < SPX_CLOSE_FROM:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def forward_returns(
    points: list[dict[str, Any]], crossings: list[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    by_date = {point["date"]: point for point in points}
    if not any(_usable_spx(point) is not None for point in points):
        return None

    def horizon_stats(kind: str) -> dict[str, Any]:
        horizons: dict[str, Any] = {}
        for months in HORIZONS:
            rets: list[float] = []
            for crossing in crossings:
                if crossing["kind"] != kind:
                    continue
                end_key = shift_month(crossing["date"], months)
                start = by_date.get(crossing["date"])
                end = by_date.get(end_key) if end_key else None
                if start is None or end is None:
                    continue
                if start["date"] < SPX_CLOSE_FROM or end["date"] < SPX_CLOSE_FROM:
                    continue
                a = _usable_spx(start)
                b = _usable_spx(end)
                if a is None or b is None:
                    continue
                rets.append((b / a - 1.0) * 100.0)
            horizons[str(months)] = {
                "avg_pct": (sum(rets) / len(rets)) if rets else None,
                "n": len(rets),
            }
        return {"label": CROSSING_LABEL[kind], "horizons": horizons}

    return {
        "spx_close_from": SPX_CLOSE_FROM,
        "below_48": horizon_stats("below_48"),
        "above_neg21": horizon_stats("above_neg21"),
    }


def expected_published_month(today: date) -> str:
    """Month that should already be in the file on `today` (an ET calendar day)."""
    shift = 1 if today.day >= PUBLICATION_DUE_DAY else 2
    key = shift_month(f"{today.year:04d}-{today.month:02d}", -shift)
    if key is None:
        raise ValueError(f"cannot resolve publication month for {today.isoformat()}")
    return key


def et_date(now: datetime) -> date:
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    return now.astimezone(ET).date()


def is_publication_stale(latest_month: str, today: date) -> bool:
    return latest_month < expected_published_month(today)


def _public_point(point: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": point["date"],
        "level": point["level"],
        "source": point.get("source"),
        "spx_close": point.get("spx_close"),
        "roc15_pct": point["roc15_pct"],
        "zone": point["zone"],
        "zone_label": ZONE_LABEL.get(point["zone"]) if point.get("zone") else None,
    }


def build_payload(snapshot: dict[str, Any], today: date) -> dict[str, Any]:
    """Reshape a margin-debt snapshot. Does not mutate `snapshot`."""
    raw = snapshot.get("series") or []
    points = compute_points(list(raw))
    if not points:
        return missing_payload()
    crossings = detect_crossings(points)
    latest = points[-1]
    published = latest["date"]
    stale = is_publication_stale(published, today)
    return {
        "scan_time": snapshot.get("scan_time"),
        "source_last_modified": snapshot.get("source_last_modified"),
        "published_through": published,
        "as_of": month_end(published),
        "stale": stale,
        "count": len(points),
        "thresholds": {"upper": UPPER_PCT, "lower": LOWER_PCT},
        "current": {
            "date": published,
            "roc15_pct": latest["roc15_pct"],
            "zone": latest["zone"],
            "zone_label": ZONE_LABEL.get(latest["zone"]) if latest.get("zone") else None,
            "level": latest["level"],
        },
        "series": [_public_point(point) for point in points],
        "crossings": crossings,
        "forward_returns": forward_returns(points, crossings),
        "credit": {"source": "FINRA", "idea": "Finom Group"},
    }


def missing_payload() -> dict[str, Any]:
    return {
        "missing": True,
        "scan_time": None,
        "source_last_modified": None,
        "published_through": None,
        "as_of": None,
        "stale": False,
        "count": 0,
        "thresholds": {"upper": UPPER_PCT, "lower": LOWER_PCT},
        "current": None,
        "series": [],
        "crossings": [],
        "forward_returns": None,
        "credit": {"source": "FINRA", "idea": "Finom Group"},
    }


def _load_rows_from_files(xlsx_path: str, legacy_path: Optional[str]) -> list[dict[str, Any]]:
    from pathlib import Path

    from fetch_margin_debt import SOURCE_FINRA, SOURCE_NYSE_LEGACY, merge_series, parse_margin_xlsx

    finra = parse_margin_xlsx(Path(xlsx_path).read_bytes())
    for row in finra:
        row["source"] = SOURCE_FINRA
    legacy: list[dict[str, Any]] = []
    if legacy_path:
        import csv

        with Path(legacy_path).open() as handle:
            for raw in csv.DictReader(handle):
                legacy.append(
                    {
                        "date": raw["date"],
                        "level": float(raw["level"]),
                        "free_credit_cash": float(raw["free_credit_cash"]) if raw.get("free_credit_cash") else None,
                        "free_credit_margin": float(raw["free_credit_margin"]) if raw.get("free_credit_margin") else None,
                        "source": SOURCE_NYSE_LEGACY,
                    }
                )
    return merge_series(legacy, finra)


def main() -> None:
    parser = argparse.ArgumentParser(description="Margin debt 15-month rate of change")
    parser.add_argument("--xlsx", required=True)
    parser.add_argument("--legacy", default="")
    parser.add_argument("--as-of", default="", help="ET calendar day YYYY-MM-DD")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    rows = _load_rows_from_files(args.xlsx, args.legacy or None)
    today = date.fromisoformat(args.as_of) if args.as_of else et_date(datetime.now(ET))
    payload = build_payload({"series": rows, "scan_time": None, "source_last_modified": None}, today)
    if args.json:
        json.dump(payload, sys.stdout)
        sys.stdout.write("\n")
        return
    current = payload["current"]
    roc = current["roc15_pct"]
    print(
        f"MARGIN ROC — {payload['count']} months through {current['date']}",
        file=sys.stderr,
    )
    print(
        f"  15m  {roc:.4f}%" if roc is not None else "  15m  n/a",
        file=sys.stderr,
    )
    print(f"  crossings {len(payload['crossings'])}", file=sys.stderr)


if __name__ == "__main__":
    main()
