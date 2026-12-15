"""Rebuild v27 policy sources and delegate the unchanged v26 evidence checks."""

from app.schemas.research_fomc_context import FomcMarketContext
from app.schemas.research_fomc_reading import ResearchFomcReading
from app.services.research_capture_pool_v5 import expand_reading_inputs
from app.services.research_fomc_context import FomcMarketContextService
from app.services.research_fomc_reading import fomc_reading
from app.services.research_macro_capture import _frame_ids, _view_ids
from app.services.research_macro_reading import at

VERSIONS = {"research-reading-v27", "research-reading-v28"}


def _need(value, code):
    if not value:
        raise ValueError("fomc_capture_" + code)


def fomc_state(request):
    _need(request.output.get("version") in VERSIONS, "version_invalid")
    state = expand_reading_inputs(request.inputs)
    # The entire new optional family may be absent in plain v27 inputs. That
    # means unavailable, exactly as the frozen JS reader represents absence.
    # A partially present family still requires its explicit boolean flag.
    # Keep the original wire object unchanged for identity and offline replay.
    if not {"fomcContext", "fomcContextError"}.intersection(state):
        state = {**state, "fomcContext": None, "fomcContextError": False}
    _need("fomcContext" in state and type(state.get("fomcContextError")) is bool, "flags_invalid")
    return state


def fomc_dependencies(request):
    if request.output.get("version") not in VERSIONS:
        return dict(facts=(), prices=())
    raw = fomc_state(request)["fomcContext"]
    if raw is None:
        return dict(facts=(), prices=())
    context = FomcMarketContext.model_validate(raw)
    facts, prices = set(), set()
    for frame in (context.current, context.previous):
        if frame is not None:
            for event in frame.events:
                facts.add(event.decision.fact_id)
                prices.update(r.snapshot_id for r in event.reactions if r.snapshot_id)
    _need(len(facts) <= 16 and len(prices) <= 4, "reference_budget_exceeded")
    return dict(facts=tuple(sorted(facts)), prices=tuple(sorted(prices)))


def prior_request(request):
    if request.output.get("version") not in VERSIONS:
        return request
    state = fomc_state(request)
    state = {
        key: value for key, value in state.items() if key not in {"fomcContext", "fomcContextError"}
    }
    dependencies = fomc_dependencies(request)
    # Keep shared old price roots: deleting a reference used by both families
    # would alter the prior contract. Unknown remaining references still face
    # the original v26 known-source checks.
    existing = set()

    def strings(value):
        if isinstance(value, str):
            existing.add(value)
        elif isinstance(value, dict):
            for child in value.values():
                strings(child)
        elif isinstance(value, list):
            for child in value:
                strings(child)

    strings(state)
    output = {key: value for key, value in request.output.items() if key != "fomcPolicy"}
    output["version"] = "research-reading-v26"
    output["reasons"] = [row for row in output["reasons"] if row.get("id") != "fomc_history"]
    output["inputIds"] = [
        value
        for value in output["inputIds"]
        if value not in dependencies["facts"]
        and (value not in dependencies["prices"] or value in existing)
    ]
    # Internal expanded inputs have already passed the v5 40k-node/1MB limits;
    # do not pretend the restored object is a new 20k-node network request.
    return request.model_copy(update={"inputs": state, "output": output})


async def verify_fomc(publications, request, now):
    state = fomc_state(request)
    projection = fomc_reading(state)
    if state["fomcContext"] is None:
        return projection
    context = FomcMarketContext.model_validate(state["fomcContext"])
    asset, product = state["asset"], state["product"]
    cutoff = at(state["data"]["generated_at"])
    _need(cutoff is not None and cutoff <= now, "future_cutoff")
    current = context.current.as_of == cutoff
    selected = (
        _view_ids(state["data"]["prices"], asset, product)
        if current
        else _frame_ids(context.current)
    )
    _need(
        all(
            identity == selected.get(period)
            for period, identity in _frame_ids(context.current).items()
        ),
        "current_price_not_bound",
    )
    previous = {}
    if context.previous is not None:
        if current:
            observed = state.get("observations")
            historical = observed.get("historical_research") if observed else None
            _need(
                not state.get("observationsError")
                and observed
                and at(observed["as_of"]) == cutoff
                and historical
                and historical["status"] in {"ready", "partial"},
                "history_not_bound",
            )
            _need(at(historical["as_of"]) == context.previous.as_of, "previous_cutoff_not_bound")
            previous = _view_ids(historical["prices"], asset, product)
            _need(
                all(
                    identity == previous.get(period)
                    for period, identity in _frame_ids(context.previous).items()
                ),
                "previous_price_not_bound",
            )
        else:
            previous = _frame_ids(context.previous)
    expected = await FomcMarketContextService(publications, clock=lambda: now).read(
        asset=asset,
        product=product,
        as_of=context.current.as_of,
        four_hour_snapshot_id=selected.get("4h"),
        day_snapshot_id=selected.get("1d"),
        previous_as_of=context.previous.as_of if context.previous else None,
        previous_four_hour_snapshot_id=previous.get("4h"),
        previous_day_snapshot_id=previous.get("1d"),
    )
    _need(context == expected, "source_projection_changed")
    return projection


async def verify_fomc_inputs(publications, request, now, base_verifier, *, tenant_id=None):
    projection = await verify_fomc(publications, request, now)
    actual = ResearchFomcReading.model_validate(request.output["fomcPolicy"])
    _need(actual == projection, "output_changed")
    reasons = [row for row in request.output["reasons"] if row.get("id") == "fomc_history"]
    _need(len(reasons) == bool(projection.events), "reason_missing_or_duplicated")
    if reasons:
        row = reasons[0]
        _need(
            set(row) == {"id", "label", "text", "refs", "time"}
            and row["label"] == "政策决定与公告价格窗口"
            and row["text"] == projection.details
            and row["refs"] == list(projection.references)
            and at(row["time"]) == projection.asOf,
            "reason_changed",
        )
    references = request.output["inputIds"]
    _need(
        isinstance(references, list)
        and len(references) == len(set(references))
        and set(projection.references) <= set(references),
        "references_missing",
    )
    result = await base_verifier(publications, prior_request(request), now, tenant_id=tenant_id)
    asset, product, cutoff, prices, facts = result
    return (
        asset,
        product,
        cutoff,
        prices,
        tuple(dict.fromkeys([*facts, *fomc_dependencies(request)["facts"]])),
    )
