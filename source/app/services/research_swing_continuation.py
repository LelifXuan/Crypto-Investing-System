"""Resume verified overlapping windows without refitting the fixed input origin."""

from datetime import datetime

from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.schemas.research import ResearchCandle, ResearchHistory
from app.schemas.research_swing_checkpoint import SwingAdvanceResult, SwingRestartState
from app.services.research_swing import CausalSwingEngine, _bar_payload, _digest, _milliseconds


class SwingContinuationError(ValueError):
    """Caller retains its old checkpoint; a failed continuation is never a vote."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def save_swing_checkpoint(store: SwingCheckpointStore, checkpoint: SwingRestartState) -> str:
    """Validate domain state before storage can admit even an immutable leaf."""
    engine = CausalSwingEngine.restore(checkpoint)
    context = checkpoint.context
    validated = engine.checkpoint(
        source_url=context.source_url,
        source_available_at=context.source_available_at,
        as_of=context.as_of,
        reconstructed_at=context.reconstructed_at,
    )
    return store.put(validated)


def load_swing_checkpoint(store: SwingCheckpointStore, identity: str) -> SwingRestartState:
    """A byte/hash-valid checkpoint is not inference-ready until domain checks pass."""
    checkpoint = store.get(identity)
    CausalSwingEngine.restore(checkpoint)
    return checkpoint


def advance_swing_checkpoint(
    checkpoint: SwingRestartState,
    history: ResearchHistory,
    *,
    as_of: datetime,
    reconstructed_at: datetime,
) -> SwingAdvanceResult:
    """Pure copy-on-advance, with full overlap verification and no publication.

    A nonempty overlap, including the previous last closed bar, is mandatory.
    Earlier-source corrections require a separate lineage; this function never
    merges a revised overlap into already confirmed evidence. Known source
    availability is a retrieval clock, not a fabricated per-bar publication.
    """
    history = ResearchHistory.model_validate(history.model_dump())
    as_of = ResearchHistory.aware_utc(as_of)
    reconstructed_at = ResearchHistory.aware_utc(reconstructed_at)
    context = checkpoint.context
    if history.series != context.series or history.source_url != context.source_url:
        raise SwingContinuationError("swing_continuation_source_mismatch")
    if (
        not context.source_available_at <= history.received_at <= as_of <= reconstructed_at
        or as_of < context.as_of
        or reconstructed_at < context.reconstructed_at
    ):
        raise SwingContinuationError("swing_continuation_clock_invalid")
    duration = history.series.duration_ms
    bars = []
    forming = False
    for original in history.candles:
        bar = ResearchCandle.model_validate(dict(original))
        if not bar.closed:
            forming = True
            continue
        if forming:
            raise SwingContinuationError("swing_continuation_unfinished_interior")
        if bar.ts_open + duration > min(_milliseconds(as_of), _milliseconds(history.received_at)):
            raise SwingContinuationError("swing_continuation_future_closed_bar")
        if bars and bar.ts_open != bars[-1].ts_open + duration:
            raise SwingContinuationError("swing_continuation_history_gapped")
        bars.append(bar)
    if not bars:
        raise SwingContinuationError("swing_continuation_no_closed_bars")
    if bars[0].ts_open < context.origin_open_ms:
        raise SwingContinuationError("swing_continuation_precedes_origin")
    if bars[-1].ts_open < context.last_open_ms:
        raise SwingContinuationError("swing_continuation_stale_source_window")
    overlap = [bar for bar in bars if bar.ts_open <= context.last_open_ms]
    if not overlap:
        raise SwingContinuationError("swing_continuation_overlap_missing")
    # Restore verifies the persisted state on an independent instance. Any late
    # bad input or append failure leaves the caller's immutable checkpoint intact.
    engine = CausalSwingEngine.restore(checkpoint)
    for bar in overlap:
        index = (bar.ts_open - context.origin_open_ms) // duration
        if _digest(_bar_payload(bar)) != checkpoint.bar_hashes[index]:
            raise SwingContinuationError("swing_continuation_history_revised")
    new = [bar for bar in bars if bar.ts_open > context.last_open_ms]
    for bar in new:
        engine.append(bar)
    result = engine.checkpoint(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=as_of,
        reconstructed_at=reconstructed_at,
    )
    return SwingAdvanceResult(
        status="advanced" if new else "unchanged",
        previous_frame_id=context.frame_id,
        overlap_bars=len(overlap),
        appended_bars=len(new),
        checkpoint=result,
    )
