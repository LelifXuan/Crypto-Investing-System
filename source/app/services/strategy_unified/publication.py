"""Preserve the last usable unified snapshot across all publisher lanes."""

from app.services.strategy_signal.input_contract import is_usable_price


def has_usable_period_prices(payload: dict) -> bool:
    """Reject missing prices or synthetic fallbacks; provenance needs separate verification."""
    required = {"1M", "1w", "1d", "4h", "1h", "15m"}
    nodes = payload.get("timeframe_stack")
    if (
        not isinstance(nodes, list)
        or len(nodes) != len(required)
        or not all(
            isinstance(node, dict) and isinstance(node.get("timeframe"), str) for node in nodes
        )
    ):
        return False
    by_timeframe = {node["timeframe"]: node for node in nodes}
    if set(by_timeframe) != required:
        return False
    for node in by_timeframe.values():
        raw_status = node.get("raw_status")
        if not isinstance(raw_status, dict) or raw_status.get("cache_state") in {
            None,
            "missing",
            "error",
            "updating",
            "context_fallback",
        }:
            return False
        if not is_usable_price(node.get("current_price")):
            return False
    return True


async def ensure_degraded_does_not_replace_lkg(repository, cache_key: str, payload: dict) -> None:
    if payload.get("status") != "degraded" or not hasattr(repository, "get_page_snapshot_cache"):
        return
    previous = await repository.get_page_snapshot_cache(cache_key)
    old = getattr(previous, "payload_json", None)
    if isinstance(old, dict) and old.get("snapshot_key") and old.get("status") != "degraded":
        # The owning writer also rolls back any setup/audit writes made while
        # constructing the rejected degraded result.
        raise RuntimeError("strategy_rebuild_degraded_preserving_previous_snapshot")
