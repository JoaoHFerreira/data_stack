"""The example pipelines of airflow/dags/domains/ (commerce) and the factory
features they rely on: max_active_runs, config_map volumes, default security contexts.

The first half needs no Airflow (YAML and job-spec checks); the second builds the DAGs
and skips without Airflow.
"""

import json
import re

import pytest
import yaml
from dag_factory.config import load_pipeline

from .conftest import DOMAINS_DIR

COMMERCE = DOMAINS_DIR / "commerce"
PIPELINES = sorted(p for p in COMMERCE.glob("*.yaml") if not p.name.startswith("_"))
PROCESSOR_IMAGES = {
    "duckdb-bronze", "spark-bronze", "rust-bronze",
    "duckdb-silver", "spark-silver", "rust-silver", "duckdb-gold", "cdc-applier",
    "quality-checks",
}  # fmt: skip
# Top-level keys of the job specs in processors/ (strict on both sides).
BRONZE_KEYS = {"version", "source", "target", "run_log", "engine_options"}
SILVER_KEYS = {
    "version",
    "source",
    "transform",
    "deduplicate",
    "quality",
    "audit",
    "target",
    "run_log",
    "engine_options",
}
TS_NODASH = "20261221T021700"
GOLD_KEYS = {"version", "inputs", "query", "keys", "quality", "target", "s3"}
RUN_ID = "scheduled__2026-12-19T02:17:00+00:00"
JINJA = re.compile(r"\{\{\s*var\.value\.get\('(\w+)',\s*'([^']*)'\)\s*\}\}")
QUERY_FILE = re.compile(r"\{% set query %\}\{% include '([^']+)' %\}\{% endset %\}")


def render(text):
    """Stand-in for Airflow's rendering: every Variable falls back to its default, on one fixed run."""
    rendered = JINJA.sub(lambda m: m.group(2), text)
    for name, value in (("ts_nodash", TS_NODASH), ("run_id", RUN_ID)):
        rendered = rendered.replace(f"{{{{ {name} }}}}", value)
    if match := QUERY_FILE.search(rendered):
        query = json.dumps((DOMAINS_DIR.parent / match.group(1)).read_text())
        rendered = QUERY_FILE.sub("", rendered).replace("{{ query | tojson }}", query)
    assert "{{" not in rendered, f"unexpected template: {rendered}"
    return rendered


def job_specs(spec):
    for task in spec.tasks:
        args = task.arguments.get("arguments") or []
        if "--job-json" in args:
            yield task, json.loads(render(args[args.index("--job-json") + 1]))


def defined(layer):
    """The tables of commerce that analytics/tables describes, without those that another pipeline writes."""
    folder = DOMAINS_DIR.parents[2] / "analytics/tables" / layer / "commerce"
    others = {
        task.table for path in PIPELINES if path.stem != "lake_daily" for task in load_pipeline(path).tasks
    }
    return {path.stem for path in folder.glob("*.yaml")} - {
        table.rsplit("/", 1)[-1] for table in others if table and table.startswith(f"{layer}/commerce/")
    }


def image_name(task):
    return render(task.arguments["image"]).split(":")[0]


def test_commerce_pipelines_exist():
    """There can be more: the data portal proposes pipelines, and the tests below look at each one."""
    assert {"cdc_apply", "cdc_maintenance", "lake_daily", "live_checks"} <= {p.stem for p in PIPELINES}


@pytest.mark.parametrize("path", PIPELINES, ids=lambda p: p.stem)
def test_commerce_pipeline_conventions(path):
    spec = load_pipeline(path)

    assert spec.dag_id == f"commerce__{path.stem}"
    assert spec.dag_args["max_active_runs"] == 1
    assert "domain:commerce" in spec.dag_args["tags"]
    for task in spec.tasks:
        if task.operator != "kubernetes_pod":
            continue
        args = task.arguments
        assert image_name(task) in PROCESSOR_IMAGES, task.task_id
        assert "/" not in args["image"], "images are named without a registry"
        accounts = {"bronze-runner", "silver-runner", "gold-runner", "cdc-applier"}
        assert args["service_account_name"] in accounts
        assert args["labels"]["data-stack.io/domain"] == "commerce"
        assert {"config_map": "lake-config"} in args["env_from"]
        assert {"secret": "lake-s3-credentials", "optional": True} in args["env_from"]
        assert "resources" in args
        assert '"password"' not in " ".join(args.get("arguments", [])), "credentials come from secrets"


def test_lake_daily_uses_every_engine_with_valid_job_specs():
    spec = load_pipeline(COMMERCE / "lake_daily.yaml")
    jobs = {task.task_id: (task, job) for task, job in job_specs(spec)}

    assert {image_name(task) for task, _ in jobs.values()} == {
        "duckdb-bronze", "spark-bronze", "rust-bronze", "duckdb-silver", "spark-silver", "rust-silver",
        "duckdb-gold",
    }  # fmt: skip
    for task_id, (task, job) in jobs.items():
        assert job["version"] == 1
        if task_id.startswith("bronze_"):
            assert set(job) <= BRONZE_KEYS, task_id
            assert task.arguments["service_account_name"] == "bronze-runner"
            assert job["source"]["password_env"] == "SOURCE_DB_PASSWORD"
            assert job["source"]["host"].endswith(".sources.svc.cluster.local")
            secret = task.arguments["secrets"][0]
            assert secret["env"] == "SOURCE_DB_PASSWORD"
            assert secret["secret"] == f"db-{job['source']['database']}-bronze-reader"
            assert job["target"]["path"].startswith("s3://lake/bronze/commerce/")
        elif task_id.startswith("silver_"):
            assert set(job) <= SILVER_KEYS, task_id
            assert task.arguments["service_account_name"] == "silver-runner"
            _, bronze_job = jobs[task.upstream[0]]
            assert job["source"]["path"] == bronze_job["target"]["path"]
            assert job["target"]["path"] == job["source"]["path"].replace("/bronze/", "/silver/")
        else:
            assert set(job) <= GOLD_KEYS, task_id
            assert task.arguments["service_account_name"] == "gold-runner"
            assert job["target"]["path"] == f"s3://lake/gold/commerce/{task_id.removeprefix('gold_')}"


def test_gold_waits_for_the_silver_tables_it_reads():
    jobs = {task.task_id: (task, job) for task, job in job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))}
    gold = {task_id: pair for task_id, pair in jobs.items() if task_id.startswith("gold_")}

    assert set(gold) == {f"gold_{path.stem}" for path in (COMMERCE / "gold").glob("*.sql")}
    for task_id, (task, job) in gold.items():
        written = {jobs[parent][1]["target"]["path"] for parent in task.upstream}
        assert {entry["path"] for entry in job["inputs"].values()} == written, task_id
        for name, entry in job["inputs"].items():
            assert entry["path"].endswith(f"/{name}"), f"{task_id}: an input has the name of its table"


def test_personal_data_that_gold_does_not_need_stays_out_of_the_lake():
    jobs = {task.task_id: job for task, job in job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))}
    personal = {
        "bronze_refunds": ("notes",),
        "bronze_shipments": ("recipient", "city", "state", "postal", "tracking", "items", "*"),
    }
    for task_id, words in personal.items():
        query = jobs[task_id]["source"]["query"]
        assert [word for word in words if word in query] == [], task_id


def test_the_personal_columns_that_nothing_uses_never_leave_the_source():
    """Decided by the owner. A job with `table` copies every column, also one that nobody describes."""
    jobs = {task.task_id: job for task, job in job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))}
    unused = {
        "bronze_orders": {
            *("shipping_address_id", "billing_address_id", "ship_to_city", "ship_to_postal_code"),
            *("notes", "metadata"),
        },
        "bronze_shipment_events": {"location", "description", "carrier_payload"},
        "bronze_shipments": {
            *("recipient_name", "destination_city", "destination_postal_code", "tracking_code", "items"),
        },
        "bronze_refunds": {"notes"},
    }
    for task_id, columns in unused.items():
        query = jobs[task_id]["source"]["query"]
        selected = query.removeprefix("SELECT ").partition(" FROM ")[0].split(", ")
        assert all(name.isidentifier() for name in selected), f"{task_id} lists its columns by name"
        assert columns.isdisjoint(selected), task_id
    tables = DOMAINS_DIR.parents[2] / "analytics" / "tables" / "silver" / "commerce"
    personal = {
        f"{path.stem}.{column['name']}"
        for path in tables.glob("*.yaml")
        for column in yaml.safe_load(path.read_text())["columns"]
        if column.get("personal")
    }
    assert personal == {"orders.customer_id"}


def test_lake_daily_keeps_a_record_of_every_run():
    """Per table and DAG run, outside the table: overwrite must not delete it."""
    specs = job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))
    jobs = [job for task, job in specs if not task.task_id.startswith("gold_")]  # gold has no run_log yet

    written = sorted(job["target"]["path"].removeprefix("s3://lake/") for job in jobs)
    assert written == sorted(
        f"{layer}/commerce/{name}" for layer in ("bronze", "silver") for name in defined("silver")
    )
    for job in jobs:
        table = job["target"]["path"].removeprefix("s3://lake/")
        assert table.startswith(("bronze/", "silver/"))
        assert job["run_log"] == {"path": f"s3://lake/_runs/{table}/{TS_NODASH}"}


def test_lake_daily_quarantines_rejected_rows():
    jobs = {task.task_id: job for task, job in job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))}

    for task_id, job in jobs.items():
        quality = job.get("quality", {})
        actions = {rule.get("action", "fail") for rule in quality.get("rules", [])}
        actions.add(quality.get("on_cast_error", "fail"))
        assert "drop" not in actions, f"{task_id} would lose rows"
        if "quarantine" not in actions:
            continue
        # Outside silver, one dataset per table, replaced by each run like the table itself.
        table = job["target"]["path"].removeprefix("s3://lake/silver/")
        assert quality["quarantine"] == {
            "path": f"s3://lake/quarantine/{table}",
            "mode": "overwrite",
        }, task_id


def test_lake_daily_keeps_the_quality_results():
    jobs = {task.task_id: job for task, job in job_specs(load_pipeline(COMMERCE / "lake_daily.yaml"))}

    for layer in ("silver", "gold"):
        checked = {task_id: job for task_id, job in jobs.items() if task_id.startswith(f"{layer}_")}
        assert set(checked) == {f"{layer}_{name}" for name in defined(layer)}
        for task_id, job in checked.items():
            # One directory for every table of a layer (one dataset to query) and the DAG run's id,
            # which a retried task has in common with its first attempt.
            expected = {"path": f"s3://lake/quality/{layer}", "run_id": RUN_ID}
            assert job["quality"].get("results") == expected, task_id


def test_silver_done_waits_for_every_silver_table():
    tasks = {task.task_id: task for task in load_pipeline(COMMERCE / "lake_daily.yaml").tasks}
    silver = {name for name in tasks if name.startswith("silver_")} - {"silver_done"}
    assert set(tasks["silver_done"].upstream) == silver


def test_lake_daily_reports_new_columns_and_stops_nothing():
    tasks = {task.task_id: task for task in load_pipeline(COMMERCE / "lake_daily.yaml").tasks}
    check = tasks["check_columns"]

    assert set(check.upstream) == {name for name in tasks if name.startswith("silver_")} - {"silver_done"}
    assert check.arguments["trigger_rule"] == "all_done", "a failed job is reported as unknown"
    assert [name for name, task in tasks.items() if "check_columns" in task.upstream] == []
    arguments = [render(argument) for argument in check.arguments["arguments"]]
    assert arguments == [
        "/column-check/tables.json", "--domain", "commerce", "--run", TS_NODASH, "--save",
    ]  # fmt: skip
    assert check.arguments["cmds"] == ["python", "-I", "/column-check/check_columns.py"]
    assert check.arguments["volumes"] == [
        {"name": "column-check", "config_map": "column-check", "mount_path": "/column-check"}
    ]


def test_cdc_pipelines_mount_the_chart_job_files_and_start_paused():
    for name, flag in (("cdc_apply", "--once"), ("cdc_maintenance", "--maintenance")):
        spec = load_pipeline(COMMERCE / f"{name}.yaml")
        assert spec.dag_args["is_paused_upon_creation"] is True
        for task in spec.tasks:
            args = task.arguments
            assert args["arguments"][0] == "--job" and args["arguments"][1].startswith("/jobs/")
            assert args["arguments"][-1] == flag
            assert args["volumes"] == [
                {"name": "jobs", "config_map": "cdc-applier-jobs", "mount_path": "/jobs"}
            ]
            assert args["namespace"] == "cdc"


def test_the_live_tables_are_checked_after_their_maintenance():
    """quality/README.md. The run id makes a retry replace its result."""
    spec = load_pipeline(COMMERCE / "live_checks.yaml")
    maintenance = load_pipeline(COMMERCE / "cdc_maintenance.yaml")
    minute, hour = (int(part) for part in spec.dag_args["schedule"].split()[:2])
    before, at = (int(part) for part in maintenance.dag_args["schedule"].split()[:2])

    assert spec.dag_args["is_paused_upon_creation"] is True
    assert (hour, minute) > (at + 1, before), "its tasks may take an hour"
    (task,) = spec.tasks
    assert task.arguments["arguments"] == ["--run-id", "{{ run_id }}"]
    assert task.arguments["service_account_name"] == "silver-runner"


def test_max_active_runs_and_domain_defaults_pass_through(domains):
    domains("sales/_defaults.yaml", "start_date: 2025-01-01\nmax_active_runs: 3\n")
    one = domains("sales/a.yaml", "tasks: [{task_id: t, operator: empty}]\n")
    two = domains("sales/b.yaml", "max_active_runs: 1\ntasks: [{task_id: t, operator: empty}]\n")

    assert load_pipeline(one).dag_args["max_active_runs"] == 3
    assert load_pipeline(two).dag_args["max_active_runs"] == 1


# --------------------------------------------------------------------- with Airflow


@pytest.fixture
def airflow_builder():
    pytest.importorskip("airflow.models", reason="Airflow is not installed")
    pytest.importorskip(
        "airflow.providers.cncf.kubernetes", reason="the cncf.kubernetes provider is not installed"
    )
    from dag_factory.builder import build_all, build_dag

    return build_all, build_dag


def test_example_dags_build(airflow_builder):
    build_all, _ = airflow_builder
    dags = build_all(DOMAINS_DIR, strict=True)

    examples = ("lake_daily", "cdc_apply", "cdc_maintenance", "live_checks")
    assert {f"commerce__{name}" for name in examples} <= set(dags)
    daily = dags["commerce__lake_daily"]
    assert daily.max_active_runs == 1
    assert daily.get_task("silver_orders").upstream_task_ids == {"bronze_orders"}
    assert daily.get_task("silver_done").upstream_task_ids == {f"silver_{name}" for name in defined("silver")}
    for task in daily.tasks:
        if task.task_type == "KubernetesPodOperator":
            assert task.security_context == {
                "runAsNonRoot": True,
                "seccompProfile": {"type": "RuntimeDefault"},
            }
            assert task.container_security_context == {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
            }
            assert "arguments" in task.template_fields and "image" in task.template_fields

    apply = dags["commerce__cdc_apply"]
    task = apply.get_task("apply_commerce")
    assert apply.max_active_runs == 1 and apply.is_paused_upon_creation is True
    assert task.namespace == "cdc"
    (volume,) = task.volumes
    assert (volume.name, volume.config_map.name) == ("jobs", "cdc-applier-jobs")
    assert [(m.mount_path, m.read_only) for m in task.volume_mounts] == [("/jobs", True)]


def test_job_json_renders_with_airflow_jinja(airflow_builder):
    build_all, _ = airflow_builder
    import jinja2

    dag = build_all(DOMAINS_DIR, strict=True)["commerce__lake_daily"]

    class Var:
        @staticmethod
        def get(name, default=None):
            layers = ("bronze", "silver", "gold", "quarantine", "quality")
            variables = {f"lake_{layer}_uri": f"s3://my-lake/{layer}" for layer in layers}
            return {"lake_bucket": "my-lake", **variables}.get(name, default)

    env = dag.get_template_env(force_sandboxed=False)
    env.undefined = jinja2.StrictUndefined
    for task in dag.tasks:
        if task.task_type != "KubernetesPodOperator":
            continue
        context = {"var": {"value": Var}, "run_id": RUN_ID, "ts_nodash": TS_NODASH}
        image = env.from_string(task.image).render(context)
        assert image.endswith(":dev")
        if task.task_id == "check_columns":  # not a job: its places come from lake-config
            assert env.from_string(task.arguments[4]).render(context) == TS_NODASH
            continue
        job = json.loads(env.from_string(task.arguments[1]).render(context))
        assert "s3://my-lake/" in json.dumps(job)
        assert "s3://lake/" not in json.dumps(job), "every lake path comes from a Variable"


def test_security_context_defaults_can_be_overridden(airflow_builder, domains):
    _, build_dag = airflow_builder
    path = domains(
        "sales/orders.yaml",
        """
        start_date: 2025-01-01
        default_args:
          security_context: {runAsUser: 10001}
        tasks:
          - {task_id: inherits, operator: kubernetes_pod, image: x:1}
          - {task_id: own, operator: kubernetes_pod, image: x:1, security_context: {fsGroup: 1},
             container_security_context: {readOnlyRootFilesystem: true}}
          - {task_id: none, operator: kubernetes_pod, image: x:1, security_context: {},
             container_security_context: {}}
        """,
    )
    dag = build_dag(load_pipeline(path))

    assert dag.get_task("inherits").security_context == {"runAsUser": 10001}
    assert dag.get_task("inherits").container_security_context["allowPrivilegeEscalation"] is False
    assert dag.get_task("own").security_context == {"fsGroup": 1}
    assert dag.get_task("own").container_security_context == {"readOnlyRootFilesystem": True}
    assert dag.get_task("none").security_context == {}
    assert dag.get_task("none").container_security_context is None


def test_config_map_volume(airflow_builder, domains):
    _, build_dag = airflow_builder
    path = domains(
        "sales/orders.yaml",
        """
        start_date: 2025-01-01
        tasks:
          - task_id: t
            operator: kubernetes_pod
            image: x:1
            volumes:
              - {name: jobs, config_map: silver-jobs, mount_path: /jobs, optional: true}
              - {name: rw, config_map: other, mount_path: /rw, read_only: false}
        """,
    )
    task = build_dag(load_pipeline(path)).get_task("t")

    assert [(v.config_map.name, v.config_map.optional) for v in task.volumes] == [
        ("silver-jobs", True),
        ("other", None),
    ]
    assert [m.read_only for m in task.volume_mounts] == [True, False]
