"""Shared test helpers: write bronze-shaped Parquet (pyarrow), run a job in-process, read results.

``run`` keeps the SparkSession between jobs, so a test module pays for one JVM start."""

from __future__ import annotations

import datetime as dt
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from silver_spark.cli import main

T0 = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.UTC)
SOURCE = "postgres://db:5432/app/orders"
SPARK_OPTIONS = {"cores": 2, "driver_memory": "1g", "shuffle_partitions": 4}


def bronze(path: Path, columns: dict[str, Any], name: str = "part-00000-a.parquet", ingested=None) -> Path:
    """Write one bronze file; adds _ingested_at/_source unless given."""
    table = pa.table(columns)
    n = table.num_rows
    if "_ingested_at" not in table.column_names and ingested is not False:
        stamps = ingested if isinstance(ingested, list) else [ingested or T0] * n
        table = table.append_column("_ingested_at", pa.array(stamps, pa.timestamp("us", tz="UTC")))
    if "_source" not in table.column_names and ingested is not False:
        table = table.append_column("_source", pa.array([SOURCE] * n))
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, target)
    return target


def run(job: dict[str, Any], *extra: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["--job-json", json.dumps(job, default=str), *extra], stop_session=False)
    lines = out.getvalue().strip().splitlines()
    return code, json.loads(lines[-1])


def job(src: Path, dst: Path, **sections: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "version": 1,
        "source": {"path": str(src)},
        "target": {"path": str(dst)},
        # Small and shared machines: two cores, a 1 GB driver (the first job starts the JVM).
        "engine_options": {"spark": dict(SPARK_OPTIONS)},
    }
    for key, value in sections.items():
        if key == "target":
            out["target"].update(value)
        elif key == "source":
            out["source"].update(value)
        else:
            out[key] = value
    return out


def read(path: Path, sort: list[str] | None = None) -> pa.Table:
    partitioning = ds.partitioning(flavor="hive")
    table = ds.dataset(
        str(path), format="parquet", partitioning=partitioning, ignore_prefixes=["_", "."]
    ).to_table()
    if sort:
        table = table.sort_by([(c, "ascending") for c in sort])
    return table


def rows(path: Path, sort: list[str] | None = None, drop=("_silver_processed_at",)) -> list[dict[str, Any]]:
    table = read(path, sort)
    keep = [c for c in table.column_names if c not in drop]
    return table.select(keep).to_pylist()
