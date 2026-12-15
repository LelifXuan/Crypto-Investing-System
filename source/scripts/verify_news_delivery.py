"""Probe real news delivery and synthetic upstream outage in disposable per-source DBs.

Run from source/ with python scripts/verify_news_delivery.py OUTPUT_DIRECTORY.
Use a new directory for each batch. Add --auto for the application's detected route.
Each source gets its own /context view because the page shows only 12 newest stories.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def isolate(root):
    os.environ.update(
        APP_RUNTIME_ROOT=str(root),
        DATABASE_URL=f"sqlite+aiosqlite:///{(root / 'probe.db').as_posix()}",
        WORKER_PROFILE="none",
        LOCAL_BOOTSTRAP_WARMUP_ENABLED="false",
        MARKET_EVENTS_TRANSLATE_ENABLED="false",
        MARKET_EVENTS_TRANSLATION_WORKER_ENABLED="false",
        AUTO_CREATE_SCHEMA="true",
        LOCAL_AUTO_BOOTSTRAP_ENABLED="true",
        SINGLE_USER_MODE="true",
    )


async def capture(browser, base, source_id, expected, screenshot):
    page = await browser.new_page(viewport={"width": 2560, "height": 1440})
    errors = []
    page.on("pageerror", lambda _: errors.append("pageerror"))
    page.on("console", lambda msg: errors.append("console") if msg.type == "error" else None)
    page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)
    async with page.expect_response(
        lambda r: "/api/v1/marketevents?" in r.url, timeout=10000
    ) as req:
        nav = await page.goto(base + "/context", wait_until="domcontentloaded")
    response = await req.value
    items = (await response.json())["items"]
    stories = page.locator("details[data-mc-news-id]")
    await stories.first.wait_for(timeout=6000)
    await page.wait_for_load_state("networkidle", timeout=10000)
    await stories.first.locator("summary").click()
    await stories.first.locator("footer").wait_for()
    rendered = await stories.evaluate_all("""els=>els.map(e=>[e.dataset.mcNewsId,
        e.querySelector('h4').textContent,e.querySelector('strong').textContent])""")
    await page.screenshot(path=screenshot, full_page=True)
    await page.close()
    if errors:
        logging.warning("Errors %r", errors)
    assert nav.status == response.status == 200
    assert 0 < len(items) <= 12
    assert rendered == [[i["event_id"], i["title"], i["source"]] for i in items]
    assert all(
        i["payload_json"]["source_id"] == source_id
        and expected[i["event_id"]] == i["title"]
        and i["ts_event"]
        for i in items
    )
    return {
        "status": response.status,
        "context": nav.status,
        "errors": errors,
        "count": len(items),
        "ids": [i["event_id"] for i in items],
    }


async def probe(output, sid, route, row):
    import uvicorn
    from playwright.async_api import async_playwright
    from sqlalchemy import select

    from app import main
    from app.db.models.market import MarketEvent
    from app.services import market_events_feed as feed
    from app.services.network.http_client_factory import client_for_source, get_proxy_state
    from app.services.network.proxy_detector import (
        _env_proxy_candidates,
        _windows_system_proxy_candidates,
        _winhttp_proxy_candidates,
    )
    from app.workers.market_events_feed import market_event_feed_worker
    from scripts.create_verification_db import create_browser_fixture_database

    assert main.settings.database_url == os.environ["DATABASE_URL"]
    await create_browser_fixture_database(Path(os.environ["APP_RUNTIME_ROOT"]) / "probe.db")
    source = next(s for s in feed.load_market_event_sources() if s.enabled and s.source_id == sid)
    proxy = None
    if route == "proxy":
        candidates = (
            _env_proxy_candidates()
            + _windows_system_proxy_candidates()
            + _winhttp_proxy_candidates()
        )
        proxy = next((c.url for c in candidates if c.protocol in {"http", "https"}), None)
        if not proxy:
            row["error"] = "no_configured_proxy"
            return

    async def observe(response):
        await response.aread()
        row["http"].append(
            {
                "code": response.status_code,
                "bytes": len(response.content),
                "sha256": hashlib.sha256(response.content).hexdigest(),
            }
        )

    def offline(request):
        row["injected_failures"] += 1
        raise httpx.ConnectError("synthetic_feed_offline", request=request)

    async def run(failure=False):
        def client(source_key, **kwargs):
            if failure:
                return httpx.AsyncClient(transport=httpx.MockTransport(offline), **kwargs)
            if route == "auto":
                row["proxy_detected"] = get_proxy_state().proxy_detected
                return client_for_source(source_key, event_hooks={"response": [observe]}, **kwargs)
            return httpx.AsyncClient(
                trust_env=False, proxy=proxy, event_hooks={"response": [observe]}, **kwargs
            )

        with (
            patch.object(feed, "load_market_event_sources", return_value=[source]),
            patch.object(feed, "client_for_source", client),
        ):
            return await asyncio.wait_for(market_event_feed_worker.run_once(), 25)

    async def rows():
        async with main.db_manager.session() as session:
            events = (await session.scalars(select(MarketEvent))).all()
            return {
                e.event_id: e.title
                for e in events
                if e.payload_json.get("source_id") == sid and e.title and e.ts_event
            }

    # Explicitly route only the feed. Skip unrelated proxy auto-discovery at startup.
    with socket.socket() as sock, patch.object(main, "init_network"):
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(main.app, log_config=None, access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("startup")
                await asyncio.sleep(0.05)
            # Record only the exception class. A transport message may contain
            # addresses or credentials and must stay out of verification files.
            with patch.object(feed.logger, "warning", wraps=feed.logger.warning) as log:
                row["worker_saved"] = await run()
                for call in log.call_args_list:
                    if "feed fetch failed" in call.args[0] and call.args[1] == sid:
                        row["fetch_error"] = call.args[2]
            expected = await rows()
            row["readback"] = len(expected)
            if not expected:
                row["error"] = "empty_source"
                return
            assert len(expected) == row["worker_saved"]
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    row["live"] = await capture(
                        browser, base, sid, expected, output.with_suffix(".png")
                    )
                    with patch.object(feed.logger, "warning", wraps=feed.logger.warning) as log:
                        row["offline_saved"] = await run(True)
                        row["failure_logged"] = any(
                            "feed fetch failed" in call.args[0] and call.args[1] == sid
                            for call in log.call_args_list
                        )
                    assert row["failure_logged"]
                    assert row["injected_failures"] == 1 and not row["offline_saved"]
                    assert await rows() == expected
                    row["retained"] = await capture(
                        browser, base, sid, expected, output.with_suffix(".offline.png")
                    )
                    assert row["retained"] == row["live"]
                    row["passed"] = not row["live"]["errors"]
                finally:
                    await browser.close()
        finally:
            server.should_exit = True
            await task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("source", nargs="?")
    parser.add_argument("route", nargs="?", choices=("direct", "proxy", "auto"))
    parser.add_argument("--auto", action="store_true", help="Test the application's normal route")
    args = parser.parse_args()
    if not __debug__:
        parser.error("This verifier requires Python assertions.")
    if bool(args.source) != bool(args.route):
        parser.error("Specify both source and route, or neither.")
    if args.source and args.auto:
        parser.error("For a single source, specify auto as the route.")
    out = args.output.resolve()
    # Only the batch owner creates a new evidence directory. Its individual
    # probes share it, but must never overwrite a previous route's evidence.
    out.mkdir(parents=True, exist_ok=bool(args.source))
    with tempfile.TemporaryDirectory(prefix="news-check-") as tmp:
        isolate(Path(tmp))
        from app.services.market_event_sources import load_market_event_sources

        jobs = [
            (s.source_id, route)
            for s in load_market_event_sources()
            if s.enabled
            for route in (("auto",) if args.auto or args.route == "auto" else ("direct", "proxy"))
        ]
        if args.source:
            sid, route = args.source, args.route
            if (sid, route) not in jobs:
                raise SystemExit("Expected an enabled source and a valid route")
            dest = out / f"{sid}-{route}.json"
            if dest.exists():
                parser.error("Use a new output directory to preserve previous evidence.")
            row = {
                "source": sid,
                "route": route,
                "http": [],
                "injected_failures": 0,
                "utc": datetime.now(UTC).isoformat(),
                "passed": False,
            }
            try:
                asyncio.run(probe(dest, sid, route, row))
            except Exception as exc:
                import traceback

                row["error"] = type(exc).__name__
                row["line"] = [
                    f.lineno
                    for f in traceback.extract_tb(exc.__traceback__)
                    if f.filename == __file__
                ]
            finally:
                dest.write_text(json.dumps(row, indent=2) + "\n", encoding="utf8")
            return 0 if row["passed"] else 1

        def launch(pair):
            sid, route = pair
            result = subprocess.run(
                [sys.executable, __file__, str(out), sid, route],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            path = out / f"{sid}-{route}.json"
            if not path.exists():
                logging.error("%s %s missing result (exit %s)", sid, route, result.returncode)
                return False
            row = json.loads(path.read_text(encoding="utf8"))
            passed = result.returncode == 0 and row["passed"]
            logging.log(
                logging.INFO if passed else logging.ERROR,
                "%s %s saved=%s status=%s",
                sid,
                route,
                row.get("worker_saved"),
                "ok" if passed else row.get("error", "probe_failed"),
            )
            return passed

        logging.basicConfig(level=logging.INFO)
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(launch, jobs))
        if not results or not all(results):
            return 1
        evidence = {}
        for sid, route in jobs:
            path = out / f"{sid}-{route}.json"
            evidence.setdefault(sid, {})[route] = json.loads(path.read_text(encoding="utf8"))
        (out / "delivery.json").write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
