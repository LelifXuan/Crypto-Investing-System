"""Local artifacts require full independent rebuilds, not just self-consistent hashes."""

import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_research_diagnostic_engine import protocol
from test_research_strategy_sources import READ, publish
from test_research_strategy_sources import publications as source_publications

from app.schemas.research_diagnostic import DiagnosticLocalManifest, DiagnosticRequest
from app.services.research_diagnostic_archive import (
    read_artifact,
    readonly_diagnostic_publications,
    verify_diagnostic_run,
    write_diagnostic_run,
)


@pytest.fixture
async def publications(tmp_path):
    async for service in source_publications.__wrapped__(tmp_path):
        yield service


async def request(publications):
    roots = [await publish(publications, value) for value in ("4h", "1d")]
    registered = protocol(universe=[dict(asset="BTC", product="SPOT", timeframe="4h")])
    return DiagnosticRequest(
        request_id=uuid4(),
        protocol=registered,
        sources=[dict(series=root.analysis.series, snapshot_id=root.snapshot_id) for root in roots],
    )


def hashes(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def rewrite_and_rehash(root, filename, value):
    body = json.dumps(value, sort_keys=True).encode()
    (root / filename).write_bytes(body)
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["files"][filename] = hashlib.sha256(body).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")


async def test_full_grid_round_trip_is_read_only_and_keeps_actual_knowledge(publications, tmp_path):
    selected = await request(publications)
    before = hashes(tmp_path)
    target = tmp_path / "result"
    manifest, report = await write_diagnostic_run(
        publications, selected, target, evaluated_at=READ, batch_limit=17
    )
    assert report.grid_candidates == report.received_candidates == 216
    assert len([name for name in manifest.files if name.startswith("batch-")]) == 13
    assert manifest.registration == "local_rebuildable_diagnostic_not_registered_event"
    inputs = read_artifact(target / "inputs.json")
    assert len(inputs) == 2 and all(value["status"] == "verified" for value in inputs)
    first = read_artifact(target / "batch-000000.json")["candidates"][0]
    assert first["source_known_at"] > first["decision_at"]
    assert first["cohort"] == "retrospective_archive_prefix_not_pit"
    assert await verify_diagnostic_run(publications, target) == (manifest, report)
    after = hashes(tmp_path)
    assert all(after[name] == digest for name, digest in before.items())
    with pytest.raises(FileExistsError):
        await write_diagnostic_run(publications, selected, target, evaluated_at=READ)


async def test_database_uri_enforces_read_only_even_for_accidental_writer(publications, tmp_path):
    selected = await request(publications)
    database = tmp_path / "source.db"
    original = database.read_bytes()
    async with readonly_diagnostic_publications(database, tmp_path / "documents") as reader:
        root = await reader.snapshot(selected.sources[0].snapshot_id, as_of=READ)
        assert root is not None
        assert (await reader.history(root)).candles
        with pytest.raises(OperationalError, match="readonly"):
            async with reader.database.writer_session() as session:
                await session.execute(text("DELETE FROM event_store"))
    assert database.read_bytes() == original


@pytest.mark.parametrize("kind", ["receipt", "candidate", "report", "missing_batch"])
async def test_hashes_alone_cannot_bless_changed_receipts_candidates_or_report(
    publications, tmp_path, kind
):
    target = tmp_path / "result"
    await write_diagnostic_run(publications, await request(publications), target, evaluated_at=READ)
    if kind == "receipt":
        value = read_artifact(target / "inputs.json")
        value[0]["source_known_at"] = "2026-10-20T00:00:02Z"
        rewrite_and_rehash(target, "inputs.json", value)
        reason = "source_receipts_changed"
    elif kind == "candidate":
        value = read_artifact(target / "batch-000000.json")
        value["candidates"][0]["arms"][0]["reason"] = "changed_but_rehashed"
        rewrite_and_rehash(target, "batch-000000.json", value)
        reason = "candidate_reconstruction_mismatch"
    elif kind == "report":
        value = read_artifact(target / "report.json")
        value["splits"]["development"]["primary_time_groups"] += 1
        rewrite_and_rehash(target, "report.json", value)
        reason = "report_reconstruction_mismatch"
    else:
        path = target / "manifest.json"
        value = read_artifact(path)
        del value["files"]["batch-000001.json"]
        path.write_text(json.dumps(value), encoding="utf-8")
        (target / "batch-000001.json").unlink()
        reason = "candidate_batch_missing"
    with pytest.raises(ValueError, match=reason):
        await verify_diagnostic_run(publications, target)


async def test_missing_market_keeps_denominator_and_forged_path_names_are_rejected(
    publications, tmp_path
):
    selected = await request(publications)
    selected = selected.model_copy(update={"sources": ()})
    target = tmp_path / "result"
    manifest, report = await write_diagnostic_run(publications, selected, target, evaluated_at=READ)
    assert report.received_candidates == 216
    assert all(value.status == "coverage_incomplete" for value in report.splits.values())
    for value in report.splits.values():
        assert all(
            arm.unknown == value.all_nonpurged.expected_candidates
            and arm.all_opportunity_mean_net_return_percent is None
            for arm in value.all_nonpurged.arms.values()
        )
    assert await verify_diagnostic_run(publications, target) == (manifest, report)
    raw = manifest.model_dump(mode="json")
    raw["files"]["../escape.json"] = "a" * 64
    with pytest.raises(ValueError, match="file_identity_invalid"):
        DiagnosticLocalManifest.model_validate(raw)


def test_duplicate_json_keys_are_not_silently_overwritten(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text('{"status":"unknown","status":"profitable"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate_json_key"):
        read_artifact(path)


async def test_cli_run_and_verify_with_real_minimal_archive(publications, tmp_path):
    selected = await request(publications)
    request_path = tmp_path / "request.json"
    request_path.write_text(selected.model_dump_json(), encoding="utf-8")
    target = tmp_path / "command result"
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_research_diagnostic.py"
    common = [
        "--database",
        str(tmp_path / "source.db"),
        "--documents",
        str(tmp_path / "documents"),
        "--output",
        str(target),
    ]

    def invoke(command, *extra):
        return subprocess.run(
            [sys.executable, str(script), command, *common, *extra],
            capture_output=True,
            text=True,
            timeout=90,
        )

    run = await asyncio.to_thread(invoke, "run", "--request", str(request_path))
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["received_candidates"] == 216
    verify = await asyncio.to_thread(invoke, "verify")
    assert verify.returncode == 0, verify.stderr
    assert json.loads(verify.stdout)["status"] == "rebuilt_and_verified"
    rerun = await asyncio.to_thread(invoke, "run", "--request", str(request_path))
    assert rerun.returncode == 1 and "diagnostic_failed" in rerun.stderr
