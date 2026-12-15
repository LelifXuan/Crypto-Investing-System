"""Read-view direction tags for market-news headlines use keyword rules."""

import pytest

from app.api.v1.endpoints.market_events import _event_payload_for_view
from app.services.news_direction import classify_news_direction


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SEC approves spot Bitcoin ETF", "bullish"),
        ("Stablecoin issuer wins license approval", "bullish"),
        ("交易所获得牌照批准", "bullish"),
        ("Regulator rejects spot ETF filing", "bearish"),
        ("Exchange hacked and funds drained", "bearish"),
        ("交易所遭黑客攻击，用户资金被盗", "bearish"),
        ("Bank holiday schedule announced", "neutral"),
        ("Bitcoin ETF approval faces lawsuit", "neutral"),
        ("Dario Amodei asks his horse for advice", "neutral"),
    ],
)
def test_news_direction_keyword_rules(text, expected):
    assert classify_news_direction(text) == expected


def test_news_direction_respects_word_boundaries_and_unique_counts():
    # `ban` must not match inside `Bank`.
    assert classify_news_direction("Bank of America opens branches") == "neutral"
    # Repeated occurrences of the same term count once.
    assert classify_news_direction("approve approve approve rejected") == "neutral"


def test_event_payload_view_attaches_direction_without_mutating_stored_payload():
    payload = {"translation_status": "translated", "translated_title": "监管拒绝现货 ETF 申请"}
    result = _event_payload_for_view(payload, True, "Regulator rejects spot ETF filing", None)
    assert result["news_direction"] == "bearish"
    assert "news_direction" not in payload
    disabled = _event_payload_for_view(payload, False, "Regulator rejects spot ETF filing", None)
    assert disabled["news_direction"] == "bearish"
    assert "translated_title" not in disabled
