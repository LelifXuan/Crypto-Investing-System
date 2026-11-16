"""Offline coverage audit of explicit frozen OHLC inputs; never a trade signal.

Compare bounded detection windows without changing the archived v11 projection,
publishing a snapshot, fetching a source, or opening the application database.
The supplied publication metadata is reported, not independently authenticated.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_classic import _supported, classic_frame
from app.services.research_technical import trend_systems
from app.services.structure.classic import build_classic_patterns_payload, detect_classic_patterns
from app.services.structure.pivots import detect_pivots_adaptive

WINDOWS = (60, 120, 180, 240, 480)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def audit_structure(snapshot: ResearchPriceSnapshot, history: ResearchHistory) -> dict:
    """Verify the complete input before comparing independent detector windows."""
    legacy = classic_frame(snapshot, history)
    analysis = snapshot.analysis
    bars = [
        b for b in history.candles if analysis.first_open_ms <= b.ts_open <= analysis.last_open_ms
    ]
    windows = []
    for length in WINDOWS:
        selected = bars[-length:]
        item = {
            "requested_bars": length,
            "available_bars": len(selected),
            "status": "inspected",
            "models": [],
            "excluded": [],
        }
        windows.append(item)
        if legacy.status in {"unsupported_profile", "history_gapped"}:
            item["status"] = legacy.status
            continue
        if len(selected) < 40:
            item["status"] = "insufficient_history"
            continue
        if not all(_supported(v) for b in selected for v in (b.open, b.high, b.low, b.close)):
            item["status"] = "unsupported_precision"
            continue
        candles = [
            SimpleNamespace(
                ts_open=EPOCH + timedelta(milliseconds=b.ts_open),
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
            )
            for b in selected
        ]
        pivots = detect_pivots_adaptive(candles, timeframe=analysis.series.timeframe)
        candidates = detect_classic_patterns(
            candles, pivots, max_candidates=32, multiscale_channels=True
        )
        item["pivot_count"] = len(pivots)
        item["candidate_count"] = len(candidates)
        for candidate in candidates:
            # Project each candidate separately, avoiding the page's global top-N
            # display cap. The existing quality gate is still mandatory.
            payload = build_classic_patterns_payload(
                analysis.series.key, analysis.series.timeframe, candles, [candidate]
            )
            model = payload["primary"] or next(iter(payload["candidates"]), None)
            if model is None or not model["renderable"]:
                item["excluded"].append(
                    {
                        "pattern": candidate["pattern_type"],
                        "reason": model["hidden_reason"]
                        if model
                        else "no_supported_region_geometry",
                    }
                )
                continue
            boundary = next(
                (line for line in model["lines"] if line["role"] == "upper_boundary"), None
            )
            first = last = None
            if boundary and len(boundary["points"]) == 2:
                first, last = [
                    datetime.fromisoformat(p["time"].replace("Z", "+00:00"))
                    for p in boundary["points"]
                ]
            closes_at = last + timedelta(milliseconds=analysis.series.duration_ms) if last else None
            item["models"].append(
                {
                    "pattern": model["source_pattern_type"],
                    "label": model["display_name"],
                    "phase": model["status"],
                    "direction_bias": model["direction_bias"],
                    "fit_span_bars": (last - first)
                    // timedelta(milliseconds=analysis.series.duration_ms)
                    + 1
                    if first and last
                    else None,
                    "geometry_reaches_source_close": closes_at
                    == EPOCH + timedelta(milliseconds=analysis.event_time_ms),
                    "lines": model["lines"],
                    "quality_gate": model["quality_gate"],
                }
            )
    return {
        "version": "research-structure-coverage-audit-v1",
        "mode": "offline_input_comparison_not_a_trade_or_performance_backtest",
        "publication_metadata": "supplied_snapshot_not_independently_authenticated",
        "snapshot_id": snapshot.snapshot_id,
        "input_hash": analysis.input_hash,
        "series": analysis.series.model_dump(),
        "event_time_ms": analysis.event_time_ms,
        "available_at": analysis.available_at.isoformat(),
        "published_at": snapshot.published_at.isoformat(),
        "closed_bars": len(bars),
        "trend_systems": trend_systems(analysis).model_dump(mode="json"),
        "legacy": legacy.model_dump(mode="json"),
        "windows": windows,
        "interpretation": "drawing_span_is_not_pattern_lifecycle_or_execution_permission",
    }


def read_audit(snapshot_path: Path, document_root: Path) -> dict:
    if snapshot_path.stat().st_size > 1_000_000:
        raise ValueError("snapshot_file_outside_audit_budget")
    snapshot = ResearchPriceSnapshot.model_validate_json(snapshot_path.read_bytes())
    store = ResearchDocumentStore(document_root, max_storage_bytes=0, min_free_bytes=0)
    content = store.get(snapshot.history_document)
    history = ResearchHistory.model_validate(
        {**json.loads(content), "received_at": snapshot.analysis.available_at}
    )
    return audit_structure(snapshot, history)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--document-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = read_audit(args.snapshot, args.document_root)
    # Never overwrite an existing source or prior evidence report.
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
