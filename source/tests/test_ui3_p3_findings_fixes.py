"""UI3 P3 Finding 收口回归守卫（UI3-COPY-002 / UI3-JOUR-001 / UI3-DEN-002）。

- COPY-002: 新鲜度措辞全站只允许出自 core/freshness.js 的 TTL→措辞映射；
  旧口径（使用缓存 / 上次快照 / 缓存行情 / 当前研究快照）不得回潮。
- JOUR-001: 监控全局摘要必须标注周期投影，等待态必须给出策略页 SPA 引导链接。
- DEN-002: 快照点（≤3）降格为紧凑指标表，积累历史后自动升格回时序图。
"""

from pathlib import Path

from app.services.cross_page_consistency import apply_check_to_monitoring_summary

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
REPO_ROOT = Path(__file__).resolve().parents[2]

FRESHNESS = (STATIC / "core" / "freshness.js").read_text(encoding="utf-8")
DOM = (STATIC / "core" / "dom.js").read_text(encoding="utf-8")
KNOWLEDGE = (STATIC / "core" / "knowledge.js").read_text(encoding="utf-8")
MONITORING = (STATIC / "pages" / "monitoring.js").read_text(encoding="utf-8")
STRATEGY = (STATIC / "pages" / "strategy" / "index.js").read_text(encoding="utf-8")
BTC = (STATIC / "pages" / "btc_derivatives.js").read_text(encoding="utf-8")
GOLD = (STATIC / "pages" / "gold_v5.js").read_text(encoding="utf-8")
ASHARE = (STATIC / "pages" / "ashare_etf.js").read_text(encoding="utf-8")
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
GUIDELINES = (REPO_ROOT / "docs" / "design-guidelines.md").read_text(encoding="utf-8")

# 旧口径措辞：同一事实（数据旧）曾有四种说法，全部废弃。
BANNED_PHRASES = ("使用缓存", "上次快照", "缓存行情", "当前研究快照", "告警中心")


def _all_static_js() -> list[tuple[str, str]]:
    files = []
    for path in STATIC.rglob("*.js"):
        if path.name == "freshness.js":
            continue  # 映射表自身的历史对照注释允许保留旧措辞
        files.append((str(path.relative_to(STATIC)), path.read_text(encoding="utf-8")))
    return files


# ---------- UI3-COPY-002 ----------


def test_freshness_helper_defines_canonical_ttl_wording() -> None:
    for phrase in ("实时", "缓存数据", "旧快照", "数据源暂不可用，使用缓存", "尚未更新"):
        assert f'"{phrase}"' in FRESHNESS, phrase
    for symbol in (
        "export function formatAge",
        "export function freshnessState",
        "export function freshnessLabel",
        "export function snapshotFreshnessDetail",
        "export const FRESHNESS_STATUS_TEXT",
    ):
        assert symbol in FRESHNESS, symbol


def test_manual_carries_ttl_mapping_table() -> None:
    assert "### 7.12 新鲜度标签（freshness-label）与 TTL→措辞映射" in GUIDELINES
    for phrase in ("fresh", "cached", "expired", "缓存数据 · X 前更新", "旧快照 · X 前更新"):
        assert phrase in GUIDELINES, phrase


def test_four_freshness_surfaces_route_through_helper() -> None:
    # ① 报价/来源提示（dom.js）
    assert 'from "./freshness.js"' in DOM
    assert "freshnessLabel" in DOM
    # ② 监控源诊断已移出前台，不再渲染另一组来源新鲜度卡。
    assert "SOURCE_STATUS_META" not in MONITORING
    # ③ 策略顶条 stale 通知（strategy/index.js）
    assert "FRESHNESS_STATUS_TEXT.expired" in STRATEGY
    # ④ 治理栏快照时间（btc / gold / ashare）
    for source in (BTC, GOLD, ASHARE):
        assert "snapshotFreshnessDetail" in source
    # 报价卡缓存档（ashare）同步收敛
    assert "FRESHNESS_STATUS_TEXT.cached" in ASHARE
    assert "formatAge(" in ASHARE


def test_banned_freshness_phrases_do_not_return() -> None:
    for name, source in _all_static_js():
        for phrase in BANNED_PHRASES:
            assert phrase not in source, f"{name} 回潮旧口径措辞：{phrase}"


# ---------- UI3-JOUR-001 ----------


def test_monitoring_pending_state_links_to_strategy_page() -> None:
    assert 'data-page-link="ai-strategy"' in MONITORING
    assert "查看策略页扫描状态" in MONITORING
    assert "terminal-summary-guidance" in MONITORING
    assert ".terminal-summary-guidance" in STYLES


def test_monitoring_summary_carries_timeframe_badge() -> None:
    assert "canonical_timeframe_label" in MONITORING
    assert "terminal-summary-timeframe" in MONITORING
    assert "投影" in MONITORING


def test_apply_check_publishes_timeframe_fields_in_both_branches() -> None:
    pending = apply_check_to_monitoring_summary(
        {"confidence": 40},
        {"status": "unavailable", "timeframe": "1d"},
        None,
    )
    assert pending["canonical_timeframe"] == "1d"
    assert pending["canonical_timeframe_label"] == "日线"
    assert pending["pending_strategy"] is True

    aligned = apply_check_to_monitoring_summary(
        {"confidence": 40},
        {
            "status": "aligned",
            "timeframe": "4h",
            "strategy_direction": "LONG",
            "strategy_confidence": 71.4,
            "instrument_id": "btc-usdt-perp",
            "strategy_snapshot_id": "published:v3",
        },
        {"trade_decision": {"primary_reason": {"message": "回踩确认。"}}},
    )
    assert aligned["canonical_timeframe"] == "4h"
    assert aligned["canonical_timeframe_label"] == "4H"
    assert aligned["pending_strategy"] is False


# ---------- UI3-DEN-002 ----------


def test_btc_risk_snapshot_points_demoted_to_compact_table() -> None:
    assert "RISK_SNAPSHOT_POINT_LIMIT = 3" in BTC
    assert "renderRiskSnapshotStrip" in BTC
    assert "pointCount <= RISK_SNAPSHOT_POINT_LIMIT" in BTC
    # 2026-11-22 回归守卫：降格阈值必须按**横轴标签数**判定。曾写成 dataPoints
    # （只数有观测的位置），4 根标签但中间有空洞的序列被数成 3 → 永久降格成表格，
    # 画布消失，"空洞保留为空洞"直接测不到。
    assert "const axisPoints = (chart.labels || []).length" in BTC
    assert "const pointCount = axisPoints || dataPoints" in BTC
    # 2026-11-19 收紧：表下的「历史样本 N 个」注记已删除（与卡片头部的
    # `${number(dataPoints, 0)} 个数据点` 重复表达同一数字）。样本数仍在头部可见，
    # 因此守卫改为钉住头部那一处，并禁止重复注记回潮。
    assert "${number(dataPoints, 0)} 个数据点" in BTC
    assert "历史样本 ${escapeHtml(String(pointCount))} 个" not in BTC
    assert ".btc-risk-snapshot" in STYLES
    # 表格与图表同源并保留单位；普通指标行不再触发重复详情。
    assert "formatChartValue(value, dataset.value_format || dataset.unit" in BTC
    assert "datasetInspection(chartId, chart, dataset)" not in BTC
    assert "data-workbench-selectable" not in BTC


# ---------- 知识库散文指称（随 COPY-002/JOUR-001 一并收口）----------


def test_knowledge_usage_examples_drop_alert_center_prose() -> None:
    assert "告警中心" not in KNOWLEDGE
