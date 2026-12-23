"""Gold answers against DuckDB itself: change one input column, run the query again, and compare.

Whatever changes must have been named: an output column whose values change has the input column among
its inputs or among the ones that decide the rows. The queries also run on tables that have more
columns than the tool was told about, because an answer without the schema must hold for every schema.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import sqlglot

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import read_bronze_columns
from stack_lineage.errors import UnresolvedError
from stack_lineage.model import Column, Dataset
from stack_lineage.query import DUCKDB, QueryLineage, resolve_query
from stack_lineage.sources import JobRun
from stack_lineage.specs import parse_job

from .conftest import ROOT, engine_command, run_engine

GOLD = ROOT / "airflow/dags/domains/commerce/gold"
Tables = dict[str, dict[str, Any]]


def at(day: int, hour: int = 12) -> dt.datetime:
    return dt.datetime(2026, 1, 1, hour, tzinfo=dt.UTC) + dt.timedelta(days=day)


def money(*values: int) -> list[Decimal]:
    return [Decimal(value) for value in values]


def arrow(values: list[Any], like: list[Any]) -> pa.Array:
    is_money = any(isinstance(value, Decimal) for value in like)
    return pa.array(values, pa.decimal128(12, 2) if is_money else pa.array(like).type)


SHOP: Tables = {
    "orders": {
        "order_id": [1, 2, 3, 4, 5],
        "status": ["paid", "cancelled", "delivered", "pending", "refunded"],
        "channel": ["web", "app", "web", "app", "web"],
        "currency": ["BRL", "BRL", "USD", "USD", "BRL"],
        "ship_to_country": ["BR", "BR", "US", "PT", "BR"],
        "subtotal": money(100, 200, 310, 400, 550),
        "discount_total": money(1, 2, 4, 8, 16),
        "shipping_total": money(3, 5, 7, 11, 13),
        "tax_total": money(17, 19, 23, 29, 31),
        "placed_at": [at(0), at(0), at(40), at(41), at(3)],
        "customer_id": [9, 8, 7, 6, 5],
    },
    "order_items": {
        "order_id": [1, 1, 2, 3, 5],
        "product_id": [7, 8, 7, 8, 7],
        "quantity": [1, 2, 3, 4, 6],
        "unit_price": money(10, 20, 35, 45, 60),
        "discount_amount": money(1, 3, 5, 9, 11),
    },
    "refunds": {
        "order_id": [5, 5, 3, 1],
        "amount": money(40, 41, 43, 47),
        "status": ["processed", "processed", "processed", "requested"],
        "processed_at": [at(3), at(9), at(40), at(12)],
    },
    "products": {
        "product_id": [7, 8],
        "sku": ["A", "B"],
        "name": ["Cube", "Ball"],
        "category_id": [2, 1],
    },
    "categories": {
        "category_id": [1, 2],
        "parent_category_id": [None, 1],
        "name": ["Toys", "Puzzles"],
    },
    "shipments": {
        "warehouse_id": [1, 1, 2, 2],
        "carrier": ["ups", "ups", "dhl", "ups"],
        "shipped_at": [at(0), at(1), at(35), None],
        "delivered_at": [at(2), at(9), None, None],
        "estimated_delivery_on": [at(5).date(), at(5).date(), at(40).date(), at(41).date()],
    },
    "warehouses": {"warehouse_id": [1, 2], "warehouse_code": ["SP1", "RJ1"], "name": ["Main", "Second"]},
}
SMALL: Tables = {
    "t": {"id": [1, 2, 3, 4], "x": [5, 3, 5, 1], "y": [10, 20, 30, 45], "s": ["a", "b", "a", "c"]},
    "u": {"id": [1, 2, 2, 5], "x": [5, 4, 3, 9], "z": [100, 200, 350, 470]},
    "v": {"id": [1, 2, 3, 6], "k": [2, 1, 3, 3]},
}
# Columns that the queries below also use as output names.
MORE = {
    "g": [6, 5, 4, 3],
    "w": [2, 2, 3, 3],
    "kind": [9, 8, 7, 6],
    "T": [1, 0, 1, 0],
    "current_date": [1, 2, 3, 4],
}

TRICKY = [
    # CTEs, and a column that is renamed twice
    "WITH a AS (SELECT id, x AS g FROM t), b AS (SELECT id, g AS w FROM a) SELECT w AS h FROM b",
    "WITH a AS (SELECT id, y AS x, x AS y FROM t), b AS (SELECT y AS x, x AS y FROM a) SELECT x, y FROM b",
    "WITH t AS (SELECT x + 1 AS x, y FROM t) SELECT x FROM t",
    "WITH a AS (SELECT * FROM t) SELECT a.y, a.x + 1 AS g FROM a",
    "WITH a AS (SELECT *, x + 1 AS kind FROM t) SELECT kind, a.kind AS h, y FROM a",
    "WITH a AS (SELECT x + 1 AS kind, * FROM t) SELECT kind, y FROM a",
    "SELECT * FROM t",
    "SELECT *, y + 1 AS w FROM t",
    # the same name in two inputs
    "SELECT t.x, u.x AS g, t.id FROM t JOIN u ON t.id = u.id",
    "SELECT x, z FROM t JOIN u USING (id, x)",
    "SELECT id, t.x, z FROM t LEFT JOIN u USING (id)",
    "SELECT id, t.x, z FROM t RIGHT JOIN u USING (id)",
    "SELECT id, t.x, z FROM t FULL JOIN u USING (id)",
    "SELECT id, t.id AS a, k FROM t LEFT JOIN u USING (id) LEFT JOIN v USING (id)",
    "SELECT y, z, k FROM t JOIN u ON t.id = u.id JOIN v ON v.k = u.id",
    "SELECT y, z FROM t, u WHERE t.id = u.id",
    "SELECT a.y, b.y AS h FROM t a JOIN t b ON a.x = b.x",
    # unions
    "SELECT x AS a, y AS b FROM t UNION ALL SELECT z, id FROM u",
    "SELECT * FROM (SELECT x, y FROM t) UNION ALL SELECT z, id FROM u",
    "SELECT q.a FROM (SELECT x AS a, y AS b FROM t UNION ALL SELECT z, id FROM u) q WHERE b > 1",
    "SELECT x FROM t UNION SELECT x FROM u",
    "SELECT x FROM t EXCEPT SELECT x FROM u",
    "SELECT x FROM t INTERSECT SELECT x FROM u",
    # counts and aggregates
    "SELECT count(*) AS n FROM t",
    "SELECT x, count(*) AS n, count(y) AS m, 1 AS one FROM t GROUP BY x",
    "SELECT s, sum(x) FILTER (WHERE y > 15) AS a, count(*) FILTER (WHERE x > 3) AS n FROM t GROUP BY s",
    "SELECT s AS g, sum(x) AS a FROM t GROUP BY ALL",
    "SELECT s AS g, sum(x) AS a, a / 2 AS h FROM t GROUP BY ALL",
    "SELECT s, arg_max(x, y) AS a, arg_min(y, x) AS b, string_agg(s, ',' ORDER BY id) AS c FROM t GROUP BY s",
    "SELECT s, any_value(x ORDER BY id) AS a, first(y ORDER BY x, id) AS b FROM t GROUP BY s",
    "SELECT quantile_cont(x, 0.5) AS a, avg(DISTINCT y) AS b FROM t",
    "SELECT s, sum(y) AS y FROM t GROUP BY s HAVING sum(y) > 25",
    "SELECT s, sum(y) AS g FROM t GROUP BY s HAVING g > 25",
    "SELECT x % 2 AS g, count(*) AS n FROM t GROUP BY g",
    "SELECT x % 2 AS y, sum(id) AS n FROM t GROUP BY 1",
    "SELECT DISTINCT x, s FROM t",
    "SELECT count(DISTINCT x) AS n FROM t",
    # CASE and other conditions
    "SELECT CASE WHEN x > 3 THEN y ELSE id END AS a, CASE s WHEN 'a' THEN 1 END AS b FROM t",
    "SELECT if(x > 3, y, 0) AS a, coalesce(nullif(x, 5), id) AS b FROM t",
    "SELECT CASE WHEN x > 0 THEN 'ok' ELSE error('bad ' || y) END AS a FROM t",
    # window functions
    "SELECT row_number() OVER (PARTITION BY s ORDER BY y) AS n, sum(x) OVER (ORDER BY id) AS r FROM t",
    "SELECT lag(y) OVER (PARTITION BY x ORDER BY id) AS a, y FROM t",
    "SELECT sum(y) OVER (ORDER BY id ROWS BETWEEN x PRECEDING AND CURRENT ROW) AS a FROM t",
    "SELECT y FROM t QUALIFY row_number() OVER (PARTITION BY s ORDER BY x, id) = 1",
    "SELECT id, sum(sum(y)) OVER (ORDER BY id) AS a FROM t GROUP BY id",
    # subqueries
    "SELECT y FROM t WHERE x > (SELECT min(x) FROM u)",
    "SELECT y FROM t WHERE id IN (SELECT u.id FROM u WHERE u.z > 150)",
    "SELECT y FROM t WHERE id IN (SELECT id FROM u)",
    "SELECT y FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.id = t.id AND z > 150)",
    "SELECT y, (SELECT max(z) FROM u WHERE u.id = t.id) AS a FROM t",
    "SELECT y, (SELECT max(z) FROM u WHERE u.x = w) AS a, id AS w FROM t",
    "SELECT y, (SELECT sum(k) FROM v WHERE k < y) AS a FROM t",
    "SELECT t.y, q.a FROM t, (SELECT x + 1 AS a FROM v WHERE k = 1) q",
    "SELECT t.y, q.a FROM t LEFT JOIN (SELECT id, sum(z) AS a FROM u GROUP BY id) q ON q.id = t.id",
    # output names used again in the same SELECT, and capitals
    "SELECT y AS x, x + 1 AS w FROM t",
    "SELECT y AS g, g + 1 AS w FROM t",
    "SELECT y AS g FROM t WHERE g > 15",
    "SELECT upper(s) AS s FROM t WHERE s = 'a'",
    "SELECT -y AS x FROM t ORDER BY x LIMIT 2",
    "SELECT -y AS w FROM t ORDER BY w + 0 LIMIT 2",
    "SELECT -y AS x FROM t ORDER BY x + 0, id LIMIT 2",
    "SELECT DISTINCT ON (x) y FROM t ORDER BY x, id",
    "SELECT T.X AS Total, y AS Y FROM t",
    "SELECT T, kind FROM t",
    "SELECT current_date IS NULL AS a, x FROM t",
    "SELECT list_max([x, y]) AS a, struct_pack(a := x)['a'] AS b FROM t",
]


def table_name(dataset: Dataset) -> str:
    return dataset.name


def resolve(sql: str, tables: Tables | None) -> QueryLineage:
    """``tables``: what the tool may know about the columns."""

    def read(dataset: Dataset) -> list[Column] | None:
        return None if tables is None else [Column(name) for name in tables[dataset.name]]

    return resolve_query(sql, DUCKDB, lambda _, name: Dataset("lake", name), read)


Values = dict[str, "Counter[Any]"]
connection = duckdb.connect(config={"threads": 1})


def run(sql: str, tables: Tables) -> Values | None:
    """The values of each output column in any order, or None when the query stops."""
    with connection.cursor() as cursor:
        cursor.execute("SET TimeZone = 'UTC'")
        for name, columns in tables.items():
            cursor.register(
                name, pa.table({k: v if isinstance(v, pa.Array) else arrow(v, v) for k, v in columns.items()})
            )
        try:
            result = cursor.sql(sql).to_arrow_table()
        except duckdb.Error:
            return None
    return {
        name: Counter(map(repr, result[i].to_pylist())) for i, name in enumerate(unique(result.schema.names))
    }


def unique(names: list[str]) -> list[str]:
    """As CREATE TABLE names them: the first one keeps its name."""
    return [name if name not in names[:i] else f"{name}_1" for i, name in enumerate(names)]


def changed_values(values: list[Any]) -> Iterator[list[Any]]:
    """Other values for one column: in another order, without some, and new ones."""
    known = [value for value in values if value is not None]
    for index, value in enumerate(values):
        for other in (next((v for v in known if v != value), None), None):
            yield [*values[:index], other, *values[index + 1 :]]
    if isinstance(known[0], int | Decimal):
        yield [None if value is None else value + 2 for value in values]
        yield [None if value is None else value * 3 for value in values]
    elif isinstance(known[0], dt.date):
        yield [None if value is None else value + dt.timedelta(days=33) for value in values]
    else:
        yield [None if value is None else f"{value}{value}" for value in values]


def changed_tables(tables: Tables, table: str, column: str) -> Iterator[Tables]:
    values = tables[table][column]
    for new in changed_values(values):
        yield {**tables, table: {**tables[table], column: arrow(new, values)}}


Runner = Callable[[str, Tables], Values | None]


def observed(sql: str, tables: Tables, run: Runner = run) -> dict[tuple[str, str], set[str]]:
    """For each input column, the output columns that change with it; ``*`` when a row comes or goes."""
    before = run(sql, tables)
    assert before is not None
    found: dict[tuple[str, str], set[str]] = {}
    for table, column in [(table, column) for table, columns in tables.items() for column in columns]:
        runs = [run(sql, changed) for changed in changed_tables(tables, table, column)]
        found[table, column] = {name for after in runs if after for name in differences(before, after)}
    return found


def differences(before: Values, after: Values) -> set[str]:
    rows_differ = any(before[name].total() != after[name].total() for name in before)
    return {name for name in before if before[name] != after[name]} | ({"*"} if rows_differ else set())


def assert_nothing_is_missing(query: QueryLineage, changes: Mapping[tuple[str, str], set[str]]) -> None:
    if query.relation.row_unknowns:
        return
    deciders = {(i.dataset.name, i.column) for i in query.relation.row_inputs}
    outputs = {name for names in changes.values() for name in names} - {"*"}
    answers = {name: query.column(name) for name in outputs}
    for column, names in changes.items():
        if column in deciders:
            continue
        assert "*" not in names, f"{column} changes the number of rows"
        for name in names:
            inputs = {(i.dataset.name, i.column) for i in answers[name].inputs}
            assert answers[name].unknown or column in inputs, f"{column} changes {name}"


def used_tables(sql: str, tables: Tables) -> Tables:
    return {name: columns for name, columns in tables.items() if re.search(rf"\b{name}\b", sql, re.I)}


@pytest.mark.parametrize("sql", TRICKY)
def test_every_change_was_named(sql: str) -> None:
    few = used_tables(sql, SMALL)
    many = {
        name: columns | {k: v for k, v in MORE.items() if k not in columns} for name, columns in few.items()
    }
    complete = 0
    for tables in (few, many):
        if run(sql, tables) is None:
            continue
        changes = observed(sql, tables)
        query = resolve(sql, tables)
        assert_nothing_is_missing(query, changes)
        complete += query.names_all_columns and not query.relation.row_unknowns
        try:
            without_schema = resolve(sql, None)
        except UnresolvedError:
            continue
        assert_nothing_is_missing(without_schema, changes)
    assert complete, "the query never ran, or not even its columns are known"


@pytest.mark.parametrize("name", ["daily_sales", "product_sales", "delivery_performance"])
def test_the_gold_queries_of_the_shop(name: str) -> None:
    """Both ways: what changes was named, and what was named can change the column."""
    sql = (GOLD / f"{name}.sql").read_text()
    tables = used_tables(sqlglot.transpile(sql, DUCKDB, DUCKDB, comments=False)[0], SHOP)
    query = resolve(sql, tables)
    assert query.names_all_columns and not query.row_gaps()
    changes = observed(sql, tables)
    assert_nothing_is_missing(query, changes)
    assert_nothing_is_missing(resolve(sql, None), changes)
    without_effect = {
        (output, found.column)
        for output in query.named_columns
        for found in query.column(output).inputs
        if output not in changes[found.dataset.name, found.column]
    }
    assert without_effect == CANCELS_OUT.get(name, set())
    for found in query.relation.row_inputs:
        assert changes[found.dataset.name, found.column], f"{found} changes nothing"


def test_the_table_that_the_gold_job_writes(tmp_path: Path) -> None:
    """The columns as duckdb-gold names them, with silver read from the lake."""
    path = tmp_path / "lake/silver/shop/orders/part-0.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.table({"order_id": [1, 2], "Status": ["a", "b"], "town": ["x", "x"]}), path)
    query = "SELECT order_id, status, *, 1 AS Town, upper(STATUS) AS Label FROM orders"
    job = {
        "version": 1,
        "inputs": {"orders": {"path": str(path.parent)}},
        "query": query,
        "keys": ["order_id"],
        "target": {"path": str(tmp_path / "lake/gold/shop/t")},
    }
    run_engine(engine_command("DUCKDB_GOLD_CMD", "processors/duckdb/gold", "duckdb-gold"), job)
    (written,) = (tmp_path / "lake/gold/shop/t").glob("*.parquet")
    names = pq.read_schema(written).names
    catalog = LineageCatalog([JobRun("gold", parse_job(job))], read_bronze_columns)
    output = catalog.resolved[0].lineage.outputs[0]
    assert {"order_id", "Status", "town", "Label", "_gold_processed_at"} <= set(names)
    assert set(output.columns) == {name for name in names if not name.endswith("_1")}
    assert (
        [i.column for i in output.columns["Label"]]
        == [i.column for i in output.columns["Status"]]
        == ["Status"]
    )
    assert output.schema is None  # it does not name the second `order_id`, which DuckDB renames


# The line discounts are added to the gross amount and to the discount, so their difference stays the
# same. The tool names what the query reads; it does no algebra.
CANCELS_OUT = {
    "daily_sales": {("net_amount", "discount_amount"), ("average_order_value", "discount_amount")},
}


def test_no_function_of_duckdb_loses_an_argument() -> None:
    """The parser drops or renames some arguments: then the answer must be unknown, never "no column"."""
    functions = duckdb.sql(
        "SELECT DISTINCT function_name, function_type = 'aggregate', len(parameters), varargs IS NOT NULL"
        " FROM duckdb_functions() WHERE function_type IN ('scalar', 'aggregate', 'macro')"
        " AND regexp_full_match(function_name, '[a-z_][a-z0-9_]*')"
    ).fetchall()
    answered = 0
    for name, is_aggregate, count, varargs in functions:
        arguments = [f"a{index}" for index in range(count + 2 * varargs)]
        sql = f"SELECT {name}({', '.join(arguments)}) AS r, b FROM t GROUP BY ALL"
        try:
            query = resolve_query(sql, DUCKDB, lambda _, table: Dataset("lake", table))
        except UnresolvedError:
            continue
        found = query.column("r")
        if found.unknown is not None:
            continue
        answered += 1
        assert {i.column for i in found.inputs} == ({*arguments} if name != "error" else set()), sql
        keys = {i.column for i in query.relation.row_inputs}
        assert keys >= {"b"} and (not is_aggregate or keys == {"b"}), sql
    assert answered > len(functions) / 4
