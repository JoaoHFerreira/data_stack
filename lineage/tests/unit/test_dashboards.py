"""Cards. The expected answers of the installed dashboard were written by hand from its SQL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from stack_lineage.catalog import ColumnTrace, LineageCatalog
from stack_lineage.cli import main
from stack_lineage.dashboards import Card, DashboardReader, Metrics, TableDefinitions
from stack_lineage.errors import LineageError, UnresolvedError
from stack_lineage.model import Column, Dataset
from stack_lineage.query import TRINO, QueryLineage, resolve_query
from stack_lineage.sources import JobRun, PipelineReader
from stack_lineage.specs import parse_job

from .test_gold import PIPELINE, ROOT, SHOP, columns, short

INSTALLED = ROOT / "k8s/charts/metabase/files/dashboards"  # what the chart publishes
TABLES = ROOT / "analytics/tables"
METRICS = ROOT / "k8s/charts/metabase/files/metrics"

ORDERS, ITEMS, REFUNDS, PRODUCTS = (
    f"{SHOP}.sales.{name}" for name in ("orders", "order_items", "refunds", "products")
)
AMOUNTS = {f"{ORDERS} {name}" for name in ("subtotal", "shipping_total", "tax_total")}
LINE_DISCOUNT = {f"{ITEMS} discount_amount"}
STATUS = {f"{ORDERS} status"}
NET_SALES = AMOUNTS | LINE_DISCOUNT | STATUS | {f"{ORDERS} discount_total", f"{REFUNDS} amount"}
SHIPMENTS = "mysql://operations-mysql.sources.svc.cluster.local:3306/operations.shipments"
ON_TIME = {f"{SHIPMENTS} delivered_at", f"{SHIPMENTS} estimated_delivery_on"}
Expected = dict[str, tuple[set[str], set[str]]]


def summed(table: str, *names: str) -> set[str]:
    return {f"{table}.{name} aggregation" for name in names}


NET_SALES_OF_GOLD = (summed("daily_sales", "net_amount"), NET_SALES)
ON_TIME_OF_GOLD = (summed("delivery_performance", "on_time", "late"), ON_TIME)
AVERAGE: Expected = {
    "average_order_value": (
        summed("daily_sales", "gross_amount", "discount_amount", "orders"),
        NET_SALES - {f"{REFUNDS} amount"},
    )
}
MONTH: Expected = {
    "month": ({"daily_sales.day transformation"}, {f"{ORDERS} placed_at", f"{REFUNDS} processed_at"}),
    "net_sales": NET_SALES_OF_GOLD,
}
BEST_SELLING: Expected = {
    "product": (
        {f"product_sales.{name} transformation" for name in ("product_name", "sku", "product_id")},
        {f"{PRODUCTS} name", f"{PRODUCTS} sku", f"{ITEMS} product_id"},
    ),
    "item_net_amount": (
        summed("product_sales", "item_net_amount"),
        LINE_DISCOUNT | {f"{ITEMS} quantity", f"{ITEMS} unit_price"},
    ),
}
# Card -> column -> the columns of gold, and the columns of the source databases behind them.
CARDS: dict[str, Expected] = {
    "Net sales": {"net_sales": NET_SALES_OF_GOLD},
    "Orders": {"orders": (summed("daily_sales", "orders"), STATUS)},
    "Average order value": AVERAGE,
    "On time, all currencies": {"on_time_share": ON_TIME_OF_GOLD},
    "Net sales per month": MONTH,
    "Net sales per channel": {
        "channel": ({"daily_sales.channel identity"}, {f"{ORDERS} channel"}),
        "net_sales": NET_SALES_OF_GOLD,
    },
    "Ten best-selling products": BEST_SELLING,
    "On time per carrier, all currencies": {
        "carrier": ({"delivery_performance.carrier identity"}, {f"{SHIPMENTS} carrier"}),
        "on_time_share": ON_TIME_OF_GOLD,
    },
}
CURRENCY = {"daily_sales.currency FILTER"}
ROWS = {
    "Net sales": CURRENCY,
    "Orders": CURRENCY,
    "Average order value": CURRENCY,
    "On time, all currencies": set(),
    "Net sales per month": CURRENCY | {"daily_sales.day GROUP_BY"},
    "Net sales per channel": CURRENCY | {"daily_sales.channel GROUP_BY"},
    "Ten best-selling products": {
        "product_sales.currency FILTER",
        *(f"product_sales.{name} GROUP_BY" for name in ("product_name", "sku", "product_id")),
        "product_sales.item_net_amount SORT",
    },
    "On time per carrier, all currencies": {"delivery_performance.carrier GROUP_BY"},
}


def shop() -> LineageCatalog:
    definitions = TableDefinitions(TABLES)
    return LineageCatalog(PipelineReader().read(PIPELINE), lambda dataset, _: definitions.columns(dataset))


def origins(trace: ColumnTrace) -> set[str]:
    """The columns where a trace ends, which must all be in a source database."""
    assert trace.unknown is None, trace.unknown
    if not trace.parents:
        assert trace.output is None, f"{trace.dataset} {trace.column} ends before the source"
        return {f"{trace.dataset} {trace.column}"}
    return set().union(*(origins(parent) for _, parent in trace.parents))


def test_every_card_that_the_chart_installs_down_to_the_source() -> None:
    catalog = shop()
    cards = DashboardReader(catalog, TableDefinitions(TABLES), Metrics(METRICS)).read(INSTALLED)
    assert {card.name: columns(card.output) for card in cards} == {
        name: {column: gold for column, (gold, _) in expected.items()} for name, expected in CARDS.items()
    }
    for card in cards:
        assert card.output.is_complete and card.tables_unknown is None
        assert {short(found) for found in card.output.row_inputs} == ROWS[card.name]
        for column, (_, source) in CARDS[card.name].items():
            assert origins(catalog.trace_output(card.output, column)) == source, f"{card.name} {column}"


# Small dashboards on two gold tables.


def gold_job(table: str, query: str) -> dict[str, Any]:
    return {
        "version": 1,
        "inputs": {"orders": {"path": "s3://lake/silver/shop/orders"}},
        "query": query,
        "keys": ["id"],
        "target": {"path": f"s3://lake/gold/shop/{table}"},
    }


def cards_of(
    tmp_path: Path, *sql: Any, definitions: TableDefinitions | None = None, **other: Any
) -> list[Card]:
    jobs = [
        gold_job("sales", "SELECT id, amount, day, status AS state FROM orders"),
        gold_job("goals", "SELECT id, amount AS goal, day FROM orders"),
        gold_job("open", "SELECT * FROM orders"),
    ]
    listed = [{"name": f"card {index}", "sql": text} for index, text in enumerate(sql)]
    dashboard = {"name": "Shop", "filter": {"variable": "state"}, "cards": listed, **other}
    path = tmp_path / "shop.yaml"
    path.write_text(yaml.safe_dump(dashboard))
    catalog = LineageCatalog(JobRun("job", parse_job(job)) for job in jobs)
    return DashboardReader(catalog, definitions).read(path)


def test_a_join_an_alias_a_filter_and_columns_without_a_name(tmp_path: Path) -> None:
    (card,) = cards_of(
        tmp_path,
        "SELECT s.day AS d, sum(s.amount) / max(g.goal), count(*) FROM gold_shop.sales s"
        " LEFT JOIN GOLD_SHOP.Goals AS g ON g.id = s.id WHERE s.state = {{ state }} GROUP BY 1",
    )
    assert columns(card.output) == {
        "d": {"sales.day identity"},
        "_col1": {"sales.amount aggregation", "goals.goal aggregation"},
        "_col2": set(),
    }
    assert {short(found) for found in card.output.row_inputs} == {
        *("goals.id JOIN", "sales.id JOIN", "sales.state FILTER", "sales.day GROUP_BY")
    }
    assert [dataset.name for dataset in card.lineage.inputs] == ["gold/shop/sales", "gold/shop/goals"]
    assert card.output.is_complete


def test_a_star_has_the_columns_of_the_job_or_of_the_definition(tmp_path: Path) -> None:
    sql = "SELECT * FROM gold_shop.sales"
    (card,) = cards_of(tmp_path, sql)
    assert list(card.output.columns) == ["id", "amount", "day", "state", "_gold_processed_at"]
    folder = tmp_path / "tables/gold/shop"
    folder.mkdir(parents=True)
    (folder / "sales.yaml").write_text(yaml.safe_dump({"columns": [{"name": "id"}, {"name": "day"}]}))
    definitions = TableDefinitions(tmp_path / "tables")
    (card,) = cards_of(tmp_path, sql, definitions=definitions)
    assert columns(card.output) == {"id": {"sales.id identity"}, "day": {"sales.day identity"}}
    (card,) = cards_of(tmp_path, "SELECT amount FROM gold_shop.sales", definitions=definitions)
    assert [gap.reason for gap in card.output.gaps] == ["no table of the query has a column `amount`"]


def test_a_star_over_a_table_whose_columns_are_not_known(tmp_path: Path) -> None:
    (card,) = cards_of(tmp_path, "SELECT amount + 1, *, amount AS a FROM gold_shop.open")
    assert columns(card.output) == {
        "(no name, 1)": {"open.amount transformation"},
        "a": {"open.amount identity"},
    }
    (gap,) = card.output.gaps
    assert gap.column is None and "has a `*`" in gap.reason


def test_two_columns_with_the_same_name_are_both_shown(tmp_path: Path) -> None:
    (card,) = cards_of(tmp_path, "SELECT id AS a, day AS a FROM gold_shop.sales")
    assert columns(card.output) == {"a": {"sales.id identity"}, "a (column 2)": {"sales.day identity"}}


# Trino's own rules. `test_trino.py` tries them on Trino, and more; they were seen there first.


def resolve(sql: str) -> QueryLineage:
    known = {"t": "id x y user", "u": "id x z"}
    return resolve_query(
        sql,
        TRINO,
        lambda _, name: Dataset("lake", name),
        lambda t: [Column(n) for n in known[t.name].split()],
    )


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT T.X AS A FROM t", ["t.x identity"]),
        ("SELECT user AS a FROM t", ["t.user identity"]),
        ("SELECT current_date AS a FROM t", []),
        ("SELECT id AS a FROM t JOIN u USING (id)", ["t.id transformation", "u.id transformation"]),
        ("SELECT date_trunc('month', x) AS a FROM t", ["t.x transformation"]),
        ("SELECT max_by(x, y) AS a FROM t", ["t.x aggregation", "t.y SORT"]),
        ("SELECT z AS x, x AS a FROM u", ["u.x identity"]),  # an output name is not known in the SELECT
    ],
)
def test_the_inputs_of_a_column_in_trino(sql: str, expected: list[str]) -> None:
    found = resolve(sql).column("a")
    assert found.unknown is None and [short(item) for item in found.inputs] == expected


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT -y AS x FROM t ORDER BY x LIMIT 1", ["t.y SORT"]),  # here the output name comes first
        ("SELECT -y AS x FROM t ORDER BY x + 0 LIMIT 1", ["t.y SORT"]),
        ("SELECT t.x FROM t CROSS JOIN u ORDER BY x LIMIT 1", ["t.x SORT"]),
        ("SELECT -y AS x FROM t ORDER BY x", []),
        ("SELECT -x AS y, count(*) FROM t GROUP BY y", ["t.y GROUP_BY"]),
        ("SELECT -y AS x FROM t WHERE x > 1", ["t.x FILTER"]),
    ],
)
def test_the_columns_that_decide_the_rows_in_trino(sql: str, expected: list[str]) -> None:
    relation = resolve(sql).relation
    assert not relation.row_unknowns and [short(item) for item in relation.row_inputs] == expected


@pytest.mark.parametrize("call", ["date_trunc(y, x)", "date_add(y, 1, x)", "DATE_DIFF(y, x, x)"])
def test_a_unit_that_is_a_column_is_unknown_because_the_parser_drops_it(call: str) -> None:
    with pytest.raises(UnresolvedError, match="is not a plain text"):
        resolve(f"SELECT {call} AS a FROM t")


def test_group_by_does_not_know_an_output_name_in_trino() -> None:
    assert resolve("SELECT x AS a FROM t GROUP BY a").row_gaps()


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        (None, "the card has no `sql`"),
        ("  ", "the card has no `sql`"),
        ("SELECT sum(id FROM gold_shop.sales", "cannot be parsed"),
        ("SHOW TABLES", "not one SELECT"),
        ("SELECT id FROM gold_shop.sales WHERE day = {{day}}", "no filter of the dashboard sets `day`"),
        ("SELECT id FROM gold_shop.sales [[WHERE state = {{state}}]]", "other than a plain variable"),
        ("SELECT id FROM {{#12-sales}}", "other than a plain variable"),
        ("SELECT id FROM gold_shop.sales WHERE state = '{{state}}'", "inside a text or a comment"),
        ("SELECT id FROM gold_shop.sales -- {{state}}", "inside a text or a comment"),
        ("SELECT id FROM sales", "not written as <layer>_<domain>.<table>"),
        ("SELECT id FROM shop.sales", "not written as <layer>_<domain>.<table>"),
        ("SELECT id FROM gold_shop.other", "none of the given jobs writes `gold_shop.other`"),
        ("SELECT id FROM lake.gold_shop.sales", "another database"),
        ("SELECT id FROM TABLE(sequence(1, 2))", "table function"),
    ],
)  # fmt: skip
def test_a_card_that_cannot_be_read_says_why(tmp_path: Path, sql: Any, reason: str) -> None:
    (card,) = cards_of(tmp_path, sql)
    assert card.output.columns == {} and card.output.row_inputs == ()
    assert {gap.scope for gap in card.output.gaps} == {"columns", "rows"}
    assert reason in card.output.gaps[0].reason
    assert reason in (card.tables_unknown or "")


def test_the_tables_are_known_even_when_the_columns_are_not(tmp_path: Path) -> None:
    (card,) = cards_of(
        tmp_path,
        "WITH g AS (SELECT * FROM gold_shop.goals) SELECT id FROM gold_shop.sales TABLESAMPLE SYSTEM (5), g",
    )
    assert "not supported" in card.output.gaps[0].reason
    assert {dataset.name for dataset in card.lineage.inputs} == {"gold/shop/goals", "gold/shop/sales"}
    assert card.tables_unknown is None


def test_one_column_that_is_not_understood_leaves_the_others(tmp_path: Path) -> None:
    (card,) = cards_of(tmp_path, "SELECT day, histogram(id) AS h FROM gold_shop.sales GROUP BY day")
    assert columns(card.output) == {"day": {"sales.day identity"}}
    (gap,) = card.output.gaps
    assert gap.column == "h" and "a function the parser does not know" in gap.reason


@pytest.mark.parametrize(
    "content", ["[]", "name: a", "cards: []", "name: a\ncards: [{sql: x}]", "name: a\ncards: [b]", "a: ["]
)
def test_a_file_that_is_no_dashboard_stops_the_answer(tmp_path: Path, content: str) -> None:
    """Left out, it would read as "no card uses it"."""
    path = tmp_path / "shop.yaml"
    path.write_text(content)
    with pytest.raises(LineageError, match="shop.yaml"):
        DashboardReader(LineageCatalog([])).read(tmp_path)


def test_a_folder_without_dashboards_or_definitions_is_a_mistake(tmp_path: Path) -> None:
    with pytest.raises(LineageError, match="no dashboard below"):
        DashboardReader(LineageCatalog([])).read(tmp_path)
    with pytest.raises(LineageError, match="is not a folder"):
        TableDefinitions(tmp_path / "missing")


def test_a_metric_that_is_not_given_is_unknown_and_not_left_out(tmp_path: Path) -> None:
    path = tmp_path / "share.yaml"
    sql = "SELECT carrier, metric(on_time_share) AS s FROM gold_commerce.delivery_performance GROUP BY 1"
    path.write_text(yaml.safe_dump({"name": "Shop", "cards": [{"name": "share", "sql": sql}]}))
    (card,) = DashboardReader(shop()).read(path)
    assert not card.output.is_complete
    assert card.tables_unknown == "the metric `on_time_share` is not among the given metrics"
    (tmp_path / "metrics").mkdir()
    (tmp_path / "metrics/on_time_share.yaml").write_text("title: x\n")
    (card,) = DashboardReader(shop(), metrics=Metrics(tmp_path / "metrics")).read(path)
    assert card.tables_unknown == "the metric `on_time_share` has no formula"
    with pytest.raises(LineageError, match="is not a folder with metrics"):
        Metrics(tmp_path / "missing")


# The commands.

SHOP_ARGUMENTS = [
    *("--pipeline", str(PIPELINE), "--tables", str(TABLES), "--dashboards", str(INSTALLED)),
    *("--metrics", str(METRICS)),
]


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, list[str], str]:
    code = main([*arguments, *SHOP_ARGUMENTS])
    printed = capsys.readouterr()
    return code, printed.out.splitlines(), printed.err


def test_the_card_command_follows_a_number_to_the_source(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run(capsys, "card", "Net sales per channel", "channel")
    assert code == 0
    assert lines[0] == "Sales and deliveries/Net sales per channel  channel"
    assert lines[1] == "  <- s3://lake/gold/commerce/daily_sales  channel  [unchanged]"
    assert lines[4].strip() == f"<- {ORDERS}  channel  [unchanged]"
    assert lines[5:] == [
        "rows decided by:",
        "  s3://lake/gold/commerce/daily_sales  currency  [WHERE]",
        "  s3://lake/gold/commerce/daily_sales  channel  [GROUP BY]",
    ]
    _, lines, _ = run(capsys, "card", "Net sales per channel")
    assert [line for line in lines if line.startswith("Sales")] == [
        f"Sales and deliveries/Net sales per channel  {column}" for column in ("channel", "net_sales")
    ]


def test_the_card_command_lists_all_cards(capsys: pytest.CaptureFixture[str]) -> None:
    _, lines, _ = run(capsys, "card")
    assert [line for line in lines if not line.startswith(" ")] == [
        f"Sales and deliveries/{name}" for name in CARDS
    ]


def test_a_wrong_name_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, error = run(capsys, "card", "Net sale")
    assert code == 1 and "Net sale is not a card: Sales and deliveries/Net sales, " in error
    code, _, error = run(capsys, "card", "Net sales", "gross")
    assert code == 1 and "has no column gross" in error
    assert main(["card", "--pipeline", str(PIPELINE)]) == 1


def test_a_count_of_rows_is_not_a_column_that_a_job_adds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "count.yaml"
    card = {"name": "How many", "sql": "SELECT count(*) FROM gold_commerce.daily_sales"}
    path.write_text(yaml.safe_dump({"name": "Count", "cards": [card]}))
    assert main(["card", "How many", "--pipeline", str(PIPELINE), "--dashboards", str(path)]) == 0
    assert "  a constant or a count of rows, from no column" in capsys.readouterr().out.splitlines()
