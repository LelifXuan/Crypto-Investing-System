"""Read already archived public metadata. No network, task creation or writes."""

import asyncio
from datetime import datetime, timedelta
from decimal import localcontext

from app.db.models.eventing import EventStore
from app.integrations.okx_liquidity import unique_json
from app.integrations.okx_research import BASE_URL, ResearchSourceError
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_liquidity import LiquidityMarket
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_price import ResearchSourceDocument
from app.schemas.research_strategy_contract import StrategyInstrument
from app.schemas.research_strategy_instrument import StrategyInstrumentProjection
from app.services.research_liquidity_parser import SPEC_PATH, parse_instrument, uint


async def read_strategy_instrument(publications, request, *, now):
    now = ResearchHistory.aware_utc(now)

    def unavailable(code):
        return StrategyInstrumentProjection(request=request, status="unavailable", error_code=code)

    if request.as_of > now:
        return unavailable("strategy_catalog_cutoff_not_known")
    market = LiquidityMarket(asset=request.series.asset, product=request.series.product)
    async with publications.database.session_factory() as session:
        row = await session.get(EventStore, request.source_attempt_id)
        if (
            row is None
            or row.event_type != "research.source_attempt.v1"
            or row.schema_version != 1
            or row.source
            not in {
                market.source_key("book"),
                market.source_key("trades"),
            }
        ):
            return unavailable("strategy_catalog_source_attempt_not_found")
        if _utc(row.ts_ingest) > request.as_of:
            return unavailable("strategy_catalog_source_attempt_not_known")
        payload, recorded = row.payload, _utc(row.ts_ingest)
    try:
        if payload.get("market") != market.model_dump():
            raise ValueError("scope")
        documents = [
            ResearchSourceDocument.model_validate(value) for value in payload.get("documents", ())
        ]
        matches = [
            value
            for value in documents
            if value.body_sha256 == request.catalog_document_sha256
            and value.source_url == BASE_URL + SPEC_PATH
            and value.parameters == {"instType": market.product, "instId": market.instrument}
        ]
        if len(matches) != 1:
            return unavailable("strategy_catalog_document_receipt_mismatch")
        receipt = matches[0]
        known = max(
            recorded,
            receipt.received_at,
            ResearchHistory.aware_utc(datetime.fromisoformat(payload["checked_at"])),
        )
        if known > request.as_of:
            return unavailable("strategy_catalog_document_not_known")
        # Catalog may have been fetched well before a delayed attempt was
        # recorded; freshness is measured from receipt, not the late DB write.
        if now - receipt.received_at > timedelta(seconds=request.maximum_age_seconds):
            return unavailable("strategy_catalog_stale")
        raw = await asyncio.to_thread(publications.documents.get, receipt.body_sha256)
        decoded = unique_json(raw)
        if not isinstance(decoded, dict) or decoded.get("code") != "0":
            return unavailable("strategy_catalog_provider_error")
        native = parse_instrument(market, decoded["data"])
        actual = decoded["data"][0]
        valid_until = known + timedelta(seconds=request.research_validity_seconds)
        deadlines = []
        for change in actual.get("upcChg", []):
            deadlines.append(uint(change["effTime"]))
        if actual.get("listTime") and uint(actual["listTime"]) > _epoch_ms(now):
            return unavailable("strategy_catalog_instrument_not_yet_listed")
        if actual.get("expTime"):
            deadlines.append(uint(actual["expTime"]))
        if deadlines:
            deadline = min(deadlines)
            if deadline <= _epoch_ms(now):
                return unavailable("strategy_catalog_known_change_requires_new_receipt")
            valid_until = min(
                valid_until,
                datetime(1970, 1, 1, tzinfo=now.tzinfo) + timedelta(milliseconds=deadline),
            )
        if now >= valid_until:
            return unavailable("strategy_catalog_research_window_expired")
        with localcontext() as context:
            context.prec = 416
            instrument = StrategyInstrument(
                instrument_id=market.instrument,
                product=market.product,
                base_currency=market.asset,
                contract_type="spot" if market.product == "SPOT" else "linear",
                tick_size=native.tick_size,
                lot_size=actual["lotSz"],
                minimum_quantity=actual["minSz"],
                minimum_notional="0",
                maximum_market_quantity=actual["maxMktSz"],
                maximum_market_notional=actual.get("maxMktAmt") or None,
                base_units_per_quantity=native.contract_value * native.contract_multiplier,
                max_leverage="1" if market.product == "SPOT" else actual["lever"],
                published_at=known,
                valid_until=valid_until,
                source_document=receipt.body_sha256,
                specification_basis="verified_okx_public_catalog",
            )
        return StrategyInstrumentProjection(
            request=request,
            status="available",
            instrument=instrument,
            known_at=known,
            catalog_received_at=receipt.received_at,
        )
    except ResearchSourceError as exc:
        return unavailable(str(exc))
    except (ValueError, OSError, TypeError, KeyError, OverflowError):
        return unavailable("strategy_catalog_archive_or_schema_invalid")
