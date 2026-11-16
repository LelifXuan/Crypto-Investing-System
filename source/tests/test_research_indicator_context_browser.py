"""Browser plugin not available: use the project's owned Playwright runtime.

Flow: unified research -> folded context -> save/replay -> display preferences
and market switch; no additional permanent cards or client fetches per indicator.
"""

import asyncio

import pytest
from test_research_classic_browser import verify_ui
from test_research_indicator_context_capture import indicator_request
from test_research_publication import publisher as publisher


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
async def test_context_fold_capture_replay_and_scope_switch(publisher, width, height):
    request, _ = await indicator_request(publisher)
    histories = {
        v["snapshot"]["snapshot_id"]: await publisher.history(
            await publisher.snapshot(v["snapshot"]["snapshot_id"])
        )
        for v in request.inputs["data"]["prices"]
    }
    await asyncio.to_thread(verify_ui, request.inputs, histories, width, height)
