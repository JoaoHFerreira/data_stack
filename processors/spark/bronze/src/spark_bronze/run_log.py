"""The run record (spec "Run log"): the job and its result, one small file per run."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from spark_bronze.errors import describe
from spark_bronze.job import Job
from spark_bronze.storage import HadoopFileSystem

if TYPE_CHECKING:
    from pyspark.sql import SparkSession

    from spark_bronze.runner import RunResult

log = logging.getLogger(__name__)


def record(job: Job, result: RunResult) -> dict[str, Any]:
    """``files`` stays out: a hive partition folder holds a value of a row, and records are kept."""
    line = {key: value for key, value in result.as_dict().items() if key != "files"}
    return {"job": job.document, "result": line}


def write(spark: SparkSession, job: Job, result: RunResult) -> None:
    """Best effort: the data is already in place, so a failure here is only a warning."""
    if job.run_log is None:
        return
    path = job.run_log.child(f"{result.run_id}.json")
    try:
        text = json.dumps(record(job, result), ensure_ascii=False, default=str)
        HadoopFileSystem(spark, job.run_log.uri).write_text(path, text)
        log.info("run record: %s", path)
    except Exception as exc:  # noqa: BLE001 - Java exceptions have no common Python class
        log.warning("the run record could not be written: %s", describe(exc))
