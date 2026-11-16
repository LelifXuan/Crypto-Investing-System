"""Public ETH queue and verified Hyperliquid assistance-fund observations.

Only documented public reads; no browser session cookies, keys or trading API.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timezone
from decimal import Decimal

import httpx

from app.integrations.okx_research import ResearchSourceError
from app.schemas.research import EvidenceFact
from app.services.network.http_client_factory import client_for_source

UTC = timezone.utc
QUEUE_URL = "https://www.validatorqueue.com/"
HYPERLIQUID_URL = "https://api.hyperliquid.xyz/info"
FUND_ADDRESS = "0xfefefefefefefefefefefefefefefefefefefefe"
FUND_SOURCE = "https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees"
FUND_VERIFIED_AT = datetime(2026, 10, 19, tzinfo=UTC)
FUND_VALID_UNTIL = datetime(2027, 1, 17, tzinfo=UTC)
PublicResponseObserver = Callable[[str, str, str, dict, httpx.Response, datetime], Awaitable[None]]


def _revision(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _decimal(value, *, signed: bool = False) -> Decimal:
    if isinstance(value, (float, bool)):
        raise ResearchSourceError("inexact_source_value")
    try:
        result = Decimal(value)
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise ResearchSourceError("invalid_source_number") from exc
    if not result.is_finite() or (not signed and result < 0):
        raise ResearchSourceError("invalid_source_number")
    return result


def parse_validator_queue(
    html: str, *, received_at: datetime, days: int = 90
) -> list[EvidenceFact]:
    if not 1 <= days <= 1500:
        raise ValueError("queue history outside supported range")
    match = re.search(r"\bconst\s+historical_data\s*=\s*", html)
    if match is None:
        raise ResearchSourceError("staking_public_document_schema_changed")
    try:
        rows, _ = json.JSONDecoder(parse_float=Decimal).raw_decode(html[match.end() :])
        if not isinstance(rows, list) or not rows:
            raise ValueError("no observations")
        rows = sorted(rows, key=lambda row: row["date"])[-days:]
        facts = []
        for row in rows:
            day = date.fromisoformat(row["date"])
            if day >= received_at.astimezone(UTC).date():
                # The embedded historical table has completed-day observations.
                # Do not silently promote an intraday/current or future row.
                continue
            values = {"entry": _decimal(row["entry_queue"]), "exit": _decimal(row["exit_queue"])}
            facts.append(
                EvidenceFact(
                    family="staking",
                    asset="ETH",
                    metric="validator_queue_eth",
                    source="validatorqueue",
                    source_url=QUEUE_URL,
                    source_event_id=day.isoformat(),
                    revision=_revision(values),
                    event_time=datetime.combine(day, time.min, UTC),
                    available_at=received_at,
                    availability_basis="first_observed",
                    values=values,
                    unit="ETH",
                    quality="reported",
                    formula_version="validatorqueue-eth-v1",
                    metadata={
                        "source_date": day.isoformat(),
                        "timestamp_precision": "date",
                        "original_publication_time": "unknown",
                        "upstream_provider": "beaconcha.in",
                        "stages": ["entry_queue", "exit_queue"],
                        "withdrawable_and_withdrawn": "not_observed",
                        "unit_note": "publisher reports ETH directly; never multiply by 32",
                        "market_direction": "not_inferred",
                    },
                )
            )
        if not facts:
            raise ValueError("no completed-date observations")
        return facts
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise ResearchSourceError("staking_public_document_invalid") from exc


def _fund_valid(at: datetime) -> None:
    if at.tzinfo is None or not FUND_VERIFIED_AT <= at < FUND_VALID_UNTIL:
        raise ResearchSourceError("assistance_address_verification_expired")


def _hype_market(meta: dict) -> tuple[int, dict[str, str]]:
    if not isinstance(meta, dict) or not isinstance(meta.get("tokens"), list):
        raise ResearchSourceError("native_hype_metadata_invalid")
    tokens = meta.get("tokens", [])
    if any(not isinstance(row, dict) for row in tokens):
        raise ResearchSourceError("native_hype_metadata_invalid")
    # Names alone are not globally unique; the official native HYPE token ID
    # is cross-checked against the published metadata every retrieval.
    matches = [
        row
        for row in tokens
        if row.get("name") == "HYPE" and row.get("tokenId") == "0x0d01dc56dcaaca66ad901c959b4011ec"
    ]
    if len(matches) != 1:
        raise ResearchSourceError("native_hype_token_identity_unavailable")
    index = matches[0]["index"]
    token_map = {row["index"]: row["name"] for row in tokens}
    markets = {}
    for row in meta.get("universe", []):
        pair = row.get("tokens", [])
        if len(pair) == 2 and pair[0] == index and pair[1] in token_map:
            markets[row["name"]] = token_map[pair[1]]
    return index, markets


def parse_assistance_balance(meta: dict, state: dict, *, received_at: datetime) -> EvidenceFact:
    _fund_valid(received_at)
    index, _ = _hype_market(meta)
    if not isinstance(state, dict) or not isinstance(state.get("balances"), list):
        raise ResearchSourceError("assistance_balance_schema_changed")
    matches = [
        row
        for row in state.get("balances", [])
        if row.get("token") == index and row.get("coin") == "HYPE"
    ]
    if len(matches) != 1:
        raise ResearchSourceError("assistance_hype_balance_unavailable")
    amount = _decimal(matches[0]["total"])
    return EvidenceFact(
        family="supply",
        asset="HYPE",
        metric="assistance_fund_burned_stock",
        source="hyperliquid",
        source_url=HYPERLIQUID_URL,
        source_event_id=received_at.isoformat(),
        revision=_revision({"total": str(amount)}),
        event_time=received_at,
        available_at=received_at,
        availability_basis="first_observed",
        values={"stock": amount},
        unit="HYPE",
        quality="verified",
        formula_version="assistance-fund-stock-v1",
        metadata={
            "address": FUND_ADDRESS,
            "address_status": "verified",
            "address_source": FUND_SOURCE,
            "address_verified_at": FUND_VERIFIED_AT.isoformat(),
            "address_valid_until": FUND_VALID_UNTIL.isoformat(),
            "definition": "HYPE in assistance fund is burned per current official fees document",
            "aggregation": "stock_not_flow_do_not_sum_snapshots",
            "not_additive_with": "assistance_buyback_gross",
            "market_direction": "not_inferred",
        },
    )


def parse_assistance_fills(meta: dict, rows: list, *, received_at: datetime) -> list[EvidenceFact]:
    _fund_valid(received_at)
    _, markets = _hype_market(meta)
    if not isinstance(rows, list) or len(rows) >= 2000:
        # A capped response is incomplete. No extrapolation, fake zero or
        # pagination increment that might skip fills sharing a millisecond.
        raise ResearchSourceError("assistance_fill_window_capped_or_invalid")
    facts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ResearchSourceError("assistance_fill_schema_changed")
        if row.get("coin") not in markets or row.get("side") != "B":
            continue
        size, price = _decimal(row["sz"]), _decimal(row["px"])
        event_time = datetime.fromtimestamp(int(row["time"]) / 1000, tz=UTC)
        if event_time > received_at:
            raise ResearchSourceError("assistance_future_fill")
        tid = str(row["tid"])
        fact = EvidenceFact(
            family="supply",
            asset="HYPE",
            metric="assistance_buyback_gross",
            source="hyperliquid",
            source_url=HYPERLIQUID_URL,
            source_event_id=tid,
            revision=_revision(row),
            event_time=event_time,
            available_at=received_at,
            availability_basis="first_observed",
            values={"gross_quantity": size},
            unit="HYPE",
            quality="verified",
            formula_version="assistance-spot-fill-v1",
            metadata={
                "address": FUND_ADDRESS,
                "address_status": "verified",
                "address_source": FUND_SOURCE,
                "address_verified_at": FUND_VERIFIED_AT.isoformat(),
                "address_valid_until": FUND_VALID_UNTIL.isoformat(),
                "pair": row["coin"],
                "quote_currency": markets[row["coin"]],
                "price": str(price),
                "fee": str(_decimal(row["fee"], signed=True)),
                "fee_currency": row["feeToken"],
                "transaction_hash": row["hash"],
                "trade_id": tid,
                "history_limit": "provider_keeps_latest_10000_fills",
                "aggregation": "gross_executed_buys_not_net_supply_or_price_forecast",
            },
        )
        if tid in facts and facts[tid] != fact:
            raise ResearchSourceError("assistance_conflicting_fill")
        facts[tid] = fact
    return list(facts.values())


class ResearchPublicClient:
    def __init__(self, client: httpx.AsyncClient | None = None, *, clock=None):
        self._client = client
        self._clock = clock or (lambda: datetime.now(UTC))

    async def _request(
        self,
        source: str,
        method: str,
        url: str,
        *,
        observer: PublicResponseObserver | None = None,
        **kwargs,
    ) -> httpx.Response:
        try:
            if self._client is not None:
                response = await self._client.request(method, url, **kwargs)
            else:
                async with client_for_source(source, timeout=20, trust_env=False) as client:
                    response = await client.request(method, url, **kwargs)
            received_at = self._clock()
            response.extensions["research_received_at"] = received_at
            # Observe even HTTP failures before parsing/raising. Only public
            # payload parameters and response bodies are retained, never headers.
            if observer and response.content:
                await observer(source, method, url, kwargs.get("json", {}), response, received_at)
            response.raise_for_status()
            if response.status_code != 200:
                raise ResearchSourceError(f"{source}_unexpected_http_status")
            return response
        except httpx.HTTPError as exc:
            raise ResearchSourceError(f"{source}_unavailable:{type(exc).__name__}") from exc

    async def staking_queue(
        self, *, days: int = 90, observer: PublicResponseObserver | None = None
    ) -> list[EvidenceFact]:
        response = await self._request("validatorqueue", "GET", QUEUE_URL, observer=observer)
        return parse_validator_queue(
            response.text, received_at=response.extensions["research_received_at"], days=days
        )

    async def assistance_fund(
        self, *, start_ms: int, end_ms: int, observer: PublicResponseObserver | None = None
    ) -> list[EvidenceFact]:
        if end_ms < start_ms or end_ms - start_ms > 86400000:
            raise ValueError("buyback query must be a bounded <=24h window")
        _fund_valid(self._clock())

        async def info(payload):
            response = await self._request(
                "hyperliquid", "POST", HYPERLIQUID_URL, json=payload, observer=observer
            )
            return json.loads(response.text, parse_float=Decimal), response.extensions[
                "research_received_at"
            ]

        meta, meta_at = await info({"type": "spotMeta"})
        state, state_at = await info({"type": "spotClearinghouseState", "user": FUND_ADDRESS})
        rows, fills_at = await info(
            {
                "type": "userFillsByTime",
                "user": FUND_ADDRESS,
                "startTime": start_ms,
                "endTime": end_ms,
                "aggregateByTime": False,
            }
        )
        return [
            parse_assistance_balance(meta, state, received_at=max(meta_at, state_at)),
            *parse_assistance_fills(meta, rows, received_at=max(meta_at, fills_at)),
        ]
