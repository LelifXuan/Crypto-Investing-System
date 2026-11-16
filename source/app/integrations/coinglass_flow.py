"""Join provider-reported OKX buckets, never recent-trade samples or USD OI.

USD taker volume gives a notional CVD *change* within one closed 4H bucket.
The cumulative series has no universal origin. OI uses base-coin quantities at
adjacent closes, so price revaluation does not masquerade as position growth.
"""

import hashlib
from datetime import datetime, timezone

from app.integrations.coinglass_research import BASE, DURATION, _canonical, _number
from app.integrations.okx_research import ResearchSourceError
from app.schemas.research import EvidenceFact

METRIC = "okx_spot_swap_flow_4h"
FORMULA = "coinglass-okx-flow-window-v1"
SCOPE = "OKX_SPOT_USDT_SWAP"
VOLUME_FIELDS = ("taker_buy_volume_usd", "taker_sell_volume_usd")
PATHS = {
    "spot": "/api/spot/taker-buy-sell-volume/history",
    "swap": "/api/futures/v2/taker-buy-sell-volume/history",
    "oi": "/api/futures/open-interest/history",
}


def closed_rows(rows, received):
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ResearchSourceError("coinglass_flow_history_schema_changed")
    result = {}
    for row in rows:
        stamp = row.get("time") if isinstance(row, dict) else None
        if type(stamp) is not int or stamp < 1_500_000_000_000 or stamp % DURATION:
            raise ResearchSourceError("coinglass_flow_invalid_bucket")
        if stamp + DURATION > int(received.timestamp() * 1000):
            continue
        if stamp in result and result[stamp] != row:
            raise ResearchSourceError("coinglass_flow_conflicting_bucket")
        result[stamp] = row
    return result


def flow_facts(asset, captures):
    """Intersection only: a missing window or preceding OI cannot become zero."""
    maps = {kind: closed_rows(rows, at) for kind, (rows, _, at) in captures.items()}
    known = max(at for _, _, at in captures.values())
    facts = []
    for stamp in sorted(set(maps["spot"]) & set(maps["swap"]) & set(maps["oi"])):
        if stamp - DURATION not in maps["oi"]:
            continue
        original = {kind: rows[stamp] for kind, rows in maps.items()}
        original["oi_before"] = maps["oi"][stamp - DURATION]
        values = {}
        for kind in ("spot", "swap"):
            for side, field in zip(("buy", "sell"), VOLUME_FIELDS, strict=True):
                values[f"{kind}_{side}_usd"] = _number(original[kind][field], nonnegative=True)
        for kind, key in (("oi_before", "oi_before_coin"), ("oi", "oi_after_coin")):
            ohlc = {
                f: _number(original[kind][f], nonnegative=True)
                for f in ("open", "high", "low", "close")
            }
            if ohlc["high"] < max(ohlc.values()) or ohlc["low"] > min(ohlc.values()):
                raise ResearchSourceError("coinglass_flow_inconsistent_oi")
            values[key] = ohlc["close"]
        revision = hashlib.sha256(_canonical(original)).hexdigest()
        facts.append(
            (
                EvidenceFact(
                    family="leverage",
                    asset=asset,
                    metric=METRIC,
                    source="coinglass",
                    source_url=BASE + PATHS["swap"],
                    source_event_id=f"{asset}:{SCOPE}:{METRIC}:{stamp}",
                    revision=revision,
                    event_time=datetime.fromtimestamp((stamp + DURATION) / 1000, timezone.utc),
                    available_at=known,
                    availability_basis="first_observed",
                    values=values,
                    unit="USD_and_base_coin",
                    quality="reported",
                    formula_version=FORMULA,
                    metadata={
                        "scope": SCOPE,
                        "interval": "4h",
                        "bar_open_ms": stamp,
                        "bar_close_ms": stamp + DURATION,
                        "spot_instrument": f"{asset}-USDT",
                        "swap_instrument": f"{asset}-USDT-SWAP",
                        "oi_unit": asset,
                        "volume_unit": "USD",
                        "coverage": "provider_reported_closed_bucket",
                        "cvd_basis": "window_taker_buy_minus_sell_not_net_capital_flow",
                        "market_direction": "not_inferred",
                        "parsed_row_sha256": revision,
                        "row_archive_kind": "canonical_parsed_json",
                    },
                ),
                _canonical(original),
            )
        )
    if not facts:
        raise ResearchSourceError("coinglass_flow_no_matching_closed_window")
    return facts


async def fetch_flow(client, asset, *, prior=None, force=False):
    from app.integrations.coinglass_participation import collect_participation

    independent = await collect_participation(client, asset, prior=prior, force=force)
    publications = {
        kind: capture.publication for kind, capture in independent.items() if capture.fetched
    }
    try:
        if any(capture.legacy is None for capture in independent.values()):
            # Keep partial endpoint errors on their own receipts. A denied OI
            # endpoint must not permanently disable the successful spot capture.
            raise ResearchSourceError("coinglass_flow_independent_source_unavailable")
        captures = {kind: capture.legacy for kind, capture in independent.items()}
        parsed = flow_facts(asset, captures)
        for _, body in parsed:
            await client._archive(body)
    except (ResearchSourceError, ValueError, KeyError, TypeError, OSError) as exc:
        exc.participation_publications = publications
        raise
    return [f for f, _ in parsed], {
        "scope": SCOPE,
        "source_response_sha256": {k: digest for k, (_, digest, _) in captures.items()},
        "participation_publications": publications,
    }
