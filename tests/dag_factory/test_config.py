"""YAML loading and validation. Runs without Airflow installed."""

from datetime import datetime, timedelta, timezone

import pytest
from dag_factory.config import ConfigError, discover, find_clashes, load_pipeline, parse_duration

from .conftest import DOMAINS_DIR

MINIMAL = """
start_date: 2025-01-01
tasks:
  - task_id: only
    operator: empty
"""


def test_discover_skips_defaults_and_private_folders(domains):
    domains("sales/orders.yaml", MINIMAL)
    domains("sales/_defaults.yaml", "tags: [x]")
    domains("sales/notes.txt", "not a pipeline")
    domains("_shared/ignored.yaml", MINIMAL)
    domains("finance/ledger.yml", MINIMAL)

    found = [p.relative_to(domains.root).as_posix() for p in discover(domains.root)]

    assert found == ["finance/ledger.yml", "sales/orders.yaml"]


@pytest.mark.parametrize(
    "one, other, dag_id",
    [
        ("sales/orders.yaml", "sales/orders.yml", "sales__orders"),
        ("sales__eu/orders.yaml", "sales/eu__orders.yaml", "sales__eu__orders"),
    ],
)
def test_two_files_with_one_dag_id_are_found(domains, one, other, dag_id):
    files = {domains(one, MINIMAL), domains(other, MINIMAL)}
    domains("finance/orders.yaml", MINIMAL)

    clashes = find_clashes(discover(domains.root))

    assert list(clashes) == [dag_id]
    assert set(clashes[dag_id]) == files


def test_dag_id_tags_and_factory_defaults(domains):
    spec = load_pipeline(domains("sales/orders.yaml", MINIMAL))

    assert spec.dag_id == "sales__orders"
    assert spec.domain == "sales"
    assert spec.dag_args["tags"] == ["domain:sales"]
    assert spec.dag_args["schedule"] is None
    assert spec.dag_args["catchup"] is False
    assert spec.dag_args["start_date"] == datetime(2025, 1, 1, tzinfo=timezone.utc)
    assert "domains/sales/orders.yaml" in spec.dag_args["doc_md"]


def test_domain_defaults_are_merged_and_overridden(domains):
    domains(
        "sales/_defaults.yaml",
        """
        start_date: 2025-01-01
        catchup: true
        tags: [sales, shared]
        default_args: {owner: sales-team, retries: 3, retry_delay: 10m}
        """,
    )
    path = domains(
        "sales/orders.yaml",
        """
        schedule: "@daily"
        catchup: false
        tags: [shared, orders]
        default_args: {retries: 1}
        tasks:
          - {task_id: only, operator: empty}
        """,
    )

    args = load_pipeline(path).dag_args

    assert args["schedule"] == "@daily"
    assert args["catchup"] is False
    assert args["tags"] == ["domain:sales", "sales", "shared", "orders"]
    assert args["default_args"] == {
        "owner": "sales-team",
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
    }


def test_downstream_becomes_upstream_without_duplicates(domains):
    path = domains(
        "sales/orders.yaml",
        """
        start_date: 2025-01-01
        tasks:
          - {task_id: extract, operator: empty, downstream: [load]}
          - {task_id: transform, operator: empty, upstream: extract, downstream: load}
          - {task_id: load, operator: empty, upstream: [extract]}
        """,
    )

    upstream = {task.task_id: task.upstream for task in load_pipeline(path).tasks}

    assert upstream == {"extract": (), "transform": ("extract",), "load": ("extract", "transform")}


def test_operator_arguments_exclude_factory_keys_and_convert_values(domains):
    path = domains(
        "sales/orders.yaml",
        """
        start_date: 2025-01-01
        tasks:
          - task_id: run
            operator: bash
            bash_command: echo hi
            retries: 4
            execution_timeout: 1h30m
            retry_delay: 45
            start_date: 2025-02-01T06:00:00
        """,
    )

    (task,) = load_pipeline(path).tasks

    assert task.operator == "bash"
    assert task.arguments == {
        "bash_command": "echo hi",
        "retries": 4,
        "execution_timeout": timedelta(hours=1, minutes=30),
        "retry_delay": timedelta(seconds=45),
        "start_date": datetime(2025, 2, 1, 6, tzinfo=timezone.utc),
    }


@pytest.mark.parametrize(
    "tasks, message",
    [
        ("- {task_id: a, operator: nope}", "unknown operator 'nope'"),
        ("- {operator: empty}", "needs a 'task_id'"),
        ("- {task_id: a, operator: empty}\n- {task_id: a, operator: empty}", "declared twice"),
        ("- {task_id: a, operator: empty, upstream: [ghost]}", "unknown task 'ghost'"),
        ("- {task_id: a, operator: empty, downstream: a}", "depends on itself"),
        (
            (
                "- {task_id: a, operator: empty, upstream: c}\n"
                "- {task_id: b, operator: empty, upstream: a}\n"
                "- {task_id: c, operator: empty, upstream: b}\n"
                "- {task_id: d, operator: empty}"
            ),
            "dependency cycle between tasks: a, b, c",
        ),
        ("- {task_id: a, operator: empty, upstream: {x: 1}}", "must be a task_id or a list"),
        ("- {task_id: a, operator: empty, retry_delay: soon}", "'retry_delay': 'soon' is not a duration"),
        ("- just-a-string", "tasks[0] must be a mapping"),
    ],
)
def test_invalid_tasks_are_rejected_with_the_file_name(domains, tasks, message):
    path = domains("sales/orders.yaml", "start_date: 2025-01-01\ntasks:\n" + tasks)

    with pytest.raises(ConfigError) as error:
        load_pipeline(path)

    assert str(path) in str(error.value)
    assert message in str(error.value)


@pytest.mark.parametrize(
    "text, message",
    [
        ("start_date: 2025-01-01", "'tasks' must be a non-empty list"),
        ("tasks:\n  - {task_id: a, operator: empty}", "'start_date' is required"),
        ("start_date: tomorrow\ntasks:\n  - {task_id: a, operator: empty}", "not an ISO date"),
        ("- a list", "mapping at the top level"),
        ("start_date: [unclosed", "invalid YAML"),
        (
            "start_date: 2025-01-01\nparams: [a]\ntasks:\n  - {task_id: a, operator: empty}",
            "'params' must be",
        ),
    ],
)
def test_invalid_pipelines_are_rejected(domains, text, message):
    with pytest.raises(ConfigError, match=message):
        load_pipeline(domains("sales/orders.yaml", text))


def test_tasks_are_not_allowed_in_domain_defaults(domains):
    domains("sales/_defaults.yaml", "tasks: []")

    with pytest.raises(ConfigError, match="belongs in a pipeline file"):
        load_pipeline(domains("sales/orders.yaml", MINIMAL))


def test_names_must_be_safe_for_dag_ids(domains):
    with pytest.raises(ConfigError, match="pipeline name 'daily orders'"):
        load_pipeline(domains("sales/daily orders.yaml", MINIMAL))


@pytest.mark.parametrize(
    "value, expected",
    [
        (90, timedelta(seconds=90)),
        (1.5, timedelta(seconds=1.5)),
        ("90", timedelta(seconds=90)),
        ("30s", timedelta(seconds=30)),
        ("5m", timedelta(minutes=5)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("2d", timedelta(days=2)),
        ("1d 2h", timedelta(days=1, hours=2)),
    ],
)
def test_parse_duration(value, expected):
    assert parse_duration(value) == expected


@pytest.mark.parametrize("value", ["", "5x", "m5", True, "1m1h"])
def test_parse_duration_rejects_garbage(value):
    with pytest.raises(ConfigError):
        parse_duration(value)


def test_every_pipeline_in_the_repository_is_valid():
    paths = list(discover(DOMAINS_DIR))

    assert paths, "no pipelines found"
    assert find_clashes(paths) == {}
    for path in paths:
        load_pipeline(path)
