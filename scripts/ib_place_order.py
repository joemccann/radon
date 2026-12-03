#!/usr/bin/env python3
"""
IB Order Placement — JSON-in / JSON-out for web API.

Places a limit order via IB, waits briefly for acknowledgement, returns JSON.
Does NOT monitor fills or log trades (web layer handles that).

Usage:
  python3 scripts/ib_place_order.py --json '{"type":"stock","symbol":"AAPL","action":"BUY","quantity":100,"limitPrice":214.50,"tif":"DAY"}'
  python3 scripts/ib_place_order.py --json '{"type":"option","symbol":"GOOG","action":"BUY","quantity":10,"limitPrice":9.00,"tif":"GTC","expiry":"20260417","strike":315,"right":"C"}'
"""

import asyncio
import contextlib
import json
import math
import sys
import time
import uuid
from pathlib import Path

try:
    from ib_insync import Stock, Option, Future, Contract, ComboLeg, LimitOrder, MarketOrder, StopOrder, StopLimitOrder, TagValue, util
except ImportError:
    print(json.dumps({"status": "error", "message": "ib_insync not installed"}))
    sys.exit(1)

# Add project root + scripts dir to path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from clients.ib_client import IBClient, CLIENT_IDS, DEFAULT_HOST, DEFAULT_GATEWAY_PORT
from clients.ib_timing import PhaseTimer
from credential_redaction import scrub_credential_text
from utils import ib_order_status

CLIENT_ID = CLIENT_IDS.get("ib_place_order", 26)
PORT = DEFAULT_GATEWAY_PORT

# These callbacks do not by themselves establish rejection. 399 is a generic
# order message (including held-until-open notices), not only an after-hours
# warning. Retain order-scoped warning evidence while continuing the ACK wait.
ORDER_WARNING_CODES = frozenset({399, 2109})
NON_BLOCKING_IB_CODES = frozenset({2104, 2106, 2108, 2158, 10358}) | ORDER_WARNING_CODES

# Grace-wait constants for SPX-01: async 201-class errors arrive after the
# confirm-poll loop breaks on a terminal-failed state.
_GRACE_WAIT_POLLS = 5
_GRACE_WAIT_INTERVAL = 0.3   # seconds per poll; total grace budget ≈ 1.5s


def _trade_perm_id(trade) -> int:
    """Read broker identity from either acknowledgement callback.

    ib_insync's openOrder updates Order.permId, while orderStatus updates
    OrderStatus.permId. Either callback can arrive first.
    """
    for source in (trade.order, trade.orderStatus):
        perm_id = getattr(source, "permId", 0)
        if isinstance(perm_id, int) and perm_id != 0:
            return perm_id
    return 0


def _grace_wait_for_ib_error(client, ib_errors: list, trade) -> tuple:
    """Poll the error buffer for up to ~1.5s waiting for an async IB error.

    Returns (ib_error_code, ib_error_text) if found, else (None, None).

    Three-step fallback:
      1. ib_errors buffer already has an entry (arrived before/during poll)
      2. Poll the buffer at 300 ms intervals for up to 1.5s
      3. Scan trade.log for the latest TradeLogEntry with errorCode != 0
    """
    if ib_errors:
        code, text = ib_errors[0]
        return code, text

    for _ in range(_GRACE_WAIT_POLLS):
        client.sleep(_GRACE_WAIT_INTERVAL)
        if ib_errors:
            code, text = ib_errors[0]
            return code, text

    latest_log_entry = _extract_error_from_trade_log(trade)
    if latest_log_entry is not None:
        return latest_log_entry

    return None, None


def _extract_error_from_trade_log(trade):
    """Scan trade.log for the most recent entry with a non-zero errorCode.

    Returns (errorCode, message) or None if none found.
    """
    entries = getattr(trade, "log", None) or []
    for entry in reversed(entries):
        code = getattr(entry, "errorCode", 0)
        if code and code != 0:
            return code, getattr(entry, "message", "")
    return None


def _build_terminal_error(status: str, order_id: int, perm_id: int,
                          ib_error_code, ib_error_text,
                          filled: float = 0.0, avg_fill_price: float = 0.0) -> dict:
    """Build the error return dict for a terminal-failed order.

    If an IB reason was captured (from the error buffer or trade.log), include
    it as structured fields and embed it in the human-readable message.
    When no reason arrived, fall back to a clean message naming the status.

    A nonzero `filled` means IB executed part of the order before the
    terminal state landed (e.g. partial-fill-then-Cancelled) — surfaced as
    `filled`/`avg_fill_price` and in the message so the UI doesn't report a
    partially-executed order as a clean no-op.
    """
    fill_suffix = (
        f" — {int(filled)} filled @ ${avg_fill_price:.2f} before {status.lower()}"
        if filled else ""
    )

    if ib_error_code is not None:
        result = {
            "status": "error",
            "message": f"Order {status} — IB error {ib_error_code}: {ib_error_text}{fill_suffix}",
            "orderId": order_id,
            "permId": perm_id,
            "initialStatus": status,
            "ib_error_code": ib_error_code,
            "ib_error_text": ib_error_text,
        }
    else:
        result = {
            "status": "error",
            "message": f"Order {status} (no IB reason received){fill_suffix}",
            "orderId": order_id,
            "permId": perm_id,
            "initialStatus": status,
        }

    if filled:
        result["filled"] = int(filled)
        result["avg_fill_price"] = avg_fill_price

    return result


# IB reports OrderState margins as strings; an unset / withheld field is '' or
# the double-max sentinel. Either must become None so the UI shows "unavailable"
# rather than 0 or a 1.79e308 garbage number.
_MARGIN_SENTINEL = 1.7976931348623157e+308


def _margin(value) -> "float | None":
    """Coerce an IB OrderState margin field to a float, or None when unset."""
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if abs(parsed) >= _MARGIN_SENTINEL:
        return None
    return parsed


def _fill_value(value) -> float:
    """Coerce an IB OrderStatus numeric field (filled/remaining/avgFillPrice)
    to a float, defaulting to 0.0 when unset or non-numeric."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _whatif_result(state) -> dict:
    """Shape an IB ``OrderState`` into the what-if margin JSON contract.

    Prefers IB's reported ``initMarginChange`` (the requirement delta); falls
    back to ``initMarginAfter - initMarginBefore`` only when the change field
    is withheld.
    """
    init_change = _margin(getattr(state, "initMarginChange", None))
    if init_change is None:
        before = _margin(getattr(state, "initMarginBefore", None))
        after = _margin(getattr(state, "initMarginAfter", None))
        if before is not None and after is not None:
            init_change = after - before
    return {
        "status": "ok",
        "whatIf": True,
        "initMargin": init_change,
        "maintMargin": _margin(getattr(state, "maintMarginChange", None)),
        "equityWithLoanChange": _margin(getattr(state, "equityWithLoanChange", None)),
        "commission": _margin(getattr(state, "commission", None)),
        "commissionCurrency": getattr(state, "commissionCurrency", None) or None,
        "warning": (getattr(state, "warningText", None) or None),
        "source": "ib",
    }


def _contract_identity_mismatch(params: dict, contract, expected_sec_type: str) -> str | None:
    """Bind a caller-supplied conId to every reviewed instrument attribute."""
    expected_symbol = str(params.get("symbol") or "").upper()
    actual_symbol = str(getattr(contract, "symbol", "") or "").upper()
    actual_sec_type = str(getattr(contract, "secType", "") or "").upper()
    if actual_symbol != expected_symbol:
        return f"symbol {actual_symbol or '?'} does not match {expected_symbol}"
    if actual_sec_type != expected_sec_type:
        return f"secType {actual_sec_type or '?'} does not match {expected_sec_type}"

    expected_expiry = str(params.get("expiry") or "").replace("-", "")
    actual_expiry = str(getattr(contract, "lastTradeDateOrContractMonth", "") or "").split()[0]
    if expected_expiry and not actual_expiry.startswith(expected_expiry):
        return f"expiry {actual_expiry or '?'} does not match {expected_expiry}"

    expected_exchange = str(params.get("exchange") or "").upper()
    actual_exchange = str(getattr(contract, "exchange", "") or "").upper()
    if expected_exchange and actual_exchange != expected_exchange:
        return f"exchange {actual_exchange or '?'} does not match {expected_exchange}"

    if expected_sec_type == "OPT":
        expected_right = str(params.get("right") or "").upper()[:1]
        actual_right = str(getattr(contract, "right", "") or "").upper()[:1]
        if actual_right != expected_right:
            return f"right {actual_right or '?'} does not match {expected_right}"
        try:
            expected_strike = float(params.get("strike"))
            actual_strike = float(getattr(contract, "strike", "nan"))
        except (TypeError, ValueError):
            return "strike is unavailable on qualified contract"
        if abs(actual_strike - expected_strike) > 1e-8:
            return f"strike {actual_strike} does not match {expected_strike}"
    return None


def _bind_future_multiplier(params: dict, contract) -> str | None:
    """Replace the request's futures multiplier with the qualified contract's.

    DS-2026-10-23-02: ``order_notional`` priced a future with whatever
    ``multiplier`` the request body carried, so an understated one shrank the
    notional the fat-finger cap bounds by the full multiplier ratio. The
    qualified broker contract is the only trustworthy source; a request value
    that disagrees with it is refused rather than corrected silently, and a
    contract with no usable multiplier fails closed the way
    ``check_order_limits`` already does for a future it cannot price.
    """
    try:
        actual = float(getattr(contract, "multiplier", None))
    except (TypeError, ValueError):
        return "qualified future carries no usable contract multiplier"
    if not math.isfinite(actual) or actual <= 0:
        return "qualified future carries no usable contract multiplier"

    supplied = params.get("multiplier")
    if supplied is not None and supplied != "":
        try:
            requested = float(supplied)
        except (TypeError, ValueError):
            return f"multiplier {supplied!r} is not a number"
        if not math.isfinite(requested) or abs(requested - actual) > 1e-8:
            return (
                f"multiplier {supplied} does not match the qualified "
                f"contract's {actual:g}"
            )
    params["multiplier"] = actual
    return None


def _broker_close_violation(params: dict, client, contract, admitted_as_close: bool,
                            hold: contextlib.ExitStack) -> dict | None:
    """The admission refusal for a store-proven close the broker does not confirm.

    The close exemptions read the latest portfolio snapshot, which still shows
    a holding an earlier close has since sold, and the working-order book,
    which no longer shows that close once it fills. Every guard that waived
    a cap for the close runs again against the broker's live book; None when
    the order was never exempted or the broker confirms the close.

    ``admitted_as_close``: admission proved a store close. The store can move
    before transmit, so a re-read that no longer shows the close must not
    skip the broker (DS-2026-10-25-01).

    ``hold``: keeps this symbol's close-admission claim for the caller, so the
    live book read below and the transmit that follows it are one exclusive
    cross-process window (DS-2026-10-24-02 residual).
    """
    from bankroll_guard import (
        CLOSE_ADMISSION_BUSY,
        _load_latest_snapshot,
        broker_book,
        check_if_enforced_on_all_paths,
        close_admission_claim,
        is_close_out,
        read_broker_book,
    )

    if not admitted_as_close and not is_close_out(params, _load_latest_snapshot()):
        return None
    if not hold.enter_context(close_admission_claim(params.get("symbol"))):
        return dict(CLOSE_ADMISSION_BUSY)
    from kelly import kelly_config
    from kelly_guard import check_kelly_ticket
    from bankroll_guard import check_placement_limits

    with broker_book(read_broker_book(client, contract=contract)):
        violation = check_placement_limits(params) or check_if_enforced_on_all_paths(params)
        if violation is None:
            warning = check_kelly_ticket(params)
            if warning and kelly_config()["enforce_mode"] == "block":
                violation = warning
    return violation


def place_order(params: dict, _clock=time.time, what_if: bool = False) -> dict:
    """Place a limit order and return result as dict.

    _clock: zero-arg callable returning current time in seconds (injectable
    for tests; defaults to time.time preserving production behaviour).
    what_if: when True, hit IB's pre-trade risk engine via ``whatIfOrder`` for
    the real initMargin and return WITHOUT routing the order (no transmit, no
    permId, no confirm-poll). The finally still disconnects.
    """
    # DS-2026-10-24-07: every guard reads `type` case-insensitively, but the
    # contract dispatch below compared it exactly and built a Stock for
    # anything unmatched, so `COMBO` was bounded as a combo and placed as
    # stock. Canonicalize once, before any guard, and refuse the unknown.
    order_type = str(params.get("type") or "stock").strip().lower()
    if order_type not in ("stock", "option", "combo", "future"):
        return {"status": "error", "message": f"unsupported order type {params.get('type')!r}"}
    params["type"] = order_type
    from bankroll_guard import take_store_close_proven

    take_store_close_proven()

    # Kill switch (REL-004): every placement path funnels through here
    # (/orders/place subprocess) — refuse before touching IB. what_if previews are read-only and stay allowed.
    kelly_warning = None
    if not what_if:
        from trading_halt import is_trading_halted, get_halt_state

        if is_trading_halted():
            reason = get_halt_state().get("reason", "manual halt")
            return {
                "status": "error",
                "message": f"TRADING HALTED — order not placed ({reason}). "
                           f"Resume via POST /trading/resume.",
            }

        # Server-side fat-finger bounds (REL-005) — authoritative for every
        # placement path. what-if previews are
        # exempt so the risk UI can still price an over-limit order.
        from bankroll_guard import check_placement_limits

        violation = check_placement_limits(params)
        if violation:
            return {"status": "error", "message": violation["message"]}

        from kelly import kelly_config
        from kelly_guard import check_kelly_ticket

        kelly_warning = check_kelly_ticket(params)
        if kelly_warning and kelly_config()["enforce_mode"] == "block":
            return {
                "status": "error",
                "code": kelly_warning["code"],
                "message": kelly_warning["message"],
            }

    symbol = params["symbol"].upper()
    action = params["action"].upper()

    raw_quantity = params["quantity"]
    # int() truncates silently (10.5 -> 10) — refuse a non-integral quantity
    # instead of placing an order for a different size than the caller asked
    # for.
    if isinstance(raw_quantity, float) and not raw_quantity.is_integer():
        return {"status": "error", "message": f"quantity must be a whole number, got {raw_quantity}"}
    quantity = int(raw_quantity)
    if quantity <= 0:
        return {"status": "error", "message": f"quantity must be > 0, got {quantity}"}

    raw_order_type = str(params.get("orderType") or "LMT").strip().upper().replace("_", " ").replace("-", " ")
    if raw_order_type in ("STOP", "STOP MARKET"):
        ib_order_type = "STP"
    elif raw_order_type in ("STOP LIMIT", "STPLMT", "STOP LMT"):
        ib_order_type = "STP LMT"
    elif raw_order_type in ("LMT", "LIMIT", "STP", "STP LMT"):
        ib_order_type = "LMT" if raw_order_type in ("LMT", "LIMIT") else raw_order_type
    else:
        return {"status": "error", "message": f"unsupported orderType {params.get('orderType')}"}

    if order_type == "combo" and ib_order_type == "STP LMT":
        return {"status": "error", "message": "STP LMT is not supported on combo/BAG orders"}

    stop_price = None
    if ib_order_type in ("STP", "STP LMT"):
        raw_stop = params.get("stopPrice")
        if raw_stop is None or raw_stop == "":
            return {"status": "error", "message": "stopPrice is required for stop orders"}
        stop_price = float(raw_stop)
        if stop_price <= 0:
            return {"status": "error", "message": f"stopPrice must be > 0, got {stop_price}"}

    limit_price = None
    if ib_order_type in ("LMT", "STP LMT"):
        if params.get("limitPrice") is None or params.get("limitPrice") == "":
            return {"status": "error", "message": "limitPrice is required"}
        limit_price = float(params["limitPrice"])
        # A combo's limit price is a NET price and carries the credit/debit
        # sign (negative = net credit received) — IB's own BAG convention, and
        # what the chain builder submits via `signedLimitPrice`. Only zero is
        # meaningless. Single-leg orders stay a strictly positive premium.
        if order_type == "combo":
            if limit_price == 0:
                return {"status": "error", "message": "combo limitPrice must be non-zero, got 0.0"}
        elif limit_price <= 0:
            return {"status": "error", "message": f"limitPrice must be > 0, got {limit_price}"}

    tif = params.get("tif", "DAY").upper()
    # Allow the order to fill OUTSIDE regular trading hours (extended/after-hours
    # session). Required to actually trade a stock limit order after hours —
    # without it IB holds the order until the next open. Defaults False (RTH
    # only) to preserve existing behavior; the place route sets it True when the
    # market is closed.
    outside_rth = bool(params.get("outsideRth", False))
    from utils.overnight_orders import overnight_requested, validate_overnight_order

    # Explicit false wins. The place route sets the flag for STK limit orders
    # during 20:00-03:50 ET when the caller omits it.
    overnight = overnight_requested(params)
    if overnight:
        overnight_error = validate_overnight_order(
            sec_type="STK" if order_type == "stock" else order_type,
            order_type=ib_order_type,
            tif=tif,
        )
        if overnight_error:
            return {"status": "error", "message": overnight_error}

    if not what_if:
        # Gate 3 (NF-1), when RADON_BANKROLL_CAP_ENFORCE_ALL_PATHS is On:
        # max loss <= 2.5% of a fresh (<=15 min) IB net liquidation.
        from bankroll_guard import check_if_enforced_on_all_paths

        bankroll_violation = check_if_enforced_on_all_paths(params)
        if bankroll_violation:
            return {
                "status": "error",
                "code": bankroll_violation["code"],
                "message": bankroll_violation["message"],
            }

    admitted_as_close = take_store_close_proven()
    client = IBClient()
    timer = PhaseTimer("ib_place_order")

    try:
        client.connect(host=DEFAULT_HOST, port=PORT, client_id="auto", timeout=10)
        timer.mark("connect")
    except Exception as e:
        timer.mark("done")
        timer.emit()
        return {"status": "error", "message": f"Connection failed: {e}"}

    # REL-006: once placeOrder has transmitted, ANY exception must return an
    # indeterminate-outcome error (order may be live) instead of a generic
    # failure that invites a duplicate re-place.
    _transmitted: dict = {"done": False, "trade": None}

    # DS-2026-10-24-02 residual: holds this symbol's close-admission claim from
    # the live-book read until the order is acknowledged, closed in the finally.
    close_admission = contextlib.ExitStack()

    try:
        # Build contract
        if order_type == "combo":
            # Route each leg through `resolve_option_contract` so index combos
            # (VIX/SPX/NDX/RUT/XSP) land on CBOE with the correct
            # tradingClass — hardcoding `exchange="SMART"` per leg silently
            # failed qualification for index roots (IB returns no contracts
            # for SMART-routed VIX options because the listings live at
            # CBOE). The resolver falls through to SMART for equity
            # symbols, preserving the prior behaviour.
            from clients.contract_resolver import (
                INDEX_OPTION_ROOTS,
                resolve_option_contract,
            )

            legs_data = params["legs"]
            options = [
                resolve_option_contract(
                    symbol,
                    leg["expiry"],
                    float(leg["strike"]),
                    leg["right"],
                )
                for leg in legs_data
            ]

            qualified = client.qualify_contracts(*options)
            if len(qualified) != len(options):
                return {"status": "error", "message": f"Could not qualify all combo legs for {symbol}"}

            # Index-option combos use the index's CBOE/NASDAQ leg exchange
            # on both the BAG envelope and each ComboLeg. Equity combos stay
            # on SMART. Mismatching the BAG envelope and the leg exchange
            # makes IB Smart silently refuse the combo (no errorEvent).
            index_meta = INDEX_OPTION_ROOTS.get(symbol.upper())
            leg_exchange = index_meta["exchange"] if index_meta else "SMART"

            combo = Contract()
            combo.symbol = symbol
            combo.secType = "BAG"
            combo.currency = "USD"
            combo.exchange = leg_exchange

            combo_legs = []
            for i, leg in enumerate(legs_data):
                cl = ComboLeg()
                cl.conId = qualified[i].conId
                cl.ratio = int(leg.get("ratio", 1))
                cl.action = leg["action"].upper()
                cl.exchange = leg_exchange
                combo_legs.append(cl)

            combo.comboLegs = combo_legs
            contract = combo

        elif order_type == "option":
            # Equity options route to SMART; index options (VIX/SPX/...)
            # need explicit CBOE + tradingClass via the resolver so IB
            # doesn't pick up VIXW weeklies or other related roots.
            from clients.contract_resolver import resolve_option_contract
            expiry = params["expiry"]
            strike = float(params["strike"])
            right = params["right"]
            con_id = params.get("conId")
            if con_id:
                # Caller passed the chain-resolved conId — use it directly
                # to skip qualification ambiguity.
                contract = Contract()
                contract.conId = int(con_id)
                contract.exchange = params.get("exchange", "SMART")
                contract.currency = "USD"
            else:
                contract = resolve_option_contract(symbol, expiry, strike, right)
            qualified = client.qualify_contracts(contract)
            if not qualified:
                return {"status": "error", "message": f"Could not qualify contract: {symbol}"}
            contract = qualified[0]
            if con_id:
                mismatch = _contract_identity_mismatch(params, contract, "OPT")
                if mismatch:
                    return {"status": "error", "message": f"conId identity mismatch: {mismatch}"}

        elif order_type == "future":
            # VIX futures + other CFE-listed contracts. Caller can pass
            # `conId` directly (preferred — disambiguates among multiple
            # listings) OR `expiry` (YYYYMM or YYYYMMDD). The chain
            # endpoint at /futures/chain hands the conId back.
            from clients.contract_resolver import resolve_future_contract
            con_id = params.get("conId")
            expiry = params.get("expiry") or ""
            if con_id:
                contract = Contract()
                contract.conId = int(con_id)
                contract.exchange = params.get("exchange", "CFE")
                contract.currency = "USD"
            else:
                if not expiry:
                    return {"status": "error", "message": "future order requires conId or expiry"}
                contract = resolve_future_contract(symbol, expiry)
            qualified = client.qualify_contracts(contract)
            if not qualified:
                return {"status": "error", "message": f"Could not qualify future: {symbol} {expiry or con_id}"}
            contract = qualified[0]
            if con_id:
                mismatch = _contract_identity_mismatch(params, contract, "FUT")
                if mismatch:
                    return {"status": "error", "message": f"conId identity mismatch: {mismatch}"}
            # The notional bound above ran before qualification, so it priced
            # this future with the request's own multiplier. Re-bound it
            # against the broker contract (DS-2026-10-23-02).
            mismatch = _bind_future_multiplier(params, contract)
            if mismatch:
                return {"status": "error", "message": f"future contract mismatch: {mismatch}"}
            if not what_if:
                from bankroll_guard import check_placement_limits as _recheck
                violation = _recheck(params)
                if violation:
                    return {"status": "error", "message": violation["message"]}

        else:
            contract = Stock(symbol, "SMART", "USD")
            qualified = client.qualify_contracts(contract)
            if not qualified:
                return {"status": "error", "message": f"Could not qualify contract: {symbol}"}
            contract = qualified[0]

        timer.mark("qualify")

        # ib_insync does not append warning callbacks to Trade.log, and the
        # subprocess bridge discards stderr on a normal JSON exit. Preserve
        # bounded, order-scoped warning evidence in the result itself.
        ib_errors: list = []
        ib_warnings: list = []

        def _on_error(reqId, errorCode, errorString, contract=None):
            if errorCode in ORDER_WARNING_CODES:
                live_trade = _transmitted["trade"]
                if live_trade is not None and reqId == live_trade.order.orderId and len(ib_warnings) < 8:
                    warning = {
                        "code": errorCode,
                        "message": scrub_credential_text(str(errorString))[:512],
                    }
                    if warning not in ib_warnings:
                        ib_warnings.append(warning)
            elif errorCode not in NON_BLOCKING_IB_CODES:
                ib_errors.append((errorCode, errorString))

        client._ib.errorEvent += _on_error

        # Build order
        if ib_order_type == "STP":
            order = StopOrder(
                action=action,
                totalQuantity=quantity,
                stopPrice=stop_price,
                tif=tif,
                outsideRth=outside_rth,
            )
        elif ib_order_type == "STP LMT":
            order = StopLimitOrder(
                action=action,
                totalQuantity=quantity,
                lmtPrice=limit_price,
                stopPrice=stop_price,
                tif=tif,
                outsideRth=outside_rth,
            )
        else:
            order = LimitOrder(
                action=action,
                totalQuantity=quantity,
                lmtPrice=limit_price,
                tif=tif,
                outsideRth=outside_rth,
            )
        # Durable execution linkage only; this does not write capital, call
        # what-if, or wait for reconciliation on the placement path.
        order_ref = str(params.get("orderRef") or f"radon-{uuid.uuid4().hex[:20]}")[:32]
        order.orderRef = order_ref
        overnight_route = None
        if overnight:
            from utils.overnight_orders import route_overnight
            overnight_route = route_overnight(contract, order)

        if order_type == "combo":
            # `smartComboRoutingParams` applies ONLY to SMART-routed combos.
            # Equity options route via SMART, so NonGuaranteed=1 is required
            # there (without it IB Smart errors 10043: "Missing or invalid
            # NonGuaranteed value"). Index combos route directly to a
            # single exchange (CBOE/NASDAQ) — they execute atomically on
            # that exchange's combo book and `smartComboRoutingParams`
            # is rejected by IB as inapplicable. Set the param iff the
            # BAG's leg exchange is SMART.
            smart_routed = combo.exchange == "SMART"
            if smart_routed:
                order.smartComboRoutingParams = [TagValue("NonGuaranteed", "1")]
            # Progress to stderr — stdout is reserved for the final JSON
            # result. The list-literal in the format string used to land on
            # stdout, where the subprocess wrapper's `_find_json_start` saw
            # the `[1, 1]` ratios as the JSON document and tripped on the
            # real result as "Extra data: line 2 column 1 (char 7)" (the
            # EWY bearish risk reversal bug, 2026-05-27).
            print(
                f"  Combo order: {len(legs_data)} legs, "
                f"exchange={combo.exchange}, "
                f"NonGuaranteed={'1' if smart_routed else 'n/a'}, "
                f"ratios={[int(l.get('ratio', 1)) for l in legs_data]}",
                file=sys.stderr,
            )

        # What-if margin preview: hit IB's pre-trade risk engine for the real
        # initMargin WITHOUT routing the order. No permId, no confirm-poll — the
        # finally still disconnects. The await is bounded inside what_if_order so
        # an awaiting-2FA gateway can't hang the subprocess.
        if what_if:
            try:
                state = client.what_if_order(contract, order)
            except asyncio.TimeoutError:
                return {
                    "status": "error",
                    "message": "IB what-if timed out — gateway may be awaiting 2FA or unreachable.",
                }
            return _whatif_result(state)

        # DS-2026-10-24-02: a close exempted against the store is re-admitted
        # against the broker's live book before it transmits.
        close_violation = _broker_close_violation(
            params, client, contract, admitted_as_close, close_admission
        )
        if close_violation:
            return {
                "status": "error",
                "code": close_violation.get("code"),
                "message": close_violation["message"],
            }

        # Place
        trade = client.place_order(contract, order)
        _transmitted["done"] = True
        _transmitted["trade"] = trade

        # Wait for broker identity from either openOrder or orderStatus, or
        # an explicit processed status. The callback order is not guaranteed.
        # Preserve the bounded acknowledgement budget; expiry does not prove
        # that an already-transmitted order was rejected or discarded.
        deadline = _clock() + (12.0 if order_type == "combo" else 6.0)
        terminal_states = {
            "Submitted",
            "PreSubmitted",
            "Filled",
            "Cancelled",
            "ApiCancelled",
            "Inactive",
            "Rejected",
        }
        while _clock() < deadline:
            if _trade_perm_id(trade) != 0:
                break
            s = trade.orderStatus.status if trade.orderStatus else ""
            if s in terminal_states:
                break
            if ib_errors:
                break
            client.sleep(0.5)

        timer.mark("permId")

        order_id = trade.order.orderId
        perm_id = _trade_perm_id(trade)
        status = (trade.orderStatus.status if trade.orderStatus else "") or ib_order_status.UNKNOWN
        # A nonzero permId IS IB's acknowledgement. Without a status callback
        # yet, report it as PendingSubmit: "Unknown" means "no acknowledgement"
        # to every caller, and an ok result carrying it invited a re-place.
        if perm_id != 0 and status == ib_order_status.UNKNOWN:
            status = ib_order_status.PENDING_SUBMIT

        # Surface any IB error events caught during the wait — with the
        # STRUCTURED code/text fields the terminal-failed builder already
        # carries, so a locate reject is distinguishable from a margin
        # reject at the route/journald layer (T-031).
        if ib_errors:
            code, msg = ib_errors[0]
            return {
                "status": "error",
                "message": f"IB error {code}: {msg}",
                "orderId": order_id,
                "permId": perm_id,
                "initialStatus": status,
                "ib_error_code": code,
                "ib_error_text": msg,
                **({"ib_warnings": ib_warnings} if ib_warnings else {}),
            }

        # A transmitted order without acknowledgement has an unknown outcome.
        # Disconnecting after the bounded wait does not establish rejection;
        # retain its identity so callers reconcile instead of submitting again.
        if perm_id == 0 and (
            status in ib_order_status.UNACKNOWLEDGED
            or ib_order_status.normalize(status) is None
        ):
            return {
                "status": "error",
                "indeterminate": True,
                "message": (
                    f"Order outcome INDETERMINATE: IB has not acknowledged "
                    f"the transmitted order ({status}, no permId). "
                    f"CHECK OPEN ORDERS before re-placing "
                    f"(orderRef {order_ref})."
                ),
                "orderRef": order_ref,
                "orderId": order_id,
                "permId": perm_id,
                "initialStatus": status,
                **({"ib_warnings": ib_warnings} if ib_warnings else {}),
            }

        # Terminal-but-failed states. If IB rejected or cancelled the order
        # in the wait window, surface that as an error — the UI shouldn't
        # show "Order placed" for a rejected order even when status comes
        # without an explicit errorEvent.
        #
        # SPX-01: the async IB errorEvent (e.g. 201 "shares not available for
        # short sale") can arrive AFTER the poll loop broke on the terminal
        # state.  Grace-wait up to ~1.5s (5×300 ms) for it to land.
        if status in ib_order_status.TERMINAL_FAILED:
            ib_error_code, ib_error_text = _grace_wait_for_ib_error(
                client, ib_errors, trade
            )
            return {
                **_build_terminal_error(
                    status, order_id, perm_id, ib_error_code, ib_error_text,
                    filled=_fill_value(trade.orderStatus.filled),
                    avg_fill_price=_fill_value(trade.orderStatus.avgFillPrice),
                ),
                **({"ib_warnings": ib_warnings} if ib_warnings else {}),
            }

        result = {
            "status": "ok",
            **({"ib_warnings": ib_warnings} if ib_warnings else {}),
            "orderId": order_id,
            "permId": perm_id,
            "orderRef": order_ref,
            "initialStatus": status,
            **(
                {"overnight": True, "overnightRoute": overnight_route}
                if overnight else {}
            ),
            "message": (
                f"{action} {quantity} {symbol} stop ${stop_price:.2f} - {status}"
                if ib_order_type == "STP"
                else f"{action} {quantity} {symbol} stop ${stop_price:.2f} limit ${limit_price:.2f} - {status}"
                if ib_order_type == "STP LMT"
                else f"{action} {quantity} {symbol} @ ${limit_price:.2f} — {status}"
            ),
        }
        # A resting order is usually filled=0 at acknowledgement time; only
        # surface fill fields once IB actually reports a nonzero fill so the
        # common case doesn't gain a meaningless filled:0/avgFillPrice:0 triplet.
        filled = _fill_value(trade.orderStatus.filled) if trade.orderStatus else 0.0
        if filled:
            result["filled"] = int(filled)
            result["remaining"] = _fill_value(trade.orderStatus.remaining)
            result["avgFillPrice"] = _fill_value(trade.orderStatus.avgFillPrice)
        if kelly_warning:
            result["kelly_warning"] = {
                key: kelly_warning[key]
                for key in ("code", "message", "loss", "bankroll", "pct")
                if key in kelly_warning
            }
        return result

    except Exception as e:
        if _transmitted["done"]:
            live_trade = _transmitted["trade"]
            order_id = getattr(live_trade.order, "orderId", None) if live_trade else None
            return {
                "status": "error",
                "indeterminate": True,
                "orderRef": order_ref,
                "orderId": order_id,
                **({"ib_warnings": ib_warnings} if ib_warnings else {}),
                "message": (
                    f"Order outcome INDETERMINATE — the order was transmitted "
                    f"but confirmation failed ({e}). CHECK OPEN ORDERS before "
                    f"re-placing (orderRef {order_ref})."
                ),
            }
        return {"status": "error", "message": str(e)}

    finally:
        close_admission.close()
        timer.mark("done")
        timer.emit()
        client.disconnect()


def main():
    if "--json" not in sys.argv:
        print(json.dumps({"status": "error", "message": "Usage: --json '{...}'"}))
        sys.exit(1)

    json_idx = sys.argv.index("--json")
    if json_idx + 1 >= len(sys.argv):
        print(json.dumps({"status": "error", "message": "Missing JSON argument after --json"}))
        sys.exit(1)

    try:
        params = json.loads(sys.argv[json_idx + 1])
    except json.JSONDecodeError as e:
        print(json.dumps({"status": "error", "message": f"Invalid JSON: {e}"}))
        sys.exit(1)

    # Validate required fields
    required = ["symbol", "action", "quantity", "limitPrice"]
    missing = [f for f in required if f not in params]
    if missing:
        print(json.dumps({"status": "error", "message": f"Missing fields: {', '.join(missing)}"}))
        sys.exit(1)

    if params.get("type") == "option":
        opt_required = ["expiry", "strike", "right"]
        opt_missing = [f for f in opt_required if f not in params]
        if opt_missing:
            print(json.dumps({"status": "error", "message": f"Option missing: {', '.join(opt_missing)}"}))
            sys.exit(1)

    if params.get("type") == "combo":
        legs = params.get("legs")
        if not legs or not isinstance(legs, list) or len(legs) < 2:
            print(json.dumps({"status": "error", "message": "Combo requires 'legs' array with 2+ entries"}))
            sys.exit(1)
        leg_required = ["expiry", "strike", "right", "action"]
        for i, leg in enumerate(legs):
            leg_missing = [f for f in leg_required if f not in leg]
            if leg_missing:
                print(json.dumps({"status": "error", "message": f"Leg {i} missing: {', '.join(leg_missing)}"}))
                sys.exit(1)

    what_if = "--whatif" in sys.argv
    result = place_order(params, what_if=what_if)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
