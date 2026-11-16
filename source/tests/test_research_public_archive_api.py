import httpx
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.v1.endpoints import research
from app.integrations.research_public import ResearchPublicClient
from app.repositories.research_repository import ResearchRepository
from app.services.research_evidence import ResearchEvidenceService


async def test_public_audit_rest_offline_verify_legacy_and_missing_archive(api):
    client, workbench, app = api
    service = ResearchEvidenceService(
        workbench.publications.database, workbench.publications.documents
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                text='const historical_data = [{"date":"2026-10-18",'
                '"entry_queue":12,"exit_queue":0}];',
            )
        )
    ) as http:
        await service.sync_public(ResearchPublicClient(http), asset="ETH")
    # The default REST dependency uses this workbench's isolated document store.
    view = await client.get("/api/v1/research/evidence/ETH")
    assert view.status_code == 200
    attempt_id = view.json()["source_attempt_id"]
    response = await client.get(f"/api/v1/research/source-attempts/{attempt_id}")
    assert response.status_code == 200 and response.json()["documents"][0]["status_code"] == 200
    proof = await client.post(f"/api/v1/research/source-attempts/{attempt_id}/verify")
    assert proof.status_code == 200 and proof.json()["matched"]
    assert proof.json()["network_used"] is False
    document = response.json()["input_document"]
    workbench.publications.documents._path(document).unlink()
    failure = await client.post(f"/api/v1/research/source-attempts/{attempt_id}/verify")
    assert failure.status_code == 503
    assert failure.json()["detail"] == "research_public_archive_unreadable"
    assert (await client.get("/api/v1/research/source-attempts/missing")).status_code == 404
    schema = app.openapi()
    assert "/api/v1/research/source-attempts/{attempt_id}/verify" in schema["paths"]
    assert "PublicSourceAttempt" in schema["components"]["schemas"]
    async with service.database.writer_session() as session:
        from datetime import datetime, timezone

        at = datetime.now(timezone.utc)
        await ResearchRepository(session).append_source_attempt(
            "validatorqueue", {"checked_at": at.isoformat(), "status": "ready"}, at=at
        )
    legacy = (await client.get("/api/v1/research/evidence/ETH")).json()["source_attempt_id"]
    assert (await client.get(f"/api/v1/research/source-attempts/{legacy}")).status_code == 200
    assert (
        await client.post(f"/api/v1/research/source-attempts/{legacy}/verify")
    ).status_code == 409


async def test_explicit_refresh_is_targeted_and_offline_policy_is_enforced(api, monkeypatch):
    from app.core.config import settings

    client, workbench, app = api
    service = ResearchEvidenceService(
        workbench.publications.database, workbench.publications.documents
    )
    seen = []

    async def sync(*, asset):
        seen.append(asset)
        return {}

    monkeypatch.setattr(service, "sync_public", sync)
    app.dependency_overrides[research.get_public_research] = lambda: service
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    receipt = await client.post("/api/v1/research/evidence/HYPE/refresh")
    assert receipt.status_code == 202
    await workbench.jobs.wait(receipt.json()["job_id"], timeout_seconds=1)
    assert seen == ["HYPE"]
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    assert (await client.post("/api/v1/research/evidence/HYPE/refresh")).status_code == 503


async def test_raw_document_preview_is_referenced_bounded_and_plain_text(api):
    client, workbench, _ = api
    service = ResearchEvidenceService(
        workbench.publications.database, workbench.publications.documents
    )
    text = '<html>publisher preamble</html>const historical_data = [{"date":"2026-10-18",'
    text += '"entry_queue":12,"exit_queue":0}];' + " archive tail" * 2000
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=text))
    ) as http:
        await service.sync_public(ResearchPublicClient(http), asset="ETH")
    attempt_id = (await client.get("/api/v1/research/evidence/ETH")).json()["source_attempt_id"]
    attempt = (await client.get(f"/api/v1/research/source-attempts/{attempt_id}")).json()
    digest = attempt["documents"][0]["body_sha256"]
    url = f"/api/v1/research/source-attempts/{attempt_id}/documents/{digest}"
    first = (await client.get(url)).json()
    assert first["text"].startswith("const historical_data")
    assert len(first["text"]) == 12000 and first["character_offset"] > 0
    assert first["byte_length"] == len(text.encode()) and first["next_offset"] is not None
    second = (await client.get(url, params={"offset": first["next_offset"]})).json()
    assert second["character_offset"] == first["next_offset"]
    assert (await client.get(url, params={"offset": -1})).status_code == 422
    outside = url.replace(digest, "f" * 64)
    assert (await client.get(outside)).status_code == 404
