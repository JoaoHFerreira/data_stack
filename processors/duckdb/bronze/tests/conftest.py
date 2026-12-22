"""Helpers shared by the unit and integration suites."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.dataset as ds
import pytest

from duckdb_bronze import redact
from duckdb_bronze.cli import main

PART_NAME = re.compile(
    r"^part-(\d{5})-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.parquet$"
)


@dataclass
class CliRun:
    code: int
    stdout: str
    stderr: str

    @property
    def result(self) -> dict[str, Any]:
        lines = self.stdout.strip().splitlines()
        assert lines, f"no stdout; stderr:\n{self.stderr}"
        parsed: dict[str, Any] = json.loads(lines[-1])
        return parsed


RunCli = Callable[..., CliRun]


@pytest.fixture
def run_cli(capsys: pytest.CaptureFixture[str]) -> RunCli:
    """Run the CLI in-process: ``run_cli(job_dict)`` or ``run_cli(args=[...])``."""

    def _run(job: dict[str, Any] | None = None, *, args: list[str] | None = None) -> CliRun:
        argv = args if args is not None else ["--job-json", json.dumps(job)]
        code = main(argv)
        out, err = capsys.readouterr()
        return CliRun(code, out, err)

    return _run


@pytest.fixture(autouse=True)
def _forget_secrets() -> Iterator[None]:
    yield
    redact.clear()


def read_dataset(path: str | Path, filesystem: Any = None) -> pa.Table:
    """Read a bronze dataset like a reader would (hive partitions, '_'/'.' files ignored)."""
    dataset = ds.dataset(str(path), format="parquet", partitioning="hive", filesystem=filesystem)
    return dataset.to_table()


def assert_part_names(files: list[str]) -> str:
    """Spec naming, one run uuid, indexes 0..n-1. Returns the run uuid."""
    matches = [PART_NAME.match(Path(f).name) for f in files]
    assert all(matches), files
    run_ids = {m.group(2) for m in matches if m}
    assert len(run_ids) == 1, files
    assert sorted(int(m.group(1)) for m in matches if m) == list(range(len(files)))
    return run_ids.pop()


def local_files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


ARROW_TO_RESULT = {
    "int8": "tinyint", "int16": "smallint", "int32": "int", "int64": "bigint",
    "uint8": "utinyint", "uint16": "usmallint", "uint32": "uint", "uint64": "ubigint",
    "float": "float", "double": "double", "bool": "boolean", "string": "string",
    "binary": "binary", "date32[day]": "date",
    "timestamp[us]": "timestamp", "timestamp[us, tz=UTC]": "timestamp",
}  # fmt: skip


def written_columns(schema: pa.Schema) -> list[dict[str, str]]:
    """The ``columns`` a result line must have for a Parquet file with this schema."""

    def name(kind: pa.DataType) -> str:
        if pa.types.is_decimal(kind):
            return f"decimal({kind.precision},{kind.scale})"
        return ARROW_TO_RESULT[str(kind)]

    return [{"name": field.name, "type": name(field.type)} for field in schema]
