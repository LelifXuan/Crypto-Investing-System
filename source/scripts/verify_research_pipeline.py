"""Opt-in public-network research acceptance against an owned disposable backend.

No API keys, trading accounts, production database or background workers are used.
The output keeps source documents, API results, screenshots and this run's logs.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path

import httpx
from run_verification import owned_backend, run_gate, verification_environment


def verify(output: Path, *, port: int = 8004, timeout: int = 180) -> None:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    summary = {"status": "running", "production_database_used": False}
    try:
        with tempfile.TemporaryDirectory(prefix="cis-research-pipeline-") as temporary:
            runtime = Path(temporary)
            env = verification_environment(runtime, output, port)
            # This command is the opt-in public-network acceptance, unlike the
            # ordinary isolated browser gate.
            env["RESEARCH_EXTERNAL_READS_ENABLED"] = "true"
            with owned_backend(env, output, port):
                with httpx.Client(base_url=env["BASE_URL"], trust_env=False, timeout=20) as client:
                    first_response = client.get("/api/v1/research/workbench")
                    first_response.raise_for_status()
                    first = first_response.json()
                    assert len(first["prices"]) == 8
                    assert all(row["snapshot"] is None for row in first["prices"])
                    (output / "cold-read.json").write_text(
                        json.dumps(first, indent=2), encoding="utf-8"
                    )
                    receipts = [row["refresh"] for row in first["prices"]]
                    repeated = client.get("/api/v1/research/workbench").json()
                    assert [row["refresh"]["job_id"] for row in repeated["prices"]] == [
                        row["job_id"] for row in receipts
                    ]
                    pending = {row["job_id"] for row in receipts}
                    terminal = {}
                    deadline = time.monotonic() + timeout
                    while pending:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "research public refresh did not complete before deadline"
                            )
                        for job_id in list(pending):
                            state = client.get(f"/api/v1/refresh-jobs/{job_id}").json()
                            assert 0 <= state["progress"] <= 100
                            if state["status"] in {"success", "failed", "missing"}:
                                terminal[job_id] = state
                                pending.remove(job_id)
                                print(f"research job {job_id[:8]} {state['status']}", flush=True)
                        if pending:
                            time.sleep(0.25)
                    (output / "terminal-jobs.json").write_text(
                        json.dumps(terminal, indent=2), encoding="utf-8"
                    )
                    assert all(row["status"] == "success" for row in terminal.values())
                    response = client.get("/api/v1/research/workbench")
                    response.raise_for_status()
                    workbench = response.json()
                    (output / "workbench.json").write_text(
                        json.dumps(workbench, indent=2), encoding="utf-8"
                    )
                    assert all(row["snapshot"] for row in workbench["prices"])
                    document_count = 0
                    for row, receipt in zip(workbench["prices"], receipts, strict=True):
                        snapshot = row["snapshot"]
                        snapshot_id = snapshot["snapshot_id"]
                        assert snapshot_id == terminal[receipt["job_id"]]["result_snapshot_id"]
                        archived = client.get(f"/api/v1/research/snapshots/{snapshot_id}")
                        archived.raise_for_status()
                        assert archived.json() == snapshot
                        for count in (20, 120):
                            candles = client.get(
                                f"/api/v1/research/snapshots/{snapshot_id}/candles",
                                params={"limit": count},
                            )
                            candles.raise_for_status()
                            assert len(candles.json()) == min(
                                count, snapshot["analysis"]["closed_bars"]
                            )
                            assert all(
                                item["closed"] and isinstance(item["close"], str)
                                for item in candles.json()
                            )
                        assert snapshot["source_documents"]
                        # Verify exact archived HTTP bytes independently of the
                        # application reader; the normalized input is separate.
                        for document in snapshot["source_documents"]:
                            digest = document["body_sha256"]
                            path = (
                                runtime
                                / "data"
                                / "research"
                                / "documents"
                                / digest[:2]
                                / f"{digest}.json.gz"
                            )
                            assert (
                                hashlib.sha256(gzip.decompress(path.read_bytes())).hexdigest()
                                == digest
                            )
                            document_count += 1
                    summary["published_series"] = len(workbench["prices"])
                    summary["verified_source_documents"] = document_count
                    shutil.copytree(
                        runtime / "data" / "research" / "documents", output / "documents"
                    )
                run_gate(
                    "focused-browser",
                    [
                        "python",
                        "-m",
                        "pytest",
                        "tests/test_supply_calendar_missing_browser.py",
                        "tests/test_monitoring_missing_judgement.py",
                        "-q",
                        "--acceptance",
                    ],
                    env,
                    output,
                )
            if (runtime / "logs").exists():
                shutil.copytree(runtime / "logs", output / "runtime-logs")
        summary.update(status="passed", runtime_removed=not runtime.exists())
    except BaseException as exc:
        summary.update(status="failed", error=str(exc))
        raise
    finally:
        if "runtime" in locals():
            summary["runtime_removed"] = not runtime.exists()
        (output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--port", default=8004, type=int)
    parser.add_argument("--timeout", default=180, type=int)
    args = parser.parse_args()
    verify(args.output, port=args.port, timeout=args.timeout)


if __name__ == "__main__":
    main()
