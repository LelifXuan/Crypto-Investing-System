"""Closed-window collector: public finalized headers + root-checked indexer rows."""

import asyncio
import inspect
import math
from datetime import datetime, timezone

import httpx

from app.integrations.eth_staking_parser import BASE, GENESIS_TIME, anchor, decode
from app.integrations.eth_staking_public import StakingRate
from app.integrations.eth_withdrawal_commitments import (
    EMPTY_TRIE,
    header_hash,
    indexed_row,
    integer,
    native_rows,
    withdrawal_root,
)
from app.services.network.http_client_factory import client_for_source

RPC = "https://ethereum-rpc.publicnode.com"
INDEXER = "https://eth.blockscout.com/api/v2/withdrawals"


class WithdrawalSourceError(ValueError):
    pass


class ETHWithdrawalClient:
    def __init__(
        self,
        *,
        factory=None,
        observer=None,
        clock=None,
        deadline=600,
        rpc_rate=None,
        index_rate=None,
        sleep=asyncio.sleep,
        progress=None,
    ):
        self.factory = factory or (
            lambda: client_for_source(
                "eth_withdrawals", timeout=20, trust_env=False, follow_redirects=False
            )
        )
        self.observer, self.sleep, self.progress = observer, sleep, progress
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.deadline = deadline
        self.rpc_rate = rpc_rate or StakingRate(1)
        self.index_rate = index_rate or StakingRate(0.5)
        self.calls = self.bytes = self.rpc_items = 0
        self.observed_at = None

    async def _read(self, client, url, *, parameters=None, request=None):
        for retry in range(3):
            await (self.index_rate if url == INDEXER else self.rpc_rate).wait()
            self.calls += 1
            if self.calls > 600:
                raise WithdrawalSourceError("compact_http_budget_exceeded")
            method = "POST" if request else "GET"
            limit = 4 * 1024**2 if url.startswith(BASE) else 1024**2
            raw, truncated, status = bytearray(), False, None
            stream_failed = False
            try:
                async with client.stream(
                    method,
                    url,
                    params=parameters,
                    json=request,
                    headers={"Accept": "application/json"},
                ) as response:
                    status = response.status_code
                    async for chunk in response.aiter_bytes():
                        room = limit - len(raw)
                        raw.extend(chunk[:room])
                        if len(chunk) > room:
                            truncated = True
                            break
                    status = response.status_code
                    delay = response.headers.get("retry-after", "")
            except httpx.HTTPError as e:
                if status is None:
                    raise WithdrawalSourceError("compact_network_unavailable") from e
                truncated, stream_failed = True, True
            self.bytes += len(raw)
            packet = {
                "method": method,
                "url": url,
                "parameters": parameters or {},
                "request": request,
                "received_at": self.clock().isoformat(),
                "status_code": status,
                "truncated": truncated,
            }
            if self.observer:
                observed = self.observer(packet, bytes(raw))
                if inspect.isawaitable(observed):
                    await observed
            if stream_failed:
                raise WithdrawalSourceError("compact_network_incomplete_response")
            if truncated or self.bytes > 32 * 1024**2:
                raise WithdrawalSourceError("compact_bytes_budget_exceeded")
            if status == 200:
                return decode(bytes(raw))
            if status in {429, 500, 502, 503, 504} and retry < 2:
                await self.sleep(min(int(delay), 10) if delay.isdigit() else retry + 1)
            else:
                raise WithdrawalSourceError("compact_http_" + str(status))
        raise WithdrawalSourceError("compact_retries_exhausted")

    async def _rpc(self, client, requests):
        if not 1 <= len(requests) <= 20:
            raise WithdrawalSourceError("compact_rpc_batch_invalid")
        ids = [r["id"] for r in requests]
        if len(set(ids)) != len(ids) or any(type(i) is not int for i in ids):
            raise WithdrawalSourceError("compact_rpc_ids_invalid")
        for request in requests:
            method, params = request["method"], request["params"]
            if request["jsonrpc"] != "2.0":
                raise WithdrawalSourceError("compact_rpc_version_invalid")
            if method == "eth_chainId":
                if params != [] or request["id"] != 1:
                    raise WithdrawalSourceError("compact_rpc_params_invalid")
            elif method in {"eth_getHeaderByNumber", "eth_getBlockByNumber"}:
                if len(params) != (1 if method == "eth_getHeaderByNumber" else 2):
                    raise WithdrawalSourceError("compact_rpc_params_invalid")
                integer(params[0], hexadecimal=True)
                if method == "eth_getBlockByNumber" and params[1] is not False:
                    raise WithdrawalSourceError("compact_rpc_params_invalid")
            else:
                raise WithdrawalSourceError("compact_rpc_method_not_readonly")
        self.rpc_items += len(requests)
        if self.rpc_items > 3000:
            raise WithdrawalSourceError("compact_rpc_items_budget_exceeded")
        rows = await self._read(client, RPC, request=requests)
        if not isinstance(rows, list) or len(rows) != len(requests):
            raise WithdrawalSourceError("compact_rpc_response_invalid")
        received = [r.get("id") for r in rows if isinstance(r, dict)]
        if (
            any(type(i) is not int for i in received)
            or len(received) != len(ids)
            or len(set(received)) != len(received)
            or set(received) != set(ids)
        ):
            raise WithdrawalSourceError("compact_rpc_response_ids_invalid")
        if any(r.get("jsonrpc") != "2.0" or "error" in r or r.get("result") is None for r in rows):
            raise WithdrawalSourceError("compact_rpc_business_error")
        return {r["id"]: r["result"] for r in rows}

    async def fetch(self):
        try:
            return await self._fetch()
        except TimeoutError as e:
            raise WithdrawalSourceError("compact_deadline_exceeded") from e
        except (ValueError, TypeError, KeyError, AttributeError, OSError, ExceptionGroup) as e:
            cause = e
            while isinstance(cause, ExceptionGroup):
                cause = cause.exceptions[0]
            code = str(cause)
            if not code.startswith(
                ("compact_", "withdrawal_", "execution_header_", "research_archive_")
            ):
                code = "compact_source_schema_invalid"
            raise WithdrawalSourceError(code) from e

    async def _fetch(self):
        async with asyncio.timeout(self.deadline):
            async with self.factory() as client:
                genesis = await self._read(client, BASE + "/eth/v1/beacon/genesis")
                header = await self._read(client, BASE + "/eth/v1/beacon/headers/finalized")
                point = anchor(genesis, header, received_at=self.clock())
                body = await self._read(client, BASE + "/eth/v2/beacon/blocks/" + point.root)
                if (
                    body.get("finalized") is not True
                    or body.get("execution_optimistic") is not False
                    or body.get("version") not in {"fulu", "electra"}
                ):
                    raise WithdrawalSourceError("compact_beacon_block_not_finalized")
                message = body["data"]["message"]
                if (
                    any(
                        message[k] != header["data"]["header"]["message"][k]
                        for k in ["slot", "proposer_index", "parent_root", "state_root"]
                    )
                    or body["data"]["signature"] != header["data"]["header"]["signature"]
                ):
                    raise WithdrawalSourceError("compact_beacon_block_identity_invalid")
                payload = message["body"]["execution_payload"]
                number, stamp = (
                    integer(payload["block_number"]),
                    integer(payload["timestamp"]),
                )
                if stamp != GENESIS_TIME + point.slot * 12 or number < 2400:
                    raise WithdrawalSourceError("compact_beacon_clock_invalid")
                end, start = stamp // 14400 * 14400, stamp // 14400 * 14400 - 14400
                chain = await self._rpc(
                    client,
                    [
                        {
                            "jsonrpc": "2.0",
                            # PublicNode drops negative batch IDs with HTTP 200/null.
                            "id": 1,
                            "method": "eth_chainId",
                            "params": [],
                        }
                    ],
                )
                if chain[1] != "0x1":
                    raise WithdrawalSourceError("compact_rpc_wrong_chain")
                headers = {}

                async def get(numbers):
                    wanted = [n for n in dict.fromkeys(numbers) if n not in headers]
                    if not wanted:
                        return
                    rows = await self._rpc(
                        client,
                        [
                            {
                                "jsonrpc": "2.0",
                                "id": n,
                                "method": "eth_getHeaderByNumber",
                                "params": [hex(n)],
                            }
                            for n in wanted
                        ],
                    )
                    for n, row in rows.items():
                        if integer(row["number"], hexadecimal=True) != n:
                            raise WithdrawalSourceError("compact_header_number_mismatch")
                        header_hash(row)
                        headers[n] = row

                await get([number - 2400, number])
                if (
                    headers[number]["hash"] != payload["block_hash"]
                    or integer(headers[number - 2400]["timestamp"], hexadecimal=True) >= start
                ):
                    raise WithdrawalSourceError("compact_anchor_or_low_bound_invalid")
                bounds = [[number - 2400, number, t] for t in [start, end]]
                while any(hi - lo > 1 for lo, hi, _ in bounds):
                    await get([(lo + hi) // 2 for lo, hi, _ in bounds if hi - lo > 1])
                    for b in bounds:
                        lo, hi, threshold = b
                        if hi - lo > 1:
                            mid = (lo + hi) // 2
                            b[
                                1
                                if integer(headers[mid]["timestamp"], hexadecimal=True) >= threshold
                                else 0
                            ] = mid
                first, after = bounds[0][1], bounds[1][1]
                if not 0 <= after - first <= 1200 or number - first > 2400:
                    raise WithdrawalSourceError("compact_window_block_bound_invalid")
                missing = [n for n in range(first - 1, number + 1) if n not in headers]
                for offset in range(0, len(missing), 20):
                    await get(missing[offset : offset + 20])
                    if self.progress:
                        self.progress(
                            "execution_headers",
                            10 + 40 * min(offset + 20, len(missing)) // max(len(missing), 1),
                        )
                for n in range(first - 1, number + 1):
                    h = headers[n]
                    t = integer(h["timestamp"], hexadecimal=True)
                    if (t - GENESIS_TIME) % 12 or (
                        n > first - 1
                        and (
                            h["parentHash"] != headers[n - 1]["hash"]
                            or t <= integer(headers[n - 1]["timestamp"], hexadecimal=True)
                        )
                    ):
                        raise WithdrawalSourceError("compact_header_parent_or_time_gap")
                    if (
                        (n < first and t >= start)
                        or (first <= n < after and not start <= t < end)
                        or (n >= after and t < end)
                    ):
                        raise WithdrawalSourceError("compact_window_time_boundary_invalid")
                nonempty = [
                    n for n in range(first, after) if headers[n]["withdrawalsRoot"] != EMPTY_TRIE
                ]
                rows = []
                if nonempty:
                    endpoints = list(dict.fromkeys([nonempty[0], nonempty[-1]]))
                    blocks = await self._rpc(
                        client,
                        [
                            {
                                "jsonrpc": "2.0",
                                "id": n,
                                "method": "eth_getBlockByNumber",
                                "params": [hex(n), False],
                            }
                            for n in endpoints
                        ],
                    )
                    for n, block in blocks.items():
                        header_hash(block)
                        if (
                            block["hash"] != headers[n]["hash"]
                            or withdrawal_root(native_rows(block)) != headers[n]["withdrawalsRoot"]
                        ):
                            raise WithdrawalSourceError("compact_endpoint_withdrawals_mismatch")
                    lower = native_rows(blocks[endpoints[0]])[0]["index"]
                    upper = native_rows(blocks[endpoints[-1]])[-1]["index"]
                    if not 1 <= upper - lower + 1 <= (after - first) * 16:
                        raise WithdrawalSourceError("compact_withdrawal_index_bounds_invalid")
                    semaphore = asyncio.Semaphore(4)
                    completed = 0

                    async def page(i):
                        nonlocal completed
                        cursor = upper + 1 - i * 50
                        async with semaphore:
                            document = await self._read(
                                client,
                                INDEXER,
                                parameters={"index": cursor, "items_count": 50},
                            )
                        items = document.get("items")
                        if not isinstance(items, list) or not 1 <= len(items) <= 50:
                            raise WithdrawalSourceError("compact_indexer_page_shape_invalid")
                        parsed = [indexed_row(item) for item in items]
                        expected_count = min(50, cursor - lower)
                        if (
                            len(parsed) < expected_count
                            or any(r["index"] != cursor - 1 - j for j, r in enumerate(parsed))
                            or document.get("next_page_params")
                            != {"index": parsed[-1]["index"], "items_count": 50}
                        ):
                            raise WithdrawalSourceError(
                                "compact_indexer_page_cursor_or_gap_invalid"
                            )
                        selected = [r for r in parsed if lower <= r["index"] <= upper]
                        if any(r["timestamp"] >= start for r in parsed if r["index"] < lower):
                            raise WithdrawalSourceError("compact_indexer_lower_boundary_mismatch")
                        completed += 1
                        if self.progress and (completed % 16 == 0 or completed == count):
                            self.progress("withdrawal_pages", 50 + 40 * completed // max(count, 1))
                        return selected

                    count = math.ceil((upper - lower + 1) / 50)
                    async with asyncio.TaskGroup() as group:
                        tasks = [group.create_task(page(i)) for i in range(count)]
                    results = [task.result() for task in tasks]
                    rows = sorted(
                        [r for group in results for r in group],
                        key=lambda r: r["index"],
                    )
                    if len(rows) != upper - lower + 1 or any(
                        r["index"] != lower + i for i, r in enumerate(rows)
                    ):
                        raise WithdrawalSourceError("compact_indexer_window_gap")
                grouped = {n: [] for n in range(first, after)}
                for row in rows:
                    n = row["block_number"]
                    if n not in grouped or row["timestamp"] != integer(
                        headers[n]["timestamp"], hexadecimal=True
                    ):
                        raise WithdrawalSourceError("compact_indexer_block_or_time_mismatch")
                    grouped[n].append(
                        {k: v for k, v in row.items() if k not in {"block_number", "timestamp"}}
                    )
                for n, items in grouped.items():
                    if withdrawal_root(items) != headers[n]["withdrawalsRoot"]:
                        raise WithdrawalSourceError("compact_withdrawal_root_mismatch")
                self.observed_at = self.clock()
                anchor(genesis, header, received_at=self.observed_at)
                compact = {
                    "genesis": genesis,
                    "beacon_header": header,
                    "anchor_hash": payload["block_hash"],
                    "window_start": start,
                    "window_end": end,
                    "first_block": first,
                    "after_block": after,
                    "headers": headers,
                    "withdrawals": rows,
                }
                return compact
