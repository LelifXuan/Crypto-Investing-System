"""Keep historical setup facts separate from exact-publication tracking facts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping

from sqlalchemy import text

from app.schemas.trading_workspace import OpportunityValidity, TriggerReview


def review_trigger_path(
    evaluation: Any, bars: Any, *, input_bar_count: int | None = None
) -> dict[str, Any] | None:
    """Bounded publication-time replay; never recompute frozen target geometry.

    The confirmation bar is excluded: its intrabar path belongs to setup
    confirmation, not to a hypothetical entry before that confirmation.
    """
    from app.services.trading_workspace.lifecycle import TIMELINE_BY_HORIZON
    from app.services.trading_workspace.publication import (
        JudgmentBar,
        JudgmentConditions,
        evaluate_judgment_bar,
        judgment_bar_duration_ms,
    )

    if evaluation.state != "triggered":
        return None
    result = TriggerReview(
        reason="trigger_time_unknown",
        as_of=evaluation.provenance.as_of,
        input_bar_count=input_bar_count if input_bar_count is not None else len(bars),
    )
    index = evaluation.trigger_bar_index
    if evaluation.triggered_at is None or index is None or not 0 <= index < len(bars):
        return result.model_dump(mode="json")
    geometry = evaluation.geometry
    if geometry is None or geometry.protective_stop is None:
        result.reason = "protective_boundary_unknown"
        return result.model_dump(mode="json")
    duration = timedelta(milliseconds=judgment_bar_duration_ms(evaluation.provenance.bar_interval))
    conditions = JudgmentConditions(
        direction=str(getattr(evaluation.direction, "value", evaluation.direction)),
        entry_low=geometry.entry_zone_low,
        entry_high=geometry.entry_zone_high,
        stop=geometry.protective_stop,
        targets=() if geometry.target is None else (geometry.target,),
        # Do not reinterpret the existing publication-based expiry clock.
        expiry_bars=None,
    )
    result.checked_through = evaluation.triggered_at
    for bar in bars[index + 1 :]:
        if bar.closed_at != result.checked_through + duration:
            result.reason = "trigger_path_gap"
            return result.model_dump(mode="json")
        open_at = bar.closed_at - duration
        outcome = evaluate_judgment_bar(
            conditions,
            JudgmentBar(
                open_ms=int(open_at.timestamp() * 1000),
                open_at=open_at,
                close_at=bar.closed_at,
                high=bar.high,
                low=bar.low,
                close=bar.close,
            ),
            phase="triggered",
            bars_since_publish=result.bars_checked + 1,
        )
        result.bars_checked += 1
        result.checked_through = bar.closed_at
        if outcome.terminal:
            result.status = "terminal"
            result.reason = "historical_price_condition_reached"
            result.terminal_kind = outcome.kind
            result.terminal_at = bar.closed_at
            return result.model_dump(mode="json")
    timeline = TIMELINE_BY_HORIZON.get(evaluation.provenance.primary_horizon)
    if timeline is None or result.bars_checked >= timeline.observe_bars:
        # This is a request to reassess an old signal, not an invented expiry fact.
        result.reason = "trigger_reassessment_due"
    else:
        result.status = "verified"
        result.reason = "trigger_path_checked"
    return result.model_dump(mode="json")


def _clock(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
    except (TypeError, ValueError):
        return None


def validity_from_tracking(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """A post-publication cursor does not prove trigger-to-publication coverage.

    Even active tracking remains unverified for *current* eligibility. Only an
    exact judgment's terminal observation is conclusive; never inherit another
    snapshot's outcome merely because opportunity/episode IDs happen to match.
    """
    result = OpportunityValidity()
    if row:
        result.judgment_id = row.get("judgment_id")
        result.last_checked_at = _clock(row.get("last_checked_at"))
        result.checked_bar_open_at = _clock(row.get("cursor_bar_open_at"))
        if result.checked_bar_open_at is None and row.get("cursor_bar_open_ms") is not None:
            try:
                result.checked_bar_open_at = datetime.fromtimestamp(
                    int(row["cursor_bar_open_ms"]) / 1000, UTC
                )
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        result.tracking_phase = row.get("phase")
        if row.get("status") == "terminal" and row.get("terminal_kind"):
            result.status = "terminal"
            result.reason = "judgment_terminal"
            result.terminal_kind = str(row["terminal_kind"])
            result.terminal_at = _clock(row.get("terminal_at"))
    return result.model_dump(mode="json")


async def annotate_opportunity_reads(
    session: Any,
    payload: dict[str, Any],
    *,
    snapshot_id: str,
    view_key: str,
    inputs_current: bool = False,
) -> None:
    """Copy opportunities before enrichment; old stored bodies remain untouched."""
    tracking = {}
    opportunities = payload.get("opportunities") or []
    if session is not None and opportunities:
        rows = (
            await session.execute(
                text(
                    "SELECT j.opportunity_id, j.judgment_id, t.status, t.phase, "
                    "t.terminal_kind, t.terminal_at, t.last_checked_at, "
                    "t.cursor_bar_open_at, t.cursor_bar_open_ms "
                    "FROM tw_judgment j LEFT JOIN tw_judgment_tracking t "
                    "ON t.judgment_id = j.judgment_id "
                    "WHERE j.snapshot_id = :snapshot_id AND j.view_key = :view_key"
                ),
                {"snapshot_id": snapshot_id, "view_key": view_key},
            )
        ).mappings()
        tracking = {row["opportunity_id"]: row for row in rows}
    payload["opportunities"] = [
        {
            **opportunity,
            "triggered_at": opportunity.get("triggered_at"),
            "current_validity": current_validity(
                opportunity,
                tracking.get(opportunity["opportunity_id"]),
                inputs_current=inputs_current,
                published_at=payload.get("published_at"),
                expected_as_of=payload.get("as_of") or "",
                expected_horizon=view_key.partition("|")[2].partition("|")[0],
            ),
        }
        for opportunity in opportunities
    ]


def _consistent_verification(
    opportunity: Mapping[str, Any],
    review: Mapping[str, Any],
    *,
    expected_as_of: str | None,
    expected_horizon: str | None,
) -> bool:
    """A status flag alone cannot restore an ended or out-of-window trigger."""
    from app.services.trading_workspace.lifecycle import TIMELINE_BY_HORIZON
    from app.services.trading_workspace.publication import (
        judgment_bar_duration_ms,
        judgment_bar_interval,
    )

    horizon = opportunity.get("primary_horizon")
    if not isinstance(horizon, str) or horizon not in TIMELINE_BY_HORIZON:
        return False
    bars, inputs = review.get("bars_checked"), review.get("input_bar_count")
    if (
        opportunity.get("state") != "triggered"
        or review.get("reason") != "trigger_path_checked"
        or review.get("terminal_kind") is not None
        or review.get("terminal_at") is not None
        or type(bars) is not int
        or type(inputs) is not int
        or (expected_horizon is not None and horizon != expected_horizon)
        or not 0 <= bars < inputs <= 1200
        or bars >= TIMELINE_BY_HORIZON[horizon].observe_bars
    ):
        return False

    # Never infer the confirmation time from a cursor, or replace missing
    # confirmation bars with a later retouch of the zone.
    try:
        start = datetime.fromisoformat(opportunity["triggered_at"])
        end = datetime.fromisoformat(review["checked_through"])
        as_of = datetime.fromisoformat(review["as_of"])
        if expected_as_of is not None and datetime.fromisoformat(expected_as_of) != as_of:
            return False
        if any(t.tzinfo is None for t in (start, end, as_of)):
            return False
        duration = timedelta(milliseconds=judgment_bar_duration_ms(judgment_bar_interval(horizon)))
        if end != start + bars * duration or end > as_of:
            return False
        # v1 reviews before the reference-close extension have no such fields.
        if any(k in review for k in ("reference_close_at", "reference_close", "elapsed_bars")):
            from app.schemas.trading_workspace import TriggerReviewAtClose

            reference = TriggerReviewAtClose.model_validate(review)
            if reference.reference_close_at != end or reference.elapsed_bars != bars:
                return False
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


def verified_trigger_for_plan(
    published: Mapping[str, Any] | None, *, snapshot_id: str, opportunity_id: str, view_key: str
) -> dict[str, Any] | None:
    """Fail closed on conflicting evidence before reading the bounded candle window."""
    if not published or published["view_key"] != view_key:
        return None
    raw = published["body_json"]
    try:
        if (
            not isinstance(raw, str)
            or hashlib.sha256(raw.encode()).hexdigest() != published["body_sha256"]
        ):
            return None
        body = json.loads(raw)
        if not isinstance(body, dict) or body["snapshot_id"] != snapshot_id:
            return None
        (item,) = (
            item
            for item in body["opportunities"]
            if isinstance(item, dict) and item.get("opportunity_id") == opportunity_id
        )
        proof = item["trigger_review"]
        if (
            not isinstance(proof, dict)
            or proof.get("version") != "trigger-review-v1"
            or proof.get("status") != "verified"
        ):
            return None
        if not _consistent_verification(
            item,
            proof,
            expected_as_of=body["as_of"] or "",
            expected_horizon=view_key.partition("|")[2].partition("|")[0],
        ):
            return None
        return item
    except (KeyError, TypeError, ValueError, RecursionError):
        return None


def current_validity(
    opportunity: Mapping[str, Any],
    tracking: Mapping[str, Any] | None = None,
    *,
    inputs_current: bool = False,
    published_at: str | None = None,
    expected_as_of: str | None = None,
    expected_horizon: str | None = None,
) -> dict[str, Any]:
    result = validity_from_tracking(tracking)
    if result["status"] == "terminal":
        return result
    review = opportunity.get("trigger_review") or {}
    if not isinstance(review, Mapping) or review.get("version") != "trigger-review-v1":
        return result
    if review.get("status") == "verified" and not _consistent_verification(
        opportunity, review, expected_as_of=expected_as_of, expected_horizon=expected_horizon
    ):
        result["reason"] = "trigger_review_inconsistent"
        return result
    if review.get("status") == "terminal" or (
        review.get("status") == "verified" and inputs_current
    ):
        result.update(
            status=review["status"],
            reason=review["reason"],
            checked_through=review.get("checked_through"),
            review_published_at=published_at,
            terminal_kind=review.get("terminal_kind"),
            terminal_at=review.get("terminal_at"),
        )
    elif review.get("status") == "verified":
        result["reason"] = "publication_inputs_changed_or_stale"
    else:
        result["reason"] = review.get("reason") or result["reason"]
    return result
