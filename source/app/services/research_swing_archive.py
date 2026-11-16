"""Verify an explicit immutable price input before offline swing reconstruction."""

from datetime import datetime

from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_swing import VerifiedSwingReconstruction
from app.services.research_swing import _digest, build_swing_frame


def verified_swing_history(
    snapshot: ResearchPriceSnapshot,
    history: ResearchHistory,
    *,
    as_of: datetime,
) -> tuple[ResearchPriceSnapshot, ResearchHistory]:
    """Verify the price identity without fitting or rebuilding swing evidence.

    Document hashing is the document store's responsibility. This boundary also
    verifies the price analysis input hash and exact calculation segment, so a
    valid document from another source/window cannot be silently substituted.
    """
    snapshot = ResearchPriceSnapshot.model_validate(snapshot.model_dump())
    history = ResearchHistory.model_validate(history.model_dump())
    as_of = ResearchHistory.aware_utc(as_of)
    analysis = snapshot.analysis
    bars = tuple(
        b for b in history.candles if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms
    )
    if (
        history.series != analysis.series
        or history.source_url != analysis.source_url
        or history.received_at != analysis.available_at
        or snapshot.published_at > as_of
        or not bars
        or len(bars) != analysis.closed_bars
        or bars[0].ts_open != analysis.first_open_ms
        or bars[-1].ts_open != analysis.last_open_ms
        or bars[-1].close != analysis.close
        or _digest(
            {
                "series": history.series.model_dump(),
                "formula_version": analysis.formula_version,
                "candles": [bar.model_dump(mode="json") for bar in bars],
            }
        )
        != analysis.input_hash
    ):
        raise ValueError("swing_archive_identity_invalid")
    if analysis.gaps or analysis.quality != "closed_candles":
        raise ValueError("swing_archive_history_gapped")
    return snapshot, history.model_copy(update={"candles": bars})


def reconstruct_verified_swings(
    snapshot: ResearchPriceSnapshot,
    history: ResearchHistory,
    *,
    as_of: datetime,
    reconstructed_at: datetime,
) -> VerifiedSwingReconstruction:
    snapshot, history = verified_swing_history(snapshot, history, as_of=as_of)
    analysis = snapshot.analysis
    frame = build_swing_frame(history, as_of=as_of, reconstructed_at=reconstructed_at)
    return VerifiedSwingReconstruction(
        source_snapshot_id=snapshot.snapshot_id,
        source_input_hash=analysis.input_hash,
        source_document=snapshot.history_document,
        source_published_at=snapshot.published_at,
        frame=frame,
    )
