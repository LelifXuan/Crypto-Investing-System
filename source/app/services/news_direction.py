"""Keyword-based direction tag for market-news headlines.

The tag is a descriptive reading of the title/summary text, not a market
conclusion or trading signal. It is computed only at read/view time so the
stored event payload and historical facts stay unchanged.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.market_event_sources import load_market_event_normalization_rules


def _matches(terms: Any, text: str) -> set[str]:
    found: set[str] = set()
    for raw in terms or ():
        term = str(raw or "").strip().casefold()
        if not term:
            continue
        if term.isascii():
            # Word boundaries keep short words such as `ban` out of `bank`
            # and `listing` out of unrelated longer tokens.
            pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
            if re.search(pattern, text):
                found.add(term)
        elif term in text:
            found.add(term)
    return found


def classify_news_direction(*texts: Any, rules: dict[str, Any] | None = None) -> str:
    """Return ``bullish``, ``bearish`` or ``neutral`` from keyword counts.

    Each unique matched keyword counts once per side. A tie (including when
    both sides are absent) stays neutral; conflicting evidence never becomes a
    forced direction. Missing rules yield neutral rather than guessing.
    """
    text = " ".join(str(value or "") for value in texts if value is not None).casefold()
    if not text.strip():
        return "neutral"
    if rules is None:
        rules = load_market_event_normalization_rules().get("news_direction_rules") or {}
    bullish = _matches(rules.get("bullish"), text)
    bearish = _matches(rules.get("bearish"), text)
    if len(bullish) > len(bearish):
        return "bullish"
    if len(bearish) > len(bullish):
        return "bearish"
    return "neutral"
