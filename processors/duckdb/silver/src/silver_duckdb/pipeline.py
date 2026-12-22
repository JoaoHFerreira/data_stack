"""The silver pipeline on DuckDB: read -> curate -> validate -> deduplicate -> write.

Intermediate results are DuckDB temporary tables (DuckDB spills them to
``temp_directory`` when they do not fit in ``memory_limit``), so every count and every
output (silver, quarantine, merge) reads the curated data once instead of re-reading
bronze. The step order is the one of SILVER_JOB_SPEC.md, "Pipeline".
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import duckdb
import pyarrow as pa

from . import sqlgen as q
from .errors import JobRuntimeError, QualityGateError
from .plan import (
    BINARY,
    BOOLEAN,
    DATE,
    DECIMAL,
    FLOAT,
    INTEGER,
    OTHER,
    STRING,
    TIMESTAMP,
    Column,
    InputColumn,
    Plan,
    build_plan,
)
from .results import Run, result_file
from .spec import PROCESSED_AT, RECORD_HASH, REJECTION_REASON, Job, options_validator
from .storage import Storage
from .writer import DatasetWriter, FileOptions, WriteResult, check_error_if_exists, commit, existing_files

log = logging.getLogger(__name__)

ENGINE = "duckdb"
OPTIONS = options_validator(
    {
        "threads": ("int", None),
        "memory_limit": ("str", None),
        "temp_directory": ("str", None),
        "max_rows_per_file": ("int", None),
        "row_group_size": ("int", None),
    }
)
BATCH_ROWS = 64 * 1024


@dataclass
class Counts:
    rows_in: int = 0
    rows_filtered: int = 0
    rows_deduplicated: int = 0
    rows_rejected: int = 0
    rows_quarantined: int = 0
    rows_out: int = 0


_CATEGORY_TESTS = (
    (STRING, (pa.types.is_string, pa.types.is_large_string, pa.types.is_string_view)),
    (INTEGER, (pa.types.is_integer,)),
    (FLOAT, (pa.types.is_floating,)),
    (DECIMAL, (pa.types.is_decimal,)),
    (BOOLEAN, (pa.types.is_boolean,)),
    (DATE, (pa.types.is_date,)),
    (TIMESTAMP, (pa.types.is_timestamp,)),
    (BINARY, (pa.types.is_binary, pa.types.is_large_binary, pa.types.is_fixed_size_binary)),
)


def input_column(field: pa.Field) -> InputColumn:
    arrow_type = field.type
    category = next(
        (name for name, tests in _CATEGORY_TESTS if any(test(arrow_type) for test in tests)), OTHER
    )
    if category == DECIMAL:
        return InputColumn(
            field.name, DECIMAL, arrow_type.precision, arrow_type.scale, detail=str(arrow_type)
        )
    return InputColumn(field.name, category, detail=str(arrow_type))


# The type names of the result line that are not DuckDB's own; a type in neither place is "other".
RESULT_TYPES = {
    "integer": "int",
    "uinteger": "uint",
    "varchar": "string",
    "blob": "binary",
    "timestamp with time zone": "timestamp",
}
SAME_NAME_TYPES = frozenset(
    (
        "tinyint",
        "smallint",
        "bigint",
        "utinyint",
        "usmallint",
        "ubigint",
        "float",
        "double",
        "boolean",
        "date",
        "timestamp",
    )
)


def result_type(duckdb_type: str) -> str:
    """The type name of the result line (spec "Result") for a type as DuckDB prints it."""
    name = duckdb_type.lower()
    if name.startswith("decimal("):
        return name if name.endswith(")") else "other"
    return RESULT_TYPES.get(name) or (name if name in SAME_NAME_TYPES else "other")


def _count_true(condition: str) -> str:
    return f"sum(CASE WHEN {condition} THEN 1 ELSE 0 END)"


class StageQuery:
    """Steps 1-5 as three nested SELECTs: clean, then cast, then defaults and cast-failure flags."""

    def __init__(self, job: Job, plan: Plan, inputs: dict[str, InputColumn]):
        self.job = job
        self.plan = plan
        self.inputs = inputs
        self.cast_level: list[str] = []
        self.default_level: list[str] = []

    def sql(self) -> str:
        for index, column in enumerate(self.plan.columns):
            self._add_column(index, column)
        lineage = [q.ident(n) for n in self.plan.lineage]
        cast_level = ", ".join(self.cast_level + lineage)
        default_level = ", ".join(self.default_level + lineage)
        clean_level = ", ".join(self._clean_level())
        return (
            f"SELECT {default_level} FROM (SELECT {cast_level} "
            f"FROM (SELECT {clean_level} FROM ({self._source()})))"
        )

    def _source(self) -> str:
        source = "SELECT * FROM __s_bronze"
        if self.job.source.where:
            source += f" WHERE ({self.job.source.where})"
        return source

    def _clean_level(self) -> list[str]:
        nulls = self.job.transform.null_values
        cleaned = [
            f"{q.clean(q.ident(c.source), c.name, self.plan, nulls)} AS {q.ident(c.name)}"
            for c in self.plan.columns
        ]
        return cleaned + [f"{self._lineage_value(name)} AS {q.ident(name)}" for name in self.plan.lineage]

    def _lineage_value(self, name: str) -> str:
        if name == "_ingested_at" and self.inputs[name].category == TIMESTAMP:
            return f"CAST({q.ident(name)} AS TIMESTAMPTZ)"
        return q.ident(name)

    def _default_sql(self, column: Column) -> str | None:
        default = self.plan.defaults.get(column.name)
        if default is None or column.silver_type is None:
            return None
        return q.literal(default, column.silver_type)

    def _add_column(self, index: int, column: Column) -> None:
        name = q.ident(column.name)
        default_sql = self._default_sql(column)
        if column.cast is None:
            self.cast_level.append(f"{q.passthrough(column, name)} AS {name}")
            value = name if default_sql is None else f"coalesce({name}, {default_sql})"
            self.default_level.append(f"{value} AS {name}")
            return
        typed, raw = f"__s_v{index}", f"__s_r{index}"
        self.cast_level += [f"{q.cast(column, name)} AS {typed}", f"{name} AS {raw}"]
        failed = f"({raw} IS NOT NULL AND {typed} IS NULL)"
        self.default_level += [
            f"{self._cast_value(typed, failed, default_sql)} AS {name}",
            f"{failed} AS __s_cf{index}",
        ]

    def _cast_value(self, typed: str, failed: str, default_sql: str | None) -> str:
        if default_sql is None:
            return typed
        filled = f"coalesce({typed}, {default_sql})"
        # A default never hides a cast failure unless the policy turns failures into NULL.
        if self.job.quality.on_cast_error == "null":
            return filled
        return f"CASE WHEN {failed} THEN NULL ELSE {filled} END"


class Pipeline:
    def __init__(self, job: Job, run_id: str, started_at: _dt.datetime):
        self.job = job
        self.run_id = run_id
        self.started_at = started_at
        self.options = job.engine_options
        self.counts = Counts()
        self.quality: list[dict[str, Any]] = []
        self.con = self._connect()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        config = {}
        if self.options.get("threads"):
            config["threads"] = self.options["threads"]
        if self.options.get("memory_limit"):
            config["memory_limit"] = self.options["memory_limit"]
        if self.options.get("temp_directory"):
            config["temp_directory"] = self.options["temp_directory"]
        con = duckdb.connect(database=":memory:", config=config)
        con.execute("SET TimeZone = 'UTC'")
        return con

    def sql(self, statement: str) -> duckdb.DuckDBPyConnection:
        try:
            return self.con.execute(statement)
        except duckdb.Error as exc:
            raise JobRuntimeError(f"DuckDB: {exc}".split("\nLINE")[0]) from exc

    def scalar(self, statement: str) -> Any:
        return self.sql(statement).fetchall()[0][0]

    def run(self) -> dict[str, Any]:
        job = self.job
        source = Storage(job.source.location, job.source.s3)
        files = source.list_data_files()
        if not files:
            raise JobRuntimeError(f"source path has no parquet files: {job.source.location.uri}")
        dataset, schema, _ = source.dataset(files)
        log.info("bronze: %d file(s), %d column(s) at %s", len(files), len(schema), job.source.location.uri)
        self.con.register("__s_bronze", dataset)
        inputs = [input_column(f) for f in schema]
        plan = build_plan(job, inputs)
        self.plan = plan

        self._stage(plan, {c.name: c for c in inputs})
        self._evaluate(plan)
        self._deduplicate(plan)
        self._unique(plan)
        try:
            self._gates()
        except QualityGateError as gate:
            self._store_failed_result(gate)
            raise
        return self._write(plan)

    def _stage(self, plan: Plan, inputs: dict[str, InputColumn]) -> None:
        self.sql(f"CREATE TEMP TABLE __s_stage AS {StageQuery(self.job, plan, inputs).sql()}")
        self.counts.rows_in = self.scalar("SELECT count(*) FROM __s_stage")
        log.info("read %d row(s)", self.counts.rows_in)

    def _evaluate(self, plan: Plan) -> None:
        job = self.job
        policy = job.quality.on_cast_error
        cast_flags = [f"__s_cf{i}" for i, c in enumerate(plan.columns) if c.cast is not None]
        names = [f"cast_failed:{c.name}" for c in plan.columns if c.cast is not None]
        actions = [policy] * len(cast_flags)

        condition = " AND ".join(f"coalesce(({f}), FALSE)" for f in job.transform.filters) or "TRUE"
        if policy != "null" and cast_flags:
            condition = f"({condition}) OR {' OR '.join(cast_flags)}"

        rule_exprs = []
        for j, rule in enumerate(job.quality.row_rules):
            rule_exprs.append(f"{q.violation(rule, plan)} AS __s_rv{j}")
            names.append(rule.name)
            actions.append(rule.action)
        flags = cast_flags + [f"__s_rv{j}" for j in range(len(job.quality.row_rules))]
        self.row_flags = list(zip(flags, names, actions, strict=False))

        selected = ", ".join(["*", *rule_exprs])
        inner = f"SELECT {selected} FROM __s_stage WHERE {condition}"
        self.sql(
            f"CREATE TEMP TABLE __s_eval AS SELECT *, {q.severity(flags, actions)} AS __s_sev, "
            f"{q.reasons(flags, names)} AS __s_reason FROM ({inner})"
        )
        totals = ["count(*)", _count_true("__s_sev IN (2, 3)"), _count_true("__s_sev = 3")]
        totals += [_count_true(flag) for flag in flags]
        row = self._totals(totals, "__s_eval")
        evaluated = row[0]
        self.counts.rows_filtered = self.counts.rows_in - evaluated
        self.counts.rows_rejected = int(row[1] or 0)
        self.counts.rows_quarantined = int(row[2] or 0)
        self._record_violations(self.row_flags, row[3:])
        log.info(
            "filters removed %d row(s); row rules rejected %d (%d quarantined)",
            self.counts.rows_filtered,
            self.counts.rows_rejected,
            self.counts.rows_quarantined,
        )

    def _deduplicate(self, plan: Plan) -> None:
        dedup = self.job.deduplicate
        kept = "SELECT * FROM __s_eval WHERE __s_sev NOT IN (2, 3)"
        before = self.scalar(f"SELECT count(*) FROM ({kept})")
        if dedup is None:
            self.sql(f"CREATE TEMP VIEW __s_dedup AS {kept}")
            return
        rest = [c for c in plan.flow_names if c not in dedup.order_by]
        order = q.order_terms(list(dedup.order_by) + rest, dedup.keep)
        keys = ", ".join(q.ident(k) for k in dedup.keys)
        self.sql(
            "CREATE TEMP TABLE __s_dedup AS SELECT * EXCLUDE (__s_rn) FROM ("
            f"SELECT *, row_number() OVER (PARTITION BY {keys} ORDER BY {', '.join(order)}) AS __s_rn "
            f"FROM ({kept})) WHERE __s_rn = 1"
        )
        after = self.scalar("SELECT count(*) FROM __s_dedup")
        self.counts.rows_deduplicated = before - after
        log.info("deduplicate removed %d row(s)", self.counts.rows_deduplicated)

    def _unique(self, plan: Plan) -> None:
        rules = self.job.quality.unique_rules
        if not rules:
            self.sql(
                "CREATE TEMP VIEW __s_final AS "
                "SELECT *, 0 AS __s_sev2, __s_reason AS __s_reason2 FROM __s_dedup"
            )
            self.unique_flags = []
        else:
            exprs = [f"{q.unique_violation(rule)} AS __s_u{k}" for k, rule in enumerate(rules)]
            flags = [f"__s_u{k}" for k in range(len(rules))]
            names = [r.name for r in rules]
            actions = [r.action for r in rules]
            self.unique_flags = list(zip(flags, names, actions, strict=False))
            self.sql(
                f"CREATE TEMP TABLE __s_final AS SELECT *, {q.severity(flags, actions)} AS __s_sev2, "
                f"{q.reasons(flags, names, prefix='__s_reason')} AS __s_reason2 "
                f"FROM (SELECT *, {', '.join(exprs)} FROM __s_dedup)"
            )
        totals = [_count_true("__s_sev2 IN (2, 3)"), _count_true("__s_sev2 = 3")]
        totals.append(_count_true("__s_sev2 NOT IN (2, 3)"))
        totals += [_count_true(flag) for flag, _, _ in self.unique_flags]
        row = self._totals(totals, "__s_final")
        self.counts.rows_rejected += int(row[0] or 0)
        self.counts.rows_quarantined += int(row[1] or 0)
        self.counts.rows_out = int(row[2] or 0)
        self._record_violations(self.unique_flags, row[3:])

    def _totals(self, aggregates: list[str], table: str) -> tuple[Any, ...]:
        return self.sql(f"SELECT {', '.join(aggregates)} FROM {table}").fetchall()[0]

    def _record_violations(self, flags: list[tuple[str, str, str]], counts: Sequence[Any]) -> None:
        for (_flag, name, action), count in zip(flags, counts, strict=False):
            self.quality.append({"rule": name, "action": action, "violations": int(count or 0)})

    def _gates(self) -> None:
        quality = self.job.quality
        failing = [e for e in self.quality if e["action"] == "fail" and e["violations"] > 0]
        if failing:
            detail = "; ".join(f"{e['rule']} (action fail): {e['violations']} violation(s)" for e in failing)
            raise QualityGateError(f"quality gate failed: {detail}", self.report())
        rejected, rows_in = self.counts.rows_rejected, self.counts.rows_in
        if quality.max_rejected_rows is not None and rejected > quality.max_rejected_rows:
            raise QualityGateError(
                f"quality gate failed: {rejected} rejected row(s) > "
                f"max_rejected_rows {quality.max_rejected_rows}",
                self.report(),
            )
        ratio = rejected / rows_in if rows_in else 0.0
        if quality.max_rejected_ratio is not None and ratio > quality.max_rejected_ratio:
            raise QualityGateError(
                f"quality gate failed: rejected ratio {ratio:.4f} > "
                f"max_rejected_ratio {quality.max_rejected_ratio}",
                self.report(),
            )

    def report(self) -> dict[str, Any]:
        out = dict(self.counts.__dict__)
        out["quality"] = list(self.quality)
        return out

    def _store_result(self, error: str | None = None) -> None:
        """Keep what every rule found (``quality.results``); ``error`` is the gate's message."""
        results = self.job.quality.results
        if results is None or not self.quality:
            return
        target = self.job.target
        run = Run(results.run_id or self.run_id, self.started_at, ENGINE, target.location.uri)
        name, data = result_file(run, self.report(), error, target.compression)
        Storage(results.location, target.s3).write_bytes(name, data)
        log.info("stored the result of %d rule(s) in %s/%s", len(self.quality), results.location.uri, name)

    def _store_failed_result(self, gate: QualityGateError) -> None:
        """The job has failed already: a result that cannot be stored only adds to its message."""
        try:
            self._store_result(str(gate))
        except Exception as exc:
            log.debug("storing the result failed", exc_info=True)
            message = f"{gate}; its result could not be stored: {exc}"
            raise QualityGateError(message, gate.report) from exc

    def _output_columns(self, plan: Plan) -> list[str]:
        job = self.job
        cols = [q.ident(n) for n in plan.business_names]
        if plan.keep_lineage:
            cols += [q.ident(n) for n in plan.lineage]
        if job.audit.processed_at:
            stamp = self.started_at.astimezone(_dt.UTC).replace(tzinfo=None).isoformat(sep=" ")
            cols.append(f"CAST(TIMESTAMP {q.lit(stamp)} AS TIMESTAMPTZ) AS {q.ident(PROCESSED_AT)}")
        if job.audit.record_hash:
            cols.append(f"{q.record_hash(plan)} AS {q.ident(RECORD_HASH)}")
        return cols

    def _write(self, plan: Plan) -> dict[str, Any]:
        target = self.job.target
        cols = ", ".join(self._output_columns(plan))
        output_sql = f"SELECT {cols} FROM __s_final WHERE __s_sev2 NOT IN (2, 3)"
        quarantine_sql = (
            f"SELECT {cols}, __s_reason AS {q.ident(REJECTION_REASON)} FROM __s_eval WHERE __s_sev = 3 "
            f"UNION ALL SELECT {cols}, __s_reason2 FROM __s_final WHERE __s_sev2 = 3"
        )
        storage = Storage(target.location, target.s3)
        if target.mode == "error_if_exists":
            check_error_if_exists(storage)
        old = existing_files(storage) if target.mode in ("overwrite", "overwrite_partitions", "merge") else []
        columns = [
            {"name": name, "type": result_type(kind), "source": plan.source_of(name)}
            for name, kind in self._described(output_sql)
        ]
        result, rows_total, quarantine_result = self._write_new_files(
            plan, storage, output_sql, quarantine_sql
        )
        commit(storage, target.mode, old, result)
        self._commit_quarantine(quarantine_result)
        report = self._final_report(result, rows_total, quarantine_result)
        return {**report, "processed_at": self._processed_at(), "columns": columns}

    def _processed_at(self) -> str | None:
        if not self.job.audit.processed_at:
            return None
        return self.started_at.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def _described(self, select: str) -> list[tuple[str, str]]:
        """(name, DuckDB type) of each column of a SELECT, without running it."""
        return [(row[0], row[1]) for row in self.sql(f"DESCRIBE {select}").fetchall()]

    def _write_new_files(
        self, plan: Plan, storage: Storage, output_sql: str, quarantine_sql: str
    ) -> tuple[WriteResult, int | None, tuple[Storage, WriteResult] | None]:
        """Writes target, quarantine, then the result; on any failure deletes the data it wrote."""
        written: list[tuple[Storage, WriteResult]] = []
        try:
            result, rows_total = self._write_target(plan, storage, output_sql)
            written.append((storage, result))
            quarantine_result = self._write_quarantine(quarantine_sql)
            if quarantine_result is not None:
                written.append(quarantine_result)
            self._store_result()
        except Exception:
            for store, partial in written:
                store.delete(partial.files)
            raise
        return result, rows_total, quarantine_result

    def _write_target(self, plan: Plan, storage: Storage, output_sql: str) -> tuple[WriteResult, int | None]:
        target = self.job.target
        if target.mode == "merge":
            return self._merge(plan, storage, output_sql)
        empty_file = target.mode in ("overwrite", "error_if_exists")
        result = self._write_sql(storage, output_sql, target.partition_by, empty_file)
        return result, result.rows if target.mode == "overwrite" else None

    def _commit_quarantine(self, quarantine_result: tuple[Storage, WriteResult] | None) -> None:
        quarantine = self.job.quality.quarantine
        if quarantine_result is None or quarantine is None or quarantine.mode != "overwrite":
            return
        store, result = quarantine_result
        commit(store, "overwrite", self._quarantine_old, result)

    def _final_report(
        self,
        result: WriteResult,
        rows_total: int | None,
        quarantine_result: tuple[Storage, WriteResult] | None,
    ) -> dict[str, Any]:
        job = self.job
        quarantine = None
        if job.quality.quarantine is not None:
            quarantine = {
                "path": job.quality.quarantine.location.uri,
                "files": quarantine_result[1].files if quarantine_result else [],
            }
        report = self.report()
        report.update(
            rows_total=rows_total,
            source=job.source.location.uri,
            target=job.target.location.uri,
            files=result.files,
            quarantine=quarantine,
        )
        return report

    def _write_sql(
        self, storage: Storage, sql: str, partition_by: Sequence[str], empty_file: bool
    ) -> WriteResult:
        if partition_by:
            sql += " ORDER BY " + ", ".join(f"{q.ident(c)} NULLS FIRST" for c in partition_by)
        try:
            reader = self.con.sql(sql).to_arrow_reader(BATCH_ROWS)
        except duckdb.Error as exc:
            raise JobRuntimeError(f"DuckDB: {exc}".split("\nLINE")[0]) from exc
        options = FileOptions(
            self.job.target.compression,
            self.options.get("max_rows_per_file"),
            self.options.get("row_group_size"),
        )
        writer = DatasetWriter(storage, self.run_id, partition_by, options)
        result = writer.write_reader(reader, empty_file=empty_file)
        log.info("wrote %d row(s) in %d file(s) to %s", result.rows, len(result.files), storage.location.uri)
        return result

    def _write_quarantine(self, sql: str) -> tuple[Storage, WriteResult] | None:
        quarantine = self.job.quality.quarantine
        self._quarantine_old: list[str] = []
        if quarantine is None:
            return None
        storage = Storage(quarantine.location, self.job.target.s3)
        if quarantine.mode == "overwrite":
            self._quarantine_old = existing_files(storage)
        if self.counts.rows_quarantined == 0:
            return storage, WriteResult()
        return storage, self._write_sql(storage, sql, (), empty_file=False)

    def _merge(self, plan: Plan, storage: Storage, output_sql: str) -> tuple[WriteResult, int | None]:
        job = self.job
        target = job.target
        self.sql(f"CREATE TEMP TABLE __s_out AS {output_sql}")
        out_types = dict(self._described("SELECT * FROM __s_out"))
        names = list(out_types)
        files = storage.list_data_files() if storage.exists() else []
        if not files:
            log.info("merge: target is empty, writing %d row(s)", self.counts.rows_out)
            result = self._write_sql(storage, "SELECT * FROM __s_out", target.partition_by, empty_file=True)
            return result, result.rows
        dataset, schema, partition_keys = storage.dataset(files)
        if self.counts.rows_out == 0:
            log.info("merge: no incoming rows, target unchanged")
            return WriteResult(files=[]), dataset.count_rows()
        if set(schema.names) != set(names):
            raise JobRuntimeError(
                f"merge: existing silver columns ({', '.join(schema.names)}) differ from this run's "
                f"output ({', '.join(names)})"
            )
        self.con.register("__s_existing_raw", dataset)
        select = ", ".join(
            f"TRY_CAST({q.ident(n)} AS {out_types[n]}) AS {q.ident(n)}" if n in partition_keys else q.ident(n)
            for n in names
        )
        self.sql(f"CREATE TEMP TABLE __s_existing AS SELECT {select} FROM __s_existing_raw")
        existing_types = dict(self._described("SELECT * FROM __s_existing"))
        mismatched = [
            f"{n} ({existing_types[n]} vs {out_types[n]})" for n in names if existing_types[n] != out_types[n]
        ]
        if mismatched:
            raise JobRuntimeError(f"merge: existing silver column types differ: {', '.join(mismatched)}")

        order_by = list(job.deduplicate.order_by) if job.deduplicate else ["_ingested_at"]
        keep = job.deduplicate.keep if job.deduplicate else "latest"
        rest = [n for n in plan.flow_names if n not in order_by]
        order = [*q.order_terms(order_by, keep), "__s_incoming DESC", *q.order_terms(rest, keep)]
        keys = ", ".join(q.ident(k) for k in target.merge_keys or ())
        cols = ", ".join(q.ident(n) for n in names)
        merged = (
            f"SELECT {cols} FROM (SELECT *, row_number() OVER "
            f"(PARTITION BY {keys} ORDER BY {', '.join(order)}) AS __s_rn "
            f"FROM (SELECT {cols}, 1 AS __s_incoming FROM __s_out UNION ALL "
            f"SELECT {cols}, 0 AS __s_incoming FROM __s_existing)) WHERE __s_rn = 1"
        )
        self.sql(f"CREATE TEMP TABLE __s_merged AS {merged}")
        result = self._write_sql(storage, "SELECT * FROM __s_merged", target.partition_by, empty_file=True)
        return result, result.rows

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.con.close()
