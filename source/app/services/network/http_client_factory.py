from __future__ import annotations

import threading
from time import monotonic
from typing import Any

import httpx

from app.services.network.proxy_detector import (
    ProxyDetectionResult,
    detect_proxy,
    proxy_for_source,
    safe_proxy_state,
    write_proxy_state,
)

_LOCK = threading.Lock()
_PROXY_STATE: ProxyDetectionResult | None = None
_PROXY_STATE_CHECKED_AT = 0.0
_PROXY_STATE_TTL_SECONDS = 60.0


def init_network() -> ProxyDetectionResult:
    """Detect proxy once and persist a redacted state file for diagnostics."""

    result = get_proxy_state(force=True)
    write_proxy_state(result)
    return result


def get_proxy_state(*, force: bool = False) -> ProxyDetectionResult:
    global _PROXY_STATE, _PROXY_STATE_CHECKED_AT
    with _LOCK:
        now = monotonic()
        expired = now - _PROXY_STATE_CHECKED_AT >= _PROXY_STATE_TTL_SECONDS
        if force or _PROXY_STATE is None or expired:
            _PROXY_STATE = detect_proxy()
            _PROXY_STATE_CHECKED_AT = now
            write_proxy_state(_PROXY_STATE)
        return _PROXY_STATE


def client_for_source(
    source_key: str,
    *,
    timeout: float | httpx.Timeout = 20,
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Create an AsyncClient using the configured per-source proxy policy.

    The factory never requires users to set HTTPS_PROXY manually. It detects
    local proxies automatically, applies them only to sources that should use
    them, and stores only redacted diagnostic state.
    """

    result = get_proxy_state()
    proxy = proxy_for_source(source_key, result.proxy_detected, result.selected_proxy)
    # Environment proxies are inputs to detection, not a second implicit route.
    # In particular direct_first must remain direct with HTTPS_PROXY present.
    client_kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, **kwargs}
    if headers:
        client_kwargs["headers"] = headers
    if proxy and proxy.startswith(("http://", "https://")):
        client_kwargs["proxy"] = proxy
    return httpx.AsyncClient(**client_kwargs)


def current_network_status() -> dict[str, Any]:
    return safe_proxy_state(get_proxy_state())
