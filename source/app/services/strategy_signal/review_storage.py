"""Storage for frozen, versioned observations of hypothetical signal prices."""

from copy import deepcopy

from sqlalchemy import inspect
from sqlalchemy.schema import CreateTable

from app.db.models.market import StrategySignalOutcome, StrategySignalReviewObservation
from app.services.strategy_signal.observation_evidence import OBSERVATION_VERSION


async def review_storage_available(session) -> bool:
    """Keep old databases readable when their additive migration is not installed."""
    connection = await session.connection()

    def matches(sync):
        inspector = inspect(sync)
        table = StrategySignalReviewObservation.__table__
        if not inspector.has_table(table.name):
            return False
        if sync.dialect.name == "sqlite":
            actual_sql = sync.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table.name,)
            ).scalar()
            expected_sql = str(CreateTable(table).compile(dialect=sync.dialect))

            def normalize(value):
                return " ".join(str(value or "").strip().rstrip(";").split())

            if normalize(actual_sql) != normalize(expected_sql):
                return False
            if any(index["unique"] for index in inspector.get_indexes(table.name)):
                return False
        actual = {
            column["name"]: (
                str(column["type"]).upper(),
                bool(column["nullable"]),
                bool(column["primary_key"]),
            )
            for column in inspector.get_columns(table.name)
        }
        expected = {
            column.name: (
                str(column.type.compile(dialect=sync.dialect)).upper(),
                column.nullable,
                column.primary_key,
            )
            for column in table.columns
        }
        unique = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(table.name)
        }
        identity = (
            "signal_key",
            "signal_type",
            "instrument_id",
            "timeframe",
            "signal_ts",
            "observation_version",
        )
        return actual == expected and unique == {identity}

    return await connection.run_sync(matches)


def freeze_review_observation(outcome: StrategySignalOutcome) -> StrategySignalReviewObservation:
    """Copy exact derived values; the old outcome row is never changed."""
    fields = (
        "signal_key",
        "signal_type",
        "recommendation_id",
        "instrument_id",
        "timeframe",
        "signal_ts",
        "direction",
        "entry_ref_price",
        "outcome_status",
        "bars_1",
        "bars_3",
        "bars_6",
        "bars_12",
        "bars_24",
        "return_1",
        "return_3",
        "return_6",
        "return_12",
        "return_24",
        "mfe",
        "mae",
        "stop_hit_first",
        "take_profit_hit_first",
        "payload_json",
    )
    values = {name: deepcopy(getattr(outcome, name)) for name in fields}
    return StrategySignalReviewObservation(observation_version=OBSERVATION_VERSION, **values)
