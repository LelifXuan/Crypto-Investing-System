"""Independent role projection; inputs must be canonical checked EMA/VEGAS rows."""

PERIODS = {"1w": "周线", "1d": "日线", "4h": "4H"}
KNOWN = {"up", "down"}


def to_side(value):
    return {"up": "long", "down": "short"}.get(value, "unknown")


def is_blocked(direction, vegas):
    return direction in KNOWN and vegas in KNOWN and direction != vegas


def dynamic_roles(rows):
    primary_index = next((i for i, r in enumerate(rows) if r["direction"] in KNOWN), None)
    primary = rows[primary_index] if primary_index is not None else None
    tactical_index = next(
        (
            i
            for i, r in enumerate(rows)
            if primary is not None
            and i > primary_index
            and r["direction"] in KNOWN
            and r["direction"] != primary["direction"]
        ),
        None,
    )
    tactical = rows[tactical_index] if tactical_index is not None else None
    output = []
    for i, row in enumerate(rows):
        direction, vegas = row["direction"], row["vegas"]
        motion_blocked = is_blocked(direction, vegas)
        role = (
            "unknown"
            if direction not in KNOWN
            else "primary"
            if i == primary_index
            else "countertrend"
            if i > primary_index and direction != primary["direction"]
            else "timing"
            if i == 2
            else "aligned"
        )
        role_name = (
            PERIODS[row["timeframe"]] + "主线"
            if role == "primary"
            else ("逆主线回调" if direction == "down" else "逆主线反弹")
            if role == "countertrend"
            else "顺主线时机"
            if role == "timing"
            else "顺主线波段"
        )
        path_label = ""
        if i == 2 and row["pathSide"] != "unknown" and row["pathSide"] != to_side(direction):
            path_label = ("多头" if row["pathSide"] == "long" else "空头") + "触发观察"
            if row["blocked"]:
                path_label += " · VEGAS过滤"
        output.append(
            dict(
                role=role,
                motionBlocked=motion_blocked,
                pathLabel=path_label,
                title="—"
                if role == "unknown"
                else role_name
                + " · "
                + ("偏多" if direction == "up" else "偏空")
                + (" · VEGAS过滤" if motion_blocked else ""),
            )
        )
    title = "—"
    if primary is not None:
        title = (
            PERIODS[primary["timeframe"]]
            + ("多头" if primary["direction"] == "up" else "空头")
            + "主线"
        )
        if is_blocked(primary["direction"], primary["vegas"]):
            title += "，受该周期VEGAS过滤"
        elif tactical is not None:
            if is_blocked(tactical["direction"], tactical["vegas"]):
                title += (
                    "；"
                    + PERIODS[tactical["timeframe"]]
                    + ("多头" if tactical["direction"] == "up" else "空头")
                    + "运动受该周期VEGAS过滤"
                )
            else:
                title += (
                    "，"
                    + PERIODS[tactical["timeframe"]]
                    + ("回调" if tactical["direction"] == "down" else "反弹")
                )
                title += "；" + ("主多辅空" if primary["direction"] == "up" else "主空辅多")
    regime = "unresolved"
    if primary is not None:
        regime = f"primary_{primary['timeframe']}_{primary['direction']}"
        if tactical is not None:
            regime += f"_counter_{tactical['timeframe']}_{tactical['direction']}"
    return dict(
        version="horizon-hierarchy-v2",
        title=title,
        regime=regime,
        primaryTimeframe=primary["timeframe"] if primary else None,
        tacticalTimeframe=tactical["timeframe"] if tactical else None,
        primarySide=to_side(primary["direction"])
        if primary and not is_blocked(primary["direction"], primary["vegas"])
        else "unknown",
        tacticalSide=to_side(tactical["direction"])
        if tactical and not is_blocked(tactical["direction"], tactical["vegas"])
        else "unknown",
        rows=output,
    )


def dynamic_reason(context, rows):
    names = {"up": "多头排列", "down": "空头排列", "mixed": "纠缠", "unknown": "—"}
    text = (
        context["title"]
        + "。"
        + "；".join(
            PERIODS[row["timeframe"]]
            + " EMA"
            + names[row["direction"]]
            + "，VEGAS"
            + names[row["vegas"]]
            for row in rows
        )
        + "。"
    )
    path = context["rows"][2]["pathLabel"]
    return text + (path + "。" if path else "")
