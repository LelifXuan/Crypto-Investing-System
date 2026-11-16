"""Pure, versioned allocation tiers; never query an account or approve an order."""

from decimal import Decimal, localcontext

from app.schemas.research_opportunity import (
    ALLOCATION_FRACTIONS,
    OpportunityAllocation,
    ResearchOpportunityProposal,
)


def finalize_opportunity(terms, price, catalog, levels, blockers, at):
    if terms.sources.series.product == "SPOT" and terms.direction == "short":
        blockers = [*blockers, "spot_short_instrument_not_supported"]
    blockers = tuple(dict.fromkeys(blockers))
    availability = (
        "stale"
        if any("_stale" in reason for reason in blockers)
        else "unavailable"
        if price.status == "unavailable" or catalog.status == "unavailable"
        else "ready"
    )
    allocation_status = (
        "unavailable"
        if availability != "ready"
        else "no_allocation"
        if blockers or levels is None
        else "conditional"
    )
    with localcontext() as context:
        context.prec = 416
        percent = (
            terms.allocation_policy.cap_percent * ALLOCATION_FRACTIONS[terms.parameters.family]
            if allocation_status == "conditional"
            else Decimal(0)
            if allocation_status == "no_allocation"
            else None
        )
    return ResearchOpportunityProposal(
        terms=terms,
        generated_at=at,
        price_qualification=price,
        instrument_projection=catalog,
        levels=levels,
        blockers=blockers,
        system_availability=availability,
        status="source_unavailable"
        if availability != "ready"
        else "blocked"
        if blockers
        else "ready_for_opportunity_decision",
        allocation=OpportunityAllocation(
            status=allocation_status,
            recommended_percent=percent,
            policy=terms.allocation_policy,
            family=terms.parameters.family,
        ),
    )
