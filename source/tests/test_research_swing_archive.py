"""Explicit archive boundary preserves old frozen geometry and source clocks."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_classic import shape_projection

from app.services.research_classic import classic_frame
from app.services.research_swing_archive import reconstruct_verified_swings


def test_archive_reconstruction_binds_full_source_without_changing_legacy():
    snapshot, history = shape_projection("channel", length=240)
    original = deepcopy((snapshot, history))
    legacy = classic_frame(snapshot, history)
    reconstructed_at = snapshot.published_at + timedelta(days=1)
    result = reconstruct_verified_swings(
        snapshot, history, as_of=snapshot.published_at, reconstructed_at=reconstructed_at
    )
    assert result.source_snapshot_id == snapshot.snapshot_id
    assert result.source_input_hash == snapshot.analysis.input_hash
    assert result.source_document == snapshot.history_document
    assert result.frame.closed_bars == 240
    assert result.frame.origin_open_ms == history.candles[0].ts_open
    assert result.frame.source_available_at == snapshot.analysis.available_at
    assert result.source_published_at == snapshot.published_at
    assert result.frame.as_of == snapshot.published_at
    assert result.frame.reconstructed_at == reconstructed_at
    assert result.publication_metadata == "supplied_snapshot_not_independently_authenticated"
    assert (snapshot, history) == original
    assert classic_frame(snapshot, history) == legacy


@pytest.mark.parametrize("mutation", ["high", "clock", "source", "market", "available"])
def test_bad_source_identity_cannot_be_reconstructed(mutation):
    snapshot, history = shape_projection("channel", length=240)
    if mutation == "high":
        changed = history.candles[0].model_copy(
            update={"high": history.candles[0].high + Decimal("0.1")}
        )
        history = history.model_copy(update={"candles": (changed, *history.candles[1:])})
    elif mutation == "clock":
        history = history.model_copy(update={"candles": history.candles[1:]})
    elif mutation == "source":
        history = history.model_copy(update={"source_url": "https://example.invalid/other"})
    elif mutation == "market":
        history = history.model_copy(
            update={"series": history.series.model_copy(update={"product": "SWAP"})}
        )
    else:
        history = history.model_copy(
            update={"received_at": history.received_at + timedelta(milliseconds=1)}
        )
    with pytest.raises(ValueError, match="swing_archive_identity_invalid"):
        reconstruct_verified_swings(
            snapshot, history, as_of=snapshot.published_at, reconstructed_at=snapshot.published_at
        )


def test_publication_not_yet_known_cannot_be_used_for_past_reconstruction():
    snapshot, history = shape_projection("channel", length=240)
    with pytest.raises(ValueError):
        reconstruct_verified_swings(
            snapshot,
            history,
            as_of=snapshot.published_at - timedelta(milliseconds=1),
            reconstructed_at=snapshot.published_at,
        )
