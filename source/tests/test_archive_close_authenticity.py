"""归档输入到主图的收盘真实性（2026-11-21 Codex 复核 T03/T02 首项）。

## Codex 的反例

> 旧库 BTC 11/19 日线 03:04 UTC 入库的 62638.7 经裁剪实例画成「最新收盘 62639」，
> 工作区行情已退至 11/18。11/19 已核验收盘为 61958.4。

## 根因

我上一轮只在**工作区主图**那条路径（``closed_rows_for_workspace``）过滤了盘中半根，
但结构与分析走的是另一条链：``MarketDataBundleService`` / ``SnapshotService`` /
``AnalysisBundleService`` 都直接 ``list_candles``，只按 ``ts_open`` 取最新，于是
同一根在结构图、分析图、及其回退窗口里仍然是 62638.7。

## 修复

把「可核验的已收盘事实」下沉为仓储层的唯一判定 ``candle_is_verified_close``，并让
所有面向页面的读路径都传 ``verified_only=True``：

- ``list_candles`` / ``list_candles_filtered``（仓储，两条读取原语）
- ``MarketDataBundleService``（行情 bundle：3 处读库 + 1 处同源补齐）
- ``StructureSnapshotService._load_candles``
- ``AnalysisBundleService``（本地窗口 + 快照窗口不得领先可核验窗口）

缓存命中也校验身份：``computed_dataset_cache`` 的 ``source_data_ts`` / 根数与**当前**
可核验窗口不一致时丢弃重算——否则旧缓存会把错误收盘一直发下去。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.repositories.market_repository import candle_is_verified_close

ROOT = Path(__file__).resolve().parents[1]
REPO = (ROOT / "app/repositories/market_repository.py").read_text(encoding="utf-8")
BUNDLE = (ROOT / "app/services/market_data_bundle.py").read_text(encoding="utf-8")
STRUCTURE = (ROOT / "app/services/structure/snapshot_service.py").read_text(encoding="utf-8")
ANALYSIS = (ROOT / "app/services/analysis_bundle.py").read_text(encoding="utf-8")

NOW = datetime(2026, 11, 21, 0, tzinfo=UTC)


def _row(opened: datetime, created: datetime, confirmed: datetime | None = None):
    return candle_is_verified_close(
        timeframe="1d",
        ts_open=opened,
        created_at=created,
        closed_confirmed_at=confirmed,
        now=NOW,
    )


# ---------------------------------------------------------------------------
# 判定本身
# ---------------------------------------------------------------------------


def test_provisional_half_bar_is_rejected():
    """旧库 11/19：03:04 入库、当天 00:00 开盘 → 收盘价从未成立。"""
    opened = datetime(2026, 11, 19, tzinfo=UTC)
    assert _row(opened, opened + timedelta(hours=3, minutes=4)) is False


def test_post_close_ingest_is_accepted():
    """11/18：次日 03:04 入库 → 已是收盘后的事实。"""
    opened = datetime(2026, 11, 18, tzinfo=UTC)
    assert _row(opened, opened + timedelta(days=1, hours=3)) is True


def test_post_close_confirmation_rescues_same_value_bar():
    """值未变但收盘后确认过：仍是可核验事实。"""
    opened = datetime(2026, 11, 19, tzinfo=UTC)
    assert (
        _row(
            opened,
            opened + timedelta(hours=3),
            opened + timedelta(days=1, hours=2),
        )
        is True
    )


def test_missing_audit_columns_are_not_treated_as_verified():
    """两个审计时钟都缺失：仓储层无法证明，按不可核验处理。"""
    opened = datetime(2026, 11, 19, tzinfo=UTC)
    assert _row(opened, None) is False


def test_unknown_timeframe_is_not_guessed():
    opened = datetime(2026, 11, 19, tzinfo=UTC)
    assert (
        candle_is_verified_close(
            timeframe="3m",  # 未登记的周期
            ts_open=opened,
            created_at=opened + timedelta(days=2),
            closed_confirmed_at=None,
            now=NOW,
        )
        is False
    )


# ---------------------------------------------------------------------------
# 所有面向页面的读路径都必须走该判定
# ---------------------------------------------------------------------------


def test_repository_reads_expose_verified_only():
    assert "verified_only: bool = False" in REPO
    # 两条读取原语都要实现，且共用同一判定
    assert REPO.count("candle_is_verified_close(") >= 2
    assert "def candle_is_verified_close(" in REPO


@pytest.mark.parametrize("label", ["market_data_bundle", "structure_snapshot", "analysis_bundle"])
def test_page_facing_paths_request_verified_rows(label: str):
    """结构/分析/回退都必须显式要求可核验行，不能只依赖 ts_open。"""
    modules = {
        "market_data_bundle": BUNDLE,
        "structure_snapshot": STRUCTURE,
        "analysis_bundle": ANALYSIS,
    }
    assert modules[label].count("verified_only=True") >= 1, f"{label} 未要求可核验行"


def test_market_bundle_covers_all_read_primitive_calls():
    """bundle 里每一处读库都要带该开关（含同源补齐的 filtered 变体）。"""
    import re

    calls = re.findall(r"repository\.list_candles(?:_filtered)?\(", BUNDLE)
    guarded = BUNDLE.count("verified_only=True")
    assert len(calls) == guarded, f"{len(calls)} 处读库，仅 {guarded} 处加开关"


def test_bundle_cache_hit_is_validated_against_verified_window():
    """缓存命中也必须核窗口身份，否则旧缓存会一直发错误收盘。"""
    # 零 I/O 校验：payload 自带 verified_max_ts，命中时与 source_max_ts 比对；
    # 缺失（旧格式）即视为无法判断并重算。不能在命中路径再读库——那会破坏
    # "缓存命中零查询"的既有契约（test_market_bundle_acquisition 钉住）。
    assert "market_bundle_cache_window_unverified" in BUNDLE
    assert 'payload.get("verified_max_ts", sentinel)' in BUNDLE
    assert "cached_verified != cached_max" in BUNDLE
    assert '"verified_max_ts": source_max_ts,' in BUNDLE


def test_analysis_snapshot_must_not_lead_verified_window():
    """发布快照的最后一根不得领先当前可核验窗口。"""
    assert "analysis snapshot window leads verified local window" in ANALYSIS
