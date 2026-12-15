"""Research grouping for rolling windows. Does not change a plan's budget identity."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from app.schemas.judgment_history import (
    EventTiming,
    JudgmentCounts,
    JudgmentStructure,
    TrackingObservation,
)


def _utc(value):
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("missing timezone")
    return instant.astimezone(UTC)


def structure_for(row) -> JudgmentStructure | None:
    """Recover only an explicit, confirmed structure. Never use a price or episode alone."""
    try:
        evidence = json.loads(row["supporting_json"], parse_float=Decimal)
        anchor = evidence["anchor"]
        if anchor["version"] != "structure-close-v1":
            return None
        kind, raw = anchor["kind"], anchor["price"]
        if kind not in ("support", "resistance") or not isinstance(raw, str) or len(raw) > 128:
            return None
        price = Decimal(raw)
        if not price.is_finite() or price <= 0 or abs(price.as_tuple().exponent) > 256:
            return None
        point = _utc(anchor["bar_close"])
        confirmed = _utc(anchor["confirmed_close"])
        if not point <= confirmed <= _utc(row["as_of"]):
            return None
        setup, direction = row["setup"], row["direction"]
        if not setup or direction not in ("long", "short"):
            return None
        # No Decimal.normalize() here: the ambient precision can round high precision prices.
        canonical = format(price, "f")
        if "." in canonical:
            canonical = canonical.rstrip("0").rstrip(".")
        key = [
            anchor["version"],
            row["instrument_id"],
            row["horizon"],
            setup,
            direction,
            kind,
            canonical,
            point.isoformat(),
            confirmed.isoformat(),
        ]
        digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
        return JudgmentStructure(
            structure_id=digest,
            kind=kind,
            price=canonical,
            bar_close=point.isoformat(),
            confirmed_close=confirmed.isoformat(),
            versions=1,
            first_judgment_id=row["judgment_id"],
        )
    except (KeyError, ValueError, TypeError, OverflowError, InvalidOperation, RecursionError):
        return None


def _first_observation(row, timing: EventTiming) -> TrackingObservation:
    """Only a recorded first event wholly after publication can enter the ratio."""
    status, phase = row.get("status"), row.get("phase")
    event = row.get("event_kind")
    if status not in {"idle", "running", "pending", "terminal"}:
        return "unknown"
    if not event:
        return "pending" if phase == "watching" and status != "terminal" else "unknown"
    if timing == "unknown" or not row.get("event_source"):
        return "unknown"
    if timing != "after_publication":
        return "timing_uncertain"
    if status != "terminal":
        return "triggered" if phase == "triggered" and event == "triggered" else "unknown"
    outcome = row.get("terminal_kind")
    if outcome == "path_ambiguous":
        return "ambiguous"
    if event == "triggered" and outcome in {"target_hit", "stop_hit", "observation_exhausted"}:
        return "triggered"
    if event == outcome == "expired_no_trigger":
        return "expired"
    if event == outcome == "invalidated":
        return "invalidated"
    return "unknown"


class StructureGroups:
    """Consume newest first. Paging must not change the representative or counts."""

    def __init__(self):
        self.counts = JudgmentCounts()
        self.structures: dict[str, JudgmentStructure] = {}

    def finish(self):
        observations = Counter(s.first_observation for s in self.structures.values())
        self.counts.first_observations = dict(observations)
        self.counts.prior_tracking = dict(
            Counter(
                s.first_tracking
                for s in self.structures.values()
                if s.first_observation == "previously_triggered"
            )
        )
        self.counts.resolved = sum(observations[k] for k in ("triggered", "invalidated", "expired"))
        return self.counts

    def add(self, row, timing: EventTiming):
        counts = self.counts
        counts.versions += 1
        kind = row["revision_kind"]
        if kind == "initial":
            counts.initial += 1
        elif kind == "substantive":
            counts.substantive += 1
        elif kind == "republished":
            counts.republished += 1
        else:
            counts.unclassified += 1
        anchor = structure_for(row)
        if anchor is None:
            counts.without_anchor += 1
            return None, False
        existing = self.structures.get(anchor.structure_id)
        if existing:
            existing.versions += 1
            anchor = existing
        else:
            self.structures[anchor.structure_id] = anchor
            counts.verified_structures += 1
        # The stream is descending. The last member encountered is always
        # the earliest recorded version, even outside the requested page.
        anchor.first_judgment_id = row["judgment_id"]
        # The tracker always starts at watching, even when the setup already
        # triggered. A later price touch cannot become a new setup signal.
        anchor.first_tracking = _first_observation(row, timing)
        if row.get("state") == "triggered":
            anchor.first_observation = "previously_triggered"
        elif row.get("state") in {"watching", "armed"}:
            anchor.first_observation = anchor.first_tracking
        else:
            anchor.first_observation = "not_waiting"
        return anchor, existing is None
