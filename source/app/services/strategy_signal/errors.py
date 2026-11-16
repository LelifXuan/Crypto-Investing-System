"""Availability errors for strategy inputs, never market conclusions."""


class StrategyInputUnavailable(RuntimeError):
    """A required published input is missing, stale, or unverifiable."""
