"""Synthetic current-version page payload; not a producer acceptance proof."""

from datetime import UTC, datetime
from uuid import uuid4

from app.quant.directional import DMI_FORMULA_VERSION
from app.services.analysis_reference_contract import input_metadata
from app.services.closed_candles import (
    REFERENCE_INPUT_CONTRACT,
    REFERENCE_NUMERIC_CODEC,
    input_hash,
    output_hash,
    select_closed_window,
    series_hash,
)
from app.services.computed_dataset_cache import ComputedDatasetCacheService


def closed_reference_payload(rows, instrument_id="eth-usdt-perp", timeframe="4h", *, as_of=None):
    as_of = as_of or datetime.now(UTC)
    window = select_closed_window(rows, timeframe, as_of=as_of)
    service = ComputedDatasetCacheService(None)
    digest = input_hash(instrument_id, timeframe, window.candles)
    groups = []
    for group in ("core", "secondary"):
        values = service._build_closed_indicator_series(window.candles, group)
        values.update(
            _input_contract=REFERENCE_INPUT_CONTRACT,
            _input_hash=digest,
            _numeric_codec=REFERENCE_NUMERIC_CODEC,
        )
        values["_values_hash"] = series_hash(values)
        groups.append(values)
    return {
        "candles": [c.model_dump(mode="json") for c in window.candles],
        "core_indicator_series": groups[0],
        "secondary_indicator_series": groups[1],
        "indicator_formula_version": DMI_FORMULA_VERSION,
        "_closed_input": input_metadata(
            instrument_id, timeframe, window, as_of=as_of, requested=len(rows)
        ),
        "_series_hash": output_hash(*groups),
        "publication_id": "analysis:" + uuid4().hex,
        "final_decision": {},
    }
