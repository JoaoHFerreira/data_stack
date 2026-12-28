"""A small copy of the repository, with one pipeline of each layer, that a test can break."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

PIPELINE = """
    schedule: "17 2 * * *"
    tasks:
      - task_id: bronze_orders
        operator: kubernetes_pod
        image: "rust-bronze:{{ var.value.get('tag', 'dev') }}"
        arguments:
          - --job-json
          - >-
            {% set query -%}
            WITH new AS (SELECT * FROM sales.orders)
            SELECT order_id, c.city AS town FROM new JOIN crm.customers c USING (id)
            {%- endset %}
            {"source": {"type": "postgres", "database": "shop",
                        "query": "{{ query }}"},
             "run_log": {"path": "s3://lake/_runs/bronze/shop/orders/{{ ts_nodash }}"},
             "target": {"path": "{{ var.value.get('bronze', 's3://lake/bronze') }}/shop/orders"}}
      - task_id: silver_orders
        operator: kubernetes_pod
        image: "duckdb-silver:dev"
        arguments:
          - --job-json
          - >-
            {"source": {"path": "s3://lake/bronze/shop/orders"},
             "deduplicate": {"keys": ["order_id"]},
             "quality": {"rules": [{"type": "not_null", "columns": ["order_id"], "action": "quarantine"}],
                         "results": {"path": "s3://lake/quality/silver", "run_id": "{{ run_id }}"}},
             "target": {"path": "s3://lake/silver/shop/orders"}}
      - task_id: gold_orders_per_town
        operator: kubernetes_pod
        image: "duckdb-gold:dev"
        arguments:
          - --job-json
          - >-
            {% set query %}{% include 'domains/shop/gold/orders_per_town.sql' %}{% endset %}
            {"inputs": {"orders": {"path": "s3://lake/silver/shop/orders"}},
             "query": {{ query | tojson }}, "keys": ["town"],
             "target": {"path": "s3://lake/gold/shop/orders_per_town"}}
      - task_id: done
        operator: empty
"""
DEFINITION = """
    description: One row per order
    owner: sales-team
    keys: [order_id]
    columns:
      - {name: order_id, type: bigint, description: The order}
      - {name: town, type: varchar, description: Where it goes, personal: true}
"""
LIVE_DEFINITION = """
    description: One row per order, as it is now
    owner: sales-team
    live: true
    keys: [order_id]
    columns:
      - {name: order_id, type: bigint, description: The order}
      - {name: town, type: varchar, description: Where it goes, personal: true}
      - {name: _cdc_op, type: varchar, description: What the last change was}
"""
QUERY = 'SELECT town, count(*) AS "orders" FROM orders GROUP BY 1\n'
POSTGRES = "TEMPLATE=postgres\nDOMAIN=live\nSOURCE_NAME=shop_pg\nDB_NAME=shop\n"
APPLIER = """
    jobs:
      shop:
        spec:
          tables:
            - {topic: cdc.live.shop_pg.sales.orders, target: {path: s3://lake/silver/live/orders}}
      stock:
        continuous: false
        once: {schedule: "*/15 * * * *"}
        spec:
          tables:
            - {topic: cdc.live.stock_mysql.warehouse.stock, target: {path: s3://lake/silver/live/stock}}
"""
LIVE_CHECKS = """
    sources:
      - name: live
        tables:
          - name: orders
            config:
              meta: {plugin: delta, delta_table_path: "{{ env_var('LAKE_SILVER_URI') }}/live/orders"}
            columns:
              - {name: order_id, data_tests: [not_null, {unique: {config: {fail_calc: "count(*)"}}}]}
"""
LIVE_QUERY = """
    {{ config(severity="warn", meta={"about": "live.orders",
        "text": "Each order is in stock", "reason": "Some are expected."}) }}
    select * from {{ source("live", "orders") }} anti join {{ source('shop', 'stock') }} using (order_id)
"""
RULES = """
    # Business rules

    ## Decided by the owner

    Decided for every table.

    ### 1. A cancelled order is not a sale

    It is in no measure, only in
    `cancelled_orders`.

    > An example.

    ## Proposed, not confirmed by the owner

    ### Orders

    Not decided.
"""


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    files = {
        "airflow/dags/domains/shop/_defaults.yaml": "default_args: {owner: data-team}",
        "airflow/dags/domains/shop/daily.yaml": PIPELINE,
        "airflow/dags/domains/shop/gold/orders_per_town.sql": QUERY,
        "analytics/tables/silver/shop/orders.yaml": DEFINITION,
        "k8s/charts/cdc-applier/values.yaml": APPLIER,
        "cdc/connectors/instances/live/shop.env": POSTGRES,
        "cdc/connectors/instances/live/stock.env": "TEMPLATE=mysql\nDOMAIN=live\nSOURCE_NAME=stock_mysql\n",
        "docs/business-rules.md": RULES,
        "quality/tables/live.yml": LIVE_CHECKS,
        "quality/checks/live/orders_have_stock.sql": LIVE_QUERY,
        "portal/dist/index.html": '<!doctype html><html lang="en"><body>portal</body></html>',
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(content))
    return tmp_path


@pytest.fixture
def described_live(repository: Path) -> Path:
    """The same, and somebody described the live table."""
    path = repository / "analytics/tables/silver/live/orders.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(dedent(LIVE_DEFINITION))
    return repository


def answered(content: dict) -> list[str]:
    """The kinds of tools that answered."""
    return [one["kind"] for one in content["connections"] if one["state"] == "connected"]


def away(content: dict) -> dict[str, str]:
    """The kinds of tools that did not, and why."""
    return {one["kind"]: one["why"] for one in content["connections"] if one["state"] == "away"}
