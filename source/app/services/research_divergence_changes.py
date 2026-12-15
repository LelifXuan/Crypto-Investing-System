"""Compare actual immutable windows; a revised indicator is not a new signal."""

from app.schemas.research_divergence_changes import (
    DivergenceComparisonFrame,
    DivergenceEventChange,
    ResearchDivergenceChange,
)
from app.schemas.research_momentum import _epoch_ms, canonical_momentum_decimal
from app.services.research_weekly_contacts import _digest, price_segment


def comparison_frame(frame, snapshot, history, *, as_of, weekly=None):
    if (frame.snapshot_id, frame.input_hash, frame.history_document, frame.series) != (
        snapshot.snapshot_id,
        snapshot.analysis.input_hash,
        snapshot.history_document,
        snapshot.analysis.series,
    ):
        raise ValueError("divergence_comparison_price_scope_mismatch")
    bars = price_segment(snapshot, history)
    by_time = {b.ts_open: b for b in bars}
    for observed in frame.events:
        for anchor in (observed.first, observed.second, observed.neckline):
            raw = by_time.get(anchor.open_ms)
            if (
                raw is None
                or getattr(raw, "low" if anchor.role == "support" else "high") != anchor.price
            ):
                raise ValueError("divergence_comparison_price_anchor_changed")
    return DivergenceComparisonFrame(
        as_of=as_of,
        price_formula_version=snapshot.analysis.formula_version,
        frame=frame,
        last_close=bars[-1].close,
        weekly=weekly,
        samples=tuple(
            dict(
                open_ms=b.ts_open,
                ohlcv_hash=_digest(
                    [
                        b.ts_open,
                        *(
                            str(canonical_momentum_decimal(getattr(b, key)))
                            for key in ("open", "high", "low", "close", "volume", "quote_volume")
                        ),
                    ]
                ),
            )
            for b in bars
        ),
    )


def _position(close, event):
    neck = event.neckline.price
    if close == neck:
        return "boundary"
    outside = close > neck if event.first.role == "support" else close < neck
    return "outside" if outside else "inside"


def _geometry(event):
    return tuple((a.role, a.open_ms, a.price) for a in (event.first, event.second, event.neckline))


def _weekly_change(before, after, identity):
    if before.weekly is None or after.weekly is None:
        return "not_compared"
    if before.weekly.formula_version != after.weekly.formula_version:
        return "basis_changed"
    old = next((o for o in before.weekly.observations if o.event_id == identity), None)
    new = next((o for o in after.weekly.observations if o.event_id == identity), None)
    if old is None or new is None or old.status != new.status:
        return "coverage_changed"
    if old.first_week_open_ms != new.first_week_open_ms:
        return "basis_changed"
    if old.prefix_hash != new.prefix_hash:
        return "revised"
    return "unchanged"


def _event_change(before, after, old, new):
    identity = (new or old).event_id
    frozen = old or new
    base = dict(
        event_id=identity,
        role=frozen.first.role,
        first_open_ms=frozen.first.open_ms,
        second_open_ms=frozen.second.open_ms,
        validation=frozen.neckline.price,
        invalidation=frozen.second.price,
        formed_close_ms=(new.formed_close_ms if new else None) or frozen.formed_close_ms,
        previous_stage=old.lifecycle if old else None,
        current_stage=new.lifecycle if new else None,
        detector_current_stage=new.lifecycle if new else None,
        current_projection_contains_pair=new is not None,
        geometry_revised=bool(old and new and _geometry(old) != _geometry(new)),
        weekly_change=_weekly_change(before, after, identity),
    )

    def result(kind, text, **kwargs):
        return DivergenceEventChange(**{**base, **kwargs}, kind=kind, summary=text)

    if old is None:
        text = "出现新的价格锚点配对，单独核验形成与价格确认。"
        if before.frame.first_open_ms != after.frame.first_open_ms:
            text = "计算起点改变后出现配对，不能直接认定为本根新形成的背离。"
        return result("new_pair", text)
    # Once confirmed, the old hypothesis has its own frozen price boundaries.
    # A rolling EMA seed or bounded detector list cannot erase actual movement
    # through those prices. Advance just ONE adjacent close, never a skipped bar.
    if old.formed_close_ms is not None and old.lifecycle in {"watching", "price_confirmed"}:
        now, close = after.frame.event_time_ms, after.last_close
        failed = (
            close < old.second.price if old.first.role == "support" else close > old.second.price
        )
        if now <= old.expiry_close_ms and failed:
            return result(
                "invalidated",
                "本根收盘越过冻结失效位，该背离观察失效。",
                current_stage="invalidated",
                event_close_ms=now,
                market_event=True,
                price_basis="previous_frozen_pair",
            )
        if now >= old.expiry_close_ms:
            return result(
                "expired",
                "预先固定的观察期限已结束，不等同止盈或止损。",
                current_stage="expired",
                event_close_ms=old.expiry_close_ms,
                price_basis="previous_frozen_pair",
            )
        old_position, new_position = _position(before.last_close, old), _position(close, old)
        if old.lifecycle == "watching" and new_position == "outside":
            return result(
                "price_confirmed",
                "本根收盘首次越过原配对验证位。",
                current_stage="price_confirmed",
                event_close_ms=now,
                market_event=True,
                previous_position=old_position,
                current_position=new_position,
                price_basis="previous_frozen_pair",
            )
        if old.lifecycle == "price_confirmed" and old_position != new_position:
            if old_position == "outside":
                return result(
                    "returned_inside",
                    "收盘回到原验证位或其内侧；此前确认记录仍保留。",
                    current_stage="price_confirmed",
                    event_close_ms=now,
                    market_event=True,
                    previous_position=old_position,
                    current_position=new_position,
                    price_basis="previous_frozen_pair",
                )
            if new_position == "outside":
                return result(
                    "reclaimed_neckline",
                    "收盘再次越过原验证位，不重复计作首次确认。",
                    current_stage="price_confirmed",
                    event_close_ms=now,
                    market_event=True,
                    previous_position=old_position,
                    current_position=new_position,
                    price_basis="previous_frozen_pair",
                )
        if new is None:
            return result(
                "continued",
                "当前检测列表未保留配对；原已确认观察仍按冻结边界核验。",
                current_stage=old.lifecycle,
                price_basis="previous_frozen_pair",
            )
    if new is None:
        return result("not_retained", "此前配对未在当前有界投影中保留，不能据此认定成功或失效。")
    if _geometry(old) != _geometry(new):
        return result("geometry_changed", "同名配对的实际价位或边界改变，重新核验输入。")
    if old.lifecycle != new.lifecycle:
        if new.lifecycle in {"invalidated", "expired", "price_confirmed"}:
            clock = (
                new.invalidation_close_ms
                if new.lifecycle == "invalidated"
                else new.expiry_close_ms
                if new.lifecycle == "expired"
                else new.confirmation_close_ms
            )
            if clock != after.frame.event_time_ms:
                return result("observation_updated", "确认记录更新；其事件时刻并非本根收盘。")
            return result(
                new.lifecycle,
                {
                    "invalidated": "本根收盘越过冻结失效位，该背离观察失效。",
                    "expired": "预先固定的观察期限已结束，不等同止盈或止损。",
                    "price_confirmed": "本根收盘首次越过原配对验证位。",
                }[new.lifecycle],
                event_close_ms=clock,
                market_event=new.lifecycle != "expired",
                price_basis="previous_frozen_pair",
            )
        if old.lifecycle == "candidate" and new.formed_close_ms is not None:
            return result(
                "anchor_confirmed",
                "右侧两根已收盘，候选锚点确认；不等于价格反转确认。",
                event_close_ms=new.formed_close_ms,
            )
        return result("observation_updated", "配对状态更新，重新核验形成与可知时钟。")
    if new.lifecycle == "price_confirmed":
        old_position = _position(before.last_close, old)
        new_position = _position(after.last_close, old)  # PREVIOUS frozen neckline.
        if old_position != new_position:
            if old_position == "outside":
                return result(
                    "returned_inside",
                    "收盘回到原验证位或其内侧；此前确认记录仍保留。",
                    previous_position=old_position,
                    current_position=new_position,
                    event_close_ms=after.frame.event_time_ms,
                    market_event=True,
                    price_basis="previous_frozen_pair",
                )
            if new_position == "outside":
                return result(
                    "reclaimed_neckline",
                    "收盘再次越过原验证位，不重复计作首次确认。",
                    previous_position=old_position,
                    current_position=new_position,
                    event_close_ms=after.frame.event_time_ms,
                    market_event=True,
                    price_basis="previous_frozen_pair",
                )
    if old.metrics != new.metrics or old.histogram != new.histogram:
        return result("observation_updated", "配对动量读数更新，未新增独立价格确认。")
    return result("continued", "同一配对观察继续，验证与失效仍沿用原价位。")


def compare_divergences(previous, current):
    after = current.frame
    base = dict(
        current_snapshot_id=after.snapshot_id,
        current_close_ms=after.event_time_ms,
        series=after.series,
    )
    if previous is not None:
        base.update(
            previous_snapshot_id=previous.frame.snapshot_id,
            previous_close_ms=previous.frame.event_time_ms,
            previous_as_of=previous.as_of,
        )

    def result(kind, summary, **kwargs):
        return ResearchDivergenceChange(**base, kind=kind, summary=summary, **kwargs)

    if previous is None:
        return result("not_compared", "尚无当时已知的相邻发布，分别核验当前背离。")
    before = previous.frame
    if before.series != after.series:
        return result("scope_changed", "市场或周期改变，不连续比较背离。")
    if previous.price_formula_version != current.price_formula_version or (
        before.formula_version,
        before.expiry_bars,
    ) != (after.formula_version, after.expiry_bars):
        return result("method_changed", "检测口径或观察期限改变，按新口径核验。")
    old_rows = {s.open_ms: s.ohlcv_hash for s in previous.samples}
    new_rows = {s.open_ms: s.ohlcv_hash for s in current.samples}
    overlap = old_rows.keys() & new_rows.keys()
    revised = sum(old_rows[t] != new_rows[t] for t in overlap)
    basis_changed = before.first_open_ms != after.first_open_ms
    base.update(overlap_bars=len(overlap), revised_bars=revised, basis_changed=basis_changed)
    if revised:
        return result("input_revised", "重叠窗口的原始OHLCV已修订，不能将重算变化视作新市场事件。")
    if before.event_time_ms == after.event_time_ms:
        if basis_changed:
            return result("basis_changed", "同一收盘的计算起点改变，重新核验指标种子与锚点。")
        return result("same_close", "同一收盘时刻，未新增闭合窗口。")
    if after.event_time_ms - before.event_time_ms != before.series.duration_ms:
        return result("nonadjacent", "收盘窗口不相邻，不连续解释背离变化。")
    if _epoch_ms(previous.as_of) >= after.event_time_ms:
        return result("late_knowledge", "此前输入为事后选择或迟到知识，不作为事前连续观察。")
    if (
        not overlap
        or before.status != "ready"
        or after.status != "ready"
        or before.limit != after.limit
    ):
        return result("coverage_changed", "背离输入覆盖或有界展示范围改变，未确认新增市场事件。")
    old = {e.event_id: e for e in before.events}
    new = {e.event_id: e for e in after.events}
    changes = tuple(
        _event_change(previous, current, old.get(identity), new.get(identity))
        for identity in sorted(old.keys() | new.keys())
    )
    important = [c.summary for c in changes if c.kind not in {"continued", "not_retained"}]
    prefix = "计算起点改变，指标连续比较暂停；价格仍核验此前冻结边界。 " if basis_changed else ""
    return result(
        "compared",
        prefix + (" ".join(important[:4]) or "未出现新的可比背离事件，仍核验原边界。"),
        comparison_basis="published_known_before_current_close",
        momentum_comparison="basis_changed" if basis_changed else "same_basis",
        changes=changes,
    )
