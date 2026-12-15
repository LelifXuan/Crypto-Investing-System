"""Historical setup confirmation and its own cutoff, independent of later tracking."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException
from itertools import pairwise
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.exc import OperationalError

from app.schemas.judgment_history import JudgmentOrigin
from app.schemas.trading_workspace import TriggerReview, TriggerReviewAtClose
from app.services.trading_workspace.opportunity_read import review_trigger_path


def review_at_close(evaluation, bars, *, input_bar_count, explicit_closes):
    """Freeze the analysis close even when the path check stopped much earlier."""
    from app.services.trading_workspace.publication import judgment_bar_duration_ms

    review = review_trigger_path(evaluation, bars, input_bar_count=input_bar_count)
    if not review:
        return None
    index = evaluation.trigger_bar_index
    if (
        not explicit_closes
        or evaluation.triggered_at is None
        or index is None
        or not 0 <= index < len(bars)
        or evaluation.triggered_at != bars[index].closed_at
        or not bars[-1].close.is_finite()
        or bars[-1].close <= 0
    ):
        return review
    step = timedelta(milliseconds=judgment_bar_duration_ms(evaluation.provenance.bar_interval))
    # Never infer an elapsed count from a wall clock or a partial path check.
    closes = [bar.closed_at for bar in bars[index:]]
    if any(b <= a for a, b in pairwise(closes)):
        return review
    continuous = all(b - a == step for a, b in pairwise(closes))
    return TriggerReviewAtClose(
        **review,
        reference_close_at=bars[-1].closed_at,
        reference_close=bars[-1].close,
        elapsed_bars=len(closes) - 1 if continuous else None,
    ).model_dump(mode="json")


def _time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("missing UTC offset")
    return result


def _distance(origin, trigger, frozen):
    """Unsigned gap to the nearer edge, as a percentage of that same edge."""
    if not isinstance(origin.review, TriggerReviewAtClose):
        return
    try:
        zone = json.loads(frozen, parse_float=Decimal)
        low, high = (Decimal(zone[k]) for k in ("entry_zone_low", "entry_zone_high"))
        if not (low.is_finite() and high.is_finite() and 0 < low <= high):
            return
        if (low, high) != (Decimal(trigger["entry_zone_low"]), Decimal(trigger["entry_zone_high"])):
            return
        price = origin.review.reference_close
        if low <= price <= high:
            origin.position = "inside"
            origin.distance = origin.distance_pct = Decimal(0)
            return
        edge = low if price < low else high
        gap = abs(price - edge)
        pct = (gap * 100 / edge).quantize(Decimal("0.01"))
        origin.position = "below" if price < low else "above"
        origin.boundary, origin.distance, origin.distance_pct = edge, gap, pct
    except (KeyError, TypeError, ValueError, DecimalException):
        return


def _origin(row, raw, checksum) -> JudgmentOrigin | None:
    """Require a unique match in this immutable publication, not the current head."""
    if not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != checksum:
        return None
    try:
        body = json.loads(raw, parse_float=Decimal)
        as_of = _time(row["as_of"])
        if body["snapshot_id"] != row["snapshot_id"] or _time(body["as_of"]) != as_of:
            return None
        (item,) = (
            entry
            for entry in body["opportunities"]
            if entry["opportunity_id"] == row["opportunity_id"]
        )
        if (
            any(item[k] != row[k] for k in ("episode_id", "direction", "setup", "state"))
            or item["primary_horizon"] != row["horizon"]
        ):
            return None
        at = _time(item["triggered_at"])
        if at > as_of or as_of > _time(row["published_at"]):
            return None
        origin = JudgmentOrigin(
            judgment_id=row["judgment_id"], snapshot_id=row["snapshot_id"], triggered_at=at
        )
        review = item.get("trigger_review")
        if not review:
            return origin
        cls = TriggerReviewAtClose if "reference_close" in review else TriggerReview
        verified = cls.model_validate(review)
        if verified.as_of != as_of or verified.bars_checked < 0:
            return None
        if any(
            t is not None and not at <= t <= as_of
            for t in (verified.checked_through, verified.terminal_at)
        ):
            return None
        if isinstance(verified, TriggerReviewAtClose):
            if not at <= verified.reference_close_at <= as_of or any(
                t and t > verified.reference_close_at
                for t in (verified.checked_through, verified.terminal_at)
            ):
                return None
            if verified.elapsed_bars is not None and verified.elapsed_bars < verified.bars_checked:
                return None
        origin.review = verified
        _distance(origin, item.get("trigger"), row.get("trigger_json"))
        return origin
    except (KeyError, ValueError, TypeError, DecimalException, RecursionError, OverflowError):
        return None


async def read_origins(database, judgments: list[dict[str, Any]]) -> dict[str, JudgmentOrigin]:
    """One indexed lookup for the selected versions only, including older folds."""
    selected = {
        f"{row['view_key']}#{row['snapshot_id']}": row
        for row in judgments
        if row.get("state") == "triggered"
    }
    if not selected:
        return {}
    query = text(
        "SELECT pub_id, view_key, snapshot_id, body_json, body_sha256 "
        "FROM tw_publication WHERE pub_id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    try:
        async with database.session() as session:
            publications = (await session.execute(query, {"ids": list(selected)})).mappings().all()
    except OperationalError as exc:
        # Some installations retain only the judgment tables.
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            return {}
        raise
    origins = {}
    for pub in publications:
        row = selected[pub["pub_id"]]
        if row["view_key"] != pub["view_key"] or row["snapshot_id"] != pub["snapshot_id"]:
            continue
        origin = _origin(row, pub["body_json"], pub["body_sha256"])
        if origin is not None:
            origins[origin.judgment_id] = origin
    return origins
