"""Policy additions preserve the prior validator, clocks and genuine unknowns."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_research_fomc import KNOWN, store_registered
from test_research_fomc import registered as registered
from test_research_publication import publisher as publisher

from app.schemas.research import ResearchSeries
from app.schemas.research_fomc_context import (
    FomcDecisionObservation,
    FomcMarketContext,
    FomcMarketFrame,
)
from app.schemas.research_macro_release_context import MacroPriceReaction
from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_fomc_capture import fomc_dependencies, prior_request, verify_fomc_inputs
from app.services.research_fomc_reader import registered_fomc
from app.services.research_fomc_reading import fomc_reading


@pytest.fixture
def policy_state(registered):
    row, documents = registered
    decision = registered_fomc(row, documents, as_of=KNOWN)
    context = FomcMarketContext(
        asset="BTC",
        product="SPOT",
        current=FomcMarketFrame(
            as_of=KNOWN,
            events=(
                FomcDecisionObservation(
                    decision=decision,
                    reactions=tuple(
                        MacroPriceReaction(
                            series=ResearchSeries(asset="BTC", product="SPOT", timeframe=period),
                            event_time=decision.published_at,
                            status="source_unavailable",
                        )
                        for period in ("4h", "1d")
                    ),
                ),
            ),
            issues=(),
            source_errors=(),
            scan_limited=False,
        ),
    )
    return dict(
        asset="BTC",
        product="SPOT",
        timeframe="4h",
        fomcContext=context.model_dump(mode="json"),
        fomcContextError=False,
        macroContext=None,
        macroContextError=False,
        data=dict(generated_at=KNOWN.isoformat(), prices=[]),
    )


def request(state):
    projection = fomc_reading(state)
    reasons = [
        dict(
            id="fomc_history",
            label="政策决定与公告价格窗口",
            text=projection.details,
            refs=list(projection.references),
            time=state["fomcContext"]["current"]["as_of"],
        )
    ]
    return ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest="a" * 64,
        inputs=state,
        output=dict(
            version="research-reading-v27",
            fomcPolicy=projection.model_dump(mode="json"),
            reasons=reasons,
            inputIds=list(projection.references),
        ),
    )


def test_missing_policy_prices_are_unknown_and_do_not_vote_or_invent_zero(policy_state):
    result = fomc_reading(policy_state)
    assert result.status == "observed" and len(result.events) == 1
    assert result.events[0].knownAt == KNOWN
    assert result.events[0].publishedAt < KNOWN
    assert all(w.percentChange is None and w.beforeAt is None for w in result.events[0].windows)
    assert all(w.status == "source_unavailable" for w in result.events[0].windows)
    assert "2026-09-16 FOMC" in result.summary
    assert "direction" not in result.model_dump() and "permission" not in result.model_dump()


def test_absent_policy_is_unavailable_and_a_failed_read_retains_dated_evidence(policy_state):
    missing = {**policy_state, "fomcContext": None}
    assert fomc_reading(missing).status == "unavailable"
    assert not fomc_reading(missing).references
    stale = deepcopy(policy_state)
    stale["data"]["generated_at"] = (KNOWN + timedelta(days=1)).isoformat()
    stale["fomcContextError"] = True
    result = fomc_reading(stale)
    assert result.status == "last_known" and result.asOf == KNOWN
    assert result.references == fomc_reading(policy_state).references
    stale["fomcContextError"] = False
    with pytest.raises(ValueError, match="clock_invalid"):
        fomc_reading(stale)


@pytest.mark.parametrize("fault", ["flag", "method", "future", "scope", "float", "duplicate"])
def test_invalid_policy_inputs_are_rejected_before_capture(policy_state, fault):
    state = deepcopy(policy_state)
    if fault == "flag":
        state["fomcContextError"] = 0
    elif fault == "method":
        state["fomcContext"].pop("decision_verification_version")
    elif fault == "future":
        state["fomcContext"]["current"]["as_of"] = (KNOWN + timedelta(seconds=1)).isoformat()
    elif fault == "scope":
        state["product"] = "SWAP"
    elif fault == "float":
        state["fomcContext"]["current"]["events"][0]["decision"]["lower"] = 3.75
    else:
        state["fomcContext"]["current"]["events"].append(
            state["fomcContext"]["current"]["events"][0]
        )
    with pytest.raises(ValueError):
        fomc_reading(state)


def test_policy_projection_does_not_mutate_the_request_or_prior_reasons(policy_state):
    current = request(policy_state)
    current.output["reasons"].insert(0, dict(id="prior", label="Prior", text="Kept", refs=[]))
    before = current.model_dump(mode="json")
    previous = prior_request(current)
    assert previous.output["version"] == "research-reading-v26"
    assert previous.output["reasons"] == [dict(id="prior", label="Prior", text="Kept", refs=[])]
    assert "fomcContext" not in previous.inputs and "fomcPolicy" not in previous.output
    assert current.model_dump(mode="json") == before
    assert fomc_dependencies(current)["facts"] == tuple(current.output["inputIds"])


async def test_capture_preserves_prior_validation_and_appends_policy_facts(
    publisher, registered, policy_state
):
    await store_registered(publisher, registered)
    current = request(policy_state)
    base = AsyncMock(return_value=("BTC", "SPOT", KNOWN, ("old-price",), ("old-fact",)))
    result = await verify_fomc_inputs(publisher, current, KNOWN, base, tenant_id="qa")
    assert result[:4] == ("BTC", "SPOT", KNOWN, ("old-price",))
    assert result[4] == ("old-fact", *fomc_dependencies(current)["facts"])
    assert base.await_args.args[1].output["version"] == "research-reading-v26"
    assert base.await_args.kwargs == dict(tenant_id="qa")
    base.side_effect = ValueError("prior-family-invalid")
    with pytest.raises(ValueError, match="prior-family-invalid"):
        await verify_fomc_inputs(publisher, current, KNOWN, base, tenant_id="qa")


@pytest.mark.parametrize("fault", ["output", "source", "references", "reason"])
async def test_forged_policy_cannot_bypass_source_or_output_rebuild(
    publisher, registered, policy_state, fault
):
    await store_registered(publisher, registered)
    current = request(deepcopy(policy_state))
    if fault == "output":
        current.output["fomcPolicy"]["summary"] = "tampered"
    elif fault == "source":
        current.inputs["fomcContext"]["current"]["events"][0]["decision"]["source_excerpt"] = (
            "tampered"
        )
    elif fault == "references":
        current.output["inputIds"] = []
    else:
        current.output["reasons"][0]["text"] = "tampered"
    base = AsyncMock()
    with pytest.raises(ValueError):
        await verify_fomc_inputs(publisher, current, KNOWN, base)
    base.assert_not_awaited()
