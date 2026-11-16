"""Small, bounded finalized-state retrieval; no execution RPC or trading calls."""

import asyncio
import inspect
import threading
import time
from datetime import datetime, timezone

import httpx

from app.integrations.eth_staking_parser import BASE, anchor, decode, state_facts
from app.services.network.http_client_factory import client_for_source


class StakingSourceError(ValueError):
    pass


class StakingRate:
    def __init__(self, interval=1):
        self.interval, self.next = max(0, interval), 0
        self.lock = threading.Lock()

    async def wait(self):
        with self.lock:
            now = time.monotonic()
            allowed = max(now, self.next)
            self.next = allowed + self.interval
        await asyncio.sleep(max(0, allowed - now))


RATE = StakingRate()


class ETHStakingClient:
    def __init__(self, *, clock=None, observer=None, factory=None, rate=None, deadline=60):
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.observer = observer
        self.factory = factory or (
            lambda: client_for_source(
                "publicnode", timeout=15, trust_env=False, follow_redirects=False
            )
        )
        self.rate, self.deadline = rate or RATE, deadline
        self.observed_at = None

    async def fetch(self):
        total = 0

        async def get(client, path, parameters=None):
            nonlocal total
            parameters = parameters or {}
            url = BASE + path
            for attempt in range(3):
                await self.rate.wait()
                try:
                    async with client.stream(
                        "GET", url, params=parameters, headers={"Accept": "application/json"}
                    ) as response:
                        raw, truncated = bytearray(), False
                        async for chunk in response.aiter_bytes():
                            room = 4 * 1024 * 1024 - len(raw)
                            raw.extend(chunk[:room])
                            if len(chunk) > room:
                                truncated = True
                                break
                        status, retry = (
                            response.status_code,
                            response.headers.get("retry-after", ""),
                        )
                except httpx.HTTPError as exc:
                    raise StakingSourceError("eth_staking_network_unavailable") from exc
                total += len(raw)
                if self.observer:
                    result = self.observer(
                        url, parameters, bytes(raw), status, self.clock(), truncated
                    )
                    if inspect.isawaitable(result):
                        await result
                if truncated or total > 12 * 1024 * 1024:
                    raise StakingSourceError("eth_staking_response_size_exceeded")
                if status == 200:
                    return decode(bytes(raw))
                if status in {429, 500, 502, 503, 504} and attempt < 2:
                    await asyncio.sleep(min(int(retry), 10) if retry.isdigit() else attempt + 1)
                    continue
                raise StakingSourceError("eth_staking_http_" + str(status))
            raise StakingSourceError("eth_staking_retries_exhausted")

        try:
            async with asyncio.timeout(self.deadline):
                async with self.factory() as client:
                    genesis = await get(client, "/eth/v1/beacon/genesis")
                    header = await get(client, "/eth/v1/beacon/headers/finalized")
                    point = anchor(genesis, header, received_at=self.clock())
                    path = "/eth/v1/beacon/states/" + point.state_root
                    pending = await get(client, path + "/pending_partial_withdrawals")
                    validators = await get(
                        client, path + "/validators", {"status": "withdrawal_possible"}
                    )
                    self.observed_at = self.clock()
                    return state_facts(
                        genesis, header, pending, validators, received_at=self.observed_at
                    )
        except TimeoutError as exc:
            raise StakingSourceError("eth_staking_deadline_exceeded") from exc
