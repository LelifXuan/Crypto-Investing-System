"""Frozen from the independently accepted 1562-file v1 baseline, before v2 edits."""

import json
from pathlib import Path

import pytest

from app.repositories.execution_report_inputs import decimal_values, scope_columns
from app.schemas.execution_import import body_hash, canonical
from app.schemas.execution_report_inputs import PublishedReportInput, ReportInputImport

GOLDEN = json.loads(
    (Path(__file__).parent / "fixtures/execution_report_inputs_v1_golden.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("case", GOLDEN["cases"])
def test_old_requests_and_published_facts_keep_json_hashes_clocks_and_exact_children(case):
    row = ReportInputImport.model_validate(case["request"])
    assert row.model_dump_json() == case["request_json"]
    assert body_hash(row) == case["request_hash"]
    assert body_hash(row.fact) == case["fact_hash"]
    assert canonical(decimal_values(row.fact)) == case["decimal_values"]
    assert canonical(scope_columns(row.fact)) == case["scope_columns"]
    published = PublishedReportInput.model_validate(case["published"])
    assert published.model_dump_json() == case["published_json"]
    assert body_hash(published) == case["published_hash"]
    assert "version" not in canonical(row.fact).get("declarations", {})
