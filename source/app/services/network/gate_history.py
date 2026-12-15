"""Direct Gate candle connections scoped to a single chart worker."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from app.integrations.gateio import GateIOPublicClient


@dataclass(slots=True)
class _HistoryConnections:
    idle: GateIOPublicClient | None = None
    closed: bool = False


_owner: ContextVar[_HistoryConnections | None] = ContextVar("gate_chart_connections", default=None)


@asynccontextmanager
async def gate_history_connections() -> AsyncIterator[None]:
    """Bind the queue and its foreground reader to the same worker lifetime."""
    owner = _HistoryConnections()
    token = _owner.set(owner)
    try:
        yield
    finally:
        _owner.reset(token)
        owner.closed = True
        if owner.idle is not None:
            await owner.idle.aclose()
            owner.idle = None


@asynccontextmanager
async def gate_history_reader() -> AsyncIterator[GateIOPublicClient]:
    """Lease a client, never a response. Concurrent reads do not queue for a socket."""
    owner = _owner.get()
    client = None
    if owner is not None and not owner.closed:
        # Remove before the first await so a sibling task gets its own client.
        client, owner.idle = owner.idle, None
        if client is not None and not client.reusable_direct_connection:
            await client.aclose()
            client = None
    client = client or GateIOPublicClient()
    success = False
    try:
        yield client
        success = True
    finally:
        if (
            success
            and owner is not None
            and not owner.closed
            and owner.idle is None
            and client.reusable_direct_connection
        ):
            owner.idle = client
        else:
            await client.aclose()
