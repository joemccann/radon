"""Holiday-aware market-open checks (the SoT the FastAPI loop + scans consult).

scripts/api/server.py:_is_market_open_now_et delegates to is_market_open_et
(portfolio-sync / RTH writers). orders-sync uses is_equity_ext_session_et.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from utils import market_calendar
from utils.market_calendar import (
    is_market_open_et,
    is_equity_ext_session_et,
    is_equity_overnight_session_et,
    load_holidays,
    market_state,
    parse_liquid_hours,
    _is_trading_day,
    _resolve_market_state,
)


def _utc(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


def test_juneteenth_weekday_is_closed():
    # 2026-06-19 Juneteenth (Friday), 13:00 ET == 17:00 UTC.
    assert is_market_open_et(_utc(2026, 6, 19, 17)) is False


def test_ordinary_weekday_rth_is_open():
    # 2026-06-18 Thursday, 13:00 ET == 17:00 UTC.
    assert is_market_open_et(_utc(2026, 6, 18, 17)) is True


def test_weekend_is_closed():
    # 2026-06-20 Saturday.
    assert is_market_open_et(_utc(2026, 6, 20, 17)) is False


def test_before_open_and_after_close_closed():
    # 09:00 ET (13:00 UTC) and 16:30 ET (20:30 UTC) on a normal Thursday.
    assert is_market_open_et(_utc(2026, 6, 18, 13)) is False
    assert is_market_open_et(_utc(2026, 6, 18, 20, 30)) is False


def test_equity_ext_covers_premarket_and_after_hours_not_overnight():
    """RTH is closed at 16:30 ET; outsideRth stocks still fill until 20:00.

    2026-09-02 AVGO SELL 1000 @ 355 filled 16:24 ET while orders-sync /
    fill-monitor were RTH-gated, so /orders kept the row WORKING.
    Overnight 20:00-03:50 is a different venue — do not treat it as EXT.
    """
    assert is_equity_ext_session_et(_utc(2026, 6, 18, 12)) is True   # 08:00 ET
    assert is_equity_ext_session_et(_utc(2026, 6, 18, 17)) is True   # 13:00 ET RTH
    assert is_equity_ext_session_et(_utc(2026, 6, 18, 20, 30)) is True  # 16:30 ET
    assert is_equity_ext_session_et(_utc(2026, 6, 19, 0)) is False   # 20:00 ET overnight
    assert is_equity_ext_session_et(_utc(2026, 6, 18, 7)) is False   # 03:00 ET
    assert is_equity_ext_session_et(_utc(2026, 6, 20, 20, 30)) is False  # Saturday 16:30
    assert is_equity_ext_session_et(_utc(2026, 6, 19, 17)) is False  # Juneteenth 13:00


def test_equity_overnight_window_includes_sunday_evening_and_saturday_morning():
    """20:00-03:50 ET. Sunday 20:00 opens Monday. Friday runs through Saturday 03:50.

    June 2026 is EDT (UTC-4). 03:50 is the close, not still live.
    """
    assert is_equity_overnight_session_et(_utc(2026, 6, 19, 0)) is True      # Thu 20:00
    assert is_equity_overnight_session_et(_utc(2026, 6, 18, 7)) is True       # Thu 03:00
    assert is_equity_overnight_session_et(_utc(2026, 6, 18, 7, 49)) is True   # Thu 03:49
    assert is_equity_overnight_session_et(_utc(2026, 6, 18, 7, 50)) is False  # Thu 03:50
    assert is_equity_overnight_session_et(_utc(2026, 6, 18, 8)) is False      # Thu 04:00 premarket
    assert is_equity_overnight_session_et(_utc(2026, 6, 18, 17)) is False     # Thu 13:00 RTH
    assert is_equity_overnight_session_et(_utc(2026, 6, 21, 0)) is False      # Sat 20:00
    assert is_equity_overnight_session_et(_utc(2026, 6, 20, 7)) is False      # Sat 03:00, Friday is Juneteenth
    assert is_equity_overnight_session_et(_utc(2026, 6, 22, 0)) is True       # Sun 20:00, Monday trades
    assert is_equity_overnight_session_et(_utc(2026, 6, 21, 7)) is False      # Sun 03:00
    assert is_equity_overnight_session_et(_utc(2026, 6, 19, 7)) is False      # Fri 03:00 Juneteenth
    assert is_equity_overnight_session_et(_utc(2026, 6, 27, 7)) is True       # Sat 03:00 after a normal Friday


# ── parse_liquid_hours (IBKR liquidHours → per-date status) ──────────────

def test_parse_liquid_hours_live_sample():
    # Real SPY liquidHours pulled live on 2026-06-19 (Juneteenth).
    s = (
        "20260619:CLOSED;20260620:CLOSED;20260621:CLOSED;"
        "20260622:0930-20260622:1600;20260623:0930-20260623:1600;"
        "20260624:0930-20260624:1600"
    )
    parsed = parse_liquid_hours(s)
    assert parsed["2026-06-19"] == {"status": "closed", "open_et": None, "close_et": None}
    assert parsed["2026-06-22"] == {"status": "open", "open_et": "09:30", "close_et": "16:00"}


def test_parse_liquid_hours_early_close():
    # Half-day: shortened close (13:00) → early_close, no special token.
    parsed = parse_liquid_hours("20261127:0930-20261127:1300")
    assert parsed["2026-11-27"] == {"status": "early_close", "open_et": "09:30", "close_et": "13:00"}


def test_parse_liquid_hours_ignores_garbage():
    assert parse_liquid_hours("") == {}
    assert parse_liquid_hours("not-a-segment;;BADDATE:CLOSED") == {}


def test_parse_liquid_hours_drops_hours_outside_the_regular_session():
    # The weekly fetch on 2026-12-27 cached these overnight fragments.
    parsed = parse_liquid_hours(
        "20261230:0930-20261230:1600;20261231:2100-20270101:0000;20270104:2100-20270104:2000"
    )
    assert list(parsed) == ["2026-12-30"]


@pytest.fixture
def cached_days(monkeypatch, tmp_path):
    def write(days):
        cache = tmp_path / "market_calendar.json"
        cache.write_text(json.dumps({"days": days}))
        monkeypatch.setattr(market_calendar, "_IBKR_CACHE_PATH", cache)
        monkeypatch.setattr(market_calendar, "_ibkr_cache", {})
        monkeypatch.setattr(market_calendar, "_ibkr_loaded_at", 0.0)

    return write


def test_cached_impossible_hours_fall_back_to_the_weekday_session(cached_days):
    # 2026-12-31: this cached row read a full session as closed all day.
    cached_days({"2026-12-31": {"status": "early_close", "open_et": "21:00", "close_et": "00:00"}})
    assert market_state(_utc(2026, 12, 31, 17)) == {
        "state": "open", "is_open": True, "reason": "weekday_hours",
    }
    assert is_market_open_et(_utc(2026, 12, 31, 21, 30)) is False


def test_cached_impossible_hours_still_respect_the_static_holiday(cached_days):
    cached_days({"2027-01-01": {"status": "early_close", "open_et": "21:00", "close_et": "20:00"}})
    assert market_state(_utc(2027, 1, 1, 17))["reason"] == "static:holiday"


def test_cached_malformed_row_does_not_break_other_dates(cached_days):
    cached_days({"2026-12-30": None, "2026-12-31": {"status": "closed"}})
    assert market_state(_utc(2026, 12, 30, 17))["reason"] == "weekday_hours"
    assert market_state(_utc(2026, 12, 31, 17))["reason"] == "ibkr:closed"


def test_cached_valid_rows_stay_authoritative(cached_days):
    cached_days({
        "2026-12-30": {"status": "early_close", "open_et": "09:30", "close_et": "13:00"},
        "2026-12-31": {"status": "closed", "open_et": None, "close_et": None},
    })
    assert is_market_open_et(_utc(2026, 12, 30, 19)) is False
    assert market_state(_utc(2026, 12, 31, 17))["reason"] == "ibkr:closed"


# ── _resolve_market_state (pure) + IBKR-cache authority ──────────────────

def test_resolve_ibkr_closed_overrides_weekday():
    # Even a weekday in RTH is closed when the IBKR row says so (ad-hoc closure).
    assert _resolve_market_state(12 * 60, 2, {"status": "closed"}, False) == {
        "state": "closed", "is_open": False, "reason": "ibkr:closed",
    }


def test_resolve_ibkr_early_close():
    day = {"status": "early_close", "open_et": "09:30", "close_et": "13:00"}
    assert _resolve_market_state(12 * 60, 2, day, False)["state"] == "early_close"
    assert _resolve_market_state(13 * 60 + 30, 2, day, False)["is_open"] is False


def test_market_state_juneteenth_closed_via_static():
    # No IBKR cache in the test env → falls to the static holiday table.
    st = market_state(_utc(2026, 6, 19, 17))
    assert st["is_open"] is False
    assert st["reason"] == "static:holiday"


# ── static holiday table horizon (T-102) ─────────────────────────────────
# A year missing from scripts/config/market_holidays.json degrades to
# weekday-only, so every holiday silently becomes a trading day. Pin a
# two-year horizon so the next expiry fails here a year early.

def _third_monday_of_january(year: int) -> date:
    first = date(year, 1, 1)
    return first + timedelta(days=(7 - first.weekday()) % 7 + 14)


def test_static_holiday_table_covers_two_years_ahead():
    horizon_year = datetime.now().year + 2
    assert load_holidays(horizon_year), f"market_holidays.json has no {horizon_year} entry"


def test_mlk_monday_two_years_ahead_is_not_a_trading_day():
    mlk = _third_monday_of_january(datetime.now().year + 2)
    assert mlk.weekday() == 0
    assert _is_trading_day(datetime(mlk.year, mlk.month, mlk.day, 12)) is False
