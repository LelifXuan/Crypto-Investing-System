"""Read a published, bounded flow bucket at the price snapshot's known cutoff."""

from app.integrations.coinglass_flow import FORMULA, METRIC, SCOPE
from app.repositories.research_observations import bucket_record, published_capture
from app.repositories.research_repository import ResearchRepository
from app.schemas.research_observations import FlowWindow


async def read_flow(session, *, asset, from_at, to_at, as_of):
    # Imported here to share the exact arithmetic/availability rules without an
    # import-time cycle through ResearchObservationService.
    from app.services.research_observations import changes, source_availability, supported

    base = dict(
        from_close_ms=int(from_at.timestamp() * 1000), to_close_ms=int(to_at.timestamp() * 1000)
    )
    record = None
    try:
        capture = await published_capture(
            session, asset=asset, slot="flow", metric=METRIC, as_of=as_of
        )
        if capture:
            record = await bucket_record(
                session, capture=capture, asset=asset, metric=METRIC, event_at=to_at, as_of=as_of
            )
        if not record:
            return FlowWindow(**base, status="unavailable", error_code="flow_window_not_observed")
        f, m = record.fact, record.fact.metadata
        if (
            f.formula_version != FORMULA
            or f.unit != "USD_and_base_coin"
            or f.quality != "reported"
            or m.get("scope") != SCOPE
            or m.get("interval") != "4h"
            or m.get("bar_open_ms") != base["from_close_ms"]
            or m.get("bar_close_ms") != base["to_close_ms"]
            or m.get("spot_instrument") != f"{asset}-USDT"
            or m.get("swap_instrument") != f"{asset}-USDT-SWAP"
            or m.get("oi_unit") != asset
            or m.get("volume_unit") != "USD"
            or m.get("coverage") != "provider_reported_closed_bucket"
            or m.get("cvd_basis") != "window_taker_buy_minus_sell_not_net_capital_flow"
            or to_at.timestamp() - from_at.timestamp() != 14400
        ):
            raise ValueError("flow_scope_invalid")
        values = {
            k: supported(f.values[k])
            for k in (
                "spot_buy_usd",
                "spot_sell_usd",
                "swap_buy_usd",
                "swap_sell_usd",
                "oi_before_coin",
                "oi_after_coin",
            )
        }
        if min(values.values()) < 0:
            raise ValueError("flow_negative_volume")
        attempt = await ResearchRepository(session).source_attempt_as_of(
            f"coinglass:{asset}:flow", as_of=as_of
        )
        current = not capture["degraded"] and source_availability(attempt, to_at, as_of) == "ready"
        return FlowWindow(
            **base,
            status="ready" if current else "stale",
            record=record,
            publication_attempt_id=capture["attempt_id"],
            observed_at=capture["recorded_at"],
            spot_delta_usd=changes(values["spot_sell_usd"], values["spot_buy_usd"], relative=False)[
                0
            ],
            swap_delta_usd=changes(values["swap_sell_usd"], values["swap_buy_usd"], relative=False)[
                0
            ],
            oi_delta_coin=changes(
                values["oi_before_coin"], values["oi_after_coin"], relative=False
            )[0],
        )
    except (ValueError, TypeError, KeyError):
        return FlowWindow(**base, status="unavailable", error_code="flow_window_invalid")
