"""Exact option cash/quantity inputs; floats are reserved for statistics/charts."""

from decimal import Decimal, DecimalException, localcontext


def amount(value, *, positive=False):
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (ValueError, TypeError, DecimalException):
        return None
    if (
        not result.is_finite()
        or len(result.as_tuple().digits) > 100
        or abs(result.as_tuple().exponent) > 100
    ):
        return None
    return result if (result > 0 if positive else result >= 0) else None


def price(value):
    return amount(value, positive=True)


def multiply(left, right):
    left, right = amount(left), price(right)
    if left is None or right is None:
        return None
    with localcontext() as context:
        context.prec = 210
        return left * right


def midpoint(bid, ask, mark=None):
    bid, ask, mark = amount(bid), amount(ask), amount(mark)
    if bid is not None and ask is not None and 0 <= bid <= ask and ask > 0:
        with localcontext() as context:
            context.prec = 210
            return (bid + ask) / 2
    return mark


def total(values):
    values = [parsed for value in values if (parsed := amount(value)) is not None]
    if not values:
        return None
    with localcontext() as context:
        context.prec = 256
        return sum(values, Decimal(0))
