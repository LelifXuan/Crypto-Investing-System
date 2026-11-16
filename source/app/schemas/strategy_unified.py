from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.refresh import RefreshReceipt


class ShadowValidationMetrics(BaseModel):
    evaluated_decisions: int
    direction_hit_rate: float | None
    brier_score: float | None = Field(
        description="Unavailable: the recorded evidence-quality score is not a probability."
    )
    net_expected_return: float | None = Field(
        description="Historical mean of fixed-cost simulated returns, not an expected live profit."
    )
    max_drawdown: float | None = Field(
        description="Unavailable: overlapping observations do not define a single equity path."
    )
    reversal_count: int


class ShadowValidationRead(BaseModel):
    contract_version: str
    outcome_version: str
    instrument_id: str
    generated_at: datetime
    status: str
    cutover_mode: str
    coverage_days: float = Field(description="Observed active-decision span; not complete history.")
    active_span_days: float
    shadow_span_days: float
    excluded_shadow_decisions: int
    paired_sample_count: int
    safety_gate_pass_rate: float | None
    calibration_status: str
    history_coverage_status: str
    metrics: dict[str, ShadowValidationMetrics]
    gates: dict[str, bool]
    update: dict[str, int] | None


class StrategyUnifiedRead(BaseModel):
    model_config = ConfigDict(extra="allow")

    instrument_id: str
    generated_at: datetime | str | None = None
    status: str = "ready"
    refresh_state: str | None = None
    system_availability: str | None = Field(
        default=None,
        description="Availability of an unpublished strategy; it is not a market-risk conclusion.",
    )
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
    rule_version_state: str | None = Field(
        default=None,
        description=(
            "Historical snapshots are retained for review and never grant execution permission."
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
    historical_trade_plans: list[dict[str, Any]] = Field(
        default_factory=list, description="Original plans under a prior rule, for review only."
    )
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
    price_freshness: str | None = Field(
        default=None, description="Freshness of the execution-time market price."
    )
    price_valid_until: datetime | str | None = Field(
        default=None, description="UTC time when the verified execution price expires."
    )
    strategy_as_of: datetime | str | None = None
    active_model_version: str = "legacy-cross-horizon-v4-real-momentum"
    candidate_model_version: str = "auditable-rules-v3-shadow"
    shadow_evaluation: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Candidate-only evaluation; never grants active execution permission. "
            "A read copy with an unverified Put/Call OI contribution withdraws "
            "contaminated shadow aggregates, sets status=input_unverified and "
            "input_projection_contract=shadow-pcr-proof.v1, and preserves active "
            "decisions, source snapshot identity, UTC and stored historical facts. "
            "Unversioned legacy validation is withdrawn on the read copy; "
            "strategy-shadow-validation-v2 separates model cohorts and does not "
            "interpret evidence quality as a calibrated probability."
        ),
    )
    cross_validation: dict[str, Any] = Field(default_factory=dict)
    signal_coverage: list[dict[str, Any]] = Field(default_factory=list)
    recompute_status: str = "complete"
    trade_decision: dict[str, Any] = Field(default_factory=dict)
    opportunity_decisions: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Independent 1w, 1d and 4h decisions with next-lower-period execution. "
            "For historical rules, historical_plan preserves the original plan for review; "
            "the outer decision remains non-executable until a new snapshot is published."
        ),
    )
