"""PERF-093: a closed dark-pool day must not persist unread print fields.

``docs/unusual_whales_api.md`` says liquid names routinely need multiple
pages. This harness is four pages (2,000 prints), the shape ``fetch_flow``
walks before the 40-page cap. ``set_cached_darkpool`` ``json.dump``s the
raw UW objects with default separators. Readers (``analyze_darkpool``,
``analyze_darkpool_day``, portfolio-report day totals, and the cache's own
Eastern day check) use price, size, premium, NBBO, canceled, and the
execution timestamps. Ticker, market center, volume, and tracking id are
not read back. The live tree is outside disk-cleanup, so each liquid day
stays for ``MAX_AGE_DAYS``.
"""
from __future__ import annotations

import json

import utils.darkpool_cache as dpc
from fetch_flow import analyze_darkpool

# Four pages. fetch_flow.DARKPOOL_PAGE_LIMIT is 500.
_PRINTS = 2_000
# Measured on the current writer: 486996 bytes. Compact projected prints
# are 292094. Strip-without-compact is 320106. The ceiling sits between
# those so neither partial change passes.
_BUDGET = 310_000
# Inside MAX_AGE_DAYS of the 2026-12-17 run, and a closed session so the
# writer does not no-op and the first-write prune does not unlink it.
_DATE = "2026-12-16"


def _uw_print(i: int) -> dict:
    """Documented ``/api/darkpool/{ticker}`` row plus the walk's tracking id."""
    return {
        "ticker": "QQQ",
        "executed_at": f"{_DATE}T{14 + (i % 6):02d}:{(i // 60) % 60:02d}:{i % 60:02d}Z",
        "price": "512.34",
        "size": 18600,
        "premium": "9531524",
        "nbbo_bid": "512.30",
        "nbbo_ask": "512.36",
        "market_center": "L",
        "volume": 9940419,
        "tracking_id": f"id-{i}",
        "canceled": i % 50 == 0,
    }


def test_qqq_cap_day_persists_reader_fields_only(tmp_path):
    trades = [_uw_print(i) for i in range(_PRINTS)]
    dpc.set_cached_darkpool("QQQ", _DATE, trades)

    path = dpc._path("QQQ", _DATE)
    raw = path.read_bytes()
    stored = json.loads(raw)
    assert stored["count"] == _PRINTS
    assert stored["schema"] == dpc.CACHE_SCHEMA
    assert stored["complete"] is True
    # Int comparison first. Pytest's assertion rewriter diffs `==` on the
    # whole file and never returns on a multi-hundred-kilobyte mismatch.
    assert len(raw) <= _BUDGET, f"cache bytes {len(raw)} budget {_BUDGET}"
    compact = json.dumps(stored, separators=(",", ":")).encode("utf-8")
    if raw != compact:
        raise AssertionError(f"cache is not compact JSON ({len(raw)} bytes)")
    for trade in stored["trades"]:
        assert set(trade) <= {
            "executed_at",
            "trf_executed_at",
            "price",
            "size",
            "premium",
            "nbbo_bid",
            "nbbo_ask",
            "canceled",
        }
        assert "ticker" not in trade
        assert "volume" not in trade
        assert "tracking_id" not in trade

    cached = dpc.get_cached_darkpool("QQQ", _DATE)
    assert analyze_darkpool(cached) == analyze_darkpool(trades)
