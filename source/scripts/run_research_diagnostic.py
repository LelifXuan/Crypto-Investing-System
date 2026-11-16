"""Run or independently rebuild a local historical price diagnostic.

Input database/archive are always read-only. The output is a new local artifact,
not a prospective experiment registration or an actionable trading instruction.
"""

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas.research_diagnostic import DiagnosticRequest  # noqa: E402
from app.services.research_diagnostic_archive import (  # noqa: E402
    read_artifact,
    readonly_diagnostic_publications,
    verify_diagnostic_run,
    write_diagnostic_run,
)


async def _run(args):
    async with readonly_diagnostic_publications(args.database, args.documents) as publications:
        if args.command == "verify":
            manifest, report = await verify_diagnostic_run(publications, args.output)
        else:
            request = DiagnosticRequest.model_validate(read_artifact(args.request))
            manifest, report = await write_diagnostic_run(
                publications,
                request,
                args.output,
                evaluated_at=datetime.now(timezone.utc),
                batch_limit=args.batch_limit,
            )
    print(
        json.dumps(
            dict(
                status="rebuilt_and_verified" if args.command == "verify" else "written",
                registration=manifest.registration,
                grid_candidates=report.grid_candidates,
                received_candidates=report.received_candidates,
                dataset_hash=manifest.dataset_hash,
                splits={key: value.status for key, value in report.splits.items()},
            ),
            sort_keys=True,
        )
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "verify"))
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--documents", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--batch-limit", type=int, default=64)
    args = parser.parse_args(argv)
    if args.command == "run" and args.request is None:
        parser.error("run requires --request")
    if args.command == "verify" and args.request is not None:
        parser.error("verify uses the frozen request in --output")
    try:
        asyncio.run(_run(args))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"diagnostic_failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
