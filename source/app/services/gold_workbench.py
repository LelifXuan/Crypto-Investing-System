"""Gold Workbench decision service — policy read + decision derivation.

The gold-allocation page aggregates three independent sources into one
decision: the user's portfolio policy (``gold_policy_versions``), the
XAUT proxy market state (price / drawdown / indicators), and macro
scenarios. This module owns the policy side: it reads the latest
versioned policy and execution history, then derives the
``strategic_allocation`` / ``base_dca`` / ``dip_add`` blocks that
gold_v5.js renders.

All money amounts are Decimal end-to-end (AGENTS.md §三: no float for
money); stringified only at the payload boundary for JSON portability.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal, localcontext
from typing import Any
from uuid import uuid4

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.market import GoldExecutionEvent, GoldPolicyVersion
from app.schemas.gold_policy import GoldPolicyWriteRequest


def decimal_string(value: Decimal | None) -> str | None:
    """Stable JSON-safe Decimal serialization (no scientific notation).

    Trailing zeros are stripped so ``Numeric(38,18)`` storage (e.g. the
    ``500.000000000000000000`` a policy amount round-trips as) does not
    leak onto the page as ``500.000000000000000000 USD``. ``Decimal("0")``
    and integers keep a single ``"0"`` / plain digits; only the fraction
    padding is removed — precision itself is preserved in the row.
    """
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


class GoldPolicyRepository:
    """Read-side repository for versioned gold policy + execution events.

    Writes go through :meth:`save_policy`, which appends a new versioned
    row and never mutates history (AGENTS.md §三: append-only facts).
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def latest(self, tenant_id: str, user_id: str) -> GoldPolicyVersion | None:
        result = await self.session.execute(
            select(GoldPolicyVersion)
            .where(
                GoldPolicyVersion.tenant_id == tenant_id,
                GoldPolicyVersion.user_id == user_id,
            )
            .order_by(desc(GoldPolicyVersion.version))
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def save_policy(
        self,
        tenant_id: str,
        user_id: str,
        payload: GoldPolicyWriteRequest,
    ) -> GoldPolicyVersion:
        """Append the next versioned policy row for this tenant+user.

        The version is ``max(existing) + 1`` scoped to the tenant+user so
        two users never share a version sequence. The caller owns the
        transaction boundary (writer session); flush here so constraint
        violations surface inside the request, commit stays with the
        session owner.
        """
        current = await self.session.execute(
            select(func.max(GoldPolicyVersion.version)).where(
                GoldPolicyVersion.tenant_id == tenant_id,
                GoldPolicyVersion.user_id == user_id,
            )
        )
        version = int(current.scalar() or 0) + 1
        model = GoldPolicyVersion(
            policy_id=f"gold-policy-{uuid4()}",
            tenant_id=tenant_id,
            user_id=user_id,
            version=version,
            base_currency=payload.base_currency.strip().upper(),
            portfolio_total=Decimal(str(payload.portfolio_total)),
            gold_current_value=Decimal(str(payload.gold_current_value)),
            available_cash=(
                Decimal(str(payload.available_cash)) if payload.available_cash is not None else None
            ),
            target_min=Decimal(str(payload.target_min)),
            target_max=Decimal(str(payload.target_max)),
            base_dca_amount=Decimal(str(payload.base_dca_amount)),
            fixed_dip_add_amount=Decimal(str(payload.fixed_dip_add_amount)),
            cooldown_days=payload.cooldown_days,
            quote_max_age_seconds=payload.quote_max_age_seconds,
            confirmations_required=payload.confirmations_required,
            drawdown_threshold=Decimal(str(payload.drawdown_threshold)),
            pause_base_when_overweight=payload.pause_base_when_overweight,
        )
        self.session.add(model)
        await self.session.flush()
        return model

    async def execution_state(self, tenant_id: str, user_id: str) -> dict[str, Any]:
        """Derive ``executed_today`` / ``last_dip_add_date`` from append-only events.

        ``executed_today`` is true when a BASE_DCA_EXECUTED event exists with
        ``executed_at`` on the current UTC day; ``last_dip_add_date`` is the
        most recent DIP_ADD_EXECUTED date (cooldown is computed against it).
        """
        now = datetime.now(timezone.utc)
        utc_today = now.date()
        day_start = datetime.combine(utc_today, time.min, tzinfo=timezone.utc)
        scope = (
            GoldExecutionEvent.tenant_id == tenant_id,
            GoldExecutionEvent.user_id == user_id,
            GoldExecutionEvent.executed_at <= now,
        )
        executed_today = (
            select(GoldExecutionEvent.event_id)
            .where(
                *scope,
                GoldExecutionEvent.event_type == "BASE_DCA_EXECUTED",
                GoldExecutionEvent.executed_at >= day_start,
            )
            .exists()
        )
        last_dip = (
            select(func.max(GoldExecutionEvent.executed_at))
            .where(*scope, GoldExecutionEvent.event_type == "DIP_ADD_EXECUTED")
            .scalar_subquery()
        )
        # Query each fact by type, in one read: an arbitrary history limit can
        # hide the last dip behind later DCA events and bypass its cooldown.
        result = await self.session.execute(select(executed_today, last_dip))
        base_executed, last_dip_at = result.one()

        def as_utc(value: datetime) -> datetime:
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)

        return {
            "executed_today": bool(base_executed),
            "last_dip_add_date": as_utc(last_dip_at).date() if last_dip_at else None,
        }


def policy_dict(model: GoldPolicyVersion) -> dict[str, Any]:
    return {
        "policy_id": model.policy_id,
        "version": model.version,
        "base_currency": model.base_currency,
        "portfolio_total": decimal_string(model.portfolio_total),
        "gold_current_value": decimal_string(model.gold_current_value),
        "available_cash": decimal_string(model.available_cash),
        "target_min": decimal_string(model.target_min),
        "target_max": decimal_string(model.target_max),
        "base_dca_amount": decimal_string(model.base_dca_amount),
        "fixed_dip_add_amount": decimal_string(model.fixed_dip_add_amount),
        "cooldown_days": model.cooldown_days,
        "quote_max_age_seconds": model.quote_max_age_seconds,
        "confirmations_required": model.confirmations_required,
        "drawdown_threshold": decimal_string(model.drawdown_threshold),
        "pause_base_when_overweight": model.pause_base_when_overweight,
        "created_at": model.created_at,
    }


def build_gold_decisions(
    policy: GoldPolicyVersion,
    *,
    quote_age_seconds: int | None,
    quote_bar_current: bool = False,
    # 60 日回撤是无量纲比率（app/core/float_caliber.py 登记项）：来源
    # xaut_market_state 以 float 出口，与 policy.drawdown_threshold（Decimal）
    # 的比较按 Python 精确值语义（Decimal<float 比较可行），不引入 float 往返。
    drawdown_60d: Decimal | float | None,
    confirmations_passed: int,
    liquidity_shock: bool | None,
    executed_today: bool,
    last_dip_add_date: date | None,
) -> dict[str, Any]:
    """Derive the three workbench decision blocks from policy + market inputs.

    Allocation band: gold weight vs ``[target_min, target_max]`` →
    STRATEGIC_UNDERWEIGHT / STRATEGIC_WITHIN_RANGE / STRATEGIC_OVERWEIGHT_NO_SELL
    (overweight never triggers a sell by policy default — only pauses).

    Base DCA status precedence (first match wins):
    invalid amount → stale quote → already executed today → insufficient
    unconfirmed/insufficient cash → explicit portfolio pause → EXECUTE.

    Dip-add status precedence (first match wins):
    invalid amount → stale quote → cooldown → allocation cap → insufficient
    unconfirmed/insufficient cash → liquidity shock → drawdown not reached → confirmations not met →
    READY_FIXED_ADD.

    报价可用性（2026-11-16 时间口径修复）：「TTL 内的新鲜观测」或
    「quote_bar_current（今天/昨天 UTC 日的日线决策窗口）」任一成立即可评估。
    但两者对应的执行参考价不同：年龄在 TTL 内 → execution_price_basis =
    live_quote；仅靠决策窗口 → daily_bar_preview。XAUT 没有带可信时间戳的
    实时报价，日线不能当成实时执行价——预览口径下 action 文案必须要求
    执行前核对实时报价与费用，不得让用户误以为按实时价下单。
    """
    total = Decimal(str(policy.portfolio_total))
    current = Decimal(str(policy.gold_current_value))
    target_min = Decimal(str(policy.target_min))
    target_max = Decimal(str(policy.target_max))
    configured_base = Decimal(str(policy.base_dca_amount))
    configured_dip = Decimal(str(policy.fixed_dip_add_amount))
    available_cash = (
        Decimal(str(policy.available_cash)) if policy.available_cash is not None else None
    )
    # Numeric(38,18) inputs and their products must not be rounded at the
    # default 28-digit Decimal context before checking allocation thresholds.
    with localcontext() as ctx:
        ctx.prec = 80
        weight = current / total
        lower_bound = total * target_min
        upper_bound = total * target_max
        if current < lower_bound:
            allocation_state = "STRATEGIC_UNDERWEIGHT"
            gap = lower_bound - current
        elif current > upper_bound:
            allocation_state = "STRATEGIC_OVERWEIGHT_NO_SELL"
            gap = Decimal("0")
        else:
            allocation_state = "STRATEGIC_WITHIN_RANGE"
            gap = Decimal("0")

    age_within_ttl = (
        quote_age_seconds is not None and 0 <= quote_age_seconds <= policy.quote_max_age_seconds
    )
    # 可执行性 =「TTL 内的新鲜观测」或「日线决策窗口（今天/昨天 UTC 日）」。
    # 缺失/负年龄不满足前者（见边界测试）；quote_bar_current 是与年龄同源
    # 时间戳推出的日级事实，二者不会互相矛盾。
    quote_unavailable = not (age_within_ttl or quote_bar_current)
    execution_price_basis = (
        None if quote_unavailable else ("live_quote" if age_within_ttl else "daily_bar_preview")
    )
    preview_note = (
        "（按最近日线预览价评估；执行前请核对实时报价与费用）"
        if execution_price_basis == "daily_bar_preview"
        else ""
    )

    base_reasons: list[str] = []
    base_amount = configured_base
    if configured_base <= 0:
        base_status, base_amount = "BLOCKED_INVALID_AMOUNT", Decimal("0")
        base_reasons.append("INVALID_CONFIGURED_AMOUNT")
    elif quote_unavailable:
        base_status, base_amount = "BLOCKED_STALE_QUOTE", Decimal("0")
        base_reasons.append("STALE_OR_MISSING_QUOTE")
    elif executed_today:
        base_status, base_amount = "ALREADY_EXECUTED", Decimal("0")
        base_reasons.append("ALREADY_EXECUTED_TODAY")
    elif available_cash is None:
        base_status, base_amount = "CASH_CHECK_REQUIRED", Decimal("0")
        base_reasons.append("CASH_UNCONFIRMED")
    elif available_cash is not None and available_cash < configured_base:
        base_status, base_amount = "BLOCKED_INSUFFICIENT_CASH", Decimal("0")
        base_reasons.append("INSUFFICIENT_CASH")
    elif allocation_state == "STRATEGIC_OVERWEIGHT_NO_SELL" and policy.pause_base_when_overweight:
        base_status, base_amount = "PAUSED_BY_EXPLICIT_PORTFOLIO_POLICY", Decimal("0")
        base_reasons.append("EXPLICIT_PORTFOLIO_POLICY_CAP")
    else:
        base_status = "EXECUTE"
        base_reasons.append("BASE_DCA_DUE")

    dip_reasons: list[str] = []
    dip_amount = Decimal("0")
    cooldown_until = (
        date.fromordinal(last_dip_add_date.toordinal() + policy.cooldown_days)
        if last_dip_add_date
        else None
    )
    # Reserve the base purchase only when it is due in this decision. Both
    # decisions share the same available cash, rather than each spending it.
    with localcontext() as ctx:
        ctx.prec = 80
        combined_required = configured_dip + (
            base_amount if base_status == "EXECUTE" else Decimal(0)
        )
    if configured_dip <= 0:
        dip_status = "BLOCKED_INVALID_FIXED_AMOUNT"
        dip_reasons.append("INVALID_FIXED_DIP_AMOUNT")
    elif quote_unavailable:
        dip_status = "BLOCKED_STALE_QUOTE"
        dip_reasons.append("STALE_OR_MISSING_QUOTE")
    elif cooldown_until and datetime.now(timezone.utc).date() < cooldown_until:
        dip_status = "COOLDOWN"
        dip_reasons.append("DIP_ADD_COOLDOWN")
    elif allocation_state == "STRATEGIC_OVERWEIGHT_NO_SELL":
        dip_status = "BLOCKED_OVERWEIGHT"
        dip_reasons.append("ALLOCATION_CAP_REACHED")
    elif available_cash is None:
        dip_status = "CASH_CHECK_REQUIRED"
        dip_reasons.append("CASH_UNCONFIRMED")
    elif available_cash is not None and available_cash < combined_required:
        dip_status = "BLOCKED_INSUFFICIENT_CASH"
        dip_reasons.append("INSUFFICIENT_CASH")
    elif liquidity_shock is None:
        dip_status = "MACRO_CHECK_REQUIRED"
        dip_reasons.append("MACRO_UNAVAILABLE")
    elif liquidity_shock:
        dip_status = "BLOCKED_LIQUIDITY_SHOCK"
        dip_reasons.append("LIQUIDITY_SHOCK")
    elif drawdown_60d is None:
        dip_status = "DATA_DEGRADED"
        dip_reasons.append("DRAWDOWN_UNAVAILABLE")
    elif abs(drawdown_60d) < policy.drawdown_threshold:
        dip_status = "WAIT_DRAWDOWN"
        dip_reasons.append("DRAWDOWN_NOT_REACHED")
    elif confirmations_passed < policy.confirmations_required:
        dip_status = "SETUP_FORMING"
        dip_reasons.append("CONFIRMATIONS_INSUFFICIENT")
    else:
        dip_status = "READY_FIXED_ADD"
        dip_amount = configured_dip
        dip_reasons.append("DIP_ADD_TRIGGERED")

    with localcontext() as ctx:
        ctx.prec = 80
        total_amount = base_amount + dip_amount
    unknown = {
        "CASH_CHECK_REQUIRED",
        "BLOCKED_STALE_QUOTE",
        "MACRO_CHECK_REQUIRED",
        "DATA_DEGRADED",
    }
    total_display = (
        None
        if total_amount == 0 and ({base_status, dip_status} & unknown)
        else decimal_string(total_amount)
    )
    return {
        "total_recommended_amount": total_display,
        # 2026-11-16：执行参考价口径——live_quote = 观测年龄在 policy TTL 内；
        # daily_bar_preview = 仅靠日线决策窗口（今天/昨天），必须先核对实时
        # 报价再执行。None = 报价不可用（不产生可执行建议）。
        "execution_price_basis": execution_price_basis,
        "portfolio": {
            "policy_id": policy.policy_id,
            "policy_version": policy.version,
            "base_currency": policy.base_currency,
            "portfolio_total": decimal_string(policy.portfolio_total),
            "gold_current_value": decimal_string(policy.gold_current_value),
            "available_cash": decimal_string(policy.available_cash),
        },
        "strategic_allocation": {
            "allocation_state": allocation_state,
            "current_weight": decimal_string(weight),
            "target_min": decimal_string(policy.target_min),
            "target_max": decimal_string(policy.target_max),
            "gap_amount": decimal_string(gap),
            "no_sell_default": True,
        },
        "base_dca": {
            "status": base_status,
            "amount": decimal_string(base_amount),
            "reason_codes": base_reasons,
            "action_now": (
                f"执行今日基础定投 {decimal_string(base_amount)} "
                f"{policy.base_currency}{preview_note}。"
                if base_status == "EXECUTE"
                else "请先核实可用现金，再评估基础定投。"
                if base_status == "CASH_CHECK_REQUIRED"
                else "今日基础定投不执行；按原因码处理后再评估。"
            ),
        },
        "dip_add": {
            "status": dip_status,
            "mode": "fixed_amount",
            "amount": decimal_string(dip_amount),
            "reason_codes": dip_reasons,
            "confirmations": {
                "passed": confirmations_passed,
                "required": policy.confirmations_required,
            },
            "drawdown_60d": decimal_string(drawdown_60d),
            "drawdown_threshold": decimal_string(policy.drawdown_threshold),
            "cooldown_until": cooldown_until.isoformat() if cooldown_until else None,
            "action_now": (
                f"执行固定黄金坑加仓 {decimal_string(dip_amount)} "
                f"{policy.base_currency}{preview_note}。"
                if dip_status == "READY_FIXED_ADD"
                else "请先核实可用现金，再评估固定加仓。"
                if dip_status == "CASH_CHECK_REQUIRED"
                else "宏观数据不足，暂不评估固定加仓。"
                if dip_status == "MACRO_CHECK_REQUIRED"
                else "回撤数据不足，暂不评估固定加仓。"
                if dip_status == "DATA_DEGRADED"
                else "不执行黄金坑加仓；基础定投按独立状态处理。"
            ),
        },
    }
