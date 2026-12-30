"""Gold tables. The expected answers of the real queries were written by hand from their SQL."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from stack_lineage.catalog import ColumnTrace, LineageCatalog
from stack_lineage.cli import main
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.gold import GoldLineage
from stack_lineage.model import Column, Dataset, OutputLineage
from stack_lineage.openlineage import job_event
from stack_lineage.query import DUCKDB, QueryLineage, resolve_query
from stack_lineage.sources import JobRun, PipelineReader, read_cdc_jobs
from stack_lineage.specs import GoldJob, lake_dataset, parse_job

from .test_events import validate

ROOT = Path(__file__).parents[3]
PIPELINE = ROOT / "airflow/dags/domains/commerce/lake_daily.yaml"
SHOP = "postgres://commerce-postgres.sources.svc.cluster.local:5432/commerce"

# Every column of these silver tables that a gold query reads, and one that it does not.
SILVER_COLUMNS = {
    "orders": "order_id customer_id status channel currency ship_to_country subtotal discount_total"
    " shipping_total tax_total placed_at",
    "order_items": "order_id product_id quantity unit_price discount_amount line_number",
    "refunds": "order_id amount status processed_at reason",
    "products": "product_id sku name category_id is_active",
    "categories": "category_id parent_category_id name position",
    "shipments": "warehouse_id carrier shipped_at delivered_at estimated_delivery_on order_id",
    "warehouses": "warehouse_id warehouse_code name city",
}


def read_silver(dataset: Dataset, _job: Any = None) -> list[Column] | None:
    layer, table = dataset.name.split("/")[-3], dataset.name.split("/")[-1]
    return [Column(name) for name in SILVER_COLUMNS[table].split()] if layer == "silver" else None


def short(found: Any) -> str:
    kind = found.how.subtype if found.how.type == "INDIRECT" else found.how.subtype.lower()
    return f"{found.dataset.name.split('/')[-1]}.{found.column} {kind}"


def gold(table: str, catalog: LineageCatalog | None = None) -> OutputLineage:
    catalog = catalog or LineageCatalog(PipelineReader().read(PIPELINE), read_silver)
    output = catalog.output(catalog.find_dataset(f"gold.commerce.{table}"))
    assert output is not None
    return output


def columns(output: OutputLineage) -> dict[str, set[str]]:
    return {name: {short(found) for found in inputs} for name, inputs in output.columns.items()}


SALE = {"orders.status CONDITIONAL"}
AMOUNTS = {f"orders.{name} aggregation" for name in ("subtotal", "shipping_total", "tax_total")}
LINE_DISCOUNT = {"order_items.discount_amount aggregation"}
DISCOUNTS = LINE_DISCOUNT | {"orders.discount_total aggregation"}
DAILY_SALES = {
    "day": {"orders.placed_at transformation", "refunds.processed_at transformation"},
    "currency": {"orders.currency identity"},
    "channel": {"orders.channel identity"},
    "country": {"orders.ship_to_country identity"},
    "orders": SALE,
    "cancelled_orders": SALE,
    "gross_amount": SALE | AMOUNTS | LINE_DISCOUNT,
    "discount_amount": SALE | DISCOUNTS,
    "refund_amount": {"refunds.amount aggregation"},
    "net_amount": SALE | AMOUNTS | DISCOUNTS | {"refunds.amount aggregation"},
    "average_order_value": SALE | AMOUNTS | DISCOUNTS,
    "_gold_processed_at": set(),
}
PRODUCT_SALES = {
    "day": {"orders.placed_at transformation"},
    "currency": {"orders.currency identity"},
    "product_id": {"order_items.product_id identity"},
    "sku": {"products.sku identity"},
    "product_name": {"products.name identity"},
    "category": {"categories.name identity"},
    "parent_category": {"categories.name identity"},
    "units": {"order_items.quantity aggregation"},
    "item_gross_amount": {"order_items.quantity aggregation", "order_items.unit_price aggregation"},
    "item_discount_amount": LINE_DISCOUNT,
    "item_net_amount": LINE_DISCOUNT
    | {"order_items.quantity aggregation", "order_items.unit_price aggregation"},
    "_gold_processed_at": set(),
}
ON_TIME = {"shipments.delivered_at CONDITIONAL", "shipments.estimated_delivery_on CONDITIONAL"}
DAYS = {"shipments.delivered_at aggregation", "shipments.shipped_at aggregation"}
DELIVERY_PERFORMANCE = {
    "month": {"shipments.shipped_at transformation"},
    "warehouse_id": {"shipments.warehouse_id identity"},
    "carrier": {"shipments.carrier identity"},
    "warehouse_code": {"warehouses.warehouse_code identity"},
    "warehouse_name": {"warehouses.name identity"},
    "shipments": set(),
    "delivered": {"shipments.delivered_at aggregation"},
    "on_time": ON_TIME,
    "late": ON_TIME,
    "days_to_deliver_avg": DAYS,
    "days_to_deliver_p95": DAYS,
    "_gold_processed_at": set(),
}
ROWS = {
    "daily_sales": {
        "orders.status FILTER",
        "refunds.status FILTER",
        *(f"{table}.order_id JOIN" for table in ("orders", "order_items", "refunds")),
        "order_items.order_id GROUP_BY",
        *(f"orders.{name} GROUP_BY" for name in ("placed_at", "currency", "channel", "ship_to_country")),
        "refunds.processed_at GROUP_BY",
    },
    "product_sales": {
        "orders.status FILTER",
        *("orders.order_id JOIN", "order_items.order_id JOIN"),
        *("order_items.product_id JOIN", "products.product_id JOIN", "products.category_id JOIN"),
        *("categories.category_id JOIN", "categories.parent_category_id JOIN"),
        *("orders.placed_at GROUP_BY", "orders.currency GROUP_BY", "order_items.product_id GROUP_BY"),
    },
    "delivery_performance": {
        "shipments.shipped_at FILTER",
        *("shipments.warehouse_id JOIN", "warehouses.warehouse_id JOIN"),
        *(f"shipments.{name} GROUP_BY" for name in ("shipped_at", "warehouse_id", "carrier")),
        *("warehouses.warehouse_code GROUP_BY", "warehouses.name GROUP_BY"),
    },
}
EXPECTED = {
    "daily_sales": DAILY_SALES,
    "product_sales": PRODUCT_SALES,
    "delivery_performance": DELIVERY_PERFORMANCE,
}


@pytest.mark.parametrize("table", EXPECTED)
def test_the_tables_of_the_shop(table: str) -> None:
    output = gold(table)
    assert columns(output) == EXPECTED[table]
    assert {short(found) for found in output.row_inputs} == ROWS[table]
    assert output.is_complete
    assert [column.name for column in output.schema or ()] == list(EXPECTED[table])


def test_without_the_lake_the_columns_that_bronze_names_leave_no_doubt() -> None:
    daily = gold("daily_sales", LineageCatalog(PipelineReader().read(PIPELINE)))
    assert columns(daily) == DAILY_SALES


def test_without_the_lake_a_star_leaves_a_doubt(whole_orders: Path) -> None:
    """``SELECT *, CASE ... AS kind``: a column ``kind`` of ``orders`` would win, and nothing excludes it."""
    catalog = LineageCatalog(PipelineReader().read(whole_orders))
    for table in ("product_sales", "delivery_performance"):
        assert columns(gold(table, catalog)) == EXPECTED[table]
        assert gold(table, catalog).is_complete
    daily = gold("daily_sales", catalog)
    certain = {"day", "currency", "channel", "country", "refund_amount", "_gold_processed_at"}
    assert columns(daily) == {name: found for name, found in DAILY_SALES.items() if name in certain}
    unknown = {gap.column for gap in daily.gaps if gap.scope == "columns"}
    assert unknown == set(DAILY_SALES) - certain
    assert any(gap.scope == "rows" for gap in daily.gaps)


def path_back(trace: ColumnTrace) -> list[str]:
    assert trace.unknown is None
    ((_, parent),) = trace.parents or ((None, None),)
    return [f"{trace.dataset}  {trace.column}", *(path_back(parent) if parent else [])]


def test_a_gold_column_is_followed_to_the_source() -> None:
    """Without the lake: that gold reads the column proves that silver and bronze have it."""
    catalog = LineageCatalog(PipelineReader().read(PIPELINE))
    trace = catalog.trace(catalog.find_dataset("gold.commerce.daily_sales"), "refund_amount")
    assert path_back(trace) == [
        "s3://lake/gold/commerce/daily_sales  refund_amount",
        "s3://lake/silver/commerce/refunds  amount",
        "s3://lake/bronze/commerce/refunds  amount",
        f"{SHOP}.sales.refunds  amount",
    ]


def test_the_command_prints_values_and_deciders_apart(capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["--pipeline", str(PIPELINE)]
    assert main(["columns", "gold.commerce.delivery_performance", "on_time", *arguments]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1] == "  <- s3://lake/silver/commerce/shipments  delivered_at  [only decides, conditional]"
    assert "  s3://lake/silver/commerce/shipments  shipped_at  [WHERE]" in lines
    assert main(["columns", "gold.commerce.delivery_performance", "shipments", *arguments]) == 0
    assert "  a constant or a count of rows, from no column" in capsys.readouterr().out


def test_events_of_gold_follow_the_schemas() -> None:
    catalog = LineageCatalog(PipelineReader().read(PIPELINE), read_silver)
    found = [found.lineage for found in catalog.resolved if found.lineage.layer == "gold"]
    names = {output.dataset.name.rsplit("/", 1)[1] for lineage in found for output in lineage.outputs}
    assert names == set(EXPECTED), "each gold table has its expected columns and rows above"
    moment = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    for lineage in found:
        event = json.dumps(job_event(lineage, moment))
        validate(json.loads(event))


# DuckDB's own rules.


def resolve(sql: str, **tables: str) -> QueryLineage:
    """``tables``: the known columns of a table; another one is open."""

    def read(dataset: Dataset) -> list[Column] | None:
        return [Column(name) for name in tables[dataset.name].split()] if dataset.name in tables else None

    return resolve_query(sql, DUCKDB, lambda _, name: Dataset("lake", name), read)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT y AS x FROM t", ["t.y identity"]),
        ("SELECT Y AS X FROM t", ["t.y identity"]),
        ("WITH a AS (SELECT y b FROM t), c AS (SELECT b a FROM a) SELECT a AS x FROM c", ["t.y identity"]),
        ("SELECT z AS x, y AS z FROM t", ["t.z identity"]),
        ("SELECT u.y AS x, t.y FROM t JOIN u ON t.id = u.id", ["u.y identity"]),
        ("SELECT y AS x FROM t UNION ALL SELECT z FROM u", ["t.y identity", "u.z identity"]),
        ("SELECT * FROM t UNION ALL SELECT id, z, id, y FROM u", ["t.x identity", "u.z identity"]),
        ("SELECT count(*) AS x FROM t WHERE y", []),
        ("SELECT CASE WHEN y THEN z ELSE 0 END AS x FROM t", ["t.y CONDITIONAL", "t.z transformation"]),
        ("SELECT error('bad ' || y) AS x FROM t", []),
        ("SELECT now() AS x FROM t", []),
        ("SELECT sum(y) OVER (ORDER BY z) AS x FROM t", ["t.y aggregation", "t.z WINDOW"]),
        ("SELECT arg_max(y, z) AS x FROM t", ["t.y aggregation", "t.z SORT"]),
        ("SELECT max(y ORDER BY z) AS x FROM t", ["t.y aggregation", "t.z SORT"]),
        ("SELECT id AS x, z FROM t FULL JOIN u USING (id)", ["t.id transformation", "u.id transformation"]),
        ("SELECT id AS x FROM t RIGHT JOIN u USING (id)", ["u.id identity"]),
        ("SELECT y AS z, z AS x FROM t", ["t.z identity"]),  # a source column wins over an output name
        ("SELECT y AS a, a AS x FROM t", ["t.y identity"]),
        ("SELECT t.id, (SELECT max(z) FROM u WHERE u.id = t.id) AS x FROM t",
         ["u.z aggregation", "u.id FILTER", "t.id FILTER"]),
    ],
)  # fmt: skip
def test_inputs_of_a_column(sql: str, expected: list[str]) -> None:
    found = resolve(sql, t="id x y z", u="id y z").column("x")
    assert found.unknown is None, found.unknown
    assert [short(item) for item in found.inputs] == expected


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT x FROM t JOIN u ON t.id = u.id", "can belong to more than one table"),
        ("SELECT x FROM (SELECT *, y AS x FROM t)", "the first one wins"),
        ("SELECT y AS a, a AS x FROM t", "possibly a source column"),
        ("SELECT Total AS x FROM t", "ignores capitals"),
        ("SELECT current_date AS x FROM t", "is a column if a table has one"),
        ("SELECT my_function(y) AS x FROM t", "a function the parser does not know"),
        ("SELECT list_transform(y, v -> v + z) AS x FROM t", "not supported"),
        ("SELECT [v + z FOR v IN y] AS x FROM t", "not supported"),
        ("SELECT s.a AS x FROM t", "may be a field"),
        ("SELECT x FROM t, (SELECT z AS x FROM u)", "more than one table"),
        ("SELECT y AS a, z AS a, a AS x FROM t", "possibly a source column"),
        ("SELECT (SELECT max(z) FROM u WHERE id = 1) AS x FROM t", "more than one table"),
        ("SELECT *, y AS other FROM t JOIN u USING (id)", "merges columns"),
    ],
)
def test_unknown_without_the_columns_of_the_table(sql: str, reason: str) -> None:
    assert reason in (resolve(sql).column("x").unknown or "")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * EXCLUDE (y) FROM t",
        "SELECT COLUMNS('a.*') FROM t",
        "SELECT unnest(y) AS x FROM t",
        "SELECT x FROM t SEMI JOIN u USING (id)",
        "SELECT x FROM t POSITIONAL JOIN u",
        "SELECT x FROM t ASOF JOIN u ON t.y >= u.y",
        "SELECT x FROM t USING SAMPLE 10%",
        "SELECT x FROM read_parquet('s3://lake/x')",
        "SELECT date_trunc(y, z) AS x FROM t",
        "SELECT x FROM t UNION ALL BY NAME SELECT y FROM u",
        "PIVOT t ON y USING sum(z)",
    ],
)
def test_unknown_query(sql: str) -> None:
    with pytest.raises(UnresolvedError):
        resolve(sql, t="id x y z", u="id y z")


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT y AS g, sum(x) AS s, s / 2 AS h FROM t GROUP BY ALL", ["t.y GROUP_BY"]),
        ("SELECT -y AS z, sum(x) AS s FROM t GROUP BY z, y", ["t.z GROUP_BY", "t.y GROUP_BY"]),
        ("SELECT x, y AS g FROM t WHERE g > 1", ["t.y FILTER"]),
        ("SELECT x, y AS z FROM t WHERE z > 1", ["t.z FILTER"]),
        ("SELECT x, -y AS z FROM t ORDER BY z LIMIT 1", ["t.y SORT"]),
        ("SELECT x, -y AS z FROM t ORDER BY z + 0 LIMIT 1", ["t.z SORT"]),
        ("SELECT x FROM t QUALIFY rank() OVER (PARTITION BY y ORDER BY z) = 1", ["t.y FILTER", "t.z FILTER"]),
        ("SELECT x FROM t WHERE y > (SELECT avg(z) FROM u)", ["t.y FILTER", "u.z FILTER"]),
        ("SELECT x FROM t JOIN u USING (id) JOIN v USING (id)",
         ["t.id JOIN", "u.id JOIN", "v.id JOIN"]),
    ],
)  # fmt: skip
def test_columns_that_decide_the_rows(sql: str, expected: list[str]) -> None:
    relation = resolve(sql, t="id x y z", u="id y z", v="id").relation
    assert not relation.row_unknowns
    assert list(dict.fromkeys(short(found) for found in relation.row_inputs)) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT x, y FROM t LIMIT (SELECT max(z) FROM u)",
        "SELECT x, y FROM t ORDER BY ALL LIMIT 1",
        "SELECT x, y AS z FROM t GROUP BY ALL HAVING z > 1",
        "SELECT *, sum(y) AS s FROM t GROUP BY ALL",
        "SELECT x, sum(y) AS z, z / 2 AS h FROM t GROUP BY ALL",  # `z` is also a column of the table
        "SELECT x FROM t WHERE my_function(y)",
        "SELECT DISTINCT ON (z) x, y AS z FROM t",
    ],
)
def test_unknown_rows(sql: str) -> None:
    assert resolve(sql, t="id x y z", u="id y z").row_gaps()


# The job around the query.


def gold_job(
    query: str = "SELECT o.x, count(*) AS n FROM orders AS o GROUP BY o.x", **other: Any
) -> dict[str, Any]:
    inputs = {"orders": {"path": "s3://lake/silver/shop/orders"}}
    return {
        "version": 1,
        "inputs": inputs,
        "query": query,
        "keys": ["x"],
        "target": {"path": "s3://lake/gold/shop/t"},
        **other,
    }


def silver_job(**target: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "source": {"path": "s3://lake/bronze/shop/orders"},
        "transform": {"rename": {"total": "amount"}, "exclude": ["secret"], "select": None},
        "target": {"path": "s3://lake/silver/shop/orders", **target},
    }


def catalog_of(*jobs: dict[str, Any], columns: list[Column] | None = None) -> LineageCatalog:
    runs = [JobRun("job", parse_job(job)) for job in jobs]
    return LineageCatalog(runs, None if columns is None else lambda *_: columns)


def reason_of(catalog: LineageCatalog, column: str) -> str:
    trace = catalog.trace(catalog.find_dataset("gold.shop.t"), column)
    while trace.unknown is None and trace.parents:
        trace = trace.parents[0][1]
    return trace.unknown or ""


@pytest.mark.parametrize(
    "job",
    [
        gold_job(transform={}),
        gold_job(inputs={"orders": {"path": "s3://lake/x", "where": "y"}}),
        gold_job(inputs=["orders"]),
        gold_job(query=""),
        gold_job(target={"path": "s3://lake/gold/t", "mode": "append"}),
    ],
)
def test_a_job_that_would_be_misread_is_refused(job: dict[str, Any]) -> None:
    with pytest.raises(LineageError):
        parse_job(job)


def test_a_table_that_is_not_an_input_makes_the_job_unknown() -> None:
    for query in ("SELECT x FROM refunds", "SELECT x FROM other.orders"):
        assert "not one of the inputs" in reason_of(catalog_of(gold_job(query)), "x")


def test_the_columns_of_silver_can_come_from_the_job_that_writes_it() -> None:
    """A `select` names them all; a merged table can have more, from earlier runs."""
    query = "SELECT a.kind AS x FROM (SELECT *, status AS kind FROM orders) AS a"
    silver = silver_job()
    silver["transform"] = {"select": ["id", "status"]}
    assert reason_of(catalog_of(silver, gold_job(query)), "x") != ""  # bronze metadata may be there
    silver["audit"] = {"keep_lineage": False}
    assert reason_of(catalog_of(silver, gold_job(query)), "x") == ""
    silver["target"]["mode"] = "append"
    assert "the first one wins" in reason_of(catalog_of(silver, gold_job(query)), "x")


@pytest.mark.parametrize(
    ("column", "reason"),
    [
        ("amount", ""),
        ("status", ""),
        ("total", "neither a result line nor the bronze files"),  # renamed: silver has no `total`
        ("secret", "neither a result line nor the bronze files"),
    ],
)
def test_silver_answers_for_a_column_that_gold_reads(column: str, reason: str) -> None:
    catalog = catalog_of(silver_job(), gold_job(f"SELECT {column} AS x FROM orders"))
    assert reason in reason_of(catalog, "x") if reason else reason_of(catalog, "x") == ""


@pytest.mark.parametrize("column", ["_record_hash", "_silver_processed_at", "_source"])
def test_a_column_that_only_the_silver_job_could_add_is_no_copy(column: str) -> None:
    """The names are reserved: when the job does not say how it makes one, bronze did not give it."""
    silver = silver_job()
    silver["audit"] = {"keep_lineage": False, "processed_at": False, "record_hash": column == "_record_hash"}
    trace = catalog_of(silver).trace(lake_dataset("s3://lake/silver/shop/orders"), column, exists=True)
    assert trace.parents == [] and trace.unknown


def test_silver_does_not_answer_for_a_name_that_differs_only_in_capitals() -> None:
    silver = silver_job()
    silver["transform"] = {"rename": {"total": "Amount"}}
    assert reason_of(catalog_of(silver, gold_job("SELECT amount AS x FROM orders")), "x")


def test_a_column_that_silver_does_not_make_is_unknown() -> None:
    silver = silver_job()
    silver["transform"] = {"select": ["id"]}
    assert "does not make it" in reason_of(catalog_of(silver, gold_job("SELECT other AS x FROM orders")), "x")


def test_a_table_written_by_cdc_is_refused_as_an_input(tmp_path: Path) -> None:
    path = tmp_path / "cdc.json"
    table = {"name": "o", "topic": "cdc.a.b.c.o", "target": {"path": "s3://lake/silver/shop/orders"}}
    path.write_text(json.dumps({"version": 1, "source": {"connector": "postgres"}, "tables": [table]}))
    catalog = LineageCatalog([*read_cdc_jobs(path), JobRun("gold", parse_job(gold_job()))])
    assert "refuses a Delta table" in reason_of(catalog, "x")


def test_names_are_written_as_duckdb_writes_them() -> None:
    job = parse_job(gold_job("SELECT id, AMOUNT AS Total, status AS s FROM orders"))
    assert isinstance(job, GoldJob)
    (output,) = (
        GoldLineage(job, lambda _: [Column("Id"), Column("Amount"), Column("status")]).resolve().outputs
    )
    assert columns(output) == {
        "Id": {"orders.Id identity"},
        "Total": {"orders.Amount identity"},
        "s": {"orders.status identity"},
        "_gold_processed_at": set(),
    }


def test_a_query_with_a_star_answers_for_the_columns_behind_it() -> None:
    output = GoldLineage(parse_job(gold_job("SELECT w AS x, * FROM orders"))).resolve().outputs[0]  # type: ignore[arg-type]
    assert output.schema is None and output.other_column is not None
    assert [short(found) for found in output.other_column("y") or ()] == ["orders.y identity"]
    assert output.other_column("x_1") is None  # the second `x`, renamed
    assert output.other_column("Y") is None


def test_an_include_that_is_missing_is_named(tmp_path: Path) -> None:
    path = tmp_path / "dags/domains/shop/daily.yaml"
    path.parent.mkdir(parents=True)
    argument = "{% set query %}{% include 'domains/shop/gold/t.sql' %}{% endset %}"
    argument += json.dumps(gold_job("QUERY")).replace('"QUERY"', "{{ query | tojson }}")
    task = {"task_id": "gold", "image": "duckdb-gold:dev", "arguments": ["--job-json", argument]}
    path.write_text(json.dumps({"tasks": [task]}))
    (run,) = PipelineReader().read(path)
    assert "domains/shop/gold/t.sql, which is not in the dags folder" in (run.problem or "")
    (path.parent / "gold").mkdir()
    (path.parent / "gold/t.sql").write_text('SELECT x AS "x" FROM orders\n')
    (run,) = PipelineReader().read(path)
    assert run.engine == "duckdb" and isinstance(run.job, GoldJob)
