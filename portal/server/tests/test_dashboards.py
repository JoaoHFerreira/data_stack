"""The dashboards that use a table, from the files of analytics/dashboards: no Metabase is needed for this."""

from __future__ import annotations

from pathlib import Path

from portal_server.catalog import read_catalog
from portal_server.dashboards import read_dashboards

REPOSITORY = Path(__file__).resolve().parents[3]
SHOP = """
name: Shop
cards:
  - name: Orders
    sql: |
      SELECT count(*) AS orders
      FROM silver_shop.orders o
      JOIN gold_shop.daily USING (day)
      WHERE EXTRACT(year FROM day) = 2026
"""


def write(repository: Path, text: str, name: str = "shop.yaml") -> None:
    folder = repository / "analytics/dashboards/shop"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def test_this_repository_says_which_dashboard_reads_each_gold_table():
    by_table, problems = read_dashboards(REPOSITORY)
    assert problems == []
    sales = {"name": "Sales and deliveries"}
    assert all(
        sales in by_table[table] for table in ("gold-commerce-daily-sales", "gold-commerce-product-sales")
    )
    assert sales in by_table["gold-commerce-delivery-performance"]


def test_every_table_after_from_and_join_counts_and_a_function_does_not(repository):
    write(repository, SHOP)
    by_table, problems = read_dashboards(repository)
    assert problems == []
    assert by_table == {"silver-shop-orders": [{"name": "Shop"}], "gold-shop-daily": [{"name": "Shop"}]}


def test_a_name_that_is_not_layer_domain_table_is_a_problem(repository):
    write(repository, SHOP.replace("silver_shop.orders", "shop.orders"))
    by_table, problems = read_dashboards(repository)
    assert problems == [
        "analytics/dashboards/shop/shop.yaml: shop.orders is not written as <layer>_<domain>.<table>"
    ]
    assert "silver-shop-orders" not in by_table


def test_a_dashboard_without_cards_is_a_problem_and_others_go_on(repository):
    write(repository, "name: Broken\n", name="broken.yaml")
    write(repository, SHOP)
    by_table, problems = read_dashboards(repository)
    assert len(problems) == 1
    assert problems[0].startswith("analytics/dashboards/shop/broken.yaml: the dashboard cannot be read")
    assert by_table["silver-shop-orders"] == [{"name": "Shop"}]


def test_the_catalog_gives_each_table_its_dashboards(repository):
    write(repository, SHOP)
    content = read_catalog(repository)
    tables = {table["id"]: table for table in content["tables"]}
    assert tables["silver-shop-orders"]["dashboards"] == [{"name": "Shop"}]
    assert all(
        table["dashboards"] == [] for table_id, table in tables.items() if table_id != "silver-shop-orders"
    )
