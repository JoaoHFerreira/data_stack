"""Run one gold job: register the inputs, run the query, check the result, replace the table."""

from __future__ import annotations

import datetime as _dt
import logging
import uuid
from typing import Any

import duckdb
import pyarrow as pa

from .errors import JobRuntimeError, QualityGateError
from .results import Run, result_table
from .spec import PROCESSED_AT, Job, Rule
from .storage import TARGET_FILE, Storage

log = logging.getLogger(__name__)

ENGINE = "duckdb"
RESULT = "__g_result"
_TIMESTAMP = pa.timestamp("us", tz="UTC")
_TYPES = ("VARCHAR", "INTEGER", "BIGINT", "DOUBLE", "DECIMAL", "BOOLEAN", "DATE", "TIMESTAMP")


def ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value: Any) -> str:
    """A SQL literal; DuckDB converts a quoted one to the type of the column it meets."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def violations_sql(rule: Rule) -> str:
    """A query that counts the rows that break ``rule`` (SILVER_JOB_SPEC.md, Quality: Rules)."""
    if rule.type == "unique":
        columns = ", ".join(ident(c) for c in rule.columns)
        complete = " AND ".join(f"{ident(c)} IS NOT NULL" for c in rule.columns)
        repeated = (
            f"SELECT count(*) AS n FROM {RESULT} WHERE {complete} GROUP BY {columns} HAVING count(*) > 1"
        )
        return f"SELECT coalesce(sum(n), 0) FROM ({repeated})"
    return f"SELECT count(*) FROM {RESULT} WHERE {_violation(rule)}"


def _violation(rule: Rule) -> str:
    if rule.type == "expression":
        return f"NOT ({rule.expression})"
    if rule.type == "not_null":
        return " OR ".join(f"{ident(c)} IS NULL" for c in rule.columns)
    column = ident(rule.columns[0])
    if rule.type == "regex":
        return f"NOT regexp_matches({column}, {literal(rule.pattern)})"
    if rule.type == "accepted_values":
        return f"{column} NOT IN ({', '.join(literal(v) for v in rule.values)})"
    return " OR ".join(_bound_checks(rule, column))


def _bound_checks(rule: Rule, column: str) -> list[str]:
    below, above = ("<", ">") if rule.inclusive else ("<=", ">=")
    checks = [] if rule.min is None else [f"{column} {below} {literal(rule.min)}"]
    return checks if rule.max is None else [*checks, f"{column} {above} {literal(rule.max)}"]


class Pipeline:
    def __init__(self, job: Job, started: _dt.datetime):
        self.job = job
        self.started = started
        self.target = Storage(job.target, job.s3)
        self.report: dict[str, Any] = {}
        self.con = duckdb.connect(":memory:")
        self.con.execute("SET TimeZone = 'UTC'")
        # The query can only read the declared inputs: no files, no network, no Python variables.
        self.con.execute("SET python_enable_replacements = false")
        self.con.execute("SET enable_external_access = false")
        self.con.execute("SET lock_configuration = true")

    def close(self) -> None:
        self.con.close()

    def run(self) -> dict[str, Any]:
        self._refuse_foreign_files()
        self._register_inputs()
        self._execute(f"CREATE TEMP TABLE {RESULT} AS\n{self.job.query}")
        self._check_columns()
        try:
            self._check_quality()
        except QualityGateError as gate:
            self._store_failed_result(gate)
            raise
        table = self._result_table()
        # Before the table, not after it: when the result cannot be stored, the job fails and the
        # previous table is still there.
        self._store_result()
        self.target.write_file(TARGET_FILE, table, self.job.compression)
        self.report["files"] = [TARGET_FILE]
        return self.report

    def _store_result(self, error: str | None = None) -> None:
        """Keep what every rule found (``quality.results``); ``error`` is the gate's message."""
        results = self.job.results
        if results is None:
            return
        run = Run(results.run_id or str(uuid.uuid4()), self.started, ENGINE, self.job.target.uri)
        found = result_table(run, self.report, error)
        Storage(results.location, self.job.s3).write_file(run.file_name, found, self.job.compression)
        log.info("stored the result of %d rule(s) in %s/%s", len(found), results.location.uri, run.file_name)

    def _store_failed_result(self, gate: QualityGateError) -> None:
        """The job has failed already: a result that cannot be stored only adds to its message."""
        try:
            self._store_result(str(gate))
        except Exception as exc:
            log.debug("storing the result failed", exc_info=True)
            message = f"{gate}; its result could not be stored: {exc}"
            raise QualityGateError(message, gate.report) from exc

    def _refuse_foreign_files(self) -> None:
        """Readers take every Parquet file of the folder, so another file would add its rows."""
        foreign = [name for name in self.target.list_parquet() if name != TARGET_FILE]
        if foreign:
            raise JobRuntimeError(
                f"target {self.job.target.uri} holds files this job did not write: {', '.join(foreign[:3])}"
            )

    def _register_inputs(self) -> None:
        self.report["inputs"] = {}
        for name, location in self.job.inputs.items():
            dataset = Storage(location, self.job.s3).dataset()
            self.con.register(name, dataset)
            rows = dataset.count_rows()
            self.report["inputs"][name] = {"path": location.uri, "rows": rows}
            log.info("input %s: %d row(s) at %s", name, rows, location.uri)

    def _execute(self, statement: str) -> duckdb.DuckDBPyConnection:
        try:
            return self.con.execute(statement)
        except (duckdb.Error, pa.ArrowException, OSError) as exc:
            raise JobRuntimeError(f"DuckDB: {exc}".split("\nLINE")[0]) from exc

    def _scalar(self, statement: str) -> int:
        return int(self._execute(statement).fetchall()[0][0])

    def _check_columns(self) -> None:
        columns = {row[0]: row[1] for row in self._execute(f"DESCRIBE {RESULT}").fetchall()}
        if PROCESSED_AT in columns:
            raise JobRuntimeError(f"the query returns {PROCESSED_AT}, which this processor adds")
        missing = [key for key in self.job.keys if key not in columns]
        if missing:
            raise JobRuntimeError(f"keys: the query returns no column {', '.join(missing)}")
        for name, kind in columns.items():
            if kind.endswith("[]") or not kind.startswith(_TYPES):
                raise JobRuntimeError(f"column {name} has type {kind}; cast it in the query")

    def _check_quality(self) -> None:
        rows = self._scalar(f"SELECT count(*) FROM {RESULT}")
        self.report["rows_out"] = rows
        quality = [
            {"rule": rule.name, "action": rule.action, "violations": self._scalar(violations_sql(rule))}
            for rule in self.job.rules
        ]
        self.report["quality"] = quality
        problems = [
            f"{entry['rule']} (action fail): {entry['violations']} violations"
            for entry in quality
            if entry["violations"] and entry["action"] == "fail"
        ]
        if rows == 0 and not self.job.allow_empty:
            problems.append("the result has no rows (quality.allow_empty is false)")
        if problems:
            raise QualityGateError(f"quality gate failed: {'; '.join(problems)}", self.report)

    def _result_table(self) -> pa.Table:
        keys = ", ".join(ident(key) for key in self.job.keys)
        table = self.con.sql(f"SELECT * FROM {RESULT} ORDER BY {keys}").to_arrow_table()
        schema = pa.schema(
            [pa.field(f.name, _TIMESTAMP if pa.types.is_timestamp(f.type) else f.type) for f in table.schema]
        )
        stamp = pa.array([self.started] * table.num_rows, _TIMESTAMP)
        return table.cast(schema).append_column(PROCESSED_AT, stamp)
