"""Tests for ib_order_manage.py — mocks IBClient connection."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch, PropertyMock

import pytest

# Add scripts dir to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from ib_order_manage import find_trade, cancel_order, modify_order, output


# ─── Helpers ────────────────────────────────────────────

def make_trade(order_id=10, perm_id=12345, status="Submitted", order_type="LMT", lmt_price=22.50):
    trade = MagicMock()
    trade.order.orderId = order_id
    trade.order.permId = perm_id
    trade.order.orderType = order_type
    trade.order.lmtPrice = lmt_price
    trade.order.totalQuantity = 50
    trade.order.outsideRth = False
    trade.order.clientId = 0
    trade.orderStatus.status = status
    trade.contract = MagicMock()
    return trade


class ErrorBus:
    """Minimal ib_insync-style event so tests can fire errorEvent handlers."""

    def __init__(self):
        self._handlers = []

    def __iadd__(self, handler):
        self._handlers.append(handler)
        return self

    def __isub__(self, handler):
        self._handlers = [h for h in self._handlers if h is not handler]
        return self

    def emit(self, req_id, error_code, error_string, extra=""):
        for handler in list(self._handlers):
            handler(req_id, error_code, error_string, extra)


def make_client(trades=None):
    client = MagicMock()
    client.get_open_orders.return_value = trades or []
    client.sleep = MagicMock()
    # Expose ib property for error event handling and clientId access
    client.ib = MagicMock()
    client.ib.client.clientId = 0
    client.ib.errorEvent = ErrorBus()
    return client


# ─── find_trade ─────────────────────────────────────────

class TestFindTrade:
    def test_find_by_perm_id(self):
        t = make_trade(order_id=10, perm_id=999)
        client = make_client([t])
        assert find_trade(client, 0, 999) is t

    def test_find_by_order_id(self):
        t = make_trade(order_id=42, perm_id=0)
        client = make_client([t])
        assert find_trade(client, 42, 0) is t

    def test_perm_id_preferred_over_order_id(self):
        t1 = make_trade(order_id=10, perm_id=100)
        t2 = make_trade(order_id=10, perm_id=200)
        client = make_client([t1, t2])
        assert find_trade(client, 10, 200) is t2

    def test_not_found(self):
        client = make_client([make_trade(order_id=10, perm_id=100)])
        assert find_trade(client, 99, 88) is None


# ─── cancel_order ───────────────────────────────────────

class TestCancelOrder:
    def test_cancel_success(self):
        t = make_trade(status="Submitted")
        t.orderStatus.status = "Submitted"

        def side_effect(order):
            t.orderStatus.status = "Cancelled"

        client = make_client([t])
        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        client.cancel_order.assert_called_once_with(t.order)

    def test_cancel_already_filled(self):
        t = make_trade(status="Filled")
        client = make_client([t])

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 1

    def test_cancel_not_found(self):
        client = make_client([])

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 99, 88, "127.0.0.1", 4001)
        assert exc.value.code == 1

    def test_a_stale_perm_id_never_cancels_another_order(self):
        """DS-2026-10-25-07: orderId is client-scoped; a permId miss must not
        fall back to whichever order shares the orderId."""
        other = make_trade(order_id=10, perm_id=777, status="Submitted")
        client = make_client([other])
        client.cancel_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 1
        client.cancel_order.assert_not_called()

    def test_cancel_reconnects_as_original_client_id(self):
        """When cancel script connects as clientId 0 but order was placed by clientId 9,
        it should disconnect + reconnect as clientId 9 before cancelling."""
        t = make_trade(status="Submitted")
        t.order.clientId = 9  # Order placed by different client

        def side_effect(order):
            t.orderStatus.status = "Cancelled"

        client = make_client([t])
        client.ib.client.clientId = 0  # Connected as clientId 0
        client.cancel_order = MagicMock(side_effect=side_effect)
        # After reconnect, find_trade should still find the trade
        client.get_open_orders.return_value = [t]

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        # Should have disconnected and reconnected as clientId 9
        client.disconnect.assert_called_once()
        client.connect.assert_called_once_with(host="127.0.0.1", port=4001, client_id=9)
        client.cancel_order.assert_called_once_with(t.order)

    def test_cancel_binds_manual_tws_orders_when_reconnecting_as_master(self):
        """Orders placed via the TWS GUI come back from IB with placeholder
        negative orderIds (e.g. -7). cancelOrder(orderId=-7) returns
        IB error 10147 unless reqAutoOpenOrders(True) was called first to
        bind manual orders to the master client. After reconnecting as
        clientId=0, the script MUST call reqAutoOpenOrders(True) before
        the cancel attempt — otherwise users can't cancel any
        TWS-GUI-placed order from the web UI.
        """
        t = make_trade(status="Submitted")
        t.order.orderId = -7
        t.order.clientId = 0  # Manual TWS placement reports clientId=0

        def side_effect(order):
            t.orderStatus.status = "Cancelled"

        # Script auto-allocated clientId=23; original_client_id=0 → reconnect.
        client = make_client([t])
        client.ib.client.clientId = 23
        client.cancel_order = MagicMock(side_effect=side_effect)
        client.get_open_orders.return_value = [t]

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 0, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        client.connect.assert_called_once_with(host="127.0.0.1", port=4001, client_id=0)
        # The actual fix: reqAutoOpenOrders(True) must fire after the
        # reconnect-as-master so IB binds the GUI order to this session.
        client.ib.reqAutoOpenOrders.assert_called_once_with(True)

    def test_cancel_same_client_id_no_reconnect(self):
        """When cancel script is already connected as the right clientId, no reconnect needed."""
        t = make_trade(status="Submitted")
        t.order.clientId = 0

        def side_effect(order):
            t.orderStatus.status = "Cancelled"

        client = make_client([t])
        client.ib.client.clientId = 0  # Same clientId
        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        client.disconnect.assert_not_called()

    def test_cancel_reports_error_on_pending_cancel_timeout(self, capsys):
        """When cancel request times out in PendingCancel state, report as error."""
        t = make_trade(status="Submitted")
        t.order.clientId = 0

        client = make_client([t])
        client.ib.client.clientId = 0
        # cancel_order is called but status stays PendingCancel
        def side_effect(order):
            t.orderStatus.status = "PendingCancel"
        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 1  # Error, not success
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "error"
        assert "PendingCancel" in data["message"]

    def test_cancel_succeeds_when_order_disappears_from_refreshed_open_orders(self, capsys):
        """IB may confirm a cancel by removing the order from refreshed open orders."""
        t = make_trade(status="Submitted")
        t.order.clientId = 0

        client = make_client()
        client.ib.client.clientId = 0
        client.get_open_orders.side_effect = [[t], []]
        client.cancel_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "ok"
        assert data["finalStatus"] == "Cancelled"

    def test_cancel_succeeds_when_ib_202_arrives_while_order_still_working(self, capsys):
        """IB error 202 is the cancel confirmation, not a rejection.

        Combo replace cancelled the BAG, got 202 while the snapshot still
        showed WORKING/PendingCancel, treated that as failure, and never
        placed the replacement. IB later pushed that the order was cancelled.
        """
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        client = make_client([t])
        client.ib.client.clientId = 0

        def side_effect(order):
            t.orderStatus.status = "PendingCancel"
            client.ib.errorEvent.emit(
                order.orderId, 202, "Order Canceled - reason:",
            )

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "ok"
        assert data["finalStatus"] == "Cancelled"

    def test_cancel_succeeds_on_broadcast_202(self, capsys):
        """REL-233 (R-634): a broadcast 202 (reqId=-1) confirms only via the
        refreshed trade snapshot showing this order Cancelled."""
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        client = make_client([t])
        client.ib.client.clientId = 0

        def side_effect(order):
            t.orderStatus.status = "Cancelled"
            client.ib.errorEvent.emit(-1, 202, "Order Canceled - reason:")

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "ok"

    def test_cancel_broadcast_202_with_working_refresh_is_not_cancelled(self, capsys):
        """REL-233 (R-634): a broadcast 202 for a DIFFERENT order on the same
        clientId must not confirm this cancel while the refreshed trade is
        still Submitted — /orders/replace would place on top of a working
        order (doubled live exposure)."""
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        client = make_client([t])
        client.ib.client.clientId = 0

        def side_effect(order):
            client.ib.errorEvent.emit(-1, 202, "Order Canceled - reason:")

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 1
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "error"
        assert "Submitted" in data["message"]

    def test_cancel_still_errors_on_201_reject(self, capsys):
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        client = make_client([t])
        client.ib.client.clientId = 0

        def side_effect(order):
            client.ib.errorEvent.emit(
                order.orderId, 201, "Order rejected - reason: cannot cancel",
            )

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        assert exc.value.code == 1
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "error"
        assert "cannot cancel" in data["message"]


# ─── cancel outcome (§1#1: absence is not Cancelled) ────

def make_execution(perm_id=12345, order_id=10, shares=50, exec_id="e1", sec_type="STK", client_id=0):
    fill = MagicMock()
    fill.execution.permId = perm_id
    fill.execution.orderId = order_id
    fill.execution.clientId = client_id
    fill.execution.shares = shares
    fill.execution.execId = exec_id
    fill.contract.secType = sec_type
    return fill


def _gone_after_cancel(t, executions=None, executions_error=None):
    """Order vanishes from refreshed openTrades() after cancelOrder."""
    t.order.clientId = 0
    t.contract.secType = "STK"
    t.fills = []
    t.orderStatus.filled = 0
    client = make_client()
    client.ib.client.clientId = 0
    client.get_open_orders.side_effect = [[t], [], [], []]
    client.cancel_order = MagicMock()
    if executions_error is not None:
        client.get_executions.side_effect = executions_error
    else:
        client.get_executions.return_value = executions or []
    return client


class TestCancelOutcomeFromExecutions:
    def test_order_gone_with_full_execution_is_filled_not_cancelled(self, capsys):
        t = make_trade(status="Submitted")
        client = _gone_after_cancel(t, [make_execution(shares=50)])

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert exc.value.code == 1
        assert data["status"] == "error"
        assert data["cancelOutcome"] == "filled"
        assert data["finalStatus"] == "Filled"

    def test_order_gone_with_partial_execution_is_partial(self, capsys):
        t = make_trade(status="Submitted")
        client = _gone_after_cancel(t, [make_execution(shares=20)])

        with pytest.raises(SystemExit):
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert data["cancelOutcome"] == "partially_filled_then_cancelled"
        assert data["filledQuantity"] == 20

    def test_execution_for_another_order_does_not_count(self, capsys):
        t = make_trade(status="Submitted")
        client = _gone_after_cancel(t, [make_execution(perm_id=999, order_id=11, shares=50)])

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert exc.value.code == 0
        assert data["cancelOutcome"] == "cancelled"
        assert data["finalStatus"] == "Cancelled"

    def test_duplicate_exec_ids_count_once(self, capsys):
        t = make_trade(status="Submitted")
        dup = make_execution(shares=20, exec_id="x1")
        t_fill = make_execution(shares=20, exec_id="x1")
        client = _gone_after_cancel(t, [dup])
        t.fills = [t_fill]

        with pytest.raises(SystemExit):
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert data["cancelOutcome"] == "partially_filled_then_cancelled"
        assert data["filledQuantity"] == 20

    def test_unreadable_executions_is_unknown_not_cancelled(self, capsys):
        t = make_trade(status="Submitted")
        client = _gone_after_cancel(t, executions_error=RuntimeError("socket closed"))

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert exc.value.code == 1
        assert data["status"] == "error"
        assert data["cancelOutcome"] == "unknown"
        assert "socket closed" in data["message"]

    def test_refreshed_filled_status_ends_the_wait_as_filled(self, capsys):
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        t.fills = []
        client = make_client([t])
        client.get_executions.return_value = []

        def side_effect(order):
            t.orderStatus.status = "Filled"
            t.orderStatus.filled = 50

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert exc.value.code == 1
        assert data["cancelOutcome"] == "filled"
        assert client.sleep.call_count == 1

    def test_targeted_202_with_execution_is_partial(self, capsys):
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        t.fills = []
        t.orderStatus.filled = 0
        client = make_client([t])
        client.get_executions.return_value = [make_execution(shares=5)]

        def side_effect(order):
            t.orderStatus.status = "PendingCancel"
            client.ib.errorEvent.emit(order.orderId, 202, "Order Canceled - reason:")

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit):
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert data["cancelOutcome"] == "partially_filled_then_cancelled"

    def test_cancelled_status_with_broker_filled_qty_is_partial(self, capsys):
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        t.fills = []
        client = make_client([t])
        client.get_executions.return_value = []

        def side_effect(order):
            t.orderStatus.status = "Cancelled"
            t.orderStatus.filled = 7

        client.cancel_order = MagicMock(side_effect=side_effect)

        with pytest.raises(SystemExit):
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert data["cancelOutcome"] == "partially_filled_then_cancelled"
        assert data["filledQuantity"] == 7

    def test_already_cancelled_reports_its_outcome(self, capsys):
        t = make_trade(status="Cancelled")
        t.fills = []
        t.orderStatus.filled = 0
        client = make_client([t])
        client.get_executions.return_value = [make_execution(shares=3)]

        with pytest.raises(SystemExit) as exc:
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert exc.value.code == 1
        assert "already Cancelled" in data["message"]
        assert data["cancelOutcome"] == "partially_filled_then_cancelled"
        client.cancel_order.assert_not_called()

    def test_timeout_reports_still_working(self, capsys):
        t = make_trade(status="Submitted")
        t.order.clientId = 0
        client = make_client([t])
        client.cancel_order = MagicMock()

        with pytest.raises(SystemExit):
            cancel_order(client, 10, 12345, "127.0.0.1", 4001)
        data = json.loads(capsys.readouterr().out)
        assert data["cancelOutcome"] == "still_working"


class TestClassifyCancel:
    def test_table(self):
        from ib_order_manage import classify_cancel
        from utils.ib_order_status import CancelOutcome as C

        assert classify_cancel("Submitted", gone=False, acked=False, filled=0, total=10) is C.STILL_WORKING
        assert classify_cancel("PendingCancel", gone=False, acked=False, filled=None, total=10) is C.STILL_WORKING
        assert classify_cancel("Filled", gone=True, acked=False, filled=None, total=10) is C.FILLED
        assert classify_cancel("Submitted", gone=True, acked=False, filled=None, total=10) is C.UNKNOWN
        assert classify_cancel("Submitted", gone=True, acked=False, filled=0, total=10) is C.CANCELLED
        assert classify_cancel("Submitted", gone=True, acked=False, filled=10, total=10) is C.FILLED
        assert classify_cancel("Cancelled", gone=False, acked=False, filled=4, total=10) is C.PARTIALLY_FILLED_THEN_CANCELLED
        assert classify_cancel("Inactive", gone=False, acked=False, filled=0, total=10) is C.CANCELLED
        assert classify_cancel("PendingCancel", gone=False, acked=True, filled=0, total=10) is C.CANCELLED


# ─── modify_order ───────────────────────────────────────

class TestModifyOrder:
    def test_modify_success(self):
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 0
        assert t.order.lmtPrice == 22.50
        client.place_order.assert_called_once_with(t.contract, t.order)

    def test_modify_non_lmt_fails(self):
        t = make_trade(status="Submitted", order_type="MKT")
        client = make_client([t])

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 1

    def test_modify_already_filled(self):
        t = make_trade(status="Filled", order_type="LMT")
        client = make_client([t])

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 1

    def test_modify_zero_price_fails(self):
        t = make_trade(status="Submitted", order_type="LMT")
        client = make_client([t])

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 0, "127.0.0.1", 4001)
        assert exc.value.code == 1

    def test_modify_not_found(self, capsys):
        client = make_client([])

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 99, 88, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 1
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "error"
        assert "no longer working" in data["message"].lower()

    def test_modify_stp_lmt_allowed(self):
        t = make_trade(status="Submitted", order_type="STP LMT", lmt_price=18.00)
        confirmed = make_trade(status="Submitted", order_type="STP LMT", lmt_price=19.00)
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 19.00, "127.0.0.1", 4001)
        assert exc.value.code == 0
        assert t.order.lmtPrice == 19.00

    def test_modify_quantity_success(self):
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.order.totalQuantity = 50
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        confirmed.order.totalQuantity = 75
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 20.00, "127.0.0.1", 4001, new_quantity=75)
        assert exc.value.code == 0
        assert t.order.totalQuantity == 75
        client.place_order.assert_called_once_with(t.contract, t.order)

    def test_modify_errors_when_refreshed_order_keeps_old_price(self, capsys):
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        stale = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        client = make_client()
        client.get_open_orders.side_effect = [[t]] + [[stale]] * 10
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "error"
        assert "not confirmed" in data["message"].lower()
        assert data["currentPrice"] == 20.00

    def test_modify_with_outside_rth_sets_flag(self):
        """When outside_rth=True, the order's outsideRth attribute should be set to True."""
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.order.outsideRth = False  # Default
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        confirmed.order.outsideRth = True
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001, outside_rth=True)
        assert exc.value.code == 0
        assert t.order.outsideRth is True
        assert t.order.lmtPrice == 22.50
        client.place_order.assert_called_once_with(t.contract, t.order)

    def test_modify_without_outside_rth_preserves_flag(self):
        """When outside_rth is not set, the order's existing outsideRth should be preserved."""
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.order.outsideRth = False
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        confirmed.order.outsideRth = False
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 0
        assert t.order.outsideRth is False  # Preserved, not changed

    def test_modify_outside_rth_false_clears_flag(self):
        """When outside_rth=False explicitly, clear the outsideRth flag even if it was True."""
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.order.outsideRth = True  # Was previously set
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        confirmed.order.outsideRth = False
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001, outside_rth=False)
        assert exc.value.code == 0
        assert t.order.outsideRth is False

    def test_modify_bag_order_sets_non_guaranteed(self):
        """Modifying a BAG/combo order must set NonGuaranteed to prevent IB rejection."""
        from ib_insync import TagValue
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.contract.secType = "BAG"
        t.order.smartComboRoutingParams = None  # IB snapshot may strip this
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        confirmed.contract.secType = "BAG"
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 0
        assert t.order.smartComboRoutingParams == [TagValue("NonGuaranteed", "1")]

    def test_modify_non_bag_order_does_not_set_non_guaranteed(self):
        """Non-BAG orders should not get NonGuaranteed params."""
        t = make_trade(status="Submitted", order_type="LMT", lmt_price=20.00)
        t.contract.secType = "OPT"
        t.order.smartComboRoutingParams = None
        confirmed = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
        client = make_client()
        client.get_open_orders.side_effect = [[t], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, 22.50, "127.0.0.1", 4001)
        assert exc.value.code == 0
        assert t.order.smartComboRoutingParams is None


# ─── output ─────────────────────────────────────────────

class TestOutput:
    def test_output_ok(self, capsys):
        with pytest.raises(SystemExit) as exc:
            output("ok", "done")
        assert exc.value.code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "ok"
        assert data["message"] == "done"

    def test_output_error(self, capsys):
        with pytest.raises(SystemExit) as exc:
            output("error", "fail")
        assert exc.value.code == 1
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["status"] == "error"

    def test_output_extra_fields(self, capsys):
        with pytest.raises(SystemExit) as exc:
            output("ok", "done", orderId=42, newPrice=22.5)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["orderId"] == 42
        assert data["newPrice"] == 22.5


# ─── DS-2026-10-24-01 / -03: the modified order is the validated one ──────

class TestModifyIdentityAndFutureNotional:
    @pytest.fixture(autouse=True)
    def _no_halt(self, monkeypatch):
        monkeypatch.setitem(
            sys.modules, "trading_halt",
            type("T", (), {"is_trading_halted": staticmethod(lambda: False),
                           "get_halt_state": staticmethod(lambda: {})}),
        )

    def test_modify_by_perm_id_does_not_fall_back_to_order_id(self, capsys):
        other = make_trade(order_id=10, perm_id=555)
        client = make_client([other])
        client.place_order = MagicMock()

        with pytest.raises(SystemExit):
            modify_order(client, 10, 12345, 22.0, "127.0.0.1", 4001)

        client.place_order.assert_not_called()
        assert json.loads(capsys.readouterr().out)["status"] == "error"

    def _future(self, multiplier):
        trade = make_trade(order_id=10, perm_id=12345, lmt_price=4000.0)
        trade.order.totalQuantity = 1
        trade.contract.secType = "FUT"
        trade.contract.symbol = "ES"
        trade.contract.multiplier = multiplier
        return trade

    def test_future_modify_is_priced_with_the_contract_multiplier(self, capsys, monkeypatch):
        # 1 x 4000 x 1000 = $4M, under a $1M cap only when priced at 100.
        monkeypatch.setenv("RADON_MAX_ORDER_NOTIONAL", "1000000")
        client = make_client([self._future("1000")])
        client.place_order = MagicMock()

        with pytest.raises(SystemExit):
            modify_order(client, 10, 12345, 4000.0, "127.0.0.1", 4001)

        client.place_order.assert_not_called()
        assert json.loads(capsys.readouterr().out)["status"] == "error"

    def test_future_without_a_multiplier_is_refused(self, capsys):
        client = make_client([self._future("")])
        client.place_order = MagicMock()

        with pytest.raises(SystemExit):
            modify_order(client, 10, 12345, 1.0, "127.0.0.1", 4001)

        client.place_order.assert_not_called()


def _stk_fill(shares, exec_id="e1", perm_id=12345):
    fill = MagicMock()
    fill.execution.permId = perm_id
    fill.execution.shares = shares
    fill.execution.execId = exec_id
    fill.execution.orderId = 10
    fill.execution.clientId = 0
    fill.contract.secType = "STK"
    return fill


def _overnight_stock(**kwargs):
    trade = make_trade(status="Submitted", order_type="LMT", lmt_price=22.50)
    trade.order.action = "SELL"
    trade.order.tif = "DAY"
    trade.order.totalQuantity = 100
    trade.orderStatus.filled = 0
    trade.fills = []
    trade.contract.secType = "STK"
    trade.contract.symbol = "SQQQ"
    trade.contract.exchange = "SMART"
    for key, value in kwargs.items():
        setattr(trade.order if key != "exchange" else trade.contract, key, value)
    return trade


class TestOvernightModify:
    def _client(self, trade, placed_status="Submitted"):
        client = make_client()
        client.get_open_orders.side_effect = [[trade], []]
        client.get_executions.return_value = []
        placed = MagicMock()
        placed.orderStatus.status = placed_status
        placed.order.orderId = 77
        placed.order.permId = 7700
        client.place_order.return_value = placed
        qualified = MagicMock()
        qualified.exchange = "SMART"
        client.qualify_contracts.return_value = [qualified]
        return client, qualified

    def test_adding_overnight_cancels_and_replaces(self, capsys, monkeypatch):
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        client, qualified = self._client(trade)

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["replaced"] is True
        assert data["replacement"] == "cancel-and-replace"
        assert "Cancelled and replaced" in data["message"]
        assert "Quantity, limit, and TIF kept" in data["message"]
        client.cancel_order.assert_called_once()
        placed_contract, placed_order = client.place_order.call_args.args
        assert placed_contract is qualified
        assert qualified.exchange == "OVERNIGHT"
        assert placed_order.action == "SELL"
        assert placed_order.totalQuantity == 100
        assert placed_order.lmtPrice == 22.50
        assert placed_order.tif == "DAY"
        assert client.place_order.call_count == 1

    def test_explicit_new_quantity_is_the_replacement_size(self, capsys, monkeypatch):
        """T-621: a quantity edit that rides the overnight replace is the new
        total, not the resting 100. Dropping ``new_quantity`` from the
        intended size left the fill-during-cancel cases green.
        """
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        client, _qualified = self._client(trade)

        with pytest.raises(SystemExit) as exc:
            modify_order(
                client, 10, 12345, None, "localhost", 4001,
                new_quantity=40, overnight=True,
            )
        assert exc.value.code == 0
        _placed_contract, placed_order = client.place_order.call_args.args
        assert placed_order.totalQuantity == 40
        assert client.place_order.call_count == 1
        assert json.loads(capsys.readouterr().out)["replaced"] is True

    def test_fills_that_cover_the_new_quantity_transmit_nothing(self, capsys, monkeypatch):
        """T-621: the operator's new total can already be filled by the time
        the cancel settles, even though the original 100-lot is not. That
        is not a zero-quantity replacement.
        """
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        client, _qualified = self._client(trade)
        client.get_executions.return_value = [_stk_fill(shares=40, exec_id="covered-new-total")]

        with pytest.raises(SystemExit) as exc:
            modify_order(
                client, 10, 12345, None, "localhost", 4001,
                new_quantity=40, overnight=True,
            )
        assert exc.value.code == 1
        client.place_order.assert_not_called()
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "error"
        assert data.get("cancelled") is True
        assert "No remaining quantity" in data["message"]

    def test_fill_during_cancel_sizes_the_replacement(self, capsys, monkeypatch):
        """R-750 / REL-339: a fill that lands while the cancel is in flight
        must shrink the replacement. The pre-cancel snapshot still says 0.
        """
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        client, _qualified = self._client(trade)
        client.get_executions.return_value = [_stk_fill(shares=40, exec_id="fill-during-cancel")]

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 0
        _placed_contract, placed_order = client.place_order.call_args.args
        assert placed_order.totalQuantity == 60
        assert client.place_order.call_count == 1
        data = json.loads(capsys.readouterr().out)
        assert data["replaced"] is True

    def test_cancelled_snapshot_with_a_fill_does_not_replace_the_original_size(
        self, capsys, monkeypatch,
    ):
        """A Cancelled row still on the open-order snapshot is not a zero fill."""
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        cancelled = _overnight_stock()
        cancelled.orderStatus.status = "Cancelled"
        cancelled.orderStatus.filled = 40
        client, _qualified = self._client(trade)
        client.get_open_orders.side_effect = [[trade], [cancelled]]

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 0
        _placed_contract, placed_order = client.place_order.call_args.args
        assert placed_order.totalQuantity == 60
        assert json.loads(capsys.readouterr().out)["replaced"] is True

    def test_unreadable_fills_do_not_transmit_a_replacement(self, capsys, monkeypatch):
        """An unreadable execution book is not zero. Do not send the old size."""
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: False)
        trade = _overnight_stock()
        cancelled = _overnight_stock()
        cancelled.orderStatus.status = "Cancelled"
        cancelled.orderStatus.filled = 0
        client, _qualified = self._client(trade)
        client.get_open_orders.side_effect = [[trade], [cancelled]]
        client.get_executions.side_effect = RuntimeError("executions unavailable")

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 1
        client.place_order.assert_not_called()
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "error"
        assert data.get("cancelled") is True

    def test_include_overnight_modifies_in_place(self, monkeypatch):
        monkeypatch.setattr("utils.overnight_orders.supports_include_overnight", lambda: True)
        trade = _overnight_stock()
        confirmed = _overnight_stock()
        confirmed.order.includeOvernight = True
        confirmed.order.lmtPrice = 22.50
        client = make_client()
        client.get_open_orders.side_effect = [[trade], [confirmed]]
        client.place_order = MagicMock()

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 0
        assert trade.order.includeOvernight is True
        client.cancel_order.assert_not_called()
        client.place_order.assert_called_once_with(trade.contract, trade.order)

    def test_stop_limit_is_rejected_without_cancel(self, capsys):
        trade = _overnight_stock()
        trade.order.orderType = "STP LMT"
        client, _qualified = self._client(trade)

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 1
        assert "limit" in json.loads(capsys.readouterr().out)["message"].lower()
        client.cancel_order.assert_not_called()
        client.place_order.assert_not_called()

    def test_option_is_rejected_without_cancel(self, capsys):
        trade = _overnight_stock()
        trade.contract.secType = "OPT"
        client, _qualified = self._client(trade)

        with pytest.raises(SystemExit) as exc:
            modify_order(client, 10, 12345, None, "localhost", 4001, overnight=True)
        assert exc.value.code == 1
        assert "stock" in json.loads(capsys.readouterr().out)["message"].lower()
        client.cancel_order.assert_not_called()
