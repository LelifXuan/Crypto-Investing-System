"""翻译提效批（2026-10-11）回归守卫。

覆盖四类效率契约:
- 腾讯 provider QPS 门：并发请求实际出网节奏 ≥ MIN_INTERVAL 间距
  （免费档 5 QPS 之下，避免 429 → 5 分钟退避的吞吐崩塌）；
- 标题/摘要在 translate_event_texts 内并行翻译；
- 翻译 worker 读写会话纪律：翻译发生在锁外，写合并进一次短
  writer session（静态守卫，§九.4）;
- 源目录扩展：8 源生效，美联储为官方级 macro 源。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from app.core.config import settings
from app.services.market_event_sources import load_market_event_sources
from app.services.translation import MarketEventTranslationService
from app.services.translation.providers.tencent import TencentTmtTranslationProvider

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_PATH = REPO_ROOT / "app" / "workers" / "market_event_translation.py"


class _FakeResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"Response": {"TargetText": "你好"}}


class _RecordingClient:
    """记录每次 post 的出网时刻，供 QPS 间距断言。"""

    def __init__(self) -> None:
        self.request_times: list[float] = []

    async def post(self, url: str, *, content: bytes, headers: dict):
        self.request_times.append(time.monotonic())
        return _FakeResponse()


@pytest.mark.asyncio
async def test_tencent_rate_gate_enforces_min_interval():
    client = _RecordingClient()
    provider = TencentTmtTranslationProvider()
    provider._next_slot_at = 0.0
    texts = [f"item-{i}" for i in range(4)]

    await asyncio.gather(
        *(
            provider._translate_one(text, source_language="en", target_language="zh", client=client)
            for text in texts
        )
    )

    assert len(client.request_times) == 4
    gaps = [
        later - earlier
        for earlier, later in zip(client.request_times, client.request_times[1:], strict=False)
    ]
    min_interval = TencentTmtTranslationProvider.MIN_INTERVAL_SECONDS
    assert all(gap >= min_interval * 0.9 for gap in gaps), f"QPS 门失效: {gaps}"
    total = client.request_times[-1] - client.request_times[0]
    assert total >= min_interval * 3 * 0.9, f"4 请求未按间距排队: {total}"


@pytest.mark.asyncio
async def test_translate_event_texts_translates_title_and_summary_in_parallel(monkeypatch):
    """标题与摘要必须并行（此前串行 await，每事件 2 个网络往返）。"""

    class ConcurrentStubProvider:
        def __init__(self) -> None:
            self.in_flight = 0
            self.max_in_flight = 0

        async def translate_many(self, texts, *, source_language, target_language, client):
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            await asyncio.sleep(0.05)
            self.in_flight -= 1
            return [f"译:{text}" for text in texts]

    stub = ConcurrentStubProvider()
    monkeypatch.setattr(
        "app.services.translation.providers.router.get_translation_provider",
        lambda key: stub,
    )
    service = MarketEventTranslationService(enabled=True, provider="stub")
    bundle = await service.translate_event_texts("Bitcoin ETF approved", "Inflows hit record")
    assert bundle.translation_status == "translated"
    assert bundle.translated_title == "译:Bitcoin ETF approved"
    assert bundle.translated_summary == "译:Inflows hit record"
    assert stub.max_in_flight == 2, f"标题与摘要未并行: max={stub.max_in_flight}"


@pytest.mark.asyncio
async def test_provider_backoff_window_is_short(monkeypatch):
    """429 退避 300s → 30s：一次限流不应停摆整个 provider 五分钟。"""
    monkeypatch.setattr(MarketEventTranslationService, "_provider_backoff_until", {})
    service = MarketEventTranslationService(enabled=True, provider="tencent_tmt")
    marked = service._mark_provider_backoff("RequestLimitExceeded: QPS limit exceeded")
    assert marked
    assert service._provider_in_backoff()
    until = service._provider_backoff_until["tencent_tmt"] - time.monotonic()
    assert 10 <= until <= 60, f"429 退避窗口异常: {until:.1f}s"


def test_worker_translates_outside_writer_session():
    """静态守卫（§九.4）：读会话批量读 → 锁外并发翻译 → 一次短 writer session 落库。"""
    src = WORKER_PATH.read_text(encoding="utf-8")
    start = src.index("async def _translate_event_ids")
    body = src[start : src.index("\n    def _log_failure", start)]
    read_idx = body.index("async with db_manager.session() as session:")
    gather_idx = body.index("await asyncio.gather(")
    write_idx = body.index("async with db_manager.writer_session() as session:")
    assert read_idx < gather_idx < write_idx, "翻译必须发生在读会话之后、写会话之前（锁外）"
    # 翻译与网络调用不得出现在 writer session 块内：写块之后不允许再出现
    # translate_event_texts / gather。
    tail = body[write_idx:]
    assert "translate_event_texts" not in tail
    assert "asyncio.gather" not in tail
    # 共享 client：批次级 AsyncClient，禁止每事件新建。
    assert "shared_client" in body
    # backlog 扫描是纯读，同样不得占用 writer session。
    backlog = src[src.index("async def _load_backlog_batch") : start]
    assert "db_manager.session()" in backlog
    assert "writer_session" not in backlog


def test_indicator_monitor_refresh_uses_per_phase_short_writer_sessions():
    """静态守卫（§九.4，2026-10-11 翻译提效批）：desktop_light 周期刷新
    不得把 macro/onchain/逐品种 technical 的网络同步包进单一 writer
    session——冷库首轮会持锁数分钟，饿死翻译与其他写入。"""
    monitor_path = REPO_ROOT / "app" / "workers" / "indicator_monitor.py"
    src = monitor_path.read_text(encoding="utf-8")
    body = src[src.index("async def _run_lightweight_refresh") : src.index("@staticmethod")]
    # 过期判定走读会话
    read_idx = body.index("async with db_manager.session() as session:")
    assert read_idx < body.index("run_macro_sync("), "过期判定必须是读会话"
    # 宏观阶段（T1/I2）：经 run_macro_sync 在写锁外取源，阶段体不得自开写会话
    macro_phase = body[
        body.index("async def _macro_phase") : body.index("await asyncio.wait_for(_macro_phase()")
    ]
    assert "run_macro_sync(" in macro_phase
    assert "writer_session" not in macro_phase, "宏观取源不得在 writer 会话内执行"
    # onchain 与 technical 阶段仍各自独立短写会话（≥2；宏观阶段已由
    # run_macro_sync 管理自己的短写会话，不再在此计数）
    assert body.count("async with db_manager.writer_session() as session:") >= 2
    # 逐品种循环在每个品种内开短写会话（锁跨度 = 单品种同步）
    per_instrument = body[body.index("for instrument_id in stale_instruments") :]
    assert "db_manager.writer_session()" in per_instrument
    # 整个函数不得存在包住全部阶段的单一外层写会话
    assert "async with db_manager.writer_session() as session:\n            service" not in body


def test_feed_sync_does_not_hold_writer_session_across_network():
    """静态守卫（§九.4）：feed worker run_once 不再外层持锁；同步按源使用
    短写会话，网络抓取（_fetch_feed）必须在写会话之外。"""
    feed_worker = (REPO_ROOT / "app" / "workers" / "market_events_feed.py").read_text(
        encoding="utf-8"
    )
    run_once = feed_worker[
        feed_worker.index("async def run_once") : feed_worker.index("async def _run_loop")
    ]
    assert "writer_session" not in run_once, "run_once 不得外层持有写会话"
    feed_service = (REPO_ROOT / "app" / "services" / "market_events_feed.py").read_text(
        encoding="utf-8"
    )
    body = feed_service[
        feed_service.index("async def sync_default_feeds") : feed_service.index(
            "async def _persist_entries"
        )
    ]
    fetch_idx = body.index("await self._fetch_feed(client, source)")
    persist_call = body.index("await self._persist_entries(source, entries, instruments)")
    assert fetch_idx < persist_call
    assert "db_manager.writer_session()" not in body, "抓取循环内不得开写会话"
    persist_body = feed_service[
        feed_service.index("async def _persist_entries") : feed_service.index(
            "async def _fetch_feed"
        )
    ]
    assert "async with db_manager.writer_session() as session:" in persist_body
    # 网络请求（client.get）不得出现在 _persist_entries 的写会话内
    assert "client.get" not in persist_body


def test_source_catalog_includes_new_official_and_media_sources():
    sources = {item.source_id: item for item in load_market_event_sources()}
    for source_id in (
        "macro.federalreserve.press",
        "crypto.blockworks.feed",
        "crypto.newsbtc.rss",
        "crypto.utoday.rss",
    ):
        assert source_id in sources, f"缺少新源 {source_id}"
        assert sources[source_id].enabled
    fed = sources["macro.federalreserve.press"]
    assert fed.official_priority == "official"
    assert "macro" in fed.tags
    assert sources["crypto.blockworks.feed"].access_mode == "atom"
    assert len(sources) >= 8
    # 兼容旧批次的既有源不回归
    for legacy in ("crypto.cointelegraph.markets", "crypto.panews.rss"):
        assert legacy in sources


def test_translation_defaults_sized_for_qps_gate():
    """批次与并发默认值与 QPS 门匹配（batch 12 × 2 文本，事件并发 4）。"""
    assert settings.market_events_translation_batch_size >= 12
    assert 3 <= settings.market_events_translation_concurrency <= 8
    assert TencentTmtTranslationProvider.MIN_INTERVAL_SECONDS <= 1 / 4
