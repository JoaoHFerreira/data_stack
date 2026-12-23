"""The file ``quality.results`` keeps of one run (GOLD_JOB_SPEC.md, "Stored results"): a row per rule.

The columns and the file name are those of the silver processors (SILVER_JOB_SPEC.md, "Stored
results"), so that one query reads the results of both layers. It is a copy, not a shared package,
so that each image builds from its own folder.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import pyarrow as pa

# A gold job has several inputs and rejects no row, so all counts but the last are NULL.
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

    @property
    def file_name(self) -> str:
        """The same for every attempt of a run, so that a retry replaces its file; different for
        every target, so that jobs of one DAG run can share a directory."""
        identity = f"{self.target}\x1f{self.run_id}"
        return f"result-{hashlib.sha256(identity.encode()).hexdigest()[:32]}.parquet"


def result_table(run: Run, report: Mapping[str, Any], error: str | None) -> pa.Table:
    """``report`` holds ``rows_out`` and the ``quality`` entries of the result line; ``error`` is the
    message of the gate that stopped the job, if one did."""
    verdict = {"status": "failed" if error else "ok", "error": error}
    common = {**asdict(run), **verdict, "rows_out": report["rows_out"]}
    return pa.Table.from_pylist([{**common, **entry} for entry in report["quality"]], schema=SCHEMA)
