"""Cost observations have their own state; IV is not a premium observation."""

from math import isfinite

COST_STATES = {"unrated"}
COST_LABELS = {"unrated": "保护成本已显示，暂不评价贵便宜"}


def cost_state(analysis):
    group = (analysis.get("evidence_groups") or {}).get("hedge_cost") or {}
    # A provenance/price quarantine has priority over any retained value.
    if group.get("cost_state") == "data_insufficient":
        return "data_insufficient"
    regime = analysis.get("protection_cost_regime") or {}
    if "current_put_cost_pct" in regime:
        value = regime.get("current_put_cost_pct")
        try:
            valid = (
                value is not None
                and not isinstance(value, bool)
                and isfinite(float(value))
                and float(value) >= 0
            )
        except (TypeError, ValueError, OverflowError):
            valid = False
        return "unrated" if valid else "data_insufficient"
    return "unrated" if group.get("cost_state") == "unrated" else "data_insufficient"
