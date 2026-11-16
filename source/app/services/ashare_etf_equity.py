"""ETF equity-curve builder.

Reconstructs the historical mark-to-market value of a portfolio across a
[from_date, to_date] window by combining each position's shares with the
ETF's daily NAV series. The result is a faithful replay — there is no
projection, no Monte Carlo, no future extrapolation.

Design rules (all enforced here, never delegated to UI):

1. ``Decimal`` math end-to-end. We never multiply float shares × float NAV;
   we coerce to ``Decimal`` once at the boundary and stay there.
2. Missing dates fall back to the **last known NAV** (last-known-good).
   This biases the curve conservatively when a single trading day is
   missing. The list of substituted dates is returned in
   ``meta.missing_dates``.
3. Symbols with no data at all (``coverage_start > from_date`` and empty
   series) are reported in ``meta.symbols_missing`` and contribute zero
   value across the window — the user is told explicitly rather than
   getting a misleading flat line.
4. The portfolio series starts only on a date when every covered holding
   has a same-day price. Earlier missing holdings are not valued at zero.
   ``summary`` is computed on the resolved ``total_value`` series.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable

from app.services.ashare_etf_history import (
    EtfHistoryService,
    history_price_basis,
    history_source_metadata,
    normalize_etf_code,
)
from app.services.ashare_etf_live_valuation import LiveEtfValuation
from app.services.ashare_etf_quotes import market_for_code

logger = logging.getLogger(__name__)

UTC = timezone.utc

DEFAULT_LOOKBACK_YEARS = 5


@dataclass(slots=True)
class PositionRequest:
    """Internal-normalized view of one position for the builder."""

    symbol: str
    code: str
    shares: int
    cost_price: Decimal


def _position_from_request(req) -> PositionRequest:  # noqa: ANN001
    """Adapter: accepts pydantic EtfEquityCurvePosition or dict-like."""
    if hasattr(req, "symbol"):
        symbol = str(req.symbol)
        code = str(getattr(req, "code", None) or symbol.split(".")[0])
        shares = int(req.shares)
        cost = getattr(req, "cost_price", None)
    else:
        symbol = str(req["symbol"])
        code = str(req.get("code") or symbol.split(".")[0])
        shares = int(req["shares"])
        cost = req.get("cost_price")
    code = normalize_etf_code(code)
    parts = symbol.split(".")
    if normalize_etf_code(parts[0]) != code:
        raise ValueError("etf_position_code_mismatch")
    if len(parts) > 2 or (len(parts) == 2 and parts[1].upper() != market_for_code(code)):
        raise ValueError("etf_position_market_mismatch")
    if cost is None:
        cost_dec = Decimal("0")
    else:
        cost_dec = Decimal(str(cost))
    return PositionRequest(
        symbol=symbol,
        code=code,
        shares=shares,
        cost_price=cost_dec,
    )


def _normalize_positions(positions: Iterable) -> list[PositionRequest]:  # noqa: ANN001
    return [_position_from_request(p) for p in positions]


def _default_window() -> tuple[date, date]:
    today = datetime.now(tz=UTC).date()
    return today - timedelta(days=365 * DEFAULT_LOOKBACK_YEARS), today


async def build_equity_curve(
    *,
    history_service: EtfHistoryService,
    positions: list[PositionRequest],
    cash: Decimal,
    from_date: date | None = None,
    to_date: date | None = None,
    now: datetime | None = None,
    live_valuation: LiveEtfValuation | None = None,
) -> dict:
    """Build the equity-curve response payload.

    Returns a plain dict that matches ``EtfEquityCurveResponse`` schema.
    Kept as a dict (instead of the pydantic model) so the unit tests don't
    need a fully bootstrapped app; the endpoint layer is responsible for
    validating against the schema.
    """
    if from_date is None or to_date is None:
        default_beg, default_end = _default_window()
        from_date = from_date or default_beg
        to_date = to_date or default_end

    if from_date > to_date:
        raise ValueError(f"from_date {from_date} must be <= to_date {to_date}")

    if not positions and cash <= 0:
        raise ValueError("equity_curve requires at least one non-zero position or cash")

    now = now or datetime.now(tz=UTC)
    warnings: list[str] = []
    per_symbol_nav: dict[str, dict[date, Decimal]] = {}
    coverage_per_symbol: dict[str, tuple[date, date]] = {}
    missing_symbols: list[str] = []
    present_symbols: list[str] = []
    snapshots = {}

    for pos in positions:
        if pos.shares == 0:
            present_symbols.append(pos.symbol)
            continue
        try:
            snap = await history_service.get_snapshot(
                pos.code, from_date=from_date, to_date=to_date
            )
        except Exception as exc:  # noqa: BLE001
            # Never let one bad symbol blow up the whole response. Mark it
            # missing and let the curve render with cash + the other symbols.
            logger.warning(
                "etf_equity_curve:symbol_fetch_failed symbol=%s err=%s",
                pos.symbol,
                exc,
            )
            missing_symbols.append(pos.symbol)
            warnings.append(f"etf_equity_curve:symbol_fetch_failed:{pos.symbol}:{exc}")
            continue
        if not snap.points:
            missing_symbols.append(pos.symbol)
            continue
        nav_map = {
            p.trade_date: Decimal(str(p.close))
            for p in snap.points
            if p.close is not None and Decimal(str(p.close)) > 0
        }
        if not nav_map:
            missing_symbols.append(pos.symbol)
            continue
        snapshots[pos.code] = snap
        per_symbol_nav[pos.symbol] = nav_map
        coverage_per_symbol[pos.symbol] = (snap.coverage_start, snap.coverage_end)
        present_symbols.append(pos.symbol)

    # Build the union date index across all symbols with data.
    all_dates: set[date] = set()
    for nav_map in per_symbol_nav.values():
        all_dates.update(nav_map.keys())

    if not all_dates:
        # No symbol had data: fall back to the requested window endpoints so
        # the response is still renderable as a flat cash line over the
        # full window rather than a single point.
        all_dates = {from_date, to_date}
        warnings.extend(
            [
                "etf_equity_curve:no_symbol_data",
                "所有持仓 ETF 都没有历史净值数据,曲线只反映现金。",
            ]
        )

    sorted_dates = sorted(d for d in all_dates if from_date <= d <= to_date)
    valuation_start: date | None = None
    no_common_date = False
    truncated_history = False
    if per_symbol_nav:
        in_window = set(sorted_dates)
        common = set.intersection(
            *(set(nav_map) & in_window for nav_map in per_symbol_nav.values())
        )
        if not common:
            sorted_dates = []
            no_common_date = True
            warnings.append("持仓没有共同可用行情日期，暂无法计算组合收益和回撤")
        else:
            valuation_start = min(common)
            truncated_history = bool(sorted_dates and valuation_start > sorted_dates[0])
            if truncated_history:
                warnings.append(f"部分持仓起始行情缺失，估值从 {valuation_start} 开始")
            sorted_dates = [day for day in sorted_dates if day >= valuation_start]
    elif not sorted_dates:
        sorted_dates = [from_date]

    # Per-symbol series (Decimal or None for missing dates).
    per_symbol_series: dict[str, list[Decimal | None]] = {}
    missing_dates: list[date] = []
    for sym, nav_map in per_symbol_nav.items():
        series: list[Decimal | None] = []
        last_known: Decimal | None = None
        for d in sorted_dates:
            v = nav_map.get(d)
            if v is None:
                if last_known is not None:
                    series.append(last_known)
                    missing_dates.append(d)
                else:
                    series.append(None)
            else:
                last_known = v
                series.append(v)
        per_symbol_series[sym] = series

    # Total value series.
    total_series: list[Decimal] = []
    for i in range(len(sorted_dates)):
        day_total = cash
        for sym, series in per_symbol_series.items():
            shares = sum(p.shares for p in positions if p.symbol == sym)
            if shares == 0:
                continue
            v = series[i]
            if v is None:
                continue
            day_total += Decimal(shares) * v
        total_series.append(day_total)

    # Current quotes never become historical bars. Only a complete basket
    # on the same unadjusted basis may add a temporary current valuation.
    held = [position for position in positions if position.shares > 0]
    live_applied = bool(
        live_valuation is not None
        and held
        and sorted_dates
        and not missing_symbols
        and snapshots
        and history_price_basis(snapshots.values()) == "unadjusted"
        and sorted_dates[-1] < live_valuation.day <= to_date
        and {position.code for position in held} <= set(live_valuation.prices)
    )
    if live_applied:
        assert live_valuation is not None
        sorted_dates.append(live_valuation.day)
        for symbol, series in per_symbol_series.items():
            position = next(p for p in positions if p.symbol == symbol)
            series.append(live_valuation.prices[position.code])
        total_series.append(
            cash
            + sum(
                (
                    Decimal(position.shares) * live_valuation.prices[position.code]
                    for position in held
                ),
                start=Decimal("0"),
            )
        )

    # Summary stats.
    summary = _summarize(
        sorted_dates=sorted_dates,
        total_series=total_series,
        cash=cash,
        positions=positions,
    )

    coverage_start = min((c[0] for c in coverage_per_symbol.values()), default=from_date)
    coverage_end = max((c[1] for c in coverage_per_symbol.values()), default=to_date)

    if no_common_date:
        source_status = "unavailable"
    elif missing_symbols:
        source_status = "partial" if total_series and any(total_series) else "unavailable"
        warnings.append(f"以下 ETF 缺少历史净值数据,贡献值按 0 处理: {', '.join(missing_symbols)}")
    elif not per_symbol_nav:
        # No symbols had any data at all — distinguish this from "ok" so
        # the UI can show a "waiting for upstream" state.
        source_status = "unavailable"
    elif (
        truncated_history
        or missing_dates
        or any(v is None for series in per_symbol_series.values() for v in series)
    ):
        source_status = "partial"
    else:
        source_status = "ok"

    price_basis = history_price_basis(snapshots.values())
    source_names = {snap.source for snap in snapshots.values()}
    source = (
        next(iter(source_names))
        if len(source_names) == 1
        else "mixed"
        if source_names
        else "unknown"
    )
    source_meta = {code: history_source_metadata(snap) for code, snap in snapshots.items()}
    source_clocks = [item["cache_updated_at"] for item in source_meta.values()]
    fetched_at = (
        min(source_clocks) if source_clocks and not missing_symbols and all(source_clocks) else None
    )
    if price_basis == "mixed":
        # Do not publish a portfolio valuation combining different adjustment
        # bases. The original series remain in their respective caches.
        sorted_dates = []
        total_series = []
        per_symbol_series = {}
        summary = _summarize(sorted_dates=[], total_series=[], cash=cash, positions=positions)
        valuation_start = None
        source_status = "unavailable"
        warnings.append("etf_history_mixed_price_basis")
    elif snapshots and price_basis != "unadjusted" and source_status == "ok":
        source_status = "stale"

    return {
        "scope": "ashare-etf",
        "from_date": from_date,
        "to_date": to_date,
        "labels": sorted_dates,
        "total_value": total_series,
        "per_symbol": per_symbol_series,
        "summary": summary,
        "meta": {
            "calculation_version": "etf-holdings-static-common-start-v1",
            "data_source": source,
            "valuation_kind": "intraday_quote" if live_applied else "daily_close",
            "valuation_observed_at": live_valuation.observed_at if live_applied else None,
            "valuation_sources": list(live_valuation.sources) if live_applied else [],
            "fetched_at": fetched_at,
            "price_basis": price_basis,
            "history_sources": source_meta,
            "coverage_start": coverage_start,
            "coverage_end": coverage_end,
            "valuation_start": valuation_start,
            "missing_dates": sorted(set(missing_dates)),
            "symbols_with_data": present_symbols,
            "symbols_missing": missing_symbols,
            "source_status": source_status,
        },
        "warnings": warnings,
    }


def _summarize(
    *,
    sorted_dates: list[date],
    total_series: list[Decimal],
    cash: Decimal,
    positions: list[PositionRequest],
) -> dict:
    if not total_series:
        zero = Decimal("0")
        return {
            "current_total_value": zero,
            "starting_total_value": zero,
            "peak_total_value": zero,
            "trough_total_value": zero,
            "max_drawdown_pct": zero,
            "drawdown_peak_value": None,
            "drawdown_trough_value": None,
            "drawdown_peak_date": None,
            "drawdown_trough_date": None,
            "total_return_pct": zero,
            "cumulative_cost": zero,
            "days_observed": 0,
        }

    starting = total_series[0]
    current = total_series[-1]
    peak = max(total_series)
    trough = min(total_series)

    # Drawdown is computed against running peak, not global peak.
    running_peak = starting
    running_peak_date = sorted_dates[0]
    max_dd = Decimal("0")
    dd_peak = dd_trough = None
    dd_peak_date = dd_trough_date = None
    for day, v in zip(sorted_dates, total_series, strict=True):
        if v > running_peak:
            running_peak = v
            running_peak_date = day
        if running_peak > 0:
            dd = (v - running_peak) / running_peak
            if dd < max_dd:
                max_dd = dd
                dd_peak, dd_trough = running_peak, v
                dd_peak_date, dd_trough_date = running_peak_date, day

    total_return_pct = (current - starting) / starting if starting > 0 else Decimal("0")

    # Cumulative cost = starting cost basis = cash + Σ shares × cost_price.
    cumulative_cost = cash + sum(
        (Decimal(p.shares) * p.cost_price for p in positions), start=Decimal("0")
    )

    return {
        "current_total_value": current,
        "starting_total_value": starting,
        "peak_total_value": peak,
        "trough_total_value": trough,
        "max_drawdown_pct": max_dd,
        "drawdown_peak_value": dd_peak,
        "drawdown_trough_value": dd_trough,
        "drawdown_peak_date": dd_peak_date,
        "drawdown_trough_date": dd_trough_date,
        "total_return_pct": total_return_pct,
        "cumulative_cost": cumulative_cost,
        "days_observed": len(sorted_dates),
    }


__all__ = [
    "DEFAULT_LOOKBACK_YEARS",
    "PositionRequest",
    "_normalize_positions",
    "build_equity_curve",
]
