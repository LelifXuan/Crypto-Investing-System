"""RSI uses Wilder smoothing without inventing a value for a zero/zero ratio."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_analysis_evidence_read import evidence_db as evidence_db

from app.api.v1.endpoints.gold import _compute_rsi
from app.db.models.market import IndicatorDefinition, IndicatorObservation
from app.quant.indicators import RSI_FORMULA_VERSION, rsi_wilder_series
from app.repositories.market_repository import MarketRepository
from app.services import computed_dataset_cache as cache_module
from app.services.gold_dca_dip import Candle, _rsi, build_indicator_snapshot
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.indicators import IndicatorService


def test_rsi_flat_up_down_and_wilder_history_are_mathematical():
    flat = [Decimal("100")] * 30
    assert rsi_wilder_series(flat, 14).series == [None] * len(flat)
    assert IndicatorService(None).rsi(flat, 14) is None
    assert IndicatorMonitoringService._rsi(flat, 14) is None
    assert IndicatorMonitoringService._technical_state("rsi_14", None) == "unavailable"
    assert rsi_wilder_series([Decimal(100 + i) for i in range(30)], 14).current_value == 100
    assert rsi_wilder_series([Decimal(100 - i) for i in range(30)], 14).current_value == 0
    # Wilder smoothing retains earlier movement even when recent closes are flat.
    assert (
        rsi_wilder_series([Decimal(100), Decimal(101)] + [Decimal(101)] * 30, 14).current_value
        == 100
    )
    assert rsi_wilder_series([Decimal(100)] * 15 + [Decimal(101)], 14).series[-2:] == [
        None,
        Decimal(100),
    ]


def test_gold_consumers_agree_and_preserve_a_real_zero():
    closes = [100 + (i % 2) for i in range(15)] + [110]
    expected = float(rsi_wilder_series(closes, 14).current_value)
    assert _compute_rsi(closes, 14) == pytest.approx(expected)
    assert _rsi(closes, 14) == pytest.approx(expected)
    assert _compute_rsi([100.0] * 30, 14) is None
    assert _rsi([100.0] * 30, 14) is None
    start = datetime(2024, 1, 1, tzinfo=UTC)
    candles = [
        Candle(
            start + timedelta(days=i), float(100 + i), float(101 + i), float(99 + i), float(100 + i)
        )
        for i in range(25)
    ]
    snapshot = build_indicator_snapshot(candles, {"rsi_14": 0})
    assert snapshot is not None and snapshot.rsi_14 == 0


def test_gold_chart_uses_the_same_wilder_formula_and_preserves_missing_values():
    root = Path(__file__).resolve().parents[1]
    module = (root / "app/static/pages/analysisMaturity.js").as_uri()
    source = root / "app/static/pages/gold_v5.js"
    script = """import fs from 'node:fs';
import assert from 'node:assert/strict';
import {referenceRsi} from MODULE;
const source=fs.readFileSync(process.argv[1],'utf8');
const start=source.indexOf('function rsiSeries(');
const end=source.indexOf('function bollingerPctB(',start);
assert.ok(start>=0 && end>start);
const rsi=new Function('referenceRsi',source.slice(start,end)+';return rsiSeries;')(referenceRsi);
const rows=values=>values.map(close=>({close:String(close)}));
assert.ok(rsi(rows(Array(30).fill(100)),14).every(value=>value===null));
assert.equal(rsi(rows(Array.from({length:30},(_,i)=>100+i)),14).at(-1),100);
assert.equal(rsi(rows(Array.from({length:30},(_,i)=>100-i)),14).at(-1),0);
const mixed=Array.from({length:15},(_,i)=>100+i%2).concat([110]);
assert.ok(Math.abs(rsi(rows(mixed),14).at(-1)-100*16.5/23)<1e-10);
const incomplete=rows(mixed); delete incomplete[2].close;
assert.ok(rsi(incomplete,14).every(value=>value===null));
""".replace("MODULE", json.dumps(module))
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(source)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_core_cache_rebuilds_legacy_unversioned_rsi():
    count = 40
    old = {
        "_currency_codec": cache_module.CURRENCY_SERIES_CODEC,
        "rsi_14": [100] * count,
    }
    old.update({name: ["1"] * count for name in cache_module.CURRENCY_SERIES_FIELDS["core"]})
    repository = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(
            return_value=SimpleNamespace(payload_json=old, cache_state="fresh")
        ),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    start = datetime(2024, 1, 1, tzinfo=UTC)
    rows = [
        {
            "ts_open": start + timedelta(hours=i),
            "high": Decimal(101),
            "low": Decimal(99),
            "close": Decimal(100),
            "volume": Decimal(1),
        }
        for i in range(count)
    ]
    result = await cache_module.ComputedDatasetCacheService(
        repository
    ).get_or_build_indicator_series(
        instrument_id="rsi-test",
        timeframe="1h",
        candles=rows,
        indicator_group="core",
        persist_cache=False,
    )
    assert RSI_FORMULA_VERSION in repository.get_computed_dataset_cache.call_args.args[0]
    assert result["_rsi_formula"] == RSI_FORMULA_VERSION
    assert result["rsi_14"] == [None] * count


@pytest.mark.asyncio
async def test_rsi_observation_preserves_old_fact_and_appends_versioned_revision(
    evidence_db, monkeypatch
):
    async with evidence_db.writer_session() as session:
        definition = IndicatorDefinition(
            indicator_key="rsi_14",
            display_name="RSI",
            category="technical",
            family="momentum",
            source_provider="gateio",
            source_kind="candles",
            calc_engine="python",
        )
        session.add(definition)
        await session.flush()
        repo = MarketRepository(session)
        service = IndicatorMonitoringService(repo)
        start = datetime(2024, 1, 1, tzinfo=UTC)
        rows = [
            SimpleNamespace(
                ts_open=start + timedelta(hours=4 * i),
                open=Decimal(100),
                high=Decimal(101),
                low=Decimal(99),
                close=Decimal(100),
                volume=Decimal(1),
            )
            for i in range(40)
        ]
        policy = SimpleNamespace(instrument_id="eth-usdt-perp", timeframe="4h")
        monkeypatch.setattr(service, "_cached_candles", AsyncMock(return_value=rows))
        old = await service._persist_observation(
            definition=definition,
            run_id="legacy",
            instrument_id=policy.instrument_id,
            timeframe="4h",
            observation_ts=rows[-1].ts_open,
            value_num=Decimal(100),
            value_json={"legacy": True},
            signal_state="overbought",
            source_provider="gateio",
            source_ref="candles",
            source_granularity="4h",
        )
        current = (await service._sync_technical_definition(definition, policy, "new"))[0]
        assert current.observation_id != old.observation_id
        assert old.value_num == 100 and old.value_json == {"legacy": True}
        assert current.value_num is None and current.signal_state == "unavailable"
        assert current.value_json["formula_version"] == RSI_FORMULA_VERSION
        assert current.value_json["availability"] == "unavailable"
        assert len(current.value_json["input_hash"]) == 64
        assert (await service._sync_technical_definition(definition, policy, "repeat"))[
            0
        ].observation_id == current.observation_id
        assert (
            await repo.latest_observation(
                "rsi_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        ).observation_id == current.observation_id

        repo.list_candles = AsyncMock(return_value=rows)
        api_rows = await IndicatorService(repo).calculate_all(
            instrument_id=policy.instrument_id,
            timeframe="4h",
            source_preference="local",
            **IndicatorService.default_parameters(),
        )
        api_rsi = next(row for row in api_rows if row.indicator_name == "RSI")
        assert api_rsi.value_json["value"] is None
        assert api_rsi.value_json["formula_version"] == RSI_FORMULA_VERSION
        assert len(api_rsi.value_json["input_hash"]) == 64

        rows[-1].close = Decimal(101)
        revised = (await service._sync_technical_definition(definition, policy, "revised"))[0]
        assert revised.observation_id not in {old.observation_id, current.observation_id}
        assert revised.value_num == 100
        assert (
            await repo.latest_observation(
                "rsi_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        ).observation_id == revised.observation_id
        assert len((await session.scalars(select(IndicatorObservation))).all()) == 3
