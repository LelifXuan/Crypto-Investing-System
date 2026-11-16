"""Native currency metadata recovery, independent of prices or direction."""

from copy import deepcopy

from app.services.btc_derivatives.sources.bybit_catalog import CURRENCY_VERSION


def project_cached_option_currency(payload):
    quality = payload.get("data_quality") or {}
    options = payload.get("options") or {}
    chart = (options.get("charts") or {}).get("strike_surface") or {}
    provider = (
        quality.get("primary_option_provider")
        or (options.get("metrics", {}).get("skew_25d") or {}).get("provider")
        or (chart.get("metadata") or {}).get("primary_provider")
    )
    if (
        provider != "bybit"
        or (quality.get("option_currency") or {}).get("version") == CURRENCY_VERSION
    ):
        return payload, False
    result = deepcopy(payload)
    result.setdefault("data_quality", {})["option_currency"] = {
        "version": None,
        "required_version": CURRENCY_VERSION,
        "status": "unverified",
    }
    result["snapshot_state"] = "stale"
    return result, True
