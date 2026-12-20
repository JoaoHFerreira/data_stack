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

from duckdb_bronze import ENGINE, LAYER, projection, redact, writer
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
    started = datetime.now(UTC)
    run_id = str(uuid.uuid4())
    password = resolve_password(job)
    if job.other_engines:
        log.info("ignoring engine_options for: %s", ", ".join(job.other_engines))
    if job.source.fetch_size is not None:
        log.info(
            "fetch_size %d is a hint only: DuckDB streams rows in 2048-row vectors and its "
            "memory is bounded by memory_limit",
            job.source.fetch_size,
        )
    try:
        with tempfile.TemporaryDirectory(prefix="duckdb-bronze-") as spill:
            con = connect(job.duckdb, spill)
            try:
                rows, files = _extract(con, job, run_id, started, password)
            finally:
                con.close()
    except BronzeError:
        raise
    except _RUNTIME_ERRORS as exc:
        raise JobRuntimeError(redact.redact(f"{type(exc).__name__}: {exc}")) from exc
    return RunResult(rows, job.target.path, files, started, datetime.now(UTC))


def _extract(
    con: duckdb.DuckDBPyConnection, job: Job, run_id: str, started: datetime, password: str | None
) -> tuple[int, list[str]]:
    source = get_source(job.source, job.duckdb, password)
    storage = open_storage(job.target)

    log.info("connecting to %s", job.source.uri)
    source.attach(con)
    storage.configure_duckdb(con)

    existing = storage.list_files()
    if job.target.mode == "error_if_exists" and existing:
        raise JobRuntimeError(
            f"target {job.target.path} already holds {len(existing)} file(s) (mode error_if_exists)"
        )

    relation = source.relation_sql(con)
    columns = projection.describe(con, relation)
    select_sql = projection.build_select(
        relation,
        columns,
        ingested_at=started if job.target.add_metadata_columns else None,
        source_uri=job.source.uri,
        partition_by=job.target.partition_by,
    )
    log.info(
        "source has %d column(s); writing %s (mode %s)",
        len(columns),
        job.target.path,
        job.target.mode,
    )
    log.debug("select: %s", select_sql)

    rows, files = _write_and_publish(con, select_sql, storage, job, run_id)
    if job.target.mode == "overwrite" and existing:
        log.info("overwrite: deleting %d previous file(s)", len(existing))
        storage.delete(existing)
    return rows, files


def _write_and_publish(
    con: duckdb.DuckDBPyConnection, select_sql: str, storage: Storage, job: Job, run_id: str
) -> tuple[int, list[str]]:
    """Write into a hidden staging directory, then move the files to their final names."""
    staging = writer.staging_dir(run_id)
    clock = time.monotonic()
    try:
        rows, staged = writer.write(con, select_sql, storage, staging, job.target, job.duckdb)
        log.info(
            "wrote %d row(s) in %d file(s) in %.1fs", rows, len(staged), time.monotonic() - clock
        )
        moves = writer.final_names(staged, run_id)
        storage.move_many([(f"{staging}/{src}", dst) for src, dst in moves])
    finally:
        storage.remove_tree(staging)
    return rows, [dst for _, dst in moves]
