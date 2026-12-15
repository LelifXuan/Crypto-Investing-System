"""B3 一次性隔离探针：逐源实抓 + 隔离库落库（2026-11-25）。

用法：
  WORKER_PROFILE=none LOCAL_BOOTSTRAP_WARMUP_ENABLED=false \
  DATABASE_URL=sqlite+aiosqlite:///runtime/b3_isolation_20261125.db \
  ./runtime_python/python.exe scripts/b3_probe_20261125.py

只读目标源列表，不碰生产库。跑完后隔离库按 §十二.5 删除。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone

import httpx

TARGET_SOURCES = [
    "crypto.theblock.rss",
    "crypto.decrypt.feed",
    "macro.federalreserve.press",
]


async def main() -> int:
    from app.core.db import db_manager
    from app.repositories.market_repository import MarketRepository
    from app.services.market_event_sources import load_market_event_sources
    from app.services.market_events_feed import MarketEventFeedService

    catalog = {s.source_id: s for s in load_market_event_sources()}
    service = MarketEventFeedService(MarketRepository(None))
    result: dict = {
        "probed_at": datetime.now(timezone.utc).isoformat(),
        "proxy": "none-configured-direct-only",
        "sources": {},
    }
    await db_manager.connect()
    try:
        async with db_manager.session() as session:
            instruments = await MarketRepository(session).list_instruments()
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            for source_id in TARGET_SOURCES:
                source = catalog.get(source_id)
                if source is None or not source.enabled:
                    result["sources"][source_id] = {"status": "missing-or-disabled"}
                    continue
                try:
                    entries = await service._fetch_feed(client, source)
                except Exception as exc:  # noqa: BLE001 - 探针如实记录
                    result["sources"][source_id] = {
                        "status": "fetch-failed",
                        "error": f"{type(exc).__name__}: {exc}"[:300],
                    }
                    continue
                latest = (
                    max(e.source_published_at or e.published_at for e in entries).isoformat()
                    if entries
                    else None
                )
                saved = await service._persist_entries(source, entries, instruments)
                result["sources"][source_id] = {
                    "status": "success",
                    "entry_url": source.entry_url,
                    "fetched": len(entries),
                    "persisted": len(saved),
                    "latest_source_time": latest,
                }
    finally:
        await db_manager.disconnect()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    out = os.environ.get("B3_PROBE_OUTPUT", "reports/b3/b3_probe_20261125.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print(f"evidence -> {out}", file=sys.stderr)
    failed = [k for k, v in result["sources"].items() if v.get("status") != "success"]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
