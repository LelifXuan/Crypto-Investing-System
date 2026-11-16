"""Offline causal-prefix audit of a supplied verified price archive.

No source fetch, database, publication, strategy permission or performance
backtest. Logical confirmation closes are not historical publication times.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_swing import build_swing_frame, project_swing_frame
from app.services.research_swing_archive import reconstruct_verified_swings


def audit_swings(snapshot, history, *, reconstructed_at, prefix_step=120):
    if isinstance(prefix_step, bool) or not isinstance(prefix_step, int) or prefix_step < 1:
        raise ValueError("swing_audit_prefix_step_invalid")
    reconstructed = reconstruct_verified_swings(
        snapshot, history, as_of=snapshot.published_at, reconstructed_at=reconstructed_at
    )
    full = reconstructed.frame
    bars = tuple(
        b for b in history.candles if full.origin_open_ms <= b.ts_open <= full.last_open_ms
    )
    cuts = sorted(
        {min(size, len(bars)) for size in (14, 15, 17, 40, 60, 120, 180, 240, 480)}
        | set(range(prefix_step, len(bars), prefix_step))
        | {len(bars)}
    )
    failures = []
    for length in cuts:
        current = build_swing_frame(
            history.model_copy(update={"candles": bars[:length]}),
            as_of=snapshot.published_at,
            reconstructed_at=reconstructed_at,
        )
        for early, final in zip(current.layers, full.layers, strict=True):
            expected = tuple(
                a for a in final.anchors if a.confirmed_close_ms <= current.event_time_ms
            )
            if early.anchors != expected:
                failures.append({"prefix_bars": length, "degree": early.degree, "kind": "anchors"})
        if current.transitions != tuple(
            event for event in full.transitions if event.close_ms <= current.event_time_ms
        ):
            failures.append({"prefix_bars": length, "kind": "transitions"})
        if current.ambiguous_bars != tuple(
            bar
            for bar in full.ambiguous_bars
            if bar.local_confirmed_close_ms <= current.event_time_ms
        ):
            failures.append({"prefix_bars": length, "kind": "ambiguity"})
    windows = []
    anchors = {a.anchor_id: a for layer in full.layers for a in layer.anchors}
    legs = {leg.leg_id: leg for layer in full.layers for leg in layer.legs}
    for size in (60, 120, 240, 480):
        count = min(size, len(bars))
        view = project_swing_frame(
            full, first_open_ms=bars[-count].ts_open, last_open_ms=full.last_open_ms
        )
        if any(a != anchors[a.anchor_id] for a in view.anchors) or any(
            leg != legs[leg.leg_id] for leg in view.legs
        ):
            failures.append({"requested_bars": size, "kind": "projection_refitted"})
        windows.append(
            {
                "requested_bars": size,
                "available_bars": count,
                "frame_id": view.frame_id,
                "anchor_ids": [a.anchor_id for a in view.anchors],
                "leg_ids": [leg.leg_id for leg in view.legs],
            }
        )
    layers = []
    duration = full.series.duration_ms
    for layer in full.layers:
        delays = sorted(
            (a.confirmed_close_ms - (a.point.open_ms + duration)) // duration for a in layer.anchors
        )
        spans = [leg.span_bars for leg in layer.legs]
        layers.append(
            {
                "degree": layer.degree,
                "atr_multiple": str(layer.atr_multiple),
                "minimum_reversal_ratio": str(layer.minimum_reversal_ratio),
                "anchors": len(layer.anchors),
                "legs": len(layer.legs),
                "confirmation_delay_bars": {
                    "min": min(delays) if delays else None,
                    "median_observed": delays[len(delays) // 2] if delays else None,
                    "max": max(delays) if delays else None,
                },
                "leg_span_bars": {
                    "min": min(spans) if spans else None,
                    "max": max(spans) if spans else None,
                },
                "latest_anchors": [a.model_dump(mode="json") for a in layer.anchors[-6:]],
                "candidate": layer.candidate.model_dump(mode="json") if layer.candidate else None,
            }
        )
    return {
        "version": "research-swing-prefix-audit-v1",
        "mode": "offline_reconstruction_not_a_signal_or_performance_backtest",
        "knowledge_basis": full.knowledge_basis,
        "qualification": full.rules.qualification,
        "source_snapshot_id": reconstructed.source_snapshot_id,
        "source_input_hash": reconstructed.source_input_hash,
        "source_document": reconstructed.source_document,
        "source_published_at": reconstructed.source_published_at.isoformat(),
        "source_available_at": full.source_available_at.isoformat(),
        "as_of": full.as_of.isoformat(),
        "reconstructed_at": full.reconstructed_at.isoformat(),
        "publication_metadata": reconstructed.publication_metadata,
        "series": full.series.model_dump(),
        "closed_bars": full.closed_bars,
        "origin_open_ms": full.origin_open_ms,
        "event_time_ms": full.event_time_ms,
        "frame_id": full.frame_id,
        "input_chain_hash": full.input_chain_hash,
        "rules": full.rules.model_dump(mode="json"),
        "prefix_cuts": cuts,
        "prefix_comparisons": len(cuts),
        "failures": failures,
        "passed": not failures,
        "ambiguous_bars": len(full.ambiguous_bars),
        "layers": layers,
        "display_windows": windows,
        "interpretation": "ATR_strength_is_not_parentage_pattern_lifecycle_or_market_direction",
    }


def read_audit(snapshot_path, document_root, *, prefix_step=120):
    if snapshot_path.stat().st_size > 1_000_000:
        raise ValueError("snapshot_file_outside_audit_budget")
    snapshot = ResearchPriceSnapshot.model_validate_json(snapshot_path.read_bytes())
    documents = ResearchDocumentStore(document_root, max_storage_bytes=0, min_free_bytes=0)
    content = documents.get(snapshot.history_document)
    history = ResearchHistory.model_validate(
        {**json.loads(content), "received_at": snapshot.analysis.available_at}
    )
    return audit_swings(
        snapshot, history, prefix_step=prefix_step, reconstructed_at=datetime.now(timezone.utc)
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--document-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prefix-step", type=int, default=120)
    arguments = parser.parse_args(argv)
    result = read_audit(
        arguments.snapshot, arguments.document_root, prefix_step=arguments.prefix_step
    )
    with arguments.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
