"""B2/PD1b 深化一②：把认证周线正例经生产发布链冻结为已发布判断。

流程（全部生产代码路径，零手填）：

1. 从隔离库（reports/b2-pd1b-20261128/scenario.db）读取认证归档 1w 行；
2. ``assemble_archive_history`` + ``build_workspace_from_history`` 以
   ``now = 主认证时点（2026-08-24T13:58:21Z）`` 做 PIT 装配 → ``WorkspaceResult``；
3. 断言合格机会的几何与 B1 扫描（scan-weekly-v5.json）**逐字段 Decimal 相等**——
   发布的判断不是本次新算的口径，而是 B1 已产出的同一结果；
4. ``build_publication_draft`` → ``PublicationStore.publish``（同事务冻结
   ``tw_judgment``，published_at = 实际发布时刻，as_of = 认证时点）；
5. ``JudgmentTracker.ensure_tracking_rows`` 补游标行；
6. 回读 ``tw_judgment`` 断言身份与冻结条件，输出 published-judgment.json。

环境：DATABASE_URL / APP_RUNTIME_ROOT 必须在 import app 前指向隔离库/隔离 runtime。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

INSTRUMENT = "btc-usdt-perp"
INTERVAL = "1w"
HORIZON = "weekly"
VIEW_KEY = f"{INSTRUMENT}|{HORIZON}|crypto_weekly"
OPPORTUNITY_ID = "opp:btc-usdt-perp:weekly:breakout_retest:long"
SCAN = ROOT / "reports/b1-pd1a-20261128/scan-weekly-v5.json"
OUT_DIR = ROOT / "reports/b2-pd1b-20261128"


def _parse_ts(text: str) -> datetime:
    stamp = datetime.fromisoformat(str(text).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_archive(database: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT instrument_id, timeframe, ts_open, open, high, low, close, volume,"
            " source, created_at, closed_confirmed_at FROM market_candles"
            " WHERE instrument_id = ? AND timeframe = ? ORDER BY ts_open",
            (INSTRUMENT, INTERVAL),
        ).fetchall()
    loaded = []
    for row in rows:
        record = dict(row)
        record["ts_open"] = _parse_ts(record["ts_open"])
        for key in ("created_at", "closed_confirmed_at"):
            if record.get(key) is not None:
                record[key] = _parse_ts(record[key])
        loaded.append(record)
    return loaded


def known_window(
    archive: list[dict[str, Any]], cutoff: datetime, size: int = 240
) -> list[dict[str, Any]]:
    known = [row for row in archive if row["created_at"] <= cutoff]
    return known[-size:]


async def publish(
    database: Path, cutoff: datetime, scan_opportunity: dict[str, Any]
) -> dict[str, Any]:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from app.api.v1.endpoints.trading_workspace import _history_identity
    from app.core.db import db_manager
    from app.db.models.instrument import Instrument
    from app.services.trading_workspace.history_assembly import (
        HistoryAssemblyError,
        assemble_archive_history,
        build_workspace_from_history,
    )
    from app.services.trading_workspace.profiles import get_profile, map_catalog_instrument
    from app.services.trading_workspace.publication import (
        JudgmentTracker,
        PublicationStore,
        build_publication_draft,
    )

    # --- PIT 装配（与 B1 扫描同一入口） --------------------------------
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(database.as_uri() + "?mode=ro", uri=True),
    )
    try:
        with Session(engine) as session:
            mapped = map_catalog_instrument(session.get(Instrument, INSTRUMENT))
            instrument = mapped.instrument
    finally:
        engine.dispose()
    assert instrument is not None and instrument.market.value == "crypto"

    archive = load_archive(database)
    window = known_window(archive, cutoff)
    identity = _history_identity(instrument, INTERVAL)
    profile = get_profile("crypto_weekly")
    try:
        assembly = assemble_archive_history(window, identity=identity, now=cutoff)
        outcome = build_workspace_from_history(
            assembly.history,
            instrument=instrument,
            profile=profile,
            source_refs=[f"{INSTRUMENT}:{INTERVAL}"],
            assembly=assembly,
        )
    except HistoryAssemblyError as exc:
        raise SystemExit(f"history assembly failed: {exc.code}") from exc

    result = outcome.workspace
    opportunity = next(
        (item for item in result.opportunities if str(item.opportunity_id) == OPPORTUNITY_ID),
        None,
    )
    if opportunity is None:
        raise SystemExit(
            f"qualified opportunity {OPPORTUNITY_ID} absent at cutoff; opportunities="
            f"{[str(item.opportunity_id) for item in result.opportunities]}"
        )

    # --- 几何逐字段断言（与 B1 扫描零偏差） ----------------------------
    scan_trigger = scan_opportunity["trigger"]
    scan_invalidation = scan_opportunity["invalidation"]
    trigger = dict(opportunity.trigger or {})
    invalidation = dict(opportunity.invalidation or {})
    geometry_pairs = [
        ("entry_zone_low", trigger.get("entry_zone_low"), scan_trigger["entry_zone_low"]),
        ("entry_zone_high", trigger.get("entry_zone_high"), scan_trigger["entry_zone_high"]),
        ("chase_limit", trigger.get("chase_limit"), scan_trigger["chase_limit"]),
        ("target", trigger.get("target"), scan_trigger["target"]),
        (
            "protective_stop",
            invalidation.get("protective_stop"),
            scan_invalidation["protective_stop"],
        ),
    ]
    mismatches = [
        {"field": name, "computed": str(actual), "scan": str(expected)}
        for name, actual, expected in geometry_pairs
        if actual is None or Decimal(str(actual)) != Decimal(str(expected))
    ]
    if mismatches:
        raise SystemExit(f"geometry drift vs B1 scan: {mismatches}")
    computed_state = getattr(opportunity.state, "value", str(opportunity.state))
    if str(computed_state) != str(scan_opportunity["state"]):
        raise SystemExit(f"state drift: computed={computed_state} scan={scan_opportunity['state']}")

    # --- 生产发布链（同事务冻结判断） ----------------------------------
    source_tag = str(window[-1]["source"])
    last_closed_ms = int(window[-1]["ts_open"].timestamp() * 1000)
    input_version = f"{source_tag}:{len(window)}:{last_closed_ms}"
    draft = build_publication_draft(result, input_version=input_version)

    await db_manager.connect()
    store = PublicationStore(database=db_manager)
    await store.ensure_schema()
    outcome_publish = await store.publish(draft, view_key=VIEW_KEY)

    tracker = JudgmentTracker(store)
    await tracker.ensure_tracking_rows()

    async with db_manager.session() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT judgment_id, snapshot_id, opportunity_id, episode_id, direction,"
                        " setup, state, as_of, published_at, revision_kind, trigger_json,"
                        " invalidation_json, targets_json FROM tw_judgment"
                        " WHERE opportunity_id = :oid AND horizon = :hz"
                    ),
                    {"oid": OPPORTUNITY_ID, "hz": HORIZON},
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise SystemExit("tw_judgment row missing after publish")
    frozen = dict(row)
    if str(frozen["snapshot_id"]) != str(outcome_publish.snapshot_id):
        raise SystemExit("published snapshot mismatch between head and judgment row")

    summary = {
        "instrument": INSTRUMENT,
        "horizon": HORIZON,
        "view_key": VIEW_KEY,
        "cutoff": cutoff.isoformat(),
        "input_version": input_version,
        "snapshot_id": outcome_publish.snapshot_id,
        "published": outcome_publish.changed,
        "geometry_matches_b1_scan": True,
        "judgment": frozen,
        "opportunity_state": str(opportunity.state),
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=OUT_DIR / "scenario.db")
    parser.add_argument("--runtime", type=Path, default=OUT_DIR / "runtime")
    args = parser.parse_args()

    import os

    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + args.db.resolve().as_posix()
    os.environ["APP_RUNTIME_ROOT"] = str(args.runtime.resolve())
    os.environ.setdefault("WORKER_PROFILE", "none")
    os.environ.setdefault("LOCAL_BOOTSTRAP_WARMUP_ENABLED", "false")

    scan = json.loads(SCAN.read_text(encoding="utf-8"))
    candidates = scan["candidates_requiring_certification"]
    primary = candidates[0]
    cutoff = _parse_ts(primary["cutoff"])

    summary = asyncio.run(publish(args.db.resolve(), cutoff, primary["opportunity"]))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "published-judgment.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    head = {k: v for k, v in summary.items() if k != "judgment"}
    print(json.dumps(head, ensure_ascii=False, indent=2))
    print("judgment_id:", summary["judgment"]["judgment_id"])
    frozen = summary["judgment"]
    print("as_of:", frozen["as_of"], "published_at:", frozen["published_at"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
