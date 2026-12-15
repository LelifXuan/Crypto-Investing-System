from datetime import UTC, datetime, timedelta

from scripts.find_real_plan_sample_20261122 import _known_window


def test_historical_window_preserves_receipt_and_ignores_future_confirmation():
    cursor = datetime(2026, 11, 20, tzinfo=UTC)
    later = cursor + timedelta(seconds=1)
    rows = [{"bar": n, "created_at": cursor, "closed_confirmed_at": later} for n in range(241)]
    rows[-1]["closed_confirmed_at"] = cursor
    rows.append({"bar": 241, "created_at": later, "closed_confirmed_at": later})

    visible = _known_window(rows, cursor)
    assert [row["bar"] for row in visible] == list(range(1, 241))
    assert visible[0]["closed_confirmed_at"] is None
    assert visible[-1]["closed_confirmed_at"] == cursor
    assert rows[1]["closed_confirmed_at"] == later
