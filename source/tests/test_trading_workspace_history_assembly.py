"""P01.3 + P05.2 补完：历史装配与机会链路接线守卫（2026-11-17）。

P11 预检阻断项 #1 的验收测试：`/api/v1/trading-workspace/opportunities` 的结构输入
过去是占位 ``return "mixed", []``，真实请求恒产出 0 条机会。本文件钉住四组不变量：

1. **装配口径**（``assemble_research_history``）
   - ``duration_ms`` 只能由 ``bar_interval`` 显式推导（4h=14_400_000、1d=86_400_000、
     1w=604_800_000），官方研究时间框还要与 ``ResearchSeries.duration_ms`` 交叉一致；
   - ``received_at`` 必须可核验：缺失/无来源标记/早于最后一根收盘 → 明确拒绝，
     **绝不**用"现在"顶替；
   - 缺序列身份/单位/来源/URL → 各自的稳定 reason code。

2. **归档适配**（``assemble_archive_history``）
   - 只采用"已收盘 + 归档 created_at 可证明收盘后写入"的行；形成中的根剔除、
     收盘前写入的根剔除并计数；全新不可核验则整体拒绝；
   - 混源（多 source）拒绝；来源未登记属能力边界码，不是契约违反。

3. **端到端守卫**（``build_workspace_from_history``）
   - **300 根构造 K 线 + 已确认摆动结构必须产出 >= 1 条机会**（证明链路真的接通，
     不是算法问题）；
   - **10 根必须 0 条且 gaps 非空**（证明不是无条件出机会）；
   - 机会字段可核对（setup/direction/state/trigger 几何），且 ``structure_source``
     必须是 ``swing_bridge``。

4. **纯函数边界**：不写库、不抓源——本模块不导入 sqlalchemy / httpx。
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.schemas.research import ResearchSeries
from app.schemas.trading_workspace import Instrument, Market
from app.services.trading_workspace.history_assembly import (
    ARCHIVE_SOURCE_CONTRACTS,
    BAR_INTERVAL_DURATION_MS,
    CAPABILITY_REASON_CODES,
    INTEGRITY_REASON_CODES,
    REASON_CODES,
    ArchiveAssembly,
    HistoryAssemblyError,
    HistoryCandle,
    HistorySeriesIdentity,
    assemble_archive_history,
    assemble_research_history,
    build_workspace_from_history,
    closed_rows_for_workspace,
    duration_ms_for_bar_interval,
    history_capability,
    interval_phase_is_valid,
    resolve_research_series,
)
from app.services.trading_workspace.profiles import get_profile

D = Decimal
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ORIGIN = datetime(2026, 1, 1, tzinfo=timezone.utc)
ORIGIN_MS = (ORIGIN - EPOCH).days * 86_400_000
FOUR_HOURS_MS = 14_400_000
SOURCE_URL = "https://www.okx.com/api/v5/market/history-candles"
SOURCE_KEY = "okx:history-candles"
MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "services"
    / "trading_workspace"
    / "history_assembly.py"
)
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "app" / "schemas" / "research.py"


# ---------------------------------------------------------------------------
# fixture：构造序列（只生成历史，不参与判定）
# ---------------------------------------------------------------------------


def zigzag_values(
    count: int = 300,
    *,
    period: int = 13,
    base: str = "100",
    amplitude: str = "6",
    drift: str = "0.25",
) -> list[Decimal]:
    """三角波 + 缓慢上行漂移：既产生可确认的摆动极值，也不至于永远单边。

    与 ``tests/test_trading_workspace_structure_bridge.py`` 同一形态族（那里已验证
    这条路径能产出已确认锚点），本文件只把它固定成"必须出机会"的输入。
    """
    half = period // 2
    values: list[Decimal] = []
    for index in range(count):
        phase = index % period
        triangle = phase if phase <= half else period - phase
        ratio = D(triangle) / D(half)
        values.append(D(base) + D(drift) * index + (ratio - D("0.5")) * D(amplitude))
    return values


def candles_of(
    values, *, spread: str = "1", quote_volume: str | None = "100"
) -> list[HistoryCandle]:
    offset = D(spread)
    rows: list[HistoryCandle] = []
    for index, value in enumerate(values):
        rows.append(
            HistoryCandle(
                ts_open_ms=ORIGIN_MS + index * FOUR_HOURS_MS,
                open=value,
                high=value + offset,
                low=value - offset,
                close=value,
                volume=D("1"),
                quote_volume=None if quote_volume is None else D(quote_volume),
            )
        )
    return rows


def identity(**overrides) -> HistorySeriesIdentity:
    base = dict(
        instrument_id="btc-usdt-perp",
        bar_interval="4h",
        asset="BTC",
        product="linear_perp",
        quote_currency="USDT",
        venue="okx",
    )
    base.update(overrides)
    return HistorySeriesIdentity(**base)


def series_4h() -> ResearchSeries:
    return ResearchSeries(asset="BTC", product="SWAP", timeframe="4h")


def history_of(values, *, bars: int | None = None, quote_volume: str | None = "100"):
    rows = candles_of(values if bars is None else values[:bars], quote_volume=quote_volume)
    received_at = ORIGIN + timedelta(milliseconds=len(rows) * FOUR_HOURS_MS)
    return assemble_research_history(
        series=series_4h(),
        candles=rows,
        source=SOURCE_KEY,
        source_url=SOURCE_URL,
        received_at=received_at,
        received_at_source="test.archive.created_at",
    )


def instrument() -> Instrument:
    return Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=D("1"),
        tick_size=D("0.1"),
        lot_size=D("1"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        shortable=True,
    )


def archive_row(
    *,
    index: int,
    value: str,
    created_at: datetime,
    source: str = SOURCE_KEY,
    timeframe: str = "4h",
    instrument_id: str = "btc-usdt-perp",
) -> dict:
    price = D(value)
    return {
        "instrument_id": instrument_id,
        "timeframe": timeframe,
        "ts_open": EPOCH + timedelta(milliseconds=ORIGIN_MS + index * FOUR_HOURS_MS),
        "open": price,
        "high": price + D("1"),
        "low": price - D("1"),
        "close": price,
        "volume": D("1"),
        "source": source,
        # 归档写入时刻（SQLite 读回是 naive；这里显式给 UTC aware 与 naive 两种都有覆盖）
        "created_at": created_at,
    }


# ---------------------------------------------------------------------------
# 1. duration_ms 推导（唯一出处，不猜）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("interval", "expected"),
    [("4h", 14_400_000), ("1d", 86_400_000), ("1w", 604_800_000)],
)
def test_duration_ms_is_derived_from_bar_interval(interval, expected):
    """任务卡点名的三个值必须逐位相等；推导只此一处。"""
    assert duration_ms_for_bar_interval(interval) == expected
    assert BAR_INTERVAL_DURATION_MS[interval] == expected


def test_duration_table_is_the_only_source_of_truth():
    """三档时长只作为**整数字面量**出现在 schemas 的 ``BAR_INTERVAL_DURATION_MS`` 里。

    2026-11-28 B1/PD1a：时长/相位表的唯一出处上移到 ``app/schemas/research.py``
    （``ResearchHistory`` 的对齐校验器必须与装配层共用同一张相位表）。用 AST 统计
    两个模块的整数字面量：schemas 定义一次；history_assembly 转发引用，不得再写
    第二份字面量表（文档字符串里提到数字不算复制口径）。
    """
    schema_tree = ast.parse(SCHEMA_PATH.read_text(encoding="utf-8"))
    wanted = {14_400_000, 86_400_000, 604_800_000}
    occurrences: dict[int, list[int]] = {value: [] for value in wanted}
    for node in ast.walk(schema_tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            if not isinstance(node.value, bool) and node.value in wanted:
                occurrences[node.value].append(node.lineno)
    for value, lines in occurrences.items():
        assert len(lines) == 1, (
            f"{value} 在 schemas 里作为代码字面量出现 {len(lines)} 次（行 {lines}）"
        )
    module_tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(module_tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            if not isinstance(node.value, bool) and node.value in wanted:
                pytest.fail(
                    f"时长字面量 {node.value} 不得在 history_assembly 里再写一次"
                    f"（唯一出处已上移 schemas，行 {node.lineno}）"
                )
    assert BAR_INTERVAL_DURATION_MS == {
        "4h": 14_400_000,
        "1d": 86_400_000,
        "1w": 604_800_000,
    }


@pytest.mark.parametrize("interval", ["", "  ", "2h", "1m", "1M", "4H", None])
def test_unknown_or_blank_bar_interval_is_refused(interval):
    with pytest.raises(HistoryAssemblyError) as exc:
        duration_ms_for_bar_interval(interval)
    assert exc.value.code in {"bar_interval_missing", "bar_interval_unsupported"}


def test_research_series_duration_is_cross_checked():
    """官方时间框：推导值必须与 ``ResearchSeries.duration_ms`` 一致。"""
    for interval, product in (("4h", "linear_perp"), ("1d", "linear_perp"), ("1w", "linear_perp")):
        resolution = resolve_research_series(
            identity(bar_interval=interval, product=product), source=SOURCE_KEY
        )
        assert resolution.series.duration_ms == duration_ms_for_bar_interval(interval)
        assert resolution.duration_ms == resolution.series.duration_ms


def test_weekly_research_series_resolves_with_registered_anchor_phase():
    """B1/PD1a（2026-11-28）：1w 是正式研究序列时间框，不得回退。

    P00 冻结设计要求周线视图有周结构；1w 的时长与开盘相位（Gate 周一 00:00 UTC =
    345_600_000 / OKX 东八区周日 16:00 UTC = 316_800_000）早在 2026-11-18 就已登记，
    缺的只是研究序列合同。周 K 聚合（周一 UTC 口径）仍属 series_publication，
    摆动结构消费已登记来源的原生周 K，逐根过完整完整性校验。
    """
    assert duration_ms_for_bar_interval("1w") == 604_800_000
    resolution = resolve_research_series(identity(bar_interval="1w"), source=SOURCE_KEY)
    assert resolution.series.timeframe == "1w"
    assert resolution.duration_ms == resolution.series.duration_ms == 604_800_000
    # 相位守卫：已登记的两个周相位放行，其他相位（如周三开盘）仍拒绝。
    monday_utc_ms = int(datetime(2026, 11, 23, tzinfo=timezone.utc).timestamp() * 1000)
    assert monday_utc_ms % 604_800_000 == 345_600_000
    assert interval_phase_is_valid(monday_utc_ms, "1w") is True
    assert interval_phase_is_valid(monday_utc_ms + 2 * 86_400_000, "1w") is False
    # 未登记时长的时间框仍被拒绝（1M 无登记，先报 bar_interval_unsupported）。
    with pytest.raises(HistoryAssemblyError) as exc:
        resolve_research_series(identity(bar_interval="1M"), source=SOURCE_KEY)
    assert exc.value.code == "bar_interval_unsupported"
    assert exc.value.code in INTEGRITY_REASON_CODES


# ---------------------------------------------------------------------------
# 2. received_at 必须可核验（不得用"现在"）
# ---------------------------------------------------------------------------


def test_received_at_without_provenance_is_refused():
    rows = candles_of(zigzag_values(8))
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=ORIGIN + timedelta(milliseconds=8 * FOUR_HOURS_MS),
            received_at_source=None,
        )
    assert exc.value.code == "history_received_at_unverifiable"
    assert exc.value.code in INTEGRITY_REASON_CODES


def test_missing_received_at_is_refused_not_replaced_by_now():
    """核心反伪造守卫：没有接收时刻就拒绝，不能填 now()。"""
    rows = candles_of(zigzag_values(8))
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=None,
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "history_received_at_unverifiable"
    # 语法级守卫：模块里不得存在对墙钟的调用（注释/文档字符串不算代码）。
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    wall_clock_calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"now", "utcnow", "today"}:
            wall_clock_calls.append(ast.unparse(node))
    assert not wall_clock_calls, f"装配层不得读取墙钟：{wall_clock_calls}"


def test_received_at_before_last_close_is_refused():
    rows = candles_of(zigzag_values(8))
    last_close = ORIGIN + timedelta(milliseconds=8 * FOUR_HOURS_MS)
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=last_close - timedelta(milliseconds=1),
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "history_received_at_before_last_close"


def test_naive_received_at_is_refused():
    rows = candles_of(zigzag_values(4))
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=datetime(2026, 1, 2),  # naive
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "history_received_at_not_utc"


# ---------------------------------------------------------------------------
# 3. 身份 / 单位 / 来源 缺失即拒绝（reason code 清单）
# ---------------------------------------------------------------------------


def test_missing_series_identity_is_refused():
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=None,
            candles=candles_of(zigzag_values(4)),
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS),
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "series_identity_incomplete"


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"asset": ""}, "series_identity_incomplete"),
        ({"product": ""}, "series_identity_incomplete"),
        ({"quote_currency": ""}, "series_identity_incomplete"),
        ({"asset": "SOL"}, "series_asset_not_supported"),
        ({"product": "options"}, "series_product_not_supported"),
        ({"quote_currency": "USD"}, "series_quote_not_supported"),
    ],
)
def test_identity_failures_have_stable_reason_codes(overrides, expected_code):
    with pytest.raises(HistoryAssemblyError) as exc:
        resolve_research_series(identity(**overrides), source=SOURCE_KEY)
    assert exc.value.code == expected_code
    assert exc.value.code in REASON_CODES


def test_unregistered_archive_source_is_a_capability_boundary():
    """未登记来源属"能力边界"，不是调用方契约违反——端点据此降级而非 409。"""
    # 2026-11-17：gateio:futures.candlesticks 已登记（生产库 96k 根 K 线的真实来源），
    # 未登记反例改用确实没有契约的来源。
    with pytest.raises(HistoryAssemblyError) as exc:
        resolve_research_series(identity(venue="binance"), source="binance:futures.klines")
    assert exc.value.code == "archive_source_not_registered"
    assert exc.value.code in CAPABILITY_REASON_CODES
    assert exc.value.code not in INTEGRITY_REASON_CODES


def test_cross_venue_relabeling_is_refused():
    """GATEIO 的合约身份 + OKX 的归档来源 = 跨身份混用（G-D01）。"""
    with pytest.raises(HistoryAssemblyError) as exc:
        resolve_research_series(identity(venue="gateio"), source=SOURCE_KEY)
    assert exc.value.code == "history_source_provider_mismatch"


def test_blank_source_and_url_are_refused():
    rows = candles_of(zigzag_values(4))
    received = ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS)
    for kwargs, code in (
        ({"source": None}, "history_source_missing"),
        ({"source_url": None}, "history_source_url_missing"),
        ({"source_url": "not-a-url"}, "history_source_url_invalid"),
    ):
        base = dict(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=received,
            received_at_source="archive.market_candles.created_at",
        )
        base.update(kwargs)
        with pytest.raises(HistoryAssemblyError) as exc:
            assemble_research_history(**base)
        assert exc.value.code == code


def test_quote_volume_must_be_declared_when_absent():
    """缺 quote_volume 时不得悄悄补 0：默认口径（archived）必须拒绝。"""
    rows = candles_of(zigzag_values(4), quote_volume=None)
    received = ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS)
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=received,
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "candle_quote_volume_unverifiable"

    # 显式声明"该归档没有这一列"时才允许占位（调用方必须把缺口写进 gaps）
    history = assemble_research_history(
        series=series_4h(),
        candles=rows,
        source=SOURCE_KEY,
        source_url=SOURCE_URL,
        received_at=received,
        received_at_source="archive.market_candles.created_at",
        quote_volume_basis="not_archived",
    )
    assert all(candle.quote_volume == 0 for candle in history.candles)


def test_gap_duplicate_and_misaligned_candles_are_refused():
    values = zigzag_values(6)
    rows = candles_of(values)
    received = ORIGIN + timedelta(milliseconds=6 * FOUR_HOURS_MS)
    common = dict(
        series=series_4h(),
        source=SOURCE_KEY,
        source_url=SOURCE_URL,
        received_at=received,
        received_at_source="archive.market_candles.created_at",
    )
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(candles=[rows[0], rows[1], rows[3]], **common)
    assert exc.value.code == "candle_gap"

    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(candles=[rows[0], rows[0]], **common)
    assert exc.value.code == "candle_duplicate_ts"

    misaligned = HistoryCandle(
        ts_open_ms=ORIGIN_MS + 1,
        open=D("100"),
        high=D("101"),
        low=D("99"),
        close=D("100"),
        volume=D("1"),
        quote_volume=D("1"),
    )
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(candles=[misaligned], **common)
    assert exc.value.code == "candle_interval_misaligned"


def test_open_candle_is_refused():
    values = zigzag_values(4)
    rows = candles_of(values)
    rows[2] = HistoryCandle(
        ts_open_ms=rows[2].ts_open_ms,
        open=rows[2].open,
        high=rows[2].high,
        low=rows[2].low,
        close=rows[2].close,
        volume=rows[2].volume,
        quote_volume=rows[2].quote_volume,
        closed=False,
    )
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_research_history(
            series=series_4h(),
            candles=rows,
            source=SOURCE_KEY,
            source_url=SOURCE_URL,
            received_at=ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS),
            received_at_source="archive.market_candles.created_at",
        )
    assert exc.value.code == "candle_not_closed"


def test_all_reason_codes_are_registered_and_disjoint():
    assert set(INTEGRITY_REASON_CODES).isdisjoint(CAPABILITY_REASON_CODES)
    assert set(REASON_CODES) == set(INTEGRITY_REASON_CODES) | set(CAPABILITY_REASON_CODES)
    assert len(REASON_CODES) == len(set(REASON_CODES))


def test_registered_archive_source_declares_units_and_url():
    contract = ARCHIVE_SOURCE_CONTRACTS[SOURCE_KEY]
    assert contract.provider == "okx"
    assert contract.source_url == SOURCE_URL
    assert contract.volume_basis("SPOT") == "base"
    assert contract.volume_basis("SWAP") == "contracts"
    # market_candles 只有一列成交量：OKX quote_volume 未归档，必须如实声明
    assert contract.quote_volume_archived is False


# ---------------------------------------------------------------------------
# 4. 归档适配：闭合判定与接收时钟证据
# ---------------------------------------------------------------------------


def test_archive_assembly_keeps_only_the_verifiable_contiguous_suffix():
    """剔除规则必须是"最长可核验连续后缀"：跳过中间一根会伪造缺口。

    摆动引擎要求稠密连续的已闭合 K 线，因此第 3 根在收盘前就写库时，第 3 根**及其
    之前**的根都不能进入窗口（否则序列里会出现一个假缺口）。
    """
    values = zigzag_values(6)
    now = ORIGIN + timedelta(milliseconds=6 * FOUR_HOURS_MS) + timedelta(seconds=30)
    close_of = {
        index: ORIGIN + timedelta(milliseconds=(index + 1) * FOUR_HOURS_MS) for index in range(7)
    }
    rows = [
        archive_row(
            index=index, value=str(values[index]), created_at=close_of[index] + timedelta(seconds=5)
        )
        for index in range(6)
    ]
    # 第 7 根尚未收盘（close > now）→ 剔除并计数
    rows.append(archive_row(index=6, value="200", created_at=now - timedelta(seconds=1)))
    # 第 3 根在收盘前 1 秒就写库 → 无法证明"收盘事实何时可知"
    rows[3] = archive_row(
        index=3, value=str(values[3]), created_at=close_of[3] - timedelta(seconds=1)
    )

    assembly = assemble_archive_history(rows, identity=identity(), now=now)

    assert isinstance(assembly, ArchiveAssembly)
    assert assembly.rows_loaded == 7
    assert assembly.rows_forming == 1
    assert assembly.rows_unverifiable == 1
    # 窗口只能是第 4、5 根（第 3 根不可核验 → 连同它之前的一起排除）
    assert assembly.candles_used == 2
    assert [c.ts_open for c in assembly.history.candles] == [
        ORIGIN_MS + index * FOUR_HOURS_MS for index in (4, 5)
    ]
    assert assembly.rows_before_window == 3
    assert "archive_window_trimmed" in assembly.gaps
    # received_at 来自归档写入时刻（窗口内最大值），不是 now
    assert assembly.received_at == close_of[5] + timedelta(seconds=5)
    assert assembly.received_at_source == "archive.market_candles.created_at"
    assert assembly.received_at < now
    assert assembly.quote_volume_basis == "not_archived"
    assert "quote_volume_not_archived" in assembly.gaps


def test_archive_assembly_preserves_full_window_when_every_row_is_verifiable():
    """全部可核验时不做任何裁剪：连续后缀 == 整个归档。"""
    values = zigzag_values(5)
    now = ORIGIN + timedelta(milliseconds=5 * FOUR_HOURS_MS) + timedelta(seconds=30)
    rows = [
        archive_row(
            index=index,
            value=str(values[index]),
            created_at=ORIGIN + timedelta(milliseconds=(index + 1) * FOUR_HOURS_MS),
        )
        for index in range(5)
    ]
    assembly = assemble_archive_history(rows, identity=identity(), now=now)
    assert assembly.candles_used == 5
    assert assembly.rows_before_window == 0
    assert "archive_window_trimmed" not in assembly.gaps


def test_archive_assembly_refuses_when_no_row_can_prove_its_clock():
    now = ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS)
    rows = [
        archive_row(
            index=index,
            value=str(100 + index),
            created_at=ORIGIN + timedelta(milliseconds=index * FOUR_HOURS_MS),
        )
        for index in range(4)
    ]  # 全部在收盘前写入
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_archive_history(rows, identity=identity(), now=now)
    assert exc.value.code == "history_received_at_unverifiable"


def test_archive_assembly_rejects_mixed_sources():
    now = ORIGIN + timedelta(milliseconds=3 * FOUR_HOURS_MS)
    rows = [
        archive_row(
            index=0, value="100", created_at=ORIGIN + timedelta(milliseconds=FOUR_HOURS_MS)
        ),
        archive_row(
            index=1,
            value="101",
            created_at=ORIGIN + timedelta(milliseconds=2 * FOUR_HOURS_MS),
            source="gateio:futures.candlesticks",
        ),
    ]
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_archive_history(rows, identity=identity(), now=now)
    assert exc.value.code == "archive_source_not_uniform"


def test_archive_assembly_reads_naive_sqlite_timestamps_as_utc():
    """SQLite 的 DateTime(timezone=True) 不存 tzinfo：归档行读回是 naive，按 UTC 解释。"""
    now = ORIGIN + timedelta(milliseconds=2 * FOUR_HOURS_MS)
    rows = [
        archive_row(
            index=index,
            value=str(100 + index),
            created_at=(ORIGIN + timedelta(milliseconds=(index + 1) * FOUR_HOURS_MS)).replace(
                tzinfo=None
            ),
        )
        for index in range(2)
    ]
    assembly = assemble_archive_history(rows, identity=identity(), now=now)
    assert assembly.candles_used == 2
    assert assembly.received_at == ORIGIN + timedelta(milliseconds=2 * FOUR_HOURS_MS)


def test_archive_assembly_created_at_in_the_future_is_refused():
    now = ORIGIN + timedelta(milliseconds=2 * FOUR_HOURS_MS)
    rows = [
        archive_row(
            index=0, value="100", created_at=ORIGIN + timedelta(milliseconds=FOUR_HOURS_MS)
        ),
        archive_row(index=1, value="101", created_at=now + timedelta(days=1)),
    ]
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_archive_history(rows, identity=identity(), now=now)
    assert exc.value.code == "history_received_at_in_future"


def test_archive_assembly_empty_input_is_refused():
    with pytest.raises(HistoryAssemblyError) as exc:
        assemble_archive_history([], identity=identity(), now=ORIGIN)
    assert exc.value.code == "history_candles_empty"


def test_capability_probe_reports_real_values():
    assert history_capability(identity(), source=None) == ("unconfirmed", "no_closed_candles")
    assert history_capability(identity(), source=SOURCE_KEY) == ("swing_bridge", None)
    assert history_capability(identity(venue="binance"), source="binance:futures.klines") == (
        "unconfirmed",
        "archive_source_not_registered",
    )
    # 2026-11-17：Gate 期货 K 线是生产库唯一归档来源，契约已登记（张数口径）
    from app.services.trading_workspace.history_assembly import ARCHIVE_SOURCE_CONTRACTS

    gateio = ARCHIVE_SOURCE_CONTRACTS["gateio:futures.candlesticks"]
    assert gateio.provider == "gateio"
    assert gateio.volume_basis("SWAP") == "contracts"
    assert gateio.quote_volume_archived is False


def test_closed_rows_helpers_normalises_naive_and_drops_forming_rows():
    now = ORIGIN + timedelta(milliseconds=3 * FOUR_HOURS_MS)
    rows = [
        archive_row(
            index=index,
            value=str(100 + index),
            created_at=(ORIGIN + timedelta(milliseconds=(index + 1) * FOUR_HOURS_MS)).replace(
                tzinfo=None
            ),
        )
        for index in range(4)
    ]
    prepared = closed_rows_for_workspace(rows, bar_interval="4h", now=now)
    assert len(prepared) == 3, "第 4 根尚未收盘，必须剔除"
    assert prepared[0]["closed_at"] == ORIGIN + timedelta(milliseconds=FOUR_HOURS_MS)
    assert prepared[0]["closed_at"].tzinfo is not None


# ---------------------------------------------------------------------------
# 5. 端到端：300 根必须出机会（链路真的接通）
# ---------------------------------------------------------------------------


def test_three_hundred_bars_produce_at_least_one_opportunity():
    """P11 阻断项 #1 的直接反证：接线后真实请求不再恒 0 条。"""
    values = zigzag_values(300)
    history = history_of(values)
    outcome = build_workspace_from_history(
        history,
        instrument=instrument(),
        profile=get_profile("crypto_h4"),
        source_refs=["btc-usdt-perp:4h"],
    )

    assert outcome.structure_source == "swing_bridge"
    assert outcome.bridge.bars_used == 300
    assert len(outcome.opportunities) >= 1, "接线后 300 根已确认结构必须产出机会"
    assert outcome.workspace.structure_source == "swing_bridge"
    # 结构上下文确实带着已确认结构位（不是空集合）
    assert outcome.bridge.levels, "swing_bridge 必须给出已确认结构位"
    assert outcome.bridge.evidence.confirmed_highs >= 2
    assert outcome.bridge.evidence.confirmed_lows >= 2
    # 发布视图与机会同一快照
    assert outcome.workspace.snapshot_id == outcome.workspace.published_view.snapshot_id


def test_produced_opportunities_carry_reviewable_fields():
    """机会字段可核对：setup/direction/state/trigger 几何 + 稳定 id。"""
    values = zigzag_values(300)
    outcome = build_workspace_from_history(
        outcome_history := history_of(values),
        instrument=instrument(),
        profile=get_profile("crypto_h4"),
    )
    assert outcome.history is outcome_history
    for opportunity in outcome.opportunities:
        assert opportunity.instrument_id if hasattr(opportunity, "instrument_id") else True
        assert opportunity.setup is not None
        assert opportunity.direction is not None
        assert opportunity.state is not None
        assert opportunity.opportunity_id
        assert opportunity.episode_id
        assert set(opportunity.trigger) == {
            "entry_zone_low",
            "entry_zone_high",
            "chase_limit",
            "target",
        }
        assert opportunity.primary_horizon == "h4"
        assert str(opportunity.market) in {"crypto", "Market.CRYPTO"}
    payload = outcome.as_dict()
    assert payload["structure_source"] == "swing_bridge"
    assert payload["bar_interval"] == "4h"
    assert payload["duration_ms"] == FOUR_HOURS_MS
    assert payload["received_at"] == outcome.history.received_at.isoformat()
    assert payload["received_at_source"] == "caller_supplied"
    assert payload["bars_used"] == 300
    assert payload["levels"], "结构证据必须列出已确认结构位"


def test_same_input_produces_identical_snapshot():
    """同输入同输出（不读墙钟）：重复调用 snapshot_id 必须一致。"""
    values = zigzag_values(300)
    first = build_workspace_from_history(
        history_of(values), instrument=instrument(), profile=get_profile("crypto_h4")
    )
    second = build_workspace_from_history(
        history_of(values), instrument=instrument(), profile=get_profile("crypto_h4")
    )
    assert first.workspace.snapshot_id == second.workspace.snapshot_id
    assert [o.opportunity_id for o in first.opportunities] == [
        o.opportunity_id for o in second.opportunities
    ]


def test_history_assembly_gaps_are_reported_for_archive_mode():
    """归档装配的缺口码必须一路带到链路口径（不得在中间被吞掉）。"""
    values = zigzag_values(300)
    now = ORIGIN + timedelta(milliseconds=300 * FOUR_HOURS_MS) + timedelta(seconds=30)
    rows = [
        archive_row(
            index=index,
            value=str(values[index]),
            created_at=ORIGIN
            + timedelta(milliseconds=(index + 1) * FOUR_HOURS_MS)
            + timedelta(seconds=1),
        )
        for index in range(300)
    ]
    assembly = assemble_archive_history(rows, identity=identity(), now=now)
    outcome = build_workspace_from_history(
        assembly.history,
        instrument=instrument(),
        profile=get_profile("crypto_h4"),
        assembly=assembly,
    )
    assert "quote_volume_not_archived" in outcome.gaps
    payload = outcome.as_dict()
    assert payload["archive"]["rows_loaded"] == 300
    assert payload["archive"]["rows_used"] == 300
    assert payload["archive"]["volume_basis"] == "contracts"
    assert payload["archive"]["quote_volume_basis"] == "not_archived"


# ---------------------------------------------------------------------------
# 6. 端到端：10 根必须 0 条且 gaps 非空（不是无条件出机会）
# ---------------------------------------------------------------------------


def test_ten_bars_produce_no_opportunity_and_report_gaps():
    values = zigzag_values(10)
    outcome = build_workspace_from_history(
        history_of(values), instrument=instrument(), profile=get_profile("crypto_h4")
    )
    assert outcome.opportunities == ()
    assert outcome.gaps, "数据不足必须给出缺口码，不得静默返回空成功"
    assert "swing_atr_warming" in outcome.gaps
    assert outcome.bridge.evidence.trend.value == "unknown"
    # 全部评测都是"未产生机会"，而不是伪造成 watching
    assert all(evaluation.state is None for evaluation in outcome.workspace.evaluations)


def test_boundary_between_insufficient_and_sufficient_is_the_swing_warmup():
    """ATR 未播种（< 15 根）不可能有已确认锚点；这条边界必须可解释。"""
    for count in (10, 14):
        outcome = build_workspace_from_history(
            history_of(zigzag_values(count)),
            instrument=instrument(),
            profile=get_profile("crypto_h4"),
        )
        assert outcome.opportunities == ()
        assert "swing_atr_warming" in outcome.gaps
        assert outcome.bridge.levels == ()


def test_gap_codes_are_stable_strings():
    outcome = build_workspace_from_history(
        history_of(zigzag_values(10)), instrument=instrument(), profile=get_profile("crypto_h4")
    )
    assert all(isinstance(gap, str) and gap for gap in outcome.gaps)
    assert all(gap.isascii() for gap in outcome.gaps)


# ---------------------------------------------------------------------------
# 7. 时钟与边界参数
# ---------------------------------------------------------------------------


def test_as_of_before_history_receipt_is_refused():
    history = history_of(zigzag_values(20))
    with pytest.raises(HistoryAssemblyError) as exc:
        build_workspace_from_history(
            history,
            instrument=instrument(),
            profile=get_profile("crypto_h4"),
            as_of=history.received_at - timedelta(seconds=1),
        )
    assert exc.value.code == "history_not_known_at_as_of"


def test_reconstruction_clock_must_not_precede_as_of():
    history = history_of(zigzag_values(20))
    with pytest.raises(HistoryAssemblyError) as exc:
        build_workspace_from_history(
            history,
            instrument=instrument(),
            profile=get_profile("crypto_h4"),
            reconstructed_at=history.received_at - timedelta(seconds=1),
        )
    assert exc.value.code == "history_reconstruction_clock_invalid"


def test_swing_frame_clock_comes_from_the_archive_not_the_wall_clock():
    history = history_of(zigzag_values(30))
    outcome = build_workspace_from_history(
        history, instrument=instrument(), profile=get_profile("crypto_h4")
    )
    assert outcome.frame.source_available_at == history.received_at
    assert outcome.frame.as_of == history.received_at
    assert outcome.workspace.as_of == history.received_at
    # 归档接收时刻必须早于最后一根收盘之后不久：不能被"现在"顶替
    assert outcome.frame.as_of < datetime.now(timezone.utc)


def test_structure_bridge_must_be_the_applied_path():
    """服务层若回退到未确认结构，链路必须响亮失败而不是静默返回 0 条。"""
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert 'workspace.structure_source != "swing_bridge"' in source
    assert "structure_bridge_not_applied" in source


def test_chain_rejects_unexpected_input_types():
    with pytest.raises(TypeError):
        build_workspace_from_history({}, instrument=instrument(), profile=get_profile("crypto_h4"))
    with pytest.raises(TypeError):
        build_workspace_from_history(
            history_of(zigzag_values(4)), instrument={"instrument_id": "x"}, profile=None
        )


# ---------------------------------------------------------------------------
# 8. 纯函数边界：不写库、不抓源（静态守卫）
# ---------------------------------------------------------------------------


def test_module_has_no_persistence_or_network_imports():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    for forbidden in ("httpx", "sqlalchemy", "aiosqlite", "requests", "aiohttp"):
        assert forbidden not in imported, f"装配层不得直接依赖 {forbidden}（不写库/不抓源）"
    for forbidden_module in ("app.repositories", "app.integrations", "app.workers"):
        assert not any(name.startswith(forbidden_module) for name in imported)


def test_module_does_not_write_files_or_sessions():
    source = MODULE_PATH.read_text(encoding="utf-8")
    for forbidden in (
        "session.add(",
        "session.commit(",
        "writer_session",
        "open(",
        "Path(",
        "write_text(",
        "mkdir(",
    ):
        assert forbidden not in source, f"装配层不得出现 {forbidden}"


# ---------------------------------------------------------------------------
# 9. C71/D1 受约束方案A：Gate 显式来源装配（2026-11-17）
# ---------------------------------------------------------------------------

GATE_SOURCE_KEY = "gateio:futures.candlesticks"
GATE_SOURCE_URL = "https://www.gate.io/docs/developers/futures/ws/en/"


def test_gateio_same_identity_assembles_with_gateio_version():
    """Gate 同身份装配正例：venue=gateio + Gate 归档 → series.provider=gateio，
    formula_version=gateio-history-v1（不得沿用 okx-history-v1）。

    C71/D1 验收：真实 provider 显式传递，缓存/发布身份（series.key 首段）
    与 OKX 隔离。
    """
    from app.services.trading_workspace.history_assembly import HISTORY_FORMULA_VERSIONS

    resolution = resolve_research_series(identity(venue="gateio"), source=GATE_SOURCE_KEY)
    assert resolution.series.provider == "gateio"
    assert resolution.series.key.startswith("gateio:")
    assert HISTORY_FORMULA_VERSIONS["gateio"] == "gateio-history-v1"

    rows = candles_of(zigzag_values(4))
    received = ORIGIN + timedelta(milliseconds=4 * FOUR_HOURS_MS)
    history = assemble_research_history(
        series=resolution.series,
        candles=rows,
        source=GATE_SOURCE_KEY,
        source_url=GATE_SOURCE_URL,
        received_at=received,
        received_at_source="archive.market_candles.created_at",
    )
    assert history.series.provider == "gateio"
    assert history.formula_version == "gateio-history-v1"


def test_okx_series_still_assembles_with_okx_version():
    """OKX 旧例兼容：默认构造仍为 okx + okx-history-v1（向后兼容不破坏）。"""
    resolution = resolve_research_series(identity(venue="okx"), source=SOURCE_KEY)
    assert resolution.series.provider == "okx"
    assert resolution.series.key.startswith("okx:")
    history = history_of(zigzag_values(4))
    assert history.formula_version == "okx-history-v1"


@pytest.mark.asyncio
async def test_okx_client_rejects_gateio_series_without_http():
    """OKX 专用 client 拒 Gate 序列：HTTP 前拒绝，零外呼。

    C71/D1 验收：不得拿 Gate 身份请求 OKX 后把响应贴 Gate 标签。
    """
    from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
    from app.schemas.research import ResearchSeries as Series

    requested_urls: list[str] = []

    class NoHttpClient:
        async def get(self, url, params=None):  # pragma: no cover - 不应被调用
            requested_urls.append(url)
            raise AssertionError("Gate 序列不得触发任何 HTTP 请求")

    gate_series = Series(provider="gateio", asset="BTC", product="SWAP", timeframe="4h")
    client = OKXResearchClient(client=NoHttpClient())
    with pytest.raises(ResearchSourceError, match="okx_client_rejects_non_okx_series"):
        await client.history(gate_series)
    assert requested_urls == []
