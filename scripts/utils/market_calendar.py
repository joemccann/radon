"""Shared market calendar utilities.

Provides holiday data, market-open checks, and trading-day calculations.
Holidays are loaded from scripts/config/market_holidays.json.
"""

import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_CONFIG_PATH = Path(__file__).parent.parent / "config" / "market_holidays.json"
# Static NYSE half days ({date: "HH:MM" ET close}), the fallback when the IBKR
# cache has no row for the date. Shared with web/lib/serviceHealthWindows.ts.
_EARLY_CLOSES_PATH = Path(__file__).parent.parent / "config" / "market_early_closes.json"
# IBKR-sourced rolling calendar written weekly by scripts/fetch_market_calendar.py.
# This is the authoritative layer (ad-hoc closures + half-days the static table
# can't carry); a missing/empty file degrades to the static holiday table.
_IBKR_CACHE_PATH = Path(__file__).parent.parent.parent / "data" / "market_calendar.json"

_holidays_cache: dict = {}
_early_closes_cache: dict = {}
# IBKR calendar cache, re-read periodically so a long-running process (FastAPI)
# picks up the daily refresh without a restart.
_ibkr_cache: dict = {}
_ibkr_loaded_at: float = 0.0
_IBKR_RELOAD_SECS = 6 * 3600

_OPEN_MIN = 9 * 60 + 30  # 09:30 ET
_CLOSE_MIN = 16 * 60     # 16:00 ET
# US equity extended hours (pre-market + AH). Not IB Overnight 20:00-03:50.
_EXT_OPEN_MIN = 4 * 60    # 04:00 ET
_EXT_CLOSE_MIN = 20 * 60  # 20:00 ET exclusive
# IBKR overnight session. 20:00 inclusive, 03:50 exclusive. Sunday 20:00
# opens the next session; Friday's session runs through Saturday 03:50.
_OVN_START_MIN = 20 * 60
_OVN_END_MIN = 3 * 60 + 50


def _load_holidays_file() -> dict:
    if not _holidays_cache:
        try:
            with open(_CONFIG_PATH) as f:
                data = json.load(f)
            _holidays_cache.update(data)
        except (FileNotFoundError, json.JSONDecodeError):
            pass
    return _holidays_cache


def _load_early_closes() -> dict:
    if not _early_closes_cache:
        try:
            with open(_EARLY_CLOSES_PATH) as f:
                _early_closes_cache.update(json.load(f))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
    return _early_closes_cache


def _load_ibkr_calendar() -> dict:
    """Load the IBKR-sourced calendar ``{date: {status, open_et, close_et}}``.

    Re-reads at most every ``_IBKR_RELOAD_SECS`` whether or not the file exists,
    so a missing file (before the first fetch) is cheap and a long-lived reader
    eventually sees the daily refresh. Never raises.
    """
    global _ibkr_loaded_at
    now = time.time()
    if _ibkr_loaded_at and (now - _ibkr_loaded_at) < _IBKR_RELOAD_SECS:
        return _ibkr_cache
    _ibkr_loaded_at = now
    _ibkr_cache.clear()
    try:
        with open(_IBKR_CACHE_PATH) as f:
            data = json.load(f)
        days = data.get("days") if isinstance(data, dict) else None
        if isinstance(days, dict):
            _ibkr_cache.update(
                {day: row for day, row in days.items()
                 if isinstance(row, dict) and has_regular_session_hours(row)}
            )
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return _ibkr_cache


def _hhmm_to_min(hhmm) -> "int | None":
    if not isinstance(hhmm, str):
        return None
    parts = hhmm.split(":")
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]) * 60 + int(parts[1])
    except ValueError:
        return None


def has_regular_session_hours(ibkr_day: dict) -> bool:
    """False for hours no regular session can have (IBKR sent 21:00-00:00 for
    2026-12-31), so the date falls back to the static layers. Mirrored by
    ``hasRegularSessionHours`` in scripts/lib/marketCalendar.js.
    """
    if ibkr_day.get("status") == "closed":
        return True
    open_m = _hhmm_to_min(ibkr_day.get("open_et"))
    close_m = _hhmm_to_min(ibkr_day.get("close_et"))
    open_m = _OPEN_MIN if open_m is None else open_m
    close_m = _CLOSE_MIN if close_m is None else close_m
    return _OPEN_MIN <= open_m < close_m <= _CLOSE_MIN


def parse_liquid_hours(liquid_hours: str) -> dict:
    """Parse an IBKR ``liquidHours`` string into ``{date: {status, open_et, close_et}}``.

    Segments are ``;``-delimited, each either ``YYYYMMDD:CLOSED`` or
    ``YYYYMMDD:HHMM-YYYYMMDD:HHMM`` (times in the contract's own tz; ET for SPY).
    A close earlier than 16:00 is ``early_close`` — IBKR has no early-close token,
    a half-day is just a shortened normal segment.
    """
    out: dict = {}
    if not liquid_hours:
        return out
    for seg in liquid_hours.split(";"):
        seg = seg.strip()
        if not seg:
            continue
        date_raw, _, rest = seg.partition(":")
        date_raw = date_raw.strip()
        if len(date_raw) != 8 or not date_raw.isdigit():
            continue
        iso = f"{date_raw[0:4]}-{date_raw[4:6]}-{date_raw[6:8]}"
        rest = rest.strip()
        if rest.upper() == "CLOSED":
            out[iso] = {"status": "closed", "open_et": None, "close_et": None}
            continue
        open_part, _, close_part = rest.partition("-")
        open_hhmm = open_part.strip()[-4:]
        close_hhmm = close_part.strip()[-4:]
        if not (len(open_hhmm) == 4 and open_hhmm.isdigit()
                and len(close_hhmm) == 4 and close_hhmm.isdigit()):
            continue
        session = {
            "status": "open" if close_hhmm == "1600" else "early_close",
            "open_et": f"{open_hhmm[:2]}:{open_hhmm[2:]}",
            "close_et": f"{close_hhmm[:2]}:{close_hhmm[2:]}",
        }
        if has_regular_session_hours(session):
            out[iso] = session
    return out


def _resolve_market_state(minutes: int, weekday: int, ibkr_day, is_holiday: bool,
                          static_close_et: "str | None" = None) -> dict:
    """Pure market-state decision. ``weekday`` is Python's 0(Mon)..6(Sun).

    Failure-safe order: IBKR cache (authoritative) → weekend → static holiday →
    static half day → weekday+time. A missing IBKR row can only fall through to
    the more conservative static/weekday layers — it never widens the open window.
    """
    if ibkr_day:
        if ibkr_day.get("status") == "closed":
            return {"state": "closed", "is_open": False, "reason": "ibkr:closed"}
        open_m = _hhmm_to_min(ibkr_day.get("open_et")) or _OPEN_MIN
        close_m = _hhmm_to_min(ibkr_day.get("close_et")) or _CLOSE_MIN
        if not (open_m <= minutes <= close_m):
            return {"state": "closed", "is_open": False, "reason": "ibkr:outside_hours"}
        state = "early_close" if close_m < _CLOSE_MIN else "open"
        return {"state": state, "is_open": True, "reason": f"ibkr:{state}"}
    if weekday >= 5:
        return {"state": "closed", "is_open": False, "reason": "weekend"}
    if is_holiday:
        return {"state": "closed", "is_open": False, "reason": "static:holiday"}
    static_close = _hhmm_to_min(static_close_et)
    if static_close is not None:
        if _OPEN_MIN <= minutes <= static_close:
            return {"state": "early_close", "is_open": True, "reason": "static:early_close"}
        return {"state": "closed", "is_open": False, "reason": "outside_hours"}
    is_open = _OPEN_MIN <= minutes <= _CLOSE_MIN
    return {
        "state": "open" if is_open else "closed",
        "is_open": is_open,
        "reason": "weekday_hours" if is_open else "outside_hours",
    }


def market_state(now: datetime = None) -> dict:
    """Single source of truth: ``{state, is_open, reason}`` for an instant.

    ``state`` ∈ {'open','early_close','closed'}; ``is_open`` is the gate boolean.
    Resolves the ET wall-clock, then applies the IBKR cache → static holiday →
    weekday/time fallback chain (see :func:`_resolve_market_state`).
    """
    try:
        import zoneinfo
        et = zoneinfo.ZoneInfo("America/New_York")
        now_et = (now.astimezone(et) if (now and now.tzinfo) else now) if now else datetime.now(et)
    except Exception:
        now_et = now or datetime.now()
    date_str = now_et.strftime("%Y-%m-%d")
    minutes = now_et.hour * 60 + now_et.minute
    ibkr_day = _load_ibkr_calendar().get(date_str)
    is_holiday = date_str in load_holidays(now_et.year)
    static_close_et = _load_early_closes().get(date_str)
    return _resolve_market_state(minutes, now_et.weekday(), ibkr_day, is_holiday, static_close_et)


def load_holidays(year: int = None) -> set:
    """Return a set of holiday date-strings for the given year.

    Args:
        year: 4-digit year.  Defaults to the current year.

    Returns:
        Set of "YYYY-MM-DD" strings.  Empty set if the year is not configured.
    """
    if year is None:
        year = datetime.now().year
    data = _load_holidays_file()
    dates = data.get(str(year), [])
    return set(dates)


def get_last_n_trading_days(n: int, from_date: datetime = None,
                           include_today: bool = False) -> list:
    """Return the last *n* trading days as ``["YYYY-MM-DD", ...]``.

    A trading day is a weekday that is not a holiday.
    If the market hasn't closed yet today (before 4 PM) or today is not a
    trading day, counting starts from the previous day.

    Args:
        n: Number of trading days to return.
        from_date: Reference datetime.  Defaults to ``datetime.now()``.
        include_today: If True and today is a trading day, always include
            today as the first entry even if the market hasn't closed yet.
            Use this for evaluations that need intraday data.
    """
    if from_date is None:
        from_date = datetime.now()

    trading_days: list = []
    current = from_date

    if include_today and _is_trading_day(current):
        trading_days.append(current.strftime("%Y-%m-%d"))

    if not _is_trading_day(current) or current.hour < 16:
        current -= timedelta(days=1)

    while len(trading_days) < n:
        if _is_trading_day(current):
            day_str = current.strftime("%Y-%m-%d")
            if day_str not in trading_days:  # avoid duplicate if include_today
                trading_days.append(day_str)
        current -= timedelta(days=1)

        # Safety: avoid infinite loops for misconfigured calendars
        if not trading_days and (from_date - current).days > 14:
            break

    return trading_days


def is_market_open_et(now: datetime = None) -> bool:
    """True during the US equity regular session (09:30-16:00 ET, or the
    IBKR half-day close). The one Python "is the market open" answer: every
    regular-session gate in scripts/ delegates here. A naive ``now`` is read
    as ET wall-clock; an aware one is converted to ET first.
    """
    return market_state(now)["is_open"]


# market_state() reasons that mean the whole ET day is a non-session, as
# opposed to a trading day that is merely outside its regular hours.
_NON_SESSION_REASONS = frozenset({"weekend", "static:holiday", "ibkr:closed"})


def et_calendar_date(now: datetime) -> date:
    """The calendar day in ET for the given instant."""
    try:
        import zoneinfo
        return now.astimezone(zoneinfo.ZoneInfo("America/New_York")).date()
    except Exception:
        return now.astimezone(timezone.utc).date()


def is_trading_day_et(now: datetime = None) -> bool:
    """True when the ET calendar day of ``now`` is a US equity trading day.

    Holiday- and IBKR-cache-aware; a half day is a trading day. The time of
    day does not matter.
    """
    return market_state(now)["reason"] not in _NON_SESSION_REASONS


def _et_now(now: datetime = None) -> datetime:
    try:
        import zoneinfo
        et = zoneinfo.ZoneInfo("America/New_York")
        return (now.astimezone(et) if (now and now.tzinfo) else now) if now else datetime.now(et)
    except Exception:
        return now or datetime.now()


def _equity_session_day(now_et: datetime) -> bool:
    """True when ``now_et``'s calendar date is a US equity session day.

    Same holiday and IBKR-cache rules as the extended-hours gate, without
    the clock window. Weekends are not session days.
    """
    date_str = now_et.strftime("%Y-%m-%d")
    ibkr_day = _load_ibkr_calendar().get(date_str)
    if ibkr_day and ibkr_day.get("status") == "closed":
        return False
    if now_et.weekday() >= 5:
        return False
    if date_str in load_holidays(now_et.year) and not ibkr_day:
        return False
    return True


def is_equity_overnight_session_et(now: datetime = None) -> bool:
    """True during the IBKR stock overnight session (20:00-03:50 ET).

    Sunday 20:00 onward when Monday is a session day. Saturday 00:00-03:50
    when Friday was a session day. A full-closure holiday has no morning
    tail and no evening start.
    """
    now_et = _et_now(now)
    minutes = now_et.hour * 60 + now_et.minute
    if minutes >= _OVN_START_MIN:
        if now_et.weekday() == 6:
            return _equity_session_day(now_et + timedelta(days=1))
        return _equity_session_day(now_et)
    if minutes < _OVN_END_MIN:
        if now_et.weekday() == 5:
            return _equity_session_day(now_et - timedelta(days=1))
        if now_et.weekday() == 6:
            return False
        return _equity_session_day(now_et)
    return False


def is_equity_ext_session_et(now: datetime = None) -> bool:
    """True during US equity regular + extended hours (04:00-20:00 ET).

    outsideRth DAY/GTC stock orders fill in pre-market and after-hours.
    ``is_market_open_et`` is RTH-only (09:30-16:00), so gating orders-sync
    and fill-monitor on it leaves EXT fills stuck as WORKING on /orders
    until the next RTH tick or a manual SYNC NOW (AVGO 2026-09-02 16:24 ET).

    Overnight (20:00-03:50 ET) is a different IB venue — not EXT. IBKR
    cache ``closed`` days and weekends/holidays stay closed. Early-close
    weekdays still include AH through 20:00.
    """
    now_et = _et_now(now)
    date_str = now_et.strftime("%Y-%m-%d")
    minutes = now_et.hour * 60 + now_et.minute
    weekday = now_et.weekday()
    ibkr_day = _load_ibkr_calendar().get(date_str)
    if ibkr_day and ibkr_day.get("status") == "closed":
        return False
    if weekday >= 5:
        return False
    if date_str in load_holidays(now_et.year) and not ibkr_day:
        return False
    return _EXT_OPEN_MIN <= minutes < _EXT_CLOSE_MIN


def most_recent_session_date(now: datetime = None) -> str:
    """Return the most-recent EXPECTED trading-session date (ET) as YYYY-MM-DD.

    This is the session whose data we should already HAVE: before the cash open
    use the prior trading session; at/after the open use today; weekends and
    holidays resolve back to the prior trading day. Mirrors the frontend
    `lib/marketSession.ts` and CRI's `current_session_date_et` so the off-hours
    cache gate agrees with the route/staleness layer.
    """
    return _session_date_at_boundary(now, _OPEN_MIN)


def last_completed_session_date(now: datetime = None) -> str:
    """Return the most-recent COMPLETED trading-session date (ET) as YYYY-MM-DD.

    Today counts only at/after the 16:00 ET close — intraday, today's daily
    close does not exist yet, so the prior trading day is the latest session a
    daily-close consumer (e.g. the RV-ratio close store) may treat as final.
    Weekends and holidays resolve back to the prior trading day.
    """
    return _session_date_at_boundary(now, _CLOSE_MIN)


def _session_date_at_boundary(now: datetime, boundary_minutes: int) -> str:
    """Today once the ET wall-clock reaches ``boundary_minutes``; otherwise
    (and on non-trading days) the prior trading day."""
    try:
        import zoneinfo
        et = zoneinfo.ZoneInfo("America/New_York")
        now_et = (now.astimezone(et) if (now and now.tzinfo) else now) if now else datetime.now(et)
    except Exception:
        now_et = now or datetime.now()

    def previous_trading_day(dt: datetime) -> datetime:
        candidate = dt - timedelta(days=1)
        while not _is_trading_day(candidate):
            candidate -= timedelta(days=1)
        return candidate

    if not _is_trading_day(now_et):
        return previous_trading_day(now_et).strftime("%Y-%m-%d")

    minutes = now_et.hour * 60 + now_et.minute
    if minutes < boundary_minutes:
        return previous_trading_day(now_et).strftime("%Y-%m-%d")

    return now_et.strftime("%Y-%m-%d")


def _is_trading_day(dt: datetime) -> bool:
    if dt.weekday() >= 5:
        return False
    date_str = dt.strftime("%Y-%m-%d")
    holidays = load_holidays(dt.year)
    return date_str not in holidays
