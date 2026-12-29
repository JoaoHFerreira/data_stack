"""What breaks when a column changes. A missing user, or a doubt that is not said, is the mistake to fear."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from stack_lineage.catalog import LineageCatalog
from stack_lineage.cli import main
from stack_lineage.dashboards import DashboardReader
from stack_lineage.sources import JobRun
from stack_lineage.specs import parse_job
from stack_lineage.usage import Usage, UsageFinder

from .test_dashboards import INSTALLED, METRICS, TABLES
from .test_gold import PIPELINE

LAKE = "s3://lake"


def bronze(table: str, **source: Any) -> dict[str, Any]:
    database = {"type": "postgres", "host": "db", "database": "shop", "user": "reader"}
    source = source or {"table": f"sales.{table}"}
    return {"version": 1, "source": {**database, **source}, "target": {"path": f"{LAKE}/bronze/shop/{table}"}}


def silver(table: str, **blocks: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "source": {"path": f"{LAKE}/bronze/shop/{table}"},
        "target": {"path": f"{LAKE}/silver/shop/{table}"},
        **blocks,
    }


def gold(table: str, query: str, *inputs: str) -> dict[str, Any]:
    return {
        "version": 1,
        "inputs": {name: {"path": f"{LAKE}/silver/shop/{name}"} for name in inputs},
        "query": query,
        "keys": ["day"],
        "target": {"path": f"{LAKE}/gold/shop/{table}"},
    }


JOBS = [
    bronze("orders"),
    bronze("towns"),
    silver(
        "orders",
        transform={"rename": {"total": "amount"}, "filters": ["channel <> 'test'"]},
        deduplicate={"keys": ["id"]},
    ),
    silver("towns"),
    gold(
        "sales",
        "SELECT o.day, t.name AS town, sum(o.amount) FILTER (WHERE o.paid) AS paid, count(*) AS n"
        " FROM orders o JOIN towns t ON t.id = o.town_id WHERE o.kind = 'sale' GROUP BY o.day, t.name",
        *("orders", "towns"),
    ),
    gold("places", "SELECT id AS day, name FROM towns", "towns"),
]
CARDS = {
    "money": "SELECT sum(paid) AS money FROM gold_shop.sales",
    "best day": "SELECT day FROM gold_shop.sales ORDER BY paid DESC LIMIT 1",
    "how many": "SELECT count(*) AS n FROM gold_shop.sales",
    "places": "SELECT name FROM gold_shop.places",
}


ONLY_THE_ROWS = dict.fromkeys(("money", "best day", "how many"), ([], [], True))


def usage(
    tmp_path: Path, dataset: str, column: str | None, jobs: list[dict[str, Any]] = JOBS, **cards: str
) -> tuple[dict[str, Usage], dict[str, Usage]]:
    path = tmp_path / "shop.yaml"
    listed = [{"name": name, "sql": sql} for name, sql in (cards or CARDS).items()]
    path.write_text(yaml.safe_dump({"name": "Shop", "cards": listed}))
    catalog = LineageCatalog(JobRun("job", parse_job(job)) for job in jobs)
    target = catalog.find_dataset(dataset, inputs_too=True)
    finder = UsageFinder(catalog, DashboardReader(catalog).read(path), target, column)
    tables = {found.name: item for found, item in finder.tables() if item.is_used or item.doubts}
    return tables, {card.name: item for card, item in finder.cards() if item.is_used or item.doubts}


def said(found: dict[str, Usage]) -> dict[str, tuple[list[str], list[str], bool]]:
    assert not any(item.doubts for item in found.values()), found
    return {name: (item.values, item.decided, item.decides_rows) for name, item in found.items()}


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("total", {"money": (["money"], [], False), "best day": ([], [], True)}),
        ("paid", {"money": ([], ["money"], False), "best day": ([], [], True)}),
        ("day", {"money": ([], [], True), "best day": (["day"], [], True), "how many": ([], [], True)}),
        # Only silver reads these two: a filter, and the key of the deduplication.
        ("channel", ONLY_THE_ROWS),
        ("id", ONLY_THE_ROWS),
        ("kind", ONLY_THE_ROWS),
        ("note", {}),
        ("amount", {}),  # silver calls `total` so; the source has another column with this name, or none
    ],
)  # fmt: skip
def test_a_column_of_the_source_is_followed_to_the_cards(
    tmp_path: Path, column: str, expected: dict[str, Any]
) -> None:
    _, cards = usage(tmp_path, "shop.sales.orders", column)
    assert said(cards) == expected


def test_the_tables_in_between_are_named_too(tmp_path: Path) -> None:
    tables, _ = usage(tmp_path, "shop.sales.orders", "total")
    assert tables["bronze/shop/orders"].values == ["total"]
    assert tables["silver/shop/orders"].values == ["amount"]
    assert tables["gold/shop/sales"].values == ["paid"] and not tables["gold/shop/sales"].doubts
    # The jobs of bronze and silver do not list their columns: there can be more of them.
    assert [doubt.where for doubt in tables["bronze/shop/orders"].doubts] == ["other columns"]
    assert "gold/shop/places" not in tables


def test_who_reads_a_table(tmp_path: Path) -> None:
    tables, cards = usage(tmp_path, "shop.sales.orders", None)
    assert list(tables) == ["bronze/shop/orders", "silver/shop/orders", "gold/shop/sales"]
    assert list(cards) == ["money", "best day", "how many"]
    assert all(item.reads_table and not item.doubts for item in cards.values())


def doubts(found: dict[str, Usage]) -> dict[str, list[str]]:
    assert not any(item.is_used for item in found.values()), found
    return {name: [doubt.reason for doubt in item.doubts] for name, item in found.items()}


def test_a_card_that_cannot_be_read_can_use_everything(tmp_path: Path) -> None:
    broken = {"broken": "SELECT sum( FROM gold_shop.places", "places": CARDS["places"]}
    for column in (None, "total"):
        _, cards = usage(tmp_path, "shop.sales.orders", column, **broken)
        assert set(doubts(cards)["broken"]) == {"the query cannot be parsed"} and list(cards) == ["broken"]


def test_a_card_with_known_tables_is_only_in_doubt_about_them(tmp_path: Path) -> None:
    sample = {"sample": "SELECT day FROM gold_shop.sales TABLESAMPLE SYSTEM (5)"}
    _, cards = usage(tmp_path, "shop.sales.orders", "note", **sample)
    assert "not supported" in doubts(cards)["sample"][0]
    _, cards = usage(tmp_path, "gold.shop.places", "name", **sample)
    assert cards == {}
    _, cards = usage(tmp_path, "shop.sales.orders", None, **sample)
    assert cards["sample"].reads_table and not cards["sample"].doubts


def test_a_job_in_between_that_is_not_understood(tmp_path: Path) -> None:
    """The gold column is unknown, so every card that shows it is in doubt, and the others are not."""
    query = "SELECT day, my_function(note) AS a, amount AS b FROM orders"
    jobs = [*JOBS[:4], gold("sales", query, "orders")]
    cards = {"a": "SELECT a FROM gold_shop.sales", "b": "SELECT b FROM gold_shop.sales"}
    _, found = usage(tmp_path, "shop.sales.orders", "note", jobs, **cards)
    assert "a function the parser does not know" in doubts(found)["a"][0] and list(found) == ["a"]
    tables, found = usage(tmp_path, "shop.sales.orders", "note", jobs, b=cards["b"])
    assert [doubt.where for doubt in tables["gold/shop/sales"].doubts] == ["s3://lake/gold/shop/sales  a"]
    assert found == {}


def test_a_name_that_the_job_changes_in_a_way_that_cannot_be_guessed(tmp_path: Path) -> None:
    """``snake_case`` makes `town_id` of `TownId`, or of another name: only the files tell."""
    jobs = [bronze("orders"), silver("orders", transform={"snake_case": True})]
    jobs.append(gold("sales", "SELECT town_id AS day FROM orders", "orders"))
    tables, cards = usage(
        tmp_path, "shop.sales.orders", "TownId", jobs, town="SELECT day FROM gold_shop.sales"
    )
    assert "s3://lake/silver/shop/orders  town_id" in [d.where for d in tables["silver/shop/orders"].doubts]
    assert not cards["town"].is_used and cards["town"].doubts


def test_a_copy_that_no_job_names_is_a_use(tmp_path: Path) -> None:
    tables, cards = usage(tmp_path, "shop.sales.orders", "note")
    assert tables["bronze/shop/orders"].values == ["note"] == tables["silver/shop/orders"].values
    assert cards == {}


def test_rows_that_are_not_understood_are_a_doubt(tmp_path: Path) -> None:
    card = {"odd": "SELECT day FROM gold_shop.sales WHERE my_function(paid)"}
    _, cards = usage(tmp_path, "shop.sales.orders", "total", **card)
    assert doubts(cards)["odd"] == ["WHERE: it calls `my_function`, a function the parser does not know"]


def test_a_table_that_no_given_job_writes(tmp_path: Path) -> None:
    jobs = [*JOBS[:3], *JOBS[4:]]  # without the job of silver.shop.towns
    _, cards = usage(tmp_path, "shop.sales.towns", "name", [*jobs, silver("other"), bronze("towns")])
    assert set(cards) == {"money", "best day", "how many", "places"}
    assert all("none of the given jobs writes it" in reasons for reasons in doubts(cards).values())


def test_a_bronze_query_that_is_not_understood_can_read_the_table(tmp_path: Path) -> None:
    query = "SELECT id, name FROM sales.towns WHERE id IN (SELECT town_id FROM f(1))"
    jobs = [bronze("orders"), bronze("towns", query=query), *JOBS[2:]]
    for column in ("note", None):
        _, cards = usage(tmp_path, "shop.sales.orders", column, jobs, places=CARDS["places"])
        assert any("table function" in reason for reason in doubts(cards)["places"])


# The command.


def run(
    capsys: pytest.CaptureFixture[str], *arguments: str, dashboards: bool = True
) -> tuple[int, list[str], str]:
    options = ["--pipeline", str(PIPELINE), "--tables", str(TABLES)]
    options += ["--dashboards", str(INSTALLED), "--metrics", str(METRICS)] if dashboards else []
    code = main(["uses", *arguments, *options])
    printed = capsys.readouterr()
    return code, printed.out.splitlines(), printed.err


def test_the_uses_command_on_the_shop(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run(capsys, "commerce.sales.orders", "currency")
    assert code == 0
    cards = lines[lines.index("cards of dashboards:") + 1 : -1]
    of_sales = ["Net sales", "Orders", "Average order value", "Net sales per month", "Net sales per channel"]
    expected = [f"  Sales and deliveries/{name}" for name in (*of_sales, "Ten best-selling products")]
    assert [line for line in cards if not line.startswith("    ")] == expected
    assert {line.strip() for line in cards if line.startswith("    ")} == {"decides which rows count"}
    assert lines[-1].startswith(
        "not looked at: questions and dashboards that somebody made in Metabase itself"
    )


def test_nobody_uses_it_and_nobody_knows_it_are_not_the_same(capsys: pytest.CaptureFixture[str]) -> None:
    doubt = "  nothing names this column: check that the table has it"
    _, lines, _ = run(capsys, "silver.commerce.warehouses", "city")  # its definition names it
    assert lines[1:3] == ["tables: none", "cards of dashboards: none"]
    for dataset in ("silver.commerce.warehouses", "commerce.sales.orders"):
        _, lines, _ = run(capsys, dataset, "stauts")
        assert lines[1] == doubt and "cards of dashboards: none" in lines
    _, lines, _ = run(
        capsys, "commerce.sales.orders", "status"
    )  # no job names it so, but gold reads its copy
    assert lines[1] == "tables:"
    code, _, error = run(capsys, "gold.commerce.daily_sales", "stauts")
    assert code == 1 and "has no column stauts" in error


def test_without_dashboards_it_says_that_no_card_was_looked_at(capsys: pytest.CaptureFixture[str]) -> None:
    _, lines, _ = run(capsys, "silver.commerce.orders", "currency", dashboards=False)
    assert lines[-2] == "cards of dashboards: give --dashboards to look at them"


def test_one_reason_is_said_once_for_all_its_columns(
    capsys: pytest.CaptureFixture[str], whole_orders: Path
) -> None:
    arguments = ["--pipeline", str(whole_orders), "--dashboards", str(INSTALLED), "--metrics", str(METRICS)]
    assert main(["uses", "silver.commerce.orders", "channel", *arguments]) == 0
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("  Sales and deliveries/Average order value")
    unknown = [line for line in lines[start + 1 : start + 4] if line.startswith("    cannot tell: ")]
    assert len(unknown) == 2 and unknown[0].count("daily_sales  ") == 3


def test_a_card_in_doubt_is_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "odd.yaml"
    path.write_text(yaml.safe_dump({"name": "Shop", "cards": [{"name": "odd"}]}))
    assert (
        main(["uses", "silver.commerce.orders", "--pipeline", str(PIPELINE), "--dashboards", str(path)]) == 0
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[lines.index("  Shop/odd") + 1].startswith(
        "    cannot tell: its tables: the card has no `sql`"
    )
