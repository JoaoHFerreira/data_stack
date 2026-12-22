"""Column lineage of whole jobs. What the inputs do not prove must come out as a gap."""

from __future__ import annotations

from typing import Any

import pytest

from stack_lineage.bronze import BronzeLineage
from stack_lineage.errors import LineageError
from stack_lineage.mapping import ColumnMapping
from stack_lineage.model import Column, OutputLineage
from stack_lineage.silver import SilverLineage
from stack_lineage.specs import BronzeJob, ResultColumn, SilverJob

BRONZE = (
    Column("OrderID", "string"),
    Column("Amount", "decimal(10,2)"),
    Column("Status", "string"),
    Column("Debug", "string"),
    Column("_ingested_at", "timestamp"),
    Column("_source", "string"),
)


def silver_job(**blocks: Any) -> SilverJob:
    base = {"version": 1, "source": {"path": "/l/bronze/o"}, "target": {"path": "/l/silver/o"}}
    return SilverJob.parse({**base, **blocks})


def resolve(job: SilverJob, mapping: ColumnMapping) -> OutputLineage:
    return SilverLineage(job, mapping).resolve().outputs[0]


def described(output: OutputLineage, name: str) -> list[tuple[str, str, str | None]]:
    return [(i.column, i.how.type, i.how.subtype) for i in output.columns[name]]


def gaps(output: OutputLineage) -> set[tuple[str, str | None]]:
    return {(gap.scope, gap.column) for gap in output.gaps}


def test_every_kind_of_column() -> None:
    job = silver_job(
        transform={
            "exclude": ["Debug"],
            "rename": {"Status": "state"},
            "snake_case": True,
            "trim": True,
            "cast": {"order_id": "bigint"},
        },
        audit={"record_hash": True},
    )
    output = resolve(job, ColumnMapping.from_bronze(job, BRONZE))
    assert described(output, "order_id") == [("OrderID", "DIRECT", "TRANSFORMATION")]
    assert described(output, "amount") == [("Amount", "DIRECT", "IDENTITY")]  # trim: not a string
    assert described(output, "state") == [("Status", "DIRECT", "TRANSFORMATION")]
    assert described(output, "_ingested_at") == [("_ingested_at", "DIRECT", "IDENTITY")]
    assert output.columns["_silver_processed_at"] == ()
    assert [i.column for i in output.columns["_record_hash"]] == ["OrderID", "Amount", "Status"]
    assert all(i.how.masking for i in output.columns["_record_hash"])
    assert output.is_complete
    assert output.schema == (
        Column("order_id", "bigint"),
        Column("amount", "decimal(10,2)"),
        Column("state", "string"),
        Column("_ingested_at", "timestamp"),
        Column("_source", "string"),
        Column("_silver_processed_at", "timestamp"),
        Column("_record_hash", "string"),
    )


def test_a_result_line_gives_the_same_answer_as_the_bronze_files() -> None:
    job = silver_job(transform={"exclude": ["Debug"], "snake_case": True, "trim": True})
    from_files = resolve(job, ColumnMapping.from_bronze(job, BRONZE))
    names = {name: inputs[0].column for name, inputs in from_files.columns.items() if inputs}
    written = [ResultColumn(column, names.get(column.name)) for column in from_files.schema or ()]
    from_result = resolve(job, ColumnMapping.from_result(job, written))
    assert from_result == from_files


def test_a_result_line_of_another_job_is_refused() -> None:
    job = silver_job(transform={"snake_case": True})
    written = [ResultColumn(Column("order_id", "string"), "Order")]
    with pytest.raises(LineageError, match="does not match"):
        ColumnMapping.from_result(job, written)


def test_without_select_only_the_columns_the_job_names_are_known() -> None:
    job = silver_job(transform={"cast": {"id": "bigint"}, "rename": {"A": "b"}}, audit={"record_hash": True})
    output = resolve(job, ColumnMapping.from_job(job))
    assert set(output.columns) == {"id", "b", "_silver_processed_at"}
    assert gaps(output) == {
        ("columns", None),
        ("columns", "_record_hash"),
        ("columns", "_ingested_at"),
        ("columns", "_source"),
    }
    assert output.schema is None


def test_snake_case_cannot_be_undone() -> None:
    job = silver_job(
        transform={"snake_case": True, "cast": {"order_id": "bigint"}}, deduplicate={"keys": ["order_id"]}
    )
    output = resolve(job, ColumnMapping.from_job(job, bronze_has_metadata=True))
    assert "order_id" not in output.columns
    assert ("rows", None) in gaps(output)


def test_select_is_enough_for_the_columns_but_not_for_their_types() -> None:
    job = silver_job(transform={"select": ["a", "b"], "trim": True, "cast": {"b": "int"}})
    output = resolve(job, ColumnMapping.from_job(job, bronze_has_metadata=True))
    assert described(output, "a") == [("a", "DIRECT", None)]
    assert described(output, "b") == [("b", "DIRECT", "TRANSFORMATION")]
    assert gaps(output) == {("transformation", "a")}


def test_what_decides_the_rows() -> None:
    job = silver_job(
        source={"path": "/l/bronze/o", "where": "Status <> 'x'"},
        transform={"snake_case": True, "cast": {"amount": "int"}, "filters": ["order_id <> '0'"]},
        deduplicate={"keys": ["order_id"]},
        quality={
            "on_cast_error": "drop",
            "rules": [
                {"type": "not_null", "columns": ["status"], "action": "warn"},
                {"type": "unique", "columns": ["debug"], "action": "fail"},
                {"type": "expression", "name": "e", "expression": "length(debug) > 1", "action": "drop"},
            ],
        },
    )
    output = resolve(job, ColumnMapping.from_bronze(job, BRONZE))
    assert [(i.column, i.how.subtype) for i in output.row_inputs] == [
        ("Status", "FILTER"),
        ("OrderID", "FILTER"),
        ("Amount", "FILTER"),
        ("Debug", "FILTER"),
        ("OrderID", "WINDOW"),
        ("_ingested_at", "WINDOW"),
    ]


def test_a_filter_that_cannot_be_read_is_a_gap_and_the_rest_is_kept() -> None:
    job = silver_job(transform={"select": ["a", "b"], "filters": ["my_function(a)", "b = 1"]})
    output = resolve(job, ColumnMapping.from_job(job, bronze_has_metadata=False))
    assert [i.column for i in output.row_inputs] == ["b"]
    assert gaps(output) == {("rows", None)}


def test_the_rejection_reason_comes_from_every_rule_and_cast() -> None:
    job = silver_job(
        transform={"select": ["a", "b", "c"], "cast": {"a": "int"}},
        quality={
            "rules": [
                {"type": "regex", "column": "b", "pattern": "x", "action": "warn"},
                {"type": "range", "column": "a", "min": 0, "action": "quarantine"},
            ],
            "quarantine": {"path": "/l/quarantine/o"},
        },
    )
    quarantine = SilverLineage(job, ColumnMapping.from_job(job)).resolve().outputs[1]
    assert described(quarantine, "_rejection_reason") == [
        ("a", "INDIRECT", "CONDITIONAL"),
        ("b", "INDIRECT", "CONDITIONAL"),
        ("a", "INDIRECT", "CONDITIONAL"),
    ]


def test_a_job_that_names_a_missing_column_has_no_answer() -> None:
    job = silver_job(transform={"exclude": ["Gone"]})
    with pytest.raises(LineageError, match="Gone"):
        ColumnMapping.from_bronze(job, BRONZE)


def bronze_job(**source: str) -> BronzeJob:
    connection = {"type": "postgres", "host": "h", "database": "d", "user": "u"}
    return BronzeJob.parse(
        {"version": 1, "source": {**connection, **source}, "target": {"path": "s3://lake/bronze/t"}}
    )


def test_a_bronze_table_without_a_run() -> None:
    output = BronzeLineage(bronze_job(table="s.t")).resolve().outputs[0]
    assert output.columns == {"_ingested_at": (), "_source": ()}
    assert gaps(output) == {("columns", None)}


def test_a_bronze_star_is_completed_by_the_columns_of_the_run() -> None:
    job = bronze_job(query="SELECT * FROM s.t WHERE y > 1")
    assert not BronzeLineage(job).resolve().outputs[0].is_complete
    written = [Column("x", "int"), Column("_ingested_at", "timestamp"), Column("_source", "string")]
    output = BronzeLineage(job, written).resolve().outputs[0]
    assert output.is_complete
    assert described(output, "x") == [("x", "DIRECT", "IDENTITY")]
    assert [i.column for i in output.row_inputs] == ["y"]


def test_a_bronze_query_that_cannot_be_read_names_no_table() -> None:
    lineage = BronzeLineage(bronze_job(query="SELECT * FROM my_function()")).resolve()
    assert lineage.inputs == ()
    assert gaps(lineage.outputs[0]) == {("columns", None), ("rows", None)}
