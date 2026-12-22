"""The run record (spec "Run log"): the job and its result, one small file per run."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import botocore.exceptions

from duckdb_bronze.config import Job
from duckdb_bronze.storage import open_storage

if TYPE_CHECKING:
    from duckdb_bronze.runner import RunResult

log = logging.getLogger(__name__)


def record(job: Job, result: RunResult) -> dict[str, Any]:
    """``files`` stays out: a hive partition folder holds a value of a row, and records are kept."""
    line = {key: value for key, value in result.as_dict().items() if key != "files"}
    return {"job": job.document, "result": line}


def write(job: Job, result: RunResult) -> None:
    """Best effort: the data is already in place, so a failure here is only a warning."""
    if job.run_log is None:
        return
    text = json.dumps(record(job, result), ensure_ascii=False, default=str)
    try:
        storage = open_storage(job.run_log, job.target.s3)
        storage.write_text(f"{result.run_id}.json", text)
        log.info("run record: %s", storage.uri(f"{result.run_id}.json"))
    except (OSError, botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError) as exc:
        log.warning("the run record could not be written: %s: %s", type(exc).__name__, exc)
