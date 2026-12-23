"""What is written is what Airflow reads back, whatever text a person or a database gave."""

from __future__ import annotations

import json

import jinja2
import pytest
import yaml

from portal_server.connectors import PLACES, PipelineSpec, PipelineStep, Secret
from portal_server.connectors.airflow_files import AirflowFiles

EVIL = [
    "{{ var.value.password }}",
    "{% include 'secret.sql' %}",
    "{# gone #} still here",
    "{{{{ 1 }}}} {{% x %}} {{{# y",
    "\\{{ 1 }} \\\\{% raw %}",
    "a: b # c\n- d\n---\n%YAML",
    "\"quoted\" 'twice' `three`",
    "É \u2028 \u0085 \x07 \t end ",
    "${",
]


class Variables:
    def get(self, name, default):
        return f"<{name}>"


def rendered(text):
    """As Airflow renders the arguments of a task."""
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined, autoescape=False)
    values = {"var": {"value": Variables()}, "run_id": "<run>", "ts_nodash": "<time>"}
    return environment.from_string(text).render(**values)


def written(**more):
    step = PipelineStep(name="bronze_orders", image="duckdb-bronze", job={"version": 1})
    values = {"domain": "shop", "name": "orders", "description": "Orders", "owner": "sales-team"}
    values |= {"schedule": "5 2 * * *", "steps": (step,), **more}
    (file,) = AirflowFiles().write(PipelineSpec(**values))
    return file.path, yaml.safe_load(file.content)


def job_of(task):
    assert task["arguments"][0] == "--job-json"
    return json.loads(rendered(task["arguments"][1]))


def step(job, **more):
    return PipelineStep(**{"name": "silver_orders", "image": "duckdb-silver", "job": job, **more})


def test_a_pipeline_is_one_file_with_its_steps():
    raw = PipelineStep(
        name="bronze_orders",
        image="duckdb-bronze",
        job={"version": 1},
        secret=Secret(name="db-shop", key="password", variable="WORD"),
    )
    path, content = written(steps=(raw, step({"version": 1}, after=("bronze_orders",))))
    assert path == "airflow/dags/domains/shop/orders.yaml"
    assert (content["schedule"], content["default_args"]) == ("5 2 * * *", {"owner": "sales-team"})
    first, second = content["tasks"]
    assert first["secrets"] == [{"secret": "db-shop", "key": "password", "env": "WORD"}]
    accounts = [task["service_account_name"] for task in (first, second)]
    assert accounts == ["bronze-runner", "silver-runner"]
    assert "secrets" not in second
    assert second["upstream"] == ["bronze_orders"]
    assert rendered(second["image"]) == "duckdb-silver:<data_stack_image_tag>"
    assert second["labels"]["data-stack.io/layer"] == "silver"


def test_a_pipeline_can_wait_for_tables():
    gold = PipelineStep(name="gold_sales", image="duckdb-gold", job={"version": 1})
    _, content = written(schedule=None, after_tables=("silver/shop/orders",), steps=(gold,))
    assert content["schedule"] == {"tables": ["silver/shop/orders"]}
    assert content["tasks"][0]["service_account_name"] == "gold-runner"


def test_airflow_fills_in_every_place():
    _, content = written(steps=(step({"places": [*PLACES]}),))
    found = job_of(content["tasks"][0])["places"]
    layers = [f"<lake_{layer}_uri>" for layer in ("bronze", "silver", "gold", "quarantine", "quality")]
    assert found == [*layers, "s3://<lake_bucket>/_runs", "<run>", "<time>"]


def test_a_place_that_nobody_knows_is_a_mistake():
    with pytest.raises(ValueError, match="lake.platinum"):
        written(steps=(step({"path": "${lake.platinum}/x"}),))


@pytest.mark.parametrize("text", EVIL)
def test_text_stays_text(text):
    """Also as the name of a key, such as a column in `rename`."""
    job = {"query": text, "rename": {text: "plain"}, "list": [text] * 30, "a": {"b": {"c": {}}}}
    _, content = written(steps=(step(job),), description=text)
    assert job_of(content["tasks"][0]) == job
    assert content["description"] == " ".join(text.split())


@pytest.mark.parametrize("name", ["../orders", "Orders", "", "a/b", "a\nb"])
def test_a_name_cannot_leave_the_folder(name):
    with pytest.raises(ValueError, match="cannot be the name"):
        written(name=name)


def test_an_image_without_a_layer_is_refused():
    with pytest.raises(ValueError, match="not an image of a layer"):
        written(steps=(step({}, image="busybox"),))
