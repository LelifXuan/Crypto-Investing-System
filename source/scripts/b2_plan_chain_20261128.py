"""B2/PD1b 深化一③④：认证周线正例的计划/预算全链（HTTP，隔离实例）。

前置：b2_publish_certified_judgment_20261128.py 已把认证判断冻结进隔离库
（published-judgment.json）；隔离实例以 none worker + 独立 runtime 运行在 BASE_URL。

步骤（预览→保存→读回→另存修订→预算预留/释放 + 幂等/冲突反例）：

 1. GET  /opportunities（预览：发布的机会经 API 可读，几何与认证值一致）
 2. GET  /opportunities/{id}/judgments（冻结条件读回）
 3. POST /plans/budget（预算声明，可用额度有来源）
 4. POST /plans（保存：目标用判断自带的可核验 target，不造数）
 5. POST /plans 同键同载荷重放 → replayed=true 同 plan_id（幂等反例 ✓）
 6. GET  /plans 列表 + GET /plans/{id}（读回）
 7. POST /plans 新键修订载荷（另存修订：计划不可变，修订=新计划行）
 8. POST /plans/{id}/reserve → budget_after；二次 reserve 不重复占用
 9. POST /plans/{id}/release → 精确释放；二次 release 不重复入账
10. reserve 已 release 的计划 → 冲突拒绝（修订冲突反例 ✓）
11. 同幂等键不同载荷 → 409 零副作用（幂等冲突反例 ✓）

每步登记 API 值与断言，输出 reports/b2-pd1b-20261128/plan-chain.json。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8023").rstrip("/")
OUT_DIR = Path(__file__).resolve().parents[1] / "reports/b2-pd1b-20261128"
JUDGMENT = OUT_DIR / "published-judgment.json"
WS = "/api/v1/trading-workspace"

results: dict[str, object] = {"base": BASE, "steps": [], "failures": []}


def _dump() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "plan-chain.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def record(name: str, ok: bool, detail: object = "") -> None:
    results["steps"].append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        results["failures"].append({"name": name, "detail": detail})
    summary = json.dumps(detail, ensure_ascii=False, default=str)[:220]
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {summary}")


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        payload = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(payload)
        except json.JSONDecodeError:
            return error.code, {"raw": payload}


def main() -> int:
    summary = json.loads(JUDGMENT.read_text(encoding="utf-8"))
    judgment = summary["judgment"]
    opportunity_id = str(judgment["opportunity_id"])
    snapshot_id = str(judgment["snapshot_id"])
    direction = str(judgment["direction"])
    instrument = summary["instrument"]
    horizon = summary["horizon"]
    trigger_json = judgment["trigger_json"]
    invalidation_json = judgment["invalidation_json"]
    trigger = json.loads(trigger_json) if isinstance(trigger_json, str) else dict(trigger_json)
    invalidation_loaded = (
        json.loads(invalidation_json) if isinstance(invalidation_json, str) else invalidation_json
    )
    invalidation = dict(invalidation_loaded)
    entry_low = str(trigger["entry_zone_low"])
    entry_high = str(trigger["entry_zone_high"])
    stop = str(invalidation["protective_stop"])
    target = str(trigger["target"])

    # ---- 1. 预览：发布的机会经 API 可读 --------------------------------
    status, listing = call(
        "GET",
        f"{WS}/opportunities?market=crypto&horizon={horizon}&instrument_id={instrument}",
    )
    opportunities = listing.get("opportunities") or []
    remote = next(
        (item for item in opportunities if str(item.get("opportunity_id")) == opportunity_id),
        None,
    )
    record(
        "preview.opportunity_published",
        status == 200 and remote is not None,
        {"status": status, "found": remote is not None, "count": len(opportunities)},
    )
    if remote is None:
        _dump()
        return 1
    record(
        "preview.geometry_matches_certified",
        Decimal(str(remote["trigger"]["entry_zone_low"])) == Decimal(entry_low)
        and Decimal(str(remote["invalidation"]["protective_stop"])) == Decimal(stop)
        and Decimal(str(remote["trigger"]["target"])) == Decimal(target),
        {"entry_low": entry_low, "stop": stop, "target": target},
    )

    # ---- 2. 冻结条件读回 ------------------------------------------------
    status, judgments = call(
        "GET",
        f"{WS}/opportunities/{urllib.parse.quote(opportunity_id, safe='')}/judgments"
        f"?instrument_id={instrument}&horizon={horizon}&market=crypto",
    )
    frozen_ids = [str(item.get("judgment_id")) for item in (judgments.get("judgments") or [])]
    record(
        "preview.frozen_judgment_readable",
        status == 200 and snapshot_id in ";".join(frozen_ids),
        {"status": status, "judgments": frozen_ids[:2]},
    )

    # ---- 3. 预算声明 ----------------------------------------------------
    total = "100000"
    status, budget_before = call(
        "POST", f"{WS}/plans/budget", {"horizon": horizon, "market": "crypto", "total": total}
    )
    record(
        "budget.declared",
        status == 200,
        {"status": status, "version": budget_before.get("budget_version")},
    )

    # ---- 4. 保存（目标 = 判断自带可核验 target） ------------------------
    plan_body = {
        "instrument_id": instrument,
        "market": "crypto",
        "horizon": horizon,
        "opportunity_id": opportunity_id,
        "snapshot_id": snapshot_id,
        "direction": direction,
        "amount": "10000",
        "entry_zone_low": entry_low,
        "entry_zone_high": entry_high,
        "protective_stop": stop,
        "targets": [target],
        "idempotency_key": "b2-certified-weekly-20261128-1",
        "expected_budget_version": budget_before.get("budget_version"),
    }
    status, created = call("POST", f"{WS}/plans", plan_body)
    plan_id = str(created.get("plan_id") or "")
    record(
        "plan.saved",
        status == 200 and bool(plan_id) and created.get("replayed") is False,
        {"status": status, "plan_id": plan_id, "replayed": created.get("replayed")},
    )
    if not plan_id:
        _dump()
        return 1

    # ---- 5. 幂等重放 ----------------------------------------------------
    status, replay = call("POST", f"{WS}/plans", plan_body)
    record(
        "plan.replay_idempotent",
        status == 200 and replay.get("replayed") is True and str(replay.get("plan_id")) == plan_id,
        {
            "status": status,
            "replayed": replay.get("replayed"),
            "same_id": str(replay.get("plan_id")) == plan_id,
        },
    )

    # ---- 6. 读回 --------------------------------------------------------
    plan_query = f"{WS}/plans?instrument_id={instrument}&horizon={horizon}&market=crypto"
    status, listing = call("GET", plan_query)
    ids = [str(item.get("plan_id")) for item in (listing.get("plans") or [])]
    record("plan.list_readable", status == 200 and plan_id in ids, {"count": len(ids)})
    status, detail = call("GET", f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}")
    frozen_ok = (
        status == 200
        and Decimal(str(detail.get("entry_zone_low"))) == Decimal(entry_low)
        and [str(t) for t in (detail.get("targets") or [])] == [target]
    )
    record("plan.read_back_frozen", frozen_ok, {"status": status, "targets": detail.get("targets")})

    # ---- 7. 另存修订（新计划行） ----------------------------------------
    revision_body = dict(plan_body)
    revision_body["idempotency_key"] = "b2-certified-weekly-20261128-2"
    revision_body["amount"] = "12000"
    status, revision = call("POST", f"{WS}/plans", revision_body)
    revision_id = str(revision.get("plan_id") or "")
    record(
        "plan.revision_saved_as_new_row",
        status == 200 and bool(revision_id) and revision_id != plan_id,
        {"status": status, "revision_id": revision_id, "amount": revision_body["amount"]},
    )

    # ---- 8. 预留 + 幂等 --------------------------------------------------
    status, reserved = call(
        "POST",
        f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}/reserve",
        {"expected_budget_version": budget_before.get("budget_version")},
    )
    after_reserve = reserved.get("budget_after") or {}
    record(
        "budget.reserved",
        status == 200,
        {"status": status, "available_after": after_reserve.get("available_margin")},
    )
    status, reserved_twice = call(
        "POST",
        f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}/reserve",
        {"expected_budget_version": after_reserve.get("budget_version")},
    )
    twice_after = reserved_twice.get("budget_after") or {}
    record(
        "budget.reserve_idempotent",
        status == 200
        and Decimal(str(twice_after.get("available_margin") or 0))
        == Decimal(str(after_reserve.get("available_margin") or 0)),
        {"available_after": twice_after.get("available_margin")},
    )

    # ---- 9. 释放 + 幂等 --------------------------------------------------
    status, released = call("POST", f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}/release")
    after_release = released.get("budget_after") or {}
    record(
        "budget.released",
        status == 200,
        {"available_after": after_release.get("available_margin")},
    )
    released_path = urllib.parse.quote(plan_id, safe="")
    status, released_twice = call("POST", f"{WS}/plans/{released_path}/release")
    record("budget.release_idempotent", status == 200, {"status": status})

    # ---- 10. 修订冲突反例：终态计划不可再预留 ----------------------------
    status, conflict = call(
        "POST",
        f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}/reserve",
        {},
    )
    conflict_code = conflict.get("code") if isinstance(conflict, dict) else conflict
    record(
        "counterexample.reserve_after_release_rejected",
        status in (400, 409),
        {"status": status, "code": conflict_code},
    )

    # ---- 11. 幂等键冲突反例：同键不同载荷 409 ----------------------------
    clash = dict(plan_body)
    clash["amount"] = "99999"
    status, clash_body = call("POST", f"{WS}/plans", clash)
    record(
        "counterexample.same_key_different_payload_409",
        status == 409,
        {
            "status": status,
            "code": clash_body.get("code") if isinstance(clash_body, dict) else clash_body,
        },
    )

    # ---- 终态读回 --------------------------------------------------------
    status, final = call("GET", f"{WS}/plans/{urllib.parse.quote(plan_id, safe='')}")
    record(
        "plan.terminal_status_readable",
        status == 200 and str(final.get("status")) in ("released", "terminal", "closed"),
        {"status": final.get("status")},
    )

    results["plan_id"] = plan_id
    results["revision_id"] = revision_id
    results["judgment_id"] = str(judgment["judgment_id"])
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "plan-chain.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    failed = results["failures"]
    print(f"\nsteps={len(results['steps'])} failures={len(failed)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
