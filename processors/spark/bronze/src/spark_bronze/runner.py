"""One bronze run: start Spark, read the source, write the dataset, report the result."""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pyspark.sql import DataFrame, Observation, SparkSession
from pyspark.sql.functions import count, lit

from spark_bronze.errors import BronzeError, JobRuntimeError, describe
from spark_bronze.job import ENGINE, LAYER, Job
from spark_bronze.metadata import add_metadata_columns, ingestion_timestamp
from spark_bronze.reader import read_source
from spark_bronze.session import build_session
from spark_bronze.storage import HadoopFileSystem
from spark_bronze.writer import WriteSettings, check_target_empty, write_dataset

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunResult:
    rows: int
    target: str
    files: list[str]
    started_at: dt.datetime
    finished_at: dt.datetime
    run_id: str

    def as_dict(self) -> dict[str, Any]:
        """The result line of the contract (plus ``run_id``, the uuid in the file names)."""
        return {
            "status": "ok",
            "engine": ENGINE,
            "layer": LAYER,
            "rows": self.rows,
            "target": self.target,
            "files": self.files,
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "run_id": self.run_id,
        }


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(
    job: Job,
    environ: Mapping[str, str] | None = None,
    session_factory: Callable[[Job], SparkSession] = build_session,
) -> RunResult:
    """Run a validated job. Raises :class:`BronzeError` subclasses on failure."""
    started_at = ingestion_timestamp()
    run_id = str(uuid.uuid4())
    password = job.password(environ)  # a missing env var is an invalid job (exit 2), before any I/O

    log.info("run %s: %s -> %s (%s)", run_id, job.source.uri, job.target.path, job.target.mode)
    spark = _start(session_factory, job)
    try:
        rows, files = _extract(spark, job, password, run_id, started_at)
    except BronzeError:
        raise
    except Exception as exc:
        raise JobRuntimeError(describe(exc)) from exc
    finally:
        _stop(spark)
    finished_at = dt.datetime.now(dt.UTC)
    log.info(
        "wrote %d row(s) in %d file(s) in %.1fs", rows, len(files), (finished_at - started_at).total_seconds()
    )
    return RunResult(
        rows=rows,
        target=job.target.path,
        files=files,
        started_at=started_at,
        finished_at=finished_at,
        run_id=run_id,
    )


def _start(session_factory: Callable[[Job], SparkSession], job: Job) -> SparkSession:
    try:
        return session_factory(job)
    except BronzeError:
        raise
    except Exception as exc:
        raise JobRuntimeError(f"could not start Spark: {describe(exc)}") from exc


def _extract(
    spark: SparkSession, job: Job, password: str | None, run_id: str, ingested_at: dt.datetime
) -> tuple[int, list[str]]:
    target = job.target
    fs = HadoopFileSystem(spark, target.location.uri)
    if target.mode == "error_if_exists":
        check_target_empty(fs, target.location, target.path)

    df, _ = read_source(spark, job, password)
    df = prepare(df, job, ingested_at)

    # Counted while writing: the source is read exactly once.
    observation = Observation("spark_bronze")
    df = df.observe(observation, count(lit(1)).alias("rows"))
    settings = WriteSettings(
        mode=target.mode,
        compression=target.compression,
        partition_by=target.partition_by,
        max_records_per_file=job.spark.max_records_per_file,
    )
    files = write_dataset(df, fs, target.location, settings, run_id)
    return int(observation.get.get("rows", 0)), files


def prepare(df: DataFrame, job: Job, ingested_at: dt.datetime) -> DataFrame:
    """Metadata columns, partition column check and ``coalesce``, before writing."""
    if job.target.add_metadata_columns:
        df = add_metadata_columns(df, job.source.uri, ingested_at)
    missing = [column for column in job.target.partition_by if column not in df.columns]
    if missing:
        raise JobRuntimeError(
            f"target.partition_by: column(s) {', '.join(missing)} not in the result "
            f"(columns: {', '.join(df.columns)})"
        )
    if job.spark.coalesce:
        df = df.coalesce(job.spark.coalesce)
    return df


def _stop(spark: SparkSession) -> None:
    try:
        spark.stop()
    except Exception as exc:  # noqa: BLE001 - never hide the run's own outcome  # pragma: no cover
        log.warning("stopping Spark failed: %s", exc)
