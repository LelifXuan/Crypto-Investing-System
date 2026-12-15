"""Short-lived HTTP connection reuse for one owner of OKX public reads."""

import asyncio
from contextlib import asynccontextmanager

import httpx

from app.integrations.okx_research import OKXResearchClient, OKXResearchRateLimit
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_verify


class OKXPublicConnections:
    """Keep at most one idle connection per reader under a single rate limit."""

    def __init__(self, *, max_idle: int = 1) -> None:
        self._idle: list[tuple[object, httpx.AsyncClient]] = []
        self._max_idle = max_idle
        self.closed = False
        self.rate_limit = OKXResearchRateLimit()

    async def aclose(self) -> None:
        self.closed = True
        idle, self._idle = self._idle, []
        if idle:
            await asyncio.gather(*(client.aclose() for _, client in idle))

    @asynccontextmanager
    async def reader(self, *, chart_history: bool = False):
        verify = await market_tls_verify()
        if self.closed:
            raise RuntimeError("okx_connection_owner_closed")
        # The factory replaces its immutable-in-use proxy detection result on
        # refresh. Never use a connection from a previous routing decision.
        # Take the first connection returned by the last pair. A slow socket
        # must not be permanently assigned to the selected chart.
        idle = None
        state = http_client_factory.get_proxy_state()
        while self._idle:
            candidate = self._idle.pop(0)
            if candidate[0] is state:
                idle = candidate
                break
            await candidate[1].aclose()
            if self.closed:
                raise RuntimeError("okx_connection_owner_closed")
            state = http_client_factory.get_proxy_state()
        transport = (
            idle[1]
            if idle
            else http_client_factory.client_for_source(
                "okx",
                timeout=20,
                verify=verify,
                limits=httpx.Limits(max_keepalive_connections=1, keepalive_expiry=15),
            )
        )
        success = False
        try:
            yield OKXResearchClient(
                client=transport, rate_limit=self.rate_limit, chart_history=chart_history
            )
            success = True
        finally:
            # Failed or cancelled reads are discarded. Routing is rechecked
            # on checkout, including for connections returned out of order.
            if success and not self.closed and len(self._idle) < self._max_idle:
                self._idle.append((state, transport))
            else:
                await transport.aclose()
