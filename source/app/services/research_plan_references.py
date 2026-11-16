"""Verify optional chart-to-plan references outside the database writer gate."""

import asyncio

from app.schemas.research_plan import FrozenPlanLevelReference
from app.services.research_chart import build_research_chart


class PlanReferenceError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


async def verify_level_references(publications, request, now):
    result = []
    for reference in request.evidence.level_references:
        if reference.snapshot_id not in request.evidence.price_snapshot_ids:
            raise PlanReferenceError("research_plan_reference_outside_evidence")
        snapshot = await publications.snapshot(reference.snapshot_id, as_of=now)
        if snapshot is None or snapshot.analysis.calculated_at > now:
            raise PlanReferenceError("research_plan_reference_not_yet_known")
        if snapshot.snapshot_id != reference.snapshot_id:
            raise PlanReferenceError("research_plan_reference_identity_invalid", 503)
        if (snapshot.analysis.series.asset, snapshot.analysis.series.product) != (
            request.terms.asset,
            request.terms.product,
        ):
            raise PlanReferenceError("research_plan_reference_market_mismatch")
        try:
            history = await publications.history(snapshot)
            selected = reference.anchor_keys if reference.selection == "manual" else None
            chart = await asyncio.to_thread(build_research_chart, snapshot, history, 20, selected)
        except (OSError, ValueError) as exc:
            if str(exc).startswith("fibonacci_"):
                raise PlanReferenceError("research_plan_reference_anchors_invalid") from exc
            raise PlanReferenceError("research_plan_reference_archive_unreadable", 503) from exc
        f = chart.technical.fibonacci
        if tuple(a.key for a in f.anchors) != reference.anchor_keys:
            raise PlanReferenceError("research_plan_reference_anchors_mismatch")
        if f.status != "ready" or reference.kind == "extension" and f.extension_status != "ready":
            raise PlanReferenceError("research_plan_reference_structure_not_valid")
        level = next(
            (
                v
                for v in f.levels
                if (v.kind, v.ratio)
                == (
                    reference.kind,
                    reference.ratio,
                )
            ),
            None,
        )
        if level is None:
            raise PlanReferenceError("research_plan_reference_ratio_invalid")
        if getattr(request.terms, reference.target).price != level.price:
            raise PlanReferenceError("research_plan_reference_price_mismatch")
        result.append(
            FrozenPlanLevelReference(
                reference=reference,
                input_hash=chart.input_hash,
                source_timeframe=chart.series.timeframe,
                price=level.price,
                anchors=f.anchors,
                verified_at=now,
            )
        )
    return tuple(result)
