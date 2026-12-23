"""Shared test helpers: write silver-shaped Parquet, run a job in-process, read the gold table."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from gold_duckdb.cli import main
from gold_duckdb.storage import TARGET_FILE


def silver(path: Path, columns: dict[str, Any], name: str = "part-00000-a.parquet") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path / name)
    return path


def job(tmp_path: Path, **sections: Any) -> dict[str, Any]:
    """Units per shop from the silver dataset `sales`; `sections` replace parts of the job."""
    return {
        "version": 1,
        "inputs": {"sales": {"path": str(tmp_path / "silver" / "sales")}},
        "query": "SELECT shop, CAST(sum(units) AS BIGINT) AS units FROM sales GROUP BY shop",
        "keys": ["shop"],
        "target": {"path": str(tmp_path / "gold" / "units")},
        **sections,
    }


def run(spec: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["--job-json", json.dumps(spec)])
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


def stored(folder: Path) -> list[dict[str, Any]]:
    """The folder of ``quality.results``, read as one table."""
    return pq.read_table(folder).to_pylist()


def gold(tmp_path: Path) -> list[dict[str, Any]]:
    """The rows of the target, without the audit column; the target must be exactly one file."""
    folder = tmp_path / "gold" / "units"
    assert [path.name for path in folder.iterdir()] == [TARGET_FILE]
    return pq.read_table(folder / TARGET_FILE).drop_columns(["_gold_processed_at"]).to_pylist()
