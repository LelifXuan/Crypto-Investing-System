from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Sequence

from app.services.btc_derivatives.funding_contract import funding_metrics
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, amount, total
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.options_metrics import safe_float
from app.services.btc_derivatives.perpetual_contract import reported_oi_currency


def usd_oi(row, field="open_interest_usd"):
    if reported_oi_currency(row) != "USD":
        return None
    return amount(getattr(row, field))


def pct_change(current: Any, previous: Any) -> float | None:
    current_value = safe_float(current)
    previous_value = safe_float(previous)
    if current_value is None or previous_value is None or previous_value == 0:
        return None
    return (current_value - previous_value) / abs(previous_value)


def unique_futures(rows: Sequence[FuturesSnapshot]) -> list[FuturesSnapshot]:
    """One latest observation per venue/contract, not one per venue.

    Equal-clock conflicting observations are excluded instead of choosing a
    response-order-dependent OI. A missing timestamp cannot outrank a known one.
    """
    groups: dict[tuple[str, str], list[FuturesSnapshot]] = {}
    for row in rows:
        key = (row.exchange.strip().casefold(), row.instrument.strip().upper())
        if not all(key):
            continue
        groups.setdefault(key, []).append(row)

    def clock(row):
        try:
            parsed = datetime.fromisoformat(row.timestamp.replace("Z", "+00:00"))
            return (
                parsed.astimezone(timezone.utc)
                if parsed.tzinfo
                else datetime.min.replace(tzinfo=timezone.utc)
            )
        except (ValueError, TypeError):
            return datetime.min.replace(tzinfo=timezone.utc)

    selected = []
    for key in sorted(groups):
        group = groups[key]
        latest = max(clock(row) for row in group)
        candidates = [row for row in group if clock(row) == latest]
        canonical = [replace(row, exchange=key[0], instrument=key[1]) for row in candidates]
        if all(row == canonical[0] for row in canonical):
            # Preserve the producer's display name, deterministic across aliases.
            selected.append(min(candidates, key=lambda row: (row.exchange, row.instrument)))
    return selected


def aggregate_open_interest(rows: Sequence[FuturesSnapshot]) -> Decimal | None:
    return total(
        [
            value
            for row in unique_futures(rows)
            if "open_interest_usd" not in row.retained_fields
            if (value := usd_oi(row)) is not None
        ]
    )


def aggregate_oi_change_pct(rows: Sequence[FuturesSnapshot]) -> float | None:
    selected = unique_futures(rows)
    # Never compare sums assembled from different contract/provider cohorts.
    # A disappeared venue or a missing previous value is unknown, not a flow.
    if any("open_interest_usd" in row.retained_fields for row in selected):
        return None
    if not selected or len(selected) != len(
        {(r.exchange.strip().casefold(), r.instrument.strip().upper()) for r in rows}
    ):
        return None
    pairs = [(usd_oi(row), usd_oi(row, "open_interest_usd_prev")) for row in selected]
    if any(current is None or previous is None for current, previous in pairs):
        return None
    return pct_change(
        total([current for current, _ in pairs]), total([previous for _, previous in pairs])
    )


def funding_zscore(current: Any, average: Any, stdev: Any = None) -> float | None:
    current_value = safe_float(current)
    average_value = safe_float(average)
    stdev_value = safe_float(stdev)
    if current_value is None or average_value is None:
        return None
    denominator = (
        stdev_value
        if stdev_value is not None and stdev_value > 0
        else max(abs(average_value), 0.0001)
    )
    return (current_value - average_value) / denominator


def price_oi_regime(
    price_change_pct: float | None,
    oi_change_pct: float | None,
) -> dict[str, str]:
    if price_change_pct is None or oi_change_pct is None:
        return {
            "state": "data_insufficient",
            "label": "价格或持仓变化数据不足",
            "interpretation": "无法判断杠杆压力来源",
        }
    if abs(price_change_pct) < 0.002:
        if oi_change_pct > 0.01:
            return {
                "state": "flat_oi_up",
                "label": "横盘增仓",
                "interpretation": "杠杆正在积累，方向尚未确认",
            }
        if oi_change_pct < -0.01:
            return {
                "state": "flat_oi_down",
                "label": "横盘降仓",
                "interpretation": "杠杆降温，短期压力释放",
            }
        return {
            "state": "flat",
            "label": "价格与持仓平稳",
            "interpretation": "衍生品杠杆压力有限",
        }
    if price_change_pct > 0 and oi_change_pct > 0:
        return {
            "state": "price_up_oi_up",
            "label": "上涨增仓",
            "interpretation": "新杠杆进入上行，但多头拥挤风险同步上升",
        }
    if price_change_pct > 0 and oi_change_pct <= 0:
        return {
            "state": "price_up_oi_down",
            "label": "上涨降仓",
            "interpretation": "空头回补主导，追涨需防挤压衰竭",
        }
    if price_change_pct < 0 and oi_change_pct > 0:
        return {
            "state": "price_down_oi_up",
            "label": "下跌增仓",
            "interpretation": "新空头或承压多头增加，下行压力上升",
        }
    return {
        "state": "price_down_oi_down",
        "label": "下跌降仓",
        "interpretation": "去杠杆释放中，晚追空性价比下降",
    }


def futures_metrics(
    rows: Sequence[FuturesSnapshot],
    *,
    price_change_pct: float | None,
) -> dict[str, Any]:
    selected = unique_futures(rows)
    oi_change = aggregate_oi_change_pct(rows)
    provider_values: dict[str, list[Decimal]] = {}
    for row in selected:
        if "open_interest_usd" not in row.retained_fields and (value := usd_oi(row)) is not None:
            provider_values.setdefault(row.exchange.strip().casefold(), []).append(value)
    oi_values = {provider: total(values) for provider, values in provider_values.items()}
    aggregate_oi = total(list(oi_values.values()))
    included = sum(
        usd_oi(row) is not None and "open_interest_usd" not in row.retained_fields
        for row in selected
    )
    identities = {(row.exchange.strip().casefold(), row.instrument.strip().upper()) for row in rows}
    return {
        "aggregate_oi_usd": aggregate_oi,
        "aggregate_oi_change_pct": oi_change,
        "oi_contract_version": FUTURES_OI_VERSION,
        "oi_coverage": {
            "status": "unavailable"
            if not included
            else "complete"
            if included == len(identities)
            else "partial",
            "input_rows": len(rows),
            "unique_rows": len(selected),
            "included_rows": included,
            "excluded_rows": len(rows) - len(selected),
            "missing_amount_rows": sum(usd_oi(row) is None for row in selected),
            "retained_amount_rows": sum(
                "open_interest_usd" in row.retained_fields for row in selected
            ),
            "paired_change_available": oi_change is not None,
            "amount_currency": "USD",
        },
        **funding_metrics(selected),
        "open_interest_distribution": {
            provider: float(value / aggregate_oi) for provider, value in oi_values.items()
        }
        if aggregate_oi
        else {},
        "price_oi_regime": price_oi_regime(price_change_pct, oi_change),
    }
