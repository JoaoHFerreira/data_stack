"""The DuckDB connection: an in-memory database tuned by ``engine_options.duckdb``."""

from __future__ import annotations

import duckdb

from duckdb_bronze import extensions
from duckdb_bronze.config import DuckDBOptions


def connect(options: DuckDBOptions, spill_directory: str) -> duckdb.DuckDBPyConnection:
    """Open an in-memory DuckDB with UTC time zone, local-only extensions and the job's tuning.

    ``spill_directory`` is used for out-of-core operators when ``temp_directory`` is not set.
    """
    config: dict[str, extensions.ConfigValue] = {
        **extensions.base_config(),
        "temp_directory": options.temp_directory or spill_directory,
        "preserve_insertion_order": options.preserve_insertion_order,
    }
    if options.memory_limit is not None:
        config["memory_limit"] = options.memory_limit
    if options.threads is not None:
        config["threads"] = options.threads
    con = duckdb.connect(":memory:", config=config)
    con.execute("SET TimeZone = 'UTC'")  # ICU is built in; timestamptz values are UTC instants
    con.execute(
        "SET enable_progress_bar = false"
    )  # never write to stdout: its last line is the result
    return con
