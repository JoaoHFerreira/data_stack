from datetime import UTC, datetime, timedelta

import pytest

from cdc_e2e.follow import NotArrivedError, seconds_to_arrive, wait_for_value

COMMITTED = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
OLD = {"order_id": 7, "notes": None}
NEW = {
    "order_id": 7,
    "notes": "ring twice",
    "_cdc_source_ts": COMMITTED,
    "_silver_processed_at": COMMITTED + timedelta(seconds=1.5),
}


def follow(*reads, timeout=5):
    """Silver as it looks at each read; the last state stays."""
    states = list(reads)
    return wait_for_value(
        lambda: states.pop(0) if len(states) > 1 else states[0],
        key=("order_id", "7"),
        expected=("notes", "ring twice"),
        timeout=timeout,
        poll_interval=0,
    )


def test_it_waits_for_the_value_and_not_only_for_the_row():
    assert follow([], [OLD], [NEW]) is NEW


def test_the_value_on_another_row_does_not_count():
    with pytest.raises(NotArrivedError, match="None"):
        follow([{**NEW, "order_id": 70}, OLD], timeout=0)


def test_the_time_is_measured_from_the_commit_in_the_source():
    assert seconds_to_arrive(NEW) == 1.5
