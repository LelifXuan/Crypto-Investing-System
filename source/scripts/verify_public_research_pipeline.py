"""Opt-in public evidence archive/collector/REST/UI proof in a disposable runtime.

No paid calls or production DB. The worker profile stays none: one explicit
collector pass is executed and joined before the owned read-only backend starts.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from run_verification import PROJECT_ROOT, owned_backend, verification_environment

sys.path.insert(0, str(PROJECT_ROOT))


async def probe_paths(output):
    from app.integrations.research_public import ResearchPublicClient
    from app.repositories.research_documents import ResearchDocumentStore
    from app.services.network.proxy_detector import detect_proxy
    from app.services.research_public_archive import PublicEvidenceCapture, encoded_facts

    proxy = detect_proxy().selected_proxy
    store = ResearchDocumentStore(output / "network-documents")
    results = []
    for name, selected in [("direct", None), ("proxy", proxy)]:
        if name == "proxy" and not selected:
            results.append({"path": name, "status": "proxy_not_detected"})
            continue
        async with httpx.AsyncClient(proxy=selected, trust_env=False, timeout=25) as http:
            client = ResearchPublicClient(http)
            for asset, source in [("ETH", "validatorqueue"), ("HYPE", "hyperliquid")]:
                now = datetime.now(timezone.utc)
                parameters = (
                    {"days": 90}
                    if asset == "ETH"
                    else {
                        "start_ms": int((now - timedelta(days=1)).timestamp() * 1000),
                        "end_ms": int(now.timestamp() * 1000),
                    }
                )
                capture = PublicEvidenceCapture(source, store, parameters)
                result = {"path": name, "asset": asset, "source": source}
                try:
                    facts = await (
                        client.staking_queue(**parameters, observer=capture.observe)
                        if asset == "ETH"
                        else client.assistance_fund(**parameters, observer=capture.observe)
                    )
                    result.update(
                        status="ready",
                        fact_count=len(facts),
                        input_document=store.put(encoded_facts(facts)),
                    )
                except Exception as exc:
                    result.update(status="source_unavailable", error_type=type(exc).__name__)
                result.update(capture.metadata())
                results.append(result)
                print(f"public path={name} asset={asset} status={result['status']}", flush=True)
    return results


async def collect_once(runtime, output):
    from app.core.db import DatabaseManager
    from app.db.models.eventing import EventStore
    from app.repositories.research_documents import ResearchDocumentStore
    from app.services.refresh_jobs import RefreshJobService
    from app.services.research_evidence import ResearchEvidenceService
    from app.workers.research_public import PublicResearchWorker

    database, jobs = DatabaseManager(), RefreshJobService()
    await database.connect()
    try:
        await database.create_tables(EventStore.__table__)
        service = ResearchEvidenceService(
            database, ResearchDocumentStore(runtime / "data" / "research" / "documents")
        )
        worker = PublicResearchWorker(service, jobs)
        receipts = await worker.run_once()
        assert len(receipts) == 2
        terminal = await asyncio.gather(
            *(jobs.wait(r.job_id, timeout_seconds=120) for r in receipts)
        )
        assert all(r.status == "success" for r in terminal)
        views = {
            asset: (await service.view(asset, jobs, allow_refresh=False)).model_dump(mode="json")
            for asset in ["ETH", "HYPE"]
        }
        immediate = await worker.run_once()
        (output / "collector.json").write_text(
            json.dumps(
                {
                    "one_explicit_pass": True,
                    "automatic_workers": False,
                    "jobs": [r.model_dump(mode="json") for r in terminal],
                    "views": views,
                    "immediate_next_pass_enqueued": len(immediate),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        assert all(v["status"] == "ready" and v["records"] for v in views.values()), (
            "public collection unavailable; inspect collector.json and collector.log"
        )
        assert not immediate  # Successful cadence survives a new pass.
        return views
    finally:
        await jobs.shutdown()
        await database.disconnect()
        source = runtime / "data" / "research" / "documents"
        if source.exists():
            shutil.copytree(source, output / "documents")


def browser_proof(base_url, output):
    from playwright.sync_api import expect, sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in [(2560, 1440), (2560, 1600), (390, 844)]:
            page = browser.new_page(
                viewport={"width": width, "height": height}, reduced_motion="reduce"
            )
            errors, console = [], []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            page.on(
                "console",
                lambda message, console=console: (
                    console.append(message.text) if message.type in {"error", "warning"} else None
                ),
            )
            page.goto(base_url + "/research-page")
            for asset in ["ETH", "HYPE"]:
                page.locator(f'[data-research-asset="{asset}"]').click()
                expect(page.locator("#research-evidence")).to_contain_text(f"{asset} 相关证据")
                expect(page.locator("#research-evidence")).to_contain_text("最近核验")
                expect(page.locator("#research-evidence")).not_to_contain_text("来源暂不可用")
            page.get_by_role("button", name="查看证据覆盖", exact=True).click()
            expect(page.locator('[data-coverage="assistance_fund_burned_stock"]')).to_contain_text(
                "已有发布 / 事实"
            )
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            page.locator("#research-context h2").click()
            page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
            page.wait_for_timeout(200)
            page.screenshot(path=str(output / f"public-HYPE-{width}x{height}.png"), full_page=True)
            results.append(
                {
                    "viewport": [width, height],
                    "pageerrors": errors,
                    "console": console,
                    "overflow": False,
                    "public_text": page.locator("#research-evidence").inner_text(),
                }
            )
            assert not errors and not console
            page.close()
        browser.close()
    (output / "browser-proof.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def verify(output, port):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    summary = {"status": "running", "production_database_used": False, "paid_calls": False}
    try:
        with tempfile.TemporaryDirectory(prefix="cis-public-research-") as temporary:
            runtime = Path(temporary)
            env = verification_environment(runtime, output, port)
            os.environ.update({**env, "RESEARCH_EXTERNAL_READS_ENABLED": "true"})
            handler = logging.FileHandler(output / "collector.log", encoding="utf-8")
            logger = logging.getLogger("uvicorn.error")
            logger.setLevel(logging.INFO)
            logger.addHandler(handler)
            try:
                paths = asyncio.run(probe_paths(output))
                (output / "network-paths.json").write_text(
                    json.dumps(paths, indent=2), encoding="utf-8"
                )
                views = asyncio.run(collect_once(runtime, output))
            finally:
                logger.removeHandler(handler)
                handler.close()
            # Existing facts remain readable; UI checks must not start unrelated
            # OKX cold-history requests or spend any CoinGlass quota.
            with owned_backend(env, output, port):
                readbacks = {}
                with httpx.Client(base_url=env["BASE_URL"], trust_env=False, timeout=30) as http:
                    for asset in ["ETH", "HYPE"]:
                        view = http.get(f"/api/v1/research/evidence/{asset}").json()
                        assert view["records"] == views[asset]["records"]
                        attempt_id = view["source_attempt_id"]
                        audit = http.get(f"/api/v1/research/source-attempts/{attempt_id}")
                        audit.raise_for_status()
                        attempt = audit.json()
                        proof = http.post(f"/api/v1/research/source-attempts/{attempt_id}/verify")
                        proof.raise_for_status()
                        assert proof.json()["matched"] and not proof.json()["network_used"]
                        for document in attempt["documents"]:
                            digest = document["body_sha256"]
                            from app.repositories.research_documents import ResearchDocumentStore

                            assert (
                                hashlib.sha256(
                                    ResearchDocumentStore(
                                        runtime / "data" / "research" / "documents"
                                    ).get(digest)
                                ).hexdigest()
                                == digest
                            )
                        readbacks[asset] = {
                            "view": view,
                            "attempt": attempt,
                            "verification": proof.json(),
                        }
                (output / "rest-proof.json").write_text(
                    json.dumps(readbacks, indent=2), encoding="utf-8"
                )
                browser_proof(env["BASE_URL"], output)
        summary.update(
            status="passed",
            runtime_removed=not runtime.exists(),
            network_paths=[
                {"path": r["path"], "asset": r.get("asset"), "status": r["status"]} for r in paths
            ],
        )
    except BaseException as exc:
        summary.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        if "runtime" in locals():
            summary["runtime_removed"] = not runtime.exists()
        (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--port", default=8004, type=int)
    args = parser.parse_args()
    verify(args.output, args.port)
