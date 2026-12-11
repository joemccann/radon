#!/usr/bin/env python3
"""
Interactive Brokers Order Management — Cancel & Modify

Connects to TWS/IB Gateway to cancel or modify open orders.
All output is JSON to stdout for API route parsing.

Usage:
  python3 scripts/ib_order_manage.py cancel --order-id 10 --perm-id 12345
  python3 scripts/ib_order_manage.py modify --order-id 10 --perm-id 12345 --new-price 22.50
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

# Add parent so clients is importable when run from project root
sys.path.insert(0, str(Path(__file__).parent))

from clients.ib_client import IBClient, CLIENT_IDS, DEFAULT_HOST, DEFAULT_GATEWAY_PORT
from utils.working_orders import working_order_missing_message
from utils.ib_order_status import (
    CANCELLED,
    FILLED_STATUS,
    TERMINAL,
    TERMINAL_FAILED,
    CancelOutcome,
)

DEFAULT_PORT = DEFAULT_GATEWAY_PORT
DEFAULT_CLIENT_ID = CLIENT_IDS["ib_order_manage"]


def output(status: str, message: str, **extra):
    """Print JSON result and exit."""
    print(json.dumps({"status": status, "message": message, **extra}))
    sys.exit(0 if status == "ok" else 1)


def json_number(value):
    """Return JSON-safe numeric primitives, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def modify_is_confirmed(trade, new_price, new_quantity, outside_rth, overnight=None):
    """Check refreshed IB open-order state for the requested modify fields."""
    if trade is None:
        return False

    status = trade.orderStatus.status
    if status not in ("Submitted", "PreSubmitted"):
        return False

    if new_price is not None:
        current_price = trade.order.lmtPrice
        if current_price is None or abs(current_price - new_price) >= 0.001:
            return False

    if new_quantity is not None and trade.order.totalQuantity != new_quantity:
        return False

    if outside_rth is not None and getattr(trade.order, "outsideRth", None) is not outside_rth:
        return False

    if overnight is not None:
        from utils.overnight_orders import supports_include_overnight
        if supports_include_overnight():
            if getattr(trade.order, "includeOvernight", None) is not bool(overnight):
                return False

    return True


def _order_routes_overnight(trade) -> bool:
    """True only for a real overnight flag or an overnight exchange string.

    A MagicMock attribute is not ``True`` and is not a str, so tests that
    never set the field stay on the SMART path.
    """
    if getattr(trade.order, "includeOvernight", None) is True:
        return True
    from utils.overnight_orders import is_overnight_exchange
    return is_overnight_exchange(getattr(trade.contract, "exchange", None))


def _replace_for_overnight_route(client, trade, *, order_id, perm_id, new_price,
                                 new_quantity, outside_rth, enable: bool):
    """Cancel the working order and place a new one on the other route.

    ib_insync 0.9.86 cannot set includeOvernight, and IB will not change a
    live order's exchange. Quantity, limit, and TIF are kept. ``output``
    exits.
    """
    from ib_insync import LimitOrder, Stock
    from utils.overnight_orders import OVERNIGHT_EXCHANGE, route_overnight

    action = str(getattr(trade.order, "action", "") or "").upper()
    tif = str(getattr(trade.order, "tif", "") or "").upper()
    symbol = str(getattr(trade.contract, "symbol", "") or "")
    # Size from the settled fill, not this snapshot. A print that lands
    # while the cancel is in flight is still a holding (R-750 / REL-339).
    intended = _quantity(new_quantity if new_quantity is not None else trade.order.totalQuantity)
    filled_before = _quantity(getattr(trade.orderStatus, "filled", None))
    if intended - filled_before <= 0:
        output("error", "No remaining quantity to replace for the overnight session")
    limit = new_price if new_price is not None else trade.order.lmtPrice
    if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
        output("error", "Overnight replacement requires a limit price > 0")
    outside = trade.order.outsideRth if outside_rth is None else outside_rth
    old_order_id = trade.order.orderId
    old_perm = trade.order.permId

    def _settled_fill(status_trade, status, *, gone):
        outcome, filled_now, read_error = resolve_cancel_outcome(
            client, status_trade, status, gone=gone,
        )
        if outcome is CancelOutcome.UNKNOWN or filled_now is None:
            output(
                "error",
                "Overnight replace aborted: the working order left the book but "
                f"its fill count could not be read ({read_error}). "
                "Check open orders before placing again.",
                cancelled=True,
                priorOrderId=old_order_id,
                priorPermId=old_perm,
            )
        if outcome not in (
            CancelOutcome.CANCELLED,
            CancelOutcome.PARTIALLY_FILLED_THEN_CANCELLED,
        ):
            status_text, message, extra = cancel_result(
                status_trade, outcome, status, filled_now, read_error,
            )
            output(status_text, f"Overnight replace aborted: {message}", **extra)
        return _quantity(filled_now)

    client.cancel_order(trade.order)
    settled_filled = filled_before
    for _ in range(10):
        client.sleep(0.5)
        refreshed = find_trade(client, order_id, perm_id)
        if refreshed is None:
            settled_filled = max(
                settled_filled,
                _settled_fill(trade, trade.orderStatus.status, gone=True),
            )
            break
        if refreshed.orderStatus.status in ("Cancelled", "ApiCancelled"):
            # Still listed is not a zero fill. Read the book before sizing.
            settled_filled = max(
                settled_filled,
                _settled_fill(refreshed, refreshed.orderStatus.status, gone=True),
            )
            break
    else:
        output(
            "error",
            "Overnight replace aborted: the working order is still live, so no replacement was sent",
            orderId=old_order_id,
            cancelOutcome=CancelOutcome.STILL_WORKING.value,
        )

    qty = intended - settled_filled
    if qty <= 0:
        output(
            "error",
            "No remaining quantity to replace for the overnight session",
            cancelled=True,
            priorOrderId=old_order_id,
            priorPermId=old_perm,
            filledQuantity=json_number(settled_filled),
        )

    contract = Stock(symbol, "SMART", "USD")
    qualified = client.qualify_contracts(contract)
    if not qualified:
        output(
            "error",
            "Cancelled the working order but could not qualify the replacement. "
            "Check open orders before placing again.",
            cancelled=True,
            priorOrderId=old_order_id,
            priorPermId=old_perm,
        )
    contract = qualified[0]
    order = LimitOrder(
        action=action,
        totalQuantity=qty,
        lmtPrice=float(limit),
        tif=tif,
        outsideRth=bool(outside),
    )
    if enable:
        route = route_overnight(contract, order)
        venue = "the overnight session"
    else:
        from utils.overnight_orders import supports_include_overnight
        contract.exchange = "SMART"
        if supports_include_overnight():
            order.includeOvernight = False
        route = "SMART"
        venue = "SMART"

    try:
        placed = client.place_order(contract, order)
    except Exception as exc:
        output(
            "error",
            "Cancelled the working order but the replacement was not sent "
            f"({exc}). Check open orders before placing again.",
            cancelled=True,
            priorOrderId=old_order_id,
            priorPermId=old_perm,
        )

    placed_order = getattr(placed, "order", None)
    placed_status = getattr(getattr(placed, "orderStatus", None), "status", "") or ""
    new_id = getattr(placed_order, "orderId", None)
    new_perm = getattr(placed_order, "permId", None)
    acknowledged = placed_status in ("Submitted", "PreSubmitted", "PendingSubmit") or (
        isinstance(new_perm, int) and new_perm != 0
    )
    if not acknowledged:
        output(
            "error",
            "Cancelled the working order but the replacement was not confirmed. "
            "Check open orders before placing again.",
            cancelled=True,
            priorOrderId=old_order_id,
            priorPermId=old_perm,
        )

    output(
        "ok",
        (
            "Cancelled and replaced. IB cannot change routing on a live order. "
            f"New {action} {json_number(qty)} {symbol} LMT {limit} {tif} routes to {venue}. "
            "Quantity, limit, and TIF kept."
        ),
        replaced=True,
        replacement="cancel-and-replace",
        orderId=new_id if isinstance(new_id, int) else old_order_id,
        permId=new_perm if isinstance(new_perm, int) else None,
        priorOrderId=old_order_id,
        priorPermId=old_perm,
        overnight=bool(enable),
        overnightRoute=route,
        finalStatus=placed_status or "Submitted",
    )


def find_trade(client: IBClient, order_id: int, perm_id: int):
    """Find an open trade by permId (preferred) or orderId."""
    trades = client.get_open_orders()

    # Prefer permId (globally unique across IB sessions)
    if perm_id > 0:
        for trade in trades:
            if trade.order.permId == perm_id:
                return trade

    # Fallback to orderId
    if order_id > 0:
        for trade in trades:
            if trade.order.orderId == order_id:
                return trade

    return None


def find_modify_trade(client: IBClient, order_id: int, perm_id: int):
    """find_trade without the orderId fallback when a permId was sent.

    DS-2026-10-24-01: the caller bounded the order that permId names; an
    orderId match on another order would modify one nobody validated. A
    cancel resolves the same way (DS-2026-10-25-07): orderId is scoped to
    the placing client, so a stale permId must not cancel a different order.
    """
    trade = find_trade(client, order_id, perm_id)
    if trade is not None and perm_id > 0 and trade.order.permId != perm_id:
        return None
    return trade


def _bankroll_modify_violation(client: IBClient, trade, order_type: str,
                               quantity, price) -> Optional[dict]:
    """Gate 3 for a modify, which retransmits, when the all-paths preference is on.

    DS-2026-10-25-02: measured at the broker with this order's own resting
    remainder replaced rather than reserved, and priced on the unfilled
    remainder (filled size is already a holding). A combo's legs are resolved
    from the broker; an unresolvable leg leaves the risk unpriceable.

    Run it BEFORE the order's fields change: the broker-book read refreshes
    open orders, and ib_insync rewrites a known trade's quantity and price
    from the broker's copy, which would revert the modify before transmit.
    ``quantity`` / ``price`` are the proposed values.
    """
    from bankroll_guard import (
        broker_book,
        check_bankroll_admission,
        enforced_on_all_paths,
        read_broker_book,
    )
    from order_limits import _finite, contract_limit_shape

    if not enforced_on_all_paths():
        return None
    contract = trade.contract
    total = _finite(quantity) or 0.0
    filled = _finite(getattr(trade.orderStatus, "filled", None)) or 0.0
    params = {
        "symbol": getattr(contract, "symbol", ""),
        "action": trade.order.action,
        "quantity": max(total - filled, 0.0),
        "orderType": order_type,
        "limitPrice": price,
        "stopPrice": getattr(trade.order, "auxPrice", None) if order_type == "STP LMT" else None,
    }
    if contract.secType == "BAG":
        from ib_insync import Contract

        combo_legs = list(contract.comboLegs or [])
        resolved = client.qualify_contracts(*[Contract(conId=leg.conId) for leg in combo_legs])
        by_con_id = {getattr(c, "conId", None): c for c in resolved or []}
        legs = []
        for leg in combo_legs:
            leg_contract = by_con_id.get(leg.conId)
            if leg_contract is None:
                legs = None
                break
            legs.append({
                "action": leg.action,
                "ratio": leg.ratio,
                "right": getattr(leg_contract, "right", None),
                "strike": getattr(leg_contract, "strike", None),
                "expiry": getattr(leg_contract, "lastTradeDateOrContractMonth", None),
            })
        params.update(type="combo", legs=legs)
    else:
        params.update(
            contract_limit_shape(contract),
            strike=getattr(contract, "strike", None),
            right=getattr(contract, "right", None),
            expiry=getattr(contract, "lastTradeDateOrContractMonth", None),
        )
    with broker_book(read_broker_book(client, contract=contract, exclude=trade)):
        return check_bankroll_admission(params)


def _quantity(value) -> float:
    """A broker quantity as a float; anything non-numeric reads as 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def executed_quantity(client: IBClient, trade) -> tuple:
    """(quantity, any_execution) executed for this order at the broker.

    Reads reqExecutions plus the session's fills on the trade, matched by
    permId (orderId + clientId when IB has not assigned one) and deduplicated
    by execId. A combo reports each leg and the BAG itself, so only fills on
    the order's own contract type count toward quantity; a leg-only execution
    still marks the order as executed. Raises when executions cannot be read:
    an unreadable book is not zero fills.
    """
    order = trade.order
    sec_type = getattr(trade.contract, "secType", None)
    by_exec_id = {}
    executed = False
    for fill in [*client.get_executions(), *(getattr(trade, "fills", None) or [])]:
        execution = fill.execution
        if order.permId:
            if execution.permId != order.permId:
                continue
        elif execution.orderId != order.orderId or execution.clientId != order.clientId:
            continue
        executed = True
        if getattr(fill.contract, "secType", None) == sec_type:
            by_exec_id[execution.execId] = _quantity(execution.shares)
    quantity = max(sum(by_exec_id.values()), _quantity(getattr(trade.orderStatus, "filled", None)))
    return quantity, executed or quantity > 0


def classify_cancel(status, *, gone: bool, acked: bool, filled: Optional[float],
                    total: float, executed: bool = False) -> CancelOutcome:
    """Name a cancel's outcome; the single transition out of "cancel sent".

    Absence from openTrades() covers Filled, Cancelled, ApiCancelled and
    Inactive alike (§1#1), so a vanished or acknowledged order is named only
    from its executions. ``filled`` is None when executions were unreadable.
    """
    if status == FILLED_STATUS:
        return CancelOutcome.FILLED
    if not (gone or acked or status in TERMINAL_FAILED):
        return CancelOutcome.STILL_WORKING
    if filled is None:
        return CancelOutcome.UNKNOWN
    if total > 0 and filled >= total:
        return CancelOutcome.FILLED
    if filled > 0 or executed:
        return CancelOutcome.PARTIALLY_FILLED_THEN_CANCELLED
    return CancelOutcome.CANCELLED


def resolve_cancel_outcome(client: IBClient, trade, status, *, gone=False, acked=False):
    """(outcome, filled, read_error) for ``trade`` in broker ``status``."""
    total = _quantity(trade.order.totalQuantity)
    if classify_cancel(status, gone=gone, acked=acked, filled=0.0, total=total) in (
        CancelOutcome.FILLED, CancelOutcome.STILL_WORKING,
    ):
        filled = _quantity(getattr(trade.orderStatus, "filled", None)) or (total if status == FILLED_STATUS else 0.0)
        outcome = classify_cancel(status, gone=gone, acked=acked, filled=filled, total=total)
        return outcome, filled, None
    try:
        filled, executed = executed_quantity(client, trade)
    except Exception as exc:  # noqa: BLE001 - any read failure leaves the outcome unknown
        return CancelOutcome.UNKNOWN, None, str(exc) or type(exc).__name__
    outcome = classify_cancel(status, gone=gone, acked=acked, filled=filled,
                              total=total, executed=executed)
    return outcome, filled, None


def cancel_result(trade, outcome: CancelOutcome, status, filled, read_error):
    """(status, message, extra) the CLI emits for a settled cancel."""
    order_id = trade.order.orderId
    final_status = status if status in TERMINAL else CANCELLED
    extra = {
        "orderId": order_id,
        "cancelOutcome": outcome.value,
        "filledQuantity": json_number(filled),
    }
    if outcome is CancelOutcome.CANCELLED:
        return "ok", f"Order cancelled (orderId={order_id})", {**extra, "finalStatus": final_status}
    if outcome is CancelOutcome.PARTIALLY_FILLED_THEN_CANCELLED:
        return (
            "ok",
            f"Order cancelled after a partial fill of {json_number(filled)} (orderId={order_id})",
            {**extra, "finalStatus": final_status},
        )
    if outcome is CancelOutcome.FILLED:
        return (
            "error",
            f"Order filled before the cancel took effect (orderId={order_id})",
            {**extra, "finalStatus": FILLED_STATUS},
        )
    return (
        "error",
        f"Cancel outcome unknown: order left the working list and its executions "
        f"could not be read ({read_error})",
        {**extra, "finalStatus": status},
    )


def cancel_order(client: IBClient, order_id: int, perm_id: int,
                 host: str, port: int):
    """Cancel an open order.

    IB's cancelOrder is scoped by (clientId, orderId) -- a cancel from a
    different clientId than the one that placed the order fails with
    Error 10147 (order not found).  We detect the original clientId
    from trade.order.clientId and reconnect as that client before cancelling.

    Every exit carries ``cancelOutcome`` (utils.ib_order_status.CancelOutcome).
    Only ``cancelled`` means the order is gone with no execution; a caller
    that places a replacement must require exactly that.
    """
    trade = find_modify_trade(client, order_id, perm_id)
    if trade is None:
        output("error", f"{working_order_missing_message()} (orderId={order_id}, permId={perm_id})")

    status = trade.orderStatus.status
    if status in TERMINAL:
        outcome, filled, _ = resolve_cancel_outcome(client, trade, status)
        output("error", f"Order already {status} — cannot cancel",
               orderId=trade.order.orderId, finalStatus=status,
               cancelOutcome=outcome.value, filledQuantity=json_number(filled))

    # Reconnect as the original placer if needed (fixes Error 10147)
    original_client_id = trade.order.clientId
    if client.ib.client.clientId != original_client_id:
        client.disconnect()
        client.connect(host=host, port=port, client_id=original_client_id)
        # TWS-GUI-placed orders come back from `reqAllOpenOrders` with
        # placeholder negative orderIds (e.g. -7). Cancelling those by
        # orderId fails with IB error 10147 unless we explicitly bind
        # manual orders to the master client first. The bind is only
        # valid for clientId=0 — guard accordingly.
        if original_client_id == 0:
            client.ib.reqAutoOpenOrders(True)
            client.ib.sleep(0.5)
        trade = find_modify_trade(client, order_id, perm_id)
        if trade is None:
            output("error", f"{working_order_missing_message()} after reconnect as original clientId")

    # Capture IB error events during the cancel attempt
    error_msgs = []
    def on_error(reqId, errorCode, errorString, advancedOrderRejectJson=""):
        if reqId == trade.order.orderId or reqId == -1:
            error_msgs.append((reqId, errorCode, errorString))

    client.ib.errorEvent += on_error

    client.cancel_order(trade.order)
    latest_trade = trade

    def settle_if_done(current, *, gone=False):
        """Exit with the cancel outcome unless the order is still working."""
        # REL-233 (R-634): a broadcast 202 (reqId=-1) can belong to a
        # DIFFERENT order on the same clientId. Only a 202 addressed to this
        # orderId acknowledges; broadcasts confirm solely via the refreshed
        # trade snapshot (gone / terminal).
        acked = any(rid == trade.order.orderId and code == 202 for rid, code, _ in error_msgs)
        outcome, filled, read_error = resolve_cancel_outcome(
            client, current, current.orderStatus.status, gone=gone, acked=acked,
        )
        if outcome is CancelOutcome.STILL_WORKING:
            return
        client.ib.errorEvent -= on_error
        status_text, message, extra = cancel_result(
            current, outcome, current.orderStatus.status, filled, read_error,
        )
        output(status_text, message, **extra)

    # Wait for refreshed open-order state to acknowledge the cancel.
    for _ in range(10):
        client.sleep(0.5)
        refreshed_trade = find_trade(client, order_id, perm_id)
        if refreshed_trade is None:
            # ib_insync keeps updating the dropped trade in place, so its
            # status (Filled / Cancelled / stale) and fills stay readable.
            settle_if_done(latest_trade, gone=True)

        latest_trade = refreshed_trade
        settle_if_done(refreshed_trade)

        # 10147/201 are real rejects. 202 ("Order Canceled - reason:") is IB's
        # cancel confirmation — treating it as fatal left combo replacements
        # unplaced after the original was already gone at the broker.
        fatal = [e for e in error_msgs if e[1] in (10147, 201)]
        if fatal:
            client.ib.errorEvent -= on_error
            output("error", f"IB rejected cancel: {fatal[0][2]}",
                   orderId=trade.order.orderId, cancelOutcome=CancelOutcome.STILL_WORKING.value)

    final_status = latest_trade.orderStatus.status
    client.ib.errorEvent -= on_error
    output("error", f"Cancel failed — order still {final_status}",
           orderId=trade.order.orderId, finalStatus=final_status,
           cancelOutcome=CancelOutcome.STILL_WORKING.value)


def modify_order(client: IBClient, order_id: int, perm_id: int, new_price: Optional[float],
                 host: str, port: int, outside_rth=None, new_quantity: Optional[int] = None,
                 overnight=None):
    """Modify an open order.

    IB's placeOrder is scoped by (clientId, orderId) -- a modify from a
    different clientId than the one that placed the order silently fails
    with Error 103 (Duplicate order id).  We detect the original clientId
    from trade.order.clientId and reconnect as that client before modifying.
    """
    # R-165: a modify RE-TRANSMITS the order, so it is a placement and the
    # kill switch applies. The only halt check on this path lived at the
    # FastAPI route, which the subprocess and the CLI both go around;
    # trading_halt.py states the contract as "every order-placing process on
    # the host". Cancel is deliberately NOT gated: cancelling reduces risk
    # and cancel-all is the kill switch's own recovery path.
    from trading_halt import get_halt_state, is_trading_halted

    if is_trading_halted():
        reason = get_halt_state().get("reason", "manual halt")
        output(
            "error",
            f"TRADING HALTED — order not modified ({reason}). "
            f"Resume via POST /trading/resume.",
        )

    trade = find_modify_trade(client, order_id, perm_id)
    if trade is None:
        output("error", f"{working_order_missing_message()} (orderId={order_id}, permId={perm_id})")

    status = trade.orderStatus.status
    if status in ("Filled", "Cancelled", "ApiCancelled"):
        output("error", f"Order already {status} — cannot modify")

    order_type = trade.order.orderType
    if overnight is not None:
        from utils.overnight_orders import validate_overnight_order
        sec = str(getattr(trade.contract, "secType", "") or "")
        tif = str(getattr(trade.order, "tif", "") or "")
        if sec != "STK":
            output("error", "Overnight session is stock (STK) orders only")
        if overnight is True:
            err = validate_overnight_order(sec_type=sec, order_type=order_type, tif=tif)
            if err:
                output("error", err)
    if order_type not in ("LMT", "STP LMT"):
        output("error", f"Cannot modify price on {order_type} order — only LMT and STP LMT supported")

    if new_price is None and new_quantity is None and outside_rth is None and overnight is None:
        output("error", "Must provide at least one modify field")

    if new_price is not None and new_price <= 0:
        output("error", "New price must be > 0")
    if new_quantity is not None and new_quantity <= 0:
        output("error", "New quantity must be > 0")

    # Reconnect as the original placer if needed (fixes Error 103)
    original_client_id = trade.order.clientId
    if client.ib.client.clientId != original_client_id:
        client.disconnect()
        client.connect(host=host, port=port, client_id=original_client_id)
        # See cancel_order for details — manual TWS orders need
        # reqAutoOpenOrders(True) on the master client to bind their
        # placeholder negative orderIds before placeOrder/cancelOrder
        # round-trips work.
        if original_client_id == 0:
            client.ib.reqAutoOpenOrders(True)
            client.ib.sleep(0.5)
        trade = find_modify_trade(client, order_id, perm_id)
        if trade is None:
            output("error", f"{working_order_missing_message()} after reconnect as original clientId")

    bankroll_violation = _bankroll_modify_violation(
        client, trade, order_type,
        quantity=new_quantity if new_quantity is not None else trade.order.totalQuantity,
        price=new_price if new_price is not None else trade.order.lmtPrice,
    )
    if bankroll_violation:
        output("error", f"{bankroll_violation['message']} (order not modified).")
        return

    if overnight is not None:
        from utils.overnight_orders import supports_include_overnight
        routed = _order_routes_overnight(trade)
        # Exchange cannot change on a live order. includeOvernight, when the
        # client encodes it, stays on SMART and is a normal modify.
        if not supports_include_overnight() and overnight is True and not routed:
            _replace_for_overnight_route(
                client, trade, order_id=order_id, perm_id=perm_id,
                new_price=new_price, new_quantity=new_quantity,
                outside_rth=outside_rth, enable=True,
            )
        if not supports_include_overnight() and overnight is False and routed:
            _replace_for_overnight_route(
                client, trade, order_id=order_id, perm_id=perm_id,
                new_price=new_price, new_quantity=new_quantity,
                outside_rth=outside_rth, enable=False,
            )

    # Capture IB error events during the modify attempt
    error_msgs = []
    def on_error(reqId, errorCode, errorString, advancedOrderRejectJson=""):
        if reqId == trade.order.orderId or reqId == -1:
            error_msgs.append((errorCode, errorString))

    client.ib.errorEvent += on_error

    old_price = trade.order.lmtPrice
    old_quantity = trade.order.totalQuantity
    applied_price = old_price
    if new_price is not None:
        trade.order.lmtPrice = new_price
        applied_price = new_price
    if new_quantity is not None:
        trade.order.totalQuantity = new_quantity
    if outside_rth is not None:
        trade.order.outsideRth = outside_rth
    if overnight is not None:
        from utils.overnight_orders import supports_include_overnight
        if supports_include_overnight():
            trade.order.includeOvernight = bool(overnight)

    # Clear VOL-related fields to prevent IB error 321 on non-VOL orders.
    # IB populates these on open order snapshots; re-submitting them on a
    # LMT order causes "VOL order requires non-negative floating point value".
    if order_type not in ("VOL",):
        trade.order.volatility = 1.7976931348623157e+308  # IB sentinel = unset
        trade.order.volatilityType = 2147483647            # IB sentinel = unset

    # Ensure NonGuaranteed is set for combo/BAG orders.
    # IB's open order snapshot may strip smartComboRoutingParams;
    # re-submitting without it causes "Missing or invalid NonGuaranteed value".
    if trade.contract.secType == "BAG":
        from ib_insync import TagValue
        trade.order.smartComboRoutingParams = [TagValue("NonGuaranteed", "1")]

    # R-428: a modify RE-TRANSMITS the order, so the server-side caps apply
    # here and not only in the FastAPI caller (`check_modify_limits`). The
    # script is directly invocable on the host, and a guard that lives in the
    # caller rather than at the placement funnel is the exact inversion
    # ib_place_order.py was restructured to avoid.
    from order_limits import check_order_limits, check_quantity_limit, contract_limit_shape

    # A BAG's leg detail (strikes, ratios) is not derivable here — a
    # `comboLeg` carries a conId, not a strike — and `check_order_limits`
    # fails CLOSED on a combo whose legs it cannot read. Refusing every
    # combo at the transport would break legitimate placement, so the funnel
    # applies the bound it CAN compute (the stricter contract-quantity cap,
    # which is the fat-finger class) and leaves the leg-ratio and max-loss
    # branches to the caller, which has the legs. R-427/R-428.
    if trade.contract.secType == "BAG":
        violation = check_quantity_limit(trade.order.totalQuantity)
    else:
        violation = check_order_limits({
            **contract_limit_shape(trade.contract),
            "quantity": trade.order.totalQuantity,
            "symbol": getattr(trade.contract, "symbol", ""),
            "limitPrice": getattr(trade.order, "lmtPrice", None),
        })
    if violation:
        output("error", f"{violation['message']} (order not modified).")
        return

    client.place_order(trade.contract, trade.order)

    # Wait for refreshed IB state to reflect the requested modify.
    confirmed_trade = None
    latest_trade = trade
    for _ in range(10):
        client.sleep(0.5)
        refreshed_trade = find_trade(client, order_id, perm_id)
        if refreshed_trade is not None:
            latest_trade = refreshed_trade
        if modify_is_confirmed(refreshed_trade, new_price, new_quantity, outside_rth, overnight):
            confirmed_trade = refreshed_trade
            break
        # Check for fatal errors (103=duplicate id, 201=rejected, 202=cancelled)
        fatal = [e for e in error_msgs if e[0] in (103, 201, 202)]
        if fatal:
            client.ib.errorEvent -= on_error
            output("error", f"IB rejected modify: {fatal[0][1]}")

    client.ib.errorEvent -= on_error

    if confirmed_trade is None:
        latest_status = latest_trade.orderStatus.status if latest_trade is not None else "Unknown"
        latest_price = latest_trade.order.lmtPrice if latest_trade is not None else None
        latest_quantity = json_number(latest_trade.order.totalQuantity) if latest_trade is not None else None
        output(
            "error",
            "Modify not confirmed by refreshed IB open orders",
            orderId=trade.order.orderId,
            requestedPrice=new_price,
            requestedQuantity=new_quantity,
            currentPrice=latest_price,
            currentQuantity=latest_quantity,
            finalStatus=latest_status,
        )

    final_status = confirmed_trade.orderStatus.status
    changes = []
    if new_price is not None and old_price != applied_price:
        changes.append(f"${old_price} → ${applied_price}")
    if new_quantity is not None and old_quantity != confirmed_trade.order.totalQuantity:
        changes.append(f"qty {old_quantity} → {confirmed_trade.order.totalQuantity}")
    if outside_rth is not None:
        changes.append("outside RTH updated")
    if overnight is not None:
        changes.append("overnight session updated")
    suffix = f": {', '.join(changes)}" if changes else ""
    output("ok", f"Order modified{suffix}",
           orderId=trade.order.orderId, oldPrice=old_price,
           newPrice=applied_price, oldQuantity=json_number(old_quantity),
           newQuantity=json_number(confirmed_trade.order.totalQuantity), finalStatus=final_status)


def main():
    parser = argparse.ArgumentParser(description="Cancel or modify IB orders")
    sub = parser.add_subparsers(dest="action", required=True)

    cancel_p = sub.add_parser("cancel")
    cancel_p.add_argument("--order-id", type=int, default=0)
    cancel_p.add_argument("--perm-id", type=int, default=0)
    cancel_p.add_argument("--host", default=DEFAULT_HOST)
    cancel_p.add_argument("--port", type=int, default=DEFAULT_PORT)

    modify_p = sub.add_parser("modify")
    modify_p.add_argument("--order-id", type=int, default=0)
    modify_p.add_argument("--perm-id", type=int, default=0)
    modify_p.add_argument("--new-price", type=float)
    modify_p.add_argument("--new-quantity", type=int)
    modify_p.add_argument("--outside-rth", action="store_true", default=None,
                          help="Allow order to fill outside regular trading hours")
    modify_p.add_argument("--no-outside-rth", dest="outside_rth", action="store_false",
                          help="Restrict order to regular trading hours only")
    modify_p.add_argument("--overnight", action="store_true", default=None,
                          help="Route a stock limit order through the overnight session")
    modify_p.add_argument("--no-overnight", dest="overnight", action="store_false",
                          help="Remove overnight-session routing")
    modify_p.add_argument("--host", default=DEFAULT_HOST)
    modify_p.add_argument("--port", type=int, default=DEFAULT_PORT)

    args = parser.parse_args()

    if args.order_id == 0 and args.perm_id == 0:
        output("error", "Must provide --order-id or --perm-id")

    client = IBClient()
    try:
        client.connect(host=args.host, port=args.port, client_id="auto")
    except Exception as e:
        output("error", f"IB connection failed: {e}")

    try:
        if args.action == "cancel":
            cancel_order(client, args.order_id, args.perm_id,
                         args.host, args.port)
        elif args.action == "modify":
            modify_order(client, args.order_id, args.perm_id, args.new_price,
                         args.host, args.port, outside_rth=args.outside_rth,
                         new_quantity=args.new_quantity, overnight=args.overnight)
    finally:
        client.disconnect()


if __name__ == "__main__":
    main()
