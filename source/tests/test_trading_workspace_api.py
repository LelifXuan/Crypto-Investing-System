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


@pytest.fixture(autouse=True)
def _mock_refresh_enqueue_for_sessionless_reads(monkeypatch):
    # Endpoint tests inject published heads and no DB session. Keep task creation
    # isolated; integration fixtures have their own initialized database.
    from app.services.trading_workspace.publication import WorkspaceRefreshService

    original = WorkspaceRefreshService.request

    async def request(self, scope, compute, **kwargs):
        if self.database._session_factory is None:
            from types import SimpleNamespace

            return SimpleNamespace(**vars(_receipt()), error_code=None)
        return await original(self, scope, compute, **kwargs)

    monkeypatch.setattr(WorkspaceRefreshService, "request", request)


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


def test_retired_crypto_instrument_cannot_schedule_a_workspace_refresh(monkeypatch):
    params = {"market": "crypto", "instrument_id": "bnb-usdt-perp"}
    # Simulate a historical catalog that still contains a valid identity.
    with _patched_client(monkeypatch) as client:
        versions = client.get("/api/v1/trading-workspace/versions", params=params).json()
        assert params["instrument_id"] not in versions["instruments"]["crypto"]
        crypto = versions["capabilities"]["crypto"]
        assert crypto["reason"] == "instrument_retired"
        assert not any(crypto[h] for h in ("weekly", "daily", "h4"))
        response = client.get("/api/v1/trading-workspace/opportunities", params=params)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "instrument_retired"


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


def _served_view(
    *, market: dict | None, served_from: str = "live", input_version: str | None = None
) -> object:
    """已发布头替身。

    ``input_version`` 必须显式给出时才声明；``None`` 表示"头没有输入版本"，
    端点会判为落后并触发 R4 后台追新（测试若不想要这个副作用就传匹配值）。
    """
    from types import SimpleNamespace

    return SimpleNamespace(
        is_success=True,
        market=market,
        served_from=served_from,
        published_at="2026-01-01T00:00:00+00:00",
        snapshot_id=(market or {}).get("snapshot_id"),
        input_version=input_version,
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


def _probe_daily_rows(source=SOURCE_KEY):
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = _archive_rows(3, bar_interval="1d", source=source)
    for index, row in enumerate(rows):
        row["ts_open"] = now - timedelta(days=3 - index)
        row["created_at"] = row["ts_open"] + timedelta(days=1)
    return rows


def test_versions_reports_real_structure_source(monkeypatch):
    """`/versions` 的 `structure_source` 必须是真实值，不再是硬编码 unconfirmed。"""
    client = _patched_client(monkeypatch, rows=_probe_daily_rows())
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
    client = _patched_client(monkeypatch, rows=_probe_daily_rows(source="binance:futures.klines"))
    with client:
        response = client.get("/api/v1/trading-workspace/versions")
    assert response.status_code == 200, response.text
    capabilities = response.json()["capabilities"]["crypto"]
    assert capabilities["structure_source"] == "unconfirmed"
    assert capabilities["structure_reason"] == "archive_source_not_registered"
    # 结构能力不足不得把"有没有行情"也一票否决
    assert capabilities["daily"] is True
    assert "reason" not in capabilities["local_periods"]["daily"]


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
            {
                "high": D("105"),
                "low": D("100.5"),
                "close": D("104"),
                "source": "fixture",
                "created_at": "2026-11-18T00:00:01Z",
                "ts_open": "2026-11-17T00:00:00+00:00",
            },
            {
                "high": D("112"),
                "low": D("104"),
                "close": D("111"),
                "source": "fixture",
                "created_at": "2026-11-19T00:00:01Z",
                "ts_open": "2026-11-18T00:00:00+00:00",
            },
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


# ---------------------------------------------------------------------------
# U2 研究计划闭环：保存 → 读回 → 预留 → 释放
#
# 这组测试钉住的是**冻结合同**，不是实现细节：
#   1. 冻结条件必须能原样读回（不可读回的"计划"无法审计）；
#   2. 同 key 同 payload 重放原回执、同 key 异 payload 409，两者都零副作用；
#   3. 几何非法必须显式拒绝（不静默调价）；
#   4. 预留必须真的扣减可用预算（Decimal 精确值），重复预留不双扣；
#   5. 释放必须精确退还，重复释放不双退；
#   6. 预算口径不符时零副作用。
# ---------------------------------------------------------------------------

U2_BUDGET = "trading-workspace-budget-v1"


class _U2Harness:
    """一个独立 SQLite 库 + 一个已注入端点的 WorkspaceRefreshService。"""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch

    def __enter__(self):
        import asyncio

        from app.services.trading_workspace.publication import WorkspaceRefreshService

        async def seed():
            from app.core.config import settings
            from app.core.db import DatabaseManager

            mgr = DatabaseManager()
            self.monkeypatch.setattr(
                settings,
                "database_url",
                f"sqlite+aiosqlite:///{self.tmp_path.as_posix()}/u2.db",
            )
            await mgr.connect()
            svc = WorkspaceRefreshService(database=mgr)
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
            self.svc = svc
            self.mgr = mgr

        asyncio.run(seed())
        self.monkeypatch.setattr(endpoint_module, "_refresh_service_override", self.svc)
        self.client = _patched_client(self.monkeypatch, rows=_archive_rows(300))
        self.client.__enter__()
        return self

    def __exit__(self, *exc_info):
        import asyncio

        self.client.__exit__(*exc_info)
        self.monkeypatch.setattr(endpoint_module, "_refresh_service_override", None)
        try:
            asyncio.run(self.mgr.disconnect())
        except Exception:  # noqa: BLE001 — 清理失败不掩盖测试结论
            pass
        return False

    # -- 便捷断言 -------------------------------------------------------

    def plan_count(self) -> int:
        import asyncio

        from sqlalchemy import text as _text

        async def count():
            async with self.svc.store.database.session() as session:
                return int(
                    (await session.execute(_text("SELECT COUNT(*) FROM tw_plan"))).scalar() or 0
                )

        return asyncio.run(count())

    def ledger_count(self, *, kind: str | None = None) -> int:
        import asyncio

        from sqlalchemy import text as _text

        async def count():
            async with self.svc.store.database.session() as session:
                if kind is None:
                    query = _text("SELECT COUNT(*) FROM tw_plan_ledger")
                    raw = await session.execute(query)
                else:
                    query = _text("SELECT COUNT(*) FROM tw_plan_ledger WHERE kind = :kind")
                    raw = await session.execute(query, {"kind": kind})
                return int(raw.scalar() or 0)

        return asyncio.run(count())

    def ledger_rows(self, plan_id: str) -> list[dict]:
        import asyncio

        from sqlalchemy import text as _text

        async def rows():
            async with self.svc.store.database.session() as session:
                return [
                    dict(row)
                    for row in (
                        await session.execute(
                            _text(
                                "SELECT kind, risk_amount_text, margin_amount_text "
                                "FROM tw_plan_ledger WHERE plan_id = :pid "
                                "ORDER BY budget_revision"
                            ),
                            {"pid": plan_id},
                        )
                    )
                    .mappings()
                    .all()
                ]

        return asyncio.run(rows())

    def declare_budget(self, total: str = "10000", *, horizon: str = "daily") -> dict:
        response = self.client.post(
            "/api/v1/trading-workspace/plans/budget",
            json={"horizon": horizon, "market": "crypto", "total": total},
        )
        assert response.status_code == 200, response.text
        return response.json()


def _u2_plan_payload(**overrides) -> dict:
    """一份合法的多头研究计划 payload（100~101 入场，99 止损，110/115 目标）。"""
    base = {
        "instrument_id": "btc-usdt-perp",
        "horizon": "daily",
        "market": "crypto",
        "opportunity_id": "opp-1",
        "snapshot_id": "snap-1",
        "direction": "long",
        "amount": "1000",
        "entry_zone_low": "100",
        "entry_zone_high": "101",
        "protective_stop": "99",
        "targets": ["110", "115"],
        "costs": {"entry_fee_rate": "0.0005", "exit_fee_rate": "0.0005"},
    }
    base.update(overrides)
    return base


def test_plan_roundtrip_preserves_frozen_conditions(monkeypatch, tmp_path):
    """保存 → 读回：冻结几何/目标/费用逐字段一致（金额一律精确字符串）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-roundtrip"},
        )
        assert created.status_code == 200, created.text
        body = created.json()
        plan_id = body["plan_id"]
        assert body["replayed"] is False
        assert body["status"] == "draft"
        # 研究计划不是实账订单：这两个字段是硬约束。
        assert body["research_only"] is True
        assert body["execution_authority"] == "none"

        read_back = h.client.get(f"/api/v1/trading-workspace/plans/{plan_id}")
        assert read_back.status_code == 200, read_back.text
        plan = read_back.json()
        assert plan["plan_id"] == plan_id
        assert plan["instrument_id"] == "btc-usdt-perp"
        assert plan["market"] == "crypto"
        assert plan["horizon"] == "daily"
        assert plan["direction"] == "long"
        assert plan["amount"] == "1000"
        assert plan["entry_zone_low"] == "100"
        assert plan["entry_zone_high"] == "101"
        assert plan["protective_stop"] == "99"
        assert plan["targets"] == ["110", "115"]
        assert plan["costs"] == {"entry_fee_rate": "0.0005", "exit_fee_rate": "0.0005"}
        assert plan["geometry_frozen"] is True
        assert plan["budget_version"] == U2_BUDGET
        assert plan["payload_sha256"]


def test_plan_same_key_same_payload_replays_original_receipt(monkeypatch, tmp_path):
    """同 key 同 payload → 同一 plan_id、行数不变、无副作用。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        payload = {**_u2_plan_payload(), "idempotency_key": "k-replay"}
        first = h.client.post("/api/v1/trading-workspace/plans", json=payload)
        assert first.status_code == 200, first.text
        second = h.client.post("/api/v1/trading-workspace/plans", json=payload)
        assert second.status_code == 200, second.text
        assert second.json()["plan_id"] == first.json()["plan_id"]
        assert second.json()["replayed"] is True
        assert h.plan_count() == 1
        # 语义等价写法（"1000.0" vs "1000"）必须判为同一 payload，而不是冲突。
        equivalent = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**payload, "amount": "1000.0"},
        )
        assert equivalent.status_code == 200, equivalent.text
        assert equivalent.json()["replayed"] is True
        assert h.plan_count() == 1


def test_plan_same_key_different_payload_conflicts_with_zero_side_effects(monkeypatch, tmp_path):
    """同 key 不同 payload → 409；不新建行、不改原行。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        payload = {**_u2_plan_payload(), "idempotency_key": "k-conflict"}
        first = h.client.post("/api/v1/trading-workspace/plans", json=payload)
        assert first.status_code == 200, first.text
        plan_id = first.json()["plan_id"]

        # 只改止损（金额不变）也必须判为不同 payload —— 否则新意图被静默吞掉。
        conflict = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**payload, "protective_stop": "98"},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["detail"]["code"] == "plan_idempotency_conflict"
        assert h.plan_count() == 1
        # 原行未被改写。
        read_back = h.client.get(f"/api/v1/trading-workspace/plans/{plan_id}").json()
        assert read_back["protective_stop"] == "99"


def test_plan_illegal_geometry_rejected_with_reason_and_no_row(monkeypatch, tmp_path):
    """几何非法 → 400 + 稳定原因码，且**不建行**、不静默调价。"""
    cases = [
        # 入场区倒置
        ({"entry_zone_low": "101", "entry_zone_high": "100"}, "plan_geometry_entry_zone_inverted"),
        # 止损正好落在入场区内部
        ({"protective_stop": "100.5"}, "plan_geometry_stop_inside_entry_zone"),
        # 多头止损不在入场下方且仍在区内边界
        ({"protective_stop": "100"}, "plan_geometry_stop_inside_entry_zone"),
        # 目标不在有利侧（低于入场区上沿）
        ({"targets": ["100.5"]}, "plan_geometry_target_not_beyond_entry"),
        # 目标顺序反了
        ({"targets": ["115", "110"]}, "plan_geometry_targets_unordered"),
        # 方向缺失
        ({"direction": ""}, "plan_direction_required"),
        # 缺少几何
        ({"protective_stop": ""}, "plan_geometry_required"),
    ]
    with _U2Harness(tmp_path, monkeypatch) as h:
        for index, (override, expected_code) in enumerate(cases):
            response = h.client.post(
                "/api/v1/trading-workspace/plans",
                json={**_u2_plan_payload(**override), "idempotency_key": f"k-geo-{index}"},
            )
            assert response.status_code == 400, (override, response.text)
            assert response.json()["detail"]["code"] == expected_code, (override, response.text)
        assert h.plan_count() == 0


def test_plan_short_geometry_mirror_is_enforced(monkeypatch, tmp_path):
    """空头几何镜像：止损在上方、目标在下方且降序。"""
    short = _u2_plan_payload(
        direction="short",
        entry_zone_low="100",
        entry_zone_high="101",
        protective_stop="105",
        targets=["95", "90"],
    )
    with _U2Harness(tmp_path, monkeypatch) as h:
        ok = h.client.post(
            "/api/v1/trading-workspace/plans", json={**short, "idempotency_key": "k-short-ok"}
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["direction"] == "short"
        read_back = h.client.get(f"/api/v1/trading-workspace/plans/{ok.json()['plan_id']}")
        assert read_back.json()["targets"] == ["95", "90"]
        # 空头止损放在入场下方 → 拒绝
        bad_stop = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**short, "protective_stop": "99", "idempotency_key": "k-short-bad-stop"},
        )
        assert bad_stop.status_code == 400, bad_stop.text
        assert bad_stop.json()["detail"]["code"] == "plan_geometry_short_stop_not_above_entry"
        # 空头目标在入场上方 → 拒绝
        bad_target = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**short, "targets": ["105"], "idempotency_key": "k-short-bad-target"},
        )
        assert bad_target.status_code == 400, bad_target.text
        assert bad_target.json()["detail"]["code"] == "plan_geometry_target_not_beyond_entry"


def test_reserve_decrements_available_budget_by_exact_decimal(monkeypatch, tmp_path):
    """预留 → 可用预算按精确 Decimal 减少；重复预留不双扣。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        declared = h.declare_budget("10000")
        assert declared["total"] == "10000"
        assert declared["available_risk"] == "10000"
        assert declared["available_margin"] == "10000"

        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-reserve"},
        )
        assert created.status_code == 200, created.text
        plan_id = created.json()["plan_id"]

        reserved = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/reserve")
        assert reserved.status_code == 200, reserved.text
        body = reserved.json()
        assert body["status"] == "reserved"
        assert body["replayed"] is False
        assert body["budget_after"]["reserved_risk"] == "1000"
        assert body["budget_after"]["reserved_margin"] == "1000"
        assert body["budget_after"]["available_risk"] == "9000"
        assert body["budget_after"]["available_margin"] == "9000"

        # 重复预留：幂等重放（200 + replayed=True），不再消耗。
        again = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/reserve")
        assert again.status_code == 200, again.text
        assert again.json()["replayed"] is True
        assert again.json()["budget_after"]["reserved_risk"] == "1000"
        assert again.json()["budget_after"]["available_risk"] == "9000"
        assert h.ledger_count(kind="reserve") == 1
        assert h.ledger_count(kind="release") == 0


def test_reserve_uses_explicit_amounts_and_rejects_over_budget(monkeypatch, tmp_path):
    """显式 risk/margin 被采用；超额预留零副作用（不部分扣减）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("1500")
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-over"},
        )
        plan_id = created.json()["plan_id"]
        # 计划金额 1000，但显式只预留 250。
        ok = h.client.post(
            f"/api/v1/trading-workspace/plans/{plan_id}/reserve",
            json={"risk_amount": "250", "margin_amount": "250"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["budget_after"]["available_risk"] == "1250"
        url = f"/api/v1/trading-workspace/plans/{plan_id}"
        assert "budget_entries" not in h.client.get(url).json()
        data = h.client.get(url, params={"include_budget_entries": True}).json()
        assert data["amount"] == "1000"
        (entry,) = data["budget_entries"]
        assert entry["kind"] == "reserve"
        assert entry["risk_amount"] == entry["margin_amount"] == "250"

        second = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-over-2"},
        )
        second_id = second.json()["plan_id"]
        # 需要 2000 > 剩余 1250 → 拒绝，且不写任何事实。
        rejected = h.client.post(
            f"/api/v1/trading-workspace/plans/{second_id}/reserve",
            json={"risk_amount": "2000", "margin_amount": "2000"},
        )
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "plan_budget_exhausted"
        assert h.ledger_count(kind="reserve") == 1
        # 第二个计划仍是 draft（未被部分预留）。
        plan = h.client.get(f"/api/v1/trading-workspace/plans/{second_id}").json()
        assert plan["status"] == "draft"


def test_release_restores_budget_exactly_and_replay_does_not_double_restore(monkeypatch, tmp_path):
    """释放精确退还；重复释放不双退。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-release"},
        )
        plan_id = created.json()["plan_id"]
        h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/reserve")

        released = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/release")
        assert released.status_code == 200, released.text
        assert released.json()["status"] == "released"
        assert released.json()["replayed"] is False
        assert released.json()["budget_after"]["reserved_risk"] == "0"
        assert released.json()["budget_after"]["available_risk"] == "10000"

        replay = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/release")
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["budget_after"]["reserved_risk"] == "0"
        assert replay.json()["budget_after"]["available_risk"] == "10000"
        rows = h.client.get(f"{PLANS_URL}/{plan_id}?include_budget_entries=true").json()
        assert [entry["kind"] for entry in rows["budget_entries"]] == ["reserve", "release"]
        assert h.ledger_count(kind="release") == 1


def test_release_without_reserve_is_rejected(monkeypatch, tmp_path):
    """从未预留的计划不能释放（不产生无来源的退还）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-norel"},
        )
        plan_id = created.json()["plan_id"]
        response = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/release")
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "plan_state_conflict"
        assert h.ledger_count() == 0
        plan = h.client.get(f"/api/v1/trading-workspace/plans/{plan_id}").json()
        assert plan["status"] == "draft"


def test_reserve_requires_declared_budget(monkeypatch, tmp_path):
    """未声明预算时预留明确失败（不猜一个默认总额）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-nodecl"},
        )
        plan_id = created.json()["plan_id"]
        response = h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/reserve")
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "plan_budget_undeclared"
        assert h.ledger_count() == 0


def test_budget_version_mismatch_has_zero_side_effects(monkeypatch, tmp_path):
    """预算口径不匹配 → 409 且不建行 / 不写事实 / 不动余额。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        # (a) 保存阶段：显式错误口径 → 409，零行。
        bad_create = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={
                **_u2_plan_payload(),
                "idempotency_key": "k-ver",
                "expected_budget_version": "trading-workspace-budget-v0",
            },
        )
        assert bad_create.status_code == 409, bad_create.text
        assert bad_create.json()["detail"]["code"] == "plan_budget_version_mismatch"
        assert bad_create.json()["detail"]["current_budget_version"] == U2_BUDGET
        assert h.plan_count() == 0

        # (b) 预留阶段：计划已存为当前口径，但调用方声明了别的口径 → 409，零事实。
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-ver-2"},
        )
        plan_id = created.json()["plan_id"]
        bad_reserve = h.client.post(
            f"/api/v1/trading-workspace/plans/{plan_id}/reserve",
            json={"expected_budget_version": "trading-workspace-budget-v0"},
        )
        assert bad_reserve.status_code == 409, bad_reserve.text
        assert bad_reserve.json()["detail"]["code"] == "plan_budget_version_mismatch"
        assert h.ledger_count() == 0
        plan = h.client.get(f"/api/v1/trading-workspace/plans/{plan_id}").json()
        assert plan["status"] == "draft"


def test_plan_rejects_float_prices(monkeypatch, tmp_path):
    """价格/金额出现 float 一律 400（禁止 float 存价格）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        response = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-float", "protective_stop": 99.5},
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "plan_amount_invalid"
        assert h.plan_count() == 0

        bad_costs = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={
                **_u2_plan_payload(),
                "idempotency_key": "k-float-costs",
                "costs": {"entry_fee_rate": 0.0005},
            },
        )
        assert bad_costs.status_code == 400, bad_costs.text
        assert bad_costs.json()["detail"]["code"] == "plan_amount_invalid"


def test_plan_rejects_unknown_cost_field(monkeypatch, tmp_path):
    """费用口径未知字段 400（静默忽略会让用户误以为已计入）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        response = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={
                **_u2_plan_payload(),
                "idempotency_key": "k-costs-unknown",
                "costs": {"slippage": "0.001"},
            },
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "plan_costs_unknown_field"
        assert h.plan_count() == 0


def test_plan_read_missing_is_404(monkeypatch, tmp_path):
    """不存在的计划 → 404（不返回空成功）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        response = h.client.get("/api/v1/trading-workspace/plans/twplan_missing")
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "plan_not_found"
        reserve = h.client.post("/api/v1/trading-workspace/plans/twplan_missing/reserve")
        assert reserve.status_code == 404
        release = h.client.post("/api/v1/trading-workspace/plans/twplan_missing/release")
        assert release.status_code == 404


def _seed_judged_geometry(
    h,
    *,
    opportunity_id: str,
    snapshot_id: str,
    trigger: dict,
    invalidation: dict,
    targets: list | None = None,
    direction: str = "long",
) -> None:
    """补一条带**真实冻结几何**的判断留存（重写 ``_U2Harness`` 的空 JSON 行）。

    ``_U2Harness`` 预置的判断行 ``trigger_json``/``invalidation_json`` 都是 ``{}``，
    足够让 ``POST /plans`` 通过"留存存在"预检，但不含任何价位。要验证几何来源，
    需要一条真的带 trigger/invalidation/targets 的行。
    """
    import asyncio
    import json as _json

    from sqlalchemy import text as _text

    async def seed() -> None:
        async with h.svc.store.database.writer_session() as session:
            await session.execute(
                _text(
                    "INSERT OR REPLACE INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                    "instrument_id, horizon, opportunity_id, direction, state, trigger_json, "
                    "invalidation_json, targets_json, as_of, published_at) VALUES "
                    "(:jid, :snap, :view, 'btc-usdt-perp', 'daily', :oid, :dir, 'active', "
                    ":trig, :inv, :tgts, '2026-11-17T00:00:00+00:00', "
                    "'2026-11-17T00:00:01+00:00')"
                ),
                {
                    "jid": f"{snapshot_id}#{opportunity_id}",
                    "snap": snapshot_id,
                    "view": "btc-usdt-perp|daily|crypto_daily",
                    "oid": opportunity_id,
                    "dir": direction,
                    "trig": _json.dumps(trigger),
                    "inv": _json.dumps(invalidation),
                    "tgts": _json.dumps(targets) if targets else None,
                },
            )

    asyncio.run(seed())


def test_plan_geometry_basis_marks_client_invented_target_as_assumption(monkeypatch, tmp_path):
    """发布体没有目标、客户端自填 → ``targets`` 必须标 ``user_assumption``。

    2026-11-22 审计复现：真实判断 ``trigger.target = null``，页面正确地拒绝打开
    计划表单；但 ``POST /plans`` 接受任意"几何合法"的目标，于是一份由客户端
    算出的目标能和发布价位一样落库，并在页面上被呈现成冻结条件。契约 C56/G14
    禁止把目标人为挂到入场价外侧。修法不是拒绝用户假设，而是**如实标注来源**。
    """
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judged_geometry(
            h,
            opportunity_id="opp-1",
            snapshot_id="snap-1",
            trigger={"entry_zone_low": "100", "entry_zone_high": "101", "target": None},
            invalidation={"protective_stop": "99"},
            targets=None,
        )
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-basis-assumption"},
        )
        assert created.status_code == 200, created.text
        basis = created.json()["geometry_basis"]
        # 发布体给了入场区与止损：那两项是发布事实。
        assert basis["entry_zone_low"] == "published"
        assert basis["entry_zone_high"] == "published"
        assert basis["protective_stop"] == "published"
        # 目标不在发布体里：这里是用户假设，绝不能被说成发布事实。
        assert basis["targets"] == "user_assumption"
        # 读回一致（来源必须可审计，不能只在写回执里出现一次）。
        read_back = h.client.get(
            f"/api/v1/trading-workspace/plans/{created.json()['plan_id']}"
        ).json()
        assert read_back["geometry_basis"]["targets"] == "user_assumption"
        # 几何冻结说的是"值可读回"，与此独立：两者都要如实，且不互相冒充。
        assert read_back["geometry_frozen"] is True


def test_plan_geometry_basis_marks_published_target_as_published(monkeypatch, tmp_path):
    """发布体带目标且完全一致 → 全部字段标 ``published``（不冤枉正常路径）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judged_geometry(
            h,
            opportunity_id="opp-1",
            snapshot_id="snap-1",
            trigger={"entry_zone_low": "100", "entry_zone_high": "101", "target": "110"},
            invalidation={"protective_stop": "99"},
            targets=["110"],
        )
        payload = _u2_plan_payload(targets=["110"])
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**payload, "idempotency_key": "k-basis-published"},
        )
        assert created.status_code == 200, created.text
        basis = created.json()["geometry_basis"]
        assert basis == {
            "entry_zone_low": "published",
            "entry_zone_high": "published",
            "protective_stop": "published",
            "targets": "published",
            "direction": "published",
        }


def test_plan_geometry_basis_flags_a_tampered_published_target(monkeypatch, tmp_path):
    """发布体有目标但客户端改了值 → ``targets`` 标 ``user_assumption``。

    这条守住 C56/G14 的实质：不是"有没有目标"，而是"目标是不是发布体那一个"。
    静默替换发布目标（例如挑一个更容易算成正收益的价位）必须留痕。
    """
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judged_geometry(
            h,
            opportunity_id="opp-1",
            snapshot_id="snap-1",
            trigger={"entry_zone_low": "100", "entry_zone_high": "101", "target": "110"},
            invalidation={"protective_stop": "99"},
            targets=["110"],
        )
        payload = _u2_plan_payload(targets=["115"])
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**payload, "idempotency_key": "k-basis-tampered"},
        )
        assert created.status_code == 200, created.text
        basis = created.json()["geometry_basis"]
        assert basis["targets"] == "user_assumption"
        assert basis["entry_zone_low"] == "published"


def test_plan_geometry_basis_is_unknown_for_legacy_rows(monkeypatch, tmp_path):
    """升级前保存的老行（无 ``geometry_basis_json``）→ ``geometry_basis=None``。

    不补 ``published``：来源未知就是未知，宁可让页面说"未登记"。
    """
    import asyncio

    from sqlalchemy import text as _text

    with _U2Harness(tmp_path, monkeypatch) as h:
        created = _create_plan(h, key="k-basis-legacy")
        plan_id = created["plan_id"]

        # 模拟升级前的行：把来源列清空（就等于该列在升级前根本不存在）。
        async def strip() -> None:
            async with h.svc.store.database.writer_session() as session:
                await session.execute(
                    _text("UPDATE tw_plan SET geometry_basis_json = NULL WHERE plan_id = :pid"),
                    {"pid": plan_id},
                )

        asyncio.run(strip())
        read_back = h.client.get(f"{PLANS_URL}/{plan_id}").json()
        assert read_back["geometry_basis"] is None
        assert read_back["geometry_frozen"] is True


def test_plan_schema_is_additive_and_idempotent(tmp_path, monkeypatch):
    """migration 思维：加列只新增、可重复执行；老库缺列能被补齐且老行不被改写。"""
    import asyncio

    from sqlalchemy import text as _text

    from app.core.config import settings
    from app.core.db import DatabaseManager
    from app.services.trading_workspace.publication import (
        _PLAN_ADDED_COLUMNS,
        PLAN_SCHEMA_VERSION,
        PublicationStore,
    )

    async def scenario():
        mgr = DatabaseManager()
        monkeypatch.setattr(
            settings, "database_url", f"sqlite+aiosqlite:///{tmp_path.as_posix()}/mig.db"
        )
        await mgr.connect()
        try:
            # 模拟"升级前"的库：只有旧列集合。
            async with mgr.writer_session() as session:
                await session.execute(
                    _text(
                        "CREATE TABLE tw_plan (plan_id TEXT PRIMARY KEY, "
                        "idempotency_key TEXT NOT NULL UNIQUE, opportunity_id TEXT NOT NULL, "
                        "snapshot_id TEXT NOT NULL, instrument_id TEXT NOT NULL, "
                        "horizon TEXT NOT NULL, direction TEXT, "
                        "amount_text TEXT NOT NULL DEFAULT '0', "
                        "expected_budget_version TEXT, budget_version TEXT, "
                        "status TEXT NOT NULL DEFAULT 'draft', created_at TEXT NOT NULL, "
                        "updated_at TEXT NOT NULL)"
                    )
                )
                await session.execute(
                    _text(
                        "INSERT INTO tw_plan (plan_id, idempotency_key, opportunity_id, "
                        "snapshot_id, instrument_id, horizon, amount_text, status, "
                        "created_at, updated_at) VALUES ('legacy','k-legacy','opp-1',"
                        "'snap-1','btc-usdt-perp','daily','1000','draft',"
                        "'2026-11-01T00:00:00+00:00','2026-11-01T00:00:00+00:00')"
                    )
                )
            store = PublicationStore(database=mgr)
            await store.ensure_schema()
            await store.ensure_schema()  # 幂等
            async with mgr.session() as session:
                columns = {
                    str(row[1])
                    for row in (
                        await session.execute(_text("PRAGMA table_info(tw_plan)"))
                    ).fetchall()
                }
                tables = set(
                    (
                        await session.execute(
                            _text("SELECT name FROM sqlite_master WHERE type='table'")
                        )
                    ).scalars()
                )
                legacy = (
                    (await session.execute(_text("SELECT * FROM tw_plan WHERE plan_id = 'legacy'")))
                    .mappings()
                    .first()
                )
            for column, _ddl in _PLAN_ADDED_COLUMNS:
                assert column in columns
            assert {"tw_plan_budget", "tw_plan_ledger"} <= tables
            # 老行没有被改写/删除，新增列保持 NULL（不猜几何）。
            assert legacy is not None
            assert legacy["amount_text"] == "1000"
            assert legacy["entry_zone_low_text"] is None
            assert PLAN_SCHEMA_VERSION == "tw-plan-v2"
        finally:
            await mgr.disconnect()

    asyncio.run(scenario())


def test_plan_ledger_is_append_only_and_conserves_amounts(monkeypatch, tmp_path):
    """预留/释放只追加事实；释放金额精确等于预留金额（守恒）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        created = h.client.post(
            "/api/v1/trading-workspace/plans",
            json={**_u2_plan_payload(), "idempotency_key": "k-append"},
        )
        plan_id = created.json()["plan_id"]
        h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/reserve")
        h.client.post(f"/api/v1/trading-workspace/plans/{plan_id}/release")

        rows = h.ledger_rows(plan_id)
        assert [row["kind"] for row in rows] == ["reserve", "release"]
        # 退还原额（守恒），不是重新计算的值。
        assert rows[0]["risk_amount_text"] == rows[1]["risk_amount_text"]
        assert rows[0]["margin_amount_text"] == rows[1]["margin_amount_text"]


def test_plan_budget_declaration_requires_explicit_total(monkeypatch, tmp_path):
    """预算声明缺 total → 400（不默认填一个总额）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        response = h.client.post(
            "/api/v1/trading-workspace/plans/budget",
            json={"horizon": "daily", "market": "crypto"},
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "plan_budget_invalid"
        # 未知级别同样拒绝。
        bad_horizon = h.client.post(
            "/api/v1/trading-workspace/plans/budget",
            json={"horizon": "monthly", "market": "crypto", "total": "1000"},
        )
        assert bad_horizon.status_code == 400, bad_horizon.text
        assert bad_horizon.json()["detail"]["code"] == "plan_horizon_unknown"


# ---------------------------------------------------------------------------
# 2026-11-18（E2）：传统市场四视图端到端回归
#
# 用户报告「大宗/美股页 4 个视图全部只有空壳」。隔离实例实测根因有三层，
# 三层都必须被测试钉住，否则任一复发都会让页面退回空壳：
#
# 1. **profile 市场不覆盖**：``traditional_weekly`` / ``traditional_daily`` 的
#    ``markets`` 只登记 ``(COMMODITY, EQUITY)``，而 C71 首批 XQQQ/XAUT 的
#    ``Instrument.market`` 是 ``Market.TRADITIONAL``；``setups._gate`` 第一道门禁
#    就是 ``instrument.market in profile.markets``，于是恒返回
#    ``profile_market_not_applicable``，四个视图 0 条机会。端点用
#    ``_with_market_coverage`` 在读时补齐覆盖（不改冻结 profile 注册表）。
# 2. **归档 naive 时间被按本机时区解释**：SQLite 读回的 ``ts_open`` 是 naive UTC，
#    直接 ``.timestamp()`` 在 UTC+8 机器上把每根 K 线整体前移 8 小时（日线
#    ``2026-11-17T00:00Z`` 变成 ``2026-11-16T16:00Z``）。现在统一走 ``_as_utc``。
# 3. **周线不在 ResearchSeries 时间框内**：``1w`` 装配必然
#    ``series_timeframe_not_supported``，视图只能以 ``unconfirmed`` 结构降级。
#    这不是缺陷（周 K 聚合属发布层），但**必须给出理由码**，不能只剩「暂无机会」。
# ---------------------------------------------------------------------------

#: 四个真实产品/级别组合：XQQQ-USDT / XAUT-USDT × 日线 / 周线。
TRADITIONAL_VIEWS = [
    ("xqqq-usdt", "daily", "1d"),
    ("xqqq-usdt", "weekly", "1w"),
    ("xaut-usdt", "daily", "1d"),
    ("xaut-usdt", "weekly", "1w"),
]

TRADITIONAL_ORIGIN_MS = (datetime(2026, 7, 16, tzinfo=timezone.utc) - EPOCH).days * 86_400_000
DAY_MS = 86_400_000
WEEK_MS = 604_800_000


def _traditional_instrument(instrument_id: str):
    """传统首批标的的 contract-v1 身份（market=TRADITIONAL，OKX 现货）。"""
    from app.schemas.trading_workspace import Instrument, Market

    asset = "XQQQ" if instrument_id.startswith("xqqq") else "XAUT"
    return Instrument(
        instrument_id=instrument_id,
        market=Market.TRADITIONAL,
        asset=asset,
        venue="OKX",
        product="spot",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=Decimal("1"),
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.0001"),
        calendar_id="crypto-24x7",
        valid_from=datetime(2026, 7, 16, tzinfo=timezone.utc),
        shortable=False,
    )


def _traditional_rows(instrument_id: str, *, interval: str, count: int) -> list[dict]:
    """构造已闭合且接收时刻可核验的归档行（与真实归档同形）。

    时间相位必须落在已登记开盘相位上：日线 00:00Z、周线 16:00Z（OKX 周一切分）。
    ``created_at`` 取该根收盘后 1 小时（写库时刻晚于收盘 = 能证明「收盘事实可知」）。
    ``ts_open`` / ``created_at`` 都保持 **naive**，因为 SQLite
    ``DateTime(timezone=True)`` 读回来就是这个形态，这正是本轮时区缺陷的触发条件。
    """
    duration = WEEK_MS if interval == "1w" else DAY_MS
    values = _zigzag(count)
    rows: list[dict] = []
    for index, value in enumerate(values):
        ts_open = EPOCH + timedelta(milliseconds=TRADITIONAL_ORIGIN_MS + index * duration)
        rows.append(
            {
                "instrument_id": instrument_id,
                "timeframe": interval,
                "ts_open": ts_open.replace(tzinfo=None),
                "created_at": (ts_open + timedelta(milliseconds=duration, hours=1)).replace(
                    tzinfo=None
                ),
                "open": value,
                "high": value + Decimal("1"),
                "low": value - Decimal("1"),
                "close": value,
                "volume": Decimal("1"),
                "source": SOURCE_KEY,
            }
        )
    return rows


def _traditional_payload_rows(instrument_id: str, horizon: str) -> list[dict]:
    """按级别给出足够长的归档（日线 240 根 / 周线 60 根）。"""
    interval = "1w" if horizon == "weekly" else "1d"
    count = 60 if horizon == "weekly" else 240
    return _traditional_rows(instrument_id, interval=interval, count=count)


def _patched_traditional_client(
    monkeypatch, *, instrument_id: str, horizon: str
) -> tuple[TestClient, list]:
    """把传统标的身份与归档行注入端点（不走数据库）。"""
    instrument = _traditional_instrument(instrument_id)
    interval = "1w" if horizon == "weekly" else "1d"
    rows = _traditional_payload_rows(instrument_id, horizon)

    async def fake_instrument(session, market, resolved_id):
        # 市场必须匹配：crypto 视图拿不到传统标的身份。
        return instrument if market == "traditional" else None

    async def fake_candles(session, resolved_id, resolved_interval, limit):
        assert resolved_interval == interval, f"{resolved_interval} != {interval}"
        return list(rows)

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)
    # 命中已发布头时端点会判"头落后"并 fire-and-forget 追新；测试没有库会话，
    # 后台任务只会以 Session factory 未初始化失败并刷日志。这里把它替换成
    # 记录器：仍然断言"确实请求了追新"，但不真的起后台任务。
    enqueued: list = []
    monkeypatch.setattr(
        endpoint_module,
        "_enqueue_refresh_in_background",
        lambda refresh, scope, compute: enqueued.append(scope),
    )
    return _client(), enqueued


def _published_traditional_body(instrument_id: str, horizon: str) -> dict:
    """一份已发布快照体（命中路径；不含 instruments/series，由适配层补齐）。

    形状与 ``WorkspaceResult.as_dict()`` 一致：``availability`` 是 GET 直接透传的
    顶层字段，不只是 ``published_view.system_availability``。
    """
    snapshot_id = f"snap-{instrument_id}-{horizon}"
    return {
        "snapshot_id": snapshot_id,
        "availability": "ready",
        "structure_source": "swing_bridge",
        "opportunities": [],
        "published_view": {
            "snapshot_id": snapshot_id,
            "system_availability": "ready",
            "as_of": "2026-11-17T09:00:00+00:00",
            "contract_version": "trading-workspace-contract-v1",
            "opportunity_version": "trading-workspace-projection-v1@abcd1234",
            "source_refs": [f"{instrument_id}:1d"],
        },
        "gaps": [],
    }


@pytest.mark.parametrize(
    ("instrument_id", "horizon", "interval"),
    TRADITIONAL_VIEWS,
    ids=[f"{iid}-{hz}" for iid, hz, _ in TRADITIONAL_VIEWS],
)
def test_traditional_views_return_ready_with_real_payload(
    monkeypatch, instrument_id, horizon, interval
):
    """四个传统视图必须都是 ready + live，且带齐 instruments/series/observations。

    这是「四区全空」的直接反证：此前 ``availability`` 可以是 ready，但
    ``instruments`` / ``series`` / ``observations`` 全空，前端整页空壳。
    """
    from app.services.trading_workspace import publication as pub_module

    body = _published_traditional_body(instrument_id, horizon)

    async def fake_served_view(self, view_key):
        assert view_key.startswith(f"{instrument_id}|{horizon}|traditional_")
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client, _enqueued = _patched_traditional_client(
        monkeypatch, instrument_id=instrument_id, horizon=horizon
    )
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon, "instrument_id": instrument_id},
        )
    assert response.status_code == 200, response.text
    payload = response.json()

    assert payload["availability"] == "ready"
    assert payload["served_from"] == "live"
    assert payload["snapshot_id"] == f"snap-{instrument_id}-{horizon}"
    assert payload["market"] == "traditional"
    assert payload["horizon"] == horizon
    assert payload["instrument_id"] == instrument_id

    # instruments：恰好一条，且 market 是前端认得的传统取值。
    instruments = payload["instruments"]
    assert len(instruments) == 1, instruments
    assert instruments[0]["instrument_id"] == instrument_id
    assert instruments[0]["market"] in ("commodity", "equity", "traditional")
    assert instruments[0]["product"] == "spot"

    # series：主图序列身份必须存在，否则前端拒绝绘制。
    series = payload["series"]
    assert len(series) >= 1, series
    assert series[0]["instrument_id"] == instrument_id
    assert series[0]["bar_interval"] == interval

    # observations：逐根归档投影，数量随级别变化（周线天然更少）。
    observations = payload["observations"]
    duration = timedelta(milliseconds=WEEK_MS if interval == "1w" else DAY_MS)
    now = datetime.now(timezone.utc)
    expected = sum(
        row["ts_open"].replace(tzinfo=timezone.utc) + duration <= now
        for row in _traditional_payload_rows(instrument_id, horizon)
    )
    assert len(observations) == expected
    assert all(item["scope"] == series[0]["series_id"] for item in observations)


@pytest.mark.parametrize(
    ("instrument_id", "horizon", "interval"),
    TRADITIONAL_VIEWS,
    ids=[f"{iid}-{hz}" for iid, hz, _ in TRADITIONAL_VIEWS],
)
def test_traditional_observations_are_utc_not_local(monkeypatch, instrument_id, horizon, interval):
    """归档 naive 时间必须按 UTC 解释，不能按本机时区前移。

    回归证据：``ts_open=2026-11-17 00:00``（naive UTC）在 UTC+8 机器上曾被
    ``.timestamp()`` 解释成 ``2026-11-16T16:00:00Z``，整条主图 x 轴错 8 小时。
    """
    from app.services.trading_workspace import publication as pub_module

    body = _published_traditional_body(instrument_id, horizon)

    async def fake_served_view(self, view_key):
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client, _enqueued = _patched_traditional_client(
        monkeypatch, instrument_id=instrument_id, horizon=horizon
    )
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon, "instrument_id": instrument_id},
        )
    assert response.status_code == 200, response.text
    observations = response.json()["observations"]
    assert observations

    allowed_suffixes = (
        ("00:00:00+00:00",) if interval == "1d" else ("16:00:00+00:00", "00:00:00+00:00")
    )
    for item in observations:
        event_time = item["event_time"]
        assert event_time.endswith("+00:00"), event_time
        assert any(event_time.endswith(suffix) for suffix in allowed_suffixes), (
            f"{event_time} is not on a registered {interval} open phase in UTC"
        )

    # available_at 同样不能带本地时区偏移：必须 +00:00，且不早于 event_time。
    for item in observations:
        if item["available_at"] is None:
            continue
        assert item["available_at"].endswith("+00:00"), item["available_at"]
        assert item["available_at"] >= item["event_time"]


@pytest.mark.parametrize("horizon", ["weekly", "daily"])
def test_traditional_profile_covers_traditional_market(horizon):
    """传统 profile 必须在读时覆盖 ``Market.TRADITIONAL``，否则恒 0 条机会。

    ``setups._gate`` 的第一道门禁是 ``instrument.market in profile.markets``；
    冻结 profile 只登记 ``(COMMODITY, EQUITY)``，C71 首批标的却是
    ``Market.TRADITIONAL``，此前四个视图全部落到 ``profile_market_not_applicable``。
    """
    profile, interval = endpoint_module._profile_for("traditional", horizon)
    assert interval == ("1w" if horizon == "weekly" else "1d")
    assert endpoint_module.Market.TRADITIONAL in profile.markets, profile.markets
    # 覆盖是读时派生：冻结注册表本身不得被改写。
    from app.services.trading_workspace.profiles import get_profile

    registered = get_profile("traditional_weekly" if horizon == "weekly" else "traditional_daily")
    assert endpoint_module.Market.TRADITIONAL not in registered.markets, (
        "frozen profile registry must not be mutated by the endpoint"
    )


def test_crypto_profile_is_untouched_by_market_coverage():
    """crypto 视图不得被传统覆盖逻辑改写（防止跨市场借道）。"""
    profile, interval = endpoint_module._profile_for("crypto", "daily")
    assert interval == "1d"
    assert endpoint_module.Market.COMMODITY not in profile.markets
    assert endpoint_module.Market.TRADITIONAL not in profile.markets


@pytest.mark.parametrize(
    ("instrument_id", "horizon", "interval"),
    TRADITIONAL_VIEWS,
    ids=[f"{iid}-{hz}" for iid, hz, _ in TRADITIONAL_VIEWS],
)
def test_traditional_views_report_freshness_and_structure_reason(
    monkeypatch, instrument_id, horizon, interval
):
    """过期归档与结构不可用都必须显式上报，不得只剩「暂无机会」。

    - ``freshness``：最后一根已闭合 K 线收盘时刻 + 是否超时限；
    - ``structure_source=unconfirmed`` 时必须给 ``structure_reason``。
    """
    from app.services.trading_workspace import publication as pub_module

    body = _published_traditional_body(instrument_id, horizon)
    body["structure_source"] = "unconfirmed"

    async def fake_served_view(self, view_key):
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client, _enqueued = _patched_traditional_client(
        monkeypatch, instrument_id=instrument_id, horizon=horizon
    )
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon, "instrument_id": instrument_id},
        )
    assert response.status_code == 200, response.text
    payload = response.json()

    freshness = payload["freshness"]
    assert freshness["bar_interval"] == interval
    assert freshness["last_bar_close"] is not None
    assert freshness["last_bar_close"].endswith("+00:00")
    assert freshness["last_bar_open"] is not None
    assert freshness["state"] in ("fresh", "stale")
    assert isinstance(freshness["max_age_seconds"], int)
    # 周线容忍时限必须比日线宽（不能对 1w 套用 1d 的时限）。
    if interval == "1w":
        assert freshness["max_age_seconds"] > 2 * 86_400

    assert payload["structure_source"] == "unconfirmed"
    assert payload["structure_reason"], "unconfirmed structure must carry a reason code"


def test_traditional_weekly_capability_probe_passes_and_unconfirmed_view_falls_back(monkeypatch):
    """B1/PD1a（2026-11-28）：1w 已是正式研究序列，能力探测必须放行。

    周 K 聚合（research_horizons 口径）仍属 series_publication；摆动结构消费已登记
    来源的原生周 K（2026-11-18 起相位已登记）。因此：

    - ``history_capability`` 对 1w 身份返回 ``swing_bridge``（能力存在，不再报
      ``series_timeframe_not_supported``）；
    - 已发布但结构未确认的旧周线视图（``structure_source=unconfirmed``）回落到
      通用兜底码 ``structure_capability_unavailable``——能力没问题，是这份快照
      没有已确认结构；前端语义仍是「周 K 结构暂不可用」，不被读成「没有机会」。
    """
    from app.services.trading_workspace import publication as pub_module
    from app.services.trading_workspace.history_assembly import history_capability

    structure_source, reason = history_capability(
        _history_identity_for_test(asset="XQQQ", interval="1w"),
        source="okx:history-candles",
    )
    assert (structure_source, reason) == ("swing_bridge", None)

    body = _published_traditional_body("xqqq-usdt", "weekly")
    body["structure_source"] = "unconfirmed"

    async def fake_served_view(self, view_key):
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client, _enqueued = _patched_traditional_client(
        monkeypatch, instrument_id="xqqq-usdt", horizon="weekly"
    )
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={
                "market": "traditional",
                "horizon": "weekly",
                "instrument_id": "xqqq-usdt",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["structure_reason"] == "structure_capability_unavailable"


def _history_identity_for_test(*, asset: str, interval: str):
    from app.services.trading_workspace.history_assembly import HistorySeriesIdentity

    return HistorySeriesIdentity(
        instrument_id=f"{asset.lower()}-usdt",
        bar_interval=interval,
        asset=asset,
        product="spot",
        quote_currency="USDT",
        venue="okx",
    )


def test_stale_weekly_archive_is_marked_stale_not_current(monkeypatch):
    """过期周线必须标 ``stale`` + ``candle_stale``，不能当当前行情。

    生产实测：XAUT 周线最后一根 ``ts_open=2026-05-10``（日线已到 2026-11-17），
    相差半年。``as_of`` 是发布时间、永远"看起来新鲜"，所以必须由归档覆盖判定。
    """
    from app.services.trading_workspace import publication as pub_module

    body = _published_traditional_body("xaut-usdt", "weekly")

    async def fake_served_view(self, view_key):
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    # 直接构造「最后一根收于 2026-05-17」的周线：距今远超 2 周容忍时限。
    # 注意相位必须是 16:00Z（OKX 周一切分），否则会先被 candle_interval_misaligned 拒。
    last_open = datetime(2026, 5, 10, 16, tzinfo=timezone.utc)
    stale_rows = []
    for index, value in enumerate(_zigzag(20)):
        ts_open = last_open - timedelta(milliseconds=WEEK_MS * (19 - index))
        stale_rows.append(
            {
                "instrument_id": "xaut-usdt",
                "timeframe": "1w",
                "ts_open": ts_open.replace(tzinfo=None),
                "created_at": (ts_open + timedelta(milliseconds=WEEK_MS, hours=1)).replace(
                    tzinfo=None
                ),
                "open": value,
                "high": value + Decimal("1"),
                "low": value - Decimal("1"),
                "close": value,
                "volume": Decimal("1"),
                "source": SOURCE_KEY,
            }
        )

    async def fake_instrument(session, market, resolved_id):
        return _traditional_instrument("xaut-usdt") if market == "traditional" else None

    async def fake_candles(session, resolved_id, resolved_interval, limit):
        return list(stale_rows)

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)
    # 命中已发布头会触发 fire-and-forget 追新；测试无库会话，替换为记录器。
    monkeypatch.setattr(endpoint_module, "_enqueue_refresh_in_background", lambda *a, **k: None)
    client = _client()
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={
                "market": "traditional",
                "horizon": "weekly",
                "instrument_id": "xaut-usdt",
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    freshness = payload["freshness"]
    assert freshness["state"] == "stale", freshness
    assert freshness["age_seconds"] > freshness["max_age_seconds"]
    assert "candle_stale" in payload["gaps"], payload["gaps"]
    # 过期不等于删数据：历史观测仍完整返回（页面渲染历史读数 + 过期标注）。
    assert len(payload["observations"]) == len(stale_rows)


def test_fresh_daily_archive_is_not_marked_stale(monkeypatch):
    """反证：新鲜日线不得被误标 stale（防止「一律标过期」的偷懒实现）。"""
    from app.services.trading_workspace import publication as pub_module

    body = _published_traditional_body("xqqq-usdt", "daily")

    async def fake_served_view(self, view_key):
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)

    now = datetime.now(timezone.utc)
    yesterday = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # created_at 必须落在该根**收盘时刻之后**：归档用 created_at 证明「收盘后我们
    # 就持有这根已闭合 K 线」。这里 yesterday 00:00 开盘、今天 00:00 收盘，所以
    # 写库时刻取收盘后的 30 分钟。此前夹具写 yesterday+1h（盘中写入），恰好复刻了
    # 2026-11-20 实测的「盘中半根被当作已收盘」缺陷；那种行现在会被剔除，不能再
    # 用来断言「新鲜」。
    bar_close = yesterday + timedelta(days=1)
    fresh_rows = [
        {
            "instrument_id": "xqqq-usdt",
            "timeframe": "1d",
            "ts_open": yesterday.replace(tzinfo=None),
            "created_at": (bar_close + timedelta(minutes=30)).replace(tzinfo=None),
            "open": Decimal("100"),
            "high": Decimal("101"),
            "low": Decimal("99"),
            "close": Decimal("100.5"),
            "volume": Decimal("1"),
            "source": SOURCE_KEY,
        }
    ]

    async def fake_instrument(session, market, resolved_id):
        return _traditional_instrument("xqqq-usdt") if market == "traditional" else None

    async def fake_candles(session, resolved_id, resolved_interval, limit):
        return list(fresh_rows)

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)
    # 命中已发布头会触发 fire-and-forget 追新；测试无库会话，替换为记录器。
    monkeypatch.setattr(endpoint_module, "_enqueue_refresh_in_background", lambda *a, **k: None)
    client = _client()
    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={
                "market": "traditional",
                "horizon": "daily",
                "instrument_id": "xqqq-usdt",
            },
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["freshness"]["state"] == "fresh", payload["freshness"]
    assert "candle_stale" not in payload["gaps"]


# ---------------------------------------------------------------------------
# U2 计划列表：GET /plans（页面重载后重新发现已保存计划）
#
# 这组测试钉住的是**只读发现**的合同，不是实现细节：
#   1. 空库/未初始化 → 200 + `plans=[]` + `total=0`，不是 500，也**不建表**；
#   2. 作用域严格：跨标的/跨级别/跨机会一律不返回；
#   3. 过滤语义：opportunity_id / status 精确等值；
#   4. 排序确定：最新在前 + plan_id 兜底，重复调用稳定；
#   5. 摘要字段与单条 GET 逐字段同值（金额仍是精确十进制字符串）；
#   6. 端点零写入（三张计划表行数不变）。
# ---------------------------------------------------------------------------

PLANS_URL = "/api/v1/trading-workspace/plans"


def _tw_table_counts(h) -> dict[str, int]:
    """三张计划相关表的行数快照（只读；用于"端点不写库"的断言）。"""
    import asyncio

    from sqlalchemy import text as _text

    async def counts() -> dict[str, int]:
        async with h.svc.store.database.session() as session:
            snapshot: dict[str, int] = {}
            for table in ("tw_plan", "tw_plan_ledger", "tw_plan_budget"):
                snapshot[table] = int(
                    (await session.execute(_text(f"SELECT COUNT(*) FROM {table}"))).scalar() or 0
                )
            return snapshot

    return asyncio.run(counts())


def _sqlite_tables(h) -> set[str]:
    """库里现有表名（只读 sqlite_master；用于证明 GET 没有做 DDL）。"""
    import asyncio

    from sqlalchemy import text as _text

    async def tables() -> set[str]:
        async with h.svc.store.database.session() as session:
            return set(
                (
                    await session.execute(
                        _text("SELECT name FROM sqlite_master WHERE type='table'")
                    )
                ).scalars()
            )

    return asyncio.run(tables())


def _seed_judgment(
    h,
    *,
    opportunity_id: str,
    snapshot_id: str,
    instrument_id: str = "btc-usdt-perp",
    state: str = "active",
    episode_id: str | None = None,
) -> None:
    """补一条机会留存（``POST /plans`` 的资格预检要求留存存在）。"""
    import asyncio

    from sqlalchemy import text as _text

    async def seed() -> None:
        async with h.svc.store.database.writer_session() as session:
            await session.execute(
                _text(
                    "INSERT OR IGNORE INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                    "instrument_id, horizon, opportunity_id, episode_id, state, trigger_json, "
                    "invalidation_json, as_of, published_at) VALUES "
                    "(:jid, :snap, :view, :iid, 'daily', :oid, :episode, :state, '{}', "
                    "'{}', '2026-11-17T00:00:00+00:00', '2026-11-17T00:00:01+00:00')"
                ),
                {
                    "jid": f"{snapshot_id}#{opportunity_id}",
                    "snap": snapshot_id,
                    "view": f"{instrument_id}|daily|crypto_daily",
                    "iid": instrument_id,
                    "episode": episode_id,
                    "state": state,
                    "oid": opportunity_id,
                },
            )

    asyncio.run(seed())


def _create_plan(h, *, key: str, **overrides) -> dict:
    """保存一条计划并返回回执（失败即断言失败，不吞错）。"""
    response = h.client.post(
        PLANS_URL, json={**_u2_plan_payload(), "idempotency_key": key, **overrides}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _list_plans(h, **params) -> dict:
    query = {"instrument_id": "btc-usdt-perp", "horizon": "daily", **params}
    response = h.client.get(PLANS_URL, params=query)
    assert response.status_code == 200, response.text
    return response.json()


class _BareDb:
    """一个**从未初始化**的库：``ensure_schema()`` 一次都不调用。

    列表端点必须能对"计划表根本不存在"的库返回诚实的空态，而不是 500 或
    在 GET 路径里顺手建表（AGENTS §九.3）。
    """

    def __init__(self, tmp_path, monkeypatch, name: str = "bare") -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.name = name

    def __enter__(self):
        import asyncio

        from app.core.config import settings
        from app.core.db import DatabaseManager
        from app.services.trading_workspace.publication import WorkspaceRefreshService

        async def connect() -> None:
            mgr = DatabaseManager()
            self.monkeypatch.setattr(
                settings,
                "database_url",
                f"sqlite+aiosqlite:///{self.tmp_path.as_posix()}/{self.name}.db",
            )
            await mgr.connect()
            self.mgr = mgr
            self.svc = WorkspaceRefreshService(database=mgr)

        asyncio.run(connect())
        self.monkeypatch.setattr(endpoint_module, "_refresh_service_override", self.svc)
        self.client = _client()
        self.client.__enter__()
        return self

    def __exit__(self, *exc_info):
        import asyncio

        self.client.__exit__(*exc_info)
        self.monkeypatch.setattr(endpoint_module, "_refresh_service_override", None)
        try:
            asyncio.run(self.mgr.disconnect())
        except Exception:  # noqa: BLE001 — 清理失败不掩盖测试结论
            pass
        return False


def test_plan_list_on_uninitialized_db_is_empty_and_creates_no_table(monkeypatch, tmp_path):
    """空库 ⇒ 200 + plans=[] + total=0；且 GET 不建表（DDL 不是读路径的职责）。"""
    with _BareDb(tmp_path, monkeypatch, name="empty_plans") as h:
        assert "tw_plan" not in _sqlite_tables(h)

        payload = _list_plans(h)
        assert payload["plans"] == []
        assert payload["total"] == 0
        assert payload["scope"]["instrument_id"] == "btc-usdt-perp"
        assert payload["scope"]["horizon"] == "daily"

        # 再读一次同样为空：没有"第一次读把表建出来了"这类副作用。
        again = _list_plans(h)
        assert again["plans"] == [] and again["total"] == 0
        detail = h.client.get(f"{PLANS_URL}/missing?include_budget_entries=true")
        assert detail.status_code == 404
        tables = _sqlite_tables(h)
        assert "tw_plan" not in tables
        assert "tw_plan_ledger" not in tables
        assert "tw_plan_budget" not in tables


def test_plan_list_scope_never_crosses_instrument_or_horizon(monkeypatch, tmp_path):
    """两个标的各存一条计划 ⇒ 每个 scope 只看到自己那条，不串台。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        btc = _create_plan(h, key="k-list-btc")
        _seed_judgment(
            h, instrument_id="eth-usdt-perp", opportunity_id="opp-eth", snapshot_id="snap-eth"
        )
        eth = _create_plan(
            h,
            key="k-list-eth",
            instrument_id="eth-usdt-perp",
            opportunity_id="opp-eth",
            snapshot_id="snap-eth",
        )
        assert btc["instrument_id"] == "btc-usdt-perp"
        assert eth["instrument_id"] == "eth-usdt-perp"

        btc_scope = _list_plans(h)
        assert btc_scope["total"] == 1
        assert [row["plan_id"] for row in btc_scope["plans"]] == [btc["plan_id"]]

        eth_scope = _list_plans(h, instrument_id="eth-usdt-perp")
        assert eth_scope["total"] == 1
        assert [row["plan_id"] for row in eth_scope["plans"]] == [eth["plan_id"]]

        # 级别也必须是作用域的一部分：同一标的换级别不得看到 daily 的计划。
        weekly_scope = _list_plans(h, horizon="weekly")
        assert weekly_scope["plans"] == []
        assert weekly_scope["total"] == 0


def test_plan_list_filters_by_opportunity_id(monkeypatch, tmp_path):
    """opportunity_id 给出时精确认等值过滤（不按前缀/模糊匹配）。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        _seed_judgment(h, opportunity_id="opp-2", snapshot_id="snap-2")
        first = _create_plan(h, key="k-opp1")
        second = _create_plan(h, key="k-opp2", opportunity_id="opp-2", snapshot_id="snap-2")
        assert first["opportunity_id"] == "opp-1"

        scoped = _list_plans(h, opportunity_id="opp-2")
        assert scoped["total"] == 1
        assert [row["plan_id"] for row in scoped["plans"]] == [second["plan_id"]]

        # 同一作用域不给 opportunity_id 时两条都在（过滤是收窄，不是默认隐藏）。
        everything = _list_plans(h)
        assert everything["total"] == 2
        assert {row["plan_id"] for row in everything["plans"]} == {
            first["plan_id"],
            second["plan_id"],
        }

        unknown_opp = _list_plans(h, opportunity_id="opp-does-not-exist")
        assert unknown_opp["plans"] == []
        assert unknown_opp["total"] == 0


def test_plan_list_filters_by_status(monkeypatch, tmp_path):
    """status 过滤跟踪真实状态机：draft / reserved / released 各自只返回本人。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        draft_plan = _create_plan(h, key="k-status-draft")
        reserved_plan = _create_plan(h, key="k-status-reserved")

        reserved = h.client.post(f"{PLANS_URL}/{reserved_plan['plan_id']}/reserve")
        assert reserved.status_code == 200, reserved.text
        assert reserved.json()["status"] == "reserved"

        draft_only = _list_plans(h, status="draft")
        assert [row["plan_id"] for row in draft_only["plans"]] == [draft_plan["plan_id"]]
        assert draft_only["total"] == 1

        reserved_only = _list_plans(h, status="reserved")
        assert [row["plan_id"] for row in reserved_only["plans"]] == [reserved_plan["plan_id"]]
        assert reserved_only["total"] == 1

        released_none = _list_plans(h, status="released")
        assert released_none["plans"] == []
        assert released_none["total"] == 0

        released = h.client.post(f"{PLANS_URL}/{reserved_plan['plan_id']}/release")
        assert released.status_code == 200, released.text
        released_only = _list_plans(h, status="released")
        assert [row["plan_id"] for row in released_only["plans"]] == [reserved_plan["plan_id"]]

        # status 只在作用域内收窄：不带 status 时两条都还在（状态不是删除）。
        assert _list_plans(h)["total"] == 2


def test_plan_list_limit_and_ordering_are_newest_first_and_stable(monkeypatch, tmp_path):
    """limit 截断返回页但 total 保留作用域总数；排序最新在前且重复调用稳定。"""
    import asyncio

    from sqlalchemy import text as _text

    with _U2Harness(tmp_path, monkeypatch) as h:
        created = [_create_plan(h, key=f"k-order-{index}") for index in range(3)]
        created_ids = [row["plan_id"] for row in created]

        newest_first = _list_plans(h)
        assert newest_first["total"] == 3
        assert [row["plan_id"] for row in newest_first["plans"]] == list(reversed(created_ids))
        # created_at 单调不增（同 created_at 时由 plan_id DESC 兜底成全序）。
        stamps = [row["created_at"] for row in newest_first["plans"]]
        assert stamps == sorted(stamps, reverse=True)

        tail = _list_plans(h, limit=2, offset=2)
        assert tail["plans"] == newest_first["plans"][2:]
        assert tail["total"] == 3 and tail["scope"]["offset"] == 2
        assert _list_plans(h, offset=3)["plans"] == []
        bad = {"instrument_id": "btc-usdt-perp", "horizon": "daily", "offset": -1}
        assert h.client.get(PLANS_URL, params=bad).status_code == 422

        limited = _list_plans(h, limit=2)
        assert limited["total"] == 3  # 截断不改变"作用域内有多少条"
        assert [row["plan_id"] for row in limited["plans"]] == list(reversed(created_ids))[:2]

        # 重复调用结果完全一致（确定排序，不依赖 SQLite 的偶然返回顺序）。
        repeat = _list_plans(h, limit=2)
        assert repeat["plans"] == limited["plans"]

        # 同一 created_at 的三条：plan_id DESC 兜底，顺序仍然确定。

        async def freeze_timestamps() -> None:
            async with h.svc.store.database.writer_session() as session:
                await session.execute(
                    _text(
                        "UPDATE tw_plan SET created_at = '2026-11-17T00:00:00+00:00' "
                        "WHERE plan_id IN (:a, :b, :c)"
                    ),
                    {"a": created_ids[0], "b": created_ids[1], "c": created_ids[2]},
                )

        asyncio.run(freeze_timestamps())
        tied_ids = [row["plan_id"] for row in _list_plans(h, limit=2)["plans"]]
        assert tied_ids == sorted(created_ids, reverse=True)[:2]
        assert [row["plan_id"] for row in _list_plans(h, limit=2)["plans"]] == tied_ids


def test_plan_list_summary_matches_single_plan_get(monkeypatch, tmp_path):
    """列表摘要与单条 GET 对同名字段逐字段同值；且不发明新字段。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        created = _create_plan(h, key="k-shape")
        plan_id = created["plan_id"]

        summary = _list_plans(h)["plans"][0]
        single = h.client.get(f"{PLANS_URL}/{plan_id}")
        assert single.status_code == 200, single.text
        single_body = single.json()

        # 列表摘要不得出现单条 GET 没有的字段，同名字段必须逐字段同值。
        assert set(summary) <= set(single_body)
        for key, value in summary.items():
            assert value == single_body[key], f"字段 {key} 与单条 GET 不一致"

        required = {
            "plan_id",
            "opportunity_id",
            "snapshot_id",
            "instrument_id",
            "market",
            "horizon",
            "direction",
            "amount",
            "geometry_frozen",
            "status",
            "budget_version",
            "created_at",
            "updated_at",
        }
        assert required <= set(summary)
        # 金额保持精确十进制字符串（不是 float / 不是数字类型）。
        assert summary["amount"] == "1000"
        assert isinstance(summary["amount"], str)
        assert summary["geometry_frozen"] is True
        assert summary["research_only"] is True
        assert summary["execution_authority"] == "none"


def test_plan_list_performs_no_writes(monkeypatch, tmp_path):
    """列表端点零写入：tw_plan / tw_plan_ledger / tw_plan_budget 行数不变。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        h.declare_budget("10000")
        reserved_plan = _create_plan(h, key="k-readonly-a")
        _create_plan(h, key="k-readonly-b")
        h.client.post(f"{PLANS_URL}/{reserved_plan['plan_id']}/reserve")

        before = _tw_table_counts(h)
        assert before["tw_plan"] == 2
        assert before["tw_plan_ledger"] == 1
        assert before["tw_plan_budget"] == 1

        for _ in range(3):
            assert _list_plans(h)["total"] == 2
        _list_plans(h, status="reserved", limit=1)
        _list_plans(h, opportunity_id="opp-1")

        assert _tw_table_counts(h) == before


def test_plan_list_unknown_instrument_is_empty_not_error(monkeypatch, tmp_path):
    """未知标的 ⇒ 空列表（不是 404/409/500）：没有计划不是错误。"""
    with _U2Harness(tmp_path, monkeypatch) as h:
        _create_plan(h, key="k-unknown-scope")
        payload = _list_plans(h, instrument_id="doge-usdt-perp")
        assert payload["plans"] == []
        assert payload["total"] == 0
        assert payload["scope"]["instrument_id"] == "doge-usdt-perp"

        # 未知标的 + 未知级别同样只是空列表。
        both_unknown = _list_plans(h, instrument_id="doge-usdt-perp", horizon="monthly")
        assert both_unknown["plans"] == []
        assert both_unknown["total"] == 0


def test_plan_list_degrades_on_legacy_schema_without_ddl(monkeypatch, tmp_path):
    """旧库缺 U2 列 ⇒ 退化为旧列集合读取，老行 geometry_frozen=false，且不做 DDL。"""
    import asyncio

    from sqlalchemy import text as _text

    class _LegacyHarness(_BareDb):
        def __enter__(self):
            from app.core.config import settings
            from app.core.db import DatabaseManager
            from app.services.trading_workspace.publication import WorkspaceRefreshService

            async def connect() -> None:
                mgr = DatabaseManager()
                self.monkeypatch.setattr(
                    settings,
                    "database_url",
                    f"sqlite+aiosqlite:///{self.tmp_path.as_posix()}/legacy_list.db",
                )
                await mgr.connect()
                # 只建 U2 之前的窄表（模拟未升级的老库）：无 market / 几何 / 摘要列。
                async with mgr.writer_session() as session:
                    await session.execute(
                        _text(
                            "CREATE TABLE tw_plan (plan_id TEXT PRIMARY KEY, "
                            "idempotency_key TEXT NOT NULL UNIQUE, opportunity_id TEXT NOT NULL, "
                            "snapshot_id TEXT NOT NULL, instrument_id TEXT NOT NULL, "
                            "horizon TEXT NOT NULL, direction TEXT, "
                            "amount_text TEXT NOT NULL DEFAULT '0', "
                            "expected_budget_version TEXT, budget_version TEXT, "
                            "status TEXT NOT NULL DEFAULT 'draft', "
                            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
                        )
                    )
                    await session.execute(
                        _text(
                            "INSERT INTO tw_plan (plan_id, idempotency_key, opportunity_id, "
                            "snapshot_id, instrument_id, horizon, direction, amount_text, "
                            "budget_version, status, created_at, updated_at) VALUES "
                            "('twplan_legacy01','k-legacy','opp-1','snap-1','btc-usdt-perp',"
                            "'daily','long','1000','trading-workspace-budget-v1','draft',"
                            "'2026-11-01T00:00:00+00:00','2026-11-01T00:00:00+00:00')"
                        )
                    )
                self.mgr = mgr
                self.svc = WorkspaceRefreshService(database=mgr)

            asyncio.run(connect())
            self.monkeypatch.setattr(endpoint_module, "_refresh_service_override", self.svc)
            self.client = _client()
            self.client.__enter__()
            return self

    with _LegacyHarness(tmp_path, monkeypatch) as h:
        payload = _list_plans(h)
        assert payload["total"] == 1
        row = payload["plans"][0]
        assert row["plan_id"] == "twplan_legacy01"
        # 老行没有冻结几何：明确 False，而不是把 missing 当成"合法零价位"。
        assert row["geometry_frozen"] is False
        assert row["amount"] == "1000"
        # 老表没有 market 列：按加列 DDL 的同一口径解释为 crypto（不 NULL 外泄）。
        assert row["market"] == "crypto"

        # 读路径没有 ALTER：列集合与读前完全一致。
        async def columns() -> set[str]:
            async with h.mgr.session() as session:
                return {
                    str(item[1])
                    for item in (
                        await session.execute(_text("PRAGMA table_info(tw_plan)"))
                    ).fetchall()
                }

        cols = asyncio.run(columns())
        assert "entry_zone_low_text" not in cols
        assert "market" not in cols

        # 显式要非 crypto 市场：旧行全是 crypto ⇒ 空列表，而非报错。
        other_market = _list_plans(h, market="traditional")
        assert other_market["plans"] == []
        assert other_market["total"] == 0


def test_published_view_projects_only_contract_phase_rows(monkeypatch):
    """读侧相位过滤（2026-11-29 B3 追新批读侧半边）。

    归档混入另一套日界（OKX 原生 1D 的 16:00 UTC 根写进 1Dutc 系列）时，GET 命中
    既有发布头的适配路径只投影合同相位根（日线 00:00Z）——不得把两个不同观察区间
    的收盘混排成一条序列。与写侧降级守卫（degraded_result_preserves_previous_publication）
    同一原则：不成立的根不能当作已收盘行情展示。
    """
    from app.services.trading_workspace import publication as pub_module

    instrument_id, horizon = "xqqq-usdt", "daily"
    clean_rows = _traditional_rows(instrument_id, interval="1d", count=120)

    # 混入 20 根 16:00 UTC 原生日界根（模拟普通刷新污染），时间连续延伸在干净序列之后。
    last_clean_ms = TRADITIONAL_ORIGIN_MS + 119 * DAY_MS
    polluted_rows = list(clean_rows)
    for index in range(20):
        open_ms = last_clean_ms + 16 * 3_600_000 + index * DAY_MS
        ts_open = EPOCH + timedelta(milliseconds=open_ms)
        polluted_rows.append(
            {
                "instrument_id": instrument_id,
                "timeframe": "1d",
                "ts_open": ts_open.replace(tzinfo=None),
                "created_at": (ts_open + timedelta(days=1, hours=1)).replace(tzinfo=None),
                "open": Decimal("700"),
                "high": Decimal("701"),
                "low": Decimal("699"),
                "close": Decimal("700"),
                "volume": Decimal("1"),
                "source": SOURCE_KEY,
            }
        )

    body = _published_traditional_body(instrument_id, horizon)

    async def fake_served_view(self, view_key):
        assert view_key.startswith(f"{instrument_id}|{horizon}|traditional_")
        return _served_view(market=body)

    monkeypatch.setattr(pub_module.WorkspaceRefreshService, "served_view", fake_served_view)
    client, _enqueued = _patched_traditional_client(
        monkeypatch, instrument_id=instrument_id, horizon=horizon
    )
    # 用混相归档替换掉 harness 注入的干净行。
    instrument = _traditional_instrument(instrument_id)

    async def fake_instrument(session, market, resolved_id):
        return instrument if market == "traditional" else None

    async def fake_candles(session, resolved_id, resolved_interval, limit):
        assert resolved_interval == "1d"
        return list(polluted_rows)

    monkeypatch.setattr(endpoint_module, "_instrument_contract", fake_instrument)
    monkeypatch.setattr(endpoint_module, "_load_candles", fake_candles)

    with client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon, "instrument_id": instrument_id},
        )
    assert response.status_code == 200, response.text
    observations = response.json()["observations"]
    assert observations, "合同相位根应仍然投影（过滤不成立根，不是清空序列）"
    phases = {
        datetime.fromisoformat(str(item["event_time"]).replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .strftime("%H:%M")
        for item in observations
    }
    assert phases == {"00:00"}, f"16:00 原生根不得进入 1Dutc 序列投影: {sorted(phases)}"
    closes = [str(item["value"]) for item in observations]
    assert "700" not in closes, "污染根的价位不得出现在序列中"


def test_plan_review_exact_snapshot_isolates_original_tracking_and_events(monkeypatch, tmp_path):
    import asyncio

    from sqlalchemy import text

    with _U2Harness(tmp_path, monkeypatch) as h:
        stamp = "2026-11-18T00:00:00+00:00"

        async def seed():
            async with h.mgr.writer_session() as session:
                await session.execute(
                    text(
                        "INSERT INTO tw_judgment (judgment_id, snapshot_id, view_key, "
                        "instrument_id, "
                        "horizon, opportunity_id, state, trigger_json, invalidation_json, "
                        "as_of, published_at) "
                        "SELECT "
                        "'new','snap-2',view_key,instrument_id,horizon,opportunity_id,'closed', "
                        "trigger_json,invalidation_json,:stamp,:stamp FROM tw_judgment"
                    ),
                    {"stamp": stamp},
                )
                for jid in ["snap-1#opp-1", "new"]:
                    params = {"id": jid, "stamp": stamp}
                    await session.execute(
                        text(
                            "INSERT INTO tw_judgment_tracking (judgment_id, "
                            "opportunity_id, instrument_id, "
                            "horizon, status, updated_at) VALUES "
                            "(:id,'opp-1','btc-usdt-perp','daily',"
                            "'pending',:stamp)"
                        ),
                        params,
                    )
                    await session.execute(
                        text(
                            "INSERT INTO tw_judgment_event (event_id,judgment_id,opportunity_id,"
                            "instrument_id,horizon,kind,observed_at) VALUES (:id,:id,'opp-1',"
                            "'btc-usdt-perp','daily','trigger',:stamp)"
                        ),
                        params,
                    )

        asyncio.run(seed())
        url = "/api/v1/trading-workspace/opportunities/opp-1/judgments"
        scope = {"instrument_id": "btc-usdt-perp", "horizon": "daily", "limit": 1}
        latest = h.client.get(url, params=scope).json()
        assert latest["judgments"][0]["snapshot_id"] == "snap-2"
        assert list(latest["tracked"]["tracking"]) == ["new"]
        assert [e["judgment_id"] for e in latest["tracked"]["events"]] == ["new"]
        assert latest["tracked"]["backlog"]["unchecked_judgments"] == 1
        result = h.client.get(url, params={**scope, "snapshot_id": "snap-1"})
        assert result.status_code == 200
        payload = result.json()
        assert [row["snapshot_id"] for row in payload["judgments"]] == ["snap-1"]
        assert payload["lifecycle"]["judgment_id"] == "snap-1#opp-1"
        assert list(payload["tracked"]["tracking"]) == ["snap-1#opp-1"]
        assert [e["judgment_id"] for e in payload["tracked"]["events"]] == ["snap-1#opp-1"]
        assert h.client.get(url, params={**scope, "snapshot_id": "missing"}).status_code == 404
