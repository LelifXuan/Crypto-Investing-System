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

2026-11-17（P11 阻断项 #2）：新增 `/context` 端点（`market_context` / `events` 的
首个生产消费者）。该组测试钉住：as_of 解析与拒绝、块级 `availability=missing`
（缺发布时钟不标 ready）、按 instrument 过滤（BTC 不收到股票专属）、摘要 ≤3、
折叠项展开需显式参数。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import trading_workspace as endpoint_module
from app.main import create_app
from app.services.trading_workspace import context_adapter as adapter_module
from app.services.trading_workspace.events import macro_event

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
    """C71：traditional 非首批标的仍 409（缺来源不断言可交易）。

    默认标的 btc-usdt-perp 属 crypto 市场，traditional 下身份不符 →
    instrument_identity_incomplete；h4 假入口 → 400。
    """
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon},
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] in (
        "instrument_identity_incomplete",
        "traditional_calendar_not_integrated",
        "traditional_instrument_not_onboarded",
    )


def test_traditional_h4_has_no_fake_entry():
    """传统无 4h 假入口（G-U01）。"""
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": "h4"},
        )
    assert response.status_code == 400
    assert "traditional only supports weekly/daily" in response.json()["detail"]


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
# 2026-11-17：真实装配路径（P11 阻断项 #1；C71 发布读模型）
#
# C71 之后 GET 不再同步装配/计算：命中已发布快照直接返回发布体；
# 冷缺失建去重刷新任务并返回回执。同步装配语义由后台任务复用同一装配层，
# 装配拒绝口径仍由 test_trading_workspace_history_assembly.py 钉住。
# ---------------------------------------------------------------------------


def _published_body() -> dict:
    """构造一份已发布机会视图体（WorkspaceResult.as_dict 形状子集）。"""
    return {
        "snapshot_id": "snap-test-001",
        "structure_source": "swing_bridge",
        "opportunities": [
            {
                "opportunity_id": "opp-1",
                "episode_id": "ep-1",
                "market": "crypto",
                "primary_horizon": "h4",
                "direction": "long",
                "setup": "trend_pullback",
                "state": "active",
                "trigger": {
                    "entry_zone_low": "100",
                    "entry_zone_high": "101",
                    "chase_limit": "102",
                    "target": "110",
                },
                "invalidation": {"level": "99", "reason": "swing_break"},
            }
        ],
        "published_view": {"snapshot_id": "snap-test-001"},
        "gaps": ["quote_volume_not_archived"],
        "candles_used": 300,
        "structure": {"source": "swing_bridge", "bar_interval": "4h"},
        "versions": {
            "service": "trading-workspace-service-v1",
            "setups": "trend-pullback-v1",
            "features": "features-v1",
            "projection": "projection-v1",
            "history_assembly": "trading-workspace-history-assembly-v1",
        },
    }


def _served_view(*, market: dict | None, served_from: str = "live") -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        is_success=True,
        market=market,
        served_from=served_from,
        published_at="2026-01-01T00:00:00+00:00",
        snapshot_id=(market or {}).get("snapshot_id"),
    )


def _receipt() -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        job_id="twjob_test001",
        status="queued",
        phase="queued",
        progress=0,
        dedupe_key="dedupe-test",
        view_key="btc-usdt-perp|h4|crypto_h4",
    )


def test_published_hit_returns_body_without_compute(monkeypatch):
    """命中已发布快照：GET 直接返回发布体，不做同步装配/计算。"""
    from app.services.trading_workspace import publication as pub_module

    async def fake_served_view(self, view_key):
        assert view_key == "btc-usdt-perp|h4|crypto_h4"
        return _served_view(market=_published_body())

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client = _patched_client(monkeypatch)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4", "instrument_id": "btc-usdt-perp"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    # 发布体原样返回 + 端点上下文
    assert payload["snapshot_id"] == "snap-test-001"
    assert payload["snapshot_id"] == payload["published_view"]["snapshot_id"]
    assert len(payload["opportunities"]) >= 1
    assert payload["market"] == "crypto"
    assert payload["horizon"] == "h4"
    assert payload["instrument_id"] == "btc-usdt-perp"
    assert payload["served_from"] == "live"


def test_cold_missing_enqueues_refresh_and_returns_receipt(monkeypatch):
    """冷缺失：GET 建去重刷新任务并返回回执，不同步计算、不写 409。"""
    from app.services.trading_workspace import publication as pub_module

    requested: list = []

    async def fake_served_view(self, view_key):
        return _served_view(market=None, served_from="none")

    async def fake_request(self, scope, compute):
        requested.append(scope)
        assert scope.instrument_id == "btc-usdt-perp"
        assert scope.horizon == "h4"
        assert scope.view_key == "btc-usdt-perp|h4|crypto_h4"
        return _receipt()

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "request", fake_request)
    client = _patched_client(monkeypatch, rows=_archive_rows(300))
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4", "instrument_id": "btc-usdt-perp"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["availability"] == "refreshing"
    assert payload["opportunities"] == []
    assert payload["job_id"] == "twjob_test001"
    assert payload["job_status"] == "queued"
    assert payload["dedupe_key"] == "dedupe-test"
    assert payload["view_key"] == "btc-usdt-perp|h4|crypto_h4"
    assert requested, "冷缺失必须入队后台任务"


def test_cold_missing_without_candles_still_enqueues_with_cold_input(monkeypatch):
    """无已闭合 K 线：仍入队（cold input 标记），任务失败回执由后台落库。"""
    from app.services.trading_workspace import publication as pub_module

    requested: list = []

    async def fake_served_view(self, view_key):
        return _served_view(market=None, served_from="none")

    async def fake_request(self, scope, compute):
        requested.append(scope)
        return _receipt()

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "request", fake_request)
    client = _patched_client(monkeypatch, rows=[])
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "h4", "instrument_id": "btc-usdt-perp"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["availability"] == "refreshing"
    assert payload["job_id"] == "twjob_test001"
    assert requested[0].input_version == "cold:no_closed_candles"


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


# ---------------------------------------------------------------------------
# 2026-11-17：`/context` 端点（P11 阻断项 #2 接线）
# ---------------------------------------------------------------------------

CONTEXT_AS_OF = datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)


def _observation_row(*, indicator_key: str, value: str):
    """构造 indicator_observations 行（列名与 ORM 一致；**无发布时钟**）。"""
    from types import SimpleNamespace

    return SimpleNamespace(
        observation_id=f"obs-{indicator_key}",
        indicator_key=indicator_key,
        category="macro",
        observation_ts=CONTEXT_AS_OF - timedelta(hours=6),
        inserted_at=CONTEXT_AS_OF - timedelta(hours=5),
        effective_start_ts=None,
        effective_end_ts=None,
        value_num=Decimal(value),
        value_text=None,
        value_json={},
        source_provider="gateio_rwa",
        source_ref=f"gateio_rwa:{indicator_key}",
        is_preliminary=False,
    )


def _empty_inputs() -> adapter_module.ContextInputs:
    return adapter_module.ContextInputs(
        readings=adapter_module.macro_readings_from_observations(
            [], units=adapter_module.declared_units()
        ),
        events=adapter_module.EventBatch(records=(), rejected=(), rows_read=0),
        news=adapter_module.NewsBatch(
            references=(), rejected=(), excluded_after_as_of=0, rows_read=0, limit=3
        ),
    )


def _with_readings(readings) -> adapter_module.ContextInputs:
    base = _empty_inputs()
    return adapter_module.ContextInputs(readings=readings, events=base.events, news=base.news)


def _with_events(events) -> adapter_module.ContextInputs:
    base = _empty_inputs()
    return adapter_module.ContextInputs(readings=base.readings, events=events, news=base.news)


def _widen_news_limit(inputs: adapter_module.ContextInputs) -> adapter_module.ContextInputs:
    news = inputs.news
    return adapter_module.ContextInputs(
        readings=inputs.readings,
        events=inputs.events,
        news=adapter_module.NewsBatch(
            references=news.references,
            rejected=news.rejected,
            excluded_after_as_of=news.excluded_after_as_of,
            rows_read=news.rows_read,
            limit=adapter_module.EXPANDED_NEWS_LIMIT,
        ),
    )


def _context_client(monkeypatch, *, inputs=None, instrument=None) -> TestClient:
    """把目录身份与三个输入批次注入端点（不读生产库）。

    ``instrument`` 显式给出时原样返回；否则只有 ``btc-usdt-perp`` 命中目录，
    其他 id 返回 None（模拟"目录里没有/身份不全"），使拒绝分支可测。
    """

    async def fake_instrument(session, market, instrument_id):
        if instrument is not None:
            return instrument
        return _instrument() if instrument_id == "btc-usdt-perp" else None

    async def fake_inputs(session, *, instrument, as_of, include_full_timeline):
        selected = inputs if inputs is not None else _empty_inputs()
        if include_full_timeline:
            return _widen_news_limit(selected)
        return selected

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_context_inputs", fake_inputs)
    return _client()


def test_context_endpoint_returns_three_groups_and_missing_when_no_data(monkeypatch):
    """无数据 ⇒ 三组仍在、每组 ≤3、块级 missing + 原因；不填零、不空成功。"""
    client = _context_client(monkeypatch)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/context",
            params={"market": "crypto", "horizon": "daily", "as_of": CONTEXT_AS_OF.isoformat()},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["availability"] == "missing"
    groups = payload["environment"]["groups"]
    assert [group["group_id"] for group in groups] == [
        "liquidity_rates",
        "inflation_labor",
        "risk_appetite",
    ]
    for group in groups:
        assert len(group["core_values"]) <= 3
        for item in group["core_values"]:
            assert item["value"] is None
            assert item["availability"] in {"missing", "unavailable"}
            assert item["missing_reason"]
    assert payload["summary_budget"] == {
        "core_values_per_group": 3,
        "events": 3,
        "news_references": 3,
        "full_timeline_requested": False,
    }
    assert payload["as_of_source"] == "query_parameter"
    assert payload["bar_interval"] == "1d"
    assert payload["profile_id"] == "crypto_daily"


def test_context_endpoint_marks_publication_clock_gap_not_ready(monkeypatch):
    """观测有值但无发布时钟：必须 `publication_clock_unverifiable`，不得 ready。"""
    readings = adapter_module.macro_readings_from_observations(
        [_observation_row(indicator_key="vix", value="19.03")],
        units=adapter_module.declared_units(),
    )
    client = _context_client(monkeypatch, inputs=_with_readings(readings))
    with client:
        response = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat()},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    vix = next(
        item
        for group in payload["environment"]["groups"]
        for item in group["core_values"]
        if item["key"] == "vix"
    )
    assert vix["availability"] == "missing"
    assert vix["missing_reason"] == adapter_module.PUBLICATION_CLOCK_UNVERIFIABLE
    assert vix["value"] is None
    assert payload["availability"] == "missing"
    assert adapter_module.PUBLICATION_CLOCK_UNVERIFIABLE in payload["gaps"]
    assert payload["adapter"]["macro"]["status"] == "no_verifiable_publication_clock"


def test_context_endpoint_rejects_naive_as_of(monkeypatch):
    """naive as_of 一律 400（不按本地时区猜测）；缺省时用墙钟并如实标注。"""
    client = _context_client(monkeypatch)
    with client:
        naive = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": "2026-11-17T09:00:00"},
        )
        bad = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": "not-a-timestamp"},
        )
        wall_clock = client.get("/api/v1/trading-workspace/context")
    assert naive.status_code == 400
    assert naive.json()["detail"]["code"] == "as_of_timezone_required"
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "as_of_unparsable"
    assert wall_clock.status_code == 200, wall_clock.text
    assert wall_clock.json()["as_of_source"] == "request_wall_clock"


def test_context_endpoint_filters_events_by_instrument_asset(monkeypatch):
    """BTC 视图不出现股票专属通道（跨资产泄漏 0 次）；事件本身仍进时间线。"""
    record = macro_event(
        publisher="bls",
        subject="US",
        reference_period="2026-10",
        metric="us_cpi",
        source_id="macro_event_calendar",
        source_record_id="mec-1",
        role="release",
        event_time=CONTEXT_AS_OF - timedelta(days=3),
        available_at=CONTEXT_AS_OF - timedelta(days=2),
        received_at=CONTEXT_AS_OF - timedelta(days=2),
        values={"actual": Decimal("2.9")},
    )
    events = adapter_module.EventBatch(records=(record,), rejected=(), rows_read=1)
    client = _context_client(monkeypatch, inputs=_with_events(events))
    with client:
        response = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat()},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    channels = [item["channel"] for item in payload["asset_conditionals"]["impacts"]]
    assert "equity_risk_premium" not in channels
    # 端点不注册 impact_rules：逐资产结论为空，缺口透明而不是继承别的资产
    assert payload["asset_conditionals"]["impacts"] == []
    assert payload["asset"] == "BTC"
    assert payload["event_timeline"]["summary_count"] == 1


def test_context_endpoint_event_summary_never_exceeds_three(monkeypatch):
    records = tuple(
        macro_event(
            publisher="bls",
            subject="US",
            reference_period=f"2026-{index:02d}",
            metric="us_cpi",
            source_id="macro_event_calendar",
            source_record_id=f"mec-{index}",
            role="release",
            event_time=CONTEXT_AS_OF - timedelta(days=index),
            available_at=CONTEXT_AS_OF - timedelta(days=index),
            received_at=CONTEXT_AS_OF - timedelta(days=index),
            values={"actual": Decimal("2.9")},
        )
        for index in range(1, 8)
    )
    events = adapter_module.EventBatch(records=records, rejected=(), rows_read=7)
    client = _context_client(monkeypatch, inputs=_with_events(events))
    with client:
        default = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat()},
        )
        expanded = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat(), "include_full_timeline": "true"},
        )
    assert default.status_code == 200, default.text
    timeline = default.json()["event_timeline"]
    assert len(timeline["summary_events"]) <= 3
    assert timeline["all_events"] is None
    assert expanded.status_code == 200, expanded.text
    expanded_timeline = expanded.json()["event_timeline"]
    assert len(expanded_timeline["summary_events"]) <= 3
    assert expanded_timeline["all_events"] is not None
    assert len(expanded_timeline["all_events"]) >= len(expanded_timeline["summary_events"])
    assert expanded.json()["summary_budget"]["full_timeline_requested"] is True


def test_context_endpoint_folded_values_require_explicit_flag(monkeypatch):
    """折叠项默认不下发值；显式 include_folded_values 才展开（且字段集合完整）。"""
    client = _context_client(monkeypatch)
    with client:
        default = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat()},
        )
        expanded = client.get(
            "/api/v1/trading-workspace/context",
            params={"as_of": CONTEXT_AS_OF.isoformat(), "include_folded_values": "true"},
        )
    assert default.status_code == 200, default.text
    for group in default.json()["environment"]["groups"]:
        assert group["expanded"] is False
        assert group["folded_values"] is None
        assert group["folded_keys"]  # 键名恒下发
    for group in expanded.json()["environment"]["groups"]:
        assert group["expanded"] is True
        assert group["folded_values"]
        for item in group["folded_values"]:
            assert set(item) >= {
                "key",
                "unit",
                "availability",
                "missing_reason",
                "event_time",
                "available_at",
                "received_at",
                "source",
            }


def test_context_endpoint_refuses_traditional_and_bad_instrument(monkeypatch):
    client = _context_client(monkeypatch)
    with client:
        traditional = client.get(
            "/api/v1/trading-workspace/context",
            params={"market": "traditional", "horizon": "daily"},
        )
        unknown = client.get(
            "/api/v1/trading-workspace/context",
            params={"instrument_id": "unknown-x"},
        )
    assert traditional.status_code == 409
    assert traditional.json()["detail"]["code"] in (
        "traditional_calendar_not_integrated",
        "traditional_instrument_not_onboarded",
        "instrument_identity_incomplete",
    )
    assert unknown.status_code == 409
    assert unknown.json()["detail"]["code"] == "instrument_identity_incomplete"


def test_published_hit_is_adapted_to_frontend_contract_arrays():
    """R1：命中发布时补 published_views[]/instruments[]，前端不再空标的/空视图。

    发布存储格式（单 published_view）不动；GET 出口适配。
    """
    from app.api.v1.endpoints.trading_workspace import _adapt_published_to_contract
    from app.schemas.trading_workspace import Instrument, Market

    instrument = Instrument(
        instrument_id="btc-usdt-perp",
        market=Market.CRYPTO,
        asset="BTC",
        venue="OKX",
        product="spot",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("1"),
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.0001"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    body = {
        "snapshot_id": "snap-1",
        "published_view": {"snapshot_id": "snap-1", "system_availability": "ready"},
        "opportunities": [{"opportunity_id": "o1"}],
    }
    out = _adapt_published_to_contract(
        dict(body), instrument=instrument, market="crypto", horizon="daily"
    )
    assert len(out["instruments"]) == 1
    assert out["instruments"][0]["instrument_id"] == "btc-usdt-perp"
    assert len(out["published_views"]) == 1
    assert out["published_views"][0]["snapshot_id"] == "snap-1"
    assert len(out["opportunities"]) == 1
    assert out["contract_version"]
    assert out["market"] == "crypto"


def test_refresh_job_endpoint_reads_published_task_store(monkeypatch):
    """R2：公开任务查询读 tw_refresh_job（不读内存服务）。

    回执含终态 snapshot_id/error，前端 success 后重读 GET，failed 读业务原因。
    """
    from app.services.trading_workspace import publication as pub_module

    async def fake_receipt(self, job_id):
        assert job_id == "twjob_test001"
        from types import SimpleNamespace

        return SimpleNamespace(
            job_id="twjob_test001",
            status="success",
            phase="completed",
            progress=100,
            dedupe_key="dedupe-test",
            view_key="btc-usdt-perp|h4|crypto_h4",
            input_version="okx:history-candles:3:1",
            input_sequence=1,
            snapshot_id="snap-1",
            error_code=None,
            error=None,
            is_terminal=True,
        )

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "receipt", fake_receipt)
    client = _patched_client(monkeypatch, rows=[])
    with client:
        response = client.get("/api/v1/trading-workspace/opportunities/refresh/twjob_test001")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["job_id"] == "twjob_test001"
    assert payload["status"] == "success"
    assert payload["snapshot_id"] == "snap-1"
    assert payload["is_terminal"] is True


def test_refresh_job_endpoint_404_for_unknown_job(monkeypatch):
    from app.services.trading_workspace import publication as pub_module

    async def fake_receipt(self, job_id):
        return None

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "receipt", fake_receipt)
    client = _patched_client(monkeypatch, rows=[])
    with client:
        response = client.get("/api/v1/trading-workspace/opportunities/refresh/nope")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "refresh_job_not_found"


def test_judgments_endpoint_returns_retained_and_evolution(monkeypatch):
    """J1 演变查询：留存记录 + 基于当前 K 线的触发/失效/目标状态（读操作）。"""
    from app.services.trading_workspace import publication as pub_module

    judgments = [
        {
            "judgment_id": "snap-1#opp-1",
            "snapshot_id": "snap-1",
            "view_key": "btc-usdt-perp|daily|crypto_daily",
            "instrument_id": "btc-usdt-perp",
            "horizon": "daily",
            "opportunity_id": "opp-1",
            "episode_id": "ep-1",
            "direction": "long",
            "setup": "trend_pullback",
            "state": "active",
            "trigger_json": '{"entry_zone_low": "100", "entry_zone_high": "101", "target": "110"}',
            "invalidation_json": '{"protective_stop": "99"}',
            "as_of": "2026-11-17T00:00:00+00:00",
            "published_at": "2026-11-17T00:00:01+00:00",
        }
    ]

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *args, **kwargs):

            class R:
                def mappings(self):
                    return self

                def all(self):
                    return judgments

            return R()

    class FakeDB:
        def session(self):
            return FakeSession()

        async def writer_session(self):
            return FakeSession()

    class _FakeStore:
        database = FakeDB()

        async def ensure_schema(self):
            return None

        async def read_published(self, view_key):
            return None

    class _FakeService:
        store = _FakeStore()

        async def receipt(self, job_id):
            return None

    monkeypatch.setattr(pub_module, "WorkspaceRefreshService", lambda: _FakeService())

    async def fake_candles(session, instrument_id, interval, limit):
        from decimal import Decimal as D

        return [
            {"high": D("105"), "low": D("100.5"), "ts_open": "2026-11-17T00:00:00+00:00"},
            {"high": D("112"), "low": D("104"), "ts_open": "2026-11-18T00:00:00+00:00"},
        ]

    client = _patched_client(monkeypatch, rows=[])
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities/opp-1/judgments",
            params={"instrument_id": "btc-usdt-perp", "horizon": "daily"},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["opportunity_id"] == "opp-1"
    assert len(payload["judgments"]) == 1
    evo = payload["evolution"]
    assert evo["bars_checked"] == 2
    # 第一根进入区间（触发），第二根达到目标；止损 99 未触及。
    assert evo["ever_triggered"] is True
    assert evo["ever_invalidated"] is False
    assert evo["ever_target_reached"] is True


def test_plan_save_replay_conflict_and_lifecycle(monkeypatch, tmp_path):
    """U2 闭环：保存→同key重放→异payload冲突→读回→预留→重复预留拒→释放→重释放回放。"""
    from app.services.trading_workspace.publication import WorkspaceRefreshService

    svc_holder = {}

    async def seed():
        from app.core.config import settings
        from app.core.db import DatabaseManager

        mgr = DatabaseManager()
        monkeypatch.setattr(
            settings, "database_url", f"sqlite+aiosqlite:///{tmp_path.as_posix()}/u2.db"
        )
        await mgr.connect()
        try:
            svc = WorkspaceRefreshService(database=mgr)
        finally:
            pass
        svc_holder["svc"] = svc
        svc_holder["mgr"] = mgr
        await svc.store.ensure_schema()
        async with svc.store.database.writer_session() as s:
            from sqlalchemy import text as _text

            await s.execute(
                _text(
                    "INSERT OR IGNORE INTO tw_judgment (judgment_id, snapshot_id, "
                    "view_key, instrument_id, horizon, opportunity_id, state, "
                    "trigger_json, invalidation_json, as_of, published_at) VALUES "
                    "('snap-1#opp-1','snap-1','btc-usdt-perp|daily|crypto_daily',"
                    "'btc-usdt-perp','daily','opp-1','active','{}','{}',"
                    "'2026-11-17T00:00:00+00:00','2026-11-17T00:00:01+00:00')"
                )
            )
        monkeypatch.setattr(endpoint_module, "_refresh_service_override", svc)

    import asyncio

    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(seed())
    client = _patched_client(monkeypatch, rows=_archive_rows(300))
    # _patched_client 内部 mock _instrument_contract；seed 已用独立库，无需 db_manager。
    with client:
        base = {
            "instrument_id": "btc-usdt-perp",
            "horizon": "daily",
            "opportunity_id": "opp-1",
            "snapshot_id": "snap-1",
            "direction": "long",
            "amount": "1000",
        }
        r1 = client.post(
            "/api/v1/trading-workspace/plans",
            json={**base, "idempotency_key": "k-001"},
        )
        assert r1.status_code == 200, r1.text
        pid = r1.json()["plan_id"]
        # 同 key 同 payload → 回放。
        r2 = client.post(
            "/api/v1/trading-workspace/plans",
            json={**base, "idempotency_key": "k-001"},
        )
        assert r2.json()["replayed"] is True
        assert r2.json()["plan_id"] == pid
        # 同 key 不同 payload → 冲突。
        r3 = client.post(
            "/api/v1/trading-workspace/plans",
            json={**base, "idempotency_key": "k-001", "amount": "2000"},
        )
        assert r3.status_code == 409
        # 读回。
        assert client.get(f"/api/v1/trading-workspace/plans/{pid}").status_code == 200
        # 预留 → 重复预留拒 → 释放 → 重释放回放。
        assert client.post(f"/api/v1/trading-workspace/plans/{pid}/reserve").status_code == 200
        assert client.post(f"/api/v1/trading-workspace/plans/{pid}/reserve").status_code == 409
        rel = client.post(f"/api/v1/trading-workspace/plans/{pid}/release")
        assert rel.status_code == 200
        rel2 = client.post(f"/api/v1/trading-workspace/plans/{pid}/release")
        assert rel2.json()["replayed"] is True
