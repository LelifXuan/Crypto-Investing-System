"""Original OKX contract quantities and their independently timed BTC projection."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class OptionQuantity(BaseModel):
    contract_version: str
    currency: str = "BTC"
    open_interest_contracts: Decimal | None = None
    open_interest_coin: Decimal | None = None
    open_interest_at: datetime | None = None
    open_interest_received_at: datetime | None = None
    open_interest_source: str | None = None
    volume_contracts: Decimal | None = None
    volume_coin: Decimal | None = None
    volume_at: datetime | None = None
    volume_received_at: datetime | None = None
    volume_source: str | None = None
    contract_value: Decimal | None = None
    contract_multiplier: Decimal | None = None
    contract_value_currency: str | None = None
    metadata_at: datetime | None = None
