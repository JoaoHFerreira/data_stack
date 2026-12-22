"""The file ``quality.results`` keeps of one run (SILVER_JOB_SPEC.md, "Stored results"): a row per rule.

This module is engine-neutral, like ``spec.py``: it builds the name and the Parquet bytes, and
the engine's own storage writes them.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

ROW_COUNTS = (
    "rows_in",
    "rows_filtered",
    "rows_deduplicated",
    "rows_rejected",
    "rows_quarantined",
    "rows_out",
)
SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("started_at", pa.timestamp("us", tz="UTC")),
        ("engine", pa.string()),
        ("target", pa.string()),
        ("status", pa.string()),
        ("error", pa.string()),
        ("rule", pa.string()),
        ("action", pa.string()),
        ("violations", pa.int64()),
        *((name, pa.int64()) for name in ROW_COUNTS),
    ]
)


@dataclass(frozen=True)
class Run:
    run_id: str
    started_at: _dt.datetime
    engine: str
    target: str


def file_name(target_uri: str, run_id: str) -> str:
    """The same for every attempt of a run, so that a retry replaces its file; different for
    every target, so that jobs of one DAG run can share a directory."""
    digest = hashlib.sha256(f"{target_uri}\x1f{run_id}".encode()).hexdigest()
    return f"result-{digest[:32]}.parquet"


def result_file(
    run: Run, report: Mapping[str, Any], error: str | None, compression: str
) -> tuple[str, bytes]:
    """(file name, Parquet bytes). ``report`` holds the row counts and the ``quality`` entries of
    the result line; ``error`` is the message of the gate that stopped the job, if one did."""
    common = {
        **asdict(run),
        "status": "ok" if error is None else "failed",
        "error": error,
        **{name: report[name] for name in ROW_COUNTS},
    }
    table = pa.Table.from_pylist([{**common, **entry} for entry in report["quality"]], schema=SCHEMA)
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression=None if compression == "none" else compression)
    return file_name(run.target, run.run_id), sink.getvalue().to_pybytes()
