"""New contract, leaving every v19/v20/v21 horizon-v1 artifact unchanged."""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from app.schemas.research_horizons import ResearchHorizonReading, ResearchHorizonRow


class DynamicHorizonRow(ResearchHorizonRow):
    motionBlocked: StrictBool
    pathLabel: str = Field(max_length=100)


class DynamicHorizonReading(ResearchHorizonReading):
    version: Literal["horizon-hierarchy-v2"]
    primaryTimeframe: Literal["1w", "1d", "4h"] | None
    tacticalTimeframe: Literal["1w", "1d", "4h"] | None
    rows: tuple[DynamicHorizonRow, ...] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def ordered_roles(self):
        if [r.timeframe for r in self.rows] != ["1w", "1d", "4h"]:
            raise ValueError("dynamic_horizon_period_order_invalid")
        known = {"up", "down"}
        primary = next((i for i, r in enumerate(self.rows) if r.direction in known), None)
        tactical = next(
            (
                i
                for i, r in enumerate(self.rows)
                if primary is not None
                and i > primary
                and r.direction in known
                and r.direction != self.rows[primary].direction
            ),
            None,
        )
        if self.primaryTimeframe != (self.rows[primary].timeframe if primary is not None else None):
            raise ValueError("dynamic_horizon_primary_invalid")
        if self.tacticalTimeframe != (
            self.rows[tactical].timeframe if tactical is not None else None
        ):
            raise ValueError("dynamic_horizon_tactical_invalid")
        for i, row in enumerate(self.rows):
            role = (
                "unknown"
                if row.direction not in known
                else "primary"
                if i == primary
                else "countertrend"
                if i > primary and row.direction != self.rows[primary].direction
                else "timing"
                if i == 2
                else "aligned"
            )
            blocked = row.direction in known and row.vegas in known and row.direction != row.vegas
            if row.role != role or row.motionBlocked != blocked:
                raise ValueError("dynamic_horizon_row_role_invalid")
        return self
