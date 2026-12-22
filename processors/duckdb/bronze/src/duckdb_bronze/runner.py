"""Run a validated job: source -> staging -> final files -> (overwrite) delete old files."""

from __future__ import annotations

import logging
import os
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import botocore.exceptions
import duckdb

from duckdb_bronze import ENGINE, LAYER, projection, redact, run_log, writer
from duckdb_bronze.config import Job
from duckdb_bronze.engine import connect
from duckdb_bronze.errors import BronzeError, JobRuntimeError
from duckdb_bronze.extensions import ExtensionError
from duckdb_bronze.sources import get_source
from duckdb_bronze.storage import Storage, open_storage

log = logging.getLogger(__name__)

# errors turned into exit code 1 with a clean message (anything else is a bug: traceback)
_RUNTIME_ERRORS = (
    duckdb.Error,
    OSError,
    ExtensionError,
    botocore.exceptions.BotoCoreError,
    botocore.exceptions.ClientError,
)


@dataclass(frozen=True)
class RunResult:
    rows: int
    target: str
    files: list[str]
    started_at: datetime
    finished_at: datetime
    run_id: str
    ingested_at: datetime | None  # None without the metadata columns
    columns: list[projection.Column]

    def as_dict(self) -> dict[str, object]:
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
            "ingested_at": self.ingested_at and self.ingested_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "columns": [{"name": column.name, "type": column.result_type} for column in self.columns],
        }


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_password(job: Job) -> str | None:
    name = job.source.password_env
    if name is None:
        return None
    value = os.environ.get(name)
    if value is None:
        raise JobRuntimeError(f"environment variable {name} (source.password_env) is not set")
    redact.register(value)
    return value


def run(job: Job) -> RunResult:
    """Execute ``job``. Raises :class:`BronzeError` subclasses on failure."""
    result = BronzeRun(job).execute()
    run_log.write(job, result)
    return result


class BronzeRun:
    """One execution of a validated job, identified by its run id."""

    def __init__(self, job: Job) -> None:
        self._job = job
        self._started = datetime.now(UTC)
        self._run_id = str(uuid.uuid4())
        self._ingested_at = self._started if job.target.add_metadata_columns else None
        self._columns: list[projection.Column] = []

    def execute(self) -> RunResult:
        password = resolve_password(self._job)
        self._log_ignored_settings()
        try:
            rows, files = self._extract_in_scratch_directory(password)
        except BronzeError:
            raise
        except _RUNTIME_ERRORS as exc:
            raise JobRuntimeError(redact.redact(f"{type(exc).__name__}: {exc}")) from exc
        return RunResult(
            rows=rows,
            target=self._job.target.path,
            files=files,
            started_at=self._started,
            finished_at=datetime.now(UTC),
            run_id=self._run_id,
            ingested_at=self._ingested_at,
            columns=self._columns,
        )

    def _log_ignored_settings(self) -> None:
        if self._job.other_engines:
            log.info("ignoring engine_options for: %s", ", ".join(self._job.other_engines))
        if self._job.source.fetch_size is not None:
            log.info(
                "fetch_size %d is a hint only: DuckDB streams rows in 2048-row vectors and its "
                "memory is bounded by memory_limit",
                self._job.source.fetch_size,
            )

    def _extract_in_scratch_directory(self, password: str | None) -> tuple[int, list[str]]:
        with tempfile.TemporaryDirectory(prefix="duckdb-bronze-") as spill:
            con = connect(self._job.duckdb, spill)
            try:
                return self._extract(con, password)
            finally:
                con.close()

    def _extract(self, con: duckdb.DuckDBPyConnection, password: str | None) -> tuple[int, list[str]]:
        job = self._job
        source = get_source(job.source, job.duckdb, password)
        storage = open_storage(job.target.location, job.target.s3)

        log.info("connecting to %s", job.source.uri)
        source.attach(con)
        storage.configure_duckdb(con)

        existing = storage.list_files()
        if job.target.mode == "error_if_exists" and existing:
            raise JobRuntimeError(
                f"target {job.target.path} already holds {len(existing)} file(s) (mode error_if_exists)"
            )

        select_sql = self._select_sql(con, source.relation_sql(con))
        rows, files = self._write_and_publish(con, select_sql, storage)
        if job.target.mode == "overwrite" and existing:
            log.info("overwrite: deleting %d previous file(s)", len(existing))
            storage.delete(existing)
        return rows, files

    def _select_sql(self, con: duckdb.DuckDBPyConnection, relation: str) -> str:
        target = self._job.target
        columns = projection.describe(con, relation)
        select_sql = projection.build_select(
            relation,
            columns,
            ingested_at=self._ingested_at,
            source_uri=self._job.source.uri,
            partition_by=target.partition_by,
        )
        log.info("source has %d column(s); writing %s (mode %s)", len(columns), target.path, target.mode)
        log.debug("select: %s", select_sql)
        self._columns = projection.describe(con, select_sql)
        return select_sql

    def _write_and_publish(
        self, con: duckdb.DuckDBPyConnection, select_sql: str, storage: Storage
    ) -> tuple[int, list[str]]:
        """Write into a hidden staging directory, then move the files to their final names."""
        staging = writer.staging_dir(self._run_id)
        parquet_writer = writer.ParquetWriter(con, storage, self._job.target, self._job.duckdb)
        clock = time.monotonic()
        try:
            rows, staged = parquet_writer.write(select_sql, staging)
            log.info("wrote %d row(s) in %d file(s) in %.1fs", rows, len(staged), time.monotonic() - clock)
            moves = writer.final_names(staged, self._run_id)
            storage.move_many([(f"{staging}/{src}", dst) for src, dst in moves])
        finally:
            storage.remove_tree(staging)
        return rows, [dst for _, dst in moves]
