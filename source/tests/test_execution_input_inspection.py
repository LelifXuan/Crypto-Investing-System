"""Exercise read-only storage probes and sealed input classification on tiny owned DBs."""

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_execution_basis_contracts import command as basis_command
from test_execution_basis_contracts import coverage
from test_execution_capture_reader import add_fill, add_money, setup
from test_execution_report_contracts import command, fx
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import journal as journal

from scripts.inspect_execution_inputs import InspectionRequest, inspect, main, readonly_manager


def request_for(plan, **changes):
    data = dict(tenant_id="t", instrument_id="btc-usdt-perp", reporting_currency="USD", plan=plan)
    return InspectionRequest(**{**data, **changes})


def database(journal):
    return Path(journal[0]._engine.url.database)


def test_cli_never_creates_a_missing_file_or_echoes_request(tmp_path, capsys):
    path = tmp_path / "sensitive missing.sqlite"
    assert main(["--database", str(path)]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "read_failed"}
    assert not path.exists()
    private = tmp_path / "private.json"
    private.write_text('{"account_id":"do-not-echo"}')
    assert main(["--database", str(path), "--request", str(private)]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "invalid_request"}


@pytest.mark.asyncio
async def test_empty_schema_is_unavailable_and_write_protection_is_real(tmp_path):
    path = tmp_path / "hash # & space %.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sentinel(v TEXT)")
    before = path.read_bytes()
    result = await inspect(path)
    assert result["status"] == "storage_unavailable"
    assert result["storage"]["ledger"] == "uninitialized"
    assert "inventory" not in result
    async with readonly_manager(path) as manager:
        async with manager.session() as session:
            assert await session.scalar(text("PRAGMA query_only")) == 1
            with pytest.raises(OperationalError, match="readonly"):
                await session.execute(text("INSERT INTO sentinel VALUES ('bad')"))
        async with manager.session() as session:
            # Even if application code accidentally resets its PRAGMA, the URI remains read-only.
            await session.execute(text("PRAGMA query_only=OFF"))
            with pytest.raises(OperationalError, match="readonly"):
                await session.execute(text("INSERT INTO sentinel VALUES ('bad')"))
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_read_seal_is_not_source_coverage_and_period_excludes_replay(journal):
    _, plan, position = await setup(journal)
    path = database(journal)
    metadata = await inspect(path)
    assert metadata["status"] == "storage_only"
    assert "inventory" not in metadata
    await add_fill(journal, position, "private-opening", at=plan.period_start)
    await add_fill(journal, position, "private-closing", at=plan.period_end)
    await add_fill(journal, position, "later", at=plan.period_end + timedelta(seconds=1))
    await add_money(journal, "fee", kind="FEE")
    await add_money(journal, "funding")
    await add_money(journal, "withdrawal", kind="TRANSFER", transfer_scope="EXTERNAL")
    await add_money(journal, "unknown", kind="TRANSFER", transfer_scope="UNKNOWN")
    reply = await inspect(path, request_for(plan))
    assert reply["status"] == "inspected" and not reply["source_coverage_verified"]
    assert reply["financial_result"] == "not_computed"
    data = reply["inventory"]
    assert data["read_complete"] and data["sealed_rows"] == {"fills": 2, "cash": 4}
    assert data["product"]["fills"] == 1
    assert data["product"]["position_bases"] == 1
    assert data["product"]["specs_without_position_basis"] == 0
    assert data["product"]["fee_rows_with_product_tag"] == 0
    assert data["product"]["fill_coverage"]["unassessed_scopes"] == 1
    assert data["account"]["cash_counts"] == {
        "FEE": 1,
        "FUNDING": 1,
        "SETTLEMENT": 0,
        "TRANSFER": 2,
    }
    assert data["account"]["transfers"] == {"EXTERNAL": 1, "INTERNAL": 0, "UNKNOWN": 1}
    assert data["account"]["fee_currencies"] == 1
    output = json.dumps(reply)
    for item in ["private-closing", position.fact_id, plan.declaration_fact_id, "synthetic"]:
        assert item not in output


@pytest.mark.asyncio
async def test_claims_use_explicit_distinct_sources_and_quotes_are_endpoint_specific(journal):
    _, plan, position = await setup(journal)
    _, inputs, _, basis = journal
    spec = position.fact.specification.spec_id
    claim = await basis.append(
        basis_command(
            coverage(
                spec_id=spec, from_exclusive=plan.period_start, through_inclusive=plan.period_end
            )
        )
    )
    mark = await inputs.append(
        command(
            dict(
                kind="MARK_QUOTE",
                source="synthetic",
                account_id="a",
                input_id="quote",
                spec_id=spec,
                price_at=plan.period_end,
                price="110.91",
            )
        )
    )
    direct = await inputs.append(command(fx(price_at=plan.period_start)))
    plan = plan.model_copy(
        update={
            "coverage_fact_ids": (claim.fact_id,),
            "valuation_fact_ids": (mark.fact_id, direct.fact_id),
        }
    )
    req = request_for(
        plan, fill_sources={spec: ["synthetic", "other"]}, cash_sources={"USDT": ["test"]}
    )
    reply = await inspect(database(journal), req)
    data = reply["inventory"]
    fill = data["product"]["fill_coverage"]["requested_scopes"][0]
    assert fill == {"declared_for_interval": False, "gap_counts_by_source": [0, 1]}
    assert not data["account"]["cash_coverage"]["requested_scopes"][0]["declared_for_interval"]
    start, end = data["endpoint_quotes"]["start"], data["endpoint_quotes"]["end"]
    assert start["product_marks"] == 0 and start["specs_without_mark"] == 1
    assert end["product_marks"] == 1 and end["specs_without_mark"] == 0
    assert start["direct_fx"] == 1 and end["direct_fx"] == 0
    assert start["currencies_without_direct_fx"] + 1 == end["currencies_without_direct_fx"]
    assert start["currencies_with_multiple_fx"] == 0
    one = await inspect(database(journal), request_for(plan, fill_sources={spec: ["synthetic"]}))
    assert one["inventory"]["product"]["fill_coverage"]["requested_scopes"][0][
        "declared_for_interval"
    ]
    assert not one["source_coverage_verified"]


@pytest.mark.asyncio
async def test_bad_or_unscoped_references_never_return_a_partial_inventory(journal):
    _, plan, _ = await setup(journal)
    for req in [
        request_for(plan, tenant_id="other"),
        request_for(plan, instrument_id="elsewhere"),
        request_for(plan, fill_sources={"outside": ["src"]}),
        request_for(plan.model_copy(update={"declaration_fact_id": "not-a-real-record"})),
        request_for(
            plan.model_copy(update={"known_as_of": plan.known_as_of + timedelta(days=36500)})
        ),
    ]:
        reply = await inspect(database(journal), req)
        assert reply["status"] == "capture_blocked" and "inventory" not in reply
        assert "not-a-real-record" not in json.dumps(reply)


@pytest.mark.asyncio
async def test_duplicate_valuation_quotes_do_not_cover_other_native_currencies(journal):
    _, plan, _ = await setup(journal)
    inputs = journal[1]
    refs = [
        (await inputs.append(command(fx(input_id=k, price_at=plan.period_end)))).fact_id
        for k in ("one", "two")
    ]
    plan = plan.model_copy(update={"valuation_fact_ids": tuple(refs)})
    data = (await inspect(database(journal), request_for(plan)))["inventory"]
    endpoints = data["endpoint_quotes"]
    assert endpoints["end"]["direct_fx"] == 2
    assert endpoints["end"]["currencies_with_multiple_fx"] == 1
    assert (
        endpoints["end"]["currencies_without_direct_fx"]
        == endpoints["start"]["currencies_without_direct_fx"] - 1
    )


@pytest.mark.asyncio
async def test_cli_reads_real_wal_via_private_request_without_logging_identifiers(
    journal, tmp_path
):
    import asyncio
    import sys

    _, plan, position = await setup(journal)
    await add_fill(journal, position, "private-fill")
    private = tmp_path / "request.json"
    private.write_text(request_for(plan).model_dump_json(), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "inspect_execution_inputs.py"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        str(script),
        "--database",
        str(database(journal)),
        "--request",
        str(private),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=tmp_path,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0
    reply = json.loads(stdout)
    assert reply["inventory"]["product"]["fills"] == 1
    assert b"private-fill" not in stdout + stderr
    assert plan.declaration_fact_id.encode() not in stdout + stderr
