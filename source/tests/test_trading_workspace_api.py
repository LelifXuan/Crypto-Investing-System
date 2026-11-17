"""工作区 REST 端点契约（P05.2，2026-11-16；2026-11-17 扩到真实结构链路）。

钉住这些降级语义（这些都是"不伪造"的硬约束，不是可选优化）：
1. traditional 视图必须 409 `traditional_calendar_not_integrated`（不用假日历）；
2. 标的身份字段不全时必须 409 `instrument_identity_incomplete`（不补默认值）；
3. 已收盘行情缺失时必须如实 `availability=missing` + `no_closed_candles`，
   而不是返回空成功或伪造机会；
4. **真实装配路径必须产出机会**（P11 阻断项 #1 的反证）：给了完整身份 + 已登记的
   归档来源 + 可核验接收时刻时，端点必须返回 `structure_source="swing_bridge"` 且
   机会数 >= 1，而不是恒 0 条；
5. **接收时刻不可核验时必须 409**（`history_received_at_unverifiable`），
   绝不用"现在"顶替；
6. 来源能力不足（未登记来源）时**降级而非 409**：真实行情照常返回、
   `structure_source="unconfirmed"` + 缺口码。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import trading_workspace as endpoint_module
from app.main import create_app

EXPECTED_VERSIONS = ("service", "setups", "features", "projection")

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ORIGIN = datetime(2026, 1, 1, tzinfo=timezone.utc)
ORIGIN_MS = (ORIGIN - EPOCH).days * 86_400_000
FOUR_HOURS_MS = 14_400_000
SOURCE_KEY = "okx:history-candles"


async def _dummy_db_session():
    yield None


def _client() -> TestClient:
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    return TestClient(app)


# ---------------------------------------------------------------------------
# 真实装配路径的替身：把"目录身份 / 归档行"直接注入端点依赖，不走数据库。
# ---------------------------------------------------------------------------


def _instrument():
    from app.schemas.trading_workspace import Instrument, Market

    return Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="okx",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("1"),
        tick_size=Decimal("0.1"),
        lot_size=Decimal("1"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        shortable=True,
    )


def _zigzag(count: int = 300, *, period: int = 13) -> list[Decimal]:
    half = period // 2
    values: list[Decimal] = []
    for index in range(count):
        phase = index % period
        triangle = phase if phase <= half else period - phase
        values.append(
            Decimal("100")
            + Decimal("0.25") * index
            + (Decimal(triangle) / Decimal(half) - Decimal("0.5")) * Decimal("6")
        )
    return values


def _archive_rows(
    count: int = 300, *, bar_interval: str = "4h", source: str = SOURCE_KEY
) -> list[dict]:
    duration = 14_400_000 if bar_interval == "4h" else 86_400_000
    origin_ms = ORIGIN_MS if bar_interval == "4h" else ORIGIN_MS
    rows = []
    for index, value in enumerate(_zigzag(count)):
        ts_open = EPOCH + timedelta(milliseconds=origin_ms + index * duration)
        rows.append(
            {
                "instrument_id": "btc-usdt-perp",
                "timeframe": bar_interval,
                "ts_open": ts_open,
                # SQLite 读回是 naive；归档行按 UTC 解释
                "created_at": (ts_open + timedelta(milliseconds=duration)).replace(tzinfo=None),
                "open": value,
                "high": value + Decimal("1"),
                "low": value - Decimal("1"),
                "close": value,
                "volume": Decimal("1"),
                "source": source,
            }
        )
    return rows


def _patched_client(
    monkeypatch, *, instrument=None, rows=None, limit_rows: bool = False
) -> TestClient:
    """把目录身份与归档行注入端点（不走数据库）。

    ``limit_rows=False`` 时返回**全部**给的行——端点默认 ``limit=240``，而测试需要
    300 根来触发已确认摆动结构，因此这里模拟"归档足够长"的实例，而不是被测试替身
    自己截断成 240。``limit_rows=True`` 保留真实仓储的 limit 语义，用于验证端点透传。
    """

    async def fake_instrument(session, market, instrument_id):
        return _instrument() if instrument is None else instrument

    async def fake_candles(session, instrument_id, interval, limit):
        selected = _archive_rows(300) if rows is None else rows
        return selected[-limit:] if limit_rows else list(selected)

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)
    return _client()


def test_versions_endpoint_exposes_all_versioned_contracts():
    with _client() as client:
        response = client.get("/api/v1/trading-workspace/versions")
    assert response.status_code == 200
    payload = response.json()
    for key in EXPECTED_VERSIONS:
        assert key in payload
        assert payload[key].startswith("trading-workspace-")


@pytest.mark.parametrize("horizon", ["weekly", "daily"])
def test_traditional_views_refuse_without_calendar(horizon):
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon},
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "traditional_calendar_not_integrated"
    assert "日历" in detail["message"]


def test_unknown_horizon_is_rejected():
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "monthly"},
        )
    assert response.status_code == 400
    assert "unsupported horizon" in response.json()["detail"]


def test_incomplete_instrument_identity_is_refused_not_defaulted():
    """目录缺 venue/product/乘数/日历时必须拒绝，不得补默认值造机会。"""
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "daily", "instrument_id": "unknown-x"},
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "instrument_identity_incomplete"


# ---------------------------------------------------------------------------
# 2026-11-17：真实装配路径（P11 阻断项 #1）
# ---------------------------------------------------------------------------


def test_real_assembly_path_produces_opportunities(monkeypatch):
    """端点必须真的接通链路：完整身份 + 已登记来源 + 可核验接收时刻 → 有结构、有机会。"""
    client = _patched_client(monkeypatch)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4", "instrument_id": "btc-usdt-perp"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()

    # 1) 结构来源是真实的摆动桥，不是占位
    assert payload["structure_source"] == "swing_bridge"
    structure = payload["structure"]
    assert structure["source"] == "swing_bridge"
    assert structure["bar_interval"] == "4h"
    assert structure["duration_ms"] == FOUR_HOURS_MS
    assert structure["received_at_source"] == "archive.market_candles.created_at"
    assert structure["rows_used"] >= 1

    # 2) 至少 1 条机会（此前恒 0 条）
    assert len(payload["opportunities"]) >= 1
    opportunity = payload["opportunities"][0]
    for key in (
        "opportunity_id",
        "episode_id",
        "market",
        "primary_horizon",
        "direction",
        "setup",
        "state",
        "trigger",
        "invalidation",
    ):
        assert key in opportunity
    assert set(opportunity["trigger"]) == {
        "entry_zone_low",
        "entry_zone_high",
        "chase_limit",
        "target",
    }
    assert opportunity["primary_horizon"] == "h4"

    # 3) 发布视图与机会同快照（G-O04）
    assert payload["snapshot_id"] == payload["published_view"]["snapshot_id"]
    assert payload["snapshot_id"]

    # 4) 归档缺口如实上报
    assert "quote_volume_not_archived" in payload["gaps"]
    assert "volume_note" in payload
    assert payload["candles_used"] == 300


def test_real_assembly_path_exposes_history_assembly_version(monkeypatch):
    client = _patched_client(monkeypatch)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 200, response.text
    versions = response.json()["versions"]
    assert versions["history_assembly"].startswith("trading-workspace-")


def test_unverifiable_received_at_is_409_with_explicit_reason(monkeypatch):
    """归档行没有 created_at（无法核验接收时刻）→ 409，reason 必须明确。"""
    rows = _archive_rows(300)
    for row in rows:
        row["created_at"] = None
    client = _patched_client(monkeypatch, rows=rows)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "history_received_at_unverifiable"
    assert detail["message"]
    assert "history_received_at_unverifiable" in detail["message"]


def test_receive_clock_before_bar_close_is_409(monkeypatch):
    """**整批**归档写入时刻都早于各自收盘 → 无法证明任何一根"收盘事实可知" → 409。"""
    rows = _archive_rows(20)
    for index, row in enumerate(rows):
        # 每根都在开盘时刻就写库（形成期快照），归档无法证明收盘后的事实
        rows[index] = {**row, "created_at": row["ts_open"]}
    client = _patched_client(monkeypatch, rows=rows)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "history_received_at_unverifiable"
    assert detail["message"]


def test_single_unverifiable_bar_trims_the_suffix_instead_of_faking_a_gap(monkeypatch):
    """单根不可核验时不是 409，而是把窗口裁到可核验的连续后缀（不留假缺口）。"""
    rows = _archive_rows(20)
    rows[10] = {**rows[10], "created_at": rows[10]["ts_open"]}  # 第 11 根形成期快照
    client = _patched_client(monkeypatch, rows=rows)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 200, response.text
    structure = response.json()["structure"]
    assert structure["rows_loaded"] == 20
    assert structure["rows_unverifiable"] == 1
    assert structure["rows_used"] == 9  # 第 12-20 根
    assert structure["rows_before_window"] == 10
    assert "archive_window_trimmed" in response.json()["gaps"]


def test_mixed_archive_sources_are_409(monkeypatch):
    """同一次读取里出现两个 source → 混源被拒绝（不得拼成一条连续序列）。"""
    rows = _archive_rows(20)
    rows[5] = {**rows[5], "source": "gateio:futures.candlesticks"}
    client = _patched_client(monkeypatch, rows=rows)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "archive_source_not_uniform"


def test_unregistered_source_degrades_instead_of_409(monkeypatch):
    """来源未登记属能力边界：真实行情照常返回，结构如实标未确认 + 缺口码。

    2026-11-17：gateio:futures.candlesticks 已按适配器实际解析登记（生产库唯一
    归档来源），故未登记反例改用确实没有契约的来源。
    """
    rows = _archive_rows(300, source="binance:futures.klines")
    client = _patched_client(monkeypatch, rows=rows)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["structure_source"] == "unconfirmed"
    assert payload["structure"]["source"] == "unconfirmed"
    assert payload["structure"]["reason"] == "archive_source_not_registered"
    # 真实行情仍然呈现（不是空成功），只是没有结构 → 没有机会
    assert payload["candles_used"] == 300
    assert payload["opportunities"] == []
    assert "archive_source_not_registered" in payload["gaps"]


def test_versions_reports_real_structure_source(monkeypatch):
    """`/versions` 的 `structure_source` 必须是真实值，不再是硬编码 unconfirmed。"""
    client = _patched_client(monkeypatch, rows=_archive_rows(3))
    with client:
        response = client.get(
            "/api/v1/trading-workspace/versions",
            params={"instrument_id": "btc-usdt-perp"},
        )
    assert response.status_code == 200, response.text
    capabilities = response.json()["capabilities"]["crypto"]
    assert capabilities["structure_source"] == "swing_bridge"
    assert capabilities["bar_interval_duration_ms"]["h4"] == FOUR_HOURS_MS
    assert response.json()["history_assembly"].startswith("trading-workspace-")


def test_versions_degrades_structure_but_keeps_quotes_ready(monkeypatch):
    """来源未登记时：行情仍 ready（可显示真实数据），只有结构能力降级。"""
    client = _patched_client(monkeypatch, rows=_archive_rows(3, source="binance:futures.klines"))
    with client:
        response = client.get("/api/v1/trading-workspace/versions")
    assert response.status_code == 200, response.text
    capabilities = response.json()["capabilities"]["crypto"]
    assert capabilities["structure_source"] == "unconfirmed"
    assert capabilities["structure_reason"] == "archive_source_not_registered"
    # 结构能力不足不得把"有没有行情"也一票否决
    assert capabilities["daily"] is True
    assert "reason" not in capabilities


def test_versions_stays_unconfirmed_when_no_candles(monkeypatch):
    client = _patched_client(monkeypatch, rows=[])
    with client:
        response = client.get("/api/v1/trading-workspace/versions")
    assert response.status_code == 200, response.text
    capabilities = response.json()["capabilities"]["crypto"]
    assert capabilities["structure_source"] == "unconfirmed"
    assert capabilities["reason"] == "no_closed_candles"


def test_gateio_archive_source_is_registered_and_quote_basis_is_contracts():
    """生产库唯一归档来源 gateio:futures.candlesticks 必须有契约，且口径为合约张数。

    该来源未登记时真实请求恒降级 unconfirmed（永远产不出机会）——这是 P0#1 报告的
    阻塞项 #2。契约登记后仍需保证：成交量口径是 contracts，依赖成交量的派生指标
    （RVOL/AVWAP）继续不可用，不得把张数当币数。
    """
    from app.services.trading_workspace.history_assembly import ARCHIVE_SOURCE_CONTRACTS

    contract = ARCHIVE_SOURCE_CONTRACTS["gateio:futures.candlesticks"]
    assert contract.provider == "gateio"
    assert contract.volume_basis("SWAP") == "contracts"
    assert contract.quote_volume_archived is False
    assert "quanto_multiplier" in contract.notes
