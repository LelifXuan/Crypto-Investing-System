"""Configured macro routes remain explicit even when ambient proxies exist."""

from types import SimpleNamespace

import pytest

from app.services.network import http_client_factory as module


@pytest.mark.parametrize("source", ["fred", "tiingo", "alpha_vantage", "alphavantage", "okx"])
def test_factory_uses_macro_direct_policy_without_breaking_okx_proxy(monkeypatch, source):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9876")
    monkeypatch.setattr(
        module,
        "get_proxy_state",
        lambda: SimpleNamespace(proxy_detected=True, selected_proxy="http://127.0.0.1:7890"),
    )
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: kwargs)
    client = module.client_for_source(source)
    assert client["trust_env"] is False
    assert client.get("proxy") == ("http://127.0.0.1:7890" if source == "okx" else None)
