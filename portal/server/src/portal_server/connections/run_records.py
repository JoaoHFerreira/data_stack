"""The record that a run left in the lake: its job, and the columns it wrote.

    s3://<lake>/_runs/silver/<domain>/<table>/<DAG run>/<run id>.json

A silver job keeps one per run (processors/SILVER_JOB_SPEC.md, "Run log"). Lineage asks for it when the files
of the repository do not say enough (connections/lineage.py). Address and key are the ones of the lake.

The name of each file of a table ends with the id of the run that wrote it. So the record is the one of the
run that made the table as it is now, and never just the newest one: a run may have failed, or left no record.
A record names hosts and users of databases: only column names and the time of the run go to the page.
"""

from __future__ import annotations

import json
import logging
import posixpath
import re
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from portal_server.connections import Json
from portal_server.connectors.object_store import LAKE_ERRORS, REFUSED, Store, away

log = logging.getLogger("portal_server")

DEADLINE = 4.0
"""Seconds for all tables together, after the lake has answered."""
MAX_BYTES = 1024 * 1024
RUN_OF_FILE = re.compile(r"-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.parquet")
BUCKET = re.compile(r"s3://[^/]+/")

# Why a record gives no answer: it follows the reason why the files give none.
NO_RECORD = "the run that wrote the table left no record"
BROKEN = "the record of the last run cannot be used"
NOT_ALLOWED = "the key of the portal may not read the records of the runs"
NOT_NOW = "the records of the runs cannot be read now"


@dataclass(frozen=True)
class Record:
    job: Json
    result: Json
    ended: datetime


class _NoRecordError(Exception):
    """Why there is none to use, for a person."""


class RunRecords:
    def __init__(self, store: Store) -> None:
        self._store = store

    def read(self, jobs: Mapping[str, Mapping[str, Any]]) -> dict[str, Record | str]:
        """Path of a table and its job -> the record of the run that wrote it, or why there is none."""
        if not jobs:
            return {}
        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="records")
        asked = {path: pool.submit(self._record, path, job["run_log"]) for path, job in jobs.items()}
        wait(asked.values(), timeout=DEADLINE)
        pool.shutdown(wait=False, cancel_futures=True)
        return {path: _answer(path, answer) for path, answer in asked.items()}

    def _record(self, path: str, run_log: Mapping[str, str]) -> Record:
        files = [info for info in self._store.files(path, recursive=True) if info.path.endswith(".parquet")]
        runs = {found[1] if (found := RUN_OF_FILE.search(info.base_name)) else "" for info in files}
        run = runs.pop() if len(runs) == 1 else ""
        # The records of all runs are below the part of the path that Airflow does not fill in.
        folder = posixpath.dirname(_without_bucket(run_log["path"]).partition("{{")[0] + "/")
        records = [info for info in self._store.files(folder, True) if info.base_name == f"{run}.json"]
        if not run or not records:
            raise _NoRecordError(NO_RECORD)
        if records[0].size > MAX_BYTES:
            raise _NoRecordError(BROKEN)
        with self._store.fs.open_input_file(records[0].path) as file:
            return _understood(file.read(), path, run)


def _answer(path: str, answer: Future[Record]) -> Record | str:
    if not answer.done() or answer.cancelled():
        return NOT_NOW
    error = answer.exception()
    if error is None:
        return answer.result()
    if isinstance(error, _NoRecordError):
        return str(error)
    if isinstance(error, LAKE_ERRORS):
        return NOT_ALLOWED if str(away(error)) == REFUSED else NOT_NOW
    log.error("run record of %s: unexpected", path, exc_info=error)
    return BROKEN


def _understood(text: bytes, path: str, run: str) -> Record:
    try:
        content = json.loads(text)
        job, result = content["job"], content["result"]
        about = (_without_bucket(job["target"]["path"]), result["status"], result["run_id"])
        ended = datetime.fromisoformat(result["finished_at"]).astimezone(UTC)
        # An older image did not list the columns.
        usable = about == (path, "ok", run) and all(_is_column(column) for column in result["columns"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise _NoRecordError(BROKEN) from None
    if not usable:
        raise _NoRecordError(BROKEN)
    return Record(job, result, ended)


def _is_column(column: Json) -> bool:
    texts = isinstance(column["name"], str) and isinstance(column["type"], str)
    return texts and isinstance(column["source"], str | None)


def _without_bucket(path: str) -> str:
    return BUCKET.sub("", path, count=1).rstrip("/")


def same_job(ran: Json, now: Mapping[str, Any]) -> bool:
    """Whether a run did what the job file says now.

    The name of the bucket is a setting of Airflow, and where a run reports about itself changes no column.
    """
    return bool(_comparable(ran) == _comparable(now))


def _comparable(value: Any, key: str = "") -> Any:
    if isinstance(value, Mapping):
        reports = {"": ("run_log",), "quality": ("results",)}.get(key, ())
        return {name: _comparable(item, name) for name, item in value.items() if name not in reports}
    return _without_bucket(value) if key == "path" and isinstance(value, str) else value
