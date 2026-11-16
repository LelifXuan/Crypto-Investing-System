"""Public daily transfer parser; source revisions retain their observed clock.

The provider uses current address attribution retrospectively. The time field
is retained as a report label; this module never creates a closed 4H window,
investor identity, buy/sell event, first-print release or historical PIT labels.
"""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

from app.schemas.research import EvidenceFact, ResearchHistory

METRICS = {"inflow": "FlowInExNtv", "outflow": "FlowOutExNtv"}
SOURCE = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
VERSION = "coinmetrics-exchange-transfers-v1"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class CoinMetricsSourceError(ValueError):
    pass


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def timestamp_ns(value):
    if not isinstance(value, str) or len(value) > 40:
        raise CoinMetricsSourceError("coinmetrics_timestamp_invalid")
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z", value)
    if match is None:
        raise CoinMetricsSourceError("coinmetrics_timestamp_invalid")
    try:
        base = datetime.fromisoformat(match[1]).replace(tzinfo=UTC)
    except ValueError as exc:
        raise CoinMetricsSourceError("coinmetrics_timestamp_invalid") from exc
    elapsed = base - EPOCH
    fraction = int((match[2] or "").ljust(9, "0"))
    return (elapsed.days * 86400 + elapsed.seconds) * 1000000000 + fraction


def clock_ns(value):
    value = ResearchHistory.aware_utc(value)
    elapsed = value - EPOCH
    return (elapsed.days * 86400 + elapsed.seconds) * 1000000000 + elapsed.microseconds * 1000


def exact_quantity(value):
    if not isinstance(value, str) or len(value) > 160:
        raise CoinMetricsSourceError("coinmetrics_quantity_requires_exact_text")
    if not re.fullmatch(r"[+]?(?:\d+)(?:\.\d+)?(?:[eE][+-]?\d{1,3})?", value):
        raise CoinMetricsSourceError("coinmetrics_quantity_invalid")
    parsed = Decimal(value)
    parts = parsed.as_tuple()
    if not parsed.is_finite() or len(parts.digits) > 64 or abs(parts.exponent) > 64:
        raise CoinMetricsSourceError("coinmetrics_quantity_outside_bounds")
    return parsed


def reference_contract(document):
    rows = document.get("data") if isinstance(document, dict) else None
    if not isinstance(rows, list) or len(rows) > 200:
        raise CoinMetricsSourceError("coinmetrics_reference_invalid")
    selected = {}
    for row in rows:
        if not isinstance(row, dict):
            raise CoinMetricsSourceError("coinmetrics_reference_invalid")
        metric = row.get("metric")
        if metric not in METRICS.values():
            continue
        if (
            metric in selected
            or row.get("unit") != "Native units"
            or row.get("data_type") != "decimal"
            or row.get("reviewable") is not True
        ):
            raise CoinMetricsSourceError("coinmetrics_reference_contract_changed")
        selected[metric] = row
    if set(selected) != set(METRICS.values()):
        raise CoinMetricsSourceError("coinmetrics_reference_metric_missing")
    return {key: selected[key] for key in sorted(selected)}


def parse_report(row, reference, *, asset, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    if (
        asset not in {"BTC", "ETH"}
        or not isinstance(row, dict)
        or row.get("asset") != asset.lower()
    ):
        raise CoinMetricsSourceError("coinmetrics_asset_scope_invalid")
    contract = reference_contract(reference)
    label_ns = timestamp_ns(row.get("time"))
    if label_ns < 0 or label_ns % 86400000000000:
        raise CoinMetricsSourceError("coinmetrics_daily_report_label_invalid")
    day = EPOCH + timedelta(days=label_ns // 86400000000000)
    if day.date() >= received_at.date():
        raise CoinMetricsSourceError("coinmetrics_current_or_future_report_label")
    selected = {"asset": row["asset"], "time": row["time"]}
    values, statuses, missing = {}, {}, []
    for name, metric in METRICS.items():
        if metric not in row:
            raise CoinMetricsSourceError("coinmetrics_metric_not_supported")
        if row[metric] is None:
            if (
                row.get(metric + "-status") is not None
                or row.get(metric + "-status-time") is not None
            ):
                raise CoinMetricsSourceError("coinmetrics_null_review_inconsistent")
            missing.append(name)
            continue
        values[name] = exact_quantity(row.get(metric))
        status, status_time = row.get(metric + "-status"), row.get(metric + "-status-time")
        if status not in {"flash", "reviewed", "revised"}:
            raise CoinMetricsSourceError("coinmetrics_review_state_unknown")
        if not label_ns <= timestamp_ns(status_time) <= clock_ns(received_at):
            raise CoinMetricsSourceError("coinmetrics_review_clock_not_known")
        statuses[name] = {"status": status, "status_time": status_time}
        selected.update(
            {metric: row[metric], metric + "-status": status, metric + "-status-time": status_time}
        )
    return day, contract, selected, values, statuses, missing


def report_gap(row, reference, *, asset, received_at):
    day, _, _, _, _, missing = parse_report(row, reference, asset=asset, received_at=received_at)
    return {"report_time": day, "missing_metrics": missing} if missing else None


def row_fact(row, reference, *, asset, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    day, contract, selected, values, statuses, missing = parse_report(
        row, reference, asset=asset, received_at=received_at
    )
    if missing:
        raise CoinMetricsSourceError("coinmetrics_report_not_yet_complete")
    # 64 coefficient digits and +/-64 exponents fit without context rounding.
    with localcontext() as context:
        context.prec = 200
        values["net_inflow"] = values["inflow"] - values["outflow"]
    normalized = canonical(
        {"parser_version": VERSION, "asset": asset, "row": selected, "reference": contract}
    )
    digest = hashlib.sha256(normalized).hexdigest()
    return EvidenceFact(
        family="onchain",
        asset=asset,
        metric="exchange_transfers_daily",
        source="coinmetrics",
        source_url=SOURCE,
        source_event_id=f"{asset}:1d:{day.date().isoformat()}",
        revision=digest,
        event_time=day,
        available_at=received_at,
        availability_basis="first_observed",
        values=values,
        unit=asset,
        quality="reported",
        formula_version=VERSION,
        metadata={
            "input_document": digest,
            "scope": "coinmetrics_provider_exchange_labels",
            "provider_report_time": row["time"],
            "timestamp_precision": "provider_date_label",
            "exact_interval_alignment": "not_used_for_4h_buckets",
            "label_basis": "current_addresses_retrospective_from_first_balance_not_pit",
            "label_registry_version": "not_exposed",
            "review": statuses,
            "original_publication_time": "unknown",
            "decision_use": "descriptive_daily_transfers_only_no_direction",
            "investor_identity_and_net_buying": "not_inferred",
        },
    ), normalized
