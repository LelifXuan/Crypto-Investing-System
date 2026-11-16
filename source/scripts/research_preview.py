"""Owned, time-bounded research preview; remove the process and temporary DB on exit."""

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from dotenv import dotenv_values
from run_verification import owned_backend, verification_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8004)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--include-paid", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if args.include_paid and not args.live:
        parser.error("--include-paid requires --live")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    summary = {"live": args.live, "paid_enabled": args.include_paid, "port": args.port}
    try:
        with tempfile.TemporaryDirectory(prefix="cis-research-preview-") as temporary:
            runtime = Path(temporary)
            env = verification_environment(runtime, output, args.port)
            env["RESEARCH_EXTERNAL_READS_ENABLED"] = str(args.live).lower()
            if args.include_paid:
                # Deliberate opt-in only; no credential enters command arguments,
                # preview metadata, public responses, or diagnostic output.
                env["COINGLASS_API_KEY"] = (
                    os.getenv("COINGLASS_API_KEY")
                    or dotenv_values(".env").get("COINGLASS_API_KEY")
                    or ""
                )
            with owned_backend(env, output, args.port) as backend:
                summary.update(pid=backend.pid, status="running", runtime=str(runtime))
                (output / "session.json").write_text(
                    json.dumps(summary, indent=2), encoding="utf-8"
                )
                print(
                    f"owned preview ready: http://127.0.0.1:{args.port}/research-page", flush=True
                )
                deadline = time.monotonic() + min(max(args.timeout, 30), 3600)
                while not (output / ".stop").exists() and time.monotonic() < deadline:
                    time.sleep(0.25)
        summary.update(status="stopped", runtime_removed=not runtime.exists())
    finally:
        (output / "session.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
