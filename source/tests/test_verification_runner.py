from __future__ import annotations

import json
import socket
import subprocess
import sys

import pytest

from scripts import run_verification as runner


def test_environment_overrides_active_database_and_workers(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///active.db")
    monkeypatch.setenv("WORKER_PROFILE", "desktop_full")
    env = runner.verification_environment(tmp_path / "runtime", tmp_path / "report", 8002)
    assert "active.db" not in env["DATABASE_URL"]
    assert env["DATABASE_URL"].endswith("runtime/data/trading_system.db")
    assert env["WORKER_PROFILE"] == "none"
    assert env["LOCAL_BOOTSTRAP_WARMUP_ENABLED"] == "false"
    assert env["BASE_URL"] == "http://127.0.0.1:8002"


def test_occupied_port_is_refused_without_starting_backend(tmp_path, monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("borrowed port"))
        with pytest.raises(OSError), runner.owned_backend({}, tmp_path, port):
            pytest.fail("occupied port should not be accepted")


def test_started_child_is_reaped_after_failed_readiness(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    children = []

    def start_child(*args, **kwargs):
        child = real_popen([sys.executable, "-c", "import time; time.sleep(60)"])
        children.append(child)
        return child

    def fail_readiness(*args):
        raise RuntimeError("readiness failed")

    monkeypatch.setattr(runner, "ensure_port_available", lambda port: None)
    monkeypatch.setattr(subprocess, "Popen", start_child)
    monkeypatch.setattr(runner, "wait_for_backend", fail_readiness)
    with (
        pytest.raises(RuntimeError, match="readiness failed"),
        runner.owned_backend({}, tmp_path, 8002),
    ):
        pytest.fail("failed startup should not run gates")
    assert len(children) == 1
    assert children[0].poll() is not None


def test_nonzero_gate_fails_and_retains_output(tmp_path):
    with pytest.raises(RuntimeError, match="broken failed"):
        runner.run_gate(
            "broken",
            [sys.executable, "-c", "print('evidence'); raise SystemExit(3)"],
            runner.verification_environment(tmp_path / "runtime", tmp_path, 8002),
            tmp_path,
        )
    assert "evidence" in (tmp_path / "broken.log").read_text(encoding="utf-8")


def test_runtime_is_removed_on_gate_failure(tmp_path, monkeypatch):
    from contextlib import contextmanager

    captured = []

    @contextmanager
    def fake_backend(env, output, port):
        runtime = runner.Path(env["APP_RUNTIME_ROOT"])
        captured.append(runtime)
        database = runtime / "data" / "trading_system.db"
        database.parent.mkdir()
        for suffix in ("", "-wal", "-shm"):
            runner.Path(str(database) + suffix).write_text("fixture", encoding="utf-8")
        yield

    def fail_gate(*args):
        raise RuntimeError("gate failed")

    monkeypatch.setattr(runner, "owned_backend", fake_backend)
    monkeypatch.setattr(runner, "gate_steps", lambda gate: [("broken", [])])
    monkeypatch.setattr(runner, "run_gate", fail_gate)
    output = tmp_path / "report"
    with pytest.raises(RuntimeError, match="gate failed"):
        runner.run_verification("quality", output, None, 8002)
    assert not captured[0].exists()
    report = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert report["status"] == "failed"
    assert report["passed"] == []
