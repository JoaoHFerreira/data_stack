"""DAG assembly and operator building. Needs Airflow (skipped without it)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("airflow.models", reason="Airflow is not installed")
pytest.importorskip(
    "airflow.providers.cncf.kubernetes", reason="the cncf.kubernetes provider is not installed"
)

from dag_factory.builder import build_all, build_dag
from dag_factory.config import ConfigError, load_pipeline
from dag_factory.operator_factory import OperatorBuildError, OperatorFactory

from .conftest import DAGS_DIR, DOMAINS_DIR


def build(domains, tasks, extra=""):
    path = domains("sales/orders.yaml", "start_date: 2025-01-01\n" + extra + "tasks:\n" + tasks)
    return build_dag(load_pipeline(path))


def test_templates_can_include_files_of_the_dags_folder(domains):
    dag = build(domains, "- {task_id: t, operator: empty}\n")
    query = dag.get_template_env().get_template("domains/commerce/gold/daily_sales.sql").render()
    assert query.strip() == (DOMAINS_DIR / "commerce/gold/daily_sales.sql").read_text().strip()


def test_dependencies_are_wired(domains):
    dag = build(
        domains,
        """
        - {task_id: extract, operator: empty}
        - {task_id: transform, operator: empty, upstream: [extract], downstream: [load]}
        - {task_id: load, operator: empty}
        """,
    )

    assert dag.dag_id == "sales__orders"
    assert dag.get_task("extract").downstream_task_ids == {"transform"}
    assert dag.get_task("load").upstream_task_ids == {"transform"}


def test_dag_and_default_args_reach_the_operators(domains):
    dag = build(
        domains,
        "- {task_id: run, operator: bash, bash_command: 'echo {{ params.who }}', retries: 5}\n",
        extra="default_args: {owner: sales-team, retries: 1, retry_delay: 2m}\nparams: {who: me}\n",
    )
    task = dag.get_task("run")

    assert dict(dag.params) == {"who": "me"}
    assert task.owner == "sales-team"
    assert task.retries == 5
    assert task.retry_delay == timedelta(minutes=2)


def test_kubernetes_pod_converts_resources_volumes_and_secrets(domains):
    dag = build(
        domains,
        """
        - task_id: extract_orders
          operator: kubernetes_pod
          image: duckdb-bronze:latest
          arguments: ["--job", "/jobs/orders.yaml"]
          env_vars: {LOG_LEVEL: INFO}
          resources:
            requests: {cpu: 250m, memory: 256Mi}
            limits: {memory: 1Gi}
          volumes:
            - {name: data, host_path: /tmp/lake, mount_path: /lake}
            - {name: jobs, pvc: jobs-claim, mount_path: /jobs, read_only: true}
          secrets:
            - {secret: sales-db, key: password, env: SOURCE_DB_PASSWORD}
            - {secret: lake-s3}
            - {secret: certs, mount_path: /etc/certs}
        """,
    )
    task = dag.get_task("extract_orders")

    assert task.name == "extract-orders"
    assert task.image == "duckdb-bronze:latest"
    assert task.container_resources.requests == {"cpu": "250m", "memory": "256Mi"}
    assert task.container_resources.limits == {"memory": "1Gi"}
    data, jobs = task.volumes
    assert (data.name, data.host_path.path, data.host_path.type) == ("data", "/tmp/lake", "DirectoryOrCreate")
    assert (jobs.name, jobs.persistent_volume_claim.claim_name) == ("jobs", "jobs-claim")
    assert [(m.name, m.mount_path, m.read_only) for m in task.volume_mounts] == [
        ("data", "/lake", False),
        ("jobs", "/jobs", True),
    ]
    assert [(s.deploy_type, s.deploy_target, s.secret, s.key) for s in task.secrets] == [
        ("env", "SOURCE_DB_PASSWORD", "sales-db", "password"),
        ("env", None, "lake-s3", None),
        ("volume", "/etc/certs", "certs", None),
    ]


def test_other_operator_types(domains):
    dag = build(
        domains,
        """
        - {task_id: start, operator: empty}
        - {task_id: notify, operator: bash, bash_command: "echo done", upstream: start}
        - {task_id: next_domain, operator: trigger_dag, trigger_dag_id: finance__ledger, upstream: notify}
        - task_id: in_docker
          operator: docker
          image: rust-bronze:latest
          command: ["--job", "/jobs/x.yaml"]
          mounts: [{source: /srv/lake, target: /lake}]
          upstream: start
        """,
    )

    types = {task.task_id: type(task).__name__ for task in dag.tasks}
    assert types == {
        "start": "EmptyOperator",
        "notify": "BashOperator",
        "next_domain": "TriggerDagRunOperator",
        "in_docker": "DockerOperator",
    }
    (mount,) = dag.get_task("in_docker").mounts
    assert (mount["Source"], mount["Target"], mount["Type"]) == ("/srv/lake", "/lake", "bind")


@pytest.mark.parametrize(
    "task, message",
    [
        ("- {task_id: run, operator: bash, bash_comand: x}", "task 'run' (bash)"),
        (
            "- {task_id: pod, operator: kubernetes_pod, image: x, volumes: [{name: v, mount_path: /v}]}",
            "volumes[0] needs 'host_path', 'pvc' or 'config_map'",
        ),
        (
            "- {task_id: pod, operator: kubernetes_pod, image: x, secrets: [{key: k}]}",
            "secrets[0] needs 'secret'",
        ),
    ],
)
def test_bad_operator_arguments_name_the_task(domains, task, message):
    with pytest.raises(OperatorBuildError, match=re.escape(message)):
        build(domains, task)


def test_build_all_skips_a_broken_pipeline_unless_strict(domains):
    domains("sales/orders.yaml", "start_date: 2025-01-01\ntasks:\n- {task_id: a, operator: empty}\n")
    domains("sales/broken.yaml", "start_date: 2025-01-01\ntasks:\n- {task_id: a, operator: nope}\n")

    assert list(build_all(domains.root)) == ["sales__orders"]
    with pytest.raises(ValueError, match="unknown operator 'nope'"):
        build_all(domains.root, strict=True)


def test_build_all_builds_neither_of_two_files_with_one_dag_id(domains, caplog):
    text = "start_date: 2025-01-01\ntasks:\n- {task_id: a, operator: empty}\n"
    yaml_file = domains("sales/orders.yaml", text)
    yml_file = domains("sales/orders.yml", text)
    domains("sales/refunds.yaml", text)

    assert list(build_all(domains.root)) == ["sales__refunds"]
    assert str(yaml_file) in caplog.text
    assert str(yml_file) in caplog.text
    with pytest.raises(ConfigError) as error:
        build_all(domains.root, strict=True)
    assert str(yaml_file) in str(error.value)
    assert str(yml_file) in str(error.value)


def test_registry_lists_every_operator_type():
    assert OperatorFactory.available() == ["bash", "docker", "empty", "kubernetes_pod", "trigger_dag"]


def test_repository_pipelines_build_and_airflow_parses_only_the_generator():
    from airflow.models import DagBag

    assert build_all(DOMAINS_DIR, strict=True)
    bag = DagBag(dag_folder=str(DAGS_DIR), include_examples=False)

    assert bag.import_errors == {}
    assert [Path(stat.file).name for stat in bag.dagbag_stats] == ["generate_dags.py"]
    assert "commerce__lake_daily" in bag.dags


def test_kubernetes_pod_env_from(domains):
    dag = build(
        domains,
        """
        - task_id: run
          operator: kubernetes_pod
          image: x
          env_from:
            - {config_map: lake-config}
            - {secret: lake-s3-credentials, optional: true, prefix: S3_}
        """,
    )
    config_map, secret = dag.get_task("run").env_from

    assert (config_map.config_map_ref.name, config_map.config_map_ref.optional) == ("lake-config", False)
    assert (secret.secret_ref.name, secret.secret_ref.optional, secret.prefix) == (
        "lake-s3-credentials",
        True,
        "S3_",
    )


def test_env_from_entries_need_a_source(domains):
    with pytest.raises(OperatorBuildError, match=re.escape("env_from[0] needs 'config_map' or 'secret'")):
        build(domains, "- {task_id: run, operator: kubernetes_pod, image: x, env_from: [{name: y}]}")


@pytest.mark.parametrize(
    "registry, image, expected",
    [
        ("", "duckdb-bronze:1.0", "duckdb-bronze:1.0"),
        ("ghcr.io/org/data-stack/", "duckdb-bronze:1.0", "ghcr.io/org/data-stack/duckdb-bronze:1.0"),
        ("ghcr.io/org/data-stack", "docker.io/library/python:3.12", "docker.io/library/python:3.12"),
    ],
)
def test_images_without_registry_get_the_configured_one(domains, monkeypatch, registry, image, expected):
    monkeypatch.setenv("DAG_FACTORY_IMAGE_REGISTRY", registry)
    dag = build(
        domains,
        f"""
        - {{task_id: pod, operator: kubernetes_pod, image: "{image}"}}
        - {{task_id: container, operator: docker, image: "{image}"}}
        """,
    )

    assert dag.get_task("pod").image == expected
    assert dag.get_task("container").image == expected


def uris(datasets):
    return {dataset.uri for dataset in datasets}


def test_a_table_connects_the_pipeline_that_writes_it_with_the_one_that_waits(domains):
    before = build_dag(load_pipeline(DOMAINS_DIR / "commerce/lake_daily.yaml"))
    after = build(
        domains,
        "- {task_id: report, operator: empty}\n",
        extra="schedule: {tables: [silver/commerce/orders, silver/commerce/refunds]}\n",
    )

    waits_for = uris(dataset for _, dataset in after.timetable.dataset_condition.iter_datasets())
    assert waits_for == {"lake://silver/commerce/orders", "lake://silver/commerce/refunds"}
    assert uris(before.get_task("silver_orders").outlets) == {"lake://silver/commerce/orders"}
    assert before.get_task("silver_done").outlets == []
    assert waits_for <= uris(outlet for task in before.tasks for outlet in task.outlets)
