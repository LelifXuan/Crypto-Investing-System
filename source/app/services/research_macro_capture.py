"""Rebuild capture-bound macro inputs at both original knowledge cutoffs."""

from datetime import datetime

from app.schemas.research_macro_analysis import ResearchMacroAnalysis
from app.services.research_capture_pool import capture_inputs
from app.services.research_macro_analysis import ResearchMacroAnalysisService
from app.services.research_macro_reading import macro_reading


class MacroReadingCaptureError(ValueError):
    pass


def _need(condition, code):
    if not condition:
        raise MacroReadingCaptureError("macro_release_" + code)


def _time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _view_ids(views, asset, product):
    return {
        p["series"]["timeframe"]: p["snapshot"]["snapshot_id"]
        for p in views
        if p.get("snapshot") and (p["series"]["asset"], p["series"]["product"]) == (asset, product)
    }


def _frame_ids(frame):
    identities = {}
    for event in frame.events:
        for reaction in event.reactions:
            if reaction.snapshot_id:
                period = reaction.series.timeframe
                _need(
                    period not in identities or identities[period] == reaction.snapshot_id,
                    "multiple_price_inputs",
                )
                identities[period] = reaction.snapshot_id
    return identities


async def verify_macro_releases(publications, state, cutoff, now):
    raw = state.get("macroReleases")
    _need(type(state.get("macroReleasesError", False)) is bool, "flag_invalid")
    if raw is None:
        return macro_reading(state, None)
    read = ResearchMacroAnalysis.model_validate(raw)
    asset, product = state["asset"], state["product"]
    _need((read.asset, read.product) == (asset, product), "scope_invalid")
    _need(read.current.as_of <= cutoff, "future_input")
    current = read.current.as_of == cutoff
    _need(current or state.get("macroReleasesError"), "cutoff_invalid")
    selected = (
        _view_ids(state["data"]["prices"], asset, product) if current else _frame_ids(read.current)
    )
    if current:
        _need(
            all(
                identity == selected.get(period)
                for period, identity in _frame_ids(read.current).items()
            ),
            "current_price_invalid",
        )
    previous_ids = {}
    if read.previous is not None:
        if current:
            observed = state.get("observations")
            historical = observed.get("historical_research") if observed else None
            _need(
                not state.get("observationsError")
                and observed
                and _time(observed["as_of"]) == cutoff
                and historical
                and historical["status"] in {"ready", "partial"},
                "history_not_bound",
            )
            _need(
                _time(historical["as_of"]) == read.previous.as_of,
                "previous_cutoff_invalid",
            )
            previous_ids = _view_ids(historical["prices"], asset, product)
            _need(
                all(
                    identity == previous_ids.get(period)
                    for period, identity in _frame_ids(read.previous).items()
                ),
                "previous_price_invalid",
            )
        else:
            previous_ids = _frame_ids(read.previous)
    expected = await ResearchMacroAnalysisService(publications, clock=lambda: now).read(
        asset=asset,
        product=product,
        as_of=read.current.as_of,
        four_hour_snapshot_id=selected.get("4h"),
        day_snapshot_id=selected.get("1d"),
        previous_as_of=read.previous.as_of if read.previous else None,
        previous_four_hour_snapshot_id=previous_ids.get("4h"),
        previous_day_snapshot_id=previous_ids.get("1d"),
    )
    _need(expected == read, "projection_changed")
    return macro_reading(state, read)


def macro_dependencies(request):
    result = {
        name: set()
        for name in (
            "macro_price_snapshot_ids",
            "macro_fact_ids",
            "macro_forecast_ids",
            "macro_release_import_ids",
            "macro_source_attempt_ids",
        )
    }
    if (
        request.output.get("version")
        not in {
            "research-reading-v21",
            "research-reading-v22",
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
        }
        or capture_inputs(request).get("macroReleases") is None
    ):
        return {k: () for k in result}
    read = ResearchMacroAnalysis.model_validate(capture_inputs(request)["macroReleases"])
    for frame in (read.current, read.previous):
        if frame is None:
            continue
        for event in frame.events:
            if event.actual_head:
                for actual in event.actual_head.measures:
                    result["macro_release_import_ids"].add(actual.import_id)
                    result["macro_fact_ids"].add(actual.record.fact_id)
            for forecast in event.forecasts:
                result["macro_forecast_ids"].add(forecast.forecast_id)
                if forecast.source_attempt_id:
                    result["macro_source_attempt_ids"].add(forecast.source_attempt_id)
            result["macro_price_snapshot_ids"].update(
                r.snapshot_id for r in event.reactions if r.snapshot_id
            )
    return {k: tuple(sorted(v)) for k, v in result.items()}
