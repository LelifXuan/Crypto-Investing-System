"""BTC 日线 SMA50/200（Codex 复核 T02 返修项，2026-11-21）。

## 复核发现

合同（CONTRACTS「当前统一边界」）要求周/日引用**日线 SMA50/200**，4h EMA 参数
身份另存。但核心指标序列只有 EMA 族（ema_12/20/30/50/60/90/120/200），BTC 日线
页面因此只能显示 EMA30/60——合同要求的两条均线在页面上完全不可见。

## 修复

1. ``computed_dataset_cache`` 的 core 组新增 ``sma_50`` / ``sma_200``（与 EMA 族
   并存，不互相替代）；
2. ``CACHE_SOURCE_VERSION`` v4 → v5：序列形状变了，旧缓存不含这两条键，不能拿
   旧缓存继续冒充"已包含 SMA"；
3. 分析页趋势卡同时给出 EMA 与 SMA 读数，SMA 预热期如实说明（不用 0 或前值补造）；
4. 趋势图新增 SMA50 / SMA200 曲线，断点为真实的"尚未形成"。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = (ROOT / "app/services/computed_dataset_cache.py").read_text(encoding="utf-8")
REGISTRY = (ROOT / "app/services/cache_registry.py").read_text(encoding="utf-8")
ANALYSIS = (ROOT / "app/static/pages/analysis.js").read_text(encoding="utf-8")


def test_core_series_include_sma_50_and_200():
    """core 组必须真的计算 SMA50/200，而不只是出现在白名单里。"""
    assert '"sma_50": _decimal_series_to_json(sma_series(closes, 50).series)' in CACHE
    assert '"sma_200": _decimal_series_to_json(sma_series(closes, 200).series)' in CACHE
    # 白名单也需要包含它们，否则 codec 会把键裁掉
    assert '"sma_50",' in CACHE
    assert '"sma_200",' in CACHE
    assert "from app.quant.indicators import (" in CACHE
    assert "    sma_series," in CACHE


def test_sma_does_not_replace_ema():
    """SMA 与 EMA 并存：合同只要求周/日引用 SMA，没有废除 EMA 身份。"""
    assert '"ema_30"' in CACHE and '"sma_50"' in CACHE
    assert '"ema_200"' in CACHE and '"sma_200"' in CACHE


def test_cache_version_bumped_for_new_series_shape():
    """序列形状变化必须换缓存键，否则旧缓存会继续冒充已包含 SMA。"""
    assert 'CACHE_SOURCE_VERSION = "v5"' in REGISTRY
    assert "sma_50 / sma_200" in REGISTRY


def test_analysis_page_reads_sma_series_from_bundle():
    """页面必须从 bundle 读 SMA，且只在日线身份下采用（2026-11-21 收紧）。

    合同（CONTRACTS 行 29/704）：周／日 MA50/200 为**日线 SMA**；「日SMA50 与
    4h EMA50 不强行一致」。因此不能在任意周期拿当前 closes 算 50/200 冒充日线 SMA
    ——Codex 复核 T02 正是这样发现的。SMA 统一经 ``smaIdentity`` 取，只在 1d 身份
    下返回序列。
    """
    assert "function smaIdentity(" in ANALYSIS
    assert "sma50: sanitizeChartSeries(core?.sma_50)" in ANALYSIS
    assert "sma200: sanitizeChartSeries(core?.sma_200)" in ANALYSIS
    assert 'smaBasis: "daily"' in ANALYSIS
    assert 'smaBasis: "not_daily_period"' in ANALYSIS
    # 非日线周期不得本地兜底算"本周期 SMA"
    assert (
        "sma(closes, 50)"
        not in ANALYSIS.split("function smaIdentity(", 1)[1].split(
            "function trendInterpretation(", 1
        )[0]
    )


def test_trend_card_reports_sma_and_its_warmup_state():
    """趋势卡必须给出 SMA 读数；预热期要说明缺什么，不能留空或写 0。"""
    body = ANALYSIS.split("function trendInterpretation(", 1)[1].split("\n}", 1)[0]
    assert "sma50Value" in body and "sma200Value" in body
    assert "SMA50/200 尚未形成" in body
    assert "SMA200 尚需更多已闭合日线" in body
    assert "在 SMA50 ${pos50}" in body and "SMA200 ${pos200}" in body
    # 比较对象必须可切换（引用日均线时用日收盘）
    assert "const compareClose = referenced ? smaComparisonClose : close;" in body


def test_trend_chart_draws_sma_lines_only_for_daily():
    """趋势图要能核对 SMA 读数；非日线身份不画（宁可少一条，也不给假均线）。"""
    trend = ANALYSIS.split("trend: { series: [", 1)[1].split("] }", 1)[0]
    assert 'line("EMA30"' in trend
    assert 'line("SMA50"' in trend
    assert 'line("SMA200"' in trend
    assert 'a.smaBasis === "daily"' in trend


# ---------------------------------------------------------------------------
# 非日线周期引用日线 SMA（2026-11-21，用户提问后补实现）
#
# 此前非日线周期直接"不提供 SMA"。合同（行 29/704）其实给了做法：
# 「周线页面引用日SMA50，且输入相同时必须共享日线的对应观测」。缺的不是数据
# ——Gate.io 日线 1087 根、4h 1020 根、周线 366 根一根不缺——缺的是这条引用通道。
# ---------------------------------------------------------------------------


def test_non_daily_reference_url_fetches_daily_bundle():
    """非日线周期必须额外请求**日线** analysis bundle。"""
    ref = (ROOT / "app/static/pages/trading_workspace/reference_evidence.js").read_text(
        encoding="utf-8"
    )
    assert "dailySma:" in ref
    assert 'timeframe: "1d"' in ref
    assert 'if (timeframe !== "1d")' in ref


def test_daily_reference_requires_same_instrument_and_daily_identity():
    """引用必须核身份：同标的 + 1d，且必须真的带 sma 序列。"""
    ref = (ROOT / "app/static/pages/trading_workspace/reference_evidence.js").read_text(
        encoding="utf-8"
    )
    assert "dailyBundle.instrument_id === instrument" in ref
    assert 'String(dailyBundle.timeframe || "1d") === "1d"' in ref
    assert "core.sma_50 || core.sma_200" in ref


def test_reference_is_passed_into_technical_reading():
    """references.dailySma 必须传进 technicalReading，否则引用白取。"""
    view = (ROOT / "app/static/pages/trading_workspace/view.js").read_text(encoding="utf-8")
    assert "technicalReading({ ...references.analysis, dailySma: references.dailySma })" in view


def test_referenced_sma_is_labelled_with_its_basis():
    """引用日线 SMA 时必须在文案里标明口径与比较对象时点。

    只写"（日线口径）"不够：Codex 的反例里，日均线 100、日收盘 90、周收盘 110，
    若比较对象仍是周收盘就会得出"上方"。所以还要标出比较用的是哪一天日收盘。
    """
    assert 'const basis = referenced ? "（日线口径）" : "";' in ANALYSIS
    assert '`日收盘${smaComparisonAt ? `（${smaComparisonAt}）` : ""}`' in ANALYSIS
    # 缺日线收盘时不得给位置结论
    assert "缺少对应日线收盘，暂不判断价格位置" in ANALYSIS
