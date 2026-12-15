"""Read only compact publication fields, even for judgments with no saved plan."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.schemas.judgment_history import (
    EventTiming,
    JudgmentObservation,
    JudgmentPage,
    JudgmentSummary,
)
from app.services.trading_workspace.judgment_groups import StructureGroups

# 追踪终态 → 对外生命周期阶段的映射。
#
# 为什么需要这一层：``tw_judgment.state`` 是**发布那一刻**冻结的分析状态（保留
# append-only，后台 worker 从不回写它），而 ``tw_judgment_tracking`` 记录的是
# **发布之后**按已闭合 K 线推进的结果。两者同时出现在响应里时，页面会显示
# 「判断状态：已触发」＋「触及止损」，读起来自相矛盾（T05 报告断点 3）。
#
# 这里不猜、不改历史，只把两个事实合成一句可用的话：
#   - 有追踪终态 → 以终态为准（发布后的权威事实）；
#   - 追踪仍在推进 → 说明已推进到哪一步；
#   - 追踪读取失败 → 明确标注不可用，不冒充「仍在观察」；
#   - 没有追踪游标行 → 回落到冻结 state，并标明来源。
_TERMINAL_LIFECYCLE = {
    "path_ambiguous": {"outcome": "path_ambiguous", "label": "路径歧义，先后不明"},
    "observation_exhausted": {"outcome": "observation_exhausted", "label": "观察窗口用尽"},
    "target_hit": {"outcome": "target_hit", "label": "已到目标"},
    "stop_hit": {"outcome": "stop_hit", "label": "已触及止损"},
    "invalidated": {"outcome": "invalidated", "label": "触发前失效"},
    "expired_no_trigger": {"outcome": "expired_no_trigger", "label": "到期未触发"},
}


def judgment_lifecycle(judgment: dict[str, Any], tracked: dict[str, Any]) -> dict[str, Any]:
    """把冻结 state 与追踪事实合成**唯一**对外生命周期。

    只读派生：不写库、不改历史、不推断没有的事实。页面只应展示 ``label``，不要
    自行把 judgments/tracked/evolution 三个来源拼成一句话。
    """
    judgment_id = str(judgment.get("judgment_id") or "")
    frozen_state = str(judgment.get("state") or "").strip() or None
    base = {
        "judgment_id": judgment_id or None,
        "frozen_state": frozen_state,
        "terminal_kind": None,
        "terminal_at": None,
    }

    if tracked.get("availability") != "ready":
        # 读失败不能伪装成"没有结论"：那是 unknown，不是 watching。
        return {
            **base,
            "phase": "unknown",
            "outcome": None,
            "label": "追踪结果暂不可读",
            "source": "tracked_unavailable",
        }

    row = (tracked.get("tracking") or {}).get(judgment_id) or {}
    terminal_kind = str(row.get("terminal_kind") or "").strip() or None
    phase = str(row.get("phase") or "").strip() or None
    status = str(row.get("status") or "").strip() or None

    if status == "terminal" and terminal_kind in _TERMINAL_LIFECYCLE:
        mapped = _TERMINAL_LIFECYCLE[terminal_kind]
        return {
            **base,
            "phase": "terminal",
            "outcome": mapped["outcome"],
            "label": mapped["label"],
            "source": "tracking",
            "terminal_kind": terminal_kind,
            "terminal_at": row.get("terminal_at"),
        }
    if status in {"paused", "terminal"}:
        return {
            **base,
            "phase": "unknown",
            "outcome": None,
            "label": "追踪暂停，条件不足" if status == "paused" else "追踪结论未登记",
            "source": "tracking",
        }
    if phase == "triggered" or str(row.get("outcome_kind") or "") == "triggered":
        return {
            **base,
            "phase": "triggered",
            "outcome": "triggered",
            "label": "已触及入场区，追踪中" if frozen_state == "triggered" else "已触发，追踪中",
            "source": "tracking",
        }
    if status in {"pending", "idle", "running"} or phase == "watching":
        return {
            **base,
            "phase": "watching",
            "outcome": None,
            "label": "观察中，等待条件",
            "source": "tracking",
        }

    # 没有追踪游标行（升级前留存 / 发布事务尚未补齐）：只能回落到冻结状态，
    # 并明确标注来源，避免把"没有追踪"读成"没有结论"。
    return {
        **base,
        "phase": "frozen_only",
        "outcome": None,
        "label": frozen_state or "状态未登记",
        "source": "frozen_state",
    }


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(UTC) if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def event_timing(published_at: Any, opened_at: Any, closed_at: Any) -> EventTiming:
    """A completed bar only proves that the touch fell within [open, close)."""
    published, opened, closed = map(_stamp, (published_at, opened_at, closed_at))
    if not published or not opened or not closed or opened >= closed:
        return "unknown"
    if closed <= published:
        return "before_publication"
    if opened < published:
        return "overlaps_publication"
    return "after_publication"


def judgment_observation(judgment: dict[str, Any], tracked: dict[str, Any]) -> JudgmentObservation:
    """Use only this revision's persisted price events, never the worker's write time."""
    jid = judgment["judgment_id"]
    cursor = tracked.get("tracking", {}).get(jid)
    if tracked.get("availability") != "ready" or not cursor:
        return JudgmentObservation(
            judgment_id=jid, timing="unknown", metrics_status="tracking_unavailable"
        )
    events = [e for e in tracked.get("events", []) if e.get("judgment_id") == jid]
    # The query returns events in bar order. A complete path has at most one
    # trigger and one terminal event. Silent bars cannot prove MFE or MAE.
    first = events[0] if events else {}
    published = judgment.get("published_at")
    timing = event_timing(published, first.get("bar_open_at"), first.get("bar_close_at"))
    terminal = cursor.get("terminal_kind") if cursor.get("status") == "terminal" else None
    triggered = first.get("kind") == "triggered"
    expected = ["triggered"] if triggered else []
    if terminal:
        expected.append(terminal)
    result = JudgmentObservation(judgment_id=jid, timing=timing, metrics_status="incomplete_events")
    if (
        [e.get("kind") for e in events] != expected
        or (cursor.get("status") == "terminal" and terminal not in _TERMINAL_LIFECYCLE)
        or (terminal in {"target_hit", "stop_hit", "observation_exhausted"} and not triggered)
        or (terminal in {"expired_no_trigger", "invalidated"} and triggered)
        or (not terminal and (cursor.get("phase") == "triggered") != triggered)
    ):
        return result
    if not events:
        result.metrics_status = (
            "tracking_unavailable" if cursor.get("status") == "paused" else "open"
        )
        return result
    if timing == "unknown":
        return result
    start = _stamp(first["bar_close_at"])
    if triggered:
        result.trigger_close_at = first["bar_close_at"]
    if terminal:
        last = events[-1]
        end = _stamp(last.get("bar_close_at"))
        opened = _stamp(last.get("bar_open_at"))
        if not opened or not end or opened >= end or (triggered and opened < start):
            return result
        result.terminal_close_at = last["bar_close_at"]
    # Minutes are elapsed between *clocks*, never a fill time or holding period.
    if triggered and timing == "after_publication":
        result.minutes_until_trigger_close = (start - _stamp(published)) // timedelta(minutes=1)
        if terminal:
            result.minutes_between_closes = (end - start) // timedelta(minutes=1)
    if terminal == "path_ambiguous":
        result.metrics_status = "ambiguous"
    elif timing != "after_publication":
        result.metrics_status = "publication_uncertain"
    elif not terminal:
        result.metrics_status = "open"
    elif not triggered:
        result.metrics_status = "untriggered"
    elif terminal == "observation_exhausted":
        result.metrics_status = "window_ended"
    else:
        result.metrics_status = "no_execution_model"
    return result


class InvalidHistoryCursor(ValueError):
    """The cursor must refer to a publication in the requested scope."""


async def read_judgment_page(
    database,
    *,
    instrument_id,
    horizon,
    through,
    phase,
    cursor,
    limit,
    grouped=False,
    structure_id=None,
):
    scope = dict(
        instrument_id=instrument_id,
        horizon=horizon,
        through=through,
        phase=phase,
        cursor=cursor,
        grouped=grouped,
        structure_id=structure_id,
    )
    params = {"iid": instrument_id, "hz": horizon, "cursor": cursor}
    where = "j.instrument_id=:iid AND j.horizon=:hz"
    if through:
        # UTC timestamps written by PublicationStore have a YYYY-MM-DD prefix.
        where += " AND substr(j.published_at,1,10)<=:through"
        params["through"] = through.isoformat()

    async def read(session):
        tables = set(
            (
                await session.execute(
                    text(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                        "('tw_judgment','tw_judgment_tracking','tw_judgment_event')"
                    )
                )
            ).scalars()
        )
        if "tw_judgment" not in tables:
            return JudgmentPage(**scope, availability="unavailable", rows=[], next_cursor=None)
        condition = where
        groups = StructureGroups() if grouped or structure_id else None
        if cursor and groups is None:
            anchor = (
                await session.execute(
                    text(
                        f"SELECT j.published_at, j.rowid FROM tw_judgment j WHERE {where} "
                        "AND j.judgment_id=:cursor"
                    ),
                    params,
                )
            ).first()
            if not anchor:
                raise InvalidHistoryCursor
            params.update(stamp=anchor[0], seq=anchor[1])
            condition += " AND (j.published_at,j.rowid)<(:stamp,:seq)"
        tracking = {"tw_judgment_tracking", "tw_judgment_event"} <= tables
        columns = (
            "j.judgment_id,j.snapshot_id,j.instrument_id,j.horizon,"
            "j.opportunity_id,j.episode_id,j.direction,j.setup,j.state,j.published_at"
        )
        if groups:
            columns += ",j.as_of,j.supporting_json,j.revision_kind"
        join = ""
        if tracking:
            columns += ",t.phase,t.status,t.terminal_kind,t.outcome_kind"
            columns += ",e.bar_open_at,e.bar_close_at"
            if groups:
                columns += ",e.kind AS event_kind,e.price_source AS event_source"
            join = (
                " LEFT JOIN tw_judgment_tracking t ON t.judgment_id=j.judgment_id"
                " AND t.opportunity_id=j.opportunity_id "
                "AND t.instrument_id=j.instrument_id AND t.horizon=j.horizon"
                " LEFT JOIN tw_judgment_event e ON e.rowid=("
                "SELECT ev.rowid FROM tw_judgment_event ev WHERE ev.judgment_id=t.judgment_id"
                " AND ev.opportunity_id=j.opportunity_id AND ev.instrument_id=j.instrument_id"
                " AND ev.horizon=j.horizon ORDER BY ev.bar_open_ms LIMIT 1)"
            )
        # Apply the detail page's exact lifecycle before cutting the page. Only
        # stream extra rows for phase filters, never read evidence or event bodies.
        sql = (
            f"SELECT {columns} FROM tw_judgment j{join} WHERE {condition} "
            "ORDER BY j.published_at DESC,j.rowid DESC"
        )
        if not phase and not groups:
            sql += " LIMIT :size"
            params["size"] = limit + 1
        rows = []
        next_cursor = None
        seek = cursor if groups else None
        newer_versions = {}
        stream = await session.stream(text(sql), params, execution_options={"yield_per": 64})
        try:
            async for row in stream.mappings():
                timing = event_timing(
                    row["published_at"], row.get("bar_open_at"), row.get("bar_close_at")
                )
                structure = None
                if groups:
                    structure, first = groups.add(row, timing)
                    if structure is None or (grouped and not first):
                        continue
                    if structure_id and structure.structure_id != structure_id:
                        continue
                    if next_cursor:
                        continue
                facts = {
                    "availability": "ready" if tracking else "unavailable",
                    "tracking": {row["judgment_id"]: row},
                }
                lifecycle = judgment_lifecycle(row, facts)
                if not phase or lifecycle["phase"] == phase:
                    if seek:
                        if row["judgment_id"] == seek:
                            seek = None
                        continue
                    if len(rows) == limit:
                        next_cursor = rows[-1].judgment_id
                        if groups:
                            continue  # Finish counting even after the page is full.
                        break
                    if structure:
                        newer_versions[row["judgment_id"]] = structure.versions - 1
                    rows.append(
                        JudgmentSummary(
                            **{**row, "phase": lifecycle["phase"], "label": lifecycle["label"]},
                            structure=structure,
                            first_event_timing=timing,
                        )
                    )
        finally:
            await stream.close()
        if seek:
            raise InvalidHistoryCursor
        # Versions are encountered newest first, across all phases. Once the
        # stream is complete, count from the oldest even on later pages.
        for item in rows:
            if item.structure:
                item.structure_version = item.structure.versions - newer_versions[item.judgment_id]
        return JudgmentPage(
            **scope,
            counts=groups.finish() if groups else None,
            availability="ready" if tracking else "tracking_unavailable",
            rows=rows,
            next_cursor=next_cursor,
        )

    try:
        async with database.session() as session:
            return await read(session)
    except OperationalError as exc:
        # A partial upgrade must never be mistaken for an empty market.
        if "no such column" not in str(exc).lower() and "no such table" not in str(exc).lower():
            raise
        return JudgmentPage(**scope, availability="unavailable", rows=[], next_cursor=None)
