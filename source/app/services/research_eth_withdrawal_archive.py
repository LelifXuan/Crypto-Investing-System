"""Grouped byte-exact HTTP originals and a network-free request-graph replay."""

import asyncio
import json
from collections import defaultdict, deque

import httpx

from app.integrations.eth_staking_public import StakingRate
from app.integrations.eth_withdrawal_packs import MAX_RAW_PACK, decode_packets, encode_packets
from app.integrations.eth_withdrawal_public import ETHWithdrawalClient
from app.schemas.research_eth_withdrawals import WithdrawalPacket


class WithdrawalCapture:
    """One bounded pending disk task; cancellation must join it before receipt publication."""

    def __init__(self, documents):
        self.documents = documents
        self.buffer, self.hashes = [], []
        self.buffer_bytes = self.received_bytes = self.packet_count = self.archived_packet_count = 0
        self.pending = None
        self.failed = False
        self.lock = asyncio.Lock()

    async def _settle(self):
        if self.pending is None:
            return
        task, count, size = self.pending
        try:
            digest = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except (ValueError, OSError):
            self.failed, self.pending = True, None
            self.buffer.clear()
            self.buffer_bytes = 0
            raise
        if digest in self.hashes:
            raise ValueError("eth_withdrawal_duplicate_http_pack")
        self.hashes.append(digest)
        self.archived_packet_count += count
        del self.buffer[:count]
        self.buffer_bytes -= size
        self.pending = None

    async def _flush(self):
        await self._settle()
        if self.failed or not self.buffer:
            return
        payloads = list(encode_packets(self.buffer))
        if len(payloads) != 1:
            raise ValueError("eth_withdrawal_http_pack_buffer_invalid")
        task = asyncio.create_task(asyncio.to_thread(self.documents.put, payloads[0]))
        self.pending = task, len(self.buffer), self.buffer_bytes
        await self._settle()

    async def observe(self, metadata, body):
        packet = WithdrawalPacket.model_validate(metadata).model_dump(mode="json")
        if not isinstance(body, bytes) or len(body) > 4 * 1024**2:
            raise ValueError("eth_withdrawal_response_size_invalid")
        async with self.lock:
            await self._settle()
            if self.failed:
                raise ValueError("eth_withdrawal_archive_capture_already_failed")
            if self.packet_count >= 600 or self.received_bytes + len(body) > 36 * 1024**2:
                raise ValueError("eth_withdrawal_archive_capture_budget_exceeded")
            self.packet_count += 1
            self.received_bytes += len(body)
            if self.buffer and (
                len(self.buffer) == 32 or self.buffer_bytes + len(body) > MAX_RAW_PACK
            ):
                await self._flush()
            self.buffer.append((packet, body))
            self.buffer_bytes += len(body)
            if len(self.buffer) == 32:
                await self._flush()

    async def finish(self):
        async with self.lock:
            await self._flush()


def load_packets(hashes, documents, *, checked_at, observed_at=None):
    packets, size = [], 0
    for digest in hashes:
        for metadata, raw in decode_packets(documents.get(digest)):
            packet = WithdrawalPacket.model_validate(metadata)
            if packet.received_at > checked_at or (
                observed_at and packet.received_at > observed_at
            ):
                raise ValueError("eth_withdrawal_capture_clock_invalid")
            limit = (
                4 * 1024**2
                if packet.url.startswith("https://ethereum-beacon-api.publicnode.com/")
                else 1024**2
            )
            if len(raw) > limit:
                raise ValueError("eth_withdrawal_capture_response_oversized")
            packets.append((packet, raw))
            size += len(raw)
            if len(packets) > 600 or size > 36 * 1024**2:
                raise ValueError("eth_withdrawal_capture_budget_invalid")
    return packets, size


def request_key(method, url, parameters, request):
    return (
        method,
        url.rstrip("/"),
        json.dumps({k: str(v) for k, v in parameters.items()}, sort_keys=True),
        json.dumps(request, sort_keys=True),
    )


async def reparse_withdrawals(attempt, documents):
    """Only a MockTransport can run here; every archived request must be consumed."""
    packets, size = await asyncio.to_thread(
        load_packets,
        attempt.archive_document_hashes,
        documents,
        checked_at=attempt.checked_at,
        observed_at=attempt.observed_at,
    )
    if (
        attempt.status != "ready"
        or attempt.observed_at is None
        or len(packets) != attempt.packet_count
        or size != attempt.received_bytes
        or any(p.truncated for p, _ in packets)
    ):
        raise ValueError("eth_withdrawal_complete_capture_required")
    groups = defaultdict(deque)
    for packet, raw in packets:
        body = (
            [r.model_dump(mode="json") for r in packet.request]
            if packet.request is not None
            else None
        )
        groups[request_key(packet.method, packet.url, packet.parameters, body)].append(
            (packet, raw)
        )
    retryable = {429, 500, 502, 503, 504}
    for versions in groups.values():
        if (
            len(versions) > 3
            or versions[-1][0].status_code != 200
            or any(p.status_code not in retryable for p, _ in list(versions)[:-1])
        ):
            raise ValueError("eth_withdrawal_success_retry_graph_invalid")
    clients, consumed = [], 0

    def respond(request):
        nonlocal consumed
        body = json.loads(request.content) if request.content else None
        key = request_key(
            request.method, str(request.url.copy_with(query=None)), dict(request.url.params), body
        )
        if not groups[key]:
            raise ValueError("eth_withdrawal_archived_request_missing")
        packet, raw = groups[key].popleft()
        consumed += 1
        # Replay verifies the request/data graph, not elapsed network backoff.
        return httpx.Response(packet.status_code, content=raw, headers={"Retry-After": "0"})

    def factory():
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        clients.append(client)
        return client

    async def no_wait(_):
        return None

    client = ETHWithdrawalClient(
        factory=factory,
        clock=lambda: attempt.observed_at,
        rpc_rate=StakingRate(0),
        index_rate=StakingRate(0),
        sleep=no_wait,
    )
    try:
        result = await client.fetch()
        if consumed != len(packets) or any(groups.values()):
            raise ValueError("eth_withdrawal_archived_requests_not_consumed")
        return result
    finally:
        for session in clients:
            await session.aclose()
