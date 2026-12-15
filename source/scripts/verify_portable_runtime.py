"""Launch verified portable bytes with their own Python and a disposable cold DB.

No production history is copied. Workers, warmup and paid/external reads are
disabled. The embedded .env remains intact and is removed with the extraction.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from run_verification import (
    ensure_port_available,
    stop_process,
    verification_environment,
    wait_for_backend,
)
from verify_portable_package import PREFIX, verify


def package_environment(source: Path, output: Path, port: int) -> dict[str, str]:
    env = verification_environment(source / "runtime", output, port)
    # The application version must come from the extracted package, never the shell.
    env.pop("APP_VERSION", None)
    env.update(
        PYTHONHOME="",
        PYTHONPATH="",
        PYTHONNOUSERSITE="1",
        APP_RESOURCE_ROOT=str(source),
        APP_BUNDLE_ROOT=str(source),
        APP_RELEASE_ROOT=str(source),
    )
    return env


def validate_origins(origins: dict, source: Path) -> dict[str, str]:
    """A local import must not quietly borrow the developer's source/runtime."""
    checked = {}
    for name in (
        "app.main",
        "fastapi",
        "sqlalchemy",
        "uvicorn",
        "httpx",
        "pydantic",
        "Crypto.Hash.keccak",
        "Crypto.Hash._keccak",
    ):
        actual = Path(origins[name]).resolve()
        expected = source / ("app" if name == "app.main" else "runtime_python")
        if not actual.is_relative_to(expected.resolve()):
            raise ValueError("portable_import_outside_bundle")
        checked[name] = actual.relative_to(source.resolve()).as_posix()
    return checked


@contextmanager
def embedded_backend(source: Path, env: dict[str, str], output: Path, port: int):
    ensure_port_available(port)
    with (output / "backend.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                str(source / "runtime_python/python.exe"),
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=source,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            wait_for_backend(process, port)
            yield
        finally:
            stop_process(process)


def check_workspaces(browser, base_url: str, output: Path) -> list[dict]:
    """Use the launcher URL. A bare slash opens the separate environment page."""
    from playwright.sync_api import expect

    page = browser.new_page(viewport={"width": 2560, "height": 1440})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("response", lambda res: errors.append(res.status) if res.status >= 400 else None)
    checks = []
    for market, assets in (
        ("crypto", {"btc-usdt-perp", "eth-usdt-perp", "hype-usdt-perp", "okb-usdt-perp"}),
        ("traditional", {"xaut-usdt", "xqqq-usdt"}),
    ):
        response = page.goto(f"{base_url}/{market}", wait_until="domcontentloaded")
        assert response.status == 200 and "Market Research Terminal" in page.title()
        empty = page.locator('#page-root .tws-empty[role="status"]')
        expect(empty).to_contain_text("暂时没有可展示的行情")
        options = page.locator(".tws-instrument-item")
        expect(options).to_have_count(len(assets))
        assert set(options.evaluate_all("els => els.map(e => e.dataset.wsInstrument)")) == assets
        for link in ("/stocks/indicators", "/stocks/structure"):
            expect(page.locator(f'.app-sidebar a[href="{link}"]')).to_be_visible()
        daily = page.locator('[data-ws-horizon="daily"]')
        daily.click()
        expect(daily).to_have_attribute("aria-pressed", "true")
        expect(empty).to_be_visible()
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        page.screenshot(path=output / f"cold-{market}-2560x1440.png", full_page=True)
        assert not errors, errors
        checks.append(
            {
                "viewport": "2560x1440",
                "market": market,
                "assets": sorted(assets),
                "status": "passed",
                "interactions": "offline cold state, stock navigation, daily horizon",
            }
        )
    page.close()
    return checks


def check_ui(
    base_url: str, output: Path, version: str, landing_path: str = "/research-page"
) -> list[dict]:
    # Browser plugin not available; use the project's Python Playwright workflow.
    from playwright.sync_api import expect, sync_playwright

    checks = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            if landing_path == "/crypto":
                return check_workspaces(browser, base_url, output)
            # Older bundles still expose the historical research reader.
            for width, height in ((2560, 1440), (2560, 1600), (390, 844)):
                page = browser.new_page(viewport={"width": width, "height": height})
                errors = []
                page.on("pageerror", lambda err, errors=errors: errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg, errors=errors: (
                        errors.append(msg.text) if msg.type == "error" else None
                    ),
                )
                response = page.goto(base_url + "/", wait_until="domcontentloaded")
                assert response.status == 200 and page.url == base_url + landing_path
                if landing_path == "/monitoring-page":
                    expect(page.locator(".macro-home-page")).to_be_visible()
                    page.screenshot(
                        path=str(output / f"macro-{width}x{height}.png"), full_page=True
                    )
                    nav_toggle = page.locator('[data-shell-action="open-nav"]')
                    if nav_toggle.is_visible():
                        nav_toggle.click()
                    page.locator('.app-sidebar [data-page-link="research-workbench"]').click()
                    page.wait_for_url("**/research-page")
                assert "Market Research Terminal" in page.title()
                reading = page.locator("[data-reading-version]")
                expect(reading).to_have_attribute("data-reading-version", version)
                expect(reading).to_have_attribute("data-reading-regime", "missing")
                page.locator('[data-research-asset="HYPE"]').click()
                expect(page.locator(".research-funding-takeaway")).to_contain_text("2026-11-06")
                page.get_by_role("button", name="展开覆盖明细", exact=True).click()
                expect(page.locator(".research-schedule-node")).to_have_count(13)
                assert not page.locator("vite-error-overlay,nextjs-portal").count()
                assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
                page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
                page.screenshot(path=str(output / f"cold-{width}x{height}.png"), full_page=True)
                page.get_by_role("button", name="收起覆盖明细", exact=True).click()
                expect(page.locator("#research-coverage-body")).to_be_hidden()
                assert page.locator("[data-research-strategy]").count() == 0
                assert page.locator("[data-reading-save]").count() == 0
                page.locator('[data-research-asset="ETH"]').click()
                expect(page.locator('[data-research-asset="ETH"]')).to_have_attribute(
                    "aria-pressed", "true"
                )
                page.screenshot(path=str(output / f"asset-{width}x{height}.png"), full_page=True)
                assert not errors, errors
                checks.append(
                    {
                        "viewport": f"{width}x{height}",
                        "status": "passed",
                        "pageerrors": errors,
                        "cold_prices": "explicit missing, no invented direction",
                        "interactions": (
                            "macro landing/research entry/HYPE 13 nodes/"
                            "coverage collapse/ETH isolation"
                        ),
                    }
                )
                page.close()
        finally:
            browser.close()
    return checks


def run(archive: Path, output: Path, port: int) -> dict:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    result = {
        "status": "running",
        "browser": "Browser plugin not available; project Python Playwright",
        "external_reads": False,
        "paid_calls": 0,
        "production_db_copied": False,
    }
    temporary = None
    try:
        integrity = verify(archive, extract=False)
        if not integrity["ok"]:
            raise ValueError("portable_integrity_failed")
        result["archive_integrity"] = integrity
        with tempfile.TemporaryDirectory(prefix="cis-portable-runtime-") as directory:
            temporary = Path(directory)
            with zipfile.ZipFile(archive) as package:
                package.extractall(temporary)
                manifest = json.loads(package.read(PREFIX + "PACKAGE-MANIFEST.json"))
            source = temporary / PREFIX.rstrip("/") / "source"
            env = package_environment(source, output, port)
            probe = subprocess.run(
                [
                    str(source / "runtime_python/python.exe"),
                    "-c",
                    "import importlib,importlib.util,json,struct,sys; "
                    "from Crypto.Hash import keccak; "
                    "assert keccak.new(digest_bits=256).hexdigest()=="
                    "'c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470'; "
                    "names=['app.main','fastapi','sqlalchemy','uvicorn','httpx','pydantic',"
                    "'Crypto.Hash.keccak']; "
                    "origins={n:importlib.import_module(n).__file__ for n in names}; "
                    "origins['Crypto.Hash._keccak']=importlib.util.find_spec('Crypto.Hash._keccak')"
                    ".origin; print(json.dumps({'origins':origins,"
                    "'app_version':sys.modules['app'].__version__,"
                    "'api_version':sys.modules['app.main'].app.version,"
                    "'version_info':list(sys.version_info[:3]),"
                    "'pointer_bits':struct.calcsize('P')*8}))",
                ],
                cwd=source,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            if probe.returncode:
                (output / "import.log").write_text(probe.stderr, encoding="utf-8")
                raise RuntimeError("portable_import_failed")
            runtime_probe = json.loads(probe.stdout)
            declared_version = manifest.get("application_version")
            if declared_version and any(
                runtime_probe[key] != declared_version for key in ("app_version", "api_version")
            ):
                raise ValueError("portable_application_version_mismatch")
            result["application_version"] = runtime_probe["api_version"]
            declared_runtime = manifest.get("runtime", {})
            for key in ("version_info", "pointer_bits"):
                if key in declared_runtime and declared_runtime[key] != runtime_probe[key]:
                    raise ValueError("portable_runtime_version_mismatch")
            result["runtime"] = {
                key: runtime_probe[key] for key in ("version_info", "pointer_bits")
            }
            result["module_origins"] = validate_origins(runtime_probe["origins"], source)
            try:
                with embedded_backend(source, env, output, port):
                    result["viewports"] = check_ui(
                        env["BASE_URL"],
                        output,
                        manifest["research"]["reader_version"],
                        manifest.get("landing_path", "/research-page"),
                    )
            finally:
                logs = source / "runtime/logs"
                if logs.is_dir():
                    shutil.copytree(logs, output / "runtime-logs")
        result.update(status="passed", owned_backend_stopped=True)
    except Exception as exc:
        result.update(status="failed", error=type(exc).__name__)
        raise
    finally:
        result["sensitive_extraction_removed"] = temporary is None or not temporary.exists()
        (output / "summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8008)
    args = parser.parse_args()
    print(json.dumps(run(args.archive, args.output, args.port), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
