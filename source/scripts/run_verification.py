"""Run quality/browser gates with a disposable database and an owned backend."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def verification_environment(runtime: Path, output: Path, port: int) -> dict[str, str]:
    """Override local .env values so checks cannot write the active database."""
    database_path = runtime / "data" / "trading_system.db"
    return {
        **os.environ,
        "PYTHONPATH": str(PROJECT_ROOT),
        "PYTHONUTF8": "1",
        # Child pytest/browser scratch must share the owned runtime's volume,
        # not exhaust a small system TEMP or evade archive disk-reserve checks.
        "TEMP": str(runtime),
        "TMP": str(runtime),
        "TMPDIR": str(runtime),
        "PYTEST_DEBUG_TEMPROOT": str(runtime),
        "APP_RUNTIME_ROOT": str(runtime),
        "DATABASE_URL": f"sqlite+aiosqlite:///{database_path.as_posix()}",
        "WORKER_PROFILE": "none",
        "LOCAL_BOOTSTRAP_WARMUP_ENABLED": "false",
        "LOCAL_AUTO_BOOTSTRAP_ENABLED": "true",
        "AUTO_CREATE_SCHEMA": "true",
        "PRECOMPUTE_ENABLED": "true",
        "BTC_DERIVATIVES_LIVE_ENABLED": "false",
        # Default quality/browser gates must never spend a real paid API quota.
        # Paid-source acceptance is an explicit, separately recorded live run.
        "COINGLASS_API_KEY": "",
        "RESEARCH_EXTERNAL_READS_ENABLED": "false",
        "CFTC_DATA_ROOT": str(runtime / "cache" / "cftc"),
        "BASE_URL": f"http://127.0.0.1:{port}",
        "VERIFY_SCREENSHOT_DIR": str(output / "screenshots"),
        "WORKBENCH_SCREENSHOT_DIR": str(output / "workbench"),
        "WORKSPACE_ZOOM_SCREENSHOT_DIR": str(output / "workspace-zoom"),
        "REFERENCE_SCREENSHOT_DIR": str(output / "reference-screenshots"),
        "RESEARCH_SCREENSHOT_DIR": str(output / "research-screenshots"),
    }


def seed_verification_cache(runtime: Path) -> None:
    """Copy small source baselines only; never clone runtime/database history."""
    cftc_root = runtime / "cache" / "cftc"
    cftc_root.mkdir(parents=True)
    for name in ("cot_raw.txt", "gold_history.json"):
        source = PROJECT_ROOT / "data" / "cftc" / name
        if source.is_file():
            shutil.copy2(source, cftc_root / name)
    history_root = PROJECT_ROOT / "runtime" / "cache" / "fund_history"
    target = runtime / "cache" / "fund_history"
    if history_root.is_dir():
        target.mkdir()
        for source in history_root.glob("*.json"):
            shutil.copy2(source, target / source.name)


def ensure_port_available(port: int) -> None:
    # Never attach the gate to somebody else's backend or kill its process.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))


def stop_process(process: subprocess.Popen) -> None:
    """Reap only the process started by this runner, including on gate failure."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=15)


def wait_for_backend(process: subprocess.Popen, port: int, timeout: float = 45) -> None:
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Verification backend exited; inspect backend.log")
        try:
            with opener.open(f"http://127.0.0.1:{port}/health/ready", timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.1)
    raise TimeoutError("Owned verification backend did not become ready")


@contextmanager
def owned_backend(env: dict[str, str], output: Path, port: int):
    ensure_port_available(port)
    with (output / "backend.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=PROJECT_ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            wait_for_backend(process, port)
            yield process
        finally:
            stop_process(process)


def gate_steps(gate: str) -> list[tuple[str, list[str]]]:
    steps = []
    if gate in {"quality", "all"}:
        steps.extend(
            [
                ("lint", [sys.executable, "scripts/precommit_lint.py"]),
                ("compile", [sys.executable, "-m", "compileall", "-q", "app", "tests", "scripts"]),
                ("import", [sys.executable, "-c", "import app.main"]),
            ]
        )
        for path in sorted((PROJECT_ROOT / "app" / "static").rglob("*.js")):
            if "vendor" not in path.parts:
                relative = path.relative_to(PROJECT_ROOT).as_posix()
                steps.append((f"syntax-{len(steps)}", ["node", "--check", relative]))
        steps.append(("pytest", [sys.executable, "-m", "pytest", "tests/", "-q", "--acceptance"]))
    if gate in {"browser", "all"}:
        steps.extend(
            [
                (
                    "pages",
                    [
                        sys.executable,
                        "tests/verify_pages.py",
                        "--viewport",
                        "2560x1440",
                        "--fixtures",
                    ],
                ),
                (
                    "stress",
                    [
                        sys.executable,
                        "tests/stress_test.py",
                        "--viewport",
                        "2560x1440",
                        "--fixtures",
                    ],
                ),
            ]
        )
    return steps


def run_gate(name: str, command: list[str], env: dict[str, str], output: Path) -> None:
    with (output / f"{name}.log").open("w", encoding="utf-8") as log:
        result = subprocess.run(
            command, cwd=PROJECT_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
        )
    if result.returncode:
        raise RuntimeError(f"{name} failed ({result.returncode}); inspect {output / f'{name}.log'}")


def run_verification(gate: str, output: Path, source_db: Path | None, port: int) -> None:
    output = output.resolve()
    # Unique report directories preserve prior evidence and never get overwritten.
    output.mkdir(parents=True, exist_ok=False)
    summary: dict[str, object] = {"gate": gate, "status": "running", "passed": []}
    runtime: Path | None = None
    try:
        with tempfile.TemporaryDirectory(
            prefix="cis-verification-", dir=output.parent
        ) as temporary:
            runtime = Path(temporary)
            env = verification_environment(runtime, output, port)
            seed_verification_cache(runtime)
            try:
                if source_db is not None or gate in {"browser", "all"}:
                    inputs = (
                        ["--source", str(source_db.resolve())]
                        if source_db is not None
                        else ["--fixture-catalog"]
                    )
                    run_gate(
                        "compact-database",
                        [
                            sys.executable,
                            "scripts/create_verification_db.py",
                            *inputs,
                            "--output",
                            str(runtime / "data" / "trading_system.db"),
                        ],
                        env,
                        output,
                    )
                with owned_backend(env, output, port):
                    for name, command in gate_steps(gate):
                        summary["current"] = name
                        (output / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
                        print(f"Running {name}; evidence: {output / f'{name}.log'}", flush=True)
                        run_gate(name, command, env, output)
                        summary["passed"].append(name)
            finally:
                if (runtime / "logs").exists():
                    shutil.copytree(runtime / "logs", output / "runtime-logs")
        summary["runtime_removed"] = True
        summary["status"] = "passed"
    except BaseException as exc:
        summary["status"] = "failed"
        summary["error"] = str(exc)
        raise
    finally:
        if runtime is not None:
            summary["runtime_removed"] = not runtime.exists()
        (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate", choices=("quality", "browser", "all"), default="all")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-db", type=Path, help="Copy published page snapshots only")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    try:
        run_verification(args.gate, args.output, args.source_db, args.port)
    except (OSError, RuntimeError) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
