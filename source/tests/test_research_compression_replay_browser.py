"""Actual offline Chromium workers for frozen v23/v24 and staged v25 graphs."""

import pytest
from test_research_compression_reading import episode_request
from test_research_divergence_evolution_browser import (
    archived_evolution as archived_evolution,
)
from test_research_divergence_evolution_browser import (
    test_actual_v23_v24_module_workers_replay_offline_and_reclaim_resources as check_workers,
)
from test_research_divergence_evolution_capture import js, version_rules
from test_research_publication import publisher as publisher


@pytest.fixture
async def archived_compression(publisher, archived_evolution):
    request, _ = await episode_request(publisher, ["111", "112", "110"])
    packed = js(
        request.inputs,
        function="compactReadingInputs",
        module="capture_v3.js",
        argument="data,{minimumBytes:0}",
    )
    assert packed["capturePool"]["schema_version"] == "research-capture-envelope-v3"
    return [
        *archived_evolution,
        *(
            dict(
                rules=version_rules("research-reading-v25").model_dump(mode="json"),
                inputs=value,
                output=request.output,
            )
            for value in (request.inputs, packed)
        ),
    ]


def test_v25_and_historical_workers_are_offline_and_reclaim_all_resources(archived_compression):
    check_workers(archived_compression)
