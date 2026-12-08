"""A flat gap must not pin the previous lot's basis, and stock basis is measured.

ANTQ 2026-12-07: flat at 10:15 PT, rebought 15,000 @ $10.20 at 16:25 PT.
IB avgCost printed 3.0607 on the first snapshot after the reopen, then
10.2024. Carry treated the same size as a partial close and pinned 3.0607,
because the flat sat in earlier snapshots and the journal lookup ignored STK.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ib_sync  # noqa: E402
from clients.journal_basis import compute_open_basis_and_net_qty_for_tickers  # noqa: E402

IB_BAD = 3.060721672
IB_NOW = 10.20240555
SHARES = 15000


def _stock(contracts, ib_avg, *, ticker="ANTQ", direction="LONG", basis_source="ib", structure=None):
    ec = round(ib_avg * contracts, 2)
    sign = -1 if direction == "SHORT" else 1
    signed = contracts if direction == "LONG" else -contracts
    return {
        "ticker": ticker,
        "structure": structure if structure is not None else f"Stock ({float(signed)} shares)",
        "expiry": "N/A",
        "structure_type": "Stock",
        "risk_profile": "equity",
        "contracts": contracts,
        "direction": direction,
        "entry_cost": sign * ec,
        "market_value": sign * 150000.0,
        "legs": [{
            "direction": direction,
            "contracts": contracts,
            "type": "Stock",
            "strike": 0,
            "avg_cost": ib_avg,
            "ib_avg_cost": ib_avg,
            "entry_cost": ec,
            "basis_source": basis_source,
            "market_value": 150000.0,
        }],
    }


def _held(contracts, per_unit, when, *, ticker="ANTQ", direction="LONG"):
    signed = contracts if direction == "LONG" else -contracts
    ec = round(per_unit * contracts, 2)
    sign = -1 if direction == "SHORT" else 1
    return {
        "last_sync": when,
        "positions": [{
            "ticker": ticker,
            "structure": f"Stock ({float(signed)} shares)",
            "expiry": "N/A",
            "contracts": contracts,
            "direction": direction,
            "entry_cost": sign * ec,
            "entry_date": "2026-12-01",
        }],
    }


def _absent(when, ticker="ANTQ"):
    """A snapshot that still holds something else, just not `ticker`."""
    return {
        "last_sync": when,
        "positions": [{
            "ticker": "MSFT" if ticker != "MSFT" else "AAPL",
            "structure": "Stock (10.0 shares)",
            "expiry": "N/A",
            "contracts": 10,
            "direction": "LONG",
            "entry_cost": 1000.0,
            "entry_date": "2026-01-01",
        }],
    }


def _convert(monkeypatch, history, collapsed, fills=None):
    monkeypatch.setattr(ib_sync, "read_recent_portfolio_snapshots", lambda _limit=32: history)
    monkeypatch.setattr(ib_sync, "read_journal_entry_date_maps", lambda: ({}, {}))
    out = ib_sync.convert_to_portfolio_format(
        {"NetLiquidation": 250000}, [collapsed], session_fills=fills
    )
    return out["positions"][0]


def _fill(side, shares, hour, minute, *, symbol="ANTQ"):
    return SimpleNamespace(
        contract=SimpleNamespace(symbol=symbol, secType="STK", multiplier="1"),
        execution=SimpleNamespace(
            side=side,
            shares=shares,
            price=10.20,
            time=datetime(2026, 12, 7, hour, minute, tzinfo=timezone.utc),
        ),
    )


def test_flat_gap_across_snapshots_follows_the_new_ib_avg_cost(monkeypatch):
    """Close, absent for several snapshots, reopen, then IB avgCost updates."""
    history = [
        _held(400, 5.0, "2026-12-07T16:26:00+00:00"),
        _absent("2026-12-07T16:00:00+00:00"),
        _absent("2026-12-07T15:00:00+00:00"),
        _absent("2026-12-07T14:00:00+00:00"),
        _held(200, 9.0, "2026-12-07T13:00:00+00:00"),
    ]
    pos = _convert(monkeypatch, history, _stock(400, 8.0))
    assert pos["legs"][0]["avg_cost"] == 8.0
    assert pos["legs"][0]["basis_source"] == "ib"


def test_antq_bad_print_then_corrected_avg_cost_publishes_the_correction(monkeypatch):
    history = [
        _held(SHARES, IB_BAD, "2026-12-08T00:26:00+00:00"),
        _absent("2026-12-07T23:00:00+00:00"),
        _absent("2026-12-07T20:00:00+00:00"),
        _absent("2026-12-07T18:15:00+00:00"),
        _held(8000, 9.5, "2026-12-07T18:00:00+00:00"),
    ]
    pos = _convert(monkeypatch, history, _stock(SHARES, IB_NOW))
    assert pos["legs"][0]["avg_cost"] == pytest.approx(IB_NOW)
    assert pos["legs"][0]["basis_source"] == "ib"
    assert pos["entry_cost"] == pytest.approx(round(IB_NOW * SHARES, 2))


def test_partial_close_without_a_flat_gap_still_carries(monkeypatch):
    """Absence only before the lot was opened is not a reopen."""
    history = [
        _held(1000, 1134.97, "2026-11-03T15:00:00+00:00", ticker="MU", direction="SHORT"),
        _held(1000, 1134.97, "2026-11-03T14:30:00+00:00", ticker="MU", direction="SHORT"),
        _held(1500, 1134.97, "2026-11-03T14:00:00+00:00", ticker="MU", direction="SHORT"),
        _absent("2026-11-03T13:00:00+00:00", ticker="MU"),
    ]
    pos = _convert(
        monkeypatch,
        history,
        _stock(500, 1093.479, ticker="MU", direction="SHORT", structure="Stock"),
    )
    assert abs(pos["legs"][0]["avg_cost"] - 1134.97) < 0.01
    assert pos["legs"][0]["basis_source"] == "carried_forward"


def test_fills_before_the_previous_snapshot_still_count_as_a_reopen(monkeypatch):
    """The previous snapshot already shows the new lot; the flat was earlier."""
    history = [_held(SHARES, IB_BAD, "2026-12-08T00:26:00+00:00")]
    fills = [
        _fill("SLD", 8000, 18, 15),
        _fill("BOT", 6400, 0, 25),
        _fill("BOT", 8600, 0, 26),
    ]
    fills[0].execution.time = datetime(2026, 12, 7, 18, 15, tzinfo=timezone.utc)
    fills[1].execution.time = datetime(2026, 12, 8, 0, 25, tzinfo=timezone.utc)
    fills[2].execution.time = datetime(2026, 12, 8, 0, 25, 30, tzinfo=timezone.utc)
    pos = _convert(monkeypatch, history, _stock(SHARES, IB_NOW), fills)
    assert pos["legs"][0]["avg_cost"] == pytest.approx(IB_NOW)
    assert pos["legs"][0]["basis_source"] == "ib"


def test_stock_structure_label_is_plain_stock():
    contract = SimpleNamespace(secType="STK")
    assert ib_sync.format_option_structure(contract, 15000.0) == "Stock"
    assert ib_sync.format_option_structure(contract, -1000) == "Stock"


def test_stock_label_change_keeps_the_prior_entry_date(monkeypatch):
    history = [_held(SHARES, IB_NOW, "2026-12-07T16:30:00+00:00")]
    pos = _convert(
        monkeypatch,
        history,
        _stock(SHARES, IB_NOW, structure="Stock"),
    )
    assert pos["entry_date"] == "2026-12-01"
    assert pos["structure"] == "Stock"


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeDb:
    def __init__(self, rows):
        self._rows = [
            (f"id-{index:04d}", *row, index)
            for index, row in enumerate(rows, start=1)
        ]

    def execute(self, sql, params=()):
        cursor = int(params[0])
        tickers = {str(value) for value in params[1:-1]}
        limit = int(params[-1])
        matches = []
        for row in self._rows:
            _trade_id, payload_json, _filled_at, _written_at, rowid = row
            payload = json.loads(payload_json)
            ticker = str(payload.get("ticker") or "").upper()
            if rowid > cursor and ticker in tickers:
                matches.append(row)
        return _FakeCursor(matches[:limit])


def _row(payload, filled_at):
    return (json.dumps(payload), filled_at, filled_at)


def test_stock_journal_basis_is_the_open_lot_after_a_flat():
    rows = [
        _row({
            "ticker": "ANTQ", "action": "BUY", "shares": 10000,
            "total_cost": 80000.0, "ib_exec_id": "OLD-BUY",
        }, "2026-12-01T15:00:00Z"),
        _row({
            "ticker": "ANTQ", "action": "SELL", "shares": 10000,
            "total_cost": 90000.0, "ib_exec_id": "OLD-SELL",
        }, "2026-12-07T18:15:00Z"),
        _row({
            "ticker": "ANTQ", "action": "BUY", "shares": 6400,
            "total_cost": 65295.40, "ib_exec_id": "NEW-A",
        }, "2026-12-08T00:25:00Z"),
        _row({
            "ticker": "ANTQ", "action": "BUY", "shares": 8600,
            "total_cost": 87740.68, "ib_exec_id": "NEW-B",
        }, "2026-12-08T00:25:30Z"),
    ]
    basis, net = compute_open_basis_and_net_qty_for_tickers(
        _FakeDb(rows), tickers=[], contract_keys=[], stock_tickers=["ANTQ"],
    )
    assert net["ANTQ|STK"] == pytest.approx(15000)
    assert basis["ANTQ|STK"] == pytest.approx(153036.08)


def test_fetch_positions_prefers_stock_journal_basis_and_labels_stock():
    contract = SimpleNamespace(
        symbol="ANTQ", secType="STK", strike=0, right="",
        conId=42, lastTradeDateOrContractMonth="", multiplier="", currency="USD",
    )
    position = SimpleNamespace(contract=contract, position=SHARES, avgCost=IB_BAD, account="U1")
    client = SimpleNamespace(get_positions=lambda: [position])
    lookup = ib_sync._with_net_qty(
        {"ANTQ|STK": 153036.08}, {"ANTQ|STK": float(SHARES)},
    )
    [leg] = ib_sync.fetch_positions(client, journal_basis_lookup=lookup)
    assert leg["basis_source"] == "journal"
    assert leg["avgCost"] == pytest.approx(153036.08 / SHARES)
    assert leg["entry_cost"] == pytest.approx(153036.08)
    assert leg["structure"] == "Stock"


def test_stock_session_fills_use_multiplier_one():
    fills = [_fill("BOT", 6400, 0, 25), _fill("BOT", 8600, 0, 26)]
    fills[0].execution.time = datetime(2026, 12, 8, 0, 25, tzinfo=timezone.utc)
    fills[1].execution.time = datetime(2026, 12, 8, 0, 25, 30, tzinfo=timezone.utc)
    lookup = ib_sync.build_fill_basis(fills)
    entry, avg = ib_sync._session_fill_cover(lookup["ANTQ|STK"], SHARES)
    assert avg == pytest.approx(10.20)
    assert entry == pytest.approx(SHARES * 10.20)
