"""Finite fitted-model comparisons; new lines cannot manufacture price events."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from app.schemas.research_classic_models import ClassicModelChange


def compare_classic_models(previous, current):
    def result(kind, summary, **kwargs):
        return ClassicModelChange(kind=kind, summary=summary, **kwargs)

    if previous is None:
        return result("not_compared", "—")
    before, after = previous.classic, current.classic
    if before.series != after.series:
        return result("scope_changed", "市场或周期改变，按新范围核验形态。")
    if (before.formula_version, before.detector_version, before.geometry_version) != (
        after.formula_version,
        after.detector_version,
        after.geometry_version,
    ):
        return result("method_changed", "形态方法改变，按新口径核验边界。")
    old_samples = {s.open_ms: s.ohlc_hash for s in previous.samples}
    new_samples = {s.open_ms: s.ohlc_hash for s in current.samples}
    overlap = old_samples.keys() & new_samples.keys()
    if any(old_samples[t] != new_samples[t] for t in overlap):
        return result("input_revised", "重叠窗口的原始价格已修订，重新核验拟合。")

    def changed_fit():
        if previous.basis.model_id != current.basis.model_id:
            rolling = before.window_first_open_ms != after.window_first_open_ms
            return result(
                "rolling_reselection" if rolling else "model_reselected",
                "滚动窗口重选了拟合锚点，重新核验边界。"
                if rolling
                else "拟合模型或锚点已换选，重新核验边界。",
            )
        if previous.basis.fit_id != current.basis.fit_id:
            return result("same_model_refit", "同锚点的边界估计已变化，重新核验拟合。")
        return None

    if after.event_time_ms == before.event_time_ms:
        if previous.status == "ready" and current.status == "ready":
            changed = changed_fit()
            if changed:
                return changed
        elif previous.status != current.status:
            return result("coverage_changed", "形态输入覆盖改变。")
        return result("same_close", "同一收盘时刻。")
    if after.event_time_ms - before.event_time_ms != before.series.duration_ms:
        return result("nonadjacent", "收盘窗口不相邻，分别核验形态。")
    current_close = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
        milliseconds=after.event_time_ms
    )
    if max(before.source_available_at, before.source_published_at) >= current_close:
        return result("late_knowledge", "前一模型为迟到发布，分别核验形态。")
    if not overlap or previous.status != "ready" or current.status != "ready":
        return result("coverage_changed", "形态输入覆盖改变。")
    if not before.primary.current or not after.primary.current:
        return result("model_ended", "该形态已在此前结束，核验新的观察范围。")
    changed = changed_fit()
    if changed and changed.kind != "same_model_refit":
        return changed

    # Compare both closes with the PREVIOUS frozen line functions. A boundary
    # moving during refitting cannot become an apparent market breakout.
    upper, lower = previous.basis.equations

    def position(frame):
        open_ms = frame.classic.event_time_ms - frame.classic.series.duration_ms
        close = Fraction(frame.last_close)
        hi, lo = upper.price_at(open_ms), lower.price_at(open_ms)
        if hi <= lo:
            return None
        return (
            "above"
            if close > hi
            else "at_upper"
            if close == hi
            else "below"
            if close < lo
            else "at_lower"
            if close == lo
            else "inside"
        )

    old, new = position(previous), position(current)
    if old is None or new is None:
        return result("same_model_refit", "上一模型的外推边界不再有效，重新核验拟合。")
    event = (
        "crossed_above"
        if new == "above" and old != "above"
        else "crossed_below"
        if new == "below" and old != "below"
        else "returned_inside"
        if new == "inside" and old in {"above", "below"}
        else "held_above"
        if new == "above"
        else "held_below"
        if new == "below"
        else "touched_upper"
        if new == "at_upper"
        else "touched_lower"
        if new == "at_lower"
        else "inside_held"
    )
    text = {
        "crossed_above": "收盘向上越过上一模型固定边界。",
        "crossed_below": "收盘向下越过上一模型固定边界。",
        "returned_inside": "收盘回到上一模型边界内部。",
        "held_above": "收盘保持在上一模型上边界之外。",
        "held_below": "收盘保持在上一模型下边界之外。",
        "touched_upper": "收盘位于上一模型上边界。",
        "touched_lower": "收盘位于上一模型下边界。",
        "inside_held": "收盘仍在上一模型边界内部。",
    }[event]
    return result(
        "same_model_refit" if changed else "same_model_advanced",
        ("同锚点边界估计变化；" if changed else "同一形态继续推进；") + text,
        previous_position=old,
        current_position=new,
        price_event=event,
        price_basis="previous_frozen_model",
    )
