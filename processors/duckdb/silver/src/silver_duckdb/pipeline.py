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
from dataclasses import dataclass
from typing import Any

import duckdb
import pyarrow as pa

from . import sqlgen as q
from .errors import JobRuntimeError, QualityGateFailed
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
    InputColumn,
    Plan,
    build_plan,
)
from .spec import PROCESSED_AT, RECORD_HASH, REJECTION_REASON, Job, options_validator
from .storage import Storage
from .writer import DatasetWriter, WriteResult, check_error_if_exists, commit, existing_files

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


def input_column(field: pa.Field) -> InputColumn:
    t = field.type
    detail = str(t)
    if pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_string_view(t):
        return InputColumn(field.name, STRING, detail=detail)
    if pa.types.is_integer(t):
        return InputColumn(field.name, INTEGER, detail=detail)
    if pa.types.is_floating(t):
        return InputColumn(field.name, FLOAT, detail=detail)
    if pa.types.is_decimal(t):
        return InputColumn(field.name, DECIMAL, t.precision, t.scale, detail=detail)
    if pa.types.is_boolean(t):
        return InputColumn(field.name, BOOLEAN, detail=detail)
    if pa.types.is_date(t):
        return InputColumn(field.name, DATE, detail=detail)
    if pa.types.is_timestamp(t):
        return InputColumn(field.name, TIMESTAMP, detail=detail)
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return InputColumn(field.name, BINARY, detail=detail)
    return InputColumn(field.name, OTHER, detail=detail)


class Pipeline:
    def __init__(self, job: Job, run_id: str, started_at: _dt.datetime):
        self.job = job
        self.run_id = run_id
        self.started_at = started_at
        self.options = job.engine_options
        self.counts = Counts()
        self.quality: list[dict[str, Any]] = []
        self.con = self._connect()

    # -------------------------------------------------------------------- setup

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

    def sql(self, statement: str):
        try:
            return self.con.execute(statement)
        except duckdb.Error as exc:
            raise JobRuntimeError(f"DuckDB: {exc}".split("\nLINE")[0]) from exc

    def scalar(self, statement: str) -> Any:
        return self.sql(statement).fetchall()[0][0]

    # ---------------------------------------------------------------------- run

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
        self._gates()
        return self._write(plan)

    # --------------------------------------------------- steps 1-5: stage table

    def _stage(self, plan: Plan, inputs: dict[str, InputColumn]) -> None:
        job = self.job
        source = "SELECT * FROM __s_bronze"
        if job.source.where:
            source += f" WHERE ({job.source.where})"
        nulls = job.transform.null_values

        level1 = [f"{q.clean(q.ident(c.source), c.name, plan, nulls)} AS {q.ident(c.name)}" for c in plan.columns]
        for name in plan.lineage:
            expr = q.ident(name)
            if name == "_ingested_at" and inputs[name].category == TIMESTAMP:
                expr = f"CAST({expr} AS TIMESTAMPTZ)"
            level1.append(f"{expr} AS {q.ident(name)}")

        level2, level3 = [], []
        policy = job.quality.on_cast_error
        for i, c in enumerate(plan.columns):
            name = q.ident(c.name)
            default = plan.defaults.get(c.name)
            default_sql = None if default is None or c.silver_type is None else q.literal(default, c.silver_type)
            if c.cast is not None:
                level2 += [f"{q.cast(c, name)} AS __s_v{i}", f"{name} AS __s_r{i}"]
                failed = f"(__s_r{i} IS NOT NULL AND __s_v{i} IS NULL)"
                value = f"__s_v{i}"
                if default_sql is not None:
                    filled = f"coalesce(__s_v{i}, {default_sql})"
                    value = filled if policy == "null" else f"CASE WHEN {failed} THEN NULL ELSE {filled} END"
                level3 += [f"{value} AS {name}", f"{failed} AS __s_cf{i}"]
            else:
                level2.append(f"{q.passthrough(c, name)} AS {name}")
                value = name if default_sql is None else f"coalesce({name}, {default_sql})"
                level3.append(f"{value} AS {name}")
        level2 += [q.ident(n) for n in plan.lineage]
        level3 += [q.ident(n) for n in plan.lineage]

        self.sql(
            "CREATE TEMP TABLE __s_stage AS SELECT "
            + ", ".join(level3)
            + " FROM (SELECT "
            + ", ".join(level2)
            + " FROM (SELECT "
            + ", ".join(level1)
            + f" FROM ({source})))"
        )
        self.counts.rows_in = self.scalar("SELECT count(*) FROM __s_stage")
        log.info("read %d row(s)", self.counts.rows_in)

    # ----------------------------------------------- steps 6-7: filters, row rules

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

        inner = "SELECT *" + "".join(", " + e for e in rule_exprs) + f" FROM __s_stage WHERE {condition}"
        self.sql(
            f"CREATE TEMP TABLE __s_eval AS SELECT *, {q.severity(flags, actions)} AS __s_sev, "
            f"{q.reasons(flags, names)} AS __s_reason FROM ({inner})"
        )
        sums = [f"sum(CASE WHEN {flag} THEN 1 ELSE 0 END)" for flag in flags]
        row = self.sql(
            "SELECT count(*), sum(CASE WHEN __s_sev IN (2, 3) THEN 1 ELSE 0 END), "
            "sum(CASE WHEN __s_sev = 3 THEN 1 ELSE 0 END)" + "".join(", " + s for s in sums) + " FROM __s_eval"
        ).fetchall()[0]
        evaluated = row[0]
        self.counts.rows_filtered = self.counts.rows_in - evaluated
        self.counts.rows_rejected = int(row[1] or 0)
        self.counts.rows_quarantined = int(row[2] or 0)
        for (_flag, name, action), count in zip(self.row_flags, row[3:], strict=False):
            self.quality.append({"rule": name, "action": action, "violations": int(count or 0)})
        log.info(
            "filters removed %d row(s); row rules rejected %d (%d quarantined)",
            self.counts.rows_filtered,
            self.counts.rows_rejected,
            self.counts.rows_quarantined,
        )

    # -------------------------------------------------------- step 8: deduplicate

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

    # ------------------------------------------------------- step 9: unique rules

    def _unique(self, plan: Plan) -> None:
        rules = self.job.quality.unique_rules
        if not rules:
            self.sql("CREATE TEMP VIEW __s_final AS SELECT *, 0 AS __s_sev2, __s_reason AS __s_reason2 FROM __s_dedup")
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
        sums = [f"sum(CASE WHEN {flag} THEN 1 ELSE 0 END)" for flag, _, _ in self.unique_flags]
        row = self.sql(
            "SELECT sum(CASE WHEN __s_sev2 IN (2, 3) THEN 1 ELSE 0 END), "
            "sum(CASE WHEN __s_sev2 = 3 THEN 1 ELSE 0 END), "
            "sum(CASE WHEN __s_sev2 NOT IN (2, 3) THEN 1 ELSE 0 END)"
            + "".join(", " + s for s in sums)
            + " FROM __s_final"
        ).fetchall()[0]
        self.counts.rows_rejected += int(row[0] or 0)
        self.counts.rows_quarantined += int(row[1] or 0)
        self.counts.rows_out = int(row[2] or 0)
        for (_flag, name, action), count in zip(self.unique_flags, row[3:], strict=False):
            self.quality.append({"rule": name, "action": action, "violations": int(count or 0)})

    # ---------------------------------------------------------- step 10: gates

    def _gates(self) -> None:
        quality = self.job.quality
        failing = [e for e in self.quality if e["action"] == "fail" and e["violations"] > 0]
        if failing:
            detail = "; ".join(f"{e['rule']} (action fail): {e['violations']} violation(s)" for e in failing)
            raise QualityGateFailed(f"quality gate failed: {detail}", self.report())
        rejected, rows_in = self.counts.rows_rejected, self.counts.rows_in
        if quality.max_rejected_rows is not None and rejected > quality.max_rejected_rows:
            raise QualityGateFailed(
                f"quality gate failed: {rejected} rejected row(s) > max_rejected_rows {quality.max_rejected_rows}",
                self.report(),
            )
        ratio = rejected / rows_in if rows_in else 0.0
        if quality.max_rejected_ratio is not None and ratio > quality.max_rejected_ratio:
            raise QualityGateFailed(
                f"quality gate failed: rejected ratio {ratio:.4f} > max_rejected_ratio {quality.max_rejected_ratio}",
                self.report(),
            )

    def report(self) -> dict[str, Any]:
        out = dict(self.counts.__dict__)
        out["quality"] = list(self.quality)
        return out

    # ---------------------------------------------------------- step 11: write

    def _output_columns(self, plan: Plan) -> list[str]:
        job = self.job
        cols = [q.ident(n) for n in plan.business_names]
        if plan.keep_lineage:
            cols += [q.ident(n) for n in plan.lineage]
        if job.audit.processed_at:
            stamp = self.started_at.astimezone(_dt.timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
            cols.append(f"CAST(TIMESTAMP {q.lit(stamp)} AS TIMESTAMPTZ) AS {q.ident(PROCESSED_AT)}")
        if job.audit.record_hash:
            cols.append(f"{q.record_hash(plan)} AS {q.ident(RECORD_HASH)}")
        return cols

    def _write(self, plan: Plan) -> dict[str, Any]:
        job = self.job
        target = job.target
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

        rows_total: int | None = None
        written: list[tuple[Storage, WriteResult]] = []
        try:
            if target.mode == "merge":
                result, rows_total = self._merge(plan, storage, output_sql)
            else:
                empty_file = target.mode in ("overwrite", "error_if_exists")
                result = self._write_sql(storage, output_sql, target.partition_by, empty_file)
                if target.mode == "overwrite":
                    rows_total = result.rows
            written.append((storage, result))
            quarantine_result = self._write_quarantine(quarantine_sql)
            if quarantine_result is not None:
                written.append(quarantine_result)
        except Exception:
            for store, res in written:
                store.delete(res.files)
            raise

        commit(storage, target.mode, old, result)
        if quarantine_result is not None and job.quality.quarantine and job.quality.quarantine.mode == "overwrite":
            q_store, q_res = quarantine_result
            commit(q_store, "overwrite", self._quarantine_old, q_res)

        report = self.report()
        report.update(
            rows_total=rows_total,
            source=job.source.location.uri,
            target=target.location.uri,
            files=result.files,
            quarantine=None
            if job.quality.quarantine is None
            else {
                "path": job.quality.quarantine.location.uri,
                "files": quarantine_result[1].files if quarantine_result else [],
            },
        )
        return report

    def _write_sql(self, storage: Storage, sql: str, partition_by, empty_file: bool) -> WriteResult:
        if partition_by:
            sql += " ORDER BY " + ", ".join(f"{q.ident(c)} NULLS FIRST" for c in partition_by)
        try:
            reader = self.con.sql(sql).to_arrow_reader(BATCH_ROWS)  # streams, no full copy
        except duckdb.Error as exc:
            raise JobRuntimeError(f"DuckDB: {exc}".split("\nLINE")[0]) from exc
        writer = DatasetWriter(
            storage,
            self.run_id,
            partition_by,
            self.job.target.compression,
            self.options.get("max_rows_per_file"),
            self.options.get("row_group_size"),
        )
        result = writer.write_reader(reader, empty_file=empty_file)
        log.info("wrote %d row(s) in %d file(s) to %s", result.rows, len(result.files), storage.location.uri)
        return result

    def _write_quarantine(self, sql: str):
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
        out_types = dict((r[0], r[1]) for r in self.sql("DESCRIBE __s_out").fetchall())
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
        existing_types = dict((r[0], r[1]) for r in self.sql("DESCRIBE __s_existing").fetchall())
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
