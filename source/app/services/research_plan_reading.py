"""Verify a historical reading link without current-rule or market recomputation."""

from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


async def verify_plan_reading(publications, request, *, tenant_id, now):
    """The narrative remains a browser capture; linking grants no authority."""
    detail = await ReadingService(publications).get(request.evidence.reading_id, tenant_id)
    receipt = detail.receipt
    if max(receipt.recorded_at, receipt.as_of) > now:
        raise ReadingError("research_plan_reading_not_yet_known")
    if (receipt.asset, receipt.product) != (request.terms.asset, request.terms.product):
        raise ReadingError("research_plan_reading_market_mismatch")
    used = set(detail.artifact.request.output["inputIds"]) & set(receipt.fact_ids)
    if (
        len(receipt.price_snapshot_ids) != 2
        or set(receipt.price_snapshot_ids) != set(request.evidence.price_snapshot_ids)
        or used != set(request.evidence.fact_ids)
    ):
        raise ReadingError("research_plan_reading_evidence_mismatch")
    return receipt
