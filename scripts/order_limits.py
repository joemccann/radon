#!/usr/bin/env python3
"""Server-side order limits — fat-finger bounds (REL-005 / R-002).

Before this module the only bounds between ANY caller and IB were
``quantity > 0`` and ``limitPrice > 0``. These are static authoritative
caps enforced at the placement funnel (``ib_place_order.place_order``)
and mirrored at the FastAPI routes for fast refusal; the client-side
risk UI remains a display, never the enforcement.

Operator-tunable (read at call time so operators can adjust without restart)
through ``app_preferences``, which resolves DB row > env var > code default
and discards any stored value outside the declared hard band:
  RADON_MAX_ORDER_QTY        max contracts per option order   (default 500)
  RADON_MAX_STOCK_ORDER_QTY  max shares per stock order       (default 10_000)
  RADON_MAX_ORDER_NOTIONAL   max $ per order (qty×price×mult) (default 250_000)
  RADON_MAX_COMBO_LOSS_DOLLARS combo worst-case loss cap     (default 10_000_000)
  RADON_MAX_ORDERS_PER_MIN   max accepted placements per min  (default 10)

These are deliberately generous ceilings that normal Radon trading never
touches (typical position: tens of contracts, ~$40k) — they exist to stop
the 10x/100x fat-finger and the runaway automation loop, not to encode
Kelly policy (that stays in the evaluation pipeline).
"""

from __future__ import annotations

import math
from typing import Any, Optional

try:  # scripts/ on sys.path (subprocess scripts, pytest)
    import app_preferences
except ImportError:  # imported as scripts.order_limits from the repo root
    from scripts import app_preferences

_OPTION_MULTIPLIER = 100
_MAX_COMBO_LEGS = 8
_MAX_COMBO_RATIO = 100
_COMBO_ACTIONS = frozenset({"BUY", "SELL"})


def max_order_qty() -> int:
    """Contract cap for options/combos (shares use max_stock_order_qty)."""
    return app_preferences.get_int("RADON_MAX_ORDER_QTY")


def max_stock_order_qty() -> int:
    """Share cap for stock orders — shares run larger than contracts, and
    the notional cap is the binding constraint anyway."""
    return app_preferences.get_int("RADON_MAX_STOCK_ORDER_QTY")


def max_order_notional() -> float:
    return app_preferences.get_float("RADON_MAX_ORDER_NOTIONAL")


def max_combo_loss_dollars() -> float:
    """Assignment/width fat-finger for combos. Distinct from
    RADON_MAX_ORDER_NOTIONAL, which is qty × limit × multiplier (the number
    the order ticket labels "notional"). A 100-lot $200 short put is $2M of
    assignment and $4.7k of debit; mixing those dollars refused a live
    risk-reversal (2026-08-21)."""
    return app_preferences.get_float("RADON_MAX_COMBO_LOSS_DOLLARS")


def max_orders_per_min() -> int:
    return app_preferences.get_int("RADON_MAX_ORDERS_PER_MIN")


def _finite(value: Any) -> Optional[float]:
    """float(value) when it is a finite number; None otherwise (RC-D4).

    NaN passes every ``>`` cap comparison and an unparseable string used to
    coerce to 0/None and silently skip the dollar bounds.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _carries_option_fields(leg: dict) -> bool:
    """True when a leg supplies the option coordinates the placer needs.

    ``ib_place_order`` builds EVERY combo leg through
    ``resolve_option_contract(symbol, expiry, strike, right)`` and sends the
    envelope as a BAG; no leg's ``sec_type`` is ever read there. So these
    three fields, not the label, say what IB will actually receive.

    A MEANINGFUL value, not a present key: ``ib_orders`` serializes a real
    resolved share leg with ``strike: 0.0`` and empty expiry and right, and
    reading mere presence demoted a genuine covered combo to an unpriceable
    option (pinned by
    ``scripts/api/tests/test_modify_snapshot_contract_shape.py``). A strike of
    zero is no strike, and the placer could not build an option from it
    either.
    """
    if str(leg.get("expiry") or "").strip():
        return True
    if str(leg.get("right") or "").strip():
        return True
    strike = _finite(leg.get("strike"))
    return strike is not None and strike > 0


def _is_stk_leg(leg: dict) -> bool:
    """True only for a GENUINE stock leg: labelled STK and carrying none of
    the option coordinates. A caller-supplied label alone must not exempt a
    leg from the option risk pricing that is the only gate on combo worst
    case — the buy-write's real share leg (no expiry/strike/right) still is
    exempt, which is the documented RC-D2 case."""
    if str(leg.get("sec_type") or leg.get("secType") or "").upper() != "STK":
        return False
    return not _carries_option_fields(leg)


def _expiry_bounds(raw: Any) -> Optional[tuple[str, str]]:
    """Earliest and latest ``YYYYMMDD`` day a raw expiry can denote.

    IB accepts both ``YYYYMMDD`` and the month-only ``YYYYMM``, and the legs
    are caller-composed, so the two precisions have to be compared on a common
    scale instead of as raw strings. ``None`` when no expiry is supplied.
    """
    cleaned = str(raw or "").replace("-", "").strip()
    if not cleaned.isdigit():
        return None
    if len(cleaned) == 8:
        return cleaned, cleaned
    if len(cleaned) == 6:
        return cleaned + "01", cleaned + "31"
    return None


def _long_covers_short(long_expiry: Any, short_expiry: Any) -> bool:
    """True when a long leg can stand as cover for a short leg.

    A long only covers a short that expires no LATER than it does. The long
    calendar is the covered orientation and keeps its zero width. In the
    reverse orientation the short outlives the long, so from the long's expiry
    onward the short stands alone and must keep the strike proxy this module
    already applies to an unpaired short.

    Cover must be PROVEN, because the caller composes these fields: the long's
    earliest possible day has to be on or after the short's latest possible
    one. A month-only long against a later dated short, and a long with no
    expiry against a dated short, both fail that test -- reading them as cover
    is how a reverse calendar buys back its zero width.

    The one permissive case is legs carrying no expiry on EITHER side, the
    legacy shape of a snapshot BAG and of an exit order whose expiry could not
    be resolved. Those keep the previous expiry-blind pairing so a resize of an
    order IB already holds is not refused.
    """
    long_bounds = _expiry_bounds(long_expiry)
    short_bounds = _expiry_bounds(short_expiry)
    if long_bounds is None and short_bounds is None:
        return True
    if long_bounds is None or short_bounds is None:
        return False
    return long_bounds[0] >= short_bounds[1]


def _combo_risk_per_unit(legs: Any, *, reverse: bool = False) -> Optional[float]:
    """Worst-case loss of ONE combo unit, in dollars; None when unpriceable.

    Shorts are paired against longs of the same right — the nearest strike
    first, so the residual width is the conservative one — and a paired short
    risks only the width. Pairing deliberately spans expiries, because a long
    calendar's long leg does cover its short and grouping by expiry would price
    every index calendar off the strike and refuse it. It spans them in ONE
    direction only: see ``_long_covers_short``.

    An unpaired short put's max loss IS its strike. An unpaired short call's
    is unbounded, so the strike stands in as a documented margin proxy — not a
    true bound, but a number in the right order of magnitude, which is the
    whole point of the cap.

    ``reverse`` inverts each leg's side, for a SELL BAG envelope: IB flips
    every leg of a combo sold short, so a SELL envelope of BUY legs is short
    at the broker. Reading the leg action alone priced it at $0. A leg with
    no action at all keeps its existing "long" meaning.
    """
    if not isinstance(legs, list) or not legs:
        return None

    by_right: dict[str, dict[str, list[tuple[float, Any]]]] = {}
    for leg in legs:
        if not isinstance(leg, dict):
            return None
        if _is_stk_leg(leg):
            # RC-D2: a stock leg has no strike to pair, but it must not null
            # the whole computation — the option legs' worst case still gets
            # priced (the buy-write's short call used to skip the loss cap).
            continue
        strike = _finite(leg.get("strike") or 0)
        try:
            ratio = int(leg.get("ratio", 1) or 1)
        except (TypeError, ValueError):
            return None
        if strike is None or strike <= 0 or ratio <= 0:
            return None
        right = str(leg.get("right") or "").upper()[:1]
        action = str(leg.get("action") or "").upper()
        is_short = action.startswith("SELL")
        if reverse and action:
            is_short = not is_short
        side = "short" if is_short else "long"
        expiry = leg.get("expiry")
        sides = by_right.setdefault(right, {"long": [], "short": []})
        sides[side].extend([(strike, expiry)] * ratio)

    risk = 0.0
    for sides in by_right.values():
        longs = sorted(sides["long"])
        for short_strike, short_expiry in sorted(sides["short"]):
            covering = [leg for leg in longs if _long_covers_short(leg[1], short_expiry)]
            if covering:
                nearest = min(covering, key=lambda leg: abs(leg[0] - short_strike))
                longs.remove(nearest)
                risk += abs(short_strike - nearest[0]) * _OPTION_MULTIPLIER
            else:
                risk += short_strike * _OPTION_MULTIPLIER
    return risk


def _combo_credit_per_unit(params: dict, price: float, multiplier: int) -> float:
    """Premium ONE combo unit collects, in dollars; 0 when the order pays.

    IB's BAG sign convention has FOUR quadrants, and the envelope alone does
    not decide direction — the sign of the net price flips it:

        BUY  envelope, price > 0  → debit paid      → no credit
        BUY  envelope, price < 0  → credit received → credit (chain builder,
                                                      commit 1db9f558)
        SELL envelope, price > 0  → credit received → credit (close ticket)
        SELL envelope, price < 0  → debit paid      → no credit

    R-086: the fourth quadrant — closing or rolling a SHORT structure for a
    debit — used to be booked as *collecting* |price| × 100 per unit, and
    that phantom credit was subtracted from risk_per_unit. A 500-lot SELL
    combo on a $5-wide short vertical at limitPrice=-5.00 priced at $0 loss
    on an order paying $250,000.
    """
    # REL-328 / R-739. Combo STP is stop-market: ib_place_order sends
    # stopPrice and drops limitPrice (STP LMT on a BAG is refused before
    # transmit). A negative limit must not be booked as credit, and the
    # trigger price is not a fill, so assignment/width is not reduced.
    if _ib_order_type(params) == "STP":
        return 0.0
    try:
        signed_price = float(params.get("limitPrice") or 0)
    except (TypeError, ValueError):
        signed_price = 0.0
    is_sell_envelope = str(params.get("action") or "").upper().startswith("SELL")
    receives_premium = (signed_price < 0) != is_sell_envelope
    return price * multiplier if receives_premium else 0.0


def combo_debit_floor(params: dict, loss: float) -> float:
    """``loss`` floored by the premium a combo actually pays.

    The strike/width margin proxy is zero for an all-long or long-calendar
    structure, yet a debit order has its whole premium at risk. A net CREDIT
    is never a floor — nothing was paid. Both Gate-3 guards call this so the
    two implementations cannot drift apart again.

    A stop-market transmits ``stopPrice`` and drops ``limitPrice``. The
    signed limit is that discarded field, so it must not set the floor
    (REL-328). The worse supplied price is what can be paid.
    """
    quantity = _finite(params.get("quantity"))
    if quantity is None or quantity == 0:
        return loss
    if _ib_order_type(params) == "STP":
        price = effective_order_price(params)
        if price <= 0:
            return loss
        return max(loss, abs(quantity) * price * _OPTION_MULTIPLIER)
    price = _finite(params.get("limitPrice") or params.get("stopPrice"))
    if price is None or price == 0:
        return loss
    sell = str(params.get("action") or "").upper().startswith("SELL")
    debit = abs(quantity * price) * _OPTION_MULTIPLIER if (price > 0) != sell else 0.0
    return max(loss, debit)


def _ib_order_type(params: dict) -> str:
    """STP / STP LMT / LMT, using ``ib_place_order``'s own normalization.

    An order type ``place_order`` refuses outright reads as LMT here; it never
    reaches IB, and pricing it on its limit is what the caps did before.
    """
    raw = str(params.get("orderType") or "LMT").strip().upper()
    raw = raw.replace("_", " ").replace("-", " ")
    if raw in ("STOP", "STOP MARKET", "STP"):
        return "STP"
    if raw in ("STOP LIMIT", "STOP LMT", "STPLMT", "STP LMT"):
        return "STP LMT"
    return "LMT"


def effective_order_price_bounds(params: dict) -> tuple[float, float]:
    """(low, high) |price| the order can actually execute at.

    A stop order has no execution price. ``ib_place_order`` builds
    ``StopOrder(stopPrice=...)`` and never sends ``limitPrice``, while the
    request schema permits both, so pricing the caps on the limit alone let a
    decoy value understate the order. Neither supplied field may be trusted
    alone either: a BUY stop at a token price triggers immediately and reaches
    IB as a market order. A stop form therefore spans both prices on hand, and
    each guard takes the end that costs more under its own arithmetic — a
    higher premium raises a notional but LOWERS a short put's assignment loss.
    Everything else has one price: its limit, falling back to a stop price when
    only that is given.
    """
    limit = abs(_finite(params.get("limitPrice")) or 0.0)
    stop = abs(_finite(params.get("stopPrice")) or 0.0)
    if _ib_order_type(params) in ("STP", "STP LMT"):
        supplied = [price for price in (limit, stop) if price]
        if not supplied:
            return 0.0, 0.0
        return min(supplied), max(supplied)
    price = limit or stop
    return price, price


def effective_order_price(params: dict) -> float:
    """The end of the price range that costs MORE to pay or to hold.

    Right for a notional and for a debit; a short put's assignment loss falls
    as the premium rises, so that branch reads the low end instead.
    """
    return effective_order_price_bounds(params)[1]


def _quantity_and_price(params: dict) -> tuple[Optional[float], Optional[float]]:
    quantity = _finite(params.get("quantity"))
    if quantity is None:
        return None, None
    quantity = abs(quantity)
    if not quantity:
        return None, None
    return quantity, effective_order_price(params)


def order_notional(params: dict) -> Optional[float]:
    """Dollar notional: quantity × |limit| × multiplier.

    Matches RADON_MAX_ORDER_NOTIONAL's preference text and the order-ticket
    "notional" line. Combo assignment/width is ``combo_max_loss``, not this.
    """
    quantity, price = _quantity_and_price(params)
    if quantity is None or price is None:
        return None
    order_type = str(params.get("type", "")).lower()
    if order_type == "stock":
        multiplier: Optional[float] = 1
    elif order_type == "future":
        # RC-D1: pricing a 1000-multiplier future with the option's 100
        # under-counted its notional 10x. No valid multiplier → None here;
        # check_order_limits refuses the order outright before this point.
        multiplier = _future_multiplier(params)
        if multiplier is None:
            return None
    else:
        multiplier = _OPTION_MULTIPLIER
    premium = quantity * price * multiplier
    return premium or None


def contract_limit_shape(contract: Any) -> dict[str, Any]:
    """`check_order_limits` type fields for a broker contract on re-submit.

    DS-2026-10-24-03: the modify funnels typed every non-STK contract as an
    option, so a future was priced with the option's 100 multiplier. A FUT
    carries the broker contract's own multiplier; an absent one fails closed
    in check_order_limits.
    """
    sec_type = str(getattr(contract, "secType", "") or "")
    if sec_type == "STK":
        return {"type": "stock"}
    if sec_type == "FUT":
        return {"type": "future", "multiplier": getattr(contract, "multiplier", None)}
    return {"type": "option"}


def _future_multiplier(params: dict) -> Optional[float]:
    multiplier = _finite(params.get("multiplier"))
    if multiplier is None or multiplier <= 0:
        return None
    return multiplier


def combo_max_loss(params: dict) -> Optional[float]:
    """Worst-case combo loss in dollars; None when not a priceable combo.

    Short strangles still cannot sneak past on a tiny credit (R-052). A
    risk reversal's assignment-to-zero is this number, not notional.
    """
    if str(params.get("type", "")).lower() != "combo":
        return None
    quantity, price = _quantity_and_price(params)
    if quantity is None or price is None:
        return None
    is_sell_envelope = str(params.get("action") or "").upper().startswith("SELL")
    risk_per_unit = _combo_risk_per_unit(params.get("legs"), reverse=is_sell_envelope)
    if risk_per_unit is None:
        return None
    multiplier = _OPTION_MULTIPLIER
    credit_per_unit = _combo_credit_per_unit(params, price, multiplier)
    return quantity * max(risk_per_unit - credit_per_unit, 0.0)


def _norm_expiry(raw: Any) -> str:
    return str(raw or "").replace("-", "")


def _norm_right(raw: Any) -> str:
    value = str(raw or "").upper()
    return {"CALL": "C", "PUT": "P", "STOCK": "STK", "FUTURE": "FUT"}.get(value, value)


def _combo_expiry_loss(legs: Any, quantity: float, price: float, sell: bool) -> Optional[float]:
    """Exact worst case at expiry for single-expiry option combos.

    The payoff is piecewise linear, so its minimum sits at S=0 or a strike
    unless calls are net short (unbounded). A debit structure therefore risks
    its premium, not its width. None (fall back to the margin proxy) for
    stock legs, calendars, or a net short call tail.
    """
    if not isinstance(legs, list) or not legs:
        return None
    parsed = []
    for leg in legs:
        if not isinstance(leg, dict):
            return None
        right = _norm_right(leg.get("right"))
        strike = _finite(leg.get("strike"))
        ratio = _finite(leg.get("ratio", 1) or 1)
        if right not in ("C", "P") or strike is None or strike <= 0 or ratio is None or ratio <= 0:
            return None
        side = -1.0 if str(leg.get("action") or "").upper().startswith("SELL") else 1.0
        parsed.append((right, strike, side * ratio, _norm_expiry(leg.get("expiry"))))
    if len({expiry for *_, expiry in parsed}) != 1:
        return None
    if sum(signed for right, _, signed, _ in parsed if right == "C") < 0:
        return None

    def payoff(spot: float) -> float:
        return sum(
            signed * (max(spot - strike, 0.0) if right == "C" else max(strike - spot, 0.0))
            for right, strike, signed, _ in parsed
        )

    worst = min(payoff(spot) for spot in [0.0] + [strike for _, strike, _, _ in parsed])
    is_debit = (price > 0) != sell
    cost = abs(price) if is_debit else -abs(price)
    return abs(quantity) * max(cost - worst, 0.0) * 100.0


def _limit_combo_expiry_loss(params: dict) -> Optional[float]:
    """Exact single-expiry loss for a limit combo, or None to keep the proxy.

    A SELL envelope is reversed once here. ``combo_max_loss`` reverses again
    from the envelope, so this must not hand it already-flipped legs.
    """
    quantity = _finite(params.get("quantity"))
    price = _finite(params.get("limitPrice") or params.get("stopPrice"))
    if quantity is None or price is None or quantity == 0 or price == 0:
        return None
    sell = str(params.get("action") or "").upper().startswith("SELL")
    legs = params.get("legs")
    if sell and isinstance(legs, list):
        flipped = []
        for leg in legs:
            if not isinstance(leg, dict):
                return None
            action = str(leg.get("action") or "")
            flipped.append({
                **leg,
                "action": "BUY" if action.upper().startswith("SELL") else "SELL",
            })
        legs = flipped
    return _combo_expiry_loss(legs, quantity, price, sell)


def check_order_limits(params: dict) -> Optional[dict[str, Any]]:
    """Return {"code", "message"} on violation, None when within limits."""
    # RC-D4: a supplied-but-unusable number must refuse, never coerce to
    # 0/None and skip the dollar bounds. Absent/empty optional fields keep
    # their existing meaning.
    for field in ("quantity", "limitPrice", "stopPrice"):
        raw = params.get(field)
        if raw is None or raw == "":
            continue
        if _finite(raw) is None:
            return {
                "code": "ORDER_INPUT_UNPARSEABLE",
                "message": (
                    f"{field} {raw!r} is not a finite number, so the order "
                    "cannot be bounded — refused"
                ),
            }

    quantity = abs(_finite(params.get("quantity") or 0) or 0)

    if str(params.get("type", "")).lower() == "future" and _future_multiplier(params) is None:
        # RC-D1: with no contract multiplier the notional cannot be computed.
        # Fail closed rather than guess (the option's 100 under-counted a
        # 1000-multiplier future 10x).
        return {
            "code": "ORDER_FUTURE_MULTIPLIER",
            "message": (
                "future order carries no valid contract multiplier, so its "
                "notional cannot be bounded — refused"
            ),
        }

    is_stock = str(params.get("type", "")).lower() == "stock"
    qty_cap = max_stock_order_qty() if is_stock else max_order_qty()
    cap_env = "RADON_MAX_STOCK_ORDER_QTY" if is_stock else "RADON_MAX_ORDER_QTY"
    if quantity > qty_cap:
        return {
            "code": "ORDER_QTY_LIMIT",
            "message": (
                f"quantity {int(quantity)} exceeds the server-side limit of "
                f"{qty_cap} ({cap_env}) — refused"
            ),
        }

    if str(params.get("type", "")).lower() == "combo":
        legs = params.get("legs")
        if not isinstance(legs, list) or not 2 <= len(legs) <= _MAX_COMBO_LEGS:
            return {
                "code": "ORDER_COMBO_LEG_LIMIT",
                "message": f"combo must contain 2-{_MAX_COMBO_LEGS} legs — refused",
            }
        ratios: list[int] = []
        for leg in legs:
            ratio = leg.get("ratio", 1) if isinstance(leg, dict) else None
            if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not float(ratio).is_integer():
                return {"code": "ORDER_COMBO_RATIO", "message": "combo ratios must be positive integers — refused"}
            ratio_int = int(ratio)
            if not 1 <= ratio_int <= _MAX_COMBO_RATIO:
                return {
                    "code": "ORDER_COMBO_RATIO",
                    "message": f"combo ratio {ratio_int} exceeds the 1-{_MAX_COMBO_RATIO} bound — refused",
                }
            ratios.append(ratio_int)
        effective_contracts = int(quantity) * max(ratios)
        if effective_contracts > max_order_qty():
            return {
                "code": "ORDER_EFFECTIVE_QTY_LIMIT",
                "message": (
                    f"effective combo contracts {effective_contracts} exceed the server-side "
                    f"limit of {max_order_qty()} (quantity × max leg ratio) — refused"
                ),
            }

        if not _is_known_action(params.get("action")) or not all(
            isinstance(leg, dict) and _is_known_action(leg.get("action")) for leg in legs
        ):
            return {"code": "ORDER_COMBO_ACTION", "message": "combo actions must be BUY or SELL — refused"}

        # R-087: combo_max_loss returns None — i.e. NO loss check at all —
        # when any option leg lacks a positive strike, and that hole was the
        # sole combo risk gate. Refuse instead of transmitting unbounded.
        for leg in legs:
            if not isinstance(leg, dict):
                return {
                    "code": "ORDER_COMBO_STRIKE",
                    "message": "combo leg is not an object — refused",
                }
            if _is_stk_leg(leg):
                continue
            if str(leg.get("sec_type") or leg.get("secType") or "").upper() == "STK":
                # The leg claims to be shares but carries option coordinates,
                # and the placer transmits every combo leg as an option
                # regardless of the label. Refuse rather than price a
                # contract shape the funnel will not build.
                return {
                    "code": "ORDER_COMBO_LEG_SEC_TYPE",
                    "message": (
                        "combo leg is labelled STK but carries option fields "
                        "(expiry/strike/right), so its risk cannot be "
                        "attributed — refused"
                    ),
                }
            strike = _finite(leg.get("strike") or 0) or 0.0
            if strike <= 0:
                return {
                    "code": "ORDER_COMBO_STRIKE",
                    "message": (
                        "combo option leg is missing a positive strike, so its "
                        "max loss cannot be priced — refused"
                    ),
                }

    notional = order_notional(params)
    notional_cap = max_order_notional()
    if notional is not None and notional > notional_cap:
        return {
            "code": "ORDER_NOTIONAL_LIMIT",
            "message": (
                f"order notional ${notional:,.0f} exceeds the server-side limit "
                f"of ${notional_cap:,.0f} (RADON_MAX_ORDER_NOTIONAL) — refused"
            ),
        }

    loss = combo_max_loss(params)
    if loss is not None:
        # Stop-market keeps the width/assignment proxy. A limit order uses
        # the exact single-expiry payoff when it exists, so a defined-risk
        # debit is the premium and a short put's debit is added to
        # assignment. Calendars and net-short calls fall through to the
        # shared floor. The floor stays max(); adding the debit onto a
        # width that already stands for the structure double-counts.
        if _ib_order_type(params) != "STP":
            exact = _limit_combo_expiry_loss(params)
            if exact is not None:
                loss = exact
            else:
                loss = combo_debit_floor(params, loss)
        else:
            loss = combo_debit_floor(params, loss)
    loss_cap = max_combo_loss_dollars()
    if loss is not None and loss > loss_cap:
        return {
            "code": "ORDER_MAX_LOSS_LIMIT",
            "message": (
                f"combo max loss ${loss:,.0f} exceeds the server-side limit "
                f"of ${loss_cap:,.0f} (RADON_MAX_COMBO_LOSS_DOLLARS) — refused"
            ),
        }

    return None


def _is_known_action(action: Any) -> bool:
    """False for a supplied action other than BUY/SELL. The loss math reads
    anything not starting with SELL as long while the placer forwards the raw
    string, so an unknown action would be priced as the wrong side. Absent
    stays allowed and reads as long."""
    if action is None or action == "":
        return True
    return isinstance(action, str) and action.strip().upper() in _COMBO_ACTIONS


def _legs_are_priceable(legs: Any) -> bool:
    """True when `_combo_risk_per_unit` can price every leg.

    `ib_orders.py:fetch_open_orders` skips combo legs it cannot qualify, so a
    snapshot BAG may carry legs with no strike. `check_order_limits` fails
    CLOSED on those (ORDER_COMBO_STRIKE), which is right for a placement the
    caller composed and wrong for a resize of an order IB already holds.
    """
    if not isinstance(legs, list) or not 2 <= len(legs) <= _MAX_COMBO_LEGS:
        return False
    for leg in legs:
        if not isinstance(leg, dict) or not _is_known_action(leg.get("action")):
            return False
        if _is_stk_leg(leg):
            continue
        if (_finite(leg.get("strike") or 0) or 0.0) <= 0:
            return False
    return True


def _working_order_shape(working_order: dict) -> tuple[str, Optional[list]]:
    """(order type, combo legs) of a working order, from either shape.

    R-431: the Turso `open_orders` payload nests the contract —
    `contract.secType` and `contract.comboLegs` (``ib_orders.py``) — while a
    caller-composed replacement carries `secType`/`legs` flat. Reading only
    the flat keys resolved EVERY snapshot row to "option", so a working stock
    order was bounded by the contracts cap (RADON_MAX_ORDER_QTY, hard max
    2500): selling 10,000 shares was refused, and raising the contracts cap to
    its ceiling could not unblock it. A BAG likewise never reached the
    max-loss branch R-145 added.

    A BAG whose legs cannot be priced stays "option" — the quantity and
    notional bounds it already had, never a new fail-closed refusal of a
    legitimate resize (the same trade-off ``ib_order_manage.py`` documents).
    """
    contract = working_order.get("contract")
    contract = contract if isinstance(contract, dict) else {}

    sec_type = str(contract.get("secType") or working_order.get("secType") or "").upper()

    legs = working_order.get("legs")
    if not isinstance(legs, list):
        combo_legs = contract.get("comboLegs")
        legs = combo_legs if isinstance(combo_legs, list) else None

    if sec_type == "BAG" or (legs is not None and len(legs) >= 2):
        return ("combo" if _legs_are_priceable(legs) else "option"), legs
    if sec_type == "STK":
        return "stock", None
    if sec_type == "FUT":
        # A future priced with the option's 100 multiplier under-counts its
        # notional by the ratio of the two, which is RC-D1 on the modify path:
        # check_order_limits already fails a future closed when no valid
        # contract multiplier is available, and that only happens if the shape
        # survives to it.
        return "future", None
    return "option", None


def order_ids_match(stored: Any, requested: Any) -> bool:
    """True when two order ids are the same positive integer.

    Snapshot rows store JSON numbers. A modify body often sends the same id
    as a string. Neither side matches when it is missing, zero, or a bool.
    """
    if isinstance(stored, bool) or isinstance(requested, bool):
        return False
    if stored in (None, "", 0, "0") or requested in (None, "", 0, "0"):
        return False
    if stored == requested:
        return True

    def _as_int(value: Any) -> Optional[int]:
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
        return None

    left, right = _as_int(stored), _as_int(requested)
    return left is not None and left == right and left != 0


def check_modify_limits(
    working_order: Optional[dict],
    *,
    new_quantity: Any = None,
    new_price: Any = None,
    action: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Full limit set for a modify, measured on the WORKING order's shape.

    R-145: `/orders/modify` only ever called `check_quantity_limit`, which
    hardcodes `{"type": "option", "limitPrice": 0}` — so `order_notional()`
    returned None (premium is 0) and `combo_max_loss()` returned None (type is
    not "combo"), and both branches were skipped. `newPrice` was bounded only
    by `> 0`. Modifying a working 1-lot BAG with a short 195 put leg to 500
    lots was accepted with its assignment exposure never computed. REL-005's
    contract named modify as a chokepoint for max qty AND max notional.

    An unreadable working order is NOT a bypass: any quantity or price change
    is refused. With no snapshot the notional, ratio, and combo-loss checks
    have nothing to measure, and the contract-count cap does not stand in
    for them.
    """
    if not isinstance(working_order, dict):
        if new_quantity is not None or new_price is not None:
            return {
                "code": "ORDER_MODIFY_UNREADABLE",
                "message": (
                    "working order is unreadable, so the modify cannot be "
                    "bounded against its shape — refused"
                ),
            }
        return None

    order_type, legs = _working_order_shape(working_order)

    quantity = new_quantity
    if quantity is None:
        quantity = working_order.get("quantity") or working_order.get("totalQuantity")
    price = new_price
    if price is None:
        # REL-211 (R-580): a working STP/MKT-style order carries no limit
        # price; auxPrice/stopPrice still bounds its notional.
        price = (
            working_order.get("limitPrice")
            or working_order.get("lmtPrice")
            or working_order.get("auxPrice")
            or working_order.get("stopPrice")
            or 0
        )

    if order_type != "stock" and not price and not (order_type == "combo" and legs is not None):
        # R-632: the refusal below was keyed on `stock`, so an unpriceable
        # OPT fell through with `limitPrice: 0`, never had its notional
        # computed, and was bounded solely by the 500-contract band. A combo
        # is exempt because `combo_max_loss()` derives its exposure from the
        # legs, not from a premium.
        return {
            "code": "ORDER_PRICE_UNRESOLVED",
            "message": (
                f"{order_type} modify has no resolvable price (limit/aux/stop), "
                "so its notional cannot be bounded — refused"
            ),
        }

    if order_type == "stock" and not price:
        # REL-211 (R-580): with no resolvable price the notional cap cannot
        # be computed, and a quantity-only modify was bounded solely by the
        # 50,000-share band (50,000 x a $500 stock = $25M past the $250k
        # cap). Fail closed, same convention as the unpriceable-combo-strike
        # refusal above.
        return {
            "code": "ORDER_STOCK_PRICE_UNRESOLVED",
            "message": (
                "stock modify has no resolvable price (limit/aux/stop), so "
                "its notional cannot be bounded — refused"
            ),
        }

    params: dict[str, Any] = {
        "type": order_type,
        "quantity": quantity,
        "limitPrice": price,
        "action": action or working_order.get("action"),
    }
    if order_type == "future":
        # Same two shapes as _working_order_shape: the snapshot nests the
        # contract, a caller-composed replacement carries the field flat. An
        # absent or unusable multiplier reaches check_order_limits as None and
        # is refused there, not guessed at here.
        contract = working_order.get("contract")
        contract = contract if isinstance(contract, dict) else {}
        params["multiplier"] = (
            contract.get("multiplier")
            if contract.get("multiplier") is not None
            else working_order.get("multiplier")
        )
    if order_type == "combo" and legs is not None:
        params["legs"] = legs
    return check_order_limits(params)


def check_quantity_limit(quantity: Any) -> Optional[dict[str, Any]]:
    """Quantity-only bound (modify path: no type/price context).

    Applies the stricter contract cap: a working option 1-lot modified to
    10,000 lots is exactly the fat-finger this exists for. Oversized
    stock modifies need RADON_MAX_ORDER_QTY raised deliberately.
    """
    return check_order_limits({"type": "option", "quantity": quantity, "limitPrice": 0})
