#!/usr/bin/env python3
"""
LEAP IV Mispricing Scanner (Unusual Whales primary)

Uses IB historical bars for daily closes when the gateway is up,
Unusual Whales OHLC as fallback, then Robinhood (read-only MCP) when
configured, and Yahoo as ABSOLUTE LAST RESORT.
UW remains the source for LEAP option IV.

API Reference: docs/unusual_whales_api.md
Full Spec: docs/unusual_whales_api_spec.yaml

Key endpoints used:
  - GET /api/stock/{ticker}/option-contracts - Options chain with IV
  - GET /api/stock/{ticker}/volatility/realized - IV vs realized volatility
  - GET /api/stock/{ticker}/info - Ticker metadata

Usage:
  python3 scripts/leap_scanner_uw.py XLK XLE XLF
  python3 scripts/leap_scanner_uw.py --preset indexes     # scheduled default: NDX+SPX+RUT
  python3 scripts/leap_scanner_uw.py --preset sectors
  python3 scripts/leap_scanner_uw.py --preset mag7 --min-gap 20
  python3 scripts/leap_scanner_uw.py --preset row          # All country ETFs
  python3 scripts/leap_scanner_uw.py --preset row-europe   # European country ETFs
  python3 scripts/leap_scanner_uw.py --preset row-asia     # Asian country ETFs

Presets:
  indexes      - Scheduled default: Nasdaq-100 + S&P 500 + Russell 2000
  sectors      - S&P 500 sector ETFs (XLK, XLE, XLF, etc.)
  mag7         - Magnificent 7 (AAPL, MSFT, NVDA, etc.)
  semis        - Semiconductors (NVDA, AMD, TSM, etc.)
  emerging     - Emerging market ETFs (EEM, EWZ, FXI, etc.)
  china        - China stocks and ETFs (BABA, FXI, KWEB, etc.)
  row          - Rest of World: 45 country-specific ETFs
  row-americas - Americas only (EWC, EWW, EWZ, etc.)
  row-europe   - Europe only (EWU, EWG, EWQ, etc.)
  row-asia     - Asia-Pacific only (EWJ, EWY, INDA, etc.)
  row-mena     - Middle East & Africa (EIS, EZA, KSA, etc.)
  metals       - Metals & Mining: Gold, Silver, Copper, Uranium, Miners
  energy       - Energy: Oil, Natural Gas, Refiners, MLPs, Clean Energy
"""

import argparse
import json
import math
import sys
import time
from concurrent.futures import (
    CancelledError,
    FIRST_COMPLETED,
    ThreadPoolExecutor,
    wait,
)
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional, List, Dict
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from dataclasses import dataclass, field, asdict

from clients.uw_client import UWClient, UWAPIError, UWRateLimitError
from utils.atomic_io import atomic_save
from utils.scan_health import (
    SCAN_STATUS_BUDGET_BLOCKED,
    next_quota_reset_iso,
    record_scan_degraded,
)
from utils.ticker_args import parse_ticker_list
from utils.uw_governor import should_block_universe_scan
from utils.uw_surface import fetch_daily_closes, scan_ib_session

try:
    from db.scan_mirror import mirror_scan_snapshot  # type: ignore
except Exception:  # pragma: no cover — DB layer optional
    def mirror_scan_snapshot(*args, **kwargs):  # type: ignore
        return None

DASHBOARD_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "leap.json"

# Preset ticker groups
PRESETS = {
    "sectors": ["XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY"],
    "mag7": ["AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA"],
    "semis": ["NVDA", "AMD", "INTC", "AVGO", "QCOM", "MU", "AMAT", "LRCX", "TSM"],
    "emerging": ["EEM", "EWZ", "EWY", "EWT", "INDA", "FXI", "EWW", "ILF"],
    "china": ["BABA", "JD", "PDD", "BIDU", "NIO", "XPEV", "LI", "FXI", "KWEB"],
    # Rest of World - Country-specific ETFs
    "row": [
        # Americas
        "EWC",   # Canada
        "EWW",   # Mexico
        "EWZ",   # Brazil
        "ECH",   # Chile
        "ARGT",  # Argentina
        # Europe - Western
        "EWU",   # United Kingdom
        "EWG",   # Germany
        "EWQ",   # France
        "EWI",   # Italy
        "EWP",   # Spain
        "EWL",   # Switzerland
        "EWN",   # Netherlands
        "EWK",   # Belgium
        "EWO",   # Austria
        "EIRL",  # Ireland
        # Europe - Nordic
        "EWD",   # Sweden
        "NORW",  # Norway
        "EDEN",  # Denmark
        "EFNL",  # Finland
        # Europe - Eastern/Other
        "EPOL",  # Poland
        "GREK",  # Greece
        "TUR",   # Turkey
        # Asia Pacific - Developed
        "EWJ",   # Japan
        "EWY",   # South Korea
        "EWT",   # Taiwan
        "EWA",   # Australia
        "EWH",   # Hong Kong
        "EWS",   # Singapore
        # Asia Pacific - Emerging
        "FXI",   # China Large Cap
        "KWEB",  # China Internet
        "MCHI",  # China (broader)
        "INDA",  # India
        "EPI",   # India (WisdomTree)
        "EWM",   # Malaysia
        "THD",   # Thailand
        "VNM",   # Vietnam
        "EIDO",  # Indonesia
        # Middle East / Africa
        "EIS",   # Israel
        "EZA",   # South Africa
        "KSA",   # Saudi Arabia
        "UAE",   # United Arab Emirates
        "QAT",   # Qatar
    ],
    # Subsets of RoW for targeted scans
    "row-americas": ["EWC", "EWW", "EWZ", "ECH", "ARGT"],
    "row-europe": ["EWU", "EWG", "EWQ", "EWI", "EWP", "EWL", "EWN", "EWK", "EWO", "EIRL", "EWD", "NORW", "EDEN", "EFNL", "EPOL", "GREK", "TUR"],
    "row-asia": ["EWJ", "EWY", "EWT", "EWA", "EWH", "EWS", "FXI", "KWEB", "MCHI", "INDA", "EPI", "EWM", "THD", "VNM", "EIDO"],
    "row-mena": ["EIS", "EZA", "KSA", "UAE", "QAT"],
    # Metals - Commodities and Miners
    "metals": [
        # Physical / Spot ETFs
        "GLD",   # Gold (SPDR)
        "IAU",   # Gold (iShares)
        "GLDM",  # Gold Mini (SPDR)
        "SLV",   # Silver (iShares)
        "SIVR",  # Silver (abrdn)
        "PPLT",  # Platinum (abrdn)
        "PALL",  # Palladium (abrdn)
        "CPER",  # Copper (United States Copper)
        "DBB",   # Base Metals (DB)
        "DBA",   # Agriculture (DB) - included for commodity correlation
        # Gold Miners
        "GDX",   # Gold Miners (VanEck)
        "GDXJ",  # Junior Gold Miners (VanEck)
        "RING",  # Gold Miners (iShares)
        "GOAU",  # Gold Miners (US Global)
        # Silver Miners
        "SIL",   # Silver Miners (Global X)
        "SILJ",  # Junior Silver Miners (ETFMG)
        # Broad Mining / Materials
        "XME",   # Metals & Mining (SPDR)
        "PICK",  # Global Metals & Mining (iShares)
        "COPX",  # Copper Miners (Global X)
        "LIT",   # Lithium & Battery Tech (Global X)
        "REMX",  # Rare Earth / Strategic Metals (VanEck)
        "URA",   # Uranium (Global X)
        "URNM",  # Uranium Miners (Sprott)
    ],
    # Energy - Oil, Gas, Refiners, Infrastructure
    "energy": [
        # Broad Energy
        "XLE",   # Energy Select Sector (SPDR)
        "VDE",   # Energy (Vanguard)
        "IYE",   # US Energy (iShares)
        "XOP",   # Oil & Gas E&P (SPDR)
        "IEO",   # US Oil & Gas E&P (iShares)
        # Oil
        "USO",   # Oil Fund (United States)
        "BNO",   # Brent Oil (United States)
        "DBO",   # Oil Fund (DB)
        "OIH",   # Oil Services (VanEck)
        "IEZ",   # US Oil Equipment & Services (iShares)
        # Natural Gas
        "UNG",   # Natural Gas Fund (United States)
        "BOIL",  # 2x Natural Gas (ProShares)
        "FCG",   # Natural Gas (First Trust)
        # Refiners / Downstream
        "CRAK",  # Oil Refiners (VanEck)
        "PXE",   # Energy E&P (Invesco)
        # MLPs / Midstream / Infrastructure
        "AMLP",  # MLP (Alerian)
        "MLPA",  # MLP (Global X)
        "EMLP",  # Energy Infrastructure (First Trust)
        "TPYP",  # Midstream Energy (Tortoise)
        # Clean Energy (for comparison)
        "ICLN",  # Global Clean Energy (iShares)
        "TAN",   # Solar (Invesco)
        "QCLN",  # Clean Energy (First Trust)
        "PBW",   # Clean Energy (Invesco)
    ],
}

MIN_IV_GAP = 15


@dataclass
class VolData:
    ticker: str
    price: float
    hv_20: float
    hv_60: float
    hv_252: float
    avg_hv: float


@dataclass
class LeapOption:
    symbol: str
    expiry: str
    strike: float
    right: str
    iv: float
    volume: int
    oi: int
    delta_approx: float  # Approximate based on moneyness


@dataclass
class ScanResult:
    ticker: str
    vol_data: VolData
    current_iv: float
    iv_rank: float
    leaps: List[LeapOption]
    best_gap: float
    is_mispriced: bool
    # The single contract behind `best_gap` — the dashboard deep-links it into
    # the chain order builder, which needs an expiry and a strike, not a gap.
    best_leap: Optional[LeapOption] = None


def get_uw_history(
    ticker: str,
    uw_client: Optional[UWClient] = None,
    ib: Any = None,
    *,
    ib_timeout: Optional[float] = None,
) -> List[float]:
    """Fetch historical daily closes: IB first, then Robinhood, UW on miss."""
    try:
        if uw_client is None and ib is None:
            with UWClient() as client:
                data = fetch_daily_closes(
                    ticker, ib=None, uw=client, min_bars=60, ib_timeout=ib_timeout
                )
        else:
            data = fetch_daily_closes(
                ticker, ib=ib, uw=uw_client, min_bars=60, ib_timeout=ib_timeout
            )
        bars = data.get("data", [])
        if bars:
            return [float(b["close"]) for b in bars if b.get("close") is not None]
    except UWRateLimitError:
        raise
    except Exception:
        pass
    return []


def get_yahoo_history(ticker: str, days: int = 400) -> List[float]:
    """ABSOLUTE LAST RESORT: Fetch historical daily closes from Yahoo Finance."""
    end = int(datetime.now().timestamp())
    start = int((datetime.now() - timedelta(days=days)).timestamp())
    
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={start}&period2={end}&interval=1d"
    
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    
    try:
        with urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        
        result = data['chart']['result'][0]
        closes = result['indicators']['quote'][0]['close']
        return [c for c in closes if c is not None]
    except Exception as e:
        print(f"  ⚠ Yahoo Finance error for {ticker}: {e}")
        return []




def get_price_history(
    ticker: str,
    uw_client: Optional[UWClient] = None,
    ib: Any = None,
    *,
    ib_timeout: Optional[float] = None,
) -> List[float]:
    """Fetch daily closes: IB first, Robinhood, UW fallback, then Yahoo last resort."""
    prices = get_uw_history(ticker, uw_client, ib=ib, ib_timeout=ib_timeout)
    if len(prices) >= 60:
        return prices
    return get_yahoo_history(ticker)


def calculate_hv(prices: List[float], period: int) -> Optional[float]:
    """Calculate annualized historical volatility."""
    if len(prices) < period + 1:
        return None
    
    recent = prices[-(period + 1):]
    returns = []
    for i in range(1, len(recent)):
        if recent[i-1] > 0:
            returns.append(math.log(recent[i] / recent[i-1]))
    
    if len(returns) < 2:
        return None
    
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    daily_vol = math.sqrt(variance)
    
    return daily_vol * math.sqrt(252) * 100


def get_vol_data(
    ticker: str,
    uw_client: Optional[UWClient] = None,
    *,
    quiet: bool = False,
    ib: Any = None,
    ib_timeout: Optional[float] = None,
) -> Optional[VolData]:
    """Get historical volatility data for a ticker."""
    prices = get_price_history(ticker, uw_client, ib=ib, ib_timeout=ib_timeout)
    
    if len(prices) < 60:
        if not quiet:
            print(f"  ⚠ Insufficient price data for {ticker}")
        return None
    
    current_price = prices[-1]
    hv_20 = calculate_hv(prices, 20) or 0
    hv_60 = calculate_hv(prices, 60) or 0
    hv_252 = calculate_hv(prices, 252) or hv_60
    
    avg_hv = (hv_20 + hv_60 + hv_252) / 3
    
    return VolData(
        ticker=ticker,
        price=current_price,
        hv_20=round(hv_20, 2),
        hv_60=round(hv_60, 2),
        hv_252=round(hv_252, 2),
        avg_hv=round(avg_hv, 2)
    )


def get_current_iv(ticker: str, _client: UWClient = None) -> tuple:
    """Get current IV and IV rank from UW."""
    def _fetch(client):
        try:
            data = client.get_iv_rank(ticker)
        except UWRateLimitError:
            raise
        except UWAPIError:
            return 0, 0
        if 'data' in data and data['data']:
            latest = data['data'][0]
            iv = float(latest.get('volatility') or 0) * 100
            rank = float(latest.get('iv_rank_1y') or 0)
            return iv, rank
        return 0, 0

    if _client is not None:
        return _fetch(_client)
    with UWClient() as client:
        return _fetch(client)


def get_leap_options(ticker: str, min_year: int = 2027, _client: UWClient = None) -> List[LeapOption]:
    """Get LEAP call options from UW."""
    def _fetch(client):
        try:
            return client.get_option_contracts(ticker)
        except UWRateLimitError:
            raise
        except UWAPIError:
            return {}

    if _client is not None:
        data = _fetch(_client)
    else:
        with UWClient() as client:
            data = _fetch(client)

    if 'data' not in data:
        return []
    
    leaps = []
    for c in data['data']:
        symbol = c['option_symbol']
        
        # Parse option symbol: XLK270115C00150000
        # Format: TICKER + YYMMDD + C/P + STRIKE*1000
        try:
            # Find where the date starts (after ticker)
            for i in range(3, len(symbol)):
                if symbol[i:i+2].isdigit():
                    date_start = i
                    break
            else:
                continue
            
            date_str = symbol[date_start:date_start+6]
            year = int("20" + date_str[:2])
            
            if year < min_year:
                continue
            
            right_idx = date_start + 6
            right = symbol[right_idx]
            
            if right != 'C':  # Only calls for now
                continue
            
            strike = int(symbol[right_idx+1:]) / 1000
            expiry = f"20{date_str[:2]}-{date_str[2:4]}-{date_str[4:6]}"
            
            iv = float(c.get('implied_volatility') or 0) * 100
            volume = int(c.get('volume') or 0)
            oi = int(c.get('open_interest') or 0)
            
            if iv == 0:
                continue
            
            leaps.append(LeapOption(
                symbol=symbol,
                expiry=expiry,
                strike=strike,
                right='C',
                iv=round(iv, 2),
                volume=volume,
                oi=oi,
                delta_approx=0  # Will calculate below
            ))
        except (ValueError, IndexError):
            continue
    
    return leaps


def pick_best_mispriced_leap(
    leaps: List[LeapOption], hv_20: float
) -> Optional[LeapOption]:
    """The widest realized-vs-implied gap among the group's TRADEABLE contracts.

    `hv_20` is constant across the group, so `(hv_20 - iv, oi)` was purely
    argmin(IV): `oi` broke only an exact tie on an IV rounded to 2dp, which
    essentially never happens, and the "ties go to the deeper open interest"
    promise was inoperative. `get_leap_options` rejects only `iv == 0`, so
    `oi=0`/`volume=0` contracts survive into the pool — and the lowest quoted IV
    in a delta bucket is systematically the STALEST or least-traded quote. That
    contract was then serialised as `best_leap` and deep-linked as the headline
    TRADE BEST order.

    A contract qualifies on resting open interest OR on today's volume; with
    neither there is nothing to fill against, and `None` suppresses the link
    rather than pointing it at a dead quote. R-387.
    """
    tradeable = [leap for leap in leaps if leap.oi > 0 or leap.volume > 0]
    if not tradeable:
        return None
    return max(tradeable, key=lambda leap: (hv_20 - leap.iv, leap.oi))


def approximate_delta(strike: float, price: float, iv: float, dte: int) -> float:
    """Rough delta approximation based on moneyness."""
    if price == 0 or dte == 0:
        return 0.5
    
    moneyness = price / strike
    
    # Very rough approximation
    if moneyness > 1.2:
        return 0.8
    elif moneyness > 1.05:
        return 0.6
    elif moneyness > 0.95:
        return 0.5
    elif moneyness > 0.85:
        return 0.35
    elif moneyness > 0.75:
        return 0.2
    else:
        return 0.1


def scan_ticker(
    ticker: str,
    min_gap: float,
    client: Optional[UWClient] = None,
    *,
    quiet: bool = False,
    ib: Any = None,
    ib_timeout: Optional[float] = None,
) -> Optional[ScanResult]:
    """Scan a single ticker for LEAP IV mispricing."""
    def emit(msg: str = "", *, force: bool = False) -> None:
        if not quiet or force:
            print(msg)

    emit(f"\n{'='*50}")
    emit(f"Scanning {ticker}")
    emit(f"{'='*50}")

    with (UWClient() if client is None else nullcontext(client)) as uw:
        vol_data = get_vol_data(
            ticker, uw_client=uw, quiet=quiet, ib=ib, ib_timeout=ib_timeout
        )
        if not vol_data:
            return None

        emit(f"  Price: ${vol_data.price:.2f}")
        emit(f"  HV20: {vol_data.hv_20:.1f}% | HV60: {vol_data.hv_60:.1f}% | HV252: {vol_data.hv_252:.1f}%")
        emit(f"  Avg HV: {vol_data.avg_hv:.1f}%")

        current_iv, iv_rank = get_current_iv(ticker, _client=uw)
        emit(f"  Current IV: {current_iv:.1f}% | IV Rank: {iv_rank:.1f}")

        leaps = get_leap_options(ticker, _client=uw)
    if not leaps:
        emit("  ⚠ No LEAP options found")
        return None

    emit(f"  Found {len(leaps)} LEAP calls")

    for leap in leaps:
        dte = (datetime.strptime(leap.expiry, "%Y-%m-%d") - datetime.now()).days
        leap.delta_approx = approximate_delta(leap.strike, vol_data.price, leap.iv, dte)

    delta_groups = {
        "50Δ (ATM)": [l for l in leaps if 0.45 <= l.delta_approx <= 0.55],
        "30Δ": [l for l in leaps if 0.25 <= l.delta_approx < 0.45],
        "20Δ": [l for l in leaps if 0.15 <= l.delta_approx < 0.25],
        "10Δ": [l for l in leaps if 0.05 <= l.delta_approx < 0.15],
    }

    best_gap = 0
    best_leap: Optional[LeapOption] = None
    is_mispriced = False

    emit("\n  LEAP IV Analysis:")
    for group_name, group_leaps in delta_groups.items():
        if not group_leaps:
            continue

        avg_iv = sum(l.iv for l in group_leaps) / len(group_leaps)

        gap_20 = vol_data.hv_20 - avg_iv
        gap_60 = vol_data.hv_60 - avg_iv

        status = ""
        if gap_20 >= min_gap or gap_60 >= min_gap:
            status = "🔥 MISPRICED"
            is_mispriced = True
            # `best_leap` comes ONLY from the group that set `best_gap`. Under
            # `or best_leap is None` a ticker mispriced solely via `gap_60` got
            # a contract while `best_gap` stayed at its 0 initialiser, so the
            # row rendered a MISPRICED anchor reading `+0.0` that still armed a
            # live order. R-388.
            if gap_20 > best_gap:
                best_gap = gap_20
                best_leap = pick_best_mispriced_leap(group_leaps, vol_data.hv_20)

        emit(f"    {group_name}: IV={avg_iv:.1f}% | Gap vs HV20: {gap_20:+.1f}% | vs HV60: {gap_60:+.1f}% {status}")

    if quiet and is_mispriced:
        print(f"  {ticker}: MISPRICED +{best_gap:.1f}%")

    return ScanResult(
        ticker=ticker,
        vol_data=vol_data,
        current_iv=current_iv,
        iv_rank=iv_rank,
        leaps=leaps,
        best_gap=best_gap,
        is_mispriced=is_mispriced,
        best_leap=best_leap,
    )


# R-095: 9dab450e made the exit rule "any non-zero result count -> exit 0",
# and `failed_tickers` mixes three unrelated outcomes. A name with no LEAPs is
# ordinary on a largecaps universe; a UWRateLimitError is the daily cap
# tripping. Only the latter class counts toward exhaustion, and once it
# dominates the run the scan is an outage, not a short list.
MAX_PROVIDER_FAILURE_RATIO = 0.25


def scan_is_exhausted(results: int, provider_failures: int) -> bool:
    """True when provider errors, not empty universes, produced the result set."""
    attempted = results + provider_failures
    if attempted <= 0:
        return True
    return (provider_failures / attempted) > MAX_PROVIDER_FAILURE_RATIO


# The leap POST budget is 3610s (TimeoutStartSec=3900). FastAPI kills the
# preset child at LEAP_PRESET_TIMEOUT_S=3600, before main() writes
# data/leap.json. 2026-10-26 14:00:51Z a 518-name largecaps run held the
# serialized IB history lock for that whole window and the wrapper exited
# 1 on an indeterminate HTTP 502. Stop the pool early enough that one
# in-flight admission wait (120s) plus one 70s retry still returns, writes
# the cache, and exits before that kill.
LEAP_SCAN_BUDGET_S = 3300.0
# IBClient.get_historical_data defaults to 15s, and _LockedIB runs those
# requests one name at a time. 15s times a largecaps universe does not fit
# in LEAP_SCAN_BUDGET_S. A short miss falls through to Robinhood, then UW.
LEAP_IB_HISTORY_TIMEOUT_S = 3.0
# 70s covers a 60s provider Retry-After (a header-less 429 embargoes only
# uw_governor.MISSING_RETRY_AFTER_SECONDS). One wait per ticker overlaps
# across the worker pool, so a minute-scale embargo on a 518-name largecaps
# scan stays inside the curl budget. A longer embargo is the daily reset and must still fail the oneshot.
LEAP_ADMISSION_WAIT_S = 70.0
_LEAP_ADMISSION_POLL_S = 8.0
_ADMISSION_BUSY_MARKER = "admission is busy"


def _governor_embargo_remaining() -> Optional[float]:
    """Seconds until the shared UW embargo lifts. None when the ledger is unreadable."""
    try:
        from utils import uw_governor
        snap = uw_governor.snapshot(None)
    except Exception:
        return None
    if not isinstance(snap, dict):
        return None
    embargo = snap.get("embargo_until")
    if isinstance(embargo, bool) or not isinstance(embargo, (int, float)):
        return None
    remaining = float(embargo) - time.time()
    if remaining != remaining:  # NaN
        return None
    return max(0.0, remaining)


def _admission_retry_delay(exc: BaseException) -> Optional[float]:
    """How long to wait before one more ticker scan, or None to fail now.

    Only the governor's short "admission is busy" window is worth waiting
    out. Quota exhaustion and any other provider error stay a hard miss.
    """
    if not isinstance(exc, UWRateLimitError):
        return None
    message = str(exc).lower()
    if _ADMISSION_BUSY_MARKER not in message:
        return None
    if (
        "daily request limit" in message
        or "quota is exhausted" in message
        or "budget is reserved" in message
    ):
        return None
    remaining = _governor_embargo_remaining()
    if remaining is None:
        return _LEAP_ADMISSION_POLL_S
    if remaining > LEAP_ADMISSION_WAIT_S:
        return None
    return remaining


class _BudgetDeferred(Exception):
    """This name was not started because the scan wall clock was spent."""


def _scan_ticker_after_admission(
    ticker: str,
    min_gap: float,
    client: Optional[UWClient],
    *,
    quiet: bool,
    ib: Any,
    ib_timeout: Optional[float] = None,
    deadline: Optional[float] = None,
) -> Optional[ScanResult]:
    """Scan one ticker, waiting once for a short admission embargo.

    The client's own wait is 5s. A 60s Retry-After still raises
    UWRateLimitError before a row is reserved, and scan_universe counted
    that as a provider failure. One sleep until the embargo lifts, then
    one retry, fits under the 3610s curl budget when the waits overlap.
    A second busy reply still raises.
    """
    waited = False
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise _BudgetDeferred()
        try:
            return scan_ticker(
                ticker, min_gap, client, quiet=quiet, ib=ib, ib_timeout=ib_timeout
            )
        except UWRateLimitError as exc:
            if waited:
                raise
            delay = _admission_retry_delay(exc)
            if delay is None:
                raise
            waited = True
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.monotonic()))
            if delay > 0:
                print(
                    f"  {ticker}: UW admission busy; retrying in {delay:.0f}s",
                    file=sys.stderr,
                )
                time.sleep(delay)


def scan_universe(
    tickers: List[str],
    min_gap: float,
    workers: int = 16,
    failed_tickers: Optional[List[str]] = None,
    provider_failures: Optional[List[str]] = None,
    deferred_tickers: Optional[List[str]] = None,
    deadline: Optional[float] = None,
) -> List[ScanResult]:
    """Scan tickers in parallel with one shared UWClient.

    ``failed_tickers`` keeps its original meaning (anything that produced no
    ScanResult) for the payload. ``provider_failures`` is the strict subset
    that is the PROVIDER's fault (a rate limit or an exception), which is
    what decides whether the run was exhausted (R-095). Names still queued
    when ``LEAP_SCAN_BUDGET_S`` is spent go to ``deferred_tickers`` and are
    not provider failures: the caller writes the names that did finish.
    """
    workers = max(1, workers)
    quiet = workers > 1
    results: List[ScanResult] = []
    stop_at = time.monotonic() + LEAP_SCAN_BUDGET_S if deadline is None else deadline

    def _record(future, ticker: str) -> None:
        try:
            result = future.result()
        except _BudgetDeferred:
            if deferred_tickers is not None:
                deferred_tickers.append(ticker)
            return
        except CancelledError:
            if deferred_tickers is not None:
                deferred_tickers.append(ticker)
            return
        except UWRateLimitError:
            print(f"  ✗ {ticker}: rate limited, skip")
            if failed_tickers is not None:
                failed_tickers.append(ticker)
            if provider_failures is not None:
                provider_failures.append(ticker)
            return
        except Exception as exc:
            print(f"  ✗ Error scanning {ticker}: {exc}")
            if failed_tickers is not None:
                failed_tickers.append(ticker)
            if provider_failures is not None:
                provider_failures.append(ticker)
            return
        if result is not None:
            results.append(result)
        elif failed_tickers is not None:
            failed_tickers.append(ticker)

    with scan_ib_session() as ib:
        # A preset spans many account minute windows. The interactive 5s
        # deadline otherwise turns a transient shared 429 embargo into hundreds
        # of skipped tickers. Daily/provider caps still refuse before HTTP.
        with UWClient(admission_timeout=120) as uw:
            def _run(ticker: str) -> Optional[ScanResult]:
                if time.monotonic() >= stop_at:
                    raise _BudgetDeferred()
                return _scan_ticker_after_admission(
                    ticker,
                    min_gap,
                    uw,
                    quiet=quiet,
                    ib=ib,
                    ib_timeout=LEAP_IB_HISTORY_TIMEOUT_S,
                    deadline=stop_at,
                )

            pool = ThreadPoolExecutor(max_workers=workers)
            pending: Dict[Any, str] = {}
            try:
                pending = {
                    pool.submit(_run, ticker): ticker for ticker in tickers
                }
                while pending:
                    remaining = stop_at - time.monotonic()
                    if remaining <= 0:
                        break
                    finished, _still = wait(
                        set(pending),
                        timeout=remaining,
                        return_when=FIRST_COMPLETED,
                    )
                    if not finished:
                        break
                    for future in finished:
                        _record(future, pending.pop(future))
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
            if pending:
                for future, ticker in pending.items():
                    _record(future, ticker)
                deferred_n = len(deferred_tickers or [])
                if deferred_n:
                    print(
                        f"  LEAP scan budget spent ({len(results)}/{len(tickers)} "
                        f"finished, {deferred_n} deferred)",
                        file=sys.stderr,
                        flush=True,
                    )
    return results


def generate_report(results: List[ScanResult], min_gap: float) -> str:
    """Generate HTML report."""
    
    mispriced = [r for r in results if r.is_mispriced]
    
    html = f'''<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>LEAP IV Mispricing Scan | {datetime.now().strftime("%Y-%m-%d")}</title>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
  <style>
    :root {{ --bg: #050505; --panel: #0A0A0A; --border: #1C1C1C; --text: #F0F0F0; --muted: #666; --green: #22C55E; --red: #EF4444; }}
    [data-theme="light"] {{ --bg: #F5F5F5; --panel: #FFF; --border: #D9D9D9; --text: #0A0A0A; --muted: #6B6B6B; }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: var(--bg); color: var(--text); font-family: 'JetBrains Mono', monospace; font-size: 12px; padding: 20px; }}
    h1 {{ font-size: 14px; margin-bottom: 20px; text-transform: uppercase; letter-spacing: 0.1em; }}
    .summary {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 1px; background: var(--border); margin-bottom: 20px; }}
    .summary-card {{ background: var(--panel); padding: 16px; }}
    .summary-label {{ font-size: 10px; color: var(--muted); text-transform: uppercase; margin-bottom: 8px; }}
    .summary-value {{ font-size: 24px; font-weight: 700; }}
    .section {{ background: var(--panel); border: 1px solid var(--border); margin-bottom: 20px; }}
    .section-header {{ padding: 12px 16px; border-bottom: 1px solid var(--border); font-size: 11px; text-transform: uppercase; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ padding: 10px 16px; text-align: left; border-bottom: 1px solid var(--border); }}
    th {{ font-size: 10px; color: var(--muted); text-transform: uppercase; }}
    .right {{ text-align: right; }}
    .green {{ color: var(--green); }}
    .red {{ color: var(--red); }}
    .pill {{ display: inline-block; padding: 2px 6px; border: 1px solid; font-size: 10px; }}
    .pill.green {{ border-color: var(--green); color: var(--green); }}
    .pill.red {{ border-color: var(--red); color: var(--red); }}
    .toggle {{ position: fixed; top: 20px; right: 20px; background: var(--panel); border: 1px solid var(--border); color: var(--text); padding: 8px 12px; cursor: pointer; }}
  </style>
</head>
<body>
  <button class="toggle" onclick="document.documentElement.dataset.theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'">◐</button>
  
  <h1>LEAP IV Mispricing Scanner</h1>
  
  <div class="summary">
    <div class="summary-card">
      <div class="summary-label">Tickers Scanned</div>
      <div class="summary-value">{len(results)}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">LEAP Contracts</div>
      <div class="summary-value">{sum(len(r.leaps) for r in results)}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">Mispriced (Gap ≥{min_gap}%)</div>
      <div class="summary-value green">{len(mispriced)}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">Best Gap</div>
      <div class="summary-value">{max((r.best_gap for r in results), default=0):.1f}%</div>
    </div>
  </div>
'''
    
    if mispriced:
        html += '''
  <div class="section">
    <div class="section-header">🔥 Mispriced Opportunities</div>
    <table>
      <tr>
        <th>Ticker</th>
        <th class="right">Price</th>
        <th class="right">HV20</th>
        <th class="right">HV60</th>
        <th class="right">Avg LEAP IV</th>
        <th class="right">Gap</th>
        <th class="right">IV Rank</th>
      </tr>
'''
        for r in sorted(mispriced, key=lambda x: x.best_gap, reverse=True):
            avg_leap_iv = sum(l.iv for l in r.leaps) / len(r.leaps) if r.leaps else 0
            html += f'''
      <tr>
        <td><strong>{r.ticker}</strong></td>
        <td class="right">${r.vol_data.price:.2f}</td>
        <td class="right">{r.vol_data.hv_20:.1f}%</td>
        <td class="right">{r.vol_data.hv_60:.1f}%</td>
        <td class="right">{avg_leap_iv:.1f}%</td>
        <td class="right green">+{r.best_gap:.1f}%</td>
        <td class="right">{r.iv_rank:.1f}</td>
      </tr>
'''
        html += '''
    </table>
  </div>
'''
    
    # All tickers summary
    html += '''
  <div class="section">
    <div class="section-header">All Tickers</div>
    <table>
      <tr>
        <th>Ticker</th>
        <th class="right">Price</th>
        <th class="right">HV20</th>
        <th class="right">HV60</th>
        <th class="right">HV252</th>
        <th class="right">Current IV</th>
        <th class="right">IV Rank</th>
        <th class="right">LEAPs</th>
        <th class="right">Status</th>
      </tr>
'''
    for r in results:
        status = '<span class="pill green">MISPRICED</span>' if r.is_mispriced else '<span class="pill">OK</span>'
        html += f'''
      <tr>
        <td><strong>{r.ticker}</strong></td>
        <td class="right">${r.vol_data.price:.2f}</td>
        <td class="right">{r.vol_data.hv_20:.1f}%</td>
        <td class="right">{r.vol_data.hv_60:.1f}%</td>
        <td class="right">{r.vol_data.hv_252:.1f}%</td>
        <td class="right">{r.current_iv:.1f}%</td>
        <td class="right">{r.iv_rank:.1f}</td>
        <td class="right">{len(r.leaps)}</td>
        <td class="right">{status}</td>
      </tr>
'''
    
    html += f'''
    </table>
  </div>
  
  <div class="section">
    <div class="section-header" style="color: var(--muted)">
      Generated {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} | Data: Unusual Whales (HV, IV) · Yahoo Finance (LAST RESORT fallback)
    </div>
  </div>
</body>
</html>
'''
    return html


def resolve_explicit_tickers(positional, ticker_list):
    """Merge positional tickers with a --tickers comma list into one deduped list."""
    combined = ",".join(list(positional or []) + [ticker_list or ""])
    return parse_ticker_list(combined)


def resolve_scan_inputs(explicit_tickers=None, preset=None):
    """Return (tickers, universe). Explicit tickers win over --preset."""
    explicit = [str(t).upper().strip() for t in (explicit_tickers or []) if str(t).strip()]
    if explicit:
        seen = set()
        out = []
        for ticker in explicit:
            if ticker not in seen:
                seen.add(ticker)
                out.append(ticker)
        return out, "explicit"
    if not preset:
        return [], ""
    universe = f"preset:{preset}"
    if preset in PRESETS:
        return list(PRESETS[preset]), universe
    from utils.presets import load_preset
    return list(load_preset(preset).tickers), universe


def load_prior_scan(cache_path: Path, universe: str) -> Optional[dict]:
    """The last run's payload when it scanned this same preset universe.

    Explicit ticker scans never rotate: their universe is whatever was typed.
    """
    if not universe.startswith("preset:"):
        return None
    try:
        prior = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(prior, dict) or prior.get("universe") != universe:
        return None
    return prior


def rotate_deferred_first(tickers: List[str], prior: Optional[dict]) -> List[str]:
    """Queue the names the last run deferred ahead of the rest.

    The pool submits in list order, so a budget stop always defers the
    tail of the preset. Without this the same tail is never rescanned.
    """
    if not prior:
        return list(tickers)
    wanted = set(tickers)
    first = [t for t in (prior.get("deferred_tickers") or []) if t in wanted]
    head = set(first)
    return first + [t for t in tickers if t not in head]


def carry_forward_rows(
    prior: Optional[dict], deferred: List[str]
) -> tuple[List[dict], List[str]]:
    """Last run's FRESH rows for names deferred now, and the names left uncovered.

    A row the last run itself carried is two runs old and is not carried
    again: that name is uncovered, and the run stays an error (R-744).
    A name the last run scanned fresh and found no LEAP for has no row to
    carry and is covered: the dashboard shows nothing for it either way.
    """
    rows_by_ticker: Dict[str, dict] = {}
    scan_time = ""
    if prior:
        scan_time = str(prior.get("scan_time") or "")
        for row in prior.get("results") or []:
            if isinstance(row, dict) and row.get("ticker") and "carried_from" not in row:
                rows_by_ticker[row["ticker"]] = row
    known_empty = _prior_fresh_empty_tickers(prior)
    carried: List[dict] = []
    uncovered: List[str] = []
    for ticker in deferred:
        if not scan_time:
            uncovered.append(ticker)
            continue
        row = rows_by_ticker.get(ticker)
        if row is not None:
            carried.append({**row, "carried_from": scan_time})
        elif ticker not in known_empty:
            uncovered.append(ticker)
    return carried, uncovered


def _prior_fresh_empty_tickers(prior: Optional[dict]) -> set:
    """Names the last run scanned to completion and found nothing to show."""
    if not prior:
        return set()
    unresolved = set(prior.get("provider_failures") or []) | set(
        prior.get("deferred_tickers") or []
    )
    return set(prior.get("failed_tickers") or []) - unresolved


def best_leap_payload(leap: Optional[LeapOption], hv_20: float) -> Optional[dict]:
    """Serialize the headline contract for the dashboard's order deep-link."""
    if leap is None:
        return None
    return {
        "symbol": leap.symbol,
        "expiry": leap.expiry,
        "strike": leap.strike,
        "right": leap.right,
        "iv": leap.iv,
        "delta": round(leap.delta_approx, 2),
        "gap": round(hv_20 - leap.iv, 1),
        "oi": leap.oi,
        "volume": leap.volume,
    }


def build_json_payload(results, min_gap, universe, requested_tickers):
    """Build the data/leap.json envelope, stamped with the scanned universe."""
    return {
        "scan_time": datetime.now().isoformat(),
        "min_gap": min_gap,
        "universe": universe,
        "requested_tickers": list(requested_tickers or []),
        "results": [
            {
                "ticker": r.ticker,
                "price": r.vol_data.price,
                "hv_20": r.vol_data.hv_20,
                "hv_60": r.vol_data.hv_60,
                "hv_252": r.vol_data.hv_252,
                "current_iv": r.current_iv,
                "iv_rank": r.iv_rank,
                "leap_count": len(r.leaps),
                "best_gap": r.best_gap,
                "is_mispriced": r.is_mispriced,
                "best_leap": best_leap_payload(r.best_leap, r.vol_data.hv_20),
            }
            for r in results
        ],
    }


def refuse_budget_blocked_scan(universe: str) -> None:
    """Refuse a universe scan under the UW daily budget brake (theta precedent).

    Writes the distinguishable service_health row and leaves data/leap.json
    untouched so the dashboard keeps the last good scan.
    """
    print(f"UW daily budget block; skipping universe scan ({universe})", file=sys.stderr)
    record_scan_degraded(
        "leap-scan",
        SCAN_STATUS_BUDGET_BLOCKED,
        f"UW daily budget block; universe scan skipped ({universe})",
        next_attempt_at=next_quota_reset_iso(),
    )


def main():
    parser = argparse.ArgumentParser(
        description="LEAP IV Mispricing Scanner (UW primary, Yahoo LAST RESORT)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument("tickers", nargs="*", help="Tickers to scan")
    parser.add_argument(
        "--tickers",
        dest="ticker_list",
        help="Comma-separated tickers to scan; overrides --preset",
    )
    parser.add_argument("--preset", help="Use preset ticker group (built-in or from data/presets/)")
    parser.add_argument("--min-gap", type=float, default=MIN_IV_GAP, help=f"Min HV-IV gap (default: {MIN_IV_GAP})")
    parser.add_argument("--output", default="reports/leap-scan-uw.html", help="Output file")
    parser.add_argument("--json", action="store_true", help="Also output JSON")
    parser.add_argument("--list-presets", action="store_true", help="List all available presets")
    parser.add_argument("--workers", type=int, default=16, help="Parallel worker threads (default 16)")
    
    args = parser.parse_args()

    # List presets mode
    if args.list_presets:
        print("\n=== BUILT-IN PRESETS ===\n")
        for name in sorted(PRESETS.keys()):
            print(f"  {name:20s}  {len(PRESETS[name]):>4d} tickers")
        print("\n=== FILE PRESETS (data/presets/) ===\n")
        try:
            from utils.presets import list_presets
            for name, desc, count in list_presets():
                print(f"  {name:50s}  {count:>4d} tickers  {desc[:60]}")
        except ImportError:
            print("  (preset loader not available)")
        sys.exit(0)
    
    explicit_tickers = resolve_explicit_tickers(args.tickers, args.ticker_list)
    if not explicit_tickers and not args.preset:
        parser.print_help()
        print("\n⚠ Specify tickers or use --preset")
        sys.exit(1)
    try:
        tickers, universe = resolve_scan_inputs(explicit_tickers, args.preset)
    except (FileNotFoundError, ImportError, ValueError):
        print(f"\n❌ Preset '{args.preset}' not found.")
        print(f"   Built-in: {', '.join(sorted(PRESETS.keys()))}")
        print(f"   Use --list-presets to see all available")
        sys.exit(1)
    if not explicit_tickers and args.preset and args.preset not in PRESETS:
        print(f"📂 Loaded preset: {args.preset} ({len(tickers)} tickers)")
    if not explicit_tickers and should_block_universe_scan():
        refuse_budget_blocked_scan(universe)
        return 0
    
    print(f"\n{'='*60}")
    print("LEAP IV MISPRICING SCANNER")
    print(f"{'='*60}")
    if len(tickers) > 20:
        print(f"Tickers: {len(tickers)}  Universe: {universe}")
    else:
        print(f"Tickers: {', '.join(tickers)}")
    print(f"Min Gap: {args.min_gap}%")
    print(f"Workers: {max(1, args.workers)}")
    print(f"Data: Unusual Whales (HV, IV) · Yahoo Finance (LAST RESORT fallback)")
    
    failed_tickers = []
    provider_failures: List[str] = []
    deferred_tickers: List[str] = []
    prior_scan = load_prior_scan(DASHBOARD_CACHE_PATH, universe) if args.json else None
    results = scan_universe(
        rotate_deferred_first(tickers, prior_scan),
        args.min_gap,
        workers=args.workers,
        failed_tickers=failed_tickers,
        provider_failures=provider_failures,
        deferred_tickers=deferred_tickers,
    )
    exhausted = scan_is_exhausted(len(results), len(provider_failures))
    # A wall-clock stop is not a provider wipeout (those names never ran),
    # but it is still an incomplete universe. Heartbeating ok here is the
    # R-095 green banner: the dashboard serves whatever did finish as the
    # daily scan (REL-333 / R-744).
    budget_spent = bool(deferred_tickers)
    # Rotation makes a budget stop a designed partial: a deferred name
    # scanned fresh by the last run keeps that row (stamped carried_from)
    # and goes first next run. Only names nothing covers are the R-744 hole.
    carried_rows, uncovered = carry_forward_rows(prior_scan, deferred_tickers)

    # Summary
    print(f"\n{'='*60}")
    print("SCAN COMPLETE")
    print(f"{'='*60}")
    
    mispriced = [r for r in results if r.is_mispriced]
    print(f"Scanned: {len(results)}")
    print(f"Mispriced: {len(mispriced)}")
    
    if mispriced:
        print("\n🔥 TOP OPPORTUNITIES:")
        for r in sorted(mispriced, key=lambda x: x.best_gap, reverse=True)[:5]:
            print(f"   {r.ticker}: HV20={r.vol_data.hv_20:.1f}% vs LEAP IV gap +{r.best_gap:.1f}%")
    
    if not results:
        print(
            "✗ No ticker produced a valid provider result; preserving the last good cache",
            file=sys.stderr,
        )
        return 1

    output_path = Path(args.output)
    json_data = None
    if args.json:
        json_data = build_json_payload(results, args.min_gap, universe, tickers)
        json_data["results"].extend(carried_rows)
        json_data["failed_tickers"] = failed_tickers
        json_data["provider_failures"] = provider_failures
        json_data["status"] = "degraded" if (exhausted or uncovered) else "ok"
        if deferred_tickers:
            json_data["scan_budget_spent"] = True
            json_data["deferred_tickers"] = deferred_tickers
            json_data["carried_tickers"] = [row["ticker"] for row in carried_rows]

        # Canonical path first. The radon-api image ships /home/radon/radon as
        # root-owned with no reports/ dir; mkdir(reports) raised PermissionError
        # and aborted before this write (P1 2026-09-14). data/ is the writable
        # bind mount; GARCH already skips HTML on --json for the same reason.
        cache_path = DASHBOARD_CACHE_PATH
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        # atomic_save, not write_text: this file is CANONICAL (no table
        # behind it), so a SIGTERM or a full disk mid-write truncates the only
        # copy and the route serves a JSONDecodeError with nothing to fall
        # back to. bpi_scan.py already writes its mirror this way. R-260.
        atomic_save(str(cache_path), json_data)
        print(f"✓ Dashboard cache saved to {cache_path}")
        # No leap table in Turso — the file cache is canonical; the
        # service_health row lets the banner spot a stale scheduled scan.
        # R-095: an exhausted run must not heartbeat ok. `data/leap.json`
        # still carries whatever did resolve, but the row says error so the
        # banner and the watchdog see a 2-name LEAP tab for what it is.
        # REL-333 / R-744: a budget stop is the same lie with a different
        # cause. The partial file stays (the kill used to lose it); the row
        # does not say ok.
        if exhausted:
            health_error = {
                "message": (
                    f"leap-scan exhausted: {len(provider_failures)} provider "
                    f"failures vs {len(results)} results "
                    f"(cap {MAX_PROVIDER_FAILURE_RATIO:.0%})"
                ),
                "class": "provider_exhausted",
            }
        elif uncovered:
            health_error = {
                "message": (
                    f"leap-scan budget spent: {len(deferred_tickers)} names "
                    f"deferred, {len(uncovered)} uncovered by the last run, "
                    f"vs {len(results)} results"
                ),
                "class": "scan_budget_spent",
            }
        else:
            health_error = None
        mirror_scan_snapshot("leap-scan", json_data, health_error=health_error)

    # HTML (+ optional sidecar JSON under --output) is best-effort. An
    # unwritable reports/ must not fail the oneshot after the cache is warm.
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(generate_report(results, args.min_gap))
        print(f"\n✓ Report saved to {output_path}")
        if json_data is not None:
            json_path = output_path.with_suffix(".json")
            json_path.write_text(json.dumps(json_data, indent=2))
            print(f"✓ JSON saved to {json_path}")
    except OSError as exc:
        print(f"⚠ Report not saved ({output_path}): {exc}", file=sys.stderr)

    if exhausted:
        print(
            f"✗ leap-scan exhausted: {len(provider_failures)} provider failures "
            f"vs {len(results)} results",
            file=sys.stderr,
        )
        return 1
    if uncovered:
        print(
            f"✗ leap-scan budget spent: {len(deferred_tickers)} names deferred, "
            f"{len(uncovered)} uncovered by the last run, vs {len(results)} results",
            file=sys.stderr,
        )
        return 1
    if budget_spent:
        print(
            f"leap-scan budget spent: {len(deferred_tickers)} names deferred, "
            "carried from the last run and queued first next run",
            file=sys.stderr,
        )

    # Names without LEAPs are expected on a largecaps universe. A nonempty
    # failed_tickers list is recorded in the payload; only zero valid results
    # or a provider wipeout fail the oneshot (P1 2026-08-20, R-095).
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
