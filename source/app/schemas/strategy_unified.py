from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.refresh import RefreshReceipt


class StrategyUnifiedRead(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument_id: str
    generated_at: datetime | str | None = None
    status: str = "ready"
    refresh_state: str | None = None
    refresh_limitations: list[str] = Field(default_factory=list)
    cache_state: str | None = Field(
        default=None,
        description=(
            "Read-path freshness of the served snapshot: 'fresh' | 'stale' | "
            "'missing'. Only the cached read branch sets it — a forced rebuild "
            "returns none. The detail drawer uses it to distinguish 'the "
            "snapshot is still being built' from 'the snapshot is fresh but the "
            "live price has left the plan behind'."
        ),
    )
    snapshot_key: str | None = None
    payload_hash: str | None = None
    unified_state: dict[str, Any] = Field(default_factory=dict)
    horizon_views: dict[str, Any] = Field(default_factory=dict)
    horizon_governance: dict[str, Any] = Field(default_factory=dict)
    market_operation: dict[str, Any] = Field(default_factory=dict)
    timeframe_stack: list[dict[str, Any]] = Field(default_factory=list)
    trade_plans: list[dict[str, Any]] = Field(default_factory=list)
    risk_alerts: list[dict[str, Any]] = Field(default_factory=list)
    monitoring_focus: list[dict[str, Any]] = Field(default_factory=list)
    event_watch: list[dict[str, Any]] = Field(default_factory=list)
    evidence_trace: list[dict[str, Any]] = Field(default_factory=list)
    narrative: dict[str, Any] = Field(default_factory=dict)
    degraded: bool = Field(
        default=False,
        description="True if at least one component failed during build.",
    )
    degraded_components: list[str] = Field(
        default_factory=list,
        description="List of component names that failed (e.g., 'macro_regime', 'cross_horizon').",
    )
    prewarm_status: str = Field(
        default="idle",
        description="Background prewarm state: 'idle' | 'enqueued' | 'running' | 'ready'.",
    )
    refresh_job: RefreshReceipt | None = Field(
        default=None,
        description=(
            "2026-10-11 (E9, AGENTS §九.2): targeted rebuild-job receipt attached by "
            "the cold / stale / forced read branches. Poll GET /refresh-jobs/{job_id} "
            "with it, then re-read this endpoint with bypassCache and verify the "
            "snapshot identity once the job reports success. Absent on fresh reads. "
            "Repeated cold/forced requests for the same instrument return the same "
            "active job (stable dedupe key)."
        ),
    )
    market_decision_snapshot: dict[str, Any] = Field(default_factory=dict)
    price_as_of: datetime | str | None = None
    price_source: str = ""
    strategy_as_of: datetime | str | None = None
    active_model_version: str = "legacy-cross-horizon-v2"
    candidate_model_version: str = "auditable-rules-v3-shadow"
    shadow_evaluation: dict[str, Any] = Field(default_factory=dict)
    cross_validation: dict[str, Any] = Field(default_factory=dict)
    signal_coverage: list[dict[str, Any]] = Field(default_factory=list)
    recompute_status: str = "complete"
    trade_decision: dict[str, Any] = Field(default_factory=dict)
    opportunity_decisions: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="Independent 1w, 1d and 4h trade decisions with next-lower-period execution.",
    )
