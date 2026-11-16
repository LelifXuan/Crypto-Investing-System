from decimal import Decimal

from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api
from test_research_workbench_api import current_history

from app.schemas.research import ResearchSeries


async def test_changes_rest_is_read_only_snapshot_bound_and_handles_missing_archives(api):
    client, workbench, app = api
    workbench.allow_external_reads = False
    publications = workbench.publications
    series = ResearchSeries(asset="BTC", timeframe="4h")
    source = current_history(series)
    await publications.refresh(series, client=Client(publications, source))
    before, _ = await publications.read(series)
    changed = source.model_copy(
        update={
            "candles": source.candles[:-2]
            + (
                source.candles[-2].model_copy(update={"quote_volume": Decimal("300")}),
                source.candles[-1],
            )
        }
    )
    await publications.refresh(series, client=Client(publications, changed))
    current, meta = await publications.read(series)
    attempt_id = meta["change_attempt_id"]
    response = await client.get(f"/api/v1/research/price-changes/{attempt_id}")
    assert response.status_code == 200
    result = response.json()
    assert result["kind"] == "history_revision" and result["new_closed_bars"] == 0
    assert result["from_snapshot_id"] == before.snapshot_id
    assert result["to_snapshot_id"] == current.snapshot_id
    assert result["close_change"] == "0" and result["revised_overlap_bars"] == 1
    assert (await client.get("/api/v1/research/price-changes/unknown")).status_code == 404
    assert "/api/v1/research/price-changes/{attempt_id}" in app.openapi()["paths"]
    publications.documents._path(before.history_document).unlink()
    failure = await client.get(f"/api/v1/research/price-changes/{attempt_id}")
    assert failure.status_code == 503
    assert (await publications.read(series))[0] == current
