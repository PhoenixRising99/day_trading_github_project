"""Shared, read-only checks for Alpaca paper order snapshots."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

INACTIVE = {"canceled", "cancelled", "expired", "rejected"}
TERMINAL = INACTIVE | {"filled"}
WORKING = {"new", "accepted", "partially_filled"}
QUANTUM = Decimal("0.000000001")


def number(value) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Missing or invalid broker number.") from exc
    if not result.is_finite():
        raise ValueError("Non-finite broker number.")
    return result


def quantity(value) -> Decimal:
    result = number(value)
    if result <= 0 or result != result.quantize(QUANTUM):
        raise ValueError("Expected a positive quantity with at most nine decimal places.")
    return result


def valid_stop(order: dict, state: dict, qty, *, pending=False) -> bool:
    """Verify the remaining stop covers precisely the tracked long position."""
    try:
        stop_id = state.get("protective_stop_order_id")
        client_id = state.get("protective_stop_client_order_id")
        price = float(state.get("stop_loss") or state.get("stop_loss_preview"))
        return bool(
            order.get("id") and (not stop_id or order["id"] == stop_id)
            and (not client_id or order.get("client_order_id") == client_id)
            and order.get("symbol") == state.get("symbol")
            and order.get("side") == "sell" and order.get("order_type") == "stop"
            and order.get("time_in_force") == "day"
            and (order.get("status") in WORKING or (pending and order.get("status") == "pending_new"))
            and number(order.get("stop_price")) == number(round(price, 2)) > 0
            and number(order.get("filled_qty", 0)) >= 0
            and quantity(order.get("qty")) - number(order.get("filled_qty", 0)) == quantity(qty)
        )
    except (ValueError, TypeError, InvalidOperation):
        return False
