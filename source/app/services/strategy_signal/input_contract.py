"""Shared structural validation for a strategy reference price."""

from decimal import Decimal, InvalidOperation


def is_usable_price(value: object) -> bool:
    if isinstance(value, bool):
        return False
    try:
        number = Decimal(str(value))
        return number.is_finite() and number > 0
    except (InvalidOperation, TypeError, ValueError):
        return False
