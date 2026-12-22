"""Wait until one changed value arrives in silver, and say how long it took (demo.sh change-order)."""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cdc_e2e.silver import Silver
from cdc_e2e.tables import CapturedTable, load_captured_tables

Row = dict[str, Any]


class NotArrivedError(Exception):
    """Silver did not show the change in time."""


def wait_for_value(
    read_rows: Callable[[], list[Row]],
    key: tuple[str, str],
    expected: tuple[str, str],
    timeout: float,
    poll_interval: float = 0.5,
) -> Row:
    """The row with that key, as soon as its column has the expected value."""
    deadline = time.monotonic() + timeout
    while True:
        row = next((row for row in read_rows() if str(row[key[0]]) == key[1]), None)
        if row is not None and str(row[expected[0]]) == expected[1]:
            return row
        if time.monotonic() > deadline:
            raise NotArrivedError(f"after {timeout:.0f}s silver has {row and row[expected[0]]!r}")
        time.sleep(poll_interval)


def seconds_to_arrive(row: Row) -> float:
    """From the commit in the source to the write in silver: both times are stored with the row."""
    return (row["_silver_processed_at"] - row["_cdc_source_ts"]).total_seconds()


def find_table(tables: list[CapturedTable], source: str) -> CapturedTable:
    return next(table for table in tables if table.source == source)


def main() -> int:
    parser = argparse.ArgumentParser(prog="cdc-follow", description="Wait for one changed value in silver.")
    parser.add_argument("jobs", type=Path, help="YAML of the ConfigMap cdc-applier-jobs")
    parser.add_argument("--table", required=True, help="source table, such as sales.orders")
    parser.add_argument("--key", required=True, help="COLUMN=VALUE of the changed row")
    parser.add_argument("--column", required=True)
    parser.add_argument("--value", required=True, help="the new value")
    parser.add_argument("--timeout", type=float, default=120)
    arguments = parser.parse_args()
    table = find_table(load_captured_tables(arguments.jobs), arguments.table)
    key_column, _, key_value = arguments.key.partition("=")
    silver = Silver()
    try:
        row = wait_for_value(
            lambda: silver.live_rows(table),
            (key_column, key_value),
            (arguments.column, arguments.value),
            arguments.timeout,
        )
    except NotArrivedError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    print(f"The lake:   {arguments.key.replace('=', ' ')} in {table.silver_path} has the new value.")
    print(f"It took {seconds_to_arrive(row):.1f} seconds from the commit in the database to the lake.")
    return 0


def run() -> None:
    """Console entry point; os._exit for the reason given in cli.run."""
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
