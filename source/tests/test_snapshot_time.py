"""Snapshot clock truth and missing-age semantics across browser time zones."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = (ROOT / "app/static/core/freshness.js").as_uri()


def evaluate(expression, zone="UTC"):
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            f"import * as t from {json.dumps(MODULE)}; console.log(JSON.stringify({expression}));",
        ],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
        env={**os.environ, "TZ": zone},
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("zone", ["UTC", "Asia/Shanghai", "America/New_York"])
def test_snapshot_clock_is_the_same_utc_instant_in_every_viewer_timezone(zone):
    output = evaluate(
        "[t.formatSnapshotTime('2026-10-29T19:28:04.123456Z'),"
        "t.formatSnapshotTime('2026-10-30T03:28:04+08:00'),"
        "t.formatSnapshotTime(new Date('2026-10-29T19:28:04Z'))]",
        zone,
    )
    assert output == ["2026-10-29 19:28 UTC"] * 3


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        "",
        " ",
        "2026-10-29",
        "2026-10-29T19:28:04",
        "2026-02-30T00:00:00Z",
        "2026-13-01T00:00:00Z",
        "2026-10-29T24:00:00Z",
        "2026-10-29T19:60:00Z",
        "2026-10-29T19:28:60Z",
        "not-a-time",
        {},
        1.25,
    ],
)
def test_missing_date_only_naive_or_impossible_clocks_do_not_get_a_utc_instant(value):
    payload = json.dumps(value)
    assert evaluate(
        f"[t.formatSnapshotTime({payload}),t.ageSecondsFrom({payload}),t.snapshotFreshnessDetail({payload})]"
    ) == ["—", None, "尚未更新"]


def test_epoch_zero_and_real_zero_age_are_valid_and_missing_age_is_not_zero():
    assert evaluate("t.formatSnapshotTime(0)") == "1970-01-01 00:00 UTC"
    assert evaluate("[t.formatAge(0),t.freshnessState(0),t.freshnessState('0')]") == [
        "0 秒前",
        "fresh",
        "fresh",
    ]
    assert (
        evaluate(
            "[null,undefined,'',false,true,NaN,Infinity,-1].map(v=>[t.formatAge(v),t.freshnessState(v)])"
        )
        == [["", "missing"]] * 8
    )


def test_ttl_boundaries_and_existing_explicit_source_states_keep_their_meaning():
    assert evaluate("[0,60,1800,1801,86400,86401].map(v=>t.freshnessState(v))") == [
        "fresh",
        "fresh",
        "fresh",
        "cached",
        "cached",
        "expired",
    ]
    assert evaluate(
        "['fresh','cached','expired','error','missing'].map(state=>t.freshnessLabel({state,ageSeconds:null}))"
    ) == ["实时", "缓存数据", "旧快照", "数据源暂不可用，使用缓存", "尚未更新"]


def test_relative_age_has_no_timezone_suffix_and_future_clock_is_not_realtime():
    output = evaluate(
        "(()=>{Date.now=()=>Date.parse('2026-10-29T20:00:00Z');"
        "return [t.snapshotFreshnessDetail('2026-10-29T19:50:00Z'),"
        "t.snapshotFreshnessDetail('2026-10-29T20:00:01Z'),"
        "t.formatSnapshotTime('2026-10-29T20:00:01Z')];})()"
    )
    assert output == ["10 分钟前更新", "尚未更新", "2026-10-29 20:00 UTC"]
