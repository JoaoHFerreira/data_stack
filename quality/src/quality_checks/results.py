"""The file that keeps the verdict of one table: processors/SILVER_JOB_SPEC.md, "Stored results".

A copy of the columns and the file name, not a shared package, so that each image builds from its own folder.
A unit test compares them with those of duckdb-silver.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.parquet as pq
from pyarrow.fs import FileSystem, LocalFileSystem, S3FileSystem

from quality_checks.verdicts import TableVerdict

ENGINE = "dbt"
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


def file_name(target: str, run_id: str) -> str:
    """The same for every attempt of a run, so that a retry replaces its file."""
    identity = f"{target}\x1f{run_id}"
    return f"result-{hashlib.sha256(identity.encode()).hexdigest()[:32]}.parquet"


@dataclass(frozen=True)
class ResultStore:
    """A folder of result files. Address and key come from the environment, as when dbt reads the tables."""

    folder: str
    run_id: str
    started_at: dt.datetime

    def write(self, verdict: TableVerdict) -> str:
        common = {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "engine": ENGINE,
            "target": verdict.target,
            "status": verdict.status,
            "error": verdict.error,
        }
        # The counts of rows stay empty: these checks read no input and reject no row.
        table = pa.Table.from_pylist([{**common, **one} for one in verdict.quality], schema=SCHEMA)
        path = f"{self.folder}/{file_name(verdict.target, self.run_id)}"
        filesystem, place = open_place(path)
        # Not with the file system of deltalake: it leaves an empty file and reports no error.
        pq.write_table(table, place, filesystem=filesystem, compression="zstd")
        return path


def open_place(path: str) -> tuple[FileSystem, str]:
    if not path.startswith("s3://"):
        return LocalFileSystem(), path
    endpoint = os.environ.get("AWS_ENDPOINT_URL_S3") or os.environ.get("AWS_ENDPOINT_URL")
    region = os.environ.get("AWS_REGION", "us-east-1")
    return S3FileSystem(endpoint_override=endpoint, region=region), path.removeprefix("s3://")
