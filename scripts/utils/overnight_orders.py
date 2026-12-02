"""IBKR overnight session (20:00-03:50 ET) for stock limit orders.

ib_insync 0.9.86 has no ``Order.includeOvernight`` field (that flag needs
server version 189, which this client does not encode). When the installed
Order class grows the field, route with ``includeOvernight=True`` on SMART.
Until then, qualify SMART and set the contract exchange to ``OVERNIGHT``.

IB accepts overnight stock orders as LMT with TIF DAY or GTC only.
"""
from __future__ import annotations

OVERNIGHT_EXCHANGE = "OVERNIGHT"
_STOCK_SECS = frozenset({"STK", "STOCK"})
_OVERNIGHT_TIFS = frozenset({"DAY", "GTC"})


def supports_include_overnight() -> bool:
    """True when the installed Order dataclass encodes includeOvernight."""
    try:
        from ib_insync.order import Order
    except ImportError:
        return False
    fields = getattr(Order, "__dataclass_fields__", None) or {}
    return "includeOvernight" in fields


def overnight_requested(params: dict) -> bool:
    """Explicit caller flag. ``overnight`` wins over ``includeOvernight``.

    Omitted means not requested. The place route auto-defaults the flag
    before this runs, so an explicit false stays false.
    """
    if not isinstance(params, dict):
        return False
    if "overnight" in params and params.get("overnight") is not None:
        return bool(params.get("overnight"))
    if "includeOvernight" in params and params.get("includeOvernight") is not None:
        return bool(params.get("includeOvernight"))
    return False


def validate_overnight_order(*, sec_type: str, order_type: str, tif: str) -> str | None:
    """None when the order may use the overnight session, else a clear error."""
    if str(sec_type or "").upper() not in _STOCK_SECS:
        return "Overnight session is stock (STK) orders only"
    if str(order_type or "").upper() != "LMT":
        return "Overnight session supports limit (LMT) orders only"
    if str(tif or "").upper() not in _OVERNIGHT_TIFS:
        return "Overnight session supports TIF DAY or GTC only"
    return None


def route_overnight(contract, order) -> str:
    """Apply overnight routing. Returns ``includeOvernight`` or ``OVERNIGHT``."""
    if supports_include_overnight():
        order.includeOvernight = True
        return "includeOvernight"
    contract.exchange = OVERNIGHT_EXCHANGE
    return OVERNIGHT_EXCHANGE
