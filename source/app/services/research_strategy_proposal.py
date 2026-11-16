"""Pure final-clock recheck; expensive source work stays outside the writer lock."""

from datetime import timedelta

from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_opportunity import ResearchOpportunityTerms
from app.schemas.research_strategy import ResearchStrategyProposal
from app.schemas.research_strategy_contract import StrategySizing
from app.schemas.research_strategy_instrument import StrategyInstrumentProjection
from app.schemas.research_strategy_sources import StrategyPriceQualification
from app.services.research_opportunity import finalize_opportunity
from app.services.research_strategy_levels import build_levels, size_research_scenario


def finalize_proposal(terms, price, catalog, at):
    checks, blockers = dict(price.checks), list(price.blockers)
    for role, snapshot in (("trigger", price.trigger_price), ("primary", price.primary_price)):
        if snapshot is None:
            continue
        analysis = snapshot.analysis
        expected = (
            (_epoch_ms(at) - 90000) // analysis.series.duration_ms
        ) * analysis.series.duration_ms
        if (
            analysis.event_time_ms
            < expected - terms.filters.maximum_price_lag_bars * analysis.series.duration_ms
        ):
            checks[f"{role}_coverage"] = "failed"
            blockers.append(f"{role}_price_stale")
    blockers = list(dict.fromkeys(blockers))
    price = StrategyPriceQualification.model_validate(
        {
            **price.model_dump(),
            "evaluated_at": at,
            "checks": checks,
            "blockers": tuple(blockers),
            "status": "unavailable"
            if "unavailable" in checks.values()
            else "price_blocked"
            if blockers
            else "price_qualified",
        }
    )
    if catalog.status == "available":
        error = None
        if at - catalog.catalog_received_at > timedelta(
            seconds=terms.instrument.maximum_age_seconds
        ):
            error = "strategy_catalog_stale"
        elif not catalog.instrument.published_at <= at < catalog.instrument.valid_until:
            error = "strategy_catalog_research_window_expired"
        if error:
            catalog = StrategyInstrumentProjection(
                request=catalog.request,
                status="unavailable",
                error_code=error,
                known_at=catalog.known_at,
                catalog_received_at=catalog.catalog_received_at,
            )
    levels = None
    if catalog.status != "available":
        blockers.append(catalog.error_code)
    elif price.formation is not None:
        try:
            levels = build_levels(
                price.formation,
                terms.parameters,
                catalog.instrument,
                direction=terms.direction,
                created_at=at,
            )
        except ValueError as exc:
            code = str(exc)
            blockers.append(
                code
                if code.startswith("strategy_") and len(code) <= 120
                else "strategy_levels_invalid_or_outside_precision"
            )
    else:
        blockers.append("strategy_formation_unavailable")
    if isinstance(terms, ResearchOpportunityTerms):
        return finalize_opportunity(terms, price, catalog, levels, blockers, at)
    if blockers:
        sizing = StrategySizing(status="blocked", blockers=("strategy_qualification_blocked",))
    elif levels is not None:
        try:
            sizing = size_research_scenario(
                levels, catalog.instrument, terms.costs, terms.risk_budget, as_of=at
            )
        except ValueError:
            sizing = StrategySizing(
                status="blocked", blockers=("strategy_risk_precision_unsupported",)
            )
        blockers.extend(sizing.blockers)
    else:
        sizing = StrategySizing(status="unavailable", blockers=("strategy_levels_unavailable",))
        blockers.extend(sizing.blockers)
    return ResearchStrategyProposal(
        terms=terms,
        generated_at=at,
        price_qualification=price,
        instrument_projection=catalog,
        levels=levels,
        sizing=sizing,
        blockers=tuple(dict.fromkeys(blockers)),
        system_availability="stale"
        if any("_stale" in value for value in blockers)
        else "unavailable"
        if price.status == "unavailable" or catalog.status == "unavailable"
        else "ready",
        status="source_unavailable"
        if price.status == "unavailable" or catalog.status == "unavailable"
        else "blocked"
        if blockers
        else "ready_for_market_scenario",
    )
