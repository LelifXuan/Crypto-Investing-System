"""Compare two explicitly linked publications without reading either tracking stream."""

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.schemas.judgment_history import ConditionChange, JudgmentComparison
from app.services.trading_workspace.judgment_groups import structure_for


def _decode(raw, expected):
    try:
        # Numeric tokens from a legacy payload must never pass through binary float.
        value = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    except (ValueError, TypeError, InvalidOperation, RecursionError):
        return None
    return value if isinstance(value, expected) else None


def _price(value):
    if not isinstance(value, (str, Decimal)) or not str(value).strip():
        return None
    try:
        price = Decimal(value)
    except InvalidOperation:
        return None
    return price if price.is_finite() else None


def _targets(row):
    values = _decode(row.get("targets_json"), list)
    if values is None:
        return None
    prices = [_price(value) for value in values]
    # Dropping one invalid target would silently change the sequence.
    return prices if None not in prices else None


def _value(value):
    if isinstance(value, list):
        return [str(price) for price in value]
    return str(value) if value is not None else None


def _field(key, before, after):
    if before is None or after is None:
        status = "unknown"
    else:
        status = "same" if before == after else "changed"
    delta = None
    if status == "changed" and isinstance(before, Decimal) and isinstance(after, Decimal):
        # Subtract at the finer scale of the two frozen values, including a carry
        # digit. A malformed exponent must not force an unbounded allocation.
        most = max(before.adjusted(), after.adjusted())
        least = min(before.as_tuple().exponent, after.as_tuple().exponent)
        if -256 <= least <= most <= 256:
            with localcontext() as ctx:
                ctx.prec = most - least + 2
                delta = str(after - before)
    return ConditionChange(
        field=key, before=_value(before), after=_value(after), status=status, price_delta=delta
    )


def _instant(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
        return value.astimezone(UTC) if value.tzinfo else None
    except (ValueError, OverflowError):
        return None


def compare_conditions(prior, selected):
    fields = []
    prior_targets, selected_targets = _targets(prior), _targets(selected)
    for group, keys in (
        ("trigger", ("entry_zone_low", "entry_zone_high", "chase_limit")),
        ("invalidation", ("protective_stop",)),
    ):
        left = _decode(prior.get(group + "_json"), dict)
        right = _decode(selected.get(group + "_json"), dict)
        left, right = left or {}, right or {}
        present = left.keys() | right.keys()
        if not present:
            fields.append(_field(group, None, None))
        for key in [k for k in keys if k in present] + sorted(present.difference(keys)):
            a, b = _price(left.get(key)), _price(right.get(key))
            if group == "trigger" and key == "target":
                # Freeze may mirror the single trigger target in targets_json.
                # Count that change once, but retain a divergent raw trigger.
                if left.get(key) is None and right.get(key) is None:
                    continue
                if prior_targets == (
                    [a] if left.get(key) is not None else []
                ) and selected_targets == ([b] if right.get(key) is not None else []):
                    continue
            fields.append(_field(f"{group}.{key}", a, b))
    fields.append(_field("targets", prior_targets, selected_targets))
    for key in ("direction", "setup", "state", "expires_at", "expiry_bars", "expiry_rule"):
        a, b = prior.get(key), selected.get(key)
        if a is None and b is None:
            continue
        if key == "expires_at":
            a, b = (value.isoformat() if value else None for value in map(_instant, (a, b)))
        fields.append(_field(key, a, b))
    return fields


async def read_comparison(database, selected):
    """Fetch at most one predecessor even when the requested chain is truncated."""
    jid, pid = selected["judgment_id"], selected.get("prior_judgment_id")
    if not pid:
        status = "initial" if selected.get("revision_kind") == "initial" else "unlinked"
        return JudgmentComparison(judgment_id=jid, status=status)

    # Check scope and time against the stored pointer, never infer the predecessor
    # from the next visible row. SQLite insertion order resolves publication ties.
    statement = text("""
        SELECT p.judgment_id,p.instrument_id,p.horizon,p.as_of,p.supporting_json,
               p.episode_id,p.published_at,p.direction,p.setup,p.state,
               p.trigger_json,p.invalidation_json,p.targets_json,
               p.expires_at,p.expiry_bars,p.expiry_rule,p.rowid<s.rowid AS written_first
          FROM tw_judgment s JOIN tw_judgment p ON p.judgment_id=s.prior_judgment_id
         WHERE s.judgment_id=:jid AND p.judgment_id=:pid AND p.snapshot_id<>s.snapshot_id
           AND p.instrument_id=s.instrument_id AND p.horizon=s.horizon
           AND p.opportunity_id=s.opportunity_id AND p.view_key=s.view_key
    """)
    try:
        async with database.session() as session:
            result = await session.execute(statement, {"jid": jid, "pid": pid})
            prior = result.mappings().first()
    except OperationalError:
        # Keep the selected record readable if the optional lookup fails.
        logging.getLogger(__name__).warning("Previous judgment lookup failed", exc_info=True)
        return JudgmentComparison(judgment_id=jid, status="unavailable")
    then = _instant(prior["published_at"]) if prior else None
    now = _instant(selected["published_at"])
    if then is None or now is None or then > now or (then == now and not prior["written_first"]):
        return JudgmentComparison(judgment_id=jid, status="unavailable")
    earlier, current = structure_for(prior), structure_for(selected)
    if prior["episode_id"] != selected["episode_id"] or (
        earlier and current and earlier.structure_id != current.structure_id
    ):
        return JudgmentComparison(judgment_id=jid, status="different_episode")
    return JudgmentComparison(
        judgment_id=jid,
        prior_judgment_id=pid,
        status="ready",
        prior_published_at=prior["published_at"],
        fields=compare_conditions(prior, selected),
    )
