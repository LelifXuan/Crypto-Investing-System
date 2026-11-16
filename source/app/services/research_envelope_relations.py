"""Prove same-series time/geometry relations without using degree as a hierarchy."""

from fractions import Fraction
from itertools import combinations

from app.schemas.research_envelope import EnvelopeRelation, ExactRatio
from app.schemas.research_swing_lifecycle import digest


def _band(model, at):
    tol = model.tolerance.value()
    return model.lower.at(at) - tol, model.upper.at(at) + tol


def _intersection(left, right, first, last):
    """Intersect two linear strips exactly, including crossing between bar opens."""
    start, end = Fraction(first), Fraction(last)
    # lower(left) <= upper(right), lower(right) <= upper(left).
    for a, b in ((left, right), (right, left)):
        at_first = _band(a, first)[0] - _band(b, first)[1]
        at_last = _band(a, last)[0] - _band(b, last)[1]
        if first == last:
            if at_first > 0:
                return None
            continue
        slope = (at_last - at_first) / (last - first)
        if slope == 0:
            if at_first > 0:
                return None
        else:
            crossing = Fraction(first) - at_first / slope
            if slope > 0:
                end = min(end, crossing)
            else:
                start = max(start, crossing)
    return (start, end) if start <= end else None


def _contains(parent, child, points):
    return all(
        _band(parent, at)[0] <= _band(child, at)[0] and _band(parent, at)[1] >= _band(child, at)[1]
        for at in points
    )


def envelope_relations(models, context):
    """Current projection only; historic availability requires a real publication.

    Both inequalities are affine, so containment at both ends proves the whole
    interval. Nested geometry additionally requires 1.5x observed time span and
    1.25x width at each end. These are versioned research criteria, not claims
    about which structure governs the market or how price must break out.
    """
    current = sorted((m for m in models if m.phase == "valid"), key=lambda m: m.model_id)
    last, duration = context.last_open_ms, context.series.duration_ms
    result = []
    for left, right in combinations(current, 2):
        if any(line.duration_ms != duration for m in (left, right) for line in (m.upper, m.lower)):
            raise ValueError("envelope_relation_timeframe_mismatch")
        first = max(left.first_open_ms, right.first_open_ms)
        if first > last:
            raise ValueError("envelope_relation_future_geometry")
        overlap = _intersection(left, right, first, last)
        if overlap is None:
            continue
        points = (first, last)
        l_contains, r_contains = _contains(left, right, points), _contains(right, left, points)
        geometry = (
            "equal"
            if l_contains and r_contains
            else ("left" if l_contains else "right" if r_contains else "none")
        )
        time = (
            "equal"
            if left.first_open_ms == right.first_open_ms
            else ("left" if left.first_open_ms < right.first_open_ms else "right")
        )
        kind = "overlap"
        if geometry == "equal" and left.family == right.family:
            kind = "equivalent"
        elif geometry in {"left", "right"}:
            parent, child = (left, right) if geometry == "left" else (right, left)
            parent_span = (last - parent.first_open_ms) // duration + 1
            child_span = (last - child.first_open_ms) // duration + 1
            wide_enough = all(
                4 * (_band(parent, at)[1] - _band(parent, at)[0])
                >= 5 * (_band(child, at)[1] - _band(child, at)[0])
                for at in points
            )
            kind = (
                "nested"
                if time == geometry and 2 * parent_span >= 3 * child_span and wide_enough
                else "contained"
            )
        payload = dict(
            left_id=left.model_id,
            right_id=right.model_id,
            kind=kind,
            time_contains=time,
            geometry_contains=geometry,
            opposing_slope={left.slope_bias, right.slope_bias} == {"up", "down"},
            observed_close_ms=context.event_time_ms,
            overlap_first_open_ms=ExactRatio.of(overlap[0]),
            overlap_last_open_ms=ExactRatio.of(overlap[1]),
        )
        result.append(
            EnvelopeRelation(
                relation_id="envelope-relation:"
                + digest(
                    [
                        "confirmed-envelope-relations-v1",
                        left.model_id,
                        right.model_id,
                        kind,
                    ]
                ),
                **payload,
            )
        )
    return tuple(result)
