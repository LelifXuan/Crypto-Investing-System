from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import cached_property
from time import perf_counter
from typing import Any

import httpx

from app.services.btc_derivatives.sources.backoff import SourceBackoff, SourceDeferred
from app.services.btc_derivatives.sources.registry import EndpointSpec, ProviderSpec
from app.services.network.http_client_factory import client_for_source


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class CircuitState:
    consecutive_failures: int = 0
    open_until: datetime | None = None
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    latency_ms: float | None = None

    def is_open(self) -> bool:
        return self.open_until is not None and self.open_until > utc_now()


@dataclass
class _ProviderPool:
    client: httpx.AsyncClient
    slots: asyncio.Semaphore
    users: int = 0


@dataclass
class SourceHttpClient:
    timeout_seconds: float = 8
    provider_concurrency: int = 2
    failure_threshold: int = 3
    circuit_seconds: int = 300
    states: dict[str, CircuitState] = field(default_factory=dict)
    _pools: dict[tuple[asyncio.AbstractEventLoop, str], _ProviderPool] = field(
        default_factory=dict, init=False, repr=False
    )
    backoff: SourceBackoff = field(default_factory=SourceBackoff)

    def state(self, provider: str) -> CircuitState:
        return self.states.setdefault(provider, CircuitState())

    @cached_property
    def _tls_context(self) -> ssl.SSLContext:
        # Loading the CA bundle for every proxy transport serializes the first
        # burst on Windows. Keep HTTPX's verified defaults and explicit routing.
        return httpx.create_ssl_context(verify=True, trust_env=False)

    @asynccontextmanager
    async def _request_slot(self, provider: str) -> AsyncIterator[httpx.AsyncClient]:
        # Count queued requests too. Even with concurrency=1 the next endpoint
        # can reuse the HTTPS tunnel, without sharing a session across providers.
        key = (asyncio.get_running_loop(), provider)
        pool = self._pools.get(key)
        if pool is None:
            slots = asyncio.Semaphore(self.provider_concurrency)
            client = client_for_source(
                provider,
                verify=self._tls_context,
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={"User-Agent": "Crypto-Investing-System/1.0"},
            )
            pool = self._pools[key] = _ProviderPool(client, slots)
        pool.users += 1
        try:
            async with pool.slots:
                yield pool.client
        finally:
            pool.users -= 1
            if pool.users == 0:
                # Detach before yielding to close, so a new burst gets a fresh
                # client and re-evaluates the current source routing policy.
                del self._pools[key]
                await pool.client.aclose()

    async def request(
        self,
        provider: ProviderSpec,
        endpoint: EndpointSpec,
        *,
        force: bool = False,
        decimal_json: bool = False,
        payload_validator=None,
        invalid_payload_reason: str = "provider_response_unavailable",
    ) -> tuple[Any, float, int]:
        state = self.state(provider.key)
        self.backoff.check(provider.key, endpoint.name)
        if state.is_open():
            raise RuntimeError(f"{provider.key} circuit open")
        started = perf_counter()
        last_error: Exception | None = None
        async with self._request_slot(provider.key) as client:
            self.backoff.check(provider.key, endpoint.name)
            if state.is_open():
                raise RuntimeError(f"{provider.key} circuit open")
            recovering = self.backoff.begin_recovery(provider.key, endpoint.name)
            try:
                for attempt in range(2):
                    self.backoff.check(provider.key, endpoint.name)
                    if state.is_open():
                        raise RuntimeError(f"{provider.key} circuit open")
                    state.last_attempt_at = utc_now()
                    try:
                        response = await client.request(
                            endpoint.method,
                            f"{provider.base_url}{endpoint.path}",
                            params=endpoint.params,
                            json=endpoint.json_body,
                        )
                        try:
                            payload = (
                                response.json(parse_float=Decimal)
                                if decimal_json
                                else response.json()
                            )
                        except ValueError:
                            payload = None
                        restriction = self.backoff.response(
                            provider.key, endpoint.name, response, payload
                        )
                        if restriction:
                            state.last_error = restriction.reason
                            raise SourceDeferred(
                                f"{restriction.reason}; retry_at={restriction.until.isoformat()}"
                            )
                        response.raise_for_status()
                        if payload is None:
                            self.backoff.failed(provider.key, endpoint.name, "invalid_json")
                            self.record_failure(provider.key, "invalid_json")
                            raise RuntimeError("provider_json_invalid")
                        if payload_validator is not None and not payload_validator(payload):
                            self.backoff.failed(provider.key, endpoint.name, invalid_payload_reason)
                            self.record_failure(provider.key, invalid_payload_reason)
                            raise RuntimeError(invalid_payload_reason)
                        latency = (perf_counter() - started) * 1000
                        self.backoff.succeeded(provider.key, endpoint.name)
                        self.record_success(provider.key, latency)
                        return payload, latency, response.status_code
                    except httpx.HTTPError as exc:
                        last_error = exc
                        status_code = (
                            exc.response.status_code
                            if isinstance(exc, httpx.HTTPStatusError)
                            else None
                        )
                        if (
                            status_code is not None
                            and 400 <= status_code < 500
                            and status_code != 408
                        ):
                            message = f"permanent HTTP {status_code}: {exc}"
                            self.backoff.failed(provider.key, endpoint.name, f"HTTP_{status_code}")
                            self.record_failure(provider.key, message)
                            raise RuntimeError(message) from exc
                        if attempt == 1:
                            break
                        await asyncio.sleep(1)
            finally:
                self.backoff.end_recovery(recovering)
        kind = type(last_error).__name__ if last_error is not None else "RequestError"
        message = f"{provider.key}/{endpoint.name}: {kind}"
        if last_error is not None and str(last_error):
            message += f": {last_error}"
        self.backoff.failed(provider.key, endpoint.name, f"request_failed_{kind}")
        self.record_failure(provider.key, message)
        raise RuntimeError(message) from last_error

    def record_success(self, provider: str, latency_ms: float | None = None) -> None:
        state = self.state(provider)
        state.consecutive_failures = 0
        state.open_until = None
        state.last_attempt_at = utc_now()
        state.last_success_at = state.last_attempt_at
        state.last_error = None
        state.latency_ms = latency_ms

    def record_failure(self, provider: str, error: str) -> None:
        state = self.state(provider)
        state.last_attempt_at = utc_now()
        state.last_error = error
        state.consecutive_failures += 1
        if state.consecutive_failures >= self.failure_threshold:
            state.open_until = utc_now() + timedelta(seconds=self.circuit_seconds)
