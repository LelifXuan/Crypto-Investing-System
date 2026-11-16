"""Shared, hypothetical ETF order costs for simulation and execution previews."""

from decimal import ROUND_HALF_EVEN, Decimal, localcontext


def estimate_order(
    shares: int,
    price: Decimal,
    commission_rate: Decimal,
    min_commission: Decimal,
    slippage_rate: Decimal,
    *,
    side: str,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return notional, commission, slippage and cash settlement, in yuan.

    Cost model (万2.5 / 最低5 / 千1 defaults):

    - commission = ``max(notional × commission_rate, min_commission)``
      — the minimum (5 yuan) applies once per displayed order, so tiny
      orders pay the floor instead of a rate that rounds to zero;
    - slippage = ``notional × slippage_rate`` (1 ‰ default), one side;
    - settlement = gross + commission + slippage (BUY) or
      ``max(gross − commission − slippage, 0)`` (SELL, never negative).

    Commission is assessed on the unslipped notional once per displayed
    order. Rounding rule (舍入规则): gross, commission and slippage are each
    quantized to cents with ROUND_HALF_EVEN before settlement, so a user can
    reproduce both the cash balance and each displayed estimate exactly.
    """
    if side not in {"BUY", "SELL"}:
        raise ValueError("invalid_order_side")
    if shares <= 0:
        return (Decimal("0.00"),) * 4
    price = Decimal(str(price))
    commission_rate = Decimal(str(commission_rate))
    min_commission = Decimal(str(min_commission))
    slippage_rate = Decimal(str(slippage_rate))
    with localcontext() as context:
        context.prec = max(50, len(price.as_tuple().digits) + len(str(shares)) + 20)
        notional = price * shares
        cent = Decimal("0.01")
        gross = notional.quantize(cent, rounding=ROUND_HALF_EVEN)
        commission = max(notional * commission_rate, min_commission).quantize(
            cent, rounding=ROUND_HALF_EVEN
        )
        slippage = (notional * slippage_rate).quantize(cent, rounding=ROUND_HALF_EVEN)
        settlement = (
            gross + commission + slippage
            if side == "BUY"
            else max(gross - commission - slippage, Decimal("0.00"))
        )
        return gross, commission, slippage, settlement
