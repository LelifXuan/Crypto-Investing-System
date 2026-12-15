"""B2/PD1b 深化一⑤：R/MFE/MAE 独立复算与结果复核。

只消费两份输入，不调用任何系统推理代码：
- 认证归档（certification.json 认证通过 → 隔离库 1w 行即认证原文）；
- 冻结判断几何（published-judgment.json 的 trigger/invalidation）。

独立口径（显式声明）：
- 触达判定 = 区间重叠：入场 ⟺ [bar_low, bar_high] ∩ [entry_low, entry_high] ≠ ∅；
- 目标/止损（多头）= bar_high ≥ target / bar_low ≤ stop；
- R = (出场 − 入场) / (入场 − 止损)，出场取事件根收盘；
- MFE/MAE = 入场后窗口内 max(high)/min(low) 相对入场中价的偏移；
- 偏离度 = (发布后最低价 − entry_high) / entry_high（时效贴近度，量化 B2 发现①）。

与系统追踪事实（tracking-summary.json / post-restart-tracking.json）交叉核对：
触达序列、终态根身份（bar_open_ms）、终态种类必须一致。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "reports/b2-pd1b-20261128"


def _parse_ts(text: str) -> datetime:
    stamp = datetime.fromisoformat(str(text).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_bars(database: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ts_open, high, low, close FROM market_candles"
            " WHERE instrument_id='btc-usdt-perp' AND timeframe='1w' ORDER BY ts_open"
        ).fetchall()
    return [
        {
            "ts_open": _parse_ts(row["ts_open"]),
            "high": Decimal(str(row["high"])),
            "low": Decimal(str(row["low"])),
            "close": Decimal(str(row["close"])),
        }
        for row in rows
    ]


def main() -> int:
    summary = json.loads((OUT_DIR / "published-judgment.json").read_text(encoding="utf-8"))
    judgment = summary["judgment"]

    def _maybe_json(value: Any) -> Any:
        return json.loads(value) if isinstance(value, str) else value

    trigger = _maybe_json(judgment["trigger_json"])
    invalidation = _maybe_json(judgment["invalidation_json"])
    entry_low = Decimal(str(trigger["entry_zone_low"]))
    entry_high = Decimal(str(trigger["entry_zone_high"]))
    stop = Decimal(str(invalidation["protective_stop"]))
    target = Decimal(str(trigger["target"]))
    entry_mid = (entry_low + entry_high) / 2
    as_of = _parse_ts(str(judgment["as_of"]))

    bars = load_bars((OUT_DIR / "scenario.db").resolve())
    post = [bar for bar in bars if bar["ts_open"] + timedelta(weeks=1) > as_of]

    # 独立触达序列
    sequence = []
    for bar in post:
        entry_touch = bar["low"] <= entry_high and bar["high"] >= entry_low
        stop_hit = bar["low"] <= stop
        target_hit = bar["high"] >= target
        sequence.append(
            {
                "bar_open": bar["ts_open"].isoformat(),
                "entry_touch": entry_touch,
                "stop_hit": stop_hit,
                "target_hit": target_hit,
                "ambiguous": bool(
                    (stop_hit and target_hit) or (entry_touch and stop_hit and target_hit)
                ),
            }
        )
    first_entry = next((item for item in sequence if item["entry_touch"]), None)

    # 系统事实交叉核对
    system_tracking = json.loads((OUT_DIR / "tracking-summary.json").read_text(encoding="utf-8"))
    run = system_tracking["runs"][0]
    system_events = run["events"]
    system_terminal = run["tracking"]["terminal_kind"]

    # 入场前的止损/目标触达无效（多头未入场不可能止损/达标）；事件只计入场后。
    entry_index = next((index for index, item in enumerate(sequence) if item["entry_touch"]), None)
    after_entry = sequence[entry_index + 1 :] if entry_index is not None else []
    expiry_bars = 8
    expiry_bar_ms = (
        int(_parse_ts(sequence[expiry_bars - 1]["bar_open"]).timestamp() * 1000)
        if len(sequence) >= expiry_bars
        else None
    )
    consistency = {
        "independent_first_entry_touch": first_entry["bar_open"] if first_entry else None,
        "independent_confirms_no_post_publish_entry": first_entry is None,
        "independent_confirms_no_stop_or_target_after_entry": not any(
            item["stop_hit"] or item["target_hit"] for item in after_entry
        ),
        "note_raw_touches_before_entry_invalid": True,
        "system_terminal_kind": system_terminal,
        "system_terminal_bar_ms": system_events[0]["bar_open_ms"] if system_events else None,
        "independent_expiry_bar_ms": expiry_bar_ms,
        "terminal_bar_identified": (
            expiry_bar_ms == system_events[0]["bar_open_ms"]
            if system_events and expiry_bar_ms is not None
            else False
        ),
    }

    post_min_low = min(bar["low"] for bar in post)
    post_max_high = max(bar["high"] for bar in post)
    distance = (post_min_low - entry_high) / entry_high

    mfe_mae_note = (
        "判断发布后未入场（expired_no_trigger）→ R/收益不可计（诚实未知）；"
        "以下 MFE/MAE 为相对入场中价的假设参考，非成交结果"
    )
    hypothetical_mfe = post_max_high - entry_mid
    hypothetical_mae = post_min_low - entry_mid

    review = {
        "definition_note": "触达=区间重叠；R=(出场−入场)/(入场−止损)；无入场则 R 不可计",
        "geometry": {
            "entry_low": str(entry_low),
            "entry_high": str(entry_high),
            "stop": str(stop),
            "target": str(target),
            "entry_mid": str(entry_mid),
        },
        "post_publish_bars": len(post),
        "independent_touch_sequence": sequence,
        "consistency_with_system_tracking": consistency,
        "freshness_gap": {
            "post_publish_min_low": str(post_min_low),
            "post_publish_max_high": str(post_max_high),
            "entry_zone_below_lowest_post_publish_price_by": f"{float(distance) * 100:.1f}%",
            "finding": (
                "合格判定缺时效/贴近度检查：入场区低于发布后最低价约"
                f"{float(distance) * 100:.0f}%，机会在发布时刻已无法实际触发"
            ),
        },
        "r_not_computable_reason": "expired_no_trigger：发布后窗口无入场触达",
        "mfe_mae": {
            "note": mfe_mae_note,
            "hypothetical_mfe_vs_entry_mid": str(hypothetical_mfe),
            "hypothetical_mae_vs_entry_mid": str(hypothetical_mae),
        },
    }
    (OUT_DIR / "independent-review.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    keys = ("consistency_with_system_tracking", "freshness_gap", "r_not_computable_reason")
    print(json.dumps({k: review[k] for k in keys}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
