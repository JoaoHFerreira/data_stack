"""What a result line says about its run and its columns, checked against the files of the run
(SILVER_JOB_SPEC.md, "Result" and "Run log").

The values differ in every run, so no golden file can hold them. Each function returns the
problems it finds, and an empty list when there are none.
"""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from . import canon

_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z")
_PROCESSED_AT = "_silver_processed_at"
# Arrow's names that differ from the result line's; a type in neither place must be reported as "other".
_TYPES = {
    "int8": "tinyint",
    "int16": "smallint",
    "int32": "int",
    "int64": "bigint",
    "uint8": "utinyint",
    "uint16": "usmallint",
    "uint32": "uint",
    "uint64": "ubigint",
    "bool": "boolean",
    "date32[day]": "date",
    "large_string": "string",
    "large_binary": "binary",
}
_SAME_NAME = ("string", "binary", "float", "double")


def result_type(kind: pa.DataType) -> str:
    if pa.types.is_decimal(kind):
        return f"decimal({kind.precision},{kind.scale})"
    if pa.types.is_timestamp(kind):
        return "timestamp"
    name = str(kind)
    return _TYPES.get(name) or (name if name in _SAME_NAME else "other")


def written_files(result: dict[str, Any], paths: dict[str, str]) -> list[str]:
    """The files of the run, target first."""
    quarantine = (result.get("quarantine") or {}).get("files") or []
    files = [os.path.join(paths["silver"], name) for name in result.get("files") or []]
    return files + [os.path.join(paths["quarantine"], name) for name in quarantine]


def problems(result: dict[str, Any], paths: dict[str, str]) -> list[str]:
    status, run_id = result.get("status"), result.get("run_id")
    if status == "invalid":
        return [] if run_id is None else ["an invalid job has no run"]
    if not _UUID.fullmatch(str(run_id)):
        return [f"run_id is not a uuid: {run_id}"]
    if not (result.get("started_at") and result.get("finished_at")):
        return ["a run without started_at and finished_at"]
    if status != "ok":
        return [f"{key} on a line without output" for key in ("processed_at", "columns") if key in result]
    files = written_files(result, paths)
    unnamed = [f"{os.path.basename(f)} is not named after run_id" for f in files if f"-{run_id}." not in f]
    return unnamed + _processed_at_problems(result, files) + _column_problems(result, paths)


def _stamps(path: str) -> set[str | None]:
    table = pq.ParquetFile(path).read()
    if _PROCESSED_AT not in table.column_names:
        return set()
    column = table.column(_PROCESSED_AT)
    return {canon.canonical(value, column.type) for value in column.to_pylist()}


def _processed_at_problems(result: dict[str, Any], files: list[str]) -> list[str]:
    declared = result.get("processed_at", "missing")
    in_rows = set().union(*(_stamps(path) for path in files))
    if declared is None:
        return ["processed_at is null, and rows have one"] if in_rows else []
    if not _STAMP.fullmatch(declared):
        return [f"processed_at has another format: {declared}"]
    # A merge rewrites the rows of earlier runs next to its own.
    others = in_rows - {declared}
    if in_rows and (declared not in in_rows or (others and result.get("mode") != "merge")):
        return [f"processed_at is {declared}, and the rows have {sorted(map(str, in_rows))}"]
    return []


def _column_problems(result: dict[str, Any], paths: dict[str, str]) -> list[str]:
    """Every file has the columns of the line, in order, without the ones of its folders."""
    found = []
    for name in result.get("files") or []:
        schema = pq.read_schema(os.path.join(paths["silver"], name))
        in_file = [[field.name, result_type(field.type)] for field in schema]
        folders = [segment.split("=", 1)[0] for segment in name.split("/")[:-1]]
        declared = [[c["name"], c["type"]] for c in result.get("columns", []) if c["name"] not in folders]
        if declared != in_file:
            found.append(f"columns are {declared}, and a file has {in_file}")
    return found


def record_problems(job: dict[str, Any], result: dict[str, Any], folder: str) -> list[str]:
    """``run_log``: the record of an `ok` or `failed` run holds the job and the line it printed,
    without file names; no other run has one."""
    path = os.path.join(folder, f"{result.get('run_id')}.json")
    if result.get("status") not in ("ok", "failed"):
        return ["a run with an error left a record"] if os.path.exists(path) else []
    if not os.path.isfile(path):
        return ["no record"]
    with open(path, encoding="utf-8") as handle:
        record = json.load(handle)
    line = copy.deepcopy(result)
    line.pop("files", None)
    (line.get("quarantine") or {}).pop("files", None)
    return [] if record == {"job": job, "result": line} else [f"the record is {json.dumps(record)[:2000]}"]
