"""Which table a task writes, and a pipeline that waits for tables. Without Airflow."""

import json

import pytest
from dag_factory.config import ConfigError, load_pipeline
from dag_factory.tables import written_table

from .conftest import DOMAINS_DIR

DAILY = DOMAINS_DIR / "commerce/lake_daily.yaml"


def writes(table, name="load", **more):
    """A task whose job writes `table`."""
    job = {"version": 1, "target": {"path": f"s3://lake/{table}"}}
    arguments = ["--job-json", json.dumps(job)]
    return {"task_id": name, "operator": "kubernetes_pod", "image": "x:1", "arguments": arguments, **more}


def pipeline(domains, schedule, *tasks, name="reports/sales.yaml"):
    content = {"start_date": "2026-01-01", "schedule": schedule, "tasks": list(tasks)}
    return load_pipeline(domains(name, json.dumps(content)))


def test_every_job_of_the_daily_pipeline_says_which_table_it_writes():
    """That no table is missing: test_example_pipelines.py, which compares with analytics/tables."""
    spec = load_pipeline(DAILY)
    layers = ("bronze_", "silver_", "gold_")
    expected = {
        task.task_id: task.task_id.replace("_", "/commerce/", 1)
        for task in spec.tasks
        if task.task_id.startswith(layers) and not task.task_id.endswith("_done")
    }
    assert {task.task_id: task.table for task in spec.tasks if task.table} == expected
    assert {name.split("/")[0] for name in expected.values()} == {"bronze", "silver", "gold"}


@pytest.mark.parametrize(
    "path",
    [
        "{{ var.value.get('lake_silver_uri', 's3://lake/silver') }}/shop/orders",
        "{{ var.value.get('lake_silver_uri', 's3://another-company/data') }}/shop/orders",
        "{{ var.value.lake_silver_uri }}/shop/orders",
        "s3://{{ var.value.get('lake_bucket', 'lake') }}/silver/shop/orders/",
    ],
)
def test_the_name_of_a_table_does_not_depend_on_where_the_lake_is(path):
    log = "s3://lake/_runs/{{ ts_nodash }}/{{ dag_run.conf.x }}"
    job = f'{{"target": {{"path": "%s"}}, "run_log": {{"path": "{log}"}}}}'
    assert written_table(["--job-json", job % path]) == "silver/shop/orders"


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        [],
        ["--job", "/jobs/orders.yaml"],
        ["--job-json"],
        ["--job-json", "{not json"],
        ["--job-json", "{% if %}"],
        ["--job-json", "[]"],
        ["--job-json", '{"target": {"path": 3}}'],
        ["--job-json", '{"target": {"path": "s3://lake/quality/silver"}}'],
        ["--job-json", '{"target": {"path": "/tmp/silver/shop/orders"}}'],
        ["--job-json", "{% include 'no/such/file.sql' %}"],
    ],
)
def test_a_task_that_writes_no_table_of_the_lake(arguments):
    assert written_table(arguments) is None


def test_a_pipeline_waits_for_tables(domains):
    tables = ["silver/shop/orders", "silver/shop/refunds", "silver/shop/orders"]
    spec = pipeline(domains, {"tables": tables}, writes("gold/shop/sales"))
    assert spec.waits_for == ("silver/shop/orders", "silver/shop/refunds")


@pytest.mark.parametrize(
    ("schedule", "message"),
    [
        ({"table": ["silver/shop/orders"]}, "'schedule' must be a cron line or {tables: [...]}"),
        ({"tables": ["silver/shop/orders"], "cron": "@daily"}, "'schedule' must be a cron line or"),
        ({"tables": []}, "'schedule.tables' must be a list with at least one table"),
        ({"tables": "silver/shop/orders"}, "'schedule.tables' must be a list with at least one table"),
        ({"tables": ["orders"]}, "'orders' is not a table such as silver/commerce/orders"),
        ({"tables": [3]}, "3 is not a table such as silver/commerce/orders"),
        ({"tables": ["gold/shop/sales"]}, "task 'load': writes gold/shop/sales, and 'schedule.tables' waits"),
    ],
)
def test_a_wrong_schedule_names_the_file(domains, schedule, message):
    with pytest.raises(ConfigError) as error:
        pipeline(domains, schedule, writes("gold/shop/sales"))
    assert "reports/sales.yaml" in str(error.value)
    assert message in str(error.value)
