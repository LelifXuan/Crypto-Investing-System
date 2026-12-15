"""Deterministic spot data for navigation and fast interactions only."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from test_analysis_workbench import analysis_payload
from test_structure_workbench import structure_payload


def install_spot_fixtures(page):
    def respond(route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        iid = query.get("instrument_id", [""])[0]
        if not urlsplit(page.url).path.startswith(("/stocks/", "/traditional/")):
            return route.fallback()
        if url.path.endswith("/analysis/bundle"):
            payload = analysis_payload()
        elif url.path.endswith("/structure/tab/bundle"):
            payload = structure_payload()
            payload["snapshot"]["instrument_id"] = iid
        elif url.path.endswith("/market-prices/quotes/latest"):
            return route.fulfill(
                json={
                    "instrument_id": iid,
                    "price_kind": "last",
                    "price": "341.00",
                    "source": "okx:spot.ticker",
                    "ts_event": datetime.now(UTC).isoformat(),
                    "state": "fresh",
                }
            )
        else:
            return route.fallback()
        payload["instrument_id"] = iid
        for row in payload["candles"]:
            row["instrument_id"] = iid
        route.fulfill(json=payload)

    page.route("**/api/v1/**", respond)
