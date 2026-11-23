"""Truthful history-only chart projection; original observations stay untouched."""

from copy import deepcopy
from datetime import datetime

from app.services.btc_derivatives.sources.history_inputs import (
    BASELINE_DAYS,
    FUNDING_Z_VERSION,
    HISTORY_VERSION,
    number,
)

HISTORY_VIEW_VERSION = "btc-history-view.v1"


def retain_history_point(previous, current):
    """Keep verified closed-day fields in the read cache, not in new facts."""
    point = deepcopy(current)
    if (
        not previous
        or any(row.get("history_contract_version") != HISTORY_VERSION for row in (previous, point))
        or any(
            previous.get(key) != point.get(key)
            for key in ("provider", "instrument", "product", "timestamp")
        )
    ):
        return point
    times = point.get("field_timestamps")
    times = times if isinstance(times, dict) else {}
    point["field_timestamps"] = times
    old_times = previous.get("field_timestamps")
    old_times = old_times if isinstance(old_times, dict) else {}
    retained = point.get("retained_history_fields")
    retained = dict(retained) if isinstance(retained, dict) else {}
    for field in ("spot_price", "aggregate_oi_usd"):
        old_clock = old_times.get(field)
        try:
            clock = datetime.fromisoformat(old_clock.replace("Z", "+00:00"))
        except (ValueError, TypeError, AttributeError):
            continue
        if (
            point.get(field) is None
            and number(previous.get(field), positive=field == "spot_price") is not None
            and clock.tzinfo is not None
        ):
            point[field], times[field], retained[field] = previous[field], old_clock, old_clock
    basis, old_basis = point.get("funding_basis"), previous.get("funding_basis")
    if (
        isinstance(old_basis, dict)
        and old_basis.get("state") == "complete"
        and number(previous.get("funding_rate"), signed=True) is not None
        and (not isinstance(basis, dict) or basis.get("state") != "complete")
    ):
        for field in ("funding_rate", "funding_zscore", "funding_basis"):
            point[field] = deepcopy(previous.get(field))
        anchors = old_basis.get("anchors")
        retained["funding_rate"] = anchors.get("next_at") if isinstance(anchors, dict) else None
    if retained:
        point["retained_history_fields"] = retained
    return point


def history_rows(rows):
    result = deepcopy(rows)
    for row in result:
        native = (
            row.get("history_contract_version") == HISTORY_VERSION
            and row.get("provider") == "binance_futures"
            and row.get("instrument") == "BTCUSDT"
            and row.get("product") == "USDT_PERPETUAL"
        )
        basis = row.get("funding_basis")
        basis = basis if isinstance(basis, dict) else {}
        baseline = basis.get("baseline")
        baseline = baseline if isinstance(baseline, dict) else {}
        if not native or basis.get("state") != "complete":
            row["funding_rate"] = None
        if (
            not native
            or basis.get("state") != "complete"
            or baseline.get("formula_version") != FUNDING_Z_VERSION
            or baseline.get("days") != BASELINE_DAYS
        ):
            row["funding_zscore"] = None
    return result


def annotate_history_chart(chart, rows):
    providers = sorted({str(row["provider"]) for row in rows if row.get("provider")})
    binance = providers == ["binance_futures"]
    native = bool(rows) and all(
        row.get("history_contract_version") == HISTORY_VERSION for row in rows
    )
    observed = []
    for row in rows:
        basis = row.get("funding_basis")
        anchors = basis.get("anchors") if isinstance(basis, dict) else None
        fields = row.get("field_timestamps")
        clocks = list(fields.values()) if isinstance(fields, dict) else []
        if isinstance(anchors, dict) and anchors.get("next_at"):
            clocks.append(anchors["next_at"])
        for value in clocks:
            try:
                clock = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (ValueError, TypeError, AttributeError):
                continue
            if clock.tzinfo is not None:
                observed.append(clock)
    chart["metadata"].update(
        data_points=len(rows),
        providers=providers,
        primary_provider=providers[0] if len(providers) == 1 else None,
        source_caption="Binance · BTC USDT 永续" if binance else " / ".join(providers),
        updated_at=max(observed).isoformat() if observed else None,
        history_contract={
            "version": HISTORY_VIEW_VERSION,
            "state": "native" if native else "legacy",
            "bucket_precision": "date" if native else "unverified",
            "window_as_of": rows[-1].get("timestamp") if native else None,
            "price_kind": "mark" if binance else "unverified",
            "oi_scope": "single_venue" if binance else "unverified",
            "quote_currency": "USDT" if binance else None,
            "funding_formula_version": FUNDING_Z_VERSION,
        },
    )
    labels = {
        "BTC 价格": ("BTC 标记价" if binance else "BTC 价格", "spot_price"),
        "聚合 OI": ("Binance OI" if binance else "持仓金额", "aggregate_oi_usd"),
        "Funding Z": ("日均结算费率 Z", None),
        "Funding Rate": ("日均结算费率", None),
    }
    for dataset in chart["datasets"]:
        label, field = labels[dataset["label"]]
        dataset["display_label"] = label
        dataset["observed_at"] = [
            row["field_timestamps"].get(field)
            if field and isinstance(row.get("field_timestamps"), dict)
            else None
            for row in rows
        ]
        if binance and field:
            dataset["unit"] = "USDT"
    if binance:
        chart["axes"]["y_price"]["unit"] = "USDT"
        chart["axes"]["y_oi"]["unit"] = "USDT"
    return chart


def project_cached_history(payload):
    chart = ((payload.get("futures") or {}).get("charts") or {}).get("leverage_pressure_timeline")
    metadata = chart.get("metadata") if isinstance(chart, dict) else None
    contract = metadata.get("history_contract") if isinstance(metadata, dict) else None
    if not chart or isinstance(contract, dict) and contract.get("version") == HISTORY_VIEW_VERSION:
        return payload, False
    result = deepcopy(payload)
    chart = result["futures"]["charts"]["leverage_pressure_timeline"]
    for dataset in chart.get("datasets") or []:
        if dataset.get("label") == "Funding Z":
            dataset["data"] = [None for _ in dataset.get("data", [])]
            dataset["display_label"] = "日均结算费率 Z"
        elif dataset.get("label") == "聚合 OI":
            dataset["display_label"] = "持仓金额"
    # These old provider/timestamp fields came from current perps, not the
    # historical input. Keep the original numbers, but remove false attribution.
    chart.setdefault("metadata", {}).update(
        providers=[],
        primary_provider=None,
        source_caption="",
        updated_at=None,
        history_contract={
            "version": HISTORY_VIEW_VERSION,
            "state": "legacy",
            "bucket_precision": "unverified",
        },
    )
    if not any(
        value is not None
        for dataset in chart.get("datasets", [])
        for value in dataset.get("data", [])
    ):
        chart.update(status="data_insufficient", empty_reason="尚无已核验的历史读数")
    result["snapshot_state"] = "stale"
    return result, True
