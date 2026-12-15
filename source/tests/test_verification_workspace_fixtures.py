"""Fixture opt-in and failure semantics for the workspace browser gate."""

from types import SimpleNamespace

import pytest
import verify_pages


class CapturedPage:
    def __init__(self):
        self.routes = []

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))


@pytest.mark.parametrize("page_id", sorted(verify_pages.WORKSPACE_PAGES))
def test_workspace_fixture_requires_explicit_opt_in(page_id):
    page = CapturedPage()
    path, mode = verify_pages.prepare_cold_page(page, page_id, fixtures=False)
    assert path == verify_pages.PAGE_ROUTES[page_id]
    assert mode == "server-data"
    assert page.routes == []


@pytest.mark.parametrize(
    "page_id,market,instrument",
    [
        ("trading-workspace", "crypto", "btc-usdt-perp"),
        ("trading-workspace-traditional", "traditional", "xaut-usdt"),
    ],
)
def test_workspace_fixture_preserves_market_and_weekly_identity(page_id, market, instrument):
    page = CapturedPage()
    path, mode = verify_pages.prepare_cold_page(page, page_id, fixtures=True)
    assert path.endswith("?horizon=weekly")
    assert mode == "deterministic-fixture"
    handler = page.routes[0][1]
    payloads = []
    for endpoint in ("trading-workspace/opportunities", "analysis/bundle", "structure/tab/bundle"):
        handler(
            SimpleNamespace(
                request=SimpleNamespace(url=f"http://example.test/api/v1/{endpoint}"),
                fulfill=lambda **response: payloads.append(response["json"]),
            )
        )
    main, analysis, structure = payloads
    assert main["market"] == market
    assert main["instrument_id"] == instrument
    assert main["horizon"] == "weekly"
    assert len(analysis["candles"]) == 220
    assert analysis["timeframe"] == "1w"
    assert structure["snapshot"]["instrument_id"] == instrument
    assert structure["snapshot"]["classic_patterns"]["primary"]["renderable"]


def test_missing_painted_workspace_data_fails_instead_of_accepting_shell():
    class ShellOnlyPage:
        def wait_for_function(self, _script, **_kwargs):
            raise TimeoutError("No populated data; container alone does not satisfy predicate")

    ok, state = verify_pages.verify_workspace_data(ShellOnlyPage(), timeout_ms=1)
    assert not ok
    assert state == "no-rendered-workspace-data:TimeoutError"


def test_spa_fixture_dispatches_both_markets_without_intercepting_reference_pages():
    page = CapturedPage()
    verify_pages.install_workspace_spa_fixtures(page)
    assert len(page.routes) == 1
    dispatch = page.routes[0][1]
    responses = []
    fallbacks = []
    for path, market in (("crypto", "crypto"), ("traditional", "traditional")):
        page.url = f"http://example.test/{path}"
        dispatch(
            SimpleNamespace(
                request=SimpleNamespace(
                    url=f"http://example.test/api/v1/trading-workspace/opportunities?market={market}"
                ),
                fulfill=lambda **response: responses.append(response["json"]),
                fallback=lambda: fallbacks.append(True),
            )
        )
    assert [row["market"] for row in responses] == ["crypto", "traditional"]
    assert not fallbacks
    page.url = "http://example.test/indicators-page"
    dispatch(
        SimpleNamespace(
            request=SimpleNamespace(url="http://example.test/api/v1/analysis/bundle"),
            fallback=lambda: fallbacks.append(True),
        )
    )
    assert fallbacks == [True]
    assert verify_pages.WORKSPACE_PAGES <= verify_pages.SPA_NAV_PAGES
