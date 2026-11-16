"""Public contracts and the manually invoked, local-only Codex import command."""

import argparse
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from test_research_macro_import import NOW, packet
from test_research_macro_import import importer as importer
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_macro
from app.core.config import settings
from app.schemas.research_macro_import import MacroReleaseImport
from scripts.import_macro_release import load_packet, local_api, publish_packet


async def test_import_read_verify_openapi_and_viewer_permissions(api, importer, monkeypatch):
    client, _, app = api
    service, _ = importer
    monkeypatch.setattr(research_macro, "MacroReleaseImportService", lambda *args: service)
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    response = await client.post("/api/v1/research/macro-releases/import", json=packet())
    assert response.status_code == 200
    identity = response.json()["receipt"]["import_id"]
    again = await client.post("/api/v1/research/macro-releases/import", json=packet())
    assert again.json() == response.json()
    view = await client.get(
        "/api/v1/research/macro-releases", params={"release": "cpi", "reference_month": "2026-09"}
    )
    assert view.status_code == 200 and view.json()["status"] == "ready"
    assert view.json()["publications"] == [response.json()]
    verified = await client.post(f"/api/v1/research/macro-releases/{identity}/verify")
    assert verified.status_code == 200 and verified.json()["matched"]
    assert verified.json()["network_used"] is False
    assert verified.json()["authenticity_check"] == "not_independently_verified"
    paths = app.openapi()["paths"]
    assert paths["/api/v1/research/macro-releases/import"]["post"]["requestBody"]
    assert paths["/api/v1/research/macro-releases"]["get"]["responses"]["200"]
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="v", tenant_id="local", username="v", roles=["viewer"], is_active=True
    )
    assert (await client.get("/api/v1/research/macro-releases?release=cpi")).status_code == 200
    assert (
        await client.post(f"/api/v1/research/macro-releases/{identity}/verify")
    ).status_code == 200
    assert (
        await client.post("/api/v1/research/macro-releases/import", json=packet())
    ).status_code == 403


async def test_api_invalid_scope_future_read_and_corrupt_archive(
    api, importer, publisher, monkeypatch
):
    client, _, _ = api
    service, _ = importer
    monkeypatch.setattr(research_macro, "MacroReleaseImportService", lambda *args: service)
    for query in [
        {"release": "nfp"},
        {"release": "cpi", "reference_month": "2026-13"},
        {"release": "cpi", "as_of": NOW.replace(tzinfo=None).isoformat()},
        {"release": "cpi", "as_of": (NOW + timedelta(seconds=1)).isoformat()},
    ]:
        assert (
            await client.get("/api/v1/research/macro-releases", params=query)
        ).status_code == 422
    invalid = packet()
    invalid["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    assert (
        await client.post("/api/v1/research/macro-releases/import", json=invalid)
    ).status_code == 422
    assert (await client.post("/api/v1/research/macro-releases/missing/verify")).status_code == 404
    published = (await client.post("/api/v1/research/macro-releases/import", json=packet())).json()
    receipt = published["receipt"]
    publisher.documents._path(receipt["input_document"]).write_bytes(b"broken fixture")
    assert (
        await client.post(f"/api/v1/research/macro-releases/{receipt['import_id']}/verify")
    ).status_code == 503
    view = (await client.get("/api/v1/research/macro-releases?release=cpi")).json()
    assert view["status"] == "source_unavailable" and view["error_code"]


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://127.0.0.1/other",
        "http://user:secret@localhost",
        "http://localhost?q=x",
        "http://localhost#fragment",
    ],
)
def test_cli_rejects_remote_or_ambiguous_write_target(origin):
    with pytest.raises(argparse.ArgumentTypeError):
        local_api(origin)


def test_cli_validation_default_never_connects_to_api_or_database(tmp_path):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(packet()), encoding="utf-8")
    source = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/import_macro_release.py", "--input", str(path)],
        cwd=source,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["mode"] == "validation_only_no_network_or_database_write"
    assert json.loads(result.stdout)["measures"] == 1
    missing = subprocess.run(
        [sys.executable, "scripts/import_macro_release.py", "--input", str(path), "--apply"],
        cwd=source,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 2 and "--base-url" in missing.stderr
    path.write_text(json.dumps({**packet(), "private_extra": "not accepted"}), encoding="utf-8")
    invalid = subprocess.run(
        [sys.executable, "scripts/import_macro_release.py", "--input", str(path)],
        cwd=source,
        capture_output=True,
        text=True,
    )
    assert invalid.returncode == 1 and "not accepted" not in invalid.stderr


async def test_cli_posts_only_import_and_verify_with_token_not_in_url(importer, monkeypatch):
    service, _ = importer
    result = await service.publish(packet())
    checked = await service.verify(result.receipt.import_id)
    seen = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        assert "synthetic-token" not in str(request.url)
        seen.append(request.url.path)
        return httpx.Response(
            200,
            json=(checked if request.url.path.endswith("/verify") else result).model_dump(
                mode="json"
            ),
        )

    monkeypatch.setenv("RESEARCH_IMPORT_TOKEN", "synthetic-token")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert publish_packet(
            MacroReleaseImport.model_validate(packet()), "http://127.0.0.1:8002", client=client
        )["verification"]["matched"]
    assert seen == [
        "/api/v1/research/macro-releases/import",
        f"/api/v1/research/macro-releases/{result.receipt.import_id}/verify",
    ]


@pytest.mark.parametrize("failure", ["http", "verify"])
def test_cli_does_not_report_success_when_server_or_postcommit_verify_fails(failure):
    def handler(request):
        if failure == "http":
            return httpx.Response(503, text="sensitive response must not be echoed")
        if request.url.path.endswith("/verify"):
            return httpx.Response(503)
        return httpx.Response(
            200, json={"receipt": {"import_id": "research-macro-import:" + "a" * 64}}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="macro_release_import_") as error:
            publish_packet(
                MacroReleaseImport.model_validate(packet()), "http://localhost:8002", client=client
            )
    assert "sensitive" not in str(error.value)


def test_cli_load_rejects_large_input_before_parse(tmp_path):
    path = tmp_path / "large.json"
    path.write_bytes(b"x" * 2500001)
    with pytest.raises(ValueError, match="too_large"):
        load_packet(path)
