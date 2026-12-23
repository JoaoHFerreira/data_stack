"""`make -C airflow check-pipelines`: one line for each mistake, and nothing for a good pipeline."""

import json
import tomllib

import check_pipelines
import pytest
from pipeline_check.credentials import secrets_in
from pipeline_check.jobs import _RULES, JobRules

from .conftest import BRONZE, GOLD, JOBS, ROOT, SILVER, task

PASSWORD = "Tr0ub4dor-and-3"


def changed(job, block, **values):
    return {**job, block: {**job[block], **values}}


def test_the_pipelines_of_the_repository_have_no_mistake(capsys):
    assert check_pipelines.main([]) == 0
    output = capsys.readouterr().out
    assert "not checked: commerce/lake_daily.yaml, task check_columns: it runs a command of its own" in output
    assert "not checked: commerce/cdc_apply.yaml, task apply_commerce: the job of cdc-applier" in output


MISTAKES = [
    (
        task(job=changed(BRONZE, "target", mode="overwite")),
        'target.mode "overwite" is not known. Use overwrite, append or error_if_exists.',
    ),
    (
        task(job=changed(BRONZE, "source", databse="x", database=None)),
        'source "databse" is not known. Use database, ',
    ),
    (
        task(job=changed(SILVER, "target", mode="merge"), image="spark-silver"),
        "target.mode merge needs target.merge_keys",
    ),
    (
        task(job={**GOLD, "query": "DELETE FROM a"}, image="duckdb-gold"),
        "query must be exactly one SELECT statement",
    ),
    (task(job='{"version": 1,}'), "the job is not valid JSON: "),
    (
        task(job="{% include 'domains/hr/gold/x.sql' %}"),
        "the job includes domains/hr/gold/x.sql, which is not in",
    ),
    (task(arguments=[]), "arguments must give the job: --job-json"),
    (
        task(image="duckdb-bronz", service_account_name="bronze-runner"),
        'image "duckdb-bronz" is not known. Use duckdb-bronze, ',
    ),
    (
        task(service_account_name="bronze-runer"),
        'service_account_name "bronze-runer" is not known. Use bronze-runner, ',
    ),
    (
        task(service_account_name="gold-runner"),
        'service_account_name "gold-runner" is not the account of duckdb-bronze',
    ),
    (task(service_account_name=None), "service_account_name is missing. Use bronze-runner."),
    (task(namespace="data-pipeline"), 'namespace "data-pipeline" is not known. Use data-pipelines or cdc.'),
    (
        task(env_vars={"DB_PASSWORD": PASSWORD}),
        "env_vars.DB_PASSWORD has a password or key written in the text.",
    ),
    (task(upstream="extract"), "'upstream' names unknown task 'extract'"),
    (task(operator="kubernetes_pods"), "unknown operator 'kubernetes_pods'; available: "),
    (task(retry_delay="soon"), "'retry_delay': 'soon' is not a duration"),
]


@pytest.mark.parametrize(("wrong", "message"), MISTAKES, ids=[message[:40] for _, message in MISTAKES])
def test_a_mistake_is_one_line(checkout, wrong, message):
    checkout.pipeline(wrong)
    (line,) = checkout.mistakes()
    assert line.startswith(f"hr/daily.yaml, task load: {message}")


def test_a_pipeline_of_a_new_domain_with_four_mistakes(checkout):
    misspelled = changed(BRONZE, "target", compresion="zstd")
    checkout.write("hr/_defaults.yaml", {"default_args": {"owner": "people"}})
    checkout.pipeline(
        task(task_id="image", image="duckbd-bronze", service_account_name="bronze-runner"),
        task(task_id="account", service_account_name="bronze_runner"),
        task(task_id="password", job=changed(BRONZE, "source", password=PASSWORD)),
        task(task_id="setting", job=misspelled),
        task(task_id="good"),
    )
    lines = checkout.mistakes()
    assert [line.split(": ")[0] for line in lines] == [
        "hr/daily.yaml, task image",
        "hr/daily.yaml, task account",
        "hr/daily.yaml, task password",
        "hr/daily.yaml, task setting",
    ]
    assert "source.password has a password" in lines[2]
    assert 'target "compresion" is not known. Use compression, ' in lines[3]


@pytest.mark.parametrize("image", _RULES)
def test_every_processor_names_a_misspelled_setting_once(checkout, image):
    layer = image.rpartition("-")[2]
    job = changed(JOBS[layer], "target", pth="s3://lake/x", compression="lz5")
    del job["target"]["path"]
    checkout.pipeline(task(image=image, job=job))
    (line,) = checkout.mistakes()
    assert 'target "pth" is not known. Use path' in line

    checkout.pipeline(task(image=image, job=changed(JOBS[layer], "target", compression="snapy")))
    (line,) = checkout.mistakes()
    assert 'target.compression "snapy" is not known. Use snappy, ' in line


def test_the_processor_decides(checkout, monkeypatch):
    """A rule that changes in a processor changes here: there is no second list."""
    JobRules(ROOT / "processors", "duckdb-bronze")
    from duckdb_bronze import config  # noqa: PLC0415  # importable since the line above

    checkout.pipeline(task(job=changed(BRONZE, "target", mode="replace")))
    assert len(checkout.mistakes()) == 1
    monkeypatch.setattr(config, "MODES", (*config.MODES, "replace"))
    assert checkout.mistakes() == []


def test_every_processor_image_has_rules():
    components = tomllib.loads((ROOT / "ci/components.toml").read_text())["components"].values()
    processors = {
        name for item in components if item["path"].startswith("processors/") for name in item["images"]
    }
    assert set(_RULES) == processors


@pytest.mark.parametrize(
    "settings",
    [
        {"env_vars": {"PGPASSWORD": PASSWORD}},
        {"env_vars": [{"name": "API_TOKEN", "value": PASSWORD}]},
        {"env_vars": {"DATABASE_URL": f"postgresql://reader:{PASSWORD}@db:5432/people"}},
        {"arguments": ["--job-json", json.dumps(BRONZE), "--password", PASSWORD]},
        {"job": changed(BRONZE, "source", password=PASSWORD)},
        {"job": changed(BRONZE, "source", password_env=PASSWORD)},
        {"job": changed(BRONZE, "source", host=f"db;password={PASSWORD}")},
        {"job": f'{{"source": {{"password": "{PASSWORD}"}}'},
        {"job": changed(BRONZE, "target", path=f"ftp://me:{PASSWORD}@host/x")},
    ],
)
@pytest.mark.parametrize("options", [[], ["--json"]])
def test_a_password_is_found_and_never_printed(checkout, settings, options):
    checkout.pipeline(task(**settings))
    code, output = checkout.run(*options)
    assert code == 1
    assert output.count("has a password or key written in the text") == 1
    assert PASSWORD not in output


def test_a_password_in_the_settings_of_the_domain_or_in_a_comment(checkout):
    checkout.write("hr/_defaults.yaml", {"default_args": {"env_vars": {"DB_PASSWORD": PASSWORD}}})
    path = checkout.pipeline(task())
    path.write_text(f"# mysql://root:{PASSWORD}-2@db/people\n{path.read_text()}")
    defaults, comment = checkout.mistakes()
    assert defaults.startswith("hr/_defaults.yaml: default_args.env_vars.DB_PASSWORD has a password")
    assert comment.startswith("hr/daily.yaml: line 1 has a password")


def test_a_name_or_a_template_is_not_a_password(checkout):
    job = changed(SILVER, "target", mode="overwrite") | {"transform": {"cast": {"token": "string"}}}
    secrets = [{"secret": "db-people-reader", "key": "password", "env": "DB_PASSWORD"}]
    variables = {
        "DB_PASSWORD": "{{ var.value.db_password }}",
        "URL": "postgresql://u:${DB_PASSWORD}@db/people",
    }
    checkout.pipeline(
        task(
            image="duckdb-silver", job=job, secrets=secrets, env_vars=variables, env_from=[{"secret": "all"}]
        )
    )
    assert checkout.mistakes() == []
    assert secrets_in("SELECT * FROM t WHERE token = 'x' AND at > 'http://h:80/a@b'") == []


def test_what_cannot_be_checked_is_said(checkout):
    checkout.pipeline(
        task(task_id="day", job=changed(BRONZE, "target", path="s3://lake/{{ macros.ds_add(ds, 1) }}")),
        task(task_id="file", arguments=["--job", "/jobs/a.yaml"]),
        task(task_id="other", image="docker.io/curlimages/curl"),
        task(task_id="rust", image="rust-bronze", job={**BRONZE, "engine_options": {"rust": {"x": 1}}}),
    )
    code, output = checkout.run()
    assert code == 0
    for task_id, reason in {
        "day": "its job: its template uses macros, which only Airflow knows",
        "file": "its job, a file inside the pod (--job)",
        "other": "its image and its job: curl is not built in this repository",
        "rust": "engine_options.rust: only the Rust program knows these settings",
    }.items():
        assert f"not checked: hr/daily.yaml, task {task_id}: {reason}" in output


def test_one_file_or_all(checkout):
    good, bad = checkout.pipeline(task()), checkout.pipeline(task(image="x"), name="shop/daily.yaml")
    assert checkout.run()[0] == 1
    assert checkout.run(str(good))[0] == 0
    assert checkout.run(str(bad))[0] == 1
    assert checkout.run("hr/dayly.yaml") == (
        2,
        "the check cannot run: hr/dayly.yaml is not a pipeline: "
        "give a file of airflow/dags/domains/<domain>/\n",
    )


def test_two_files_with_one_dag_id(checkout):
    checkout.pipeline(task())
    checkout.pipeline(task(), name="hr/daily.yml")
    (line,) = checkout.mistakes()
    assert "dag_id 'hr__daily' is defined by hr/daily.yaml and hr/daily.yml" in line


def test_a_file_that_is_not_yaml(checkout):
    checkout.write("hr/daily.yaml", "tasks: [\n")
    (line,) = checkout.mistakes()
    assert line.startswith("hr/daily.yaml: invalid YAML: ")


def test_json_for_programs(checkout):
    checkout.pipeline(
        task(job=changed(BRONZE, "target", mode="overwite")), task(task_id="b", image="cdc-applier")
    )
    code, output = checkout.run("--json")
    report = json.loads(output)
    assert code == 1
    assert report["ok"] is False and report["pipelines"] == ["hr/daily.yaml"]
    assert report["mistakes"][0] == {
        "file": "hr/daily.yaml",
        "task": "load",
        "place": "target.mode",
        "message": '"overwite" is not known. Use overwrite, append or error_if_exists.',
        "suggestion": "overwrite",
    }
    assert [item["task"] for item in report["not_checked"]] == ["b"]


# ------------------------------------------------------------------ waiting for tables
def writing(table):
    job = {**JOBS["silver"], "target": {"path": f"s3://lake/silver/{table}"}}
    return task(image="duckdb-silver", job=job)


def waiting_for(*tables):
    return {"schedule": {"tables": [f"silver/{table}" for table in tables]}}


def test_a_pipeline_that_waits_for_tables_of_others(checkout):
    checkout.pipeline(writing("shop/orders"), name="shop/orders.yaml")
    checkout.pipeline(writing("shop/refunds"), name="shop/refunds.yaml", schedule="@daily")
    path = checkout.pipeline(writing("shop/sales"), **waiting_for("shop/orders", "shop/refunds"))
    assert checkout.mistakes() == []
    assert checkout.run(str(path))[0] == 0


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ("shop/order", 'no pipeline writes "silver/shop/order". Use silver/shop/orders.'),
        ("hr/zebra", 'no pipeline writes "silver/hr/zebra". The jobs of the pipelines name the tables'),
        ("sales/orders", '"silver/sales/orders" is a live table: it follows a database'),
    ],
)
def test_a_table_that_no_pipeline_finishes(checkout, table, message):
    checkout.pipeline(writing("shop/orders"), name="shop/orders.yaml")
    checkout.pipeline(writing("shop/sales"), **waiting_for(table))
    (line,) = checkout.mistakes()
    assert line.startswith(f"hr/daily.yaml: schedule.tables {message}")


def test_pipelines_that_wait_for_each_other(checkout):
    checkout.pipeline(writing("a/one"), name="a/one.yaml", **waiting_for("a/three"))
    checkout.pipeline(writing("a/two"), name="a/two.yaml", **waiting_for("a/one"))
    checkout.pipeline(writing("a/three"), name="a/three.yaml", **waiting_for("a/two"))
    checkout.pipeline(writing("a/after"), name="a/after.yaml", **waiting_for("a/one"))
    lines = checkout.mistakes()
    assert [line.split(":")[0] for line in lines] == ["a/one.yaml", "a/three.yaml", "a/two.yaml"]
    circle = ("a/one.yaml", "a/three.yaml", "a/two.yaml", "a/one.yaml.")
    assert lines[0].endswith(": " + ", which waits for ".join(circle))


def test_a_pipeline_that_waits_for_itself_is_one_mistake(checkout):
    checkout.pipeline(writing("a/one"), **waiting_for("a/one"))
    (line,) = checkout.mistakes()
    assert line.startswith("hr/daily.yaml, task load: writes silver/a/one, and 'schedule.tables' waits")


def test_a_mistake_in_one_pipeline_is_not_one_of_those_that_wait_for_it(checkout):
    checkout.pipeline({**writing("shop/orders"), "retry_delay": "soon"}, name="shop/orders.yaml")
    checkout.pipeline(writing("shop/sales"), **waiting_for("shop/orders"))
    (line,) = checkout.mistakes()
    assert line.startswith("shop/orders.yaml, task load: 'retry_delay'")
