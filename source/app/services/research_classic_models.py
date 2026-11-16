"""Read-only fitted-model provenance from the same immutable OHLC archive.

Display line IDs and left/right drawing endpoints are not fit anchors. Selection
is matched to the canonical projection, then the detector's actual pivot list is
bound to original Decimal highs/lows. No mutable cache or network is consulted.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.schemas.research import ResearchHistory
from app.schemas.research_classic_models import (
    ClassicFitAnchor,
    ClassicFitBasis,
    ClassicPriceStamp,
    ResearchClassicModelComparison,
    ResearchClassicModelFrame,
    basis_ids,
    boundary_equations,
    model_digest,
    rational,
)
from app.services.research_classic import classic_frame
from app.services.research_classic_model_changes import compare_classic_models
from app.services.structure.classic import build_classic_patterns_payload, detect_classic_patterns
from app.services.structure.pivots import detect_pivots_adaptive


class ClassicModelError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


def classic_model_frame(snapshot, history):
    # This call verifies source, complete history hash, bounds and close before
    # any anchor is trusted; its existing wire format remains unchanged.
    frame = classic_frame(snapshot, history)
    bars = [
        b for b in history.candles if frame.window_first_open_ms <= b.ts_open < frame.event_time_ms
    ]
    base = dict(
        classic=frame,
        history_document=snapshot.history_document,
        last_close=snapshot.analysis.close,
        samples=tuple(
            ClassicPriceStamp(
                open_ms=b.ts_open,
                ohlc_hash=model_digest([rational(v) for v in (b.open, b.high, b.low, b.close)]),
            )
            for b in bars
        ),
    )
    if frame.status != "ready":
        return ResearchClassicModelFrame(**base, status="frame_unavailable")
    candles = [
        SimpleNamespace(
            ts_open=datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=b.ts_open),
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
        )
        for b in bars
    ]
    pivots = detect_pivots_adaptive(candles, timeframe=frame.series.timeframe)
    candidates = detect_classic_patterns(candles, pivots, max_candidates=4)
    selected = build_classic_patterns_payload(
        frame.series.key, frame.series.timeframe, candles, candidates
    )["primary"]
    matches = [
        candidate
        for candidate in candidates
        if build_classic_patterns_payload(
            frame.series.key, frame.series.timeframe, candles, [candidate]
        )["primary"]
        == selected
    ]
    if selected is None or len(matches) != 1:
        return ResearchClassicModelFrame(**base, status="no_unique_fit")
    selected_lines = {line["role"]: line for line in selected["lines"]}
    for boundary in frame.primary.lines:
        line = selected_lines.get(boundary.role + "_boundary")
        if line is None or len(line["points"]) != 2:
            return ResearchClassicModelFrame(**base, status="no_unique_fit")
        for point, expected in zip(line["points"], boundary.points, strict=True):
            observed_at = datetime.fromisoformat(point["time"].replace("Z", "+00:00"))
            expected_at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
                milliseconds=expected.open_ms
            )
            if observed_at != expected_at or rational(point["price"]) != rational(expected.price):
                return ResearchClassicModelFrame(**base, status="no_unique_fit")
    if (
        selected["source_pattern_type"] != frame.primary.pattern
        or selected["status"] != frame.primary.phase
    ):
        return ResearchClassicModelFrame(**base, status="no_unique_fit")
    anchors = []
    for pivot in matches[0].get("points", []):
        if (
            type(pivot.index) is not int
            or not 0 <= pivot.index < len(bars)
            or pivot.kind not in {"high", "low"}
            or pivot.ts != candles[pivot.index].ts_open
            or pivot.price != float(getattr(bars[pivot.index], pivot.kind))
        ):
            return ResearchClassicModelFrame(**base, status="unsupported_anchor")
        anchors.append(
            ClassicFitAnchor(
                open_ms=bars[pivot.index].ts_open,
                kind=pivot.kind,
                price=getattr(bars[pivot.index], pivot.kind),
            )
        )
    keys = [(p.open_ms, p.kind) for p in anchors]
    if (
        len(set(keys)) != len(keys)
        or min(sum(p.kind == s for p in anchors) for s in ("high", "low")) < 2
    ):
        return ResearchClassicModelFrame(**base, status="unsupported_anchor")
    anchors = tuple(sorted(anchors, key=lambda p: (p.open_ms, p.kind)))
    equations = boundary_equations(frame, anchors)
    family = (
        "rectangle" if frame.primary.pattern.startswith("rectangle_") else frame.primary.pattern
    )
    identity, fit = basis_ids(frame, family, anchors, equations)
    return ResearchClassicModelFrame(
        **base,
        status="ready",
        basis=ClassicFitBasis(
            family=family,
            anchors=anchors,
            equations=equations,
            model_id=identity,
            fit_id=fit,
        ),
    )


class ResearchClassicModelService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def read(
        self,
        *,
        asset,
        product,
        timeframe,
        snapshot_id,
        as_of,
        previous_snapshot_id=None,
        previous_as_of=None,
    ):
        try:
            as_of = ResearchHistory.aware_utc(as_of)
            previous_as_of = (
                ResearchHistory.aware_utc(previous_as_of) if previous_as_of is not None else None
            )
        except ValueError as exc:
            raise ClassicModelError("research_classic_model_aware_cutoff_required") from exc
        if as_of > self.clock():
            raise ClassicModelError("research_classic_model_future_cutoff")
        if previous_as_of is not None and previous_snapshot_id is None:
            raise ClassicModelError("research_classic_model_previous_id_required")

        async def read_frame(identity, cutoff):
            snapshot = await self.publications.snapshot(identity, as_of=cutoff)
            if snapshot is None:
                raise ClassicModelError("research_classic_model_snapshot_not_known", 404)
            series = snapshot.analysis.series
            if (series.asset, series.product, series.timeframe) != (asset, product, timeframe):
                raise ClassicModelError("research_classic_model_scope_mismatch")
            try:
                history = await self.publications.history(snapshot)
                return await asyncio.to_thread(classic_model_frame, snapshot, history)
            except (ValueError, TypeError, OSError) as exc:
                raise ClassicModelError("research_classic_model_archive_unreadable", 503) from exc

        current = await read_frame(snapshot_id, as_of)
        previous = None
        if previous_snapshot_id:
            close = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
                milliseconds=current.classic.event_time_ms
            )
            previous_as_of = (
                ResearchHistory.aware_utc(previous_as_of)
                if previous_as_of is not None
                else close - timedelta(milliseconds=1)
            )
            if previous_as_of > as_of:
                raise ClassicModelError("research_classic_model_previous_cutoff_invalid")
            previous = await read_frame(previous_snapshot_id, previous_as_of)
        return ResearchClassicModelComparison(
            as_of=as_of,
            previous_as_of=previous_as_of,
            current=current,
            previous=previous,
            change=compare_classic_models(previous, current),
        )
