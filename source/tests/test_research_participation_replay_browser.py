"""Browser plugin unavailable; Chromium checks the candidate and frozen worker graphs."""

from copy import deepcopy

import pytest
from test_research_divergence_evolution_browser import (
    test_actual_v23_v24_module_workers_replay_offline_and_reclaim_resources as run_worker_checks,
)
from test_research_divergence_evolution_capture import js, version_rules
from test_research_participation_reading import candidate_request
from test_research_publication import publisher as publisher


@pytest.fixture
async def archived_participation(publisher):
    records = []
    captured, _, _ = await candidate_request(publisher)
    for observed in (False, True):
        state = deepcopy(captured.inputs)
        if not observed:
            state["participation"] = None
        expected = js(state, module="reading_v26.js")
        prior = deepcopy(state)
        prior.pop("participation")
        prior.pop("participationError")
        records.append(
            dict(
                rules=version_rules("research-reading-v25").model_dump(mode="json"),
                inputs=prior,
                output=js(prior, module="reading_v25.js"),
            )
        )
        for pooled in (False, True):
            inputs = state
            if pooled:
                inputs = js(
                    state,
                    function="compactReadingInputs",
                    module="capture_v4.js",
                    argument="data,{minimumBytes:0}",
                )
                if observed:
                    assert inputs["capturePool"]["schema_version"] == "research-capture-envelope-v4"
            records.append(
                dict(
                    rules=version_rules("research-reading-v26").model_dump(mode="json"),
                    inputs=inputs,
                    output=expected,
                )
            )
    return records


def test_v25_v26_plain_and_pooled_workers_replay_without_market_requests(archived_participation):
    run_worker_checks(archived_participation)
