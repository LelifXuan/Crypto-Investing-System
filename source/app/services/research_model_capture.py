"""Rebuild both model frames from capture-bound source publications, no writes."""

from datetime import datetime

from app.schemas.research_classic_models import ResearchClassicModelComparison
from app.schemas.research_model_context import ModelPeriodReading, ResearchModelContext
from app.services.research_classic_models import ResearchClassicModelService


class ModelCaptureError(ValueError):
    pass


def unknown_period():
    return ModelPeriodReading(
        status="unknown", kind="not_compared", priceEvent="none", summary="—", references=()
    )


async def verify_model_context(publications, state, cutoff, now):
    values = state.get("classicModels")
    errors = state.get("classicModelsErrors", {"fourHour": False, "daily": False})
    if (
        not isinstance(errors, dict)
        or set(errors) != {"fourHour", "daily"}
        or any(type(v) is not bool for v in errors.values())
    ):
        raise ModelCaptureError("model_flags_invalid")
    if values is not None and (
        not isinstance(values, dict) or set(values) != {"fourHour", "daily"}
    ):
        raise ModelCaptureError("model_inputs_invalid")
    raw_observations = state.get("observations")
    observed = (
        raw_observations
        if raw_observations
        and not state.get("observationsError")
        and datetime.fromisoformat(raw_observations["as_of"].replace("Z", "+00:00")) == cutoff
        else None
    )
    historical = observed.get("historical_research") if observed else None
    views = state["data"]["prices"]
    rows = {"fourHour": unknown_period(), "daily": unknown_period()}
    notice = ""
    for period, key in (("4h", "fourHour"), ("1d", "daily")):
        raw = (values or {}).get(key)
        if raw is None:
            continue
        read = ResearchClassicModelComparison.model_validate(raw)
        view = next(v for v in views if v["series"]["timeframe"] == period)
        current = view.get("snapshot")
        old = (
            next(
                (
                    v.get("snapshot")
                    for v in historical.get("prices", ())
                    if v["series"]["timeframe"] == period
                ),
                None,
            )
            if historical and historical.get("status") == "ready"
            else None
        )
        if (
            current is None
            or read.as_of != cutoff
            or read.current.classic.snapshot_id != current["snapshot_id"]
            or (read.previous is None) != (old is None)
            or old is not None
            and (
                read.previous.classic.snapshot_id != old["snapshot_id"]
                or read.previous_as_of
                != datetime.fromisoformat(historical["as_of"].replace("Z", "+00:00"))
            )
        ):
            raise ModelCaptureError("model_scope_or_clock_invalid")
        actual = await ResearchClassicModelService(publications, clock=lambda: now).read(
            asset=state["asset"],
            product=state["product"],
            timeframe=period,
            snapshot_id=current["snapshot_id"],
            as_of=cutoff,
            previous_snapshot_id=old["snapshot_id"] if old else None,
            previous_as_of=read.previous_as_of,
        )
        if actual != read:
            raise ModelCaptureError("model_projection_changed")
        if errors[key] or state.get("priceReadError") or view["status"] != "ready":
            continue
        change = read.change
        silent = change.kind in {
            "not_compared",
            "same_close",
            "scope_changed",
            "method_changed",
            "late_knowledge",
            "nonadjacent",
            "coverage_changed",
        }
        rows[key] = ModelPeriodReading(
            status="observed",
            kind=change.kind,
            priceEvent=change.price_event,
            summary="—" if silent else change.summary,
            references=(
                read.current.classic.snapshot_id,
                *((read.previous.classic.snapshot_id,) if read.previous else ()),
            ),
        )
        significant = (
            change.price_event in {"crossed_above", "crossed_below", "returned_inside"}
            or change.kind
            in {"input_revised", "model_ended", "rolling_reselection", "model_reselected"}
            or change.kind == "same_model_refit"
            and change.current_position is not None
            and change.current_position != read.current.classic.primary.position
        )
        if not notice and significant:
            notice = f"{'4H' if period == '4h' else '日线'}：{change.summary}"
    summary = " ".join(
        f"{label}：{rows[key].summary}"
        for label, key in (("4H", "fourHour"), ("日线", "daily"))
        if rows[key].summary != "—"
    )
    return ResearchModelContext(**rows, summary=summary, notice=notice)
