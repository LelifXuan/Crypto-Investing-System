"""B3 数据源隔离状态守卫（2026-11-25）。

B3 要求逐来源用隔离空库核对真实数据。已验证的来源必须登记在此，
新增启用来源若未登记会直接让本测试失败，避免被默认成"已验证"。

验证证据：tests/fixtures/tech-debt/，按来源登记采集、读回及页面保旧记录。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.services.market_event_sources import load_market_event_sources

# Older fetch-only evidence remains independently checked.
FETCH_EVIDENCE = {
    "crypto.theblock.rss": "tests/fixtures/tech-debt/b3_probe_20261125.json",
    "crypto.decrypt.feed": "tests/fixtures/tech-debt/b3_probe_20261125.json",
    "macro.federalreserve.press": "tests/fixtures/tech-debt/b3_probe_20261125.json",
    "crypto.cointelegraph.markets": "tests/fixtures/tech-debt/b3_probe_20261202.json",
    "crypto.newsbtc.rss": "tests/fixtures/tech-debt/b3_probe_20261202.json",
    "crypto.utoday.rss": "tests/fixtures/tech-debt/b3_probe_20261202.json",
}
DELIVERY = Path(__file__).parent / "fixtures" / "tech-debt" / "news_delivery_20261213.json"

# 明确尚未验证、不得冒充可用的来源。
KNOWN_UNVERIFIED: set[str] = set()


def test_every_enabled_source_has_isolation_status() -> None:
    enabled = {s.source_id for s in load_market_event_sources() if s.enabled}
    tracked = set(json.loads(DELIVERY.read_text(encoding="utf-8"))) | KNOWN_UNVERIFIED
    assert enabled == tracked, (
        f"新闻源目录变化：enabled={sorted(enabled)} tracked={sorted(tracked)}。"
        "新增来源必须先走隔离实抓再登记为 verified，或明确列入 KNOWN_UNVERIFIED。"
    )


def test_verified_sources_have_success_evidence() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for source_id, evidence in FETCH_EVIDENCE.items():
        payload = json.loads((repo_root / evidence).read_text(encoding="utf-8"))
        entry = payload["sources"][source_id]
        assert entry["status"] == "success", f"{source_id} 证据非 success：{entry}"
        assert entry["persisted"] >= 1, f"{source_id} 隔离库落库为 0"
        if "routes" in entry:
            assert set(entry["routes"]) == {"direct", "proxy"}
            for route, result in entry["routes"].items():
                assert result["status"] == "success", (source_id, route)
                assert result["fetched"] == result["persisted"] == result["readback"] > 0
                assert result["source_identity_verified"] and result["title_and_time_nonempty"]


def test_worker_delivery_and_outage_evidence_for_both_routes() -> None:
    for source, routes in json.loads(DELIVERY.read_text(encoding="utf-8")).items():
        assert set(routes) == {"direct", "proxy"}, source
        for route, row in routes.items():
            assert (row["source"], row["route"]) == (source, route)
            assert row["passed"] and row["utc"].endswith("+00:00")
            assert row["http"][-1]["code"] == 200 and row["http"][-1]["bytes"] > 0
            assert row["worker_saved"] == row["readback"] > 0
            assert row["failure_logged"] and row["injected_failures"] == 1
            assert row["offline_saved"] == 0
            live = row["live"]
            assert live["status"] == live["context"] == 200 and not live["errors"]
            assert live["count"] == len(set(live["ids"])) == min(12, row["readback"])
            assert live == row["retained"]
