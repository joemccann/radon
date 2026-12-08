"""Session-fill basis includes the commission IB folds into avgCost.

A buy's lot cost is qty * price * multiplier + commission. A short's
avgCost is the sale minus the fee, because IB unrealized P&L is
(mark - avgCost) * signed position: a fee must show as a loss when the
mark is still the fill price. A missing or unset commission is zero.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ib_sync  # noqa: E402

UNSET = 1.7976931348623157e308


def _fill(*, sec_type, side, shares, price, commission, multiplier, symbol="ANTQ",
          strike=0, right="", expiry=""):
    contract = SimpleNamespace(
        symbol=symbol,
        secType=sec_type,
        multiplier=multiplier,
        strike=strike,
        right=right,
        lastTradeDateOrContractMonth=expiry,
    )
    execution = SimpleNamespace(
        side=side,
        shares=shares,
        price=price,
        time=datetime(2026, 12, 7, 16, 25, tzinfo=timezone.utc),
    )
    report = None if commission is None else SimpleNamespace(commission=commission)
    return SimpleNamespace(contract=contract, execution=execution, commissionReport=report)


def _avg(fills, position):
    basis = ib_sync.build_fill_basis(fills)
    key = next(iter(basis))
    cover = ib_sync._session_fill_cover(basis[key], position)
    assert cover is not None
    return cover[1]


def test_stock_buy_commission_matches_ib_avg_cost():
    shares = 15000
    price = 10.20
    commission = 36.08
    avg = _avg([
        _fill(sec_type="STK", side="BOT", shares=shares, price=price,
              commission=commission, multiplier="1"),
    ], shares)
    assert avg == pytest.approx((shares * price + commission) / shares)
    assert avg == pytest.approx(10.202405333, abs=1e-9)


def test_option_buy_commission_uses_the_contract_multiplier():
    contracts = 4
    price = 2.50
    commission = 1.20
    multiplier = 100.0
    avg = _avg([
        _fill(sec_type="OPT", side="BOT", shares=contracts, price=price,
              commission=commission, multiplier="100", symbol="META",
              strike=575.0, right="C", expiry="20260828"),
    ], contracts)
    assert avg == pytest.approx(
        (contracts * price * multiplier + commission) / contracts
    )


def test_missing_commission_leaves_the_fill_price():
    bare = _fill(sec_type="STK", side="BOT", shares=100, price=10.0,
                 commission=None, multiplier="1")
    unset = _fill(sec_type="STK", side="BOT", shares=100, price=10.0,
                  commission=UNSET, multiplier="1")
    assert _avg([bare], 100) == pytest.approx(10.0)
    assert _avg([unset], 100) == pytest.approx(10.0)


def test_multi_fill_average_weights_each_lot_commission():
    fills = [
        _fill(sec_type="STK", side="BOT", shares=100, price=10.0,
              commission=1.0, multiplier="1"),
        _fill(sec_type="STK", side="BOT", shares=300, price=12.0,
              commission=2.0, multiplier="1"),
    ]
    fills[1].execution.time = datetime(2026, 12, 7, 16, 26, tzinfo=timezone.utc)
    expected = (100 * 10.0 + 1.0 + 300 * 12.0 + 2.0) / 400
    assert _avg(fills, 400) == pytest.approx(expected)


def test_short_sale_commission_lowers_avg_cost():
    avg = _avg([
        _fill(sec_type="STK", side="SLD", shares=100, price=50.0,
              commission=1.0, multiplier="1"),
    ], -100)
    assert avg == pytest.approx(50.0 - 1.0 / 100)
