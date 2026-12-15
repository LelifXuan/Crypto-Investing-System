from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.services.macro.vix_quote import parse_quote


def test_source_time_determines_expiry_even_on_weekends():
    observed = datetime(2026, 11, 20, 21, 15, tzinfo=UTC)
    meta = {
        "symbol": "^VIX",
        "instrumentType": "INDEX",
        "regularMarketPrice": Decimal("35.89"),
        "regularMarketTime": int(observed.timestamp()),
    }
    cutoff = observed + timedelta(hours=12)
    assert parse_quote(meta, cutoff).state == "fresh"
    assert parse_quote(meta, cutoff + timedelta(milliseconds=1)).state == "expired"
    for invalid in ({"symbol": "VIXY"}, {"regularMarketTime": None}, {"regularMarketPrice": 0}):
        with pytest.raises(ValueError):
            parse_quote(meta | invalid, cutoff)
    with pytest.raises(ValueError):
        parse_quote(meta, observed - timedelta(seconds=1))
