"""Cancelling stale detail reads and strict microsecond/snapshot identity guards."""

import json
import subprocess
from pathlib import Path

from test_research_divergence_capture import divergent_request
from test_research_publication import publisher as publisher

from app.services.research_divergence import divergence_trace
from app.services.research_reading_rules import RULE_ROOT


async def test_client_rejects_scope_clock_and_late_generation_without_timers(publisher):
    request, at = await divergent_request(publisher)
    state = request.inputs
    frame = state["divergences"]["current"]
    snapshot = await publisher.snapshot(frame["four_hour"]["snapshot_id"], as_of=at)
    trace = divergence_trace(snapshot, await publisher.history(snapshot), limit=480).model_dump(
        mode="json"
    )
    script = (
        (Path(__file__).parent / "fixtures/divergence_client.mjs")
        .read_text(encoding="utf-8")
        .replace("CLIENT", json.dumps((RULE_ROOT / "divergence_reads.js").as_uri()))
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(dict(state=state, frame=frame, trace=trace)),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    assert result.stdout == "validated"
