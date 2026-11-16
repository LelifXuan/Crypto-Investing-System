"""Dynamic roles from canonical publications, plus exhaustive independent filters.

The synthetic price histories below are QA cases, not the user's trading records.
"""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from test_research_condition_reading import condition_request
from test_research_price import candle
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_research_temporal import CLOSE, counts, publish

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_archive_inventory import inventory_archive
from app.services.research_dynamic_horizons import dynamic_roles
from app.services.research_observations import ResearchObservationService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import current_rules
from app.services.research_readings import ReadingService
from app.services.research_technical import trend_systems

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


def test_exhaustive_dynamic_horizons_match_independent_server_projection():
    script = (Path(__file__).parent / "fixtures/dynamic_horizons.mjs").read_text(encoding="utf-8")
    script = script.replace("'DYNAMIC_URI'", json.dumps((ROOT / "dynamic_horizons.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    cases = json.loads(result.stdout)
    assert len(cases) == 4096
    for case in cases:
        assert dynamic_roles(case["rows"]) == case["expected"]


async def dynamic_request(publisher, *, daily_count=200, counter=True):
    """Publish actual typed OHLCV, then use the normal observation/read pipeline."""
    at = CLOSE + timedelta(minutes=1)
    frames = {}
    for tf, count in (("1d", daily_count), ("4h", 200)):
        end = CLOSE.replace(hour=0) if tf == "1d" else CLOSE
        duration = 86_400_000 if tf == "1d" else 14_400_000
        bars = tuple(
            candle(i, price=str(500 - i if tf == "4h" and counter else 100 + i)).model_copy(
                update={"ts_open": int(end.timestamp() * 1000) - (count - i) * duration}
            )
            for i in range(count)
        )
        frames[tf], _ = await publish(publisher, end, timeframe=tf, bars=bars, seen=at)
    state = dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        data=dict(
            product="SPOT",
            generated_at=at.isoformat(),
            prices=[
                dict(
                    series=s.analysis.series.model_dump(mode="json"),
                    snapshot=s.model_dump(mode="json"),
                    status="ready",
                    trend_systems=trend_systems(s.analysis).model_dump(mode="json"),
                )
                for s in (frames["1d"], frames["4h"])
            ],
        ),
        chart=None,
        priceReadError=False,
        classicModels=None,
        classicModelsErrors=dict(fourHour=False, daily=False),
        macroReleases=None,
        macroReleasesError=False,
    )
    for key in (
        "coinglass",
        "evidence",
        "observations",
        "liquidity",
        "calendar",
        "onchain",
        "macroContext",
        "ethStaking",
        "ethWithdrawals",
    ):
        state[key], state[key + "Error"] = None, False
    state.update(
        participation=None,
        participationError=False,
        compression=None,
        compressionError=False,
        compressionEpisodes={"fourHour": None, "daily": None},
        compressionEpisodeErrors={"fourHour": False, "daily": False},
    )
    state["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: at).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=frames["4h"].snapshot_id,
            day_snapshot_id=frames["1d"].snapshot_id,
            as_of=at,
            include_horizons=True,
        )
    ).model_dump(mode="json")
    return ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=current_rules().rule_digest,
        inputs=state,
        output=reading_output(state),
    ), at


@pytest.mark.parametrize(
    "daily_count,counter,main,tactical",
    [
        (200, True, "1d", "4h"),
        (80, False, "4h", None),
    ],
)
async def test_canonical_roles_save_replay_and_protect_original_inputs(
    publisher,
    tmp_path,
    daily_count,
    counter,
    main,
    tactical,
):
    request, at = await dynamic_request(publisher, daily_count=daily_count, counter=counter)
    context = request.output["horizonContext"]
    assert context["primaryTimeframe"] == main
    assert context["tacticalTimeframe"] == tactical
    assert context["primarySide"] == "long"
    assert context["tacticalSide"] == ("short" if counter else "unknown")
    if counter:
        assert context["title"] == "日线多头主线，4H回调；主多辅空"
    reader = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    receipt = await reader.capture(request, tenant_id="local", actor_id="qa")
    detail = await reader.get(receipt.reading_id, "local")
    assert detail.artifact.request == request
    assert reading_output(detail.artifact.request.inputs) == request.output
    assert len(detail.artifact.rules.files) == 33
    assert await reader.capture(request, tenant_id="local", actor_id="qa") == receipt
    audit = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert audit.status == "ready" and not audit.issues


@pytest.mark.parametrize(
    "fault",
    [
        "primary",
        "tactical",
        "role",
        "motion",
        "clock",
        "title",
        "period",
        "reason",
        "reason_clock",
    ],
)
async def test_forged_dynamic_role_or_reason_is_rejected_without_writes(publisher, fault):
    request, _, cutoff = await condition_request(publisher)
    forged = deepcopy(request.output)
    context = forged["horizonContext"]
    if fault == "primary":
        context["primaryTimeframe"] = "1w"
    elif fault == "tactical":
        context["tacticalSide"] = "short"
    elif fault == "role":
        context["rows"][2]["role"] = "primary"
    elif fault == "motion":
        context["rows"][2]["motionBlocked"] = "false"
    elif fault == "clock":
        context["rows"][2]["eventTime"] += 1
    elif fault == "title":
        context["title"] = "周线主多"
    elif fault == "period":
        context["rows"].reverse()
    else:
        reason = next(r for r in forged["reasons"] if r["id"] == "horizon_hierarchy")
        reason["text" if fault == "reason" else "time"] = (
            "主多辅空，自动使用高杠杆" if fault == "reason" else "2099-01-01T00:00:00Z"
        )
    before = await counts(publisher)
    with pytest.raises(ReadingError):
        await ReadingService(publisher, clock=lambda: cutoff).capture(
            request.model_copy(update={"output": forged}),
            tenant_id="local",
            actor_id="qa",
        )
    assert await counts(publisher) == before
